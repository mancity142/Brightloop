"""Credit notes: line-item and tax reversal for refunds (Sprint 3).

A refund is money moving back; a credit note is the *document* that explains
it. This module turns each FIFO refund allocation into a credit note with:

- a proportional slice of the original invoice's net amount, split across the
  invoice's line items (integer-cumulative allocation, so the slices sum
  exactly to the refunded net amount);
- a proportional reversal of tax, allocated by cumulative refunded amount so
  repeated refunds of one invoice reverse exactly the tax that was charged;
- an immutable snapshot, from which ``CN-000001.pdf`` is rendered
  deterministically.

The snapshot is frozen exactly like an invoice's: later catalogue, customer or
tax edits cannot alter a credit note that was already issued.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.invoices import Invoice, InvoiceLineItem
from app.models.payments import CreditNoteLine, Refund
from app.models.user import User

SNAPSHOT_SCHEMA_VERSION = 1


def _iso_date(value: object) -> str:
    return value.date().isoformat() if hasattr(value, "date") else ""


def allocate_proportionally(total: int, weights: list[int]) -> list[int]:
    """Split ``total`` across ``weights`` with a cumulative integer allocation.

    Every result is non-negative and the parts sum to ``total`` exactly: a
    later weight can receive the rounding remainder, never a negative slice.
    """
    if not weights:
        return []
    weight_sum = sum(weights)
    if weight_sum <= 0:
        return [total] + [0] * (len(weights) - 1)
    parts: list[int] = []
    accumulated = 0
    previous = 0
    for weight in weights:
        accumulated += weight
        current = total * accumulated // weight_sum
        parts.append(max(current - previous, 0))
        previous = current
    return parts


def tax_reversal(
    amount_minor: int,
    *,
    total_minor: int,
    tax_minor: int,
    already_refunded_minor: int,
) -> int:
    """Tax to reverse for one allocation, consistent across repeated refunds.

    Tax is assigned by cumulative refunded amount rather than per-allocation
    rounding, so refunding an invoice in several steps reverses the same total
    tax as a single full refund (half-up, integer-only).
    """
    if total_minor <= 0 or tax_minor <= 0:
        return 0

    def tax_at(cumulative: int) -> int:
        return (cumulative * tax_minor + total_minor // 2) // total_minor

    before = tax_at(min(max(already_refunded_minor, 0), total_minor))
    after = tax_at(min(already_refunded_minor + amount_minor, total_minor))
    return max(after - before, 0)


def _snapshot_header(
    session: Session, invoice: Invoice, refund: Refund
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """Return seller/customer/invoice/tax blocks, preferring the frozen invoice."""
    frozen = invoice.billing_snapshot if isinstance(invoice.billing_snapshot, dict) else {}
    settings = get_settings()
    seller = frozen.get("seller") or {
        "name": settings.invoice_seller_name or settings.app_name,
        "address": settings.invoice_seller_address,
        "tax_id": settings.invoice_seller_tax_id,
    }
    customer = frozen.get("customer")
    if not customer:
        user = session.get(User, invoice.customer_id)
        customer = {
            "id": str(invoice.customer_id),
            "name": (user.full_name if user is not None else None) or "Customer",
            "email": user.email if user is not None else None,
        }
    invoice_block = frozen.get("invoice") or {
        "number": invoice.number,
        "currency": invoice.currency,
        "issued_at": invoice.issued_at.isoformat(),
        "issued_date": _iso_date(invoice.issued_at),
    }
    return seller, customer, invoice_block, frozen.get("tax")


def build_credit_note(
    session: Session,
    invoice: Invoice,
    refund: Refund,
    *,
    already_refunded_minor: int,
) -> dict[str, Any]:
    """Compute the breakdown, store the rows and return the frozen snapshot."""
    tax_minor = tax_reversal(
        refund.amount_minor,
        total_minor=invoice.total_minor,
        tax_minor=invoice.tax_minor,
        already_refunded_minor=already_refunded_minor,
    )
    subtotal_minor = refund.amount_minor - tax_minor
    refund.subtotal_minor = subtotal_minor
    refund.tax_minor = tax_minor

    items: list[InvoiceLineItem] = list(invoice.line_items)
    if items:
        weights = [max(item.amount_minor, 0) for item in items]
        net_parts = allocate_proportionally(subtotal_minor, weights)
        tax_parts = allocate_proportionally(tax_minor, [max(part, 0) for part in net_parts])
        line_rows = []
        for position, (item, net, tax) in enumerate(
            zip(items, net_parts, tax_parts, strict=True)
        ):
            quantity = max(int(item.quantity), 0)
            unit_amount = net // quantity if quantity else net
            line_rows.append(
                {
                    "description": item.description,
                    "quantity": quantity,
                    "unit_amount_minor": unit_amount,
                    "amount_minor": net,
                    "tax_minor": tax,
                    "position": position,
                }
            )
    else:  # invoices predating line items: a single explanatory line
        line_rows = [
            {
                "description": f"Refund of invoice {invoice.number}",
                "quantity": 1,
                "unit_amount_minor": subtotal_minor,
                "amount_minor": subtotal_minor,
                "tax_minor": tax_minor,
                "position": 0,
            }
        ]

    for row in line_rows:
        refund.lines.append(
            CreditNoteLine(
                description=row["description"],
                quantity=row["quantity"],
                unit_amount_minor=row["unit_amount_minor"],
                amount_minor=row["amount_minor"],
                tax_minor=row["tax_minor"],
                position=row["position"],
            )
        )

    seller, customer, invoice_block, tax_block = _snapshot_header(
        session, invoice, refund
    )
    issued_at = refund.created_at or datetime.now()
    snapshot: dict[str, Any] = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "document_type": "credit_note",
        "seller": seller,
        "customer": customer,
        "invoice": {
            "number": invoice_block.get("number") or invoice.number,
            "currency": invoice_block.get("currency") or invoice.currency,
            "issued_date": invoice_block.get("issued_date")
            or _iso_date(invoice.issued_at),
        },
        "credit_note": {
            "number": refund.number,
            "currency": refund.currency,
            "issued_at": issued_at.isoformat(),
            "issued_date": _iso_date(issued_at),
            "reason": refund.reason,
        },
        "line_items": [
            {
                "description": row["description"],
                "quantity": row["quantity"],
                "unit_amount_minor": row["unit_amount_minor"],
                "amount_minor": row["amount_minor"],
                "tax_minor": row["tax_minor"],
            }
            for row in line_rows
        ],
        "totals": {
            "subtotal_minor": subtotal_minor,
            "tax_minor": tax_minor,
            "total_minor": refund.amount_minor,
        },
        "tax": tax_block,
    }
    refund.billing_snapshot = snapshot
    return snapshot


def attach_credit_note(
    session: Session,
    invoice: Invoice,
    refund: Refund,
    *,
    already_refunded_minor: int,
) -> dict[str, Any]:
    """Freeze and attach the credit-note document to a refund row."""
    return build_credit_note(
        session,
        invoice,
        refund,
        already_refunded_minor=already_refunded_minor,
    )


def already_refunded_total(session: Session, invoice_id: uuid.UUID) -> int:
    from sqlalchemy import func, select

    total = session.scalar(
        select(func.coalesce(func.sum(Refund.amount_minor), 0)).where(
            Refund.invoice_id == invoice_id
        )
    )
    return int(total or 0)


__all__ = [
    "allocate_proportionally",
    "already_refunded_total",
    "attach_credit_note",
    "build_credit_note",
    "tax_reversal",
]
