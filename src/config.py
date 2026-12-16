from functools import lru_cache
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    freshrss_url: str
    freshrss_user: str
    freshrss_api_password: str
    freshrss_categories: str = "1-Kripto,2-Makro,3-AI-Yazilim,4-Araclar"

    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str
    llm_model: str = "gpt-4o-mini"
    llm_temperature: float = 0.8

    telegram_bot_token: str
    telegram_allowed_user_id: int

    tz: str = "Europe/Istanbul"
    schedule_hours: str = "09:00,13:30,20:30"
    poll_interval_minutes: int = 60
    poll_top_n: int = 1
    select_top_n: int = 2
    fetch_limit_per_category: int = 30
    max_article_age_hours: int = 48
    enrich_min_summary_len: int = 280
    topic_cooldown_hours: int = 24
    critic_enabled: bool = True
    critic_min_score: int = 8

    db_path: str = "data/bot.db"
    log_level: str = "INFO"

    @field_validator("freshrss_categories")
    @classmethod
    def _validate_categories(cls, v: str) -> str:
        cats = [c.strip() for c in v.split(",") if c.strip()]
        if len(cats) < 4:
            raise ValueError("FRESHRSS_CATEGORIES en az 4 kategori içermelidir.")
        return v

    @field_validator("schedule_hours")
    @classmethod
    def _validate_schedule_hours(cls, v: str) -> str:
        parts = [p.strip() for p in v.split(",") if p.strip()]
        if not parts:
            raise ValueError("SCHEDULE_HOURS boş olamaz.")
        for part in parts:
            _parse_hhmm(part)
        return v

    @property
    def categories(self) -> list[str]:
        return [c.strip() for c in self.freshrss_categories.split(",") if c.strip()]

    @property
    def crypto_category(self) -> str:
        return self.categories[0]

    @property
    def macro_category(self) -> str:
        return self.categories[1]

    @property
    def ai_category(self) -> str:
        return self.categories[2]

    @property
    def tools_category(self) -> str:
        return self.categories[3]

    @property
    def news_categories(self) -> list[str]:
        return self.categories[:3]

    @property
    def schedule_times(self) -> list[tuple[int, int]]:
        return [_parse_hhmm(p.strip()) for p in self.schedule_hours.split(",") if p.strip()]


def _parse_hhmm(value: str) -> tuple[int, int]:
    pieces = value.split(":")
    if len(pieces) != 2:
        raise ValueError(f"Geçersiz saat formatı: {value!r} (HH:MM bekleniyor)")
    hour, minute = int(pieces[0]), int(pieces[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Saat aralığı geçersiz: {value!r}")
    return hour, minute


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
