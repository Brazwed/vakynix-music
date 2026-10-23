"""Domain entity representing the voice and playback state for a single Discord guild."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from filhas.music.queue_model import QueuedTrack, SessionQueue
from filhas.music.voice.url_utils import compute_music_status


@dataclass
class GuildVoiceSession:
    """Encapsulates all runtime voice and playback state for a specific guild."""

    guild_id: int
    queue: SessionQueue = field(default_factory=SessionQueue)
    channel_id: int | None = None
    protocol: Any | None = None
    current_track: QueuedTrack | None = None
    position_ms: int = 0
    is_paused: bool = False
    loop_mode: str = "off"
    idle_since: float | None = None
    empty_queue_since: float | None = None
    grace_until: float = 0.0
    is_active: bool = False
    reconnecting: bool = False
    track_end_seen: float = 0.0
    voice_participants: dict[int, dict[int, bool]] = field(default_factory=dict)

    @property
    def status(self) -> str:
        """Compute the high-level player status string ('playing', 'paused', 'idle', 'inactive')."""
        return compute_music_status(
            voice_connected=self.is_active or self.channel_id is not None or self.protocol is not None,
            has_current=self.current_track is not None,
            is_paused=self.is_paused,
        )

    @property
    def has_current(self) -> bool:
        """Return True if a track is currently loaded and playing/paused."""
        return self.current_track is not None

    def set_playing(self, track: QueuedTrack, *, position_ms: int = 0) -> None:
        """Transition session to active playback for the given track."""
        self.current_track = track
        track.status = "playing"
        self.queue.set_playing(track)
        self.position_ms = max(0, int(position_ms))
        self.is_paused = False
        self.is_active = True
        self.empty_queue_since = None

    def clear_current_track(self) -> None:
        """Clear the currently playing track and reset position/pause flags."""
        self.current_track = None
        self.position_ms = 0
        self.is_paused = False

    def mark_active(self, *, channel_id: int | None = None) -> None:
        """Mark this guild session as active and optionally bind its voice channel."""
        self.is_active = True
        if channel_id is not None:
            self.channel_id = int(channel_id)

    def mark_inactive(self) -> None:
        """Mark this guild session as inactive."""
        self.is_active = False

    def reset_runtime_state(
        self,
        *,
        clear_queue: bool = True,
        clear_grace: bool = True,
    ) -> None:
        """Reset runtime state when the bot leaves or unbinds from a voice channel."""
        self.idle_since = None
        self.empty_queue_since = None
        self.loop_mode = "off"
        if clear_grace:
            self.grace_until = 0.0
        self.protocol = None
        self.is_active = False
        self.channel_id = None
        self.reconnecting = False
        self.voice_participants.clear()
        self.clear_current_track()
        if clear_queue:
            self.queue = SessionQueue()
