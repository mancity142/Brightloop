# Scope & limitations - Brightloop Billing

**Date**: 2026-11-15 · written at Stage B close (Phases 12-19).

This document states, honestly and specifically, what the platform does,
what it deliberately does not do, and which corners are intentionally
left for a future stage. Nothing here is aspirational: every limitation
below is real in the code as committed.

## What the product is

A working subscription management and recurring-billing platform:
product catalog with immutable prices, quotes, subscriptions with a
lifecycle state machine, an automated billing engine (trial activation,
renewal invoices, pro-rated changes, past-due marking,
cancel-at-period-end), plan features resolved into customer
entitlements, discounts, payments (manual records, mock/chaos-gateway
checkout, Razorpay and Stripe Payment Link adapters,
HMAC-authenticated webhooks), saved tokenized payment methods with auto-debit
and active dunning retries, staff-recorded refunds as credit notes with FIFO
allocation, proportional tax reversal, gateway refund calls and deterministic
credit-note PDFs, straight-line revenue recognition with prospective
partial-refund re-amortization, CSV/CAMT.053/OFX bank-statement
reconciliation with deterministic matching, MRR-movement/cohort and
revenue/receivables analytics, a self-serve cancellation retention flow, a
dunning holdout arm with treated-vs-control recovery lift, a review-gated
versioned churn model served as an advisory secondary signal, a Stripe
Elements card-attach flow in the customer portal (feature-flagged by
configured keys, token-paste fallback), an admin portal and a customer
portal (React), a one-command Docker demo stack, Prometheus metrics with a
read-only ledger invariant check, alert notifications stored by an
authenticated Alertmanager webhook receiver, immutable invoice snapshots
rendered to deterministic PDFs, an API-wide `Idempotency-Key` contract, and
an ops runbook. Money is integer minor units with ISO 4217 codes
everywhere; there are no floats in the money path.

## Explicit non-goals (never claimed, not built)

- **No real money movement or live gateway certification.** No gateway is
  wired to a production account. Razorpay and Stripe implement Payment Links
  plus Sprint 3 saved-method charges and refund calls with idempotency keys,
  and their webhook signatures are verified against the real HMAC contracts,
  but the adapters are exercised only with `httpx.MockTransport` and a live
  account has never been charged. The mock gateway is the checkout used in
  demos and tests. No raw card data, CVV or bank credentials ever reach this
  application: only gateway tokens (`pm_...`, `tok_...`) and display metadata
  (brand, last4, expiry) are stored. Sprint 4 adds the Stripe Elements card
  form (card data stays inside Stripe's hosted iframe; only `pm_...` reaches
  the API) and a read-only PSP verification harness
  (`infra/psp/verify_sandbox.py`), but live sandbox runs remain user-gated
  by provider test keys (see `docs/PSP_CERTIFICATION.md`); without keys the
  harness prints SKIP and exits 2. Razorpay still attaches by token paste.
- **No MT940 and no bank API integration.** Reconciliation detects CSV,
  ISO 20022 CAMT.053 XML and OFX/QFX statements by content, converts
  amounts exactly to integer minor units using the ISO 4217 exponent, and
  rejects sub-minor-unit precision rather than rounding. MT940, other ISO
  20022 message types and direct bank APIs remain out of scope.
- **Intelligence is deterministic; a churn model is served only as a
  review-gated advisory signal.** Phase 62
  ships read-only intelligence: statistical anomaly flags (invoice spikes,
  duplicate charges, refund velocity and refund ratio), a mechanical
  30/60/90-day MRR forecast, Prometheus gauges for both, and a tool-calling
  copilot that answers from committed rows inside a `READ ONLY`
  transaction. The default copilot provider is keyword routing, so tests
  and CI need no model and no API key; an OpenAI-compatible endpoint is
  optional and falls back to the deterministic path on any failure.
  Phase 64 adds a rule-based churn score (0-100 from four signals, with
  tier, factor breakdown, a suggested action and a persisted daily
  snapshot) and a sixth copilot tool that reports it. Phase 66 adds durable
  plan-change history, a gated run-rate scenario and a Brier-score backtest
  of the dunning-recovery input; the base MRR projection is still
  mechanical. Phase 67 adds human-confirmed copilot actions (pause/resume)
  with a recorded proposer, decider and result. Phase 68 prices metered
  usage with per-metric unit prices and a free allowance, billed in arrears
  at period close. Sprint 4 (DECISIONS-089) adds the model lifecycle: a
  sufficient evaluation run with an effective `promote` review can be
  activated by an admin as an immutable, versioned, pure-Python logistic
  artifact; the served score keeps the rule as primary and reports the
  model probability as advisory `model_details`; prediction rows are
  written only by the daily snapshot job; drift/PSI/calibration monitoring
  reads committed rows; the CLI cannot bypass the review gate. What is
  *not* present: dynamic or optimised pricing (tiers, volume discounts,
  commitments), ML retry timing, and payment-fraud scoring. There is no
  production telemetry nor evidence that acting on the model improves
  retention, and the churn-model lifecycle has API/CLI management only (no
  admin-panel UI).
  `experiments/ml/` still holds only the Phase 9 churn spike (logistic
  regression on the synthetic seed: ROC AUC 0.5526, churn precision 0.188 -
  indistinguishable from chance) and is not wired into the API, worker or
  UI. Usage events now exist (Phase 63) and gateway decline reasons are
  captured with a stable `soft | hard | no_retry` class (Phase 65), which
  drives dunning notice guidance, active retries for saved methods and a
  recovery report; chargeback history and product-engagement signals are
  still not captured, so the churn rule reads billing state and usage, not
  feature adoption. Sprint 4's randomized dunning holdout (default 10% of
  invoices, arm persisted at first ladder encounter) replaces the
  observational-only caveat for future recoveries: the report now computes
  treated-minus-control lift with a two-sided Fisher exact p-value whenever
  both arms have data (it falls back honestly when the holdout is disabled
  or empty).
- **No multi-tenant hardening, SSO, or 2FA.** One deployment serves one
  organization; roles are `admin | staff | customer` enforced
  server-side. There is no SAML/OIDC, no TOTP/WebAuthn, no SCIM. These
  remain user-gated roadmap items, not partial implementations.
