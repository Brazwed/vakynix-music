from __future__ import annotations

import importlib
import sys
import types
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
FILHAS = ROOT / "filhas"
SHARED = ROOT / "shared"


@dataclass(frozen=True)
class FakeLavalinkTrack:
    encoded: str
    info: dict
    plugin_info: dict
    user_data: dict


class FakeLavalink:
    def __init__(self) -> None:
        self.first_track_calls: list[str] = []
        self.play_calls: list[tuple[int, str]] = []

    async def first_track(self, identifier: str) -> FakeLavalinkTrack:
        self.first_track_calls.append(identifier)
        return FakeLavalinkTrack(
            encoded=f"encoded:{identifier}",
            info={"title": identifier, "author": "YouTube"},
            plugin_info={},
            user_data={},
        )

    async def play(self, guild_id: int, encoded_track: str, **_kwargs) -> dict:
        self.play_calls.append((guild_id, encoded_track))
        return {"track": encoded_track}


def _load_controller_module():
    """Load the controller with lightweight Discord/database stand-ins."""
    for name in tuple(sys.modules):
        if name == "music" or name.startswith("music."):
            sys.modules.pop(name)

    nextcord = types.ModuleType("nextcord")
    nextcord.VoiceProtocol = type("VoiceProtocol", (), {})
    nextcord.errors = types.SimpleNamespace(ClientException=RuntimeError)
    sys.modules["nextcord"] = nextcord

    lavalink_client = types.ModuleType("music.lavalink_client")
    lavalink_client.LavalinkClient = object
    lavalink_client.LavalinkError = type("LavalinkError", (RuntimeError,), {})
    lavalink_client.LavalinkTrack = FakeLavalinkTrack
    sys.modules["music.lavalink_client"] = lavalink_client

    database = types.ModuleType("kernel.database")
    database.MUSIC_CHILD_IDLE = "idle"
    database.MUSIC_CHILD_PLAYING = "playing"
    database.MUSIC_CHILD_RESERVED = "reserved"

    async def noop(*_args, **_kwargs):
        return None

    for name in (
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
    ):
        setattr(database, name, noop)
    sys.modules["kernel.database"] = database

    sys.path.insert(0, str(SHARED))
    sys.path.insert(0, str(FILHAS))
    return importlib.import_module("music.child_voice")


CHILD_VOICE = _load_controller_module()
ChildMusicController = CHILD_VOICE.ChildMusicController
ChildMusicError = CHILD_VOICE.ChildMusicError
QueuedTrack = importlib.import_module("music.queue_model").QueuedTrack


