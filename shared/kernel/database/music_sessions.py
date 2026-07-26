import logging

from .music_health import IDLE, JOINING, OFFLINE, PLAYING, RESERVED, STOPPING
from .pool import get_pool

logger = logging.getLogger("VakynixBot")

_ACTIVE_RUNTIME_STATUSES = frozenset({IDLE, RESERVED, JOINING, PLAYING, STOPPING})


async def get_session(guild_id: int, channel_id: int) -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT guild_id, channel_id, child_id, bound_at,
                   current_track_url, current_position_ms, is_paused, loop_mode
            FROM music_sessions
            WHERE guild_id = $1 AND channel_id = $2
            """,
            guild_id,
            channel_id,
        )
    return dict(row) if row else None


async def get_sessions_for_guild(guild_id: int) -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT guild_id, channel_id, child_id, bound_at,
                   current_track_url, current_position_ms, is_paused, loop_mode
            FROM music_sessions
            WHERE guild_id = $1
            ORDER BY child_id ASC, bound_at DESC
            """,
            guild_id,
        )
    return [dict(r) for r in rows]


async def get_session_for_guild(guild_id: int) -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT guild_id, channel_id, child_id, bound_at,
                   current_track_url, current_position_ms, is_paused, loop_mode
            FROM music_sessions
            WHERE guild_id = $1
            ORDER BY bound_at DESC
            LIMIT 1
            """,
            guild_id,
        )
    return dict(row) if row else None


async def bind_session(guild_id: int, channel_id: int, child_id: str) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1)", int(guild_id))
            conflict = await conn.fetchrow(
                """
                SELECT guild_id, channel_id, child_id
                FROM music_sessions
                WHERE guild_id = $1
                ORDER BY bound_at DESC
                LIMIT 1
                FOR UPDATE
                """,
                guild_id,
            )
            if conflict and (int(conflict["channel_id"]) != int(channel_id) or conflict["child_id"] != child_id):
                logger.warning(
                    "sessao de musica recusada: guild=%s channel=%s ja esta ativa em channel=%s child=%s",
                    guild_id,
                    channel_id,
                    conflict["channel_id"],
                    conflict["child_id"],
                )
                return False
            await conn.execute(
                """
                INSERT INTO music_sessions (guild_id, channel_id, child_id)
                VALUES ($1, $2, $3)
                ON CONFLICT (guild_id)
                DO UPDATE SET channel_id = EXCLUDED.channel_id,
                              child_id = EXCLUDED.child_id,
                              bound_at = now(),
                              current_track_url = NULL,
                              current_position_ms = 0,
                              is_paused = FALSE,
                              loop_mode = 'off'
                """,
                guild_id,
                channel_id,
                child_id,
            )
    return True


async def update_track(
    guild_id: int,
    channel_id: int,
    track_url: str | None,
    position_ms: int = 0,
    is_paused: bool = False,
    *,
    child_id: str | None = None,
    loop_mode: str | None = None,
) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE music_sessions
            SET current_track_url = $3,
                current_position_ms = $4,
                is_paused = $5,
                loop_mode = COALESCE($7, loop_mode)
            WHERE guild_id = $1 AND channel_id = $2
              AND ($6::text IS NULL OR child_id = $6)
            """,
            guild_id,
            channel_id,
            track_url,
            position_ms,
            is_paused,
            child_id,
            loop_mode,
        )
    return result.endswith("1")


