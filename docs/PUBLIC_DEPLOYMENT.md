# Public deployment runbook (single host, Stripe test mode)

This is the shortest honest path from a fresh Ubuntu VPS to a **publicly
reachable Brightloop deployment** that exercises the real production stack in
`infra/docker-compose.prod.yml`: TLS edge, API, worker, PostgreSQL, Redis,
React SPA, Prometheus/Grafana/Alertmanager, the backups profile, real SMTP,
Stripe test-mode keys and an encrypted off-site backup rail.

It is still a **single-host, Stripe test-mode** deployment. It is not
multi-node HA, does not provide point-in-time recovery, and does not certify
live money movement or PCI compliance; see
`docs/DEPLOYMENT.md` and `docs/SCOPE_AND_LIMITATIONS.md` for the full boundary.

## What the scripts do vs what only you can do

| Step | Automated here | Manual (needs your accounts) |
| --- | --- | --- |
| Validate production env, keys, origin, SMTP, TLS, compose | `infra/deploy/prod_preflight.py` (run by `deploy.sh`) | Fill `infra/.env` |
| Create host runtime dirs + monitoring scrape token | `deploy.sh` (`--write-runtime-files`) | - |
| Build/start stack + monitoring + backups profiles | `infra/deploy/deploy.sh` | - |
| First admin bootstrap | - | One `docker compose exec` command |
| DNS + firewall + SSH | - | Create VPS, A record, open 80/443, SSH key |
| CA-issued TLS certificate | `install-cert.sh` installs/reloads; edge serves ACME webroot | Install `certbot`, run one command, renewals via timer |
| Stripe test-mode keys + webhook endpoint | Preflight checks key prefixes/mode; app verifies signatures | Create Stripe account keys and webhook endpoint |
| Real email delivery | - | Verify sending domain, create SMTP credentials |
| Encrypted off-site backups | Backup profile runs on schedule; `drill_s3.sh` proves restore | Create bucket + access key + passphrase |
| Monitoring/alerts | Prometheus/Grafana/Alertmanager profiles start | Tunnel to UIs, configure alert email/webhook destination |
| Live PSP browser/card test | Read-only `infra/psp/verify_sandbox.py` harness | Run the Stripe test-card checklist in `docs/PSP_CERTIFICATION.md` |

## 0. Gather these before starting (manual checklist)

1. **VPS:** Ubuntu 24.04 LTS, 2 vCPU / 4 GB RAM / 40 GB disk is a sensible
   minimum for the full profile (`db`, `redis`, `backend`, `worker`,
   `frontend`, `edge`, `backup`, `prometheus`, `alertmanager`, `grafana`).
   Note the public IPv4 address and SSH key.
2. **Firewall:** provider firewall allows TCP `22`, `80`, `443` only. Do not
   publish `5432`, `6379`, `8000`, `9090`, `9093`, `3000`, or `8025`.
3. **Domain:** an A record such as `billing.yourdomain.com` pointing at the
   VPS IP. Confirm with `dig +short billing.yourdomain.com` before requesting
   a certificate.
4. **Stripe test-mode keys:** Dashboard -> Developers -> API keys:
   - `STRIPE_SECRET_KEY` (`sk_test_...`)
   - `STRIPE_PUBLISHABLE_KEY` (`pk_test_...`)
   - Create a webhook endpoint now at
     `https://<your-domain>/api/v1/webhooks/stripe` with events
     `checkout.session.completed` and `checkout.session.expired`; copy its
     signing secret into `STRIPE_WEBHOOK_SECRET` (`whsec_...`).
   - Do **not** use live keys for this runbook. The app never receives raw
     card data; Stripe Elements keeps it inside Stripe's iframe and only
     `pm_...` tokens reach the API.
5. **Real SMTP provider:** a sender domain you control, verified with the
   provider's SPF/DKIM/DMARC DNS records, plus host, port, username/password
   and a From address. Mailpit/localhost is rejected by preflight.
6. **Encrypted off-site backup bucket:** an S3-compatible bucket (AWS S3,
   Backblaze B2, Wasabi, MinIO, etc.), access key/secret, and a long random
   encryption passphrase. Store the passphrase separately from the bucket
   credentials (for example in your password manager); losing it loses every
   remote backup. Create the bucket before the first deploy so the backup
   profile has somewhere to upload.
