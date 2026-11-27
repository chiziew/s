"""Shared staff role definitions used by vouch, demote, purge, etc."""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta
from typing import Any, List, Optional, Tuple

ROLE_HIERARCHY = [
    "trial moderator",
    "moderator",
    "head moderator",
    "administrator",
    "mentor",
    "left wing",
    "right wing",
    "extra wing",
    "co-owner",
    "owner",
    "developer",
]

ROLE_ALIASES = {
    "tmod": "trial moderator",
    "trial": "trial moderator",
    "trialmod": "trial moderator",
    "trialmoderator": "trial moderator",
    "mod": "moderator",
    "moderator": "moderator",
    "hmod": "head moderator",
    "headmod": "head moderator",
    "headmoderator": "head moderator",
    "admin": "administrator",
    "administrator": "administrator",
    "mentor": "mentor",
    "nastavnik": "mentor",
    "наставник": "mentor",
    "lwing": "left wing",
    "leftwing": "left wing",
    "rwing": "right wing",
    "rightwing": "right wing",
    "ewing": "extra wing",
    "extrawing": "extra wing",
    "dev": "developer",
    "developer": "developer",
}

DEFAULT_ROLE_KEY = "trial moderator"

ROLE_DISPLAY_NAMES = {
    "trial moderator": "Trial Moderator",
    "moderator": "Moderator",
    "head moderator": "Head Moderator",
    "administrator": "Administrator",
    "mentor": "Mentor | Наставник",
    "left wing": "Left Wing",
    "right wing": "Right Wing",
    "extra wing": "Extra Wing",
    "co-owner": "Co-Owner",
    "owner": "Owner",
    "developer": "Developer",
}

ROLE_GRADIENTS = {
    "mentor": ("#ff9000", "#ff0101"),
}

ALIAS_GROUPS = [
    ("Trial Moderator", ["tmod", "trial", "trialmod", "trialmoderator"]),
    ("Moderator", ["mod", "moderator"]),
    ("Head Moderator", ["hmod", "headmod", "headmoderator"]),
    ("Administrator", ["admin", "administrator"]),
    ("Mentor", ["mentor", "nastavnik"]),
    ("Left Wing", ["lwing", "leftwing"]),
    ("Right Wing", ["rwing", "rightwing"]),
    ("Extra Wing", ["ewing", "extrawing"]),
    ("Co-Owner", ["coowner", "co-owner", "co_owner"]),
    ("Owner", ["owner"]),
    ("Developer", ["dev", "developer"]),
]


def normalize_guild_role_name(name: str) -> str:
    return name.split("|")[0].strip().lower()


def resolve_role_key(role_arg: str, allow_default: bool = True) -> Optional[str]:
    if not role_arg:
        return DEFAULT_ROLE_KEY if allow_default else None
    text = role_arg.strip().lower().replace("_", "").replace("-", "").replace(" ", "")
    if text in ROLE_ALIASES:
        return ROLE_ALIASES[text]
    text_spaced = role_arg.strip().lower()
    if text_spaced in ROLE_DISPLAY_NAMES:
        return text_spaced
    for key, display in ROLE_DISPLAY_NAMES.items():
        if normalize_guild_role_name(display) == text_spaced or display.lower() == text_spaced:
            return key
    return None


def role_rank(role_key: str) -> int:
    try:
        return ROLE_HIERARCHY.index(role_key)
    except ValueError:
        return -1


_ROLE_CACHE = {}


def find_guild_role(guild: Any, role_key: str) -> Any:
    if not guild or not role_key:
        return None
    cache_key = (guild.id, role_key)
    rid = _ROLE_CACHE.get(cache_key)
    if rid is not None:
        role = guild.get_role(rid)
        if role is not None:
            return role
        _ROLE_CACHE.pop(cache_key, None)
    display = ROLE_DISPLAY_NAMES.get(role_key, role_key)
    target = normalize_guild_role_name(display)
    target_full = (display or "").strip().lower()
    for r in guild.roles:
        n = normalize_guild_role_name(r.name)
        full = (r.name or "").strip().lower()
        if n == role_key or n == target or full == target_full:
            _ROLE_CACHE[cache_key] = r.id
            return r
    for r in guild.roles:
        n = normalize_guild_role_name(r.name)
        if len(n) >= 4 and (n.startswith(target) or target.startswith(n) or role_key in n or n in role_key):
            _ROLE_CACHE[cache_key] = r.id
            return r
    return None


