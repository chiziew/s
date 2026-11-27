import discord
from discord.ext import commands, tasks
from database import (
    add_inactive, remove_inactive_by_type, get_all_inactive,
    is_user_inactive, get_expired_inactive, remove_inactive_by_id,
    pause_vouch_timers, resume_vouch_timers,
)
from utils.webhook import update_nonactive_webhook, update_vacation_webhook
from config import (
    NON_ACTIVE_ROLE_ID, VACATION_ROLE_ID, STAFF_ROLES_IDS,
    NON_ACTIVE_ADMIN_ROLES, NON_ACTIVE_CHANNEL_ID, VACATION_CHANNEL_ID,
    HIGH_STAFF_ROLE_ID, OWNER_ID,
    VERIFIED_ROLE_ID, UNVERIFIED_ROLE_ID,
    RU_STAFF_ROLE_ID, ENG_STAFF_ROLE_ID,
    CO_OWNER_ROLE_IDS, OWNER_ROLE_IDS,
    LANG_RU_ROLE_ID, LANG_ENG_ROLE_ID,
    LEFT_WING_ROLE_ID, RIGHT_WING_ROLE_ID, EXTRA_WING_ROLE_ID,
)
try:
    from config import RAID_BACKUP_RU_ROLE_ID, RAID_BACKUP_ENG_ROLE_ID
except Exception:
    RAID_BACKUP_RU_ROLE_ID = 0
    RAID_BACKUP_ENG_ROLE_ID = 0
from datetime import datetime, timedelta
from typing import Optional
from utils.cleanup import delete_command, DELAY_ERROR, DELAY_HELP, DELAY_CONFIRM, DELAY_LOG
import re
import os
import time
import asyncio
from utils.staff_roles import (
    is_staff_member, has_any_role_or_rank, is_high_staff_member,
    get_highest_staff_key, role_rank, find_guild_role, display_to_role_key,
    ROLE_HIERARCHY, ROLE_DISPLAY_NAMES,
)
from utils.antinuke import guard_command, assert_safe_member_action

# ─── Logging Functions ──────────────────────────────────────────────────────

def log_cmd_add(user: str, type: str, duration: str) -> None:
    print(f"📝 [{type}] {user} | duration: {duration}")

def log_cmd_remove(user: str, type: str) -> None:
    print(f"🗑️  [{type}] {user} (manual removal)")

def log_auto_remove(user: str, type: str) -> None:
    print(f"⏰ [{type}] {user} (auto-removed by timer)")

def log_webhook_update(type: str) -> None:
    print(f"🔄 Webhook updated: {type}")

def log_check_expired(count: int) -> None:
    if count > 0:
        print(f"🔍 Expired check: found {count}")
    else:
        print(f"🔍 Expired check: nothing found")

def log_startup(task: str) -> None:
    print(f"▶️  Timer started: {task}")

def log_access_denied(user: str, cmd: str, reason: str) -> None:
    print(f"🚫 {user} tried to use {cmd} ({reason})")

async def get_wing_members_mentions(guild: discord.Guild) -> str:
    """Get mentions of members who have Left Wing, Right Wing, or Extra Wing roles,
    excluding those with higher roles (Co-Owner, Owner, Developer)."""
    wing_role_ids = [LEFT_WING_ROLE_ID, RIGHT_WING_ROLE_ID, EXTRA_WING_ROLE_ID]
    wing_roles = [guild.get_role(rid) for rid in wing_role_ids if rid]
    wing_roles = [r for r in wing_roles if r is not None]

    if not wing_roles:
        return ""

    # Higher roles that should not be pinged even if they have wing roles
    # Hierarchy: trial moderator < moderator < head moderator < administrator < mentor <
    #            left wing < right wing < extra wing < co-owner < owner < developer
    higher_role_names = {"co-owner", "owner", "developer", "coowner", "co_owner"}

    # Also check for Owner/Co-Owner role IDs from config
    higher_role_ids = set()
    if OWNER_ROLE_IDS:
        higher_role_ids.update(OWNER_ROLE_IDS)
    if CO_OWNER_ROLE_IDS:
        higher_role_ids.update(CO_OWNER_ROLE_IDS)

    members = set()
    for role in wing_roles:
        for member in role.members:
            if member.bot:
                continue

            # Check if member has a higher role (by name or ID)
            member_role_names = {(r.name or "").strip().lower() for r in member.roles}
            member_role_ids = {r.id for r in member.roles}

            # Skip if has higher role by name
            if any(higher in member_role_names for higher in higher_role_names):
                continue

            # Skip if has higher role by ID (Owner/Co-Owner from config)
            if higher_role_ids and any(rid in member_role_ids for rid in higher_role_ids):
                continue

            members.add(member)

    if not members:
        return ""

    mentions = " ".join(m.mention for m in members)
    return mentions

# ─── Embed Helper Functions ────────────────────────────────────────────────

# Color palette for beautiful embeds
COLORS = {
    "na": discord.Color.from_rgb(231, 76, 60),      # Red - Non Active
    "na_light": discord.Color.from_rgb(255, 138, 128),
    "vac": discord.Color.from_rgb(46, 204, 113),     # Green - Vacation
    "vac_light": discord.Color.from_rgb(129, 230, 166),
    "pending": discord.Color.from_rgb(241, 196, 15), # Gold - Pending review
    "pending_light": discord.Color.from_rgb(255, 238, 88),
    "accepted": discord.Color.from_rgb(39, 174, 96),  # Emerald - Accepted
    "rejected": discord.Color.from_rgb(192, 57, 43),  # Dark red - Rejected
    "canceled": discord.Color.from_rgb(230, 126, 34), # Orange - Canceled
    "info": discord.Color.from_rgb(52, 152, 219),    # Blue - Info
    "dark": discord.Color.from_rgb(44, 62, 80),      # Dark gray
    "white": discord.Color.from_rgb(236, 240, 241),  # Light gray
}

def _error_embed(title: str, description: str = "") -> discord.Embed:
    embed = discord.Embed(
        title=f"❌  {title}",
        description=description,
        color=COLORS["rejected"],
        timestamp=discord.utils.utcnow()
    )
    embed.set_footer(text="BRSQ Multitool")
    return embed

def _warning_embed(title: str, description: str = "") -> discord.Embed:
    embed = discord.Embed(
        title=f"⚠️  {title}",
        description=description,
        color=COLORS["canceled"],
        timestamp=discord.utils.utcnow()
    )
    embed.set_footer(text="BRSQ Multitool")
    return embed

def _success_embed(title: str, description: str = "") -> discord.Embed:
    embed = discord.Embed(
        title=f"✅  {title}",
        description=description,
        color=COLORS["accepted"],
        timestamp=discord.utils.utcnow()
    )
    embed.set_footer(text="BRSQ Multitool")
    return embed

