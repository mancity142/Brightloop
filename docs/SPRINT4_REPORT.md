# Sprint 4: ML lifecycle, hardening and PSP readiness - Completion Report

**Date**: 2026-12-22
**Branch**: `feat/sprint4-ml-and-hardening` (from `main` at `97d515c`)
**Goal**: raise the Data/ML dimension from 6.5 toward 9/10, close the
honest Section 7 caveats that were engineering work (as opposed to
user-gated provider/ops work), and leave an accurate boundary for what
still needs the operator.

This report separates three kinds of claims throughout:

- **Implemented + tested in-repo** - code, migrations, tests and measured
  local runs recorded below.
- **Simulated / mock-tested** - Stripe/Razorpay adapters and webhooks tested
  with recorded HTTP transports or synthetic signatures; never against a
  live provider account.
- **User-gated** - needs provider keys, a real deployment, production
  telemetry, or an explicit product decision (multi-tenancy, SSO, etc.).

## 1. What shipped

### 1.1 Churn model lifecycle (migration `0042_churn_model_lifecycle`)

- `churn_model_artifacts` stores immutable, versioned model payloads
  (scaler means/stds, weights, bias, training metrics, score-bin
  reference, windows, samples) with at most one active artifact enforced by
  a partial unique index and the standard audit trigger.
- `churn_prediction_logs` stores one row per customer/day/model with rule
  score, probability and the feature vector.
- New pure-Python modules: `app/services/model_metrics.py` (ROC AUC, Brier,
  PSI, quantile bins), `app/services/churn_labels.py` (subscription lifetime
  labels), `app/services/churn_model.py` (artifact service, inference,
  drift/PSI/calibration reporting).
- **Activation gate**: admin-only, requires a sufficient run with
  `promotion_recommended`, an effective `promote` review (latest amendment
  wins), no existing artifact for the run, and serializable `model_details`.
  Version format `churn-logreg-{UTC as_of}-{run id[:8]}`. Activating
  deactivates the previous artifact in the same transaction and sets
  `run.served = true`.
- **Served behaviour**: the rule score stays primary; when an artifact is
  active, the risk payload gains advisory `model: {version, probability}`.
  It never changes tiers, actions, invoices, dunning or access.
- **Prediction logging** happens only inside the daily snapshot job
  (`ON CONFLICT DO NOTHING`); reads stay side-effect free.
- **Monitoring** reads committed rows: PSI warn >= 0.10 / drift >= 0.25,
  feature-mean shift >= 1.0 SD, >= 10 predictions before reporting drift and
  >= 20 matured outcomes before reporting calibration (Brier).
- **Routes**: `POST /api/v1/admin/churn-risk/evaluation/runs/{id}/activate`,
  `GET /api/v1/admin/churn-risk/model`, `GET /api/v1/admin/churn-risk/models`,
  `POST /api/v1/admin/churn-risk/model/deactivate`; staff read, admin write.
- **CLI**: `python -m app.scripts.churn_model train [--persist] | status |
  activate <run-id> --reviewer-email ... | deactivate --reviewer-email ...`.
  `train` never activates; the CLI enforces the same admin + `promote` gate.
- Counter: `bl_churn_model_activations_total`.

### 1.2 Revenue recognition after partial refunds (migration `0043_revenue_adjustments`)

- `PaymentService.record_refund` calls `RevenueRecognitionService.adjust_for_refund`
  per refund allocation inside the same transaction.
- Contract total becomes `max(old_total - refund_amount, 0)`; elapsed months
  keep recognized amounts; future months are re-amortized by calendar
  duration with cumulative integer allocation so the schedule sums exactly
  to the new total; an over-refund reduces recognized revenue from the most
  recent elapsed month backwards (contra-revenue); CHECK constraints keep
  every figure non-negative. Full refunds still delete the schedule when the
  invoice reopens.
- One immutable `revenue_schedule_adjustments` row per refund (idempotent by
  `refund_id`) with before/after total, recognized and deferred figures;
  audit trigger; counter `bl_revenue_schedule_adjustments_total`.

### 1.3 Dunning holdout and causal recovery (migration `0044_dunning_holdout_arm`)

- `DUNNING_HOLDOUT_PERCENT` defaults to 10 (0-50; tests force 0). Arm
  assignment is deterministic from the invoice id:
  `sha256("dunning-holdout:{invoice_id}")[:4]` big-endian `% 100 < percent`.
- The arm is persisted on `invoices.dunning_holdout` at first ladder
  encounter (the invoice immutability trigger allow-list is widened for that
  column only), so changing the percentage later never reshuffles history.
