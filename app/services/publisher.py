from __future__ import annotations

import html
import logging
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from datetime import datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

import httpx
from aiogram import Bot
from aiogram.types import BufferedInputFile
from PIL import Image, ImageDraw, ImageFont

from app.config import AppConfig, DEFAULT_TOPICS
from app.models import StoredNewsItem
from app.services.nlp import FactCheckResult
from app.utils import format_shamsi, strip_star_emojis

logger = logging.getLogger(__name__)
IRAN_TIMEZONE = "Asia/Tehran"
_MIN_KEYWORD_LEN = 3
_MAX_KEYWORDS = 6

_STOPWORDS_FA = {
    "این",
    "آن",
    "برای",
    "با",
    "در",
    "از",
    "به",
    "که",
    "را",
    "است",
    "شد",
    "شود",
    "می",
    "و",
    "یا",
    "روی",
    "اما",
    "یک",
    "دو",
}

_STOPWORDS_EN = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "are",
    "was",
    "were",
    "will",
    "has",
    "have",
    "had",
    "about",
    "into",
    "onto",
}

_ANCHOR_PATTERN = re.compile(r'<a\s+href="([^"]+)">([^<]*)</a>', re.IGNORECASE)
_HTML_TAG_PATTERN = re.compile(r"</?[^>]+>")


def _is_image(media_type: str | None, media_url: str | None) -> bool:
    if media_type and media_type.startswith("image/"):
        return True
    if not media_url:
        return False
    lower = media_url.lower()
    return any(lower.endswith(ext) for ext in [".jpg", ".jpeg", ".png", ".webp"])


def _is_video(media_type: str | None, media_url: str | None) -> bool:
    if media_type and media_type.startswith("video/"):
        return True
    if not media_url:
        return False
    lower = media_url.lower()
    return any(lower.endswith(ext) for ext in [".mp4", ".mov", ".mkv", ".webm"])


def _is_known_media(media_type: str | None, media_url: str | None) -> bool:
    return _is_image(media_type, media_url) or _is_video(media_type, media_url)


def _guess_filename(url: str, fallback_name: str) -> str:
    try:
        parsed = urlparse(url)
        name = Path(parsed.path).name
        if name:
            return name[:120]
    except Exception:
        pass
    return fallback_name


def _source_emoji(source_kind: str) -> str:
    kind = (source_kind or "").strip().lower()
    if kind == "x":
        return "🐦"
    if kind == "telegram":
        return "✈️"
    if kind == "web":
        return "🌐"
    if kind == "bale":
        return "💬"
    return "📰"


def _detect_news_section(item: StoredNewsItem, joined_text: str, is_attack: bool) -> str:
    text = (joined_text or "").lower()
    if is_attack:
        return "هشدار حمله"

    if any(token in text for token in ("دیپلماسی", "مذاکره", "توافق", "ceasefire", "negotiation", "diplomacy")):
        return "دیپلماسی"
    if any(token in text for token in ("موشک", "پهپاد", "حمله", "پدافند", "missile", "drone", "attack", "strike")):
        return "امنیتی/نظامی"

    source_kind = (item.source_kind or "").lower()
    if source_kind == "telegram":
        return "کانال تلگرام"
    if source_kind == "x":
        return "شبکه اجتماعی X"
    if source_kind == "web":
        return "وب‌سایت خبری"
    if source_kind == "bale":
        return "کانال بله"
    return "عمومی"


def _extract_keywords(title_text: str, body_text: str, configured_topics: list[str]) -> list[str]:
    joined = f"{title_text} {body_text}".strip()
    if not joined:
        return []

    lowered = joined.lower()
    selected: list[str] = []
    for topic in configured_topics:
        token = (topic or "").strip()
        if not token:
            continue
        if token.lower() in lowered and token not in selected:
            selected.append(token)
        if len(selected) >= _MAX_KEYWORDS:
            return selected

    words = re.findall(r"[A-Za-z\u0600-\u06FF][A-Za-z\u0600-\u06FF0-9_]{2,}", joined)
    counts: Counter[str] = Counter()
    for word in words:
        normalized = word.strip().lower()
        if len(normalized) < _MIN_KEYWORD_LEN:
            continue
        if normalized in _STOPWORDS_FA or normalized in _STOPWORDS_EN:
            continue
        counts[normalized] += 1

    for token, _ in counts.most_common(20):
        if token not in selected:
            selected.append(token)
        if len(selected) >= _MAX_KEYWORDS:
            break
    return selected[:_MAX_KEYWORDS]


