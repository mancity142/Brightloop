#!/bin/sh
# Restore a pg_dump archive into a target database.
#
# Usage: sh /scripts/restore.sh <backup-file> <target-db> [--replace]
#
# Creates <target-db> when missing. Verifies the sha256 manifest
# (<backup-file>.sha256) when present and refuses to restore a dump whose
# bytes do not match. With --replace, drops an existing <target-db> first
# (destructive: use only for throwaway drill/scratch databases).
#
# Never touches the live database unless <target-db> equals $PGDATABASE,
# which this script refuses to do by accident -- pass an explicit target.

FILE="${1:-}"
TARGET="${2:-}"
REPLACE="${3:-}"

if [ -z "${FILE}" ] || [ -z "${TARGET}" ]; then
    echo "usage: sh /scripts/restore.sh <backup-file> <target-db> [--replace]" >&2
    exit 2
fi

if [ ! -f "${FILE}" ]; then
    echo "[restore] no such file: ${FILE}" >&2
    exit 2
fi

if [ -f "${FILE}.sha256" ]; then
    echo "[restore] verifying sha256 manifest"
    if ! (cd "$(dirname "${FILE}")" && sha256sum -c "$(basename "${FILE}").sha256"); then
        echo "[restore] FAILED: checksum mismatch; refusing to restore" >&2
        exit 1
    fi
fi

if [ "${TARGET}" = "${PGDATABASE}" ]; then
    echo "[restore] refusing to restore over the live database '${PGDATABASE}'" >&2
    exit 2
fi

if [ "${REPLACE}" = "--replace" ]; then
    echo "[restore] dropping existing database ${TARGET}"
    psql -d postgres -c "DROP DATABASE IF EXISTS \"${TARGET}\""
fi

echo "[restore] ensuring database ${TARGET} exists"
if ! psql -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='${TARGET}'" | grep -q 1; then
    psql -d postgres -c "CREATE DATABASE \"${TARGET}\""
fi

echo "[restore] restoring ${FILE} into ${TARGET}"
# --exit-on-error: stop at the first pg_restore error instead of printing a
# warning and exiting 0. A drill must never report a partially restored
# database as a pass.
if ! pg_restore --no-owner --exit-on-error --role "${PGUSER}" -d "${TARGET}" "${FILE}"; then
    echo "[restore] FAILED: pg_restore reported errors (see above)" >&2
    exit 1
fi

echo "[restore] done: ${TARGET} restored from ${FILE}"
