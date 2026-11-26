"""In-game raid backup (English only).

/backup in RAID_BACKUP_CHANNEL_ID — enemies text OR tab image file required.
Live status embed in log channel (auto-updated).
Adaptive line model + high-staff ping on alerts.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Optional, List, Tuple, Dict, Any
from urllib.parse import urlparse

import aiohttp
from aiohttp import web

import discord
from discord import app_commands
from discord.ext import commands

from config import (
    RAID_BACKUP_CHANNEL_ID,
    RAID_BACKUP_PING_ROLE_ID,
    RAID_BACKUP_PING_SEC,
    RAID_BACKUP_FINAL_CLOSE_SEC,
    GUILD_ID,
    OWNER_ID,
    OWNER_ROLE_IDS,
    CO_OWNER_ROLE_IDS,
    STAFF_ROLES_IDS,
    HIGH_STAFF_ROLE_ID,
    VERIFIED_ROLE_ID,
    UNVERIFIED_ROLE_ID,
    JOIN_SERVICE_URL,
    JOIN_SERVICE_WEBHOOK_SECRET,
    WEB_PANEL_URL,
    # CUSTOM LINKS: commented out for now
    # BACKUP_LEAK_MIN_IPS,
    # BACKUP_LEAK_MIN_CLICKS,
    # BACKUP_LEAK_WINDOW_SEC,
    # BACKUP_LEAK_WEBHOOK_SECRET,
    # BACKUP_LEAK_WEBHOOK_PORT,
)
from config import RAID_BACKUP_LOG_CHANNEL_ID
from database import (
    rb_create,
    rb_get,
    rb_set_status,
    rb_set_message,
    rb_list_active,
    rb_add_join,
    rb_set_line,
    rb_get_joins,
    rb_is_joined,
    rb_bump_ping,
    rb_set_missed,
    rb_close,
    rb_set_log_message,
    rb_update_link,
    # CUSTOM LINKS: commented out for now
    # rb_set_custom_token,
    # rb_get_by_custom_token,
    # rb_set_leak_info,
    # rb_mark_leak_notified,
    # rb_create_join_token,
    # rb_get_join_token,
    # rb_increment_token_click,
    # rb_get_token_by_backup_and_user,
)
from utils.roqol_parse import parse_roqol_url, build_roblox_join_url
from utils.antinuke import is_owner
from utils.staff_roles import is_staff_member, is_high_staff_member

_ping_task: Optional[asyncio.Task] = None
_MODEL_PATH = Path(__file__).resolve().parent.parent / "data" / "line_model.json"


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


def _log_embed(title: str, color: discord.Color, description: str = "") -> discord.Embed:
    """Standard log embed."""
    return discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )


def _default_model() -> Dict[str, Any]:
    return {
        "version": 1,
        "samples": 0,
        "false_alarms": 0,
        "confirmed_lies": 0,
        "w_no_line_last": 3.0,
        "w_drop_without_move": 2.0,
        "w_below_min": 2.0,
        "w_spike": 5.0,
        "sensitivity": 1.0,
        "note_weights": {},
        "history": [],
    }


def _load_model() -> Dict[str, Any]:
    try:
        if _MODEL_PATH.exists():
            data = json.loads(_MODEL_PATH.read_text(encoding="utf-8"))
            base = _default_model()
            base.update(data)
            return base
    except Exception as e:
        print(f"⚠️ line model load: {e}")
    return _default_model()


def _save_model(model: Dict[str, Any]) -> None:
    try:
        _MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        model["history"] = (model.get("history") or [])[-200:]
        _MODEL_PATH.write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"⚠️ line model save: {e}")


def _tokenize_note(note: str) -> List[str]:
    return re.findall(r"[a-zа-яё0-9]{3,}", (note or "").lower())


def _train_feedback(outcome: str, features: Dict[str, Any], note: str = "") -> None:
    m = _load_model()
    m["samples"] = int(m.get("samples", 0)) + 1
    tokens = _tokenize_note(note)
    m.setdefault("note_weights", {})
    if outcome == "false_alarm":
        m["false_alarms"] = int(m.get("false_alarms", 0)) + 1
        m["w_no_line_last"] = float(m.get("w_no_line_last", 3)) + 0.15
        m["w_drop_without_move"] = float(m.get("w_drop_without_move", 2)) + 0.1
        m["w_below_min"] = float(m.get("w_below_min", 2)) + 0.1
        m["w_spike"] = float(m.get("w_spike", 5)) + 0.1
        m["sensitivity"] = max(0.4, float(m.get("sensitivity", 1.0)) * 0.97)
        for tok in tokens:
            m["note_weights"][tok] = float(m["note_weights"].get(tok, 0.0)) - 0.08
    elif outcome == "confirmed_lie":
        m["confirmed_lies"] = int(m.get("confirmed_lies", 0)) + 1
        m["w_no_line_last"] = max(1.0, float(m.get("w_no_line_last", 3)) - 0.2)
        m["w_drop_without_move"] = max(1.0, float(m.get("w_drop_without_move", 2)) - 0.15)
        m["w_below_min"] = max(1.0, float(m.get("w_below_min", 2)) - 0.15)
        m["sensitivity"] = min(2.0, float(m.get("sensitivity", 1.0)) * 1.04)
        for tok in tokens:
            m["note_weights"][tok] = float(m["note_weights"].get(tok, 0.0)) + 0.12
    m.setdefault("history", []).append({
        "ts": int(time.time()),
        "outcome": outcome,
        "features": features,
        "note": (note or "")[:500],
        "tokens": tokens[:40],
    })
    _save_model(m)


def _valid_url(url: str) -> bool:
    try:
        p = urlparse((url or "").strip())
        return p.scheme in ("http", "https") and bool(p.netloc)
    except Exception:
        return False


def _is_image(att: Optional[discord.Attachment]) -> bool:
    if not att:
        return False
    ct = (att.content_type or "").lower()
    if ct.startswith("image/"):
        return True
    name = (att.filename or "").lower()
    return name.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"))


def _can_force_close(member: Optional[discord.Member]) -> bool:
    if member is None:
        return False
    if is_owner(member.id) or member.id == OWNER_ID:
        return True
    if member.guild and member.guild.owner_id == member.id:
        return True
    try:
        if is_high_staff_member(member) or is_staff_member(member):
            return True
    except Exception:
        pass
    role_ids = set(STAFF_ROLES_IDS or []) | set(OWNER_ROLE_IDS or []) | set(CO_OWNER_ROLE_IDS or [])
    if HIGH_STAFF_ROLE_ID:
        role_ids.add(HIGH_STAFF_ROLE_ID)
    return any(r.id in role_ids for r in member.roles)


def _parse_line(value: str) -> Optional[int]:
    if not value:
        return None
    s = value.strip().lower()
    if s in ("-", "none", "no", "n/a", "na", "no line"):
        return None
    m = re.search(r"(\d+)", s)
    if not m:
        return None
    try:
        n = int(m.group(1))
        return n if n >= 0 else None
    except Exception:
        return None


async def _log_channel(bot: commands.Bot) -> Optional[discord.TextChannel]:
    if not RAID_BACKUP_LOG_CHANNEL_ID:
        return None
    ch = bot.get_channel(RAID_BACKUP_LOG_CHANNEL_ID)
    if isinstance(ch, discord.TextChannel):
        return ch
    try:
        ch = await bot.fetch_channel(RAID_BACKUP_LOG_CHANNEL_ID)
        return ch if isinstance(ch, discord.TextChannel) else None
    except Exception:
        return None


async def _log(bot: commands.Bot, embed: discord.Embed, view: Optional[discord.ui.View] = None, content: Optional[str] = None) -> None:
    ch = await _log_channel(bot)
    if not ch:
        return
    try:
        kwargs = {}
        if content:
            kwargs["content"] = content
        if view is not None:
            kwargs["view"] = view
        await ch.send(embed=embed, **kwargs)
    except Exception as e:
        print(f"⚠️ backup log: {e}")


# ===== CUSTOM LINKS: _convert_to_custom_link / _get_user_custom_link (commented out for now) =====
# async def _convert_to_custom_link(roblox_url: str, discord_id: int, backup_id: int, bot: commands.Bot) -> Optional[str]:
#     """
#     Convert RoQoL/Roblox link → personal tracked custom URL via join service.
#     Tries /convert then /v1/instance/resolve + /issue.
#     """
#     base = (JOIN_SERVICE_URL or "").rstrip("/")
#     if not base:
#         print("[join] JOIN_SERVICE_URL is empty — custom links disabled")
#         return None
#     try:
#         import aiohttp
#         import os
#         api_key = (os.getenv("JOIN_API_KEY") or "").strip()
#         headers = {"Content-Type": "application/json"}
#         if api_key:
#             headers["X-Api-Key"] = api_key
#         webhook_url = f"{WEB_PANEL_URL}/webhook/join-service/leak" if WEB_PANEL_URL else None
#         payload = {
#             "roqol_url": roblox_url,
#             "discord_id": int(discord_id),
#             "backup_id": int(backup_id),
#             "note": f"Backup #{backup_id} - User {discord_id}",
#         }
#         if webhook_url:
#             payload["webhook_url"] = webhook_url
#             payload["webhook_secret"] = JOIN_SERVICE_WEBHOOK_SECRET
#         timeout = aiohttp.ClientTimeout(total=20)
#         async with aiohttp.ClientSession(timeout=timeout) as session:
#             # 1) Legacy /convert
#             try:
#                 async with session.post(f"{base}/convert", json=payload, headers=headers) as resp:
#                     body = await resp.text()
#                     if resp.status == 200:
#                         import json as _json
#                         data = _json.loads(body) if body else {}
#                         custom_url = data.get("custom_url") or data.get("url")
#                         if custom_url:
#                             print(f"[join] convert OK backup=#{backup_id} user={discord_id}: {custom_url}")
#                             return custom_url
#                     else:
#                         print(f"[join] /convert {resp.status}: {body[:200]}")
#             except Exception as e:
#                 print(f"[join] /convert error: {e}")
#
#             # 2) v1 resolve + issue
#             try:
#                 resolve_payload = {
#                     "roqol_url": roblox_url,
#                     "backup_id": int(backup_id),
#                     "host_discord_id": int(discord_id),
#                 }
#                 async with session.post(
#                     f"{base}/v1/instance/resolve", json=resolve_payload, headers=headers
#                 ) as resp:
#                     data = await resp.json(content_type=None)
#                     if resp.status >= 400:
#                         print(f"[join] resolve {resp.status}: {data}")
#                         return None
#                     instance_id = data.get("instance_id")
#                 if not instance_id:
#                     print("[join] resolve: no instance_id")
#                     return None
#                 async with session.post(
#                     f"{base}/v1/instance/{instance_id}/issue",
#                     json={"discord_id": int(discord_id)},
#                     headers=headers,
#                 ) as resp:
#                     data = await resp.json(content_type=None)
#                     if resp.status >= 400:
#                         print(f"[join] issue {resp.status}: {data}")
#                         return None
#                     custom_url = data.get("custom_url") or data.get("url")
#                     if custom_url:
#                         print(f"[join] v1 issue OK: {custom_url}")
#                         return custom_url
#             except Exception as e:
#                 print(f"[join] v1 path error: {e}")
#         return None
#     except Exception as e:
#         print(f"[join] fatal: {e}")
#         return None
#
#
# async def _get_user_custom_link(roblox_url: str, discord_id: int, backup_id: int, bot: commands.Bot) -> Optional[str]:
#     """
#     Get a unique custom link for a specific user for a backup.
#     Calls the join service to create a new token for this user.
#     """
#     return await _convert_to_custom_link(roblox_url, discord_id, backup_id, bot)
# ===== END CUSTOM LINKS: _convert_to_custom_link / _get_user_custom_link =====


