"""Phase 56: ledger invariant reconciliation and metrics gauges."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db import get_session_factory
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus, Refund
from app.models.subscriptions import Subscription
from app.services.ledger_invariants import INVARIANT_NAMES, check_ledger_invariants
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    _create_subscription,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")


def _counts() -> dict[str, int]:
    session = get_session_factory()()
    try:
        return check_ledger_invariants(session)
    finally:
        session.close()


def test_healthy_ledger_has_zero_violations(client: TestClient) -> None:
    _create_subscription(client)  # active + invoice + tax + queued email
    counts = _counts()
    assert set(counts) == {*INVARIANT_NAMES, "total"}
    assert counts["total"] == 0
    assert all(value == 0 for value in counts.values())


def test_total_math_corruption_is_detected(client: TestClient) -> None:
    _create_subscription(client)
    session = get_session_factory()()
    try:
        # Phase 74 makes invoice totals immutable at the database level. This
        # test simulates legacy corruption (the reason the checker exists), so
        # it must explicitly bypass the new guard; production has no such path.
        session.execute(text("ALTER TABLE invoices DISABLE TRIGGER invoices_immutable"))
        invoice = session.query(Invoice).one()
        invoice.total_minor += 1
        session.flush()
        session.execute(text("ALTER TABLE invoices ENABLE TRIGGER invoices_immutable"))
        session.commit()
    finally:
        session.close()

    counts = _counts()
    assert counts["totals_math"] >= 1
    assert counts["total"] >= 1


def test_double_credit_corruption_is_detected(client: TestClient) -> None:
    sub = _create_subscription(client)
    invoice_id = uuid.UUID(sub["id"])
    session = get_session_factory()()
    try:
        invoice = session.query(Invoice).filter(
            Invoice.subscription_id == invoice_id
        ).one()
        invoice.amount_paid_minor = invoice.total_minor
        invoice.status = InvoiceStatus.paid
        session.commit()
    finally:
        session.close()

    counts = _counts()
    assert counts["amount_paid_matches_payments"] >= 1


def test_refund_larger_than_payment_is_detected(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = get_session_factory()()
    try:
        invoice = session.query(Invoice).filter(
            Invoice.subscription_id == uuid.UUID(sub["id"])
        ).one()
        payment = Payment(
            invoice_id=invoice.id,
            customer_id=invoice.customer_id,
            gateway="manual",
            amount_minor=invoice.total_minor,
            currency=invoice.currency,
            status=PaymentStatus.succeeded,
        )
        session.add(payment)
        session.flush()
        session.add(
            Refund(
                number="CN-TEST-1",
                invoice_id=invoice.id,
                payment_id=payment.id,
                customer_id=invoice.customer_id,
                gateway="manual",
                amount_minor=invoice.total_minor + 1,
                currency=invoice.currency,
            )
        )
        # Keep amount_paid consistent with the payment so only the refund
        # rule fires.
        invoice.amount_paid_minor = invoice.total_minor
        invoice.status = InvoiceStatus.paid
        session.commit()
    finally:
        session.close()

    assert _counts()["refunds_exceed_payment"] >= 1


def test_refunded_status_without_full_refund_is_detected(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = get_session_factory()()
    try:
        invoice = session.query(Invoice).filter(
            Invoice.subscription_id == uuid.UUID(sub["id"])
        ).one()
        payment = Payment(
            invoice_id=invoice.id,
            customer_id=invoice.customer_id,
            gateway="manual",
            amount_minor=invoice.total_minor,
            currency=invoice.currency,
            status=PaymentStatus.succeeded,
        )
        session.add(payment)
        session.flush()
        session.add(
            Refund(
                number="CN-TEST-2",
                invoice_id=invoice.id,
                payment_id=payment.id,
                customer_id=invoice.customer_id,
                gateway="manual",
                amount_minor=invoice.total_minor - 1,
                currency=invoice.currency,
            )
        )
        # Only the status is wrong: a payment marked refunded must have been
        # refunded in full.
        payment.status = PaymentStatus.refunded
        invoice.amount_paid_minor = invoice.total_minor
        invoice.status = InvoiceStatus.paid
        invoice.paid_at = invoice.issued_at
        session.commit()
    finally:
        session.close()

    counts = _counts()
    assert counts["refund_status_consistency"] >= 1
    # The amount-based rule is still satisfied: this is a distinct defect.
    assert counts["refunds_exceed_payment"] == 0


def test_canceled_subscription_without_timestamp_is_detected(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    _login(client, ADMIN)
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel",
        json={"reason": "hardening test"},
    )
    assert resp.status_code == 200, resp.text

    session = get_session_factory()()
    try:
        row = session.get(Subscription, uuid.UUID(sub["id"]))
        assert row is not None
        row.canceled_at = None
        session.commit()
    finally:
        session.close()

    counts = _counts()
    assert counts["canceled_without_timestamp"] >= 1
    assert counts["total"] >= 1


def test_metrics_exposes_ledger_gauges(client: TestClient) -> None:
    _create_subscription(client)
    _login(client, ADMIN)
    response = client.get("/api/v1/metrics")
    assert response.status_code == 200
    body = response.text
    assert "bl_ledger_invariant_violations_total 0" in body
    # Phase 60 paging alias.
    assert "billing_ledger_invariant_violations_total 0" in body
    for name in INVARIANT_NAMES:
        assert f'bl_ledger_invariant_violations{{invariant="{name}"}} 0' in body


def test_metrics_exposes_delivery_gauges(client: TestClient) -> None:
    from app.models.outbox import OutboxEmail, OutboxStatus

    _create_subscription(client)  # its invoice email is delivered by now
    session = get_session_factory()()
    try:
        session.add(
            OutboxEmail(
                to_email="dead@example.com",
                subject="Never delivered",
                body="",
                status=OutboxStatus.dead,
            )
        )
        session.commit()
    finally:
        session.close()

    _login(client, ADMIN)
    body = client.get("/api/v1/metrics").text
    for name in (
        "bl_db_outbox_pending",
        "bl_db_outbox_overdue",
        "bl_db_outbox_oldest_due_age_seconds",
        "bl_db_webhook_deliveries_pending",
        "bl_db_webhook_deliveries_overdue",
        "bl_db_webhook_oldest_due_age_seconds",
        "bl_db_webhook_dead_letters",
        # Phase 60 paging aliases.
        "billing_outbox_oldest_pending_age_seconds",
        "billing_webhook_dead_letter_total",
    ):
        assert f"{name} 0" in body, name
    assert "bl_db_outbox_dead 1" in body


# --------------------------------------------------------------------------- #
# Database-enforced status enums (Phase 61)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("table", ["subscriptions", "invoices", "payments"])
def test_status_check_constraints_reject_unknown_values(
    client: TestClient, table: str
) -> None:
    """The DB, not only the Python enum, must reject an invalid state."""
    sub = _create_subscription(client)
    invoice = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()[0]
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": 1},
    )
    assert resp.status_code == 201, resp.text

    session = get_session_factory()()
    try:
        with pytest.raises(IntegrityError):
            session.execute(
                text(f"UPDATE {table} SET status = 'not-a-real-status'")
            )
            session.flush()
    finally:
        session.rollback()
        session.close()
