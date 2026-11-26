import discord
from discord.ext import commands
from typing import Optional
from config import HIGH_STAFF_ROLE_ID, OWNER_ID, DEMOTE_CHANNEL_ID, VOUCH_CHANNEL_ID
from database import (
    deactivate_vouches,
    add_vouch,
    add_demote,
    is_user_inactive,
    pause_vouch_timers,
    set_vouch_message,
    remove_all_strikes,
    remove_all_warns,
)
from utils.staff_roles import (
    ROLE_HIERARCHY,
    ROLE_DISPLAY_NAMES,
    resolve_role_key,
    role_rank,
    find_guild_role,
    get_highest_staff_key,
    format_alias_groups,
    compute_next_vouch,
    sync_auxiliary_roles,
    strip_all_staff_roles,
    is_protected_from_demote,
)
from utils.cleanup import (
    delete_command,
    DELAY_ERROR,
    DELAY_HELP,
    DELAY_CONFIRM,
)
from utils.antinuke import guard_command, assert_safe_member_action, is_owner as antinuke_is_owner

# Anti-nuke: demote is single-target only; never accept role-wide mass actions
_ANTI_NUKE_MAX_ROLE_STRIP = 15  # hard cap roles removed per demote call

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


def _demote_embed(title: str, description: str = "", color: discord.Color = None) -> discord.Embed:
    """Demote-specific embed with standard formatting."""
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


def has_high_staff(user: discord.Member) -> bool:
    from utils.staff_roles import is_high_staff_member
    return is_high_staff_member(user)


def can_demote(user: discord.Member) -> bool:
    return is_owner(user) or has_high_staff(user)


def check_demote_channel(ctx: commands.Context) -> bool:
    if is_owner(ctx.author):
        return True
    if not DEMOTE_CHANNEL_ID:
        return True
    return ctx.channel.id == DEMOTE_CHANNEL_ID


async def _get_channel(bot: commands.Bot, channel_id: int) -> Optional[discord.TextChannel]:
    """Get channel from cache or fetch via API."""
    if not channel_id:
        return None
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except Exception:
            channel = None
    return channel


def setup(bot: commands.Bot) -> None:

    @bot.command(name="demote")
    async def demote(ctx, member: discord.Member = None, *, args: str = None):
        """
        -demote @user reason                  → full demote (all staff roles)
        -demote @user role reason             → demote to specific lower role
        """
        if not can_demote(ctx.author):
            embed = _error_embed("Permission Denied", "Only **High Staff** can use the `-demote` command.")
            await delete_command(ctx)
            return await ctx.send(embed=embed, delete_after=DELAY_ERROR)

        if not check_demote_channel(ctx):
            channel = bot.get_channel(DEMOTE_CHANNEL_ID)
            mention = channel.mention if channel else f"<#{DEMOTE_CHANNEL_ID}>"
            embed = _error_embed("Wrong Channel", f"This command can only be used in {mention}")
            await delete_command(ctx)
            return await ctx.send(embed=embed, delete_after=DELAY_ERROR)

        if not await guard_command(ctx, "demote"):
            return

        if member is None:
            embed = _info_embed(
                "Command Guide: `-demote`",
                "Demote a staff member.\n"
                "⚠️ Role is a **text alias**, not a role mention.\n"
                "**Reason is required.**\n"
                "You can only demote ranks **below** yours (bot owner: any)."
            )
            embed.add_field(
                name="Usage",
                value=(
                    "```\n"
                    "-demote @user reason\n"
                    "  → Fully remove from staff (all staff roles)\n\n"
                    "-demote @user role reason\n"
                    "  → Demote down to a specific role\n"
                    "    (role must be lower than current)\n"
                    "```"
                ),
                inline=False,
            )
            embed.add_field(
                name="Role aliases",
                value=f"```\n{format_alias_groups()}\n```",
                inline=False,
            )
            embed.set_footer(text="BRSQ Multitool • Protection: no self-demote, owners protected")
            await delete_command(ctx)
            return await ctx.send(embed=embed, delete_after=DELAY_HELP)

        if member.id == ctx.author.id and not is_owner(ctx.author):
            embed = _error_embed("Self-Demote Blocked", "You cannot demote yourself.")
            await delete_command(ctx)
            return await ctx.send(embed=embed, delete_after=DELAY_ERROR)

        if is_protected_from_demote(member, ctx.guild) and not is_owner(ctx.author):
            embed = _error_embed("Protected Member", "You cannot demote members with **Owner** or **Co-Owner** roles (or the server owner).")
            await delete_command(ctx)
            return await ctx.send(embed=embed, delete_after=DELAY_ERROR)

        if not is_owner(ctx.author):
            author_key = get_highest_staff_key(ctx.author)
            target_key = get_highest_staff_key(member)
            if target_key is not None:
                if author_key is None or role_rank(author_key) <= role_rank(target_key):
                    embed = _error_embed("Rank Too Low", (
                        "You can only demote staff **below** your rank.\n"
                        f"Target rank: **{ROLE_DISPLAY_NAMES.get(target_key, target_key)}**.\n"
                        "Only the **bot developer** can demote equal/higher ranks."
                    ))
                    await delete_command(ctx)
                    return await ctx.send(embed=embed, delete_after=DELAY_ERROR)

        if not args or not args.strip():
            embed = _error_embed("Reason Required", "You must provide a reason.\nExample: `-demote @user inactivity`")
            await delete_command(ctx)
            return await ctx.send(embed=embed, delete_after=DELAY_ERROR)

        parts = args.strip().split(maxsplit=1)
        possible_role = parts[0]
        role_key = resolve_role_key(possible_role, allow_default=False)

        # Hierarchy / owner protection
        safe_err = assert_safe_member_action(ctx.author, member)
        if safe_err and not antinuke_is_owner(ctx.author.id):
            embed = _error_embed("Blocked", safe_err)
            await delete_command(ctx)
            return await ctx.send(embed=embed, delete_after=10)

        await delete_command(ctx)

        if role_key is not None:
            if len(parts) < 2 or not parts[1].strip():
                embed = _error_embed("Reason Required", (
                    f"You must provide a reason after the role.\n"
                    f"Example: `-demote @user {possible_role} inactivity`"
                ))
                return await ctx.send(embed=embed, delete_after=DELAY_ERROR)
            reason = parts[1].strip()
            await _partial_demote(ctx, bot, member, role_key, reason)
        else:
            reason = args.strip()
            await _full_demote(ctx, bot, member, reason)

    @demote.error
    async def demote_error(ctx, error):
        await delete_command(ctx)
        if isinstance(error, commands.MemberNotFound):
            await ctx.send(embed=_error_embed("Member Not Found", f"Member not found: `{error.argument}`"), delete_after=DELAY_ERROR)
        elif isinstance(error, commands.BadArgument):
            await ctx.send(embed=_error_embed("Invalid Arguments", "Use `-demote @user [role] reason`"), delete_after=DELAY_ERROR)


