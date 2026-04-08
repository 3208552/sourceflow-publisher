from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.db_models import PublishTarget


def normalize_chat_id(raw: str) -> str:
    return str(raw or "").strip()


def ensure_default_publish_target(session: Session, settings: Settings) -> None:
    chat_id = normalize_chat_id(settings.telegram_channel_id)
    if not chat_id:
        return

    row = session.scalar(select(PublishTarget).where(PublishTarget.chat_id == chat_id))
    if row is not None:
        return

    session.add(
        PublishTarget(
            chat_id=chat_id,
            label="کانال اصلی",
            enabled=True,
        )
    )
    session.flush()


def list_publish_targets(session: Session, settings: Settings) -> list[PublishTarget]:
    ensure_default_publish_target(session, settings)
    return session.scalars(select(PublishTarget).order_by(PublishTarget.id.asc())).all()


def resolve_publish_chat_ids(session: Session, settings: Settings) -> list[str]:
    rows = [
        row.chat_id
        for row in list_publish_targets(session, settings)
        if row.enabled and normalize_chat_id(row.chat_id)
    ]
    if rows:
        return rows

    fallback = normalize_chat_id(settings.telegram_channel_id)
    return [fallback] if fallback else []
