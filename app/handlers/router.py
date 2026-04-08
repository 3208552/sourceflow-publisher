from __future__ import annotations

import logging
import re
from datetime import datetime
from urllib.parse import quote

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from app.config import AppConfig, DEFAULT_TIME_RANGES
from app.db import Database
from app.models import FilteredPage, StoredNewsItem, TaxonomyItem
from app.services.engine import NewsEngine
from app.utils import format_shamsi

logger = logging.getLogger(__name__)

TYPE_KEY_TO_LABEL = {
    "news": "خبر",
    "analysis": "تحلیل",
    "interview": "مصاحبه",
    "stats": "آمار و اطلاعات",
}
RANGE_KEY_TO_LABEL = {key: label for key, label, _ in DEFAULT_TIME_RANGES}

WAR_TOPIC_NAME = "اخبار بروز جنگ ایران"

BTN_FLOW = "انتخاب اخبار"
BTN_PDF = "گزارش PDF"
BTN_WAR = "اخبار بروز جنگ ایران"
BTN_HELP = "راهنما"
BTN_MENU = "منوی اصلی"
BTN_REFRESH = "بروزرسانی فوری"
BTN_SOURCE_LIST = "لیست منابع"
BTN_MEMBERS = "لیست اعضا"


def build_router(config: AppConfig, db: Database, engine: NewsEngine) -> Router:
    router = Router()

    _STOPWORDS = {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "are",
        "was",
        "were",
        "در",
        "از",
        "به",
        "با",
        "برای",
        "که",
        "این",
        "آن",
        "یک",
        "است",
        "شد",
        "شود",
        "می",
        "های",
    }

    def _source_badge(item: StoredNewsItem) -> str:
        hay = f"{item.source_url} {item.source_name} {item.link}".lower()
        if "t.me" in hay or "telegram" in hay:
            return "✈️"
        if "x.com" in hay or "twitter.com" in hay:
            return "🐦"
        return "🌐"

    def _keywords_text(item: StoredNewsItem, limit: int = 5) -> str:
        corpus = f"{item.translated_title or item.title} {item.translated_body or item.body}"
        tokens = re.findall(r"[A-Za-z\u0600-\u06FF]{3,}", corpus.lower())
        counts: dict[str, int] = {}
        for token in tokens:
            if token in _STOPWORDS:
                continue
            counts[token] = counts.get(token, 0) + 1
        ranked = sorted(counts.items(), key=lambda x: (-x[1], x[0]))
        words = [word for word, _ in ranked[:limit]]
        return "، ".join(words) if words else "نامشخص"

    def _is_super_admin(user_id: int) -> bool:
        return user_id in config.super_admin_ids

    def _is_admin(user_id: int) -> bool:
        return _is_super_admin(user_id) or db.is_bot_admin(user_id)

    def _ensure_war_topic_exists() -> None:
        db.add_topic(WAR_TOPIC_NAME)

    def _set_pref_ids(
        chat_id: int,
        names: set[str],
        options: list[TaxonomyItem],
        clear_fn,
        toggle_fn,
    ) -> None:
        clear_fn(chat_id)
        if not names:
            return
        for item in options:
            if item.name in names:
                toggle_fn(chat_id, item.id)

    def _apply_war_preset(chat_id: int) -> None:
        _ensure_war_topic_exists()
        _set_pref_ids(
            chat_id,
            {"ایران", "اسرائیل", "امریکا"},
            db.list_geographies(),
            db.clear_user_geo,
            db.toggle_user_geo,
        )
        _set_pref_ids(
            chat_id,
            {WAR_TOPIC_NAME, "امنیت و روابط بین الملل"},
            db.list_topics(),
            db.clear_user_topic,
            db.toggle_user_topic,
        )
        db.clear_user_source(chat_id)
        db.clear_user_types(chat_id)
        db.toggle_user_type(chat_id, "خبر")
        db.toggle_user_type(chat_id, "تحلیل")
        db.set_user_range(chat_id, "live")

    def _main_keyboard(user_id: int) -> ReplyKeyboardMarkup:
        rows: list[list[KeyboardButton]] = [
            [KeyboardButton(text=BTN_WAR), KeyboardButton(text=BTN_FLOW)],
            [KeyboardButton(text=BTN_PDF), KeyboardButton(text=BTN_HELP)],
            [KeyboardButton(text=BTN_MENU)],
        ]
        if _is_admin(user_id):
            rows.append([KeyboardButton(text=BTN_REFRESH), KeyboardButton(text=BTN_SOURCE_LIST)])
            rows.append([KeyboardButton(text=BTN_MEMBERS)])
        return ReplyKeyboardMarkup(
            keyboard=rows,
            resize_keyboard=True,
            is_persistent=True,
            input_field_placeholder="یک گزینه را انتخاب کنید...",
        )

    async def _sync_admin_commands(message: Message) -> None:
        if not message.from_user:
            return
        uid = message.from_user.id
        if not _is_admin(uid):
            return

        cmds = [
            BotCommand(command="start", description="شروع"),
            BotCommand(command="flow", description="انتخاب فیلتر خبر"),
            BotCommand(command="menu", description="نمایش منوی ربات"),
            BotCommand(command="pdf", description="خروجی PDF فیلتر فعلی"),
            BotCommand(command="refresh", description="بروزرسانی فوری اخبار"),
            BotCommand(command="source_list", description="لیست منابع"),
            BotCommand(command="members", description="لیست اعضا"),
            BotCommand(command="source_add", description="افزودن منبع"),
            BotCommand(command="source_remove", description="حذف منبع"),
            BotCommand(command="geo_add", description="افزودن جغرافیا"),
            BotCommand(command="geo_remove", description="حذف جغرافیا"),
            BotCommand(command="topic_add", description="افزودن موضوع"),
            BotCommand(command="topic_remove", description="حذف موضوع"),
            BotCommand(command="broadcast", description="ارسال همگانی"),
        ]
        if _is_super_admin(uid):
            cmds.extend(
                [
                    BotCommand(command="admins", description="لیست ادمین ها"),
                    BotCommand(command="admin_add", description="افزودن ادمین"),
                    BotCommand(command="admin_remove", description="حذف ادمین"),
                ]
            )
        try:
            await message.bot.set_my_commands(cmds, scope=BotCommandScopeChat(chat_id=uid))
        except Exception:
            pass

    def _selector_keyboard(kind: str, options: list[TaxonomyItem], selected: set[int], next_step: str) -> InlineKeyboardMarkup:
        rows: list[list[InlineKeyboardButton]] = []
        for item in options:
            checked = "✓ " if item.id in selected else ""
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"{checked}{item.name}",
                        callback_data=f"tg:{kind}:{item.id}",
                    )
                ]
            )

        rows.append(
            [
                InlineKeyboardButton(text="انتخاب همه", callback_data=f"all:{kind}"),
                InlineKeyboardButton(text="مرحله بعد", callback_data=f"next:{next_step}"),
            ]
        )
        rows.append([InlineKeyboardButton(text=BTN_WAR, callback_data="preset:iran_war")])
        rows.append([InlineKeyboardButton(text="شروع دوباره", callback_data="flow:start")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _type_keyboard(selected_labels: set[str]) -> InlineKeyboardMarkup:
        rows: list[list[InlineKeyboardButton]] = []
        for key, label in TYPE_KEY_TO_LABEL.items():
            checked = "✓ " if label in selected_labels else ""
            rows.append([InlineKeyboardButton(text=f"{checked}{label}", callback_data=f"tg:y:{key}")])

        rows.append(
            [
                InlineKeyboardButton(text="انتخاب همه", callback_data="all:y"),
                InlineKeyboardButton(text="مرحله بعد", callback_data="next:range"),
            ]
        )
        rows.append([InlineKeyboardButton(text=BTN_WAR, callback_data="preset:iran_war")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _range_keyboard(selected_key: str) -> InlineKeyboardMarkup:
        rows: list[list[InlineKeyboardButton]] = []
        for key, label, _ in DEFAULT_TIME_RANGES:
            checked = "✓ " if key == selected_key else ""
            rows.append([InlineKeyboardButton(text=f"{checked}{label}", callback_data=f"rng:{key}")])

        rows.append([InlineKeyboardButton(text="نمایش کارت‌ها", callback_data="cards:0")])
        rows.append([InlineKeyboardButton(text=BTN_WAR, callback_data="preset:iran_war")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _nav_keyboard(page: FilteredPage) -> InlineKeyboardMarkup:
        rows: list[list[InlineKeyboardButton]] = []
        nav_row: list[InlineKeyboardButton] = []
        if page.has_prev:
            nav_row.append(
                InlineKeyboardButton(
                    text="جدیدتر",
                    callback_data=f"cards:{max(0, page.offset - config.page_size)}",
                )
            )
        if page.has_next:
            nav_row.append(
                InlineKeyboardButton(
                    text="قدیمی‌تر",
                    callback_data=f"cards:{page.offset + config.page_size}",
                )
            )
        if nav_row:
            rows.append(nav_row)

        rows.append(
            [
                InlineKeyboardButton(text="نظرسنجی سریع", callback_data="poll:quick"),
                InlineKeyboardButton(text="تغییر فیلتر", callback_data="flow:start"),
            ]
        )
        rows.append([InlineKeyboardButton(text=BTN_WAR, callback_data="preset:iran_war")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def _show_geo_step(target_message: Message, chat_id: int, edit: bool = False) -> None:
        options = db.list_geographies()
        selected = db.list_user_geo_ids(chat_id)
        text = "مرحله ۱ از ۵: جغرافیای بحران را انتخاب کنید."
        kb = _selector_keyboard("g", options, selected, "topic")
        await _send_or_edit(target_message, text, kb, edit)

    async def _show_topic_step(target_message: Message, chat_id: int, edit: bool = False) -> None:
        options = db.list_topics()
        selected = db.list_user_topic_ids(chat_id)
        text = "مرحله ۲ از ۵: موضوع را انتخاب کنید."
        kb = _selector_keyboard("t", options, selected, "source")
        await _send_or_edit(target_message, text, kb, edit)

    async def _show_source_step(target_message: Message, chat_id: int, edit: bool = False) -> None:
        options = [TaxonomyItem(id=s.id, name=s.name) for s in db.list_sources(enabled_only=True)]
        selected = db.list_user_source_ids(chat_id)
        text = "مرحله ۳ از ۵: منابع را انتخاب کنید."
        kb = _selector_keyboard("s", options, selected, "type")
        await _send_or_edit(target_message, text, kb, edit)

    async def _show_type_step(target_message: Message, chat_id: int, edit: bool = False) -> None:
        selected = db.list_user_types(chat_id)
        text = "مرحله ۴ از ۵: نوع محتوا را انتخاب کنید."
        kb = _type_keyboard(selected)
        await _send_or_edit(target_message, text, kb, edit)

    async def _show_range_step(target_message: Message, chat_id: int, edit: bool = False) -> None:
        selected = db.get_user_range(chat_id, default="24h")
        text = "مرحله ۵ از ۵: بازه زمانی انتشار را انتخاب کنید."
        kb = _range_keyboard(selected)
        await _send_or_edit(target_message, text, kb, edit)

    async def _send_or_edit(message: Message, text: str, kb: InlineKeyboardMarkup, edit: bool) -> None:
        if edit:
            try:
                await message.edit_text(text, reply_markup=kb)
                return
            except Exception:
                pass
        await message.answer(text, reply_markup=kb)

    async def _send_chunked_text(message: Message, text: str, chunk_size: int = 3900) -> None:
        remaining = (text or "").strip()
        if not remaining:
            return
        while remaining:
            if len(remaining) <= chunk_size:
                await message.answer(remaining)
                break
            cut = remaining.rfind("\n", 0, chunk_size)
            if cut < 0:
                cut = chunk_size
            chunk = remaining[:cut].strip()
            if chunk:
                await message.answer(chunk)
            remaining = remaining[cut:].strip()

    async def _render_cards(message: Message, chat_id: int, offset: int) -> None:
        page = engine.get_user_page(chat_id=chat_id, offset=offset)
        if not page.items:
            await message.answer("در این فیلتر خبری پیدا نشد. می‌توانید روی «اخبار بروز جنگ ایران» بزنید.")
            return

        for item in page.items:
            item = await engine.ensure_translated(item)
            up, down = db.get_rating_counts(item.id)

            title = engine.card_title(item)
            summary = engine.card_summary(item)
            when = format_shamsi(item.published_at, config.timezone)
            section = item.topic_name or item.content_type or "عمومی"
            keywords = _keywords_text(item, limit=5)
            source_badge = _source_badge(item)

            card_text = (
                f"تیتر: {title}\n"
                f"خلاصه: {summary}\n"
                f"منبع: {source_badge} {item.source_name}\n"
                f"بخش خبری: {section}\n"
                f"کلیدواژه‌ها: {keywords}\n"
                f"جغرافیا: {item.geography_name or 'نامشخص'}\n"
                f"نوع: {item.content_type} | اعتبار: {item.credibility_label} ({item.credibility_score}/100)\n"
                f"زمان انتشار: {when}\n"
                f"لینک اصلی: {item.link}\n"
                f"امتیاز کاربران: 👍 {up} | 👎 {down}\n"
                f"آیدی بات: {config.bot_public_tag}"
            )

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="نمایش محتوای کامل", callback_data=f"full:{item.id}:{page.offset}")],
                    [InlineKeyboardButton(text="دانلود محتوای کامل", callback_data=f"pdfi:{item.id}")],
                    [
                        InlineKeyboardButton(text=f"👍 {up}", callback_data=f"rate:{item.id}:up"),
                        InlineKeyboardButton(text=f"👎 {down}", callback_data=f"rate:{item.id}:down"),
                    ],
                ]
            )

            sent_media = False
            if item.media_url and (item.media_type or "").startswith("image/"):
                try:
                    await message.answer_photo(photo=item.media_url, caption=card_text, reply_markup=kb)
                    sent_media = True
                except Exception:
                    sent_media = False
            if not sent_media and item.media_url and (item.media_type or "").startswith("video/"):
                try:
                    await message.answer_video(video=item.media_url, caption=card_text, reply_markup=kb)
                    sent_media = True
                except Exception:
                    sent_media = False
            if not sent_media:
                await message.answer(card_text, reply_markup=kb, disable_web_page_preview=True)

        await message.answer("پیمایش کارت‌ها:", reply_markup=_nav_keyboard(page))

    async def _show_full(message: Message, chat_id: int, item_id: int, offset: int) -> None:
        item = db.get_item(item_id)
        if not item:
            await message.answer("خبر موردنظر یافت نشد.")
            return
        item = await engine.ensure_translated(item)

        title = item.translated_title or item.title
        body = item.translated_body or item.body
        when = format_shamsi(item.published_at, config.timezone)
        up, down = db.get_rating_counts(item.id)
        comments = db.list_comments(item.id, limit=3)
        section = item.topic_name or item.content_type or "عمومی"
        keywords = _keywords_text(item, limit=7)
        source_badge = _source_badge(item)

        comments_text = "\n".join(f"- {c}" for c in comments) if comments else "- نظری ثبت نشده"
        text = (
            f"تیتر اصلی: {title}\n\n"
            f"متن کامل ترجمه:\n{body[:3600]}\n\n"
            f"تاریخ و ساعت: {when}\n"
            f"منبع: {source_badge} {item.source_name}\n"
            f"بخش خبری: {section}\n"
            f"کلیدواژه‌ها: {keywords}\n"
            f"لینک محتوای اصلی: {item.link}\n"
            f"فایل متن کامل زبان اصلی (PDF): {'موجود' if item.link.lower().endswith('.pdf') else 'در لینک اصلی'}\n"
            f"اعتبار محتوا: {item.credibility_label} ({item.credibility_score}/100)\n"
            f"امتیاز کاربران: 👍 {up} | 👎 {down}\n"
            f"کامنت‌ها:\n{comments_text}\n\n"
            f"آیدی بات: {config.bot_public_tag}"
        )

        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="بازگشت به کارت‌ها", callback_data=f"cards:{offset}")],
                [InlineKeyboardButton(text="ثبت کامنت", callback_data=f"cmt:{item.id}")],
                [
                    InlineKeyboardButton(text="اشتراک‌گذاری", url=f"https://t.me/share/url?url={quote(item.link)}"),
                    InlineKeyboardButton(text="دانلود PDF", callback_data=f"pdfi:{item.id}"),
                ],
            ]
        )

        if item.media_url and (item.media_type or "").startswith("image/"):
            try:
                await message.answer_photo(photo=item.media_url)
            except Exception:
                pass
        if item.media_url and (item.media_type or "").startswith("video/"):
            try:
                await message.answer_video(video=item.media_url)
            except Exception:
                pass

        await message.answer(text, reply_markup=kb, disable_web_page_preview=True)

    @router.message(Command("start"))
    async def start_handler(message: Message) -> None:
        if not message.from_user:
            return
        _ensure_war_topic_exists()
        db.add_subscriber(message.chat.id, message.from_user.username, message.from_user.first_name)
        db.set_user_range(message.chat.id, "24h")
        await _sync_admin_commands(message)

        text = (
            "مرکز خبر فارسی فعال است.\n"
            "برای دریافت سریع، دکمه «اخبار بروز جنگ ایران» را بزنید.\n"
            "برای فیلتر حرفه‌ای، «انتخاب اخبار» را انتخاب کنید.\n\n"
            f"آیدی بات: {config.bot_public_tag}"
        )

        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=BTN_WAR, callback_data="preset:iran_war")],
                [InlineKeyboardButton(text="شروع فیلتر حرفه‌ای", callback_data="flow:start")],
            ]
        )
        await message.answer(text, reply_markup=kb)
        await message.answer("منوی فارسی فعال شد.", reply_markup=_main_keyboard(message.from_user.id))

    @router.message(Command("menu"))
    async def menu_handler(message: Message) -> None:
        if not message.from_user:
            return
        await _sync_admin_commands(message)
        await message.answer("منوی فارسی به‌روزرسانی شد.", reply_markup=_main_keyboard(message.from_user.id))

    @router.message(Command("help"))
    async def help_handler(message: Message) -> None:
        lines = [
            f"{BTN_WAR} - فعال‌سازی حالت فوری جنگ ایران",
            f"{BTN_FLOW} - انتخاب فیلتر چندمرحله‌ای",
            f"{BTN_PDF} - دریافت گزارش PDF فیلتر فعلی",
            f"{BTN_MENU} - بازسازی منوی فارسی",
            "/flow - شروع فلو انتخاب محتوا",
            "/pdf - خروجی PDF",
            "/menu - نمایش منوی ربات",
        ]
        if message.from_user and _is_admin(message.from_user.id):
            lines.extend(
                [
                    "/refresh - بروزرسانی فوری اخبار",
                    "/source_list - لیست منابع",
                    "/members - لیست کامل اعضا",
                    "/source_add <name>|<url>|<rss|html>",
                    "/source_remove <id|name>",
                    "/geo_add <name> | /geo_remove <id|name>",
                    "/topic_add <name> | /topic_remove <id|name>",
                    "/broadcast <text>",
                ]
            )
        if message.from_user and _is_super_admin(message.from_user.id):
            lines.extend([
                "/admins",
                "/admin_add <user_id>",
                "/admin_remove <user_id>",
            ])
        await message.answer("راهنما:\n" + "\n".join(lines))

    @router.message(Command("flow"))
    async def flow_handler(message: Message) -> None:
        if not message.from_user:
            return
        _ensure_war_topic_exists()
        await _show_geo_step(message, message.chat.id, edit=False)

    @router.message(Command("pdf"))
    async def pdf_handler(message: Message) -> None:
        if not message.from_user:
            return
        await message.answer("در حال تولید فایل PDF...")
        out = config.reports_dir / f"user_{message.chat.id}_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.pdf"
        path = engine.build_user_pdf(message.chat.id, out, title="گزارش فارسی کاربر")
        await message.answer_document(document=path)

    @router.message(Command("refresh"))
    async def refresh_handler(message: Message) -> None:
        if not message.from_user or not _is_admin(message.from_user.id):
            return
        await message.answer("در حال بروزرسانی منابع...")
        total, inserted = await engine.refresh_once()
        warmed = await engine.warm_translate_batch(max_items=6)
        await message.answer(f"بروزرسانی انجام شد. جمع‌آوری: {total} | جدید: {inserted} | ترجمه فوری: {warmed}")

    @router.message(Command("source_list"))
    async def source_list_handler(message: Message) -> None:
        if not message.from_user or not _is_admin(message.from_user.id):
            return
        sources = db.list_sources(enabled_only=False)
        text = "لیست منابع:\n" + "\n".join(f"{s.id}) {s.name} | {s.kind} | {s.url}" for s in sources)
        await message.answer(text[:3900])

    @router.message(Command("members"))
    async def members_handler(message: Message) -> None:
        if not message.from_user or not _is_admin(message.from_user.id):
            return
        members = db.list_subscribers_info()
        if not members:
            await message.answer("هنوز عضوی ثبت نشده است.")
            return

        lines = [f"تعداد کل اعضا: {len(members)}", "------"]
        for idx, (chat_id, username, first_name, _) in enumerate(members, start=1):
            title = f"@{username}" if username else (first_name or "-")
            lines.append(f"{idx}. {title} | {chat_id}")

        await _send_chunked_text(message, "\n".join(lines))

    @router.message(Command("source_add"))
    async def source_add_handler(message: Message) -> None:
        if not message.from_user or not _is_admin(message.from_user.id):
            return
        _, _, args = (message.text or "").partition(" ")
        parts = [p.strip() for p in args.split("|")]
        if len(parts) < 2:
            await message.answer("فرمت: /source_add name|url|rss")
            return
        kind = parts[2] if len(parts) > 2 else "rss"
        ok = db.add_source(parts[0], parts[1], kind)
        await message.answer("منبع اضافه شد." if ok else "افزودن منبع انجام نشد.")

    @router.message(Command("source_remove"))
    async def source_remove_handler(message: Message) -> None:
        if not message.from_user or not _is_admin(message.from_user.id):
            return
        _, _, args = (message.text or "").partition(" ")
        ok = db.remove_source(args.strip())
        await message.answer("منبع حذف شد." if ok else "حذف منبع انجام نشد.")

    @router.message(Command("geo_add"))
    async def geo_add_handler(message: Message) -> None:
        if not message.from_user or not _is_admin(message.from_user.id):
            return
        _, _, args = (message.text or "").partition(" ")
        ok = db.add_geography(args.strip())
        await message.answer("جغرافیا اضافه شد." if ok else "افزودن انجام نشد.")

    @router.message(Command("geo_remove"))
    async def geo_remove_handler(message: Message) -> None:
        if not message.from_user or not _is_admin(message.from_user.id):
            return
        _, _, args = (message.text or "").partition(" ")
        ok = db.remove_geography(args.strip())
        await message.answer("جغرافیا حذف شد." if ok else "حذف انجام نشد.")

    @router.message(Command("topic_add"))
    async def topic_add_handler(message: Message) -> None:
        if not message.from_user or not _is_admin(message.from_user.id):
            return
        _, _, args = (message.text or "").partition(" ")
        ok = db.add_topic(args.strip())
        await message.answer("موضوع اضافه شد." if ok else "افزودن انجام نشد.")

    @router.message(Command("topic_remove"))
    async def topic_remove_handler(message: Message) -> None:
        if not message.from_user or not _is_admin(message.from_user.id):
            return
        _, _, args = (message.text or "").partition(" ")
        ok = db.remove_topic(args.strip())
        await message.answer("موضوع حذف شد." if ok else "حذف انجام نشد.")

    @router.message(Command("broadcast"))
    async def broadcast_handler(message: Message) -> None:
        if not message.from_user or not _is_admin(message.from_user.id):
            return
        _, _, args = (message.text or "").partition(" ")
        text = args.strip()
        if not text:
            await message.answer("فرمت: /broadcast متن")
            return
        sent = 0
        failed = 0
        for chat_id in db.list_subscribers():
            try:
                await message.bot.send_message(chat_id=chat_id, text=text)
                sent += 1
            except Exception:
                failed += 1
        await message.answer(f"پخش انجام شد. موفق: {sent} | ناموفق: {failed}")

    @router.message(Command("admins"))
    async def admins_handler(message: Message) -> None:
        if not message.from_user or not _is_super_admin(message.from_user.id):
            return
        managed = db.list_bot_admins()
        lines = ["سوپرادمین‌ها:"] + [f"- {uid}" for uid in config.super_admin_ids]
        lines.append("\nادمین‌های کمکی:")
        lines.extend([f"- {uid} | {username or first_name or '-'}" for uid, username, first_name, _ in managed] or ["- موردی نیست"])
        await message.answer("\n".join(lines))

    @router.message(Command("admin_add"))
    async def admin_add_handler(message: Message) -> None:
        if not message.from_user or not _is_super_admin(message.from_user.id):
            return
        _, _, args = (message.text or "").partition(" ")
        try:
            uid = int(args.strip())
        except Exception:
            await message.answer("فرمت: /admin_add <user_id>")
            return
        ok = db.add_bot_admin(uid, None, None, added_by=message.from_user.id)
        await message.answer("ادمین اضافه شد." if ok else "این کاربر قبلا ادمین است.")

    @router.message(Command("admin_remove"))
    async def admin_remove_handler(message: Message) -> None:
        if not message.from_user or not _is_super_admin(message.from_user.id):
            return
        _, _, args = (message.text or "").partition(" ")
        try:
            uid = int(args.strip())
        except Exception:
            await message.answer("فرمت: /admin_remove <user_id>")
            return
        ok = db.remove_bot_admin(uid)
        await message.answer("ادمین حذف شد." if ok else "کاربر در لیست ادمین نبود.")

    @router.callback_query(F.data == "flow:start")
    async def cb_flow_start(callback):
        _ensure_war_topic_exists()
        await _show_geo_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer()

    @router.callback_query(F.data == "preset:iran_war")
    async def cb_preset_iran_war(callback):
        _apply_war_preset(callback.from_user.id)
        await callback.answer("حالت فوری جنگ ایران فعال شد")
        await callback.message.answer("فیلتر فوری جنگ ایران فعال شد. جدیدترین خبرها در حال نمایش است.")
        await _render_cards(callback.message, callback.from_user.id, 0)

    @router.callback_query(F.data.startswith("next:"))
    async def cb_next(callback):
        _, step = callback.data.split(":", 1)
        if step == "topic":
            await _show_topic_step(callback.message, callback.from_user.id, edit=True)
        elif step == "source":
            await _show_source_step(callback.message, callback.from_user.id, edit=True)
        elif step == "type":
            await _show_type_step(callback.message, callback.from_user.id, edit=True)
        elif step == "range":
            await _show_range_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer()

    @router.callback_query(F.data.startswith("tg:g:"))
    async def cb_toggle_geo(callback):
        gid = int(callback.data.split(":")[-1])
        db.toggle_user_geo(callback.from_user.id, gid)
        await _show_geo_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer("به‌روزرسانی شد")

    @router.callback_query(F.data.startswith("tg:t:"))
    async def cb_toggle_topic(callback):
        tid = int(callback.data.split(":")[-1])
        db.toggle_user_topic(callback.from_user.id, tid)
        await _show_topic_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer("به‌روزرسانی شد")

    @router.callback_query(F.data.startswith("tg:s:"))
    async def cb_toggle_source(callback):
        sid = int(callback.data.split(":")[-1])
        db.toggle_user_source(callback.from_user.id, sid)
        await _show_source_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer("به‌روزرسانی شد")

    @router.callback_query(F.data.startswith("tg:y:"))
    async def cb_toggle_type(callback):
        key = callback.data.split(":")[-1]
        label = TYPE_KEY_TO_LABEL.get(key)
        if label:
            db.toggle_user_type(callback.from_user.id, label)
        await _show_type_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer("به‌روزرسانی شد")

    @router.callback_query(F.data == "all:g")
    async def cb_all_geo(callback):
        db.clear_user_geo(callback.from_user.id)
        await _show_geo_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer("انتخاب همه فعال شد")

    @router.callback_query(F.data == "all:t")
    async def cb_all_topic(callback):
        db.clear_user_topic(callback.from_user.id)
        await _show_topic_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer("انتخاب همه فعال شد")

    @router.callback_query(F.data == "all:s")
    async def cb_all_source(callback):
        db.clear_user_source(callback.from_user.id)
        await _show_source_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer("انتخاب همه فعال شد")

    @router.callback_query(F.data == "all:y")
    async def cb_all_type(callback):
        db.clear_user_types(callback.from_user.id)
        await _show_type_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer("انتخاب همه فعال شد")

    @router.callback_query(F.data.startswith("rng:"))
    async def cb_range(callback):
        key = callback.data.split(":", 1)[1]
        if key not in RANGE_KEY_TO_LABEL:
            await callback.answer("کلید نامعتبر")
            return
        db.set_user_range(callback.from_user.id, key)
        await _show_range_step(callback.message, callback.from_user.id, edit=True)
        await callback.answer("بازه زمانی ثبت شد")

    @router.callback_query(F.data.startswith("cards:"))
    async def cb_cards(callback):
        offset = int(callback.data.split(":")[1])
        await callback.answer()
        await _render_cards(callback.message, callback.from_user.id, offset)

    @router.callback_query(F.data.startswith("full:"))
    async def cb_full(callback):
        _, item_id, offset = callback.data.split(":")
        await callback.answer()
        await _show_full(callback.message, callback.from_user.id, int(item_id), int(offset))

    @router.callback_query(F.data.startswith("pdfi:"))
    async def cb_pdf_item(callback):
        item_id = int(callback.data.split(":")[1])
        item = db.get_item(item_id)
        if not item:
            await callback.answer("یافت نشد", show_alert=True)
            return
        item = await engine.ensure_translated(item)
        path = config.reports_dir / f"item_{item.id}_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.pdf"
        engine.build_item_pdf(item, path)
        await callback.message.answer_document(document=path)
        await callback.answer("PDF ارسال شد")

    @router.callback_query(F.data.startswith("rate:"))
    async def cb_rate(callback):
        _, item_id, action = callback.data.split(":")
        db.set_rating(callback.from_user.id, int(item_id), 1 if action == "up" else -1)
        up, down = db.get_rating_counts(int(item_id))
        await callback.answer(f"امتیاز ثبت شد: 👍{up} 👎{down}")

    @router.callback_query(F.data.startswith("cmt:"))
    async def cb_comment(callback):
        item_id = callback.data.split(":")[1]
        db.set_user_state(callback.from_user.id, "await_comment", item_id)
        await callback.message.answer("کامنت خود را در یک پیام ارسال کنید. برای لغو، /cancel بزنید.")
        await callback.answer()

    @router.callback_query(F.data == "poll:quick")
    async def cb_poll(callback):
        topics = [t.name for t in db.list_topics()][:4]
        if len(topics) < 2:
            topics = ["امنیت", "اقتصاد", "سیاست", "فناوری"]
        await callback.message.answer_poll(
            question="کدام دسته خبر برای شما مفیدتر است؟",
            options=topics,
            is_anonymous=False,
            allows_multiple_answers=False,
        )
        await callback.answer()

    @router.message(Command("cancel"))
    async def cancel_handler(message: Message) -> None:
        db.clear_user_state(message.chat.id)
        await message.answer("عملیات کامنت لغو شد.")

    @router.message(F.text)
    async def text_handler(message: Message) -> None:
        state_key, state_value = db.get_user_state(message.chat.id)
        if state_key == "await_comment" and state_value and not (message.text or "").startswith("/"):
            db.add_comment(item_id=int(state_value), chat_id=message.chat.id, comment=message.text or "")
            db.clear_user_state(message.chat.id)
            await message.answer("کامنت ثبت شد.")
            return

        raw = (message.text or "").strip()

        if raw in {BTN_FLOW, "/flow"}:
            _ensure_war_topic_exists()
            await _show_geo_step(message, message.chat.id, edit=False)
            return

        if raw in {BTN_PDF, "/pdf"}:
            await pdf_handler(message)
            return

        if raw in {BTN_HELP, "/help"}:
            await help_handler(message)
            return

        if raw in {BTN_MENU, "/menu"}:
            await menu_handler(message)
            return

        if raw == BTN_WAR:
            _apply_war_preset(message.chat.id)
            await message.answer("حالت فوری جنگ ایران فعال شد. جدیدترین خبرها ارسال می‌شود.")
            await _render_cards(message, message.chat.id, 0)
            return

        if raw == BTN_REFRESH and message.from_user and _is_admin(message.from_user.id):
            await refresh_handler(message)
            return

        if raw == BTN_SOURCE_LIST and message.from_user and _is_admin(message.from_user.id):
            await source_list_handler(message)
            return

        if raw == BTN_MEMBERS and message.from_user and _is_admin(message.from_user.id):
            await members_handler(message)
            return

    return router

