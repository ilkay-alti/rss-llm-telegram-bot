import html
import logging
from datetime import datetime, timezone
from typing import Any

from telegram import (
    Bot,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    filters,
)

from src.config import Settings
from src.db import Database
from src.freshrss_client import Article, FreshRSSClient
from src.llm_service import LLMService, deserialize_variants
from src.pipeline import ContentPipeline

logger = logging.getLogger(__name__)

_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
_MAX_TG_LEN = 4096

HELP_TEXT = (
    "<b>FreshRSS → X İçerik Asistanı</b>\n\n"
    "<b>Komutlar:</b>\n"
    "/tara — Tüm kategorileri tarar ve en iyi taslakları üretir\n"
    "/kripto — Kripto kategorisinden 1 taslak\n"
    "/makro — Makro finans kategorisinden 1 taslak\n"
    "/teknoloji — AI / Yazılım kategorisinden 1 taslak\n"
    "/arac — Araçlar kategorisinden kaydetmelik 1 taslak\n"
    "/durum — Son tarama, DB ve FreshRSS bağlantı durumu\n"
    "/yardim — Bu yardım mesajını gösterir\n\n"
    "<i>Yeni haberler periyodik olarak otomatik kontrol edilir.</i>"
)


def draft_keyboard(draft_id: int, feedback: int = 0) -> InlineKeyboardMarkup:
    like_label = "👍 Beğenildi ✅" if feedback == 1 else "👍 Beğendim"
    dislike_label = "👎 Beğenilmedi ❌" if feedback == -1 else "👎 Beğenmedim"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🔄 Yeniden Yaz", callback_data=f"rw:{draft_id}"),
                InlineKeyboardButton("🧵 Flood Yap", callback_data=f"th:{draft_id}"),
                InlineKeyboardButton("🗑️ Sil", callback_data="del"),
            ],
            [
                InlineKeyboardButton(like_label, callback_data=f"fb:{draft_id}:1"),
                InlineKeyboardButton(dislike_label, callback_data=f"fb:{draft_id}:-1"),
            ],
        ]
    )


def delete_only_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🗑️ Sil", callback_data="del")]])


def format_draft(
    category: str,
    title: str,
    tweet_text: str,
    url: str,
    source: str = "",
    trend_sources: int = 1,
) -> str:
    variants = deserialize_variants(tweet_text)
    cat_esc = html.escape(category)
    source_part = f" · {html.escape(source)}" if source else ""
    hook_part = f" · <code>{html.escape(variants.hook_style)}</code>" if variants.hook_style else ""
    trend_part = f" · 🔥 {trend_sources} kaynak" if trend_sources >= 2 else ""
    header = f"📰 <b>{cat_esc}</b>{source_part}{hook_part}{trend_part}\n<i>{html.escape(title)}</i>"
    footer = f"İlk yorum linki: {html.escape(url)}"

    if variants.short and variants.long:
        short_esc = html.escape(variants.short)
        long_esc = html.escape(variants.long)
        short_block = f"<b>A · Kısa Hot Take</b> ({len(variants.short)} krk)\n<pre>{short_esc}</pre>"
        long_header = f"<b>B · Uzun Analiz</b> ({len(variants.long)} krk)\n"
        overhead = (
            len(header)
            + len(short_block)
            + len(long_header)
            + len("<pre></pre>")
            + len(footer)
            + 8
        )
        max_long_esc = max(200, _MAX_TG_LEN - overhead)
        if len(long_esc) > max_long_esc:
            long_esc = long_esc[: max_long_esc - 3].rstrip() + "..."
        long_block = f"{long_header}<pre>{long_esc}</pre>"
        return f"{header}\n\n{short_block}\n\n{long_block}\n\n{footer}"

    single_text = variants.long or variants.short
    overhead = len(header) + len(footer) + len("\n\n<pre></pre>\n\n")
    max_tweet_escaped = max(200, _MAX_TG_LEN - overhead)
    tweet_esc = html.escape(single_text)
    if len(tweet_esc) > max_tweet_escaped:
        tweet_esc = tweet_esc[: max_tweet_escaped - 3].rstrip() + "..."

    return f"{header}\n\n<pre>{tweet_esc}</pre>\n\n{footer}"


def format_thread(category: str, title: str, tweets: list[str], url: str) -> list[str]:
    header = f"🧵 <b>Flood</b> · {html.escape(category)}\n<i>{html.escape(title)}</i>"
    footer = f"İlk yorum linki: {html.escape(url)}"
    blocks = [f"<pre>{html.escape(t)}</pre>" for t in tweets]

    messages: list[str] = []
    current = header
    for block in blocks:
        candidate = f"{current}\n\n{block}"
        if len(candidate) + len(footer) + 2 <= _MAX_TG_LEN:
            current = candidate
        else:
            messages.append(current)
            current = block

    if len(current) + len(footer) + 2 <= _MAX_TG_LEN:
        messages.append(f"{current}\n\n{footer}")
    else:
        messages.append(current)
        messages.append(footer)

    return messages


