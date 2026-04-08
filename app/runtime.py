from __future__ import annotations

import logging

from app.core.database import init_db, session_scope
from app.core.settings import Settings, get_settings
from app.services.bootstrap import bootstrap_reference_data


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )


def initialize_runtime() -> Settings:
    settings = get_settings()
    configure_logging(settings.log_level)
    init_db()
    with session_scope() as session:
        bootstrap_reference_data(session, settings)
    return settings
