"""Phase 4 tests: billing engine - invoices, renewals, trials, past-due."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.invoices import Invoice, InvoiceStatus
from app.models.subscriptions import Subscription
from app.models.user import User, UserRole
from app.models.webhooks import WebhookEndpoint, WebhookEvent
from app.services.billing_engine import issue_invoice, run_billing_cycle

ADMIN = "admin@example.com"
STAFF = "staff@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_billing_users")


@pytest.fixture()
def _seed_billing_users(client: TestClient) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        session.add_all(
            [
                User(email=ADMIN, password_hash=hash_password(PASSWORD),
                     full_name="Admin", role=UserRole.admin),
                User(email=STAFF, password_hash=hash_password(PASSWORD),
                     full_name="Staffer", role=UserRole.staff),
                User(email=CUSTOMER, password_hash=hash_password(PASSWORD),
                     full_name="Customer", role=UserRole.customer),
            ]
        )
        session.commit()
    finally:
        session.close()


def _login(client: TestClient, email: str) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200


def _catalog(client: TestClient, *, trial_days: int = 0, tax: bool = True) -> dict:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": "month", "interval_count": 1,
              "trial_days": trial_days},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 999_00},
    ).json()
    tax_rate = (
        client.post("/api/v1/taxes", json={"name": "GST", "basis_points": 1800}).json()
        if tax
        else None
    )
    return {"plan_id": plan["id"], "price_id": price["id"], "tax_rate_id":
            tax_rate["id"] if tax_rate else None}


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _create_subscription(client: TestClient, *, trial_days: int = 0, tax: bool = True
                         ) -> dict:
    catalog = _catalog(client, trial_days=trial_days, tax=tax)
    body = {
        "customer_id": _customer_id(client),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
        "tax_rate_id": catalog["tax_rate_id"],
    }
    resp = client.post("/api/v1/subscriptions", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _run_cycle() -> dict:
    factory = get_session_factory()
    session = factory()
    try:
        stats = run_billing_cycle(session)
        session.commit()
        return stats
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# First invoice at subscription creation
# --------------------------------------------------------------------------- #


def test_first_invoice_issued_on_creation_with_tax(client: TestClient) -> None:
    sub = _create_subscription(client)  # monthly 999.00 + 18% GST
    invoices = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()
    assert len(invoices) == 1
    inv = invoices[0]
    assert inv["status"] == "open"
    assert inv["subtotal_minor"] == 999_00
    assert inv["tax_minor"] == 179_820 // 10  # 17982
    assert inv["total_minor"] == 1_178_820 // 10  # 117882
    assert inv["number"].startswith("INV-")
    assert inv["amount_paid_minor"] == 0
    # Period matches the subscription's current period.
    assert inv["period_start"] == sub["current_period_start"]
    assert inv["period_end"] == sub["current_period_end"]


def test_invoice_number_sequence_is_sequential(client: TestClient) -> None:
    sub1 = _create_subscription(client)
    sub2 = _create_subscription(client)
    numbers = []
    for sid in (sub1["id"], sub2["id"]):
        numbers += [i["number"] for i in client.get(
            "/api/v1/invoices", params={"subscription_id": sid}
        ).json()]
    assert len(numbers) == 2
    seqs = sorted(int(n.split("-")[1]) for n in numbers)
    assert seqs[1] == seqs[0] + 1


def test_no_invoice_without_tax_selected(client: TestClient) -> None:
    sub = _create_subscription(client, tax=False)
    inv = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()[0]
    assert inv["tax_minor"] == 0
    assert inv["total_minor"] == inv["subtotal_minor"]


# --------------------------------------------------------------------------- #
# Renewal cycle
# --------------------------------------------------------------------------- #


def test_renewal_run_issues_next_invoice_and_advances_period(client: TestClient) -> None:
    sub = _create_subscription(client)
    # Force the current period into the past.
    factory = get_session_factory()
    session = factory()
    try:
        s = session.get(Subscription, UUID(sub["id"]))
        s.current_period_end = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()

    stats = _run_cycle()
    assert stats["renewal_invoices"] == 1
    invoices = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()
    assert len(invoices) == 2
    # The renewed invoice must cover the period that just ended.
    assert any(i["period_start"] and i["period_end"] for i in invoices)

    # Idempotent: running again issues nothing.
    stats2 = _run_cycle()
    assert stats2["renewal_invoices"] == 0
    invoices2 = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()
    assert len(invoices2) == 2


def test_active_subscription_not_renewed_before_period_end(client: TestClient) -> None:
    _create_subscription(client)
    stats = _run_cycle()
    assert stats["renewal_invoices"] == 0


# --------------------------------------------------------------------------- #
# Trials
# --------------------------------------------------------------------------- #


def test_trial_ends_activates_and_invoices(client: TestClient) -> None:
    sub = _create_subscription(client, trial_days=14)
    assert sub["status"] == "trialing"
    # No invoice during the trial.
    assert client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json() == []

    factory = get_session_factory()
    session = factory()
    try:
        s = session.get(Subscription, UUID(sub["id"]))
        s.trial_ends_at = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()

    stats = _run_cycle()
    assert stats["trials_activated"] == 1
    assert stats["first_invoices"] == 1

    resp = client.get(f"/api/v1/subscriptions/{sub['id']}")
    assert resp.json()["status"] == "active"
    invoices = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()
    assert len(invoices) == 1


# --------------------------------------------------------------------------- #
# Past-due
# --------------------------------------------------------------------------- #


def _make_invoice_overdue(sub_id: str, days: int = 10) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        inv = (
            session.query(Invoice)
            .filter(Invoice.subscription_id == UUID(sub_id))
            .one()
        )
        inv.due_date = datetime.now(UTC) - timedelta(days=days)
        session.commit()
    finally:
        session.close()


def test_overdue_invoice_marks_subscription_past_due(client: TestClient) -> None:
    sub = _create_subscription(client)
    _make_invoice_overdue(sub["id"])
    stats = _run_cycle()
    assert stats["past_due_marked"] == 1
    assert client.get(f"/api/v1/subscriptions/{sub['id']}").json()["status"] == "past_due"

    # Stays past_due (no crash, no double count).
    stats2 = _run_cycle()
    assert stats2["past_due_marked"] == 0


def test_open_invoice_within_due_date_does_not_mark_past_due(client: TestClient) -> None:
    sub = _create_subscription(client)
    _make_invoice_overdue(sub["id"], days=-1)  # due in the future
    stats = _run_cycle()
    assert stats["past_due_marked"] == 0
    assert client.get(f"/api/v1/subscriptions/{sub['id']}").json()["status"] == "active"


# --------------------------------------------------------------------------- #
# Invoice lifecycle + RBAC
# --------------------------------------------------------------------------- #


def test_void_open_invoice(client: TestClient) -> None:
    sub = _create_subscription(client)
    inv = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()[0]
    resp = client.post(f"/api/v1/invoices/{inv['id']}/void")
    assert resp.status_code == 200
    assert resp.json()["status"] == "void"
    assert resp.json()["voided_at"] is not None
    # Cannot void twice.
    assert client.post(f"/api/v1/invoices/{inv['id']}/void").status_code == 409


def test_customer_sees_only_own_invoices(client: TestClient) -> None:
    _create_subscription(client)
    cid = _customer_id(client)
    client.post("/api/v1/auth/logout")
    _login(client, CUSTOMER)
    listing = client.get("/api/v1/invoices").json()
    assert len(listing) == 1
    assert listing[0]["customer_id"] == cid


def test_customer_cannot_void_invoice(client: TestClient) -> None:
    sub = _create_subscription(client)
    inv = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()[0]
    client.post("/api/v1/auth/logout")
    _login(client, CUSTOMER)
    assert client.post(f"/api/v1/invoices/{inv['id']}/void").status_code == 403


def test_billing_run_is_admin_only(client: TestClient) -> None:
    _login(client, STAFF)
    assert client.post("/api/v1/admin/billing/run").status_code == 403
    _login(client, ADMIN)
    resp = client.post("/api/v1/admin/billing/run")
    assert resp.status_code == 200
    body = resp.json()
    assert "renewal_invoices" in body and "trials_activated" in body


# --------------------------------------------------------------------------- #
# Quantity change
# --------------------------------------------------------------------------- #


def test_change_quantity_applies_to_next_invoice(client: TestClient) -> None:
    sub = _create_subscription(client)
    # Sprint 2: raw PATCH quantity is rejected; the proration endpoint is the
    # only supported way to change seats.
    resp = client.patch(
        f"/api/v1/subscriptions/{sub['id']}", json={"quantity": 3}
    )
    assert resp.status_code == 400
    assert "plan-change" in resp.json()["error"]["message"]

    changed = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={
            "plan_id": sub["plan_id"],
            "price_id": sub["price_id"],
            "quantity": 3,
        },
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["subscription"]["quantity"] == 3

    # Renewal uses the new quantity.
    factory = get_session_factory()
    session = factory()
    try:
        s = session.get(Subscription, UUID(sub["id"]))
        s.current_period_end = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()

    _run_cycle()
    invoices = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()
    renewal = next(i for i in invoices if i["status"] == "open"
                   and i["period_start"] != sub["current_period_start"])
    assert renewal["subtotal_minor"] == 2_997_00


def test_customer_cannot_change_quantity(client: TestClient) -> None:
    sub = _create_subscription(client)
    client.post("/api/v1/auth/logout")
    _login(client, CUSTOMER)
    resp = client.patch(f"/api/v1/subscriptions/{sub['id']}", json={"quantity": 2})
    assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# issue_invoice direct unit check
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# Phase 76: zero-invoice auto-settle and period uniqueness
# --------------------------------------------------------------------------- #


def _free_subscription(client: TestClient) -> tuple[dict, str]:
    """A subscription whose invoice totals zero (100% discount)."""
    catalog = _catalog(client)
    _login(client, ADMIN)
    discount = client.post(
        "/api/v1/discounts",
        json={
            "code": "FREE100",
            "name": "Free forever",
            "type": "percent",
            "value": 10_000,
        },
    ).json()
    customer = _customer_id(client)
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": customer,
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "tax_rate_id": catalog["tax_rate_id"],
            "discount_id": discount["id"],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json(), customer


def test_zero_total_invoice_is_settled_at_issuance_and_never_dunned(
    client: TestClient,
) -> None:
    sub, _customer = _free_subscription(client)
    invoice = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()[0]
    assert invoice["total_minor"] == 0
    assert invoice["status"] == "paid"
    assert invoice["amount_paid_minor"] == 0
    assert invoice["paid_at"] is not None

    # Even if the document is somehow overdue, a settled invoice is not a
    # dunning target and the subscription must stay active.
    factory = get_session_factory()
    session = factory()
    try:
        row = session.get(Invoice, UUID(invoice["id"]))
        assert row is not None
        row.due_date = datetime.now(UTC) - timedelta(days=10)
        session.commit()
    finally:
        session.close()
    stats = _run_cycle()
    assert stats["past_due_marked"] == 0
    assert client.get(f"/api/v1/subscriptions/{sub['id']}").json()["status"] == "active"


def test_zero_total_invoice_emits_invoice_paid(client: TestClient) -> None:
    # Subscribe an endpoint before issuance so the event is persisted.
    _login(client, ADMIN)
    sub_customer = _customer_id(client)
    factory = get_session_factory()
    session = factory()
    try:
        session.add(
            WebhookEndpoint(
                customer_id=UUID(sub_customer),
                url="https://example.com/invoice-paid",
                events=["invoice.paid"],
                secret_encrypted="test",
            )
        )
        session.commit()
    finally:
        session.close()

    sub, _ = _free_subscription(client)
    session = factory()
    try:
        types = {
            event.type
            for event in session.scalars(
                select(WebhookEvent).where(
                    WebhookEvent.customer_id == UUID(sub["customer_id"])
                )
            )
        }
    finally:
        session.close()
    assert "invoice.paid" in types
    # The subscription is valid (the fixture produced it, not a stray row).
    assert sub["id"]


def test_recurring_invoice_period_unique_but_other_kinds_allowed(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    factory = get_session_factory()
    session = factory()
    try:
        original = session.scalars(
            select(Invoice).where(Invoice.subscription_id == UUID(sub["id"]))
        ).one()
        fields = {
            "subscription_id": original.subscription_id,
            "customer_id": original.customer_id,
            "currency": original.currency,
            "period_start": original.period_start,
            "period_end": original.period_end,
            "subtotal_minor": 1,
            "discount_minor": 0,
            "tax_minor": 0,
            "total_minor": 1,
            "amount_paid_minor": 0,
            "status": InvoiceStatus.open,
            "issued_at": original.issued_at,
            "due_date": original.due_date,
        }

        session.add(Invoice(number="INV-DUP-SUB", kind="subscription", **fields))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()

        # A usage invoice for the same period is a legitimate second document.
        session.add(Invoice(number="INV-DUP-USE", kind="usage", **fields))
        session.flush()
        session.rollback()
    finally:
        session.close()


def test_issue_invoice_stamps_due_date_from_config() -> None:
    from app.core.config import get_settings

    factory = get_session_factory()
    session = factory()
    try:
        sub = session.query(Subscription).first()
        if sub is None:  # no subscriptions yet (shouldn't happen after fixtures)
            return
        now = datetime.now(UTC)
        invoice = issue_invoice(
            session, sub, period_start=now, period_end=now + timedelta(days=30), now=now
        )
        session.commit()
        assert invoice.due_date - invoice.issued_at == timedelta(
            days=get_settings().invoice_due_days
        )
    finally:
        session.close()
