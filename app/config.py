from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import List


def _split_csv(raw: str) -> List[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _split_int_csv(raw: str) -> List[int]:
    values: List[int] = []
    for token in _split_csv(raw):
        try:
            values.append(int(token))
        except ValueError:
            continue
    return values


DEFAULT_GEOGRAPHIES = [
    "ایران",
    "اسرائیل",
    "یمن",
    "روسیه و اوکراین",
    "چین",
    "هند و پاکستان",
    "هند و چین",
    "امریکا",
    "اروپا",
]

DEFAULT_TOPICS = [
    "اخبار بروز جنگ ایران",
    "امنیت و روابط بین الملل",
    "سیاست و حکمرانی",
    "اقتصاد و تجارت",
    "انرژی، آب و امنیت غذایی",
    "علم، فناوری و نوآوری",
    "ورزش",
    "فرهنگ و مردم",
    "محیط زیست",
]

DEFAULT_CONTENT_TYPES = [
    "خبر",
    "تحلیل",
    "مصاحبه",
    "آمار و اطلاعات",
]

# key, label, hours
DEFAULT_TIME_RANGES: list[tuple[str, str, int]] = [
    ("live", "در لحظه", 1),
    ("3h", "۳ ساعت اخیر", 3),
    ("24h", "۲۴ ساعت اخیر", 24),
    ("3d", "۳ روز اخیر", 72),
    ("1w", "۱ هفته اخیر", 168),
    ("1m", "۱ ماه اخیر", 720),
]

# name, url, kind(rss|html)
DEFAULT_SOURCES: list[tuple[str, str, str]] = [
    ("Washington Post", "https://feeds.washingtonpost.com/rss/world", "rss"),
    (
        "Reuters",
        "https://news.google.com/rss/search?q=site:reuters.com+world&hl=en-US&gl=US&ceid=US:en",
        "rss",
    ),
    (
        "Spotnik",
        "https://news.google.com/rss/search?q=site:sputnikglobe.com&hl=en-US&gl=US&ceid=US:en",
        "rss",
    ),
    ("Israelhayom", "https://www.israelhayom.com", "html"),
    ("Le Monde diplomatique", "https://mondediplo.com", "html"),
    ("CNN", "http://rss.cnn.com/rss/cnn_world.rss", "rss"),
    ("BBC World News", "https://feeds.bbci.co.uk/news/world/rss.xml", "rss"),
    ("Euro News", "https://www.euronews.com/rss?level=theme&name=news", "rss"),
    ("Fox", "https://moxie.foxnews.com/google-publisher/world.xml", "rss"),
    ("Aljazeera Arabic", "https://www.aljazeera.net/aljazeerarss/ar/news", "rss"),
    ("NYTimes", "https://rss.nytimes.com/services/xml/rss/nyt/World.xml", "rss"),
    ("Axios", "https://api.axios.com/feed/", "rss"),
    ("Clash Report", "https://clashreport.com", "html"),
    ("Middle East Eye", "https://www.middleeasteye.net/rss", "rss"),
    ("Xinhua", "https://english.news.cn/world/index.htm", "html"),
    ("WSJ", "https://feeds.a.dj.com/rss/RSSWorldNews.xml", "rss"),
    ("London Times", "https://www.thetimes.com/world", "html"),
    ("NY Post", "https://nypost.com/world-news/feed/", "rss"),
]

SOURCE_CREDIBILITY_MAP: dict[str, int] = {
    "Reuters": 90,
    "Washington Post": 80,
    "BBC World News": 84,
    "CNN": 76,
    "NYTimes": 84,
    "WSJ": 82,
    "Le Monde diplomatique": 78,
    "Euro News": 74,
    "Axios": 75,
    "Xinhua": 68,
    "Fox": 64,
    "Aljazeera Arabic": 70,
    "Middle East Eye": 62,
    "Spotnik": 55,
    "Clash Report": 57,
    "Israelhayom": 58,
    "London Times": 72,
    "NY Post": 60,
}


@dataclass(slots=True)
class AppConfig:
    bot_token: str
    super_admin_ids: List[int]
    bot_public_tag: str
    bot_api_base: str = ""
    timezone: str = "Asia/Tehran"
    poll_interval_minutes: int = 4
    page_size: int = 5
    database_path: Path = Path("./data/sourceflow.sqlite3")
    reports_dir: Path = Path("./data/reports")
    logo_path: Path | None = None
    pdf_font_path: Path | None = None
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    fetch_timeout_seconds: int = 20
    user_agent: str = "SourceFlowPublisher/1.0"



def load_config() -> AppConfig:
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")

    super_admin_ids = _split_int_csv(os.getenv("SUPER_ADMIN_IDS", ""))
    if not super_admin_ids:
        raise RuntimeError("SUPER_ADMIN_IDS is required (comma-separated Telegram numeric IDs)")

    db_path = Path(os.getenv("DATABASE_PATH", "./data/sourceflow.sqlite3"))
    reports_dir = Path(os.getenv("REPORTS_DIR", "./data/reports"))

    logo_raw = os.getenv("LOGO_PATH", "").strip()
    logo_path = Path(logo_raw) if logo_raw else None

    font_raw = os.getenv("PDF_FONT_PATH", "").strip()
    pdf_font_path = Path(font_raw) if font_raw else None

    cfg = AppConfig(
        bot_token=bot_token,
        super_admin_ids=super_admin_ids,
        bot_public_tag=os.getenv("BOT_PUBLIC_TAG", "@your_bot_username").strip() or "@your_bot_username",
        bot_api_base=os.getenv("BOT_API_BASE", "").strip(),
        timezone=os.getenv("TIMEZONE", "Asia/Tehran").strip(),
        poll_interval_minutes=max(1, int(os.getenv("POLL_INTERVAL_MINUTES", "4"))),
        page_size=max(3, min(10, int(os.getenv("PAGE_SIZE", "5")))),
        database_path=db_path,
        reports_dir=reports_dir,
        logo_path=logo_path,
        pdf_font_path=pdf_font_path,
        openai_api_key=os.getenv("OPENAI_API_KEY"),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
        fetch_timeout_seconds=max(8, int(os.getenv("FETCH_TIMEOUT_SECONDS", "20"))),
        user_agent=os.getenv("HTTP_USER_AGENT", "SourceFlowPublisher/1.0").strip(),
    )

    cfg.database_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    return cfg
