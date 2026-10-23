"""Package filhas.music.voice providing modular voice and playback subcomponents."""

from __future__ import annotations

from typing import Any

from filhas.music.voice.session import GuildVoiceSession
from filhas.music.voice.url_utils import (
    compute_music_status,
    is_playlist_url,
    normalize_url,
    playlist_identifier,
    to_lavalink_identifier,
)

__all__ = [
    "GuildVoiceSession",
    "compute_music_status",
    "is_playlist_url",
    "normalize_url",
    "playlist_identifier",
    "to_lavalink_identifier",
    "ChildMusicController",
    "make_default_state",
    "LavalinkVoiceProtocol",
]


def __getattr__(name: str) -> Any:
    """Lazy-load controller and protocol from child_voice to avoid circular imports."""
    if name in {"ChildMusicController", "make_default_state", "LavalinkVoiceProtocol"}:
        import filhas.music.child_voice as cv

        return getattr(cv, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
