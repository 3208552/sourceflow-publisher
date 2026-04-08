from __future__ import annotations

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.config import AppConfig
from app.services.engine import NewsEngine

logger = logging.getLogger(__name__)


def setup_scheduler(config: AppConfig, engine: NewsEngine) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=config.timezone)

    async def refresh_job() -> None:
        total, inserted = await engine.refresh_once()
        warmed = await engine.warm_translate_batch(max_items=6)
        logger.info("Refresh cycle: total=%s inserted=%s warm=%s", total, inserted, warmed)

    scheduler.add_job(refresh_job, "interval", minutes=config.poll_interval_minutes, id="refresh_news", replace_existing=True)
    return scheduler
