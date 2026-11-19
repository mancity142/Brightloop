# Third-party services: adoption register

**Status**: policy + assessment (2026-11-19). This document records which
external services Brightloop adopts, which it deliberately refuses, and
the rule used to decide. It is a decision record, not a roadmap promise:
nothing here is "adopted" until the trigger in its row is met and the
service is actually configured and exercised.

## The rule

A third-party service may be adopted only if **all** of these hold:

1. **It does not own the ledger.** Subscriptions, invoices, payments,
   refunds, credit notes and tax amounts stay in our PostgreSQL. A vendor
   may *move money* or *transport a message*; it may never be the source
   of truth for a recorded amount or state.
2. **It is never in the renewal path.** The billing cycle and dunning
   ladder must run with the vendor offline. Side effects (email, checkout
   link creation, tax lookup) are retried from our own state (outbox,
   invoice row, stored rate), never required to complete a cycle.
3. **It adds no client-side third-party code.** No CDN scripts, fonts,
   widgets or analytics tags in the SPA (DECISIONS-050). Server-to-server
   calls only.
4. **Customer data leaving the host is minimized and accountable.**
   Documented subprocessor, DPA where personal data is involved, the
   smallest payload that does the job, and an answer for erasure and exit
   (export + delete). Secrets stay in gitignored env, never in the repo
   or chat.

If a service fails any hard line, it is rejected for that role even if it
is the market leader. A vendor may be adopted for a narrower role.

## What is already integrated (facts, not intentions)

| Service | Role | Status |
|---|---|---|
| PostgreSQL 16 | system of record | self-hosted, required |
| Redis | rate limit + JWT revocation (fail-open) | optional, self-hosted |
| SMTP (Mailpit in dev) | email transport behind the outbox | adopted; dev sink only |
| Razorpay Payment Links | hosted checkout + signed webhooks | adapter built, **no live keys exercised** |
| Stripe Payment Links | hosted checkout + signed webhooks | adapter built, **no live keys exercised** |
| Prometheus + Grafana + Alertmanager | metrics, dashboards, alerts | self-hosted; Alertmanager receiver is a no-op |
| Caddy/nginx edge, Let's Encrypt | TLS termination | self-hosted; ACME not yet exercised |
| GitHub Actions | CI | adopted (required by the repo, no runtime data) |

## Register

Legend: **Adopt** = approved, do it when the trigger fires ·
**Defer** = approved in principle, not now · **Reject** = conflicts with
the rule · **Adopted** = already in the build.

### Payments (rail beneath our ledger)

| Candidate | Verdict | Reasoning / guardrails |
|---|---|---|
| Razorpay Payment Links | **Adopt** (already built) | Only creates a checkout URL and reports signed events. The invoice is ours; the webhook is idempotent on `(gateway, gateway_payment_id)`. Trigger: real test keys in `infra/.env`. |
| Stripe Payment Links | **Adopt** (already built) | Same shape; `Stripe-Signature` verified over raw bytes with a 300 s tolerance. Trigger: real test keys. |
| Paddle, Lemon Squeezy (merchant of record) | **Reject** | MoR platforms own the invoice, tax and customer relationship; revenue would live in their ledger and our numbers would be derived from a vendor feed. That contradicts principle 1 and the purpose of the product. |
| Stripe Billing / Chargebee / Recurly as the subscription engine | **Reject** | Same reason: they would replace the billing engine this platform exists to be. Their *features* are fair to study and build locally (see below). |

### Email

| Candidate | Verdict | Reasoning / guardrails |
|---|---|---|
| Any reputable SMTP provider (Amazon SES, Postmark, SendGrid) | **Adopt when domain exists** | Pure transport change: `SMTP_*` env only, no code. Required for deliverability: SPF, DKIM, DMARC. DPA + subprocessor entry because reset links and dunning notices carry personal data. Bounces/complaints are not yet processed — the outbox treats SMTP acceptance as delivery (DECISIONS-054); document that until a bounce feed exists. |
| Mailpit | **Adopted (dev only)** | Never a production sink. |

### Backup and object storage

| Candidate | Verdict | Reasoning / guardrails |
|---|---|---|
| S3-compatible object storage (AWS S3, Cloudflare R2, Backblaze B2) for off-site dumps | **Adopt now (highest-value gap)** | The shipped off-site copy is a second directory on the same host (`infra/backup/offsite.sh`). Object storage breaks that shared failure domain. Encrypt **client-side** (`age`/GPG) before upload: dumps contain PII and password hashes. Keep the sha256 manifest, lifecycle retention, and run one restore drill from the remote copy before calling it done. No application code changes. |
| Same storage for invoice PDFs / data exports | **Defer** | Only after PDF invoices exist; signed URLs must be short-lived and must not become an authorization bypass. |

### Tax

| Candidate | Verdict | Reasoning / guardrails |
|---|---|---|
| Stripe Tax / TaxJar / Avalara | **Defer; interface first** | Real value for multi-jurisdiction VAT/sales tax, but a network lookup inside invoice issuance violates principle 2, and a returned amount must be stored as a recorded fact with its provider reference and jurisdiction. Design a `TaxProvider` boundary with the current basis-point `tax_rates` as the default and manual override; adopt a vendor only when customers actually span tax jurisdictions. Never estimate a rate locally. |
| Home-grown rate table (current) | **Adopted** | Correct for a single jurisdiction; basis points, half-up integer rounding. |

### Identity and access

