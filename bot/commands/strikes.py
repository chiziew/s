import discord
from discord.ext import commands, tasks
from database import (
    add_warn, add_strike, get_active_warns, get_active_strikes,
    remove_warn, remove_strike, clear_expired_warns, clear_expired_strikes,
    remove_all_strikes, remove_all_warns,
    get_and_clear_expired_warns, get_and_clear_expired_strikes,
    deactivate_vouches,
)
from config import (
    OWNER_ID, STRIKE_CHANNEL_ID,
    DEMOTE_CHANNEL_ID, GUILD_ID, WARN_1_2_ROLE_ID, STRIKE_1_3_ROLE_ID, STRIKE_2_3_ROLE_ID,
)
from utils.staff_roles import ROLE_DISPLAY_NAMES, find_guild_role, strip_all_staff_roles
import time
from typing import Optional

WARN_DAYS = 15
STRIKE_DAYS = 30

cleanup_task = None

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


def _strike_embed(title: str, description: str = "", color: discord.Color = None) -> discord.Embed:
    """Strike/warn-specific embed with standard formatting."""
    if color is None:
        color = discord.Color.blurple()
    return discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )


def is_owner(user: discord.Member) -> bool:
    return user.id == OWNER_ID


def has_strike_access(user: discord.Member) -> bool:
    from utils.staff_roles import has_min_staff_rank, is_high_staff_member
    if is_owner(user):
        return True
    return is_high_staff_member(user) or has_min_staff_rank(user, "left wing")


def can_strike(user: discord.Member) -> bool:
    return is_owner(user) or has_strike_access(user)


def check_channel(ctx: commands.Context) -> bool:
    if is_owner(ctx.author):
        return True
    if not STRIKE_CHANNEL_ID:
        return True
    return ctx.channel.id == STRIKE_CHANNEL_ID


def parse_target(ctx: commands.Context, target: str) -> tuple:
    """Возвращает (user_id, username, member или None)"""
    if target.isdigit():
        user_id = int(target)
        member = ctx.guild.get_member(user_id)
        username = str(member) if member else f"ID:{user_id}"
        return user_id, username, member

    cleaned = target.replace("<@", "").replace("!", "").replace(">", "")
    if cleaned.isdigit():
        user_id = int(cleaned)
        member = ctx.guild.get_member(user_id)
        username = str(member) if member else f"ID:{user_id}"
        return user_id, username, member

    return None, None, None


def start_strikes_checker() -> None:
    global cleanup_task
    if cleanup_task and not cleanup_task.is_running():
        cleanup_task.start()


async def sync_status_roles(guild: Optional[discord.Guild], member: Optional[discord.Member], warn_count: int, strike_count: int) -> None:
    """Выдаёт/снимает роли статуса варнов и страйков в зависимости от текущего кол-ва"""
    if not guild or not member:
        return

    warn_role = guild.get_role(WARN_1_2_ROLE_ID) if WARN_1_2_ROLE_ID else None
    strike1_role = guild.get_role(STRIKE_1_3_ROLE_ID) if STRIKE_1_3_ROLE_ID else None
    strike2_role = guild.get_role(STRIKE_2_3_ROLE_ID) if STRIKE_2_3_ROLE_ID else None

    to_add = []
    to_remove = []

    if warn_role:
        if warn_count == 1 and warn_role not in member.roles:
            to_add.append(warn_role)
        elif warn_count != 1 and warn_role in member.roles:
            to_remove.append(warn_role)

    if strike1_role:
        if strike_count == 1 and strike1_role not in member.roles:
            to_add.append(strike1_role)
        elif strike_count != 1 and strike1_role in member.roles:
            to_remove.append(strike1_role)

    if strike2_role:
        if strike_count == 2 and strike2_role not in member.roles:
            to_add.append(strike2_role)
        elif strike_count != 2 and strike2_role in member.roles:
            to_remove.append(strike2_role)

    try:
        if to_add:
            await member.add_roles(*to_add, reason="Warn/Strike status update")
        if to_remove:
            await member.remove_roles(*to_remove, reason="Warn/Strike status update")
    except:
        pass


