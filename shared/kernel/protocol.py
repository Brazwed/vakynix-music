"""Shared protocol between mother bot and child bots.

The mother authenticates every command with HMAC-SHA256 over a canonical
string. The child validates the MAC, refuses mismatches, and refuses any
command whose (guild_id, channel_id) does not match the session it is
currently bound to.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

HMAC_MAX_AGE_SECONDS = 30
HMAC_MAX_FUTURE_SKEW_SECONDS = 2


def canonical_payload(payload: Mapping[str, Any]) -> str:
    """Serialize every command field except its signature deterministically."""
    unsigned = {str(key): value for key, value in payload.items() if key != "hmac"}
    return json.dumps(
        unsigned,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def compute_hmac(secret: str, payload: Mapping[str, Any]) -> str:
    """Sign the complete command payload, excluding only ``hmac`` itself."""
    canonical = canonical_payload(payload)
    return hmac.new(secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_hmac(secret: str, payload: Mapping[str, Any]) -> bool:
    """Verify a complete command payload and reject expired signatures."""
    try:
        ts = int(payload.get("timestamp") or 0)
        expected = str(payload.get("hmac") or "")
        actual = compute_hmac(secret, payload)
    except (TypeError, ValueError, OverflowError):
        return False
    if ts <= 0:
        return False
    now = time.time()
    if ts > now + HMAC_MAX_FUTURE_SKEW_SECONDS or now - ts > HMAC_MAX_AGE_SECONDS:
        return False
    return secrets.compare_digest(actual, expected)


def sign_payload(secret: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Set a fresh timestamp and signature on an arbitrary command payload."""
    try:
        timestamp = int(payload.get("timestamp") or 0)
    except (TypeError, ValueError):
        timestamp = 0
    if timestamp <= 0:
        timestamp = int(time.time())
    payload["timestamp"] = timestamp
    payload["hmac"] = compute_hmac(secret, payload)
    return payload


def make_nonce() -> str:
    return secrets.token_urlsafe(16)


def make_cmd_id() -> str:
    return secrets.token_hex(8)


@dataclass
class Cmd:
    """Base for any mãe→filho command.

    The HMAC is computed by the mother over the canonical string and
    embedded in the payload. The child recomputes and verifies.
    """

    cmd_id: str
    guild_id: int
    channel_id: int
    user_id: int
    nonce: str
    hmac: str = ""
    action: str = ""
    timestamp: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PlayCmd(Cmd):
    action: str = "play"
    track_url: str = ""
    track_meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class QueueAddCmd(Cmd):
    action: str = "queue_add"
    track_url: str = ""
    track_meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class PlaylistAddCmd(Cmd):
    action: str = "playlist_add"
    playlist_name: str = ""
    tracks: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SkipCmd(Cmd):
    action: str = "skip"


@dataclass
class PauseCmd(Cmd):
    action: str = "pause"


@dataclass
class ResumeCmd(Cmd):
    action: str = "resume"


@dataclass
class LeaveCmd(Cmd):
    action: str = "leave"


@dataclass
class QueueRemoveCmd(Cmd):
    action: str = "queue_remove"
    position: int = 0


@dataclass
class QueueClearCmd(Cmd):
    action: str = "queue_clear"


@dataclass
class NowPlayingCmd(Cmd):
    action: str = "nowplaying"


@dataclass
class ReconnectCmd(Cmd):
    action: str = "reconnect"


@dataclass
class StopCmd(Cmd):
    action: str = "stop"


@dataclass
class LoopCmd(Cmd):
    action: str = "loop"
    mode: str = "off"


@dataclass
class UnbindCmd(Cmd):
    action: str = "unbind"


def sign_cmd(secret: str, cmd: Cmd) -> Cmd:
    """Compute and set the HMAC on a command in place. Returns the same cmd."""
    payload = sign_payload(secret, cmd.to_dict())
    cmd.timestamp = int(payload["timestamp"])
    cmd.hmac = str(payload["hmac"])
    return cmd