- Control invoices receive no retry, reminder, final notice, usage invoice or
  suspension.
- The recovery report adds a `holdout` block: treated/control invoice
  counts, recovered counts and rates, median days to recovery, absolute and
  relative lift, two-sided Fisher exact p-value (normal approximation above
  5,000 invoices), and explicit non-causal labelling for pre-holdout
  invoices. It measures cash recovery, not retention.

### 1.4 Security hardening (migration `0045_login_lockouts`)

- **Strict CSRF**: cookie-authenticated unsafe requests with neither
  `Origin` nor `Referer` are now rejected `403 csrf_origin_rejected`
  (`reason=missing_origin`); mismatched origins log `origin_mismatch`.
  Safe methods and cookie-less clients (bearer/webhooks) are unaffected.
  The test fixture sends `Origin: http://testserver`; the Playwright backend
  sets `CORS_ORIGINS=http://localhost:5174`.
- **DB-backed login lockout**: `login_lockouts` keyed by normalized email
  (failed attempts, window start, `locked_until`, last failure); 5 failures
  in 15 minutes by default; lock/clear changes are audit-triggered; the
  lockout update commits in its own short session so a failed login response
  cannot roll it back; successful login deletes the row.

### 1.5 Reconciliation formats (CAMT.053 and OFX)

- `app/services/statement_parsers.py` adds content-detected ISO 20022
  CAMT.053 XML and OFX/QFX parsing (CSV remains the fallback). Only booked
  credits become candidate rows; debits and pending entries are skipped.
- Amounts are converted with `Decimal` and the ISO 4217 exponent (default
  2; explicit 0- and 3-decimal currencies); excess precision is rejected,
  never rounded. DTD/entity declarations are rejected before XML parsing.
- Column mapping is unchanged (`date, description, amount_minor, currency`
  conceptually) and matching remains in `ReconciliationService`; upload UI
  accepts `.csv/.xml/.ofx/.qfx`.

### 1.6 Stripe Elements attach flow + PSP readiness

- New setting `STRIPE_PUBLISHABLE_KEY`; startup fails closed unless it starts
  with `pk_`. `GET /api/v1/payment-methods/config` (signed-in users) enables
  the Elements form only when both publishable and secret keys are set and
  returns only the publishable key.
- Frontend `src/lib/stripe.ts` lazily loads Stripe.js v3 once; the portal
  mounts Stripe's Card Element and posts only the resulting `pm_...` token
  plus brand/last4/expiry. The app never renders card-number or CVV inputs;
  the token-paste form remains and is the fallback when disabled or when
  Stripe.js fails to initialize.
- `infra/psp/verify_sandbox.py` is a read-only credential harness for Stripe
  (`GET /v1/balance`) and Razorpay (`GET /v1/payments?count=1`) with key-mode
  checks, live-key refusal without `--allow-live`, env-file precedence and
  no secret output. Exit codes 0/1/2.
- `docs/PSP_CERTIFICATION.md` records the honest status table, the harness
  usage, webhook wiring, a 12-item evidence checklist and out-of-scope items.
  **Live sandbox verification has not been run** (no provider keys); without
  keys the harness prints `[SKIP]` for both gateways and exits 2.

### 1.7 Alert webhook receiver + Alertmanager config (migration `0046_alert_events`)

- `POST /api/v1/alerts/webhook` (bearer `ALERT_WEBHOOK_TOKEN`, constant-time
  compare; unset token -> 503 `alert_webhook_disabled`, missing/wrong -> 401)
  stores Alertmanager v4 notifications in `alert_events` with dedup on
  `(fingerprint, status, starts_at)`, derived fingerprints when missing, and
  Go zero `endsAt` stored as `NULL`. Firing and resolved notifications are
  separate rows sharing the fingerprint. `202` with
  `{received, ingested, duplicates}`; counter
  `bl_alert_webhooks_total{result=ingested|partial|duplicate|rejected}`.
- `GET /api/v1/admin/alerts` (staff/admin) newest-first
  `(received_at desc, seq desc)` with `status`/`alertname` filters and
  `limit`/`offset`.
- Alertmanager receiver precedence: webhook (`ALERT_WEBHOOK_URL` +
  `ALERT_WEBHOOK_TOKEN`) > email (`ALERT_EMAIL_TO` + `ALERT_SMTP_SMARTHOST`)
  > no-op; half-configured pairs fall through. `Watchdog` routes to its own
  no-op receiver in every config.
