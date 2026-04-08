from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from aiogram.types import Update
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.api.miniapp import router as miniapp_router
from app.bot.runtime import get_bot_runtime
from app.core.database import get_db
from app.core.settings import get_settings, reload_settings
from app.db_models import Account, Author, ProcessedPost, PublishTarget, Tweet
from app.schemas import (
    AccountCreatePayload,
    AccountCategoryUpdatePayload,
    AccountProfileUpdatePayload,
    AccountUpdatePayload,
    ApprovePayload,
    PublishNowPayload,
    PublishTargetCreatePayload,
    PublishTargetUpdatePayload,
    RuntimeConfigUpdatePayload,
    TelegramTestMessagePayload,
)
from app.services.account_loader import seed_accounts_from_file
from app.services.account_preferences import apply_category_preferences, build_account_catalog, serialize_account
from app.services.datefmt import format_jalali_block
from app.services.editor import EditingService
from app.services.formatter import build_author_summary, build_post_text
from app.services.media import MediaStorageService
from app.services.pdf_export import build_text_pdf
from app.services.pipeline import analytics_snapshot, approve_post, discard_post, post_requires_refresh, reprocess_tweet
from app.services.publish_targets import list_publish_targets, normalize_chat_id, resolve_publish_chat_ids
from app.services.post_cleanup import cleanup_publication_text
from app.services.telegram import TelegramPublisher
from app.services.translation import TranslationService
from app.tasks.pipeline import run_pipeline


