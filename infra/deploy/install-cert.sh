#!/bin/sh
# Install an ACME-issued certificate into infra/certs and reload the edge.
#
# Run manually after `certbot certonly`, or automatically as certbot's
# --deploy-hook (certbot sets RENEWED_LINEAGE):
#
#   sh infra/deploy/install-cert.sh /etc/letsencrypt/live/billing.example.com
#   RENEWED_LINEAGE=/etc/letsencrypt/live/billing.example.com \
#     sh infra/deploy/install-cert.sh
#
# Override CERTS_DIR to install somewhere else (used by the shell smoke test).
# The swap is atomic per file; the edge is reloaded only when its container is
# running. The private key is installed as 0600.

set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname "$0")" && pwd)"
INFRA_DIR="$(CDPATH= cd -- "${SCRIPT_DIR}/.." && pwd)"
CERTS_DIR="${CERTS_DIR:-${INFRA_DIR}/certs}"
LINEAGE="${RENEWED_LINEAGE:-${1:-}}"

if [ -z "${LINEAGE}" ]; then
    echo "usage: RENEWED_LINEAGE=/etc/letsencrypt/live/<domain> $0" >&2
    echo "   or: $0 /etc/letsencrypt/live/<domain>" >&2
    exit 2
fi
if [ ! -f "${LINEAGE}/fullchain.pem" ] || [ ! -f "${LINEAGE}/privkey.pem" ]; then
    echo "[install-cert] missing fullchain.pem or privkey.pem in ${LINEAGE}" >&2
    exit 1
fi
if ! command -v openssl >/dev/null 2>&1; then
    echo "[install-cert] openssl is required to verify the key pair" >&2
    exit 1
fi

mkdir -p "${CERTS_DIR}"
tmp_crt="${CERTS_DIR}/.tls.crt.tmp.$$"
tmp_key="${CERTS_DIR}/.tls.key.tmp.$$"
trap 'rm -f "${tmp_crt}" "${tmp_key}"' EXIT HUP INT TERM

cp "${LINEAGE}/fullchain.pem" "${tmp_crt}"
cp "${LINEAGE}/privkey.pem" "${tmp_key}"
chmod 644 "${tmp_crt}"
chmod 600 "${tmp_key}"

# Refuse to replace a working pair with a mismatched certificate/key.
cert_pub="$(openssl x509 -in "${tmp_crt}" -noout -pubkey)"
key_pub="$(openssl pkey -in "${tmp_key}" -pubout)"
if [ "${cert_pub}" != "${key_pub}" ]; then
    echo "[install-cert] certificate and private key do not match" >&2
    exit 1
fi

mv -f "${tmp_crt}" "${CERTS_DIR}/tls.crt"
mv -f "${tmp_key}" "${CERTS_DIR}/tls.key"
trap - EXIT HUP INT TERM

if command -v docker >/dev/null 2>&1 && \
    docker compose -f "${INFRA_DIR}/docker-compose.prod.yml" ps -q edge 2>/dev/null | grep -q .; then
    docker compose -f "${INFRA_DIR}/docker-compose.prod.yml" exec -T edge nginx -s reload
    echo "[install-cert] installed ${LINEAGE} into ${CERTS_DIR} and reloaded edge"
else
    echo "[install-cert] installed ${LINEAGE} into ${CERTS_DIR} (edge not running; no reload)"
fi
