"""Interactive -help: one topic per command, detailed guides, role chips without ping."""

from __future__ import annotations

from typing import Optional, Iterable

import discord
from discord.ext import commands

from config import (
    NON_ACTIVE_CHANNEL_ID,
    VACATION_CHANNEL_ID,
    OWNER_ID,
    STAFF_ROLES_IDS,
    NON_ACTIVE_ADMIN_ROLES,
    VOUCH_CHANNEL_ID,
    DEMOTE_CHANNEL_ID,
    PURGE_CHANNEL_IDS,
    RAID_BACKUP_CHANNEL_ID,
    RAID_MANAGER_ROLE_ID,
    HIGH_STAFF_ROLE_ID,
    RU_STAFF_ROLE_ID,
    ENG_STAFF_ROLE_ID,
)
from utils.staff_roles import is_staff_member, is_high_staff_member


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


def _help_embed(title: str, description: str = "", color: int = 0x5865F2) -> discord.Embed:
    """Standard help embed with consistent styling."""
    return discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )


def _denied_embed(category_label: str) -> discord.Embed:
    """Access denied embed."""
    return _error_embed(
        "No Access",
        f"You don't have permission to view the **{category_label}** category.\n\n"
        "Pick another category or go back."
    )


def _ch(bot: commands.Bot, channel_id: int) -> str:
    if not channel_id:
        return "`not set`"
    ch = bot.get_channel(channel_id)
    return ch.mention if ch else f"<#{channel_id}>"


def _mentions_from_ids(ids: Optional[Iterable[int]]) -> str:
    ids = [i for i in (ids or []) if i]
    if not ids:
        return ""
    return " ".join(f"<@&{int(i)}>" for i in ids)


def _find_roles_by_names(bot: commands.Bot, names: list[str]) -> str:
    """Return role mentions for roles whose names match (case-insensitive). No ping when sending with AllowedMentions.none()."""
    want = {n.strip().lower() for n in names if n}
    found = []
    seen = set()
    for g in bot.guilds:
        for r in g.roles:
            rn = (r.name or "").strip().lower()
            if rn in want and r.id not in seen:
                found.append(f"<@&{r.id}>")
                seen.add(r.id)
    return " ".join(found)


def _access_line(bot: commands.Bot, label: str, role_ids=None, role_names=None) -> str:
    parts = []
    m = _mentions_from_ids(role_ids)
    if m:
        parts.append(m)
    n = _find_roles_by_names(bot, role_names or [])
    if n:
        parts.append(n)
    roles = " ".join(parts) if parts else f"**{label}**"
    return f"**Available from:** {roles}"


def _is_owner(member: Optional[discord.Member]) -> bool:
    return bool(member and OWNER_ID and member.id == OWNER_ID)


def _is_raid_manager(member: Optional[discord.Member]) -> bool:
    if member is None:
        return False
    if _is_owner(member) or is_high_staff_member(member) or is_staff_member(member):
        return True
    if RAID_MANAGER_ROLE_ID and any(r.id == RAID_MANAGER_ROLE_ID for r in member.roles):
        return True
    for r in member.roles:
        n = (r.name or "").strip().lower()
        if n in ("raid manager", "raidmanager") or "raid manager" in n:
            return True
    return False


def _can_staff_help(member: Optional[discord.Member]) -> bool:
    if member is None:
        return False
    return bool(_is_owner(member) or is_high_staff_member(member) or is_staff_member(member))


def _can_raid_help(member: Optional[discord.Member]) -> bool:
    return _is_raid_manager(member)


async def _only_author(interaction: discord.Interaction, author_id: int) -> bool:
    if interaction.user.id == author_id:
        return True
    await interaction.response.send_message(
        "Only the person who used `-help` can interact with this menu.",
        ephemeral=True,
    )
    return False


async def _edit(interaction: discord.Interaction, *, embed: discord.Embed, view: discord.ui.View):
    await interaction.response.edit_message(
        embed=embed,
        view=view,
        allowed_mentions=discord.AllowedMentions.none(),
    )


def main_embed(bot: commands.Bot) -> discord.Embed:
    e = _help_embed(
        "📋 BRSQ Multitool — Help",
        "> Choose a category below to browse commands.\n"
        "> Open the menu and pick who the commands are for.",
        color=0x5865F2,
    )
    e.add_field(
        name="📂 Categories",
        value=(
            "> 👤 **For General Members** — `/backup`\n"
            "> 🛡️ **For Staff** — all staff commands\n"
            "> ⚔️ **For Raid Managers** — find, purge"
        ),
        inline=False,
    )
    e.set_footer(text="Use the dropdown menu to select a category")
    return e