async def update_tracks_batch(
    updates: list[tuple[int, int, str | None, int, bool]],
    *,
    child_id: str | None = None,
    loop_mode: str | None = None,
) -> int:
    if not updates:
        return 0
    guild_ids = [int(u[0]) for u in updates]
    channel_ids = [int(u[1]) for u in updates]
    track_urls = [u[2] for u in updates]
    positions = [int(u[3]) for u in updates]
    paused = [bool(u[4]) for u in updates]
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE music_sessions AS s
            SET current_track_url = u.track_url,
                current_position_ms = u.position_ms,
                is_paused = u.is_paused,
                loop_mode = COALESCE($7, s.loop_mode)
            FROM (
                SELECT * FROM unnest(
                    $1::bigint[], $2::bigint[], $3::text[], $4::bigint[], $5::boolean[]
                ) AS u(guild_id, channel_id, track_url, position_ms, is_paused)
            ) AS u
            WHERE s.guild_id = u.guild_id AND s.channel_id = u.channel_id
              AND ($6::text IS NULL OR s.child_id = $6)
            """,
            guild_ids,
            channel_ids,
            track_urls,
            positions,
            paused,
            child_id,
            loop_mode,
        )
    try:
        return int(result.rsplit(" ", 1)[-1])
    except (ValueError, AttributeError):
        return 0


async def move_session_channel(
    guild_id: int,
    old_channel_id: int,
    new_channel_id: int,
    *,
    child_id: str | None = None,
) -> bool:
    if int(old_channel_id) == int(new_channel_id):
        return True
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1)", int(guild_id))
            result = await conn.execute(
                """
                UPDATE music_sessions
                SET channel_id = $3
                WHERE guild_id = $1 AND channel_id = $2
                  AND ($4::text IS NULL OR child_id = $4)
                """,
                guild_id,
                old_channel_id,
                new_channel_id,
                child_id,
            )
            moved = result.endswith("1")
    return moved


async def clear_session(
    guild_id: int,
    channel_id: int,
    *,
    child_id: str | None = None,
) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1)", int(guild_id))
            owner = await conn.fetchval(
                """
                SELECT 1 FROM music_sessions
                WHERE guild_id = $1 AND channel_id = $2
                  AND ($3::text IS NULL OR child_id = $3)
                FOR UPDATE
                """,
                guild_id,
                channel_id,
                child_id,
            )
            if owner is None:
                return False
            await conn.execute(
                "DELETE FROM music_queue WHERE guild_id = $1 AND channel_id = $2",
                guild_id,
                channel_id,
            )
            deleted = await conn.fetchval(
                """
                DELETE FROM music_sessions
                WHERE guild_id = $1 AND channel_id = $2
                  AND ($3::text IS NULL OR child_id = $3)
                RETURNING 1
                """,
                guild_id,
                channel_id,
                child_id,
            )
    return deleted is not None


async def list_sessions_for_child(child_id: str) -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM music_sessions WHERE child_id = $1",
            child_id,
        )
    return [dict(r) for r in rows]


async def clear_stale_idle_sessions(timeout_seconds: int = 3600) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            DELETE FROM music_sessions s
            WHERE s.current_track_url IS NULL
              AND s.bound_at < now() - ($1 || ' seconds')::interval
              AND NOT EXISTS (
                  SELECT 1 FROM music_queue q
                  WHERE q.guild_id = s.guild_id AND q.channel_id = s.channel_id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM music_health h
                  WHERE h.child_id = s.child_id
                    AND h.status = ANY($2)
                    AND (h.guild_id = s.guild_id OR h.guild_id IS NULL)
              )
            """,
            str(timeout_seconds),
            list(_ACTIVE_RUNTIME_STATUSES),
        )
    return int(result.split()[-1]) if result else 0


async def clear_dead_children_sessions(confirm_dead_after: int = 90) -> int:
    """Limpa sessoes/filas de filhas confirmadas mortas (OFFLINE + grace period).

    Replica a guarda ``NOT EXISTS music_health active`` de ``clear_stale_idle_sessions``
    para proteger uma filha que beaconou novamente (ressurreicao) entre o
    ``mark_dead_children`` (UPDATE OFFLINE) e a limpeza confirmada. Filtra por
    ``status = OFFLINE`` e ``last_seen_at`` antigo demais (>= ``confirm_dead_after``
    segundos), dando um grace period antes de qualquer DELETE.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        # (c) DELETE de music_queue via JOIN na sessao de filhas confirmada mortas
        await conn.execute(
            """
            DELETE FROM music_queue q
            USING music_sessions s
            WHERE s.child_id = ANY (
                SELECT h.child_id FROM music_health h
                WHERE h.status = $1
                  AND h.last_seen_at < now() - ($2 || ' seconds')::interval
            )
            AND q.guild_id = s.guild_id
            AND q.channel_id = s.channel_id
            AND NOT EXISTS (
                SELECT 1 FROM music_health h
                WHERE h.child_id = s.child_id
                  AND h.status = ANY($3)
            )
            """,
            OFFLINE,
            str(confirm_dead_after),
            list(_ACTIVE_RUNTIME_STATUSES),
        )
        # (d) DELETE de music_sessions por child_id confirmada morta (apos (c))
        result = await conn.execute(
            """
            DELETE FROM music_sessions s
            WHERE s.child_id = ANY (
                SELECT h.child_id FROM music_health h
                WHERE h.status = $1
                  AND h.last_seen_at < now() - ($2 || ' seconds')::interval
            )
            AND NOT EXISTS (
                SELECT 1 FROM music_health h
                WHERE h.child_id = s.child_id
                  AND h.status = ANY($3)
            )
            """,
            OFFLINE,
            str(confirm_dead_after),
            list(_ACTIVE_RUNTIME_STATUSES),
        )
    return int(result.split()[-1]) if result else 0
