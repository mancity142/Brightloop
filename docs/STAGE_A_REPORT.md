# Stage A report - Brightloop Billing

**Date**: 2026-11-13 · **Status**: Stage A complete (Phases 0-11)

Stage A built the working product: a subscription management and recurring
billing platform (FastAPI + PostgreSQL + React) with automated invoicing,
payments, quotes, dunning, dashboards and a customer portal - running as a
one-command container stack, covered by automated tests at every layer.

## What was delivered, phase by phase

| Phase | Deliverable | Key decision |
|---|---|---|
| 0 | Repo scaffold, CI-style gates (ruff, mypy, pytest), docs skeleton | Money = integer minor units + ISO 4217, never floats (DEC-001) |
| 1 | Layered backend skeleton: routers -> services -> repositories; config, structured logging, error envelope | DEC-002 (layering), DEC-003 (error contract) |
| 2 | Migrations + auth: Argon2id, JWT httpOnly cookie, server-side RBAC | Cookie (not localStorage) session (DEC-004) |
| 3 | Catalog: products, variants, plans, prices, tax rates, currencies | Price versioning (DEC-005) |
| 4 | Subscriptions + billing engine: quotes, discount rules, subscription lifecycle state machine | DEC-006 (state machine) |
| 5 | Invoicing: GST-aware line items, pro-rating, due dates, dunning states | Rounding half-up per line (DEC-001/006) |
| 6 | Payments: manual records, mock gateway checkout, HMAC-signed webhooks, idempotent application, past-due recovery | Webhook signature contract (DEC-009) |
| 7 | React frontend: admin portal + customer portal + mock checkout flow | Session cookie same-origin via dev proxy (DEC-011) |
| 8 | Finance dashboards & analytics (MRR, revenue, receivables) | Server-side aggregates only; no invented numbers |
| 9 | Performance: 100k-row deterministic seed, composite/partial indexes, SQL-aggregate analytics, measured benchmark | Measured medians only (DEC-020) |
| 10 | Playwright E2E (9 tests) + request-scoped transaction middleware | DEC-021 (commit before response), DEC-022 (E2E on dev DB) |
| 11 | Container deploy: Redis-backed rate limiter, billing worker, one-command demo | DEC-023 (fail-open limiter), DEC-024 (stack shape) |

## Measured quality gates (at Stage A close, 2026-11-13)

- Backend: **140/140 tests** (includes 7 Redis-limiter tests), ruff clean,
  mypy clean (61 source files).
- Frontend: vitest **12/12**, `tsc -b && vite build` clean.
- E2E: Playwright **9/9** against the real stack (Chromium -> Vite ->
  FastAPI -> PostgreSQL), covering register/login/session, admin catalog
  and portal workflows, and the full checkout -> signed-webhook -> invoice
  paid flow.
- Benchmark (Phase 9, measured medians on ~93.6k seeded rows, see
  `docs/PROGRESS.md` Phase 9 entry): customer invoice list 7.0 ms,
  customer-filtered invoices 2.2 ms, analytics snapshot 7.1 ms, overdue
  scan 2.7 ms, renewal scan 1.2 ms, payments-per-invoice 1.1 ms,
  invoices-per-subscription 1.2 ms.

## Architecture at a glance

- **Backend**: Python 3.12 (uv), FastAPI, SQLAlchemy 2.x sync, Alembic,
  Pydantic v2, structlog JSON logs with request IDs, PostgreSQL 16.
  Strict layering: `api/` routers (HTTP + RBAC) -> `services/` (domain
  logic, transactions) -> `repositories/` (queries). Money is integer
  minor units with ISO 4217 currency codes end to end.
- **Background**: `app/worker.py` (APScheduler) runs the billing cycle
  every minute in the container stack: trial activation, renewal
  invoices, past-due marking, dunning; also triggerable via
  `POST /api/v1/admin/billing/run`.
- **Frontend**: React 18 + TypeScript + Vite, React Router; customer and
  staff surfaces; session cookie is httpOnly and same-origin via the dev
  proxy.
- **Infra**: `infra/docker-compose.yml` - Postgres, Mailpit (SMTP),
  Redis, backend (multi-stage non-root image: migrations -> seed
  `--if-empty` -> uvicorn), worker, frontend. One command starts
  everything: `docker compose up -d --build` from `infra/`.

## Honest state and limitations

- The mock gateway is a stand-in for a real PSP; the Razorpay/Stripe
  adapters exist behind the gateway interface but are not wired to live
  APIs (no keys, no network calls). Webhook handling is production-shaped
  (HMAC verification, idempotency, replay-safe).
- Rate limiting is fail-open during a Redis outage (DECISIONS-023) -
  availability chosen over strictness; revisit if abuse becomes a
  concrete threat.
- The frontend demo runs the Vite dev server; a static production build
  behind a web server/CDN is Stage B work.
- Email flows (password reset, invoice notifications) use Mailpit in dev;
  no real SMTP provider is configured.
- ML churn baseline (Phase 9) is a pipeline proof on simulator data -
  accuracy 0.502 / F1 0.282 - and is deliberately not wired into the
  product.
- E2E and dev share one seeded database; rows accumulate by design
  (unique-per-run data prevents collisions).

## Where to look

- Progress log: `docs/PROGRESS.md` (dated entries per phase)
- Decisions: `docs/DECISIONS.md` (DECISIONS-001..024)
- Architecture: `docs/ARCHITECTURE.md`, data model: `docs/ER_DIAGRAM.md`
- E2E how-to: `docs/E2E.md` · Demo how-to: README "One-command demo"
