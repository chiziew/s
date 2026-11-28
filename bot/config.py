import os
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("TOKEN")
GUILD_ID = int(os.getenv("GUILD_ID", 0))
OWNER_ID = int(os.getenv("OWNER_ID", 0))

NON_ACTIVE_ROLE_ID = int(os.getenv("NON_ACTIVE_ROLE_ID", 0))
VACATION_ROLE_ID = int(os.getenv("VACATION_ROLE_ID", 0))
HIGH_STAFF_ROLE_ID = int(os.getenv("HIGH_STAFF_ROLE_ID", 0))
MENTOR_ROLE_ID = int(os.getenv("MENTOR_ROLE_ID", 0) or 0)
OVERSEER_ROLE_ID = int(os.getenv("OVERSEER_ROLE_ID", 0) or 0)
OWNER_ROLE_IDS = [int(x.strip()) for x in os.getenv("OWNER_ROLE_IDS", "").split("|") if x.strip()]
CO_OWNER_ROLE_IDS = [int(x.strip()) for x in os.getenv("CO_OWNER_ROLE_IDS", "").split("|") if x.strip()]

STAFF_ROLES_IDS = [int(x.strip()) for x in os.getenv("STAFF_ROLES_IDS", "").split("|") if x.strip()]
NON_ACTIVE_ADMIN_ROLES = [int(x.strip()) for x in os.getenv("NON_ACTIVE_ADMIN_ROLES", "").split("|") if x.strip()]
RU_STAFF_ROLE_ID = int(os.getenv("RU_STAFF_ROLE_ID", 0))
RU_MODERATOR_ROLE_ID = int(os.getenv("RU_MODERATOR_ROLE_ID", 0))
ENG_STAFF_ROLE_ID = int(os.getenv("ENG_STAFF_ROLE_ID", 0))
ENG_MODERATOR_ROLE_ID = int(os.getenv("ENG_MODERATOR_ROLE_ID", 0))
STAFF_ANNOUNCEMENT_ROLE_ID = int(os.getenv("STAFF_ANNOUNCEMENT_ROLE_ID", 0))
RAID_MANAGER_ROLE_ID = int(os.getenv("RAID_MANAGER_ROLE_ID", 0))

# Language roles for ephemeral messages/modals (not staff roles)
LANG_RU_ROLE_ID = int(os.getenv("LANG_RU_ROLE_ID", 0))
LANG_ENG_ROLE_ID = int(os.getenv("LANG_ENG_ROLE_ID", 0))

# Left Wing and Right Wing roles (for pinging on vac/na requests)
LEFT_WING_ROLE_ID = int(os.getenv("LEFT_WING_ROLE_ID", 0))
RIGHT_WING_ROLE_ID = int(os.getenv("RIGHT_WING_ROLE_ID", 0))
EXTRA_WING_ROLE_ID = int(os.getenv("EXTRA_WING_ROLE_ID", 0))

# Co-Owner and Owner role IDs (for detecting hierarchy)
CO_OWNER_ROLE_IDS = [int(x.strip()) for x in os.getenv("CO_OWNER_ROLE_IDS", "").split("|") if x.strip()]
OWNER_ROLE_IDS = [int(x.strip()) for x in os.getenv("OWNER_ROLE_IDS", "").split("|") if x.strip()]

# Verified / Unverified swap while on Non Active
VERIFIED_ROLE_ID = int(os.getenv("VERIFIED_ROLE_ID", "1549471515001618542") or 0)
UNVERIFIED_ROLE_ID = int(os.getenv("UNVERIFIED_ROLE_ID", "1549471517858074626") or 0)

# Roblox link status roles
GUEST_ROLE_ID = int(os.getenv("GUEST_ROLE_ID", "1549471407434633337") or 0)
ALLY_ROLE_ID = int(os.getenv("ALLY_ROLE_ID", "1549471511558225982") or 0)
ALLY_LEADER_ROLE_ID = int(os.getenv("ALLY_LEADER_ROLE_ID", "1549471398999621632") or 0)
PEACE_LEADER_ROLE_ID = int(os.getenv("PEACE_LEADER_ROLE_ID", "1549471400195129644") or 0)
MAINERS_ROLE_ID = int(os.getenv("MAINERS_ROLE_ID", "1549471510094151762") or 0)

NON_ACTIVE_CHANNEL_ID = int(os.getenv("NON_ACTIVE_CHANNEL_ID", 0))
VACATION_CHANNEL_ID = int(os.getenv("VACATION_CHANNEL_ID", 0))
DEMOTE_CHANNEL_ID = int(os.getenv("DEMOTE_CHANNEL_ID", 0))
STRIKE_CHANNEL_ID = int(os.getenv("STRIKE_CHANNEL_ID", 0))
VOUCH_CHANNEL_ID = int(os.getenv("VOUCH_CHANNEL_ID", 0))

# Purge allowed channels (non–high-staff). High staff may purge anywhere.
PURGE_CHANNEL_IDS = [
    int(x.strip())
    for x in os.getenv(
        "PURGE_CHANNEL_IDS",
        "1549472268281847889|1549472274187296870",
    ).split("|")
    if x.strip()
]