def _to_hashtag(token: str) -> str:
    raw = (token or "").strip()
    if not raw:
        return ""
    raw = raw.replace("@", "").replace("/", "_").replace("-", "_").replace(" ", "_")
    raw = re.sub(r"[^0-9A-Za-z_\u0600-\u06FF]+", "", raw)
    raw = re.sub(r"_+", "_", raw).strip("_")
    if not raw:
        return ""
    if raw[0].isdigit():
        raw = f"h_{raw}"
    return f"#{raw}"


def _build_seo_hashtags(keywords: list[str], section: str, source_name: str) -> str:
    pool = [
        "اخبار",
        "تحلیل_خبر",
        "خبر_فوری",
        section,
        source_name,
        *keywords,
    ]
    tags: list[str] = []
    for token in pool:
        tag = _to_hashtag(token)
        if not tag or tag in tags:
            continue
        tags.append(tag)
        if len(tags) >= 8:
            break
    return " ".join(tags)


def _pick_watermark_font(config: AppConfig, size: int) -> ImageFont.ImageFont:
    candidates: list[Path] = []
    if config.pdf_font_path and config.pdf_font_path.exists():
        candidates.append(config.pdf_font_path)
    candidates.extend(
        [
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf"),
            Path("C:/Windows/Fonts/arial.ttf"),
            Path("C:/Windows/Fonts/tahoma.ttf"),
        ]
    )
    for candidate in candidates:
        if candidate.exists():
            try:
                return ImageFont.truetype(str(candidate), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _rects_intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    return not (ax2 <= bx1 or bx2 <= ax1 or ay2 <= by1 or by2 <= ay1)


def _watermark_image_bytes(image_bytes: bytes, config: AppConfig) -> bytes:
    try:
        base = Image.open(BytesIO(image_bytes)).convert("RGBA")
    except Exception:
        return image_bytes

    width, height = base.size
    if width <= 0 or height <= 0:
        return image_bytes

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    margin = max(10, int(min(width, height) * 0.02))

    logo_w = 0
    logo_h = 0
    logo_rect: tuple[int, int, int, int] | None = None
    if config.logo_path and config.logo_path.exists():
        try:
            logo = Image.open(config.logo_path).convert("RGBA")
            logo_max_w = max(60, int(width * 0.13))
            logo.thumbnail((logo_max_w, logo_max_w))
            logo_w, logo_h = logo.size

            if logo_w > 0 and logo_h > 0:
                alpha = logo.split()[-1].point(lambda p: int(p * 0.92))
                logo.putalpha(alpha)
                lx = width - logo_w - margin
                ly = height - logo_h - margin
                overlay.alpha_composite(logo, (lx, ly))
                logo_rect = (lx, ly, lx + logo_w, ly + logo_h)
        except Exception:
            logo_w = 0
            logo_h = 0
            logo_rect = None

    channel_tag = (config.channel_public_tag or "").strip()
    if channel_tag:
        font_size = max(12, int(width * 0.021))
        font = _pick_watermark_font(config, font_size)
        box = draw.textbbox((0, 0), channel_tag, font=font)
        text_w = max(1, box[2] - box[0])
        text_h = max(1, box[3] - box[1])
        max_text_w = max(120, int(width * 0.42))
        while text_w > max_text_w and font_size > 11:
            font_size -= 1
            font = _pick_watermark_font(config, font_size)
            box = draw.textbbox((0, 0), channel_tag, font=font)
            text_w = max(1, box[2] - box[0])
            text_h = max(1, box[3] - box[1])

        pad_x = max(8, int(font_size * 0.4))
        pad_y = max(6, int(font_size * 0.25))
        box_w = text_w + pad_x * 2
        box_h = text_h + pad_y * 2

        candidates: list[tuple[int, int]] = []
        if logo_rect:
            lx1, ly1, lx2, ly2 = logo_rect
            # Preferred: above the logo.
            candidates.append((width - margin - box_w, ly1 - margin - box_h))
            # Second: left side of logo.
            candidates.append((lx1 - margin - box_w, max(margin, ly2 - box_h)))
            # Third: lower-left corner.
            candidates.append((margin, height - margin - box_h))

        # Generic fallback.
        candidates.append((width - margin - box_w, height - margin - box_h))

        left = margin
        top = height - margin - box_h
        for cand_left, cand_top in candidates:
            cand_left = max(margin, cand_left)
            cand_top = max(margin, cand_top)
            cand_right = cand_left + box_w
            cand_bottom = cand_top + box_h
            if cand_right > width - margin or cand_bottom > height - margin:
                continue
            if logo_rect and _rects_intersect((cand_left, cand_top, cand_right, cand_bottom), logo_rect):
                continue
            left = cand_left
            top = cand_top
            break

        right = left + box_w
        bottom = top + box_h

        draw.rounded_rectangle(
            [(left, top), (right, bottom)],
            radius=8,
            fill=(14, 29, 44, 125),
            outline=(255, 255, 255, 120),
            width=1,
        )
        draw.text(
            (left + pad_x, top + pad_y),
            channel_tag,
            font=font,
            fill=(255, 255, 255, 235),
        )

    watermarked = Image.alpha_composite(base, overlay).convert("RGB")
    out = BytesIO()
    watermarked.save(out, format="JPEG", quality=90, optimize=True)
    return out.getvalue()


def _escape_ffmpeg_drawtext(text: str) -> str:
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
    )


