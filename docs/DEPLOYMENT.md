# Deployment runbook (hardened production stack)

How to run Brightloop Billing in a hardened mode on a single host with
Docker Compose. Measured verification results are quoted from the 2026-11-15
smoke test (Stage C Phase 24) and the Phase 60 hardening pass
(2026-11-27; see `docs/PROGRESS.md`).

## What makes this stack hardened (vs the demo stack)

`infra/docker-compose.prod.yml` is a **standalone** compose file — nothing
from the demo stack can leak in via overlay merge:

| Property | Demo stack | Production stack |
|---|---|---|
| Backend reachability | published on host :8000 | **no host ports** — only `edge` (`:80` redirect, TLS `:443`) |
| Database reachability | published :5432 | **no host ports** |
| TLS | none | nginx edge terminates TLS 1.2/1.3 with an explicit cipher list, HSTS, CSP (`script-src 'self'`), Permissions-Policy, COOP, nosniff + DENY frames |
| Request limits | none | `/api/` 1 MB; unauthenticated `/webhooks/` 256 KB; bank-statement import 4 MB |
| X-Forwarded-For trust | `*` (demo trade-off, DECISIONS-031) | **only the edge's static IP** (`172.28.0.5`) |
| Secrets | demo sentinels | required from `infra/.env`; missing values fail `up` loudly; `APP_ENV=production` guards refuse dev secrets |
| Runtime | writable rootfs | backend/worker/edge/frontend/backup `read_only`, tmpfs `/tmp`, `no-new-privileges`, `cap_drop: ALL` on backend/worker/backup, non-root Python images |
| Shutdown | Docker default | `stop_grace_period: 30s`; the worker runs `scheduler.shutdown(wait=True)` on SIGTERM |
| Data | synthetic seed (~94k rows) | **no seed**; first admin created via script |
| Restarts | none | `restart: unless-stopped` |

## Prerequisites

- Docker Compose v2.
- A TLS certificate/key pair for your hostname. For a **dev smoke test**
  generate a throwaway self-signed pair:

  ```sh
  sh infra/gen-dev-certs.sh        # writes infra/certs/tls.{crt,key} (gitignored)
  ```

  For anything real, mount a CA-issued pair into `infra/certs/`.

## Bring-up

```sh
cd infra

# 1. Secrets (never committed; generate values, do not reuse the template):
cp prod.env.example .env
#   Fill in: JWT_SECRET, POSTGRES_PASSWORD, METRICS_SCRAPE_TOKEN,
#   CORS_ORIGINS (required); SMTP_*, gateway keys (optional).

# 2. Start (builds backend + frontend images; runs migrations):
docker compose -f docker-compose.prod.yml up -d --build

# 3. Create the first admin (idempotent; reads ADMIN_EMAIL/ADMIN_PASSWORD):
docker compose -f docker-compose.prod.yml exec backend \
  env ADMIN_EMAIL=ops@example.com ADMIN_PASSWORD='Str0ng!Pass' \
  python -m app.scripts.create_admin

# 4. Verify (see below), then enable backups/monitoring (Phase 40 added
#    these profiles to this compose file):
#
#    Monitoring (Prometheus on 127.0.0.1:9090, Alertmanager :9093,
#    Grafana :3000 - loopback-only; on a remote host reach them via an
#    SSH tunnel, e.g. ssh -L 3000:localhost:3000 host):
#      grep '^METRICS_SCRAPE_TOKEN=' .env | cut -d= -f2- \
#        > monitoring/scrape-token        # gitignored, never committed
#      # set GRAFANA_ADMIN_PASSWORD in .env first (see prod.env.example)
#      docker compose -f docker-compose.prod.yml --profile monitoring up -d
#      # check: Prometheus target brightloop-backend must show health=up
#      curl -s http://127.0.0.1:9090/api/v1/targets | grep -o '"health":"up"'
#
#    Nightly backups + off-site copy-out (see docs/BACKUPS.md):
#      docker compose -f docker-compose.prod.yml --profile backups up -d backup
#      # legacy same-server drill (fast):
#      docker compose -f docker-compose.prod.yml --profile backups run --rm \
#        backup sh /scripts/drill.sh
#      # isolated ephemeral drill (proves the dump is self-contained):
#      cd ../backend
#      uv run python ../infra/backup/drill_ephemeral.py \
#        --source-container brightloop-prod-db-1 \
#        --source-db brightloop --source-user brightloop
```

The backup container writes verified-timestamp files into the
`backupstatus` volume; the backend mounts it read-only and exposes
`billing_backup_*` gauges. `BACKUP_LOCK_WAIT_TIMEOUT` defaults to `10s`
so a long transaction cannot block a dump indefinitely.

### Pre-flight syntax checks

Run these before a deploy (the CI `infra` job runs the same checks):