NON_ACTIVE_WEBHOOK_URL = os.getenv("NON_ACTIVE_WEBHOOK_URL")
VACATION_WEBHOOK_URL = os.getenv("VACATION_WEBHOOK_URL")

WARN_1_2_ROLE_ID = int(os.getenv("WARN_1_2_ROLE_ID", 0))
STRIKE_1_3_ROLE_ID = int(os.getenv("STRIKE_1_3_ROLE_ID", 0))
STRIKE_2_3_ROLE_ID = int(os.getenv("STRIKE_2_3_ROLE_ID", 0))

ENEMY_TAGS = [
    "HR", "XR", "Xraid", "Abyss", "Tensen",
    "Aogiri", "SWAT", "VRH", "TDM", "SC", "Zyra",
]


# --- Backup link access (Kaizen-style) ---
BACKUP_LINK_URL = (os.getenv("BACKUP_LINK_URL") or "").strip()
BACKUP_LOG_CHANNEL_ID = int(os.getenv("BACKUP_LOG_CHANNEL_ID", "0") or 0)
BACKUP_LINES_CHANNEL_ID = int(os.getenv("BACKUP_LINES_CHANNEL_ID", "0") or 0)
BACKUP_LINES_REQUIRED = int(os.getenv("BACKUP_LINES_REQUIRED", "5") or 5)
BACKUP_LINES_TIMEOUT_SEC = int(os.getenv("BACKUP_LINES_TIMEOUT_SEC", "300") or 300)
BACKUP_MIN_LINE_LENGTH = int(os.getenv("BACKUP_MIN_LINE_LENGTH", "15") or 15)


# --- Raid backup registry (in-game) ---
RAID_BACKUP_CHANNEL_ID = int(os.getenv("RAID_BACKUP_CHANNEL_ID", "0") or 0)
RAID_BACKUP_PING_ROLE_ID = int(os.getenv("RAID_BACKUP_PING_ROLE_ID", "0") or 0)
# Language roles for DMs (not staff roles)
RAID_BACKUP_RU_ROLE_ID = int(os.getenv("RAID_BACKUP_RU_ROLE_ID", "0") or 0)
RAID_BACKUP_ENG_ROLE_ID = int(os.getenv("RAID_BACKUP_ENG_ROLE_ID", "0") or 0)
# Test bot: 10 sec; production: 1800 (30 min)
RAID_BACKUP_PING_SEC = int(os.getenv("RAID_BACKUP_PING_SEC", "900") or 900)
# After 2nd missed ping, auto-close in this many seconds (test 60, prod 600)
RAID_BACKUP_FINAL_CLOSE_SEC = int(os.getenv("RAID_BACKUP_FINAL_CLOSE_SEC", "300") or 300)

RAID_BACKUP_WEBHOOK_URL = (os.getenv("RAID_BACKUP_WEBHOOK_URL") or "").strip()

# Join service for custom backup links (leak detection, unique links per user)
JOIN_SERVICE_URL = (os.getenv("JOIN_SERVICE_URL") or "").strip()
JOIN_SERVICE_WEBHOOK_SECRET = (os.getenv("JOIN_SERVICE_WEBHOOK_SECRET") or "").strip()
WEB_PANEL_URL = (os.getenv("WEB_PANEL_URL") or "").strip()  # Web panel URL for join service webhook

# After taking backup link, must set queue within this many seconds
RAID_BACKUP_QUEUE_TIMEOUT_SEC = int(os.getenv("RAID_BACKUP_QUEUE_TIMEOUT_SEC", "600") or 600)

RAID_BACKUP_LOG_CHANNEL_ID = int(os.getenv("RAID_BACKUP_LOG_CHANNEL_ID", "0") or 0)


# ===== ROBLOX PROFILE LINKS =====
ROBLOX_LINK_LOG_CHANNEL_ID = int(os.getenv("ROBLOX_LINK_LOG_CHANNEL_ID", "0") or 0)
# How often to re-check linked profiles for username/display name changes (seconds)
ROBLOX_LINK_CHECK_SEC = int(os.getenv("ROBLOX_LINK_CHECK_SEC", "604800") or 604800)  # 7 days

# ===== BACKUP LINK LEAK DETECTION =====
# Minimum unique IPs within window to trigger leak alert
BACKUP_LEAK_MIN_IPS = int(os.getenv("BACKUP_LEAK_MIN_IPS", "2") or 2)
# Minimum total clicks within window to trigger leak alert
BACKUP_LEAK_MIN_CLICKS = int(os.getenv("BACKUP_LEAK_MIN_CLICKS", "5") or 5)
# Time window in seconds for leak detection (default 1 hour)
BACKUP_LEAK_WINDOW_SEC = int(os.getenv("BACKUP_LEAK_WINDOW_SEC", "3600") or 3600)
# Secret for verifying webhook from web panel
BACKUP_LEAK_WEBHOOK_SECRET = (os.getenv("BACKUP_LEAK_WEBHOOK_SECRET") or "").strip()
# Bot HTTP server port for receiving webhooks (if different from main)
BACKUP_LEAK_WEBHOOK_PORT = int(os.getenv("BACKUP_LEAK_WEBHOOK_PORT", "8081") or 8081)
