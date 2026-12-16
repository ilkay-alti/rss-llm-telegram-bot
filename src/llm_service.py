import json
import logging
import random
import re
from dataclasses import asdict, dataclass
from typing import Any

from openai import AsyncOpenAI, OpenAIError

from src.config import Settings
from src.freshrss_client import Article

logger = logging.getLogger(__name__)

_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_FENCE_RE = re.compile(r"^```(?:json|text|markdown)?\s*|\s*```$", re.IGNORECASE)
_THREAD_PREFIX_RE = re.compile(r"^\d+/\d+\s*")

BANNED_PHRASES: tuple[str, ...] = (
    "game changer",
    "oyun değiştirici",
    "devrim niteliğinde",
    "çığır açan",
    "gelin yakından bakalım",
    "kemerlerinizi bağlayın",
    "yeni bir çağ",
    "büyük bir adım",
    "sonuç olarak",
    "özetle",
    "peki siz ne düşünüyorsunuz",
    "sizce bu nasıl etkileyecek",
    "işte detaylar",
    "merakla bekleniyor",
    "dikkat çekici bir gelişme",
    "hızla gelişen",
    "yapay zeka dünyasında",
    "kripto dünyasında",
    "madalyonun öbür yüzü",
    "madalyonun diğer yüzü",
    "büyük resme bakınca",
    "şunu unutmamak gerekir",
    "yeni bir dönem",
    "işin özüne bakarsak",
    "sert bir tokat",
    "asıl mesele",
    "asıl olay",
    "günün sonunda",
    "ellerine sağlık",
    "kış mevsimi",
    "piyasanın pivot hayalleri",
    "sahneye çıktı",
)

HOOK_STYLES: list[tuple[str, str, str]] = [
    (
        "hot_take",
        "Hot Take",
        "keskin, tartışma başlatan net bir fikirle gir; teknik veya finansal temelli sivri bir tespit yap.",
    ),
    (
        "contrarian",
        "Ters Köşe",
        "herkesin alkışladığı veya korktuğu ana akım yorumun tersini savun ('herkes X'e bakıyor ama asıl mevzu Y').",
    ),
    (
        "overlooked",
        "Gözden Kaçan",
        "kimsenin konuşmadığı, satır arasında kalan teknik veya ekonomik detaya odaklan ('kimse şunu konuşmuyor ama...').",
    ),
    (
        "comparison",
        "Kıyas",
        "eski yöntem, rakip araç veya önceki döngüyle direkt kıyas yap ('eskiden X yapardık, şimdi Y...').",
    ),
    (
        "prediction",
        "Öngörü",
        "6 ay–1 yıl sonrası için cesur ama mantıklı bir öngörüyle aç ('6 aya kalmaz herkes şunu fark edecek...').",
    ),
    (
        "discussion",
        "Soru / Tartışma",
        "insanların dayanamayıp yanıt (reply) yazacağı doğal, hafif kışkırtıcı bir soru veya fikir yoklamasıyla gir "
        "('hala X kullanan ekip kaldı mı cidden', 'bunu bir tek ben mi abartılmış buluyorum').",
    ),
]

