from __future__ import annotations

from celery import Celery

from app.core.settings import get_settings


settings = get_settings()

celery = Celery("sourceflow", broker=settings.redis_url, backend=settings.redis_url)
celery.conf.update(
    timezone=settings.timezone,
    enable_utc=True,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    beat_schedule={
        "pipeline-every-five-minutes": {
            "task": "run_pipeline",
            "schedule": settings.poll_interval_minutes * 60,
        }
    },
)
celery.autodiscover_tasks(["app.tasks"])

# Ensure task modules are imported when the worker starts.
import app.tasks.pipeline as _pipeline  # noqa: E402,F401
