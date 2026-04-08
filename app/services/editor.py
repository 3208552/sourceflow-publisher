from __future__ import annotations

import logging
import re
import time

import httpx

from app.core.settings import Settings
from app.services.post_cleanup import cleanup_publication_text


logger = logging.getLogger(__name__)
_GEMINI_RETRY_STATUSES = {429, 500, 502, 503, 504}


def basic_cleanup(text: str) -> str:
    value = cleanup_publication_text((text or "").replace("\r\n", "\n").replace("\r", "\n").strip())
    value = re.sub(r"\s+([،؛:,.!?؟])", r"\1", value)
    value = re.sub(r"([(\[\"«])\s+", r"\1", value)
    value = re.sub(r"\s+([)\]\"»])", r"\1", value)
    return value.strip()


class EditingService:
    _deepseek_globally_disabled = False
    _gemini_backoff_until = 0.0

    def __init__(self, settings: Settings):
        self.settings = settings
        self._deepseek_disabled = False

    def edit(self, text: str) -> tuple[str, str]:
        cleaned = basic_cleanup(text)
        if not cleaned:
            return "", "empty"

        if self.settings.deepseek_enabled and not self._deepseek_disabled and not self.__class__._deepseek_globally_disabled:
            try:
                return basic_cleanup(self._edit_with_deepseek(cleaned)), "deepseek"
            except Exception as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None and exc.response.status_code == 402:
                    self._deepseek_disabled = True
                    self.__class__._deepseek_globally_disabled = True
                logger.warning("DeepSeek editing failed, falling back: %s", exc)

        if self.settings.gemini_enabled and time.time() >= self.__class__._gemini_backoff_until:
            try:
                return basic_cleanup(self._edit_with_gemini(cleaned)), "gemini"
            except Exception as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None and exc.response.status_code == 429:
                    self.__class__._gemini_backoff_until = time.time() + 300
                logger.warning("Gemini editing failed, falling back: %s", exc)

        return cleaned, "rule-based"

    def _edit_with_deepseek(self, text: str) -> str:
        response = httpx.post(
            f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.settings.deepseek_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.settings.deepseek_model,
                "temperature": 0.2,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "تو ویراستار حرفه ای متن فارسی برای انتشار در تلگرام هستی. "
                            "فقط متن را روان، دقیق و حرفه ای ویرایش کن. "
                            "هیچ تیتر، هشدار تحلیلی، هشتگ، لینک، ایموجی، جمع بندی یا توضیح اضافه تولید نکن. "
                            "اگر عبارت مصنوعی، واژه چینی، تکرار یا نشانه زائد وجود داشت حذف کن. "
                            "فکت ها، نام ها، اعداد و لحن سیاسی متن را حفظ کن و فقط متن نهایی را برگردان."
                        ),
                    },
                    {"role": "user", "content": text},
                ],
            },
            timeout=90.0,
        )
        response.raise_for_status()
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("DeepSeek returned no edit")
        message = choices[0].get("message") or {}
        content = str(message.get("content") or "").strip()
        if not content:
            raise RuntimeError("DeepSeek returned an empty edit")
        return content

    def _edit_with_gemini(self, text: str) -> str:
        endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.settings.gemini_model}:generateContent?key={self.settings.gemini_api_key}"
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": (
                                "Edit the following Persian text for Telegram publication. Keep the meaning, "
                                "facts, numbers, and political nuance intact. Return only the final Persian text. "
                                "Do not add headings, hashtags, links, emoji, commentary, or Chinese words.\n\n"
                                f"{text}"
                            )
                        }
                    ]
                }
            ]
        }
        data = None
        for attempt in range(3):
            try:
                response = httpx.post(endpoint, json=payload, timeout=90.0)
                response.raise_for_status()
                data = response.json()
                break
            except httpx.HTTPStatusError as exc:
                if exc.response is None or exc.response.status_code not in _GEMINI_RETRY_STATUSES or attempt == 2:
                    raise
                time.sleep(1.5 * (attempt + 1))
        if data is None:
            raise RuntimeError("Gemini returned no payload")
        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError("Gemini returned no edit")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        content = "".join(str(part.get("text") or "") for part in parts).strip()
        if not content:
            raise RuntimeError("Gemini returned an empty edit")
        return content
