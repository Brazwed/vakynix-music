"""Bot Filha — worker universal de musica.

Processo worker: loga no Discord, conecta no Lavalink e expoe o HTTP server que
recebe comandos assinados da mae. Nao registra comandos Discord de usuario.

Identidade definida por:
  1. Argumento posicional (ex: ``python child/main.py miku``) + data/music_children.json
  2. Env vars (FILHO_ID, FILHO_SECRET, FILHO_DISCORD_TOKEN) — legacy fallback

Um unico codigo serve para qualquer filha — basta mudar o ID ou a config.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT / "filhas", ROOT / "shared"):
    if str(p) not in sys.path:
        sys.path.append(str(p))

import aiohttp
import nextcord
from dotenv import load_dotenv
from nextcord.ext import commands

from kernel.database import (
    MUSIC_CHILD_ERROR,
    MUSIC_CHILD_OFFLINE,
    close_pool,
    set_music_child_status,
    upsert_music_child_health,
)
from kernel.child_config import (
    get_child_config,
    is_placeholder_child_secret,
    validate_child_listener,
    validate_child_transport,
)
from music.child_server import start_child_server
from music.child_voice import ChildMusicController, make_default_state
from music.lavalink_client import LavalinkClient
from utils.logger import _ComponentFilter, _SecretRedactionFilter

logger = logging.getLogger("vakynix-child")


def _add_secret_redaction_filter(handler: logging.Handler) -> None:
    if not any(isinstance(f, _SecretRedactionFilter) for f in handler.filters):
        handler.addFilter(_SecretRedactionFilter())
    if not any(isinstance(f, _ComponentFilter) for f in handler.filters):
        handler.addFilter(_ComponentFilter("filha"))


def _add_secret_redaction_logger_filter(logger_: logging.Logger) -> None:
    if not any(isinstance(f, _SecretRedactionFilter) for f in logger_.filters):
        logger_.addFilter(_SecretRedactionFilter())


def _apply_secret_redaction(logger_: logging.Logger) -> None:
    current: logging.Logger | None = logger_
    while current is not None:
        _add_secret_redaction_logger_filter(current)
        for handler in current.handlers:
            _add_secret_redaction_filter(handler)
        if not current.propagate:
            break
        current = current.parent


def _setup_logging() -> None:
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] component=%(component)s logger=%(name)s: %(message)s",
        force=True,
    )
    for logger_name in (None, "vakynix-child", "VakynixBot"):
        _apply_secret_redaction(logging.getLogger(logger_name))


def _load_env() -> None:
    env_path = Path(__file__).resolve().parent / ".env"
    if env_path.exists():
        load_dotenv(env_path)
    root_env = ROOT / ".env"
    if root_env.exists():
        load_dotenv(root_env)


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value or value == "CHANGEME":
        raise SystemExit(f"ERRO: {name} nao definido ou ainda e CHANGEME")
    return value


def _positive_int_from_env(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise SystemExit(f"ERRO: {name} deve ser um inteiro positivo") from exc
    if value <= 0:
        raise SystemExit(f"ERRO: {name} deve ser maior que zero")
    return value


async def _lavalink_loop(
    client: LavalinkClient,
    state: dict,
    stop: asyncio.Event,
    controller: ChildMusicController | None = None,
) -> None:
    max_retries = int(os.getenv("LAVALINK_MAX_RETRIES", "3"))
    retry_count = 0
    while not stop.is_set():
        try:
            resume_id = client.session_id if client.session_id else None
            ws = await client.connect_websocket(resume_session_id=resume_id)
            async for event in client.events(ws):
                op = event.get("op")
                if op == "ready":
                    state["lavalink_connected"] = True
                    retry_count = 0
                    logger.info(f"Lavalink conectado: session_id={client.session_id}")
                    if controller is not None:
                        try:
                            await controller.restore_voice_connections()
                        except Exception as exc:
                            logger.warning(f"restore_voice_connections falhou: {exc}")
                elif op == "playerUpdate":
                    position = int(event.get("state", {}).get("position") or 0)
                    guild_id = int(event.get("guildId", 0) or 0)
                    if controller is not None and guild_id:
                        await controller.set_position(guild_id, position)
                    else:
                        state["current_position_ms"] = position
                elif op == "event":
                    event_type = event.get("type")
                    guild_id = int(event.get("guildId", 0) or 0)
                    if controller is not None and guild_id:
                        try:
                            if event_type == "TrackEndEvent":
                                reason = event.get("reason", "finished")
                                await controller.on_track_end(guild_id, reason=reason)
                            elif event_type in {"TrackExceptionEvent", "TrackStuckEvent"}:
                                await controller.on_track_problem(guild_id, str(event_type), event)
                            elif event_type == "WebSocketClosedEvent":
                                await controller.on_websocket_closed(guild_id, event)
                            else:
                                logger.debug(f"evento Lavalink: {event_type}")
                        except Exception as exc:
                            logger.warning(f"handler Lavalink falhou guild={guild_id} event={event_type}: {exc}")
                    elif event_type:
                        logger.debug(f"evento Lavalink: {event_type}")
                if stop.is_set():
                    break
            if not stop.is_set():
                raise ConnectionError("Lavalink websocket encerrou inesperadamente")
        except asyncio.CancelledError:
            return
        except Exception as exc:
            state["lavalink_connected"] = False
            retry_count += 1
            is_terminal = retry_count >= max_retries
            if controller is not None:
                if is_terminal:
                    try:
                        await controller.handle_lavalink_disconnect()
                    except Exception:
                        pass
                    retry_count = 0
                else:
                    logger.warning(f"loop Lavalink falhou ({retry_count}/{max_retries}): {exc}; tentando novamente em 5s")
            else:
                logger.warning(f"loop Lavalink falhou: {exc}; tentando novamente em 5s")
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except asyncio.TimeoutError:
                continue


async def _heartbeat_loop(
    child_id: str,
    controller: ChildMusicController,
    stop: asyncio.Event,
    interval_seconds: float = 10.0,
) -> None:
    while not stop.is_set():
        try:
            status = (
                controller.current_status()
                if controller.state.get("lavalink_connected", False)
                else MUSIC_CHILD_ERROR
            )
            load = controller.playing_guild_count
            gid, ch = controller.primary_guild_info()
            await upsert_music_child_health(
                child_id, status, current_load=load,
                guild_id=gid, voice_channel_id=ch,
            )
            await controller.sync_presence()
            auto_leave = int(os.getenv("MUSIC_AUTO_LEAVE_IDLE_SECONDS", "30"))
            if auto_leave > 0:
                await controller.check_auto_leave(auto_leave)
        except Exception as exc:
            logger.debug(f"heartbeat falhou: {exc}")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue


async def _wait_until_ready_or_fail(bot, discord_task: asyncio.Task, timeout_seconds: int) -> None:
    ready_task = asyncio.create_task(bot.wait_until_ready(), name="child-wait-ready")
    done, pending = await asyncio.wait(
        {ready_task, discord_task},
        timeout=timeout_seconds,
        return_when=asyncio.FIRST_COMPLETED,
    )
    for task in pending:
        if task is ready_task:
            task.cancel()
    if discord_task in done:
        exc = discord_task.exception()
        if exc is not None:
            raise RuntimeError(f"login Discord falhou: {type(exc).__name__}: {exc}") from exc
        raise RuntimeError("login Discord terminou antes do bot ficar ready")
    if ready_task not in done:
        raise RuntimeError(
            f"Discord nao ficou ready em {timeout_seconds}s; verifique token, intents e conexao"
        )


def _resolve_child_identity() -> tuple[str, str, str, str, int, str]:
    """Return (child_id, secret, discord_token, host, port, display_name).

    Priority:
      1. Positional arg (e.g. ``python child/main.py miku``) → reads music_children.json
      2. Env vars (FILHO_ID, FILHO_SECRET, etc.) — legacy fallback
    """
    arg_id = sys.argv[1] if len(sys.argv) > 1 else None

    if arg_id:
        cfg = get_child_config(arg_id)
        if cfg is None:
            raise SystemExit(
                f"ERRO: filha {arg_id!r} nao encontrada em data/music_children.json. "
                f"IDs disponiveis: verifique o arquivo."
            )
        try:
            validate_child_listener(cfg.host, cfg.port)
        except ValueError as exc:
            raise SystemExit(f"ERRO: configuracao de listener invalida: {exc}") from exc
        return cfg.id, cfg.secret, cfg.discord_token, cfg.host, cfg.port, cfg.display_name

    filho_id = _require("FILHO_ID")
    secret = _require("FILHO_SECRET")
    if is_placeholder_child_secret(secret):
        raise SystemExit("ERRO: FILHO_SECRET deve ser aleatorio e ter ao menos 32 caracteres")
    token = _require("FILHO_DISCORD_TOKEN")
    host = os.getenv("FILHO_HOST", "127.0.0.1")
    port = _positive_int_from_env("FILHO_PORT", 8801)
    try:
        validate_child_transport(filho_id, host=host, port=port)
        validate_child_listener(host, port)
    except ValueError as exc:
        raise SystemExit(f"ERRO: configuracao de transporte invalida: {exc}") from exc
    display = os.getenv("FILHO_DISPLAY_NAME", filho_id)
    return filho_id, secret, token, host, port, display


async def amain() -> None:
    _setup_logging()
    _load_env()

    filho_id, secret, token, host, port, display = _resolve_child_identity()
    try:
        # Mark a previous process unavailable before attempting a new Discord login.
        await upsert_music_child_health(filho_id, MUSIC_CHILD_ERROR, current_load=0)
    except Exception as exc:
        logger.critical(
            "[%s] banco/schema de musica indisponivel; inicie a mae primeiro: %s",
            filho_id,
            exc,
        )
        try:
            await close_pool()
        except Exception:
            pass
        return

    intents = nextcord.Intents.default()
    if hasattr(intents, "voice_states"):
        intents.voice_states = True
    bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)
    http_session = aiohttp.ClientSession()
    stop = asyncio.Event()
    logger.info(f"[{filho_id}] iniciando login no Discord...")
    discord_task = asyncio.create_task(bot.start(token), name=f"{filho_id}-discord")
    try:
        await _wait_until_ready_or_fail(
            bot,
            discord_task,
            int(os.getenv("FILHO_DISCORD_READY_TIMEOUT_SECONDS", "30")),
        )
    except Exception:
        discord_task.cancel()
        await bot.close()
        try:
            await discord_task
        except (asyncio.CancelledError, Exception):
            pass
        await http_session.close()
        try:
            await set_music_child_status(filho_id, MUSIC_CHILD_OFFLINE)
        except Exception:
            pass
        try:
            await close_pool()
        except Exception:
            pass
        raise
    logger.info(f"[{filho_id}] Discord ready como {bot.user}")

    controller: ChildMusicController | None = None
    lavalink_task: asyncio.Task | None = None
    heartbeat_task: asyncio.Task | None = None
    position_task: asyncio.Task | None = None
    runner = None
    try:
        state = make_default_state()
        lavalink = LavalinkClient(
            http_session,
            host=os.getenv("FILHO_LAVALINK_HOST", "127.0.0.1"),
            port=_positive_int_from_env("FILHO_LAVALINK_PORT", 2333),
            password=_require("FILHO_LAVALINK_PASSWORD"),
            bot_user_id=bot.user.id,
            client_name=f"Vakynix-{filho_id}/0.1.0",
            ssl=os.getenv("FILHO_LAVALINK_SSL", "0") == "1",
        )
        controller = ChildMusicController(bot, lavalink, state, child_id=filho_id)
        lavalink_task = asyncio.create_task(
            _lavalink_loop(lavalink, state, stop, controller),
            name=f"{filho_id}-lavalink",
        )
        await controller.sync_presence()
        controller.setup_auto_leave(
            int(os.getenv("MUSIC_AUTO_LEAVE_IDLE_SECONDS", "30"))
        )

        runner, _site = await start_child_server(
            {
                "child_id": filho_id,
                "secret": secret,
                "host": host,
                "port": port,
                "controller": controller,
                "state": state,
                "rate_limit_requests": _positive_int_from_env(
                    "FILHO_HTTP_RATE_LIMIT_PER_MINUTE", 120
                ),
            }
        )
        # The mother must not route work until both HTTP and Lavalink are ready.
        await upsert_music_child_health(filho_id, MUSIC_CHILD_ERROR, current_load=0)

        try:
            cleared = await controller.clear_orphaned_sessions_for_child(filho_id)
            if cleared:
                logger.info(f"{cleared} sessao(oes) antiga(s) limpas no startup")
        except Exception as exc:
            logger.debug(f"limpeza de sessoes antigas falhou: {exc}")

        heartbeat_interval = float(os.getenv("MUSIC_HEARTBEAT_INTERVAL_SECONDS", "10"))
        heartbeat_task = asyncio.create_task(
            _heartbeat_loop(filho_id, controller, stop, heartbeat_interval),
            name=f"{filho_id}-heartbeat",
        )
        position_interval = float(os.getenv("MUSIC_POSITION_UPDATE_INTERVAL_SECONDS", "5"))
        position_task = asyncio.create_task(
            controller.position_updater_loop(stop, position_interval),
            name=f"{filho_id}-position",
        )
        logger.info(
            "[%s] '%s' HTTP online em http://%s:%s; aguardando Lavalink",
            filho_id,
            display,
            host,
            port,
        )

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, ValueError):
                pass
        stop_wait_task = asyncio.create_task(stop.wait(), name=f"{filho_id}-stop-wait")
        try:
            done, _pending = await asyncio.wait(
                {discord_task, stop_wait_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if discord_task in done and not stop.is_set():
                try:
                    error = discord_task.exception()
                except asyncio.CancelledError:
                    error = None
                logger.error(
                    "[%s] conexao Discord encerrou inesperadamente%s",
                    filho_id,
                    f": {error}" if error else "",
                )
                stop.set()
        finally:
            stop_wait_task.cancel()
            try:
                await stop_wait_task
            except asyncio.CancelledError:
                pass
    finally:
        stop.set()
        if controller is not None:
            try:
                await controller.shutdown_cleanup()
            except Exception as exc:
                logger.debug(f"shutdown_cleanup falhou: {exc}")
        for name, task in (
            ("heartbeat_task", heartbeat_task),
            ("position_task", position_task),
            ("lavalink_task", lavalink_task),
        ):
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.debug(f"{name} erro no shutdown: {exc}")
        if runner is not None:
            await runner.cleanup()
        try:
            await set_music_child_status(filho_id, MUSIC_CHILD_OFFLINE)
        except Exception as exc:
            logger.debug(f"set_music_child_status falhou no shutdown: {exc}")
        await bot.close()
        try:
            await discord_task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug(f"discord_task erro no shutdown: {exc}")
        await http_session.close()
        try:
            await close_pool()
        except Exception as exc:
            logger.debug(f"close_pool falhou no shutdown: {exc}")
        logger.info("[%s] shutdown completo", filho_id)


if __name__ == "__main__":
    asyncio.run(amain())
