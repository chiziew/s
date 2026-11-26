import discord
from discord.ext import commands, tasks
from database import (
    add_inactive, remove_inactive_by_type, get_all_inactive,
    is_user_inactive, get_expired_inactive, remove_inactive_by_id,
    pause_vouch_timers, resume_vouch_timers
)
from utils.webhook import update_nonactive_webhook, update_vacation_webhook
from config import (
    NON_ACTIVE_ROLE_ID, VACATION_ROLE_ID, STAFF_ROLES_IDS,
    NON_ACTIVE_ADMIN_ROLES, NON_ACTIVE_CHANNEL_ID, VACATION_CHANNEL_ID,
    HIGH_STAFF_ROLE_ID, OWNER_ID,
    VERIFIED_ROLE_ID, UNVERIFIED_ROLE_ID,
    RU_STAFF_ROLE_ID, ENG_STAFF_ROLE_ID,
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
from utils.staff_roles import is_staff_member, has_any_role_or_rank, is_high_staff_member
from utils.antinuke import guard_command, assert_safe_member_action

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


def _inactive_embed(title: str, description: str = "", color: discord.Color = None) -> discord.Embed:
    """Inactivity-specific embed with standard formatting."""
    if color is None:
        color = discord.Color.blurple()
    return discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )

# ========== ЛОГИ ==========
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
# ==================================

def has_any_role(user: discord.Member, roles_ids: list) -> bool:
    if not roles_ids:
        return False
    user_role_ids = [role.id for role in user.roles]
    return any(role_id in user_role_ids for role_id in roles_ids)

def has_high_staff(user: discord.Member) -> bool:
    from utils.staff_roles import is_high_staff_member
    return is_high_staff_member(user)

def is_owner(user: discord.Member) -> bool:
    return user.id == OWNER_ID

async def apply_na_verify_roles(member: Optional[discord.Member], going_inactive: bool, reason: str = "Non Active verify swap") -> None:
    """On NA: remove Verified, add Unverified. On leave NA: reverse."""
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


def can_manage_inactive(user: discord.Member) -> bool:
    """High staff, configured admin roles, or hierarchy >= administrator."""
    if is_owner(user):
        return True
    if has_high_staff(user):
        return True
    return has_any_role_or_rank(
        user,
        role_ids=NON_ACTIVE_ADMIN_ROLES,
        min_key="administrator",
    )


def parse_duration(duration_str: str) -> Optional[int]:
    total = timedelta()
    patterns = [
        (r'(\d+)\s*d', lambda x: timedelta(days=int(x))),
        (r'(\d+)\s*w', lambda x: timedelta(weeks=int(x))),
        (r'(\d+)\s*mo', lambda x: timedelta(days=int(x) * 30)),
    ]

    for pattern, converter in patterns:
        match = re.search(pattern, duration_str.lower())
        if match:
            total += converter(match.group(1))

    if total.total_seconds() > 0:
        return int(time.time() + total.total_seconds())
    return None


def format_duration(duration_str: str) -> str:
    if not duration_str:
        return "∞"

    parts = []
    text = duration_str.lower()

    mo = re.search(r'(\d+)\s*mo', text)
    if mo:
        n = int(mo.group(1))
        parts.append(f"{n} month" if n == 1 else f"{n} months")

    w = re.search(r'(\d+)\s*w', text)
    if w:
        n = int(w.group(1))
        parts.append(f"{n} week" if n == 1 else f"{n} weeks")

    d = re.search(r'(\d+)\s*d', text)
    if d:
        n = int(d.group(1))
        parts.append(f"{n} day" if n == 1 else f"{n} days")

    return " ".join(parts) if parts else duration_str


check_expired_task = None


def start_inactivity_checker() -> None:
    global check_expired_task
    if check_expired_task and not check_expired_task.is_running():
        check_expired_task.start()


