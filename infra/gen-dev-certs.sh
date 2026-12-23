#!/bin/sh
# Generate a self-signed TLS cert for SMOKE-TESTING the hardened production
# stack on a dev machine. NOT FOR REAL DEPLOYMENTS - a self-signed cert
# gives no identity; production must mount a CA-issued certificate.
#
#   sh infra/gen-dev-certs.sh
#
# Writes infra/certs/tls.crt + infra/certs/tls.key (gitignored).

set -eu
DIR="$(cd "$(dirname "$0")" && pwd)/certs"
mkdir -p "${DIR}/acme"

echo "Generating self-signed dev certificate into ${DIR}"
openssl req -x509 -nodes -newkey rsa:2048 -days 30 \
    -keyout "${DIR}/tls.key" -out "${DIR}/tls.crt" \
    -subj "/CN=local.brightloop.test" \
    -addext "subjectAltName=DNS:local.brightloop.test,DNS:localhost,IP:127.0.0.1"

chmod 600 "${DIR}/tls.key"
echo "Done. Remember: dev-only."