7. **Generated secrets:** generate fresh values for
   `JWT_SECRET`, `PAYMENT_WEBHOOK_SECRET`,
   `WEBHOOK_SECRET_ENCRYPTION_KEY`, `POSTGRES_PASSWORD`,
   `METRICS_SCRAPE_TOKEN`, `BACKUP_ENCRYPTION_PASSPHRASE`, and
   `GRAFANA_ADMIN_PASSWORD`. Using hex avoids Compose `$` interpolation and
   URL-escaping surprises:

   ```sh
   openssl rand -hex 32   # JWT_SECRET, PAYMENT_WEBHOOK_SECRET, WEBHOOK_SECRET_ENCRYPTION_KEY
   openssl rand -hex 24   # POSTGRES_PASSWORD, METRICS_SCRAPE_TOKEN, GRAFANA_ADMIN_PASSWORD, BACKUP_ENCRYPTION_PASSPHRASE
   ```

   `WEBHOOK_SECRET_ENCRYPTION_KEY` must be different from `JWT_SECRET`.
8. **Optional alert destination:** either an alert email address + SMTP
   smarthost (`ALERT_EMAIL_TO`, `ALERT_SMTP_SMARTHOST`, `ALERT_EMAIL_FROM`,
   `ALERT_WEBHOOK_URL`/`ALERT_WEBHOOK_TOKEN`) and optionally a signed paging
   webhook (`ALERT_PAGING_WEBHOOK_URL`/`ALERT_PAGING_WEBHOOK_SECRET`). This
   is a generic webhook, not a PagerDuty/Slack certification. Without it the
   stack still runs; alerts are then not delivered.

## 1. Prepare the VPS

```sh
ssh root@<VPS-IP>

# Docker Engine + Compose plugin (official convenience script; pin a repo
# copy for stricter supply-chain control).
curl -fsSL https://get.docker.com | sh
# Create a non-root deploy user if you prefer (optional but recommended):
# adduser deploy && usermod -aG docker deploy && usermod -aG sudo deploy
# then log out and back in as deploy for the remaining commands.

# Host firewall (skip if the provider firewall is the only boundary; do both).
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

git clone https://github.com/mancity142/Brightloop.git /opt/brightloop
cd /opt/brightloop
```

If you run as a non-root user, all `docker` commands below need that user's
membership in the `docker` group (or `sudo`). Docker-group membership is
root-equivalent on the host; keep the SSH account and keys locked down.

## 2. Fill `infra/.env`

```sh
cd /opt/brightloop
cp infra/prod.env.example infra/.env
chmod 600 infra/.env
$EDITOR infra/.env
```

Replace every template value. The important public-deployment values are:

```dotenv
JWT_SECRET=<hex from openssl>
PAYMENT_WEBHOOK_SECRET=<hex from openssl>
WEBHOOK_SECRET_ENCRYPTION_KEY=<separate hex from openssl>
POSTGRES_PASSWORD=<hex from openssl>
METRICS_SCRAPE_TOKEN=<hex from openssl>
CORS_ORIGINS=https://billing.yourdomain.com
RESET_BASE_URL=https://billing.yourdomain.com/reset-password

GATEWAY_DEFAULT=stripe
STRIPE_SECRET_KEY=sk_test_...
STRIPE_PUBLISHABLE_KEY=pk_test_...
STRIPE_WEBHOOK_SECRET=<whsec_... from the Stripe webhook endpoint>

SMTP_HOST=smtp.your-provider.example
SMTP_PORT=587
SMTP_USER=<provider SMTP username>
SMTP_PASSWORD=<provider SMTP password or API key>
SMTP_TLS=starttls
EMAIL_FROM=billing@yourdomain.com

BACKUP_S3_BUCKET=your-bucket
BACKUP_S3_PREFIX=brightloop/
BACKUP_S3_REGION=us-east-1
BACKUP_S3_ENDPOINT_URL=            # blank for AWS S3; set for B2/MinIO/other
BACKUP_S3_ACCESS_KEY_ID=...
BACKUP_S3_SECRET_ACCESS_KEY=...
BACKUP_ENCRYPTION_PASSPHRASE=<separate long random passphrase>

GRAFANA_ADMIN_PASSWORD=<hex from openssl>
# Optional alert delivery (Alertmanager picks webhook over email when set):
ALERT_WEBHOOK_URL=http://backend:8000/api/v1/alerts/webhook
ALERT_WEBHOOK_TOKEN=<random value; also passed to backend>
# ALERT_EMAIL_TO=ops@yourdomain.com
# ALERT_EMAIL_FROM=alerts@yourdomain.com
# ALERT_SMTP_SMARTHOST=smtp.your-provider.example:587
# Optional outbound alert paging (generic signed webhook):
# ALERT_PAGING_WEBHOOK_URL=https://pager.yourdomain.com/hook
# ALERT_PAGING_WEBHOOK_SECRET=<random secret>
```

