# Architecture

Brightloop Billing is a subscription management and recurring-billing
platform: a FastAPI/PostgreSQL backend, a React (Vite) SPA, a scheduler
worker for billing cycles, and a demo stack wired together with Docker
Compose. This document describes the system as it is built through Sprint 4
(Phase 80); every non-obvious choice has an entry in `docs/DECISIONS.md`.

## The one rule money follows

All monetary amounts are **integer minor units** (e.g. paise/cents) plus
an explicit ISO 4217 `currency` string. No float ever touches a money
value: models use `BigInteger`, the API uses `int`, computations are
integer arithmetic (tax rounding is half-up on integers). Anything that
looks like money is a recorded fact, never a simulated or derived
estimate - services raise errors rather than inventing amounts.

## Backend layers

```
HTTP request
   │
   ▼
Middleware stack (outermost last)
   ├── MetricsMiddleware          counters + latency into app/core/metrics.py
   ├── RequestContextMiddleware   X-Request-ID, structured access log
   ├── DbTransactionMiddleware    one transaction per request (DECISIONS-021)
   │     ├── Idempotency-Key claim/replay/record (DECISIONS-060)
   │     ├── business clock bound from app.state.clock (DECISIONS-061)
   │     └── transaction-local audit context: app.actor/correlation (DECISIONS-067)
   ├── CsrfMiddleware             Origin/Referer check on unsafe cookie-authenticated requests (Sprint 3; rejects missing origin headers since Sprint 4)
   └── CORSMiddleware
   │
   ▼
Routers  (app/api/*.py)      - HTTP shape, auth/RBAC guards, pydantic schemas
   ▼
Services (app/services/*.py) - business rules, state machines, invariants
   ▼
Repositories (app/repositories/*.py) - queries only; no business logic
   ▼
Models (app/models/*.py)     - SQLAlchemy ORM, integer money
   ▼
PostgreSQL (alembic/versions - ordered migrations)
```

Rules the layers enforce:

- **Routers** never contain business rules; they translate transport
  (sessions/cookies, status codes, query params) into service calls.
- **Services** own invariants: billing math, the subscription state
  machine (`app/core/state_machine.py`), payment application, refund
  allocation, statement matching. They may raise `AppError` subclasses
  (`app/core/errors.py`) which map to one consistent JSON error shape
  with a stable machine-readable `code`.
- **Repositories** are thin query layers so services stay testable
  against the real API in tests.
- Every request runs in exactly one DB transaction, committed before the
  response is delivered (or rolled back on error) - responses are never
  "half committed".

## Domain model (summary)

- **Catalog**: `products → plans → prices` (per-currency, integer minor
  units), `tax_rates` (basis points), `discounts` (percent-in-bps or
  fixed-in-minor-units, duration `once`/`forever`).
- **Sales path**: `quotes` (draft → sent → accepted/declined/expired)
  convert into `subscriptions`; subscriptions may also be created directly
  by staff.
- **Subscriptions**: status machine `trialing → active → past_due →
  paused/canceled/expired` guarded by `assert_subscription_transition`;
  carry plan/price snapshots, currency, quantity, optional discount/tax,
  and `cancel_at_period_end` for a scheduled, no-renewal cancellation
  (DECISIONS-061). Plan features are templates; a customer's entitlements
  are resolved from live subscription rows, not copied. Phase 75 enforces a
  declared `webhooks` limit when an endpoint is created; a plan that never
  declares the feature keeps that surface uncapped for legacy customers
  (DECISIONS-084).
- **Billing engine** (`services/billing_engine.py`): one worker cycle
  activates trials, ends scheduled cancellations without an invoice,
  issues renewal/first invoices (sequential `INV-######` numbers via the
  row-locked `document_counters`), and marks overdue invoices'
  subscriptions `past_due` (locking the subscription row first). The whole
  cycle takes a `pg_try_advisory_xact_lock`, so an overlapping worker run
  reports `skipped_locked` instead of double-billing. The dunning ladder
  takes its own advisory lock and claims invoices/subscriptions with
  `FOR UPDATE SKIP LOCKED` (DECISIONS-066), so a manual run and the worker
  cannot race into the per-step unique constraint. At issuance, a recurring
  invoice for a customer with a default saved method auto-charges it with
  idempotency key `inv_charge:{invoice_id}:{attempt}`; the active ladder
  retries soft declines and stops on hard / do-not-retry declines before
  each reminder (Sprint 3). Sprint 4 makes the ladder holdout-aware: a
  deterministic `DUNNING_HOLDOUT_PERCENT` (default 10) of invoices is
  assigned to a control arm persisted on the invoice at the first ladder
  encounter, and control-arm invoices receive no retry, reminder, final
  notice or expiry; the recovery report reports treated-minus-control lift
  with a two-sided Fisher exact p-value (DECISIONS-090).
