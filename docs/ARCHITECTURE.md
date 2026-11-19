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
  carry plan/price snapshots, currency, quantity, optional discount/tax.
- **Billing engine** (`services/billing_engine.py`): one worker cycle
  activates trials, issues renewal/first invoices (sequential
  `INV-######` numbers via the row-locked `document_counters`), and marks
  overdue invoices' subscriptions `past_due`.
- **Invoices**: `open → paid` or `open → void`; line items snapshot the
  price at issue time; `amount_paid_minor` advances with payments.
- **Payments**: every attempted capture; `(gateway, gateway_payment_id)`
  unique (webhook replay = no double money). Application rules live in
  `PaymentService`: payments apply only to open invoices, overpayment is
  rejected, a paid invoice reactivates a `past_due` subscription.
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
- prod: nginx static build with the same `/api` proxy
  (`Dockerfile.prod`, DECISIONS-026);
- routing with role-gated `/admin/*` and `/app/*` areas;
- typed API wrappers (`src/api/endpoints.ts`) mirror the backend routes.

## Background work

The billing worker (`backend/app/worker.py`) runs the billing cycle on a
schedule (APScheduler) against the same database. In the demo stack it
starts only after the backend is healthy, and the cycle result is
structured output (activated/renewal/first invoices, past-due marked) -
reported honestly, never estimated.

## Observability & ops

- Structured JSON logs with `X-Request-ID` correlation;
  `request_failed` carries tracebacks (response bodies never do).
- `/health` (liveness), `/ready` (DB readiness), `/metrics` (Prometheus
  text, staff RBAC, path-template labels - DECISIONS-030).
- Runbook: `docs/OPERATIONS.md`. Limitations are stated there, not
  hidden (single-process metrics, no automated backups shipped).

## Testing posture

- Backend: 179 pytest tests against the real app + real Postgres
  (`brightloop_test`), including webhook signature/replay and RBAC paths.
- Frontend: vitest unit tests for API client and formatting; production
  build must be clean (tsc).
- E2E: Playwright on dedicated ports (DECISIONS-025) covering register →
  login, catalog, quotes, checkout + webhook payment, pause/resume,
  manual payment, refunds, and bank-statement import through the real UI.
- Gates run per phase: `pytest`, `ruff`, `mypy`, `vitest`, `vite build`,
  `playwright`. CI mirrors the backend and frontend unit/build gates.

## Deliberate non-goals

See `docs/SCOPE_AND_LIMITATIONS.md` (end of Stage B): no multi-tenant
orgs, no dunning emails beyond dunning state transitions, no gateway-side
refund calls, no proration beyond documented behavior. The honest
boundary of the build is stated, not implied.