- **Measured live drill (2026-12-21)**: one `prom/alertmanager:latest`
  container running the rendered webhook template + a local backend on the
  seeded scale DB. A synthetic alert (`BrightloopSprint4WebhookDrill`,
  severity `warning`, startsAt 19:03:09 UTC) was delivered after the 30 s
  `group_wait`; backend returned `202` at 19:03:44 UTC and stored a `firing`
  row (fingerprint `4dff88312d576586`, `ends_at` NULL). The resolved
  notification arrived at 19:08:44 UTC (`ends_at` 19:08:14 UTC, same
  fingerprint) and was stored as a `resolved` row. Both were readable via
  `GET /api/v1/admin/alerts`. This was not the full compose monitoring
  profile with Prometheus alert rules.

### 1.8 Migrations, drift and CI

- Migrations `0042_churn_model_lifecycle` -> `0046_alert_events` are additive
  and reversible. Existing Alembic drift was fixed before adding them
  (revision IDs fit `alembic_version.version_num`, varchar(32)).
- CI backend job now runs `uv run alembic upgrade head && uv run alembic check`
  before pytest; the `ml` job also runs `tests/test_sprint4_churn_model.py`
  and `tests/test_sprint4_dunning_holdout.py`; the `infra` job validates the
  rendered webhook Alertmanager template with `amtool check-config`,
  `sh -n infra/monitoring/alertmanager-entrypoint.sh` and `py_compile` for
  the PSP harness.

### 1.9 Local HTTP load test (new measurement)

`infra/loadtest/loadtest.py` was run locally against a single uvicorn on
`127.0.0.1:8011` backed by the seeded `brightloop_scale` database
(10,000 subscriptions / 20,000 invoices), 20 concurrent workers for 30 s:
**1,830 requests in 30.8 s = 59.5 req/s, p50 296 ms, p95 614 ms, p99 719 ms,
max 823 ms; statuses `{200: 1830}`; 0 errors.** This is a single-node local
measurement, not a remote or multi-replica capacity proof.

## 2. Verification (measured)

All numbers below were measured locally on 2026-12-22 (or the dated drill
above). The pushed branch was also checked by GitHub Actions on PR #44
(commit `1b1e147`): all 7 remote checks passed.

