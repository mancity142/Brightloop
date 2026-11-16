# Stage C report (phases 20–24 + 25 close-out)

Stage C closed the five highest-priority gaps left open at the end of Stage
B (`docs/SCOPE_AND_LIMITATIONS.md`, Phase 19). Everything below is measured
from runs on this host (2026-11-15); nothing is projected or simulated.

## What shipped

| Phase | Deliverable | Commit | Key measured result |
|---|---|---|---|
| 20 | Server-side session revocation | `7507f2e` | Logout replay → **401**; password reset kills all pre-reset sessions; store outage fails open |
| 21 | Real Stripe adapter | `083a223` | Payment Links created with byte-exact form payloads (MockTransport); `Stripe-Signature` HMAC verified incl. 300s replay window; full checkout→webhook→paid integration test |
| 22 | Scheduled backups + restore | `6c3a5db` | Restore drill **executed**: 7.3 MB dump, sha256 OK, row counts matched exactly (users 2084, invoices 29434, payments 22967) |
| 23 | Prometheus + Grafana | `9461e59` | Live: `up{job="brightloop-backend"}` = **1**; Grafana health/datasource/dashboard all **200** |
| 24 | Hardened production deploy | `2f3f5e3` | TLS edge only ingress; direct backend/db ports **refused**; cookie `Secure+HttpOnly`; spoofed-XFF rate-limit ignored (6th register → **429**) |
| 25 | Close-out (this report + full gate re-run) | — | See gates below |

Plus a latent bug found and fixed during Phase 24 (DECISIONS-037): the demo
compose had silently launched uvicorn **without** the proxy-header flags
since Phase 18 (YAML folded-scalar trap), so DECISIONS-031's header-trust
fix had never actually taken effect in the compose stack. Both compose files
were flattened and verified via `docker compose config`.

## Final gate re-run (Phase 25, this host, 2026-11-15)

| Gate | Result |
|---|---|
| pytest (backend, real Postgres) | **219 passed / 0 failed / 0 skipped** |
| ruff | clean |
| mypy | clean (68 source files) |
| vitest (frontend unit) | **12 / 12 passed** |
| `tsc && vite build` | clean |
| Playwright E2E (real stack, DECISIONS-025 ports) | **11 / 11 passed** (33.5s) |

Test count trajectory: 180 (end of Stage B) → 190 → 211 → 215 → **219**.

## Honest accounting: what Stage C did NOT close

These remain open and are tracked in `docs/SCOPE_AND_LIMITATIONS.md`:

1. **CI has never been observed green.** The repo is private and the build
   host has no GitHub credentials; all gates above are local runs. The
   human with repo access must check the Actions tab (fresh runs were
   triggered by the Stage C pushes).
2. **No live gateway keys were ever exercised** (Razorpay or Stripe). Every
   adapter is pinned by MockTransport byte-level tests and real-HMAC
   integration tests, but no real money moved. Needs accounts with test keys.
3. **No alerting**: metrics and dashboards exist, but no alert rules or
   routing (email/Slack/PagerDuty) ship with the stack.
4. **No dunning ladder**: a failed renewal marks the invoice `past_due`, but
   there is no automated retry/notification recovery sequence.
5. **GDPR/DPDP tooling**: no export/erasure endpoints, no retention job.
6. **Off-site backups**: dumps live on the same Docker host; the runbook
   documents a manual copy-out, nothing automated.
7. **Secrets are files on the host** (`infra/.env`), not a secrets manager.
8. **E2E follow-up**: no case asserting the rate limiter sees the real
   client IP *through the demo proxy* (the DECISIONS-037 gap; verified
   manually on the prod stack instead).

## Verification-in-depth summary (what was actually proven, per layer)

- **Unit**: 219 backend tests incl. revocation-store behavior with a broken
  Redis client (fail-open), Stripe signature accept/tamper/stale/malformed,
  scrape-token auth (accepted/wrong/customer-cookie/unset).
- **Integration**: full Stripe + Razorpay checkout→signed-webhook→paid flows
  against the real app + Postgres; replay idempotency; refunded-payment
  terminality.
- **Live stack**: E2E 11/11 through a real browser; Prometheus scraping with
  the bearer token; Grafana provisioning; restore drill with row-count
  equality; prod smoke checklist (TLS, port refusal, cookie flags, XFF).
