from __future__ import annotations

import logging
from datetime import datetime, timezone

from celery.utils.log import get_task_logger
from sqlalchemy import func, or_, select

from app.collectors import TwitterCollector
from app.core.database import session_scope
from app.core.settings import get_settings
from app.db_models import Account, ProcessedPost, Tweet
from app.services.editor import EditingService
from app.runtime import initialize_runtime
from app.services.media import MediaStorageService
from app.services.pipeline import (
    ai_edit_content as ai_edit_service,
    classify_topics as classify_topics_service,
    clean_text_content as clean_text_service,
    filter_content as filter_content_service,
    prepare_posts as prepare_posts_service,
    publish_queued_posts,
    translate_content as translate_content_service,
    upsert_tweet,
)
from app.services.telegram import TelegramPublisher
from app.services.translation import TranslationService
from app.tasks.celery_app import celery


logger = get_task_logger(__name__)


def _settings():
    return get_settings()


def _bootstrap() -> None:
    initialize_runtime()
    logging.getLogger("snscrape").setLevel(logging.WARNING)


def _select_accounts_for_cycle(session) -> list[Account]:
    settings = _settings()
    return session.scalars(
        select(Account)
        .where(Account.enabled.is_(True))
        .order_by(
            Account.last_scraped_at.asc().nullsfirst(),
            Account.priority.desc(),
            Account.id.asc(),
        )
        .limit(settings.scrape_account_batch_size)
    ).all()


@celery.task(name="scrape_accounts")
def scrape_accounts() -> dict[str, int]:
    _bootstrap()
    settings = _settings()
    collector = TwitterCollector()
    inserted = 0
    scanned = 0
    failed = 0
    blocked_failures = 0
    aborted = False

    with session_scope() as session:
        enabled_total = int(session.scalar(select(func.count(Account.id)).where(Account.enabled.is_(True))) or 0)
        accounts = _select_accounts_for_cycle(session)
        for account in accounts:
            try:
                tweets = collector.scrape_account(account.handle, limit=settings.max_tweets_per_account)
            except Exception as exc:
                failed += 1
                error_parts = [str(exc)]
                nested_errors = getattr(exc, "errors", None)
                if nested_errors:
                    error_parts.extend(str(item) for item in nested_errors if item)
                error_text = " | ".join(part for part in error_parts if part)
                if "blocked (404)" in error_text.lower():
                    blocked_failures += 1
                else:
                    blocked_failures = 0
                logger.warning("scrape_account failed handle=@%s error=%s", account.handle, error_text)
                account.last_scraped_at = datetime.now(timezone.utc)
                if blocked_failures >= 3 or failed >= 3:
                    aborted = True
                    logger.error("Aborting scrape cycle after repeated scrape failures")
                    break
                continue

            blocked_failures = 0
            scanned += len(tweets)
            for row in tweets:
                existing = session.scalar(
                    select(Tweet).where(
                        or_(
                            Tweet.external_id == row.external_id,
                            Tweet.link == row.link,
                        )
                    )
                )
                if existing is None:
                    upsert_tweet(session, account, row)
                    inserted += 1
            account.last_scraped_at = datetime.now(timezone.utc)

    result = {
        "accounts": len(accounts) if "accounts" in locals() else 0,
        "enabled_total": enabled_total if "enabled_total" in locals() else 0,
        "batch_size": settings.scrape_account_batch_size,
        "scanned": scanned,
        "inserted": inserted,
        "failed": failed,
        "aborted": int(aborted),
    }
    logger.info("scrape_accounts result=%s", result)
    return result


@celery.task(name="filter_content")
def filter_content() -> dict[str, int]:
    _bootstrap()
    with session_scope() as session:
        kept = filter_content_service(session)
    result = {"kept": kept}
    logger.info("filter_content result=%s", result)
    return result


@celery.task(name="translate_content")
def translate_content() -> dict[str, int]:
    _bootstrap()
    settings = _settings()
    translator = TranslationService(settings)
    with session_scope() as session:
        translated = translate_content_service(session, settings, translator)
    result = {"translated": translated}
    logger.info("translate_content result=%s", result)
    return result


@celery.task(name="clean_text")
def clean_text() -> dict[str, int]:
    _bootstrap()
    with session_scope() as session:
        cleaned = clean_text_service(session)
    result = {"cleaned": cleaned}
    logger.info("clean_text result=%s", result)
    return result


@celery.task(name="ai_edit")
def ai_edit() -> dict[str, int]:
    _bootstrap()
    settings = _settings()
    editor = EditingService(settings)
    with session_scope() as session:
        edited = ai_edit_service(session, editor)
    result = {"edited": edited}
    logger.info("ai_edit result=%s", result)
    return result


@celery.task(name="classify_topics")
def classify_topics() -> dict[str, int]:
    _bootstrap()
    with session_scope() as session:
        classified = classify_topics_service(session)
    result = {"classified": classified}
    logger.info("classify_topics result=%s", result)
    return result


@celery.task(name="prepare_post")
def prepare_post() -> dict[str, int]:
    _bootstrap()
    settings = _settings()
    with session_scope() as session:
        prepared = prepare_posts_service(session, settings)
    result = {"prepared": prepared}
    logger.info("prepare_post result=%s", result)
    return result


@celery.task(name="publish_telegram")
def publish_telegram() -> dict[str, int]:
    _bootstrap()
    settings = _settings()
    publisher = TelegramPublisher(settings)
    media_storage = MediaStorageService(settings)

    with session_scope() as session:
        try:
            published = publish_queued_posts(session, settings, publisher, media_storage)
        except Exception as exc:
            logger.exception("publish_telegram failed: %s", exc)
            queued = session.scalars(
                select(ProcessedPost)
                .where(ProcessedPost.status == "queued")
                .limit(10)
            ).all()
            for row in queued:
                row.status = "failed"
                row.failure_reason = str(exc)
            published = 0
    result = {"published": published}
    logger.info("publish_telegram result=%s", result)
    return result


@celery.task(name="run_pipeline")
def run_pipeline() -> dict[str, dict[str, int]]:
    _bootstrap()

    def _run_step(name: str, task) -> dict[str, int | bool | str]:
        try:
            payload = task.run()
        except Exception as exc:
            logger.exception("%s failed: %s", name, exc)
            return {"ok": False, "error": str(exc)}
        if isinstance(payload, dict):
            return {"ok": True, **payload}
        return {"ok": True, "result": str(payload)}

    result = {
        "scrape_accounts": _run_step("scrape_accounts", scrape_accounts),
        "filter_content": _run_step("filter_content", filter_content),
        "translate_content": _run_step("translate_content", translate_content),
        "clean_text": _run_step("clean_text", clean_text),
        "ai_edit": _run_step("ai_edit", ai_edit),
        "classify_topics": _run_step("classify_topics", classify_topics),
        "prepare_post": _run_step("prepare_post", prepare_post),
        "publish_telegram": _run_step("publish_telegram", publish_telegram),
    }
    logger.info("run_pipeline result=%s", result)
    return result