- **Invoices**: `open → paid` or `open → void`; line items snapshot the
  price at issue time; `amount_paid_minor` advances with payments. Void
  takes the invoice row lock before checking, so it cannot race a payment.
  At issuance the invoice also freezes `billing_snapshot` (JSONB), the only
  input to deterministic PDF rendering (DECISIONS-062). A database trigger
  makes that freeze real: `DELETE` and non-lifecycle updates are rejected,
  `billing_snapshot` is write-once (GDPR erasure is the sole opt-in), and
  line items cannot be updated or deleted (DECISIONS-083, Phase 74).
- **Payments**: every attempted capture; `(gateway, gateway_payment_id)`
  unique (webhook replay = no double money). Application rules live in
  `PaymentService`: payments apply only to open invoices, manual
  overpayment is rejected, gateway overpayment credits only the remaining
  balance, a late capture on a settled invoice is recorded as
  `unapplied` (never double-credited), and a paid invoice reactivates a
  `past_due` subscription. Sprint 3 adds token-only `payment_methods`
  (gateway token + display metadata; PAN-like tokens rejected), saved-method
  charging and gateway-side `refund_payment` calls keyed by credit-note
  number.
- **Refunds and credit notes** (DECISIONS-028, DECISIONS-088): staff-recorded
  credit notes against paid invoices, FIFO-allocated across succeeded
  payments (one immutable `Refund` row per allocation, sequential `CN-`
  numbers) with proportional tax reversal, an immutable `billing_snapshot`
  and `credit_note_lines`, deterministic `CN-000001.pdf` rendering and
  database triggers rejecting updates/deletes. Full refund reopens the
  invoice; partial keeps it paid; over-refund is refused. Gateway-captured
  payments are refunded through `refund_payment` with idempotency key
  `refund:{credit_note_number}`; a gateway failure rolls the whole request
  back.
- **Revenue recognition** (`services/revenue_recognition.py`, Sprint 3 and
  Sprint 4): paying a prepaid multi-month or annual invoice creates a
  straight-line calendar-month `RevenueScheduleEntry` schedule allocated
  with cumulative integer arithmetic so the rows sum exactly to the invoice
  total; a full refund deletes the schedule with the reopened invoice. Since
  Sprint 4 a partial refund prospectively re-amortizes the remaining
  deferred balance across the remaining periods by appending immutable
  `RevenueScheduleAdjustment` rows (cumulative integer allocation, counter
  `bl_revenue_schedule_adjustments_total`); the original rows are never
  edited (DECISIONS-090). The `/admin/analytics/revenue-recognition` report
  and CSV expose Cash Collected, Recognized Revenue and Deferred Balance.
- **Executive analytics and retention** (Sprint 3): MRR movement waterfall
  (New / Expansion / Contraction / Churned / Net New), ARR, NRR, logo and
  revenue churn, a signup-month cohort retention matrix, and a self-serve
  cancellation flow recording `CancellationFeedback` before applying a
  configurable pause or retention discount (or scheduling cancellation).
- **Reconciliation** (DECISIONS-029, DECISIONS-091): bank statements are
  content-detected as CSV, ISO 20022 CAMT.053 XML or OFX/QFX; deterministic
  row matching turns booked credits into audited manual payments and flags
  everything else - debits and pending entries are skipped, not guessed.
  Precision beyond the currency's minor-unit exponent is rejected rather
  than rounded. The system never guesses a match.
