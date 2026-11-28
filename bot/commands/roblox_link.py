"""Staff: -link / -unlink / -find / -search (profile links). Public messages avoid naming the platform."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Optional, Union

import aiohttp
import discord
from discord.ext import commands

from config import (
    OWNER_ID,
    ROBLOX_LINK_LOG_CHANNEL_ID,
    ROBLOX_LINK_CHECK_SEC,
    RAID_BACKUP_LOG_CHANNEL_ID,
    HIGH_STAFF_ROLE_ID,
    RAID_MANAGER_ROLE_ID,
    CO_OWNER_ROLE_IDS,
    OWNER_ROLE_IDS,
    VERIFIED_ROLE_ID,
    UNVERIFIED_ROLE_ID,
    GUEST_ROLE_ID,
    ALLY_ROLE_ID,
    ALLY_LEADER_ROLE_ID,
    PEACE_LEADER_ROLE_ID,
    MAINERS_ROLE_ID,
)
from database import get_last_active_vouch
from database import (
    rl_upsert,
    rl_get_by_discord,
    rl_get_by_roblox_id,
    rl_find,
    rl_list_all,
    rl_update_names,
    rl_touch_checked,
    rl_delete,
)
from utils.staff_roles import is_staff_member, is_high_staff_member
from utils.cleanup import delete_command, DELAY_ERROR, DELAY_HELP
from utils.antinuke import guard_command

_check_task: Optional[asyncio.Task] = None
_search_locks: dict[int, asyncio.Lock] = {}

_PROFILE_RE = re.compile(
    r"(?:https?://)?(?:www\.|web\.)?roblox\.com/users/(\d+)",
    re.IGNORECASE,
)


def _log_channel_id() -> int:
    return int(ROBLOX_LINK_LOG_CHANNEL_ID or RAID_BACKUP_LOG_CHANNEL_ID or 0)


def _can_staff(member: Optional[discord.Member]) -> bool:
    if member is None:
        return False
    if OWNER_ID and member.id == OWNER_ID:
        return True
    try:
        if is_high_staff_member(member) or is_staff_member(member):
            return True
    except Exception:
        pass
    return False


def _can_find(member: Optional[discord.Member]) -> bool:
    """Staff + Raid Managers may use -find."""
    if _can_staff(member):
        return True
    if member is None:
        return False
    try:
        if RAID_MANAGER_ROLE_ID and any(r.id == RAID_MANAGER_ROLE_ID for r in member.roles):
            return True
    except Exception:
        pass
    for r in getattr(member, "roles", []) or []:
        n = (getattr(r, "name", None) or "").strip().lower()
        if n in ("raid manager", "raidmanager") or "raid manager" in n:
            return True
    return False


def _parse_user_arg(raw: str) -> Optional[int]:
    raw = (raw or "").strip()
    if not raw:
        return None
    m = re.match(r"<@!?(\d+)>", raw)
    if m:
        return int(m.group(1))
    if raw.isdigit():
        return int(raw)
    return None


def _profile_url(user_id: int) -> str:
    return f"https://www.roblox.com/users/{int(user_id)}/profile"


async def fetch_roblox_user(user_id: int) -> Optional[dict]:
    url = f"https://users.roblox.com/v1/users/{int(user_id)}"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return None
                return await resp.json()
    except Exception as e:
        print(f"⚠️ profile fetch {user_id}: {e}")
        return None


async def resolve_profile_from_url(text: str) -> tuple[Optional[dict], str]:
    text = (text or "").strip()
    m = _PROFILE_RE.search(text)
    if not m:
        return None, "Invalid URL. Expected: https://www.roblox.com/users/ID/profile"
    uid = int(m.group(1))
    data = await fetch_roblox_user(uid)
    if not data or not data.get("id"):
        return None, f"Could not load profile `{uid}`."
    return data, ""


async def send_link_log(
    bot: commands.Bot,
    embed: discord.Embed,
    *,
    ping_high_staff: bool = False,
) -> None:
    cid = _log_channel_id()
    if not cid:
        print("⚠️ ROBLOX_LINK_LOG_CHANNEL_ID / RAID_BACKUP_LOG_CHANNEL_ID not set — log skipped")
        return
    ch = bot.get_channel(cid)
    if not isinstance(ch, discord.TextChannel):
        try:
            ch = await bot.fetch_channel(cid)
        except Exception:
            return
    if not isinstance(ch, discord.TextChannel):
        return
    content = None
    if ping_high_staff and HIGH_STAFF_ROLE_ID:
        content = f"<@&{int(HIGH_STAFF_ROLE_ID)}>"
    try:
        await ch.send(
            content=content,
            embed=embed,
            allowed_mentions=discord.AllowedMentions(roles=True),
        )
    except Exception as e:
        print(f"⚠️ link log: {e}")


async def _resolve_member(ctx: commands.Context, user_id: int) -> Optional[discord.Member]:
    if not ctx.guild:
        return None
    m = ctx.guild.get_member(user_id)
    if m:
        return m
    try:
        return await ctx.guild.fetch_member(user_id)
    except Exception:
        return None


def _left_server_text(discord_id: int) -> str:
    return (
        f"This account belongs to <@{discord_id}> (`{discord_id}`), "
        f"but they have left the server."
    )


async def _get_status_text(member: Optional[discord.Member]) -> str:
    """Determine the status text for -find command based on member's roles with proper priority."""
    if member is None:
        return "Left the server"

    role_ids = {r.id for r in member.roles}
    role_names = {(r.name or "").strip().lower() for r in member.roles}

    # Check for Bot Owner (special) - highest priority
    if OWNER_ID and member.id == OWNER_ID:
        return "👑 **Bot Owner**"

    # Check for Co-Owner (special)
    if CO_OWNER_ROLE_IDS and any(rid in role_ids for rid in CO_OWNER_ROLE_IDS):
        co_owner_role = None
        for rid in CO_OWNER_ROLE_IDS:
            role = member.guild.get_role(rid)
            if role:
                co_owner_role = role
                break
        return f"👑 **Co-Owner** ({co_owner_role.mention if co_owner_role else 'Co-Owner'})"

    # Check for Owner (special)
    if OWNER_ROLE_IDS and any(rid in role_ids for rid in OWNER_ROLE_IDS):
        owner_role = None
        for rid in OWNER_ROLE_IDS:
            role = member.guild.get_role(rid)
            if role:
                owner_role = role
                break
        return f"👑 **Owner** ({owner_role.mention if owner_role else 'Owner'})"

    # Check for staff with active vouch - HIGH PRIORITY (above all other roles)
    vouch = await get_last_active_vouch(member.id)
    if vouch:
        # Get staff role from hierarchy
        from utils.staff_roles import get_highest_staff_key, ROLE_DISPLAY_NAMES, find_guild_role
        staff_key = get_highest_staff_key(member)
        if staff_key:
            role_display = ROLE_DISPLAY_NAMES.get(staff_key, staff_key.title())
            role_obj = find_guild_role(member.guild, staff_key)
            role_mention = role_obj.mention if role_obj else f"**{role_display}**"
            supervisor_id = vouch.get("supervisor_id")
            sup_text = ""
            if supervisor_id:
                supervisor = member.guild.get_member(int(supervisor_id))
                if supervisor:
                    sup_text = f" | Curator: {supervisor.mention}"
            return f"{role_mention}{sup_text}"

    # Priority order for other roles:
    # Ally Leader > Peace Leader > Ally > Mainers > Verified > Unverified > Guest

    # Check for Ally Leader (highest among these)
    if ALLY_LEADER_ROLE_ID in role_ids:
        leader_role = member.guild.get_role(ALLY_LEADER_ROLE_ID)
        return leader_role.mention if leader_role else "Ally Leader"

    # Check for Peace Leader
    if PEACE_LEADER_ROLE_ID in role_ids:
        peace_role = member.guild.get_role(PEACE_LEADER_ROLE_ID)
        return peace_role.mention if peace_role else "Peace Leader"

    # Check for Ally
    if ALLY_ROLE_ID in role_ids:
        ally_role = member.guild.get_role(ALLY_ROLE_ID)
        return ally_role.mention if ally_role else "Ally"

    # Check for Mainers (higher than Verified)
    if MAINERS_ROLE_ID in role_ids:
        mainers_role = member.guild.get_role(MAINERS_ROLE_ID)
        return mainers_role.mention if mainers_role else "Mainers"

    # Check for Verified
    if VERIFIED_ROLE_ID in role_ids:
        verified_role = member.guild.get_role(VERIFIED_ROLE_ID)
        return verified_role.mention if verified_role else "Verified"

    # Check for Unverified
    if UNVERIFIED_ROLE_ID in role_ids:
        unverified_role = member.guild.get_role(UNVERIFIED_ROLE_ID)
        return unverified_role.mention if unverified_role else "Unverified"

    # Check for Guest (lowest priority)
    if GUEST_ROLE_ID in role_ids:
        guest_role = member.guild.get_role(GUEST_ROLE_ID)
        return guest_role.mention if guest_role else "Guest"

    # Default
    return "—"


