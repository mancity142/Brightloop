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

### Alerting (Phase 26)

Domain counters ride along in the same exposition (all per-process):

- `bl_payments_total{gateway,result}` - `applied` / `failed` / `replay` /
  `recorded` (manual).
- `bl_refunds_total{result="recorded"}`.
- `bl_webhooks_total{gateway,result}` - `applied` / `failed` / `replay` /
  `rejected` (bad signature, malformed body, unknown reference).
- `bl_email_send_total{result}` - `sent` / `failed`.
- `bl_alert_webhooks_total{result}` - Alertmanager webhook deliveries:
  `ingested` (all alerts new), `partial` (some new, some repeats),
  `duplicate` (every alert already recorded) or `rejected` (missing/wrong
  bearer token).
- DB-derived gauges, computed at scrape time (the billing worker is a
  separate process with no HTTP listener, so billing-state signals come
  from the database, not worker memory): `bl_db_invoices_open`,
  `bl_db_invoices_past_due`, `bl_db_subscriptions_past_due`,
  `bl_db_outbox_pending` / `_overdue` / `_oldest_due_age_seconds` /
  `_dead`, `bl_db_webhook_deliveries_pending` / `_overdue` /
  `_oldest_due_age_seconds` / `_dead_letters`.
  "Overdue" counts only rows whose `available_at <= now`, so a normal
  retry backoff never looks stuck; the age gauges read `0` when nothing
  is due.
- `bl_ledger_invariant_violations_total` - the sum of all ledger checks.
  **Any non-zero value is a money incident**; the alert fires critical
  immediately. Name the broken rule via the per-invariant gauges or
  `python -m app.scripts.check_invariants`.
- Phase 60 paging aliases (same values; the `bl_*` series above remain
  for dashboards): `billing_outbox_oldest_pending_age_seconds`,
  `billing_webhook_dead_letter_total`,
  `billing_ledger_invariant_violations_total`.
- Verified-backup gauges, read from the shared `backupstatus` volume
  (the backup container writes one `*.prom` file per rail; the backend
  whitelists and republishes them):
  `billing_backup_last_verified_timestamp_seconds`,
  `billing_backup_last_offsite_verified_timestamp_seconds`,
  `billing_backup_last_s3_verified_timestamp_seconds`. A missing series
  means the rail never proved a backup; it is not reported as zero.

Alert rules live in `infra/monitoring/alerts.yml` (loaded by the
Prometheus service): backend down, sustained 5xx, p95 latency, payment
failures, webhook-rejection bursts, email failures, past-due backlog and
past-due growth, plus the paging rules:

- **Ledger invariant violations** - `billing_ledger_invariant_violations_total
  > 0`, `for: 0m`, critical.
- **Outbox stalled** - `billing_outbox_oldest_pending_age_seconds > 300`,
  `for: 5m`, critical.
- **Webhook dead-letter growth** - `delta(billing_webhook_dead_letter_total[1h])
  > 0`, critical; the absolute count also has a warning rule.
- **Backup stale** - `time() - billing_backup_last_verified_timestamp_seconds
  > 93600` (26 h), `for: 10m`, critical.
- **Backup missing** - `absent_over_time(billing_backup_last_verified_timestamp_seconds[26h])`,
  critical.
- **Watchdog** - `vector(1)`, continuous. It is routed to a no-op
  receiver; wire that receiver to a dead-man's-switch. Its absence means
  the alert pipeline is broken, not that the system is healthy.

Phase 71 adds the churn-evaluation signals (all from the latest stored run,
omitted when no run exists so "never evaluated" is not shown as zero):
`bl_db_churn_eval_runs_total`, `bl_db_churn_eval_pending_reviews`,
`bl_db_churn_eval_latest_run_timestamp_seconds`,
`bl_db_churn_eval_latest_age_seconds`, `bl_db_churn_eval_coverage_ratio`,
`bl_db_churn_eval_customer_coverage_ratio`,
`bl_db_churn_eval_drift_detected`,
`bl_db_churn_eval_promotion_recommended` and
`bl_db_churn_eval_insufficient`. The `brightloop-intelligence` alert group
warns when no run has ever been stored (72 h), the latest run is older than
48 h, customer coverage is below 50%, train/test drift is flagged, or a run
has waited 24 h for a review. These are informational/warning rules: they
never page and they never change a live score.

