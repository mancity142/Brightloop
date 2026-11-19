"""Phase 48: billing-integrity checks from the Billing Ops audit.

These tests pin the four defects the independent audit reproduced:
1. a customer could hold two live subscriptions on the same plan;
2. cross-interval plan changes prorated the new plan over the OLD period;
3. resuming after a long pause back-billed an elapsed period;
4. concurrent cycles / plan changes / payments could double-charge.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.db import get_session_factory
from app.core.errors import ConflictError
from app.core.money import round_half_up
from app.core.periods import add_interval
from app.core.proration import prorate_minor
from app.core.security import hash_password
from app.models.catalog import IntervalUnit
from app.models.invoices import Invoice
from app.models.payments import Payment
from app.models.subscriptions import Subscription
from app.models.user import User, UserRole
from app.services.billing_engine import run_billing_cycle
from app.services.payment_service import PaymentService
from app.services.subscription_service import SubscriptionService

ADMIN = "admin@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"
MONTHLY_MINOR = 999_00

pytestmark = pytest.mark.usefixtures("_seed_users")


@pytest.fixture()
def _seed_users(client: TestClient) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        session.add_all(
            [
                User(email=ADMIN, password_hash=hash_password(PASSWORD),
                     full_name="Admin", role=UserRole.admin),
                User(email=CUSTOMER, password_hash=hash_password(PASSWORD),
                     full_name="Customer", role=UserRole.customer),
            ]
        )
        session.commit()
    finally:
        session.close()


def _login(client: TestClient, email: str = ADMIN) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _catalog(client: TestClient, *, annual_price: int | None = None) -> dict:
    _login(client)
    tax = client.post("/api/v1/taxes", json={"name": "GST", "basis_points": 1800}).json()
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()

    def plan(name: str, unit: str, count: int, amount: int) -> dict:
        created = client.post(
            f"/api/v1/products/{product['id']}/plans",
            json={"name": name, "interval_unit": unit, "interval_count": count},
        ).json()
        client.patch(f"/api/v1/plans/{created['id']}", json={"status": "active"})
        price = client.post(
            f"/api/v1/plans/{created['id']}/prices",
            json={"currency": "INR", "unit_amount_minor": amount},
        ).json()
        return {"plan_id": created["id"], "price_id": price["id"]}

    catalog = {
        "tax_rate_id": tax["id"],
        "monthly": plan("Pro", "month", 1, MONTHLY_MINOR),
        "max": plan("Max", "month", 1, 1999_00),
    }
    if annual_price is not None:
        catalog["annual"] = plan("Annual", "year", 1, annual_price)
    return catalog


def _subscribe(client: TestClient, catalog: dict, key: str = "monthly") -> dict:
    body = {
        "customer_id": _customer_id(client),
        "plan_id": catalog[key]["plan_id"],
        "price_id": catalog[key]["price_id"],
        "tax_rate_id": catalog["tax_rate_id"],
    }
    resp = client.post("/api/v1/subscriptions", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _invoices(client: TestClient, subscription_id: str) -> list[dict]:
    return client.get(
        "/api/v1/invoices", params={"subscription_id": subscription_id}
    ).json()


def _shift_period(subscription_id: str, *, start_days: int, end_days: int) -> None:
    session = get_session_factory()()
    try:
        sub = session.get(Subscription, UUID(subscription_id))
        assert sub is not None
        now = datetime.now(UTC)
        sub.current_period_start = now + timedelta(days=start_days)
        sub.current_period_end = now + timedelta(days=end_days)
        session.commit()
    finally:
        session.close()


def _run_concurrently(fn):
    """Run ``fn(session)`` in two threads behind a barrier; return results/errors."""
    barrier = threading.Barrier(2)
    results: list[object] = []
    errors: list[Exception] = []

    def runner() -> None:
        session = get_session_factory()()
        try:
            barrier.wait()
            results.append(fn(session))
            session.commit()
        except Exception as exc:  # the assertion inspects the exception type
            errors.append(exc)
            session.rollback()
        finally:
            session.close()

    threads = [threading.Thread(target=runner) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results, errors


def _make_overdue(invoice_ids: list[str]) -> None:
    """Push invoices past their due date (the billing cycle reads due_date)."""
    session = get_session_factory()()
    try:
        for invoice_id in invoice_ids:
            invoice = session.get(Invoice, UUID(invoice_id))
            assert invoice is not None
            invoice.due_date = datetime.now(UTC) - timedelta(days=2)
        session.commit()
    finally:
        session.close()


def _status(client: TestClient, subscription_id: str) -> str:
    return client.get(f"/api/v1/subscriptions/{subscription_id}").json()["status"]


def _subscribe_and_upgrade(client: TestClient, catalog: dict) -> tuple[dict, list[dict]]:
    """Two open invoices on one subscription: the first period + a proration."""
    sub = _subscribe(client, catalog)
    changed = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={"plan_id": catalog["max"]["plan_id"]},
    )
    assert changed.status_code == 200, changed.text
    invoices = _invoices(client, sub["id"])
    assert len(invoices) == 2
    return sub, invoices


# --------------------------------------------------------------------------- #
# 1. Zero plan overlapping
# --------------------------------------------------------------------------- #


def test_customer_cannot_hold_two_live_subscriptions_on_one_plan(
    client: TestClient,
) -> None:
    catalog = _catalog(client)
    first = _subscribe(client, catalog)

    duplicate = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": _customer_id(client),
            "plan_id": catalog["monthly"]["plan_id"],
            "price_id": catalog["monthly"]["price_id"],
            "tax_rate_id": catalog["tax_rate_id"],
        },
    )
    assert duplicate.status_code == 409, duplicate.text
    assert "live subscription" in duplicate.text

    # Cancelling releases the plan: re-subscribing is a legitimate flow.
    assert client.post(
        f"/api/v1/subscriptions/{first['id']}/cancel", json={}
    ).status_code == 200
    _subscribe(client, catalog)


# --------------------------------------------------------------------------- #
# 2. Cross-interval proration
# --------------------------------------------------------------------------- #


def test_cross_interval_change_uses_the_new_plans_own_interval(
    client: TestClient,
) -> None:
    # Annual plan at 2x the monthly plan's annualised price, so a fair
    # charge exists and is easy to verify.
    annual_price = 2 * 12 * MONTHLY_MINOR
    catalog = _catalog(client, annual_price=annual_price)
    sub = _subscribe(client, catalog)
    _shift_period(sub["id"], start_days=-15, end_days=15)

    reference = datetime.now(UTC)
    preview = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change/preview",
        json={"plan_id": catalog["annual"]["plan_id"]},
    )
    assert preview.status_code == 200, preview.text
    p = preview.json()

    # A year of the new plan, measured from the moment of the change.
    new_period_seconds = int(
        (add_interval(reference, IntervalUnit.year, 1) - reference).total_seconds()
    )
    expected = max(
        0,
        prorate_minor(
            annual_price,
            remaining_seconds=p["remaining_seconds"],
            period_seconds=new_period_seconds,
        )
        - prorate_minor(
            MONTHLY_MINOR,
            remaining_seconds=p["remaining_seconds"],
            period_seconds=p["period_seconds"],
        ),
    )
    assert p["charge_today"]["subtotal_minor"] == expected
    # The old (buggy) math charged the annual price over the remaining
    # MONTH, i.e. ~2.3M minor for two weeks. The honest charge is ~50k.
    assert expected < 200_000

    commit = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={"plan_id": catalog["annual"]["plan_id"]},
    )
    assert commit.status_code == 200, commit.text
    body = commit.json()
    assert body["subscription"]["plan_id"] == catalog["annual"]["plan_id"]
    assert body["invoice"] is not None
    assert abs(body["invoice"]["subtotal_minor"] - expected) <= 5

    tax_on_annual = round_half_up(annual_price, 1800)
    assert body["preview"]["next_invoice"]["total_minor"] == annual_price + tax_on_annual


# --------------------------------------------------------------------------- #
# 3. Resume never back-bills elapsed time
# --------------------------------------------------------------------------- #


def test_resume_after_period_end_starts_a_new_period_now(client: TestClient) -> None:
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    assert client.post(f"/api/v1/subscriptions/{sub['id']}/pause").status_code == 200

    # A long pause: the paid period ended 45 days ago.
    _shift_period(sub["id"], start_days=-75, end_days=-45)

    resumed = client.post(f"/api/v1/subscriptions/{sub['id']}/resume")
    assert resumed.status_code == 200, resumed.text
    body = resumed.json()
    now = datetime.now(UTC)

    new_start = datetime.fromisoformat(body["current_period_start"])
    new_end = datetime.fromisoformat(body["current_period_end"])
    assert abs((new_start - now).total_seconds()) < 10
    assert new_end > now + timedelta(days=27)

    invoices = _invoices(client, sub["id"])
    assert len(invoices) == 2  # first period + the newly started one
    latest = max(invoices, key=lambda inv: inv["period_start"])
    assert abs(
        (datetime.fromisoformat(latest["period_start"]) - now).total_seconds()
    ) < 10
    assert latest["total_minor"] == MONTHLY_MINOR + round_half_up(MONTHLY_MINOR, 1800)

    # The resumed period is current, so the next cycle must not renew it.
    client.post("/api/v1/admin/billing/run").raise_for_status()
    assert len(_invoices(client, sub["id"])) == 2


# --------------------------------------------------------------------------- #
# 4. Concurrency: one invoice, one change, one payment
# --------------------------------------------------------------------------- #


def test_concurrent_billing_runs_issue_exactly_one_renewal_invoice(
    client: TestClient,
) -> None:
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    _shift_period(sub["id"], start_days=-31, end_days=-1)

    now = datetime.now(UTC)

    def cycle(session) -> dict:
        return run_billing_cycle(session, now=now)

    results, errors = _run_concurrently(cycle)
    assert not errors, errors
    assert sum(int(r["renewal_invoices"]) for r in results) == 1

    invoices = _invoices(client, sub["id"])
    assert len(invoices) == 2  # the initial invoice + exactly one renewal
    renewal = max(invoices, key=lambda inv: inv["period_start"])
    assert renewal["period_start"] < renewal["period_end"]


def test_concurrent_plan_changes_charge_once(client: TestClient) -> None:
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    _shift_period(sub["id"], start_days=-15, end_days=15)

    def change_to_max(session) -> str:
        actor = session.scalar(select(User).where(User.email == ADMIN))
        assert actor is not None
        SubscriptionService(session).change_plan(
            UUID(sub["id"]),
            actor=actor,
            plan_id=UUID(catalog["max"]["plan_id"]),
            price_id=None,
            quantity=None,
        )
        return "changed"

    results, errors = _run_concurrently(change_to_max)
    assert len(results) == 1
    assert len(errors) == 1 and isinstance(errors[0], ConflictError)

    # Initial invoice + exactly one proration invoice.
    invoices = _invoices(client, sub["id"])
    assert len(invoices) == 2, [inv["number"] for inv in invoices]


def test_concurrent_payments_apply_exactly_once(client: TestClient) -> None:
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoices(client, sub["id"])[0]
    total = invoice["total_minor"]

    def pay(session) -> str:
        actor = session.scalar(select(User).where(User.email == ADMIN))
        assert actor is not None
        PaymentService(session).record_manual(
            UUID(invoice["id"]),
            actor=actor,
            amount_minor=total,
            note="concurrent payment",
        )
        return "paid"

    results, errors = _run_concurrently(pay)
    assert len(results) == 1
    assert len(errors) == 1

    session = get_session_factory()()
    try:
        paid = session.scalar(
            select(func.count()).select_from(Payment).where(
                Payment.invoice_id == UUID(invoice["id"])
            )
        )
        db_invoice = session.get(Invoice, UUID(invoice["id"]))
        assert db_invoice is not None
        assert int(paid or 0) == 1
        assert db_invoice.amount_paid_minor == total
        assert db_invoice.status.value == "paid"
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# 5. Cross-rule consistency (Phase 49)
# --------------------------------------------------------------------------- #


def test_plan_change_into_an_already_held_plan_is_rejected(
    client: TestClient,
) -> None:
    """Changing A -> B while a live B exists must not mint a duplicate B.

    Stacking different plans is legal, so the guard belongs to the plan
    change path too - without it the database index raised an unhandled
    500 instead of a clean 409.
    """
    catalog = _catalog(client)
    first = _subscribe(client, catalog)  # Pro
    _subscribe(client, catalog, "max")  # Max (different plan: stacking is allowed)

    preview = client.post(
        f"/api/v1/subscriptions/{first['id']}/plan-change/preview",
        json={"plan_id": catalog["max"]["plan_id"]},
    )
    assert preview.status_code == 409, preview.text
    assert "live subscription" in preview.text

    change = client.post(
        f"/api/v1/subscriptions/{first['id']}/plan-change",
        json={"plan_id": catalog["max"]["plan_id"]},
    )
    assert change.status_code == 409, change.text
    assert "live subscription" in change.text

    # Neither the plan nor the invoice count moved.
    unchanged = client.get(f"/api/v1/subscriptions/{first['id']}").json()
    assert unchanged["plan_id"] == catalog["monthly"]["plan_id"]
    assert len(_invoices(client, first["id"])) == 1


def test_voiding_the_last_overdue_invoice_restores_active(
    client: TestClient,
) -> None:
    """Waiving the only overdue charge must release a past_due subscription.

    Before Phase 49, voiding it left the subscription past_due forever with
    nothing to pay and no API that could restore it.
    """
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoices(client, sub["id"])[0]
    _make_overdue([invoice["id"]])
    client.post("/api/v1/admin/billing/run").raise_for_status()
    assert _status(client, sub["id"]) == "past_due"

    voided = client.post(f"/api/v1/invoices/{invoice['id']}/void")
    assert voided.status_code == 200, voided.text
    assert _status(client, sub["id"]) == "active"
    assert all(inv["status"] == "void" for inv in _invoices(client, sub["id"]))


def test_voiding_one_of_two_overdue_invoices_keeps_past_due(
    client: TestClient,
) -> None:
    """past_due is a property of the account, not of a single invoice."""
    catalog = _catalog(client)
    sub, invoices = _subscribe_and_upgrade(client, catalog)
    _make_overdue([inv["id"] for inv in invoices])
    client.post("/api/v1/admin/billing/run").raise_for_status()
    assert _status(client, sub["id"]) == "past_due"

    assert client.post(f"/api/v1/invoices/{invoices[0]['id']}/void").status_code == 200
    assert _status(client, sub["id"]) == "past_due"

    assert client.post(f"/api/v1/invoices/{invoices[1]['id']}/void").status_code == 200
    assert _status(client, sub["id"]) == "active"


def test_paying_one_of_two_overdue_invoices_keeps_past_due(
    client: TestClient,
) -> None:
    """Paying one invoice must not clear past_due while another stays overdue.

    Before Phase 49 the subscription flipped active, re-opened self-service
    plan changes for one cycle, then flipped back on the next billing run.
    """
    catalog = _catalog(client)
    sub, invoices = _subscribe_and_upgrade(client, catalog)
    _make_overdue([inv["id"] for inv in invoices])
    client.post("/api/v1/admin/billing/run").raise_for_status()
    assert _status(client, sub["id"]) == "past_due"

    first_payment = client.post(
        f"/api/v1/invoices/{invoices[1]['id']}/payments",
        json={"amount_minor": invoices[1]["total_minor"], "note": "one of two"},
    )
    assert first_payment.status_code == 201, first_payment.text
    assert _status(client, sub["id"]) == "past_due"

    second_payment = client.post(
        f"/api/v1/invoices/{invoices[0]['id']}/payments",
        json={"amount_minor": invoices[0]["total_minor"], "note": "last one"},
    )
    assert second_payment.status_code == 201, second_payment.text
    assert _status(client, sub["id"]) == "active"