- **GDPR/consent tooling is closed at the code level (Stage E Phases
  32-36).** Data export (`GET /api/v1/me/export`) and erasure
  (`POST /api/v1/me/erasure` + admin variants) ship, plus reset-token
  retention. Erasure is anonymization, not row deletion (financial
  records are retained for tax duty - DECISIONS-040). UIs shipped in
  Stage E: an admin Users page with typed-confirmation erasure and
  search (Phase 32), and a customer self-service My-data page
  (Phase 34). A consent ledger ships too (Phase 36: append-only
  events, registration implies terms, proof survives erasure). Still
  open: erasure emails/logs elsewhere may still contain the original
  address until log retention expires, and marketing-consent
  withdrawal does not feed an email-suppression workflow (no bulk
  email feature exists to suppress).
- **No localization.** UI copy, emails, and dates are English-only;
  one display currency convention (integer minor units + ISO 4217
  code), no FX conversion between currencies anywhere in the money
  path.

## Real limitations (true today, chosen or accepted)

- **Sessions are JWTs with a revocation store; not refresh-rotated.**
  Tokens carry a `jti` claim: logout denylists the token (TTL = its
  remaining life) and a password reset denylists every token issued
  before it (Phase 20, DECISIONS-032). With `REDIS_URL` set this is
  shared and survives restarts; without Redis it is per-process best
  effort (restarts clear it) and revocation checks *fail open* during
  a store outage, like the rate limiter. There is still no
  refresh-token rotation and no server-side session table.
- **Rate limiting fails open.** If Redis is unreachable, limiter checks
  pass rather than blocking auth traffic (DECISIONS-023). Per-IP keys
  come from `X-Forwarded-For` trusted from the proxy: the demo stack
  trusts `"*"` (safe only while the backend is not directly reachable by
  untrusted clients; it still publishes port 8000 for developer
  inspection), while the production stack trusts only the edge's static
  IP (DECISIONS-036). A latent compose bug that had disabled the
  header-trust flags in the demo stack was found and fixed in Stage C
  (DECISIONS-037); the through-the-proxy E2E case shipped in Stage E
  Phase 33 (rate-limit spec, limit-agnostic).
- **Metrics are per-process.** Counters live in the API process memory
  (DECISIONS-030); they reset on restart and do not aggregate across
  replicas. A Prometheus server + provisioned Grafana dashboard ship with
  the `monitoring` compose profile (Phase 23), scraping via the
  `METRICS_SCRAPE_TOKEN` bearer token. DB-derived gauges are cached for
  15 s per process (Phase 60) and expose `billing_*` aliases for paging
  while the `bl_*` names remain for dashboards; verified-backup
  timestamps travel through the read-only `backupstatus` volume. Alert
  rules ship with Phase 26 (`infra/monitoring/alerts.yml`); Phase 57
  made delivery real and env-gated: with `ALERT_EMAIL_TO` +
  `ALERT_SMTP_SMARTHOST` set, Alertmanager emails FIRING/RESOLVED
  through a rendered template (proven against Mailpit). Phase 60 adds
  immediate paging on ledger violations, outbox lag >5 min, webhook
  dead-letter growth, backup staleness >26 h / missing, and a continuous
  `Watchdog` heartbeat routed to a no-op receiver. Without the email
  variables and without Sprint 4's webhook receiver the receiver is a
  deliberate no-op. Sprint 4 adds an authenticated Alertmanager webhook
  receiver (`POST /api/v1/alerts/webhook` -> `alert_events`, staff-readable
  at `GET /api/v1/admin/alerts`, deduped, token-authenticated); receiver
  precedence is webhook > email > no-op, and `Watchdog` stays on its own
  no-op receiver. A live Alertmanager-to-local-backend drill stored firing
  and resolved rows (2026-12-21), and Sprint 4.1 adds an **optional durable
  outbound paging webhook** (`ALERT_PAGING_WEBHOOK_URL`, optional HMAC
  secret; worker retries with backoff, no admin dead-letter UI) readable in
  the `/admin/alerts` UI. There is still no dedicated PagerDuty/Slack
  integration or live provider-paging certification, `Watchdog` is not wired
  to a real dead-man's-switch, and the per-process metrics caveat stands.
- **Dunning retries only saved methods; it is still not an adaptive engine,
  but future recoveries are measurable.**
  Sprint 3 makes the ladder active for customers with a default saved method:
  each step retries before emailing, retries soft declines
  (`insufficient_funds`), stops on hard / do-not-retry declines (`stolen_card`,
  `do_not_honor`, ...) including a historical decline on the same invoice, and
  settles immediately on success. Without a saved method the ladder remains
  reminder-only (`DUNNING_SCHEDULE_DAYS=0,3,7,10`) and expires the
  subscription on the final step. Sprint 4 adds a randomized control arm:
  `DUNNING_HOLDOUT_PERCENT` (default 10, 0 disables) holds invoices out of
  the entire ladder (no retry, reminder, final notice or expiry), and the
  arm is persisted on the invoice at first ladder encounter so later
  configuration changes do not reshuffle history. The recovery report
  compares treated vs. control recovery and reports lift with a two-sided
  Fisher exact p-value when both arms have data; the holdout is per-invoice
  (not per-customer), starts empty on an existing deployment, and there is
  still no ML retry timing, no adaptive cadence, and no gateway-side
  subscription feature delegation.
- **The billing worker is a single APScheduler process** with no leader
  election. The cycle itself is now guarded by
  `pg_try_advisory_xact_lock` (Phase 56): a second worker or an
  admin-triggered run finds the lock held and returns
  `skipped_locked` instead of double-issuing. The advisory lock is
  process-local to PostgreSQL, so it is real protection, but the
  deployment still runs exactly one worker and has no autoscaling story.
- **Backups are scheduled logical dumps; disaster recovery is manual.**
  The `backup` service (compose profile `backups`) runs
  `pg_dump -Fc --lock-wait-timeout=10s` on an interval into a local
  volume with retention, a re-verified sha256 manifest and a row-count
  manifest (DECISIONS-034, hardened in DECISIONS-068);
  `docs/BACKUPS.md` holds the restore runbook and both drills. No WAL
  archiving / point-in-time recovery, no automated failover, no
  blue/green or rollback story. Two copy-out rails exist: a
  checksum-verified filesystem copy (Stage D Phase 29,
  `infra/backup/offsite.sh`) whose shipped destination is a second
  location on the same Docker host, and a **client-side encrypted
  S3-compatible rail** (Phase 57, `offsite_s3.sh`): AES-256-CBC + PBKDF2
  before upload, mandatory passphrase, and an OK that requires
  download -> checksum -> decrypt -> checksum proof. The S3 rail was
  proven against an ephemeral `adobe/s3mock`, **not** a live provider
  bucket; real credentials/bucket and key custody are deployment work.
  `drill_s3.sh` is the remote restore proof. Phase 60 adds an **isolated
  ephemeral drill** (`drill_ephemeral.py`): it restores into a throwaway
  Postgres with a tmpfs data directory and a loopback-only port, checks
  every manifest row count and runs the ledger invariants. That drill
  found a seed defect (canceled subscriptions without `canceled_at`);
  the seed was fixed and the invariant stayed strict. Row counts are
  captured immediately after `pg_dump`, so a concurrent write can make
  the drill fail conservatively - never pass a broken restore.
  Verified-backup timestamps are exposed as `billing_backup_*` gauges;
  the freshness alerts only make sense when the `backups` profile runs.
