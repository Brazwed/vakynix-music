"""Unit tests for filhas.music.voice.url_utils and package integration."""

from __future__ import annotations

import unittest

from filhas.music.queue_model import QueuedTrack, detect_source_type
from filhas.music.voice import (
    compute_music_status,
    is_playlist_url,
    normalize_url,
    playlist_identifier,
    to_lavalink_identifier,
)


class UrlUtilsTests(unittest.TestCase):
    def test_normalize_url_empty_and_passthrough(self) -> None:
        self.assertEqual(normalize_url(""), "")
        self.assertEqual(
            normalize_url("https://example.com/audio.mp3"),
            "https://example.com/audio.mp3",
        )

    def test_normalize_url_converts_music_youtube(self) -> None:
        url = "https://music.youtube.com/watch?v=dQw4w9WgXcQ"
        normalized = normalize_url(url)
        self.assertEqual(normalized, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_normalize_url_strips_auto_radio_rd_mix(self) -> None:
        vid = "dQw4w9WgXcQ"
        url = f"https://www.youtube.com/watch?v={vid}&list=RD{vid}&index=1&start_radio=1"
        normalized = normalize_url(url)
        self.assertEqual(normalized, f"https://www.youtube.com/watch?v={vid}")

    def test_normalize_url_preserves_explicit_playlist(self) -> None:
        url = "https://www.youtube.com/watch?v=abc12345678&list=PL1234567890abcdef"
        normalized = normalize_url(url)
        self.assertIn("list=PL1234567890abcdef", normalized)
        self.assertIn("v=abc12345678", normalized)

    def test_normalize_url_youtu_be_and_shorts(self) -> None:
        url_short = "https://youtu.be/dQw4w9WgXcQ?list=RDdQw4w9WgXcQ"
        self.assertEqual(normalize_url(url_short), "https://youtu.be/dQw4w9WgXcQ")

        url_shorts = "https://www.youtube.com/shorts/dQw4w9WgXcQ?list=RDdQw4w9WgXcQ"
        self.assertEqual(normalize_url(url_shorts), "https://www.youtube.com/shorts/dQw4w9WgXcQ")

    def test_playlist_identifier_spotify_passthrough(self) -> None:
        spotify_uri = "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"
        spotify_url = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
        spotify_album = "https://open.spotify.com/album/37i9dQZF1DXcBWIGoYBM5M"

        self.assertEqual(playlist_identifier(spotify_uri), spotify_uri)
        self.assertEqual(playlist_identifier(spotify_url), spotify_url)
        self.assertEqual(playlist_identifier(spotify_album), spotify_album)

    def test_playlist_identifier_youtube(self) -> None:
        url = "https://www.youtube.com/watch?v=abc12345678&list=PL1234567890abcdef"
        expected = "https://www.youtube.com/playlist?list=PL1234567890abcdef"
        self.assertEqual(playlist_identifier(url), expected)

    def test_to_lavalink_identifier(self) -> None:
        self.assertEqual(to_lavalink_identifier(""), "")
        self.assertEqual(to_lavalink_identifier("spotify:track:123"), "spotify:track:123")
        self.assertEqual(to_lavalink_identifier("spsearch:coldplay"), "spsearch:coldplay")
        self.assertEqual(to_lavalink_identifier("ytsearch:daft punk"), "ytsearch:daft punk")
        self.assertEqual(to_lavalink_identifier("daft punk"), "ytsearch:daft punk")
        self.assertEqual(
            to_lavalink_identifier("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )

    def test_is_playlist_url(self) -> None:
        self.assertFalse(is_playlist_url(""))
        self.assertFalse(is_playlist_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(is_playlist_url("https://www.youtube.com/watch?v=1&start_radio=1"))
        self.assertTrue(is_playlist_url("https://open.spotify.com/playlist/abc"))
        self.assertTrue(is_playlist_url("https://open.spotify.com/album/abc"))
        self.assertTrue(is_playlist_url("spotify:playlist:abc"))
        self.assertTrue(is_playlist_url("spotify:album:abc"))
        self.assertTrue(is_playlist_url("https://www.youtube.com/playlist?list=PL123"))

    def test_compute_music_status(self) -> None:
        self.assertEqual(
            compute_music_status(voice_connected=True, has_current=True, is_paused=False),
            "playing",
        )
        self.assertEqual(
            compute_music_status(voice_connected=True, has_current=True, is_paused=True),
            "paused",
        )
        self.assertEqual(
            compute_music_status(voice_connected=True, has_current=False, is_paused=False),
            "idle",
        )
        self.assertEqual(
            compute_music_status(voice_connected=False, has_current=False, is_paused=False),
            "inactive",
        )

    def test_package_lazy_import_child_music_controller(self) -> None:
        from filhas.music.voice import ChildMusicController, make_default_state

        self.assertIsNotNone(ChildMusicController)
        default_state = make_default_state()
        self.assertEqual(default_state.get("status"), "alive")

    def test_queue_model_fixes(self) -> None:
        track = QueuedTrack(
            track_url="https://www.streamradio.org/live/stream.mp3",
            track_meta={},
        )
        data = track.to_dict()
        self.assertEqual(data["track_meta"]["title"], "streamradio.org/live/stream.mp3")

        self.assertEqual(
            detect_source_type(query="https://www.youtube.com/watch?v=123&list=OLAK5uy_something"),
            "playlist",
        )
        self.assertEqual(
            detect_source_type(query="https://www.youtube.com/watch?v=123&list=FL12345"),
            "playlist",
        )


if __name__ == "__main__":
    unittest.main()
