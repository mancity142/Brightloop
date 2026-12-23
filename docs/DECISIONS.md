# Decisions Log

One entry per significant choice. Format: decision, alternatives considered,
reason. Append-only.

---

## DECISIONS-001 - Start fresh instead of reusing the attached Flask prototype

**Decision**: Build Brightloop Billing from scratch in a new repo
(`brightloop/`); do not port code from
`oddo_subcription_management_system-main.zip`.

**Alternatives**: (a) fork/extend the Flask project; (b) port its modules.

**Reason**: The prototype is Flask + Flask-SQLAlchemy + PyMySQL/MySQL with a
vanilla-JS frontend and no tests, migrations, worker, webhooks or billing
engine. The brief mandates FastAPI, typed SQLAlchemy 2.x, Alembic, PostgreSQL
16, a React/TS SPA, a worker process and integer minor-unit money. Every
requirement would need new code anyway, so reuse would only import legacy
constraints (float-ish decimals, ad-hoc numbering). The zip is kept as a domain
reference only, alongside `Subscription_Management_System.pdf` (the original
brief) and `Subscription_Model_Research.md`.

---

## DECISIONS-002 - Python 3.12+ via uv-managed interpreter (local host runs 3.14)

**Decision**: Support `requires-python = ">=3.12,<3.14"` and let uv install/use a
managed CPython (3.12 or 3.13); Docker images use `python:3.13-slim`.

**Alternatives**: develop on the host's Python 3.14; stay on 3.12 only.

**Reason**: The brief specifies 3.12, so 3.12 remains the floor, but the
production base image now tracks `python:3.13-slim` (Dependabot base-image bump).
Keeping the range open across both supported interpreters lets the lock file
carry wheels for each, and prevents the builder/runtime mismatch that occurs
when the project pin excludes the Dockerfile's interpreter. uv still guarantees
a correct interpreter locally (`uv sync` fetches one automatically), and CI
tests both versions.

---

## DECISIONS-003 - Money stored as integer minor units

**Decision**: All monetary amounts are `BigInteger` minor units (paise for
INR, cents for USD/EUR) plus an ISO 4217 currency code column. Rounding is
half-up, applied only at documented points (per-line, then invoice totals).

**Alternatives**: NUMERIC(12,2) columns.

**Reason**: The brief forbids floats; integer arithmetic is exact and
database-check-constrainable (`amount >= 0`). NUMERIC would still force every
Python layer to re-declare precision and invites mixed representations.

---

## DECISIONS-004 - Sync SQLAlchemy engine with a DB-locked worker (no broker)

**Decision**: Use the sync psycopg3 driver; the worker (APScheduler in a
separate process) claims work via `SELECT ... FOR UPDATE SKIP LOCKED`.

**Alternatives**: async SQLAlchemy; Redis/Celery broker.

**Reason**: The brief mandates the broker-free design; sync engine + row
locking gives crash-safe, two-worker-safe billing with one transaction per
subscription. Async would complicate repository code for no throughput gain at
our scale (p95 target is met via indexes/summary tables).

---

## DECISIONS-005 - Monorepo layout and module boundaries

**Decision**: `backend/` (FastAPI, layered: routers -> services ->
repositories), `frontend/` (React/Vite), `ml/` (training scripts), `infra/`
(compose, loadtest), `docs/`, `scripts/`. Internal modules:
auth, catalog, plans, quotes, subscriptions, pricing, tax, discounts,
invoices, payments, ledger, metrics, notifications, audit, ml.

**Reason**: Matches the brief's mandated layout and keeps the modular monolith
boundaries explicit from Phase 0.

---

## DECISIONS-006 - Consistent error envelope

**Decision**: Every non-2xx response is
`{"error": {"code", "message", "details", "request_id"}}` with a small
`AppError` hierarchy; validation errors keep the same envelope.

**Alternatives**: pass through FastAPI's default `detail` strings.

**Reason**: One machine-readable shape is required by the brief and makes the
frontend error states and Playwright assertions uniform.

---

## DECISIONS-007 - In-process rate limiter for auth endpoints (Phase 1)

**Decision**: Rate limit login (5 per IP+email per 5 min), forgot-password
(3 per IP per hour) and reset-password (10 per IP per hour) with a small
in-process sliding-window limiter (`app/core/rate_limit.py`). No Redis.

**Alternatives**: (a) Postgres-backed counters; (b) Redis; (c) slowapi/fastapi-limiter.

**Reason**: Dev and test run a single process; a shared store would add infra
without benefit yet. The limiter is isolated behind `get_rate_limiter()` so it
can be swapped for a Redis-backed implementation when the app is deployed with
multiple replicas (Phase 11). Tests reset it via an autouse fixture.

---

## DECISIONS-008 - Password policy: minimum 8 characters + upper + lower + special

**Decision**: `validate_password_policy` requires length >= 8, at least one
uppercase letter, one lowercase letter and one non-alphanumeric character.

**Alternatives**: stricter length 12+, mandatory digits, zxcvbn strength
estimation.

**Reason**: The brief specifies "at least 8 chars with upper, lower and
special". NIST 800-63B prefers length and breach-checking over composition
rules; digit requirements are deliberately omitted. Strength estimation can be
added later without changing the API contract.

---

## DECISIONS-009 - Admin accounts are seeded, not creatable via the API

**Decision**: There is no self-service admin registration or admin creation
endpoint. `POST /api/v1/admin/users` (admin-only) can create `staff` and
`customer` accounts only; the first admin is inserted by a seed script/DB
bootstrap.

**Alternatives**: (a) allow admins to mint other admins; (b) open registration
with role selection.

**Reason**: Privilege escalation via a compromised admin account is already the
worst case; allowing admin minting adds nothing. Role is schema-validated with
a `Literal["staff", "customer"]` so the endpoint cannot be tricked into
creating an admin. Seeding happens in Phase 8 (admin portal) via scripts.

---

## DECISIONS-010 - Password reset: single-use hashed tokens, invalidate-on-reissue

**Decision**: Reset tokens are 32-byte urlsafe secrets shown once in the email
link and stored only as SHA-256 hashes with a 30-minute expiry. A conditional
`UPDATE ... WHERE used_at IS NULL AND expires_at > now()` claims the token
atomically, so concurrent attempts cannot double-use it. Requesting a new
reset invalidates all pending tokens for the user, and
`POST /auth/forgot-password` always answers 200 with the same generic message
regardless of account existence (no enumeration). Login uses a dummy Argon2
verify for unknown emails to keep timing uniform.

**Alternatives**: (a) store raw tokens; (b) JWT-based reset links; (c) enumerate existence in the response.

**Reason**: Hashing means a database leak does not leak usable reset links;
JWT reset links cannot be revoked. The atomic claim is the cheapest way to get
single-use semantics without row locks in application code. Enumeration
resistance is an explicit brief requirement.

---

## DECISIONS-011 - Currency acceptance via a curated ISO 4217 whitelist

**Decision**: Prices accept only uppercase alpha-3 codes that are members of
`SUPPORTED_CURRENCIES` (INR, USD, EUR, GBP, CHF, AUD, CAD, NZD, SGD, JPY, AED
at this stage). Unknown or lowercase codes are rejected with 400
`validation_error`.

**Alternatives**: (a) accept any `^[A-Z]{3}$` string; (b) full ISO 4217 table
package.

**Reason**: Gateways (Razorpay/Stripe) each support a subset; a whitelist keeps
the catalog aligned with what billing can actually charge. The check is a pure
function, so extending the list is a one-line change when a gateway
integration needs it.

---

## DECISIONS-012 - Prices are immutable; changes mean archive + new price

**Decision**: `prices` rows are create-only with an `is_archived` flag and a
partial unique index `(plan_id, currency) WHERE is_archived = false`. Editing
a price is not supported; you archive the active price and create a new one.

**Alternatives**: (a) mutable prices; (b) explicit plan/price version tables
now.

**Reason**: Future subscriptions must keep billing at the price they signed up
for, so price rows must never change under them. The partial unique index lets
one active price per plan+currency exist while history stays queryable. Full
version tables (plan versioning with change audit) arrive with the
subscription phase if the brief demands them; the archive model already
provides the invariant those tables would enforce.

---

## DECISIONS-013 - Customers are users (role=customer); no separate customer entity

**Decision**: Quotes and subscriptions reference `customer_id -> users.id`
where the user has role `customer`. There is no separate customers table in
this phase.

**Alternatives**: (a) a dedicated `customers` table linked 1:1 to users;
(b) accounts/organizations with multiple members.

**Reason**: The brief's portal is single-customer self-service; duplicating
identity would force sync logic between two sources of truth. A 1:1
`customers` table (billing profile, GSTIN, addresses) will be introduced in
Phase 7 (portal) if profile fields beyond auth grow; the FK indirection keeps
that migration cheap. Services enforce `role == customer` so staff accounts
cannot be attached to subscriptions.

---

## DECISIONS-014 - Quotes snapshot amounts server-side; one subscription per quote

**Decision**: Quote totals are computed only from the referenced price and tax
rows (never client input) and stored as immutable snapshots. Accepting a quote
is the only path to a quote-originated subscription; a second acceptance is a
409 and a quote can back at most one subscription (checked in service + unique
index to be added with invoice linkage in Phase 4 if needed).

**Alternatives**: (a) accept client-supplied amounts; (b) recompute totals at
accept time from the current catalog.

**Reason**: Server-side computation is a security requirement (no amount
spoofing) and recompute-at-accept would silently change accepted offers when
catalog prices move. Snapshots make every quote a stable commercial document.

---

## DECISIONS-015 - Prepaid invoicing: invoice at period start, due 7 days later

**Decision**: Subscriptions are billed in advance. Creating an active
subscription issues invoice #1 for the first period immediately; a trialing
subscription is invoiced when the trial ends (cycle converts it to active and
bills the first paid period). Renewal invoices are issued when
``current_period_end`` is reached, in the same transaction that advances the
period (idempotent - a second cycle run issues nothing). Invoices are due
``INVOICE_DUE_DAYS`` (default 7) after issuance; an open invoice past due
marks an active subscription ``past_due``.

**Alternatives**: (a) arrears billing (invoice after usage); (b) third-party
billing engine.

**Reason**: SaaS subscriptions are conventionally prepaid, which keeps cash
flow aligned with service and makes dunning (Phase 6) meaningful. Transactional
period-advance makes the cycle crash-safe and re-runnable - important since the
worker runs every minute and may overlap a deploy.

---

## DECISIONS-016 - Quantity changes apply at the next renewal (no proration yet)

**Decision**: ``PATCH /subscriptions/{id}`` accepts a new quantity that takes
effect on the next renewal invoice; the current period keeps its original
amount. No mid-period proration in this phase.

**Alternatives**: (a) immediate proration with credit lines; (b) refuse
mid-period changes entirely.

**Reason**: Correct proration requires credits/refunds and prorated line-item
math, which belong with the payments/reconciliation phase. Taking effect at
renewal is always well-defined, cannot double-charge, and can be upgraded to
proration later without breaking the API. Recorded honestly rather than
pretending to prorate.

---

## DECISIONS-017 - Discount model: percent/fixed, once/forever, redemption limits

**Decision**: Discounts are `percent` (basis points, currency-agnostic) or
`fixed` (minor units, currency-pinned and capped at the subtotal so totals
never go negative). `duration` is `once` (first invoice of a subscription
only) or `forever`. Codes are unique case-insensitively (stored uppercase);
`type`, `value` and `currency` are immutable once created; only
`is_active` can change after creation. Redemption limit and expiry are checked
at quote/subscription creation and the counter increments when a subscription
is actually created (quote acceptance counts as redemption).

**Alternatives**: (a) repeating-months durations; (b) mutable discount values.

**Reason**: Repeating durations need month-tracking on each subscription and
can be added later without breaking anything. Immutability protects invoices
that already reference the discount from silently changing meaning; deactivating
still stops new usage. Tax is applied to the *discounted* subtotal, matching
how GST/price-adjustment offers normally work.

---

## DECISIONS-018 - Payment application: no overpayment, idempotent webhooks

**Decision**: Every payment applies to an OPEN invoice only; the recorded
amount may never exceed the invoice's remaining due (422 otherwise), so
`total` - `amount_paid` never goes negative. `amount_paid >= total` flips the
invoice to `paid` (with `paid_at`) and, if the subscription was marked
`past_due` by that overdue invoice, returns it to `active`. Webhook
authenticity is an HMAC-SHA256 signature of the raw body (`X-Signature`,
hex) computed with `PAYMENT_WEBHOOK_SECRET` - no session auth. A webhook can
only succeed against a payment created through checkout (unknown
`gateway_payment_id` -> 404, never guessed onto an invoice); a replayed
callback is answered 200 without applying anything twice, backstopped by the
unique index on `(gateway, gateway_payment_id)`.

**Alternatives**: (a) allow overpayment as credit balance; (b) apply unsigned
webhooks by invoice id embedded in the payload.

**Reason**: Overpayment needs a wallet/credit ledger to be correct; that is
Stage B scope. Requiring checkout-created payments makes the
gateway-reference-to-invoice mapping unambiguous, and the signature +
unique-index pair gives idempotency at both the application and storage
layers.

---

## DECISIONS-019 - Gateway abstraction: mock works, Razorpay/Stripe fail loudly

**Decision**: `app/services/gateways.py` defines one protocol (`create_intent`)
with three registrations: `mock` (functional, deterministic intents, completed
via the signed `/webhooks/mock` endpoint), `razorpay` and `stripe` (real
adapters wired in Phase 17-19; until keys are configured they raise a
validation error naming the missing config). The `manual` "gateway" is staff
recording off-platform payments; it has no webhook.

**Alternatives**: (a) drop stubs until integration; (b) silently succeed.

**Reason**: The schema and routes should not change when real gateways land -
stubbing now validates the seam. Failing loudly (instead of pretending to
charge) is the honesty rule applied to money movement: nothing in this phase
represents itself as a real charge.

---

## DECISIONS-020 - Phase 9 performance: SQL aggregates, composite indexes, deterministic seed

**Decision**: (1) The analytics snapshot runs as SQL `GROUP BY` aggregates
instead of loading ORM rows; the per-subscription monthly amount is computed
in SQL with `floor((amount*bp + 5000) / 10000)`, exactly mirroring
`core.money.round_half_up`, and rounding stays *per subscription* (sum of
rounded rows) so figures match the previous implementation exactly.
(2) Migration `0008_performance_indexes` adds composite/partial indexes for
the hot paths: customer-scoped list+sort (invoices, subscriptions, quotes),
partial open-invoice due-date index (past-due scan, analytics overdue),
payment revenue window (`status, succeeded_at`), and the renewal scan
(`current_period_end` partial on active). (3) `app/scripts/seed.py` builds a
deterministic ~94k-row dataset from a seeded RNG (counts/shapes identical
for the same parameters; UUIDs/timestamps differ); a subscription is
`past_due` only when its *latest non-void* invoice is open and overdue,
mirroring the billing engine. (4) `app/scripts/benchmark.py` prints measured
medians only.

**Alternatives**: (a) keep ORM-loading analytics (fails at scale); (b)
round-the-sum MRR (silently changes figures vs Phase 8); (c) random seed
data (unreproducible benchmarks).

**Reason**: Benchmarks must be attributable and repeatable; money semantics
may not drift as an implementation side effect. Indexes were chosen from the
actual query shapes in services, not speculatively.

---

## DECISIONS-021 - Phase 10: middleware-owned request transaction

**Decision**: A `DbTransactionMiddleware` owns the per-request SQLAlchemy
session (stored in a `ContextVar`, surfaced via `get_request_session()`;
`core.db.get_db` yields it for HTTP requests with a direct-session fallback
for non-HTTP contexts). The middleware commits when the response status is
< 400 *before* the response is returned to the caller, and rolls back
otherwise. Registered in `main.py` as CORS -> DbTransaction ->
RequestContext (outermost).

**Alternatives**: (a) commit in a `yield`-dependency teardown (previous
design) - FastAPI runs that teardown *after* the response is delivered, so
a client can act on a write (e.g. fire a payment webhook) before it is
committed; (b) explicit `commit()` in every service method - scatters
transaction control and misses multi-service requests; (c) serialise
gateway flows so callers poll instead of calling back - changes the
integration contract to hide a framework quirk.

**Reason**: For a billing system, "the caller saw success" must imply "the
write is durable". The middleware makes that ordering structural instead of
per-route discipline. Routes materialize their JSON responses before
returning, so closing the session in the middleware is safe (no lazy loads
after close). 133 backend tests pass unchanged.

---

## DECISIONS-022 - Phase 10: E2E runs against the seeded dev database

**Decision**: The Playwright suite drives the real stack (Vite dev server +
FastAPI + the seeded dev PostgreSQL) with `reuseExistingServer`, one worker,
and unique-per-run identifiers (`e2e-billing-<random>@example.com`, fresh
`mockpay_` refs). The backend process gets dev-only raised rate limits via
env (`LOGIN_RATE_LIMIT=50`, `FORGOT_RATE_LIMIT=50`, `RESET_RATE_LIMIT=50`)
because several specs share seed accounts within the limiter's window.

**Alternatives**: (a) a hermetic per-run test database - cleaner isolation
but duplicates the seed/migration machinery for little gain at this scale
and diverges from the environment developers actually run; (b) mocked
API responses in Playwright - fast but tests nothing about the backend.

**Reason**: The suite's value is proving the cookie/session/proxy/webhook
wiring end-to-end exactly as a developer runs it. Unique-per-run data makes
reruns collision-free without cleanup jobs. Real limits stay in place
outside E2E (documented in `docs/E2E.md`).

---

## DECISIONS-025 - Phase 11: E2E runs on dedicated ports 5174/8010

**Decision**: The Playwright stack binds its own Vite dev server to
`5174` (`--strictPort`, `VITE_API_PROXY=http://localhost:8010`) and its
own backend to `8010`, instead of the developer's `5173`/`8000`.
`reuseExistingServer` stays on, but can now only ever match a previous
E2E server (same command, same port, same env overrides).

**Alternatives**: (a) keep sharing 5173/8000 - Playwright happily reuses
whatever is listening there: the developer's dev server, or (worse) the
Phase 11 container demo stack, whose backend enforces the real rate
limits (no `LOGIN_RATE_LIMIT=50` override) and 429s the suite into
skipped tests; (b) document "stop everything before running E2E" -
fragile, easy to forget, and slows the edit/test loop.

**Reason**: Discovered live during Phase 11: with the demo stack running,
the E2E run reused the containerized servers and 4 of 9 tests did not
run. Dedicated ports make the suite hermetic against every other way the
same ports can be occupied - the same class of confusion that made the
Phase 10 "customer pays" failure so hard to diagnose.

---

## DECISIONS-026 - Stage B Phase 12: production frontend = nginx static build with same-origin API proxy

**Decision**: `frontend/Dockerfile.prod` builds the static Vite bundle and
serves it with nginx; `frontend/nginx/default.conf` serves fingerprinted
assets immutable-cached, the SPA shell no-cache with an index.html
fallback, and reverse-proxies `/api` to the backend service - the same
same-origin cookie contract as the dev proxy. `/webhooks` deliberately
404s at the frontend tier (gateway callbacks hit the backend directly).
The prod stack is a compose override
(`docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d`)
replacing the dev frontend on port 8080.

**Alternatives**: (a) serve the SPA from FastAPI (StaticFiles) - couples
releases and couples an nginx-able concern to the Python process; (b) put
the API on a different origin and use CORS + cross-site cookies - breaks
the httpOnly same-origin cookie model the whole auth design relies on;
(c) keep the Vite dev server in "production" - not shippable.

**Reason**: One build artifact, one standard serving layer, and the
cookie/session behavior in production is byte-for-byte the behavior the
tests verify. The override file keeps the one-command demo intact while
making the prod path explicit.

---

## DECISIONS-027 - Stage B Phase 13: Razorpay Payment Links adapter, per-gateway webhook auth, honest Stripe

**Decision**: The Razorpay adapter is real now: `create_intent` calls the
Payment Links API (`POST /v1/payment_links`) with Basic auth per request,
integer minor units, partial payments off, and Razorpay's own
notifications/reminders off (the app hands the customer the URL). The
gateway calls `POST /webhooks/razorpay`, authenticated by
HMAC-SHA256(raw body) in `X-Razorpay-Signature` with
`RAZORPAY_WEBHOOK_SECRET`; `payment_link.paid|expired` and
`payment.captured|failed` events are normalized to the app's
`(ref, amount, status)` webhook contract. The mock keeps
`X-Signature`/`PAYMENT_WEBHOOK_SECRET`. HTTP requests go through an
injectable `httpx.Client` (tests: `httpx.MockTransport`, exact request
asserted, zero live calls). Unconfigured Razorpay keys raise a loud
"not configured" error at use time; the Stripe adapter states plainly
that it is not implemented rather than blaming configuration.

**Alternatives**: (a) Razorpay Orders API + frontend checkout.js - needs
frontend SDK work and a different callback shape; Payment Links gives a
hosted page with the same server-side flow as the mock gateway;
(b) one shared webhook secret for all gateways - impossible, Razorpay
signs with the secret configured in its dashboard; (c) client-level
httpx auth - invisible in tests that inject a client; per-request
credentials keep the exact request testable.

**Reason**: Same interface as the mock, so `PaymentService` is unchanged;
the webhook normalizer keeps gateway-specific payload shapes out of the
billing core. The two hard lines hold: no charge is ever simulated
(unconfigured = loud failure), and every callback is signature-verified.

---

## DECISIONS-028 - Stage B Phase 14: refunds as staff-recorded credit notes with FIFO allocation

**Decision**: Refunds are records, not gateway calls: staff record a refund
against a **paid** invoice; the requested amount is allocated FIFO across
the invoice's succeeded payments (oldest capture first), producing one
immutable `Refund` row per allocation - each with a sequential credit-note
number (`CN-` via the row-locked `document_counters`) and a copy of the
payment's gateway identity. A payment fully covered by refunds flips to
`refunded` (terminal for webhooks; a replayed webhook for a refunded
payment is ignored, never resurrected). Refunding the invoice's whole paid
amount reopens it (`open`, `paid_at` cleared, `amount_paid_minor` 0, so it
can genuinely be paid again); a partial refund leaves the invoice `paid`.
Refunding more than the refundable amount is rejected with the exact
`refundable_minor` figure. Analytics report gross revenue and refunds as
separate month-to-date lines - refunds are never silently netted into
revenue. Gateway-initiated refunds (`refund.processed` webhooks and
gateway-side refund APIs) are explicitly out of scope for this phase.

**Alternatives**: (a) net the refund into `amount_paid_minor` immediately -
contradicts the "paid means fully paid" invariant and makes a partially
refunded invoice look open with a fake outstanding balance; (b) single
aggregate refund row per request - loses the per-payment audit trail that
makes reconciliation (Phase 15) possible; (c) wait for real gateway refund
APIs - Stripe is unimplemented and Razorpay refunds are dashboard-first;
recording the truth staff-side now keeps the ledger honest meanwhile.

**Reason**: Every money row is a recorded fact: credit notes reference
exactly one payment, amounts are capped by the paid amount, and the
invoice state machine stays simple (paid/open only transitions the
existing statuses). This is the accounting-correct model for the phase's
budget; the gateway-integration path can be added behind the same
service method when a real gateway credential exists.

---

## DECISIONS-029 - Stage B Phase 15: bank-statement reconciliation with deterministic matching, no guessing

**Decision**: Staff upload a bank-statement CSV (strict documented
columns: `date, description, amount_minor, currency`; ISO dates, integer
minor units). Each row is matched by deterministic rules, in order: (1)
the description references an invoice number (`INV-######`) and the
amount equals that invoice's remaining due in its currency -> matched and
recorded as a manual payment through `PaymentService.record_manual` (the
same audited path as a hand-entered transfer); (2) a referenced invoice
with a disagreeing amount/currency/status is flagged `amount_mismatch` or
`unmatched`, never recorded; (3) without a reference, exactly one open
invoice with that remaining due -> matched with an explanatory note; (4)
several candidates -> `ambiguous`; (5) otherwise `unmatched`. A row
matched earlier in the same statement pays the invoice in full, so a
second row for it is refused (`not open`). Re-importing the same file is
rejected on the SHA-256 content hash - no double payments. Rows never
create partial payments: a bank row must equal a full remaining due,
because guessing how to split a payment would be inventing money.

**Alternatives**: (a) fuzzy matching (amount ± tolerance, description
similarity) - silently creates wrong ledger entries and hides mismatches;
(b) CSV column auto-detection - banks differ infinitely; a fixed format
with hard validation errors (line numbers in messages) is teachable and
testable; (c) apply arbitrary partial payments from statement rows -
requires an allocation policy that does not exist yet.

**Reason**: Reconciliation is the control that catches money errors, so
its own logic must produce zero false positives. Every decision is
stored on the row (`matched/unmatched/ambiguous/amount_mismatch` +
human-readable note), so an operator can review and act manually; the
system records only what it can prove.

---

## DECISIONS-030 - Stage B Phase 16: in-process Prometheus metrics behind staff RBAC, no exporter dependency

**Decision**: Metrics are recorded by an outermost middleware into an
in-process registry (`app/core/metrics.py`) and exposed at
`GET /api/v1/metrics` in Prometheus text format - hand-rendered, no
`prometheus_client` dependency. Series: `bl_requests_total
{method,route,status}`, a latency histogram (`_bucket/_sum/_count`, all
buckets always present including zero-filled ones) plus a `_max` gauge
per route. Cardinality is bounded by construction: routes are recorded
as the **prefix-included path template** (resolved from FastAPI's
effective route context, falling back to the Starlette route and then
`unmatched`) - never raw request paths. The endpoint sits behind
staff/admin RBAC: scraping must present credentials, there is no
unauthenticated metrics leak. `/health` (liveness, no DB) and `/ready`
(DB `SELECT 1`) were already present and are documented for scraping.

**Alternatives**: (a) `prometheus_client` - one more dependency for
~80 lines of code we can own and test byte-exactly; (b) an
unauthenticated `/metrics` - standard for internal clusters but this
build runs anywhere, including exposed demo ports; (c) OpenTelemetry
tracing - valuable later, out of the phase's budget.

**Reason**: The registry is per-process and honest about it (documented
in the runbook); observability here is about having dependable signals
(counts, latency, slowest-request) without new infrastructure. Ops
practice - probes, logs, migrations, backups, incident checklists - is
written down in `docs/OPERATIONS.md` so it can actually be followed.

---

## DECISIONS-023 - Phase 11: Redis-backed rate limiter, fail open on store outage

**Decision**: When `REDIS_URL` is set, the sliding-window limiter moves to a
Redis sorted set (`bl:rl:<sha256(key)>`): each check prunes entries older
than the window, counts the remainder, and only records the hit when under
the limit (rejected attempts do not extend the window - a retry storm
cannot permanently lock a key). The check-then-write is two round-trips, so
concurrent requests can slightly over-admit; this is accepted because the
bias is permissive, never stricter than configured. Without `REDIS_URL` the
behaviour is unchanged (in-process limiter, same interface). If Redis is
unreachable, checks fail **open** (request allowed) with a loud
`rate_limiter_unavailable` warning.

**Alternatives**: (a) fail closed on Redis outage - one blip would lock all
authentication out of the system, converting a cache outage into a total
one; (b) fixed-window INCR/EXPIRE - simpler but allows 2x bursts at window
boundaries; (c) Lua script for full atomicity - strictest, but harder to
test and the over-admit race has no security consequence for auth limits.

**Reason**: The limiter exists to slow brute force, not to be a single
point of failure. Keeping the in-process limiter as the zero-config
default preserves the dev/test/E2E behaviour and keeps `fakeredis`-based
tests honest (real sorted-set semantics, injectable clock).

---

## DECISIONS-024 - Phase 11: container demo stack shape

**Decision**: `infra/docker-compose.yml` runs the full demo: Postgres,
Mailpit, Redis, backend (multi-stage, non-root image; command runs
`alembic upgrade head`, then `python -m app.scripts.seed --if-empty`, then
uvicorn), the APScheduler billing worker (`python -m app.worker`, gated on
backend health so migrations have completed), and the frontend as the Vite
dev server with the API proxy target pointed at the backend service
(`VITE_API_PROXY=http://backend:8000`).

**Alternatives**: (a) build the frontend static bundle and serve behind
nginx - closer to production, but the demo would diverge from the dev
workflow and need a second proxy config for the API; deferred to Stage B;
(b) seed inside the entrypoint unconditionally - wastes ~10 minutes on
every restart; (c) run migrations from the worker only - couples worker
startup to API startup order.

**Reason**: One command must reproduce the developer experience
(`docs/E2E.md` environment) with zero host tooling beyond Docker. The
`--if-empty` seed flag makes restarts fast while the first run remains
complete. Images run as non-root with locked deps (`uv sync --frozen`).

---

## DECISIONS-031 - Stage B Phase 18: register rate limit + trusted proxy headers

**Decision**: Two hardening fixes from the Phase 18 security review:

1. **`POST /auth/register` is now rate limited**: 5 accounts per IP per
   hour (`REGISTER_RATE_LIMIT` / `REGISTER_RATE_WINDOW_SECONDS`),
   matching the pattern of the existing login/forgot/reset limiters.
   Registration was the only auth endpoint without a limit, and it does
   an Argon2 hash (deliberately CPU-heavy) plus a DB insert per call.
2. **uvicorn now runs with `--proxy-headers --forwarded-allow-ips="*"`**
   (backend Dockerfile CMD and the compose backend command). Before
   this, the compose nginx tier proxied `/api` to uvicorn without
   forwarded-header trust, so `request.client.host` was the nginx
   container IP for every client - per-IP rate limits (login, register,
   forgot, reset) would have been shared across all users behind the
   proxy, and an individual attacker could not be throttled correctly.