def get_member_staff_role_keys(member: Any) -> List[str]:
    keys = []
    for role in member.roles:
        key = normalize_guild_role_name(role.name)
        if key in ROLE_DISPLAY_NAMES:
            keys.append(key)
        # also match full display names with |
        low = (role.name or "").strip().lower()
        for k, display in ROLE_DISPLAY_NAMES.items():
            if low == display.lower() or normalize_guild_role_name(display) == key:
                if k not in keys:
                    keys.append(k)
    # Check for Co-Owner and Owner roles from .env config
    try:
        from config import CO_OWNER_ROLE_IDS, OWNER_ROLE_IDS
        role_ids = {r.id for r in member.roles}
        if CO_OWNER_ROLE_IDS and any(rid in role_ids for rid in CO_OWNER_ROLE_IDS):
            if "co-owner" not in keys:
                keys.append("co-owner")
        if OWNER_ROLE_IDS and any(rid in role_ids for rid in OWNER_ROLE_IDS):
            if "owner" not in keys:
                keys.append("owner")
    except Exception:
        pass
    return keys


def get_highest_staff_key(member: Any) -> Optional[str]:
    keys = get_member_staff_role_keys(member)
    if not keys:
        return None
    return max(keys, key=role_rank)


def is_staff_member(member: Any) -> bool:
    if member is None:
        return False
    if get_highest_staff_key(member):
        return True
    try:
        from config import STAFF_ROLES_IDS
        ids = set(STAFF_ROLES_IDS or [])
        if ids and any(r.id in ids for r in member.roles):
            return True
    except Exception:
        pass
    return False



def member_staff_rank(member: Any) -> int:
    """Highest staff hierarchy rank for member, or -1 if none."""
    key = get_highest_staff_key(member)
    return role_rank(key) if key else -1


def has_min_staff_rank(member: Any, min_key: str) -> bool:
    """True if member's highest staff role is >= min_key in ROLE_HIERARCHY."""
    if member is None or not min_key:
        return False
    key = get_highest_staff_key(member)
    if not key:
        return False
    return role_rank(key) >= role_rank(min_key)


def has_any_role_or_rank(member: Any, role_ids: Optional[List[int]] = None, min_key: Optional[str] = None) -> bool:
    """
    Permission check: explicit role IDs OR hierarchy rank >= min_key.
    Owner and High Staff always pass.
    """
    if member is None:
        return False
    try:
        from config import OWNER_ID
        if OWNER_ID and member.id == OWNER_ID:
            return True
    except Exception:
        pass
    if is_high_staff_member(member):
        return True
    ids = set(role_ids or [])
    if ids and any(getattr(r, "id", None) in ids for r in getattr(member, "roles", []) or []):
        return True
    if min_key and has_min_staff_rank(member, min_key):
        return True
    return False


def is_high_staff_member(member: Any) -> bool:
    """High Staff = Left Wing and above (or configured HIGH_STAFF_ROLE_ID)."""
    if member is None:
        return False
    try:
        from config import OWNER_ID, HIGH_STAFF_ROLE_ID
        if OWNER_ID and member.id == OWNER_ID:
            return True
        if HIGH_STAFF_ROLE_ID and any(r.id == HIGH_STAFF_ROLE_ID for r in member.roles):
            return True
    except Exception:
        pass
    key = get_highest_staff_key(member)
    if not key:
        return False
    return role_rank(key) >= role_rank(HIGH_STAFF_MIN_KEY)


