import discord
from discord.ext import commands, tasks
from datetime import datetime, time as dt_time, timedelta
from typing import Optional
from config import HIGH_STAFF_ROLE_ID, OWNER_ID, VOUCH_CHANNEL_ID, DEMOTE_CHANNEL_ID, GUILD_ID
from database import (
    get_last_active_vouch,
    add_vouch,
    get_due_vouches,
    mark_vouch_notified,
    has_active_vouch_for_role,
    pause_vouch_timers,
    is_user_inactive,
    set_vouch_message,
    get_vouch_by_id,
    get_all_active_vouches,
    get_vouch_history,
    update_vouch_next_timestamp,
    deactivate_vouch_by_id,
    set_vouch_lang,
    get_vouch_day_credit,
    add_vouch_day_credit,
    set_vouch_day_credit,
)
from utils.staff_roles import (
    ROLE_DISPLAY_NAMES,
    resolve_role_key,
    find_guild_role,
    format_alias_groups,
    PROMOTION_RULES,
    add_months_days,
    format_duration_text,
    compute_next_vouch,
    sync_auxiliary_roles,
    role_rank,
    HIGH_STAFF_MIN_KEY,
    WING_MIN_KEY,
    get_highest_staff_key,
    display_to_role_key,
    ROLE_HIERARCHY,
)
from utils.antinuke import guard_command
from utils.cleanup import (
    delete_command,
    DELAY_ERROR,
    DELAY_HELP,
    DELAY_CONFIRM,
)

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


def _vouch_embed(title: str, description: str = "", color: discord.Color = None) -> discord.Embed:
    """Vouch-specific embed with standard formatting."""
    if color is None:
        color = discord.Color.blurple()
    return discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )


vouch_check_task = None
integrity_check_task = None
backfill_task = None


def is_owner(user: discord.Member) -> bool:
    return user.id == OWNER_ID


def has_high_staff(user: discord.Member) -> bool:
    from utils.staff_roles import is_high_staff_member
    return is_high_staff_member(user)


def can_vouch(user: discord.Member) -> bool:
    """Check if user can directly vouch (Extra Wing+, Co-owners, Owners, Bot Owner)."""
    return is_owner(user) or is_extra_wing_or_above(user)


def is_extra_wing_or_above(user: discord.Member) -> bool:
    """Check if user is Extra Wing or above (including owners/co-owners)."""
    if is_owner(user):
        return True
    try:
        from config import OWNER_ROLE_IDS, CO_OWNER_ROLE_IDS
        if any(r.id in (OWNER_ROLE_IDS or []) for r in user.roles):
            return True
        if any(r.id in (CO_OWNER_ROLE_IDS or []) for r in user.roles):
            return True
    except Exception:
        pass
    key = get_highest_staff_key(user)
    if not key:
        return False
    return role_rank(key) >= role_rank("extra wing")


def is_supervisor_or_above(user: discord.Member) -> bool:
    """Check if user is a supervisor (Extra Wing+) or owner/co-owner."""
    return is_extra_wing_or_above(user)


def check_vouch_channel(ctx: commands.Context) -> bool:
    if is_owner(ctx.author):
        return True
    if not VOUCH_CHANNEL_ID:
        return True
    return ctx.channel.id == VOUCH_CHANNEL_ID


def format_vouch_message(member_mention: str, role_name: str, lang_label: str, duration_text: str, next_vouch_text: str, supervisor_mention: str, vouch_id: str, days_removed: int = 0) -> str:
    lines = [
        f"> **Vouched** — {member_mention}",
        f"> **Role** — {role_name}",
        f"> **Lang** — {lang_label}",
        f"> **Duration** — {duration_text}",
        f"> **Next Vouch** — {next_vouch_text}",
        f"> **Under supervision of** — {supervisor_mention}",
        f"> **Vouch ID** — `{vouch_id}`",
    ]
    if days_removed:
        lines.append(f"> **Days removed** — {days_removed}")
    return "\n".join(lines)


def start_vouch_checker() -> None:
    global vouch_check_task, integrity_check_task, backfill_task
    if vouch_check_task and not vouch_check_task.is_running():
        vouch_check_task.start()
    if integrity_check_task and not integrity_check_task.is_running():
        integrity_check_task.start()
    if backfill_task and not backfill_task.is_running():
        backfill_task.start()


# ─── Vouch Request Views ──────────────────────────────────────────────────