```bash
cd infra
docker compose -f docker-compose.prod.yml config --quiet
docker run --rm --add-host backend:127.0.0.1 --add-host frontend:127.0.0.1 \
  -v "$PWD/nginx-edge/default.conf:/etc/nginx/conf.d/default.conf:ro" \
  -v "$PWD/certs:/etc/nginx/certs:ro" nginx:1.27-alpine nginx -t
docker run --rm --entrypoint promtool \
  -v "$PWD/monitoring/alerts.yml:/tmp/alerts.yml:ro" \
  prom/prometheus:latest check rules /tmp/alerts.yml
docker run --rm --entrypoint amtool \
  -v "$PWD/monitoring/alertmanager.yml:/tmp/am.yml:ro" \
  prom/alertmanager:latest check-config /tmp/am.yml
for f in backup/*.sh; do sh -n "$f"; done
python -m py_compile backup/drill_ephemeral.py
```

`docs/BACKUPS.md` and the `backups` profile apply to this stack too; run
the restore drill on any new deployment before it holds real data.

### Alert delivery (Phase 57)

Alertmanager chooses its receiver at container start. Delivery is live
only when **both** variables below are set; otherwise the shipped
no-op receiver stays in place (alerts fire in Prometheus/Grafana and go
nowhere, which is deliberate and visible):

```sh
# infra/.env
ALERT_EMAIL_TO=ops@example.com
ALERT_EMAIL_FROM=alerts@example.com
ALERT_SMTP_SMARTHOST=smtp.example.com:587
```

The shipped email template (`infra/monitoring/alertmanager-email.tmpl.yml`)
uses `require_tls: false` because staging targets Mailpit's plain SMTP.
For a real provider, render with STARTTLS and `require_tls: true` (and
SMTP auth) before relying on it. FIRING and RESOLVED notifications are
sent; `group_interval: 5m` means a RESOLVED can lag a FIRING by up to
that interval. Verify by delivering an alert and observing the actual
message in the provider/Mailpit - not by asserting the receiver exists.

### Encrypted off-site backups (Phase 57)

Set these in `infra/.env` to enable the S3-compatible encrypted rail
(`offsite_s3.sh`, run by `backup.sh`):

```sh
BACKUP_S3_BUCKET=my-brightloop-backups
BACKUP_S3_PREFIX=brightloop/
BACKUP_S3_REGION=us-east-1
BACKUP_S3_ENDPOINT_URL=          # blank = AWS S3; set for MinIO/B2/s3mock
BACKUP_S3_ACCESS_KEY_ID=...
BACKUP_S3_SECRET_ACCESS_KEY=...
BACKUP_ENCRYPTION_PASSPHRASE=... # REQUIRED when the bucket is set
```

A bucket without `BACKUP_ENCRYPTION_PASSPHRASE` fails hard
(`OFFSITE_S3_FAILED no_passphrase`); the script never uploads plaintext.
The passphrase is key material: losing it loses every remote backup, so
store it in the deployment's secret store, separate from the bucket
credentials. Prove the rail with `drill_s3.sh` (download -> verify ->
decrypt -> restore -> row-count compare) before trusting it - see
`docs/BACKUPS.md`.

## Local browser trust for a self-signed cert (staging convenience)

