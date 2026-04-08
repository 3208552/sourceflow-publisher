from __future__ import annotations

import hashlib
import logging
import threading
import time
from urllib.parse import quote

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.settings import Settings
from app.db_models import Translation
from app.services.filtering import has_meaningful_content, strip_link_noise
from app.services.post_cleanup import cleanup_publication_text

try:
    import argostranslate.package as _argos_package
    import argostranslate.translate as _argos_translate
except Exception:
    _argos_package = None
    _argos_translate = None


logger = logging.getLogger(__name__)

_argos_lock = threading.Lock()
_GEMINI_RETRY_STATUSES = {429, 500, 502, 503, 504}


def _hash_text(text: str) -> str:
    return hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()


def _clean_translation(text: str) -> str:
    value = (text or "").strip()
    return cleanup_publication_text(value.replace("\r\n", "\n").replace("\r", "\n").strip())


def ensure_argos_language_pair_installed(source_code: str = "en", target_code: str = "fa") -> bool:
    if _argos_package is None or _argos_translate is None:
        return False

    with _argos_lock:
        installed_languages = _argos_translate.get_installed_languages()
        source_lang = next((item for item in installed_languages if item.code == source_code), None)
        target_lang = next((item for item in installed_languages if item.code == target_code), None)
        if source_lang and target_lang:
            try:
                source_lang.get_translation(target_lang)
                return True
            except Exception:
                pass

        try:
            _argos_package.update_package_index()
            available_packages = _argos_package.get_available_packages()
            package = next(
                (
                    item
                    for item in available_packages
                    if item.from_code == source_code and item.to_code == target_code
                ),
                None,
            )
            if package is None:
                return False
            download_path = package.download()
            _argos_package.install_from_path(download_path)
        except Exception as exc:
            logger.warning("Argos model bootstrap failed: %s", exc)
            return False

        installed_languages = _argos_translate.get_installed_languages()
        source_lang = next((item for item in installed_languages if item.code == source_code), None)
        target_lang = next((item for item in installed_languages if item.code == target_code), None)
        if not source_lang or not target_lang:
            return False
        try:
            source_lang.get_translation(target_lang)
            return True
        except Exception:
            return False


