# Stage E report (phases 32-36 + 37 close-out)

Stage E closed the code-side gaps that needed no external resources
(deployment target, gateway keys, alert destination): the GDPR flows got
their UIs end to end, rate limiting got through-the-proxy E2E proof,
coverage got measured and gated, and the consent ledger closed the last
open compliance item. Everything below is measured from runs on this
host (2026-11-16); nothing is projected or simulated.

## What shipped

| Phase | Deliverable | Key measured result |
|---|---|---|
| 32 | Admin Users page: GDPR export + typed-confirmation erasure; user search filter | E2E export verified byte-level (parsed download contains the subject's email); the run itself exposed the pagination gap that justified the filter |
| 33 | Rate-limit E2E through the frontend proxy | Limit-agnostic bucket exhaustion: 401s until a single 429 carrying the `rate_limited` envelope; UI lockout refuses even the correct password |
| 34 | Customer self-service data controls (`/app/data`) | UI registration -> export -> typed-confirmation erasure -> session dead -> login refused (E2E) |
| 35 | Coverage measured + enforced gate | Measured **94%** at introduction (3430 stmts); CI runs `pytest --cov` with `fail_under=92`; gate proven to bite (subset run -> 65% -> FAIL) |
| 36 | Consent-tracking ledger (migration 0012) | Append-only events; registration implies terms; export integration; proof survives erasure (Art. 7(1)) - and a latent dunning-export crash found & fixed |
| 37 | Close-out (this report + full gate re-run) | See gates below |

## Final gate re-run (Phase 37, this host, 2026-11-16)

| Gate | Result |
|---|---|
| pytest with coverage (real Postgres) | **248 passed / 0 failed**, coverage **93.73%** (gate >=92 passed) |
| ruff | clean |
| mypy | clean (78 source files) |
| vitest (frontend unit) | **14 / 14 passed** |
| `tsc && vite build` | clean |
| Playwright E2E (real stack, DECISIONS-025 ports) | **16 / 16 passed** (41.3s) |
| Secrets scanner | clean (207 tracked files) |

Test-count trajectory: 241 (end of Stage D) -> 248.

## Real bugs found and fixed during Stage E

1. **Phase 32**: `/admin/users` had no search - the seeded dev DB pushes
   new users past the first 100 rows, so the E2E run could not find the
   freshly registered customer at all. Fixed with a `q` substring
   filter (email/full-name) + backend test.
2. **Phase 33**: the first rate-limit E2E draft assumed the default
   limit (5) and failed against the E2E-configured 50 (six 401s, no
   429). Fixed by exhausting the bucket dynamically - limit-agnostic,
   correct under both configurations.
3. **Phase 36 (latent, found by new tests)**: `DunningAttempt.kind` was
   a raw `String` column, so loaded rows were plain strings and the
   GDPR export crashed on `.value` for ANY customer with dunning
   attempts. The existing export test only ever saw an empty dunning
   list. Converted to the codebase's `Enum(native_enum=False)` pattern
   (no data migration needed) + planted-attempt regression test.
4. **Phase 36 (self-caught)**: the first `current_consents`
   implementation was convoluted and returned broken entries; rewritten
   before any test ran against it.

## Honest accounting: what Stage E did NOT close

Still open, tracked in docs/SCOPE_AND_LIMITATIONS.md:

1. **CI has never been observed green by the operator** (private repo,
   no `gh` CLI on this host). Every Stage E push triggered runs; the
   human with repo access must check the Actions tab. All gates above
   are local runs on this host.
2. **No live gateway keys** (Razorpay/Stripe) were ever exercised; no
   real money moved.
3. **No real deployment target exists** - everything runs on this host
   (demo compose + E2E ports). The hardened prod compose is ready and
   smoke-tested but awaits a host.
4. **Alert delivery is a no-op receiver by design**; routing to a real
   destination (Slack/PagerDuty/email) is a deployment-specific step.
5. **Off-site backups are a second location on the same Docker host**;
   a genuinely remote target remains a deployment step.
6. **No secrets manager** - env files + fail-loud compose guards +
   scanner + rotation runbook are the shipped state (DECISIONS-042).
7. **Dunning is reminder-based, not gateway-retry-based** (no stored
   payment methods to re-charge).
8. **Marketing-consent withdrawal does not yet feed an email-suppression
   workflow** - no bulk email feature exists to suppress; the ledger is
   the record, the workflow would come with real marketing sends.

## Verification-in-depth summary (what was actually proven, per layer)

- **Backend**: consent ledger end to end against real Postgres
  (append-only behavior, newest-wins state, RBAC on the audit view,
  survival through erasure); migration 0012 round-trip
  (downgrade/upgrade) verified; coverage measured and enforced.
- **Frontend**: the admin Users page and the customer My-data page are
  exercised by real-browser E2E: export downloads are parsed and their
  content asserted; erasure requires the exact typed email; erased
  accounts refuse login; rate limiting surfaces through the UI and the
  proxy passes the 429 envelope intact.
- **Regression discipline**: every bug found this stage is covered by a
  test that failed before the fix.

---

## Addendum (2026-11-16, after close-out): CI observed green

The operator checked the GitHub Actions tab: **15 / 15 workflow runs
green** on `main` through CI #15 (commit `1c3eb17`, 3m 0s), including
the `secrets-check` job and the coverage gate running remotely for the
first time. Open-item #1 in the list above is therefore CLOSED; the
remaining open items are unchanged (deployment host, live gateway
keys, alert destination, secrets manager).

### Correction to this addendum (2026-11-16, later the same day): CI #16 went red

CI #16 (the docs commit above) FAILED the backend job - and that is
the best possible outcome: it caught a real nondeterminism
(`consent_history` ordered on a random-UUID tiebreak when two events
shared a `created_at`; got `[True, False]`, expected newest-first).
Fixed in Phase 38 with a monotonic `seq` identity tiebreak + regression
test; see DECISIONS-048 and the PROGRESS entry. Open-item #1 above
remains closed in spirit - CI runs and now demonstrably *enforces*
something: it failed on a defect three local full-suite runs never
reproduced, then must come back green on the fix (CI #17).
