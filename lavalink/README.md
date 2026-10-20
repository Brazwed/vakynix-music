# Lavalink Runtime

This directory runs the isolated runtime required by the music bots:

- PostgreSQL 16 on `127.0.0.1:5433`
- Lavalink 4.2.2 on `127.0.0.1:2333`
- yt-cipher on `127.0.0.1:8001`
- YouTube Source plugin 1.18.2, downloaded by Lavalink at startup

Spotify credentials belong only in the root `.env`: the mother resolves Spotify
metadata and sends YouTube searches to the child. Lavalink does not load Spotify
directly in this architecture.

## Configuration files

There are two environment files because they configure different processes:

- Root `.env`, copied from [../.env.example](../.env.example): Discord tokens,
  Spotify credentials, PostgreSQL connection URL, and child-to-Lavalink connection.
- `lavalink/.env`, copied from [this directory's .env.example](.env.example):
  `LAVALINK_PASSWORD`, `YT_CIPHER_PASSWORD`, and PostgreSQL database/user names.
- `lavalink/.secrets/postgres_password`: PostgreSQL password mounted into the
  database container. Keep it local and restrict permissions.

The child worker's `FILHO_LAVALINK_PASSWORD` must match the Lavalink server's
`LAVALINK_PASSWORD`. The root `DATABASE_URL` must use the same PostgreSQL
password and host port `5433` when the Python processes run directly on the host.

The services are intentionally bound to loopback. The child worker connects with
`FILHO_LAVALINK_HOST=127.0.0.1`, `FILHO_LAVALINK_PORT=2333`, and the matching
password variables.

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
   `5433`, then set the matching `FILHO_LAVALINK_PASSWORD` in the root `.env`.
5. Start the stack from this directory with `docker compose --env-file .env up -d`.
6. Start the mother, then each child worker.

No JAR or plugin binary is copied from the original project. The official Docker
image provides Lavalink, and `application.yml` resolves the plugin from Maven.
The YouTube OAuth refresh token is deliberately not copied; add a local token only
if OAuth is required.

## Version policy

Lavalink is pinned to the `4.2.2-alpine` image tag and the YouTube Source plugin
is pinned to `1.18.2`. The yt-cipher source context is pinned to upstream commit
`1e1fd8e2f34ca90cf23545be72e46307bd3d3d2a` and built locally as
`deploy-yt-cipher:1e1fd8e`; the Compose service uses the upstream-supported
`OVERRIDE_PLAYER_VARIANT=IAS` setting.

The upstream yt-cipher Dockerfile still uses the moving `denoland/deno:latest`
base image, so the build is not fully reproducible yet. PostgreSQL remains on the
`postgres:16-alpine` patch-floating tag. Verify release notes and run an audio
smoke test before changing runtime versions.

The audio settings, source clients, filters, buffering, remote cipher, metrics,
and request logging mirror the VPS configuration. OAuth credentials are never
stored in versioned configuration.
