# Backups & restore runbook

What exists, how to run it, how to prove it works. Measured values quoted
below are from the drills on 2026-11-15, 2026-11-23 and 2026-11-27 (see
`docs/PROGRESS.md`, Stage C Phase 22 and Phase 60).

## What exists

- **`infra/backup/backup.sh`** — `pg_dump -Fc --lock-wait-timeout=10s`
  (custom format) of the database into `/backups` (the `pgbackups`
  volume) on an interval loop (`BACKUP_INTERVAL_HOURS`, default 24).
  Each dump gets a `sha256sum` manifest (`<file>.sha256`) that is
  re-verified immediately, plus a `<file>.manifest.json` row-count
  manifest for the core tables. Retention keeps the newest
  `BACKUP_RETENTION_COUNT` (default 14) dumps and prunes the rest.
  `BACKUP_ONESHOT=1` dumps once and exits; in that mode any off-site/S3
  failure is propagated as a non-zero exit code.
- **`infra/backup/restore.sh`** — restores a dump into a target database:
  verifies the sha256 manifest first (refuses on mismatch), creates the
  target database if missing, refuses to restore over the live database,
  uses `pg_restore --exit-on-error`, and supports `--replace` for
  throwaway targets.
- **`infra/backup/drill.sh`** — the legacy same-server drill: fresh
  one-shot backup → sha256-verified restore into a throwaway database →
  row-count comparison of core tables → drop the throwaway. Exit 0 =
  passed.
- **`infra/backup/drill_ephemeral.py`** — the isolated drill (Phase 60):
  fresh or reused dump → sha256 verify → throwaway `postgres:16-alpine`
  with a tmpfs data directory and a loopback-only port → `pg_restore
  --no-owner --exit-on-error` → row counts against the manifest → ledger
  invariant reconciliation → clean teardown. This is the drill that
  proves the dump is self-contained on another server.
- **Compose service `backup`** (image `postgres:16-alpine`, profile
  `backups`): opt-in, so the demo stack stays minimal. It mounts the
  shared `backupstatus` volume at `/status`; the backend mounts the same
  volume read-only and republishes the verified timestamps as
  `billing_backup_*` gauges.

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

## Phase 60: verifiable manifests, freshness metrics, isolated drill

The dump contract gained three pieces of evidence:

1. **Row-count manifest.** `<dump>.manifest.json` is written immediately
   after the dump:
   `{"dump": "...", "created_at": "...", "row_counts": {"users": 52, ...}}`.
   It covers twelve core tables (`users`, `products`, `plans`, `prices`,
   `subscriptions`, `invoices`, `invoice_line_items`, `payments`,
   `refunds`, `tax_rates`, `outbox_emails`, `webhook_deliveries`). The
   list is duplicated in `backup.sh` and `drill_ephemeral.py`; keep them
   in sync.
2. **Verified-timestamp metrics.** `backup.sh` writes
   `billing_backup_last_verified_timestamp_seconds` into `/status/local.prom`
   only after re-verifying the sha256 manifest. `offsite.sh` writes
   `billing_backup_last_offsite_verified_timestamp_seconds` into
   `offsite.prom` only after the destination checksum matches.
   `offsite_s3.sh` writes
   `billing_backup_last_s3_verified_timestamp_seconds` into `s3.prom`
   only after the download/decrypt round trip matches. The backend
   whitelists those three names and republishes them on `/metrics`.
3. **Failure propagation.** In `BACKUP_ONESHOT=1` mode, a failed
   off-site or S3 rail makes `backup.sh` exit non-zero. The scheduled
   loop logs the failure and retries at the next interval.

### Isolated ephemeral drill

