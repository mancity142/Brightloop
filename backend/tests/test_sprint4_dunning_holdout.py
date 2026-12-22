"""Sprint 4: randomized dunning holdout and causal recovery lift."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.models.dunning import DunningAttempt
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import DeclineClass, Payment, PaymentStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.dunning import holdout_bucket, is_holdout, run_dunning_ladder
from app.services.recovery import RecoveryService
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    STAFF,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
REPORT = "/api/v1/admin/payments/decline-recovery"


def _session() -> Session:
    return get_session_factory()()


def _set_percent(monkeypatch: pytest.MonkeyPatch, percent: int) -> None:
    monkeypatch.setenv("DUNNING_HOLDOUT_PERCENT", str(percent))
    get_settings.cache_clear()


@pytest.fixture()
def holdout_percent(monkeypatch: pytest.MonkeyPatch):
    def _set(percent: int) -> None:
        _set_percent(monkeypatch, percent)

    yield _set
    get_settings.cache_clear()


def _customer_ids(count: int) -> list[str]:
    """One customer per subscription: the platform allows one live sub each."""
    session = _session()
    try:
        ids: list[str] = []
        for _ in range(count):
            user = User(
                email=f"holdout-{uuid.uuid4().hex[:12]}@example.com",
                password_hash="not-a-login-account",
                full_name="Holdout Customer",
                role=UserRole.customer,
            )
            session.add(user)
            session.flush()
            ids.append(str(user.id))
        session.commit()
        return ids
    finally:
        session.close()


def _create_catalog(client: TestClient) -> dict:
    """One plan/price to hang many subscriptions off (caller is logged in)."""
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": "month", "interval_count": 1},
    ).json()
    assert client.patch(
        f"/api/v1/plans/{plan['id']}", json={"status": "active"}
    ).status_code == 200
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 999_00},
    ).json()
    return {"plan_id": plan["id"], "price_id": price["id"]}


def _make_subscriptions(
    client: TestClient, count: int, *, catalog: dict
) -> list[dict]:
    """Create ``count`` subscriptions (one open invoice each) under one plan."""
    customer_ids = _customer_ids(count)
    subscriptions: list[dict] = []
    for customer_id in customer_ids:
        response = client.post(
            "/api/v1/subscriptions",
            json={
                "customer_id": customer_id,
                "plan_id": catalog["plan_id"],
                "price_id": catalog["price_id"],
            },
        )
        assert response.status_code == 201, response.text
        subscription = response.json()
        invoices = client.get(
            "/api/v1/invoices", params={"subscription_id": subscription["id"]}
        ).json()
        assert len(invoices) == 1
        assert invoices[0]["status"] == "open"
        subscriptions.append(
            {"subscription": subscription, "invoice": invoices[0]}
        )
    return subscriptions


def _make_both_arms(
    client: TestClient, *, percent: int, minimum: int = 2
) -> tuple[list[dict], list[dict]]:
    """Create subscriptions until both holdout arms have ``minimum`` rows."""
    _login(client, ADMIN)
    catalog = _create_catalog(client)
    treated: list[dict] = []
    control: list[dict] = []
    while len(treated) < minimum or len(control) < minimum:
        for row in _make_subscriptions(client, max(4, minimum), catalog=catalog):
            bucket = holdout_bucket(uuid.UUID(row["invoice"]["id"]))
            if bucket < percent:
                control.append(row)
            else:
                treated.append(row)
    return treated[:minimum], control[:minimum]


def _set_due_and_arm(
    rows: list[dict], *, due: datetime, arm: bool | None
) -> None:
    session = _session()
    try:
        for row in rows:
            invoice = session.get(Invoice, uuid.UUID(row["invoice"]["id"]))
            assert invoice is not None
            invoice.due_date = due
            if arm is not None:
                invoice.dunning_holdout = arm
        session.commit()
    finally:
        session.close()


def _add_failed_payment(
    row: dict, *, at: datetime, code: str = "insufficient_funds"
) -> None:
    session = _session()
    try:
        invoice_id = uuid.UUID(row["invoice"]["id"])
        invoice = session.get(Invoice, invoice_id)
        assert invoice is not None
        session.add(
            Payment(
                invoice_id=invoice_id,
                customer_id=invoice.customer_id,
                gateway="mock",
                gateway_payment_id=f"fail-{uuid.uuid4()}",
                amount_minor=invoice.total_minor,
                currency=invoice.currency,
                status=PaymentStatus.failed,
                decline_code=code,
                decline_class=DeclineClass.soft,
                decline_message="test decline",
                created_at=at,
                succeeded_at=None,
            )
        )
        session.commit()
    finally:
        session.close()


def _pay_invoice(row: dict, *, at: datetime) -> None:
    session = _session()
    try:
        invoice_id = uuid.UUID(row["invoice"]["id"])
        invoice = session.get(Invoice, invoice_id)
        assert invoice is not None
        session.add(
            Payment(
                invoice_id=invoice_id,
                customer_id=invoice.customer_id,
                gateway="mock",
                gateway_payment_id=f"ok-{uuid.uuid4()}",
                amount_minor=invoice.total_minor,
                currency=invoice.currency,
                status=PaymentStatus.succeeded,
                created_at=at,
                succeeded_at=at,
            )
        )
        invoice.status = InvoiceStatus.paid
        invoice.amount_paid_minor = invoice.total_minor
        invoice.paid_at = at
        session.commit()
    finally:
        session.close()


def _ladder(now: datetime) -> dict:
    session = _session()
    try:
        stats = run_dunning_ladder(session, now=now)
        session.commit()
        return dict(stats)
    finally:
        session.close()


def _invoice_row(row: dict) -> tuple[Invoice, Subscription, list[DunningAttempt]]:
    session = _session()
    try:
        invoice = session.get(Invoice, uuid.UUID(row["invoice"]["id"]))
        assert invoice is not None
        subscription = session.get(
            Subscription, uuid.UUID(row["subscription"]["id"])
        )
        assert subscription is not None
        attempts = list(
            session.scalars(
                select(DunningAttempt).where(
                    DunningAttempt.invoice_id == invoice.id
                )
            )
        )
        session.expunge_all()
        return invoice, subscription, attempts
    finally:
        session.close()


def test_holdout_bucket_is_deterministic_and_matches_guidance() -> None:
    invoice_id = uuid.UUID("11111111-2222-3333-4444-555555555555")
    assert holdout_bucket(invoice_id) == holdout_bucket(invoice_id)
    assert 0 <= holdout_bucket(invoice_id) < 100
    assert is_holdout(invoice_id, 0) is False
    assert is_holdout(invoice_id, 100) is True
    assert is_holdout(invoice_id, holdout_bucket(invoice_id) + 1) is True
    assert is_holdout(invoice_id, holdout_bucket(invoice_id)) is False


def test_ladder_skips_control_invoices_and_persists_the_arm(
    client: TestClient, holdout_percent
) -> None:
    holdout_percent(50)
    treated, control = _make_both_arms(client, percent=50)
    rows = treated + control
    _set_due_and_arm(rows, due=NOW - timedelta(days=10), arm=None)
    # A failed payment means the treated arm has something to retry against;
    # the control arm must stay untouched even with the same failure.
    for row in rows:
        _add_failed_payment(row, at=NOW - timedelta(days=9))

    stats = _ladder(NOW)
    assert stats["holdout_skipped"] == len(control)
    assert stats["reminders_sent"] >= len(treated) * 2
    assert stats["final_notices"] >= len(treated)
    assert stats["suspensions"] >= len(treated)

    for row in treated:
        invoice, subscription, attempts = _invoice_row(row)
        assert invoice.dunning_holdout is False
        assert len(attempts) >= 4
        assert subscription.status is SubscriptionStatus.expired

    for row in control:
        invoice, subscription, attempts = _invoice_row(row)
        assert invoice.dunning_holdout is True
        # No retry, reminder, final notice or suspension.
        assert attempts == []
        assert invoice.status is InvoiceStatus.open
        assert subscription.status is SubscriptionStatus.active

    # The arm is persisted: disabling the holdout later does not sweep the
    # historical control invoices into the ladder.
    holdout_percent(0)
    second = _ladder(NOW + timedelta(days=1))
    assert second["holdout_skipped"] == len(control)
    for row in control:
        invoice, subscription, attempts = _invoice_row(row)
        assert attempts == []
        assert subscription.status is SubscriptionStatus.active

    # Control invoices can still be paid through the normal flow.
    session = _session()
    try:
        control_invoice = session.get(
            Invoice, uuid.UUID(control[0]["invoice"]["id"])
        )
        assert control_invoice is not None
        control_invoice.status = InvoiceStatus.paid
        session.commit()
    finally:
        session.close()


def test_disabled_holdout_processes_every_invoice(
    client: TestClient, holdout_percent
) -> None:
    holdout_percent(0)
    _login(client, ADMIN)
    rows = _make_subscriptions(
        client, 3, catalog=_create_catalog(client)
    )
    _set_due_and_arm(rows, due=NOW - timedelta(days=1), arm=None)
    stats = _ladder(NOW)
    assert stats["holdout_skipped"] == 0
    assert stats["reminders_sent"] == 3
    for row in rows:
        invoice, _, attempts = _invoice_row(row)
        assert invoice.dunning_holdout is False
        assert len(attempts) == 1


def test_recovery_report_compares_treated_and_control_arms(
    client: TestClient, holdout_percent
) -> None:
    holdout_percent(50)
    treated, control = _make_both_arms(client, percent=50, minimum=2)
    due = NOW - timedelta(days=10)
    _set_due_and_arm(treated + control, due=due, arm=None)
    # Treated: both recovered, one after 2 days and one after 4 days.
    for row, days in zip(treated, (2, 4), strict=True):
        _add_failed_payment(row, at=due + timedelta(days=1))
        _pay_invoice(row, at=due + timedelta(days=days))
    # Control: both unrecovered - each has a decline but no success.
    for row in control:
        _add_failed_payment(row, at=due + timedelta(days=1))

    # An invoice that was paid at issuance (never overdue) is not in the
    # cohort even though it has a succeeded payment.
    clean = _make_subscriptions(client, 1, catalog=_create_catalog(client))[0]
    _set_due_and_arm([clean], due=due, arm=None)
    _pay_invoice(clean, at=due + timedelta(hours=1))

    session = _session()
    try:
        report = RecoveryService(session, now=NOW).report(
            window_days=30, recovery_window_days=30
        ).as_dict()
    finally:
        session.close()

    holdout = report["holdout"]
    assert holdout["available"] is True
    assert holdout["holdout_percent"] == 50
    assert holdout["treated"] == {
        "invoices": 2,
        "recovered": 2,
        "recovery_rate": 1.0,
        "median_days_to_recovery": 3.0,
    }
    assert holdout["control"] == {
        "invoices": 2,
        "recovered": 0,
        "recovery_rate": 0.0,
        "median_days_to_recovery": None,
    }
    assert holdout["absolute_lift"] == 1.0
    assert holdout["relative_lift"] is None
    # With two invoices per arm the smallest two-sided Fisher p-value is 0.333.
    assert holdout["p_value"] == pytest.approx(0.333333, abs=1e-5)
    assert holdout["significant"] is False
    assert "sha256" in holdout["assignment"]
    assert "causal" in holdout["note"]
    # The observational blocks are unchanged and still event-level.
    assert report["totals"]["declines"] == 4
    assert report["totals"]["recovered"] == 2


def test_recovery_report_uses_persisted_arm_and_finds_significant_lift(
    client: TestClient, holdout_percent
) -> None:
    holdout_percent(10)
    _login(client, ADMIN)
    rows = _make_subscriptions(client, 12, catalog=_create_catalog(client))
    due = NOW - timedelta(days=10)
    # Assign arms by hand to simulate persisted ladder decisions; 10% hash
    # buckets would otherwise split 12 invoices unpredictably.
    treated, control = rows[:6], rows[6:]
    _set_due_and_arm(treated, due=due, arm=False)
    _set_due_and_arm(control, due=due, arm=True)
    for row in treated:
        _add_failed_payment(row, at=due + timedelta(days=1))
        _pay_invoice(row, at=due + timedelta(days=3))
    for row in control:
        _add_failed_payment(row, at=due + timedelta(days=1))

    session = _session()
    try:
        holdout = RecoveryService(session, now=NOW).report(
            window_days=30, recovery_window_days=30
        ).as_dict()["holdout"]
    finally:
        session.close()

    assert holdout["available"] is True
    assert holdout["treated"]["invoices"] == 6
    assert holdout["treated"]["recovered"] == 6
    assert holdout["control"]["invoices"] == 6
    assert holdout["control"]["recovered"] == 0
    assert holdout["absolute_lift"] == 1.0
    assert holdout["p_value"] == pytest.approx(0.002165, abs=1e-5)
    assert holdout["significant"] is True


def test_recovery_report_handles_missing_arm_and_disabled_holdout(
    client: TestClient, holdout_percent
) -> None:
    _login(client, ADMIN)
    rows = _make_subscriptions(client, 2, catalog=_create_catalog(client))
    due = NOW - timedelta(days=10)
    for row in rows:
        _add_failed_payment(row, at=due + timedelta(days=1))

    # 0%: holdout disabled, no causal claim is made.
    holdout_percent(0)
    _set_due_and_arm(rows, due=due, arm=None)
    session = _session()
    try:
        disabled = RecoveryService(session, now=NOW).report().as_dict()["holdout"]
    finally:
        session.close()
    assert disabled["available"] is False
    assert disabled["holdout_percent"] == 0
    assert disabled["treated"]["invoices"] == 0
    assert disabled["control"]["invoices"] == 0
    assert disabled["absolute_lift"] is None
    assert disabled["p_value"] is None
    assert disabled["significant"] is False
    assert "disabled" in disabled["note"]

    # Enabled, but all invoices happen to fall on one side: no comparison.
    holdout_percent(1)
    _set_due_and_arm(rows, due=due, arm=False)
    session = _session()
    try:
        one_sided = RecoveryService(session, now=NOW).report().as_dict()["holdout"]
    finally:
        session.close()
    assert one_sided["available"] is False
    assert one_sided["treated"]["invoices"] == 2
    assert one_sided["control"]["invoices"] == 0
    assert one_sided["absolute_lift"] is None
    assert one_sided["p_value"] is None

    # A failed payment on an invoice due outside the report window is not in
    # the cohort.
    _set_due_and_arm(rows, due=NOW - timedelta(days=45), arm=False)
    session = _session()
    try:
        excluded = RecoveryService(session, now=NOW).report().as_dict()["holdout"]
    finally:
        session.close()
    assert excluded["available"] is False
    assert excluded["treated"]["invoices"] == 0

    # A success after the recovery window does not count as recovered.
    _set_due_and_arm(rows, due=due, arm=True)
    _pay_invoice(rows[0], at=due + timedelta(days=8))
    session = _session()
    try:
        late = RecoveryService(session, now=NOW).report(
            window_days=30, recovery_window_days=5
        ).as_dict()["holdout"]
        wide = RecoveryService(session, now=NOW).report(
            window_days=30, recovery_window_days=10
        ).as_dict()["holdout"]
    finally:
        session.close()
    assert late["control"] == {
        "invoices": 2,
        "recovered": 0,
        "recovery_rate": 0.0,
        "median_days_to_recovery": None,
    }
    # Still one-sided (all control), so not available, but the recovered
    # count shows the window boundary is honoured.
    assert wide["control"]["recovered"] == 1
    assert wide["available"] is False


def test_endpoint_exposes_holdout_block(client: TestClient) -> None:
    _login(client, STAFF)
    response = client.get(REPORT)
    assert response.status_code == 200, response.text
    body = response.json()
    assert "holdout" in body
    holdout = body["holdout"]
    assert set(holdout) == {
        "available",
        "holdout_percent",
        "assignment",
        "treated",
        "control",
        "absolute_lift",
        "relative_lift",
        "p_value",
        "significant",
        "method",
        "note",
    }
    assert set(holdout["treated"]) == {
        "invoices",
        "recovered",
        "recovery_rate",
        "median_days_to_recovery",
    }
    assert "not causal" in body["note"]
    assert "holdout" in body["note"].lower()