def _info_embed(title: str, description: str = "") -> discord.Embed:
    embed = discord.Embed(
        title=f"ℹ️  {title}",
        description=description,
        color=COLORS["info"],
        timestamp=discord.utils.utcnow()
    )
    embed.set_footer(text="BRSQ Multitool")
    return embed

def _inactive_embed(title: str, description: str = "", color: discord.Color = None, kind: str = None) -> discord.Embed:
    """Create a beautifully styled embed for inactive requests."""
    if color is None:
        if kind == "Non Active":
            color = COLORS["na"]
        elif kind == "Vacation":
            color = COLORS["vac"]
        else:
            color = COLORS["pending"]

    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow()
    )
    embed.set_footer(text="BRSQ Multitool  •  Inactivity System")
    return embed


def _build_styled_field(name: str, value: str, emoji: str = "", inline: bool = False) -> tuple:
    """Helper to create consistently styled field data."""
    return (f"{emoji} {name}".strip(), value, inline)

# ─── Permission Helpers ────────────────────────────────────────────────────

def is_owner(user: discord.Member) -> bool:
    return user.id == OWNER_ID

def has_high_staff(user: discord.Member) -> bool:
    return is_high_staff_member(user)

def can_approve_na(user: discord.Member) -> bool:
    """Any staff can approve NA (raid inactive)."""
    return is_staff_member(user) or is_owner(user) or has_high_staff(user)

def can_approve_vac(user: discord.Member) -> bool:
    """Left Wing+ including Co-owners, Owners, Bot Owner can approve Vacation (staff inactive)."""
    if is_owner(user):
        return True
    if has_high_staff(user):
        return True
    # Check for Co-owner role
    try:
        if CO_OWNER_ROLE_IDS and any(r.id in CO_OWNER_ROLE_IDS for r in user.roles):
            return True
    except Exception:
        pass
    # Check for Owner role
    try:
        if OWNER_ROLE_IDS and any(r.id in OWNER_ROLE_IDS for r in user.roles):
            return True
    except Exception:
        pass
    # Left Wing and above in hierarchy
    key = get_highest_staff_key(user)
    if key and role_rank(key) >= role_rank("left wing"):
        return True
    return False

def can_cancel_na(issuer: discord.Member, canceler: discord.Member) -> bool:
    """NA cancel: any staff higher than issuer."""
    if is_owner(canceler):
        return True
    if not is_staff_member(issuer) or not is_staff_member(canceler):
        return False
    issuer_key = get_highest_staff_key(issuer)
    canceler_key = get_highest_staff_key(canceler)
    if not issuer_key or not canceler_key:
        return False
    return role_rank(canceler_key) > role_rank(issuer_key)

def can_cancel_vac(issuer: discord.Member, canceler: discord.Member, supervisor_id: Optional[int]) -> bool:
    """Vacation cancel: supervisor OR higher staff OR same role (not owners/co-owners)."""
    if is_owner(canceler):
        return True
    # Supervisor can always cancel
    if supervisor_id and canceler.id == supervisor_id:
        return True
    # Higher staff can cancel
    issuer_key = get_highest_staff_key(issuer)
    canceler_key = get_highest_staff_key(canceler)
    if issuer_key and canceler_key:
        if role_rank(canceler_key) > role_rank(issuer_key):
            return True
        # Same role can cancel (but not owners/co-owners)
        if role_rank(canceler_key) == role_rank(issuer_key):
            issuer_is_owner_co = False
            try:
                if CO_OWNER_ROLE_IDS and any(r.id in CO_OWNER_ROLE_IDS for r in issuer.roles):
                    issuer_is_owner_co = True
                if OWNER_ROLE_IDS and any(r.id in OWNER_ROLE_IDS for r in issuer.roles):
                    issuer_is_owner_co = True
            except Exception:
                pass
            if not issuer_is_owner_co:
                return True
    return False

def get_supervisor_for_user(guild: discord.Guild, user_id: int) -> Optional[discord.Member]:
    """Get supervisor from active vouch for staff member."""
    # This would need a database call to get the vouch supervisor
    # For now, we'll need to import get_last_active_vouch
    return None  # Will be resolved in the view

async def apply_na_verify_roles(member: Optional[discord.Member], going_inactive: bool, reason: str = "Non Active verify swap") -> None:
    if member is None or getattr(member, "guild", None) is None:
        return
    guild = member.guild
    verified = guild.get_role(VERIFIED_ROLE_ID) if VERIFIED_ROLE_ID else None
    unverified = guild.get_role(UNVERIFIED_ROLE_ID) if UNVERIFIED_ROLE_ID else None
    try:
        if going_inactive:
            to_remove = [verified] if verified and verified in member.roles else []
            to_add = [unverified] if unverified and unverified not in member.roles else []
        else:
            to_remove = [unverified] if unverified and unverified in member.roles else []
            to_add = [verified] if verified and verified not in member.roles else []
        if to_remove:
            await member.remove_roles(*to_remove, reason=reason)
        if to_add:
            await member.add_roles(*to_add, reason=reason)
    except Exception as e:
        print(f"⚠️ apply_na_verify_roles failed for {getattr(member, 'id', '?')}: {e}")

def resolve_member_lang(member: Optional[discord.Member]) -> str:
    """Returns 'ru' if member has RU role (LANG_RU_ROLE_ID) and not ENG role,
    otherwise 'eng' (default for ENG role, both roles, or neither)."""
    if member is None:
        return "eng"
    role_ids = {getattr(r, "id", 0) for r in getattr(member, "roles", []) or []}
    has_ru = LANG_RU_ROLE_ID in role_ids
    has_eng = LANG_ENG_ROLE_ID in role_ids
    if has_ru and not has_eng:
        return "ru"
    return "eng"

# ─── Localization ──────────────────────────────────────────────────────────