def _public_embed(row: Tuple) -> discord.Embed:
    """Registration card in backup channel."""
    bid = int(row[0])
    creator_id = int(row[1])
    description = (row[3] or "").strip()
    tab_url = row[4] or ""
    status = row[5]

    status_info = {
        "active": {"color": discord.Color.blurple(), "label": "🟢 Active", "emoji": "🟢"},
        "closing": {"color": discord.Color.orange(), "label": "🟡 Closing", "emoji": "🟡"},
        "closed": {"color": discord.Color.dark_grey(), "label": "⚫ Closed", "emoji": "⚫"},
    }.get(status, {"color": discord.Color.blurple(), "label": "🟢 Active", "emoji": "🟢"})

    if status == "closed":
        title = "⚫ Backup Closed"
    else:
        title = "📋 New Backup Registration"

    e = _log_embed(title, status_info["color"])
    e.add_field(name="👑 Host", value=f"<@{creator_id}> (`{creator_id}`)", inline=True)
    e.add_field(name="📊 Status", value=f"`{status_info['label']}`", inline=True)
    e.add_field(name="​", value="​", inline=True)  # Spacer

    # Enemies/Description field
    if description:
        e.add_field(name="⚔️ Enemies / Notes", value=description[:1000], inline=False)
    elif tab_url:
        e.add_field(name="⚔️ Enemies / Notes", value="*Tab image attached — see above*", inline=False)

    if status == "active":
        e.add_field(
            name="🔗 Get Server Link",
            value="> Press the **🔗 Get backup link** button below to receive your personal tracked invite.\n"
                  "> The link is shown **only to you** and is not shared publicly.",
            inline=False,
        )

    e.set_footer(text=f"Backup ID: {bid} • Created by {creator_id}")
    if tab_url:
        e.set_image(url=tab_url)
    return e


