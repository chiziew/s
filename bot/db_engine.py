"""
Database engine for BRSQ Multitool bot.

Default: local SQLite file BRSQ.db (next to this package).
Postgres only if you explicitly set:
  USE_POSTGRES=1
  DATABASE_URL=postgresql://...

Bot-only setup does NOT need DATABASE_URL or any migration script.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Iterable, Optional


def _read_database_url() -> str:
    for key in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_PRIVATE_URL", "DATABASE_PRIVATE_URL", "NEON_DATABASE_URL"):
        val = os.getenv(key)
        if val and val.strip():
            v = val.strip().strip('"').strip("'")
            if v.startswith("postgres"):
                return v
    return ""


def _use_postgres() -> bool:
    """Postgres only when explicitly enabled AND a URL is present."""
    flag = (os.getenv("USE_POSTGRES") or "").strip().lower()
    if flag in ("0", "false", "no", "off", ""):
        # empty = SQLite (bot-only default)
        if flag == "" and not (os.getenv("FORCE_POSTGRES") or "").strip():
            return False
        if flag in ("0", "false", "no", "off"):
            return False
    if flag not in ("1", "true", "yes", "on"):
        return False
    return bool(_read_database_url())


DATABASE_URL = _read_database_url()
USE_POSTGRES = _use_postgres()

_BASE = Path(__file__).resolve().parent
_ROOT = _BASE.parent
_env_path = os.getenv("DB_PATH", "").strip()
_SQLITE_CANDIDATES = [
    Path(_env_path) if _env_path else None,
    _BASE / "BRSQ.db",
    _ROOT / "BRSQ.db",
]
SQLITE_PATH = next(
    (p for p in _SQLITE_CANDIDATES if p and str(p) != "."),
    _BASE / "BRSQ.db",
)


def _convert_placeholders(sql: str) -> str:
    n = 0
    out = []
    for ch in sql:
        if ch == "?":
            n += 1
            out.append(f"${n}")
        else:
            out.append(ch)
    return "".join(out)


def _adapt_sql(sql: str) -> str:
    s = sql.strip()
    if s.upper().startswith("PRAGMA"):
        return "SELECT 1 WHERE 0"
    s = re.sub(r"INSERT\s+OR\s+REPLACE\s+INTO", "INSERT INTO", s, flags=re.IGNORECASE)
    s = re.sub(r"\bAUTOINCREMENT\b", "", s, flags=re.IGNORECASE)
    return s


class _Cursor:
    def __init__(self, rows: list, description: Optional[list] = None):
        self._rows = rows
        self._i = 0
        self.description = description

    async def fetchone(self):
        if self._i >= len(self._rows):
            return None
        row = self._rows[self._i]
        self._i += 1
        return row

    async def fetchall(self):
        rest = self._rows[self._i :]
        self._i = len(self._rows)
        return rest

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _ExecuteCM:
    def __init__(self, coro):
        self._coro = coro
        self._result = None

    def __await__(self):
        return self._run().__await__()

    async def _run(self):
        self._result = await self._coro
        return self._result

    async def __aenter__(self):
        self._result = await self._coro
        return self._result

    async def __aexit__(self, *exc):
        return False


class _Row(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(super().values())[key]
        return super().__getitem__(key)

    def keys(self):
        return super().keys()


class PostgresDB:
    def __init__(self, pool):
        self._pool = pool
        self._conn = None
        self.row_factory = None

    @classmethod
    async def connect(cls, dsn: str) -> "PostgresDB":
        import asyncpg
        dsn = dsn.replace("postgres://", "postgresql://", 1)
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5, command_timeout=60)
        return cls(pool)

    async def _acquire(self):
        if self._conn is None:
            self._conn = await self._pool.acquire()
        return self._conn

    async def _do_execute(self, sql: str, params: Iterable[Any] | None = None):
        sql_pg = _adapt_sql(_convert_placeholders(sql))
        params = tuple(params or ())
        conn = await self._acquire()
        head = sql_pg.lstrip().upper()
        if head.startswith("SELECT") or head.startswith("WITH") or head.startswith("SHOW"):
            records = await conn.fetch(sql_pg, *params)
            rows = [_Row(dict(r)) for r in records]
            desc = list(records[0].keys()) if records else None
            return _Cursor(rows, desc)
        await conn.execute(sql_pg, *params)
        return _Cursor([])

    def execute(self, sql: str, params: Iterable[Any] | None = None):
        return _ExecuteCM(self._do_execute(sql, params))

    async def executemany(self, sql: str, seq_of_params):
        sql_pg = _adapt_sql(_convert_placeholders(sql))
        conn = await self._acquire()
        await conn.executemany(sql_pg, list(seq_of_params))

    async def commit(self):
        return

    async def close(self):
        if self._conn is not None:
            await self._pool.release(self._conn)
            self._conn = None
        await self._pool.close()


class SQLiteDB:
    def __init__(self, conn):
        self._conn = conn
        self.row_factory = None

    @classmethod
    async def connect(cls, path: Path | str) -> "SQLiteDB":
        import aiosqlite
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(str(path))
        conn.row_factory = aiosqlite.Row
        try:
            await conn.execute("PRAGMA journal_mode=WAL")
            await conn.execute("PRAGMA foreign_keys=ON")
        except Exception:
            pass
        return cls(conn)

    def execute(self, sql: str, params: Iterable[Any] | None = None):
        params = tuple(params or ())

        async def _run():
            return await self._conn.execute(sql, params)

        return _ExecuteCM(_run())

    async def executemany(self, sql: str, seq_of_params):
        await self._conn.executemany(sql, list(seq_of_params))

    async def commit(self):
        await self._conn.commit()

    async def close(self):
        await self._conn.close()


_pool_or_conn = None


async def open_db():
    global _pool_or_conn
    if _pool_or_conn is not None:
        return _pool_or_conn
    if _use_postgres():
        url = _read_database_url()
        if not url:
            raise RuntimeError("USE_POSTGRES=1 but DATABASE_URL is empty")
        _pool_or_conn = await PostgresDB.connect(url)
        print(f"✅ DB engine: PostgreSQL → {url.split('@')[-1][:80]}")
    else:
        _pool_or_conn = await SQLiteDB.connect(SQLITE_PATH)
        print(f"✅ DB engine: SQLite → {SQLITE_PATH}")
    return _pool_or_conn


async def close_db():
    global _pool_or_conn
    if _pool_or_conn is not None:
        await _pool_or_conn.close()
        _pool_or_conn = None


async def get_connection():
    return await open_db()


PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS inactive (
    user_id BIGINT, username TEXT, type TEXT, added_by BIGINT,
    reason TEXT, date_added BIGINT, end_timestamp BIGINT,
    PRIMARY KEY (user_id, type)
);
CREATE TABLE IF NOT EXISTS staff_demotes (
    id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL, username TEXT,
    demoted_by BIGINT NOT NULL, reason TEXT NOT NULL, from_role TEXT,
    to_role TEXT, timestamp BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS staff_ratings (
    id BIGSERIAL PRIMARY KEY, staff_id BIGINT, rater_id BIGINT,
    stars INTEGER, comment TEXT, is_high_staff INTEGER DEFAULT 0, timestamp BIGINT
);
CREATE TABLE IF NOT EXISTS staff_rests (
    id BIGSERIAL PRIMARY KEY, source_key TEXT UNIQUE, user_id BIGINT NOT NULL,
    username TEXT, rest_type TEXT NOT NULL, added_by BIGINT NOT NULL,
    reason TEXT, date_added BIGINT NOT NULL, end_timestamp BIGINT
);
CREATE TABLE IF NOT EXISTS staff_strikes (
    id TEXT PRIMARY KEY, user_id BIGINT, username TEXT, given_by BIGINT,
    reason TEXT, timestamp BIGINT, end_timestamp BIGINT, active INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS staff_warns (
    id TEXT PRIMARY KEY, user_id BIGINT, username TEXT, given_by BIGINT,
    reason TEXT, timestamp BIGINT, end_timestamp BIGINT, active INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS vouches (
    id BIGSERIAL PRIMARY KEY, user_id BIGINT, role_name TEXT, vouched_by BIGINT,
    supervisor_id BIGINT, timestamp BIGINT, next_vouch_timestamp BIGINT,
    notified INTEGER DEFAULT 0, active INTEGER DEFAULT 1, pause_started BIGINT,
    vouch_code TEXT, message_id BIGINT, channel_id BIGINT,
    days_removed INTEGER DEFAULT 0, lang TEXT
);
CREATE TABLE IF NOT EXISTS roblox_links (
    discord_id BIGINT PRIMARY KEY,
    roblox_user_id BIGINT NOT NULL,
    roblox_username TEXT NOT NULL,
    roblox_display_name TEXT,
    profile_url TEXT,
    linked_by BIGINT,
    linked_at BIGINT NOT NULL,
    updated_at BIGINT NOT NULL,
    last_checked_at BIGINT
);
CREATE TABLE IF NOT EXISTS web_users (
    user_id BIGINT PRIMARY KEY,
    username TEXT,
    display_name TEXT,
    first_seen BIGINT,
    last_seen BIGINT,
    verified INTEGER DEFAULT 0,
    blocked INTEGER DEFAULT 0,
    verify_code TEXT,
    verify_expires BIGINT
);
CREATE TABLE IF NOT EXISTS web_audit (
    id BIGSERIAL PRIMARY KEY,
    actor_id BIGINT,
    action TEXT,
    target_id BIGINT,
    details TEXT,
    timestamp BIGINT
);
"""


