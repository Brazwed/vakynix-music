from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class LoggingAssetsTests(unittest.TestCase):
    def test_deploy_systemd_unit_manages_compose_stack(self) -> None:
        deploy = ROOT / "deploy" / "systemd"
        service = (deploy / "vakynix-music.service").read_text(encoding="utf-8")

        self.assertIn("Requires=docker.service", service)
        self.assertIn("ExecStart=/usr/bin/docker compose --profile children up -d", service)
        self.assertIn("ExecStop=/usr/bin/docker compose --profile children down", service)
        self.assertIn("WantedBy=multi-user.target", service)

        # Assegura que as units legadas fora do Docker não existam mais
        self.assertFalse((deploy / "bot-mae-filhas-mae.service").exists())
        self.assertFalse((deploy / "bot-mae-filhas-child@.service").exists())

    def test_deploy_backup_and_restore_scripts(self) -> None:
        scripts = ROOT / "deploy" / "scripts"
        backup = (scripts / "backup-db.sh").read_text(encoding="utf-8")
        restore = (scripts / "restore-db.sh").read_text(encoding="utf-8")

        self.assertIn("set -euo pipefail", backup)
        self.assertIn("pg_dump", backup)
        self.assertIn("gzip", backup)

        self.assertIn("set -euo pipefail", restore)
        self.assertIn("psql", restore)

    def test_lavalink_request_logging_is_disabled_by_default(self) -> None:
        config = (ROOT / "lavalink" / "application.yml").read_text(encoding="utf-8")

        self.assertIn("request:\n    enabled: false", config)
        self.assertIn("includeHeaders: false", config)
        self.assertIn("includePayload: false", config)

    def test_mother_logger_uses_rotation(self) -> None:
        logger_source = (ROOT / "shared" / "utils" / "logger.py").read_text(encoding="utf-8")

        self.assertIn("RotatingFileHandler", logger_source)
        self.assertIn("maxBytes=10 * 1024 * 1024", logger_source)
        self.assertIn("backupCount=10", logger_source)


if __name__ == "__main__":
    unittest.main()