class VouchRequestView(discord.ui.View):
    """View sent to supervisor via DM with Accept/Reject buttons."""
    def __init__(self, requester: discord.User, target: discord.Member, role_name: str, supervisor: discord.Member, lang_label: str, duration_text: str, next_vouch_ts: int, force_ru: Optional[bool], carried_days: int):
        super().__init__(timeout=86400)  # 24 hours timeout
        self.requester = requester
        self.target = target
        self.role_name = role_name
        self.supervisor = supervisor
        self.lang_label = lang_label
        self.duration_text = duration_text
        self.next_vouch_ts = next_vouch_ts
        self.force_ru = force_ru
        self.carried_days = carried_days
        self.processed = False

    @discord.ui.button(label="✅ Accept", style=discord.ButtonStyle.success, custom_id="vouch_accept")
    async def accept_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.supervisor.id:
            return await interaction.response.send_message("This request is not for you.", ephemeral=True)
        if self.processed:
            return await interaction.response.send_message("This request has already been processed.", ephemeral=True)
        self.processed = True

        # Disable buttons
        for child in self.children:
            child.disabled = True

        await interaction.response.edit_message(view=self)

        # Process the vouch
        await self._process_vouch(interaction, accepted=True)

    @discord.ui.button(label="❌ Reject", style=discord.ButtonStyle.danger, custom_id="vouch_reject")
    async def reject_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.supervisor.id:
            return await interaction.response.send_message("This request is not for you.", ephemeral=True)
        if self.processed:
            return await interaction.response.send_message("This request has already been processed.", ephemeral=True)

        # Show rejection reason modal
        modal = RejectReasonModal(self)
        await interaction.response.send_modal(modal)

    async def _process_vouch(self, interaction: discord.Interaction, accepted: bool, reject_reason: str = ""):
        """Process the vouch after acceptance or rejection."""
        bot = interaction.client
        guild = bot.get_guild(GUILD_ID)
        if not guild:
            return

        target_member = guild.get_member(self.target.id)
        if not target_member:
            try:
                target_member = await guild.fetch_member(self.target.id)
            except Exception:
                pass

        if not target_member:
            if accepted:
                await self.requester.send(f"❌ Could not process vouch: {self.target.mention} not found in server.")
            return

        if accepted:
            # Execute the vouch
            try:
                guild_role = find_guild_role(guild, display_to_role_key(self.role_name))

                # Remove lower roles
                await self._remove_lower_roles(target_member, self.role_name)

                if guild_role:
                    try:
                        await target_member.add_roles(guild_role, reason=f"Vouch approved by {self.supervisor}")
                    except discord.Forbidden:
                        await self.requester.send(f"⚠️ Vouch accepted but could not assign role **{self.role_name}** (missing permissions).")

                # Sync auxiliary roles
                role_key = display_to_role_key(self.role_name)
                try:
                    await sync_auxiliary_roles(
                        target_member, role_key,
                        reason=f"Vouch → {self.role_name}",
                        force_ru=self.force_ru,
                    )
                except Exception as e:
                    print(f"⚠️ sync_auxiliary_roles: {e}")

                # Determine lang label
                if self.force_ru is True:
                    lang_label = "RU"
                elif self.force_ru is False:
                    lang_label = "ENG"
                else:
                    lang_label = self.lang_label

                vouch_id = await add_vouch(
                    user_id=target_member.id,
                    role_name=self.role_name,
                    vouched_by=self.requester.id,
                    supervisor_id=self.supervisor.id,
                    next_vouch_timestamp=self.next_vouch_ts,
                    lang=lang_label if lang_label in ("RU", "ENG") else None,
                    days_removed=self.carried_days,
                )

                if await is_user_inactive(target_member.id, "Vacation"):
                    await pause_vouch_timers(target_member.id)

                message = format_vouch_message(
                    target_member.mention, self.role_name, lang_label,
                    self.duration_text, datetime.fromtimestamp(self.next_vouch_ts).strftime("%d.%m.%Y %H:%M:%S"),
                    self.supervisor.mention, vouch_id,
                    days_removed=self.carried_days,
                )

                channel = bot.get_channel(VOUCH_CHANNEL_ID) if VOUCH_CHANNEL_ID else None
                if channel is None:
                    channel = interaction.channel

                sent = None
                try:
                    sent = await channel.send(message)
                except discord.Forbidden:
                    if channel.id != interaction.channel.id:
                        sent = await interaction.channel.send(message)
                    else:
                        raise

                if sent and vouch_id:
                    try:
                        await set_vouch_message(vouch_id, sent.id, sent.channel.id)
                    except Exception as e:
                        print(f"⚠️ set_vouch_message: {e}")

                # Notify requester
                embed = _success_embed(
                    "Vouch Approved",
                    f"Your vouch request for {target_member.mention} as **{self.role_name}** was **approved** by {self.supervisor.mention}.\nVouch ID: `{vouch_id}`"
                )
                await self.requester.send(embed=embed)

                # Update the DM embed
                embed = _vouch_embed(
                    "✅ Vouch Request — APPROVED",
                    f"Vouch for {target_member.mention} as **{self.role_name}** approved.",
                    color=discord.Color.green()
                )
                embed.add_field(name="Approved by", value=self.supervisor.mention, inline=True)
                await interaction.message.edit(embed=embed, view=self)

            except Exception as e:
                print(f"❌ Vouch processing failed: {e}")
                import traceback
                traceback.print_exc()
                await self.requester.send(f"❌ Error processing vouch: {e}")

        else:
            # Rejected
            embed = _error_embed(
                "Vouch Request Rejected",
                f"Your vouch request for {target_member.mention} as **{self.role_name}** was **rejected** by {self.supervisor.mention}.\n**Reason:** {reject_reason}"
            )
            await self.requester.send(embed=embed)

            # Update the DM embed
            embed = _vouch_embed(
                "❌ Vouch Request — REJECTED",
                f"Vouch for {target_member.mention} as **{self.role_name}** rejected.\n**Reason:** {reject_reason}",
                color=discord.Color.red()
            )
            embed.add_field(name="Rejected by", value=self.supervisor.mention, inline=True)
            await interaction.message.edit(embed=embed, view=self)

    async def _remove_lower_roles(self, member: discord.Member, new_role_name: str):
        """Remove lower staff roles when vouching to a higher role."""
        new_key = display_to_role_key(new_role_name)
        if not new_key:
            return
        new_rank = role_rank(new_key)

        to_remove = []
        for key in ROLE_HIERARCHY:
            if role_rank(key) < new_rank:
                role = find_guild_role(member.guild, key)
                if role and role in member.roles:
                    to_remove.append(role)

        if to_remove:
            try:
                await member.remove_roles(*to_remove, reason=f"Vouch to {new_role_name} — removing lower roles")
            except Exception as e:
                print(f"⚠️ Could not remove lower roles: {e}")


class RejectReasonModal(discord.ui.Modal, title="Reject Vouch Request"):
    reason = discord.ui.TextInput(
        label="Rejection reason",
        style=discord.TextStyle.paragraph,
        placeholder="Enter the reason for rejecting this vouch request...",
        required=True,
        max_length=500,
    )

    def __init__(self, view: VouchRequestView):
        super().__init__()
        self.view = view

    async def on_submit(self, interaction: discord.Interaction):
        reject_reason = str(self.reason.value).strip()
        if not reject_reason:
            return await interaction.response.send_message("Reason is required.", ephemeral=True)

        # Disable buttons
        for child in self.view.children:
            child.disabled = True

        await interaction.response.edit_message(view=self.view)
        await self.view._process_vouch(interaction, accepted=False, reject_reason=reject_reason)


# ─── Main Vouch Command Setup ────────────────────────────────────────────

