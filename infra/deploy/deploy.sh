#!/bin/sh
# Build and (re)start the hardened production stack on this host.
#
# Usage (on the deploy host, from anywhere):
#   sh infra/deploy/deploy.sh
#   sh infra/deploy/deploy.sh --bootstrap-certs
#   sh infra/deploy/deploy.sh --no-build
#
# --bootstrap-certs is only for the first run before a CA-issued certificate
# exists: it allows a missing/self-signed cert, generates the dev self-signed
# pair if needed so nginx can start on :80, and then you issue the real cert
# with certbot + install-cert.sh (see docs/PUBLIC_DEPLOYMENT.md).
#
# The script always starts the monitoring and backups profiles: a complete
# deployment includes Prometheus/Grafana/Alertmanager and the encrypted
# off-site backup rail. It runs prod_preflight.py first and refuses to touch
# Docker if any blocking check fails.

set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname "$0")" && pwd)"
INFRA_DIR="$(CDPATH= cd -- "${SCRIPT_DIR}/.." && pwd)"
cd "${INFRA_DIR}"

BOOTSTRAP=0
NO_BUILD=0
for arg in "$@"; do
    case "${arg}" in
        --bootstrap-certs) BOOTSTRAP=1 ;;
        --no-build) NO_BUILD=1 ;;
        -h|--help)
            sed -n '2,20p' "$0"
            exit 0
            ;;
        *)
            echo "[deploy] unknown option: ${arg}" >&2
            exit 2
            ;;
    esac
done

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
    PYTHON_BIN="python"
fi

PREFLIGHT_ARGS="--env-file ${INFRA_DIR}/.env --infra-dir ${INFRA_DIR} --write-runtime-files"
if [ "${BOOTSTRAP}" = "1" ]; then
    PREFLIGHT_ARGS="${PREFLIGHT_ARGS} --allow-bootstrap-certs"
fi
# shellcheck disable=SC2086
"${PYTHON_BIN}" "${INFRA_DIR}/deploy/prod_preflight.py" ${PREFLIGHT_ARGS}

if [ "${BOOTSTRAP}" = "1" ] && [ ! -s "${INFRA_DIR}/certs/tls.crt" ]; then
    echo "[deploy] no certificate found; generating the dev self-signed pair for bootstrap"
    sh "${INFRA_DIR}/gen-dev-certs.sh"
fi

COMPOSE="docker compose -f ${INFRA_DIR}/docker-compose.prod.yml --profile monitoring --profile backups"
UP_ARGS="up -d"
if [ "${NO_BUILD}" != "1" ]; then
    UP_ARGS="${UP_ARGS} --build"
fi

# shellcheck disable=SC2086
${COMPOSE} ${UP_ARGS}
# shellcheck disable=SC2086
${COMPOSE} ps

echo "[deploy] waiting for the edge health endpoint..."
i=1
while [ "${i}" -le 30 ]; do
    if curl -ksSf https://127.0.0.1/api/v1/health >/dev/null 2>&1; then
        echo "[deploy] health OK (docker compose ps above shows service state)"
        echo "[deploy] reminders: create the admin, run a backup drill, and verify a real alert/email"
        exit 0
    fi
    i=$((i + 1))
    sleep 2
done
echo "[deploy] edge health check did not pass within 60s; inspect: ${COMPOSE} logs backend edge" >&2
exit 1
