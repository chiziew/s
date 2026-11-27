from datetime import datetime
import os
from pathlib import Path
import time
import hashlib
import asyncio

from db_engine import (
    USE_POSTGRES,
    SQLITE_PATH,
    get_connection,
    close_db as engine_close_db,
    ensure_postgres_schema,
    open_db,
)

# Back-compat path shown in logs / backups
DB_NAME = str(SQLITE_PATH)

from typing import Any, Optional
import aiosqlite

_db: Any = None
_db_lock = asyncio.Lock()


def _row_to_dict(row: Any) -> Optional[dict]:
    """Convert a database row to a dictionary."""
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    try:
        return dict(row)
    except Exception:
        pass
    try:
        return {k: row[k] for k in row.keys()}
    except Exception:
        return row


async def get_db() -> Any:
    """Persistent DB connection — SQLite file or shared PostgreSQL (DATABASE_URL)."""
    global _db
    if _db is None:
        _db = await open_db()
        if USE_POSTGRES:
            await ensure_postgres_schema(_db)
    return _db


async def close_db() -> None:
    global _db
    await engine_close_db()
    _db = None


class _DBCtx:
    """Async context: acquires lock, yields persistent connection."""
    def __init__(self) -> None:
        self.db: Any = None

    async def __aenter__(self) -> Any:
        await _db_lock.acquire()
        self.db = await get_db()
        return self.db

    async def __aexit__(self, *exc: Any) -> bool:
        _db_lock.release()
        return False


def db_conn() -> _DBCtx:
    return _DBCtx()



async def _ensure_indexes(db: Any) -> None:
    indexes = [
        "CREATE INDEX IF NOT EXISTS idx_inactive_user ON inactive(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_inactive_end ON inactive(end_timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_vouches_user_active ON vouches(user_id, active)",
        "CREATE INDEX IF NOT EXISTS idx_vouches_active_next ON vouches(active, next_vouch_timestamp, notified)",
        "CREATE INDEX IF NOT EXISTS idx_vouches_code ON vouches(vouch_code)",
        "CREATE INDEX IF NOT EXISTS idx_warns_user ON staff_warns(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_warns_end ON staff_warns(end_timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_strikes_user ON staff_strikes(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_strikes_end ON staff_strikes(end_timestamp)",
    ]
    for sql in indexes:
        try:
            await db.execute(sql)
        except Exception:
            pass
    await db.commit()

async def init_db() -> None:
    await ensure_raid_backup_tables()
    await ensure_roblox_links_table()
    db_exists = os.path.exists(DB_NAME)

    async with db_conn() as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS inactive (
                user_id INTEGER,
                username TEXT,
                type TEXT,
                added_by INTEGER,
                reason TEXT,
                date_added INTEGER,
                end_timestamp INTEGER,
                PRIMARY KEY (user_id, type)
            )
        """)

        # Column migrate: SQLite via PRAGMA; Postgres via IF NOT EXISTS
        try:
            if USE_POSTGRES:
                await db.execute(
                    "ALTER TABLE inactive ADD COLUMN IF NOT EXISTS end_timestamp BIGINT"
                )
            else:
                async with db.execute("PRAGMA table_info(inactive)") as cursor:
                    columns = await cursor.fetchall()
                    column_names = [col[1] for col in columns]
                if "end_timestamp" not in column_names:
                    await db.execute("ALTER TABLE inactive ADD COLUMN end_timestamp INTEGER")
                    print("✅ Added 'end_timestamp' column to existing table")
        except Exception:
            pass

        await db.commit()

    # Rating tables kept for future migration — not used in this update
    await init_ratings_table()
    await init_strikes_table()
    await init_vouches_table()
    await init_rests_table()

    # Sync all sequences for PostgreSQL to prevent UniqueViolationError
    await sync_all_sequences()

    db = await get_db()
    await _ensure_indexes(db)

    abs_path = os.path.abspath(DB_NAME)
    vouch_count = 0
    try:
        async with db_conn() as db:
            async with db.execute("SELECT COUNT(*) FROM vouches") as cur:
                row = await cur.fetchone()
                vouch_count = row[0] if row else 0
    except Exception:
        pass
    if not db_exists:
        print(f"✅ Database created → {abs_path}")
    else:
        print(f"✅ Database connected → {abs_path}")
    print(f"ℹ️  Vouches in DB: {vouch_count}")


async def sync_vouches_sequence() -> None:
    """Synchronize PostgreSQL sequence for vouches.id to prevent UniqueViolationError.
    Call after database restore or on startup if sequence might be out of sync.
    """
    if not USE_POSTGRES:
        return
    try:
        async with db_conn() as db:
            await db.execute(
                "SELECT setval('vouches_id_seq', COALESCE((SELECT MAX(id) FROM vouches), 1), true)"
            )
            await db.commit()
            print("✅ Vouches sequence synchronized")
    except Exception as e:
        print(f"⚠️ Failed to sync vouches sequence: {e}")


async def sync_all_sequences() -> None:
    """Synchronize all PostgreSQL sequences for tables with BIGSERIAL PRIMARY KEY.
    Call after database restore or on startup if sequences might be out of sync.
    """
    if not USE_POSTGRES:
        return
    try:
        async with db_conn() as db:
            # Tables with BIGSERIAL PRIMARY KEY
            sequences = [
                ("staff_demotes", "staff_demotes_id_seq"),
                ("staff_ratings", "staff_ratings_id_seq"),
                ("staff_rests", "staff_rests_id_seq"),
                ("vouches", "vouches_id_seq"),
                ("web_audit", "web_audit_id_seq"),
            ]
            for table, seq in sequences:
                try:
                    await db.execute(
                        f"SELECT setval('{seq}', COALESCE((SELECT MAX(id) FROM {table}), 1), true)"
                    )
                except Exception as e:
                    print(f"⚠️ Failed to sync {table} sequence: {e}")
            await db.commit()
            print("✅ All PostgreSQL sequences synchronized")
    except Exception as e:
        print(f"⚠️ Failed to sync sequences: {e}")


# ─── Inactive ───────────────────────────────────────────────

async def add_inactive(
    user_id: int,
    username: str,
    inactive_type: str,
    added_by: int,
    reason: str,
    end_timestamp: Optional[int] = None,
) -> None:
    timestamp = int(time.time())
    async with db_conn() as db:
        if USE_POSTGRES:
            await db.execute(
                "INSERT INTO inactive (user_id, username, type, added_by, reason, date_added, end_timestamp) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (user_id, type) DO UPDATE SET username=EXCLUDED.username, added_by=EXCLUDED.added_by, "
                "reason=EXCLUDED.reason, date_added=EXCLUDED.date_added, end_timestamp=EXCLUDED.end_timestamp",
                (user_id, username, inactive_type, added_by, reason, timestamp, end_timestamp),
            )
        else:
            await db.execute(
                "INSERT OR REPLACE INTO inactive (user_id, username, type, added_by, reason, date_added, end_timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, username, inactive_type, added_by, reason, timestamp, end_timestamp),
            )
        await db.commit()
    # Persist full rest history (Vacation / Non Active) for staff profile
    try:
        await add_rest_history(user_id, username, inactive_type, added_by, reason, end_timestamp)
    except Exception as e:
        print(f"⚠️ add_rest_history failed: {e}")


async def init_rests_table() -> None:
    async with db_conn() as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS staff_rests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_key TEXT UNIQUE,
                user_id INTEGER NOT NULL,
                username TEXT,
                rest_type TEXT NOT NULL,
                added_by INTEGER NOT NULL,
                reason TEXT,
                date_added INTEGER NOT NULL,
                end_timestamp INTEGER
            )
        """)
        # Preserve the currently active legacy record when this table is first
        # introduced. Future records are inserted separately on every command.
        try:
            if USE_POSTGRES:
                await db.execute("""
                    INSERT INTO staff_rests
                        (source_key, user_id, username, rest_type, added_by, reason, date_added, end_timestamp)
                    SELECT
                        'legacy:' || user_id || ':' || type || ':' || date_added,
                        user_id, username, type, added_by, reason, date_added, end_timestamp
                    FROM inactive
                    ON CONFLICT (source_key) DO NOTHING
                """)
            else:
                await db.execute("""
                    INSERT OR IGNORE INTO staff_rests
                        (source_key, user_id, username, rest_type, added_by, reason, date_added, end_timestamp)
                    SELECT
                        'legacy:' || user_id || ':' || type || ':' || date_added,
                        user_id, username, type, added_by, reason, date_added, end_timestamp
                    FROM inactive
                """)
        except Exception as e:
            print("staff_rests legacy migrate:", e)
        await db.commit()


