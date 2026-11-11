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

## DECISIONS-002 - Python 3.12 via uv-managed interpreter (local host runs 3.14)

**Decision**: Pin `requires-python = ">=3.12,<3.13"` and let uv install/use a
managed CPython 3.12; Docker images use `python:3.12-slim`.

**Alternatives**: develop on the host's Python 3.14.

**Reason**: The brief specifies 3.12; pinning avoids accidental 3.14-only
behaviour and matches the production container exactly. uv guarantees the
correct interpreter locally (`uv sync` fetches 3.12 automatically).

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