```bash
# Fresh dump of a running database, restore into a throwaway Postgres.
cd backend
uv run python ../infra/backup/drill_ephemeral.py \
  --source-container infra-db-1 \
  --source-db brightloop \
  --source-user brightloop

# Or drill the dump the backup service just wrote:
docker compose -f infra/docker-compose.yml --profile backups run --rm \
  -e BACKUP_ONESHOT=1 backup sh /scripts/backup.sh
uv run python ../infra/backup/drill_ephemeral.py \
  --reuse-dump-from infra-backup-1:/backups/brightloop_....dump \
  --source-container infra-db-1 --source-db brightloop --source-user brightloop
```

The drill verifies the sha256 manifest, starts `postgres:16-alpine` with
`--tmpfs /var/lib/postgresql/data` and `-p 127.0.0.1:<free port>:5432`,
restores with `pg_restore --no-owner --exit-on-error`, compares every
manifest row count, runs
`uv run python -m app.scripts.check_invariants --json` against the
restored database, and removes the container. `--skip-invariants` checks
only the restore; `--keep` leaves the container and temp files for
debugging.

**Measured on 2026-11-27** against a freshly migrated + seeded
`brightloop_phase2` (`0018_audit_log`): dump 176 KB, sha256 OK,
`pg_restore` clean, all 12 row counts matched (users 52, products 1,
plans 9, prices 18, subscriptions 50, invoices 100, invoice_line_items
100, payments 78, refunds 0, tax_rates 1, outbox_emails 0,
webhook_deliveries 0), ledger invariants `total=0`, drill **PASSED**,
container removed. The first run failed correctly on four
`canceled_without_timestamp` rows in the long-lived `brightloop_e2e`
database and on the seed; the seed was fixed (a canceled subscription
now gets a past `canceled_at`) and the invariant stayed strict. A
regression test asserts the seeded ledger has zero violations. On
**2026-11-29** the four legacy rows in `brightloop_e2e` were backfilled
with `canceled_at = created_at` (an idempotent one-off `UPDATE`), so the
long-lived E2E database now reports `total=0` before every drill.

**Concurrency caveat**: row counts are captured immediately after
`pg_dump`, not from the dump's internal snapshot. A write between the
two can make the drill fail conservatively; it can never make a broken
restore pass. Stop writers or retry when drilling a live database.

## Known limitations (see also docs/SCOPE_AND_LIMITATIONS.md)

- **Logical dumps only** — no WAL archiving, no point-in-time recovery;
  the recovery point is the last dump. Data written between dumps is lost
  up to `BACKUP_INTERVAL_HOURS`.
- **Demo credentials in the compose service** (`PGPASSWORD: brightloop`) —
  a production deployment must inject real secrets (see the hardened
  production notes).
- **No automated failover/replication** — single Postgres instance.
- **Row counts are a conservative check** — they are captured immediately
  after `pg_dump`, not from its internal snapshot, so a concurrent write
  can make the drill fail; it cannot make a broken restore pass.
- **Backup freshness alerts require the `backups` profile** — a
  deployment that runs Prometheus but never runs backups will page
  (`BrightloopBackupMissing`), by design: it has no verified backup.

## Off-site copy-out (Stage D Phase 29)

Every successful dump is now also copied out and re-verified at a second
location. `infra/backup/offsite.sh` (invoked automatically by
`backup.sh` when `OFFSITE_DIR` is set; the compose service ships it on
with `OFFSITE_DIR=/offsite`, bind-mounted to `infra/offsite-backups/`):

1. verifies the newest dump against its sha256 manifest — a corrupt
   dump is **never** copied;
2. copies dump + sha256 manifest + row-count manifest (temp file +
   rename: no half-written copies);
3. re-verifies the checksum **at the destination** (transfer integrity);
4. prunes old copies (`OFFSITE_RETENTION_COUNT`, default 14);
5. writes `offsite.status` (`OFFSITE_OK <file> <utc>` /
   `OFFSITE_FAILED <reason> <utc>`) into both `/backups` and the
   off-site dir, writes the destination-verified timestamp to
   `/status/offsite.prom`, and exits non-zero on any failure. An
   unverified copy never claims success.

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

## Encrypted S3-compatible off-site copies (Phase 57)

