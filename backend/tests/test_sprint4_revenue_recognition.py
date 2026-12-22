"""Sprint 4: prospective revenue re-amortization on partial refunds."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.clock import FrozenClock, SystemClock
from app.core.db import get_session_factory
from app.models.audit import AuditLog
from app.models.invoices import Invoice
from app.models.payments import Refund
from app.models.recognition import RevenueScheduleAdjustment, RevenueScheduleEntry
from app.services.revenue_recognition import RevenueRecognitionService, _allocate
from tests.test_sprint3_market_leader import (  # noqa: F401
    ADMIN,
    _catalog,
    _invoice,
    _login,
    _pay,
    _seed_sprint3_users,
    _session_rows,
    _subscribe,
)

pytestmark = pytest.mark.usefixtures("_seed_sprint3_users")

T0 = datetime(2026, 1, 15, 10, 0, tzinfo=UTC)
ANNUAL_TOTAL = 1_200_000


@pytest.fixture()
def frozen(client: TestClient):
    client.app.state.clock = FrozenClock(T0)
    try:
        yield
    finally:
        client.app.state.clock = SystemClock()


def _entries(invoice_id: str) -> list[RevenueScheduleEntry]:
    return sorted(
        _session_rows(
            RevenueScheduleEntry,
            RevenueScheduleEntry.invoice_id == uuid.UUID(invoice_id),
        ),
        key=lambda entry: entry.position,
    )


def _adjustments(invoice_id: str) -> list[RevenueScheduleAdjustment]:
    return sorted(
        _session_rows(
            RevenueScheduleAdjustment,
            RevenueScheduleAdjustment.invoice_id == uuid.UUID(invoice_id),
        ),
        key=lambda row: row.created_at,
    )


def _refund(client: TestClient, invoice_id: str, amount: int) -> list[dict]:
    response = client.post(
        f"/api/v1/invoices/{invoice_id}/refunds",
        json={"amount_minor": amount, "reason": "partial goodwill"},
    )
    assert response.status_code == 201, response.text
    return list(response.json())


def _annual_invoice(client: TestClient) -> dict:
    catalog = _catalog(client, unit="year", amount=ANNUAL_TOTAL, tax=False)
    subscription = _subscribe(client, catalog)
    invoice = _invoice(client, subscription["id"])
    assert invoice["total_minor"] == ANNUAL_TOTAL
    _pay(client, invoice)
    return dict(invoice)


def test_partial_refund_re_amortizes_future_months_prospectively(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    invoice = _annual_invoice(client)
    before = _entries(invoice["id"])
    assert len(before) > 2
    first_recognized = before[0].recognized_minor
    # The first month starts exactly at T0, so it is already "elapsed" under
    # the period_start <= at rule and must not be rewritten.
    assert before[0].period_start == T0
    assert sum(entry.recognized_minor for entry in before) == ANNUAL_TOTAL

    _refund(client, invoice["id"], 300_000)

    after = _entries(invoice["id"])
    assert len(after) == len(before)
    assert all(entry.total_contract_minor == 900_000 for entry in after)
    assert after[0].recognized_minor == first_recognized
    assert sum(entry.recognized_minor for entry in after) == 900_000
    assert after[-1].deferred_minor == 0
    # Deferred balance only shrinks across the schedule.
    deferred = [entry.deferred_minor for entry in after]
    assert deferred == sorted(deferred, reverse=True)
    # Every future month changed so the remainder is spread proportionally.
    assert any(
        new.recognized_minor != old.recognized_minor
        for new, old in zip(after, before, strict=True)
    )

    adjustments = _adjustments(invoice["id"])
    assert len(adjustments) == 1
    row = adjustments[0]
    assert row.amount_minor == 300_000
    assert row.total_before_minor == 1_200_000
    assert row.total_after_minor == 900_000
    assert row.recognized_before_minor == first_recognized
    assert row.recognized_after_minor == first_recognized
    assert row.deferred_before_minor == 1_200_000 - first_recognized
    assert row.deferred_after_minor == 900_000 - first_recognized
    assert row.recognized_reduction_minor == 0
    assert row.currency == "INR"

    # A second partial refund compounds on the adjusted schedule.
    _refund(client, invoice["id"], 100_000)
    compounded = _entries(invoice["id"])
    assert all(entry.total_contract_minor == 800_000 for entry in compounded)
    assert sum(entry.recognized_minor for entry in compounded) == 800_000
    assert len(_adjustments(invoice["id"])) == 2

    session = get_session_factory()()
    try:
        stored_invoice = session.get(Invoice, uuid.UUID(invoice["id"]))
        assert stored_invoice is not None
        refund_row = session.scalar(
            select(Refund).where(Refund.invoice_id == stored_invoice.id).limit(1)
        )
        assert refund_row is not None
        service = RevenueRecognitionService(session)
        # Idempotent per refund allocation: a replay writes no second row.
        again = service.adjust_for_refund(stored_invoice, refund_row, at=T0)
        session.commit()
        assert again is not None
        count = session.scalar(
            select(func.count())
            .select_from(RevenueScheduleAdjustment)
            .where(RevenueScheduleAdjustment.invoice_id == stored_invoice.id)
        )
        assert count == 2
        # The database trigger recorded both adjustments in the audit log.
        audited = session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.entity_type == "revenue_schedule_adjustments")
        )
        assert audited == 2
    finally:
        session.close()

    report = client.get("/api/v1/admin/analytics/revenue-recognition")
    assert report.status_code == 200, report.text
    inr = next(r for r in report.json()["by_currency"] if r["currency"] == "INR")
    assert inr["recognized_minor"] == first_recognized
    assert inr["deferred_balance_minor"] == 800_000 - first_recognized


def test_refund_larger_than_deferred_balance_reduces_recognized_revenue(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    invoice = _annual_invoice(client)

    # Move to near the end of the annual term: only the final stub month is
    # still future, so most of the contract is already recognized.
    client.app.state.clock = FrozenClock(T0 + timedelta(days=350))
    before = _entries(invoice["id"])
    elapsed = [entry for entry in before if entry.period_start <= T0 + timedelta(days=350)]
    future = [entry for entry in before if entry.period_start > T0 + timedelta(days=350)]
    assert elapsed and future
    recognized_before = sum(entry.recognized_minor for entry in elapsed)
    deferred_before = ANNUAL_TOTAL - recognized_before
    assert 0 < deferred_before < 300_000

    _refund(client, invoice["id"], 300_000)

    after = _entries(invoice["id"])
    assert all(entry.total_contract_minor == 900_000 for entry in after)
    assert all(entry.recognized_minor >= 0 for entry in after)
    assert sum(entry.recognized_minor for entry in after) == 900_000
    assert after[-1].deferred_minor == 0
    # Future months are zeroed; the excess came out of the latest recognized
    # months, not the earliest ones.
    future_after = [entry for entry in after if entry.period_start > T0 + timedelta(days=350)]
    assert all(entry.recognized_minor == 0 for entry in future_after)
    assert all(entry.deferred_minor == 0 for entry in future_after)
    assert after[0].recognized_minor == before[0].recognized_minor

    adjustment = _adjustments(invoice["id"])[0]
    expected_reduction = recognized_before - 900_000
    assert adjustment.recognized_reduction_minor == expected_reduction
    assert adjustment.recognized_before_minor == recognized_before
    assert adjustment.recognized_after_minor == 900_000
    assert adjustment.deferred_before_minor == deferred_before
    assert adjustment.deferred_after_minor == 0
    assert adjustment.total_after_minor == 900_000

    # Refunding the rest reopens the invoice and reverses the schedule
    # entirely; paying again starts a clean schedule at the full total.
    _refund(client, invoice["id"], 900_000)
    assert _entries(invoice["id"]) == []
    reopened = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert reopened["status"] == "open"
    assert reopened["amount_paid_minor"] == 0

    _pay(client, reopened)
    rebuilt = _entries(invoice["id"])
    assert sum(entry.recognized_minor for entry in rebuilt) == ANNUAL_TOTAL
    assert all(entry.total_contract_minor == ANNUAL_TOTAL for entry in rebuilt)


def test_adjust_without_schedule_is_a_noop_and_allocate_is_exact(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client, amount=100_000, tax=False)
    subscription = _subscribe(client, catalog)
    invoice = _invoice(client, subscription["id"])
    # Unpaid invoice has no schedule; a direct service call returns None.
    session = get_session_factory()()
    try:
        stored = session.get(Invoice, uuid.UUID(invoice["id"]))
        assert stored is not None
        refund = Refund(
            number="CN-999999",
            invoice_id=stored.id,
            payment_id=uuid.uuid4(),
            customer_id=stored.customer_id,
            gateway="manual",
            amount_minor=100,
            currency="INR",
            reason="none",
        )
        assert RevenueRecognitionService(session).adjust_for_refund(
            stored, refund, at=T0
        ) is None
        session.rollback()
    finally:
        session.close()

    assert _allocate(100, []) == []
    assert _allocate(0, [1, 1]) == [0, 0]
    assert _allocate(10, [0, 0]) == [5, 5]
    assert _allocate(100, [1, 1, 1]) == [33, 33, 34]
    assert _allocate(7, [3, 1]) == [5, 2]
