"""Discord OAuth + guild staff rank resolution for the web panel."""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Optional
from urllib.parse import urlencode

import aiohttp


# Inline staff role helpers (web is independent of bot/utils package)
ROLE_HIERARCHY = [
    "trial moderator", "moderator", "head moderator", "administrator",
    "head administrator", "left wing", "right wing", "extra wing",
    "developer", "dictator",
]
ROLE_DISPLAY_NAMES = {
    "trial moderator": "Trial Moderator",
    "moderator": "Moderator",
    "head moderator": "Head Moderator",
    "administrator": "Administrator",
    "head administrator": "Head Administrator",
    "left wing": "Left Wing",
    "right wing": "Right Wing",
    "extra wing": "Extra Wing",
    "dictator": "Dictator | Highest Of The Staff",
    "developer": "Developer",
    "co-highest": "Co-Highest",
}

def normalize_guild_role_name(name: str) -> str:
    return (name or "").split("|")[0].strip().lower()

def role_rank(role_key: str | None) -> int:
    if not role_key:
        return -1
    key = role_key.strip().lower()
    try:
        return ROLE_HIERARCHY.index(key)
    except ValueError:
        return -1


DISCORD_API = "https://discord.com/api/v10"
CDN = "https://cdn.discordapp.com"

CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "").strip()
CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "").strip()
REDIRECT_URI = os.getenv(
    "DISCORD_REDIRECT_URI", "http://127.0.0.1:8080/auth/discord/callback"
).strip()
GUILD_ID = int(os.getenv("GUILD_ID", "0") or 0)
OWNER_ID = int(os.getenv("OWNER_ID", "0") or 0)
OWNER_ROLE_IDS = [int(x.strip()) for x in os.getenv("OWNER_ROLE_IDS", "").split("|") if x.strip()]
CO_OWNER_ROLE_IDS = [int(x.strip()) for x in os.getenv("CO_OWNER_ROLE_IDS", "").split("|") if x.strip()]

MIN_PANEL_KEY = "head administrator"


def oauth_configured() -> bool:
    return bool(CLIENT_ID and CLIENT_SECRET and GUILD_ID)


def authorize_url(state: str) -> str:
    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "identify",
        "state": state,
        "prompt": "consent",
    }
    return f"https://discord.com/api/oauth2/authorize?{urlencode(params)}"


async def exchange_code(code: str) -> dict:
    data = {
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URI,
    }
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{DISCORD_API}/oauth2/token", data=data, headers=headers
        ) as resp:
            body = await resp.json()
            if resp.status >= 400:
                raise RuntimeError(f"OAuth token error {resp.status}: {body}")
            return body


async def fetch_user(access_token: str) -> dict:
    headers = {"Authorization": f"Bearer {access_token}"}
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{DISCORD_API}/users/@me", headers=headers) as resp:
            body = await resp.json()
            if resp.status >= 400:
                raise RuntimeError(f"User fetch error {resp.status}: {body}")
            return body


def _bot_headers(token: str) -> dict:
    return {"Authorization": f"Bot {token}"}


async def resolve_bot_token() -> str:
    plain = os.getenv("TOKEN", "").strip()
    if plain:
        return plain
    try:
        from utils.token_crypto import resolve_bot_token as _resolve
        return _resolve()
    except Exception:
        return ""


async def fetch_guild_member(user_id: int, bot_token: str) -> Optional[dict]:
    if not GUILD_ID or not bot_token:
        return None
    url = f"{DISCORD_API}/guilds/{GUILD_ID}/members/{user_id}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=_bot_headers(bot_token)) as resp:
                if resp.status == 404:
                    return None
                if resp.status >= 400:
                    return None
                return await resp.json()
    except Exception:
        return None


async def fetch_discord_user(user_id: int, bot_token: str) -> Optional[dict]:
    """GET /users/{id} — works with bot token for any user Discord knows."""
    if not bot_token:
        return None
    url = f"{DISCORD_API}/users/{user_id}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=_bot_headers(bot_token)) as resp:
                if resp.status >= 400:
                    return None
                return await resp.json()
    except Exception:
        return None


async def fetch_guild_roles(bot_token: str) -> list[dict]:
    if not GUILD_ID or not bot_token:
        return []
    url = f"{DISCORD_API}/guilds/{GUILD_ID}/roles"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=_bot_headers(bot_token)) as resp:
                if resp.status >= 400:
                    return []
                return await resp.json()
    except Exception:
        return []