class TranslationService:
    _deepseek_globally_disabled = False
    _gemini_backoff_until = 0.0

    def __init__(self, settings: Settings):
        self.settings = settings
        self._deepseek_disabled = False

    def translate(
        self,
        session: Session,
        text: str,
        *,
        source_lang: str = "en",
        target_lang: str = "fa",
        force_refresh: bool = False,
    ) -> tuple[str, str]:
        payload = self._prepare_source_text(text)
        if not payload:
            return "", "empty"

        source_hash = _hash_text(payload)
        cached = None if force_refresh else session.scalar(select(Translation).where(Translation.source_hash == source_hash))
        if cached is not None:
            return cached.target_text, cached.engine

        translated_text = ""
        engine = "argos"

        if self.settings.deepseek_enabled and not self._deepseek_disabled and not self.__class__._deepseek_globally_disabled:
            try:
                translated_text = self._translate_with_deepseek(payload)
                engine = "deepseek"
            except Exception as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None and exc.response.status_code == 402:
                    self._deepseek_disabled = True
                    self.__class__._deepseek_globally_disabled = True
                logger.warning("DeepSeek translation failed, trying Gemini: %s", exc)

        if not translated_text and self.settings.gemini_enabled and time.time() >= self.__class__._gemini_backoff_until:
            try:
                translated_text = self._translate_with_gemini(payload)
                engine = "gemini"
            except Exception as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None and exc.response.status_code == 429:
                    self.__class__._gemini_backoff_until = time.time() + 300
                logger.warning("Gemini translation failed, trying Google fallback: %s", exc)

        if not translated_text:
            try:
                translated_text = self._translate_with_google_web(payload)
                engine = "google-web"
            except Exception as exc:
                logger.warning("Google web translation failed, switching to Argos: %s", exc)

        if not translated_text:
            translated_text = self._translate_with_argos(payload, source_lang=source_lang, target_lang=target_lang)
            engine = "argos"

        cleaned = _clean_translation(translated_text) or payload
        translation_row = session.scalar(select(Translation).where(Translation.source_hash == source_hash))
        if translation_row is None:
            translation_row = Translation(
                source_hash=source_hash,
                source_text=payload,
                target_text=cleaned,
                source_lang=source_lang,
                target_lang=target_lang,
                engine=engine,
                status="success",
            )
            session.add(translation_row)
        else:
            translation_row.source_text = payload
            translation_row.target_text = cleaned
            translation_row.source_lang = source_lang
            translation_row.target_lang = target_lang
            translation_row.engine = engine
            translation_row.status = "success"
        session.flush()
        return cleaned, engine

    def _prepare_source_text(self, text: str) -> str:
        value = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not value:
            return ""

        without_links = strip_link_noise(value)
        if has_meaningful_content(without_links):
            return without_links
        if has_meaningful_content(value):
            return value
        return without_links or value

    def _translate_with_deepseek(self, text: str) -> str:
        endpoint = f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions"
        payload = {
            "model": self.settings.deepseek_model,
            "temperature": 0.15,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "تو مترجم و ویراستار حرفه ای فارسی برای محتوای خبری و تحلیلی هستی. "
                        "متن انگلیسی را به فارسی روان، دقیق، رسمی و قابل انتشار در تلگرام ترجمه کن. "
                        "فقط متن نهایی را بده و هیچ تیتر، مقدمه، جمع بندی، هشدار، هشتگ، لینک، ایموجی، توضیح اضافه، "
                        "یا واژه چینی و بی ربط تولید نکن. اگر در خروجی واژه چینی، نشانه های زائد یا عبارت ناهنجار افتاد، "
                        "آن را با فارسی طبیعی و حرفه ای جایگزین کن. اطلاعات تازه اضافه نکن و لحن سیاسی/تحلیلی متن را حفظ کن."
                    ),
                },
                {"role": "user", "content": text},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.settings.deepseek_api_key}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=60.0) as client:
            response = client.post(endpoint, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("DeepSeek returned no choices")
        message = choices[0].get("message") or {}
        content = str(message.get("content") or "").strip()
        if not content:
            raise RuntimeError("DeepSeek returned empty content")
        return content

    def _translate_with_gemini(self, text: str) -> str:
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
                                "You are a professional Persian translator and editor for Telegram news publishing. "
                                "Translate the English text into clear, fluent Persian. Preserve facts, names, numbers, "
                                "and tone. Output only the final Persian text. Do not add headings, hashtags, links, "
                                "emoji, commentary, or any Chinese words.\n\n"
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
                with httpx.Client(timeout=60.0) as client:
                    response = client.post(endpoint, json=payload)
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
            raise RuntimeError("Gemini returned no candidates")
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        text_value = "".join(str(part.get("text") or "") for part in parts).strip()
        if not text_value:
            raise RuntimeError("Gemini returned empty content")
        return text_value

    def _translate_with_google_web(self, text: str) -> str:
        def split_chunks(value: str, limit: int = 1400) -> list[str]:
            normalized = (value or "").strip()
            if len(normalized) <= limit:
                return [normalized]

            pieces: list[str] = []
            current = ""
            for paragraph in normalized.split("\n"):
                candidate = paragraph.strip()
                if not candidate:
                    if current:
                        pieces.append(current.strip())
                        current = ""
                    continue
                if len(candidate) > limit:
                    words = candidate.split()
                    buffer = ""
                    for word in words:
                        next_value = f"{buffer} {word}".strip()
                        if buffer and len(next_value) > limit:
                            pieces.append(buffer.strip())
                            buffer = word
                        else:
                            buffer = next_value
                    if buffer:
                        if current:
                            pieces.append(current.strip())
                            current = ""
                        pieces.append(buffer.strip())
                    continue
                next_paragraph = f"{current}\n{candidate}".strip() if current else candidate
                if current and len(next_paragraph) > limit:
                    pieces.append(current.strip())
                    current = candidate
                else:
                    current = next_paragraph
            if current:
                pieces.append(current.strip())
            return [piece for piece in pieces if piece]

        translated_parts: list[str] = []
        with httpx.Client(timeout=30.0, headers={"User-Agent": "Mozilla/5.0"}) as client:
            for chunk in split_chunks(text):
                endpoint = (
                    "https://translate.googleapis.com/translate_a/single"
                    f"?client=gtx&sl=en&tl=fa&dt=t&q={quote(chunk)}"
                )
                response = client.get(endpoint)
                response.raise_for_status()
                data = response.json()

                if not isinstance(data, list) or not data or not isinstance(data[0], list):
                    raise RuntimeError("Google web returned an unexpected payload")

                translated_parts.append(
                    "".join(str(item[0]) for item in data[0] if isinstance(item, list) and item and item[0]).strip()
                )

        translated = "\n".join(part for part in translated_parts if part).strip()
        if not translated:
            raise RuntimeError("Google web returned empty content")
        return translated

    def _translate_with_argos(self, text: str, *, source_lang: str, target_lang: str) -> str:
        if not ensure_argos_language_pair_installed(source_lang, target_lang):
            raise RuntimeError("Argos English->Persian package is not available")

        assert _argos_translate is not None
        installed_languages = _argos_translate.get_installed_languages()
        source = next(item for item in installed_languages if item.code == source_lang)
        target = next(item for item in installed_languages if item.code == target_lang)
        translator = source.get_translation(target)
        return translator.translate(text)
