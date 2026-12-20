"""db.py - one door to the database.

On your laptop it is a SQLite file. On Render's free tier the disk is wiped on
every restart and every redeploy, so a SQLite file there would lose every
order and customer. Set DATABASE_URL to a free Postgres (Supabase) and this
same module talks to that instead. The rest of the code never knows which.

Write SQL with `?` placeholders. They are converted to `%s` for Postgres.
Only use SQL that both understand (INSERT ... ON CONFLICT ... DO UPDATE is fine).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any, Sequence

from config import settings

log = logging.getLogger(__name__)

# {PK} becomes the right auto-numbering column for each database.
_SCHEMA: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS sessions ("
    "channel TEXT NOT NULL, user_key TEXT NOT NULL, state TEXT, data TEXT, "
    "PRIMARY KEY (channel, user_key))",

    "CREATE TABLE IF NOT EXISTS customers ("
    "id {PK}, channel TEXT NOT NULL, user_key TEXT NOT NULL, "
    "name TEXT DEFAULT '', phone TEXT DEFAULT '', first_seen TEXT, last_seen TEXT, "
    "UNIQUE (channel, user_key))",

    "CREATE TABLE IF NOT EXISTS orders ("
    "id {PK}, channel TEXT, user_key TEXT, item TEXT, qty INTEGER, total INTEGER, "
    "name TEXT, phone TEXT, status TEXT, created TEXT)",

    "CREATE TABLE IF NOT EXISTS appointments ("
    "id {PK}, channel TEXT, user_key TEXT, request TEXT, name TEXT, phone TEXT, "
    "status TEXT, created TEXT)",

    "CREATE TABLE IF NOT EXISTS callbacks ("
    "id {PK}, channel TEXT, user_key TEXT, name TEXT, phone TEXT, status TEXT, created TEXT)",

    "CREATE TABLE IF NOT EXISTS alerts ("
    "id {PK}, created TEXT, kind TEXT, priority TEXT, channel TEXT, user_key TEXT, "
    "text TEXT, status TEXT, delivered TEXT)",

    "CREATE TABLE IF NOT EXISTS chats ("
    "id {PK}, user_key TEXT NOT NULL, channel TEXT, role TEXT, msg TEXT, created TEXT)",

    "CREATE INDEX IF NOT EXISTS i_chats_user ON chats (user_key)",

    "CREATE TABLE IF NOT EXISTS ai_user_usage ("
    "day TEXT NOT NULL, user_key TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0, "
    "PRIMARY KEY (day, user_key))",

    "CREATE TABLE IF NOT EXISTS ai_global_usage ("
    "day TEXT PRIMARY KEY, used INTEGER NOT NULL DEFAULT 0)",
)


class Database:
    def __init__(self, url: str | None = None, path: Path | str | None = None) -> None:
        url = (settings.database_url if url is None else url).strip()
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        self.is_pg = url.startswith("postgresql://") and path is None
        self.url = url if self.is_pg else ""
        self.path: Path | None = None
        if not self.is_pg:
            raw = str(path) if path else (url[len("sqlite:///"):] if url.startswith("sqlite:///") else url)
            candidate = Path(raw) if raw else settings.base_dir / "maxi_data.db"
            self.path = candidate if candidate.is_absolute() else settings.base_dir / candidate
        self._pool = None
        self._lock = threading.Lock()        # guards one-time schema set-up
        self._pool_lock = threading.Lock()   # guards creating the connection pool
        self._ready = False

    # ---------- public API ----------
    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """Run any statement. Returns rows (an empty list when there are none)."""
        self._ensure()
        rows, _ = self._run(sql, tuple(params))
        return rows

    def execute(self, sql: str, params: Sequence[Any] = (), returning_id: bool = False) -> int | None:
        """Run a write. With returning_id=True, gives back the new row's id."""
        self._ensure()
        if returning_id and self.is_pg:
            sql += " RETURNING id"
        rows, last_id = self._run(sql, tuple(params))
        if returning_id:
            if self.is_pg:
                return int(rows[0]["id"]) if rows else None
            return last_id
        return None

    # ---------- internals ----------
    def _ensure(self) -> None:
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            pk = "SERIAL PRIMARY KEY" if self.is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
            for statement in _SCHEMA:
                self._run(statement.replace("{PK}", pk), ())
            self._ready = True

    def _run(self, sql: str, params: tuple) -> tuple[list[dict[str, Any]], int | None]:
        return self._run_pg(sql, params) if self.is_pg else self._run_sqlite(sql, params)

    def _run_sqlite(self, sql: str, params: tuple) -> tuple[list[dict[str, Any]], int | None]:
        assert self.path is not None
        with closing(sqlite3.connect(self.path, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            cur = conn.execute(sql, params)
            rows = [dict(r) for r in cur.fetchall()] if cur.description else []
            last_id = cur.lastrowid
            conn.commit()
            return rows, last_id

    def _get_pool(self):
        if self._pool is None:
            with self._pool_lock:
                if self._pool is None:
                    try:
                        from psycopg2.pool import ThreadedConnectionPool
                    except ImportError as exc:  # pragma: no cover
                        raise RuntimeError(
                            "DATABASE_URL points to Postgres but psycopg2 is missing. "
                            "Run: python -m pip install -r requirements.txt"
                        ) from exc
                    self._pool = ThreadedConnectionPool(1, 6, self.url, connect_timeout=10)
        return self._pool

    def _run_pg(self, sql: str, params: tuple) -> tuple[list[dict[str, Any]], int | None]:
        import psycopg2
        from psycopg2.extras import RealDictCursor

        sql = sql.replace("?", "%s")
        pool = self._get_pool()
        for attempt in (1, 2):
            conn = pool.getconn()
            try:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(sql, params)
                    rows = [dict(r) for r in cur.fetchall()] if cur.description else []
                conn.commit()
                pool.putconn(conn)
                return rows, None
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                # A connection that sat idle may have been closed by the server: retry once.
                pool.putconn(conn, close=True)
                if attempt == 2:
                    raise
            except Exception:
                conn.rollback()
                pool.putconn(conn)
                raise
        raise RuntimeError("unreachable")  # pragma: no cover


_default: Database | None = None
_default_lock = threading.Lock()


def get_default() -> Database:
    global _default
    if _default is None:
        with _default_lock:
            if _default is None:
                _default = Database()
    return _default


def set_default(database: Database | None) -> None:
    """Swap the shared database (used by tests)."""
    global _default
    _default = database


def init() -> None:
    get_default()._ensure()


def query(sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    return get_default().query(sql, params)


def execute(sql: str, params: Sequence[Any] = (), returning_id: bool = False) -> int | None:
    return get_default().execute(sql, params, returning_id)
