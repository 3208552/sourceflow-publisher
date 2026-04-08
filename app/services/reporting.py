from __future__ import annotations

import tempfile
from pathlib import Path
from typing import List

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from PIL import Image, ImageDraw, ImageFont

from app.models import StoredNewsItem, TopicScore

try:
    import arabic_reshaper
    from bidi.algorithm import get_display
except Exception:  # pragma: no cover
    arabic_reshaper = None
    get_display = None


def _rtl(text: str) -> str:
    text = text or ""
    if arabic_reshaper and get_display:
        try:
            return get_display(arabic_reshaper.reshape(text))
        except Exception:
            return text
    return text


def _safe_font(pdf_font_path: Path | None) -> str:
    if pdf_font_path and pdf_font_path.exists():
        try:
            pdfmetrics.registerFont(TTFont("PersianUI", str(pdf_font_path)))
            return "PersianUI"
        except Exception:
            pass

    windows_candidates = [
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/tahoma.ttf"),
    ]
    for candidate in windows_candidates:
        if candidate.exists():
            try:
                pdfmetrics.registerFont(TTFont("PersianUI", str(candidate)))
                return "PersianUI"
            except Exception:
                continue
    return "Helvetica"


def _safe_font_path(pdf_font_path: Path | None) -> Path | None:
    if pdf_font_path and pdf_font_path.exists():
        return pdf_font_path

    linux_candidates = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf"),
    ]
    for candidate in linux_candidates:
        if candidate.exists():
            return candidate

    windows_candidates = [
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/tahoma.ttf"),
    ]
    for candidate in windows_candidates:
        if candidate.exists():
            return candidate
    return None


def _pil_font(pdf_font_path: Path | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_path = _safe_font_path(pdf_font_path)
    if font_path:
        try:
            return ImageFont.truetype(str(font_path), size=size)
        except Exception:
            pass
    return ImageFont.load_default()


def _draw_right_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    x_right: int,
    y: int,
    font: ImageFont.ImageFont,
    fill: tuple[int, int, int] = (255, 255, 255),
) -> None:
    shaped = _rtl(text)
    bbox = draw.textbbox((0, 0), shaped, font=font)
    width = bbox[2] - bbox[0]
    draw.text((x_right - width, y), shaped, font=font, fill=fill)


def create_report_poster(
    output_path: Path,
    title: str,
    subtitle: str,
    highlights: List[str],
    channel_tag: str,
    channel_url: str,
    logo_path: Path | None,
    pdf_font_path: Path | None,
    chart_scores: List[TopicScore] | None = None,
    english_only: bool = False,
) -> None:
    width, height = 1080, 1920
    image = Image.new("RGB", (width, height), color=(11, 45, 92))
    draw = ImageDraw.Draw(image)

    # Simple layered background
    draw.rectangle([(0, 0), (width, 380)], fill=(9, 34, 70))
    draw.rectangle([(0, 360), (width, 390)], fill=(20, 74, 140))
    draw.rectangle([(60, 430), (width - 60, height - 170)], fill=(244, 248, 255))

    title_font = _pil_font(pdf_font_path, 56)
    subtitle_font = _pil_font(pdf_font_path, 34)
    body_font = _pil_font(pdf_font_path, 30)
    foot_font = _pil_font(pdf_font_path, 26)

    if logo_path and logo_path.exists():
        try:
            logo = Image.open(logo_path).convert("RGBA")
            logo.thumbnail((150, 150))
            image.paste(logo, (70, 110), logo)
        except Exception:
            pass

    _draw_right_text(draw, title, width - 70, 110, title_font, fill=(255, 255, 255))
    _draw_right_text(draw, subtitle, width - 70, 190, subtitle_font, fill=(220, 236, 255))
    _draw_right_text(draw, f"کانال: {channel_tag}", width - 70, 250, foot_font, fill=(220, 236, 255))

    chart_box_top = 430
    chart_box_bottom = 920
    draw.rounded_rectangle(
        [(85, chart_box_top), (width - 85, chart_box_bottom)],
        radius=18,
        fill=(250, 252, 255),
        outline=(210, 223, 240),
        width=2,
    )

    chart_title = "Hourly Trend Chart" if english_only else "نمودار روند زمانی"
    _draw_right_text(draw, chart_title, width - 110, chart_box_top + 28, subtitle_font, fill=(22, 58, 102))

    points = [int(s.count) for s in (chart_scores or [])]
    if not points:
        points = [0, 0, 1, 0]
    max_value = max(points) if max(points) > 0 else 1

    px0, px1 = 120, width - 120
    py0, py1 = chart_box_top + 90, chart_box_bottom - 70
    chart_h = py1 - py0
    chart_w = px1 - px0

    for idx in range(5):
        y_line = py0 + int((idx / 4) * chart_h)
        draw.line([(px0, y_line), (px1, y_line)], fill=(226, 236, 247), width=1)

    n = len(points)
    coords: list[tuple[int, int]] = []
    for idx, value in enumerate(points):
        x = px0 if n <= 1 else int(px0 + (idx / (n - 1)) * chart_w)
        y = int(py1 - (value / max_value) * chart_h)
        coords.append((x, y))

    if len(coords) >= 2:
        draw.line(coords, fill=(225, 75, 87), width=5, joint="curve")
    for x, y in coords:
        draw.ellipse((x - 5, y - 5, x + 5, y + 5), fill=(255, 255, 255), outline=(188, 37, 52), width=2)

    y = chart_box_bottom + 34
    highlights_title = "Key Insights" if english_only else "نکات کلیدی گزارش"
    _draw_right_text(draw, highlights_title, width - 90, y, subtitle_font, fill=(22, 58, 102))
    y += 62
    for line in highlights[:7]:
        _draw_right_text(draw, f"- {line}", width - 95, y, body_font, fill=(30, 35, 45))
        y += 58
        if y > height - 220:
            break

    _draw_right_text(draw, channel_url, width - 70, height - 110, foot_font, fill=(230, 240, 255))
    image.save(output_path, format="PNG")