async def _build_live_embed(row: Tuple) -> discord.Embed:
    """Single auto-updated status embed (log channel)."""
    bid = int(row[0])
    creator_id = int(row[1])
    link = row[2] or ""
    description = (row[3] or "").strip()
    tab_url = row[4] or ""
    status = row[5]
    closed_by = row[13] if len(row) > 13 else None

    # Leak info (new columns at the end)
    leak_detected_at = row[18] if len(row) > 18 else None
    leak_hits = row[19] if len(row) > 19 else None
    leak_unique_ips = row[20] if len(row) > 20 else None
    leak_reason = row[21] if len(row) > 21 else None
    leak_discord_id = row[22] if len(row) > 22 else None
    leak_notified = row[23] if len(row) > 23 else 0

    status_info = {
        "active": {"label": "🟢 Active", "color": discord.Color.green()},
        "closing": {"label": "🟡 Closing", "color": discord.Color.orange()},
        "closed": {"label": "⚫ Over", "color": discord.Color.dark_grey()},
    }.get(status, {"label": "🟢 Active", "color": discord.Color.green()})

    # If there's an un-notified leak, change color to red and add alert
    color = status_info["color"]
    leak_alert = False
    if leak_detected_at and not leak_notified:
        color = discord.Color.red()
        leak_alert = True

    joins = await rb_get_joins(bid)
    lines = []
    for j in joins[:40]:
        uid = int(j.get("user_id", 0))
        nick = j.get("nickname") or "?"
        ts = int(j.get("line_set_at") or j.get("joined_at") or 0)
        time_txt = f"<t:{ts}:t>" if ts else "?"
        lines.append(f"• <@{uid}> (`{nick}`) — {time_txt}")
    joined_block = "\n".join(lines) if lines else "> _Nobody joined yet_"

    e = _log_embed(f"📋 BACKUP #{bid}", color)
    e.add_field(name="👑 Host", value=f"<@{creator_id}> (`{creator_id}`)", inline=True)
    e.add_field(name="📊 Status", value=f"`{status_info['label']}`", inline=True)
    if status == "closed" and closed_by:
        e.add_field(name="🛑 Closed by", value=f"<@{int(closed_by)}> (`{int(closed_by)}`)", inline=True)
    else:
        e.add_field(name="🛑 Closed by", value="—", inline=True)

    e.add_field(name="👥 Joined Users", value=joined_block[:1024], inline=False)

    if description:
        e.add_field(name="⚔️ Enemies / Info", value=description[:500], inline=False)

    e.add_field(name="🔗 Backup Link", value=link or "> _Not available_", inline=False)

    # Add leak info if present
    if leak_detected_at:
        leak_text = (
            f"> **🚨 LEAK DETECTED** <t:{leak_detected_at}:R>\n"
            f"> **Leaked by:** <@{leak_discord_id}> (`{leak_discord_id}`)\n"
            f"> **Hits:** `{leak_hits}` | **Unique IPs:** `{leak_unique_ips}`\n"
            f"> **Reason:** {leak_reason}"
        )
        e.add_field(name="⚠️ Leak Alert", value=leak_text, inline=False)
        if not leak_notified:
            e.add_field(name="🔔 Notification", value="> High staff notification **pending...**", inline=False)
        elif leak_alert:
            e.add_field(name="🔔 Notification", value="> High staff **already notified**", inline=False)

    if tab_url:
        e.set_image(url=tab_url)
    e.set_footer(text=f"Backup ID: {bid} • Auto-updated")
    return e


async def _refresh_live_embed(bot: commands.Bot, backup_id: int) -> None:
    row = await rb_get(backup_id)
    if not row:
        return
    embed = await _build_live_embed(row)
    log_mid = None
    if len(row) > 15 and row[15]:
        log_mid = int(row[15])
    ch = await _log_channel(bot)
    if not ch:
        return
    if log_mid:
        try:
            msg = await ch.fetch_message(log_mid)
            await msg.edit(embed=embed)
            return
        except Exception:
            pass
    try:
        msg = await ch.send(embed=embed)
        await rb_set_log_message(backup_id, msg.id)
    except Exception as e:
        print(f"⚠️ live embed: {e}")


