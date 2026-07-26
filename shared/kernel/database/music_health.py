import logging

from .pool import get_pool

logger = logging.getLogger("VakynixBot")

OFFLINE = "offline"
IDLE = "idle"
RESERVED = "reserved"
JOINING = "joining"
PLAYING = "playing"
STOPPING = "stopping"
ERROR = "error"

ALIVE = IDLE
BUSY = PLAYING
UNHEALTHY = ERROR
DEAD = OFFLINE

_VALID_STATUSES = frozenset({
    OFFLINE, IDLE, RESERVED, JOINING, PLAYING, STOPPING, ERROR,
    "unknown",
})


_LEGACY_STATUS_MAP = {
    "alive": IDLE,
    "busy": PLAYING,
    "unhealthy": ERROR,
    "dead": OFFLINE,
    ALIVE: IDLE,
    BUSY: PLAYING,
    UNHEALTHY: ERROR,
    DEAD: OFFLINE,
}


def _normalize_status(status: str) -> str:
    return _LEGACY_STATUS_MAP.get(status, status)


def _validate_status(status: str) -> str:
    normalized = _normalize_status(status)
    if normalized not in _VALID_STATUSES:
        raise ValueError(f"status invalido: {status!r}")
    return normalized


async def upsert_health(
    child_id: str,
    status: str,
    current_load: int = 0,
    *,
    guild_id: int | None = None,
    voice_channel_id: int | None = None,
) -> bool:
    status = _validate_status(status)
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO music_health (child_id, last_seen_at, status, current_load, guild_id, voice_channel_id)
            VALUES ($1, now(), $2, $3, $4, $5)
            ON CONFLICT (child_id)
            DO UPDATE SET last_seen_at = now(),
                          status = EXCLUDED.status,
                          current_load = EXCLUDED.current_load,
                          guild_id = EXCLUDED.guild_id,
                          voice_channel_id = EXCLUDED.voice_channel_id
            """,
            child_id,
            status,
            current_load,
            guild_id,
            voice_channel_id,
        )
    return True


async def update_heartbeat(child_id: str) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE music_health SET last_seen_at = now() WHERE child_id = $1",
            child_id,
        )
    return result.endswith("1")


async def get_health(child_id: str) -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT child_id, last_seen_at, status, current_load, started_at,
                   guild_id, voice_channel_id
            FROM music_health
            WHERE child_id = $1
            """,
            child_id,
        )
    return dict(row) if row else None


async def list_children() -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT child_id, last_seen_at, status, current_load, started_at, "
            "guild_id, voice_channel_id "
            "FROM music_health ORDER BY current_load ASC, child_id ASC"
        )
    return [dict(r) for r in rows]


_ALIVE_STATUSES = frozenset({
    IDLE, RESERVED, JOINING, PLAYING, STOPPING,
})

_TIMEOUT_STATUSES = _ALIVE_STATUSES | {ERROR, "unknown"}


async def list_alive_children(max_load: int | None = 1) -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        if max_load is None or int(max_load) <= 0:
            rows = await conn.fetch(
                """
                SELECT h.child_id, h.last_seen_at, h.status, h.current_load, h.started_at,
                       h.guild_id, h.voice_channel_id,
                       COUNT(s.child_id)::int AS session_count
                FROM music_health h
                LEFT JOIN music_sessions s ON s.child_id = h.child_id
                WHERE h.status = ANY($1)
                GROUP BY h.child_id, h.last_seen_at, h.status, h.current_load, h.started_at,
                         h.guild_id, h.voice_channel_id
                ORDER BY GREATEST(h.current_load, COUNT(s.child_id)::int) ASC, h.child_id ASC
                """,
                list(_ALIVE_STATUSES),
            )
        else:
            rows = await conn.fetch(
                """
                SELECT h.child_id, h.last_seen_at, h.status, h.current_load, h.started_at,
                       h.guild_id, h.voice_channel_id,
                       COUNT(s.child_id)::int AS session_count
                FROM music_health h
                LEFT JOIN music_sessions s ON s.child_id = h.child_id
                WHERE h.status = ANY($1)
                GROUP BY h.child_id, h.last_seen_at, h.status, h.current_load, h.started_at,
                         h.guild_id, h.voice_channel_id
                HAVING GREATEST(h.current_load, COUNT(s.child_id)::int) < $2
                ORDER BY GREATEST(h.current_load, COUNT(s.child_id)::int) ASC, h.child_id ASC
                """,
                list(_ALIVE_STATUSES),
                int(max_load),
            )
    return [dict(r) for r in rows]


async def pick_free_child(max_load: int | None = 1) -> str | None:
    """Retorna o child_id com menor current_load e status alive/busy, ou None."""
    candidates = await list_alive_children(max_load=max_load)
    return candidates[0]["child_id"] if candidates else None


async def mark_dead_children(heartbeat_timeout_seconds: int = 30) -> list[str]:
    """Marca como OFFLINE qualquer child sem heartbeat nos ultimos N segundos.

    Retorna lista de child_ids que foram marcados como mortos. Preserva
    sessoes/filas; a limpeza confirmada fica a cargo de
    ``clear_dead_children_sessions`` (music_sessions) com guarda
    ``NOT EXISTS music_health active`` e grace period.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            UPDATE music_health
            SET status = $1,
                current_load = 0,
                guild_id = NULL,
                voice_channel_id = NULL
            WHERE status = ANY($2)
              AND last_seen_at < now() - ($3 || ' seconds')::interval
            RETURNING child_id
            """,
            OFFLINE,
            list(_TIMEOUT_STATUSES),
            str(heartbeat_timeout_seconds),
        )
        dead_ids = [r["child_id"] for r in rows]
        if dead_ids:
            logger.info("filhas marcadas OFFLINE (sessoes preservadas): %s", dead_ids)
    return dead_ids


async def set_status(child_id: str, status: str) -> bool:
    status = _validate_status(status)
    pool = await get_pool()
    async with pool.acquire() as conn:
        if status == OFFLINE:
            result = await conn.execute(
                """
                UPDATE music_health
                SET status = $2,
                    current_load = 0,
                    guild_id = NULL,
                    voice_channel_id = NULL
                WHERE child_id = $1
                """,
                child_id,
                status,
            )
        else:
            result = await conn.execute(
                "UPDATE music_health SET status = $2 WHERE child_id = $1",
                child_id,
                status,
            )
    return result.endswith("1")
