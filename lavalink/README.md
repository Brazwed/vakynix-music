# Lavalink Runtime

This directory runs the isolated runtime required by the music bots:

- PostgreSQL 16 on `127.0.0.1:5433`
- Lavalink 4 on `127.0.0.1:2333`
- yt-cipher on `127.0.0.1:8001`
- YouTube Source plugin downloaded by Lavalink at startup

Spotify credentials belong only in the root `.env`: the mother resolves Spotify
metadata and sends YouTube searches to the child. Lavalink does not load Spotify
directly in this architecture.

The services are intentionally bound to loopback. The child worker connects with
`FILHO_LAVALINK_HOST=127.0.0.1`, `FILHO_LAVALINK_PORT=2333`, and the same value
for `FILHO_LAVALINK_PASSWORD` and `LAVALINK_PASSWORD`.

## Setup

1. Create `lavalink/.env` from `.env.example` with unique random passwords.
2. Generate `lavalink/.secrets/postgres_password` on the deployment host with
   mode `600`. Docker mounts it only into PostgreSQL; do not version or share it.
3. After completing YouTube OAuth, store its refresh token in
   `lavalink/.secrets/youtube-oauth.yml` using the `plugins.youtube.oauth.refreshToken`
   YAML path. This local file is loaded as optional Spring configuration and is
   ignored by Git. It must be readable by the Lavalink container user (UID 322)
   with mode `600`.
4. Configure the root `DATABASE_URL` with that PostgreSQL password and local port
   `5433`, then set the matching `FILHO_LAVALINK_PASSWORD` in that same root
   `.env` used by each child.
5. Start the stack from this directory with `docker compose --env-file .env up -d`.
6. Start the mother, then each child worker.

No JAR or plugin binary is copied from the original project. The official Docker
image provides Lavalink, and `application.yml` resolves the plugins from Maven.
This avoids carrying binaries or credentials into this extracted project.

The audio settings, source clients, filters, buffering, remote cipher, metrics,
and request logging mirror the VPS configuration. Its YouTube OAuth refresh token
is deliberately not copied; add a local token only if OAuth is required.
