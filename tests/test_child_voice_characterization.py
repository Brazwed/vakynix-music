"""Characterization tests for ChildMusicController using in-memory fakes.

These tests pin down existing runtime behavior (transitions, deduplication,
locks, timers, and failure cascades) without real Discord, Lavalink, or PostgreSQL
connections, running deterministically in under 0.2s.
"""

from __future__ import annotations

import asyncio
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

# Ensure nextcord stub is present if nextcord is not installed in the environment
if "nextcord" not in sys.modules:
    fake_nextcord = types.ModuleType("nextcord")

    class _VoiceProtocol:
        def __init__(self, client: object, channel: object) -> None:
            self.client = client
            self.channel = channel

    fake_nextcord.VoiceProtocol = _VoiceProtocol
    fake_nextcord.errors = types.SimpleNamespace(ClientException=RuntimeError)
    fake_nextcord.Status = types.SimpleNamespace(idle="idle", dnd="dnd", online="online")
    fake_nextcord.Game = lambda name: types.SimpleNamespace(name=name)
    sys.modules["nextcord"] = fake_nextcord

# Ensure asyncpg stub is present if asyncpg is not installed
if "asyncpg" not in sys.modules:
    sys.modules["asyncpg"] = types.ModuleType("asyncpg")

DB_FUNCS = (
    "clear_music_session",
    "clear_music_queue",
    "get_music_queue",
    "get_music_session",
    "list_music_sessions_for_child",
    "mark_music_queue_orphaned",
    "move_music_session_channel",
    "sync_music_queue_snapshot",
    "update_music_track",
    "update_music_tracks_batch",
)

from filhas.music.child_voice import ChildMusicController, LavalinkVoiceProtocol
from filhas.music.lavalink_client import LavalinkError, LavalinkTrack
from filhas.music.queue_model import QueuedTrack


