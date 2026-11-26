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
HMAC-authenticated webhooks), staff-recorded refunds as credit notes
with FIFO allocation, CSV bank-statement reconciliation with
deterministic matching, MRR/revenue/receivables analytics, an admin
portal and a customer portal (React), a one-command Docker demo stack,
Prometheus metrics with a read-only ledger invariant check,
immutable invoice snapshots rendered to deterministic PDFs, an API-wide
`Idempotency-Key` contract, and an ops runbook. Money is integer minor
units with ISO 4217 codes everywhere; there are no floats in the money
path.

## Explicit non-goals (never claimed, not built)

- **No real money movement.** No gateway is wired to a production
  account. Razorpay and Stripe are both integrated against their Payment
  Links APIs (DECISIONS-027, DECISIONS-033) and their webhook signatures
  are verified with the real HMAC contracts, but neither adapter has been
  exercised with live API keys. The mock gateway is the checkout used in
  demos and tests. No card data ever reaches this application: checkout
  happens on the gateway's hosted page.
- **No gateway-side refunds.** Refunds are staff-recorded credit notes
  with FIFO allocation against payments (DECISIONS-028). The platform
  never calls a gateway to reverse a charge; "refund" here means the
  ledger operation, not a money transfer.
- **No bank-statement format translation.** Reconciliation imports a
  documented CSV contract only. MT940, CAMT.053, and OFX are out of
  scope; there is no bank API integration.
- **No ML features in the product.** `ml/` contains an exported-features
  script and a churn-training baseline scaffold (Phase 9), but nothing
  in `ml/` is wired into the API, the worker, or the UI, and no model
  artifact is served. It is scaffolding, not a feature.
- **No multi-tenant hardening, SSO, or 2FA.** One deployment serves one
  organization; roles are `admin | staff | customer` enforced
  server-side. There is no SAML/OIDC, no TOTP/WebAuthn, no SCIM.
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
  `METRICS_SCRAPE_TOKEN` bearer token. Alert rules ship with Phase 26
  (`infra/monitoring/alerts.yml`); Phase 57 made delivery real and
  env-gated: with `ALERT_EMAIL_TO` + `ALERT_SMTP_SMARTHOST` set,
  Alertmanager emails FIRING/RESOLVED through a rendered template
  (proven against Mailpit). Without them the receiver is a deliberate
  no-op. No webhook/PagerDuty receiver ships, and the per-process caveat
  stands.
- **The dunning ladder is reminder-based, not gateway-retry-based.**
  Failed gateway charges are not re-attempted automatically (no stored
  payment methods to charge); the ladder notifies the customer
  (`DUNNING_SCHEDULE_DAYS=0,3,7,10`) and expires the subscription on the
  final step. Real automated card retries need gateway-side subscription
  features.
- **The billing worker is a single APScheduler process** with no leader
  election. The cycle itself is now guarded by
  `pg_try_advisory_xact_lock` (Phase 56): a second worker or an
  admin-triggered run finds the lock held and returns
  `skipped_locked` instead of double-issuing. The advisory lock is
  process-local to PostgreSQL, so it is real protection, but the
  deployment still runs exactly one worker and has no autoscaling story.
- **Backups are scheduled logical dumps; disaster recovery is manual.**
  The `backup` service (compose profile `backups`) runs `pg_dump` on an
  interval into a local volume with retention + sha256 manifests
  (DECISIONS-034); `docs/BACKUPS.md` holds the restore runbook and the
  drill (restoration verified end to end against the seeded demo
  database). No WAL archiving / point-in-time recovery, no automated
  failover, no blue/green or rollback story. Two copy-out rails exist: a
  checksum-verified filesystem copy (Stage D Phase 29,
  `infra/backup/offsite.sh`) whose shipped destination is a second
  location on the same Docker host, and a **client-side encrypted
  S3-compatible rail** (Phase 57, `offsite_s3.sh`): AES-256-CBC + PBKDF2
  before upload, mandatory passphrase, and an OK that requires
  download -> checksum -> decrypt -> checksum proof. The S3 rail was
  proven against an ephemeral `adobe/s3mock`, **not** a live provider
  bucket; real credentials/bucket and key custody are deployment work.
  `drill_s3.sh` is the remote restore proof.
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
  story.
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
- **Snapshot immutability is application-enforced.** No database
  trigger prevents a direct `UPDATE invoices SET billing_snapshot = ...`;
  the guarantee is that application code writes it once at issuance and
  renders only that value.
- **A late `unapplied` gateway capture is recorded, not refunded.**
  Phase 56 prevents ledger double-crediting, but reversing the excess is
  still a manual gateway/operator action; there is no automated
  gateway-side refund API call.
- **Entitlements are descriptive.** Plan features resolve from live
  subscription state, but no shipped product surface enforces them and
  there is no usage metering yet.
- **Concurrency evidence is local.** Row/advisory locks, late Payment
  Link behaviour and the stale-capture path are covered by integration
  tests and local probes, not by a multi-replica or sustained load test.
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

## Current gates (measured, 2026-11-26)

- Backend: **354 tests passed**, ruff clean, mypy clean (107 source
  files). Coverage gate 92%; the last recorded measurement is 93.52% at
  the Phase 57 close (not re-measured in Phase 59 - CI enforces the gate).
- Frontend: vitest clean, `tsc -b && vite build` clean.
- E2E: Playwright **20/20** against a freshly migrated and seeded
  `brightloop_e2e` database; the same suite is a CI job (Phase 57).
- Phase 51/52 (entitlements, outbound webhooks), Phase 56 (idempotency,
  scheduled cancellation, Payment Link hardening, deterministic invoice
  PDFs, ledger reconciliation), Phase 57 (alert delivery, encrypted S3
  backups, E2E-in-CI, Dependabot) and Phase 59 (trigger-enforced
  append-only audit log) are included.
- Fresh-database migration chain reaches `0018_audit_log`; demo seed
  leaves all nine ledger invariants at zero; a live Uvicorn probe
  returned `bl_ledger_invariant_violations_total 0`.
- Phase 59 audit evidence: the migration was applied to
  `brightloop_e2e`; `pg_trigger` shows 17 audit triggers; direct
  `UPDATE`/`DELETE`/`TRUNCATE` probes each raised
  `audit_logs is append-only: ... is forbidden` and left no probe row.
- Phase 57 infra evidence: a synthetic alert produced real Mailpit
  FIRING **and** RESOLVED emails; an encrypted S3 round trip +
  `drill_s3.sh` passed against `adobe/s3mock`. Neither proves a live
  provider account.
- The Actions tab is the authority for CI; a green local run is not
  claimed as a green workflow run.