def inactive_texts(lang: str, kind: str) -> dict:
    is_na = kind == "Non Active"

    # Color-coded emojis per type
    type_emoji = "🔴" if is_na else "🟢"
    type_emoji_outline = "🔴" if is_na else "🟢"

    if lang == "ru":
        kind_ru = "Non Active (рейды)" if is_na else "Vacation (стафф)"
        kind_short = "Non Active" if is_na else "Vacation"
        return {
            "prompt_title": f"{type_emoji}  Заявка на {kind_ru}",
            "prompt_desc": (
                f"📋 **{kind_short} Request Form**\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"Нажмите кнопку ниже, чтобы открыть форму подачи заявки.\n"
                f"После заполнения заявка появится в этом же сообщении для рассмотрения."
            ),
            "btn_start": "📝  Открыть форму",
            "modal_title": f"📝  {kind_short} — Новая заявка",
            "label_reason": "📝  Причина",
            "label_days": "📅  Длительность (дни, только цифры)",
            "placeholder_days": "7",
            "bad_days": "⚠️  Укажите число дней от 1 до 365.",
            "no_channel": "❌  Канал для заявок не настроен. Обратитесь к администрации.",
            "sent_ok": f"✅  Ваша заявка на **{kind_short}** отправлена на рассмотрение.",
            "not_yours": "⛔  Эта кнопка не для вас.",
            "review_title": f"{type_emoji}  {kind_short} Request — НА РАССМОТРЕНИИ",
            "field_requester": "👤  Заявитель",
            "field_duration": "📅  Срок",
            "field_until": "🕐  До",
            "field_reason": "📝  Причина инактива",
            "field_role": "🎖️  Текущая должность",
            "field_supervisor": "👮  Куратор",
            "days_unit": "дн.",
            "btn_accept": "✅  Принять",
            "btn_reject": "❌  Отклонить",
            "btn_cancel": "🚫  Отменить",
            "staff_only": "⛔  Только стафф может рассматривать заявки.",
            "user_gone": "❌  Пользователь не на сервере.",
            "fail": "❌  Не удалось применить:",
            "accepted_title": f"✅  {kind_short} Request — **ПРИНЯТО**",
            "rejected_title": f"❌  {kind_short} Request — **ОТКЛОНЕНО**",
            "canceled_title": f"🚫  {kind_short} Request — **ОТМЕНЕНО**",
            "reviewed_by": "✍️  Рассмотрел(а)",
            "canceled_by": "🚫  Отменил(а)",
            "rejection_reason": "📝  Причина отклонения",
            "cancel_reason": "📝  Причина отмены",
            "accepted_ephemeral": "✅  Заявка принята.",
            "rejected_ephemeral": "❌  Заявка отклонена.",
            "canceled_ephemeral": "🚫  Инактив отменён.",
            "modal_reject_title": "❌  Причина отклонения",
            "modal_reject_label": "Напишите причину отклонения заявки...",
            "modal_cancel_title": "🚫  Причина отмены инактива",
            "modal_cancel_label": "Напишите причину отмены...",
            "no_permission_cancel": "⛔  У вас нет прав отменить этот инактив.",
            "supervisor_dm_title": f"📋  Ваш подопечный оформил {kind_short}",
            "supervisor_dm_desc": f"Стаффер под вашим кураторством подал заявку на **{kind_short}**.",
        }

    kind_en = "Non Active (raids)" if is_na else "Vacation (staff)"
    kind_short_en = "Non Active" if is_na else "Vacation"
    return {
        "prompt_title": f"{type_emoji}  {kind_en} Request",
        "prompt_desc": (
            f"📋  **{kind_short_en} Request Form**\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Press the button below to open the request form.\n"
            f"After submission, the request will appear in this message for review."
        ),
        "btn_start": "📝  Open Form",
        "modal_title": f"📝  {kind_short_en} — New Request",
        "label_reason": "📝  Reason",
        "label_days": "📅  Duration (days only)",
        "placeholder_days": "7",
        "bad_days": "⚠️  Enter a number of days from 1 to 365.",
        "no_channel": "❌  Request channel is not configured. Contact administration.",
        "sent_ok": f"✅  Your **{kind_short_en}** request was sent for review.",
        "not_yours": "⛔  This button is not for you.",
        "review_title": f"{type_emoji}  {kind_short_en} Request — UNDER REVIEW",
        "field_requester": "👤  Requester",
        "field_duration": "📅  Duration",
        "field_until": "🕐  Until",
        "field_reason": "📝  Inactive Reason",
        "field_role": "🎖️  Current Role",
        "field_supervisor": "👮  Supervisor",
        "days_unit": "day(s)",
        "btn_accept": "✅  Accept",
        "btn_reject": "❌  Reject",
        "btn_cancel": "🚫  Cancel",
        "staff_only": "⛔  Only staff can review this request.",
        "user_gone": "❌  User is not on the server.",
        "fail": "❌  Failed to apply:",
        "accepted_title": f"✅  {kind_short_en} Request — **ACCEPTED**",
        "rejected_title": f"❌  {kind_short_en} Request — **REJECTED**",
        "canceled_title": f"🚫  {kind_short_en} Request — **CANCELED**",
        "reviewed_by": "✍️  Reviewed by",
        "canceled_by": "🚫  Canceled by",
        "rejection_reason": "📝  Rejection Reason",
        "cancel_reason": "📝  Cancel Reason",
        "accepted_ephemeral": "✅  Request accepted.",
        "rejected_ephemeral": "❌  Request rejected.",
        "canceled_ephemeral": "🚫  Inactive canceled.",
        "modal_reject_title": "❌  Rejection Reason",
        "modal_reject_label": "Enter the reason for rejecting this request...",
        "modal_cancel_title": "🚫  Cancel Inactive Reason",
        "modal_cancel_label": "Enter the reason for canceling...",
        "no_permission_cancel": "⛔  You don't have permission to cancel this inactive.",
        "supervisor_dm_title": f"📋  Your supervised staff requested {kind_short_en}",
        "supervisor_dm_desc": f"A staff member under your supervision has submitted a **{kind_short_en}** request.",
    }

# ─── Modals ────────────────────────────────────────────────────────────────

