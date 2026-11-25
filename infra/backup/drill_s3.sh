#!/bin/sh
# Restore drill for the ENCRYPTED S3 off-site copies.
#
# Proves the remote copy is not just present but usable: download the newest
# object from the bucket, verify its ciphertext checksum, decrypt it with the
# configured passphrase, restore it into a throwaway database and compare
# core-table row counts against the live database. Exits 0 only if every
# step passed.
#
# Run (same environment as backup.sh, plus S3/passphrase):
#   sh /scripts/drill_s3.sh
#
# DRILL_DB defaults to brightloop_s3_drill and is always dropped first.

set -eu

DRILL_DB="${DRILL_DB:-brightloop_s3_drill}"
BUCKET="${BACKUP_S3_BUCKET:-}"
PREFIX="${BACKUP_S3_PREFIX:-brightloop/}"

if [ -z "${BUCKET}" ]; then
    echo "[drill-s3] BACKUP_S3_BUCKET is not set" >&2
    exit 2
fi
if [ -z "${BACKUP_ENCRYPTION_PASSPHRASE:-}" ]; then
    echo "[drill-s3] BACKUP_ENCRYPTION_PASSPHRASE is not set" >&2
    exit 2
fi

export AWS_ACCESS_KEY_ID="${BACKUP_S3_ACCESS_KEY_ID:-}"
export AWS_SECRET_ACCESS_KEY="${BACKUP_S3_SECRET_ACCESS_KEY:-}"
export AWS_DEFAULT_REGION="${BACKUP_S3_REGION:-us-east-1}"
AWS_ARGS=""
if [ -n "${BACKUP_S3_ENDPOINT_URL:-}" ]; then
    AWS_ARGS="--endpoint-url ${BACKUP_S3_ENDPOINT_URL}"
    export AWS_CONFIG_FILE=/tmp/aws-config
    printf '[default]\ns3 =\n    addressing_style = path\n' > "${AWS_CONFIG_FILE}"
fi

echo "[drill-s3] listing s3://${BUCKET}/${PREFIX}"
remote_key="$(aws ${AWS_ARGS} s3 ls "s3://${BUCKET}/${PREFIX}" \
    | awk '$4 ~ /\.dump\.enc$/ {print $4}' | sort | tail -n 1)"
if [ -z "${remote_key}" ]; then
    echo "[drill-s3] no .dump.enc objects found" >&2
    exit 1
fi
echo "[drill-s3] newest object: ${remote_key}"

work="/tmp/s3-drill"
rm -rf "${work}"
mkdir -p "${work}"
aws ${AWS_ARGS} s3 cp "s3://${BUCKET}/${PREFIX}${remote_key}" "${work}/${remote_key}" --only-show-errors
aws ${AWS_ARGS} s3 cp "s3://${BUCKET}/${PREFIX}${remote_key}.sha256" "${work}/${remote_key}.sha256" --only-show-errors

echo "[drill-s3] verifying ciphertext checksum"
(cd "${work}" && sha256sum -c "${remote_key}.sha256")

echo "[drill-s3] decrypting"
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 \
    -pass env:BACKUP_ENCRYPTION_PASSPHRASE \
    -in "${work}/${remote_key}" -out "${work}/restored.dump"

echo "[drill-s3] restoring into ${DRILL_DB}"
psql -d postgres -c "DROP DATABASE IF EXISTS \"${DRILL_DB}\"" >/dev/null
psql -d postgres -c "CREATE DATABASE \"${DRILL_DB}\"" >/dev/null
pg_restore --no-owner --role "${PGUSER}" -d "${DRILL_DB}" "${work}/restored.dump"

echo "[drill-s3] comparing row counts (live vs remote-restored)"
fail=0
for table in users products plans prices subscriptions invoices payments; do
    live="$(psql -d "${PGDATABASE}" -tAc "SELECT count(*) FROM ${table}")"
    copy="$(psql -d "${DRILL_DB}" -tAc "SELECT count(*) FROM ${table}")"
    if [ "${live}" = "${copy}" ]; then
        echo "[drill-s3] ok ${table}: ${copy} rows"
    else
        echo "[drill-s3] MISMATCH ${table}: live=${live} restored=${copy}"
        fail=1
    fi
done

psql -d postgres -c "DROP DATABASE \"${DRILL_DB}\"" >/dev/null
rm -rf "${work}"

if [ "${fail}" = "1" ]; then
    echo "[drill-s3] FAILED: row counts diverged"
    exit 1
fi
echo "[drill-s3] PASSED"
