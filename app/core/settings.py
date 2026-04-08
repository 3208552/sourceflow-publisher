from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv


load_dotenv()


def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y"}


def _get_int(name: str, default: int, *, minimum: int | None = None) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    return value


def _get_csv(name: str) -> list[str]:
    raw = os.getenv(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(slots=True)
class Settings:
    app_name: str
    env: str
    log_level: str
    timezone: str
    language: str
    database_url: str
    redis_url: str
    data_dir: Path
    media_dir: Path
    reports_dir: Path
    accounts_seed_path: Path
    poll_interval_minutes: int
    scrape_account_batch_size: int
    max_tweets_per_account: int
    max_posts_per_hour: int
    approval_mode: str
    telegram_bot_token: str
    telegram_update_mode: str
    telegram_channel_id: str
    telegram_channel_url: str
    telegram_bot_username: str
    telegram_webhook_url: str
    telegram_webhook_secret: str
    telegram_webhook_certificate_path: str
    telegram_owner_chat_id: str
    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    gemini_api_key: str
    gemini_model: str
    admin_username: str
    admin_password: str
    vip_access_password: str
    vip_allowed_user_ids: list[int]
    super_admin_user_ids: list[int]
    bot_polling_timeout_seconds: int
    backend_host: str
    backend_port: int
    auto_seed_accounts: bool

    @property
    def deepseek_enabled(self) -> bool:
        return bool(self.deepseek_api_key)

    @property
    def gemini_enabled(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def telegram_webhook_enabled(self) -> bool:
        return (
            self.telegram_update_mode == "webhook"
            and bool(self.telegram_bot_token)
            and bool(self.telegram_webhook_url)
        )

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    root = Path(os.getenv("DATA_DIR", "./data")).resolve()
    media_dir = Path(os.getenv("MEDIA_DIR", str(root / "media"))).resolve()
    reports_dir = Path(os.getenv("REPORTS_DIR", str(root / "reports"))).resolve()
    seed_path = Path(os.getenv("ACCOUNTS_SEED_PATH", "./app/seed/accounts_seed.txt")).resolve()

    vip_allowed = []
    for token in _get_csv("VIP_ALLOWED_USER_IDS"):
        try:
            vip_allowed.append(int(token))
        except ValueError:
            continue

    super_admins = []
    for token in _get_csv("SUPER_ADMIN_USER_IDS"):
        try:
            super_admins.append(int(token))
        except ValueError:
            continue

    settings = Settings(
        app_name=os.getenv("APP_NAME", "SourceFlow Publisher").strip() or "SourceFlow Publisher",
        env=os.getenv("APP_ENV", "development").strip() or "development",
        log_level=os.getenv("LOG_LEVEL", "INFO").strip() or "INFO",
        timezone=os.getenv("TIMEZONE", "Asia/Tehran").strip() or "Asia/Tehran",
        language=os.getenv("APP_LANGUAGE", "fa").strip() or "fa",
        database_url=(
            os.getenv("DATABASE_URL", "postgresql+psycopg://sourceflow:sourceflow@postgres:5432/sourceflow").strip()
            or "postgresql+psycopg://sourceflow:sourceflow@postgres:5432/sourceflow"
        ),
        redis_url=os.getenv("REDIS_URL", "redis://redis:6379/0").strip() or "redis://redis:6379/0",
        data_dir=root,
        media_dir=media_dir,
        reports_dir=reports_dir,
        accounts_seed_path=seed_path,
        poll_interval_minutes=_get_int("SCRAPE_INTERVAL_MINUTES", 5, minimum=1),
        scrape_account_batch_size=_get_int("SCRAPE_ACCOUNT_BATCH_SIZE", 30, minimum=1),
        max_tweets_per_account=_get_int("MAX_TWEETS_PER_ACCOUNT", 6, minimum=1),
        max_posts_per_hour=_get_int("MAX_POSTS_PER_HOUR", 20, minimum=1),
        approval_mode=os.getenv("APPROVAL_MODE", "manual").strip().lower() or "manual",
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_update_mode=os.getenv("TELEGRAM_UPDATE_MODE", "polling").strip().lower() or "polling",
        telegram_channel_id=os.getenv("TELEGRAM_CHANNEL_ID", "").strip(),
        telegram_channel_url=os.getenv("TELEGRAM_CHANNEL_URL", "").strip(),
        telegram_bot_username=os.getenv("TELEGRAM_BOT_USERNAME", "@your_bot_username").strip() or "@your_bot_username",
        telegram_webhook_url=os.getenv("TELEGRAM_WEBHOOK_URL", "").strip(),
        telegram_webhook_secret=os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip(),
        telegram_webhook_certificate_path=os.getenv("TELEGRAM_WEBHOOK_CERTIFICATE_PATH", "").strip(),
        telegram_owner_chat_id=os.getenv("TELEGRAM_OWNER_CHAT_ID", "").strip(),
        deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
        deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip()
        or "https://api.deepseek.com",
        deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip() or "deepseek-chat",
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash",
        admin_username=os.getenv("ADMIN_USERNAME", "admin").strip() or "admin",
        admin_password=os.getenv("ADMIN_PASSWORD", "change-me").strip() or "change-me",
        vip_access_password=os.getenv("VIP_ACCESS_PASSWORD", "").strip(),
        vip_allowed_user_ids=vip_allowed,
        super_admin_user_ids=super_admins,
        bot_polling_timeout_seconds=_get_int("BOT_POLLING_TIMEOUT_SECONDS", 25, minimum=10),
        backend_host=os.getenv("BACKEND_HOST", "0.0.0.0").strip() or "0.0.0.0",
        backend_port=_get_int("BACKEND_PORT", 8000, minimum=1),
        auto_seed_accounts=_get_bool("AUTO_SEED_ACCOUNTS", True),
    )
    settings.ensure_dirs()
    return settings


def reload_settings() -> Settings:
    load_dotenv(override=True)
    get_settings.cache_clear()
    return get_settings()
