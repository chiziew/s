import os
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional, Tuple

import discord

from database import get_all_inactive
from config import NON_ACTIVE_WEBHOOK_URL, VACATION_WEBHOOK_URL
from .message_manager import save_message_info, load_message_info

_ASSETS = Path(__file__).resolve().parent.parent / "assets"
BANNER_NONACTIVE_PATH = _ASSETS / "banner_nonactive.jpg"
BANNER_VACATION_PATH = _ASSETS / "banner_vacation.jpg"

BANNER_NONACTIVE_URL = (os.getenv("BANNER_NONACTIVE_URL") or "").strip()
BANNER_VACATION_URL = (os.getenv("BANNER_VACATION_URL") or "").strip()

_DIV = "────────────────────────"
_DIV_SOFT = "· · · · · · · · · · · · · ·"


def _bot_avatar_url(bot: Any) -> Optional[str]:
    try:
        if bot.user and bot.user.display_avatar:
            return bot.user.display_avatar.url
    except Exception:
        pass
    return None


def _chunk_text(text: str, limit: int = 1000) -> List[str]:
    if len(text) <= limit:
        return [text]
    lines = text.split("\n")
    chunks: list[str] = []
    current = ""
    for line in lines:
        if len(current) + len(line) + 1 > limit:
            if current:
                chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks


def _make_banner_file(kind: str) -> Tuple[Optional[discord.File], Optional[str]]:
    if kind == "nonactive":
        if BANNER_NONACTIVE_URL:
            return None, BANNER_NONACTIVE_URL
        if BANNER_NONACTIVE_PATH.is_file():
            return (
                discord.File(str(BANNER_NONACTIVE_PATH), filename="banner_nonactive.jpg"),
                "attachment://banner_nonactive.jpg",
            )
    elif kind == "vacation":
        if BANNER_VACATION_URL:
            return None, BANNER_VACATION_URL
        if BANNER_VACATION_PATH.is_file():
            return (
                discord.File(str(BANNER_VACATION_PATH), filename="banner_vacation.jpg"),
                "attachment://banner_vacation.jpg",
            )
    return None, None


def _format_entries(entries: List[Tuple], style: str = "na") -> str:
    date_icon = "🧡" if style == "na" else "💙"
    blocks = []
    for i, user in enumerate(entries, 1):
        user_id, username, _, added_by, reason, date_added, end_timestamp = user
        date_str = datetime.fromtimestamp(date_added).strftime("%d.%m.%Y")
        if end_timestamp:
            end_str = datetime.fromtimestamp(end_timestamp).strftime("%d.%m.%Y")
            when = f"{date_icon} **Until** `{end_str}`"
        else:
            when = f"{date_icon} **Since** `{date_str}`"

        block = f"**`#{i:02d}`**  <@{user_id}>\n{when}"
        if reason and reason != "Not specified":
            block += f"\n📝 _{str(reason)[:90]}_"
        blocks.append(block)

    return f"\n{_DIV_SOFT}\n".join(blocks)


def _empty_description(kind: str) -> str:
    if kind == "vacation":
        return (
            f"{_DIV}\n"
            "**All clear** — nobody is on vacation.\n"
            f"{_DIV}"
        )
    return (
        f"{_DIV}\n"
        "**All clear** — inactivity list is empty.\n"
        f"{_DIV}"
    )


async def update_nonactive_webhook(bot: Any) -> None:
    if not NON_ACTIVE_WEBHOOK_URL:
        return
    try:
        inactive_list = await get_all_inactive()
        non_active = [e for e in inactive_list if e[2] == "Non Active"]

        embed = discord.Embed(
            title="Non Active List",
            color=0xFF8C32 if non_active else 0x2ECC71,
            timestamp=discord.utils.utcnow(),
        )
        avatar = _bot_avatar_url(bot)
        embed.set_author(name="BRSQ Multitool", icon_url=avatar)
        embed.set_footer(
            text=f"Updated • {datetime.now().strftime('%d.%m.%Y %H:%M')} • {len(non_active)} total"
        )

        banner_file, image_url = _make_banner_file("nonactive")
        if image_url:
            embed.set_image(url=image_url)

        if non_active:
            embed.description = f"⏸ **{len(non_active)}** member(s) currently excused from raids"
            text = _format_entries(non_active, style="na")
            for i, chunk in enumerate(_chunk_text(text)):
                name = "Roster" if i == 0 else "Roster · cont."
                embed.add_field(name=name, value=chunk, inline=False)
        else:
            embed.description = _empty_description("na")

        await send_webhook(NON_ACTIVE_WEBHOOK_URL, bot, embed, "Non Active", file=banner_file)
    except Exception as e:
        print(f"❌ Non Active webhook error: {e}")
        traceback.print_exc()


async def update_vacation_webhook(bot: Any) -> None:
    if not VACATION_WEBHOOK_URL:
        return
    try:
        inactive_list = await get_all_inactive()
        vacation = [e for e in inactive_list if e[2] == "Vacation"]

        embed = discord.Embed(
            title="Vacation List",
            color=0x5DADE2 if vacation else 0x2ECC71,
            timestamp=discord.utils.utcnow(),
        )
        avatar = _bot_avatar_url(bot)
        embed.set_author(name="BRSQ Multitool", icon_url=avatar)
        embed.set_footer(
            text=f"Updated • {datetime.now().strftime('%d.%m.%Y %H:%M')} • {len(vacation)} total"
        )

        banner_file, image_url = _make_banner_file("vacation")
        if image_url:
            embed.set_image(url=image_url)

        if vacation:
            embed.description = f"🌴 **{len(vacation)}** staff on vacation"
            text = _format_entries(vacation, style="vac")
            for i, chunk in enumerate(_chunk_text(text)):
                name = "Roster" if i == 0 else "Roster · cont."
                embed.add_field(name=name, value=chunk, inline=False)
        else:
            embed.description = _empty_description("vacation")

        await send_webhook(VACATION_WEBHOOK_URL, bot, embed, "Vacation", file=banner_file)
    except Exception as e:
        print(f"❌ Vacation webhook error: {e}")
        traceback.print_exc()


async def send_webhook(webhook_url: str, bot: Any, embed: discord.Embed, webhook_name: str = "Webhook", file: Optional[discord.File] = None) -> None:
    webhook = discord.Webhook.from_url(webhook_url, client=bot)

    message_info = load_message_info(webhook_url)
    if message_info:
        try:
            message = await webhook.fetch_message(message_info["message_id"])
            if file is not None:
                await message.edit(embed=embed, attachments=[file])
            else:
                await message.edit(embed=embed, attachments=[])
            print(f"✅ Webhook updated: {webhook_name}")
            return
        except Exception as e:
            print(f"⚠️ Cannot edit old message: {e}")

    try:
        kwargs = {"embed": embed, "wait": True}
        if file is not None:
            kwargs["file"] = file
        try:
            if bot.user:
                kwargs["username"] = "BRSQ Multitool"
                if bot.user.display_avatar:
                    kwargs["avatar_url"] = bot.user.display_avatar.url
        except Exception:
            pass
        new_message = await webhook.send(**kwargs)
        if new_message:
            save_message_info(new_message.id, new_message.channel.id, webhook_url)
            print(f"✅ New webhook sent: {webhook_name}")
    except Exception as e:
        print(f"❌ Error sending webhook: {e}")
        traceback.print_exc()