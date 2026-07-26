"""Schema required by the standalone music system."""

from __future__ import annotations

import logging

logger = logging.getLogger("VakynixBot")
MIGRATION_LOCK_KEY = 461_562_903

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS music_sessions (
    guild_id            BIGINT NOT NULL,
    channel_id          BIGINT NOT NULL,
    child_id            TEXT NOT NULL,
    bound_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    current_track_url   TEXT,
    current_position_ms BIGINT NOT NULL DEFAULT 0,
    is_paused           BOOLEAN NOT NULL DEFAULT FALSE,
    loop_mode           TEXT NOT NULL DEFAULT 'off',
    PRIMARY KEY (guild_id, channel_id),
    UNIQUE (guild_id)
);
CREATE INDEX IF NOT EXISTS idx_music_sessions_child ON music_sessions(child_id);

CREATE TABLE IF NOT EXISTS music_queue (
    guild_id    BIGINT NOT NULL,
    channel_id  BIGINT NOT NULL,
    position    INT NOT NULL,
    track_url   TEXT NOT NULL,
    track_meta  JSONB,
    added_by    BIGINT NOT NULL,
    added_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    status      TEXT NOT NULL DEFAULT 'queued',
    played_at   TIMESTAMPTZ,
    source_type TEXT NOT NULL DEFAULT 'single',
    CONSTRAINT chk_music_queue_status CHECK (status IN ('queued','playing','played','skipped','interrupted','removed')),
    CONSTRAINT chk_music_queue_source_type CHECK (source_type IN ('single','search','live','playlist','album','radio')),
    PRIMARY KEY (guild_id, channel_id, position),
    CONSTRAINT fk_music_queue_sessions FOREIGN KEY (guild_id, channel_id)
        REFERENCES music_sessions(guild_id, channel_id) ON DELETE CASCADE ON UPDATE CASCADE
);
CREATE TABLE IF NOT EXISTS music_health (
    child_id          TEXT PRIMARY KEY,
    last_seen_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    status            TEXT NOT NULL DEFAULT 'unknown',
    current_load      INT NOT NULL DEFAULT 0,
    started_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    guild_id          BIGINT,
    voice_channel_id  BIGINT
);
CREATE INDEX IF NOT EXISTS idx_music_health_status ON music_health(status);
"""

POST_MIGRATION_INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_music_queue_status ON music_queue(guild_id, channel_id, status);
CREATE INDEX IF NOT EXISTS idx_music_queue_added_by ON music_queue(added_by);
CREATE INDEX IF NOT EXISTS idx_music_queue_played_at ON music_queue(guild_id, channel_id, status, played_at DESC);
CREATE INDEX IF NOT EXISTS idx_music_queue_cleanup ON music_queue(status, added_at);
"""

MIGRATIONS = (
    (
        "001_add_loop_mode",
        "ALTER TABLE music_sessions ADD COLUMN IF NOT EXISTS loop_mode TEXT NOT NULL DEFAULT 'off'",
    ),
    (
        "002_queue_status_source_type",
        """
        ALTER TABLE music_queue ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'queued';
        ALTER TABLE music_queue ADD COLUMN IF NOT EXISTS played_at TIMESTAMPTZ;
        ALTER TABLE music_queue ADD COLUMN IF NOT EXISTS source_type TEXT NOT NULL DEFAULT 'single';
        """,
    ),
    (
        "003_add_music_queue_fk",
        """
        DELETE FROM music_queue
        WHERE NOT EXISTS (
            SELECT 1 FROM music_sessions s
            WHERE s.guild_id = music_queue.guild_id
              AND s.channel_id = music_queue.channel_id
        );
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'fk_music_queue_sessions'
            ) THEN
                ALTER TABLE music_queue ADD CONSTRAINT fk_music_queue_sessions
                    FOREIGN KEY (guild_id, channel_id) REFERENCES music_sessions(guild_id, channel_id)
                    ON DELETE CASCADE ON UPDATE CASCADE NOT VALID;
            END IF;
            IF EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'music_queue'::regclass
                  AND conname = 'fk_music_queue_sessions'
            ) THEN
                ALTER TABLE music_queue VALIDATE CONSTRAINT fk_music_queue_sessions;
            END IF;
        END $$;
        """,
    ),
    (
        "004_add_music_queue_check_constraints",
        """
        UPDATE music_queue
        SET status = 'queued'
        WHERE status NOT IN ('queued','playing','played','skipped','interrupted','removed');
        UPDATE music_queue
        SET source_type = 'single'
        WHERE source_type NOT IN ('single','search','live','playlist','album','radio');
        DO $$
        BEGIN
            ALTER TABLE music_queue ADD CONSTRAINT chk_music_queue_status
                CHECK (status IN ('queued','playing','played','skipped','interrupted','removed'));
        EXCEPTION WHEN duplicate_object THEN
            NULL;
        END $$;
        DO $$
        BEGIN
            ALTER TABLE music_queue ADD CONSTRAINT chk_music_queue_source_type
                CHECK (source_type IN ('single','search','live','playlist','album','radio'));
        EXCEPTION WHEN duplicate_object THEN
            NULL;
        END $$;
        """,
    ),
    (
        "005_reconcile_music_queue_fk",
        """
        DELETE FROM music_queue
        WHERE NOT EXISTS (
            SELECT 1 FROM music_sessions s
            WHERE s.guild_id = music_queue.guild_id
              AND s.channel_id = music_queue.channel_id
        );
        DO $$
        DECLARE
            existing_fk RECORD;
        BEGIN
            FOR existing_fk IN
                SELECT conname FROM pg_constraint
                WHERE conrelid = 'music_queue'::regclass
                  AND confrelid = 'music_sessions'::regclass
                  AND contype = 'f'
            LOOP
                EXECUTE format('ALTER TABLE music_queue DROP CONSTRAINT %I', existing_fk.conname);
            END LOOP;
            ALTER TABLE music_queue ADD CONSTRAINT fk_music_queue_sessions
                FOREIGN KEY (guild_id, channel_id) REFERENCES music_sessions(guild_id, channel_id)
                ON DELETE CASCADE ON UPDATE CASCADE NOT VALID;
            ALTER TABLE music_queue VALIDATE CONSTRAINT fk_music_queue_sessions;
        END $$;
        """,
    ),
)


async def init_schema(pool) -> None:
    """Create and upgrade only the tables used by the music architecture."""
    async with pool.acquire() as connection:
        async with connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock($1)", MIGRATION_LOCK_KEY)
            await connection.execute(SCHEMA_SQL)
            await connection.execute(
                """
                CREATE TABLE IF NOT EXISTS _music_schema_migrations (
                    name TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            applied = {
                row["name"]
                for row in await connection.fetch("SELECT name FROM _music_schema_migrations")
            }
            for name, sql in MIGRATIONS:
                if name in applied:
                    continue
                await connection.execute(sql)
                await connection.execute(
                    "INSERT INTO _music_schema_migrations (name) VALUES ($1)",
                    name,
                )
            await connection.execute(POST_MIGRATION_INDEXES_SQL)
    logger.info("Schema PostgreSQL de musica inicializado ou atualizado")
