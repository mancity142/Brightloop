# Stage B report - Brightloop Billing

**Date**: 2026-11-15 · **Status**: Stage B complete (Phases 12-19)

Stage B turned the Stage A product into something shippable: real
frontend serving, a real payment gateway integration, refunds,
bank-statement reconciliation, observability, CI/CD, the promised
architecture documentation, and a security hardening pass. Stage A
phases 0-11 remain the base; this report covers only 12-19.

## What was delivered, phase by phase

| Phase | Deliverable | Key decision |
|---|---|---|
| 12 | Production frontend: nginx static build serving the SPA with same-origin `/api` proxy, replacing the Vite dev server in the container stack | DEC-026 |
| 13 | Razorpay Payment Links adapter (Key-ID/Secret basic auth, live checkout URL), per-gateway webhook auth (mock HMAC header vs Razorpay signed envelope), SMTP TLS/auth completion with Mailpit-backed E2E verification | DEC-027 |
| 14 | Refunds: staff-recorded refund records + credit notes (CN numbering), FIFO allocation across payments, invoice reopen on full refund, refunds in analytics | DEC-028 |
| 15 | Bank-statement reconciliation: no-guess CSV import (content-hash idempotency), deterministic matching (exact amount+reference, then date-window single candidates), unresolved/leave-unmatched flow, admin page | DEC-029 |
| 16 | Observability: in-process Prometheus metrics (counters/histograms with route templates) behind staff RBAC, `/health` + `/ready`, ops runbook with real alert-threshold guidance | DEC-030 |
| 17 | CI/CD: GitHub Actions backend job (ruff, mypy, pytest vs Postgres service) + new frontend job (vitest, build); promised docs delivered - `ARCHITECTURE.md`, `ER_DIAGRAM.md` (16 tables, verified against models) | docs-only phase |
| 18 | Security hardening review + fixes: register rate limit (5/IP/hour), trusted proxy headers so rate limits work behind the nginx tier, dependency audits (OSV + npm) with react-router-dom upgraded to 7.18.5 | DEC-031 |
| 19 | `SCOPE_AND_LIMITATIONS.md` (explicit non-goals and accepted limitations) + this report | docs-only phase |

## Measured quality gates (at Stage B close, 2026-11-15)

- Backend: **180/180 tests** with the dev database up, ruff clean, mypy
  clean (66 source files).
- Frontend: vitest **12/12**, `tsc -b && vite build` clean.
- E2E: Playwright **11/11** against the real stack (Chromium -> Vite ->
  FastAPI -> PostgreSQL) - now covering refunds (partial then full) in
  addition to the Stage A flows.
- Dependency audit: OSV.dev batch query over 43 locked backend packages
  - no known vulnerabilities; `npm audit --omit=dev` - 0 vulnerabilities
  after the react-router upgrade (2 moderate advisories fixed).
- Live observability check (Phase 16): metrics endpoint returns 200 with
  prefix-included templates when authenticated as staff, 401 otherwise;
  `/ready` 200 in the container stack.

## What "done" means here (and what it does not)

Every feature above is exercised by automated tests and, where
applicable, the E2E suite - the refund, reconciliation, and webhook
flows run against real containers, not mocks. At the same time, the
platform intentionally stops short of production operation: no real
gateway credentials were exercised, refunds do not move money, the demo
stack runs development secrets, and the limitations in
`docs/SCOPE_AND_LIMITATIONS.md` are commitments to honesty, not a
roadmap of invisible work. Anyone picking this repository up should
read that document first.

## Where the repo stands

- 21 phases complete (0-19, including two docs-only phases), each with
  its own commit and dated PROGRESS entry; all decisions in
  `docs/DECISIONS.md` (001-031).
- Gates green at close: pytest 180/180, ruff, mypy, vitest 12/12,
  production build, Playwright 11/11.
- Not yet done: pushing to a remote (blocked on a repository URL);
  CI has never run on GitHub for the same reason.
