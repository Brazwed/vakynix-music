"""Mother-side dispatcher for music commands.

M0 established child health and HMAC contracts. This module starts M1 by
selecting a child, binding the DB session, and sending signed commands to that
child over its configured local or secure endpoint.

Stability features:
- DB queue synced alongside child in-memory queue (hybrid approach).
- update_music_track called after play/queue_add to keep DB in sync.
- Retry with backoff on transient HTTP failures.
"""

from __future__ import annotations

import asyncio
import os
import weakref
import logging
from dataclasses import dataclass
from typing import Any

import aiohttp
from kernel.spotify_urls import is_spotify_url, is_valid_spotify_play_url
from music.spotify_resolver import resolve_spotify_async, SpotifyResolveError

from kernel.database import (
    bind_music_session,
    clear_music_queue,
    clear_music_session,
    get_music_session_for_guild,
    pick_free_music_child,
)
from kernel.database.music_health import get_health as get_child_health
from kernel.database.music_health import _ALIVE_STATUSES
from kernel.child_config import ChildEndpoint, child_endpoint_base_url, load_children_endpoints
from kernel.protocol import (
    Cmd,
    LeaveCmd,
    LoopCmd,
    NowPlayingCmd,
    PauseCmd,
    PlayCmd,
    PlaylistAddCmd,
    QueueAddCmd,
    QueueClearCmd,
    QueueRemoveCmd,
    ReconnectCmd,
    ResumeCmd,
    SkipCmd,
    StopCmd,
    UnbindCmd,
    make_cmd_id,
    make_nonce,
    sign_cmd,
    sign_payload,
)

_log = logging.getLogger(__name__)


def _spotify_user_error(exc: SpotifyResolveError) -> str:
    detail = str(exc).lower()
    if "http 404" in detail:
        return "O link do Spotify nao foi encontrado. Verifique o link e tente novamente."
    if "limitou temporariamente" in detail:
        return str(exc)
    if "demorou para responder" in detail:
        return "O Spotify demorou para responder. Tente novamente em instantes."
    return "Nao foi possivel resolver esse link do Spotify. Verifique o link e tente novamente."


class MusicDispatchError(RuntimeError):
    pass


@dataclass(frozen=True)
class DispatchResult:
    child_id: str
    status: int
    body: dict[str, Any]


