"""Shared child configuration — read from data/music_children.json.

Used by both the mother (dispatcher, scavenger) and child workers.
This module has no dependency on mother-side code.
"""

from __future__ import annotations

import json
import os
import ipaddress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
CHILDREN_JSON_PATH = Path(os.getenv("MUSIC_CHILDREN_CONFIG_PATH", str(_PROJECT_ROOT / "data" / "music_children.json")))

_PLACEHOLDER_SECRET_VALUES = {"changeme", "change-me", "placeholder", "secret", "test"}
_MIN_CHILD_SECRET_LENGTH = 32


@dataclass(frozen=True)
class ChildConfig:
    id: str
    display_name: str
    application_id: str
    invite_permissions: str
    host: str
    port: int
    secret: str
    discord_token: str
    scheme: str = "http"
    base_url: str | None = None


@dataclass(frozen=True)
class ChildEndpoint:
    id: str
    host: str
    port: int
    secret: str
    scheme: str = "http"
    base_url: str | None = None


def _strip_ipv6_brackets(host: str) -> str:
    host = host.strip()
    if host.startswith("[") and host.endswith("]"):
        return host[1:-1]
    return host


def is_loopback_child_host(host: str) -> bool:
    normalized = _strip_ipv6_brackets(host).lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _parse_port(value: object, *, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} deve ser uma porta inteira")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{field} deve ser uma porta inteira")
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} deve ser uma porta inteira") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"{field} deve estar entre 1 e 65535")
    return port


def _is_unspecified_destination_host(host: str) -> bool:
    normalized = _strip_ipv6_brackets(host).lower()
    try:
        return ipaddress.ip_address(normalized).is_unspecified
    except ValueError:
        return False


def is_placeholder_child_secret(secret: str) -> bool:
    value = secret.strip()
    lowered = value.lower()
    return (
        not value
        or lowered.startswith(("changeme", "replace", "example", "your-", "your_"))
        or lowered in _PLACEHOLDER_SECRET_VALUES
        or len(value) < _MIN_CHILD_SECRET_LENGTH
    )


def _normalize_scheme(raw: str | None) -> str:
    scheme = (raw or "http").strip().lower() or "http"
    if scheme not in {"http", "https"}:
        raise ValueError("scheme deve ser 'http' ou 'https'")
    return scheme


def _normalize_base_url(raw: str | None) -> tuple[str | None, str | None]:
    base_url = (raw or "").strip()
    if not base_url:
        return None, None
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("base_url deve usar scheme 'http' ou 'https'")
    if not parsed.hostname:
        raise ValueError("base_url deve conter host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("base_url possui porta invalida") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("base_url possui porta fora do intervalo permitido")
    if parsed.username or parsed.password:
        raise ValueError("base_url nao pode conter usuario ou senha")
    if parsed.query or parsed.fragment:
        raise ValueError("base_url nao pode conter query string ou fragmento")
    return base_url.rstrip("/"), parsed.hostname


def validate_child_transport(
    child_id: str,
    *,
    host: str,
    port: int,
    scheme: str = "http",
    base_url: str | None = None,
) -> None:
    _parse_port(port, field="porta da filha")
    base, base_host = _normalize_base_url(base_url)
    if base is not None:
        parsed = urlparse(base)
        effective_scheme = parsed.scheme
        effective_host = base_host or ""
    else:
        effective_scheme = _normalize_scheme(scheme)
        effective_host = host.strip()
    prefix = f"filha {child_id!r}: " if child_id else ""
    if _is_unspecified_destination_host(effective_host):
        raise ValueError(f"{prefix}host de destino wildcard nao e permitido para child endpoint")
    if (
        effective_scheme == "http"
        and not is_loopback_child_host(effective_host)
        and os.getenv("ALLOW_INSECURE_CHILD_HTTP", "0") != "1"
    ):
        raise ValueError(
            f"{prefix}http para host nao-loopback rejeitado; use https ou tunel local/loopback"
        )


def validate_child_listener(host: str, port: int) -> int:
    """Allow the child HTTP server to bind only to a local interface.

    Remote HTTPS access must terminate at a proxy configured through ``base_url``;
    the worker itself only serves plaintext HTTP.
    """
    normalized_port = _parse_port(port, field="porta da filha")
    if (
        not is_loopback_child_host(host)
        and os.getenv("ALLOW_NON_LOOPBACK_CHILD_LISTENER", "0") != "1"
    ):
        raise ValueError("a filha deve escutar apenas em host loopback; use um proxy HTTPS para acesso remoto")
    return normalized_port


def _format_host_for_url(host: str) -> str:
    normalized = host.strip()
    if ":" in normalized and not normalized.startswith("["):
        return f"[{normalized}]"
    return normalized


def child_endpoint_base_url(child: ChildConfig | ChildEndpoint) -> str:
    validate_child_transport(
        child.id,
        host=child.host,
        port=child.port,
        scheme=child.scheme,
        base_url=child.base_url,
    )
    base_url, _host = _normalize_base_url(child.base_url)
    if base_url is not None:
        return base_url
    return f"{_normalize_scheme(child.scheme)}://{_format_host_for_url(child.host)}:{int(child.port)}"


def _ensure_unique_child_secrets(children: list[ChildConfig] | list[ChildEndpoint]) -> None:
    seen_secrets: dict[str, str] = {}
    seen_ids: set[str] = set()
    for child in children:
        if child.id in seen_ids:
            raise ValueError(f"duplicate child id detected: {child.id!r}")
        seen_ids.add(child.id)
        previous = seen_secrets.get(child.secret)
        if previous is not None:
            raise ValueError(
                f"duplicate child HMAC secret detected between child {previous!r} and child {child.id!r}"
            )
        seen_secrets[child.secret] = child.id


def _resolve_entry(entry: dict, *, require_token: bool = False) -> ChildConfig | None:
    cid = str(entry.get("id", "")).strip()
    if not cid:
        return None
    host = str(entry.get("host", "127.0.0.1"))
    port = _parse_port(entry.get("port", 0), field=f"filha {cid!r}.port")
    secret = str(entry.get("secret", "")).strip()
    scheme = _normalize_scheme(str(entry.get("scheme", "http")))
    base_url = str(entry.get("base_url", "")).strip() or None
    display_name = str(entry.get("display_name", cid))
    application_id = str(entry.get("application_id") or entry.get("client_id") or "").strip()
    invite_permissions = str(entry.get("invite_permissions", "")).strip()

    token_env = str(entry.get("discord_token_env", ""))
    token = os.environ.get(token_env, "").strip() if token_env else str(entry.get("discord_token", ""))

    if is_placeholder_child_secret(secret):
        raise ValueError(
            f"filha {cid!r}: secret invalido; use um valor aleatorio com pelo menos "
            f"{_MIN_CHILD_SECRET_LENGTH} caracteres"
        )
    validate_child_transport(cid, host=host, port=port, scheme=scheme, base_url=base_url)
    if require_token and (not token or token.startswith("CHANGEME")):
        raise ValueError(f"filha {cid!r}: discord_token_env={token_env!r} resolveu para token vazio ou CHANGEME")

    return ChildConfig(
        id=cid,
        display_name=display_name,
        application_id=application_id,
        invite_permissions=invite_permissions,
        host=host,
        port=port,
        secret=secret,
        discord_token=token,
        scheme=scheme,
        base_url=base_url,
    )


def _parse_children_json(path: Path, *, require_token: bool = False) -> list[ChildConfig]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as fp:
        entries = json.load(fp)
    if not isinstance(entries, list):
        raise ValueError(f"{path} deve conter uma lista JSON")
    out: list[ChildConfig] = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"{path}[{i}] nao e objeto")
        cfg = _resolve_entry(entry, require_token=require_token)
        if cfg is not None:
            out.append(cfg)
    _ensure_unique_child_secrets(out)
    return out


