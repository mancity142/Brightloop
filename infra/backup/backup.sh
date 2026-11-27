#!/bin/sh
# Scheduled logical backups of the Brightloop Postgres database.
#
# Runs pg_dump (custom format) on an interval loop into /backups, keeping the
# newest BACKUP_RETENTION_COUNT dumps and a sha256 manifest per dump. Set
# BACKUP_ONESHOT=1 to dump once and exit (used by scripts and schedulers that
# prefer to drive the schedule themselves); in that mode every failure --
# including the off-site rails -- is propagated as a non-zero exit code.
#
# Phase 60 additions:
#   * --lock-wait-timeout: a long-running transaction can no longer block the
#     dump indefinitely (BACKUP_LOCK_WAIT_TIMEOUT, default 10s).
#   * <dump>.manifest.json: row counts for the core tables, captured
#     immediately after the dump. The restore drill compares the restored
#     database against this manifest.
#   * /status/local.prom: Unix time of the last dump whose sha256 manifest was
#     re-verified. The backend republishes it as a `billing_backup_*` gauge so
#     Prometheus can alert on backup freshness without scraping this container.
#
# Connection comes from the PG* environment variables (see the `backup`
# service in infra/docker-compose.yml). Logs are plain lines on stdout.

INTERVAL_HOURS="${BACKUP_INTERVAL_HOURS:-24}"
RETENTION="${BACKUP_RETENTION_COUNT:-14}"
ONESHOT="${BACKUP_ONESHOT:-0}"
LOCK_WAIT="${BACKUP_LOCK_WAIT_TIMEOUT:-10s}"
STATUS_DIR="${BACKUP_STATUS_DIR:-/status}"

# Tables whose row counts go into the manifest and are checked by the drill.
# Keep this list in sync with infra/backup/drill_ephemeral.py.
CORE_TABLES="users products plans prices subscriptions invoices invoice_line_items payments refunds tax_rates outbox_emails webhook_deliveries"

write_status_file() {
    # write_status_file <rail> <metric-name> <value>
    # One small *.prom per rail; the backend whitelists the metric names it
    # will republish (see app/api/health.py).
    rail="$1"
    metric="$2"
    value="$3"
    [ -d "${STATUS_DIR}" ] || return 0
    tmp="${STATUS_DIR}/.${rail}.tmp"
    {
        printf '# Written by infra/backup at %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
        printf '%s %s\n' "${metric}" "${value}"
    } > "${tmp}" 2>/dev/null && mv "${tmp}" "${STATUS_DIR}/${rail}.prom" 2>/dev/null
    return 0
}

write_row_manifest() {
    # Capture row counts immediately after the dump. A concurrent write can
    # make the drill's comparison conservative (it fails loudly) but can never
    # make a broken restore pass.
    file="$1"
    manifest="${file}.manifest.json"
    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    sql="SELECT json_build_object('dump', '$(basename "${file}")', 'created_at', '${now}', 'row_counts', json_object_agg(tbl, cnt)) FROM ("
    sep=""
    for table in ${CORE_TABLES}; do
        sql="${sql}${sep}SELECT '${table}' AS tbl, count(*) AS cnt FROM ${table}"
        sep=" UNION ALL "
    done
    sql="${sql}) counts;"
    if ! psql -v ON_ERROR_STOP=1 -tAc "${sql}" > "${manifest}.tmp"; then
        echo "[backup] FAILED: could not record row counts for ${file}"
        rm -f "${manifest}.tmp"
        return 1
    fi
    mv "${manifest}.tmp" "${manifest}"
    echo "[backup] wrote row-count manifest $(basename "${manifest}")"
    return 0
}

prune_old_backups() {
    # ls -1t: newest first; delete everything after the first RETENTION files.
    ls -1t /backups/*.dump 2>/dev/null | tail -n "+$((RETENTION + 1))" | while IFS= read -r old_file; do
        echo "[backup] pruning ${old_file}"
        rm -f "${old_file}" "${old_file}.sha256" "${old_file}.manifest.json"
    done
}

dump_once() {
    rc=0
    timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
    file="/backups/${PGDATABASE}_${timestamp}.dump"
    echo "[backup] dumping ${PGDATABASE} to ${file} (lock wait ${LOCK_WAIT})"
    if ! pg_dump -Fc --lock-wait-timeout="${LOCK_WAIT}" -f "${file}"; then
        echo "[backup] FAILED: pg_dump exited non-zero; removing partial file"
        rm -f "${file}"
        return 1
    fi
    sha256sum "${file}" > "${file}.sha256"
    if ! (cd /backups && sha256sum -c "$(basename "${file}").sha256" >/dev/null); then
        echo "[backup] FAILED: sha256 verification failed for ${file}"
        return 1
    fi
    echo "[backup] wrote $(du -h "${file}" | cut -f1) (sha256 manifest re-verified)"
    write_status_file local billing_backup_last_verified_timestamp_seconds "$(date -u +%s)"
    write_row_manifest "${file}" || rc=1
    prune_old_backups

    # Off-site copy-out (Stage D Phase 29): opt-in via OFFSITE_DIR.
    if [ -n "${OFFSITE_DIR:-}" ]; then
        if sh /scripts/offsite.sh; then
            echo "[backup] off-site copy done"
        else
            echo "[backup] FAILED: off-site copy (see offsite.status)"
            rc=1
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
            rc=1
        fi
    fi
    return "${rc}"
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
