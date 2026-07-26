from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SpotifyPlaylistAssetsTests(unittest.TestCase):
    def test_resolver_reuses_injected_session_and_caps_pages(self) -> None:
        resolver_source = (ROOT / "mae" / "music" / "spotify_resolver.py").read_text(encoding="utf-8")

        self.assertIn("async with _spotify_session(session) as http_session", resolver_source)
        self.assertIn("return items[:max_items]", resolver_source)
        self.assertIn("_MAX_SPOTIFY_TRACKS = 500", resolver_source)

    def test_batch_route_and_child_handler_are_present(self) -> None:
        server_source = (ROOT / "filhas" / "music" / "child_server.py").read_text(encoding="utf-8")
        controller_source = (ROOT / "filhas" / "music" / "child_voice.py").read_text(encoding="utf-8")

        self.assertIn('app.router.add_post("/v1/cmd/playlist_add", _cmd_handler)', server_source)
        self.assertIn('"playlist_add": self.playlist_add', controller_source)
        self.assertIn("MUSIC_SPOTIFY_PLAYLIST_MAX_TRACKS", controller_source)


if __name__ == "__main__":
    unittest.main()
