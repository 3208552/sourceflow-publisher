from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from aiogram import Bot
from aiogram.types import FSInputFile, InputStoryContentPhoto

from app.config import AppConfig
from app.db import Database
from app.models import StoredNewsItem, TopicScore
from app.services.nlp import (
    PersianLanguageService,
    build_factcheck,
    is_attack_alert_against_iran,
    is_attack_alert,
    looks_persian,
    is_relevant_to_topics,
)
from app.services.publisher import publish_item
from app.services.reporting import create_pdf_report, create_report_poster
from app.sources import NewsCollector
from app.utils import format_shamsi, format_shamsi_range, strip_star_emojis

logger = logging.getLogger(__name__)


class NewsOrchestrator:
    def __init__(
        self,
        config: AppConfig,
        db: Database,
        bot: Bot,
        collector: NewsCollector,
        nlp: PersianLanguageService,
    ):
        self.config = config
        self.db = db
        self.bot = bot
        self.collector = collector
        self.nlp = nlp
        self._publish_lock = asyncio.Lock()
        self._fast_alert_lock = asyncio.Lock()
        self._report_lock = asyncio.Lock()
        self._pin_lock = asyncio.Lock()

    @staticmethod
    def _requires_balanced_verification(item: StoredNewsItem) -> bool:
        hay = f"{item.source_name} {item.source_url}".lower()
        tokens = (
            "iranintl",
            "iranintltv",
            "iran international",
            "iranintl.tv",
        )
        return any(token in hay for token in tokens)

    def _get_publish_targets(self) -> list[str]:
        return self.db.list_publish_targets(self.config.target_channel_id)

    async def cleanup_expired_pins(self) -> None:
        if self._pin_lock.locked():
            return
        async with self._pin_lock:
            state = self.db.get_pin_state(self.config.target_channel_id)
            if not state:
                return
            message_id, pinned_at = state
            if datetime.utcnow() - pinned_at < timedelta(hours=24):
                return
            try:
                await self.bot.unpin_chat_message(
                    chat_id=self.config.target_channel_id,
                    message_id=message_id,
                )
            except Exception as exc:
                logger.warning("Failed to unpin expired message %s: %s", message_id, exc)
            finally:
                self.db.clear_pin_state(self.config.target_channel_id)

    async def _maybe_pin_daily_important(
        self,
        *,
        is_attack: bool,
        factcheck_evidence: int,
        message_ids: dict[str, int],
    ) -> None:
        # Important posts policy: attack alerts or high cross-source corroboration.
        is_important = is_attack or factcheck_evidence >= 3
        if not is_important:
            return

        target = self.config.target_channel_id
        target_msg_id = message_ids.get(str(target))
        if not target_msg_id:
            return

        await self.cleanup_expired_pins()

        # Keep one pinned important message per day window.
        if self.db.get_pin_state(target):
            return

        try:
            await self.bot.pin_chat_message(
                chat_id=target,
                message_id=target_msg_id,
                disable_notification=True,
            )
            self.db.set_pin_state(target, target_msg_id, datetime.utcnow())
        except Exception as exc:
            logger.warning("Failed to pin important post %s: %s", target_msg_id, exc)

    async def _send_message_to_targets(self, text: str) -> tuple[int, int]:
        sent = 0
        failed = 0
        for chat_id in self._get_publish_targets():
            try:
                await self.bot.send_message(chat_id=chat_id, text=text)
                sent += 1
            except Exception:
                failed += 1
        return sent, failed

    async def _send_document_to_targets(self, path: Path, caption: str) -> tuple[int, int, dict[str, int]]:
        sent = 0
        failed = 0
        message_ids: dict[str, int] = {}
        for chat_id in self._get_publish_targets():
            try:
                sent_message = await self.bot.send_document(
                    chat_id=chat_id,
                    document=FSInputFile(path),
                    caption=caption,
                )
                sent += 1
                message_ids[str(chat_id)] = int(sent_message.message_id)
            except Exception:
                failed += 1
        return sent, failed, message_ids

    async def _send_photo_to_targets(self, path: Path, caption: str) -> tuple[int, int]:
        sent = 0
        failed = 0
        for chat_id in self._get_publish_targets():
            try:
                await self.bot.send_photo(chat_id=chat_id, photo=FSInputFile(path), caption=caption)
                sent += 1
            except Exception:
                failed += 1
        return sent, failed

    async def _pin_daily_report(self, message_ids: dict[str, int]) -> None:
        pinned_in_group = False
        for chat_id, message_id in message_ids.items():
            if int(message_id) <= 0:
                continue

            is_group = False
            try:
                chat = await self.bot.get_chat(chat_id=chat_id)
                chat_type = str(getattr(chat, "type", ""))
                is_group = chat_type in {"group", "supergroup"}
            except Exception:
                is_group = False

            if not is_group:
                continue

            try:
                await self.bot.pin_chat_message(
                    chat_id=chat_id,
                    message_id=message_id,
                    disable_notification=True,
                )
                pinned_in_group = True
            except Exception as exc:
                logger.warning("Failed to pin daily report in group %s/%s: %s", chat_id, message_id, exc)

        if pinned_in_group:
            return

        # Fallback: if no group target exists, keep previous behavior on the main target.
        target = self.config.target_channel_id
        target_msg_id = message_ids.get(str(target))
        if not target_msg_id:
            return
        try:
            await self.bot.pin_chat_message(
                chat_id=target,
                message_id=target_msg_id,
                disable_notification=True,
            )
            self.db.set_pin_state(target, target_msg_id, datetime.utcnow())
        except Exception as exc:
            logger.warning("Failed to pin daily report %s: %s", target_msg_id, exc)

    @staticmethod
    def _joined_text(item: StoredNewsItem) -> str:
        return " ".join(
            [
                (item.translated_title or "").strip(),
                (item.translated_body or "").strip(),
                (item.title or "").strip(),
                (item.body or "").strip(),
            ]
        ).lower()

    @staticmethod
    def _is_video_item(item: StoredNewsItem) -> bool:
        media_type = (item.media_type or "").lower()
        if media_type.startswith("video/"):
            return True
        media_url = (item.media_url or "").lower()
        return any(media_url.endswith(ext) for ext in (".mp4", ".mov", ".mkv", ".webm", ".m4v"))

    @classmethod
    def _is_force_publish_nayaforiraq_video(cls, item: StoredNewsItem) -> bool:
        source_hay = f"{item.source_name} {item.source_url}".lower()
        if "nayaforiraq" not in source_hay:
            return False
        return cls._is_video_item(item)

    def _compute_strategic_metrics(self, items: list[StoredNewsItem]) -> dict[str, int | str]:
        attack_terms = (
            "حمله",
            "موشک",
            "پهپاد",
            "بمباران",
            "attack",
            "strike",
            "missile",
            "drone",
            "rocket",
            "raid",
        )
        iran_terms = ("ایران", "tehran", "iran", "تهران")
        israel_terms = ("اسرائیل", "israel", "idf", "تل آویو", "تل‌آویو")
        us_terms = ("آمریکا", "امریکا", "usa", "u.s.", "us ", "centcom", "آمریکایی")

        diplomacy_terms = (
            "دیپلماسی",
            "مذاکره",
            "گفتگو",
            "توافق",
            "آتش بس",
            "آتش‌بس",
            "میانجی",
            "diplomacy",
            "talks",
            "negotiation",
            "ceasefire",
        )
        preventive_terms = (
            "پدافند",
            "رهگیری",
            "آماده‌باش",
            "آماده باش",
            "هشدار",
            "پیشگیر",
            "تخلیه",
            "پناهگاه",
            "siren",
            "intercept",
            "air defense",
            "alert",
            "evacuation",
        )

        attack_to_iran = 0
        iran_to_israel = 0
        iran_to_us = 0
        diplomacy = 0
        preventive = 0

        for item in items:
            text = self._joined_text(item)
            if not text:
                continue

            has_attack = any(term in text for term in attack_terms)
            has_iran = any(term in text for term in iran_terms)
            has_israel = any(term in text for term in israel_terms)
            has_us = any(term in text for term in us_terms)

            if has_attack and has_iran:
                attack_patterns = [
                    r"(حمله|موشک|پهپاد).{0,18}به.{0,6}ایران",
                    r"ایران.{0,20}(هدف|زیر\s*حمله|تحت\s*حمله)",
                    r"(attack|strike|missile).{0,20}(on|in).{0,10}iran",
                ]
                if any(re.search(pattern, text) for pattern in attack_patterns) or (has_israel and has_attack):
                    attack_to_iran += 1

            if has_attack and has_iran and has_israel:
                iran_to_israel_patterns = [
                    r"ایران.{0,20}(حمله|موشک|پهپاد).{0,20}اسرائیل",
                    r"(حمله|موشک|پهپاد).{0,20}ایران.{0,20}به.{0,8}اسرائیل",
                    r"iran.{0,24}(attack|strike|missile).{0,24}israel",
                ]
                if any(re.search(pattern, text) for pattern in iran_to_israel_patterns):
                    iran_to_israel += 1

            if has_attack and has_iran and has_us:
                iran_to_us_patterns = [
                    r"ایران.{0,20}(حمله|موشک|پهپاد).{0,20}(آمریکا|امریکا|منافع\s*آمریکا)",
                    r"(حمله|موشک|پهپاد).{0,20}ایران.{0,20}(آمریکا|امریکا|پایگاه)",
                    r"iran.{0,24}(attack|strike|missile).{0,24}(us|usa|american|centcom)",
                ]
                if any(re.search(pattern, text) for pattern in iran_to_us_patterns):
                    iran_to_us += 1

            if any(term in text for term in diplomacy_terms):
                diplomacy += 1
            if any(term in text for term in preventive_terms):
                preventive += 1

        military_total = attack_to_iran + iran_to_israel + iran_to_us
        ratio_base = diplomacy if diplomacy > 0 else 1
        tension_ratio = military_total / ratio_base

        if tension_ratio >= 3:
            tension_label = "تنش بسیار بالا"
        elif tension_ratio >= 1.5:
            tension_label = "تنش بالا"
        elif tension_ratio >= 0.8:
            tension_label = "تنش متوسط"
        else:
            tension_label = "غلبه نسبی فضای دیپلماتیک"

        return {
            "total_items": len(items),
            "attack_to_iran": attack_to_iran,
            "iran_to_israel": iran_to_israel,
            "iran_to_us": iran_to_us,
            "diplomacy": diplomacy,
            "preventive": preventive,
            "tension_label": tension_label,
        }

    @staticmethod
    def _pct_change_text(current: int, previous: int) -> str:
        if previous <= 0:
            return "0%" if current == 0 else "جدید"
        delta = ((current - previous) / previous) * 100
        return f"{delta:+.0f}%"

    def _build_strategic_insights(self, metrics: dict[str, int | str]) -> list[str]:
        return [
            f"کل خبرهای تحلیل‌شده: {metrics['total_items']} مورد",
            f"حملات علیه ایران: {metrics['attack_to_iran']} مورد",
            f"اقدامات تهاجمی منتسب به ایران علیه اسرائیل: {metrics['iran_to_israel']} مورد",
            f"اقدامات تهاجمی منتسب به ایران علیه آمریکا/منافع آن: {metrics['iran_to_us']} مورد",
            f"رویدادهای دیپلماتیک: {metrics['diplomacy']} مورد",
            f"اقدامات پیشگیرانه/پدافندی: {metrics['preventive']} مورد",
            f"وضعیت کلی بازه: {metrics['tension_label']}",
        ]

    def _build_strategic_insights_en(self, metrics: dict[str, int | str]) -> list[str]:
        return [
            f"Analyzed news: {metrics['total_items']}",
            f"Attacks against Iran: {metrics['attack_to_iran']}",
            f"Iran-attributed attacks vs Israel: {metrics['iran_to_israel']}",
            f"Iran-attributed attacks vs U.S. assets: {metrics['iran_to_us']}",
            f"Diplomatic events: {metrics['diplomacy']}",
            f"Preventive/defense actions: {metrics['preventive']}",
            f"Overall tension: {metrics['tension_label']}",
        ]

    def _build_day_compare_insights(
        self,
        current_metrics: dict[str, int | str],
        previous_metrics: dict[str, int | str],
    ) -> list[str]:
        rows = [
            ("total_items", "کل خبرها"),
            ("attack_to_iran", "حملات علیه ایران"),
            ("iran_to_israel", "اقدامات از ایران علیه اسرائیل"),
            ("iran_to_us", "اقدامات از ایران علیه آمریکا/منافع آن"),
            ("diplomacy", "رویدادهای دیپلماتیک"),
            ("preventive", "اقدامات پیشگیرانه/پدافندی"),
        ]

        lines: list[str] = []
        for key, label in rows:
            current_value = int(current_metrics[key])  # type: ignore[arg-type]
            previous_value = int(previous_metrics[key])  # type: ignore[arg-type]
            delta = current_value - previous_value
            lines.append(
                f"{label}: امروز {current_value} | روز قبل {previous_value} | "
                f"تغییر {delta:+d} ({self._pct_change_text(current_value, previous_value)})"
            )

        lines.append(
            f"روند تنش: امروز {current_metrics['tension_label']} | روز قبل {previous_metrics['tension_label']}"
        )
        return lines

    def _build_source_reliability_insights(self, items: list[StoredNewsItem]) -> list[str]:
        if len(items) < 3:
            return []

        source_stats: dict[str, dict[str, float]] = {}
        for item in items:
            fact = build_factcheck(item, items)
            row = source_stats.setdefault(
                item.source_name,
                {
                    "count": 0.0,
                    "evidence_sum": 0.0,
                },
            )
            row["count"] += 1
            row["evidence_sum"] += float(fact.evidence_count)

        ranked: list[tuple[str, int, float, float]] = []
        for source_name, row in source_stats.items():
            count = int(row["count"])
            if count <= 0:
                continue
            avg_evidence = float(row["evidence_sum"]) / float(count)
            # Weighted score to reduce noise from one-off posts.
            weighted_score = avg_evidence * (0.75 + min(count, 10) / 20.0)
            ranked.append((source_name, count, avg_evidence, weighted_score))

        if not ranked:
            return []

        eligible = [row for row in ranked if row[1] >= 2] or ranked
        truthful = max(eligible, key=lambda row: (row[3], row[2], row[1]))
        liar = min(eligible, key=lambda row: (row[3], row[2], -row[1]))

        if truthful[0] == liar[0] and len(eligible) > 1:
            ordered = sorted(eligible, key=lambda row: row[3], reverse=True)
            truthful = ordered[0]
            liar = ordered[-1]

        return [
            (
                "راستگوترین رسانه روز (برآورد مشابهت): "
                f"{truthful[0]} | میانگین تایید متقابل: {truthful[2]:.2f} | تعداد خبر: {truthful[1]}"
            ),
            (
                "دروغگوترین رسانه روز (برآورد مشابهت): "
                f"{liar[0]} | میانگین تایید متقابل: {liar[2]:.2f} | تعداد خبر: {liar[1]}"
            ),
        ]

    @staticmethod
    def _source_distribution_for_items(items: list[StoredNewsItem]) -> list[TopicScore]:
        counts = Counter(item.source_name for item in items)
        return [TopicScore(keyword=name, count=count) for name, count in counts.most_common()]

    def _topic_distribution_for_items(self, items: list[StoredNewsItem], topics: list[str]) -> list[TopicScore]:
        if not topics:
            return []

        counts: dict[str, int] = {topic: 0 for topic in topics}
        for item in items:
            text = self._joined_text(item)
            for topic in topics:
                if topic.lower() in text:
                    counts[topic] += 1

        ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
        return [TopicScore(keyword=topic, count=count) for topic, count in ranked if count > 0]

    @staticmethod
    def _timeline_distribution_for_items(items: list[StoredNewsItem]) -> list[TopicScore]:
        counts = Counter(item.published_at.strftime("%H:00") for item in items)
        return [TopicScore(keyword=bucket, count=counts[bucket]) for bucket in sorted(counts.keys())]

    @staticmethod
    def _topic_slug(topic: str) -> str:
        slug = re.sub(r"[^0-9A-Za-z]+", "_", topic).strip("_").lower()
        return slug[:24] or "topic"

    async def _post_report_story(self, poster_path: Path, caption: str) -> None:
        business_connection_id = (self.config.business_connection_id or "").strip()
        if not business_connection_id:
            return
        if not self.config.super_admin_ids:
            return

        temp_message = None
        admin_chat_id = int(self.config.super_admin_ids[0])
        try:
            # Upload poster first to get a Telegram file_id, then reuse for story.
            temp_message = await self.bot.send_photo(
                chat_id=admin_chat_id,
                photo=FSInputFile(poster_path),
            )
            photo_sizes = list(getattr(temp_message, "photo", []) or [])
            if not photo_sizes:
                return
            photo_file_id = str(photo_sizes[-1].file_id)
            await self.bot.post_story(
                business_connection_id=business_connection_id,
                content=InputStoryContentPhoto(photo=photo_file_id),
                active_period=86400,
                caption=caption[:180],
                post_to_chat_page=True,
            )
        except Exception as exc:
            logger.info("Story post skipped/failed: %s", exc)
        finally:
            if temp_message:
                try:
                    await self.bot.delete_message(
                        chat_id=admin_chat_id,
                        message_id=temp_message.message_id,
                    )
                except Exception:
                    pass

    async def send_topic_report_to_chat(self, chat_id: int, topic: str, hours: int = 24) -> Path | None:
        topic_text = (topic or "").strip()
        if not topic_text:
            return None

        safe_hours = max(1, min(int(hours), 168))

        async with self._report_lock:
            end = datetime.utcnow()
            start = end - timedelta(hours=safe_hours)
            range_shamsi = format_shamsi_range(start, end, self.config.timezone)
            report_caption = f"گزارش از ساعت {format_shamsi(start, self.config.timezone)} تا {format_shamsi(end, self.config.timezone)}"

            candidates = self.db.list_posted_between(start=start, end=end)
            topic_lower = topic_text.lower()
            items = [item for item in candidates if topic_lower in self._joined_text(item)]
            if not items:
                return None

            configured_topics = self.db.list_topics()
            topic_list = configured_topics.copy()
            if topic_text.lower() not in [token.lower() for token in configured_topics]:
                topic_list.insert(0, topic_text)

            source_scores = self._source_distribution_for_items(items)
            topic_scores = self._topic_distribution_for_items(items, topic_list)
            timeline_scores = self._timeline_distribution_for_items(items)
            strategic_metrics = self._compute_strategic_metrics(items)
            strategic_insights = self._build_strategic_insights(strategic_metrics)

            raw_lines = [f"- {item.translated_title or item.title}" for item in items[:120]]
            summary = await self.nlp.summarize_to_fa("\n".join(raw_lines), max_chars=7000)
            summary = strip_star_emojis(summary)

            filename = f"topic_{self._topic_slug(topic_text)}_{end.strftime('%Y%m%d_%H%M')}.pdf"
            output_path = self.config.reports_dir / filename
            create_pdf_report(
                output_path=output_path,
                title=f"گزارش موضوعی: {topic_text}",
                subtitle=f"موضوع: {topic_text} | بازه: {range_shamsi}",
                items=items,
                summary_text=summary,
                channel_url=self.config.target_channel_url,
                channel_tag=self.config.channel_public_tag,
                logo_path=self.config.logo_path,
                pdf_font_path=self.config.pdf_font_path,
                source_scores=source_scores,
                topic_scores=topic_scores,
                timeline_scores=timeline_scores,
                strategic_insights=strategic_insights,
                day_compare_insights=None,
            )

            try:
                await self.bot.send_document(
                    chat_id=chat_id,
                    document=FSInputFile(output_path),
                    caption=report_caption,
                )
            except Exception as exc:
                logger.warning("Failed to send topic report to %s: %s", chat_id, exc)
                return None

            return output_path

    async def collect_and_publish(self) -> None:
        if self._publish_lock.locked():
            logger.info("collect_and_publish is already running")
            return

        async with self._publish_lock:
            await self.cleanup_expired_pins()
            logger.info("Collect cycle started")
            collected = await self.collector.collect_all()
            inserted = 0
            for item in collected:
                if self.db.add_news_item(item):
                    inserted += 1
            logger.info("Collected: %s, inserted new: %s", len(collected), inserted)

            topics = self.db.list_topics()
            pending = self.db.list_unposted(limit=120)
            recent_candidates = self.db.list_recent_items(hours=6)
            cycle_now = datetime.utcnow()
            posted_count = 0
            max_posts_per_cycle = 10
            publish_targets = self._get_publish_targets()

            for item in pending:
                force_naya_video = self._is_force_publish_nayaforiraq_video(item)
                if posted_count >= max_posts_per_cycle and not force_naya_video:
                    continue

                if not force_naya_video and cycle_now - item.published_at > timedelta(hours=8):
                    self.db.mark_discarded(item.id)
                    continue

                joined = f"{item.title}\n{item.body}"
                if not force_naya_video and not is_relevant_to_topics(joined, topics):
                    self.db.mark_discarded(item.id)
                    continue

                if force_naya_video:
                    translated_title = await self.nlp.translate_to_fa(item.title, max_chars=700)
                    translated_body = await self.nlp.translate_to_fa((item.body or "")[:1800], max_chars=1800)
                else:
                    if item.translated_title:
                        translated_title = item.translated_title
                    else:
                        translated_title = item.title if looks_persian(item.title) else await self.nlp.translate_to_fa(item.title)

                    if item.translated_body:
                        translated_body = item.translated_body
                    else:
                        translated_body = item.body if looks_persian(item.body) else await self.nlp.translate_to_fa(item.body)
                translated_title = strip_star_emojis(translated_title)
                translated_body = strip_star_emojis(translated_body)
                self.db.save_translations(item.id, translated_title, translated_body)

                item.translated_title = translated_title
                item.translated_body = translated_body

                factcheck = build_factcheck(item, recent_candidates)
                if self._requires_balanced_verification(item) and factcheck.evidence_count < 2:
                    # Hold this source until it has enough cross-source corroboration.
                    logger.info(
                        "Policy hold item=%s source=%s evidence=%s",
                        item.id,
                        item.source_name,
                        factcheck.evidence_count,
                    )
                    continue
                attack = is_attack_alert(f"{translated_title} {translated_body}")

                posted, message_ids = await publish_item(
                    bot=self.bot,
                    config=self.config,
                    item=item,
                    translated_title=translated_title,
                    translated_body=translated_body,
                    factcheck=factcheck,
                    is_attack=attack,
                    target_chat_ids=publish_targets,
                )
                if posted:
                    self.db.mark_posted(item.id)
                    await self._maybe_pin_daily_important(
                        is_attack=attack,
                        factcheck_evidence=factcheck.evidence_count,
                        message_ids=message_ids,
                    )
                    if not force_naya_video:
                        posted_count += 1
                    await asyncio.sleep(0.5)

            logger.info("Collect cycle finished")

    async def collect_and_publish_fast_alerts(self) -> None:
        if not self.config.fast_alert_enabled:
            return
        if self._fast_alert_lock.locked():
            return

        async with self._fast_alert_lock:
            await self.cleanup_expired_pins()
            collected = await self.collector.collect_fast_alert_candidates()
            if not collected:
                return

            inserted_keys: set[tuple[str, str]] = set()
            for item in collected:
                if self.db.add_news_item(item):
                    inserted_keys.add((item.source_name, item.external_id))

            if not inserted_keys:
                return

            pending = self.db.list_unposted(limit=220)
            pending_items = [it for it in pending if (it.source_name, it.external_id) in inserted_keys]
            if not pending_items:
                return

            recent_candidates = self.db.list_recent_items(hours=2)
            cycle_now = datetime.utcnow()
            max_alert_age = timedelta(minutes=20)
            max_posts_per_cycle = 2
            posted_count = 0
            publish_targets = self._get_publish_targets()
            fast_source_urls: set[str] = set()
            for raw_source in (self.config.fast_x_sources + self.config.fast_telegram_sources + self.config.fast_bale_sources):
                token = raw_source.strip()
                if not token:
                    continue
                fast_source_urls.add(token)
                if token.startswith("@"):
                    handle = token[1:]
                    fast_source_urls.add(f"https://t.me/{handle}")
                    fast_source_urls.add(f"https://ble.ir/{handle}")
                    fast_source_urls.add(f"https://ble.ir/s/{handle}")

            for item in sorted(pending_items, key=lambda row: row.published_at):
                if posted_count >= max_posts_per_cycle:
                    break

                if cycle_now - item.published_at > max_alert_age:
                    self.db.mark_discarded(item.id)
                    continue

                raw_text = f"{item.title}\n{item.body}".strip()
                source_is_critical = item.source_url in fast_source_urls

                if not is_attack_alert_against_iran(raw_text, strict=not source_is_critical):
                    self.db.mark_discarded(item.id)
                    continue

                if item.translated_title:
                    translated_title = item.translated_title
                else:
                    translated_title = item.title if looks_persian(item.title) else await self.nlp.translate_to_fa(item.title, max_chars=380)

                if item.translated_body:
                    translated_body = item.translated_body
                else:
                    short_body = (item.body or "")[:900]
                    translated_body = short_body if looks_persian(short_body) else await self.nlp.translate_to_fa(short_body, max_chars=900)
                translated_title = strip_star_emojis(translated_title)
                translated_body = strip_star_emojis(translated_body)

                self.db.save_translations(item.id, translated_title, translated_body)
                item.translated_title = translated_title
                item.translated_body = translated_body

                factcheck = build_factcheck(item, recent_candidates)
                if self._requires_balanced_verification(item) and factcheck.evidence_count < 2:
                    continue
                posted, message_ids = await publish_item(
                    bot=self.bot,
                    config=self.config,
                    item=item,
                    translated_title=translated_title,
                    translated_body=translated_body,
                    factcheck=factcheck,
                    is_attack=True,
                    target_chat_ids=publish_targets,
                )
                if posted:
                    self.db.mark_posted(item.id)
                    await self._maybe_pin_daily_important(
                        is_attack=True,
                        factcheck_evidence=factcheck.evidence_count,
                        message_ids=message_ids,
                    )
                    posted_count += 1
                    await asyncio.sleep(1.2)
                else:
                    # Avoid infinite retry loops on sources/chats under flood limits.
                    self.db.mark_discarded(item.id)

    async def send_hourly_report(self) -> Path | None:
        if self._report_lock.locked():
            logger.info("send_hourly_report is already running")
            return None

        async with self._report_lock:
            end = datetime.utcnow()
            start = end - timedelta(hours=1)
            range_shamsi = format_shamsi_range(start, end, self.config.timezone)
            report_caption = f"گزارش از ساعت {format_shamsi(start, self.config.timezone)} تا {format_shamsi(end, self.config.timezone)}"
            items = self.db.list_posted_between(start=start, end=end)
            if not items:
                await self._send_message_to_targets(report_caption)
                return None

            source_scores = self.db.source_distribution(start, end)
            topic_scores = self.db.topic_distribution(start, end, self.db.list_topics())
            timeline_scores = self.db.hourly_timeseries(start, end)
            strategic_metrics = self._compute_strategic_metrics(items)
            strategic_insights = self._build_strategic_insights(strategic_metrics)
            strategic_insights_en = self._build_strategic_insights_en(strategic_metrics)

            raw_lines = [f"- {item.translated_title or item.title}" for item in items[:40]]
            summary = await self.nlp.summarize_to_fa("\n".join(raw_lines))
            summary = strip_star_emojis(summary)

            filename = f"hourly_{end.strftime('%Y%m%d_%H%M')}.pdf"
            output_path = self.config.reports_dir / filename
            poster_path = self.config.reports_dir / f"hourly_{end.strftime('%Y%m%d_%H%M')}_poster.png"

            create_pdf_report(
                output_path=output_path,
                title="گزارش ساعتی هوشمند اخبار",
                subtitle=f"بازه: {range_shamsi}",
                items=items,
                summary_text=summary,
                channel_url=self.config.target_channel_url,
                channel_tag=self.config.channel_public_tag,
                logo_path=self.config.logo_path,
                pdf_font_path=self.config.pdf_font_path,
                source_scores=source_scores,
                topic_scores=topic_scores,
                timeline_scores=timeline_scores,
                strategic_insights=strategic_insights,
                day_compare_insights=None,
            )

            create_report_poster(
                output_path=poster_path,
                title="Hourly Report",
                subtitle=f"Range: {range_shamsi}",
                highlights=strategic_insights_en,
                channel_tag=self.config.channel_public_tag,
                channel_url=self.config.target_channel_url,
                logo_path=self.config.logo_path,
                pdf_font_path=self.config.pdf_font_path,
                chart_scores=timeline_scores,
                english_only=True,
            )

            await self._send_photo_to_targets(
                poster_path,
                report_caption,
            )
            await self._post_report_story(poster_path, report_caption)

            await self._send_document_to_targets(
                output_path,
                report_caption,
            )
            return output_path

    async def send_daily_summary(self) -> Path | None:
        end = datetime.utcnow()
        start = end - timedelta(hours=24)
        prev_start = start - timedelta(hours=24)
        prev_end = start
        today_range_shamsi = format_shamsi_range(start, end, self.config.timezone)
        report_caption = f"گزارش از ساعت {format_shamsi(start, self.config.timezone)} تا {format_shamsi(end, self.config.timezone)}"

        items = self.db.list_posted_between(start=start, end=end)
        if not items:
            await self._send_message_to_targets(report_caption)
            return None

        source_scores = self.db.source_distribution(start, end)
        topic_scores = self.db.topic_distribution(start, end, self.db.list_topics())
        timeline_scores = self.db.hourly_timeseries(start, end)
        previous_items = self.db.list_posted_between(start=prev_start, end=prev_end)

        current_metrics = self._compute_strategic_metrics(items)
        previous_metrics = self._compute_strategic_metrics(previous_items)
        reliability_insights = self._build_source_reliability_insights(items)
        strategic_insights = self._build_strategic_insights(current_metrics)
        day_compare_insights = self._build_day_compare_insights(current_metrics, previous_metrics)

        raw_lines = [f"- {item.translated_title or item.title}" for item in items[:120]]
        summary = await self.nlp.summarize_to_fa("\n".join(raw_lines), max_chars=7000)
        summary = strip_star_emojis(summary)

        await self._send_message_to_targets(report_caption)

        filename = f"daily_{end.strftime('%Y%m%d_%H%M')}.pdf"
        output_path = self.config.reports_dir / filename
        poster_path = self.config.reports_dir / f"daily_{end.strftime('%Y%m%d_%H%M')}_poster.png"
        create_pdf_report(
            output_path=output_path,
            title="گزارش ۲۴ ساعته اخبار",
            subtitle=f"بازه: {today_range_shamsi}",
            items=items,
            summary_text=summary,
            channel_url=self.config.target_channel_url,
            channel_tag=self.config.channel_public_tag,
            logo_path=self.config.logo_path,
            pdf_font_path=self.config.pdf_font_path,
            source_scores=source_scores,
            topic_scores=topic_scores,
            timeline_scores=timeline_scores,
            strategic_insights=reliability_insights + strategic_insights,
            day_compare_insights=day_compare_insights,
        )

        create_report_poster(
            output_path=poster_path,
            title="گزارش ۲۴ ساعته",
            subtitle=f"بازه: {today_range_shamsi}",
            highlights=reliability_insights + day_compare_insights + strategic_insights,
            channel_tag=self.config.channel_public_tag,
            channel_url=self.config.target_channel_url,
            logo_path=self.config.logo_path,
            pdf_font_path=self.config.pdf_font_path,
            chart_scores=timeline_scores,
        )
        await self._send_photo_to_targets(
            poster_path,
            report_caption,
        )
        await self._post_report_story(poster_path, report_caption)

        _, _, message_ids = await self._send_document_to_targets(
            output_path,
            report_caption,
        )
        await self._pin_daily_report(message_ids)
        return output_path

    async def broadcast_message(self, text: str) -> tuple[int, int]:
        sent = 0
        failed = 0
        subscribers = set(self.db.list_subscribers())
        for chat_id in subscribers:
            try:
                await self.bot.send_message(chat_id=chat_id, text=text)
                sent += 1
            except Exception:
                failed += 1

        for chat_id in self._get_publish_targets():
            try:
                numeric_chat = int(str(chat_id))
                if numeric_chat in subscribers:
                    continue
            except Exception:
                pass
            try:
                await self.bot.send_message(chat_id=chat_id, text=text)
                sent += 1
            except Exception:
                failed += 1

        return sent, failed

    async def broadcast_copy(self, from_chat_id: int, message_id: int) -> tuple[int, int]:
        sent = 0
        failed = 0

        subscribers = set(self.db.list_subscribers())
        for chat_id in subscribers:
            try:
                await self.bot.copy_message(chat_id=chat_id, from_chat_id=from_chat_id, message_id=message_id)
                sent += 1
            except Exception:
                failed += 1

        for chat_id in self._get_publish_targets():
            try:
                numeric_chat = int(str(chat_id))
                if numeric_chat in subscribers:
                    continue
            except Exception:
                pass
            try:
                await self.bot.copy_message(
                    chat_id=chat_id,
                    from_chat_id=from_chat_id,
                    message_id=message_id,
                )
                sent += 1
            except Exception:
                failed += 1

        return sent, failed
