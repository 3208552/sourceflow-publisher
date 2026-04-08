from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from app.api.routes import router
from app.core.settings import get_settings
from app.runtime import initialize_runtime


logger = logging.getLogger(__name__)


async def run_startup_step(label: str, coro, *, timeout_seconds: float) -> None:
    try:
        await asyncio.wait_for(coro, timeout=timeout_seconds)
    except Exception as exc:
        logger.warning("Startup step failed: %s (%s)", label, exc)


async def configure_telegram_webhook() -> None:
    settings = initialize_runtime()
    if not settings.telegram_webhook_enabled:
        return

    endpoint = f"https://api.telegram.org/bot{settings.telegram_bot_token}/setWebhook"
    data = {
        "url": settings.telegram_webhook_url,
        "secret_token": settings.telegram_webhook_secret,
        "allowed_updates": json.dumps(["message", "callback_query"]),
        "drop_pending_updates": "false",
    }

    cert_path = Path(settings.telegram_webhook_certificate_path) if settings.telegram_webhook_certificate_path else None
    if cert_path and cert_path.exists():
        with cert_path.open("rb") as cert_file:
            files = {"certificate": (cert_path.name, cert_file, "application/x-pem-file")}
            async with httpx.AsyncClient(timeout=60.0) as client:
                response = await client.post(endpoint, data=data, files=files)
    else:
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(endpoint, data=data)

    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram setWebhook failed: {payload}")
    logger.info("Telegram webhook configured url=%s", settings.telegram_webhook_url)


async def run_polling_bot() -> None:
    settings = get_settings()
    from app.bot.runtime import get_bot_runtime

    runtime = get_bot_runtime()
    await runtime.bot.delete_webhook(drop_pending_updates=False)
    logger.info("Telegram polling started inside backend process")
    await runtime.dispatcher.start_polling(
        runtime.bot,
        polling_timeout=settings.bot_polling_timeout_seconds,
    )


def create_app() -> FastAPI:
    app = FastAPI(title="SourceFlow Publisher Admin", version="1.0.0")
    app.state.bot_polling_task = None

    @app.on_event("startup")
    async def on_startup() -> None:
        settings = initialize_runtime()
        if settings.telegram_bot_token:
            from app.bot.dispatcher import sync_bot_commands
            from app.bot.runtime import get_bot_runtime

            runtime = get_bot_runtime()
            if settings.telegram_update_mode == "webhook":
                await run_startup_step("configure_telegram_webhook", configure_telegram_webhook(), timeout_seconds=20.0)
            elif app.state.bot_polling_task is None:
                async def polling_wrapper() -> None:
                    try:
                        await run_polling_bot()
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning("Telegram polling stopped: %s", exc)

                app.state.bot_polling_task = asyncio.create_task(
                    polling_wrapper(),
                    name="telegram-polling",
                )
            await run_startup_step(
                "sync_default_bot_commands",
                sync_bot_commands(runtime.bot, include_vip=False),
                timeout_seconds=10.0,
            )
            if settings.telegram_owner_chat_id.isdigit():
                await run_startup_step(
                    "sync_owner_bot_commands",
                    sync_bot_commands(
                        runtime.bot,
                        user_id=int(settings.telegram_owner_chat_id),
                        include_vip=True,
                    ),
                    timeout_seconds=10.0,
                )
            for super_admin_id in settings.super_admin_user_ids:
                await run_startup_step(
                    f"sync_super_admin_{super_admin_id}",
                    sync_bot_commands(
                        runtime.bot,
                        user_id=super_admin_id,
                        include_vip=True,
                    ),
                    timeout_seconds=10.0,
                )

    @app.on_event("shutdown")
    async def on_shutdown() -> None:
        polling_task = getattr(app.state, "bot_polling_task", None)
        if polling_task is not None:
            polling_task.cancel()
            with suppress(asyncio.CancelledError):
                await polling_task
            app.state.bot_polling_task = None

        settings = initialize_runtime()
        if settings.telegram_bot_token:
            from app.bot.runtime import get_bot_runtime

            runtime = get_bot_runtime()
            await runtime.bot.session.close()

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse(url="/admin")

    app.include_router(router)
    return app


app = create_app()