- **Demo topology, demo secrets.** The *demo* container stack runs with
  `APP_ENV=development`, known seed credentials
  (`seed-admin@example.com` / `Str0ng!Pass`), Mailpit as SMTP sink, and
  no TLS termination — it is a demo, not a hardened deployment. A
  **hardened production stack exists separately**
  (`infra/docker-compose.prod.yml`, DECISIONS-036: TLS edge, no published
  backend/db ports, required secrets, bootstrap admin, no synthetic
  seed; see `docs/DEPLOYMENT.md`), verified end to end with a
  self-signed cert smoke test. What no deployment here has yet
  exercised: real payment-gateway keys, ACME-managed certificates, or a
  multi-node topology. A secrets manager is still not integrated; what
  ships instead (Stage D Phase 30) is the honest minimum: gitignored
  env files with fail-loud compose guards, a repo-wide secrets scanner
  running as a CI job (`scripts/check_secrets.py`), and a leak/rotation
  runbook (docs/OPERATIONS.md).
- **The seed is synthetic.** ~94k rows are deterministically generated
  for performance work. Any number shown on a dashboard in the demo
  stack comes from that synthetic data, not real business activity.
- **E2E runs in CI.** Playwright runs locally against the seeded dev
  database on dedicated ports (DECISIONS-025), and since Phase 57 also as
  its own `e2e` CI job against a migrated, deterministically seeded
  `brightloop_e2e` Postgres service, with trace artifacts uploaded on
  failure (DECISIONS-065). The suite still does not cover a real gateway
  sandbox, real SMTP delivery, or multi-replica behaviour.
- **Observability gaps.** No tracing (no OpenTelemetry SDK wiring
  beyond the vendored API package), no log aggregation, no uptime
  monitoring. Structured JSON logs with request IDs are the whole
  story. Alert delivery is real when `ALERT_EMAIL_TO` +
  `ALERT_SMTP_SMARTHOST` are set, or when Sprint 4's webhook receiver is
  configured (`ALERT_WEBHOOK_URL` + `ALERT_WEBHOOK_TOKEN`); otherwise the
  shipped receiver is a no-op. New notifications can optionally be pushed to
  one operator-configured signed paging webhook from the worker (Sprint 4.1,
  mock-transport tested; no PagerDuty/Slack vendor integration or dead
  letter UI). The
  Phase 60 `Watchdog` heartbeat is routed to a no-op receiver, so it is
  visible in Prometheus/Alertmanager but does not yet detect a dead
  alert pipeline on its own - a real dead-man's-switch is deployment
  work. Monitoring UIs are loopback-bound, the one documented exception
  to "only the edge publishes host ports".
- **Dependency updates are now continuous.** The earlier audit was
  point-in-time (OSV.dev batch query for 43 locked Python packages and
  `npm audit` for frontend production deps, clean at Stage B close,
  2026-11-15). Phase 57 adds `.github/dependabot.yml`: weekly `uv`,
  `npm`, `github-actions` and Dockerfile updates, grouped for
  patch/minor. Security alerts remain a repository-settings concern;
  Dependabot PRs still need review and a green CI run before merge. The
  first scan (2026-11-25) opened 10 PRs; the grouped patch/minor updates
  were absorbed on 2026-11-26, while the majors (TypeScript 7, Vite 8,
  Vitest 5, plugin-react 6, Node 26, Postgres 18 backup image) remain
  open. **Dev-only advisories** remain in vite/vitest/esbuild
  (high/critical/moderate); production dependencies audit clean, and the
  advisories are fixed only by the Vite 8 / Vitest 5 majors.
- **CI executed and observed green (closed 2026-11-16).** The remote
  repository was created during Stage C; at Stage B close this section
  read "never executed". As of the operator's observation of the
  GitHub Actions tab (2026-11-16), **15 / 15 workflow runs are green**
  on `main`, including the `secrets-check` guard job and the backend
  coverage gate. Residual honesty note: green CI proves the same
  commands that pass locally also pass on GitHub runners - it does not
  add new coverage beyond what the gates test.
- **Idempotency has a bounded replay window.** Completed
  `Idempotency-Key` rows and cached responses are purged after seven
  days (Phase 56); a retry after that executes again. Auth routes are
  excluded, and only JSON responses up to 2 MiB are cached (larger
  replays carry `Idempotency-Body-Omitted` and no body).
- **Invoice PDFs are deterministic but Latin-1.** The renderer uses the
  built-in Helvetica family, so non-Latin customer text is replaced on
  the PDF (the exact original strings remain in the JSONB snapshot). No
  embedded Unicode font or typographic layout engine ships yet.
- **Invoice immutability is database-enforced (Phase 74).** A row trigger
  rejects `DELETE` and any `UPDATE` that changes a field other than the
  lifecycle/courtesy fields (`status`, `amount_paid_minor`, `paid_at`,
  `voided_at`, `due_date`, `updated_at`). `billing_snapshot` is write-once at
  issuance and may be rewritten only by GDPR erasure under a transaction-local
  opt-in; line items reject `UPDATE`/`DELETE` outright. The renderer is still
  limited to Latin-1 Helvetica text as described above.
- **A late `unapplied` gateway capture is recorded, not auto-refunded.**
  Phase 56 prevents ledger double-crediting. Sprint 3 adds real
  `refund_payment` calls for staff-recorded refunds on gateway-captured
  payments, but reversing an excess late capture automatically is still a
  manual gateway/operator action.
- **Entitlement enforcement is opt-in by plan (Phase 75).** Plan features
  resolve from live subscription state, and webhook-endpoint creation now
  enforces a declared `webhooks` limit, including zero and unlimited. A plan
  that never declares the key leaves that surface uncapped for customers who
  predate the feature table; a downgrade never deletes existing endpoints and
  only refuses new creation. Inactive endpoints still count. Other product
  surfaces remain descriptive, not enforced.
