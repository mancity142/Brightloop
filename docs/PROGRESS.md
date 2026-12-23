# Progress

Dated log of what was done, what is next, known issues. This file is the
resume protocol: on any session restart, read this, `docs/DECISIONS.md` and the
git log, then continue from the next unfinished phase.

---

## 2026-11-11 - Phase 0: monorepo, tooling, DB, logging, error format

**Done**
- Monorepo created at `B:\projects\brightloop` (`backend/`, `frontend/`, `ml/`,
  `infra/`, `docs/`, `scripts/`), git-initialised.
- Chose to start fresh rather than reuse the attached Flask/MySQL prototype
  (`oddo_subcription_management_system-main.zip`); rationale in DECISIONS-001.
- FastAPI app factory (`backend/app/main.py`) with CORS, request-ID middleware
  (ContextVar-based, concurrency-safe), structured JSON logging (structlog).
- Consistent error format `{error: {code, message, details, request_id}}` with
  `AppError` hierarchy; handlers for validation, HTTP, and unhandled errors.
- Config via pydantic-settings from env only; `.env.example` committed;
  production guard requires a real JWT secret and forces secure cookies.
- SQLAlchemy 2.x sync engine (psycopg3), session-per-request dependency,
  Alembic wired to app settings with autogathered metadata; baseline
  migration `0001_baseline` (no tables yet).
- `infra/docker-compose.yml`: Postgres 16, Mailpit (SMTP), backend service with
  migrate-then-serve command; dev `backend/Dockerfile` (hardened in Phase 11).
- CI skeleton `.github/workflows/ci.yml`: ruff, mypy, pytest against a Postgres
  service container.
- Tests: Phase 0 smoke tests (health, ready, error shape, request-ID echo).

**Next**: Phase 1 - auth (password policy, reset flow), RBAC, staff-only-via-admin
user creation, rate limiting, full auth test suite.

**Known issues / notes**
- Local interpreter is Python 3.14; the project pins 3.12 and uv provides it
  (see DECISIONS-002).
- Frontend scaffold deferred to Phase 7 (folder reserved).

**Verification (2026-11-11)**: Docker stack healthy (postgres:16-alpine +
Mailpit). Alembic baseline `0001_baseline` applied to dev DB; `brightloop_test`
created. `ruff check` clean, `mypy app` clean (10 files), `pytest` 4/4 passed.
Fixes during verification: added `pythonpath = ["."]` + explicit
`asyncio_default_fixture_loop_scope` to pytest config; removed stdlib-only
`add_logger_name` processor from structlog config (incompatible with the
`PrintLoggerFactory` pipeline); fixed import order in the middleware module.
`.gitattributes` (LF enforcement) added post-initial-commit; renormalized here.

---

## Phase 1 - Authentication, RBAC and password reset (2026-11-11)

**Status**: complete. `ruff` clean, `mypy app` clean (23 files), `pytest` 26/26.

**Delivered**
- Migration `0002_users`: `users` (UUID pk, unique lowercased email, Argon2id
  `password_hash`, `userrole` enum admin/staff/customer, is_active, timestamps)
  and `password_reset_tokens` (FK cascade, SHA-256 `token_hash` unique,
  `expires_at`, `used_at`).
- `app/core/security.py`: Argon2id hashing/verify, password policy (8+ chars,
  upper+lower+special, DECISIONS-008), JWT encode/decode, dummy-verify for
  unknown emails (timing uniformity).
- `app/services/email.py`: `EmailSender` protocol; Mailpit SMTP sender in dev,
  in-memory capturing sender under `APP_ENV=test` (assertable in tests).
- `app/core/rate_limit.py`: in-process sliding-window limiter with
  per-endpoint keys (DECISIONS-007); login 5/5min per IP+email, forgot 3/h and
  reset 10/h per IP. Applied in the routers, raising the standard
  `rate_limited` error envelope with `retry_after_seconds`.
- Endpoints: `POST /auth/register` (customer self-signup, 201/409),
  `POST /auth/login` (sets httpOnly SameSite=Lax cookie), `POST /auth/logout`
  (204), `GET /auth/me`, `POST /auth/forgot-password` (always generic 200, no
  enumeration), `POST /auth/reset-password` (single-use via conditional
  UPDATE, 30-min expiry, pending tokens invalidated on reissue,
  DECISIONS-010), admin-only `POST /admin/users` (Literal staff/customer only,
  DECISIONS-009) and `GET /admin/users` (limit/offset).
- `app/api/deps.py`: cookie-based `get_current_user`, `require_roles(...)` RBAC
  factory, `get_email_sender`.
- Tests `tests/test_auth.py` (22): password policy matrix, duplicate email,
  httpOnly cookie set/tamper/logout, generic login errors, reset success +
  single-use + expiry + unknown-token, admin RBAC (403 customer / 401
  anonymous / 422 admin-role creation), list endpoint, login & forgot rate
  limits (429 + retry_after detail).

**Next**: Phase 2 - products, plans, prices and taxes; integer minor-unit
money core (`Money` helpers), catalog CRUD with admin RBAC, plan/price version
seeds for later billing tests.

**Known issues / notes**
- email-validator rejects `.test`/special-use domains; dev/test emails use
  `example.com` and Mailpit receives anything anyway.
- httpx TestClient emits a StarletteDeprecationWarning about httpx2; upstream
  library noise, not actionable yet.

---

## Phase 2 - Product catalog: products, plans, prices, taxes (2026-11-11)

**Status**: complete. `ruff` clean, `mypy app` clean (30 files), `pytest` 51/51.

**Delivered**
- `app/core/money.py`: integer-only money core - `round_half_up(value, bp)`,
  `apply_tax` returning (tax, gross), curated `SUPPORTED_CURRENCIES`
  whitelist (DECISIONS-011), display-only `format_amount`. No floats for
  money anywhere; tests pin the half-up rounding boundary.
- Migration `0003_catalog`: `products`, `plans` (interval_unit/count,
  draft/active/archived status), `prices` (BigInteger minor units, partial
  unique `(plan_id, currency) WHERE NOT archived`, DECISIONS-012), and
  `tax_rates` (basis_points 0..10000, single-default rule).
- Endpoints: products CRUD (`POST/GET/PATCH /products`,
  `GET /products/{id}`), plans (`POST/GET /products/{id}/plans`,
  `GET/PATCH /plans/{id}`), prices (`POST/GET /plans/{id}/prices`), taxes
  (`POST/GET/PATCH /taxes`, `GET /taxes/{id}`).
- RBAC: admin writes, staff+admin reads, customers 403; plan status machine
  enforced in service (draft→active→archived, archived final; illegal move is
  400 validation_error). Tax default is exclusive (setting a default clears
  the previous one; default cannot be deactivated directly).
- Tests: `tests/test_money.py` (6) and `tests/test_catalog.py` (19): product
  CRUD/404s, plan transitions, price duplicate-currency 409, currency
  whitelist rejection, float-amount 422 (money never floats), tax
  default-exclusivity and bounds, staff/customer/anonymous RBAC matrix.

**Next**: Phase 3 - quotes: quote builder (plan + price + discounts + tax),
quote acceptance → creates customer subscription; state machine groundwork.

**Known issues / notes**
- FastAPI does not honor `Path(alias=...)` for matching URL segments inside
  dependencies; path params are therefore declared directly as `uuid.UUID`
  (malformed values produce the standard 422 envelope, missing resources 404).
- Customer-facing catalog read comes with the portal (Phase 7); for now only
  staff/admin can list catalog resources.

---

## Phase 3 - Quotes, subscriptions and the lifecycle state machine (2026-11-11)

**Status**: complete. `ruff` clean, `mypy app` clean (40 files), `pytest` 72/72.

**Delivered**
- Migration `0004_quotes_subs`: `quotes` (customer/created-by refs, plan+price
  refs, quantity, server-side integer snapshots of unit/subtotal/discount/tax/
  total, draft→sent→accepted/declined/expired status, expires_at,
  accepted_at) and `subscriptions` (customer, plan, price, quote ref,
  currency+unit snapshot, trialing/active/past_due/paused/canceled/expired
  status, trial_ends_at, current_period_start/end, canceled_at/reason).
- `app/core/state_machine.py`: generic transition validator with explicit
  `ALLOWED_*_TRANSITIONS` maps for subscriptions and quotes; illegal moves are
  422 `unprocessable` with from/to details. Canceled/expired are terminal.
- `app/core/periods.py`: calendar-accurate `add_interval` (month/year clamping,
  e.g. Jan 31 + 1 month stays in February; Feb 29 falls back to Feb 28).
- Endpoints: `POST/GET /quotes`, `GET /quotes/{id}`, `POST /quotes/{id}/send |
  decline | accept`, `POST /subscriptions` (staff direct-create),
  `GET /subscriptions`, `GET /subscriptions/{id}`,
  `POST /subscriptions/{id}/cancel | pause | resume`.
- Quote flow: totals computed server-side from price + tax (DECISIONS-014);
  accept requires sent status + unexpired; accepting creates the subscription
  in the same transaction with period set from the plan interval (trialing
  when plan.trial_days > 0, else active). Customers see only their own
  quotes/subscriptions and cannot send quotes or direct-create subscriptions.
- Tests `tests/test_quotes_subscriptions.py` (21): total math (2 x 999.00 +
  18% = 2357.64 INR), zero-tax quotes, non-customer rejection, price/plan
  mismatch 404, draft-plan 400, draft→accept 422, accept→subscription
  snapshots, double-accept 409, declined/expired quotes, single subscription
  per quote, customer-scoped listing, cancel terminality, pause/resume,
  active↔past_due legality (Phase 4 groundwork), month clamping.

**Next**: Phase 4 - billing engine: invoices, invoice line items, proration
for quantity changes, APScheduler worker for trial end / renewal runs.

**Known issues / notes**
- Quote→subscription uniqueness is enforced in the service layer; a DB unique
  constraint on `subscriptions.quote_id` will be added with Phase 4's
  invoice/finalization work.

---

## Phase 4 - Billing engine: invoices, worker, past-due (2026-11-11)

**Status**: complete. `ruff` clean, `mypy app` clean (45 files), `pytest` 87/87.

**Delivered**
- Migration `0005_invoices`: `invoices` (sequential `number` INV-000001…,
  subscription/customer refs, period bounds, integer snapshot totals,
  `amount_paid`, open/paid/void status, issued_at/due_date/paid_at/voided_at),
  `invoice_line_items`, `document_counters` (row-locked sequence), plus
  `subscriptions.tax_rate_id` snapshot column.
- `app/services/billing_engine.py`: prepaid cycle (DECISIONS-015) -
  trial end → active + first invoice; renewal when period end reached
  (period advance + invoice in one transaction, idempotent); open invoices
  past due mark active subscriptions past_due; `issue_invoice` computes
  subtotal/tax server-side from snapshots; `InvoiceService` list/get/void.
- `app/worker.py`: standalone APScheduler process (`uv run python -m
  app.worker`), 1-minute interval, single-instance jobs, committed per cycle.
  Same cycle exposed as `POST /api/v1/admin/billing/run` (admin-only) for ops.
- Endpoints: `GET /invoices` (customer sees own), `GET /invoices/{id}`,
  `POST /invoices/{id}/void` (open only, 409 otherwise), subscription
  quantity change via `PATCH /subscriptions/{id}` (next-renewal effect,
  DECISIONS-016).
- Config: `INVOICE_DUE_DAYS=7` (+ .env.example).
- Tests `tests/test_billing_engine.py` (16): first invoice with 18% GST math,
  sequential numbers, no-tax path, renewal invoice + period advance +
  idempotency, no premature renewal, trial end activation + first invoice,
  overdue → past_due (and stays, no double-mark), within-due stays active,
  void lifecycle (409 on re-void), customer-scoped invoice visibility, RBAC
  (void/run 403s), quantity change reflected on next invoice, due-date config.

**Next**: Phase 5 - discounts (percent/fixed coupon codes, application rules,
per-subscription discount tracking) layered into quote and invoice math.

**Known issues / notes**
- Invoice "paid" status arrives with the payments phase (Phase 6); nothing
  writes it yet, and `void` refuses invoices with recorded payments.
- Subscription→quote uniqueness still service-level (documented Phase 3).

---

## Phase 5 - Discounts: percent/fixed, once/forever, redemption limits (2026-11-11)

**Status**: complete. `ruff` clean, `mypy app` clean (50 files), `pytest` 101/101.

**Delivered**
- Migration `0006_discounts`: `discounts` table plus `quotes.discount_id` and
  `subscriptions.discount_id` FK columns.
- `app/services/discount_service.py`: validation (code format, percent
  0.01–100%, fixed requires supported currency), unique case-insensitive
  codes (409), `redeemable` checks (active, not expired, under redemption
  limit, currency match for fixed), `record_redemption` counter, and the pure
  `compute_discount_minor` helper shared by quotes and invoices (fixed capped
  at subtotal; `once` duration stops after the first invoice).
- Discount application: quote totals now subtract the discount before tax
  (tax on net); the accepted quote's discount carries onto the subscription;
  invoices compute discount per period via `billing_engine.issue_invoice`
  (checking for prior invoices for `once` duration).
- Endpoints: `POST/GET/PATCH /discounts`, `GET /discounts/{id}`; admin writes,
  staff reads. `discount_id` accepted on `POST /quotes` and
  `POST /subscriptions`.
- Tests `tests/test_discounts.py` (14): percent/fixed creation, currency
  requirements, duplicate code 409, staff write 403, discounted quote math
  (199800 − 19980 + 18% of 179820 = 212188), fixed cap → zero total, expired
  discount 400, exhausted redemptions 400, fixed-currency mismatch 400,
  discount flow quote→subscription→invoice, forever discounts on renewals,
  once-discount stops after first invoice, deactivation semantics, and pure
  helper rules.

**Next**: Phase 6 - payments & reconciliation: mock + Razorpay/Stripe
abstraction, payment records, webhook handling, invoice payment application,
reconciliation rules.

**Known issues / notes**
- Subscription→quote uniqueness still service-level (carried into Phase 6).
- Percent discounts round half-up on the discounted subtotal; a fixed
  discount is capped so `total` can never go negative.

---

## Phase 6 - Payments & reconciliation (2026-11-11)

**Status**: complete. `ruff` clean, `mypy app` clean (56 files), `pytest`
119/119.

**Delivered**
- Migration `0007_payments`: `payments` table - invoice/customer refs,
  gateway + `gateway_payment_id`, integer `amount_minor`, currency,
  pending/succeeded/failed/refunded status, note, `created_by`, succeeded /
  refunded timestamps, unique index `uq_payments_gateway_reference` on
  `(gateway, gateway_payment_id)`.
- `app/services/gateways.py`: one payment-gateway protocol; `mock` gateway
  functional (`mockpay_*` intents + checkout URL), Razorpay/Stripe adapters
  present but raising "not configured" errors (DECISIONS-019), `manual`
  gateway name for staff-recorded payments.
- `app/services/payment_service.py` (DECISIONS-018): staff manual records
  (amount must be positive and not exceed the remaining due), mock checkout
  creating pending payments, HMAC-verified webhook processing, payment
  application (invoice `amount_paid` advances; `paid` at full coverage with
  `paid_at`; `past_due` subscription returns to `active`), replay-idempotent
  webhook responses.
- Endpoints: `GET /payments` + `GET /payments/{id}` (customer sees own),
  `POST /invoices/{id}/payments` (staff/admin manual records),
  `POST /invoices/{id}/pay` (checkout; owner customer or staff), and
  unauthenticated-but-signed `POST /webhooks/{gateway}` (HMAC-SHA256 of the
  raw body in `X-Signature`).
- Config: `PAYMENT_WEBHOOK_SECRET` (required to be real in production),
  `RAZORPAY_KEY_ID/SECRET`, `STRIPE_SECRET_KEY` placeholders (+ .env.example).
- Tests `tests/test_payments.py` (18): partial-then-full manual payment ->
  `paid`, overpayment 422, payments on voided invoices 409, non-positive
  amounts 422, customer cannot record manual payments, pending mock checkout
  leaves the invoice untouched, webhook completes checkout and flips
  `past_due` -> `active`, replay idempotency (exactly one payment row),
  invalid signature 400 (nothing applied), amount mismatch 400, unknown
  reference 404, failed-status webhook, unknown/manual gateway 400,
  unconfigured Razorpay fails loudly 400, customers cannot pay others'
  invoices 403, payment scoping, and a paid-then-renewed end-to-end flow.

**Next**: Phase 7 - React frontend: scaffold (Vite/TS), auth screens, admin
portal (catalog/quotes/subscriptions/invoices) and customer portal (own
subscriptions/invoices/pay checkout).

**Known issues / notes**
- Refund flows (`refunded` status exists on the model) are Stage B scope.
- Razorpay/Stripe intents remain unimplemented until keys are configured;
  the API fails loudly rather than simulating charges.
- Subscription→quote uniqueness still service-level (carried forward).

---

## Phase 7 - React frontend: scaffold, admin portal, customer portal (2026-11-11)

**Status**: complete. `tsc` strict build clean, `vitest` 12/12, production
bundle builds (185 KB JS / 2.6 KB CSS). Browser smoke test against the live
API passed end-to-end.

**Delivered**
- Vite + React 18 + TypeScript scaffold (`frontend/`) with strict tsconfig,
  Vitest (jsdom) and a dev-server proxy of `/api` to the FastAPI backend so
  the httpOnly session cookie stays same-origin.
- `src/api/client.ts`: single fetch wrapper - same-origin credentials, JSON,
  204 handling, and the backend error envelope parsed into a typed `ApiError`
  (code, status, request_id) so the UI can display real messages.
- `src/api/types.ts` + `endpoints.ts`: response types mirrored from the
  Pydantic schemas and typed wrappers for auth, catalog, discounts, quotes,
  subscriptions, invoices and payments.
- Auth: `AuthProvider` context (cookie-session aware via `GET /auth/me`),
  login/register pages, role-gated routes (`RequireRole`), role-aware nav.
- Admin portal (admin/staff): catalog read view (products/plans/prices/taxes),
  quotes (send/accept/decline by status), subscriptions (pause/resume/cancel),
  invoices (list, record manual payment inline, void), discounts (read view).
- Customer portal: my subscriptions (pause/resume/cancel, trial banner) and
  my invoices with "Pay now" mock checkout that creates a pending payment and
  shows the gateway reference.
- Shared `lib/format.ts`: integer-minor-unit money formatting (2- and
  0-decimal currencies, negatives), basis-point tax display, date and
  enum-title helpers; money is never recomputed client-side.
- Tests (12): money formatting rules, basis points, title case, and the API
  client (error envelope, success parse, 204, cookie/JSON headers, generic
  fallback for non-JSON failures).
- Browser smoke test: seeded a product/plan/price/tax/discount/subscription/
  quote through the live API, then verified admin login → catalog/quotes/
  invoices (INV-000001, ₹1,178.82 = ₹999 + 18% GST, record-payment/void
  actions) → customer login → my invoices → "Pay now" creating a pending
  `mockpay_*` payment; zero console errors. Fixed the missing `AuthProvider`
  wrapper the smoke test caught.

**Next**: Phase 8 - finance dashboards & analytics (aggregates: MRR, revenue,
dunning status, admin dashboard API + UI).

**Known issues / notes**
- Admin catalog/quote/subscription creation remains API-first (forms arrive
  with Phase 8+ polish); portal pages are fully functional reads + actions.
- Playwright E2E suite is scheduled for Phase 10.

---

## 2026-11-12 - Phase 8: finance dashboards & analytics (MRR, revenue, receivables, admin dashboard)

**Done**
- `app/services/analytics_service.py`: a single `AnalyticsService.snapshot()`
  computes, per currency (money always integer minor units, currencies never
  mixed): active/past_due subscription counts, MRR, revenue this calendar
  month, open receivables and overdue invoice count. MRR normalises each
  price to monthly using exact basis-point helpers (day x100/3000, week
  x100/4000, year x833/1000) and counts only active/past_due subscriptions;
  revenue = sum of `succeeded` payments in the current calendar month;
  receivables = remaining due on open invoices; overdue = open invoices with
  `due_date < now`. No estimates are invented - every figure is derived from
  committed data.
- Explicit plan-id -> Plan map loaded once per snapshot to avoid N+1 queries
  (no ORM relationship added to `Subscription`).
- `app/api/analytics.py`: `GET /api/v1/admin/analytics` (staff+admin RBAC via
  `require_roles`), returns the snapshot as a versioned response schema.
- Frontend `AdminDashboard.tsx` at `/admin`: default landing page for admins
  with "Dashboard" nav link; per-currency stat cards (subscriptions,
  monthly recurring revenue, revenue this month, receivables, overdue count)
  using the shared money formatter, plus quick links to catalog/invoices.
  Analytics fetched via the typed API layer; loading and error states shown.
- Tests: 6 backend tests (`tests/test_analytics.py`) covering empty-state
  snapshot, MRR normalisation across billing periods, currency grouping,
  revenue-by-month windowing, receivables/overdue and RBAC (403 for
  customers). Frontend vitest suite extended to 12/12 with the dashboard
  route; production build clean (188.66 kB JS).
- Full backend suite verified green with DB up: 125 passed (was skipped in
  the earlier run because Docker Desktop had shut down; restarted containers
  and re-ran).

**Next**: Phase 10 - E2E tests (Playwright) + docs polish; Phase 11 -
containers/deploy (Redis-backed rate limiter swap, compose worker service),
then the Stage A report.

**Known issues / notes**
- MRR normalisation uses fixed ratios (30-day month, 4-week month, 12-month
  year); acceptable for a finance view, documented rather than hidden.
- Revenue window is the server's calendar month (UTC); timezone-localised
  reporting is out of scope for now.
- Dashboard is read-only; no date-range pickers or exports yet (Phase 10+
  polish if time permits).

---

## 2026-11-12 - Phase 9: 100k-row seed, performance work, ML scaffolding

**Status**: Complete. Committed as Phase 9. Full backend suite 133 passed
(125 prior + 8 new), ruff + mypy clean, frontend untouched this phase.

**Done**
- Migration `0008_performance_indexes` (+ mirrored model `__table_args__`):
  `ix_invoices_customer_issued`, partial `ix_invoices_open_due`
  (`WHERE status='open'`), `ix_payments_status_succeeded`,
  `ix_subscriptions_customer_created`, partial
  `ix_subscriptions_active_period_end`, `ix_quotes_customer_created`.
  Chosen from the actual query shapes in the service layer; applied to the
  dev DB via `alembic upgrade head`.
- Analytics snapshot rewritten from load-every-row ORM loops to SQL
  `GROUP BY` aggregates. Rounding semantics preserved exactly: the monthly
  amount is rounded *per subscription* in SQL
  (`floor((amount*bp + 5000) / 10000)` = same integer half-up formula as
  `core.money.round_half_up`), never round-the-sum. Same response shape;
  all 6 Phase 8 tests pass unchanged.
- `app/scripts/seed.py`: deterministic bulk seed sized from one `--rows`
  budget (default 100k). Same parameters -> same counts/shapes (seeded RNG);
  UUIDs/timestamps differ. Refuses production env and non-empty DBs without
  `--wipe`; inserts exactly what it prints. Past-due rule mirrors the
  billing engine: a subscription is `past_due` only when its latest
  non-void invoice is open and overdue. Dev DB seeded: 2,002 users,
  2,000 subscriptions, 8,000 quotes, 29,332 invoices, 29,332 line items,
  22,907 payments = 93,582 rows in ~9.5 min.
- `app/scripts/benchmark.py`: measured medians (7 runs, 1 warm-up) on the
  seeded volume - local Dockerized Postgres 16:
  | query | median ms |
  | --- | --- |
  | invoice list page (limit 50) | 7.0 |
  | customer-filtered invoice list | 2.2 |
  | analytics snapshot | 7.1 |
  | overdue open-invoice scan | 2.7 |
  | renewal scan | 1.2 |
  | payments for one invoice | 1.1 |
  | invoices for one subscription | 1.2 |
  These are the only performance numbers the project claims.
- `ml/` scaffolding (own uv project, not wired into the product):
  `export_features.py` (per-subscription behavioral features from the DB,
  integer money, proxy churn label = canceled/expired) and
  `train_churn.py` (logistic-regression baseline, class_weight=balanced).
  Measured run on the seeded data: 2,000 subscriptions / 344 churned;
  accuracy 0.502, churn precision 0.188, recall 0.570, F1 0.282,
  ROC AUC 0.553. Weak numbers are reported honestly: the baseline proves
  the pipeline on *simulator* data, it is not a production model, and no
  model output reaches the API or users.
- Tests (8 in `tests/test_seed_and_perf.py`): seed counts match the DB and
  the returned summary; amount invariants (`total = subtotal - discount +
  tax`, succeeded payments pay in full, no double application); status
  consistency (past_due <-> latest open overdue invoice; void invoices
  carry no payments); determinism of composition; all six performance
  indexes exist; CLI guards (refuses production env, refuses test DB
  without `--yes`).

**Next**: Phase 10 - Playwright E2E suite + docs polish.

**Known issues / notes**
- Seed run takes ~9.5 min (row-by-row executemany via SQLAlchemy Core);
  acceptable for a one-time dev seed, could use COPY later if needed.
- Seed lands ~93.6k rows at the default mix (payment rate estimate slightly
  optimistic); pass `--rows 110000` if a strict 100k+ is wanted.
- The churn label is a proxy (paused subs may return); documented in
  `ml/README.md`. Metrics live in `data/metrics.json` (gitignored),
  regenerated per run.

---

## Phase 10 - Playwright E2E suite + docs polish (2026-11-13)

**Status**: Done.

**Done**
- Playwright E2E suite in `frontend/e2e/` (`auth`, `admin-portal`,
  `billing` specs + shared `helpers.ts`): **9/9 passing**. The config
  auto-starts the Vite dev server and the backend against the seeded dev
  database (`reuseExistingServer`), with dev-only raised rate limits so
  shared seed accounts don't trip 429s. Runs are sequential (1 worker) by
  design - the specs share the dev DB. Docs: `docs/E2E.md`.
- Bug fix: `POST /auth/register` now sets the session cookie like
  `login` does - registering logs the user in (the customer portal
  "land after signup" flow was broken without it).
- Bug fix: customer/admin list pages (`CustomerSubscriptions`,
  `CustomerInvoices`, `AdminQuotes`, `AdminInvoices`,
  `AdminSubscriptions`) now surface fetch errors as an in-page error
  state instead of an endless "Loading..." placeholder. A generic
  wrapper component was rejected: JSX children evaluate eagerly, so the
  wrapper crashed on null data before the fallback could render; the
  pages use explicit early returns instead.
- Bug fix: customer subscription actions show only Cancel - pause/resume
  are staff-only operations (UI now matches server-side RBAC).
- DECISIONS-021: `DbTransactionMiddleware` owns the per-request session
  and commits (status < 400) before the response is delivered, fixing the
  FastAPI yield-dependency teardown ordering (teardown runs after the
  response). Registered in `main.py` (CORS -> DbTransaction ->
  RequestContext outermost); `core/db.get_db` yields the middleware
  session with a non-HTTP fallback. This closes the checkout->webhook
  race window for real gateways. 133/133 backend tests still pass.
- DECISIONS-022: E2E runs against the seeded dev DB (not a hermetic test
  DB) with unique-per-run data - documented trade-off.
- Root cause of the last red test, for the record: the "customer pays"
  spec extracted the gateway payment reference from the UI notice with
  `/ref (mockpay_\S+?)\./`, and `\S` happily consumed the closing
  parenthesis, so the webhook was called with `mockpay_...)` - a ref that
  never existed -> deterministic 404. The checkout row was always
  committed correctly. Fixed to `/ref (mockpay_[A-Za-z0-9]+)\)\./`. Two
  red herrings cost real time: (a) `uv run` buffers the child's stdout
  when piped, so temporary DEBUG log lines never appeared in Playwright's
  `[WebServer]` capture while the same lines showed in a manual run; (b)
  `netstat -ano` shows inert PID-0 listeners on :8000 after killed
  processes, which looked like a split-brain server. A
  write-to-file instrumentation in the service finally proved the same
  PID served checkout and webhook - and revealed the `)` in the ref.
- Quality gates: backend 133/133 pytest, ruff + mypy clean; frontend
  vitest 12/12; `tsc -b && vite build` clean; E2E 9/9.

**Next**: Phase 11 - containers/deploy (Redis-backed rate limiter swap,
compose worker service, one-command demo) and the Stage A report.

**Known issues / notes**
- Killing the `uv` parent of a Playwright-spawned backend can orphan the
  uvicorn grandchild; kill strays (`node,uv,uvicorn,python`) before
  rerunning, or `reuseExistingServer` may hand tests a stale server.
- E2E leaves rows in the dev DB (unique-per-run emails/refs prevent
  collisions); acceptable, documented in `docs/E2E.md`.
- Playwright stores its E2E output in `frontend/test-results/` and
  `playwright-report/` (gitignored); run logs written to
  `frontend/e2e-*.log` during debugging were deleted before commit.

---

## Phase 11 - container deploy: Redis rate limiter, worker, one-command demo (2026-11-13)

**Status**: Done. Stage A complete.

**Done**
- Redis-backed rate limiter (`core/rate_limit.py`): when `REDIS_URL` is
  set, the sliding window lives in a Redis sorted set so the limit is
  shared across processes/replicas/restarts (DECISIONS-023). Rejected
  attempts do not extend the window; keys are hashed (no emails/IPs in
  Redis); checks fail open with a loud warning if Redis is unreachable.
  The in-process limiter remains the zero-config default, same
  interface, so dev/E2E behaviour is unchanged.
- 7 new tests (`tests/test_rate_limit_redis.py`) using fakeredis with an
  injectable clock: limit/block, key isolation, full + partial window
  expiry, reset, fail-open on connection errors, no-PII keys.
  Backend suite now **140/140**.
- Compose stack (`infra/docker-compose.yml`) is now the full demo:
  Postgres, Mailpit, **Redis** (healthcheck), backend
  (healthcheck; runs `alembic upgrade head`, then
  `python -m app.scripts.seed --if-empty`, then uvicorn), the
  **billing worker** (`python -m app.worker`, gated on backend health so
  migrations finish first), and the **frontend** (Vite dev server with
  `VITE_API_PROXY=http://backend:8000`). One command:
  `cd infra && docker compose up -d --build`.
- `app/scripts/seed.py` gained `--if-empty` (skips when the DB already
  has data) so container restarts are fast while the first run seeds
  ~94k rows.
- Backend Dockerfile hardened: multi-stage (uv `--frozen --no-dev` into
  a copied venv), non-root user, bytecode compiled; compose commands no
  longer need uv. Frontend Dockerfile + `.dockerignore` for both.