class MusicDispatcher:
    def __init__(self, session: Any, children: list[ChildEndpoint]) -> None:
        self._session = session
        self._children = {child.id: child for child in children}
        self._guild_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()

    def _lock(self, guild_id: int) -> asyncio.Lock:
        gid = int(guild_id)
        lock = self._guild_locks.get(gid)
        if lock is None:
            lock = asyncio.Lock()
            self._guild_locks[gid] = lock
        return lock

    @classmethod
    def from_env(cls, session: Any) -> "MusicDispatcher":
        return cls(session, load_children_endpoints())

    def _child(self, child_id: str) -> ChildEndpoint:
        child = self._children.get(child_id)
        if child is None:
            raise MusicDispatchError(f"filho {child_id!r} nao configurado em MUSIC_CHILDREN")
        return child

    @staticmethod
    def _child_max_load() -> int:
        try:
            return int(os.getenv("MUSIC_CHILD_MAX_LOAD", "1"))
        except (TypeError, ValueError):
            return 1

    @staticmethod
    def _spotify_playlist_max_tracks() -> int:
        try:
            return min(max(1, int(os.getenv("MUSIC_SPOTIFY_PLAYLIST_MAX_TRACKS", "500"))), 500)
        except (TypeError, ValueError):
            return 500

    async def _post(
        self,
        child: ChildEndpoint,
        path: str,
        payload: dict[str, Any],
        *,
        retries: int = 2,
    ) -> DispatchResult:
        try:
            url = f"{child_endpoint_base_url(child)}{path}"
        except ValueError as exc:
            raise MusicDispatchError(str(exc)) from exc
        for attempt in range(retries + 1):
            try:
                async with self._session.post(
                    url,
                    headers={"X-Child-Secret": child.secret},
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    try:
                        body = await resp.json()
                    except Exception:
                        body = {}
                    return DispatchResult(child_id=child.id, status=resp.status, body=body)
            except Exception as exc:
                if attempt < retries:
                    await asyncio.sleep(0.5 * (2 ** attempt))
                    continue
                raise MusicDispatchError(f"HTTP para {child.id} falhou apos {retries + 1} tentativas: {exc}") from exc
        raise MusicDispatchError("unreachable")

    async def _bind_child(
        self,
        child: ChildEndpoint,
        guild_id: int,
        channel_id: int,
        *,
        require_active: bool = False,
    ) -> None:
        cmd = Cmd(
            cmd_id=make_cmd_id(),
            guild_id=int(guild_id),
            channel_id=int(channel_id),
            user_id=0,
            nonce=make_nonce(),
            action="bind",
        )
        payload = cmd.to_dict()
        payload["require_active"] = bool(require_active)
        sign_payload(child.secret, payload)
        result = await self._post(
            child,
            "/v1/internal/bind",
            payload,
        )
        if result.status == 409:
            body = result.body
            detail = body.get("detail", "channel mismatch")
            if body.get("error") == "stale_session":
                raise MusicDispatchError(f"stale_session: {detail}")
            raise MusicDispatchError(f"bind no filho {child.id} recusado: {detail}")
        if result.status != 200:
            raise MusicDispatchError(f"bind no filho {child.id} falhou: HTTP {result.status}")

    async def _pick_child_for_session(self, guild_id: int, channel_id: int, *, skip_bind: bool = False) -> tuple[ChildEndpoint, dict[str, Any] | None]:
        async with self._lock(guild_id):
            return await self._pick_child_for_session_inner(guild_id, channel_id, skip_bind=skip_bind)

    async def _pick_child_for_session_inner(self, guild_id: int, channel_id: int, *, skip_bind: bool = False) -> tuple[ChildEndpoint, dict[str, Any] | None]:
        existing = None
        try:
            existing = await get_music_session_for_guild(guild_id)
        except Exception:
            pass

        if existing:
            session_channel_id = int(existing["channel_id"])
            if session_channel_id != int(channel_id):
                raise MusicDispatchError(
                    "ja existe uma sessao de musica ativa em outro canal de voz"
                )
            child_id = existing["child_id"]
            cleaned_stale = False
            try:
                health = await get_child_health(child_id)
            except Exception:
                health = None
            if health and health.get("status") in _ALIVE_STATUSES:
                child = self._child(child_id)
                try:
                    await self._bind_child(child, guild_id, session_channel_id, require_active=True)
                except MusicDispatchError as exc:
                    if "stale_session" in str(exc):
                        await self._cleanup_stale_session(existing)
                        cleaned_stale = True
                    else:
                        raise
                else:
                    return child, existing
            if not cleaned_stale:
                await self._cleanup_stale_session(existing)
        if skip_bind:
            raise MusicDispatchError("nenhuma sessao de musica ativa neste servidor")
        child_id = await pick_free_music_child(max_load=self._child_max_load())
        if child_id is None:
            raise MusicDispatchError("todos os players de musica estao ocupados")
        child = self._child(child_id)
        bound = await bind_music_session(guild_id, channel_id, child.id)
        if not bound:
            raise MusicDispatchError(
                "ja existe uma sessao de musica ativa em outro canal de voz"
            )
        try:
            await self._bind_child(child, guild_id, channel_id, require_active=False)
        except Exception:
            try:
                await clear_music_queue(guild_id, channel_id)
            except Exception as exc:
                _log.warning("bind cleanup queue falhou: guild_id=%s channel_id=%s error=%s", guild_id, channel_id, exc)
            try:
                await clear_music_session(guild_id, channel_id)
            except Exception as exc:
                _log.warning("bind cleanup session falhou: guild_id=%s channel_id=%s error=%s", guild_id, channel_id, exc)
            raise
        return child, None

    async def _cleanup_stale_session(self, session: dict[str, Any]) -> None:
        guild_id = int(session["guild_id"])
        channel_id = int(session["channel_id"])
        self._guild_locks.pop(guild_id, None)
        try:
            await clear_music_queue(guild_id, channel_id)
        except Exception as exc:
            _log.warning("stale session cleanup queue falhou: guild_id=%s channel_id=%s error=%s", guild_id, channel_id, exc)
        try:
            await clear_music_session(guild_id, channel_id)
        except Exception as exc:
            _log.warning("stale session cleanup session falhou: guild_id=%s channel_id=%s error=%s", guild_id, channel_id, exc)

    async def _cleanup_stale_play_failure(self, guild_id: int, channel_id: int, child: ChildEndpoint, user_id: int) -> None:
        try:
            await clear_music_queue(guild_id, channel_id)
        except Exception as exc:
            _log.warning("play failure cleanup queue falhou: guild_id=%s channel_id=%s error=%s", guild_id, channel_id, exc)
        try:
            await clear_music_session(guild_id, channel_id)
        except Exception as exc:
            _log.warning("play failure cleanup session falhou: guild_id=%s channel_id=%s error=%s", guild_id, channel_id, exc)
        try:
            unbind_cmd = UnbindCmd(
                cmd_id=make_cmd_id(),
                guild_id=int(guild_id),
                channel_id=int(channel_id),
                user_id=int(user_id),
                nonce=make_nonce(),
            )
            sign_cmd(child.secret, unbind_cmd)
            await self._post(child, "/v1/cmd/unbind", unbind_cmd.to_dict())
        except Exception as exc:
            _log.warning("cleanup_stale_play_failure unbind falhou: guild_id=%s channel_id=%s child_id=%s error=%s", guild_id, channel_id, child.id, exc)

    async def play(
        self,
        *,
        guild_id: int,
        channel_id: int,
        user_id: int,
        track_url: str,
        track_meta: dict[str, Any] | None = None,
    ) -> DispatchResult:
        child, existing = await self._pick_child_for_session(guild_id, channel_id)
        if is_spotify_url(track_url):
            if not is_valid_spotify_play_url(track_url):
                raise MusicDispatchError(
                    "Link do Spotify nao suportado. Use track, album ou playlist do Spotify."
                )
            try:
                resolved = await resolve_spotify_async(
                    track_url,
                    self._session,
                    max_tracks=self._spotify_playlist_max_tracks(),
                )
                if resolved:
                    if len(resolved) > 1:
                        try:
                            return await self._playlist_add(
                                child,
                                guild_id,
                                channel_id,
                                user_id,
                                track_url,
                                resolved,
                            )
                        except Exception:
                            if not existing or not existing.get("current_track_url"):
                                await self._cleanup_stale_play_failure(guild_id, channel_id, child, user_id)
                            raise
                    r = resolved[0]
                    query = f'{r.title} {r.artist or ""}'.strip()
                    track_meta = r.to_meta()
                    _log.info('spotify resolvido: %s -> ytsearch:%s', r.track_url, query)
                    track_url = f'ytsearch:{query}'
            except SpotifyResolveError as exc:
                _log.warning('spotify resolve falhou: %s', exc)
                raise MusicDispatchError(_spotify_user_error(exc)) from exc

        if existing and existing.get("current_track_url"):
            return await self._enqueue(child, guild_id, channel_id, user_id, track_url, track_meta)

        try:
            return await self._play_now(child, guild_id, channel_id, user_id, track_url, track_meta)
        except Exception:
            await self._cleanup_stale_play_failure(guild_id, channel_id, child, user_id)
            raise

    async def _playlist_add(
        self,
        child: ChildEndpoint,
        guild_id: int,
        channel_id: int,
        user_id: int,
        source_url: str,
        tracks: list[Any],
    ) -> DispatchResult:
        items = []
        for track in tracks:
            query = f'{track.title} {track.artist or ""}'.strip()
            items.append(
                {
                    "track_url": f"ytsearch:{query}",
                    "track_meta": track.to_meta(),
                }
            )
        playlist_name = "Album do Spotify" if "/album/" in source_url or source_url.startswith("spotify:album:") else "Playlist do Spotify"
        cmd = PlaylistAddCmd(
            cmd_id=make_cmd_id(),
            guild_id=int(guild_id),
            channel_id=int(channel_id),
            user_id=int(user_id),
            nonce=make_nonce(),
            playlist_name=playlist_name,
            tracks=items,
        )
        sign_cmd(child.secret, cmd)
        result = await self._post(child, "/v1/cmd/playlist_add", cmd.to_dict())
        if result.status >= 400:
            raise MusicDispatchError(f"playlist_add no filho {child.id} falhou: HTTP {result.status}")
        result.body["_action"] = "queue_add" if result.body.get("queued") else "play"
        return result

    async def _enqueue(
        self,
        child: ChildEndpoint,
        guild_id: int,
        channel_id: int,
        user_id: int,
        track_url: str,
        track_meta: dict[str, Any] | None,
    ) -> DispatchResult:
        cmd = QueueAddCmd(
            cmd_id=make_cmd_id(),
            guild_id=int(guild_id),
            channel_id=int(channel_id),
            user_id=int(user_id),
            nonce=make_nonce(),
            track_url=track_url,
            track_meta=track_meta or {},
        )
        sign_cmd(child.secret, cmd)
        result = await self._post(child, "/v1/cmd/queue_add", cmd.to_dict())
        if result.status >= 400:
            raise MusicDispatchError(f"queue_add no filho {child.id} falhou: HTTP {result.status}")
        result.body["_action"] = "queue_add"
        return result

    async def _play_now(
        self,
        child: ChildEndpoint,
        guild_id: int,
        channel_id: int,
        user_id: int,
        track_url: str,
        track_meta: dict[str, Any] | None,
    ) -> DispatchResult:
        cmd = PlayCmd(
            cmd_id=make_cmd_id(),
            guild_id=int(guild_id),
            channel_id=int(channel_id),
            user_id=int(user_id),
            nonce=make_nonce(),
            track_url=track_url,
            track_meta=track_meta or {},
        )
        sign_cmd(child.secret, cmd)
        result = await self._post(child, "/v1/cmd/play", cmd.to_dict())
        if result.status >= 400:
            raise MusicDispatchError(f"play no filho {child.id} falhou: HTTP {result.status}")
        result.body["_action"] = "queue_add" if result.body.get("queued") else "play"
        return result

    async def control(
        self,
        *,
        action: str,
        guild_id: int,
        channel_id: int,
        user_id: int,
        extra: dict[str, Any] | None = None,
    ) -> DispatchResult:
        child, _existing = await self._pick_child_for_session(guild_id, channel_id, skip_bind=True)
        cls = {
            "skip": SkipCmd,
            "pause": PauseCmd,
            "resume": ResumeCmd,
            "leave": LeaveCmd,
            "reconnect": ReconnectCmd,
            "stop": StopCmd,
            "loop": LoopCmd,
        }.get(action)
        if cls is None:
            raise MusicDispatchError(f"acao invalida: {action!r}")
        cmd = cls(
            cmd_id=make_cmd_id(),
            guild_id=int(guild_id),
            channel_id=int(channel_id),
            user_id=int(user_id),
            nonce=make_nonce(),
            **(extra or {}),
        )
        sign_cmd(child.secret, cmd)
        result = await self._post(child, f"/v1/cmd/{action}", cmd.to_dict())
        if result.status >= 400:
            raise MusicDispatchError(f"{action} no filho {child.id} falhou: HTTP {result.status}")
        return result

    async def queue_remove(
        self,
        *,
        guild_id: int,
        channel_id: int,
        user_id: int,
        position: int,
    ) -> DispatchResult:
        child, _existing = await self._pick_child_for_session(guild_id, channel_id, skip_bind=True)
        cmd = QueueRemoveCmd(
            cmd_id=make_cmd_id(),
            guild_id=int(guild_id),
            channel_id=int(channel_id),
            user_id=int(user_id),
            nonce=make_nonce(),
            position=int(position),
        )
        sign_cmd(child.secret, cmd)
        result = await self._post(child, "/v1/cmd/queue_remove", cmd.to_dict())
        if result.status >= 400:
            raise MusicDispatchError(f"queue_remove no filho {child.id} falhou: HTTP {result.status}")
        return result

    async def queue_get(
        self,
        *,
        guild_id: int,
        channel_id: int,
        user_id: int,
    ) -> DispatchResult:
        child, _existing = await self._pick_child_for_session(guild_id, channel_id, skip_bind=True)
        cmd = Cmd(
            cmd_id=make_cmd_id(),
            guild_id=int(guild_id),
            channel_id=int(channel_id),
            user_id=int(user_id),
            nonce=make_nonce(),
            action="queue_get",
        )
        sign_cmd(child.secret, cmd)
        result = await self._post(child, "/v1/cmd/queue_get", cmd.to_dict())
        if result.status >= 400:
            raise MusicDispatchError(f"queue_get no filho {child.id} falhou: HTTP {result.status}")
        return result

    async def queue_clear(
        self,
        *,
        guild_id: int,
        channel_id: int,
        user_id: int,
    ) -> DispatchResult:
        child, _existing = await self._pick_child_for_session(guild_id, channel_id, skip_bind=True)
        cmd = QueueClearCmd(
            cmd_id=make_cmd_id(),
            guild_id=int(guild_id),
            channel_id=int(channel_id),
            user_id=int(user_id),
            nonce=make_nonce(),
        )
        sign_cmd(child.secret, cmd)
        result = await self._post(child, "/v1/cmd/queue_clear", cmd.to_dict())
        if result.status >= 400:
            raise MusicDispatchError(f"queue_clear no filho {child.id} falhou: HTTP {result.status}")
        return result

    async def nowplaying(
        self,
        *,
        guild_id: int,
        channel_id: int,
        user_id: int,
    ) -> DispatchResult:
        child, _existing = await self._pick_child_for_session(guild_id, channel_id, skip_bind=True)
        cmd = NowPlayingCmd(
            cmd_id=make_cmd_id(),
            guild_id=int(guild_id),
            channel_id=int(channel_id),
            user_id=int(user_id),
            nonce=make_nonce(),
        )
        sign_cmd(child.secret, cmd)
        result = await self._post(child, "/v1/cmd/nowplaying", cmd.to_dict())
        if result.status >= 400:
            raise MusicDispatchError(f"nowplaying no filho {child.id} falhou: HTTP {result.status}")
        return result