- **ML churn model lifecycle** (Sprint 4, DECISIONS-089): the Sprint 2
  deterministic logistic model is now a reviewable artifact. A production
  run must be sufficient (`promotion_recommended`) and carry an effective
  `promote` review (latest amendment wins); only then can an admin activate
  it into `churn_model_artifacts` as an immutable versioned pure-Python
  artifact. The served score stays rule-primary with the model probability
  reported as advisory `model_details`; prediction rows are written only by
  the daily snapshot job. Drift/PSI/calibration monitoring reads committed
  rows; `GET /admin/churn-risk/model` and `/models`, activate/deactivate
  routes and `python -m app.scripts.churn_model` expose the lifecycle, and
  the CLI cannot bypass the review gate. Sprint 4.1 adds the admin UI at
  `/admin/churn-model` and one-click rollback
  (`POST /admin/churn-risk/models/{artifact_id}/activate`, CLI `rollback`):
  rollback re-serves a prior artifact only while its source run still meets
  the gate and carries an effective `promote` review, atomically deactivating
  the current artifact and auditing both changes.
- **Identities**: `users` with roles (`admin/staff/customer` - server-side
  RBAC in `app/api/deps.py`), argon2 password hashes, httpOnly session
  cookies, `password_reset_tokens` (SHA-256 of the emailed token). Login
  lockout is DB-backed since Sprint 4 (`login_lockouts`, keyed by normalized
  email, 5 attempts / 15 minutes by default, shared across workers,
  audit-triggered; DECISIONS-092).

## Gateways and webhooks

`app/services/gateways.py` defines the `PaymentGateway` protocol, including
`create_intent`, `charge_saved_method` and `refund_payment` with idempotency
keys (Sprint 3):
- `mock` - deterministic dev/test gateway (signed `X-Signature`
  webhooks) with scripted soft/hard/no-retry decline tokens.
- `chaos` - sandbox gateway for failure/duplicate/out-of-order/stale
  sequences (`app/scripts/chaos_gateway.py`); same signed contract.
- `razorpay` - real Payment Links adapter; per-request Basic auth;
  injectable `httpx.Client` (tests assert the exact request bytes);
  unconfigured keys raise a loud error - nothing pretends to charge.
  Webhooks authenticate with HMAC-SHA256 over the raw body in
  `X-Razorpay-Signature` and are normalized to the app's
  `(ref, amount, status)` contract before the core touches them.
- `stripe` - real Payment Links adapter with `Stripe-Signature`
  verification (`t=<ts>,v1=<hex>`, 300 s tolerance), same contract as
  Razorpay; no live keys exercised yet (DECISIONS-033). Since Sprint 4 a
  configured `STRIPE_PUBLISHABLE_KEY` (must start with `pk_` or startup
  fails) plus `STRIPE_SECRET_KEY` makes `GET /api/v1/payment-methods/config`
  enable the customer portal's Stripe Elements card form: Stripe.js v3 is
  loaded lazily, the Card Element is mounted by Stripe, and only the
  resulting `pm_...` token plus brand/last4/expiry is posted to the API.
  Unconfigured deployments keep the token-paste form (DECISIONS-093; see
  `docs/PSP_CERTIFICATION.md` for the sandbox harness and runbook).

Webhook routes (`/webhooks/{gateway}`) carry **no session auth**: the
signature is the authenticator, verified over the raw body bytes.

Alert delivery (`POST /api/v1/alerts/webhook`, DECISIONS-094): Alertmanager
posts its v4 notifications with `Authorization: Bearer <ALERT_WEBHOOK_TOKEN>`
(constant-time compare; unset token returns 503, missing/wrong 401). Notified
alerts are stored in `alert_events` with dedup on `(fingerprint, status,
starts_at)`; a firing and a resolved notification are separate rows sharing
the fingerprint. Staff read them newest-first at `GET /api/v1/admin/alerts`
or in the admin UI at `/admin/alerts` (filters, offset paging, metadata).
With `ALERT_PAGING_WEBHOOK_URL` set, new alert rows also enqueue one durable
`alert_paging_deliveries` row in the ingest transaction (migration
`0047_alert_paging`); the worker signs (optional `ALERT_PAGING_WEBHOOK_SECRET`)
and delivers after commit with retries/backoff, so a paging outage never
rolls back ingestion. Empty URL keeps the receiver log-only
(DECISIONS-096).

## Frontend

React 18 + Vite SPA (`frontend/`), served same-origin behind the API so
the httpOnly session cookie stays a first-party cookie:
- dev: Vite server proxying `/api` to the backend;
- prod: the TLS edge proxies `/api/` and `/webhooks/` directly to the
  backend and everything else to the static nginx image
  (`Dockerfile.prod`, DECISIONS-026/036). The frontend keeps its own
  `/api` proxy for non-edge setups, but deliberately refuses
  `/webhooks/`;
