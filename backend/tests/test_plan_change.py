"""Phase 44 tests: plan change with proration preview (DECISIONS-051).

Policy under test: a change is immediate; the customer is invoiced only
the POSITIVE difference between the new and the old plan's value for the
remainder of the current period. Unused value is never refunded, and the
preview uses the very same money path as the invoice it precedes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
from app.core.money import round_half_up
from app.core.periods import add_interval
from app.core.proration import prorate_minor
from app.core.security import hash_password
from app.models.catalog import IntervalUnit, Price
from app.models.invoices import Invoice
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.billing_engine import run_billing_cycle

ADMIN = "admin@example.com"
STAFF = "staff@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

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


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _setup(client: TestClient, *, trial_days: int = 0) -> dict:
    """Two active monthly plans (Pro 999.00, Max 2999.00) + 18% GST."""
    _login(client, ADMIN)
    tax = client.post("/api/v1/taxes", json={"name": "GST", "basis_points": 1800}).json()
    plans: dict[str, dict] = {}
    for name, amount in (("Pro", 999_00), ("Max", 2999_00)):
        product = client.post("/api/v1/products", json={"name": f"{name} product"}).json()
        plan = client.post(
            f"/api/v1/products/{product['id']}/plans",
            json={"name": name, "interval_unit": "month", "interval_count": 1,
                  "trial_days": trial_days},
        ).json()
        client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
        price = client.post(
            f"/api/v1/plans/{plan['id']}/prices",
            json={"currency": "INR", "unit_amount_minor": amount},
        ).json()
        plans[name] = {"plan_id": plan["id"], "price_id": price["id"]}
    return {"tax_rate_id": tax["id"], "plans": plans}


def _subscribe(client: TestClient, setup: dict, plan: str) -> dict:
    body = {
        "customer_id": _customer_id(client),
        "plan_id": setup["plans"][plan]["plan_id"],
        "price_id": setup["plans"][plan]["price_id"],
        "tax_rate_id": setup["tax_rate_id"],
    }
    resp = client.post("/api/v1/subscriptions", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _change_body(setup: dict, plan: str) -> dict:
    return {"plan_id": setup["plans"][plan]["plan_id"]}


def _invoices(client: TestClient, subscription_id: str) -> list[dict]:
    return client.get("/api/v1/invoices", params={"subscription_id": subscription_id}).json()


def _shift_period(subscription_id: str, *, start_days: int, end_days: int) -> None:
    """Move the current period relative to now (deterministic proration)."""
    factory = get_session_factory()
    session = factory()
    try:
        sub = session.get(Subscription, UUID(subscription_id))
        assert sub is not None
        now = datetime.now(UTC)
        sub.current_period_start = now + timedelta(days=start_days)
        sub.current_period_end = now + timedelta(days=end_days)
        session.commit()
    finally:
        session.close()


def _expire_period(subscription_id: str) -> datetime:
    factory = get_session_factory()
    session = factory()
    try:
        sub = session.get(Subscription, UUID(subscription_id))
        assert sub is not None
        sub.current_period_end = datetime.now(UTC) - timedelta(seconds=5)
        session.commit()
        return sub.current_period_end
    finally:
        session.close()


def _run_cycle() -> None:
    factory = get_session_factory()
    session = factory()
    try:
        run_billing_cycle(session)
        session.commit()
    finally:
        session.close()


def _set_status(subscription_id: str, status: SubscriptionStatus) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        sub = session.get(Subscription, UUID(subscription_id))
        assert sub is not None
        sub.status = status
        session.commit()
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Upgrade: preview, then invoice with the identical numbers
# --------------------------------------------------------------------------- #


def test_upgrade_preview_is_read_only_and_commit_invoices_the_difference(
    client: TestClient,
) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    _shift_period(sub["id"], start_days=-20, end_days=10)
    url = f"/api/v1/subscriptions/{sub['id']}/plan-change"

    preview = client.post(f"{url}/preview", json=_change_body(setup, "Max"))
    assert preview.status_code == 200, preview.text
    p = preview.json()

    assert p["effective"] == "immediate"
    # A third of the 30-day period remains; old value Rs 999 -> ~33,300 minor units.
    assert 32_000 < p["old_remaining_value_minor"] < 34_500
    # The new plan is prorated against its OWN calendar month (28-31 days,
    # Phase 48), so the expectation must be derived, not hardcoded: a
    # hardcoded 30-day month fails every 31-day month (e.g. December).
    new_subtotal = p["new_unit_amount_minor"] * p["new_quantity"]
    period_end = datetime.fromisoformat(p["period_end"])
    proration_now = period_end - timedelta(seconds=p["remaining_seconds"])
    new_period_seconds = int(
        (add_interval(proration_now, IntervalUnit.month, 1) - proration_now).total_seconds()
    )
    expected_new_remaining = prorate_minor(
        new_subtotal,
        remaining_seconds=p["remaining_seconds"],
        period_seconds=new_period_seconds,
    )
    assert p["new_remaining_value_minor"] == expected_new_remaining
    assert (
        p["charge_today"]["subtotal_minor"]
        == p["new_remaining_value_minor"] - p["old_remaining_value_minor"]
    )
    assert p["charge_today"]["subtotal_minor"] > 0
    net = p["charge_today"]["subtotal_minor"]
    assert p["charge_today"]["tax_minor"] == round_half_up(net, 1800)
    assert p["charge_today"]["total_minor"] == net + p["charge_today"]["tax_minor"]
    assert p["credit_forfeited_minor"] == 0
    # Next renewal: the full new price, 18% GST on top.
    assert p["next_invoice"]["subtotal_minor"] == 2999_00
    assert p["next_invoice"]["tax_minor"] == round_half_up(2999_00, 1800)

    # Preview must not mutate anything or issue an invoice.
    unchanged = client.get(f"/api/v1/subscriptions/{sub['id']}").json()
    assert unchanged["plan_id"] == setup["plans"]["Pro"]["plan_id"]
    assert unchanged["unit_amount_minor"] == 999_00
    assert len(_invoices(client, sub["id"])) == 1

    commit = client.post(url, json=_change_body(setup, "Max"))
    assert commit.status_code == 200, commit.text
    body = commit.json()

    assert body["subscription"]["plan_id"] == setup["plans"]["Max"]["plan_id"]
    assert body["subscription"]["price_id"] == setup["plans"]["Max"]["price_id"]
    assert body["subscription"]["unit_amount_minor"] == 2999_00

    # The invoice uses exactly the money in the same response's preview.
    assert body["invoice"] is not None
    assert body["invoice"]["subtotal_minor"] == body["preview"]["charge_today"]["subtotal_minor"]
    assert body["invoice"]["discount_minor"] == body["preview"]["charge_today"]["discount_minor"]
    assert body["invoice"]["tax_minor"] == body["preview"]["charge_today"]["tax_minor"]
    assert body["invoice"]["total_minor"] == body["preview"]["charge_today"]["total_minor"]
    assert body["invoice"]["total_minor"] > 0

    invoices = _invoices(client, sub["id"])
    assert len(invoices) == 2
    assert body["invoice"]["id"] in {invoice["id"] for invoice in invoices}

    # A second identical change is a no-op conflict, so a double-click
    # cannot issue a second invoice.
    again = client.post(url, json=_change_body(setup, "Max"))
    assert again.status_code == 409
    assert len(_invoices(client, sub["id"])) == 2


def test_proration_invoice_snapshots_the_new_plan_and_quantity(
    client: TestClient,
) -> None:
    """Phase 76: the proration document must freeze the plan it pays for.

    The change used to issue the invoice before mutating the subscription, so
    the JSONB snapshot named the OLD plan/price/quantity on a charge computed
    from the NEW plan.
    """
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    _shift_period(sub["id"], start_days=-20, end_days=10)

    commit = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={"plan_id": setup["plans"]["Max"]["plan_id"], "quantity": 3},
    )
    assert commit.status_code == 200, commit.text
    body = commit.json()
    assert body["invoice"] is not None

    factory = get_session_factory()
    session = factory()
    try:
        invoice = session.get(Invoice, UUID(body["invoice"]["id"]))
        assert invoice is not None
        snapshot = invoice.billing_snapshot
        assert snapshot is not None
        subscription_snapshot = snapshot["subscription"]
        assert subscription_snapshot["plan_name"] == "Max"
        assert subscription_snapshot["plan_id"] == setup["plans"]["Max"]["plan_id"]
        assert subscription_snapshot["price_id"] == setup["plans"]["Max"]["price_id"]
        assert subscription_snapshot["quantity"] == 3
        assert subscription_snapshot["unit_amount_minor"] == 2999_00
        assert (
            snapshot["totals"]["subtotal_minor"]
            == body["preview"]["charge_today"]["subtotal_minor"]
        )
    finally:
        session.close()


def test_next_invoice_preview_equals_the_real_renewal(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    _shift_period(sub["id"], start_days=-20, end_days=10)

    commit = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change", json=_change_body(setup, "Max")
    )
    assert commit.status_code == 200, commit.text
    body = commit.json()
    expected = body["preview"]["next_invoice"]

    expired_end = _expire_period(sub["id"])
    _run_cycle()

    renewal = next(
        invoice for invoice in _invoices(client, sub["id"])
        if invoice["id"] != body["invoice"]["id"]
    )
    assert renewal["subtotal_minor"] == expected["subtotal_minor"]
    assert renewal["discount_minor"] == expected["discount_minor"]
    assert renewal["tax_minor"] == expected["tax_minor"]
    assert renewal["total_minor"] == expected["total_minor"]
    # The renewal starts exactly where the expired period ended.
    assert datetime.fromisoformat(renewal["period_start"]) == expired_end


# --------------------------------------------------------------------------- #
# Downgrade / trial: no invoice, forfeited credit reported honestly
# --------------------------------------------------------------------------- #


def test_downgrade_charges_nothing_and_reports_forfeited_credit(
    client: TestClient,
) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Max")
    _shift_period(sub["id"], start_days=-20, end_days=10)

    preview = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change/preview",
        json=_change_body(setup, "Pro"),
    )
    assert preview.status_code == 200, preview.text
    p = preview.json()
    assert p["charge_today"]["total_minor"] == 0
    assert p["credit_forfeited_minor"] > 0
    assert p["credit_forfeited_minor"] == (
        p["old_remaining_value_minor"] - p["new_remaining_value_minor"]
    )

    commit = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change", json=_change_body(setup, "Pro")
    )
    assert commit.status_code == 200, commit.text
    body = commit.json()
    assert body["invoice"] is None
    assert body["subscription"]["plan_id"] == setup["plans"]["Pro"]["plan_id"]
    assert body["subscription"]["unit_amount_minor"] == 999_00
    assert len(_invoices(client, sub["id"])) == 1  # only the original invoice


def test_trial_change_charges_nothing_and_next_invoice_is_full_price(
    client: TestClient,
) -> None:
    setup = _setup(client, trial_days=14)
    sub = _subscribe(client, setup, "Pro")
    assert sub["status"] == "trialing"
    assert _invoices(client, sub["id"]) == []

    preview = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change/preview",
        json=_change_body(setup, "Max"),
    )
    assert preview.status_code == 200, preview.text
    p = preview.json()
    assert p["charge_today"]["total_minor"] == 0
    assert p["credit_forfeited_minor"] == 0
    assert p["next_invoice"]["subtotal_minor"] == 2999_00
    assert p["next_invoice"]["period_start"] == sub["trial_ends_at"]

    commit = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change", json=_change_body(setup, "Max")
    )
    assert commit.status_code == 200, commit.text
    body = commit.json()
    assert body["invoice"] is None
    assert body["subscription"]["plan_id"] == setup["plans"]["Max"]["plan_id"]
    assert _invoices(client, sub["id"]) == []

    # The first invoice after the trial matches the previewed next invoice.
    factory = get_session_factory()
    session = factory()
    try:
        db_sub = session.get(Subscription, UUID(sub["id"]))
        assert db_sub is not None
        db_sub.trial_ends_at = datetime.now(UTC) - timedelta(seconds=5)
        session.commit()
    finally:
        session.close()
    _run_cycle()

    invoices = _invoices(client, sub["id"])
    assert len(invoices) == 1
    expected = body["preview"]["next_invoice"]
    assert invoices[0]["subtotal_minor"] == expected["subtotal_minor"]
    assert invoices[0]["tax_minor"] == expected["tax_minor"]
    assert invoices[0]["total_minor"] == expected["total_minor"]


# --------------------------------------------------------------------------- #
# Permissions and validation
# --------------------------------------------------------------------------- #


def test_available_plans_is_customer_safe(client: TestClient) -> None:
    setup = _setup(client)

    # Hidden things: a draft plan and a plan on an archived product.
    product = client.post("/api/v1/products", json={"name": "Hidden product"}).json()
    draft = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Draft plan", "interval_unit": "month", "interval_count": 1},
    ).json()
    client.post(
        f"/api/v1/plans/{draft['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 500_00},
    )
    archived_product = client.post(
        "/api/v1/products", json={"name": "Archived product"}
    ).json()
    archived_plan = client.post(
        f"/api/v1/products/{archived_product['id']}/plans",
        json={"name": "Archived plan", "interval_unit": "month", "interval_count": 1},
    ).json()
    client.patch(f"/api/v1/plans/{archived_plan['id']}", json={"status": "active"})
    client.post(
        f"/api/v1/plans/{archived_plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 700_00},
    )
    client.patch(
        f"/api/v1/products/{archived_product['id']}", json={"is_archived": True}
    )

    _login(client, CUSTOMER)
    resp = client.get("/api/v1/catalog/plans", params={"currency": "INR"})
    assert resp.status_code == 200, resp.text
    plans = resp.json()
    names = {plan["plan_name"] for plan in plans}
    assert {"Pro", "Max"} <= names
    assert "Draft plan" not in names
    assert "Archived plan" not in names
    assert all(plan["currency"] == "INR" for plan in plans)
    ids = {plan["plan_id"] for plan in plans}
    assert setup["plans"]["Pro"]["plan_id"] in ids

    # No USD prices exist in this test database.
    assert client.get("/api/v1/catalog/plans", params={"currency": "USD"}).json() == []

    client.post("/api/v1/auth/logout")
    assert client.get("/api/v1/catalog/plans").status_code == 401


def test_customer_can_preview_and_change_own_plan(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    _shift_period(sub["id"], start_days=-20, end_days=10)
    _login(client, CUSTOMER)
    url = f"/api/v1/subscriptions/{sub['id']}/plan-change"

    preview = client.post(f"{url}/preview", json=_change_body(setup, "Max"))
    assert preview.status_code == 200, preview.text
    assert preview.json()["charge_today"]["total_minor"] > 0

    commit = client.post(url, json=_change_body(setup, "Max"))
    assert commit.status_code == 200, commit.text
    body = commit.json()
    assert body["subscription"]["plan_id"] == setup["plans"]["Max"]["plan_id"]
    assert body["invoice"] is not None
    assert body["invoice"]["total_minor"] == body["preview"]["charge_today"]["total_minor"]


def test_customer_cannot_change_another_customers_plan(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    created = client.post(
        "/api/v1/admin/users",
        json={"email": "other@example.com", "password": PASSWORD,
              "full_name": "Other", "role": "customer"},
    )
    assert created.status_code == 201
    _login(client, "other@example.com")

    url = f"/api/v1/subscriptions/{sub['id']}/plan-change"
    assert client.post(f"{url}/preview", json=_change_body(setup, "Max")).status_code == 403
    assert client.post(url, json=_change_body(setup, "Max")).status_code == 403
    _login(client, ADMIN)  # invoice list is customer-scoped; check as admin
    assert len(_invoices(client, sub["id"])) == 1


def test_customer_change_blocked_when_past_due_but_staff_unaffected(
    client: TestClient,
) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    _set_status(sub["id"], SubscriptionStatus.past_due)
    url = f"/api/v1/subscriptions/{sub['id']}/plan-change"

    _login(client, CUSTOMER)
    # Read-only preview stays available so the customer can see the cost.
    assert client.post(f"{url}/preview", json=_change_body(setup, "Max")).status_code == 200
    blocked = client.post(url, json=_change_body(setup, "Max"))
    assert blocked.status_code == 400
    assert "Pay your open invoices" in blocked.text
    assert len(_invoices(client, sub["id"])) == 1

    _login(client, ADMIN)
    allowed = client.post(url, json=_change_body(setup, "Max"))
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["subscription"]["plan_id"] == setup["plans"]["Max"]["plan_id"]


def test_change_to_same_plan_is_a_conflict(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change/preview",
        json=_change_body(setup, "Pro"),
    )
    assert resp.status_code == 409


def test_archived_price_and_foreign_currency_are_rejected(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    max_plan = setup["plans"]["Max"]

    usd_price = client.post(
        f"/api/v1/plans/{max_plan['plan_id']}/prices",
        json={"currency": "USD", "unit_amount_minor": 3000},
    ).json()
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change/preview",
        json={"plan_id": max_plan["plan_id"], "price_id": usd_price["id"]},
    )
    assert resp.status_code == 400

    factory = get_session_factory()
    session = factory()
    try:
        price = session.get(Price, UUID(max_plan["price_id"]))
        assert price is not None
        price.is_archived = True
        session.commit()
    finally:
        session.close()
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change/preview",
        json={"plan_id": max_plan["plan_id"], "price_id": max_plan["price_id"]},
    )
    assert resp.status_code == 400


def test_quantity_change_is_prorated_too(client: TestClient) -> None:
    setup = _setup(client)
    sub = _subscribe(client, setup, "Pro")
    _shift_period(sub["id"], start_days=-20, end_days=10)

    preview = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change/preview",
        json={"plan_id": setup["plans"]["Pro"]["plan_id"], "quantity": 3},
    )
    assert preview.status_code == 200, preview.text
    p = preview.json()
    assert p["new_quantity"] == 3
    assert p["charge_today"]["subtotal_minor"] == (
        p["new_remaining_value_minor"] - p["old_remaining_value_minor"]
    )
    assert p["charge_today"]["subtotal_minor"] > 0

    commit = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={"plan_id": setup["plans"]["Pro"]["plan_id"], "quantity": 3},
    )
    assert commit.status_code == 200, commit.text
    assert commit.json()["subscription"]["quantity"] == 3
