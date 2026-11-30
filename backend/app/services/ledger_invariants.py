"""Ledger invariant reconciliation (Phase 56).

These are the accounting rules the application is supposed to maintain. The
queries are read-only and derive everything from persisted rows; they are the
independent safety net that catches a bug (or a manual DB edit) that the
service layer did not.

Exposed in three places:

- ``check_ledger_invariants(session)`` for the CLI/ops script;
- ``bl_ledger_invariant_violations_total`` and per-invariant gauges on
  ``/api/v1/metrics`` so Prometheus can page on any non-zero value;
- tests corrupt a row deliberately and assert detection.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

# Each entry is (label, SQL returning one integer count). Keep them one
# invariant per query so an alert names the broken rule directly.
_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "line_item_sum",
        """
        SELECT count(*) FROM invoices i
        LEFT JOIN (
            SELECT invoice_id, COALESCE(SUM(amount_minor), 0) AS s
            FROM invoice_line_items GROUP BY invoice_id
        ) l ON l.invoice_id = i.id
        WHERE COALESCE(l.s, 0) <> i.subtotal_minor
        """,
    ),
    (
        "totals_math",
        """
        SELECT count(*) FROM invoices
        WHERE subtotal_minor - discount_minor + tax_minor <> total_minor
        """,
    ),
    (
        "amount_paid_matches_payments",
        """
        SELECT count(*) FROM invoices i
        LEFT JOIN (
            SELECT p.invoice_id, COALESCE(SUM(p.amount_minor), 0) AS s
            FROM payments p
            JOIN invoices pi ON pi.id = p.invoice_id
            -- A paid invoice credits both captured and later-refunded
            -- payments: a partial refund keeps the invoice paid and its
            -- amount_paid unchanged, while the refunded payment is still
            -- real money that settled it. Once a full refund reopens the
            -- invoice, only fresh succeeded payments count again.
            WHERE p.status = 'succeeded'
               OR (p.status = 'refunded' AND pi.status = 'paid')
            GROUP BY p.invoice_id
        ) paid ON paid.invoice_id = i.id
        WHERE i.amount_paid_minor <> LEAST(COALESCE(paid.s, 0), i.total_minor)
        """,
    ),
    (
        "amount_paid_bounds",
        """
        SELECT count(*) FROM invoices
        WHERE amount_paid_minor < 0 OR amount_paid_minor > total_minor
        """,
    ),
    (
        "refunds_exceed_payment",
        """
        SELECT count(*) FROM payments p
        LEFT JOIN (
            SELECT payment_id, COALESCE(SUM(amount_minor), 0) AS s
            FROM refunds GROUP BY payment_id
        ) r ON r.payment_id = p.id
        WHERE COALESCE(r.s, 0) > p.amount_minor
           OR (COALESCE(r.s, 0) > 0
               AND p.status NOT IN ('succeeded', 'refunded'))
        """,
    ),
    (
        "refund_status_consistency",
        """
        -- The payment status must describe exactly how much of it has been
        -- refunded: ``refunded`` means the whole payment, ``succeeded``
        -- means a partial (or no) refund, and any other state means none.
        SELECT count(*) FROM payments p
        LEFT JOIN (
            SELECT payment_id, COALESCE(SUM(amount_minor), 0) AS s
            FROM refunds GROUP BY payment_id
        ) r ON r.payment_id = p.id
        WHERE (p.status = 'refunded' AND COALESCE(r.s, 0) <> p.amount_minor)
           OR (p.status = 'succeeded' AND COALESCE(r.s, 0) >= p.amount_minor)
           OR (p.status NOT IN ('succeeded', 'refunded')
               AND COALESCE(r.s, 0) <> 0)
        """,
    ),
    (
        "negative_money",
        """
        SELECT (
            (SELECT count(*) FROM invoices
             WHERE subtotal_minor < 0 OR discount_minor < 0 OR tax_minor < 0
                OR total_minor < 0 OR amount_paid_minor < 0)
          + (SELECT count(*) FROM invoice_line_items
             WHERE quantity < 0 OR unit_amount_minor < 0 OR amount_minor < 0)
          + (SELECT count(*) FROM payments WHERE amount_minor <= 0)
          + (SELECT count(*) FROM refunds WHERE amount_minor <= 0)
        )
        """,
    ),
    (
        "invoice_status_consistency",
        """
        SELECT count(*) FROM invoices
        WHERE (status = 'paid'
               AND (paid_at IS NULL OR amount_paid_minor <> total_minor))
           OR (status = 'open' AND paid_at IS NOT NULL)
           OR (status = 'open' AND voided_at IS NOT NULL)
           OR (status = 'void' AND amount_paid_minor <> 0)
           OR (status = 'void' AND voided_at IS NULL)
        """,
    ),
    (
        "canceled_without_timestamp",
        """
        SELECT count(*) FROM subscriptions
        WHERE status = 'canceled' AND canceled_at IS NULL
        """,
    ),
    (
        "currency_consistency",
        """
        SELECT (
            (SELECT count(*) FROM invoices i
             JOIN payments p ON p.invoice_id = i.id
             WHERE p.status IN ('succeeded', 'refunded')
               AND p.currency <> i.currency)
          + (SELECT count(*) FROM invoices i
             JOIN refunds r ON r.invoice_id = i.id
             WHERE r.currency <> i.currency)
          + (SELECT count(*) FROM invoices i
             JOIN subscriptions s ON s.id = i.subscription_id
             WHERE s.currency <> i.currency)
        )
        """,
    ),
    (
        "invalid_periods",
        """
        SELECT (
            (SELECT count(*) FROM invoices WHERE period_end <= period_start)
          + (SELECT count(*) FROM subscriptions
             WHERE status IN ('trialing', 'active', 'past_due', 'paused')
               AND current_period_start IS NOT NULL
               AND current_period_end IS NOT NULL
               AND current_period_end <= current_period_start)
        )
        """,
    ),
)

INVARIANT_NAMES: tuple[str, ...] = tuple(label for label, _ in _CHECKS)


def check_ledger_invariants(session: Session) -> dict[str, int]:
    """Count violations per invariant; ``total`` sums them.

    A healthy ledger returns every key at 0. Any non-zero value is an
    accounting defect that must page an operator - it is never "just a
    metric".
    """
    result = {
        label: int(session.scalar(text(sql)) or 0) for label, sql in _CHECKS
    }
    result["total"] = sum(result.values())
    return result


def has_violations(counts: dict[str, int]) -> bool:
    return counts.get("total", 0) > 0
