"""HTTP server a child bot exposes for the mother to call.

Endpoints (M0: health check + heartbeat only):
    GET  /v1/health      → {status, child_id, current_load, active_guilds, guilds, lavalink_connected}
    GET  /v1/voice_state → detailed voice state per active guild
    POST /v1/heartbeat   → {ok, server_time}
    POST /v1/cmd/play    → receives PlayCmd (M0: returns 501 not_implemented)
    POST /v1/cmd/queue_add
    POST /v1/cmd/queue_get
    POST /v1/cmd/queue_remove
    POST /v1/cmd/queue_clear
    POST /v1/cmd/nowplaying
    POST /v1/cmd/skip
    POST /v1/cmd/pause
    POST /v1/cmd/resume
    POST /v1/cmd/leave

Authentication:
    /v1/health and /v1/heartbeat: X-Child-Secret header (constant-time compared)
    /v1/cmd/*: HMAC over canonical string (see protocol.py)

The (guild_id, channel_id) in any /v1/cmd must match the session this child
is currently bound to. Otherwise 403 ROUTING_MISMATCH.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any

from aiohttp import web

from shared.kernel.child_config import validate_child_listener
from shared.kernel.protocol import HMAC_MAX_AGE_SECONDS, verify_hmac
from filhas.music.child_voice import make_default_state

logger = logging.getLogger("VakynixBot")

COMMAND_CACHE_MAX_ITEMS = 2048

_K_CONFIG = web.AppKey("config", dict)
_K_STATE = web.AppKey("state", dict)
_K_COMMAND_CACHE = web.AppKey("command_cache", dict)
_K_COMMAND_LOCKS = web.AppKey("command_locks", dict)
_K_CONTROLLER = web.AppKey("controller", Any)
_K_RATE_LIMITER = web.AppKey("rate_limiter", Any)
_PARSED_BODY_KEY = "_parsed_body"


class _LocalSlidingWindowRateLimiter:
    def __init__(self, max_requests: int, window_seconds: float = 60.0):
        self.max_requests = int(max_requests)
        self.window_seconds = float(window_seconds)
        self._hits: dict[str, list[float]] = {}
        self._lock = asyncio.Lock()

    async def is_allowed(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        async with self._lock:
            hits = [hit for hit in self._hits.get(key, []) if hit >= cutoff]
            if len(hits) >= self.max_requests:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            return True


def _command_key(cmd_id: str, nonce: str) -> str:
    return f"{cmd_id}:{nonce}"


def _command_cache(request: web.Request) -> dict[str, dict[str, Any]]:
    return request.app[_K_COMMAND_CACHE]


def _command_locks(request: web.Request) -> dict[str, dict[str, Any]]:
    return request.app[_K_COMMAND_LOCKS]


def _prune_command_cache(cache: dict[str, dict[str, Any]], now: float) -> None:
    expires_before = now - HMAC_MAX_AGE_SECONDS
    for key, item in list(cache.items()):
        if float(item.get("seen_at", 0)) < expires_before:
            cache.pop(key, None)
    while len(cache) > COMMAND_CACHE_MAX_ITEMS:
        cache.pop(next(iter(cache)), None)


def _prune_command_locks(locks: dict[str, dict[str, Any]], now: float) -> None:
    expires_before = now - HMAC_MAX_AGE_SECONDS
    for key, item in list(locks.items()):
        lock = item.get("lock")
        if float(item.get("seen_at", 0)) < expires_before and not lock.locked():
            locks.pop(key, None)
    while len(locks) > COMMAND_CACHE_MAX_ITEMS:
        key, item = next(iter(locks.items()))
        lock = item.get("lock")
        if lock.locked():
            break
        locks.pop(key, None)


def _command_lock(request: web.Request, cmd_id: str, nonce: str) -> asyncio.Lock:
    now = time.time()
    locks = _command_locks(request)
    _prune_command_locks(locks, now)
    key = _command_key(cmd_id, nonce)
    item = locks.get(key)
    if item is None:
        item = {"seen_at": now, "lock": asyncio.Lock()}
        locks[key] = item
    else:
        item["seen_at"] = now
    return item["lock"]


def _cached_command_response(request: web.Request, cmd_id: str, nonce: str) -> dict[str, Any] | None:
    now = time.time()
    cache = _command_cache(request)
    _prune_command_cache(cache, now)
    key = _command_key(cmd_id, nonce)
    item = cache.get(key)
    if item is None:
        return None
    body = dict(item["body"])
    body["replayed"] = True
    return body


def _store_command_response(request: web.Request, cmd_id: str, nonce: str, body: dict[str, Any]) -> None:
    cache = _command_cache(request)
    cache[_command_key(cmd_id, nonce)] = {"seen_at": time.time(), "body": dict(body)}


def _unauthorized() -> web.Response:
    return web.json_response({"error": "unauthorized"}, status=401)


def _bad_request(msg: str) -> web.Response:
    return web.json_response({"error": msg}, status=400)


def _routing_mismatch() -> web.Response:
    return web.json_response(
        {"error": "routing_mismatch", "detail": "command guild/channel does not match this child's bound session"},
        status=403,
    )


def _channel_mismatch() -> web.Response:
    return web.json_response(
        {"error": "channel_mismatch", "detail": "command channel does not match this child's active voice channel"},
        status=403,
    )


def _not_implemented(action: str) -> web.Response:
    return web.json_response(
        {"error": "not_implemented", "detail": f"action {action!r} will be wired in M1"},
        status=501,
    )


def _server_error(msg: str) -> web.Response:
    return web.json_response({"error": "child_controller_failed", "detail": msg}, status=500)


def _rate_limited() -> web.Response:
    return web.json_response({"error": "rate_limited"}, status=429)


def _client_origin(request: web.Request) -> str:
    return f"peer:{getattr(request, 'remote', None) or 'unknown'}"


def _route_class(path: str) -> str:
    if path == "/v1/health":
        return "health"
    if path in ("/v1/heartbeat", "/v1/internal/bind"):
        return "control"
    if path == "/v1/voice_state":
        return "query"
    if path.startswith("/v1/cmd/"):
        return "cmd"
    return "other"


@web.middleware
async def _rate_limit_middleware(request: web.Request, handler) -> web.StreamResponse:
    rc = _route_class(request.path)
    if rc == "health":
        return await handler(request)
    limiter = request.app.get(_K_RATE_LIMITER)
    if limiter is None:
        return await handler(request)
    origin = _client_origin(request)
    key_parts = [rc, origin]
    if rc == "cmd":
        guild_id = request.query.get("guild_id")
        if guild_id is None and request.can_read_body and request.body_exists:
            try:
                body = await request.json()
                request[_PARSED_BODY_KEY] = body
                if isinstance(body, dict) and "guild_id" in body:
                    guild_id = str(body["guild_id"])
            except Exception:
                pass
        if guild_id:
            key_parts.append(guild_id)
    key = ":".join(key_parts)
    if not await limiter.is_allowed(key):
        logger.warning("Rate limit (%s) excedido no child para %s em %s", rc, origin, request.path)
        return _rate_limited()
    return await handler(request)


def _check_secret(request: web.Request) -> bool:
    try:
        expected = request.app[_K_CONFIG]["secret"]
    except (KeyError, TypeError, AttributeError):
        return False
    provided = request.headers.get("X-Child-Secret", "")
    return secrets.compare_digest(provided, expected)


def _check_hmac(request: web.Request, payload: dict) -> tuple[bool, str]:
    cfg = request.app[_K_CONFIG]
    secret = cfg["secret"]
    try:
        command_fields = (
            str(payload["cmd_id"]),
            int(payload["guild_id"]),
            int(payload["channel_id"]),
            int(payload["user_id"]),
            str(payload.get("action", "")),
            str(payload["nonce"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        return False, f"missing or invalid field: {exc}"
    if not command_fields[0] or not command_fields[4] or not command_fields[5]:
        return False, "missing or invalid command identity"
    if not verify_hmac(secret, payload):
        return False, "invalid signature"
    return True, ""


def _check_scope(request: web.Request, guild_id: int, channel_id: int) -> bool:
    controller = request.app.get(_K_CONTROLLER)
    if controller is None or not controller.has_active_session(guild_id):
        return False
    if hasattr(controller, "active_channel_id"):
        active_channel = controller.active_channel_id(guild_id)
        return active_channel is not None and int(active_channel) == int(channel_id)
    return True


def _health_payload(request: web.Request) -> dict[str, Any]:
    cfg = request.app[_K_CONFIG]
    state = request.app[_K_STATE]
    controller = request.app.get(_K_CONTROLLER)
    guilds: list[dict[str, Any]] = []
    if controller is not None and hasattr(controller, "active_guild_statuses"):
        guilds = controller.active_guild_statuses()
    active_guild_ids = [g["guild_id"] for g in guilds]
    first = guilds[0] if guilds else {}
    return {
        "status": "busy" if guilds else state.get("status", "alive"),
        "child_id": cfg["child_id"],
        "current_load": len(guilds),
        "active_guilds": active_guild_ids,
        "guilds": guilds,
        "lavalink_connected": state.get("lavalink_connected", False),
        "current_track_url": first.get("current_track_url"),
        "current_track_meta": first.get("current_track_meta"),
        "position_ms": first.get("position_ms", 0),
    }


async def health(request: web.Request) -> web.Response:
    if not _check_secret(request):
        return _unauthorized()
    return web.json_response(_health_payload(request))


async def voice_state(request: web.Request) -> web.Response:
    if not _check_secret(request):
        return _unauthorized()
    payload = _health_payload(request)
    return web.json_response(
        {
            "ok": True,
            "child_id": payload["child_id"],
            "current_load": payload["current_load"],
            "guilds": payload["guilds"],
        }
    )


async def heartbeat(request: web.Request) -> web.Response:
    if not _check_secret(request):
        return _unauthorized()
    state = request.app[_K_STATE]
    state["last_heartbeat_at"] = time.time()
    state["server_time"] = time.time()
    return web.json_response(
        {
            "ok": True,
            "server_time": state["server_time"],
            "child_id": request.app[_K_CONFIG]["child_id"],
        }
    )


async def _cmd_handler(request: web.Request) -> web.Response:
    if not _check_secret(request):
        return _unauthorized()
    payload = request.get(_PARSED_BODY_KEY)
    if payload is None:
        try:
            payload = await request.json()
        except Exception:
            return _bad_request("invalid json")
    if not isinstance(payload, dict):
        return _bad_request("payload must be an object")
    ok, err = _check_hmac(request, payload)
    if not ok:
        logger.warning(f"HMAC falhou em {request.path}: {err}")
        return web.json_response({"error": "hmac_failed", "detail": err}, status=403)
    action = str(payload.get("action", ""))
    expected_action = request.path.rsplit("/", 1)[-1]
    if expected_action != action:
        return _bad_request("route/action mismatch")
    cmd_id = str(payload["cmd_id"])
    nonce = str(payload["nonce"])
    cached = _cached_command_response(request, cmd_id, nonce)
    if cached is not None:
        return web.json_response(cached)
    async with _command_lock(request, cmd_id, nonce):
        cached = _cached_command_response(request, cmd_id, nonce)
        if cached is not None:
            return web.json_response(cached)
        guild_id = int(payload["guild_id"])
        channel_id = int(payload["channel_id"])
        if not _check_scope(request, guild_id, channel_id):
            controller = request.app.get(_K_CONTROLLER)
            active_channel = controller.active_channel_id(guild_id) if controller is not None and hasattr(controller, "active_channel_id") else None
            logger.warning(
                f"CHANNEL_MISMATCH em {request.path}: cmd guild={guild_id} channel={channel_id} "
                f"!= active {active_channel}"
            )
            if active_channel is not None:
                return _channel_mismatch()
            return _routing_mismatch()
        controller = request.app.get(_K_CONTROLLER)
        if controller is None:
            return _not_implemented(action)
        try:
            result = await controller.dispatch(action, payload)
        except RuntimeError as exc:
            logger.warning(f"controller falhou em {request.path}: {exc}")
            return _server_error(str(exc))
        except Exception as exc:
            logger.exception(f"erro inesperado no controller em {request.path}: {exc}")
            return _server_error("erro inesperado no controller")
        _store_command_response(request, cmd_id, nonce, result)
        return web.json_response(result)


async def bind_session(request: web.Request) -> web.Response:
    if not _check_secret(request):
        return _unauthorized()
    try:
        payload = await request.json()
    except Exception:
        return _bad_request("invalid json")
    if not isinstance(payload, dict):
        return _bad_request("payload must be an object")
    try:
        guild_id = int(payload["guild_id"])
        channel_id = int(payload["channel_id"])
        require_active = bool(payload.get("require_active", False))
    except (KeyError, TypeError, ValueError) as exc:
        return _bad_request(f"missing or invalid field: {exc}")
    ok, err = _check_hmac(request, payload)
    if not ok:
        logger.warning(f"HMAC falhou em {request.path}: {err}")
        return web.json_response({"error": "hmac_failed", "detail": err}, status=403)
    if str(payload.get("action", "")) != "bind":
        return _bad_request("route/action mismatch")
    cmd_id = str(payload["cmd_id"])
    nonce = str(payload["nonce"])
    cached = _cached_command_response(request, cmd_id, nonce)
    if cached is not None:
        return web.json_response(cached)
    async with _command_lock(request, cmd_id, nonce):
        cached = _cached_command_response(request, cmd_id, nonce)
        if cached is not None:
            return web.json_response(cached)
        controller = request.app.get(_K_CONTROLLER)
        if controller is not None:
            active_channel = controller.active_channel_id(guild_id) if hasattr(controller, "active_channel_id") else None
            if require_active and active_channel is None:
                return web.json_response(
                    {
                        "error": "stale_session",
                        "detail": "child has no active runtime session for this guild",
                        "guild_id": guild_id,
                        "requested_channel_id": channel_id,
                    },
                    status=409,
                )
            if active_channel is not None and int(active_channel) != channel_id:
                return web.json_response(
                    {
                        "error": "channel_mismatch",
                        "detail": "child already has an active runtime session in another channel",
                        "guild_id": guild_id,
                        "active_channel_id": int(active_channel),
                        "requested_channel_id": channel_id,
                    },
                    status=409,
                )
            if hasattr(controller, "bind_guild"):
                controller.bind_guild(guild_id, channel_id)
                try:
                    await controller.sync_presence()
                except Exception:
                    pass
        response = {
            "ok": True,
            "child_id": request.app[_K_CONFIG]["child_id"],
            "guild_id": guild_id,
            "channel_id": channel_id,
        }
        _store_command_response(request, cmd_id, nonce, response)
        return web.json_response(response)


def build_app(config: dict[str, Any]) -> web.Application:
    """Build the aiohttp app for a child bot.

    ``config`` must include:
        - child_id: str
        - secret: str
    Optional:
        - controller: ChildMusicController — if provided, uses controller.state
        - state: dict — if provided alongside controller, must be the same dict
          as controller.state; if omitted, defaults to controller.state or a
          fresh dict.
    """
    rate_limit = int(config.get("rate_limit_requests", config.get("rate_limit_per_minute", 0)) or 0)
    app = web.Application(middlewares=[_rate_limit_middleware] if rate_limit > 0 else [])
    app[_K_CONFIG] = config
    app[_K_COMMAND_CACHE] = {}
    app[_K_COMMAND_LOCKS] = {}
    if rate_limit > 0:
        app[_K_RATE_LIMITER] = _LocalSlidingWindowRateLimiter(rate_limit, 60.0)
    controller = config.get("controller")
    if controller is not None:
        controller_child_id = str(getattr(controller, "child_id", "")).strip()
        if controller_child_id != str(config["child_id"]):
            raise ValueError("controller child_id deve corresponder ao child_id do servidor")
    if controller is not None:
        app[_K_STATE] = config.get("state") or getattr(controller, "state", None) or make_default_state()
    else:
        app[_K_STATE] = config.get("state") or make_default_state()
    app[_K_CONTROLLER] = controller
    app.router.add_get("/v1/health", health)
    app.router.add_get("/v1/voice_state", voice_state)
    app.router.add_post("/v1/heartbeat", heartbeat)
    app.router.add_post("/v1/cmd/play", _cmd_handler)
    app.router.add_post("/v1/cmd/queue_add", _cmd_handler)
    app.router.add_post("/v1/cmd/playlist_add", _cmd_handler)
    app.router.add_post("/v1/cmd/queue_get", _cmd_handler)
    app.router.add_post("/v1/cmd/queue_remove", _cmd_handler)
    app.router.add_post("/v1/cmd/queue_clear", _cmd_handler)
    app.router.add_post("/v1/cmd/nowplaying", _cmd_handler)
    app.router.add_post("/v1/cmd/skip", _cmd_handler)
    app.router.add_post("/v1/cmd/pause", _cmd_handler)
    app.router.add_post("/v1/cmd/resume", _cmd_handler)
    app.router.add_post("/v1/cmd/leave", _cmd_handler)
    app.router.add_post("/v1/cmd/reconnect", _cmd_handler)
    app.router.add_post("/v1/cmd/stop", _cmd_handler)
    app.router.add_post("/v1/cmd/loop", _cmd_handler)
    app.router.add_post("/v1/cmd/unbind", _cmd_handler)
    app.router.add_post("/v1/internal/bind", bind_session)
    return app


async def start_child_server(config: dict[str, Any]) -> tuple[web.AppRunner, web.TCPSite]:
    """Start the aiohttp server for a child bot. Returns runner + site for shutdown."""
    host = str(config.get("host", "127.0.0.1"))
    port = validate_child_listener(host, config["port"])
    app = build_app(config)
    runner = web.AppRunner(app)
    try:
        await runner.setup()
        site = web.TCPSite(
            runner,
            host=host,
            port=port,
        )
        await site.start()
    except Exception:
        await runner.cleanup()
        raise
    logger.info(
        f"[{config['child_id']}] child_server ouvindo em "
        f"{config.get('host', '127.0.0.1')}:{config['port']}"
    )
    return runner, site