router = APIRouter()
security = HTTPBasic()
settings = get_settings()
ENV_PATH = Path(".env")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_HASHTAG_RE = re.compile(r"(?<!\w)#[0-9A-Za-z_\u0600-\u06FF]+")
_HTML_LINK_RE = re.compile(r"<a\b[^>]*href=(['\"])(https?://.+?)\1[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_COLON_HEADING_RE = re.compile(r"^[^\n:：]{1,48}[:：]\s*$")


def _settings():
    return settings


def _refresh_settings():
    global settings
    settings = reload_settings()
    return settings


def _update_env_file(updates: dict[str, str]) -> None:
    existing_lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    remaining = {key: value for key, value in updates.items() if value is not None}
    new_lines: list[str] = []

    for raw_line in existing_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in raw_line:
            new_lines.append(raw_line)
            continue

        key = raw_line.split("=", 1)[0].strip()
        if key in remaining:
            new_lines.append(f"{key}={remaining.pop(key)}")
        else:
            new_lines.append(raw_line)

    for key, value in remaining.items():
        new_lines.append(f"{key}={value}")

    ENV_PATH.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _humanize_handle(value: str | None) -> str:
    cleaned = str(value or "").strip().lstrip("@")
    cleaned = cleaned.replace("_", " ").replace("-", " ")
    return " ".join(cleaned.split())


def require_admin(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    current = _settings()
    supplied_username = (credentials.username or "").strip().casefold()
    supplied_password = (credentials.password or "").strip().casefold()
    expected_username = (current.admin_username or "").strip().casefold()
    expected_password = (current.admin_password or "").strip().casefold()
    if supplied_username != expected_username or supplied_password != expected_password:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def _format_issues(value: str, *, allowed_trailing_url: str | None = None) -> list[str]:
    text = (value or "").strip()
    if not text:
        return []

    issues: list[str] = []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    stripped_for_scan = _HTML_LINK_RE.sub(lambda match: (match.group(3) or "").strip(), text)
    url_matches = [match.group(0).strip() for match in _URL_RE.finditer(stripped_for_scan)]
    trailing_line = lines[-1] if lines else ""
    trailing_is_source_link = bool(_HTML_LINK_RE.fullmatch(trailing_line)) and "منبع خبر" in trailing_line

    disallowed_urls = list(url_matches)
    if disallowed_urls:
        issues.append("لینک داخل متن")
    if _HASHTAG_RE.search(text):
        issues.append("هشتگ")
    if any(_COLON_HEADING_RE.fullmatch(line) for line in lines):
        issues.append("تیتر دونقطه‌دار")
    if "هشدار تحلیلی" in text or "analysis alert" in text.lower():
        issues.append("هشدار تحلیلی")
    if any(line.startswith("@") for line in lines):
        issues.append("آی‌دی منبع")
    if lines and not trailing_is_source_link:
        issues.append("لینک منبع انتهایی")

    return issues


def _tweet_to_dict(tweet: Tweet) -> dict:
    current = _settings()
    post = tweet.processed_post
    author = tweet.account.author if tweet.account else None
    payload = tweet.raw_payload if isinstance(tweet.raw_payload, dict) else {}
    raw_display_name = str(payload.get("author_display_name") or "").strip()
    author_name = (
        (tweet.account.display_name if tweet.account else "")
        or (author.name if author else "")
        or raw_display_name
        or _humanize_handle(tweet.author_username)
    )
    translated = tweet.edited_text or tweet.translated_text or tweet.cleaned_text
    formatted_text = post.formatted_text if post else ""
    formatted_preview_text = cleanup_publication_text(formatted_text) if formatted_text else ""
    format_issues = _format_issues(formatted_text, allowed_trailing_url=current.telegram_channel_url)
    return {
        "id": tweet.id,
        "external_id": tweet.external_id,
        "handle": f"@{tweet.author_username}",
        "account_category": tweet.account.category_label if tweet.account else "",
        "account_publish_enabled": bool(tweet.account.publish_enabled) if tweet.account else True,
        "status": tweet.status,
        "tweet_status": tweet.status,
        "post_status": post.status if post else "",
        "approval_status": post.approval_status if post else "",
        "high_priority": tweet.high_priority,
        "category": tweet.category.title_fa if tweet.category else "",
        "date": format_jalali_block(tweet.original_created_at, current.timezone),
        "link": tweet.link,
        "text": translated,
        "author_name": author_name,
        "author_expertise": author.expertise if author else "",
        "author_summary": build_author_summary(author),
        "formatted_text": formatted_text,
        "formatted_preview_text": formatted_preview_text,
        "format_issues": format_issues,
        "format_ok": not format_issues,
        "translation_engine": tweet.translation_engine or "",
    }


def _jsonable(value):
    try:
        json.dumps(value)
        return value
    except TypeError:
        if isinstance(value, dict):
            return {str(key): _jsonable(item) for key, item in value.items()}
        if isinstance(value, (list, tuple, set)):
            return [_jsonable(item) for item in value]
        return str(value)


@router.get("/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@router.post("/telegram/webhook")
async def telegram_webhook(
    request: Request,
    secret_token: str | None = Header(default=None, alias="X-Telegram-Bot-Api-Secret-Token"),
) -> JSONResponse:
    current = _settings()
    if not current.telegram_webhook_enabled:
        raise HTTPException(status_code=404, detail="Webhook mode is not enabled")
    if current.telegram_webhook_secret and secret_token != current.telegram_webhook_secret:
        raise HTTPException(status_code=403, detail="Invalid webhook secret")

    payload = await request.json()
    runtime = get_bot_runtime()
    update = Update.model_validate(payload, context={"bot": runtime.bot})
    await runtime.dispatcher.feed_update(runtime.bot, update)
    return JSONResponse({"ok": True})


@router.get("/admin", response_class=HTMLResponse)
def admin_panel(_: str = Depends(require_admin)) -> str:
    template_path = Path("app/templates/admin.html")
    return template_path.read_text(encoding="utf-8")


@router.get("/api/analytics")
def get_analytics(_: str = Depends(require_admin), session: Session = Depends(get_db)) -> dict[str, int]:
    return analytics_snapshot(session)


@router.get("/api/tweets")
def list_tweets(
    status_filter: str = "pending_approval",
    limit: int = 50,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> list[dict]:
    stmt = (
        select(Tweet)
        .options(
            joinedload(Tweet.account).joinedload(Account.author),
            joinedload(Tweet.category),
            joinedload(Tweet.processed_post),
        )
        .order_by(Tweet.original_created_at.desc())
        .limit(max(1, min(limit, 200)))
    )
    if status_filter != "all":
        stmt = stmt.join(ProcessedPost, isouter=True)
        if status_filter in {"pending_approval", "queued", "published", "discarded", "failed"}:
            stmt = stmt.where(ProcessedPost.status == status_filter)
        else:
            stmt = stmt.where(Tweet.status == status_filter)
    rows = session.scalars(stmt).unique().all()
    return [_tweet_to_dict(row) for row in rows]


@router.post("/api/tweets/{tweet_id}/approve")
def approve_tweet(
    tweet_id: int,
    payload: ApprovePayload,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    post = approve_post(session, tweet_id, payload.approved_by)
    if post is None:
        raise HTTPException(status_code=404, detail="Tweet not found")
    session.commit()
    return {"ok": True, "status": post.status, "approval_status": post.approval_status}


@router.post("/api/tweets/{tweet_id}/discard")
def discard_tweet(
    tweet_id: int,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    post = discard_post(session, tweet_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Tweet not found")
    session.commit()
    return {"ok": True, "status": post.status}


@router.post("/api/tweets/{tweet_id}/reprocess")
def reprocess_single_tweet(
    tweet_id: int,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    current = _settings()
    translator = TranslationService(current)
    editor = EditingService(current)
    tweet = reprocess_tweet(session, current, tweet_id, translator, editor)
    if tweet is None:
        raise HTTPException(status_code=404, detail="Tweet not found")
    session.commit()
    post = tweet.processed_post
    return {
        "ok": True,
        "tweet_status": tweet.status,
        "post_status": post.status if post else "",
        "approval_status": post.approval_status if post else "",
    }


@router.post("/api/tweets/{tweet_id}/publish-now")
def publish_single_tweet_now(
    tweet_id: int,
    payload: PublishNowPayload,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    current = _settings()
    tweet = session.scalar(
        select(Tweet)
        .options(
            joinedload(Tweet.media_items),
            joinedload(Tweet.account).joinedload(Account.author),
            joinedload(Tweet.category),
            joinedload(Tweet.processed_post),
        )
        .where(Tweet.id == tweet_id)
    )
    if tweet is None or tweet.processed_post is None:
        raise HTTPException(status_code=404, detail="Tweet/post not found")

    post = tweet.processed_post
    post.approval_status = "approved"
    post.status = "queued"
    post.approved_by = "admin-dashboard"
    post.approved_at = datetime.now(timezone.utc)
    if post_requires_refresh(tweet, post):
        translator = TranslationService(current)
        editor = EditingService(current)
        refreshed = reprocess_tweet(session, current, tweet_id, translator, editor)
        if refreshed is None or refreshed.processed_post is None:
            raise HTTPException(status_code=404, detail="Tweet/post not found")
        tweet = refreshed
        post = refreshed.processed_post
        post.approval_status = "approved"
        post.status = "queued"
        post.approved_by = "admin-dashboard"
        post.approved_at = datetime.now(timezone.utc)
    post.warning_header = None
    post.hashtags = ""
    post.formatted_text = build_post_text(current, tweet, post)

    override_chat_id = normalize_chat_id(payload.chat_id) if payload.chat_id else ""
    target_chat_ids = [override_chat_id] if override_chat_id else resolve_publish_chat_ids(session, current)
    if not target_chat_ids:
        fallback_chat = normalize_chat_id(current.telegram_owner_chat_id) or normalize_chat_id(current.telegram_channel_id)
        if fallback_chat:
            target_chat_ids = [fallback_chat]
    if not target_chat_ids:
        raise HTTPException(status_code=400, detail="No publish target is configured")

    publisher = TelegramPublisher(current)
    media_storage = MediaStorageService(current)
    try:
        media_items = media_storage.download_for_tweet(session, tweet)
        message_id, chat_id = publisher.publish(tweet, post, media_items, target_chat_ids=target_chat_ids)
    except Exception as exc:
        session.rollback()
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    post.status = "published"
    post.published_at = datetime.now(timezone.utc)
    post.telegram_message_id = message_id
    post.telegram_chat_id = chat_id
    tweet.status = "published"
    session.commit()
    return {
        "ok": True,
        "chat_id": chat_id,
        "message_id": message_id,
        "post_status": post.status,
    }


@router.get("/api/accounts")
def list_accounts(_: str = Depends(require_admin), session: Session = Depends(get_db)) -> list[dict]:
    catalog = build_account_catalog(session)
    return list(catalog["items"])


@router.get("/api/accounts/catalog")
def get_account_catalog(_: str = Depends(require_admin), session: Session = Depends(get_db)) -> dict:
    return {"ok": True, **build_account_catalog(session)}


@router.post("/api/accounts")
def create_account(
    payload: AccountCreatePayload,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    existing = session.scalar(select(Account).where(Account.handle == payload.handle.lstrip("@")))
    if existing is not None:
        raise HTTPException(status_code=409, detail="Account already exists")
    account = Account(
        handle=payload.handle.lstrip("@"),
        category_label=payload.category_label,
        enabled=payload.enabled,
        publish_enabled=True,
        source_type="x",
    )
    session.add(account)
    session.flush()
    session.add(
        Author(
            account_id=account.id,
            name=account.handle,
            profession="تحلیلگر/منبع",
            expertise=payload.category_label,
        )
    )
    session.commit()
    session.refresh(account)
    return {"ok": True, "id": account.id}


@router.post("/api/accounts/sync-seed")
def sync_seed_accounts(_: str = Depends(require_admin), session: Session = Depends(get_db)) -> dict:
    current = _settings()
    inserted = seed_accounts_from_file(session, current.accounts_seed_path)
    session.commit()
    total_accounts = int(session.scalar(select(func.count(Account.id))) or 0)
    return {
        "ok": True,
        "seeded": inserted,
        "total_accounts": total_accounts,
        "seed_path": str(current.accounts_seed_path),
    }


@router.patch("/api/accounts/{account_id}")
def update_account(
    account_id: int,
    payload: AccountUpdatePayload,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    account = session.get(Account, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")
    if payload.category_label is not None:
        account.category_label = payload.category_label
    if payload.enabled is not None:
        account.enabled = payload.enabled
    if payload.publish_enabled is not None:
        account.publish_enabled = payload.publish_enabled
    if payload.priority is not None:
        account.priority = payload.priority
    session.commit()
    return {"ok": True}


@router.patch("/api/account-categories/state")
def update_account_category_state(
    payload: AccountCategoryUpdatePayload,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    if payload.enabled is None and payload.publish_enabled is None:
        raise HTTPException(status_code=400, detail="No category setting was provided")
    updated = apply_category_preferences(
        session,
        category_label=payload.category_label,
        enabled=payload.enabled,
        publish_enabled=payload.publish_enabled,
    )
    if updated <= 0:
        raise HTTPException(status_code=404, detail="Category not found")
    session.commit()
    return {"ok": True, "updated": updated, "category_label": payload.category_label}


@router.get("/api/accounts/{account_id}/profile")
def get_account_profile(
    account_id: int,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    account = session.scalar(
        select(Account)
        .options(joinedload(Account.author))
        .where(Account.id == account_id)
    )
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")

    author = account.author
    return {
        "ok": True,
        "id": account.id,
        "handle": account.handle,
        "category_label": account.category_label,
        "enabled": account.enabled,
        "publish_enabled": account.publish_enabled,
        "display_name": account.display_name or "",
        "notes": account.notes or "",
        "author_name": author.name if author else "",
        "profession": author.profession if author else "",
        "expertise": author.expertise if author else "",
        "nationality": author.nationality if author else "",
        "political_orientation": author.political_orientation if author else "",
        "affiliation": author.affiliation if author else "",
        "summary": author.summary if author else "",
        "summary_preview": build_author_summary(author) if author else "",
    }


@router.patch("/api/accounts/{account_id}/profile")
def update_account_profile(
    account_id: int,
    payload: AccountProfileUpdatePayload,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    account = session.scalar(
        select(Account)
        .options(joinedload(Account.author))
        .where(Account.id == account_id)
    )
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")

    if account.author is None:
        account.author = Author(account_id=account.id, name=account.handle)

    author = account.author
    assert author is not None

    if payload.display_name is not None:
        account.display_name = _clean_optional(payload.display_name)
    if payload.notes is not None:
        account.notes = _clean_optional(payload.notes)
    if payload.author_name is not None:
        author.name = _clean_optional(payload.author_name) or account.handle
    if payload.profession is not None:
        author.profession = _clean_optional(payload.profession)
    if payload.expertise is not None:
        author.expertise = _clean_optional(payload.expertise)
    if payload.nationality is not None:
        author.nationality = _clean_optional(payload.nationality)
    if payload.political_orientation is not None:
        author.political_orientation = _clean_optional(payload.political_orientation)
    if payload.affiliation is not None:
        author.affiliation = _clean_optional(payload.affiliation)
    if payload.summary is not None:
        author.summary = _clean_optional(payload.summary)

    session.commit()
    return {"ok": True, "summary_preview": build_author_summary(author)}


@router.get("/api/bot-status")
def get_bot_status(_: str = Depends(require_admin)) -> dict:
    current = _settings()
    payload = {
        "ok": True,
        "configured": {
            "bot_username": current.telegram_bot_username,
            "update_mode": current.telegram_update_mode,
            "channel_id": current.telegram_channel_id,
            "channel_url": current.telegram_channel_url,
            "owner_chat_id": current.telegram_owner_chat_id,
            "approval_mode": current.approval_mode,
            "scrape_account_batch_size": current.scrape_account_batch_size,
            "max_tweets_per_account": current.max_tweets_per_account,
            "max_posts_per_hour": current.max_posts_per_hour,
        },
        "translation": {
            "deepseek_enabled": current.deepseek_enabled,
            "deepseek_model": current.deepseek_model,
            "gemini_enabled": current.gemini_enabled,
            "gemini_model": current.gemini_model,
        },
        "bot": None,
        "bot_error": "",
        "webhook": None,
        "webhook_error": "",
        "channel": None,
        "channel_error": "",
    }

    if not current.telegram_bot_token:
        return payload

    publisher = TelegramPublisher(current)
    try:
        payload["bot"] = publisher.get_bot_metadata()
    except Exception as exc:
        payload["bot_error"] = str(exc)
    try:
        payload["webhook"] = publisher.get_webhook_info()
    except Exception as exc:
        payload["webhook_error"] = str(exc)
    if current.telegram_channel_id:
        try:
            payload["channel"] = publisher.get_chat_metadata(current.telegram_channel_id)
        except Exception as exc:
            payload["channel_error"] = str(exc)
    return payload


@router.post("/api/telegram/test-message")
def send_telegram_test_message(
    payload: TelegramTestMessagePayload,
    _: str = Depends(require_admin),
) -> dict:
    current = _settings()
    chat_id = normalize_chat_id(payload.chat_id or current.telegram_owner_chat_id or current.telegram_channel_id)
    if not chat_id:
        raise HTTPException(status_code=400, detail="No telegram chat id is configured")

    publisher = TelegramPublisher(current)
    text = (payload.text or "").strip() or (
        "تست اتصال پنل SourceFlow\n"
        f"{format_jalali_block(datetime.now(timezone.utc), current.timezone)}\n"
        "اگر این پیام را می‌بینید، مسیر مدیریت و ارسال تلگرام برای این بات فعال است."
    )
    try:
        message_id = publisher.send_text_message(chat_id, text)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    metadata = None
    metadata_error = ""
    try:
        metadata = publisher.get_chat_metadata(chat_id)
    except Exception as exc:
        metadata_error = str(exc)
    return {
        "ok": True,
        "chat_id": chat_id,
        "message_id": message_id,
        "chat": metadata,
        "chat_error": metadata_error,
    }


@router.get("/api/runtime-config")
def get_runtime_config(_: str = Depends(require_admin)) -> dict:
    current = _settings()
    return {
        "ok": True,
        "env_path": str(ENV_PATH.resolve()),
        "values": {
            "telegram_channel_id": current.telegram_channel_id,
            "telegram_channel_url": current.telegram_channel_url,
            "telegram_bot_username": current.telegram_bot_username,
            "telegram_update_mode": current.telegram_update_mode,
            "telegram_owner_chat_id": current.telegram_owner_chat_id,
            "approval_mode": current.approval_mode,
            "scrape_account_batch_size": current.scrape_account_batch_size,
            "max_tweets_per_account": current.max_tweets_per_account,
            "max_posts_per_hour": current.max_posts_per_hour,
        },
        "note": "بعد از ذخیره، بیشتر تنظیمات همینجا دیده می‌شوند. اگر روش دریافت پیام را تغییر دادی، سرویس بات را یک بار ری‌استارت کن.",
    }


@router.patch("/api/runtime-config")
def update_runtime_config(
    payload: RuntimeConfigUpdatePayload,
    _: str = Depends(require_admin),
) -> dict:
    updates: dict[str, str] = {}

    if payload.telegram_update_mode is not None:
        mode = payload.telegram_update_mode.strip().lower()
        if mode not in {"polling", "webhook"}:
            raise HTTPException(status_code=400, detail="telegram_update_mode must be polling or webhook")
        updates["TELEGRAM_UPDATE_MODE"] = mode
    if payload.approval_mode is not None:
        mode = payload.approval_mode.strip().lower()
        if mode not in {"manual", "auto"}:
            raise HTTPException(status_code=400, detail="approval_mode must be manual or auto")
        updates["APPROVAL_MODE"] = mode
    if payload.telegram_channel_id is not None:
        updates["TELEGRAM_CHANNEL_ID"] = payload.telegram_channel_id.strip()
    if payload.telegram_channel_url is not None:
        updates["TELEGRAM_CHANNEL_URL"] = payload.telegram_channel_url.strip()
    if payload.telegram_bot_username is not None:
        updates["TELEGRAM_BOT_USERNAME"] = payload.telegram_bot_username.strip()
    if payload.telegram_owner_chat_id is not None:
        updates["TELEGRAM_OWNER_CHAT_ID"] = payload.telegram_owner_chat_id.strip()
    if payload.scrape_account_batch_size is not None:
        updates["SCRAPE_ACCOUNT_BATCH_SIZE"] = str(max(1, int(payload.scrape_account_batch_size)))
    if payload.max_tweets_per_account is not None:
        updates["MAX_TWEETS_PER_ACCOUNT"] = str(max(1, int(payload.max_tweets_per_account)))
    if payload.max_posts_per_hour is not None:
        updates["MAX_POSTS_PER_HOUR"] = str(max(1, int(payload.max_posts_per_hour)))

    _update_env_file(updates)
    current = _refresh_settings()
    return {
        "ok": True,
        "restart_recommended": True,
        "values": {
            "telegram_channel_id": current.telegram_channel_id,
            "telegram_channel_url": current.telegram_channel_url,
            "telegram_bot_username": current.telegram_bot_username,
            "telegram_update_mode": current.telegram_update_mode,
            "telegram_owner_chat_id": current.telegram_owner_chat_id,
            "approval_mode": current.approval_mode,
            "scrape_account_batch_size": current.scrape_account_batch_size,
            "max_tweets_per_account": current.max_tweets_per_account,
            "max_posts_per_hour": current.max_posts_per_hour,
        },
    }


@router.get("/api/publish-targets")
def get_publish_targets(_: str = Depends(require_admin), session: Session = Depends(get_db)) -> dict:
    current = _settings()
    rows = list_publish_targets(session, current)
    actual_channel = None
    actual_channel_error = ""
    default_chat_id = normalize_chat_id(current.telegram_channel_id)
    if default_chat_id and current.telegram_bot_token:
        try:
            actual_channel = TelegramPublisher(current).get_chat_metadata(default_chat_id)
        except Exception as exc:
            actual_channel_error = str(exc)

    return {
        "ok": True,
        "channel_url": current.telegram_channel_url,
        "default_chat_id": default_chat_id,
        "actual_channel": actual_channel,
        "actual_channel_error": actual_channel_error,
        "items": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "label": row.label or "",
                "enabled": row.enabled,
            }
            for row in rows
        ],
    }


@router.post("/api/publish-targets")
def create_publish_target(
    payload: PublishTargetCreatePayload,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    chat_id = normalize_chat_id(payload.chat_id)
    if not chat_id:
        raise HTTPException(status_code=400, detail="chat_id is required")
    existing = session.scalar(select(PublishTarget).where(PublishTarget.chat_id == chat_id))
    if existing is not None:
        raise HTTPException(status_code=409, detail="Publish target already exists")

    row = PublishTarget(
        chat_id=chat_id,
        label=(payload.label or "").strip() or None,
        enabled=payload.enabled,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return {"ok": True, "id": row.id}


@router.patch("/api/publish-targets/{target_id}")
def update_publish_target(
    target_id: int,
    payload: PublishTargetUpdatePayload,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    row = session.get(PublishTarget, target_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Publish target not found")
    if payload.label is not None:
        row.label = payload.label.strip() or None
    if payload.enabled is not None:
        row.enabled = payload.enabled
    session.commit()
    return {"ok": True}


@router.delete("/api/publish-targets/{target_id}")
def delete_publish_target(
    target_id: int,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> dict:
    row = session.get(PublishTarget, target_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Publish target not found")
    session.delete(row)
    session.commit()
    return {"ok": True}


@router.post("/api/tasks/run")
def trigger_pipeline(_: str = Depends(require_admin)) -> dict:
    try:
        job = run_pipeline.delay()
        return {"ok": True, "mode": "celery", "task_id": job.id}
    except Exception:
        result = run_pipeline.run()
        return {"ok": True, "mode": "inline", "result": _jsonable(result)}


@router.get("/api/posts/{tweet_id}/pdf")
def download_post_pdf(
    tweet_id: int,
    _: str = Depends(require_admin),
    session: Session = Depends(get_db),
) -> Response:
    current = _settings()
    tweet = session.scalar(
        select(Tweet)
        .options(
            joinedload(Tweet.account).joinedload(Account.author),
            joinedload(Tweet.category),
            joinedload(Tweet.processed_post),
        )
        .where(Tweet.id == tweet_id)
    )
    if tweet is None or tweet.processed_post is None:
        raise HTTPException(status_code=404, detail="Tweet/post not found")

    target_path = current.reports_dir / f"tweet_{tweet_id}.pdf"
    build_text_pdf(
        output_path=target_path,
        title=f"گزارش پست @{tweet.author_username}",
        subtitle=current.telegram_bot_username,
        body=tweet.processed_post.formatted_text or "",
    )
    return FileResponse(path=target_path, filename=target_path.name, media_type="application/pdf")


@router.get("/api/tasks/{task_id}")
def task_status(task_id: str, _: str = Depends(require_admin)) -> JSONResponse:
    job = run_pipeline.AsyncResult(task_id)
    return JSONResponse(
        {
            "ok": True,
            "task_id": task_id,
            "state": job.state,
            "result": _jsonable(job.result),
        }
    )


router.include_router(miniapp_router)
