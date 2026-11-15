# Backups & restore runbook

What exists, how to run it, how to prove it works. Measured values quoted
below are from the drill run on 2026-11-15 (see `docs/PROGRESS.md`, Stage C
Phase 22).

## What exists

- **`infra/backup/backup.sh`** — `pg_dump -Fc` (custom format) of the
  database into `/backups` (the `pgbackups` volume) on an interval loop
  (`BACKUP_INTERVAL_HOURS`, default 24). Each dump gets a `sha256sum`
  manifest (`<file>.sha256`). Retention keeps the newest
  `BACKUP_RETENTION_COUNT` (default 14) dumps and prunes the rest.
  `BACKUP_ONESHOT=1` dumps once and exits (used by schedulers/scripts).
- **`infra/backup/restore.sh`** — restores a dump into a target database:
  verifies the sha256 manifest first (refuses on mismatch), creates the
  target database if missing, refuses to restore over the live database,
  and supports `--replace` for throwaway targets.
- **`infra/backup/drill.sh`** — the restore drill: fresh one-shot backup →
  sha256-verified restore into a throwaway database → row-count
  comparison of core tables → drop the throwaway. Exit 0 = passed.
- **Compose service `backup`** (image `postgres:16-alpine`, profile
  `backups`): opt-in, so the demo stack stays minimal.

## Start scheduled backups

```sh
docker compose -f infra/docker-compose.yml --profile backups up -d backup
```

Configuration (in the compose service): `BACKUP_INTERVAL_HOURS=24`,
`BACKUP_RETENTION_COUNT=14`. To drive the schedule from the host's own
cron/scheduler instead, run one-shot mode:

```sh
docker compose -f infra/docker-compose.yml --profile backups run --rm \
  -e BACKUP_ONESHOT=1 backup sh /scripts/backup.sh
```

## Restore (the steps you actually need in an incident)

```sh
# 1. List available dumps (newest last).
docker compose -f infra/docker-compose.yml --profile backups run --rm backup \
  sh -c "ls -1t /backups/*.dump"

# 2. Restore into a scratch database and inspect before touching anything.
docker compose -f infra/docker-compose.yml --profile backups run --rm backup \
  sh /scripts/restore.sh /backups/<file>.dump brightloop_scratch

# 3. Promote the scratch copy (drop live + rename) once verified manually.
docker compose -f infra/docker-compose.yml exec db \
  psql -U brightloop -d postgres \
  -c 'DROP DATABASE brightloop;' -c 'ALTER DATABASE brightloop_scratch RENAME TO brightloop;'
```

There is no single-command production cutover on purpose: step 3 deletes the
live database, so the runbook makes you inspect the restored copy first.

## Prove it still works (run the drill)

```sh
docker compose -f infra/docker-compose.yml --profile backups run --rm \
  backup sh /scripts/drill.sh
```

Measured on 2026-11-15 (seeded demo database, ~94k rows):

- Dump: **7.3 MB** custom-format archive + sha256 manifest.
- Restore: checksum `OK`, `pg_restore` clean.
- Row counts matched exactly: users **2084**, products **63**, plans **71**,
  prices **80**, subscriptions **2102**, invoices **29434**, payments **22967**.

Run the drill after major changes and before trusting a restore path for
the first time on any new deployment.

## Known limitations (see also docs/SCOPE_AND_LIMITATIONS.md)

- **Logical dumps only** — no WAL archiving, no point-in-time recovery;
  the recovery point is the last dump. Data written between dumps is lost
  up to `BACKUP_INTERVAL_HOURS`.
- **Single-node, single-volume** — `pgbackups` lives on the same Docker
  host as the database. Copy the volume contents off-site for real
  durability (e.g. `docker run --rm -v infra_pgbackups:/b -v <host>:/o
  alpine cp /b/. /o/`). No automated off-site rotation.
- **Demo credentials in the compose service** (`PGPASSWORD: brightloop`) —
  a production deployment must inject real secrets (see the hardened
  production notes).
- **No automated failover/replication** — single Postgres instance.
