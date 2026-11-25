#!/bin/sh
# Scheduled logical backups of the Brightloop Postgres database.
#
# Runs pg_dump (custom format) on an interval loop into /backups, keeping the
# newest BACKUP_RETENTION_COUNT files and a sha256 manifest per dump. Set
# BACKUP_ONESHOT=1 to dump once and exit (used by scripts and schedulers that
# prefer to drive the schedule themselves).
#
# Connection comes from the PG* environment variables (see the `backup`
# service in infra/docker-compose.yml). Logs are plain lines on stdout.

INTERVAL_HOURS="${BACKUP_INTERVAL_HOURS:-24}"
RETENTION="${BACKUP_RETENTION_COUNT:-14}"
ONESHOT="${BACKUP_ONESHOT:-0}"

prune_old_backups() {
    # ls -1t: newest first; delete everything after the first RETENTION files.
    ls -1t /backups/*.dump 2>/dev/null | tail -n "+$((RETENTION + 1))" | while IFS= read -r old_file; do
        echo "[backup] pruning ${old_file}"
        rm -f "${old_file}" "${old_file}.sha256"
    done
}

dump_once() {
    timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
    file="/backups/${PGDATABASE}_${timestamp}.dump"
    echo "[backup] dumping ${PGDATABASE} to ${file}"
    if ! pg_dump -Fc -f "${file}"; then
        echo "[backup] FAILED: pg_dump exited non-zero; removing partial file"
        rm -f "${file}"
        return 1
    fi
    sha256sum "${file}" > "${file}.sha256"
    echo "[backup] wrote $(du -h "${file}" | cut -f1) (sha256 manifest alongside)"
    prune_old_backups
    # Off-site copy-out (Stage D Phase 29): opt-in via OFFSITE_DIR.
    if [ -n "${OFFSITE_DIR:-}" ]; then
        if sh /scripts/offsite.sh; then
            echo "[backup] off-site copy done"
        else
            echo "[backup] FAILED: off-site copy (see offsite.status)"
        fi
    fi
    # Encrypted S3-compatible copy (Phase 57): opt-in via BACKUP_S3_BUCKET.
    # This is the genuinely remote rail; the filesystem copy above remains a
    # second local location when both are configured.
    if [ -n "${BACKUP_S3_BUCKET:-}" ]; then
        if sh /scripts/offsite_s3.sh; then
            echo "[backup] encrypted S3 copy done"
        else
            echo "[backup] FAILED: encrypted S3 copy (see offsite_s3.status)"
        fi
    fi
}

if [ "${ONESHOT}" = "1" ]; then
    dump_once
    exit $?
fi

echo "[backup] starting loop: every ${INTERVAL_HOURS}h, keeping ${RETENTION} dumps"
while true; do
    if ! dump_once; then
        echo "[backup] retrying at the next interval"
    fi
    sleep "$((INTERVAL_HOURS * 3600))"
done
