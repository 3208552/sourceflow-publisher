from __future__ import annotations

import hmac
import json
import logging
import time
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.settings import get_settings
from app.db_models import Account, Tweet, VipUser
from app.services.account_loader import seed_accounts_from_file
from app.services.account_preferences import apply_category_preferences, build_account_catalog
from app.services.miniapp_auth import build_miniapp_access_token, verify_miniapp_access_token
from app.services.pipeline import analytics_snapshot
from app.tasks.pipeline import run_pipeline


router = APIRouter()
settings = get_settings()
MINIAPP_TEMPLATE = Path("app/templates/miniapp.html")
logger = logging.getLogger(__name__)


def _miniapp_base_links(*, user_id: int | None = None) -> tuple[str | None, str | None]:
    raw = (settings.telegram_webhook_url or "").strip()
    if not raw:
        return None, None
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return None, None
    query = ""
    if user_id:
        token = build_miniapp_access_token(settings.telegram_bot_token, user_id)
        query = urlencode({"access_token": token})
    miniapp = urlunparse((parsed.scheme, parsed.netloc, "/miniapp", "", query, ""))
    admin = urlunparse((parsed.scheme, parsed.netloc, "/admin", "", "", ""))
    return miniapp, admin


async def _read_payload(request: Request) -> dict:
    try:
        payload = await request.json()
        if isinstance(payload, dict):
            return payload
    except Exception:
        return {}
    return {}


def _extract_init_data(request: Request, payload: dict) -> str:
    for candidate in (
        payload.get("init_data"),
        payload.get("tgWebAppData"),
        request.headers.get("X-Telegram-Init-Data"),
        request.query_params.get("init_data"),
        request.query_params.get("tgWebAppData"),
    ):
        value = str(candidate or "").strip()
        if value:
            return value
    return ""


def _extract_access_token(request: Request, payload: dict) -> str:
    for candidate in (
        payload.get("access_token"),
        payload.get("miniapp_token"),
        request.headers.get("X-SourceFlow-Miniapp-Token"),
        request.query_params.get("access_token"),
        request.query_params.get("miniapp_token"),
    ):
        value = str(candidate or "").strip()
        if value:
            return value
    return ""


def _verify_init_data(init_data: str) -> dict | None:
    if not init_data:
        return None

    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    hash_value = pairs.pop("hash", "")
    if not hash_value:
        return None

    data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", settings.telegram_bot_token.encode("utf-8"), sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), sha256).hexdigest()
    if not hmac.compare_digest(calculated_hash, hash_value):
        return None

    auth_date_raw = pairs.get("auth_date", "0")
    try:
        auth_date = int(auth_date_raw)
    except ValueError:
        auth_date = 0
    if auth_date:
        now = int(time.time())
        if abs(now - auth_date) > 3600:
            return None

    user_payload: dict = {}
    raw_user = pairs.get("user", "")
    if raw_user:
        try:
            parsed_user = json.loads(raw_user)
            if isinstance(parsed_user, dict):
                user_payload = parsed_user
        except Exception:
            user_payload = {}

    return {
        "auth_date": auth_date,
        "user": user_payload,
        "raw": pairs,
    }


async def _require_miniapp_access(request: Request, session: Session) -> tuple[dict, int, bool]:
    payload = await _read_payload(request)
    verified = _verify_init_data(_extract_init_data(request, payload))
    user: dict = {}
    user_id = 0
    auth_mode = "init_data"
    if verified:
        user = verified.get("user") or {}
        user_id = int(user.get("id") or 0)
        if not user_id:
            raise HTTPException(status_code=401, detail="invalid_user")
    else:
        auth_mode = "access_token"
        user_id = int(verify_miniapp_access_token(settings.telegram_bot_token, _extract_access_token(request, payload)) or 0)
        if not user_id:
            raise HTTPException(status_code=401, detail="invalid_init_data")
        user = {}

    is_super_admin = user_id in settings.super_admin_user_ids
    is_vip = session.scalar(
        select(VipUser).where(
            VipUser.telegram_user_id == user_id,
            VipUser.is_active.is_(True),
        )
    )
    if not is_super_admin and is_vip is None:
        raise HTTPException(status_code=403, detail="not_allowed")
    logger.info("Miniapp auth ok user_id=%s mode=%s", user_id, auth_mode)
    return user, user_id, is_super_admin


def _recent_items(session: Session) -> list[dict]:
    rows = session.scalars(
        select(Tweet)
        .options(
            joinedload(Tweet.account),
            joinedload(Tweet.category),
            joinedload(Tweet.processed_post),
        )
        .order_by(Tweet.original_created_at.desc())
        .limit(8)
    ).unique().all()

    items: list[dict] = []
    for row in rows:
        text = (row.edited_text or row.translated_text or row.cleaned_text or row.raw_text or "").strip()
        status = row.processed_post.status if row.processed_post else row.status
        items.append(
            {
                "handle": f"@{row.author_username}",
                "category": row.account.category_label if row.account else "",
                "status": status,
                "link": row.link,
                "text": text[:260] + ("..." if len(text) > 260 else ""),
            }
        )
    return items