class InactiveRequestModal(discord.ui.Modal):
    def __init__(self, kind: str, lang: str, original_message: discord.Message = None):
        t = inactive_texts(lang, kind)
        super().__init__(title=t["modal_title"][:45])
        self.kind = kind
        self.lang = lang
        self.t = t
        self.original_message = original_message
        self.reason_in = discord.ui.TextInput(
            label=t["label_reason"][:45],
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=500,
        )
        self.days_in = discord.ui.TextInput(
            label=t["label_days"][:45],
            placeholder=t["placeholder_days"],
            required=True,
            max_length=3,
        )
        self.add_item(self.reason_in)
        self.add_item(self.days_in)

    async def on_submit(self, interaction: discord.Interaction):
        t = self.t
        # Always use English for the live review embed
        t_en = inactive_texts("eng", self.kind)
        try:
            days = int(str(self.days_in.value).strip())
            if days <= 0 or days > 365:
                raise ValueError
        except Exception:
            return await interaction.response.send_message(t["bad_days"], ephemeral=True)
        reason = str(self.reason_in.value).strip() or "—"
        end_ts = int((datetime.now() + timedelta(days=days)).timestamp())

        # Determine colors based on type
        kind_color = COLORS["na"] if self.kind == "Non Active" else COLORS["vac"]
        kind_emoji = "🔴" if self.kind == "Non Active" else "🟢"
        kind_short = "Non Active" if self.kind == "Non Active" else "Vacation"

        # Build beautiful review embed (ALWAYS IN ENGLISH for the live channel)
        embed = _inactive_embed(
            t_en["review_title"],
            (
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"{interaction.user.mention}  **|**  {t_en['field_requester']}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━"
            ),
            color=COLORS["pending"],
            kind=self.kind
        )
        embed.set_thumbnail(url=interaction.user.display_avatar.url)

        # Main info fields - VERTICAL layout (not inline)
        embed.add_field(
            name=f"📅  {t_en['field_duration']}",
            value=f"**{days}** {t_en['days_unit']}",
            inline=False
        )
        embed.add_field(
            name=f"🕐  {t_en['field_until']}",
            value=f"<t:{end_ts}:F>\n<t:{end_ts}:R>",
            inline=False
        )

        # For Vacation, add role and supervisor
        if self.kind == "Vacation":
            member = interaction.user if isinstance(interaction.user, discord.Member) else None
            if member:
                top_role_key = get_highest_staff_key(member)
                role_display = ROLE_DISPLAY_NAMES.get(top_role_key, "Unknown") if top_role_key else "Unknown"
                embed.add_field(
                    name=f"🎖️  {t_en['field_role']}",
                    value=f"**{role_display}**",
                    inline=False
                )

                from database import get_last_active_vouch
                vouch = await get_last_active_vouch(member.id)
                if vouch:
                    supervisor_id = vouch.get("supervisor_id")
                    if supervisor_id:
                        sup = interaction.guild.get_member(int(supervisor_id))
                        sup_mention = sup.mention if sup else f"<@{supervisor_id}>"
                        embed.add_field(
                            name=f"👮  {t_en['field_supervisor']}",
                            value=sup_mention,
                            inline=False
                        )

        # Reason field (full width)
        embed.add_field(
            name=f"📝  {t_en['field_reason']}",
            value=f"> {reason}",
            inline=False
        )

        # Footer with metadata
        embed.set_footer(text=f"BRSQ Multitool  •  User ID: {interaction.user.id}  •  {kind_short} Request")

        # Review view uses the requester's lang for ephemeral messages to staff
        view = InactiveReviewView(self.kind, interaction.user.id, days, reason, end_ts, self.lang)

        # Update the original message (with "Fill Request" button) to become the review embed
        if self.original_message:
            try:
                # Ping wing members in the channel
                wing_mentions = await get_wing_members_mentions(interaction.guild)
                content = wing_mentions if wing_mentions else None
                await self.original_message.edit(content=content, embed=embed, view=view)
            except Exception as e:
                print(f"⚠️ Failed to edit original message: {e}")
                # Fallback: send new message
                channel_id = NON_ACTIVE_CHANNEL_ID if self.kind == "Non Active" else VACATION_CHANNEL_ID
                channel = interaction.client.get_channel(channel_id)
                if channel:
                    wing_mentions = await get_wing_members_mentions(interaction.guild)
                    await channel.send(content=wing_mentions or None, embed=embed, view=view)
        else:
            # Fallback: send to channel
            channel_id = NON_ACTIVE_CHANNEL_ID if self.kind == "Non Active" else VACATION_CHANNEL_ID
            channel = interaction.client.get_channel(channel_id)
            if channel:
                wing_mentions = await get_wing_members_mentions(interaction.guild)
                await channel.send(content=wing_mentions or None, embed=embed, view=view)

        await interaction.response.send_message(t["sent_ok"], ephemeral=True)


class RejectionReasonModal(discord.ui.Modal):
    def __init__(self, kind: str, lang: str, message: discord.Message, review_view: 'InactiveReviewView'):
        t = inactive_texts(lang, kind)
        super().__init__(title=t["modal_reject_title"][:45])
        self.kind = kind
        self.lang = lang
        self.t = t
        self.message = message
        self.review_view = review_view
        self.reason_in = discord.ui.TextInput(
            label=t["modal_reject_label"][:45],
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=500,
        )
        self.add_item(self.reason_in)

    async def on_submit(self, interaction: discord.Interaction):
        t = self.t
        # Live embed uses English
        t_en = inactive_texts("eng", self.kind)
        reject_reason = str(self.reason_in.value).strip() or "—"

        # Build beautiful rejected embed
        kind_short = "Non Active" if self.kind == "Non Active" else "Vacation"

        embed = _inactive_embed(
            t_en["rejected_title"],
            (
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━"
            ),
            color=COLORS["rejected"],
            kind=self.kind
        )

        # Preserve original request info if available
        original_reason = None
        if self.message.embeds:
            orig = self.message.embeds[0]
            # Copy thumbnail
            if orig.thumbnail:
                embed.set_thumbnail(url=orig.thumbnail.url)
            # Copy fields (duration, until, role, supervisor, original reason)
            for field in orig.fields:
                if field.name and any(x in field.name for x in ["📅", "🕐", "🎖️", "👮", "Duration", "Until", "Role", "Supervisor", "Reason"]):
                    embed.add_field(name=field.name, value=field.value, inline=False)  # Force vertical layout
                    # Capture original reason
                    if "Reason" in field.name or "Причина" in field.name:
                        original_reason = field.value

        # Add rejection info
        embed.add_field(
            name=f"✍️  {t_en['reviewed_by']}",
            value=interaction.user.mention,
            inline=False
        )
        embed.add_field(
            name=f"📝  {t_en['rejection_reason']}",
            value=f"> {reject_reason}",
            inline=False
        )

        embed.set_footer(text=f"BRSQ Multitool  •  {kind_short} Request Rejected")

        # Remove buttons completely (view=None) instead of disabling
        await self.message.edit(embed=embed, view=None)
        # Ephemeral response in user's language
        await interaction.response.send_message(t["rejected_ephemeral"], ephemeral=True)