- routing with role-gated `/admin/*` and `/app/*` areas;
- typed API wrappers (`src/api/endpoints.ts`) mirror the backend routes.

## Background work

The billing worker (`backend/app/worker.py`) runs the billing cycle on a
schedule (APScheduler) against the same database. Each cycle binds an
injectable business clock, runs billing/dunning/retention in one
transaction, then delivers queued email, customer webhooks and alert paging
after commit. Retention prunes password-reset tokens, outbox metadata,
`alert_events` (`RETENTION_ALERT_EVENTS_DAYS`, default 30; events with an
undelivered paging row are preserved), `login_lockouts`
(`RETENTION_LOGIN_LOCKOUTS_DAYS`, default 30; active/recent locks are kept)
and terminal paging rows, while financial records are never auto-deleted. The
cycle is advisory-locked and the dunning ladder has its own advisory lock
(DECISIONS-066); completed `Idempotency-Key` rows older than
seven days are purged there. Cycle results are structured output
(activated/renewal/first invoices, scheduled cancellations, past-due
marked, emails/webhooks/alert paging, purges) - reported honestly, never
estimated.
On SIGTERM/SIGINT the worker calls `scheduler.shutdown(wait=True)` and
exits 0, so the 30 s compose grace window lets an in-flight cycle commit
instead of being torn down mid-transaction (DECISIONS-068).

## Audit trail

`audit_logs` is the append-only record of every money/state change
(DECISIONS-067). It is written by PostgreSQL, not by services:

- Row-level `AFTER INSERT/UPDATE/DELETE` triggers on the fifteen
  money/state tables copy `to_jsonb(OLD/NEW)` into `before_state`/
  `after_state`; the trigger fires inside the business transaction, so a
  rollback leaves no audit row.
- Actor and correlation are transaction-local settings
  (`app.actor` JSON `{id, role, source}`, `app.correlation_id`,
  `app.request_id`) set by the request middleware, the auth dependency
  and the worker. `source` is `api`, `webhook`, `worker` or `system`.
- `actor_id` is a plain UUID with no FK to `users`, so erasure or
  anonymization cannot cascade the history; no email/IP is stored.
- `audit_logs` rejects `UPDATE`/`DELETE` (row trigger) and `TRUNCATE`
  (statement trigger); there is no application write path.
- `GET /api/v1/admin/audit-logs` is admin-only and keyset-paginated on
  the monotonic id, filterable by `entity_type`, `entity_id`, `actor`
  (UUID or role), `action` and `source`; `GET .../{id}` returns one row.

## Observability & ops

- Structured JSON logs with `X-Request-ID` correlation;
  `request_failed` carries tracebacks (response bodies never do).
- `/health` (liveness), `/ready` (DB readiness), `/metrics` (Prometheus
  text, staff RBAC, path-template labels - DECISIONS-030), including
  `bl_ledger_invariant_violations_total` and per-rule gauges. The
  DB-derived gauges are cached for 15 s per process so a scrape does not
  run a dozen aggregate queries; `billing_*` aliases are the paging
  contract while the `bl_*` names remain for dashboards. The read-only
  CLI `python -m app.scripts.check_invariants` runs the same checks and
  exits non-zero on any violation.
- Monitoring profile: Prometheus scrapes the API, an Alertmanager
  delivers notifications when configured - webhook receiver first
  (`ALERT_WEBHOOK_URL` + `ALERT_WEBHOOK_TOKEN`), else email
  (`ALERT_EMAIL_TO` + `ALERT_SMTP_SMARTHOST`), else a deliberate no-op
  receiver; half-configured pairs fall through (DECISIONS-063,
  DECISIONS-094). `Watchdog` is routed to a separate no-op receiver in all
  configs. Grafana serves provisioned dashboards. Paging covers ledger
  violations (immediate), outbox lag >5 min, webhook dead-letter growth,
  backup staleness >26 h / missing (DECISIONS-068), plus Sprint 4's
  `bl_alert_webhooks_total{result=ingested|partial|duplicate|rejected}`
  counter and Sprint 4.1's
  `bl_alert_paging_deliveries_total{result=claimed|succeeded|retried|dead}`.
  Paging is optional: an operator-configured signed webhook delivers new
  alert rows from the worker; unset keeps the log log-only.
