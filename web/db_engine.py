"""
Unified SQLite / PostgreSQL access for BRSQ bot & web.

Default: local SQLite file BRSQ.db.
Postgres only if explicitly enabled:
  USE_POSTGRES=1
  DATABASE_URL=postgresql://...

Both bot and web must share the same DATABASE_URL and USE_POSTGRES=1 for sync.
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
    """Postgres when DATABASE_URL is set, unless USE_POSTGRES=0."""
    flag = (os.getenv("USE_POSTGRES") or "").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    url = _read_database_url()
    if not url:
        return False
    # Explicit on OR just having a URL (auto)
    if flag in ("1", "true", "yes", "on", ""):
        return True
    return True


DATABASE_URL = _read_database_url()
USE_POSTGRES = _use_postgres()


def refresh_db_config() -> None:
    """Re-read env after load_dotenv (call once at startup)."""
    global DATABASE_URL, USE_POSTGRES, _pool_or_conn
    DATABASE_URL = _read_database_url()
    USE_POSTGRES = _use_postgres()
    _pool_or_conn = None
    print(f"[db] refresh: USE_POSTGRES={USE_POSTGRES} url_set={bool(DATABASE_URL)}")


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
    """Convert SQLite '?' placeholders to PostgreSQL '$1, $2, ...'."""
    n = 0
    out = []
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "?":
            n += 1
            out.append(f"${n}")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _adapt_sql(sql: str) -> str:
    """Best-effort SQLite → PostgreSQL SQL tweaks for runtime queries."""
    s = sql.strip()
    # Ignore SQLite PRAGMAs on Postgres
    if s.upper().startswith("PRAGMA"):
        return "SELECT 1"
    # INSERT OR REPLACE → upsert-like (works when conflict target is PK)
    s = re.sub(
        r"INSERT\s+OR\s+REPLACE\s+INTO",
        "INSERT INTO",
        s,
        flags=re.IGNORECASE,
    )
    # INSERT OR IGNORE → PostgreSQL ON CONFLICT DO NOTHING
    # Handles both: INSERT OR IGNORE INTO table (cols) VALUES (...)
    # and: INSERT OR IGNORE INTO table (cols) SELECT ...
    def _replace_ignore(match):
        full = match.group(0)
        # Replace INSERT OR IGNORE INTO with INSERT INTO and add ON CONFLICT DO NOTHING
        return full.replace("INSERT OR IGNORE INTO", "INSERT INTO").rstrip(";") + " ON CONFLICT DO NOTHING"
    # Pattern 1: INSERT OR IGNORE INTO table (cols) VALUES (...)
    s = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO\s+\w+\s*\([^)]+\)\s+VALUES\s*\([^)]+\)", _replace_ignore, s, flags=re.IGNORECASE | re.DOTALL)
    # Pattern 2: INSERT OR IGNORE INTO table (cols) SELECT ...
    s = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO\s+\w+\s*\([^)]+\)\s+SELECT\b", _replace_ignore, s, flags=re.IGNORECASE | re.DOTALL)
    # SQLite AUTOINCREMENT keyword in DDL
    s = re.sub(r"\bAUTOINCREMENT\b", "", s, flags=re.IGNORECASE)
    # INTEGER PRIMARY KEY often used for discord ids — prefer BIGINT on PG DDL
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
    """Wrapper to make execute() work with 'async with'."""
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
    """dict that also supports index access like sqlite3.Row."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(super().values())[key]
        return super().__getitem__(key)

    def keys(self):
        return super().keys()


# ── PostgreSQL backend ───────────────────────────────────────────────────────

class PostgresDB:
    """Pool-backed Postgres. Each execute uses its own connection (asyncpg-safe)."""

    def __init__(self, pool):
        self._pool = pool
        self.row_factory = None
        self._schema_ready = False

    @classmethod
    async def connect(cls, dsn: str) -> "PostgresDB":
        import asyncpg
        dsn = dsn.replace("postgres://", "postgresql://", 1)
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=8, command_timeout=60)
        return cls(pool)

    async def _do_execute(self, sql: str, params: Iterable[Any] | None = None):
        sql_pg = _adapt_sql(_convert_placeholders(sql))
        params = tuple(params or ())
        head = sql_pg.lstrip().upper()
        async with self._pool.acquire() as conn:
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
        async with self._pool.acquire() as conn:
            await conn.executemany(sql_pg, list(seq_of_params))

    async def commit(self):
        return

    async def close(self):
        await self._pool.close()

    def __aiter__(self):
        raise TypeError("Not iterable")


# ── SQLite backend (wrapper around aiosqlite with same surface) ──────────────

