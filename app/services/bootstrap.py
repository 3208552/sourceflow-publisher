from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.db_models import Category
from app.services.account_loader import seed_accounts_from_file
from app.services.classification import CATEGORY_DEFINITIONS
from app.services.publish_targets import ensure_default_publish_target


def _dialect_insert(session: Session, model):
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else "postgresql"
    if dialect_name == "sqlite":
        return sqlite_insert(model)
    return pg_insert(model)


def bootstrap_reference_data(session: Session, settings: Settings) -> dict[str, int]:
    category_count = 0
    for item in CATEGORY_DEFINITIONS:
        category_insert = _dialect_insert(session, Category)
        result = session.execute(
            category_insert
            .values(slug=item.slug, title_fa=item.title_fa, hashtag=item.hashtag)
            .on_conflict_do_nothing(index_elements=[Category.slug])
            .returning(Category.id)
        )
        inserted_category_id = result.scalar_one_or_none()
        existing = session.scalar(select(Category).where(Category.slug == item.slug))
        if inserted_category_id is not None:
            category_count += 1
        elif existing is not None:
            existing.title_fa = item.title_fa
            existing.hashtag = item.hashtag

    account_count = 0
    if settings.auto_seed_accounts:
        account_count = seed_accounts_from_file(session, settings.accounts_seed_path)

    ensure_default_publish_target(session, settings)

    return {"categories": category_count, "accounts": account_count}