async def ensure_postgres_schema(db: PostgresDB):
    conn = await db._acquire()
    for stmt in PG_SCHEMA.split(";"):
        s = stmt.strip()
        if s:
            await conn.execute(s)
    for stmt in [
        "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS notified INTEGER DEFAULT 0",
        "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS active INTEGER DEFAULT 1",
        "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS pause_started BIGINT",
        "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS message_id BIGINT",
        "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS channel_id BIGINT",
        "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS days_removed INTEGER DEFAULT 0",
        "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS vouch_code TEXT",
        "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS lang TEXT",
        "ALTER TABLE inactive ADD COLUMN IF NOT EXISTS end_timestamp BIGINT",
        # Discord snowflakes must be BIGINT (int4 overflows ~2.1e9)
        "ALTER TABLE roblox_links ALTER COLUMN discord_id TYPE BIGINT USING discord_id::BIGINT",
        "ALTER TABLE roblox_links ALTER COLUMN roblox_user_id TYPE BIGINT USING roblox_user_id::BIGINT",
        "ALTER TABLE roblox_links ALTER COLUMN linked_by TYPE BIGINT USING linked_by::BIGINT",
        "ALTER TABLE roblox_links ALTER COLUMN linked_at TYPE BIGINT USING linked_at::BIGINT",
        "ALTER TABLE roblox_links ALTER COLUMN updated_at TYPE BIGINT USING updated_at::BIGINT",
        "ALTER TABLE roblox_links ALTER COLUMN last_checked_at TYPE BIGINT USING last_checked_at::BIGINT",
        "ALTER TABLE web_users ALTER COLUMN user_id TYPE BIGINT USING user_id::BIGINT",
        "ALTER TABLE web_audit ALTER COLUMN actor_id TYPE BIGINT USING actor_id::BIGINT",
        "ALTER TABLE web_audit ALTER COLUMN target_id TYPE BIGINT USING target_id::BIGINT",
        "ALTER TABLE inactive ALTER COLUMN user_id TYPE BIGINT USING user_id::BIGINT",
        "ALTER TABLE inactive ALTER COLUMN added_by TYPE BIGINT USING added_by::BIGINT",
        "ALTER TABLE vouches ALTER COLUMN user_id TYPE BIGINT USING user_id::BIGINT",
        "ALTER TABLE vouches ALTER COLUMN vouched_by TYPE BIGINT USING vouched_by::BIGINT",
        "ALTER TABLE vouches ALTER COLUMN supervisor_id TYPE BIGINT USING supervisor_id::BIGINT",
    ]:
        try:
            await conn.execute(stmt)
        except Exception:
            pass
