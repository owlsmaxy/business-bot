"""quota.py - hard caps on the free AI, so it can never run up a bill.

Two counters, both stored in the database (db.py), so a restart - which Render's
free tier does constantly - does not reset them:

  per customer per day - one noisy customer cannot eat the whole allowance
  global per day       - the hard stop for the business

`reserve()` checks and counts in single SQL statements, so two messages
arriving at once cannot both slip past the last slot.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import db
from config import settings

log = logging.getLogger(__name__)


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
        database: db.Database | None = None,
    ) -> None:
        # db_path: give the counters their own SQLite file (handy for tests).
        # Otherwise they share the app database, which is what you want on Render.
        self._own = database or (db.Database(path=db_path) if db_path else None)
        self.user_cap = user_cap if user_cap is not None else settings.ai_user_daily_cap
        self.global_cap = global_cap if global_cap is not None else settings.ai_global_daily_cap

    @property
    def db(self) -> db.Database:
        return self._own or db.get_default()

    @staticmethod
    def _today() -> str:
        return date.today().isoformat()

    def _used(self, day: str, user_key: str) -> tuple[int, int]:
        user_row = self.db.query(
            "SELECT used FROM ai_user_usage WHERE day=? AND user_key=?", (day, user_key)
        )
        global_row = self.db.query("SELECT used FROM ai_global_usage WHERE day=?", (day,))
        return (
            int(user_row[0]["used"]) if user_row else 0,
            int(global_row[0]["used"]) if global_row else 0,
        )

    # ---------- public API ----------
    def peek(self, user_key: str) -> QuotaDecision:
        """Current usage without spending any of it."""
        return self._decide(*self._used(self._today(), user_key))

    def reserve(self, user_key: str) -> QuotaDecision:
        """Atomically check the caps and, if there is room, count one use."""
        day = self._today()
        try:
            counted_global = self.db.query(
                "INSERT INTO ai_global_usage (day, used) VALUES (?,1) "
                "ON CONFLICT (day) DO UPDATE SET used = ai_global_usage.used + 1 "
                "WHERE ai_global_usage.used < ? RETURNING used",
                (day, self.global_cap),
            )
            if not counted_global:
                return self._denied(day, user_key, "global_cap")

            counted_user = self.db.query(
                "INSERT INTO ai_user_usage (day, user_key, used) VALUES (?,?,1) "
                "ON CONFLICT (day, user_key) DO UPDATE SET used = ai_user_usage.used + 1 "
                "WHERE ai_user_usage.used < ? RETURNING used",
                (day, user_key, self.user_cap),
            )
            if not counted_user:  # this customer is capped: give the global slot back
                self.db.execute(
                    "UPDATE ai_global_usage SET used = used - 1 WHERE day=? AND used > 0", (day,)
                )
                return self._denied(day, user_key, "user_cap")

            user_used = int(counted_user[0]["used"]) - 1     # usage before this call
            global_used = int(counted_global[0]["used"]) - 1
            return self._decide(user_used, global_used)
        except Exception as exc:  # noqa: BLE001 - fail closed on any database trouble
            log.error("quota database error, blocking AI to stay safe: %s", type(exc).__name__)
            return QuotaDecision(
                allowed=False, reason="quota_error", user_used=0, user_cap=self.user_cap,
                global_used=0, global_cap=self.global_cap,
            )

    def release(self, user_key: str) -> None:
        """Give a slot back when the call failed without producing an answer."""
        day = self._today()
        try:
            self.db.execute(
                "UPDATE ai_user_usage SET used = used - 1 WHERE day=? AND user_key=? AND used > 0",
                (day, user_key),
            )
            self.db.execute(
                "UPDATE ai_global_usage SET used = used - 1 WHERE day=? AND used > 0", (day,)
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("quota release failed: %s", type(exc).__name__)

    def stats(self) -> dict[str, int | str]:
        """Numbers for the owner dashboard."""
        day = self._today()
        global_row = self.db.query("SELECT used FROM ai_global_usage WHERE day=?", (day,))
        users = self.db.query(
            "SELECT COUNT(*) AS n FROM ai_user_usage WHERE day=? AND used > 0", (day,)
        )
        return {
            "day": day,
            "global_used": int(global_row[0]["used"]) if global_row else 0,
            "global_cap": self.global_cap,
            "user_cap": self.user_cap,
            "customers_today": int(users[0]["n"]) if users else 0,
        }

    def _denied(self, day: str, user_key: str, reason: str) -> QuotaDecision:
        user_used, global_used = self._used(day, user_key)
        return QuotaDecision(
            allowed=False, reason=reason, user_used=user_used, user_cap=self.user_cap,
            global_used=global_used, global_cap=self.global_cap,
        )

    def _decide(self, user_used: int, global_used: int) -> QuotaDecision:
        if global_used >= self.global_cap:
            reason, allowed = "global_cap", False
        elif user_used >= self.user_cap:
            reason, allowed = "user_cap", False
        else:
            reason, allowed = "ok", True
        return QuotaDecision(
            allowed=allowed, reason=reason, user_used=user_used, user_cap=self.user_cap,
            global_used=global_used, global_cap=self.global_cap,
        )


_shared: Quota | None = None


def get_quota() -> Quota:
    """One shared quota object for the process."""
    global _shared
    if _shared is None:
        _shared = Quota()
    return _shared
