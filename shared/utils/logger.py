import logging
import os
import re
import sys
from collections.abc import Mapping
from logging.handlers import RotatingFileHandler


_SECRET_VALUE = r"[^\s'\"}\]]+"
_SECRET_FIELDS = (
    r"authorization",
    r"bot[_-]?bridge[_-]?secret",
    r"filho[_-]?secret",
    r"child[_-]?secret",
    r"x[_-]?child[_-]?secret",
    r"hmac",
    r"session[_-]?secret",
    r"discord[_-]?bot[_-]?token",
    r"discord[_-]?token",
    r"bot[_-]?token",
    r"discord[_-]?client[_-]?secret",
    r"youtube[_-]?api[_-]?key",
    r"password",
    r"api[_-]?key",
    r"database[_-]?url",
)
_SECRET_FIELD_RE = re.compile(rf"(?i)^(?:{'|'.join(_SECRET_FIELDS)})$")


def _secret_field_pattern(field: str) -> re.Pattern:
    return re.compile(
        rf"(?i)(?P<prefix>['\"]?{field}['\"]?\s*[:=]\s*['\"]?)"
        rf"(?P<secret>{_SECRET_VALUE})(?P<suffix>['\"]?)"
    )


_SECRET_PATTERNS = (
    re.compile(
        rf"(?i)(?P<prefix>authorization\s*:\s*bearer\s+)"
        rf"(?P<secret>{_SECRET_VALUE})(?P<suffix>['\"]?)"
    ),
    *(_secret_field_pattern(field) for field in _SECRET_FIELDS if field != r"authorization"),
)


def _redact(message: str) -> str:
    for pattern in _SECRET_PATTERNS:
        message = pattern.sub(r"\g<prefix>***REDACTED***\g<suffix>", message)
    return message


def _is_secret_field(field: object) -> bool:
    return isinstance(field, str) and bool(_SECRET_FIELD_RE.fullmatch(field.strip("'\"")))


def _redact_value(value, field: object | None = None):
    if _is_secret_field(field):
        return "***REDACTED***"
    if isinstance(value, str):
        return _redact(value)
    if isinstance(value, Mapping):
        return {key: _redact_value(item, key) for key, item in value.items()}
    if isinstance(value, tuple):
        return tuple(_redact_value(item) for item in value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


class _SecretRedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = _redact(record.msg)
            if record.args:
                record.args = _redact_value(record.args)
        except Exception:
            return True
        return True


class _ComponentFilter(logging.Filter):
    def __init__(self, component: str) -> None:
        super().__init__()
        self._component = component

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "component"):
            record.component = self._component
        return True


def setup_logger(component: str = "mae") -> logging.Logger:
    log_dir = os.getenv("LOG_DIR", "logs")
    os.makedirs(log_dir, exist_ok=True)

    log_format = logging.Formatter(
        "%(asctime)s [%(levelname)s] component=%(component)s logger=%(name)s: %(message)s"
    )

    file_handler = RotatingFileHandler(
        os.path.join(log_dir, f"{component}.log"),
        maxBytes=10 * 1024 * 1024,
        backupCount=10,
        encoding="utf-8",
    )
    file_handler.setFormatter(log_format)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(log_format)

    root = logging.getLogger()
    root.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())

    redaction = _SecretRedactionFilter()
    component_filter = _ComponentFilter(component)
    for handler in (file_handler, console_handler):
        handler.addFilter(redaction)
        handler.addFilter(component_filter)

    if not any(getattr(handler, "_vakynix_handler", False) for handler in root.handlers):
        file_handler._vakynix_handler = True
        console_handler._vakynix_handler = True
        root.addHandler(file_handler)
        root.addHandler(console_handler)

    return logging.getLogger("VakynixBot")
