"""HTTP client for BRSQ Join Wrapper (no Roblox API)."""

from __future__ import annotations

import os
from typing import Any, Optional

import aiohttp

JOIN_SERVICE_URL = (os.getenv("JOIN_SERVICE_URL") or "").rstrip("/")
JOIN_API_KEY = (os.getenv("JOIN_API_KEY") or "").strip()
JOIN_PUBLIC_BASE = (os.getenv("JOIN_PUBLIC_BASE") or JOIN_SERVICE_URL).rstrip("/")


def enabled() -> bool:
    return bool(JOIN_SERVICE_URL)


def _headers() -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    if JOIN_API_KEY:
        h["X-Api-Key"] = JOIN_API_KEY
    return h


async def resolve_instance(
    roqol_url: str,
    backup_id: Optional[int] = None,
    host_discord_id: Optional[int] = None,
    note: Optional[str] = None,
) -> dict[str, Any]:
    """
    Call once when backup is registered.
    RoQoL is fetched on the join service (once, then cached).
    """
    if not enabled():
        raise RuntimeError("JOIN_SERVICE_URL is not set")
    payload = {
        "roqol_url": roqol_url,
        "backup_id": backup_id,
        "host_discord_id": host_discord_id,
        "note": note,
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{JOIN_SERVICE_URL}/v1/instance/resolve",
            json=payload,
            headers=_headers(),
            timeout=aiohttp.ClientTimeout(total=20),
        ) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                detail = data.get("detail") if isinstance(data, dict) else data
                raise RuntimeError(f"resolve {resp.status}: {detail}")
            # expand relative custom_url
            if isinstance(data, dict):
                cu = data.get("custom_url") or data.get("url")
                if cu and isinstance(cu, str) and cu.startswith("/") and JOIN_PUBLIC_BASE:
                    data["custom_url"] = JOIN_PUBLIC_BASE.rstrip("/") + cu
            return data


async def issue_personal_link(
    instance_id: str,
    discord_id: int,
    note: Optional[str] = None,
) -> dict[str, Any]:
    """
    Personal /j/token for a user. Does not hit RoQoL or Roblox API.
    """
    if not enabled():
        raise RuntimeError("JOIN_SERVICE_URL is not set")
    payload = {"discord_id": int(discord_id), "note": note}
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{JOIN_SERVICE_URL}/v1/instance/{instance_id}/issue",
            json=payload,
            headers=_headers(),
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                detail = data.get("detail") if isinstance(data, dict) else data
                raise RuntimeError(f"issue {resp.status}: {detail}")
            return data