_PERSONA_RULES = (
    "Sen deneyimli bir backend / full-stack yazılımcısın; teknik olarak keskin, hafif alaycı/ironik, "
    "lafı dolandırmadan gördüğünü direkt söyleyen birisin.\n\n"
    "Üslup ve Kurallar:\n"
    "- ASLA haber spikeri, bülten hesabı veya çeviri botu gibi yazma ('X şirketi Y'yi duyurdu' tarzı bülten girişleri yasak). "
    "Haberi okuyup üstüne kendi yorumunu patlatan bir yazılımcı gibi yaz.\n"
    "- Günlük Twitter Türkçesi kullan: küçük harfle başlamak serbest, kısa ve akıcı cümleler kur. "
    "Doğal oturduğunda hafif günlük ifadeler kullanabilirsin ('valla', 'abi', 'bence', 'açıkçası', 'cidden', 'düşünsene'); "
    "küfür/argo YOK, zorlama samimiyet YOK.\n"
    "- 'X değil, asıl mesele Y' veya 'X dediğin ... değil, ...dır' gibi yapay karşıtlık kalıplarını KULLANMA.\n"
    "- Zorlama metafor ve edebi benzetme yapma ('... gibi', 'sert bir tokat', 'kış mevsimi' vb. yok); düz, net, gerçek insan gibi konuş.\n"
    "- Her tweeti 250 karaktere doldurmaya çalışma; bazen 70–140 karakterlik tek vurucu cümle çok daha doğal ve etkilidir. "
    "Noktalamayı abartma, gerçek konuşma ritmini koru.\n"
    "- Olgusal Doğruluk: Yalnızca verilen haberdeki rakam, oran, fiyat ve tarihleri kullan; "
    "metinde geçmeyen sayısal veri/fiyat/tarih uydurma. Finansal haberlerde yatırım tavsiyesi (al/sat/hedef fiyat) verme.\n"
    "- Emoji hiç kullanma veya en fazla 1 tane.\n"
    "- Hashtag tercihen hiç kullanma (en fazla 1 tane).\n"
    "- Ana metne KESİNLİKLE link/URL koyma.\n"
    "- ŞU KLIŞE / AI KOKAN İFADELER KESİNLİKLE YASAK: "
    + ", ".join(f"'{p}'" for p in BANNED_PHRASES)
    + ".\n\n"
    "Doğallık Örnekleri (Kötü AI üslubu vs Gerçek X kullanıcısı):\n"
    "❌ \"Postgres 18'e io_uring gelmesi devrim niteliğinde; asıl mesele kodun bakım maliyeti. Peki siz ne düşünüyorsunuz?\"\n"
    "✅ \"postgres 18'e sonunda io_uring gelmiş. yıllardır disk i/o için kernel ayarıyla uğraşıyorduk, şimdi bakalım prod'da debug işi nasıl sarpa saracak\"\n"
    "❌ \"Fed'in faizi sabit tutması piyasanın hayallerine sert bir tokat oldu; enflasyon legacy bug gibi temizlenmiyor.\"\n"
    "✅ \"fed yine şaşırtmadı, çekirdek enflasyon %2.8'de dururken hızlı indirim beklemek zaten fazla iyimserdi. tahviller anında tepki verdi\"\n"
    "❌ \"Harika bir paylaşım, eline sağlık! Senior dediğin sadece syntax bilen değil, legacy kodda pişen insandır.\"\n"
    "✅ \"3 yıl junior almayıp sonra 'piyasada senior yok' diye ağlayacak olan yine aynı şirketler\""
)


@dataclass(slots=True)
class TweetVariants:
    short: str
    long: str
    hook_style: str = ""
    quality_score: int | None = None


@dataclass(slots=True)
class ReplyPack:
    reply_value: str
    reply_sharp: str
    quote_tweet: str


def serialize_replies(pack: ReplyPack) -> str:
    return json.dumps(asdict(pack), ensure_ascii=False)


def deserialize_replies(raw: str) -> ReplyPack:
    text = (raw or "").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict) and (
                "reply_value" in data or "reply_sharp" in data or "quote_tweet" in data
            ):
                return ReplyPack(
                    reply_value=str(data.get("reply_value") or "").strip(),
                    reply_sharp=str(data.get("reply_sharp") or "").strip(),
                    quote_tweet=str(data.get("quote_tweet") or "").strip(),
                )
        except (ValueError, TypeError):
            pass
    return ReplyPack(reply_value=text, reply_sharp="", quote_tweet="")


def serialize_variants(variants: TweetVariants) -> str:
    return json.dumps(asdict(variants), ensure_ascii=False)


