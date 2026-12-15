# FreshRSS TweetBot

Kripto, makro finans, yapay zeka/yazılım ve açık kaynak araçlar nişinde **FreshRSS** üzerinden haberleri toplayan, OpenAI uyumlu bir LLM ile etkileşim odaklı Türkçe **X (Twitter)** taslakları üreten ve **Telegram** üzerinden kopyala-yapıştır formatında sunan asenkron içerik asistanı.

X API gerektirmez; tüm taslaklar tek tıkla kopyalanabilir kod blokları ve ilk yorum linki ayrı tutularak Telegram'a gönderilir. Raspberry Pi 5 (`linux/arm64`) ve standart `linux/amd64` Docker ortamları için optimize edilmiştir.

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ARM64%20%2F%20AMD64-2496ED?style=flat-square&logo=docker&logoColor=white)
![AsyncIO](https://img.shields.io/badge/AsyncIO-httpx%20%2B%20aiosqlite-4B8BBE?style=flat-square)
![Telegram Bot API](https://img.shields.io/badge/Telegram%20Bot%20API-v21%2B-26A5E4?style=flat-square&logo=telegram&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-Kal%C4%B1c%C4%B1%20Depolama-003B57?style=flat-square&logo=sqlite&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)

---

## Sistem Mimarisi

```mermaid
flowchart TD
    FR["FreshRSS (Google Reader API)"] -->|"Okunmamış Öğeler + crawlTimeMsec"| SCH["Zamanlayıcı: Saatlik Yoklama & Günlük Görevler (APScheduler)"]
    CMD["Telegram Komutları (/tara, /kripto, /makro, /teknoloji, /arac)"] --> PIPE["İçerik Hattı (ContentPipeline)"]
    SCH --> PIPE
    PIPE -->|"Yaş Filtresi, Tekilleştirme & Çoklu Kaynak Kümeleme"| DB["SQLite Veritabanı (seen_articles, drafts + feedback, meta)"]
    DB -->|"Yeni Adaylar + Geçmiş Tercihler"| LLM1["LLM Aşama 1: X Trend / Viral Haber Seçimi"]
    LLM1 -->|"Kısa Özetse"| FETCH["URL Gövde Zenginleştirme (content_fetcher)"]
    FETCH --> LLM2["LLM Aşama 2: A/B Çift Varyant & Flood Üretimi"]
    LLM1 -->|"Yeterli Özetse"| LLM2
    LLM2 -->|"Taslak Kaydı"| DB
    LLM2 -->|"A/B Kopyala-Yapıştır Taslak + İlk Yorum Linki"| TG["Telegram Bot (Onay & Satır İçi Butonlar)"]
    TG -->|"🔄 Yeniden Yaz (rw:) / 🧵 Flood Yap (th:)"| LLM2
    TG -->|"👍 Beğendim / 👎 Beğenmedim (fb:)"| DB
    TG -->|"Manuel Kopyala-Yapıştır"| X["X (Twitter) Paylaşım"]
```

---

## Ekran Görüntüsü

![FreshRSS TweetBot Telegram Önizleme](assets/preview.png)

> Portföy önizlemesi için Telegram taslak mesajının ekran görüntüsünü `assets/preview.png` konumuna ekleyebilirsiniz.

---

## Temel Özellikler

- **Saatlik Yeni Haber Yoklaması:** `crawlTimeMsec` zaman damgası üzerinden yalnızca son kontrolden sonra FreshRSS'e düşen yeni içerikleri tarar (`POLL_INTERVAL_MINUTES=60`); yeni haber yoksa sessiz kalır.
- **Zamanlanmış Günlük Görevler:** `09:00`'da araç/açık kaynak (`4-Araclar`), `13:30` ve `20:30`'da ise haber kategorilerinden (`1-Kripto`, `2-Makro`, `3-AI-Yazilim`) otomatik taslak üretir.
- **Çoklu Kaynak Trend Sinyali:** Aynı olayı işleyen farklı RSS kaynaklarını başlık benzerliğiyle kümeleyerek (`🔥 N kaynak`) hem LLM haber seçicisinde önceliklendirir hem de taslak başlığında vurgular.
- **URL Gövde Zenginleştirme:** RSS özeti kısa kalan haberlerde (`ENRICH_MIN_SUMMARY_LEN`) makale adresinden ana gövdeyi (`src/content_fetcher.py`) çekip LLM'e derin bağlam sağlar.
- **A/B Çift Varyant & Doğal Yazılımcı Üslubu:** Her haber için iki ayrı taslak üretir — **A · Kısa Hot Take** (≤280 karakter) ve **B · Uzun Analiz** (350–620 karakter). 5 döngüsel kanca açısı (`Hot Take`, `Ters Köşe`, `Gözden Kaçan`, `Kıyas`, `Öngörü`), kategoriye göre ton ayrımı (Makro/Kripto vs AI/Yazılım/Araçlar), olgusal doğruluk/yatırım tavsiyesi koruması ve yasaklı klişe filtresi uygular; dış linkleri **İlk yorum linki** olarak ayırır.
- **Telegram Geri Bildirim Döngüsü (`👍` / `👎`):** Taslaklara verilen beğeni ve beğenmeme puanlarını SQLite'ta tutar; sonraki haber seçimini, tweet üretimini ve flood kalibrasyonunu otomatik iyileştirir.
- **3-4 Tweetlik Flood Üretimi:** Tek bir buton dokunuşuyla mevcut taslağı `1/4`, `2/4` formatında numaralı tweet zincirine dönüştürür.
- **Kaydetmelik Araç Formatı:** `4-Araclar` kategorisi için *"Ne işe yarar? / Neden önemli? / Kimler kullanmalı?"* yapısında yüksek bookmark potansiyelli taslaklar hazırlar.
- **OpenAI Uyumlu Esnek LLM Katmanı:** OpenAI, Gemini OpenAI-compat, OpenRouter veya yerel LLM proxy'leri (`LLM_BASE_URL`) ile çalışır.
- **Sıkı Güvenlik ve İzolasyon:** Tüm komutlar ve butonlar yalnızca `TELEGRAM_ALLOWED_USER_ID` kullanıcısına yanıt verir; Docker konteyneri root olmayan `appuser` (UID `1000`) ile çalışır.

---

## Telegram Komutları ve Satır İçi Butonlar

### Komutlar

| Komut | Açıklama |
| :--- | :--- |
| `/start` | Botu başlatır ve komut özetini gösterir. |
| `/yardim` | Kullanılabilir tüm komutların listesini ve açıklamasını gösterir. |
| `/tara` | Tüm kategorileri anlık tarar ve en iyi `SELECT_TOP_N` haber için taslak üretir. |
| `/kripto` | Yalnızca Kripto kategorisinden (`categories[0]`) anlık 1 taslak üretir. |
| `/makro` | Yalnızca Makro Finans kategorisinden (`categories[1]`) anlık 1 taslak üretir. |
| `/teknoloji` | Yalnızca AI / Yazılım kategorisinden (`categories[2]`) anlık 1 taslak üretir. |
| `/arac` | Yalnızca Araçlar kategorisinden (`categories[3]`) kaydetmelik 1 taslak üretir. |
| `/durum` | FreshRSS bağlantı durumu, son tarama/yoklama zamanı, DB sayacı ve sıradaki görevleri gösterir. |

### Satır İçi Butonlar (Inline Keyboard)

| Buton | Callback Öneki | İşlev |
| :--- | :--- | :--- |
| `🔄 Yeniden Yaz` | `rw:<draft_id>` | Kayıtlı orijinal haber bağlamını kullanarak farklı bir açı ve kanca (hook) ile A/B varyantlarını yeniden üretir. |
| `🧵 Flood Yap` | `th:<draft_id>` | Taslağı 3-4 tweetlik numaralı flood zincirine dönüştürüp yeni mesaj olarak gönderir. |
| `🗑️ Sil` | `del` | İlgili taslak veya flood mesajını sohbetten siler. |
| `👍 Beğendim` | `fb:<draft_id>:1` | Taslağı beğenilen örnek olarak SQLite'a kaydeder (tekrar basıldığında kaldırır) ve sonraki seçimleri/üslubu besler. |
| `👎 Beğenmedim` | `fb:<draft_id>:-1` | Taslağı beğenilmeyen örnek olarak işaretler; LLM sonraki seçim ve yazımlarda bu tondan/gürültüden kaçınır. |

---

## Ortam Değişkenleri (`.env`)

| Değişken | Zorunlu | Varsayılan | Açıklama |
| :--- | :---: | :--- | :--- |
| `FRESHRSS_URL` | Evet | — | FreshRSS kök adresi (örn. `http://127.0.0.1:8082`; `/api` eki otomatik temizlenir). |
| `FRESHRSS_USER` | Evet | — | FreshRSS kullanıcı adı. |
| `FRESHRSS_API_PASSWORD` | Evet | — | FreshRSS Profil → API parolası (web şifresi değildir). |
| `FRESHRSS_CATEGORIES` | Hayır | `1-Kripto,2-Makro,3-AI-Yazilim,4-Araclar` | Virgülle ayrılmış en az 4 FreshRSS kategori/etiket adı. |
| `LLM_BASE_URL` | Hayır | `https://api.openai.com/v1` | OpenAI uyumlu API taban URL'i (OpenAI, Gemini, OpenRouter veya yerel proxy). |
| `LLM_API_KEY` | Evet | — | LLM sağlayıcı API anahtarı. |
| `LLM_MODEL` | Hayır | `gpt-4o-mini` | Kullanılacak sohbet tamamlama modeli kimliği. |
| `LLM_TEMPERATURE` | Hayır | `0.8` | Tweet üretim yaratıcılık değeri (`Yeniden Yaz` işleminde `+0.2` artırılır). |
| `TELEGRAM_BOT_TOKEN` | Evet | — | `@BotFather` üzerinden alınan Telegram bot token'ı. |
| `TELEGRAM_ALLOWED_USER_ID` | Evet | — | Bota erişim izni verilen tek Telegram kullanıcı ID'si. |
| `TZ` | Hayır | `Europe/Istanbul` | Zamanlayıcı ve log saat dilimi. |
| `SCHEDULE_HOURS` | Hayır | `09:00,13:30,20:30` | İlk saat araçlar, sonraki saatler haberler için günlük `HH:MM` çalışma saatleri. |
| `POLL_INTERVAL_MINUTES` | Hayır | `60` | Yeni haber kontrol aralığı (dakika; `0` ayarlanırsa devre dışı kalır). |
| `POLL_TOP_N` | Hayır | `1` | Saatlik kontrolde üretilecek maksimum taslak sayısı. |
| `SELECT_TOP_N` | Hayır | `2` | `/tara` ve günlük haber görevlerinde seçilecek maksimum haber sayısı. |
| `FETCH_LIMIT_PER_CATEGORY` | Hayır | `30` | Her FreshRSS kategorisinden tek seferde çekilecek okunmamış öğe limiti. |
| `MAX_ARTICLE_AGE_HOURS` | Hayır | `48` | İşlenecek haberler için maksimum yaş sınırı (saat). |
| `ENRICH_MIN_SUMMARY_LEN` | Hayır | `280` | RSS özeti bu karakterden kısaysa makale URL'sinden ana gövdeyi çeker (`0` devre dışı bırakır). |
| `DB_PATH` | Hayır | `data/bot.db` | SQLite veritabanı dosya yolu. |
| `LOG_LEVEL` | Hayır | `INFO` | Python log seviyesi (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

---

## Kurulum (Docker Compose)

### 1. FreshRSS API Hazırlığı
1. FreshRSS web arayüzünde **Ayarlar → Kimlik Doğrulama (Authentication)** bölümünden **API erişimine izin ver** seçeneğini etkinleştirin.
2. **Ayarlar → Profil** sayfasından bir **API parolası** tanımlayın.
3. FreshRSS kategori adlarının `.env` içindeki `FRESHRSS_CATEGORIES` sırası ve isimleriyle birebir eşleştiğinden emin olun.

### 2. Telegram Botu Oluşturma
1. Telegram'da `@BotFather` ile `/newbot` komutunu çalıştırıp `TELEGRAM_BOT_TOKEN` değerini alın.
2. `@userinfobot` üzerinden kendi sayısal Telegram ID'nizi öğrenin (`TELEGRAM_ALLOWED_USER_ID`).

### 3. Yapılandırma ve Başlatma
```bash
git clone https://github.com/ilkay-alti/rss-llm-telegram-bot.git
cd FreshRssTweetBot

cp .env.example .env
# .env dosyasını kendi FreshRSS, LLM ve Telegram bilgilerinizle düzenleyin

mkdir -p data && sudo chown 1000:1000 data
docker compose up -d --build
```

Canlı logları izlemek için:
```bash
docker compose logs -f
```

> **Ağ Notu:** Varsayılan `docker-compose.yml` yapılandırması `network_mode: host` kullanır; bu sayede sunucuda yayınlanan FreshRSS portuna (`http://127.0.0.1:8082`) ve yerel LLM proxy'lerine doğrudan erişir. FreshRSS ile aynı harici Docker ağını kullanmak isterseniz `network_mode: host` satırını kaldırıp `freshrss_net` bloğunu etkinleştirebilirsiniz.

---

## Proje Dizin Yapısı

```text
FreshRssTweetBot/
├── .dockerignore
├── .env.example
├── .gitignore
├── Dockerfile
├── LICENSE
├── README.md
├── docker-compose.yml
├── requirements.txt
├── data/
│   └── .gitkeep
└── src/
    ├── __init__.py
    ├── config.py
    ├── content_fetcher.py
    ├── db.py
    ├── freshrss_client.py
    ├── llm_service.py
    ├── main.py
    ├── pipeline.py
    └── telegram_bot.py
```

---

## Lisans

Bu proje [MIT Lisansı](LICENSE) altında lisanslanmıştır.
