#!/bin/sh
# Off-site copy-out of Brightloop database backups (Stage D Phase 29).
#
# After every successful local dump this script:
#   1. picks the newest /backups/*.dump and verifies it against its
#      .sha256 manifest (a corrupt dump is never copied),
#   2. copies dump + manifest to $OFFSITE_DIR (temp file + rename, so the
#      destination never holds a half-written file),
#   3. re-verifies the checksum AT the destination (transfer integrity),
#   4. prunes old copies down to OFFSITE_RETENTION_COUNT,
#   5. records the result in offsite.status (in /backups and $OFFSITE_DIR)
#      and logs OFFSITE_OK / OFFSITE_FAILED; exits non-zero on failure.
#
# An unverified copy is not an off-site backup: this script never claims
# success it cannot prove. HONEST DEFAULT: the shipped $OFFSITE_DIR is a
# bind-mounted directory - a second location on the same Docker host,
# which already beats "only the pgbackups volume". For a genuinely remote
# copy, point the mount at an NFS/SMB share on another machine, or swap
# this script for an rclone/S3 push in your deployment
# (see docs/BACKUPS.md).

set -u

OFFSITE="${OFFSITE_DIR:-/offsite}"
RETENTION="${OFFSITE_RETENTION_COUNT:-14}"
STATUS_DIR="${BACKUP_STATUS_DIR:-/status}"
now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

record_status() {
    echo "$1" > /backups/offsite.status 2>/dev/null
    echo "$1" > "$OFFSITE/offsite.status" 2>/dev/null
}

write_status_file() {
    [ -d "${STATUS_DIR}" ] || return 0
    tmp="${STATUS_DIR}/.offsite.tmp"
    {
        printf '# Written by infra/backup at %s\n' "$now"
        printf 'billing_backup_last_offsite_verified_timestamp_seconds %s\n' "$(date -u +%s)"
    } > "${tmp}" 2>/dev/null && mv "${tmp}" "${STATUS_DIR}/offsite.prom" 2>/dev/null
    return 0
}

latest="$(ls -1t /backups/*.dump 2>/dev/null | head -n 1)"
if [ -z "${latest}" ]; then
    echo "[offsite] FAILED: no dumps found in /backups"
    record_status "OFFSITE_FAILED no_dump ${now}"
    exit 1
fi

manifest="${latest}.sha256"
expected="$(cut -d' ' -f1 "${manifest}" 2>/dev/null)"
actual="$(sha256sum "${latest}" | cut -d' ' -f1)"
if [ -z "${expected}" ] || [ "${expected}" != "${actual}" ]; then
    echo "[offsite] FAILED: checksum mismatch on ${latest}; refusing to copy a corrupt dump"
    record_status "OFFSITE_FAILED checksum_local ${now}"
    exit 1
fi

mkdir -p "${OFFSITE}"
dest="${OFFSITE}/$(basename "${latest}")"
if ! cp "${latest}" "${dest}.tmp" || ! mv "${dest}.tmp" "${dest}"; then
    echo "[offsite] FAILED: copy to ${OFFSITE} errored"
    record_status "OFFSITE_FAILED copy ${now}"
    rm -f "${dest}.tmp"
    exit 1
fi

dest_actual="$(sha256sum "${dest}" | cut -d' ' -f1)"
if [ "${actual}" != "${dest_actual}" ]; then
    echo "[offsite] FAILED: destination checksum mismatch on ${dest}; removing the bad copy"
    record_status "OFFSITE_FAILED checksum_remote ${now}"
    rm -f "${dest}"
    exit 1
fi
cp "${manifest}" "${OFFSITE}/"
if [ -f "${latest}.manifest.json" ]; then
    cp "${latest}.manifest.json" "${OFFSITE}/"
fi

ls -1t "${OFFSITE}"/*.dump 2>/dev/null | tail -n "+$((RETENTION + 1))" | while IFS= read -r old_file; do
    rm -f "${old_file}" "${old_file}.sha256" "${old_file}.manifest.json"
done

record_status "OFFSITE_OK $(basename "${latest}") ${now}"
write_status_file
echo "[offsite] OK: $(basename "${latest}") checksum-verified at ${OFFSITE}"