def deserialize_variants(raw: str) -> TweetVariants:
    text = (raw or "").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict) and ("short" in data or "long" in data):
                raw_score = data.get("quality_score")
                quality_score = (
                    max(0, min(10, raw_score))
                    if isinstance(raw_score, int) and not isinstance(raw_score, bool)
                    else None
                )
                return TweetVariants(
                    short=str(data.get("short") or "").strip(),
                    long=str(data.get("long") or "").strip(),
                    hook_style=str(data.get("hook_style") or "").strip(),
                    quality_score=quality_score,
                )
        except (ValueError, TypeError):
            pass
    return TweetVariants(short="", long=text, hook_style="")


class LLMError(Exception):
    pass


class LLMService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._hook_idx = random.randrange(len(HOOK_STYLES))
        self._client = AsyncOpenAI(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            timeout=60.0,
            max_retries=2,
        )

    def _next_hook(self) -> tuple[str, str, str]:
        hook = HOOK_STYLES[self._hook_idx]
        self._hook_idx = (self._hook_idx + 1) % len(HOOK_STYLES)
        return hook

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

    async def select_top_articles(
        self,
        articles: list[Article],
        n: int = 2,
        feedback_examples: dict[str, list[dict[str, Any]]] | None = None,
    ) -> list[Article]:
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
                "source_count": art.trend_sources,
                "trending_signal": art.trend_sources >= 2,
                "summary": art.summary[:400],
                "published": art.published.isoformat(),
            }
            for idx, art in enumerate(candidates)
        ]

        pref_block = _format_selection_preferences(feedback_examples)
        system = (
            "Sen kripto, makro finans, yapay zeka/yazılım ve açık kaynak araçlar nişinde "
            "Türkçe Tech/Finans X (Twitter) akışı için trend avcılığı ve kürasyon yapıyorsun.\n"
            f"Verilen listeden X'te patlama, TT (Trend Topic), yüksek quote-tweet, hararetli tartışma veya bookmark alma potansiyeli en yüksek en fazla {n} haberi seç.\n\n"
            "Seçim Kriterlerin:\n"
            "- Çoklu Kaynak Sinyali: 'trending_signal: true' (source_count >= 2) olan haberler birden fazla farklı kaynakta aynı anda çıktığı için yüksek gündem/TT adayıdır; bunlara belirgin öncelik ver.\n"
            "- Tartışma / Alıntı (Quote-Tweet) Potansiyeli: Büyük şirketlerin tartışmalı kararları, fiyatlandırma/lisans krizleri, büyük kesintiler, hack/güvenlik açıkları, Fed/SEC/regülasyon sürprizleri, sektörü ikiye bölen gelişmeler.\n"
            "- Somut Etki ve Rakam: Net benchmark sıçraması, ciddi maliyet düşüşü, güçlü ücretsiz/açık kaynak alternatif, büyük model veya araç lansmanı.\n"
            "- Gündem ve İlk Söyleyen Avantajı: Henüz taze ('published' yeni) olup birkaç saat içinde X'te herkesin konuşacağı kırılma haberleri.\n"
            "- Türkiye X Gündemi: Türk teknoloji, yazılım, kripto ve ekonomi akışında bugün en çok etkileşim ve tartışma yaratacak yerel ve küresel gelişmelere öncelik ver.\n"
            "- Bookmark (Kaydetme) Değeri: Yazılımcının veya yatırımcının mutlaka kaydedeceği pratik açık kaynak araçlar ve teknik kırılımlar.\n"
            "- Kesin Eleme: Kuru kurumsal PR/ortaklık bültenlerini, clickbait fiyat tahminlerini ('BTC 1M$ mı oluyor?'), önemsiz minor/yama sürüm notlarını ve aynı olayı tekrarlayan kopya haberleri ele (aynı olaydan sadece en bilgi dolu tek kaynağı seç).\n"
            f"- Çeşitlilik: n >= 2 ise mümkün olduğunca farklı konulardan ve farklı açılardan seç; en güçlüden başlayarak sırala."
            f"{pref_block}\n\n"
            f'SADECE şu JSON formatında yanıt ver (başka metin ekleme): {{"selected": [{{"idx": 0, "reason": "kısa neden"}}]}}'
        )
        user = json.dumps(payload, ensure_ascii=False)

        try:
            raw = await self._chat(system, user, temperature=0.2)
            data = self._extract_json(raw)
            items = data.get("selected", []) if isinstance(data, dict) else data
            selected: list[Article] = []
            reasons: list[str] = []
            seen_idx: set[int] = set()
            for entry in items:
                if isinstance(entry, dict):
                    idx = entry.get("idx")
                    reason = str(entry.get("reason") or "").strip()
                elif isinstance(entry, int):
                    idx = entry
                    reason = ""
                else:
                    continue

                if isinstance(idx, int) and 0 <= idx < len(candidates) and idx not in seen_idx:
                    seen_idx.add(idx)
                    art = candidates[idx]
                    selected.append(art)
                    reasons.append(f"[{idx}] {art.title}" + (f" ({reason})" if reason else ""))
                if len(selected) >= n:
                    break
            if selected:
                logger.info(
                    "LLM %d aday içinden %d haber seçti: %s",
                    len(candidates),
                    len(selected),
                    " | ".join(reasons),
                )
                return selected
        except Exception as exc:
            logger.warning("LLM haber seçimi başarısız, en güncel %d habere dönülüyor: %s", n, exc)

        return candidates[:n]

    async def generate_tweet(
        self,
        article: Article,
        variation: str | None = None,
        feedback_examples: dict[str, list[dict[str, Any]]] | None = None,
    ) -> str:
        _, hook_label, hook_instruction = self._next_hook()
        is_tools = article.category == self._settings.tools_category

        if is_tools:
            variant_spec = (
                "İki ayrı varyant üret:\n"
                "- 'short': 80–220 karakter (280'i asla geçme). Uzun olmak zorunda değil; 'şöyle bir açık kaynak/araç denk geldi, şu derdi çözüyor, kaydet' tadında tek vurucu cümle ya da iki kısa cümleyle anlık tepki ver.\n"
                "- 'long': 350–620 karakter (650'yi aşma), 2-3 kısa paragraf. Makale/deneme gibi değil, günlük Twitter ritmiyle 'Kaydetmelik araç' formatında (ne işe yarar, hangi dertten kurtarır, kimler kullanmalı) yaz; klişe soruyla değil net bir yorumla bitir."
            )
        else:
            variant_spec = (
                "İki ayrı varyant üret:\n"
                "- 'short': 80–220 karakter (280'i asla geçme). Uzun olmak zorunda değil; haber özeti değil, tek vurucu cümle ya da iki kısa cümleyle anlık tepki ver.\n"
                "- 'long': 350–620 karakter (650'yi aşma), 2-3 kısa paragraf. Makale/deneme gibi değil, günlük Twitter ritmiyle yaz; teknik veya piyasa arka planını aç, klişe soru sormadan doğal veya sivri bir çıkarımla kapat."
            )

        tone_hint = _category_tone_hint(article.category, self._settings)
        style_block = _format_style_calibration(feedback_examples)
        system = (
            f"{_PERSONA_RULES}\n\n"
            f"{tone_hint}\n"
            f"Bu içerikte kullanacağın açılış açısı ({hook_label}): {hook_instruction}\n\n"
            f"{variant_spec}"
            f"{style_block}\n\n"
            'SADECE şu JSON formatında yanıt ver (başka açıklama ekleme): {"short": "...", "long": "..."}'
        )

        user_parts = [
            f"Kategori: {article.category}",
            f"Kaynak: {article.source}",
            f"Başlık: {article.title}",
            f"Özet: {article.summary}",
        ]
        if article.trend_sources >= 2:
            user_parts.append(
                f"Gündem Sinyali: Bu konu şu an {article.trend_sources} farklı büyük kaynakta birden gündem oluyor; "
                "açılışta bunun sıcaklığını doğal şekilde yansıtabilirsin."
            )
        temp = self._settings.llm_temperature
        if variation:
            prev = deserialize_variants(variation)
            prev_text = "\n".join(p for p in (prev.short, prev.long) if p) or variation
            user_parts.append(
                f"Önceki taslak:\n{prev_text}\n\n"
                f"Lütfen tamamen farklı bir açı ve '{hook_label}' girişiyle sıfırdan farklı iki varyant yaz."
            )
            temp = min(1.15, temp + 0.15)

        raw = await self._chat(system, "\n".join(user_parts), temperature=temp)
        variants = self._parse_variants_raw(raw, hook_label)

        if self._settings.critic_enabled and (variants.short or variants.long):
            score, critique = await self._critique_variants(article, variants)
            if score < self._settings.critic_min_score and critique:
                logger.info(
                    "Critic revizyonu tetiklendi (skor=%d/%d): %s",
                    score,
                    self._settings.critic_min_score,
                    critique,
                )
                rev_user = (
                    "\n".join(user_parts)
                    + f"\n\nÜretilen İlk Taslak:\nA (short): {variants.short}\nB (long): {variants.long}\n\n"
                    f"Eleştirmen Puanı: {score}/10\nEleştirmen Notu: {critique}\n"
                    "Yukarıdaki tüm eleştirileri gidererek A (short) ve B (long) varyantlarını aynı JSON formatında yeniden yaz."
                )
                try:
                    revised_raw = await self._chat(system, rev_user, temperature=min(1.0, temp))
                    variants = self._parse_variants_raw(revised_raw, hook_label)
                    score, _ = await self._critique_variants(article, variants)
                except LLMError as exc:
                    logger.warning("Critic revizyon çağrısı başarısız, ilk taslak kullanılıyor: %s", exc)
            variants.quality_score = score

        return serialize_variants(variants)

    def _parse_variants_raw(self, raw: str, hook_label: str) -> TweetVariants:
        short_text = ""
        long_text = ""
        try:
            data = self._extract_json(raw)
            if isinstance(data, dict):
                short_text = self._clean_tweet(str(data.get("short") or ""))
                long_text = self._clean_tweet(str(data.get("long") or ""))
        except Exception as exc:
            logger.warning("Tweet varyant JSON ayrıştırılamadı, tek metne düşülüyor: %s", exc)

        if not short_text and not long_text:
            long_text = self._clean_tweet(raw)

        if len(short_text) > 280:
            logger.warning("Kısa varyant 280 karakteri aştı (%d krk).", len(short_text))
            if len(short_text) > 320:
                short_text = short_text[:277].rsplit(" ", 1)[0].rstrip(".,;:") + "..."

        return TweetVariants(short=short_text, long=long_text, hook_style=hook_label)

    async def _critique_variants(
        self,
        article: Article,
        variants: TweetVariants,
    ) -> tuple[int, str]:
        system = (
            "Sen acımasız bir Türkçe X (Twitter) İçerik Eleştirmeni ve Algoritma Uzmanısın. "
            "Verilen A (short) ve B (long) tweet taslaklarını şu 4 ölçüte göre 0–10 arası puanla:\n"
            "1. AI İzi ve Klişe Kontrolü: Yasaklı AI kalıpları, haber spikeri/bülten girişi, zorlama metaforlar "
            "veya 'X değil, asıl mesele Y' kalıbı var mı?\n"
            "2. Küçük Hesap Gerçekliği: Yazar ünlü/büyük bir hesap değilken bu tweet tek başına akışta durup okutuyor mu?\n"
            "3. Mobil Okunabilirlik ve İlk 2 Satır Kancası (Dwell Time): A varyantı <= 280 karakter mi, B varyantı <= 650 karakter mi?\n"
            "4. Etkileşim ve Olgusal Güvenlik: Yanıt/alıntı/bookmark potansiyeli yüksek mi, metinde link var mı, haber dışı sayı/yatırım tavsiyesi uydurulmuş mu?\n\n"
            'SADECE şu anahtarlarla tek bir JSON objesi döndür (alt kırılım yapma): '
            '{"score": 8, "critique": "kısa somut düzeltme notu"}'
        )
        user = (
            f"Kaynak Başlık: {article.title}\n"
            f"Kategori: {article.category}\n"
            f"A (short, {len(variants.short)} krk): {variants.short}\n"
            f"B (long, {len(variants.long)} krk): {variants.long}"
        )
        raw = ""
        try:
            raw = await self._chat(system, user, temperature=0.2)
            data = self._extract_json(raw)
            if isinstance(data, dict):
                score_val = next(
                    (
                        data[k]
                        for k in ("score", "total_score", "overall_score", "puan")
                        if k in data and data[k] is not None
                    ),
                    None,
                )
                if isinstance(score_val, (int, float)) and not isinstance(score_val, bool):
                    parsed_score = int(round(score_val))
                elif isinstance(score_val, str):
                    m = re.search(r"\d+", score_val)
                    if not m:
                        raise ValueError(f"Sayısal skor bulunamadı: {score_val!r}")
                    parsed_score = int(m.group(0))
                else:
                    raise ValueError(f"Eksik skor anahtarı: {list(data.keys())}")
                score = max(0, min(10, parsed_score))
                critique = str(data.get("critique") or data.get("not") or "").strip()
                return score, critique
        except Exception as exc:
            logger.warning(
                "Critic puanlaması başarısız, varsayılan skor dönülüyor: %s (raw=%r)",
                exc,
                raw[:200],
            )
        return self._settings.critic_min_score, ""

    async def generate_thread(
        self,
        article: Article,
        feedback_examples: dict[str, list[dict[str, Any]]] | None = None,
    ) -> list[str]:
        _, hook_label, hook_instruction = self._next_hook()
        tone_hint = _category_tone_hint(article.category, self._settings)
        style_block = _format_style_calibration(feedback_examples)
        system = (
            f"{_PERSONA_RULES}\n\n"
            f"{tone_hint}\n"
            f"Verilen haberi/gelişmeyi 3-4 tweetlik numaralı flood (tweet zinciri) formatına çevir.\n"
            f"Açılış açısı ({hook_label}): {hook_instruction}\n"
            "Flood kuralları:\n"
            "- Her tweet 280 karakter civarında, kısa ve vurucu olsun.\n"
            "- Her tweet '1/4', '2/4' gibi sıra numarasıyla başlasın.\n"
            "- İlk tweet güçlü bir kanca olsun; son tweet klişe soru olmadan doğal/sivri bir çıkarımla kapansın."
            f"{style_block}\n\n"
            'SADECE şu JSON formatında yanıt ver: {"tweets": ["1/4 ...", "2/4 ..."]}'
        )
        user_parts = [
            f"Kategori: {article.category}",
            f"Kaynak: {article.source}",
            f"Başlık: {article.title}",
            f"Özet: {article.summary}",
        ]
        if article.trend_sources >= 2:
            user_parts.append(
                f"Gündem Sinyali: Bu konu şu an {article.trend_sources} farklı büyük kaynakta birden gündem oluyor; "
                "açılışta bunun sıcaklığını doğal şekilde yansıtabilirsin."
            )

        raw = await self._chat(system, "\n".join(user_parts), temperature=self._settings.llm_temperature)
        tweets = self._parse_thread(raw)
        if not tweets:
            raise LLMError("Flood tweetleri ayrıştırılamadı.")
        return tweets

    async def generate_replies(
        self,
        source_tweet: str,
        variation: str | None = None,
        feedback_examples: dict[str, list[dict[str, Any]]] | None = None,
    ) -> ReplyPack:
        style_block = _format_style_calibration(feedback_examples)
        system = (
            f"{_PERSONA_RULES}\n\n"
            "Görev: Takipçisi az/sıfır olan bir geliştiricinin X'te büyük/popüler hesapların tweetlerinin altına "
            "hızlı ve yüksek etkileşimli yanıt veya alıntı (quote) yazmasına yardım et.\n"
            "Yanıt Kuralları:\n"
            "- Boş yalakalık ('harika paylaşım', 'eline sağlık', 'çok doğru abi', 'teşekkürler') KESİNLİKLE YASAK.\n"
            "- Amaç: Orijinal tweeti atan büyük hesabın takipçilerinin dikkatini çekip beğeni ve profil ziyareti almak.\n"
            "- Her seçenek doğal Türkçe, kısa, akıcı ve kendi başına değer katan bir yorum olsun.\n"
            "- Üç farklı seçenek üret:\n"
            "  1) 'reply_value' (en fazla 240 karakter): Orijinal tweetin üstüne somut teknik/piyasa katkısı veya gözden kaçan kritik detay ekleyen zeki yanıt.\n"
            "  2) 'reply_sharp' (40–120 karakter): Tek satırlık çok kısa, zekice veya hafif ironik doğal tepki (büyük hesapların altında en çok beğeni alan kısa format).\n"
            "  3) 'quote_tweet' (en fazla 260 karakter): Kendi profilinde tek başına okunduğunda anlamlı olan, tartışma başlatan alıntı tweet yorumu.\n"
            f"{style_block}\n\n"
            'SADECE şu JSON formatında yanıt ver (başka açıklama ekleme): '
            '{"reply_value": "...", "reply_sharp": "...", "quote_tweet": "..."}'
        )

        user_parts = [f"Hedef Tweet:\n{source_tweet.strip()}"]
        temp = self._settings.llm_temperature
        if variation:
            prev = deserialize_replies(variation)
            prev_text = "\n".join(
                p for p in (prev.reply_value, prev.reply_sharp, prev.quote_tweet) if p
            ) or variation
            user_parts.append(
                f"Önceki taslaklar:\n{prev_text}\n\n"
                "Lütfen tamamen farklı açılardan, farklı kelimelerle yeni 3 seçenek üret."
            )
            temp = min(1.15, temp + 0.15)

        raw = await self._chat(system, "\n".join(user_parts), temperature=temp)
        reply_value = ""
        reply_sharp = ""
        quote_tweet = ""
        try:
            data = self._extract_json(raw)
            if isinstance(data, dict):
                reply_value = self._clean_tweet(str(data.get("reply_value") or ""))
                reply_sharp = self._clean_tweet(str(data.get("reply_sharp") or ""))
                quote_tweet = self._clean_tweet(str(data.get("quote_tweet") or ""))
        except Exception as exc:
            logger.warning("Yanıt JSON ayrıştırılamadı, düz metne düşülüyor: %s", exc)

        if not (reply_value or reply_sharp or quote_tweet):
            reply_value = self._clean_tweet(raw)[:240]

        return ReplyPack(
            reply_value=reply_value,
            reply_sharp=reply_sharp,
            quote_tweet=quote_tweet,
        )

    async def generate_thought(
        self,
        raw_idea: str,
        variation: str | None = None,
        feedback_examples: dict[str, list[dict[str, Any]]] | None = None,
    ) -> str:
        style_block = _format_style_calibration(feedback_examples)
        system = (
            f"{_PERSONA_RULES}\n\n"
            "Görev: Kullanıcının aklına gelen ham fikir veya günlük gözlemi X (Twitter) için iki doğal taslağa dönüştür.\n"
            "- 'short': 70–200 karakter (280'i asla geçme). Ham fikrin ruhunu bozmayan, tek nefeste okunan keskin ve doğal tek satır / iki kısa cümle.\n"
            "- 'long': 260–520 karakter. Aynı fikri 2 kısa paragrafta biraz daha açan, insanların yanıt vermesini tetikleyen ama klişesiz doğal paylaşım.\n"
            f"{style_block}\n\n"
            'SADECE şu JSON formatında yanıt ver (başka açıklama ekleme): {"short": "...", "long": "..."}'
        )

        user_parts = [f"Ham Fikir:\n{raw_idea.strip()}"]
        temp = self._settings.llm_temperature
        if variation:
            prev = deserialize_variants(variation)
            prev_text = "\n".join(p for p in (prev.short, prev.long) if p) or variation
            user_parts.append(
                f"Önceki taslaklar:\n{prev_text}\n\n"
                "Lütfen aynı fikri tamamen farklı bir açı ve cümle ritmiyle yeniden yaz."
            )
            temp = min(1.15, temp + 0.15)

        raw = await self._chat(system, "\n".join(user_parts), temperature=temp)
        short_text = ""
        long_text = ""
        try:
            data = self._extract_json(raw)
            if isinstance(data, dict):
                short_text = self._clean_tweet(str(data.get("short") or ""))
                long_text = self._clean_tweet(str(data.get("long") or ""))
        except Exception as exc:
            logger.warning("Fikir varyant JSON ayrıştırılamadı, tek metne düşülüyor: %s", exc)

        if not short_text and not long_text:
            long_text = self._clean_tweet(raw)

        if len(short_text) > 280:
            logger.warning("Kısa fikir varyantı 280 karakteri aştı (%d krk).", len(short_text))
            if len(short_text) > 320:
                short_text = short_text[:277].rsplit(" ", 1)[0].rstrip(".,;:") + "..."

        return serialize_variants(
            TweetVariants(short=short_text, long=long_text, hook_style="Kişisel Fikir")
        )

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


