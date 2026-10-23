from __future__ import annotations

import sys
import json
import tempfile
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from shared.kernel.child_config import (
    is_placeholder_child_secret,
    load_children_from_json,
    validate_child_listener,
    validate_child_transport,
)
from shared.kernel.protocol import Cmd, PlayCmd, PlaylistAddCmd, sign_cmd, sign_payload, verify_hmac
from mae.music.rate_limit import SlidingWindowLimiter
from shared.kernel.spotify_urls import is_spotify_playlist_url

schema_spec = spec_from_file_location(
    "music_schema",
    ROOT / "shared" / "kernel" / "database" / "schema.py",
)
assert schema_spec is not None and schema_spec.loader is not None
schema_module = module_from_spec(schema_spec)
schema_spec.loader.exec_module(schema_module)
MIGRATIONS = schema_module.MIGRATIONS
POST_MIGRATION_INDEXES_SQL = schema_module.POST_MIGRATION_INDEXES_SQL
SCHEMA_SQL = schema_module.SCHEMA_SQL


class SharedSecurityTests(unittest.TestCase):
    def test_spotify_playlist_urls_are_identified(self) -> None:
        self.assertTrue(is_spotify_playlist_url("https://open.spotify.com/playlist/6DErKyoWXv4voSq0MAKgFu"))
        self.assertTrue(is_spotify_playlist_url("spotify:playlist:6DErKyoWXv4voSq0MAKgFu"))
        self.assertFalse(is_spotify_playlist_url("https://open.spotify.com/album/6DErKyoWXv4voSq0MAKgFu"))

    def test_hmac_covers_track_url_and_metadata(self) -> None:
        command = PlayCmd(
            cmd_id="command-id",
            guild_id=1,
            channel_id=2,
            user_id=3,
            nonce="nonce",
            track_url="https://example.test/original",
            track_meta={"title": "Original"},
        )
        sign_cmd("a" * 32, command)
        payload = command.to_dict()

        self.assertTrue(verify_hmac("a" * 32, payload))

        payload["track_url"] = "https://example.test/tampered"
        self.assertFalse(verify_hmac("a" * 32, payload))

    def test_hmac_covers_bind_options_added_after_command_creation(self) -> None:
        payload = Cmd(
            cmd_id="bind-id",
            guild_id=1,
            channel_id=2,
            user_id=0,
            nonce="nonce",
            action="bind",
        ).to_dict()
        payload["require_active"] = True
        sign_payload("b" * 32, payload)

        self.assertTrue(verify_hmac("b" * 32, payload))
        payload["require_active"] = False
        self.assertFalse(verify_hmac("b" * 32, payload))

    def test_hmac_covers_every_playlist_batch_item(self) -> None:
        command = PlaylistAddCmd(
            cmd_id="playlist-id",
            guild_id=1,
            channel_id=2,
            user_id=3,
            nonce="nonce",
            playlist_name="Playlist do Spotify",
            tracks=[
                {
                    "track_url": "ytsearch:first artist",
                    "track_meta": {"title": "First", "duration_ms": 120_000},
                },
                {
                    "track_url": "ytsearch:second artist",
                    "track_meta": {"title": "Second", "duration_ms": 180_000},
                },
            ],
        )
        sign_cmd("c" * 32, command)
        payload = command.to_dict()

        self.assertTrue(verify_hmac("c" * 32, payload))
        payload["tracks"][1]["track_url"] = "ytsearch:tampered"
        self.assertFalse(verify_hmac("c" * 32, payload))

    def test_example_and_short_secrets_are_rejected(self) -> None:
        self.assertTrue(is_placeholder_child_secret("REPLACE_WITH_A_UNIQUE_HMAC_SECRET"))
        self.assertTrue(is_placeholder_child_secret("REPLACE_WITH_A_UNIQUE_RANDOM_HMAC_SECRET_OF_32_CHARS_MINIMUM"))
        self.assertTrue(is_placeholder_child_secret("short-secret"))
        self.assertFalse(is_placeholder_child_secret("x" * 32))

        # Valida que ambos os arquivos de exemplo possuem JSON valido e placeholders reconhecidos
        for example_file in ["music_children.docker.example.json", "music_children.example.json"]:
            path = ROOT / "data" / example_file
            content = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(content, list)
            self.assertGreater(len(content), 0)
            for item in content:
                self.assertTrue(is_placeholder_child_secret(item["secret"]))

    def test_invalid_child_ports_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            validate_child_transport("miku", host="127.0.0.1", port=0)
        with self.assertRaises(ValueError):
            validate_child_transport("miku", host="127.0.0.1", port=65536)
        with self.assertRaises(ValueError):
            validate_child_transport("miku", host="127.0.0.1", port=8002.5)
        with self.assertRaises(ValueError):
            validate_child_transport("miku", host="127.0.0.1", port=True)

    def test_child_listener_must_be_loopback(self) -> None:
        validate_child_listener("127.0.0.1", 8002)
        with self.assertRaises(ValueError):
            validate_child_listener("0.0.0.0", 8002)

    def test_duplicate_child_ids_are_rejected(self) -> None:
        children = [
            {
                "id": "miku",
                "host": "127.0.0.1",
                "port": 8002,
                "secret": "a" * 32,
            },
            {
                "id": "miku",
                "host": "127.0.0.1",
                "port": 8004,
                "secret": "b" * 32,
            },
        ]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json") as handle:
            json.dump(children, handle)
            handle.flush()
            with self.assertRaises(ValueError):
                load_children_from_json(handle.name)

    def test_rate_limiter_can_check_without_consuming_a_slot(self) -> None:
        limiter = SlidingWindowLimiter(limit=1, window_seconds=60, now=lambda: 1.0)
        self.assertTrue(limiter.can_allow("user"))
        self.assertTrue(limiter.can_allow("user"))
        self.assertTrue(limiter.allow("user"))
        self.assertFalse(limiter.can_allow("user"))

    def test_rate_limiter_keeps_default_behavior_after_cleanup(self) -> None:
        limiter = SlidingWindowLimiter(limit=1, window_seconds=60, now=lambda: 1.0)
        for index in range(1001):
            self.assertTrue(limiter.allow(f"user-{index}"))
        self.assertTrue(limiter.allow("new-user"))

    def test_music_schema_keeps_versioned_migrations(self) -> None:
        migration_names = [name for name, _sql in MIGRATIONS]
        self.assertEqual(
            migration_names,
            [
                "001_add_loop_mode",
                "002_queue_status_source_type",
                "003_add_music_queue_fk",
                "004_add_music_queue_check_constraints",
                "005_reconcile_music_queue_fk",
            ],
        )
        self.assertIn("idx_music_queue_status", POST_MIGRATION_INDEXES_SQL)
        self.assertNotIn("idx_music_queue_status", SCHEMA_SQL)


if __name__ == "__main__":
    unittest.main()