async def _full_demote(ctx, bot, member: discord.Member, reason: str):
    previous_role = get_highest_staff_key(member)
    removed = await strip_all_staff_roles(member, reason=f"Full demote by {ctx.author}: {reason}")
    await deactivate_vouches(member.id)
    await add_demote(
        user_id=member.id,
        username=str(member),
        demoted_by=ctx.author.id,
        reason=reason,
        from_role=ROLE_DISPLAY_NAMES.get(previous_role) if previous_role else None,
        to_role=None,
    )
    try:
        await remove_all_strikes(member.id)
        await remove_all_warns(member.id)
        from commands.strikes import sync_status_roles
        await sync_status_roles(ctx.guild, member, 0, 0)
    except Exception as e:
        print(f"⚠️ Could not clear warns/strikes on demote: {e}")

    roles_text = ", ".join(r.mention for r in removed) if removed else "None found"
    embed = _demote_embed(
        "⬇️ Full Demote",
        f"{member.mention} has been **fully removed** from staff.",
        color=discord.Color.dark_red(),
    )
    embed.add_field(name="Roles removed", value=roles_text, inline=False)
    embed.add_field(name="Reason", value=reason, inline=False)
    embed.add_field(name="By", value=ctx.author.mention, inline=True)
    embed.set_footer(text="BRSQ Multitool • Vouches deactivated • Warns/strikes cleared")

    channel = await _get_channel(bot, DEMOTE_CHANNEL_ID) if DEMOTE_CHANNEL_ID else ctx.channel
    if channel:
        try:
            await channel.send(embed=embed)
            print(f"✅ Demote log sent to channel {channel.id} ({channel.name})")
        except discord.Forbidden:
            print(f"❌ Missing permissions to send in DEMOTE_CHANNEL_ID={DEMOTE_CHANNEL_ID}")
            await ctx.send("⚠️ Нет прав писать в демоут-канал. Проверьте права бота.", delete_after=10)
        except discord.HTTPException as e:
            print(f"❌ Failed to send demote log: {e}")
            await ctx.send(f"⚠️ Ошибка отправки в демоут-канал: {e}", delete_after=10)
        except Exception as e:
            print(f"❌ Unexpected error sending demote log: {e}")
    else:
        print(f"⚠️ DEMOTE_CHANNEL_ID={DEMOTE_CHANNEL_ID} not found, falling back to ctx.channel")
        await ctx.send(embed=embed)

    if channel and channel.id != ctx.channel.id:
        confirm = _success_embed(
            "Demote Sent",
            f"{member.mention} fully demoted in {channel.mention}"
        )
        await ctx.send(embed=confirm, delete_after=DELAY_CONFIRM)


