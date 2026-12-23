# E2E testing (Playwright)

The end-to-end suite lives in `frontend/e2e/` and drives the real stack:
Chromium against its own Vite dev server, which proxies `/api` to its own
FastAPI backend, which talks to the seeded PostgreSQL dev database. No
mocks.

The suite runs on **dedicated ports** - frontend `5174`, backend `8010`
(DECISIONS-025) - so it never reuses a developer's dev servers
(`5173`/`8000`) or the container demo stack (which enforces real rate
limits). You can run E2E while `npm run dev` or the demo stack is up.

The Playwright config also gives the dedicated backend
`CORS_ORIGINS=http://localhost:5174`, so the CSRF origin check accepts
cookie-authenticated unsafe requests from the E2E frontend origin (and only
that origin; the default dev allow-list stays on `http://localhost:5173`).
Since Sprint 4 a cookie-authenticated unsafe request with neither `Origin`
nor `Referer` is rejected, so direct API calls made through Playwright's
`request` fixture (which is not a browser fetch) send
`Origin: http://localhost:5174` explicitly via `API_ORIGIN_HEADERS` in
`e2e/helpers.ts`.

## Prerequisites

- PostgreSQL and Mailpit containers running:
  `docker compose -f infra/docker-compose.yml up -d db mailpit` (from the
  repo root). The dev database must be seeded (Phase 9):
  `uv run python -m app.scripts.seed` from `backend/`.
- Playwright browsers installed once: `npx playwright install chromium`
  (from `frontend/`).
- Nothing else on host port `1025`: the E2E backend's `SMTP_HOST`/`SMTP_PORT`
  must reach the mail container above. Invoice emails are drained
  synchronously after commit, so an unrelated slow SMTP server squatting on
  `1025` (observed with another project's Mailpit) can stretch a UI action
  past the 10 s Playwright expect timeout. Start the mail container or point
  `SMTP_PORT` at a free Mailpit port.

## Running

From `frontend/`:

```bash
npm run e2e            # whole suite (sequential, 1 worker)
npx playwright test billing.spec.ts -g "customer pays"   # one test
npx playwright test --headed   # watch it run
npx playwright show-trace test-results/.../trace.zip     # debug a failure
```

The config (`playwright.config.ts`) starts both servers itself
(`reuseExistingServer: true`, so an already-running dev server is reused)
and raises the login/register/forgot/reset rate limits for the backend
process only (`LOGIN_RATE_LIMIT=50` etc.) because several specs log in as
the same seed accounts within the limiter's window. Real limits are unchanged
outside E2E.
The rate-limit spec (`e2e/rate-limit.spec.ts`, Stage E Phase 33) is written
to be limit-agnostic: it exhausts a bucket with a unique email until the
429 appears, so it passes under either the E2E or the real limits.

## Running in CI (Phase 57)

The same suite runs on every push and pull request as the `e2e` job in
`.github/workflows/ci.yml`:

- a `postgres:16-alpine` service creates a **dedicated** `brightloop_e2e`
  database (never the test or dev database);
- `uv run alembic upgrade head`, then a small deterministic seed
  (`uv run python -m app.scripts.seed --rows 3000 --yes`);
- Chromium installed with `npx playwright install --with-deps chromium`;
- `npm run e2e` (the config starts the backend and Vite servers itself on
  the dedicated ports);
- on failure, `frontend/test-results/` and `frontend/playwright-report/`
  (trace + screenshots) are uploaded as the `playwright-artifacts`
  artifact for 7 days.

`retries: 1` applies only when `CI` is set. A red E2E job is never
ignored or marked flaky to go green; fix the spec or the product.

## Accounts and data expectations

- Admin: `seed-admin@example.com` / `Str0ng!Pass` (created by the seed;
  override with `E2E_ADMIN_EMAIL` if your seed differs).
- Customer accounts are registered per run
  (`e2e-billing-<random>@example.com`), so reruns never collide on unique
  columns. Some specs also log in as `seed-cust-000001@example.com`.
- The suite runs against the **dev database** and leaves rows behind
  (invoices, payments, customers). That is intentional: it is the same
  environment `npm run dev` uses, and cleanup jobs are not part of the
  product. In CI it runs against the throwaway `brightloop_e2e` database
  instead, so nothing persists between runs. Invoices created by local
  E2E runs start after `INV-029xxx`.
- A long-lived local database seeded before Phase 56 can hold
  `canceled` subscriptions with a null `canceled_at`. Backfill them once
  so the restore drill's ledger check stays strict:
  `UPDATE subscriptions SET canceled_at = created_at WHERE status = 'canceled' AND canceled_at IS NULL;`
- The mock gateway webhook in `helpers.ts` signs `"<timestamp>.<body>"` for
  `POST /webhooks/mock` with the dev webhook secret
  (`dev-only-webhook-secret-0123456789abcdef`, see
  `backend/.env.example`) and sends `X-Webhook-Timestamp`, exactly like a real
  gateway integration would (Phase 76's replay window).

## Suites

- `auth.spec.ts` — register, login, logout, wrong-password, session cookie.
- `admin-portal.spec.ts` — admin login, finance dashboard/product margins,
  product/plan/price management, customers, quotes, proration and
  reconciliation.
- `billing.spec.ts` - subscription → invoice → mock checkout → signed
  webhook → invoice paid; staff manual payment recording.
- `admin-ops.spec.ts` (Sprint 4.1) - admin reads a synthetic Alertmanager
  notification in the `/admin/alerts` UI (filters, summary, source) and
  opens the `/admin/churn-model` lifecycle page (rule-only initial state,
  version history). The E2E backend sets
  `ALERT_WEBHOOK_TOKEN=e2e-alert-webhook-token` and an empty
  `ALERT_PAGING_WEBHOOK_URL`; no real Alertmanager or pager provider runs.

## Notes / gotchas (Windows dev box)

- Redirect test output to a file (`npm run e2e > e2e-run.log 2>&1`);
  uvicorn access logs in the console make failures hard to read.
- Playwright starts the backend via `uv run`; when the `uv` parent is
  killed forcibly the uvicorn grandchild can be orphaned — check
  `Get-Process python,uv,uvicorn` and kill strays before rerunning, or the
  next run may reuse a stale server (`reuseExistingServer`).
- `netstat -ano` may show `:8000 LISTENING` entries owned by PID 0; these
  are inert kernel artifacts of killed processes, not hidden servers.