Phase 72 makes the scheduled gate safe to run on more than one worker: the
worker claims the UTC day in `churn_evaluation_day_locks` (primary key `day`)
inside the same transaction as the run, so a second replica gets no claim and
stores nothing; a failed evaluation rolls the claim back and the next cycle
retries. Drift now reports a two-sided Fisher exact p-value for the churn-rate
table (pooled z fallback above 5,000 rows), a Welch t-test p-value for the mean
score, and Holm-adjusted values for both (`*_p_adjusted`,
`p_value_adjustment: "holm"`); the drift flag uses the adjusted values. The
`churn_evaluation_runs` and `churn_promotion_reviews` tables are now in
`AUDITED_TABLES` (migration `0028_audit_churn_eval`), so every run and review
insert appears in `audit_logs`. An admin can append a correction with
`POST /api/v1/admin/churn-risk/evaluation/runs/{run_id}/review/amendments`;
the original review is untouched, `effective_decision` is the latest entry in
`review_history`, `promote` is still gated, and
`bl_churn_promotion_amendments_total` counts amendments by decision.

View them at http://localhost:9090/alerts or the Grafana "Active alerts"
panel. **Thresholds marked "demo default" are starting points, not tuned
values.**

Routing: the monitoring profile ships an Alertmanager whose receiver is
selected from environment at container start
(`infra/monitoring/alertmanager-entrypoint.sh`). The precedence is:

1. **Brightloop alert log (webhook, Sprint 4)** - when both
   `ALERT_WEBHOOK_URL` and `ALERT_WEBHOOK_TOKEN` are set, it renders
   `infra/monitoring/alertmanager-webhook.tmpl.yml` and POSTs FIRING and
   RESOLVED notifications to `ALERT_WEBHOOK_URL` with
   `Authorization: Bearer <token>`. Point it at
   `http://backend:8000/api/v1/alerts/webhook` on the compose network and set
   the same `ALERT_WEBHOOK_TOKEN` on the backend service. The backend records
   each alert occurrence in `alert_events` (deduplicated on fingerprint +
   status + start time, so Alertmanager repeats are skipped) and staff/admin
   can read the log newest-first at `GET /api/v1/admin/alerts`
   (`status`, `alertname`, `limit`, `offset`). The endpoint answers `202`
   with `{received, ingested, duplicates}`; with no backend token configured
   it answers `503` (disabled), and a missing or wrong token is `401`.
2. **Email** - else when both `ALERT_EMAIL_TO` and `ALERT_SMTP_SMARTHOST` are
   set, it renders `infra/monitoring/alertmanager-email.tmpl.yml` and
   delivers email (FIRING and RESOLVED, subject
   `[Brightloop] <STATUS> <alertname>`).
3. **No-op** - otherwise it copies the shipped
   `infra/monitoring/alertmanager.yml`, whose receiver is a deliberate no-op:
   alerts fire in Prometheus/Grafana but are delivered nowhere.

A half-configured pair (one variable of a pair set) also keeps falling
through to the next option / no-op, so missing delivery stays visible instead
of silently dropping mail. All configs route the continuous `Watchdog`
heartbeat to a separate `watchdog` receiver with no integrations, so it never
floods the mailbox or the alert log; point that receiver at a dead-man's-switch
(healthchecks.io, PagerDuty heartbeat, ...) when one exists.

```bash
# infra/.env - option A: backend alert log (webhook)
ALERT_WEBHOOK_TOKEN=<long random string; same value on backend and Alertmanager>
ALERT_WEBHOOK_URL=http://backend:8000/api/v1/alerts/webhook

# infra/.env - option B: email
ALERT_EMAIL_TO=ops@example.com
ALERT_EMAIL_FROM=alerts@example.com
ALERT_SMTP_SMARTHOST=smtp.example.com:587

docker compose -f infra/docker-compose.yml --profile monitoring up -d prometheus alertmanager grafana
```

The webhook receiver stores notifications; capture is independent of any
paging. **Optional durable paging (Sprint 4.1)** is enabled on the backend
and worker by setting `ALERT_PAGING_WEBHOOK_URL` (empty keeps log-only).
Each newly ingested alert row enqueues one `alert_paging_deliveries` row in
the ingest transaction; the worker POSTs the alert JSON with
`X-Brightloop-Delivery` / `X-Brightloop-Alert`, retries failures with
exponential backoff (60 s base, 6 h cap, 8 attempts, then `dead`) and adds an
HMAC-SHA256 `X-Brightloop-Signature: t=<unix>,v1=<hex>` header when
`ALERT_PAGING_WEBHOOK_SECRET` is set. The target URL passes the same SSRF
guard as customer webhooks (loopback/private targets are rejected unless
explicitly allowed for tests). The alert log UI at `/admin/alerts` shows
`paging_enabled` without exposing the URL or secret. Paging is a generic
operator-configured webhook, not a PagerDuty/Slack integration; point it at
an automation/pager gateway you own and verify. See `.env.example` and
`infra/docker-compose.yml`.

Validation and measured status:

- `amtool check-config` on the rendered webhook template reports
  `SUCCESS` (route, 2 receivers, 0 templates).
- The endpoint is covered by `tests/test_sprint4_alert_webhook.py`
  (auth/disabled/401, firing + repeat dedup, resolved as a new row, derived
  fingerprints, batch partial ingest, malformed payloads, admin filters and
  pagination).
- Live delivery was measured on 2026-12-21 with `prom/alertmanager:latest`
  running the rendered webhook template and POSTing to a local backend
  (scale database) at `http://host.docker.internal:8011/api/v1/alerts/webhook`:
  a test alert (`BrightloopSprint4WebhookDrill`, severity `warning`, posted
  19:03:09 UTC) was delivered after the configured 30 s `group_wait`; the
  backend answered `202` at 19:03:44 UTC and stored one `alert_events` row
  (receiver `brightloop-webhook`, status `firing`, `ends_at` NULL, fingerprint
  `4dff88312d576586`), readable through `GET /api/v1/admin/alerts` as staff.
  The resolved notification followed on Alertmanager's 5 min `group_interval`
  (received 19:08:44 UTC, `ends_at` 19:08:14 UTC, same fingerprint) and was
  stored as a second row with status `resolved`.
  This was one Alertmanager container plus a local backend, not the full
  compose monitoring profile with Prometheus alert rules, and there is no
  paging.

The shipped template sets `require_tls: false` because the staging target
is Mailpit's plain SMTP. For a real provider, render with STARTTLS and
`require_tls: true` (and SMTP auth) before relying on delivery. Grouping
is per `alertname`+`severity`; `group_interval: 5m` means a RESOLVED
notification can lag the firing one by up to that interval.

**Measured (2026-11-23, staging)**: a synthetic `BrightloopDeliveryDrill`
POSTed to `/api/v2/alerts` produced a real Mailpit message,
`[Brightloop] FIRING BrightloopDeliveryDrill` to
`ops@brightloop.invalid`. **Measured (2026-11-25, staging)**: a
`BrightloopResolvedDrill` with a 90s `endsAt` produced
`[Brightloop] FIRING BrightloopResolvedDrill` at 14:17:26Z (30s after the
POST) and `[Brightloop] RESOLVED BrightloopResolvedDrill` at 14:22:26Z
(exactly one `group_interval` later), both delivered. FIRING and RESOLVED
are therefore both proven end to end, not merely configured.

### Known observability caveats (honest)

- Domain counters are per-process; the billing worker increments nothing
  in-process (its counters would be invisible) - that is why billing
  alerts use the DB gauges above instead.
- DB gauges are cached for 15 s per API process (the scrape interval), so
  a billing change can take up to one scrape to appear. The cache is not
  written when a query fails, so the next scrape retries immediately.
- Backup freshness alerts are only meaningful when the `backups` profile
  runs. A deployment that enables monitoring but not backups will page
  `BrightloopBackupMissing` after 26 h - deliberately, because it has no
  verified backup.
- The `up` scrape failing once showed a real bug during Phase 26 (a
  missing trailing newline broke the exposition); it is regression-tested
  (`test_domain_counters_exposition_is_valid_prometheus_text`).

### Runtime hardening (Phase 60)

The production stack (`infra/docker-compose.prod.yml`) runs the edge,
backend, worker, frontend and backup with `read_only: true`, a tmpfs
`/tmp` (plus nginx cache/pid tmpfs), `no-new-privileges`, and
`cap_drop: ALL` on the backend/worker/backup. The Python images already
run as a non-root user; `HOME`/`TMPDIR` point at the tmpfs and
`PYTHONDONTWRITEBYTECODE=1` stops `__pycache__` writes. Backend, worker,
edge, frontend, db, redis and backup get `stop_grace_period: 30s`; the
worker handles SIGTERM/SIGINT and calls `scheduler.shutdown(wait=True)`,
so an in-flight cycle can commit. Only the edge publishes host ports
(`:80` redirect, `:443`); monitoring UIs are loopback-bound.

The edge enforces TLS 1.2/1.3 with an explicit cipher list, HSTS, CSP
with `script-src 'self'` (the SPA theme bootstrap is
`frontend/public/theme.js`), Permissions-Policy, COOP, nosniff, DENY
frames and a 256 KB `/webhooks/` body cap. Verify the syntax before a
deploy:

