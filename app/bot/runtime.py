from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from aiogram import Bot, Dispatcher

from app.bot.dispatcher import build_bot_router
from app.core.settings import get_settings


@dataclass(slots=True)
class BotRuntime:
    bot: Bot
    dispatcher: Dispatcher


@lru_cache(maxsize=1)
def get_bot_runtime() -> BotRuntime:
    settings = get_settings()
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")

    bot = Bot(token=settings.telegram_bot_token)
    dispatcher = Dispatcher()
    dispatcher.include_router(build_bot_router(settings))
    return BotRuntime(bot=bot, dispatcher=dispatcher)