**Alternatives / trade-offs (stated honestly)**:
- Trusting `X-Forwarded-For` with `--forwarded-allow-ips="*"` is safe
  only while the backend is not directly reachable by untrusted
  clients; anyone who *can* connect directly can spoof the header and
  rotate rate-limit keys. The demo stack still publishes backend port
  8000 for developer inspection, so it accepts that trade-off in
  exchange for correct rate-limit keys behind the proxy. A hardened
  deployment would stop publishing 8000 and scope
  `--forwarded-allow-ips` to the proxy's IP/CIDR.
- Dependency audit: pip-audit cannot run on this Windows host (it
  builds `cffi` from sdist and no MSVC toolchain is present), so the
  locked backend requirements were audited against the OSV.dev batch
  API directly (the same vulnerability database pip-audit queries) -
  43 pinned packages, none vulnerable. `npm audit --omit=dev` found 2
  moderate advisories in `react-router-dom` 6.28; fixed by upgrading
  to 7.18.5 (0 vulnerabilities after; vitest 12/12 and the production
  build pass, E2E re-run green).

**Reason**: Both were real gaps found by review, not theoretical:
the register endpoint was exploitable CPU/DB pressure, and the proxy
breakage would have made per-IP limits global in the demo stack.

---


## DECISIONS-032 - Stage C Phase 20: server-side session revocation (denylist, fail-open)

**Decision**: Access tokens now carry a `jti` claim, and a revocation store
rejects listed tokens before any database lookup:

1. **Logout revokes the token**: `POST /auth/logout` denylists the token's
   `jti` with a TTL equal to the token's remaining life. The cookie is still
   cleared; the replayed token now fails authentication (previously it stayed
   valid for up to 24 hours).
2. **Password reset revokes all sessions**: `AuthService.reset_password` sets
   a per-user cutoff (by token `iat`), so every token issued before the reset
   dies - not just future logins.
3. **Storage mirrors the rate limiter (DECISIONS-023)**: `REDIS_URL` set ->
   shared Redis denylist (`bl:rev:jti:*`, `bl:rev:user:*`, bounded TTLs);
   empty -> per-process in-process store (best effort, resets on restart).
4. **Fail open on store outage**: if the store is unreachable, `is_revoked`
   returns "not revoked" and logout returns 204 without revoking - logged
   loudly (`revocation_store_unavailable`), availability over strictness,
   same trade-off the rate limiter already made.

**Alternatives / trade-offs (stated honestly)**:
- A *fail-closed* revocation check would guarantee logout works, but any
  Redis outage would lock every user out of the system - rejected; it trades
  a narrow security window for total unavailability, and the outage window
  is already logged and observable.
- An *allowlist* (session table: token valid only if listed) would make
  revocation fail-closed by construction, but every request then depends on
  the store being up, and it reintroduces the session-table design the
  stateless-JWT decision avoided. The denylist is the smallest honest step:
  normal operation needs no store round trip beyond one Redis `GET`/`EXISTS`.
- Tokens minted before this rollout have no `jti`; they are still accepted
  (the `iat` cutoff covers them) so deploying does not force a global
  logout. No database migration was needed (nothing is persisted in
  Postgres).
- `InProcessRevocationStore` is honest about what it is: without Redis,
  "revoked" means revoked in that process only. Documented in
  `.env.example` and `docs/SCOPE_AND_LIMITATIONS.md`, not papered over.

**Reason**: Phase 19 shipped with an explicitly documented gap ("logout
cannot revoke"); a billing product needs a working logout. This is the
least-mechanism fix consistent with the existing Redis/fail-open decisions.

---

## DECISIONS-033 - Stage C Phase 21: real Stripe adapter (Payment Links + signed header webhooks)

**Decision**: The Stripe adapter is no longer a stub. `StripeGateway`
creates a Stripe **Payment Link** per checkout (form-encoded
`line_items[0][price_data]...` with `unit_amount` = integer minor units,
lowercase currency, invoice metadata), stores the link id (`plink_...`) as
the payment's `gateway_payment_id`, and hands the hosted Checkout URL back
to the caller - the same Payment-Links shape the Razorpay adapter uses.

Webhooks: `POST /webhooks/stripe` verifies the `Stripe-Signature` header
per Stripe's scheme - `t=<ts>,v1=<hex>` where the HMAC-SHA256 is over
`"<t>.<raw body>"` keyed by the new `STRIPE_WEBHOOK_SECRET` setting, every
`v1` compared with `hmac.compare_digest`, and the timestamp rejected when
outside a 300s tolerance (replay protection). Supported events:
`checkout.session.completed` (ref = the session's `payment_link` field -
the reference stored at checkout) and `checkout.session.expired`.

**Alternatives / trade-offs (stated honestly)**:
- Checkout Sessions created directly (`/v1/checkout/sessions`) were the
  alternative; Payment Links keep both real gateways structurally
  identical (link id as stored reference, hosted URL handed to the
  customer, webhook maps back by link id), so no new columns, statuses,
  or payment flows were needed.
- The webhook ref is taken from `data.object.payment_link` only. A
  completed session without that field is rejected, not matched by some
  other field - the no-guessing rule (DECISIONS-029) applied to Stripe.
- The 300s timestamp tolerance is Stripe's recommended default; a longer
  window would widen replay exposure, a shorter one risks dropping
  legitimate retries through slow networks.
- Live keys are still never exercised in this build (no Stripe account on
  the host); correctness is pinned by MockTransport unit tests asserting
  exact request bytes and full integration tests with real HMAC headers.
  This is documented in `docs/SCOPE_AND_LIMITATIONS.md`.

**Reason**: `CheckoutRequest` already offered `gateway: "stripe"` and the
config already had `STRIPE_SECRET_KEY`; shipping a stub that errors loudly
was honest but left one of the two most-wanted gateways unimplemented.

---

## DECISIONS-034 - Stage C Phase 22: scheduled pg_dump backups + verified restore drill

**Decision**: The `backup` compose service (image `postgres:16-alpine`,
opt-in via the `backups` profile) runs `infra/backup/backup.sh`: a
`pg_dump -Fc` loop (`BACKUP_INTERVAL_HOURS`, default 24) into the
`pgbackups` volume, with a `sha256sum` manifest per dump and retention of
the newest `BACKUP_RETENTION_COUNT` (default 14). `BACKUP_ONESHOT=1`
supports externally-driven schedules (host cron). `restore.sh` verifies
the manifest, refuses to restore over the live database, and needs
`--replace` for destructive targets. `drill.sh` is the repeatable drill:
one-shot dump -> checksum-verified restore into a throwaway database ->
row-count comparison of core tables -> drop. `docs/BACKUPS.md` is the
runbook with measured values.

**Alternatives / trade-offs (stated honestly)**:
- WAL archiving / PITR would cut the recovery window from hours to
  seconds, but needs continuous archiving infrastructure (sidecar,
  object storage) that does not exist on this single host. Chosen gap,
  documented: recovery point = last dump.
- A volume snapshot would be faster, but snapshots are opaque: they are
  only restorable if the Docker storage backend is healthy, and cannot be
  version-inspected. Logical dumps are self-describing, checksummed, and
  restorable into any Postgres 16.
- The drill restores into a throwaway database (`brightloop_drill`) and
  compares row counts, then drops it - the promotion step in the runbook
  is deliberately manual (`DROP live; RENAME scratch`) so the destructive
  action always has a human in the loop.
- Off-site copies are not automated; the runbook documents a one-liner to
  copy the volume out. Single-host durability is an accepted limitation.

**Measured (drill, 2026-11-15)**: 7.3 MB dump, checksum OK, restore clean,
row counts matched exactly (users 2084, products 63, plans 71, prices 80,
subscriptions 2102, invoices 29434, payments 22967).

**Reason**: Phase 19 shipped with "no backups/DR" as an explicit gap. The
least-mechanism fix that closes it without new infrastructure is scheduled
logical dumps plus a *proven* restore path - a backup that has never been
restored is a hope, not a capability.

---

## DECISIONS-035 - Stage C Phase 23: Prometheus/Grafana profile + bearer scrape token

**Decision**: `/api/v1/metrics` accepts a second authenticator: a static
bearer token (`Authorization: Bearer <METRICS_SCRAPE_TOKEN>`, constant-time
compare; unset/empty disables token scraping) alongside the existing
staff/admin session cookie. The `monitoring` compose profile ships a
Prometheus server (`infra/monitoring/prometheus.yml` scraping
`backend:8000` with that token) and Grafana with auto-provisioned
datasource + a Brightloop dashboard (`infra/monitoring/grafana/`).

**Alternatives / trade-offs (stated honestly)**:
- An unauthenticated metrics endpoint was rejected outright - the doc and
  DECISIONS-030 promised there would never be one.
- Session-cookie scraping would require the scraper to log in and hold a
  rotating JWT; a static, rotatable token is the standard scraping model.
- A metrics-bearer dependency is new code in the auth path; it is covered
  by four tests (accepted, wrong token, customer cookie 403, unset token
  401) and the cookie path is unchanged for humans.
- The dashboard's four panels only query series that actually exist
  (`bl_requests_total`, `bl_request_duration_seconds_*`); nothing invented.
- Alerting is still not bundled: alert rules are environment-specific
  (route mail/Slack/PagerDuty). Honest gap, restated in the scope doc.

**Measured (2026-11-15, demo stack)**: Prometheus `up{job="brightloop-backend"}`
= **1** with `bl_requests_total` series flowing; Grafana `/api/health` 200
(v13.3.1), datasource uid `prometheus` health OK, dashboard
`brightloop-billing` provisioned (HTTP 200).

**Reason**: Phase 19 listed "no Prometheus server wired" as a gap. This
closes it with the smallest mechanism that keeps the no-unauthenticated-
metrics promise.

---
## DECISIONS-036 - Stage C Phase 24: hardened production deployment (standalone compose)

**Decision**: `infra/docker-compose.prod.yml` is a *standalone* production
stack (not an overlay of the demo stack, so demo properties cannot leak in
via merge semantics), verified end to end on 2026-11-15:

- **Only ingress is the TLS edge** (`nginx:1.27-alpine`, :443, TLS
  1.2/1.3, HSTS + nosniff + frame-DENY). Backend and database have **no
  published host ports** - which is what makes trusting
  `X-Forwarded-For` safe here: uvicorn trusts it only from the edge's
  static IP (172.28.0.5; all services have explicit IPs on the
  172.28.0.0/24 network), and clients cannot reach the backend directly
  to spoof the header.
- **Secrets are required, not defaulted**: `infra/prod.env.example` ->
  `infra/.env` (gitignored); missing values fail `compose up` via
  `${VAR:?}`; `APP_ENV=production` makes the settings guard refuse dev
  sentinels and force secure cookies.
- **No synthetic seed.** The first admin is created by the new
  `app.scripts.create_admin` (env-driven, idempotent, validates the email
  with the same `EmailStr` rule as the API and the password against the
  app policy). Demo seed data never touches a production database.
- `infra/gen-dev-certs.sh` documents the self-signed path as dev-only;
  real deployments mount a CA-issued pair. `docs/DEPLOYMENT.md` is the
  runbook with the measured smoke checklist.

**Alternatives / trade-offs (stated honestly)**:
- A compose *overlay* would avoid duplicating service definitions but
  cannot remove the demo stack's published ports or dev defaults; the
  drift risk of a standalone file was judged smaller than the risk of
  demo properties surviving into production by merge semantics.
- Static IPs on a custom subnet are mildly unusual, but they are the
  smallest mechanism to scope forwarded-header trust without firewall
  tooling. They also bit back once (see DECISIONS-037): the worker
  auto-assigned the edge's reserved IP until every service got an
  explicit address.
- Single host, file-based secrets, manual cert rotation, no ACME, no
  failover - all documented limitations in `docs/DEPLOYMENT.md`, not
  silently accepted.

**Measured (smoke test, 2026-11-15)**: health via edge **200** (TLS,
self-signed); direct backend :8000 and db :5432 from the host
**refused**; login `Set-Cookie` carried **`HttpOnly; SameSite=lax;
Secure`**; register rate limit returned **429** on the 6th attempt across
6 *different* spoofed `X-Forwarded-For` values (spoofing ignored, real
client IP keyed). Bootstrap admin created and logged in successfully.

**Reason**: Phase 19's scope doc said "it is a demo, not a hardened
deployment"; this closes that gap with a deployment path that is actually
verified, not just described.

**Update (2026-11-22, Phase 56 deployment verification)**: two routing
defects found and fixed while rebuilding the stack.

1. The `backup` service had no static address, so after a host/Docker
   restart it could be allocated `172.28.0.5` before the edge started;
   the edge then failed with "Address already in use". The backup
   container is now pinned to `172.28.0.50`, outside every other
   assignment. (2026-11-23 follow-up: Alertmanager did exactly the same
   thing, so all opt-in services are now pinned too - Prometheus `.51`,
   Alertmanager `.52`, Grafana `.53`, Mailpit `.54`.)
2. The edge proxied *everything* to the frontend, which intentionally
   returns 404 for `/webhooks/` and overwrote `X-Forwarded-For` with the
   edge's address. The edge now proxies `/api/` and `/webhooks/` straight
   to the backend and only the SPA to the frontend. This makes gateway
   callbacks reachable and preserves the real client IP that the backend
   trusts from the edge's static address.

Verified after the fix: `https://localhost/` **200**, `/api/v1/health`
**200**, `/api/v1/ready` **200**, TLS 1.2 and TLS 1.3 both **200**,
unsigned `POST /webhooks/chaos` reaches the backend and is rejected as
**400** (signature, not 404), and Prometheus scrapes
`bl_ledger_invariant_violations_total 0`.

---

## DECISIONS-037 - Stage C Phase 24: fixed a latent compose-command bug (amends DECISIONS-031)

**Decision**: While bringing up the production stack, the backend
container failed with `sh: --proxy-headers: not found`. Root cause: in
both compose files, the backend `command: >` folded block had its
continuation lines indented *deeper* than the block's base indentation.
YAML preserves literal newlines for more-indented lines, so `sh -c`
received a multi-line script in which `--proxy-headers
--forwarded-allow-ips ...` was a separate command *after* uvicorn - which
blocks forever, so the flags never applied.

**Impact (measured, not assumed)**: `docker exec ... /proc/1/cmdline` on
the running *demo* backend confirmed uvicorn was launched **without**
`--proxy-headers --forwarded-allow-ips '*'`. Uvicorn's own default has
proxy-headers enabled but trusts only `127.0.0.1` by default, so behind
the demo nginx tier `X-Forwarded-For` was **not** trusted and the demo's
per-IP rate-limit keys were the proxy's container IP - i.e. DECISIONS-031
did not actually take effect in the demo stack, despite being recorded as
done. The Dockerfile CMD (exec-form array) was always correct; only the
compose `command:` overrides were broken.

**Fix**: both compose commands flattened so every continuation line sits
at the base indent (folded into a single `sh -c` line); verified via
`docker compose config`. The production stack additionally scopes trust
to the edge's static IP instead of `*` (DECISIONS-036). The demo stack
must still be recreated (`docker compose up -d backend`) to pick up the
fix.

**Reason**: Honesty rule - a recorded decision that never took effect is
worse than an undocumented gap. The demo verification gap existed because
E2E tests hit uvicorn directly (no proxy), so the header-trust path had
no automated coverage. Noted as a follow-up: an E2E case asserting the
rate limiter sees the real client IP through the proxy.

---
## DECISIONS-038 - Stage D Phase 26: alerting rules + domain metrics + (deliberately unrouted) Alertmanager

**Decision**: Three additions that make the existing metrics endpoint
alert-worthy:

1. **Domain counters** (`app/core/metrics.increment_counter`): payments
   (`applied|failed|replay|recorded`), refunds, webhook outcomes
   (including `rejected` - counted at the webhook route for any
   signature/parse/reference failure), email sends (`sent|failed`).
2. **DB-derived gauges at scrape time** (`/metrics`): `bl_db_invoices_open`,
   `bl_db_invoices_past_due`, `bl_db_subscriptions_past_due`. The billing
   worker is a separate process with no HTTP listener, so in-process
   worker counters would be invisible to Prometheus - billing-state
   signals therefore come from the database, honestly labeled.
3. **Alert rules + Alertmanager** (monitoring profile): 8 rules in
   `infra/monitoring/alerts.yml` (backend down, 5xx, p95, payment
   failures, webhook-rejection bursts, email failures, past-due backlog
   and growth). Alertmanager ships with a *deliberately no-op* default
   receiver: rules fire in Prometheus/Grafana but delivery is
   environment-specific and is NOT faked - the config file documents
   where to plug a real webhook/email receiver.

**Alternatives / trade-offs (stated honestly)**:
- A fake "success" receiver would make the demo look complete while
  delivering nothing; a no-op receiver is honest and visible in the UIs.
- Thresholds are demo defaults (e.g. past-due backlog > 5); calibrating
  them needs real traffic weeks, which this build does not have.
- Scrape-time DB queries add 3 COUNTs per 15s scrape; negligible, and
  they degrade gracefully (gauges omitted + warning logged) if the DB is
  down (the readiness probe goes red independently).

**Real bug found and fixed while verifying** (two, in fact):
1. `handle_validation_error` embedded FastAPI's raw `bytes` body in the
   error details; `json.dumps` then raised inside the handler, so a
   request with a missing/mismatched Content-Type got a **500** instead
   of 422. Found by hand-testing the demo stack; fixed with `_jsonable`
   (bytes -> lossless repr) + 2 regression tests. Verified live: the same
   request now returns 422.
2. A missing trailing newline in the domain-counter exposition glued the
   next HELP line onto the last sample, which made Prometheus reject the
   whole scrape (`up == 0`). Found via the alert `BrightloopBackendDown`
   itself going pending - the alerting caught its own wiring bug. Fixed,
   regression-tested, `up` back to 1.

**Measured (2026-11-16, demo stack)**: 8 rules loaded by Prometheus;
`bl_webhooks_total{gateway="stripe",result="rejected"} 1` visible in
Prometheus seconds after a bad webhook; `bl_db_invoices_past_due` = 7103
(real seeded data); `up{job="brightloop-backend"}` = 1; Alertmanager
`/-/healthy` 200; Grafana datasource health 200 with the new "Active
alerts" panel; `ALERTS` shows `BrightloopPastDueGrowth` firing and
`BrightloopPastDueBacklog` pending against real data.

**Reason**: The Stage C report listed "no alerting" as the top remaining
post-launch-ops gap. This closes the rules/signal half with measured
signals only; the delivery half is documented as intentionally open.

---
## DECISIONS-039 - Stage D Phase 27: dunning ladder (scheduled reminders, final notice, automatic suspension)

**Decision**: A collection ladder for overdue open invoices, run by the
worker after every billing cycle (same transaction) and triggerable by
admins (`POST /api/v1/admin/dunning/run`):

- Schedule from `DUNNING_SCHEDULE_DAYS` (default `0,3,7,10`), days past
  the invoice due date; strictly increasing, validated at parse time.
- Step kinds by position, not content: second-to-last step =
  `final_notice`, last step = `suspend` (subscription ->
  `expired` per the state machine `past_due -> expired`), all earlier
  steps = `reminder`. Changing the schedule length re-weights the
  ladder automatically.
- One attempt per step per invoice, keyed by
  **`(invoice_id, attempt_number)`** with a DB unique constraint; a
  re-run is a no-op for steps already taken.
- Only invoices on `active`/`past_due` subscriptions are collected; a
  payment landing mid-ladder takes the invoice out of `open` and the
  ladder stops for it (subscription returns to `active` via the
  existing payment-application path).
- The attempt is recorded even when email delivery fails
  (`email_sent=false`): re-sending on every worker tick would spam the
  customer during a persistent SMTP outage. Delivery failures are
  alerted via the new `bl_dunning_total` counter plus Phase 26's
  `bl_email_send_total` instead.

**Real design bug caught by the database during testing**: the first
implementation keyed idempotency on `(invoice_id, kind)` - but the
default schedule contains TWO `reminder` steps, so the second reminder
violated the unique constraint (`uq_dunning_invoice_kind`). The natural
key is the step position, not the kind (kinds legitimately repeat).
Fixed in the model, the migration (rebuilt via downgrade/upgrade), and
the skip-check (now keyed on `attempt_number == index + 1`); the
regression is exactly the ladder test that failed.

**Trade-offs stated honestly**:
- This is a reminder-based ladder, not gateway-retry-based: there are
  no stored payment methods to re-charge, so failed gateway charges are
  never re-attempted automatically (real card retries need
  gateway-side subscription features). Documented in
  `docs/SCOPE_AND_LIMITATIONS.md`.
- Suspended subscriptions use `expired` (the state machine has no
  "suspended" state; `past_due -> expired` already existed). Reactivation
  after payment is staff/manual, not automated.
- The ladder scans all open invoices each worker tick (one indexed
  query); the DB unique constraint makes concurrent double-runs safe
  at the storage level.

**Measured (2026-11-16, this host)**: pytest **233/233** (227 + 6 new
dunning tests: schedule parsing, full ladder -> suspension with 4
attempts, progressive stepping + idempotent re-run, payment mid-ladder
stops collection, broken-sender flags `email_sent=false`, admin API
run/list); ruff clean; mypy clean (71 files); migration
`0011_dunning` applied and re-verified via downgrade/upgrade on the
dev DB.

---
## DECISIONS-040 - Stage D Phase 28: GDPR data tooling (export + anonymizing erasure + retention)

**Decision**: Data-subject rights as API endpoints, layered like
everything else (router -> service -> repositories):

- `app/services/gdpr.py`: `export_customer_data` (one JSON document of
  the subject's profile, subscriptions, invoices + line items, payments,
  refunds, dunning attempts) and `erase_customer` (anonymization).
- Routes: `GET /me/export`, `POST /me/erasure` (self-service) and
  `GET/POST /admin/users/{id}/export|erasure` (admin-handled requests).
- `app/services/retention.py`: used/expired password-reset tokens are
  purged after `RETENTION_RESET_TOKEN_DAYS` (default 30); wired into the
  worker's `run_once`.

**The core call - anonymization, not deletion**: invoices, payments and
refunds carry a statutory retention duty (tax/accounting, GDPR
Art. 17(3)(b)) and their foreign keys are RESTRICT, so hard deletion is
both wrong and impossible. Erasure instead replaces the email with
`deleted+<id>@erased.example.com`, blanks the name, breaks the password
(`!erased:<uuid>`), deactivates the account, deletes reset tokens and
revokes all sessions server-side (user-wide revocation cutoff from
Phase 20). The books keep balancing; the person's data is gone.

**Integration bug caught by tests**: the first placeholder
(`@invalid`, then `@anonymized.invalid`) was rejected by pydantic's
`EmailStr` on `GET /admin/users` - email-validator refuses every
special-use TLD. `erased.example.com` (RFC 2606-documented, syntactically
valid, never deliverable) was chosen and the reasoning is commented in
the code.

**Trade-offs stated honestly**:
- Admin accounts are operator records, outside the self-service erasure
  flow (400 by policy); a departing admin is removed by a fellow admin
  after demotion.
- Logs and backups predating an erasure still contain the original
  email until their own retention expires; this is inherent to backups
  and stated here rather than hand-waved.
- No consent-tracking ledger yet; export/erasure cover access and
  erasure rights only.
- No admin UI for these flows (API-only; curl/OpenAPI is the interface).

**Correction to the Phase 27 record**: the full-suite count recorded
there (233) was a dot-count error; the true count at that commit was
234 (verified by collection: current total 241 = 234 + 7 new GDPR
tests). Recorded here because measured numbers must be right.

**Measured (2026-11-16, this host)**: pytest **241 passed / 0 failed**
(7 new in `tests/test_gdpr.py`: own-data-only export incl.
content-disposition, payments+refunds in export, admin-vs-customer
RBAC, erasure anonymization with financial rows surviving + sessions
revoked + email now `EmailStr`-valid, double-erasure 409 + admin-erase
refusal, reset-token deletion on erasure, retention purge); ruff clean;
mypy clean (74 files).

---
## DECISIONS-041 - Stage D Phase 29: automated checksum-verified off-site backup copy-out

**Decision**: `infra/backup/offsite.sh` runs after every successful
local dump (invoked by `backup.sh` when `OFFSITE_DIR` is set; the
compose `backup` service ships it on with `OFFSITE_DIR=/offsite`
bind-mounted to `infra/offsite-backups/`). Contract, in order:

1. verify the newest dump against its `.sha256` manifest - a corrupt
   dump is never copied;
2. copy dump + manifest via temp-file-then-rename (no half-written
   copies visible at the destination);
3. re-verify the sha256 AT the destination (transfer integrity);
4. prune old copies (`OFFSITE_RETENTION_COUNT`, default 14);
5. record `offsite.status` (`OFFSITE_OK <file> <utc>` /
   `OFFSITE_FAILED <reason> <utc>`) in both `/backups` and the off-site
   dir; exit non-zero on any failure.

**Honest default, stated everywhere it matters**: the shipped
destination is a bind-mounted directory - a second location on the same
Docker host, not a different machine. That already beats the Phase 22
state (single volume), but a genuinely remote target is deployment
specific; the docs say exactly what to swap (NFS/SMB mount for the
destination, or an rclone/S3 push replacing the script) and which part
is the contract (verify -> copy -> re-verify -> status, never faking
success).

**Measured (2026-11-16, drill on this host)**:
- Clean cycle: 7.3 MB dump; `OFFSITE_OK
  brightloop_20261116T094349Z.dump`; the destination file's sha256,
  computed independently on the HOST (not in the container), matched
  the manifest byte-for-byte.
- Failure path: a planted corrupt dump was refused -
  `OFFSITE_FAILED checksum_local`, exit code 1, nothing copied to the
  off-site directory (verified absent).
- `docker compose config` validates the amended service.

---
## DECISIONS-042 - Stage D Phase 30: secrets guard (repo scanner as CI job) + rotation runbook

**Decision**: A guard rail against the most likely secrets accident
(something committed by mistake), plus the operator knowledge for when
it happens anyway:

- `scripts/check_secrets.py` (stdlib only): scans every git-tracked
  file for PEM private keys, cloud/token literal formats (AWS, Slack,
  Stripe/Razorpay live keys), and non-placeholder values assigned to
  credential-named variables (keyword must END the name, so prose
  constants like `PASSWORD_POLICY_MESSAGE` are not flagged). Exemptions
  are explicit and minimal: `*.example`/template files (secrets ship
  only as examples), and `DEMO_VALUES` - the documented demo
  credentials that are public by design. Any `.env`-shaped tracked file
  fails regardless of content. Wired into CI as the first job
  (`secrets-check`).
- Rotation runbook in docs/OPERATIONS.md: rotate first / clean second;
  per-secret blast radius (JWT_SECRET rotation = all tokens die;
  webhook secrets need a gateway-first overlap window; metrics token
  and DB password sequences; dumps that left the host count as
  readable).
- Honest scope statement: no secrets manager is integrated; the
  settings layer consumes plain env vars, so Docker secrets / SSM /
  Vault can be added per deployment without code changes, preserving
  the fail-loud compose guards (`${VAR:?...}`).

**Tuning during the build (measured)**: the first version flagged 15
false positives (test PASSWORD constants, message-name constants).
Fixed by (1) anchoring the credential keyword at the end of the name,
(2) stripping one layer of quotes before comparing values, and
(3) the explicit DEMO_VALUES allowlist. Final state: 195 tracked files
scanned, clean, exit 0. Detection proven by planting
`JWT_SECRET = "super-real-secret-value-9f8e7d6c"` in a tracked file:
scanner failed (exit 1, named the file+variable), plant reverted,
tree re-verified clean.

---
## DECISIONS-043 - Stage E Phase 32: admin UI for the GDPR flows (Users page)

**Decision**: The Phase 28 GDPR endpoints (`GET /admin/users`,
`GET /admin/users/{id}/export`, `POST /admin/users/{id}/erasure`) were
API-only; this phase ships their UI:

- New admin-only page `/admin/users` (nav link visible to admins only;
  `RequireRole roles={["admin"]}` matches the backend's
  `require_roles(UserRole.admin)` - staff never see the page and the
  backend refuses them anyway).
- **Export**: per-row button downloads the subject's JSON inventory via
  a new `api.downloadText` client method (raw fetch, Content-Disposition
  filename parsed, error envelope still parsed). 2 unit tests.
- **Erasure**: two-step with **typed confirmation** - the confirm button
  stays disabled until the account's email is typed *exactly*
  (case-sensitive, deliberately strict for an irreversible action).
  Admin accounts and already-inactive accounts get no Erase button at
  all (the backend would refuse them anyway - UI mirrors policy).
- Backend: `GET /admin/users` gained a `q` substring filter
  (email/full-name ILIKE). Honest driver: the seeded dev DB holds
  thousands of users, so the unfiltered list could never reach past the
  oldest 100 - the E2E run itself exposed this (row not found). 1 new
  backend test.

**Measured (2026-11-16, this host)**: pytest **242/242**; ruff clean;
mypy clean (74 files); vitest **14/14** (2 new `downloadText` tests);
`tsc && vite build` clean; Playwright E2E **13/13** (2 new: export
produces `brightloop-personal-data.json` whose parsed content contains
the subject's email; erasure requires typed confirmation, shows the
anonymized identity, removes the row, and the erased account can no
longer log in). Secrets check clean (197 files).

---
## DECISIONS-044 - Stage E Phase 33: rate-limit E2E through the frontend proxy

**Decision**: Close the DECISIONS-037 follow-up ("through-the-proxy E2E
rate-limit case") with a limit-agnostic spec, `e2e/rate-limit.spec.ts`:

- Both tests run against the **Vite /api proxy** (browser UI fetches and
  Playwright `request.post` both hit `:5174/api/v1/...`, which proxies
  to the E2E backend) - the same wire a real deployment's edge path
  uses.
- The E2E backend deliberately raises `LOGIN_RATE_LIMIT` to 50 (so other
  specs never trip 429s; playwright.config.ts). The first draft assumed
  the default limit of 5 and failed with six 401s - a real catch. Rather
  than hard-coding either value, the spec **exhausts the bucket
  dynamically**: it POSTs failed logins with a unique throwaway email
  until a 429 appears (cap 60) and asserts the invariant properties:
  every pre-limit response is 401, the limit response is 429 with the
  `rate_limited` envelope and a positive `retry_after_seconds`, and a
  hot bucket then refuses even the CORRECT password from the browser UI
  (brute-force protection beats credential validity).
- The limiter keys on `login:{ip}:{email}`; unique emails per test mean
  no bucket is shared with other specs (300s window; the spec file sorts
  last alphabetically as extra safety).

**Measured (2026-11-16, this host)**: full E2E suite **15/15**
(37.9s; 2 new rate-limit tests); backend/ruff/mypy untouched this
phase. Secrets check clean.

---
## DECISIONS-045 - Stage E Phase 34: customer self-service data controls in the portal

**Decision**: The Phase 28 self-service endpoints (`GET /me/export`,
`POST /me/erasure`) existed but had no UI - only admins could serve
data-subject requests conveniently. New customer-only page
`/app/data` ("My data" nav link):

- **Download my data**: the JSON inventory via the Phase 32
  `api.downloadText` method; success note confirms the filename.
- **Erase my account…**: same strict typed-confirmation contract as the
  admin Users page (button disabled until the exact email is typed).
  On success the frontend also calls `/auth/logout` and navigates to
  /login - the erasure revokes every session server-side, so the local
  cleanup matches the server state.

**Measured (2026-11-16, this host)**: Playwright E2E **16/16** (new
self-service spec: UI registration -> portal export verified by parsed
download content -> typed-confirmation erasure -> redirect to /login ->
the anonymized account refuses login); `tsc && vite build` clean;
vitest **14/14**. No backend changes (endpoints existed).

---
## DECISIONS-046 - Stage E Phase 35: coverage reporting with an enforced gate

**Decision**: Coverage was never measured before - gates were green but
nobody knew the fraction. Now measured and enforced:

- `pytest-cov` added to the dev group; `[tool.coverage.run]` sources
  `app` minus `app/scripts` (operator utilities: seed, admin bootstrap,
  benchmark) and `app/worker.py` (its logic is exercised through the
  services it calls; the process wrapper is not testable meaningfully).
- **Measured baseline: 94%** (242 tests, 3430 statements, 218 missed).
  Weakest services named honestly: catalog_service 81%,
  subscription_service 85%, middleware 85% (error-path branches).
- `[tool.coverage.report] fail_under = 92`: deliberately 2 points below
  the measured value so one untested helper cannot block CI, but a real
  regression (a batch of untested code) does. Local plain pytest stays
  fast; CI's test step now runs `pytest --cov=app --cov-report=term`.
- Gate proven to bite: a subset run (`tests/test_gdpr.py` only) yields
  65% total and the run FAILS with "less than fail-under=92"; the full
  suite passes at 94%.

**Trade-off stated honestly**: line coverage measures execution, not
assertion strength - the 94% does not mean every branch is asserted.
The 218 missed lines are dominated by error/timeout branches that need
fault-injection harnesses; listed in the scope doc rather than chased
with fake tests.

---
## DECISIONS-047 - Stage E Phase 36: consent-tracking ledger (closes the last open compliance item)

**Decision**: An append-only consent ledger (GDPR Art. 7(1) puts the
burden of proving consent on the controller, so history is never edited
or deleted):

- Model `app/models/consents.py` + migration `0012_consents` (applied
  to the dev DB; downgrade/upgrade round-trip verified): rows of
  (user_id, consent_type, granted, source, created_at); types are the
  `ConsentType` enum (`terms`, `marketing_email`) - extensible by
  adding a member.
- Service: `record_consent` (append), `current_consents` (newest event
  per type; a type with no history reads as never granted - absence of
  proof is not consent), `consent_history` (full audit, newest first).
- API: `GET /me/consents`, `POST /me/consents` (self-service; unknown
  types rejected by the schema enum -> 422), and
  `GET /admin/users/{id}/consents` (admin-only full history).
- **Registration implies terms acceptance**: `register_customer`
  appends a `terms` consent (source "registration") - every account's
  ledger starts populated.
- GDPR export integration: the export's new `consents` section carries
  the subject's full history (personal data, and legally the proof the
  controller must keep). Erasure does NOT delete consent rows - the
  proof survives, pointing at the anonymized user (same policy as the
  financial records). Covered by a dedicated test.

**Latent bug found and fixed**: `DunningAttempt.kind` used a raw
`String(20)` column instead of the codebase pattern
`Enum(DunningKind, native_enum=False, length=20)`. Loaded rows were
plain strings, so `"kind": a.kind.value` in the GDPR export crashed for
ANY customer with dunning attempts - the existing export test only ever
saw an empty dunning list. Fixed in the model (coercion on load; the
stored VARCHAR data is unchanged, no migration needed) and covered by a
regression test that plants a dunning attempt and exports. The same
pattern was applied to the new consents column from the start.

**Measured (2026-11-16, this host)**: pytest **248/248** (6 new consent
tests incl. registration-implies-terms, newest-wins state, admin
history + export section, survival-through-erasure, and the dunning
regression); ruff clean; mypy clean (78 files); migration round-trip
verified; secrets check clean (201 files).

---
## DECISIONS-048 - CI #16 caught a real nondeterminism: consent history ordering on created_at ties

**What CI found that local runs could not**: CI #16 (the docs commit
after the Stage E close-out) failed the backend job:
`test_admin_can_read_full_history_and_export_contains_consents` got
`[True, False]` where newest-first `[False, True]` was expected. Root
cause: `consent_history` ordered by `created_at DESC, id DESC` - but
`id` is a random UUID (uuid4), NOT insertion-ordered. Two consent
events recorded sub-millisecond apart on the fast CI runner shared a
`created_at`, and the UUID tiebreak then ordered them like a coin
flip. The same test passed on this host every time because local
inserts were spaced further apart.