Notes:

- Keep `APP_ENV=production` (the Compose file sets it for backend and
  worker). `mock`/`chaos` gateways are refused in production.
- The Stripe test keys must agree on mode (`sk_test_` with `pk_test_`). Live
  keys trigger a warning in preflight and are not needed for a portfolio
  deployment.
- `RESET_BASE_URL` must use the same hostname as `CORS_ORIGINS`; preflight
  fails otherwise.
- Verify the file is not tracked: `git status --short` must show no `.env`.
  Run `git check-ignore -v infra/.env` if unsure.

## 3. First boot for certificate issuance (bootstrap mode)

The edge needs to be running on port 80 to answer the ACME HTTP-01 challenge,
so the first boot uses a temporary self-signed certificate:

```sh
cd /opt/brightloop
sudo sh infra/deploy/deploy.sh --bootstrap-certs
```

`deploy.sh` runs `prod_preflight.py --write-runtime-files`, generates the
self-signed pair only if `infra/certs/tls.crt` is missing, then runs:

```sh
docker compose -f infra/docker-compose.prod.yml \
  --profile monitoring --profile backups up -d --build
```

and waits for the local HTTPS health endpoint. If preflight prints a `FAIL`,
fix `infra/.env` before continuing. Warnings (for example unset alert
destination) do not block boot but should be resolved for a complete demo.

## 4. Install a CA-issued certificate (Let's Encrypt)

```sh
sudo apt-get update && sudo apt-get install -y certbot
sudo mkdir -p /opt/brightloop/infra/certs/acme

sudo certbot certonly --webroot \
  -w /opt/brightloop/infra/certs/acme \
  -d billing.yourdomain.com \
  --email you@yourdomain.com --agree-tos --no-eff-email \
  --deploy-hook "sh /opt/brightloop/infra/deploy/install-cert.sh"
```

What happens:

- `certbot` writes `/.well-known/acme-challenge/<token>` under
  `infra/certs/acme/`; the edge serves it over HTTP (see the
  `/.well-known/acme-challenge/` location in `infra/nginx-edge/default.conf`).
- The deploy hook runs `infra/deploy/install-cert.sh`, which verifies that the
  new certificate and private key match, installs them atomically as
  `infra/certs/tls.crt` (0644) and `infra/certs/tls.key` (0600), and reloads
  nginx if the edge container is running.
- The Ubuntu `certbot.timer` handles renewals and reruns the deploy hook. Test
  it with `sudo certbot renew --dry-run`, and confirm the timer with
  `systemctl list-timers | grep certbot`.
- If you use Cloudflare proxy, use **Full (strict)** TLS or turn proxying off
  while issuing so HTTP-01 reaches this host.

Now rerun preflight in normal (public) mode and make sure the self-signed
certificate is no longer what is installed:

```sh
cd /opt/brightloop
sh infra/deploy/deploy.sh --no-build
```

This reruns `prod_preflight.py` with CA-certificate enforcement and brings
the stack to the current state. The default profile set includes monitoring
and backups.

## 5. Bootstrap the first admin

```sh
cd /opt/brightloop
docker compose -f infra/docker-compose.prod.yml exec backend \
  env ADMIN_EMAIL=you@yourdomain.com \
      ADMIN_PASSWORD='<strong unique password>' \
  python -m app.scripts.create_admin
```

The script is idempotent and never prints the password. Do not use the demo
seed password; this is a public deployment with no synthetic seed. Then sign
in at `https://billing.yourdomain.com` and create products/plans/prices and a
customer/subscription through the admin UI for your interview demo.