def resolve_member_lang(member: Optional[discord.Member]) -> str:
    """ru if member has RU role (and not only ENG); eng otherwise / both / none."""
    if member is None:
        return "eng"
    role_ids = {getattr(r, "id", 0) for r in getattr(member, "roles", []) or []}
    has_ru = bool(
        (RU_STAFF_ROLE_ID and RU_STAFF_ROLE_ID in role_ids)
        or (RAID_BACKUP_RU_ROLE_ID and RAID_BACKUP_RU_ROLE_ID in role_ids)
    )
    has_eng = bool(
        (ENG_STAFF_ROLE_ID and ENG_STAFF_ROLE_ID in role_ids)
        or (RAID_BACKUP_ENG_ROLE_ID and RAID_BACKUP_ENG_ROLE_ID in role_ids)
    )
    # Only RU → Russian; ENG or both or neither → English
    if has_ru and not has_eng:
        return "ru"
    return "eng"


def inactive_texts(lang: str, kind: str) -> dict:
    """Localized strings for inactivity request UI. kind: Non Active | Vacation."""
    is_na = kind == "Non Active"
    if lang == "ru":
        kind_ru = "Non Active" if is_na else "Vacation"
        return {
            "prompt_title": f"Запрос: {kind_ru}",
            "prompt_desc": (
                "Чтобы подать заявку на инактив, нажмите кнопку ниже и заполните данные."
            ),
            "btn_fill": "Заполнить данные",
            "modal_title": f"Заявка: {kind_ru}",
            "label_reason": "Причина инактива",
            "label_days": "Длительность (в днях)",
            "placeholder_days": "7",
            "bad_days": "Укажите число дней от 1 до 365.",
            "no_channel": "Канал для заявок не настроен.",
            "sent_ok": f"Ваша заявка на **{kind_ru}** отправлена на рассмотрение.",
            "not_yours": "Эта кнопка предназначена не для вас.",
            "review_title": f"Заявка: {kind_ru}",
            "review_desc": "запросил(а) **{kind}**.",
            "field_duration": "Срок",
            "field_until": "До",
            "field_reason": "Причина",
            "days_unit": "дн.",
            "btn_accept": "Принять",
            "btn_reject": "Отклонить",
            "staff_only": "Рассматривать заявки может только High Staff.",
            "user_gone": "Пользователь не на сервере.",
            "fail": "Не удалось применить:",
            "accepted_title": f"Заявка {kind_ru} — ПРИНЯТА",
            "rejected_title": f"Заявка {kind_ru} — ОТКЛОНЕНА",
            "reviewed_by": "Рассмотрел(а)",
            "accepted_ephemeral": "Заявка принята.",
            "rejected_ephemeral": "Заявка отклонена.",
        }
    kind_en = "Non Active" if is_na else "Vacation"
    return {
        "prompt_title": f"{kind_en} request",
        "prompt_desc": (
            "To request inactivity, press the button below and fill in the form."
        ),
        "btn_fill": "Fill data",
        "modal_title": f"{kind_en} request",
        "label_reason": "Inactivity reason",
        "label_days": "Duration (days)",
        "placeholder_days": "7",
        "bad_days": "Enter a number of days from 1 to 365.",
        "no_channel": "Request channel is not configured.",
        "sent_ok": f"Your **{kind_en}** request was sent for review.",
        "not_yours": "This button is not for you.",
        "review_title": f"{kind_en} request",
        "review_desc": "requested **{kind}**.",
        "field_duration": "Duration",
        "field_until": "Until",
        "field_reason": "Reason",
        "days_unit": "day(s)",
        "btn_accept": "Accept",
        "btn_reject": "Reject",
        "staff_only": "Only High Staff can review this request.",
        "user_gone": "User is not on the server.",
        "fail": "Failed to apply:",
        "accepted_title": f"{kind_en} request — ACCEPTED",
        "rejected_title": f"{kind_en} request — REJECTED",
        "reviewed_by": "Reviewed by",
        "accepted_ephemeral": "Request accepted.",
        "rejected_ephemeral": "Request rejected.",
    }


