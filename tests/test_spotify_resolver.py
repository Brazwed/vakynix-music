from __future__ import annotations

import asyncio
import sys
import time
import types
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
if "aiohttp" not in sys.modules:
    aiohttp = types.ModuleType("aiohttp")
    aiohttp.ClientError = Exception
    aiohttp.ClientSession = object
    aiohttp.ClientTimeout = lambda **kwargs: kwargs
    sys.modules["aiohttp"] = aiohttp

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

    def get(self, *_args, **_kwargs) -> FakeResponse:
        self.calls += 1
        return self.responses.pop(0)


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
