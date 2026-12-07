# Entity-relationship diagram

All tables in the PostgreSQL schema (migrations `0001`–`0010`), rendered
with Mermaid. Every monetary column (`*_minor`) is an integer in minor
units; every money value carries a 3-letter ISO 4217 `currency` column
next to it. Composite keys do not exist: all entities are UUID-keyed
except `document_counters` (named sequences) and `password_reset_tokens`
(one active token per user, keyed by SHA-256 hash).

```mermaid
erDiagram
    users ||--o{ password_reset_tokens : "requests"
    users ||--o{ quotes : "customer"
    users ||--o{ quotes : "created_by (staff)"
    users ||--o{ subscriptions : "customer"
    users ||--o{ invoices : "customer"
    users ||--o{ payments : "customer"
    users ||--o{ payments : "recorded_by (staff)"
    users ||--o{ refunds : "customer"
    users ||--o{ refunds : "created_by (staff)"
    users ||--o{ bank_statements : "imported_by (staff)"

    products ||--o{ plans : ""
    plans ||--o{ prices : ""
    tax_rates |o--o{ subscriptions : "tax_rate_id"
    tax_rates |o--o{ quotes : "tax_rate_id"
    discounts |o--o{ subscriptions : "discount_id"
    discounts |o--o{ quotes : "discount_id"

    quotes |o--o{ subscriptions : "converted_from"
    plans ||--o{ subscriptions : "plan_id"
    prices ||--o{ subscriptions : "price_id"
    plans ||--o{ quotes : "plan_id"
    prices ||--o{ quotes : "price_id"

    subscriptions ||--o{ invoices : "RESTRICT"
    invoices ||--o{ invoice_line_items : "CASCADE"
    invoices |o--o{ payments : ""
    invoices |o--o{ refunds : ""
    invoices |o--o{ bank_statement_rows : "matched row"
    payments |o--o{ refunds : "allocated"
    payments |o--o{ bank_statement_rows : "recorded"

    bank_statements ||--o{ bank_statement_rows : "RESTRICT"

    users {
        uuid id PK
        varchar email UK "unique, indexed"
        varchar password_hash "argon2"
        varchar full_name
        enum role "admin | staff | customer"
        boolean is_active
        timestamptz created_at
        timestamptz updated_at
    }
    password_reset_tokens {
        uuid id PK
        uuid user_id FK
        varchar token_hash UK "SHA-256 of emailed token"
        timestamptz expires_at
        timestamptz used_at "null = unused"
    }
    products {
        uuid id PK
        varchar name
        text description "nullable"
        boolean is_archived "default false"
        timestamptz created_at
        timestamptz updated_at
    }
    plans {
        uuid id PK
        uuid product_id FK "ondelete CASCADE"
        varchar name
        enum status "draft | active | archived"
        enum interval_unit "day | week | month | year"
        int interval_count
        int trial_days
    }
    prices {
        uuid id PK
        uuid plan_id FK "ondelete CASCADE"
        varchar currency "ISO 4217"
        bigint unit_amount_minor
        boolean is_archived
    }
    tax_rates {
        uuid id PK
        varchar name
        int basis_points
        varchar jurisdiction "nullable"
        boolean is_default
        boolean is_active
    }
    discounts {
        uuid id PK
        varchar code UK "unique redemption code"
        varchar name
        enum type "percent (bps) | fixed (minor units)"
        int value "bps or minor units"
        varchar currency "required for fixed, else null"
        enum duration "once (first invoice) | forever"
        int max_redemptions "nullable"
        int times_redeemed
        timestamptz expires_at "nullable"
        boolean is_active
        timestamptz created_at
        timestamptz updated_at
    }
    quotes {
        uuid id PK
        uuid customer_id FK
        uuid created_by_id FK "nullable (staff)"
        uuid plan_id FK
        uuid price_id FK
        uuid discount_id FK "nullable"
        uuid tax_rate_id FK "nullable"
        int quantity
        varchar currency
        enum status "draft | sent | accepted | declined | expired"
        bigint unit_amount_minor "snapshot"
        bigint subtotal_minor
        bigint discount_minor
        bigint tax_minor
        bigint total_minor
        varchar notes "nullable"
        timestamptz expires_at "nullable"
        timestamptz accepted_at "nullable"
        timestamptz created_at
        timestamptz updated_at
    }
    subscriptions {
        uuid id PK
        uuid customer_id FK
        uuid plan_id FK
        uuid price_id FK
        uuid tax_rate_id FK "nullable"
        uuid discount_id FK "nullable"
        uuid quote_id FK "nullable (converted)"
        int quantity
        varchar currency
        bigint unit_amount_minor
        enum status "trialing | active | past_due | paused | canceled | expired"
        timestamptz current_period_start "nullable"
        timestamptz current_period_end "nullable"
        timestamptz trial_ends_at "nullable"
        timestamptz canceled_at "nullable"
        varchar canceled_reason "nullable"
        timestamptz created_at
        timestamptz updated_at
    }
    invoices {
        uuid id PK
        varchar number UK "INV-###### via document_counters"
        uuid subscription_id FK "RESTRICT"
        uuid customer_id FK
        varchar currency
        timestamptz period_start "billing period covered"
        timestamptz period_end
        bigint subtotal_minor
        bigint discount_minor
        bigint tax_minor
        bigint total_minor
        bigint amount_paid_minor
        enum status "open | paid | void"
        timestamptz issued_at
        timestamptz due_date
        timestamptz paid_at "null after full refund reopens"
        timestamptz voided_at
        timestamptz created_at
        timestamptz updated_at
    }
    invoice_line_items {
        uuid id PK
        uuid invoice_id FK "ondelete CASCADE"
        varchar description
        int quantity
        bigint unit_amount_minor
        bigint amount_minor
    }
    payments {
        uuid id PK
        uuid invoice_id FK "RESTRICT"
        uuid customer_id FK
        varchar gateway "mock | razorpay | manual (stripe: unimplemented)"
        varchar gateway_payment_id UK "with gateway; null for manual"
        bigint amount_minor
        varchar currency
        enum status "pending | succeeded | failed | refunded"
        varchar note
        uuid created_by_id FK "nullable (manual records)"
        timestamptz succeeded_at
        timestamptz refunded_at
        timestamptz created_at
    }
    refunds {
        uuid id PK
        varchar number UK "CN-###### via document_counters"
        uuid invoice_id FK "RESTRICT"
        uuid payment_id FK "RESTRICT - one allocation per row"
        uuid customer_id FK
        varchar gateway "copied from payment"
        varchar gateway_payment_id "copied from payment"
        bigint amount_minor
        varchar currency
        varchar reason "nullable"
        uuid created_by_id FK
        timestamptz created_at
    }
    bank_statements {
        uuid id PK
        varchar filename
        varchar content_hash UK "SHA-256 - re-import blocked"
        int row_count
        uuid imported_by_id FK "nullable"
        timestamptz created_at
    }
    bank_statement_rows {
        uuid id PK
        uuid statement_id FK "RESTRICT"
        int line_number
        date occurred_on
        varchar description
        bigint amount_minor
        varchar currency
        enum status "matched | unmatched | ambiguous | amount_mismatch"
        uuid invoice_id FK "nullable (matched)"
        uuid payment_id FK "nullable (matched)"
        varchar note "decision explanation"
    }
    document_counters {
        varchar name PK "invoice | credit_note"
        int value
    }
```

Notes that matter for reading the diagram:

- `invoices.subscription_id` and `refunds.payment_id` /
  `bank_statement_rows.statement_id` use `ON DELETE RESTRICT`: financial
  documents are never cascade-deleted.
- `payments.gateway_payment_id` is unique **with** `gateway`
  (composite-unique via index) so webhook replays cannot double-record.
- `document_counters` is a row-locked sequence holder; numbering is
  sequential and gap-free under concurrency because each caller takes the
  row lock (`SELECT ... FOR UPDATE`).
- Line items and prices snapshot amounts at issue/creation time; later
  catalog edits never reprice historical documents.
- Phase 74 adds database triggers: issued `invoices` reject `DELETE` and any
  non-lifecycle `UPDATE`, `billing_snapshot` is write-once (only GDPR erasure
  may rewrite it), and `invoice_line_items` reject `UPDATE`/`DELETE`
  (DECISIONS-083).