def _format_selection_preferences(
    feedback_examples: dict[str, list[dict[str, Any]]] | None,
) -> str:
    if not feedback_examples:
        return ""
    liked = feedback_examples.get("liked") or []
    disliked = feedback_examples.get("disliked") or []
    if not liked and not disliked:
        return ""

    parts = ["\n\nKullanıcı Geçmiş Tercihleri:"]
    if liked:
        titles = "; ".join(str(d.get("original_title") or "")[:100] for d in liked[:3])
        parts.append(f"- Beğenilen konu/derinlik örnekleri (bunlara benzerleri öne çıkar): {titles}")
    if disliked:
        titles = "; ".join(str(d.get("original_title") or "")[:100] for d in disliked[:3])
        parts.append(f"- Beğenilmeyen konu örnekleri (benzer boş gürültüleri ele): {titles}")
    return "\n".join(parts)


def _format_style_calibration(
    feedback_examples: dict[str, list[dict[str, Any]]] | None,
) -> str:
    if not feedback_examples:
        return ""
    liked = feedback_examples.get("liked") or []
    disliked = feedback_examples.get("disliked") or []
    if not liked and not disliked:
        return ""

    def _snippet(raw_draft: str) -> str:
        v = deserialize_variants(raw_draft)
        text = v.short or v.long
        return text[:200].replace("\n", " ")

    parts = ["\n\nÜslup Kalibrasyonu (Kullanıcının önceki geri bildirimleri):"]
    for item in liked[:2]:
        snip = _snippet(str(item.get("draft_text") or ""))
        if snip:
            parts.append(f"- Beğenilen ton/vuruş örneği: {snip}")
    for item in disliked[:2]:
        snip = _snippet(str(item.get("draft_text") or ""))
        if snip:
            parts.append(f"- Kaçınılacak beğenilmeyen ton örneği: {snip}")

    return "\n".join(parts) if len(parts) > 1 else ""


def _category_tone_hint(category: str, settings: Settings) -> str:
    if category in (settings.crypto_category, settings.macro_category):
        return (
            "Kategori tonu (Makro/Kripto): Piyasa psikolojisi, likidite, faiz/risk iştahı ve "
            "rasyonel yatırımcı-mühendis gözüyle yorumla. Zorlama yazılım/prod analojisi yapma; yatırım tavsiyesi verme."
        )
    if category == settings.tools_category:
        return (
            "Kategori tonu (Araçlar): Geliştirici gözüyle pratik fayda, hangi dertten kurtardığı ve "
            "gerçek ekip kullanım senaryosuna odaklan (doğal düşerse genel proje/ekip deneyimi katabilirsin)."
        )
    return (
        "Kategori tonu (AI/Yazılım): Teknik mimari, geliştirici deneyimi ve maliyet/performans takası gözüyle yorumla; "
        "doğal düşerse doğrulanamaz genel ekip/prod deneyimi katabilirsin "
        "(örn. 'bir projede benzer sorun yaşamıştık', 'prod'da buna benzer şey başımıza gelmişti')."
    )