```bash
docker compose -f infra/docker-compose.prod.yml config --quiet
docker run --rm --add-host backend:127.0.0.1 --add-host frontend:127.0.0.1 \
  -v "$PWD/infra/nginx-edge/default.conf:/etc/nginx/conf.d/default.conf:ro" \
  -v "$PWD/infra/certs:/etc/nginx/certs:ro" nginx:1.27-alpine nginx -t
docker run --rm --entrypoint promtool \
  -v "$PWD/infra/monitoring/alerts.yml:/tmp/alerts.yml:ro" \
  prom/prometheus:latest check rules /tmp/alerts.yml
docker run --rm --entrypoint amtool \
  -v "$PWD/infra/monitoring/alertmanager.yml:/tmp/am.yml:ro" \
  prom/alertmanager:latest check-config /tmp/am.yml
```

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

`0018_audit_log` installs the append-only audit triggers (DECISIONS-067).
Its downgrade drops the triggers and the log table: that is a **dev-only**
operation, because it destroys the audit trail. Never run it against a
database whose history must be kept.

### Audit log (Phase 59)

Every money/state change is recorded by database triggers; services do
not write the log. Read it through the admin API:

```bash
# Newest-first, admin cookie required. Filters are optional.
curl -s --cookie "$COOKIE" \
  'http://localhost:8000/api/v1/admin/audit-logs?entity_type=payments&limit=50'
# Filter by the row, or by actor UUID/role.
curl -s --cookie "$COOKIE" \
  'http://localhost:8000/api/v1/admin/audit-logs?entity_id=<uuid>&actor=staff'
# One row by its monotonic id.
curl -s --cookie "$COOKIE" 'http://localhost:8000/api/v1/admin/audit-logs/123'
```

- `source` is `api`, `webhook`, `worker` or `system`; `system` means the
  write happened outside a request/worker transaction (for example
  operator SQL) and no actor was authenticated.
- `before_state`/`after_state` are full-row JSONB snapshots. A rolled-back
  business write leaves no audit row.
- `audit_logs` rejects `UPDATE`, `DELETE` and `TRUNCATE` at the database,
  including for the `brightloop` role. Correct a mistake with a new
  business row (which is itself audited), never by editing history.
- `actor_id` has no FK to `users` on purpose; after an erasure the id and
  `actor_role` remain, the user row may not.
- There is no retention/purge job yet; the log is append-only forever
  until an archival policy is decided.

## Seed

```bash
cd backend
uv run python -m app.scripts.seed --if-empty   # ~94k demo rows when empty
```

The container runs this on boot; the flag makes later restarts fast.
Demo login: `seed-admin@example.com` / `Str0ng!Pass`.

## Database backup / restore

Automated since Phase 22: the `backup` compose service runs scheduled
`pg_dump` (custom format, `--lock-wait-timeout=10s`) with retention,
sha256 manifests and a row-count manifest. The full runbook - restore
steps, both drills, and measured results - lives in `docs/BACKUPS.md`.
Quick reference:

```bash
# List dumps / take one now
docker compose -f infra/docker-compose.yml --profile backups run --rm backup \
  sh -c "ls -1t /backups/*.dump"
docker compose -f infra/docker-compose.yml --profile backups run --rm \
  -e BACKUP_ONESHOT=1 backup sh /scripts/backup.sh

# Legacy same-server drill (fast; restores into a throwaway DB)
docker compose -f infra/docker-compose.yml --profile backups run --rm \
  backup sh /scripts/drill.sh

# Isolated ephemeral drill (proves the dump is self-contained)
cd backend
uv run python ../infra/backup/drill_ephemeral.py \
  --source-container infra-db-1 --source-db brightloop --source-user brightloop
```

A one-shot backup exits non-zero if the off-site or S3 rail fails, so a
scheduler/cron wrapper cannot mistake a local dump for a complete backup.
`local.prom`, `offsite.prom` and `s3.prom` in the `backupstatus` volume
carry the verified timestamps that `/metrics` republishes as
`billing_backup_*`; a stale or missing value is what the backup alerts
page on.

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

### Dunning ladder (Stage D Phase 27)

When an invoice goes unpaid past its due date, the worker runs the dunning
ladder on every pass (also triggerable by an admin:
`POST /api/v1/admin/dunning/run`; audit trail:
`GET /api/v1/admin/dunning/attempts?invoice_id=...`).

Default schedule (`DUNNING_SCHEDULE_DAYS=0,3,7,10`, days past due):

| Day | Step | Effect |
|---|---|---|
| 0 | reminder | Email reminder |
| 3 | reminder | Second email reminder |
| 7 | final notice | Email warning of suspension |
| 10 | suspend | Subscription expired (state machine `past_due -> expired`) + notice email |

Rules (all enforced and tested):

- A payment landing at any point stops the ladder; the invoice leaves
  `open`. The subscription returns to `active` only when no other overdue
  invoice remains: `past_due` describes the account, not one invoice.
  Paying one of two overdue invoices keeps it `past_due`.
- Voiding the **last** overdue open invoice restores `active` as well
  (waiving a charge is not a payment, but it removes the delinquency).
