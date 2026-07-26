import datetime
import json
import logging
from typing import Any

from .pool import get_pool

logger = logging.getLogger("VakynixBot")

_VALID_STATUSES = frozenset({"queued", "playing", "played", "skipped", "interrupted", "removed"})
_VALID_SOURCE_TYPES = frozenset({"single", "search", "live", "playlist", "album", "radio"})


def _normalize_status(value: Any) -> str:
    status = str(value or "queued")
    return status if status in _VALID_STATUSES else "queued"


def _normalize_source_type(value: Any) -> str:
    source_type = str(value or "single")
    return source_type if source_type in _VALID_SOURCE_TYPES else "single"


def _encode_meta(meta: dict | None) -> str | None:
    return json.dumps(meta, ensure_ascii=False, separators=(",", ":")) if meta else None


def _decode_meta(raw: str | dict | None) -> dict | None:
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _snapshot_rows(tracks: list[dict[str, Any]]) -> list[tuple[int, str, str | None, int, str, str]]:
    rows: list[tuple[int, str, str | None, int, str, str]] = []
    saw_playing = False
    for track in tracks:
        status = _normalize_status(track.get("status"))
        if status == "removed":
            continue
        # 'removed' já filtrado pelo continue acima
        if status == "playing":
            if saw_playing:
                status = "queued"
            else:
                saw_playing = True
        track_url = str(track.get("track_url") or "")
        if not track_url:
            continue
        try:
            added_by = int(track.get("added_by") or 0)
        except (TypeError, ValueError):
            added_by = 0
        source_type = _normalize_source_type(track.get("source_type"))
        rows.append((len(rows), track_url, _encode_meta(track.get("track_meta")), added_by, status, source_type))
    return rows


async def sync_queue_snapshot(
    guild_id: int,
    channel_id: int,
    tracks: list[dict[str, Any]],
    *,
    child_id: str | None = None,
) -> int:
    rows = _snapshot_rows(tracks)
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            if child_id is not None:
                owner = await conn.fetchval(
                    """
                    SELECT 1 FROM music_sessions
                    WHERE guild_id = $1 AND channel_id = $2 AND child_id = $3
                    FOR UPDATE
                    """,
                    guild_id,
                    channel_id,
                    child_id,
                )
                if owner is None:
                    return 0
            await conn.execute(
                "DELETE FROM music_queue WHERE guild_id = $1 AND channel_id = $2",
                guild_id,
                channel_id,
            )
            for position, track_url, track_meta, added_by, status, source_type in rows:
                await conn.execute(
                    """
                    INSERT INTO music_queue
                        (guild_id, channel_id, position, track_url, track_meta, added_by, status, played_at, source_type)
                    VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7,
                            CASE WHEN $7::text IN ('played', 'skipped', 'interrupted') THEN now() ELSE NULL END,
                            $8)
                    """,
                    guild_id,
                    channel_id,
                    position,
                    track_url,
                    track_meta,
                    added_by,
                    status,
                    source_type,
                )
    return len(rows)


async def get_queue(guild_id: int, channel_id: int, *, status_filter: str | None = "queued") -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        if status_filter is not None:
            rows = await conn.fetch(
                """
                SELECT position, track_url, track_meta, added_by, added_at, status, played_at, source_type
                FROM music_queue
                WHERE guild_id = $1 AND channel_id = $2 AND status = $3
                ORDER BY position ASC
                """,
                guild_id,
                channel_id,
                status_filter,
            )
        else:
            rows = await conn.fetch(
                """
                SELECT position, track_url, track_meta, added_by, added_at, status, played_at, source_type
                FROM music_queue
                WHERE guild_id = $1 AND channel_id = $2
                ORDER BY position ASC
                """,
                guild_id,
                channel_id,
            )
    out = []
    for r in rows:
        out.append(
            {
                "position": r["position"],
                "track_url": r["track_url"],
                "track_meta": _decode_meta(r["track_meta"]),
                "added_by": r["added_by"],
                "added_at": r["added_at"],
                "status": r["status"],
                "played_at": r["played_at"],
                "source_type": r["source_type"],
            }
        )
    return out


async def add_to_queue(
    guild_id: int,
    channel_id: int,
    track_url: str,
    track_meta: dict | None = None,
    added_by: int = 0,
    *,
    source_type: str = "single",
    status: str = "queued",
) -> int:
    status = _normalize_status(status)
    source_type = _normalize_source_type(source_type)
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            next_pos = await conn.fetchval(
                """
                SELECT COALESCE(MAX(position), -1) + 1
                FROM music_queue
                WHERE guild_id = $1 AND channel_id = $2
                """,
                guild_id,
                channel_id,
            )
            await conn.execute(
                """
                INSERT INTO music_queue
                    (guild_id, channel_id, position, track_url, track_meta, added_by, status, source_type)
                VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8)
                """,
                guild_id,
                channel_id,
                next_pos,
                track_url,
                _encode_meta(track_meta),
                added_by,
                status,
                source_type,
            )
    return next_pos