def setup(bot: commands.Bot) -> None:
    global vouch_check_task, integrity_check_task

    @tasks.loop(minutes=30)
    async def check_due_vouches():
        due = await get_due_vouches()
        if not due:
            return

        for v in due:
            vouch_id, user_id, role_name, vouched_by, supervisor_id, timestamp, next_vouch_ts, notified = v[:8]
            supervisor = bot.get_user(supervisor_id)
            if supervisor is None:
                try:
                    supervisor = await bot.fetch_user(supervisor_id)
                except Exception:
                    supervisor = None

            if supervisor:
                try:
                    embed = _vouch_embed(
                        "⏰ Vouch Time Reached",
                        (
                            f"The minimum vouch period for <@{user_id}> as **{role_name}** has passed.\n\n"
                            f"This is **not** an automatic promotion — please review their **activity, "
                            f"behavior, and performance** during this period before deciding on the next vouch.\n\n"
                            f"**Vouch ID:** `{vouch_id}`"
                        ),
                        color=discord.Color.gold(),
                    )
                    embed.set_footer(text="BRSQ Multitool • Vouch reminder")
                    await supervisor.send(embed=embed)
                    print(f"📩 Sent vouch reminder to {supervisor} about {user_id}")
                except discord.Forbidden as e:
                    err_str = str(e)
                    if "50278" in err_str or "Cannot send messages to this user" in err_str or "no mutual guilds" in err_str:
                        pass
                    else:
                        print(f"⚠️ Could not DM supervisor {supervisor_id}: {e}")
                except Exception as e:
                    err_str = str(e)
                    if "50278" in err_str or "Cannot send messages to this user" in err_str or "no mutual guilds" in err_str:
                        pass
                    else:
                        print(f"⚠️ Could not DM supervisor {supervisor_id}: {e}")

            await mark_vouch_notified(vouch_id)

    @check_due_vouches.before_loop
    async def before_check_due_vouches():
        await bot.wait_until_ready()
        print("▶️  Timer started: Vouch expiry checker (every 30 min)")

    @tasks.loop(time=dt_time(hour=0, minute=0))
    async def check_vouch_integrity():
        """If member left the server or lost the staff role — deactivate vouch and log to demote channel."""
        guild = bot.get_guild(GUILD_ID) if GUILD_ID else (bot.guilds[0] if bot.guilds else None)
        if not guild:
            return

        active = await get_all_active_vouches()
        demote_ch = bot.get_channel(DEMOTE_CHANNEL_ID) if DEMOTE_CHANNEL_ID else None

        for row in active:
            internal_id = row["id"] if isinstance(row, dict) else row[0]
            public_code = (row.get("vouch_code") if isinstance(row, dict) else None) or str(internal_id)
            user_id = row["user_id"] if isinstance(row, dict) else row[1]
            role_name = row["role_name"] if isinstance(row, dict) else row[2]
            member = guild.get_member(user_id)
            role_key = display_to_role_key(role_name)
            guild_role = find_guild_role(guild, role_key) if role_key else None

            if member is None:
                await deactivate_vouch_by_id(internal_id)
                if demote_ch:
                    embed = _warning_embed(
                        "🚪 Left Server",
                        (
                            f"<@{user_id}> left the server.\n"
                            f"Active vouch **{role_name}** (`{public_code}`) has been deactivated."
                        ),
                    )
                    embed.set_footer(text="BRSQ Multitool • Auto integrity check")
                    try:
                        await demote_ch.send(embed=embed)
                    except Exception:
                        pass
                print(f"🚪 Deactivated vouch {public_code}: user {user_id} left server")
                continue

            if guild_role and guild_role not in member.roles:
                # On Vacation staff roles are intentionally removed — keep vouch active
                if await is_user_inactive(user_id, "Vacation"):
                    continue

                # A missing old role is not a demotion when the member already
                # has a higher staff role. This happens after a promotion or
                # when another tool replaces the old role.
                current_key = get_highest_staff_key(member)
                if (
                    role_key
                    and current_key
                    and role_rank(current_key) > role_rank(role_key)
                ):
                    await deactivate_vouch_by_id(internal_id)
                    print(
                        f"⬆️ Deactivated old vouch {public_code}: "
                        f"user {user_id} now has {current_key}"
                    )
                    continue

                await deactivate_vouch_by_id(internal_id)
                if demote_ch:
                    embed = _warning_embed(
                        "🛠️ Manual Role Removal",
                        (
                            f"{member.mention} no longer has **{role_name}**.\n"
                            f"Active vouch (`{public_code}`) deactivated — role was removed outside the bot "
                            f"(manual removal or another tool)."
                        ),
                    )
                    embed.set_footer(text="BRSQ Multitool • Auto integrity check")
                    try:
                        await demote_ch.send(embed=embed)
                    except Exception:
                        pass
                print(f"🛠️ Deactivated vouch {public_code}: role missing for {user_id}")

    @check_vouch_integrity.before_loop
    async def before_integrity():
        await bot.wait_until_ready()
        print("▶️  Timer started: Vouch integrity checker (daily at 00:00)")

    @tasks.loop(count=1)
    async def backfill_vouch_messages():
        """Rebuild active vouch messages: template + duration + lang from DB/message/roles."""
        import asyncio as _asyncio
        import re as _re
        await bot.wait_until_ready()
        if not VOUCH_CHANNEL_ID:
            return
        ch = bot.get_channel(VOUCH_CHANNEL_ID)
        if not ch:
            return

        active = await get_all_active_vouches()
        if not active:
            print("ℹ️  No active vouches to refresh")
            return

        guild = ch.guild or (bot.get_guild(GUILD_ID) if GUILD_ID else None)

        def _lang_from_content(content: str) -> str:
            m = _re.search(r"Lang\*?\*?\s*[—\-:]+\s*\*?\*?(RU|ENG)\b", content or "", _re.I)
            return m.group(1).upper() if m else "—"

        async def _lang_from_member(uid: int) -> str:
            if not uid or not guild:
                return "—"
            member = guild.get_member(uid)
            if member is None:
                try:
                    member = await guild.fetch_member(uid)
                except Exception:
                    return "—"
            if member is None:
                return "—"
            try:
                from config import (
                    RU_STAFF_ROLE_ID, ENG_STAFF_ROLE_ID,
                    RU_MODERATOR_ROLE_ID, ENG_MODERATOR_ROLE_ID,
                )
            except Exception:
                return "—"
            ids = {r.id for r in member.roles}
            has_ru = bool(
                (RU_STAFF_ROLE_ID and RU_STAFF_ROLE_ID in ids)
                or (RU_MODERATOR_ROLE_ID and RU_MODERATOR_ROLE_ID in ids)
            )
            has_eng = bool(
                (ENG_STAFF_ROLE_ID and ENG_STAFF_ROLE_ID in ids)
                or (ENG_MODERATOR_ROLE_ID and ENG_MODERATOR_ROLE_ID in ids)
            )
            if not has_ru and not has_eng:
                for r in member.roles:
                    n = (r.name or "").lower()
                    if "ru" in n and ("staff" in n or "mod" in n):
                        has_ru = True
                    if ("eng" in n or "english" in n) and ("staff" in n or "mod" in n):
                        has_eng = True
            if has_ru and not has_eng:
                return "RU"
            if has_eng and not has_ru:
                return "ENG"
            if has_ru:
                return "RU"
            if has_eng:
                return "ENG"
            return "—"

        async def _resolve_lang(row: dict, content: str = "") -> str:
            stored = (row.get("lang") or "").strip().upper()
            if stored in ("RU", "ENG"):
                return stored
            from_msg = _lang_from_content(content)
            if from_msg in ("RU", "ENG"):
                return from_msg
            return await _lang_from_member(row.get("user_id"))

        def _build_from_row(row: dict, lang_label: str = "—", member_mention: Optional[str] = None, supervisor_mention: Optional[str] = None) -> str:
            code = row.get("vouch_code") or str(row["id"])
            role_name = row.get("role_name") or "?"
            key = display_to_role_key(role_name)
            rule = PROMOTION_RULES.get(key) if key else None
            if rule:
                dur = format_duration_text(rule["months"], rule["days"], rule.get("seconds", 0))
            else:
                dur = "X"
            next_ts = row.get("next_vouch_timestamp")
            if next_ts:
                next_text = datetime.fromtimestamp(int(next_ts)).strftime("%d.%m.%Y %H:%M:%S")
            else:
                next_text = "X"
            days_removed = row.get("days_removed") or 0
            uid = row.get("user_id")
            sid = row.get("supervisor_id")
            if not member_mention:
                member_mention = f"<@{uid}>"
            if not supervisor_mention:
                supervisor_mention = f"<@{sid}>" if sid else "—"
            return format_vouch_message(
                member_mention, role_name, lang_label, dur, next_text,
                supervisor_mention, code, days_removed=days_removed,
            )

        updated = 0
        EDIT_COOLDOWN = 3.5  # seconds between Discord message edits (avoid 429)

        async def _safe_edit(msg: discord.Message, new_content: str) -> bool:
            """Edit with cooldown + retry on rate limit."""
            for attempt in range(4):
                try:
                    await msg.edit(content=new_content)
                    await _asyncio.sleep(EDIT_COOLDOWN)
                    return True
                except discord.HTTPException as e:
                    retry_after = getattr(e, "retry_after", None)
                    if e.status == 429 or (retry_after is not None):
                        wait = float(retry_after) if retry_after else (EDIT_COOLDOWN * (attempt + 2))
                        print(f"  ⏳ rate limited, wait {wait:.1f}s")
                        await _asyncio.sleep(wait)
                        continue
                    print(f"⚠️ edit {msg.id}: {e}")
                    await _asyncio.sleep(EDIT_COOLDOWN)
                    return False
                except Exception as e:
                    print(f"⚠️ edit {msg.id}: {e}")
                    await _asyncio.sleep(EDIT_COOLDOWN)
                    return False
            return False

        by_msg = {}
        for r in active:
            mid, cid = r.get("message_id"), r.get("channel_id")
            if mid and cid:
                by_msg[(cid, mid)] = r

        # 1) Known messages
        for (cid, mid), row in list(by_msg.items()):
            channel = bot.get_channel(cid) or ch
            try:
                msg = await channel.fetch_message(mid)
                content = msg.content or ""
                lang = await _resolve_lang(row, content)
                if lang in ("RU", "ENG"):
                    try:
                        await set_vouch_lang(row["id"], lang)
                    except Exception:
                        pass
                m_all = _re.findall(r"<@!?\d+>", content)
                mm = m_all[0] if m_all else f"<@{row['user_id']}>"
                sm = m_all[-1] if len(m_all) >= 2 else None
                new_content = _build_from_row(row, lang_label=lang, member_mention=mm, supervisor_mention=sm)
                if new_content != content:
                    if await _safe_edit(msg, new_content):
                        updated += 1
                else:
                    await _asyncio.sleep(0.35)  # light pause even on skip (fetch traffic)
            except Exception as e:
                print(f"⚠️ Could not refresh vouch msg {mid}: {e}")
                await _asyncio.sleep(0.5)

        # 2) History for active without message_id
        need = [r for r in active if not r.get("message_id")]
        pending = {}
        for r in need:
            pending.setdefault(r["user_id"], []).append(r)

        try:
            async for msg in ch.history(limit=500):
                if not msg.author.bot:
                    continue
                content = msg.content or ""
                if "Vouched" not in content and "Demoted" not in content:
                    continue
                for uid, rows in list(pending.items()):
                    if f"<@{uid}>" not in content and f"<@!{uid}>" not in content:
                        continue
                    matched = None
                    low = content.lower()
                    for r in rows:
                        rn = (r.get("role_name") or "").lower()
                        short = rn.split("|")[0].strip()
                        if (rn and rn in low) or (short and short in low):
                            matched = r
                            break
                    if not matched and len(rows) == 1:
                        matched = rows[0]
                    if not matched:
                        continue
                    try:
                        lang = await _resolve_lang(matched, content)
                        if lang in ("RU", "ENG"):
                            try:
                                await set_vouch_lang(matched["id"], lang)
                            except Exception:
                                pass
                        m_all = _re.findall(r"<@!?\d+>", content)
                        mm = m_all[0] if m_all else f"<@{uid}>"
                        sm = m_all[-1] if len(m_all) >= 2 else None
                        new_content = _build_from_row(matched, lang_label=lang, member_mention=mm, supervisor_mention=sm)
                        if new_content != content:
                            if await _safe_edit(msg, new_content):
                                updated += 1
                        else:
                            await _asyncio.sleep(0.35)
                        await set_vouch_message(matched["id"], msg.id, msg.channel.id)
                        rows.remove(matched)
                        if not rows:
                            pending.pop(uid, None)
                    except Exception as e:
                        print(f"⚠️ Backfill edit failed: {e}")
                if not pending:
                    break
        except Exception as e:
            print(f"⚠️ Vouch message backfill error: {e}")

        print(f"✅ Refreshed / backfilled {updated} vouch message(s)")

    @backfill_vouch_messages.before_loop
    async def before_backfill():
        await bot.wait_until_ready()

    vouch_check_task = check_due_vouches
    integrity_check_task = check_vouch_integrity
    globals()["backfill_task"] = backfill_vouch_messages

    @bot.command(name="vouch")
    async def vouch(ctx, member: discord.Member = None, *raw_args):
        # Check if user can directly vouch (Extra Wing+, Co-owners, Owners, Bot Owner)
        if not can_vouch(ctx.author):
            await delete_command(ctx)
            # User cannot directly vouch - send request to supervisor
            if member is None:
                return await ctx.send(embed=_info_embed(
                    "Command Guide: `-vouch`",
                    "Vouch a staff member for a promotion / role.\n⚠️ Role is a **text alias**, not a role mention — this avoids pinging the whole role.\nYou can only vouch up to **your own rank** (bot owner: any rank).\n\n**Note:** Only **Extra Wing+** (or Owners/Co-owners) can directly vouch.\nOthers must send a request to their supervisor."
                ), delete_after=DELAY_HELP)

            # Send request to supervisor
            await _send_vouch_request(ctx, member, raw_args)
            return

        # User can directly vouch - proceed with normal vouch flow
        await _process_direct_vouch(ctx, member, raw_args)

    async def _send_vouch_request(ctx, member: discord.Member, raw_args):
        """Send a vouch request to the user's supervisor."""
        # Parse arguments to get role and other details
        LANG_MAP = {
            "ru": True, "rus": True, "russian": True, "рус": True, "ру": True,
            "eng": False, "en": False, "english": False, "англ": False,
        }

        role_arg = None
        supervisor_member = None
        force_ru = None
        unknown_tokens = []

        for token in raw_args:
            if isinstance(token, discord.Member):
                supervisor_member = token
                continue
            text_tok = str(token).strip()
            cleaned = text_tok.replace("<@", "").replace("!", "").replace(">", "")
            if cleaned.isdigit():
                m = ctx.guild.get_member(int(cleaned))
                if m:
                    supervisor_member = m
                    continue
            low = text_tok.lower().replace("-", "").replace("_", "")
            if low in LANG_MAP:
                force_ru = LANG_MAP[low]
                continue
            key = resolve_role_key(text_tok, allow_default=False)
            if key is not None:
                if role_arg is None:
                    role_arg = text_tok
                continue
            unknown_tokens.append(text_tok)

        if unknown_tokens:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Unknown Argument", f"Unknown: `{', '.join(unknown_tokens)}`."), delete_after=DELAY_ERROR)

        role_key = resolve_role_key(role_arg)
        if role_key is None:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Unknown Role", f"Unknown role alias: `{role_arg}`."), delete_after=DELAY_ERROR)

        role_name_display = ROLE_DISPLAY_NAMES[role_key]

        # Check rank permission (user can only vouch up to their own rank)
        if not is_owner(ctx.author):
            author_key = get_highest_staff_key(ctx.author)
            if author_key is None:
                await delete_command(ctx)
                return await ctx.send(embed=_error_embed("No Staff Rank", "You have no recognized staff role to vouch with."), delete_after=DELAY_ERROR)
            if role_rank(role_key) > role_rank(author_key):
                await delete_command(ctx)
                return await ctx.send(embed=_error_embed("Rank Too High", f"You can only vouch up to **your own rank** ({ROLE_DISPLAY_NAMES[author_key]}).\nRequested: **{role_name_display}**."), delete_after=DELAY_ERROR)

        is_high_rank = role_rank(role_key) >= role_rank(HIGH_STAFF_MIN_KEY)
        if force_ru is None and not is_high_rank:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Language Required", "Specify **ru** or **eng** after the role / supervisor.\nExample: `-vouch @user mod ru` or `-vouch @user hmod @supervisor eng`\n\nLanguage is optional only for **Head Administrator** and above."), delete_after=DELAY_ERROR)

        # Find user's supervisor
        active_vouch = await get_last_active_vouch(member.id)
        if active_vouch:
            supervisor_id = active_vouch.get("supervisor_id")
            if supervisor_id:
                supervisor_member = ctx.guild.get_member(supervisor_id)
                if not supervisor_member:
                    try:
                        supervisor_member = await ctx.guild.fetch_member(supervisor_id)
                    except Exception:
                        pass

        if not supervisor_member:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("No Supervisor", f"{member.mention} has no assigned supervisor. Cannot send vouch request."), delete_after=DELAY_ERROR)

        if supervisor_member.id == ctx.author.id and not is_owner(ctx.author):
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Self-Vouch Blocked", "You cannot vouch yourself."), delete_after=DELAY_ERROR)

        # Check if supervisor can actually approve (must be Extra Wing+ or owner/co-owner)
        if not is_supervisor_or_above(supervisor_member):
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Invalid Supervisor", f"Assigned supervisor {supervisor_member.mention} is not authorized to approve vouches."), delete_after=DELAY_ERROR)

        await delete_command(ctx)

        # Compute vouch details
        duration_text, next_vouch_text, next_vouch_ts = compute_next_vouch(role_key)

        carried_days = 0
        try:
            credit = await get_vouch_day_credit(member.id)
            if credit > 0 and next_vouch_ts:
                now_ts = int(datetime.utcnow().timestamp())
                projected = int(next_vouch_ts) - int(credit) * 86400
                if projected >= now_ts:
                    next_vouch_ts = projected
                    carried_days = int(credit)
                    await set_vouch_day_credit(member.id, 0)
                else:
                    overflow_sec = now_ts - projected
                    ov = max(0, int(overflow_sec // 86400))
                    carried_days = max(0, int(credit) - ov)
                    next_vouch_ts = now_ts
                    await set_vouch_day_credit(member.id, ov)
                next_vouch_text = datetime.fromtimestamp(int(next_vouch_ts)).strftime("%d.%m.%Y %H:%M:%S")
        except Exception as e:
            print(f"⚠️ vouch day credit apply: {e}")
            carried_days = 0

        if force_ru is True:
            lang_label = "RU"
        elif force_ru is False:
            lang_label = "ENG"
        else:
            lang_label = "—"

        # Send request to supervisor via DM
        try:
            embed = _vouch_embed(
                "📩 Vouch Request",
                (
                    f"**{ctx.author.mention}** requested a vouch for **{member.mention}**.\n\n"
                    f"**Role:** {role_name_display}\n"
                    f"**Language:** {lang_label}\n"
                    f"**Duration:** {duration_text}\n"
                    f"**Next Vouch:** {next_vouch_text}"
                ),
                color=discord.Color.gold()
            )
            embed.set_thumbnail(url=member.display_avatar.url)
            embed.set_footer(text=f"Requester: {ctx.author} ({ctx.author.id}) | Target: {member} ({member.id})")

            view = VouchRequestView(
                requester=ctx.author,
                target=member,
                role_name=role_name_display,
                supervisor=supervisor_member,
                lang_label=lang_label,
                duration_text=duration_text,
                next_vouch_ts=next_vouch_ts,
                force_ru=force_ru,
                carried_days=carried_days,
            )

            await supervisor_member.send(embed=embed, view=view)

            # Confirm to requester
            embed = _info_embed(
                "📨 Vouch Request Sent",
                f"Your vouch request for {member.mention} as **{role_name_display}** has been sent to **{supervisor_member.mention}** for approval."
            )
            await ctx.send(embed=embed, ephemeral=True)

        except discord.Forbidden:
            await ctx.send(embed=_error_embed("DM Failed", f"Could not DM {supervisor_member.mention}. They may have DMs disabled."), delete_after=DELAY_ERROR)
        except Exception as e:
            print(f"❌ Failed to send vouch request: {e}")
            await ctx.send(embed=_error_embed("Error", f"Failed to send vouch request: {e}"), delete_after=DELAY_ERROR)

    async def _process_direct_vouch(ctx, member: discord.Member, raw_args):
        """Process a direct vouch (for Extra Wing+ users)."""
        if not await guard_command(ctx, "vouch"):
            return

        if not check_vouch_channel(ctx):
            channel = bot.get_channel(VOUCH_CHANNEL_ID)
            mention = channel.mention if channel else f"<#{VOUCH_CHANNEL_ID}>"
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Wrong Channel", f"This command can only be used in {mention}"), delete_after=DELAY_ERROR)

        if member is None:
            embed = _info_embed(
                "Command Guide: `-vouch`",
                "Vouch a staff member for a promotion / role.\n⚠️ Role is a **text alias**, not a role mention — this avoids pinging the whole role.\nYou can only vouch up to **your own rank** (bot owner: any rank)."
            )
            embed.add_field(
                name="Usage",
                value=(
                    "```\n"
                    "-vouch @user ru\n"
                    "  → Trial Moderator + RU Staff/Mod\n\n"
                    "-vouch @user mod eng\n"
                    "  → role + ENG Staff/Mod\n\n"
                    "-vouch @user hmod @supervisor ru\n"
                    "  → role + supervisor + language\n\n"
                    "-vouch @user hadmin\n"
                    "  → Head Admin+ (language optional)\n"
                    "```"
                ),
                inline=False,
            )
            embed.add_field(
                name="Language (ru / eng)",
                value=(
                    "```\n"
                    "Required below Head Administrator.\n"
                    "Optional for Head Admin / Wings / Dictator / Dev.\n"
                    "Order: @user [role] [@supervisor] ru|eng\n"
                    "```"
                ),
                inline=False,
            )
            embed.add_field(
                name="Role aliases",
                value=f"```\n{format_alias_groups()}\n```",
                inline=False,
            )
            embed.set_footer(text="BRSQ Multitool • Protection: no self-vouch, no duplicate active role")
            await delete_command(ctx)
            return await ctx.send(embed=embed, delete_after=DELAY_HELP)

        if member.id == ctx.author.id and not is_owner(ctx.author):
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Self-Vouch Blocked", "You cannot vouch yourself."), delete_after=DELAY_ERROR)

        LANG_MAP = {
            "ru": True, "rus": True, "russian": True, "рус": True, "ру": True,
            "eng": False, "en": False, "english": False, "англ": False,
        }

        role_arg = None
        supervisor_member = None
        force_ru = None
        unknown_tokens = []

        for token in raw_args:
            if isinstance(token, discord.Member):
                supervisor_member = token
                continue
            text_tok = str(token).strip()
            cleaned = text_tok.replace("<@", "").replace("!", "").replace(">", "")
            if cleaned.isdigit():
                m = ctx.guild.get_member(int(cleaned))
                if m:
                    supervisor_member = m
                    continue
            low = text_tok.lower().replace("-", "").replace("_", "")
            if low in LANG_MAP:
                force_ru = LANG_MAP[low]
                continue
            key = resolve_role_key(text_tok, allow_default=False)
            if key is not None:
                # First role wins — later tokens like "Moderator" in "Trial Moderator" must not override
                if role_arg is None:
                    role_arg = text_tok
                continue
            unknown_tokens.append(text_tok)

        if unknown_tokens:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Unknown Argument", f"Unknown: `{', '.join(unknown_tokens)}`."), delete_after=DELAY_ERROR)

        role_key = resolve_role_key(role_arg)
        if role_key is None:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Unknown Role", f"Unknown role alias: `{role_arg}`."), delete_after=DELAY_ERROR)

        role_name_display = ROLE_DISPLAY_NAMES[role_key]

        # Auto-fill supervisor from existing vouch if not provided
        if supervisor_member is None:
            active_vouch = await get_last_active_vouch(member.id)
            if active_vouch:
                supervisor_id = active_vouch.get("supervisor_id")
                if supervisor_id:
                    supervisor_member = ctx.guild.get_member(supervisor_id)
                    if not supervisor_member:
                        try:
                            supervisor_member = await ctx.guild.fetch_member(supervisor_id)
                        except Exception:
                            pass

        # Validate supervisor change: only Extra Wing+, Co-owners, Owners, Bot Owner can change supervisor
        if supervisor_member is not None:
            active_vouch = await get_last_active_vouch(member.id)
            if active_vouch:
                existing_supervisor_id = active_vouch.get("supervisor_id")
                if existing_supervisor_id and existing_supervisor_id != supervisor_member.id:
                    # User is trying to change supervisor
                    can_change = False
                    if is_owner(ctx.author):
                        can_change = True
                    else:
                        try:
                            from config import OWNER_ROLE_IDS, CO_OWNER_ROLE_IDS
                            if any(r.id in (OWNER_ROLE_IDS or []) for r in ctx.author.roles):
                                can_change = True
                            if any(r.id in (CO_OWNER_ROLE_IDS or []) for r in ctx.author.roles):
                                can_change = True
                        except Exception:
                            pass
                        key = get_highest_staff_key(ctx.author)
                        if key and role_rank(key) >= role_rank("extra wing"):
                            can_change = True

                    if not can_change:
                        # Keep existing supervisor
                        existing_supervisor = ctx.guild.get_member(existing_supervisor_id)
                        if existing_supervisor:
                            supervisor_member = existing_supervisor
                        else:
                            try:
                                supervisor_member = await ctx.guild.fetch_member(existing_supervisor_id)
                            except Exception:
                                pass

        if supervisor_member is None:
            supervisor_member = ctx.author

        # Max rank = own rank (owner unrestricted)
        if not is_owner(ctx.author):
            author_key = get_highest_staff_key(ctx.author)
            if author_key is None:
                await delete_command(ctx)
                return await ctx.send(embed=_error_embed("No Staff Rank", "You have no recognized staff role to vouch with."), delete_after=DELAY_ERROR)
            if role_rank(role_key) > role_rank(author_key):
                await delete_command(ctx)
                return await ctx.send(embed=_error_embed("Rank Too High", f"You can only vouch up to **your own rank** ({ROLE_DISPLAY_NAMES[author_key]}).\nRequested: **{role_name_display}**."), delete_after=DELAY_ERROR)

        is_high_rank = role_rank(role_key) >= role_rank(HIGH_STAFF_MIN_KEY)
        if force_ru is None and not is_high_rank:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Language Required", "Specify **ru** or **eng** after the role / supervisor.\nExample: `-vouch @user mod ru` or `-vouch @user hmod @supervisor eng`\n\nLanguage is optional only for **Head Administrator** and above."), delete_after=DELAY_ERROR)

        # Deactivate lower vouches
        active_vouches = await get_all_active_vouches()
        for old_vouch in active_vouches:
            if old_vouch.get("user_id") != member.id:
                continue
            old_key = display_to_role_key(old_vouch.get("role_name"))
            if old_key and role_rank(old_key) < role_rank(role_key):
                await deactivate_vouch_by_id(old_vouch["id"])

        if await has_active_vouch_for_role(member.id, role_name_display):
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Duplicate Vouch", f"{member.mention} already has an **active** vouch for **{role_name_display}**.\nDemote them first (`-demote`) before vouching the same role again."), delete_after=DELAY_ERROR)

        await delete_command(ctx)

        try:
            guild_role = find_guild_role(ctx.guild, role_key)
            duration_text, next_vouch_text, next_vouch_ts = compute_next_vouch(role_key)
            print(f"📋 Vouch duration for {role_key}: {duration_text} → {next_vouch_text}")

            carried_days = 0
            try:
                credit = await get_vouch_day_credit(member.id)
                if credit > 0 and next_vouch_ts:
                    now_ts = int(datetime.utcnow().timestamp())
                    projected = int(next_vouch_ts) - int(credit) * 86400
                    if projected >= now_ts:
                        next_vouch_ts = projected
                        carried_days = int(credit)
                        await set_vouch_day_credit(member.id, 0)
                    else:
                        overflow_sec = now_ts - projected
                        ov = max(0, int(overflow_sec // 86400))
                        carried_days = max(0, int(credit) - ov)
                        next_vouch_ts = now_ts
                        await set_vouch_day_credit(member.id, ov)
                    next_vouch_text = datetime.fromtimestamp(int(next_vouch_ts)).strftime("%d.%m.%Y %H:%M:%S")
                    print(f"ℹ️ Applied vouch day credit: {carried_days}d for user {member.id}")
            except Exception as e:
                print(f"⚠️ vouch day credit apply: {e}")
                carried_days = 0

            # Remove lower roles
            await _remove_lower_roles(member, role_name_display)

            if guild_role:
                try:
                    await member.add_roles(guild_role, reason=f"Vouched by {ctx.author}")
                except discord.Forbidden:
                    await ctx.send(embed=_warning_embed("Role Assignment Failed", f"Could not assign **{role_name_display}** to {member.mention}.\nBot role must be **above** the target role and need Manage Roles."), delete_after=DELAY_ERROR)
                except Exception as e:
                    print(f"⚠️ add_roles error: {e}")
            else:
                await ctx.send(embed=_warning_embed("Role Not Found", f"Role **{role_name_display}** not found on the server.\nCreate a role named exactly like the display name (e.g. `High Influence | Высокое влияние`) or matching the key."), delete_after=DELAY_ERROR)

            try:
                await sync_auxiliary_roles(
                    member, role_key,
                    reason=f"Vouch → {role_name_display}",
                    force_ru=force_ru,
                )
            except Exception as e:
                print(f"⚠️ sync_auxiliary_roles: {e}")

            if force_ru is True:
                lang_label = "RU"
            elif force_ru is False:
                lang_label = "ENG"
            else:
                lang_label = "—"

            vouch_id = await add_vouch(
                user_id=member.id,
                role_name=role_name_display,
                vouched_by=ctx.author.id,
                supervisor_id=supervisor_member.id,
                next_vouch_timestamp=next_vouch_ts,
                lang=lang_label if lang_label in ("RU", "ENG") else None,
                days_removed=carried_days,
            )
            if not vouch_id:
                raise RuntimeError("add_vouch returned empty id — check DB schema / connection")

            try:
                if await is_user_inactive(member.id, "Vacation"):
                    await pause_vouch_timers(member.id)
            except Exception as e:
                print(f"⚠️ pause_vouch_timers: {e}")

            message = format_vouch_message(
                member.mention, role_name_display, lang_label,
                duration_text, next_vouch_text, supervisor_member.mention, vouch_id,
                days_removed=carried_days,
            )

            channel = bot.get_channel(VOUCH_CHANNEL_ID) if VOUCH_CHANNEL_ID else None
            if channel is None:
                channel = ctx.channel

            sent = None
            try:
                sent = await channel.send(message)
            except discord.Forbidden:
                # Fallback to current channel if vouch channel is not writable
                if channel.id != ctx.channel.id:
                    sent = await ctx.send(message)
                else:
                    raise
            except Exception:
                raise

            if sent and vouch_id:
                try:
                    await set_vouch_message(vouch_id, sent.id, sent.channel.id)
                except Exception as e:
                    print(f"⚠️ set_vouch_message: {e}")

            if channel and channel.id != ctx.channel.id:
                confirm = _success_embed(
                    "Vouch Sent",
                    f"{member.mention} vouched for **{role_name_display}** in {channel.mention}\nVouch ID: `{vouch_id}`"
                )
                await ctx.send(embed=confirm, delete_after=DELAY_CONFIRM)
        except Exception as e:
            print(f"❌ vouch failed: {e}")
            import traceback
            traceback.print_exc()
            try:
                await ctx.send(embed=_error_embed("Vouch Failed", f"Could not complete vouch for {member.mention}.\n```{type(e).__name__}: {e}```"), delete_after=DELAY_ERROR)
            except Exception:
                pass

    async def _remove_lower_roles(member: discord.Member, new_role_name: str):
        """Remove lower staff roles when vouching to a higher role."""
        new_key = display_to_role_key(new_role_name)
        if not new_key:
            return
        new_rank = role_rank(new_key)

        to_remove = []
        for key in ROLE_HIERARCHY:
            if role_rank(key) < new_rank:
                role = find_guild_role(member.guild, key)
                if role and role in member.roles:
                    to_remove.append(role)

        if to_remove:
            try:
                await member.remove_roles(*to_remove, reason=f"Vouch to {new_role_name} — removing lower roles")
            except Exception as e:
                print(f"⚠️ Could not remove lower roles: {e}")

    @vouch.error
    async def vouch_error(ctx, error):
        await delete_command(ctx)
        if isinstance(error, commands.MemberNotFound):
            await ctx.send(embed=_error_embed("Member Not Found", f"Member not found: `{error.argument}`"), delete_after=DELAY_ERROR)
        elif isinstance(error, commands.BadArgument):
            await ctx.send(embed=_error_embed("Invalid Arguments", "Use `-vouch @user [role_alias] [@supervisor] ru|eng`"), delete_after=DELAY_ERROR)

    @bot.command(name="rmdays")
    async def rmdays(ctx, target: str = None, days: int = None):
        """-rmdays <vouchID|@user|nick> <days> — subtract days from promotion wait (Wings+)."""
        if not await guard_command(ctx, "destructive"):
            return
        if not is_wing_or_above(ctx.author):
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Permission Denied", "Only **Wings and above** (or bot owner) can use `-rmdays`."), delete_after=DELAY_ERROR)

        if target is None or days is None:
            await delete_command(ctx)
            return await ctx.send(embed=_info_embed(
                "Command Guide: `-rmdays`",
                "Remove days from a promotion countdown (makes next vouch sooner).\n```\n-rmdays <vouchID> <days>\n-rmdays @user <days>\n-rmdays nick <days>\n```\nExample: `-rmdays V_20260817_a1b2c3d 3` or `-rmdays @Markus 3`"
            ), delete_after=DELAY_HELP)

        if days <= 0:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Invalid Days", "Days must be a positive integer."), delete_after=DELAY_ERROR)

        row = None
        vouch_id = None

        # Resolve target: vouch code, mention, user id, or nickname
        target_raw = str(target).strip()
        # 1) direct vouch id
        row = await get_vouch_by_id(target_raw)
        if row:
            vouch_id = target_raw
        else:
            # 2) member mention / id / nick
            member = None
            if ctx.message.mentions:
                member = ctx.message.mentions[0]
            else:
                # try id
                try:
                    uid = int(target_raw.strip("<@!>"))
                    member = ctx.guild.get_member(uid)
                except Exception:
                    member = None
                if member is None:
                    # nickname / display name search (case-insensitive)
                    needle = target_raw.lower()
                    matches = [
                        m for m in ctx.guild.members
                        if (m.display_name and m.display_name.lower() == needle)
                        or (m.name and m.name.lower() == needle)
                        or (getattr(m, "global_name", None) and str(m.global_name).lower() == needle)
                    ]
                    if len(matches) == 1:
                        member = matches[0]
                    elif len(matches) > 1:
                        await delete_command(ctx)
                        return await ctx.send(embed=_error_embed("Ambiguous Nickname", f"Several members match `{target_raw}`. Use @mention or vouch ID."), delete_after=DELAY_ERROR)

            if member is None:
                await delete_command(ctx)
                return await ctx.send(embed=_error_embed("Not Found", f"No vouch / staff member found for `{target_raw}`."), delete_after=DELAY_ERROR)

            from utils.staff_roles import is_staff_member
            if not is_staff_member(member):
                await delete_command(ctx)
                return await ctx.send(embed=_error_embed("Not Staff", f"{member.mention} is not a staff member."), delete_after=DELAY_ERROR)

            row = await get_last_active_vouch(member.id)
            if not row:
                await delete_command(ctx)
                return await ctx.send(embed=_error_embed("No Active Vouch", f"{member.mention} has no active vouch."), delete_after=DELAY_ERROR)

            vouch_id = row.get("vouch_code") or row.get("id")
            # Prefer public code for updates
            if row.get("vouch_code"):
                vouch_id = row.get("vouch_code")
            else:
                vouch_id = str(row.get("id"))

        if not row:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Vouch Not Found", f"No vouch with ID `{target_raw}`."), delete_after=DELAY_ERROR)

        # Normalize row access
        def g(key, default=None):
            if isinstance(row, dict):
                return row.get(key, default)
            try:
                return row[key]
            except Exception:
                return default

        active = g("active", 1)
        next_ts = g("next_vouch_timestamp")
        message_id = g("message_id")
        channel_id = g("channel_id")
        days_removed_prev = g("days_removed") or 0
        role_name = g("role_name")
        user_id = g("user_id")
        supervisor_id = g("supervisor_id")
        public_code = g("vouch_code") or vouch_id

        if not active:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("Inactive Vouch", f"Vouch `{public_code}` is not active."), delete_after=DELAY_ERROR)

        if next_ts is None:
            await delete_command(ctx)
            return await ctx.send(embed=_error_embed("No Countdown", f"Vouch `{public_code}` has no next-vouch timestamp."), delete_after=DELAY_ERROR)

        now_ts = int(datetime.utcnow().timestamp())
        projected = int(next_ts) - int(days) * 86400
        if projected >= now_ts:
            new_next = projected
            applied = int(days)
            overflow = 0
        else:
            # Not enough days left on this vouch — carry rest to next -vouch
            new_next = now_ts
            overflow_sec = now_ts - projected
            overflow = max(0, int(overflow_sec // 86400))
            applied = max(0, int(days) - overflow)

        await update_vouch_next_timestamp(str(public_code), new_next, days_removed_add=applied)
        if overflow > 0:
            credit_total = await add_vouch_day_credit(int(user_id), overflow)
            print(f"ℹ️ rmdays overflow {overflow}d → credit user={user_id} balance={credit_total}")
        next_text = datetime.fromtimestamp(new_next).strftime("%d.%m.%Y %H:%M:%S")
        total_removed = int(days_removed_prev) + applied

        # Update original vouch message (date of next vouch)
        edited = False
        if message_id and channel_id:
            ch = bot.get_channel(int(channel_id))
            if ch:
                try:
                    msg = await ch.fetch_message(int(message_id))
                    member_obj = ctx.guild.get_member(int(user_id))
                    mention = member_obj.mention if member_obj else f"<@{user_id}>"
                    sup = ctx.guild.get_member(int(supervisor_id)) if supervisor_id else None
                    sup_m = sup.mention if sup else (f"<@{supervisor_id}>" if supervisor_id else "—")
                    key = display_to_role_key(role_name)
                    rule = PROMOTION_RULES.get(key) if key else None
                    if rule:
                        dur = format_duration_text(rule["months"], rule["days"], rule.get("seconds", 0))
                    else:
                        dur = "X"
                    lang_label = g("lang") or "—"
                    new_content = format_vouch_message(
                        mention, role_name, lang_label, dur, next_text, sup_m, public_code,
                        days_removed=total_removed,
                    )
                    await msg.edit(content=new_content)
                    edited = True
                except Exception as e:
                    print(f"⚠️ Could not edit vouch message {message_id}: {e}")

        await delete_command(ctx)
        embed = _success_embed(
            "Days Removed",
            (
                f"Removed **{days}** day(s) requested from vouch `{public_code}`.\n"
                f"**Applied to this vouch:** {applied} day(s)\n"
                + (f"**Carried to next vouch:** {overflow} day(s)\n" if overflow else "")
                + f"**Member:** <@{user_id}>\n"
                f"**New Next Vouch:** {next_text}\n"
                f"**Days removed on this vouch (total):** {total_removed}\n"
                f"Message updated: {'yes' if edited else 'no (edit manually if needed)'}"
            ),
        )
        await ctx.send(embed=embed, delete_after=DELAY_CONFIRM)

    @rmdays.error
    async def rmdays_error(ctx, error):
        await delete_command(ctx)
        if isinstance(error, commands.BadArgument):
            await ctx.send(embed=_error_embed("Invalid Arguments", "Use `-rmdays <vouchID|@user|nick> <days>` (e.g. `V_20260817_abc1234 3` or `@Markus 3`)."), delete_after=DELAY_ERROR)