| Gate | Command | Measured result |
| --- | --- | --- |
| Backend tests + coverage | `pytest -q --cov=app --cov-report=term` (real app + real PostgreSQL) | **780 passed** (exit 0; 780 collected, 0 skipped); **94.74%** coverage, 11,449 statements, 602 missed, against the 92% gate |
| Lint | `ruff check app tests alembic` | Clean, exit 0 |
| Types | `mypy app` | `Success: no issues found in 163 source files` |
| Frontend tests | `vitest run` | **73 passed** in 32 suites across 12 test files; exit 0 |
| Frontend types | `tsc --noEmit` | Clean, exit 0 |
| Frontend build | `npm run build` | Succeeds, exit 0 |
| E2E | `npm run e2e` against freshly migrated/seeded `brightloop_e2e` | **20 passed** (20/20, 1.1 min) with a dedicated local Mailpit on host port 1026 |
| Migrations / drift | Fresh DB `alembic upgrade head`, `alembic check`, `alembic downgrade 0041_audit_users_webhooks`, `alembic upgrade head`, `alembic check` | `0046_alert_events (head)`, both `alembic check` runs report `No new upgrade operations detected`, all exit 0 |
| Local HTTP load test | `infra/loadtest/loadtest.py`, single local uvicorn on `brightloop_scale`, 20 workers x 30 s | 1,830 requests, 59.5 req/s, p50 296 ms / p95 614 ms / p99 719 ms / max 823 ms, statuses `{200: 1830}`, 0 errors |
| Alertmanager live drill | One `prom/alertmanager:latest` + local backend on `brightloop_scale`, 2026-12-21 | Firing row stored (alert starts 19:03:09 UTC, 202 accepted 19:03:44 UTC after the 30 s `group_wait`) and resolved row stored (received 19:08:44 UTC, `ends_at` 19:08:14 UTC, same fingerprint `4dff88312d576586`); both readable via `GET /api/v1/admin/alerts` |
| PSP sandbox harness | `python infra/psp/verify_sandbox.py --gateway all` without provider keys | `[SKIP]` for Stripe and Razorpay, exit 2 - expected user-gated state, **not** a certification |
| Secrets / whitespace | `python scripts/check_secrets.py`, `git diff --check` | Clean over tracked files after staging; no whitespace errors |
| Remote CI (PR #44, commit `1b1e147`) | GitHub Actions `.github/workflows/ci.yml` | **7/7 checks success**: `secrets-check`, `backend (3.12)`, `backend (3.13)`, `frontend`, `ml`, `infra`, `e2e` (includes the new `alembic upgrade head` + `alembic check` step) |

**Honest notes on these runs**

- The full backend suite took about 29 minutes locally because the fixtures
  rebuild the schema for every test; it ran alongside other local work but on
  its own database.
- The first E2E attempt after the strict-CSRF change failed two tests because
  Playwright's direct `request.*` calls carried neither `Origin` nor
  `Referer`; those calls now send `Origin: http://localhost:5174` through
  `API_ORIGIN_HEADERS`. A later full run had one quote-accept timeout: the
  post-commit invoice email took 17.6 s because an unrelated project's slow
  Mailpit occupied host port 1025 (the outbox row shows created
  11:35:15.176 UTC, sent 11:35:32.766 UTC, attempts 1). Running against a
  dedicated Mailpit on port 1026 passed 20/20. The repo's own
  `infra-mailpit-1` was not running because of that port conflict; docs/E2E.md
  now calls out the port requirement.
- Migration round-trip evidence above is for 0042-0046 on a fresh database
  (downgrade to 0041 clears only the five new revisions and re-upgrade
  restores them). Earlier build verification also round-tripped each new
  revision individually.
- The live alert drill at the 5-minute `group_interval` is described in
  detail in section 1.7 and `docs/OPERATIONS.md`; it did not run the full
  compose monitoring profile with Prometheus alert rules, and it stores
  notifications without paging.

## 3. Section 7 honest caveats - status by caveat

| Caveat | Status | Evidence / boundary |
| --- | --- | --- |
| Live PSP certification (Stripe/Razorpay) | **User-gated** | Adapters + mock-transport tests + read-only harness + runbook/checklist shipped. No provider keys on this host: harness prints SKIP and exits 2. No live charge has ever been made. |
| Token paste vs hosted card widget | **Resolved in code; live browser check user-gated** | Stripe Elements form feature-flagged by `STRIPE_PUBLISHABLE_KEY` + `STRIPE_SECRET_KEY`; card data stays in Stripe's iframe; only `pm_...` reaches the API; token paste remains fallback. Component-tested with mocked Stripe.js, not against real Stripe.js in a browser. Razorpay remains token paste. |
| Straight-line revenue recognition / partial refunds | **Resolved** | Partial refunds now prospectively re-amortize the remaining schedule via immutable adjustment rows; sums exact; contra-revenue path covers over-refund. Still straight-line only (no usage-based or milestone recognition). |
| Rule-based dunning / no control group | **Resolved for future recoveries** | Persisted randomized holdout arm (default 10%, 0 disables) + Fisher lift in the recovery report. Per-invoice, starts empty on existing deployments, control invoices not suspended (cash recovery, not retention), real revenue cost by design. Still no ML retry timing. |
| Multi-tenancy, SSO/SAML/OIDC, 2FA/TOTP, SCIM | **User-gated / out of scope** | Unchanged: one organization per deployment, roles `admin/staff/customer`. Not partially implemented. |
| "ML model is evaluated but never served" | **Resolved** | Review-gated versioned artifact, advisory `model_details`, prediction logs on daily snapshot, drift/PSI/calibration monitoring, activate/deactivate API + CLI. Rule stays primary. No admin UI, no auto-retrain, no production telemetry or retention-lift evidence. |
| CSRF missing-Origin allowance + in-process lockout | **Resolved** | Missing `Origin`/`Referer` on cookie-auth unsafe requests is 403; lockout moved to `login_lockouts` (shared, restart-safe, audited). Per-email lockout can be abused for temporary denial; bearer/webhook/cookie-less clients unaffected by CSRF. |
| Performance evidence local only | **Partially addressed; residual** | Local HTTP load test measured (1,830 req, 59.5 req/s, p95 614 ms, 0 errors) plus existing 10k service-layer benchmark. Still single-node local; no remote/multi-replica/soak test. |
| Alert receiver / paging | **Receiver resolved; paging not built** | Authenticated, deduplicated webhook receiver + admin read API + Alertmanager precedence + live local E2E drill. No PagerDuty/Slack fan-out; no real dead-man's-switch for `Watchdog`. |
| CSV-only reconciliation | **Resolved** | CAMT.053 XML and OFX/QFX parsed by content with exact ISO 4217 minor-unit conversion; debits/pending skipped; precision excess rejected. MT940 and bank APIs remain out of scope. |
| Linear usage pricing / English-only | **Open by design** | Untouched: no tiers, volume discounts, commitments, overage bands or FX; UI/emails English-only; no FX conversion in the money path. |
| `alembic check` drift | **Resolved** | Fresh databases upgrade to `0046_alert_events` with `alembic check` clean; 0042-0046 round-trip upgrade/downgrade/re-upgrade verified. CI now runs the check before pytest. |

## 4. Honest gaps that remain after Sprint 4

- **User-gated**: live PSP sandbox certification and production keys; real
  deployment/TLS/secret custody; production telemetry; remote load and
  multi-replica testing; PITR/failover; provider-side disputes/payouts/
  mandates.
- **Product decisions not taken**: multi-tenancy, SSO/2FA/SCIM, MT940/bank
  APIs, usage pricing tiers/commitments, FX, non-English localization,
  fraud/chargeback scoring, ML retry timing.
- **Sprint 4 engineering residuals**: no admin-panel UI for the churn-model
  lifecycle (API/CLI only); no scheduled auto-retraining and no one-click
  rollback (deactivate + re-activate an older run's artifact); no automatic
  retention/pruning for `alert_events` or `login_lockouts`; the webhook
  Alertmanager template uses `require_tls: false` for the local target and
  relies on a private channel/TLS in front; holdout invoices have no
  suspension (by design, so the outcome is cash recovery); Elements is
  Stripe-only and tested with mocked Stripe.js.

## 5. Revised scorecard

Scores are engineering-scope judgments against the repository's gates; they
do not claim live provider certification, production telemetry or a deployed
SLA.

| Dimension | Before | After | Why |
| --- | --- | --- | --- |
| MVP Spec (core billing spec) | 9.5 | **9.5** | Core spec already complete; Sprint 4 adds depth, no regression. |
| FinTech Integrity | 9.0 | **9.5** | Partial-refund schedule re-amortization, persisted holdout with Fisher p-value, strict CSRF and DB lockout, alert log; integer-only allocation preserved with tests. Still no live certification. |
| Performance & Security | 9.0 | **9.0** | Local HTTP load test adds end-to-end evidence; strict CSRF + DB-backed lockout. Remote/multi-replica load and PITR/failover remain open. |
| Market-Leader Readiness | 8.5 | **9.0** | Hosted Stripe Elements flow, PSP harness/runbook, alert receiver + live drill, CAMT.053/OFX, model lifecycle. Live PSP certification and paging still user-gated/absent. |
| **Data/ML** | **6.5** | **9.0** | Complete review-gated model lifecycle (artifact registry, activation gate, advisory serving, daily prediction logs, drift/PSI/calibration), plus causal dunning lift measurement. Deduct for no production telemetry, no retention-lift evidence, no admin UI and no auto-retrain. |
| Overall (engineering scope) | 9.0–9.5 | **9.5** | All engineering-defined Sprint 4 scope implemented and verified; remaining gaps are explicitly user-gated or product decisions. |

## 6. Completion percentages

- **Sprint 4 defined engineering scope**: 100% implemented and verified in
  this repo (all workstreams above).
- **In-repo package completeness**: ~99% (only optional/admin-UI niceties
  and open product features remain outside the Sprint 4 definition).
- **Portfolio readiness**: ~97-98% (runnable, documented, tested, honest
  boundary; the pushed branch passed all 7 remote CI checks on PR #44).
- **Production go-live readiness**: ~85% checklist-wise; the remaining steps
  are almost entirely user-gated (real provider keys + sandbox certification,
  production deployment/TLS/secrets, real telemetry, remote load/DR proof)
  plus decisions on multi-tenancy/SSO/2FA if those are requirements.

## 7. Section 8 realism assessment - Tier 1 / 2 / 3

- **Tier 1 - real today, defensible:** single-organization quote-to-cash and
  recurring billing for a GST-aware Indian SaaS: catalog/quotes/
  subscriptions, deterministic invoicing with immutable DB-enforced
  documents, tokenized saved methods, dunning with a randomized holdout,
  credit notes, straight-line revenue recognition with partial-refund
  re-amortization, MRR/cohort/retention/churn analytics, CAMT.053/OFX/CSV
  reconciliation, GDPR export/erasure/consent ledger, self-hostable stack,
  admin and customer portals, Prometheus metrics and alert log.
- **Tier 2 - realistic after a paid pilot / user-gated work:** charging real
  money through Stripe/Razorpay after sandbox certification and production
  keys; Stripe Elements in a real browser; validating churn-model value and
  holdout lift on live telemetry; horizontal workers/queues and remote load
  proof; paging and a real dead-man's-switch; PITR/failover; MT940 or bank
  APIs; admin UI for the model lifecycle and scheduled retraining.
- **Tier 3 - not realistic without a different product/company:** replacing
  Stripe or Chargebee as a global payment/merchant-of-record platform;
  multi-jurisdiction tax compliance; card acquiring / PCI Level 1; global
  enterprise CPQ/multi-entity/multi-tenant with SSO/SCIM; fraud/chargeback
  ML; usage pricing tiers/commitments/FX; real-time adaptive dunning ML.

## 8. Novelty vs Stripe/Chargebee and who benefits

- **Stripe** is payment infrastructure (acquiring, wallets, merchant-of-record,
  Billing); **Chargebee** is subscription-management SaaS layered on
  gateways with broad global SaaS billing. Both are hosted SaaS with much
  larger surface area, certification, payment operations and enterprise
  features.
- **Brightloop's differentiation is not payment processing.** It is a
  self-hostable, GST-aware quote-to-cash and ledger with deterministic,
  auditable integer-only money logic in one codebase: SQL-enforced immutable
  invoices/credit notes, append-only audit triggers, review-gated ML as an
  advisory signal, a persisted causal dunning holdout, revenue recognition
  with partial-refund re-amortization, and built-in GDPR/consent tooling.
- **Who benefits:** Indian SaaS/SME finance and engineering teams that want
  GST-ready billing plus data residency/self-hosting and an audit trail they
  own; teams that want to embed or extend billing logic rather than accept
  a closed SaaS workflow; and this portfolio as evidence of fintech
  correctness discipline. **Who does not:** global enterprises needing
  multi-entity tax, SSO/SCIM, acquiring, payouts, disputes, uptime SLAs and
  provider certification - those should use Stripe/Chargebee today.

## 9. Evidence index

- Churn model: `backend/app/services/churn_model.py`,
  `model_metrics.py`, `churn_labels.py`, `backend/app/api/churn.py`,
  `backend/app/scripts/churn_model.py`,
  `backend/tests/test_sprint4_churn_model.py`.
- Revenue recognition: `backend/app/services/revenue_recognition.py`,
  `backend/tests/test_sprint4_revenue_recognition.py`.
- Dunning holdout: `backend/app/services/dunning.py`, `recovery.py`,
  `backend/tests/test_sprint4_dunning_holdout.py`.
- Security: `backend/app/api/middleware.py`,
  `backend/app/services/login_lockout.py`,
  `backend/tests/test_sprint4_security.py`.
- Reconciliation: `backend/app/services/statement_parsers.py`,
  `backend/tests/test_sprint4_reconciliation_formats.py`,
  `frontend/src/lib/upload.ts`.
- Elements / PSP: `backend/app/api/payment_methods.py`,
  `frontend/src/lib/stripe.ts`, `frontend/src/pages/customer/CustomerPaymentMethods.tsx`,
  `frontend/src/lib/stripe.test.ts`,
  `frontend/src/pages/customer/CustomerPaymentMethodsStripe.test.tsx`,
  `backend/tests/test_sprint4_stripe_elements_config.py`,
  `infra/psp/verify_sandbox.py`, `docs/PSP_CERTIFICATION.md`,
  `backend/tests/test_sprint4_psp_harness.py`.
- Alerting: `backend/app/api/alerts.py`, `backend/app/services/alerts.py`,
  `backend/app/models/alert_event.py`,
  `infra/monitoring/alertmanager-webhook.tmpl.yml`,
  `backend/tests/test_sprint4_alert_webhook.py`, `docs/OPERATIONS.md`.
- Migrations: `backend/alembic/versions/0042_*` through `0046_*`.
- Load test: `infra/loadtest/loadtest.py`.
- Decisions: `docs/DECISIONS.md` entries 089-094; scope updates in
  `docs/SCOPE_AND_LIMITATIONS.md`, `docs/ARCHITECTURE.md`, `README.md`.

## 10. Sprint 4.1 addendum (2026-12-23) - closing engineering residuals

**Branch**: `feat/sprint4.1-model-ui-ops` (from merged `main` at `c1c6415`).
This addendum supersedes the Sprint 4 residuals listed in section 4 and the
Sprint 4 "no admin UI / no rollback / no retention / no paging" notes above;
the historical Sprint 4 sections remain as the record of that phase. No new
claims are made about live providers or production telemetry.

### 10.1 What shipped

1. **Admin churn-model lifecycle UI + review-gated rollback.**
   - `/admin/churn-model` (admin only, "Model lifecycle" nav) shows the
     serving model (rule-only vs served artifact), drift/PSI/calibration
     cards, immutable version history and activate/deactivate actions.
   - Rollback endpoint `POST /api/v1/admin/churn-risk/models/{artifact_id}/activate`
     (`ChurnModelService.reactivate`, DECISIONS-095) and CLI
     `python -m app.scripts.churn_model rollback <artifact-id> --reviewer-email ...`.
     The target artifact's source run must still be sufficient, still have
     `promotion_recommended` and carry an effective `promote` review (latest
     amendment wins; a later `hold`/`reject` blocks rollback). The currently
     active artifact is deactivated and the target activated in one
     transaction (flush between so the partial unique index never sees two
     active rows), `activated_at`/`activated_by_id` and `run.served` update,
     audit trigger records both state changes, and
     `bl_churn_model_reactivations_total` increments. The rule score remains
     primary.
2. **Retention pruning for operational telemetry (worker).**
   - `RETENTION_ALERT_EVENTS_DAYS` and `RETENTION_LOGIN_LOCKOUTS_DAYS`
     (default 30 each). Old `alert_events` are deleted unless they still have
     a `pending`/`sending` paging delivery; old `login_lockouts` are deleted
     unless the lock is still active/recent or the last failure is within the
     window. Financial records are untouched.
3. **Admin alert-log UI `/admin/alerts`** (staff/admin, "Alerts" nav).
   - Fetches `GET /api/v1/admin/alerts` with status/alertname filters, offset
     pager, firing/resolved/severity badges, summary and expandable
     labels/annotations JSON, fingerprint/source, and an "Outbound paging"
     card driven by the new `paging_enabled` boolean (URL/secret never
     exposed).
4. **Optional durable outbound alert paging (migration `0047_alert_paging`,
   DECISIONS-096).**
   - Opt-in: `ALERT_PAGING_WEBHOOK_URL` unset = log-only (Sprint 4 default).
     With it set, each newly inserted alert event gets one
     `alert_paging_deliveries` row in the ingest transaction; deduplicated
     repeats are not enqueued.
   - Worker `deliver_due_alert_pages` claims due rows (`FOR UPDATE SKIP
     LOCKED`), validates the target with the existing webhook SSRF guard,
     POSTs the alert JSON with delivery/alert IDs, signs with
     `X-Brightloop-Signature: t=<unix>,v1=<hex>` when
     `ALERT_PAGING_WEBHOOK_SECRET` is set, commits per delivery, retries
     non-2xx/network errors with exponential backoff (60 s base, 6 h cap,
     8 attempts) then marks `dead`, reclaims stale claims, and purges terminal
     rows via `RETENTION_WEBHOOK_DAYS`. Counters
     `bl_alert_paging_deliveries_total{result=claimed|succeeded|retried|dead}`.
   - Compose and `.env.example` pass/document the new settings on backend
     and worker. This is a generic operator-configured webhook, not a
     PagerDuty/Slack integration or provider certification.
5. **E2E + component coverage.**
   - `frontend/e2e/admin-ops.spec.ts` posts a synthetic Alertmanager v4
     notification using the dedicated E2E `ALERT_WEBHOOK_TOKEN`, verifies it
     in the `/admin/alerts` UI, and opens `/admin/churn-model`.
   - Vitest suites `AdminAlerts.test.tsx` (3) and `AdminChurnModel.test.tsx`
     (2) cover rendering, filters, paging, lifecycle actions/rollback states.

### 10.2 Verification (measured)

| Gate | Command | Measured result |
| --- | --- | --- |
| Backend full tests + coverage | `pytest -q --cov=app --cov-report=term` | **790 passed** (exit 0; 790 collected, 0 failed/skipped); coverage **94.73%** (11,662 statements, 615 missed) against the 92% gate |
| Static checks | `ruff check app tests alembic`; `mypy app`; `git diff --check` | ruff clean; mypy clean (165 source files); whitespace clean |
| Migrations / drift | Fresh DB `alembic upgrade head`, `alembic check`, `alembic downgrade 0041_audit_users_webhooks`, `alembic upgrade head`, `alembic check` | reaches `0047_alert_paging (head)`; both checks report `No new upgrade operations detected`; all exit 0 |
| Frontend tests | `vitest run --reporter=json` | **78 passed** in 14 files (0 failed); new suites 5/5 |
| Frontend types/build | `tsc --noEmit`; `npm run build` | both exit 0 |
| E2E | `npm run e2e` on freshly migrated/seeded `brightloop_e2e`, dedicated Mailpit on port 1026, `DUNNING_HOLDOUT_PERCENT=0` | **22 passed** in 44.4 s (includes new `admin-ops.spec.ts` 2/2). First run had one strict-locator failure (`getByText(alertname)` also matched the expanded JSON `<pre>`); fixed to target the table cell + exact summary, then 22/22 |
| Remote CI (PR #47, commit `61cb03a`) | GitHub Actions `.github/workflows/ci.yml` | **7/7 checks success**: `secrets-check`, `backend (3.12)`, `backend (3.13)`, `frontend`, `ml`, `infra`, `e2e` (run 2026-12-23 22:29-22:50 local) |

Targeted backend suites before the full run:
`tests/test_sprint4_alert_paging.py`, `test_sprint4_alert_webhook.py`,
`test_sprint4_retention.py`, `test_sprint4_churn_model.py` => **23 passed**
(real PostgreSQL; includes the 6 new paging tests, retention suite, and
rollback/cascade tests).

**Honest notes**

- Alert paging delivery is verified with `httpx.MockTransport` only: signed
  payload/HMAC, optional unsigned mode, retry/backoff/dead-letter,
  retention/cascade, plus ingest enqueue/dedup and log-only behavior. No live
  pager provider or production endpoint was contacted.
- The E2E backend sets `ALERT_WEBHOOK_TOKEN=e2e-alert-webhook-token` and an
  empty `ALERT_PAGING_WEBHOOK_URL`, so E2E exercises the receiver + UI in
  log-only mode; no real Alertmanager or pager runs.
- Migrations `0042`-`0047` remain additive and reversible; `alembic check`
  clean at head and after the 0041 downgrade/re-upgrade round trip.
- The full backend suite run completed on the branch with only the test
  constant in `test_sprint4_alert_paging.py` renamed afterward to satisfy
  `scripts/check_secrets.py` (no product code changed after the full run; the
  6-test paging file was rerun and passed, and `check_secrets.py` scanned all
  433 tracked files clean).

### 10.3 Remaining boundaries after Sprint 4.1

Closed in code since the Sprint 4 report: admin model-lifecycle UI,
one-click review-gated rollback (API + CLI), `alert_events` and
`login_lockouts` retention, admin alert-log UI, and optional durable outbound
paging webhook.

Still user-gated / product decisions (unchanged): live Stripe/Razorpay
sandbox certification and production keys; real-browser Stripe Elements
against live Stripe.js; production telemetry and churn-model retention-lift
evidence; scheduled automatic retraining; live paging delivery to a real
pager provider or dead-man's-switch; remote/multi-replica load and
PITR/failover; production TLS/secrets custody; multi-tenancy, SSO/SAML/OIDC,
2FA/SCIM, MT940/bank APIs, usage pricing tiers/commitments, FX, non-English
localization, fraud/chargeback ML and real-time adaptive dunning ML.

Scorecard after Sprint 4.1: engineering-scope overall remains **9.5**;
Data/ML retains 9.0 with the UI/rollback deduction removed but the
production-telemetry / retention-lift / auto-retrain deductions still
stand; monitoring/observability now includes an optional paging rail whose
production proof is the operator's.

### 10.4 Sprint 4.1 evidence index

- Model UI/rollback: `frontend/src/pages/admin/AdminChurnModel.tsx`,
  `AdminChurnModel.test.tsx`, `backend/app/api/churn.py`,
  `backend/app/services/churn_model.py`,
  `backend/app/scripts/churn_model.py`,
  `backend/tests/test_sprint4_churn_model.py`.
- Alert UI/retention: `frontend/src/pages/admin/AdminAlerts.tsx`,
  `AdminAlerts.test.tsx`, `backend/app/services/retention.py`,
  `backend/app/worker.py`, `backend/tests/test_sprint4_retention.py`.
- Paging: `backend/app/models/alert_paging.py`,
  `backend/app/services/alert_paging.py`,
  `backend/alembic/versions/0047_alert_paging.py`,
  `backend/tests/test_sprint4_alert_paging.py`,
  `backend/app/api/alerts.py`, `backend/app/services/alerts.py`,
  `backend/app/schemas/alerts.py`, `infra/docker-compose.yml`,
  `.env.example`.
- E2E: `frontend/e2e/admin-ops.spec.ts`, `frontend/playwright.config.ts`.