def staff_key_from_member(member: dict, roles_by_id: dict[int, dict]) -> Optional[str]:
    keys = []
    for rid in member.get("roles") or []:
        role = roles_by_id.get(int(rid))
        if not role:
            continue
        key = normalize_guild_role_name(role.get("name") or "")
        if key in ROLE_DISPLAY_NAMES:
            keys.append(key)
    if not keys:
        return None
    return max(keys, key=role_rank)


def display_name_from_user(user: dict, member: Optional[dict] = None) -> str:
    if member:
        nick = member.get("nick")
        if nick:
            return nick
    return (
        user.get("global_name")
        or user.get("username")
        or str(user.get("id", "?"))
    )


def avatar_url(user: dict, size: int = 64) -> str:
    uid = user.get("id")
    av = user.get("avatar")
    if uid and av:
        ext = "gif" if str(av).startswith("a_") else "png"
        return f"{CDN}/avatars/{uid}/{av}.{ext}?size={size}"
    # default avatar (new Discord formula)
    try:
        idx = (int(uid) >> 22) % 6
    except Exception:
        idx = 0
    return f"{CDN}/embed/avatars/{idx}.png"


def build_permissions(role_key: Optional[str], user_id: int) -> dict[str, bool]:
    is_owner = OWNER_ID and int(user_id) == int(OWNER_ID)
    rank = role_rank(role_key) if role_key else -1
    if is_owner:
        rank = 999

    def allowed(min_key: str) -> bool:
        if is_owner:
            return True
        return rank >= role_rank(min_key)

    return {
        "view": allowed("head administrator"),
        "manage_inactive": allowed("head administrator"),
        "manage_discipline": allowed("head administrator"),
        "manage_backup_links": allowed("head administrator"),
        "rmdays": allowed("left wing"),
        "vouch_deactivate": allowed("left wing"),
        "view_security": allowed("developer"),
        "is_owner": bool(is_owner),
        "rank": rank,
        "role_key": role_key,
        "role_label": ROLE_DISPLAY_NAMES.get(role_key or "", role_key or "No staff role"),
    }


async def resolve_session_user(user: dict) -> dict[str, Any]:
    bot_token = await resolve_bot_token()
    member = await fetch_guild_member(int(user["id"]), bot_token) if bot_token else None
    roles_list = await fetch_guild_roles(bot_token) if bot_token else []
    roles_by_id = {int(r["id"]): r for r in roles_list}
    role_key = staff_key_from_member(member, roles_by_id) if member else None
    if OWNER_ID and int(user["id"]) == int(OWNER_ID) and not role_key:
        role_key = "dictator"

    perms = build_permissions(role_key, int(user["id"]))
    can_access = perms["view"] or perms["is_owner"]

    return {
        "id": int(user["id"]),
        "username": user.get("username") or "",
        "global_name": user.get("global_name") or "",
        "display_name": display_name_from_user(user, member),
        "avatar": avatar_url(user, 128),
        "discriminator": user.get("discriminator") or "0",
        "role_key": role_key,
        "role_label": perms["role_label"],
        "permissions": perms,
        "can_access": can_access,
        "in_guild": member is not None,
    }


# ── User card cache ──────────────────────────────────────────────────────────

_user_cache: dict[int, dict] = {}
_user_cache_ts: dict[int, float] = {}
CACHE_TTL = 600
_session: Optional[aiohttp.ClientSession] = None
_sem = asyncio.Semaphore(8)


async def _http() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=15),
            headers={"User-Agent": "BRSQ-Multitool-Web/1.0"},
            trust_env=True,  # Читает HTTPS_PROXY из .env
        )
    return _session


