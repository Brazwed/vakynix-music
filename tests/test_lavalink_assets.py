from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAVALINK = ROOT / "lavalink"


class LavalinkAssetsTests(unittest.TestCase):
    def test_runtime_assets_are_present_and_loopback_only(self) -> None:
        compose = (LAVALINK / "docker-compose.yml").read_text(encoding="utf-8")
        config = (LAVALINK / "application.yml").read_text(encoding="utf-8")

        self.assertTrue((LAVALINK / ".env.example").is_file())
        self.assertIn("container_name: vakynix-postgree-music", compose)
        self.assertIn("postgres:16-alpine", compose)
        self.assertIn("127.0.0.1:5433:5432", compose)
        self.assertIn("postgres-data:/var/lib/postgresql/data", compose)
        self.assertIn("POSTGRES_PASSWORD_FILE: /run/secrets/postgres_password", compose)
        self.assertIn("image: deploy-yt-cipher:latest", compose)
        self.assertIn("condition: service_started", compose)
        self.assertIn("SPRING_CONFIG_ADDITIONAL_LOCATION", compose)
        self.assertIn("youtube-oauth.yml", compose)
        self.assertIn("127.0.0.1:2333:2333", compose)
        self.assertIn("127.0.0.1:8001:8001", compose)
        self.assertIn("youtube-plugin:1.18.1", config)
        self.assertIn("TVHTML5_SIMPLY", config)
        self.assertIn("bufferDurationMs: 1200", config)
        self.assertIn('url: "http://yt-cipher:8001"', config)

    def test_runtime_config_contains_only_environment_secret_references(self) -> None:
        config = (LAVALINK / "application.yml").read_text(encoding="utf-8")

        self.assertIn('password: "${LAVALINK_PASSWORD}"', config)
        self.assertIn('password: "${YT_CIPHER_PASSWORD}"', config)
        self.assertNotIn("YOUTUBE_OAUTH_REFRESH_TOKEN", config)
        self.assertNotIn("SPOTIFY_CLIENT_SECRET", config)
        self.assertIn("oauth:\n      enabled: true", config)


if __name__ == "__main__":
    unittest.main()