def _draw_wrapped_rtl(c: canvas.Canvas, text: str, x_right: float, y: float, max_width: float, line_height: float, font: str, size: int) -> float:
    c.setFont(font, size)
    words = text.split(" ")
    line = ""
    for word in words:
        candidate = (line + " " + word).strip()
        width = c.stringWidth(_rtl(candidate), font, size)
        if width <= max_width:
            line = candidate
            continue
        c.drawRightString(x_right, y, _rtl(line))
        y -= line_height
        line = word
    if line:
        c.drawRightString(x_right, y, _rtl(line))
        y -= line_height
    return y


def _figure_style() -> None:
    plt.style.use("seaborn-v0_8-whitegrid")
    plt.rcParams["font.family"] = "DejaVu Sans"
    plt.rcParams["axes.titleweight"] = "bold"
    plt.rcParams["axes.edgecolor"] = "#B9C6D6"
    plt.rcParams["axes.labelcolor"] = "#1A2A3A"
    plt.rcParams["xtick.color"] = "#243447"
    plt.rcParams["ytick.color"] = "#243447"
    plt.rcParams["grid.color"] = "#D8E1EB"
    plt.rcParams["grid.alpha"] = 0.65
    plt.rcParams["figure.facecolor"] = "#F7FAFF"
    plt.rcParams["axes.facecolor"] = "#FCFDFF"


def _short_label(text: str, limit: int = 22) -> str:
    raw = (text or "").strip()
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1].rstrip() + "…"


def _gradient_colors(cmap_name: str, count: int, start: float = 0.35, end: float = 0.88) -> list:
    cmap = plt.get_cmap(cmap_name)
    if count <= 1:
        return [cmap((start + end) / 2)]
    step = (end - start) / float(count - 1)
    return [cmap(start + idx * step) for idx in range(count)]


def build_source_chart(path: Path, source_scores: List[TopicScore]) -> None:
    _figure_style()
    labels = [score.keyword for score in source_scores[:8]]
    values = [score.count for score in source_scores[:8]]

    if not labels:
        labels = ["No Data"]
        values = [1]

    pairs = list(zip(labels, values))
    pairs = list(reversed(pairs))
    plot_labels = [_rtl(_short_label(label, 24)) for label, _ in pairs]
    plot_values = [value for _, value in pairs]
    bar_colors = list(reversed(_gradient_colors("Blues", len(plot_values))))

    fig, ax = plt.subplots(figsize=(7.5, 3.9), dpi=160)
    bars = ax.barh(
        plot_labels,
        plot_values,
        color=bar_colors,
        edgecolor="#295D88",
        linewidth=0.8,
    )
    max_value = max(plot_values) if plot_values else 1
    for bar, value in zip(bars, plot_values):
        ax.text(
            value + max(0.12, max_value * 0.015),
            bar.get_y() + bar.get_height() / 2,
            str(value),
            va="center",
            ha="left",
            fontsize=8,
            color="#1F2D3A",
            weight="bold",
        )
    ax.set_title(_rtl("توزیع منابع خبری"), fontsize=12, color="#123B66")
    ax.set_xlabel(_rtl("تعداد خبر"), fontsize=9)
    ax.tick_params(axis="x", labelsize=8)
    ax.tick_params(axis="y", labelsize=8)
    ax.grid(axis="x", linestyle="--", alpha=0.5)
    ax.grid(axis="y", visible=False)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.set_xlim(0, max_value * 1.25 if max_value > 0 else 1)
    plt.tight_layout()
    fig.savefig(path, bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)


