"""Child-side voice controller for Lavalink playback.

The child bot receives commands from the mother over ``child_server``. This
controller owns the Discord voice connection and translates command payloads
into Lavalink operations.

Architecture:
- Lavalink is a stateless audio player: one track per guild, no queue.
- This controller owns the in-memory queue per guild.
- On TrackEndEvent(reason="finished"), auto-play next from queue.
- On TrackEndEvent(reason="replaced"), ignore (skip already set the new track).
- On TrackExceptionEvent/TrackStuckEvent, skip to next track.

Stability features:
- Per-guild asyncio.Lock prevents races between play/skip/on_track_end.
- DB sync: state changes mirror the SessionQueue snapshot into music_queue.
- Session resume: on Lavalink WS reconnect, voice state is re-sent.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import weakref
from typing import Any

import nextcord

from shared.kernel.database import (
    MUSIC_CHILD_IDLE,
    MUSIC_CHILD_PLAYING,
    MUSIC_CHILD_RESERVED,
    clear_music_session,
    clear_music_queue,
    get_music_queue,
    get_music_session,
    list_music_sessions_for_child,
    mark_music_queue_orphaned,
    move_music_session_channel,
    sync_music_queue_snapshot,
    update_music_track,
    update_music_tracks_batch,
)
from filhas.music.lavalink_client import LavalinkClient, LavalinkError, LavalinkTrack
from filhas.music.queue_model import QueuedTrack, SessionQueue, detect_source_type

logger = logging.getLogger("VakynixBot")


class ChildMusicError(RuntimeError):
    pass


class LavalinkVoiceProtocol(nextcord.VoiceProtocol):
    """Minimal VoiceProtocol that forwards Discord voice data to Lavalink."""

    def __init__(self, client: Any, channel: Any, controller: "ChildMusicController") -> None:
        super().__init__(client, channel)
        self.controller = controller
        self.session_id: str | None = None
        self.token: str | None = None
        self.endpoint: str | None = None
        self.guild_id = int(channel.guild.id)
        self.channel_id = int(channel.id)
        self._voice_ready = asyncio.Event()

    async def on_voice_state_update(self, data: dict[str, Any]) -> None:
        self.session_id = data.get("session_id")
        await self._maybe_update_voice()

    async def on_voice_server_update(self, data: dict[str, Any]) -> None:
        self.token = data.get("token")
        self.endpoint = data.get("endpoint")
        guild_id = data.get("guild_id")
        if guild_id is not None:
            self.guild_id = int(guild_id)
        await self._maybe_update_voice()

    async def connect(self, *, timeout: float, reconnect: bool) -> None:
        await self.channel.guild.change_voice_state(
            channel=self.channel,
            self_deaf=True,
            self_mute=False,
        )
        self.controller.register_protocol(self.guild_id, self)

    async def disconnect(self, *, force: bool = False) -> None:
        await self.channel.guild.change_voice_state(channel=None)
        self.controller.unregister_protocol(self.guild_id)
        self._voice_ready.clear()
        cleanup = getattr(self, "cleanup", None)
        if callable(cleanup):
            cleanup()

    async def _maybe_update_voice(self) -> None:
        if not (self.session_id and self.token and self.endpoint):
            return
        await self.controller.update_voice(
            self.guild_id,
            channel_id=self.channel_id,
            token=self.token,
            endpoint=self.endpoint,
            session_id=self.session_id,
        )
        self._voice_ready.set()

    async def wait_voice_ready(self, timeout: float = 10.0) -> None:
        await asyncio.wait_for(self._voice_ready.wait(), timeout=timeout)


def make_default_state() -> dict[str, Any]:
    return {
        "status": "alive",
        "lavalink_connected": False,
        "current_track_url": None,
        "current_position_ms": 0,
        "is_paused": False,
        "server_time": 0,
        "last_heartbeat_at": 0,
    }


class ChildMusicController:
    def __init__(
        self,
        bot: Any,
        lavalink: LavalinkClient,
        state: dict[str, Any] | None = None,
        *,
        child_id: str,
    ) -> None:
        self.bot = bot
        self.lavalink = lavalink
        self.state = state if state is not None else {}
        self.child_id = str(child_id).strip()
        if not self.child_id:
            raise ValueError("child_id e obrigatorio para isolar a persistencia da filha")
        self._protocols: dict[int, LavalinkVoiceProtocol] = {}
        self._queues: dict[int, SessionQueue] = {}
        self._current_track: dict[int, QueuedTrack | None] = {}
        self._position_ms: dict[int, int] = {}
        self._paused: dict[int, bool] = {}
        self._idle_since: dict[int, float] = {}
        self._empty_queue_since: dict[int, float] = {}
        self._guild_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()
        self._lock_versions: weakref.WeakKeyDictionary[asyncio.Lock, int] = weakref.WeakKeyDictionary()
        self.MAX_CONSECUTIVE_FAILURES = 10

        self._active_guilds: set[int] = set()
        self._channel_map: dict[int, int] = {}
        self._voice_participants: dict[int, dict[int, dict[int, bool]]] = {}
        self._presence_key: tuple[str, int, bool] | None = None
        self._queue_max_size_cached: int | None = None
        self._track_max_duration_ms_cached: int | None = None
        self._empty_queue_idle_seconds_cached: int | None = None
        self._loop_mode: dict[int, str] = {}
        self._grace_until: dict[int, float] = {}
        self._reconnecting: set[int] = set()
        self._track_end_seen: dict[int, float] = {}

    def _lock(self, guild_id: int) -> asyncio.Lock:
        gid = int(guild_id)
        lock = self._guild_locks.get(gid)
        if lock is None:
            lock = asyncio.Lock()
            self._guild_locks[gid] = lock
        return lock

    @staticmethod
    def _normalize_url(url: str) -> str:
        url = url.replace("music.youtube.com", "www.youtube.com")
        from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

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

    @staticmethod
    def _playlist_identifier(url: str) -> str:
        url_lower = url.lower()
        # Spotify URLs pass through as-is (handled by spotify plugin)
        if url_lower.startswith("spotify:playlist:") or url_lower.startswith("spotify:album:"):
            return url
        if "open.spotify.com/playlist/" in url_lower or "open.spotify.com/album/" in url_lower:
            return url
        # YouTube playlists
        url = ChildMusicController._normalize_url(url)
        from urllib.parse import urlparse, parse_qs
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

    @staticmethod
    def _to_lavalink_identifier(query: str) -> str:
        query_lower = query.lower()
        if query_lower.startswith("spotify:") or query_lower.startswith("spsearch:"):
            return query
        if query.startswith("ytsearch:") or query.startswith("http://") or query.startswith("https://"):
            return ChildMusicController._normalize_url(query)
        return f"ytsearch:{query}"

    def _queue(self, guild_id: int) -> SessionQueue:
        gid = int(guild_id)
        if gid not in self._queues:
            self._queues[gid] = SessionQueue()
        return self._queues[gid]

    def _db_scope(self) -> dict[str, str]:
        return {"child_id": self.child_id}

    def has_active_session(self, guild_id: int) -> bool:
        gid = int(guild_id)
        return gid in self._active_guilds

    def active_channel_id(self, guild_id: int) -> int | None:
        return self._channel_map.get(int(guild_id))

    def current_status(self) -> str:
        if not self._active_guilds:
            return MUSIC_CHILD_IDLE
        for gid in self._active_guilds:
            if self._current_track.get(gid) is not None:
                return MUSIC_CHILD_PLAYING
        return MUSIC_CHILD_RESERVED

    def primary_guild_info(self) -> tuple[int | None, int | None]:
        if not self._active_guilds:
            return None, None
        gid = next(iter(self._active_guilds))
        ch = self._channel_map.get(gid)
        return gid, ch

    async def set_position(self, guild_id: int, position_ms: int) -> None:
        gid = int(guild_id)
        async with self._lock(gid):
            new_pos = max(0, int(position_ms))
            if new_pos <= self._position_ms.get(gid, -1):
                return
            self._position_ms[gid] = new_pos

    def _set_paused(self, guild_id: int, paused: bool) -> None:
        gid = int(guild_id)
        self._paused[gid] = bool(paused)

    def _clear_current_track(self, guild_id: int) -> None:
        self._current_track.pop(guild_id, None)
        self._position_ms.pop(guild_id, None)
        self._paused.pop(guild_id, None)

    def _sync_state(self, guild_id: int | None = None) -> None:
        if guild_id is not None and guild_id in self._active_guilds:
            current = self._current_track.get(guild_id)
            self.state["current_track_url"] = current.track_url if current else None
            self.state["current_position_ms"] = self._position_ms.get(guild_id, 0)
            self.state["is_paused"] = self._paused.get(guild_id, False)
            self.state["status"] = "busy" if current else "alive"
        elif not self._active_guilds:
            self.state["status"] = "alive"
            self.state["current_track_url"] = None
            self.state["current_position_ms"] = 0
            self.state["is_paused"] = False

    def _drop_runtime_state(self, guild_id: int, *, clear_queue: bool = True, clear_grace: bool = True) -> None:
        gid = int(guild_id)
        self._idle_since.pop(gid, None)
        self._empty_queue_since.pop(gid, None)
        self._loop_mode.pop(gid, None)
        if clear_grace:
            self._grace_until.pop(gid, None)
        self._protocols.pop(gid, None)
        self._active_guilds.discard(gid)
        self._channel_map.pop(gid, None)
        self._voice_participants.pop(gid, None)
        self._clear_current_track(gid)
        if clear_queue:
            self._queues.pop(gid, None)
        self._sync_state()

    def voice_state(self, guild_id: int) -> dict[str, Any]:
        gid = int(guild_id)
        protocol = self._protocols.get(gid)
        channel = getattr(protocol, "channel", None) if protocol is not None else None
        channel_id = getattr(channel, "id", None) or self._channel_map.get(gid)
        members = list(getattr(channel, "members", []) or [])
        humans = {int(m.id) for m in members if getattr(m, "id", None) is not None and not getattr(m, "bot", False)}
        bots = {int(m.id) for m in members if getattr(m, "id", None) is not None and getattr(m, "bot", False)}
        unknown_humans: set[int] = set()
        guild = getattr(channel, "guild", None)
        if guild is not None and channel_id is not None:
            state_humans, state_bots, state_unknown, _seen = self._voice_state_participants(guild, int(channel_id))
            humans.update(state_humans)
            bots.update(state_bots)
            unknown_humans.update(state_unknown)
        human_ids = sorted(humans | unknown_humans)
        bot_ids = sorted(bots)
        return {
            "guild_id": gid,
            "voice_channel_id": int(channel_id) if channel_id is not None else None,
            "voice_channel_name": getattr(channel, "name", None),
            "human_member_ids": human_ids,
            "human_count": len(human_ids),
            "bot_member_ids": bot_ids,
            "member_count": len(set(human_ids) | set(bot_ids)),
            "is_alone": len(human_ids) == 0,
        }

    @staticmethod
    def _compute_music_status(*, voice_connected: bool, has_current: bool, is_paused: bool) -> str:
        if has_current and not is_paused:
            return "playing"
        if has_current and is_paused:
            return "paused"
        if voice_connected and not has_current:
            return "idle"
        return "inactive"

    def guild_status(self, guild_id: int) -> dict[str, Any]:
        gid = int(guild_id)
        current = self._current_track.get(gid)
        sq = self._queue(gid)
        cur_dict = current.to_dict() if current else None
        if cur_dict is not None:
            cur_dict["status"] = "playing"
        cur_meta = current.track_meta if current else None
        cur_source_type = current.source_type if current else "single"
        cur_is_stream = False
        if cur_source_type == "live":
            cur_is_stream = True
        elif cur_meta:
            dur = cur_meta.get("length") if cur_meta.get("length") is not None else cur_meta.get("duration")
            if isinstance(dur, (int, float)) and dur <= 0:
                cur_is_stream = True
        voice_connected = gid in self._active_guilds and self._protocols.get(gid) is not None
        has_current = current is not None
        is_paused = self._paused.get(gid, False)
        has_queue_data = sq.total_count() > 0 or sq.played_count() > 0 or len(sq.up_next()) > 0 or len(sq.history()) > 0
        status = self._compute_music_status(
            voice_connected=voice_connected, has_current=has_current, is_paused=is_paused,
        )
        return {
            **self.voice_state(gid),
            "voice_connected": voice_connected,
            "has_current_track": has_current,
            "has_queue_data": has_queue_data,
            "status": status,
            "current_track_url": current.track_url if current else None,
            "current_track_meta": dict(current.track_meta) if current else None,
            "position_ms": self._position_ms.get(gid, 0),
            "is_paused": is_paused,
            "queue_length": len(sq.up_next()),
            "current_track": cur_dict,
            "current_source_type": cur_source_type,
            "current_is_stream": cur_is_stream,
            "up_next": [t.to_dict() for t in sq.up_next()],
            "history": [t.to_dict() for t in sq.history()],
            "queue_total": sq.total_count(),
            "played_count": sq.played_count(),
            "remaining_count": sq.remaining_count(),
            "current_index": sq.display_index(),
            "loop_mode": self._loop_mode.get(gid, "off"),
        }

    def active_guild_statuses(self) -> list[dict[str, Any]]:
        return [self.guild_status(gid) for gid in sorted(self._active_guilds)]

    async def sync_presence(self, *, force: bool = False) -> None:
        change_presence = getattr(self.bot, "change_presence", None)
        if not callable(change_presence):
            return
        connected = bool(self.state.get("lavalink_connected", False))
        playing = self.playing_guild_count
        key = (playing, connected)
        if not force and key == self._presence_key:
            return
        if not connected:
            status = nextcord.Status.idle
            activity = nextcord.Game(name="🔄 Reconectando...")
        elif playing:
            status = nextcord.Status.dnd
            suffix = "call" if playing == 1 else "calls"
            activity = nextcord.Game(name=f"🎵 Tocando em {playing} {suffix}")
        else:
            status = nextcord.Status.online
            activity = nextcord.Game(name="🎵 Vakynix Music")
        try:
            await change_presence(status=status, activity=activity)
            self._presence_key = key
            logger.info(f"presence atualizada: status={status} activity={activity.name if activity else None} playing={playing}")
        except Exception as exc:
            logger.warning(f"change_presence falhou: {exc}")

    async def handle_lavalink_disconnect(self) -> None:
        for gid in list(self._active_guilds):
            lock = self._lock(gid)
            lock_version = self._lock_versions.get(lock, 0)
            if gid in self._reconnecting:
                continue
            channel_id = self._channel_map.get(gid)
            async with lock:
                def reconnect_started() -> bool:
                    return gid in self._reconnecting or self._lock_versions.get(lock, 0) != lock_version

                if reconnect_started():
                    continue
                await self._destroy_lavalink_player(gid)
                if reconnect_started():
                    continue
                await self._disconnect_voice(gid)
                if reconnect_started():
                    continue
                if channel_id is not None:
                    try:
                        await clear_music_queue(gid, channel_id, child_id=self.child_id)
                    except Exception as exc:
                        logger.debug(f"db clear queue after lavalink disconnect guild={gid} falhou: {exc}")
                    if reconnect_started():
                        continue
                    try:
                        await clear_music_session(gid, channel_id, child_id=self.child_id)
                    except Exception as exc:
                        logger.debug(f"db clear session after lavalink disconnect guild={gid} falhou: {exc}")
                    if reconnect_started():
                        continue
                self._drop_runtime_state(gid)

    @property
    def active_guild_count(self) -> int:
        return len(self._active_guilds)

    @property
    def playing_guild_count(self) -> int:
        count = 0
        for gid in self._active_guilds:
            if self._current_track.get(gid) is not None or self._queue(gid).remaining_count() > 0:
                count += 1
        return count

    def _env_int(self, attr: str, env_var: str, default: int) -> int:
        cached = getattr(self, attr, None)
        if cached is not None:
            return cached
        try:
            val = int(os.getenv(env_var, str(default)))
        except (ValueError, TypeError):
            val = default
        object.__setattr__(self, attr, val)
        return val

    def _queue_max_size(self) -> int:
        return self._env_int("_queue_max_size_cached", "MUSIC_QUEUE_MAX_SIZE", 0)

    def _track_max_duration_ms(self) -> int:
        return self._env_int("_track_max_duration_ms_cached", "MUSIC_TRACK_MAX_DURATION_MS", 0)

    def _spotify_playlist_max_tracks(self) -> int:
        configured = self._env_int("_spotify_playlist_max_tracks_cached", "MUSIC_SPOTIFY_PLAYLIST_MAX_TRACKS", 500)
        return min(max(1, configured), 500)

    def _empty_queue_idle_seconds(self, fallback: int) -> int:
        cached = self._empty_queue_idle_seconds_cached
        if cached is not None:
            return cached
        raw = os.getenv("MUSIC_EMPTY_QUEUE_IDLE_SECONDS")
        if raw is None:
            val = int(fallback)
        else:
            try:
                val = int(raw)
            except (ValueError, TypeError):
                val = int(fallback)
        self._empty_queue_idle_seconds_cached = max(val, 0)
        return self._empty_queue_idle_seconds_cached

    def _voice_transition_grace_seconds(self) -> int:
        return self._env_int("_voice_transition_grace_seconds_cached", "MUSIC_VOICE_TRANSITION_GRACE_SECONDS", 30)

    def _mark_voice_transition(self, guild_id: int, seconds: int | None = None) -> None:
        ttl = self._voice_transition_grace_seconds() if seconds is None else int(seconds)
        self._grace_until[int(guild_id)] = time.monotonic() + max(ttl, 0)

    def _cache_voice_channel_members(self, guild_id: int, channel: Any) -> bool:
        channel_id = getattr(channel, "id", None)
        members = getattr(channel, "members", None)
        if channel_id is None or members is None:
            return False
        participants: dict[int, bool] = {}
        for member in members:
            member_id = getattr(member, "id", None)
            try:
                participants[int(member_id)] = bool(getattr(member, "bot", False))
            except (TypeError, ValueError):
                continue
        self._voice_participants.setdefault(int(guild_id), {})[int(channel_id)] = participants
        return True

    def _update_voice_participant(self, member: Any, before: Any, after: Any) -> None:
        member_id = getattr(member, "id", None)
        try:
            member_id = int(member_id)
        except (TypeError, ValueError):
            return
        for channel, joined in ((getattr(before, "channel", None), False), (getattr(after, "channel", None), True)):
            guild_id = getattr(getattr(channel, "guild", None), "id", None)
            channel_id = getattr(channel, "id", None)
            if guild_id is None or channel_id is None or int(guild_id) not in self._active_guilds:
                continue
            participants = self._voice_participants.setdefault(int(guild_id), {}).setdefault(int(channel_id), {})
            if joined:
                participants[member_id] = bool(getattr(member, "bot", False))
            else:
                participants.pop(member_id, None)

    def _voice_state_participants(self, guild: Any, channel_id: int) -> tuple[set[int], set[int], set[int], bool]:
        guild_id = getattr(guild, "id", None)
        try:
            participants = self._voice_participants.get(int(guild_id), {}).get(int(channel_id))
        except (TypeError, ValueError):
            participants = None
        if participants is None:
            return set(), set(), set(), False

        humans: set[int] = set()
        bots: set[int] = set()
        for member_id, is_bot in participants.items():
            if is_bot:
                bots.add(member_id)
            else:
                humans.add(member_id)

        return humans, bots, set(), True

    async def _count_real_humans(self, guild_id: int) -> int:
        ch_id = self._channel_map.get(guild_id)
        if ch_id is None:
            return 0
        try:
            ch = self.bot.get_channel(int(ch_id))
            if ch is None:
                ch = await self.bot.fetch_channel(int(ch_id))
            guild = getattr(ch, "guild", None)
            if guild is not None:
                cached = self._cache_voice_channel_members(guild_id, ch)
                humans, _bots, unknown, seen_voice_states = self._voice_state_participants(guild, int(ch_id))
                logger.debug(f"[guild={guild_id}] _count_real_humans: cached={cached} humans={humans} bots={_bots} unknown={unknown} seen={seen_voice_states} ch_id={ch_id}")
                if humans or unknown:
                    return len(humans) + len(unknown)
                if seen_voice_states:
                    return 0
            members = getattr(ch, "members", None)
            if members is None:
                return -1
            members = list(members)
            if not members:
                return -1
            return sum(1 for m in members if not getattr(m, "bot", False))
        except Exception as exc:
            logger.debug(f"[guild={guild_id}] _count_real_humans falhou: {exc}")
            return -1

    def _is_empty_player(self, guild_id: int) -> bool:
        gid = int(guild_id)
        sq = self._queue(gid)
        return (
            gid in self._active_guilds
            and gid not in self._reconnecting
            and self._current_track.get(gid) is None
            and sq.remaining_count() == 0
        )

    async def _check_empty_queue_leave(self, guild_id: int, idle_seconds: int, now: float) -> bool:
        gid = int(guild_id)
        if idle_seconds <= 0 or not self._is_empty_player(gid):
            self._empty_queue_since.pop(gid, None)
            return False
        if gid not in self._empty_queue_since:
            self._empty_queue_since[gid] = now
            logger.info(f"[guild={gid}] sem musica/fila, iniciando timer de saida")
            return False
        elapsed = now - self._empty_queue_since[gid]
        if elapsed < idle_seconds:
            return False
        logger.info(f"[guild={gid}] sem musica/fila por {int(elapsed)}s, saindo")
        try:
            await self.leave({"guild_id": gid})
        except Exception as exc:
            logger.warning(f"[guild={gid}] auto-leave sem musica falhou: {exc}")
            return False
        self._empty_queue_since.pop(gid, None)
        return True

    async def check_auto_leave(self, idle_seconds: int) -> None:
        now = asyncio.get_running_loop().time()
        empty_idle_seconds = self._empty_queue_idle_seconds(idle_seconds)
        for guild_id in list(self._active_guilds):
            if await self._check_empty_queue_leave(guild_id, empty_idle_seconds, now):
                continue
            if idle_seconds <= 0:
                continue
            humans = await self._count_real_humans(guild_id)
            if humans != 0:
                self._idle_since.pop(guild_id, None)
                continue
            if guild_id not in self._idle_since:
                logger.info(f"[guild={guild_id}] nenhum humano na call, iniciando idle timer")
                self._idle_since[guild_id] = now
            elapsed = now - self._idle_since[guild_id]
            if elapsed >= idle_seconds:
                logger.info(f"[guild={guild_id}] nenhum humano por {int(elapsed)}s, saindo")
                try:
                    await self.leave({"guild_id": guild_id})
                except Exception as exc:
                    logger.warning(f"[guild={guild_id}] auto-leave falhou: {exc}")
                self._idle_since.pop(guild_id, None)

    def setup_auto_leave(self, idle_seconds: int) -> None:
        bot = self.bot

        @bot.listen("on_voice_state_update")
        async def _voice_state_handler(member, before, after):
            self._update_voice_participant(member, before, after)
            bot_user = getattr(bot, "user", None)
            if bot_user is None:
                return
            is_bot = getattr(member, "id", None) == getattr(bot_user, "id", None)

            if is_bot and before.channel is not None and after.channel is None:
                guild_id = getattr(before.channel, "guild", None)
                gid = getattr(guild_id, "id", None) if guild_id is not None else None
                if gid is not None and gid in self._active_guilds:
                    async with self._lock(gid):
                        if gid in self._reconnecting:
                            logger.debug(f"[guild={gid}] on_voice_state_update ignorado (reconnect em andamento)")
                            return
                        now = time.monotonic()
                        until = self._grace_until.get(gid, 0)
                        if now < until:
                            logger.debug(f"[guild={gid}] on_voice_state_update ignorado (grace period)")
                            return
                        logger.info(f"bot removido do voice na guild {gid}; limpando sessao")
                        ch_id = self._channel_map.get(gid)
                        self._drop_runtime_state(gid)
                        if ch_id:
                            try:
                                await clear_music_queue(gid, ch_id, child_id=self.child_id)
                            except Exception:
                                pass
                            try:
                                await clear_music_session(gid, ch_id, child_id=self.child_id)
                            except Exception:
                                pass
                return

            if is_bot:
                joined_channel = after.channel
                if joined_channel is not None:
                    gid = getattr(getattr(joined_channel, "guild", None), "id", None)
                    new_channel_id = getattr(joined_channel, "id", None)
                    old_channel = before.channel
                    old_channel_id = getattr(old_channel, "id", None) if old_channel is not None else None
                    if gid is not None and new_channel_id is not None and gid in self._active_guilds:
                        await self._refresh_bot_voice_channel(
                            int(gid),
                            joined_channel,
                            old_channel_id=int(old_channel_id) if old_channel_id is not None else None,
                        )
                return

            left_channel = before.channel
            joined_channel = after.channel

            if left_channel is not None and joined_channel is None:
                gid = getattr(getattr(left_channel, "guild", None), "id", None)
            elif left_channel is not None and joined_channel is not None:
                gid = getattr(getattr(joined_channel, "guild", None), "id", None)
            elif joined_channel is not None:
                gid = getattr(getattr(joined_channel, "guild", None), "id", None)
            else:
                return

            if gid is None or gid not in self._active_guilds:
                return

            if joined_channel is not None:
                bot_ch_id = self._channel_map.get(gid)
                joined_id = getattr(joined_channel, "id", None)
                if bot_ch_id is not None and joined_id is not None and int(joined_id) == int(bot_ch_id):
                    if not getattr(member, "bot", False):
                        self._idle_since.pop(gid, None)
            elif left_channel is not None:
                bot_ch_id = self._channel_map.get(gid)
                left_id = getattr(left_channel, "id", None)
                if bot_ch_id is not None and left_id is not None and int(left_id) == int(bot_ch_id):
                    if not getattr(member, "bot", False):
                        if gid not in self._idle_since:
                            self._idle_since[gid] = time.monotonic()
                            logger.info(f"[guild={gid}] humano saiu da call, iniciando idle timer")

    async def _refresh_bot_voice_channel(
        self,
        guild_id: int,
        channel: Any,
        *,
        old_channel_id: int | None,
    ) -> None:
        new_channel_id = int(getattr(channel, "id"))
        old_channel_id = old_channel_id if old_channel_id is not None else self._channel_map.get(guild_id)
        if old_channel_id == new_channel_id:
            return
        self._channel_map[guild_id] = new_channel_id
        protocol = self._protocols.get(guild_id)
        if protocol is not None:
            protocol.channel = channel
            protocol.channel_id = new_channel_id
            protocol.guild_id = guild_id
            if protocol.session_id and protocol.token and protocol.endpoint:
                await self.update_voice(
                    guild_id,
                    channel_id=new_channel_id,
                    token=protocol.token,
                    endpoint=protocol.endpoint,
                    session_id=protocol.session_id,
                )
                protocol._voice_ready.set()
        if old_channel_id is not None:
            try:
                await move_music_session_channel(
                    guild_id,
                    old_channel_id,
                    new_channel_id,
                    child_id=self.child_id,
                )
            except Exception as exc:
                logger.debug(f"db move session channel guild={guild_id} falhou: {exc}")
        self._idle_since.pop(guild_id, None)
        self._empty_queue_since.pop(guild_id, None)

    async def clear_orphaned_sessions_for_child(self, child_id: str) -> int:
        sessions = await list_music_sessions_for_child(child_id)
        cleared = 0
        for session in sessions:
            guild_id = int(session["guild_id"])
            channel_id = int(session["channel_id"])
            self._drop_runtime_state(guild_id)
            try:
                await mark_music_queue_orphaned(
                    guild_id,
                    channel_id,
                    child_id=child_id,
                )
            except Exception as exc:
                logger.debug(f"marcar queue orfa falhou guild={guild_id} channel={channel_id}: {exc}")
            else:
                try:
                    await clear_music_session(
                        guild_id,
                        channel_id,
                        child_id=child_id,
                    )
                    cleared += 1
                    logger.info(f"sessao antiga limpa no startup: guild={guild_id} channel={channel_id}")
                except Exception as exc:
                    logger.debug(f"limpeza de sessao antiga falhou guild={guild_id} channel={channel_id}: {exc}")
        return cleared

    async def _try_restore_session_queue(self, guild_id: int, channel_id: int) -> SessionQueue | None:
        try:
            records = await get_music_queue(guild_id, channel_id, status_filter=None)
        except Exception as exc:
            logger.debug(f"db load session queue guild={guild_id} channel={channel_id} falhou: {exc}")
            return None
        if not records:
            return None
        for r in records:
            meta = r.get("track_meta")
            if isinstance(meta, dict):
                meta.pop("__orphaned_at", None)
        non_removed = [r for r in records if r.get("status") not in ("removed",)]
        if not non_removed:
            return None
        sq, demoted = SessionQueue.from_records_demote_playing(non_removed)
        if demoted is not None:
            logger.info(f"db restore guild={guild_id}: faixa playing antiga '{demoted.track_url}' rebaixada para queued")
        try:
            session = await get_music_session(guild_id, channel_id)
            if session and session.get("loop_mode"):
                self._loop_mode[guild_id] = session["loop_mode"]
        except Exception as exc:
            logger.debug(f"db restore loop_mode guild={guild_id} falhou: {exc}")
        logger.info(f"db restore guild={guild_id} channel={channel_id}: {sq.total_count()} faixas, {sq.played_count()} tocadas, {sq.remaining_count()} restantes")
        return sq

    async def _owns_persisted_session(self, guild_id: int, channel_id: int) -> bool:
        try:
            session = await get_music_session(guild_id, channel_id)
        except Exception as exc:
            logger.debug(f"db ownership check guild={guild_id} channel={channel_id} falhou: {exc}")
            return False
        return bool(session and session.get("child_id") == self.child_id)

    def register_protocol(self, guild_id: int, protocol: Any) -> None:
        gid = int(guild_id)
        self._protocols[gid] = protocol
        self._active_guilds.add(gid)
        self._channel_map[gid] = getattr(protocol, "channel_id", 0)

    def bind_guild(self, guild_id: int, channel_id: int) -> None:
        gid = int(guild_id)
        self._active_guilds.add(gid)
        self._channel_map[gid] = int(channel_id)

    def unregister_protocol(self, guild_id: int) -> None:
        self._drop_runtime_state(guild_id, clear_grace=False)

    async def update_voice(
        self,
        guild_id: int,
        *,
        channel_id: int,
        token: str,
        endpoint: str,
        session_id: str,
    ) -> None:
        await self.lavalink.update_voice(
            guild_id,
            channel_id=channel_id,
            token=token,
            endpoint=endpoint,
            session_id=session_id,
        )

    async def _channel(self, channel_id: int) -> Any:
        channel = None
        if hasattr(self.bot, "get_channel"):
            channel = self.bot.get_channel(int(channel_id))
        if channel is None and hasattr(self.bot, "fetch_channel"):
            channel = await self.bot.fetch_channel(int(channel_id))
        if channel is None:
            raise ChildMusicError(f"canal de voz {channel_id} nao encontrado")
        if not hasattr(channel, "connect"):
            raise ChildMusicError(f"canal {channel_id} nao e conectavel por voz")
        return channel

    async def ensure_voice(self, guild_id: int, channel_id: int) -> Any:
        gid = int(guild_id)
        existing = self._protocols.get(gid)
        if existing is not None:
            return existing
        # nextcord can keep a voice client after our protocol mapping was lost.
        # Clear that stale connection before trying to connect again.
        await self._disconnect_voice(gid)
        self._protocols.pop(gid, None)
        channel = await self._channel(channel_id)

        def factory(client, voice_channel):
            return LavalinkVoiceProtocol(client, voice_channel, self)

        try:
            protocol = await channel.connect(cls=factory)
        except nextcord.errors.ClientException as exc:
            if "already connected" not in str(exc).lower():
                raise
            logger.warning(f"[guild={gid}] voice_client stale detectado; desconectando e tentando novamente")
            await self._disconnect_voice(gid)
            self._protocols.pop(gid, None)
            protocol = await channel.connect(cls=factory)
        if protocol is not None:
            self.register_protocol(guild_id, protocol)
            await protocol.wait_voice_ready()
            await self.sync_presence()
        return protocol

    async def _db_update_track(self, guild_id: int, channel_id: int | None = None) -> None:
        ch = channel_id or self._channel_map.get(guild_id)
        if ch is None:
            return
        current = self._current_track.get(guild_id)
        url = current.track_url if current else None
        pos = self._position_ms.get(guild_id, 0)
        paused = self._paused.get(guild_id, False)
        loop_mode = self._loop_mode.get(guild_id, "off")
        try:
            await update_music_track(guild_id, ch, url, pos, paused, loop_mode=loop_mode, **self._db_scope())
        except Exception as exc:
            logger.debug(f"db update_track guild={guild_id} falhou: {exc}")

    def _queue_snapshot_tracks(self, guild_id: int) -> list[dict[str, Any]]:
        sq = self._queue(guild_id)
        current = self._current_track.get(guild_id)
        tracks: list[dict[str, Any]] = []
        seen_current = False
        for track in sq.all_tracks():
            if track.status == "removed":
                continue
            if current is not None and track is current:
                track.status = "playing"
                seen_current = True
            tracks.append(track.to_dict())
        if current is not None and not seen_current:
            current.status = "playing"
            tracks.insert(0, current.to_dict())
        return tracks

    async def _db_sync_queue(self, guild_id: int, channel_id: int | None = None) -> None:
        ch = channel_id or self._channel_map.get(guild_id)
        if ch is None:
            return
        try:
            await sync_music_queue_snapshot(
                guild_id,
                ch,
                self._queue_snapshot_tracks(guild_id),
                child_id=self.child_id,
            )
        except Exception as exc:
            logger.debug(f"db sync queue guild={guild_id} channel={ch} falhou: {exc}")

    async def _stop_lavalink_track(self, guild_id: int) -> None:
        try:
            await self.lavalink.stop(guild_id)
        except Exception as exc:
            logger.debug(f"lavalink stop guild={guild_id} falhou: {exc}")

    async def _destroy_lavalink_player(self, guild_id: int) -> None:
        destroy = getattr(self.lavalink, "destroy_player", None)
        try:
            if callable(destroy):
                await destroy(guild_id)
            else:
                await self.lavalink.stop(guild_id)
        except Exception as exc:
            logger.debug(f"lavalink destroy guild={guild_id} falhou: {exc}")

    async def _disconnect_voice(self, guild_id: int) -> None:
        gid = int(guild_id)
        protocol = self._protocols.get(gid)
        if protocol is not None:
            try:
                await protocol.disconnect(force=True)
                return
            except Exception as exc:
                logger.debug(f"discord voice disconnect guild={gid} falhou: {exc}")
        for voice_client in list(getattr(self.bot, "voice_clients", []) or []):
            vc_guild = getattr(voice_client, "guild", None)
            if getattr(vc_guild, "id", None) != gid:
                continue
            disconnect = getattr(voice_client, "disconnect", None)
            if callable(disconnect):
                try:
                    await disconnect(force=True)
                except Exception as exc:
                    logger.debug(f"discord voice_client disconnect guild={gid} falhou: {exc}")

    async def _clear_persisted_session(self, guild_id: int, channel_id: int | None, *, update_track: bool = False) -> None:
        if channel_id is None:
            return
        try:
            await clear_music_queue(guild_id, channel_id, child_id=self.child_id)
        except Exception as exc:
            logger.debug(f"db clear queue guild={guild_id} channel={channel_id} falhou: {exc}")
        if update_track:
            try:
                await update_music_track(guild_id, channel_id, None, 0, False, **self._db_scope())
            except Exception as exc:
                logger.debug(f"db update track guild={guild_id} channel={channel_id} falhou: {exc}")
        try:
            await clear_music_session(guild_id, channel_id, child_id=self.child_id)
        except Exception as exc:
            logger.debug(f"db clear session guild={guild_id} channel={channel_id} falhou: {exc}")

    async def _resolve_meta(self, identifier: str, fallback_meta: dict[str, Any]) -> dict[str, Any]:
        try:
            track = await self.lavalink.first_track(identifier)
            if track and track.info:
                info = dict(track.info)
                if info.get("artworkUrl"):
                    info["thumbnail"] = info["artworkUrl"]
                return info
        except Exception:
            pass
        return dict(fallback_meta) if fallback_meta else {}

    async def _resolve_and_play(
        self,
        guild_id: int,
        queued: QueuedTrack,
        *,
        position_ms: int = 0,
        sync_queue: bool = True,
    ) -> dict[str, Any]:
        playlist_failed = False

        if queued.is_playlist and queued.lavalink_track is None:
            playlist_result = await self._try_expand_playlist(guild_id, queued)
            if playlist_result is not None:
                return playlist_result
            logger.warning(f"[guild={guild_id}] playlist expansion falhou para {queued.track_url}, tratando como single track")
            playlist_failed = True

        if queued.lavalink_track is not None:
            try:
                player = await self.lavalink.play(guild_id, queued.lavalink_track.encoded, position_ms=position_ms, volume=100)
                self._empty_queue_since.pop(guild_id, None)
                self._current_track[guild_id] = queued
                queued.status = "playing"
                self._queue(guild_id).set_playing(queued)
                self._active_guilds.add(guild_id)
                self._position_ms[guild_id] = position_ms
                self._paused[guild_id] = False
                self._sync_state(guild_id)
                await self.sync_presence()
                await self._db_update_track(guild_id)
                resolved_meta = dict(queued.lavalink_track.info) if queued.lavalink_track.info else dict(queued.track_meta)
                if queued.lavalink_track.info and queued.lavalink_track.info.get("artworkUrl"):
                    resolved_meta["thumbnail"] = queued.lavalink_track.info["artworkUrl"]
                queued.track_meta.update(resolved_meta)
                if sync_queue:
                    await self._db_sync_queue(guild_id)
                result = {"ok": True, "track": resolved_meta, "player": player}
                if playlist_failed:
                    result["playlist_warning"] = "A playlist nao pode ser carregada. Apenas a primeira faixa esta tocando."
                return result
            except LavalinkError as exc:
                logger.warning(f"[guild={guild_id}] fast path falhou para {queued.track_url}: {exc}; re-resolvendo via URL")

        identifier = self._to_lavalink_identifier(queued.track_url)
        try:
            track = await self.lavalink.first_track(identifier)
        except LavalinkError as exc:
            raise ChildMusicError(str(exc)) from exc
        if track is None:
            raise ChildMusicError("Lavalink nao encontrou faixa")
        if track.info:
            queued.track_meta.update(track.info)
            if track.info.get("artworkUrl"):
                queued.track_meta["thumbnail"] = track.info["artworkUrl"]
        queued.lavalink_track = track
        queued.source_type = detect_source_type(
            query=queued.track_url,
            load_type="track",
            is_stream=bool(track.info.get("isStream")),
        ) if queued.source_type in ("single", "search") else queued.source_type
        player = await self.lavalink.play(guild_id, track.encoded, position_ms=position_ms, volume=100)
        self._empty_queue_since.pop(guild_id, None)
        self._current_track[guild_id] = queued
        queued.status = "playing"
        self._queue(guild_id).set_playing(queued)
        self._active_guilds.add(guild_id)
        self._position_ms[guild_id] = position_ms
        self._paused[guild_id] = False
        self._sync_state(guild_id)
        await self.sync_presence()
        await self._db_update_track(guild_id)
        if sync_queue:
            await self._db_sync_queue(guild_id)
        result = {"ok": True, "track": track.info, "player": player}
        if playlist_failed:
            result["playlist_warning"] = "A playlist nao pode ser carregada. Apenas a primeira faixa esta tocando."
        return result

    async def _try_expand_playlist(
        self,
        guild_id: int,
        queued: QueuedTrack,
        *,
        data: dict[str, Any] | None = None,
        load_type: str | None = None,
    ) -> dict[str, Any] | None:
        identifier = self._playlist_identifier(queued.track_url)
        result = await self.lavalink.load_playlist(identifier, data=data, load_type=load_type)
        if result is None:
            logger.info(f"[guild={guild_id}] _try_expand_playlist: URL marcada como playlist mas load_playlist retornou None, fallback para single track")
            return None
        playlist_name, tracks = result
        if not tracks:
            logger.info(f"[guild={guild_id}] _try_expand_playlist: playlist vazia, fallback para single track")
            return None
        logger.info(f"[guild={guild_id}] _try_expand_playlist: expandiu playlist '{playlist_name}' com {len(tracks)} faixas")

        def _make_queued(t: LavalinkTrack) -> QueuedTrack:
            meta = dict(t.info)
            if t.info.get("artworkUrl"):
                meta["thumbnail"] = t.info["artworkUrl"]
            uri = self._normalize_url(t.info.get("uri") or queued.track_url)
            item_src = detect_source_type(query=uri, load_type="playlist", is_stream=t.info.get("isStream") or False)
            return QueuedTrack(track_url=uri, track_meta=meta, added_by=queued.added_by, lavalink_track=t, source_type=item_src)

        max_size = self._queue_max_size()
        current_up_next = len(self._queue(guild_id).up_next())
        total = len(tracks)
        remaining = max(0, max_size - current_up_next) if max_size > 0 else total - 1
        if max_size > 0 and len(tracks) > remaining + 1:
            tracks = tracks[:remaining + 1]

        first_qt = _make_queued(tracks[0])
        player = await self.lavalink.play(guild_id, first_qt.lavalink_track.encoded, position_ms=0, volume=100)
        self._empty_queue_since.pop(guild_id, None)
        self._current_track[guild_id] = first_qt
        first_qt.status = "playing"
        self._queue(guild_id).set_playing(first_qt)
        self._active_guilds.add(guild_id)
        self._position_ms[guild_id] = 0
        self._paused[guild_id] = False
        self._sync_state(guild_id)
        await self.sync_presence()
        await self._db_update_track(guild_id)

        enqueue_tracks = tracks[1:1 + remaining] if remaining > 0 or max_size <= 0 else tracks[1:]
        for t in enqueue_tracks:
            qt = _make_queued(t)
            self._queue(guild_id).append(qt)
            self._empty_queue_since.pop(guild_id, None)
        await self._db_sync_queue(guild_id)

        return {
            "ok": True,
            "track": first_qt.track_meta,
            "player": player,
            "queued": False,
            "playlist": {"name": playlist_name, "total": total, "added": len(enqueue_tracks), "skipped": total - 1 - len(enqueue_tracks) if max_size > 0 else 0},
        }

    async def _check_track_duration(self, identifier: str) -> LavalinkTrack | None:
        max_ms = self._track_max_duration_ms()
        if max_ms <= 0:
            return None
        try:
            track = await self.lavalink.first_track(identifier)
            if track is None:
                return None
            if track.info.get("isStream"):
                return track
            length = track.info.get("length") or 0
            if not isinstance(length, (int, float)) or int(length) <= 0:
                return track
            if int(length) > max_ms:
                raise ChildMusicError(f"faixa excede duracao maxima de {max_ms // 60000} minutos")
            return track
        except LavalinkError:
            return None

    @staticmethod
    def _is_playlist_url(url: str) -> bool:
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
        return bool(re.search(r'[?&]list=([^&]+)', lower))

    async def _load_playlist_attempt(self, identifier: str) -> tuple[str | None, list[LavalinkTrack], str | None, Any]:
        load_type, data = await self.lavalink.load_tracks_with_type(identifier)
        result = await self.lavalink.load_playlist(identifier, data=data, load_type=load_type)
        if result is not None:
            playlist_name, tracks = result
            if tracks:
                return (playlist_name, tracks, load_type, data)
        return (None, [], load_type, data)

    async def _try_load_playlist_tracks(self, identifier: str) -> tuple[str, list[LavalinkTrack]] | None:
        playlist_name, tracks, _load_type, _data = await self._load_playlist_attempt(identifier)
        if playlist_name is not None and tracks:
            return (playlist_name, tracks)
        return None

    def _track_from_loaded(self, load_type: str | None, data: Any) -> LavalinkTrack | None:
        if load_type == "empty":
            return None
        if load_type == "error":
            raise ChildMusicError(str((data or {}).get("message") or "loadtracks error"))
        if load_type == "track" and isinstance(data, dict):
            return LavalinkTrack.from_payload(data)
        if load_type == "search" and isinstance(data, list) and data:
            return LavalinkTrack.from_payload(data[0])
        return None

    def _make_queued_from_lavalink(self, t: LavalinkTrack, user_id: int, fallback_url: str) -> QueuedTrack:
        meta = dict(t.info)
        if t.info.get("artworkUrl"):
            meta["thumbnail"] = t.info["artworkUrl"]
        uri = self._normalize_url(t.info.get("uri") or fallback_url)
        item_src = detect_source_type(query=uri, load_type="playlist", is_stream=t.info.get("isStream") or False)
        return QueuedTrack(track_url=uri, track_meta=meta, added_by=user_id, lavalink_track=t, source_type=item_src)

    async def _enqueue_playlist_tracks(self, guild_id: int, channel_id: int | None, tracks: list[LavalinkTrack], user_id: int, track_url: str, playlist_name: str) -> dict[str, Any]:
        sq = self._queue(guild_id)
        max_size = self._queue_max_size()
        current_up_next = len(sq.up_next())
        total = len(tracks)
        remaining = max(0, max_size - current_up_next) if max_size > 0 else total
        enqueue_tracks = tracks[:remaining] if max_size > 0 else tracks
        max_ms = self._track_max_duration_ms()
        duration_skipped = 0
        for t in enqueue_tracks:
            if max_ms > 0 and not t.info.get("isStream"):
                length = t.info.get("length") or 0
                if isinstance(length, (int, float)) and int(length) > max_ms:
                    duration_skipped += 1
                    continue
            qt = self._make_queued_from_lavalink(t, user_id, track_url)
            sq.append(qt)
            self._empty_queue_since.pop(guild_id, None)
        skipped_count = total - len(enqueue_tracks) + duration_skipped if max_size > 0 else duration_skipped
        await self._db_sync_queue(guild_id, channel_id)
        pos = len(sq.up_next()) - len(enqueue_tracks) + duration_skipped + 1
        first_meta = dict(tracks[0].info)
        if tracks[0].info.get("artworkUrl"):
            first_meta["thumbnail"] = tracks[0].info["artworkUrl"]
        return {
            "ok": True,
            "queued": True,
            "position": pos,
            "track_url": track_url,
            "track": first_meta,
            "playlist": {"name": playlist_name, "total": total, "added": len(enqueue_tracks), "skipped": skipped_count},
        }

    async def play(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        channel_id = int(payload["channel_id"])
        track_url = self._normalize_url(str(payload.get("track_url") or ""))
        user_id = int(payload.get("user_id") or 0)
        if not track_url:
            raise ChildMusicError("payload sem track_url")
        track_meta = payload.get("track_meta") or {}
        async with self._lock(guild_id):
            if self._is_playlist_url(track_url):
                return await self._play_playlist(guild_id, channel_id, track_url, track_meta, user_id)
            sq = self._queue(guild_id)
            if not sq._tracks:
                restored = await self._try_restore_session_queue(guild_id, channel_id)
                if restored is not None:
                    self._queues[guild_id] = restored
                    sq = restored
            max_size = self._queue_max_size()
            if max_size > 0 and len(sq.up_next()) >= max_size:
                raise ChildMusicError(f"fila cheia (max {max_size} faixas)")
            if self._current_track.get(guild_id) is not None or sq.remaining_count() > 0:
                src_type = detect_source_type(query=track_url)
                qt = QueuedTrack(track_url=track_url, track_meta=track_meta, added_by=user_id, source_type=src_type)
                sq.append(qt)
                self._empty_queue_since.pop(guild_id, None)
                pos = len(sq.up_next())
                identifier = self._to_lavalink_identifier(track_url)
                meta_out = await self._resolve_meta(identifier, track_meta)
                qt.track_meta.update(meta_out)
                if meta_out.get("artworkUrl"):
                    qt.track_meta["thumbnail"] = meta_out["artworkUrl"]
                await self._db_sync_queue(guild_id, channel_id)
                return {"ok": True, "queued": True, "position": pos, "track_url": track_url, "track": meta_out}
            identifier = self._to_lavalink_identifier(track_url)
            resolved_track = await self._check_track_duration(identifier)
            src_type = detect_source_type(query=track_url)
            if resolved_track is not None:
                qt = QueuedTrack(track_url=track_url, track_meta=track_meta, added_by=user_id, lavalink_track=resolved_track, source_type=src_type)
            else:
                qt = QueuedTrack(track_url=track_url, track_meta=track_meta, added_by=user_id, source_type=src_type)
            await self.ensure_voice(guild_id, channel_id)
            result = await self._resolve_and_play(guild_id, qt)
            result["queued"] = False
            return result

    async def _play_playlist(self, guild_id: int, channel_id: int, track_url: str, track_meta: dict, user_id: int) -> dict[str, Any]:
        identifier = self._playlist_identifier(track_url)
        logger.info(f"[guild={guild_id}] _play_playlist: identifier={identifier!r}")
        sq = self._queue(guild_id)
        playlist_name, tracks, load_type, data = await self._load_playlist_attempt(identifier)
        if playlist_name is not None and tracks:
            logger.info(f"[guild={guild_id}] load_playlist OK: name={playlist_name!r} tracks={len(tracks)}")
            if self._current_track.get(guild_id) is None and not sq.up_next():
                await self.ensure_voice(guild_id, channel_id)
                first_qt = self._make_queued_from_lavalink(tracks[0], user_id, track_url)
                play_result = await self._resolve_and_play(guild_id, first_qt)
                max_size = self._queue_max_size()
                remaining = max(0, max_size - len(sq.up_next())) if max_size > 0 else len(tracks) - 1
                enqueue_tracks = tracks[1:1 + remaining] if max_size > 0 else tracks[1:]
                ch = self._channel_map.get(guild_id, channel_id)
                added_count = 0
                for t in enqueue_tracks:
                    qt = self._make_queued_from_lavalink(t, user_id, track_url)
                    sq.append(qt)
                    self._empty_queue_since.pop(guild_id, None)
                    added_count += 1
                await self._db_sync_queue(guild_id, ch)
                total = len(tracks)
                play_result["playlist"] = {"name": playlist_name, "total": total, "added": added_count, "skipped": total - 1 - added_count if max_size > 0 else 0}
                play_result["queued"] = False
                return play_result
            return await self._enqueue_playlist_tracks(guild_id, channel_id, tracks, user_id, track_url, playlist_name)
        logger.warning(f"[guild={guild_id}] playlist nao expandida para {track_url!r}, fallback para resultado ja resolvido")
        fallback_track = self._track_from_loaded(load_type, data)
        if fallback_track is None:
            raise ChildMusicError("Lavalink nao encontrou faixa")
        src_type = detect_source_type(query=track_url, load_type=load_type, is_stream=bool(fallback_track.info.get("isStream")))
        if self._current_track.get(guild_id) is not None or sq.remaining_count() > 0:
            qt = QueuedTrack(track_url=track_url, track_meta=track_meta, added_by=user_id, lavalink_track=fallback_track, is_playlist=True, source_type=src_type)
            sq.append(qt)
            self._empty_queue_since.pop(guild_id, None)
            if fallback_track.info:
                qt.track_meta.update(fallback_track.info)
                if fallback_track.info.get("artworkUrl"):
                    qt.track_meta["thumbnail"] = fallback_track.info["artworkUrl"]
            await self._db_sync_queue(guild_id, channel_id)
            return {"ok": True, "queued": True, "position": len(sq.up_next()), "track_url": track_url, "track": qt.track_meta, "playlist_pending": True, "playlist_warning": "A playlist nao pode ser carregada. Apenas a primeira faixa sera reproduzida."}
        qt = QueuedTrack(track_url=track_url, track_meta=track_meta, added_by=user_id, lavalink_track=fallback_track, is_playlist=True, source_type=src_type)
        await self.ensure_voice(guild_id, channel_id)
        result = await self._resolve_and_play(guild_id, qt)
        result["playlist_pending"] = True
        result.setdefault("playlist_warning", "A playlist nao pode ser carregada. Apenas a primeira faixa esta tocando.")
        return result

    async def queue_add(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        channel_id = int(payload.get("channel_id") or 0)
        track_url = self._normalize_url(str(payload.get("track_url") or ""))
        user_id = int(payload.get("user_id") or 0)
        if not track_url:
            raise ChildMusicError("payload sem track_url")
        track_meta = payload.get("track_meta") or {}
        async with self._lock(guild_id):
            sq = self._queue(guild_id)
            if not sq._tracks and channel_id:
                restored = await self._try_restore_session_queue(guild_id, channel_id)
                if restored is not None:
                    self._queues[guild_id] = restored
                    sq = restored
            max_size = self._queue_max_size()
            if max_size > 0 and len(sq.up_next()) >= max_size:
                raise ChildMusicError(f"fila cheia (max {max_size} faixas)")
            if self._is_playlist_url(track_url):
                identifier = self._playlist_identifier(track_url)
                loaded = await self._try_load_playlist_tracks(identifier)
                if loaded is not None:
                    playlist_name, tracks = loaded
                    return await self._enqueue_playlist_tracks(guild_id, channel_id, tracks, user_id, track_url, playlist_name)
                src_type = detect_source_type(query=track_url, load_type="playlist")
                qt = QueuedTrack(track_url=track_url, track_meta=track_meta, added_by=user_id, is_playlist=True, source_type=src_type)
                sq.append(qt)
                self._empty_queue_since.pop(guild_id, None)
                await self._db_sync_queue(guild_id, channel_id)
                return {"ok": True, "queued": True, "position": len(sq.up_next()), "track_url": track_url, "track": track_meta, "playlist_pending": True}
            src_type = detect_source_type(query=track_url)
            qt = QueuedTrack(track_url=track_url, track_meta=track_meta, added_by=user_id, source_type=src_type)
            sq.append(qt)
            self._empty_queue_since.pop(guild_id, None)
            identifier = self._to_lavalink_identifier(track_url)
            meta_out = await self._resolve_meta(identifier, track_meta)
            qt.track_meta.update(meta_out)
            if meta_out.get("artworkUrl"):
                qt.track_meta["thumbnail"] = meta_out["artworkUrl"]
            await self._db_sync_queue(guild_id, channel_id)
            return {"ok": True, "queued": True, "position": len(sq.up_next()), "track_url": track_url, "track": meta_out}

    async def playlist_add(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        channel_id = int(payload["channel_id"])
        user_id = int(payload.get("user_id") or 0)
        playlist_name = str(payload.get("playlist_name") or "Playlist do Spotify")
        raw_tracks = payload.get("tracks")
        max_tracks = self._spotify_playlist_max_tracks()
        if not isinstance(raw_tracks, list) or not raw_tracks:
            raise ChildMusicError("playlist sem faixas")
        if max_tracks <= 0 or len(raw_tracks) > max_tracks:
            raise ChildMusicError(f"playlist excede o limite de {max_tracks} faixas")

        tracks: list[QueuedTrack] = []
        duration_skipped = 0
        max_duration = self._track_max_duration_ms()
        for item in raw_tracks:
            if not isinstance(item, dict):
                raise ChildMusicError("faixa da playlist invalida")
            track_url = self._normalize_url(str(item.get("track_url") or "").strip())
            track_meta = item.get("track_meta") or {}
            if not track_url or not isinstance(track_meta, dict):
                raise ChildMusicError("faixa da playlist invalida")
            duration = track_meta.get("duration_ms")
            if (
                max_duration > 0
                and isinstance(duration, (int, float))
                and int(duration) > max_duration
            ):
                duration_skipped += 1
                continue
            tracks.append(
                QueuedTrack(
                    track_url=track_url,
                    track_meta=dict(track_meta),
                    added_by=user_id,
                    source_type=detect_source_type(query=track_url),
                )
            )
        if not tracks:
            raise ChildMusicError("nenhuma faixa da playlist atende aos limites configurados")

        async with self._lock(guild_id):
            sq = self._queue(guild_id)
            if not sq._tracks:
                restored = await self._try_restore_session_queue(guild_id, channel_id)
                if restored is not None:
                    self._queues[guild_id] = restored
                    sq = restored

            has_pending = self._current_track.get(guild_id) is not None or sq.remaining_count() > 0
            max_size = self._queue_max_size()
            available = max(0, max_size - len(sq.up_next())) if max_size > 0 else len(tracks)
            allowed = tracks[:available] if has_pending and max_size > 0 else tracks
            if not has_pending and max_size > 0:
                allowed = tracks[: available + 1]
            queue_skipped = len(tracks) - len(allowed)
            if not allowed:
                raise ChildMusicError(f"fila cheia (max {max_size} faixas)")

            if has_pending:
                position = len(sq.up_next()) + 1
                sq.extend(allowed)
                self._empty_queue_since.pop(guild_id, None)
                await self._db_sync_queue(guild_id, channel_id)
                return {
                    "ok": True,
                    "queued": True,
                    "position": position,
                    "track_url": allowed[0].track_url,
                    "track": allowed[0].track_meta,
                    "playlist": {
                        "name": playlist_name,
                        "total": len(raw_tracks),
                        "added": len(allowed),
                        "skipped": duration_skipped + queue_skipped,
                    },
                }

            first, *remaining = allowed
            first.lavalink_track = await self._check_track_duration(
                self._to_lavalink_identifier(first.track_url)
            )
            await self.ensure_voice(guild_id, channel_id)
            result = await self._resolve_and_play(guild_id, first, sync_queue=False)
            if remaining:
                sq.extend(remaining)
            self._empty_queue_since.pop(guild_id, None)
            await self._db_sync_queue(guild_id, channel_id)
            result.update(
                {
                    "queued": False,
                    "playlist": {
                        "name": playlist_name,
                        "total": len(raw_tracks),
                        "added": len(remaining),
                        "skipped": duration_skipped + queue_skipped,
                    },
                }
            )
            return result

    async def get_queue(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        sq = self._queue(guild_id)
        status_filter = str(payload.get("status", "queued")).lower()
        if status_filter == "all":
            items = [t.to_dict() for t in sq.all_tracks()]
        elif status_filter == "history":
            items = [t.to_dict() for t in sq.history()]
        else:
            items = [t.to_dict() for t in sq.up_next()]
        current = self._current_track.get(guild_id)
        result: dict[str, Any] = {"ok": True, "queue": items, "length": len(items)}
        if current:
            cur_dict = current.to_dict()
            cur_dict["status"] = "playing"
            result["current"] = cur_dict
        result["up_next"] = [t.to_dict() for t in sq.up_next()]
        result["history"] = [t.to_dict() for t in sq.history()]
        result["queue_total"] = sq.total_count()
        result["played_count"] = sq.played_count()
        result["remaining_count"] = sq.remaining_count()
        result["current_index"] = sq.display_index()
        return result

    async def on_track_end(self, guild_id: int, reason: str = "finished") -> None:
        """
        Handler unico para termino de track — regular e live stream.

        Live streams (source_type=\"live\", isStream=True) usam o mesmo handler
        que tracks regulares. Nao ha diferenciacao: dedup (<100ms), loop_mode,
        auto-advance e idle timer aplicam-se identicamente.

        Em live streams, \"finished\" pode indicar fim real da transmissao ou
        desconexao temporaria — o handler nao distingue os casos.

        Para diagnostico de live: verificar current_is_stream no guild_status,
        source_type no track_meta e logs de on_track_end/on_track_problem.
        """
        if reason not in ("loadFailed", "cleanup"):
            now = asyncio.get_running_loop().time()
            last = self._track_end_seen.get(guild_id, 0.0)
            if now - last < 0.1:
                logger.debug(f"[guild={guild_id}] on_track_end ignorado (duplicado, {now - last:.3f}s)")
                return
            self._track_end_seen[guild_id] = now
            if len(self._track_end_seen) > 200:
                self._track_end_seen = {k: v for k, v in self._track_end_seen.items() if now - v < 60}
        # NOTE: bloco dedup acima NAO pode conter await — deve ser atomico
        current_reason = reason
        consecutive_failures = 0
        async with self._lock(guild_id):
            while True:
                if guild_id in self._reconnecting:
                    logger.debug(f"[guild={guild_id}] on_track_end ignorado (reconnect em andamento)")
                    return
                if current_reason == "replaced":
                    return
                if current_reason in ("loadFailed", "cleanup"):
                    current = self._current_track.get(guild_id)
                    logger.warning(f"[guild={guild_id}] on_track_end: current_reason={current_reason} track={current.track_url if current else None}")

                loop_mode = self._loop_mode.get(guild_id, "off")
                sq = self._queue(guild_id)

                if loop_mode == "track" and current_reason == "finished":
                    cur = self._current_track.get(guild_id)
                    if cur is not None:
                        self._position_ms[guild_id] = 0
                        self._paused[guild_id] = False
                        try:
                            await self._resolve_and_play(guild_id, cur)
                            consecutive_failures = 0
                            return
                        except ChildMusicError:
                            cur.status = "skipped"

                next_track = sq.advance(loop_mode=loop_mode)

                self._clear_current_track(guild_id)

                if next_track is None:
                    await self._stop_lavalink_track(guild_id)
                    self._sync_state(guild_id)
                    await self.sync_presence()
                    await self._db_update_track(guild_id)
                    await self._db_sync_queue(guild_id)
                    if current_reason in ("loadFailed", "cleanup"):
                        logger.info(f"[guild={guild_id}] loadFailed sem proxima, saindo da call")
                        if guild_id in self._active_guilds:
                            try:
                                await self._leave_body(guild_id)
                            except Exception as exc:
                                logger.warning(f"[guild={guild_id}] auto-leave apos loadFailed falhou: {exc}")
                        return
                    if guild_id not in self._empty_queue_since:
                        now = asyncio.get_running_loop().time()
                        self._empty_queue_since[guild_id] = now
                        logger.info(f"[guild={guild_id}] fila vazia, iniciando idle timer")
                    logger.info(f"[guild={guild_id}] fila vazia, parando reproducao")
                    return

                try:
                    await self._resolve_and_play(guild_id, next_track)
                    consecutive_failures = 0
                    logger.info(f"[guild={guild_id}] auto-play next: {next_track.track_url}")
                    return
                except ChildMusicError as exc:
                    logger.warning(f"[guild={guild_id}] auto-play falhou: {exc}")
                    sq_after = self._queue(guild_id)
                    has_more = bool(sq_after.up_next()) or loop_mode == "queue"
                    try:
                        await self._stop_lavalink_track(guild_id)
                    except Exception:
                        pass
                    self._clear_current_track(guild_id)
                    self._sync_state(guild_id)
                    await self.sync_presence()
                    await self._db_update_track(guild_id)
                    await self._db_sync_queue(guild_id)
                    if has_more:
                        consecutive_failures += 1
                        if consecutive_failures > self.MAX_CONSECUTIVE_FAILURES:
                            logger.error(f"[guild={guild_id}] max consecutive failures ({self.MAX_CONSECUTIVE_FAILURES}) reached, stopping")
                            if guild_id in self._active_guilds:
                                try:
                                    await self._leave_body(guild_id)
                                except Exception:
                                    pass
                            return
                        current_reason = "loadFailed"
                        continue
                    if not has_more and guild_id in self._active_guilds:
                        ch = self._channel_map.get(guild_id)
                        if ch is not None:
                            logger.info(f"[guild={guild_id}] auto-play falhou sem proxima, saindo da call")
                            try:
                                await self._leave_body(guild_id)
                            except Exception as leave_exc:
                                logger.warning(f"[guild={guild_id}] auto-leave apos auto-play falhou: {leave_exc}")
                        return

    async def skip(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        async with self._lock(guild_id):
            loop_mode = self._loop_mode.get(guild_id, "off")
            sq = self._queue(guild_id)

            next_track = sq.skip(loop_mode=loop_mode)

            if next_track is not None:
                try:
                    result = await self._resolve_and_play(guild_id, next_track)
                    return {"ok": True, "skipped_to": result.get("track", {})}
                except ChildMusicError as exc:
                    logger.warning(f"[guild={guild_id}] skip: resolve_and_play falhou: {exc}")
                    if next_track.status == "playing":
                        next_track.status = "skipped"
                    sq_after = self._queue(guild_id)
                    has_more = bool(sq_after.up_next()) or loop_mode == "queue"
                    if not has_more:
                        await self._stop_lavalink_track(guild_id)
                        self._clear_current_track(guild_id)
                        await self._db_update_track(guild_id)
                        await self._db_sync_queue(guild_id)
                        self._sync_state(guild_id)
                        await self.sync_presence()
                        if guild_id in self._active_guilds:
                            ch = self._channel_map.get(guild_id)
                            if ch is not None:
                                try:
                                    ch_id = self._channel_map.pop(guild_id, ch)
                                    await self._destroy_lavalink_player(guild_id)
                                    await self._disconnect_voice(guild_id)
                                    await self._clear_persisted_session(guild_id, ch_id, update_track=True)
                                    self._drop_runtime_state(guild_id, clear_queue=False)
                                    await self.sync_presence()
                                except Exception as leave_exc:
                                    logger.warning(f"[guild={guild_id}] skip-fail auto-leave falhou: {leave_exc}")
                        return {"ok": True, "skipped_to": None, "error": str(exc)}
                    await self._stop_lavalink_track(guild_id)
                    self._clear_current_track(guild_id)
                    await self._db_update_track(guild_id)
                    await self._db_sync_queue(guild_id)
                    self._empty_queue_since.setdefault(guild_id, asyncio.get_running_loop().time())
                    return {"ok": True, "skipped_to": None, "error": str(exc)}

            await self._stop_lavalink_track(guild_id)
            self._clear_current_track(guild_id)
            await self._db_update_track(guild_id)
            await self._db_sync_queue(guild_id)
            self._empty_queue_since.setdefault(guild_id, asyncio.get_running_loop().time())
            return {"ok": True, "skipped_to": None}

    async def pause(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        async with self._lock(guild_id):
            current = self._current_track.get(guild_id)
            if current is None:
                return {"ok": True, "is_paused": False, "nothing_playing": True}
            was_paused = self._paused.get(guild_id, False)
            await self.lavalink.pause(guild_id, True)
            self._set_paused(guild_id, True)
            await self._db_update_track(guild_id)
            meta = dict(current.track_meta)
            return {"ok": True, "is_paused": True, "was_paused": was_paused, "track_meta": meta}

    async def resume(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        async with self._lock(guild_id):
            current = self._current_track.get(guild_id)
            if current is None:
                return {"ok": True, "is_paused": False, "nothing_playing": True}
            was_paused = self._paused.get(guild_id, False)
            await self.lavalink.pause(guild_id, False)
            self._set_paused(guild_id, False)
            await self._db_update_track(guild_id)
            meta = dict(current.track_meta)
            return {"ok": True, "is_paused": False, "was_paused": was_paused, "track_meta": meta}

    async def queue_remove(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        position = int(payload.get("position", 0))
        async with self._lock(guild_id):
            sq = self._queue(guild_id)
            up_next = sq.up_next()
            if position < 0 or position >= len(up_next):
                raise ChildMusicError(f"posicao {position} invalida (fila tem {len(up_next)} faixas)")
            target = up_next[position]
            if target.status == "playing":
                raise ChildMusicError("nao e possivel remover a faixa atual")
            removed = sq.remove_at(sq.all_tracks().index(target))
            await self._db_sync_queue(guild_id)
            remaining = len(sq.up_next())
            return {"ok": True, "removed": removed.to_dict() if removed else None, "removed_title": removed.track_meta.get("title") if removed else None, "remaining": remaining}

    async def queue_clear(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        async with self._lock(guild_id):
            sq = self._queue(guild_id)
            count = sq.clear_queued_and_history()
            self._loop_mode.pop(guild_id, None)
            if self._current_track.get(guild_id) is None and guild_id in self._active_guilds:
                self._empty_queue_since.setdefault(guild_id, asyncio.get_running_loop().time())
            await self._db_sync_queue(guild_id)
            return {"ok": True, "cleared": count}

    async def nowplaying(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        current = self._current_track.get(guild_id)
        if current is None:
            return {"ok": True, "playing": False}
        sq = self._queue(guild_id)
        return {
            "ok": True,
            "playing": True,
            "track": current.to_dict(),
            "track_url": current.track_url,
            "track_meta": current.track_meta,
            "position_ms": self._position_ms.get(guild_id, 0),
            "is_paused": self._paused.get(guild_id, False),
            "queue_length": len(sq.up_next()),
            "loop_mode": self._loop_mode.get(guild_id, "off"),
        }

    async def on_track_problem(self, guild_id: int, event_type: str, event: dict[str, Any] | None = None) -> None:
        """
        Handler unico para problemas de track — regular e live stream.

        Atualmente apenas detecta bloqueios do YouTube (\"login\"/\"sign in\"/\"bot\").
        Nao ha tratamento especifico para problemas de live stream como buffering
        excessivo, timeout de stream ou desconexao do broadcast.

        Apos logging, delega para on_track_end com reason=\"loadFailed\".
        """
        error_msg = ""
        is_youtube_blocked = False
        if event:
            error_data = event.get("exception") or event.get("error") or {}
            if isinstance(error_data, dict):
                error_msg = error_data.get("message", "")
            elif isinstance(error_data, str):
                error_msg = error_data
        lower_msg = error_msg.lower()
        if "login" in lower_msg or "sign in" in lower_msg or "bot" in lower_msg or "all clients failed" in lower_msg:
            is_youtube_blocked = True
        current = self._current_track.get(guild_id)
        track_url = current.track_url if current else "unknown"
        if is_youtube_blocked:
            logger.warning(f"[guild={guild_id}] {event_type}: YouTube bloqueou o item no Lavalink (login/bot check). track={track_url} error={error_msg}")
        else:
            logger.warning(f"[guild={guild_id}] {event_type}: track={track_url} error={error_msg}")
        await self.on_track_end(guild_id, reason="loadFailed")

    async def on_websocket_closed(self, guild_id: int, event: dict[str, Any] | None = None) -> None:
        gid = int(guild_id)
        async with self._lock(gid):
            if gid in self._reconnecting:
                logger.debug(f"[guild={gid}] on_websocket_closed ignorado (reconnect em andamento)")
                return
            logger.warning(f"[guild={gid}] voice websocket fechado; limpando sessao local")
            ch = self._channel_map.get(gid)
            await self._destroy_lavalink_player(gid)
            await self._disconnect_voice(gid)
            self._drop_runtime_state(gid)
            await self.sync_presence()
            await self._clear_persisted_session(gid, ch)

    async def _leave_body(self, guild_id: int) -> dict[str, Any]:
        self._grace_until[guild_id] = time.monotonic() + 3.0
        ch = self._channel_map.get(guild_id)
        current = self._current_track.get(guild_id)
        sq = self._queue(guild_id)
        queue_len = len(sq.up_next())
        current_title = current.track_meta.get("title") if current else None
        current_url = current.track_url if current else None
        await self._destroy_lavalink_player(guild_id)
        await self._disconnect_voice(guild_id)
        await self._clear_persisted_session(guild_id, ch, update_track=True)
        self._drop_runtime_state(guild_id)
        await self.sync_presence()
        return {"ok": True, "queue_cleared": queue_len, "current_title": current_title, "current_url": current_url}

    async def leave(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        async with self._lock(guild_id):
            return await self._leave_body(guild_id)

    async def unbind(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        async with self._lock(guild_id):
            if guild_id not in self._active_guilds:
                return {"ok": True, "was_active": False}
            await self._destroy_lavalink_player(guild_id)
            await self._disconnect_voice(guild_id)
            self._drop_runtime_state(guild_id)
            await self.sync_presence()
            return {"ok": True, "was_active": True}

    async def reconnect(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        channel_id = int(payload.get("channel_id") or 0)
        lock = self._lock(guild_id)
        async with lock:
            self._reconnecting.add(guild_id)
            self._mark_voice_transition(guild_id)
            try:
                old_current = self._current_track.get(guild_id)
                old_queue = list(self._queue(guild_id).queued_list())
                old_paused = self._paused.get(guild_id, False)
                old_position = self._position_ms.get(guild_id, 0)
                old_loop = self._loop_mode.get(guild_id, "off")
                ch = self._channel_map.get(guild_id, channel_id)
                saved_track_url = old_current.track_url if old_current else None
                saved_track_meta = dict(old_current.track_meta) if old_current else {}

                if ch is None and channel_id:
                    ch = channel_id

                if ch is not None and not await self._owns_persisted_session(guild_id, ch):
                    self._drop_runtime_state(guild_id)
                    await self.sync_presence()
                    return {
                        "ok": True,
                        "reconnected": False,
                        "reason": "session ownership changed",
                    }

                if saved_track_url is None and ch is not None:
                    restored_sq = await self._try_restore_session_queue(guild_id, ch)
                    if restored_sq is not None and restored_sq.remaining_count() > 0:
                        first_queued = restored_sq.up_next()[0] if restored_sq.up_next() else None
                        if first_queued is not None:
                            saved_track_url = first_queued.track_url
                            saved_track_meta = dict(first_queued.track_meta) if first_queued.track_meta else {}
                            old_queue = [t for t in restored_sq.queued_list() if t is not first_queued]
                            old_loop = payload.get("loop_mode", old_loop)
                            logger.info(f"[guild={guild_id}] reconnect: restaurado do DB, primeira queued: {saved_track_url}")

                await self._disconnect_voice(guild_id)
                self._queues.pop(guild_id, None)
                self._clear_current_track(guild_id)
                self._protocols.pop(guild_id, None)
                self._active_guilds.discard(guild_id)
                self._channel_map.pop(guild_id, None)
                self._idle_since.pop(guild_id, None)
                self._empty_queue_since.pop(guild_id, None)
                self._grace_until.pop(guild_id, None)

                if ch is None or saved_track_url is None:
                    self._idle_since.pop(guild_id, None)
                    self._empty_queue_since.pop(guild_id, None)
                    self._loop_mode.pop(guild_id, None)
                    self._grace_until.pop(guild_id, None)
                    self._sync_state()
                    await self.sync_presence()
                    return {"ok": True, "reconnected": False, "reason": "no active session"}

                try:
                    await self.ensure_voice(guild_id, ch)
                except Exception as exc:
                    logger.warning(f"[guild={guild_id}] reconnect: ensure_voice falhou: {exc}")
                    for old_qt in old_queue:
                        self._queue(guild_id).append(QueuedTrack(
                            track_url=old_qt.track_url,
                            track_meta=old_qt.track_meta,
                            added_by=old_qt.added_by,
                            lavalink_track=None,
                            source_type=old_qt.source_type,
                        ))
                    await self._db_sync_queue(guild_id, ch)
                    self._drop_runtime_state(guild_id)
                    return {"ok": True, "reconnected": False, "reason": str(exc)}

                qt = QueuedTrack(
                    track_url=saved_track_url,
                    track_meta=saved_track_meta,
                    added_by=0,
                    lavalink_track=None,
                )
                try:
                    result = await self._resolve_and_play(guild_id, qt, position_ms=old_position)
                except ChildMusicError as exc:
                    logger.warning(f"[guild={guild_id}] reconnect: play falhou: {exc}")
                    self._drop_runtime_state(guild_id)
                    return {"ok": True, "reconnected": False, "reason": str(exc)}

                for old_qt in old_queue:
                    self._queue(guild_id).append(QueuedTrack(
                        track_url=old_qt.track_url,
                        track_meta=old_qt.track_meta,
                        added_by=old_qt.added_by,
                        lavalink_track=None,
                        source_type=old_qt.source_type,
                    ))
                await self._db_sync_queue(guild_id, ch)
                self._loop_mode[guild_id] = old_loop
                if old_paused:
                    try:
                        await self.lavalink.pause(guild_id, True)
                        self._set_paused(guild_id, True)
                    except Exception:
                        pass

                self._mark_voice_transition(guild_id)
                logger.info(f"[guild={guild_id}] reconnect OK, retomando: {saved_track_url} queue={len(old_queue)}")
                return {"ok": True, "reconnected": True, "track": result.get("track", {})}
            finally:
                self._reconnecting.discard(guild_id)
                self._lock_versions[lock] = self._lock_versions.get(lock, 0) + 1

    async def stop(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        async with self._lock(guild_id):
            sq = self._queue(guild_id)
            up_next_count = len(sq.up_next())
            current = self._current_track.get(guild_id)
            current_title = current.track_meta.get("title") if current else None
            await self._stop_lavalink_track(guild_id)
            self._clear_current_track(guild_id)
            sq.clear_all()
            self._loop_mode.pop(guild_id, None)
            ch = self._channel_map.get(guild_id)
            if ch:
                try:
                    await clear_music_queue(guild_id, ch, child_id=self.child_id)
                except Exception:
                    pass
            self._sync_state(guild_id)
            await self.sync_presence()
            await self._db_update_track(guild_id)
            if guild_id in self._active_guilds:
                self._empty_queue_since.setdefault(guild_id, asyncio.get_running_loop().time())
            return {"ok": True, "stopped_title": current_title, "queue_cleared": up_next_count}

    async def shutdown_cleanup(self) -> None:
        for guild_id in list(self._active_guilds):
            try:
                await self.leave({"guild_id": guild_id})
            except Exception as exc:
                logger.warning(f"[guild={guild_id}] cleanup shutdown falhou: {exc}")
        for voice_client in list(getattr(self.bot, "voice_clients", []) or []):
            vc_guild = getattr(voice_client, "guild", None)
            guild_id = getattr(vc_guild, "id", None)
            if guild_id is None:
                continue
            try:
                await self._disconnect_voice(int(guild_id))
            except Exception as exc:
                logger.debug(f"voice_client cleanup shutdown guild={guild_id} falhou: {exc}")

    async def loop_cmd(self, payload: dict[str, Any]) -> dict[str, Any]:
        guild_id = int(payload["guild_id"])
        mode = str(payload.get("mode", "off")).lower()
        if mode not in ("off", "track", "queue"):
            raise ChildMusicError(f"modo invalido: {mode!r}. Use: off, track, queue")
        async with self._lock(guild_id):
            if guild_id not in self._active_guilds or self._current_track.get(guild_id) is None:
                raise ChildMusicError("nada esta tocando")
            self._loop_mode[guild_id] = mode
            current = self._current_track.get(guild_id)
            await self._db_update_track(guild_id)
            return {"ok": True, "loop_mode": mode, "track_title": current.track_meta.get("title") if current else None}

    async def dispatch(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        handlers = {
            "play": self.play,
            "queue_add": self.queue_add,
            "playlist_add": self.playlist_add,
            "queue_get": self.get_queue,
            "queue_remove": self.queue_remove,
            "queue_clear": self.queue_clear,
            "nowplaying": self.nowplaying,
            "skip": self.skip,
            "pause": self.pause,
            "resume": self.resume,
            "leave": self.leave,
            "reconnect": self.reconnect,
            "stop": self.stop,
            "loop": self.loop_cmd,
            "unbind": self.unbind,
        }
        handler = handlers.get(action)
        if handler is None:
            raise ChildMusicError(f"acao invalida: {action!r}")
        return await handler(payload)

    async def restore_voice_connections(self) -> None:
        for guild_id, protocol in list(self._protocols.items()):
            if protocol.session_id and protocol.token and protocol.endpoint:
                try:
                    await self.update_voice(
                        guild_id,
                        channel_id=protocol.channel_id,
                        token=protocol.token,
                        endpoint=protocol.endpoint,
                        session_id=protocol.session_id,
                    )
                    logger.info(f"[guild={guild_id}] voice restaurado apos WS reconnect")
                except Exception as exc:
                    logger.warning(f"[guild={guild_id}] falha ao restaurar voice: {exc}")

    async def _position_updates(self) -> list[tuple[int, int, str | None, int, bool]]:
        async def _snapshot(gid: int) -> tuple[int, int, str | None, int, bool] | None:
            async with self._lock(gid):
                current = self._current_track.get(gid)
                channel_id = self._channel_map.get(gid)
                if current is None or channel_id is None:
                    return None
                return (gid, channel_id, current.track_url, self._position_ms.get(gid, 0), self._paused.get(gid, False))

        results = await asyncio.gather(*[_snapshot(gid) for gid in list(self._active_guilds)], return_exceptions=True)
        return [r for r in results if r is not None and not isinstance(r, Exception)]

    async def position_updater_loop(self, stop: asyncio.Event, interval: float = 5.0) -> None:
        while not stop.is_set():
            updates = await self._position_updates()
            if updates:
                try:
                    await update_music_tracks_batch(updates, **self._db_scope())
                except Exception as exc:
                    logger.debug(f"batch position update falhou: {exc}")
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
