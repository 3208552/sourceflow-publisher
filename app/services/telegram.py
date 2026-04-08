from __future__ import annotations

import logging
from pathlib import Path

import httpx

from app.core.settings import Settings
from app.db_models import Media, ProcessedPost, Tweet


logger = logging.getLogger(__name__)


class TelegramPublisher:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.base_url = f"https://api.telegram.org/bot{settings.telegram_bot_token}"

    def publish(
        self,
        tweet: Tweet,
        post: ProcessedPost,
        media_items: list[Media],
        *,
        target_chat_ids: list[str] | None = None,
    ) -> tuple[str | None, str]:
        if not self.settings.telegram_bot_token:
            raise RuntimeError("Telegram bot token is not configured")

        targets = [str(item).strip() for item in (target_chat_ids or [self.settings.telegram_channel_id]) if str(item).strip()]
        if not targets:
            raise RuntimeError("Telegram channel id is not configured")

        errors: list[str] = []
        first_message_id: str | None = None
        first_chat_id = ""
        for chat_id in targets:
            try:
                message_id = self._publish_to_chat(chat_id, post, media_items)
                if not first_chat_id:
                    first_message_id = message_id
                    first_chat_id = chat_id
            except Exception as exc:
                errors.append(f"{chat_id}: {exc}")
                logger.warning("Telegram publish failed for target %s tweet %s: %s", chat_id, tweet.id, exc)

        if first_chat_id:
            return first_message_id, first_chat_id

        fallback = (self.settings.telegram_owner_chat_id or "").strip()
        if fallback and fallback not in targets:
            try:
                message_id = self._publish_to_chat(fallback, post, media_items)
                return message_id, fallback
            except Exception as exc:
                errors.append(f"{fallback}: {exc}")
                logger.warning("Telegram fallback publish failed for target %s tweet %s: %s", fallback, tweet.id, exc)

        raise RuntimeError(" ; ".join(errors) or "Telegram publish failed")

    def get_chat_metadata(self, chat_id: str) -> dict:
        if not self.settings.telegram_bot_token:
            raise RuntimeError("Telegram bot token is not configured")
        if not str(chat_id or "").strip():
            raise RuntimeError("Telegram chat id is not configured")

        response = httpx.get(
            f"{self.base_url}/getChat",
            params={"chat_id": str(chat_id).strip()},
            timeout=30.0,
        )
        response.raise_for_status()
        data = response.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram error: {data}")

        result = data.get("result") or {}
        username = str(result.get("username") or "").strip()
        return {
            "id": str(result.get("id") or chat_id),
            "title": str(result.get("title") or "").strip(),
            "username": username,
            "type": str(result.get("type") or "").strip(),
            "public_url": f"https://t.me/{username}" if username else "",
        }

    def get_bot_metadata(self) -> dict:
        if not self.settings.telegram_bot_token:
            raise RuntimeError("Telegram bot token is not configured")

        response = httpx.get(
            f"{self.base_url}/getMe",
            timeout=30.0,
        )
        response.raise_for_status()
        data = response.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram error: {data}")
        result = data.get("result") or {}
        return {
            "id": str(result.get("id") or ""),
            "username": str(result.get("username") or "").strip(),
            "first_name": str(result.get("first_name") or "").strip(),
            "can_join_groups": bool(result.get("can_join_groups")),
            "supports_inline_queries": bool(result.get("supports_inline_queries")),
        }

    def get_webhook_info(self) -> dict:
        if not self.settings.telegram_bot_token:
            raise RuntimeError("Telegram bot token is not configured")

        response = httpx.get(
            f"{self.base_url}/getWebhookInfo",
            timeout=30.0,
        )
        response.raise_for_status()
        data = response.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram error: {data}")
        result = data.get("result") or {}
        return {
            "url": str(result.get("url") or "").strip(),
            "pending_update_count": int(result.get("pending_update_count") or 0),
            "has_custom_certificate": bool(result.get("has_custom_certificate")),
            "allowed_updates": list(result.get("allowed_updates") or []),
        }

    def send_text_message(self, chat_id: str, text: str) -> str | None:
        if not self.settings.telegram_bot_token:
            raise RuntimeError("Telegram bot token is not configured")
        if not str(chat_id or "").strip():
            raise RuntimeError("Telegram chat id is not configured")
        payload = (text or "").strip()
        if not payload:
            raise RuntimeError("Telegram test message text is empty")
        return self._send_message(str(chat_id).strip(), payload)

    def _publish_to_chat(self, chat_id: str, post: ProcessedPost, media_items: list[Media]) -> str | None:
        full_text = post.formatted_text or ""
        media_caption = full_text if len(full_text) <= 900 else ""
        primary = media_items[0] if media_items else None
        if primary and primary.local_path:
            method = "sendPhoto" if primary.media_type == "image" else "sendVideo" if primary.media_type == "video" else "sendDocument"
            file_field = "photo" if method == "sendPhoto" else "video" if method == "sendVideo" else "document"
            message_id = self._send_file(
                chat_id=chat_id,
                method=method,
                file_field=file_field,
                file_path=Path(primary.local_path),
                caption=media_caption,
            )
            if full_text and not media_caption:
                message_id = self._send_message(chat_id, full_text)
        else:
            message_id = self._send_message(chat_id, full_text)

        for extra in media_items[1:]:
            if not extra.local_path:
                continue
            extra_method = "sendPhoto" if extra.media_type == "image" else "sendVideo" if extra.media_type == "video" else "sendDocument"
            extra_field = "photo" if extra_method == "sendPhoto" else "video" if extra_method == "sendVideo" else "document"
            try:
                self._send_file(
                    chat_id=chat_id,
                    method=extra_method,
                    file_field=extra_field,
                    file_path=Path(extra.local_path),
                    caption="",
                )
            except Exception as exc:
                logger.warning("Telegram extra media upload failed for chat %s: %s", chat_id, exc)
        return message_id

    def _send_message(self, chat_id: str, text: str) -> str | None:
        response = httpx.post(
            f"{self.base_url}/sendMessage",
            data={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            },
            timeout=60.0,
        )
        response.raise_for_status()
        data = response.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram error: {data}")
        result = data.get("result") or {}
        return str(result.get("message_id") or "")

    def _send_file(
        self,
        *,
        chat_id: str,
        method: str,
        file_field: str,
        file_path: Path,
        caption: str,
    ) -> str | None:
        with file_path.open("rb") as fh:
            files = {file_field: (file_path.name, fh)}
            response = httpx.post(
                f"{self.base_url}/{method}",
                data={
                    "chat_id": chat_id,
                    "caption": caption,
                    "parse_mode": "HTML",
                },
                files=files,
                timeout=120.0,
            )
        response.raise_for_status()
        data = response.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram error: {data}")
        result = data.get("result") or {}
        return str(result.get("message_id") or "")