class InactiveRequestModal(discord.ui.Modal):
    def __init__(self, kind: str, lang: str):
        t = inactive_texts(lang, kind)
        super().__init__(title=t["modal_title"][:45])
        self.kind = kind
        self.lang = lang
        self.t = t
        self.reason_in = discord.ui.TextInput(
            label=t["label_reason"][:45],
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=400,
        )
        self.days_in = discord.ui.TextInput(
            label=t["label_days"][:45],
            placeholder=t["placeholder_days"],
            required=True,
            max_length=4,
        )
        self.add_item(self.reason_in)
        self.add_item(self.days_in)

    async def on_submit(self, interaction: discord.Interaction):
        t = self.t
        try:
            days = int(str(self.days_in.value).strip())
            if days <= 0 or days > 365:
                raise ValueError
        except Exception:
            return await interaction.response.send_message(t["bad_days"], ephemeral=True)
        reason = str(self.reason_in.value).strip() or "—"
        end_ts = int((datetime.now() + timedelta(days=days)).timestamp())
        channel_id = NON_ACTIVE_CHANNEL_ID if self.kind == "Non Active" else VACATION_CHANNEL_ID
        channel = interaction.client.get_channel(channel_id)
        if channel is None:
            return await interaction.response.send_message(t["no_channel"], ephemeral=True)
        # Review embed always bilingual-friendly English for staff channel clarity + applicant lang bits
        embed = _inactive_embed(
            t["review_title"],
            f"{interaction.user.mention} {t['review_desc'].format(kind=self.kind)}",
            color=discord.Color.gold(),
        )
        embed.add_field(name=t["field_duration"], value=f"{days} {t['days_unit']}", inline=True)
        embed.add_field(name=t["field_until"], value=f"<t:{end_ts}:F>", inline=True)
        embed.add_field(name=t["field_reason"], value=reason, inline=False)
        embed.set_footer(text=f"User ID: {interaction.user.id} | lang={self.lang}")
        view = InactiveReviewView(self.kind, interaction.user.id, days, reason, end_ts, self.lang)
        await channel.send(embed=embed, view=view)
        await interaction.response.send_message(t["sent_ok"], ephemeral=True)


class InactiveFillView(discord.ui.View):
    def __init__(self, kind: str, author_id: int, lang: str):
        super().__init__(timeout=180)
        self.kind = kind
        self.author_id = author_id
        self.lang = lang
        t = inactive_texts(lang, kind)
        # rebuild button with localized label
        self.clear_items()
        btn = discord.ui.Button(label=t["btn_fill"], style=discord.ButtonStyle.primary)
        async def _cb(interaction: discord.Interaction):
            if interaction.user.id != self.author_id:
                await interaction.response.send_message(
                    inactive_texts(self.lang, self.kind)["not_yours"], ephemeral=True
                )
                return
            await interaction.response.send_modal(InactiveRequestModal(self.kind, self.lang))
        btn.callback = _cb
        self.add_item(btn)


