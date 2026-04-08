from __future__ import annotations

import logging
import re
from dataclasses import asdict
from datetime import timezone

import feedparser
import httpx
from bs4 import BeautifulSoup
from dateutil import parser as date_parser

from app.schemas import CollectedMedia, CollectedTweet
from app.services.filtering import has_meaningful_content

try:
    import snscrape.modules.twitter as sntwitter
except Exception:
    sntwitter = None


logger = logging.getLogger(__name__)


class TwitterCollector:
    RSS_MIRRORS: tuple[str, ...] = ("https://nitter.net",)
    USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123 Safari/537.36"

    def scrape_account(self, handle: str, limit: int = 5) -> list[CollectedTweet]:
        normalized = handle.lstrip("@")
        try:
            return self._scrape_with_snscrape(normalized, limit)
        except Exception as exc:
            logger.warning("snscrape failed for @%s, using RSS fallback: %s", normalized, exc)
            return self._scrape_with_rss(normalized, limit)

    def _scrape_with_snscrape(self, normalized: str, limit: int) -> list[CollectedTweet]:
        if sntwitter is None:
            raise RuntimeError("snscrape is not available")
        scraper = sntwitter.TwitterUserScraper(normalized)
        collected: list[CollectedTweet] = []

        for tweet in scraper.get_items():
            text = str(getattr(tweet, "rawContent", None) or getattr(tweet, "renderedContent", None) or "").strip()
            if not text:
                continue

            media_items = self._extract_media(tweet)
            author = getattr(tweet, "user", None)
            author_username = str(getattr(author, "username", None) or normalized).strip()
            author_display_name = str(
                getattr(author, "displayname", None)
                or getattr(author, "displayName", None)
                or author_username
            ).strip()
            profile_image_url = str(getattr(author, "profileImageUrl", None) or "").strip()
            link = str(getattr(tweet, "url", None) or f"https://x.com/{author_username}/status/{tweet.id}")

            collected.append(
                CollectedTweet(
                    external_id=str(tweet.id),
                    handle=normalized,
                    author_username=author_username,
                    author_display_name=author_display_name,
                    text=text,
                    link=link,
                    created_at=tweet.date,
                    media=media_items,
                    raw_payload={
                        "like_count": getattr(tweet, "likeCount", None),
                        "retweet_count": getattr(tweet, "retweetCount", None),
                        "reply_count": getattr(tweet, "replyCount", None),
                        "lang": getattr(tweet, "lang", None),
                        "hashtags": list(getattr(tweet, "hashtags", None) or []),
                        "author_display_name": author_display_name,
                        "author_profile_image_url": profile_image_url,
                        "media": [asdict(item) for item in media_items],
                    },
                )
            )
            if len(collected) >= limit:
                break

        return collected

    def _scrape_with_rss(self, normalized: str, limit: int) -> list[CollectedTweet]:
        errors: list[str] = []
        for base_url in self.RSS_MIRRORS:
            feed_url = f"{base_url.rstrip('/')}/{normalized}/rss"
            try:
                with httpx.Client(timeout=25.0, follow_redirects=True, headers={"User-Agent": self.USER_AGENT}) as client:
                    response = client.get(feed_url)
                    response.raise_for_status()
                parsed = feedparser.parse(response.text)
                entries = list(parsed.entries or [])
                if not entries:
                    errors.append(f"{feed_url}: empty feed")
                    continue

                rows: list[CollectedTweet] = []
                for entry in entries[: limit * 2]:
                    tweet = self._entry_to_tweet(normalized, entry)
                    if tweet is None:
                        continue
                    rows.append(tweet)
                    if len(rows) >= limit:
                        break
                if rows:
                    return rows
                errors.append(f"{feed_url}: no parseable entries")
            except Exception as exc:
                errors.append(f"{feed_url}: {exc}")

        raise RuntimeError("RSS fallback failed: " + " | ".join(errors))

    def _entry_to_tweet(self, normalized: str, entry: object) -> CollectedTweet | None:
        summary = str(getattr(entry, "summary", None) or getattr(entry, "description", None) or "").strip()
        title = str(getattr(entry, "title", None) or "").strip()
        title = re.sub(r"^\s*R to @[A-Za-z0-9_]+:\s*", "", title, flags=re.IGNORECASE).strip()
        soup = BeautifulSoup(summary, "html.parser")
        text = soup.get_text(" ", strip=True)
        text = re.sub(r"\bVideo\b", " ", text, flags=re.IGNORECASE)
        text = re.sub(r"\s+", " ", text).strip()
        if not has_meaningful_content(text) and has_meaningful_content(title):
            text = title
        if not has_meaningful_content(text):
            return None

        published_raw = str(getattr(entry, "published", None) or getattr(entry, "updated", None) or "").strip()
        created_at = date_parser.parse(published_raw) if published_raw else None
        if created_at is None:
            return None
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)

        raw_link = str(getattr(entry, "link", None) or "").strip()
        guid = str(getattr(entry, "id", None) or getattr(entry, "guid", None) or "").strip()
        status_id = self._extract_status_id(raw_link) or self._extract_status_id(guid)
        external_id = status_id or guid
        if not external_id:
            return None

        media_items = self._extract_rss_media(soup)
        return CollectedTweet(
            external_id=external_id,
            handle=normalized,
            author_username=normalized,
            author_display_name=normalized,
            text=text,
            link=self._normalize_rss_link(normalized, raw_link, external_id),
            created_at=created_at,
            media=media_items,
            raw_payload={
                "rss_fallback": True,
                "rss_link": raw_link,
                "rss_title": title,
                "author_display_name": normalized,
                "media": [asdict(item) for item in media_items],
            },
        )

    def _extract_rss_media(self, soup: BeautifulSoup) -> list[CollectedMedia]:
        media_items: list[CollectedMedia] = []
        seen: set[str] = set()

        for tag in soup.select("source[src], video[src], img[src]"):
            source_url = str(tag.get("src") or "").strip()
            if not source_url or source_url in seen:
                continue
            seen.add(source_url)

            lower = source_url.lower()
            media_type = "video" if lower.endswith((".mp4", ".mov", ".mkv", ".webm")) else "image"
            media_items.append(
                CollectedMedia(
                    source_url=source_url,
                    media_type=media_type,
                    mime_type=None,
                    sort_order=len(media_items),
                )
            )
        return media_items

    def _extract_status_id(self, raw_link: str) -> str:
        match = re.search(r"/status/(\d+)", raw_link or "")
        return match.group(1) if match else ""

    def _normalize_rss_link(self, handle: str, raw_link: str, external_id: str) -> str:
        source = (raw_link or "").split("#", 1)[0].strip()
        match = re.search(r"https?://(?:nitter\.net|x\.com|twitter\.com)/([^/]+)/status/(\d+)", source)
        if match:
            return f"https://x.com/{match.group(1)}/status/{match.group(2)}"
        if source.startswith("https://twitter.com/"):
            return source.replace("https://twitter.com/", "https://x.com/", 1)
        if source.startswith("https://x.com/"):
            return source
        return self._canonical_tweet_url(handle, external_id)

    def _canonical_tweet_url(self, handle: str, external_id: str) -> str:
        return f"https://x.com/{handle}/status/{external_id}"

    def _extract_media(self, tweet: object) -> list[CollectedMedia]:
        rows = list(getattr(tweet, "media", None) or [])
        media_items: list[CollectedMedia] = []

        for index, item in enumerate(rows):
            class_name = item.__class__.__name__.lower()
            source_url = None
            media_type = "document"

            if "photo" in class_name:
                source_url = getattr(item, "fullUrl", None) or getattr(item, "previewUrl", None)
                media_type = "image"
            elif "video" in class_name or "gif" in class_name:
                variants = list(getattr(item, "variants", None) or [])
                best_variant = None
                best_bitrate = -1
                for variant in variants:
                    bitrate = int(getattr(variant, "bitrate", 0) or 0)
                    if bitrate >= best_bitrate and getattr(variant, "url", None):
                        best_variant = variant
                        best_bitrate = bitrate
                if best_variant is not None:
                    source_url = getattr(best_variant, "url", None)
                    media_type = "video"

            if not source_url:
                logger.debug("Unsupported or empty media on tweet %s", getattr(tweet, "id", "unknown"))
                continue

            media_items.append(
                CollectedMedia(
                    source_url=str(source_url),
                    media_type=media_type,
                    mime_type=None,
                    sort_order=index,
                )
            )
        return media_items