def _rl_field(row: Any, index: int, key: str, default: Any = None) -> Any:
    """Read roblox_links row whether it is a tuple or mapping."""
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[index]
    except Exception:
        return default


# ─── Embed Helper Functions ────────────────────────────────────────────────

def _error_embed(title: str, description: str) -> discord.Embed:
    """Standard error embed."""
    return discord.Embed(
        title=f"❌ {title}",
        description=description,
        color=discord.Color.red(),
    )


def _warning_embed(title: str, description: str) -> discord.Embed:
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
        timestamp=discord.utils.utcnow(),
    )


def _info_embed(title: str, description: str = "") -> discord.Embed:
    """Standard info embed."""
    return discord.Embed(
        title=f"ℹ️ {title}",
        description=description,
        color=discord.Color.blurple(),
        timestamp=discord.utils.utcnow(),
    )


def _log_embed(title: str, color: discord.Color) -> discord.Embed:
    """Standard log embed."""
    return discord.Embed(
        title=title,
        color=color,
        timestamp=discord.utils.utcnow(),
    )


class LinkRobloxModal(discord.ui.Modal, title="Enter Roblox profile URL"):
    profile = discord.ui.TextInput(
        label="Roblox profile URL",
        placeholder="https://www.roblox.com/users/123456789/profile",
        required=True,
        max_length=220,
    )

    def __init__(self, target_discord_id: int, staff_id: int, origin_message: discord.Message | None = None):
        super().__init__()
        self.target_discord_id = target_discord_id
        self.staff_id = staff_id
        self.origin_message = origin_message

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        data, err = await resolve_profile_from_url(str(self.profile.value))
        if err:
            return await interaction.followup.send(f"❌ {err}", ephemeral=True)

        rb_id = int(data["id"])
        username = str(data.get("name") or "")
        display = str(data.get("displayName") or username)
        url = _profile_url(rb_id)
        now = int(time.time())

        existing_rb = await rl_get_by_roblox_id(rb_id)
        if existing_rb and int(_rl_field(existing_rb, 0, "discord_id") or 0) != self.target_discord_id:
            return await interaction.followup.send(
                f"❌ This profile is already linked to <@{int(_rl_field(existing_rb, 0, 'discord_id'))}>.",
                ephemeral=True,
            )

        prev = await rl_get_by_discord(self.target_discord_id)
        if prev:
            prev_rid = int(_rl_field(prev, 1, "roblox_user_id") or 0)
            prev_user = _rl_field(prev, 2, "roblox_username") or "profile"
            prev_url = _rl_field(prev, 4, "profile_url") or _profile_url(prev_rid)
            return await interaction.followup.send(
                embed=discord.Embed(
                    title="⚠️ Already in database",
                    description=(
                        f"This user is already saved in the database.\n"
                        f"Their account: **[{prev_user}]({prev_url})**\n\n"
                        f"Use `-unlink` first if you need to change it."
                    ),
                    color=discord.Color.orange(),
                ),
                ephemeral=True,
            )
        try:
            await rl_upsert(
                discord_id=self.target_discord_id,
                roblox_user_id=rb_id,
                roblox_username=username,
                roblox_display_name=display,
                profile_url=url,
                linked_by=self.staff_id,
                ts=now,
            )
        except Exception as e:
            print(f"❌ rl_upsert failed: {e}")
            err = str(e)
            hint = ""
            if "malformed" in err.lower():
                hint = (
                    "\n\n**Database file is corrupted.** Restart the bot "
                    "(auto-repair runs on startup) or replace `BRSQ.db`."
                )
            return await interaction.followup.send(
                f"❌ Failed to save data: `{type(e).__name__}: {e}`{hint}",
                ephemeral=True,
            )

        public = _success_embed(
            "Data Successfully Saved",
            "The required data was saved to the database."
        )
        public.add_field(
            name="👤 Target",
            value=f"<@{self.target_discord_id}> (`{self.target_discord_id}`)",
            inline=False,
        )
        public.add_field(
            name="🛡️ Moderator",
            value=f"{interaction.user.mention} (`{interaction.user.id}`)",
            inline=False,
        )
        public.add_field(
            name="🔗 Roblox Profile",
            value=f"**Username:** `{username}`\n**Display:** `{display}`\n**ID:** `{rb_id}`\n[View Profile]({url})",
            inline=False,
        )
        public.set_footer(text=f"Linked by {interaction.user.display_name}")

        # Replace the button message with success embed (remove button)
        edited = False
        if self.origin_message is not None:
            try:
                await self.origin_message.edit(embed=public, view=None)
                edited = True
            except Exception as e:
                print(f"⚠️ origin message edit: {e}")
        if not edited:
            try:
                if interaction.message is not None:
                    await interaction.message.edit(embed=public, view=None)
                    edited = True
            except Exception:
                pass
        if not edited and interaction.channel:
            try:
                await interaction.channel.send(embed=public)
                edited = True
            except Exception as e:
                print(f"⚠️ success channel send: {e}")
        try:
            if edited:
                ack = await interaction.followup.send(".", ephemeral=True)
                try:
                    await ack.delete()
                except Exception:
                    pass
            else:
                await interaction.followup.send(embed=public, ephemeral=True)
        except Exception as e:
            print(f"⚠️ success followup: {e}")

        log = _log_embed("🔗 Profile Link Created", discord.Color.blurple())
        log.add_field(
            name="👤 Discord",
            value=f"<@{self.target_discord_id}> (`{self.target_discord_id}`)",
            inline=False,
        )
        log.add_field(
            name="🎮 Linked Data",
            value=f"**Username:** `{username}`\n**Display:** `{display}`\n**ID:** `{rb_id}`\n{url}",
            inline=False,
        )
        log.add_field(
            name="🛡️ Moderator",
            value=f"{interaction.user.mention} (`{interaction.user.id}`)",
            inline=False,
        )
        await send_link_log(interaction.client, log)