This is the same bug class as the Phase 27 dunning tie (fixed there
with the meaningful `attempt_number` tiebreak); here the tiebreak was
meaningless.

**Fix**:
- `consents.seq`: a monotonic `bigint identity` column (migration
  `0012_consents` edited before any production use and rebuilt on the
  dev DB via downgrade/upgrade, per the Phase 27 practice). Identity
  guarantees insertion-ordered monotonic values - a tiebreak that
  cannot lie.
- `consent_history`: `ORDER BY created_at DESC, seq DESC`.
- `current_consents`: same tie logic for "newest wins" -
  `ORDER BY created_at, seq` (a tie there would also have flipped a
  grant/withdraw state silently).
- Regression test: two rows planted with an IDENTICAL created_at
  (True inserted before False); the admin history must come back
  newest-first. Run repeatedly to confirm determinism.

**Measured (2026-11-16, this host)**: pytest **249/249** (new tie
regression test); ruff clean; mypy clean (78 files); migration
downgrade/upgrade round-trip verified; `seq` confirmed as
`generated by default as identity` in the live DB.

**Honest note**: this is the value of the remote CI run - a real
race-adjacent defect that three consecutive local full-suite runs
never reproduced. CI is not a formality.
## DECISIONS-049 - Phase 42: design-system refresh (Option A: token-first, zero-dependency)

**Decision**: After reviewing the UX patterns of Stripe/Chargebee/
Recurly/Paddle/Lago, the UI was refreshed via a **token-first design
system** rather than a Tailwind/shadcn rewrite (Option B - 2-3 phases
of markup churn with E2E risk was rejected for now; it can layer on
top later):

- `styles.css` rewritten as a design-token sheet: color/shape/spacing/
  typography tokens; light and dark themes are the same sheet re-skinned
  via `[data-theme="dark"]`.
- **Dark mode** with a pre-paint bootstrap in index.html (no flash of
  wrong theme), persisted in localStorage, honoring
  prefers-color-scheme; sun/moon toggle in the topbar.
- Inter font via Google Fonts (system fallback stack kept; self-host
  the woff2 for a fully offline production build later).
- Semantic status colors: badges for active/paid (green), trialing
  (blue), past_due (amber), expired/canceled/void (red) now consistent
  everywhere, including the new bar charts.
- Components: buttons (primary submit auto-styled, .btn-danger),
  inputs with focus rings, sticky blurred topbar, uppercase table
  headers with hover rows, tabular numerals for all money/count cells.
- New ui.tsx building blocks: `Skeleton` (replaces all 10 "Loading..."
  texts), `EmptyState` (icon + title + hint; customer empty states
  upgraded while keeping the exact E2E-asserted sentences), `ToastProvider`
  /`useToast` (auto-dismissing toasts; export actions confirmed),
  `StatCard` and `BarList` for the dashboard.
- Dashboard redesigned: four KPI stat cards (MRR, revenue this month,
  open receivables, overdue with an alert state) + a horizontal bar
  chart of subscription status mix. Honest constraint: the analytics
  snapshot has no time series, so NO sparklines were invented - charts
  show only what committed data supports.
- lucide-react added (tree-shaken icons: theme toggle, empty states,
  toasts) - the only new dependency.
- Every legacy class name and E2E-visible string kept: the 17 E2E tests
  passed UNCHANGED, and the whole visual layer changed beneath them.

**Measured (2026-11-17)**: `tsc && vite build` clean; vitest **14/14**;
Playwright E2E **17/17** (51.2s, unchanged specs); staging frontend
image rebuilt and serving the new UI (health 200 through the edge).

---

## DECISIONS-050 - Phase 43: self-hosted Inter font (no runtime CDN)

**Decision**: Inter is now bundled from `@fontsource/inter` (v5.3,
latin subsets of weights 400/500/600/700 - the only weights the UI
uses) instead of the Google Fonts CDN used in Phase 42:

- The woff/woff2 files are build-time assets: Vite hashes and emits
  them alongside the JS/CSS, served from our own origin with
  `Cache-Control: public, max-age=31536500, immutable`.
- A production deployment (Oracle this weekend) now has ZERO runtime
  requests to third-party CDNs - relevant for privacy, availability,
  and regions with unreliable access to Google services.
- Versioned via package-lock.json, so the font files are pinned and
  reproducible like every other dependency.
- The pre-paint theme bootstrap in index.html is untouched; only the
  three font <link> tags were removed.

**Measured (2026-11-17)**: `tsc && vite build` clean (4 woff2 files
emitted); vitest **14/14**; E2E **17/17**; staging frontend rebuilt -
served HTML contains no fonts.googleapis reference, the bundled CSS
has 4 @font-face rules, and a woff2 fetch through the TLS edge
returns 200 from our own origin.

---

## DECISIONS-051 - Phase 44: proration policy and the shared money path

**Decision**: plan changes are now possible and are **immediate**, with
this billing policy:

- The customer pays only the POSITIVE difference between the new and
  the old plan's value for the remainder of the current period
  (`new_remaining - old_remaining`, pro-rated by exact seconds with
  half-up integer rounding).
- Unused value is never refunded or converted to credit: a downgrade
  mid-period charges nothing and the unused amount is reported as
  `credit_forfeited_minor`, which the UI must show before confirming.
  Rationale: credit notes/balances are a whole subsystem (negative
  invoices, refund flows, reconciliation) and would have delayed the
  phase; this policy is explicit, honest, and reversible later.
- Trialing subscriptions swap plan with no charge at all; the first
  invoice after the trial is the new plan's full price.
- The preview is computed by `compute_amounts` in the billing engine -
  the SAME function that issues real invoices (discount rules
  included, including the `once`-discount "prior invoice" rule, which
  models the invoice the commit itself will create). A preview can
  therefore never disagree with the invoice that follows it, and a
  test asserts next-invoice preview == the actual renewal invoice.
- The proration invoice has ONE line item whose amount is the netted
  difference, so no negative amounts enter the ledger.
- A second identical change is rejected (409), so a double-click cannot
  issue a second invoice.
- Quantity is part of the change payload, so quantity changes are
  prorated by the same math (the legacy PATCH /quantity endpoint keeps
  its next-renewal semantics from DECISIONS-016).

**Measured (2026-11-18)**: pytest **261 passed** (12 new), coverage
**93.77%** (gate 92); ruff + mypy clean (79 files); vitest **14/14**;
Playwright E2E **18/18** (new admin plan-change test); staging backend
and frontend images rebuilt - `/plan-change/preview` and
`/plan-change` return 401 unauthenticated (live, auth-gated) while a
bogus action returns 404.

**Deferred**: customer self-service plan changes (Phase 45) reuse
these endpoints with owner-scoped permission; pending-at-renewal
changes and credit balances are possible future policies.

---

## DECISIONS-052 - Phase 45: self-service plan changes and a customer-safe catalog

**Decision**: customers can now change their own subscription's plan
(and quantity) from the portal, using the Phase 44 endpoints:

- Permission moved from "staff-only route" to
  "authenticated + service-level rules": owners may preview and commit
  changes on their OWN subscription only (ownership is enforced by
  `get_subscription`); staff keep full access.
- Customers must be current: `past_due` accounts get a 400 asking them
  to pay open invoices first; `paused`/ended subscriptions are blocked.
  Read-only previews remain available to everyone who can see the
  subscription, so a past-due customer can still see the cost.
- Plan changes are immediate and prorated exactly as in
  DECISIONS-051 - the customer sees the same preview the admin does,
  including the "unused time is not refunded" warning before confirming.
- New customer-safe endpoint `GET /catalog/plans?currency=XXX`
  (any authenticated user): returns ONLY active plans on non-archived
  products with a live price in that currency. The staff catalog
  endpoints stay staff-only, so drafts and archived prices are never
  exposed. Rationale: the plan picker must not leak unpublished pricing,
  and a customer cannot be expected to choose from an empty list.
- The plan-change panel is now a shared component used by both the
  admin subscriptions page and the customer portal - one implementation,
  two permission scopes.

