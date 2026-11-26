# ═══════════════════════════════════════════════════════════════
# CHECK COMMAND — TEMPORARILY DISABLED
# This file is kept for migration into the main bot.
# Entire logic is commented so the command is not registered
# and cannot crash the bot if the module is imported.
# ═══════════════════════════════════════════════════════════════

# import re
# import aiohttp
# import discord
# from discord.ext import commands
# import asyncio
#
# ENEMY_TAGS = ["SynX", "TENS", "tensen", "K3X", "S1ez", "ZHN"]
#
# URL_RE = re.compile(r"(?:roblox\.com/users/(\d+)|users/(\d+))")
#
#
# def extract_user_id(url: str):
#     if not url:
#         return None
#     m = URL_RE.search(url)
#     return m.group(1) or m.group(2) if m else None
#
#
# def match_tags(text: str):
#     text = (text or "").lower()
#     return [t for t in ENEMY_TAGS if t.lower() in text]
#
#
# async def fetch(session, url):
#     try:
#         async with session.get(url, timeout=15) as r:
#             if r.status != 200:
#                 return None
#             return await r.json()
#     except:
#         return None
#
#
# def setup(bot: commands.Bot):
#
#     @bot.command(name="check")
#     @commands.cooldown(1, 60, commands.BucketType.default)
#     async def check(ctx, url: str = None):
#
#         uid = extract_user_id(url)
#         if not uid:
#             return await ctx.send("Invalid link")
#
#         session = getattr(bot, "http_session", None)
#         if not session:
#             return await ctx.send("Bot not ready")
#
#         data = await fetch(session, f"https://friends.roblox.com/v1/users/{uid}/friends")
#
#         if not data:
#             return await ctx.send("Failed to fetch friends")
#
#         friends = data.get("data", [])
#         friend_ids = [f.get("id") for f in friends if f.get("id")]
#
#         if not friend_ids:
#             return await ctx.send("No friends found")
#
#         hits = []
#
#         sem = asyncio.Semaphore(8)
#
#         async def get_user(fid):
#             async with sem:
#                 return await fetch(session, f"https://users.roblox.com/v1/users/{fid}")
#
#         tasks = [get_user(i) for i in friend_ids[:80]]
#         users = await asyncio.gather(*tasks)
#
#         for u in users:
#             if not isinstance(u, dict):
#                 continue
#
#             name = u.get("name", "")
#             display = u.get("displayName", "")
#
#             text = f"{name} {display}"
#
#             found = match_tags(text)
#
#             if found:
#                 hits.append(f"{name} ({display}) -> {', '.join(found)}")
#
#         embed = discord.Embed(title="Roblox Friend Scan")
#         embed.add_field(name="User", value=uid, inline=False)
#
#         if hits:
#             embed.color = discord.Color.red()
#             embed.add_field(name="Matches", value="\n".join(hits[:25]), inline=False)
#         else:
#             embed.color = discord.Color.green()
#             embed.add_field(name="Result", value="No matches found", inline=False)
#
#         await ctx.send(embed=embed)
#
#     @check.error
#     async def check_error(ctx, error):
#         if isinstance(error, commands.CommandOnCooldown):
#             await ctx.send(f"⏳ **This command is on cooldown** — wait **{error.retry_after:.1f}** seconds before using `-check` again.")


def setup(bot: commands.Bot) -> None:
    """No-op: check command disabled in this update."""
    pass