async def send_drafts(
    bot: Bot,
    chat_id: int,
    results: list[tuple[int, Article, str]],
) -> None:
    for draft_id, article, tweet_text in results:
        text = format_draft(
            category=article.category,
            title=article.title,
            tweet_text=tweet_text,
            url=article.url,
            source=article.source,
            trend_sources=article.trend_sources,
        )
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=draft_keyboard(draft_id),
            link_preview_options=_NO_PREVIEW,
        )


def _get_services(context: ContextTypes.DEFAULT_TYPE) -> dict[str, Any]:
    return context.application.bot_data


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(HELP_TEXT, parse_mode=ParseMode.HTML)


async def _run_manual_scan(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    categories: list[str],
    top_n: int,
) -> None:
    if not update.message or not update.effective_chat:
        return

    services = _get_services(context)
    pipeline: ContentPipeline = services["pipeline"]
    status_msg = await update.message.reply_text("⏳ Taranıyor...")

    try:
        results = await pipeline.run(categories, top_n=top_n)
    except Exception as exc:
        logger.exception("Manuel tarama hatası")
        await status_msg.edit_text(f"⚠️ Tarama hatası: {exc}")
        return

    if not results:
        await status_msg.edit_text("ℹ️ Yeni uygun haber bulunamadı.")
        return

    try:
        await status_msg.delete()
    except BadRequest:
        pass

    await send_drafts(context.bot, update.effective_chat.id, results)


