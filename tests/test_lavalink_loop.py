import asyncio
import sys
import unittest
from unittest.mock import MagicMock, patch

for _mod in ["nextcord", "nextcord.ext", "nextcord.ext.commands", "dotenv", "asyncpg"]:
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()
from filhas.main import _lavalink_loop


class _ClosedClient:
    session_id = None

    async def connect_websocket(self, *, resume_session_id=None):
        return object()

    async def events(self, websocket):
        if False:
            yield {}


class LavalinkReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_clean_websocket_close_enters_retry_backoff(self):
        stop = asyncio.Event()
        state = {"lavalink_connected": True}
        client = _ClosedClient()
        wait_calls = []

        async def stop_after_backoff(awaitable, *, timeout):
            wait_calls.append(timeout)
            stop.set()
            return await awaitable

        with patch("filhas.main.asyncio.wait_for", new=stop_after_backoff):
            await _lavalink_loop(client, state, stop)

        self.assertFalse(state["lavalink_connected"])
        self.assertEqual(wait_calls, [5])


if __name__ == "__main__":
    unittest.main()