async def _partial_demote(ctx, bot, member: discord.Member, target_key: str, reason: str):
    target_display = ROLE_DISPLAY_NAMES[target_key]
    current_key = get_highest_staff_key(member)

    if current_key is None:
        embed = _error_embed("No Staff Roles", f"{member.mention} has no recognized staff roles.")
        return await ctx.send(embed=embed, delete_after=DELAY_ERROR)

    current_rank = role_rank(current_key)
    target_rank = role_rank(target_key)

    if target_rank >= current_rank:
        embed = _error_embed("Invalid Demote Target", (
            f"Target role **{target_display}** is not lower than current highest "
            f"**{ROLE_DISPLAY_NAMES[current_key]}**.\n"
            f"Demote target must be a **lower** role."
        ))
        return await ctx.send(embed=embed, delete_after=DELAY_ERROR)

    to_remove = []
    for key in ROLE_HIERARCHY:
        if role_rank(key) > target_rank:
            role = find_guild_role(ctx.guild, key)
            if role and role in member.roles:
                to_remove.append(role)

    target_role = find_guild_role(ctx.guild, target_key)
    if target_role and target_role not in member.roles:
        try:
            await member.add_roles(target_role, reason=f"Partial demote by {ctx.author}: {reason}")
        except discord.Forbidden:
            await ctx.send(embed=_warning_embed("Role Assignment Failed", f"Could not assign **{target_display}** (missing permissions)."), delete_after=DELAY_ERROR)

    if to_remove:
        try:
            await member.remove_roles(*to_remove, reason=f"Partial demote by {ctx.author}: {reason}")
        except discord.Forbidden:
            await ctx.send(embed=_warning_embed("Missing Permissions", "Could not remove some roles (missing permissions)."), delete_after=DELAY_ERROR)

    await deactivate_vouches(member.id)
    await add_demote(
        user_id=member.id,
        username=str(member),
        demoted_by=ctx.author.id,
        reason=reason,
        from_role=ROLE_DISPLAY_NAMES.get(current_key),
        to_role=target_display,
    )

    duration_text, next_vouch_text, next_vouch_ts = compute_next_vouch(target_key)
    new_vouch_id = await add_vouch(
        user_id=member.id,
        role_name=target_display,
        vouched_by=ctx.author.id,
        supervisor_id=ctx.author.id,
        next_vouch_timestamp=next_vouch_ts,
    )
    if await is_user_inactive(member.id, "Vacation"):
        await pause_vouch_timers(member.id)

    await sync_auxiliary_roles(member, target_key, reason=f"Partial demote → {target_display}")

    removed_text = ", ".join(r.mention for r in to_remove) if to_remove else "None"
    embed = _demote_embed(
        "⬇️ Partial Demote",
        f"{member.mention} demoted to **{target_display}**.",
        color=discord.Color.orange(),
    )
    embed.add_field(name="New role", value=target_display, inline=True)
    embed.add_field(name="Previous highest", value=ROLE_DISPLAY_NAMES[current_key], inline=True)
    embed.add_field(name="Roles removed", value=removed_text, inline=False)
    embed.add_field(name="Reason", value=reason, inline=False)
    embed.add_field(name="By", value=ctx.author.mention, inline=True)
    embed.add_field(
        name="Promotion reset",
        value=(
            f"New vouch started for **{target_display}**\n"
            f"Duration: **{duration_text}**\n"
            f"Next vouch: **{next_vouch_text}**\n"
            f"Vouch ID: `{new_vouch_id}`"
        ),
        inline=False,
    )
    embed.set_footer(text="BRSQ Multitool • Promotion timer restarted for new role")

    channel = await _get_channel(bot, DEMOTE_CHANNEL_ID) if DEMOTE_CHANNEL_ID else ctx.channel
    if channel:
        try:
            await channel.send(embed=embed)
            print(f"✅ Partial demote log sent to channel {channel.id} ({channel.name})")
        except discord.Forbidden:
            print(f"❌ Missing permissions to send in DEMOTE_CHANNEL_ID={DEMOTE_CHANNEL_ID}")
            await ctx.send("⚠️ Нет прав писать в демоут-канал. Проверьте права бота.", delete_after=10)
        except discord.HTTPException as e:
            print(f"❌ Failed to send partial demote log: {e}")
            await ctx.send(f"⚠️ Ошибка отправки в демоут-канал: {e}", delete_after=10)
        except Exception as e:
            print(f"❌ Unexpected error sending partial demote log: {e}")
    else:
        print(f"⚠️ DEMOTE_CHANNEL_ID={DEMOTE_CHANNEL_ID} not found, falling back to ctx.channel")
        await ctx.send(embed=embed)

    vouch_msg = (
        f"> **Demoted** - {member.mention}\n"
        f"> **New Role** - {target_display}\n"
        f"> **Duration** - {duration_text}\n"
        f"> **Next Vouch** - {next_vouch_text}\n"
        f"> **Reason** - {reason}\n"
        f"> **By** - {ctx.author.mention}\n"
        f"> **Vouch ID** - `{new_vouch_id}`\n"
        f"> *Promotion countdown restarted after demote*"
    )
    vouch_ch = await _get_channel(bot, VOUCH_CHANNEL_ID)
    if vouch_ch:
        sent = await vouch_ch.send(vouch_msg)
        if new_vouch_id and sent:
            await set_vouch_message(new_vouch_id, sent.id, sent.channel.id)

    if channel and channel.id != ctx.channel.id:
        confirm = _success_embed(
            "Demote Sent",
            f"{member.mention} demoted to **{target_display}** in {channel.mention}"
        )
        await ctx.send(embed=confirm, delete_after=DELAY_CONFIRM)