def category_embed(bot: commands.Bot, key: str) -> discord.Embed:
    if key == "general":
        e = _help_embed(
            "👤 Help — For General Members",
            "> Select a command below to view its guide.",
            color=0x57F287,
        )
        e.add_field(name="📋 Available Commands", value="> • `/backup` — Register in-game backup", inline=False)
        return e
    if key == "staff":
        e = _help_embed(
            "🛡️ Help — For Staff",
            "> Select a **single command** below for a full guide.",
            color=0xFEE75C,
        )
        e.add_field(
            name="📋 Available Commands",
            value=(
                "> **Inactivity:** `-vac` · `-rmvac` · `-na` · `-rmna`\n"
                "> **Vouching:** `-vouch` · `-rmdays`\n"
                "> **Moderation:** `-demote` · `-warn` · `-strike` · `-rmwarn` · `-rmstrike` · `-strikes`\n"
                "> **Profiles:** `-link` · `-unlink` · `-find`\n"
                "> **Management:** `-purge`"
            ),
            inline=False,
        )
        return e
    e = _help_embed(
        "⚔️ Help — For Raid Managers",
        "> Select a command below to view its guide.",
        color=0xED4245,
    )
    e.add_field(name="📋 Available Commands", value="> • `-find` — Search linked profiles\n> • `-purge` — Delete messages", inline=False)
    return e



