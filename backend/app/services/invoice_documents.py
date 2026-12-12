"""Invoice issuance documents: immutable snapshot, PDF and customer email.

An invoice is a financial document. At issuance we freeze everything a
reader needs into ``Invoice.billing_snapshot`` (JSONB) and from then on
render only that object. Renaming a plan, editing a customer or changing a
tax rate later cannot alter an invoice that was already sent.

The same transaction that issues the invoice also queues the customer email
(transactional outbox), with the deterministic PDF attached. Delivery only
happens after commit, so a rolled-back invoice can never produce an email.
"""

from __future__ import annotations

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.errors import ConflictError
from app.models.discounts import Discount
from app.models.invoices import Invoice, InvoiceLineItem
from app.models.subscriptions import Subscription
from app.models.user import User
from app.repositories.catalog_repository import CatalogRepository
from app.services.email import EmailAttachment
from app.services.invoice_pdf import format_minor, render_invoice_pdf
from app.services.outbox import enqueue_email

logger = structlog.get_logger(__name__)

SNAPSHOT_SCHEMA_VERSION = 2


def _iso_date(value: object) -> str:
    return value.date().isoformat() if hasattr(value, "date") else ""


def build_invoice_snapshot(
    session: Session,
    invoice: Invoice,
    subscription: Subscription,
) -> dict:
    """Freeze the issued invoice into a JSON-serialisable document."""
    settings = get_settings()
    catalog = CatalogRepository(session)
    customer = session.get(User, invoice.customer_id)
    plan = catalog.get_plan(subscription.plan_id)
    tax_rate = (
        catalog.get_tax(subscription.tax_rate_id)
        if subscription.tax_rate_id is not None
        else None
    )
    discount = (
        session.get(Discount, subscription.discount_id)
        if subscription.discount_id is not None
        else None
    )
    line_items = list(
        session.scalars(
            select(InvoiceLineItem)
            .where(InvoiceLineItem.invoice_id == invoice.id)
            .order_by(InvoiceLineItem.description, InvoiceLineItem.id)
        )
    )
    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "document_type": "invoice",
        "seller": {
            "name": settings.invoice_seller_name or settings.app_name,
            "address": settings.invoice_seller_address,
            "tax_id": settings.invoice_seller_tax_id,
        },
        "customer": {
            "id": str(invoice.customer_id),
            "name": (customer.full_name if customer is not None else None)
            or "Customer",
            "email": customer.email if customer is not None else None,
        },
        "invoice": {
            "number": invoice.number,
            "currency": invoice.currency,
            "issued_at": invoice.issued_at.isoformat(),
            "issued_date": _iso_date(invoice.issued_at),
            "due_date": _iso_date(invoice.due_date),
            "period_start": invoice.period_start.isoformat(),
            "period_end": invoice.period_end.isoformat(),
            "period_start_date": _iso_date(invoice.period_start),
            "period_end_date": _iso_date(invoice.period_end),
        },
        "subscription": {
            "id": str(subscription.id),
            "plan_id": str(subscription.plan_id),
            "price_id": str(subscription.price_id),
            "plan_name": plan.name if plan is not None else None,
            "interval_unit": plan.interval_unit.value if plan is not None else None,
            "interval_count": plan.interval_count if plan is not None else None,
            "quantity": subscription.quantity,
            "unit_amount_minor": subscription.unit_amount_minor,
            "seats_per_unit": subscription.seats_per_unit,
            "seats_total": subscription.seats_total,
        },
        "line_items": [
            {
                "description": item.description,
                "quantity": item.quantity,
                "unit_amount_minor": item.unit_amount_minor,
                "amount_minor": item.amount_minor,
                "metric_key": item.metric_key,
                "variant_label": item.variant_label,
                "variant_price_adjustment_minor": (
                    item.variant_price_adjustment_minor
                ),
                "seats_per_unit": item.seats_per_unit,
                "seats_total": item.seats_total,
            }
            for item in line_items
        ],
        "totals": {
            "subtotal_minor": invoice.subtotal_minor,
            "discount_minor": invoice.discount_minor,
            "tax_minor": invoice.tax_minor,
            "total_minor": invoice.total_minor,
        },
        "discount": (
            {
                "code": discount.code,
                "name": discount.name,
                "type": discount.type.value,
                "value": discount.value,
            }
            if discount is not None
            else None
        ),
        "tax": (
            {
                "name": tax_rate.name,
                "basis_points": tax_rate.basis_points,
                "jurisdiction": tax_rate.jurisdiction,
            }
            if tax_rate is not None
            else None
        ),
    }


def _queue_invoice_email(
    session: Session,
    invoice: Invoice,
    snapshot: dict,
    *,
    pdf_bytes: bytes | None = None,
) -> bool:
    """Queue the invoice email; returns False when there is no recipient."""
    email = (snapshot.get("customer") or {}).get("email")
    if not email:
        logger.warning(
            "invoice_email_skipped_no_customer_email",
            invoice_number=invoice.number,
        )
        return False
    if pdf_bytes is None:
        try:
            pdf_bytes = render_invoice_pdf(snapshot)
        except Exception:
            logger.exception(
                "invoice_pdf_render_failed", invoice_number=invoice.number
            )
            return False
    currency = invoice.currency
    enqueue_email(
        session,
        to=str(email),
        subject=f"Invoice {invoice.number} from {get_settings().invoice_seller_name}",
        body=(
            f"Hello {(snapshot.get('customer') or {}).get('name', '')},\n\n"
            f"Invoice {invoice.number} is attached. Total due: "
            f"{format_minor(invoice.total_minor, currency)} "
            f"by {_iso_date(invoice.due_date)}.\n\n"
            "The attached PDF was generated from the invoice's immutable "
            "billing snapshot.\n"
        ),
        attachment=EmailAttachment(
            filename=f"{invoice.number}.pdf",
            content_type="application/pdf",
            data=pdf_bytes,
        ),
    )
    return True


def attach_invoice_document(
    session: Session,
    invoice: Invoice,
    subscription: Subscription,
) -> None:
    """Freeze the snapshot, render the PDF and queue the customer email.

    A rendering problem must not roll back an issued invoice: the snapshot is
    still stored (the document remains reproducible) and the error is logged
    for operators. The ledger is never blocked by the presentation layer.
    """
    snapshot = build_invoice_snapshot(session, invoice, subscription)
    invoice.billing_snapshot = snapshot
    session.flush()
    _queue_invoice_email(session, invoice, snapshot)


def send_invoice_email(session: Session, invoice: Invoice) -> Invoice:
    """Queue an explicit send/re-send from the stored immutable snapshot."""
    snapshot = invoice.billing_snapshot
    if snapshot is None:
        raise ConflictError(
            "This invoice predates immutable snapshots; it cannot be sent."
        )
    if not _queue_invoice_email(session, invoice, snapshot):
        raise ConflictError("The customer has no email address to send to.")
    invoice.sent_at = utcnow()
    return invoice