async def get_user_card(user_id: int, bot_token: str = "") -> dict:
    """Resolve display name + avatar. Prefer guild nick, else global_name/username."""
    uid = int(user_id)
    now = time.time()
    if uid in _user_cache and now - _user_cache_ts.get(uid, 0) < CACHE_TTL:
        return _user_cache[uid]

    token = bot_token or await resolve_bot_token()
    card = {
        "id": uid,
        "display_name": str(uid),
        "username": "",
        "avatar": f"{CDN}/embed/avatars/{(uid >> 22) % 6}.png",
        "resolved": False,
    }
    if not token:
        _user_cache[uid] = card
        _user_cache_ts[uid] = now
        return card

    session = await _http()
    headers = _bot_headers(token)
    member = None
    user = None

    async with _sem:
        # 1) Guild member (nick + nested user)
        if GUILD_ID:
            try:
                url = f"{DISCORD_API}/guilds/{GUILD_ID}/members/{uid}"
                async with session.get(url, headers=headers) as resp:
                    if resp.status == 200:
                        member = await resp.json()
                        user = member.get("user") or user
            except Exception:
                pass

        # 2) Direct user lookup (works for users not in guild / left server)
        if user is None:
            try:
                url = f"{DISCORD_API}/users/{uid}"
                async with session.get(url, headers=headers) as resp:
                    if resp.status == 200:
                        user = await resp.json()
            except Exception:
                pass

    if user:
        card["display_name"] = display_name_from_user(user, member)
        card["username"] = user.get("username") or ""
        card["avatar"] = avatar_url(user, 64)
        card["resolved"] = True

    _user_cache[uid] = card
    _user_cache_ts[uid] = now
    return card


async def hydrate_user_ids(ids: list[int]) -> dict[int, dict]:
    token = await resolve_bot_token()
    unique = list({int(x) for x in ids if x})
    # parallel with semaphore inside get_user_card
    results = await asyncio.gather(
        *[get_user_card(uid, token) for uid in unique],
        return_exceptions=True,
    )
    out: dict = {}
    for uid, res in zip(unique, results):
        if isinstance(res, dict):
            card = res
        else:
            card = {
                "id": uid,
                "display_name": str(uid),
                "username": "",
                "avatar": f"{CDN}/embed/avatars/{(uid >> 22) % 6}.png",
                "resolved": False,
            }
        # both int and str keys so Jinja lookups always hit
        out[uid] = card
        out[str(uid)] = card
    return out


# ── Live access revalidation (membership + active staff rank) ────────────────

_revalidate_cache: dict[int, tuple[float, dict]] = {}
REVALIDATE_TTL = 45  # seconds


async def revalidate_access(user_id: int, password_session: bool = False) -> dict:
    """
    Re-check Discord guild membership + staff rank.
    Returns updated session-user dict fragment or raises PermissionError.
    password_session (owner fallback) always allowed if password login was used.
    """
    uid = int(user_id)
    now = time.time()
    cached = _revalidate_cache.get(uid)
    if cached and now - cached[0] < REVALIDATE_TTL:
        data = cached[1]
        if not data.get("can_access"):
            raise PermissionError(data.get("deny_reason") or "access denied")
        return data

    if password_session and OWNER_ID and uid == int(OWNER_ID):
        data = {
            "id": uid,
            "can_access": True,
            "in_guild": True,
            "role_key": "dictator",
            "role_label": "Password Admin (owner fallback)",
            "permissions": build_permissions("dictator", uid),
            "deny_reason": None,
            "password_session": True,
        }
        data["permissions"]["is_owner"] = True
        _revalidate_cache[uid] = (now, data)
        return data

    bot_token = await resolve_bot_token()
    if not bot_token or not GUILD_ID:
        data = {
            "id": uid,
            "can_access": False,
            "deny_reason": "bot token / guild not configured",
            "in_guild": False,
            "role_key": None,
            "permissions": build_permissions(None, uid),
        }
        _revalidate_cache[uid] = (now, data)
        raise PermissionError(data["deny_reason"])

    member = await fetch_guild_member(uid, bot_token)
    if not member:
        data = {
            "id": uid,
            "can_access": False,
            "deny_reason": "not a guild member",
            "in_guild": False,
            "role_key": None,
            "permissions": build_permissions(None, uid),
        }
        _revalidate_cache[uid] = (now, data)
        raise PermissionError(data["deny_reason"])

    roles_list = await fetch_guild_roles(bot_token)
    roles_by_id = {int(r["id"]): r for r in roles_list}
    role_key = staff_key_from_member(member, roles_by_id)
    if OWNER_ID and uid == int(OWNER_ID) and not role_key:
        role_key = "dictator"

    perms = build_permissions(role_key, uid)
    can = bool(perms.get("view") or perms.get("is_owner"))
    deny = None
    if not can:
        deny = "staff rank below Head Administrator or no staff role"

    member_role_ids = {int(x) for x in (member.get("roles") or [])}
    is_owner_role = bool(member_role_ids & set(OWNER_ROLE_IDS))
    is_co_owner_role = bool(member_role_ids & set(CO_OWNER_ROLE_IDS))
    is_dictator = role_key == "dictator"
    exempt_from_vac_lock = bool(
        perms.get("is_owner") or is_owner_role or is_co_owner_role or is_dictator
    )

    inactive_flags = []
    for rid in member.get("roles") or []:
        role = roles_by_id.get(int(rid))
        if not role:
            continue
        n = (role.get("name") or "").strip().lower()
        if n in ("vacation", "non active", "non-active", "nonactive"):
            inactive_flags.append(n)
    # normalize unique
    inactive_flags = sorted(set(inactive_flags))

    on_vacation = any(f.startswith("vacation") for f in inactive_flags)
    if on_vacation and not exempt_from_vac_lock:
        can = False
        deny = "on vacation — panel locked (except Dictator / Owners / Co-Owners)"

    u = member.get("user") or {"id": str(uid)}
    data = {
        "id": uid,
        "username": u.get("username") or "",
        "global_name": u.get("global_name") or "",
        "display_name": display_name_from_user(u, member),
        "avatar": avatar_url(u, 128),
        "role_key": role_key,
        "role_label": perms["role_label"],
        "permissions": perms,
        "can_access": can,
        "in_guild": True,
        "inactive_flags": inactive_flags,
        "exempt_from_vac_lock": exempt_from_vac_lock,
        "deny_reason": deny,
        "password_session": False,
        "checked_at": now,
    }
    _revalidate_cache[uid] = (now, data)
    if not can:
        raise PermissionError(deny or "access denied")
    return data