- **Usage is metered (Phase 63) and priced linearly in arrears (Phases 68 and
  73).** `usage_events` records per-subscription measurements (metric key,
  positive whole quantity, occurrence time) with replay-safe idempotency, and
  the API exposes per-metric totals and a per-UTC-day series. A plan can now
  carry one `usage_prices` row per currency/metric with a unit price and a
  per-period free allowance; the price in force at the start of each usage
  segment governs that segment. A cursor
  (`subscriptions.usage_period_start`) closes exactly one non-overlapping
  segment at renewal, scheduled cancellation, immediate cancellation, plan
  change, resume-after-elapsed-period, and when the worker sees a paused
  subscription whose paid period has elapsed. What does not exist: tiers,
  volume discounts, commitments, overage bands, minimums, per-metric currency
  overrides or FX, and a rollup table - aggregates are computed at read time.
  The estimate endpoint starts at the cursor (so already-billed usage is not
  counted twice), returns a pre-tax, pre-discount subtotal and lists unpriced
  metrics explicitly.
- **Churn risk keeps the rule as primary; a review-gated model is served as
  an advisory secondary signal (Phases 64, 69-72, Sprint 4).** The live
  score is 0-100 from scheduled
  cancellation, past-due age, failed payments and a usage drop; the weights are
  hand-set (55/3/5/30), not fitted. Phase 69 adds a read-only evaluation: it
  labels snapshots by the customer's subscription lifetime, splits train/test by
  date, fits a small logistic model on the earlier window and compares its
  precision@k with the rule on the later window. Phase 70 stores each evaluation
  as an immutable run and records one terminal human review
  (`promote`/`hold`/`reject`) per run; `promote` is allowed only on a sufficient
  run that beat the rule. Phase 71 runs the evaluation from the worker at most
  once per UTC day, measures coverage per customer-day (not just per day),
  reports churn-rate and mean-score significance tests alongside the effect
  sizes, and exposes the latest run and pending reviews as Prometheus gauges
  with alerts for a missing, stale, low-coverage, drifting or unreviewed run.
  Phase 72 claims each UTC day in a database row so two worker replicas cannot
  both store a run, replaces the approximations with a two-sided Fisher exact
  test, Welch's t-test and a Holm multiple-comparison adjustment, adds the run
  and review tables to the database-enforced audit trail, and lets an admin
  append a correction to a review without editing the original decision.
  Sprint 4 can activate a sufficient, `promote`-reviewed run (latest amendment
  wins) as an immutable, versioned, pure-Python artifact. When active, the rule
  score stays primary, the model probability is exposed only as advisory
  `model_details`, prediction rows are written only by the daily snapshot job,
  and drift/PSI/calibration monitoring reads committed rows. An admin can
  deactivate to restore rule-only scoring, open the lifecycle page at
  `/admin/churn-model` to inspect versions and click one-click rollback, or
  run `python -m app.scripts.churn_model rollback <artifact-id>`; rollback
  still requires the source run to be sufficient and effectively
  `promote`-reviewed, so the gate cannot be bypassed. What does not exist:
  production telemetry, a scheduled automatic retraining loop, a dead-letter
  admin UI for paging, raw invoice/payment features, or evidence that acting
  on the model improves retention. Plan change history (Phase 66) is still not an
  input, and there is no engagement data. The score never changes a plan,
  sends an offer or applies a discount; it is advice to a human. Erasure
  deletes snapshots (profiling data, no retention duty) while the subject
  export includes them.
- **Retry policy is rule-based; recovery lift is measurable via the Sprint 4
  holdout (Phase 65, Sprint 3 and 4).** Decline codes and a
  soft/hard/no_retry class are stored,
  reminder/final notices carry class-specific guidance, and Sprint 3 retries
  charges through a saved gateway token (never a raw card credential) for soft
  declines while stopping on hard / do-not-retry codes. The recovery report
  computes treated-minus-control lift with a two-sided Fisher exact p-value
  from the persisted randomized holdout arm; historical invoices assigned
  before the holdout existed have no control arm, so the report falls back to
  its observational mode there. Holdout is per-invoice, not per-customer, and
  withholding dunning from control invoices has a real revenue cost by design.
  The code-to-class table is hand-set and versioned, unknown
  reasons default to `hard`, and there is no chargeback or fraud linkage and
  no learned retry-timing model (DECISIONS-071, DECISIONS-074,
  DECISIONS-090).
- **Plan-change history exists; the forecast is still mechanical (Phase 66).**
  Every committed plan change is stored in an append-only
  `subscription_plan_changes` table with a monthly-normalised delta, and the
  forecast reports 30/90-day upgrade, downgrade and lateral activity. A
  separate run-rate scenario repeats the observed 90-day net delta, but only
  after 90 days of history and 10 changes; below that it is absent with a
  reason, and it is never folded into the base projection. History starts at
  migration `0023`, so the gate stays closed for 90 days after deploy; there
  is no backfill. Quantity-only changes via `PATCH /subscriptions/{id}` are
  not recorded. The MRR projection itself is not backtested (no past
  projections were stored); only the dunning-recovery input is, with a Brier
  score against an overall-rate baseline and 20/10 sample guards. Dunning step
  is not randomised, so that result is association, not lift, and the run-rate
  assumes stationarity with no seasonality or per-plan hazard
  (DECISIONS-071, DECISIONS-075).
- **Copilot actions are two-step and narrow (Phase 67).** A staff member
  proposes `pause_subscription` or `resume_subscription`, and a human must
  confirm; proposing is inert. The confirm executes through the existing
  service with the confirming actor, so permissions and the audit trigger
  still apply, and the proposal row records proposer, decider, arguments and
  result. What does not exist: any other action (refund, discount, retry,
  cancel, invoice), a separate approver role, notifications, bulk actions,
  scheduled or triggered automation, and an undo endpoint. The LLM provider
  cannot create, confirm or execute a proposal; proposals are human-authored.
  Expiry (15 minutes by default) is derived from the stored TTL and never
  rewritten; a confirmation that fails because the state changed leaves the
  proposal pending until expiry (DECISIONS-076).
- **Concurrency evidence is local.** Row/advisory locks, late Payment
  Link behaviour and the stale-capture path are covered by integration
  tests and local probes, not by a multi-replica or sustained load test.
  Sprint 4 adds a local HTTP load test (`infra/loadtest/loadtest.py`):
  20 concurrent workers for 30 s against one local uvicorn process backed by
  the seeded scale database measured 1,830 requests at 59.5 req/s, p50 296
  ms / p95 614 ms / p99 719 ms, all HTTP 200. That is a single-node local
  end-to-end layer check, not a remote or multi-replica capacity proof.