def analyze_line_claim(
    joins: list,
    user_id: int,
    claim_status: str,
    claim_line: Optional[int],
) -> Tuple[bool, str, Dict[str, Any]]:
    model = _load_model()
    sens = float(model.get("sensitivity", 1.0))
    w_no = float(model.get("w_no_line_last", 3)) * sens
    w_drop = float(model.get("w_drop_without_move", 2)) * sens
    w_min = float(model.get("w_below_min", 2)) * sens
    w_spike = float(model.get("w_spike", 5)) * sens

    prior: List[Tuple[int, int, int]] = []
    for j in joins:
        j_uid = int(j.get("user_id", 0))
        if j_uid == user_id:
            continue
        st = j.get("line_status") or "pending"
        if st != "set":
            continue
        ln = _parse_line(j.get("queue_pos") or "")
        if ln is None:
            continue
        set_at = int(j.get("line_set_at") or j.get("joined_at") or 0)
        prior.append((j_uid, ln, set_at))

    features: Dict[str, Any] = {
        "claim_status": claim_status,
        "claim_line": claim_line,
        "prior_count": len(prior),
    }
    if not prior:
        return False, "", features

    prior.sort(key=lambda x: x[2])
    recent = prior[-5:]
    last_line = recent[-1][1]
    max_recent = max(x[1] for x in recent)
    min_recent = min(x[1] for x in recent)
    decreasing = sum(1 for a, b in zip(recent, recent[1:]) if b[1] < a[1])
    queue_moving = decreasing >= max(1, len(recent) // 2)
    features.update({
        "last_line": last_line,
        "max_recent": max_recent,
        "min_recent": min_recent,
        "queue_moving": queue_moving,
    })

    flagged = False
    reason = ""

    if claim_status == "none":
        if last_line >= w_no and not queue_moving:
            flagged, reason = True, (
                f"Claimed **no line**, but last reported line was **{last_line}** "
                f"(recent {min_recent}–{max_recent})."
            )
        elif last_line >= w_no + 2:
            flagged, reason = True, (
                f"Claimed **no line** while last joiner reported **{last_line}**."
            )
    elif claim_line is not None:
        if claim_line < min_recent and not queue_moving and (min_recent - claim_line) >= w_min:
            flagged, reason = True, (
                f"Claimed **{claim_line}**, recent range **{min_recent}–{max_recent}**."
            )
        elif claim_line < last_line - w_drop and not queue_moving:
            flagged, reason = True, (
                f"Claimed **{claim_line}** after last report **{last_line}**."
            )
        elif claim_line > max_recent + w_spike:
            flagged, reason = True, (
                f"Claimed **{claim_line}** far above recent max **{max_recent}**."
            )

    hist = model.get("history") or []
    similar_fa = similar_lie = 0
    for h in hist[-80:]:
        hf = h.get("features") or {}
        if hf.get("claim_status") != claim_status:
            continue
        if claim_status == "set" and claim_line is not None and hf.get("claim_line") is not None:
            if abs(int(hf.get("claim_line") or 0) - claim_line) > 2:
                continue
        if hf.get("queue_moving") != queue_moving:
            continue
        if abs(int(hf.get("last_line") or 0) - last_line) > 3:
            continue
        if h.get("outcome") == "false_alarm":
            similar_fa += 1
        elif h.get("outcome") == "confirmed_lie":
            similar_lie += 1
    if similar_fa + similar_lie >= 3:
        if similar_lie > similar_fa * 1.5:
            flagged, reason = True, (
                f"Pattern matches past **confirmed** false lines "
                f"({similar_lie} lies vs {similar_fa} false alarms)."
            )
        elif similar_fa > similar_lie * 1.5:
            flagged, reason = False, ""

    return flagged, reason, features


class SolvedModal(discord.ui.Modal, title="Mark as solved"):
    note = discord.ui.TextInput(
        label="Explanation (required)",
        placeholder="Why is this not a false line?",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=500,
    )

    def __init__(self, backup_id: int, target_user_id: int, features: dict):
        super().__init__()
        self.backup_id = backup_id
        self.target_user_id = target_user_id
        self.features = features or {}

    async def on_submit(self, interaction: discord.Interaction):
        if not isinstance(interaction.user, discord.Member) or not _can_force_close(interaction.user):
            return await interaction.response.send_message("Staff only.", ephemeral=True)
        explanation = str(self.note.value).strip()
        _train_feedback("false_alarm", self.features, note=explanation)
        await interaction.response.send_message("Marked solved. Model updated.", ephemeral=True)
        try:
            if interaction.message and interaction.message.embeds:
                embed = interaction.message.embeds[0]
                embed.color = discord.Color.green()
                embed.add_field(name="Staff note", value=explanation[:500], inline=False)
                embed.set_footer(text=f"Solved by {interaction.user}")
                await interaction.message.edit(embed=embed, view=None)
        except Exception:
            pass


class LineModerationView(discord.ui.View):
    def __init__(self, backup_id: int, target_user_id: int, features: dict = None):
        super().__init__(timeout=None)
        self.backup_id = backup_id
        self.target_user_id = target_user_id
        self.features = features or {}
        self.solved_btn.custom_id = f"brsq:rb:line:solved:{backup_id}:{target_user_id}"
        self.unverify_btn.custom_id = f"brsq:rb:line:unverify:{backup_id}:{target_user_id}"

    @discord.ui.button(label="Solved", style=discord.ButtonStyle.success)
    async def solved_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not _can_force_close(interaction.user):
            return await interaction.response.send_message("Staff only.", ephemeral=True)
        await interaction.response.send_modal(
            SolvedModal(self.backup_id, self.target_user_id, self.features)
        )

    @discord.ui.button(label="Unverify user", style=discord.ButtonStyle.danger)
    async def unverify_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not _can_force_close(interaction.user):
            return await interaction.response.send_message("Staff only.", ephemeral=True)
        guild = interaction.guild
        if not guild:
            return await interaction.response.send_message("No guild.", ephemeral=True)
        member = guild.get_member(self.target_user_id)
        if not member:
            try:
                member = await guild.fetch_member(self.target_user_id)
            except Exception:
                member = None
        if not member:
            return await interaction.response.send_message("User not on server.", ephemeral=True)
        _train_feedback("confirmed_lie", self.features, note="unverified by staff")
        try:
            verified = guild.get_role(VERIFIED_ROLE_ID) if VERIFIED_ROLE_ID else None
            unverified = guild.get_role(UNVERIFIED_ROLE_ID) if UNVERIFIED_ROLE_ID else None
            if verified and verified in member.roles:
                await member.remove_roles(verified, reason=f"Backup line by {interaction.user}")
            if unverified and unverified not in member.roles:
                await member.add_roles(unverified, reason=f"Backup line by {interaction.user}")
            await interaction.response.send_message(f"Unverified {member.mention}.", ephemeral=True)
            try:
                if interaction.message and interaction.message.embeds:
                    embed = interaction.message.embeds[0]
                    embed.color = discord.Color.red()
                    embed.set_footer(text=f"Unverified by {interaction.user}")
                    await interaction.message.edit(embed=embed, view=None)
            except Exception:
                pass
        except Exception as e:
            if not interaction.response.is_done():
                await interaction.response.send_message(f"Failed: {e}", ephemeral=True)


def _row_field(row, *keys, index=None, default=None):
    """Support tuple rows (legacy) and dict rows."""
    if row is None:
        return default
    if isinstance(row, dict):
        for k in keys:
            if k in row and row[k] is not None:
                return row[k]
        return default
    if index is not None:
        try:
            return row[index]
        except Exception:
            return default
    return default


async def _give_backup_link(interaction: discord.Interaction, backup_id: int):
    """Issue direct backup link — ephemeral only.
    Assumes interaction.response.send_message() was already called with "generating..." embed.
    """
    row = await rb_get(backup_id)
    status = _row_field(row, "status", index=5)
    if not row or status not in ("active", "closing"):
        return await interaction.edit_original_response(
            content="This backup is closed. Buttons are disabled.", embed=None
        )

    # Get direct link from backup (row[2] = link field)
    direct_link = _row_field(row, "link", index=2)
    if not direct_link:
        return await interaction.edit_original_response(
            content="No direct link available for this backup.", embed=None
        )

    # Discord display name only — no modal
    nick = (
        getattr(interaction.user, "display_name", None)
        or getattr(interaction.user, "global_name", None)
        or interaction.user.name
    )
    try:
        await rb_add_join(
            backup_id, interaction.user.id, str(nick)[:64], "", int(time.time()), line_status="none"
        )
    except Exception as e:
        print(f"[rb] add_join: {e}")

    link_embed = _success_embed(
        "🔗 Your Backup Link",
        "> **Here is your personal backup link — do not share it with anyone!**\n"
        "> Sharing this link may result in punishment.\n\n"
        f"> **Link:** ||{direct_link}||\n\n"
        "> _This link is unique to you and tracked._"
    )
    link_embed.set_footer(text=f"Backup ID: {backup_id} • Generated for you only")
    # Edit the "generating..." message to show the final link
    await interaction.edit_original_response(embed=link_embed)
    try:
        await _refresh_live_embed(interaction.client, backup_id)
    except Exception:
        pass


class LineNumberModal(discord.ui.Modal, title="Your line"):
    line = discord.ui.TextInput(
        label="Line / queue number",
        placeholder="e.g. 5",
        required=True,
        max_length=16,
    )

    def __init__(self, backup_id: int):
        super().__init__()
        self.backup_id = backup_id

    async def on_submit(self, interaction: discord.Interaction):
        raw = str(self.line.value).strip()
        num = _parse_line(raw)
        if num is None:
            return await interaction.response.send_message(
                "Enter a valid number, or use **No line**.", ephemeral=True
            )
        await _apply_line(interaction, self.backup_id, status="set", line_num=num, raw=str(num))


class LinePromptView(discord.ui.View):
    def __init__(self, backup_id: int):
        super().__init__(timeout=3600)
        self.backup_id = backup_id

    @discord.ui.button(label="Set line", style=discord.ButtonStyle.primary)
    async def set_line(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(LineNumberModal(self.backup_id))

    @discord.ui.button(label="No line", style=discord.ButtonStyle.secondary)
    async def no_line(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _apply_line(interaction, self.backup_id, status="none", line_num=None, raw="-")


async def _apply_line(
    interaction: discord.Interaction,
    backup_id: int,
    status: str,
    line_num: Optional[int],
    raw: str,
):
    row = await rb_get(backup_id)
    if not row or row[5] not in ("active", "closing"):
        return await interaction.response.send_message("Backup is closed.", ephemeral=True)

    joins = await rb_get_joins(backup_id)
    suspicious, reason, features = analyze_line_claim(
        joins, interaction.user.id, status, line_num
    )
    await rb_set_line(backup_id, interaction.user.id, raw, status, int(time.time()))
    label = "no line" if status == "none" else f"line {line_num}"
    await interaction.response.send_message(f"✅ Saved: **{label}**.", ephemeral=True)
    await _refresh_live_embed(interaction.client, backup_id)

    if suspicious:
        ping = f"<@&{HIGH_STAFF_ROLE_ID}>" if HIGH_STAFF_ROLE_ID else ""
        model = _load_model()
        warn = _log_embed(
            "⚠️ Suspicious Line Report",
            discord.Color.orange(),
            f"> **Backup:** `#{backup_id}`\n"
            f"> **User:** {interaction.user.mention} (`{interaction.user.id}`)\n"
            f"> **Claim:** `{label}`\n\n"
            f"> **Reason:** {reason}\n\n"
            f"> **Model Sensitivity:** `{model.get('sensitivity', 1):.2f}` · **Samples:** `{model.get('samples', 0)}`"
        )
        warn.add_field(
            name="📊 Analysis Features",
            value="\n".join(f"> `{k}`: `{v}`" for k, v in features.items()),
            inline=False,
        )
        warn.set_footer(text=f"Reported by system • Use buttons below to review")
        await _log(
            interaction.client,
            warn,
            view=LineModerationView(backup_id, interaction.user.id, features),
            content=ping or None,
        )


class CreatorConfirmView(discord.ui.View):
    def __init__(self, backup_id: int):
        super().__init__(timeout=3600)
        self.backup_id = backup_id

    @discord.ui.button(label="Backup is over", style=discord.ButtonStyle.danger)
    async def over(self, interaction: discord.Interaction, button: discord.ui.Button):
        row = await rb_get(self.backup_id)
        if not row or int(row[1]) != interaction.user.id:
            return await interaction.response.send_message("Only the host.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send(f"⏳ Closing backup #{self.backup_id}...", ephemeral=True)
        asyncio.create_task(_close_backup(interaction.client, self.backup_id, interaction.user.id, "host_confirmed"))
        self.stop()

    @discord.ui.button(label="Still going", style=discord.ButtonStyle.success)
    async def alive(self, interaction: discord.Interaction, button: discord.ui.Button):
        row = await rb_get(self.backup_id)
        if not row or int(row[1]) != interaction.user.id:
            return await interaction.response.send_message("Only the host.", ephemeral=True)
        await rb_set_status(self.backup_id, "active")
        await rb_set_missed(self.backup_id, 0)
        await rb_bump_ping(self.backup_id, int(time.time()))
        await interaction.response.send_message("OK — backup stays active.", ephemeral=True)
        self.stop()


class PingView(discord.ui.View):
    def __init__(self, backup_id: int):
        super().__init__(timeout=RAID_BACKUP_PING_SEC + RAID_BACKUP_FINAL_CLOSE_SEC + 60)
        self.backup_id = backup_id

    @discord.ui.button(label="Yes", style=discord.ButtonStyle.success)
    async def yes(self, interaction: discord.Interaction, button: discord.ui.Button):
        row = await rb_get(self.backup_id)
        if not row or int(row[1]) != interaction.user.id:
            return await interaction.response.send_message("Only the host.", ephemeral=True)
        await rb_set_status(self.backup_id, "active")
        await rb_set_missed(self.backup_id, 0)
        await rb_bump_ping(self.backup_id, int(time.time()))
        await interaction.response.send_message("✅ Timer reset.", ephemeral=True)
        self.stop()

    @discord.ui.button(label="No, it's over", style=discord.ButtonStyle.danger)
    async def no(self, interaction: discord.Interaction, button: discord.ui.Button):
        row = await rb_get(self.backup_id)
        if not row or int(row[1]) != interaction.user.id:
            return await interaction.response.send_message("Only the host.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send(f"⏳ Closing backup #{self.backup_id}...", ephemeral=True)
        asyncio.create_task(_close_backup(interaction.client, self.backup_id, interaction.user.id, "host_said_over"))
        self.stop()


class BackupActionView(discord.ui.View):
    def __init__(self, backup_id: int):
        super().__init__(timeout=None)
        self.backup_id = backup_id
        self.get_btn.custom_id = f"brsq:rb:get:{backup_id}"
        self.over_btn.custom_id = f"brsq:rb:over:{backup_id}"

    @discord.ui.button(label="Get backup link", style=discord.ButtonStyle.success, emoji="🔗")
    async def get_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Send immediate "generating..." response to avoid 3s timeout AND give instant feedback
        generating_embed = _info_embed(
            "⏳ Generating Your Backup Link",
            "> Please wait while we create your unique tracked link..."
        )
        await interaction.response.send_message(embed=generating_embed, ephemeral=True)

        row = await rb_get(self.backup_id)
        if not row or row[5] == "closed":
            return await interaction.edit_original_response(
                content="This backup is over. Buttons no longer work.", embed=None
            )
        if row[5] not in ("active", "closing"):
            return await interaction.edit_original_response(
                content="This backup is not available.", embed=None
            )
        await _give_backup_link(interaction, self.backup_id)

    @discord.ui.button(label="Over", style=discord.ButtonStyle.secondary, emoji="🏁")
    async def over_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        row = await rb_get(self.backup_id)
        if not row or row[5] == "closed":
            return await interaction.response.send_message(
                "This backup is already over.", ephemeral=True
            )

        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        is_host = int(row[1]) == interaction.user.id
        force = _can_force_close(member)

        if force or is_host:
            # Defer immediately to avoid 3s timeout
            await interaction.response.defer(ephemeral=True)
            # Send immediate followup so user sees response
            await interaction.followup.send(f"⏳ Closing backup #{self.backup_id}...", ephemeral=True)
            # Run actual close in background to avoid blocking
            reason = "host_over_button" if is_host else "staff_force"
            asyncio.create_task(_close_backup(interaction.client, self.backup_id, interaction.user.id, reason))
            return

        if not await rb_is_joined(self.backup_id, interaction.user.id):
            return await interaction.response.send_message(
                "Get the link first, then you can request close.", ephemeral=True
            )

        await interaction.response.defer(ephemeral=True)
        if row[5] == "active":
            await rb_set_status(self.backup_id, "closing")

        # Send DM to host in background to avoid blocking the response
        async def _send_host_dm():
            try:
                host = await interaction.client.fetch_user(int(row[1]))
                dm_embed = _warning_embed(
                    f"🏁 Close Request — Backup #{self.backup_id}",
                    f"> {interaction.user.mention} requested to close this backup.\n"
                    f"> **It will NOT close until you confirm.**"
                )
                dm_embed.add_field(
                    name="👤 Requested by",
                    value=f"{interaction.user.mention} (`{interaction.user.id}`)",
                    inline=False,
                )
                dm_embed.set_footer(text="Use the buttons below to confirm or deny")
                await host.send(embed=dm_embed, view=CreatorConfirmView(self.backup_id))
            except Exception as e:
                print(f"⚠️ host DM: {e}")

        asyncio.create_task(_send_host_dm())
        await interaction.followup.send("Close request sent to the host.", ephemeral=True)


async def _close_backup(bot: commands.Bot, backup_id: int, closed_by: int, reason: str) -> None:
    row = await rb_get(backup_id)
    if not row or row[5] == "closed":
        return
    now = int(time.time())
    await rb_close(backup_id, closed_by, reason, now)
    row = await rb_get(backup_id)

    channel_id = int(row[7] or 0)
    message_id = int(row[6] or 0)
    ch = bot.get_channel(channel_id)
    if isinstance(ch, discord.TextChannel) and message_id:
        try:
            msg = await ch.fetch_message(message_id)
            # Remove buttons permanently when over
            await msg.edit(embed=_public_embed(row), view=None)
            await msg.reply("# OVER | DONE")
        except Exception as e:
            print(f"⚠️ close edit: {e}")

    await _refresh_live_embed(bot, backup_id)


async def _ping_loop(bot: commands.Bot) -> None:
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            now = int(time.time())
            for row in await rb_list_active():
                bid = int(row[0])
                creator_id = int(row[1])
                last_ping = int(row[9] or row[8] or 0)
                missed = int(row[10] or 0)

                # ===== CUSTOM LINKS: Leak detection in ping loop (commented out for now) =====
                # # Check for new leaks that haven't been notified yet
                # leak_detected_at = row[18] if len(row) > 18 else None
                # leak_notified = row[23] if len(row) > 23 else 0
                # leak_hits = row[19] if len(row) > 19 else None
                # leak_unique_ips = row[20] if len(row) > 20 else None
                # leak_reason = row[21] if len(row) > 21 else None
                # leak_discord_id = row[22] if len(row) > 22 else None
                #
                # if leak_detected_at and not leak_notified:
                #     # New leak detected! Update live embed and ping high staff
                #     await _notify_leak(bot, bid, row, leak_detected_at, leak_hits, leak_unique_ips, leak_reason, leak_discord_id)
                #     await rb_mark_leak_notified(bid)
                #     # Refresh the embed to show leak info
                #     await _refresh_live_embed(bot, bid)
# ===== END CUSTOM LINKS: Leak detection in ping loop =====

                if missed >= 2 and now - last_ping >= RAID_BACKUP_FINAL_CLOSE_SEC:
                    await _close_backup(bot, bid, bot.user.id if bot.user else 0, "auto_timeout")
                    try:
                        u = await bot.fetch_user(creator_id)
                        await u.send(f"Backup #{bid} was auto-closed (no response to pings).")
                    except Exception:
                        pass
                    continue
                if now - last_ping < RAID_BACKUP_PING_SEC:
                    continue
                warning = missed >= 1
                try:
                    u = await bot.fetch_user(creator_id)
                    if warning:
                        ping_embed = _warning_embed(
                            f"⚠️ Backup Check — #{bid}",
                            f"> Is backup **#{bid}** still going?\n"
                            f"> **Second reminder** — no answer → auto-close in 5 minutes."
                        )
                    else:
                        ping_embed = _info_embed(
                            f"📋 Backup Check — #{bid}",
                            f"> Is your backup **#{bid}** still going?"
                        )
                    ping_embed.set_footer(text="Respond using the buttons below")
                    await u.send(embed=ping_embed, view=PingView(bid))
                    await rb_set_missed(bid, missed + 1)
                    await rb_bump_ping(bid, now)
                except Exception as e:
                    print(f"⚠️ ping {bid}: {e}")
                    await rb_bump_ping(bid, now)
                    await rb_set_missed(bid, missed + 1)
        except Exception as e:
            print(f"⚠️ ping loop: {e}")
        await asyncio.sleep(min(60, max(15, RAID_BACKUP_PING_SEC // 15)))


# ===== CUSTOM LINKS: _notify_leak (commented out for now) =====
# async def _notify_leak(bot: commands.Bot, backup_id: int, row: Tuple, leak_detected_at: int, hits: int, unique_ips: int, reason: str, discord_id: int) -> None:
#     """Send leak notification to log channel and ping high staff."""
#     ch = await _log_channel(bot)
#     if not ch:
#         return
#
#     bid = int(row[0])
#     creator_id = int(row[1])
#     log_mid = row[15] if len(row) > 15 else None
#
#     ping = f"<@&{HIGH_STAFF_ROLE_ID}>" if HIGH_STAFF_ROLE_ID else ""
#
#     leak_embed = discord.Embed(
#         title="🚨 BACKUP LINK LEAK DETECTED",
#         description=(
#             f"**Backup:** #{bid}\n"
#             f"**Hosted by:** <@{creator_id}>\n"
#             f"**Leaked by:** <@{discord_id}> (`{discord_id}`)\n"
#             f"**Detected:** <t:{leak_detected_at}:R> (<t:{leak_detected_at}:F>)\n"
#             f"**Hits:** {hits}\n"
#             f"**Unique IPs:** {unique_ips}\n"
#             f"**Reason:** {reason}"
#         ),
#         color=discord.Color.red(),
#         timestamp=discord.utils.utcnow(),
#     )
#     leak_embed.set_footer(text=f"Backup ID {bid} • Join Service Leak Detection")
#
#     try:
#         await ch.send(content=ping or None, embed=leak_embed)
#         print(f"✅ Leak notification sent for backup #{bid}")
#     except Exception as e:
#         print(f"⚠️ Failed to send leak notification for backup #{bid}: {e}")
# ===== END CUSTOM LINKS: _notify_leak =====



class TabUploadView(discord.ui.View):
    """After /backup — optional image upload without Attachment slash param (no auto message.txt)."""

    def __init__(self, backup_id: int, user_id: int):
        super().__init__(timeout=120)
        self.backup_id = backup_id
        self.user_id = user_id

    @discord.ui.button(label="Attach tab image", style=discord.ButtonStyle.primary, emoji="🖼️")
    async def attach(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message("Only the host can attach the tab.", ephemeral=True)
        row = await rb_get(self.backup_id)
        if not row or row[5] == "closed":
            return await interaction.response.send_message("Backup is closed.", ephemeral=True)

        await interaction.response.send_message(
            "Send **one image** in this channel within **60 seconds** (png/jpg/gif/webp).\n"
            "Do **not** send text files.",
            ephemeral=True,
        )

        def check(m: discord.Message) -> bool:
            return (
                m.author.id == self.user_id
                and m.channel.id == interaction.channel_id
                and bool(m.attachments)
            )

        try:
            msg = await interaction.client.wait_for("message", timeout=60.0, check=check)
        except asyncio.TimeoutError:
            return await interaction.followup.send("Timed out — no image received.", ephemeral=True)

        att = msg.attachments[0]
        if not _is_image(att):
            try:
                await msg.delete()
            except Exception:
                pass
            return await interaction.followup.send(
                f"`{att.filename}` is not an image. Tab not updated.",
                ephemeral=True,
            )

        # update tab_url in DB
        try:
            from database import db_conn
            async with db_conn() as db:
                await db.execute(
                    "UPDATE raid_backups SET tab_url = ? WHERE id = ?",
                    (att.url, self.backup_id),
                )
                await db.commit()
        except Exception as e:
            return await interaction.followup.send(f"Failed to save tab: {e}", ephemeral=True)

        row = await rb_get(self.backup_id)
        channel_id = int(row[7] or 0)
        message_id = int(row[6] or 0)
        ch = interaction.client.get_channel(channel_id)
        if isinstance(ch, discord.TextChannel) and message_id:
            try:
                m = await ch.fetch_message(message_id)
                await m.edit(embed=_public_embed(row))
            except Exception:
                pass
        await _refresh_live_embed(interaction.client, self.backup_id)
        try:
            await msg.delete()
        except Exception:
            pass
        button.disabled = True
        try:
            await interaction.edit_original_response(view=self)
        except Exception:
            pass
        await interaction.followup.send("✅ Tab image attached.", ephemeral=True)

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary)
    async def skip(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message("Only the host.", ephemeral=True)
        row = await rb_get(self.backup_id)
        enemies = (row[3] or "").strip() if row else ""
        tab_url = (row[4] or "").strip() if row else ""
        if not enemies and not tab_url:
            return await interaction.response.send_message(
                "Enemies text is empty — you **must** attach a tab image (cannot skip).",
                ephemeral=True,
            )
        await interaction.response.send_message("OK — no tab.", ephemeral=True)
        self.stop()



def setup(bot: commands.Bot):
    global _ping_task

    async def _restore() -> None:
        try:
            for row in await rb_list_active():
                # only re-bind buttons for non-closed
                if row[5] != "closed":
                    bot.add_view(BackupActionView(int(row[0])))
        except Exception as e:
            print(f"⚠️ restore views: {e}")
        global _ping_task
        if _ping_task is None or _ping_task.done():
            _ping_task = asyncio.create_task(_ping_loop(bot))


    @bot.tree.command(name="backup", description="Register in-game backup")
    @app_commands.guild_only()
    @app_commands.default_permissions()  # no special Discord permission required
    @app_commands.describe(
        link="Server / backup invite link (required)",
        enemies="Enemy nicks / notes (optional if tab image is attached)",
        tab="Tab screenshot image (optional if enemies text is set)",
    )
    async def backup_slash(
        interaction: discord.Interaction,
        link: str,
        enemies: Optional[str] = None,
        tab: Optional[discord.Attachment] = None,
    ):
        # Respond immediately so Discord never shows "Unknown integration"
        try:
            await interaction.response.defer(ephemeral=True)
        except Exception:
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message("Processing…", ephemeral=True)
            except Exception:
                return

        async def _fail(msg: str):
            try:
                await interaction.followup.send(embed=_error_embed("Error", msg), ephemeral=True)
            except Exception as e:
                print(f"⚠️ backup_slash fail send: {e}")

        try:
            if not RAID_BACKUP_CHANNEL_ID:
                return await _fail("RAID_BACKUP_CHANNEL_ID is not set in .env.")
            if not interaction.channel or interaction.channel.id != RAID_BACKUP_CHANNEL_ID:
                return await _fail(
                    f"You can only register backups in <#{RAID_BACKUP_CHANNEL_ID}>."
                )

            link = (link or "").strip()
            enemies = (enemies or "").strip()

            if not _valid_url(link):
                return await _fail("Invalid link (need http/https).")

            tab_url = ""
            if tab is not None:
                if not _is_image(tab):
                    return await _fail(
                        f"**tab** must be an image (png/jpg/gif/webp). `{tab.filename}` is not allowed."
                    )
                tab_url = tab.url

            if not enemies and not tab_url:
                return await _fail(
                    "Provide **enemies** (text) **or** a **tab** image. At least one is required."
                )

            need_tab = not bool(tab_url)  # offer button only if no tab was attached

            now = int(time.time())

            # Parse Roqol URL to extract instance payload (place_id, job_id)
            parse_result = parse_roqol_url(link)
            place_id = parse_result.get("place_id")
            job_id = parse_result.get("job_id")
            payload_json = json.dumps(parse_result) if parse_result else None
            parse_status = parse_result.get("parse_status", "failed")

            # Create the backup with parsed payload
            bid = await rb_create(
                creator_id=interaction.user.id,
                link=link,
                description=enemies,
                creator_nick="",
                tab_url=tab_url,
                created_at=now,
                custom_token=None,
                original_link=link,
                place_id=place_id,
                job_id=job_id,
                payload_json=payload_json,
                parse_status=parse_status,
            )

            # If payload was parsed successfully, update link to Roblox protocol URL for direct join
            if parse_status == "ok" and place_id and job_id:
                roblox_join_url = build_roblox_join_url(place_id, job_id)
                await rb_update_link(bid, roblox_join_url)

            ch = interaction.channel
            if not isinstance(ch, discord.TextChannel):
                return await _fail("Invalid channel.")

            row = await rb_get(bid)
            embed = _public_embed(row)
            ping = f"<@&{RAID_BACKUP_PING_ROLE_ID}> " if RAID_BACKUP_PING_ROLE_ID else ""
            msg = await ch.send(
                content=f"{ping}**New backup registration**".strip(),
                embed=embed,
                view=BackupActionView(bid),
            )
            await rb_set_message(bid, msg.id, ch.id)
            await _refresh_live_embed(interaction.client, bid)

            if tab_url:
                await interaction.followup.send(
                    f"✅ Backup **#{bid}** posted.",
                    ephemeral=True,
                )
            elif need_tab:
                await interaction.followup.send(
                    f"✅ Backup **#{bid}** posted.\n"
                    f"No tab attached — you can add one:",
                    view=TabUploadView(bid, interaction.user.id),
                    ephemeral=True,
                )
            else:
                await interaction.followup.send(
                    f"✅ Backup **#{bid}** posted.\n"
                    f"Optional: attach a tab screenshot:",
                    view=TabUploadView(bid, interaction.user.id),
                    ephemeral=True,
                )
        except Exception as e:
            print(f"❌ /backup error: {e}")
            import traceback
            traceback.print_exc()
            await _fail(f"❌ Error: `{type(e).__name__}: {e}`")

    @bot.listen("on_ready")
    async def _rb_ready() -> None:
        if getattr(bot, "_rb_ready_done", False):
            return
        bot._rb_ready_done = True
        await _restore()
        try:
            gid = int(GUILD_ID) if GUILD_ID else 0
            if gid:
                g = discord.Object(id=gid)
                bot.tree.copy_global_to(guild=g)
                synced = await bot.tree.sync(guild=g)
                print(f"✅ Guild slash synced ({gid}): {[c.name for c in synced]}")
                # Ensure /backup is not locked to admins via default member permissions
                try:
                    for cmd in synced:
                        if cmd.name == "backup":
                            # clear role overrides when API allows
                            print(f"✅ /backup id={cmd.id} available (no default permission gate)")
                except Exception as e:
                    print(f"⚠️ backup perm note: {e}")
            else:
                synced = await bot.tree.sync()
                print(f"✅ Global slash synced: {[c.name for c in synced]}")
        except Exception as e:
            print(f"⚠️ slash sync: {e}")

    # ===== CUSTOM LINKS: Leak webhook server (commented out for now, will be re-enabled in next update) =====
    # # Start webhook server for leak alerts from web panel
    # if BACKUP_LEAK_WEBHOOK_SECRET:
    #     async def leak_alert_handler(request: web.Request) -> web.Response:
    #         """Handle leak alert from web panel."""
    #         try:
    #             # Verify secret
    #             secret = request.headers.get("X-Webhook-Secret")
    #             if secret != BACKUP_LEAK_WEBHOOK_SECRET:
    #                 return web.Response(text="Unauthorized", status=401)
    #
    #             data = await request.json()
    #             backup_id = int(data.get("backup_id", 0))
    #             token = data.get("token", "")
    #             unique_ips = int(data.get("unique_ips", 0))
    #             total_hits = int(data.get("total_hits", 0))
    #             window_sec = int(data.get("window_sec", BACKUP_LEAK_WINDOW_SEC))
    #             leaked_discord_id = int(data.get("leaked_discord_id", 0))
    #             ip_list = data.get("ip_list", [])
    #
    #             if not backup_id or not token:
    #                 return web.Response(text="Missing backup_id or token", status=400)
    #
    #             # Update database with leak info
    #             import time
    #             now = int(time.time())
    #             await rb_set_leak_info(
    #                 backup_id=backup_id,
    #                 leak_detected_at=now,
    #                 hits=total_hits,
    #                 unique_ips=unique_ips,
    #                 reason=f"Personal token accessed from {unique_ips} unique IPs in {window_sec}s (threshold: >={BACKUP_LEAK_MIN_IPS} IPs, >={BACKUP_LEAK_MIN_CLICKS} clicks)",
    #                 discord_id=leaked_discord_id,
    #             )
    #
    #             # Send alert to log channel with high staff ping
    #             await _send_leak_alert(bot, backup_id, token, unique_ips, total_hits, window_sec, leaked_discord_id, ip_list)
    #
    #             # Refresh live embed
    #             await _refresh_live_embed(bot, backup_id)
    #
    #             return web.Response(text="OK", status=200)
    #
    #         except Exception as e:
    #             print(f"❌ leak webhook error: {e}")
    #             import traceback
    #             traceback.print_exc()
    #             return web.Response(text="Internal error", status=500)
    #
    #     async def start_webhook_server():
    #         app = web.Application()
    #         app.router.add_post("/webhook/backup-leak", leak_alert_handler)
    #
    #         runner = web.AppRunner(app)
    #         await runner.setup()
    #         site = web.TCPSite(runner, "0.0.0.0", BACKUP_LEAK_WEBHOOK_PORT)
    #         await site.start()
    #         print(f"🌐 Backup leak webhook server started on port {BACKUP_LEAK_WEBHOOK_PORT}")
    #         # Store runner on bot for cleanup
    #         bot._leak_webhook_runner = runner
    #
    #     bot.loop.create_task(start_webhook_server())
# ===== END CUSTOM LINKS: Leak webhook server =====

# ===== CUSTOM LINKS: _send_leak_alert (commented out for now) =====
# async def _send_leak_alert(
#     bot: commands.Bot,
#     backup_id: int,
#     token: str,
#     unique_ips: int,
#     total_hits: int,
#     window_sec: int,
#     leaked_discord_id: int,
#     ip_list: List[str],
# ) -> None:
#     """Send leak alert to log channel with high staff ping."""
#     log_ch = await _log_channel(bot)
#     if not log_ch:
#         return
#
#     high_staff_ping = f"<@&{HIGH_STAFF_ROLE_ID}> " if HIGH_STAFF_ROLE_ID else ""
#     creator_mention = f"<@{leaked_discord_id}>" if leaked_discord_id else "Unknown"
#
#     # Format IP list (limit to 10 for display)
#     ip_display = ", ".join(ip_list[:10])
#     if len(ip_list) > 10:
#         ip_display += f" ... (+{len(ip_list) - 10} more)"
#
#     embed = discord.Embed(
#         title="🚨 BACKUP LINK LEAK DETECTED",
#         color=discord.Color.red(),
#         timestamp=discord.utils.utcnow(),
#     )
#     embed.add_field(name="Backup ID", value=f"#{backup_id}", inline=True)
#     embed.add_field(name="Token", value=f"`{token[:16]}...`", inline=True)
#     embed.add_field(name="Leaked by", value=f"{creator_mention} (`{leaked_discord_id}`)", inline=False)
#     embed.add_field(name="Unique IPs", value=str(unique_ips), inline=True)
#     embed.add_field(name="Total Clicks", value=str(total_hits), inline=True)
#     embed.add_field(name="Time Window", value=f"{window_sec}s", inline=True)
#     embed.add_field(name="IP Addresses", value=ip_display or "N/A", inline=False)
#     embed.add_field(
#         name="Thresholds",
#         value=f"Min IPs: {BACKUP_LEAK_MIN_IPS} | Min Clicks: {BACKUP_LEAK_MIN_CLICKS}",
#         inline=False,
#     )
#     embed.set_footer(text="Leak detected via personal join link")
#
#     try:
#         await log_ch.send(content=f"{high_staff_ping}**LEAK ALERT**", embed=embed)
#         # Mark as notified in DB
#         await rb_mark_leak_notified(backup_id)
#         print(f"✅ Leak alert sent for backup #{backup_id}")
#     except Exception as e:
#         print(f"❌ Failed to send leak alert: {e}")
# ===== END CUSTOM LINKS: _send_leak_alert =====
