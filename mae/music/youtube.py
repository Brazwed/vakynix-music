"""YouTube resolver used by the mother bot.

``yt-dlp`` is intentionally imported lazily so tests and non-music installs can
run without the dependency installed. The production dependency is declared in
``pyproject.toml``.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import asdict, dataclass
from typing import Any


class YouTubeResolveError(RuntimeError):
    pass


@dataclass(frozen=True)
class ResolvedTrack:
    provider: str
    track_url: str
    title: str
    artist: str | None = None
    duration_ms: int | None = None
    thumbnail: str | None = None
    webpage_url: str | None = None

    def to_meta(self) -> dict[str, Any]:
        return asdict(self)


def _thumbnail(info: dict[str, Any]) -> str | None:
    thumbs = info.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        last = thumbs[-1]
        if isinstance(last, dict):
            return last.get("url")
    raw = info.get("thumbnail")
    return raw if isinstance(raw, str) else None


def _pick_first(info: dict[str, Any]) -> dict[str, Any]:
    entries = info.get("entries")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict):
                return entry
        raise YouTubeResolveError("yt-dlp retornou busca vazia")
    return info


def _cookies_from_browser(raw: str | None) -> tuple[str, str | None, str | None, str | None] | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    browser_part = raw
    profile = None
    container = None
    if "::" in browser_part:
        browser_part, container = browser_part.split("::", 1)
        container = container or None
    if ":" in browser_part:
        browser_part, profile = browser_part.split(":", 1)
        profile = profile or None
    keyring = None
    if "+" in browser_part:
        browser_part, keyring = browser_part.split("+", 1)
        keyring = keyring or None
    browser = browser_part.strip().lower()
    if not browser:
        raise YouTubeResolveError("MUSIC_YTDLP_COOKIES_FROM_BROWSER invalido")
    return (browser, profile, keyring, container)


def _yt_dlp_options() -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "format": "bestaudio/best",
        "default_search": "ytsearch1",
        "noplaylist": True,
    }
    cookie_file = os.getenv("MUSIC_YTDLP_COOKIES_FILE", "").strip()
    if cookie_file:
        opts["cookiefile"] = cookie_file
    cookies_from_browser = _cookies_from_browser(os.getenv("MUSIC_YTDLP_COOKIES_FROM_BROWSER"))
    if cookies_from_browser:
        opts["cookiesfrombrowser"] = cookies_from_browser
    user_agent = os.getenv("MUSIC_YTDLP_USER_AGENT", "").strip()
    if user_agent:
        opts["http_headers"] = {"User-Agent": user_agent}
    return opts


def _clean_error(message: str) -> str:
    msg = str(message).replace("ERROR: ", "").strip()
    if "Sign in to confirm" in msg or "not a bot" in msg:
        return (
            "YouTube pediu autenticacao/cookies. Configure MUSIC_YTDLP_COOKIES_FILE "
            "com um cookies.txt exportado do navegador, ou MUSIC_YTDLP_COOKIES_FROM_BROWSER "
            "ex.: firefox/chrome."
        )
    return msg or "yt-dlp falhou ao resolver a musica"


def _extract_sync(query: str) -> ResolvedTrack:
    try:
        import yt_dlp  # type: ignore
    except ModuleNotFoundError as exc:
        raise YouTubeResolveError("yt-dlp nao instalado") from exc

    opts = _yt_dlp_options()
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            raw = ydl.extract_info(query, download=False)
            info = ydl.sanitize_info(raw) if hasattr(ydl, "sanitize_info") else raw
    except Exception as exc:
        raise YouTubeResolveError(_clean_error(str(exc))) from exc
    if not isinstance(info, dict):
        raise YouTubeResolveError("yt-dlp retornou payload invalido")
    picked = _pick_first(info)
    title = picked.get("title") or "Sem titulo"
    duration = picked.get("duration")
    webpage_url = picked.get("webpage_url") or picked.get("original_url") or picked.get("url")
    if not isinstance(webpage_url, str) or not webpage_url:
        raise YouTubeResolveError("yt-dlp nao retornou URL reproduzivel")
    duration_ms = int(duration * 1000) if isinstance(duration, (int, float)) else None
    return ResolvedTrack(
        provider="youtube",
        track_url=webpage_url,
        title=str(title),
        artist=picked.get("uploader") or picked.get("channel") or picked.get("artist"),
        duration_ms=duration_ms,
        thumbnail=_thumbnail(picked),
        webpage_url=webpage_url,
    )


async def resolve_youtube(query: str) -> ResolvedTrack:
    query = (query or "").strip()
    if not query:
        raise YouTubeResolveError("consulta vazia")
    return await asyncio.to_thread(_extract_sync, query)