def load_children_from_json(path: str | Path | None = None, *, require_token: bool = False) -> list[ChildConfig]:
    p = Path(path) if path is not None else CHILDREN_JSON_PATH
    return _parse_children_json(p, require_token=require_token)


def get_child_config(child_id: str, path: str | Path | None = None) -> ChildConfig | None:
    configs = load_children_from_json(path, require_token=False)
    for cfg in configs:
        if cfg.id == child_id:
            if not cfg.discord_token or cfg.discord_token.startswith("CHANGEME"):
                raise ValueError(
                    f"filha {child_id!r}: discord_token_env resolveu para token vazio ou CHANGEME"
                )
            return cfg
    return None


def load_children_endpoints(path: str | Path | None = None) -> list[ChildEndpoint]:
    """Load ChildEndpoint list from JSON file, falling back to env var."""
    configs = load_children_from_json(path)
    if configs:
        return [
            ChildEndpoint(
                id=c.id,
                host=c.host,
                port=c.port,
                secret=c.secret,
                scheme=c.scheme,
                base_url=c.base_url,
            )
            for c in configs
        ]
    return _load_children_from_env()


def _load_children_from_env(env_var: str = "MUSIC_CHILDREN") -> list[ChildEndpoint]:
    raw = os.environ.get(env_var)
    if not raw:
        return []
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"MUSIC_CHILDREN invalido (JSON esperado): {exc}") from exc
    if not isinstance(entries, list):
        raise ValueError("MUSIC_CHILDREN deve ser uma lista de objetos")
    out: list[ChildEndpoint] = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"MUSIC_CHILDREN[{i}] nao e objeto")
        try:
            cid = str(entry["id"])
            host = str(entry["host"])
            port = _parse_port(entry["port"], field=f"MUSIC_CHILDREN[{i}].port")
            secret_env = str(entry["secret_env"])
        except KeyError as exc:
            raise ValueError(f"MUSIC_CHILDREN[{i}] sem campo {exc}") from exc
        scheme = _normalize_scheme(str(entry.get("scheme", "http")))
        base_url = str(entry.get("base_url", "")).strip() or None
        secret = os.environ.get(secret_env, "").strip()
        if is_placeholder_child_secret(secret):
            raise ValueError(
                f"MUSIC_CHILDREN[{i}].secret_env={secret_env!r} nao definido, placeholder "
                f"ou menor que {_MIN_CHILD_SECRET_LENGTH} caracteres"
            )
        validate_child_transport(cid, host=host, port=port, scheme=scheme, base_url=base_url)
        out.append(ChildEndpoint(id=cid, host=host, port=port, secret=secret, scheme=scheme, base_url=base_url))
    _ensure_unique_child_secrets(out)
    return out