- Suspension is terminal: `expired` cannot return to `active`, and
  settling the invoice does **not** restore service. The plan is free
  (expired rows are excluded from the overlap guard), so the customer or
  staff starts a new subscription. The suspension email states this
  explicitly instead of promising automatic reactivation.
- One attempt per step per invoice (DB unique constraint) - re-runs are
  no-ops for steps already taken.
- The notice is written to the email outbox in the same transaction as the
  attempt (Phase 47): `email_queued=true` means "durably queued", not
  "delivered". The outbox delivers after commit and retries failures with
  exponential backoff (1 min, 2, 4, 8 ... capped at 1 h, max 5 attempts,
  then `dead`); operators watch `bl_outbox_total{result="retried|dead"}`
  and the `outbox_send_failed` log line. Nothing is re-sent on every tick
  once a row is terminal.
- Paused/canceled subscriptions' invoices are not collected by the ladder
  (no suspension applies); staff handle those manually.

### Email outbox (Phase 47)

Every outbound platform email (password reset, dunning reminders) is a row
in `outbox_emails`, written in the same transaction as the business change
that triggered it. Delivery happens after the commit - immediately in the
request that queued it, and on every worker tick for retries.

Useful queries:

```sql
-- Queue health: anything stuck or failing?
SELECT status, count(*) FROM outbox_emails GROUP BY status;
SELECT id, to_email, subject, attempts, last_error, available_at
FROM outbox_emails WHERE status IN ('pending', 'sending', 'dead')
ORDER BY created_at LIMIT 20;
```

- `pending` + future `available_at` is normal backoff, not an incident.
- `sending` older than 10 minutes is reclaimed automatically (crashed
  worker); the attempt still counts.
- `dead` means 5 failed deliveries: inspect `last_error`, fix SMTP, then
  either re-send by re-queuing (support path) or let the customer retry.
- Bodies are blanked when a row becomes terminal, so reset tokens never
  outlive delivery; terminal rows are purged after
  `RETENTION_OUTBOX_DAYS` (default 30).

### Subscription integrity and billing concurrency (Phase 48)

**One live subscription per customer and plan.** `trialing`, `active`,
`past_due` and `paused` all count as live. The service returns a 409 with
the existing subscription id; the partial unique index
`uq_subscriptions_customer_plan_live` is the race-proof backstop. The same
guard applies to **plan changes**: changing subscription A onto a plan the
customer already holds live is a 409, not a second live row. Migration
`0014` refuses to run while duplicates exist, because deciding which
duplicate to keep is a business call, not a schema change. Check it:

```sql
-- Must return no rows.
SELECT customer_id, plan_id, count(*)
FROM subscriptions
WHERE status IN ('trialing', 'active', 'past_due', 'paused')
GROUP BY customer_id, plan_id
HAVING count(*) > 1;
```

Cancelled and expired subscriptions are excluded, so a customer can
re-subscribe to a plan later.

**Plan-change proration is per plan.** The old plan's unused value is
priced over its current period; the new plan's value for the same window
is priced over a full period of the **new** plan measured from the moment
of the change. Only a positive difference is invoiced (DECISIONS-051).
Cross-interval changes therefore charge the honest slice, not the old
period's fraction. A change never invoices more than one new period up
front (`prorate_minor` clamps the window).

**Resume never back-bills the plan fee.** Resuming a paused subscription whose
paid period has already ended starts a fresh period at `now` and invoices it
immediately. The elapsed paused window is never charged a subscription fee.
Metered usage from that window is still billed in arrears (Phase 73).

**Usage is billed by segment, not by billing period.**
`subscriptions.usage_period_start` is the first unbilled usage instant.
Renewal, scheduled or immediate cancellation, a plan change, a resume after an
elapsed period and the worker's paused-forever step (2b) each close exactly one
`[usage_period_start, until)` segment under the plan that governed it and
advance the cursor. A plan change therefore produces an old-plan usage invoice
at the change instant and a new-plan segment after it; a paused subscription
whose period elapsed gets one final usage invoice even if it never resumes. The
cursor advances even when the segment had no billable amount, so re-running the
worker is a no-op. A plan change or cancellation followed by a renewal cannot
bill the same instant twice because the next segment starts exactly where the
previous one ended.

**`past_due` is account-level.** A subscription becomes `past_due` when it
has an open invoice past its due date. It returns to `active` only when
the **last** overdue invoice is settled (paid or voided); paying one of
two overdue invoices leaves it `past_due`. This prevents a one-cycle
"active" window that would re-open self-service plan changes while the
account is still delinquent.

