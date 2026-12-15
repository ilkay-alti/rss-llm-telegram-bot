import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from src.config import Settings
from src.db import Database
from src.freshrss_client import Article, FreshRSSClient, FreshRSSError
from src.llm_service import LLMError, LLMService

logger = logging.getLogger(__name__)


class ContentPipeline:
    def __init__(
        self,
        settings: Settings,
        freshrss: FreshRSSClient,
        db: Database,
        llm: LLMService,
    ) -> None:
        self._settings = settings
        self._freshrss = freshrss
        self._db = db
        self._llm = llm
        self._lock = asyncio.Lock()

    async def run(
        self,
        categories: list[str],
        top_n: int,
        since: datetime | None = None,
    ) -> list[tuple[int, Article, str]]:
        async with self._lock:
            fetched: list[Article] = []
            failures = 0
            for category in categories:
                try:
                    items = await self._freshrss.fetch_unread(category)
                    fetched.extend(items)
                except FreshRSSError as exc:
                    failures += 1
                    logger.error("Kategori çekilemedi (%s): %s", category, exc)

            if failures == len(categories) and categories:
                raise FreshRSSError("Tüm FreshRSS kategorileri başarısız oldu.")

            tz = ZoneInfo(self._settings.tz)
            await self._db.set_meta("last_scan_at", datetime.now(tz).isoformat(timespec="seconds"))

            cutoff = datetime.now(timezone.utc) - timedelta(hours=self._settings.max_article_age_hours)
            deduped: dict[str, Article] = {}
            for article in fetched:
                if article.published < cutoff:
                    continue
                if since is not None and (article.crawled or article.published) <= since:
                    continue
                if article.id not in deduped:
                    deduped[article.id] = article

            if not deduped:
                return []

            unseen_ids = await self._db.filter_unseen(list(deduped.keys()))
            candidates = [art for art_id, art in deduped.items() if art_id in unseen_ids]
            if not candidates:
                return []

            selected = await self._llm.select_top_articles(candidates, n=top_n)
            results: list[tuple[int, Article, str]] = []
            for article in selected:
                try:
                    tweet_text = await self._llm.generate_tweet(article)
                    draft_id = await self._db.save_draft(article, tweet_text)
                    await self._db.mark_seen(article)
                    results.append((draft_id, article, tweet_text))
                except LLMError as exc:
                    logger.error("Taslak üretilemedi (%s): %s", article.title, exc)

            return results
