from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import get_settings
from app.db_models import Base


settings = get_settings()

engine = create_engine(
    settings.database_url,
    future=True,
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, future=True)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    _ensure_schema_updates()


def _ensure_schema_updates() -> None:
    inspector = inspect(engine)
    try:
        account_columns = {column["name"] for column in inspector.get_columns("accounts")}
    except Exception:
        return

    statements: list[str] = []
    dialect_name = engine.dialect.name
    if "publish_enabled" not in account_columns:
        default_value = "TRUE" if dialect_name == "postgresql" else "1"
        statements.append(f"ALTER TABLE accounts ADD COLUMN publish_enabled BOOLEAN NOT NULL DEFAULT {default_value}")
        if dialect_name in {"postgresql", "sqlite"}:
            statements.append("CREATE INDEX IF NOT EXISTS ix_accounts_publish_enabled ON accounts (publish_enabled)")

    if not statements:
        return

    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))


def get_db() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
