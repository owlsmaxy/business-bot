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

    # Layer 2 (optional free AI)
    use_free_ai: bool
    gemini_api_key: str
    gemini_model: str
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

    @property
    def ai_ready(self) -> bool:
        """True only when the switch is on AND a key is actually present."""
        return self.use_free_ai and bool(self.gemini_api_key)


def load_settings() -> Settings:
    return Settings(
        base_dir=BASE_DIR,
        business_profile_path=_path("BUSINESS_PROFILE_PATH", "business_profile.json"),
        faq_path=_path("FAQ_PATH", "faq.json"),
        use_free_ai=_flag("USE_FREE_AI", False),
        gemini_api_key=_text("GEMINI_API_KEY"),
        gemini_model=_text("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        ai_user_daily_cap=int(_number("AI_USER_DAILY_CAP", 15, 1)),
        ai_global_daily_cap=int(_number("AI_GLOBAL_DAILY_CAP", 150, 1)),
        ai_timeout_seconds=_number("AI_TIMEOUT_SECONDS", 12, 1),
        ai_history_turns=int(_number("AI_HISTORY_TURNS", 4, 0)),
        voice_enabled=_flag("VOICE_ENABLED", True),
        vosk_model_path=_path("VOSK_MODEL_PATH", "models/vosk-model-small-en-us-0.15"),
        ffmpeg_path=_text("FFMPEG_PATH", "ffmpeg"),
        admin_key=_text("ADMIN_KEY"),
        owner_id=int(_number("OWNER_ID", 0)),
    )


settings = load_settings()
