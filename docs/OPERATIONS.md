# Operations runbook

How to run, watch, and recover the Brightloop Billing stack. Every command
here is something the repo actually ships - no aspirational tooling.

## Stack overview

| Component    | Runs as                        | Port(s)      | Notes                                     |
|--------------|--------------------------------|--------------|-------------------------------------------|
| backend      | FastAPI + uvicorn (container)  | 8000         | Runs migrations + seed on boot            |
| worker       | billing worker (container)     | -            | APScheduler cycle (renewals, dunning)     |
| db           | PostgreSQL 16                  | 5432         | `brightloop` (demo/dev), `brightloop_test`|
| redis        | Redis 7                        | 6379         | Shared rate-limiter state (DECISIONS-023) |
| mailpit      | SMTP sink + web UI             | 1025 / 8025  | Dev email; never a real provider          |
| frontend     | Vite dev server (demo)         | 5173         | Prod build: nginx static, port 8080       |

```bash
cd infra && docker compose up -d --build          # demo stack
cd infra && docker compose -f docker-compose.yml \
  -f docker-compose.prod.yml up -d --build        # prod frontend build
```

## Probes

- `GET /api/v1/health` - liveness; always cheap (no DB touch).
- `GET /api/v1/ready` - readiness; executes `SELECT 1` against Postgres.
- Container healthchecks use these (`infra/docker-compose.yml`).

## Metrics

`GET /api/v1/metrics` returns the registry in Prometheus text format,
authenticated one of two ways (there is intentionally no unauthenticated
metrics endpoint):

- **Session cookie** of a staff/admin user (browser/SRE debugging).
- **Static bearer token**: `Authorization: Bearer <METRICS_SCRAPE_TOKEN>`
  when the setting is configured (Phase 23) - how the Prometheus server in
  the `monitoring` compose profile scrapes. Comparison is constant-time;
  an empty/unset token disables token scraping. Demo stack value:
  `metrics-scrape-demo-token-change-me` (see
  `infra/monitoring/prometheus.yml`; change both together).

Exposed series (all prefixed `bl_`):

- `bl_requests_total{method,route,status}` - cumulative requests.
- `bl_request_duration_seconds_{bucket,sum,count,max}{method,route}` -
  latency histogram + max; `route` is the **path template**
  (`/api/v1/invoices/{invoice_id}`), never the raw path, so cardinality
  is bounded.
- Process-level: rely on standard runtime exporters if needed; this app
  deliberately ships no dependencies for that.

Registry is per-process (resets on restart) - fine for a single-replica
deployment; for multiple replicas, note the per-replica view when reading.

### Monitoring stack (compose profile `monitoring`)

```bash
docker compose -f infra/docker-compose.yml --profile monitoring up -d prometheus grafana
```

- Prometheus UI: http://localhost:9090 - scrape target
  `brightloop-backend` (`up{job="brightloop-backend"}` should be `1`).
- Grafana UI: http://localhost:3000 (`admin`/`admin` demo credentials) -
  datasource `Prometheus` and the `Brightloop Billing` dashboard are
  provisioned automatically (`infra/monitoring/grafana/`); panels cover
  request rate by status class, p95 latency per route, 5xx rate, and
  slowest route.
- Useful queries: `sum(rate(bl_requests_total[5m]))`,
  `histogram_quantile(0.95, sum by (route, le) (rate(bl_request_duration_seconds_bucket[5m])))`,
  `sum(rate(bl_requests_total{status="5xx"}[5m]))`.

## Logs

Structured JSON on stdout (structlog). Every request logs one line:

```
{"method": "GET", "path": "/api/v1/invoices", "status": 200,
 "duration_ms": 12.4, "request_id": "req_ab12cd34ef56", ...}
```

- `X-Request-ID` is echoed on responses and bound to every log line of the
  request; pass your own for tracing correlation.
- Domain events to watch: `payment_applied`, `webhook_replay_ignored`,
  `webhook_replay_ignored_refunded`, `refund_recorded`,
  `statement_imported`, `email_send_failed`, `request_failed`.
- `request_failed` lines carry the traceback - a 5xx response body never
  does (safe messages only; details stay in logs).

## Migrations

```bash
cd backend
uv run alembic upgrade head        # apply
uv run alembic downgrade -1        # step back (dev only)
```

The container backend applies `alembic upgrade head` before starting
uvicorn, so a compose `up` is always schema-current. Apply migrations to
the host dev DB manually when running E2E (`alembic upgrade head`).

## Seed

```bash
cd backend
uv run python -m app.scripts.seed --if-empty   # ~94k demo rows when empty
```

The container runs this on boot; the flag makes later restarts fast.
Demo login: `seed-admin@example.com` / `Str0ng!Pass`.

## Database backup / restore

Automated since Phase 22: the `backup` compose service runs scheduled
`pg_dump` (custom format) with retention and sha256 manifests. The full
runbook - restore steps, the restore drill, and measured results - lives
in `docs/BACKUPS.md`. Quick reference:

```bash
# List dumps / take one now / run the restore drill
docker compose -f infra/docker-compose.yml --profile backups run --rm backup \
  sh -c "ls -1t /backups/*.dump"
docker compose -f infra/docker-compose.yml --profile backups run --rm \
  -e BACKUP_ONESHOT=1 backup sh /scripts/backup.sh
docker compose -f infra/docker-compose.yml --profile backups run --rm \
  backup sh /scripts/drill.sh
```

## Money-incident checklist

1. **Wrong payment recorded**: refunds are staff-recorded
   (`POST /invoices/{id}/refunds`); a full refund reopens the invoice and
   the corrected amount can be re-recorded. Audit trail: refund credit
   notes (`CN-######`).
2. **Bad statement import**: rows are per-line decisions; a re-import of
   the same file is blocked by content hash. Contact-staff fix is manual
   (no bulk delete shipped - by design, keep the audit trail).
3. **Webhook replay storm**: replays are idempotent; refunded payments are
   terminal and never resurrected (`webhook_replay_ignored_refunded`).
4. **Rate limiter**: Redis-backed (fail-open on Redis outage); to lift a
   lockout without restarting, delete the limiter key in Redis
   (`bl:rl:*`).

## Known operational limits (honest)

- Single-process metrics (no aggregation across replicas).
- Scheduled backups exist (Phase 22); **no alerting wiring** - the
  signals exist (logs + metrics + the Prometheus/Grafana profile) but
  shipping alert rules/pipelines is environment-specific.
- Mailpit is dev-only; configure real `SMTP_*` settings (see
  `.env.example`) for production and monitor `email_send_failed`.