class FakeLavalink:
    """In-memory Lavalink client for deterministic controller testing."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.fail_all = False
        self.play_gate: asyncio.Event | None = None
        self.play_entered = asyncio.Event()

    async def first_track(self, identifier: str) -> LavalinkTrack:
        self.calls.append(("first_track", identifier))
        if self.fail_all:
            raise LavalinkError("scripted failure")
        return LavalinkTrack(
            encoded=f"enc:{identifier}",
            info={"title": identifier},
            plugin_info={},
            user_data={},
        )

    async def play(self, guild_id: int, encoded: str, **_kw: object) -> dict:
        self.calls.append(("play", guild_id, encoded))
        self.play_entered.set()
        if self.play_gate is not None:
            await self.play_gate.wait()
        return {}

    async def stop(self, guild_id: int) -> None:
        self.calls.append(("stop", guild_id))

    async def destroy_player(self, guild_id: int) -> None:
        self.calls.append(("destroy", guild_id))

    async def pause(self, guild_id: int, paused: bool = True) -> None:
        self.calls.append(("pause", guild_id, paused))

    def plays(self) -> list[str]:
        return [c[2] for c in self.calls if c[0] == "play"]


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class ChildVoiceCharacterizationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.mock_db: dict[str, AsyncMock] = {}
        for name in DB_FUNCS:
            mock = AsyncMock(return_value=[] if name == "list_music_sessions_for_child" else None)
            self.mock_db[name] = mock
            patcher = patch(f"filhas.music.child_voice.{name}", mock)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.lavalink = FakeLavalink()
        self.bot = SimpleNamespace(
            voice_clients=[],
            user=SimpleNamespace(id=999),
        )
        self.c = ChildMusicController(self.bot, self.lavalink, state={}, child_id="miku")

    def seed(self, urls: list[str], *, gid: int = 1, ch: int = 2, playing: int = 0) -> list[QueuedTrack]:
        tracks = [QueuedTrack(u, {"title": u}) for u in urls]
        sq = self.c._queue(gid)
        for t in tracks:
            sq.append(t)
        sq.set_playing(tracks[playing])
        self.c._current_track[gid] = tracks[playing]
        self.c._active_guilds.add(gid)
        self.c._channel_map[gid] = ch
        return tracks

    @staticmethod
    def url(n: str | int) -> str:
        return f"https://example.test/{n}"

    def statuses(self, gid: int = 1) -> list[str]:
        return [t.status for t in self.c._queue(gid).all_tracks()]

    # --- on_track_end ---------------------------------------------------
    async def test_finished_autoplays_next_and_persists(self) -> None:
        _a, b, _c = self.seed([self.url("a"), self.url("b"), self.url("c")])

        await self.c.on_track_end(1, "finished")

        self.assertEqual(["played", "playing", "queued"], self.statuses())
        self.assertIs(b, self.c._current_track[1])
        self.assertEqual([f"enc:{self.url('b')}"], self.lavalink.plays())
        snapshot = self.mock_db["sync_music_queue_snapshot"].await_args.args[2]
        self.assertEqual(["played", "playing", "queued"], [t["status"] for t in snapshot])
        self.mock_db["update_music_track"].assert_awaited()

    async def test_finished_on_last_track_stops_player_and_starts_idle_timer(self) -> None:
        self.seed([self.url("a")])

        await self.c.on_track_end(1, "finished")

        self.assertIsNone(self.c._current_track.get(1))
        self.assertIn(("stop", 1), self.lavalink.calls)
        self.assertIn(1, self.c._empty_queue_since)
        self.assertIn(1, self.c._active_guilds)
        self.assertNotIn(("destroy", 1), self.lavalink.calls)

    async def test_replaced_reason_is_ignored(self) -> None:
        self.seed([self.url("a"), self.url("b")])

        await self.c.on_track_end(1, "replaced")

        self.assertEqual(["playing", "queued"], self.statuses())
        self.assertEqual([], self.lavalink.calls)

    async def test_duplicate_track_end_within_100ms_is_dropped(self) -> None:
        self.seed([self.url("a"), self.url("b"), self.url("c")])

        await self.c.on_track_end(1, "finished")
        await self.c.on_track_end(1, "finished")
        self.assertEqual(["played", "playing", "queued"], self.statuses())

        self.c._track_end_seen[1] -= 1.0
        await self.c.on_track_end(1, "finished")
        self.assertEqual(["played", "played", "playing"], self.statuses())

    async def test_loop_track_replays_same_track(self) -> None:
        a, _b = self.seed([self.url("a"), self.url("b")])
        self.c._loop_mode[1] = "track"
        self.c._position_ms[1] = 12_345

        await self.c.on_track_end(1, "finished")

        self.assertIs(a, self.c._current_track[1])
        self.assertEqual(["playing", "queued"], self.statuses())
        self.assertEqual(0, self.c._position_ms[1])
        self.assertEqual([f"enc:{self.url('a')}"], self.lavalink.plays())

    async def test_loop_track_replay_failure_marks_track_skipped_and_moves_on(self) -> None:
        a, _b = self.seed([self.url("a"), self.url("b")])
        self.c._loop_mode[1] = "track"
        self.lavalink.fail_all = True

        await self.c.on_track_end(1, "finished")

        self.assertEqual("skipped", a.status)
        self.assertEqual(2, sum(1 for c in self.lavalink.calls if c[0] == "first_track"))
        self.assertNotIn(1, self.c._active_guilds)

    async def test_failure_cascade_skips_broken_tracks_then_leaves(self) -> None:
        self.seed([self.url("a"), self.url("b"), self.url("c")])
        self.lavalink.fail_all = True

        await self.c.on_track_end(1, "finished")

        self.assertEqual(2, sum(1 for c in self.lavalink.calls if c[0] == "first_track"))
        self.assertIn(("destroy", 1), self.lavalink.calls)
        self.assertNotIn(1, self.c._active_guilds)
        self.mock_db["clear_music_queue"].assert_awaited()
        self.mock_db["clear_music_session"].assert_awaited()

    async def test_failure_cascade_is_bounded_by_max_consecutive_failures(self) -> None:
        self.seed([self.url(i) for i in range(20)])
        self.lavalink.fail_all = True

        await self.c.on_track_end(1, "finished")

        tried = sum(1 for c in self.lavalink.calls if c[0] == "first_track")
        self.assertEqual(self.c.MAX_CONSECUTIVE_FAILURES + 1, tried)
        self.assertNotIn(1, self.c._active_guilds)

    # --- skip -----------------------------------------------------------
    async def test_skip_moves_to_next_track(self) -> None:
        self.seed([self.url("a"), self.url("b")])

        result = await self.c.skip({"guild_id": 1})

        self.assertTrue(result["ok"])
        self.assertEqual(["skipped", "playing"], self.statuses())
        self.assertEqual([f"enc:{self.url('b')}"], self.lavalink.plays())

    # --- lock discipline (deterministic) --------------------------------
    async def test_commands_on_same_guild_are_serialized_by_the_lock(self) -> None:
        self.seed([self.url("a"), self.url("b"), self.url("c")])
        self.lavalink.play_gate = asyncio.Event()

        first = asyncio.create_task(self.c.on_track_end(1, "finished"))
        await asyncio.wait_for(self.lavalink.play_entered.wait(), 1)
        second = asyncio.create_task(self.c.skip({"guild_id": 1}))
        for _ in range(20):
            await asyncio.sleep(0)

        self.assertFalse(second.done())
        self.assertEqual([f"enc:{self.url('b')}"], self.lavalink.plays())

        self.lavalink.play_gate.set()
        await asyncio.wait_for(asyncio.gather(first, second), 1)

        self.assertEqual([f"enc:{self.url('b')}", f"enc:{self.url('c')}"], self.lavalink.plays())
        self.assertEqual(["played", "skipped", "playing"], self.statuses())

    async def test_different_guilds_do_not_block_each_other(self) -> None:
        self.seed([self.url("a"), self.url("b")], gid=1, ch=2)
        self.seed([self.url("x"), self.url("y")], gid=10, ch=20)
        self.lavalink.play_gate = asyncio.Event()

        blocked = asyncio.create_task(self.c.on_track_end(1, "finished"))
        await asyncio.wait_for(self.lavalink.play_entered.wait(), 1)
        other = asyncio.create_task(self.c.pause({"guild_id": 10}))
        result = await asyncio.wait_for(other, 1)

        self.assertTrue(result["is_paused"])
        self.lavalink.play_gate.set()
        await blocked

    # --- voice handshake (Discord side) ---------------------------------
    async def test_voice_protocol_pushes_voice_once_both_halves_arrive_in_any_order(self) -> None:
        for order in (("state", "server"), ("server", "state")):
            with self.subTest(order=order):
                guild = SimpleNamespace(id=1, change_voice_state=AsyncMock())
                channel = SimpleNamespace(id=2, guild=guild)
                controller = SimpleNamespace(
                    update_voice=AsyncMock(),
                    register_protocol=lambda *a: None,
                    unregister_protocol=lambda *a: None,
                )
                proto = LavalinkVoiceProtocol(object(), channel, controller)
                steps = {
                    "state": lambda: proto.on_voice_state_update({"session_id": "sess"}),
                    "server": lambda: proto.on_voice_server_update(
                        {"token": "tok", "endpoint": "ep", "guild_id": 1}
                    ),
                }
                await steps[order[0]]()
                controller.update_voice.assert_not_awaited()
                await steps[order[1]]()
                controller.update_voice.assert_awaited_once_with(
                    1, channel_id=2, token="tok", endpoint="ep", session_id="sess"
                )
                await proto.wait_voice_ready(0.1)

    # --- timers: auto-leave with a fake clock ---------------------------
    async def test_empty_queue_auto_leave_fires_only_after_idle_window(self) -> None:
        self.c._active_guilds.add(1)
        self.c._channel_map[1] = 2
        clock = FakeClock()
        with patch.object(asyncio.get_running_loop(), "time", clock):
            await self.c.check_auto_leave(30)
            clock.now = 29.0
            await self.c.check_auto_leave(30)
            self.assertIn(1, self.c._active_guilds)
            clock.now = 31.0
            await self.c.check_auto_leave(30)

        self.assertNotIn(1, self.c._active_guilds)
        self.assertIn(("destroy", 1), self.lavalink.calls)


if __name__ == "__main__":
    unittest.main()
