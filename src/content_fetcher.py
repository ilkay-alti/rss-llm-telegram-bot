import logging
import re
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from src.freshrss_client import Article

logger = logging.getLogger(__name__)

_WHITESPACE_RE = re.compile(r"\s+")
_MAX_HTML_BYTES = 524288
_USER_AGENT = "Mozilla/5.0 (compatible; FreshRssTweetBot/1.0)"
_TWEET_URL_RE = re.compile(r"^https?://(www\.)?(x\.com|twitter\.com)/.+/status/\d+", re.IGNORECASE)
_BAD_IMAGE_HINTS = ("favicon", "logo", "default-avatar", ".svg", ".ico")


def is_tweet_url(url: str) -> bool:
    return bool(_TWEET_URL_RE.match(url.strip()))


async def fetch_tweet_text_oembed(
    url: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str | None:
    cleaned_url = url.strip()
    if not is_tweet_url(cleaned_url):
        return None

    try:
        async with httpx.AsyncClient(
            timeout=8.0,
            follow_redirects=True,
            transport=transport,
            headers={"User-Agent": _USER_AGENT},
        ) as client:
            resp = await client.get(
                "https://publish.twitter.com/oembed",
                params={"url": cleaned_url, "omit_script": "true"},
            )
        if resp.status_code != 200:
            logger.warning("Tweet oEmbed alınamadı (HTTP %s): %s", resp.status_code, cleaned_url)
            return None

        payload = resp.json()
        html_frag = str(payload.get("html") or "")
        if not html_frag:
            return None

        soup = BeautifulSoup(html_frag, "html.parser")
        blockquote = soup.find("blockquote")
        if blockquote is None:
            return None

        paragraphs = [
            _WHITESPACE_RE.sub(" ", p.get_text(" ", strip=True)).strip()
            for p in blockquote.find_all("p")
        ]
        paragraphs = [p for p in paragraphs if p]
        text = "\n\n".join(paragraphs) if paragraphs else _WHITESPACE_RE.sub(" ", blockquote.get_text(" ", strip=True)).strip()
        return text or None
    except Exception as exc:
        logger.warning("Tweet oEmbed hatası (%s): %s", cleaned_url, exc)
        return None


async def enrich_article_summary(
    article: Article,
    min_len: int = 280,
    max_len: int = 2400,
    fetch_image: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Article:
    needs_summary = min_len > 0 and len(article.summary) < min_len
    needs_image = fetch_image and not article.image_url
    if not needs_summary and not needs_image:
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
        soup = BeautifulSoup(html_body, "html.parser")

        if needs_image:
            img_url = _extract_og_image(soup, article.url)
            if img_url:
                article.image_url = img_url

        if needs_summary:
            extracted = _extract_main_text(soup, min_len=min_len)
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


def _extract_og_image(soup: BeautifulSoup, base_url: str) -> str:
    selectors = (
        ("meta", {"property": "og:image"}),
        ("meta", {"property": "og:image:secure_url"}),
        ("meta", {"name": "twitter:image"}),
    )
    for tag_name, attrs in selectors:
        tag = soup.find(tag_name, attrs=attrs)
        if tag is None:
            continue
        raw_content = str(tag.get("content") or "").strip()
        if not raw_content:
            continue
        resolved = urljoin(base_url, raw_content)
        lowered = resolved.lower()
        if not lowered.startswith(("http://", "https://")):
            continue
        if any(hint in lowered for hint in _BAD_IMAGE_HINTS):
            continue
        return resolved
    return ""


def _extract_main_text(soup: BeautifulSoup, min_len: int) -> str:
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
