# Sprint 3: Market-Leader Upgrades — Completion Report

Branch: `feat/sprint3-market-leader` · migrations `0038`–`0041`

Sprint 3 adds revenue recovery, executive SaaS analytics, accounting depth and
production hardening on top of the Sprint 1 and Sprint 2 invariants (integer
minor-unit money, idempotent gateway calls, row locking, immutable issued
invoices, append-only ledgers).

## Workstream 1 — Saved payment methods, auto-debit and active dunning

- **Tokenized methods.** New `payment_methods` table and `PaymentMethod` model
  (`customer_id`, `gateway`, `gateway_customer_id`, `gateway_method_id`, `brand`,
  `last4`, `exp_month`, `exp_year`, `is_default`, `status`). Only gateway tokens
  and non-sensitive display metadata are accepted or stored; the service rejects
  PAN-like tokens (12–19 digits) and the API never returns `gateway_method_id`.
  The existing manual-payment enum was renamed `PaymentMethodKind`.
- **Gateway contract.** `PaymentGateway.charge_saved_method(...)` and
  `PaymentGateway.refund_payment(...)` are implemented by the Mock, Chaos,
  Stripe and Razorpay adapters with idempotency keys.
- **Refunds hit the gateway.** `PaymentService.record_refund` calls
  `refund_payment` for gateway-captured payments using `refund:{credit_note}`
  as the idempotency key and persists `gateway_refund_id`; ledger-only refunds
  remain for manual payments.
- **Auto-debit.** Recurring invoices for customers with a default saved method
  are charged at issuance with idempotency key `inv_charge:{invoice_id}:{attempt}`
  (attempt 1 at issuance; dunning retries start at attempt 2 so they never
  collide). Charge failures do not roll back invoice issuance.
- **Active dunning retries.** `run_dunning_ladder` now attempts an automatic
  retry before each email step, stops retrying hard / do-not-retry declines
  (`stolen_card`, `do_not_honor`, …), continues on soft declines
  (`insufficient_funds`), and settles the ladder immediately on a successful
  auto-charge. The ladder is set-based (no per-invoice queries).
- **Portal.** `/app/payment-methods` lists saved cards (brand, last4, expiry),
  sets default, removes methods and attaches a new method from a gateway token.

## Workstream 2 — SaaS analytics and retention flow

- **MRR movement waterfall** (`GET /api/v1/admin/analytics/mrr-movement`):
  starting/ending MRR, New, Expansion, Contraction, Churned, Net New, ARR,
  NRR, logo churn and revenue churn by currency and date range.
- **Cohort retention matrix** (`GET /api/v1/admin/analytics/cohorts`): signup
  month vs. months 0–11 with logo and revenue retention.
- **Annual MRR fix.** Annual plans are normalized with exact integer division
  `(amount + 6) // 12` (half-up) instead of the 833-bp approximation.
- **Self-serve retention.** `POST /api/v1/subscriptions/{id}/cancellation`
  records `CancellationFeedback` (reason `too_expensive`, `missing_features`,
  `switching_competitor`, `temporary_pause`, `other` + optional text) and
  either applies the configured save action (`retention_save_action`:
  `pause_one_month` default, or `retention_discount` with
  `retention_discount_percent`) or schedules cancellation at period end.
  `GET /api/v1/subscriptions/{id}/cancellation-feedback` lists the history.
  The portal replaces one-click cancel with a retention dialog.
- **Admin UI.** `/admin/analytics` shows the MRR movement table, cohort matrix
  and revenue recognition report with CSV export.

## Workstream 3 — Credit notes and revenue recognition

- **Credit notes.** Refunds now carry `subtotal_minor`, `tax_minor`, an
  immutable `billing_snapshot`, immutable `credit_note_lines` and
  `gateway_refund_id`. Tax is reversed proportionally to the refunded share of
  the invoice. `GET /api/v1/refunds/{id}/credit-note.pdf` renders deterministic
  `CN-000001.pdf` bytes from the frozen snapshot. Database triggers reject
  `UPDATE`/`DELETE` on `refunds` and `credit_note_lines`.
- **ASC 606 / IFRS 15 schedule.** Paying a prepaid multi-month or annual
  invoice creates one `RevenueScheduleEntry` per calendar month of the service
  window; integer allocation is cumulative so the schedule sums exactly to the
  invoice total. A full refund deletes the schedule with the reopened invoice.
- **Report.** `GET /api/v1/admin/analytics/revenue-recognition` and `.csv`
  show Cash Collected vs. Recognized Revenue vs. Deferred Balance by currency
  and window. Deferred balance is `max(contract − recognized to date, 0)` per
  invoice.

## Workstream 4 — Security, audit, scale

- **Audit triggers.** `users` (redacted to `id`, `role`, `is_active`) and
  `webhook_endpoints` (secret removed, `md5` fingerprint recorded) are audited
  by database triggers.
- **Account lockout.** Five failed logins produce a 15-minute lockout (`429`),
  backed by the rate-limiter store; a successful login clears the counter.
- **CSRF.** Unsafe cookie-authenticated requests with a cross-site
  `Origin`/`Referer` are rejected with `403 csrf_origin_rejected`; requests
  without origin headers (non-browser clients, tests) remain allowed.
- **SQL aggregation.** `forecast_service.py` MRR, scheduled cancellations,
  recovery rates and recoverable exposure are aggregated in SQL instead of
  loading every subscription into Python.
- **Keyset pagination.** Invoices, payments and subscriptions accept an opaque
  `cursor` and return `X-Next-Cursor`; `limit`/`offset` remain supported.
- **Scale proof.** `app/scripts/seed_scale.py` deterministically seeds 10,000
  subscriptions / 10,002 users / 20,000 invoices / 20,000 lines / 15,618
  payments into a disposable database; `app/scripts/benchmark_scale.py`
  measures the production service-layer query paths and enforces p95 < 2000 ms.

## Measured benchmark

Database: local Dockerized PostgreSQL 16, `brightloop_scale` (fresh migration
to `0041_audit_users_webhooks`), 20 runs after 2 warm-ups.

| Query | p50 ms | p95 ms | min ms | max ms |
|---|---:|---:|---:|---:|
| Dashboard (analytics snapshot) | 12.14 | 14.06 | 10.57 | 14.66 |
| Invoice list (limit 50, newest first) | 5.73 | 7.17 | 4.83 | 7.32 |
| AR aging report | 6.19 | 7.08 | 5.12 | 7.27 |

All three queries pass the `< 2000 ms` p95 SLA by a wide margin.

## Verification

- `alembic upgrade head` on `brightloop_test`: current = `0041_audit_users_webhooks`
  (head); upgrade path `0036 → 0041` clean.
- `alembic downgrade 0037_variant_inventory` → `alembic upgrade head`:
  round-trip clean (new triggers, tables and columns dropped and restored).
- `ruff check app tests alembic`: clean.
- `mypy app`: clean (151 source files).
- `pytest -q --cov=app --cov-report=term-missing`: **730 passed**, coverage
  **94.73%** (10,260 statements, 541 missed) against the 92% gate.
- `vitest run`: 64 passed across 10 test files.
- `tsc --noEmit`: clean; `npm run build` succeeds.
- `npm run e2e` (Playwright against freshly migrated/seeded `brightloop_e2e`):
  **20 passed**.
- Scale benchmark: PASS (table above).
