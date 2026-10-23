"""SessionQueue — preservativ music queue model.

Replaces the destructive deque/popleft model with a list + cursor + status
per track.  Tracks are never removed from the list; advancing, skipping, or
looping only mutates status and cursor position.

Status lifecycle:
    queued → playing → played | skipped | interrupted
    loop queue: played/skipped/queued → queued (reset_for_loop_queue)
    remove: any non-playing → removed
    restart: playing → interrupted (from_records_demote_playing)

Key invariants:
    - cursor points to the current playing track (or -1 if none)
    - tracks list is append-only (compact may rebuild excluding removed)
    - up_next() returns tracks after cursor with status=queued
    - history() returns tracks with status in (played, skipped, interrupted)
    - total_count() excludes removed; raw_count() includes all
    - remaining_count() includes queued and playing
    - compact() rebuilds _tracks excluding removed entries when ratio exceeds threshold
"""

from __future__ import annotations

import logging
from typing import Any

from shared.kernel.spotify_urls import is_spotify_url, is_valid_spotify_play_url
from filhas.music.lavalink_client import LavalinkTrack

logger = logging.getLogger("VakynixBot")

def detect_source_type(
    *,
    query: str | None = None,
    uri: str | None = None,
    load_type: str | None = None,
    is_stream: bool = False,
) -> str:
    if is_stream:
        return "live"
    if load_type == "search":
        return "search"
    url = (query or uri or "").lower()
    if "spotify.com/album" in url or "spotify:album:" in url:
        return "album"
    if "spotify.com/playlist" in url or "spotify:playlist:" in url:
        return "playlist"
    if url.startswith("sprec:") or "spotify:station:" in url:
        return "radio"
    if url.startswith("spsearch:"):
        return "search"
    if load_type == "playlist":
        if "list=rd" in url or "start_radio=1" in url:
            return "radio"
        if "list=pl" in url:
            return "playlist"
        return "playlist"
    if load_type == "track":
        return "single"
    if url:
        if "list=rd" in url or "start_radio=1" in url:
            return "radio"
        if "list=pl" in url or "list=OL" in url or "list=FL" in url:
            return "playlist"
    if query and not query.startswith("http") and not query.startswith("spotify"):
        return "search"
    return "single"


class QueuedTrack:
    __slots__ = ("track_url", "track_meta", "added_by", "lavalink_track", "is_playlist", "source_type", "status")

    def __init__(
        self,
        track_url: str,
        track_meta: dict[str, Any] | None = None,
        added_by: int = 0,
        lavalink_track: LavalinkTrack | None = None,
        is_playlist: bool = False,
        source_type: str = "single",
        status: str = "queued",
    ) -> None:
        self.track_url = track_url
        self.track_meta = track_meta or {}
        self.added_by = added_by
        self.lavalink_track = lavalink_track
        self.is_playlist = is_playlist
        self.source_type = source_type
        self.status = status

    def to_dict(self) -> dict[str, Any]:
        meta = self.track_meta or {}
        dur = meta.get("length") if meta.get("length") is not None else meta.get("duration")
        is_stream = self.source_type == "live" or (isinstance(dur, (int, float)) and dur <= 0)
        title = meta.get("title") or meta.get("title")
        if not title:
            url = self.track_url or ""
            if url.startswith("http"):
                try:
                    from urllib.parse import urlparse
                    parsed = urlparse(url)
                    host = parsed.hostname or ""
                    host = host.replace("www.", "", 1) if host.startswith("www.") else host
                    title = f"{host}{parsed.pathname}" if host else url
                except Exception:
                    title = url
            else:
                title = url or "Sem titulo"
        author = meta.get("author") or meta.get("sourceName")
        thumbnail = meta.get("thumbnail") or meta.get("artworkUrl")
        uri = meta.get("uri") or self.track_url
        normalized_meta = {
            "title": title,
            "author": author,
            "thumbnail": thumbnail,
            "uri": uri,
            "isStream": is_stream,
            "sourceType": self.source_type,
        }
        for key, val in meta.items():
            if key not in normalized_meta:
                normalized_meta[key] = val
        return {
            "track_url": self.track_url,
            "track_meta": normalized_meta,
            "added_by": self.added_by,
            "source_type": self.source_type,
            "status": self.status,
            "is_stream": is_stream,
        }


