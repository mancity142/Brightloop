# Brightloop ML experiments (Phase 9 spike)

**Status: deliberately frozen research spike. Not a product feature, not part
of the deployed service, and not on the billing path.**

> Relocated from `ml/` to `experiments/ml/` so the repository layout cannot be
> mistaken for a shipped capability. Behaviour is unchanged: nothing here is
> imported by `backend/`, `frontend/` or `infra/`, and the API never calls these
> scripts.

## Why this is isolated on purpose

1. **The baseline is not usable.** Measured on the synthetic Phase 9 seed
   (2,000 subscriptions / 344 churned): accuracy **0.502**, churn-class
   precision **0.188**, recall **0.570**, F1 **0.282**, ROC AUC **0.5526**.
   That is indistinguishable from chance, and precision 0.188 means roughly
   four out of five flagged customers would be false positives. Metrics come
   from `data/metrics.json` (gitignored) and describe the *simulator*, never
   production customers.
2. **The label is a proxy.** A subscription is labelled `churned = 1` when its
   status is `canceled` or `expired`; paused subscribers may return, so the
   label is approximate by construction.
3. **Billing invariants require deterministic logic.** Every money decision in
   this platform is derived from persisted rows: invoice totals, allocation,
   refunds, dunning steps and reconciliation matching are deterministic and
   auditable (`app/services/ledger_invariants.py`,
   `app/services/reconciliation_service.py`). No model may influence
   invoicing, pricing, dunning, refunds or access until real production
   telemetry exists and an out-of-sample model beats a documented baseline.
4. **No maintenance loop, intentionally.** `ml/` is excluded from CI
   (`secrets-check`, backend, frontend, infra, e2e only) and from Dependabot,
   so `uv.lock` does not drift silently and no green check implies the spike
   works. Re-run it manually when touching it.

## What exists

| File | Purpose |
| --- | --- |
| `export_features.py` | Connects to the billing database and exports one row per subscription of behavioural features (tenure, invoice history, payment behaviour) to `data/features.csv`. |
| `train_churn.py` | Trains a logistic-regression churn baseline on that CSV, prints *measured* metrics (accuracy, precision/recall for the churn class, ROC AUC) and writes `data/metrics.json`. |

## Churn label definition

A subscription is labelled **churned = 1** when its status is `canceled` or
`expired`; every other status (`active`, `past_due`, `paused`, `trialing`) is
`0`. This is a *proxy* label: paused customers may return, and `expired`
simply means the plan term ended. Treat the numbers accordingly.

## Honesty rules

- Metrics in `data/metrics.json` come from real runs against real (seeded)
  data - never invent or round up numbers.
- The seed dataset is synthetic (see `backend/app/scripts/seed.py`), so the
  metrics describe the *simulator*, not production customers.
- No model output is served to users or used for billing decisions.

## Relationship to the production services

The Billing Intelligence work in `backend/app/services/` supersedes this
spike for product use. Those services compute deterministic statistics over
committed rows (anomaly z-scores, scheduled-drop MRR, empirical dunning
recovery) and share no code with these scripts. This directory is retained
only as the historical churn baseline - the 0.55 ROC AUC above is the reason
the spike was never shipped.

Phase 69 added the production evaluation gate in
`backend/app/services/churn_evaluation.py` and
`GET /admin/churn-risk/evaluation`. It trains on persisted daily snapshots
(not the subscription rows exported here), splits by date, and compares a
small in-process model with the Phase 64 rule using precision@k. That model is
also **not served**: the endpoint reports a recommendation and always sets
`served: false`. The scripts in this folder remain frozen and are not part of
that path.

## Usage

```bash
# 1. Seed the dev database first (from backend/):
cd ../../backend && uv run python -m app.scripts.seed --rows 100000

# 2. Export features and train (from experiments/ml/):
cd ../experiments/ml
uv sync
uv run export_features.py
uv run train_churn.py
```

`DATABASE_URL` may override the default
`postgresql://brightloop:brightloop@localhost:5432/brightloop`.

Moving this directory invalidates any local `.venv`; recreate it with
`uv sync`.

## Roadmap

ML churn scoring and dunning optimisation are Phase 2 items, gated on live
production telemetry and an out-of-sample lift over the rule-based baseline.
See `README.md` at the repository root and `docs/DECISIONS.md`.

Historical entries in `docs/PROGRESS.md` and `docs/DECISIONS.md` still say
`ml/`; they record where the work happened at the time.
