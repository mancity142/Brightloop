# Brightloop Billing

Subscription management and recurring-billing platform for **Brightloop Software**:
quote-to-cash in one place - products & variants, plans, quotations, subscriptions,
automated recurring invoicing (GST-aware, India compliance), discounts, payments,
gateway webhooks, dunning, bank-statement reconciliation, finance dashboards and a
customer portal.

> Status: **Stage E complete (phases 32-36)**, plus application/ledger depth (Phase 56),
> delivery/backups/E2E-in-CI (Phase 57), Sprint 1 correctness hardening (Phase 76),
> Sprint 2 core specification completion and margin reporting (Phase 77),
> variant inventory/seat reservations (Phase 78), Sprint 3 market-leader
> upgrades (Phase 79), Sprint 4 ML lifecycle, financial/security hardening
> and PSP readiness (Phase 80), and Sprint 4.1 model UI, rollback,
> telemetry retention and optional alert paging (Phase 80.1), and public
> deployment readiness with production preflight, ACME webroot and Stripe
> test-mode runbook (Phase 81). See
> `docs/PROGRESS.md`, `docs/SPRINT3_REPORT.md`, `docs/SPRINT4_REPORT.md` and
> `docs/STAGE_E_REPORT.md`.

- Architecture: `docs/ARCHITECTURE.md`
- Data model: `docs/ER_DIAGRAM.md`
- Decisions log: `docs/DECISIONS.md`
- Operations runbook: `docs/OPERATIONS.md`
- Public deployment runbook: `docs/PUBLIC_DEPLOYMENT.md`
- Scope & limitations: `docs/SCOPE_AND_LIMITATIONS.md` (updated through Sprint 4.1)
- PSP certification runbook & harness: `docs/PSP_CERTIFICATION.md`,
  `infra/psp/verify_sandbox.py`

## Quick start (dev)

```bash
cd infra && docker compose up -d db mailpit
cd ../backend
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
# API + OpenAPI docs: http://localhost:8000/api/docs
```

```bash
cd ../frontend
npm install
npm run dev
# UI: http://localhost:5173 (proxies /api to the backend)
```

### Bulk seed & benchmark (Phase 9)

```bash
# from backend/: ~94k deterministic demo rows (~10 min; --wipe replaces data)
uv run python -m app.scripts.seed --rows 100000 --wipe
# measured timings for the hot queries on the seeded volume
uv run python -m app.scripts.benchmark --runs 7
```

### ML experiments (offline spike, not a feature)

```bash
# from experiments/ml/: export features from the seeded DB, train a churn baseline
uv sync
uv run export_features.py
uv run train_churn.py
```

`experiments/ml/` is a Phase 9 research spike kept deliberately outside the
API, worker, UI, CI and Dependabot. On the synthetic seed the baseline scored
ROC AUC 0.55 and churn-class precision 0.188, so nothing here may influence
invoices, pricing, dunning or access. The production churn model path is the
separate, review-gated Sprint 4 lifecycle in the backend: an admin can
activate only an immutable artifact built from a sufficient evaluation run
with an effective `promote` review, and even then the rule score stays
primary while the model probability is advisory (`model_details`). No live
provider keys or production telemetry have exercised it yet.

See `experiments/ml/README.md` for scope and honesty notes.

### Sprint 4 operations

- **Churn model lifecycle (admin UI / API / CLI):**
  `/admin/churn-model` shows the serving model, drift indicators and version
  history with activate/deactivate and review-gated one-click rollback.
  CLI: `python -m app.scripts.churn_model train --persist`, `status`,
  `activate <run-id> --reviewer-email ...`,
  `rollback <artifact-id> --reviewer-email ...`,
  `deactivate --reviewer-email ...` (the CLI enforces the same admin +
  effective `promote` review gate as the API; a prior artifact can only be
  re-served while its source run still passes the gate).
- **PSP sandbox harness (read-only):**
  `python infra/psp/verify_sandbox.py --gateway all --env-file infra/.env`
  (exit 0 all PASS, 1 any FAIL, 2 no FAIL but SKIP; without provider keys it
  prints SKIP; see `docs/PSP_CERTIFICATION.md`).
- **Local HTTP load test:**
  `python infra/loadtest/loadtest.py --base-url http://127.0.0.1:8011 --email ... --password ...`
  (single-node measurement tool, not a capacity SLA).
- **Alert webhook receiver and log UI:** `POST /api/v1/alerts/webhook` with
  `Authorization: Bearer $ALERT_WEBHOOK_TOKEN`; stored alerts are readable by
  staff at `GET /api/v1/admin/alerts` or in the `/admin/alerts` UI (filters,
  paging, metadata, paging status). The worker prunes old `alert_events` and
  `login_lockouts` (`RETENTION_ALERT_EVENTS_DAYS` /
  `RETENTION_LOGIN_LOCKOUTS_DAYS`, default 30, preserving undelivered paging
  and active/recent locks).
- **Optional durable alert paging:** set `ALERT_PAGING_WEBHOOK_URL` (and
  optional `ALERT_PAGING_WEBHOOK_SECRET` for HMAC signing) on backend and
  worker. Each newly ingested alert enqueues one delivery in the ingest
  transaction; the worker retries with backoff. Unset keeps the log log-only.
  No live pager provider is certified; see `docs/OPERATIONS.md`.

## One-command demo (Phase 11)

Starts the full stack in containers - Postgres, Mailpit, Redis, backend
(migrations + seed + API), billing worker, frontend:

```bash
cd infra && docker compose up -d --build
# UI:        http://localhost:5173
# API docs:  http://localhost:8000/api/docs
# Mail UI:   http://localhost:8025
```

First run seeds ~94k demo rows (~10 min, honest); every later start skips
the seed (`--if-empty`) and is fast. Demo accounts come from the seed
(`seed-admin@example.com` / `Str0ng!Pass`). The backend and worker share
the rate limiter state through Redis (DECISIONS-023); on the host without
Redis the per-process in-memory limiter is used.

Stop with `docker compose down` (add `-v` to also drop the database
volume and force a reseed next time).

### Production stack / public deployment

The hardened stack (`infra/docker-compose.prod.yml`) is standalone - do not
overlay it on the demo stack. For a public single-host deployment with TLS,
Stripe test-mode keys, real SMTP, encrypted off-site backups, monitoring and
preflight checks, follow `docs/PUBLIC_DEPLOYMENT.md`:

```bash
cp infra/prod.env.example infra/.env   # fill required values, never commit
sh infra/deploy/deploy.sh --bootstrap-certs
```

Preview-only localhost runs and the full smoke checklist remain documented in
`docs/DEPLOYMENT.md`.