class SessionQueue:
    __slots__ = ("_tracks", "_cursor")

    _COMPACT_RATIO: float = 0.5

    def __init__(self) -> None:
        self._tracks: list[QueuedTrack] = []
        self._cursor: int = -1

    @classmethod
    def from_records(cls, records: list[dict[str, Any]]) -> SessionQueue:
        sq = cls()
        cursor = -1
        for rec in records:
            status = rec.get("status", "queued")
            qt = QueuedTrack(
                track_url=rec["track_url"],
                track_meta=rec.get("track_meta"),
                added_by=int(rec.get("added_by", 0)),
                source_type=rec.get("source_type", "single"),
                status=status,
            )
            sq._tracks.append(qt)
            if status == "playing":
                cursor = len(sq._tracks) - 1
        sq._cursor = cursor
        return sq

    @classmethod
    def from_records_demote_playing(cls, records: list[dict[str, Any]]) -> tuple[SessionQueue, QueuedTrack | None]:
        """Reconstruct SessionQueue from DB records, demoting 'playing' to 'interrupted'.

        When a child restarts, any track with status='playing' in the DB cannot
        be auto-resumed (Lavalink/voice state is lost). This method:

        1. Marks former 'playing' tracks as 'interrupted' so the queue is valid
        2. Returns the demoted track separately so the caller can attempt
           re-resolution via /play or /reconnect if desired
        3. Sets cursor=-1 since nothing is actively playing after restart

        The 'interrupted' status distinguishes tracks that were actively
        playing before the restart from normal queued tracks. They appear
        in history (not up_next) and can be re-played by the user.
        """
        sq = cls()
        demoted: QueuedTrack | None = None
        for rec in records:
            status = rec.get("status", "queued")
            qt = QueuedTrack(
                track_url=rec["track_url"],
                track_meta=rec.get("track_meta"),
                added_by=int(rec.get("added_by", 0)),
                source_type=rec.get("source_type", "single"),
                status=status,
            )
            if qt.status == "playing":
                qt.status = "interrupted"
                demoted = qt
            if qt.status not in ("removed",):
                sq._tracks.append(qt)
        sq._cursor = -1
        return sq, demoted

    def append(self, track: QueuedTrack) -> int:
        self._tracks.append(track)
        return len(self._tracks) - 1

    def extend(self, tracks: list[QueuedTrack]) -> tuple[int, int]:
        start = len(self._tracks)
        self._tracks.extend(tracks)
        return start, len(self._tracks) - 1

    def current(self) -> QueuedTrack | None:
        if 0 <= self._cursor < len(self._tracks):
            return self._tracks[self._cursor]
        return None

    def current_index(self) -> int:
        return self._cursor

    def display_index(self) -> int:
        if self._cursor < 0:
            return -1
        count = 0
        for i, t in enumerate(self._tracks):
            if i == self._cursor:
                break
            if t.status != "removed":
                count += 1
        if 0 <= self._cursor < len(self._tracks) and self._tracks[self._cursor].status != "removed":
            count += 1
        else:
            return -1
        return count - 1

    def start_first(self) -> QueuedTrack | None:
        for i, t in enumerate(self._tracks):
            if t.status == "queued":
                t.status = "playing"
                self._cursor = i
                return t
        return None

    def advance(self, *, loop_mode: str = "off") -> QueuedTrack | None:
        cur = self.current()
        if cur is not None and cur.status == "playing":
            if loop_mode == "track":
                return cur
            cur.status = "played"

        next_track = self._find_next_queued()
        if next_track is not None:
            next_track.status = "playing"
            self._cursor = self._tracks.index(next_track)
            return next_track

        if loop_mode == "queue":
            self.reset_for_loop_queue()
            first = self._find_next_queued()
            if first is not None:
                first.status = "playing"
                self._cursor = self._tracks.index(first)
                return first

        self._cursor = -1
        return None

    def skip(self, *, loop_mode: str = "off") -> QueuedTrack | None:
        cur = self.current()
        if cur is not None and cur.status == "playing":
            cur.status = "skipped"

        next_track = self._find_next_queued()
        if next_track is not None:
            next_track.status = "playing"
            self._cursor = self._tracks.index(next_track)
            return next_track

        if loop_mode == "queue":
            self.reset_for_loop_queue()
            first = self._find_next_queued()
            if first is not None:
                first.status = "playing"
                self._cursor = self._tracks.index(first)
                return first

        self._cursor = -1
        return None

    def repeat_current(self) -> QueuedTrack | None:
        cur = self.current()
        return cur

    def up_next(self) -> list[QueuedTrack]:
        if self._cursor < 0:
            return [t for t in self._tracks if t.status == "queued"]
        return [t for t in self._tracks[self._cursor + 1 :] if t.status == "queued"]

    def history(self) -> list[QueuedTrack]:
        return [t for t in self._tracks if t.status in ("played", "skipped", "interrupted")]

    def all_tracks(self) -> list[QueuedTrack]:
        return list(self._tracks)

    def compact(self) -> int:
        removed_before = 0
        for t in self._tracks[:self._cursor] if self._cursor >= 0 else []:
            if t.status == "removed":
                removed_before += 1
        cursor_on_removed = (
            self._cursor >= 0
            and self._cursor < len(self._tracks)
            and self._tracks[self._cursor].status == "removed"
        )
        old_len = len(self._tracks)
        self._tracks = [t for t in self._tracks if t.status != "removed"]
        if cursor_on_removed:
            self._cursor = -1
        elif self._cursor >= 0:
            self._cursor -= removed_before
        pruned = old_len - len(self._tracks)
        if pruned:
            logger.debug("compact: pruned %d tracks, new length %d", pruned, len(self._tracks))
        return pruned

    def _maybe_compact(self) -> None:
        if self._tracks and self.removed_count() / len(self._tracks) > self._COMPACT_RATIO:
            self.compact()

    def clear_queued(self) -> int:
        count = 0
        for t in self._tracks:
            if t.status == "queued":
                t.status = "removed"
                count += 1
        self._maybe_compact()
        return count

    def clear_queued_and_history(self) -> int:
        count = 0
        for t in self._tracks:
            if t.status in ("queued", "played", "skipped", "interrupted"):
                t.status = "removed"
                count += 1
        self._maybe_compact()
        return count

    def clear_all(self) -> None:
        self._tracks.clear()
        self._cursor = -1

    def total_count(self) -> int:
        return sum(1 for t in self._tracks if t.status != "removed")

    def raw_count(self) -> int:
        return len(self._tracks)

    def removed_count(self) -> int:
        return sum(1 for t in self._tracks if t.status == "removed")

    def played_count(self) -> int:
        return sum(1 for t in self._tracks if t.status in ("played", "skipped", "interrupted"))

    def remaining_count(self) -> int:
        return sum(1 for t in self._tracks if t.status in ("queued", "playing"))

    def reset_for_loop_queue(self) -> bool:
        changed = False
        for t in self._tracks:
            if t.status in ("played", "skipped"):
                t.status = "queued"
                changed = True
        return changed

    def remove_at(self, index: int) -> QueuedTrack | None:
        if index < 0 or index >= len(self._tracks):
            return None
        track = self._tracks[index]
        if track.status == "playing":
            return None
        track.status = "removed"
        self._maybe_compact()
        return track

    def queued_list(self) -> list[QueuedTrack]:
        return [t for t in self._tracks if t.status == "queued"]

    def _find_next_queued(self) -> QueuedTrack | None:
        start = self._cursor + 1 if self._cursor >= 0 else 0
        for t in self._tracks[start:]:
            if t.status == "queued":
                return t
        for t in self._tracks[:start]:
            if t.status == "queued":
                return t
        return None

    def set_playing(self, track: QueuedTrack) -> None:
        try:
            idx = self._tracks.index(track)
        except ValueError:
            self._tracks.append(track)
            idx = len(self._tracks) - 1
        cur = self.current()
        if cur is not None and cur is not track and cur.status == "playing":
            cur.status = "played"
        track.status = "playing"
        self._cursor = idx