class UnlinkRobloxModal(discord.ui.Modal, title="Enter unlink reason"):
    reason = discord.ui.TextInput(
        label="Reason",
        placeholder="Why is this data being removed?",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=400,
    )

    def __init__(self, target_discord_id: int, staff_id: int, snapshot: tuple, origin_message: discord.Message | None = None):
        super().__init__()
        self.target_discord_id = target_discord_id
        self.staff_id = staff_id
        self.snapshot = snapshot
        self.origin_message = origin_message

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        reason = str(self.reason.value).strip()
        row = self.snapshot
        await rl_delete(self.target_discord_id)

        rid = int(_rl_field(row, 1, "roblox_user_id", 0)) if row else 0
        uname = _rl_field(row, 2, "roblox_username", "?") if row else "?"
        dname = _rl_field(row, 3, "roblox_display_name", "?") if row else "?"

        public = _success_embed(
            "Data Removed",
            "Linked data was removed from the database."
        )
        public.add_field(
            name="👤 Target",
            value=f"<@{self.target_discord_id}> (`{self.target_discord_id}`)",
            inline=False,
        )
        public.add_field(
            name="🛡️ Moderator",
            value=f"{interaction.user.mention} (`{interaction.user.id}`)",
            inline=False,
        )
        public.add_field(
            name="📋 Reason",
            value=reason[:500],
            inline=False,
        )
        public.set_footer(text=f"Unlinked by {interaction.user.display_name}")

        edited = False
        if self.origin_message is not None:
            try:
                await self.origin_message.edit(embed=public, view=None)
                edited = True
            except Exception as e:
                print(f"⚠️ unlink origin edit: {e}")
        if not edited:
            try:
                if interaction.message is not None:
                    await interaction.message.edit(embed=public, view=None)
                    edited = True
            except Exception:
                pass
        if not edited and interaction.channel:
            try:
                await interaction.channel.send(embed=public)
                edited = True
            except Exception as e:
                print(f"⚠️ unlink channel send: {e}")
        try:
            if edited:
                ack = await interaction.followup.send(".", ephemeral=True)
                try:
                    await ack.delete()
                except Exception:
                    pass
            else:
                await interaction.followup.send(embed=public, ephemeral=True)
        except Exception as e:
            print(f"⚠️ unlink followup: {e}")

        log = _log_embed("🗑️ Profile Link Removed", discord.Color.red())
        log.add_field(
            name="👤 Discord",
            value=f"<@{self.target_discord_id}> (`{self.target_discord_id}`)",
            inline=False,
        )
        log.add_field(
            name="🎮 Removed Data",
            value=f"**Username:** `{uname}`\n**Display:** `{dname}`\n**ID:** `{rid}`",
            inline=False,
        )
        log.add_field(name="📋 Reason", value=reason[:500], inline=False)
        log.add_field(
            name="🛡️ Moderator",
            value=f"{interaction.user.mention} (`{interaction.user.id}`)",
            inline=False,
        )
        await send_link_log(interaction.client, log)


