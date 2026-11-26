import discord
from discord.ext import commands
from datetime import datetime
import os
import shutil
import zipfile
import json
import asyncio
import sys
import hashlib
import traceback
from config import OWNER_ID
from utils.antinuke import guard_command, security_log, is_owner

# ========== CONSOLE LOGS ==========
def log_info(msg: str) -> None:
    print(f"📘 {msg}")

def log_success(msg: str) -> None:
    print(f"✅ {msg}")

def log_warning(msg: str) -> None:
    print(f"⚠️ {msg}")

def log_error(msg: str) -> None:
    print(f"❌ {msg}")

def log_access_denied(user: str, cmd: str) -> None:
    print(f"🚫 {user} tried to use {cmd} (access denied)")

def log_backup_created(backup_id: str, size: float, files: int) -> None:
    print(f"📦 {backup_id} | {size:.1f} KB | {files} files")

def log_backup_deleted(backup_id: str) -> None:
    print(f"🗑️  Deleted backup: {backup_id}")

def log_restore_start(backup_id: str) -> None:
    print(f"🔄 Starting restore from: {backup_id}")

def log_restore_complete(backup_id: str) -> None:
    print(f"✅ Restore completed: {backup_id}")
# ==================================

# ========== PROJECT PATH ==========

# Anti-nuke: never allow zip slip / path traversal on restore
def _safe_extract(zf: zipfile.ZipFile, dest: str) -> None:
    dest = os.path.abspath(dest)
    for info in zf.infolist():
        name = info.filename
        if name.startswith("/") or ".." in name.replace("\\", "/").split("/"):
            raise RuntimeError(f"Blocked unsafe path in backup: {name}")
        target = os.path.abspath(os.path.join(dest, name))
        if not target.startswith(dest + os.sep) and target != dest:
            raise RuntimeError(f"Blocked path traversal: {name}")
    zf.extractall(dest)

def get_project_path() -> str:
    main_path = os.path.dirname(os.path.abspath(sys.argv[0]))
    return main_path

def get_backup_folder() -> str:
    project_path = get_project_path()
    backup_folder = os.path.join(project_path, "backups")
    if not os.path.exists(backup_folder):
        os.makedirs(backup_folder)
    return backup_folder

def generate_backup_id() -> str:
    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
    hash_obj = hashlib.md5(timestamp.encode())
    short_hash = hash_obj.hexdigest()[:7]
    return f"{timestamp[:8]}_{short_hash}"
# ====================================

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


def _backup_embed(title: str, description: str = "", color: discord.Color = None) -> discord.Embed:
    """Backup-specific embed with standard formatting."""
    if color is None:
        color = discord.Color.blurple()
    return discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )


def owner_only():
    """Decorator to check if user is bot owner"""
    async def predicate(ctx):
        if ctx.author.id != OWNER_ID:
            embed = _error_embed(
                "Access Denied",
                "This command is only available to the **bot owner**."
            )
            embed.add_field(name="👑 Bot Owner", value=f"<@{OWNER_ID}>", inline=True)
            embed.add_field(name="🔧 Your ID", value=f"`{ctx.author.id}`", inline=True)
            embed.set_footer(text="You do not have permission to use this command.")
            await ctx.send(embed=embed)
            log_access_denied(ctx.author.name, ctx.command.name)
            return False
        return True
    return commands.check(predicate)


