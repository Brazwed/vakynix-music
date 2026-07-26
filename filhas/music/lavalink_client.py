"""Small Lavalink v4 client over aiohttp.

This is intentionally a thin protocol client, not a queue manager. The mother
and child controllers own queueing, voice routing, and failover decisions.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from typing import Any, AsyncIterator

import aiohttp


class LavalinkError(RuntimeError):
    pass


@dataclass(frozen=True)
class LavalinkTrack:
    encoded: str
    info: dict[str, Any]
    plugin_info: dict[str, Any]
    user_data: dict[str, Any]

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "LavalinkTrack":
        encoded = payload.get("encoded")
        if not isinstance(encoded, str) or not encoded:
            raise LavalinkError("track sem campo encoded")
        return cls(
            encoded=encoded,
            info=dict(payload.get("info") or {}),
            plugin_info=dict(payload.get("pluginInfo") or {}),
            user_data=dict(payload.get("userData") or {}),
        )


class LavalinkClient:
    def __init__(
        self,
        session: Any,
        *,
        host: str,
        port: int,
        password: str,
        bot_user_id: int | str,
        client_name: str = "Vakynix/0.1.0",
        ssl: bool = False,
    ) -> None:
        if not ssl and host not in ("127.0.0.1", "localhost", "::1"):
            if os.getenv("FILHO_LAVALINK_ALLOW_PLAINTEXT", "0") != "1":
                raise ValueError(
                    f"Lavalink host '{host}' nao e loopback e ssl=False. "
                    "Senha seria transmitida em plaintext. "
                    "Defina FILHO_LAVALINK_SSL=1 ou FILHO_LAVALINK_ALLOW_PLAINTEXT=1."
                )
        scheme = "https" if ssl else "http"
        ws_scheme = "wss" if ssl else "ws"
        self._session = session
        self._base = f"{scheme}://{host}:{int(port)}/v4"
        self._ws_url = f"{ws_scheme}://{host}:{int(port)}/v4/websocket"
        self._headers = {
            "Authorization": password,
            "User-Id": str(bot_user_id),
            "Client-Name": client_name,
        }
        self._load_tracks_inflight: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self.session_id: str | None = None
        self._timeout = aiohttp.ClientTimeout(
            total=int(os.getenv("LAVALINK_HTTP_TIMEOUT_SECONDS", "30"))
        )

    @property
    def headers(self) -> dict[str, str]:
        return dict(self._headers)

    async def _error_detail(self, resp: Any) -> str:
        try:
            body = await resp.json()
        except Exception:
            try:
                body = await resp.text()
            except Exception:
                body = ""
        return str(body)[:500]

    async def _load_tracks_request(self, identifier: str) -> dict[str, Any]:
        async with self._session.get(
            f"{self._base}/loadtracks",
            headers=self._headers,
            params={"identifier": identifier},
            timeout=self._timeout,
        ) as resp:
            if resp.status != 200:
                detail = await self._error_detail(resp)
                raise LavalinkError(f"loadtracks respondeu HTTP {resp.status}: {detail}")
            return await resp.json()

    async def load_tracks(self, identifier: str) -> dict[str, Any]:
        task = self._load_tracks_inflight.get(identifier)
        if task is None:
            task = asyncio.create_task(self._load_tracks_request(identifier))
            self._load_tracks_inflight[identifier] = task

            def _cleanup(done: asyncio.Task[dict[str, Any]], *, key: str = identifier) -> None:
                if self._load_tracks_inflight.get(key) is done:
                    self._load_tracks_inflight.pop(key, None)

            task.add_done_callback(_cleanup)
        return await asyncio.shield(task)

    async def first_track(self, identifier: str) -> LavalinkTrack | None:
        payload = await self.load_tracks(identifier)
        load_type = payload.get("loadType")
        data = payload.get("data")
        if load_type == "empty":
            return None
        if load_type == "error":
            raise LavalinkError(str((data or {}).get("message") or "loadtracks error"))
        if load_type == "track" and isinstance(data, dict):
            return LavalinkTrack.from_payload(data)
        if load_type == "search" and isinstance(data, list) and data:
            return LavalinkTrack.from_payload(data[0])
        if load_type == "playlist" and isinstance(data, dict):
            tracks = data.get("tracks")
            if isinstance(tracks, list) and tracks:
                return LavalinkTrack.from_payload(tracks[0])
        raise LavalinkError(f"loadType inesperado: {load_type!r}")

    async def load_tracks_with_type(self, identifier: str) -> tuple[str | None, Any]:
        payload = await self.load_tracks(identifier)
        return (payload.get("loadType"), payload.get("data"))

    async def load_playlist(self, identifier: str, *, data: dict[str, Any] | None = None, load_type: str | None = None) -> tuple[str, list[LavalinkTrack]] | None:
        if load_type is None or data is None:
            load_type, data = await self.load_tracks_with_type(identifier)
        if load_type != "playlist" or not isinstance(data, dict):
            return None
        name = data.get("name") or "Playlist"
        raw_tracks = data.get("tracks") or []
        tracks = []
        for t in raw_tracks:
            try:
                tracks.append(LavalinkTrack.from_payload(t))
            except Exception:
                continue
        return name, tracks

    async def connect_websocket(self, *, resume_session_id: str | None = None) -> Any:
        headers = self.headers
        if resume_session_id:
            headers["Session-Id"] = resume_session_id
        return await self._session.ws_connect(self._ws_url, headers=headers, timeout=self._timeout, heartbeat=30)

    async def events(self, ws: Any) -> AsyncIterator[dict[str, Any]]:
        async for msg in ws:
            raw = getattr(msg, "data", msg)
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            if not isinstance(raw, str):
                continue
            payload = json.loads(raw)
            if payload.get("op") == "ready":
                self.session_id = payload.get("sessionId")
            yield payload

    async def update_player(
        self,
        guild_id: int | str,
        payload: dict[str, Any],
        *,
        no_replace: bool = False,
    ) -> dict[str, Any]:
        if not self.session_id:
            raise LavalinkError("session_id ausente; conecte o websocket antes de atualizar player")
        url = f"{self._base}/sessions/{self.session_id}/players/{guild_id}"
        async with self._session.patch(
            url,
            headers=self._headers,
            params={"noReplace": str(no_replace).lower()},
            json=payload,
            timeout=self._timeout,
        ) as resp:
            if resp.status not in {200, 204}:
                detail = await self._error_detail(resp)
                raise LavalinkError(f"update_player respondeu HTTP {resp.status}: {detail}")
            if resp.status == 204:
                return {}
            return await resp.json()

    async def play(
        self,
        guild_id: int | str,
        encoded_track: str,
        *,
        position_ms: int = 0,
        volume: int | None = None,
        equalizer: list[dict[str, Any]] | None = None,
        no_replace: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"track": {"encoded": encoded_track, "position": int(position_ms)}}
        filters: dict[str, Any] = {}
        if volume is not None:
            payload["volume"] = int(volume)
        if equalizer is not None:
            filters["equalizer"] = equalizer
        if filters:
            payload["filters"] = filters
        return await self.update_player(guild_id, payload, no_replace=no_replace)

    async def stop(self, guild_id: int | str) -> dict[str, Any]:
        return await self.update_player(guild_id, {"track": {"encoded": None}})

    async def destroy_player(self, guild_id: int | str) -> dict[str, Any]:
        if not self.session_id:
            raise LavalinkError("session_id ausente; conecte o websocket antes de destruir player")
        url = f"{self._base}/sessions/{self.session_id}/players/{guild_id}"
        async with self._session.delete(url, headers=self._headers, timeout=self._timeout) as resp:
            if resp.status not in {200, 204, 404}:
                detail = await self._error_detail(resp)
                raise LavalinkError(f"destroy_player respondeu HTTP {resp.status}: {detail}")
            if resp.status in {204, 404}:
                return {}
            return await resp.json()

    async def pause(self, guild_id: int | str, paused: bool = True) -> dict[str, Any]:
        return await self.update_player(guild_id, {"paused": bool(paused)})

    async def update_voice(
        self,
        guild_id: int | str,
        *,
        channel_id: int | str,
        token: str,
        endpoint: str,
        session_id: str,
    ) -> dict[str, Any]:
        return await self.update_player(
            guild_id,
            {
                "voice": {
                    "token": token,
                    "endpoint": endpoint,
                    "sessionId": session_id,
                    "channelId": str(channel_id),
                }
            },
        )