def topic_embed(bot: commands.Bot, category: str, topic: str) -> discord.Embed:
    na = _ch(bot, NON_ACTIVE_CHANNEL_ID)
    vac = _ch(bot, VACATION_CHANNEL_ID)
    vouch_ch = _ch(bot, VOUCH_CHANNEL_ID)
    demote_ch = _ch(bot, DEMOTE_CHANNEL_ID)
    backup = _ch(bot, RAID_BACKUP_CHANNEL_ID)
    purge = (
        " ".join(f"<#{c}>" for c in (PURGE_CHANNEL_IDS or []))
        if PURGE_CHANNEL_IDS
        else "configured channels"
    )

    head_admin_access = _access_line(
        bot,
        "Head Administrator+",
        role_ids=list(NON_ACTIVE_ADMIN_ROLES or []) or list(STAFF_ROLES_IDS or []),
        role_names=[
            "Head Administrator",
            "Head Admin",
            "High Influence",
            "Left Wing",
            "Right Wing",
            "Extra Wing",
            "Dictator",
            "Developer",
        ],
    )
    wings_access = _access_line(
        bot,
        "Wings+",
        role_ids=[HIGH_STAFF_ROLE_ID] if HIGH_STAFF_ROLE_ID else None,
        role_names=[
            "Left Wing",
            "Right Wing",
            "Extra Wing",
            "Dictator",
            "Developer",
            "High Influence",
        ],
    )
    dictator_access = _access_line(
        bot,
        "Dictator+",
        role_names=["Dictator", "Developer"],
    )
    staff_access = _access_line(
        bot,
        "Staff",
        role_ids=list(STAFF_ROLES_IDS or []),
        role_names=[
            "Trial Moderator",
            "Moderator",
            "Head Moderator",
            "Administrator",
            "Head Administrator",
        ],
    )
    find_access = _access_line(
        bot,
        "Staff & Raid Manager",
        role_ids=list(filter(None, list(STAFF_ROLES_IDS or []) + [RAID_MANAGER_ROLE_ID])),
        role_names=["Raid Manager"],
    )
    purge_access = _access_line(
        bot,
        "Raid Manager / RU·ENG Staff / High Staff",
        role_ids=list(
            filter(
                None,
                [RAID_MANAGER_ROLE_ID, RU_STAFF_ROLE_ID, ENG_STAFF_ROLE_ID, HIGH_STAFF_ROLE_ID],
            )
        ),
        role_names=[
            "Raid Manager",
            "Russian Staff",
            "English Staff",
            "RU Staff",
            "ENG Staff",
        ],
    )

    # Helper to build consistent topic embeds
    def make_embed(title: str, description: str, color: int, channel: str = "", access: str = "") -> discord.Embed:
        desc_parts = []
        if channel:
            desc_parts.append(f"> **Channel:** {channel}")
        desc_parts.append(description)
        if access:
            desc_parts.append(access)
        e = _help_embed(title, "\n\n".join(desc_parts), color=color)
        return e

    if category == "general" and topic == "backup":
        return make_embed(
            "`/backup` — Register In-Game Backup",
            (
                "> **Parameters:**\n"
                "> • `link` — **Required**. Invite / server link.\n"
                "> • `enemies` — Enemy nicks / notes. *Optional if `tab` is set.*\n"
                "> • `tab` — Screenshot image. *Optional if `enemies` is set.*\n\n"
                "> **Note:** At least one of `enemies` or `tab` is required.\n"
                "> After posting, use **🔗 Get backup link** on the message."
            ),
            color=0x57F287,
            channel=backup,
            access="> **Available from:** Everyone (in the backup channel)"
        )

    if category == "staff" and topic == "vac":
        return make_embed(
            "`-vac` / `-rmvac` — Staff Inactivity",
            (
                "> **Usage:**\n"
                "> • `-vac <@user/UID> <duration> <reason>` — Adds user to staff inactivity list.\n"
                ">   This frees them from **staff duties** only.\n"
                "> • `-rmvac <@user/UID>` — Removes user from the list.\n\n"
                "> **Duration format:** `7d`, `2w`, `1mo` (days, weeks, months)."
            ),
            color=0x57F287,
            channel=vac,
            access=head_admin_access
        )

    if category == "staff" and topic == "na":
        return make_embed(
            "`-na` / `-rmna` — General Inactivity",
            (
                "> **Usage:**\n"
                "> • `-na <@user/UID> <duration> <reason>` — Adds user to inactivity list.\n"
                ">   This frees them from **raids and backups** (both staff and regular members).\n"
                "> • `-rmna <@user/UID>` — Removes user from the list.\n\n"
                "> **Duration format:** `7d`, `2w`, `1mo` (days, weeks, months)."
            ),
            color=0xED4245,
            channel=na,
            access=head_admin_access
        )

    if category == "staff" and topic == "vouch":
        return make_embed(
            "`-vouch` — Vouch a User for Staff",
            (
                "> **Usage:**\n"
                "> • `-vouch <@user/UID> <role alias> <@supervisor> <ru/eng>` — Vouches a user.\n\n"
                "> **Details:**\n"
                "> 1. Mention/ID the user to vouch.\n"
                "> 2. Specify role alias (e.g., `tmod`, `mod`, `hmod`, `admin`, `hadmin`).\n"
                "> 3. Mention/ID the supervisor (skip to vouch under yourself).\n"
                "> 4. `<ru/eng>` — RU or ENG staff side. *Can be empty for Head Admin+.*\n\n"
                "> **Shortcut:** `-vouch <@user/UID>` = Trial Mod under your supervision."
            ),
            color=0xFEE75C,
            channel=vouch_ch,
            access=wings_access
        )

    if category == "staff" and topic == "rmdays":
        return make_embed(
            "`-rmdays` — Deduct Promotion Days",
            (
                "> **Usage:**\n"
                "> • `-rmdays <vouchID> <days>` — Deducts days from promotion time.\n"
                "> • `-rmdays <@user/UID> <days>` or `-rmdays <nick> <days>` also work.\n\n"
                "> **Details:**\n"
                "> • `<days>` — **Required**, positive integer.\n"
                "> • Excess days carry over to the next `-vouch`."
            ),
            color=0xFEE75C,
            channel=vouch_ch,
            access=wings_access
        )

    if category == "staff" and topic == "demote":
        return make_embed(
            "`-demote` — Remove or Demote Staff",
            (
                "> **Usage:**\n"
                "> • `-demote <@user/UID> <reason>` — **Removes** user from staff completely.\n"
                "> • `-demote <@user/UID> <role alias> <reason>` — **Demotes** to lower rank.\n\n"
                "> **Details:**\n"
                "> • `<role alias>` — Required for demotion (e.g., `mod`, `hadmin`).\n"
                "> • `<reason>` — **Required** for both forms."
            ),
            color=0xED4245,
            channel=demote_ch,
            access=wings_access
        )

    if category == "staff" and topic == "warn":
        return make_embed(
            "`-warn` — Issue a Warn",
            (
                "> **Usage:** `-warn <@user/UID> <reason>`\n\n"
                "> **Details:**\n"
                "> • `<@user/UID>` — **Required**. Member receiving the warn.\n"
                "> • `<reason>` — **Required**. Why the warn was issued.\n"
                "> • Warn duration is fixed by the system (typically 15 days)."
            ),
            color=0xED4245,
            access=dictator_access
        )

    if category == "staff" and topic == "strike":
        return make_embed(
            "`-strike` — Issue a Strike",
            (
                "> **Usage:** `-strike <@user/UID> <reason>`\n\n"
                "> **Details:**\n"
                "> • `<@user/UID>` — **Required**.\n"
                "> • `<reason>` — **Required**.\n"
                "> • Strike duration is fixed by the system (typically 30 days)."
            ),
            color=0xED4245,
            access=dictator_access
        )

    if category == "staff" and topic == "rmwarn":
        return make_embed(
            "`-rmwarn` — Remove a Warn",
            (
                "> **Usage:** `-rmwarn <id> <reason>`\n\n"
                "> **Details:**\n"
                "> • `<id>` — **Required**. Warn ID from logs / list.\n"
                "> • `<reason>` — **Required**. Why it is removed."
            ),
            color=0xED4245,
            access=dictator_access
        )

    if category == "staff" and topic == "rmstrike":
        return make_embed(
            "`-rmstrike` — Remove a Strike",
            (
                "> **Usage:** `-rmstrike <id> <reason>`\n\n"
                "> **Details:**\n"
                "> • `<id>` — **Required**. Strike ID from logs / list.\n"
                "> • `<reason>` — **Required**."
            ),
            color=0xED4245,
            access=dictator_access
        )

    if category == "staff" and topic == "strikes":
        return make_embed(
            "`-strikes` — View User Strikes",
            (
                "> **Usage:** `-strikes <@user/UID>`\n\n"
                "> **Details:**\n"
                "> • `<@user/UID>` — **Required**. Shows all warns/strikes for the user."
            ),
            color=0xED4245,
            access=dictator_access
        )

    if category == "staff" and topic == "link":
        return make_embed(
            "`-link` — Link Roblox Profile",
            (
                "> **Usage:** `-link <@user/UID>`\n\n"
                "> **Details:**\n"
                "> • Opens a form to attach a Roblox profile to a Discord user.\n"
                "> • In the form, paste the **profile URL** (requested only there)."
            ),
            color=0x5865F2,
            access=staff_access
        )

    if category == "staff" and topic == "unlink":
        return make_embed(
            "`-unlink` — Unlink Roblox Profile",
            (
                "> **Usage:** `-unlink <@user/UID>`\n\n"
                "> **Details:**\n"
                "> • Removes linked profile data from the database.\n"
                "> • A form asks for a **reason** (logged)."
            ),
            color=0x5865F2,
            access=staff_access
        )

    if category == "staff" and topic == "find":
        return make_embed(
            "`-find` — Search Linked Profiles",
            (
                "> **Usage:**\n"
                "> • `-find <@user/UID>` — Shows linked profile for Discord user.\n"
                "> • `-find <url | username | display name | id>` — Finds Discord user from profile data.\n\n"
                "> **Details:**\n"
                "> • Query is **required**."
            ),
            color=0x5865F2,
            access=find_access
        )

    if category == "staff" and topic == "purge":
        return make_embed(
            "`-purge` — Delete Messages",
            (
                "> **Usage:** `-purge <count>`\n\n"
                "> **Details:**\n"
                "> • Deletes up to **9999** recent messages (pinned messages skipped).\n"
                "> • `<count>` — **Required**, 1–9999.\n"
                "> • Raid Manager / RU·ENG Staff — only in limited channels.\n"
                "> • High Staff+ / Owner — any channel."
            ),
            color=0xEB459E,
            channel=f"Limited: {purge}",
            access=purge_access
        )

    if category == "raid" and topic == "find":
        return make_embed(
            "`-find` — Search Linked Profiles",
            (
                "> **Usage:**\n"
                "> • `-find <@user/UID>` — Shows linked profile for Discord user.\n"
                "> • `-find <url | username | display name | id>` — Finds Discord user from profile data.\n\n"
                "> **Details:**\n"
                "> • Query is **required**."
            ),
            color=0x5865F2,
            access=find_access
        )

    if category == "raid" and topic == "purge":
        return make_embed(
            "`-purge` — Delete Messages",
            (
                "> **Usage:** `-purge <count>`\n\n"
                "> **Details:**\n"
                "> • Deletes up to **9999** messages (pins skipped).\n"
                "> • `<count>` — **Required**, 1–9999."
            ),
            color=0xEB459E,
            channel=f"Channels: {purge}",
            access=purge_access
        )

    return _error_embed("Unknown Command", "This help topic doesn't exist.")