class SpotifyPlaylistControllerTests(unittest.IsolatedAsyncioTestCase):
    def make_controller(self) -> tuple[object, FakeLavalink]:
        lavalink = FakeLavalink()
        controller = ChildMusicController(object(), lavalink, state={}, child_id="miku")
        controller.ensure_voice = AsyncMock()
        controller.sync_presence = AsyncMock()
        controller._db_update_track = AsyncMock()
        controller._db_sync_queue = AsyncMock()
        return controller, lavalink

    @staticmethod
    def payload(*titles: str) -> dict:
        return {
            "guild_id": 1,
            "channel_id": 2,
            "user_id": 3,
            "playlist_name": "Spotify playlist",
            "tracks": [
                {
                    "track_url": f"ytsearch:{title}",
                    "track_meta": {"title": title, "author": "Artist", "duration_ms": 120_000},
                }
                for title in titles
            ],
        }

    def test_youtube_video_link_drops_clean_auto_radio_parameters(self) -> None:
        url = "https://www.youtube.com/watch?v=78aBsqmXdk4&list=RD78aBsqmXdk4&start_radio=1"

        normalized = ChildMusicController._normalize_url(url)

        self.assertEqual("https://www.youtube.com/watch?v=78aBsqmXdk4", normalized)
        self.assertFalse(ChildMusicController._is_playlist_url(normalized))

    def test_youtube_video_link_drops_dirty_auto_radio_parameters(self) -> None:
        url = "https://www.youtube.com/watch?v=78aBsqmXdk4&list=RD78aBsqmXdk4&start_radio=1&pp=ygUHbWMgcG96ZaAHAdIHCQmjCwGHKiGM7w%3D%3D"

        normalized = ChildMusicController._normalize_url(url)

        self.assertEqual(
            "https://www.youtube.com/watch?v=78aBsqmXdk4&pp=ygUHbWMgcG96ZaAHAdIHCQmjCwGHKiGM7w%3D%3D",
            normalized,
        )
        self.assertFalse(ChildMusicController._is_playlist_url(normalized))

    def test_youtube_short_link_drops_mix_parameters(self) -> None:
        url = "https://youtu.be/abc123?list=RDabc123&start_radio=1"

        normalized = ChildMusicController._normalize_url(url)

        self.assertEqual("https://youtu.be/abc123", normalized)
        self.assertFalse(ChildMusicController._is_playlist_url(normalized))

    def test_explicit_youtube_playlist_remains_a_playlist(self) -> None:
        url = "https://www.youtube.com/watch?v=ueElsoR2v0U&list=PLWpzdTueIsEM&pp=sAgC"

        self.assertEqual(url, ChildMusicController._normalize_url(url))
        self.assertTrue(ChildMusicController._is_playlist_url(url))

    def test_youtube_mix_remains_a_playlist(self) -> None:
        url = "https://www.youtube.com/watch?v=-Tc8Qs3Yjm8&list=RDGMEMFDHdtbQF5jLxlUZMleBN_wVM-Tc8Qs3Yjm8&start_radio=1"

        self.assertEqual(url, ChildMusicController._normalize_url(url))
        self.assertTrue(ChildMusicController._is_playlist_url(url))

    def test_youtube_music_playlist_remains_a_playlist(self) -> None:
        url = "https://music.youtube.com/playlist?list=PLWpzdTueIsEM&si=4_x8gHTSpma2BEjL"

        normalized = ChildMusicController._normalize_url(url)

        self.assertEqual(
            "https://www.youtube.com/playlist?list=PLWpzdTueIsEM&si=4_x8gHTSpma2BEjL",
            normalized,
        )
        self.assertTrue(ChildMusicController._is_playlist_url(normalized))

    def test_youtube_album_playlist_remains_a_playlist(self) -> None:
        url = "https://www.youtube.com/watch?v=abc123&list=OLAK5uy_example"

        self.assertEqual(url, ChildMusicController._normalize_url(url))
        self.assertTrue(ChildMusicController._is_playlist_url(url))

    def test_youtube_music_single_remains_a_single_video(self) -> None:
        url = "https://music.youtube.com/watch?v=IqTqtI7Y2fA&si=m3_59oQKYeBeUKVu"

        normalized = ChildMusicController._normalize_url(url)

        self.assertEqual(
            "https://www.youtube.com/watch?v=IqTqtI7Y2fA&si=m3_59oQKYeBeUKVu",
            normalized,
        )
        self.assertFalse(ChildMusicController._is_playlist_url(normalized))

    def test_voice_participants_use_controller_cache(self) -> None:
        controller, _lavalink = self.make_controller()
        controller._active_guilds.add(1)
        guild = SimpleNamespace(id=1)
        channel = SimpleNamespace(
            id=2,
            guild=guild,
            members=[
                SimpleNamespace(id=10, bot=False),
                SimpleNamespace(id=20, bot=True),
            ],
        )

        self.assertTrue(controller._cache_voice_channel_members(1, channel))
        humans, bots, unknown, seen = controller._voice_state_participants(guild, 2)

        self.assertEqual({10}, humans)
        self.assertEqual({20}, bots)
        self.assertEqual(set(), unknown)
        self.assertTrue(seen)

        controller._update_voice_participant(
            SimpleNamespace(id=10, bot=False),
            SimpleNamespace(channel=channel),
            SimpleNamespace(channel=None),
        )
        humans, bots, unknown, seen = controller._voice_state_participants(guild, 2)
        self.assertEqual(set(), humans)
        self.assertEqual({20}, bots)
        self.assertEqual(set(), unknown)
        self.assertTrue(seen)

    async def test_idle_guild_starts_first_track_and_persists_once(self) -> None:
        controller, lavalink = self.make_controller()

        result = await controller.playlist_add(self.payload("first", "second", "third"))

        self.assertFalse(result["queued"])
        self.assertEqual("ytsearch:first", controller._current_track[1].track_url)
        self.assertEqual(
            ["ytsearch:second", "ytsearch:third"],
            [track.track_url for track in controller._queue(1).up_next()],
        )
        self.assertEqual([(1, "encoded:ytsearch:first")], lavalink.play_calls)
        controller._db_sync_queue.assert_awaited_once_with(1, 2)

    async def test_active_guild_appends_batch_without_replacing_current_track(self) -> None:
        controller, lavalink = self.make_controller()
        queue = controller._queue(1)
        current = QueuedTrack("ytsearch:current", {"title": "current"})
        queue.set_playing(current)
        queue.append(QueuedTrack("ytsearch:already-queued", {"title": "already queued"}))
        controller._current_track[1] = current
        controller._active_guilds.add(1)

        result = await controller.playlist_add(self.payload("spotify-one", "spotify-two"))

        self.assertTrue(result["queued"])
        self.assertIs(current, controller._current_track[1])
        self.assertEqual(
            ["ytsearch:already-queued", "ytsearch:spotify-one", "ytsearch:spotify-two"],
            [track.track_url for track in queue.up_next()],
        )
        self.assertEqual([], lavalink.play_calls)
        controller.ensure_voice.assert_not_awaited()
        controller._db_sync_queue.assert_awaited_once_with(1, 2)

    async def test_active_queue_limit_rejects_batch_without_persisting(self) -> None:
        controller, _lavalink = self.make_controller()
        controller._queue_max_size_cached = 1
        queue = controller._queue(1)
        current = QueuedTrack("ytsearch:current", {"title": "current"})
        queue.set_playing(current)
        queue.append(QueuedTrack("ytsearch:full", {"title": "full"}))
        controller._current_track[1] = current

        with self.assertRaises(ChildMusicError):
            await controller.playlist_add(self.payload("spotify-one"))

        self.assertEqual(["ytsearch:full"], [track.track_url for track in queue.up_next()])
        controller._db_sync_queue.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
