"""Spotify resolver using direct HTTP requests (no spotipy dependency)."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import os
import re
import time
from dataclasses import asdict, dataclass
from typing import Any

import aiohttp

class SpotifyResolveError(RuntimeError):
    pass

@dataclass(frozen=True)
class ResolvedSpotifyTrack:
    provider: str = 'spotify'
    track_url: str = ''
    title: str = ''
    artist: str | None = None
    album: str | None = None
    duration_ms: int | None = None
    thumbnail: str | None = None
    isrc: str | None = None
    webpage_url: str | None = None

    def to_meta(self) -> dict[str, Any]:
        return asdict(self)

_TOKEN_CACHE: dict[str, str | float] = {}
_TOKEN_LOCK = asyncio.Lock()
_TOKEN_REFRESH_SKEW_SECONDS = 60
_SPOTIFY_API_BASE = "https://api.spotify.com/v1"
_MAX_SPOTIFY_PAGES = 100
_MAX_SPOTIFY_TRACKS = 500


def _spotify_timeout() -> aiohttp.ClientTimeout:
    raw = os.getenv("SPOTIFY_HTTP_TIMEOUT_SECONDS", "15")
    try:
        seconds = max(1, int(raw))
    except (TypeError, ValueError):
        seconds = 15
    return aiohttp.ClientTimeout(total=seconds)

@asynccontextmanager
async def _spotify_session(session: aiohttp.ClientSession | None):
    if session is not None:
        yield session
        return
    async with aiohttp.ClientSession(timeout=_spotify_timeout()) as owned_session:
        yield owned_session


async def _get_token(
    session: aiohttp.ClientSession | None = None,
    *,
    force_refresh: bool = False,
) -> str:
    cached = _TOKEN_CACHE.get('access_token')
    expires_at = _TOKEN_CACHE.get('expires_at', 0.0)
    if (
        not force_refresh
        and isinstance(cached, str)
        and cached
        and isinstance(expires_at, (int, float))
        and expires_at > time.time() + _TOKEN_REFRESH_SKEW_SECONDS
    ):
        return cached
    async with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get('access_token')
        expires_at = _TOKEN_CACHE.get('expires_at', 0.0)
        if (
            not force_refresh
            and isinstance(cached, str)
            and cached
            and isinstance(expires_at, (int, float))
            and expires_at > time.time() + _TOKEN_REFRESH_SKEW_SECONDS
        ):
            return cached
        cid = os.getenv('SPOTIFY_CLIENT_ID', '').strip()
        secret = os.getenv('SPOTIFY_CLIENT_SECRET', '').strip()
        if not cid or not secret:
            raise SpotifyResolveError('SPOTIFY_CLIENT_ID e SPOTIFY_CLIENT_SECRET devem ser configurados no .env')
        auth = aiohttp.BasicAuth(cid, secret)
        try:
            async with _spotify_session(session) as http_session:
                async with http_session.post(
                    'https://accounts.spotify.com/api/token',
                    data={'grant_type': 'client_credentials'},
                    auth=auth,
                    timeout=_spotify_timeout(),
                ) as resp:
                    if resp.status != 200:
                        text = await resp.text()
                        raise SpotifyResolveError(f'Token request failed: HTTP {resp.status} {text[:200]}')
                    data = await resp.json()
                    token = data['access_token']
                    if not isinstance(token, str) or not token:
                        raise SpotifyResolveError('Spotify nao retornou access_token valido')
                    try:
                        expires_in = max(1, int(data.get('expires_in', 3600)))
                    except (TypeError, ValueError):
                        expires_in = 3600
                    _TOKEN_CACHE['access_token'] = token
                    _TOKEN_CACHE['expires_at'] = time.time() + expires_in
                    return token
        except SpotifyResolveError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError, ValueError) as exc:
            raise SpotifyResolveError(f'Falha ao obter token do Spotify: {exc}') from exc

async def _api_get(
    path: str,
    session: aiohttp.ClientSession | None = None,
    *,
    retry_on_unauthorized: bool = True,
) -> dict[str, Any]:
    token = await _get_token(session)
    if path.startswith(f"{_SPOTIFY_API_BASE}/"):
        url = path
    else:
        url = f"{_SPOTIFY_API_BASE}/{path.lstrip('/')}"
    try:
        async with _spotify_session(session) as http_session:
            async with http_session.get(
                url,
                headers={'Authorization': f'Bearer {token}'},
                timeout=_spotify_timeout(),
            ) as resp:
                if resp.status == 401 and retry_on_unauthorized:
                    _TOKEN_CACHE.clear()
                    return await _api_get(path, session, retry_on_unauthorized=False)
                if resp.status == 403:
                    text = await resp.text()
                    raise SpotifyResolveError(f'Spotify API retornou 403: {text[:200]}')
                if resp.status != 200:
                    text = await resp.text()
                    raise SpotifyResolveError(f'Spotify API falhou: HTTP {resp.status} {text[:200]}')
                data = await resp.json()
                if not isinstance(data, dict):
                    raise SpotifyResolveError('Spotify retornou payload invalido')
                return data
    except SpotifyResolveError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError, TypeError, ValueError) as exc:
        raise SpotifyResolveError(f'Falha ao consultar Spotify: {exc}') from exc


async def _api_get_pages(
    path: str,
    session: aiohttp.ClientSession | None = None,
    *,
    max_items: int = _MAX_SPOTIFY_TRACKS,
) -> list[dict[str, Any]]:
    if max_items <= 0:
        raise SpotifyResolveError("limite de faixas Spotify deve ser maior que zero")
    items: list[dict[str, Any]] = []
    next_path: str | None = path
    for _page in range(_MAX_SPOTIFY_PAGES):
        if next_path is None:
            return items
        data = await _api_get(next_path, session)
        page_items = data.get("items") or []
        if not isinstance(page_items, list):
            raise SpotifyResolveError("Spotify retornou lista de faixas invalida")
        items.extend(item for item in page_items if isinstance(item, dict))
        if len(items) >= max_items:
            return items[:max_items]
        next_value = data.get("next")
        if next_value is None:
            return items
        if not isinstance(next_value, str) or not next_value.startswith(f"{_SPOTIFY_API_BASE}/"):
            raise SpotifyResolveError("Spotify retornou pagina seguinte invalida")
        next_path = next_value
    raise SpotifyResolveError("Playlist ou album do Spotify excede o limite de paginas")

async def resolve_spotify_track(
    url: str,
    session: aiohttp.ClientSession | None = None,
) -> ResolvedSpotifyTrack:
    match = re.search(r'(?:open\.spotify\.com/(?:intl-[a-z]{2}/)?track/|spotify:track:)([a-zA-Z0-9]+)', url)
    if not match:
        raise SpotifyResolveError(f'URL de track invalida: {url}')
    track_id = match.group(1)
    data = await _api_get(f'tracks/{track_id}', session)
    track_url = data.get('external_urls', {}).get('spotify') or f'https://open.spotify.com/track/{track_id}'
    images = data.get('album', {}).get('images', [])
    return ResolvedSpotifyTrack(
        track_url=track_url,
        title=data.get('name') or 'Sem titulo',
        artist=(data.get('artists') or [{}])[0].get('name'),
        album=(data.get('album') or {}).get('name'),
        duration_ms=data.get('duration_ms'),
        thumbnail=images[0].get('url') if images else None,
    )

async def resolve_spotify_album(
    url: str,
    session: aiohttp.ClientSession | None = None,
    *,
    max_tracks: int = _MAX_SPOTIFY_TRACKS,
) -> list[ResolvedSpotifyTrack]:
    match = re.search(r'(?:open\.spotify\.com/(?:intl-[a-z]{2}/)?album/|spotify:album:)([a-zA-Z0-9]+)', url)
    if not match:
        raise SpotifyResolveError(f'URL de album invalida: {url}')
    album_id = match.group(1)
    tracks = await _api_get_pages(
        f"albums/{album_id}/tracks?limit=50",
        session,
        max_items=max_tracks,
    )
    result = []
    for t in tracks:
        track_id = t.get("id")
        if not isinstance(track_id, str) or not track_id:
            continue
        images = t.get('album', {}).get('images', []) if t.get('album') else []
        result.append(ResolvedSpotifyTrack(
            track_url=t.get('external_urls', {}).get('spotify') or f'https://open.spotify.com/track/{track_id}',
            title=t.get('name') or 'Sem titulo',
            artist=(t.get('artists') or [{}])[0].get('name'),
            album=None,
            duration_ms=t.get('duration_ms'),
            thumbnail=images[0].get('url') if images else None,
        ))
    if not result:
        raise SpotifyResolveError("Album do Spotify nao possui faixas disponiveis")
    return result

async def _extract_playlist_id(url: str) -> str:
    match = re.search(r'(?:open\.spotify\.com/(?:intl-[a-z]{2}/)?playlist/|spotify:playlist:)([a-zA-Z0-9]+)', url)
    if not match:
        raise SpotifyResolveError(f'URL de playlist invalida: {url}')
    return match.group(1)


async def resolve_spotify_playlist(
    url: str,
    session: aiohttp.ClientSession | None = None,
    *,
    max_tracks: int = _MAX_SPOTIFY_TRACKS,
) -> list[ResolvedSpotifyTrack]:
    playlist_id = await _extract_playlist_id(url)
    items = await _api_get_pages(
        f"playlists/{playlist_id}/tracks?limit=100",
        session,
        max_items=max_tracks,
    )
    result = []
    for item in items:
        t = item.get('track')
        if not isinstance(t, dict):
            continue
        track_id = t.get("id")
        if not isinstance(track_id, str) or not track_id:
            continue
        images = t.get('album', {}).get('images', []) if t.get('album') else []
        result.append(ResolvedSpotifyTrack(
            track_url=t.get('external_urls', {}).get('spotify') or f'https://open.spotify.com/track/{track_id}',
            title=t.get('name') or 'Sem titulo',
            artist=(t.get('artists') or [{}])[0].get('name'),
            album=(t.get('album') or {}).get('name'),
            duration_ms=t.get('duration_ms'),
            thumbnail=images[0].get('url') if images else None,
        ))
    if not result:
        raise SpotifyResolveError("Playlist do Spotify nao possui faixas disponiveis")
    return result

async def resolve_spotify_async(
    url: str,
    session: aiohttp.ClientSession | None = None,
    *,
    max_tracks: int = _MAX_SPOTIFY_TRACKS,
) -> list[ResolvedSpotifyTrack]:
    try:
        url_clean = url.split('?')[0]
        url_clean = re.sub(r'/intl-[a-z]{2}/', '/', url_clean)
        if '/track/' in url_clean or url_clean.startswith('spotify:track:'):
            track = await resolve_spotify_track(url_clean, session)
            return [track] if track else []
        if '/album/' in url_clean or url_clean.startswith('spotify:album:'):
            return await resolve_spotify_album(url_clean, session, max_tracks=max_tracks)
        if '/playlist/' in url_clean or url_clean.startswith('spotify:playlist:'):
            return await resolve_spotify_playlist(url_clean, session, max_tracks=max_tracks)
        raise SpotifyResolveError(f'Tipo de URL Spotify nao suportado: {url}')
    except SpotifyResolveError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise SpotifyResolveError(f'Resposta invalida do Spotify: {exc}') from exc