async def add_rest_history(
    user_id: int,
    username: str,
    rest_type: str,
    added_by: int,
    reason: str,
    end_timestamp: Optional[int] = None,
) -> None:
    timestamp = int(time.time())
    source_key = f"{user_id}:{rest_type}:{timestamp}"
    async with db_conn() as db:
        await db.execute(
            """
            INSERT INTO staff_rests
                (source_key, user_id, username, rest_type, added_by, reason, date_added, end_timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (source_key, user_id, username, rest_type, added_by, reason, timestamp, end_timestamp),
        )
        await db.commit()


async def get_rest_history(user_id: int) -> list:
    async with db_conn() as db:
        async with db.execute(
            "SELECT * FROM staff_rests WHERE user_id = ? ORDER BY date_added DESC",
            (user_id,),
        ) as cursor:
            return await cursor.fetchall()


async def remove_inactive_by_type(user_id: int, inactive_type: str) -> None:
    async with db_conn() as db:
        await db.execute("DELETE FROM inactive WHERE user_id = ? AND type = ?", (user_id, inactive_type))
        await db.commit()


async def remove_inactive(user_id: int) -> None:
    async with db_conn() as db:
        await db.execute("DELETE FROM inactive WHERE user_id = ?", (user_id,))
        await db.commit()


async def remove_inactive_by_id(user_id: int, inactive_type: Optional[str] = None) -> None:
    async with db_conn() as db:
        if inactive_type:
            await db.execute("DELETE FROM inactive WHERE user_id = ? AND type = ?", (user_id, inactive_type))
        else:
            await db.execute("DELETE FROM inactive WHERE user_id = ?", (user_id,))
        await db.commit()


async def get_all_inactive() -> list:
    async with db_conn() as db:
        async with db.execute("SELECT * FROM inactive ORDER BY date_added DESC") as cursor:
            return await cursor.fetchall()


async def get_expired_inactive() -> list:
    current_timestamp = int(time.time())
    async with db_conn() as db:
        async with db.execute(
            "SELECT * FROM inactive WHERE end_timestamp IS NOT NULL AND end_timestamp <= ?",
            (current_timestamp,),
        ) as cursor:
            return await cursor.fetchall()


async def is_user_inactive(user_id: int, inactive_type: Optional[str] = None) -> bool:
    async with db_conn() as db:
        if inactive_type:
            async with db.execute(
                "SELECT 1 FROM inactive WHERE user_id = ? AND type = ?", (user_id, inactive_type)
            ) as cursor:
                return await cursor.fetchone() is not None
        async with db.execute("SELECT 1 FROM inactive WHERE user_id = ?", (user_id,)) as cursor:
            return await cursor.fetchone() is not None


# ─── Ratings (kept for migration, not actively used this update) ─

async def init_ratings_table() -> None:
    async with db_conn() as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS staff_ratings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                staff_id INTEGER,
                rater_id INTEGER,
                stars INTEGER CHECK (stars BETWEEN 1 AND 5),
                comment TEXT,
                is_high_staff INTEGER DEFAULT 0,
                timestamp INTEGER
            )
        """)
        await db.commit()


async def add_rating(
    staff_id: int,
    rater_id: int,
    stars: int,
    comment: str,
    is_high_staff: int,
) -> None:
    timestamp = int(time.time())
    async with db_conn() as db:
        await db.execute(
            "INSERT INTO staff_ratings (staff_id, rater_id, stars, comment, is_high_staff, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
            (staff_id, rater_id, stars, comment, is_high_staff, timestamp),
        )
        await db.commit()


async def get_staff_rating_stats(staff_id: int) -> tuple:
    async with db_conn() as db:
        async with db.execute("""
            SELECT
                AVG(stars) as avg_stars,
                COUNT(*) as total_ratings,
                SUM(CASE WHEN is_high_staff = 1 THEN 1 ELSE 0 END) as high_staff_count,
                SUM(CASE WHEN is_high_staff = 0 THEN 1 ELSE 0 END) as member_count
            FROM staff_ratings WHERE staff_id = ?
        """, (staff_id,)) as cursor:
            main_stats = await cursor.fetchone()

        async with db.execute("""
            SELECT MAX(AVG(stars)), MIN(AVG(stars))
            FROM staff_ratings
            WHERE staff_id = ?
            GROUP BY staff_id
        """, (staff_id,)) as cursor:
            best_worst = await cursor.fetchone()

        week_ago = int(time.time()) - 7 * 24 * 60 * 60
        async with db.execute("""
            SELECT AVG(stars)
            FROM staff_ratings WHERE staff_id = ? AND timestamp >= ?
        """, (staff_id, week_ago)) as cursor:
            week_avg = await cursor.fetchone()

        return main_stats, best_worst, week_avg


# ─── Strikes ────────────────────────────────────────────────

def generate_warn_id() -> str:
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    short_hash = hashlib.md5(timestamp.encode()).hexdigest()[:7]
    return f"W_{timestamp[:8]}_{short_hash}"


def generate_strike_id() -> str:
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    short_hash = hashlib.md5((timestamp + "s").encode()).hexdigest()[:7]
    return f"S_{timestamp[:8]}_{short_hash}"


def generate_vouch_id() -> str:
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    short_hash = hashlib.md5((timestamp + "v" + str(time.time())).encode()).hexdigest()[:7]
    return f"V_{timestamp[:8]}_{short_hash}"


async def init_strikes_table() -> None:
    async with db_conn() as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS staff_warns (
                id TEXT PRIMARY KEY,
                user_id INTEGER,
                username TEXT,
                given_by INTEGER,
                reason TEXT,
                timestamp INTEGER,
                end_timestamp INTEGER,
                active INTEGER DEFAULT 1
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS staff_strikes (
                id TEXT PRIMARY KEY,
                user_id INTEGER,
                username TEXT,
                given_by INTEGER,
                reason TEXT,
                timestamp INTEGER,
                end_timestamp INTEGER,
                active INTEGER DEFAULT 1
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS staff_demotes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                demoted_by INTEGER NOT NULL,
                reason TEXT NOT NULL,
                from_role TEXT,
                to_role TEXT,
                timestamp INTEGER NOT NULL
            )
        """)
        for table in ("staff_warns", "staff_strikes"):
            async with db.execute(f"PRAGMA table_info({table})") as cursor:
                columns = await cursor.fetchall()
            if "active" not in [col[1] for col in columns]:
                await db.execute(
                    f"ALTER TABLE {table} ADD COLUMN active INTEGER DEFAULT 1"
                )
        await db.commit()


async def add_warn(
    user_id: int,
    username: str,
    given_by: int,
    reason: str,
    end_timestamp: int,
) -> str:
    warn_id = generate_warn_id()
    async with db_conn() as db:
        await db.execute(
            "INSERT INTO staff_warns (id, user_id, username, given_by, reason, timestamp, end_timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (warn_id, user_id, username, given_by, reason, int(time.time()), end_timestamp),
        )
        await db.commit()
    return warn_id


async def add_strike(
    user_id: int,
    username: str,
    given_by: int,
    reason: str,
    end_timestamp: int,
) -> str:
    strike_id = generate_strike_id()
    async with db_conn() as db:
        await db.execute(
            "INSERT INTO staff_strikes (id, user_id, username, given_by, reason, timestamp, end_timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (strike_id, user_id, username, given_by, reason, int(time.time()), end_timestamp),
        )
        await db.commit()
    return strike_id


async def get_active_warns(user_id: int) -> list:
    now = int(time.time())
    async with db_conn() as db:
        async with db.execute(
            "SELECT * FROM staff_warns WHERE user_id = ? AND active = 1 AND end_timestamp > ? ORDER BY timestamp DESC",
            (user_id, now),
        ) as cursor:
            return await cursor.fetchall()


async def get_active_strikes(user_id: int) -> list:
    now = int(time.time())
    async with db_conn() as db:
        async with db.execute(
            "SELECT * FROM staff_strikes WHERE user_id = ? AND active = 1 AND end_timestamp > ? ORDER BY timestamp DESC",
            (user_id, now),
        ) as cursor:
            return await cursor.fetchall()


async def remove_warn(warn_id: str) -> Optional[int]:
    async with db_conn() as db:
        async with db.execute("SELECT user_id FROM staff_warns WHERE id = ?", (warn_id,)) as cursor:
            row = await cursor.fetchone()
        await db.execute("DELETE FROM staff_warns WHERE id = ?", (warn_id,))
        await db.commit()
    return row[0] if row else None


async def remove_strike(strike_id: str) -> Optional[int]:
    async with db_conn() as db:
        async with db.execute("SELECT user_id FROM staff_strikes WHERE id = ?", (strike_id,)) as cursor:
            row = await cursor.fetchone()
        await db.execute("DELETE FROM staff_strikes WHERE id = ?", (strike_id,))
        await db.commit()
    return row[0] if row else None


async def clear_expired_warns() -> None:
    now = int(time.time())
    async with db_conn() as db:
        await db.execute("UPDATE staff_warns SET active = 0 WHERE active = 1 AND end_timestamp <= ?", (now,))
        await db.commit()


async def get_and_clear_expired_warns() -> list:
    now = int(time.time())
    async with db_conn() as db:
        async with db.execute(
            "SELECT DISTINCT user_id FROM staff_warns WHERE active = 1 AND end_timestamp <= ?", (now,)
        ) as cursor:
            rows = await cursor.fetchall()
        await db.execute(
            "UPDATE staff_warns SET active = 0 WHERE active = 1 AND end_timestamp <= ?",
            (now,),
        )
        await db.commit()
    return [r[0] for r in rows]


async def clear_expired_strikes():
    now = int(time.time())
    async with db_conn() as db:
        await db.execute("UPDATE staff_strikes SET active = 0 WHERE active = 1 AND end_timestamp <= ?", (now,))
        await db.commit()


async def get_and_clear_expired_strikes():
    now = int(time.time())
    async with db_conn() as db:
        async with db.execute(
            "SELECT DISTINCT user_id FROM staff_strikes WHERE active = 1 AND end_timestamp <= ?", (now,)
        ) as cursor:
            rows = await cursor.fetchall()
        await db.execute(
            "UPDATE staff_strikes SET active = 0 WHERE active = 1 AND end_timestamp <= ?",
            (now,),
        )
        await db.commit()
    return [r[0] for r in rows]


async def remove_all_strikes(user_id: int):
    async with db_conn() as db:
        await db.execute("UPDATE staff_strikes SET active = 0 WHERE user_id = ?", (user_id,))
        await db.commit()


async def remove_all_warns(user_id: int):
    async with db_conn() as db:
        await db.execute("UPDATE staff_warns SET active = 0 WHERE user_id = ?", (user_id,))
        await db.commit()


async def get_warn_history(user_id: int):
    async with db_conn() as db:
        async with db.execute(
            "SELECT * FROM staff_warns WHERE user_id = ? ORDER BY timestamp DESC",
            (user_id,),
        ) as cursor:
            return await cursor.fetchall()


async def get_strike_history(user_id: int):
    async with db_conn() as db:
        async with db.execute(
            "SELECT * FROM staff_strikes WHERE user_id = ? ORDER BY timestamp DESC",
            (user_id,),
        ) as cursor:
            return await cursor.fetchall()


async def add_demote(
    user_id: int,
    username: str,
    demoted_by: int,
    reason: str,
    from_role: str = None,
    to_role: str = None,
):
    async with db_conn() as db:
        cursor = await db.execute(
            """
            INSERT INTO staff_demotes
                (user_id, username, demoted_by, reason, from_role, to_role, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, username, demoted_by, reason, from_role, to_role, int(time.time())),
        )
        await db.commit()
        return cursor.lastrowid