- `vite.config.ts` proxy target now overridable via `VITE_API_PROXY`
  (container stack points at the backend service); `@types/node` added
  so the config type-checks.
- Fix: `CORS_ORIGINS` as a plain comma-separated env string crashed
  pydantic-settings (it JSON-parses complex fields before validators);
  annotated with `NoDecode` so `_split_origins` handles strings
  (`.env.example` documented accordingly).
- Verified live in the container stack: all 6 containers healthy; login
  through the frontend proxy 200; 6th login from one source IP blocked
  with 429 via the Redis limiter (key visible with `redis-cli --scan
  --pattern "bl:rl:*"`); worker cycle committed (`past_due_marked=1003`
  on the seeded dev DB - the real engine running); seed correctly
  skipped on restart (`Database already seeded; skipping (--if-empty)`).
- E2E moved to dedicated ports (frontend 5174 with `--strictPort` and
  `VITE_API_PROXY=http://localhost:8010`; backend 8010) - found live
  that a running demo stack caused Playwright to reuse the *container*
  servers on 5173/8000 (real rate limits, no env overrides) and 4 of 9
  tests silently did not run. Dedicated ports make the suite immune to
  whatever else is running (DECISIONS-025); E2E re-verified 9/9 with
  the container stack still up.
- Docs: Stage A report (`docs/STAGE_A_REPORT.md`), README one-command
  demo section + status banner, DECISIONS-023/024/025, `docs/E2E.md`
  port notes.
- Gates at close: backend 140/140 pytest, ruff + mypy clean; frontend
  build clean, vitest 12/12.

**Next**: Stage B - Phase 13 (real gateway + SMTP adapter completion).

**Known issues / notes**
- The worker runs the real billing cycle every minute on whatever DB it
  points at; on the seeded dev DB it marks past-due subscriptions as
  part of normal operation (expected, but dev data does evolve).
- Rate limiting fails open during a Redis outage (DECISIONS-023) -
  documented trade-off, revisit if abuse becomes a real threat.
- The frontend container runs the Vite dev server (demo parity with the
  developer workflow); a static production build behind nginx is
  deferred to Stage B.

---

## Stage B Phase 12 - production frontend serving (2026-11-13)

**Status**: Done.

**Done**
- `frontend/Dockerfile.prod`: multi-stage image - `npm run build` then
  nginx serving the static bundle. `frontend/nginx/default.conf`:
  immutable cache for fingerprinted assets, no-cache SPA shell with
  index.html fallback, `/api` reverse-proxied to the backend service
  (same-origin httpOnly cookie contract preserved), `/webhooks`
  intentionally 404 at the frontend tier.
- `infra/docker-compose.prod.yml` override swaps the demo's Vite dev
  frontend for the nginx build on port 8080:
  `docker compose -f docker-compose.yml -f docker-compose.prod.yml up
  -d --build` (DECISIONS-026). The default demo stack is unchanged.
- Verified live: prod UI 200 on `/` and SPA fallback `/login`; login
  through the nginx `/api` proxy returns 200 with the session cookie;
  `/api/v1/health` through nginx 200; dev frontend restored afterwards.
- README: production frontend section.

**Next**: Stage B Phase 13 - real gateway + SMTP adapter completion.

**Known issues / notes**
- TLS/real domain termination is environment-specific (reverse proxy /
  cloud LB) and intentionally not baked into the compose files; the
  backend already forces `cookie_secure` when `APP_ENV=production`.

---

## Stage B Phase 13 - real gateway (Razorpay) + SMTP adapter completion (2026-11-13)

**Status**: Done.

**Done**
- Razorpay adapter is real (`services/gateways.py`, DECISIONS-027):
  `create_intent` calls the Payment Links API (hosted checkout page)
  with per-request Basic auth, integer minor units, partial payments
  and Razorpay-side notifications off. Injected `httpx.Client` transport
  (tests use `MockTransport` and assert the exact request). Unconfigured
  keys -> loud "not configured" error; API failures -> new
  `GatewayError` (502) with Razorpay's error description.
- Razorpay webhook ingestion (`POST /webhooks/razorpay`): HMAC-SHA256
  raw-body signature verified with `RAZORPAY_WEBHOOK_SECRET` in
  `X-Razorpay-Signature`; `payment_link.paid/expired` and
  `payment.captured/failed` events normalized to the app's webhook
  contract. Mock gateways keep `X-Signature`/`PAYMENT_WEBHOOK_SECRET`.
  Both signatures enforced (missing header -> 400).
- Stripe adapter now honestly reports "not implemented in this build"
  instead of implying it just needs a key.
- SMTP sender completed: optional AUTH (`SMTP_USER`/`SMTP_PASSWORD`)
  and TLS modes (`SMTP_TLS`: none | starttls | ssl). Delivery failures
  are logged (`email_send_failed`) and swallowed - an SMTP outage must
  not 500 a password-reset request (the previous code logged then
  re-raised, contradicting its own comment).
- 12 new tests (adapter request shape/parsing/failure mapping, webhook
  signature + event normalization, and a full
  checkout -> signed webhook -> invoice paid flow through the real app
  and test DB). Backend suite now **152/152**; ruff + mypy clean.
- Verified live: password-reset email delivered through real SMTP to
  the Mailpit container (subject + recipient asserted via Mailpit API).
  E2E re-verified 9/9 (webhook route changed).

**Next**: Stage B Phase 14 - refunds + credit notes.

**Known issues / notes**
- Live Razorpay calls cannot be exercised without real keys; the adapter
  is verified against the documented request/response contract with a
  mocked transport, and the webhook flow is exercised end-to-end with
  real HMAC signatures. When keys are provided, the only remaining
  verification is one sandbox order (documented in `docs/E2E.md`
  follow-up).
- `GatewayError` intentionally does not retry: payment-link creation is
  user-initiated and idempotency is handled at the webhook layer.

---

## Stage B Phase 14 - refunds + credit notes (2026-11-14)

**Status**: Done.

**Done**
- `Refund` model (`app/models/payments.py`) + migration `0009_refunds`:
  one immutable row per FIFO allocation against a succeeded payment,
  sequential credit-note number (`CN-` via the row-locked
  `document_counters`), gateway identity copied from the payment
  (DECISIONS-028).
- `PaymentService.record_refund` (staff-only): refunds only on **paid**
  invoices; amount allocated FIFO across succeeded payments (oldest
  capture first); a payment fully covered by refunds flips to
  `refunded` (`refunded_at` set); refunding the whole paid amount
  reopens the invoice (`open`, `paid_at` cleared, `amount_paid_minor`
  back to 0 - it can genuinely be paid again); partial refunds keep the
  invoice `paid`. Over-refunding is rejected with the exact
  `refundable_minor` figure. Unknown/targeted-payment mismatches 404;
  zero/negative amounts 422.
- Webhook safety: a replayed webhook for a **refunded** payment is
  ignored (logged `webhook_replay_ignored_refunded`) - refunded is
  terminal, a payment is never resurrected.
