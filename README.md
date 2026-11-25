# Brightloop Billing

Subscription management and recurring-billing platform for **Brightloop Software**:
quote-to-cash in one place - products & variants, plans, quotations, subscriptions,
automated recurring invoicing (GST-aware, India compliance), discounts, payments,
gateway webhooks, dunning, bank-statement reconciliation, finance dashboards and a
customer portal.

> Status: **Stage E complete (phases 32-36)**, plus application/ledger depth (Phase 56) and delivery/backups/E2E-in-CI (Phase 57). See `docs/PROGRESS.md` and `docs/STAGE_E_REPORT.md`.

- Architecture: `docs/ARCHITECTURE.md`
- Data model: `docs/ER_DIAGRAM.md`
- Decisions log: `docs/DECISIONS.md`
- Operations runbook: `docs/OPERATIONS.md`
- Scope & limitations: `docs/SCOPE_AND_LIMITATIONS.md` (end of Stage B)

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

### ML scaffolding (experimental)

```bash
# from ml/: export features from the seeded DB, train a churn baseline
uv sync
uv run export_features.py
uv run train_churn.py
```

See `ml/README.md` for scope and honesty notes.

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

### Production frontend (Phase 12)

The demo serves the UI with the Vite dev server for parity with the
developer workflow. A production build (static bundle behind nginx, with
the same-origin `/api` proxy) is available via an override file:

```bash
cd infra
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
# UI: http://localhost:8080
```
