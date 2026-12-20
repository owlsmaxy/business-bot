"""vault.py - encryption and anonymous ids. Nothing else touches keys.

Three jobs:

  enc / dec        Fernet-encrypt anything personal (names, phone numbers,
                   chat messages, owner alerts) before it is written to the
                   database. Whoever gets a copy of the database file sees
                   gibberish without MAXI_DB_KEY.
  user_key         The database never stores a raw Telegram id, WhatsApp
                   number or website id. It stores a keyed hash of
                   "channel:id", so rows can be found but not read back.
  session ids      The website chat gets a server-made, signed id. Guessing
                   someone else's id (to read their history) is not feasible.

MAXI_DB_KEY may hold several keys separated by commas, newest first. That is
how you rotate a key later without losing old data.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from config import settings

KEY_HELP = (
    "Make a key once with:\n"
    '  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"\n'
    "and put it in .env (or the Render environment) as MAXI_DB_KEY=..."
)


class VaultError(RuntimeError):
    """Configuration problem. The message tells you exactly what to fix."""


_fernet: MultiFernet | None = None
_secret: str | None = None


def configure(db_key: str | None = None, secret: str | None = None) -> None:
    """Override the keys (used by tests). Pass None to go back to settings."""
    global _fernet, _secret
    _fernet = None
    _secret = secret
    if db_key is not None:
        _fernet = MultiFernet([Fernet(k.strip()) for k in db_key.split(",") if k.strip()])


def _get() -> MultiFernet:
    global _fernet
    if _fernet is None:
        keys = [k.strip() for k in settings.db_key.split(",") if k.strip()]
        if not keys:
            raise VaultError("MAXI_DB_KEY is not set.\n" + KEY_HELP)
        try:
            _fernet = MultiFernet([Fernet(k) for k in keys])
        except ValueError as exc:
            raise VaultError("MAXI_DB_KEY is not a valid Fernet key.\n" + KEY_HELP) from exc
    return _fernet


def _secret_bytes() -> bytes:
    value = _secret or settings.secret_key
    if not value:
        raise VaultError("Neither SESSION_SECRET nor MAXI_DB_KEY is set.\n" + KEY_HELP)
    return value.encode()


def check() -> None:
    """Fail at start-up, with a clear message, instead of on the first customer."""
    _get()
    _secret_bytes()


# ---------- encryption ----------
def enc(text: object) -> str:
    if text is None or text == "":
        return ""
    return _get().encrypt(str(text).encode("utf-8")).decode("ascii")


def dec(token: object) -> str:
    """Decrypt. Text that was never encrypted (old rows) is returned unchanged."""
    if not token:
        return ""
    raw = str(token)
    try:
        return _get().decrypt(raw.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError):
        return raw


# ---------- anonymous ids ----------
def user_key(channel: str, user_id: object) -> str:
    digest = hmac.new(_secret_bytes(), f"uid:{channel}:{user_id}".encode(), hashlib.sha256)
    return digest.hexdigest()[:32]


# ---------- website session ids ----------
def _sig(token: str) -> str:
    return hmac.new(_secret_bytes(), f"sid:{token}".encode(), hashlib.sha256).hexdigest()[:20]


def new_session_id() -> str:
    token = secrets.token_urlsafe(18)
    return f"{token}.{_sig(token)}"


def valid_session_id(value: object) -> bool:
    text = str(value or "")
    token, dot, sig = text.partition(".")
    if not dot or not token or len(text) > 120:
        return False
    return hmac.compare_digest(_sig(token).encode(), sig.encode("utf-8", "ignore"))
