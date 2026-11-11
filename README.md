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

Full one-command demo (`docker compose up` with seeded data) lands in Phase 11.