class SQLiteDB:
    def __init__(self, conn):
        self._conn = conn
        self.row_factory = None

    @classmethod
    async def connect(cls, path: Path | str) -> "SQLiteDB":
        import aiosqlite

        conn = await aiosqlite.connect(str(path))
        conn.row_factory = aiosqlite.Row
        try:
            await conn.execute("PRAGMA journal_mode=WAL")
            await conn.execute("PRAGMA foreign_keys=ON")
        except Exception:
            pass
        return cls(conn)

    async def _do_execute(self, sql: str, params: Iterable[Any] | None = None):
        params = tuple(params or ())
        cur = await self._conn.execute(sql, params)
        return cur

    def execute(self, sql: str, params: Iterable[Any] | None = None):
        return _ExecuteCM(self._do_execute(sql, params))

    async def executemany(self, sql: str, seq_of_params):
        await self._conn.executemany(sql, list(seq_of_params))

    async def commit(self):
        await self._conn.commit()

    async def close(self):
        await self._conn.close()


# ── public API ───────────────────────────────────────────────────────────────

_pool_or_conn = None


async def open_db():
    """Open shared connection/pool (call once on startup)."""
    global _pool_or_conn
    if _pool_or_conn is not None:
        return _pool_or_conn
    if USE_POSTGRES:
        if not DATABASE_URL:
            raise RuntimeError("DATABASE_URL is empty but Postgres mode expected")
        _pool_or_conn = await PostgresDB.connect(DATABASE_URL)
        print(f"✅ DB engine: PostgreSQL ({DATABASE_URL.split("@")[-1][:60] if DATABASE_URL else "?"})")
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


# DDL for Postgres (shared schema used by migrate + init)
PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS inactive (
    user_id BIGINT,
    username TEXT,
    type TEXT,
    added_by BIGINT,
    reason TEXT,
    date_added BIGINT,
    end_timestamp BIGINT,
    PRIMARY KEY (user_id, type)
);

