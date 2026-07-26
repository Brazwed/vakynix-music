from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class LoggingAssetsTests(unittest.TestCase):
    def test_vps_units_write_to_separate_journal_identifiers(self) -> None:
        deploy = ROOT / "deploy" / "systemd"
        mother = (deploy / "bot-mae-filhas-mae.service").read_text(encoding="utf-8")
        child = (deploy / "bot-mae-filhas-child@.service").read_text(encoding="utf-8")

        self.assertIn("StandardOutput=journal", mother)
        self.assertIn("StandardError=journal", mother)
        self.assertIn("SyslogIdentifier=bot-mae-filhas-mae", mother)
        self.assertIn("SyslogIdentifier=bot-mae-filhas-child-%i", child)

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