**Concurrent runs cannot double-charge.** The billing cycle claims due
subscriptions with `FOR UPDATE SKIP LOCKED`; a second overlapping cycle
skips a claimed row and exits without an invoice. The dunning ladder takes
its own transaction-scoped advisory lock and claims invoices/subscriptions
with `FOR UPDATE SKIP LOCKED`, so a manual run and the worker cannot race
into the per-step unique constraint (DECISIONS-066). Invoice mutations
(payments, refunds, void, webhook settlement) lock the invoice row, then
the subscription row when a lifecycle change is involved; `past_due`
marking and plan changes lock the subscription row. Overlapping triggers
to `/admin/billing/run`, `/admin/dunning/run` and the worker are therefore
safe; the loser reports `skipped_locked` and does nothing.

### Invoice document immutability (Phase 74)

Once issued, `invoices` and `invoice_line_items` are protected by
`BEFORE UPDATE/DELETE` triggers (DECISIONS-083). Only `status`,
`amount_paid_minor`, `paid_at`, `voided_at`, `due_date` and `updated_at` may
change; `DELETE` is refused and line items cannot be edited or deleted.
`billing_snapshot` is write-once and can be rewritten only by GDPR erasure,
which sets the transaction-local `app.invoice_snapshot_erasure = 'on'` setting
before anonymizing the customer block.

Operational consequences:

- A manual "fix" of an invoice total or line item is no longer possible with
  `UPDATE` (by design). Issue a credit note/refund instead; if historical data
  is genuinely wrong, use a reviewed migration, not ad-hoc SQL.
- A migration that must rewrite invoice rows has to disable the trigger
  explicitly (`ALTER TABLE invoices DISABLE TRIGGER invoices_immutable`) and
  re-enable it in the same migration. Set the erasure opt-in only when the
  change is exclusively personal data.
- The ledger invariant checker still detects inconsistent historical rows; the
  trigger does not re-validate data written before this phase.
- The test suite disables the trigger for two legacy-corruption simulations;
  production code never does.

### Entitlement limits on webhook endpoints (Phase 75)

A plan may declare `webhooks` with an integer limit or `null` (unlimited).
When declared, `POST /api/v1/webhook-endpoints` refuses a new endpoint beyond
the limit with `409 conflict` and details
`{feature_key, limit, current}`. A plan that never declares the key leaves the
surface uncapped: this is the documented legacy policy for customers whose
plans predate the feature table. Existing endpoints are not deleted when a plan
is downgraded; they keep working and only new creation is refused. Inactive
endpoints still count towards the limit, so pausing one cannot be used to
create another. Other product surfaces still do not enforce features
(SCOPE_AND_LIMITATIONS states this openly).

## Data protection tooling (Stage D Phase 28)

Data-subject rights (GDPR/DPDP) ship as API endpoints; there is no admin
UI for them yet (stated openly):

- `GET /api/v1/me/export` - the authenticated user downloads **all** of
  their personal data as one JSON file (profile, subscriptions,
  invoices with line items, payments, refunds, dunning attempts).
  Amounts stay integer minor units; the file is an attachment.
- `POST /api/v1/me/erasure` - self-service erasure for customers.
- `GET/POST /api/v1/admin/users/{id}/export|erasure` - admins handle
  requests on a data subject's behalf.

**Erasure is anonymization, not deletion, by design** (DECISIONS-040):
invoices/payments/refunds must be retained for tax and accounting
(GDPR Art. 17(3)(b)), and their foreign keys are RESTRICT. Erasure
therefore replaces the email with `deleted+<id>@erased.example.com`
(IANA-reserved, never deliverable), blanks the name, renders the
password unusable, deactivates the account, deletes password-reset
tokens, and **revokes every issued session server-side**. The
financial rows survive but now reference an anonymized user. Erasure is
also the only path allowed to rewrite an already-frozen
`billing_snapshot`, under the transaction-local opt-in described above.
Admin
accounts cannot be erased through this flow (they are operators, not
customers; a departing admin is removed by a fellow admin after
demotion).

**Retention** (`app/services/retention.py`, runs in every worker tick):
password-reset tokens are pure auth data with no retention duty; they
are purged once used or `RETENTION_RESET_TOKEN_DAYS` (default 30) past
expiry. Financial tables are never auto-deleted.

## Secrets handling (Stage D Phase 30)

**Current state (measured)**: secrets live only in gitignored env files
(`infra/.env` for the demo stack, production secrets injected via the
same pattern; `infra/prod.env.example` documents the required names).
The production compose refuses to start with a required secret missing
(`${VAR:?...}` guards). `scripts/check_secrets.py` scans every
git-tracked file for secret-shaped content (private keys, cloud/token
formats, non-placeholder secret variables) and runs as the first CI
job; the only values exempted are `*.example` templates and the demo
credentials that are public by design (documented in README.md).

