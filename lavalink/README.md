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

## Rollback procedure

Before a production update, record the deployed Git commit and the exact image
references/digests currently running. A mutable tag such as `4-alpine` is not
sufficient to identify the old image after the fact.

If playback regresses:

1. Stop the mother and child workers so they do not keep issuing playback requests.
2. Restore the last known-good application commit/configuration using your normal
   deployment procedure. Keep the prior Lavalink image digest and yt-cipher image
   available; do not assume a moving tag still points to the same image.
3. From this directory, recreate only the audio services with the restored config:
   `docker compose --env-file .env up -d --force-recreate lavalink yt-cipher`.
4. Wait for the Lavalink health check to pass, then start the mother and one child
   and verify a short YouTube playback before bringing the remaining children back.
5. Do **not** run `docker compose down -v` or remove `postgres-data`; the rollback
   must preserve the music database and queue/session history.

This is a runbook, not proof that rollback has been exercised. The actual rollback
test remains pending until a controlled deployment can verify the previous image
references and successful playback.

The audio settings, source clients, filters, buffering, remote cipher, metrics,
and request logging mirror the VPS configuration. OAuth credentials are never
stored in versioned configuration.
