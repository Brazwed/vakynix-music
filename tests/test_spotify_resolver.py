from __future__ import annotations

import asyncio
import os
import sys
import time
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
try:
    import aiohttp  # noqa: F401
except ModuleNotFoundError:
    AIOHTTP_AVAILABLE = False
    spotify_resolver = None
else:
    AIOHTTP_AVAILABLE = True
    resolver_spec = spec_from_file_location("spotify_resolver_test", ROOT / "mae" / "music" / "spotify_resolver.py")
    assert resolver_spec is not None and resolver_spec.loader is not None
    spotify_resolver = module_from_spec(resolver_spec)
    sys.modules[resolver_spec.name] = spotify_resolver
    resolver_spec.loader.exec_module(spotify_resolver)


class FakeResponse:
    def __init__(self, status: int, *, headers: dict[str, str] | None = None, body: dict | None = None) -> None:
        self.status = status
        self.headers = headers or {}
        self._body = body or {}

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, *_args) -> None:
        return None

    async def json(self) -> dict:
        return self._body

    async def text(self) -> str:
        return "error"


class FakeSession:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = responses
        self.calls = 0
        self.last_post_kwargs: dict = {}

    def get(self, *_args, **_kwargs) -> FakeResponse:
        self.calls += 1
        return self.responses.pop(0)

    def post(self, *_args, **kwargs) -> FakeResponse:
        self.calls += 1
        self.last_post_kwargs = kwargs
        return self.responses.pop(0)


@unittest.skipUnless(AIOHTTP_AVAILABLE, "aiohttp is required for Spotify resolver tests")
class SpotifyResolverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        spotify_resolver._TOKEN_CACHE.clear()
        spotify_resolver._TOKEN_CACHE.update(access_token="token", expires_at=time.time() + 3600)

    def tearDown(self) -> None:
        spotify_resolver._TOKEN_CACHE.clear()

    async def test_rate_limit_retries_after_retry_after(self) -> None:
        session = FakeSession([
            FakeResponse(429, headers={"Retry-After": "2"}),
            FakeResponse(200, body={"id": "track"}),
        ])

        with patch.object(spotify_resolver.asyncio, "sleep", new=AsyncMock()) as sleep:
            result = await spotify_resolver._api_get("tracks/track", session)

        self.assertEqual({"id": "track"}, result)
        self.assertEqual(2, session.calls)
        sleep.assert_awaited_once_with(2)

    async def test_not_found_has_a_specific_error(self) -> None:
        session = FakeSession([FakeResponse(404)])

        with self.assertRaisesRegex(spotify_resolver.SpotifyResolveError, "HTTP 404"):
            await spotify_resolver._api_get("tracks/missing", session)

    async def test_timeout_has_a_specific_error(self) -> None:
        class TimeoutSession:
            def get(self, *_args, **_kwargs):
                raise asyncio.TimeoutError

        with self.assertRaisesRegex(spotify_resolver.SpotifyResolveError, "demorou para responder"):
            await spotify_resolver._api_get("tracks/slow", TimeoutSession())

    def test_error_messages_are_specific(self) -> None:
        self.assertEqual(
            "O link do Spotify nao foi encontrado. Verifique o link e tente novamente.",
            spotify_resolver.spotify_error_message(spotify_resolver.SpotifyResolveError("HTTP 404")),
        )
        self.assertEqual(
            "Spotify limitou temporariamente as requisicoes. Tente novamente em 3 segundos.",
            spotify_resolver.spotify_error_message(
                spotify_resolver.SpotifyResolveError(
                    "Spotify limitou temporariamente as requisicoes. Tente novamente em 3 segundos."
                )
            ),
        )
        self.assertEqual(
            "O Spotify demorou para responder. Tente novamente em instantes.",
            spotify_resolver.spotify_error_message(spotify_resolver.SpotifyResolveError("Spotify demorou para responder")),
        )

    async def test_token_rate_limit_retries_after_retry_after(self) -> None:
        spotify_resolver._TOKEN_CACHE.clear()
        session = FakeSession([
            FakeResponse(429, headers={"Retry-After": "3"}),
            FakeResponse(200, body={"access_token": "new-token", "expires_in": 3600}),
        ])

        with (
            patch.dict(os.environ, {"SPOTIFY_CLIENT_ID": "client", "SPOTIFY_CLIENT_SECRET": "secret"}),
            patch.object(spotify_resolver.asyncio, "sleep", new=AsyncMock()) as sleep,
        ):
            token = await spotify_resolver._get_token(session)

        self.assertEqual("new-token", token)
        self.assertEqual(2, session.calls)
        self.assertEqual(
            aiohttp.BasicAuth("client", "secret").encode(),
            session.last_post_kwargs["headers"]["Authorization"],
        )
        self.assertNotIn("auth", session.last_post_kwargs)
        sleep.assert_awaited_once_with(3)