| Candidate | Verdict | Reasoning / guardrails |
|---|---|---|
| Auth0, Clerk, Firebase Auth, Supabase Auth | **Reject for the core** | Would replace argon2 + JWT + revocation + server-side RBAC with a vendor-owned identity store, split authorization from our `users` rows, move PII off-host, and add per-MAU cost. The platform's RBAC is a built, tested feature (DECISIONS-032). |
| WorkOS / Entra ID (OIDC/SAML) as an add-on | **Defer** | Only if an enterprise buyer requires SSO. It must map an external identity to a local `users` row and keep RBAC local; it must not become the user database. |
| GitHub OAuth for staff login | **Defer** | Convenience only; same mapping rule; no customer accounts. |

### Observability

| Candidate | Verdict | Reasoning / guardrails |
|---|---|---|
| Self-hosted GlitchTip (Sentry-compatible) | **Adopt later** | Error tracking without shipping data to a vendor. Scrub request bodies, cookies, tokens and email addresses before capture. |
| Sentry SaaS, Datadog APM | **Defer** | Only with a DPA and aggressive scrubbing; stack traces plus request context are personal data in this product. |
| Uptime monitor (UptimeRobot / Better Stack) pinging `/health` | **Adopt after public DNS** | Availability metadata only; no business data. Low risk, real value once the Oracle host is public. |
| OpenTelemetry tracing | **Defer** | No multi-service fan-out yet; structured logs + request IDs cover the current need. |

### Edge, CDN, WAF

| Candidate | Verdict | Reasoning / guardrails |
|---|---|---|
| Let's Encrypt / ACME | **Adopt at deployment** | Certificate authority only, not a data processor. Replaces the self-signed staging cert. |
| Cloudflare proxy/WAF | **Defer** | Adds a TLS-intercepting third party and requires rewriting the trusted-proxy logic (`X-Forwarded-For` is trusted only from the edge, DECISIONS-036) plus an origin certificate. Worth it only if a DDoS/WAF need is demonstrated; nginx/Caddy on Oracle is sufficient until then. If adopted: Full (strict), real-IP restore, updated trust list, privacy note. |
| Client-side CDN for fonts/assets | **Reject** | DECISIONS-050; the SPA already self-hosts Inter. |

### Data platform, queues, flags

| Candidate | Verdict | Reasoning / guardrails |
|---|---|---|
| Metabase (self-hosted) | **Defer** | Useful read-only BI over a dedicated read-only DB role. Never grant write access to the billing schema. |
| Supabase / Firebase / PlanetScale / hosted Postgres | **Reject** | Moves the ledger off the database that provides our transactions, row locks, partial unique indexes and outbox. |
| Celery / RabbitMQ / SQS | **Defer** | The single APScheduler worker plus `SKIP LOCKED` and per-row locks is concurrency-safe for this scale. A broker would add a failure mode without removing the need for DB idempotency. Revisit only for a multi-node worker. |
| LaunchDarkly / hosted feature flags | **Defer** | Env config and DB settings are sufficient; no flag currently needs targeting or audit. |

### Customer-facing embeds

| Candidate | Verdict | Reasoning / guardrails |
|---|---|---|
| Intercom / Zendesk / Crisp widgets | **Reject** | Third-party script in the authenticated portal; violates principle 3 and exposes session context to the vendor. A support email/contact form is enough. |
| Google Analytics, Hotjar, session replay | **Reject** | Same; first-party Prometheus metrics and server logs are the analytics story. |

## Feature adoption from global billing platforms (build, don't buy)

These are capabilities the large platforms have that we do **not** have.
They are worth building locally, in this order, because each is a gap in
our own product rather than a service to rent:

1. **Outbound webhooks to customers** — signed, retried from an outbox
   (the email outbox pattern generalizes). Highest integration value.
2. **Invoice PDF + a hosted, signed invoice page** — customers expect a
   document, not only JSON. Rendering is local (no vendor).
3. **Entitlements/provisioning** — a recorded access state derived from
   subscription status, so "what does this customer get?" is answerable
   without re-deriving it in every consumer.
4. **Usage-based/metered billing** — only when a real plan needs it; the
   money path must stay integer minor units and recorded facts.
5. **Tax provider boundary** — see above; adopt a vendor only after the
   boundary exists.
6. **SSO/MFA** — only against a real buyer requirement; local RBAC stays.

Deliberately **not** copied: FX conversion (we never invent a rate),
multi-tenant isolation (one deployment = one organization), and
merchant-of-record tax handling (it would hide the ledger).

## What this means this week

- **Do now**: off-site encrypted backups to S3-compatible storage and one
  restore drill. It is the only adopted change that needs no vendor keys
  in the app and closes a real single-host risk.
- **When test keys arrive**: Razorpay/Stripe checkout + webhook
  round-trip (the adapters already exist).
- **When the domain exists**: SMTP provider with SPF/DKIM/DMARC, ACME
  certificates, uptime ping.
- **Not now**: tax SaaS, SSO, Cloudflare, error-tracking SaaS, BI.
- **Never**: a vendor-owned ledger, a hosted auth core, or third-party
  client-side scripts.

## Open questions for the operator

1. Which jurisdiction(s) will customers actually be billed in? This
   decides whether a tax provider is ever needed.
2. Is an enterprise buyer likely to require SAML/SSO? This decides
   whether WorkOS is worth wiring.
3. Which object-storage vendor (S3 vs R2 vs B2)? Cost and egress differ;
   the script is vendor-neutral.