class OpenLinkModalView(discord.ui.View):
    def __init__(self, target_discord_id: int, staff_id: int):
        super().__init__(timeout=180)
        self.target_discord_id = target_discord_id
        self.staff_id = staff_id

    @discord.ui.button(label="Enter Required Data", style=discord.ButtonStyle.primary, emoji="📝")
    async def open_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        if interaction.user.id != self.staff_id or not _can_staff(member):
            return await interaction.response.send_message(
                "You don't have permission to use this.",
                ephemeral=True,
            )
        try:
            prev = await rl_get_by_discord(int(self.target_discord_id))
        except Exception as e:
            print(f"⚠️ link button precheck: {e}")
            prev = None
        if prev:
            prev_rid = int(_rl_field(prev, 1, "roblox_user_id") or 0)
            prev_user = _rl_field(prev, 2, "roblox_username") or "profile"
            prev_url = _rl_field(prev, 4, "profile_url") or _profile_url(prev_rid)
            return await interaction.response.send_message(
                embed=discord.Embed(
                    title="⚠️ Already in Database",
                    description=(
                        f"This user is already saved in the database.\n"
                        f"Their account: **[{prev_user}]({prev_url})**\n\n"
                        f"Use `-unlink` first if you need to change it."
                    ),
                    color=discord.Color.orange(),
                ),
                ephemeral=True,
            )
        await interaction.response.send_modal(
            LinkRobloxModal(
                self.target_discord_id,
                self.staff_id,
                origin_message=interaction.message,
            )
        )


