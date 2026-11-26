"""Staff profile command: -info [@user]

Shows active vouch / inactive status and a dropdown:
  • Change days   — subtract days from next vouch (like -rmdays)
  • Change supervisor
  • Promote hint  — points to -vouch for next rank
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Optional

import discord
from discord.ext import commands

from database import (
    get_last_active_vouch,
    update_vouch_next_timestamp,
    update_vouch_supervisor,
    is_user_inactive,
    add_vouch_day_credit,
    get_vouch_by_id,
)
from utils.cleanup import delete_command, DELAY_ERROR, DELAY_CONFIRM
from utils.staff_roles import is_staff_member, is_high_staff_member
from utils.antinuke import guard_command
from commands.vouch import format_vouch_message
from utils.staff_roles import display_to_role_key, PROMOTION_RULES, format_duration_text

try:
    from config import OWNER_ID, OVERSEER_ROLE_ID
except Exception:
    OWNER_ID = 0
    OVERSEER_ROLE_ID = 0


# ─── Embed Helper Functions ────────────────────────────────────────────────

def _error_embed(title: str, description: str = "") -> discord.Embed:
    """Standard error embed."""
    return discord.Embed(
        title=f"❌ {title}",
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


def _info_embed(title: str, description: str = "") -> discord.Embed:
    """Standard info embed."""
    return discord.Embed(
        title=f"ℹ️ {title}",
        description=description,
        color=discord.Color.blurple(),
        timestamp=discord.utils.utcnow(),
    )


def _staff_embed(title: str, description: str = "", color: discord.Color = None) -> discord.Embed:
    """Standard staff profile embed."""
    if color is None:
        color = discord.Color.blurple()
    return discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except Exception:
        return default


def _can_manage(author: Optional[discord.Member]) -> bool:
    if not author:
        return False
    if OWNER_ID and author.id == OWNER_ID:
        return True
    try:
        return is_high_staff_member(author) or is_staff_member(author)
    except Exception:
        return False


def _fmt_ts(ts: Any) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%d.%m.%Y %H:%M")
    except Exception:
        return str(ts)


class DaysModal(discord.ui.Modal, title="Change days"):
    days = discord.ui.TextInput(
        label="Days to remove from wait",
        placeholder="e.g. 3",
        required=True,
        max_length=4,
    )

    def __init__(self, target_id: int, vouch_ref: str, author_id: int):
        super().__init__()
        self.target_id = target_id
        self.vouch_ref = vouch_ref
        self.author_id = author_id

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("Not your menu.", ephemeral=True)
        raw = str(self.days.value).strip()
        if not raw.isdigit() or int(raw) < 1:
            return await interaction.response.send_message("Enter a positive number of days.", ephemeral=True)
        days = int(raw)
        row = await get_last_active_vouch(self.target_id)
        if not row:
            return await interaction.response.send_message("No active vouch.", ephemeral=True)
        next_ts = _row_get(row, "next_vouch_timestamp")
        days_removed_prev = int(_row_get(row, "days_removed") or 0)
        code = _row_get(row, "vouch_code") or _row_get(row, "id")
        message_id = _row_get(row, "message_id")
        channel_id = _row_get(row, "channel_id")
        role_name = _row_get(row, "role_name")
        supervisor_id = _row_get(row, "supervisor_id")
        lang = _row_get(row, "lang") or "—"
        if not next_ts:
            return await interaction.response.send_message("Vouch has no next-vouch date.", ephemeral=True)
        now_ts = int(time.time())
        projected = int(next_ts) - days * 86400
        if projected >= now_ts:
            new_next = projected
            applied = days
            overflow = 0
        else:
            new_next = now_ts
            overflow = max(0, int((now_ts - projected) // 86400))
            applied = max(0, days - overflow)
        await update_vouch_next_timestamp(str(code), new_next, days_removed_add=applied)
        if overflow > 0:
            await add_vouch_day_credit(self.target_id, overflow)

        # Update vouch message in channel if exists
        edited = False
        if message_id and channel_id:
            try:
                ch = interaction.guild.get_channel(int(channel_id))
                if ch is None:
                    ch = await interaction.guild.fetch_channel(int(channel_id))
                if ch:
                    msg = await ch.fetch_message(int(message_id))
                    member = interaction.guild.get_member(self.target_id)
                    mention = member.mention if member else f"<@{self.target_id}>"
                    sup = interaction.guild.get_member(int(supervisor_id)) if supervisor_id else None
                    sup_m = sup.mention if sup else (f"<@{supervisor_id}>" if supervisor_id else "—")
                    key = display_to_role_key(role_name)
                    rule = PROMOTION_RULES.get(key) if key else None
                    if rule:
                        dur = format_duration_text(rule["months"], rule["days"], rule.get("seconds", 0))
                    else:
                        dur = "X"
                    next_text = datetime.fromtimestamp(int(new_next)).strftime("%d.%m.%Y %H:%M:%S")
                    total_removed = int(days_removed_prev) + applied
                    new_content = format_vouch_message(
                        mention, role_name, lang, dur, next_text, sup_m, code,
                        days_removed=total_removed,
                    )
                    await msg.edit(content=new_content)
                    edited = True
            except Exception as e:
                print(f"⚠️ Could not edit vouch message {message_id}: {e}")

        await interaction.response.send_message(
            f"✅ Removed **{applied}d** from wait"
            + (f" (+{overflow}d credit for next vouch)" if overflow else "")
            + f".\nNext vouch: **{_fmt_ts(new_next)}**"
            + (f"\nMessage updated: {'yes' if edited else 'no'}",),
            ephemeral=True,
        )


class SupervisorModal(discord.ui.Modal, title="Change supervisor"):
    supervisor = discord.ui.TextInput(
        label="Supervisor (mention or ID)",
        placeholder="@user or 123456789012345678",
        required=True,
        max_length=40,
    )

    def __init__(self, target_id: int, author_id: int, guild: discord.Guild):
        super().__init__()
        self.target_id = target_id
        self.author_id = author_id
        self.guild = guild

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("Not your menu.", ephemeral=True)
        raw = str(self.supervisor.value).strip()
        digits = "".join(c for c in raw if c.isdigit())
        if not digits:
            return await interaction.response.send_message("Invalid user.", ephemeral=True)
        sid = int(digits)
        member = self.guild.get_member(sid) if self.guild else None
        # Overseer lock: if OVERSEER_ROLE_ID set and target has it, only Overseer may be supervisor
        row = await get_last_active_vouch(self.target_id)
        if not row:
            return await interaction.response.send_message("No active vouch.", ephemeral=True)
        if OVERSEER_ROLE_ID and member:
            # When setting supervisor for someone who should be under Overseer — allow any staff pick
            pass
        code = _row_get(row, "vouch_code") or _row_get(row, "id")
        message_id = _row_get(row, "message_id")
        channel_id = _row_get(row, "channel_id")
        role_name = _row_get(row, "role_name")
        next_ts = _row_get(row, "next_vouch_timestamp")
        days_removed = _row_get(row, "days_removed") or 0
        lang = _row_get(row, "lang") or "—"
        await update_vouch_supervisor(str(code), sid)

        # Update vouch message in channel if exists
        edited = False
        if message_id and channel_id and next_ts:
            try:
                ch = interaction.guild.get_channel(int(channel_id))
                if ch is None:
                    ch = await interaction.guild.fetch_channel(int(channel_id))
                if ch:
                    msg = await ch.fetch_message(int(message_id))
                    target_member = interaction.guild.get_member(self.target_id)
                    mention = target_member.mention if target_member else f"<@{self.target_id}>"
                    sup = interaction.guild.get_member(sid) if sid else None
                    sup_m = sup.mention if sup else f"<@{sid}>"
                    key = display_to_role_key(role_name)
                    rule = PROMOTION_RULES.get(key) if key else None
                    if rule:
                        dur = format_duration_text(rule["months"], rule["days"], rule.get("seconds", 0))
                    else:
                        dur = "X"
                    next_text = datetime.fromtimestamp(int(next_ts)).strftime("%d.%m.%Y %H:%M:%S")
                    new_content = format_vouch_message(
                        mention, role_name, lang, dur, next_text, sup_m, code,
                        days_removed=int(days_removed),
                    )
                    await msg.edit(content=new_content)
                    edited = True
            except Exception as e:
                print(f"⚠️ Could not edit vouch message {message_id}: {e}")

        mention = member.mention if member else f"<@{sid}>"
        await interaction.response.send_message(
            f"✅ Supervisor set to {mention} for vouch `{code}`."
            + (f"\nMessage updated: {'yes' if edited else 'no'}",),
            ephemeral=True,
        )


class InfoSelect(discord.ui.Select):
    def __init__(self, target: discord.Member, author_id: int, has_vouch: bool):
        self.target = target
        self.author_id = author_id
        options = [
            discord.SelectOption(
                label="Change days",
                value="days",
                description="Remove days from next-vouch wait",
                emoji="⏱️",
            ),
            discord.SelectOption(
                label="Change supervisor",
                value="supervisor",
                description="Assign a new supervisor",
                emoji="👤",
            ),
            discord.SelectOption(
                label="Promote",
                value="promote",
                description="How to promote (use -vouch)",
                emoji="⬆️",
            ),
        ]
        super().__init__(
            placeholder="Manage staff member…",
            min_values=1,
            max_values=1,
            options=options,
            disabled=not has_vouch,
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("Not your menu.", ephemeral=True)
        if not _can_manage(interaction.user if isinstance(interaction.user, discord.Member) else None):
            return await interaction.response.send_message("No permission.", ephemeral=True)
        choice = self.values[0]
        row = await get_last_active_vouch(self.target.id)
        if choice == "promote":
            return await interaction.response.send_message(
                f"To **promote** {self.target.mention}, use:\n"
                f"`-vouch @{self.target.display_name} <role> [@supervisor] ru|eng`\n"
                f"Example: `-vouch {self.target.mention} mod ru`",
                ephemeral=True,
            )
        if not row:
            return await interaction.response.send_message("No active vouch for this user.", ephemeral=True)
        code = str(_row_get(row, "vouch_code") or _row_get(row, "id"))
        if choice == "days":
            return await interaction.response.send_modal(DaysModal(self.target.id, code, self.author_id))
        if choice == "supervisor":
            guild = interaction.guild
            return await interaction.response.send_modal(
                SupervisorModal(self.target.id, self.author_id, guild)
            )


class InfoView(discord.ui.View):
    def __init__(self, target: discord.Member, author_id: int, has_vouch: bool):
        super().__init__(timeout=180)
        self.add_item(InfoSelect(target, author_id, has_vouch))


async def _build_info_embed(member: discord.Member) -> tuple[discord.Embed, bool]:
    row = await get_last_active_vouch(member.id)
    na = await is_user_inactive(member.id, "Non Active")
    vac = await is_user_inactive(member.id, "Vacation")

    # Determine status
    if na:
        status_color = discord.Color.red()
        status_emoji = "🔴"
        status_text = "Non Active"
        status_desc = "Staff member is on Non Active leave"
    elif vac:
        status_color = discord.Color.green()
        status_emoji = "🟢"
        status_text = "Vacation"
        status_desc = "Staff member is on Vacation"
    else:
        status_color = discord.Color.blue()
        status_emoji = "🟢"
        status_text = "Active"
        status_desc = "Staff member is active"

    top_roles = [r.mention for r in sorted(member.roles, key=lambda r: r.position, reverse=True) if r.name != "@everyone"][:8]

    embed = _staff_embed(
        f"👮 Staff Profile — {member.display_name}",
        color=status_color,
    )
    embed.set_thumbnail(url=member.display_avatar.url)

    # SECTION 1 — BASIC INFO
    joined_str = _fmt_ts(member.joined_at.timestamp()) if member.joined_at else "Unknown"
    embed.add_field(
        name="📋 Basic Information",
        value=(
            f"> **User:** {member.mention} (`{member.id}`)\n"
            f"> **Joined Server:** {joined_str}\n"
            f"> **Status:** {status_emoji} **{status_text}** — *{status_desc}*"
        ),
        inline=False,
    )

    # SECTION 2 — ROLES
    if top_roles:
        roles_display = "\n".join(f"> • {r}" for r in top_roles)
    else:
        roles_display = "> _No roles_"
    embed.add_field(
        name="🎭 Discord Roles",
        value=roles_display,
        inline=False,
    )

    # SECTION 3 — ACTIVE VOUCH
    has_vouch = bool(row)
    if row:
        code = _row_get(row, "vouch_code") or _row_get(row, "id")
        role_name = _row_get(row, "role_name") or "—"
        sid = _row_get(row, "supervisor_id")
        next_ts = _row_get(row, "next_vouch_timestamp")
        days_removed = _row_get(row, "days_removed") or 0
        lang = _row_get(row, "lang") or "—"
        ts = _row_get(row, "timestamp")

        # Progress & time
        progress_bar = ""
        time_remaining = ""
        progress_pct = 0
        if next_ts and ts:
            now = int(time.time())
            current_remaining = max(1, int(next_ts) - int(ts))
            days_removed_sec = int(days_removed) * 86400
            original_duration = current_remaining + days_removed_sec
            elapsed = max(0, now - int(ts))
            progress_pct = min(1.0, max(0.0, (elapsed + days_removed_sec) / original_duration))
            filled = int(progress_pct * 12)
            progress_bar = "━" * filled + "┄" * (12 - filled)
            if int(next_ts) > now:
                rem = int(next_ts) - now
                days = rem // 86400
                hours = (rem % 86400) // 3600
                mins = (rem % 3600) // 60
                parts = []
                if days: parts.append(f"{days}d")
                if hours: parts.append(f"{hours}h")
                if mins: parts.append(f"{mins}m")
                time_remaining = f"{' '.join(parts) if parts else '< 1m'}"
            else:
                time_remaining = "⚠️ **Overdue**"

        # Duration text from promotion rules
        duration_text = "—"
        key = display_to_role_key(role_name)
        rule = PROMOTION_RULES.get(key) if key else None
        if rule:
            duration_text = format_duration_text(rule["months"], rule["days"], rule.get("seconds", 0))

        # Supervisor mention
        sup_mention = f"<@{sid}>" if sid else "—"

        vouch_lines = [
            f"> **Vouch Code:** `{code}`",
            f"> **Target Role:** `{role_name}`",
            f"> **Language:** `{lang}`",
            f"> **Supervisor:** {sup_mention}",
            f"> **Full Duration:** {duration_text}",
        ]

        if next_ts:
            vouch_lines.append(f"> **Next Vouch:** {_fmt_ts(next_ts)}  •  **Time Left:** {time_remaining}")

        if days_removed:
            vouch_lines.append(f"> **Days Removed:** {days_removed}")

        if progress_bar:
            vouch_lines.append(f"> **Progress:** `{progress_bar}`  `{int(progress_pct * 100)}%`")

        embed.add_field(
            name="📜 Active Vouch",
            value="\n".join(vouch_lines),
            inline=False,
        )
    else:
        embed.add_field(
            name="📜 Active Vouch",
            value=(
                "> _No active vouch_\n"
                "> Use **`-vouch @user <role> [@supervisor] ru|eng`** to create one."
            ),
            inline=False,
        )

    embed.set_footer(text="BRSQ Multitool • Use the menu below to manage this staff member")
    return embed, has_vouch


def setup(bot: commands.Bot):
    @bot.command(name="info")
    async def info_cmd(ctx: commands.Context, member: discord.Member = None):
        """-info [@user] — staff card + manage menu (days / supervisor / promote)."""
        if not await guard_command(ctx, "info"):
            return
        target = member or (ctx.author if isinstance(ctx.author, discord.Member) else None)
        if target is None:
            await delete_command(ctx)
            return await ctx.send(
                embed=_info_embed(
                    "Usage",
                    "`-info @user` or `-info` (yourself)"
                ),
                delete_after=DELAY_CONFIRM,
            )
        # Anyone can view own card; staff can view others
        if target.id != ctx.author.id and not _can_manage(ctx.author if isinstance(ctx.author, discord.Member) else None):
            await delete_command(ctx)
            return await ctx.send(
                embed=_error_embed("No Permission", "Only staff can view other members."),
                delete_after=DELAY_ERROR,
            )
        embed, has_vouch = await _build_info_embed(target)
        # Menu only for staff managers
        view = None
        if _can_manage(ctx.author if isinstance(ctx.author, discord.Member) else None):
            view = InfoView(target, ctx.author.id, has_vouch)
        await ctx.send(embed=embed, view=view)
        try:
            await delete_command(ctx)
        except Exception:
            pass