The filesystem copy above is a second location on the same host. The
genuinely remote rail is `infra/backup/offsite_s3.sh`, run by `backup.sh`
whenever `BACKUP_S3_BUCKET` is set. It uploads **ciphertext only**: the
dump is encrypted client-side with OpenSSL AES-256-CBC + PBKDF2 (200,000
iterations) before it leaves the container. The bucket never sees a
plaintext `PGDMP` stream.

Configuration (all from `infra/.env`; see `.env.example`):

| Variable | Purpose |
| --- | --- |
| `BACKUP_S3_BUCKET` | Bucket name. Blank disables the rail. |
| `BACKUP_S3_PREFIX` | Key prefix, default `brightloop/`. |
| `BACKUP_S3_ENDPOINT_URL` | S3-compatible endpoint (MinIO, s3mock, B2). Empty = AWS S3. |
| `BACKUP_S3_REGION` | Default `us-east-1`. |
| `BACKUP_S3_ACCESS_KEY_ID` / `BACKUP_S3_SECRET_ACCESS_KEY` | Scoped credentials. |
| `BACKUP_S3_RETENTION_COUNT` | Remote copies kept, default 14. |
| `BACKUP_ENCRYPTION_PASSPHRASE` | **Required** when a bucket is set; never written by the script. |

The contract, in order:

1. verify the newest local dump against its `.sha256` manifest;
2. encrypt it and hash the ciphertext;
3. upload `<name>.dump.enc` + `<name>.dump.enc.sha256` and the
   row-count manifest (`<name>.dump.enc.manifest.json`);
4. download the object back, verify the ciphertext checksum, decrypt it,
   and verify the plaintext checksum against the local manifest - an
   upload that cannot be proven round-trip is a failure;
5. prune remote objects beyond the retention count (never the copy just
   uploaded);
6. write `offsite_s3.status` (`OFFSITE_S3_OK <key> <cipher-sha> <utc>` /
   `OFFSITE_S3_FAILED <reason> <utc>`), write the round-trip-verified
   timestamp to `/status/s3.prom`, and exit non-zero on any failure.

A bucket configured without a passphrase fails hard with
`OFFSITE_S3_FAILED no_passphrase`; the script never uploads plaintext.

### Restore drill for the remote copy

`infra/backup/drill_s3.sh` proves the remote copy is usable, not merely
present:

```bash
docker compose --profile backups run --rm \
  -e BACKUP_S3_BUCKET=... -e BACKUP_S3_ENDPOINT_URL=... \
  -e BACKUP_S3_ACCESS_KEY_ID=... -e BACKUP_S3_SECRET_ACCESS_KEY=... \
  -e BACKUP_ENCRYPTION_PASSPHRASE=... \
  backup sh /scripts/drill_s3.sh
```

It downloads the newest `.dump.enc`, verifies the ciphertext checksum,
decrypts it, restores into a throwaway database (`brightloop_s3_drill` by
default), compares core-table row counts against the live database, drops
the throwaway database and exits 0 only if every step passed.

**Drill (2026-11-23, measured, against `adobe/s3mock`)**: a 7.4 MB dump
was uploaded as `brightloop_20261123T134047Z.dump.enc`; the stored
object's header was `Salted__`, not `PGDMP`; the ciphertext checksum
matched; decryption reproduced the exact local plaintext SHA-256
(`810b83bc...dd7742f`); and the restored database matched live row counts
(users 2158, products 105, plans 115, prices 124, subscriptions 2193,
invoices 29534, payments 23027). `drill_s3.sh` printed `PASSED`. With
`BACKUP_S3_RETENTION_COUNT=1`, a second upload pruned the older object
and left exactly one ciphertext + manifest.

**Custody warning**: losing `BACKUP_ENCRYPTION_PASSPHRASE` loses every
remote backup. Store it in the deployment's secret manager, with a
documented recovery copy separate from the storage credentials. The
bucket credentials alone cannot decrypt anything.
