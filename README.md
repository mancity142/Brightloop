# Brightloop Billing

Subscription management and recurring-billing platform for **Brightloop Software**:
quote-to-cash in one place - products & variants, plans, quotations, subscriptions,
automated recurring invoicing (GST-aware, India compliance), discounts, payments,
gateway webhooks, dunning, bank-statement reconciliation, finance dashboards and a
customer portal.

> Status: **Stage A in progress** (Phase 0 done). See `docs/PROGRESS.md`.

- Architecture: `docs/ARCHITECTURE.md`
- Data model: `docs/ER_DIAGRAM.md`
- Decisions log: `docs/DECISIONS.md`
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

Full one-command demo (`docker compose up` with seeded data) lands in Phase 11.
