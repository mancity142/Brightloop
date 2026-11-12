"""Export per-subscription behavioral features from the billing database.

One CSV row per subscription:

    subscription_id, currency, monthly_amount_minor, quantity, tenure_days,
    invoice_count, paid_invoice_count, open_invoice_count,
    overdue_open_count, failed_payment_count, avg_days_to_pay,
    has_discount, churned

The churn label is a *proxy*: ``canceled``/``expired`` = 1, everything else
0. Amounts are integer minor units normalized to monthly using the same
fixed ratios as the analytics service (weeks x4, years /12 via basis-point
half-up rounding). No floats are used for money.

Usage::

    uv run export_features.py          # writes data/features.csv
"""

from __future__ import annotations

import csv
import os
import sys
from pathlib import Path

import psycopg

DEFAULT_URL = "postgresql://brightloop:brightloop@localhost:5432/brightloop"
DATA_DIR = Path(__file__).parent / "data"

QUERY = """
SELECT
    s.id,
    s.currency,
    s.quantity,
    CASE p.interval_unit
        WHEN 'week'  THEN s.unit_amount_minor * s.quantity * 4
        WHEN 'year'  THEN (s.unit_amount_minor * s.quantity * 833 + 5000) / 10000
        WHEN 'day'   THEN (s.unit_amount_minor * s.quantity * 3000 + 5000) / 10000
        ELSE s.unit_amount_minor * s.quantity
    END AS monthly_amount_minor,
    EXTRACT(DAY FROM now() - s.created_at) AS tenure_days,
    (s.discount_id IS NOT NULL)::int AS has_discount,
    CASE WHEN s.status IN ('canceled', 'expired') THEN 1 ELSE 0 END AS churned,
    COUNT(i.id) AS invoice_count,
    COUNT(i.id) FILTER (WHERE i.status = 'paid') AS paid_invoice_count,
    COUNT(i.id) FILTER (WHERE i.status = 'open') AS open_invoice_count,
    COUNT(i.id) FILTER (WHERE i.status = 'open' AND i.due_date < now())
        AS overdue_open_count,
    COALESCE(AVG(
        CASE WHEN i.status = 'paid' AND i.paid_at IS NOT NULL
             THEN EXTRACT(DAY FROM i.paid_at - i.issued_at) END
    ), 0) AS avg_days_to_pay,
    (SELECT COUNT(*) FROM payments fp
        WHERE fp.customer_id = s.customer_id AND fp.status = 'failed'
    ) AS failed_payment_count
FROM subscriptions s
JOIN plans p ON p.id = s.plan_id
LEFT JOIN invoices i ON i.subscription_id = s.id
GROUP BY s.id, s.currency, s.quantity, p.interval_unit, s.created_at,
         s.discount_id, s.status
"""


def main() -> int:
    url = os.environ.get("DATABASE_URL", DEFAULT_URL)
    DATA_DIR.mkdir(exist_ok=True)
    out_path = DATA_DIR / "features.csv"

    with psycopg.connect(url) as conn, conn.cursor() as cur:
        cur.execute(QUERY)
        rows = cur.fetchall()
        columns = [desc[0] for desc in cur.description]

    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        writer.writerows(rows)

    churned = sum(r[columns.index("churned")] for r in rows)
    print(f"Wrote {out_path} ({len(rows)} subscriptions, {churned} churned)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
