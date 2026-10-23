"""Mae-side health monitor for music children.

The child bots write their heartbeat directly to the ``music_health`` table
every N seconds.  This module provides:

- ``HealthScavenger``: background task on the mother that marks children as
  OFFLINE when their ``last_seen_at`` is too old, and cleans up orphaned
  sessions/queues.

Config parsing (ChildConfig, ChildEndpoint, load_children_from_json, etc.)
lives in ``kernel.child_config`` — shared between mother and child.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Iterable

from shared.kernel.database import (
    clear_dead_music_children_sessions,
    clear_stale_music_sessions,
    cleanup_old_music_queue_rows,
    cleanup_orphaned_music_queue_rows,
    music_health,
)
from shared.kernel.child_config import ChildEndpoint, load_children_endpoints

logger = logging.getLogger("VakynixBot")


async def _ensure_registered(children: Iterable[ChildEndpoint]) -> None:
    for child in children:
        existing = await music_health.get_health(child.id)
        if existing is None:
            await music_health.upsert_health(child.id, "unknown", current_load=0)


class HealthScavenger:
    """Background task that marks stale children OFFLINE and cleans orphan sessions."""

    def __init__(
        self,
        children: list[ChildEndpoint],
        *,
        interval_seconds: float = 15.0,
        timeout_seconds: int = 30,
        confirm_dead_after: int = 90,
        orphaned_queue_after: int = 300,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds deve ser > 0")
        self._children = list(children)
        self._interval = float(interval_seconds)
        self._timeout = int(timeout_seconds)
        self._confirm_dead_after = int(confirm_dead_after)
        self._orphaned_queue_after = int(orphaned_queue_after)
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._tick_count = 0
        self._orphaned_cleanup_count = 0
        self._queue_cleanup_interval = int(os.environ.get("MUSIC_QUEUE_CLEANUP_TICKS", "1440"))
        self._orphaned_cleanup_interval = int(os.environ.get("MUSIC_ORPHANED_CLEANUP_TICKS", "20"))

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="vakynix-music-scavenger")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stop.set()
        try:
            await asyncio.wait_for(self._task, timeout=self._interval + 5)
        except asyncio.TimeoutError:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        except (asyncio.CancelledError, Exception):
            pass
        self._task = None

    async def _run(self) -> None:
        try:
            await _ensure_registered(self._children)
        except Exception as exc:
            logger.error(f"Falha ao registrar filhas no music_health: {exc}")
        while not self._stop.is_set():
            try:
                await self.tick()
            except Exception as exc:
                logger.error(f"Erro no tick do scavenger: {exc}")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
            except asyncio.TimeoutError:
                continue

    async def tick(self) -> None:
        dead = await music_health.mark_dead_children(self._timeout)
        if dead:
            logger.warning(f"filhas marcadas OFFLINE: {dead}")
        stale_timeout = int(os.environ.get("MUSIC_STALE_SESSION_TIMEOUT_SECONDS", "3600"))
        cleared = await clear_stale_music_sessions(stale_timeout)
        if cleared:
            logger.info("sessoes musicais ociosas limpas: %s", cleared)
        dead_cleared = await clear_dead_music_children_sessions(self._confirm_dead_after)
        if dead_cleared:
            logger.info("sessoes de filhas confirmada mortas limpas: %s", dead_cleared)
        self._orphaned_cleanup_count += 1
        if self._orphaned_cleanup_count >= self._orphaned_cleanup_interval:
            self._orphaned_cleanup_count = 0
            orphaned = await cleanup_orphaned_music_queue_rows(self._orphaned_queue_after)
            if orphaned:
                logger.info("queue rows orfas limpas: %s", orphaned)
        self._tick_count += 1
        if self._tick_count >= self._queue_cleanup_interval:
            self._tick_count = 0
            try:
                removed = await cleanup_old_music_queue_rows(7)
                if removed:
                    logger.info("limpeza de queue rows antigas: %s removidas", removed)
            except Exception as exc:
                logger.debug(f"limpeza de queue rows falhou: {exc}")


def start_scavenger_from_env(env_var: str = "MUSIC_CHILDREN") -> HealthScavenger | None:
    children = load_children_endpoints()
    if not children:
        logger.info("MUSIC_CHILDREN e music_children.json nao configurados; scavenger desativado")
        return None
    interval = float(os.environ.get("MUSIC_HEARTBEAT_INTERVAL_SECONDS", "15"))
    timeout = int(os.environ.get("MUSIC_HEARTBEAT_TIMEOUT_SECONDS", "30"))
    confirm_dead_after = int(os.environ.get("MUSIC_OFFLINE_CONFIRM_SECONDS", "90"))
    orphaned_queue_after = int(os.environ.get("MUSIC_ORPHANED_QUEUE_SECONDS", "300"))
    scavenger = HealthScavenger(
        children,
        interval_seconds=interval,
        timeout_seconds=timeout,
        confirm_dead_after=confirm_dead_after,
        orphaned_queue_after=orphaned_queue_after,
    )
    logger.info(
        f"Scavenger configurado para {len(children)} filhas: "
        f"interval={interval}s timeout={timeout}s confirm_dead_after={confirm_dead_after}s"
    )
    return scavenger


# Backward compat aliases
HeartbeatPoller = HealthScavenger
start_poller_from_env = start_scavenger_from_env
