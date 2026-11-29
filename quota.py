"""quota.py - hard caps on the free AI, so it can never run up a bill.

The whole point of the free tier is that it is free. That only holds if the bot
stops *before* the limit rather than being told off by a 429 halfway through a
customer conversation.

Two counters, both persisted in SQLite so restarting the bot does not reset
them and quietly double the day's usage:

  per customer per day - one noisy customer cannot eat the whole allowance
  global per day       - the hard stop for the business

`reserve()` is the only function the answer engine needs: it checks and
increments in a single transaction, so two messages arriving at once cannot
both slip past the last slot.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from config import settings

log = logging.getLogger(__name__)

USAGE_FILE = settings.base_dir / "usage.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_user_usage (
    day      TEXT NOT NULL,
    user_key TEXT NOT NULL,
    used     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, user_key)
);
CREATE TABLE IF NOT EXISTS ai_global_usage (
    day  TEXT PRIMARY KEY,
    used INTEGER NOT NULL DEFAULT 0
);
"""


@dataclass(frozen=True)
class QuotaDecision:
    """The answer to 'may this customer use the free AI right now?'"""

    allowed: bool
    reason: str
    user_used: int
    user_cap: int
    global_used: int
    global_cap: int

    @property
    def user_left(self) -> int:
        return max(0, self.user_cap - self.user_used)

    @property
    def global_left(self) -> int:
        return max(0, self.global_cap - self.global_used)


class Quota:
    """Durable daily counters for the AI layer."""

    def __init__(
        self,
        db_path: Path | None = None,
        user_cap: int | None = None,
        global_cap: int | None = None,
    ) -> None:
        self.db_path = db_path or USAGE_FILE
        self.user_cap = user_cap if user_cap is not None else settings.ai_user_daily_cap
        self.global_cap = (
            global_cap if global_cap is not None else settings.ai_global_daily_cap
        )
        self._ensure_schema()

    # ---------- internals ----------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _ensure_schema(self) -> None:
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)
            conn.commit()

    @staticmethod
    def _today() -> str:
        return date.today().isoformat()

    # ---------- public API ----------
    def peek(self, user_key: str) -> QuotaDecision:
        """Current usage without spending any of it."""
        day = self._today()
        with closing(self._connect()) as conn:
            user_row = conn.execute(
                "SELECT used FROM ai_user_usage WHERE day=? AND user_key=?",
                (day, user_key),
            ).fetchone()
            global_row = conn.execute(
                "SELECT used FROM ai_global_usage WHERE day=?", (day,)
            ).fetchone()
        user_used = int(user_row[0]) if user_row else 0
        global_used = int(global_row[0]) if global_row else 0
        return self._decide(user_used, global_used)

    def reserve(self, user_key: str) -> QuotaDecision:
        """Atomically check the caps and, if there is room, count one use."""
        day = self._today()
        with closing(self._connect()) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                user_row = conn.execute(
                    "SELECT used FROM ai_user_usage WHERE day=? AND user_key=?",
                    (day, user_key),
                ).fetchone()
                global_row = conn.execute(
                    "SELECT used FROM ai_global_usage WHERE day=?", (day,)
                ).fetchone()
                user_used = int(user_row[0]) if user_row else 0
                global_used = int(global_row[0]) if global_row else 0

                decision = self._decide(user_used, global_used)
                if decision.allowed:
                    conn.execute(
                        "INSERT INTO ai_user_usage (day, user_key, used) VALUES (?,?,1) "
                        "ON CONFLICT(day, user_key) DO UPDATE SET used = used + 1",
                        (day, user_key),
                    )
                    conn.execute(
                        "INSERT INTO ai_global_usage (day, used) VALUES (?,1) "
                        "ON CONFLICT(day) DO UPDATE SET used = used + 1",
                        (day,),
                    )
                conn.commit()
                return decision
            except sqlite3.Error as exc:
                conn.rollback()
                log.error("quota database error, blocking AI to stay safe: %s", exc)
                # Fail closed: if we cannot count it, we do not spend it.
                return QuotaDecision(
                    allowed=False,
                    reason="quota_error",
                    user_used=0,
                    user_cap=self.user_cap,
                    global_used=0,
                    global_cap=self.global_cap,
                )

    def release(self, user_key: str) -> None:
        """Give a slot back when the call failed without producing an answer."""
        day = self._today()
        with closing(self._connect()) as conn:
            conn.execute(
                "UPDATE ai_user_usage SET used = MAX(0, used - 1) "
                "WHERE day=? AND user_key=?",
                (day, user_key),
            )
            conn.execute(
                "UPDATE ai_global_usage SET used = MAX(0, used - 1) WHERE day=?",
                (day,),
            )
            conn.commit()

    def stats(self) -> dict[str, int | str]:
        """Numbers for the owner dashboard."""
        day = self._today()
        with closing(self._connect()) as conn:
            global_row = conn.execute(
                "SELECT used FROM ai_global_usage WHERE day=?", (day,)
            ).fetchone()
            users = conn.execute(
                "SELECT COUNT(*) FROM ai_user_usage WHERE day=? AND used > 0", (day,)
            ).fetchone()
        return {
            "day": day,
            "global_used": int(global_row[0]) if global_row else 0,
            "global_cap": self.global_cap,
            "user_cap": self.user_cap,
            "customers_today": int(users[0]) if users else 0,
        }

    def _decide(self, user_used: int, global_used: int) -> QuotaDecision:
        if global_used >= self.global_cap:
            reason = "global_cap"
            allowed = False
        elif user_used >= self.user_cap:
            reason = "user_cap"
            allowed = False
        else:
            reason = "ok"
            allowed = True
        return QuotaDecision(
            allowed=allowed,
            reason=reason,
            user_used=user_used,
            user_cap=self.user_cap,
            global_used=global_used,
            global_cap=self.global_cap,
        )


_shared: Quota | None = None


def get_quota() -> Quota:
    """One shared quota object for the process."""
    global _shared
    if _shared is None:
        _shared = Quota()
    return _shared
