"""
Minimal BRSQ Join Wrapper — runs inside the web panel.
POST /v1/instance/resolve  — cache RoQoL once
POST /v1/instance/{id}/issue — personal /j/token
GET  /j/{token} — redirect to Roblox join
"""
from __future__ import annotations

import os
import re
import secrets
import time
from typing import Any, Dict, Optional

import aiohttp
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import RedirectResponse, JSONResponse

router = APIRouter(tags=["join"])

JOIN_API_KEY = (os.getenv("JOIN_API_KEY") or "").strip()
JOIN_PUBLIC_BASE = (os.getenv("JOIN_PUBLIC_BASE") or "").rstrip("/")
JOIN_INSTANCE_TTL = int(os.getenv("JOIN_INSTANCE_TTL") or "21600")

# in-memory store (panel process). For multi-worker use Redis/DB later.
_instances: Dict[str, Dict[str, Any]] = {}
_tokens: Dict[str, Dict[str, Any]] = {}


def _check_key(x_api_key: Optional[str]) -> None:
    if not JOIN_API_KEY:
        return
    if (x_api_key or "").strip() != JOIN_API_KEY:
        raise HTTPException(status_code=401, detail="invalid api key")


def _public_base(request: Request) -> str:
    if JOIN_PUBLIC_BASE:
        return JOIN_PUBLIC_BASE
    # derive from request
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost"
    return f"{proto}://{host}".rstrip("/")


async def _fetch_roqol(url: str) -> Dict[str, Any]:
    """Best-effort extract placeId / gameInstanceId from RoQoL page."""
    place_id = None
    job_id = None
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers={"User-Agent": "BRSQ-Join/1.1"}) as resp:
                html = await resp.text()
        m = re.search(r"placeId[=:](\d+)", html, re.I)
        if m:
            place_id = m.group(1)
        m = re.search(r"gameInstanceId[=:]([0-9a-fA-F-]+)", html)
        if not m:
            m = re.search(r"jobId[=:]([0-9a-fA-F-]+)", html, re.I)
        if m:
            job_id = m.group(1)
        # also try roblox.com links in page
        m = re.search(r"roblox\.com/games/(\d+)", html)
        if m and not place_id:
            place_id = m.group(1)
    except Exception as e:
        print(f"[join] roqol fetch failed: {e}")
    return {"place_id": place_id, "job_id": job_id, "source": url}


@router.post("/v1/instance/resolve")
async def resolve_instance(
    request: Request,
    body: Dict[str, Any],
    x_api_key: Optional[str] = Header(default=None),
):
    _check_key(x_api_key)
    roqol = (body.get("roqol_url") or body.get("url") or "").strip()
    if not roqol:
        raise HTTPException(400, "roqol_url required")
    # reuse existing for same URL
    for iid, inst in _instances.items():
        if inst.get("roqol_url") == roqol and time.time() - inst.get("created_at", 0) < JOIN_INSTANCE_TTL:
            return {
                "instance_id": iid,
                "place_id": inst.get("place_id"),
                "job_id": inst.get("job_id"),
            }
    meta = await _fetch_roqol(roqol)
    iid = secrets.token_urlsafe(12)
    _instances[iid] = {
        "roqol_url": roqol,
        "place_id": meta.get("place_id"),
        "job_id": meta.get("job_id"),
        "backup_id": body.get("backup_id"),
        "host_discord_id": body.get("host_discord_id"),
        "created_at": time.time(),
    }
    return {
        "instance_id": iid,
        "place_id": meta.get("place_id"),
        "job_id": meta.get("job_id"),
    }


@router.post("/v1/instance/{instance_id}/issue")
async def issue_link(
    request: Request,
    instance_id: str,
    body: Dict[str, Any],
    x_api_key: Optional[str] = Header(default=None),
):
    _check_key(x_api_key)
    inst = _instances.get(instance_id)
    if not inst:
        raise HTTPException(404, "instance not found")
    if time.time() - inst.get("created_at", 0) > JOIN_INSTANCE_TTL:
        raise HTTPException(410, "instance expired")
    discord_id = body.get("discord_id")
    token = secrets.token_urlsafe(16)
    _tokens[token] = {
        "instance_id": instance_id,
        "discord_id": discord_id,
        "created_at": time.time(),
        "hits": 0,
    }
    base = _public_base(request)
    custom_url = f"{base}/j/{token}"
    return {
        "token": token,
        "custom_url": custom_url,
        "discord_id": discord_id,
    }


@router.post("/convert")
async def convert_legacy(
    request: Request,
    body: Dict[str, Any],
    x_api_key: Optional[str] = Header(default=None),
):
    """Legacy one-shot: resolve + issue."""
    _check_key(x_api_key)
    roqol = (body.get("roqol_url") or "").strip()
    discord_id = body.get("discord_id")
    backup_id = body.get("backup_id")
    resolved = await resolve_instance(
        request,
        {"roqol_url": roqol, "backup_id": backup_id, "host_discord_id": discord_id},
        x_api_key,
    )
    issued = await issue_link(
        request,
        resolved["instance_id"],
        {"discord_id": discord_id},
        x_api_key,
    )
    return issued


@router.get("/j/{token}")
async def redirect_token(token: str):
    data = _tokens.get(token)
    if not data:
        raise HTTPException(404, "unknown token")
    data["hits"] = int(data.get("hits") or 0) + 1
    inst = _instances.get(data["instance_id"]) or {}
    place_id = inst.get("place_id")
    job_id = inst.get("job_id")
    roqol = inst.get("roqol_url")
    # Prefer Roblox protocol if we have place+job
    if place_id and job_id:
        # deep link
        url = (
            f"https://www.roblox.com/games/{place_id}?gameInstanceId={job_id}"
        )
        return RedirectResponse(url, status_code=302)
    if place_id:
        return RedirectResponse(f"https://www.roblox.com/games/{place_id}", status_code=302)
    if roqol:
        return RedirectResponse(roqol, status_code=302)
    raise HTTPException(410, "no target")


@router.get("/health")
async def health():
    return {"ok": True, "instances": len(_instances), "tokens": len(_tokens)}
