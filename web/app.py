"""
BRSQ Multitool — Web Dashboard
Discord OAuth (Head Administrator+) + SQLite management UI.
"""

from __future__ import annotations

import os
import sys
import time
import secrets
import random
import re
import hashlib
import asyncio
from datetime import datetime
from pathlib import Path
from typing import Optional, Any, Union, List, Dict, Tuple, Callable, Awaitable

from fastapi import FastAPI, Request, Form, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
import aiosqlite

WEB_ROOT = Path(__file__).resolve().parent
ROOT = WEB_ROOT.parent  # project root: bot/ + web/ + BRSQ.db + .env
sys.path.insert(0, str(WEB_ROOT))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "bot"))  # optional shared bot utils

# MUST load .env before db_engine reads USE_POSTGRES / DATABASE_URL
from dotenv import load_dotenv
load_dotenv(ROOT / ".env")
load_dotenv(WEB_ROOT / ".env")
load_dotenv()  # cwd fallback

from db_engine import (
    USE_POSTGRES,
    open_db,
    ensure_postgres_schema,
    SQLITE_PATH,
    refresh_db_config,
)
refresh_db_config()  # re-bind after dotenv

import discord_auth as da
import i18n

from db_engine import USE_POSTGRES as _UP, SQLITE_PATH as _SP
DB_PATH = Path(str(os.getenv("DB_PATH") or _SP))
print(f"[app] DB mode: postgres={_UP} sqlite={DB_PATH}")
WEB_PASSWORD = os.getenv("WEB_ADMIN_PASSWORD") or os.getenv("BOT_SECRET") or ""
_login_attempts: dict = {}
LOGIN_MAX_ATTEMPTS = 8
LOGIN_WINDOW_SEC = 600

def _login_rate_ok(ip: str) -> bool:
    now = time.time()
    q = _login_attempts.setdefault(ip, [])
    while q and now - q[0] > LOGIN_WINDOW_SEC:
        q.pop(0)
    if len(q) >= LOGIN_MAX_ATTEMPTS:
        return False
    q.append(now)
    return True


class _DbCtx:
    """Database context manager. For PostgreSQL, does NOT close the pool (shared resource)."""
    async def __aenter__(self):
        self.db = await open_db()
        return self.db

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        # For SQLite, close the connection. For PostgreSQL, do nothing (pool is shared).
        from db_engine import USE_POSTGRES
        if not USE_POSTGRES:
            try:
                await self.db.close()
            except Exception:
                pass

SESSION_SECRET = os.getenv("WEB_SESSION_SECRET") or hashlib.sha256(
    ((WEB_PASSWORD or "brsq") + "brsq-web-v2").encode()
).hexdigest()

app = FastAPI(title="BRSQ Multitool Panel", docs_url=None, redoc_url=None)

# Global exception handler for debugging
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    import traceback
    print(f"❌ Unhandled exception: {type(exc).__name__}: {exc}")
    traceback.print_exc()
    # Return a proper error response instead of 500
    return JSONResponse(
        status_code=500,
        content={"detail": f"Internal server error: {type(exc).__name__}: {str(exc)[:200]}"}
    )

# Startup: ensure database schema is ready
@app.on_event("startup")
async def startup_init_db():
    try:
        from db_engine import open_db, ensure_postgres_schema, USE_POSTGRES
        db = await open_db()
        if USE_POSTGRES:
            await ensure_postgres_schema(db)
            print("✅ PostgreSQL schema initialized on startup")
    except Exception as e:
        print(f"⚠️ Startup DB init error: {e}")

try:
    from join_service import router as join_router
    app.include_router(join_router, prefix="/join")
    print("Join routes mounted at /join")
except Exception as _je:
    print(f"Join routes not mounted: {_je}")

_HTTPS_ONLY = (os.getenv("WEB_HTTPS_ONLY") or "0").strip().lower() in ("1", "true", "yes")
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    max_age=60 * 60 * 12,
    same_site="lax",
    https_only=_HTTPS_ONLY,
)

@app.middleware("http")
async def security_headers(request: Request, call_next):
    # Block obvious probes
    path = request.url.path
    if path.startswith("/.") or path.endswith((".env", ".git", "wp-login.php")):
        return JSONResponse({"detail": "forbidden"}, status_code=403)
    resp = await call_next(request)
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: https://cdn.discordapp.com https://*.discordapp.net; "
        "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
    )
    return resp


@app.middleware("http")
async def csrf_origin_guard(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin") or ""
        host = request.headers.get("host") or ""
        if origin and host:
            from urllib.parse import urlparse
            o = urlparse(origin)
            if o.netloc and o.netloc.lower() != host.lower():
                return JSONResponse({"detail": "CSRF blocked"}, status_code=403)
    return await call_next(request)

app.mount("/static", StaticFiles(directory=str(WEB_ROOT / "static")), name="static")
templates = Jinja2Templates(directory=str(WEB_ROOT / "templates"))

# Available inside macros too
templates.env.globals["role_style"] = i18n.role_style
templates.env.globals["t_global"] = i18n.t


def _fmt_ts(ts: Optional[int]) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%d.%m.%Y %H:%M")
    except Exception:
        return str(ts)


templates.env.globals["fmt_ts"] = _fmt_ts
templates.env.globals["oauth_configured"] = da.oauth_configured


def get_lang(request: Request) -> str:
    lang = request.session.get("lang") or request.cookies.get("brsq_lang") or "ru"
    return lang if lang in ("ru", "en") else "ru"


def _card_of(cards: Optional[Dict], uid) -> Optional[Dict]:
    """Safe user-card lookup (never hash a dict)."""
    if not cards or uid is None:
        return None
    if isinstance(uid, dict):
        uid = uid.get("id") or uid.get("user_id")
    try:
        iu = int(uid)
    except Exception:
        return cards.get(str(uid)) if not isinstance(uid, dict) else None
    return cards.get(iu) or cards.get(str(iu))


def render(request: Request, name: str, context: Optional[Dict] = None, **kwargs: Any):
    ctx: Dict = dict(context or {})
    lang = get_lang(request)
    ctx["request"] = request
    ctx["me"] = request.session.get("user")
    ctx["lang"] = lang
    ctx["t"] = lambda key, **kw: i18n.t(lang, key, **kw)
    ctx["role_style"] = i18n.role_style
    ctx["fmt_ts"] = _fmt_ts
    cards = ctx.get("cards") or {}
    ctx["card_of"] = lambda uid: _card_of(cards, uid)
    me = ctx["me"] or {}
    ctx["needs_verify"] = bool(me) and not me.get("web_verified")
    ctx["verify_error"] = request.session.pop("verify_error", None) if ctx["needs_verify"] else None
    ctx["dm_ok"] = request.session.get("dm_ok", True)
    last = int(request.session.get("last_code_sent") or 0)
    ctx["resend_wait"] = max(0, 60 - (int(time.time()) - last)) if last else 0
    ctx["flash"] = request.session.pop("flash", None)
    ctx["bot_avatar"] = request.session.get("bot_avatar") or "https://cdn.discordapp.com/embed/avatars/0.png"
    try:
        return templates.TemplateResponse(request=request, name=name, context=ctx, **kwargs)
    except TypeError:
        try:
            return templates.TemplateResponse(request, name, ctx, **kwargs)
        except TypeError:
            return templates.TemplateResponse(name, ctx, **kwargs)


def current_user(request: Request) -> Optional[Dict]:
    return request.session.get("user")


async def require_user(request: Request) -> dict:
    """Session + live Discord check + web verify/block."""
    user = current_user(request)
    if not user or not user.get("id"):
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/login"})

    # Must complete on-site DM code verification (everyone)
    if not user.get("web_verified"):
        path = request.url.path
        allowed = (
            path in ("/verify", "/verify/resend", "/logout", "/login")
            or path.startswith("/set-lang")
            or path.startswith("/static")
            or path.startswith("/auth/")
        )
        if not allowed:
            raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/verify"})

    try:
        live = await da.revalidate_access(
            int(user["id"]),
            password_session=bool(user.get("password_session")),
        )
    except PermissionError:
        request.session.clear()
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/login?denied=1"},
        )
    except Exception:
        if not user.get("can_access"):
            request.session.clear()
            raise HTTPException(
                status_code=status.HTTP_303_SEE_OTHER,
                headers={"Location": "/login?denied=1"},
            )
        return user

    was_verified = bool(user.get("web_verified"))
    user = {**user, **{k: live[k] for k in live if k not in ("password_session", "web_verified")}}
    user["password_session"] = bool(user.get("password_session") or live.get("password_session"))
    if was_verified:
        user["web_verified"] = True
    request.session["user"] = user
    if not user.get("can_access"):
        request.session.clear()
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/login?denied=1"},
        )

    # Blocked check from DB (best-effort)
    try:
        async with _DbCtx() as db:
            await ensure_extra_tables(db)
            wu = await get_web_user(db, int(user["id"]))
            if wu and int(wu.get("blocked") or 0) and not is_bot_owner_session(user):
                request.session.clear()
                raise HTTPException(
                    status_code=status.HTTP_303_SEE_OTHER,
                    headers={"Location": "/login?denied=1"},
                )
            if wu and int(wu.get("verified") or 0):
                user["web_verified"] = True
                request.session["user"] = user
    except HTTPException:
        raise
    except Exception:
        pass
    # Bot avatar for sidebar
    try:
        if not request.session.get("bot_avatar"):
            request.session["bot_avatar"] = await get_bot_avatar_url()
    except Exception:
        pass
    return user


def require_perm(perm: str) -> Callable[[Request], Awaitable[Dict]]:
    async def _dep(request: Request) -> Dict:
        user = await require_user(request)
        perms = user.get("permissions") or {}
        if not perms.get(perm) and not perms.get("is_owner"):
            raise HTTPException(status_code=403, detail=f"Недостаточно прав: {perm}")
        # Block mutating actions while on Vacation / Non Active
        if perm in ("manage_inactive", "manage_discipline", "rmdays", "vouch_deactivate"):
            flags = user.get("inactive_flags") or []
            if flags and not perms.get("is_owner"):
                raise HTTPException(
                    status_code=403,
                    detail="Нет активной должности: Vacation / Non Active",
                )
        return user
    return _dep


async def get_db():
    """Yield DB connection. Uses PostgreSQL when DATABASE_URL is set, else SQLite."""
    import db_engine as _dbe
    use_pg = bool(getattr(_dbe, "USE_POSTGRES", False))
    if use_pg:
        db = await open_db()
        try:
            await ensure_postgres_schema(db)
        except Exception as e:
            print(f"[get_db] ensure_postgres_schema: {e}")
        try:
            yield db
        finally:
            pass
    else:
        path = getattr(_dbe, "SQLITE_PATH", DB_PATH)
        db = await aiosqlite.connect(str(path))
        db.row_factory = aiosqlite.Row
        try:
            yield db
        finally:
            await db.close()


class _DbCtx:
    """async with _DbCtx() as db — works for SQLite and Postgres."""
    async def __aenter__(self) -> aiosqlite.Connection:
        import db_engine as _dbe
        if getattr(_dbe, "USE_POSTGRES", False):
            self.db = await open_db()
            await ensure_postgres_schema(self.db)
            self._close = False
        else:
            self.db = await aiosqlite.connect(str(DB_PATH))
            self.db.row_factory = aiosqlite.Row
            self._close = True
        return self.db

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> bool:
        if self._close:
            await self.db.close()
        return False




class _DbCtx:
    """async with _DbCtx() as db — works for SQLite and Postgres."""
    async def __aenter__(self):
        import db_engine as _dbe
        if getattr(_dbe, "USE_POSTGRES", False):
            self.db = await open_db()
            await ensure_postgres_schema(self.db)
            self._close = False
        else:
            self.db = await aiosqlite.connect(str(DB_PATH))
            self.db.row_factory = aiosqlite.Row
            self._close = True
        return self.db
    async def __aexit__(self, *exc):
        if self._close:
            await self.db.close()
        return False

