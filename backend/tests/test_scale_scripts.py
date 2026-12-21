"""Sprint 3 scale scripts: deterministic seed shape and percentile math."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models.invoices import DocumentCounter, Invoice, InvoiceLineItem
from app.models.payments import Payment, PaymentStatus
from app.models.subscriptions import Subscription
from app.models.user import User
from app.scripts.benchmark_scale import percentile
from app.scripts.seed_scale import run_scale_seed


def test_percentile_uses_nearest_rank() -> None:
    samples = [float(value) for value in range(1, 101)]
    assert percentile(samples, 0.50) == 50.0
    assert percentile(samples, 0.95) == 95.0
    assert percentile([7.0], 0.95) == 7.0
    with pytest.raises(ValueError):
        percentile([], 0.95)


def test_scale_seed_builds_exact_subscription_volume(
    client: TestClient, db_session
) -> None:
    counts = run_scale_seed(db_session, subscriptions=12, rng_seed=42)
    db_session.commit()

    assert counts["users"] == 14
    assert counts["subscriptions"] == 12
    assert counts["invoices"] == 24
    assert counts["invoice_line_items"] == 24
    assert counts["total_rows"] == (
        counts["users"]
        + counts["plans"]
        + counts["subscriptions"]
        + counts["invoices"]
        + counts["invoice_line_items"]
        + counts["payments"]
    )

    assert db_session.scalar(select(func.count()).select_from(User)) == 14
    assert db_session.scalar(select(func.count()).select_from(Subscription)) == 12
    assert db_session.scalar(select(func.count()).select_from(Invoice)) == 24
    assert (
        db_session.scalar(select(func.count()).select_from(InvoiceLineItem)) == 24
    )
    counter = db_session.get(DocumentCounter, "invoice")
    assert counter is not None and counter.value == 24

    numbers = set(db_session.scalars(select(Invoice.number)).all())
    assert len(numbers) == 24
    assert "SINV-000001" in numbers and "SINV-000024" in numbers

    # Every paid invoice has exactly one succeeded payment for its full total;
    # no other invoice carries a payment.
    invoices = db_session.scalars(select(Invoice)).all()
    paid = [inv for inv in invoices if inv.status == "paid"]
    payments = db_session.scalars(select(Payment)).all()
    assert len(payments) == len(paid) == counts["payments"]
    by_invoice = {payment.invoice_id: payment for payment in payments}
    for inv in paid:
        payment = by_invoice[inv.id]
        assert payment.status == PaymentStatus.succeeded.value
        assert payment.amount_minor == inv.total_minor
        assert inv.amount_paid_minor == inv.total_minor
    for inv in invoices:
        if inv.status != "paid":
            assert inv.amount_paid_minor == 0
            assert inv.id not in by_invoice
