"""Spotify URL helpers shared by the mother and child music processes."""

from __future__ import annotations

import re

_SPOTIFY_PLAYABLE_RE = re.compile(
    r"(?:"
    r"open\.spotify\.com/(?:intl-[a-z]{2}/)?(?:track|album|playlist)/([a-zA-Z0-9]+)"
    r"|spotify:(?:track|album|playlist):([a-zA-Z0-9]+)"
    r")",
    re.IGNORECASE,
)


def is_spotify_url(url: str | None) -> bool:
    """Return whether *url* has a Spotify URL or URI form."""
    if not url:
        return False
    lower = url.lower()
    return "open.spotify.com/" in lower or lower.startswith("spotify:")


def is_valid_spotify_play_url(url: str | None) -> bool:
    """Return whether *url* is a playable Spotify track, album, or playlist."""
    return bool(url and is_spotify_url(url) and _SPOTIFY_PLAYABLE_RE.search(url))
