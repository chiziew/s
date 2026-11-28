"""Staff profile command: -info [@user]

Shows active vouch / inactive status and an interactive action menu:
  • Change days   — subtract days from next vouch (like -rmdays)
  • Change supervisor
  • Promote       — shows available roles to vouch for with selection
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
    deactivate_vouches,
    add_demote,
    add_vouch,
    remove_all_strikes,
    remove_all_warns,
    pause_vouch_timers,
    set_vouch_message,
)
from utils.cleanup import delete_command, DELAY_ERROR, DELAY_CONFIRM
from utils.staff_roles import (
    is_staff_member,
    is_high_staff_member,
    get_highest_staff_key,
    role_rank,
    HIGH_STAFF_MIN_KEY,
    display_to_role_key,
    PROMOTION_RULES,
    format_duration_text,
    ROLE_DISPLAY_NAMES,
    ROLE_HIERARCHY,
    find_guild_role,
    compute_next_vouch,
    sync_auxiliary_roles,
    resolve_role_key,
    is_protected_from_demote,
)
from utils.antinuke import guard_command, assert_safe_member_action
from commands.vouch import format_vouch_message

try:
    from config import OWNER_ID, OVERSEER_ROLE_ID, DEMOTE_CHANNEL_ID, VOUCH_CHANNEL_ID
except Exception:
    OWNER_ID = 0
    OVERSEER_ROLE_ID = 0
    DEMOTE_CHANNEL_ID = 0
    VOUCH_CHANNEL_ID = 0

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


def _can_change_supervisor(author: Optional[discord.Member]) -> bool:
    """Only Extra Wing, Co-owners, Owners, Bot Owner can change supervisor via -vouch (same as -info)."""
    if not author:
        return False
    if OWNER_ID and author.id == OWNER_ID:
        return True
    try:
        from config import OWNER_ROLE_IDS, CO_OWNER_ROLE_IDS
        if any(r.id in (OWNER_ROLE_IDS or []) for r in author.roles):
            return True
        if any(r.id in (CO_OWNER_ROLE_IDS or []) for r in author.roles):
            return True
    except Exception:
        pass
    key = get_highest_staff_key(author)
    if key and role_rank(key) >= role_rank("extra wing"):
        return True
    return False


def _fmt_ts(ts: Any) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%d.%m.%Y %H:%M")
    except Exception:
        return str(ts)


# ─── Demote Helper Functions ────────────────────────────────────────────────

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


def can_demote(user: discord.Member) -> bool:
    return is_owner(user) or is_high_staff_member(user)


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


async def _full_demote(interaction: discord.Interaction, member: discord.Member, reason: str):
    """Perform full demote (remove all staff roles)."""
    from database import strip_all_staff_roles

    previous_role = get_highest_staff_key(member)
    removed = await strip_all_staff_roles(member, reason=f"Full demote by {interaction.user}: {reason}")
    await deactivate_vouches(member.id)
    await add_demote(
        user_id=member.id,
        username=str(member),
        demoted_by=interaction.user.id,
        reason=reason,
        from_role=ROLE_DISPLAY_NAMES.get(previous_role) if previous_role else None,
        to_role=None,
    )
    try:
        await remove_all_strikes(member.id)
        await remove_all_warns(member.id)
        from commands.strikes import sync_status_roles
        await sync_status_roles(interaction.guild, member, 0, 0)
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
    embed.add_field(name="By", value=interaction.user.mention, inline=True)
    embed.set_footer(text="BRSQ Multitool • Vouches deactivated • Warns/strikes cleared")

    channel = await _get_channel(interaction.client, DEMOTE_CHANNEL_ID) if DEMOTE_CHANNEL_ID else interaction.channel
    if channel:
        try:
            await channel.send(embed=embed)
            print(f"✅ Demote log sent to channel {channel.id} ({channel.name})")
        except discord.Forbidden:
            print(f"❌ Missing permissions to send in DEMOTE_CHANNEL_ID={DEMOTE_CHANNEL_ID}")
            await interaction.followup.send("⚠️ Нет прав писать в демоут-канал. Проверьте права бота.", ephemeral=True)
        except discord.HTTPException as e:
            print(f"❌ Failed to send demote log: {e}")
            await interaction.followup.send(f"⚠️ Ошибка отправки в демоут-канал: {e}", ephemeral=True)
        except Exception as e:
            print(f"❌ Unexpected error sending demote log: {e}")
    else:
        print(f"⚠️ DEMOTE_CHANNEL_ID={DEMOTE_CHANNEL_ID} not found, falling back to interaction.channel")
        await interaction.followup.send(embed=embed, ephemeral=True)


async def _partial_demote(interaction: discord.Interaction, member: discord.Member, target_key: str, reason: str):
    """Perform partial demote (demote to specific role)."""
    target_display = ROLE_DISPLAY_NAMES[target_key]
    current_key = get_highest_staff_key(member)

    if current_key is None:
        embed = _error_embed("No Staff Roles", f"{member.mention} has no recognized staff roles.")
        return await interaction.followup.send(embed=embed, ephemeral=True)

    current_rank = role_rank(current_key)
    target_rank = role_rank(target_key)

    if target_rank >= current_rank:
        embed = _error_embed("Invalid Demote Target", (
            f"Target role **{target_display}** is not lower than current highest "
            f"**{ROLE_DISPLAY_NAMES[current_key]}**.\n"
            f"Demote target must be a **lower** role."
        ))
        return await interaction.followup.send(embed=embed, ephemeral=True)

    to_remove = []
    for key in ROLE_HIERARCHY:
        if role_rank(key) > target_rank:
            role = find_guild_role(interaction.guild, key)
            if role and role in member.roles:
                to_remove.append(role)

    target_role = find_guild_role(interaction.guild, target_key)
    if target_role and target_role not in member.roles:
        try:
            await member.add_roles(target_role, reason=f"Partial demote by {interaction.user}: {reason}")
        except discord.Forbidden:
            await interaction.followup.send(embed=_warning_embed("Role Assignment Failed", f"Could not assign **{target_display}** (missing permissions)."), ephemeral=True)

    if to_remove:
        try:
            await member.remove_roles(*to_remove, reason=f"Partial demote by {interaction.user}: {reason}")
        except discord.Forbidden:
            await interaction.followup.send(embed=_warning_embed("Missing Permissions", "Could not remove some roles (missing permissions)."), ephemeral=True)

    await deactivate_vouches(member.id)
    await add_demote(
        user_id=member.id,
        username=str(member),
        demoted_by=interaction.user.id,
        reason=reason,
        from_role=ROLE_DISPLAY_NAMES.get(current_key),
        to_role=target_display,
    )

    duration_text, next_vouch_text, next_vouch_ts = compute_next_vouch(target_key)
    new_vouch_id = await add_vouch(
        user_id=member.id,
        role_name=target_display,
        vouched_by=interaction.user.id,
        supervisor_id=interaction.user.id,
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
    embed.add_field(name="By", value=interaction.user.mention, inline=True)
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

    channel = await _get_channel(interaction.client, DEMOTE_CHANNEL_ID) if DEMOTE_CHANNEL_ID else interaction.channel
    if channel:
        try:
            await channel.send(embed=embed)
            print(f"✅ Partial demote log sent to channel {channel.id} ({channel.name})")
        except discord.Forbidden:
            print(f"❌ Missing permissions to send in DEMOTE_CHANNEL_ID={DEMOTE_CHANNEL_ID}")
            await interaction.followup.send("⚠️ Нет прав писать в демоут-канал. Проверьте права бота.", ephemeral=True)
        except discord.HTTPException as e:
            print(f"❌ Failed to send partial demote log: {e}")
            await interaction.followup.send(f"⚠️ Ошибка отправки в демоут-канал: {e}", ephemeral=True)
        except Exception as e:
            print(f"❌ Unexpected error sending partial demote log: {e}")
    else:
        print(f"⚠️ DEMOTE_CHANNEL_ID={DEMOTE_CHANNEL_ID} not found, falling back to interaction.channel")
        await interaction.followup.send(embed=embed, ephemeral=True)

    vouch_msg = (
        f"> **Demoted** - {member.mention}\n"
        f"> **New Role** - {target_display}\n"
        f"> **Duration** - {duration_text}\n"
        f"> **Next Vouch** - {next_vouch_text}\n"
        f"> **Reason** - {reason}\n"
        f"> **By** - {interaction.user.mention}\n"
        f"> **Vouch ID** - `{new_vouch_id}`\n"
        f"> *Promotion countdown restarted after demote*"
    )
    vouch_ch = await _get_channel(interaction.client, VOUCH_CHANNEL_ID)
    if vouch_ch:
        sent = await vouch_ch.send(vouch_msg)
        if new_vouch_id and sent:
            await set_vouch_message(new_vouch_id, sent.id, sent.channel.id)


# ─── Demote Modals ────────────────────────────────────────────────────────

class FullDemoteReasonModal(discord.ui.Modal, title="Full Demote — Reason"):
    reason = discord.ui.TextInput(
        label="Причина полного снятия со стаффа",
        placeholder="Например: неактивность, нарушение правил, итд.",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=500,
    )

    def __init__(self, target: discord.Member, author_id: int):
        super().__init__()
        self.target = target
        self.author_id = author_id

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("Not your menu.", ephemeral=True)
        reason = str(self.reason.value).strip()
        if not reason:
            return await interaction.response.send_message("Reason is required.", ephemeral=True)

        # Check permissions
        if not can_demote(interaction.user if isinstance(interaction.user, discord.Member) else None):
            return await interaction.response.send_message("No permission.", ephemeral=True)

        # Check protection
        if is_protected_from_demote(self.target, interaction.guild) and not is_owner(interaction.user):
            return await interaction.response.send_message("Cannot demote protected member.", ephemeral=True)

        # Check hierarchy
        if not is_owner(interaction.user):
            author_key = get_highest_staff_key(interaction.user)
            target_key = get_highest_staff_key(self.target)
            if target_key is not None:
                if author_key is None or role_rank(author_key) <= role_rank(target_key):
                    return await interaction.response.send_message("Target rank is equal or higher than yours.", ephemeral=True)

        await interaction.response.defer()
        await _full_demote(interaction, self.target, reason)

        # Return to main view
        row = await get_last_active_vouch(self.target.id)
        has_vouch = bool(row)
        main_view = MainActionView(self.target, self.author_id, has_vouch, row)
        embed, _, _ = await _build_info_embed(self.target)
        await interaction.edit_original_response(embed=embed, view=main_view)


class PartialDemoteReasonModal(discord.ui.Modal, title="Demote to Role — Reason"):
    reason = discord.ui.TextInput(
        label="Причина понижения до выбранной роли",
        placeholder="Например: неактивность, нарушение правил, итд.",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=500,
    )

    def __init__(self, target: discord.Member, author_id: int, target_key: str):
        super().__init__()
        self.target = target
        self.author_id = author_id
        self.target_key = target_key

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("Not your menu.", ephemeral=True)
        reason = str(self.reason.value).strip()
        if not reason:
            return await interaction.response.send_message("Reason is required.", ephemeral=True)

        # Check permissions
        if not can_demote(interaction.user if isinstance(interaction.user, discord.Member) else None):
            return await interaction.response.send_message("No permission.", ephemeral=True)

        # Check protection
        if is_protected_from_demote(self.target, interaction.guild) and not is_owner(interaction.user):
            return await interaction.response.send_message("Cannot demote protected member.", ephemeral=True)

        # Check hierarchy
        if not is_owner(interaction.user):
            author_key = get_highest_staff_key(interaction.user)
            target_key = get_highest_staff_key(self.target)
            if target_key is not None:
                if author_key is None or role_rank(author_key) <= role_rank(target_key):
                    return await interaction.response.send_message("Target rank is equal or higher than yours.", ephemeral=True)

        await interaction.response.defer()
        await _partial_demote(interaction, self.target, self.target_key, reason)

        # Return to main view
        row = await get_last_active_vouch(self.target.id)
        has_vouch = bool(row)
        main_view = MainActionView(self.target, self.author_id, has_vouch, row)
        embed, _, _ = await _build_info_embed(self.target)
        await interaction.edit_original_response(embed=embed, view=main_view)


# ─── Demote Views ─────────────────────────────────────────────────────────

class DemoteTypeSelectView(discord.ui.View):
    """View for selecting demote type: Full Demote or Demote to role."""
    def __init__(self, target: discord.Member, author_id: int, has_vouch: bool, row: Optional[dict] = None):
        super().__init__(timeout=180)
        self.target = target
        self.author_id = author_id
        self.has_vouch = has_vouch
        self.row = row

        options = [
            discord.SelectOption(
                label="🔴 Full Demote",
                value="full_demote",
                description="Полностью снять со стаффа (все роли)",
            ),
            discord.SelectOption(
                label="🟠 Demote to Role",
                value="partial_demote",
                description="Понизить до определенной роли",
            ),
        ]
        self.add_item(DemoteTypeSelect(options, placeholder="Выберите тип демоута..."))
        self.add_item(BackButton("⬅️ Back", "back", discord.ButtonStyle.secondary))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Not your menu.", ephemeral=True)
            return False
        if not can_demote(interaction.user if isinstance(interaction.user, discord.Member) else None):
            await interaction.response.send_message("Only High Staff can demote.", ephemeral=True)
            return False
        return True


class DemoteTypeSelect(discord.ui.Select):
    def __init__(self, options, placeholder: str):
        super().__init__(placeholder=placeholder, min_values=1, max_values=1, options=options, custom_id="demote_type_select")

    async def callback(self, interaction: discord.Interaction):
        view: DemoteTypeSelectView = self.view
        target = view.target
        author_id = view.author_id
        has_vouch = view.has_vouch
        row = view.row
        action = self.values[0]

        if action == "full_demote":
            # Open modal for reason
            return await interaction.response.send_modal(FullDemoteReasonModal(target, author_id))

        elif action == "partial_demote":
            # Show role selection view
            current_key = get_highest_staff_key(target)
            if current_key is None:
                return await interaction.response.send_message("Target has no staff roles.", ephemeral=True)

            current_rank = role_rank(current_key)
            # Available roles: from trial moderator up to one below current
            available_roles = []
            for key in ROLE_HIERARCHY:
                r = role_rank(key)
                if r >= 0 and r < current_rank:  # trial moderator (rank 0) up to current-1
                    role = find_guild_role(interaction.guild, key)
                    if role:
                        available_roles.append((key, ROLE_DISPLAY_NAMES[key]))

            if not available_roles:
                return await interaction.response.send_message("No valid demote target roles available.", ephemeral=True)

            options = [
                discord.SelectOption(
                    label=display_name,
                    value=key,
                    description=f"Demote to {display_name}"
                )
                for key, display_name in available_roles[:25]
            ]

            demote_role_view = DemoteRoleSelectView(target, author_id, has_vouch, row, current_key)
            demote_role_view.add_item(DemoteRoleSelect(options, placeholder="Выберите роль для демоута..."))
            demote_role_view.add_item(BackButton("⬅️ Back", "back", discord.ButtonStyle.secondary))

            embed = _info_embed(
                f"⬇️ Demote {target.display_name} to Role",
                f"Current role: **{ROLE_DISPLAY_NAMES[current_key]}**\nSelect the role to demote to:"
            )
            embed.set_thumbnail(url=target.display_avatar.url)

            return await interaction.response.edit_message(embed=embed, view=demote_role_view)


class DemoteRoleSelectView(discord.ui.View):
    """View for selecting the target role for partial demote."""
    def __init__(self, target: discord.Member, author_id: int, has_vouch: bool, row: Optional[dict], current_key: str):
        super().__init__(timeout=180)
        self.target = target
        self.author_id = author_id
        self.has_vouch = has_vouch
        self.row = row
        self.current_key = current_key

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Not your menu.", ephemeral=True)
            return False
        if not can_demote(interaction.user if isinstance(interaction.user, discord.Member) else None):
            await interaction.response.send_message("Only High Staff can demote.", ephemeral=True)
            return False
        return True


class DemoteRoleSelect(discord.ui.Select):
    def __init__(self, options, placeholder: str):
        super().__init__(placeholder=placeholder, min_values=1, max_values=1, options=options, custom_id="demote_role_select")

    async def callback(self, interaction: discord.Interaction):
        view: DemoteRoleSelectView = self.view
        target = view.target
        author_id = view.author_id
        has_vouch = view.has_vouch
        row = view.row
        target_key = self.values[0]

        # Open modal for reason
        return await interaction.response.send_modal(PartialDemoteReasonModal(target, author_id, target_key))


# ─── Modals ────────────────────────────────────────────────────────────────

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


# ─── Views ────────────────────────────────────────────────────────────────

class MainActionView(discord.ui.View):
    """Main action menu with dropdown select menu always visible."""
    _view_type = "main_action"

    def __init__(self, target: discord.Member, author_id: int, has_vouch: bool, row: Optional[dict] = None):
        super().__init__(timeout=180)
        self.target = target
        self.author_id = author_id
        self.has_vouch = has_vouch
        self.row = row

        # Build options based on what's available
        options = []

        # Only add vouch-related options if there's an active vouch
        if has_vouch:
            options.extend([
                discord.SelectOption(
                    label="⏱️ Change Days",
                    value="days",
                    description="Subtract days from next vouch wait time",
                ),
                discord.SelectOption(
                    label="👤 Change Supervisor",
                    value="supervisor",
                    description="Change the vouch supervisor",
                ),
                discord.SelectOption(
                    label="⬆️ Promote",
                    value="promote",
                    description="Vouch for a higher role",
                ),
            ])
            if row:
                options.append(
                    discord.SelectOption(
                        label="📋 Vouch Details",
                        value="details",
                        description="View detailed vouch information",
                    )
                )

        # Add Demote option if author has demote permissions (High Staff)
        # We check if the author can demote - we'll do this in the view creation
        # For now, add it and let the interaction_check handle permissions
        options.append(
            discord.SelectOption(
                label="⬇️ Demote",
                value="demote",
                description="Demote staff member (Full Demote or Demote to Role)",
            )
        )

        self.add_item(ActionSelect(options, placeholder="Выберите действие..."))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Not your menu.", ephemeral=True)
            return False
        if not _can_manage(interaction.user if isinstance(interaction.user, discord.Member) else None):
            await interaction.response.send_message("No permission.", ephemeral=True)
            return False
        return True


class ActionSelect(discord.ui.Select):
    """Dropdown select menu for actions."""
    def __init__(self, options, placeholder: str):
        super().__init__(placeholder=placeholder, min_values=1, max_values=1, options=options, custom_id="action_select")

    async def callback(self, interaction: discord.Interaction):
        view: MainActionView = self.view
        target = view.target
        author_id = view.author_id
        row = view.row
        has_vouch = view.has_vouch
        action = self.values[0]

        if action == "days":
            if not row:
                return await interaction.response.send_message("No active vouch for this user.", ephemeral=True)
            code = str(_row_get(row, "vouch_code") or _row_get(row, "id"))
            return await interaction.response.send_modal(DaysModal(target.id, code, author_id))

        elif action == "supervisor":
            if not row:
                return await interaction.response.send_message("No active vouch for this user.", ephemeral=True)
            if not _can_change_supervisor(interaction.user if isinstance(interaction.user, discord.Member) else None):
                return await interaction.response.send_message("⛔ Only Extra Wing, Co-owners, Owners, or Bot Owner can change supervisor.", ephemeral=True)
            guild = interaction.guild
            return await interaction.response.send_modal(SupervisorModal(target.id, author_id, guild))

        elif action == "promote":
            if not row:
                return await interaction.response.send_message("No active vouch for this user.", ephemeral=True)
            current_role_name = _row_get(row, "role_name")
            current_role_key = display_to_role_key(current_role_name) if current_role_name else None
            guild = interaction.guild

            # Create promote view
            promote_view = PromoteView(target, author_id, current_role_key, guild, has_vouch, row)

            # Update the embed to show promotion info
            embed = _info_embed(
                f"⬆️ Promote {target.display_name}",
                f"Current role: **{current_role_name or 'None'}**\nSelect the role to vouch for:"
            )
            embed.set_thumbnail(url=target.display_avatar.url)

            return await interaction.response.edit_message(embed=embed, view=promote_view)

        elif action == "details":
            if not row:
                return await interaction.response.send_message("No active vouch for this user.", ephemeral=True)
            code = str(_row_get(row, "vouch_code") or _row_get(row, "id"))
            role_name = _row_get(row, "role_name") or "—"
            sid = _row_get(row, "supervisor_id")
            next_ts = _row_get(row, "next_vouch_timestamp")
            days_removed = _row_get(row, "days_removed") or 0
            lang = _row_get(row, "lang") or "—"
            ts = _row_get(row, "timestamp")
            vouched_by = _row_get(row, "vouched_by")

            sup_mention = f"<@{sid}>" if sid else "—"
            voucher_mention = f"<@{vouched_by}>" if vouched_by else "—"

            embed = _info_embed(
                f"📋 Vouch Details — {code}",
                f"**Role:** {role_name}\n**Language:** {lang}\n**Supervisor:** {sup_mention}\n**Vouched by:** {voucher_mention}"
            )
            embed.set_thumbnail(url=target.display_avatar.url)

            if next_ts:
                embed.add_field(name="Next Vouch", value=f"<t:{int(next_ts)}:F> (<t:{int(next_ts)}:R>)", inline=True)
            if ts:
                embed.add_field(name="Vouched At", value=f"<t:{int(ts)}:F>", inline=True)
            if days_removed:
                embed.add_field(name="Days Removed", value=str(days_removed), inline=True)

            # Add back button
            back_view = discord.ui.View(timeout=180)
            back_view._view_type = "details"
            back_view.add_item(BackButton("⬅️ Back", "back", discord.ButtonStyle.secondary))

            # Store the original view data to restore
            back_view.target = target
            back_view.author_id = author_id
            back_view.has_vouch = view.has_vouch
            back_view.row = row

            return await interaction.response.edit_message(embed=embed, view=back_view)

        elif action == "demote":
            # Check if user has demote permissions
            if not can_demote(interaction.user if isinstance(interaction.user, discord.Member) else None):
                return await interaction.response.send_message("⛔ Only High Staff can demote.", ephemeral=True)

            # Show demote type selection view
            demote_type_view = DemoteTypeSelectView(target, author_id, has_vouch, row)
            embed = _info_embed(
                f"⬇️ Demote {target.display_name}",
                f"Select the type of demote:"
            )
            embed.set_thumbnail(url=target.display_avatar.url)

            return await interaction.response.edit_message(embed=embed, view=demote_type_view)


class PromoteView(discord.ui.View):
    """View for selecting role to promote to."""
    _view_type = "promote"

    def __init__(self, target: discord.Member, author_id: int, current_role_key: Optional[str], guild: discord.Guild, has_vouch: bool = False, row: Optional[dict] = None):
        super().__init__(timeout=180)
        self.target = target
        self.author_id = author_id
        self.current_role_key = current_role_key
        self.guild = guild
        self.has_vouch = has_vouch
        self.row = row

        # Get available roles that can be vouched for (higher than current)
        current_rank = role_rank(current_role_key) if current_role_key else -1
        available_roles = []
        for key in ROLE_HIERARCHY:
            if role_rank(key) > current_rank:
                # Check if the role exists in the guild
                from utils.staff_roles import find_guild_role
                role = find_guild_role(guild, key)
                if role:
                    available_roles.append((key, ROLE_DISPLAY_NAMES[key]))

        if available_roles:
            options = [
                discord.SelectOption(
                    label=display_name,
                    value=key,
                    description=f"Vouch for {display_name}"
                )
                for key, display_name in available_roles[:25]  # Discord limit
            ]
            self.add_item(RoleSelect(options, placeholder="Select role to vouch for..."))
        else:
            # No roles available to promote to
            self.add_item(discord.ui.Button(label="No roles available", style=discord.ButtonStyle.secondary, disabled=True))

        self.add_item(BackButton("⬅️ Back", "back", discord.ButtonStyle.secondary))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Not your menu.", ephemeral=True)
            return False
        if not _can_manage(interaction.user if isinstance(interaction.user, discord.Member) else None):
            await interaction.response.send_message("No permission.", ephemeral=True)
            return False
        return True


class RoleSelect(discord.ui.Select):
    def __init__(self, options, placeholder: str):
        super().__init__(placeholder=placeholder, min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        view: PromoteView = self.view
        selected_role_key = self.values[0]
        selected_role_name = ROLE_DISPLAY_NAMES.get(selected_role_key, selected_role_key)
        target = view.target
        author_id = view.author_id
        guild = view.guild

        # Show confirmation with instructions
        embed = _info_embed(
            f"⬆️ Promote {target.display_name} → {selected_role_name}",
            (
                f"Selected role: **{selected_role_name}**\n\n"
                f"To complete the promotion, use the `-vouch` command:\n"
                f"`-vouch {target.mention} {selected_role_key} [@supervisor] ru|eng`\n\n"
                f"**Example:**\n"
                f"`-vouch {target.mention} {selected_role_key} ru`\n\n"
                f"**Note:** You can only vouch up to your own rank. "
                f"Language (ru/eng) is required below Head Administrator."
            )
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        # Add back button
        back_view = discord.ui.View(timeout=180)
        back_view._view_type = "promote_confirm"
        back_view.add_item(BackButton("⬅️ Back", "back", discord.ButtonStyle.secondary))

        # Store data for back button
        back_view.target = target
        back_view.author_id = author_id
        back_view.has_vouch = view.has_vouch
        back_view.row = view.row
        back_view.current_role_key = view.current_role_key
        back_view.guild = guild

        await interaction.response.edit_message(embed=embed, view=back_view)


class BackButton(discord.ui.Button):
    def __init__(self, label: str, action: str, style: discord.ButtonStyle):
        super().__init__(label=label, style=style, custom_id=f"back_{action}")
        self.action = action

    async def callback(self, interaction: discord.Interaction):
        view = self.view
        target = getattr(view, 'target', None)
        author_id = getattr(view, 'author_id', None)
        has_vouch = getattr(view, 'has_vouch', False)
        row = getattr(view, 'row', None)

        if not target or not author_id:
            return await interaction.response.send_message("Session expired.", ephemeral=True)

        # All sub-views go back to MainActionView
        main_view = MainActionView(target, author_id, has_vouch, row)
        embed, _ = await _build_info_embed(target)
        try:
            await interaction.response.edit_message(embed=embed, view=main_view)
        except discord.InteractionResponded:
            await interaction.edit_original_response(embed=embed, view=main_view)


async def _build_info_embed(member: discord.Member) -> tuple[discord.Embed, bool, Optional[dict]]:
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

    embed.set_footer(text="BRSQ Multitool • Use the buttons below to manage this staff member")
    return embed, has_vouch, row


async def _build_info_embed_with_vouch(member: discord.Member, vouch_row: dict) -> tuple[discord.Embed, bool, dict]:
    """Build info embed for a member using a specific vouch row (e.g., when looking up by vouch ID)."""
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

    # SECTION 3 — ACTIVE VOUCH (from the specific vouch row)
    row = vouch_row
    has_vouch = True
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

    # Check if supervisor is missing (left server)
    if sid:
        sup_member = member.guild.get_member(int(sid))
        if sup_member is None:
            vouch_lines.append(f"> ⚠️ **Supervisor left server!** (ID: {sid})")

    embed.add_field(
        name="📜 Active Vouch",
        value="\n".join(vouch_lines),
        inline=False,
    )

    embed.set_footer(text="BRSQ Multitool • Use the buttons below to manage this staff member")
    return embed, has_vouch, row


def setup(bot: commands.Bot):
    @bot.command(name="info")
    async def info_cmd(ctx: commands.Context, *, arg: str = None):
        """-info [@user|vouch_id] — staff card + manage menu (days / supervisor / promote / demote).

        Can also look up by vouch ID: `-info V_20241127_abc123`
        """
        try:
            if not await guard_command(ctx, "info"):
                return

            target = None
            row = None

            if arg is None:
                # No argument - show own info
                target = ctx.author if isinstance(ctx.author, discord.Member) else None
            else:
                arg = arg.strip()

                # Check if it's a vouch code (V_YYYYMMDD_hash) — definite vouch ID
                is_vouch_code = arg.startswith("V_")

                # Check if it's a numeric ID
                is_numeric = arg.isdigit()

                # Determine if numeric ID is vouch ID (internal sequential) or user ID (Discord snowflake):
                # - vouch internal IDs are small sequential numbers (typically < 100000, so ≤10 chars)
                # - Discord user IDs are 17-19 digit snowflakes (>10 chars)
                # - Vouch codes are alphanumeric: V_YYYYMMDD_hash (e.g., V_20261127_f9999bb)
                is_vouch_id = is_vouch_code or (is_numeric and len(arg) <= 10)
                is_user_id = is_numeric and len(arg) > 10

                if is_vouch_id:
                    # Look up vouch by ID (vouch code V_... or internal numeric ID)
                    # Convert numeric vouch IDs to int for database lookup
                    vouch_lookup = arg
                    if arg.isdigit():
                        try:
                            vouch_lookup = int(arg)
                        except ValueError:
                            pass
                    vouch_row = await get_vouch_by_id(vouch_lookup)
                    if vouch_row is None:
                        await delete_command(ctx)
                        return await ctx.send(
                            embed=_error_embed("Vouch Not Found", f"No vouch found with ID: `{arg}`"),
                            delete_after=DELAY_ERROR,
                        )
                    row = vouch_row
                    target_id = _row_get(row, "user_id")
                    if not target_id:
                        await delete_command(ctx)
                        return await ctx.send(
                            embed=_error_embed("Invalid Vouch", "Vouch has no associated user."),
                            delete_after=DELAY_ERROR,
                        )
                    target = ctx.guild.get_member(int(target_id))
                    if target is None:
                        try:
                            target = await ctx.guild.fetch_member(int(target_id))
                        except Exception:
                            target = None
                    if target is None:
                        await delete_command(ctx)
                        return await ctx.send(
                            embed=_error_embed("Member Not Found", f"Member with ID {target_id} not in this server."),
                            delete_after=DELAY_ERROR,
                        )
                elif is_user_id:
                    # Numeric user ID (snowflake)
                    target = ctx.guild.get_member(int(arg))
                    if target is None:
                        try:
                            target = await ctx.guild.fetch_member(int(arg))
                        except Exception:
                            target = None
                    if target is None:
                        await delete_command(ctx)
                        return await ctx.send(
                            embed=_error_embed("Member Not Found", f"Member with ID {arg} not in this server."),
                            delete_after=DELAY_ERROR,
                        )
                else:
                    # Try to parse as member mention (<@123> or <@!123>)
                    member_id_str = arg.strip("<@!>")
                    if member_id_str.isdigit():
                        member_id = int(member_id_str)
                        target = ctx.guild.get_member(member_id)
                        if target is None:
                            try:
                                target = await ctx.guild.fetch_member(member_id)
                            except Exception:
                                target = None
                    else:
                        # Not a valid ID/mention/vouch code
                        await delete_command(ctx)
                        return await ctx.send(
                            embed=_error_embed("Invalid Argument", "Usage: `-info @user` or `-info V_20241127_abc123` or `-info 123456789012345678`"),
                            delete_after=DELAY_ERROR,
                        )

                    if target is None:
                        await delete_command(ctx)
                        return await ctx.send(
                            embed=_error_embed("Member Not Found", f"Could not find member: `{arg}`"),
                            delete_after=DELAY_ERROR,
                        )

            if target is None:
                await delete_command(ctx)
                return await ctx.send(
                    embed=_info_embed(
                        "Usage",
                        "`-info @user` or `-info` (yourself) or `-info V_20241127_abc123` (by vouch ID)"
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

            # If we looked up by vouch ID, we already have the row
            if row is not None:
                # Build embed from the specific vouch row
                embed, has_vouch, _ = await _build_info_embed_with_vouch(target, row)
            else:
                embed, has_vouch, row = await _build_info_embed(target)

            # Menu only for staff managers
            view = None
            if _can_manage(ctx.author if isinstance(ctx.author, discord.Member) else None):
                view = MainActionView(target, ctx.author.id, has_vouch, row)
            await ctx.send(embed=embed, view=view)
            try:
                await delete_command(ctx)
            except Exception:
                pass

        except Exception as e:
            print(f"❌ Error in info_cmd: {e}")
            try:
                await ctx.send(embed=_error_embed("Error", f"An error occurred: {e}"), delete_after=DELAY_ERROR)
            except Exception:
                pass