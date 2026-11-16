# Stage D report (phases 26–30 + 31 close-out)

Stage D closed the post-launch-operations, revenue-protection and
compliance gaps left open by the Stage C report. Everything below is
measured from runs on this host (2026-11-16); nothing is projected or
simulated.

## What shipped

| Phase | Deliverable | Commit | Key measured result |
|---|---|---|---|
| 26 | Alerting: domain counters, DB gauges, 8 Prometheus rules, Alertmanager | (see `git log`) | Live: `up`=1, `bl_db_invoices_past_due`=7103, `ALERTS` firing on real data; 2 real bugs found & fixed |
| 27 | Dunning ladder: `0,3,7,10` reminders → final notice → auto-suspension; admin API; migration 0011 | (see `git log`) | 6 integration tests incl. full ladder → suspension, payment-mid-ladder recovery; DB caught the `(invoice_id, kind)` constraint design bug |
| 28 | GDPR tooling: personal-data export, anonymizing erasure + session revocation, reset-token retention | (see `git log`) | 7 tests; erasure keeps financial records but kills sessions; EmailStr bug caught & fixed |
| 29 | Off-site backups: checksum-verified copy-out with status file + corrupt-dump guard | (see `git log`) | Drill executed: destination sha256 verified independently on host; planted corrupt dump refused (exit 1, nothing copied) |
| 30 | Secrets handling: repo secrets scanner as first CI job + rotation runbook | (see `git log`) | 195 files clean; planted secret detected live (exit 1) then reverted |
| 31 | Close-out (this report + full gate re-run) | — | See gates below |

## Final gate re-run (Phase 31, this host, 2026-11-16)

| Gate | Result |
|---|---|
| pytest (backend, real Postgres) | **241 passed / 0 failed / 0 skipped** |
| ruff | clean |
| mypy | clean (74 source files) |
| vitest (frontend unit) | **12 / 12 passed** |
| `tsc && vite build` | clean |
| Playwright E2E (real stack, DECISIONS-025 ports) | **11 / 11 passed** (26.3s) |

Test-count trajectory: 219 (end of Stage C) → 227 → 234 → 241.

**Correction**: the Phase 27 record said "233"; the true count at that
commit was 234 (verified by collection). Recorded in DECISIONS-040
because measured numbers must be right.

## Real bugs found and fixed during Stage D (all caught by live verification or tests, not review)

1. **Phase 26**: `handle_validation_error` embedded raw request `bytes`
   → 500 instead of 422 on content-type-less bodies. Fixed
   (`_jsonable`), verified live (422), 2 regression tests.
2. **Phase 26**: missing trailing newline in the domain-counter
   exposition glued the next HELP line onto a sample line → Prometheus
   rejected the whole scrape (`up == 0`). Found by the new
   `BrightloopBackendDown` alert itself going pending. Fixed +
   regression test; `up` back to 1.
3. **Phase 27**: the initial dunning unique constraint
   `(invoice_id, kind)` collided because the schedule legitimately
   repeats `reminder`. Redesigned to `(invoice_id, attempt_number)` in
   model, migration and skip-check; the failing test is the regression.
4. **Phase 28**: the anonymized placeholder email failed pydantic's
   `EmailStr` on `GET /admin/users` (email-validator rejects every
   special-use TLD). `erased.example.com` chosen, reasoning commented
   in code.

## Honest accounting: what Stage D did NOT close

Still open, tracked in `docs/SCOPE_AND_LIMITATIONS.md`:

1. **CI has never been observed green by the operator** (private repo,
   no `gh` CLI on this host). Fresh runs were triggered by every Stage D
   push; the human with repo access must check the Actions tab. All
   gates above are local runs on this host.
2. **No live gateway keys** (Razorpay/Stripe) were ever exercised; no
   real money moved.
3. **Alert delivery is a no-op receiver by design** - rules fire in
   Prometheus/Grafana; routing to Slack/PagerDuty/email is a
   deployment-specific manual step documented in
   `infra/monitoring/alertmanager.yml` and OPERATIONS.md.
4. **The off-site backup destination is a second location on the same
   Docker host**; a genuinely remote target (NFS/SMB mount or
   rclone/S3 push) remains a deployment step.
5. **No secrets manager** - env files + fail-loud compose guards +
   scanner + rotation runbook are the shipped state (DECISIONS-042).
6. **Dunning is reminder-based, not gateway-retry-based** - no stored
   payment methods exist to re-charge automatically.
7. GDPR tooling is API-only: no admin UI, no consent-tracking ledger.

## Verification-in-depth summary (what was actually proven, per layer)

- **Unit + integration (pytest 241)**: dunning ladder end-to-end against
  real Postgres (suspension, recovery, idempotency, broken-sender
  flagging); GDPR export isolation (no cross-customer leakage),
  erasure with session revocation and retained-but-anonymized
  financial rows; retention purge; counter/exposition format
  regression; error-format regression (422 not 500).
- **Live stack**: alerting chain verified end-to-end (bad webhook →
  Prometheus series → alert evaluation); off-site backup drill with
  host-independent checksum verification and a negative test (corrupt
  dump refused); secrets scanner proven by planted-secret detection.
- **Frontend**: vitest + build + real-browser E2E through the API and
  admin pages.