- API: `POST /invoices/{id}/refunds` (201, admin+staff, returns the
  created allocations), `GET /invoices/{id}/refunds` (staff + owning
  customer), `GET /refunds` (admin+staff, `invoice_id`/`customer_id`
  filters), `GET /refunds/{id}` (staff + owning customer; another
  customer's refund 403).
- Analytics snapshot: `refunds_this_month_by_currency` reported beside
  gross revenue - refunds are never silently netted into revenue.
- 12 backend tests (full/partial/split-FIFO/targeted refunds, invoice
  reopen + genuine repay, over-refund, open/void invoice rejection,
  zero amounts, unknown payment, RBAC 403s, listing filters, credit-note
  sequence) - suite **164/164**; ruff + mypy clean.
- Frontend: `Refund` type + `invoicesApi.recordRefund/listRefunds`;
  admin invoices page shows an inline refund form (amount + reason) on
  paid invoices; vitest 12/12, build clean.
- E2E: new scenario - staff pays an invoice manually, records a partial
  refund (invoice stays `Paid`), then the full refund (invoice returns
  to `Open`): **10/10** on the dedicated ports. Dev database migrated
  (`alembic upgrade head`) for the E2E host server.

**Next**: Stage B Phase 15 - bank-statement reconciliation.

**Known issues / notes**
- Gateway-initiated refunds (`refund.processed` webhooks, gateway-side
  refund APIs) are intentionally out of scope; recorded refunds are the
  source of truth until a real gateway credential exists (documented in
  DECISIONS-028).
- Found and fixed a latent Phase 13 bug while rebuilding the demo stack:
  `httpx` (now a runtime dependency of the Razorpay adapter) was only
  declared in the dev dependency group, so the production image crashed
  on import (`ModuleNotFoundError: No module named 'httpx'`). It is now
  a main dependency in `pyproject.toml` and the rebuilt backend/worker
  containers are verified healthy.
- The `paymentstatus` enum already contained `refunded` from Stage A, so
  no enum migration was needed; the analytics snapshot gained a key
  (`refunds_this_month_by_currency`) which is additive for API clients.

---

## Stage B Phase 15 - bank-statement reconciliation (2026-11-14)

**Status**: Done.

**Done**
- `BankStatement`/`BankStatementRow` models + migration
  `0010_reconciliation`: statements are hash-identified (SHA-256 of the
  exact content - re-import is a 409, no double payments) and rows store
  the bank facts plus the deterministic decision and a human-readable
  note (DECISIONS-029).
- `ReconciliationService`: strict CSV parsing (line-numbered validation
  errors for header/dates/amounts/currency), then per-row matching:
  invoice-number reference + exact remaining due -> manual payment via
  `PaymentService.record_manual` (audited note cites file and line);
  wrong amount/currency/closed invoice -> flagged, nothing recorded;
  no reference + exactly one open invoice with that remaining due ->
  matched; several -> `ambiguous`; none -> `unmatched`. A row never
  creates a partial payment.
- API: `POST /reconciliation/statements` (admin+staff, returns the
  statement with rows + per-status counts + recorded total),
  `GET /reconciliation/statements`, `GET /reconciliation/statements/{id}`
  (404 on unknown). Customers are 403 everywhere.
- Frontend: admin "Reconciliation" page with CSV file upload, per-row
  result table (status badges + notes) and import history; route
  `/admin/reconciliation` and nav link (staff/admin only).
- 10 backend tests (reference match, amount mismatch, unique-amount
  match, ambiguity, unknown reference, currency mismatch, same-invoice
  double-row refused, re-import 409, malformed CSVs with line numbers,
  RBAC, listing round-trip) - suite **174/174**; ruff + mypy clean
  (65 files).
- E2E: admin uploads a statement through the UI file input and sees
  Matched: 1 / Unmatched: 1 with row notes - **11/11**. Dev database
  migrated for the E2E host server.
- Fixed two latent issues exposed by the growing demo database:
  `GET /products` now lists newest first (the oldest-first order pushed
  new products past the 50-row page), and the catalog page gained
  previous/next pagination instead of silently truncating.

**Next**: Stage B Phase 16 - observability & ops.

**Known issues / notes**
- Statement rows must reference an invoice number or match a unique
  remaining amount; ambiguous rows require the operator to re-submit
  with a reference (by design - no guessing).
- Gateway-side statement formats (MT940/CAMT) are out of scope; the CSV
  contract is documented on the page itself.

---

## Stage B Phase 16 - observability & ops (2026-11-14)

**Status**: Done.

**Done**
- Metrics (DECISIONS-030): outermost `MetricsMiddleware` records
  `bl_requests_total{method,route,status}` and a latency histogram
  (`_bucket/_sum/_count/_max`) per route into an in-process registry;
  `GET /api/v1/metrics` renders Prometheus text format
  (`text/plain; version=0.0.4`) with zero new dependencies. Route labels
  are prefix-included templates (never raw paths - bounded cardinality);
  all histogram buckets are always exposed, including zero-filled ones.
  Endpoint is staff/admin only - no unauthenticated metrics leak.
- `/health` (liveness, no DB touch) and `/ready` (DB `SELECT 1`) probes
  documented; container healthchecks already use them.
- `docs/OPERATIONS.md` runbook: stack table, probes, metrics series +
  RBAC scraping note, log fields and the domain events to watch,
  migrations, seed, pg_dump backup/restore commands, a money-incident
  checklist (refunds, bad imports, webhook replays, rate-limiter lockout)
  and an honest list of operational limits (no automated backups, no
  alerting pipeline, single-process metrics).
- 5 backend tests (counter/class buckets, cumulative histogram buckets,
  text-format validity line-by-line, RBAC on `/metrics`, probes, route
  templates incl. `unmatched` and no raw-path leakage).

**Next**: Stage B Phase 17 - CI/CD pipeline + promised docs
(`docs/ARCHITECTURE.md`, `docs/ER_DIAGRAM.md`).

**Known issues / notes**
- Metrics are per-process (reset on restart); documented in the runbook.
  A multi-replica deployment would want the standard Prometheus
  multi-replica conventions - out of scope here.
- The route template resolution reads FastAPI's effective route context
  (its private scope entry) with safe fallbacks; the pinned FastAPI
  version keeps this stable.

---

## Stage B Phase 17 - CI/CD + promised docs (2026-11-15)

**Status**: Done.

**Done**
- CI (`.github/workflows/ci.yml`): added the `frontend` job (node 20,
  `npm ci`, vitest, `tsc && vite build` with npm cache keyed on
  `package-lock.json`). The backend job (ruff + mypy + pytest against a
  Postgres service) was already in place. **E2E is intentionally not in
  CI** - it needs a seeded database and browser download; the local run
  on dedicated ports (DECISIONS-025) is the verified path. A comment in
  the workflow records this decision.
- `docs/ARCHITECTURE.md`: the promised architecture document - the
  money rule (integer minor units, ISO 4217), the layered structure
  (routers/services/repositories/models), middleware stack, domain
  model summary, gateways + webhook auth model, frontend serving,
  worker, observability, testing posture, and deliberate non-goals.
- `docs/ER_DIAGRAM.md`: Mermaid `erDiagram` of all 16 tables with
  FK semantics (`RESTRICT` on financial documents, `CASCADE` on
  catalog children and line items), unique constraints
  (`uq_payments_gateway_reference` composite, content-hash idempotency,
  document numbering), and snapshot/audit notes.
- README updated: docs links no longer marked "(Phase 17)"; status line
  now "Stage B phases 12-17 done".

**Verification**
- Every claim in the new docs was checked against the source models
  before commit; corrections made where the first draft drifted:
  quotes also have a `declined` status; discount durations are
  `once | forever` (no `repeating`, no `duration_months` column);
  discounts carry `code` (unique), optional `currency` (required for
  fixed), `max_redemptions/times_redeemed/expires_at/is_active`;
  quote snapshots include `unit_amount_minor/subtotal_minor/
  discount_minor/tax_minor` and `quantity`; invoice
  `period_start/period_end/due_date` are timestamps (not dates);
  products use `is_archived` (not `is_active`); subscriptions carry
  `canceled_reason`.
- Backend suite re-run: **179/179** (no code changes this phase).
- No new backend/frontend code, so no container rebuild was needed.

**Next**: Stage B Phase 18 - security hardening review + fixes.

**Known issues / notes**
- Docs-only phase; no DECISIONS entry (nothing was decided - the
  documents describe existing, already-decided behavior).
- CI has never run yet (no remote configured); the workflow follows
  the exact commands verified locally (`npm run test`, `npm run build`,
  `uv run pytest`), so first push will exercise it as-is.

---

## Stage B Phase 18 - security hardening review + fixes (2026-11-15)

**Status**: Done.

**Done**
- Full security review of the backend surface (cookie/JWT/session,
  password + reset tokens, webhook auth, RBAC, error handlers, CORS,
  rate limits) - the audit found the design already sound in most
  places: httponly/lax cookies with `secure` forced in production,
  JWTs decoded with a pinned algorithm and type/exp checks, Argon2id
  with a timing-safe login (dummy-hash burn), HMAC-SHA256 webhook
  signatures over the raw body with `hmac.compare_digest` for both the
  mock and Razorpay gateways, single-use SHA-256-hashed reset tokens
  invalidated before re-issue, a generic forgot-password response,
  no exception detail in 5xx bodies, systematic `require_roles` RBAC,
  and an explicit CORS method/header allowlist.
- **Fix 1 - register rate limit**: `POST /auth/register` was the only
  auth endpoint without a limiter, and each call does an Argon2 hash
  plus a DB insert. Now 5 accounts per IP per hour
  (`REGISTER_RATE_LIMIT`/`REGISTER_RATE_WINDOW_SECONDS`, `.env.example`
  updated) + test `test_register_rate_limited`.
- **Fix 2 - trusted proxy headers**: uvicorn now runs with
  `--proxy-headers --forwarded-allow-ips="*"` (backend Dockerfile CMD +
  compose backend command). Without it, every request behind the compose
  nginx tier shared the proxy IP, making all per-IP rate limits global.
  Trade-off (header spoofing if the backend is exposed directly)
  recorded in DECISIONS-031.
- **Dependency audits** (measured, not assumed): the locked backend
  requirements (43 pinned packages) were checked against the OSV.dev
  batch API - the same database pip-audit queries; pip-audit itself
  cannot run on this host (it builds `cffi` from sdist and there is no
  MSVC toolchain). `npm audit --omit=dev` found 2 moderate advisories in
  `react-router-dom` 6.28 (open redirect via backslash in
  `<Link>`/`useNavigate`, constructor injection in SSR error
  deserialization); fixed by upgrading to 7.18.5.

**Verification**
- Backend: **180 passed / 0 failed / 0 skipped** with the dev database
  up (179 previous + the new register rate-limit test); ruff and mypy
  clean (66 files).
- Frontend after the react-router 7 upgrade: vitest **12/12**,
  `tsc && vite build` clean, `npm audit --omit=dev` = **0
  vulnerabilities**, Playwright E2E **11/11** against the real stack.

**Next**: Stage B Phase 19 - `docs/SCOPE_AND_LIMITATIONS.md` + Stage B
report; then push once a GitHub repo URL is provided.

**Known issues / notes**
- Logout is cookie-deletion only: the JWT itself cannot be revoked
  server-side in this design (no session table); window = 24h token
  TTL. Documented for the Phase 19 scope document.
- Redis rate-limiter checks fail open when Redis is unreachable
  (documented in `.env.example`, DECISIONS-023) - availability was
  chosen over blocking auth traffic.
- The demo stack still publishes backend port 8000 for developer
  inspection, so `--forwarded-allow-ips="*"` is accepted there; a
  hardened deployment would stop publishing it and scope the trust
  list to the proxy IP.

---

## Stage B Phase 19 - scope & limitations doc + Stage B report (2026-11-15)

**Status**: Done. Stage B complete.

**Done**
- `docs/SCOPE_AND_LIMITATIONS.md`: explicit non-goals (no real money
  movement, no gateway-side refunds, no MT940/CAMT, ML is scaffolding
  not a feature, no SSO/2FA/GDPR tooling, no FX) and real accepted
  limitations (JWT logout is unrevocable, rate limiting fails open,
  per-process metrics, single APScheduler worker, no backups/DR,
  demo secrets, synthetic seed data, E2E not in CI, no tracing,
  point-in-time dependency audit, CI never executed - no remote).
- `docs/STAGE_B_REPORT.md`: phase-by-phase table (12-19) with
  decisions, measured gates, and an explicit "what done does not mean"
  section pointing at the limitations doc.
- README status line: "Stage B complete (phases 12-19)".

**Verification**
- Docs-only phase; no code changes, so no gate re-run was needed. All
  numbers quoted in the two documents are the measured Phase 18 close
  values (pytest 180/180, ruff/mypy clean, vitest 12/12, build clean,
  E2E 11/11, OSV + npm audits clean).

**Next**: Stage B is complete. Pending from earlier: push to GitHub
once a repository URL is provided (`git remote add origin <URL>; git
push -u origin main`) - which will also run CI for the first time.

**Known issues / notes**
- Nothing newly decided; both documents describe existing behavior,
  so no DECISIONS entry (consistent with the Phase 17 approach).

---




---

## Stage C Phase 20 - session revocation: logout kills JWTs, password reset kills all sessions (2026-11-15)

**Status**: Done. Stage C opened.

**Done**
- Access tokens carry a `jti` claim; `app/core/session_revocation.py` adds
  `RedisRevocationStore` (when `REDIS_URL` is set; keys `bl:rev:jti:*` /
  `bl:rev:user:*`, bounded TTLs) and `InProcessRevocationStore` fallback,
  both fail-open on store outage (DECISIONS-032, mirrors DECISIONS-023).
- `POST /auth/logout` now revokes the token server-side (TTL = remaining
  life), not just clearing the cookie.
- `AuthService.reset_password` sets a per-user `iat` cutoff: every session
  issued before a password reset dies immediately.
- `get_current_user` checks revocation before any DB lookup; tokens without
  `jti` (pre-rollout) still authenticate so deploy forces no global logout.
- `.env.example` rate-limit section documents the revocation role of Redis;
  `docs/SCOPE_AND_LIMITATIONS.md` limitation rewritten (was: "logout cannot
  revoke").
- New tests: 6 unit (fakeredis + injectable clock, broken-client fail-open,
  TTL bounds, in-process parity) + 4 integration (logout replay 401, reset
  kills old session, fail-open integration, legacy-token compatibility).

**Verification**
- pytest **190 passed / 0 failed / 0 skipped** with the dev database up
  (180 previous + 10 new); ruff clean; mypy clean (67 files).

**Next**: Stage C Phase 21 - Stripe gateway adapter (Payment Links +
Stripe-Signature webhook verification alongside Razorpay).

**Known issues / notes**
- Without `REDIS_URL`, revocation is per-process best effort (restarts clear
  it) - honest limitation, documented; the compose stack always sets
  `REDIS_URL`, so the demo stack gets durable revocation.
- Revocation checks fail open during a store outage (DECISIONS-032): logout
  returns 204 but may not revoke. Logged loudly; accepted as the same
  availability trade-off as the rate limiter.

---

## Stage C Phase 21 - Stripe adapter: real Payment Links + signed webhooks (2026-11-15)

**Status**: Done.

**Done**
- `StripeGateway` implemented in `app/services/gateways.py`: creates a
  Stripe Payment Link (form-encoded, integer minor units, invoice
  metadata), returns `{id, url}`; injectable `httpx.Client` for tests;
  honest `ValidationError` when unconfigured, `GatewayError` (502) on
  API errors/unreachable - same contract as the Razorpay adapter.
- Stripe webhook auth: `verify_stripe_signature` (HMAC-SHA256 over
  `<t>.<body>`, all `v1` digests compared, 300s timestamp tolerance) +
  `parse_stripe_webhook` (`checkout.session.completed`/`expired`; ref =
  `payment_link`, no guessing). New `STRIPE_WEBHOOK_SECRET` setting;
  `POST /webhooks/stripe` routed in `app/api/webhooks.py`.
- `.env.example`: `STRIPE_SECRET_KEY` comment updated, `STRIPE_WEBHOOK_SECRET`
  added. `set_stripe_gateway` test hook mirrors `set_razorpay_gateway`.
- New tests: `test_gateways_stripe.py` (19 unit: request bytes, auth
  header, config/API/unreachable errors, signature accept/tamper/stale/
  malformed/missing-secret, event normalization incl. unpaid and
  missing-ref rejection) and `test_webhook_stripe_flow.py` (2
  integration: full checkout->signed webhook->paid + replay idempotency +
  bad-signature 400; expired-session failure path).
- Replaced the honest-stub test with `test_stripe_gateway_requires_
  configuration` (empty-key behavior is now "not configured").

**Verification**
- pytest **211 passed / 0 failed / 0 skipped** (190 previous + 21 new);
  ruff clean; mypy clean (67 files).

**Next**: Stage C Phase 22 - automated Postgres backups (scheduled
pg_dump service) + restore runbook + executed restore drill.

**Known issues / notes**
- No live Stripe keys were exercised (none available on this host);
  adapter correctness is pinned by MockTransport byte-level tests and
  real-HMAC integration tests. Live-key exercise remains open in
  `docs/SCOPE_AND_LIMITATIONS.md` alongside Razorpay.

---

## Stage C Phase 22 - backups: scheduled pg_dump service + restore runbook + executed drill (2026-11-15)

**Status**: Done.

**Done**
- Compose service `backup` (profile `backups`, image postgres:16-alpine):
  interval loop `pg_dump -Fc` into the new `pgbackups` volume, sha256
  manifest per dump, retention (default 14), `BACKUP_ONESHOT=1` for
  externally-driven schedules.
- `infra/backup/restore.sh`: checksum verification (refuses on mismatch),
  target-db creation, refusal to restore over the live database,
  `--replace` for throwaway targets.
- `infra/backup/drill.sh`: repeatable drill (dump -> verified restore ->
  row-count comparison -> drop, exit 0 = pass).
- `docs/BACKUPS.md` runbook: start/one-shot commands, incident restore
  steps with a deliberate manual promotion step, measured drill values,
  limitations (logical dumps, single host, demo credentials).
- `docs/SCOPE_AND_LIMITATIONS.md` backup bullet rewritten to the new
  state (scheduled dumps + verified restore; no PITR/off-site/failover).

**Verification (measured)**
- Drill executed against the seeded demo database: dump **7.3 MB**,
  checksum OK, `pg_restore` clean, row counts matched exactly (users
  **2084**, products **63**, plans **71**, prices **80**, subscriptions
  **2102**, invoices **29434**, payments **22967**), drill db dropped.
  `docker compose --profile backups run --rm backup sh /scripts/drill.sh`
  exits 0.
- No app code changed (infra/docs phase), so the pytest/ruff/mypy gates
  were not re-run; last measured values stand (pytest 211/211).

**Next**: Stage C Phase 23 - monitoring wiring: Prometheus (compose
profile) scraping the existing RBAC-guarded metrics endpoint + Grafana
provisioning + runbook queries.

**Known issues / notes**
- No WAL/PITR, no off-site automation, no failover - documented in
  BACKUPS.md and the scope doc (DECISIONS-034).
- The drill database is dropped at the end; promotion of a restored copy
  is intentionally manual.

---

## Stage C Phase 23 - monitoring: Prometheus + Grafana wired to the metrics endpoint (2026-11-15)

**Status**: Done.

**Done**
- `/api/v1/metrics` now accepts `Authorization: Bearer
  <METRICS_SCRAPE_TOKEN>` (constant-time compare, empty = disabled) in
  addition to the staff/admin session cookie (`get_metrics_actor` in
  `app/api/deps.py`); cookie behavior unchanged. New
  `METRICS_SCRAPE_TOKEN` setting + `.env.example` entry.
- Compose profile `monitoring`: `prometheus` (scrapes backend:8000 with
  the token, `infra/monitoring/prometheus.yml`) and `grafana`
  (auto-provisioned datasource + `Brightloop Billing` dashboard with four
  panels: request rate by status class, p95 latency per route, 5xx rate,
  slowest route - only series that exist).
- Demo stack sets a matching demo token with an explicit change-me
  comment. `docs/OPERATIONS.md`: metrics section rewritten (two
  authenticators, monitoring stack commands, useful queries); backup
  section replaced with a pointer to `docs/BACKUPS.md`; the "known
  operational limits" list updated (backups exist, alerting still not
  bundled). Scope doc metrics bullet updated.

**Verification (measured)**
- pytest **215 passed / 0 failed / 0 skipped** (211 + 4 new bearer-token
  tests: accepted, wrong token 401, customer cookie 403, unset token
  401); ruff clean; mypy clean (67 files).
- Live stack: `--profile monitoring up -d --build prometheus` ->
  `up{job="brightloop-backend"}` = **1** with `bl_requests_total` series
  present in Prometheus; Grafana `/api/health` 200 (v13.3.1), datasource
  `prometheus` health OK, dashboard `brightloop-billing` HTTP 200.

**Next**: Stage C Phase 24 - hardened production compose (no published
backend port, TLS edge, secrets hygiene) + verification against it.

**Known issues / notes**
- No alert rules shipped (environment-specific; documented as remaining
  gap).
- Demo Grafana credentials admin/admin and demo scrape token are
  explicitly change-me values for the demo profile only.
---

## Stage C Phase 24 - hardened production deployment: standalone compose, TLS edge, verified smoke test (2026-11-15)

**Status**: Done.

**Done**
- `infra/docker-compose.prod.yml` (standalone, DECISIONS-036): TLS
  terminating nginx edge on :443 as the only ingress; backend, worker,
  frontend, db, redis all on a private 172.28.0.0/24 network with
  explicit IPs, backend/db having NO published host ports;
  `APP_ENV=production`; required secrets from `infra/.env`
  (`prod.env.example` template; `${VAR:?}` fails `up` loudly); no
  synthetic seed; `restart: unless-stopped`.
- `infra/nginx-edge/default.conf`: TLS 1.2/1.3, HSTS/nosniff/DENY,
  X-Forwarded-For set at the edge; backend trusts it only from the
  edge's static IP (172.28.0.5).
- `app/scripts/create_admin.py`: production bootstrap admin (env-driven,
  idempotent, validates email with the API's EmailStr rule + password
  policy). The EmailStr validation exists because a `.test`-TLD account
  was created and could not log in - real bug found and fixed with a
  regression test.
- `infra/gen-dev-certs.sh` (dev-only self-signed certs),
  `infra/prod.env.example`, `.gitignore` covers `infra/certs/`.
- `docs/DEPLOYMENT.md`: runbook + measured smoke checklist.
- DECISIONS-037: latent compose folded-scalar bug found and fixed in both
  compose files - the demo stack's uvicorn had silently lost
  `--proxy-headers --forwarded-allow-ips` (DECISIONS-031 never actually
  took effect in compose); commands flattened and verified via
  `docker compose config`.

**Verification (measured)**
- pytest **219 passed / 0 failed / 0 skipped** (215 + 4: bootstrap-script
  tests incl. reserved-TLD regression); ruff clean; mypy clean (68 files).
- Production stack smoke test: health via TLS edge **200**; direct
  backend :8000 and db :5432 from host **refused**; login Set-Cookie
  **`HttpOnly; SameSite=lax; Secure`** (production guard); register rate
  limit **429** on the 6th attempt across 6 different spoofed
  `X-Forwarded-For` values (real client IP keyed); bootstrap admin
  created and logged in via HTTPS.
- Demo stack recreated with the fixed command
  (`docker compose up -d backend`).

**Next**: Stage C Phase 25 (close-out): Stage C report + scope-doc
refresh + full gate re-run (pytest, ruff, mypy, vitest, build, E2E incl.
the through-the-proxy rate-limit case if feasible) + push.

**Known issues / notes**
- `infra/.env` holds real random secrets on this host only (gitignored;
  values never printed to logs).
- Single host, file-based secrets, manual cert rotation, no ACME, no
  failover - documented limitations in `docs/DEPLOYMENT.md`.
- E2E suite was not re-run in this phase (infra/docs + one script);
  scheduled for the Phase 25 close-out gate re-run.
---

## Stage C Phase 25 - close-out: full gate re-run + Stage C report (2026-11-16)

**Status**: Done. Stage C complete.

**Done**
- Full gate re-run, all green on this host:
  pytest **219/219** (0 skipped, real Postgres), ruff clean, mypy clean
  (68 files), vitest **12/12**, `tsc && vite build` clean, Playwright
  E2E **11/11** vs the real stack (33.5s; first E2E run since Phase 18 -
  backend changed materially since: revocation, Stripe webhooks,
  metrics auth).
- `docs/STAGE_C_REPORT.md`: per-phase deliverables + measured results,
  final gate table, test-count trajectory (180 -> 219), and the honest
  list of what Stage C did NOT close (CI-green observation, live gateway
  keys, alerting, dunning ladder, GDPR tooling, off-site backups,
  secrets manager, through-the-proxy E2E case).
- `docs/SCOPE_AND_LIMITATIONS.md` rate-limit bullet refreshed: demo
  trust `"*"` vs prod trust scoped to the edge IP, DECISIONS-037 bug
  noted, through-the-proxy E2E case listed as follow-up.

**Verification**
- All six gates green (numbers above); E2E output "11 passed".

**Next**: Stage D opens - next build phase per user direction:
alerting (recommended) and/or dunning ladder; also pending: CI Actions
observation by the user, live gateway keys.

**Known issues / notes**
- Dev DB had to be restarted after a host reboot (demo stack has no
  restart policies); no gate impact.
- Docker engine restart killed the monitoring/backup profiles; they are
  opt-in and can be re-raised with `--profile` flags.
---

## Stage D Phase 26 - alerting: domain metrics, DB gauges, 8 alert rules, Alertmanager (no-op routing) (2026-11-16)

**Status**: Done.

**Done**
- Domain counters via `increment_counter` (`app/core/metrics.py`):
  payments (applied/failed/replay/recorded), refunds, webhook outcomes
  incl. `rejected` (counted at the webhook route for any
  signature/parse/reference failure), email sends (sent/failed). Wired in
  `PaymentService`, `app/api/webhooks.py`, `app/services/email.py`.
- DB-derived gauges at scrape time in `/metrics`
  (`bl_db_invoices_open`, `bl_db_invoices_past_due`,
  `bl_db_subscriptions_past_due`) - the billing worker has no HTTP
  listener, so billing-state alerting reads the database, not worker
  memory (documented in OPERATIONS.md).
- `infra/monitoring/alerts.yml`: 8 rules (backend down, sustained 5xx,
  p95 latency, payment failures, webhook-rejection bursts, email
  failures, past-due backlog/growth); thresholds marked "demo default".
- Alertmanager service (monitoring profile) with an explicitly no-op
  default receiver; delivery left as a documented manual step
  (`alertmanager.yml`). Grafana dashboard gained an "Active alerts" panel
  (`ALERTS{alertstate="firing"}`).
- **Two real bugs found during live verification and fixed**:
  (1) validation errors embedding raw request bytes made the error
  handler 500 on requests without Content-Type (now 422, `_jsonable`
  repr-fallback, 2 regression tests); (2) a missing trailing newline in
  the counter exposition broke Prometheus parsing (`up == 0`) - caught by
  the new BackendDown alert itself; fixed + regression-tested.

**Verification (measured)**
- pytest **227 passed / 0 failed / 0 skipped** (219 + 8 new: 6 counter/
  gauge tests + 2 error-format regressions); ruff clean; mypy clean.
- Live: 8 rules loaded; bad webhook -> `bl_webhooks_total{...rejected}`
  visible in Prometheus; `bl_db_invoices_past_due` = 7103 (real data);
  `up` = 1; Alertmanager healthy; Grafana datasource 200; `ALERTS` shows
  PastDueGrowth firing + PastDueBacklog pending on real seeded data;
  content-type-less login now returns 422 (was 500).

**Next**: Stage D Phase 27 - dunning ladder: automated retry +
notification sequence for failed/overdue renewals (needs schema, worker
job, service, tests).

**Known issues / notes**
- Alert delivery is genuinely not wired: no-op receiver by design; the
  runbook documents how to attach a real webhook/email receiver.
- Alert thresholds are demo defaults pending real-traffic calibration.
---

## Stage D Phase 27 - dunning ladder: scheduled reminders, final notice, automatic suspension (2026-11-16)

**Status**: Done.

**Done**
- `app/models/dunning.py` + migration `0011_dunning`: `DunningAttempt`
  rows keyed uniquely by `(invoice_id, attempt_number)`; applied to the
  dev DB (and re-verified after the constraint redesign via
  downgrade/upgrade).
- `app/services/dunning.py`: `run_dunning_ladder` (schedule parsing,
  step-kind assignment, email bodies, suspension via the state
  machine), wired into the worker's `run_once` after
  `run_billing_cycle` in the same transaction.
- Admin API: `POST /admin/dunning/run` (admin-only) +
  `GET /admin/dunning/attempts` (audit trail, newest first,
  filterable by invoice).
- `DUNNING_SCHEDULE_DAYS=0,3,7,10` in config + `.env.example`;
  `bl_dunning_total{kind,result}` domain counter for Phase 26 alerting.
- Docs: OPERATIONS.md dunning runbook section;
  SCOPE_AND_LIMITATIONS.md honest note (reminder-based, not
  gateway-retry-based).

**Verification (measured)**
- pytest **233 passed / 0 failed** (227 + 6 new in
  `tests/test_dunning.py`: schedule parsing incl. invalid inputs, full
  ladder -> suspension with exactly 4 attempts, progressive stepping +
  idempotent re-run, payment mid-ladder stops collection, broken
  sender flags `email_sent=false`, API run/list); ruff clean; mypy
  clean (71 files).
- Design bug caught by the DB: the initial `(invoice_id, kind)` unique
  constraint collides because the schedule legitimately repeats
  `reminder`; redesigned to `(invoice_id, attempt_number)` (model +
  migration + skip-check) with the failing test as the regression.
- API attempt ordering made deterministic
  (`created_at desc, attempt_number desc`) after a same-timestamp tie
  produced nondeterministic order.

**Next**: Stage D Phase 28 - GDPR/data tooling: per-customer data
export and erasure endpoints + retention story.

**Known issues / notes**
- Ladder is reminder-based only: no stored payment methods, so no
  automatic card re-tries (gateway-side subscriptions would be needed).
- Suspension expires the subscription (no dedicated state); staff
  handle reactivation after payment.
---

## Stage D Phase 28 - GDPR data tooling: export, anonymizing erasure, retention (2026-11-16)

**Status**: Done.

**Done**
- `app/services/gdpr.py` + `app/api/gdpr.py`: `GET /me/export` (JSON
  attachment of the subject's full personal-data inventory),
  `POST /me/erasure` (self-service), and admin variants
  `GET/POST /admin/users/{id}/export|erasure`; RBAC enforced
  server-side (self or admin).
- Erasure = anonymization by design (DECISIONS-040): email replaced
  with `deleted+<id>@erased.example.com`, name blanked, password made
  unusable, account deactivated, reset tokens deleted, **all sessions
  revoked server-side**; financial records retained (tax duty) and
  still balancing.
- `app/services/retention.py` + config `RETENTION_RESET_TOKEN_DAYS=30`
  (+ `.env.example`): used/expired reset tokens purged in every worker
  tick; financial tables never auto-deleted.
- Docs: OPERATIONS.md data-protection section; SCOPE_AND_LIMITATIONS
  updated (API-only, no consent ledger, no UI - stated openly).

**Verification (measured)**
- pytest **241 passed / 0 failed / 0 skipped** (7 new GDPR tests);
  ruff clean; mypy clean (74 files).
- Integration bug caught and fixed: the anonymized placeholder first
  failed pydantic `EmailStr` on `GET /admin/users` (special-use TLDs
  rejected by email-validator); `erased.example.com` chosen and
  commented.
- **Record correction**: Phase 27's full-suite count was recorded as
  233; the true count was 234 (dot-count error, verified via
  collection). Current collected total: 241.

**Next**: Stage D Phase 29 - off-site backups (automated dump copy-out
with checksums) per the Stage C report's open-items list; then secrets
manager guidance; Stage D close-out report.

**Known issues / notes**
- Erasure/retention is API-only: no admin UI, no consent-tracking
  ledger yet.
- Logs/backups predating an erasure retain the original email until
  their own retention expires (inherent; documented).
---

## Stage D Phase 29 - off-site backups: automated checksum-verified copy-out (2026-11-16)

**Status**: Done.

**Done**
- `infra/backup/offsite.sh`: verify-then-copy-then-reverify pipeline
  with sha256 manifests on both sides, temp+rename copy, retention
  pruning, machine-readable `offsite.status`, non-zero exit on every
  failure mode (no dump / corrupt source / copy error / destination
  mismatch).
- Wired into `backup.sh` (runs after each successful dump when
  `OFFSITE_DIR` is set) and the compose `backup` service (env
  `OFFSITE_DIR=/offsite`, `OFFSITE_RETENTION_COUNT=14`, bind mount
  `./offsite-backups:/offsite`).
- `infra/offsite-backups/README.md` committed; dump files gitignored.
- Docs: BACKUPS.md off-site section (incl. the honest
  "same-host-second-location" default and how to make it truly
  remote); SCOPE_AND_LIMITATIONS updated.

**Verification (measured, drill on this host)**
- Clean cycle: dump 7.3 MB -> `OFFSITE_OK`; destination sha256
  independently recomputed on the host matched the manifest
  byte-for-byte.
- Failure path exercised: planted corrupt dump -> `OFFSITE_FAILED
  checksum_local`, exit 1, off-site dir stayed clean.
- Status file reset to a real success by a final clean one-shot run.

**Next**: Stage D Phase 30 - secrets manager guidance/config sweep
(infra/.env handling, prod secrets injection), then Stage D close-out
report + README status line.

**Known issues / notes**
- Shipped off-site target is a second location on the same host by
  design; genuinely remote destination remains a deployment step.
---

## Stage D Phase 30 - secrets handling: repo secrets scanner as CI job + rotation runbook (2026-11-16)

**Status**: Done.

**Done**
- `scripts/check_secrets.py`: secret-shaped content guard over all
  tracked files (private keys, token formats, non-placeholder secret
  vars; `.env`-shaped tracked files always fail). Explicit exemptions
  only for `*.example` templates and the documented demo credentials.
- CI: new first job `secrets-check` (`.github/workflows/ci.yml`) so a
  leaking push fails before anything else runs.
- OPERATIONS.md: secrets state (env files, fail-loud compose guards,
  scanner) + per-secret rotation runbook + honest upgrade path to a
  real secrets manager. SCOPE_AND_LIMITATIONS updated.

**Verification (measured)**
- Scanner: 195 tracked files scanned, clean, exit 0.
- Detection proven live: planted `JWT_SECRET` in a tracked file ->
  exit 1 naming file+variable; reverted; re-scan clean.
- False-positive tuning documented (15 initial hits eliminated by
  keyword-end anchoring, quote stripping, DEMO_VALUES allowlist).

**Next**: Stage D Phase 31 - Stage D close-out: full gate re-run
(pytest/ruff/mypy/vitest/build/E2E), STAGE_D_REPORT.md, README status
line, PROGRESS entry.

**Known issues / notes**
- No secrets manager integrated (stated, not faked); CI-green
  observation still pending on the user's Actions tab.
---

## Stage D Phase 31 - close-out: full gate re-run + Stage D report (2026-11-16)

**Status**: Done. Stage D complete.

**Done**
- Full gate re-run, all green on this host: pytest **241/241**
  (0 skipped, real Postgres), ruff clean, mypy clean (74 files),
  vitest **12/12**, `tsc && vite build` clean, Playwright E2E
  **11/11** vs the real stack (26.3s).
- `docs/STAGE_D_REPORT.md`: per-phase deliverables + measured results,
  final gate table, test-count trajectory (219 -> 241), the four real
  bugs Stage D found and fixed, and the honest list of what remains
  open (CI-green observation, live gateway keys, no-op alert routing
  by design, same-host off-site default, no secrets manager,
  reminder-based dunning, API-only GDPR tooling).
- README status line updated: Stage D complete.

**Verification**
- All six gates green (numbers above); E2E output "11 passed".

**Next**: Stage E candidates from the open-items list - CI Actions
observation by the user (blocking nothing locally but unverified
remotely), live gateway keys, real off-site destination, alert
delivery receiver, secrets manager. Also worth considering: frontend
admin UI for GDPR flows + alert receiver integration once a real
destination exists.

**Known issues / notes**
- Phase 27 count corrected (233 -> 234) in DECISIONS-040; current
  total 241 verified by collection.
---

## Stage E Phase 32 - admin UI for GDPR export & erasure (2026-11-16)

**Status**: Done.

**Done**
- New admin-only `/admin/users` page (`AdminUsers.tsx`): user table,
  per-row "Export data" (JSON download via new `api.downloadText`
  client method) and "Erase…" with typed confirmation (button disabled
  until the exact email is typed); success note shows the anonymized
  identity; admin/inactive rows get no Erase button.
- Route + nav wired (admin-only, matching the backend's
  `require_roles(UserRole.admin)`).
- Backend: `GET /admin/users?q=` substring filter (email/full-name) -
  added because the E2E run exposed that a seeded DB pushes new users
  past the first 100 rows. +1 backend test.
- Vitest: +2 tests for `downloadText` (filename parsing, error
  envelope).

**Verification (measured)**
- pytest **242/242**; ruff clean; mypy clean (74 files); vitest
  **14/14**; build clean; Playwright E2E **13/13** (2 new GDPR specs:
  export download verified byte-level via parsed JSON; erasure flow
  incl. disabled-until-exact confirmation, anonymized identity shown,
  row removed, login now refused). Secrets check clean (197 files).

**Next**: Stage E Phase 33 - E2E case covering rate limiting through
the demo proxy (DECISIONS-037 follow-up from the scope doc).

**Known issues / notes**
- Self-service export/erasure remains API-only for customers (no
  customer-portal UI yet) - stated in the scope doc.
---

## Stage E Phase 33 - rate-limit E2E through the demo proxy (2026-11-16)

**Status**: Done.

**Done**
- `e2e/rate-limit.spec.ts`: two limit-agnostic tests driving the Vite
  /api proxy - (1) bucket exhaustion ends in a single 429 carrying the
  full `rate_limited` envelope (`retry_after_seconds`) through the
  proxy; (2) from the browser UI, a hot bucket shows the limiter
  message and refuses even the correct password.
- docs/E2E.md: documents the raised E2E limits and why the spec is
  limit-agnostic.

**Verification (measured)**
- Full E2E suite **15/15** (37.9s), including the 2 new tests; unique
  per-test emails keep other specs unaffected (proven by the full run).

**Next**: Stage E Phase 34 candidates (open-items list): customer-facing
self-service data export/erasure in the portal; coverage reporting;
consent ledger. Then a Stage E close-out report. User-gated items
remain: CI Actions observation, live gateway keys, real deployment.

**Known issues / notes**
- The first draft assumed the default limit (5) and failed against the
  E2E-configured 50 - fixed by exhausting dynamically (DECISIONS-044).
---

## Stage E Phase 34 - customer self-service data controls (2026-11-16)

**Status**: Done.

**Done**
- New customer-only `/app/data` page (`CustomerData.tsx`): "Download my
  data" (JSON export download) and "Erase my account…" with the same
  strict typed-confirmation contract as the admin page; on success the
  session is revoked server-side and the portal logs out to /login.
- Route + customer nav wired (`RequireRole roles={["customer"]}`);
  staff/admin never see it (they use the admin Users page).
- gdprApi gained `exportMyData` / `eraseMyData`.

**Verification (measured)**
- Playwright E2E **16/16** (40.9s) - new spec covers UI registration,
  export download parsed and verified to contain the subject's email,
  typed confirmation (disabled until exact match), erasure redirect,
  and post-erasure login refusal. Build clean; vitest 14/14. No
  backend changes.

**Next**: Stage E Phase 35 candidates: pytest coverage reporting;
consent-tracking ledger. Then Stage E close-out report. User-gated:
CI Actions observation, live gateway keys, real deployment.

**Known issues / notes**
- None open for this phase; the consent ledger remains the last open
  compliance item.
---

## Stage E Phase 35 - coverage reporting with an enforced gate (2026-11-16)

**Status**: Done.

**Done**
- pytest-cov in dev deps; coverage config in pyproject (source `app`,
  scripts/worker omitted with reasons).
- Measured baseline: **94%** (3430 statements, 218 missed); lowest
  services listed in DECISIONS-046 (catalog 81%, subscription 85%,
  middleware 85%).
- CI test step now runs pytest with `--cov`; `fail_under = 92`
  (2 points under measured, reason documented).

**Verification (measured)**
- Full suite with coverage: **242 passed**, TOTAL 94% -> gate passes.
- Negative proof: subset run reports 65% -> "FAIL Required test
  coverage of 92.0% not reached" (gate bites).

**Next**: Stage E Phase 36 candidates: consent-tracking ledger; then
Stage E close-out report. User-gated: CI Actions observation, live
gateway keys, real deployment.

**Known issues / notes**
- 218 missed lines are mostly fault-injection branches (Redis down,
  SMTP timeouts); noted in scope doc as honest gaps, not fake-covered.
---

## Stage E Phase 36 - consent-tracking ledger (2026-11-16)

**Status**: Done. Closes the last open compliance item.

**Done**
- `app/models/consents.py` + migration `0012_consents` (applied;
  round-trip verified): append-only consent events, `ConsentType`
  (`terms`, `marketing_email`), source-tagged.
- `app/services/consents.py` (append / newest-per-type / full history)
  + `app/api/consents.py` (`GET/POST /me/consents`, admin history
  endpoint), router registered.
- Registration appends a `terms` consent (source "registration").
- GDPR export gained a `consents` section (full history); consent rows
  survive erasure by design (Art. 7(1) proof duty) - tested.
- **Latent bug fixed**: `DunningAttempt.kind` was a raw String column;
  loaded rows crashed the GDPR dunning export on `.value` for any
  customer with attempts. Converted to the codebase's
  `Enum(native_enum=False)` pattern (no migration needed - stored data
  unchanged) with a planted-attempt regression test.

**Verification (measured)**
- pytest **248/248** (6 new consent tests + 1 dunning-export
  regression); ruff clean; mypy clean (78 files); secrets check clean
  (201 files); migration downgrade/upgrade round-trip verified.

**Next**: Stage E Phase 37 - close-out: full gate re-run
(backend + frontend + coverage + E2E), STAGE_E_REPORT.md, README
status line, PROGRESS entry.

**Known issues / notes**
- Consent types are product-level constants (no self-serve type
  creation); marketing withdrawal does not yet feed an email-suppression
  workflow (no bulk email feature exists to suppress).
---

## Stage E Phase 37 - close-out: full gate re-run + Stage E report (2026-11-16)

**Status**: Done. Stage E complete.

**Done**
- Full gate re-run, all green on this host: pytest **248/248** with
  coverage **93.73%** (gate >=92 passed), ruff clean, mypy clean
  (78 files), vitest **14/14**, `tsc && vite build` clean, Playwright
  E2E **16/16** (41.3s), secrets scanner clean (207 files).
- `docs/STAGE_E_REPORT.md`: per-phase table, gate table, trajectory
  (241 -> 248), the bugs found and fixed, honest open-items list.
- README status line: Stage E complete. SCOPE_AND_LIMITATIONS updated
  (GDPR/consent section now reflects shipped UIs + ledger).

**Verification**
- All gates green (numbers above).

**Next**: the remaining open items are all user-gated: CI Actions
observation (please check the GitHub Actions tab and report), a real
deployment host, live gateway keys, an alert destination, and the
secrets-manager decision. No further autonomous code phases are
identified - the codebase is at the honest edge of what can be built
and verified without external resources.

**Known issues / notes**
- Stage E closed 5 of the 8 scope-doc gaps; the remaining ones require
  user-provided resources rather than code.
---

## CI verification - operator observed all runs green (2026-11-16)

**Status**: Done. Closes the longest-standing open item.

**Observation (reported by the operator, GitHub Actions tab)**
- **15 / 15 workflow runs green** on `main`, including every Stage D
  and Stage E push. The newest run (CI #15, commit `1c3eb17`, the
  Stage E close-out) completed in **3m 0s**.
- Both jobs added late in the project were exercised remotely for the
  first time and passed: the `secrets-check` guard (first job since
  Stage D Phase 30) and the backend coverage gate (`pytest --cov`,
  fail-under 92, since Stage E Phase 35).
- Runtime consistent across runs (~3m): secrets-check + backend
  (uv sync, ruff, mypy, pytest+coverage against the service Postgres)
  + frontend (npm ci, vitest, build).

**Significance**: until now all gates were verified only on the dev
host; the remote CI result was never observed. With this observation,
every quality gate in the project is verified both locally (measured
numbers in the stage reports) and remotely (green CI). Remaining open
items are the deployment host, live gateway keys, alert destination,
and the secrets-manager decision - all user-gated.

**Next**: unchanged - await deployment host / gateway keys / alert
webhook from the operator.

**Known issues / notes**
- None new. The next push (this docs commit) will trigger CI #16; the
  observation above covers runs up to CI #15.
---

## Stage E post-close-out Phase 38 - fix consent-history ordering nondeterminism caught by CI #16 (2026-11-16)

**Status**: Done.

**Incident (measured)**
- CI #16 (commit `805ac8c`) failed: `backend` job,
  `test_admin_can_read_full_history_and_export_contains_consents` -
  history returned `[True, False]` instead of newest-first
  `[False, True]`. `secrets-check` and `frontend` stayed green.
- Root cause: `created_at DESC, id DESC` ordering with a random-UUID
  tiebreak - nondeterministic when two events share a `created_at`
  (sub-millisecond inserts on the CI runner). Never reproduced locally
  in three full-suite runs.

**Fix**
- Migration `0012_consents` gained `seq bigint identity` (rebuilt on
  the dev DB via downgrade/upgrade); `consent_history` and
  `current_consents` now tiebreak on `seq`. Regression test plants two
  rows with an identical created_at and asserts newest-first.

**Verification (measured)**
- pytest **249/249** (248 + 1 tie regression); ruff clean; mypy clean
  (78 files); migration round-trip verified; regression test run
  repeatedly with stable results.
- CI #16 also corrected the record: the previous addendum celebrated
  15/15 green; CI #16 shows CI is load-bearing, not a formality. The
  addendum below is extended accordingly.

**Next**: await CI #17 on this fix (operator observation). Remaining
user-gated items unchanged: deployment host, gateway keys, alert
webhook, secrets-manager decision.
---

## CI #17 observed green (2026-11-16)

The operator confirmed CI #17 (commit `38a494d`, the Phase 38
consent-ordering fix) is **green** (2m 57s). The complete honest arc is
now in the record: 15 green runs -> CI #16 red, catching a real
nondeterminism three local full-suite runs never reproduced ->
Phase 38 fix -> CI #17 green. 17/18 runs green overall; the single red
run did exactly what CI exists to do.

The consent-ordering open item is fully closed. Remaining user-gated
items: deployment host (next), live gateway keys, alert webhook,
secrets-manager decision.
---

## Phase 39 - staging deployment on this PC (prod compose live) (2026-11-17)

**Status**: Done. The hardened production stack is running on the dev
host as a staging instance, ahead of the weekend Oracle Cloud Always
Free deployment.

**Done**
- Brought up `infra/docker-compose.prod.yml` (all 6 containers: db,
  redis, backend, worker, frontend, edge - backend/db with no host
  ports, TLS edge on :443).
- Reused the Stage C smoke-test secrets in `infra/.env` (gitignored;
  prod guards verified: no dev sentinels, APP_ENV=production set by
  compose) and the existing self-signed cert pair.
- Bootstrap admin already present (persistent volume from the smoke
  test); idempotent script confirmed "already exists".
- Ran the DEPLOYMENT.md smoke checklist (results below).

**Verification (measured, 2026-11-17)**
- Health via edge: 200 {"status":"ok","version":"0.1.0"}.
- Direct backend :8000 / db :5432 from host: connection refused.
- Login Set-Cookie: HttpOnly; SameSite=lax; Secure.
- Register limiter with a spoofed X-Forwarded-For: 201 x5 then 429 on
  the 6th attempt - the spoofed header was ignored, the real client IP
  keyed the limit (DECISIONS-036 behavior confirmed in the running
  stack, not just in tests).
- Honest note: the limiter check created 7 throwaway staging-check
  accounts in the staging DB (one debug attempt + six for the 429
  proof); they live in a non-production database.

**Next**: weekend - Oracle Cloud Always Free VM (A1 Flex ARM, Ubuntu),
ports 80/443 opened, then the same compose file on the VM with a
migration of this DB's data (or a fresh start) and, if a domain gets
pointed, a Let's Encrypt cert. Remaining user-gated items unchanged:
gateway keys, alert webhook, secrets-manager decision.

**Known issues / notes**
- This instance is reachable at https://localhost from this PC only;
  the self-signed cert triggers a browser warning (expected until a
  real cert exists).
---

## Phase 40 - monitoring + backups wired into the production stack; restore drill executed (2026-11-17)

**Status**: Done.

**Gap found and fixed**: `docker-compose.prod.yml` had NO monitoring or
backup services - the profiles existed only in the demo compose, while
DEPLOYMENT.md claimed "the same profiles work with -f
docker-compose.prod.yml" (it would have failed on a real deployment).
This phase adds them to the prod file, hardened:

- **backup** (profile `backups`): the Phase 29 script against the prod
  DB credentials (`POSTGRES_PASSWORD` from infra/.env), nightly +
  off-site copy-out, `restart: unless-stopped`.
- **prometheus / alertmanager / grafana** (profile `monitoring`):
  - Scrape token read from a mounted FILE
    (`monitoring/scrape-token`, gitignored, created on the host from
    infra/.env) - the committed `monitoring/prometheus.prod.yml`
    carries no secret (unlike the demo config, which embeds the demo
    token).
  - UIs publish on **127.0.0.1 only** (SSH-tunnel access on a remote
    host; no public dashboards).
  - Grafana admin password from `GRAFANA_ADMIN_PASSWORD`
    (prod.env.example updated).
- DEPLOYMENT.md now documents the exact enablement steps (the false
  claim corrected with the real procedure).

**Verification (measured, on the live prod staging stack)**
- Prometheus target `brightloop-backend`: **health=up** via the
  file-based bearer token; **8 alert rules** loaded across 2 groups.
- Grafana: `/api/health` 200; both provisioned dashboards listed
  (Brightloop, Brightloop Billing).
- Backup one-shot: dump written (52.0K), sha256 manifest, off-site
  copy checksum-verified.
- **Restore drill PASSED on the prod stack**: fresh dump restored into
  a throwaway `brightloop_drill` database, row counts compared live vs
  restored (users 11 = 11; all other core tables 0 = 0), drill DB
  dropped. DEPLOYMENT.md's "run the restore drill on any new
  deployment before it holds real data" requirement is now fulfilled
  for this deployment.
- Recurring nightly backup service started (`restart: unless-stopped`).

**Next**: weekend - Oracle Cloud Always Free VM + DNS/Let's Encrypt;
migrate or fresh-start this DB there. User-gated items unchanged:
gateway keys (real checkout), alert webhook (Alertmanager receiver),
secrets-manager decision.

**Known issues / notes**
- Monitoring UIs bound to loopback: on this PC open
  http://localhost:3000 (Grafana) / :9090 (Prometheus) directly.
- Alertmanager remains a deliberate no-op receiver until a webhook
  destination is provided.
---

## Phase 40 addendum - local browser trust for the staging TLS cert (2026-11-17)

**Status**: Done. The staging app now shows the browser padlock at
https://localhost (operator-confirmed).

**Done**: the self-signed cert from the smoke test always triggered the
interstitial warning. Replaced with a proper local chain: a "Brightloop
Local Dev CA" (in gitignored infra/certs/) signs a server cert with
SAN localhost/127.0.0.1/::1; the CA is installed into the Windows
per-user trusted-root store (mkcert-style local-dev practice, never
with production keys); edge reloaded. Procedure documented in
DEPLOYMENT.md ("Local browser trust for a self-signed cert") so the
weekend Oracle deployment - which will use a CA-issued/Let's Encrypt
cert instead - does not need it.

**Verification (measured)**
- openssl: leaf CN=localhost, SAN DNS:localhost, IP:127.0.0.1, IP:::1,
  issuer Brightloop Local Dev CA.
- curl through the REAL trust path (no -k, --ssl-no-revoke for the
  CA-less revocation case browsers soft-fail): 200.
- Operator confirmed the padlock after a full browser restart.

**Known issues / notes**
- The "Not secure" badge can stick to tabs that previously bypassed
  the warning; a full Chrome restart + fresh navigation clears it.
- Grafana/Prometheus/Alertmanager UIs remain plain HTTP on loopback -
  by design for local staging; HTTPS comes with the Oracle/domain
  edge or an SSH tunnel.
---

## Phase 41 - staging fully runnable: password-reset UI loop, Mailpit, load-test harness (2026-11-17)

**Status**: Done. Everything runnable on the PC without user-gated
resources is now shipped.

**Gaps found and closed this phase**
1. **No reset-password UI existed**: the backend emailed a link to
   `/reset-password` which 404ed in the SPA - the forgot-password flow
   was API-only end to end. New public pages: `/forgot-password`
   (request email; backend answers generically - no enumeration) and
   `/reset-password?token=...` (set new password). Login page gained
   "Forgot your password?".
2. **RESET_BASE_URL was never passed in the prod compose**: emailed
   links pointed at the dev server (:5173). Now wired
   (default https://localhost/reset-password on this PC).
3. **No email path in prod**: with SMTP unset every send failed
   silently by design. Added an optional `email` profile with
   Mailpit (loopback UI at 127.0.0.1:8025; backend-only SMTP :1025) -
   every platform email is caught locally, nothing leaves the machine.
4. **The worker had no SMTP env at all**: dunning notices would fail
   silently. Worker now carries the same mail configuration.
5. **infra/loadtest was an empty stub**: a real harness now exists
   (asyncio + httpx, read-only profile: health, catalog, admin
   analytics through the TLS edge; writes deliberately excluded so a
   load test cannot manufacture billing data).

**Verification (measured, 2026-11-17, on the live prod staging stack)**
- Full forgot-password loop through the real edge: forgot-password 200
  -> email present in Mailpit with link base
  https://localhost/reset-password -> reset 200 -> login with the
  password 200.
- Load test (20 workers, 60s): **10,158 requests, 168.7 req/s, 0
  errors (all 200s)**, latency p50 81ms / p95 342ms / p99 533ms / max
  998ms - through TLS + real DB reads.
- Frontend gates: `tsc && vite build` clean; vitest 14/14; Playwright
  E2E **17/17** (new spec: forgot-password generic response + no-token
  reset page state).
- Compose note: the E2E run first failed with DB connection timeouts -
  the demo-stack Postgres had not been restarted after the host
  reboot; brought back up and re-run green (recorded here honestly).

**Next**: weekend Oracle deployment per the new
`docs/DEPLOYMENT_ORACLE.md` (signup, VM, both firewall layers, 5 boot
commands, TLS with/without domain, optional data migration). Remaining
user-gated: gateway keys, alert webhook, secrets-manager decision.

**Known issues / notes**
- Mailpit is staging-only; a real deployment points SMTP_* at a real
  provider and leaves the email profile off.
- The demo-stack DB being down after host reboots is the documented
  restart procedure (docker compose up -d db minimum).
---

## Phase 42 - design-system refresh: dark mode, KPI dashboard, skeletons, toasts (2026-11-17)

**Status**: Done.

**Done**
- Token-first design system in styles.css (light + dark), Inter font,
  pre-paint theme bootstrap, topbar theme toggle.
- Semantic status colors shared by badges and bar charts; polished
  buttons/inputs/tables; tabular numerals for money.
- ui.tsx: Skeleton, EmptyState, ToastProvider/useToast, StatCard,
  BarList. Dashboard: 4 KPI cards + subscription-status bar chart
  (only real data - no invented time series).
- All 10 "Loading..." texts replaced with skeletons; customer empty
  states upgraded with E2E-exact sentences kept.
- lucide-react is the only new dependency.
- Staging frontend image rebuilt; the running stack serves the new UI.

**Verification (measured)**
- Build clean; vitest 14/14; E2E 17/17 unchanged specs (the refresh
  preserved all tested semantics); staging health 200 via the edge.

**Next**: remaining work is user-gated (weekend Oracle + DNS; gateway
keys; alert webhook) or optional product phases (Customer 360,
proration preview, self-service actions, outbox pattern for emails).

**Known issues / notes**
- Inter loads from Google Fonts CDN; self-host the woff2 files before
  any deployment that must not depend on third-party CDNs.
- Dark mode is user-preference only (no server-side setting).
---

## Phase 43 - self-hosted Inter font: zero runtime CDN dependency (2026-11-17)

**Status**: Done.

**Done**
- Inter moved from Google Fonts CDN to bundled @fontsource/inter
  (latin 400/500/600/700); three <link> tags removed from index.html.
- Font files are hashed build assets served from our own origin with
  immutable caching; font versions pinned in package-lock.json.

**Verification (measured)**
- Build clean, 4 woff2 files emitted into dist/assets.
- vitest 14/14; E2E 17/17 (57.9s).
- Staging frontend image rebuilt: served HTML has no fonts.googleapis
  reference; bundled CSS has 4 @font-face rules; woff2 fetch through
  the edge returns 200 (own origin).

**Next**: proration preview (backend-shared math), then self-service
plan actions; Oracle deployment remains the weekend user-gated item.

**Known issues / notes**
- Only latin subsets are bundled. Any future non-latin locale would
  need its subset added (one import line per subset).
---

## Phase 44 - plan changes with proration preview (2026-11-18)

**Status**: Done.

**Done**
- Plan change backend: `POST /subscriptions/{id}/plan-change/preview`
  and `POST /subscriptions/{id}/plan-change` (staff-only this phase).
- New `app/core/proration.py`: integer-only, half-up, bounded
  pro-rating by exact seconds.
- Billing engine refactor: `compute_amounts` + `write_invoice` are now
  the single money path for real invoices, proration invoices and
  previews (discount `once`-rule and tax included).
- Policy (DECISIONS-051): changes are immediate; only the positive
  difference is invoiced; unused time is never refunded and the
  forfeited amount is surfaced in the preview.
- Trialing swap = no charge; the first post-trial invoice is the new
  plan's full price (preview asserts this).
- Admin UI: Change plan panel with plan/qty pickers, Preview change
  (charge today + next invoice + forfeiture warning), Confirm change,
  toast confirmation; reuses StatCard/formatMoney styling.
- 12 new backend tests + 5 proration unit tests; new E2E test.

**Verification (measured)**
- pytest 261 passed, coverage 93.77%; ruff/mypy clean (79 files).
- vitest 14/14; E2E 18/18 (50.4s).
- Staging images rebuilt; both routes live (401 unauthenticated,
  404 for a bogus sibling route). No schema migration needed.

**Next**: Phase 45 - customer self-service plan actions on the portal
(reusing preview/commit with owner-scoped permissions), then
Customer 360/outbox before the weekend deployment.

**Known issues / notes**
- Policy is immediate-change with no credits/refunds; downgrades
  forfeit unused time (stated in the UI before confirming). Pending
  changes at renewal and credit balances are deliberately out of scope.
- Discount interplay: the proration charge uses the subscription's
  existing discount and tax rate; a `once` discount consumed by the
  immediate invoice is correctly not repeated on the next renewal.
---

## Phase 45 - customer self-service plan changes (2026-11-18)

**Status**: Done.

**Done**
- Customers can preview and apply plan/quantity changes on their own
  subscription from the portal (owners only; staff unchanged).
- Past-due customers are asked to pay open invoices first; previews stay
  readable. Paused/ended subscriptions cannot change plan.
- New `GET /catalog/plans?currency=` (authenticated, customer-safe):
  active plans, non-archived products, live prices only.
- `PlanChangePanel` extracted as a shared component used by the admin
  and customer pages (single implementation of the preview/confirm UX).
- Customer portal: "Change plan" action for active and trialing rows.
- Tests: 1 customer-safe catalog test + 2 customer permission tests
  replacing the old staff-only assertion; new E2E customer upgrade test.

**Verification (measured)**
- pytest 264 passed, coverage 93.78%; ruff/mypy clean (79 files).
- vitest 14/14; E2E 19/19 (48.6s).
- Staging backend/frontend rebuilt and serving; `/catalog/plans` is
  auth-gated (401), plan-change routes live, app 200.

**Next**: Customer 360 (read-only), outbox pattern for email delivery -
both before the weekend Oracle deployment.

**Known issues / notes**
- Self-service upgrades create an open invoice the customer pays through
  the existing checkout flow; with no gateway keys this is still the
  mock gateway on staging.
- Customers can change quantity too, which is prorated; that is
  deliberate but could be feature-flagged later if sales wants control.
---

## Phase 46 - Customer 360 (2026-11-18)

**Status**: Done.

**Done**
- `GET /admin/customers/{id}/overview` (admin-only) returning the
  customer account, subscriptions with product/plan names, newest 100
  invoices, payments and refunds, plus totals: paid, refunded, open
  balance (per currency), overdue invoice count, active subscription
  count.
- New `Customer360Service` composes committed rows only; totals are SQL
  aggregates so they stay exact even though the embedded lists are
  capped.
- Admin UI: "View 360" link on customer rows in Users, and a Customer
  360 page with stat cards, subscriptions/invoices/payments/refunds
  tables and a recent-activity list built from real timestamps.
- 4 backend tests (totals after payment + partial refund, open/overdue
  before payment, 404/400 cases, admin-only permissions) and 1 E2E
  test.

**Verification (measured)**
- pytest 268 passed, coverage 93.92%; ruff/mypy clean (81 files).
- vitest 14/14; E2E 20/20 (50.5s).
- Staging backend/frontend rebuilt; overview route live (401
  unauthenticated, 404 for a bogus sibling), app 200. No migration.

**Next**: Phase 47 - outbox pattern for reliable email delivery (last
pre-weekend work item), then the Oracle Cloud deployment.

**Known issues / notes**
- Lists are capped at the newest 100 rows per kind; the totals are not
  capped, so the page is accurate but the tables are "recent", not
  exhaustive.
- Customer 360 is admin-only by design; staff use the existing scoped
  billing screens.
- Multi-currency totals are shown per currency and never converted.
---

## Phase 47 - Transactional email outbox (2026-11-18)

**Status**: Done.

**Done**
- `outbox_emails` table + `OutboxEmail` model (pending/sending/sent/dead),
  migration `0013_outbox_emails`, which also renames
  `dunning_attempts.email_sent` to `email_queued`.
- `app/services/outbox.py`: `enqueue_email` (same transaction, ids recorded
  on the session), `drain_outbox` (claim with skip-locked, per-row commit,
  exponential backoff, dead-letter after 5 attempts, stale-claim reclaim).
- Password reset and dunning notices now enqueue instead of sending; the
  request middleware delivers this request's rows after commit, and the
  worker drains due rows every minute.
- `SmtpEmailSender` now re-raises after logging/counting, which is what
  lets the outbox record a retryable failure instead of a false `sent`
  (regression test added against the real sender).
- Retention purges terminal outbox rows after `RETENTION_OUTBOX_DAYS`
  (30); pending/sending rows are never purged.
- Operations runbook updated with the outbox model and queue-health SQL.

**Verification (measured)**
- pytest 276 passed, coverage 94.08%; ruff/mypy clean (83 files).
- Staging: worker image rebuilt and running the new code; migration 0013
  applied; immediate delivery confirmed in Mailpit.
- Retry confirmed with Mailpit genuinely unreachable: user got the normal
  200, row stayed `pending` with `attempts=1`, `gaierror` in
  `last_error` and a 60 s backoff; after Mailpit returned, the worker
  delivered on the next due tick (`sent`, `attempts=2`, body blanked).

**Next**: weekend Oracle Cloud deployment (`docs/DEPLOYMENT_ORACLE.md`);
then real gateway checkout/webhooks once test keys are in `infra/.env`.

**Known issues / notes**
- Delivery is at-least-once: a crash between SMTP accepting and the
  `sent` commit can duplicate a message. Accepted trade-off.
- Mailpit remains a development sink; production needs real `SMTP_*`
  settings.
- Operational gotcha: the worker has its own image. When a new migration
  lands, rebuild **both** `backend` and `worker` or the worker crash-loops
  on `Can't locate revision` (observed during this phase).
---

## Phase 48 - Billing Ops audit fixes: overlap guard, honest proration, resume, concurrency (2026-11-19)

**Status**: Done.

**Done**
- Independent Billing Ops / RevOps audit of the live API against an
  isolated `brightloop_audit` database: 16 checks covering the workflow
  (catalog -> subscription -> invoice -> payment -> renewal -> plan change
  -> cancel), provisioning, proration and overlap. First run: 10 PASS,
  4 FINDING; each finding was then reproduced with a regression test.
- **Zero plan overlap**: a customer could hold two live subscriptions on
  the same plan. Added `LIVE_STATUSES`, a partial unique index
  `uq_subscriptions_customer_plan_live`, a service-level 409 with the
  existing subscription id, and `IntegrityError` -> 409 for races.
  Migration `0014_subscription_overlap_guard` refuses to apply if
  duplicates already exist.
- **Cross-interval proration**: the new plan's remaining value was priced
  over the OLD period. It is now priced over a full period of the new plan
  measured from the moment of the change, so switching a monthly plan to
  an equally-priced annual one charges the honest slice (and never more
  than one new period up front).
- **Resume after an elapsed period**: resume used to keep the old dates,
  so the next cycle back-billed a window that had already passed while
  paused. Resume now starts a fresh period at `now` and invoices it; the
  next cycle does not add a second invoice.
- **Concurrency**: trial/renewal/overdue selects use
  `FOR UPDATE SKIP LOCKED`; subscription mutations use `FOR UPDATE`;
  invoice loads for payments/refunds/webhooks and gateway payment rows
  are row-locked. Two simultaneous cycles now produce exactly one renewal
  invoice (the other skips the claimed row).
- 6 regression tests in `tests/test_billing_integrity.py` pin all four
  defects; operations runbook documents the overlap invariant, proration
  and resume semantics and the concurrency contract.

**Verification (measured)**
- Re-ran the same audit on a fresh `brightloop_audit` database with
  migrations through `0014`: **16/16 PASS**. Highlights measured on the
  running API: duplicate subscription -> HTTP 409 and one live row;
  cross-interval monthly -> yearly charge 0 minor against a fair 0
  (remaining 719 h); resume -> one fresh invoice starting now (age 0 s,
  118,000 minor) and the next cycle added 0 invoices; two simultaneous
  cycles -> exactly 1 renewal invoice; DB snapshot -> 0 duplicate
  customer+plan pairs.
- pytest **282 passed**, coverage **94.07%** (gate 92); ruff/mypy clean
  (83 files); frontend unchanged (vitest 14/14, `tsc --noEmit` clean).
- Staging: backend and worker images rebuilt, migration `0014` applied on
  startup (`alembic_version = 0014_subscription_overlap`,
  `uq_subscriptions_customer_plan_live` present), worker scheduled
  normally, `https://localhost` returns 200.

**Next**: apply migration `0014` to staging (rebuild backend and worker);
weekend Oracle Cloud deployment; real gateway checkout/webhooks.

**Known issues / notes**
- The guard is per customer **and plan**: a customer may still hold two
  live subscriptions on *different* plans (e.g. a suite plus an add-on).
  That is deliberate; plan stacking is a product decision, not an overlap.
- Plan and product names are still not unique; the guard is id-based.
- There is no separate entitlement/provisioning subsystem: subscription
  status remains the source of truth for access.
- Email delivery stays at-least-once (DECISIONS-054); billing mutations
  are exactly-once per invoice via the row locks above.
---

## Phase 49 - Cross-rule consistency review: overlap on plan change, past_due, void, suspension (2026-11-19)

**Status**: Done.

**Done**
- Reviewed the platform for rules that contradict each other, not just
  isolated bugs. Probed each suspicion against the live API, then fixed
  the four confirmed conflicts:
- **Plan change into an already-held plan returned 500.** Stacking
  different plans is legal, so a customer could hold A and B and then
  change A -> B; the create-path guard did not run, and the partial
  unique index raised an unhandled `IntegrityError` at commit. The plan
  change now pre-checks and returns the same 409 as creation, and flushes
  inside the service so the residual concurrent-change race also becomes
  a 409 instead of a 500.
- **Paying one of two overdue invoices cleared `past_due`.** The payment
  path reactivated on any fully paid invoice, so the subscription flipped
  `active` for one cycle (re-opening self-service plan changes) and then
  flipped back. `past_due` is now account-level: reactivation requires no
  other overdue open invoice.
- **Voiding the only overdue invoice left a permanent dead end.** The
  subscription stayed `past_due` with zero open invoices; no payment could
  arrive and no transition could clear it. Voiding the last overdue
  invoice now restores `active`.
- **The suspension email promised reactivation that cannot happen.**
  Suspension sets `expired` (terminal), and settling the invoice does not
  restore service. The notice now says so and points to starting a new
  subscription or contacting support.
- **A full refund reopened the invoice with its original due date.** If
  the invoice had been paid weeks earlier, the restored debt was already
  overdue: the next cycle marked the subscription `past_due`, and the same
  dunning run could walk the entire ladder and suspend a customer who had
  just been refunded. Reopening now sets a fresh due date
  (`now + INVOICE_DUE_DAYS`).
- 5 new regression tests; the dunning test now asserts the suspension
  notice makes no reactivation promise. Operations runbook updated
  (`past_due` is account-level, void semantics, terminal suspension,
  refund due-date reset).

**Verification (measured)**
- Live API probes, before -> after: plan change into a held plan
  **500 -> 409** (message: "already has a live subscription on that
  plan"); voiding the only overdue invoice **past_due -> active**; paying
  one of two overdue invoices **active -> past_due**, and still
  `past_due` after the next billing cycle. The refund conflict is pinned
  by a regression test (fresh due date; the next cycle leaves the
  subscription `active`).
- pytest **287 passed** (5 new), coverage **94.04%** (gate 92);
  ruff/mypy clean (83 files); frontend unchanged.
- Staging: backend and worker images rebuilt with the Phase 49 code (no
  migration), backend healthy, worker scheduled normally, `https://localhost`
  returns 200, `alembic_version` remains `0014_subscription_overlap`.

**Next**: weekend Oracle Cloud deployment; real gateway checkout/webhooks
when test keys arrive.

**Known issues / notes**
- Quantity has two intentional paths: `POST /plan-change` prorates
  immediately (customer-facing), while staff `PATCH /subscriptions/{id}`
  keeps next-renewal semantics (DECISIONS-016/051/052). Documented, not a
  defect.
- Suspension remains terminal by policy. Automatic reactivation after
  payment would need a non-terminal `suspended` state (or equivalent) and
  is deliberately out of scope.
- The consistency review covered subscription, billing, payment, dunning
  and invoice rules. It is a code-and-probe review, not an independent
  third-party audit.
---

## Phase 50 - Service adoption policy: rent transport, never the ledger (2026-11-19)

**Status**: Done (documentation and policy; no runtime change).

**Done**
- Added `docs/INTEGRATIONS.md`: a service adoption register covering
  payments, email, storage, tax, identity, observability, edge/CDN,
  queues, BI and customer-facing embeds, with an explicit verdict per
  candidate and the trigger that would change it.
- Added DECISIONS-057: a service may be adopted only as transport or
  distribution beneath our system of record. Four hard lines: no vendor
  owns the ledger; nothing external in the renewal path; no client-side
  third-party code; personal data leaving the host is minimized,
  documented and erasable.
- Recorded the concrete consequences: Razorpay/Stripe stay payment rails
  (adapters already built, awaiting test keys); S3-compatible encrypted
  off-site backups are the highest-value next adoption; a transactional
  email provider and ACME wait for the domain; tax SaaS, SSO, Cloudflare,
  Metabase and a queue broker are deferred behind interfaces/triggers;
  merchant-of-record, hosted auth cores, hosted databases and
  client-side embeds are rejected.
- Corrected two stale documents: `SCOPE_AND_LIMITATIONS.md` and
  `ARCHITECTURE.md` still called Stripe unimplemented. The adapter has
  been real since DECISIONS-033; docs now match source.

**Verification**
- Source-checked the claim before documenting it: `StripeGateway.create_intent`
  creates a Payment Link and `verify_stripe_signature` / `parse_stripe_webhook`
  are wired in `app/api/webhooks.py`.
- Documentation-only change: no Python, migration, frontend or compose
  file touched. The suite is unchanged at **287 passed**, coverage
  **94.04%** (gate 92), ruff/mypy clean (83 files). No container was
  rebuilt and staging was not disturbed.

**Next**: adopt encrypted off-site backups (S3-compatible, client-side
encryption, one restore drill); wire Razorpay/Stripe test keys when they
arrive; add the SMTP provider, ACME and uptime ping once the Oracle host
has a domain.

**Known issues / notes**
- This is a policy and assessment, not an exercised integration: no
  vendor account, key or DPA exists yet. A row saying "Adopt" is an
  approval, not a claim that the service is configured.
- Adopting any personal-data processor requires a subprocessor entry and
  an erasure/exit answer; the register states this but no register of
  subprocessors is maintained yet.
- Open operator questions: billing jurisdictions (decides tax SaaS), a
  real SSO requirement (decides WorkOS), and the object-storage vendor
  (S3 vs R2 vs B2).

---

## Phase 51 - Plan features and resolved entitlements (2026-11-22)

**Status**: Done. Code and tests written in the same working tree as
Phases 52 and 56.

**Done**
- Migration `0015_plan_features`: `plan_features` templates
  (`feature_key`, unlimited flag or integer limit, description) with one
  row per key per plan. Feature edits are a single replace per plan, so a
  failed request cannot leave a half-edited template.
- `EntitlementService` resolves a customer's effective access from live
  subscription rows every time: trial, active and past-due grants count;
  paused, cancelled and expired do not. Overlapping grants take the
  largest limit and report every source; a source that stops contributing
  disappears on the next read, so there is no second copy to drift.
- API: `GET /api/v1/entitlements`, `GET|PUT /api/v1/plans/{id}/features`
  (admin-only writes), tenant-scoped reads for staff/admin and the owning
  customer. Unknown feature payloads, duplicate keys and non-customer
  targets are rejected with the standard error envelope.
- Customer UI/API consumers can explain *why* access exists: the response
  carries the per-subscription sources, not just a fused number.

**Verification**
- `tests/test_entitlements.py`: atomic replace, admin-only management,
  invalid payloads, status-driven access (trial/active/past-due versus
  paused/cancelled/expired), overlapping-limit aggregation, tenant
  scoping. All pass in the full suite run recorded under Phase 56.

**Known issues**
- Entitlements are descriptive, not enforced by a separate policy engine:
  no product surface in this repo consumes them yet. Usage metering
  remains after the host is live (see `INTEGRATIONS.md`).

---

## Phase 52 - Outbound customer webhooks with a delivery outbox (2026-11-22)

**Status**: Done. Code and tests written in the same working tree as
Phases 51 and 56.

**Done**
- Migration `0016_webhooks`: `webhook_endpoints` (customer-scoped URL,
  subscribed events, encrypted HMAC secret, active flag) and
  `webhook_events` / `webhook_deliveries`. Events and one delivery row
  per subscribed endpoint are written **inside the business
  transaction**; delivery happens after commit, like the email outbox
  (DECISIONS-054).
- `POST|GET|PATCH|DELETE /api/v1/webhook-endpoints`,
  `POST .../rotate-secret`, `GET .../deliveries`, and
  `POST .../deliveries/{id}/replay`. Secrets are shown once at creation
  or rotation, stored encrypted, and replayed deliveries are tenant
  scoped.
- Signed delivery: `X-Brightloop-Signature` is HMAC-SHA256 over the raw
  body with a timestamp; `X-Brightloop-Event` and `X-Brightloop-Delivery`
  carry the type and delivery id. Receivers can deduplicate on the event
  id; delivery is explicitly at-least-once.
- Retry policy: exponential backoff capped at six hours, eight attempts,
  claim timeout, then a dead-letter row that keeps the payload for
  inspection and replay. URL changes are re-validated before every
  attempt.
- SSRF guard rejects non-HTTPS and private/loopback/link-local targets
  (with an explicit test that bypasses DNS is covered where feasible);
  erasure removes endpoint configuration and delivery history.
- Event types now include `subscription.cancel_scheduled` and
  `payment.unapplied` (Phase 56), in addition to invoice, payment,
  refund, subscription and plan-change events.

**Verification**
- `tests/test_webhooks.py`: one-time secret display, unique URL,
  tenant-scoped endpoints and replays, invalid URL/event rejection, SSRF
  guard, signed delivery, event filtering, payment/refund emission,
  backoff/dead-letter behaviour, terminal-only retention purge, stale and
  malformed signature rejection, and erasure cleanup. All pass in the
  full suite run recorded under Phase 56.

**Known issues**
- Delivery is at-least-once; there is no exactly-once guarantee and no
  per-endpoint circuit breaker beyond retry/dead-letter.
- A customer endpoint that is slow consumes a worker attempt for up to
  10 seconds; the worker is still single-process (see
  `SCOPE_AND_LIMITATIONS.md`).

---

## Phase 56 - Application and ledger depth (2026-11-22)

**Status**: Done locally. Phase 2 (Oracle host, backups, observability)
is not part of this entry.

**Done**
- **API idempotency on PostgreSQL** (`idempotency_keys`, migration
  `0017_app_ledger_depth`, request middleware): a validated
  `Idempotency-Key` on POST/PUT/PATCH/DELETE claims a row in the request's
  own transaction. The key commits with the business change, so a failed
  request leaves no key; a completed replay returns the stored JSON
  response with `Idempotency-Replayed: true` without executing the
  handler. The scope is the verified, revocation-checked user id, so a
  replay can never bypass logout or a forged cookie. Same key with
  different request bytes -> `422 idempotency_key_reused`; concurrent
  in-flight use -> `409 idempotency_key_in_progress`. Cached bodies are
  capped at 2 MiB; GETs and `/api/v1/auth/*` are excluded. Completed keys
  older than seven days are purged by the worker.
- **Cancel at period end + injectable clock** (`app/core/clock.py`):
  `SystemClock`/`FrozenClock` behind a ContextVar and `utcnow()`. FastAPI
  middleware binds `app.state.clock` per request; the worker binds a clock
  per cycle; JWT timestamps deliberately stay real time. A customer can
  schedule cancellation at trial end or period end: service continues,
  `canceled_at` stays empty until the end, and the billing cycle performs
  the final transition with **no renewal invoice**. Immediate cancellation
  remains the default.
- **Payment Link concurrency and staleness** (`payment_service.py`):
  `failed -> succeeded` is allowed for a declined-then-retried link;
  duplicate success is a no-op replay; a late capture for an
  already-paid/void invoice is recorded as `PaymentStatus.unapplied`
  (real money, deliberately not credited) and emits
  `payment.unapplied`; gateway overpayment credits
  `min(capture, remaining)` and notes `overpayment_minor=N`. Checkout
  creation is guarded by a per-invoice `pg_try_advisory_xact_lock`, and
  the billing cycle by a single `pg_try_advisory_xact_lock` (a second run
  reports `skipped_locked`). Scheduled cancellations are flushed before
  the trial/renewal queries because sessions run with
  `autoflush=False`.
- **Immutable invoice documents**: at issuance the invoice freezes
  seller, customer, line items, totals, discount and tax into
  `invoices.billing_snapshot` (JSONB). `GET /api/v1/invoices/{id}/pdf`
  renders only that snapshot with reportlab
  (`Canvas(invariant=1)`, built-in Helvetica, Latin-1 sanitisation), so
  two renders are byte-identical and later catalog/customer edits cannot
  change an issued document. The same transaction queues the customer
  email with the PDF attached through the outbox; terminal email rows
  blank the attachment bytes. Invoices created before snapshots return
  `409` instead of rendering mutable data. GDPR erasure rewrites the
  snapshot's customer block.
- **Ledger reconciliation**: `app/services/ledger_invariants.py` checks
  nine rules (line-item sum, totals math, amount-paid vs succeeded
  payments, amount-paid bounds, refunds <= payment, non-negative money,
  invoice status/timestamps, currency consistency, valid periods).
  `/api/v1/metrics` exposes `bl_ledger_invariant_violations_total` and a
  per-invariant gauge; `python -m app.scripts.check_invariants` exits
  non-zero on any violation and never writes.
- **Chaos gateway and demo seed**: `ChaosGateway` (`gateway="chaos"`)
  plus `python -m app.scripts.chaos_gateway` drive failure,
  failure-then-success, duplicate-success, out-of-order and
  invalid-signature sequences against `/webhooks/chaos`.
  `python -m app.scripts.demo_seed` creates three narratable accounts
  (paid, trialing, past-due with a scheduled cancellation) through the
  real services, checks invariants, and refuses production.

**Verification (measured 2026-11-22)**
- Backend suite **333 passed**, coverage **93.50%** (gate 92), ruff clean,
  mypy clean (100 source files). New tests:
  `test_phase56_idempotency.py` (7), `test_phase56_cancel.py` (5),
  `test_phase56_payments.py` (5), `test_phase56_invoice_pdf.py` (4),
  `test_phase56_ledger.py` (5), plus the Phase 51/52 suites.
- Migration chain applied end-to-end from empty to
  `0017_app_ledger_depth` on a fresh database
  (`brightloop_migration_check`), including `0014`'s overlap guard. The
  long-lived local `brightloop` scratch database remains at
  `0012_consents` because it contains many duplicate manual-test live
  subscriptions that `0014` correctly refuses to auto-resolve; it was not
  mutated.
- Seeded the fresh database with `demo_seed`: invariants all zero, Ada
  `INV-000001` paid, Grace trialing, Linus past-due with
  `cancel_at_period_end=true`.
- Live probes against Uvicorn on the fresh database: metrics bearer
  scrape returned `bl_ledger_invariant_violations_total 0` and all nine
  gauges at 0; a POST with an `Idempotency-Key` returned 201 twice with
  `Idempotency-Replayed: true` and an identical body; the same key with a
  different body returned 422 `idempotency_key_reused`; the invoice PDF
  endpoint returned 200, `application/pdf`, 2 327 bytes, `%PDF` magic;
  `chaos_gateway --scenario failure_then_success` returned 200/200 and
  left `INV-000002` paid with `amount_paid_minor == total_minor`.
- CLI `python -m app.scripts.check_invariants` printed `RESULT: OK`.

**Next**: Phase 2 verification and the blocked items listed in
`SCOPE_AND_LIMITATIONS.md`: Oracle host, off-site encrypted backups, the
alert pack, and live gateway test keys.

**Known issues**
- Idempotency keys live seven days; a replay after that window executes
  the operation again. This is a deliberate bounded-retention choice, not
  an indefinite guarantee.
- Deterministic PDFs use built-in Helvetica and Latin-1; non-Latin
  customer names are replaced rather than embedded with a Unicode font.
  The frozen snapshot still holds the exact original strings.
- Invoice snapshots were immutable by convention and application code only;
  a direct SQL edit could still change one. **Closed by Phase 74**, which
  enforces the freeze with a database trigger.
- The `unapplied` capture is recorded but there is no automated
  gateway-side refund for it; an operator must reconcile it manually.
- All concurrency evidence comes from unit/integration tests and local
  probes, not a multi-replica load test.

### Deployment verification (2026-11-22, same day)

- Built new backend/worker images, recreated both services, and the
  startup `alembic upgrade head` advanced the production database from
  `0014_subscription_overlap` to `0017_app_ledger_depth`. The prod
  database was empty, so `0014`'s overlap guard had nothing to block.
- Found and fixed two edge/network defects:
  - the opt-in `backup` container had no static IP and could claim
    `172.28.0.5` after a Docker restart, preventing the edge from
    starting ("Address already in use"); it is now pinned to
    `172.28.0.50`;
  - the edge sent everything to the frontend, which 404s `/webhooks/`
    and replaced `X-Forwarded-For` with the edge address. The edge now
    proxies `/api/` and `/webhooks/` directly to the backend and only the
    SPA to the frontend.
- Live checks after the fix: `https://localhost/` **200**, API health
  **200**, ready **200**, TLS 1.2 **200**, TLS 1.3 **200**, unsigned
  `POST /webhooks/chaos` **400** (backend reached; bad signature), and
  Prometheus target `brightloop-backend` `up` with
  `bl_ledger_invariant_violations_total 0`.
- The edge had exited with 255 when Docker Desktop restarted (its old
  container was removed and recreated). This is a host restart detail,
  not an application failure, but it is another argument for a real
  host/uptime check.

### Delivery alert pack and edge re-verification (2026-11-23)

**Done**

- `/api/v1/metrics` now reports DB-derived delivery gauges next to the
  revenue gauges: `bl_db_outbox_pending`, `bl_db_outbox_overdue`,
  `bl_db_outbox_oldest_due_age_seconds`, `bl_db_outbox_dead`,
  `bl_db_webhook_deliveries_pending`,
  `bl_db_webhook_deliveries_overdue`,
  `bl_db_webhook_oldest_due_age_seconds`,
  `bl_db_webhook_dead_letters`. "Overdue" only counts rows whose
  `available_at <= now`; the age gauge is `0` when nothing is due, so a
  normal retry backoff does not look like a stuck sender.
- Alert pack: critical `BrightloopLedgerInvariantViolations` (any
  non-zero invariant pages), a `brightloop-delivery` group (outbox
  stalled >15m, outbox dead, webhook stalled >15m, webhook dead
  letters), and `BrightloopPastDueGrowth` corrected from invalid
  `increase()` on a gauge to `delta(...[24h])`.
- Pinned every opt-in prod service to a fixed address. On the Docker
  restart, Alertmanager had dynamically taken `172.28.0.5` - the edge's
  static address - so the edge again failed with "Address already in
  use". Prometheus/Alertmanager/Grafana/Mailpit are now `.51`-`.54`
  (backup stays `.50`), all outside the core services' range.

**Verification**

- 334 tests pass (`--junitxml` counted, 0 failures/errors/skips),
  coverage **93.52%**, ruff clean, mypy clean (100 source files).
- `promtool check rules infra/monitoring/alerts.yml`:
  `SUCCESS: 13 rules found`; Prometheus `/api/v1/rules` loads
  `brightloop-availability` 3, `brightloop-delivery` 4,
  `brightloop-revenue` 6.
- Rebuilt and recreated prod backend/worker; Prometheus scrapes the new
  metrics. Live values: outbox pending/overdue/dead `0`/`0`/`0`, both
  oldest-due age gauges `0`, webhook pending/overdue/dead `0`/`0`/`0`,
  `bl_ledger_invariant_violations_total 0`.
- Edge re-verified after recreation: `https://localhost/` **200**,
  `/api/v1/health` **200**, `/api/v1/ready` **200**, TLS 1.2 **200**,
  TLS 1.3 **200**, unsigned `POST /webhooks/chaos` **400**. Alertmanager
  `/-/healthy` **200**, Grafana `/api/health` **200**.
- Alert-delivery drill: planted one synthetic `dead` outbox row in the
  (empty) prod DB. The gauge went to `bl_db_outbox_dead 1`,
  `BrightloopOutboxDead` went `pending` then `firing` after its 5-minute
  `for`, with the expected summary/description, and Alertmanager's
  `/api/v2/alerts` showed it `active` on `null-receiver` (the deliberate
  no-op). Deleting the row returned the gauge to `0` and the alert
  resolved. This proves the rule, the `for` clause and the
  Prometheus-to-Alertmanager path; only the final human delivery is
  absent.

**Backup drill (2026-11-23, dev stack with seeded data)**

- `drill.sh` one-shot: **7.4 MB** custom-format dump + SHA-256 manifest,
  `OFFSITE_OK brightloop_20261123T125832Z.dump`, `sha256sum -c` **OK**,
  `pg_restore` clean, row counts matched on users 2158, products 105,
  plans 115, prices 124, subscriptions 2193, invoices 29534, payments
  23027; throwaway database dropped; `[drill] PASSED`.
- The off-site copy's SHA-256 was recomputed independently on the host
  and matched the manifest byte-for-byte.
- Corrupt-dump guard re-exercised: a planted dump with a wrong manifest
  was refused with `checksum mismatch; refusing to restore`; nothing was
  created or overwritten.
- The drill runs against the dev database because the prod database is
  still empty; the mechanics are identical, but a post-launch drill on
  real prod data is still required before trusting restore.

**Next**

- Post-launch: re-run the drill on real prod data once billing is live.

**Known issues**

- Alertmanager still routes to the shipped no-op receiver; alerts are
  visible in Prometheus/Grafana only until a real receiver URL exists.
- The edge is not `restart`-protected across a Docker Desktop host
  restart on this machine; a real host uptime check is still missing.


## Phase 57 - Delivery, encrypted off-site backups, E2E in CI (2026-11-24)

**Status**: Done locally. The Oracle host/DNS deployment is explicitly out
of scope for this phase; real gateway keys and a live S3 bucket remain
external.

**Done**

- **Real alert delivery, env-gated.** `infra/monitoring/alertmanager-entrypoint.sh`
  renders `alertmanager-email.tmpl.yml` at container start when both
  `ALERT_EMAIL_TO` and `ALERT_SMTP_SMARTHOST` are set; otherwise it keeps
  the shipped no-op receiver. FIRING and RESOLVED are sent
  (`send_resolved: true`), subject `[Brightloop] <STATUS> <alertname>`.
  A half-configured deployment stays on the no-op receiver on purpose, so
  missing delivery is visible rather than silent (DECISIONS-063).
- **Encrypted S3-compatible off-site backups.**
  `infra/backup/offsite_s3.sh` (run by `backup.sh` when
  `BACKUP_S3_BUCKET` is set) encrypts the newest verified dump
  client-side (OpenSSL AES-256-CBC + PBKDF2, 200,000 iterations), uploads
  ciphertext + manifest, downloads it back, verifies the ciphertext
  checksum, decrypts, verifies the plaintext checksum against the local
  manifest, prunes beyond retention, and writes `offsite_s3.status`. A
  bucket without `BACKUP_ENCRYPTION_PASSPHRASE` fails hard
  (`OFFSITE_S3_FAILED no_passphrase`). `drill_s3.sh` is the remote restore
  proof (download -> verify -> decrypt -> restore -> row-count compare ->
  drop) (DECISIONS-064).
- **E2E in CI.** `.github/workflows/ci.yml` gains an `e2e` job: a
  `postgres:16-alpine` service with a dedicated `brightloop_e2e`
  database, `alembic upgrade head`, a small deterministic seed
  (`--rows 3000 --yes`), Chromium, then `npm run e2e`; trace/screenshot
  artifacts upload on failure. `.github/dependabot.yml` adds weekly `uv`,
  `npm`, `github-actions` and Dockerfile updates, grouped for
  patch/minor (DECISIONS-065).
- **E2E specs fixed for the Phase 56 overlap guard.** `billing.spec.ts`
  uses distinct catalogs per subscription; `admin-portal.spec.ts` uses
  separate quote/plan-change catalogs and a pagination-agnostic footer
  assertion.
- **Docs**: `DECISIONS-063/064/065`; `docs/BACKUPS.md` encrypted-S3
  section + drill; `docs/OPERATIONS.md` routing and known limits;
  `docs/DEPLOYMENT.md` alert + S3 env; `docs/E2E.md` CI section;
  `docs/SCOPE_AND_LIMITATIONS.md`; `.env.example` and
  `infra/prod.env.example` gained the new variables.

**Verification (measured)**

- Backend: **334 passed**, coverage **93.52%**, ruff clean, mypy clean
  (100 source files).
- E2E: full Playwright suite **20 passed** against a freshly migrated and
  seeded `brightloop_e2e` (`0017_app_ledger_depth`, `--rows 3000 --yes`).
- `docker compose config --quiet` exit 0 for dev, prod (with
  `--env-file .env`), and the dev backups profile.
- `sh -n` exit 0 for `backup.sh`, `offsite.sh`, `offsite_s3.sh`,
  `drill_s3.sh`, `alertmanager-entrypoint.sh`.
- `ci.yml` and `dependabot.yml` parse as YAML; GitHub documents `uv` as a
  Dependabot ecosystem (`uv v0.11`).
- **Alert delivery**: a synthetic `BrightloopDeliveryDrill` POSTed to
  `/api/v2/alerts` produced a real Mailpit message,
  `[Brightloop] FIRING BrightloopDeliveryDrill` to
  `ops@brightloop.invalid` - the full Prometheus -> Alertmanager -> SMTP
  path, observed, not asserted.
- **RESOLVED delivery (2026-11-25)**: a `BrightloopResolvedDrill` with a
  90s `endsAt` produced `[Brightloop] FIRING BrightloopResolvedDrill` at
  14:17:26Z (30s after the POST, `group_wait`) and
  `[Brightloop] RESOLVED BrightloopResolvedDrill` at 14:22:26Z (exactly
  one `group_interval` later), both in Mailpit. FIRING and RESOLVED are
  now both proven end to end.
- **Encrypted S3 drill (2026-11-23, against `adobe/s3mock`)**: a 7.4 MB
  dump uploaded as `brightloop_20261123T134047Z.dump.enc`; stored object
  header `Salted__` (not `PGDMP`); ciphertext checksum matched;
  decryption reproduced the exact plaintext SHA-256
  (`810b83bc...dd7742f`); restored throwaway DB matched live row counts
  (users 2158, products 105, plans 115, prices 124, subscriptions 2193,
  invoices 29534, payments 23027). `drill_s3.sh` printed `PASSED`. With
  `BACKUP_S3_RETENTION_COUNT=1` a second upload pruned the older object;
  the no-passphrase path failed with exit 1.

**Next**

- Watch the first `e2e` job on the repository's Actions tab; a green
  local run is not a green workflow run.
- On a real provider, switch the email template to STARTTLS + auth and
  re-run the FIRING/RESOLVED drill against it.
- Supply a real S3 bucket/credentials and run `drill_s3.sh` against it;
  store `BACKUP_ENCRYPTION_PASSPHRASE` in a secret manager with a
  separate recovery copy.
- Oracle ARM host + DNS, real gateway keys, independent security audit
  remain open.

**Known issues**

- The S3 rail was proven against an ephemeral S3 mock, not a live
  provider account; endpoint/permission differences are untested.
- Only an email receiver ships; no webhook/PagerDuty rail. The shipped
  SMTP template is plain (Mailpit) and must be adapted for a real
  provider.
- The CI `e2e` job's artifact upload and green status have not yet been
  observed on Actions.
- Dependabot opened 10 update PRs on 2026-11-25; the low-risk ones were
  absorbed in the 2026-11-26 dependency-refresh entry below, and the
  majors remain open.

## Dependency refresh - Dependabot triage (2026-11-26)

**Status**: Done. Low-risk updates absorbed and proven; majors held for a
dedicated pass.

**Done**

- Dependabot's first scan (config landed in Phase 57) opened **10 update
  branches/PRs**: grouped patch/minor for backend and frontend, a grouped
  `github-actions` bump, and individual majors (TypeScript 7, Vite 8,
  Vitest 5, plugin-react 6, Node 26, nginx 1.29, Postgres 18 in the
  backup image).
- Absorbed the three low-risk updates onto `main`:
  - **backend** (`uv.lock`): fastapi 0.162.4 -> 0.165.0,
    pydantic-settings 2.16.2 -> 2.16.3, pytest-asyncio 1.4.1.post1 ->
    1.5.0, python-multipart 0.0.33 -> 0.0.34, ruff 0.17.4 -> 0.17.6,
    sqlalchemy 2.1.8 -> 2.1.9.
  - **frontend**: lucide-react 1.74 -> 1.77, react-router-dom 7.18.5 ->
    7.18.6, @playwright/test 1.65.0 -> 1.65.1.
  - **nginx** 1.27-alpine -> 1.29-alpine in the production frontend image.
- Held deliberately: the `github-actions` major group (checkout,
  setup-uv, setup-node, upload-artifact -> v7), TypeScript 7, Vite 8,
  Vitest 5, plugin-react 6, Node 26, and the Postgres 18 backup image.
  Major action bumps cannot be validated locally; a red `main` is worse
  than an open PR. The Postgres client must move in lockstep with the DB
  server (still 16) and be re-drilled.

**Verification (measured)**

- Backend: 334 tests, 0 failures, exit 0; ruff clean; mypy clean
  (100 source files).
- Frontend: vitest **14/14**; `tsc -b && vite build` clean.
- E2E: **20 passed** against `brightloop_e2e` (`0017_app_ledger_depth`).
- `npm audit --omit=dev`: **0 vulnerabilities**.
- Playwright 1.65.1 required Chromium build 1255; installed locally
  (`npx playwright install chromium`). CI installs its own browser.

**Next**

- Dedicated major pass: Vite 8 + Vitest 5 + plugin-react 6 together, then
  TypeScript 7, then Node 26; Postgres 18 only when the DB server image
  moves, followed by `drill.sh`.

**Known issues**

- Dev-only advisories remain: vite (high), vitest and tinypool
  (critical), esbuild, @vitest/mocker and vite-node (moderate). They are
  all devDependencies and are fixed only by the Vite 8 / Vitest 5
  majors. Production dependencies audit clean.

## Phase 58 - Concurrency and Payment-Link Hardening (2026-11-26)

**Status**: Done. Audited the five "Phase 1" areas against the existing
code; four were already shipped in Phase 56 and were verified rather than
rebuilt. Closed the two real concurrency gaps and the one money-formatting
defect the audit found.

**Done**

- **Audit result (no rebuild)**:
  - API idempotency already exists: Postgres `idempotency_keys`, SHA-256
    over method/path/query/body, 409 while in flight, 422 on key reuse
    with different bytes, replay of the stored response, key committed
    with the business transaction (DECISIONS-060).
  - `cancel_at_period_end` already ends service at the paid-through date
    with no renewal invoice, and business time already comes from the
    injectable clock (DECISIONS-061).
  - Invoice PDFs are already rendered deterministically from the frozen
    JSONB `billing_snapshot` and attached through the transactional
    outbox (DECISIONS-062).
  - The chaos gateway, duplicate/out-of-order webhook handling,
    `unapplied` late captures, forged-signature rejection and the
    read-only `app.scripts.check_invariants` ledger script already exist.
- **Fixed - invoice void race**: `InvoiceService.void` now takes the same
  `FOR UPDATE` row lock as payments/refunds. Before, it could read an open
  unpaid invoice, lose the race to a payment, and commit `void` with money
  credited (breaking `invoice_status_consistency`).
- **Fixed - lifecycle lock order**: the billing cycle's `past_due` step,
  payment application and invoice void now lock the subscription row
  before changing its status. Previously a concurrent cancel/pause could
  commit first and then be overwritten back to `past_due` (or the reverse)
  by a writer that had only locked the invoice. Every money writer now
  takes invoice -> subscription in that order.
- **Fixed - dunning job guard**: `run_dunning_ladder` now takes its own
  transaction-scoped `pg_try_advisory_xact_lock` and claims open invoices
  / subscriptions with `FOR UPDATE SKIP LOCKED`. Two overlapping runs
  (worker tick + `POST /admin/dunning/run`) can no longer both pass the
  per-step check and abort the worker transaction on the unique
  constraint; the loser returns `skipped_locked: 1`.
- **Fixed - dunning money formatting**: reminder text now uses the
  integer `format_minor` helper instead of float division, keeping the
  no-floats rule true in email as well as in the ledger.
- **Ledger invariant added**: `canceled_without_timestamp` catches a
  canceled subscription with no `canceled_at`, the one state-machine
  transition whose timestamp is not otherwise enforced.

**Verification (measured)**

- Backend: **342 tests**, 0 failures, exit 0 (was 334; eight new
  regression tests); `ruff` clean; `mypy` clean (100 source files).
- New tests cover: void issues `FOR UPDATE`, a late link after void is
  `unapplied`, a stale failure after success is ignored, an in-flight
  idempotency key returns 409, dunning returns `skipped_locked` while the
  advisory lock is held, dunning email formatting, the new ledger
  invariant, and the `past_due` step's subscription lock.
- E2E: **20 passed**, exit 0 (26.0s) against `brightloop_e2e`
  (`0017_app_ledger_depth`).

**Next**

- Audit log for money/state changes (the previously chosen feature) is
  still queued: append-only table + trigger, admin-only read API, writes
  joined to the business transaction.

**Known issues**

- The void race is covered by a SQL-lock regression test plus the
  existing paid/voided checks; a true two-connection timing test is not
  part of the suite (it would be slow and flaky). The row lock is the
  mechanism that makes the check safe.
- Dunning still records attempts per invoice; if an operator changes
  `DUNNING_SCHEDULE_DAYS` to a shorter ladder, existing attempt numbers
  are not renumbered (unchanged behaviour).

---

## Phase 59 - Append-only audit log for money/state changes (2026-11-26)

**Status**: Done. Added the previously chosen audit log as a
database-enforced mechanism, with no rebuild of existing billing
behaviour.

**Done**

- **`audit_logs` + triggers**: a new `audit_logs` table (monotonic
  `BIGINT IDENTITY` cursor) and row-level `AFTER INSERT/UPDATE/DELETE`
  triggers on the fifteen money/state tables. Each trigger writes
  `to_jsonb(OLD)` / `to_jsonb(NEW)` as `before_state` / `after_state`,
  so the log has the full row, not a hand-picked field list.
- **Automatic actor/correlation**: the FastAPI dependency and the worker
  bind transaction-local `app.actor`, `app.correlation_id` and
  `app.request_id` with `set_config(..., true)`. API writes record the
  authenticated admin/staff/customer, signed webhooks record
  `source=webhook` with no actor, and scheduled writes record
  `source=worker` with a per-cycle id. A rolled-back write leaves no
  audit row; a committed write always has one (same transaction).
- **Database-enforced immutability**: a row trigger raises on any
  `UPDATE`/`DELETE` of `audit_logs`, and a statement trigger raises on
  `TRUNCATE`. This is true for direct SQL and for the application.
- **Admin-only read API**: `GET /api/v1/admin/audit-logs` is
  admin-only, newest-first, and cursor-paginated on the monotonic id
  (opaque base64 cursor). It filters by `entity_type`, `entity_id`,
  `actor` (UUID or role), `action` and `source`;
  `GET /admin/audit-logs/{id}` returns a single row.
- **Erasure-safe actor**: `actor_id` is a plain UUID with no FK to
  `users`, and `actor_role`/`source` are retained, so deleting or
  anonymizing a user does not cascade the history. No email/IP is stored.
- **Migration + test parity**: `0018_audit_log` pins the trigger SQL; the
  disposable test schema installs the same functions/triggers through an
  `after_create` listener, so the suite tests the real mechanism.
- **Latent worker bug fixed**: the worker's completion log merged billing
  and dunning stats that both contain `skipped_locked` (and the two
  delivery drains share `claimed`/`retried`/`dead`), so `run_once` raised
  `TypeError` after every commit. Each stats group is now namespaced;
  the cycle logs success instead of a false failure.

**Verification (measured)**

- Backend: **354 tests**, 0 failures, exit 0 (was 342; twelve new audit
  tests); `ruff` clean; `mypy` clean (107 source files).
- New tests cover: manual payment, refund, scheduled cancel and catalog
  update with actor + before/after snapshots; admin 401/403 and detail
  read; `entity_type`/`entity_id`/actor filters and a multi-page keyset
  walk with no duplicates; webhook `source=webhook`; worker
  `source=worker`; idempotent replay writing exactly one audit row;
  rollback leaving none; and live rejection of `UPDATE`/`DELETE`/
  `TRUNCATE`.
- Migration applied to `brightloop_e2e`: `0017_app_ledger_depth ->
  0018_audit_log (head)`; `pg_trigger` shows 17 non-internal audit
  triggers (15 row triggers + 2 on `audit_logs`). Three live probes
  against the migrated database each raised `audit_logs is append-only:
  ... is forbidden` and the probe row count stayed 0.
- E2E: **20 passed**, exit 0 against `brightloop_e2e` at
  `0018_audit_log`.

**Next**

- Optional admin-portal audit page (the backend API is the contract; no
  UI was built in this phase).
- Decide a retention/archival policy for `audit_logs` (currently
  append-only forever, with no purge). This is a deliberate open decision,
  not an oversight.
- Add any future money/state table to `AUDITED_TABLES` and the next
  migration's pinned list.

**Known issues**

- The audit log is append-only with no retention window yet; a
  long-lived production database will grow it. Archival must be designed
  without breaking the immutability guarantee (for example, export then
  keep the table).
- The trigger list is explicit: a new money/state table that is not added
  to `AUDITED_TABLES` is silently unaudited. The rule is recorded in
  DECISIONS-067 and the helper's module docstring.
- `actor_id` is intentionally not a foreign key, so an admin query cannot
  join to a deleted/anonymized user; `actor_role` and the id remain.
- Direct SQL writes made outside a request/worker transaction are
  recorded as `source=system` with no actor; the log is honest about not
  knowing who ran them.
- The CI `e2e` job/artifact observation is still blocked by the private
  repository and the in-app browser sign-in challenge; the local E2E run
  is the evidence here.

---

## Phase 60 - Production infra hardening, verifiable backups, DB-derived paging (2026-11-27)

**Done**

- **Runtime**: edge/backend/worker/frontend/backup run read-only with
  tmpfs and `no-new-privileges`; backend/worker/backup drop all
  capabilities; backend/worker/edge/frontend/db/redis/backup have a 30 s
  `stop_grace_period`. The worker handles SIGTERM/SIGINT and calls
  `scheduler.shutdown(wait=True)`.
- **Edge**: HTTP `:80` redirects to HTTPS; TLS 1.2/1.3 with an explicit
  cipher list and session hardening; HSTS, CSP (`script-src 'self'`),
  Permissions-Policy, COOP, nosniff, DENY frames, `server_tokens off`,
  proxy timeouts and header hiding. The SPA theme bootstrap moved from
  an inline script to `frontend/public/theme.js` so the CSP can stay
  strict. `/api/` keeps a 1 MB cap; `/webhooks/` is capped at 256 KB;
  the bank-statement import route gets 4 MB for its 2 MB CSV (Phase 61).
- **Backups**: `pg_dump --lock-wait-timeout=10s`, sha256 re-verification,
  a `<dump>.manifest.json` row-count manifest for 12 core tables,
  one-shot failure propagation for the off-site/S3 rails, and
  `local.prom`/`offsite.prom`/`s3.prom` verified-timestamp files in the
  shared `backupstatus` volume. Off-site and S3 copies now carry the
  manifests too.
- **Restore drill**: `infra/backup/drill_ephemeral.py` restores a fresh
  (or reused) dump into an isolated ephemeral Postgres container with a
  tmpfs data directory and a loopback-only port, runs `pg_restore
  --no-owner --exit-on-error`, compares row counts against the manifest,
  runs the ledger invariants against the restored database, and tears
  everything down. `restore.sh` now uses `--exit-on-error`.
- **Observability**: DB gauges are cached for 15 s; `billing_*` aliases
  drive paging while `bl_*` names remain for dashboards. The backend
  republishes the whitelisted `billing_backup_*` gauges from the
  read-only volume.
- **Alerts**: ledger violations page immediately, outbox lag >5 min pages
  after 5 min, webhook dead-letter growth pages via `delta(...[1h]) > 0`,
  backup staleness >26 h and a missing series page, and a continuous
  `Watchdog` routes to a no-op receiver.
- **CI**: a new `infra` job validates compose configs, both nginx
  configs, `promtool`, both `amtool` configs, `sh -n` on the backup
  scripts and `py_compile` on the drill.
- **Seed fix**: the seed created `canceled` subscriptions without
  `canceled_at`; the drill caught it, and the seed now writes a past
  timestamp. A regression test asserts the seeded ledger satisfies every
  invariant.

**Verification (measured, 2026-11-27)**

- `docker compose config --quiet` passed for `infra/docker-compose.yml`
  and `infra/docker-compose.prod.yml`.
- `nginx -t` passed for the edge (dev certs + upstream `--add-host`
  entries) and for `frontend/nginx/default.conf`; `promtool check rules`
  passed (17 rules); `amtool check-config` passed for both the shipped
  and rendered-email Alertmanager configs.
- **Ephemeral drill PASSED** against a freshly migrated + seeded
  `brightloop_phase2` (Postgres 16, `0018_audit_log`): sha256 OK,
  `pg_restore --exit-on-error` clean, all 12 manifest row counts matched
  (users 52, products 1, plans 9, prices 18, subscriptions 50, invoices
  100, invoice_line_items 100, payments 78, refunds 0, tax_rates 1,
  outbox_emails 0, webhook_deliveries 0), ledger invariants `total=0`,
  container removed. The first run failed honestly on four
  `canceled_without_timestamp` rows in the long-lived `brightloop_e2e`
  DB and on the seed; the seed was fixed and the invariant was not
  weakened.
- **One-shot backup**: 176 KB dump, re-verified sha256, 12-table
  manifest, `local.prom` and a destination-verified `offsite.prom`; a
  forced `OFFSITE_DIR=/proc/nope` failure returned exit 1.
- **Read-only backend probe**: the rebuilt image started with
  `--read-only --tmpfs /tmp --cap-drop ALL` and served `/api/v1/metrics`
  (HTTP 200) with `billing_outbox_oldest_pending_age_seconds`,
  `billing_webhook_dead_letter_total`,
  `billing_ledger_invariant_violations_total 0`, and the real
  `billing_backup_last_verified_timestamp_seconds` /
  `billing_backup_last_offsite_verified_timestamp_seconds` gauges from
  the mounted volume.
- **Worker shutdown**: `docker stop` logged `worker_shutdown_requested`
  -> `worker_shutdown_waiting` -> `worker_stopped`; exit 0.
- Backend **363 tests**, 0 failures (was 354; nine new tests across the
  Phase 60 observability, worker-shutdown and seed-invariant suites);
  `ruff` clean; `mypy` clean (107 source files). Frontend **14 unit
  tests** + production build. E2E **20 passed**.

**Next**

- Wire the `watchdog` receiver to a real dead-man's-switch
  (healthchecks.io, PagerDuty heartbeat, etc.) in the deployment that has
  one.
- Run `drill_s3.sh` against a real provider bucket; the local rail and
  the S3mock rail are the current evidence.
- Decide whether the backup freshness rules should be disabled in
  environments that deliberately do not run the `backups` profile (the
  rules are correct for production and will fire when backups are off).
- Consider a retention/archival policy for the append-only audit log
  (still open from Phase 59).

**Known issues**

- Row counts are captured immediately after `pg_dump`. A concurrent write
  between the dump snapshot and the count query can make the drill fail
  conservatively; it cannot make a broken restore pass. Stop writers or
  retry when drilling a live database.
- `brightloop_e2e` still contains four legacy `canceled` subscriptions
  with a null `canceled_at` from before the seed fix. The E2E suite does
  not assert invariants, so it is unaffected; a fresh CI database is
  clean. The drill intentionally refuses to call that database healthy.
- Backup freshness alerts require the `backups` profile to be running.
  A deployment that runs monitoring but not backups will page - by
  design, because it has no verified backup.
- The `Watchdog` receiver is a no-op until an operator wires a real
  heartbeat; the alert is visible in Prometheus/Alertmanager but does not
  yet notify anyone if the pipeline dies.
- Monitoring UIs are loopback-bound rather than absent; this is the one
  documented exception to "only the edge publishes host ports".
- The S3 rail is still proven against `adobe/s3mock`, not a live
  provider bucket; real credentials, bucket policy and key custody remain
  deployment work.

---

## Phase 61 - Post-audit fixes: refund ledger, body caps, DB status enums, frontend parity (2026-12-01)

**Status**: Done. Four boundaries found by the read-only architecture audit
were closed; decisions are recorded in DECISIONS-069.

**Done**

- **Refund ledger invariant.** `refund_status_consistency` requires a
  `refunded` payment to equal its refund amount, a `succeeded` payment to
  stay below it, and every other state to carry no refund. A paid invoice
  credits both `succeeded` and `refunded`; a full refund reopens it
  (`amount_paid_minor = 0`), so split-payment partial refunds stay at zero
  violations while real drift still pages.
- **Upload cap parity.** The edge keeps `/api/` at 1 MB but gives
  `POST /api/v1/reconciliation/statements` 4 MB for a 2 MB CSV plus JSON
  escaping; the backend schema cap and the frontend client cap match it.
- **Database status enums.** Migration `0019_status_checks` (file
  `0019_status_check_constraints.py`) plus `Base.metadata` CHECK
  constraints mirror the Python enums for `subscriptions`, `invoices` and
  `payments`, so a manual write cannot invent a state.
- **Frontend parity.** Admin audit-log page (keyset pagination + filters),
  invoice PDF downloads for staff and customers, an explicit "cancel now /
  cancel at period end" choice, and refreshed TS contracts
  (`Payment.unapplied`, `succeeded_at`, `Invoice.voided_at`,
  `Subscription.canceled_reason`, `cancel_at_period_end`).

**Verification (measured)**

- Backend suite green; `ruff` clean; `mypy` clean (112 source files).
- Migration chain reaches `0019_status_checks` as head after
  `0018_audit_log`.
- Frontend unit tests and production build pass.

**Next**

- None; the intelligence layer in Phase 62 landed in the same series.

---

## Phase 62 - Billing Intelligence: anomaly flags, MRR forecast and a read-only copilot (2026-12-01)

**Status**: Done. Shipped as eight atomic commits (dependencies, anomaly,
forecast, copilot, API, gauges, UI, one test-only fix), then rebased onto
the remote's Dependabot merges and pushed without a force push. The
rationale for staying deterministic is recorded in DECISIONS-071.

**Done**

- **Dependencies.** `numpy` joins the runtime set (population z-scores);
  `scikit-learn` stays in the optional `ml` extra so the API image never
  installs scipy. A dedicated `ml` CI job installs the extra, proves both
  imports and runs the ML-specific tests.
- **Anomaly detection** (`services/anomaly_service.py`): invoice spikes
  above 3 population standard deviations of the 30-day active-day mean
  (needs at least 5 active days), duplicate charges (two or more identical
  succeeded payments on one invoice), refund velocity (3 sigma) and refund
  ratio (above 50% of the window's collections). Aggregate queries only,
  safe to run at every metrics scrape.
- **Forecast** (`services/forecast_service.py`): 30/60/90-day projected
  MRR per currency - current MRR minus scheduled cancellations plus
  expected dunning recovery, where recovery is the historical
  paid-within-30-days rate per attempt step. No trend is extrapolated.
- **Copilot** (`services/copilot_service.py`): five typed tools
  (`revenue_summary`, `overdue_invoices`, `anomalies`, `forecast`,
  `customer_summary`) with Pydantic argument models, executed inside a
  Postgres `READ ONLY` transaction so a hallucinating provider cannot
  mutate the ledger. Deterministic keyword routing by default; an
  OpenAI-compatible endpoint is optional and falls back on any error.
- **API, metrics and UI**: `GET /admin/anomalies`, `GET /admin/forecast`,
  `POST /admin/copilot/ask`; gauges `bl_db_billing_anomalies{kind}`,
  `bl_db_billing_anomalies_total`, `bl_db_forecast_mrr_minor{horizon,
  currency}` and `bl_db_forecast_recovery_minor{horizon,currency}` (a zero
  series always exists so an alert can reference it before the first
  event); a staff/admin `/admin/intelligence` page with the flags, the
  three horizons and the ask panel.
- **Intelligence failures are isolated.** The anomaly and forecast queries
  run in their own `try` block inside `_render_db_gauges`, so a defect
  there cannot hide the core billing-state gauges.
- **Test-only fix.** Plan-change proration assertions now derive their
  expectations from `add_interval`/`prorate_minor` instead of a hardcoded
  30-day month; the old window failed every 31-day month (December).

**Verification (measured)**

- Backend: full suite green, **93.54% coverage** against the 92% gate;
  `ruff` clean; `mypy` clean (112 source files).
- Frontend: **29 tests in 5 files**, production build OK; the production
  image builds end to end on `node:26-alpine` (DECISIONS-070).
- Prototype-default behaviour verified: the copilot answers with
  `provider=deterministic` and exactly the `forecast` tool for
  "What is our MRR?", with no network access.

**Known issues**

- Dunning recovery rates are computed from whatever attempts exist; on a
  small dataset the expected-recovery figure is noisy. It is a measured
  rate, not a model, and is labelled as such in the API's `basis.method`.
- Anomaly checks need at least five active days per currency, so a newly
  introduced currency has no baseline and is silent rather than guessed.
- The churn spike in `experiments/ml/` measured ROC AUC 0.5526 on the
  synthetic seed; it remains unwired and is excluded from CI by design.

**Next**

- Usage metering and gateway decline codes are the missing inputs for
  churn prediction and retry optimisation. Capture them before fitting
  anything.
- Re-run the churn baseline on real labels only, and require it to beat
  the current "scheduled cancellation" rule before any score is served.
- Dynamic pricing and CPQ optimisation need price-change history and
  win/loss data that the platform does not yet record.

---

## Phase 63 - Usage metering foundation: append-only facts, replay-safe ingestion (2026-12-01)

**Status**: Done. The first of the data foundations the predictive features
need: the platform can now record and read what a customer actually
consumed, not only what they were charged. Rationale in DECISIONS-072.

**Done**

- **`usage_events`** (migration `0020_usage_events`): one append-only row
  per measurement - subscription, customer, metric key, positive whole
  quantity, `occurred_at` (client time), optional idempotency key, source.
  Nothing is aggregated at write time.
- **Database-enforced invariants.** `quantity > 0`, and a composite foreign
  key `(subscription_id, customer_id) -> subscriptions(id, customer_id)` so
  a measurement can never be attributed to another customer. The supporting
  unique constraint on `subscriptions` is redundant with its primary key and
  exists only for that foreign key.
- **Replay-safe ingestion.** `(subscription_id, metric_key, idempotency_key)`
  is unique and inserts use `ON CONFLICT DO NOTHING`; a replayed batch
  returns `accepted=0, duplicates=N` instead of double-counting, and
  duplicate keys inside one batch count once.
- **Service** (`services/usage_service.py`): validates metric keys
  (lowercase dotted identifiers), timezone-aware non-future timestamps
  (5-minute skew), positive quantities and a batch ceiling of 500;
  authorizes a customer to their own subscription and staff to any. Reads
  are per-metric totals over an optional window and a per-UTC-day series.
- **API**: `POST /subscriptions/{id}/usage`,
  `GET /subscriptions/{id}/usage` (optional metric/window) and
  `GET /subscriptions/{id}/usage/daily` (metric and both boundaries
  required). Service-level rejections are 422 like schema rejections, so one
  class of bad input has one status code.
- **Data-subject rights**: usage is included in `GET /me/export`; erasure
  retains the rows as charge evidence, like invoices, and anonymizes the
  account in place.

**Verification (measured)**

- **37 new tests** (service, API, GDPR) pass; **99.19%** line coverage on
  `usage_service.py` and `api/usage.py`.
- Full backend suite green at **93.72%** against the 92% gate; `ruff` clean;
  `mypy` clean (116 source files).
- Migration `0020_usage_events` applies and reverts cleanly on a scratch
  Postgres 16 database; the downgrade removes the table and the supporting
  unique constraint.
- The composite foreign key rejects a direct insert naming the wrong
  customer (asserted in `test_usage_service.py`).

**Known issues**

- Quantity is a whole number. Fractional units (GB-hours, fractional seats)
  need a decimal column and an explicit rounding rule; no price consumes
  them yet.
- No rollup table: totals are computed at read time. Correct at current
  volumes and rebuildable later, but a dashboard that scans every event per
  request will need rollups before it scales.
- No delete or correction endpoint. A wrong measurement is currently
  permanent by design; the intended fix is a compensating event, not a row
  edit, and that write path does not exist yet.
- `source` is advisory text. There is no per-integration authentication, so
  the ingestion surface is a customer session reporting its own usage or a
  staff session reporting on any subscription.

**Next**

- Pricing and invoicing for metered usage: a separate decision covering
  metered prices, partial-period proration and a rollup strategy.
- Rule-based churn risk fed by the usage trend and payment history
  (Phase 64), then a forecast that consumes plan-change history.
- Deterministic usage rows in the seed so the demo and E2E stack show
  trends without manual reporting.

---

## Phase 64 - Explainable churn risk and daily snapshots (2026-12-02)

**Status**: Done. Churn moves from absent to a working, explainable rule. The
score is not a model and is not claimed to be one; the daily snapshots are the
training set a later model must beat. Rationale in DECISIONS-073.

**Done**

- **`churn_risk_snapshots`** (migration `0021_churn_risk`): one row per
  customer per UTC day with score (CHECK 0-100), tier, the factor breakdown as
  JSONB and a suggested action. `(customer_id, snapshot_date)` is unique, so
  the daily job is idempotent; `factors` is stored, not recomputed.
- **Rule-based scoring** (`services/churn_service.py`), currency-free:
  scheduled cancellation 55; past-due age 3/day capped 25; failed payments in
  90 days 5 each capped 15; usage drop up to 25 over two 7-day windows, only
  with a real baseline (50 units across 3 events). Total caps at 100; tiers
  `critical` >= 70, `at_risk` >= 45, `watch` >= 20, else `low`.
- **Every score is explainable**: the response carries each factor's code,
  label, points and a human detail string, plus one deterministic next action
  naming the highest contributing signal.
- **Reads are set-based**: four aggregate queries for the whole population,
  merged in Python, rather than four per customer.
- **API**: `GET /admin/churn-risk` (tier/min_score/limit; counts always cover
  the whole scored population), `GET /admin/customers/{id}/churn-risk`
  (current score plus persisted history, `current=null` when no live
  subscription), `POST /admin/churn-risk/snapshot` (admin-only, idempotent per
  day, `force=true` refreshes).
- **Worker**: writes the daily snapshot once per UTC day; later cycles are a
  no-op before the full scan.
- **Metrics**: `bl_db_churn_risk_customers{tier}` with a zero series for every
  tier, read from the latest snapshot in its own failure-isolated block.
- **Copilot**: a sixth read-only tool, `churn_risk`, routed by "churn",
  "at risk", "retention" and "cancel", with an optional customer id. It still
  runs inside the `READ ONLY` transaction.
- **Admin UI**: the intelligence page shows tier, email, score, action and
  factor contributions, with an explicit empty state.
- **Data-subject rights**: snapshots appear in `GET /me/export`; erasure
  deletes them (profiling data has no retention duty, unlike invoices and
  metered usage).

**Verification (measured)**

- **43 new tests** across service, API, metrics, copilot and GDPR.
- Full backend suite green at **93.91%** coverage against the 92% gate;
  `ruff` clean; `mypy` clean (120 source files).
- Frontend `tsc -b` clean and vitest **30/30**.
- Migration `0021_churn_risk` applies and reverts cleanly on a scratch
  Postgres 16 database.

**Known issues**

- **Not validated against realised churn.** There is no backtest and no
  precision@k measurement yet, because the snapshots only start accumulating
  now. The Phase 9 logistic spike remains at chance (DECISIONS-071).
- **The weights are hand-set.** 55/3/5/30 are judgement calls, not fitted
  parameters. They are documented so they can be challenged and replaced.
- **No downgrade or plan-change signal.** The platform does not yet record a
  plan-change history, so the score cannot see contraction revenue.
- **One usage window shape.** A 7-day window against the prior 7 days reacts
  quickly but is noisy for weekly or monthly products; a longer window and a
  seasonality-aware baseline are future work.
- **Only live relationships are scored.** A customer whose last subscription
  was canceled is not "at risk" - they have already churned. Win-back is a
  different feature.
- **No automated action.** The score never changes a plan, sends an offer or
  applies a discount; that remains a human decision.

**Next**

- Phase 65: persist gateway decline codes and measure retry recovery against
  the fixed ladder.
- Phase 66: forecast v2 with plan-change history and a backtest harness.
- Phase 69: train on these snapshots plus outcomes, require a time-based
  split and a precision@k win over this rule before serving.

---

## Phase 65 - Gateway decline codes, class-aware dunning and measured recovery (2026-12-02)

**Status**: Done. A failed charge now keeps the gateway's reason and a
soft/hard/no_retry classification; dunning copy reflects it and recovery is
measured per class. Automated retries are still deliberately absent. Smart
dunning moves from ~4/10 to ~7/10; the copilot and workflow surface move up
slightly. Rationale in DECISIONS-074.

**Done**

- **Decline evidence on `payments`** (migration `0022_payment_declines`):
  `decline_code` (raw gateway code, bounded to 50), `decline_class`
  (`soft | hard | no_retry`) and `decline_message` (bounded to 500), with a
  CHECK constraint and `(decline_class, created_at)` index. The class is stored
  separately from the code so a later policy change cannot rewrite history.
- **Classification and policy table** (`services/declines.py`): known
  Stripe/Razorpay codes map to a class; when Razorpay reports a generic
  `BAD_REQUEST_ERROR`/`payment_failed`, the description text is scanned for
  hints. Unrecognised but present reasons are **hard**, never soft; a missing
  reason (for example an expired Payment Link) is not a decline and gets no
  class. `POLICY_VERSION` marks the table; soft retries in 2 days, hard asks
  for a new method first, no_retry stops and routes to support.
- **Webhook normalisation carries the reason**: Razorpay from
  `error_code`/`error_reason`/`error_description`, Stripe from
  `failure_code`/`failure_message` or a nested `last_payment_error`. The
  mock/chaos schema accepts the fields optionally, so existing drivers are
  unchanged.
- **Faithful persistence**: the reason is recorded once. A duplicate failure
  may fill a missing code but never overwrites the first; a later success
  keeps the decline fields as recovery evidence.
- **Recovery report** (`services/recovery.py`,
  `GET /admin/payments/decline-recovery`): declines grouped by class and top
  code, recovered attempts, rate, median days, and an explicitly
  observational dunning split (after a notice vs not). Measurement is
  event-level; legacy failures with no reason are reported as `unknown`, not
  dropped. The response carries `policy_version` and a non-causal note.
- **Class-aware notices** (`services/dunning.py`): reminder and final notice
  carry the guidance for the newest decline reason on the invoice, fetched in
  one set-based query per run. Suspension is excluded because it is about
  access ending. The ladder cadence (`0,3,7,10`) is unchanged: only copy is
  class-aware.
- **Observability**: `bl_payment_declines_total{gateway,decline_class,code}`
  (known codes only, else `other`),
  `bl_dunning_decline_notices_total{decline_class,kind}`, and
  `bl_decline_recovery_rate{window,decline_class}` with a zero series for
  every class, each in its own failure-isolated block.
- **Copilot and UI**: a seventh read-only tool `decline_recovery`, routed by
  "declin", "retry", "dunning" and "recover", plus a "Decline recovery"
  section on the admin intelligence page showing class rate, median days and
  the observed split. The note is rendered verbatim.
- **Typing cleanup**: `DunningAttempt.created_at` is now `Mapped[datetime]`,
  which removed a cast in the forecast service.

**Verification (measured)**

- **527 backend tests pass** (up from 475 at the Phase 64 close), coverage
  **94.24%** against the 92% gate; `ruff` clean; `mypy` clean (124 source
  files).
- Frontend `tsc -b` clean and vitest **31/31**.
- Migration `0022_payment_declines` applies, reverts to `0021_churn_risk` and
  re-applies cleanly on a scratch Postgres 16 database.
- Recovery was exercised with in-place recovery (failed then succeeded on the
  same link), a separate later payment, a recovery outside the window, a
  no-retry decline with no recovery, and a legacy failure with no reason.

**Known issues**

- **No automatic retries.** The platform stores no card credentials, so it
  cannot charge off-session. The policy is advisory plus message selection
  plus measurement; real automated retries need gateway-side subscriptions or
  a card vault.
- **Recovery is observational, not causal.** There is no control group; the
  dunning split is a signal, never lift. Event-level counting means two
  declines on one invoice can both be followed by a single success.
- **The mapping is hand-set and versioned, not learned.** Unknown reasons are
  hard by design, which may ask some customers for a new method unnecessarily.
  Generic gateway codes depend on the message text hint list.
- **The ladder cadence is unchanged.** Only the copy is class-aware; a soft
  decline does not accelerate or add a step.
- **No chargeback or fraud linkage.** Decline codes are not reconciled with
  disputes, and there is no fraud scoring (DECISIONS-071).
- **No retry-timing model.** The 2-day soft retry is a fixed policy, not a
  learned optimum; timing optimisation remains future work.

**Next**

- Phase 66: forecast v2 with plan-change history and a backtest harness.
- Phase 67: copilot actions with explicit confirmation and an audit trail.
- Phase 68: usage-based pricing on the Phase 63 facts.
- Phase 69: train on the churn snapshots plus outcomes, require a time-based
  split and a precision@k win over the Phase 64 rule before serving.

---

## Phase 66 - Plan-change history, forecast v2 and a measured backtest (2026-12-03)

**Status**: Done. The forecast keeps its mechanical base but can now show what
actually changed, offer a separately-labelled run-rate scenario once the
history is worth reading, and score its dunning-recovery input on a later
window. Forecasting moves from ~5/10 to ~6.5/10: the projection itself is
still mechanical and still not backtested, and no model is served. Rationale
in DECISIONS-075.

**Done**

- **`subscription_plan_changes`** (migration `0023_plan_change_history`): one
  immutable row per committed plan change, written in the same transaction as
  the subscription update. It stores the from/to plan, price, unit amount and
  quantity, the currency, the **monthly-normalised** MRR delta, the change
  kind (`upgrade | downgrade | lateral`), the proration invoice and the actor.
  The monthly normalisation means a monthly <-> yearly move cannot masquerade
  as a giant upgrade. Rows are append-only with no update/delete path;
  `subscriptions` remains the audited source of truth.
- **Unconditional write**: the existing `subscription.plan_changed` webhook
  event is skipped entirely when the customer has no active endpoint, so it
  was never a history. The new row is written regardless; a test asserts the
  table is populated while zero webhook events exist.
- **`GET /subscriptions/{id}/plan-changes`**: oldest-first history behind the
  existing subscription access check, so owners see their own and staff see
  all, and another customer gets a 404/403 rather than data.
- **Forecast v2** (`services/forecast_service.py`): the report gains
  `plan_change_activity` with 30- and 90-day windows (upgrade, downgrade and
  lateral counts plus the net MRR delta per currency), the history coverage in
  days and the first change timestamp.
- **Gated run-rate scenario**: a separate `run_rate_scenario_by_currency` per
  horizon repeats the observed 90-day net delta. It is `null` until there are
  at least **90 days** of history and **10 changes**, and the reason is
  returned instead. It is explicitly not part of the base projection; the
  unrounded net is used so display rounding cannot accumulate across horizons,
  and a negative run-rate is floored at zero MRR.
- **Backtest harness** (`services/forecast_backtest.py`,
  `GET /admin/forecast/backtest`): fits the per-step dunning-recovery rate on
  an older train window, scores it on a later test window whose 30-day outcome
  is fully resolved, and reports the Brier score next to a baseline that
  always predicts the overall train rate. A step unseen in train falls back to
  that overall rate rather than a fake zero. Scores are withheld below **20
  train** and **10 test** attempts, with the reason returned; windows are
  bounded query parameters. The report states that dunning step is not
  randomised, so a lower Brier score is association, not lift, and that the
  MRR projection is not what is being scored.
- **Typed schemas and UI**: the response models cover the new blocks; the admin
  intelligence page prints the 30-day plan-change counts and net delta, shows
  the run-rate scenario with its assumption when available, and otherwise
  states that it is withheld with the reason.

**Verification (measured)**

- **546 backend tests pass** (up from 527 at the Phase 65 close), coverage
  **94.45%** against the 92% gate; `ruff` clean; `mypy` clean (127 source
  files).
- Frontend `tsc -b` clean and vitest **32/32** (a new test covers the
  available run-rate path; the existing forecast test asserts the withheld
  reason).
- Migration `0023_plan_change_history` applies, reverts to
  `0022_payment_declines` and re-applies cleanly on a scratch Postgres 16
  database.
- 19 new backend tests: 7 plan-change history (upgrade/downgrade deltas,
  proration linkage, preview and rejected no-ops, ordering, no-webhook
  independence), 3 forecast v2 (empty, gated-available with hand-computed
  30/60/90 scenarios, long-but-sparse), and 9 backtest (insufficient path, a
  hand-computed 20/12 matrix at Brier 0.195 vs baseline 0.2225, unseen-step
  fallback, auth and window validation).

**Known issues**

- **History starts now.** Rows written before `0023` are gone except the
  current plan, so the run-rate gate stays closed for 90 days after deploy.
  There is no backfill from audit logs, and no synthetic history is invented.
- **Quantity-only changes are not recorded.** `PATCH /subscriptions/{id}`
  changes quantity without a proration or a history row; only plan changes
  through `POST /subscriptions/{id}/plan-change` are captured.
- **The MRR projection is not backtested.** The platform never stored past
  projections and `cancel_at_period_end` is current state, not a historical
  schedule. Only the dunning-recovery input is scored.
- **The backtest is association, not lift.** Dunning step is not randomised;
  later steps select older, harder invoices. It is one time-based split, not
  walk-forward, and Brier score is a probability metric, not a decision-
  threshold metric.
- **The run-rate assumes stationarity.** It repeats one 90-day net delta; it
  has no seasonality, no per-plan hazard and no contraction model.
- **Still no trained model** (DECISIONS-071). The scenario and the rule remain
  deterministic, explainable arithmetic.

**Next**

- Phase 67: copilot actions with explicit confirmation and an audit trail.
- Phase 68: usage-based pricing on the Phase 63 facts.
- Phase 69: train on the churn snapshots plus outcomes, require a time-based
  split and a precision@k win over the Phase 64 rule before serving.

---

## Phase 67 - Human-confirmed copilot actions with a recorded decision (2026-12-03)

**Status**: Done. The copilot feature area gains its first mutation path, and
it is deliberately two-step: a staff member proposes a whitelisted action,
then a human confirms it. The read-only copilot and its `READ ONLY`
transaction are untouched. Workflow automation moves from ~3/10 to ~5/10:
there is now an auditable human-in-the-loop action path, but the action set is
two subscription lifecycle verbs and nothing is scheduled or triggered.
Rationale in DECISIONS-076.

**Done**

- **`copilot_action_proposals`** (migration `0024_copilot_actions`): the
  action, its validated JSONB arguments, a human-readable summary, the
  status, the proposer, the TTL, the decider and the result. A CHECK limits
  the action to `pause_subscription | resume_subscription` and the stored
  status to `proposed | confirmed | cancelled`. Rows are never deleted.
- **Propose is inert**: `POST /admin/copilot/actions/propose` validates the
  action and its typed arguments, loads the subscription through the existing
  access check, and fails early with the state machine's own rule if the
  transition is impossible. It writes only the proposal; the subscription is
  untouched.
- **Confirm executes once**: `POST /admin/copilot/actions/{id}/confirm` locks
  the proposal row, rejects anything that is not still pending and unexpired,
  then calls the existing `SubscriptionService.pause`/`resume` with the
  *confirming* actor. Every existing permission, state-machine, invoice and
  audit rule therefore still applies. A second confirm is a 409.
- **Cancel is inert**: `POST /admin/copilot/actions/{id}/cancel` closes the
  proposal without touching the subscription; confirm after cancel is a 409.
- **Expiry is derived, not rewritten**: an unconfirmed proposal past its TTL
  (15 minutes by default, 1-60 configurable) is reported as `expired` and
  cannot be confirmed. The stored row keeps its original status and
  timestamps, so a cleanup path cannot rewrite the history.
- **The summary states the consequence**: pause says service stops
  immediately and can be resumed later; resume says either that the paid
  period continues with no invoice, or that the period ended and resuming
  starts a new period and issues an invoice now.
- **Two audit records, deliberately separate**: the proposal row records who
  proposed and who decided, when, with what arguments and result; the
  subscription change itself is recorded by the existing database trigger in
  `audit_logs` with the confirming actor. A test asserts the trigger row and
  its actor.
- **Metrics**: `bl_copilot_action_proposals_total{action}` and
  `bl_copilot_action_decisions_total{action,decision}`.
- **Admin UI**: an "Action proposals" section on the intelligence page with a
  subscription-id input, a pause/resume selector, a Propose button, and
  Confirm/Cancel buttons on pending rows. The page states that proposing is
  inert and that proposals expire.

**Verification (measured)**

- **556 backend tests pass** (up from 546 at the Phase 66 close), coverage
  **94.59%** against the 92% gate; `ruff` clean; `mypy` clean (129 source
  files).
- Frontend `tsc -b` clean and vitest **34/34** (two new tests: confirming a
  proposal, and proposing a resume with the typed body).
- Migration `0024_copilot_actions` applies, reverts to
  `0023_plan_change_history` and re-applies cleanly on a scratch Postgres 16
  database.
- 10 new backend tests: auth/role gates, inert propose, confirm + audit row +
  actor, single use, cancel terminality, derived expiry (including the stored
  row staying `proposed`), unknown action/arguments/target, an invalid state
  transition at propose time, resume with and without an elapsed period (the
  latter asserting a new invoice).

**Known issues**

- **Only two actions.** Pause and resume ship; refunds, discounts, retries,
  cancellations, invoice actions and bulk actions do not. The whitelist is the
  product boundary, not a model's choice.
- **Proposals are human-authored.** The LLM provider still only sees the
  read-only tools; it cannot create, confirm or execute a proposal. The
  endpoints are the only action path.
- **No maker-checker separation.** Any staff member can confirm any proposal,
  including their own; there is no separate approver role or amount threshold.
- **No notification.** The proposer must return to the page; nothing emails or
  pings an approver.
- **A failed confirmation leaves the proposal pending.** If the subscription
  changed state between propose and confirm, the 409 is returned and the row
  stays `proposed` until expiry; no failure row is stored, because the request
  transaction rolls back by design.
- **Expiry is not a job.** There is no cleanup worker; an expired row is
  simply reported as expired and refuses confirmation.
- **The proposal table is not in `AUDITED_TABLES`.** Its own columns are the
  proposal audit record; the mutation it causes is audited by the
  business-table trigger. There is no trigger preventing a direct UPDATE of a
  proposal row.
- **No undo endpoint.** The inverse action can be proposed and confirmed, but
  it is a new decision, not a revert.

**Next**

- Phase 68: usage-based pricing on the Phase 63 facts.
- Phase 69: train on the churn snapshots plus outcomes, require a time-based
  split and a precision@k win over the Phase 64 rule before serving.

---

## Phase 68 - Usage-based pricing: arrears invoicing on the Phase 63 facts (2026-12-04)

**Status**: Done. Metered usage can now be priced, previewed and invoiced.
Dynamic pricing/CPQ moves from ~3/10 to ~6/10: a plan can carry per-metric
metered prices with a free allowance, customers can preview the current
period, and closed periods produce real usage invoices. It is still a simple
linear per-unit model: no tiers, no volume discounts, no commitment or
overage bands, and no UI to edit an existing price (only create/archive).
Rationale in DECISIONS-077.

**Done**

- **`usage_prices`** (migration `0025_usage_pricing`): one row per
  plan/currency/metric, with `unit_amount_minor` per single unit and a
  per-period `included_quantity`. Effective-dated by `created_at` /
  `archived_at`; the price in force at the **period start** governs the whole
  period, so a mid-period change applies next period and an archived price
  still governs periods that started before it was archived.
- **`usage_charges`**: one row per billed `(subscription, metric,
  period_start, period_end)`, carrying the quantity, allowance, billable
  quantity, unit and amount plus the price id and invoice id. A unique
  constraint makes a closed window bill exactly once; the renewal path also
  holds the subscription row lock it already took.
- **Arrears billing** (`bill_usage_period`): metered usage is invoiced for the
  period that just closed, at renewal, at a scheduled cancellation, at an
  immediate cancellation (elapsed part of the period) and at resume after the
  period elapsed while paused. Usage is not billed at pause. Only a positive
  billable amount produces a line and a charge, so usage inside the allowance
  produces nothing.
- **Invoice shape**: invoices gain `kind` (`subscription | proration | usage`);
  line items gain a nullable `metric_key` and `quantity` widened to
  `BigInteger`. Existing subscription and proration invoices are unchanged
  apart from the kind tag. Invoice documents snapshot `metric_key`.
- **Estimate**: `GET /subscriptions/{id}/usage/estimate` returns the
  current-period subtotal **before discounts and tax**, and explicitly lists
  unpriced metrics instead of silently dropping them.
- **Catalog API/UI**: create/list/archive usage prices per plan; the admin
  catalog shows a metered column, a create form and an archive action. The
  customer subscriptions page shows the current period's estimated metered
  subtotal with unpriced metrics called out.

**Verification (measured)**

- **572 backend tests pass** (up from 556 at the Phase 67 close), coverage
  **94.70%** against the 92% gate; `ruff` clean; `mypy` clean (131 source
  files).
- Frontend `tsc -b` clean and vitest **37/37** (three new catalog tests: list
  with allowance, create POST body, archive).
- Migration `0025_usage_pricing` applies, reverts to `0024_copilot_actions`
  and re-applies cleanly on a scratch Postgres 16 database.
- 16 new backend tests: price CRUD/auth/validation, estimate/allowance/unpriced
  metrics, renewal arrears, window idempotency, free tier, no price,
  multi-metric, price-effective-at-start, archived price, scheduled cancel,
  immediate cancel, resume after the period elapsed, and the tax/discount path.

**Known issues**

- **Linear pricing only.** One unit price per metric with one flat allowance;
  no tiers, volume breaks, seat-plus-usage bundles, commitments, overage
  bands, or minimums. Dynamic/optimised pricing is not here.
- **No overlap-aware billing.** A window is billed only if the call site's
  window is disjoint; the engine trusts disjoint call sites rather than
  detecting overlaps. A pathological overlapping caller could double-bill
  disjoint sub-windows.
- **Paused-forever usage can go unbilled.** Usage accrued in a period that
  ends while a subscription stays paused is billed only when it is cancelled
  or resumed; there is no background job to close it.
- **Estimate is a subtotal.** It excludes discounts and tax, and it is a
  point-in-time projection, not a reservation; concurrent usage after the
  estimate is not reflected.
- **No price editing.** A price is created or archived; changing the number
  means a new row. There is no admin UI for effective-dated edits or for
  deleting a price that was never used.
- **Usage is billed in arrears, not at ingest.** A period's usage is invoiced
  only when the period closes through one of the four paths above; a missed
  close is not retried automatically.
- **Currency is the subscription's.** Metered prices are resolved by the
  subscription currency; there is no FX or per-metric currency override.

**Next**

- Phase 69: train on the churn snapshots plus outcomes, require a time-based
  split and a precision@k win over the Phase 64 rule before serving.

---

## Phase 69 - Churn model evaluation gate: time split, precision@k, no serving (2026-12-04)

**Status**: Done as an **evaluation gate**, not a deployed model. The Phase 64
rule is still the only score users see. The new service builds a labelled
dataset from persisted snapshots and subscription lifetimes, splits it by date,
fits a small deterministic logistic regression on the earlier window, and
compares its precision@k with the rule on the later window. Churn moves from
~5/10 to ~7/10: there is now a real, tested path from snapshots to a measured
model decision, but no production telemetry, no model serving and no
retraining loop. Rationale in DECISIONS-078.

**Done**

- **Dataset from snapshots + outcomes.** `ChurnEvaluationService` joins each
  `churn_risk_snapshots` row to a label derived from the customer's
  subscriptions: churned means no subscription was live at
  `snapshot_date + horizon_days`. Only snapshots whose outcome window has fully
  elapsed are eligible, so no label is guessed.
- **Time split, never random.** Earlier snapshot days train; later snapshot
  days test. The report exposes both windows and the split date.
- **Rule baseline.** The test set is ranked by the stored Phase 64 score and
  scored with precision@k (top 10% by default). This is the number a model has
  to beat.
- **Deterministic model.** A five-feature logistic regression (score plus the
  four signal points) is fitted in-process with zero initialisation, fixed
  iterations and L2, then ranked on the same test set. It is never persisted,
  never used by scoring, invoicing or actions.
- **Guards.** Fewer than 20 train or 10 test snapshots, or a single class in
  either window, withholds both precision numbers and refuses promotion.
- **Promotion is a recommendation.** `promotion_recommended` is true only when
  the model beats the rule by at least 0.05 precision@k on this split.
  `served` is always false; wiring a model in is a separate decision that also
  needs real production telemetry and monitoring.
- **Admin surface.** `GET /admin/churn-risk/evaluation` and a panel on the
  intelligence page show the windows, both precision@k values, the improvement
  and the "served: no" statement.

**Verification (measured)**

- **579 backend tests pass** (up from 572 at the Phase 68 close), coverage
  **94.68%** against the 92% gate; `ruff` clean; `mypy` clean (132 source
  files).
- Frontend `tsc -b` clean and vitest **38/38** (one new evaluation-panel test).
- No migration: the phase reads existing snapshots and subscriptions.
- 7 new backend tests: time split and label derivation, a rule-hostile dataset
  where the model wins precision@k, a replacement subscription created after
  the horizon (still churned) and before it (retained), the insufficient-data
  guards, and endpoint auth/parameter validation.

**Known issues**

- **No production data.** The evaluation runs on whatever snapshots exist. A
  fresh or synthetic database has too little history, so the report is often
  withheld; a synthetic seed can make either side win by noise.
- **The model is not served.** The rule remains the live score. Promotion is a
  recommendation, not an automatic switch, and there is no artifact registry,
  retraining schedule or drift monitor.
- **Five snapshot features only.** The model sees the score and the four
  signal points, not raw invoice, payment or usage history, so it can reweight
  the existing signals but cannot discover a new one.
- **Label limits.** A snapshot exists only while the customer held a live
  subscription, and the label is derived from timestamps rather than
  historical status transitions; a past pause is not observable. Replacement
  subscriptions count, which is customer-level churn by design.
- **Not a causal claim.** Beating the rule on a held-out window is association
  on this data, not proof that acting on the model improves retention.
- **No UI for the coefficient table.** The report returns coefficients, but the
  panel shows only the comparison.

**Next**

- Phase 70: make the churn evaluation operable: persist evaluation runs, add a
  drift/coverage check, and require a documented promotion review before any
  model output can affect a score.

## Phase 70 - Operable churn evaluation: stored runs, coverage/drift, promotion review (2026-12-04)

**Status**: Done as an **operability and review layer** on the Phase 69 gate.
Phase 69 could measure a model but forgot the result immediately: no one could
see yesterday's evaluation, and no one could record what the team decided. This
phase stores each run as an immutable report, adds coverage and train/test
drift warnings, and records exactly one terminal human decision per run. It
still does not serve a model. Churn moves from ~7/10 to ~8/10: the evaluation is
now reproducible and reviewable, but there is no scheduler, no artifact
registry and no production monitoring. Rationale in DECISIONS-079.

**Done**

- **Stored runs.** `POST /admin/churn-risk/evaluation/runs` evaluates now and
  writes a `churn_evaluation_runs` row: headline columns (windows, samples,
  precision@k, promotion flag) plus the full report as JSONB. The stored report
  is what was measured, even if the evaluation code later changes.
- **Coverage warning.** Each report compares the requested day window with the
  days that actually have a snapshot and lists the customer count and latest
  snapshot date. `warning` is true below 0.5 coverage, so a thin seed cannot
  look like a complete evaluation.
- **Drift warning.** Each report compares the train and test populations: mean
  score, churn rate and maximum tier-share delta. Drift is flagged when the
  score mean moves more than 15 points, the churn rate more than 0.15, or a
  tier share more than 0.25. This is a blunt operator warning, not a
  statistical test.
- **One terminal review.** `POST /admin/churn-risk/evaluation/runs/{id}/review`
  records `promote`, `hold` or `reject` with an optional note and the reviewer.
  A unique constraint allows one review per run, so a later reviewer cannot
  silently overwrite an earlier decision. `promote` is allowed only when the
  run is sufficient and `promotion_recommended`; `hold` and `reject` are always
  allowed.
- **Serving is unchanged.** A review records a recommendation. `served` is
  copied from the report (false today) and is never flipped by a review.
- **Read surface.** Staff can list and read runs; only admins can review. The
  intelligence page shows coverage/drift, a persist button, recent runs and
  role-aware review controls.
- **Counters.** `bl_churn_evaluation_runs_total` and
  `bl_churn_promotion_reviews_total{decision}`.
- **Migration.** `0026_churn_evaluation_runs` adds both tables, their indexes
  and the check constraints; it reverts to `0025_usage_pricing` cleanly.

**Verification (measured)**

- **586 backend tests pass** (up from 579 at the Phase 69 close), coverage
  **94.83%** against the 92% gate; `ruff` clean; `mypy` clean (134 source
  files).
- Frontend `tsc -b` clean and vitest **41/41** (three new tests: coverage/drift,
  persist, hold review).
- Migration `0026_churn_evaluation_runs` applied, reverted to
  `0025_usage_pricing`, and re-applied on a scratch database.
- 7 new backend tests: persist and read-back with coverage/drift, insufficient
  run cannot be promoted but can be held, recommended run can be promoted
  without changing `served`, role gating, missing run 404, invalid decision and
  overlong note validation, and out-of-range windows.

**Known issues**

- **No scheduler.** Runs are persisted only when someone presses the button.
  Nothing evaluates nightly or alerts when drift appears.
- **Drift is a threshold, not a test.** The 15/0.15/0.25 cut-offs are
  deliberately blunt; a small synthetic dataset can cross them by noise. The
  report says so in its warning text.
- **Coverage is day-level.** It measures whether a day has any snapshot, not
  whether every live customer was snapshotted that day. A complete-looking day
  can still miss customers.
- **A review is terminal.** There is no amend or withdraw path; a wrong
  decision needs a new run. This is deliberate (one auditable decision) but
  operationally rigid.
- **Promotion still serves nothing.** No model artifact, no scoring change, no
  rollback story. Turning a review into a live model remains a separate,
  reviewed code change.
- **The full report is stored twice.** Headline columns duplicate fields that
  also live in the JSONB report; the duplication is intentional for listing and
  alerting, but the two must be kept consistent by the service.
- **The new tables are not in `AUDITED_TABLES`.** Each row is its own
  measurement or decision record, like the copilot proposal table; the generic
  business-table trigger is not attached.
- **No production data.** As in Phase 69, a fresh or synthetic database often
  produces a withheld run, and one window is not evidence of lift.

**Next**

- Operate the gate in a real deployment: schedule runs, alert on a coverage
  warning or a drift flag, and keep the review trail. Only then decide whether
  a promoted model should replace the rule, with a monitoring and rollback
  plan.
## Phase 71 - Operate the churn gate: scheduled runs, per-customer coverage, drift tests, alerts (2026-12-05)

**Status**: Done as an **operational layer** on the Phase 69/70 gate. Phase 70
could store and review a run, but only when an admin pressed a button, and its
coverage warning was day-level: one snapshot made a day look complete even if
most live customers were missing. This phase makes the gate run itself, measures
coverage honestly per customer-day, replaces the blunt drift threshold with
significance tests alongside effect sizes, and exposes the result to Prometheus
with alerts. It still does not serve a model. Churn moves from ~8/10 to ~9/10:
the evaluation now has a history, an honest completeness measure and an
operational signal, but there is still no served artifact, rollback or
production telemetry. Rationale in DECISIONS-080.

**Done**

- **Scheduled daily runs.** After the daily churn snapshot, the worker calls
  `ChurnEvaluationRunService.maybe_persist_daily`. It stores at most one run per
  UTC day: the day check runs before the evaluation, so the minute-by-minute
  worker does not recompute it. `CHURN_EVALUATION_DAILY_ENABLED` (default true)
  disables the schedule. An insufficient run is still stored, because the
  history is how an operator sees coverage improve.
- **Per-customer coverage.** The report keeps the Phase 70 day ratio and adds
  `customer_days_expected`, `customer_days_present` and
  `customer_coverage_ratio`: for each day in the window, how many customers
  with a live subscription had a snapshot that day. The sample builder now
  loads every subscription created before the window end, not only customers
  who already have a snapshot, so a missed customer is visible. The warning
  fires when either ratio is below 0.5.
- **Statistical drift.** The report adds a pooled two-proportion z-test for the
  churn rate and a two-sample z-test for the mean score, with p-values and a
  stated method. Drift is flagged only when a test is significant (p < 0.05)
  **and** the effect is meaningful (0.05 churn-rate points, 5 score points or
  0.10 tier-share movement), or when the Phase 70 large-effect fallback is
  exceeded. A p-value alone is not drift.
- **Metrics.** `/metrics` emits the latest stored run and review backlog as
  DB-derived gauges: runs total, pending reviews, latest run timestamp and age,
  day and customer coverage, drift, promotion recommendation and insufficient
  flag. They are omitted when no run exists, so "never evaluated" is
  distinguishable from "evaluated and healthy".
- **Alerts.** A new `brightloop-intelligence` group warns when no run has ever
  been stored (72 h), the latest run is older than 48 h, customer coverage is
  below 50%, drift is flagged, or a run has waited 24 h for a review. These are
  informational/warning rules; they never page and never change a live score.
- **Legacy runs stay readable.** Runs persisted before this phase lack the new
  coverage and p-value fields. Those fields are nullable in the response and
  the UI shows "n/a" or "not measured in this run" instead of inventing a
  number or failing validation.
- **UI.** The intelligence page shows day coverage, customer coverage and
  drift tests side by side, prints the p-values and method, and shows customer
  coverage in the recent-runs list.

**Verification (measured)**

- **592 backend tests pass** (up from 586 at the Phase 70 close), coverage
  **94.82%** against the 92% gate; `ruff` clean; `mypy` clean (134 source
  files).
- Frontend `tsc -b` clean and vitest **41/41**.
- `promtool check rules` accepts `infra/monitoring/alerts.yml`: 22 rules, 5 in
  the new intelligence group.
- No migration: the phase reads existing snapshots, subscriptions, runs and
  reviews.
- 6 new backend tests: per-customer coverage with a live customer that has no
  snapshot, drift on a clearly shifted window and on identical windows,
  `maybe_persist_daily` once-per-day behaviour, a full worker cycle storing
  exactly one run, the new metrics gauges, and a legacy Phase 70 run still
  listing with null Phase 71 fields.

**Known issues**

- **Single-worker assumption.** The once-per-day check is a query, not a
  database constraint. Two worker replicas could both pass the check and store
  two runs for the same day. The shipped deployment runs one worker; a
  multi-replica deployment needs a unique constraint or an advisory lock.
- **Normal approximation.** The drift p-values use a normal approximation, not
  an exact test, and there is no multiple-comparison correction. Small windows
  are guarded by the sample minimums, but a p-value near 0.05 should be read as
  a prompt to look, not a verdict.
- **Coverage still depends on timestamps.** Customer-day coverage uses
  `created_at`, `canceled_at` and period timestamps, so a historical pause is
  invisible, the same label limitation as Phase 69. Coverage is also computed
  in memory per run (days x subscriptions); it is fine at demo scale, not tuned
  for a large tenant.
- **Alerts depend on the scrape.** The missing-run alert uses
  `absent_over_time`, so it fires after 72 h even when the feature is
  deliberately disabled. Treat it as a reminder, not a paging signal.
- **Still not served.** No model artifact, no scoring change, no rollback. A
  review remains terminal, the full report is still duplicated into headline
  columns, and the run/review tables remain outside `AUDITED_TABLES`.
- **No production data.** A synthetic seed still makes either side win by
  noise; the daily history is evidence of operation, not evidence of lift.

**Next**

- Decide whether a promoted model should replace the rule, with a real
  artifact, a rollback plan and production telemetry. Until then the Phase 64
  rule remains the live score and the evaluation remains advice.

## Phase 72 - Close the gate's engineering gaps: database day claim, exact drift, audited runs, amendable reviews (2026-12-06)

**Status**: Done as **engineering hardening** of the Phase 69-71 gate. It fixes
the four gaps Phase 71 documented rather than living with them: the daily
guarantee is now a database claim, drift uses exact tests with a
multiple-comparison correction, the run/review tables are audited, and a wrong
review can be corrected without erasing it. It still does not serve a model.
Rationale in DECISIONS-081.

**Done**

- **Database-enforced once-per-day.** New `churn_evaluation_day_locks` table
  with `day` as the primary key. `maybe_persist_daily` claims the UTC day with
  `INSERT ... ON CONFLICT DO NOTHING ... RETURNING`, then evaluates and stores
  the run in the same transaction. A second worker replica gets no claim and
  stores nothing; a failed evaluation rolls the claim back and the next cycle
  retries. Manual API runs bypass the claim by design.
- **Exact drift statistics.** `_drift` now uses a two-sided Fisher exact test
  for the churn-rate 2x2 table (pooled two-proportion z fallback above 5,000
  total rows) and Welch's t-test for the mean score, computed through the
  regularized incomplete beta function. Both raw p-values are Holm-Bonferroni
  adjusted for the two comparisons, and the drift flag uses the adjusted
  values while still requiring a meaningful effect or the large-effect
  fallback. The report adds `score_mean_p_adjusted`,
  `churn_rate_p_adjusted` and `p_value_adjustment`; older runs stay readable
  with `null`.
- **Audited gate.** `churn_evaluation_runs` and `churn_promotion_reviews` are
  now in `AUDITED_TABLES`; migration `0028_audit_churn_eval` installs the
  existing row-change trigger on both. Every run and review insert is written
  to `audit_logs` inside the business transaction, alongside the money tables.
- **Append-only review amendments.** New
  `churn_promotion_review_amendments` table and admin-only
  `POST /churn-risk/evaluation/runs/{run_id}/review/amendments`. The original
  review is never edited; the latest amendment is the `effective_decision`, and
  `review_history` returns the review plus every amendment with reviewer and
  note. `promote` is still gated on the run's evidence, the initial review is
  still one per run, and `bl_churn_promotion_amendments_total` counts
  amendments by decision.
- **UI.** The intelligence page shows raw and adjusted drift p-values, the
  effective decision, the review/amendment history, and "Amend to
  promote/hold/reject" controls for an already-reviewed run. The promote
  amendment is disabled unless the run is sufficient and beat the rule.
- **Migrations.** `0027_churn_eval_day_locks`, `0028_audit_churn_eval` and
  `0029_review_amendments`, chained after `0026_churn_evaluation_runs`.

**Verification (measured)**

- **599 backend tests pass** (up from 592 at the Phase 71 close), coverage
  **94.24%** against the 92% gate; `ruff` clean; `mypy` clean (134 source
  files).
- Frontend `tsc -b` clean; vitest **42/42** (one new amendment test).
- Migrations `0027`-`0029` apply, revert to `0026_churn_evaluation_runs`, and
  re-apply on the `brightloop_mig_check` scratch database; the two audit
  triggers and both new tables are present.
- New backend tests: Fisher/Welch/Holm unit values, the shifted/identical
  drift windows with adjusted p-values, the database day claim blocking a
  second worker, amendment history with the original review unchanged,
  amendment promotion-gate enforcement, the requires-a-review guard, amendment
  role gating, and audit rows for run and review inserts.

**Known issues**

- **Still not served.** No model artifact, no scoring change, no rollback. The
  Phase 64 rule remains the live score and `served` stays false.
- **Coverage still infers pauses.** Customer-day coverage still derives
  liveness from `created_at`, `canceled_at` and period timestamps, so a
  historical pause is invisible.
- **Report duplication remains.** The full JSONB report is still copied into
  headline columns for query convenience; the two can drift only if a future
  writer bypasses the service.
- **No production evidence.** The synthetic seed still makes either side win by
  noise; the daily history is evidence of operation, not of retention lift.
- **Amendments are not separately audited.** The amendment row is itself the
  immutable record and there is no update/delete route, so the audit trigger is
  on the run and initial review tables only.

## Phase 73 - Bill every usage segment under the right plan, close paused periods, record quantity changes (2026-12-06)

**Status**: Done as **billing-correctness hardening**. Phase 68 priced metered
usage in arrears but only for the exact `[current_period_start,
current_period_end)` window. A plan change mid-period either priced the old
segment under the new plan or skipped it entirely, a subscription paused
forever never closed its final window, and a quantity-only change updated the
column without leaving history. This phase adds a usage cursor, closes exactly
one segment per lifecycle event, and records quantity changes. Rationale in
DECISIONS-082.

**Done**

- **Usage cursor.** `subscriptions.usage_period_start` is the first instant of
  metered usage not yet billed. `bill_open_usage` closes
  `[usage_period_start, until)` under the plan currently on the subscription
  and advances the cursor to `until`, even when nothing was billable. A closed
  segment can therefore never overlap or be visited twice.
- **Plan changes bill the old segment first.** `change_plan` closes the
  old-plan segment at the change instant under the old plan and prices, then
  switches the plan and starts the new segment at the same instant. The old
  plan's usage is no longer lost or mispriced.
- **Lifecycle closure is uniform.** Renewal, scheduled cancellation, immediate
  cancellation, resume after an elapsed paused period and the new paused-forever
  step all use the cursor. The worker step (2b) closes a paused subscription's
  final usage window once; a later resume starts a new period and cannot bill
  the old window again.
- **Trial usage is not back-billed.** When a trial activates, the cursor moves
  to the trial end just like the billing period, preserving the prepaid
  policy.
- **Quantity-only history.** `change_quantity` now writes a
  `subscription_plan_changes` row with the same from/to plan and price and the
  changed quantity, so seat growth/contraction is visible to the forecast and
  analytics. A no-op quantity change writes nothing.
- **Estimate follows the cursor.** The usage estimate starts at the first
  unbilled instant instead of the period start, so it cannot re-count usage
  that a plan change or cancellation already invoiced.
- **Migration.** `0030_usage_period_cursor` adds the nullable cursor and
  backfills existing subscriptions to `COALESCE(current_period_start,
  created_at)`.

**Verification (measured)**

- **603 backend tests pass**, coverage **94.64%**
  against the 92% gate; `ruff` clean; `mypy` clean (134 source files).
- New tests: a frozen-clock plan change bills two non-overlapping segments at
  the old and new unit prices; a paused-forever subscription's final usage
  window is closed once by the worker and a later resume does not re-bill it;
  a quantity-only change writes history with the correct monthly delta; a
  no-op quantity change writes none. Existing usage, plan-change, billing,
  cancellation and usage-API suites still pass.
- Migration `0030_usage_period_cursor` applies, reverts to
  `0029_review_amendments`, and re-applies on the `brightloop_mig_check`
  scratch database; the column is present.

**Known issues**

- **Still linear usage pricing.** No tiers, volume discounts, commitments,
  overage bands or minimums.
- **Closed empty segments leave no row.** A segment with no billable amount has
  nothing to invoice, so the cursor advances without a `usage_charges` row;
  usage events backdated after the close are not picked up.
- **No rollup table.** Aggregates are still computed at read time.
- **Product and platform gaps remain.** Entitlement enforcement is limited to
  the webhook surface since Phase 75; audit retention/archival and a served
  churn model are still absent; the admin audit page already exists. The Phase
  72 honest gaps are unchanged.

## Phase 74 - Freeze issued invoices and their lines in the database (2026-12-06)

**Status**: Done as **financial-integrity hardening**. Phase 56 froze
`billing_snapshot` in application code and rendered only that object, but a
direct SQL edit could still rewrite an issued invoice, its totals or a line
item. This phase moves the guarantee into PostgreSQL and gives GDPR erasure a
narrow, auditable exception. Rationale in DECISIONS-083.

**Done**

- **Invoices reject financial edits and deletes.** A `BEFORE UPDATE OR DELETE`
  trigger raises unless an update touches only the lifecycle/courtesy fields
  that payment, refund, void and dunning paths actually need: `status`,
  `amount_paid_minor`, `paid_at`, `voided_at`, `due_date`, `updated_at`.
  Everything else, including `number`, customer/subscription ids, currency,
  period bounds, subtotal/discount/tax/total, `kind` and `issued_at`, is
  frozen.
- **The snapshot is write-once.** `billing_snapshot` may be set while it is
  still `NULL` (issuance attaches it just after insert) and may be rewritten
  afterwards only when the transaction sets
  `app.invoice_snapshot_erasure = 'on'`. GDPR erasure sets that setting, strips
  the customer block to an anonymized one and leaves every financial field
  intact; the setting disappears with the transaction, so a later direct edit
  is refused again.
- **Line items are immutable.** `invoice_line_items` reject `UPDATE` and
  `DELETE`; refunds already create credit notes instead of editing the
  original lines.
- **Installed on every path.** The trigger DDL lives in
  `app/core/invoice_immutability.py`, is installed by the same
  `create_all` listener that installs the audit triggers, and is pinned in
  migration `0031_invoice_immutability`.
- **Legacy-corruption tests bypass explicitly.** The ledger-invariant test
  that simulates a corrupted total and the PDF test that simulates a
  pre-snapshot invoice now disable the trigger for that one statement, so the
  legacy-data checks keep their meaning instead of being silently prevented.

**Verification (measured)**

- **608 backend tests pass**, coverage **94.66%**
  against the 92% gate; `ruff` clean; `mypy` clean (135 source files).
- New tests assert that a direct total update, invoice delete and line-item
  update/delete all raise; that paying and voiding still work; that GDPR
  erasure changes only the customer block; and that the erasure opt-in does
  not leak to a later transaction.
- Existing payment, refund, dunning, ledger, PDF, usage and billing suites pass
  with the trigger installed.
- Migration `0031_invoice_immutability` applies, reverts to
  `0030_usage_period_cursor`, and re-applies on the `brightloop_mig_check`
  scratch database.

**Known issues**

- **`due_date` stays writable.** A full refund reopens an invoice with a fresh
  due date and the dunning clock is driven by it, so it is a courtesy field,
  not part of the frozen financial identity.
- **A database owner can disable the trigger.** That is already game over for
  any in-database guarantee; the test suite uses the escape hatch deliberately
  to simulate legacy data.
- **Historical rows are not re-checked.** The trigger protects future writes;
  it does not prove that every invoice already stored is internally
  consistent - the ledger invariant checker remains the tool for that.
- **Product and platform gaps remain.** Entitlement enforcement is limited to
  the webhook surface (Phase 75); audit retention/archival,
  observability/tracing and a served churn model are still absent; the Phase
  72/73 honest gaps are unchanged.

## Phase 75 - Enforce a plan feature on a shipped surface (2026-12-07)

**Status**: Done as **entitlement enforcement, one surface**. Entitlements
resolved from live subscriptions but no shipped product surface enforced them.
Phase 75 makes webhook endpoint creation respect a declared `webhooks` limit,
with an explicit legacy policy instead of a silent cutoff. Rationale in
DECISIONS-084.

**Done**

- **One enforcement primitive.**
  `EntitlementService.enforce_limit(customer_id, feature_key, current=...)`
  resolves only granting subscriptions (`trialing`, `active`, `past_due`),
  treats any `None` (unlimited) source as uncapped, otherwise applies the
  largest limit and raises `ConflictError` with
  `{feature_key, limit, current}`.
- **Webhook creation is enforced.** `WebhookService.create_endpoint` counts
  every endpoint the customer owns (active and inactive) and applies the
  `webhooks` limit before creating another. Counting inactive rows prevents a
  pause/reactivate trick from exceeding the cap.
- **Staff actions are enforced against the customer.** A staff member creating
  for a customer is checked against that customer's plan, not the staff
  account.
- **Downgrades are non-destructive.** Existing endpoints are never deleted;
  only new creation is refused. Customers keep the integrations they already
  configured.
- **Absence is documented as uncapped.** A plan that never declares
  `webhooks` keeps the surface open for customers who predate the feature
  table. This differs from resolution ("absence means not granted") and is
  stated in the service docstring, SCOPE and OPERATIONS rather than hidden.

**Verification (measured)**

- **615 backend tests pass**, coverage **94.79%**
  against the 92% gate; `ruff` clean; `mypy` clean (**135**
  source files).
- New tests cover: limit 1 permits the first endpoint and refuses the second;
  limit 0 refuses the first; `null` is unlimited; an absent key is uncapped;
  inactive endpoints still count; a downgrade keeps existing rows but blocks
  creation; staff creating for a customer is enforced.
- Existing webhook and entitlement suites pass with enforcement installed.

**Known issues**

- **Only one surface is enforced.** Usage quotas, seats, API access and other
  features remain descriptive; each needs its own surface and error semantics.
- **Limits are count-based.** `webhooks` counts endpoints, not deliveries or
  events, and no usage-period reset applies.
- **A stricter absence policy needs a backfill.** Treating an absent feature as
  "not granted" would cut off every existing plan that has no `webhooks` row;
  that requires a deliberate data migration, not a code default.
- **Other gaps remain.** Audit retention/archival, observability/tracing and a
  served churn model are still absent.

## Phase 76 - Sprint 1: P0 financial and security fixes (2026-12-08)

**Status**: Done as a **correctness hardening pass**, not a new product
surface. The fixes close bugs that could silently lose money or trust:
discounts outliving their eligibility, zero-value invoices entering dunning,
duplicate recurring invoices for one period, a wrong plan frozen on a
proration document, trial/usage billing disagreement, usage lost at
suspension, a refund cap that blocked fresh captures, sandbox gateways in
production, unverified SMTP TLS, and replayable webhook deliveries. Rationale
in DECISIONS-085.

**Done**

- **Discount eligibility is enforced on every invoice.** `discount_applies`
  rejects inactive, expired and over-redeemed rows; `compute_discount_minor`
  uses it for both quotes and invoices. Cap equality
  (`times_redeemed == max_redemptions`) still discounts the subscription that
  already consumed the cap; only an over-cap row is skipped defensively. The
  redemption counter now increments through a conditional
  `UPDATE ... RETURNING` that refuses past the cap, so two concurrent
  acceptances cannot over-redeem.
- **Zero-total invoices settle at issuance.** `write_invoice` writes `paid`,
  `amount_paid_minor = 0` and `paid_at = now` when `total_minor == 0`, and
  emits `invoice.paid` in addition to `invoice.created`. A fully discounted
  invoice can no longer sit open and be dunned.
- **Recurring invoice periods are unique in the database.** Migration `0032`
  adds partial unique index
  `uq_invoices_subscription_period(subscription_id, period_start, period_end)
  WHERE kind = 'subscription'`. Usage and proration invoices may share the
  period because the index is partial by kind.
- **Plan-change order is correct.** The old-plan usage segment is billed
  first, then the subscription's plan/price/unit/quantity are mutated, then
  the proration invoice is issued. Its immutable `billing_snapshot` now names
  the NEW plan, price and quantity that the charge pays for.
- **Trial usage is free everywhere.** Immediate cancellation during a trial
  advances the usage cursor without billing; scheduled cancellation at trial
  end likewise advances the cursor and issues no usage invoice. Natural trial
  end was already free.
- **Suspension bills usage before expiry.** The dunning suspend step calls
  `bill_open_usage(..., until=now)` before transitioning to `expired`; the
  ladder stats gained `usage_invoices` and `usage_charges`. Without this the
  terminal `expired` state left no later cycle to bill consumed usage.
- **Refund room is captured money, not lifetime refunds.** Over-refund checks
  use the sum of succeeded/refunded payment capacity (minus prior refunds per
  payment). An invoice reopens only when no `succeeded` payment remains, so a
  second legitimate capture can be refunded after an earlier full refund.
- **Sandbox gateways are dev/test only.** `get_gateway` refuses `mock` and
  `chaos` when `APP_ENV=production`. Production startup requires
  `GATEWAY_DEFAULT` to be `razorpay` or `stripe` and requires that gateway's
  credentials. Checkout `gateway` is now optional and resolves to
  `GATEWAY_DEFAULT`; the customer UI no longer hardcodes `mock`.
- **SMTP TLS is verified.** Both implicit TLS and `STARTTLS` pass an explicit
  `ssl.create_default_context()`, enabling certificate and hostname
  verification.
- **Webhook deliveries have a replay window.** The generic/mock gateway signs
  `"<timestamp>.<raw body>"` and the route requires `X-Webhook-Timestamp`.
  Razorpay keeps its body-only HMAC and the route requires
  `X-Razorpay-Timestamp`, checked against
  `WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS` (default 300s). Missing, malformed,
  stale and far-future timestamps are rejected.

**Verification (measured)**

- **645 backend tests pass** (30 new), coverage **94.90%** against the 92%
  gate; `ruff` clean; `mypy` clean (135 source files).
- **Frontend**: 42 vitest tests pass; `tsc -b` and `vite build` succeed;
  **20 Playwright e2e tests pass** against a freshly migrated and seeded
  `brightloop_e2e` database.
- New tests cover: deactivation/expiry/cap equality/over-cap discounting and
  the atomic counter; zero-total settle plus `invoice.paid`; no dunning of a
  settled invoice; recurring period uniqueness with other kinds allowed;
  proration snapshot of the new plan/quantity; free trial usage on immediate
  and scheduled cancellation; usage billed at suspension; refund after a full
  refund and re-payment; sandbox/production gateway gating and production
  config; verified SMTP contexts; and missing/stale/future webhook timestamps
  for both generic and Razorpay deliveries.
- Migration `0032_invoice_period_uniqueness` applied, reverted to
  `0031_invoice_immutability`, and re-applied on the
  `brightloop_mig_check` scratch database; the partial index is present after
  each upgrade and absent after the downgrade.

**Known issues**

- **Same-second replay is still possible.** Timestamp tolerance bounds replay
  to the window; it does not make a captured delivery unusable immediately.
  Idempotency still prevents a second payment inside the window.
- **Discount updates remain narrow.** Only `is_active` is mutable after
  creation; changing value/expiry still needs a new code or a deliberate data
  migration.
- **Trial usage is free, not metered.** There is no separate trial allowance
  or conversion charge; the policy is simply that trial segments bill nothing.
- **Duplicate-period protection is per kind.** The partial index intentionally
  allows a usage and a proration invoice for the same window; uniqueness of
  those documents relies on the application paths.
- **Sandbox gating is configuration, not network policy.** A production
  process can still reach a sandbox gateway if an operator deliberately
  rewrites the registry; the guard is the supported path.
- **Product and platform gaps remain.** Entitlement enforcement is still
  limited to the webhook surface (Phase 75); audit retention/archival,
  observability/tracing and a served churn model are still absent; the Phase
  72/73 honest gaps are unchanged.

---

## Phase 77 - Sprint 2: core specification completion and ERP differentiators (2026-12-09)

**Status**: Done. This sprint completed the specification surface around the
already-hardened money core: product cost and variants, sell rules, the quote
workflow, invoice/payment operations, AR reporting and their admin UI. All
Sprint 1 guarantees (row locking, idempotency, immutable issued invoices,
integer minor units) are preserved.

**Done**

- **Catalog (migration `0033_catalog_variants_plan_rules`).**
  `products.cost_price_minor` feeds margin reporting without ever touching an
  issued invoice. `ProductVariant` adds a signed
  `price_adjustment_minor`, an optional attribute pair and an active flag, with
  admin CRUD. Plans gained `minimum_quantity`, `valid_from`, `valid_to` and
  `auto_close_on_end`; creation paths enforce the sell rules, and an auto-close
  plan bills open usage then ends as `SubscriptionStatus.expired` (`paused ->
  expired` is now a legal transition).
- **Quotes (migration `0034_quote_workflow`).** Quote templates and template
  line items, multi-line quotes with variant snapshots, payment terms,
  per-quote currency/totals and durable `expired` status. Quote numbers use the
  row-locked `document_counters` (`QT-`) via `INSERT ... ON CONFLICT DO
  NOTHING`. Expiry is persisted through a separate DB session because the
  request middleware rolls back non-2xx responses.
- **Subscriptions (migration `0035_subscription_workflow`).** `SUB-` numbers,
  frozen variant label and adjustment, `payment_terms_days`, and `ends_at`
  auto-expiry: the billing cycle bills open usage and does not renew past the
  hard end. `POST /subscriptions/{id}/undo-cancel` withdraws a scheduled
  cancellation and emits `subscription.cancel_undone`. `PATCH` quantity is now
  rejected with a 400 that points at `POST /subscriptions/{id}/plan-change`.
- **Invoice and payment operations (migration `0036_invoice_payment_ops`).**
  `Invoice.sent_at` plus `POST /invoices/{id}/send` (queued through the
  transactional outbox; re-send refreshes the timestamp), invoice list
  `start_date`/`end_date` filters, and `InvoiceOut.line_items` carrying the
  frozen variant evidence. Manual payments accept an explicit `PaymentMethod`
  (default `bank_transfer`) and a backdated `payment_date`; reconciliation
  records `bank_transfer` on the statement date. Zero-decimal currency
  formatting (JPY/KRW) is centralized in `core/money.py`.
- **AR and margin analytics.** The snapshot accepts `start_date`/`end_date`/
  `currency` and echoes the effective window; `GET /admin/analytics/ar-aging`
  returns five ageing buckets per currency; `GET /admin/analytics/overdue` and
  `/overdue.csv` expose the collections worklist. `GET /admin/analytics/margins`
  reports gross margin on the recurring subscription book per product and
  currency: revenue and `products.cost_price_minor` are normalized to a monthly
  basis with the same interval rules as MRR, tax and metered usage are excluded,
  and issued invoices are never rewritten. Reporting indexes back the new scans.
- **Admin UI.** Catalog: cost-price editing, variant list/create/deactivate and
  plan sell-rule editor. Quotes: template list/create and quote creation with
  numbers, line items, variants, terms and template selection. Invoices: line
  items, `sent_at`, send/resend, status and issue-date filters, payment method
  and backdated date. Dashboard: window/currency filters, refunds, AR ageing
  table, overdue worklist, CSV download, and product-margin cards/table driven
  by the current cost price. Subscriptions: number, variant, terms, `ends_at`
  and undo cancellation. New vitest suites cover all four changed pages.

- **Re-audit corrections.** Clearing a plan window now works through explicit
  `clear_valid_from`/`clear_valid_to` flags. Same-product plan changes preserve
  the frozen variant adjustment (and price the proration with it); cross-product
  changes clear the variant. Quote creation applies the template's default
  validity, and accepting a multi-line quote bills the plan's own quote line
  rather than the header snapshot. `list_available_plans` hides plans outside
  their availability window. The quotes admin UI gained variant selectors, an
  editable line-item editor and template prefill (plan, validity, terms, lines);
  the dashboard AR-ageing copy now matches the `current` bucket.

- **Follow-up closure (2026-12-11).** The two Sprint 2 known issues are closed:
  `GET /admin/analytics/margins` and the dashboard's Product margins section
  consume `products.cost_price_minor`, and the Playwright suite was re-run
  green (20/20). The run exposed stale spec selectors left by Sprint 2's
  document numbers and catalog layout, so the quote/subscription row locators
  now use `QT-`/`SUB-` numbers and the catalog assertion targets a product cell;
  Playwright also raises the registration rate limit for local reruns.

**Verification (measured)**

- `pytest --cov=app`: **687 passed**, **94.76%** total coverage against the
  **92%** gate; `ruff check app tests` clean; `mypy app` clean (136 source
  files).
- `npm test`: **59 passed** across 9 test files; `tsc --noEmit` clean.
- Playwright E2E against a freshly migrated and seeded `brightloop_e2e`
  database: **20/20 passed**.
- Alembic: `upgrade head` reached `0036_invoice_payment_ops`, `downgrade 0032`
  removed the four Sprint 2 migrations cleanly, and a re-`upgrade head`
  returned to `0036` (verified with `alembic current`).

**Known issues**

- ~~A variant is a price/presentation delta, not an inventory or seat
  dimension; ERP stock semantics remain out of scope.~~ Resolved by Phase 78:
  variants can declare seats per unit and tracked stock. ERP purchasing,
  warehouses, transfers and supplier stock remain out of scope; this is a
  reservation ledger, not an ERP stock module.

The earlier known issues - Playwright not re-run and cost price not consumed by
a margin view - are closed by the follow-up above; the E2E suite is green.

## Phase 78 - Variants as an inventory/seat dimension (2026-12-12)

Closes the Sprint 2 accepted limitation. A variant is no longer only a
price/presentation delta: it can declare how many seats one sold unit consumes
and whether its stock is finite. The money ledger and every Sprint 1/2
invariant are unchanged.

**What changed**

- Migration `0037_variant_inventory` adds `seats_per_unit`,
  `track_inventory` and `stock_on_hand` to `product_variants`, and freezes
  `seats_per_unit`/`seats_total` on quotes, quote lines, subscriptions and
  invoice lines. Existing rows backfill to the old behaviour
  (`seats_per_unit = 1`, `seats_total = quantity`, untracked).
- `stock_movements` is an append-only ledger. Application code only inserts;
  a PostgreSQL trigger rejects `UPDATE`, `DELETE` and `TRUNCATE`, so the
  balance always has evidence. Stock changes through
  `POST /api/v1/variants/{id}/stock-adjustments`, never a direct edit.
- Availability is derived as `stock_on_hand - live subscription seats`. A
  subscription freezes its seats at creation (direct and quote acceptance) and
  plan changes re-check the target demand under a row lock. Cancelling or
  expiring releases seats because reservations are not movements; paused
  subscriptions keep their seats because they may resume.
- Stock adjustments cannot drop the balance below seats already reserved, and
  enabling tracking on a variant with existing live subscriptions refuses to
  oversell. Untracked variants keep unlimited Sprint 2 behaviour.
- Invoice snapshots carry the frozen seats and bump `schema_version` to 2;
  issued documents remain immutable.
- Admin catalog UI shows seats/unit, stock, reserved and available seats, adds
  inventory fields to variant creation, and records stock movements against a
  visible ledger.

**Verification (measured)**

- `pytest --cov=app`: **696 passed**, **94.79%** total coverage against the
  **92%** gate; `ruff check app tests alembic` clean; `mypy app` clean (137
  source files).
- `npm test`: **60 passed** across 9 test files; `tsc -b` clean.
- Playwright E2E against a freshly migrated and seeded `brightloop_e2e`
  database: **20/20 passed**.
- Alembic against a fresh database: `upgrade head` reached
  `0037_variant_inventory`; `downgrade -1` removed the stock table, trigger and
  seat columns; a re-`upgrade head` restored them (verified with
  `alembic current` and PostgreSQL trigger/column queries).

## Phase 79 - Sprint 3: market-leader upgrades (2026-12-21)

Adds revenue recovery, executive SaaS analytics, accounting depth and
production hardening. Migrations `0038_payment_methods_credit_notes`,
`0039_cancellation_feedback`, `0040_revenue_recognition` and
`0041_audit_users_webhook_endpoints` are additive and reversible. Sprint 1
and Sprint 2 invariants are unchanged.

**What changed**

- **Saved methods and auto-debit.** Token-only `payment_methods` table and
  `/api/v1/payment-methods`; customers list, attach (gateway token), set
  default and remove methods from `/app/payment-methods`. PAN-like tokens are
  rejected and the token is never returned. Recurring invoices with a default
  method auto-charge with idempotency key `inv_charge:{invoice_id}:{attempt}`.
  Stripe and Razorpay adapters implement `charge_saved_method` and
  `refund_payment`; `record_refund` returns gateway-captured money through the
  gateway (`refund:{credit_note_number}`) and stores `gateway_refund_id`.
- **Active dunning.** Each ladder step retries a saved method before emailing:
  soft declines are retried, hard / do-not-retry declines stop retries, and a
  successful retry settles the ladder. The ladder is set-based (no N+1).
- **SaaS analytics.** `/api/v1/admin/analytics/mrr-movement` (New, Expansion,
  Contraction, Churned, Net New, starting/ending MRR, ARR, NRR, logo and
  revenue churn), `/cohorts` (12-month logo/revenue retention matrix) and the
  `/admin/analytics` UI. Annual MRR now uses exact `(amount + 6) // 12`.
- **Retention flow.** Customer cancellation records `CancellationFeedback`
  (structured reason + optional text) and offers the configured save action
  (`pause_one_month` or `retention_discount`, default 20% reusable `SAVE-...`
  discount) before scheduling cancellation at period end. The portal uses the
  new dialog instead of one-click cancel.
- **Credit notes.** Every refund allocation carries a proportional tax
  reversal, line-item breakdown, immutable `billing_snapshot` and
  `credit_note_lines`, and renders deterministic `CN-000001.pdf` at
  `/api/v1/refunds/{id}/credit-note.pdf`. DB triggers freeze refunds and
  credit-note lines.
- **Revenue recognition.** Paid prepaid multi-month/annual invoices create a
  straight-line calendar-month `RevenueScheduleEntry` schedule that sums
  exactly to the invoice total and is reversed when a full refund reopens the
  invoice. `/api/v1/admin/analytics/revenue-recognition` and `.csv` report
  Cash Collected vs. Recognized Revenue vs. Deferred Balance.
- **Security, audit, scale.** Audit triggers on `users` (role/status) and
  `webhook_endpoints` (secret redacted, fingerprint recorded); account lockout
  (5 failures, 15 min); CSRF origin checks on unsafe cookie-authenticated
  requests; SQL aggregation in `forecast_service`; additive keyset
  pagination (`cursor` + `X-Next-Cursor`) for invoices, payments and
  subscriptions; deterministic 10k-subscription seed and p95 < 2s benchmark
  scripts (`app/scripts/seed_scale.py`, `benchmark_scale.py`).

**Verification (measured)**

- **Backend tests**: **730 passed** with `pytest -q --cov=app
  --cov-report=term-missing`; coverage **94.73%** (10,260 statements, 541
  missed) against the 92% gate.
- **Static checks**: `ruff check app tests alembic` clean; `mypy app` clean
  (151 source files); `git diff --check` clean.
- **Frontend**: **64 vitest tests passed** across 10 files; `tsc --noEmit`
  clean; `npm run build` succeeds; **20 Playwright E2E tests passed** against a
  freshly migrated and seeded `brightloop_e2e` database (Playwright's backend
  now receives `CORS_ORIGINS=http://localhost:5174` so the Sprint 3 CSRF origin
  check accepts the dedicated E2E origin).
- **Migrations**: `alembic upgrade head` on `brightloop_test` reaches
  `0041_audit_users_webhooks` (head); `0038`–`0041` round-trip cleanly through
  `downgrade 0037_variant_inventory` and re-upgrade.
- **Scale**: disposable `brightloop_scale` database seeded with 10,000
  subscriptions / 10,002 users / 20,000 invoices / 20,000 invoice lines /
  15,618 payments; benchmark (20 runs after 2 warm-ups) PASSES p95 < 2,000 ms:
  dashboard p50 12.14 / p95 14.06 ms, invoice list p50 5.73 / p95 7.17 ms,
  AR aging p50 6.19 / p95 7.08 ms.
- **Honest gaps**: gateway adapters are unit-tested via `httpx.MockTransport`
  (no live sandbox certification); payment methods are attached by token paste
  rather than a hosted gateway element; partial refunds do not re-amortize the
  straight-line recognition schedule; the benchmark is local and
  service-layer only, not a network load test.
- **Test harness fix**: `test_forecast_backtest.py::test_backtest_endpoint_returns_the_report`
  now freezes `app.services.forecast_backtest.utcnow` to the test's fixed
  `NOW` so its train/test split no longer drifts with the wall clock.

## Phase 80 - Sprint 4: ML lifecycle, hardening and PSP readiness (2026-12-22)

Raises Data/ML from 6.5 to 9/10 by turning the churn evaluation into a
review-gated, versioned, monitored model lifecycle, makes dunning recovery
causal with a persisted holdout, and closes the Section 7 caveats that were
engineering work. Migrations `0042_churn_model_lifecycle`,
`0043_revenue_adjustments`, `0044_dunning_holdout_arm`, `0045_login_lockouts`
and `0046_alert_events` are additive and reversible. See
`docs/SPRINT4_REPORT.md` for the full report, scorecard, Tier 1/2/3 realism
and novelty analysis.

**What changed**

- **Churn model lifecycle (0042).** `churn_model_artifacts` stores immutable
  versioned pure-Python logistic artifacts (scaler, weights, bias, metrics,
  score-bin reference; partial unique index allows one active); activation is
  admin-only and requires a sufficient run with `promotion_recommended` plus
  an effective `promote` review (latest amendment wins); `run.served` becomes
  true. `churn_prediction_logs` stores daily predictions written only by the
  snapshot job (`ON CONFLICT DO NOTHING`), never on GET. The rule score stays
  primary and the model probability is advisory `model_details`. Drift
  monitoring reads committed rows: PSI (warn 0.10, drift 0.25), feature-mean
  shift (1.0 SD), calibration Brier after 20 matured outcomes. Routes:
  `POST /admin/churn-risk/evaluation/runs/{id}/activate`,
  `GET /admin/churn-risk/model`, `GET /admin/churn-risk/models`,
  `POST /admin/churn-risk/model/deactivate`; CLI
  `python -m app.scripts.churn_model train|status|activate|deactivate` uses
  the same review gate (`train` never activates). No admin-panel UI ships for
  this lifecycle (API/CLI only).
- **Partial-refund revenue re-amortization (0043).** Each refund allocation
  calls `RevenueRecognitionService.adjust_for_refund`: the contract total
  drops by the refund, elapsed months keep recognized revenue, future months
  are re-amortized by calendar duration with cumulative integer allocation,
  and an over-refund reduces recognized revenue from the most recent elapsed
  month backwards. One immutable `revenue_schedule_adjustments` row per
  refund (idempotent by refund id), audit-triggered, counter
  `bl_revenue_schedule_adjustments_total`.
- **Dunning holdout and causal lift (0044).** `DUNNING_HOLDOUT_PERCENT`
  (default 10, 0 disables, tests force 0) assigns invoices to a no-dunning
  control arm by `sha256("dunning-holdout:{invoice_id}")[:4] % 100 < percent`
  and persists the arm on the invoice at first ladder encounter (immutability
  trigger allow-list widened for that column). Control invoices get no retry,
  reminder, final notice, usage invoice or suspension. The recovery report
  compares arms and reports treated-minus-control lift with a two-sided
  Fisher exact p-value (normal approximation above 5,000 invoices), with
  explicit non-causal labelling for pre-holdout invoices.
- **Strict CSRF and DB-backed lockout (0045).** Cookie-authenticated unsafe
  requests with neither `Origin` nor `Referer` are rejected `403
  csrf_origin_rejected`; tests send `Origin: http://testserver` and the
  Playwright backend sets `CORS_ORIGINS=http://localhost:5174`. Login lockout
  moved from the rate-limiter store into `login_lockouts` (normalized email,
  5 failures / 15 min default, lock/clear audit-triggered, separate short
  commit so a failed response cannot roll it back).
- **Reconciliation formats.** `app/services/statement_parsers.py` detects
  CAMT.053 XML and OFX/QFX by content and converts amounts exactly with the
  ISO 4217 exponent; only booked credits become rows, debits/pending are
  skipped, excess precision and DTD/ENTITY are rejected; upload UI accepts
  `.csv/.xml/.ofx/.qfx`.
- **Stripe Elements + PSP readiness.** `STRIPE_PUBLISHABLE_KEY` (must start
  `pk_` or startup fails) plus `STRIPE_SECRET_KEY` enable
  `GET /api/v1/payment-methods/config` and the portal's Stripe Card Element
  (Stripe.js v3 loaded lazily; only `pm_...` + brand/last4/expiry posted);
  token paste remains the fallback when disabled or when Stripe.js fails.
  `infra/psp/verify_sandbox.py` is a read-only credential harness with
  SKIP/PASS/FAIL exit codes 2/0/1, live-key refusal without `--allow-live`,
  env-file precedence and no secret output. `docs/PSP_CERTIFICATION.md` is the
  runbook with a 12-item checklist. **No live sandbox run happened** (no
  provider keys; harness prints SKIP and exits 2).
- **Alert webhook receiver (0046).** `POST /api/v1/alerts/webhook` accepts
  Alertmanager v4 notifications with bearer `ALERT_WEBHOOK_TOKEN`
  (constant-time; unset -> 503 `alert_webhook_disabled`, wrong -> 401), stores
  alerts in `alert_events` deduped on `(fingerprint, status, starts_at)` with
  firing/resolved as separate rows, derived fingerprints when missing and Go
  zero `endsAt` as NULL, and counts
  `bl_alert_webhooks_total{result=ingested|partial|duplicate|rejected}`.
  Staff read newest-first via `GET /api/v1/admin/alerts` (filters, pagination).
  Alertmanager precedence is webhook (`ALERT_WEBHOOK_URL` +
  `ALERT_WEBHOOK_TOKEN`) > email > no-op; half-configured pairs fall through;
  `Watchdog` has its own no-op receiver. `amtool check-config` accepts the
  rendered template. A live local drill (one Alertmanager container + local
  backend on the scale DB, 2026-12-21) stored the `firing` row (202 at
  19:03:44 UTC after the 30 s group_wait) and a later `resolved` row
  (received 19:08:44 UTC, `ends_at` 19:08:14 UTC, same fingerprint), both
  readable through the admin API. This was not the full compose monitoring
  profile with Prometheus rules, and there is no paging.
- **Drift and CI.** Fixed existing Alembic metadata drift; migrations
  0042-0046 round-trip on a fresh database. CI now runs `alembic upgrade head
  && alembic check` before pytest, runs the Sprint 4 churn-model and holdout
  tests in the `ml` job, and validates the rendered webhook Alertmanager
  template, entrypoint syntax and harness compilation in `infra`.
- **Local load test measured.** `infra/loadtest/loadtest.py` against one
  local uvicorn + seeded `brightloop_scale` (10,000 subscriptions / 20,000
  invoices), 20 concurrent workers for 30 s: 1,830 requests in 30.8 s
  (59.5 req/s), p50 296 ms / p95 614 ms / p99 719 ms / max 823 ms, all HTTP
  200, 0 errors. Single-node local end-to-end check, not a remote capacity
  proof.

**Verification (measured)**

- **Backend tests**: 780 passed with `pytest -q --cov=app
  --cov-report=term` (exit 0); coverage **94.74%** (11,449 statements, 602
  missed) against the 92% gate.
- **Static checks**: `ruff check app tests alembic` clean; `mypy app` clean
  (163 source files); `git diff --check` clean;
  `python scripts/check_secrets.py` clean over tracked files.
- **Frontend**: 73 vitest tests passed (32 suites, 12 test files);
  `tsc --noEmit` clean; `npm run build` succeeds. New
  `src/lib/stripe.test.ts` (4) and `CustomerPaymentMethodsStripe.test.tsx` (4);
  `src/lib/upload.test.ts` extended.
- **E2E**: 20 Playwright tests passed (20/20, 1.1 min) against a freshly
  migrated and seeded `brightloop_e2e` database, with a dedicated local
  Mailpit (host port 1026): direct API calls in E2E now send the explicit
  `Origin: http://localhost:5174` header that strict CSRF requires, and the
  earlier full-run flake came from an unrelated slow Mailpit squatting on the
  default SMTP port 1025 (the post-commit invoice email took 17.6 s against
  the 10 s expect timeout).
- **Migrations**: fresh database `alembic upgrade head` reaches
  `0046_alert_events`; `alembic check` is clean; downgrade to
  `0041_audit_users_webhooks`, re-upgrade to head and a second `alembic check`
  are all clean, and 0042-0046 were also downgraded and re-upgraded during
  their build verification.
- **Live alert drill**: measured 2026-12-21, see above and
  `docs/OPERATIONS.md`.
- **PSP harness**: without keys prints `[SKIP]` for both gateways, exit 2
  (this is the expected user-gated state, not a certification).
- **Remote CI (PR #44, commit `1b1e147`)**: all 7 GitHub Actions checks
  passed - `secrets-check`, `backend (3.12)`, `backend (3.13)`, `frontend`,
  `ml`, `infra`, `e2e` (the backend jobs ran the new `alembic upgrade head`
  + `alembic check` step before pytest).

**Honest gaps after Sprint 4**: live PSP sandbox certification and live keys
(user-gated); real-browser Stripe Elements check against real Stripe.js
(user-gated); model lifecycle has no admin UI, auto-retrain, one-click
rollback or production telemetry/retention-lift evidence; dunning holdout is
per-invoice, starts empty, withholds control invoices from suspension by
design; reconciliation has no MT940 or bank API; alert receiver stores
notifications but does not page, and the live drill did not run the full
monitoring profile; `alert_events` and `login_lockouts` have no retention job;
usage pricing stays linear, English-only, no FX; no multi-tenancy, SSO, 2FA or
SCIM; no remote/multi-replica load test or PITR/failover.

## Phase 80.1 - Sprint 4.1: model lifecycle UI, rollback, telemetry retention and optional durable alert paging (2026-12-23)

Closes the Sprint 4 engineering residuals that did not need user-gated
credentials or product decisions. Branch `feat/sprint4.1-model-ui-ops`
(from merged `main` at `c1c6415`); migration `0047_alert_paging` is additive
and reversible. See the Sprint 4.1 addendum in `docs/SPRINT4_REPORT.md` and
DECISIONS-095/096.

**What changed**

- **Admin churn-model lifecycle UI `/admin/churn-model`** (admin only):
  serving model summary (rule-only vs active artifact), drift/PSI/calibration
  cards, immutable version history, activate/deactivate and one-click
  rollback. The page calls the same review-gated API.
- **Review-gated rollback**: `POST /api/v1/admin/churn-risk/models/{artifact_id}/activate`
  (`ChurnModelService.reactivate`) and CLI
  `python -m app.scripts.churn_model rollback <artifact-id> --reviewer-email ...`.
  The target artifact's source run must still be sufficient,
  `promotion_recommended`, and carry an effective `promote` review (latest
  amendment wins). The active artifact is deactivated and the target
  activated in the same transaction (flush between to respect the partial
  unique index), `activated_at`/`activated_by_id`/`run.served` update, audit
  trigger records both rows, and `bl_churn_model_reactivations_total`
  increments. Rules stay primary.
- **Retention pruning in the worker**: `RETENTION_ALERT_EVENTS_DAYS` and
  `RETENTION_LOGIN_LOCKOUTS_DAYS` (default 30). Old `alert_events` are kept
  while a paging delivery is still `pending`/`sending`; old lockouts are kept
  while active/recent. Financial records are never auto-deleted.
- **Admin alert-log UI `/admin/alerts`** (staff/admin): status and alertname
  filters, offset pagination, firing/resolved/severity badges, summary,
  expandable labels/annotations/generator metadata, source fingerprint and an
  "Outbound paging" card driven by the API's new `paging_enabled` boolean.
- **Optional durable outbound alert paging (0047, DECISIONS-096)**:
  `ALERT_PAGING_WEBHOOK_URL` (empty = log-only) plus optional
  `ALERT_PAGING_WEBHOOK_SECRET`. New alert rows enqueue one
  `alert_paging_deliveries` row in the ingest transaction (dedup repeats are
  not enqueued). The worker claims due rows with `FOR UPDATE SKIP LOCKED`,
  validates the target URL with the existing SSRF guard, POSTs alert JSON
  with delivery/alert headers and optional HMAC-SHA256
  `X-Brightloop-Signature`, retries non-2xx/network errors with exponential
  backoff (60 s base, 6 h cap, 8 attempts) then marks `dead`, reclaims stale
  claims and prunes terminal rows by `RETENTION_WEBHOOK_DAYS`. Counters:
  `bl_alert_paging_deliveries_total{result=claimed|succeeded|retried|dead}`.
  Compose and `.env.example` updated.
- **Tests and E2E**: `backend/tests/test_sprint4_alert_paging.py` (6 tests),
  `test_sprint4_retention.py` (3), rollback test in
  `test_sprint4_churn_model.py`, `AdminAlerts.test.tsx` (3),
  `AdminChurnModel.test.tsx` (2), and `frontend/e2e/admin-ops.spec.ts` (2
  Playwright tests using a synthetic Alertmanager webhook with the dedicated
  E2E token and log-only paging).

**Verification (measured)**

- **Backend full tests + coverage**: **790 passed** with `pytest -q --cov=app
  --cov-report=term` (exit 0; 790 collected, 0 failed/skipped); coverage
  **94.73%** (11,662 statements, 615 missed) against the 92% gate. Targeted
  Sprint 4.1 suites also passed (including 6 paging tests, 3 retention tests
  and the rollback integration test).
- **Static checks**: `ruff check app tests alembic` clean; `mypy app` clean
  (165 source files); `git diff --check` clean; `python scripts/check_secrets.py`
  clean over tracked files.
- **Migrations**: fresh DB upgrades `0041` -> `0047_alert_paging`, both
  `alembic check` runs report no drift; downgrade to `0041_audit_users_webhooks`
  and re-upgrade to head are clean.
- **Frontend**: **78 vitest tests passed** across 14 files (0 failed);
  `tsc --noEmit` clean; `npm run build` succeeds.
- **E2E**: **22/22 Playwright tests passed** (44.4 s) against a freshly
  migrated and seeded `brightloop_e2e` database with a dedicated Mailpit on
  host port 1026 and `DUNNING_HOLDOUT_PERCENT=0`. One initial failure was a
  strict-locator ambiguity (alertname appeared in both the table cell and the
  expanded JSON `<pre>`), fixed by targeting the cell and using an exact
  summary locator.
- **Remote CI (PR #47, commit `61cb03a`)**: **7/7 checks success** -
  `secrets-check`, `backend (3.12)`, `backend (3.13)`, `frontend`, `ml`,
  `infra`, `e2e`. A follow-up docs-only commit re-runs the same gates; the
  feature commit that was verified is `61cb03a`.

**Honest gaps after Sprint 4.1**: live Stripe/Razorpay sandbox certification
and production keys remain user-gated (harness prints SKIP/exit 2); real
browser Stripe Elements against live Stripe.js is user-gated; paging is
mock-transport tested only - no live pager provider delivery, no
dead-man's-switch and no admin dead-letter UI; production telemetry,
churn-model retention-lift evidence and scheduled auto-retraining remain
open; dunning holdout is per-invoice and control invoices are not suspended
by design; no MT940/bank APIs, usage pricing tiers/commitments, FX,
non-English localization, multi-tenancy, SSO/SAML/OIDC, 2FA/SCIM,
fraud/chargeback ML or ML retry timing; no remote/multi-replica load test or
PITR/failover.

## Phase 81 - public deployment readiness: production env parity, preflight, deploy and ACME webroot support (2026-12-24)

Closes the engineering gaps that blocked a first public single-host
deployment. Branch `feat/public-deployment-readiness` (from merged `main` at
`78680f9`); no database migration. See DECISIONS-097 and
`docs/PUBLIC_DEPLOYMENT.md`.

**What changed**

- **Production compose/env parity** (`infra/docker-compose.prod.yml`,
  `infra/prod.env.example`): backend and worker now both receive
  `GATEWAY_DEFAULT` (required; `stripe` or `razorpay` per the Phase 76 boot
  guard), the gateway credentials, `WEBHOOK_SECRET_ENCRYPTION_KEY` (required,
  shared by both so the worker can decrypt outbound-webhook secrets written
  by the backend), backend `STRIPE_PUBLISHABLE_KEY` for Stripe Elements, and
  the optional `ALERT_PAGING_WEBHOOK_URL`/`ALERT_PAGING_WEBHOOK_SECRET`.
  `prod.env.example` documents required generated secrets, test-mode Stripe
  keys, real SMTP and the optional alert/paging destinations.
- **Read-only preflight** (`infra/deploy/prod_preflight.py`): parses
  `infra/.env` (UTF-8 BOM, quotes, `export`, inline comments), rejects
  placeholders/short/duplicate secrets, validates gateway key prefixes and
  test/live mode agreement (warns on live keys), requires HTTPS/agreeing
  `CORS_ORIGINS` + `RESET_BASE_URL`, real SMTP, complete encrypted off-site
  backup settings when a bucket is configured, consistent alert/paging
  settings, a matching `infra/monitoring/scrape-token`, certificate
  expiry/self-signed/SAN/key-match checks (openssl; bootstrap flag permits
  missing/self-signed certs for first issuance), and `docker compose config`.
  `--write-runtime-files` creates gitignored runtime dirs and the scrape
  token; nothing contacts providers.
- **Deploy and cert scripts**: `infra/deploy/deploy.sh` runs preflight,
  starts the stack with `monitoring` and `backups` profiles and waits for
  edge health; `infra/deploy/install-cert.sh` atomically installs a CA-issued
  cert/key (matching pair verified) and reloads nginx if running.
- **ACME webroot support**: `infra/nginx-edge/default.conf` serves
  `/.well-known/acme-challenge/` from `/etc/nginx/certs/acme` while keeping
  HTTP->HTTPS redirects for everything else; `infra/gen-dev-certs.sh` creates
  `infra/certs/acme`.
- **Docs and CI**: new `docs/PUBLIC_DEPLOYMENT.md` runbook with a
  what-is-automated vs what-is-manual checklist, VPS/DNS/firewall, env fill,
  bootstrap deploy, certbot webroot issuance/renewal, admin bootstrap, smoke
  checks, backup/alert checks and honest limitations. Updated
  `docs/DEPLOYMENT.md`, `docs/DEPLOYMENT_ORACLE.md` and `README.md`; CI
  `infra` job validates `infra/deploy/*.sh` and compiles
  `prod_preflight.py`.
- **Tests**: `backend/tests/test_public_deployment_preflight.py` (14 tests:
  env parser, valid env + runtime token, secret/placeholder rejection,
  gateway mode checks, origin/reset URL, SMTP, backup, alerts, scrape-token
  mismatch, wildcard/SAN matching, bootstrap TLS, self-signed/mismatched
  cert when openssl is present, CLI exit codes, compose parity/completeness
  regression guards).

**Verification (local, measured)**

- **Backend full tests + coverage**: **804 collected, 803 passed, 1 skipped**
  (`openssl` not on PATH locally; the test runs on CI Ubuntu) with
  `pytest -q --cov=app --cov-report=term:skip-covered`; coverage **94.73%**
  (11,662 statements, 615 missed) against the 92% gate. One concurrent full
  run hit a transient Postgres connection reset; the affected test passed
  alone and a clean full rerun passed.
- **Static checks**: `ruff check app tests alembic` clean; `mypy app` clean
  (165 source files); `git diff --check` clean; `python scripts/check_secrets.py`
  clean (433 tracked files at the time of the run, before this commit).
- **Infra checks**: preflight against a synthetic valid env passed all
  categories with `docker compose config` (one expected bootstrap TLS
  warning, exit 0); the untouched `prod.env.example` fails preflight; the
  example env passes `docker compose config --quiet`; `sh -n` on both deploy
  scripts and `nginx -t` on the edge config pass in Docker; preflight
  compiles.

**Honest gaps after Phase 81**: no public deployment has actually been
created or exercised from this environment - VPS/domain/DNS/firewall,
Stripe test keys/webhook, SMTP provider, S3 bucket/passphrase and generated
secrets are user-supplied. Certbot issuance/renewal, live Stripe test-card
checkout/webhook delivery, real email, live encrypted S3 restore drill and
real alert delivery remain to be proven on the deployed host. Still a single
host (no HA, no zero-downtime deploy, logical dumps rather than PITR/WAL
archiving); SSO/SAML/OIDC, 2FA, SCIM, multi-tenancy, FX/localization,
MT940/bank APIs and remote/multi-replica load capacity remain out of scope
or user-gated.
