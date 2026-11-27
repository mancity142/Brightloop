#!/bin/sh
# Encrypted S3-compatible off-site copy of Brightloop database backups.
#
# This is the transport the backup policy prefers (DECISIONS-057: rent
# transport, never the ledger). It never uploads plaintext: the dump is
# encrypted client-side with openssl AES-256-CBC (PBKDF2) before it leaves
# the machine. The passphrase is supplied by environment and never written
# to disk by this script.
#
# Contract, in order (same guarantee as offsite.sh):
#   1. verify the newest /backups/*.dump against its .sha256 manifest;
#   2. encrypt it client-side to <name>.dump.enc and hash the ciphertext;
#   3. upload ciphertext + checksum manifest to the bucket;
#   4. download the object back, verify the ciphertext checksum, decrypt it,
#      and verify the plaintext checksum against the original manifest -
#      an upload that cannot be proven round-trip is a failure;
#   5. prune remote copies beyond BACKUP_S3_RETENTION_COUNT;
#   6. record offsite_s3.status and exit non-zero on any failure.
#
# Configuration (all via environment; see docs/BACKUPS.md):
#   BACKUP_S3_BUCKET                 required to enable this path
#   BACKUP_S3_PREFIX                 default "brightloop/"
#   BACKUP_S3_ENDPOINT_URL           S3-compatible endpoint (MinIO/Backblaze);
#                                    empty = real AWS S3
#   BACKUP_S3_REGION                 default "us-east-1"
#   BACKUP_S3_ACCESS_KEY_ID,
#   BACKUP_S3_SECRET_ACCESS_KEY      credentials (use an S3-scoped key)
#   BACKUP_S3_RETENTION_COUNT        default 14 (remote copies kept)
#   BACKUP_ENCRYPTION_PASSPHRASE     required; never stored by this script
#
# Run standalone against the newest dump:
#   sh /scripts/offsite_s3.sh

set -u

BUCKET="${BACKUP_S3_BUCKET:-}"
PREFIX="${BACKUP_S3_PREFIX:-brightloop/}"
RETENTION="${BACKUP_S3_RETENTION_COUNT:-14}"
STATUS_DIR="${BACKUP_STATUS_DIR:-/status}"
now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

record_status() {
    echo "$1" > /backups/offsite_s3.status 2>/dev/null
}

write_status_file() {
    [ -d "${STATUS_DIR}" ] || return 0
    tmp="${STATUS_DIR}/.s3.tmp"
    {
        printf '# Written by infra/backup at %s\n' "$now"
        printf 'billing_backup_last_s3_verified_timestamp_seconds %s\n' "$(date -u +%s)"
    } > "${tmp}" 2>/dev/null && mv "${tmp}" "${STATUS_DIR}/s3.prom" 2>/dev/null
    return 0
}

fail() {
    echo "[offsite-s3] FAILED: $2"
    record_status "OFFSITE_S3_FAILED $1 ${now}"
    exit 1
}

if [ -z "${BUCKET}" ]; then
    echo "[offsite-s3] no BACKUP_S3_BUCKET configured; skipping"
    exit 0
fi

if [ -z "${BACKUP_ENCRYPTION_PASSPHRASE:-}" ]; then
    fail no_passphrase "BACKUP_ENCRYPTION_PASSPHRASE is not set; refusing to upload plaintext"
fi

export AWS_ACCESS_KEY_ID="${BACKUP_S3_ACCESS_KEY_ID:-}"
export AWS_SECRET_ACCESS_KEY="${BACKUP_S3_SECRET_ACCESS_KEY:-}"
export AWS_DEFAULT_REGION="${BACKUP_S3_REGION:-us-east-1}"
AWS_ARGS=""
if [ -n "${BACKUP_S3_ENDPOINT_URL:-}" ]; then
    AWS_ARGS="--endpoint-url ${BACKUP_S3_ENDPOINT_URL}"
    # Custom endpoints (MinIO, s3mock, Backblaze) want path-style addressing;
    # AWS S3 itself keeps the default virtual-hosted style.
    export AWS_CONFIG_FILE=/tmp/aws-config
    printf '[default]\ns3 =\n    addressing_style = path\n' > "${AWS_CONFIG_FILE}"
fi

latest="$(ls -1t /backups/*.dump 2>/dev/null | head -n 1)"
if [ -z "${latest}" ]; then
    fail no_dump "no dumps found in /backups"
fi

manifest="${latest}.sha256"
expected="$(cut -d' ' -f1 "${manifest}" 2>/dev/null)"
actual="$(sha256sum "${latest}" | cut -d' ' -f1)"
if [ -z "${expected}" ] || [ "${expected}" != "${actual}" ]; then
    fail checksum_local "checksum mismatch on ${latest}; refusing to encrypt/upload a corrupt dump"
fi

