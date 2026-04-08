from __future__ import annotations

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, joinedload

from app.db_models import Account
from app.services.formatter import build_author_summary


def serialize_account(account: Account) -> dict:
    author = account.author
    return {
        "id": account.id,
        "handle": account.handle,
        "category_label": account.category_label,
        "enabled": account.enabled,
        "publish_enabled": account.publish_enabled,
        "priority": account.priority,
        "display_name": account.display_name or "",
        "author_name": author.name if author else "",
        "author_summary": build_author_summary(author) if author else "",
    }


def list_accounts(session: Session) -> list[Account]:
    return session.scalars(
        select(Account)
        .options(joinedload(Account.author))
        .order_by(Account.category_label.asc(), Account.priority.desc(), Account.handle.asc())
    ).all()


def list_account_category_stats(session: Session) -> list[dict]:
    rows = session.execute(
        select(
            Account.category_label.label("label"),
            func.count(Account.id).label("total"),
            func.sum(case((Account.enabled.is_(True), 1), else_=0)).label("scrape_enabled"),
            func.sum(case((Account.publish_enabled.is_(True), 1), else_=0)).label("publish_enabled"),
        )
        .group_by(Account.category_label)
        .order_by(func.count(Account.id).desc(), Account.category_label.asc())
    ).all()
    return [
        {
            "label": row.label or "بدون دسته",
            "total": int(row.total or 0),
            "scrape_enabled": int(row.scrape_enabled or 0),
            "publish_enabled": int(row.publish_enabled or 0),
        }
        for row in rows
    ]


def build_account_catalog(session: Session) -> dict:
    rows = list_accounts(session)
    categories = list_account_category_stats(session)
    total = len(rows)
    scrape_enabled = sum(1 for row in rows if row.enabled)
    publish_enabled = sum(1 for row in rows if row.publish_enabled)
    return {
        "summary": {
            "total": total,
            "scrape_enabled": scrape_enabled,
            "publish_enabled": publish_enabled,
            "categories": len(categories),
        },
        "categories": categories,
        "items": [serialize_account(row) for row in rows],
    }


def apply_category_preferences(
    session: Session,
    *,
    category_label: str,
    enabled: bool | None = None,
    publish_enabled: bool | None = None,
) -> int:
    rows = session.scalars(select(Account).where(Account.category_label == category_label)).all()
    for row in rows:
        if enabled is not None:
            row.enabled = enabled
        if publish_enabled is not None:
            row.publish_enabled = publish_enabled
    return len(rows)
