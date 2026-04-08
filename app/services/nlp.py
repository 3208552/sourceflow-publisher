from __future__ import annotations

import asyncio
import logging
from typing import Iterable

from deep_translator import GoogleTranslator

try:
    from openai import AsyncOpenAI
except Exception:  # pragma: no cover
    AsyncOpenAI = None  # type: ignore

logger = logging.getLogger(__name__)


class PersianLanguageService:
    def __init__(self, openai_api_key: str | None, openai_model: str):
        self.openai_model = openai_model
        self.openai_client = AsyncOpenAI(api_key=openai_api_key) if openai_api_key and AsyncOpenAI else None
        self.google = GoogleTranslator(source="auto", target="fa")

    @staticmethod
    def looks_persian(text: str) -> bool:
        sample = (text or "")[:800]
        return any("\u0600" <= ch <= "\u06ff" for ch in sample)

    @staticmethod
    def _clip_input_text(text: str, max_chars: int) -> str:
        raw = (text or "").strip()
        if len(raw) <= max_chars:
            return raw
        cut = raw[:max_chars]
        idx = max(cut.rfind("\n"), cut.rfind("."), cut.rfind("؟"), cut.rfind("!"))
        if idx >= int(max_chars * 0.6):
            return cut[: idx + 1].strip()
        return cut.strip()

    async def translate_to_fa(self, text: str, max_chars: int = 3000) -> str:
        payload = self._clip_input_text((text or "").strip(), max_chars)
        if not payload:
            return ""

        if self.looks_persian(payload):
            return payload

        if self.openai_client:
            try:
                response = await self.openai_client.chat.completions.create(
                    model=self.openai_model,
                    temperature=0.15,
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "تو ویراستار و مترجم خبری فارسی هستی. "
                                "فقط فارسی روان و رسمی بده. جمله ناقص نده."
                            ),
                        },
                        {"role": "user", "content": payload},
                    ],
                )
                content = response.choices[0].message.content
                if content:
                    return content.strip()
            except Exception as exc:
                logger.warning("OpenAI translation failed: %s", exc)

        try:
            translated = await asyncio.to_thread(self.google.translate, payload)
            return str(translated).strip() if translated else payload
        except Exception as exc:
            logger.warning("Google translation failed: %s", exc)
            return payload

    async def summarize_to_fa(self, text: str, max_chars: int = 5000) -> str:
        payload = self._clip_input_text((text or "").strip(), max_chars)
        if not payload:
            return ""

        if self.openai_client:
            try:
                response = await self.openai_client.chat.completions.create(
                    model=self.openai_model,
                    temperature=0.2,
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "خلاصه خبری فارسی، دقیق، بی طرف و حداکثر در 5 جمله بده. "
                                "از تیترسازی هیجانی پرهیز کن."
                            ),
                        },
                        {"role": "user", "content": payload},
                    ],
                )
                content = response.choices[0].message.content
                if content:
                    return content.strip()
            except Exception as exc:
                logger.warning("OpenAI summarize failed: %s", exc)

        lines = [line.strip() for line in payload.splitlines() if line.strip()]
        return "\n".join(lines[:5])


def infer_content_type(text: str) -> str:
    hay = (text or "").lower()
    if any(k in hay for k in ["interview", "مصاحبه", "گفت وگو", "گفت‌وگو"]):
        return "مصاحبه"
    if any(k in hay for k in ["analysis", "تحلیل", "تحلیلی", "opinion", "editorial"]):
        return "تحلیل"
    if any(k in hay for k in ["data", "statistics", "آمار", "نمودار", "شاخص"]):
        return "آمار و اطلاعات"
    return "خبر"


def is_relevant(text: str, keywords: Iterable[str]) -> bool:
    hay = (text or "").lower()
    return any((k or "").strip().lower() in hay for k in keywords if (k or "").strip())