def _pick_ffmpeg_font_file(config: AppConfig) -> str | None:
    candidates: list[Path] = []
    if config.pdf_font_path and config.pdf_font_path.exists():
        candidates.append(config.pdf_font_path)
    candidates.extend(
        [
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf"),
            Path("C:/Windows/Fonts/arial.ttf"),
            Path("C:/Windows/Fonts/tahoma.ttf"),
        ]
    )
    for path in candidates:
        if path.exists():
            return str(path)
    return None


def _watermark_video_bytes(video_bytes: bytes, config: AppConfig) -> bytes:
    ffmpeg_path = shutil.which("ffmpeg")
    if not ffmpeg_path:
        return video_bytes

    with tempfile.TemporaryDirectory(prefix="wm_video_") as temp_dir:
        temp = Path(temp_dir)
        in_path = temp / "in.mp4"
        out_path = temp / "out.mp4"
        in_path.write_bytes(video_bytes)

        logo_path = None
        if config.logo_path and config.logo_path.exists():
            logo_path = config.logo_path

        channel_tag = (config.channel_public_tag or "").strip()
        draw_text = _escape_ffmpeg_drawtext(channel_tag) if channel_tag else ""
        font_file = _pick_ffmpeg_font_file(config)

        if draw_text:
            text_y = "20" if logo_path else "h-th-20"
            drawtext_filter = (
                f"drawtext=text='{draw_text}':fontsize=18:fontcolor=white@0.9:"
                f"borderw=2:bordercolor=black@0.5:box=1:boxcolor=black@0.35:boxborderw=8:"
                f"x=w-tw-20:y={text_y}"
            )
            if font_file:
                safe_font = font_file.replace("\\", "\\\\").replace(":", "\\:")
                drawtext_filter += f":fontfile='{safe_font}'"
        else:
            drawtext_filter = ""

        cmd = [ffmpeg_path, "-y", "-i", str(in_path)]
        if logo_path:
            cmd.extend(["-i", str(logo_path)])
            filter_complex = (
                "[1:v]scale=84:-1[wm];"
                "[0:v][wm]overlay=W-w-20:H-h-20"
            )
            if drawtext_filter:
                filter_complex += f",{drawtext_filter}"
            cmd.extend(["-filter_complex", filter_complex])
        elif drawtext_filter:
            cmd.extend(["-vf", drawtext_filter])

        cmd.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "24",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(out_path),
            ]
        )

        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=180,
            )
            if result.returncode != 0 or not out_path.exists() or out_path.stat().st_size <= 0:
                return video_bytes
            return out_path.read_bytes()
        except Exception:
            return video_bytes


def _is_image_bytes(data: bytes) -> bool:
    try:
        with Image.open(BytesIO(data)) as image:
            image.verify()
        return True
    except Exception:
        return False


def _clip_text_smart(text: str, max_chars: int) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    if len(raw) <= max_chars:
        return raw

    cut = raw[:max_chars]
    # Prefer ending on sentence boundaries to avoid broken Persian phrases.
    sentence_markers = (".", "!", "?", "؟", "؛", "\n")
    best_idx = -1
    for marker in sentence_markers:
        idx = cut.rfind(marker)
        if idx > best_idx:
            best_idx = idx

    if best_idx >= int(max_chars * 0.55):
        return cut[: best_idx + 1].strip()

    space_idx = cut.rfind(" ")
    if space_idx >= int(max_chars * 0.55):
        return cut[:space_idx].strip() + "..."

    return cut.rstrip() + "..."


async def _download_media(media_url: str, max_bytes: int) -> bytes | None:
    if not media_url:
        return None
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=True) as client:
            response = await client.get(media_url)
            response.raise_for_status()
            data = response.content
            if not data:
                return None
            if len(data) > max_bytes:
                return None
            return data
    except Exception:
        return None


