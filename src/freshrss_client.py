import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

from src.config import Settings

logger = logging.getLogger(__name__)

_WHITESPACE_RE = re.compile(r"\s+")


class FreshRSSError(Exception):
    pass


@dataclass(slots=True)
class Article:
    id: str
    title: str
    summary: str
    source: str
    category: str
    published: datetime
    url: str
    crawled: datetime | None = None
    trend_sources: int = 1
    image_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "source": self.source,
            "category": self.category,
            "published": self.published.isoformat(),
            "url": self.url,
        }


class FreshRSSClient:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        base = settings.freshrss_url.strip().rstrip("/")
        for suffix in ("/api/greader.php", "/api"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        self._base = f"{base}/api/greader.php"
        self._client = httpx.AsyncClient(timeout=20.0, transport=transport)
        self._token: str | None = None
        self._login_lock = asyncio.Lock()

    async def login(self) -> str:
        async with self._login_lock:
            url = f"{self._base}/accounts/ClientLogin"
            try:
                resp = await self._client.post(
                    url,
                    data={
                        "Email": self._settings.freshrss_user,
                        "Passwd": self._settings.freshrss_api_password,
                    },
                )
            except httpx.HTTPError as exc:
                logger.error("FreshRSS ClientLogin bağlantı hatası: %s", exc)
                raise FreshRSSError(f"FreshRSS giriş bağlantı hatası: {exc}") from exc

            if resp.status_code != 200:
                logger.error("FreshRSS ClientLogin başarısız (HTTP %s)", resp.status_code)
                raise FreshRSSError(f"FreshRSS giriş başarısız (HTTP {resp.status_code})")

            token = ""
            for line in resp.text.splitlines():
                if line.startswith("Auth="):
                    token = line.split("=", 1)[1].strip()
                    break

            if not token:
                logger.error("FreshRSS ClientLogin yanıtında Auth token bulunamadı.")
                raise FreshRSSError("FreshRSS yanıtında Auth token bulunamadı.")

            self._token = token
            logger.info("FreshRSS oturumu açıldı.")
            return token

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if self._token is None:
            await self.login()

        url = f"{self._base}{path}"
        for attempt in range(2):
            headers = dict(kwargs.pop("headers", {}) or {})
            headers["Authorization"] = f"GoogleLogin auth={self._token}"
            try:
                resp = await self._client.request(method, url, headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                logger.warning("FreshRSS HTTP hatası (%s %s): %s", method, path, exc)
                if attempt == 0:
                    self._token = None
                    await self.login()
                    continue
                raise FreshRSSError(f"FreshRSS bağlantı hatası: {exc}") from exc

            if resp.status_code in (401, 403) and attempt == 0:
                logger.warning("FreshRSS token geçersiz (HTTP %s), yeniden giriş yapılıyor.", resp.status_code)
                self._token = None
                await self.login()
                continue

            if resp.status_code >= 400:
                raise FreshRSSError(f"FreshRSS API hatası (HTTP {resp.status_code}): {path}")

            return resp

        raise FreshRSSError("FreshRSS isteği başarısız.")

    async def fetch_unread(self, category: str, limit: int | None = None) -> list[Article]:
        n = limit or self._settings.fetch_limit_per_category
        encoded_cat = quote(category, safe="")
        path = f"/reader/api/0/stream/contents/user/-/label/{encoded_cat}"
        resp = await self._request(
            "GET",
            path,
            params={
                "n": n,
                "xt": "user/-/state/com.google/read",
                "output": "json",
            },
        )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise FreshRSSError(f"FreshRSS JSON ayrıştırma hatası: {exc}") from exc

        items = payload.get("items", []) or []
        articles: list[Article] = []
        for item in items:
            try:
                article = self._parse_item(item, category)
                if article is not None:
                    articles.append(article)
            except Exception as exc:
                logger.warning("FreshRSS öğesi ayrıştırılamadı (%s): %s", category, exc)

        logger.info("FreshRSS '%s' kategorisinden %d okunmamış haber çekildi.", category, len(articles))
        return articles

    def _parse_item(self, item: dict[str, Any], category: str) -> Article | None:
        article_id = str(item.get("id") or "").strip()
        if not article_id:
            return None

        url = self._extract_url(item)
        if not url:
            return None

        raw_title = str(item.get("title") or "").strip()
        title = _clean_html(raw_title) or "(Başlıksız)"

        content_obj = item.get("content") or item.get("summary") or {}
        raw_html = str(content_obj.get("content") or "") if isinstance(content_obj, dict) else ""
        summary = _clean_html(raw_html)[:1200]

        origin = item.get("origin") or {}
        source = str(origin.get("title") or "Bilinmeyen Kaynak").strip() if isinstance(origin, dict) else "Bilinmeyen Kaynak"

        published_ts = item.get("published") or item.get("crawlTimeMsec")
        if isinstance(published_ts, str) and published_ts.isdigit():
            published_ts = int(published_ts) / 1000.0
        if isinstance(published_ts, (int, float)):
            published = datetime.fromtimestamp(float(published_ts), tz=timezone.utc)
        else:
            published = datetime.now(tz=timezone.utc)

        crawl_raw = item.get("crawlTimeMsec")
        crawled = published
        if isinstance(crawl_raw, str) and crawl_raw.isdigit():
            crawled = datetime.fromtimestamp(int(crawl_raw) / 1000.0, tz=timezone.utc)
        elif isinstance(crawl_raw, (int, float)):
            crawled = datetime.fromtimestamp(float(crawl_raw) / 1000.0, tz=timezone.utc)

        return Article(
            id=article_id,
            title=title,
            summary=summary,
            source=source,
            category=category,
            published=published,
            url=url,
            crawled=crawled,
        )

    @staticmethod
    def _extract_url(item: dict[str, Any]) -> str:
        for key in ("canonical", "alternate"):
            links = item.get(key)
            if isinstance(links, list) and links:
                first = links[0]
                if isinstance(first, dict) and first.get("href"):
                    return str(first["href"]).strip()
        return ""

    async def check_connection(self) -> bool:
        try:
            await self._request("GET", "/reader/api/0/user-info", params={"output": "json"})
            return True
        except Exception as exc:
            logger.warning("FreshRSS bağlantı kontrolü başarısız: %s", exc)
            return False

    async def close(self) -> None:
        await self._client.aclose()


def _clean_html(raw: str) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(raw, "html.parser").get_text(" ", strip=True)
    return _WHITESPACE_RE.sub(" ", text).strip()
