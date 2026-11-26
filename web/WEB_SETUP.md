# Web Panel — Discord OAuth setup

## 1. Discord Application
1. https://discord.com/developers/applications → New Application (or existing bot app)
2. **OAuth2 → Redirects** add:
   `http://127.0.0.1:8080/auth/discord/callback`
3. Copy **Client ID** and **Client Secret**

## 2. .env
```env
DISCORD_CLIENT_ID=...
DISCORD_CLIENT_SECRET=...
DISCORD_REDIRECT_URI=http://127.0.0.1:8080/auth/discord/callback
GUILD_ID=...
TOKEN=...   # or ENCRYPTED_TOKEN + BOT_SECRET (bot must be in the guild)
WEB_ADMIN_PASSWORD=...  # optional password fallback
```

Bot needs permission to view members (Server Members Intent enabled in portal).

## 3. Access
- Rank **Head Administrator** and above on the guild
- Owner (`OWNER_ID`) always allowed
- Permissions:
  - Head Admin+: view panel, inactive, discipline
  - Left Wing+: rmdays, deactivate vouch
  - Developer+: security page

## 4. Run
```bat
start_web.bat
```
http://127.0.0.1:8080 → Login with Discord