def compose_post_text(
    config: AppConfig,
    item: StoredNewsItem,
    translated_title: str,
    translated_body: str,
    factcheck: FactCheckResult,
    is_attack: bool,
    max_body_chars: int = 1800,
) -> str:
    badge = "🔴 <b>هشدار حمله</b>\n\n" if is_attack else ""

    headline_text = strip_star_emojis(translated_title or item.title)
    body_text = strip_star_emojis((translated_body or item.body).strip())
    headline = html.escape(_clip_text_smart(headline_text, 260))
    body_raw = _clip_text_smart(body_text, max(120, max_body_chars))
    body = html.escape(body_raw)
    body_limit = max(120, max_body_chars)
    if len(body) > body_limit:
        body = html.escape(_clip_text_smart(html.unescape(body), body_limit))

    source_icon = _source_emoji(item.source_kind)
    keywords = _extract_keywords(headline_text, body_text, [])
    section = _detect_news_section(item, f"{headline_text}\n{body_text}", is_attack)
    topic_hits = _extract_keywords(headline_text, body_text, DEFAULT_TOPICS)
    merged_keywords: list[str] = []
    for token in topic_hits + keywords:
        if token and token not in merged_keywords:
            merged_keywords.append(token)
        if len(merged_keywords) >= _MAX_KEYWORDS:
            break

    keywords_text = "، ".join(html.escape(k) for k in merged_keywords) if merged_keywords else "عمومی"
    source_meta_line = f"سورس: {source_icon} {html.escape(item.source_name)}"
    publish_meta_line = f"زمان انتشار: {format_shamsi(item.published_at, IRAN_TIMEZONE)}"
    keywords_meta_line = f"keywords: {keywords_text}"
    section_meta_line = f"بخش خبری: {html.escape(section)}"

    hashtags_line = _build_seo_hashtags(merged_keywords, section, item.source_name)

    source_line = (
        f"منبع: {source_icon} <a href=\"{html.escape(item.link)}\">{html.escape(item.source_name)}</a>"
        f" | مرجع: <a href=\"{html.escape(item.source_url)}\">لینک اصلی</a>"
    )
    channel_line = f"آیدی کامل کانال: <a href=\"{html.escape(config.target_channel_url)}\">{html.escape(config.channel_public_tag)}</a>"
    fact_line = (
        f"استاندارد صحت‌سنجی {html.escape(factcheck.standard)}: {factcheck.label} "
        f"| امتیاز: {factcheck.score}/100 "
        f"(تایید متقابل: {factcheck.evidence_count} منبع)"
    )
    source_time_line = f"تاریخ/ساعت خبر (به وقت ایران): {format_shamsi(item.published_at, IRAN_TIMEZONE)}"
    publish_time_line = f"تاریخ/ساعت انتشار پست (به وقت ایران): {format_shamsi(datetime.utcnow(), IRAN_TIMEZONE)}"

    text = (
        f"{badge}<b>{headline}</b>\n"
        f"{source_meta_line}\n"
        f"{publish_meta_line}\n"
        f"{keywords_meta_line}\n"
        f"{section_meta_line}\n\n"
        f"{body}\n\n"
        f"{source_time_line}\n"
        f"{publish_time_line}\n"
        f"{fact_line}\n"
        f"{source_line}\n"
        f"{hashtags_line}\n"
        f"{channel_line}"
    )
    return strip_star_emojis(text)


def _to_plain_caption(html_text: str, max_chars: int = 1024) -> str:
    text = (html_text or "").strip()
    if not text:
        return ""

    with_links = _ANCHOR_PATTERN.sub(
        lambda m: f"{html.unescape(m.group(2))} ({html.unescape(m.group(1))})",
        text,
    )
    plain = _HTML_TAG_PATTERN.sub("", with_links)
    plain = html.unescape(plain)
    plain = strip_star_emojis(plain)
    plain = re.sub(r"[ \t]{2,}", " ", plain)
    plain = re.sub(r"\n{3,}", "\n\n", plain).strip()

    if len(plain) <= max_chars:
        return plain
    return _clip_text_smart(plain, max(80, max_chars - 3)) + "..."


