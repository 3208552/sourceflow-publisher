from __future__ import annotations

import html
import re
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

try:
    import arabic_reshaper
    from bidi.algorithm import get_display
except Exception:  # pragma: no cover
    arabic_reshaper = None
    get_display = None


_HTML_LINK_RE = re.compile(r"<a\b[^>]*href=(['\"])(https?://.+?)\1[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _rtl(text: str) -> str:
    value = (text or "").strip()
    if not value:
        return ""
    if arabic_reshaper and get_display:
        try:
            return get_display(arabic_reshaper.reshape(value))
        except Exception:
            return value
    return value


def _register_font() -> str:
    candidates = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf"),
        Path("C:/Windows/Fonts/tahoma.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
    ]
    for candidate in candidates:
        if candidate.exists():
            try:
                pdfmetrics.registerFont(TTFont("FA", str(candidate)))
                return "FA"
            except Exception:
                continue
    return "Helvetica"


def _wrap_text(text: str, max_chars: int = 85) -> list[str]:
    words = (text or "").split()
    lines: list[str] = []
    current = ""
    for word in words:
        probe = f"{current} {word}".strip()
        if len(probe) <= max_chars:
            current = probe
            continue
        if current:
            lines.append(current)
        current = word
    if current:
        lines.append(current)
    return lines


def _plain_text(value: str) -> str:
    text = _HTML_LINK_RE.sub(
        lambda match: f"{html.unescape((match.group(3) or '').strip())} ({html.unescape((match.group(2) or '').strip())})",
        value or "",
    )
    text = _HTML_TAG_RE.sub("", text)
    return html.unescape(text)


def build_text_pdf(*, output_path: Path, title: str, subtitle: str, body: str) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    font_name = _register_font()
    pdf = canvas.Canvas(str(output_path), pagesize=A4)
    width, height = A4
    y = height - 2 * cm

    pdf.setFont(font_name, 16)
    pdf.drawRightString(width - 2 * cm, y, _rtl(title))
    y -= 0.9 * cm

    pdf.setFont(font_name, 10)
    pdf.drawRightString(width - 2 * cm, y, _rtl(subtitle))
    y -= 1.0 * cm

    pdf.setFont(font_name, 11)
    for line in _plain_text(body).splitlines():
        wrapped = _wrap_text(line or " ", max_chars=90)
        for row in wrapped or [" "]:
            if y < 2 * cm:
                pdf.showPage()
                pdf.setFont(font_name, 11)
                y = height - 2 * cm
            pdf.drawRightString(width - 2 * cm, y, _rtl(row))
            y -= 0.55 * cm
        y -= 0.15 * cm

    pdf.save()
    return output_path
