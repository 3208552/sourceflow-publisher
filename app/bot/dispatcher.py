from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from urllib.parse import urlencode, urlparse, urlunparse

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
    WebAppInfo,
)
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.core.database import session_scope
from app.core.settings import Settings
from app.db_models import Account, ProcessedPost, Tweet, VipUser
from app.services.account_loader import seed_accounts_from_file
from app.services.ai_router import AnalysisRouter
from app.services.datefmt import format_jalali_block
from app.services.editor import EditingService
from app.services.formatter import build_post_text
from app.services.media import MediaStorageService
from app.services.miniapp_auth import build_miniapp_access_token
from app.services.pdf_export import build_text_pdf
from app.services.pipeline import analytics_snapshot, post_requires_refresh, reprocess_tweet
from app.services.publish_targets import resolve_publish_chat_ids
from app.services.telegram import TelegramPublisher
from app.services.translation import TranslationService
from app.tasks.pipeline import run_pipeline


logger = logging.getLogger(__name__)

ALLOWED_MODELS = {"auto", "deepseek", "gemini"}
LEGACY_COMMANDS = (
    "flow",
    "pdf",
    "refresh",
    "source_list",
    "members",
    "source_add",
    "source_remove",
    "geo_add",
    "geo_remove",
    "topic_add",
    "topic_remove",
    "broadcast",
    "admins",
    "admin_add",
    "admin_remove",
)
LEGACY_BUTTON_TEXTS = {
    "انتخاب اخبار",
    "گزارش PDF",
    "اخبار فوری جنگ ایران",
    "راهنما",
    "منوی اصلی",
    "بروزرسانی فوری",
    "لیست منابع",
    "لیست اعضا",
    "وضعیت سرور",
    "مینی اپ",
    "جیمینای من",
}
LEGACY_KEYBOARD_REMOVE = ReplyKeyboardRemove()


def build_public_commands() -> list[BotCommand]:
    return [
        BotCommand(command="start", description="شروع"),
        BotCommand(command="help", description="راهنما"),
        BotCommand(command="vip_login", description="ورود ویژه"),
    ]


def build_vip_commands() -> list[BotCommand]:
    return [
        BotCommand(command="control", description="پنل مدیریت"),
        BotCommand(command="queue", description="وضعیت صف"),
        BotCommand(command="status", description="وضعیت بات"),
        BotCommand(command="publish_next", description="ارسال بعدی"),
        BotCommand(command="test_channel", description="تست کانال"),
        BotCommand(command="test_owner", description="تست به من"),
        BotCommand(command="run_pipeline", description="اجرای پایپلاین"),
        BotCommand(command="sync_accounts", description="همگام سازی منابع"),
        BotCommand(command="vip_logout", description="خروج ویژه"),
        BotCommand(command="ask", description="تحلیل متنی"),
        BotCommand(command="askpdf", description="تحلیل PDF"),
    ]


async def sync_chat_commands(message: Message, *, include_vip: bool) -> None:
    if not message.from_user:
        return
    await sync_bot_commands(
        message.bot,
        user_id=message.from_user.id,
        include_vip=include_vip,
    )


async def sync_bot_commands(bot, *, user_id: int | None = None, include_vip: bool) -> None:
    commands = build_public_commands()
    if include_vip:
        commands.extend(build_vip_commands())
    scope = BotCommandScopeChat(chat_id=user_id) if user_id is not None else BotCommandScopeDefault()
    try:
        await bot.delete_my_commands(scope=scope)
    except Exception:
        pass
    await bot.set_my_commands(commands, scope=scope)