A self-signed cert always shows a browser warning. For a **local**
staging run you can remove it by installing a local CA into the OS
trust store (standard mkcert-style practice; do NOT do this with a
production CA key - on a real host, use a CA-issued cert instead).
Measured working on 2026-11-17 (Phase 40 addendum; Chrome shows the
padlock for https://localhost afterwards):

```sh
# 1. Generate a local CA + CA-signed server cert (SAN: localhost,
#    127.0.0.1, ::1), replacing infra/certs/tls.{crt,key}; the CA
#    lands in infra/certs/local-ca.{crt,key} (gitignored).
docker run --rm -v "$PWD/certs:/certs" alpine:3.20 sh -c "
  apk add --no-cache openssl >/dev/null &&
  printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,IP:127.0.0.1,IP:::1\n' > /tmp/ext.cnf &&
  openssl req -x509 -newkey rsa:2048 -sha256 -days 825 -nodes \
    -keyout /certs/local-ca.key -out /certs/local-ca.crt \
    -subj '/CN=Brightloop Local Dev CA/O=Brightloop Staging' \
    -addext 'basicConstraints=critical,CA:TRUE' \
    -addext 'keyUsage=critical,keyCertSign,cRLSign' &&
  openssl req -newkey rsa:2048 -sha256 -nodes \
    -keyout /certs/tls.key -out /tmp/tls.csr \
    -subj '/CN=localhost/O=Brightloop Staging' &&
  openssl x509 -req -in /tmp/tls.csr -CA /certs/local-ca.crt \
    -CAkey /certs/local-ca.key -CAcreateserial -days 825 -sha256 \
    -out /certs/tls.crt -extfile /tmp/ext.cnf"

# 2. Trust the CA (Windows, per-user store - Chrome picks it up after a
#    FULL browser restart; a dialog asks for confirmation):
certutil -user -addstore Root certs\local-ca.crt

# 3. Reload the edge and verify WITHOUT the -k bypass flag:
docker compose -f docker-compose.prod.yml restart edge
curl --ssl-no-revoke -s https://localhost/api/v1/health   # 200
```

Notes: `--ssl-no-revoke` is needed for curl because the local CA has
no revocation server; browsers soft-fail revocation and are unaffected.
The cert covers only `localhost` - a domain deployment replaces it
with a CA-issued (e.g. Let's Encrypt) pair.

## Verify the deployment (smoke checklist)

```sh
# 1. TLS path + API through the edge (self-signed cert needs -k / skip check):
curl -k https://localhost/api/v1/health          # -> {"status": "ok", ...}

# 2. Backend is NOT reachable directly from the host:
curl http://localhost:8000/api/v1/health         # -> connection refused
curl http://localhost:5432                       # -> connection refused

# 3. Session cookies are Secure + HttpOnly in production:
curl -ki -X POST https://localhost/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"ops@example.com","password":"..."}' | grep -i set-cookie

# 4. Rate limits key on the real client IP (spoofed X-Forwarded-For from
#    outside cannot rotate keys): register 6 accounts -> the 6th gets 429.
```

Measured on 2026-11-15: health through edge **200** with the self-signed
pair; direct backend/db ports **refused** from the host; login
`Set-Cookie` carried **`Secure`, `HttpOnly`, `SameSite=lax`**; the register
limiter returned **429** on the 6th attempt with a spoofed `X-Forwarded-For`
header present (proving the header was ignored and the real IP keyed the
limit).

Re-verified on 2026-11-23 after the edge and monitoring changes: SPA,
health, ready all **200** through the edge (TLS 1.2 and 1.3), unsigned
`POST /webhooks/chaos` **400** (reaches the backend), and direct
`:8000` / `:5432` **refused**; `docker port` shows no host mapping for
backend or db.

All prod services now have fixed addresses on `172.28.0.0/24` (`edge`
`.5`, backend `.10`, worker `.11`, frontend `.20`, db `.30`, redis
`.40`, backup `.50`, Prometheus `.51`, Alertmanager `.52`, Grafana `.53`,
Mailpit `.54`). Only the edge's `.5` is trusted for `X-Forwarded-For`.
Fixing the opt-in services matters: a dynamically allocated container
can otherwise win `.5` after a host restart and block the edge.

## Updates

```sh
cd infra
docker compose -f docker-compose.prod.yml build backend worker frontend
docker compose -f docker-compose.prod.yml up -d          # restarts, runs migrations
docker compose -f docker-compose.prod.yml logs -f backend
```

Migrations run in the container entry (`alembic upgrade head`) on backend
and worker start; Alembic migrations are forward-only in practice — see
`docs/OPERATIONS.md` for the money-incident checklist before touching
billing tables.

## Known limitations of this stack (honest)

- **Single host.** One Postgres, one backend, one worker. No failover, no
  blue/green; update downtime is the seconds the container swap takes.
- **File-based TLS edge**, no ACME automation — mount a real cert and
  rotate it manually (or point a cloud LB with managed TLS at :443).
- **Secrets are files on the host** (`infra/.env`), not a secrets manager.
  That includes `BACKUP_ENCRYPTION_PASSPHRASE`; losing it loses the remote
  backups.
- **Alert delivery is webhook-log, email, optional paging webhook, or no-op.**
  With `ALERT_WEBHOOK_URL` + `ALERT_WEBHOOK_TOKEN` Alertmanager posts to the
  backend receiver (`alert_events`, readable at `GET /api/v1/admin/alerts`
  and `/admin/alerts`); with `ALERT_EMAIL_TO` + `ALERT_SMTP_SMARTHOST` it
  emails (the shipped SMTP template is plain - no STARTTLS/auth - for
  Mailpit, so adapt it for a real provider). Setting `ALERT_PAGING_WEBHOOK_URL`
  on backend and worker enables optional signed outbound paging with worker
  retries; it is a generic operator-configured webhook (mock-tested), not a
  PagerDuty/Slack integration, and no live dead-man's-switch ships.
- **Off-site rail was proven against an ephemeral S3 mock**, not a live
  provider bucket; supply real credentials and run `drill_s3.sh` on the
  target account before relying on it.
- The frontend proxies `/api` to the backend inside the network, so the
  cookie stays same-origin; CORS only matters for other origins you list.
- No CDN/WAF, no autoscaling, no multi-node metrics aggregation (per-process
  metrics caveat in `docs/SCOPE_AND_LIMITATIONS.md`).
