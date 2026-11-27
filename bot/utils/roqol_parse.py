"""Roqol/RoQoL link parser for extracting instance payload (place_id, job_id)."""

from __future__ import annotations

import re
import json
import urllib.parse
from typing import Any, Optional


def parse_roqol_url(url: str) -> dict[str, Any]:
    """
    Parse a Roqol/RoQoL URL and extract instance payload.

    Supported formats:
    - https://roqol.io/i/XXXXXX
    - https://roqoLio/i/XXXXXX
    - https://www.roqol.io/i/XXXXXX
    - roqol://... (protocol)
    - Direct Roblox game URLs with placeId/jobId

    Returns:
        dict with keys: place_id, job_id, source_url, resolved_at, parse_status
    """
    if not url:
        return {"parse_status": "failed", "error": "empty_url"}

    url = url.strip()
    result = {
        "place_id": None,
        "job_id": None,
        "source_url": url,
        "resolved_at": None,
        "parse_status": "failed",
    }

    # Try to extract from roqol.io short link
    # Pattern: https://roqol.io/i/XXXXXX or roqoLio/i/XXXXXX
    roqol_match = re.search(r'roqo?l\.io/i/([A-Za-z0-9]+)', url, re.IGNORECASE)
    if roqol_match:
        # For short links, we can't directly extract place_id/job_id
        # They would need HTTP resolution (follow redirect or API call)
        # For now, mark as needing resolution
        result["parse_status"] = "needs_resolution"
        result["roqol_token"] = roqol_match.group(1)
        return result

    # Try direct Roblox game URL with placeId and gameInstanceId/jobId
    # https://www.roblox.com/games/{placeId}?gameInstanceId={jobId}
    # or https://www.roblox.com/games/{placeId}?jobId={jobId}
    parsed = urllib.parse.urlparse(url)
    query = urllib.parse.parse_qs(parsed.query)

    place_id = None
    job_id = None

    # Extract place_id from path: /games/{placeId}
    path_match = re.search(r'/games/(\d+)', parsed.path)
    if path_match:
        place_id = int(path_match.group(1))

    # Extract job_id from query params
    if 'gameInstanceId' in query:
        job_id = query['gameInstanceId'][0]
    elif 'jobId' in query:
        job_id = query['jobId'][0]

    if place_id and job_id:
        result["place_id"] = place_id
        result["job_id"] = job_id
        result["parse_status"] = "ok"
        import time
        result["resolved_at"] = int(time.time())
        return result

    # Try Roblox protocol URL: roblox://placeID=...&gameInstanceId=...
    if parsed.scheme == 'roblox':
        if 'placeID' in query:
            result["place_id"] = int(query['placeID'][0])
        if 'gameInstanceId' in query:
            result["job_id"] = query['gameInstanceId'][0]
        if result["place_id"] and result["job_id"]:
            result["parse_status"] = "ok"
            import time
            result["resolved_at"] = int(time.time())
            return result

    # If we got place_id but no job_id
    if place_id:
        result["place_id"] = place_id
        result["parse_status"] = "partial"
        return result

    return result


async def resolve_roqol_token(token: str) -> dict[str, Any]:
    """
    Resolve a Roqol short link token by following the redirect.
    This would need to be called server-side to get the actual place_id/job_id.

    For now, returns a structure indicating resolution is needed.
    In production, this should make an HTTP request to the Roqol service.
    """
    return {
        "place_id": None,
        "job_id": None,
        "parse_status": "needs_resolution",
        "roqol_token": token,
        "note": "HTTP resolution required - implement follow redirect to roqol.io/i/{token}"
    }


def build_roblox_join_url(place_id: int, job_id: str) -> str:
    """Build Roblox protocol URL for launching the game."""
    return f"roblox://placeID={place_id}&gameInstanceId={job_id}"


def build_roblox_web_url(place_id: int, job_id: str) -> str:
    """Build Roblox web URL (fallback)."""
    return f"https://www.roblox.com/games/{place_id}?gameInstanceId={job_id}"


# Test function
if __name__ == "__main__":
    import asyncio

    test_urls = [
        "https://roqol.io/i/Clx3R6",
        "https://www.roblox.com/games/123456789?gameInstanceId=abc123def456",
        "https://www.roblox.com/games/987654321?jobId=xyz789",
        "roblox://placeID=123456789&gameInstanceId=abc123def456",
    ]

    for url in test_urls:
        result = parse_roqol_url(url)
        print(f"URL: {url}")
        print(f"Result: {json.dumps(result, indent=2)}")
        print("---")