def format_alias_groups() -> str:
    lines = []
    for title, aliases in ALIAS_GROUPS:
        lines.append(f"{title}:")
        lines.append("  " + ", ".join(aliases))
        lines.append("")
    return "\n".join(lines).rstrip()


PROMOTION_RULES = {
    "trial moderator": {"months": 0, "days": 14},
    "moderator": {"months": 1, "days": 0},
    "head moderator": {"months": 1, "days": 0},
    "administrator": {"months": 1, "days": 0},
    "mentor": None,
    "left wing": None,
    "right wing": None,
    "extra wing": None,
    "co-owner": None,
    "owner": None,
    "developer": None,
}

SPECIAL_NOTES = {
    "mentor": "Only earned by trust",
    "developer": "By request (must know technical parts)",
    "left wing": "Depends on skills, activity, and when needed",
    "right wing": "Depends on skills, activity, and when needed",
    "extra wing": "Depends on skills, activity, and when needed",
    "co-owner": "Not vouchable — assigned via Owner role",
    "owner": "Not vouchable — assigned via Owner role",
}

MODERATOR_TRACK_KEYS = {
    "trial moderator",
    "moderator",
    "head moderator",
}

# High Staff starts at Left Wing
HIGH_STAFF_MIN_KEY = "left wing"
WING_MIN_KEY = "left wing"
EXTRA_WING_MIN_KEY = "extra wing"
CO_OWNER_MIN_KEY = "co-owner"
OWNER_MIN_KEY = "owner"


def add_months_days(dt: datetime, months: int, days: int, seconds: int = 0) -> datetime:
    month_index = dt.month - 1 + months
    year = dt.year + month_index // 12
    month = month_index % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    new_dt = dt.replace(year=year, month=month, day=day)
    new_dt += timedelta(days=days, seconds=seconds)
    return new_dt


def format_duration_text(months: int, days: int, seconds: int = 0) -> str:
    parts = []
    if months:
        parts.append(f"{months} month" if months == 1 else f"{months} months")
    if days:
        parts.append(f"{days} day" if days == 1 else f"{days} days")
    if seconds:
        parts.append(f"{seconds} second" if seconds == 1 else f"{seconds} seconds")
    return " ".join(parts) if parts else "0 days"


def compute_next_vouch(role_key: str, now: Optional[datetime] = None) -> Tuple[str, str, Optional[int]]:
    if now is None:
        now = datetime.now()
    rule = PROMOTION_RULES.get(role_key)
    if rule:
        months = rule["months"]
        days = rule["days"]
        seconds = rule.get("seconds", 0)
        duration_text = format_duration_text(months, days, seconds)
        next_dt = add_months_days(now, months, days, seconds)
        return duration_text, next_dt.strftime("%d.%m.%Y %H:%M:%S"), int(next_dt.timestamp())
    return "X", "X", None


def display_to_role_key(role_name: str) -> Optional[str]:
    if not role_name:
        return None
    low = role_name.strip().lower()
    for key, display in ROLE_DISPLAY_NAMES.items():
        if display.lower() == low or normalize_guild_role_name(display) == normalize_guild_role_name(role_name):
            return key
    return resolve_role_key(role_name, allow_default=False)


def is_ru_member(member: Any) -> bool:
    from config import RU_STAFF_ROLE_ID, ENG_STAFF_ROLE_ID
    role_ids = {r.id for r in member.roles}
    has_ru = bool(RU_STAFF_ROLE_ID and RU_STAFF_ROLE_ID in role_ids)
    has_eng = bool(ENG_STAFF_ROLE_ID and ENG_STAFF_ROLE_ID in role_ids)
    if has_ru and not has_eng:
        return True
    if has_eng and not has_ru:
        return False
    if has_ru:
        return True
    return False


def _role_or_none(guild: Any, role_id: int) -> Any:
    if not role_id:
        return None
    return guild.get_role(role_id)