**If a secret leaks** (committed, pasted, or seen in a log):

1. **Rotate first, clean second** - a secret that touched any log or
   history must be treated as compromised even after deletion.
2. `JWT_SECRET`: rotating it invalidates every issued access token
   (users re-login; revocation state becomes irrelevant). Do it during
   a low-traffic window; the change takes effect on backend restart.
3. `PAYMENT_WEBHOOK_SECRET` / gateway secrets: rotate at the gateway
   first, then here - keep both valid during the overlap (gateways
   usually support multiple simultaneous webhook secrets).
4. `METRICS_SCRAPE_TOKEN`: rotate and update the Prometheus job's
   bearer token in the same restart.
5. `POSTGRES_PASSWORD`: rotate in Postgres first
   (`ALTER USER brightloop WITH PASSWORD ...`), then update `infra/.env`
   and restart the stack; verify with the readiness probe.
6. Rotate the off-site story too: if dumps ever left the host, treat
   the dump contents as readable (they contain everything).

**Upgrade path (not shipped, by design)**: a real secrets manager
(Docker secrets, AWS SSM/Secrets Manager, HashiCorp Vault) replaces
env-file reads per deployment. The settings layer already consumes
plain environment variables, so any of these integrate without code
changes; what must be preserved is the fail-loud behavior (the service
must not boot with a missing secret). Until a specific deployment
demands it, env files + the scanner + this runbook are the honest
state - not a fake "integrated with Vault".

## Known operational limits (honest)

- Single-process metrics (no aggregation across replicas).
- Scheduled backups exist (Phase 22), with a checksum-verified
  filesystem copy-out (Phase 29) and an encrypted S3-compatible rail
  (Phase 57). The S3 rail was proven against an ephemeral S3 mock, not a
  live provider bucket.
- Alert rules exist (Phase 26). Delivery is real when email
  (`ALERT_EMAIL_TO` + `ALERT_SMTP_SMARTHOST`, Phase 57) or the backend
  alert-log webhook (`ALERT_WEBHOOK_URL` + `ALERT_WEBHOOK_TOKEN`, Sprint 4)
  is configured. The webhook records notifications for
  `GET /api/v1/admin/alerts` and `/admin/alerts`; optional outbound paging
  (Sprint 4.1) POSTs new alerts from the worker to
  `ALERT_PAGING_WEBHOOK_URL` with retries and optional HMAC signing. Without
  the webhook/email pair the receiver is a deliberate no-op; no dedicated
  PagerDuty/Slack receiver or dead-man's-switch ships, and live paging to a
  third-party pager has not been certified.
- Mailpit is dev-only; configure real `SMTP_*` settings (see
  `.env.example`) for production and monitor `email_send_failed`.

## Sprint 1 hardening (Phase 76)

**Production payment configuration fails closed.** `APP_ENV=production`
refuses to boot unless `GATEWAY_DEFAULT` is `razorpay` or `stripe`, and unless
that gateway's credentials are present (`RAZORPAY_KEY_ID`,
`RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`, or
`STRIPE_SECRET_KEY` + `STRIPE_WEBHOOK_SECRET`). `mock` and `chaos` are
dev/test only: `get_gateway` rejects them in production and checkout requests
that omit a gateway resolve to `GATEWAY_DEFAULT`. If a deploy suddenly fails
to start after changing `GATEWAY_DEFAULT`, this guard is the cause - configure
a real gateway rather than weakening it.

**Webhook timestamp window.** Generic/mock deliveries must send
`X-Webhook-Timestamp` and sign `"<timestamp>.<raw body>"` in `X-Signature`.
Razorpay deliveries must send `X-Razorpay-Timestamp` alongside the body HMAC
(`X-Razorpay-Signature`). Both are checked against
`WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS` (default 300). Keep gateway hosts and
application hosts clock-synced (NTP); a clock skew larger than the tolerance
will reject otherwise-valid deliveries. Missing, malformed, stale and
far-future timestamps return 400 and are not applied. Idempotency still
prevents a second payment for a delivery replayed inside the window.

**SMTP TLS verification.** With `SMTP_TLS=ssl` or `starttls`, delivery now
uses `ssl.create_default_context()`: the server certificate chain **and**
hostname must validate. A self-signed or mismatched certificate raises and is
recorded by the outbox for retry, rather than being silently accepted. Mailpit
in development remains plain SMTP. Do not disable verification to work around
a certificate problem; fix the certificate or trust store.

**Migration 0032 can fail on pre-existing duplicates.** The migration adds a
partial unique index on recurring invoices. If a database already contains
two `kind='subscription'` invoices for the same subscription and period, the
index creation fails and the migration stops (transactionally). Check first:

```sql
SELECT subscription_id, period_start, period_end, count(*)
FROM invoices
WHERE kind = 'subscription'
GROUP BY subscription_id, period_start, period_end
HAVING count(*) > 1;
```

Resolve duplicates through the normal accounting process (void/credit the
erroneous document; never delete financial history) before re-running
`alembic upgrade head`. Usage and proration invoices are excluded by the
partial predicate and may legitimately share the period.

## Sprint 4 operating notes

- **Dunning holdout.** `DUNNING_HOLDOUT_PERCENT` defaults to 10 (allowed
  0-50; `0` disables and makes every invoice treated). The first time the
  ladder sees an overdue invoice it stores the arm in `invoices.dunning_holdout`;
  changing the percentage afterwards affects only invoices the ladder has not
  seen yet. Control invoices receive no retry, reminder, final notice, usage
  invoice or suspension - that is the cost of measuring lift, so keep the
  percentage deliberate. The recovery report's `holdout` block shows arms,
  lift and two-sided Fisher p-value; a non-significant result means "not
  measured yet", not "no effect". Invoices that predate the holdout are
  labelled non-causal.
- **Partial-refund revenue recognition.** A partial refund appends one
  immutable `revenue_schedule_adjustments` row and reassigns future months;
  no manual schedule edit is needed or supported. Inspect adjustments by
  `invoice_id` / `refund_id`; a full refund still deletes the schedule when
  the invoice reopens.
- **Strict CSRF for API clients.** Cookie-authenticated unsafe requests must
  send `Origin` (or `Referer`) matching an allowed origin or the request's
  own origin. Non-browser integration tests or scripts reusing a session
  cookie must send `Origin`; bearer-token and webhook routes carry no session
  cookie and are unaffected. This is why the Playwright helpers send an
  explicit Origin.
- **Stripe Elements enablement.** Set `STRIPE_PUBLISHABLE_KEY` (`pk_test_...`
  or `pk_live_...`) and `STRIPE_SECRET_KEY`. A non-`pk_` publishable value
  stops the app at startup by design. When both are set,
  `GET /api/v1/payment-methods/config` enables the Card Element in the
  customer portal; unset/partial configuration keeps the token-paste form and
  loads no Stripe.js. Verify real test-mode keys with
  `python infra/psp/verify_sandbox.py --gateway all --env-file infra/.env`
  and follow `docs/PSP_CERTIFICATION.md`.
- **Reconciliation formats.** Uploads accept CSV, CAMT.053 XML and OFX/QFX;
  format is detected from content. Only booked credits become candidate
  payments; debits, pending entries and sub-minor-unit precision are rejected
  or skipped. Ambiguous matches stay flagged for manual review as before.
- **Churn model lifecycle (Sprint 4.1 UI + rollback).** Train/persist with
  `python -m app.scripts.churn_model train --persist`, review in the admin
  API, then `activate <run-id> --reviewer-email <admin>`; deactivate with
  `python -m app.scripts.churn_model deactivate --reviewer-email <admin>`.
  Admins can also manage serving and click **Roll back** for a prior version
  at `/admin/churn-model`; rollback calls
  `POST /api/v1/admin/churn-risk/models/{artifact_id}/activate` or
  `python -m app.scripts.churn_model rollback <artifact-id> --reviewer-email
  <admin>`. The target artifact's source run must still be sufficient, still
  recommend promotion and still have an effective `promote` review; a later
  `hold`/`reject` amendment blocks rollback. The current artifact is
  deactivated in the same transaction (audit-triggered, counter
  `bl_churn_model_reactivations_total`). Activation never happens
  automatically and the rule score stays primary; the served model
  probability is advisory.
- **Alert log and retention.** `POST /api/v1/alerts/webhook` requires
  `Authorization: Bearer $ALERT_WEBHOOK_TOKEN`; with the token unset it
  returns 503. Stored alerts are readable at `GET /api/v1/admin/alerts` or
  `/admin/alerts` by staff/admin. The worker prunes `alert_events` older than
  `RETENTION_ALERT_EVENTS_DAYS` (default 30; events with a pending/sending
  paging row are kept) and `login_lockouts` older than
  `RETENTION_LOGIN_LOCKOUTS_DAYS` (default 30; active/recent locks are kept).
  Terminal paging rows are pruned by `RETENTION_WEBHOOK_DAYS` (default 30).
  These are operational rows only; financial records are never auto-deleted.
  See the Alerting section above for the measured live drill; live paging to
  a real pager is still operator-certified only.
- **Local load test.** `infra/loadtest/loadtest.py` exercises reads through
  a running base URL with a signed-in session; record it as a local
  single-node measurement, not a capacity SLA.