class InactiveReviewView(discord.ui.View):
    def __init__(self, kind: str, user_id: int, days: int, reason: str, end_ts: int, lang: str = "eng"):
        super().__init__(timeout=None)
        self.kind = kind
        self.user_id = user_id
        self.days = days
        self.reason = reason
        self.end_ts = end_ts
        self.lang = lang
        t = inactive_texts(lang, kind)
        self.clear_items()

        async def staff_only(interaction: discord.Interaction) -> bool:
            member = interaction.user if isinstance(interaction.user, discord.Member) else None
            if member is None and interaction.guild:
                member = interaction.guild.get_member(interaction.user.id)
            if not member or (not is_owner(member) and not has_high_staff(member)):
                await interaction.response.send_message(t["staff_only"], ephemeral=True)
                return False
            return True

        accept_btn = discord.ui.Button(label=t["btn_accept"], style=discord.ButtonStyle.success)
        reject_btn = discord.ui.Button(label=t["btn_reject"], style=discord.ButtonStyle.danger)

        async def on_accept(interaction: discord.Interaction):
            if not await staff_only(interaction):
                return
            guild = interaction.guild
            member = guild.get_member(self.user_id) if guild else None
            if not member:
                return await interaction.response.send_message(t["user_gone"], ephemeral=True)
            try:
                role_id = NON_ACTIVE_ROLE_ID if self.kind == "Non Active" else VACATION_ROLE_ID
                role = guild.get_role(role_id)
                if role:
                    await member.add_roles(role, reason=f"{self.kind} request accepted by {interaction.user}")
                uname = member.display_name or member.name or str(member.id)
                await add_inactive(member.id, uname, self.kind, interaction.user.id, self.reason, self.end_ts)
                if self.kind == "Non Active":
                    await apply_na_verify_roles(member, True, reason="NA request accepted")
            except Exception as e:
                return await interaction.response.send_message(f"{t['fail']} {e}", ephemeral=True)
            embed = interaction.message.embeds[0] if interaction.message.embeds else discord.Embed()
            embed.color = discord.Color.green()
            embed.title = t["accepted_title"]
            embed.add_field(name=t["reviewed_by"], value=interaction.user.mention, inline=False)
            for child in self.children:
                child.disabled = True
            await interaction.message.edit(embed=embed, view=self)
            await interaction.response.send_message(t["accepted_ephemeral"], ephemeral=True)
            try:
                if self.kind == "Non Active":
                    await update_nonactive_webhook(interaction.client)
                else:
                    await update_vacation_webhook(interaction.client)
            except Exception:
                pass

        async def on_reject(interaction: discord.Interaction):
            if not await staff_only(interaction):
                return
            embed = interaction.message.embeds[0] if interaction.message.embeds else discord.Embed()
            embed.color = discord.Color.red()
            embed.title = t["rejected_title"]
            embed.add_field(name=t["reviewed_by"], value=interaction.user.mention, inline=False)
            for child in self.children:
                child.disabled = True
            await interaction.message.edit(embed=embed, view=self)
            await interaction.response.send_message(t["rejected_ephemeral"], ephemeral=True)

        accept_btn.callback = on_accept
        reject_btn.callback = on_reject
        self.add_item(accept_btn)
        self.add_item(reject_btn)


