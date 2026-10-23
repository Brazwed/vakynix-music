from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAVALINK = ROOT / "lavalink"


class LavalinkAssetsTests(unittest.TestCase):
    def test_runtime_assets_are_present_and_loopback_only(self) -> None:
        compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        config = (LAVALINK / "application.yml").read_text(encoding="utf-8")

        self.assertTrue((ROOT / ".env.example").is_file())
        self.assertFalse((LAVALINK / "docker-compose.yml").exists())
        self.assertFalse((LAVALINK / ".env.example").exists())
        self.assertIn("postgres:16-alpine", compose)
        self.assertIn("postgres-data:/var/lib/postgresql/data", compose)
        self.assertIn("image: ghcr.io/lavalink-devs/lavalink:4.2.2-alpine", compose)
        self.assertIn("image: deploy-yt-cipher:1e1fd8e", compose)
        self.assertIn("https://github.com/kikkia/yt-cipher.git#1e1fd8e2f34ca90cf23545be72e46307bd3d3d2a", compose)
        self.assertIn('OVERRIDE_PLAYER_VARIANT: "IAS"', compose)
        self.assertNotIn("deploy-yt-cipher:latest", compose)
        self.assertIn("condition: service_started", compose)
        self.assertIn("SPRING_CONFIG_ADDITIONAL_LOCATION", compose)
        self.assertIn("youtube-oauth.yml", compose)
        self.assertIn("cpus: ${POSTGRES_CPUS:-1.0}", compose)
        self.assertIn("cpus: ${LAVALINK_CPUS:-2.0}", compose)
        self.assertIn("cpus: ${YT_CIPHER_CPUS:-1.0}", compose)

        self.assertTrue(
            "youtube-plugin:1.18.2" in config
            or "youtube-plugin:2be8e542d3f6f178e048dca565892684c2e40177" in config
        )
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