@router.get("/miniapp", response_class=HTMLResponse)
def miniapp_page() -> str:
    return MINIAPP_TEMPLATE.read_text(encoding="utf-8")


@router.post("/api/miniapp/bootstrap")
async def miniapp_bootstrap(request: Request, session: Session = Depends(get_db)) -> JSONResponse:
    user, user_id, is_super_admin = await _require_miniapp_access(request, session)
    miniapp_link, admin_link = _miniapp_base_links(user_id=user_id)
    analytics = analytics_snapshot(session)
    catalog = build_account_catalog(session)
    return JSONResponse(
        {
            "ok": True,
            "user": {
                "id": user_id,
                "username": user.get("username"),
                "first_name": user.get("first_name"),
                "is_super_admin": is_super_admin,
            },
            "links": {
                "channel_url": settings.telegram_channel_url,
                "admin_url": admin_link,
                "miniapp_url": miniapp_link,
            },
            "analytics": analytics,
            "accounts": {
                "total": catalog["summary"]["total"],
                "scrape_enabled": catalog["summary"]["scrape_enabled"],
                "publish_enabled": catalog["summary"]["publish_enabled"],
                "categories_total": catalog["summary"]["categories"],
                "seed_path": str(settings.accounts_seed_path),
                "categories": catalog["categories"],
                "items": catalog["items"],
            },
            "recent_items": _recent_items(session),
        }
    )


@router.post("/api/miniapp/run-pipeline")
async def miniapp_run_pipeline(request: Request, session: Session = Depends(get_db)) -> JSONResponse:
    _, user_id, _ = await _require_miniapp_access(request, session)
    try:
        job = run_pipeline.delay()
        return JSONResponse(
            {
                "ok": True,
                "mode": "celery",
                "task_id": job.id,
                "requested_by": user_id,
            }
        )
    except Exception:
        result = run_pipeline.run()
        return JSONResponse(
            {
                "ok": True,
                "mode": "inline",
                "result": result if isinstance(result, dict) else str(result),
                "requested_by": user_id,
            }
        )


@router.post("/api/miniapp/sync-accounts")
async def miniapp_sync_accounts(request: Request, session: Session = Depends(get_db)) -> JSONResponse:
    _, user_id, _ = await _require_miniapp_access(request, session)
    inserted = seed_accounts_from_file(session, settings.accounts_seed_path)
    session.commit()
    total_accounts = int(session.scalar(select(func.count(Account.id))) or 0)
    return JSONResponse(
        {
            "ok": True,
            "requested_by": user_id,
            "seeded": inserted,
            "total_accounts": total_accounts,
            "seed_path": str(settings.accounts_seed_path),
        }
    )


@router.post("/api/miniapp/account-catalog")
async def miniapp_account_catalog(request: Request, session: Session = Depends(get_db)) -> JSONResponse:
    _, _, _ = await _require_miniapp_access(request, session)
    return JSONResponse({"ok": True, **build_account_catalog(session)})


@router.post("/api/miniapp/account-publish-toggle")
async def miniapp_account_publish_toggle(request: Request, session: Session = Depends(get_db)) -> JSONResponse:
    _, user_id, _ = await _require_miniapp_access(request, session)
    payload = await _read_payload(request)
    try:
        account_id = int(payload.get("account_id") or 0)
    except (TypeError, ValueError):
        account_id = 0
    if account_id <= 0:
        raise HTTPException(status_code=400, detail="invalid_account_id")
    if "publish_enabled" not in payload:
        raise HTTPException(status_code=400, detail="publish_enabled_is_required")
    row = session.get(Account, account_id)
    if row is None:
        raise HTTPException(status_code=404, detail="account_not_found")
    row.publish_enabled = bool(payload.get("publish_enabled"))
    session.commit()
    return JSONResponse(
        {
            "ok": True,
            "requested_by": user_id,
            "account_id": row.id,
            "handle": row.handle,
            "publish_enabled": row.publish_enabled,
        }
    )


@router.post("/api/miniapp/category-publish-toggle")
async def miniapp_category_publish_toggle(request: Request, session: Session = Depends(get_db)) -> JSONResponse:
    _, user_id, _ = await _require_miniapp_access(request, session)
    payload = await _read_payload(request)
    category_label = str(payload.get("category_label") or "").strip()
    if not category_label:
        raise HTTPException(status_code=400, detail="category_label_is_required")
    if "publish_enabled" not in payload:
        raise HTTPException(status_code=400, detail="publish_enabled_is_required")
    updated = apply_category_preferences(
        session,
        category_label=category_label,
        publish_enabled=bool(payload.get("publish_enabled")),
    )
    if updated <= 0:
        raise HTTPException(status_code=404, detail="category_not_found")
    session.commit()
    return JSONResponse(
        {
            "ok": True,
            "requested_by": user_id,
            "category_label": category_label,
            "publish_enabled": bool(payload.get("publish_enabled")),
            "updated": updated,
        }
    )