def build_timeline_chart(path: Path, series: List[TopicScore]) -> None:
    _figure_style()
    labels = [score.keyword for score in series]
    values = [score.count for score in series]

    if not labels:
        labels = ["00:00"]
        values = [0]

    x = list(range(len(labels)))
    fig, ax = plt.subplots(figsize=(7.5, 3.9), dpi=160)
    line_color = "#E14B4B"
    ax.plot(
        x,
        values,
        marker="o",
        markersize=5.8,
        markerfacecolor="#FFFFFF",
        markeredgecolor=line_color,
        markeredgewidth=1.4,
        color=line_color,
        linewidth=2.5,
    )
    ax.fill_between(x, values, alpha=0.22, color="#FF8C8C")

    max_idx = max(range(len(values)), key=lambda idx: values[idx]) if values else 0
    ax.scatter([x[max_idx]], [values[max_idx]], s=70, color="#B3122A", zorder=5)
    ax.annotate(
        f"{values[max_idx]}",
        xy=(x[max_idx], values[max_idx]),
        xytext=(8, 10),
        textcoords="offset points",
        fontsize=8,
        color="#7F1020",
        weight="bold",
    )

    if len(labels) > 12:
        step = max(1, len(labels) // 12)
        ticks = list(range(0, len(labels), step))
        ax.set_xticks(ticks)
        ax.set_xticklabels([labels[idx] for idx in ticks], rotation=30, fontsize=8)
    else:
        ax.set_xticks(x)
        ax.set_xticklabels(labels, rotation=30, fontsize=8)

    ax.set_title(_rtl("روند زمانی انتشار خبر"), fontsize=12, color="#7A1E2E")
    ax.set_ylabel(_rtl("تعداد خبر"), fontsize=9)
    ax.tick_params(axis="y", labelsize=8)
    ax.grid(axis="y", linestyle="--", alpha=0.55)
    ax.grid(axis="x", visible=False)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    plt.tight_layout()
    fig.savefig(path, bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)


def create_pdf_report(
    output_path: Path,
    title: str,
    subtitle: str,
    items: List[StoredNewsItem],
    summary_text: str,
    channel_url: str,
    channel_tag: str,
    logo_path: Path | None,
    pdf_font_path: Path | None,
    source_scores: List[TopicScore],
    topic_scores: List[TopicScore],
    timeline_scores: List[TopicScore],
    strategic_insights: List[str] | None = None,
    day_compare_insights: List[str] | None = None,
) -> None:
    font_name = _safe_font(pdf_font_path)

    with tempfile.TemporaryDirectory(prefix="news_report_") as temp_dir:
        source_chart = Path(temp_dir) / "source_chart.png"
        timeline_chart = Path(temp_dir) / "timeline_chart.png"
        build_source_chart(source_chart, source_scores)
        build_timeline_chart(timeline_chart, timeline_scores)

        c = canvas.Canvas(str(output_path), pagesize=A4)
        width, height = A4

        # Header gradient-like blocks
        c.setFillColor(colors.HexColor("#0B2D5C"))
        c.rect(0, height - 120, width, 120, stroke=0, fill=1)
        c.setFillColor(colors.HexColor("#124A8C"))
        c.rect(0, height - 135, width, 15, stroke=0, fill=1)

        if logo_path and logo_path.exists():
            try:
                c.drawImage(str(logo_path), 34, height - 108, width=74, height=74, mask="auto")
            except Exception:
                pass

        c.setFillColor(colors.white)
        c.setFont(font_name, 16)
        c.drawRightString(width - 34, height - 52, _rtl(title))
        c.setFont(font_name, 11)
        c.drawRightString(width - 34, height - 74, _rtl(subtitle))
        c.drawRightString(width - 34, height - 92, _rtl(f"کانال: {channel_tag} | {channel_url}"))

        # Summary block
        y = height - 150
        c.setFillColor(colors.HexColor("#F3F7FC"))
        c.roundRect(24, y - 145, width - 48, 132, 10, stroke=0, fill=1)
        c.setFillColor(colors.HexColor("#143A66"))
        c.setFont(font_name, 12)
        c.drawRightString(width - 36, y - 28, _rtl("خلاصه هوشمند گزارش"))

        y_text = y - 50
        summary_lines = [line.strip("- ") for line in summary_text.splitlines() if line.strip()]
        for line in summary_lines[:7]:
            y_text = _draw_wrapped_rtl(
                c,
                f"- {line}",
                x_right=width - 40,
                y=y_text,
                max_width=width - 90,
                line_height=15,
                font=font_name,
                size=10,
            )
            if y_text < height - 290:
                break

        # Charts
        chart_top = y - 320
        c.setFillColor(colors.HexColor("#1A1A1A"))
        c.setFont(font_name, 12)
        c.drawRightString(width - 34, chart_top + 180, _rtl("نمودارهای تحلیلی"))

        c.drawImage(str(source_chart), 24, chart_top, width=260, height=160, preserveAspectRatio=True)
        c.drawImage(str(timeline_chart), width - 284, chart_top, width=260, height=160, preserveAspectRatio=True)

        # Topic mini-table
        c.setFont(font_name, 11)
        c.setFillColor(colors.HexColor("#143A66"))
        c.drawRightString(width - 34, chart_top - 18, _rtl("سهم موضوعات"))
        y_topics = chart_top - 36
        for score in topic_scores[:8]:
            line = f"{score.keyword}: {score.count}"
            c.setFont(font_name, 10)
            c.setFillColor(colors.HexColor("#222222"))
            c.drawRightString(width - 36, y_topics, _rtl(line))
            y_topics -= 14

        # Strategic analysis block (conflict, diplomacy, preventive actions)
        insight_lines = [line.strip() for line in (strategic_insights or []) if line.strip()]
        y_after_insights = y_topics
        if insight_lines:
            title_y = max(128, y_topics - 6)
            c.setFont(font_name, 11)
            c.setFillColor(colors.HexColor("#143A66"))
            c.drawRightString(width - 34, title_y, _rtl("تحلیل درگیری و دیپلماسی"))

            y_insight = title_y - 16
            for line in insight_lines[:7]:
                c.setFont(font_name, 9)
                c.setFillColor(colors.HexColor("#222222"))
                y_insight = _draw_wrapped_rtl(
                    c,
                    f"- {line}",
                    x_right=width - 36,
                    y=y_insight,
                    max_width=width - 72,
                    line_height=12,
                    font=font_name,
                    size=9,
                )
                if y_insight < 46:
                    break
            y_after_insights = y_insight

        compare_lines = [line.strip() for line in (day_compare_insights or []) if line.strip()]
        if compare_lines:
            title_y = max(86, y_after_insights - 4)
            c.setFont(font_name, 11)
            c.setFillColor(colors.HexColor("#143A66"))
            c.drawRightString(width - 34, title_y, _rtl("مقایسه با ۲۴ ساعت قبل"))

            y_compare = title_y - 14
            for line in compare_lines[:7]:
                c.setFont(font_name, 9)
                c.setFillColor(colors.HexColor("#222222"))
                y_compare = _draw_wrapped_rtl(
                    c,
                    f"- {line}",
                    x_right=width - 36,
                    y=y_compare,
                    max_width=width - 72,
                    line_height=11,
                    font=font_name,
                    size=9,
                )
                if y_compare < 40:
                    break

        # Headlines page
        c.showPage()
        c.setFillColor(colors.HexColor("#0B2D5C"))
        c.rect(0, height - 80, width, 80, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont(font_name, 14)
        c.drawRightString(width - 34, height - 45, _rtl("تیترهای کلیدی"))

        y_headline = height - 98
        c.setFillColor(colors.HexColor("#111111"))
        for idx, item in enumerate(items[:45], start=1):
            title_fa = item.translated_title or item.title
            source = item.source_name
            line = f"{idx}. {title_fa} | {source}"
            y_headline = _draw_wrapped_rtl(
                c,
                line,
                x_right=width - 34,
                y=y_headline,
                max_width=width - 68,
                line_height=13,
                font=font_name,
                size=9,
            )
            if y_headline < 40:
                c.showPage()
                y_headline = height - 40
                c.setFont(font_name, 9)

        c.save()