**Measured (2026-11-18)**: pytest **264 passed**, coverage **93.78%**
(gate 92); ruff + mypy clean (79 files); `vite build` clean; vitest
**14/14**; Playwright E2E **19/19** (new customer self-service upgrade
test: preview -> confirm -> toast names the invoice -> the invoice is
visible on the customer's own invoices page). Staging rebuilt:
`/catalog/plans` returns 401 unauthenticated (live), app 200.

---

## DECISIONS-053 - Phase 46: Customer 360 is an admin-only aggregate of recorded rows

**Decision**: add `GET /admin/customers/{customer_id}/overview`, one
read-only view of a customer's billing life, and a "View 360" entry
point from the admin Users page.

- **Admin-only** (not staff): the response aggregates the customer's
  entire financial history (all invoices, payments, refunds, balances)
  in one payload; staff-facing screens already expose billing work
  through narrower scoped views. A test asserts staff and customers get
  403 here, including a customer requesting their own overview.
- **No new tables, no migration**: the overview composes existing
  rows. Totals are SQL aggregates over ALL rows for the customer, while
  the embedded lists return the newest 100 entries per kind (enough for
  a working view, and the totals stay exact regardless of list length).
- **Honesty rules**: nothing is estimated or forecast. `paid` sums
  succeeded payments, `refunded` sums refund rows, `open_balance` sums
  `total - amount_paid` for open invoices only, and `overdue_invoices`
  counts open invoices past due.
- **Multi-currency is never summed** into one number: each total is a
  list of `{currency, amount_minor}` and the UI renders them joined
  (e.g. "₹1,000.00 · $50.00"). Adding currencies would silently invent
  an exchange rate the platform does not have.
- **Recent activity** is built from real invoice/payment/refund rows
  sorted by their own timestamps - no synthetic events.
- Non-customer users are rejected with 400 (an admin account has no
  billing life to aggregate); unknown ids are 404.

**Measured (2026-11-18)**: pytest **268 passed** (4 new), coverage
**93.92%** (gate 92); ruff + mypy clean (81 files); `vite build` clean;
vitest **14/14**; Playwright E2E **20/20** (new Customer 360 test: search
the user, open the overview, see the real invoice number, subscription
plan and totals, then navigate back). Staging backend/frontend rebuilt;
`/admin/customers/{id}/overview` returns 401 unauthenticated while a
bogus sibling route returns 404.

---


## DECISIONS-054 - Phase 47: outbound email goes through a transactional outbox

**Decision**: every platform email (password reset, dunning notices) is a
row in `outbox_emails`, written in the same transaction as the business
change that triggered it, and delivered only after that transaction
commits.

- **Why**: the previous path sent inside the request/worker. A send that
  happened before a rollback could describe state that never existed (a
  reset token whose row vanished), and an SMTP outage silently lost the
  message. Enqueue-in-transaction makes the email exist if and only if the
  business fact does; post-commit delivery makes recipients see only
  committed facts.
- **Delivery**: the request middleware drains exactly the ids this session
  enqueued (`session.info["outbox_ids"]`), so a reset email goes out
  milliseconds after commit; the worker drains due rows every minute
  (batch 50) for retries. The session is the request transaction, so the
  drain runs only after the commit.
- **Retries**: exponential backoff 1, 2, 4, 8 ... minutes capped at 1 h,
  `MAX_ATTEMPTS=5`, then `dead` (kept for operators, body blanked). Rows
  are claimed with `FOR UPDATE SKIP LOCKED` plus a `sending` status;
  claims older than 10 minutes are reclaimed so a crashed worker cannot
  strand mail.
- **Sender contract changed**: `SmtpEmailSender.send` now logs, counts and
  **re-raises**. It used to swallow failures (to guarantee no 5xx and no
  user enumeration); with an outbox that would have marked undelivered
  mail `sent` - and did, in the first staging retry test. The outbox is
  now the layer that guarantees the caller's response is unaffected, so
  raising is both safe and required. A regression test exercises the real
  sender, not a stub.
- **`email_sent` renamed `email_queued`** on dunning attempts (migration
  `0013`): `true` now honestly means "durably queued", never "delivered";
  delivery is the outbox's job and may retry for hours.
- **At-least-once delivery** is accepted: a crash between SMTP accepting a
  message and the `sent` update can re-deliver. Duplicate reminders are
  the safe direction; the alternative (at-most-once) can lose a password
  reset.
- **Retention**: terminal rows (sent/dead) are purged after
  `RETENTION_OUTBOX_DAYS` (default 30); pending/sending rows are never
  purged because they are undelivered mail. Bodies are blanked the moment
  a row becomes terminal, so reset tokens do not outlive delivery.

**Measured (2026-11-18)**: pytest **276 passed** (7 outbox tests + updated
dunning/metrics tests), coverage **94.08%** (gate 92); ruff/mypy clean
(83 files). Staging: migration `0013` applied (`email_queued` present,
`outbox_emails` created). Immediate delivery proven end-to-end (forgot
password -> Mailpit received, row `sent`/1 attempt/body blanked). Retry
proven deterministically: Mailpit stopped (DNS confirmed failing), reset
request still returned 200 with the row `pending`, `attempts=1`,
`last_error` = `gaierror`, backoff 60 s; Mailpit restarted, the next due
worker tick delivered it (`sent`, `attempts=2`, body blanked, Mailpit
received the message).

---

## DECISIONS-055 - Phase 48: billing integrity is enforced by the database, and money mutations serialize

**Decision**: four invariants found missing by the Billing Ops audit are
now enforced in code and, where possible, by the database:

- **One live subscription per customer and plan.** `trialing`, `active`,
  `past_due` and `paused` are "live". A second create is rejected with
  409 (including the existing subscription id, so the caller can act on
  it) and the partial unique index
  `uq_subscriptions_customer_plan_live` closes the race. Cancelled and
  expired rows are excluded, so re-subscribing later stays legal.
  Rejected alternative: silently reusing/cancelling the existing
  subscription. Creating a subscription is an explicit request; mutating
  the customer's current one without telling them hides a billing change.
- **Migration `0014` refuses to run if duplicates already exist.** It
  prints the offending customer/plan pairs and aborts. Automatically
  cancelling one of two live subscriptions would be a business decision
  (which one? refund? notice?) disguised as a schema migration.
- **Proration prices each plan over its own interval, from the moment of
  the change.** The old plan's unused value uses the current period; the
  new plan's value uses a full period of the new plan starting `now`.
  Previously both used the old period, so a monthly -> annual change of
  equal annual cost was charged a month's worth of difference for a few
  days of service. `prorate_minor` still clamps the window to one period,
  so a change cannot invoice more than one new period up front.
- **Resume after the paid period has elapsed starts a fresh period now and
  invoices it.** Keeping the stale dates meant the next cycle issued an
  invoice for a window that had already passed while paused - a
  back-bill for service nobody received.
- **Money mutations take row locks.** Billing-cycle due rows use
  `FOR UPDATE SKIP LOCKED`, so overlapping worker/manual cycles cannot
  both invoice the same period; the loser skips the row. Subscription
  lifecycle mutations, invoice loads for payments/refunds and webhook
  gateway-payment lookups use `FOR UPDATE`, so two payments cannot both
  pass the remaining-due check and two plan changes cannot both apply.

**Why the database backstop matters**: the service check gives a clean
error in the normal path, but two concurrent requests can both read
"no live subscription" before either inserts. Only a unique index makes
that state impossible. The service still pre-checks so the common case
gets an actionable 409 rather than a database exception.

**Measured (2026-11-19)**: the same 16-check Billing Ops audit was run
against an isolated database before and after the fixes. Before: 10 PASS,
4 FINDING (duplicate live subscription accepted; monthly -> annual
charged 11,000 minor where the fair slice was ~0; resume back-billed an
elapsed 30-day period; two concurrent cycles issued two invoices for one
period). After, on a fresh database migrated through `0014`: **16/16
PASS** - duplicate rejected with 409 and one live row; cross-interval
charge equal to the fair value (delta 0); resume issued one fresh invoice
(period start age 0 s) and the next cycle added none; two simultaneous
cycles produced exactly one renewal invoice. pytest **282 passed** (6 new
integrity tests), coverage **94.07%**; ruff/mypy clean (83 files).

---

## DECISIONS-056 - Phase 49: one state model for past_due, suspension and plan overlap

**Decision**: a consistency review looked for rules that *contradict each
other* (not just bugs) and closed four real conflicts:

- **A plan change can no longer create the duplicate the overlap guard
  forbids.** Changing subscription A onto plan B while the customer
  already holds a live B passed the pre-check (create paths only) and then
  hit the partial unique index in the request commit, surfacing as a 500.
  `_resolve_change_target` now rejects it with the same 409 as creation,
  and `change_plan` flushes inside the service so the remaining
  concurrent-change race also becomes a 409. Stacking *different* plans is
  still allowed; the invariant is per customer and plan.
- **`past_due` is a property of the account, not of one invoice.** Paying
  one of two overdue invoices used to flip the subscription to `active`
  until the next billing cycle marked it `past_due` again - a one-cycle
  window in which the customer could change plans despite a delinquent
  invoice. Reactivation now requires that no other overdue open invoice
  remains (`has_other_overdue_invoice`).
- **Voiding the last overdue invoice restores `active`.** Waiving an
  erroneous charge used to leave the subscription permanently `past_due`
  with zero open invoices: no payment could arrive, and no API transition
  could clear it. The void path now applies the same last-overdue rule.
- **The suspension email no longer promises automatic reactivation.**
  Suspension sets `expired`, which is terminal (DECISIONS-039), and
  settling the invoice does not restore service. The notice now says the
  invoice settles the balance but does not restart the subscription, and
  points to starting a new subscription or support. This matches the
  actual state machine instead of contradicting it.
- **A full refund reopens the debt with a fresh due date.** Reopening was
  correct accounting, but keeping the original due date meant a refunded
  invoice was often already overdue: the next cycle marked the
  subscription `past_due` and the same dunning run could suspend the
  customer in one tick. The reopened invoice now gets
  `now + INVOICE_DUE_DAYS`; the original `issued_at` and number are kept.

**Intentional asymmetries kept and documented (not defects)**:

- Quantity changes via `POST /plan-change` are prorated immediately
  (DECISIONS-051/052), while the staff-only `PATCH /subscriptions/{id}`
  keeps next-renewal semantics (DECISIONS-016). Two paths, two explicit
  policies; the plan-change panel is the customer-facing one.
- A customer may hold live subscriptions on different plans (add-ons);
  only same-plan duplicates are forbidden.
- Cross-interval downgrades keep the paid period: unused time is never
  refunded, and a charge is clamped to one new period up front.

**Measured (2026-11-19)**: the three reproducible conflicts were probed
against the live API before and after: plan change into a held plan 500 ->
409; voiding the only overdue invoice left `past_due` -> now `active`;
paying one of two overdue invoices flipped `active` -> now stays
`past_due` (and still `past_due` after the next cycle). The refund
due-date conflict is pinned by a regression test. pytest **287 passed**
(5 new regression tests plus the dunning notice assertion), coverage
**94.04%** (gate 92); ruff/mypy clean (83 files).

---

## DECISIONS-057 - Service adoption: rent transport, never the ledger

**Decision**: third-party services may be adopted only as transport or
distribution beneath our own system of record. The full register lives in
`docs/INTEGRATIONS.md`; the policy is four hard lines:

1. **No vendor owns the ledger.** Subscriptions, invoices, payments,
   refunds, credit notes and tax amounts stay in our PostgreSQL. A vendor
   may move money or carry a message; it may never be the source of truth
   for a recorded amount or state. This rejects merchant-of-record
   platforms (Paddle, Lemon Squeezy) and hosted subscription engines
   (Stripe Billing, Chargebee, Recurly) as substitutes for the product.
2. **Nothing external sits in the renewal path.** The billing cycle and
   dunning ladder must complete with every vendor offline. Checkout-link
   creation, email and tax lookup are side effects retried from our own
   rows (outbox, invoice, stored rate).
3. **No client-side third-party code.** No CDN scripts, fonts, support
   widgets, analytics or session replay in the SPA (DECISIONS-050). This
   rejects Intercom/Zendesk widgets and GA4/Hotjar.
4. **Personal data leaving the host is minimized and accountable.**
   Documented subprocessor, DPA where applicable, smallest payload, and an
   erasure/exit answer. Secrets remain in gitignored env.

**Consequences by category**:

- **Keep and use now**: Razorpay and Stripe Payment Links (built, awaiting
  live test keys), SMTP (provider swap only), self-hosted
  Prometheus/Grafana/Alertmanager.
- **Adopt at the next trigger**: S3-compatible encrypted off-site backups
  (now - fixes the second-directory-on-the-same-host gap), a transactional
  email provider once a domain exists (SPF/DKIM/DMARC), ACME certificates,
  an uptime ping, and a self-hosted error tracker (GlitchTip) later.
- **Defer behind a boundary**: tax SaaS (only after a `TaxProvider` exists;
  the current basis-point rate table is authoritative for one
  jurisdiction), SSO/OIDC (only for a real enterprise requirement, mapped
  to local users, RBAC stays local), Cloudflare/WAF (requires the trusted
  proxy logic to change), Metabase (read-only role), a queue broker
  (single worker + `SKIP LOCKED` is sufficient), hosted feature flags.
- **Rejected**: hosted auth cores (Auth0/Clerk/Firebase/Supabase),
  hosted databases (Supabase/Firebase/PlanetScale), client-side embeds,
  and any vendor that would become the billing engine.

**Also corrected**: `SCOPE_AND_LIMITATIONS.md` and `ARCHITECTURE.md` still
described Stripe as unimplemented; the adapter has been real since
DECISIONS-033 (Payment Links + `Stripe-Signature` verification). Docs now
match the code.

**Alternatives considered**: (a) adopt a merchant-of-record to outsource
tax and compliance - rejected because it hides the ledger and the invoice
relationship; (b) adopt a hosted auth provider to gain SSO/MFA quickly -
rejected because it splits identity from RBAC and moves customer PII;
(c) adopt everything at once - rejected because each vendor adds a
subprocessor, an outage mode and an exit cost before there is a customer
that needs it.

**Measured (2026-11-19)**: documentation-only change. No code, migration,
container or test changed; the suite remains **287 passed**, coverage
**94.04%** (gate 92), ruff/mypy clean (83 files). The gateway claim was
verified in source (`StripeGateway` creates Payment Links and
`verify_stripe_signature` is wired in `app/api/webhooks.py`), not taken
from the old docs.

---

## DECISIONS-058 - Phase 51: entitlements are resolved, never copied

**Decision**: A plan stores feature *templates* in `plan_features`. A
customer's effective entitlements are computed from their live
subscription rows on every read by `EntitlementService`. There is no
per-customer entitlement table and no provisioning step.

**Why**: The platform already has one authoritative subscription state
machine. Copying features into a second per-customer record would create
a second thing to keep in sync, and the failure mode is silent: a
cancelled customer keeps paid features, or a resumed customer loses them.
Resolution also makes "why does this customer have this?" answerable: the
response carries each contributing subscription.

**Rules**:
- Trialing, active and past-due subscriptions grant features; paused,
  cancelled and expired do not. Past-due keeps access until the dunning
  ladder suspends, matching DECISIONS-056.
- Overlapping grants of the same key take the largest limit; unlimited
  wins. Every source is reported.
- Feature writes are a full replace per plan, admin-only, and reject
  duplicate keys, so a partial edit cannot survive a failed request.

**Alternatives**: (a) materialize entitlements on subscription change -
rejected for the drift risk above; (b) push limits into a policy engine -
rejected because the product has no policy surface consuming them yet;
(c) boolean-only features - rejected because seats/usage limits are the
obvious next requirement.

---

## DECISIONS-059 - Phase 52: outbound webhooks use event + delivery outbox rows

**Decision**: A business service calls `emit_event` inside its own
transaction. One `webhook_events` row and one `webhook_deliveries` row per
subscribed endpoint are committed with the business change. The worker
delivers after commit with HMAC signatures, exponential backoff, a cap of
eight attempts and a dead-letter row that remains replayable.

**Why**: The same reason as the email outbox (DECISIONS-054). A customer's
broken endpoint must never roll back an invoice or a payment, and an event
must not be lost because the process died between the business commit and
the HTTP call. Writing deliveries in the transaction makes "the event
happened" and "the event will be attempted" one atomic fact.

**Rules**:
- At-least-once delivery; receivers deduplicate on the event id. Exactly
  once is not promised.
- Each endpoint has its own encrypted HMAC secret, shown once at creation
  or rotation. The signature covers the raw body plus a timestamp.
- URLs are re-validated before every attempt; non-HTTPS and private,
  loopback and link-local targets are rejected (SSRF).
- Delivery history is retained only while terminal rows are useful;
  erasure removes configuration and history with the data subject.

**Alternatives**: (a) send inline from the service - rejected: a slow
endpoint would hold the invoice transaction; (b) a message broker -
rejected for one worker and one host (DECISIONS-057); (c) fire-and-forget
with no delivery rows - rejected because failures would be invisible.

---

## DECISIONS-060 - Phase 56: API idempotency is a PostgreSQL row in the business transaction

**Decision**: `Idempotency-Key` is implemented in middleware with an
`idempotency_keys` table. The claim is inserted in the request-scoped
session before the handler runs; the handler's business writes and the
completed key/response commit together. If the request fails, the whole
transaction rolls back and the key disappears.

**Contract**:
- Scope is the verified, revocation-checked JWT user id. An anonymous or
  logged-out request is rejected before any cached body could be served.
- Same key, same request bytes: replay the stored JSON response with
  `Idempotency-Replayed: true`, without executing the handler.
- Same key, different request bytes: `422 idempotency_key_reused`.
- Concurrent use while the first request is in flight:
  `409 idempotency_key_in_progress`.
- Keys are 1-255 characters; only POST/PUT/PATCH/DELETE under `/api/v1/`
  participate; `/api/v1/auth/*` is excluded so login/logout are always
  real operations.
- Responses are cached only when JSON and at most 2 MiB; larger or binary
  responses still get key protection but an explicit
  `Idempotency-Body-Omitted` marker on replay.
- Completed keys are purged after seven days by the worker. This is a
  bounded replay window, not an indefinite guarantee.

**Why**: A retry after a network timeout is indistinguishable from a
duplicate request. Doing the claim in the same transaction as the money
write is the only way to guarantee "the operation happened exactly once
or not at all": a separate store could commit a key for a rolled-back
invoice, or lose a key for a committed invoice.

**Alternatives**: (a) Redis `SETNX` before the handler - rejected: it
cannot be atomic with the Postgres money transaction and its durability
differs; (b) hash-only dedupe without response replay - rejected: clients
need the original response id to continue; (c) indefinite retention -
rejected because it grows a hot table without improving retry safety.

---

## DECISIONS-061 - Phase 56: cancel at period end, with an injectable business clock

**Decision**: Cancellation has two modes. Immediate (the default)
transitions to `canceled` now. `at_period_end=true` sets
`cancel_at_period_end` and leaves the status untouched; the billing cycle
ends the subscription at `trial_ends_at` or `current_period_end` and
issues **no renewal invoice**. `canceled_at` is set only at the actual
end.

**Why**: "Cancel" and "stop billing now" are different customer intents.
Ending service immediately after a customer has paid through month-end is
a refund dispute; renewing them after they asked to leave is worse. The
scheduled state is explicit, visible to the customer, and reversible by
support before the period ends.

**Clock**: `app/core/clock.py` provides `SystemClock`/`FrozenClock`
behind a ContextVar and `utcnow()`. FastAPI middleware binds the app
clock per request; the worker binds a clock per cycle; tests and scripts
can freeze or advance business time. JWT `iat`/`exp` deliberately use
real time: authentication is not business time.

**Rules**:
- Scheduling is idempotent; a second schedule request changes nothing.
- A past-due subscription can still schedule cancellation; it ends at
  the period end even if dunning is mid-ladder.
- Already-ended subscriptions reject scheduling with 409.
- The cycle flushes scheduled cancellations before the trial/renewal
  queries (sessions run `autoflush=False`); a test pins both the trial
  and active-period paths.

**Alternatives**: (a) only immediate cancellation - rejected: it creates
refund work and bad customer experience; (b) a separate scheduled-jobs
table - rejected because the subscription already has the dates and a
second source of truth can drift; (c) monkeypatching `datetime` in tests
- rejected as brittle and unable to drive the worker coherently.

---

## DECISIONS-062 - Phase 56: issued invoices are immutable snapshots rendered deterministically

**Decision**: At issuance, everything needed to read the invoice is
frozen into `invoices.billing_snapshot` (JSONB): seller identity, customer
block, invoice dates/period, subscription/plan context, line items,
totals, discount and tax. `GET /invoices/{id}/pdf` renders only that
object, never live tables. Rendering uses reportlab
`Canvas(invariant=1)`, built-in Helvetica and Latin-1 sanitisation, so
the same snapshot produces byte-identical bytes.

**Why**: An invoice is a financial document, not a view. If renaming a
plan or correcting a customer address changed last month's PDF, the
document would no longer match what the customer received and what the
ledger recorded. Snapshotting at issuance also makes the PDF reproducible
years later without reconstructing historical catalog state. Determinism
makes tests (and future signed archives) meaningful.

**Rules**:
- The snapshot is written and the customer email (with PDF attachment) is
  queued in the same transaction as the invoice. A rolled-back invoice
  produces no email.
- Void/refund are separate accounting events; they never mutate the
  issued document. A refund test asserts the snapshot is unchanged.
- Invoices created before this change have no snapshot and return `409`
  instead of rendering mutable data.
- GDPR erasure rewrites the snapshot's customer block, because the
  retained document still contains personal data.
- Terminal outbox rows blank attachment bytes along with the body.

**Alternatives**: (a) render live from tables - rejected: mutable history;
(b) store only the PDF bytes - rejected: the document would no longer be
queryable or re-renderable, and a renderer bug would be unfixable;
(c) embed a Unicode font - rejected for now: Helvetica keeps the output
small and deterministic, and the exact original strings remain in the
snapshot. The trade-off (non-Latin names replaced on the PDF) is recorded
as a known limitation.

**Also in this phase**: `PaymentStatus.unapplied` records a gateway
capture that arrived after the invoice was settled (money is real but is
not credited twice); gateway overpayment credits `min(capture,
remaining)` and notes the excess; checkout and billing-cycle entry points
use `pg_try_advisory_xact_lock` so concurrent workers/users skip instead
of piling up. Ledger invariants are exposed as Prometheus gauges and a
read-only CLI, because the service layer and the database should be
checked by something that is neither.


---


## DECISIONS-063 - Phase 57: alert delivery is env-gated, and a missing receiver stays visible

**Decision**: Alertmanager selects its configuration at container start
(`infra/monitoring/alertmanager-entrypoint.sh`). When `ALERT_EMAIL_TO` and
`ALERT_SMTP_SMARTHOST` are both set, it renders
`alertmanager-email.tmpl.yml` (email receiver, `send_resolved: true`,
subject `[Brightloop] FIRING|RESOLVED <alertname>`) to a writable path and
starts with it. Otherwise it copies the shipped `alertmanager.yml`, whose
receiver is a deliberate no-op.

**Why**: A monitoring stack that fires alerts into a void is worse than one
that says so. The staging stack now proves the full Prometheus ->
Alertmanager -> SMTP path against Mailpit, while the default remains honest:
no destination configured, no delivery claimed. Rendering the config from
environment (rather than editing a tracked file) keeps credentials and
addresses out of the repository and keeps one template for staging and
production.

**Rules**:
- The email receiver is enabled only by both env values; either alone keeps
  the no-op receiver, so a half-configured deployment cannot silently drop
  alerts.
- `ALERT_EMAIL_FROM` defaults to `alerts@brightloop.invalid`; the SMTP
  smarthost is trusted as configured (`require_tls: false` for Mailpit). A
  real provider must be rendered with STARTTLS and `require_tls: true`.
- Grouping is per `alertname`+`severity`, `group_wait 30s`,
  `group_interval 5m`, `repeat_interval 4h`; a resolved notification is
  therefore observed no sooner than the next group interval.
- Delivery evidence must be an observed message (Mailpit API or provider
  log), not a "receiver configured" assertion.

**Verification**: A synthetic `BrightloopDeliveryDrill` alert posted to
`/api/v2/alerts` produced a real message in Mailpit:
`[Brightloop] FIRING BrightloopDeliveryDrill` to `ops@brightloop.invalid`.
The RESOLVED half was then proven with a second drill: a synthetic
`BrightloopResolvedDrill` with `endsAt = start + 90s` produced
`[Brightloop] FIRING BrightloopResolvedDrill` at 14:17:26Z (30s after the
POST, i.e. `group_wait`) and
`[Brightloop] RESOLVED BrightloopResolvedDrill` at 14:22:26Z (exactly one
`group_interval` later), both to `ops@brightloop.invalid` (2026-11-25).

**Alternatives**: (a) edit the tracked config per deployment - rejected:
secrets and environment-specific addresses in git; (b) always enable an
email receiver - rejected: an unconfigured deployment would fail or silently
drop mail; (c) webhook-only - deferred: email is the transport we can prove
locally without another service.

## DECISIONS-064 - Phase 57: off-site backups are client-side encrypted and proven by round trip

**Decision**: `infra/backup/offsite_s3.sh` copies the newest verified dump
to any S3-compatible bucket (AWS S3, MinIO, Backblaze B2, etc.) only after
encrypting it client-side with OpenSSL AES-256-CBC + PBKDF2 (200,000
iterations). The bucket therefore never receives a plaintext `PGDMP`
stream. The passphrase comes from `BACKUP_ENCRYPTION_PASSPHRASE` and is
never written to disk by the script.

The contract is the same evidence standard as the filesystem rail:
1. verify the newest local dump against its `.sha256` manifest;
2. encrypt to `<name>.dump.enc` and hash the ciphertext;
3. upload ciphertext + ciphertext manifest;
4. download the object back, verify its ciphertext checksum, decrypt it,
   and verify the plaintext checksum against the original manifest;
5. prune remote objects beyond `BACKUP_S3_RETENTION_COUNT` (never the
   copy just uploaded);
6. write `offsite_s3.status` and exit non-zero on any failure.

A bucket configured without a passphrase is a hard failure
(`OFFSITE_S3_FAILED no_passphrase`), not a plaintext upload.

**Why**: The Phase 50 adoption policy (DECISIONS-057) permits renting
transport, never the ledger. A dump contains the whole ledger and all
personal data, so the provider must hold ciphertext only. Uploading and
reporting success without downloading and decrypting would prove nothing
about readability after a provider-side error; the round trip is the
smallest honest proof. Client-side encryption also keeps the key under our
control when the storage account is compromised.

**Rules**:
- Encryption is mandatory whenever `BACKUP_S3_BUCKET` is set; there is no
  opt-out.
- Custom endpoints use path-style addressing; real AWS S3 keeps the
  default virtual-hosted style.
- Remote pruning is count-based and lexicographic by the ISO-8601 dump
  name; the just-uploaded object is excluded defensively.
- `drill_s3.sh` is the restore proof: download newest remote object,
  verify ciphertext, decrypt, restore into a throwaway database, compare
  core-table row counts to live, drop the database. It exits 0 only if
  every step passed.
- Key custody is an operational responsibility: losing the passphrase
  loses the backups, so it must be stored in the deployment's secret store,
  not only in `.env`.

**Verification (2026-11-23, measured)**: against `adobe/s3mock` on the dev
network, a 7.4 MB dump uploaded as `brightloop_20261123T134047Z.dump.enc`;
the object header was `Salted__` (not `PGDMP`), the ciphertext checksum
matched, decryption reproduced the exact plaintext SHA-256, and the
restored throwaway database matched live row counts (users 2158, products
105, plans 115, prices 124, subscriptions 2193, invoices 29534, payments
23027). `drill_s3.sh` printed `PASSED` against the remote object. With
`BACKUP_S3_RETENTION_COUNT=1`, a second upload pruned the older object and
left exactly the newest ciphertext + manifest. The no-passphrase path
failed with exit 1 and wrote `OFFSITE_S3_FAILED no_passphrase`.

**Alternatives**: (a) server-side encryption only - rejected: the provider
holds the key and plaintext transits the API; (b) age/GPG instead of
OpenSSL - viable, but OpenSSL is already in the image and its PBKDF2
parameters are explicit; (c) upload without the download step - rejected:
presence is not readability; (d) rely on the bind-mounted directory -
rejected as "off-site": same host.

## DECISIONS-065 - Phase 57: E2E runs in CI and dependency updates are continuous

**Decision**: The Playwright suite that runs locally (DECISIONS-025) now
runs in GitHub Actions as its own `e2e` job: a `postgres:16-alpine`
service, `alembic upgrade head`, a small deterministic seed
(`--rows 3000 --yes`), Chromium, then `npm run e2e`. `.github/dependabot.yml`
adds weekly version updates for `uv` (backend), `npm` (frontend),
`github-actions`, and the Dockerfiles under `backend`, `frontend` and
`infra/backup`, grouping patch/minor updates.

**Why**: A test that only a developer remembers to run rots. The suite is
the only place the browser, the API, the worker-driven states and the
database meet; running it on every push is the difference between "we have
E2E tests" and "E2E tests pass". The earlier decision to keep E2E out of CI
was based on a missing seeded database and browser download, both of which
are now cheap in Actions. Dependency updates were a point-in-time audit;
Dependabot turns that into a recurring, reviewable process rather than a
claim that ages.

**Rules**:
- CI uses a dedicated `brightloop_e2e` database, never the test or dev
  database, and seeds deterministically.
- The suite keeps its dedicated ports (5174/8010) so local runs never
  collide with dev servers or the demo stack.
- Playwright artifacts (traces) are uploaded on failure; a red E2E job is
  never ignored or marked flaky to go green.
- Dependabot opens grouped patch/minor PRs; major updates arrive
  individually and must pass the full CI matrix before merge.

**Verification (2026-11-23, measured)**: local full suite **20 passed**
against a freshly migrated and seeded `brightloop_e2e`; the workflow and
`dependabot.yml` parse as YAML; `uv` is a documented Dependabot ecosystem
(`uv v0.11`). The Actions run itself is observed on the repository's
Actions tab; it is not claimed from a local assertion.

**Alternatives**: (a) leave E2E manual - rejected: unrun tests decay; (b)
run E2E only on a schedule - rejected: regressions would land first; (c)
Renovate instead of Dependabot - viable, but Dependabot is native and needs
no extra app installation for this repository.

---

## DECISIONS-066 - Phase 58: every money/state writer takes the same lock, and periodic jobs are advisory-guarded

**Context**: Phase 56 added the billing-cycle advisory lock and row locks
for payments/refunds. An audit of the remaining state-changing paths found
three places where the rule was not applied: invoice void read the row
without `FOR UPDATE`, the billing cycle's `past_due` step changed a
subscription without locking it, and the dunning ladder had no job guard at
all.

**Decision**:
- `InvoiceService.void` reads the invoice with `FOR UPDATE`, exactly like
  `PaymentService._load_invoice`, so the "open and unpaid" checks are
  evaluated against the post-payment row version.
- The billing cycle's `past_due` step, `PaymentService._apply` and
  `InvoiceService.void` lock the subscription row before changing its
  status. Money writers take invoice -> subscription in that order, so a
  cancel/pause cannot be overwritten by a stale status write.
- `run_dunning_ladder` takes a transaction-scoped
  `pg_try_advisory_xact_lock('brightloop:dunning_ladder')` and claims
  invoices/subscriptions with `FOR UPDATE SKIP LOCKED`. A concurrent run
  returns `skipped_locked: 1` instead of racing the unique constraint.
- Dunning email amounts use the integer `format_minor` helper; no float
  ever formats money.

**Why**: A lock is only a guarantee if every writer takes it. The void
race could produce a void invoice with a positive `amount_paid_minor`,
which the ledger invariants correctly flag but cannot repair. The
unlocked `past_due` write could resurrect a subscription that a concurrent
cancel had just ended. The dunning race could raise `IntegrityError` and
roll back the whole worker transaction (including the billing cycle) just
because an operator triggered a run at the same time as the scheduler.

**Rules**:
- Any new mutation of `invoices.amount_paid_minor`/`status` takes the
  invoice row lock.
- Any new periodic job that writes money or lifecycle state takes its own
  advisory lock and returns `skipped_locked` when held.
- `SKIP LOCKED` is used for queues/rows another transaction is already
  handling; the next tick retries them.

**Verification (2026-11-26, measured)**: 342 backend tests, 0 failures;
ruff/mypy clean; E2E 20 passed, exit 0. The new regression tests assert
the `FOR UPDATE` statement, the `skipped_locked` result while a second
session holds the advisory lock, the `past_due` step's subscription lock,
and the late-link/out-of-order paths.

**Alternatives**: (a) rely on the DB unique constraint for dunning -
rejected: it turns a harmless overlap into a failed transaction; (b) lock
the whole table - rejected: blocks payments and cancellations; (c) leave
void unlocked and rely on the invariant check - rejected: detection is
not prevention.

---

## DECISIONS-067 - Phase 59: money/state changes are audited by database triggers, not application code

**Context**: The ledger, invoices, payments and subscription state are
already protected by row/advisory locks and invariant checks, but there was
no durable record of *who* changed a row or *what* it looked like before.
An application-level audit call is easy to forget on a new writer and easy
to bypass with a direct SQL fix, so the trail would be incomplete exactly
when it matters most.

**Decision**:
- `audit_logs` stores one immutable row per change: a monotonic
  `BIGINT IDENTITY` cursor, `occurred_at`, actor (`actor_id`,
  `actor_role`), `source`, `correlation_id`, `request_id`, `action`,
  `entity_type`, `entity_id`, and JSONB `before_state`/`after_state`.
- Row-level `AFTER INSERT OR UPDATE OR DELETE` triggers on the money/state
  tables (`products`, `plans`, `prices`, `plan_features`, `tax_rates`,
  `discounts`, `quotes`, `subscriptions`, `invoices`,
  `invoice_line_items`, `payments`, `refunds`, `dunning_attempts`,
  `bank_statements`, `bank_statement_rows`) copy `to_jsonb(OLD/NEW)` into
  the log. The trigger runs inside the business transaction, so a
  committed change always has an audit row and a rollback leaves none.
- Who/where comes from transaction-local PostgreSQL settings set with
  `set_config(name, value, true)` (the parameter-safe `SET LOCAL`):
  `app.actor` is a JSON object `{"id","role","source"}`, plus
  `app.correlation_id` and `app.request_id`. The FastAPI dependency sets
  the authenticated actor; the middleware sets the request id and
  `source=api`/`webhook`; the worker sets `source=worker` and a per-cycle
  correlation id. Because the settings are transaction-local, a pooled
  connection cannot leak an actor into the next request.
- `actor_id` is a plain UUID with **no foreign key** to `users`. Deleting
  or anonymizing a user must not cascade away the audit trail;
  `actor_role` and `source` keep the row meaningful after erasure. No
  email or IP is stored (data minimisation).
- `audit_logs` is append-only in the database: a row trigger raises on
  `UPDATE`/`DELETE` and a statement trigger raises on `TRUNCATE`. There is
  no application path that mutates the log.
- The read API is `GET /api/v1/admin/audit-logs`, admin-only, newest-first
  and keyset-paginated on `audit_logs.id` (opaque base64 cursor). It
  filters by `entity_type`, `entity_id`, `actor` (UUID **or** role), plus
  `action` and `source`; `GET /admin/audit-logs/{id}` returns one row.
- The `0018_audit_log` migration pins the trigger SQL so a later edit to
  the app helper cannot silently change what an existing database
  installed. The disposable test schema installs the same functions and
  triggers through an `after_create` listener, so tests exercise the real
  mechanism rather than a plain table.

**Why**: A trigger is the only place every writer must pass through. It
captures the change and the actor in the same transaction as the money
write, including writers added later and manual SQL. The database also
enforces the append-only property, so "immutable" is a fact rather than a
convention.

**Rules**:
- A new money/state table must be added to `AUDITED_TABLES` (and to the
  next migration's pinned list); a new mutation source must set
  `app.actor.source` to one of `api`, `webhook`, `worker`, `system`.
- Never add a foreign key from `audit_logs.actor_id` to `users`.
- Query the log through the admin API; do not "fix" a row with SQL (the
  trigger will reject it). Corrections are new business rows, which are
  themselves audited.
- `source=system` is the honest fallback for a write made outside a
  request/worker context (for example an operator's direct SQL); it does
  not claim an actor that was never authenticated.

**Verification (2026-11-26, measured)**: 354 backend tests, 0 failures;
`ruff` clean; `mypy` clean (107 source files); E2E **20 passed**, exit 0
against `brightloop_e2e` at `0018_audit_log`. The new tests cover manual
payment/refund/cancel/catalog writes with actor and before/after
snapshots, admin-only 401/403, filters and a multi-page keyset walk,
webhook and worker source tagging, idempotent replay writing one audit
row, rollback leaving none, and live rejection of UPDATE/DELETE/TRUNCATE.
The same three probes were run directly against the migrated
`brightloop_e2e` database; each raised `audit_logs is append-only: ... is
forbidden` and left no probe row. The worker cycle also exposed a latent
logging bug (billing and dunning both reported `skipped_locked`), fixed by
namespacing each stats group; the cycle no longer raises after commit.

**Alternatives**: (a) write audit rows from services - rejected: a missed
call or a direct SQL fix silently breaks the trail; (b) FK the actor to
`users` - rejected: erasure/anonymization would delete or block the
history; (c) `OFFSET` pagination - rejected: inserts during an
investigation shift pages and duplicate rows; (d) audit every table -
rejected: delivery/outbox churn would bury the money changes; (e) store
actor email/IP in each row - rejected: unnecessary PII and it would go
stale.

---


## DECISIONS-068 - Production infra hardening, verifiable backups, and DB-derived paging (Phase 60)

**Date**: 2026-11-27

**Context**: The product was functionally complete, but the production
stack still had hardening gaps: no graceful-stop window for the worker,
no read-only root filesystems, an HTTP listener without a redirect, no
row-count proof in the backup manifest, a restore drill that restored
into the same Postgres server, uncached DB gauges, and alert rules that
did not page on the failure modes the backup/outbox work introduced. The
architecture (edge TLS, private bridge, backup rails, Prometheus rules)
was already designed and working; this phase hardens and verifies it
rather than redesigning it.

**Decision**:

1. **One public ingress.** Only the edge publishes host ports: `:80`
   (301 to HTTPS) and `:443`. Backend, worker, Postgres, Redis and the
   frontend stay on the fixed-IP `prodnet` bridge with no host ports.
   uvicorn trusts `X-Forwarded-For` only from the edge's static IP
   (`172.28.0.5`). Monitoring UIs remain loopback-bound (documented
   exception; reach them by SSH tunnel on a remote host).
2. **Runtime hardening.** Backend, worker, edge, frontend and backup run
   with `read_only: true`, a tmpfs `/tmp` (and nginx cache/pid tmpfs),
   `no-new-privileges`, and `cap_drop: ALL` where the image does not need
   capabilities. Backend/worker/frontend/edge/db/redis/backup get
   `stop_grace_period: 30s`. The worker installs SIGTERM/SIGINT handlers
   and calls `scheduler.shutdown(wait=True)`, so an in-flight
   billing/webhook cycle can commit instead of being torn down.
3. **TLS edge contract.** TLS 1.2/1.3 only with the Mozilla intermediate
   TLS 1.2 cipher list, session tickets off, HSTS, nosniff, DENY frames,
   `Referrer-Policy`, `Permissions-Policy`, COOP, `X-XSS-Protection: 0`,
   `server_tokens off`, and `proxy_hide_header Server`. The SPA's only
   inline script moved to `/theme.js`, so the CSP can enforce
   `script-src 'self'`; inline styles remain allowed for React.
   `/api/` keeps a 1 MB body cap; `/webhooks/` gets a tighter 256 KB cap
   because the endpoint is unauthenticated until the signature verifies.
   The bank-statement import route is the one exception: it accepts a
   2 MB CSV, so `POST /api/v1/reconciliation/statements` gets 4 MB to
   cover JSON escaping (Phase 61).
4. **Verifiable backups.** `pg_dump -Fc --lock-wait-timeout=10s`
   (`BACKUP_LOCK_WAIT_TIMEOUT`) so a long transaction cannot block the
   dump indefinitely. Each dump is re-verified against its `.sha256`
   manifest, then a `<dump>.manifest.json` records the row counts of the
   twelve core tables immediately after the dump. One-shot mode
   propagates any off-site/S3 failure as a non-zero exit code; a failed
   rail is never reported as a successful backup.
5. **Backup freshness metrics.** The backup container writes one small
   `*.prom` file per rail into the shared `backupstatus` volume
   (`local.prom`, `offsite.prom`, `s3.prom`). The backend mounts the
   volume read-only and republishes only whitelisted metric names:
   `billing_backup_last_verified_timestamp_seconds`,
   `billing_backup_last_offsite_verified_timestamp_seconds`,
   `billing_backup_last_s3_verified_timestamp_seconds`. No scrape port
   is opened on the worker or backup container.
6. **Ephemeral restore drill.** `infra/backup/drill_ephemeral.py` takes a
   fresh dump (or reuses a `backup.sh` dump), verifies the sha256
   manifest, starts a throwaway `postgres:16-alpine` with a tmpfs data
   directory and a loopback-only published port, runs
   `pg_restore --no-owner --exit-on-error`, compares every core-table row
   count against the manifest, runs the read-only ledger invariant
   reconciliation against the restored database, and tears the container
   and temporary files down. A mismatch or a non-zero invariant fails
   the drill.
7. **Cached DB gauges and paging aliases.** The DB-derived exposition is
   cached for 15 s per process (the scrape interval), so one scrape does
   not issue a dozen aggregate queries. New `billing_*` aliases drive
   paging: `billing_outbox_oldest_pending_age_seconds`,
   `billing_webhook_dead_letter_total`,
   `billing_ledger_invariant_violations_total`. The existing `bl_*`
   series remain so dashboards and operator queries keep working.
8. **Paging rules.** Ledger violations page immediately (`> 0`, `for:
   0m`); outbox lag pages at `> 300s` for 5m; webhook dead-letter
   **growth** pages via `delta(...[1h]) > 0`; backup staleness pages at
   `> 93600s` (26 h) and a missing series pages via
   `absent_over_time(...[26h])`. A continuous `Watchdog` (`vector(1)`)
   is routed to a no-op `watchdog` receiver; wire that receiver to a
   dead-man's-switch when one exists.
9. **CI infra gate.** A new `infra` job validates both compose files,
   both nginx configs (with dev certs and upstream `--add-host` entries),
   Prometheus rules (`promtool`), both Alertmanager configs (`amtool`,
   including the rendered email template), `sh -n` on every backup
   script, and `py_compile` on the drill.

**Why**: Every claim in this phase is measured. The drill restores into
an isolated server, so a broken dump cannot pass because the original
server happened to be healthy. The manifest makes "the restore has the
same rows" a checked fact, not a visual inspection. The freshness gauges
make "backups are running" observable without trusting a log line. The
read-only/tmpfs/cap-drop settings and the 30 s grace window turn the
container boundary into a real safety boundary.

**Rules**:
- Keep the `CORE_TABLES` list in `infra/backup/backup.sh` and
  `infra/backup/drill_ephemeral.py` in sync. A new core table must be
  added to both, or the drill cannot prove it was restored.
- A drill failure is fixed by correcting the data or the dump path, never
  by weakening the ledger invariant. This phase found exactly that: the
  seed created `canceled` subscriptions without `canceled_at`; the fix
  was in `app/scripts/seed.py`, not in the invariant.
- Do not expose the worker or backup container's metrics on a port. The
  backend is the only scrape target; backup status travels through the
  read-only volume.
- `billing_*` names are the paging contract; `bl_*` names are the
  compatibility contract. Do not remove either without updating
  dashboards and rules together.
- The `Watchdog` alert is a heartbeat, not a health signal. Its absence
  means the pipeline is broken, not that the system is healthy.
- Row counts are captured immediately after `pg_dump`; a concurrent
  write between the dump snapshot and the count query can make the drill
  fail conservatively. It can never make a broken restore pass. Stop
  writers or accept a retry when drilling a live database.

**Verification (2026-11-27, measured)**:
- `docker compose config --quiet` passed for both stacks.
- `nginx -t` passed for the edge (with dev certs and upstream
  `--add-host` entries) and for `frontend/nginx/default.conf`.
- `promtool check rules` passed (17 rules); `amtool check-config`
  passed for the default and rendered-email Alertmanager configs.
- The live ephemeral drill passed against a freshly migrated + seeded
  `brightloop_phase2` (Postgres 16): sha256 OK, `pg_restore
  --exit-on-error` clean, all 12 manifest row counts matched, ledger
  invariants `total=0`, container removed. The first drill run correctly
  failed on four `canceled_without_timestamp` rows in the long-lived
  `brightloop_e2e` database and on the seed-created rows; the seed was
  fixed and the invariant stayed strict.
- The one-shot `backup.sh` wrote a 176 KB dump, a re-verified sha256
  manifest, a row-count manifest, `local.prom`, and a verified
  `offsite.prom`; a forced off-site failure returned exit 1.
- A rebuilt backend image started read-only with `cap_drop: ALL` and
  served `/api/v1/metrics` with the `billing_*` aliases and the real
  `backupstatus` gauges; `billing_ledger_invariant_violations_total 0`.
- The worker logged `worker_shutdown_requested` -> `worker_shutdown_waiting`
  -> `worker_stopped` and exited 0 on `docker stop`.
- Backend **363 tests**, 0 failures; `ruff` clean; `mypy` clean (107
  source files); frontend 14 unit tests + build; E2E **20 passed**.

**Alternatives**: (a) restore into a scratch database on the same server
- rejected: it proves `pg_restore` works, not that the dump is
self-contained; a missing role/extension on another host would go
unnoticed; (b) alert on the backup container's logs - rejected: logs are
not a durable, scrapeable signal; (c) keep DB gauges uncached - rejected:
15 s scrapes would run a dozen aggregate queries each, and the ledger
check is the most expensive; (d) page on absolute dead-letter count only
- rejected: a pre-existing dead letter would page forever, while a new
one is the event operators need; growth is the actionable signal;
(e) inline the theme script and use `script-src 'unsafe-inline'` -
rejected: it gives up the main XSS mitigation for one small bootstrap
file.

---

## DECISIONS-069 - Post-audit fixes: refunds, body caps, DB status enums and frontend parity (Phase 61)

A read-only architecture audit found six boundaries; three needed code
changes. The fixes:

1. **Partial refunds and the ledger invariant.** A paid invoice credits
   both `succeeded` and `refunded` payments in
   `amount_paid_matches_payments`; a full refund reopens the invoice
   (`amount_paid = 0`), so only fresh `succeeded` payments count again.
   A new `refund_status_consistency` invariant requires `refunded` to
   equal the payment amount, `succeeded` to stay below it, and every
   other state to have no refunds. Split-payment partial refunds now
   stay at zero violations while genuine drift still pages.
2. **Upload cap.** The edge keeps `/api/` at 1 MB but gives the exact
   `POST /api/v1/reconciliation/statements` route 4 MB for a 2 MB CSV
   plus JSON escaping; the backend schema cap is unchanged.
3. **Database status enums.** `ck_subscriptions_status`,
   `ck_invoices_status` and `ck_payments_status` mirror the Python
   enums in both `Base.metadata` and migration `0019_status_checks`, so
   a manual write cannot invent a state.
4. **Frontend parity.** Added the admin audit-log page (keyset
   pagination + filters), invoice PDF downloads for staff and customers,
   an explicit "cancel now / cancel at period end" choice, and refreshed
   the TS contracts (`Payment.unapplied`, `succeeded_at`,
   `Invoice.voided_at`, `Subscription.canceled_reason` /
   `cancel_at_period_end`).
5. **E2E hygiene.** The four legacy `canceled_at IS NULL` rows in the
   long-lived `brightloop_e2e` database were backfilled to
   `created_at`; the seed already prevents new ones.

---

## DECISIONS-070 - Frontend toolchain: coupled majors, one Node version, and the CSS declaration

**Context**: Dependabot opened the four frontend majors as four separate PRs
(#6 plugin-react 6.3, #7 TypeScript 7.0, #8 Vitest 5.1, #9 Vite 8.3) and none
could pass CI alone. plugin-react 6 peer-requires `vite ^8`, while the shipped
plugin-react 4.7 caps it at `^7`. Vitest 2 depends on `vite ^5.0.0` as a
direct dependency, so a Vite 8 install needs the Vitest major in the same step
or the tree carries two Vite copies. Vitest 5 declares `engines`
`^22.12.0 || ^24.0.0 || >=26.0.0`, which the Node 20 CI job cannot satisfy.
TypeScript 7 fails `tsc -b` with TS2882 on the side-effect CSS imports in
`main.tsx`.

**Decision**: Upgrade the coupled majors in one PR (#12, three commits) and
write the constraints down so the next bump does not rediscover them:

1. **Coupled majors.** `vite ^8.3.8`, `@vitejs/plugin-react ^6.3.0` and
   `vitest ^5.1.1` (resolved 8.4.0 / 6.3.0 / 5.1.2) move together. A PR that
   bumps one of the three alone is not mergeable.
2. **One Node version.** CI reads a single workflow-level `NODE_VERSION`
   (`"26"`) in both the unit-test and the Playwright job, matching the
   `node:26-alpine` images. Same major, one place to change.
3. **Config import.** `vite.config.ts` takes `defineConfig` from
   `vitest/config` (a Vite re-export) so the existing `test` block stays
   typed; importing it from `vite` makes the block an unknown property.
4. **CSS declaration.** `src/css.d.ts` declares `*.css`. TS 7 rejects a
   side-effect import it cannot resolve, and this declaration is the whole of
   the fix.
5. **Lockfile.** `frontend/package-lock.json` is regenerated from scratch
   rather than patched - npm's incremental resolver kept the stale
   plugin-react pin and failed ERESOLVE.

**Why**: these were not four updates but one upgrade guarded three ways: a
peer range (plugin-react), a direct dependency (Vitest), and an engine range
(Vitest 5). Merging any subset would have left `npm ci` broken on `main`.
Keeping the majors together, and the Node version in one variable, turns a
recurring CI-only failure into a documented rule.

**Rules**:
- Vite, plugin-react and Vitest are reviewed and merged as one unit; never
  split them to "get some of it in".
- `--legacy-peer-deps` and `--force` are not a fix: they hide the peer
  conflict that the next `npm ci` hits.
- The frontend build stage keeps devDependencies (`npm ci`, not
  `--omit=dev`): the production config imports `vitest/config`.
- Node stays at or above the highest `engines` floor of that trio; 26 is the
  pinned version until an image bump moves every frontend job at once.

**Verification (2026-12-01, measured)**: on `node:26-alpine`, a clean checkout
installed with `npm ci` and ran **29/29 tests in 5 files** on Vitest 5.1.2;
`tsc -b` (TypeScript 7.0.2) plus the Vite 8 build succeeded; the production
image built end to end (`docker build -f frontend/Dockerfile.prod`), and
`actionlint` was clean on the edited workflow. TypeScript 7 changed no output:
the Vite 8 bundle has the same asset hashes before and after the TS bump
(`index-I0eWI4TS.css`, `index-DzlWGQKe.js`); the Vite 8 bundle itself differs
from the Vite 5 one (rolldown, 245.96 kB JS against 248.11 kB). The merged
tree (`107623a`) is byte-identical to the tested branch tip (`de7b34b`). The
Actions run itself is observed on the repository's Actions tab, not claimed
from a local assertion.

**Alternatives**: (a) merge the four PRs one at a time - rejected: impossible
by peer and dependency ranges, as measured above; (b) force the install with
`--legacy-peer-deps` - rejected: a broken peer range is a real
incompatibility, not a resolver quirk; (c) ship TypeScript 7 separately -
viable, and the commit is independent, but the CSS declaration is required
for any TS 7 build, so one PR with three reviewable commits beat two PRs
touching the same lockfile; (d) pin CI to Node 22 instead of 26 - valid, but
it leaves CI and the images on different majors, which is the drift this
entry exists to prevent.

---

## DECISIONS-071 - Billing Intelligence is deterministic and read-only; no trained model is served (Phase 62)

**Context**: The platform brief names six AI/ML use cases: churn prediction
and retention, revenue and renewal forecasting, dynamic pricing/CPQ, smart
dunning, anomaly and fraud detection, and generative workflow automation. A
Phase 9 spike trained a logistic-regression churn baseline on the synthetic
seed and measured ROC AUC 0.5526 with churn precision 0.188 - indistinguishable
from chance. The signals those models want (usage events, engagement or support
activity, gateway decline codes, chargeback history) are not captured by any
table in this database.

**Decision**: Ship the four capabilities whose inputs exist today, and keep
them deterministic and read-only:

1. **Anomaly flags from committed rows** - 3-sigma invoice spikes, duplicate
   charges, refund velocity and refund ratio (`services/anomaly_service.py`).
2. **A mechanical 30/60/90-day MRR forecast** - current MRR minus scheduled
   cancellations plus the empirically measured dunning recovery
   (`services/forecast_service.py`).
3. **A copilot over five typed tools** - answers assembled from tool results
   inside a `READ ONLY` transaction, deterministic keyword routing as the
   default provider (`services/copilot_service.py`).
4. **Prometheus gauges for both reports**, with a zero series per kind and
   currency so an alert can reference a series before the first event.

Do not ship a churn score, a price optimiser, or ML retry timing yet.

**Why**: Money decisions have to be arguable. Every flag states what was
observed, what history expected, and the rule that fired, so an operator can
disagree with it and check the arithmetic. A probability without attribution
cannot be argued with, and on this data it would be wrong more often than not.
The fixed dunning ladder already recovers measurable value, and a model that
chooses retry times cannot even be evaluated without stored decline codes. The
copilot is read-only by construction, so its worst failure is a wrong sentence
rather than a wrong ledger. Determinism also keeps CI hermetic: no key, no
network, no flaky assertions. The remaining gaps are data gaps, not modelling
gaps - and a model fitted to a proxy label on a synthetic seed is a demo, not
a control.

**Rules**:
- No model enters the request path without a measured baseline that it beats
  on real labels; the baseline it must beat is named in the change.
- Nothing in the intelligence layer writes. The copilot's session is
  `READ ONLY` and every tool is a `SELECT`.
- An intelligence defect must never hide core billing gauges: the anomaly and
  forecast queries run in their own `try` block inside the metrics renderer.
- Every report carries its basis (`method`, lookback, thresholds) in the
  response, so a consumer can tell a measurement from a projection.
- Figures come from committed rows only. No extrapolated trend, no invented
  seasonality, no backfilled history.

**Verification (2026-12-01, measured)**: backend full suite green at **93.54%
coverage** against the 92% gate; `ruff` and `mypy` clean (112 source files);
frontend **29 tests in 5 files** and a production build; the production image
builds end to end on `node:26-alpine` (DECISIONS-070). The copilot answers
"What is our MRR?" with `provider=deterministic` and exactly the `forecast`
tool, with no network access. The churn spike remains unwired and is excluded
from CI.

**Alternatives**: (a) train churn on the synthetic seed and serve the score -
rejected: AUC 0.5526 and precision 0.188 on 2,000 subscriptions, so the score
would be noise presented as judgement; (b) an LLM-first copilot that writes
SQL - rejected: non-deterministic CI, a required key, and no bound on what it
can execute; typed tools behind a `READ ONLY` session give the same "ask in
English" benefit with a bounded blast radius; (c) forecast with a growth trend
- rejected: too few months of real history, and a trend fitted to seeded data
would be fiction; (d) predictive retry timing - blocked, not rejected: without
stored decline codes there is nothing to learn from or evaluate against; (e)
ship nothing until the ML inputs exist - rejected: the anomaly and forecast
figures are useful today and cost only aggregate queries.

---

## DECISIONS-072 - Usage is metered as append-only facts; pricing is a later decision (Phase 63)

**Context**: Every predictive use case in the platform brief reads usage:
churn needs a usage drop, anomaly detection needs a usage spike, usage-based
pricing needs a quantity to price. The platform had none of it - only the
billing outcome (invoices and payments), never the consumption that led
there. The Phase 9 churn spike could therefore only learn from billing
features, and scored at chance (DECISIONS-071).

**Decision**: Add metering as an append-only fact store, and keep pricing out
of it:

1. **`usage_events` holds one row per measurement** - subscription, customer,
   metric key, positive whole quantity, ``occurred_at`` (client time),
   optional idempotency key, source. No aggregation at write time.
2. **The database owns two invariants**: ``quantity > 0`` (a zero row
   inflates event counts, a negative row credits consumption) and a composite
   foreign key ``(subscription_id, customer_id) -> subscriptions(id,
   customer_id)`` so a row can never be attributed to another customer.
3. **Ingestion is replay-safe.** A unique ``(subscription_id, metric_key,
   idempotency_key)`` plus ``ON CONFLICT DO NOTHING`` makes a retried batch a
   no-op; the response reports accepted versus duplicates.
4. **Aggregation is a read.** Per-metric totals and a per-UTC-day series are
   computed from the rows each time; days with no usage are absent, not
   zero-filled.
5. **Access is session-scoped.** A customer may report and read only their
   own subscription; staff and admins may act for any subscription. There is
   no anonymous ingestion endpoint, because that would require an API-key
   scheme with rotation and scoping that this deployment does not have.
6. **Data-subject rights cover it.** Metering appears in the GDPR export;
   erasure anonymizes the account and retains the measurements as charge
   evidence, exactly like invoices.

Explicitly not in this phase: usage-based prices, metered invoice lines,
quotas, overage charges, and any rollup table.

**Why**: Measurements are facts, and facts should be append-only so a
backfill or a late arrival is counted once and history stays auditable.
Aggregating on write would force read-modify-write counters, and a lost update
would silently corrupt a trend that later feeds a churn signal. The composite
foreign key is the difference between "the service validates attribution" and
"the database cannot store a misattributed row", which matters because one
bad customer link poisons every per-customer aggregate. Keeping pricing out
means this phase cannot change a single invoice: metering is a new read
surface, not a new charging path, so it is safe to ship before the pricing
rules (rounding, proration, overage) are decided.

**Rules**:
- Usage rows are facts: no ``UPDATE`` or ``DELETE`` through the application.
  A correction is a compensating event, never a row edit.
- If a rollup table is added, it must be derivable from ``usage_events``
  alone and rebuildable from scratch.
- Never zero-fill a missing day in a trend input; a gap is a missing
  integration until proven otherwise.
- Metering may not alter any invoice until a pricing decision is recorded and
  a golden-file test covers the metered invoice.
- One metric name per meaning: lowercase dotted keys, no per-integration
  aliases.

**Verification (2026-12-01, measured)**: 37 new tests pass (service, API,
GDPR); **99.19%** line coverage on `usage_service.py` and `api/usage.py`;
full backend suite **93.72%** against the 92% gate; `ruff` and `mypy` clean
(116 source files). Migration `0020_usage_events` applies and reverts cleanly
on a scratch Postgres 16 database. A direct insert naming the wrong customer
is rejected by the database and asserted in `test_usage_service.py`.

**Alternatives**: (a) aggregate at write time into daily rollups - rejected:
backfills and corrections would need read-modify-write counters, and the raw
facts would be lost; (b) store ``customer_id`` without the composite foreign
key - rejected: attribution bugs are silent and poison every per-customer
aggregate; (c) add anonymous ingestion with a shared token - rejected: no key
rotation or scoping model exists, and a customer session already covers
self-reporting; (d) bill from usage in the same phase - rejected: pricing
needs its own decision on rounding, proration and overage, and an unintended
invoice change is worse than a later feature; (e) make quantity decimal now -
deferred: no price consumes it, and integer quantities match the platform's
existing quantity semantics.

---

## DECISIONS-073 - Churn risk is an explainable rule with persisted snapshots, not a served model (Phase 64)

**Context**: Churn prediction was the weakest intelligence cell. The platform
had no usage signal until Phase 63 and no record of what it believed about a
customer over time. DECISIONS-071 is explicit that no trained model is served;
the Phase 9 logistic spike scored at chance (ROC AUC 0.5526). Shipping a model
now would be decoration, but leaving the cell empty gives account owners
nothing to act on and leaves no dataset for a future model.

**Decision**:

1. **Score churn with a documented rule**, currency-free so plans compare:
   scheduled cancellation 55; past-due age 3/day capped 25; failed payments in
   90 days 5 each capped 15; usage drop up to 25 over two 7-day windows, only
   with a real baseline (at least 50 units across at least 3 events). The total
   caps at 100.
2. **Tiers**: `critical` >= 70, `at_risk` >= 45, `watch` >= 20, else `low`.
3. **Every score carries its factors** (code, label, points, human detail) and
   one deterministic suggested action naming the highest contributor.
4. **Persist one snapshot per customer per UTC day** in
   `churn_risk_snapshots`, with the factor JSONB stored rather than
   recomputed. `(customer_id, snapshot_date)` is unique; the daily job is
   idempotent unless explicitly forced.
5. **Reads are live and read-only**; snapshots are written by the worker and
   by an admin-only endpoint. Staff can read risk; only admins can persist.
6. **The copilot may report risk, never act on it.** The tool runs in the same
   Postgres `READ ONLY` transaction as every other tool.
7. **Erasure deletes snapshots.** They are profiling data, not a financial
   record with a retention duty; they appear in the subject export first.

**Why**: A rule is the only honest thing to serve before the data exists to
validate a model, and an unexplained score is not actionable. Storing the
factors means a later rule change cannot rewrite history, which matters both
for audits and for training. Persisting daily snapshots is the point: a model
needs prior beliefs plus outcomes, not just churn labels, and the table starts
accumulating that history now. Keeping the score out of the write path means a
false positive can never change a plan, send an offer or move money. The
weights are hand-set and stated as such; they are a baseline to beat, not a
claim of predictive accuracy.

**Rules**:
- The score never changes a plan, sends a retention offer, or applies a
  discount. Those are human decisions.
- Snapshot factors are immutable history: never recompute a past day with new
  rules.
- A future model must be compared with this rule on a **time-based split** and
  must beat it on precision@k before it is served; shadow scoring comes first.
- Do not zero-fill a missing usage window; a gap is missing data, not a drop.
- Keep the score currency-free. Revenue at risk is a separate, currency-
  partitioned calculation.
- Erasure removes snapshots; export includes them.

**Verification (2026-12-02, measured)**: 43 new tests across the scoring
service, API, metrics, copilot and GDPR; full backend suite green with
coverage above the 92% gate; `ruff` and `mypy` clean (120 source files);
frontend `tsc -b` clean and vitest 30/30. Migration `0021_churn_risk` applies
and reverts cleanly on a scratch Postgres 16 database. A snapshot is written
once per UTC day, a forced refresh updates the same row, and an anonymized
customer is excluded from scoring.

**Alternatives**: (a) train and serve a model now - rejected: the inputs and
outcome history do not exist, so it would score at chance and mislead; (b)
compute the score live and never persist it - rejected: no training set, and
no way to show what was believed last month; (c) auto-apply a retention
discount above a threshold - rejected: a false positive spends money without
approval; (d) include revenue at risk in the score - rejected: mixing
currencies makes scores incomparable and hides the behavioural signal; (e)
score canceled customers for win-back in the same feature - rejected: that is
a different population and a different model; (f) wait for a perfect feature
set - rejected: four signals already produce an actionable, explainable list,
and the snapshots make the next iteration possible.

---

## DECISIONS-074 - Decline classes drive advice and measurement, not automatic retries (Phase 65)

**Context**: Until Phase 65 a failed gateway charge was only
`payments.status = 'failed'`. The gateway's reason was discarded at the
webhook boundary, so dunning sent the same four-step ladder regardless of
whether the card had insufficient funds or had been reported stolen, and the
platform could not say whether any recovery happened. Smart dunning was the
weakest of the six target use cases.

**Decision**:

1. **Store the reason and a stable class.** Payments keep
   `decline_code` (raw, bounded), `decline_message` (bounded) and
   `decline_class` (`soft | hard | no_retry`). The class is captured at
   decline time and stored, so changing the classification table never
   rewrites history. A later success keeps the decline fields.
2. **Classify conservatively.** Known gateway codes map through a versioned
   code table; generic Razorpay envelopes additionally inspect the
   description text. Any present but unrecognised reason is **hard**, never
   soft. Any missing reason is **no class**: an expired Payment Link is a
   failed status, not a card decline.
3. **Policy is advice, not action.** `soft` recommends a retry in 2 days and a
   different method if it fails again; `hard` asks for a new payment method
   before any retry; `no_retry` says stop and contact support. The platform
   stores no card credentials and never charges off-session, so no retry is
   executed automatically.
4. **Copy is class-aware; cadence is not.** Reminder and final-notice emails
   carry the guidance for the newest decline on the invoice. The suspension
   notice is excluded - it is about access ending and must not promise a
   retry. `DUNNING_SCHEDULE_DAYS` and the state transitions are unchanged.
5. **Recovery is measured, event-level, and labelled observational.** A
   decline is recovered when the same invoice has a succeeded payment inside
   the recovery window. Failures with no reason are reported as `unknown`, not
   dropped. The dunning split (after a notice vs not) is reported as a signal
   with an explicit non-causal note; there is no control group.
6. **Human-in-the-loop only.** The report and the copilot tool are read-only;
   neither can retry, refund, suspend or change a payment method.

**Why**: A retry is a money decision. Retrying a stolen card, or guessing
"retry" on an unknown decline, repeats a charge the issuer already refused;
asking for a new method only costs the customer one extra step. Keeping the
raw code next to the class means a later, better table can be evaluated
against what actually happened. Measuring recovery per class is the only way
to know whether the advice works, and stating that the comparison is
observational prevents a plausible-looking number from being sold as lift. No
automatic retries ship because the platform has nowhere safe to keep card
credentials; pretending otherwise would be the dishonest version of this
feature.

**Rules**:
- Never retry a `no_retry` instrument; never retry any instrument
  automatically.
- Unknown but present reasons classify as `hard`; missing reasons classify as
  nothing.
- Stored decline evidence is append-only history: duplicate notifications may
  fill a missing code but must not overwrite an existing reason.
- Do not change the dunning cadence or state machine from a decline class.
- Recovery is event-level and observational; never present the dunning split
  as causal lift.
- Prometheus labels use known codes plus `other`; never label by raw gateway
  strings.

**Verification (2026-12-02, measured)**: 527 backend tests pass with 94.24%
coverage against the 92% gate; `ruff` and `mypy` clean (124 source files);
frontend `tsc -b` clean and vitest 31/31. Migration `0022_payment_declines`
applies, reverts and re-applies cleanly on a scratch Postgres 16 database.
Tests cover every code family, generic-code message resolution, the
conservative default, duplicate-failure history, success after a decline,
in-place and separate-payment recovery, the recovery window, legacy unknown
failures, class-aware notice copy and the gauges/counters.

**Alternatives**: (a) retry soft declines automatically off-session -
rejected: the platform stores no card credentials, and a real retry needs
gateway subscriptions or a vault; (b) treat every failure the same and keep
the fixed ladder - rejected: the customer is told nothing useful and recovery
cannot be measured; (c) default unknown codes to soft so more money is
retried - rejected: a wrong retry repeats a refused charge, which is worse
than asking once for a new method; (d) store only the class and drop the raw
code - rejected: history would be rewritten by every table change and the raw
reason is the audit evidence; (e) accelerate suspension for hard declines -
rejected: that is a money/state decision disguised as a copy tweak; (f) ship a
learned retry-timing model - rejected: there is no outcome history yet and
DECISIONS-071 forbids serving an unvalidated model.

---

## DECISIONS-075 - Plan changes are durable history; the forecast stays mechanical and the backtest is scoped (Phase 66)

**Context**: The forecast could only subtract known cancellations from
current MRR. Expansion and contraction were invisible: `subscriptions` keeps
only the current plan, and the `subscription.plan_changed` webhook event is
dropped entirely when the customer has no active endpoint. Nothing the
forecast produced was ever stored, so the projection itself could not be
scored later. Forecasting was the weakest remaining intelligence cell.

**Decision**:

1. **Record every committed plan change unconditionally** in an append-only
   `subscription_plan_changes` table, in the same transaction as the
   subscription update. Store the from/to plan, price, amount and quantity,
   the currency, the monthly-normalised delta, the change kind, the proration
   invoice and the actor. `subscriptions` stays the audited source of truth;
   this is derived history, like the churn snapshots.
2. **Keep the base projection mechanical.** A plan change is already reflected
   in current MRR; extrapolating it into the base as well would double count.
   No trend is invented.
3. **Offer the run-rate as a separate, gated scenario.** It repeats the
   observed 90-day net delta once per month, per horizon, and only after 90
   days of history and 10 changes. Below that it is absent with a reason. It
   is labelled an assumption, never the base forecast, uses the unrounded net
   so rounding cannot accumulate, and floors at zero MRR.
4. **Backtest only what can be backtested honestly.** The per-step
   dunning-recovery rate is fitted on an older train window and scored on a
   later test window whose outcome is fully resolved, using the Brier score
   against an overall-rate baseline. Scores are withheld below 20 train and
   10 test attempts. An unseen test step falls back to the overall train rate.
5. **State the inference limits in the response.** The backtest note says the
   dunning step is not randomised, so the result is association, not lift, and
   that the MRR projection is not what is scored. No model is served
   (DECISIONS-071).

**Why**: The forecast needs history to say anything about expansion, and the
webhook event was the wrong place to get it because it is conditional on a
subscriber existing. Writing history in the same transaction makes a
rolled-back change leave no row and a committed change impossible to miss.
Gating the run-rate keeps a handful of early changes from being presented as a
trend; making it a separate scenario means the base number stays defensible
even when the scenario is wrong. Backtesting the recovery input is the only
honest validation available today - the MRR projection has no stored past
versions - and the Brier comparison answers a real question: did the step
split add information beyond a single average rate? Saying "association, not
lift" prevents a plausible number from being sold as causal.

**Rules**:
- Plan-change rows are append-only; never update or delete one. Corrections
  are new rows.
- Never write a plan-change row for a preview or a rejected change; write it
  in the same transaction as the commit.
- Normalise every delta to a monthly amount before storing or comparing it.
- Never add the run-rate scenario to `projected_mrr_by_currency`; it is a
  separate field with its own gate and assumption text.
- Withhold backtest scores below the sample guards; never fill a missing step
  rate with zero.
- Never describe the backtest as lift, and never claim the MRR projection is
  validated.

**Verification (2026-12-03, measured)**: 546 backend tests pass with 94.45%
coverage against the 92% gate; `ruff` and `mypy` clean (127 source files);
frontend `tsc -b` clean and vitest 32/32. Migration
`0023_plan_change_history` applies, reverts and re-applies cleanly on a
scratch Postgres 16 database. Tests cover upgrade/downgrade deltas, proration
linkage, preview and rejected no-ops, ordering, the no-webhook case, the
empty/sparse/available run-rate paths with hand-computed 30/60/90 scenarios,
and a hand-computed Brier comparison (0.195 vs 0.2225) with the unseen-step
fallback.

**Alternatives**: (a) reconstruct history from `audit_logs` JSONB - rejected:
it is an audit trail, not a typed history, and the normalisation and actor
semantics would be re-derived on every read; (b) rely on the
`subscription.plan_changed` webhook event - rejected: it is dropped when no
endpoint is subscribed, which is the common case; (c) extrapolate plan changes
into the base projection - rejected: double counting and an invented trend;
(d) show the run-rate immediately - rejected: a handful of changes is noise,
and the UI would imply a confidence the data cannot support; (e) backtest the
MRR projection against current state - rejected: there are no stored past
projections, so any score would be fabricated; (f) train a model on the new
history - rejected: 90 days of one-sided data cannot support one, and
DECISIONS-071 forbids serving an unvalidated model; (g) record quantity-only
changes in the same table now - deferred: they take effect at renewal with no
proration, and mixing them with immediate plan changes would muddy the delta
semantics.

---

## DECISIONS-076 - Copilot actions are proposed, never executed, and confirmed by a human (Phase 67)

**Context**: The copilot answered questions but could not act, so workflow
automation stopped at "a human reads the answer and does it by hand". Letting
a model call a mutation tool directly would break the read-only guarantee that
makes the copilot safe: a hallucinated subscription id or a misread question
would change billing state. Yet leaving every action as a separate manual
screen wastes the context the copilot already has.

**Decision**:

1. **Separate propose from execute.** A proposal is an inert row with typed,
   validated arguments and a human-readable summary. Nothing changes until a
   different request confirms it. The read-only copilot and its `READ ONLY`
   transaction are unchanged.
2. **Whitelist actions.** Only `pause_subscription` and `resume_subscription`
   ship. The action name and stored status are CHECK-constrained; unknown
   actions and invalid arguments are rejected before a row is written.
3. **Confirm with the confirming actor's rights.** The confirm endpoint loads
   the subscription through the existing access check and calls the existing
   service method, so permissions, state transitions, invoices and audit
   triggers are not reimplemented in the action layer.
4. **Single use, short TTL.** A proposal can be confirmed once; a second
   confirm is a conflict. It expires after 15 minutes by default (1-60
   configurable) and cannot be confirmed afterwards.
5. **Expiry is derived, not persisted.** An expired proposal is reported as
   `expired` without editing the row, so history is never rewritten by a
   cleanup path. The row keeps `proposed` and its original timestamps.
6. **Two audit records, on purpose.** The proposal row is the decision record
   (who proposed, who decided, when, arguments, result). The mutation itself
   is recorded by the existing database trigger in `audit_logs` with the
   confirming actor. The proposal table is not added to `AUDITED_TABLES`.
7. **The summary states the consequence.** Pause says service stops now;
   resume distinguishes a continuing period from an elapsed period that will
   start a new one and issue an invoice now.

**Why**: The dangerous part of an agentic action is the gap between "what the
user meant" and "what the tool did". A proposal makes that gap visible and
puts a human decision in it, while still letting the copilot carry the context
and pre-fill the arguments. Confirming through the existing service keeps one
implementation of every business rule. Deriving expiry avoids a background job
and avoids rewriting a record just to mark it old. Splitting the two audit
records keeps the decision and the mutation independently inspectable.

**Rules**:
- Never execute an action from a propose request; never let the LLM provider
  call an action tool.
- Never confirm a proposal that is not `proposed`, is expired, or was already
  decided.
- Always execute with the confirming actor, not the proposer.
- Keep the action and status whitelists in the database CHECK constraints as
  well as the service.
- Report expired proposals without editing the stored row.
- State the consequence in the summary, including the invoice risk on resume.
- Do not add the proposal table to `AUDITED_TABLES`; the mutation it causes is
  already audited, and the proposal row is its own record.

**Verification (2026-12-03, measured)**: 556 backend tests pass with 94.59%
coverage against the 92% gate; `ruff` and `mypy` clean (129 source files);
frontend `tsc -b` clean and vitest 34/34. Migration
`0024_copilot_actions` applies, reverts and re-applies cleanly on a scratch
Postgres 16 database. Tests cover the role gates, inert propose, confirm plus
the trigger-written audit row and actor, single use, cancel terminality,
derived expiry with the stored row unchanged, unknown action/arguments/target,
an invalid transition at propose time, and resume with and without an elapsed
period.

**Alternatives**: (a) let the LLM call mutation tools directly - rejected: one
hallucinated id changes billing state, and the read-only guarantee disappears;
(b) execute immediately on propose - rejected: that is the same as (a) with
extra steps; (c) implement pause/resume inside the action layer - rejected:
duplicated business rules, permissions and audit behaviour; (d) mark expiry by
updating the row - rejected: history would be rewritten by a cleanup concern;
(e) keep a separate approval role - deferred: useful, but the platform has one
staff role today and inventing a role is a bigger product decision; (f) ship a
broad action catalogue - rejected: each action is a new money/state risk and
needs its own confirmation semantics; (g) add the proposal table to the audit
trigger list - rejected: the proposal row is already the decision record and
the mutation is audited separately, so it would duplicate the trail.

---

## DECISIONS-077 - Usage is priced linearly and billed in arrears at period close (Phase 68)

**Context**: Phase 63 records append-only usage facts but does not price them,
so metered plans still bill a flat fee. The obvious next step is to charge for
what was used, but usage is only known when a period ends, so the billing
moment, the price that applies, and the exactly-once guarantee all have to be
decided before any code touches an invoice.

**Decision**:

1. **One price per plan/currency/metric.** A `usage_prices` row carries a
   `unit_amount_minor` per single unit and a per-period `included_quantity`.
   The amount is `max(0, quantity - included) * unit` in integer minor units,
   with no rounding.
2. **The price at the period start governs the period.** Prices are
   effective-dated by `created_at` / `archived_at`. A price created mid-period
   applies from the next period; an archived price still governs periods that
   started before it was archived. A period is never repriced halfway through.
3. **Bill in arrears, at close.** Usage is invoiced for the period that just
   closed: at renewal, at a scheduled cancellation, at an immediate
   cancellation (the elapsed part of the period) and at resume after the
   period elapsed while paused. Usage is not billed at pause, because the
   period has not closed.
4. **Only positive amounts produce a charge.** Usage inside the allowance
   produces no invoice line and no charge. There is no zero-value invoice.
5. **Idempotency is a constraint.** `usage_charges` is unique per
   `(subscription, metric, period_start, period_end)`; the renewal path keeps
   the subscription row lock it already holds. A second run for the same window
   bills nothing.
6. **Invoices are typed.** `invoices.kind` is `subscription | proration |
   usage`; usage lines carry a nullable `metric_key` and a `BigInteger`
   `quantity` (usage can exceed 32-bit counts). Existing invoices keep their
   behaviour apart from the kind tag.
7. **The estimate is honest.** `GET /subscriptions/{id}/usage/estimate`
   returns a subtotal **before discounts and tax**, and lists unpriced metrics
   explicitly rather than dropping them.
8. **No overlap-aware billing.** Call sites pass disjoint windows; the engine
   trusts that rather than detecting overlap. Paused-forever usage is billed
   only when the subscription is cancelled or resumed; there is no background
   close job.

**Why**: In arrears is the only honest moment for metered billing: the quantity
does not exist before the period closes. Fixing the price at period start makes
a mid-period catalog edit a next-period event instead of a retroactive surprise,
and keeps an archived price valid for windows it already governed. A database
uniqueness constraint is stronger than "the code remembers"; it survives a
retry, a double-submit and a re-run of the cycle. Only billing positive amounts
keeps the invoice list free of noise. Returning a pre-tax subtotal avoids
pretending the estimate is the final number when discounts and tax are computed
on the invoice itself.

**Rules**:
- Never price a period with a price created after that period started.
- Never bill the same `(subscription, metric, window)` twice; rely on the
  unique constraint, not a read-then-write check alone.
- Never bill usage at pause; bill it when the period closes.
- Never emit a zero-amount usage line or a usage invoice with no lines.
- Never silently drop an unpriced metric from the estimate; list it.
- Keep the estimate a pre-tax, pre-discount subtotal and say so.
- Treat call-site windows as disjoint; do not claim overlap protection that is
  not implemented.

**Verification (2026-12-04, measured)**: 572 backend tests pass with 94.70%
coverage against the 92% gate; `ruff` and `mypy` clean (131 source files);
frontend `tsc -b` clean and vitest 37/37. Migration `0025_usage_pricing`
applies, reverts to `0024_copilot_actions` and re-applies cleanly on a scratch
Postgres 16 database. Tests cover price CRUD/auth/validation, the estimate and
its allowance/unpriced handling, renewal arrears, window idempotency, the free
tier, a missing price, multiple metrics, price-effective-at-start, an archived
price, scheduled and immediate cancellation, resume after an elapsed period,
and the tax/discount path.

**Alternatives**: (a) bill usage at ingest - rejected: the quantity is not
final and a price change would have to be reversed; (b) price with the price in
force at period end - rejected: a mid-period edit would retroactively change a
period the customer already used; (c) allow overlap-aware billing now -
deferred: the call sites are disjoint, and detecting overlap needs a different
data model and a partial-billing policy; (d) emit a zero invoice for usage
inside the allowance - rejected: noise, and no money moved; (e) include tax and
discounts in the estimate - rejected: both can depend on the final invoice, so
the estimate would be a false promise; (f) add tiers, commitments and overage
bands - deferred: a larger pricing model, and this phase's job is the
meter-to-invoice path; (g) let a background job close paused periods - deferred:
useful, but the cancel/resume paths cover the common case and the gap is
documented.

---

## DECISIONS-078 - A churn model is evaluated on a later window and never served by the gate (Phase 69)

**Context**: Phase 64 persists a daily snapshot per customer, so the platform
now has the one asset a supervised churn model needs: a time-ordered record of
what was believed, followed by what actually happened. The temptation is to
train a model and swap it in for the rule. DECISIONS-071 forbids that until the
model beats the rule out of sample, but "out of sample" has to mean something
concrete: a random split leaks the future into the past, and a single accuracy
number hides the ranking decision the product actually makes.

**Decision**:

1. **Build the label from lifetimes, not from a snapshot.** A snapshot is
   labelled churned when the customer had no live subscription at
   `snapshot_date + horizon_days` (30 by default). A subscription is live when
   it had started and had not ended (cancellation, scheduled period end,
   expiry). Replacement subscriptions count, so the label is customer-level.
2. **Only resolved outcomes.** A snapshot is eligible only if its whole
   horizon has elapsed. The service never guesses a label for a window that is
   still open.
3. **Split by time.** Earlier snapshot days train, later snapshot days test.
   There is no random split and no shuffling across the boundary.
4. **Compare with precision@k, not accuracy.** Both the rule and the model rank
   the test snapshots; the metric is the share of the top 10% that really
   churned. This matches the product decision ("who do we look at first?") and
   is robust to class imbalance.
5. **A small, deterministic model.** Five features (score and the four signal
   points) and an L2 logistic regression with zero initialisation and a fixed
   iteration count. It is fitted in-process for the report only; it is never
   persisted, cached, or read by scoring, invoicing or actions.
6. **Guards before a number.** Below 20 train or 10 test snapshots, or with a
   single class in either window, both precision numbers are withheld and
   promotion is refused.
7. **Promotion is necessary, not sufficient.** `promotion_recommended` requires
   a 0.05 precision@k win on the held-out window. Even then `served` is false:
   serving a model needs real production telemetry, a monitoring plan and a
   separate decision. The rule remains the live score.

**Why**: A time split is the only honest test of a churn model, because the
product uses the score to look forward. Precision@k matches the actual use:
a human works a short list. Keeping the model in-process and unpersisted means
the evaluation cannot accidentally become the production path, and the guards
stop a thin or one-class dataset from producing a confident-looking number.
Deriving the label from subscription lifetimes reuses committed rows instead of
introducing a second, hand-maintained outcome table.

**Rules**:
- Never train or test on a snapshot whose outcome window has not elapsed.
- Never split randomly across the train/test boundary.
- Never report precision@k below the sample or class-balance guards.
- Never let the evaluation model be read by scoring, invoicing or actions.
- Always report `served: false`; promotion is a recommendation.
- State that a precision@k win is association on this data, not proven lift.
- Keep the rule as the live score until a separate, reviewed decision changes
  it.

**Verification (2026-12-04, measured)**: 579 backend tests pass with 94.68%
coverage against the 92% gate; `ruff` and `mypy` clean (132 source files);
frontend `tsc -b` clean and vitest 38/38. No migration. Tests cover the time
split and label derivation, a rule-hostile dataset where the model wins
precision@k, replacement subscriptions before and after the horizon, the
insufficient-data guards, and endpoint auth/parameter validation.

**Alternatives**: (a) swap the model in and watch production - rejected: no
real telemetry and no rollback story, and DECISIONS-071 forbids it; (b) use a
random train/test split - rejected: it leaks later behaviour into training and
overstates the model; (c) optimise accuracy - rejected: the classes are
imbalanced and the product ranks a short list; (d) serve the model when it
wins one split - rejected: one window is not enough, and serving needs
monitoring and a review; (e) train on raw invoice/payment features now -
deferred: the snapshot is the durable asset and the first honest comparison is
snapshot-vs-rule; (f) persist the fitted model - rejected: the evaluation must
not become an accidental production artifact; (g) let the evaluation write
scores back to snapshots - rejected: it would blur observation and belief.

---

## DECISIONS-079 - Evaluation runs are immutable and promotion is a single recorded human decision (Phase 70)

**Context**: Phase 69 produced a good comparison and then discarded it. An
operator could not answer "what did we measure last week?", "did coverage
change?", or "did anyone approve this?". A gate that leaves no trail is not a
gate: the next person re-runs the evaluation, sees a different number and has
no record of why the previous one was ignored. At the same time, persisting a
model or letting a positive report change the live score would turn an
evaluation into a deployment by accident.

**Decision**:

1. **A run is an immutable report.** Persisting copies the report into
   `churn_evaluation_runs`, including the full JSONB payload and a few
   denormalised headline columns for listing. The row is never edited; a new
   measurement is a new row.
2. **Coverage and drift travel with the run.** Each report states how many days
   in the requested window actually had a snapshot and whether that is below
   0.5, and compares train/test mean score, churn rate and tier shares. A
   coverage or drift warning does not block a run; it warns the reviewer.
3. **One terminal review per run.** `churn_promotion_reviews` has a unique
   `run_id`. A review is `promote`, `hold` or `reject`, with an optional note
   and the reviewer. A second review is a conflict, not an overwrite.
4. **Promotion is gated on the Phase 69 report.** `promote` is accepted only
   when the run is sufficient and `promotion_recommended` is true. `hold` and
   `reject` are always accepted, including on withheld runs.
5. **A review never changes what is served.** `served` is copied from the
   report (false today) and is not writable by the review path. Serving a model
   remains a separate reviewed code change (DECISIONS-071, DECISIONS-078).
6. **Role split.** Staff may evaluate, persist and read runs; only admins may
   review. The API enforces this; the UI hides review controls from staff.
7. **The new tables are their own records.** They are not added to
   `AUDITED_TABLES`: the run is the measurement and the review is the decision,
   the same reasoning as the Phase 67 copilot proposal table.

**Why**: Storing the report makes the comparison reproducible and lets a
reviewer see exactly what was measured. A unique terminal review makes the
decision auditable and prevents a later reviewer from quietly replacing an
earlier one. Separating "recommended" from "served" keeps the safety property
of Phase 69: a good number is necessary, never sufficient, to change the live
score. Coverage and drift are included because a precision@k win on a sparse or
shifted sample is not trustworthy, and the reviewer needs to see that before
deciding.

**Rules**:
- Never edit a stored run; write a new one.
- Never allow a second review of the same run.
- Never allow `promote` on a withheld or non-recommended run.
- Never let a review flip `served` or change a live churn score.
- Always keep the full report alongside the headline columns.
- Always show coverage and drift warnings to the reviewer.
- Keep review admin-only; staff can measure and read.

**Verification (2026-12-04, measured)**: 586 backend tests pass with 94.83%
coverage against the 92% gate; `ruff` and `mypy` clean (134 source files);
frontend `tsc -b` clean and vitest 41/41. Migration `0026_churn_evaluation_runs`
applied, reverted to `0025_usage_pricing`, and re-applied on a scratch database.
Tests cover persist/read-back with coverage and drift, the promotion gate on an
insufficient run, a successful promotion that leaves `served` false, the
one-review rule, role gating, missing runs, invalid decisions and window
validation.

**Alternatives**: (a) keep the evaluation ephemeral and log to stdout -
rejected: no durable review trail and no way to compare runs; (b) store only
the headline numbers - rejected: a later reader could not see how the number
was produced; (c) allow a review to be edited - rejected: it destroys the
audit trail and lets a decision change silently; (d) let `promote` flip
`served` - rejected: that is a deployment disguised as a review, and there is
no monitoring or rollback; (e) block a run when coverage is low - rejected:
the operator should see and judge the warning, not lose the measurement; (f)
schedule runs now - deferred: scheduling, alerting and a production drift
monitor are operational work that needs a real deployment, not another
in-process endpoint.

---

## DECISIONS-080 - Schedule the churn gate, measure per-customer coverage, test drift (Phase 71)

**Date**: 2026-12-05

**Context**: Phase 70 made a run storable and reviewable, but the run only
happened when an admin pressed a button. A single manual run cannot answer
"is the model still comparable to the rule?" and day-level coverage can look
complete while most live customers were never snapshotted. The Phase 70 drift
check was also a fixed threshold, so a small sample could cross it by noise
and a large sample could hide a real shift below it.

**Decision**:

1. **The worker schedules the evaluation.** After the daily churn snapshot,
   the worker calls `ChurnEvaluationRunService.maybe_persist_daily`. It checks
   for an existing run in the current UTC day first and returns without
   computing a second time. `CHURN_EVALUATION_DAILY_ENABLED` (default true)
   disables it. The worker still runs every minute; the day check is cheap.
2. **An insufficient run is still stored.** Scheduling must produce a history
   that shows coverage improving. A withheld run is a measurement, not an
   error, so it is persisted exactly like a sufficient one.
3. **Coverage is measured per customer-day.** The report keeps the Phase 70
   day ratio and adds `customer_days_expected`, `customer_days_present` and
   `customer_coverage_ratio`: for every customer with a live subscription on
   a day in the window, did that customer have a snapshot that day? The
   warning fires when either ratio is below 0.5. The sample builder now loads
   every subscription created before the window end, not only customers who
   already have a snapshot, so a missed customer is visible.
4. **Drift is a significance test plus an effect size.** The report adds
   `churn_rate_p_value` (pooled two-proportion z-test) and
   `score_mean_p_value` (two-sample z-test on means, normal approximation),
   and states the method. Drift is flagged when a test is significant
   (p < 0.05) and the effect is meaningful (0.05 churn-rate points, 5 score
   points, or 0.10 tier-share movement), or when the Phase 70 large-effect
   fallback is exceeded. A p-value alone is not drift: with enough rows a
   trivial difference becomes significant.
5. **Metrics and alerts are DB-derived.** `/metrics` emits
   `bl_db_churn_eval_runs_total`, `_pending_reviews`,
   `_latest_run_timestamp_seconds`, `_latest_age_seconds`,
   `_coverage_ratio`, `_customer_coverage_ratio`, `_drift_detected`,
   `_promotion_recommended` and `_insufficient` from the latest stored run.
   They are omitted when no run exists, so "never evaluated" is
   distinguishable from "evaluated and healthy". `alerts.yml` gains a
   `brightloop-intelligence` group: missing (absent for 72h), stale (>48h),
   low customer coverage, drift detected, and a run waiting 24h for a review.
6. **Serving, review semantics and audit scope are unchanged.** The model is
   still not served, `served` remains false, a review is still terminal, the
   full report is still duplicated into headline columns, and the run/review
   tables remain outside `AUDITED_TABLES`.

**Why**: A gate that only runs when someone remembers is not a gate. A daily
history turns a one-off comparison into a trend an operator can act on, and
per-customer coverage closes the Phase 70 hole where one snapshot made a day
look complete. Statistical tests make drift honest about sample size while the
effect-size requirement keeps a huge sample from flagging an operationally
irrelevant change. Alerting on the stored run, rather than on worker memory,
works for the separate worker process and keeps the signal visible even when
the worker is down.

**Rules**:
- Never compute or store more than one evaluation run per UTC day.
- Never drop an insufficient run; it is evidence of coverage, not a failure.
- Never treat a p-value alone as drift; require a meaningful effect or the
  large-effect fallback.
- Never let the scheduler, a run or an alert change `served` or a live score.
- Never emit a fake zero for a run that does not exist; omit the series.
- Keep the new alerts informational or warning, not paging.
- Never fail to list an older run because it lacks a newer field; show it as
  unmeasured (`n/a`).
- Treat the once-per-day guarantee as single-worker; add a database constraint
  before running multiple worker replicas.

**Verification (2026-12-05, measured)**: 592 backend tests pass with 94.82%
coverage against the 92% gate; `ruff` and `mypy` clean (134 source files);
frontend `tsc -b` clean and vitest 41/41; `promtool check rules` accepts
`infra/monitoring/alerts.yml` (22 rules). No migration is added: the phase
reads existing snapshots, subscriptions, runs and reviews. Tests cover
per-customer coverage with a missed live customer, drift on shifted and
identical windows, once-per-day persistence, a worker cycle storing exactly one
run, the new metrics gauges, and a legacy Phase 70 run still listing with null
Phase 71 fields.

**Alternatives**: (a) add a cron container - rejected: the worker already
exists, already holds the snapshot job and already has the clock and audit
context; (b) keep day-level coverage only - rejected: it cannot see a customer
the snapshot worker missed; (c) flag drift on a p-value alone - rejected:
significance grows with sample size and would page on trivial changes; (d)
flag drift on fixed thresholds only - rejected: the Phase 70 threshold cannot
tell noise from a real shift; (e) alert from worker counters - rejected: the
worker is a separate process with no scrape endpoint; (f) serve a promoted
model now - rejected: still no artifact registry, rollback or production
telemetry (DECISIONS-071, DECISIONS-078).

---

## DECISIONS-081 - Enforce the daily gate in the database, use exact drift statistics, audit the gate, and amend reviews append-only (Phase 72)

**Date**: 2026-12-06

**Context**: Phase 71 shipped an operational gate but left four engineering
gaps that were documented rather than fixed. The once-per-day check was a
query, so two worker replicas could both pass it and store two runs. Drift used
a pooled z-test for the churn rate and a normal approximation for the mean,
with no multiple-comparison correction, so a small sample could be misread and
two tests inflated the false-positive rate. The run and review tables were
outside the database-enforced audit trail. A review was terminal, so a wrong
call could only be answered by waiting for a new run. This phase closes those
gaps without serving a model.

**Decision**:

1. **The UTC day is claimed in the database.** `churn_evaluation_day_locks`
   has `day` as its primary key. The worker uses
   `INSERT ... ON CONFLICT DO NOTHING ... RETURNING day`; the claim is inserted
   in the same transaction as the run, so a second replica gets no row and
   stores nothing, and a failed evaluation rolls the claim back so the next
   cycle retries. Manual API runs deliberately bypass the claim because an
   admin may want more than one measurement in a day.
2. **Drift uses exact tests and a correction.** The churn-rate table is tested
   with a two-sided Fisher exact test, falling back to the pooled
   two-proportion z-test above 5,000 rows because enumerating the hypergeometric
   tail stops being cheap. The mean score is tested with Welch's t-test, using
   the regularized incomplete beta function for the two-sided p-value. Both
   p-values are Holm-Bonferroni adjusted for the two comparisons; the report
   keeps the raw values and adds `*_p_adjusted` and
   `p_value_adjustment: "holm"`. The drift flag uses the adjusted values, still
   requiring a meaningful effect or the large-effect fallback.
3. **The gate is audited.** `churn_evaluation_runs` and
   `churn_promotion_reviews` join `AUDITED_TABLES`, and migration
   `0028_audit_churn_eval` installs the same row-change trigger as the money
   tables. A run insert and a review insert now appear in `audit_logs` inside
   the same transaction. Amendments are not separately audited: the amendment
   row is itself the immutable record and has no update or delete route.
4. **A review can be corrected without being rewritten.** Migration
   `0029_review_amendments` adds `churn_promotion_review_amendments`. An admin
   posts to `/churn-risk/evaluation/runs/{id}/review/amendments`; the original
   review is untouched, the latest amendment is the `effective_decision`, and
   `review_history` returns the review followed by every amendment with its
   reviewer and note. `promote` remains gated on the run's evidence, and
   `bl_churn_promotion_amendments_total` counts amendments by decision. The
   initial review is still one per run.
5. **Serving, scope and shape are unchanged.** `served` stays false, no model
   artifact is written or loaded, the full report is still duplicated into
   headline columns, and customer-day coverage still infers pauses from
   timestamps. Older runs without the new fields still list, with `null`
   adjusted p-values and an empty review history.

**Why**: A concurrency guarantee that lives in a `SELECT` is not a guarantee.
A primary key on the day makes the database, not timing, decide the winner, and
keeping the claim in the run transaction means a failure cannot burn the day.
Exact tests are the right default for the small windows this platform has, and
Holm costs almost nothing while removing the inflated false-positive rate of
two uncorrected tests. The gate measures and decides, so both belong in the
audit trail with the money tables. Amendments preserve the record: an operator
can fix a wrong call without erasing the evidence that the wrong call was made.
None of this moves a live score, which keeps the model honest about its
evidence.

**Rules**:
- Never compute or store a second scheduled run for a UTC day; win the
  database claim first, in the same transaction as the run.
- Never rewrite or delete a review; corrections are append-only amendments.
- Never let an amendment bypass the promotion gate or change `served`.
- Use the Holm-adjusted p-value for the drift decision and still require a
  meaningful effect; never call a p-value alone drift.
- Keep the Fisher test exact for small tables and state the large-sample
  fallback rather than silently switching methods.
- Never fail to list an older run because it lacks a newer field.
- Keep manual API runs outside the day claim; only the worker is rate-limited.

**Verification (2026-12-06, measured)**: 599 backend tests pass with 94.24%
coverage against the 92% gate; `ruff` and `mypy` clean (134 source files);
frontend `tsc -b` clean and vitest 42/42. Migrations
`0027_churn_eval_day_locks`, `0028_audit_churn_eval` and
`0029_review_amendments` apply, revert to `0026_churn_evaluation_runs`, and
re-apply on the `brightloop_mig_check` scratch database; the triggers and both
new tables are present. Tests cover Fisher and Welch values, Holm ordering, the
shifted/identical drift windows, the database day claim, amendment history and
the unchanged original review, the promotion gate on an amendment, the
requires-a-review guard, amendment role gating, and audit rows for run and
review inserts.

**Alternatives**: (a) use a PostgreSQL advisory lock - rejected: a session lock
is not a durable record, is easy to leak and does not show who claimed the day;
(b) add a unique index on `date(as_of)` - rejected: `as_of` is a timestamp and
manual API runs are intentionally allowed more than once a day; (c) use a
chi-square test for the churn rate - rejected: the expected counts are too small
on these windows; (d) skip the multiple-comparison correction - rejected: two
tests on the same split inflate the chance of a false drift flag; (e) edit the
review row in place - rejected: it destroys the decision history the audit
trail exists to protect; (f) serve the model once a run is promoted - still
rejected for the Phase 71 reasons: no artifact registry, rollback or production
telemetry (DECISIONS-071, DECISIONS-078).

---

## DECISIONS-082 - Close metered-usage segments with a cursor so plan changes and paused periods are billed correctly (Phase 73)

**Date**: 2026-12-06

**Context**: Phase 68 billed metered usage in arrears only for the exact
`[current_period_start, current_period_end)` window. That assumed the plan and
the window were stable until the period closed. Neither is true: a plan change
rebinds `subscription.plan_id` mid-period, so the old plan's usage was either
priced under the new plan at renewal or, when the window had already advanced,
never billed at all. A subscription paused forever never reached renewal,
scheduled cancellation or resume, so its final usage window stayed open
forever. Separately, `change_quantity` updated `subscription.quantity`
immediately but wrote no `subscription_plan_changes` row, so the forecast could
not distinguish seat growth from a plan upgrade.

**Decision**:

1. **The subscription carries a usage cursor.** New nullable
   `subscriptions.usage_period_start` is the first instant of metered usage not
   yet billed. `bill_open_usage(subscription, until)` closes
   `[cursor, until)` under the plan currently on the subscription and advances
   the cursor to `until`. It advances even when the segment had no billable
   amount; the cursor, not a `usage_charges` row, is the proof that a segment
   was closed.
2. **A plan change closes two segments.** `change_plan` first bills the old
   segment at `[cursor, now)` under the old plan and prices, then switches the
   plan, then leaves `usage_period_start = now` for the new segment. The two
   windows meet at the change instant and never overlap.
3. **Every lifecycle path uses the same helper.** Renewal and scheduled
   cancellation close at the period end; immediate cancellation closes at
   `now`; resume-after-elapsed closes at the old period end and starts the new
   period at `now`. The worker gains step 2b: a paused subscription whose
   `current_period_end <= now` closes its final segment once and leaves the
   cursor at the old period end, so the next tick is a no-op and a later resume
   cannot re-bill.
4. **Trials do not accrue metered arrears.** When a trial activates, the
   cursor jumps to the trial end with the billing period. Recording trial usage
   stays possible, but it is not invoiced, preserving the prepaid trial policy
   and avoiding a first active invoice that silently includes trial days.
5. **Quantity changes are plan-change history.** `change_quantity` writes the
   same immutable `subscription_plan_changes` row as a plan change, with
   identical from/to plan and price and the old/new quantity. The existing
   `upgrade`/`downgrade`/`lateral` kind is derived from the monthly delta, so a
   seat increase is an upgrade in revenue terms. A no-op change writes nothing.
6. **The estimate follows the cursor.** `estimate_current_period` starts at the
   first unbilled instant, so a plan change or cancellation that already
   invoiced part of the period is not counted again.
7. **Existing rows are backfilled.** Migration `0030_usage_period_cursor` sets
   `usage_period_start = COALESCE(current_period_start, created_at)`; the
   column stays nullable so a hand-built row without a period still works, and
   `open_usage_start` falls back to the period start or creation time.

**Why**: The period is a billing concept, not a usage boundary. A plan change
is exactly the moment the price authority changes, so it has to be the moment
the usage segment changes too. A cursor makes "what has been billed" a stored
fact on the subscription instead of an inference from `current_period_start`,
which any lifecycle transition can move. Advancing the cursor even with no
charges is what makes the guarantee non-overlapping; relying on the
`usage_charges` unique key alone would let an empty or fully-free segment be
re-evaluated after the next transition. Writing quantity changes into the
existing history table costs one row and removes a blind spot the forecast was
already meant to consume.

**Rules**:
- Close the old segment before mutating `plan_id`; never price old usage with
  the new plan.
- Advance the cursor in the same transaction as the charge and never move it
  backwards.
- Use one helper for every closure so renewal, cancellation, resume, plan
  change and the paused-forever worker step cannot disagree.
- Do not bill metered usage for the trial window when the trial activates.
- Record a quantity change as history even though it creates no proration
  invoice; do not record a no-op.
- Keep the estimate anchored to the cursor, not the period start.

**Verification (measured)**: **603 backend tests pass** with
**94.64%** coverage against the 92% gate; `ruff` and `mypy` clean
(134 source files). Migration `0030_usage_period_cursor` applies, reverts to
`0029_review_amendments`, and re-applies on the `brightloop_mig_check` scratch
database. Tests cover a frozen-clock plan change producing two non-overlapping
usage invoices at the old and new unit prices, the worker closing a
paused-forever window exactly once with a later resume not re-billing it, and a
quantity-only change (and a no-op) writing the expected history.

**Alternatives**: (a) bill only at renewal and recompute the old plan from
history - rejected: the old price and plan are not snapshotted per period, and
the new plan already replaced them; (b) add a separate usage-period table -
rejected: a cursor on the subscription is enough, stays in the existing row
lock and needs no new join; (c) bill on pause immediately - rejected: the
customer has already prepaid the period and may resume within it; closing only
an elapsed period keeps the paid window intact; (d) make the cursor non-null -
rejected: hand-built and pre-Phase-73 rows need the fallback, and the migration
already backfills every real row; (e) add a new `quantity_change` enum value -
rejected: it needs a check-constraint migration and the monthly delta already
classifies the revenue direction correctly.

---

## DECISIONS-083 - Enforce invoice document immutability in PostgreSQL with a narrow GDPR erasure opt-in (Phase 74)

**Date**: 2026-12-06

**Context**: Phase 56 froze `invoices.billing_snapshot` at issuance and made
PDF rendering read only that object, but the freeze was application-enforced.
A direct `UPDATE invoices SET billing_snapshot = ...`, a changed total or a
deleted line item could still rewrite an issued financial document, and the
docs said so. At the same time, GDPR erasure must be able to remove the
customer block from a retained invoice, so a blanket "rows never change" rule
would break a legal obligation.

**Decision**:

1. **Invoices reject DELETE and non-lifecycle updates.** A `BEFORE UPDATE OR
   DELETE` row trigger compares `to_jsonb(OLD/NEW)` with a small allow-list
   removed. The allow-list is `status`, `amount_paid_minor`, `paid_at`,
   `voided_at`, `due_date` and `updated_at` - the fields payment, refund, void
   and dunning paths legitimately write. `number`, party ids, currency, period
   bounds, all money totals, `kind`, `issued_at` and `created_at` are frozen.
2. **`billing_snapshot` is write-once.** It may move from `NULL` to a value
   after insert (issuance attaches it), but a change after it is non-null is
   allowed only when the transaction sets
   `app.invoice_snapshot_erasure = 'on'`. Only GDPR erasure sets that setting;
   it replaces the customer block with an anonymized one and leaves every
   financial field and the rest of the snapshot intact. The setting is
   transaction-local, so it cannot leak into a later edit.
3. **Line items are fully immutable.** `invoice_line_items` reject `UPDATE`
   and `DELETE`. Refunds create separate credit notes; there is no legitimate
   edit path, and deleting a line would break the evidence behind a charge.
4. **The trigger is installed by both schema paths.** `create_all` (tests)
   installs it through the existing audit listener; production installs it in
   migration `0031_invoice_immutability`, whose SQL is pinned so a later code
   edit cannot silently rewrite history.
5. **Tests that simulate forbidden states bypass explicitly.** The ledger
   test that corrupts a total and the PDF test that simulates a pre-snapshot
   invoice disable the trigger for that statement with `ALTER TABLE ... DISABLE
   TRIGGER`. The escape hatch stays in the test, not in production code.

**Why**: An append-only audit log is not enough if the audited row can be
rewritten to match. The financial document is the primary evidence; the log is
secondary. PostgreSQL is the only layer every writer passes through, including
scripts and direct SQL. A narrow allow-list keeps the real lifecycle workable
while making the document's identity non-negotiable. The erasure opt-in is
deliberately a transaction-local setting rather than a mutable row or a
service flag: it is visible in the SQL that uses it, dies with the transaction
and cannot be turned on by request data.

**Rules**:
- Never widen the allow-list for convenience; add a lifecycle field only when a
  shipped code path writes it for every invoice.
- Rewrite a frozen snapshot only inside GDPR erasure, and always leave the
  money fields untouched.
- Do not add a line-item edit or delete path; issue a credit note instead.
- Keep the `create_all` DDL and the migration SQL in sync, but never edit the
  migration's pinned copy.
- Tests that need to simulate pre-Phase-74 corruption must disable the trigger
  locally and say why.

**Verification (measured)**: **608 backend tests pass** with
**94.66%** coverage against the 92% gate; `ruff` and `mypy`
clean (135 source files). New tests cover a rejected total
update, a rejected delete, rejected line-item update/delete, successful payment
and void, GDPR erasure changing only the customer block, and the opt-in not
surviving its transaction. Migration `0031_invoice_immutability` applies,
reverts to `0030_usage_period_cursor`, and re-applies on the
`brightloop_mig_check` scratch database.

**Alternatives**: (a) keep application-only enforcement - rejected: it does
not cover scripts or direct SQL; (b) make every column immutable - rejected:
payment, refund and dunning paths must update status/paid/due fields; (c) use a
separate snapshots table with insert-only rows - rejected: the invoice row is
already the document and a second table would need its own retention and
erasure story; (d) allow snapshot rewrites unconditionally - rejected: it is
exactly the hole this phase closes; (e) store the erasure authorization in a
row or environment flag - rejected: it would outlive the transaction and be
harder to audit than a transaction-local setting.

---

## DECISIONS-084 - Enforce a declared plan feature on a shipped surface, with an explicit legacy-absence policy (Phase 75)

**Date**: 2026-12-07

**Context**: Phase 51 added plan features and a resolver, but the docs said
openly that no product surface enforced them. The resolver treats an absent
row as "not granted", which is correct for describing what a plan includes but
would cut off every existing customer whose plan predates the feature table if
used directly as an enforcement default. Phase 75 needed one real enforcement
point without breaking those customers or silently deleting their integrations.

**Decision**:

1. **One enforcement primitive.**
   `EntitlementService.enforce_limit` resolves the feature over granting
   subscriptions, returns `None` (uncapped) when no granting subscription
   declares it, returns `None` when any declared source is unlimited, and
   otherwise applies the largest limit. It raises `ConflictError` with
   `{feature_key, limit, current}` when `current + requested` exceeds it.
2. **Webhook endpoint creation is the first enforced surface.**
   `WebhookService.create_endpoint` counts every endpoint the customer owns,
   including inactive ones, and enforces the `webhooks` feature before creating
   another. Inactive rows must count or a customer could pause one endpoint and
   create another to bypass the cap.
3. **Staff actions use the customer's plan.** The target customer is resolved
   by the existing `_target_customer` path, so a staff member creating on a
   customer's behalf is checked against that customer, not the staff account.
4. **Downgrades are non-destructive.** A plan change that removes or lowers the
   feature does not delete existing endpoints. Only new creation is refused;
   the customer keeps working integrations and can delete them if they choose.
5. **Absence means uncapped at enforcement, and is stated openly.** This
   deliberately differs from the resolver's "absence means not granted". A
   stricter absence policy requires a deliberate backfill of every existing
   plan; making it a code default would be a silent breaking change. SCOPE,
   OPERATIONS and the service docstring say which surfaces are enforced and
   which are not.

**Why**: An entitlement system with no enforcement is documentation, not a
product control. At the same time, turning a descriptive resolver into a hard
gate without a migration would break customers retroactively. Picking one
surface with a narrow, count-based resource, an explicit legacy policy and a
non-destructive downgrade proves the mechanism end-to-end without pretending
the whole platform is enforced. The primitive is reusable when other surfaces
(seats, API access, usage quotas) gain their own semantics.

**Rules**:
- Enforce only where a request creates or consumes a countable resource; never
  gate reads of resources the customer already owns.
- Always count the resources that still exist, including disabled ones, unless
  the feature explicitly describes active-only limits.
- Never delete customer data on downgrade; refuse new creation instead.
- Keep the absence policy explicit per surface and update SCOPE when a new
  surface starts enforcing.
- Do not reuse the resolver's "absence = not granted" as an enforcement
  default without a data migration.

**Verification (measured)**: **615 backend tests pass** with
**94.79%** coverage against the 92% gate; `ruff` and `mypy`
clean (**135** source files). New tests cover limit 1 (first
allowed, second refused), limit 0, unlimited (`null`), absent feature
(uncapped), inactive endpoints counting, a non-destructive downgrade, and staff
acting for a customer. Existing webhook and entitlement suites pass.

**Alternatives**: (a) enforce every resolved entitlement immediately -
rejected: it would cut off existing customers and break legacy plans without a
backfill; (b) delete endpoints beyond the new limit on downgrade - rejected: it
destroys customer configuration and is surprising; (c) enforce only at the API
layer - rejected: the service is the shared path for staff and future callers;
(d) add a separate quota table - rejected: the resolved feature is already the
authority and a second copy would drift; (e) use 403 for quota exhaustion -
rejected: the conflict is a state/limit conflict, and 409 matches the existing
URL/duplicate semantics.

---

## DECISIONS-085 - Re-check eligibility at use, make financial side-effects atomic, and fail closed on production payments and webhook replay (Phase 76)

**Date**: 2026-12-08

**Context**: A Sprint 1 audit found P0 defects that were individually small but
shared a pattern: a decision was made once (at subscription creation, at
checkout, at webhook receipt) and never re-validated, or a side effect was
written in an order that let the database expose a wrong state. Examples:
deactivated/expired/capped discounts kept reducing renewals; a 100%-discounted
invoice sat `open` and entered dunning; a retry could issue a second recurring
invoice for one period; the proration snapshot froze the OLD plan; trial usage
was billed on some cancellation paths; suspension threw away open usage; the
refund cap counted lifetime refunds and blocked a fresh capture; sandbox
gateways were reachable in production; SMTP `STARTTLS` used smtplib's default
context; and webhook signatures were replayable because timestamps were not
authenticated or checked.

**Decision**:

1. **Eligibility is a condition of use, not a creation-time grant.**
   `discount_applies` re-checks `is_active`, `expires_at` and
   `times_redeemed <= max_redemptions` on every invoice; `compute_discount_minor`
   delegates to it. Cap equality is allowed because `redeemable` already
   refuses a NEW redemption at equality and an existing subscription must keep
   the pricing it was sold. Only `times_redeemed > max_redemptions` is skipped
   defensively.
2. **The redemption counter is arbitrated by the database.**
   `record_redemption` issues `UPDATE discounts SET times_redeemed =
   times_redeemed + 1 WHERE ... AND (max_redemptions IS NULL OR
   times_redeemed < max_redemptions) RETURNING times_redeemed`. A pre-read is
   not a lock; two concurrent accepts must not over-redeem.
3. **A zero-total invoice is settled at issuance.** It is written `paid`,
   `amount_paid_minor = 0` and `paid_at = now`, and both `invoice.created` and
   `invoice.paid` are emitted. The dunning ladder only targets `open`
   invoices, so a settled document is unreachable by construction.
4. **Uniqueness belongs in the schema.** A partial unique index on
   `(subscription_id, period_start, period_end)` where `kind = 'subscription'`
   backs the application's row lock and period advance. Usage/proration
   documents legitimately share the period, so the predicate is by kind.
5. **Write side effects in the order their readers expect.** A plan change
   bills the old-plan usage segment, mutates the subscription, then issues the
   proration invoice; the immutable snapshot therefore describes the plan the
   charge is for. Trial usage is free on natural end, immediate cancellation
   and scheduled cancellation, and the usage cursor is advanced so a closed
   trial window cannot be billed later. Suspension bills open usage to `now`
   **before** entering the terminal `expired` state.
6. **Refund capacity is captured money.** The cap is
   `sum(succeeded/refunded payment.amount - refunds allocated to that payment)`;
   an invoice reopens only when no `succeeded` payment remains. A lifetime
   refund sum wrongly treated a fresh capture as already refunded.
7. **Production payments fail closed.** `get_gateway` refuses `mock`/`chaos`
   when `APP_ENV=production`, and startup requires `GATEWAY_DEFAULT` to be
   `razorpay` or `stripe` with that gateway's credentials. Checkout omitting a
   gateway resolves to `GATEWAY_DEFAULT`; the UI no longer hardcodes a sandbox
   value.
8. **TLS verification is explicit.** Both `SMTP_SSL` and `STARTTLS` receive
   `ssl.create_default_context()`, which verifies the certificate chain and
   hostname. Relying on smtplib defaults is not an audit-visible policy.
9. **Webhook timestamps are authenticated and bounded.** The generic gateway
   signs `"<timestamp>.<body>"` and requires `X-Webhook-Timestamp`. Razorpay's
   HMAC covers the body only, so the route requires `X-Razorpay-Timestamp` and
   checks it against `WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS` (default 300s).
   Missing, malformed, stale and far-future timestamps are rejected. Within the
   window, idempotency still applies.

**Why**: Each defect came from trusting a stale decision or an ordering that
let a reader observe an intermediate state. Re-checking at the point of use,
letting the database arbitrate contested counters and uniqueness, and failing
closed when a production-safety precondition is missing are general rules that
fix the whole class rather than one symptom. Partial uniqueness preserves
legitimate multiple document kinds for one period; per-payment refund capacity
preserves the ledger invariant while allowing real re-payment.

**Rules**:
- Re-validate mutable eligibility (active, expiry, cap) whenever it changes a
  monetary outcome; never rewrite an already-issued immutable document.
- Use a conditional write or a database constraint for counters and
  uniqueness; a read-then-write pre-check is advisory only.
- Bill usage before a status transition that removes the subscription from
  future billing cycles.
- Derive refund room from captured payment capacity, not lifetime refund
  totals; reopen only when no captured money remains.
- Refuse sandbox gateways and incomplete real-gateway credentials in
  production at startup and at resolution.
- Authenticate and bound every webhook timestamp; keep idempotency for
  deliveries inside the window.
- Pass an explicit verified TLS context whenever the process initiates TLS.

**Verification (measured)**: **645 backend tests pass** (30 new) with
**94.90%** coverage against the 92% gate; `ruff` and `mypy` are clean (135
source files). Frontend: 42 vitest tests pass, `tsc -b`/`vite build`
succeed, and 20 Playwright e2e tests pass against a freshly migrated and
seeded database. Migration `0032_invoice_period_uniqueness` was applied, downgraded to
`0031_invoice_immutability`, and re-applied on `brightloop_mig_check`; the
partial index exists after each upgrade and is absent after the downgrade.

**Alternatives**: (a) check discounts only at subscription creation - rejected:
that is the bug; (b) sum refunds over the invoice's lifetime - rejected: it
cannot distinguish a refunded capture from a new one; (c) use a full unique
constraint on the period - rejected: usage/proration invoices would collide;
(d) reorder the plan change by issuing first and patching the snapshot -
rejected: the snapshot is immutable by design and should be written once,
correctly; (e) sign Razorpay's timestamp too - rejected: the gateway's
signature contract covers the body only, so the timestamp is checked
separately rather than inventing an incompatible signature; (f) allow a
sandbox gateway in production behind a hidden flag - rejected: the safe default
must be the only supported path; (g) keep smtplib defaults - rejected: the
verification policy would be implicit and version-dependent.

---

## DECISIONS-086 - Freeze sold configuration, enforce sell rules at creation, and keep operational money dates explicit (Phase 77)

**Date**: 2026-12-09

**Context**: Sprint 2 adds catalogue variants, sell rules, a richer quote
workflow, invoice send tracking and AR reporting. Each feature touches money
or a document that must stay truthful after the catalogue changes: a plan's
variant price can be edited, a plan can stop being sellable, a quote can expire
after the response transaction has already decided its status, and a payment's
real-world method/date are not the same as the row's creation time.

**Decision**:

1. **Sold configuration is frozen on the document.** Quotes, subscriptions and
   invoice line items copy the variant label and the signed
   `price_adjustment_minor` they were sold with. Editing or deactivating a
   variant later cannot rewrite an existing offer or bill.
2. **Sell rules are conditions of creation, not display hints.**
   `minimum_quantity`, `valid_from` and `valid_to` are enforced when a quote or
   subscription is created. `auto_close_on_end` is a terminal policy: the
   billing cycle bills open usage and moves the subscription to `expired`
   instead of renewing (`paused -> expired` was added for suspended plans).
3. **Document numbers are transactional.** `QT-` and `SUB-` numbers come from
   the same row-locked `document_counters` used by invoices; the counter row is
   created with `INSERT ... ON CONFLICT DO NOTHING` before the locked update, so
   concurrent first use cannot lose a number.
4. **A durable expired quote is committed separately.** The request middleware
   commits responses below 400 and rolls back everything else, so reading an
   expired quote and persisting that fact uses its own session/transaction.
   The middleware's all-or-nothing rule stays intact.
5. **Quantity is changed through the plan-change workflow.** `PATCH
   /subscriptions/{id}` refuses quantity changes with a 400 that names
   `POST /subscriptions/{id}/plan-change`; that path already records history,
   prorates, rebills usage and preserves the period invariants.
6. **Payment facts are explicit.** Manual payments carry a `PaymentMethod`
   enum (default `bank_transfer`) and an optional backdated `payment_date`;
   statement reconciliation writes `bank_transfer` with the statement row's
   date. The row's `created_at` remains the audit time and is never reused as
   the money date.
7. **Send tracking is a narrow lifecycle mutation.** `Invoice.sent_at` is added
   to the database immutability trigger's allow-list alongside `status`,
   `amount_paid_minor`, `paid_at`, `voided_at`, `due_date` and `updated_at`.
   Sending queues the existing outbox email and refreshes the timestamp on an
   explicit re-send; totals, lines and the snapshot remain immutable.
8. **Zero-decimal formatting is one rule.** JPY/KRW render without a fractional
   part through `core.money.minor_unit_exponent`; the invoice PDF delegates to
   the same helper instead of carrying a second currency table.
9. **AR reporting is derived, not estimated.** The snapshot window/currency
   filters, ageing buckets and overdue CSV all read committed invoices and
   payments; currencies are grouped, never summed across codes, and the window
   actually applied is echoed in the response.
10. **A revised plan keeps the sold variant, and the quote line is the billing
    source.** A same-product plan change carries the subscription's frozen
    variant label and adjustment and prices the prorated change with it; a
    cross-product change clears the variant because it cannot belong to the new
    product. Quote creation applies the selected template's
    `default_validity_days` when the request omits a window, and accepting a
    multi-line quote builds the subscription from the plan's own quote line
    (quantity, unit amount, variant, tax), never the header snapshot. A plan
    PATCH clears a boundary with explicit `clear_valid_from`/`clear_valid_to`
    flags, so a previously closed availability window can be reopened.
11. **Margin reporting uses the current cost price without rewriting history.**
    `GET /admin/analytics/margins` reports gross margin per product and currency
    on the recurring subscription book (`active`/`past_due`, matching MRR).
    Revenue and cost (`Product.cost_price_minor` times subscribed quantity) are
    normalized to a monthly basis with the same interval rules, grouped by
    currency, and exclude tax and metered usage. The report reads the current
    catalogue cost; issued invoice amounts and line items stay frozen.

**Why**: The catalogue must be editable without making history lie, and the
quote/subscription lifecycle must not be a second, weaker path around the
invoice rules. Keeping the quote-expiry write separate is the smallest change
that preserves the middleware's transaction contract. Explicit payment
method/date and send tracking make operations auditable without widening the
set of mutable financial fields.

**Rules**:
- Copy any sold price delta, label or term onto the document; never join back to
  a mutable catalogue row to explain an issued amount.
- Enforce availability rules at the write boundary; treat auto-close as a
  terminal billing policy, not a UI flag.
- Allocate document numbers inside the business transaction with the locked
  counter.
- Do not bypass the request transaction for ordinary writes; a durable fact
  that must survive a non-2xx response gets its own explicit transaction.
- Route quantity changes through plan change so history and proration are
  recorded.
- Keep the real-world money date separate from the row creation time.
- Price a same-product plan change with the preserved variant adjustment;
  never bill it at the bare catalogue price.
- Build a subscription from the accepted quote's plan line, not the header
  values, when the quote has line items.
- Extend the invoice immutability allow-list only for genuine lifecycle fields,
  and mirror the change in both the migration and `core/invoice_immutability.py`.
- Centralize zero-decimal currency behaviour in `core/money.py`.
- Report margin from the recurring book and the current cost price; never mutate
  an issued invoice to reflect a cost change.

**Verification (measured)**: **687 backend tests pass** at **94.76%** coverage
against the 92% gate; `ruff` and `mypy` are clean (136 files). Frontend: **59
vitest tests pass** across 9 files, `tsc --noEmit` is clean, and the Playwright
suite is **20/20** green. Migrations `0033`-`0036` upgrade to head, downgrade to
`0032` and re-upgrade to `0036` cleanly.

**Alternatives**: (a) keep variant pricing as a live catalogue join - rejected:
an issued invoice would change when a variant is edited; (b) allow quantity
PATCH and duplicate the plan-change logic - rejected: two paths drift and one
loses history; (c) persist quote expiry inside the rolled-back request -
rejected: the status would disappear with the 4xx response; (d) use
`created_at` as the payment date - rejected: backdated transfers and statement
imports need the bank's date; (e) allow arbitrary invoice updates for send
tracking - rejected: it weakens the immutability guarantee; (f) format
zero-decimal currencies in the PDF only - rejected: the API and UI would
disagree.

## DECISIONS-087 - A variant's stock is an append-only ledger; seats are reservations (Phase 78)

**Context**: Sprint 2 shipped variants as a price/presentation delta and
recorded the limitation explicitly: a variant was not an inventory or seat
dimension. Operators selling finite editions, licences or seats needed a
catalogue-level capacity without turning the billing system into an ERP.

**Decision**:
1. **Inventory is opt-in per variant.** `ProductVariant` gains
   `seats_per_unit` (default 1), `track_inventory` (default false) and
   `stock_on_hand` (default 0). An untracked variant behaves exactly as in
   Sprint 2: unlimited, price/presentation only.
2. **The balance changes only through the ledger.** `stock_movements` records
   `delta`, `stock_after`, `reason` (`initial`/`restock`/`correction`/
   `write_off`), note and actor. A PostgreSQL trigger rejects `UPDATE`,
   `DELETE` and `TRUNCATE`; the API only inserts. The trigger lives in
   `core/stock_ledger.py` for `create_all` tests and is pinned in migration
   `0037`, mirroring the invoice-immutability pattern.
3. **Live subscriptions are reservations, not movements.** Availability is
   `stock_on_hand - sum(subscriptions.seats_total)` over
   `trialing/active/past_due/paused`. Cancelling or expiring releases seats
   immediately; pausing keeps them because resume is possible. Never writing a
   release movement keeps the ledger about physical stock, not customer churn.
4. **Seats are frozen on the sold document.** Quotes, quote lines,
   subscriptions and invoice lines store `seats_per_unit` and `seats_total`.
   The subscription's frozen value governs its reservation; later catalogue
   edits cannot resize it. Invoice snapshots bump to `schema_version` 2 and
   carry the same evidence.
5. **Capacity is checked at write boundaries under a row lock.** Direct
   subscription creation, quote acceptance and plan changes lock the variant
   row, compute current reservations (excluding the subscription being
   changed) and reject a target demand larger than availability with a 409.
   Quote creation only snapshots; acceptance is the binding check.
6. **Stock cannot be adjusted below reservations.** A negative movement that
   would leave `stock_on_hand < reserved` is rejected, and enabling tracking
   refuses when existing live subscriptions already exceed current stock.
   This prevents a silent oversell through either path.
7. **ERP scope stays out.** Purchasing, suppliers, warehouses, transfers,
   valuation and multi-location stock remain out of scope; this is a
   variant-level seat/stock reservation ledger.

**Rules**:
- Append stock movements; never update a balance or a ledger row directly.
- Derive reservations from live subscriptions; never model a cancellation as a
  stock movement.
- Copy seats per unit and total onto every sold document and invoice snapshot.
- Lock the variant before checking capacity, and exclude the subscription being
  changed when computing its target demand.
- Keep the migration trigger copy pinned; edit `core/stock_ledger.py` and the
  migration together only when deliberately changing history semantics.

**Verification (measured)**: **696 backend tests pass** at **94.79%** coverage
against the 92% gate; `ruff check app tests alembic` and `mypy app` are clean
(137 files). Frontend: **60 vitest tests pass** across 9 files and `tsc -b` is
clean; the Playwright suite passes **20/20** against a freshly migrated and
seeded `brightloop_e2e` database. Migration `0037_variant_inventory` upgrades from `0036`, downgrades back
to `0036` (dropping the ledger, trigger and seat columns), and re-upgrades
cleanly on a fresh database.

**Alternatives**: (a) treat every subscription as a stock movement - rejected:
cancellation would rewrite physical-stock history and make the ledger
unreconcilable; (b) store only `available_seats` - rejected: no evidence for
how the balance changed; (c) check stock without a row lock - rejected:
concurrent subscriptions could both pass a stale availability check; (d) let
stock adjustments ignore reservations - rejected: it enables silent oversell;
(e) re-read the variant on plan change - rejected: a catalogue edit would resize
an existing reservation; (f) build a full stock/warehouse module - rejected:
out of scope for a billing platform.

## DECISIONS-088 - Revenue recovery, SaaS analytics, credit notes and scale hardening without breaking the money invariants (Sprint 3)

**Context**: Sprint 3 turns Brightloop from a correct billing ledger into a
market-leading revenue platform: saved tokenized methods and auto-debit,
active dunning recovery, executive MRR/cohort analytics, self-serve retention,
credit-note documents, straight-line revenue recognition, and production
hardening proven at 10,000 subscriptions. Every Sprint 1 and Sprint 2 invariant
(integer minor-unit money, row locking, immutable issued invoices, append-only
ledgers, idempotent gateway calls) had to remain intact.

**Decision**:
1. **Tokenized methods only.** `payment_methods` stores gateway tokens and
   display metadata (`brand`, `last4`, `exp_month`, `exp_year`). The service
   rejects PAN-like tokens (12-19 digits) and raw card fields are never
   accepted; the API never serializes `gateway_method_id`. The existing
   manual-payment enum was renamed `PaymentMethodKind`.
2. **Gateway contract extended.** `PaymentGateway.charge_saved_method` and
   `PaymentGateway.refund_payment` are implemented by Mock, Chaos, Stripe and
   Razorpay with idempotency keys. Recurring issuance auto-charges a default
   saved method with `inv_charge:{invoice_id}:{attempt}` (attempt 1); dunning
   retries use attempts starting at 2 so keys never collide, retry soft
   declines (`insufficient_funds`) and stop on hard / do-not-retry declines
   (`stolen_card`, `do_not_honor`, ...), including a historical decline on the
   same invoice. A charge failure never rolls back invoice issuance.
3. **Refunds return gateway money.** `record_refund` calls `refund_payment`
   for every gateway-captured allocation with `refund:{credit_note_number}` as
   the idempotency key and stores `gateway_refund_id`; manual payments remain
   ledger-only.
4. **Credit notes extend `Refund`.** One credit note per FIFO allocation
   carries `subtotal_minor`, `tax_minor` (proportionally reversed by a
   cumulative integer formula so split refunds reverse exactly the tax
   charged), an immutable `billing_snapshot`, immutable `credit_note_lines`
   and `gateway_refund_id`. PostgreSQL triggers reject `UPDATE`/`DELETE` on
   `refunds` and `credit_note_lines`. `CN-000001.pdf` is rendered
   deterministically from the frozen snapshot; pre-Sprint-3 refunds without a
   snapshot return a conflict rather than an invented document.
5. **Straight-line revenue recognition.** Paying a prepaid multi-month or
   annual invoice creates calendar-month `RevenueScheduleEntry` rows using
   cumulative integer allocation (`total * elapsed // total_seconds`) so the
   schedule sums exactly to the invoice total. The schedule is created once
   (idempotent), built from the invoice's frozen period, and deleted when a
   full refund reopens the invoice. Report deferred balance is
   `max(total_contract - SUM(recognized where period_start <= now), 0)` per
   invoice.
6. **Analytics are derived from committed rows only.** MRR movement is New
   (live created in window) + Expansion/Contraction (plan-change
   `mrr_delta_minor`) - Churned (canceled/expired in window), with starting
   MRR backed out so `ending = starting + new + expansion - contraction -
   churned` holds in every currency. NRR and churn are basis points of
   starting MRR; ARR = ending MRR x 12. Annual MRR uses exact half-up integer
   division `(amount + 6) // 12`, replacing the lossy 833-bp approximation.
   Cohorts are by sign-up month with logo and revenue retention by month
   offset (capped at M0..M11).
7. **Retention before cancellation.** `POST /subscriptions/{id}/cancellation`
   always records `CancellationFeedback`; accepting the save action pauses
   (`retention_save_action=pause_one_month`, default) or applies a reusable
   `SAVE-{subscription.number}` percent discount
   (`retention_discount`, `retention_discount_percent` default 20). Declining
   schedules cancellation at period end. `subscription.retention_applied` is
   a webhook event.
8. **Hardening and scale.** Audit triggers cover `users` (only `id`, `role`,
   `is_active`) and `webhook_endpoints` (secret replaced by an md5
   fingerprint). Five failed logins lock the account for 15 minutes (`429`)
   using the rate-limiter store. Unsafe cookie-authenticated requests with a
   cross-site `Origin`/`Referer` are rejected (`403 csrf_origin_rejected`);
   absent origin headers stay allowed for non-browser clients. `forecast_service`
   aggregates in SQL. Invoices, payments and subscriptions accept an additive
   `cursor` and return `X-Next-Cursor` while keeping `limit`/`offset`. The
   10k scale seed targets a separate disposable database and the benchmark
   exits non-zero when any p95 reaches 2,000 ms.

**Alternatives**: (a) store card data or CVV - rejected: PCI-DSS violation;
(b) reuse the same idempotency key for issuance and dunning - rejected: a
legitimate retry would be swallowed as a duplicate of attempt 1; (c) a
parallel credit-note header table - rejected: `Refund` is already the money
movement and the credit note is its immutable document; (d) round each
recognition month independently - rejected: minor units would be invented or
lost; (e) persist the final schedule row's deferred as the report balance -
rejected: it is always zero; (f) one-click cancel - rejected: loses the
retention signal and save opportunity; (g) universal CSRF tokens - rejected:
the API is cookie-authenticated with an origin allow-list, and origin checks
protect state-changing requests without breaking non-browser clients;
(h) reuse `app.scripts.seed` for 10k subscriptions - rejected: it creates
~166k invoices and is not a clean SLA fixture.

**Verification (measured)**: **730 backend tests pass** at **94.73% coverage**
against the 92% gate (10,260 statements, 541 missed); `ruff check app tests
alembic` and `mypy app` are clean (151 files). Frontend: **64 vitest tests pass**
across 10 files, `tsc --noEmit` is clean and `vite build` succeeds. Migrations
`0038`–`0041` upgrade `0036 → 0041` cleanly, downgrade to
`0037_variant_inventory` and re-upgrade cleanly. On the disposable
`brightloop_scale` database (10,000 subscriptions, 20,000 invoices), the
scale benchmark passes the p95 < 2,000 ms SLA: dashboard p50 12.14 ms / p95
14.06 ms, invoice list p50 5.73 ms / p95 7.17 ms, AR aging p50 6.19 ms / p95
7.08 ms.

**Honest gaps**: adapters are tested against `httpx.MockTransport` only, not a
live Stripe/Razorpay sandbox certification; attaching a method takes a
client-produced gateway token rather than hosting the gateway's card widget;
partial refunds reduce invoice balances and issue credit notes but do not
prospectively re-amortize the revenue recognition schedule (only a full refund
deletes it); the benchmark is a local single-node service-layer measurement,
not a network load test.

---

## DECISIONS-089 - Serve a review-gated, versioned churn model as advisory only, with prediction logging confined to the daily job (Sprint 4)

**Context**: Phases 69-72 built the time-split churn evaluation, immutable
runs, admin reviews and amendments, and drift-aware alerts, but the model was
never persisted or served (`served` was always false). The rule score remains
the product's primary signal and the evaluation only permits `promote` on a
sufficient run that beat the rule out of sample.

**Decision**:
1. **Two tables (migration `0042_churn_model_lifecycle`).**
   `churn_model_artifacts` stores immutable versioned model payloads
   (`version` unique, `run_id` unique, `algorithm`, `features`, `artifact`,
   `metrics`, `active`, creator/activator, timestamps) with a partial unique
   index permitting at most one `active = true` row; the table joins
   `AUDITED_TABLES` through the standard row-change trigger.
   `churn_prediction_logs` stores one row per `(customer, snapshot_date,
   model)` (unique constraint `uq_churn_prediction_customer_day_model`) with
   `rule_score`, `probability` and the feature vector.
2. **Activation is admin-only and cannot bypass the review gate.**
   `ChurnModelService.activate(run_id, actor=admin)` requires the run to be
   sufficient and `promotion_recommended`, requires the *effective* review
   decision to be `promote` (the latest amendment wins, matching the review
   UI), refuses a second artifact for the same run, and requires the run's
   `model_details` to carry an expected-length scaler (`means`, `stds`),
   `weights` and `bias`. Version format is
   `churn-logreg-{UTC as_of date}-{run id first 8}`. Activating deactivates
   the previous active artifact in the same transaction, sets `run.served =
   true`, and increments `bl_churn_model_activations_total`. The artifact is
   plain JSON scalars with pure-Python inference - no pickle/joblib.
3. **Rule stays primary; the model is advisory.** When an artifact is
   active, scoring attaches `model: {version, probability}` (and the feature
   vector used) to the rule score; it never changes the rule score, tier,
   suggested action, invoices, dunning or access. Deactivation returns
   scoring to rule-only and keeps the artifact in history.
4. **Predictions are logged only by the daily snapshot job.** The snapshot
   path writes prediction rows with `ON CONFLICT DO NOTHING` on the
   customer/day/model unique constraint; GET endpoints remain side-effect
   free, so reads cannot inflate the drift sample.
5. **Monitoring reads committed rows.** The drift report compares logged
   probabilities/features against the artifact's training reference:
   PSI >= 0.10 warns and >= 0.25 is drift; a feature mean shift >= 1.0
   standard deviation is drift; minimum 10 predictions to report drift and 20
   matured outcomes to report calibration (Brier).
6. **CLI uses the same gate.** `python -m app.scripts.churn_model train
   [--persist] | status | activate <run-id> --reviewer-email ... |
   deactivate --reviewer-email ...`; `train` never activates, and the
   reviewer must be an admin user. New API routes: `POST
   /admin/churn-risk/evaluation/runs/{id}/activate`, `GET
   /admin/churn-risk/model`, `GET /admin/churn-risk/models`, `POST
   /admin/churn-risk/model/deactivate`.

**Alternatives**: (a) auto-activate on `promote` - rejected: statistical
review and deployment approval are separate decisions; (b) replace the rule
score with the model - rejected: no production telemetry or retention-lift
evidence, and a regression would silently change tiers; (c) pickle/joblib
artifact - rejected: unsafe deserialization and library-version fragility;
(d) log predictions on each read - rejected: writes on GET and biased drift
samples; (e) mutable artifact rows - rejected: the audit trail must show
exactly which weights were served.

**Honest gaps**: no admin-panel UI for the lifecycle (API/CLI only); no
scheduled automatic retraining loop; no one-click rollback to a previous
artifact (deactivate, then re-activate an older run's artifact - one artifact
per run); no production telemetry and no evidence that acting on the model
improves retention; the model uses the same rule/usage features available to
the evaluation, not raw invoice/payment or engagement features.

---

## DECISIONS-090 - Make dunning recovery causal with a persisted holdout arm, and re-amortize revenue schedules after partial refunds (Sprint 4)

**Context**: the Phase 65 recovery report was observational (no control
group), so it could show a signal but never lift. Sprint 3 partial refunds
reduced invoice balances and issued credit notes but left the straight-line
revenue recognition schedule untouched (only a full refund deleted it), which
overstated deferred revenue after a partial refund.

**Decision**:
1. **Randomized dunning holdout (migration `0044_dunning_holdout_arm`).**
   `DUNNING_HOLDOUT_PERCENT` (default 10, allowed 0-50, 0 disables; tests run
   with 0) assigns an invoice to the no-dunning control arm when
   `int(sha256("dunning-holdout:{invoice_id}")[:4] big-endian) % 100 <
   percent`. The arm is persisted on `invoices.dunning_holdout` the first
   time the ladder sees the invoice, so later percentage changes never
   re-shuffle history; the invoice immutability trigger's allow-list is
   widened for that column only in the same migration. Control invoices
   receive no retry, reminder, final notice or suspension. The split is per
   invoice, not per customer.
2. **Causal recovery report.** The recovery report gains a `holdout` block
   with treated and control arms, recovery rates, absolute lift
   (treated - control), relative lift, and a two-sided Fisher exact p-value
   (pooled normal approximation above 5,000 invoices). Invoices the ladder has
   never seen use the hash-derived arm and are labelled as such; historical
   pre-holdout invoices have no persisted arm, so the report states that the
   split is not causal there. The comparison measures the ladder's effect on
   cash recovery, not retention: control invoices are not suspended.
3. **Partial-refund re-amortization (migration
   `0043_revenue_adjustments`).** Every refund allocation calls
   `RevenueRecognitionService.adjust_for_refund` inside the refund
   transaction. One immutable `revenue_schedule_adjustments` row per refund
   records amount, total/recognized/deferred before and after, and any
   contra-revenue reduction; the refund id makes it idempotent; the table has
   the audit trigger and the counter `bl_revenue_schedule_adjustments_total`.
   The new contract total is `max(old_total - refund_amount, 0)`; elapsed
   months keep their recognized amounts; future months are re-amortized by
   calendar duration with cumulative integer allocation so the schedule sums
   exactly to the new total; if the refund exceeds the unrecognized balance
   the future months go to zero and the excess reduces recognized revenue
   from the most recent elapsed month backwards. CHECK constraints keep every
   figure non-negative. Full refunds still delete the schedule when the
   invoice reopens.

**Alternatives**: (a) per-customer holdout - rejected: two invoices of one
customer could land in different arms and power is lower; (b) compute the
holdout arm on the fly - rejected: changing the percentage would rewrite
history; (c) rebuild the recognition schedule from scratch after a refund -
rejected: rewrites recognized history and destroys the audit trail;
(d) leave partial refunds as a known overstatement - rejected: reported
deferred revenue would be wrong; (e) hold control invoices indefinitely
without telling the operator - rejected: the default is explicit and
configurable and the report prints the percentage in force.

**Honest gaps**: the holdout withholds collection from real invoices by
design and therefore has a real cash cost; it starts empty on deployments
with existing overdue invoices; per-invoice assignment can split one
customer's invoices across arms; control invoices are not suspended, so the
measurement is cash recovery, not retention; the forecast backtest of the
dunning input still reads the observational recovery rate, not the holdout
lift.

---

## DECISIONS-091 - Parse CAMT.053 and OFX statements by content with exact minor-unit conversion (Sprint 4)

**Context**: reconciliation imported only the documented CSV contract
(`date, description, amount_minor, currency`), so real bank exports in ISO
20022 camt.053 XML or OFX could not be uploaded.

**Decision**: `app/services/statement_parsers.py` translates CAMT.053 and OFX
into the same row tuple the CSV parser produces (`line_number, occurred_on,
description, amount_minor, currency`) before matching, duplicate detection
and payment recording run unchanged in `ReconciliationService`. Format is
detected from content, not filename: OFX when the head starts `OFXHEADER:`,
matches `<?OFX`, starts `<OFX ` or contains `<OFX`; otherwise leading `<` is
camt.053 XML; everything else uses the CSV parser. Rules for XML/OFX: only
booked credits become rows (debits and pending entries are skipped, not
turned into negative or fake rows); amounts are parsed as `Decimal` and
converted exactly with the currency's ISO 4217 exponent (default 2; explicit
0-decimal and 3-decimal sets such as JPY and KWD); more decimal places than
the exponent allows is a validation error, never rounded; a statement with
no eligible credits is a validation error; XML DTD/entity declarations are
rejected before parsing and only the standard library parser is used, with
elements matched by local name across camt.053 versions; OFX uses a tolerant
token tokenizer for both SGML (unclosed leaves) and XML 2.x, with `CURDEF`
for currency, `TRNAMT` sign for credit/debit, `DTPOSTED` (falling back to
`DTUSER`) for the date, and `NAME`/`MEMO` for the description. CAMT
description combines `Ustrd` remittance text and `AddtlNtryInf`, falling back
to end-to-end/transaction ids. `line_number` for XML/OFX is the 1-based
ordinal of the eligible row. `ValidationError` remains HTTP 400. The admin
upload UI accepts `.csv`, `.xml`, `.ofx` and `.qfx`.

**Alternatives**: (a) MT940 - not built, still out of scope; (b) round
sub-minor-unit precision - rejected: reconciliation must never invent or drop
a minor unit; (c) separate endpoints per format - rejected: the upload
contract stays one endpoint; (d) allow DTDs - rejected: entity-expansion
risk for no benefit; (e) trust filenames - rejected: bank exports are
frequently renamed.

**Honest gaps**: no MT940, no bank API integration, no automatic FX (each
statement line must carry a currency the platform knows); only booked
credits are imported by design; description concatenation is heuristic and
ambiguous rows still require manual review, as with CSV.

---

## DECISIONS-092 - Reject cookie-authenticated state changes with no origin evidence and move login lockout into PostgreSQL (Sprint 4)

**Context**: Sprint 3 CSRF middleware rejected a cross-site `Origin` /
`Referer` on unsafe cookie-authenticated requests but allowed requests that
carried neither header. Account lockout used the rate-limiter store, which is
per-process without Redis and lost on restart.

**Decision**:
1. **Strict CSRF.** In `CsrfMiddleware`, a cookie-authenticated unsafe request
   with neither `Origin` nor `Referer` is now rejected `403
   csrf_origin_rejected` (logged with `reason=missing_origin`), as is a
   mismatched origin (`reason=origin_mismatch`). Allowed origins remain the
   configured `CORS_ORIGINS` plus the request's own scheme/host. Safe methods
   and requests without a session cookie (bearer-token / webhook routes) are
   unaffected. The test fixture sends `Origin: http://testserver` and the
   Playwright stack sets `CORS_ORIGINS=http://localhost:5174`.
2. **DB-backed lockout (migration `0045_login_lockouts`).** One
   `login_lockouts` row per normalized email stores `failed_attempts`,
   `window_started_at`, `locked_until` and `last_failed_at`. Five failures in
   the window (`LOGIN_LOCKOUT_ATTEMPTS`) set `locked_until = now +
   LOGIN_LOCKOUT_SECONDS` (900 s default); a successful login deletes the
   row; lock and clear changes are captured by the standard audit trigger.
   The lockout update commits in its own short session before the failed
   login response, so a request rollback cannot lose the counter. Exceeding
   the lock returns `429` with `Retry-After`.

**Alternatives**: (a) CSRF tokens - rejected as in Sprint 3, but the
missing-origin allowance was too weak and is removed; (b) keep the
rate-limiter store - rejected: lockout must survive restarts and be shared
across workers without requiring Redis; (c) per-IP-only lockout - rejected:
does not protect a targeted account across IPs (the rate limiter still
throttles per IP + email); (d) in-memory lockout - rejected: lost on restart.

**Honest gaps**: per-email lockout can be abused to deny a known account for
the lockout window (mitigated only by the per-IP rate limiter and the
operator-tunable window); non-browser API clients that use cookies must now
send `Origin`; lockout state is not automatically purged (rows are removed on
successful login, and stale rows are inert once the window has passed); no
TOTP/SSO/SCIM.

---

## DECISIONS-093 - Gate the Stripe Elements attach flow on both keys, fail closed on a non-publishable key, and ship a read-only PSP harness (Sprint 4)

**Context**: Sprint 3 saved payment methods were attached only by pasting a
gateway-produced token; the public report flagged the missing hosted card
widget and the absence of live PSP sandbox certification.

**Decision**:
1. **Config and fail-closed guard.** New non-secret setting
   `STRIPE_PUBLISHABLE_KEY`. `get_settings()` raises `RuntimeError` at
   startup if the value is non-empty and does not start with `pk_`, so a
   secret key (`sk_...`) or placeholder cannot be shipped to browsers.
2. **`GET /api/v1/payment-methods/config`** (signed-in users only) returns
   `{stripe_elements_enabled, stripe_publishable_key, token_attach_enabled:
   true}`. Elements is enabled - and the publishable key exposed - only when
   both `STRIPE_PUBLISHABLE_KEY` and `STRIPE_SECRET_KEY` are configured;
   otherwise the key is `null` and the portal keeps token paste. The secret
   key never appears in the response.
3. **Portal Elements form.** `frontend/src/lib/stripe.ts` lazily injects
   `https://js.stripe.com/v3` once (shared in-flight promise, script removed
   on error, already-present `window.Stripe` reused) only when the config
   enables Elements. `CustomerPaymentMethods.tsx` mounts Stripe's Card
   Element into a host `<div>`, calls
   `stripe.createPaymentMethod({type: "card", card})`, and posts only
   `{gateway: "stripe", gateway_method_id: pm_..., brand, last4, exp_month,
   exp_year, make_default}` to `POST /api/v1/payment-methods`. The app never
   renders card-number or CVV inputs itself; the token-paste form stays
   available, including as a fallback when Stripe.js fails to initialize.
4. **Read-only sandbox harness.** `infra/psp/verify_sandbox.py` reads the six
   gateway env vars (process env overrides `--env-file`), checks key-prefix
   mode agreement, refuses live keys unless `--allow-live`, and performs one
   read-only GET per configured gateway (Stripe `GET /v1/balance`, requiring
   `object: "balance"` and `livemode` matching the key mode; Razorpay `GET
   /v1/payments?count=1`, requiring `entity: "collection"`). It never prints
   secrets and never creates charges, orders, links, refunds or webhooks.
   Exit codes: 0 all PASS, 1 any FAIL, 2 nothing failed but something SKIPped
   (keys absent). `docs/PSP_CERTIFICATION.md` is the runbook with a
   12-item evidence checklist and an explicit out-of-scope list.
5. **CI** runs `py_compile` on the harness and validates the alertmanager
   webhook template alongside the existing infra checks.

**Alternatives**: (a) build the publishable key into the frontend bundle -
rejected: cannot be toggled by deployment configuration; (b) always load
Stripe.js - rejected: a third-party request in deployments that use token
paste or another gateway; (c) accept a secret key in the publishable slot -
rejected: fails closed at startup; (d) have the harness create test charges
to "certify" - rejected: not read-only and not safe by default.

**Honest gaps**: live sandbox certification has not run - without provider
keys the harness prints `SKIP` and exits 2, and that is not a pass; Stripe
Elements is Stripe-only (Razorpay still attaches by token paste); the
Elements form is unit/component tested with a mocked Stripe.js, not exercised
in a real browser against real Stripe.js; PCI-DSS scope, KYC and provider
onboarding remain the operator's responsibility.

---

## DECISIONS-094 - Receive Alertmanager notifications through an authenticated, deduplicated webhook stored in PostgreSQL (Sprint 4)

**Context**: Phase 57 made alert delivery real via email when
`ALERT_EMAIL_TO` + `ALERT_SMTP_SMARTHOST` were set, and Phase 60 added a
no-op `Watchdog` receiver, but there was no webhook receiver and stored
notifications were not queryable.

**Decision**:
1. **Receiver `POST /api/v1/alerts/webhook`** (migration
   `0046_alert_events`). No session cookie and no CSRF origin requirement: it
   authenticates with `Authorization: Bearer <ALERT_WEBHOOK_TOKEN>` using a
   constant-time compare. If the token is unset the endpoint answers `503
   service_unavailable` (`reason: alert_webhook_disabled`) rather than
   accepting unauthenticated alerts; a missing or wrong token answers `401`.
2. **Storage and dedup.** The Alertmanager v4 payload's alerts are stored in
   `alert_events` (receiver, `status` firing/resolved, alertname, severity,
   fingerprint, `starts_at`, `ends_at`, `group_key`, `labels`,
   `annotations`, `generator_url`, identity `seq`, `received_at`). A unique
   constraint on `(fingerprint, status, starts_at)` with `ON CONFLICT DO
   NOTHING` makes repeated notifications of the same alert idempotent while a
   firing and a later resolved notification are separate rows sharing the
   fingerprint. Missing fingerprints are derived as the first 16 hex chars of
   sha256 over sorted labels; Go's zero `endsAt` (year <= 1) is stored as
   `NULL`. The endpoint answers `202` with `{received, ingested,
   duplicates}` and increments
   `bl_alert_webhooks_total{result=ingested|partial|duplicate|rejected}`.
   `alert_events` is deliberately not in `AUDITED_TABLES` (operational
   notifications, not money/state).
3. **Read side.** `GET /api/v1/admin/alerts` (staff/admin) returns
   newest-first rows ordered by `(received_at desc, seq desc)` with
   `status`/`alertname` filters and `limit`/`offset` pagination, plus
   `total`.
4. **Alertmanager routing.** `infra/monitoring/alertmanager-webhook.tmpl.yml`
   and `alertmanager-entrypoint.sh` render a template selecting the webhook
   receiver when `ALERT_WEBHOOK_URL` + `ALERT_WEBHOOK_TOKEN` are set, email
   when `ALERT_EMAIL_TO` + `ALERT_SMTP_SMARTHOST` are set, otherwise the
   existing no-op receiver; half-configured pairs fall through. `Watchdog` is
   routed to its own no-op receiver in every config. Compose dev/prod passes
   the new variables.
5. **Validation measured.** `amtool check-config` reports SUCCESS on the
   rendered webhook template; the offline test suite covers
   auth/disabled/401, firing + dedup, resolved rows, derived fingerprints,
   partial batches, malformed payloads and admin filters. A live drill on
   2026-12-21 ran `prom/alertmanager:latest` with the rendered template
   against a local backend: a synthetic firing alert posted 19:03:09 UTC was
   delivered after the 30 s `group_wait`, accepted `202` at 19:03:44, and
   stored as a `firing` row; the resolved notification arrived on the 5 min
   `group_interval` (received 19:08:44, `ends_at` 19:08:14, same fingerprint)
   and was stored as a `resolved` row; both were readable via
   `GET /api/v1/admin/alerts`. This was one Alertmanager container plus a
   local backend, not the full compose monitoring profile with Prometheus
   alert rules.

**Alternatives**: (a) email-only - kept as fallback, but mailboxes are not
queryable; (b) HMAC signature - rejected: Alertmanager's webhook config has
no native signing, so a shared bearer token over TLS or a private network is
the provided mechanism; (c) keep notifications in Prometheus only -
rejected: no history of who fired/resolved when; (d) audit `alert_events` -
rejected: alerts are operational telemetry, not financial/state changes.

**Honest gaps**: the receiver stores notifications and does not page; there
is no PagerDuty/Slack fan-out; the live drill did not run the full monitoring
compose profile with Prometheus rules; the webhook template sets
`require_tls: false` for the local/staging target and a production
deployment should terminate TLS in front of the backend (or keep the channel
private); `alert_events` has no retention/pruning job yet.

**Follow-up (Sprint 4.1)**: DECISIONS-095 adds the model-lifecycle admin UI,
one-click rollback and retention pruning for `alert_events`/`login_lockouts`;
DECISIONS-096 adds optional durable outbound paging behind
`ALERT_PAGING_WEBHOOK_URL`.

---

## DECISIONS-095 - Admin model-lifecycle UI, review-gated rollback and retention for operational telemetry (Sprint 4.1)

**Context**: Sprint 4 shipped the review-gated churn-model lifecycle and the
alert log, but the model lifecycle was API/CLI-only, rolling back meant a
manual deactivate plus re-activate, and `alert_events`/`login_lockouts` grew
without bound.

**Decision**:
1. **Admin model-lifecycle page `/admin/churn-model`** (admin only):
   serving model summary, drift/PSI/calibration indicators, version history,
   activate/deactivate controls and one-click rollback. All actions call the
   existing review-gated API; the page never bypasses the gate.
2. **Rollback endpoint** `POST /api/v1/admin/churn-risk/models/{artifact_id}/activate`
   (`ChurnModelService.reactivate`): the target artifact's source run must
   still be sufficient, still have `promotion_recommended` and carry an
   effective `promote` review (latest amendment wins). In one transaction the
   current active artifact is deactivated (flushed before the new activation
   so the partial unique index never sees two active rows), the target is
   marked active with `activated_at`/`activated_by_id` and `run.served = true`;
   the audit trigger records both changes and
   `bl_churn_model_reactivations_total` is incremented. CLI parity:
   `python -m app.scripts.churn_model rollback <artifact-id> --reviewer-email ...`.
3. **Alert-log UI `/admin/alerts`** (staff/admin): filters by status and
   alertname, offset paging, firing/resolved/severity badges, labels and
   annotations details, and an "Outbound paging" indicator derived from
   `GET /api/v1/admin/alerts`'s `paging_enabled` flag (the URL and secret are
   never exposed).
4. **Retention pruning** in the worker:
   `RETENTION_ALERT_EVENTS_DAYS` and `RETENTION_LOGIN_LOCKOUTS_DAYS`
   (default 30 each). Old alert events are deleted except those that still
   have a pending/sending paging delivery; old lockouts are deleted except
   active or recent locks (`locked_until`/`last_failed_at` within the
   window). Financial records are untouched.

**Alternatives**: (a) let rollback activate any historical artifact -
rejected: an amended `hold`/`reject` or a run that no longer meets the gate
must block serving; (b) separate rollback table - rejected: the existing
activation audit and partial unique index already express the state; (c)
delete old alert events unconditionally - rejected: it would strand pending
paging deliveries; (d) client-computed paging state - rejected: the API now
returns `paging_enabled` without leaking infrastructure URLs.

**Honest gaps**: no scheduled automatic retraining; no production telemetry
or retention-lift evidence; the admin UI is component-tested and covered by a
Playwright smoke test, not exercised against live production data.

---

## DECISIONS-096 - Optional durable outbound alert paging webhook (Sprint 4.1)

**Context**: Sprint 4 stored Alertmanager notifications and exposed them in
the admin log, but nothing notified a human out-of-band. A real pager
integration (PagerDuty/Slack) needs credentials/configuration the operator
owns; an outage of any paging endpoint must never lose the alert record.

**Decision**:
1. **Opt-in configuration**: `ALERT_PAGING_WEBHOOK_URL` enables paging;
   empty means log-only (the Sprint 4 default). Optional
   `ALERT_PAGING_WEBHOOK_SECRET` adds an HMAC-SHA256
   `X-Brightloop-Signature: t=<unix>,v1=<hex>` header over
   `"<timestamp>.<body>"`, matching the customer webhook format.
2. **Transactional outbox (migration `0047_alert_paging`)**: when a new
   alert row is inserted, `AlertService.ingest` enqueues one
   `alert_paging_deliveries` row (`unique alert_event_id`, `pending`,
   snapshot `target_url`) in the same transaction. Deduplicated repeats are
   not enqueued. Ingestion commits independently of delivery.
3. **Worker delivery**: `deliver_due_alert_pages` claims due rows with
   `FOR UPDATE SKIP LOCKED`, validates the target URL against the existing
   SSRF guard, POSTs the alert JSON with delivery/alert IDs, and commits per
   delivery. Non-2xx/network failures retry with exponential backoff
   (base 60 s, cap 6 h, 8 attempts) before `dead`; stale `sending` claims are
   reclaimed after 10 min. Counters:
   `bl_alert_paging_deliveries_total{result=claimed|succeeded|retried|dead}`.
   Terminal rows are purged after `RETENTION_WEBHOOK_DAYS`.
4. **Read status**: `GET /api/v1/admin/alerts` returns `paging_enabled`
   without exposing the URL/secret.
5. **Compose**: backend and worker receive the two paging variables from
   `infra/.env`.

**Alternatives**: (a) send paging inline in the webhook request - rejected:
slow/failing pager would block or reject Alertmanager delivery; (b) vendor
SDK (PagerDuty/Slack) - rejected for the base repo: needs provider-specific
secrets and adds an integration to certify; a generic signed webhook can be
adapted by the operator's automation; (c) reuse customer `webhook_endpoints`
- rejected: customer endpoints are scoped to customer events and never carry
infrastructure alerts.

**Honest gaps**: paging is mock-transport tested (signed delivery, retry,
dead-letter, retention), but no live delivery to a real pager or
dead-man's-switch is certified; dead rows are visible only via logs/counters
and DB (no admin dead-letter UI); the generic webhook is not PagerDuty/Slack
certification; SSRF guard still applies to the configured URL.

---

## DECISIONS-097 - Production env parity and a fail-closed deploy preflight (Phase 81)

**Context**: `infra/docker-compose.prod.yml` could not start under the
Phase 76 production guard: it had no `GATEWAY_DEFAULT`, so
`get_settings()` refused to boot with `APP_ENV=production`. The worker also
lacked gateway credentials, `STRIPE_PUBLISHABLE_KEY` was not passed to the
backend, `WEBHOOK_SECRET_ENCRYPTION_KEY` was absent (the worker could not
decrypt outbound-webhook secrets written by the backend), and the optional
`ALERT_PAGING_*` variables were missing. There was no automated preflight or
scripted deploy, and the edge only redirected HTTP to HTTPS, so an ACME
HTTP-01 webroot challenge could not be served before a CA certificate was
installed.

**Decision**:
1. **Explicit runtime parity in `docker-compose.prod.yml`**: pass
   `GATEWAY_DEFAULT` and `WEBHOOK_SECRET_ENCRYPTION_KEY` as required
   `${VAR:?}` values to backend and worker; pass gateway credentials
   (`STRIPE_*`, `RAZORPAY_*`) and optional `ALERT_PAGING_*` to both; pass
   `STRIPE_PUBLISHABLE_KEY` to the backend. Update `prod.env.example` so the
   template documents every required value and still fails preflight until
   placeholders are replaced.
2. **Read-only preflight** (`infra/deploy/prod_preflight.py`): standard
   library plus optional `openssl`/`docker`. Fails on missing/placeholder/
   weak/duplicate secrets, unsupported gateway or mismatched key mode
   (Stripe secret/publishable/webhook; Razorpay id/secret/webhook), non-HTTPS
   or disagreeing public origin/reset URL, local/example SMTP, incomplete
   encrypted S3 settings when a bucket is set, invalid/placeholder paging URL
   (or paging secret without URL), missing/mismatched scrape-token file, and
   certificate expiry within 14 days/self-signed/SAN mismatch/key mismatch.
   Live gateway keys produce a warning; an unset bucket or no alert
   destination warns. `--write-runtime-files` creates gitignored runtime
   directories and writes `infra/monitoring/scrape-token` (0600).
   `--allow-bootstrap-certs` is the only way to accept a missing/self-signed
   cert, for the first TLS boot. `docker compose config` is run as the last
   check. Exit 0 = no FAIL, 1 = FAIL, 2 = unreadable env/bad usage.
3. **Scripted deploy** (`infra/deploy/deploy.sh`): runs preflight with
   runtime-file generation, optionally generates a dev self-signed pair only
   when `--bootstrap-certs` is used and no cert exists, starts compose with
   the `monitoring` and `backups` profiles, and waits for local edge health.
   `infra/deploy/install-cert.sh` verifies the cert/key pair and atomically
   installs it with 0600 key permissions, reloading the edge only when
   running; it is intended as certbot's `--deploy-hook`.
4. **ACME webroot**: nginx's port-80 server serves
   `/.well-known/acme-challenge/` from `/etc/nginx/certs/acme` and redirects
   all other HTTP requests to HTTPS. `gen-dev-certs.sh` creates the `acme`
   directory.
5. **Manual steps stay explicit**: `docs/PUBLIC_DEPLOYMENT.md` separates
   scripted checks from user-supplied accounts/resources (VPS, DNS, Stripe
   test keys/webhook, SMTP, S3 bucket/passphrase, generated secrets, certbot
   issuance) and lists honest limitations. Repo docs no longer describe
   gateway/SMTP as optional or publish a demo admin password for production.

**Alternatives**: (a) leave `GATEWAY_DEFAULT` optional and let production
fall back to `mock` - rejected: Phase 76 deliberately refuses sandbox
gateways in production; (b) generate secrets automatically on the host -
rejected: backups/restarts must not silently rotate keys or lose the ability
to decrypt stored webhook secrets, and the operator must own the backup
passphrase; (c) DNS-01-only certificates - rejected for the base runbook
because it adds a DNS-provider plugin; HTTP-01 webroot works with any domain
and the existing nginx edge; (d) install certbot automatically in
`deploy.sh` - rejected: package installation/root changes belong to the
operator, not a deploy wrapper; (e) fail preflight on live keys - rejected:
a real operator may intentionally deploy live keys after certification; a
warning is visible without blocking a legitimate live rollout.

**Honest gaps**: no live public deployment or certbot run was executed as
part of this change; the preflight and scripts are tested locally/offline
and in CI (`sh -n`, `py_compile`, `nginx -t` in Docker) only. Preflight is a
deployment guard, not a security scanner or PSP certification. Production
remains a single-host Compose stack: no HA, no zero-downtime deploys, and
logical dumps + off-site encrypted copies rather than WAL/PITR. Live Stripe
test-card/webhook, real SMTP delivery, real encrypted S3 restore and
alert/paging delivery must be verified on the deployed host. Local
`infra/.env` files created before this change need the new required keys
before running the production compose file.
