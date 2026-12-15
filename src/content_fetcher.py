import logging
import re

import httpx
from bs4 import BeautifulSoup

from src.freshrss_client import Article

logger = logging.getLogger(__name__)

_WHITESPACE_RE = re.compile(r"\s+")
_MAX_HTML_BYTES = 524288
_USER_AGENT = "Mozilla/5.0 (compatible; FreshRssTweetBot/1.0)"


async def enrich_article_summary(
    article: Article,
    min_len: int = 280,
    max_len: int = 2400,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Article:
    if min_len <= 0 or len(article.summary) >= min_len:
        return article
    if not article.url.startswith(("http://", "https://")):
        return article

    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=True,
            transport=transport,
            headers={"User-Agent": _USER_AGENT},
        ) as client:
            resp = await client.get(article.url)

        if resp.status_code != 200:
            logger.warning(
                "Haber gövdesi çekilemedi (HTTP %s): %s",
                resp.status_code,
                article.url,
            )
            return article

        content_type = resp.headers.get("content-type", "").lower()
        if "text/html" not in content_type:
            return article

        html_body = resp.text[:_MAX_HTML_BYTES]
        extracted = _extract_main_text(html_body, min_len=min_len)
        if len(extracted) > len(article.summary):
            article.summary = extracted[:max_len]
            logger.info(
                "Haber gövdesi zenginleştirildi (%d krk): %s",
                len(article.summary),
                article.title,
            )
    except Exception as exc:
        logger.warning("Haber gövdesi zenginleştirme hatası (%s): %s", article.url, exc)

    return article


def _extract_main_text(html_body: str, min_len: int) -> str:
    soup = BeautifulSoup(html_body, "html.parser")
    for tag in soup.select("script, style, nav, header, footer, aside, noscript, form"):
        tag.decompose()

    paragraphs: list[str] = []
    container = soup.find("article") or soup.find("main")
    if container is not None:
        paragraphs = [
            _WHITESPACE_RE.sub(" ", p.get_text(" ", strip=True)).strip()
            for p in container.find_all("p")
        ]
        paragraphs = [p for p in paragraphs if p]

    joined = " ".join(paragraphs)
    if len(joined) < min_len:
        fallback = [
            _WHITESPACE_RE.sub(" ", p.get_text(" ", strip=True)).strip()
            for p in soup.find_all("p")
        ]
        fallback = [p for p in fallback if len(p) >= 40]
        if len(" ".join(fallback)) > len(joined):
            joined = " ".join(fallback)

    return _WHITESPACE_RE.sub(" ", joined).strip()