def build_bot_router(settings: Settings) -> Router:
    router = Router()
    analysis_router = AnalysisRouter(settings)

    def admin_panel_url() -> str | None:
        raw = (settings.telegram_webhook_url or "").strip()
        if not raw:
            return None
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return None
        return urlunparse((parsed.scheme, parsed.netloc, "/admin", "", "", ""))

    def miniapp_url(user_id: int | None = None) -> str | None:
        raw = (settings.telegram_webhook_url or "").strip()
        if not raw:
            return None
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return None
        query = ""
        if user_id:
            token = build_miniapp_access_token(settings.telegram_bot_token, user_id)
            query = urlencode({"access_token": token})
        return urlunparse((parsed.scheme, parsed.netloc, "/miniapp", "", query, ""))

    def build_menu_markup(*, include_vip: bool, user_id: int | None = None) -> InlineKeyboardMarkup:
        rows: list[list[InlineKeyboardButton]] = []
        first_row = [InlineKeyboardButton(text="راهنما", callback_data="menu:help")]
        if settings.telegram_channel_url:
            first_row.append(InlineKeyboardButton(text="کانال", url=settings.telegram_channel_url))
        rows.append(first_row)

        admin_url = admin_panel_url()
        mobile_url = miniapp_url(user_id) if include_vip else None
        access_row: list[InlineKeyboardButton] = []
        if admin_url:
            access_row.append(InlineKeyboardButton(text="داشبورد", url=admin_url))
        if mobile_url:
            access_row.append(InlineKeyboardButton(text="مدیریت منابع", web_app=WebAppInfo(url=mobile_url)))
        if access_row:
            rows.append(access_row)

        if include_vip:
            rows.append(
                [
                    InlineKeyboardButton(text="وضعیت بات", callback_data="vip:status"),
                    InlineKeyboardButton(text="صف انتشار", callback_data="vip:queue"),
                ]
            )
            rows.append(
                [
                    InlineKeyboardButton(text="تست به من", callback_data="vip:test_owner"),
                    InlineKeyboardButton(text="تست به کانال", callback_data="vip:test_channel"),
                ]
            )
            rows.append(
                [
                    InlineKeyboardButton(text="انتشار بعدی", callback_data="vip:publish_next"),
                    InlineKeyboardButton(text="اجرای پایپلاین", callback_data="vip:run_pipeline"),
                ]
            )
            rows.append(
                [
                    InlineKeyboardButton(text="همگام سازی منابع", callback_data="vip:sync_accounts"),
                    InlineKeyboardButton(text="خروج ویژه", callback_data="vip:logout"),
                ]
            )
        else:
            rows.append([InlineKeyboardButton(text="ورود ویژه", callback_data="menu:vip_login")])

        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def clear_legacy_keyboard(message: Message) -> None:
        await message.answer(
            "کیبورد قدیمی حذف شد. از پنل مدیریتی تازه استفاده کنید.",
            reply_markup=LEGACY_KEYBOARD_REMOVE,
        )

    async def clear_callback_markup(callback: CallbackQuery) -> None:
        if not callback.message:
            return
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass

    async def send_menu_message(
        message: Message,
        text: str,
        *,
        include_vip: bool,
        clear_legacy: bool = False,
        target_user_id: int | None = None,
    ) -> None:
        if clear_legacy:
            await clear_legacy_keyboard(message)
        user_id = target_user_id or (message.from_user.id if message.from_user else None)
        markup = build_menu_markup(include_vip=include_vip, user_id=user_id)
        await message.answer(
            text,
            reply_markup=markup,
            disable_web_page_preview=True,
        )

    def help_text() -> str:
        channel_ref = settings.telegram_channel_url or settings.telegram_channel_id or "تنظیم نشده"
        admin_ref = admin_panel_url() or "فعال نیست"
        return (
            "SourceFlow آماده است.\n\n"
            f"کانال انتشار: {channel_ref}\n"
            f"داشبورد مدیریت: {admin_ref}\n"
            f"نام بات: {settings.telegram_bot_username}\n\n"
            "مدیریت روزمره از هر دو مسیر در دسترس است: همین دکمه‌های داخل بات و داشبورد.\n"
            "از داخل بات می‌توانید وضعیت را ببینید، تست ارسال بزنید، پایپلاین را اجرا کنید، پست بعدی صف را به کانال بفرستید و با دکمه «مدیریت منابع» دسته‌ها و اکانت‌های قابل نشر را روشن یا خاموش کنید.\n\n"
            "دستورهای مهم:\n"
            "/control\n"
            "/queue\n"
            "/status\n"
            "/publish_next\n"
            "/test_channel\n"
            "/test_owner\n"
            "/vip_login <password>\n"
            "/vip_logout\n"
            "/ask [auto|deepseek|gemini] <prompt>\n"
            "/askpdf [auto|deepseek|gemini] <prompt>\n"
            "/help"
        )

    def dashboard_relocation_text() -> str:
        target = admin_panel_url() or "آدرس داشبورد هنوز در تنظیمات ثبت نشده است."
        return (
            "داشبورد برای مدیریت کامل حساب‌ها، صف انتشار و تنظیمات کانال فعال است.\n"
            f"آدرس داشبورد:\n{target}"
        )

    def is_vip_user(user_id: int) -> bool:
        with session_scope() as session:
            row = session.scalar(
                select(VipUser).where(
                    VipUser.telegram_user_id == user_id,
                    VipUser.is_active.is_(True),
                )
            )
            return row is not None

    def is_super_admin(user_id: int) -> bool:
        return user_id in settings.super_admin_user_ids

    def has_privileged_access(user_id: int) -> bool:
        return is_super_admin(user_id) or is_vip_user(user_id)

    def allow_user(user_id: int) -> bool:
        if is_super_admin(user_id):
            return True
        if not settings.vip_allowed_user_ids:
            return True
        return user_id in settings.vip_allowed_user_ids

    async def ensure_vip(message: Message) -> bool:
        if not message.from_user:
            return False
        if has_privileged_access(message.from_user.id):
            return True
        await sync_chat_commands(message, include_vip=False)
        await send_menu_message(
            message,
            "دسترسی ویژه فعال نیست. ابتدا /vip_login <password> را بفرستید.",
            include_vip=False,
            clear_legacy=True,
        )
        return False

    async def ensure_vip_callback(callback: CallbackQuery) -> bool:
        if has_privileged_access(callback.from_user.id):
            return True
        await callback.answer("ابتدا وارد بخش ویژه شوید.", show_alert=True)
        if callback.message:
            await send_menu_message(
                callback.message,
                "برای استفاده از این دکمه ابتدا /vip_login <password> را بفرستید.",
                include_vip=False,
            )
        return False

    def parse_model_and_prompt(raw: str) -> tuple[str, str]:
        _, _, remainder = (raw or "").partition(" ")
        candidate = remainder.strip()
        if not candidate:
            return "auto", ""
        first, _, rest = candidate.partition(" ")
        if first.lower() in ALLOWED_MODELS and rest.strip():
            return first.lower(), rest.strip()
        return "auto", candidate

    async def send_chunked(message: Message, text: str) -> None:
        payload = (text or "").strip()
        while payload:
            chunk = payload[:3500]
            split_idx = chunk.rfind("\n")
            if split_idx > 800:
                chunk = chunk[:split_idx]
            await message.answer(chunk)
            payload = payload[len(chunk):].strip()

    async def safe_callback_answer(
        callback: CallbackQuery,
        text: str | None = None,
        *,
        show_alert: bool = False,
    ) -> None:
        try:
            await callback.answer(text, show_alert=show_alert)
        except TelegramBadRequest as exc:
            detail = str(exc).lower()
            if "query is too old" in detail or "query id is invalid" in detail or "query_id_invalid" in detail:
                return
            raise

    async def log_callback(callback: CallbackQuery) -> None:
        logger.info(
            "Telegram callback received user_id=%s data=%s message_id=%s",
            callback.from_user.id,
            callback.data,
            callback.message.message_id if callback.message else None,
        )

    def build_queue_text() -> str:
        with session_scope() as session:
            metrics = analytics_snapshot(session)
            queued_rows = session.scalars(
                select(ProcessedPost)
                .options(
                    joinedload(ProcessedPost.tweet)
                    .joinedload(Tweet.account)
                    .joinedload(Account.author)
                )
                .where(
                    ProcessedPost.status == "queued",
                    ProcessedPost.approval_status == "approved",
                )
                .order_by(ProcessedPost.queued_at.asc(), ProcessedPost.id.asc())
                .limit(3)
            ).unique().all()

        lines = [
            "وضعیت فعلی صف:",
            f"تعداد اکانت ها: {metrics.get('accounts', 0)}",
            f"کل توییت ها: {metrics.get('tweets_total', 0)}",
            f"اسکرپ شده: {metrics.get('tweets_scraped', 0)}",
            f"فیلتر شده: {metrics.get('tweets_filtered', 0)}",
            f"ترجمه شده: {metrics.get('tweets_translated', 0)}",
            f"پاک سازی شده: {metrics.get('tweets_cleaned', 0)}",
            f"ویرایش AI: {metrics.get('tweets_edited', 0)}",
            f"دسته بندی شده: {metrics.get('tweets_classified', 0)}",
            f"آماده انتشار: {metrics.get('tweets_ready', 0)}",
            f"منتشر شده: {metrics.get('tweets_published', 0)}",
            f"حذف شده: {metrics.get('tweets_discarded', 0)}",
            f"در انتظار تایید: {metrics.get('posts_pending', 0)}",
            f"در صف انتشار: {metrics.get('posts_queued', 0)}",
        ]
        if queued_rows:
            lines.append("")
            lines.append("سه مورد بعدی صف:")
            for index, row in enumerate(queued_rows, start=1):
                tweet = row.tweet
                if tweet is None:
                    continue
                account = tweet.account
                author = account.author if account else None
                source_name = (
                    (account.display_name if account else "")
                    or (author.name if author else "")
                    or tweet.author_username
                )
                lines.append(
                    f"{index}. {source_name} | "
                    f"{format_jalali_block(tweet.original_created_at, settings.timezone)}"
                )
        return "\n".join(lines)

    def build_stats_text() -> str:
        with session_scope() as session:
            metrics = analytics_snapshot(session)
        return (
            "آمار SourceFlow\n\n"
            f"Accounts: {metrics.get('accounts', 0)}\n"
            f"Tweets total: {metrics.get('tweets_total', 0)}\n"
            f"Scraped: {metrics.get('tweets_scraped', 0)}\n"
            f"Filtered: {metrics.get('tweets_filtered', 0)}\n"
            f"Translated: {metrics.get('tweets_translated', 0)}\n"
            f"Cleaned: {metrics.get('tweets_cleaned', 0)}\n"
            f"AI edited: {metrics.get('tweets_edited', 0)}\n"
            f"Classified: {metrics.get('tweets_classified', 0)}\n"
            f"Ready: {metrics.get('tweets_ready', 0)}\n"
            f"Published: {metrics.get('tweets_published', 0)}\n"
            f"Discarded: {metrics.get('tweets_discarded', 0)}\n"
            f"Pending approval: {metrics.get('posts_pending', 0)}\n"
            f"Queued: {metrics.get('posts_queued', 0)}"
        )

    def build_status_text() -> str:
        with session_scope() as session:
            metrics = analytics_snapshot(session)

        lines = [
            "وضعیت بات و کانال:",
            f"زمان گزارش: {format_jalali_block(datetime.now(timezone.utc), settings.timezone)}",
            f"بات: {settings.telegram_bot_username or 'ثبت نشده'}",
            f"کانال تنظیم شده: {settings.telegram_channel_url or settings.telegram_channel_id or 'ثبت نشده'}",
            f"داشبورد: {admin_panel_url() or 'فعال نیست'}",
            f"سوپرادمین ها: {', '.join(str(item) for item in settings.super_admin_user_ids) or 'ثبت نشده'}",
            f"در صف انتشار: {metrics.get('posts_queued', 0)}",
            f"در انتظار تایید: {metrics.get('posts_pending', 0)}",
            f"منتشر شده: {metrics.get('tweets_published', 0)}",
        ]
        if settings.telegram_bot_token:
            publisher = TelegramPublisher(settings)
            try:
                bot_meta = publisher.get_bot_metadata()
                lines.append(f"بات واقعی تلگرام: @{bot_meta.get('username') or '-'}")
            except Exception as exc:
                lines.append(f"خطای بررسی بات: {exc}")
            channel_chat_id = (settings.telegram_channel_id or "").strip()
            if channel_chat_id:
                try:
                    channel_meta = publisher.get_chat_metadata(channel_chat_id)
                    lines.append(
                        f"کانال واقعی تلگرام: {channel_meta.get('title') or '-'} | "
                        f"{channel_meta.get('public_url') or channel_meta.get('id') or '-'}"
                    )
                except Exception as exc:
                    lines.append(f"خطای بررسی کانال: {exc}")
        return "\n".join(lines)

    def sync_accounts_seed() -> tuple[int, str]:
        with session_scope() as session:
            inserted = seed_accounts_from_file(session, settings.accounts_seed_path)
        return inserted, str(settings.accounts_seed_path)

    def send_owner_test_message() -> tuple[str | None, str]:
        publisher = TelegramPublisher(settings)
        chat_id = (settings.telegram_owner_chat_id or "").strip()
        if not chat_id:
            raise RuntimeError("شناسه مالک برای تست ثبت نشده است.")
        text = (
            "تست مسیر بات به مالک\n"
            f"{format_jalali_block(datetime.now(timezone.utc), settings.timezone)}\n"
            "اگر این پیام را می بینید، مسیر ارسال مدیریتی بات سالم است."
        )
        return publisher.send_text_message(chat_id, text), chat_id

    def send_channel_test_message() -> tuple[str | None, str]:
        publisher = TelegramPublisher(settings)
        chat_id = (settings.telegram_channel_id or "").strip()
        if not chat_id:
            raise RuntimeError("شناسه کانال برای تست ثبت نشده است.")
        text = (
            "تست مسیر بات به کانال\n"
            f"{format_jalali_block(datetime.now(timezone.utc), settings.timezone)}\n"
            "اگر این پیام را می بینید، مسیر ارسال کانال از داخل خود بات سالم است."
        )
        return publisher.send_text_message(chat_id, text), chat_id

    def publish_next_post() -> tuple[int, str | None, str, str]:
        with session_scope() as session:
            post = session.scalar(
                select(ProcessedPost)
                .options(
                    joinedload(ProcessedPost.tweet).joinedload(Tweet.media_items),
                    joinedload(ProcessedPost.tweet)
                    .joinedload(Tweet.account)
                    .joinedload(Account.author),
                    joinedload(ProcessedPost.tweet).joinedload(Tweet.category),
                )
                .where(
                    ProcessedPost.status == "queued",
                    ProcessedPost.approval_status == "approved",
                )
                .order_by(ProcessedPost.queued_at.asc(), ProcessedPost.id.asc())
            )
            if post is None or post.tweet is None:
                raise RuntimeError("پست تاییدشده ای در صف انتشار وجود ندارد.")

            tweet = post.tweet
            if post_requires_refresh(tweet, post):
                translator = TranslationService(settings)
                editor = EditingService(settings)
                refreshed = reprocess_tweet(session, settings, tweet.id, translator, editor)
                if refreshed is None or refreshed.processed_post is None:
                    raise RuntimeError("بازپردازش پست انجام نشد.")
                tweet = refreshed
                post = refreshed.processed_post
                if post.status != "queued" or post.approval_status != "approved":
                    raise RuntimeError("پست بعد از بازپردازش دیگر در صف انتشار نیست.")

            post.warning_header = None
            post.hashtags = ""
            post.formatted_text = build_post_text(settings, tweet, post)

            media_items = MediaStorageService(settings).download_for_tweet(session, tweet)
            target_chat_ids = resolve_publish_chat_ids(session, settings)
            if not target_chat_ids:
                fallback_chat = (settings.telegram_channel_id or settings.telegram_owner_chat_id or "").strip()
                if fallback_chat:
                    target_chat_ids = [fallback_chat]
            if not target_chat_ids:
                raise RuntimeError("هیچ مقصد انتشاری برای بات ثبت نشده است.")

            message_id, chat_id = TelegramPublisher(settings).publish(
                tweet,
                post,
                media_items,
                target_chat_ids=target_chat_ids,
            )
            post.status = "published"
            post.published_at = datetime.now(timezone.utc)
            post.telegram_message_id = message_id
            post.telegram_chat_id = chat_id
            tweet.status = "published"
            return tweet.id, message_id, chat_id, tweet.link

    async def trigger_pipeline_for_user(message: Message, *, target_user_id: int | None = None) -> None:
        loop = asyncio.get_running_loop()
        try:
            job = await loop.run_in_executor(None, run_pipeline.delay)
            result_text = f"پایپلاین اجرا شد.\nحالت: celery\nشناسه تسک: {job.id}"
        except Exception:
            result = await loop.run_in_executor(None, run_pipeline.run)
            result_text = f"پایپلاین اجرا شد.\nحالت: inline\nخروجی: {result}"
        await send_menu_message(
            message,
            result_text,
            include_vip=True,
            target_user_id=target_user_id,
        )

    @router.message(Command("start"))
    @router.message(Command("help"))
    async def start_handler(message: Message) -> None:
        include_vip = bool(message.from_user and has_privileged_access(message.from_user.id))
        await sync_chat_commands(message, include_vip=include_vip)
        await send_menu_message(message, help_text(), include_vip=include_vip, clear_legacy=True)

    @router.message(Command("control"))
    @router.message(Command("menu"))
    async def control_handler(message: Message) -> None:
        include_vip = bool(message.from_user and has_privileged_access(message.from_user.id))
        await sync_chat_commands(message, include_vip=include_vip)
        text = (
            "پنل مدیریتی بات آماده است.\n"
            "از دکمه‌های همین پیام برای تست، بررسی صف، اجرای پایپلاین و ارسال به کانال استفاده کنید. برای انتخاب دسته‌ها و منابع مجاز برای نشر هم دکمه «مدیریت منابع» را بزن."
        )
        await send_menu_message(message, text, include_vip=include_vip, clear_legacy=True)

    @router.message(Command("vip_login"))
    async def vip_login_handler(message: Message) -> None:
        if not message.from_user:
            return
        super_admin = is_super_admin(message.from_user.id)
        _, _, password = (message.text or "").partition(" ")
        if not super_admin and not settings.vip_access_password:
            await sync_chat_commands(message, include_vip=False)
            await send_menu_message(
                message,
                "رمز بخش ویژه در محیط اجرا تعریف نشده است.",
                include_vip=False,
                clear_legacy=True,
            )
            return
        if not super_admin and (password.strip() != settings.vip_access_password or not allow_user(message.from_user.id)):
            await sync_chat_commands(message, include_vip=False)
            await send_menu_message(
                message,
                "رمز یا شناسه کاربری مجاز نیست.",
                include_vip=False,
                clear_legacy=True,
            )
            return

        with session_scope() as session:
            row = session.scalar(select(VipUser).where(VipUser.telegram_user_id == message.from_user.id))
            if row is None:
                row = VipUser(
                    telegram_user_id=message.from_user.id,
                    username=message.from_user.username,
                    first_name=message.from_user.first_name,
                    is_active=True,
                    last_login_at=datetime.now(timezone.utc),
                )
                session.add(row)
            else:
                row.username = message.from_user.username
                row.first_name = message.from_user.first_name
                row.is_active = True
                row.last_login_at = datetime.now(timezone.utc)
        await sync_chat_commands(message, include_vip=True)
        await send_menu_message(
            message,
            "دسترسی ویژه فعال شد.\n"
            "اکنون پنل مدیریتی تازه داخل خود بات فعال است و می توانید از دکمه ها یا دستورهای /control ، /queue ، /status ، /publish_next ، /test_channel ، /test_owner ، /sync_accounts و /run_pipeline استفاده کنید.",
            include_vip=True,
            clear_legacy=True,
        )

    @router.message(Command("vip_logout"))
    async def vip_logout_handler(message: Message) -> None:
        if not message.from_user:
            return
        if is_super_admin(message.from_user.id):
            await sync_chat_commands(message, include_vip=True)
            await send_menu_message(
                message,
                "سطح دسترسی سوپرادمین دائمی است و غیرفعال نمی شود.",
                include_vip=True,
            )
            return
        with session_scope() as session:
            row = session.scalar(select(VipUser).where(VipUser.telegram_user_id == message.from_user.id))
            if row is not None:
                row.is_active = False
        await sync_chat_commands(message, include_vip=False)
        await send_menu_message(
            message,
            "دسترسی ویژه غیرفعال شد.",
            include_vip=False,
            clear_legacy=True,
        )

    @router.message(Command("ask"))
    async def ask_handler(message: Message) -> None:
        if not await ensure_vip(message):
            return
        await sync_chat_commands(message, include_vip=True)
        model_name, prompt = parse_model_and_prompt(message.text or "")
        if not prompt:
            await send_menu_message(
                message,
                "فرمت درست:\n/ask [auto|deepseek|gemini] متن درخواست",
                include_vip=True,
            )
            return
        await send_menu_message(message, "در حال تولید پاسخ تحلیلی...", include_vip=True)
        result, engine = analysis_router.ask(prompt, model_name)
        await send_chunked(message, f"مدل: {engine}\n\n{result}")

    @router.message(Command("askpdf"))
    async def ask_pdf_handler(message: Message) -> None:
        if not await ensure_vip(message):
            return
        await sync_chat_commands(message, include_vip=True)
        model_name, prompt = parse_model_and_prompt(message.text or "")
        if not prompt:
            await send_menu_message(
                message,
                "فرمت درست:\n/askpdf [auto|deepseek|gemini] متن درخواست",
                include_vip=True,
            )
            return
        await send_menu_message(message, "در حال تولید پاسخ و فایل PDF...", include_vip=True)
        result, engine = analysis_router.ask(prompt, model_name)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        output_path = settings.reports_dir / f"analysis_{message.from_user.id}_{timestamp}.pdf"
        build_text_pdf(
            output_path=output_path,
            title="گزارش تحلیلی ویژه",
            subtitle=f"{settings.telegram_bot_username} | مدل: {engine}",
            body=result,
        )
        await message.answer_document(
            FSInputFile(output_path),
            caption=f"خروجی PDF با مدل {engine}",
            reply_markup=LEGACY_KEYBOARD_REMOVE,
        )

    @router.message(Command("queue"))
    async def queue_handler(message: Message) -> None:
        if not await ensure_vip(message):
            return
        await sync_chat_commands(message, include_vip=True)
        await send_menu_message(message, build_queue_text(), include_vip=True)

    @router.message(Command("status"))
    @router.message(Command("stats"))
    async def stats_handler(message: Message) -> None:
        if not await ensure_vip(message):
            return
        await sync_chat_commands(message, include_vip=True)
        await send_menu_message(message, build_status_text(), include_vip=True)

    @router.message(Command("test_owner"))
    async def test_owner_handler(message: Message) -> None:
        if not await ensure_vip(message):
            return
        await sync_chat_commands(message, include_vip=True)
        try:
            message_id, chat_id = send_owner_test_message()
            text = f"پیام تست به مالک ارسال شد.\nchat_id: {chat_id}\nmessage_id: {message_id or '-'}"
        except Exception as exc:
            text = f"ارسال پیام تست به مالک ناموفق بود.\n{exc}"
        await send_menu_message(message, text, include_vip=True)

    @router.message(Command("test_channel"))
    async def test_channel_handler(message: Message) -> None:
        if not await ensure_vip(message):
            return
        await sync_chat_commands(message, include_vip=True)
        try:
            message_id, chat_id = send_channel_test_message()
            text = f"پیام تست به کانال ارسال شد.\nchat_id: {chat_id}\nmessage_id: {message_id or '-'}"
        except Exception as exc:
            text = f"ارسال پیام تست به کانال ناموفق بود.\n{exc}"
        await send_menu_message(message, text, include_vip=True)

    @router.message(Command("publish_next"))
    async def publish_next_handler(message: Message) -> None:
        if not await ensure_vip(message):
            return
        await sync_chat_commands(message, include_vip=True)
        try:
            tweet_id, message_id, chat_id, link = publish_next_post()
            text = (
                "پست بعدی صف منتشر شد.\n"
                f"tweet_id: {tweet_id}\n"
                f"chat_id: {chat_id}\n"
                f"message_id: {message_id or '-'}\n"
                f"منبع: {link}"
            )
        except Exception as exc:
            text = f"انتشار پست بعدی ناموفق بود.\n{exc}"
        await send_menu_message(message, text, include_vip=True)

    @router.message(Command("sync_accounts"))
    async def sync_accounts_handler(message: Message) -> None:
        if not await ensure_vip(message):
            return
        await sync_chat_commands(message, include_vip=True)
        inserted, seed_path = sync_accounts_seed()
        await send_menu_message(
            message,
            f"همگام سازی منابع انجام شد.\nموارد جدید: {inserted}\nفایل مرجع: {seed_path}",
            include_vip=True,
        )

    @router.message(Command("run_pipeline"))
    async def run_pipeline_handler(message: Message) -> None:
        if not await ensure_vip(message):
            return
        await sync_chat_commands(message, include_vip=True)
        await trigger_pipeline_for_user(message, target_user_id=message.from_user.id if message.from_user else None)

    @router.callback_query(F.data == "menu:help")
    async def help_callback(callback: CallbackQuery) -> None:
        await log_callback(callback)
        include_vip = has_privileged_access(callback.from_user.id)
        await clear_callback_markup(callback)
        await safe_callback_answer(callback)
        if callback.message:
            await send_menu_message(callback.message, help_text(), include_vip=include_vip, target_user_id=callback.from_user.id)

    @router.callback_query(F.data == "menu:vip_login")
    async def vip_login_callback(callback: CallbackQuery) -> None:
        await log_callback(callback)
        await clear_callback_markup(callback)
        await safe_callback_answer(callback)
        if callback.message:
            await send_menu_message(
                callback.message,
                "برای ورود ویژه دستور زیر را بفرستید:\n/vip_login <password>",
                include_vip=False,
                target_user_id=callback.from_user.id,
            )

    @router.callback_query(F.data == "vip:logout")
    async def vip_logout_callback(callback: CallbackQuery) -> None:
        await log_callback(callback)
        if not await ensure_vip_callback(callback):
            return
        await clear_callback_markup(callback)
        await safe_callback_answer(callback, "خروج انجام شد.")
        if not callback.message:
            return
        if is_super_admin(callback.from_user.id):
            await send_menu_message(
                callback.message,
                "سطح دسترسی سوپرادمین دائمی است و غیرفعال نمی شود.",
                include_vip=True,
                target_user_id=callback.from_user.id,
            )
            return
        with session_scope() as session:
            row = session.scalar(select(VipUser).where(VipUser.telegram_user_id == callback.from_user.id))
            if row is not None:
                row.is_active = False
        await sync_bot_commands(callback.message.bot, user_id=callback.from_user.id, include_vip=False)
        await send_menu_message(
            callback.message,
            "دسترسی ویژه غیرفعال شد.",
            include_vip=False,
            target_user_id=callback.from_user.id,
        )

    @router.callback_query(F.data == "vip:queue")
    async def queue_callback(callback: CallbackQuery) -> None:
        await log_callback(callback)
        if not await ensure_vip_callback(callback):
            return
        await clear_callback_markup(callback)
        await safe_callback_answer(callback, "وضعیت صف به روز شد.")
        if callback.message:
            await send_menu_message(
                callback.message,
                build_queue_text(),
                include_vip=True,
                target_user_id=callback.from_user.id,
            )

    @router.callback_query(F.data == "vip:status")
    @router.callback_query(F.data == "vip:stats")
    async def stats_callback(callback: CallbackQuery) -> None:
        await log_callback(callback)
        if not await ensure_vip_callback(callback):
            return
        await clear_callback_markup(callback)
        await safe_callback_answer(callback, "وضعیت بات به روز شد.")
        if callback.message:
            await send_menu_message(
                callback.message,
                build_status_text(),
                include_vip=True,
                target_user_id=callback.from_user.id,
            )

    @router.callback_query(F.data == "vip:test_owner")
    async def test_owner_callback(callback: CallbackQuery) -> None:
        await log_callback(callback)
        if not await ensure_vip_callback(callback):
            return
        await clear_callback_markup(callback)
        try:
            message_id, chat_id = send_owner_test_message()
            text = f"پیام تست به مالک ارسال شد.\nchat_id: {chat_id}\nmessage_id: {message_id or '-'}"
            await safe_callback_answer(callback, "پیام تست برای مالک ارسال شد.")
        except Exception as exc:
            text = f"ارسال پیام تست به مالک ناموفق بود.\n{exc}"
            await safe_callback_answer(callback, "ارسال تست مالک ناموفق بود.", show_alert=True)
        if callback.message:
            await send_menu_message(
                callback.message,
                text,
                include_vip=True,
                target_user_id=callback.from_user.id,
            )

    @router.callback_query(F.data == "vip:test_channel")
    async def test_channel_callback(callback: CallbackQuery) -> None:
        await log_callback(callback)
        if not await ensure_vip_callback(callback):
            return
        await clear_callback_markup(callback)
        try:
            message_id, chat_id = send_channel_test_message()
            text = f"پیام تست به کانال ارسال شد.\nchat_id: {chat_id}\nmessage_id: {message_id or '-'}"
            await safe_callback_answer(callback, "پیام تست برای کانال ارسال شد.")
        except Exception as exc:
            text = f"ارسال پیام تست به کانال ناموفق بود.\n{exc}"
            await safe_callback_answer(callback, "ارسال تست کانال ناموفق بود.", show_alert=True)
        if callback.message:
            await send_menu_message(
                callback.message,
                text,
                include_vip=True,
                target_user_id=callback.from_user.id,
            )

    @router.callback_query(F.data == "vip:publish_next")
    async def publish_next_callback(callback: CallbackQuery) -> None:
        await log_callback(callback)
        if not await ensure_vip_callback(callback):
            return
        await clear_callback_markup(callback)
        try:
            tweet_id, message_id, chat_id, link = publish_next_post()
            text = (
                "پست بعدی صف منتشر شد.\n"
                f"tweet_id: {tweet_id}\n"
                f"chat_id: {chat_id}\n"
                f"message_id: {message_id or '-'}\n"
                f"منبع: {link}"
            )
            await safe_callback_answer(callback, "پست بعدی منتشر شد.")
        except Exception as exc:
            text = f"انتشار پست بعدی ناموفق بود.\n{exc}"
            await safe_callback_answer(callback, "انتشار انجام نشد.", show_alert=True)
        if callback.message:
            await send_menu_message(
                callback.message,
                text,
                include_vip=True,
                target_user_id=callback.from_user.id,
            )

    @router.callback_query(F.data == "vip:sync_accounts")
    async def sync_accounts_callback(callback: CallbackQuery) -> None:
        await log_callback(callback)
        if not await ensure_vip_callback(callback):
            return
        await clear_callback_markup(callback)
        await safe_callback_answer(callback, "منابع همگام شد.")
        if callback.message:
            inserted, seed_path = sync_accounts_seed()
            await send_menu_message(
                callback.message,
                f"همگام سازی منابع انجام شد.\nموارد جدید: {inserted}\nفایل مرجع: {seed_path}",
                include_vip=True,
                target_user_id=callback.from_user.id,
            )

    @router.callback_query(F.data == "vip:run_pipeline")
    async def run_pipeline_callback(callback: CallbackQuery) -> None:
        await log_callback(callback)
        if not await ensure_vip_callback(callback):
            return
        await clear_callback_markup(callback)
        await safe_callback_answer(callback, "پایپلاین اجرا شد.")
        if callback.message:
            await trigger_pipeline_for_user(callback.message, target_user_id=callback.from_user.id)

    @router.callback_query()
    async def unknown_callback_handler(callback: CallbackQuery) -> None:
        await log_callback(callback)
        include_vip = has_privileged_access(callback.from_user.id)
        await clear_callback_markup(callback)
        await safe_callback_answer(
            callback,
            "این دکمه مربوط به نسخه قدیمی است. از آخرین منوی بات استفاده کنید.",
            show_alert=True,
        )
        if callback.message:
            await send_menu_message(
                callback.message,
                "این دکمه از نسخه قبلی بات بود. منوی تازه دوباره برای شما ارسال شد.",
                include_vip=include_vip,
                target_user_id=callback.from_user.id,
            )

    @router.message(Command(*LEGACY_COMMANDS))
    async def legacy_command_handler(message: Message) -> None:
        include_vip = bool(message.from_user and has_privileged_access(message.from_user.id))
        await sync_chat_commands(message, include_vip=include_vip)
        await send_menu_message(
            message,
            "نسخه قدیمی بات غیرفعال شده است و منوی قبلی حذف شد.\n"
            "برای استفاده از نسخه فعلی /help را بزنید و برای بخش ویژه از /vip_login استفاده کنید.",
            include_vip=include_vip,
            clear_legacy=True,
        )

    @router.message(F.text.startswith("/"))
    async def unknown_command_handler(message: Message) -> None:
        include_vip = bool(message.from_user and has_privileged_access(message.from_user.id))
        await sync_chat_commands(message, include_vip=include_vip)
        await send_menu_message(
            message,
            "این دستور در نسخه فعلی بات وجود ندارد.\nبرای دیدن فرمان های معتبر /help را بزنید.",
            include_vip=include_vip,
        )

    @router.message(F.text)
    async def fallback_handler(message: Message) -> None:
        include_vip = bool(message.from_user and has_privileged_access(message.from_user.id))
        await sync_chat_commands(message, include_vip=include_vip)
        if (message.text or "").strip() in LEGACY_BUTTON_TEXTS:
            await send_menu_message(
                message,
                "دکمه های نسخه قدیمی حذف شده اند. پنل مدیریتی تازه برای شما باز شد.",
                include_vip=include_vip,
                clear_legacy=True,
            )
            return
        await send_menu_message(
            message,
            "برای ورود به بخش ویژه از /vip_login استفاده کنید.\nبرای دیدن راهنما /help را بزنید.",
            include_vip=include_vip,
        )

    return router
