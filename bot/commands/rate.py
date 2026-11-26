# ═══════════════════════════════════════════════════════════════
# RATING COMMANDS — TEMPORARILY DISABLED
# This file is kept for migration into the main bot.
# Commands are fully commented so they are not registered
# and cannot crash the bot if the module is imported.
# ═══════════════════════════════════════════════════════════════

# import discord
# from discord.ext import commands
# from utils.rating import rate_staff, show_staff_profile
#
# def setup(bot):
#     @bot.command(name="rate")
#     async def rate(ctx, member: discord.Member, stars: str, *, comment: str = None):
#         """Rate a staff member"""
#         try:
#             stars_int = int(stars)
#         except ValueError:
#             return await ctx.send("❌ Stars must be a number 1-5.")
#
#         if stars_int < 1 or stars_int > 5:
#             return await ctx.send("❌ Stars must be between 1 and 5.")
#
#         await rate_staff(ctx, member, stars_int, comment)
#
#     @bot.command(name="staff")
#     async def staff_profile(ctx, member: discord.Member = None):
#         """Show staff profile"""
#         target = member or ctx.author
#         await show_staff_profile(ctx, target)


def setup(bot: commands.Bot) -> None:
    """No-op: rating commands disabled in this update."""
    pass