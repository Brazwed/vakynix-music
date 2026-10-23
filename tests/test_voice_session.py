"""Unit tests for GuildVoiceSession domain entity and controller integration."""

from __future__ import annotations

import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

# Ensure nextcord and asyncpg stubs are present if not installed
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

if "asyncpg" not in sys.modules:
    sys.modules["asyncpg"] = types.ModuleType("asyncpg")

from filhas.music.child_voice import ChildMusicController
from filhas.music.queue_model import QueuedTrack
from filhas.music.voice import GuildVoiceSession


class VoiceSessionTests(unittest.TestCase):
    def test_session_initial_state(self) -> None:
        session = GuildVoiceSession(guild_id=123)
        self.assertEqual(session.guild_id, 123)
        self.assertEqual(session.status, "inactive")
        self.assertFalse(session.has_current)
        self.assertFalse(session.is_active)
        self.assertIsNone(session.current_track)
        self.assertEqual(len(session.queue.all_tracks()), 0)

    def test_session_set_playing(self) -> None:
        session = GuildVoiceSession(guild_id=123)
        track = QueuedTrack(track_url="https://example.com/song.mp3", track_meta={"title": "Song"})
        session.set_playing(track, position_ms=5000)

        self.assertTrue(session.has_current)
        self.assertTrue(session.is_active)
        self.assertEqual(session.status, "playing")
        self.assertEqual(session.position_ms, 5000)
        self.assertFalse(session.is_paused)
        self.assertIs(session.current_track, track)
        self.assertEqual(track.status, "playing")
        self.assertIs(session.queue.current(), track)

    def test_session_pause_and_resume(self) -> None:
        session = GuildVoiceSession(guild_id=123)
        track = QueuedTrack(track_url="https://example.com/song.mp3")
        session.set_playing(track)
        self.assertEqual(session.status, "playing")

        session.is_paused = True
        self.assertEqual(session.status, "paused")

        session.is_paused = False
        self.assertEqual(session.status, "playing")

    def test_session_idle_status(self) -> None:
        session = GuildVoiceSession(guild_id=123)
        session.mark_active(channel_id=456)
        self.assertEqual(session.status, "idle")

    def test_session_clear_current_track(self) -> None:
        session = GuildVoiceSession(guild_id=123)
        track = QueuedTrack(track_url="https://example.com/song.mp3")
        session.set_playing(track, position_ms=1000)
        session.is_paused = True

        session.clear_current_track()
        self.assertIsNone(session.current_track)
        self.assertEqual(session.position_ms, 0)
        self.assertFalse(session.is_paused)

    def test_session_reset_runtime_state(self) -> None:
        session = GuildVoiceSession(guild_id=123)
        track = QueuedTrack(track_url="https://example.com/song.mp3")
        session.set_playing(track)
        session.channel_id = 456
        session.loop_mode = "track"
        session.grace_until = 12345.0
        session.idle_since = 100.0

        session.reset_runtime_state(clear_queue=True, clear_grace=True)
        self.assertFalse(session.is_active)
        self.assertIsNone(session.channel_id)
        self.assertIsNone(session.current_track)
        self.assertEqual(session.loop_mode, "off")
        self.assertEqual(session.grace_until, 0.0)
        self.assertIsNone(session.idle_since)
        self.assertEqual(len(session.queue.all_tracks()), 0)

    def test_controller_session_integration(self) -> None:
        bot = SimpleNamespace(voice_clients=[], user=SimpleNamespace(id=999))
        lavalink = object()
        controller = ChildMusicController(bot, lavalink, state={}, child_id="miku")

        session = controller.get_session(42)
        self.assertEqual(session.guild_id, 42)
        # Verify SessionQueue is shared identically between controller and session
        self.assertIs(session.queue, controller._queue(42))

        # Drop runtime state in controller and verify session reset
        session.mark_active(channel_id=99)
        controller._drop_runtime_state(42, clear_queue=True)
        self.assertNotIn(42, controller._active_guilds)


if __name__ == "__main__":
    unittest.main()