class BackButton(discord.ui.Button):
    def __init__(self, bot: commands.Bot, author_id: int, back_to: str, category: str = ""):
        super().__init__(label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️")
        self.bot = bot
        self.author_id = author_id
        self.back_to = back_to
        self.category = category

    async def callback(self, interaction: discord.Interaction):
        if not await _only_author(interaction, self.author_id):
            return
        if self.back_to == "home":
            await _edit(interaction, embed=main_embed(self.bot), view=HelpRootView(self.bot, self.author_id))
        else:
            await _edit(
                interaction,
                embed=category_embed(self.bot, self.category),
                view=TopicView(self.bot, self.author_id, self.category),
            )


class CategorySelect(discord.ui.Select):
    def __init__(self, bot: commands.Bot, author_id: int):
        self.bot = bot
        self.author_id = author_id
        options = [
            discord.SelectOption(label="For General Members", value="general", description="Backup", emoji="👤"),
            discord.SelectOption(label="For Staff", value="staff", description="Each command separately", emoji="🛡️"),
            discord.SelectOption(label="For Raid Managers", value="raid", description="Find, purge", emoji="⚔️"),
        ]
        super().__init__(placeholder="Choose a category…", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        if not await _only_author(interaction, self.author_id):
            return
        key = self.values[0]
        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        if key == "staff" and not _can_staff_help(member):
            return await _edit(
                interaction, embed=_denied_embed("For Staff"), view=HelpRootView(self.bot, self.author_id)
            )
        if key == "raid" and not _can_raid_help(member):
            return await _edit(
                interaction, embed=_denied_embed("For Raid Managers"), view=HelpRootView(self.bot, self.author_id)
            )
        await _edit(interaction, embed=category_embed(self.bot, key), view=TopicView(self.bot, self.author_id, key))


class TopicSelect(discord.ui.Select):
    def __init__(self, bot: commands.Bot, author_id: int, category: str):
        self.bot = bot
        self.author_id = author_id
        self.category = category

        if category == "general":
            options = [
                discord.SelectOption(label="/backup", value="backup", emoji="🎮"),
            ]
        elif category == "staff":
            options = [
                discord.SelectOption(label="-vac / -rmvac", value="vac", emoji="🟢"),
                discord.SelectOption(label="-na / -rmna", value="na", emoji="🔴"),
                discord.SelectOption(label="-vouch", value="vouch", emoji="⭐"),
                discord.SelectOption(label="-rmdays", value="rmdays", emoji="⏱️"),
                discord.SelectOption(label="-demote", value="demote", emoji="⬇️"),
                discord.SelectOption(label="-warn", value="warn", emoji="⚠️"),
                discord.SelectOption(label="-strike", value="strike", emoji="⛔"),
                discord.SelectOption(label="-rmwarn", value="rmwarn", emoji="🧹"),
                discord.SelectOption(label="-rmstrike", value="rmstrike", emoji="🧹"),
                discord.SelectOption(label="-strikes", value="strikes", emoji="📋"),
                discord.SelectOption(label="-link", value="link", emoji="🔗"),
                discord.SelectOption(label="-unlink", value="unlink", emoji="🔓"),
                discord.SelectOption(label="-find", value="find", emoji="🔍"),
                discord.SelectOption(label="-purge", value="purge", emoji="🗑️"),
            ]
        else:
            options = [
                discord.SelectOption(label="-find", value="find", emoji="🔍"),
                discord.SelectOption(label="-purge", value="purge", emoji="🗑️"),
            ]

        super().__init__(placeholder="Choose a command…", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        if not await _only_author(interaction, self.author_id):
            return
        topic = self.values[0]
        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        if self.category == "staff" and not _can_staff_help(member):
            return await _edit(
                interaction, embed=_denied_embed("For Staff"), view=HelpRootView(self.bot, self.author_id)
            )
        if self.category == "raid" and not _can_raid_help(member):
            return await _edit(
                interaction, embed=_denied_embed("For Raid Managers"), view=HelpRootView(self.bot, self.author_id)
            )
        view = discord.ui.View(timeout=180)
        view.add_item(BackButton(self.bot, self.author_id, back_to="category", category=self.category))
        await _edit(interaction, embed=topic_embed(self.bot, self.category, topic), view=view)


class HelpRootView(discord.ui.View):
    def __init__(self, bot: commands.Bot, author_id: int):
        super().__init__(timeout=180)
        self.add_item(CategorySelect(bot, author_id))


class TopicView(discord.ui.View):
    def __init__(self, bot: commands.Bot, author_id: int, category: str):
        super().__init__(timeout=180)
        self.add_item(TopicSelect(bot, author_id, category))
        self.add_item(BackButton(bot, author_id, back_to="home"))


def setup(bot: commands.Bot):
    @bot.command(name="help")
    async def help_command(ctx: commands.Context):
        embed = main_embed(bot)
        view = HelpRootView(bot, ctx.author.id)
        await ctx.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