def merge_inactive_rows(rows: List[Dict]) -> List[Dict]:
    """Group by user_id so Vacation + Non Active show together."""
    by_user: Dict[int, Dict] = {}
    for r in rows:
        uid = int(r["user_id"])
        if uid not in by_user:
            by_user[uid] = {
                "user_id": uid,
                "username": r.get("username") or str(uid),
                "types": [],
                "reasons": [],
                "date_added": r.get("date_added"),
                "end_timestamp": r.get("end_timestamp"),
                "added_by": r.get("added_by"),
                "entries": [],
            }
        item = by_user[uid]
        tname = r.get("type") or "?"
        if tname not in item["types"]:
            item["types"].append(tname)
        if r.get("reason") and r.get("reason") not in item["reasons"]:
            item["reasons"].append(r["reason"])
        # earliest added, latest end
        if r.get("date_added") and (not item["date_added"] or int(r["date_added"]) < int(item["date_added"])):
            item["date_added"] = r["date_added"]
        if r.get("end_timestamp"):
            if not item["end_timestamp"] or int(r["end_timestamp"]) > int(item["end_timestamp"]):
                item["end_timestamp"] = r["end_timestamp"]
        item["entries"].append(r)
    out = list(by_user.values())
    out.sort(key=lambda x: int(x.get("date_added") or 0), reverse=True)
    return out


