# PSP sandbox certification runbook (Sprint 4)

This document separates **what is implemented and tested in this repository**
from **what can only be proven against real payment-provider sandbox
accounts**. Nothing in the second category is claimed as done.

## Honest status at a glance

| Area | Status in this repo | Needs from you |
| --- | --- | --- |
| Stripe adapter (`StripeGateway`): Payment Links, saved-method charge, refund | Implemented; tested with `httpx.MockTransport` (`tests/test_gateways_stripe.py`, `tests/test_webhook_stripe_flow.py`, `tests/test_sprint3_gateway_methods.py`) | Stripe **test-mode** keys |
| Razorpay adapter (`RazorpayGateway`): Payment Links, saved-method charge, refund | Implemented; tested with `httpx.MockTransport` (`tests/test_gateways_razorpay.py`, `tests/test_webhook_razorpay_flow.py`) | Razorpay **test-mode** keys |
| Webhook authentication (`Stripe-Signature`, `X-Razorpay-Signature` + timestamp window) | Implemented and tested against synthetic signed payloads | Real dashboard webhook deliveries to a public URL |
| Saved-method attach: Stripe Elements card form | Implemented (Sprint 4): `GET /api/v1/payment-methods/config` enables it when both `STRIPE_PUBLISHABLE_KEY` (`pk_...`) and `STRIPE_SECRET_KEY` are set; frontend loads Stripe.js v3, creates a PaymentMethod client-side and posts only `pm_...`; falls back to token paste otherwise. Covered by `frontend/src/lib/stripe.test.ts` and `CustomerPaymentMethodsStripe.test.tsx` with a mocked Stripe.js | A real `pk_test_...`/`sk_test_...` pair and a browser check with test cards |
| Read-only credential harness (`infra/psp/verify_sandbox.py`) | Implemented; logic tested with a fake HTTP getter (`tests/test_sprint4_psp_harness.py`) | Keys to run it against Stripe/Razorpay |
| **Live sandbox run + evidence** | **NOT RUN** - no provider sandbox accounts or keys were available on this host. Exit code 2 (`SKIP`) is the expected result without keys; it is not a pass. | Complete the runbook below and record the evidence |

PCI-DSS note: the platform never accepts or stores raw card data; it stores
gateway tokens only. Using hosted provider fields (Stripe Elements) keeps card
data with the provider. Your own PCI-SAQ scope, KYC and provider onboarding
are still yours to complete; this codebase cannot certify them.

## 1. Credentials and configuration

Set these in `infra/.env` (never commit real keys). `.env.example` and
`infra/prod.env.example` list every variable.

| Variable | Example | Notes |
| --- | --- | --- |
| `GATEWAY_DEFAULT` | `stripe` or `razorpay` | Production refuses `mock`/`chaos` and requires that gateway's keys. |
| `APP_ENV` | `production` | Forces secure cookies and production checks. Use `development` only for a local sandbox stack. |
| `STRIPE_SECRET_KEY` | `sk_test_...` | Server-side only. |
| `STRIPE_PUBLISHABLE_KEY` | `pk_test_...` | Non-secret; exposed to signed-in users by `GET /api/v1/payment-methods/config`. Must start with `pk_` or the app refuses to start. |
| `STRIPE_WEBHOOK_SECRET` | `whsec_...` | From the Stripe dashboard webhook endpoint; required for webhook auth and for `StripeGateway.create_intent`. |
| `RAZORPAY_KEY_ID` | `rzp_test_...` | Key id. |
| `RAZORPAY_KEY_SECRET` | secret | Server-side only. |
| `RAZORPAY_WEBHOOK_SECRET` | secret you set in the Razorpay dashboard | Used for `X-Razorpay-Signature`. |

Rules enforced by the app:

- `APP_ENV=production` requires `GATEWAY_DEFAULT` to be `razorpay` or `stripe`
  with that gateway's keys present (fail-closed at boot).
- `STRIPE_PUBLISHABLE_KEY` must begin with `pk_`; pasting a secret key there
  fails startup instead of shipping it to browsers.
- The Stripe Elements form appears only when **both** the Stripe publishable
  key and secret key are configured; otherwise the portal keeps the
  token-paste form (no third-party script is loaded).

## 2. Run the read-only harness

From the repository root:

```bash
python infra/psp/verify_sandbox.py --gateway all --env-file infra/.env
```

What it does:

- Reads the six variables above (process environment overrides `--env-file`).
- `SKIP` (exit code 2) when a gateway's keys are missing - nothing is faked.
- Checks key-prefix mode agreement and refuses live keys unless
  `--allow-live` is passed.
