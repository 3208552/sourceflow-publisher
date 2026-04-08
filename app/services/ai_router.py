from __future__ import annotations

import logging

import httpx

from app.core.settings import Settings


logger = logging.getLogger(__name__)


class AnalysisRouter:
    def __init__(self, settings: Settings):
        self.settings = settings

    def ask(self, prompt: str, model_preference: str = "auto") -> tuple[str, str]:
        choice = (model_preference or "auto").strip().lower()
        if choice == "deepseek":
            return self._run_provider("deepseek", prompt)
        if choice == "gemini":
            return self._run_provider("gemini", prompt)

        preferred = "gemini" if self._should_prefer_gemini(prompt) else "deepseek"
        fallback = "deepseek" if preferred == "gemini" else "gemini"
        failures: list[tuple[str, str]] = []

        for provider in (preferred, fallback):
            result, engine = self._run_provider(provider, prompt)
            if not engine.endswith("-unavailable"):
                return result, engine
            failures.append((provider, result))
            logger.warning("Primary analysis engine failed (%s): %s", provider, result)

        lines = ["سرویس تحلیل آنلاین موقتاً در دسترس نیست."]
        for provider, detail in failures:
            lines.append(f"{provider}: {detail}")
        return "\n".join(lines), "offline"

    def _run_provider(self, provider: str, prompt: str) -> tuple[str, str]:
        handler = self._ask_deepseek if provider == "deepseek" else self._ask_gemini
        try:
            return handler(prompt), provider
        except Exception as exc:
            logger.warning("%s analysis failed: %s", provider, exc)
            return self._provider_unavailable_message(provider, exc), f"{provider}-unavailable"

    def _provider_unavailable_message(self, provider: str, exc: Exception) -> str:
        return f"سرویس {provider} فعلاً در دسترس نیست.\nجزئیات: {exc}"

    def _should_prefer_gemini(self, prompt: str) -> bool:
        haystack = (prompt or "").lower()
        if not self.settings.gemini_enabled:
            return False
        analysis_terms = ("تحلیل", "سناریو", "compare", "scenario", "timeline", "risk", "forecast")
        return len(prompt) > 500 or any(term in haystack for term in analysis_terms)

    def _ask_deepseek(self, prompt: str) -> str:
        if not self.settings.deepseek_enabled:
            raise RuntimeError("DeepSeek is not configured")
        response = httpx.post(
            f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.settings.deepseek_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.settings.deepseek_model,
                "temperature": 0.25,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "تو یک دستیار تحلیلی ژئوپلیتیک هستی. "
                            "همیشه فارسی روان، فشرده، دقیق و ساختارمند پاسخ بده."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=90.0,
        )
        response.raise_for_status()
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("DeepSeek returned no analysis")
        message = choices[0].get("message") or {}
        content = str(message.get("content") or "").strip()
        if not content:
            raise RuntimeError("DeepSeek returned empty analysis")
        return content

    def _ask_gemini(self, prompt: str) -> str:
        if not self.settings.gemini_enabled:
            raise RuntimeError("Gemini is not configured")

        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.settings.gemini_model}:generateContent?key={self.settings.gemini_api_key}"
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": (
                                "تو یک دستیار تحلیلی ژئوپلیتیک هستی. "
                                "پاسخ را به فارسی روان، دقیق و مناسب انتشار داخلی بده.\n\n"
                                f"{prompt}"
                            )
                        }
                    ]
                }
            ]
        }
        response = httpx.post(endpoint, json=payload, timeout=90.0)
        response.raise_for_status()
        data = response.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError("Gemini returned no candidates")
        content = candidates[0].get("content") or {}
        parts = content.get("parts") or []
        text = "".join(str(part.get("text") or "") for part in parts).strip()
        if not text:
            raise RuntimeError("Gemini returned empty analysis")
        return text