async def sync_auxiliary_roles(member: Any, role_key: str, reason: str = "Staff role sync", force_ru: Optional[bool] = None) -> Tuple[List[Any], List[Any]]:
    from config import (
        HIGH_STAFF_ROLE_ID,
        RU_STAFF_ROLE_ID,
        RU_MODERATOR_ROLE_ID,
        ENG_STAFF_ROLE_ID,
        ENG_MODERATOR_ROLE_ID,
        STAFF_ANNOUNCEMENT_ROLE_ID,
    )

    guild = member.guild
    if force_ru is None:
        ru = is_ru_member(member)
    else:
        ru = bool(force_ru)
    rank = role_rank(role_key)
    high_min = role_rank(HIGH_STAFF_MIN_KEY)
    in_mod_track = role_key in MODERATOR_TRACK_KEYS

    to_add = []
    to_remove = []

    def want(role, should_have: bool):
        if role is None:
            return
        has = role in member.roles
        if should_have and not has:
            to_add.append(role)
        elif not should_have and has:
            to_remove.append(role)

    ann = _role_or_none(guild, STAFF_ANNOUNCEMENT_ROLE_ID)
    want(ann, True)

    ru_staff = _role_or_none(guild, RU_STAFF_ROLE_ID)
    eng_staff = _role_or_none(guild, ENG_STAFF_ROLE_ID)
    want(ru_staff, ru)
    want(eng_staff, not ru)

    ru_mod = _role_or_none(guild, RU_MODERATOR_ROLE_ID)
    eng_mod = _role_or_none(guild, ENG_MODERATOR_ROLE_ID)
    want(ru_mod, ru and in_mod_track)
    want(eng_mod, (not ru) and in_mod_track)

    high = _role_or_none(guild, HIGH_STAFF_ROLE_ID)
    want(high, rank >= high_min and rank >= 0)

    try:
        if to_remove:
            await member.remove_roles(*to_remove, reason=reason)
        if to_add:
            await member.add_roles(*to_add, reason=reason)
    except Exception:
        pass

    return to_add, to_remove


async def strip_all_staff_roles(member: Any, reason: str = "Full staff demote") -> List[Any]:
    from config import (
        HIGH_STAFF_ROLE_ID,
        STAFF_ROLES_IDS,
        RU_STAFF_ROLE_ID,
        RU_MODERATOR_ROLE_ID,
        ENG_STAFF_ROLE_ID,
        ENG_MODERATOR_ROLE_ID,
        STAFF_ANNOUNCEMENT_ROLE_ID,
        WARN_1_2_ROLE_ID,
        STRIKE_1_3_ROLE_ID,
        STRIKE_2_3_ROLE_ID,
    )

    guild = member.guild
    removed = []

    for key in ROLE_DISPLAY_NAMES:
        role = find_guild_role(guild, key)
        if role and role in member.roles:
            removed.append(role)

    extra_ids = [
        HIGH_STAFF_ROLE_ID,
        RU_STAFF_ROLE_ID,
        RU_MODERATOR_ROLE_ID,
        ENG_STAFF_ROLE_ID,
        ENG_MODERATOR_ROLE_ID,
        STAFF_ANNOUNCEMENT_ROLE_ID,
        WARN_1_2_ROLE_ID,
        STRIKE_1_3_ROLE_ID,
        STRIKE_2_3_ROLE_ID,
        *(STAFF_ROLES_IDS or []),
    ]
    for rid in extra_ids:
        role = _role_or_none(guild, rid)
        if role and role in member.roles and role not in removed:
            removed.append(role)

    if removed:
        try:
            await member.remove_roles(*removed, reason=reason)
        except Exception:
            pass

    return removed


def is_protected_from_demote(member: Any, guild: Optional[Any] = None) -> bool:
    from config import OWNER_ROLE_IDS, CO_OWNER_ROLE_IDS
    g = guild or getattr(member, "guild", None)
    if g and getattr(g, "owner_id", None) == member.id:
        return True
    protected = set(OWNER_ROLE_IDS or []) | set(CO_OWNER_ROLE_IDS or [])
    if not protected:
        return False
    ids = {r.id for r in member.roles}
    return any(rid in ids for rid in protected)