- Makes exactly one read-only request per configured gateway:
  - Stripe: `GET https://api.stripe.com/v1/balance` with the secret key;
    expects `object: "balance"` and `livemode` to match the key mode.
  - Razorpay: `GET https://api.razorpay.com/v1/payments?count=1` with basic
    auth; expects `entity: "collection"`.
- Never prints a secret key and never creates charges, orders, links, refunds
  or webhooks.

`--json` emits machine-readable results. Exit codes: `0` all PASS, `1` any
FAIL, `2` no FAIL but something SKIPped.

The harness logic itself is tested offline by `tests/test_sprint4_psp_harness.py`
(fake getter; covers SKIP/PASS/FAIL, mode mismatches, live refusal, HTTP and
transport failures, env-file precedence, exit codes and JSON output). That
test run is not a provider certification.

## 3. Wire provider webhooks (test mode)

The backend route accepts the raw body and authenticates it from the gateway's
own headers; no session cookie is involved.

### Stripe

- Endpoint URL: `https://<your-public-host>/api/v1/webhooks/stripe`
- Events: `checkout.session.completed`, `checkout.session.expired`
- Signing secret: copy the endpoint's `whsec_...` into
  `STRIPE_WEBHOOK_SECRET`.
- Reference rule: the session's `payment_link` must equal the Payment Link id
  stored at checkout; `amount_total` must match. Mismatches are rejected and
  counted as `bl_webhooks_total{gateway="stripe",result="rejected"}`.

### Razorpay

- Endpoint URL: `https://<your-public-host>/api/v1/webhooks/razorpay`
- Events: `payment_link.paid`, `payment_link.expired`, `payment.captured`,
  `payment.failed`
- Webhook secret: set it in the Razorpay dashboard and copy the same value
  into `RAZORPAY_WEBHOOK_SECRET`.
- Required headers: `X-Razorpay-Signature` (HMAC-SHA256 of the raw body) and
  `X-Razorpay-Timestamp` (checked against the replay window).

## 4. Sandbox exercise checklist

Record date, gateway, mode, result and evidence (dashboard id, payment id,
screenshot/log path) for each item. Leave items blank until actually run.

| # | Check | Stripe | Razorpay |
| --- | --- | --- | --- |
| 1 | `verify_sandbox.py` prints `[PASS]` for the gateway (test keys) | [ ] | [ ] |
| 2 | Provider dashboard webhook endpoint shows successful test delivery | [ ] | [ ] |
| 3 | Checkout via Payment Link with test card completes; invoice becomes `paid`; payment row recorded once | [ ] | [ ] |
| 4 | Signed webhook for the same checkout returns 200; a replay is idempotent (no second payment) | [ ] | [ ] |
| 5 | Tampered signature/body rejected (401/400) and counted in `bl_webhooks_total{result="rejected"}` | [ ] | [ ] |
| 6 | Stripe Elements: portal shows secure card form, saves a `pm_...` method, sets default (Stripe only; Razorpay uses token paste) | [ ] | n/a |
| 7 | With Elements disabled/unconfigured, portal shows token-paste fallback and loads no Stripe.js | [ ] | n/a |
| 8 | Saved-method charge (dunning retry / auto-charge) uses the stored token with an idempotency key | [ ] | [ ] |
| 9 | Refund through the app (full and partial) succeeds in test mode; refund id and amount recorded | [ ] | [ ] |
| 10 | Expired/failed checkout marks the payment failed and records decline code/message where the provider supplies one | [ ] | [ ] |
| 11 | Metrics/audit: `bl_payments_total`, `bl_webhooks_total`, `bl_ledger_invariant_violations_total` = 0 | [ ] | [ ] |
| 12 | Live keys: re-run harness with `--allow-live` only after sandbox sign-off and operational approval | [ ] | [ ] |

Do not put real card numbers into the app; use the provider's documented test
cards/tokens in the provider's hosted UI or Stripe's Card Element.

## 5. Recording evidence honestly

When a run is completed, append a dated entry here (or in the sprint report)
with:

- commit hash and `APP_ENV`/`GATEWAY_DEFAULT`;
- `verify_sandbox.py --json` output (it contains no secrets);
- provider dashboard webhook delivery ids and test payment ids;
- any item above that failed or was not exercised.

Until such an entry exists, the correct description is: **PSP adapters and
harnesses are implemented and tested against mocks/synthetic signatures; live
sandbox certification is pending user-provided provider test keys.**

## 6. Explicitly out of scope for this repo

- PCI-DSS assessment/attestation, provider KYC/onboarding, and live-mode
  approval.
- Provider-side recurring mandate registration rules (for example India
  e-mandate/card-tokenisation rules) beyond what the hosted flows collect.
- Real network webhook delivery from the provider to a public deployment;
  only the backend receiver and its tests live here.
- Payouts, settlement reports and chargeback dispute handling.
