# Architecture

Brightloop Billing is a subscription management and recurring-billing
platform: a FastAPI/PostgreSQL backend, a React (Vite) SPA, a scheduler
worker for billing cycles, and a demo stack wired together with Docker
Compose. This document describes the system as it is built (Stage B
Phase 17); every non-obvious choice has an entry in `docs/DECISIONS.md`.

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
  cannot race into the per-step unique constraint.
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
  `past_due` subscription.
- **Refunds** (DECISIONS-028): staff-recorded credit notes against paid
  invoices, FIFO-allocated across succeeded payments (one immutable
  `Refund` row per allocation, sequential `CN-` numbers). Full refund
  reopens the invoice; partial keeps it paid; over-refund is refused.
- **Reconciliation** (DECISIONS-029): bank statements are imported CSVs
  with deterministic row matching; matched rows become audited manual
  payments, everything else is flagged - the system never guesses.
- **Identities**: `users` with roles (`admin/staff/customer` - server-side
  RBAC in `app/api/deps.py`), argon2 password hashes, httpOnly session
  cookies, `password_reset_tokens` (SHA-256 of the emailed token).

## Gateways and webhooks

`app/services/gateways.py` defines the `PaymentGateway` protocol:
- `mock` - deterministic dev/test gateway (signed `X-Signature`
  webhooks).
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
  Razorpay; no live keys exercised yet (DECISIONS-033).

Webhook routes (`/webhooks/{gateway}`) carry **no session auth**: the
signature is the authenticator, verified over the raw body bytes.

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
transaction, then delivers queued email and webhooks after commit. The
cycle is advisory-locked and the dunning ladder has its own advisory lock
(DECISIONS-066); completed `Idempotency-Key` rows older than
seven days are purged there. Cycle results are structured output
(activated/renewal/first invoices, scheduled cancellations, past-due
marked, emails/webhooks, purges) - reported honestly, never estimated.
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
  delivers email FIRING/RESOLVED when `ALERT_EMAIL_TO` +
  `ALERT_SMTP_SMARTHOST` are set (otherwise a deliberate no-op receiver;
  DECISIONS-063), and Grafana serves provisioned dashboards. Paging
  covers ledger violations (immediate), outbox lag >5 min, webhook
  dead-letter growth, backup staleness >26 h / missing, plus a continuous
  `Watchdog` routed to a no-op heartbeat receiver (DECISIONS-068).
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

- Backend: 363 pytest tests against the real app + real Postgres
  (`brightloop_test`), including webhook signature/replay, idempotency,
  scheduled cancellation, late/duplicate Payment Link captures, PDF
  determinism, ledger invariants, RBAC paths and the trigger-enforced
  audit log (actor/correlation, before/after snapshots, append-only).
  Coverage gate 92% (measured 93.52% at the Phase 57 close; not
  re-measured after Phases 59-60).
- Frontend: 14 vitest unit tests for API client and formatting;
  production build must be clean (tsc).
- E2E: Playwright on dedicated ports (DECISIONS-025) covering register →
  login, catalog, quotes, checkout + webhook payment, pause/resume,
  manual payment, refunds, and bank-statement import through the real UI.
  Since Phase 57 the same suite is a CI job against a migrated, seeded
  `brightloop_e2e` Postgres service (DECISIONS-065).
- Gates run per phase: `pytest`, `ruff`, `mypy`, `vitest`, `vite build`,
  `playwright`, plus the Phase 60 infra syntax job (compose, nginx,
  promtool, amtool, backup scripts). CI runs secrets-check, backend
  (ruff/mypy/pytest with coverage gate), frontend (vitest/build), infra
  and e2e; Dependabot keeps dependencies current.

## Deliberate non-goals

See `docs/SCOPE_AND_LIMITATIONS.md` (end of Stage B): no multi-tenant
orgs, no dunning emails beyond dunning state transitions, no gateway-side
refund calls, no proration beyond documented behavior. The honest
boundary of the build is stated, not implied.
