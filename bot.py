from __future__ import annotations

import asyncio

from app.bot.runtime import get_bot_runtime
from app.core.settings import get_settings
from app.runtime import initialize_runtime


async def main() -> None:
    settings = initialize_runtime()
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")

    if settings.telegram_update_mode == "webhook":
        await asyncio.Event().wait()

    runtime = get_bot_runtime()
    await runtime.bot.delete_webhook(drop_pending_updates=False)
    await runtime.dispatcher.start_polling(
        runtime.bot,
        polling_timeout=settings.bot_polling_timeout_seconds,
    )


if __name__ == "__main__":
    asyncio.run(main())
