"""URL resolution, normalization, and status computation utilities for music playback."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse, urlunparse


def normalize_url(url: str) -> str:
    """Normalize YouTube and other media URLs.

    - Replaces music.youtube.com with www.youtube.com.
    - Strips radio mix parameters (RD<video_id>, index, start_radio) from single-video URLs.
    - Preserves explicit playlists and album lists.
    """
    if not url:
        return ""
    url = url.replace("music.youtube.com", "www.youtube.com")

    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        path = parsed.path.rstrip("/")
        query = parse_qsl(parsed.query, keep_blank_values=True)
        video_id = next((value for key, value in query if key == "v" and value), "")
        has_video_id = bool(video_id)
        is_video_url = (
            (host.endswith("youtube.com") and path == "/watch" and has_video_id)
            or (host == "youtu.be" and bool(path.strip("/")))
            or (host.endswith("youtube.com") and path.startswith("/shorts/"))
        )
        if not is_video_url:
            return url
        if host == "youtu.be":
            video_id = path.strip("/")
        elif path.startswith("/shorts/"):
            video_id = path.rsplit("/", 1)[-1]
        list_id = next((value for key, value in query if key == "list" and value), "")
        # Keep every explicit playlist or mix. YouTube adds RD<video_id>
        # to some single-video links; that is only auto-radio for the video.
        if list_id and list_id != f"RD{video_id}":
            return url
        query = [
            (key, value)
            for key, value in query
            if key not in {"list", "index", "start_radio"}
        ]
        return urlunparse(parsed._replace(query=urlencode(query)))
    except Exception:
        return url


def playlist_identifier(url: str) -> str:
    """Return a canonical playlist identifier for Lavalink track loading."""
    if not url:
        return ""
    url_lower = url.lower()
    # Spotify URLs pass through as-is (handled by spotify plugin)
    if url_lower.startswith("spotify:playlist:") or url_lower.startswith("spotify:album:"):
        return url
    if "open.spotify.com/playlist/" in url_lower or "open.spotify.com/album/" in url_lower:
        return url
    # YouTube playlists
    url = normalize_url(url)
    try:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        list_id = qs.get("list")
        if list_id:
            lid = list_id[0]
            return f"https://www.youtube.com/playlist?list={lid}"
    except Exception:
        pass
    return url


def to_lavalink_identifier(query: str) -> str:
    """Convert an arbitrary user query or URL into a Lavalink-compatible identifier."""
    if not query:
        return ""
    query_lower = query.lower()
    if query_lower.startswith("spotify:") or query_lower.startswith("spsearch:"):
        return query
    if query.startswith("ytsearch:") or query.startswith("http://") or query.startswith("https://"):
        return normalize_url(query)
    return f"ytsearch:{query}"


def is_playlist_url(url: str) -> bool:
    """Check if the provided URL represents a playlist or album."""
    if not url:
        return False
    lower = url.lower()
    if "start_radio=1" in lower:
        return True
    if "open.spotify.com/playlist/" in lower:
        return True
    if "open.spotify.com/album/" in lower:
        return True
    if lower.startswith("spotify:playlist:"):
        return True
    if lower.startswith("spotify:album:"):
        return True
    return bool(re.search(r"[?&]list=([^&]+)", lower))


def compute_music_status(*, voice_connected: bool, has_current: bool, is_paused: bool) -> str:
    """Compute the high-level player status string ('playing', 'paused', 'idle', 'inactive')."""
    if has_current and not is_paused:
        return "playing"
    if has_current and is_paused:
        return "paused"
    if voice_connected and not has_current:
        return "idle"
    return "inactive"
