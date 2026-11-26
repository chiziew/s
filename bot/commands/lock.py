"""-lock / -unlock channel — restrict who can send messages.

On lock: snapshot channel overwrites, then deny @everyone send + allow staff send.
On unlock: restore the exact snapshot (does not break mod-only channels).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord.ext import commands

from config import (
    OWNER_ID,
    RAID_MANAGER_ROLE_ID,
    STAFF_ROLES_IDS,
    OWNER_ROLE_IDS,
    CO_OWNER_ROLE_IDS,
    HIGH_STAFF_ROLE_ID,
    RU_STAFF_ROLE_ID,
    ENG_STAFF_ROLE_ID,
    RU_MODERATOR_ROLE_ID,
    ENG_MODERATOR_ROLE_ID,
)
from utils.staff_roles import (
    is_staff_member,
    is_high_staff_member,
    ROLE_HIERARCHY,
    ROLE_DISPLAY_NAMES,
    find_guild_role,
    normalize_guild_role_name,
)
from utils.cleanup import delete_command, DELAY_ERROR
from utils.antinuke import guard_command

_STATE_PATH = Path(__file__).resolve().parent.parent / "lock_state.json"
_state_lock = asyncio.Lock()


# ─── Embed Helper Functions ────────────────────────────────────────────────

def _error_embed(title: str, description: str = "") -> discord.Embed:
    """Standard error embed."""
    return discord.Embed(
        title=f"⛔ {title}",
        description=description,
        color=discord.Color.red(),
    )


def _warning_embed(title: str, description: str = "") -> discord.Embed:
    """Standard warning embed."""
    return discord.Embed(
        title=f"⚠️ {title}",
        description=description,
        color=discord.Color.orange(),
    )


def _success_embed(title: str, description: str = "") -> discord.Embed:
    """Standard success embed."""
    return discord.Embed(
        title=f"✅ {title}",
        description=description,
        color=discord.Color.green(),
    )


def _info_embed(title: str, description: str = "") -> discord.Embed:
    """Standard info embed."""
    return discord.Embed(
        title=f"ℹ️ {title}",
        description=description,
        color=discord.Color.blurple(),
        timestamp=discord.utils.utcnow(),
    )


def _lock_embed(title: str, description: str = "", color: discord.Color = None) -> discord.Embed:
    """Lock/unlock-specific embed with standard formatting."""
    if color is None:
        color = discord.Color.blurple()
    return discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )


def _load_state() -> Dict[str, Any]:
    if not _STATE_PATH.is_file():
        return {}
    try:
        return json.loads(_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(data: Dict[str, Any]) -> None:
    try:
        _STATE_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"⚠️ lock_state save failed: {e}")


def _snapshot_overwrites(channel: discord.abc.GuildChannel) -> List[Dict]:
    out: List[Dict] = []
    for target, ow in channel.overwrites.items():
        allow, deny = ow.pair()
        out.append(
            {
                "id": int(target.id),
                "type": "member" if isinstance(target, discord.Member) else "role",
                "allow": int(allow.value),
                "deny": int(deny.value),
            }
        )
    return out


def _is_locked_tracked(channel_id: int) -> bool:
    return str(channel_id) in _load_state()


def _is_locked_heuristic(channel: discord.TextChannel) -> bool:
    ow = channel.overwrites_for(channel.guild.default_role)
    return ow.send_messages is False


def _can_lock(member: Optional[discord.Member]) -> bool:
    if member is None:
        return False
    if member.id == OWNER_ID:
        return True
    if member.guild and member.guild.owner_id == member.id:
        return True
    if is_high_staff_member(member) or is_staff_member(member):
        return True
    role_ids = set(STAFF_ROLES_IDS or [])
    role_ids |= set(OWNER_ROLE_IDS or [])
    role_ids |= set(CO_OWNER_ROLE_IDS or [])
    for rid in (
        RAID_MANAGER_ROLE_ID,
        HIGH_STAFF_ROLE_ID,
        RU_STAFF_ROLE_ID,
        ENG_STAFF_ROLE_ID,
        RU_MODERATOR_ROLE_ID,
        ENG_MODERATOR_ROLE_ID,
    ):
        if rid:
            role_ids.add(rid)
    if any(r.id in role_ids for r in member.roles):
        return True
    for r in member.roles:
        n = (r.name or "").strip().lower()
        if n in ("raid manager", "raidmanager") or "raid manager" in n:
            return True
    return False


def _staff_roles_to_allow(guild: discord.Guild, me: discord.Member) -> List[discord.Role]:
    found: Dict[int, discord.Role] = {}

    for rid in (
        *(STAFF_ROLES_IDS or []),
        *(OWNER_ROLE_IDS or []),
        *(CO_OWNER_ROLE_IDS or []),
        RAID_MANAGER_ROLE_ID,
        HIGH_STAFF_ROLE_ID,
        RU_STAFF_ROLE_ID,
        ENG_STAFF_ROLE_ID,
        RU_MODERATOR_ROLE_ID,
        ENG_MODERATOR_ROLE_ID,
    ):
        if not rid:
            continue
        role = guild.get_role(int(rid))
        if role:
            found[role.id] = role

    for key in ROLE_HIERARCHY:
        role = find_guild_role(guild, key)
        if role:
            found[role.id] = role

    display_names = {normalize_guild_role_name(v) for v in ROLE_DISPLAY_NAMES.values()}
    display_names |= set(ROLE_DISPLAY_NAMES.keys())
    extra_names = {
        "raid manager",
        "raidmanager",
        "ru staff",
        "eng staff",
        "english staff",
        "high staff",
        "owner",
        "co-owner",
        "co owner",
        "coowner",
    }
    for role in guild.roles:
        if role.is_default() or role.managed:
            continue
        low = normalize_guild_role_name(role.name or "")
        full = (role.name or "").strip().lower()
        if low in display_names or full in extra_names or low in extra_names:
            found[role.id] = role
        elif full == "raid manager" or low == "raid manager":
            found[role.id] = role

    usable: List[discord.Role] = []
    skipped: List[str] = []
    for role in found.values():
        if me.top_role <= role:
            skipped.append(role.name)
            continue
        usable.append(role)
    if skipped:
        print(f"ℹ️ lock: skip roles above bot (ok): {skipped}")
    return usable


async def _apply_permissions(channel: discord.TextChannel, jobs: List[Tuple]) -> None:
    sem = asyncio.Semaphore(8)

    async def one(target: discord.abc.Snowflake, kwargs: Dict) -> None:
        async with sem:
            try:
                await channel.set_permissions(target, **kwargs)
            except discord.Forbidden:
                name = getattr(target, "name", None) or getattr(target, "id", "?")
                print(f"⚠️ lock: Forbidden editing {name}")
            except Exception as e:
                print(f"⚠️ lock: error editing {getattr(target, 'id', '?')}: {e}")

    await asyncio.gather(*(one(t, kw) for t, kw in jobs))


async def _set_lock(channel: discord.TextChannel, locked: bool, moderator: discord.Member) -> None:
    me = channel.guild.me
    if not me or not channel.permissions_for(me).manage_roles:
        raise RuntimeError(
            "Bot needs **Manage Permissions** on this channel "
            "(and its role must be above the roles it edits)."
        )

    everyone = channel.guild.default_role
    cid = str(channel.id)

    if locked:
        async with _state_lock:
            state = _load_state()
            if cid not in state:
                state[cid] = _snapshot_overwrites(channel)
                _save_state(state)

        staff_roles = _staff_roles_to_allow(channel.guild, me)
        jobs = [
            (
                everyone,
                dict(
                    send_messages=False,
                    create_public_threads=False,
                    create_private_threads=False,
                    send_messages_in_threads=False,
                    reason=f"Channel locked by {moderator}",
                ),
            )
        ]
        for role in staff_roles:
            jobs.append(
                (
                    role,
                    dict(
                        send_messages=True,
                        create_public_threads=True,
                        send_messages_in_threads=True,
                        reason=f"Staff bypass lock by {moderator}",
                    ),
                )
            )
        await _apply_permissions(channel, jobs)

    else:
        async with _state_lock:
            state = _load_state()
            snap = state.pop(cid, None)
            _save_state(state)

        if snap is not None:
            clear_jobs = []
            for target, _ow in list(channel.overwrites.items()):
                if isinstance(target, discord.Role) and me.top_role <= target:
                    continue
                clear_jobs.append(
                    (target, dict(overwrite=None, reason=f"Unlock restore by {moderator}"))
                )
            await _apply_permissions(channel, clear_jobs)

            restore_jobs = []
            for entry in snap:
                tid = int(entry["id"])
                if entry.get("type") == "member":
                    target = channel.guild.get_member(tid)
                else:
                    target = channel.guild.get_role(tid)
                if target is None:
                    continue
                if isinstance(target, discord.Role) and me.top_role <= target:
                    continue
                allow = discord.Permissions(entry.get("allow", 0))
                deny = discord.Permissions(entry.get("deny", 0))
                ow = discord.PermissionOverwrite.from_pair(allow, deny)
                restore_jobs.append(
                    (
                        target,
                        dict(overwrite=ow, reason=f"Unlock restore by {moderator}"),
                    )
                )
            await _apply_permissions(channel, restore_jobs)
        else:
            await channel.set_permissions(
                everyone,
                send_messages=None,
                create_public_threads=None,
                create_private_threads=None,
                send_messages_in_threads=None,
                reason=f"Channel unlocked by {moderator} (no snapshot)",
            )


def setup(bot: commands.Bot):
    @bot.command(name="lock")
    async def lock_cmd(ctx: commands.Context, channel: discord.TextChannel = None):
        if not _can_lock(ctx.author):
            return await ctx.send(
                embed=_error_embed("Permission Denied", "Staff, Raid Manager, or server leadership only."),
                delete_after=DELAY_ERROR,
            )
        if not await guard_command(ctx, "destructive"):
            return

        target = channel or ctx.channel
        if isinstance(target, discord.Thread):
            target = target.parent
        if not isinstance(target, discord.TextChannel):
            return await ctx.send(
                embed=_error_embed("Error", "Only text channels can be locked."),
                delete_after=DELAY_ERROR,
            )

        if _is_locked_tracked(target.id):
            await delete_command(ctx)
            return await ctx.send(
                embed=_warning_embed("Already Locked", f"{target.mention} is **already locked**."),
            )

        if _is_locked_heuristic(target) and not _is_locked_tracked(target.id):
            ow = target.overwrites_for(target.guild.default_role)
            if ow.view_channel is not False and ow.send_messages is False:
                await delete_command(ctx)
                return await ctx.send(
                    embed=_warning_embed("Already Locked", (
                        f"{target.mention} already has send denied for @everyone.\n"
                        f"If this is intentional, ignore. Use `-unlock` only if **this bot** locked it."
                    )),
                )

        try:
            await _set_lock(target, True, ctx.author)
        except Exception as e:
            return await ctx.send(
                embed=_error_embed("Error", str(e)[:300]),
                delete_after=DELAY_ERROR,
            )

        await delete_command(ctx)
        await ctx.send(
            embed=_lock_embed(
                "🔒 Channel Locked",
                (
                    f"{target.mention} is locked.\n"
                    f"Only **staff** can send messages.\n"
                    f"Locked by {ctx.author.mention}"
                ),
                color=discord.Color.orange(),
            ),
        )

    @bot.command(name="unlock")
    async def unlock_cmd(ctx: commands.Context, channel: discord.TextChannel = None):
        if not _can_lock(ctx.author):
            return await ctx.send(
                embed=_error_embed("Permission Denied", "Staff, Raid Manager, or server leadership only."),
                delete_after=DELAY_ERROR,
            )
        if not await guard_command(ctx, "destructive"):
            return

        target = channel or ctx.channel
        if isinstance(target, discord.Thread):
            target = target.parent
        if not isinstance(target, discord.TextChannel):
            return await ctx.send(
                embed=_error_embed("Error", "Only text channels can be unlocked."),
                delete_after=DELAY_ERROR,
            )

        if not _is_locked_tracked(target.id):
            await delete_command(ctx)
            return await ctx.send(
                embed=_info_embed("Not Locked", (
                    f"{target.mention} is **not locked** by the bot "
                    f"(no saved permission snapshot).\n"
                    f"Won't change channel permissions."
                )),
            )

        try:
            await _set_lock(target, False, ctx.author)
        except Exception as e:
            return await ctx.send(
                embed=_error_embed("Error", str(e)[:300]),
                delete_after=DELAY_ERROR,
            )

        await delete_command(ctx)
        await ctx.send(
            embed=_success_embed(
                "🔓 Channel Unlocked",
                (
                    f"{target.mention} is unlocked — **original permissions restored**.\n"
                    f"Unlocked by {ctx.author.mention}"
                ),
            ),
        )