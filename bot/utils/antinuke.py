"""Anti-nuke protection scoped ONLY to BRSQ Multitool itself.

Does NOT monitor server-wide bans/kicks/channel deletes from other bots or users.
Protects against abuse of Multitool commands and token/guild misuse only.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Deque, Dict, List, Optional, Set, Tuple

import discord
from discord.ext import commands


def _int_env(name: str, default: int = 0) -> int:
    try:
        return int(os.getenv(name, str(default)) or default)
    except Exception:
        return default


def _id_list_env(name: str) -> List[int]:
    raw = os.getenv(name, "") or ""
    out: List[int] = []
    for part in raw.replace(",", "|").split("|"):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            pass
    return out


ALLOWED_GUILD_ID = _int_env("GUILD_ID", 0)
OWNER_ID = _int_env("OWNER_ID", 0)
SECURITY_LOG_CHANNEL_ID = _int_env("SECURITY_LOG_CHANNEL_ID", 0)
OWNER_ROLE_IDS = _id_list_env("OWNER_ROLE_IDS")
CO_OWNER_ROLE_IDS = _id_list_env("CO_OWNER_ROLE_IDS")
ALERT_USER_IDS = _id_list_env("ALERT_USER_IDS")  # always DM these user ids

WINDOW_SECONDS = _int_env("ANTINUKE_WINDOW_SECONDS", 120)
THRESHOLD_DEMOTE = _int_env("ANTINUKE_DEMOTE_THRESHOLD", 6)
THRESHOLD_RESTORE = _int_env("ANTINUKE_RESTORE_THRESHOLD", 2)
THRESHOLD_DESTRUCTIVE = _int_env("ANTINUKE_DESTRUCTIVE_THRESHOLD", 15)

LIMITS = {
    "demote": (3, 600),
    "vacation": (8, 600),
    "nonactive": (8, 600),
    "vouch": (10, 600),
    "restore": (1, 1800),
    "dbrestore": (10, 300),
    "backup": (3, 600),
    "bdel": (5, 600),
    "destructive": (5, 300),
}

_windows: Dict[str, Dict[int, Deque[float]]] = defaultdict(lambda: defaultdict(deque))
_shutdown_triggered = False
_shutdown_lock = asyncio.Lock()

_action_log: Deque[Tuple[float, str, int, str]] = deque(maxlen=100)
_recent_demote: Deque[float] = deque(maxlen=50)
_recent_restore: Deque[float] = deque(maxlen=20)
_recent_destructive: Deque[float] = deque(maxlen=80)


def _now() -> float:
    return time.time()


def _fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def is_owner(user_id: int) -> bool:
    return bool(OWNER_ID) and int(user_id) == int(OWNER_ID)


def allowed_guild(guild: Optional[discord.Guild]) -> bool:
    if guild is None:
        return False
    if not ALLOWED_GUILD_ID:
        return True
    return int(guild.id) == int(ALLOWED_GUILD_ID)


async def check_rate(user_id: int, action: str) -> Optional[str]:
    max_count, window = LIMITS.get(action, LIMITS["destructive"])
    q = _windows[action][int(user_id)]
    t = _now()
    while q and t - q[0] > window:
        q.popleft()
    if len(q) >= max_count:
        retry = int(window - (t - q[0])) + 1
        return (
            f"Rate limit: max **{max_count}** `{action}` per **{window // 60}m**. "
            f"Try again in **{retry}s**."
        )
    q.append(t)
    return None


def _build_log_text(limit: int = 25) -> str:
    lines: List[str] = []
    for ts, action, uid, detail in list(_action_log)[-limit:]:
        lines.append(f"`{_fmt_ts(ts)}` **{action}** by `{uid}` — {detail}")
    return "\n".join(lines) if lines else "_No Multitool actions logged._"


def _owner_role_ids() -> Set[int]:
    """Role IDs from env + config (in case config was loaded with values)."""
    ids = set(OWNER_ROLE_IDS) | set(CO_OWNER_ROLE_IDS)
    try:
        from config import OWNER_ROLE_IDS as C_OWN, CO_OWNER_ROLE_IDS as C_CO
        ids |= set(C_OWN or [])
        ids |= set(C_CO or [])
    except Exception:
        pass
    return {int(x) for x in ids if x}


async def _collect_alert_recipients(
    bot: commands.Bot,
    guild: Optional[discord.Guild],
) -> Set[int]:
    """Collect bot owner + guild owner + everyone with owner/co-owner roles.

    Chunks the guild first so role.members is populated (needed when
    chunk_guilds_at_startup=False).
    """
    ids: Set[int] = set()
    if OWNER_ID:
        ids.add(int(OWNER_ID))
    for uid in ALERT_USER_IDS:
        ids.add(int(uid))
    if guild is None:
        return ids
    if guild.owner_id:
        ids.add(int(guild.owner_id))

    # Ensure member cache is filled so role.members works
    try:
        if not guild.chunked:
            await guild.chunk(cache=True)
    except Exception as e:
        print(f"⚠️ guild.chunk failed: {e}")

    role_ids = _owner_role_ids()
    print(f"🛡️ Owner/co-owner role IDs: {role_ids or '(none configured)'}")

    for rid in role_ids:
        role = guild.get_role(int(rid))
        if role is None:
            print(f"⚠️ Owner role id {rid} not found on guild")
            continue
        for member in list(getattr(role, "members", []) or []):
            if not getattr(member, "bot", False):
                ids.add(int(member.id))

    # Fallback scan of cached members
    if role_ids:
        for member in guild.members:
            if getattr(member, "bot", False):
                continue
            if any(r.id in role_ids for r in member.roles):
                ids.add(int(member.id))

    print(f"🛡️ Alert recipients: {ids}")
    return ids


async def _send_dm_embed(
    bot: commands.Bot,
    guild: Optional[discord.Guild],
    uid: int,
    embed: discord.Embed,
) -> tuple:
    """Best-effort DM. Returns (ok: bool, error: str|None).

    Discord still blocks DMs if the user disabled "messages from server members".
    There is no API to force a DM against privacy settings.
    """
    uid = int(uid)
    last_err = None

    # 1) Prefer guild member object (same mutual server → higher success rate)
    member = None
    if guild is not None:
        member = guild.get_member(uid)
        if member is None:
            try:
                member = await guild.fetch_member(uid)
            except Exception as e:
                last_err = str(e)

    if member is not None:
        try:
            await member.send(embed=embed)
            return True, None
        except discord.Forbidden as e:
            last_err = f"Forbidden (member.send): {e}"
        except Exception as e:
            last_err = f"member.send: {e}"

    # 2) Explicit DM channel
    try:
        user = bot.get_user(uid)
        if user is None:
            user = await bot.fetch_user(uid)
        dm = await user.create_dm()
        await dm.send(embed=embed)
        return True, None
    except discord.Forbidden as e:
        last_err = (
            f"Forbidden: user closed DMs / does not allow server-member DMs ({e})"
        )
    except Exception as e:
        last_err = str(e)

    return False, last_err


async def security_log(
    bot: commands.Bot,
    title: str,
    description: str,
    color=discord.Color.orange(),
):
    print(f"🛡️ [ANTINUKE/Multitool] {title}: {description}")
    if not SECURITY_LOG_CHANNEL_ID:
        return
    ch = bot.get_channel(SECURITY_LOG_CHANNEL_ID)
    if ch is None:
        try:
            ch = await bot.fetch_channel(SECURITY_LOG_CHANNEL_ID)
        except Exception:
            return
    try:
        embed = discord.Embed(title=f"🛡️ {title}", description=description[:4000], color=color)
        embed.timestamp = discord.utils.utcnow()
        await ch.send(embed=embed)
    except Exception as e:
        print(f"⚠️ security_log failed: {e}")


async def emergency_shutdown(
    bot: commands.Bot,
    guild: Optional[discord.Guild],
    reason: str,
    detail: str = "",
):
    global _shutdown_triggered
    async with _shutdown_lock:
        if _shutdown_triggered:
            return
        _shutdown_triggered = True

    print(f"🚨 MULTITOOL EMERGENCY SHUTDOWN: {reason} | {detail}")

    log_block = _build_log_text(30)
    demote_n = sum(1 for x in _recent_demote if _now() - x <= WINDOW_SECONDS)
    restore_n = sum(1 for x in _recent_restore if _now() - x <= WINDOW_SECONDS)
    destr_n = sum(1 for x in _recent_destructive if _now() - x <= WINDOW_SECONDS)

    guild_name = getattr(guild, "name", "unknown")
    guild_id = getattr(guild, "id", ALLOWED_GUILD_ID)

    embed = discord.Embed(
        title="🚨 IMMEDIATE ATTENTION REQUIRED — Multitool stopped",
        description=(
            f"**⚠️ Go online / check the server now.**\n\n"
            f"**Scope:** BRSQ Multitool only (not other bots / server audit)\n"
            f"**Reason:** {reason}\n"
            f"**Detail:** {detail or '—'}\n"
            f"**Guild:** `{guild_name}` (`{guild_id}`)\n"
            f"**Window:** last **{WINDOW_SECONDS}s**\n\n"
            f"**Multitool counters:** demote `{demote_n}` · restore `{restore_n}` · "
            f"destructive `{destr_n}`\n\n"
            f"**What happened:** Multitool self-stopped after suspicious activity "
            f"(or a manual `-testalert` drill).\n\n"
            f"**What to do:**\n"
            f"1. Open the server and check recent Multitool commands / audit log\n"
            f"2. If token may be compromised — reset it in Discord Developer Portal\n"
            f"3. Start the bot again only when the situation is under control"
        ),
        color=discord.Color.red(),
    )
    embed.add_field(name="Multitool action log", value=log_block[:1020] or "—", inline=False)
    embed.set_footer(text="BRSQ Multitool • Anti-nuke (bot-scoped)")
    embed.timestamp = discord.utils.utcnow()

    try:
        await security_log(
            bot,
            "MULTITOOL EMERGENCY SHUTDOWN",
            f"{reason}\n{detail}\n\n{log_block}",
            color=discord.Color.red(),
        )
    except Exception:
        pass

    recipients = await _collect_alert_recipients(bot, guild)
    print(f"🛡️ Alerting {len(recipients)} recipient(s): {recipients}")

    async def _dm(uid: int):
        ok, err = await _send_dm_embed(bot, guild, uid, embed)
        if ok:
            print(f"📩 Emergency DM sent to {uid}")
        else:
            print(f"⚠️ Could not DM {uid}: {err}")

    await asyncio.gather(*[_dm(uid) for uid in recipients], return_exceptions=True)
    await asyncio.sleep(2)
    print("🛑 Closing Multitool due to anti-nuke emergency...")
    try:
        await bot.close()
    except Exception as e:
        print(f"⚠️ bot.close failed: {e}")
        try:
            os._exit(1)
        except Exception:
            pass


async def send_test_alert(
    bot: commands.Bot,
    guild: Optional[discord.Guild],
    requester: discord.abc.User,
) -> dict:
    """Send a non-destructive test alert to all configured owner recipients."""
    log_block = _build_log_text(15)
    desc = (
        "This is a **test** of the owner notification system.\n"
        f"Triggered by: `{requester}` (`{getattr(requester, 'id', '?')}`)\n"
        f"Guild: `{getattr(guild, 'name', '—')}` (`{getattr(guild, 'id', '—')}`)\n\n"
        "If you received this DM, emergency alerts are working.\n"
        "**The bot will NOT shut down.**"
    )
    embed = discord.Embed(
        title="🧪 Multitool alert test (no shutdown)",
        description=desc,
        color=discord.Color.gold(),
    )
    embed.add_field(name="Recent Multitool action log", value=log_block[:1020] or "—", inline=False)
    embed.set_footer(text="BRSQ Multitool • testalert")
    embed.timestamp = discord.utils.utcnow()

    recipients = sorted(await _collect_alert_recipients(bot, guild))
    sent = 0
    failed: List[str] = []
    for uid in recipients:
        ok, err = await _send_dm_embed(bot, guild, uid, embed)
        if ok:
            sent += 1
            print(f"📩 testalert DM sent to {uid}")
        else:
            failed.append(f"{uid}: {err}")
            print(f"⚠️ testalert DM failed for {uid}: {err}")

    try:
        await security_log(
            bot,
            "Alert test",
            f"By {requester} (`{getattr(requester, 'id', '?')}`). "
            f"Recipients: {recipients}. Sent={sent}, failed={len(failed)}",
            color=discord.Color.gold(),
        )
    except Exception:
        pass

    return {"sent": sent, "failed": failed, "recipients": recipients}


async def record_multitool_action(
    bot: commands.Bot,
    ctx: commands.Context,
    action: str,
    detail: str = "",
):
    t = _now()
    uid = int(ctx.author.id)
    _action_log.append((t, action, uid, detail or action))

    if action == "demote":
        _recent_demote.append(t)
        n = sum(1 for x in _recent_demote if t - x <= WINDOW_SECONDS)
        if n >= THRESHOLD_DEMOTE:
            asyncio.create_task(
                emergency_shutdown(
                    bot,
                    ctx.guild,
                    f"Multitool demote spam ({n}/{THRESHOLD_DEMOTE} in {WINDOW_SECONDS}s)",
                    f"last by `{ctx.author}` (`{uid}`) — {detail}",
                )
            )
    elif action == "restore":
        _recent_restore.append(t)
        n = sum(1 for x in _recent_restore if t - x <= WINDOW_SECONDS)
        if n >= THRESHOLD_RESTORE:
            asyncio.create_task(
                emergency_shutdown(
                    bot,
                    ctx.guild,
                    f"Multitool restore spam ({n}/{THRESHOLD_RESTORE} in {WINDOW_SECONDS}s)",
                    f"last by `{ctx.author}` (`{uid}`) — {detail}",
                )
            )

    if action in ("demote", "restore", "backup", "bdel", "rmdays", "vacation", "nonactive"):
        _recent_destructive.append(t)
        n = sum(1 for x in _recent_destructive if t - x <= WINDOW_SECONDS)
        if n >= THRESHOLD_DESTRUCTIVE:
            asyncio.create_task(
                emergency_shutdown(
                    bot,
                    ctx.guild,
                    f"Multitool destructive command flood ({n}/{THRESHOLD_DESTRUCTIVE} in {WINDOW_SECONDS}s)",
                    f"last `{action}` by `{ctx.author}` (`{uid}`) — {detail}",
                )
            )


def install_global_checks(bot: commands.Bot):
    @bot.check
    async def _guild_lock(ctx: commands.Context) -> bool:
        if ctx.guild is None:
            try:
                await ctx.send("⛔ Commands are disabled in DMs.")
            except Exception:
                pass
            return False
        if not allowed_guild(ctx.guild):
            try:
                await ctx.send("⛔ This bot is locked to a single configured server.")
            except Exception:
                pass
            print(f"🚫 Blocked Multitool command in foreign guild {ctx.guild.id} by {ctx.author.id}")
            return False
        return True

    @bot.before_invoke
    async def _before_invoke(ctx: commands.Context):
        print(f"🔐 multitool cmd={ctx.command} user={ctx.author.id} ch={getattr(ctx.channel, 'id', None)}")


def install_event_guards(bot: commands.Bot):
    """Only Multitool-scoped events. No monitoring of bans/kicks/channels from others."""

    @bot.event
    async def on_guild_join(guild: discord.Guild):
        if ALLOWED_GUILD_ID and int(guild.id) != int(ALLOWED_GUILD_ID):
            print(f"🛡️ Multitool leaving unauthorized guild {guild.id} ({guild.name})")
            try:
                await security_log(
                    bot,
                    "Left unauthorized guild",
                    f"Guild `{guild.name}` (`{guild.id}`). Locked to `{ALLOWED_GUILD_ID}`.",
                    color=discord.Color.red(),
                )
            except Exception:
                pass
            try:
                await guild.leave()
            except Exception as e:
                print(f"⚠️ Could not leave guild {guild.id}: {e}")


async def require_owner(ctx: commands.Context) -> bool:
    if is_owner(ctx.author.id):
        return True
    await ctx.send(embed=discord.Embed(
        title="⛔ Access Denied",
        description="Owner only.",
        color=discord.Color.red(),
    ))
    return False


async def guard_command(ctx: commands.Context, action: str) -> bool:
    if ctx.guild is None or not allowed_guild(ctx.guild):
        return False
    # Bot owner bypasses Multitool rate limits (maintenance: dbrestore, backup, etc.)
    if not is_owner(ctx.author.id):
        err = await check_rate(ctx.author.id, action)
        if err:
            await ctx.send(embed=discord.Embed(
                title="⛔ Rate Limited",
                description=err,
                color=discord.Color.orange(),
            ))
            return False
    try:
        await record_multitool_action(ctx.bot, ctx, action, detail=str(ctx.message.content)[:120])
    except Exception as e:
        print(f"⚠️ record_multitool_action: {e}")
    return True


def assert_safe_member_action(actor: discord.Member, target: discord.Member) -> Optional[str]:
    if target.id == actor.id:
        return "You cannot target yourself for this action."
    if is_owner(target.id):
        return "You cannot target the bot owner."
    if actor.guild.owner_id == target.id:
        return "You cannot target the server owner."
    if not is_owner(actor.id):
        if actor.top_role <= target.top_role:
            return "Your highest role must be **above** the target's role."
    return None


def warn_dangerous_permissions(guild: discord.Guild, me: discord.Member):
    if me.guild_permissions.administrator:
        print(
            "🚨 SECURITY: Multitool has ADMINISTRATOR permission. "
            "Prefer granular Manage Roles + Send Messages only."
        )
    dangerous = []
    perms = me.guild_permissions
    for name in (
        "ban_members", "kick_members", "manage_channels", "manage_guild",
        "manage_roles", "mention_everyone", "administrator",
    ):
        if getattr(perms, name, False):
            dangerous.append(name)
    if dangerous:
        print(f"🔐 Multitool permissions in {guild.id}: {', '.join(dangerous)}")
