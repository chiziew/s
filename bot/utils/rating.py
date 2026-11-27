# ═══════════════════════════════════════════════════════════════
# RATING UTILS — TEMPORARILY DISABLED
# Kept for migration into the main bot.
# ═══════════════════════════════════════════════════════════════

# import discord
# from database import add_rating, get_staff_rating_stats
# from datetime import datetime
#
# HIGH_STAFF_ROLES = [1440715379575099462, 1440715376034844702]
#
# async def rate_staff(ctx, member: discord.Member, stars: int, comment: str = None):
#     if stars < 1 or stars > 5:
#         return await ctx.send("❌ Stars must be between 1 and 5.")
#
#     if member.id == ctx.author.id:
#         return await ctx.send("❌ You cannot rate yourself.")
#
#     is_high_staff = 1 if any(role.id in HIGH_STAFF_ROLES for role in ctx.author.roles) else 0
#
#     await add_rating(
#         staff_id=member.id,
#         rater_id=ctx.author.id,
#         stars=stars,
#         comment=comment or "No comment",
#         is_high_staff=is_high_staff
#     )
#
#     embed = discord.Embed(
#         title="⭐ Rating Submitted",
#         description=f"You rated **{member}** with **{stars} stars**",
#         color=discord.Color.gold()
#     )
#     if comment:
#         embed.add_field(name="Comment", value=comment, inline=False)
#     await ctx.send(embed=embed)
#
# async def show_staff_profile(ctx, member: discord.Member):
#     data = await get_staff_rating_stats(member.id)
#     if not data or not data[0] or not data[0][0]:
#         embed = discord.Embed(
#             title=f"👤 {member.display_name}",
#             description="No ratings yet.",
#             color=discord.Color.greyple()
#         )
#         return await ctx.send(embed=embed)
#
#     main = data[0]
#     best_worst = data[1]
#     week_avg_row = data[2]
#
#     avg = round(main[0], 2)
#     total = main[1] or 0
#     high = main[2] or 0
#     members = main[3] or 0
#     best = round(best_worst[0], 2) if best_worst and best_worst[0] else 0
#     worst = round(best_worst[1], 2) if best_worst and best_worst[1] else 0
#
#     week_change = "+0.00"
#     if week_avg_row and week_avg_row[0]:
#         week_avg = round(week_avg_row[0], 2)
#         change = avg - week_avg
#         week_change = f"{'+ ' if change >= 0 else ''}{change:.2f}"
#
#     embed = discord.Embed(
#         title=f"👤 {member.display_name}",
#         color=discord.Color.gold()
#     )
#
#     embed.description = (
#         "━━━━━━━━━━━━━━━━━━\n"
#         f"⭐ Средний рейтинг: **{avg}**\n"
#         f"📊 Всего оценок: **{total}**\n\n"
#         f"👑 High Staff:\n"
#         f"★★★★☆ (**{high}** оценки)\n\n"
#         f"👥 Members:\n"
#         f"★★★★★ (**{members}** оценок)\n\n"
#         f"📈 За неделю:\n"
#         f"**{week_change}**\n\n"
#         f"🔥 Лучший рейтинг:\n"
#         f"**{best}**\n\n"
#         f"📉 Худший рейтинг:\n"
#         f"**{worst}**"
#     )
#
#     await ctx.send(embed=embed)