- **CSRF and account lockout were tightened in Sprint 4.** Unsafe
  cookie-authenticated requests with neither `Origin` nor `Referer` are now
  rejected 403 `csrf_origin_rejected` (previously allowed); tests and the E2E
  stack send an explicit `Origin`. Login lockout now lives in the
  shared PostgreSQL table `login_lockouts` (keyed by normalized email, 5
  failed attempts within the window locks for 15 minutes by default,
  successful login clears it, changes are captured by the audit trigger), so
  it works across workers and survives restarts; it still fails open on a
  database outage like the rest of auth. Lockout is per-email, so it is not
  a per-IP throttle (the separate rate limiter handles that).
- **The audit log is append-only forever.** No retention/archival job
  ships yet; `audit_logs` grows with every money/state change. The table
  is database-enforced immutable (UPDATE/DELETE/TRUNCATE rejected), and
  `actor_id` is deliberately not a FK so erasure cannot cascade it. A
  future archival policy must preserve those guarantees.
- **The audit trigger list is explicit.** A new money/state table must be
  added to `AUDITED_TABLES` (and the next migration's pinned list);
  tables outside that list are not audited. Delivery/outbox churn is
  intentionally excluded so the money changes stay visible.
- **Audit reads are admin-only and backend-only.** No admin-portal page
  ships in Phase 59; `GET /api/v1/admin/audit-logs` is the contract.

## Quality gates at Stage B close (measured, 2026-11-15)

- Backend: **180/180 tests**, ruff clean, mypy clean (66 source files).
- Frontend: vitest **12/12**, `tsc -b && vite build` clean.
- E2E: Playwright **11/11** against the real stack.
- Dependency audit: OSV.dev (43 pinned backend packages) clean;
  `npm audit --omit=dev` clean after the react-router-dom 7.18.5
  upgrade.

## Current gates (measured, 2026-11-27)

- Backend: **363 tests passed**, ruff clean, mypy clean (107 source
  files). Coverage gate 92%; the last recorded measurement is 93.52% at
  the Phase 57 close (not re-measured in Phases 59-60 - CI enforces the
  gate).
- Frontend: **14 vitest tests passed**, `tsc -b && vite build` clean
  (`dist/theme.js` present in the build).
- E2E: Playwright **20/20** against a freshly migrated and seeded
  `brightloop_e2e` database; the same suite is a CI job (Phase 57).
- Phase 51/52 (entitlements, outbound webhooks), Phase 56 (idempotency,
  scheduled cancellation, Payment Link hardening, deterministic invoice
  PDFs, ledger reconciliation), Phase 57 (alert delivery, encrypted S3
  backups, E2E-in-CI, Dependabot), Phase 59 (trigger-enforced
  append-only audit log) and Phase 60 (infra hardening, verifiable
  backups, DB-derived paging) are included.
- Fresh-database migration chain reaches `0018_audit_log`; demo seed
  leaves all ledger invariants at zero; a live Uvicorn probe returned
  `bl_ledger_invariant_violations_total 0`.
- Phase 59 audit evidence: the migration was applied to
  `brightloop_e2e`; `pg_trigger` shows 17 audit triggers; direct
  `UPDATE`/`DELETE`/`TRUNCATE` probes each raised
  `audit_logs is append-only: ... is forbidden` and left no probe row.
- Phase 60 infra evidence (all local, measured 2026-11-27):
  `docker compose config --quiet` passed for both stacks; `nginx -t`
  passed for the edge and the frontend image config; `promtool check
  rules` passed (17 rules); `amtool check-config` passed for both the
  shipped and rendered-email Alertmanager configs; `sh -n` passed for
  every backup script and `py_compile` for the drill.
- Phase 60 backup evidence: the isolated ephemeral drill restored a
  fresh dump of a migrated + seeded `brightloop_phase2` into a throwaway
  `postgres:16-alpine` (tmpfs data dir, loopback-only port) with
  `pg_restore --exit-on-error`; all 12 manifest row counts matched and
  ledger invariants were `total=0`. The first run failed correctly on
  legacy `canceled_without_timestamp` rows in the long-lived
  `brightloop_e2e` database and on the seed; the seed was fixed and the
  invariant was not weakened. A one-shot `backup.sh` wrote a 176 KB
  dump, re-verified sha256, a 12-table manifest, `local.prom` and a
  destination-verified `offsite.prom`; a forced off-site failure
  returned exit 1.
- Phase 60 runtime evidence: the rebuilt backend served `/api/v1/metrics`
  (HTTP 200) from a `--read-only --tmpfs /tmp --cap-drop ALL` container
  with `billing_outbox_oldest_pending_age_seconds`,
  `billing_webhook_dead_letter_total`,
  `billing_ledger_invariant_violations_total 0` and the real
  `billing_backup_*` gauges read from the mounted `backupstatus` volume;
  the worker logged the SIGTERM shutdown sequence and exited 0.
- Phase 57 infra evidence: a synthetic alert produced real Mailpit
  FIRING **and** RESOLVED emails; an encrypted S3 round trip +
  `drill_s3.sh` passed against `adobe/s3mock`. Neither proves a live
  provider account.
- The Actions tab is the authority for CI; a green local run is not
  claimed as a green workflow run. The Phase 60 `infra` job was added to
  the workflow and validated locally with the same commands, but its
  first remote run was not observed in this session.

### Phase 63-64 update (measured, 2026-12-02)

- Backend: **475 tests passed**, `ruff` clean, `mypy` clean (120 source
  files), coverage **93.91%** against the 92% gate (measured locally).
- Frontend: **30 vitest tests passed**, `tsc -b` clean. `vite build` was
  not re-run in this session; the last recorded build was clean.
- Migrations `0020_usage_events` and `0021_churn_risk` apply and revert
  cleanly on a scratch Postgres 16 database.
- Phase 64 added 43 tests (churn service, API, metrics, copilot, GDPR).

### Phase 65 update (measured, 2026-12-02)

- Backend: **527 tests passed**, `ruff` clean, `mypy` clean (124 source
  files), coverage **94.24%** against the 92% gate (measured locally).
- Frontend: **31 vitest tests passed**, `tsc -b` clean. `vite build` was not
  re-run in this session.
- Migration `0022_payment_declines` applies, reverts to `0021_churn_risk` and
  re-applies cleanly on a scratch Postgres 16 database.
- Phase 65 added decline classification/policy, webhook reason persistence,
  recovery reporting, class-aware dunning copy and copilot/UI exposure; the
  suite grew from 475 to 527 tests.

### Phase 66 update (measured, 2026-12-03)

- Backend: **546 tests passed**, `ruff` clean, `mypy` clean (127 source
  files), coverage **94.45%** against the 92% gate (measured locally).
- Frontend: **32 vitest tests passed**, `tsc -b` clean. `vite build` was not
  re-run in this session.
- Migration `0023_plan_change_history` applies, reverts to
  `0022_payment_declines` and re-applies cleanly on a scratch Postgres 16
  database.
- Phase 66 added durable plan-change history, forecast plan-change windows and
  a gated run-rate scenario, and a Brier-score backtest of the
  dunning-recovery input; the suite grew from 527 to 546 tests.

### Phase 67 update (measured, 2026-12-03)

- Backend: **556 tests passed**, `ruff` clean, `mypy` clean (129 source
  files), coverage **94.59%** against the 92% gate (measured locally).
- Frontend: **34 vitest tests passed**, `tsc -b` clean. `vite build` was not
  re-run in this session.
- Migration `0024_copilot_actions` applies, reverts to
  `0023_plan_change_history` and re-applies cleanly on a scratch Postgres 16
  database.
- Phase 67 added human-confirmed pause/resume proposals with a recorded
  proposer, decider, arguments and result; the suite grew from 546 to 556
  tests.

### Phase 68 update (measured, 2026-12-04)

- Backend: **572 tests passed**, `ruff` clean, `mypy` clean (131 source
  files), coverage **94.70%** against the 92% gate (measured locally).
- Frontend: **37 vitest tests passed**, `tsc -b` clean. `vite build` was not
  re-run in this session.
- Migration `0025_usage_pricing` applies, reverts to `0024_copilot_actions`
  and re-applies cleanly on a scratch Postgres 16 database.
- Phase 68 added per-metric usage prices with a free allowance, arrears
  invoicing at period close with per-window idempotency, typed invoices and
  invoice lines, an estimate endpoint and admin/customer UI; the suite grew
  from 556 to 572 tests.

### Phase 69 update (measured, 2026-12-04)

- Backend: **579 tests passed**, `ruff` clean, `mypy` clean (132 source
  files), coverage **94.68%** against the 92% gate (measured locally).
- Frontend: **38 vitest tests passed**, `tsc -b` clean. `vite build` was not
  re-run in this session.
- No migration; the evaluation reads existing snapshots and subscriptions.
- Phase 69 added a time-split churn-model evaluation with a label derived from
  subscription lifetimes, a deterministic in-process logistic regression, a
  precision@k comparison against the Phase 64 rule, sample/class guards and an
  admin report that always states `served: false`; the suite grew from 572 to
  579 tests.

### Phase 70 update (measured, 2026-12-04)

- Backend: **586 tests passed**, `ruff` clean, `mypy` clean (134 source
  files), coverage **94.83%** against the 92% gate (measured locally).
- Frontend: **41 vitest tests passed**, `tsc -b` clean. `vite build` was not
  re-run in this session.
- Migration `0026_churn_evaluation_runs` applied, reverted to
  `0025_usage_pricing`, and re-applied on a scratch database.
- Phase 70 added immutable evaluation runs with the full report, day-level
  coverage and train/test drift warnings, one terminal admin review per run
  (`promote` only on a sufficient run that beat the rule), staff read access and
  admin-only review, role-aware UI controls, and two counters. A review never
  flips `served`; the Phase 64 rule is still the live score. The suite grew
  from 579 to 586 backend tests and from 38 to 41 frontend tests.
- Honest gaps: no scheduler or alerting, drift is a blunt threshold rather than
  a statistical test, coverage is day-level (not per-customer completeness), a
  review cannot be amended, and there is still no model artifact or production
  telemetry.

### Phase 71 update (measured, 2026-12-05)

- Backend: **592 tests passed**, `ruff` clean, `mypy` clean (134 source
  files), coverage **94.82%** against the 92% gate (measured locally).
- Frontend: **41 vitest tests passed**, `tsc -b` clean. `vite build` was not
  re-run in this session.
- No migration; the phase reads existing snapshots, subscriptions, runs and
  reviews. `promtool check rules` accepts the alert file (22 rules).
- Phase 71 schedules the evaluation from the worker at most once per UTC day
  (`CHURN_EVALUATION_DAILY_ENABLED`), measures coverage per customer-day rather
  than only per day, reports churn-rate and mean-score significance tests with
  effect-size gates, exposes the latest run and review backlog as Prometheus
  gauges, and adds a `brightloop-intelligence` alert group. Pre-Phase-71 runs
  stay readable: the new fields are nullable and the UI shows `n/a`.
- Honest gaps: the once-per-day check is not a database constraint (one worker
  is assumed), the p-values are normal approximations without a
  multiple-comparison correction, customer-day coverage still infers pauses
  from timestamps, the alerts are informational and depend on the scrape, a
  review cannot be amended, and the model is still not served. There is still
  no production telemetry or evidence of retention lift.

### Phase 72 update (measured, 2026-12-06)

- Backend: **599 tests passed**, `ruff` clean, `mypy` clean (134 source
  files), coverage **94.24%** against the 92% gate (measured locally, full
  suite with `--cov=app`).
- Frontend: **42 vitest tests passed**, `tsc -b` clean.
- Migrations `0027_churn_eval_day_locks`, `0028_audit_churn_eval` and
  `0029_review_amendments` applied, reverted to `0026_churn_evaluation_runs`,
  and re-applied on the `brightloop_mig_check` scratch database. Both new
  tables and both audit triggers are present.
- Phase 72 closes four documented gaps: the worker now claims the UTC day in
  `churn_evaluation_day_locks` inside the run transaction, so two replicas
  cannot both store a run; drift uses a two-sided Fisher exact test for the
  churn-rate table (pooled z fallback above 5,000 rows), Welch's t-test for the
  mean score, and Holm-adjusted p-values for the decision; the run and review
  tables are in `AUDITED_TABLES`; and an admin can append a correction to a
  review without editing the original. The UI shows raw and adjusted
  p-values, the effective decision, the review/amendment history and
  amend controls.
- Honest gaps that remain: the model is still not served (`served` is always
  false), customer-day coverage still infers pauses from timestamps, the full
  report is still duplicated into headline columns, amendments are not
  separately audited (the amendment row is the record), and there is still no
  production telemetry or evidence of retention lift.

### Phase 73 update (measured, 2026-12-06)

- Backend: **603 backend tests passed**, `ruff` clean, `mypy`
  clean (134 source files), coverage **94.64%** against the 92%
  gate (measured locally, full suite with `--cov=app`).
- Frontend: no production code changed in this phase; the last recorded run is
  **42 vitest tests passed**, `tsc -b` clean.
- Migration `0030_usage_period_cursor` applied, reverted to
  `0029_review_amendments`, and re-applied on the `brightloop_mig_check`
  scratch database; `subscriptions.usage_period_start` is present and
  backfilled to `COALESCE(current_period_start, created_at)`.
- Phase 73 fixes the recurring-billing correctness gaps: a mid-period plan
  change now closes the old-plan usage segment at the change instant under the
  old prices, then starts a new segment under the new plan; scheduled
  cancellation, immediate cancellation, renewal and resume all close the
  cursor exactly once; the worker closes the final usage window of a
  subscription paused forever; and a quantity-only change now writes a
  `subscription_plan_changes` row (it previously changed the column with no
  history).
- Honest gaps that remain: usage is still linear (no tiers, commitments or
  overage bands), a segment that had no billable usage is closed without a row
  so backdated events after the close are not picked up, there is no rollup
  table, and the model/churn/audit/observability gaps from Phase 72 are
  unchanged.

### Phase 74 update (measured, 2026-12-06)

- Backend: **608 backend tests passed**, `ruff` clean, `mypy`
  clean (135 source files), coverage **94.66%**
  against the 92% gate (measured locally, full suite with `--cov=app`).
- Frontend: no production code changed in this phase; the last recorded run is
  **42 vitest tests passed**, `tsc -b` clean.
- Migration `0031_invoice_immutability` applied, reverted to
  `0030_usage_period_cursor`, and re-applied on the `brightloop_mig_check`
  scratch database; `invoices_immutable` and
  `invoice_line_items_immutable` are present after each upgrade and absent
  after the downgrade.
- Phase 74 closes the documented "application-enforced snapshot" gap: a direct
  `UPDATE invoices SET total_minor = ...` or `DELETE` now fails in the
  database, line items cannot be edited or removed, and the snapshot can only
  be rewritten by the GDPR erasure path, which sets
  `app.invoice_snapshot_erasure` for one transaction. Payment, refund, void and
  dunning paths still work because their columns remain writable.
- Honest gaps that remain: `due_date` is writable because refunds and the
  dunning clock legitimately adjust it, so it is not part of the frozen
  financial identity; the trigger is bypassable by a database owner who
  disables it (the test suite does this deliberately to simulate legacy
  corruption); entitlement enforcement is limited to the webhook surface since
  Phase 75; and the model/churn/observability gaps are unchanged.

### Phase 75 update (measured, 2026-12-07)

- Backend: **615 backend tests passed**, `ruff` clean, `mypy`
  clean (**135** source files), coverage **94.79%**
  against the 92% gate (measured locally, full suite with `--cov=app`).
- Frontend: no production code changed in this phase; the last recorded run is
  **42 vitest tests passed**, `tsc -b` clean.
- No migration: the feature tables already existed; this phase adds
  enforcement, not schema.
- Phase 75 closes the "entitlements are descriptive" gap on one surface:
  `POST /api/v1/webhook-endpoints` now enforces a declared `webhooks` limit
  (including zero and unlimited), counts inactive endpoints, checks the
  customer's plan even when staff act for them, and never deletes existing
  endpoints on a downgrade.
- Honest gaps that remain: only the webhook surface is enforced; an absent
  feature key means uncapped at enforcement (legacy policy), which differs from
  the resolver's "absence means not granted"; limits are count-based and do not
  reset per period; and the model/churn/audit-retention/observability gaps are
  unchanged.

### Phase 76 update (measured, 2026-12-08)

- Backend: **645 backend tests passed** (30 new), `ruff` clean, `mypy`
  clean (**135** source files), coverage **94.90%** against the 92% gate
  (measured locally, full suite with `--cov=app`).
- Frontend: **42 vitest tests passed**; `tsc -b` and `vite build` succeed;
  **20 Playwright e2e tests passed** against a freshly migrated and seeded
  `brightloop_e2e` database (including the timestamped mock webhook helper).
- Migration `0032_invoice_period_uniqueness` applied, reverted to
  `0031_invoice_immutability`, and re-applied on the `brightloop_mig_check`
  scratch database; partial unique index
  `uq_invoices_subscription_period` is present after each upgrade and absent
  after the downgrade.
- Phase 76 fixes the Sprint 1 P0 financial/security defects: discounts are
  re-checked for active/expiry/cap on every invoice and the redemption counter
  is an atomic conditional update; zero-total invoices settle at issuance and
  emit `invoice.paid`; recurring invoices are unique per subscription period
  at the schema level; a plan change bills old-plan usage, mutates the plan,
  and only then issues the proration invoice so its snapshot names the new
  plan; trial usage is free on every cancellation path; dunning bills open
  usage before expiry; refunds are capped by captured payment capacity and
  re-open only when no succeeded payment remains; `mock`/`chaos` gateways are
  refused in production and production requires a configured real gateway;
  SMTP uses an explicit verified TLS context; and generic/Razorpay webhooks
  require a fresh timestamp within a configurable tolerance.
- Honest gaps that remain: timestamp tolerance bounds but does not eliminate
  same-second replay (idempotency is the second layer); discount value/expiry
  are still immutable after creation; trial usage is free rather than metered
  against an allowance; duplicate-period protection is partial by document
  kind, so application paths still own usage/proration uniqueness; sandbox
  gating is a supported-code guard, not a network egress policy; only the
  webhook entitlement surface is enforced (Phase 75); and the model/churn/
  audit-retention/observability gaps from Phases 72-74 are unchanged.

### Phase 79 update (measured, 2026-12-21)

- Backend: **730 tests passed**, coverage **94.73%** (10,260 statements, 541
  missed) against the 92% gate, `ruff` and `mypy` (151 files) clean.
- Frontend: **64 vitest tests passed** across 10 files; `tsc --noEmit` clean;
  `npm run build` succeeds.
- Migrations `0038`–`0041` upgrade to `0041_audit_users_webhooks`, downgrade to
  `0037_variant_inventory`, and re-upgrade cleanly on a disposable database.
- Scale benchmark on `brightloop_scale` (10,000 subscriptions, 20,000
  invoices): dashboard p95 14.06 ms, invoice list p95 7.17 ms, AR aging p95
  7.08 ms, all under the 2,000 ms p95 SLA.
- Honest gaps that remain for Sprint 3: gateway adapters (`charge_saved_method`,
  `refund_payment`) are verified with recorded HTTP transports rather than a
  live Stripe/Razorpay sandbox certification; attaching a payment method takes
  a client-produced gateway token (token paste), not an embedded hosted card
  element; only tokenized references and display metadata are stored, never
  PAN/CVV/bank credentials; partial refunds issue credit notes and reverse
  proportional tax but do not re-amortize the straight-line recognition
  schedule (only a full refund deletes it); revenue recognition is
  straight-line only (no usage-based or milestone recognition); the 10k
  benchmark is a single-node local service-layer measurement, not a network
  load test; CSRF protection relies on Origin/Referer checks and deliberately
  allows requests with no origin headers (non-browser clients); account lockout
  is backed by the rate-limiter store (in-process by default, Redis when
  configured); keyset cursors are optional alongside kept `limit`/`offset`;
  and the earlier model/churn/audit-retention/observability gaps remain.

### Phase 80 update - Sprint 4 gates (measured, 2026-12-22)

Supersedes the Sprint 3 limitations above where noted; the historical text
is kept as the record of that phase. Full detail and scorecard:
`docs/SPRINT4_REPORT.md`.

- Backend: **780 tests passed** (exit 0; 0 skipped), coverage **94.74%**
  (11,449 statements, 602 missed) against the 92% gate; `ruff check app tests
  alembic` and `mypy app` (163 files) clean.
- Frontend: **73 vitest tests passed** across 32 suites / 12 files;
  `tsc --noEmit` clean; `npm run build` exit 0.
- E2E: **20/20 Playwright tests passed** against a freshly migrated/seeded
  `brightloop_e2e` database with a dedicated Mailpit (host port 1026).
- Migrations: fresh DB upgrades to `0046_alert_events`, `alembic check` is
  clean, downgrade to `0041_audit_users_webhooks` and re-upgrade to head are
  clean.
- Local HTTP load test (`infra/loadtest/loadtest.py`, one local uvicorn,
  seeded `brightloop_scale`, 20 workers x 30 s): 1,830 requests, 59.5 req/s,
  p50 296 / p95 614 / p99 719 ms, all HTTP 200, 0 errors - single-node
  local, not a remote or multi-replica proof.
- Live alert drill (2026-12-21, one Alertmanager + local backend): firing and
  resolved rows stored and readable; not the full compose monitoring profile,
  and there is still no paging.
- Sprint 3 caveats now resolved in code: partial refunds re-amortize the
  remaining revenue schedule prospectively; missing-origin cookie-authenticated
  unsafe requests are rejected 403; login lockout is DB-backed; CSV-only
  reconciliation now also accepts CAMT.053 and OFX/QFX; the Stripe Elements
  attach flow is feature-flagged and token paste remains the fallback; the
  churn model is served as review-gated advisory `model_details` with the rule
  still primary; future dunning recoveries are measurable with a persisted
  holdout; alert notifications have an authenticated webhook receiver.
- Still user-gated or product decisions: live Stripe/Razorpay sandbox
  certification and production keys (the harness prints SKIP/exit 2 without
  them); a real-browser Elements check against real Stripe.js; production
  telemetry, retention-lift evidence, an admin UI for the model lifecycle,
  auto-retraining and one-click rollback; remote/multi-replica load,
  PITR/failover, production TLS/secrets; multi-tenancy, SSO/SAML/OIDC, 2FA,
  SCIM, MT940/bank APIs, linear-only usage pricing, English-only UI and no FX;
  no PagerDuty/Slack paging or real dead-man's-switch; no retention/pruning
  job for `alert_events` or `login_lockouts` yet.

### Phase 80.1 update - Sprint 4.1 model UI, rollback, retention and optional paging (measured)

Full detail: `docs/SPRINT4_REPORT.md` addendum.

- **Closed in code**: admin churn-model lifecycle UI `/admin/churn-model`
  with review-gated one-click rollback (API + CLI `rollback`); admin alert
  log UI `/admin/alerts` with filters, offset paging, metadata and a
  `paging_enabled` indicator; worker retention for `alert_events` and
  `login_lockouts` (`RETENTION_ALERT_EVENTS_DAYS` /
  `RETENTION_LOGIN_LOCKOUTS_DAYS`, default 30, preserving pending paging and
  active/recent locks); optional durable outbound alert paging webhook
  (migration `0047_alert_paging`, `ALERT_PAGING_WEBHOOK_URL` + optional
  `ALERT_PAGING_WEBHOOK_SECRET`, worker retries/backoff/HMAC, terminal rows
  pruned; unset = log-only).
- **Verified**: frontend 78 vitest tests passed across 14 files, `tsc
  --noEmit` clean, build succeeded; Playwright **22/22** passed against a
  freshly migrated/seeded `brightloop_e2e` database with a dedicated Mailpit
  on port 1026 (`DUNNING_HOLDOUT_PERCENT=0`), including synthetic Alertmanager
  alert-log UI and model-lifecycle page smoke tests; migration
  `0047_alert_paging` round-tripped on a fresh DB with `alembic check` clean
  at head and after downgrade/re-upgrade to `0041_audit_users_webhooks`.
  Backend full suite passed **790/790** (exit 0, 0 failed/skipped) with
  **94.73%** coverage (11,662 statements, 615 missed) against the 92% gate,
  plus ruff/mypy (165 files) clean; remote CI on commit `61cb03a` (PR #47)
  passed **7/7** checks (`secrets-check`, `backend (3.12)`, `backend (3.13)`,
  `frontend`, `ml`, `infra`, `e2e`).
- **Still user-gated or open**: live paging delivery to a real pager
  provider / dead-man's-switch (only mock-transport verified); production
  telemetry and retention-lift evidence; scheduled auto-retraining;
  real-browser Stripe Elements against live test keys; live PSP sandbox
  certification (harness prints SKIP/exit 2 without keys); remote/multi-replica
  load and PITR/failover; production TLS/secrets; multi-tenancy, SSO/SAML/OIDC,
  2FA/SCIM, MT940/bank APIs, usage pricing tiers/commitments, FX, non-English
  localization, fraud/chargeback ML, ML retry timing. Outbound paging is a
  generic operator-configured signed webhook, not PagerDuty/Slack vendor
  certification.