async def upsert_web_user(db, user: dict, *, verified: Optional[int] = None, blocked: Optional[int] = None,
                          verify_code: Optional[str] = None, verify_expires: Optional[int] = None) -> None:
    now = int(time.time())
    uid = int(user["id"])
    async with db.execute("SELECT * FROM web_users WHERE user_id = ?", (uid,)) as cur:
        row = await cur.fetchone()
    if row:
        sets = ["last_seen = ?", "username = ?", "display_name = ?"]
        args = [now, user.get("username") or "", user.get("display_name") or ""]
        if verified is not None:
            sets.append("verified = ?"); args.append(int(verified))
        if blocked is not None:
            sets.append("blocked = ?"); args.append(int(blocked))
        if verify_code is not None:
            sets.append("verify_code = ?"); args.append(verify_code)
        if verify_expires is not None:
            sets.append("verify_expires = ?"); args.append(int(verify_expires))
        args.append(uid)
        await db.execute(f"UPDATE web_users SET {', '.join(sets)} WHERE user_id = ?", args)
    else:
        await db.execute(
            """INSERT INTO web_users
               (user_id, username, display_name, first_seen, last_seen, verified, blocked, verify_code, verify_expires)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                uid,
                user.get("username") or "",
                user.get("display_name") or "",
                now, now,
                int(verified or 0),
                int(blocked or 0),
                verify_code,
                verify_expires,
            ),
        )
    await db.commit()


async def get_web_user(db: aiosqlite.Connection, user_id: int) -> Optional[Dict]:
    async with db.execute("SELECT * FROM web_users WHERE user_id = ?", (int(user_id),)) as cur:
        row = await cur.fetchone()
        return dict(row) if row else None


def is_bot_owner_session(user: Optional[Dict]) -> bool:
    if not user:
        return False
    if user.get("password_session"):
        return True
    try:
        return int(user.get("id") or 0) == int(os.getenv("OWNER_ID", "0") or 0)
    except Exception:
        return False




_bot_avatar_cache = {"url": None, "ts": 0}

async def get_bot_avatar_url() -> str:
    now = time.time()
    if _bot_avatar_cache["url"] and now - _bot_avatar_cache["ts"] < 3600:
        return _bot_avatar_cache["url"]
    token = await da.resolve_bot_token()
    if not token:
        return "https://cdn.discordapp.com/embed/avatars/0.png"
    try:
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{getattr(da, 'DISCORD_API', 'https://discord.com/api/v10')}/users/@me",
                headers={"Authorization": f"Bot {token}"},
            ) as resp:
                if resp.status >= 400:
                    return "https://cdn.discordapp.com/embed/avatars/0.png"
                u = await resp.json()
                av = u.get("avatar")
                uid = u.get("id")
                if av and uid:
                    ext = "gif" if str(av).startswith("a_") else "png"
                    url = f"https://cdn.discordapp.com/avatars/{uid}/{av}.{ext}?size=128"
                else:
                    url = "https://cdn.discordapp.com/embed/avatars/0.png"
                _bot_avatar_cache["url"] = url
                _bot_avatar_cache["ts"] = now
                return url
    except Exception:
        return "https://cdn.discordapp.com/embed/avatars/0.png"

async def resolve_user_ref(user_id: str = "", username: str = "") -> Tuple[Optional[int], str]:
    """Resolve form user_id or username to (id, display_name)."""
    uid_raw = (user_id or "").strip()
    uname = (username or "").strip().lstrip("@")
    if uid_raw.isdigit():
        uid = int(uid_raw)
        cards = await da.hydrate_user_ids([uid])
        c = cards.get(uid) or {}
        return uid, c.get("display_name") or uname or str(uid)
    if uname:
        # Search guild members by nick/username via bot token
        bot_token = await da.resolve_bot_token()
        if bot_token and os.getenv("GUILD_ID"):
            try:
                import aiohttp
                url = f"{getattr(da, 'DISCORD_API', 'https://discord.com/api/v10')}/guilds/{os.getenv('GUILD_ID')}/members/search"
                headers = {"Authorization": f"Bot {bot_token}"}
                async with aiohttp.ClientSession() as session:
                    async with session.get(url, headers=headers, params={"query": uname, "limit": 5}) as resp:
                        if resp.status < 400:
                            members = await resp.json()
                            uname_l = uname.lower()
                            for m in members or []:
                                u = m.get("user") or {}
                                names = [
                                    (u.get("username") or "").lower(),
                                    (u.get("global_name") or "").lower(),
                                    (m.get("nick") or "").lower(),
                                ]
                                if uname_l in names or any(uname_l == n for n in names):
                                    return int(u["id"]), m.get("nick") or u.get("global_name") or u.get("username") or uname
                            if members:
                                u = members[0].get("user") or {}
                                return int(u["id"]), members[0].get("nick") or u.get("global_name") or u.get("username") or uname
            except Exception:
                pass
        # DB fallback
        return None, uname
    return None, ""


async def audit_log(db: aiosqlite.Connection, actor_id: int, action: str, target_id: Optional[int] = None, details: str = "") -> None:
    await db.execute(
        """INSERT INTO web_audit (actor_id, action, target_id, details, timestamp)
           VALUES (?, ?, ?, ?, ?)""",
        (int(actor_id), action, int(target_id) if target_id else None, details or "", int(time.time())),
    )
    await db.commit()


async def ensure_extra_tables(db) -> None:
    """Create extra tables. Uses PostgreSQL-compatible syntax when on Postgres."""
    from db_engine import USE_POSTGRES
    if USE_POSTGRES:
        # Tables are already created via ensure_postgres_schema in db_engine
        return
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
    await db.execute("""
        CREATE TABLE IF NOT EXISTS staff_demotes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT,
            demoted_by INTEGER,
            reason TEXT,
            from_role TEXT,
            to_role TEXT,
            timestamp INTEGER
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS web_users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            display_name TEXT,
            first_seen INTEGER,
            last_seen INTEGER,
            verified INTEGER DEFAULT 0,
            blocked INTEGER DEFAULT 0,
            verify_code TEXT,
            verify_expires INTEGER
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS web_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_id INTEGER,
            action TEXT,
            target_id INTEGER,
            details TEXT,
            timestamp INTEGER
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS web_forum (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            author_id INTEGER,
            title TEXT,
            body TEXT,
            tags TEXT,
            status TEXT DEFAULT 'open',
            created_at INTEGER,
            updated_at INTEGER,
            attachments TEXT
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS web_forum_replies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER,
            author_id INTEGER,
            body TEXT,
            created_at INTEGER
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS web_used_codes (
            code TEXT PRIMARY KEY,
            user_id INTEGER,
            used_at INTEGER
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS backup_links (
            token TEXT PRIMARY KEY,
            redirect_url TEXT NOT NULL,
            discord_id INTEGER NOT NULL,
            created_by INTEGER NOT NULL,
            active INTEGER DEFAULT 1,
            hits INTEGER DEFAULT 0,
            unique_ips INTEGER DEFAULT 0,
            last_hit INTEGER,
            leak_webhook_enabled INTEGER DEFAULT 0,
            place_id TEXT,
            job_id TEXT,
            note TEXT,
            created_at INTEGER NOT NULL
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS backup_link_access (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT NOT NULL,
            ip TEXT,
            user_agent TEXT,
            referer TEXT,
            created_at INTEGER NOT NULL
        )
    """)
    try:
        await db.execute("ALTER TABLE web_forum ADD COLUMN attachments TEXT")
    except Exception:
        pass
    await db.commit()


async def cards_for_rows(rows: List[Dict], *id_keys: str) -> Dict[int, Dict]:
    ids: List[int] = []
    import json
    for r in rows or []:
        if not isinstance(r, dict):
            try:
                # Safely convert row to dict
                r_dict = {}
                for key in r.keys():
                    try:
                        val = r[key]
                        if isinstance(val, (dict, list)):
                            val = json.dumps(val, ensure_ascii=False)
                        elif not isinstance(val, (str, int, float, bool, type(None))):
                            val = str(val)
                        r_dict[key] = val
                    except Exception as e:
                        print(f"[cards_for_rows] Error converting row key {key}: {e}")
                        r_dict[key] = None
                r = r_dict
            except Exception:
                continue
        for k in id_keys:
            v = r.get(k)
            if v is None or v == "":
                continue
            if isinstance(v, dict):
                v = v.get("id") or v.get("user_id")
            try:
                ids.append(int(v))
            except Exception:
                continue
    try:
        return await da.hydrate_user_ids(ids)
    except Exception as e:
        print(f"[cards_for_rows] {e}")
        return {}


# ── Auth pages ───────────────────────────────────────────────────────────────

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, denied: int = 0):
    user = current_user(request)
    if user and user.get("can_access") and user.get("web_verified"):
        return RedirectResponse("/", status_code=303)
    if user and not user.get("web_verified"):
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html", {
        "error": i18n.t(get_lang(request), "no_access") if denied else None,
        "oauth_ok": da.oauth_configured(),
        "password_ok": bool(WEB_PASSWORD),
    })


@app.get("/auth/discord")
async def auth_discord_start(request: Request):
    if not da.oauth_configured():
        return render(request, "login.html", {
            "error": "Discord OAuth не настроен. Добавь DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET, DISCORD_REDIRECT_URI в .env",
            "oauth_ok": False,
            "password_ok": bool(WEB_PASSWORD),
        })
    state = secrets.token_urlsafe(16)
    request.session["oauth_state"] = state
    return RedirectResponse(da.authorize_url(state), status_code=303)



@app.get("/auth/discord/callback")
async def auth_discord_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error:
        return render(request, "login.html", {
            "error": f"Discord OAuth: {error}",
            "oauth_ok": True,
            "password_ok": bool(WEB_PASSWORD),
        })
    if not code or state != request.session.get("oauth_state"):
        return render(request, "login.html", {
            "error": "Неверный OAuth state. Попробуй снова.",
            "oauth_ok": True,
            "password_ok": bool(WEB_PASSWORD),
        })
    try:
        token = await da.exchange_code(code)
        user = await da.fetch_user(token["access_token"])
        session_user = await da.resolve_session_user(user)
    except Exception as e:
        return render(request, "login.html", {
            "error": f"Ошибка входа: {e}",
            "oauth_ok": True,
            "password_ok": bool(WEB_PASSWORD),
        })

    request.session.pop("oauth_state", None)
    owner_id = int(os.getenv("OWNER_ID", "0") or 0)
    is_owner = bool(owner_id and int(session_user["id"]) == owner_id)

    async with _DbCtx() as db:
        await ensure_extra_tables(db)
        wu = await get_web_user(db, int(session_user["id"]))
        if wu and int(wu.get("blocked") or 0) and not is_owner:
            request.session.clear()
            return RedirectResponse("/login?denied=1", status_code=303)

        if not session_user.get("can_access") and not is_owner:
            request.session.clear()
            return RedirectResponse("/login?denied=1", status_code=303)

        # Everyone (including owner) gets a fresh DM code
        vcode = f"{random.randint(0, 99999999):08d}"
        expires = int(time.time()) + 10 * 60
        session_user["web_verified"] = False
        if is_owner:
            session_user["permissions"] = da.build_permissions(
                session_user.get("role_key") or "dictator", int(session_user["id"])
            )
            session_user["permissions"]["is_owner"] = True
            session_user["can_access"] = True
        request.session["user"] = session_user
        request.session["pending_verify"] = True
        await upsert_web_user(
            db, session_user, verified=0, verify_code=vcode, verify_expires=expires
        )
        lang = get_lang(request)
        dm_ok = await da.send_login_code_dm(int(session_user["id"]), vcode, lang)
        request.session["last_code_sent"] = int(time.time())
        request.session["dm_ok"] = bool(dm_ok)
        # Fallback: если DM не ушёл — показываем код в UI (только для OWNER/админов)
        if not dm_ok:
            request.session["flash"] = (
                f"⚠️ Не удалось отправить ЛС. Код сохранён в БД: <code>{vcode}</code>. "
                "Введите его вручную. (Проверьте прокси/сеть на сервере панели)"
            )
    return RedirectResponse("/", status_code=303)


@app.post("/login", response_class=HTMLResponse)
async def login_password(request: Request, password: str = Form(...)):
    """Password login still requires DM verification code to OWNER_ID."""
    ip = (request.client.host if request.client else "unknown")
    if not _login_rate_ok(ip):
        return render(request, "login.html", {
            "error": "Too many attempts. Try again later.",
            "password_ok": bool(WEB_PASSWORD),
        })
    ok_pw = bool(WEB_PASSWORD) and secrets.compare_digest(
        hashlib.sha256((password or "").encode("utf-8")).hexdigest(),
        hashlib.sha256(WEB_PASSWORD.encode("utf-8")).hexdigest(),
    )
    if not ok_pw:
        return render(request, "login.html", {
            "error": "Неверный пароль",
            "oauth_ok": da.oauth_configured(),
            "password_ok": bool(WEB_PASSWORD),
        }, status_code=401)

    owner_id = int(os.getenv("OWNER_ID", "0") or 0)
    if not owner_id:
        return render(request, "login.html", {
            "error": "OWNER_ID не задан — нельзя отправить код в ЛС",
            "oauth_ok": da.oauth_configured(),
            "password_ok": bool(WEB_PASSWORD),
        }, status_code=400)

    session_user = {
        "id": owner_id,
        "username": "admin",
        "global_name": "Password Admin",
        "display_name": "Password Admin",
        "avatar": "https://cdn.discordapp.com/embed/avatars/0.png",
        "role_key": "dictator",
        "role_label": "Password Admin (owner fallback)",
        "permissions": da.build_permissions("dictator", owner_id),
        "can_access": True,
        "in_guild": True,
        "password_session": True,
        "web_verified": False,
    }
    session_user["permissions"]["is_owner"] = True

    vcode = f"{random.randint(0, 99999999):08d}"
    expires = int(time.time()) + 10 * 60
    async with _DbCtx() as db:
        await ensure_extra_tables(db)
        await upsert_web_user(
            db, session_user, verified=0, verify_code=vcode, verify_expires=expires
        )
        dm_ok = await da.send_login_code_dm(owner_id, vcode, get_lang(request))
        request.session["last_code_sent"] = int(time.time())
        request.session["dm_ok"] = bool(dm_ok)
        # Fallback: если DM не ушёл — показываем код в UI
        if not dm_ok:
            request.session["flash"] = (
                f"⚠️ Не удалось отправить ЛС. Код сохранён в БД: <code>{vcode}</code>. "
                "Введите его вручную. (Проверьте прокси/сеть на сервере панели)"
            )

    request.session["user"] = session_user
    request.session["pending_verify"] = True
    return RedirectResponse("/", status_code=303)


@app.get("/set-lang/{lang}")
async def set_lang(request: Request, lang: str):
    if lang not in ("ru", "en"):
        lang = "ru"
    request.session["lang"] = lang
    ref = request.headers.get("referer") or "/"
    resp = RedirectResponse(ref, status_code=303)
    resp.set_cookie("brsq_lang", lang, max_age=60 * 60 * 24 * 365, samesite="lax")
    return resp


@app.get("/logout")
async def logout(request: Request):

    request.session.clear()
    return RedirectResponse("/login", status_code=303)



# ── DM verification (on-site modal) ──────────────────────────────────────────

@app.get("/verify", response_class=HTMLResponse)
async def verify_page(request: Request):
    """Redirect to root - verification is handled by modal on /"""
    return RedirectResponse("/", status_code=303)


@app.post("/verify")
async def verify_submit(
    request: Request,
    code: str = Form(""),
    db=Depends(get_db),
):
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    try:
        await ensure_extra_tables(db)
    except Exception:
        pass
    wu = await get_web_user(db, int(user["id"]))
    now = int(time.time())
    expected = str((wu or {}).get("verify_code") or "").strip()
    expires = int((wu or {}).get("verify_expires") or 0)
    # Robust code comparison: strip all non-digits from both sides
    code_clean = re.sub(r"\D", "", (code or "").strip())
    expected_clean = re.sub(r"\D", "", expected)
    if not expected_clean or now > expires or code_clean != expected_clean:
        # Debug: log mismatch for troubleshooting
        print(f"[verify] mismatch: code='{code_clean}' expected='{expected_clean}' expires={expires} now={now}")
        request.session["verify_error"] = i18n.t(get_lang(request), "verify_bad_code")
        return RedirectResponse("/", status_code=303)
    try:
        async with db.execute("SELECT 1 FROM web_used_codes WHERE code = ?", (expected_clean,)) as cur:
            if await cur.fetchone():
                request.session["verify_error"] = i18n.t(get_lang(request), "verify_bad_code")
                return RedirectResponse("/", status_code=303)
        await db.execute(
            "INSERT OR IGNORE INTO web_used_codes (code, user_id, used_at) VALUES (?, ?, ?)",
            (expected_clean, int(user["id"]), now),
        )
        await db.commit()
    except Exception:
        pass
    user["web_verified"] = True
    user["can_access"] = True
    request.session["user"] = user
    request.session.pop("pending_verify", None)
    request.session.pop("verify_error", None)
    try:
        await upsert_web_user(db, user, verified=1, verify_code="", verify_expires=0)
        await audit_log(db, int(user["id"]), "web_verify", int(user["id"]), "login verified")
    except Exception:
        pass
    return RedirectResponse("/", status_code=303)

@app.post("/verify/resend")
async def verify_resend(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    lang = get_lang(request)
    now = int(time.time())
    last = int(request.session.get("last_code_sent") or 0)
    wait = 60 - (now - last)
    if last and wait > 0:
        request.session["verify_error"] = i18n.t(lang, "verify_resend_wait", sec=wait)
        return RedirectResponse("/", status_code=303)
    await ensure_extra_tables(db)
    vcode = f"{random.randint(0, 99999999):08d}"
    expires = now + 10 * 60
    await upsert_web_user(db, user, verified=0, verify_code=vcode, verify_expires=expires)
    dm_ok = await da.send_login_code_dm(int(user["id"]), vcode, lang)
    request.session["dm_ok"] = bool(dm_ok)
    request.session["last_code_sent"] = now
    if dm_ok:
        request.session.pop("verify_error", None)
    else:
        request.session["verify_error"] = i18n.t(lang, "verify_dm_fail")
        # Показываем код в флеш при ошибке
        request.session["flash"] = (
            f"⚠️ Повторная отправка не удалась. Ваш код: <code>{vcode}</code>. "
            "Введите вручную."
        )
    return RedirectResponse("/", status_code=303)


@app.get("/admin/users", response_class=HTMLResponse)
async def admin_users(
    request: Request,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    if not is_bot_owner_session(user):
        raise HTTPException(403, "Owner only")
    await ensure_extra_tables(db)
    async with db.execute("SELECT * FROM web_users ORDER BY last_seen DESC LIMIT 300") as cur:
        rows = [dict(r) for r in await cur.fetchall()]
    cards = await cards_for_rows(rows, "user_id")
    return render(request, "admin_users.html", {
        "rows": rows, "cards": cards, "page": "admin",
    })


@app.post("/admin/users/{user_id}/block")
async def admin_block(
    request: Request,
    user_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    if not is_bot_owner_session(user):
        raise HTTPException(403, "Owner only")
    if int(user_id) == int(user["id"]):
        request.session["flash"] = "Cannot block yourself"
        return RedirectResponse("/admin/users", status_code=303)
    owner_id = int(da.OWNER_ID or 0)
    if owner_id and int(user_id) == owner_id:
        request.session["flash"] = "Cannot block bot owner"
        return RedirectResponse("/admin/users", status_code=303)
    await ensure_extra_tables(db)
    await db.execute(
        "UPDATE web_users SET blocked = 1 WHERE user_id = ?",
        (int(user_id),),
    )
    await db.commit()
    return RedirectResponse("/admin/users", status_code=303)


@app.post("/admin/users/{user_id}/unblock")
async def admin_unblock(
    request: Request,
    user_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    if not is_bot_owner_session(user):
        raise HTTPException(403, "Owner only")
    await ensure_extra_tables(db)
    await db.execute(
        "UPDATE web_users SET blocked = 0 WHERE user_id = ?",
        (int(user_id),),
    )
    await db.commit()
    return RedirectResponse("/admin/users", status_code=303)





@app.post("/admin/users/{user_id}/force-reverify")
async def admin_force_reverify(
    request: Request,
    user_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    if not is_bot_owner_session(user):
        raise HTTPException(403, "Owner only")
    if int(user_id) == int(user["id"]):
        request.session["flash"] = "Cannot reverify yourself this way"
        return RedirectResponse("/admin/users", status_code=303)
    await ensure_extra_tables(db)
    await db.execute(
        "UPDATE web_users SET verified = 0, verify_code = '', verify_expires = 0 WHERE user_id = ?",
        (int(user_id),),
    )
    await db.commit()
    await audit_log(db, int(user["id"]), "force_reverify", int(user_id), "")
    request.session["flash"] = f"User {user_id} must verify again"
    return RedirectResponse("/admin/users", status_code=303)


@app.post("/admin/purge-audit")
async def admin_purge_audit(
    request: Request,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    if not is_bot_owner_session(user):
        raise HTTPException(403, "Owner only")
    await db.execute("DELETE FROM web_audit")
    await db.commit()
    request.session["flash"] = "Audit log cleared"
    return RedirectResponse("/audit", status_code=303)


@app.get("/audit", response_class=HTMLResponse)
async def audit_page(request: Request, db: aiosqlite.Connection = Depends(get_db), user: dict = Depends(require_user)):
    if not is_bot_owner_session(user):
        raise HTTPException(403, "Owner only")
    try:
        await ensure_extra_tables(db)
    except Exception as e:
        print(f"[audit] ensure_extra: {e}")
    rows = []
    try:
        async with db.execute("SELECT * FROM web_audit ORDER BY timestamp DESC LIMIT 300") as cur:
            rows = [dict(r) for r in await cur.fetchall()]
    except Exception as e:
        print(f"[audit] query: {e}")
        rows = []
    try:
        cards = await cards_for_rows(rows, "actor_id", "target_id")
    except Exception as e:
        print(f"[audit] cards: {e}")
        cards = {}
    try:
        return render(request, "audit.html", {"rows": rows, "cards": cards, "page": "audit"})
    except Exception as e:
        print(f"[audit] render: {e}")
        return HTMLResponse(f"<h3>Audit</h3><p>{len(rows)} rows</p><pre>{e}</pre>", status_code=200)




def _parse_attachments(row: Dict) -> List[str]:
    """Return list of attachment URLs from row.attachments JSON or body footer."""
    import json as _json
    atts: List[str] = []
    raw = (row or {}).get("attachments") or ""
    if raw:
        try:
            data = _json.loads(raw)
            if isinstance(data, list):
                atts = [str(x) for x in data if x]
        except Exception:
            pass
    if atts:
        return atts
    body = (row or {}).get("body") or ""
    if "Attachments:" in body:
        part = body.split("Attachments:", 1)[1]
        for line in part.splitlines():
            line = line.strip()
            if line.startswith("/static/") or line.startswith("http"):
                atts.append(line)
    return atts


def _strip_attachment_footer(body: str) -> str:
    if not body:
        return ""
    marker = "Attachments:"
    if marker in body:
        return body.split(marker, 1)[0].strip()
    return body.strip()


@app.get("/forum", response_class=HTMLResponse)
async def forum_list(
    request: Request,
    q: str = "",
    status: str = "all",
    kind: str = "all",
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    await ensure_extra_tables(db)
    q = (q or "").strip()
    sql = "SELECT * FROM web_forum WHERE 1=1"
    args: list = []
    if status and status != "all":
        sql += " AND status = ?"
        args.append(status)
    if kind and kind != "all":
        sql += " AND IFNULL(tags,'') LIKE ?"
        args.append(f"%{kind}%")
    if q:
        sql += " AND (title LIKE ? OR body LIKE ? OR IFNULL(tags,'') LIKE ?)"
        args.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
    sql += " ORDER BY updated_at DESC LIMIT 150"
    async with db.execute(sql, args) as cur:
        rows = [dict(r) for r in await cur.fetchall()]
    for r in rows:
        r["attachments_list"] = _parse_attachments(r)
        r["body_clean"] = _strip_attachment_footer(r.get("body") or "")
        r["preview"] = (r["body_clean"] or "")[:140]
    cards = await cards_for_rows(rows, "author_id")
    return render(request, "forum.html", {
        "rows": rows, "cards": cards, "page": "forum",
        "q": q, "status": status, "kind": kind,
    })


@app.get("/forum/{post_id}", response_class=HTMLResponse)
async def forum_detail(
    request: Request,
    post_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    await ensure_extra_tables(db)
    async with db.execute("SELECT * FROM web_forum WHERE id = ?", (post_id,)) as cur:
        row = await cur.fetchone()
    if not row:
        raise HTTPException(404, "Post not found")
    post = dict(row)
    post["attachments_list"] = _parse_attachments(post)
    post["body_clean"] = _strip_attachment_footer(post.get("body") or "")
    async with db.execute(
        "SELECT * FROM web_forum_replies WHERE post_id = ? ORDER BY created_at ASC",
        (post_id,),
    ) as cur:
        replies = [dict(r) for r in await cur.fetchall()]
    cards = await cards_for_rows([post] + replies, "author_id")
    return render(request, "forum_detail.html", {
        "post": post, "replies": replies, "cards": cards, "page": "forum",
    })



@app.post("/forum/new")
async def forum_new(
    request: Request,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    await ensure_extra_tables(db)
    form = await request.form()
    title = str(form.get("title") or "").strip()
    body = str(form.get("body") or "").strip()
    kind = str(form.get("kind") or "bug").strip().lower()
    if not title or not body:
        raise HTTPException(400, "Title and body required")
    kind = kind if kind in ("bug", "idea") else "bug"
    now = int(time.time())
    upload_dir = WEB_ROOT / "static" / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    ALLOWED_EXT = {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg",
        ".mp4", ".webm", ".mov", ".m4v", ".avi",
    }
    MAX_BYTES = 25 * 1024 * 1024  # 25 MB for video
    saved = []
    for key, val in form.multi_items():
        if key != "files":
            continue
        filename = getattr(val, "filename", None) or ""
        if not filename:
            continue
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXT:
            continue
        safe = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)[:80]
        dest_name = f"{int(user['id'])}_{now}_{safe}"
        dest = upload_dir / dest_name
        try:
            data = await val.read()
            if len(data) > MAX_BYTES:
                continue
            # light magic-byte check for common images / reject empty
            if len(data) < 12:
                continue
            dest.write_bytes(data)
            saved.append("/static/uploads/" + dest_name)
        except Exception:
            pass
    import json as _json
    att_json = _json.dumps(saved) if saved else "[]"
    try:
        await db.execute(
            "INSERT INTO web_forum (author_id, title, body, tags, status, created_at, updated_at, attachments) VALUES (?,?,?,?,?,?,?,?)",
            (user["id"], title, body, kind, "open", now, now, att_json),
        )
    except Exception:
        await db.execute(
            "INSERT INTO web_forum (author_id, title, body, tags, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (user["id"], title, body, kind, "open", now, now),
        )
    await db.commit()
    await audit_log(db, int(user["id"]), "forum_new", None, f"[{kind}] {title[:80]}")
    request.session["flash"] = f"Post created: {title[:40]}"
    return RedirectResponse("/forum", status_code=303)




@app.post("/forum/{post_id}/status")
async def forum_status(
    request: Request,
    post_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
    status: str = Form(...),
):
    if not is_bot_owner_session(user):
        raise HTTPException(403, "Owner only")
    st_map = {
        "open": "open",
        "review": "review",
        "on review": "review",
        "resolved": "resolved",
        "solved": "resolved",
        "rejected": "rejected",
    }
    st = st_map.get((status or "").strip().lower(), "open")
    await db.execute(
        "UPDATE web_forum SET status = ?, updated_at = ? WHERE id = ?",
        (st, int(time.time()), post_id),
    )
    await db.commit()
    await audit_log(db, int(user["id"]), "forum_status", None, f"#{post_id} -> {st}")
    request.session["flash"] = f"Post #{post_id}: {st}"
    return RedirectResponse(f"/forum/{post_id}", status_code=303)


@app.post("/forum/{post_id}/delete")
async def forum_delete(
    request: Request,
    post_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    if not is_bot_owner_session(user):
        raise HTTPException(403, "Owner only")
    await db.execute("DELETE FROM web_forum_replies WHERE post_id = ?", (post_id,))
    await db.execute("DELETE FROM web_forum WHERE id = ?", (post_id,))
    await db.commit()
    await audit_log(db, int(user["id"]), "forum_delete", None, f"#{post_id}")
    request.session["flash"] = f"Post #{post_id} deleted"
    return RedirectResponse("/forum", status_code=303)


@app.post("/forum/{post_id}/reply")
async def forum_reply(
    request: Request,
    post_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
    body: str = Form(...),
):
    await ensure_extra_tables(db)
    now = int(time.time())
    await db.execute(
        "INSERT INTO web_forum_replies (post_id, author_id, body, created_at) VALUES (?,?,?,?)",
        (post_id, user["id"], body.strip(), now),
    )
    await db.execute("UPDATE web_forum SET updated_at = ? WHERE id = ?", (now, post_id))
    await db.commit()
    request.session["flash"] = "Reply added"
    return RedirectResponse(f"/forum/{post_id}", status_code=303)


@app.get("/updates", response_class=HTMLResponse)
async def updates_page(request: Request, user: dict = Depends(require_user)):
    entries = _parse_changelog(get_lang(request))
    return render(request, "updates.html", {"entries": entries, "page": "updates"})


@app.get("/updates/{slug}", response_class=HTMLResponse)
async def updates_detail(request: Request, slug: str, user: dict = Depends(require_user)):
    entries = _parse_changelog(get_lang(request))
    entry = next((e for e in entries if e["slug"] == slug), None)
    if not entry:
        raise HTTPException(404, "Update not found")
    return render(request, "update_detail.html", {"entry": entry, "page": "updates"})


def _parse_changelog(lang: str = "ru") -> List[Dict]:
    """Load language-specific update log (single release entry)."""
    entries: List[Dict] = []
    name = "UPDATE_LOG_ENG.md" if (lang or "ru").startswith("en") else "UPDATE_LOG.md"
    path = None
    for base in (WEB_ROOT, ROOT):
        cand = base / name
        if cand.exists():
            path = cand
            break
    # fallback to the other language file
    if not path:
        alt = "UPDATE_LOG.md" if name.endswith("_ENG.md") else "UPDATE_LOG_ENG.md"
        for base in (WEB_ROOT, ROOT):
            cand = base / alt
            if cand.exists():
                path = cand
                break
    if not path:
        return [{"slug": "empty", "title": "No updates", "date": "", "body": "—", "preview": ""}]
    try:
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        text = ""
    if not text:
        return [{"slug": "empty", "title": "No updates", "date": "", "body": "—", "preview": ""}]
    mtitle = re.search(r"(?m)^#\s+(.+)$", text)
    title = (mtitle.group(1).strip() if mtitle else path.stem)
    date = ""
    mdate = re.search(
        r"(?i)\*\*(?:Дата|Date):?\*\*\s*([0-9]{1,2}[./-][0-9]{1,2}[./-][0-9]{2,4})",
        text,
    )
    if not mdate:
        mdate = re.search(
            r"(\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[./]\d{1,2}[./]\d{2,4})",
            text[:400],
        )
    if mdate:
        date = mdate.group(1)
    slug = "release-2026-09-13"
    preview = re.sub(r"\s+", " ", text)[:180]
    entries.append({
        "slug": slug,
        "title": title,
        "date": date,
        "body": text,
        "preview": preview,
    })
    return entries


# ── Dashboard ────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    db: aiosqlite.Connection = Depends(get_db),
):
    from fastapi.responses import HTMLResponse as _HTML
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    empty_stats = {
        "active_vouches": 0, "total_vouches": 0, "inactive": 0, "vacation": 0,
        "non_active": 0, "warns": 0, "strikes": 0, "demotes": 0, "rests": 0,
    }
    ctx = {
        "stats": dict(empty_stats),
        "due_vouches": [],
        "recent_inactive": [],
        "cards": {},
        "page": "dashboard",
    }
    if not user.get("web_verified"):
        try:
            return render(request, "dashboard.html", ctx)
        except Exception as e:
            print(f"[dashboard] render unverified: {e}")
            return _HTML("<h3>Verify required. <a href='/verify'>/verify</a></h3>", status_code=200)

    try:
        user = await require_user(request)
    except HTTPException:
        raise
    except Exception as e:
        print(f"[dashboard] require_user: {e}")

    try:
        request.session["bot_avatar"] = await get_bot_avatar_url()
    except Exception:
        pass

    try:
        await ensure_extra_tables(db)
    except Exception as e:
        print(f"[dashboard] ensure_extra_tables: {e}")

    async def count(sql: str, args=()):
        try:
            async with db.execute(sql, args) as cur:
                row = await cur.fetchone()
                if not row:
                    return 0
                if isinstance(row, dict):
                    return int(list(row.values())[0] or 0)
                return int(list(row)[0] or 0)
        except Exception as e:
            print(f"[dashboard] count: {e}")
            return 0

    try:
        ctx["stats"] = {
            "active_vouches": await count("SELECT COUNT(*) FROM vouches WHERE active = 1"),
            "total_vouches": await count("SELECT COUNT(*) FROM vouches"),
            "inactive": await count("SELECT COUNT(*) FROM inactive"),
            "vacation": await count("SELECT COUNT(*) FROM inactive WHERE type = 'Vacation'"),
            "non_active": await count("SELECT COUNT(*) FROM inactive WHERE type = 'Non Active'"),
            "warns": await count("SELECT COUNT(*) FROM staff_warns"),
            "strikes": await count("SELECT COUNT(*) FROM staff_strikes"),
            "demotes": await count("SELECT COUNT(*) FROM staff_demotes"),
            "rests": await count("SELECT COUNT(*) FROM staff_rests"),
        }
    except Exception as e:
        print(f"[dashboard] stats block: {e}")

    due_vouches, recent_raw = [], []
    try:
        async with db.execute(
            "SELECT * FROM vouches WHERE active = 1 ORDER BY next_vouch_timestamp ASC LIMIT 8"
        ) as cur:
            rows = await cur.fetchall()
            due_vouches = [dict(r) for r in rows]
    except Exception as e:
        print(f"[dashboard] due_vouches: {e}")
    try:
        async with db.execute(
            "SELECT * FROM inactive ORDER BY date_added DESC LIMIT 40"
        ) as cur:
            rows = await cur.fetchall()
            recent_raw = [dict(r) for r in rows]
        try:
            recent_inactive = merge_inactive_rows(recent_raw)[:8]
        except Exception:
            recent_inactive = recent_raw[:8]
    except Exception as e:
        print(f"[dashboard] inactive: {e}")
        recent_inactive = []

    cards = {}
    try:
        cards = await cards_for_rows(due_vouches + recent_raw, "user_id")
    except Exception as e:
        print(f"[dashboard] cards: {e}")

    ctx.update({
        "stats": ctx["stats"],
        "due_vouches": due_vouches,
        "recent_inactive": recent_inactive,
        "cards": cards,
        "page": "dashboard",
    })
    try:
        return render(request, "dashboard.html", ctx)
    except Exception as e:
        print(f"[dashboard] RENDER FAILED: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        # last resort — page that never 500s
        s = ctx["stats"]
        html = (
            "<html><body style='background:#080F25;color:#fff;font-family:sans-serif;padding:24px'>"
            "<h1>Dashboard</h1>"
            f"<p>Vouches active: {s.get('active_vouches',0)} / total {s.get('total_vouches',0)}</p>"
            f"<p>Inactive: {s.get('inactive',0)} · Vac: {s.get('vacation',0)} · NA: {s.get('non_active',0)}</p>"
            f"<p>Warns: {s.get('warns',0)} · Strikes: {s.get('strikes',0)}</p>"
            "<p><a style='color:#6C72FF' href='/staff'>Staff</a> · "
            "<a style='color:#6C72FF' href='/logout'>Logout</a></p>"
            f"<pre style='color:#7E89AC;font-size:12px'>{type(e).__name__}: {e}</pre>"
            "</body></html>"
        )
        return _HTML(html, status_code=200)

    user = await require_user(request)
    request.session["bot_avatar"] = await get_bot_avatar_url()
    await ensure_extra_tables(db)

    async def count(sql: str, args=()):
        async with db.execute(sql, args) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0

    stats = {
        "active_vouches": await count("SELECT COUNT(*) FROM vouches WHERE active = 1"),
        "total_vouches": await count("SELECT COUNT(*) FROM vouches"),
        "inactive": await count("SELECT COUNT(*) FROM inactive"),
        "vacation": await count("SELECT COUNT(*) FROM inactive WHERE type = 'Vacation'"),
        "non_active": await count("SELECT COUNT(*) FROM inactive WHERE type = 'Non Active'"),
        "warns": await count("SELECT COUNT(*) FROM staff_warns"),
        "strikes": await count("SELECT COUNT(*) FROM staff_strikes"),
        "demotes": await count("SELECT COUNT(*) FROM staff_demotes"),
        "rests": await count("SELECT COUNT(*) FROM staff_rests"),
    }

    async with db.execute(
        "SELECT * FROM vouches WHERE active = 1 ORDER BY next_vouch_timestamp ASC LIMIT 8"
    ) as cur:
        due_vouches = [dict(r) for r in await cur.fetchall()]

    async with db.execute(
        "SELECT * FROM inactive ORDER BY date_added DESC LIMIT 40"
    ) as cur:
        recent_raw = [dict(r) for r in await cur.fetchall()]
    recent_inactive = merge_inactive_rows(recent_raw)[:8]

    cards = await cards_for_rows(due_vouches + recent_raw, "user_id")

    return render(request, "dashboard.html", {
        "stats": stats,
        "due_vouches": due_vouches,
        "recent_inactive": recent_inactive,
        "cards": cards,
        "page": "dashboard",
    })


# ── Staff ────────────────────────────────────────────────────────────────────

@app.get("/staff", response_class=HTMLResponse)
async def staff_search(
    request: Request,
    q: str = "",
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    await ensure_extra_tables(db)
    results = []
    if q.strip():
        like = f"%{q.strip()}%"
        async with db.execute(
            """
            SELECT user_id, MAX(username) AS username FROM (
                SELECT user_id, CAST(user_id AS TEXT) AS username FROM vouches
                UNION ALL
                SELECT user_id, IFNULL(username, CAST(user_id AS TEXT)) FROM inactive
                UNION ALL
                SELECT user_id, IFNULL(username, CAST(user_id AS TEXT)) FROM staff_warns
                UNION ALL
                SELECT user_id, IFNULL(username, CAST(user_id AS TEXT)) FROM staff_strikes
            )
            WHERE CAST(user_id AS TEXT) LIKE ?
               OR IFNULL(username, '') LIKE ?
            GROUP BY user_id
            ORDER BY username
            LIMIT 50
            """,
            (like, like),
        ) as cur:
            results = [dict(r) for r in await cur.fetchall()]

    cards = await cards_for_rows(results, "user_id")
    return render(request, "staff.html", {
        "q": q, "results": results, "cards": cards, "page": "staff",
    })


@app.get("/staff/{user_id}", response_class=HTMLResponse)
async def staff_profile(
    request: Request,
    user_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    await ensure_extra_tables(db)

    async def fetch(sql, args):
        async with db.execute(sql, args) as cur:
            return [dict(r) for r in await cur.fetchall()]

    vouches = await fetch("SELECT * FROM vouches WHERE user_id = ? ORDER BY timestamp DESC", (user_id,))
    warns = await fetch("SELECT * FROM staff_warns WHERE user_id = ? ORDER BY timestamp DESC", (user_id,))
    strikes = await fetch("SELECT * FROM staff_strikes WHERE user_id = ? ORDER BY timestamp DESC", (user_id,))
    demotes = await fetch("SELECT * FROM staff_demotes WHERE user_id = ? ORDER BY timestamp DESC", (user_id,))
    rests = await fetch("SELECT * FROM staff_rests WHERE user_id = ? AND (rest_type = 'Vacation' OR rest_type LIKE '%Vacation%' OR rest_type LIKE '%acation%') ORDER BY date_added DESC", (user_id,))
    inactive = await fetch("SELECT * FROM inactive WHERE user_id = ?", (user_id,))

    all_rows = vouches + warns + strikes + demotes + rests + inactive
    cards = await cards_for_rows(all_rows, "user_id", "vouched_by", "supervisor_id", "given_by", "demoted_by", "added_by")
    profile_card = await da.get_user_card(user_id)

    return render(request, "profile.html", {
        "user_id": user_id,
        "profile_card": profile_card,
        "username": profile_card.get("display_name") or str(user_id),
        "vouches": vouches,
        "warns": warns,
        "strikes": strikes,
        "demotes": demotes,
        "rests": rests,
        "inactive": inactive,
        "cards": cards,
        "page": "staff",
    })


# ── Vouches ──────────────────────────────────────────────────────────────────

@app.get("/vouches", response_class=HTMLResponse)
async def vouches_list(
    request: Request,
    filter: str = "active",
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    if filter == "active":
        sql = "SELECT * FROM vouches WHERE active = 1 ORDER BY next_vouch_timestamp ASC"
    elif filter == "inactive":
        sql = "SELECT * FROM vouches WHERE active = 0 ORDER BY timestamp DESC LIMIT 100"
    else:
        sql = "SELECT * FROM vouches ORDER BY timestamp DESC LIMIT 150"

    async with db.execute(sql) as cur:
        rows = [dict(r) for r in await cur.fetchall()]
    cards = await cards_for_rows(rows, "user_id", "vouched_by", "supervisor_id")
    return render(request, "vouches.html", {
        "rows": rows, "filter": filter, "cards": cards, "page": "vouches",
    })


@app.post("/vouches/{vouch_id}/rmdays")
async def vouch_rmdays(
    request: Request,
    vouch_id: int,
    days: int = Form(1),
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    perms = user.get("permissions") or {}
    if not (perms.get("rmdays") or perms.get("is_owner") or perms.get("manage_discipline")):
        raise HTTPException(403, "Недостаточно прав: rmdays")
    try:
        days = int(days or 1)
    except Exception:
        days = 1
    if days < 1:
        days = 1
    async with db.execute("SELECT * FROM vouches WHERE id = ?", (vouch_id,)) as cur:
        row = await cur.fetchone()
    if not row:
        raise HTTPException(404, "vouch not found")
    row = dict(row)
    now = int(time.time())
    next_ts = row.get("next_vouch_timestamp")
    # If next date missing — base on now (still allow removing days)
    base = int(next_ts) if next_ts else now
    new_next = max(now, base - days * 86400)
    # days_removed column may be missing on old DBs
    try:
        await db.execute(
            """UPDATE vouches
               SET next_vouch_timestamp = ?,
                   days_removed = COALESCE(days_removed, 0) + ?,
                   notified = 0
               WHERE id = ?""",
            (new_next, days, vouch_id),
        )
    except Exception:
        await db.execute(
            "UPDATE vouches SET next_vouch_timestamp = ?, notified = 0 WHERE id = ?",
            (new_next, vouch_id),
        )
    await db.commit()
    try:
        await audit_log(db, int(user["id"]), "rmdays", int(row.get("user_id") or 0), f"vouch {row.get('vouch_code') or row.get('id') or vouch_id}: -{days}d")
    except Exception:
        pass
    code = row.get("vouch_code") or row.get("id") or vouch_id
    request.session["flash"] = f"Removed {days}d from vouch {code}"
    return RedirectResponse("/vouches?filter=active", status_code=303)


@app.post("/vouches/{vouch_id}/deactivate")
async def vouch_deactivate(
    request: Request,
    vouch_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_perm("vouch_deactivate")),
):
    await db.execute("UPDATE vouches SET active = 0 WHERE id = ?", (vouch_id,))
    await db.commit()
    request.session["flash"] = f"Vouch #{vouch_id} deactivated"
    return RedirectResponse("/vouches?filter=active", status_code=303)


# ── Inactive ─────────────────────────────────────────────────────────────────

@app.get("/inactive", response_class=HTMLResponse)
async def inactive_list(
    request: Request,
    type: str = "all",
    q: str = "",
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    q = (q or "").strip()
    if type in ("Vacation", "Non Active"):
        if q:
            sql, args = (
                "SELECT * FROM inactive WHERE type = ? AND (CAST(user_id AS TEXT) LIKE ? OR IFNULL(username,'') LIKE ?) ORDER BY date_added DESC",
                (type, f"%{q}%", f"%{q}%"),
            )
        else:
            sql, args = "SELECT * FROM inactive WHERE type = ? ORDER BY date_added DESC", (type,)
    else:
        if q:
            sql, args = (
                "SELECT * FROM inactive WHERE CAST(user_id AS TEXT) LIKE ? OR IFNULL(username,'') LIKE ? ORDER BY date_added DESC",
                (f"%{q}%", f"%{q}%"),
            )
        else:
            sql, args = "SELECT * FROM inactive ORDER BY date_added DESC", ()
    async with db.execute(sql, args) as cur:
        raw_rows = [dict(r) for r in await cur.fetchall()]
    # When filtering by single type keep flat; "all" merges dual statuses
    if type in ("Vacation", "Non Active"):
        rows = raw_rows
        grouped = False
    else:
        rows = merge_inactive_rows(raw_rows)
        grouped = True
    cards = await cards_for_rows(raw_rows, "user_id", "added_by")
    return render(request, "inactive.html", {
        "rows": rows, "type": type, "cards": cards, "page": "inactive",
        "grouped": grouped, "q": q,
    })


@app.post("/inactive/add")
async def inactive_add(
    request: Request,
    user_id: str = Form(""),
    username: str = Form(""),
    inactive_type: str = Form(...),
    reason: str = Form("Not specified"),
    days: int = Form(0),
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_perm("manage_inactive")),
):
    if inactive_type not in ("Vacation", "Non Active"):
        raise HTTPException(400, "invalid type")
    uid, uname = await resolve_user_ref(user_id, username)
    if not uid:
        raise HTTPException(400, "User not found — укажи ID или username")
    ts = int(time.time())
    end_ts = ts + days * 86400 if days > 0 else None
    await db.execute(
        """INSERT OR REPLACE INTO inactive
           (user_id, username, type, added_by, reason, date_added, end_timestamp)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (uid, uname, inactive_type, user["id"], reason, ts, end_ts),
    )
    await db.execute(
        """INSERT INTO staff_rests
           (source_key, user_id, username, rest_type, added_by, reason, date_added, end_timestamp)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (f"{uid}:{inactive_type}:{ts}", uid, uname,
         inactive_type, user["id"], reason, ts, end_ts),
    )
    await db.commit()
    await audit_log(db, int(user["id"]), "inactive_add", uid, f"{inactive_type}: {reason}")
    return RedirectResponse("/inactive", status_code=303)


@app.post("/inactive/remove")
async def inactive_remove(
    request: Request,
    user_id: int = Form(...),
    inactive_type: str = Form(...),
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_perm("manage_inactive")),
):
    await db.execute(
        "DELETE FROM inactive WHERE user_id = ? AND type = ?",
        (int(user_id), inactive_type),
    )
    await db.commit()
    await audit_log(db, int(user["id"]), "remove_inactive", int(user_id), inactive_type)
    request.session["flash"] = f"Removed {inactive_type} for {user_id}"
    return RedirectResponse("/inactive", status_code=303)


# ── Discipline ───────────────────────────────────────────────────────────────

@app.get("/discipline", response_class=HTMLResponse)
async def discipline(
    request: Request,
    tab: str = "strikes",
    q: str = "",
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    await ensure_extra_tables(db)
    q = (q or "").strip()
    now = int(time.time())
    if q:
        like = f"%{q}%"
        async with db.execute(
            """SELECT * FROM staff_warns WHERE CAST(id AS TEXT) LIKE ? OR CAST(user_id AS TEXT) LIKE ?
               OR IFNULL(username,'') LIKE ? ORDER BY timestamp DESC LIMIT 150""",
            (like, like, like),
        ) as cur:
            warns = [dict(r) for r in await cur.fetchall()]
        async with db.execute(
            """SELECT * FROM staff_strikes WHERE CAST(id AS TEXT) LIKE ? OR CAST(user_id AS TEXT) LIKE ?
               OR IFNULL(username,'') LIKE ? ORDER BY timestamp DESC LIMIT 150""",
            (like, like, like),
        ) as cur:
            strikes = [dict(r) for r in await cur.fetchall()]
    else:
        async with db.execute("SELECT * FROM staff_warns ORDER BY timestamp DESC LIMIT 100") as cur:
            warns = [dict(r) for r in await cur.fetchall()]
        async with db.execute("SELECT * FROM staff_strikes ORDER BY timestamp DESC LIMIT 100") as cur:
            strikes = [dict(r) for r in await cur.fetchall()]
    for r in warns:
        end = r.get("end_timestamp")
        active = r.get("active")
        if active is not None and int(active) == 0:
            r["status"] = "Expired"
        elif end and int(end) <= now:
            r["status"] = "Expired"
        else:
            r["status"] = "Active"
    for r in strikes:
        end = r.get("end_timestamp")
        active = r.get("active")
        if active is not None and int(active) == 0:
            r["status"] = "Expired"
        elif end and int(end) <= now:
            r["status"] = "Expired"
        else:
            r["status"] = "Active"
    cards = await cards_for_rows(warns + strikes, "user_id", "given_by")
    return render(request, "discipline.html", {
        "warns": warns, "strikes": strikes, "tab": tab, "cards": cards, "page": "discipline", "q": q,
    })


@app.post("/discipline/warn")
async def add_warn(
    request: Request,
    user_id: str = Form(""),
    username: str = Form(""),
    reason: str = Form("No reason"),
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_perm("manage_discipline")),
):
    uid, uname = await resolve_user_ref(user_id, username)
    if not uid:
        raise HTTPException(400, "User not found")
    ts = int(time.time())
    end_ts = ts + 15 * 86400
    import hashlib
    from datetime import datetime as _dt
    _ts = _dt.now().strftime("%Y%m%d%H%M%S")
    warn_id = f"W_{_ts[:8]}_{hashlib.md5(_ts.encode()).hexdigest()[:7]}"
    # Ensure active column
    try:
        await db.execute("ALTER TABLE staff_warns ADD COLUMN active INTEGER DEFAULT 1")
        await db.commit()
    except Exception:
        pass
    await db.execute(
        """INSERT INTO staff_warns (id, user_id, username, given_by, reason, timestamp, end_timestamp, active)
           VALUES (?, ?, ?, ?, ?, ?, ?, 1)""",
        (warn_id, int(uid), uname or str(uid), int(user["id"]), reason or "No reason", ts, end_ts),
    )
    await db.commit()
    await audit_log(db, int(user["id"]), "add_warn", int(uid), f"{warn_id}: {reason}")
    request.session["flash"] = f"Warn issued: {warn_id} → {uname or uid}"
    return RedirectResponse("/discipline?tab=warns", status_code=303)


@app.post("/discipline/strike")
async def add_strike(
    request: Request,
    user_id: str = Form(""),
    username: str = Form(""),
    reason: str = Form("No reason"),
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_perm("manage_discipline")),
):
    uid, uname = await resolve_user_ref(user_id, username)
    if not uid:
        raise HTTPException(400, "User not found")
    ts = int(time.time())
    end_ts = ts + 30 * 86400
    import hashlib
    from datetime import datetime as _dt
    _ts = _dt.now().strftime("%Y%m%d%H%M%S")
    strike_id = f"S_{_ts[:8]}_{hashlib.md5((_ts + "s").encode()).hexdigest()[:7]}"
    try:
        await db.execute("ALTER TABLE staff_strikes ADD COLUMN active INTEGER DEFAULT 1")
        await db.commit()
    except Exception:
        pass
    await db.execute(
        """INSERT INTO staff_strikes (id, user_id, username, given_by, reason, timestamp, end_timestamp, active)
           VALUES (?, ?, ?, ?, ?, ?, ?, 1)""",
        (strike_id, int(uid), uname or str(uid), int(user["id"]), reason or "No reason", ts, end_ts),
    )
    await db.commit()
    await audit_log(db, int(user["id"]), "add_strike", int(uid), f"{strike_id}: {reason}")
    request.session["flash"] = f"Strike issued: {strike_id} → {uname or uid}"
    return RedirectResponse("/discipline?tab=strikes", status_code=303)



@app.post("/discipline/rmwarn")
async def rm_warn(
    request: Request,
    warn_id: str = Form(""),
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_perm("manage_discipline")),
):
    warn_id = (warn_id or "").strip()
    if not warn_id or warn_id.lower() == "none":
        request.session["flash"] = "Invalid warn id"
        return RedirectResponse("/discipline?tab=warns", status_code=303)
    await db.execute("DELETE FROM staff_warns WHERE id = ?", (warn_id,))
    await db.commit()
    await audit_log(db, int(user["id"]), "remove_warn", None, str(warn_id))
    request.session["flash"] = f"Warn {warn_id} removed"
    return RedirectResponse("/discipline?tab=warns", status_code=303)


@app.post("/discipline/rmstrike")
async def rm_strike(
    request: Request,
    strike_id: str = Form(""),
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_perm("manage_discipline")),
):
    strike_id = (strike_id or "").strip()
    if not strike_id or strike_id.lower() == "none":
        request.session["flash"] = "Invalid strike id"
        return RedirectResponse("/discipline?tab=strikes", status_code=303)
    await db.execute("DELETE FROM staff_strikes WHERE id = ?", (strike_id,))
    await db.commit()
    await audit_log(db, int(user["id"]), "remove_strike", None, str(strike_id))
    request.session["flash"] = f"Strike {strike_id} removed"
    return RedirectResponse("/discipline?tab=strikes", status_code=303)


# ── Demotes / Rests / Security ───────────────────────────────────────────────

@app.get("/demotes", response_class=HTMLResponse)
async def demotes_list(
    request: Request,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    await ensure_extra_tables(db)
    async with db.execute("SELECT * FROM staff_demotes ORDER BY timestamp DESC LIMIT 150") as cur:
        rows = [dict(r) for r in await cur.fetchall()]
    cards = await cards_for_rows(rows, "user_id", "demoted_by")
    return render(request, "demotes.html", {"rows": rows, "cards": cards, "page": "demotes"})


@app.get("/rests", response_class=HTMLResponse)
async def rests_list(
    request: Request,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    await ensure_extra_tables(db)
    async with db.execute("SELECT * FROM staff_rests WHERE rest_type = 'Vacation' OR rest_type LIKE '%acation%' ORDER BY date_added DESC LIMIT 200") as cur:
        rows = [dict(r) for r in await cur.fetchall()]
    cards = await cards_for_rows(rows, "user_id", "added_by")
    return render(request, "rests.html", {"rows": rows, "cards": cards, "page": "rests"})


@app.get("/security", response_class=HTMLResponse)
async def security_page(
    request: Request,
    user: dict = Depends(require_perm("view_security")),
):
    cfg = {
        "GUILD_ID": os.getenv("GUILD_ID", ""),
        "OWNER_ID": os.getenv("OWNER_ID", ""),
        "OWNER_ROLE_IDS": os.getenv("OWNER_ROLE_IDS", ""),
        "CO_OWNER_ROLE_IDS": os.getenv("CO_OWNER_ROLE_IDS", ""),
        "ALERT_USER_IDS": os.getenv("ALERT_USER_IDS", ""),
        "SECURITY_LOG_CHANNEL_ID": os.getenv("SECURITY_LOG_CHANNEL_ID", ""),
        "ANTINUKE_WINDOW_SECONDS": os.getenv("ANTINUKE_WINDOW_SECONDS", "120"),
        "ANTINUKE_DEMOTE_THRESHOLD": os.getenv("ANTINUKE_DEMOTE_THRESHOLD", "6"),
        "ANTINUKE_RESTORE_THRESHOLD": os.getenv("ANTINUKE_RESTORE_THRESHOLD", "2"),
        "ANTINUKE_DESTRUCTIVE_THRESHOLD": os.getenv("ANTINUKE_DESTRUCTIVE_THRESHOLD", "15"),
        "has_encrypted_token": bool(os.getenv("ENCRYPTED_TOKEN")),
        "has_bot_secret": bool(os.getenv("BOT_SECRET")),
        "oauth": da.oauth_configured(),
        "redirect": da.REDIRECT_URI,
    }
    return render(request, "security.html", {"cfg": cfg, "page": "security"})


@app.get("/api/stats")
async def api_stats(
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    async def count(sql):
        async with db.execute(sql) as cur:
            return (await cur.fetchone())[0]
    return {
        "active_vouches": await count("SELECT COUNT(*) FROM vouches WHERE active = 1"),
        "inactive": await count("SELECT COUNT(*) FROM inactive"),
        "warns": await count("SELECT COUNT(*) FROM staff_warns"),
        "strikes": await count("SELECT COUNT(*) FROM staff_strikes"),
    }


# ===== CUSTOM LINKS: Join Service Webhook (Leak Detection) - commented out for now =====
# # ── Join Service Webhook (Leak Detection) ──────────────────────────────────────
#
# @app.post("/webhook/join-service/leak")
# async def join_service_leak_webhook(request: Request):
#     """
#     Webhook endpoint for join service leak detection.
#     Expected payload:
#     {
#         "type": "leak_detected",
#         "token": "abc123...",
#         "token_preview": "abc123...",
#         "place_id": "123456",
#         "job_id": "xyz789",
#         "hits": 5,
#         "unique_ips": 3,
#         "last_ip": "1.2.3.4",
#         "discord_id": 123456789,
#         "reason": "Accessed from 3 different IPs",
#         "timestamp": 1699999999
#     }
#     """
#     try:
#         payload = await request.json()
#     except Exception:
#         return JSONResponse({"ok": False, "error": "Invalid JSON"}, status_code=400)
#
#     # Verify webhook secret if configured
#     webhook_secret = os.getenv("JOIN_SERVICE_WEBHOOK_SECRET", "")
#     if webhook_secret:
#         # Check Authorization header
#         auth = request.headers.get("Authorization", "")
#         if not auth or auth != f"Bearer {webhook_secret}":
#             return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)
#
#     leak_type = payload.get("type")
#     if leak_type != "leak_detected":
#         return JSONResponse({"ok": True, "message": "Ignored non-leak event"})
#
#     token = payload.get("token")
#     discord_id = payload.get("discord_id")
#     reason = payload.get("reason")
#     place_id = payload.get("place_id")
#     job_id = payload.get("job_id")
#     hits = payload.get("hits")
#     unique_ips = payload.get("unique_ips")
#     last_ip = payload.get("last_ip")
#     timestamp = payload.get("timestamp")
#
#     print(f"🚨 LEAK WEBHOOK RECEIVED: token={token[:8] if token else '?'}… discord_id={discord_id} reason={reason}")
#
#     # Find the backup by custom_token and update with leak info
#     # The bot will pick this up in its ping loop and notify high staff
#     try:
#         async with _DbCtx() as db:
#             await ensure_extra_tables(db)
#             # First, find the backup by custom_token
#             async with db.execute(
#                 "SELECT id FROM raid_backups WHERE custom_token = ?",
#                 (token,)
#             ) as cur:
#                 row = await cur.fetchone()
#                 if row:
#                     # Safely convert row to dict
#                     import json
#                     row_dict = {}
#                     for key in row.keys():
#                         try:
#                             val = row[key]
#                             if isinstance(val, (dict, list)):
#                                 val = json.dumps(val, ensure_ascii=False)
#                             elif not isinstance(val, (str, int, float, bool, type(None))):
#                                 val = str(val)
#                             row_dict[key] = val
#                         except Exception as e:
#                             print(f"[leak_webhook] Error converting row key {key}: {e}")
#                             row_dict[key] = None
#                     backup_id = row_dict["id"]
#                     # Update the backup with leak info (leak_notified = 0 so bot will notify)
#                     await db.execute(
#                         """UPDATE raid_backups SET
#                             leak_detected_at = ?, leak_hits = ?, leak_unique_ips = ?, leak_reason = ?, leak_discord_id = ?, leak_notified = 0
#                            WHERE id = ?""",
#                         (timestamp or int(time.time()), hits, unique_ips, reason, discord_id, backup_id)
#                     )
#                     await db.commit()
#                     print(f"✅ Updated backup #{backup_id} with leak info (token={token[:8] if token else '?'}…)")
#                 else:
#                     print(f"⚠️ No backup found for token {token[:8] if token else '?'}…")
#     except Exception as e:
#         print(f"❌ Error updating raid_backups with leak info: {e}")
#
#     # Log to web_audit table for tracking
#     try:
#         async with _DbCtx() as db:
#             await ensure_extra_tables(db)
#             await db.execute(
#                 """INSERT INTO web_audit (actor_id, action, target_id, details, timestamp)
#                    VALUES (?, ?, ?, ?, ?)""",
#                 (0, "join_service_leak", discord_id or 0,
#                  f"Token: {token[:8] if token else '?'}… | Place: {place_id} | Job: {job_id} | Hits: {hits} | Unique IPs: {unique_ips} | Last IP: {last_ip} | Reason: {reason}",
#                  timestamp or int(time.time())),
#             )
#             await db.commit()
#     except Exception as e:
#         print(f"⚠️ Failed to log leak to audit: {e}")
#
#     # Also log to a dedicated leak log table if we want
#     try:
#         async with _DbCtx() as db:
#             await db.execute("""
#                 CREATE TABLE IF NOT EXISTS join_service_leaks (
#                     id INTEGER PRIMARY KEY AUTOINCREMENT,
#                     token TEXT,
#                     discord_id INTEGER,
#                     place_id TEXT,
#                     job_id TEXT,
#                     hits INTEGER,
#                     unique_ips INTEGER,
#                     last_ip TEXT,
#                     reason TEXT,
#                     timestamp INTEGER,
#                     created_at INTEGER DEFAULT (strftime('%s', 'now'))
#                 )
#             """)
#             await db.execute(
#                 """INSERT INTO join_service_leaks
#                    (token, discord_id, place_id, job_id, hits, unique_ips, last_ip, reason, timestamp)
#                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
#                 (token, discord_id, place_id, job_id, hits, unique_ips, last_ip, reason, timestamp),
#             )
#             await db.commit()
#     except Exception as e:
#         print(f"⚠️ Failed to log leak to join_service_leaks: {e}")
#
#     # NOTE: Discord webhook notification is now handled by the bot
#     # The bot detects new leaks via leak_notified=0 and sends notification pinging high staff
#
#     return JSONResponse({"ok": True, "message": "Leak notification received and stored for bot to process"})
#
#
# # ── Backup Links ──────────────────────────────────────────────────────────────────
# ===== END CUSTOM LINKS: Join Service Webhook (Leak Detection) =====

# ===== CUSTOM LINKS: call_join_service_convert (commented out for now) =====
# async def call_join_service_convert(roqol_url: str, discord_id: Optional[int] = None, webhook_url: Optional[str] = None) -> Optional[dict]:
#     """Call Join Service /convert endpoint to create a tracked link."""
#     join_service_url = os.getenv("JOIN_SERVICE_URL", "").strip()
#     if not join_service_url:
#         print("⚠️ JOIN_SERVICE_URL not set")
#         return None
#     try:
#         import aiohttp
#         payload = {"url": roqol_url}
#         if discord_id:
#             payload["discord_id"] = discord_id
#         if webhook_url:
#             payload["webhook_url"] = webhook_url
#         async with aiohttp.ClientSession(
#             timeout=aiohttp.ClientTimeout(total=10),
#             trust_env=True,  # Respect HTTPS_PROXY
#         ) as session:
#             async with session.post(
#                 f"{join_service_url.rstrip('/')}/convert",
#                 json=payload,
#             ) as resp:
#                 if resp.status >= 400:
#                     text = await resp.text()
#                     print(f"❌ Join Service /convert failed: {resp.status} {text}")
#                     return None
#                 return await resp.json()
#     except asyncio.TimeoutError:
#         print(f"❌ Join Service /convert timeout")
#         return None
#     except aiohttp.ClientConnectorError as e:
#         print(f"❌ Join Service /convert connection error: {e}")
#         return None
#     except Exception as e:
#         print(f"❌ Join Service /convert error: {type(e).__name__}: {e}")
#         return None
# ===== END CUSTOM LINKS: call_join_service_convert =====



@app.get("/backups", response_class=HTMLResponse)
async def raid_backups_page(
    request: Request,
    db: aiosqlite.Connection = Depends(get_db),
    user: dict = Depends(require_user),
):
    """List in-game raid backups (raid_backups table) — not backup_links tokens."""
    rows = []
    try:
        await ensure_extra_tables(db)
    except Exception as e:
        print(f"[backups] ensure: {e}")
    try:
        async with db.execute(
            "SELECT * FROM raid_backups ORDER BY id DESC LIMIT 200"
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
    except Exception as e:
        print(f"[backups] query: {e}")
        # table may not exist yet
        rows = []
    try:
        cards = await cards_for_rows(rows, "creator_id", "closed_by")
    except Exception:
        cards = {}
    try:
        return render(
            request,
            "backups.html",
            {"rows": rows, "cards": cards, "page": "backups"},
        )
    except Exception as e:
        print(f"[backups] render: {e}")
        # minimal fallback
        lines = []
        for r in rows[:50]:
            lines.append(
                f"#{r.get('id')} status={r.get('status')} creator={r.get('creator_id')} "
                f"link={(str(r.get('link') or r.get('original_link') or '')[:40])}"
            )
        return HTMLResponse(
            "<h3>Raid backups</h3><pre>" + "\n".join(lines) + f"</pre><p>{e}</p>",
            status_code=200,
        )


# ===== CUSTOM LINKS: Backup Links Management (commented out for now) =====
# @app.get("/backup-links", response_class=HTMLResponse)
# async def backup_links_page(
#     request: Request,
#     user: dict = Depends(require_perm("manage_backup_links")),
# ):
#     async with _DbCtx() as db:
#         await ensure_extra_tables(db)
#         async with db.execute("""
#             SELECT * FROM backup_links ORDER BY created_at DESC
#         """) as cur:
#             links = [dict(r) for r in await cur.fetchall()]
#
#     # Get cards for discord_ids
#     discord_ids = [int(l["discord_id"]) for l in links if l.get("discord_id")]
#     cards = await da.hydrate_user_ids(discord_ids)
#
#     # Get leak logs
#     async with _DbCtx() as db:
#         await ensure_extra_tables(db)
#         async with db.execute("""
#             SELECT * FROM join_service_leaks ORDER BY created_at DESC LIMIT 100
#         """) as cur:
#             leaks = [dict(r) for r in await cur.fetchall()]
#
#     return render(request, "backup_links.html", {
#         "links": links,
#         "leaks": leaks,
#         "cards": cards,
#         "page": "backup_links",
#     })
#
#
# @app.post("/backup-links/create", response_class=HTMLResponse)
# async def backup_links_create(
#     request: Request,
#     roqol_url: str = Form(...),
#     discord_id: str = Form(""),
#     note: str = Form(""),
#     webhook_url: str = Form(""),
#     user: dict = Depends(require_perm("manage_backup_links")),
# ):
#     roqol_url = roqol_url.strip()
#     discord_id = discord_id.strip()
#     note = note.strip()
#     webhook_url = webhook_url.strip()
#
#     if not roqol_url:
#         return render(request, "backup_links.html", {
#             "links": [],
#             "leaks": [],
#             "cards": {},
#             "page": "backup_links",
#             "error": i18n.t(get_lang(request), "invalid_input"),
#         })
#
#     # Call Join Service to create tracked link
#     ds_discord_id = int(discord_id) if discord_id.isdigit() else None
#     ds_webhook = webhook_url if webhook_url else None
#
#     result = await call_join_service_convert(roqol_url, ds_discord_id, ds_webhook)
#
#     if not result:
#         return render(request, "backup_links.html", {
#             "links": [],
#             "leaks": [],
#             "cards": {},
#             "page": "backup_links",
#             "error": i18n.t(get_lang(request), "join_service_error"),
#         })
#
#     # Store in our DB
#     token = result.get("token")
#     place_id = str(result.get("place_id", ""))
#     job_id = str(result.get("job_id", ""))
#     custom_url = result.get("url", "")
#     now = int(time.time())
#
#     async with _DbCtx() as db:
#         await ensure_extra_tables(db)
#         await db.execute("""
#             INSERT INTO backup_links
#             (token, redirect_url, discord_id, created_by, active, created_at, leak_webhook_enabled, place_id, job_id, note)
#             VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
#         """, (
#             token,
#             custom_url,
#             ds_discord_id or 0,
#             int(user["id"]),
#             now,
#             1 if ds_webhook else 0,
#             place_id,
#             job_id,
#             note,
#         ))
#         await db.commit()
#
#     # Get cards for display
#     async with _DbCtx() as db:
#         await ensure_extra_tables(db)
#         async with db.execute("""
#             SELECT * FROM backup_links ORDER BY created_at DESC
#         """) as cur:
#             links = [dict(r) for r in await cur.fetchall()]
#         async with db.execute("""
#             SELECT * FROM join_service_leaks ORDER BY created_at DESC LIMIT 100
#         """) as cur:
#             leaks = [dict(r) for r in await cur.fetchall()]
#
#     discord_ids = [int(l["discord_id"]) for l in links if l.get("discord_id")]
#     cards = await da.hydrate_user_ids(discord_ids)
#
#     return render(request, "backup_links.html", {
#         "links": links,
#         "leaks": leaks,
#         "cards": cards,
#         "page": "backup_links",
#         "created_link": {
#             "custom_url": custom_url,
#             "token": token,
#             "place_id": place_id,
#             "job_id": job_id,
#             "direct_roblox": f"roblox://placeId={place_id}&gameInstanceId={job_id}",
#         },
#     })
#
#
# @app.get("/backup-links/{token}", response_class=HTMLResponse)
# async def backup_link_info(
#     request: Request,
#     token: str,
#     user: dict = Depends(require_perm("manage_backup_links")),
# ):
#     async with _DbCtx() as db:
#         await ensure_extra_tables(db)
#         async with db.execute("SELECT * FROM backup_links WHERE token = ?", (token,)) as cur:
#             link = await cur.fetchone()
#
#     if not link:
#         raise HTTPException(status_code=404, detail="Backup link not found")
#
#     link = dict(link)
#
#     # Get leak logs
#     async with _DbCtx() as db:
#         await ensure_extra_tables(db)
#         async with db.execute("""
#             SELECT * FROM join_service_leaks WHERE token = ? ORDER BY created_at DESC LIMIT 100
#         """, (token,)) as cur:
#             leaks = [dict(r) for r in await cur.fetchall()]
#
#         async with db.execute("""
#             SELECT * FROM backup_link_access WHERE token = ? ORDER BY created_at DESC LIMIT 200
#         """, (token,)) as cur:
#             access_logs = [dict(r) for r in await cur.fetchall()]
#
#     discord_ids = [int(link["discord_id"])] if link.get("discord_id") else []
#     cards = await da.hydrate_user_ids(discord_ids)
#
#     return render(request, "backup_link_info.html", {
#         "link": link,
#         "leaks": leaks,
#         "access_logs": access_logs,
#         "cards": cards,
#         "page": "backup_links",
#     })
#
#
# @app.post("/backup-links/{token}/deactivate")
# async def backup_link_deactivate(
#     request: Request,
#     token: str,
#     user: dict = Depends(require_perm("manage_backup_links")),
# ):
#     async with _DbCtx() as db:
#         await ensure_extra_tables(db)
#         await db.execute("UPDATE backup_links SET active = 0 WHERE token = ?", (token,))
#         await db.commit()
#
#     request.session["flash"] = i18n.t(get_lang(request), "backup_link_deactivated", token=token)
#     return RedirectResponse(f"/backup-links/{token}", status_code=303)
#
#
# @app.post("/backup-links/{token}/activate")
# async def backup_link_activate(
#     request: Request,
#     token: str,
#     user: dict = Depends(require_perm("manage_backup_links")),
# ):
#     async with _DbCtx() as db:
#         await ensure_extra_tables(db)
#         await db.execute("UPDATE backup_links SET active = 1 WHERE token = ?", (token,))
#         await db.commit()
#
#     request.session["flash"] = i18n.t(get_lang(request), "backup_link_activated", token=token)
#     return RedirectResponse(f"/backup-links/{token}", status_code=303)
# ===== END CUSTOM LINKS: Backup Links Management =====


# ===== CUSTOM LINKS: Custom Join Links (personal /j/{token}) - commented out for now =====
# # ===== Custom Join Links (personal /j/{token}) =====
#
# @app.get("/j/{token}", response_class=HTMLResponse)
# async def backup_join_page(request: Request, token: str):
#     """Personal join page for a backup token. Logs click and shows join button."""
#     import time
#
#     async with _DbCtx() as db:
#         await ensure_extra_tables(db)
#
#         # Get token info with backup payload
#         async with db.execute(
#             """SELECT t.token, t.backup_id, t.discord_id, t.roblox_nick_declared,
#                       t.created_at, t.expires_at, t.revoked, t.click_count, t.last_click_at,
#                       b.place_id, b.job_id, b.payload_json, b.parse_status, b.link, b.description,
#                       b.status, b.creator_id, b.creator_nick
#                FROM backup_join_tokens t
#                JOIN raid_backups b ON b.id = t.backup_id
#                WHERE t.token = ?""",
#             (token,),
#         ) as cur:
#             row = await cur.fetchone()
#
#     if not row:
#         return HTMLResponse(
#             "<h1>Ссылка не найдена</h1><p>Токен не существует или был удалён.</p>",
#             status_code=404,
#         )
#
#     # Safely convert row to dict, handling any unhashable values (e.g., JSONB parsed as dict/list)
#     import json
#     row_dict = {}
#     for key in row.keys():
#         try:
#             val = row[key]
#             # If value is a dict/list (e.g., from JSONB column), convert to JSON string
#             if isinstance(val, (dict, list)):
#                 val = json.dumps(val, ensure_ascii=False)
#             # Also handle any other non-primitive types that might cause issues
#             elif not isinstance(val, (str, int, float, bool, type(None))):
#                 val = str(val)
#             row_dict[key] = val
#         except Exception as e:
#             print(f"[backup_join_page] Error converting row key {key}: {e}")
#             row_dict[key] = None
#     row = row_dict
#
#     # Check if token is revoked
#     if row.get("revoked"):
#         return HTMLResponse(
#             "<h1>Ссылка отозвана</h1><p>Эта ссылка была отозвана администратором или хостом.</p>",
#             status_code=403,
#         )
#
#     # Check if token expired
#     expires_at = row.get("expires_at")
#     if expires_at and int(time.time()) > int(expires_at):
#         return HTMLResponse(
#             "<h1>Ссылка истекла</h1><p>Срок действия ссылки истёк.</p>",
#             status_code=403,
#         )
#
#     # Check if backup is closed
#     if row.get("status") == "closed":
#         return HTMLResponse(
#             "<h1>Бекап завершён</h1><p>Этот бекап уже закрыт. Вход невозможен.</p>",
#             status_code=403,
#         )
#
#     # Get client IP
#     client_ip = request.client.host if request.client else "unknown"
#     # Check for forwarded headers (behind proxy)
#     forwarded_for = request.headers.get("x-forwarded-for")
#     if forwarded_for:
#         client_ip = forwarded_for.split(",")[0].strip()
#
#     user_agent = request.headers.get("user-agent", "unknown")
#
#     # Increment click count and log click
#     async with _DbCtx() as db:
#         await ensure_extra_tables(db)
#         await db.execute(
#             "UPDATE backup_join_tokens SET click_count = click_count + 1, last_click_at = ? WHERE token = ?",
#             (int(time.time()), token),
#         )
#         # Get backup_id and owner_discord_id for click log
#         async with db.execute(
#             "SELECT backup_id, discord_id FROM backup_join_tokens WHERE token = ?",
#             (token,),
#         ) as cur:
#             token_row = await cur.fetchone()
#
#         if token_row:
#             backup_id = token_row[0]
#             owner_discord_id = token_row[1]
#             await db.execute(
#                 """INSERT INTO backup_join_clicks
#                    (token, backup_id, owner_discord_id, ip, user_agent, clicked_at)
#                    VALUES (?, ?, ?, ?, ?, ?)""",
#                 (token, backup_id, owner_discord_id, client_ip, user_agent, int(time.time())),
#             )
#         await db.commit()
#
#     # ===== LEAK DETECTION =====
#     # Check if this token has been accessed from too many unique IPs in the time window
#     try:
#         leak_min_ips = int(os.getenv("BACKUP_LEAK_MIN_IPS", "3") or 3)
#         leak_min_clicks = int(os.getenv("BACKUP_LEAK_MIN_CLICKS", "5") or 5)
#         leak_window_sec = int(os.getenv("BACKUP_LEAK_WINDOW_SEC", "3600") or 3600)
#         bot_webhook_url = os.getenv("BOT_LEAK_WEBHOOK_URL", "").strip()
#         bot_webhook_secret = os.getenv("BACKUP_LEAK_WEBHOOK_SECRET", "").strip()
#
#         if bot_webhook_url and bot_webhook_secret:
#             now = int(time.time())
#             window_start = now - leak_window_sec
#
#             async with _DbCtx() as db:
#                 await ensure_extra_tables(db)
#                 # Count unique IPs and total clicks in the window for this token
#                 async with db.execute(
#                     """SELECT COUNT(DISTINCT ip) as unique_ips, COUNT(*) as total_clicks,
#                               GROUP_CONCAT(DISTINCT ip) as ip_list
#                        FROM backup_join_clicks
#                        WHERE token = ? AND clicked_at >= ?""",
#                     (token, window_start),
#                 ) as cur:
#                     leak_row = await cur.fetchone()
#
#             if leak_row:
#                 unique_ips = leak_row[0] or 0
#                 total_clicks = leak_row[1] or 0
#                 ip_list = (leak_row[2] or "").split(",") if leak_row[2] else []
#
#                 # Check if thresholds exceeded
#                 if unique_ips >= leak_min_ips and total_clicks >= leak_min_clicks:
#                     # Check if leak already reported for this backup (to avoid spam)
#                     async with _DbCtx() as db:
#                         await ensure_extra_tables(db)
#                         async with db.execute(
#                             "SELECT leak_detected_at FROM raid_backups WHERE id = ?",
#                             (backup_id,),
#                         ) as cur:
#                             existing = await cur.fetchone()
#
#                     if not existing or not existing[0]:
#                         # Send leak alert to bot webhook
#                         import aiohttp
#                         async with aiohttp.ClientSession() as session:
#                             payload = {
#                                 "backup_id": backup_id,
#                                 "token": token,
#                                 "unique_ips": unique_ips,
#                                 "total_hits": total_clicks,
#                                 "window_sec": leak_window_sec,
#                                 "leaked_discord_id": owner_discord_id,
#                                 "ip_list": ip_list,
#                             }
#                             headers = {
#                                 "Content-Type": "application/json",
#                                 "X-Webhook-Secret": bot_webhook_secret,
#                             }
#                             try:
#                                 async with session.post(
#                                     bot_webhook_url,
#                                     json=payload,
#                                     headers=headers,
#                                     timeout=aiohttp.ClientTimeout(total=10),
#                                 ) as resp:
#                                     if resp.status == 200:
#                                         print(f"✅ Leak alert sent for backup #{backup_id}, token {token[:16]}... ({unique_ips} IPs, {total_clicks} clicks)")
#                                     else:
#                                         print(f"⚠️ Leak alert webhook failed: {resp.status} {await resp.text()}")
#                             except Exception as e:
#                                 print(f"❌ Leak alert webhook error: {e}")
#     except Exception as e:
#         # Don't fail the join page if leak detection fails
#         print(f"⚠️ Leak detection error: {e}")
#
#     # Build Roblox join URL
#     place_id = row.get("place_id")
#     job_id = row.get("job_id")
#     roblox_join_url = f"roblox://placeID={place_id}&gameInstanceId={job_id}" if place_id and job_id else None
#     roblox_web_url = f"https://www.roblox.com/games/{place_id}?gameInstanceId={job_id}" if place_id and job_id else None
#
#     lang = get_lang(request)
#     return render(request, "backup_join.html", {
#         "token": token,
#         "backup_id": row.get("backup_id"),
#         "place_id": place_id,
#         "job_id": job_id,
#         "roblox_join_url": roblox_join_url,
#         "roblox_web_url": roblox_web_url,
#         "description": row.get("description", ""),
#         "creator_nick": row.get("creator_nick", ""),
#         "status": row.get("status", "active"),
#         "page": "backup_join",
#     })
# ===== END CUSTOM LINKS: Custom Join Links =====


def main():
    import uvicorn
    host = os.getenv("WEB_HOST", "0.0.0.0")
    port = int(os.getenv("WEB_PORT", "8080"))
    print(f"🌐 BRSQ Web Panel → http://{host}:{port}")
    print(f"   Discord OAuth: {'yes' if da.oauth_configured() else 'NO — set DISCORD_CLIENT_ID/SECRET'}")
    import asyncio
    tok = asyncio.get_event_loop().run_until_complete(da.resolve_bot_token()) if False else None
    # sync check
    import os as _os
    has_tok = bool(_os.getenv("TOKEN") or _os.getenv("ENCRYPTED_TOKEN"))
    print(f"   Bot token for avatars/nicks: {'yes' if has_tok else 'MISSING — set TOKEN or ENCRYPTED_TOKEN'}")
    uvicorn.run("app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
