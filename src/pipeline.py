import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from src.config import Settings
from src.content_fetcher import enrich_article_summary
from src.db import Database
from src.freshrss_client import Article, FreshRSSClient, FreshRSSError
from src.llm_service import LLMError, LLMService

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-z0-9çğıöşü]+")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "has", "have",
        "into", "over", "after", "about", "new", "how", "why", "what", "when", "will",
        "bir", "için", "ile", "olan", "yeni", "son", "gibi", "ama", "daha", "çok",
    }
)


def _title_tokens(title: str) -> set[str]:
    return {
        tok
        for tok in _TOKEN_RE.findall(title.lower())
        if len(tok) >= 3 and tok not in _STOPWORDS
    }


def is_same_topic(tokens_a: set[str], tokens_b: set[str]) -> bool:
    if not tokens_a or not tokens_b:
        return False
    inter = len(tokens_a & tokens_b)
    if inter < 2:
        return False
    ratio = inter / len(tokens_a | tokens_b)
    return (inter >= 3 and ratio >= 0.28) or ratio >= 0.40


def compute_trend_clusters(articles: list[Article]) -> dict[str, int]:
    n = len(articles)
    if n == 0:
        return {}

    tokens = [_title_tokens(a.title) for a in articles]
    sources = [a.source.strip().lower() for a in articles]
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        if not tokens[i]:
            continue
        for j in range(i + 1, n):
            if sources[i] == sources[j]:
                continue
            if is_same_topic(tokens[i], tokens[j]):
                union(i, j)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    counts: dict[str, int] = {}
    for indices in groups.values():
        uniq_sources = {sources[i] for i in indices if sources[i]}
        src_count = max(1, len(uniq_sources))
        for i in indices:
            counts[articles[i].id] = src_count
    return counts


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
            if not unseen_ids:
                return []

            cluster_counts = compute_trend_clusters(list(deduped.values()))
            recent_token_sets: list[set[str]] = []
            if self._settings.topic_cooldown_hours > 0:
                recent_titles = await self._db.get_recent_seen_titles(
                    self._settings.topic_cooldown_hours
                )
                recent_token_sets = [
                    toks for t in recent_titles if (toks := _title_tokens(t))
                ]

            candidates: list[Article] = []
            for art_id, art in deduped.items():
                if art_id not in unseen_ids:
                    continue
                art_tokens = _title_tokens(art.title)
                if recent_token_sets and any(
                    is_same_topic(art_tokens, rt) for rt in recent_token_sets
                ):
                    logger.info(
                        "Konu tekrarı elendi (son %ds): %s",
                        self._settings.topic_cooldown_hours,
                        art.title,
                    )
                    continue
                art.trend_sources = cluster_counts.get(art_id, 1)
                candidates.append(art)

            if not candidates:
                return []

            feedback_examples = await self._db.get_feedback_examples()
            selected = await self._llm.select_top_articles(
                candidates,
                n=top_n,
                feedback_examples=feedback_examples,
            )
            results: list[tuple[int, Article, str]] = []
            batch_token_sets: list[set[str]] = []
            for article in selected:
                art_tokens = _title_tokens(article.title)
                if batch_token_sets and any(
                    is_same_topic(art_tokens, bt) for bt in batch_token_sets
                ):
                    logger.info("Aynı turda konu tekrarı atlandı: %s", article.title)
                    continue
                try:
                    article = await enrich_article_summary(
                        article,
                        min_len=self._settings.enrich_min_summary_len,
                        fetch_image=True,
                    )
                    tweet_text = await self._llm.generate_tweet(
                        article,
                        feedback_examples=feedback_examples,
                    )
                    draft_id = await self._db.save_draft(article, tweet_text)
                    await self._db.mark_seen(article)
                    if art_tokens:
                        batch_token_sets.append(art_tokens)
                    results.append((draft_id, article, tweet_text))
                except LLMError as exc:
                    logger.error("Taslak üretilemedi (%s): %s", article.title, exc)

            return results