## 6. Prove the deployment (run these on the VPS or from your laptop)

```sh
# 1. TLS + health through the public edge
curl -fsS https://billing.yourdomain.com/api/v1/health
curl -sI http://billing.yourdomain.com | head -1          # 301 -> https
curl -sI https://billing.yourdomain.com | grep -i strict-transport-security

# 2. Direct backend/database ports must be unreachable publicly
curl -sS --max-time 3 http://<VPS-IP>:8000/api/v1/health   # connection refused
nc -vz <VPS-IP> 5432                                       # refused (if nc installed)
# Monitoring UIs are loopback-only; tunnel instead:
ssh -L 3000:127.0.0.1:3000 -L 9090:127.0.0.1:9090 \
    -L 9093:127.0.0.1:9093 deploy@<VPS-IP>

# 3. Session cookie flags (production forces Secure + HttpOnly)
curl -ski -X POST https://billing.yourdomain.com/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"you@yourdomain.com","password":"<password>"}' | grep -i set-cookie

# 4. Stripe test keys authenticate read-only (exit 0 = PASS)
cd /opt/brightloop
python3 infra/psp/verify_sandbox.py --gateway stripe --env-file infra/.env

# 5. Backup now, then prove the encrypted remote copy restores
docker compose -f infra/docker-compose.prod.yml --profile backups \
  run --rm -e BACKUP_ONESHOT=1 backup sh /scripts/backup.sh
docker compose -f infra/docker-compose.prod.yml --profile backups \
  run --rm backup sh /scripts/drill_s3.sh

# 6. Fire a synthetic alert and see it in the admin alert log
curl -fsS -X POST http://127.0.0.1:9093/api/v2/alerts \
  -H 'Content-Type: application/json' \
  -d '[{"labels":{"alertname":"BrightloopTest","severity":"warning"},"annotations":{"summary":"manual smoke"}}]'
# Wait ~10-30 s, then check Admin -> Alerts in the UI (or
# GET /api/v1/admin/alerts with an admin token) and your configured
# email/webhook destination.
```

Also complete the Stripe test-mode checklist in `docs/PSP_CERTIFICATION.md`:
save a test card through Stripe Elements (`4242 4242 4242 4242`, any future
expiry/CVC), verify only `pm_...` is stored, and confirm a Stripe test
webhook delivery is accepted (HTTP 200) by `/api/v1/webhooks/stripe`.

## 7. Operations and updates

```sh
# Pull new commits and rebuild/restart (migrations run in backend/worker entry)
cd /opt/brightloop
git pull --ff-only
sh infra/deploy/deploy.sh

# Logs
docker compose -f infra/docker-compose.prod.yml logs -f backend worker edge

# Graceful restart of an individual service
docker compose -f infra/docker-compose.prod.yml restart backend
```

Keep `infra/.env`, `infra/certs/`, `infra/monitoring/scrape-token`, and
`infra/offsite-backups/` off git and backed up according to your secret
policy. Rotate credentials by editing `infra/.env`, rerunning
`sh infra/deploy/deploy.sh --no-build`, and verifying health/Stripe/SMTP
again.

## Honest limitations of this deployment

- **Single host:** one Postgres, one Redis, one backend, one worker; no
  failover, blue/green or zero-downtime deploy. Logical dumps + off-site
  encrypted copies, not WAL archiving/PITR.
- **Stripe test mode only:** webhook delivery and Elements are exercised in
  test mode; no live payment, payout, KYC or PCI certification is claimed.
- **No HA/metrics aggregation:** Prometheus scrapes one backend process;
  metrics are per-process and reset on restart. Grafana/Prometheus/Alertmanager
  are reachable only through an SSH tunnel.
- **No SSO/2FA/multi-tenancy:** one organization, roles `admin | staff |
  customer`; add SSO/TOTP/SCIM only if a role requires it.
- **Backup drill timing:** `drill_s3.sh` compares live row counts against the
  restored copy, so a busy database can fail the drill conservatively; run
  it on a quiet instance or follow `docs/BACKUPS.md`.
- **Product gaps remain as documented** in `docs/SCOPE_AND_LIMITATIONS.md`
  (linear usage pricing, no FX/localization, no MT940/bank APIs, etc.).