async def get_demote_history(user_id: int) -> list:
    async with db_conn() as db:
        async with db.execute(
            "SELECT * FROM staff_demotes WHERE user_id = ? ORDER BY timestamp DESC",
            (user_id,),
        ) as cursor:
            return await cursor.fetchall()


# ─── Vouches ────────────────────────────────────────────────

async def init_vouches_table() -> None:
    async with db_conn() as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS vouches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                role_name TEXT,
                vouched_by INTEGER,
                supervisor_id INTEGER,
                timestamp INTEGER,
                next_vouch_timestamp INTEGER,
                notified INTEGER DEFAULT 0,
                active INTEGER DEFAULT 1,
                pause_started INTEGER,
                message_id INTEGER,
                channel_id INTEGER,
                days_removed INTEGER DEFAULT 0
            )
        """)

        if USE_POSTGRES:
            async with db.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'vouches'"
            ) as cursor:
                columns = await cursor.fetchall()
            column_names = []
            for col in columns:
                if isinstance(col, dict):
                    column_names.append(col.get("column_name") or col.get("COLUMN_NAME") or list(col.values())[0])
                else:
                    column_names.append(col[0] if not isinstance(col, str) else col)
            column_names = [str(c).lower() for c in column_names]
            for col, ddl, label in [
                ("notified", "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS notified INTEGER DEFAULT 0", "notified"),
                ("active", "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS active INTEGER DEFAULT 1", "active"),
                ("pause_started", "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS pause_started BIGINT", "pause_started"),
                ("message_id", "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS message_id BIGINT", "message_id"),
                ("channel_id", "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS channel_id BIGINT", "channel_id"),
                ("days_removed", "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS days_removed INTEGER DEFAULT 0", "days_removed"),
                ("vouch_code", "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS vouch_code TEXT", "vouch_code"),
                ("lang", "ALTER TABLE vouches ADD COLUMN IF NOT EXISTS lang TEXT", "lang"),
            ]:
                if col not in column_names:
                    await db.execute(ddl)
                    print(f"✅ Added '{label}' column to vouches table")
        else:
            async with db.execute("PRAGMA table_info(vouches)") as cursor:
                columns = await cursor.fetchall()
                column_names = [col[1] for col in columns]

            for col, ddl, label in [
                ("notified", "ALTER TABLE vouches ADD COLUMN notified INTEGER DEFAULT 0", "notified"),
                ("active", "ALTER TABLE vouches ADD COLUMN active INTEGER DEFAULT 1", "active"),
                ("pause_started", "ALTER TABLE vouches ADD COLUMN pause_started INTEGER", "pause_started"),
                ("message_id", "ALTER TABLE vouches ADD COLUMN message_id INTEGER", "message_id"),
                ("channel_id", "ALTER TABLE vouches ADD COLUMN channel_id INTEGER", "channel_id"),
                ("days_removed", "ALTER TABLE vouches ADD COLUMN days_removed INTEGER DEFAULT 0", "days_removed"),
                ("vouch_code", "ALTER TABLE vouches ADD COLUMN vouch_code TEXT", "vouch_code"),
                ("lang", "ALTER TABLE vouches ADD COLUMN lang TEXT", "lang"),
            ]:
                if col not in column_names:
                    await db.execute(ddl)
                    print(f"✅ Added '{label}' column to vouches table")

        await db.commit()

    await migrate_promotion_durations()
    await assign_missing_vouch_codes()


async def add_vouch(
    user_id: int,
    role_name: str,
    vouched_by: int,
    supervisor_id: int,
    next_vouch_timestamp: Optional[int] = None,
    message_id: Optional[int] = None,
    channel_id: Optional[int] = None,
    lang: Optional[str] = None,
    days_removed: int = 0,
) -> str:
    """Insert vouch and return public vouch_code (V_YYYYMMDD_hash)."""
    timestamp = int(time.time())
    lang_val = None
    if lang:
        lang_val = str(lang).strip().upper()
        if lang_val not in ("RU", "ENG"):
            lang_val = None
    days_removed = max(0, int(days_removed or 0))

    async def _do_insert(db, vouch_code: str) -> str:
        # ensure vouch_code uniqueness
        code = vouch_code
        for _ in range(5):
            async with db.execute("SELECT 1 FROM vouches WHERE vouch_code = ?", (code,)) as c:
                if await c.fetchone() is None:
                    break
            code = generate_vouch_id()

        if USE_POSTGRES:
            async with db.execute(
                "INSERT INTO vouches (user_id, role_name, vouched_by, supervisor_id, timestamp, next_vouch_timestamp, notified, active, message_id, channel_id, days_removed, vouch_code, lang) VALUES (?, ?, ?, ?, ?, ?, 0, 1, ?, ?, ?, ?, ?) RETURNING id",
                (user_id, role_name, vouched_by, supervisor_id, timestamp, next_vouch_timestamp, message_id, channel_id, days_removed, code, lang_val),
            ) as cursor:
                row = await cursor.fetchone()
                if row:
                    new_id = row[0] if not isinstance(row, dict) else row.get('id')
                    # Sync sequence after successful insert
                    await db.execute(
                        "SELECT setval('vouches_id_seq', (SELECT MAX(id) FROM vouches), true)"
                    )
        else:
            await db.execute(
                "INSERT INTO vouches (user_id, role_name, vouched_by, supervisor_id, timestamp, next_vouch_timestamp, notified, active, message_id, channel_id, days_removed, vouch_code, lang) VALUES (?, ?, ?, ?, ?, ?, 0, 1, ?, ?, ?, ?, ?)",
                (user_id, role_name, vouched_by, supervisor_id, timestamp, next_vouch_timestamp, message_id, channel_id, days_removed, code, lang_val),
            )
        await db.commit()
        return code

    # Retry on UniqueViolationError (sequence out of sync) — Neon/branching safe
    vouch_code = generate_vouch_id()
    for attempt in range(3):
        try:
            async with db_conn() as db:
                return await _do_insert(db, vouch_code)
        except Exception as e:
            # asyncpg raises UniqueViolationError with sqlstate '23505'
            sqlstate = getattr(e, 'sqlstate', None) or getattr(getattr(e, '__cause__', None), 'sqlstate', None)
            if sqlstate == '23505' and 'vouches_pkey' in str(e):
                print(f"⚠️ UniqueViolation on vouches_pkey (attempt {attempt + 1}/3), syncing sequence...")
                try:
                    async with db_conn() as db:
                        await db.execute(
                            "SELECT setval('vouches_id_seq', (SELECT MAX(id) FROM vouches), true)"
                        )
                        await db.commit()
                except Exception as sync_e:
                    print(f"⚠️ Sequence sync failed: {sync_e}")
                continue
            raise
    # Final attempt without catch
    async with db_conn() as db:
        return await _do_insert(db, vouch_code)


async def set_vouch_lang(vouch_ref: Union[int, str], lang: str) -> None:
    """Persist RU/ENG on a vouch row (by id or vouch_code)."""
    if not lang:
        return
    lang_val = str(lang).strip().upper()
    if lang_val not in ("RU", "ENG"):
        return
    async with db_conn() as db:
        if isinstance(vouch_ref, int) or (isinstance(vouch_ref, str) and vouch_ref.isdigit()):
            await db.execute("UPDATE vouches SET lang = ? WHERE id = ?", (lang_val, int(vouch_ref)))
        else:
            await db.execute("UPDATE vouches SET lang = ? WHERE vouch_code = ?", (lang_val, str(vouch_ref)))
        await db.commit()


async def has_active_vouch_for_role(user_id: int, role_name: str) -> bool:
    """True if there is an active vouch for this exact role (no demote since)."""
    async with db_conn() as db:
        async with db.execute(
            "SELECT 1 FROM vouches WHERE user_id = ? AND role_name = ? AND active = 1 LIMIT 1",
            (user_id, role_name),
        ) as cursor:
            return await cursor.fetchone() is not None


async def get_last_active_vouch(user_id: int) -> Optional[dict]:
    async with db_conn() as db:
        try:
            import aiosqlite
            if not USE_POSTGRES:
                db.row_factory = aiosqlite.Row
        except Exception:
            pass
        async with db.execute(
            "SELECT * FROM vouches WHERE user_id = ? AND active = 1 ORDER BY timestamp DESC LIMIT 1",
            (user_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return _row_to_dict(row) if row else None


async def get_last_vouch(user_id: int) -> Optional[dict]:
    async with db_conn() as db:
        async with db.execute(
            "SELECT * FROM vouches WHERE user_id = ? ORDER BY timestamp DESC LIMIT 1",
            (user_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return _row_to_dict(row) if row else None


async def get_vouch_history(user_id: int) -> list:
    async with db_conn() as db:
        async with db.execute(
            "SELECT * FROM vouches WHERE user_id = ? ORDER BY timestamp DESC",
            (user_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(row) for row in rows] if rows else []


async def get_due_vouches() -> list:
    now = int(time.time())
    async with db_conn() as db:
        async with db.execute(
            "SELECT * FROM vouches WHERE next_vouch_timestamp IS NOT NULL AND next_vouch_timestamp <= ? AND notified = 0 AND active = 1 AND pause_started IS NULL",
            (now,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(row) for row in rows] if rows else []


async def mark_vouch_notified(vouch_id: int) -> None:
    async with db_conn() as db:
        await db.execute("UPDATE vouches SET notified = 1 WHERE id = ?", (vouch_id,))
        await db.commit()


async def deactivate_vouches(user_id: int) -> None:
    """Mark all active vouches for user as inactive (called on demote)."""
    async with db_conn() as db:
        await db.execute("UPDATE vouches SET active = 0 WHERE user_id = ? AND active = 1", (user_id,))
        await db.commit()


async def deactivate_vouches_above_role(user_id: int, role_names_to_keep: List[str]) -> None:
    """Deactivate vouches whose role is not in the keep list (partial demote)."""
    if not role_names_to_keep:
        await deactivate_vouches(user_id)
        return
    placeholders = ",".join("?" * len(role_names_to_keep))
    async with db_conn() as db:
        await db.execute(
            f"UPDATE vouches SET active = 0 WHERE user_id = ? AND active = 1 AND role_name NOT IN ({placeholders})",
            (user_id, *role_names_to_keep),
        )
        await db.commit()


async def pause_vouch_timers(user_id: int) -> None:
    """Pause promotion countdown while user is on vacation."""
    now = int(time.time())
    async with db_conn() as db:
        await db.execute(
            "UPDATE vouches SET pause_started = ? WHERE user_id = ? AND active = 1 AND pause_started IS NULL",
            (now, user_id),
        )
        await db.commit()


async def resume_vouch_timers(user_id: int) -> None:
    """Resume promotion countdown: extend next_vouch by time spent paused."""
    now = int(time.time())
    async with db_conn() as db:
        async with db.execute(
            "SELECT id, next_vouch_timestamp, pause_started FROM vouches WHERE user_id = ? AND active = 1 AND pause_started IS NOT NULL",
            (user_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        for vouch_id, next_ts, pause_started in rows:
            if next_ts is not None and pause_started is not None:
                new_next = next_ts + (now - pause_started)
                await db.execute(
                    "UPDATE vouches SET next_vouch_timestamp = ?, pause_started = NULL WHERE id = ?",
                    (new_next, vouch_id),
                )
            else:
                await db.execute(
                    "UPDATE vouches SET pause_started = NULL WHERE id = ?",
                    (vouch_id,),
                )
        await db.commit()


async def set_vouch_message(vouch_ref: Union[int, str], message_id: int, channel_id: int) -> None:
    """vouch_ref: internal int id or public vouch_code string."""
    async with db_conn() as db:
        ref = str(vouch_ref)
        if ref.isdigit():
            await db.execute(
                "UPDATE vouches SET message_id = ?, channel_id = ? WHERE id = ?",
                (message_id, channel_id, int(ref)),
            )
        else:
            await db.execute(
                "UPDATE vouches SET message_id = ?, channel_id = ? WHERE vouch_code = ?",
                (message_id, channel_id, ref),
            )
        await db.commit()


async def get_vouch_by_id(vouch_id: Union[int, str]) -> Optional[dict]:
    """Lookup by public vouch_code (V_...) or legacy integer id."""
    async with db_conn() as db:
        try:
            import aiosqlite
            if not USE_POSTGRES:
                db.row_factory = aiosqlite.Row
        except Exception:
            pass
        code = str(vouch_id).strip()
        async with db.execute("SELECT * FROM vouches WHERE vouch_code = ?", (code,)) as cursor:
            row = await cursor.fetchone()
            if row:
                return _row_to_dict(row) if row else None
        if code.isdigit():
            async with db.execute("SELECT * FROM vouches WHERE id = ?", (int(code),)) as cursor:
                row = await cursor.fetchone()
                return _row_to_dict(row) if row else None
        return None


async def get_all_active_vouches() -> List[dict]:
    async with db_conn() as db:
        try:
            import aiosqlite
            if not USE_POSTGRES:
                db.row_factory = aiosqlite.Row
        except Exception:
            pass
        async with db.execute("SELECT * FROM vouches WHERE active = 1") as cursor:
            rows = await cursor.fetchall()
            return [_row_to_dict(r) for r in rows]


async def update_vouch_next_timestamp(vouch_ref: Union[int, str], next_ts: int, days_removed_add: int = 0) -> None:
    """Update next_vouch_timestamp by internal id or public vouch_code.
    Resets notified=0 so supervisor reminder fires at the new time.
    """
    ref = str(vouch_ref).strip()
    async with db_conn() as db:
        if ref.isdigit():
            where = "id = ?"
            param = int(ref)
        else:
            where = "vouch_code = ?"
            param = ref
        if days_removed_add:
            await db.execute(
                f"UPDATE vouches SET next_vouch_timestamp = ?, days_removed = COALESCE(days_removed, 0) + ?, notified = 0 WHERE {where}",
                (next_ts, days_removed_add, param),
            )
        else:
            await db.execute(
                f"UPDATE vouches SET next_vouch_timestamp = ?, notified = 0 WHERE {where}",
                (next_ts, param),
            )
        await db.commit()


async def update_vouch_supervisor(vouch_ref: Union[int, str], supervisor_id: int) -> None:
    """Set supervisor_id on vouch by id or vouch_code."""
    ref = str(vouch_ref).strip()
    async with db_conn() as db:
        if ref.isdigit():
            await db.execute(
                "UPDATE vouches SET supervisor_id = ? WHERE id = ?",
                (int(supervisor_id), int(ref)),
            )
        else:
            await db.execute(
                "UPDATE vouches SET supervisor_id = ? WHERE vouch_code = ?",
                (int(supervisor_id), ref),
            )
        await db.commit()


async def ensure_vouch_day_credits_table() -> None:
    async with db_conn() as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS vouch_day_credits (
                user_id INTEGER PRIMARY KEY,
                days INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await db.commit()


async def get_vouch_day_credit(user_id: int) -> int:
    """Pending day removals to apply on the next vouch."""
    await ensure_vouch_day_credits_table()
    async with db_conn() as db:
        async with db.execute(
            "SELECT days FROM vouch_day_credits WHERE user_id = ?",
            (int(user_id),),
        ) as cur:
            row = await cur.fetchone()
    if not row:
        return 0
    try:
        if isinstance(row, dict):
            return max(0, int(row.get("days") or 0))
        return max(0, int(row[0]))
    except Exception:
        return 0


async def add_vouch_day_credit(user_id: int, days: int) -> int:
    """Add overflow days; returns new balance."""
    if days <= 0:
        return await get_vouch_day_credit(user_id)
    cur = await get_vouch_day_credit(user_id)
    await set_vouch_day_credit(user_id, cur + int(days))
    return await get_vouch_day_credit(user_id)


async def set_vouch_day_credit(user_id: int, days: int) -> None:
    await ensure_vouch_day_credits_table()
    days = max(0, int(days))
    async with db_conn() as db:
        if days <= 0:
            await db.execute("DELETE FROM vouch_day_credits WHERE user_id = ?", (int(user_id),))
        else:
            async with db.execute(
                "SELECT 1 FROM vouch_day_credits WHERE user_id = ?",
                (int(user_id),),
            ) as cur:
                exists = await cur.fetchone()
            if exists:
                await db.execute(
                    "UPDATE vouch_day_credits SET days = ? WHERE user_id = ?",
                    (days, int(user_id)),
                )
            else:
                await db.execute(
                    "INSERT INTO vouch_day_credits (user_id, days) VALUES (?, ?)",
                    (int(user_id), days),
                )
        await db.commit()


async def deactivate_vouch_by_id(vouch_id: int) -> None:
    async with db_conn() as db:
        await db.execute("UPDATE vouches SET active = 0 WHERE id = ?", (vouch_id,))
        await db.commit()


async def migrate_promotion_durations() -> None:
    """Recalculate next_vouch for active timed roles under current PROMOTION_RULES.

    Keeps the original vouch start timestamp; only changes the target end date
    to start + new duration (elapsed time is preserved implicitly).
    """
    try:
        from utils.staff_roles import (
            PROMOTION_RULES,
            display_to_role_key,
            add_months_days,
            format_duration_text,
        )
        from datetime import datetime
    except Exception as e:
        print(f"⚠️ Promotion migration skipped: {e}")
        return

    now = int(time.time())
    async with db_conn() as db:
        async with db.execute(
            "SELECT id, role_name, timestamp, next_vouch_timestamp, pause_started FROM vouches WHERE active = 1 AND next_vouch_timestamp IS NOT NULL"
        ) as cursor:
            rows = await cursor.fetchall()

        updated = 0
        for row in rows:
            if hasattr(row, "keys"):
                vouch_id = row["id"]
                role_name = row["role_name"]
                ts = row["timestamp"]
                next_ts = row["next_vouch_timestamp"]
                pause_started = row["pause_started"]
            else:
                vouch_id, role_name, ts, next_ts, pause_started = row

            key = display_to_role_key(role_name)
            if not key:
                continue
            rule = PROMOTION_RULES.get(key)
            if not rule:
                continue
            if not ts:
                continue

            start = datetime.fromtimestamp(ts)
            full_end = add_months_days(start, rule["months"], rule["days"], rule.get("seconds", 0))
            full_end_ts = int(full_end.timestamp())

            if pause_started:
                # remaining under new rule relative to when pause began
                elapsed = max(0, pause_started - ts)
                total = max(0, full_end_ts - ts)
                remaining = max(0, total - elapsed)
                new_next = pause_started + remaining
            else:
                # absolute new deadline from original vouch date
                new_next = full_end_ts

            # Always write the correct deadline under current rules
            if int(next_ts or 0) != int(new_next):
                await db.execute(
                    "UPDATE vouches SET next_vouch_timestamp = ?, notified = CASE WHEN ? > ? THEN 0 ELSE notified END WHERE id = ?",
                    (new_next, new_next, now, vouch_id),
                )
                updated += 1
            else:
                # still ensure notified reset if due
                pass
                try:
                    dur = format_duration_text(rule["months"], rule["days"], rule.get("seconds", 0))
                    print(
                        f"  ⏱ vouch #{vouch_id} {role_name}: "
                        f"{datetime.fromtimestamp(next_ts)} → {datetime.fromtimestamp(new_next)} ({dur})"
                    )
                except Exception:
                    pass
        await db.commit()
        if updated:
            print(f"✅ Recalculated next_vouch for {updated} active vouch(es) under new promotion rules")
        else:
            print("ℹ️  Promotion durations already up to date")

async def assign_missing_vouch_codes() -> None:
    """Give every vouch row a unique public vouch_code like strike IDs."""
    async with db_conn() as db:
        async with db.execute("SELECT id, timestamp, user_id FROM vouches WHERE vouch_code IS NULL OR vouch_code = ''") as cursor:
            rows = await cursor.fetchall()
        assigned = 0
        for row_id, ts, user_id in rows:
            base = f"{ts or int(time.time())}_{user_id}_{row_id}"
            code = f"V_{time.strftime('%Y%m%d', time.localtime(ts or time.time()))}_{hashlib.md5(base.encode()).hexdigest()[:7]}"
            # collision check
            for n in range(10):
                async with db.execute("SELECT 1 FROM vouches WHERE vouch_code = ?", (code,)) as c:
                    if await c.fetchone() is None:
                        break
                code = f"V_{time.strftime('%Y%m%d')}_{hashlib.md5((base+str(n)+str(time.time())).encode()).hexdigest()[:7]}"
            await db.execute("UPDATE vouches SET vouch_code = ? WHERE id = ?", (code, row_id))
            assigned += 1
        await db.commit()
        if assigned:
            print(f"✅ Assigned public vouch_code to {assigned} existing vouch(es)")



# ===== Backup link access sessions =====

async def ensure_backup_link_table() -> None:
    async with db_conn() as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS backup_link_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                lines_done INTEGER DEFAULT 0,
                lines_required INTEGER NOT NULL,
                started_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                finished_at INTEGER,
                log_message_id INTEGER
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_backup_link_user_status "
            "ON backup_link_sessions(user_id, status)"
        )
        await db.commit()


async def create_backup_session(
    user_id: int,
    lines_required: int,
    started_at: int,
    expires_at: int,
    log_message_id: Optional[int] = None,
) -> Optional[int]:
    async with db_conn() as db:
        await db.execute(
            "DELETE FROM backup_link_sessions WHERE user_id = ? AND status = 'pending'",
            (user_id,),
        )
        await db.execute(
            """INSERT INTO backup_link_sessions
               (user_id, status, lines_done, lines_required, started_at, expires_at, log_message_id)
               VALUES (?, 'pending', 0, ?, ?, ?, ?)""",
            (user_id, lines_required, started_at, expires_at, log_message_id),
        )
        await db.commit()
        async with db.execute(
            "SELECT id FROM backup_link_sessions WHERE user_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else None


async def get_pending_backup_session(user_id: int) -> Optional[dict]:
    async with db_conn() as db:
        async with db.execute(
            "SELECT id, user_id, status, lines_done, lines_required, started_at, expires_at, log_message_id "
            "FROM backup_link_sessions WHERE user_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            return _row_to_dict(row) if row else None


async def increment_backup_lines(session_id: int) -> int:
    async with db_conn() as db:
        await db.execute(
            "UPDATE backup_link_sessions SET lines_done = lines_done + 1 WHERE id = ?",
            (session_id,),
        )
        await db.commit()
        async with db.execute(
            "SELECT lines_done FROM backup_link_sessions WHERE id = ?",
            (session_id,),
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


async def finish_backup_session(session_id: int, status: str, finished_at: int) -> None:
    async with db_conn() as db:
        await db.execute(
            "UPDATE backup_link_sessions SET status = ?, finished_at = ? WHERE id = ?",
            (status, finished_at, session_id),
        )
        await db.commit()


async def update_backup_log_message(session_id: int, log_message_id: int) -> None:
    async with db_conn() as db:
        await db.execute(
            "UPDATE backup_link_sessions SET log_message_id = ? WHERE id = ?",
            (log_message_id, session_id),
        )
        await db.commit()


# ===== Raid backup registry =====


async def ensure_raid_backup_tables() -> None:
    async with db_conn() as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS raid_backups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                creator_id INTEGER NOT NULL,
                creator_nick TEXT,
                link TEXT NOT NULL,
                description TEXT,
                enemies TEXT,
                tab_url TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                message_id INTEGER,
                channel_id INTEGER,
                created_at INTEGER NOT NULL,
                last_ping_at INTEGER,
                missed_pings INTEGER DEFAULT 0,
                closed_at INTEGER,
                closed_by INTEGER,
                close_reason TEXT,
                log_message_id INTEGER,
                custom_token TEXT,
                original_link TEXT,
                leak_detected_at INTEGER,
                leak_hits INTEGER,
                leak_unique_ips INTEGER,
                leak_reason TEXT,
                leak_discord_id INTEGER,
                leak_notified INTEGER DEFAULT 0,
                place_id INTEGER,
                job_id TEXT,
                payload_json TEXT,
                parse_status TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS raid_backup_joins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                backup_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                nickname TEXT,
                queue_pos TEXT,
                line_status TEXT DEFAULT 'pending',
                joined_at INTEGER NOT NULL,
                line_set_at INTEGER,
                UNIQUE(backup_id, user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS backup_join_tokens (
                token TEXT PRIMARY KEY,
                backup_id INTEGER NOT NULL,
                discord_id INTEGER NOT NULL,
                roblox_nick_declared TEXT,
                created_at INTEGER NOT NULL,
                expires_at INTEGER,
                revoked INTEGER DEFAULT 0,
                click_count INTEGER DEFAULT 0,
                last_click_at INTEGER
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS backup_join_clicks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token TEXT NOT NULL,
                backup_id INTEGER NOT NULL,
                owner_discord_id INTEGER NOT NULL,
                ip TEXT,
                user_agent TEXT,
                clicked_at INTEGER NOT NULL,
                meta_json TEXT
            )
        """)
        await db.execute("CREATE INDEX IF NOT EXISTS idx_backup_join_clicks_token_time ON backup_join_clicks (token, clicked_at)")
        # migrate new columns if old table exists
        for ddl in [
            "ALTER TABLE raid_backups ADD COLUMN creator_nick TEXT",
            "ALTER TABLE raid_backups ADD COLUMN description TEXT",
            "ALTER TABLE raid_backups ADD COLUMN closed_at INTEGER",
            "ALTER TABLE raid_backups ADD COLUMN closed_by INTEGER",
            "ALTER TABLE raid_backups ADD COLUMN close_reason TEXT",
            "ALTER TABLE raid_backup_joins ADD COLUMN line_status TEXT DEFAULT 'pending'",
            "ALTER TABLE raid_backup_joins ADD COLUMN line_set_at INTEGER",
            "ALTER TABLE raid_backups ADD COLUMN log_message_id INTEGER",
            "ALTER TABLE raid_backups ADD COLUMN custom_token TEXT",
            "ALTER TABLE raid_backups ADD COLUMN original_link TEXT",
            "ALTER TABLE raid_backups ADD COLUMN leak_detected_at INTEGER",
            "ALTER TABLE raid_backups ADD COLUMN leak_hits INTEGER",
            "ALTER TABLE raid_backups ADD COLUMN leak_unique_ips INTEGER",
            "ALTER TABLE raid_backups ADD COLUMN leak_reason TEXT",
            "ALTER TABLE raid_backups ADD COLUMN leak_discord_id INTEGER",
            "ALTER TABLE raid_backups ADD COLUMN leak_notified INTEGER DEFAULT 0",
            "ALTER TABLE raid_backups ADD COLUMN place_id INTEGER",
            "ALTER TABLE raid_backups ADD COLUMN job_id TEXT",
            "ALTER TABLE raid_backups ADD COLUMN payload_json TEXT",
            "ALTER TABLE raid_backups ADD COLUMN parse_status TEXT",
        ]:
            try:
                await db.execute(ddl)
            except Exception:
                pass
        await db.commit()


