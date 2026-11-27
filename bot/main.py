import os
import sys
from typing import Optional
from dotenv import load_dotenv

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(_ROOT, ".env"))
load_dotenv()  # also local bot/.env if present

import discord
from discord.ext import commands
from database import init_db, close_db
import aiohttp

from utils.token_crypto import resolve_bot_token, migrate_encrypt_if_needed
from utils.antinuke import (
    install_global_checks,
    install_event_guards,
    warn_dangerous_permissions,
    ALLOWED_GUILD_ID,
    is_owner,
    emergency_shutdown,
)


class MyBot(commands.Bot):
    async def setup_hook(self):
        self.http_session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=15),
            connector=aiohttp.TCPConnector(limit=50, ttl_dns_cache=300),
        )

    async def close(self):
        if hasattr(self, "http_session"):
            await self.http_session.close()
        # Cleanup leak webhook server
        if hasattr(self, "_leak_webhook_runner"):
            try:
                await self._leak_webhook_runner.cleanup()
                print("✅ Leak webhook server cleaned up")
            except Exception as e:
                print(f"⚠️ Leak webhook cleanup error: {e}")
        try:
            await close_db()
        except Exception:
            pass
        await super().close()


intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.presences = False
intents.typing = False

bot = MyBot(
    command_prefix="-",
    intents=intents,
    help_command=None,
    max_messages=100,
    chunk_guilds_at_startup=True,  # needed for owner-role member lists / DM alerts
)

install_global_checks(bot)
install_event_guards(bot)





@bot.event
async def on_ready():
    await init_db()
    print(f"✅ Bot successfully started → {bot.user}")
    print(f"📊 Locked guild ID: {ALLOWED_GUILD_ID or os.getenv('GUILD_ID')}")

    if ALLOWED_GUILD_ID:
        guild = bot.get_guild(int(ALLOWED_GUILD_ID))
        if guild and guild.me:
            warn_dangerous_permissions(guild, guild.me)

    if ALLOWED_GUILD_ID:
        for g in list(bot.guilds):
            if int(g.id) != int(ALLOWED_GUILD_ID):
                print(f"🛡️ Leaving unauthorized guild on ready: {g.id} ({g.name})")
                try:
                    await g.leave()
                except Exception as e:
                    print(f"⚠️ leave failed: {e}")

    from commands.inactive import start_inactivity_checker
    from commands.strikes import start_strikes_checker
    from commands.vouch import start_vouch_checker

    start_inactivity_checker()
    start_strikes_checker()
    start_vouch_checker()


# ─── Event: Member Remove (Supervisor Leave Notification) ───
@bot.event
async def on_member_remove(member: discord.Member):
    """Notify when a supervisor leaves the server, leaving vouches without a curator."""
    try:
        from database import get_all_active_vouches
        from config import VOUCH_CHANNEL_ID, DEMOTE_CHANNEL_ID

        # Get all active vouches
        active_vouches = await get_all_active_vouches()
        if not active_vouches:
            return

        # Check if the leaving member is a supervisor of any active vouch
        supervisor_vouches = []
        for vouch in active_vouches:
            supervisor_id = vouch.get("supervisor_id")
            if supervisor_id and int(supervisor_id) == member.id:
                supervisor_vouches.append(vouch)

        if not supervisor_vouches:
            return

        # Determine notification channel
        channel = None
        if VOUCH_CHANNEL_ID:
            channel = bot.get_channel(VOUCH_CHANNEL_ID)
            if channel is None:
                try:
                    channel = await bot.fetch_channel(VOUCH_CHANNEL_ID)
                except Exception:
                    channel = None
        if channel is None and DEMOTE_CHANNEL_ID:
            channel = bot.get_channel(DEMOTE_CHANNEL_ID)
            if channel is None:
                try:
                    channel = await bot.fetch_channel(DEMOTE_CHANNEL_ID)
                except Exception:
                    channel = None

        if channel is None:
            # Fallback to the guild's system channel or first text channel
            if member.guild.system_channel:
                channel = member.guild.system_channel
            else:
                for ch in member.guild.text_channels:
                    if ch.permissions_for(member.guild.me).send_messages:
                        channel = ch
                        break

        if channel is None:
            print(f"⚠️ No channel available to send supervisor leave notification for {member.id}")
            return

        # Build notification embed
        from utils.cleanup import _error_embed
        embed = _error_embed(
            "⚠️ Supervisor Left Server",
            f"**{member}** (`{member.id}`) left the server and was a supervisor for "
            f"{len(supervisor_vouches)} active vouche(s). These vouches now have no curator."
        )

        for vouch in supervisor_vouches:
            vouch_code = vouch.get("vouch_code") or vouch.get("id")
            user_id = vouch.get("user_id")
            role_name = vouch.get("role_name")
            user_mention = f"<@{user_id}>" if user_id else "Unknown"

            embed.add_field(
                name=f"Vouch: {vouch_code} — {role_name}",
                value=f"Staff: {user_mention} (`{user_id}`)\nNo supervisor assigned.",
                inline=False
            )

        embed.set_footer(text="BRSQ Multitool • Assign a new supervisor using -info or -vouch")
        try:
            await channel.send(embed=embed)
        except Exception as e:
            print(f"❌ Failed to send supervisor leave notification: {e}")

    except Exception as e:
        print(f"❌ Error in on_member_remove supervisor check: {e}")


from commands.inactive import setup as setup_inactive
from commands.backup import setup as setup_backup
from commands.strikes import setup as setup_strikes
from commands.vouch import setup as setup_vouch
from commands.demote import setup as setup_demote
from commands.purge import setup as setup_purge
from commands.dbrestore import setup as setup_dbrestore
from commands.help import setup as setup_help
from commands.raid_backup import setup as setup_raid_backup
from commands.roblox_link import setup as setup_roblox_link
from commands.info import setup as setup_info

setup_inactive(bot)
setup_backup(bot)
setup_strikes(bot)
setup_vouch(bot)
setup_demote(bot)
setup_purge(bot)
setup_dbrestore(bot)
setup_help(bot)
setup_raid_backup(bot)
setup_roblox_link(bot)
setup_info(bot)




def main() -> None:
    try:
        suggested = migrate_encrypt_if_needed()
        if suggested:
            print(
                "🔐 Plain TOKEN detected with BOT_SECRET set.\n"
                "   Add this to .env and remove plain TOKEN:\n"
                f"   ENCRYPTED_TOKEN={suggested}\n"
            )
        token = resolve_bot_token()
    except Exception as e:
        print(f"❌ Token error: {e}")
        print("   Tip: python -m pip install -r requirements.txt")
        print("   (cryptography is required for ENCRYPTED_TOKEN)")
        sys.exit(1)

    if not token or len(token) < 50:
        print("❌ Token looks invalid")
        sys.exit(1)

    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