async def send_dm(user_id: int, content: str = "", embed: dict | None = None) -> bool:
    """Open DM channel with user and send a message / embed. Returns True on success."""
    token = await resolve_bot_token()
    if not token:
        print("[send_dm] ERROR: No bot token")
        return False
    session = await _http()
    headers = _bot_headers(token)
    try:
        # 1. Create DM channel
        async with session.post(
            f"{DISCORD_API}/users/@me/channels",
            headers=headers,
            json={"recipient_id": str(int(user_id))},
        ) as resp:
            if resp.status >= 400:
                err_text = await resp.text()
                print(f"[send_dm] CREATE_DM_FAILED: HTTP {resp.status} user_id={user_id} err={err_text[:200]}")
                return False
            ch = await resp.json()
            channel_id = ch.get("id")
        if not channel_id:
            print(f"[send_dm] NO_CHANNEL_ID user_id={user_id}")
            return False

        # 2. Send message
        payload: dict = {}
        if content:
            payload["content"] = content
        if embed:
            payload["embeds"] = [embed]
        if not payload:
            return False

        async with session.post(
            f"{DISCORD_API}/channels/{channel_id}/messages",
            headers=headers,
            json=payload,
        ) as resp:
            if resp.status >= 400:
                err_text = await resp.text()
                print(f"[send_dm] SEND_MSG_FAILED: HTTP {resp.status} channel={channel_id} err={err_text[:200]}")
                return False
            return True

    except asyncio.TimeoutError:
        print(f"[send_dm] TIMEOUT user_id={user_id}")
        return False
    except aiohttp.ClientConnectorError as e:
        print(f"[send_dm] CONNECTION_ERROR user_id={user_id}: {e}")
        return False
    except Exception as e:
        print(f"[send_dm] UNEXPECTED_ERROR user_id={user_id}: {type(e).__name__}: {e}")
        return False


async def send_login_code_dm(user_id: int, code: str, lang: str = "ru") -> bool:
    """Send verification code as a Discord embed."""
    owner = OWNER_ID
    owner_tag = f" (<@{owner}>)" if owner else ""
    nl = chr(10)
    if lang == "en":
        title = "BRSQ Multitool — Login verification"
        desc = (
            "Your confirmation code:" + nl + nl
            + f"# ||{code}||" + nl + nl
            + "Valid for **10 minutes**." + nl
            + "If this was not you, contact the bot owner as soon as possible"
            + owner_tag + "."
        )
        footer = "Do not share this code with anyone."
    else:
        title = "BRSQ Multitool — Подтверждение входа"
        desc = (
            "Ваш код подтверждения:" + nl + nl
            + f"# ||{code}||" + nl + nl
            + "Действует **10 минут**." + nl
            + "Если это были не вы — как можно скорее свяжитесь с владельцем бота"
            + owner_tag + "."
        )
        footer = "Никому не сообщайте этот код."
    embed = {
        "title": title,
        "description": desc,
        "color": 0x8B5CF6,
        "footer": {"text": footer},
    }
    return await send_dm(int(user_id), embed=embed)
