"""Owner-only database maintenance / restore helpers."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Dict, Tuple

import discord
from discord.ext import commands

from config import OWNER_ID, VOUCH_CHANNEL_ID, GUILD_ID
from database import get_all_active_vouches, set_vouch_message, init_db, wipe_all_data, wipe_group, WIPE_GROUPS
from utils.staff_roles import (
    display_to_role_key,
    PROMOTION_RULES,
    format_duration_text,
)
from utils.cleanup import delete_command, DELAY_ERROR, DELAY_HELP, DELAY_CONFIRM
from utils.antinuke import guard_command, security_log
from utils.webhook import update_nonactive_webhook, update_vacation_webhook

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


def _dbrestore_embed(title: str, description: str = "", color: discord.Color = None) -> discord.Embed:
    """DB restore-specific embed with standard formatting."""
    if color is None:
        color = discord.Color.blurple()
    return discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )


def owner_only():
    async def predicate(ctx: commands.Context) -> bool:
        if ctx.author.id != OWNER_ID:
            await ctx.send(
                embed=_error_embed("Access Denied", "Bot owner only."),
                delete_after=DELAY_ERROR,
            )
            return False
        return True
    return commands.check(predicate)


def _format_vouch_message(row: Dict) -> str:
    uid = row.get("user_id")
    sid = row.get("supervisor_id")
    role_name = row.get("role_name") or "?"
    code = row.get("vouch_code") or str(row.get("id") or "?")
    lang = (row.get("lang") or "—").strip() or "—"
    next_ts = row.get("next_vouch_timestamp")
    if next_ts:
        next_text = datetime.fromtimestamp(int(next_ts)).strftime("%d.%m.%Y %H:%M:%S")
    else:
        next_text = "X"
    key = display_to_role_key(role_name)
    rule = PROMOTION_RULES.get(key) if key else None
    if rule:
        dur = format_duration_text(rule["months"], rule["days"], rule.get("seconds", 0))
    else:
        dur = "X"
    days_removed = int(row.get("days_removed") or 0)
    lines = [
        f"> **Vouched** - <@{uid}>",
        f"> **Role** - {role_name}",
        f"> **Lang** - {lang}",
        f"> **Duration** - {dur}",
        f"> **Next Vouch** - {next_text}",
        f"> **Under supervision of** - {f'<@{sid}>' if sid else '—'}",
        f"> **Vouch ID** - `{code}`",
    ]
    if days_removed:
        lines.append(f"> **Days removed** - {days_removed}")
    return "\n".join(lines)


async def _restore_vouches(ctx: commands.Context, bot: commands.Bot) -> Tuple[int, int]:
    """Re-post all active vouches into VOUCH_CHANNEL and update message_id links."""
    channel = bot.get_channel(VOUCH_CHANNEL_ID) if VOUCH_CHANNEL_ID else None
    if channel is None:
        raise RuntimeError("VOUCH_CHANNEL_ID not configured or channel not found")

    active = await get_all_active_vouches()
    if not active:
        return 0, 0

    # Sort by hierarchy then timestamp for readable order
    from utils.staff_roles import role_rank

    def sort_key(r: Dict) -> Tuple[int, int]:
        key = display_to_role_key(r.get("role_name"))
        return (-role_rank(key) if key else 0, -(r.get("timestamp") or 0))

    active = sorted(active, key=sort_key)

    posted = 0
    failed = 0
    for row in active:
        try:
            content = _format_vouch_message(row)
            msg = await channel.send(content)
            ref = row.get("vouch_code") or row.get("id")
            if ref and msg:
                await set_vouch_message(ref, msg.id, msg.channel.id)
            posted += 1
            await asyncio.sleep(0.6)  # avoid rate limits
        except Exception as e:
            failed += 1
            print(f"⚠️ vouch restore failed for {row.get('id')}: {e}")
            await asyncio.sleep(1.0)
    return posted, failed


def setup(bot: commands.Bot):
    @bot.command(name="dbrestore")
    @owner_only()
    async def dbrestore(ctx, target: str = None):
        """
        Owner DB maintenance:
          -dbrestore vouches   → re-post all active vouch messages
          -dbrestore inactive  → refresh Non Active / Vacation webhooks
          -dbrestore schema    → re-run init_db / ensure tables
        """
        if not await guard_command(ctx, "dbrestore"):
            return

        if not target:
            await delete_command(ctx)
            return await ctx.send(
                embed=_info_embed(
                    "Command Guide: `-dbrestore`",
                    "Owner-only database / channel sync tools.\n\n"
                    "```\n"
                    "-dbrestore vouches\n"
                    "  Re-post every active vouch into the vouch channel\n"
                    "  and update message_id / channel_id in the DB.\n\n"
                    "-dbrestore inactive\n"
                    "  Rebuild Non Active & Vacation webhook lists.\n\n"
                    "-dbrestore schema\n"
                    "  Ensure tables/indexes exist (safe, non-destructive).\n"
                    "```"
                ),
                delete_after=DELAY_HELP,
            )

        key = target.strip().lower()
        await delete_command(ctx)

        if key in ("vouches", "vouch", "v"):
            status = await ctx.send("🔄 Restoring vouch messages…")
            try:
                posted, failed = await _restore_vouches(ctx, bot)
                await security_log(
                    bot,
                    "DB restore: vouches",
                    f"By {ctx.author} (`{ctx.author.id}`). Posted={posted}, failed={failed}",
                )
                embed = _dbrestore_embed(
                    "✅ Vouch DB Restored",
                    (
                        f"Posted **{posted}** active vouch message(s).\n"
                        f"Failed: **{failed}**\n"
                        f"Channel: <#{VOUCH_CHANNEL_ID}>"
                    ),
                    color=discord.Color.green(),
                )
                await status.edit(content=None, embed=embed)
            except Exception as e:
                await status.edit(
                    content=None,
                    embed=_error_embed("Restore Failed", f"```{e}```"),
                )
            return

        if key in ("inactive", "na", "vacation", "vac", "webhooks"):
            status = await ctx.send("🔄 Refreshing inactive webhooks…")
            try:
                await update_nonactive_webhook(bot)
                await update_vacation_webhook(bot)
                await security_log(
                    bot,
                    "DB restore: inactive webhooks",
                    f"By {ctx.author} (`{ctx.author.id}`)",
                )
                await status.edit(
                    content=None,
                    embed=_success_embed(
                        "✅ Inactive Lists Restored",
                        "Non Active and Vacation webhook messages were updated.",
                    ),
                )
            except Exception as e:
                await status.edit(
                    content=None,
                    embed=_error_embed("Restore Failed", f"```{e}```"),
                )
            return

        if key in ("schema", "tables", "init"):
            status = await ctx.send("🔄 Ensuring database schema…")
            try:
                await init_db()
                await security_log(
                    bot,
                    "DB restore: schema",
                    f"By {ctx.author} (`{ctx.author.id}`)",
                )
                await status.edit(
                    content=None,
                    embed=_success_embed(
                        "✅ Schema OK",
                        "Tables and indexes verified / created.",
                    ),
                )
            except Exception as e:
                await status.edit(
                    content=None,
                    embed=_error_embed("Schema Failed", f"```{e}```"),
                )
            return

        await ctx.send(
            embed=_error_embed("Unknown Target", "Use `vouches`, `inactive`, `schema`. Full wipe: `-dbwipe CONFIRM`."),
            delete_after=DELAY_ERROR,
        )


    @bot.command(name="dbwipe")
    @owner_only()
    async def dbwipe(ctx, target: str = None, confirm: str = None):
        """
        Wipe DB data by block (owner only).
          -dbwipe                    → help
          -dbwipe inactive CONFIRM
          -dbwipe vouches CONFIRM
          -dbwipe warns CONFIRM
          -dbwipe strikes CONFIRM
          -dbwipe demotes CONFIRM
          -dbwipe ratings CONFIRM
          -dbwipe rests CONFIRM
          -dbwipe raid CONFIRM
          -dbwipe all CONFIRM
        """
        if not await guard_command(ctx, "destructive"):
            return
        await delete_command(ctx)

        groups = list(WIPE_GROUPS.keys()) + ["all"]
        help_lines = "\n".join(f"  -dbwipe {g} CONFIRM" for g in groups)

        if not target:
            return await ctx.send(
                embed=_info_embed(
                    "Command Guide: `-dbwipe`",
                    "Owner-only. Deletes **rows** (schema stays).\n"
                    "You must type **CONFIRM** as the second argument.\n\n"
                    f"```\n{help_lines}\n```"
                ),
                delete_after=DELAY_HELP,
            )

        key = target.strip().lower()
        aliases = {
            "na": "inactive",
            "vacation": "inactive",
            "vac": "inactive",
            "vouch": "vouches",
            "warn": "warns",
            "strike": "strikes",
            "demote": "demotes",
            "rating": "ratings",
            "rest": "rests",
            "backups": "raid",
            "raidbackup": "raid",
            "full": "all",
            "everything": "all",
            "wipe": "all",
        }
        key = aliases.get(key, key)

        if key not in WIPE_GROUPS and key != "all":
            return await ctx.send(
                embed=_error_embed("Unknown target", (
                    f"Unknown `{target}`.\n\n"
                    f"Valid: `{', '.join(groups)}`"
                )),
                delete_after=DELAY_ERROR,
            )

        if (confirm or "").strip() != "CONFIRM":
            return await ctx.send(
                embed=_warning_embed("Confirmation required", (
                    f"This will delete **all rows** for `{key}`.\n\n"
                    f"Run exactly:\n```\n-dbwipe {key} CONFIRM\n```"
                )),
                delete_after=DELAY_HELP,
            )

        status = await ctx.send(f"🗑️ Wiping **{key}**…")
        try:
            cleared = await wipe_group(key)
            await security_log(
                bot,
                "DB WIPE",
                f"By {ctx.author} (`{ctx.author.id}`). Target={key}. Tables: {', '.join(cleared)}",
            )
            await status.edit(
                content=None,
                embed=_success_embed(
                    "✅ Wipe complete",
                    (
                        f"**Target:** `{key}`\n"
                        f"**Cleared tables:** `{', '.join(cleared) if cleared else 'none'}`\n\n"
                        "Schema kept."
                    ),
                ),
            )
        except Exception as e:
            await status.edit(
                content=None,
                embed=_error_embed("Wipe failed", f"```{e}```"),
            )