class CancelReasonModal(discord.ui.Modal):
    def __init__(self, kind: str, lang: str, message: discord.Message, cancel_view: 'InactiveCancelView'):
        t = inactive_texts(lang, kind)
        super().__init__(title=t["modal_cancel_title"][:45])
        self.kind = kind
        self.lang = lang
        self.t = t
        self.message = message
        self.cancel_view = cancel_view
        self.reason_in = discord.ui.TextInput(
            label=t["modal_cancel_label"][:45],
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=500,
        )
        self.add_item(self.reason_in)

    async def on_submit(self, interaction: discord.Interaction):
        t = self.t
        # Live embed uses English
        t_en = inactive_texts("eng", self.kind)
        cancel_reason = str(self.reason_in.value).strip() or "—"

        # Build beautiful canceled embed
        kind_short = "Non Active" if self.kind == "Non Active" else "Vacation"

        embed = _inactive_embed(
            t_en["canceled_title"],
            (
                f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━"
            ),
            color=COLORS["canceled"],
            kind=self.kind
        )

        # Preserve original request info if available
        if self.message.embeds:
            orig = self.message.embeds[0]
            if orig.thumbnail:
                embed.set_thumbnail(url=orig.thumbnail.url)
            for field in orig.fields:
                if field.name and any(x in field.name for x in ["📅", "🕐", "🎖️", "👮", "Duration", "Until", "Role", "Supervisor", "Reason"]):
                    embed.add_field(name=field.name, value=field.value, inline=False)  # Force vertical layout

        # Add cancellation info
        embed.add_field(
            name=f"🚫  {t_en['canceled_by']}",
            value=interaction.user.mention,
            inline=False
        )
        embed.add_field(
            name=f"📝  {t_en['cancel_reason']}",
            value=f"> {cancel_reason}",
            inline=False
        )

        embed.set_footer(text=f"BRSQ Multitool  •  {kind_short} Request Canceled")

        # Remove buttons completely (view=None) instead of disabling
        await self.message.edit(embed=embed, view=None)
        # Ephemeral response in user's language
        await interaction.response.send_message(t["canceled_ephemeral"], ephemeral=True)

        # Notify supervisor if Vacation
        if self.kind == "Vacation":
            await self._notify_supervisor_cancel(interaction, cancel_reason)

        # Remove inactive from database
        user_id = self.cancel_view.user_id
        await remove_inactive_by_type(user_id, self.kind)
        if self.kind == "Vacation":
            await resume_vouch_timers(user_id)

        # Remove roles from member
        guild = interaction.guild
        if guild:
            member = guild.get_member(user_id)
            if member:
                role_id = NON_ACTIVE_ROLE_ID if self.kind == "Non Active" else VACATION_ROLE_ID
                role = guild.get_role(role_id)
                if role and role in member.roles:
                    try:
                        await member.remove_roles(role, reason=f"{self.kind} canceled by {interaction.user}: {cancel_reason}")
                    except Exception:
                        pass
                if self.kind == "Non Active":
                    await apply_na_verify_roles(member, False, reason=f"{self.kind} canceled by {interaction.user}")

        # Update webhooks
        try:
            if self.kind == "Non Active":
                await update_nonactive_webhook(interaction.client)
            else:
                await update_vacation_webhook(interaction.client)
        except Exception:
            pass

    async def _notify_supervisor_cancel(self, interaction: discord.Interaction, cancel_reason: str):
        """DM the supervisor about canceled Vacation. Uses supervisor's language."""
        from database import get_last_active_vouch
        vouch = await get_last_active_vouch(self.cancel_view.user_id)
        if vouch:
            supervisor_id = vouch.get("supervisor_id")
            if supervisor_id:
                supervisor = interaction.guild.get_member(int(supervisor_id))
                if supervisor:
                    # Use supervisor's language
                    sup_lang = resolve_member_lang(supervisor)
                    t = inactive_texts(sup_lang, self.kind)
                    kind_short = "Non Active" if self.kind == "Non Active" else "Vacation"

                    embed = _inactive_embed(
                        t["supervisor_dm_title"],
                        (
                            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                            f"🚫  **{kind_short} отменён**  /  **{kind_short} Canceled**\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━━"
                        ),
                        color=COLORS["canceled"],
                        kind=self.kind
                    )
                    embed.set_thumbnail(url=interaction.guild.get_member(self.cancel_view.user_id).display_avatar.url if interaction.guild.get_member(self.cancel_view.user_id) else None)
                    embed.add_field(name="👤  Staff", value=f"<@{self.cancel_view.user_id}> (`{self.cancel_view.user_id}`)", inline=False)
                    embed.add_field(name="🚫  Canceled by", value=interaction.user.mention, inline=False)
                    embed.add_field(name="📝  Cancel Reason", value=f"> {cancel_reason}", inline=False)
                    embed.set_footer(text=f"BRSQ Multitool  •  {kind_short} Canceled")
                    try:
                        await supervisor.send(embed=embed)
                    except Exception:
                        pass


# ─── Views ─────────────────────────────────────────────────────────────────

class InactiveStartView(discord.ui.View):
    """View with a button to start the inactive request. Updates the same message after modal."""
    def __init__(self, kind: str, author_id: int, lang: str):
        super().__init__(timeout=180)
        self.kind = kind
        self.author_id = author_id
        self.lang = lang
        self.message = None  # Will be set by _send_inactive_start_prompt
        t = inactive_texts(lang, kind)
        btn = discord.ui.Button(label=t["btn_start"], style=discord.ButtonStyle.primary)
        async def _cb(interaction: discord.Interaction):
            if interaction.user.id != self.author_id:
                await interaction.response.send_message(t["not_yours"], ephemeral=True)
                return
            # Pass the original message to the modal so it can be updated on submit
            await interaction.response.send_modal(InactiveRequestModal(self.kind, self.lang, self.message))
        btn.callback = _cb
        self.add_item(btn)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.author_id