async def publish_item(
    bot: Bot,
    config: AppConfig,
    item: StoredNewsItem,
    translated_title: str,
    translated_body: str,
    factcheck: FactCheckResult,
    is_attack: bool,
    target_chat_ids: list[str] | None = None,
) -> tuple[bool, dict[str, int]]:
    text = compose_post_text(config, item, translated_title, translated_body, factcheck, is_attack)
    media_caption_text = compose_post_text(
        config=config,
        item=item,
        translated_title=translated_title,
        translated_body=translated_body,
        factcheck=factcheck,
        is_attack=is_attack,
        max_body_chars=420,
    )

    targets = target_chat_ids or [config.target_channel_id]
    sent_any = False
    message_ids: dict[str, int] = {}

    media_bytes: bytes | None = None
    processed_image_bytes: bytes | None = None
    processed_video_bytes: bytes | None = None
    media_is_image = _is_image(item.media_type, item.media_url)
    media_is_video = _is_video(item.media_type, item.media_url)

    image_name = _guess_filename(item.media_url or "", "image.jpg")
    video_name = _guess_filename(item.media_url or "", "video.mp4")
    media_name = _guess_filename(item.media_url or "", "media.bin")
    if "." not in Path(image_name).name:
        image_name = f"{image_name}.jpg"
    if "." not in Path(video_name).name:
        video_name = f"{video_name}.mp4"
    if "." not in Path(media_name).name:
        media_name = f"{media_name}.bin"

    if item.media_url:
        media_bytes = await _download_media(item.media_url, max_bytes=45 * 1024 * 1024)
        if media_bytes:
            if media_is_video:
                processed_video_bytes = _watermark_video_bytes(media_bytes, config)
            elif media_is_image:
                processed_image_bytes = _watermark_image_bytes(media_bytes, config)
            else:
                if _is_image_bytes(media_bytes):
                    media_is_image = True
                    processed_image_bytes = _watermark_image_bytes(media_bytes, config)
                else:
                    media_is_video = True
                    processed_video_bytes = _watermark_video_bytes(media_bytes, config)

    caption = _to_plain_caption(media_caption_text, max_chars=1024)

    for target in targets:
        if media_is_image and processed_image_bytes:
            try:
                sent_message = await bot.send_photo(
                    chat_id=target,
                    photo=BufferedInputFile(processed_image_bytes, filename=image_name),
                    caption=caption,
                )
                sent_any = True
                message_ids[str(target)] = int(sent_message.message_id)
                continue
            except Exception as exc:
                logger.warning("Photo publish failed for item %s to %s: %s", item.id, target, exc)

            try:
                sent_message = await bot.send_document(
                    chat_id=target,
                    document=BufferedInputFile(processed_image_bytes, filename=image_name),
                    caption=caption,
                )
                sent_any = True
                message_ids[str(target)] = int(sent_message.message_id)
                continue
            except Exception as exc:
                logger.warning("Photo document fallback failed for item %s to %s: %s", item.id, target, exc)

        if media_is_video and processed_video_bytes:
            try:
                sent_message = await bot.send_video(
                    chat_id=target,
                    video=BufferedInputFile(processed_video_bytes, filename=video_name),
                    caption=caption,
                )
                sent_any = True
                message_ids[str(target)] = int(sent_message.message_id)
                continue
            except Exception as exc:
                logger.warning("Video publish failed for item %s to %s: %s", item.id, target, exc)

            try:
                sent_message = await bot.send_document(
                    chat_id=target,
                    document=BufferedInputFile(processed_video_bytes, filename=video_name),
                    caption=caption,
                )
                sent_any = True
                message_ids[str(target)] = int(sent_message.message_id)
                continue
            except Exception as exc:
                logger.warning("Video document fallback failed for item %s to %s: %s", item.id, target, exc)

        if media_bytes:
            try:
                sent_message = await bot.send_document(
                    chat_id=target,
                    document=BufferedInputFile(media_bytes, filename=media_name),
                    caption=caption,
                )
                sent_any = True
                message_ids[str(target)] = int(sent_message.message_id)
                continue
            except Exception as exc:
                logger.warning("Generic media upload failed for item %s to %s: %s", item.id, target, exc)

        if item.media_url and not media_bytes:
            # Network/source fallback when downloading media fails.
            try:
                sent_message = await bot.send_document(
                    chat_id=target,
                    document=item.media_url,
                    caption=caption,
                )
                sent_any = True
                message_ids[str(target)] = int(sent_message.message_id)
                continue
            except Exception as exc:
                if not _is_known_media(item.media_type, item.media_url):
                    logger.warning("URL fallback failed for item %s to %s: %s", item.id, target, exc)

        try:
            sent_message = await bot.send_message(
                chat_id=target,
                text=text,
                parse_mode="HTML",
                disable_web_page_preview=False,
            )
            sent_any = True
            message_ids[str(target)] = int(sent_message.message_id)
        except Exception as exc:
            logger.warning("Failed to publish item %s to %s: %s", item.id, target, exc)

    return sent_any, message_ids
