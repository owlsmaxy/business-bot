"""storage.py - saved chat history, kept encrypted.

Every message is Fernet-encrypted before it is written, and filed under an
anonymous key (see vault.user_key), so the database holds no readable text and
no raw ids. History survives restarts and lets a returning customer scroll
back through earlier chats.

It lives in the same database as everything else (db.py), so on Render it sits
in Postgres, not on the disk that gets wiped.

Removed from the old version: save_profile/get_profile (nothing used them).
save_msg() now takes (channel, user_id, role, text).
"""

from __future__ import annotations

import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta

import db
import vault
from config import settings

MAX_PER_USER = 200      # oldest messages beyond this are deleted
MAX_MSG_CHARS = 2000


def _stamp(moment: datetime | None = None) -> str:
    return (moment or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def save_msg(channel: str, user_id: object, role: str, text: str) -> None:
    """role is "user" or "bot"."""
    key = vault.user_key(channel, user_id)
    db.execute(
        "INSERT INTO chats (user_key, channel, role, msg, created) VALUES (?,?,?,?,?)",
        (key, channel, role, vault.enc((text or "")[:MAX_MSG_CHARS]), _stamp()),
    )
    if secrets.randbelow(15) == 0:  # trim now and then, not on every message
        db.execute(
            "DELETE FROM chats WHERE user_key=? AND id NOT IN "
            "(SELECT id FROM chats WHERE user_key=? ORDER BY id DESC LIMIT ?)",
            (key, key, MAX_PER_USER),
        )


def history(channel: str, user_id: object, n: int = 20) -> list[dict[str, str]]:
    """The last n messages, oldest first: [{"role", "text", "created"}]."""
    key = vault.user_key(channel, user_id)
    rows = db.query(
        "SELECT role, msg, created FROM chats WHERE user_key=? ORDER BY id DESC LIMIT ?",
        (key, int(n)),
    )
    return [
        {"role": r["role"], "text": vault.dec(r["msg"]), "created": r["created"]}
        for r in reversed(rows)
    ]


def forget(channel: str, user_id: object) -> None:
    """Delete this person's chats and conversation state, and blank the name and
    phone saved on their customer record. Past orders stay (the business needs
    its records) but they are no longer linked to a readable chat."""
    key = vault.user_key(channel, user_id)
    db.execute("DELETE FROM chats WHERE user_key=?", (key,))
    db.execute("DELETE FROM sessions WHERE channel=? AND user_key=?", (channel, key))
    db.execute(
        "UPDATE customers SET name='', phone='' WHERE channel=? AND user_key=?",
        (channel, key),
    )


def prune_old(days: int | None = None) -> None:
    """Delete chats older than the retention period (default 90 days)."""
    days = days or settings.chat_retention_days
    cutoff = _stamp(datetime.now() - timedelta(days=days))
    db.execute("DELETE FROM chats WHERE created < ?", (cutoff,))


def is_owner(uid: object) -> bool:
    return bool(settings.owner_id) and str(uid) == str(settings.owner_id)


_hits: dict = defaultdict(lambda: deque(maxlen=6))


def too_fast(uid: object, limit: int = 5, window: int = 10) -> bool:
    """Stops spam: max 5 messages per 10 seconds."""
    now = time.time()
    q = _hits[uid]
    q.append(now)
    return len(q) > limit and now - q[0] < window