class InactiveReviewView(discord.ui.View):
    """Live review embed with Accept/Reject buttons. Live embed is always English."""
    def __init__(self, kind: str, user_id: int, days: int, reason: str, end_ts: int, requester_lang: str = "eng"):
        super().__init__(timeout=None)
        self.kind = kind
        self.user_id = user_id
        self.days = days
        self.reason = reason
        self.end_ts = end_ts
        self.requester_lang = requester_lang
        # Live embed texts are always English
        self.t_en = inactive_texts("eng", kind)

        # Determine permission check based on kind
        if kind == "Non Active":
            self._can_review = lambda m: can_approve_na(m)
        else:
            self._can_review = lambda m: can_approve_vac(m)

        # Button labels in English (live embed)
        accept_btn = discord.ui.Button(label=self.t_en["btn_accept"], style=discord.ButtonStyle.success, custom_id="accept")
        reject_btn = discord.ui.Button(label=self.t_en["btn_reject"], style=discord.ButtonStyle.danger, custom_id="reject")

        async def on_accept(interaction: discord.Interaction):
            # Use staff member's language for ephemeral messages
            staff_lang = resolve_member_lang(interaction.user if isinstance(interaction.user, discord.Member) else None)
            t_staff = inactive_texts(staff_lang, self.kind)

            member = interaction.user if isinstance(interaction.user, discord.Member) else None
            if not member:
                if interaction.guild:
                    member = interaction.guild.get_member(interaction.user.id)
            if not member or not self._can_review(member):
                await interaction.response.send_message(t_staff["staff_only"], ephemeral=True)
                return

            guild = interaction.guild
            target = guild.get_member(self.user_id) if guild else None
            if not target:
                await interaction.response.send_message(t_staff["user_gone"], ephemeral=True)
                return

            try:
                role_id = NON_ACTIVE_ROLE_ID if self.kind == "Non Active" else VACATION_ROLE_ID
                role = guild.get_role(role_id)
                if role:
                    await target.add_roles(role, reason=f"{self.kind} request accepted by {interaction.user}")
                uname = target.display_name or target.name or str(target.id)
                await add_inactive(target.id, uname, self.kind, interaction.user.id, self.reason, self.end_ts)
                if self.kind == "Non Active":
                    await apply_na_verify_roles(target, True, reason="NA request accepted")
                elif self.kind == "Vacation":
                    await pause_vouch_timers(target.id)

                # DM supervisor for Vacation (use supervisor's language)
                if self.kind == "Vacation":
                    await self._notify_supervisor_accepted(interaction, target)

            except Exception as e:
                return await interaction.response.send_message(f"{t_staff['fail']} {e}", ephemeral=True)

            # Build beautiful accepted embed
            kind_short = "Non Active" if self.kind == "Non Active" else "Vacation"

            embed = _inactive_embed(
                self.t_en["accepted_title"],
                (
                    f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"✅  **Заявка принята**  /  **Request Accepted**\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━"
                ),
                color=COLORS["accepted"],
                kind=self.kind
            )

            # Preserve original request info if available - use vertical layout
            if interaction.message.embeds:
                orig = interaction.message.embeds[0]
                if orig.thumbnail:
                    embed.set_thumbnail(url=orig.thumbnail.url)
                for field in orig.fields:
                    if field.name and any(x in field.name for x in ["📅", "🕐", "🎖️", "👮", "Duration", "Until", "Role", "Supervisor", "Reason"]):
                        embed.add_field(name=field.name, value=field.value, inline=False)  # Force vertical layout

            # Add acceptance info
            embed.add_field(
                name=f"✍️  {self.t_en['reviewed_by']}",
                value=interaction.user.mention,
                inline=False
            )

            embed.set_footer(text=f"BRSQ Multitool  •  {kind_short} Request Accepted")

            # Replace with cancel view (live = English)
            cancel_view = InactiveCancelView(self.kind, self.user_id, interaction.user.id, self.days, self.reason, self.end_ts, "eng")

            # Use interaction.response.edit_message to avoid timeout
            await interaction.response.edit_message(embed=embed, view=cancel_view)
            # Use followup for ephemeral message
            await interaction.followup.send(t_staff["accepted_ephemeral"], ephemeral=True)

            try:
                if self.kind == "Non Active":
                    await update_nonactive_webhook(interaction.client)
                else:
                    await update_vacation_webhook(interaction.client)
            except Exception:
                pass

        async def on_reject(interaction: discord.Interaction):
            # Use staff member's language for ephemeral messages and modal
            staff_lang = resolve_member_lang(interaction.user if isinstance(interaction.user, discord.Member) else None)
            t_staff = inactive_texts(staff_lang, self.kind)

            member = interaction.user if isinstance(interaction.user, discord.Member) else None
            if not member:
                if interaction.guild:
                    member = interaction.guild.get_member(interaction.user.id)
            if not member or not self._can_review(member):
                await interaction.response.send_message(t_staff["staff_only"], ephemeral=True)
                return

            await interaction.response.send_modal(RejectionReasonModal(self.kind, staff_lang, interaction.message, self))

        accept_btn.callback = on_accept
        reject_btn.callback = on_reject
        self.add_item(accept_btn)
        self.add_item(reject_btn)

    async def _notify_supervisor_accepted(self, interaction: discord.Interaction, target: discord.Member):
        """DM the supervisor about accepted Vacation. Uses supervisor's language."""
        from database import get_last_active_vouch
        vouch = await get_last_active_vouch(target.id)
        if vouch:
            supervisor_id = vouch.get("supervisor_id")
            if supervisor_id:
                supervisor = interaction.guild.get_member(int(supervisor_id))
                if supervisor:
                    # Use supervisor's language
                    sup_lang = resolve_member_lang(supervisor)
                    t = inactive_texts(sup_lang, self.kind)
                    kind_short = "Non Active" if self.kind == "Non Active" else "Vacation"

                    embed = _inactive_embed(
                        t["supervisor_dm_title"],
                        (
                            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
                            f"✅  **{kind_short} принят**  /  **{kind_short} Accepted**\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━━"
                        ),
                        color=COLORS["accepted"],
                        kind=self.kind
                    )
                    embed.set_thumbnail(url=target.display_avatar.url)
                    embed.add_field(name="👤  Staff", value=target.mention, inline=False)
                    embed.add_field(name="📅  Duration", value=f"{self.days} {t['days_unit']}", inline=False)
                    embed.add_field(name="🕐  Until", value=f"<t:{self.end_ts}:F>", inline=False)
                    embed.add_field(name="📝  Reason", value=f"> {self.reason}", inline=False)
                    embed.add_field(name="✍️  Accepted by", value=interaction.user.mention, inline=False)
                    embed.set_footer(text=f"BRSQ Multitool  •  {kind_short} Notification")
                    try:
                        await supervisor.send(embed=embed)
                    except Exception:
                        pass


