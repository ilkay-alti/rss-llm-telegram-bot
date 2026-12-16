import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from telegram import BotCommand, Update
from telegram.ext import Application

from src.config import Settings, get_settings
from src.db import Database
from src.freshrss_client import FreshRSSClient
from src.llm_service import LLMService
from src.pipeline import ContentPipeline
from src.telegram_bot import register_handlers, send_drafts

logger = logging.getLogger(__name__)


def _setup_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


async def _run_scheduled_job(
    app: Application,
    settings: Settings,
    categories: list[str],
    top_n: int,
    label: str,
) -> None:
    pipeline: ContentPipeline = app.bot_data["pipeline"]
    logger.info("Zamanlanmış tarama başladı (%s): %s", label, categories)
    try:
        results = await pipeline.run(categories, top_n=top_n)
        if not results:
            logger.info("Zamanlanmış tarama (%s): yeni uygun haber yok.", label)
            return
        await send_drafts(app.bot, settings.telegram_allowed_user_id, results)
        logger.info("Zamanlanmış tarama (%s): %d taslak gönderildi.", label, len(results))
    except Exception as exc:
        logger.exception("Zamanlanmış tarama hatası (%s)", label)
        try:
            await app.bot.send_message(
                chat_id=settings.telegram_allowed_user_id,
                text=f"⚠️ Zamanlanmış tarama hatası ({label}): {exc}",
            )
        except Exception:
            logger.exception("Hata bildirimi Telegram'a gönderilemedi.")


async def _run_poll_job(app: Application, settings: Settings) -> None:
    pipeline: ContentPipeline = app.bot_data["pipeline"]
    db: Database = app.bot_data["db"]
    poll_started = datetime.now(timezone.utc)
    default_since = poll_started - timedelta(minutes=settings.poll_interval_minutes)

    raw_last = await db.get_meta("last_poll_at")
    since = default_since
    if raw_last:
        try:
            since = datetime.fromisoformat(raw_last)
            if since.tzinfo is None:
                since = since.replace(tzinfo=timezone.utc)
        except ValueError:
            since = default_since

    logger.info("Yeni haber kontrolü başladı (since=%s).", since.isoformat())
    try:
        results = await pipeline.run(settings.categories, top_n=settings.poll_top_n, since=since)
        await db.set_meta("last_poll_at", poll_started.isoformat(timespec="seconds"))
        if not results:
            logger.info("Yeni haber kontrolü: yeni haber yok.")
            return
        await send_drafts(app.bot, settings.telegram_allowed_user_id, results)
        logger.info("Yeni haber kontrolü: %d taslak gönderildi.", len(results))
    except Exception as exc:
        logger.warning("Yeni haber kontrolü hatası: %s", exc)


async def on_startup(app: Application) -> None:
    settings: Settings = app.bot_data["settings"]

    db = Database(settings.db_path)
    await db.connect()

    freshrss = FreshRSSClient(settings)
    llm = LLMService(settings)
    pipeline = ContentPipeline(settings, freshrss, db, llm)

    tz = ZoneInfo(settings.tz)
    scheduler = AsyncIOScheduler(timezone=tz)

    for idx, (hour, minute) in enumerate(settings.schedule_times):
        if idx == 0:
            job_id = "scheduled_tools"
            cats = [settings.tools_category]
            top_n = 1
        else:
            job_id = f"scheduled_news_{idx}"
            cats = settings.news_categories
            top_n = settings.select_top_n

        scheduler.add_job(
            _run_scheduled_job,
            trigger=CronTrigger(hour=hour, minute=minute, timezone=tz),
            args=[app, settings, cats, top_n, job_id],
            id=job_id,
            replace_existing=True,
            misfire_grace_time=600,
            coalesce=True,
            max_instances=1,
        )

    if settings.poll_interval_minutes > 0:
        scheduler.add_job(
            _run_poll_job,
            trigger=IntervalTrigger(minutes=settings.poll_interval_minutes, timezone=tz),
            args=[app, settings],
            id="poll_new_items",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=300,
        )

    app.bot_data.update(
        {
            "db": db,
            "freshrss": freshrss,
            "llm": llm,
            "pipeline": pipeline,
            "scheduler": scheduler,
        }
    )

    scheduler.start()
    logger.info("Zamanlayıcı başlatıldı (%d görev).", len(scheduler.get_jobs()))

    try:
        await app.bot.set_my_commands(
            [
                BotCommand("tara", "Tüm kategorileri tara ve taslak üret"),
                BotCommand("kripto", "Kripto kategorisinden 1 taslak"),
                BotCommand("makro", "Makro kategorisinden 1 taslak"),
                BotCommand("teknoloji", "AI/Yazılım kategorisinden 1 taslak"),
                BotCommand("arac", "Araçlar kategorisinden 1 taslak"),
                BotCommand("yanit", "Tweet için yanıt ve alıntı taslağı üret"),
                BotCommand("fikir", "Ham fikrinden doğal X tweet taslakları üret"),
                BotCommand("iptal", "Bekleyen yanıt/fikir girişini iptal et"),
                BotCommand("durum", "Bot ve FreshRSS durumunu göster"),
                BotCommand("yardim", "Komut listesini göster"),
            ]
        )
    except Exception as exc:
        logger.warning("Bot komutları ayarlanamadı: %s", exc)


async def on_shutdown(app: Application) -> None:
    scheduler = app.bot_data.get("scheduler")
    if scheduler is not None:
        scheduler.shutdown(wait=False)

    freshrss: FreshRSSClient | None = app.bot_data.get("freshrss")
    if freshrss is not None:
        await freshrss.close()

    db: Database | None = app.bot_data.get("db")
    if db is not None:
        await db.close()

    logger.info("Bot düzgün şekilde kapatıldı.")


def main() -> None:
    settings = get_settings()
    _setup_logging(settings.log_level)

    app = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .post_init(on_startup)
        .post_shutdown(on_shutdown)
        .build()
    )
    app.bot_data["settings"] = settings
    register_handlers(app, settings)

    logger.info("Bot başlatılıyor (izinli kullanıcı: %s)...", settings.telegram_allowed_user_id)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