- Backups: interval `pg_dump --lock-wait-timeout=10s` with sha256
  manifests, a row-count manifest, retention, a checksum-verified
  filesystem copy, and an optional client-side encrypted S3-compatible
  rail (AES-256-CBC, mandatory passphrase, download-and-decrypt round
  trip; DECISIONS-064). `drill_ephemeral.py` restores into an isolated
  throwaway Postgres, checks row counts against the manifest and runs
  the ledger invariants; `drill_s3.sh` proves the remote copy restores.
  Verified-backup timestamps travel through the read-only `backupstatus`
  volume and are republished as `billing_backup_*` gauges.
- Runbook: `docs/OPERATIONS.md`. Limitations are stated there, not
  hidden (single-process metrics, single host, no PITR).

## Testing posture

- Backend: **780 pytest tests** against the real app + real Postgres
  (`brightloop_test`), including webhook signature/replay, idempotency,
  scheduled cancellation, late/duplicate Payment Link captures, PDF
  determinism, ledger invariants, RBAC paths, trigger-enforced audit logs,
  credit-note immutability, revenue-recognition allocation (including
  partial-refund re-amortization), MRR movement, cohorts, saved-method
  gateway adapters, the review-gated churn-model lifecycle, dunning holdout
  lift, CAMT.053/OFX statement parsing, alert webhook ingestion, strict CSRF
  and DB-backed lockout, and the keyset/scale scripts.
  Coverage gate 92% (measured **94.74%** at the Sprint 4 close; 11,449
  statements, 602 missed).
- Frontend: **73 vitest tests** across 12 files (32 suites), including the
  Stripe Elements config/attach flow; production build must be
  clean (`tsc -b` + `vite build`).
- E2E: **20 Playwright tests** on dedicated ports (DECISIONS-025) covering
  register → login, catalog, quotes, checkout + webhook payment, pause/resume,
  manual payment, refunds, bank-statement import, GDPR, rate limiting and
  lockout through the real UI; direct API calls send an explicit `Origin`.
  CI runs the same suite against a migrated, seeded `brightloop_e2e` Postgres
  service (DECISIONS-065). Locally, port 1025 must reach the Brightloop
  Mailpit because invoice emails drain synchronously after commit.
- Scale proof: `app/scripts/seed_scale.py` deterministically seeds 10,000
  subscriptions / 20,000 invoices into a disposable database and
  `benchmark_scale.py` enforces p95 < 2,000 ms for the dashboard, invoice
  list and AR aging service paths (measured p95 14.06 / 7.17 / 7.08 ms).
  Sprint 4 adds a local HTTP load test (`infra/loadtest/loadtest.py`):
  1,830 requests in 30.8 s, 59.5 req/s, p50 296 / p95 614 / p99 719 ms, all
  HTTP 200, against one local uvicorn - still not a remote/multi-replica
  capacity proof.
- Gates run per phase: `pytest`, `ruff`, `mypy`, `alembic upgrade head` +
  `alembic check`, `vitest`, `vite build`, `playwright`, plus the Phase 60
  infra syntax job (compose, nginx, promtool, amtool, backup scripts, PSP
  harness compilation). CI runs secrets-check, backend
  (3.12 and 3.13: ruff/mypy/alembic/pytest with coverage gate), frontend
  (vitest/build), ml, infra and e2e; Dependabot keeps dependencies current.

## Deliberate non-goals

See `docs/SCOPE_AND_LIMITATIONS.md` (updated through Sprint 4.1) for the full
honest boundary: no multi-tenant orgs, no live payment-gateway account or
certification (the Elements form and PSP harness are implemented; provider
keys are user-gated), no SSO/2FA/SCIM, no FX conversion, no PITR/failover,
no ML retry-timing or fraud model (the churn model is evaluated, review-gated,
versioned and served as an advisory secondary signal; the rule score remains
primary), straight-line revenue recognition only (partial refunds now
re-amortize the remaining schedule prospectively), linear usage pricing only,
and no scheduled automatic retraining, production telemetry or live
pager-provider certification (the generic paging webhook is optional and
mock-tested).