class InactiveCancelView(discord.ui.View):
    """View with Cancel button after inactive is approved. Live embed is always English."""
    def __init__(self, kind: str, user_id: int, issuer_id: int, days: int, reason: str, end_ts: int):
        super().__init__(timeout=None)
        self.kind = kind
        self.user_id = user_id
        self.issuer_id = issuer_id
        self.days = days
        self.reason = reason
        self.end_ts = end_ts
        # Live embed texts are always English
        self.t_en = inactive_texts("eng", kind)

        # Determine permission check based on kind
        if kind == "Non Active":
            self._can_cancel = lambda issuer, member: can_cancel_na(issuer, member) if issuer else False
        else:
            self._can_cancel = lambda issuer, member: can_cancel_vac(issuer, member, self._get_supervisor_id(interaction.guild)) if issuer else False

        # Button label in English (live embed)
        cancel_btn = discord.ui.Button(label=self.t_en["btn_cancel"], style=discord.ButtonStyle.secondary, custom_id="cancel")

        async def on_cancel(interaction: discord.Interaction):
            # Use canceler's language for ephemeral messages and modal
            canceler_lang = resolve_member_lang(interaction.user if isinstance(interaction.user, discord.Member) else None)
            t_canceler = inactive_texts(canceler_lang, self.kind)

            member = interaction.user if isinstance(interaction.user, discord.Member) else None
            if not member:
                if interaction.guild:
                    member = interaction.guild.get_member(interaction.user.id)
            if not member:
                await interaction.response.send_message("Not in a guild.", ephemeral=True)
                return

            # Check permissions
            issuer = interaction.guild.get_member(self.issuer_id)

            # Get supervisor from vouch for Vacation
            supervisor_id = None
            if self.kind == "Vacation":
                from database import get_last_active_vouch
                vouch = await get_last_active_vouch(self.user_id)
                if vouch:
                    supervisor_id = vouch.get("supervisor_id")

            can_cancel = False
            if self.kind == "Non Active":
                can_cancel = can_cancel_na(issuer, member) if issuer else False
            else:
                can_cancel = can_cancel_vac(issuer, member, supervisor_id) if issuer else False

            if not can_cancel:
                await interaction.response.send_message(t_canceler["no_permission_cancel"], ephemeral=True)
                return

            await interaction.response.send_modal(CancelReasonModal(self.kind, canceler_lang, interaction.message, self))

        cancel_btn.callback = on_cancel
        self.add_item(cancel_btn)

    async def _get_supervisor_id(self, guild: Optional[discord.Guild]) -> Optional[int]:
        if self.kind != "Vacation" or not guild:
            return None
        from database import get_last_active_vouch
        vouch = await get_last_active_vouch(self.user_id)
        if vouch:
            return vouch.get("supervisor_id")
        return None


# ─── Global State for Background Task ────────────────────────────────────────

check_expired_task = None

def start_inactivity_checker() -> None:
    """Start the expired inactivity checker background task."""
    global check_expired_task
    if check_expired_task and not check_expired_task.is_running():
        check_expired_task.start()


# ─── Command Setup ─────────────────────────────────────────────────────────

async def _send_inactive_start_prompt(ctx: commands.Context, kind: str) -> None:
    """Send live prompt embed in channel with Start button (updated in-place after modal)."""
    lang = resolve_member_lang(ctx.author)
    view = InactiveStartView(kind, ctx.author.id, lang)
    t = inactive_texts(lang, kind)
    embed = _inactive_embed(t["prompt_title"], t["prompt_desc"])
    # Send as live message in channel (not ephemeral, not DM)
    msg = await ctx.send(embed=embed, view=view)
    # Store reference for the view to update this message
    view.message = msg