async def remove_from_queue(guild_id: int, channel_id: int, position: int) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            result = await conn.execute(
                """
                DELETE FROM music_queue
                WHERE guild_id = $1 AND channel_id = $2 AND position = $3
                """,
                guild_id,
                channel_id,
                position,
            )
            if result.endswith("1"):
                await conn.execute(
                    """
                    UPDATE music_queue
                    SET position = position - 1
                    WHERE guild_id = $1 AND channel_id = $2 AND position > $3
                    """,
                    guild_id,
                    channel_id,
                    position,
                )
    return result.endswith("1")


async def clear_queue(
    guild_id: int,
    channel_id: int,
    *,
    child_id: str | None = None,
) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            DELETE FROM music_queue q
            WHERE q.guild_id = $1 AND q.channel_id = $2
              AND (
                  $3::text IS NULL
                  OR EXISTS (
                      SELECT 1 FROM music_sessions s
                      WHERE s.guild_id = q.guild_id
                        AND s.channel_id = q.channel_id
                        AND s.child_id = $3
                  )
              )
            """,
            guild_id,
            channel_id,
            child_id,
        )
    return int(result.split()[-1]) if result else 0


async def mark_next_playing(guild_id: int, channel_id: int) -> dict | None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE music_queue
            SET status = 'playing'
            WHERE (guild_id, channel_id, position) = (
                SELECT guild_id, channel_id, position
                FROM music_queue
                WHERE guild_id = $1 AND channel_id = $2 AND status = 'queued'
                ORDER BY position ASC
                LIMIT 1
                FOR UPDATE
            )
            RETURNING position, track_url, track_meta, added_by, added_at, source_type
            """,
            guild_id,
            channel_id,
        )
    if row is None:
        return None
    return {
        "position": row["position"],
        "track_url": row["track_url"],
        "track_meta": _decode_meta(row["track_meta"]),
        "added_by": row["added_by"],
        "added_at": row["added_at"],
        "source_type": row["source_type"],
    }


async def mark_playing_played(guild_id: int, channel_id: int) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE music_queue
            SET status = 'played', played_at = now()
            WHERE guild_id = $1 AND channel_id = $2 AND status = 'playing'
            """,
            guild_id,
            channel_id,
        )
    return int(result.split()[-1]) if result else 0


async def mark_playing_skipped(guild_id: int, channel_id: int) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE music_queue
            SET status = 'skipped', played_at = now()
            WHERE guild_id = $1 AND channel_id = $2 AND status = 'playing'
            """,
            guild_id,
            channel_id,
        )
    return int(result.split()[-1]) if result else 0


async def reset_queue_for_loop(guild_id: int, channel_id: int) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE music_queue
            SET status = 'queued', played_at = NULL
            WHERE guild_id = $1 AND channel_id = $2 AND status IN ('played', 'skipped')
            """,
            guild_id,
            channel_id,
        )
    return int(result.split()[-1]) if result else 0


async def get_history(guild_id: int, channel_id: int, limit: int = 50) -> list[dict]:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT position, track_url, track_meta, added_by, added_at, status, played_at, source_type
            FROM music_queue
            WHERE guild_id = $1 AND channel_id = $2 AND status IN ('played', 'skipped')
            ORDER BY played_at DESC NULLS LAST
            LIMIT $3
            """,
            guild_id,
            channel_id,
            limit,
        )
    out = []
    for r in rows:
        out.append(
            {
                "position": r["position"],
                "track_url": r["track_url"],
                "track_meta": _decode_meta(r["track_meta"]),
                "added_by": r["added_by"],
                "added_at": r["added_at"],
                "status": r["status"],
                "played_at": r["played_at"],
                "source_type": r["source_type"],
            }
        )
    return out


