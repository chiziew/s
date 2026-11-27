import requests
import re
import discord
import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional, Tuple
from config import ENEMY_TAGS

executor = ThreadPoolExecutor(max_workers=10)

def extract_user_identifier(input_str: str) -> Tuple[Optional[int], Optional[str]]:
    """Возвращает (user_id, username)"""
    input_str = input_str.strip()
    
    match = re.search(r"roblox\.com/users/(\d+)", input_str)
    if match:
        return int(match.group(1)), None
    
    if input_str.isdigit():
        return int(input_str), None
    
    match = re.search(r"roblox\.com/([^/]+)", input_str)
    if match:
        return None, match.group(1)
    
    return None, input_str

def get_user_info_sync(user_id: int) -> Any:
    """Получает информацию о пользователе по ID"""
    try:
        r = requests.get(f"https://users.roblox.com/v1/users/{user_id}", timeout=5)
        if r.status_code == 200:
            return r.json()
    except:
        pass
    return None

async def check_roblox_profile(ctx: Any, input_str: str) -> None:
    user_id, username = extract_user_identifier(input_str)
    loop = asyncio.get_event_loop()

    # === 1. Получаем информацию о пользователе ===
    try:
        if user_id:
            r = requests.get(f"https://users.roblox.com/v1/users/{user_id}", timeout=10)
        else:
            r = requests.post(
                "https://users.roblox.com/v1/usernames/users",
                json={"usernames": [username], "excludeBannedUsers": False},
                timeout=10
            )
        
        data = r.json()
        
        if r.status_code != 200 or (not data.get("data") and not user_id):
            embed = discord.Embed(
                title="❌ User Not Found",
                description=f"Could not find Roblox user: `{input_str}`",
                color=discord.Color.red()
            )
            return await ctx.send(embed=embed)

        if user_id:
            user = data
        else:
            if not data.get("data"):
                embed = discord.Embed(
                    title="❌ User Not Found",
                    description=f"No user found with username: `{username}`",
                    color=discord.Color.red()
                )
                return await ctx.send(embed=embed)
            user = data["data"][0]

        user_id = user["id"]
        display_name = user.get("displayName", "Unknown")
        name = user.get("name", "Unknown")

    except Exception as e:
        embed = discord.Embed(
            title="❌ API Error",
            description="Error connecting to Roblox API.",
            color=discord.Color.red()
        )
        return await ctx.send(embed=embed)

    # === 2. Получаем список друзей ===
    try:
        friends_resp = requests.get(
            f"https://friends.roblox.com/v1/users/{user_id}/friends",
            timeout=12
        )
        
        if friends_resp.status_code == 403:
            embed = discord.Embed(
                title="🔒 Profile is Private",
                description=f"**{display_name}** (@{name})\n\nFriend list is private.",
                color=discord.Color.orange(),
                url=f"https://www.roblox.com/users/{user_id}/profile"
            )
            return await ctx.send(embed=embed)

        friends_data = friends_resp.json()
        friends = friends_data.get("data", [])
    except:
        embed = discord.Embed(
            title="❌ Error",
            description="Failed to load friends list.",
            color=discord.Color.red()
        )
        return await ctx.send(embed=embed)

    if not friends:
        embed = discord.Embed(
            title="✅ Clean Profile",
            description=f"**{display_name}** (@{name})\nUser has no friends.",
            color=discord.Color.green(),
            url=f"https://www.roblox.com/users/{user_id}/profile"
        )
        return await ctx.send(embed=embed)

    # === 3. Получаем полную информацию о каждом друге ===
    found = []
    
    for friend in friends:
        friend_id = friend.get("id")
        
        # Получаем полную информацию о друге
        friend_info = await loop.run_in_executor(executor, get_user_info_sync, friend_id)
        
        if friend_info:
            fusername = friend_info.get("name", "")
            fdisplayname = friend_info.get("displayName", "")
        else:
            # Если API не вернул данные, используем то что есть или ID
            fusername = friend.get("name", "")
            fdisplayname = friend.get("displayName", "")
            
            # Если всё равно пусто, показываем ID
            if not fusername:
                fusername = f"ID_{friend_id}"
            if not fdisplayname:
                fdisplayname = f"User_{friend_id}"
        
        # Получаем дополнительные теги друга
        friend_tags = await get_friend_tags(friend_id)
        
        # Проверяем все источники
        all_text = f"{fusername} {fdisplayname} {friend_tags}".lower()
        
        found_tags = []
        for tag in ENEMY_TAGS:
            if tag.lower() in all_text:
                found_tags.append(tag)
        
        if found_tags:
            found_tags = list(dict.fromkeys(found_tags))
            display_name_value = fdisplayname if fdisplayname and fdisplayname.strip() else (fusername if fusername else f"ID_{friend_id}")
            username_value = fusername if fusername and fusername.strip() else f"ID_{friend_id}"
            
            found.append({
                "id": friend_id,
                "displayname": display_name_value,
                "username": username_value,
                "tags": found_tags
            })

    # === 4. Формируем результат ===
    if found:
        embed = discord.Embed(
            title="⚠️ Found Enemy Tags", 
            color=discord.Color.red(),
            url=f"https://www.roblox.com/users/{user_id}/profile"
        )
        embed.description = f"**Checked:** [{display_name}](https://www.roblox.com/users/{user_id}/profile) (@{name})"
        
        result_lines = []
        for enemy in found:
            profile_url = f"https://www.roblox.com/users/{enemy['id']}/profile"
            tags_str = ", ".join(enemy['tags'])
            display_name_for_link = enemy['displayname'] if enemy['displayname'] else enemy['username']
            username_for_display = enemy['username'] if enemy['username'] else str(enemy['id'])
            
            result_lines.append(f"• [{display_name_for_link}]({profile_url}) (@{username_for_display}) — {tags_str}")
        
        result_text = "\n".join(result_lines)
        
        if len(result_text) > 1000:
            chunks = []
            current_chunk = ""
            for line in result_lines:
                if len(current_chunk) + len(line) + 1 > 1000:
                    chunks.append(current_chunk)
                    current_chunk = line
                else:
                    current_chunk += "\n" + line if current_chunk else line
            if current_chunk:
                chunks.append(current_chunk)
            
            embed.add_field(
                name=f"Found: {len(found)} (Part 1/{len(chunks)})", 
                value=chunks[0], 
                inline=False
            )
            for i, chunk in enumerate(chunks[1:], start=2):
                embed.add_field(
                    name=f"Part {i}/{len(chunks)}", 
                    value=chunk, 
                    inline=False
                )
        else:
            embed.add_field(
                name=f"Found: {len(found)}", 
                value=result_text, 
                inline=False
            )
    else:
        embed = discord.Embed(
            title="✅ Clean Profile",
            description=f"**{display_name}** (@{name})\nNo enemy tags found in friends.",
            color=discord.Color.green(),
            url=f"https://www.roblox.com/users/{user_id}/profile"
        )

    await ctx.send(embed=embed)


async def get_friend_tags(user_id: int) -> str:
    """Получает дополнительные теги друга из групп и описания"""
    tags = ""
    
    try:
        groups_resp = requests.get(
            f"https://groups.roblox.com/v2/users/{user_id}/groups/roles",
            timeout=8
        )
        if groups_resp.status_code == 200:
            groups_data = groups_resp.json()
            for group in groups_data.get("data", []):
                group_name = group.get("group", {}).get("name", "")
                role_name = group.get("role", {}).get("name", "")
                tags += f" {group_name} {role_name}"
    except:
        pass
    
    try:
        user_resp = requests.get(f"https://users.roblox.com/v1/users/{user_id}", timeout=8)
        if user_resp.status_code == 200:
            user_data = user_resp.json()
            description = user_data.get("description", "")
            tags += f" {description}"
    except:
        pass
    
    return tags