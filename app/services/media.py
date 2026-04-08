from __future__ import annotations

import mimetypes
from pathlib import Path
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.db_models import Media, Tweet


def _guess_extension(url: str, mime_type: str | None) -> str:
    if mime_type:
        guessed = mimetypes.guess_extension(mime_type)
        if guessed:
            return guessed
    parsed = urlparse(url)
    suffix = Path(parsed.path).suffix
    return suffix or ".bin"


class MediaStorageService:
    def __init__(self, settings: Settings):
        self.settings = settings

    def _target_dir(self, tweet: Tweet) -> Path:
        target_dir = self.settings.media_dir / tweet.external_id
        target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir

    def _download_single_media(self, session: Session, tweet: Tweet, media: Media, *, prefix: str = "") -> Media | None:
        if media.local_path and Path(media.local_path).exists():
            return media

        response = httpx.get(media.source_url, follow_redirects=True, timeout=60.0)
        response.raise_for_status()

        extension = _guess_extension(media.source_url, response.headers.get("content-type"))
        stem = f"{media.sort_order:02d}"
        if prefix:
            stem = f"{prefix}_{stem}"

        target_path = self._target_dir(tweet) / f"{stem}{extension}"
        target_path.write_bytes(response.content)

        media.local_path = str(target_path)
        media.mime_type = response.headers.get("content-type")
        media.file_size = len(response.content)
        session.add(media)
        return media

    @staticmethod
    def _profile_image_candidates(tweet: Tweet) -> list[str]:
        payload = tweet.raw_payload if isinstance(tweet.raw_payload, dict) else {}
        candidates: list[str] = []

        profile_image = str(
            payload.get("author_profile_image_url")
            or payload.get("profile_image_url")
            or ""
        ).strip()
        if profile_image:
            candidates.append(profile_image.replace("_normal.", "."))

        if tweet.author_username:
            candidates.append(f"https://unavatar.io/x/{tweet.author_username}")

        deduped: list[str] = []
        for url in candidates:
            if url and url not in deduped:
                deduped.append(url)
        return deduped

    def _ensure_profile_fallback(self, session: Session, tweet: Tweet) -> Media | None:
        for source_url in self._profile_image_candidates(tweet):
            existing = session.scalar(
                select(Media).where(
                    Media.tweet_id == tweet.id,
                    Media.source_url == source_url,
                )
            )
            if existing is None:
                existing = Media(
                    tweet_id=tweet.id,
                    media_type="image",
                    source_url=source_url,
                    sort_order=90,
                )
                session.add(existing)
                session.flush()

            try:
                return self._download_single_media(session, tweet, existing, prefix="profile")
            except Exception:
                continue
        return None

    def download_for_tweet(self, session: Session, tweet: Tweet) -> list[Media]:
        items: list[Media] = []
        for media in sorted(tweet.media_items, key=lambda row: row.sort_order):
            try:
                stored = self._download_single_media(session, tweet, media)
            except Exception:
                stored = None
            if stored is not None:
                items.append(stored)

        if not any(item.local_path for item in items):
            fallback = self._ensure_profile_fallback(session, tweet)
            if fallback is not None:
                items.append(fallback)

        session.flush()
        return sorted(items, key=lambda row: row.sort_order)
