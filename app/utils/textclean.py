from __future__ import annotations

import re

_SPACE_RE = re.compile(r"[ \t]{2,}")
_NEWLINE_RE = re.compile(r"\n{3,}")


def clean_fa_text(text: str) -> str:
    raw = (text or "").replace("\r", "")
    raw = _SPACE_RE.sub(" ", raw)
    raw = _NEWLINE_RE.sub("\n\n", raw)
    return raw.strip()


def clip_words(text: str, max_words: int) -> str:
    words = (text or "").split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]).strip() + "..."
