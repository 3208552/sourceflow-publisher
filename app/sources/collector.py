from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Iterable
from urllib.parse import urljoin, urlparse

import feedparser
import httpx
from bs4 import BeautifulSoup
from dateutil import parser as date_parser

from app.config import AppConfig
from app.models import NewsItem, SourceDef

logger = logging.getLogger(__name__)

_IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif")
_VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".m4v")


class SourceCollector:
    def __init__(self, config: AppConfig):
        self.config = config
        self.client = httpx.AsyncClient(
            timeout=config.fetch_timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": config.user_agent},
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def collect(self, sources: Iterable[SourceDef], per_source_limit: int = 14) -> list[NewsItem]:
        merged: list[NewsItem] = []
        for source in sources:
            try:
                kind = (source.kind or "").strip().lower()
                if kind == "rss" or _looks_like_feed(source.url):
                    items = await self._collect_rss(source, per_source_limit)
                    if not items and kind == "rss":
                        items = await self._collect_html(source, per_source_limit)
                else:
                    items = await self._collect_html(source, per_source_limit)
                merged.extend(items)
            except Exception as exc:
                logger.warning("Source failed %s: %s", source.name, exc)
        return merged

    async def _collect_rss(self, source: SourceDef, limit: int) -> list[NewsItem]:
        response = await self.client.get(source.url)
        response.raise_for_status()
        parsed = feedparser.parse(response.text)

        items: list[NewsItem] = []
        for entry in parsed.entries[: limit * 2]:
            title = _strip_html(str(entry.get("title") or "")).strip()
            body = _strip_html(str(entry.get("summary") or entry.get("description") or "")).strip()
            link = str(entry.get("link") or source.url).strip()
            if len(title) < 8:
                continue

            media_url = None
            media_type = None
            media_content = entry.get("media_content") or []
            if media_content and isinstance(media_content, list):
                media_url = str(media_content[0].get("url") or "") or None
                media_type = str(media_content[0].get("type") or "") or None

            if not media_url:
                links = entry.get("links") or []
                for row in links:
                    href = str(row.get("href") or "")
                    ltype = str(row.get("type") or "")
                    if ltype.startswith("image/") or ltype.startswith("video/"):
                        media_url = href
                        media_type = ltype
                        break
                    guessed = _guess_media_type(href)
                    if guessed:
                        media_url = href
                        media_type = guessed
                        break

            if media_url:
                media_url = urljoin(link, media_url)
                if not media_type:
                    media_type = _guess_media_type(media_url)

            ext_id = str(entry.get("id") or entry.get("guid") or link)
            ext_id = ext_id or _sha1(link)
            items.append(
                NewsItem(
                    external_id=ext_id,
                    source_id=source.id,
                    source_name=source.name,
                    source_url=source.url,
                    source_kind="web",
                    title=title,
                    body=body,
                    link=link,
                    published_at=_parse_date(str(entry.get("published") or entry.get("updated") or "")),
                    media_url=media_url,
                    media_type=media_type,
                )
            )
            if len(items) >= limit:
                break
        return items

    async def _collect_html(self, source: SourceDef, limit: int) -> list[NewsItem]:
        response = await self.client.get(source.url)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")
        host = urlparse(source.url).hostname or ""
        seen: set[str] = set()
        items: list[NewsItem] = []

        for a in soup.select("a[href]"):
            raw_title = a.get_text(" ", strip=True)
            title = _strip_html(raw_title)
            if len(title) < 20:
                continue

            href = str(a.get("href") or "").strip()
            if not href or href.startswith("#") or href.startswith("javascript:"):
                continue

            link = urljoin(source.url, href)
            parsed = urlparse(link)
            if host and parsed.hostname and host not in parsed.hostname:
                continue
            if link in seen:
                continue
            seen.add(link)

            media_url = None
            media_type = None
            img = a.find("img")
            if img and img.get("src"):
                media_url = urljoin(link, str(img.get("src")))
                media_type = "image/unknown"

            items.append(
                NewsItem(
                    external_id=f"html:{_sha1(link)}",
                    source_id=source.id,
                    source_name=source.name,
                    source_url=source.url,
                    source_kind="web",
                    title=title[:220],
                    body=title[:500],
                    link=link,
                    published_at=datetime.utcnow(),
                    media_url=media_url,
                    media_type=media_type,
                )
            )
            if len(items) >= limit:
                break
        return items


def _looks_like_feed(url: str) -> bool:
    token = (url or "").lower()
    return any(k in token for k in ["rss", "feed", ".xml"])


def _sha1(value: str) -> str:
    return hashlib.sha1((value or "").encode("utf-8", errors="ignore")).hexdigest()[:24]


def _parse_date(raw: str) -> datetime:
    if not raw:
        return datetime.utcnow()
    try:
        dt = date_parser.parse(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    except Exception:
        return datetime.utcnow()


def _strip_html(text: str) -> str:
    if not text:
        return ""
    soup = BeautifulSoup(text, "html.parser")
    return soup.get_text(" ", strip=True)


def _guess_media_type(url: str) -> str | None:
    token = (url or "").lower()
    if any(token.endswith(ext) for ext in _IMAGE_EXT):
        return "image/unknown"
    if any(token.endswith(ext) for ext in _VIDEO_EXT):
        return "video/unknown"
    return None
