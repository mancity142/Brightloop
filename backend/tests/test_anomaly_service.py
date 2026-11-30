"""Phase 62: statistical anomaly detection against committed rows."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_session_factory
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus, Refund
from app.services.anomaly_service import AnomalyService, zscore_outliers
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    _create_subscription,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

NOW = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)


def _session() -> Session:
    return get_session_factory()()


def _invoice_id_for(session: Session, subscription_id: str) -> uuid.UUID:
    return session.scalars(
        select(Invoice.id).where(
            Invoice.subscription_id == uuid.UUID(subscription_id)
        )
    ).one()


def _add_invoice(
    session: Session,
    *,
    subscription_id: uuid.UUID,
    customer_id: uuid.UUID,
    issued_at: datetime,
    total_minor: int,
    number: str,
    currency: str = "INR",
) -> Invoice:
    invoice = Invoice(
        number=number,
        subscription_id=subscription_id,
        customer_id=customer_id,
        currency=currency,
        period_start=issued_at - timedelta(days=30),
        period_end=issued_at,
        subtotal_minor=total_minor,
        discount_minor=0,
        tax_minor=0,
        total_minor=total_minor,
        amount_paid_minor=0,
        status=InvoiceStatus.open,
        issued_at=issued_at,
        due_date=issued_at + timedelta(days=7),
    )
    session.add(invoice)
    session.flush()
    return invoice


def test_zscore_outliers_needs_enough_history() -> None:
    assert zscore_outliers([1.0, 2.0, 3.0]) == []


def test_zscore_outliers_flags_the_spike_only() -> None:
    values = [1_000.0] * 9 + [500_000.0]
    found = zscore_outliers(values)
    assert len(found) == 1
    index, value, mean, z = found[0]
    assert index == 9
    assert value == 500_000.0
    assert mean < 100_000.0
    assert z >= 3.0


def test_clean_ledger_has_no_anomalies(client: TestClient) -> None:
    _create_subscription(client)
    session = _session()
    try:
        report = AnomalyService(session, now=NOW + timedelta(days=1)).detect()
    finally:
        session.close()
    assert report["total"] == 0
    assert report["flags"] == []
    assert report["counts"] == {}


def test_invoice_spike_is_flagged(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        subscription_id = uuid.UUID(sub["id"])
        customer_id = uuid.UUID(sub["customer_id"])
        for offset in range(1, 10):
            _add_invoice(
                session,
                subscription_id=subscription_id,
                customer_id=customer_id,
                issued_at=NOW - timedelta(days=offset),
                total_minor=1_000,
                number=f"ANOM-{offset}",
            )
        _add_invoice(
            session,
            subscription_id=subscription_id,
            customer_id=customer_id,
            issued_at=NOW - timedelta(days=10),
            total_minor=500_000,
            number="ANOM-SPIKE",
        )
        session.commit()
        report = AnomalyService(session, now=NOW).detect()
    finally:
        session.close()

    spikes = [f for f in report["flags"] if f["kind"] == "invoice_spike"]
    assert spikes, report
    assert any(f["observed"] == 500_000 for f in spikes)
    assert report["counts"]["invoice_spike"] >= 1


def test_duplicate_charge_burst_is_flagged(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        invoice_id = _invoice_id_for(session, sub["id"])
        customer_id = uuid.UUID(sub["customer_id"])
        for index in range(2):
            session.add(
                Payment(
                    invoice_id=invoice_id,
                    customer_id=customer_id,
                    gateway="mock",
                    gateway_payment_id=f"dup-{index}",
                    amount_minor=50_000,
                    currency="INR",
                    status=PaymentStatus.succeeded,
                    created_at=NOW - timedelta(hours=2),
                    succeeded_at=NOW - timedelta(hours=2),
                )
            )
        session.commit()
        report = AnomalyService(session, now=NOW).detect()
    finally:
        session.close()

    duplicates = [f for f in report["flags"] if f["kind"] == "duplicate_charge"]
    assert len(duplicates) == 1, report
    assert duplicates[0]["observed"] == 2.0
    assert duplicates[0]["subject"] == str(invoice_id)


def test_refund_ratio_is_flagged(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        invoice_id = _invoice_id_for(session, sub["id"])
        customer_id = uuid.UUID(sub["customer_id"])
        payment = Payment(
            invoice_id=invoice_id,
            customer_id=customer_id,
            gateway="mock",
            gateway_payment_id="refund-source",
            amount_minor=100_000,
            currency="INR",
            status=PaymentStatus.succeeded,
            created_at=NOW - timedelta(days=3),
            succeeded_at=NOW - timedelta(days=3),
        )
        session.add(payment)
        session.flush()
        session.add(
            Refund(
                number="CN-ANOM-1",
                invoice_id=invoice_id,
                payment_id=payment.id,
                customer_id=customer_id,
                gateway="mock",
                gateway_payment_id="refund-source",
                amount_minor=60_000,
                currency="INR",
                reason="anomaly test",
                created_at=NOW - timedelta(days=1),
            )
        )
        session.commit()
        report = AnomalyService(session, now=NOW).detect()
    finally:
        session.close()

    ratios = [f for f in report["flags"] if f["kind"] == "refund_ratio"]
    assert len(ratios) == 1, report
    assert ratios[0]["severity"] == "high"
    assert ratios[0]["observed"] == 0.6