class OpenUnlinkModalView(discord.ui.View):
    def __init__(self, target_discord_id: int, staff_id: int, snapshot: tuple):
        super().__init__(timeout=180)
        self.target_discord_id = target_discord_id
        self.staff_id = staff_id
        self.snapshot = snapshot

    @discord.ui.button(label="Enter Reason & Unlink", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def open_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        if interaction.user.id != self.staff_id or not _can_staff(member):
            return await interaction.response.send_message(
                "You don't have permission to use this.",
                ephemeral=True,
            )
        row = await rl_get_by_discord(self.target_discord_id)
        if not row:
            return await interaction.response.send_message(
                "This user has no linked data.",
                ephemeral=True,
            )
        await interaction.response.send_modal(
            UnlinkRobloxModal(
                self.target_discord_id,
                self.staff_id,
                row,
                origin_message=interaction.message,
            )
        )


def setup(bot: commands.Bot):
    global _check_task

    async def _staff_gate(ctx: commands.Context) -> bool:
        try:
            if not await guard_command(ctx, "staff"):
                return False
        except Exception as e:
            print(f"⚠️ guard_command staff: {e}")
        if not isinstance(ctx.author, discord.Member) or not _can_staff(ctx.author):
            try:
                await delete_command(ctx)
            except Exception:
                pass
            await ctx.send(
                embed=_error_embed("Access Denied", "Staff only."),
                delete_after=DELAY_ERROR,
            )
            return False
        return True

    @bot.command(name="link")
    async def link_cmd(ctx: commands.Context, user: Union[discord.Member, discord.User, str] = None):
        if not await _staff_gate(ctx):
            return

        if user is None:
            try:
                await delete_command(ctx)
            except Exception:
                pass
            return await ctx.send(
                embed=_info_embed(
                    "📋 `-link`",
                    "Staff only.\n\n"
                    "```\n-link @user\n-link <discord_id>\n```\n"
                    "Then press **Enter Required Data** and fill the form."
                ),
                delete_after=DELAY_HELP,
            )

        if isinstance(user, (discord.Member, discord.User)):
            target_id = user.id
        else:
            target_id = _parse_user_arg(str(user))
            if not target_id:
                try:
                    await delete_command(ctx)
                except Exception:
                    pass
                return await ctx.send(
                    embed=_error_embed("Error", "Provide @user or a Discord ID."),
                    delete_after=DELAY_ERROR,
                )

        try:
            await delete_command(ctx)
        except Exception:
            pass

        # Already in DB → block before form / button
        try:
            prev = await rl_get_by_discord(int(target_id))
        except Exception as e:
            print(f"⚠️ link precheck: {e}")
            prev = None
        if prev:
            prev_rid = int(_rl_field(prev, 1, "roblox_user_id", 0))
            prev_user = _rl_field(prev, 2, "roblox_username", "profile")
            prev_url = _rl_field(prev, 4, "profile_url")
            prev_url = prev_url or _profile_url(prev_rid)
            return await ctx.send(
                embed=discord.Embed(
                    title="⚠️ Already in Database",
                    description=(
                        f"This user is already saved in the database.\n"
                        f"Their account: **[{prev_user}]({prev_url})**\n\n"
                        f"Use `-unlink` first if you need to change it."
                    ),
                    color=discord.Color.orange(),
                ),
            )

        modal = LinkRobloxModal(target_id, ctx.author.id, origin_message=None)
        inter = getattr(ctx, "interaction", None)
        if inter is not None:
            try:
                if not inter.response.is_done():
                    await inter.response.send_modal(modal)
                    return
            except Exception:
                pass

        member = await _resolve_member(ctx, target_id)
        mention = member.mention if member else f"`{target_id}`"
        embed = _info_embed(
            "📝 Please Fill Required Data",
            f"Use the button below to enter the Roblox profile URL for **{mention}**."
        )
        embed.add_field(
            name="👤 Target",
            value=mention,
            inline=False,
        )
        embed.add_field(
            name="🛡️ Moderator",
            value=f"{ctx.author.mention} (`{ctx.author.id}`)",
            inline=False,
        )
        await ctx.send(embed=embed, view=OpenLinkModalView(target_id, ctx.author.id))

    @bot.command(name="unlink", aliases=["unlinkroblox", "unlinkrb", "rbunlink"])
    async def unlink_cmd(ctx: commands.Context, user: Union[discord.Member, discord.User, str] = None):
        if not await _staff_gate(ctx):
            return

        if user is None:
            try:
                await delete_command(ctx)
            except Exception:
                pass
            return await ctx.send(
                embed=_info_embed(
                    "📋 `-unlink`",
                    "Staff only.\n\n"
                    "```\n-unlink @user\n-unlink <discord_id>\n```"
                ),
                delete_after=DELAY_HELP,
            )

        if isinstance(user, (discord.Member, discord.User)):
            target_id = user.id
        else:
            target_id = _parse_user_arg(str(user))
            if not target_id:
                try:
                    await delete_command(ctx)
                except Exception:
                    pass
                return await ctx.send(
                    embed=_error_embed("Error", "Provide @user or a Discord ID."),
                    delete_after=DELAY_ERROR,
                )

        try:
            await delete_command(ctx)
        except Exception:
            pass

        row = await rl_get_by_discord(target_id)
        if not row:
            return await ctx.send(
                embed=_warning_embed("Not Linked", f"<@{target_id}> has no linked data."),
                delete_after=DELAY_ERROR,
            )

        modal = UnlinkRobloxModal(target_id, ctx.author.id, row, origin_message=None)
        inter = getattr(ctx, "interaction", None)
        if inter is not None:
            try:
                if not inter.response.is_done():
                    await inter.response.send_modal(modal)
                    return
            except Exception:
                pass

        embed = _info_embed(
            "📝 Please Fill Required Data",
            f"Use the button below to enter the unlink reason for **<@{target_id}>**."
        )
        embed.add_field(
            name="👤 Target",
            value=f"<@{target_id}>",
            inline=False,
        )
        embed.add_field(
            name="🛡️ Moderator",
            value=f"{ctx.author.mention} (`{ctx.author.id}`)",
            inline=False,
        )
        await ctx.send(embed=embed, view=OpenUnlinkModalView(target_id, ctx.author.id, row))

    @bot.command(name="find", aliases=["findrb", "rbfind"])
    async def find_cmd(ctx: commands.Context, *, query: str = None):
        try:
            if not await guard_command(ctx, "staff"):
                return
        except Exception:
            pass
        if not isinstance(ctx.author, discord.Member) or not _can_find(ctx.author):
            try:
                await delete_command(ctx)
            except Exception:
                pass
            return await ctx.send(
                embed=_error_embed("Access Denied", "Staff and Raid Managers only."),
                delete_after=DELAY_ERROR,
            )

        if not query or not str(query).strip():
            try:
                await delete_command(ctx)
            except Exception:
                pass
            return await ctx.send(
                embed=_info_embed(
                    "📋 `-find`",
                    "Staff & Raid Managers. Search linked data.\n\n"
                    "```\n"
                    "-find @user\n"
                    "-find <discord_id>\n"
                    "-find <url>\n"
                    "-find <username>\n"
                    "-find <display_name>\n"
                    "-find <roblox_id>\n"
                    "```"
                ),
                delete_after=DELAY_HELP,
            )

        q = str(query).strip()
        try:
            await delete_command(ctx)
        except Exception:
            pass

        try:
            rows = []

            # 1) Discord @user / Discord UID → linked profile
            did = _parse_user_arg(q)
            if did:
                row = await rl_get_by_discord(did)
                if row:
                    rows = [row]

            # 2) Roblox url / username / display name / roblox id
            if not rows:
                rows = await rl_find(q)

            # 3) Numeric id: rl_find treats as roblox id; if miss, already tried discord above
            if not rows and did:
                row = await rl_get_by_discord(did)
                if row:
                    rows = [row]

            if not rows:
                return await ctx.send(
                    embed=_warning_embed("Not Found", f"No linked data matches `{q[:120]}`."),
                )

            embed = discord.Embed(
                title="🔍 Search Results",
                color=discord.Color.green(),
                timestamp=discord.utils.utcnow(),
            )
            embed.set_footer(text=f"Found {len(rows)} result(s) • Requested by {ctx.author.display_name}")

            regular_count = 0

            for r in rows[:10]:
                did = int(r.get("discord_id", 0))
                rid = int(r.get("roblox_user_id", 0))
                uname = r.get("roblox_username") or "?"
                dname = r.get("roblox_display_name") or "?"
                member = await _resolve_member(ctx, did)
                if member:
                    who = f"{member.mention} (`{did}`)"
                else:
                    who = _left_server_text(did)

                # Get status text (async)
                status_text = await _get_status_text(member)

                # Check if this is a special profile (Bot Owner, Owner, Co-Owner)
                is_special = False
                special_title = ""
                if member:
                    role_ids = {r.id for r in member.roles}
                    if OWNER_ID and member.id == OWNER_ID:
                        is_special = True
                        special_title = "👑 **BOT OWNER**"
                    elif CO_OWNER_ROLE_IDS and any(rid in role_ids for rid in CO_OWNER_ROLE_IDS):
                        is_special = True
                        special_title = "👑 **CO-OWNER**"
                    elif OWNER_ROLE_IDS and any(rid in role_ids for rid in OWNER_ROLE_IDS):
                        is_special = True
                        special_title = "👑 **OWNER**"

                if is_special and member:
                    # Create a beautiful, distinctive embed for special roles with same format as regular members
                    special_embed = discord.Embed(
                        title=f"{special_title}  •  Profile",
                        color=discord.Color.gold(),
                        timestamp=discord.utils.utcnow(),
                    )
                    special_embed.set_thumbnail(url=member.display_avatar.url)
                    special_embed.add_field(
                        name="👤 Discord",
                        value=f"{member.mention} (`{did}`)",
                        inline=False,
                    )
                    special_embed.add_field(
                        name="📋 Status",
                        value=status_text,
                        inline=False,
                    )
                    special_embed.add_field(
                        name="🆔 ID",
                        value=f"`{rid}`",
                        inline=True,
                    )
                    special_embed.add_field(
                        name="🎮 Username",
                        value=f"`{uname}`",
                        inline=True,
                    )
                    special_embed.add_field(
                        name="🎮 Display",
                        value=f"`{dname}`",
                        inline=True,
                    )
                    special_embed.add_field(
                        name="🔗 Profile",
                        value=_profile_url(rid),
                        inline=False,
                    )
                    # Add vouch info if available
                    vouch = await get_last_active_vouch(member.id)
                    if vouch:
                        supervisor_id = vouch.get("supervisor_id")
                        if supervisor_id:
                            supervisor = ctx.guild.get_member(int(supervisor_id))
                            if supervisor:
                                special_embed.add_field(
                                    name="👮 Supervisor",
                                    value=supervisor.mention,
                                    inline=True,
                                )
                        # Add vouch date if available
                        vouch_date = vouch.get("created_at") or vouch.get("timestamp")
                        if vouch_date:
                            special_embed.add_field(
                                name="📅 Vouch Date",
                                value=f"<t:{int(vouch_date)}:F>",
                                inline=True,
                            )
                    special_embed.set_footer(text=f"BRSQ Multitool • {special_title}")
                    await ctx.send(embed=special_embed)
                else:
                    # Regular embed field - only add non-special to main embed
                    embed.add_field(
                        name=f"{uname} · {dname}",
                        value=(
                            f"> **Discord:** {who}\n"
                            f"> **Status:** {status_text}\n"
                            f"> **ID:** `{rid}`\n"
                            f"> **Username:** `{uname}`\n"
                            f"> **Display:** `{dname}`\n"
                            f"> **Profile:** {_profile_url(rid)}"
                        ),
                        inline=False,
                    )
                    regular_count += 1

            # Only send main embed if there are regular (non-special) results
            if regular_count > 0:
                if len(rows) > 10:
                    embed.set_footer(text=f"Showing 10/{len(rows)} results • Requested by {ctx.author.display_name}")
                await ctx.send(embed=embed)
        except Exception as e:
            print(f"❌ -find error: {e}")
            import traceback
            traceback.print_exc()
            await ctx.send(
                embed=discord.Embed(
                    title="❌ Search Failed",
                    description=(
                        f"```{type(e).__name__}: {e}```\n"
                        + ("**DB corrupted.** Restart bot to auto-repair, or restore a backup of `BRSQ.db`."
                           if "malformed" in str(e).lower() else "")
                    ),
                    color=discord.Color.red(),
                ),
            )

    class UnlinkedSearchView(discord.ui.View):
        """Paginated list of guild members who have no -link in DB."""

        PER_PAGE = 15

        def __init__(self, author_id: int, entries: list[tuple[int, str]], timeout: Optional[float] = None):
            super().__init__(timeout=timeout)
            self.author_id = author_id
            self.entries = entries  # [(discord_id, display_label), ...]
            self.page = 0
            self.total_pages = max(1, (len(entries) + self.PER_PAGE - 1) // self.PER_PAGE)
            self._message: Optional[discord.Message] = None
            self._sync_buttons()

        def _sync_buttons(self):
            for child in self.children:
                if not isinstance(child, discord.ui.Button):
                    continue
                if child.custom_id == "unlinked_prev":
                    child.disabled = self.page <= 0
                elif child.custom_id == "unlinked_next":
                    child.disabled = self.page >= self.total_pages - 1

        def build_embed(self) -> discord.Embed:
            start = self.page * self.PER_PAGE
            chunk = self.entries[start : start + self.PER_PAGE]
            if not self.entries:
                body = "> _Everyone online in cache already has a link, or the member list is empty._"
            else:
                lines = []
                for i, (uid, label) in enumerate(chunk, start=start + 1):
                    lines.append(f"`{i:>2}.` {label} — `{uid}`")
                body = "\n".join(lines)
            emb = discord.Embed(
                title="🔍 Unlinked Members",
                description=body[:4000],
                color=discord.Color.orange(),
                timestamp=discord.utils.utcnow(),
            )
            emb.set_footer(
                text=f"Page {self.page + 1}/{self.total_pages} · {len(self.entries)} without -link · staff only"
            )
            return emb

        async def interaction_check(self, interaction: discord.Interaction) -> bool:
            if interaction.user.id != self.author_id:
                await interaction.response.send_message("Only the command author can use these buttons.", ephemeral=True)
                return False
            return True

        @discord.ui.button(emoji="⬅️", style=discord.ButtonStyle.secondary, custom_id="unlinked_prev")
        async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
            if self.page > 0:
                self.page -= 1
            self._sync_buttons()
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

        @discord.ui.button(emoji="➡️", style=discord.ButtonStyle.secondary, custom_id="unlinked_next")
        async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
            if self.page < self.total_pages - 1:
                self.page += 1
            self._sync_buttons()
            await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @bot.command(name="search")
    async def search_unlinked_cmd(ctx: commands.Context):
        """Staff only: list guild members (no bots) who are not in roblox_links."""
        if not await _staff_gate(ctx):
            return

        # Per-user lock to prevent concurrent executions
        user_id = ctx.author.id
        if user_id not in _search_locks:
            _search_locks[user_id] = asyncio.Lock()
        lock = _search_locks[user_id]
        if lock.locked():
            await ctx.send(
                embed=_warning_embed("Already Searching", "Please wait for your previous search to complete."),
                delete_after=DELAY_ERROR,
            )
            return

        async with lock:
            try:
                await delete_command(ctx)
            except Exception:
                pass

            guild = ctx.guild
            if guild is None:
                return await ctx.send(
                    embed=_error_embed("Error", "Use this command on a server."),
                    delete_after=DELAY_ERROR,
                )

            status_msg = await ctx.send(
                embed=_info_embed(
                    "🔍 Scanning Server for Unlinked Profiles",
                    "Loading members and checking links in the database..."
                )
            )

            try:
                # Prefer full member list (needs Server Members Intent)
                try:
                    if not guild.chunked:
                        await guild.chunk(cache=True)
                except Exception as e:
                    print(f"⚠️ -search guild.chunk: {e}")

                members = [m for m in guild.members if not m.bot]
                linked_rows = await rl_list_all()
                linked_ids = set()
                for r in linked_rows or []:
                    try:
                        linked_ids.add(int(r.get("discord_id", 0)))
                    except Exception:
                        continue

                unlinked = []
                for m in members:
                    if m.id in linked_ids:
                        continue
                    label = m.mention
                    nick = getattr(m, "display_name", None) or m.name
                    if nick and nick != m.name:
                        label = f"{m.mention} ({nick})"
                    else:
                        label = f"{m.mention} (`{m.name}`)"
                    unlinked.append((m.id, label))

                unlinked.sort(key=lambda x: (x[1] or "").lower())

                view = UnlinkedSearchView(ctx.author.id, unlinked)
                emb = view.build_embed()
                emb.description = (
                    (emb.description or "")
                    + f"\n\n> **Scanned:** `{len(members)}` members · **Linked in DB:** `{len(linked_ids)}`"
                )
                if len(emb.description) > 4096:
                    emb.description = emb.description[:4090] + "..."

                if not unlinked:
                    emb = _success_embed(
                        "✅ All Members Linked",
                        f"No unlinked humans found.\n"
                        f"Scanned **{len(members)}** members · **{len(linked_ids)}** rows in DB."
                    )
                    await status_msg.edit(embed=emb, view=None)
                else:
                    view._message = await status_msg.edit(embed=emb, view=view)
            except Exception as e:
                print(f"❌ -search error: {e}")
                import traceback
                traceback.print_exc()
                try:
                    await status_msg.edit(
                        embed=_error_embed("Search Failed", f"```{type(e).__name__}: {e}```"),
                        view=None,
                    )
                except Exception:
                    pass
            finally:
                async def _cleanup_lock():
                    await asyncio.sleep(2)
                    _search_locks.pop(user_id, None)
                asyncio.create_task(_cleanup_lock())

    async def _monitor_loop() -> None:
        await bot.wait_until_ready()
        interval = max(3600, int(ROBLOX_LINK_CHECK_SEC or 604800))
        while not bot.is_closed():
            try:
                rows = await rl_list_all()
                for r in rows:
                    did = int(r.get("discord_id", 0))
                    rid = int(r.get("roblox_user_id", 0))
                    old_user = r.get("roblox_username") or ""
                    old_disp = r.get("roblox_display_name") or ""
                    data = await fetch_roblox_user(rid)
                    now = int(time.time())
                    if not data:
                        await rl_touch_checked(did, now)
                        await asyncio.sleep(0.4)
                        continue
                    new_user = str(data.get("name") or "")
                    new_disp = str(data.get("displayName") or new_user)
                    url = _profile_url(rid)
                    changes = []
                    if new_user and new_user != old_user:
                        changes.append(f"**Username:** `{old_user}` → `{new_user}`")
                    if new_disp and new_disp != old_disp:
                        changes.append(f"**Display name:** `{old_disp}` → `{new_disp}`")
                    if changes:
                        await rl_update_names(did, new_user, new_disp, url, now)
                        emb = _log_embed("⚠️ Linked Profile Data Changed", discord.Color.orange())
                        emb.description = (
                            f"**Discord:** <@{did}> (`{did}`)\n"
                            f"**ID:** `{rid}`\n\n"
                            + "\n".join(changes)
                            + "\n\nDatabase updated automatically."
                        )
                        await send_link_log(bot, emb, ping_high_staff=True)
                    else:
                        await rl_touch_checked(did, now)
                    await asyncio.sleep(0.5)
            except Exception as e:
                print(f"⚠️ link monitor: {e}")
            await asyncio.sleep(interval)

    @bot.listen("on_ready")
    async def _rb_link_ready():
        global _check_task
        if getattr(bot, "_roblox_link_monitor_started", False):
            return
        bot._roblox_link_monitor_started = True
        if _check_task is None or _check_task.done():
            _check_task = asyncio.create_task(_monitor_loop())
            print("✅ Profile link monitor started")