async def _send_inactive_request_prompt(ctx: commands.Context, kind: str) -> None:
    lang = resolve_member_lang(ctx.author)
    t = inactive_texts(lang, kind)
    view = InactiveFillView(kind, ctx.author.id, lang)
    embed = _inactive_embed(
        t["prompt_title"],
        t["prompt_desc"],
    )
    await ctx.send(content=f"{ctx.author.mention}", embed=embed, view=view, delete_after=180)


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

    # ==================== NON ACTIVE ====================
    @bot.command(name="nonactive", aliases=["na"])
    async def nonactive(ctx, member: discord.Member = None, duration: str = None, *, reason: str = "Not specified"):
        if not is_owner(ctx.author) and ctx.channel.id != NON_ACTIVE_CHANNEL_ID:
            channel = bot.get_channel(NON_ACTIVE_CHANNEL_ID)
            channel_mention = channel.mention if channel else f"<#{NON_ACTIVE_CHANNEL_ID}>"
            embed = _error_embed("Wrong Channel", f"This command can only be used in {channel_mention}")
            await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
            return

        if not is_owner(ctx.author) and not has_high_staff(ctx.author):
            await delete_command(ctx)
            return await _send_inactive_request_prompt(ctx, "Non Active")

        if not await guard_command(ctx, "nonactive"):
            return

        if member is None and duration is None and reason == "Not specified":
            embed = _info_embed(
                "Command Guide: `-nonactive`",
                "Add a member to **Non Active** list.",
            )
            embed.add_field(
                name="Usage",
                value="```\n"
                      "-nonactive @user 7d reason\n"
                      "-nonactive @user 2w\n"
                      "-nonactive @user 1mo\n"
                      "-na @user 7d reason\n"
                      "```",
                inline=False
            )
            embed.add_field(
                name="Duration formats",
                value="```\n"
                      "7d   - 7 days\n"
                      "2w   - 2 weeks\n"
                      "1mo  - 1 month\n"
                      "```",
                inline=False
            )
            embed.add_field(
                name="Related commands",
                value="```\n"
                      "-rmna @user            → Remove Non Active\n"
                      "-rm 123456789012345678 → Force remove by ID\n"
                      "-vacation @user 7d     → Add Vacation\n"
                      "```",
                inline=False
            )
            await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
            return

        target = member if member else ctx.author
        is_self = target == ctx.author

        if not ctx.guild.me.guild_permissions.manage_roles:
            return await ctx.send(embed=_error_embed("Error", "❌ Bot needs `Manage Roles` permission!"), delete_after=DELAY_ERROR)

        role = ctx.guild.get_role(NON_ACTIVE_ROLE_ID)
        if not role:
            return await ctx.send(embed=_error_embed("Error", "❌ Role **Non Active** not found!"), delete_after=DELAY_ERROR)

        if role.position >= ctx.guild.me.top_role.position:
            return await ctx.send(embed=_error_embed("Error", "❌ Bot's role must be above **Non Active** role!"), delete_after=DELAY_ERROR)

        if await is_user_inactive(target.id, "Non Active"):
            return await ctx.send(embed=_warning_embed("Notice", f"⚠️ {target.mention} is already in **Non Active**! Use `-rmna` first."), delete_after=DELAY_ERROR)

        end_timestamp = None
        duration_display = ""
        duration_text = "∞"

        if duration:
            end_timestamp = parse_duration(duration)
            if end_timestamp:
                end_date = datetime.fromtimestamp(end_timestamp).strftime('%d.%m.%Y %H:%M:%S')
                duration_text = format_duration(duration)
                duration_display = f" (until {end_date})"
                if reason == "Not specified" and len(ctx.message.content.split()) > (3 if is_self else 4):
                    reason = " ".join(ctx.message.content.split()[3 if is_self else 4:])
            else:
                if reason == "Not specified":
                    reason = f"{duration}"
                else:
                    reason = f"{duration} {reason}"

        try:
            await target.add_roles(role, reason=f"Non Active by {ctx.author}")
        except discord.Forbidden:
            return await ctx.send(embed=_error_embed("Error", f"❌ Cannot add role to {target.mention}"), delete_after=DELAY_ERROR)

        await apply_na_verify_roles(
            target, going_inactive=True,
            reason=f"Non Active by {ctx.author} — Verified→Unverified",
        )

        await add_inactive(target.id, str(target), "Non Active", ctx.author.id, reason, end_timestamp)

        log_cmd_add(target.name, "Non Active", duration_text)

        if duration_text != "∞":
            description = f"{target.mention} has been excused from raids for **{duration_text}**{duration_display}"
        else:
            description = f"{target.mention} has been excused from raids (indefinitely)"

        embed = _success_embed(
            "Added to Non Active",
            description,
        )
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.add_field(name="Moderator", value=ctx.author.mention, inline=False)
        await delete_command(ctx)
        await ctx.send(embed=embed)  # permanent log — do not auto-delete

        await update_nonactive_webhook(bot)
        log_webhook_update("Non Active")

    # ==================== VACATION ====================
    @bot.command(name="vacation", aliases=["vac"])
    async def vacation(ctx, member: discord.Member = None, duration: str = None, *, reason: str = "Not specified"):
        if not is_owner(ctx.author) and ctx.channel.id != VACATION_CHANNEL_ID:
            channel = bot.get_channel(VACATION_CHANNEL_ID)
            channel_mention = channel.mention if channel else f"<#{VACATION_CHANNEL_ID}>"
            embed = _error_embed("Wrong Channel", f"This command can only be used in {channel_mention}")
            await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
            return

        if not is_owner(ctx.author) and not has_high_staff(ctx.author):
            await delete_command(ctx)
            return await _send_inactive_request_prompt(ctx, "Vacation")

        if not await guard_command(ctx, "vacation"):
            return

        if member is None and duration is None and reason == "Not specified":
            embed = _info_embed(
                "Command Guide: `-vacation`",
                "Add a member to **Vacation** list.",
            )
            embed.add_field(
                name="Usage",
                value="```\n"
                      "-vacation @user 7d reason\n"
                      "-vacation @user 2w\n"
                      "-vacation @user 1mo\n"
                      "-vac @user 7d reason\n"
                      "```",
                inline=False
            )
            embed.add_field(
                name="Duration formats",
                value="```\n"
                      "7d   - 7 days\n"
                      "2w   - 2 weeks\n"
                      "1mo  - 1 month\n"
                      "```",
                inline=False
            )
            embed.add_field(
                name="Related commands",
                value="```\n"
                      "-rmvac @user           → Remove Vacation\n"
                      "-rm 123456789012345678 → Force remove by ID\n"
                      "-nonactive @user 7d    → Add Non Active\n"
                      "```",
                inline=False
            )
            await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
            return

        target = member if member else ctx.author
        is_self = target == ctx.author

        # Bugfix: vacation only for staff members
        if not is_staff_member(target):
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Not Staff", f"{target.mention} is not a staff member. `-vac` can only be given to staff."), delete_after=DELAY_ERROR)

        if not ctx.guild.me.guild_permissions.manage_roles:
            return await ctx.send(embed=_error_embed("Error", "❌ Bot needs `Manage Roles` permission!"), delete_after=DELAY_ERROR)

        role = ctx.guild.get_role(VACATION_ROLE_ID)
        if not role:
            return await ctx.send(embed=_error_embed("Error", "❌ Role **Vacation** not found!"), delete_after=DELAY_ERROR)

        if role.position >= ctx.guild.me.top_role.position:
            return await ctx.send(embed=_error_embed("Error", "❌ Bot's role must be above **Vacation** role!"), delete_after=DELAY_ERROR)

        if await is_user_inactive(target.id, "Vacation"):
            return await ctx.send(embed=_warning_embed("Notice", f"⚠️ {target.mention} is already in **Vacation**! Use `-rmvac` first."), delete_after=DELAY_ERROR)

        end_timestamp = None
        duration_display = ""
        duration_text = "∞"

        if duration:
            end_timestamp = parse_duration(duration)
            if end_timestamp:
                end_date = datetime.fromtimestamp(end_timestamp).strftime('%d.%m.%Y %H:%M:%S')
                duration_text = format_duration(duration)
                duration_display = f" (until {end_date})"
                if reason == "Not specified" and len(ctx.message.content.split()) > (3 if is_self else 4):
                    reason = " ".join(ctx.message.content.split()[3 if is_self else 4:])
            else:
                if reason == "Not specified":
                    reason = f"{duration}"
                else:
                    reason = f"{duration} {reason}"

        try:
            await target.add_roles(role, reason=f"Vacation by {ctx.author}")
        except discord.Forbidden:
            return await ctx.send(embed=_error_embed("Error", f"❌ Cannot add role to {target.mention}"), delete_after=DELAY_ERROR)

        await add_inactive(target.id, str(target), "Vacation", ctx.author.id, reason, end_timestamp)
        await pause_vouch_timers(target.id)

        log_cmd_add(target.name, "Vacation", duration_text)

        if duration_text != "∞":
            description = f"{target.mention} has been excused from staff duties for **{duration_text}**{duration_display}"
        else:
            description = f"{target.mention} has been excused from staff duties (indefinitely)"

        embed = _success_embed(
            "Added to Vacation",
            description,
        )
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.add_field(name="Moderator", value=ctx.author.mention, inline=False)
        await delete_command(ctx)
        await ctx.send(embed=embed)  # permanent log — do not auto-delete

        await update_vacation_webhook(bot)
        log_webhook_update("Vacation")

    # ==================== RM (по ID) ====================
    @bot.command(name="rm")
    async def rm(ctx, user_id: str = None):
        if not can_manage_inactive(ctx.author):
            await ctx.send(embed=_error_embed("Permission Denied", "You need **High Staff** or admin role to use this command."), delete_after=DELAY_CONFIRM)
            return

        if not user_id:
            embed = _info_embed(
                "Command Guide: `-rm`",
                "Force remove a user from **all** inactivity lists by User ID.",
            )
            embed.add_field(
                name="Usage",
                value="```\n-rm 123456789012345678\n```",
                inline=False
            )
            embed.add_field(
                name="Related commands",
                value="```\n-rmna @user   → Remove Non Active\n-rmvac @user  → Remove Vacation\n```",
                inline=False
            )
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
                await apply_na_verify_roles(
                    member, going_inactive=False,
                    reason=f"Force removed by {ctx.author} — restore Verified",
                )

        await update_nonactive_webhook(bot)
        await update_vacation_webhook(bot)

        embed = _success_embed(
            "Force Removed",
            f"User ID: `{uid}`\nRemoved from **all** inactivity lists.",
        )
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
        if not can_manage_inactive(ctx.author):
            await ctx.send(embed=_error_embed("Permission Denied", "You need **High Staff** or admin role."), delete_after=DELAY_CONFIRM)
            return

        if not member:
            embed = _info_embed(
                "Command Guide: `-rmna`",
                "Remove **Non Active** role from a member.",
            )
            embed.add_field(
                name="Usage",
                value="```\n-rmna @user\n```",
                inline=False
            )
            embed.add_field(
                name="Related commands",
                value="```\n"
                      "-rmvac @user           → Remove Vacation\n"
                      "-rm 123456789012345678 → Force remove by ID\n"
                      "-nonactive @user 7d    → Add Non Active\n"
                      "```",
                inline=False
            )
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

        await apply_na_verify_roles(
            member, going_inactive=False,
            reason=f"Removed from Non Active by {ctx.author} — restore Verified",
        )

        await remove_inactive_by_type(member.id, "Non Active")
        await update_nonactive_webhook(bot)

        embed = _success_embed(
            "Removed from Non Active",
            f"{member.mention} has been removed from **Non Active**.",
        )
        await delete_command(ctx)
        await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
        log_cmd_remove(member.name, "Non Active")

    # ==================== RMVAC ====================
    @bot.command(name="rmvac")
    async def rmvac(ctx, member: discord.Member = None):
        if not can_manage_inactive(ctx.author):
            await ctx.send(embed=_error_embed("Permission Denied", "You need **High Staff** or admin role."), delete_after=DELAY_CONFIRM)
            return

        if not member:
            embed = _info_embed(
                "Command Guide: `-rmvac`",
                "Remove **Vacation** role from a member.",
            )
            embed.add_field(
                name="Usage",
                value="```\n-rmvac @user\n```",
                inline=False
            )
            embed.add_field(
                name="Related commands",
                value="```\n"
                      "-rmna @user            → Remove Non Active\n"
                      "-rm 123456789012345678 → Force remove by ID\n"
                      "-vacation @user 7d     → Add Vacation\n"
                      "```",
                inline=False
            )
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

        embed = _success_embed(
            "Removed from Vacation",
            f"{member.mention} has been removed from **Vacation**.",
        )
        await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)
        log_cmd_remove(member.name, "Vacation")