CREATE TABLE IF NOT EXISTS staff_demotes (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    username TEXT,
    demoted_by BIGINT NOT NULL,
    reason TEXT NOT NULL,
    from_role TEXT,
    to_role TEXT,
    timestamp BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS staff_ratings (
    id BIGSERIAL PRIMARY KEY,
    staff_id BIGINT,
    rater_id BIGINT,
    stars INTEGER CHECK (stars BETWEEN 1 AND 5),
    comment TEXT,
    is_high_staff INTEGER DEFAULT 0,
    timestamp BIGINT
);

CREATE TABLE IF NOT EXISTS staff_rests (
    id BIGSERIAL PRIMARY KEY,
    source_key TEXT UNIQUE,
    user_id BIGINT NOT NULL,
    username TEXT,
    rest_type TEXT NOT NULL,
    added_by BIGINT NOT NULL,
    reason TEXT,
    date_added BIGINT NOT NULL,
    end_timestamp BIGINT
);

CREATE TABLE IF NOT EXISTS staff_strikes (
    id TEXT PRIMARY KEY,
    user_id BIGINT,
    username TEXT,
    given_by BIGINT,
    reason TEXT,
    timestamp BIGINT,
    end_timestamp BIGINT,
    active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS staff_warns (
    id TEXT PRIMARY KEY,
    user_id BIGINT,
    username TEXT,
    given_by BIGINT,
    reason TEXT,
    timestamp BIGINT,
    end_timestamp BIGINT,
    active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS vouches (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT,
    role_name TEXT,
    vouched_by BIGINT,
    supervisor_id BIGINT,
    timestamp BIGINT,
    next_vouch_timestamp BIGINT,
    notified INTEGER DEFAULT 0,
    active INTEGER DEFAULT 1,
    pause_started BIGINT,
    vouch_code TEXT,
    message_id BIGINT,
    channel_id BIGINT,
    days_removed INTEGER DEFAULT 0,
    lang TEXT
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
    target TEXT,
    detail TEXT,
    timestamp BIGINT
);

CREATE TABLE IF NOT EXISTS web_forum (
    id BIGSERIAL PRIMARY KEY,
    author_id BIGINT,
    author_name TEXT,
    title TEXT,
    body TEXT,
    tag TEXT,
    status TEXT DEFAULT 'Open',
    attachments TEXT,
    created_at BIGINT,
    updated_at BIGINT
);

CREATE TABLE IF NOT EXISTS web_forum_replies (
    id BIGSERIAL PRIMARY KEY,
    post_id BIGINT,
    author_id BIGINT,
    author_name TEXT,
    body TEXT,
    created_at BIGINT
);

CREATE TABLE IF NOT EXISTS web_used_codes (
    code TEXT PRIMARY KEY,
    user_id BIGINT,
    used_at BIGINT
);

CREATE TABLE IF NOT EXISTS backup_links (
    token TEXT PRIMARY KEY,
    redirect_url TEXT NOT NULL,
    discord_id BIGINT NOT NULL,
    created_by BIGINT NOT NULL,
    active INTEGER DEFAULT 1,
    hits INTEGER DEFAULT 0,
    unique_ips INTEGER DEFAULT 0,
    last_hit BIGINT,
    leak_webhook_enabled INTEGER DEFAULT 0,
    place_id TEXT,
    job_id TEXT,
    note TEXT,
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS backup_link_access (
    id BIGSERIAL PRIMARY KEY,
    token TEXT NOT NULL,
    ip TEXT,
    user_agent TEXT,
    referer TEXT,
    created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS join_service_leaks (
    id BIGSERIAL PRIMARY KEY,
    token TEXT,
    discord_id BIGINT,
    place_id TEXT,
    job_id TEXT,
    hits INTEGER,
    unique_ips INTEGER,
    last_ip TEXT,
    reason TEXT,
    timestamp BIGINT,
    created_at BIGINT DEFAULT EXTRACT(EPOCH FROM NOW())::BIGINT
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

CREATE TABLE IF NOT EXISTS raid_backups (
    id BIGSERIAL PRIMARY KEY,
    creator_id BIGINT NOT NULL,
    creator_nick TEXT,
    link TEXT NOT NULL,
    description TEXT,
    enemies TEXT,
    tab_url TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    message_id BIGINT,
    channel_id BIGINT,
    created_at BIGINT NOT NULL,
    last_ping_at BIGINT,
    missed_pings INTEGER DEFAULT 0,
    closed_at BIGINT,
    closed_by BIGINT,
    close_reason TEXT,
    log_message_id BIGINT,
    custom_token TEXT,
    original_link TEXT,
    leak_detected_at BIGINT,
    leak_hits INTEGER,
    leak_unique_ips INTEGER,
    leak_reason TEXT,
    leak_discord_id BIGINT,
    leak_notified INTEGER DEFAULT 0,
    place_id BIGINT,
    job_id TEXT,
    payload_json TEXT,
    parse_status TEXT
);

CREATE TABLE IF NOT EXISTS backup_join_tokens (
    token TEXT PRIMARY KEY,
    backup_id BIGINT NOT NULL,
    discord_id BIGINT NOT NULL,
    roblox_nick_declared TEXT,
    created_at BIGINT NOT NULL,
    expires_at BIGINT,
    revoked INTEGER DEFAULT 0,
    click_count INTEGER DEFAULT 0,
    last_click_at BIGINT
);

CREATE TABLE IF NOT EXISTS backup_join_clicks (
    id BIGSERIAL PRIMARY KEY,
    token TEXT NOT NULL,
    backup_id BIGINT NOT NULL,
    owner_discord_id BIGINT NOT NULL,
    ip TEXT,
    user_agent TEXT,
    clicked_at BIGINT NOT NULL,
    meta_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_backup_join_clicks_token_time ON backup_join_clicks (token, clicked_at);

CREATE TABLE IF NOT EXISTS raid_backup_joins (
    id BIGSERIAL PRIMARY KEY,
    backup_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    nickname TEXT,
    queue_pos TEXT,
    line_status TEXT DEFAULT 'pending',
    joined_at BIGINT NOT NULL,
    line_set_at BIGINT,
    UNIQUE(backup_id, user_id)
);

CREATE TABLE IF NOT EXISTS backup_link_sessions (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    status TEXT NOT NULL,
    lines_done INTEGER DEFAULT 0,
    lines_required INTEGER NOT NULL,
    started_at BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    finished_at BIGINT,
    log_message_id BIGINT
);
"""


async def ensure_postgres_schema(db: PostgresDB):
    if getattr(db, "_schema_ready", False):
        return
    async with db._pool.acquire() as conn:
        for stmt in PG_SCHEMA.split(";"):
            s = stmt.strip()
            if not s:
                continue
            try:
                await conn.execute(s)
            except Exception as e:
                print(f"[schema] skip: {e}")
        for stmt in [
            "ALTER TABLE web_users ALTER COLUMN user_id TYPE BIGINT USING user_id::BIGINT",
            "ALTER TABLE web_audit ALTER COLUMN actor_id TYPE BIGINT USING actor_id::BIGINT",
            # web_users new columns for verification
            "ALTER TABLE web_users ADD COLUMN IF NOT EXISTS verify_code TEXT",
            "ALTER TABLE web_users ADD COLUMN IF NOT EXISTS verify_expires BIGINT",
            # raid_backups new columns for custom links
            "ALTER TABLE raid_backups ADD COLUMN IF NOT EXISTS place_id BIGINT",
            "ALTER TABLE raid_backups ADD COLUMN IF NOT EXISTS job_id TEXT",
            "ALTER TABLE raid_backups ADD COLUMN IF NOT EXISTS payload_json TEXT",
            "ALTER TABLE raid_backups ADD COLUMN IF NOT EXISTS parse_status TEXT",
        ]:
            try:
                await conn.execute(stmt)
            except Exception:
                pass
    db._schema_ready = True