class BackupView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=30)
        self.value = None
        self.interaction = None

    @discord.ui.button(label="✅ Yes", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != OWNER_ID:
            embed = _error_embed("Access Denied", "Only the bot owner can do this!")
            await interaction.response.send_message(embed=embed, ephemeral=True)
            log_access_denied(interaction.user.name, "backup button")
            return
        self.value = True
        self.interaction = interaction
        self.stop()

    @discord.ui.button(label="❌ Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != OWNER_ID:
            embed = _error_embed("Access Denied", "Only the bot owner can do this!")
            await interaction.response.send_message(embed=embed, ephemeral=True)
            log_access_denied(interaction.user.name, "backup button")
            return
        self.value = False
        self.interaction = interaction
        self.stop()


def setup(bot: commands.Bot) -> None:

    @bot.command(name="save", aliases=["botsave", "codebackup"])
    @owner_only()
    async def backup_code(ctx):
        """Creates a ZIP backup of all project files (owner only)"""
        if not await guard_command(ctx, "backup"):
            return
        await ctx.send("📦 **Creating backup...**")
        log_info("Backup process started")

        try:
            backup_id = generate_backup_id()
            backup_name = f"backup_{backup_id}"

            project_path = get_project_path()
            backup_folder = get_backup_folder()

            temp_dir = os.path.join(project_path, f"temp_backup_{backup_id}")
            if os.path.exists(temp_dir):
                shutil.rmtree(temp_dir)
            os.makedirs(temp_dir)

            # Exact folder/file names only — do NOT use substring match (would skip ".env")
            exclude_exact = {
                "backups", "temp_backup", "__pycache__", ".git", "venv", "env",
                ".idea", ".vscode", "temp_restore", "backup_list.json",
            }
            exclude_suffix = (".pyc", ".log")
            exclude_prefix = ("temp_backup_", "temp_restore_", "BRSQ_Backup_")

            def should_exclude(path):
                name = os.path.basename(path)
                if name in exclude_exact:
                    return True
                if name.startswith(exclude_prefix):
                    return True
                if name.endswith(exclude_suffix):
                    return True
                if name.startswith("test_") and name.endswith(".py"):
                    return True
                # Never exclude .env — must be in backup
                if name == ".env":
                    return False
                return False

            copied_count = 0
            for item in os.listdir(project_path):
                src = os.path.join(project_path, item)

                if should_exclude(src):
                    continue

                dst = os.path.join(temp_dir, item)

                try:
                    if os.path.isdir(src):
                        shutil.copytree(src, dst, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
                        print(f"  📁 {item}")
                    else:
                        shutil.copy2(src, dst)
                        print(f"  📄 {item}")
                    copied_count += 1
                except Exception as e:
                    print(f"  ❌ Error copying {item}: {e}")

            if copied_count == 0:
                await ctx.send(f"❌ No files found to backup!")
                log_error("No files found to backup")
                return

            zip_path = os.path.join(backup_folder, backup_name)
            shutil.make_archive(zip_path, 'zip', temp_dir)

            zip_file = f"{backup_name}.zip"
            zip_full_path = os.path.join(backup_folder, zip_file)

            if not os.path.exists(zip_full_path):
                await ctx.send(f"❌ ZIP file was not created!")
                log_error("ZIP file was not created")
                return

            size = os.path.getsize(zip_full_path) / 1024
            shutil.rmtree(temp_dir)

            backups = []
            backup_list_file = os.path.join(backup_folder, "backup_list.json")
            if os.path.exists(backup_list_file):
                with open(backup_list_file, "r") as f:
                    backups = json.load(f)

            backups.append({
                "id": backup_id,
                "name": backup_name,
                "timestamp": datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                "file": zip_file,
                "size_kb": round(size, 1),
                "files_count": copied_count
            })

            if len(backups) > 10:
                for old in backups[:-10]:
                    old_file = os.path.join(backup_folder, old["file"])
                    if os.path.exists(old_file):
                        os.remove(old_file)
                backups = backups[-10:]

            with open(backup_list_file, "w") as f:
                json.dump(backups, f, indent=2)

            log_backup_created(backup_id, size, copied_count)
            log_success(f"Backup saved to: {zip_full_path}")

            embed = _backup_embed(
                "✅ Backup Created!",
                f"📦 `{backup_id}.zip`\n💾 {size:.1f} KB\n📄 {copied_count} files",
                color=discord.Color.green()
            )

            recent_backups = backups[-5:] if len(backups) > 5 else backups
            lines = []
            for i, b in enumerate(reversed(recent_backups), 1):
                lines.append(f"`{i}.` **`{b['id']}`** — {b['timestamp']} (💾 {b['size_kb']:.1f} KB)")

            embed.add_field(
                name="📜 **Recent Backups**",
                value="\n".join(lines) if lines else "No backups yet",
                inline=False
            )
            embed.set_footer(text="💡 Use -restore <id> to restore")
            await ctx.send(embed=embed)

        except Exception as e:
            embed = _error_embed("Backup Failed", f"```\n{str(e)}\n```")
            await ctx.send(embed=embed)
            log_error(f"Backup failed: {str(e)}")
            print(traceback.format_exc())

    @bot.command(name="blist")
    @owner_only()
    async def backup_list(ctx):
        """Shows list of all backups (owner only)"""

        backup_folder = get_backup_folder()
        backup_list_file = os.path.join(backup_folder, "backup_list.json")

        if not os.path.exists(backup_list_file):
            embed = _warning_embed(
                "No Backups Found",
                "Run `-save` first to create a backup.",
            )
            await ctx.send(embed=embed)
            return

        with open(backup_list_file, "r") as f:
            backups = json.load(f)

        if not backups:
            embed = _warning_embed(
                "No Backups Found",
                "Run `-save` first to create a backup.",
            )
            await ctx.send(embed=embed)
            return

        log_info(f"Backup list requested - {len(backups)} backups found")

        embed = _backup_embed(
            "📋 Available Backups",
            color=discord.Color.blue()
        )

        lines = []
        for i, backup in enumerate(reversed(backups), 1):
            lines.append(f"**{i}.** `{backup['id']}` — {backup['timestamp']} (💾 {backup['size_kb']:.1f} KB)")

        embed.description = "\n".join(lines[:20])

        embed.add_field(
            name="📖 **How to restore**",
            value="1. Copy the backup ID (e.g., `20260524_a1b2c3d`)\n2. Use `-restore <id>`\n\n💡 The bot will restart after restoration",
            inline=False
        )

        await ctx.send(embed=embed)

    @bot.command(name="restore")
    @owner_only()
    async def restore_backup(ctx, backup_id: str = None):
        """Restores code from backup by ID (owner only)"""
        if not await guard_command(ctx, "restore"):
            return
        if not is_owner(ctx.author.id):
            return
        # Extra confirmation phrase required as second arg in future; for now rate-limited + owner + view

        if not backup_id:
            embed = _error_embed("Usage", "-restore 20260524_a1b2c3d\nUse `-blist` to see available backups.")
            await ctx.send(embed=embed)
            return

        backup_folder = get_backup_folder()
        backup_list_file = os.path.join(backup_folder, "backup_list.json")

        if not os.path.exists(backup_list_file):
            await ctx.send("❌ No backups found!")
            return

        with open(backup_list_file, "r") as f:
            backups = json.load(f)

        target_backup = None
        for backup in backups:
            if backup["id"] == backup_id:
                target_backup = backup
                break

        if not target_backup:
            embed = _error_embed("Backup Not Found", f"Backup with ID `{backup_id}` not found!\nUse `-blist` to see available backups.")
            await ctx.send(embed=embed)
            return

        zip_file = os.path.join(backup_folder, target_backup["file"])

        if not os.path.exists(zip_file):
            embed = _error_embed("Backup File Missing", f"The backup file for `{backup_id}` is missing!")
            await ctx.send(embed=embed)
            return

        view = BackupView()
        await ctx.send(f"⚠️ **Are you sure you want to restore `{backup_id}`?**\n📅 Created: {target_backup['timestamp']}\n💾 Size: {target_backup['size_kb']:.1f} KB\n\nThis will overwrite current files!\nBot will restart after restore.", view=view)

        await view.wait()

        if view.value is None:
            await ctx.send("❌ **Restore cancelled** (timeout).")
            log_warning(f"Restore cancelled: {backup_id} (timeout)")
            return
        elif not view.value:
            await view.interaction.response.send_message("❌ **Restore cancelled.**")
            log_warning(f"Restore cancelled: {backup_id} (user)")
            return

        await view.interaction.response.send_message(f"🔄 **Restoring from `{backup_id}`...**")
        log_restore_start(backup_id)
        await security_log(ctx.bot, "Restore started",
                           f"Owner {ctx.author} ({ctx.author.id}) restoring `{backup_id}`")

        project_path = get_project_path()

        try:
            import tempfile
            temp_restore = tempfile.mkdtemp(prefix="restore_", dir=project_path)

            with zipfile.ZipFile(zip_file, 'r') as zipf:
                _safe_extract(zipf, temp_restore)

            # Include .env so secrets/config from the backup are restored
            items_to_overwrite = [
                "commands", "utils", "main.py", "config.py", "database.py",
                "requirements.txt", ".env", "inactive_messages.json",
            ]

            for item in items_to_overwrite:
                src = os.path.join(temp_restore, item)
                dst = os.path.join(project_path, item)

                if os.path.exists(src):
                    try:
                        if os.path.exists(dst):
                            if os.path.isdir(dst):
                                shutil.rmtree(dst)
                            else:
                                os.remove(dst)

                        if os.path.isdir(src):
                            shutil.copytree(src, dst)
                        else:
                            shutil.copy2(src, dst)
                        print(f"  📁 Restored: {item}")
                    except Exception as e:
                        print(f"  ❌ Error restoring {item}: {e}")
                elif item == ".env":
                    print("  ⚠️ .env not present in this backup (old archive?)")

            for item in os.listdir(temp_restore):
                if item.endswith('.py') and item not in items_to_overwrite:
                    src = os.path.join(temp_restore, item)
                    dst = os.path.join(project_path, item)
                    try:
                        shutil.copy2(src, dst)
                        print(f"  📄 Restored: {item}")
                    except Exception as e:
                        print(f"  ❌ Error restoring {item}: {e}")

            shutil.rmtree(temp_restore, ignore_errors=True)

            for root, dirs, files in os.walk(project_path):
                for dir_name in dirs:
                    if dir_name == "__pycache__":
                        try:
                            shutil.rmtree(os.path.join(root, dir_name), ignore_errors=True)
                            print(f"  🧹 Cleaned: {dir_name}")
                        except:
                            pass

            log_restore_complete(backup_id)

            embed = _success_embed(
                "✅ Restore Complete!",
                f"📦 **Restored from:** `{backup_id}`\n📅 **Created:** {target_backup['timestamp']}\n\n🔄 Restarting bot in 3 seconds...",
            )
            await ctx.send(embed=embed)

            await asyncio.sleep(3)
            await ctx.bot.close()

        except Exception as e:
            embed = _error_embed("Restore Failed", f"```\n{str(e)}\n```")
            await ctx.send(embed=embed)
            log_error(f"Restore failed: {str(e)}")
            print(traceback.format_exc())

            try:
                if 'temp_restore' in locals() and os.path.exists(temp_restore):
                    shutil.rmtree(temp_restore, ignore_errors=True)
            except:
                pass

    @bot.command(name="bdel")
    @owner_only()
    async def backup_delete(ctx, backup_id: str = None):
        """Deletes a backup by ID (owner only)"""
        if not await guard_command(ctx, "bdel"):
            return

        if not backup_id:
            embed = _error_embed("Usage", "-bdel 20260524_a1b2c3d\nUse `-blist` to see available backups.")
            await ctx.send(embed=embed)
            return

        backup_folder = get_backup_folder()
        backup_list_file = os.path.join(backup_folder, "backup_list.json")

        if not os.path.exists(backup_list_file):
            await ctx.send("❌ No backups found!")
            return

        with open(backup_list_file, "r") as f:
            backups = json.load(f)

        target_backup = None
        for backup in backups:
            if backup["id"] == backup_id:
                target_backup = backup
                break

        if not target_backup:
            embed = _error_embed("Backup Not Found", f"Backup with ID `{backup_id}` not found!")
            await ctx.send(embed=embed)
            return

        view = BackupView()
        await ctx.send(f"⚠️ **Are you sure you want to delete `{backup_id}`?**\n📅 Created: {target_backup['timestamp']}\n💾 Size: {target_backup['size_kb']:.1f} KB\n\nThis action cannot be undone!", view=view)

        await view.wait()

        if view.value is None:
            await ctx.send("❌ **Deletion cancelled** (timeout).")
            log_warning(f"Deletion cancelled: {backup_id} (timeout)")
            return
        elif not view.value:
            await view.interaction.response.send_message("❌ **Deletion cancelled.**")
            log_warning(f"Deletion cancelled: {backup_id} (user)")
            return

        await view.interaction.response.send_message(f"🗑️ **Deleting `{backup_id}`...**")

        try:
            zip_file = os.path.join(backup_folder, target_backup["file"])
            if os.path.exists(zip_file):
                os.remove(zip_file)
                print(f"  🗑️ Removed: {target_backup['file']}")

            backups = [b for b in backups if b["id"] != backup_id]

            with open(backup_list_file, "w") as f:
                json.dump(backups, f, indent=2)

            log_backup_deleted(backup_id)

            embed = _success_embed(
                "✅ Backup Deleted!",
                f"🗑️ Removed backup: `{backup_id}`",
            )
            await ctx.send(embed=embed)

        except Exception as e:
            embed = _error_embed("Delete Failed", f"```\n{str(e)}\n```")
            await ctx.send(embed=embed)
            log_error(f"Delete failed: {str(e)}")

    @bot.command(name="bpath")
    @owner_only()
    async def backup_path(ctx):
        """Shows where backups are stored (owner only)"""

        backup_folder = get_backup_folder()

        log_info(f"Backup path requested: {backup_folder}")

        embed = _info_embed(
            "📁 Backup Storage Location",
            f"**Path:** `{backup_folder}`\n\nAll backups are saved in the `backups/` folder.",
        )
        await ctx.send(embed=embed)