async def mark_queue_removed(guild_id: int, channel_id: int, position: int) -> bool:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE music_queue
            SET status = 'removed', played_at = COALESCE(played_at, now())
            WHERE guild_id = $1 AND channel_id = $2 AND position = $3
              AND status != 'playing'
            """,
            guild_id,
            channel_id,
            position,
        )
    return result.endswith("1")


async def mark_queue_removed_up_next(guild_id: int, channel_id: int, up_next_index: int) -> bool:
    """Remove a track from up_next by its runtime index.

    Uses cursor-aware position calculation: the DB position is relative to the
    first queued track, not the absolute position column. This matches how
    SessionQueue.up_next() accesses tracks by cursor index.

    Deprecated for removal: child uses _db_sync_queue (full snapshot sync)
    instead of incremental DB operations. This function is kept for backward
    compatibility but has no active callers in the child code path.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT position FROM music_queue
            WHERE guild_id = $1 AND channel_id = $2 AND status = 'queued'
            ORDER BY position ASC
            OFFSET $3
            LIMIT 1
            """,
            guild_id,
            channel_id,
            up_next_index,
        )
        if row is None:
            return False
        result = await conn.execute(
            """
            UPDATE music_queue
            SET status = 'removed', played_at = COALESCE(played_at, now())
            WHERE guild_id = $1 AND channel_id = $2 AND position = $3
              AND status != 'playing'
            """,
            guild_id,
            channel_id,
            row["position"],
        )
    return result.endswith("1")


async def cleanup_old_music_queue_rows(
    older_than_days: int = 7,
    *,
    include_removed: bool = True,
    include_detached: bool = True,
) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        total = 0
        if include_removed:
            result = await conn.execute(
                """
                DELETE FROM music_queue
                WHERE status = 'removed'
                  AND added_at < now() - ($1 || ' days')::interval
                """,
                str(older_than_days),
            )
            total += int(result.split()[-1]) if result else 0
        if include_detached:
            result = await conn.execute(
                """
                DELETE FROM music_queue
                WHERE added_at < now() - ($1 || ' days')::interval
                  AND NOT EXISTS (
                      SELECT 1 FROM music_sessions s
                      WHERE s.guild_id = music_queue.guild_id
                        AND s.channel_id = music_queue.channel_id
                  )
                  AND status IN ('played', 'skipped')
                """,
                str(older_than_days),
            )
            total += int(result.split()[-1]) if result else 0
            result = await conn.execute(
                """
                DELETE FROM music_queue
                WHERE added_at < now() - ($1 || ' days')::interval
                  AND NOT EXISTS (
                      SELECT 1 FROM music_sessions s
                      WHERE s.guild_id = music_queue.guild_id
                        AND s.channel_id = music_queue.channel_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM music_queue q2
                      WHERE q2.guild_id = music_queue.guild_id
                        AND q2.channel_id = music_queue.channel_id
                        AND q2.status IN ('queued', 'playing')
                  )
                """,
                str(older_than_days),
            )
            total += int(result.split()[-1]) if result else 0
    logger.info(f"cleanup_old_music_queue_rows: removed {total} rows older than {older_than_days} days")
    return total


async def cleanup_orphaned_queue_rows(older_than_seconds: int = 300) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            DELETE FROM music_queue
            WHERE NOT EXISTS (
                SELECT 1 FROM music_sessions s
                WHERE s.guild_id = music_queue.guild_id
                  AND s.channel_id = music_queue.channel_id
            )
            AND track_meta->>'__orphaned_at' IS NOT NULL
            AND (track_meta->>'__orphaned_at')::timestamptz < now() - ($1 || ' seconds')::interval
            """,
            str(older_than_seconds),
        )
    total = int(result.split()[-1]) if result else 0
    if total:
        logger.info(f"cleanup_orphaned_queue_rows: removed {total} orphaned rows (no session for >{older_than_seconds}s)")
    return total


async def mark_queue_orphaned(
    guild_id: int,
    channel_id: int,
    orphaned_at: str | None = None,
    *,
    child_id: str | None = None,
) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        ts_value = orphaned_at if orphaned_at else datetime.datetime.now(datetime.timezone.utc).isoformat()
        result = await conn.execute(
            """
            UPDATE music_queue
            SET track_meta = COALESCE(track_meta, '{}'::jsonb) || jsonb_build_object('__orphaned_at', $3::timestamptz)
            WHERE guild_id = $1 AND channel_id = $2
              AND (
                  $4::text IS NULL
                  OR EXISTS (
                      SELECT 1 FROM music_sessions s
                      WHERE s.guild_id = music_queue.guild_id
                        AND s.channel_id = music_queue.channel_id
                        AND s.child_id = $4
                  )
              )
            """,
            guild_id,
            channel_id,
            ts_value,
            child_id,
        )
    return int(result.split()[-1]) if result else 0


async def queue_size(guild_id: int, channel_id: int) -> int:
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT COUNT(*) FROM music_queue WHERE guild_id = $1 AND channel_id = $2",
            guild_id,
            channel_id,
        )