def setup(bot: commands.Bot) -> None:
    global cleanup_task

    @tasks.loop(minutes=5)
    async def cleanup_expired():
        expired_warn_users = await get_and_clear_expired_warns()
        expired_strike_users = await get_and_clear_expired_strikes()

        affected_users = set(expired_warn_users) | set(expired_strike_users)
        if affected_users:
            guild = bot.get_guild(GUILD_ID)
            if guild:
                for user_id in affected_users:
                    member = guild.get_member(user_id)
                    if member:
                        warn_count = len(await get_active_warns(user_id))
                        strike_count = len(await get_active_strikes(user_id))
                        await sync_status_roles(guild, member, warn_count, strike_count)

    @cleanup_expired.before_loop
    async def before_cleanup():
        await bot.wait_until_ready()
        print("▶️ Timer started: Warns/Strikes cleanup (every 5 min)")

    cleanup_task = cleanup_expired

    # ==================== WARN ====================
    @bot.command(name="warn")
    async def warn(ctx, target: str = None, *, reason: str = "No reason"):
        if not can_strike(ctx.author):
            return await ctx.send(embed=_error_embed("Error", "⛔ Only **Left Wing+** can issue warns."))

        if not check_channel(ctx):
            channel = bot.get_channel(STRIKE_CHANNEL_ID)
            mention = channel.mention if channel else f"<#{STRIKE_CHANNEL_ID}>"
            return await ctx.send(embed=_error_embed("Error", f"⛔ This command can only be used in {mention}"))

        if not target:
            embed = _info_embed(
                "Command Guide: `-warn`",
                "Issue a warn to staff member.\n\n**2 warns = 1 strike**\nWarn lasts **15 days**."
            )
            embed.add_field(
                name="Usage",
                value="```\n-warn @user reason\n-warn 123456789012345678 reason\n```",
                inline=False
            )
            embed.add_field(
                name="Related commands",
                value="```\n-strike @user reason\n-strikes @user\n-rmwarn <id> reason\n```",
                inline=False
            )
            return await ctx.send(embed=embed)

        user_id, username, member = parse_target(ctx, target)
        if user_id is None:
            return await ctx.send(embed=_error_embed("Error", "❌ Invalid user. Use @mention or User ID."))

        if user_id == ctx.author.id:
            return await ctx.send(embed=_error_embed("Not Allowed", "❌ You cannot warn yourself."))

        end_ts = int(time.time()) + WARN_DAYS * 24 * 60 * 60
        warn_id = await add_warn(user_id, username, ctx.author.id, reason, end_ts)

        warns = await get_active_warns(user_id)
        warn_count = len(warns)
        display = member.mention if member else f"`{user_id}`"

        embed = _strike_embed(
            "⚠️ Warn Issued",
            f"{display} received a **warn**",
            color=discord.Color.orange()
        )
        embed.add_field(name="Warn ID", value=f"`{warn_id}`", inline=True)
        embed.add_field(name="Active Warns", value=f"**{warn_count}/2**", inline=True)
        embed.add_field(name="Expires", value=f"<t:{end_ts}:R>", inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.add_field(name="Moderator", value=ctx.author.mention, inline=False)
        embed.set_footer(text="Use -rmwarn <id> reason to remove")
        await ctx.send(embed=embed)

        if warn_count >= 2:
            for w in warns[:2]:
                await remove_warn(w[0])

            strike_end = int(time.time()) + STRIKE_DAYS * 24 * 60 * 60
            strike_id = await add_strike(user_id, username, ctx.author.id, f"Auto: 2 warns → strike ({reason})", strike_end)

            strikes = await get_active_strikes(user_id)
            strike_count = len(strikes)
            # Recalculate remaining warns after removing 2
            remaining_warns = await get_active_warns(user_id)
            remaining_warn_count = len(remaining_warns)

            embed2 = _strike_embed(
                "🔴 Auto Strike",
                f"{display} received a **strike** (2 warns)",
                color=discord.Color.red()
            )
            embed2.add_field(name="Strike ID", value=f"`{strike_id}`", inline=True)
            embed2.add_field(name="Active Strikes", value=f"**{strike_count}/3**", inline=True)
            embed2.add_field(name="Expires", value=f"<t:{strike_end}:R>", inline=True)
            embed2.set_footer(text="Use -rmstrike <id> reason to remove")
            await ctx.send(embed=embed2)

            if member:
                await sync_status_roles(ctx.guild, member, remaining_warn_count, strike_count)

            if strike_count >= 3 and member:
                await handle_demote(ctx, member, bot)
        else:
            if member:
                strikes = await get_active_strikes(user_id)
                strike_count = len(strikes)
                await sync_status_roles(ctx.guild, member, warn_count, strike_count)

    # ==================== STRIKE ====================
    @bot.command(name="strike")
    async def strike(ctx, target: str = None, *, reason: str = "No reason"):
        if not can_strike(ctx.author):
            return await ctx.send(embed=_error_embed("Error", "⛔ Only **Left Wing+** can issue strikes."))

        if not check_channel(ctx):
            channel = bot.get_channel(STRIKE_CHANNEL_ID)
            mention = channel.mention if channel else f"<#{STRIKE_CHANNEL_ID}>"
            return await ctx.send(embed=_error_embed("Error", f"⛔ This command can only be used in {mention}"))

        if not target:
            embed = _info_embed(
                "Command Guide: `-strike`",
                "Issue a strike to staff member.\n\n**3 strikes = demote**\nStrike lasts **30 days**."
            )
            embed.add_field(
                name="Usage",
                value="```\n-strike @user reason\n-strike 123456789012345678 reason\n```",
                inline=False
            )
            embed.add_field(
                name="Related commands",
                value="```\n-warn @user reason\n-strikes @user\n-rmstrike <id> reason\n```",
                inline=False
            )
            return await ctx.send(embed=embed)

        user_id, username, member = parse_target(ctx, target)
        if user_id is None:
            return await ctx.send(embed=_error_embed("Error", "❌ Invalid user. Use @mention or User ID."))

        if user_id == ctx.author.id:
            return await ctx.send(embed=_error_embed("Not Allowed", "❌ You cannot strike yourself."))

        end_ts = int(time.time()) + STRIKE_DAYS * 24 * 60 * 60
        strike_id = await add_strike(user_id, username, ctx.author.id, reason, end_ts)

        strikes = await get_active_strikes(user_id)
        strike_count = len(strikes)
        display = member.mention if member else f"`{user_id}`"

        embed = _strike_embed(
            "🔴 Strike Issued",
            f"{display} received a **strike**",
            color=discord.Color.red()
        )
        embed.add_field(name="Strike ID", value=f"`{strike_id}`", inline=True)
        embed.add_field(name="Active Strikes", value=f"**{strike_count}/3**", inline=True)
        embed.add_field(name="Expires", value=f"<t:{end_ts}:R>", inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.add_field(name="Moderator", value=ctx.author.mention, inline=False)
        embed.set_footer(text="Use -rmstrike <id> reason to remove")
        await ctx.send(embed=embed)

        if member:
            await sync_status_roles(ctx.guild, member, len(await get_active_warns(user_id)), strike_count)

        if strike_count >= 3 and member:
            await handle_demote(ctx, member, bot)

    # ==================== STRIKES ====================
    @bot.command(name="strikes")
    async def strikes(ctx, target: str = None):
        if not check_channel(ctx):
            channel = bot.get_channel(STRIKE_CHANNEL_ID)
            mention = channel.mention if channel else f"<#{STRIKE_CHANNEL_ID}>"
            return await ctx.send(embed=_error_embed("Error", f"⛔ This command can only be used in {mention}"))

        if not target:
            user_id = ctx.author.id
            display_name = ctx.author.display_name
        else:
            user_id, username, member = parse_target(ctx, target)
            if user_id is None:
                await ctx.send(embed=_error_embed("Error", "❌ Invalid user. Use @mention or User ID."))
            display_name = member.display_name if member else f"ID:{user_id}"

        warns = await get_active_warns(user_id)
        strikes_list = await get_active_strikes(user_id)

        embed = _strike_embed(
            f"📋 Strikes — {display_name}",
            color=discord.Color.gold()
        )

        if warns:
            lines = [f"`{w[0]}` — {w[4]} • expires <t:{w[6]}:R>" for w in warns]
            embed.add_field(name=f"⚠️ Warns ({len(warns)}/2)", value="\n".join(lines), inline=False)
        else:
            embed.add_field(name="⚠️ Warns (0/2)", value="None", inline=False)

        if strikes_list:
            lines = [f"`{s[0]}` — {s[4]} • expires <t:{s[6]}:R>" for s in strikes_list]
            embed.add_field(name=f"🔴 Strikes ({len(strikes_list)}/3)", value="\n".join(lines), inline=False)
        else:
            embed.add_field(name="🔴 Strikes (0/3)", value="None", inline=False)

        embed.add_field(
            name="Related commands",
            value="```\n-warn @user reason\n-strike @user reason\n-rmwarn <id> reason\n-rmstrike <id> reason\n```",
            inline=False
        )
        await ctx.send(embed=embed)

    # ==================== RMWARN ====================
    @bot.command(name="rmwarn")
    async def rmwarn(ctx, warn_id: str = None, *, reason: str = "No reason"):
        if not can_strike(ctx.author):
            return await ctx.send(embed=_error_embed("Error", "⛔ Only **Left Wing+** can remove warns."))

        if not check_channel(ctx):
            channel = bot.get_channel(STRIKE_CHANNEL_ID)
            mention = channel.mention if channel else f"<#{STRIKE_CHANNEL_ID}>"
            return await ctx.send(embed=_error_embed("Error", f"⛔ This command can only be used in {mention}"))

        if not warn_id:
            embed = _info_embed(
                "Command Guide: `-rmwarn`",
                "Remove a warn by ID.\nUse `-strikes @user` to see IDs."
            )
            embed.add_field(name="Usage", value="```\n-rmwarn W_20260802_a1b2c3d reason\n```", inline=False)
            embed.add_field(name="Related commands", value="```\n-rmstrike <id> reason\n-strikes @user\n```", inline=False)
            return await ctx.send(embed=embed)

        removed_user_id = await remove_warn(warn_id)

        embed = _success_embed(
            "Warn Removed",
        )
        embed.add_field(name="Warn ID", value=f"`{warn_id}`", inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.add_field(name="Moderator", value=ctx.author.mention, inline=False)
        await ctx.send(embed=embed)

        if removed_user_id:
            member = ctx.guild.get_member(removed_user_id)
            if member:
                warn_count = len(await get_active_warns(removed_user_id))
                strike_count = len(await get_active_strikes(removed_user_id))
                await sync_status_roles(ctx.guild, member, warn_count, strike_count)

    # ==================== RMSTRIKE ====================
    @bot.command(name="rmstrike")
    async def rmstrike(ctx, strike_id: str = None, *, reason: str = "No reason"):
        if not can_strike(ctx.author):
            return await ctx.send(embed=_error_embed("Error", "⛔ Only **Left Wing+** can remove strikes."))

        if not check_channel(ctx):
            channel = bot.get_channel(STRIKE_CHANNEL_ID)
            mention = channel.mention if channel else f"<#{STRIKE_CHANNEL_ID}>"
            return await ctx.send(embed=_error_embed("Error", f"⛔ This command can only be used in {mention}"))

        if not strike_id:
            embed = _info_embed(
                "Command Guide: `-rmstrike`",
                "Remove a strike by ID.\nUse `-strikes @user` to see IDs."
            )
            embed.add_field(name="Usage", value="```\n-rmstrike S_20260802_x9y8z7f reason\n```", inline=False)
            embed.add_field(name="Related commands", value="```\n-rmwarn <id> reason\n-strikes @user\n```", inline=False)
            return await ctx.send(embed=embed)

        removed_user_id = await remove_strike(strike_id)

        embed = _success_embed(
            "Strike Removed",
        )
        embed.add_field(name="Strike ID", value=f"`{strike_id}`", inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.add_field(name="Moderator", value=ctx.author.mention, inline=False)
        await ctx.send(embed=embed)

        if removed_user_id:
            member = ctx.guild.get_member(removed_user_id)
            if member:
                warn_count = len(await get_active_warns(removed_user_id))
                strike_count = len(await get_active_strikes(removed_user_id))
                await sync_status_roles(ctx.guild, member, warn_count, strike_count)


async def handle_demote(ctx: commands.Context, member: discord.Member, bot: commands.Bot) -> None:
    """Full staff wipe on 3 strikes — all staff + aux roles removed, vouches reset."""
    await remove_all_strikes(member.id)
    await remove_all_warns(member.id)
    await sync_status_roles(ctx.guild, member, 0, 0)
    await deactivate_vouches(member.id)

    removed = await strip_all_staff_roles(member, reason="3 strikes → full demote")
    roles_text = ", ".join(r.mention for r in removed) if removed else "None found"

    embed = _strike_embed(
        "⬇️ Full Demote (3 Strikes)",
        (
            f"{member.mention} reached **3 strikes** and has been **fully removed** from staff.\n"
            f"🔄 Strikes and warns reset to **0**. All active vouches deactivated."
        ),
        color=discord.Color.dark_red(),
    )
    embed.add_field(name="Roles removed", value=roles_text, inline=False)
    embed.add_field(name="Action", value="Manual review recommended", inline=False)
    embed.set_footer(text="BRSQ Multitool • Auto demote on 3 strikes")

    channel = bot.get_channel(DEMOTE_CHANNEL_ID)
    if channel:
        try:
            await channel.send(embed=embed)  # permanent log
            print(f"✅ Auto-demote log sent to channel {channel.id} ({channel.name})")
        except discord.Forbidden:
            print(f"❌ Missing permissions to send in DEMOTE_CHANNEL_ID={DEMOTE_CHANNEL_ID}")
        except discord.HTTPException as e:
            print(f"❌ Failed to send auto-demote log: {e}")
        except Exception as e:
            print(f"❌ Unexpected error sending auto-demote log: {e}")
    else:
        print(f"⚠️ DEMOTE_CHANNEL_ID={DEMOTE_CHANNEL_ID} not found")
        await ctx.send(embed=embed)