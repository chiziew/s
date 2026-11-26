"""-purge <count> — bulk-delete messages (skips pinned)."""

from __future__ import annotations

import asyncio
import discord
from discord.ext import commands

from config import (
    OWNER_ID,
    RU_STAFF_ROLE_ID,
    ENG_STAFF_ROLE_ID,
    RAID_MANAGER_ROLE_ID,
    PURGE_CHANNEL_IDS,
)
from utils.staff_roles import is_high_staff_member, has_any_role_or_rank
from utils.cleanup import delete_command, DELAY_ERROR, DELAY_CONFIRM, DELAY_HELP
from utils.antinuke import guard_command

MAX_PURGE = 9999
# Discord bulk-delete API accepts at most 100 messages per request
_BULK_CHUNK = 100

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


def _purge_embed(title: str, description: str = "", color: discord.Color = None) -> discord.Embed:
    """Purge-specific embed with standard formatting."""
    if color is None:
        color = discord.Color.blurple()
    return discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )


def _can_purge(member: discord.Member) -> bool:
    if member.id == OWNER_ID:
        return True
    # RU/ENG Staff / Raid Manager OR any staff rank >= Trial Moderator
    allowed_ids = {x for x in (RU_STAFF_ROLE_ID, ENG_STAFF_ROLE_ID, RAID_MANAGER_ROLE_ID) if x}
    if has_any_role_or_rank(member, role_ids=allowed_ids, min_key="trial moderator"):
        return True
    for r in member.roles:
        n = (r.name or "").strip().lower()
        if n in ("raid manager", "raidmanager") or n.startswith("raid manager"):
            return True
    return False


def _channel_allowed(ctx: commands.Context) -> bool:
    if ctx.author.id == OWNER_ID or is_high_staff_member(ctx.author):
        return True
    return bool(ctx.channel and ctx.channel.id in set(PURGE_CHANNEL_IDS or []))


def setup(bot: commands.Bot):
    @bot.command(name="purge")
    @commands.cooldown(1, 15, commands.BucketType.user)
    async def purge(ctx: commands.Context, count: int = None):
        """Delete last N messages in channel (pinned messages are skipped)."""
        if not _can_purge(ctx.author):
            await delete_command(ctx)
            return await ctx.send(
                embed=_error_embed("Permission Denied", (
                    "Only **Raid Manager**, **RU Staff**, **ENG Staff**, "
                    "or **High Staff+** can use `-purge`."
                )),
                delete_after=DELAY_ERROR,
            )

        if not _channel_allowed(ctx):
            await delete_command(ctx)
            chans = " ".join(f"<#{c}>" for c in (PURGE_CHANNEL_IDS or [])) or "configured channels"
            return await ctx.send(
                embed=_error_embed("Wrong Channel", (
                    f"This command can only be used in: {chans}\n"
                    f"(High Staff may purge in any channel.)"
                )),
                delete_after=DELAY_ERROR,
            )

        if not await guard_command(ctx, "destructive"):
            return

        if count is None:
            await delete_command(ctx)
            return await ctx.send(
                embed=_info_embed("Command Guide: `-purge", (
                    "Delete the last **N** messages in this channel.\n"
                    "Pinned messages are **not** deleted.\n\n"
                    "**Usage**\n"
                    "```\n"
                    "-purge 50\n"
                    "-purge 500\n"
                    "-purge 9999\n"
                    "```\n"
                    f"**Max:** `{MAX_PURGE}` messages per command\n\n"
                    "**Who can use**\n"
                    "• Raid Manager · RU Staff · ENG Staff — only in configured channels\n"
                    "• High Staff (High Influence+) / Owner — any channel"
                )),
                delete_after=DELAY_HELP,
            )

        try:
            count = int(count)
        except Exception:
            await delete_command(ctx)
            return await ctx.send(
                embed=_error_embed("Invalid Count", "Count must be a positive integer.\nExample: `-purge 100`"),
                delete_after=DELAY_ERROR,
            )

        if count < 1:
            await delete_command(ctx)
            return await ctx.send(
                embed=_error_embed("Invalid Count", "Count must be at least 1."),
                delete_after=DELAY_ERROR,
            )

        if count > MAX_PURGE:
            await delete_command(ctx)
            return await ctx.send(
                embed=_error_embed("Too Many", f"Max is **{MAX_PURGE}** messages per command."),
                delete_after=DELAY_ERROR,
            )

        if not ctx.channel.permissions_for(ctx.guild.me).manage_messages:
            await delete_command(ctx)
            return await ctx.send(
                embed=_error_embed("Missing Permissions", "Bot needs **Manage Messages** in this channel."),
                delete_after=DELAY_ERROR,
            )

        await delete_command(ctx)

        status = await ctx.send(
            embed=_purge_embed(
                "🧹 Purging…",
                f"Deleting up to **{count}** message(s)…",
                color=discord.Color.orange(),
            )
        )

        deleted = 0
        skipped_pinned = 0
        remaining = count
        reason = f"Purge by {ctx.author} ({ctx.author.id})"

        def check(m: discord.Message) -> bool:
            nonlocal skipped_pinned
            if m.pinned:
                skipped_pinned += 1
                return False
            # Don't delete the status message itself
            if status and m.id == status.id:
                return False
            return True

        try:
            while remaining > 0:
                chunk = min(remaining, _BULK_CHUNK)
                purged = await ctx.channel.purge(
                    limit=chunk,
                    check=check,
                    bulk=True,
                    reason=reason,
                )
                n = len(purged)
                deleted += n
                remaining -= n
                # Nothing more to delete (empty channel / only pinned left)
                if n == 0:
                    break
                # Brief pause between bulk calls to reduce rate-limit risk
                if remaining > 0:
                    await asyncio.sleep(0.8)
        except discord.Forbidden:
            try:
                await status.edit(
                    embed=_error_embed("Forbidden", f"Cannot delete messages here.\nDeleted so far: **{deleted}**"),
                )
            except Exception:
                pass
            return
        except Exception as e:
            try:
                await status.edit(
                    embed=_error_embed("Purge Failed", f"Deleted so far: **{deleted}**\n```{e}```"),
                )
            except Exception:
                pass
            return

        embed = _success_embed(
            "🧹 Purge Complete",
            f"Deleted **{deleted}** message(s).\nSkipped pinned: **{skipped_pinned}**"
        )
        embed.set_footer(text=f"By {ctx.author}")
        try:
            await status.edit(embed=embed)
            await asyncio.sleep(DELAY_CONFIRM)
            await status.delete()
        except Exception:
            try:
                await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
            except Exception:
                pass

    @purge.error
    async def purge_error(ctx, error):
        await delete_command(ctx)
        if isinstance(error, commands.CommandOnCooldown):
            await ctx.send(
                embed=_warning_embed("Cooldown", f"Wait **{error.retry_after:.1f}s** before purging again."),
                delete_after=DELAY_ERROR,
            )
        elif isinstance(error, commands.BadArgument):
            await ctx.send(
                embed=_error_embed("Invalid Arguments", "Use `-purge <count>` (e.g. `-purge 100`).\nMax: **9999**"),
                delete_after=DELAY_ERROR,
            )