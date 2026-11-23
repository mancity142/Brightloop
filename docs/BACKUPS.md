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

**Re-run on 2026-11-23 (dev stack, after the Phase 56 migrations were
applied only in tests/prod):** one-shot dump **7.4 MB** + manifest,
`OFFSITE_OK`, `sha256sum -c` **OK**, restore clean, row counts matched
exactly on all seven core tables (users 2158, products 105, plans 115,
prices 124, subscriptions 2193, invoices 29534, payments 23027), throwaway
database dropped, drill **PASSED**. The host-side SHA-256 of the off-site
copy was computed independently and matched the manifest byte-for-byte.
The corrupt-dump guard was re-exercised: a planted dump with a wrong
manifest was refused (`checksum mismatch; refusing to restore`) and no
target database was created or touched.

## Known limitations (see also docs/SCOPE_AND_LIMITATIONS.md)

- **Logical dumps only** — no WAL archiving, no point-in-time recovery;
  the recovery point is the last dump. Data written between dumps is lost
  up to `BACKUP_INTERVAL_HOURS`.
- **Demo credentials in the compose service** (`PGPASSWORD: brightloop`) —
  a production deployment must inject real secrets (see the hardened
  production notes).
- **No automated failover/replication** — single Postgres instance.

## Off-site copy-out (Stage D Phase 29)

Every successful dump is now also copied out and re-verified at a second
location. `infra/backup/offsite.sh` (invoked automatically by
`backup.sh` when `OFFSITE_DIR` is set; the compose service ships it on
with `OFFSITE_DIR=/offsite`, bind-mounted to `infra/offsite-backups/`):

1. verifies the newest dump against its sha256 manifest — a corrupt
   dump is **never** copied;
2. copies dump + manifest (temp file + rename: no half-written copies);
3. re-verifies the checksum **at the destination** (transfer integrity);
4. prunes old copies (`OFFSITE_RETENTION_COUNT`, default 14);
5. writes `offsite.status` (`OFFSITE_OK <file> <utc>` /
   `OFFSITE_FAILED <reason> <utc>`) into both `/backups` and the
   off-site dir, and exits non-zero on any failure. An unverified copy
   never claims success.

**Honest default**: the shipped target is a second location on the same
Docker host — better than a single volume, but not true off-site. For
real durability, point the bind mount at an NFS/SMB share on another
machine, or replace `offsite.sh` with an rclone/S3 push in your
deployment (the checksum-verify-copy-reverify contract is what must be
preserved, whatever transport you choose).

**Drill (2026-11-16, measured)**: one-shot cycle dumped 7.3 MB,
`OFFSITE_OK brightloop_20261116T094349Z.dump`; the destination file's
sha256, computed independently on the host, matched the manifest
byte-for-byte. The corrupt-dump guard was also exercised: a planted
fake dump was refused (`OFFSITE_FAILED checksum_local`, exit 1, nothing
copied to the off-site directory).
