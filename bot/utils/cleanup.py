"""Auto-delete command messages and temporary bot replies."""

import asyncio
import discord
from typing import Any, Optional

DELAY_ERROR = 12
DELAY_HELP = 45
DELAY_CONFIRM = 15
DELAY_LOG = 60


async def delete_command(ctx: Any) -> None:
    """Fire-and-forget delete so commands are not blocked on Discord latency."""
    message = getattr(ctx, "message", None)
    if message is None:
        return

    async def _delete():
        try:
            await message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass
        except Exception:
            pass

    try:
        asyncio.create_task(_delete())
    except Exception:
        await _delete()


def make_embed(title: Optional[str] = None, description: Optional[str] = None, color: discord.Color = discord.Color.blue(), **fields: Any) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=color)
    footer = fields.pop("footer", None)
    if footer:
        embed.set_footer(text=footer)
    for name, value, *rest in fields.get("field_list", []):
        inline = rest[0] if rest else False
        embed.add_field(name=name, value=value, inline=inline)
    return embed


def error_embed(description: str, title: str = "⛔ Error") -> discord.Embed:
    return discord.Embed(title=title, description=description, color=discord.Color.red())


def warn_embed(description: str, title: str = "⚠️ Notice") -> discord.Embed:
    return discord.Embed(title=title, description=description, color=discord.Color.orange())


def ok_embed(description: str, title: str = "✅ Success") -> discord.Embed:
    return discord.Embed(title=title, description=description, color=discord.Color.green())


def info_embed(description: str, title: str = "ℹ️ Info") -> discord.Embed:
    return discord.Embed(title=title, description=description, color=discord.Color.blurple())


async def send_temp(destination: Any, *args: Any, delay: float = DELAY_CONFIRM, **kwargs: Any) -> Any:
    kwargs.setdefault("delete_after", delay)
    return await destination.send(*args, **kwargs)


async def reply_temp(ctx: Any, *args: Any, delay: float = DELAY_CONFIRM, delete_cmd: bool = True, **kwargs: Any) -> Any:
    if delete_cmd:
        await delete_command(ctx)
    kwargs.setdefault("delete_after", delay)
    return await ctx.send(*args, **kwargs)


async def schedule_delete(message: Optional[discord.Message], delay: Optional[float]) -> None:
    if message is None or delay is None or delay <= 0:
        return

    async def _later():
        await asyncio.sleep(delay)
        try:
            await message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass
        except Exception:
            pass

    asyncio.create_task(_later())