base="$(basename "${latest}")"
key="${PREFIX}${base}.enc"
cipher_tmp="/tmp/${base}.enc"
roundtrip_tmp="/tmp/${base}.roundtrip.enc"
plain_roundtrip_tmp="/tmp/${base}.roundtrip.plain"
rm -f "${cipher_tmp}" "${roundtrip_tmp}" "${plain_roundtrip_tmp}"

echo "[offsite-s3] encrypting ${base} (AES-256-CBC, PBKDF2, client-side)"
if ! openssl enc -aes-256-cbc -salt -pbkdf2 -iter 200000 \
        -pass env:BACKUP_ENCRYPTION_PASSPHRASE \
        -in "${latest}" -out "${cipher_tmp}"; then
    fail encrypt "openssl failed to encrypt ${base}"
fi

cipher_sha="$(sha256sum "${cipher_tmp}" | cut -d' ' -f1)"
printf '%s  %s\n' "${cipher_sha}" "${base}.enc" > "${cipher_tmp}.sha256"

echo "[offsite-s3] uploading s3://${BUCKET}/${key}"
if ! aws ${AWS_ARGS} s3 cp "${cipher_tmp}" "s3://${BUCKET}/${key}" --only-show-errors; then
    rm -f "${cipher_tmp}" "${cipher_tmp}.sha256"
    fail upload "aws s3 cp failed"
fi
if ! aws ${AWS_ARGS} s3 cp "${cipher_tmp}.sha256" "s3://${BUCKET}/${key}.sha256" --only-show-errors; then
    rm -f "${cipher_tmp}" "${cipher_tmp}.sha256"
    fail upload_manifest "aws s3 cp of the checksum manifest failed"
fi
# Row counts only (no PII); kept next to the ciphertext so a remote drill can
# verify the restored database against the dump-time manifest.
if [ -f "${latest}.manifest.json" ]; then
    if ! aws ${AWS_ARGS} s3 cp "${latest}.manifest.json" "s3://${BUCKET}/${key}.manifest.json" --only-show-errors; then
        rm -f "${cipher_tmp}" "${cipher_tmp}.sha256"
        fail upload_row_manifest "aws s3 cp of the row-count manifest failed"
    fi
fi

echo "[offsite-s3] re-downloading and proving the round trip"
if ! aws ${AWS_ARGS} s3 cp "s3://${BUCKET}/${key}" "${roundtrip_tmp}" --only-show-errors; then
    fail download "could not download the uploaded object"
fi
roundtrip_sha="$(sha256sum "${roundtrip_tmp}" | cut -d' ' -f1)"
if [ "${roundtrip_sha}" != "${cipher_sha}" ]; then
    fail checksum_remote "downloaded ciphertext does not match the uploaded bytes"
fi
if ! openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 \
        -pass env:BACKUP_ENCRYPTION_PASSPHRASE \
        -in "${roundtrip_tmp}" -out "${plain_roundtrip_tmp}"; then
    fail decrypt "openssl failed to decrypt the downloaded object"
fi
decrypted_sha="$(sha256sum "${plain_roundtrip_tmp}" | cut -d' ' -f1)"
if [ "${decrypted_sha}" != "${actual}" ]; then
    fail checksum_plaintext "decrypted object does not match the original dump"
fi

# Prune remote copies (keys end in .dump.enc; the ISO timestamps sort
# chronologically). Never prune the copy just uploaded.
remote_list="$(aws ${AWS_ARGS} s3 ls "s3://${BUCKET}/${PREFIX}" 2>/dev/null \
    | awk '$4 ~ /\.dump\.enc$/ {print $4}' | sort)"
remote_count="$(printf '%s\n' "${remote_list}" | grep -c '\.dump\.enc$' || true)"
if [ "${remote_count}" -gt "${RETENTION}" ]; then
    printf '%s\n' "${remote_list}" | head -n "$((remote_count - RETENTION))" | while IFS= read -r old_key; do
        [ -n "${old_key}" ] || continue
        [ "${old_key}" = "${base}.enc" ] && continue
        echo "[offsite-s3] pruning s3://${BUCKET}/${PREFIX}${old_key}"
        aws ${AWS_ARGS} s3 rm "s3://${BUCKET}/${PREFIX}${old_key}" --only-show-errors || true
        aws ${AWS_ARGS} s3 rm "s3://${BUCKET}/${PREFIX}${old_key}.sha256" --only-show-errors || true
        aws ${AWS_ARGS} s3 rm "s3://${BUCKET}/${PREFIX}${old_key}.manifest.json" --only-show-errors || true
    done
fi

rm -f "${cipher_tmp}" "${cipher_tmp}.sha256" "${roundtrip_tmp}" "${plain_roundtrip_tmp}"
record_status "OFFSITE_S3_OK ${key} ${cipher_sha} ${now}"
write_status_file
echo "[offsite-s3] OK: ${key} encrypted, uploaded and round-trip verified"
