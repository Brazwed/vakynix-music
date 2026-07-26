# VPS Logging

## Runtime Policy

- Mother and child processes write to systemd journal with separate identifiers.
- The mother also keeps rotating local files in `logs/`: 10 MB per file, 10 backups.
- Secret redaction applies before output reaches stdout or the rotating file.
- Lavalink file rotation is 10 MB per file with 30 retained files.
- Lavalink request logging is disabled by default because loadtrack query strings can be noisy.

## Journal Retention

`journald.conf.d/bot-mae-filhas.conf.example` is a global host policy, not an
application setting. Review disk capacity before installing it. It caps journal
usage at 1 GB, preserves 2 GB free, rotates files at 100 MB, and retains logs for
30 days.

## Events Worth Monitoring

- Child status changes to `error` or `offline`.
- Lavalink websocket disconnects or repeated retries.
- PostgreSQL connection failures.
- Music command dispatch failures and rate-limit spikes.

Do not enable Lavalink request logging permanently. Enable it temporarily only
while diagnosing playback failures, then disable it again.
