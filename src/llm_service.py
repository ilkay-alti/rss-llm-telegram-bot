import json
import logging
import re
from typing import Any

from openai import AsyncOpenAI, OpenAIError

from src.config import Settings
from src.freshrss_client import Article

logger = logging.getLogger(__name__)

_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_FENCE_RE = re.compile(r"^```(?:json|text|markdown)?\s*|\s*```$", re.IGNORECASE)
_THREAD_PREFIX_RE = re.compile(r"^\d+/\d+\s*")


class LLMError(Exception):
    pass


class LLMService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = AsyncOpenAI(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            timeout=60.0,
            max_retries=2,
        )

    async def _chat(self, system: str, user: str, temperature: float | None = None) -> str:
        temp = self._settings.llm_temperature if temperature is None else temperature
        try:
            resp = await self._client.chat.completions.create(
                model=self._settings.llm_model,
                temperature=temp,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            )
        except OpenAIError as exc:
            logger.error("LLM API hatası: %s", exc)
            raise LLMError(f"LLM API hatası: {exc}") from exc

        content = resp.choices[0].message.content if resp.choices else None
        if not content or not content.strip():
            raise LLMError("LLM boş yanıt döndürdü.")
        return content.strip()

    @staticmethod
    def _extract_json(text: str) -> Any:
        cleaned = _FENCE_RE.sub("", text.strip()).strip()
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass

        for pattern in (r"\{.*\}", r"\[.*\]"):
            match = re.search(pattern, cleaned, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
                except json.JSONDecodeError:
                    continue
        raise ValueError("Geçerli JSON bulunamadı.")

    async def select_top_articles(self, articles: list[Article], n: int = 2) -> list[Article]:
        ordered = sorted(articles, key=lambda a: a.published, reverse=True)
        if len(ordered) <= n:
            return ordered

        candidates = ordered[:40]
        payload = [
            {
                "idx": idx,
                "title": art.title,
                "category": art.category,
                "source": art.source,
                "summary": art.summary[:400],
                "published": art.published.isoformat(),
            }
            for idx, art in enumerate(candidates)
        ]

        system = (
            "Sen kripto, makro finans, yapay zeka/yazılım ve açık kaynak araçlar nişinde "
            "Türkçe X (Twitter) içerik stratejistisin. Verilen haber listesinden X'te en yüksek "
            "etkileşim, tartışma veya kaydetme (bookmark) alma potansiyeline sahip en fazla "
            f"{n} haberi seç. Aynı konuyu tekrar eden haberleri ele.\n"
            f'SADECE şu JSON formatında yanıt ver: {{"selected": [idx1, ...]}}'
        )
        user = json.dumps(payload, ensure_ascii=False)

        try:
            raw = await self._chat(system, user, temperature=0.2)
            data = self._extract_json(raw)
            indices = data.get("selected", []) if isinstance(data, dict) else data
            selected: list[Article] = []
            seen_idx: set[int] = set()
            for idx in indices:
                if isinstance(idx, int) and 0 <= idx < len(candidates) and idx not in seen_idx:
                    seen_idx.add(idx)
                    selected.append(candidates[idx])
                if len(selected) >= n:
                    break
            if selected:
                logger.info("LLM %d aday içinden %d haber seçti.", len(candidates), len(selected))
                return selected
        except Exception as exc:
            logger.warning("LLM haber seçimi başarısız, en güncel %d habere dönülüyor: %s", n, exc)

        return candidates[:n]

    async def generate_tweet(self, article: Article, variation: str | None = None) -> str:
        is_tools = article.category == self._settings.tools_category
        format_hint = (
            "Bu içerik bir araç/açık kaynak paylaşımıdır. 'Kaydetmelik araç' formatını kullan:\n"
            "- Araç ne işe yarar?\n"
            "- Neden önemli / hangi problemi çözüyor?\n"
            "- Kimler kullanmalı?"
            if is_tools
            else "Gövdede 2-3 kısa paragraf veya madde işaretiyle net, somut bilgi ve analiz ver."
        )

        system = (
            "Sen kripto, makro ekonomi, yapay zeka/yazılım ve açık kaynak araçlar konularında "
            "yazan deneyimli bir Türkçe X (Twitter) içerik üreticisisin.\n\n"
            "Kurallar:\n"
            "- Doğal, akıcı, çeviri kokmayan, teknik terimlere hakim Türkçe yaz.\n"
            "- İlk satır dikkat çekici bir kanca (hook) cümlesi olsun.\n"
            f"- {format_hint}\n"
            "- Kapanışta etkileşim/yorum tetikleyen kısa bir soru veya çıkarım olsun.\n"
            "- Ana metne KESİNLİKLE link/URL koyma.\n"
            "- Gereksiz hashtag spam'i yapma (en fazla 1-2 alakalı etiket veya hiç kullanma).\n"
            "- Öz ve okunabilir ol (ideal olarak 280-650 karakter, en fazla ~1000 karakter).\n"
            "- Sadece tweet metnini döndür; açıklama, başlık veya tırnak işareti ekleme."
        )

        user_parts = [
            f"Kategori: {article.category}",
            f"Kaynak: {article.source}",
            f"Başlık: {article.title}",
            f"Özet: {article.summary}",
        ]
        temp = self._settings.llm_temperature
        if variation:
            user_parts.append(
                f"Önceki taslak:\n{variation}\n\n"
                "Lütfen tamamen farklı bir açı ve farklı bir hook cümlesiyle yeniden yaz."
            )
            temp = min(1.2, temp + 0.2)

        raw = await self._chat(system, "\n".join(user_parts), temperature=temp)
        return self._clean_tweet(raw)

    async def generate_thread(self, article: Article) -> list[str]:
        system = (
            "Sen Türkçe X (Twitter) için teknik ve akıcı flood (tweet zinciri) yazan bir uzmansın.\n"
            "Verilen haberi 3-4 tweetlik numaralı flood formatına çevir.\n"
            "Kurallar:\n"
            "- Her tweet ideal olarak 280 karakter civarında, kısa ve vurucu olsun.\n"
            "- Her tweet '1/4', '2/4' gibi sıra numarasıyla başlasın.\n"
            "- İlk tweet güçlü bir hook olsun; son tweet kısa bir çıkarım veya soru ile kapansın.\n"
            "- Metinlerin içine KESİNLİKLE link/URL koyma.\n"
            "- Doğal, çeviri kokmayan Türkçe kullan; en fazla 1-2 alakalı hashtag (tercihen hiç).\n"
            'SADECE şu JSON formatında yanıt ver: {"tweets": ["1/4 ...", "2/4 ..."]}'
        )
        user = (
            f"Kategori: {article.category}\n"
            f"Kaynak: {article.source}\n"
            f"Başlık: {article.title}\n"
            f"Özet: {article.summary}"
        )

        raw = await self._chat(system, user, temperature=self._settings.llm_temperature)
        tweets = self._parse_thread(raw)
        if not tweets:
            raise LLMError("Flood tweetleri ayrıştırılamadı.")
        return tweets

    def _parse_thread(self, raw: str) -> list[str]:
        items: list[str] = []
        try:
            data = self._extract_json(raw)
            raw_list = data.get("tweets", []) if isinstance(data, dict) else data
            if isinstance(raw_list, list):
                items = [str(t) for t in raw_list if str(t).strip()]
        except Exception:
            parts = re.split(r"\n\s*\n(?=\d+/\d+)", raw.strip())
            if len(parts) <= 1:
                parts = [p for p in raw.strip().split("\n\n") if p.strip()]
            items = parts

        cleaned = [self._clean_tweet(item) for item in items if self._clean_tweet(item)]
        total = len(cleaned)
        if total == 0:
            return []

        result: list[str] = []
        for idx, tweet in enumerate(cleaned, start=1):
            if not _THREAD_PREFIX_RE.match(tweet):
                tweet = f"{idx}/{total} {tweet}"
            result.append(tweet)
        return result

    @staticmethod
    def _clean_tweet(text: str) -> str:
        cleaned = _FENCE_RE.sub("", text.strip()).strip()
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
            cleaned = cleaned[1:-1].strip()
        cleaned = _URL_RE.sub("", cleaned)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
        cleaned = "\n".join(lines)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        return cleaned