def setup(bot: commands.Bot) -> None:
    global check_expired_task

    @tasks.loop(seconds=30)
    async def check_expired_inactive():
        expired = await get_expired_inactive()
        if expired:
            log_check_expired(len(expired))
            for user_data in expired:
                user_id = user_data[0]
                username = user_data[1]
                inactive_type = user_data[2]
                guild = bot.get_guild(int(os.getenv("GUILD_ID")))
                if guild:
                    member = guild.get_member(user_id)
                    if member:
                        role_id = NON_ACTIVE_ROLE_ID if inactive_type == "Non Active" else VACATION_ROLE_ID
                        role = guild.get_role(role_id)
                        if role and role in member.roles:
                            try:
                                await member.remove_roles(role, reason="Inactivity period ended")
                                log_auto_remove(member.name, inactive_type)
                            except:
                                pass
                        if inactive_type == "Non Active":
                            await apply_na_verify_roles(
                                member, going_inactive=False,
                                reason="Non Active expired — restore Verified",
                            )
                await remove_inactive_by_type(user_id, inactive_type)
                if inactive_type == "Vacation":
                    await resume_vouch_timers(user_id)
            await update_nonactive_webhook(bot)
            await update_vacation_webhook(bot)
            log_webhook_update("Non Active & Vacation")

        all_inactive = await get_all_inactive()
        guild = bot.get_guild(int(os.getenv("GUILD_ID")))
        if guild and all_inactive:
            cleaned = 0
            for user_data in all_inactive:
                user_id = user_data[0]
                inactive_type = user_data[2]
                member = guild.get_member(user_id)
                if member is None:
                    await remove_inactive_by_type(user_id, inactive_type)
                    cleaned += 1
                    print(f"🧹 Removed offline user {user_id} from {inactive_type}")
            if cleaned > 0:
                await update_nonactive_webhook(bot)
                await update_vacation_webhook(bot)
                print(f"🧹 Cleaned {cleaned} users who left the server")

    @check_expired_inactive.before_loop
    async def before_check_expired():
        await bot.wait_until_ready()
        log_startup("Expired inactivity checker (every 30 sec)")

    check_expired_task = check_expired_inactive

    # ==================== NON ACTIVE (raids) ====================
    @bot.command(name="na")
    async def nonactive_cmd(ctx: commands.Context):
        """-na — request Non Active (raid inactive) via interactive form."""
        if not await guard_command(ctx, "na"):
            return
        # Only allow in the correct channel (or for owner)
        if not is_owner(ctx.author) and ctx.channel.id != NON_ACTIVE_CHANNEL_ID:
            channel = bot.get_channel(NON_ACTIVE_CHANNEL_ID)
            channel_mention = channel.mention if channel else f"<#{NON_ACTIVE_CHANNEL_ID}>"
            embed = _error_embed("Wrong Channel", f"This command can only be used in {channel_mention}")
            await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
            return
        await _send_inactive_start_prompt(ctx, "Non Active")
        await delete_command(ctx)

    @bot.command(name="nonactive")
    async def nonactive_alias(ctx: commands.Context):
        """Alias for -na."""
        await nonactive_cmd(ctx)

    # ==================== VACATION (staff) ====================
    @bot.command(name="vac")
    async def vacation_cmd(ctx: commands.Context):
        """-vac — request Vacation (staff inactive) via interactive form."""
        if not await guard_command(ctx, "vac"):
            return
        # Only staff can use -vac
        if not is_staff_member(ctx.author) and not is_owner(ctx.author):
            await ctx.send(embed=_error_embed("Not Staff", "Only staff members can request Vacation."), delete_after=DELAY_ERROR, ephemeral=True)
            return
        # Only allow in the correct channel (or for owner)
        if not is_owner(ctx.author) and ctx.channel.id != VACATION_CHANNEL_ID:
            channel = bot.get_channel(VACATION_CHANNEL_ID)
            channel_mention = channel.mention if channel else f"<#{VACATION_CHANNEL_ID}>"
            embed = _error_embed("Wrong Channel", f"This command can only be used in {channel_mention}")
            await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
            return
        await _send_inactive_start_prompt(ctx, "Vacation")
        await delete_command(ctx)

    @bot.command(name="vacation")
    async def vacation_alias(ctx: commands.Context):
        """Alias for -vac."""
        await vacation_cmd(ctx)

    # ==================== RM (force remove by ID) ====================
    @bot.command(name="rm")
    async def rm(ctx, user_id: str = None):
        from utils.cleanup import can_manage_inactive
        if not can_manage_inactive(ctx.author):
            await ctx.send(embed=_error_embed("Permission Denied", "You need **High Staff** or admin role to use this command."), delete_after=DELAY_CONFIRM)
            return
        if not user_id:
            embed = _info_embed("Command Guide: `-rm`", "Force remove a user from **all** inactivity lists by User ID.")
            embed.add_field(name="Usage", value="```\n-rm 123456789012345678\n```", inline=False)
            embed.add_field(name="Related commands", value="```\n-rmna @user   → Remove Non Active\n-rmvac @user  → Remove Vacation\n```", inline=False)
            embed.set_footer(text="Use this when the user left the server")
            await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
            return
        if not user_id.isdigit():
            return await ctx.send(embed=_error_embed("Error", "❌ User ID must be a number.\nExample: `-rm 123456789012345678`"), delete_after=DELAY_ERROR)
        uid = int(user_id)
        exists = await is_user_inactive(uid)
        if not exists:
            return await ctx.send(embed=_error_embed("Error", f"❌ User `{uid}` is not in any inactivity list."), delete_after=DELAY_ERROR)
        was_on_vacation = await is_user_inactive(uid, "Vacation")
        await remove_inactive_by_id(uid)
        if was_on_vacation:
            await resume_vouch_timers(uid)
        member = ctx.guild.get_member(uid)
        removed_roles = []
        if member:
            na_role = ctx.guild.get_role(NON_ACTIVE_ROLE_ID)
            vac_role = ctx.guild.get_role(VACATION_ROLE_ID)
            had_na = False
            if na_role and na_role in member.roles:
                try:
                    await member.remove_roles(na_role, reason=f"Force removed by {ctx.author}")
                    removed_roles.append("Non Active")
                    had_na = True
                except:
                    pass
            if vac_role and vac_role in member.roles:
                try:
                    await member.remove_roles(vac_role, reason=f"Force removed by {ctx.author}")
                    removed_roles.append("Vacation")
                except:
                    pass
            if had_na or "Non Active" in removed_roles:
                await apply_na_verify_roles(member, going_inactive=False, reason=f"Force removed by {ctx.author} — restore Verified")
        await update_nonactive_webhook(bot)
        await update_vacation_webhook(bot)
        embed = _success_embed("Force Removed", f"User ID: `{uid}`\nRemoved from **all** inactivity lists.")
        if removed_roles:
            embed.add_field(name="Roles removed", value=", ".join(removed_roles), inline=False)
        else:
            embed.add_field(name="Note", value="User is not on the server", inline=False)
        await delete_command(ctx)
        await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
        log_cmd_remove(str(uid), "All")

    # ==================== RMNA ====================
    @bot.command(name="rmna")
    async def rmna(ctx, member: discord.Member = None):
        from utils.cleanup import can_manage_inactive
        if not can_manage_inactive(ctx.author):
            await ctx.send(embed=_error_embed("Permission Denied", "You need **High Staff** or admin role."), delete_after=DELAY_CONFIRM)
            return
        if not member:
            embed = _info_embed("Command Guide: `-rmna`", "Remove **Non Active** role from a member.")
            embed.add_field(name="Usage", value="```\n-rmna @user\n```", inline=False)
            embed.add_field(name="Related commands", value="```\n-rmvac @user           → Remove Vacation\n-rm 123456789012345678 → Force remove by ID\n-na @user 7d    → Add Non Active\n```", inline=False)
            await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
            return
        role = ctx.guild.get_role(NON_ACTIVE_ROLE_ID)
        if not role:
            return await ctx.send(embed=_error_embed("Error", "❌ Role **Non Active** not found!"), delete_after=DELAY_ERROR)
        if role not in member.roles and not await is_user_inactive(member.id, "Non Active"):
            return await ctx.send(embed=_error_embed("Error", f"❌ {member.mention} is not in **Non Active**."), delete_after=DELAY_ERROR)
        if role in member.roles:
            try:
                await member.remove_roles(role, reason=f"Removed by {ctx.author}")
            except discord.Forbidden:
                return await ctx.send(embed=_error_embed("Error", f"❌ Cannot remove role from {member.mention}"), delete_after=DELAY_ERROR)
        await apply_na_verify_roles(member, going_inactive=False, reason=f"Removed from Non Active by {ctx.author} — restore Verified")
        await remove_inactive_by_type(member.id, "Non Active")
        await update_nonactive_webhook(bot)
        embed = _success_embed("Removed from Non Active", f"{member.mention} has been removed from **Non Active**.")
        await delete_command(ctx)
        await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
        log_cmd_remove(member.name, "Non Active")

    # ==================== RMVAC ====================
    @bot.command(name="rmvac")
    async def rmvac(ctx, member: discord.Member = None):
        from utils.cleanup import can_manage_inactive
        if not can_manage_inactive(ctx.author):
            await ctx.send(embed=_error_embed("Permission Denied", "You need **High Staff** or admin role."), delete_after=DELAY_CONFIRM)
            return
        if not member:
            embed = _info_embed("Command Guide: `-rmvac`", "Remove **Vacation** role from a member.")
            embed.add_field(name="Usage", value="```\n-rmvac @user\n```", inline=False)
            embed.add_field(name="Related commands", value="```\n-rmna @user            → Remove Non Active\n-rm 123456789012345678 → Force remove by ID\n-vac @user 7d     → Add Vacation\n```", inline=False)
            await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
            return
        role = ctx.guild.get_role(VACATION_ROLE_ID)
        if not role:
            return await ctx.send(embed=_error_embed("Error", "❌ Role **Vacation** not found!"), delete_after=DELAY_ERROR)
        if role not in member.roles and not await is_user_inactive(member.id, "Vacation"):
            return await ctx.send(embed=_error_embed("Error", f"❌ {member.mention} is not in **Vacation**."), delete_after=DELAY_ERROR)
        if role in member.roles:
            try:
                await member.remove_roles(role, reason=f"Removed by {ctx.author}")
            except discord.Forbidden:
                return await ctx.send(embed=_error_embed("Error", f"❌ Cannot remove role from {member.mention}"), delete_after=DELAY_ERROR)
        await remove_inactive_by_type(member.id, "Vacation")
        await resume_vouch_timers(member.id)
        await update_vacation_webhook(bot)
        embed = _success_embed("Removed from Vacation", f"{member.mention} has been removed from **Vacation**.")
        await delete_command(ctx)
        await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
        log_cmd_remove(member.name, "Vacation")