async def cmd_tara(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = _get_services(context)["settings"]
    await _run_manual_scan(update, context, settings.categories, settings.select_top_n)


async def cmd_kripto(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = _get_services(context)["settings"]
    await _run_manual_scan(update, context, [settings.crypto_category], 1)


async def cmd_makro(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = _get_services(context)["settings"]
    await _run_manual_scan(update, context, [settings.macro_category], 1)


async def cmd_teknoloji(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = _get_services(context)["settings"]
    await _run_manual_scan(update, context, [settings.ai_category], 1)


async def cmd_arac(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings: Settings = _get_services(context)["settings"]
    await _run_manual_scan(update, context, [settings.tools_category], 1)


async def cmd_durum(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return

    services = _get_services(context)
    settings: Settings = services["settings"]
    db: Database = services["db"]
    freshrss: FreshRSSClient = services["freshrss"]
    scheduler = services.get("scheduler")

    try:
        last_scan = await db.get_meta("last_scan_at") or "Henüz yok"
        last_poll = await db.get_meta("last_poll_at") or "Henüz yok"
        seen_count = await db.count_seen()
        liked_cnt, disliked_cnt = await db.count_feedback()
        freshrss_ok = await freshrss.check_connection()
        conn_icon = "✅ Bağlı" if freshrss_ok else "❌ Erişilemiyor"

        next_runs: list[str] = []
        if scheduler is not None:
            for job in scheduler.get_jobs():
                if job.next_run_time:
                    next_runs.append(f"{job.id}: {job.next_run_time.strftime('%H:%M')}")
        schedule_line = ", ".join(next_runs) if next_runs else "Yok"

        msg = (
            "<b>Bot Durumu</b>\n\n"
            f"• <b>FreshRSS:</b> {conn_icon}\n"
            f"• <b>Son Tarama:</b> {html.escape(last_scan)}\n"
            f"• <b>Son Yeni Haber Kontrolü:</b> {html.escape(last_poll)}\n"
            f"• <b>İşlenen Haber:</b> {seen_count}\n"
            f"• <b>Geri Bildirim:</b> 👍 {liked_cnt} / 👎 {disliked_cnt}\n"
            f"• <b>LLM Modeli:</b> <code>{html.escape(settings.llm_model)}</code>\n"
            f"• <b>Sonraki Görevler:</b> {html.escape(schedule_line)}"
        )
        await update.message.reply_text(msg, parse_mode=ParseMode.HTML)
    except Exception as exc:
        logger.exception("Durum komutu hatası")
        await update.message.reply_text(f"⚠️ Durum alınamadı: {exc}")


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return

    services = _get_services(context)
    settings: Settings = services["settings"]
    user = update.effective_user
    if user is None or user.id != settings.telegram_allowed_user_id:
        await query.answer()
        return

    data = query.data or ""
    if data == "del":
        await query.answer()
        if query.message:
            try:
                await query.message.delete()
            except BadRequest:
                await query.edit_message_text("🗑️ Silindi")
        return

    db: Database = services["db"]
    llm: LLMService = services["llm"]

    if data.startswith("rw:"):
        try:
            draft_id = int(data.split(":", 1)[1])
        except ValueError:
            await query.answer("Geçersiz taslak.", show_alert=True)
            return

        draft = await db.get_draft(draft_id)
        if not draft:
            await query.answer("Taslak veritabanında bulunamadı.", show_alert=True)
            return

        await query.answer("Yeniden yazılıyor...")
        article = _article_from_draft(draft)
        try:
            feedback_examples = await db.get_feedback_examples()
            new_text = await llm.generate_tweet(
                article,
                variation=draft["draft_text"],
                feedback_examples=feedback_examples,
            )
            await db.update_draft_text(draft_id, new_text)
            await db.set_draft_feedback(draft_id, 0)
            formatted = format_draft(
                category=article.category,
                title=article.title,
                tweet_text=new_text,
                url=article.url,
            )
            await query.edit_message_text(
                text=formatted,
                parse_mode=ParseMode.HTML,
                reply_markup=draft_keyboard(draft_id, 0),
                link_preview_options=_NO_PREVIEW,
            )
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                logger.warning("Mesaj düzenleme hatası: %s", exc)
        except Exception as exc:
            logger.exception("Yeniden yazma hatası (draft_id=%s)", draft_id)
            if query.message:
                await query.message.reply_text(f"⚠️ Yeniden yazılamadı: {exc}")
        return

    if data.startswith("fb:"):
        parts = data.split(":")
        if len(parts) != 3:
            await query.answer("Geçersiz geri bildirim.", show_alert=True)
            return
        try:
            draft_id = int(parts[1])
            score = int(parts[2])
            if score not in (1, -1):
                raise ValueError
        except ValueError:
            await query.answer("Geçersiz geri bildirim.", show_alert=True)
            return

        draft = await db.get_draft(draft_id)
        if not draft:
            await query.answer("Taslak veritabanında bulunamadı.", show_alert=True)
            return

        current = int(draft.get("feedback") or 0)
        new_score = 0 if current == score else score
        await db.set_draft_feedback(draft_id, new_score)
        try:
            await query.edit_message_reply_markup(reply_markup=draft_keyboard(draft_id, new_score))
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                logger.warning("Buton güncelleme hatası: %s", exc)

        if new_score == 1:
            await query.answer("👍 Beğenildi olarak kaydedildi")
        elif new_score == -1:
            await query.answer("👎 Beğenilmedi olarak kaydedildi")
        else:
            await query.answer("Geri bildirim kaldırıldı")
        return

    if data.startswith("th:"):
        try:
            draft_id = int(data.split(":", 1)[1])
        except ValueError:
            await query.answer("Geçersiz taslak.", show_alert=True)
            return

        draft = await db.get_draft(draft_id)
        if not draft:
            await query.answer("Taslak veritabanında bulunamadı.", show_alert=True)
            return

        await query.answer("Flood hazırlanıyor...")
        article = _article_from_draft(draft)
        try:
            feedback_examples = await db.get_feedback_examples()
            tweets = await llm.generate_thread(article, feedback_examples=feedback_examples)
            chunks = format_thread(article.category, article.title, tweets, article.url)
            if query.message:
                for idx, chunk in enumerate(chunks):
                    markup = delete_only_keyboard() if idx == len(chunks) - 1 else None
                    await query.message.reply_text(
                        text=chunk,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                        link_preview_options=_NO_PREVIEW,
                    )
        except Exception as exc:
            logger.exception("Flood üretme hatası (draft_id=%s)", draft_id)
            if query.message:
                await query.message.reply_text(f"⚠️ Flood oluşturulamadı: {exc}")
        return

    await query.answer()


def _article_from_draft(draft: dict[str, Any]) -> Article:
    return Article(
        id=str(draft["article_id"]),
        title=str(draft["original_title"]),
        summary=str(draft["original_summary"]),
        source="",
        category=str(draft["category"]),
        published=datetime.now(timezone.utc),
        url=str(draft["article_url"]),
    )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("Telegram işleyici hatası (update=%s)", update, exc_info=context.error)


def register_handlers(app: Application, settings: Settings) -> None:
    user_filter = filters.User(user_id=settings.telegram_allowed_user_id)

    app.add_handler(CommandHandler(["start", "yardim"], cmd_start, filters=user_filter))
    app.add_handler(CommandHandler("tara", cmd_tara, filters=user_filter))
    app.add_handler(CommandHandler("kripto", cmd_kripto, filters=user_filter))
    app.add_handler(CommandHandler("makro", cmd_makro, filters=user_filter))
    app.add_handler(CommandHandler("teknoloji", cmd_teknoloji, filters=user_filter))
    app.add_handler(CommandHandler("arac", cmd_arac, filters=user_filter))
    app.add_handler(CommandHandler("durum", cmd_durum, filters=user_filter))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_error_handler(on_error)
