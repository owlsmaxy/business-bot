"""config.py - one place that reads every setting.

Nothing else in the project reads .env directly. That means there is exactly
one file to look at when something is switched on or off, and the rest of the
code can be tested without any environment at all.

If .env is missing the bot still runs: every setting has a safe default, and
the safe default for the AI layer is OFF.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:  # python-dotenv is in requirements.txt, but never hard-fail on it
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - only when deps are missing
    load_dotenv = None

BASE_DIR = Path(__file__).resolve().parent

if load_dotenv is not None:
    load_dotenv(BASE_DIR / ".env", override=False)

TRUTHY = {"1", "true", "yes", "on", "y"}
FALSY = {"0", "false", "no", "off", "n", ""}


def _text(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _flag(name: str, default: bool) -> bool:
    raw = _text(name).lower()
    if raw in ("",):
        return default
    if raw in TRUTHY:
        return True
    if raw in FALSY:
        return False
    return default


def _number(name: str, default: float, minimum: float = 0.0) -> float:
    raw = _text(name)
    try:
        value = float(raw)
    except ValueError:
        return default
    return max(minimum, value)


def _path(name: str, default: str) -> Path:
    """A relative value in .env is always relative to the project folder."""
    raw = _text(name, default)
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else (BASE_DIR / candidate)


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    business_profile_path: Path
    faq_path: Path

    # Layer 2 (optional free AI: "gemini" or "groq")
    use_free_ai: bool
    ai_provider: str
    gemini_api_key: str
    gemini_model: str
    groq_api_key: str
    groq_model: str
    ai_user_daily_cap: int
    ai_global_daily_cap: int
    ai_timeout_seconds: float
    ai_history_turns: int

    # Part 4 (voice)
    voice_enabled: bool
    vosk_model_path: Path
    ffmpeg_path: str

    # Owner / storage
    admin_key: str
    owner_id: int

    # ---- added in the upgrade (all have defaults, so older code still works) ----
    ai_small_talk: bool = False        # True = greetings/thanks may also use the AI
    database_url: str = ""             # empty = local SQLite file; postgresql://... on Render
    db_key: str = ""                   # Fernet key(s), comma separated, newest first
    secret_key: str = ""               # signs customer session ids + the admin cookie
    chat_retention_days: int = 90
    cors_origins: tuple[str, ...] = ()  # sites allowed to call /chat (your GitHub Pages site)
    ai_max_reply_words: int = 55
    businesses_dir: Path = BASE_DIR / "businesses"

    # Owner alerts (every channel is optional)
    telegram_bot_token: str = ""
    owner_email: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_whatsapp_from: str = ""
    owner_whatsapp_to: str = ""

    @property
    def active_ai_model(self) -> str:
        if self.ai_provider == "groq":
            return self.groq_model
        return self.gemini_model

    @property
    def ai_ready(self) -> bool:
        """True only when the switch is on AND the chosen provider has a key."""
        if not self.use_free_ai:
            return False
        if self.ai_provider == "groq":
            return bool(self.groq_api_key)
        return bool(self.gemini_api_key)


def load_settings() -> Settings:
    provider = _text("AI_PROVIDER", "gemini").lower()
    if provider not in ("gemini", "groq"):
        provider = "gemini"
    db_key = _text("MAXI_DB_KEY")
    first_key = db_key.split(",")[0].strip() if db_key else ""
    return Settings(
        base_dir=BASE_DIR,
        business_profile_path=_path("BUSINESS_PROFILE_PATH", "business_profile.json"),
        faq_path=_path("FAQ_PATH", "faq.json"),
        use_free_ai=_flag("USE_FREE_AI", False),
        ai_provider=provider,
        gemini_api_key=_text("GEMINI_API_KEY"),
        gemini_model=_text("GEMINI_MODEL", "gemini-2.5-flash-lite"),
        groq_api_key=_text("GROQ_API_KEY"),
        groq_model=_text("GROQ_MODEL", "llama-3.3-70b-versatile"),
        ai_user_daily_cap=int(_number("AI_USER_DAILY_CAP", 15, 1)),
        ai_global_daily_cap=int(_number("AI_GLOBAL_DAILY_CAP", 150, 1)),
        ai_timeout_seconds=_number("AI_TIMEOUT_SECONDS", 12, 1),
        ai_history_turns=int(_number("AI_HISTORY_TURNS", 4, 0)),
        voice_enabled=_flag("VOICE_ENABLED", True),
        vosk_model_path=_path("VOSK_MODEL_PATH", "models/vosk-model-small-en-us-0.15"),
        ffmpeg_path=_text("FFMPEG_PATH", "ffmpeg"),
        admin_key=_text("ADMIN_KEY"),
        owner_id=int(_number("OWNER_ID", 0)),
        ai_small_talk=_flag("AI_SMALL_TALK", False),
        database_url=_text("DATABASE_URL"),
        db_key=db_key,
        secret_key=_text("SESSION_SECRET") or first_key,
        chat_retention_days=int(_number("CHAT_RETENTION_DAYS", 90, 1)),
        cors_origins=tuple(
            o.strip().rstrip("/") for o in _text("CORS_ORIGINS").split(",") if o.strip()
        ),
        ai_max_reply_words=int(_number("AI_MAX_REPLY_WORDS", 55, 1)),
        businesses_dir=_path("BUSINESSES_DIR", "businesses"),
        telegram_bot_token=_text("TELEGRAM_BOT_TOKEN") or _text("BOT_TOKEN"),
        owner_email=_text("OWNER_EMAIL"),
        smtp_host=_text("SMTP_HOST"),
        smtp_port=int(_number("SMTP_PORT", 587, 1)),
        smtp_user=_text("SMTP_USER"),
        smtp_password=_text("SMTP_PASSWORD"),
        twilio_account_sid=_text("TWILIO_ACCOUNT_SID"),
        twilio_auth_token=_text("TWILIO_AUTH_TOKEN"),
        twilio_whatsapp_from=_text("TWILIO_WHATSAPP_FROM"),
        owner_whatsapp_to=_text("OWNER_WHATSAPP_TO"),
    )


settings = load_settings()