async def rb_create(
    creator_id: int,
    link: str,
    description: str,
    creator_nick: str,
    tab_url: str,
    created_at: int,
    custom_token: str = None,
    original_link: str = None,
    place_id: int = None,
    job_id: str = None,
    payload_json: str = None,
    parse_status: str = None,
) -> int:
    await ensure_raid_backup_tables()
    await ensure_roblox_links_table()
    async with db_conn() as db:
        await db.execute(
            """INSERT INTO raid_backups
               (creator_id, creator_nick, link, description, enemies, tab_url, status,
                created_at, last_ping_at, missed_pings, custom_token, original_link,
                place_id, job_id, payload_json, parse_status)
               VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, 0, ?, ?, ?, ?, ?, ?)""",
            (creator_id, creator_nick or "", link, description or "", description or "",
             tab_url or "", created_at, created_at, custom_token, original_link,
             place_id, job_id, payload_json, parse_status),
        )
        await db.commit()
        async with db.execute(
            "SELECT id FROM raid_backups WHERE creator_id = ? ORDER BY id DESC LIMIT 1",
            (creator_id,),
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0


async def rb_get(backup_id: int) -> Optional[dict]:
    await ensure_raid_backup_tables()
    await ensure_roblox_links_table()
    async with db_conn() as db:
        async with db.execute(
            "SELECT id, creator_id, link, description, tab_url, status, message_id, channel_id, "
            "created_at, last_ping_at, missed_pings, creator_nick, closed_at, closed_by, close_reason, log_message_id, custom_token, original_link, "
            "leak_detected_at, leak_hits, leak_unique_ips, leak_reason, leak_discord_id, leak_notified, "
            "place_id, job_id, payload_json, parse_status "
            "FROM raid_backups WHERE id = ?",
            (backup_id,),
        ) as cur:
            row = await cur.fetchone()
            return row if row else None


async def rb_set_status(backup_id: int, status: str) -> None:
    async with db_conn() as db:
        await db.execute("UPDATE raid_backups SET status = ? WHERE id = ?", (status, backup_id))
        await db.commit()


async def rb_close(backup_id: int, closed_by: int, reason: str, closed_at: int) -> None:
    async with db_conn() as db:
        await db.execute(
            "UPDATE raid_backups SET status = 'closed', closed_by = ?, close_reason = ?, closed_at = ? WHERE id = ?",
            (closed_by, reason, closed_at, backup_id),
        )
        await db.commit()


async def rb_set_message(backup_id: int, message_id: int, channel_id: int) -> None:
    async with db_conn() as db:
        await db.execute(
            "UPDATE raid_backups SET message_id = ?, channel_id = ? WHERE id = ?",
            (message_id, channel_id, backup_id),
        )
        await db.commit()



async def rb_set_log_message(backup_id: int, log_message_id: int) -> None:
    async with db_conn() as db:
        await db.execute(
            "UPDATE raid_backups SET log_message_id = ? WHERE id = ?",
            (log_message_id, backup_id),
        )
        await db.commit()


# ===== CUSTOM LINKS: Custom token functions (commented out for now) =====
# async def rb_set_custom_token(backup_id: int, custom_token: str) -> None:
#     async with db_conn() as db:
#         await db.execute(
#             "UPDATE raid_backups SET custom_token = ? WHERE id = ?",
#             (custom_token, backup_id),
#         )
#         await db.commit()
#
#
# async def rb_update_link(backup_id: int, link: str) -> None:
#     """Update the link (custom tracked link) for a backup."""
#     async with db_conn() as db:
#         await db.execute(
#             "UPDATE raid_backups SET link = ? WHERE id = ?",
#             (link, backup_id),
#         )
#         await db.commit()
#
#
# async def rb_get_by_custom_token(custom_token: str) -> Optional[dict]:
#     """Find a backup by its custom join service token."""
#     await ensure_raid_backup_tables()
#     async with db_conn() as db:
#         async with db.execute(
#             "SELECT id, creator_id, link, description, tab_url, status, message_id, channel_id, "
#             "created_at, last_ping_at, missed_pings, creator_nick, closed_at, closed_by, close_reason, log_message_id, custom_token, original_link, "
#             "leak_detected_at, leak_hits, leak_unique_ips, leak_reason, leak_discord_id, leak_notified, "
#             "place_id, job_id, payload_json, parse_status "
#             "FROM raid_backups WHERE custom_token = ?",
#             (custom_token,),
#         ) as cur:
#             row = await cur.fetchone()
#             return row if row else None
#
#
# async def rb_set_leak_info(backup_id: int, leak_detected_at: int, hits: int, unique_ips: int, reason: str, discord_id: int) -> None:
#     """Update a backup with leak detection info. Sets leak_notified = 0 so bot will notify."""
#     async with db_conn() as db:
#         await db.execute(
#             """UPDATE raid_backups SET
#                 leak_detected_at = ?, leak_hits = ?, leak_unique_ips = ?, leak_reason = ?, leak_discord_id = ?, leak_notified = 0
#                WHERE id = ?""",
#             (leak_detected_at, hits, unique_ips, reason, discord_id, backup_id),
#         )
#         await db.commit()
#
#
# async def rb_mark_leak_notified(backup_id: int) -> None:
#     """Mark a backup's leak as notified (so bot won't ping again)."""
#     async with db_conn() as db:
#         await db.execute(
#             "UPDATE raid_backups SET leak_notified = 1 WHERE id = ?",
#             (backup_id,),
#         )
#         await db.commit()
#
#
# # ===== Custom join links (tokens) =====
#
# async def rb_create_join_token(
#     backup_id: int,
#     discord_id: int,
#     roblox_nick: str = None,
#     ttl_sec: int = 86400,
# ) -> str:
#     """Create a personal join token for a backup."""
#     import secrets
#     import time
#     token = secrets.token_urlsafe(24)
#     now = int(time.time())
#     expires = now + ttl_sec
#     await ensure_raid_backup_tables()
#     async with db_conn() as db:
#         await db.execute(
#             """INSERT INTO backup_join_tokens
#                (token, backup_id, discord_id, roblox_nick_declared, created_at, expires_at)
#                VALUES (?, ?, ?, ?, ?, ?)""",
#             (token, backup_id, discord_id, roblox_nick, now, expires),
#         )
#         await db.commit()
#     return token
#
#
# async def rb_get_join_token(token: str) -> Optional[dict]:
#     """Get join token info with backup payload."""
#     await ensure_raid_backup_tables()
#     async with db_conn() as db:
#         async with db.execute(
#             """SELECT t.token, t.backup_id, t.discord_id, t.roblox_nick_declared,
#                       t.created_at, t.expires_at, t.revoked, t.click_count, t.last_click_at,
#                       b.place_id, b.job_id, b.payload_json, b.parse_status, b.link, b.description
#                FROM backup_join_tokens t
#                JOIN raid_backups b ON b.id = t.backup_id
#                WHERE t.token = ?""",
#             (token,),
#         ) as cur:
#             row = await cur.fetchone()
#             return row if row else None
#
#
# async def rb_increment_token_click(
#     token: str,
#     ip: str = None,
#     user_agent: str = None,
# ) -> None:
#     """Increment click count and log the click."""
#     import time
#     now = int(time.time())
#     await ensure_raid_backup_tables()
#     async with db_conn() as db:
#         # Get backup_id and owner_discord_id from token
#         async with db.execute(
#             "SELECT backup_id, discord_id FROM backup_join_tokens WHERE token = ?",
#             (token,),
#         ) as cur:
#             row = await cur.fetchone()
#             if not row:
#                 return
#             backup_id, owner_discord_id = row[0], row[1]
#
#         # Update token stats
#         await db.execute(
#             "UPDATE backup_join_tokens SET click_count = click_count + 1, last_click_at = ? WHERE token = ?",
#             (now, token),
#         )
#         # Log click
#         await db.execute(
#             """INSERT INTO backup_join_clicks
#                (token, backup_id, owner_discord_id, ip, user_agent, clicked_at)
#                VALUES (?, ?, ?, ?, ?, ?)""",
#             (token, backup_id, owner_discord_id, ip, user_agent, now),
#         )
#         await db.commit()
#
#
# async def rb_revoke_token(token: str) -> bool:
#     """Revoke a join token."""
#     await ensure_raid_backup_tables()
#     async with db_conn() as db:
#         await db.execute(
#             "UPDATE backup_join_tokens SET revoked = 1 WHERE token = ?",
#             (token,),
#         )
#         await db.commit()
#     return True
#
#
# async def rb_get_token_by_backup_and_user(backup_id: int, discord_id: int) -> Optional[str]:
#     """Get active token for a backup and user (for re-issuing)."""
#     import time
#     now = int(time.time())
#     await ensure_raid_backup_tables()
#     async with db_conn() as db:
#         async with db.execute(
#             """SELECT token FROM backup_join_tokens
#                WHERE backup_id = ? AND discord_id = ? AND revoked = 0
#                AND (expires_at IS NULL OR expires_at > ?)
#                ORDER BY created_at DESC LIMIT 1""",
#             (backup_id, discord_id, now),
#         ) as cur:
#             row = await cur.fetchone()
#             return row[0] if row else None
# ===== END CUSTOM LINKS: Custom token functions =====


async def rb_update_link(backup_id: int, link: str) -> None:
    """Update the link for a backup (direct link, not custom token)."""
    async with db_conn() as db:
        await db.execute(
            "UPDATE raid_backups SET link = ? WHERE id = ?",
            (link, backup_id),
        )
        await db.commit()


async def rb_list_active() -> List[dict]:
    await ensure_raid_backup_tables()
    await ensure_roblox_links_table()
    async with db_conn() as db:
        async with db.execute(
            "SELECT id, creator_id, link, description, tab_url, status, message_id, channel_id, "
            "created_at, last_ping_at, missed_pings, creator_nick, closed_at, closed_by, close_reason, log_message_id, custom_token, original_link, "
            "leak_detected_at, leak_hits, leak_unique_ips, leak_reason, leak_discord_id, leak_notified "
            "FROM raid_backups WHERE status IN ('active', 'closing') ORDER BY id ASC"
        ) as cur:
            rows = await cur.fetchall()
            return [_row_to_dict(r) for r in rows] if rows else []


async def rb_add_join(
    backup_id: int,
    user_id: int,
    nickname: str,
    queue_pos: str,
    joined_at: int,
    line_status: str = "pending",
) -> None:
    await ensure_raid_backup_tables()
    await ensure_roblox_links_table()
    async with db_conn() as db:
        await db.execute(
            """INSERT INTO raid_backup_joins (backup_id, user_id, nickname, queue_pos, line_status, joined_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(backup_id, user_id) DO UPDATE SET
                 nickname = excluded.nickname,
                 queue_pos = excluded.queue_pos,
                 line_status = excluded.line_status,
                 joined_at = excluded.joined_at""",
            (backup_id, user_id, nickname, queue_pos or "", line_status, joined_at),
        )
        await db.commit()


async def rb_set_line(backup_id: int, user_id: int, queue_pos: str, line_status: str, ts: int) -> None:
    async with db_conn() as db:
        await db.execute(
            """UPDATE raid_backup_joins
               SET queue_pos = ?, line_status = ?, line_set_at = ?
               WHERE backup_id = ? AND user_id = ?""",
            (queue_pos or "", line_status, ts, backup_id, user_id),
        )
        await db.commit()


async def rb_get_joins(backup_id: int) -> List[dict]:
    async with db_conn() as db:
        async with db.execute(
            "SELECT user_id, nickname, queue_pos, joined_at, line_status, line_set_at "
            "FROM raid_backup_joins WHERE backup_id = ? ORDER BY joined_at ASC",
            (backup_id,),
        ) as cur:
            rows = await cur.fetchall()
            return [_row_to_dict(r) for r in rows] if rows else []


async def rb_is_joined(backup_id: int, user_id: int) -> bool:
    async with db_conn() as db:
        async with db.execute(
            "SELECT 1 FROM raid_backup_joins WHERE backup_id = ? AND user_id = ?",
            (backup_id, user_id),
        ) as cur:
            return await cur.fetchone() is not None


async def rb_bump_ping(backup_id: int, ts: int) -> None:
    async with db_conn() as db:
        await db.execute(
            "UPDATE raid_backups SET last_ping_at = ? WHERE id = ?",
            (ts, backup_id),
        )
        await db.commit()


async def rb_set_missed(backup_id: int, n: int) -> None:
    async with db_conn() as db:
        await db.execute(
            "UPDATE raid_backups SET missed_pings = ? WHERE id = ?",
            (n, backup_id),
        )
        await db.commit()


async def rb_set_closing(backup_id: int) -> None:
    await rb_set_status(backup_id, "closing")


WIPE_GROUPS = {
    "inactive": ["inactive"],
    "vouches": ["vouches"],
    "warns": ["staff_warns"],
    "strikes": ["staff_strikes"],
    "demotes": ["staff_demotes"],
    "ratings": ["staff_ratings"],
    "rests": ["staff_rests"],
    "raid": ["raid_backup_joins", "raid_backups"],
    "backup_links": ["backup_link_sessions"],
    "roblox": ["roblox_links"],
}

WIPE_ALL_TABLES = [
    "raid_backup_joins",
    "raid_backups",
    "backup_link_sessions",
    "vouches",
    "staff_warns",
    "staff_strikes",
    "staff_demotes",
    "staff_ratings",
    "staff_rests",
    "inactive",
    "roblox_links",
]


# Whitelist of allowed table names for security
ALLOWED_TABLES = frozenset(WIPE_ALL_TABLES)


async def wipe_tables(table_names: list) -> list:
    """DELETE FROM listed tables. Returns names successfully cleared."""
    cleared = []
    async with db_conn() as db:
        for name in table_names:
            # Validate table name against whitelist to prevent SQL injection
            if name not in ALLOWED_TABLES:
                print(f"⚠️ wipe {name}: table not in allowed list")
                continue
            try:
                await db.execute(f"DELETE FROM {name}")
                cleared.append(name)
            except Exception as e:
                print(f"⚠️ wipe {name}: {e}")
        await db.commit()
    return cleared


async def wipe_group(group: str) -> list:
    """Wipe a named group (inactive, vouches, ...) or 'all'."""
    key = (group or "").strip().lower()
    if key in ("all", "full", "everything"):
        return await wipe_tables(WIPE_ALL_TABLES)
    tables = WIPE_GROUPS.get(key)
    if not tables:
        return []
    return await wipe_tables(tables)


async def wipe_all_data() -> list:
    """Delete all rows from known bot tables. Schema is kept. Owner-only use."""
    return await wipe_tables(WIPE_ALL_TABLES)


# ===== Roblox profile ↔ Discord links =====

async def ensure_roblox_links_table():
    """Create roblox_links. Discord/Roblox snowflakes need BIGINT on Postgres (not INTEGER/int4)."""
    from db_engine import USE_POSTGRES

    async with db_conn() as db:
        if USE_POSTGRES:
            await db.execute(
                """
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
                )
                """
            )
            # Upgrade legacy INTEGER columns created before this fix
            for col in (
                "discord_id",
                "roblox_user_id",
                "linked_by",
                "linked_at",
                "updated_at",
                "last_checked_at",
            ):
                try:
                    await db.execute(
                        f"ALTER TABLE roblox_links ALTER COLUMN {col} TYPE BIGINT USING {col}::BIGINT"
                    )
                except Exception:
                    pass
        else:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS roblox_links (
                    discord_id INTEGER PRIMARY KEY,
                    roblox_user_id INTEGER NOT NULL,
                    roblox_username TEXT NOT NULL,
                    roblox_display_name TEXT,
                    profile_url TEXT,
                    linked_by INTEGER,
                    linked_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    last_checked_at INTEGER
                )
                """
            )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_roblox_links_user_id ON roblox_links(roblox_user_id)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_roblox_links_username ON roblox_links(roblox_username)"
        )
        await db.commit()


async def rl_upsert(
    discord_id: int,
    roblox_user_id: int,
    roblox_username: str,
    roblox_display_name: str,
    profile_url: str,
    linked_by: int,
    ts: int,
) -> None:
    await ensure_roblox_links_table()
    async with db_conn() as db:
        await db.execute(
            """
            INSERT INTO roblox_links
                (discord_id, roblox_user_id, roblox_username, roblox_display_name,
                 profile_url, linked_by, linked_at, updated_at, last_checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(discord_id) DO UPDATE SET
                roblox_user_id = excluded.roblox_user_id,
                roblox_username = excluded.roblox_username,
                roblox_display_name = excluded.roblox_display_name,
                profile_url = excluded.profile_url,
                linked_by = excluded.linked_by,
                updated_at = excluded.updated_at,
                last_checked_at = excluded.last_checked_at
            """,
            (
                discord_id,
                roblox_user_id,
                roblox_username or "",
                roblox_display_name or "",
                profile_url or "",
                linked_by,
                ts,
                ts,
                ts,
            ),
        )
        await db.commit()


async def rl_get_by_discord(discord_id: int) -> Optional[dict]:
    await ensure_roblox_links_table()
    async with db_conn() as db:
        async with db.execute(
            "SELECT discord_id, roblox_user_id, roblox_username, roblox_display_name, "
            "profile_url, linked_by, linked_at, updated_at, last_checked_at "
            "FROM roblox_links WHERE discord_id = ?",
            (discord_id,),
        ) as cur:
            row = await cur.fetchone()
            return _row_to_dict(row) if row else None


async def rl_get_by_roblox_id(roblox_user_id: int) -> Optional[dict]:
    await ensure_roblox_links_table()
    async with db_conn() as db:
        async with db.execute(
            "SELECT discord_id, roblox_user_id, roblox_username, roblox_display_name, "
            "profile_url, linked_by, linked_at, updated_at, last_checked_at "
            "FROM roblox_links WHERE roblox_user_id = ?",
            (roblox_user_id,),
        ) as cur:
            row = await cur.fetchone()
            return _row_to_dict(row) if row else None


async def rl_find(query: str) -> List[dict]:
    """Find links matching roblox id, username, display name (underscore~space), or profile url."""
    await ensure_roblox_links_table()
    q = (query or "").strip()
    if not q:
        return []
    # url → id
    import re
    m = re.search(r"roblox\.com/users/(\d+)", q, re.I)
    if m:
        row = await rl_get_by_roblox_id(int(m.group(1)))
        return [_row_to_dict(row)] if row else []
    if q.isdigit():
        row = await rl_get_by_roblox_id(int(q))
        return [_row_to_dict(row)] if row else []

    q_lower = q.lower()
    q_norm = q_lower.replace("_", " ").strip()
    async with db_conn() as db:
        async with db.execute(
            "SELECT discord_id, roblox_user_id, roblox_username, roblox_display_name, "
            "profile_url, linked_by, linked_at, updated_at, last_checked_at FROM roblox_links"
        ) as cur:
            rows = await cur.fetchall()
    out = []
    for r in rows:
        uname = (r[2] or "").lower()
        dname = (r[3] or "").lower()
        dname_u = dname.replace(" ", "_")
        dname_sp = dname.replace("_", " ")
        if q_lower == uname or q_norm == uname.replace("_", " "):
            out.append(_row_to_dict(r))
            continue
        if q_lower in (dname, dname_u) or q_norm in (dname, dname_sp, dname.replace(" ", "_")):
            out.append(_row_to_dict(r))
            continue
        # partial display name
        if q_norm and (q_norm in dname.replace("_", " ") or q_norm in uname):
            out.append(_row_to_dict(r))
    return out


async def rl_list_all() -> List[dict]:
    await ensure_roblox_links_table()
    async with db_conn() as db:
        async with db.execute(
            "SELECT discord_id, roblox_user_id, roblox_username, roblox_display_name, "
            "profile_url, linked_by, linked_at, updated_at, last_checked_at FROM roblox_links"
        ) as cur:
            rows = await cur.fetchall()
            return [_row_to_dict(r) for r in rows] if rows else []


async def rl_update_names(discord_id: int, username: str, display_name: str, profile_url: str, ts: int) -> None:
    async with db_conn() as db:
        await db.execute(
            "UPDATE roblox_links SET roblox_username = ?, roblox_display_name = ?, "
            "profile_url = ?, updated_at = ?, last_checked_at = ? WHERE discord_id = ?",
            (username or "", display_name or "", profile_url or "", ts, ts, discord_id),
        )
        await db.commit()


async def rl_touch_checked(discord_id: int, ts: int) -> None:
    async with db_conn() as db:
        await db.execute(
            "UPDATE roblox_links SET last_checked_at = ? WHERE discord_id = ?",
            (ts, discord_id),
        )
        await db.commit()


async def rl_delete(discord_id: int) -> None:
    async with db_conn() as db:
        await db.execute("DELETE FROM roblox_links WHERE discord_id = ?", (discord_id,))
        await db.commit()
