from __future__ import annotations

from app.runtime import initialize_runtime
from app.tasks.celery_app import celery


if __name__ == "__main__":
    initialize_runtime()
    celery.worker_main(["worker", "--beat", "--loglevel=INFO"])
