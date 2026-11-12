# Brightloop ML scaffolding (Phase 9)

**Status: experimental scaffolding. Nothing here is wired into the product;
the API never calls these scripts and no user-facing feature depends on
them.**

## What exists

| File | Purpose |
| --- | --- |
| `export_features.py` | Connects to the billing database, exports one row per subscription of behavioral features (tenure, invoice history, payment behavior) to `data/features.csv`. |
| `train_churn.py` | Trains a logistic-regression churn baseline on that CSV, prints *measured* metrics (accuracy, precision/recall for the churn class, ROC AUC), writes `data/metrics.json`. |

## Churn label definition

A subscription is labeled **churned = 1** when its status is `canceled` or
`expired`; every other status (`active`, `past_due`, `paused`, `trialing`) is
`0`. This is a *proxy* label: paused customers may return, and `expired`
simply means the plan term ended. Treat the numbers accordingly.

## Honesty rules

- Metrics in `data/metrics.json` come from real runs against real (seeded)
  data - never invent or round up numbers.
- The seed dataset is synthetic (see `backend/app/scripts/seed.py`), so the
  metrics describe the *simulator*, not production customers.
- No model output is served to users or used for billing decisions.

## Usage

```bash
# 1. Seed the dev database first (from backend/):
cd ../backend && uv run python -m app.scripts.seed --rows 100000

# 2. Export features and train (from ml/):
uv run export_features.py
uv run train_churn.py
```

`DATABASE_URL` may override the default
`postgresql://brightloop:brightloop@localhost:5432/brightloop`.
