"""Phase 3 tests: quotes, subscriptions, state machine, periods."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.periods import add_interval
from app.models.catalog import IntervalUnit

ADMIN = "admin@example.com"
STAFF = "staff@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_billing_users")


@pytest.fixture()
def _seed_billing_users(client: TestClient) -> None:
    from app.core.db import get_session_factory
    from app.core.security import hash_password
    from app.models.user import User, UserRole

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


def _catalog(client: TestClient) -> tuple[str, str, str]:
    """As admin: create product, active plan with INR price and 18% tax."""
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": "month", "interval_count": 1},
    ).json()
    # Make the plan active so quotes/subscriptions are allowed.
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 999_00},
    ).json()
    tax = client.post(
        "/api/v1/taxes", json={"name": "GST", "basis_points": 1800}
    ).json()
    return plan["id"], price["id"], tax["id"]


def _customer_id(client: TestClient) -> str:
    resp = client.get("/api/v1/admin/users")
    return next(u for u in resp.json() if u["email"] == CUSTOMER)["id"]


def _make_quote(client: TestClient, *, tax: bool = True) -> tuple[dict, dict]:
    plan_id, price_id, tax_id = _catalog(client)
    body = {
        "customer_id": _customer_id(client),
        "plan_id": plan_id,
        "price_id": price_id,
        "quantity": 2,
        "tax_rate_id": tax_id if tax else None,
    }
    resp = client.post("/api/v1/quotes", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json(), body


# --------------------------------------------------------------------------- #
# Quote computation
# --------------------------------------------------------------------------- #


def test_quote_totals_computed_server_side(client: TestClient) -> None:
    _login(client, STAFF)
    quote, _ = _make_quote(client)
    # 2 x 99900 = 199800; tax 18% = 35964; total 235764 (integer paise)
    assert quote["subtotal_minor"] == 199_800
    assert quote["discount_minor"] == 0
    assert quote["tax_minor"] == 35_964
    assert quote["total_minor"] == 235_764
    assert quote["currency"] == "INR"
    assert quote["status"] == "draft"


def test_quote_without_tax_has_zero_tax(client: TestClient) -> None:
    _login(client, STAFF)
    quote, _ = _make_quote(client, tax=False)
    assert quote["tax_minor"] == 0
    assert quote["total_minor"] == quote["subtotal_minor"]


def test_quote_for_non_customer_user_rejected(client: TestClient) -> None:
    _login(client, STAFF)
    plan_id, price_id, tax_id = _catalog(client)
    admin_id = next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == ADMIN
    )["id"]
    resp = client.post(
        "/api/v1/quotes",
        json={"customer_id": admin_id, "plan_id": plan_id, "price_id": price_id,
              "tax_rate_id": tax_id},
    )
    assert resp.status_code == 400


def test_quote_rejects_mismatched_price(client: TestClient) -> None:
    _login(client, STAFF)
    _plan_id, price_id, tax_id = _catalog(client)
    other_plan = client.post(
        "/api/v1/products", json={"name": "Other"}
    )
    other_product_id = other_plan.json()["id"]
    other_plan_id = client.post(
        f"/api/v1/products/{other_product_id}/plans",
        json={"name": "X", "interval_unit": "month"},
    ).json()["id"]
    resp = client.post(
        "/api/v1/quotes",
        json={"customer_id": _customer_id(client), "plan_id": other_plan_id,
              "price_id": price_id, "tax_rate_id": tax_id},
    )
    assert resp.status_code == 404


def test_quote_on_draft_plan_rejected(client: TestClient) -> None:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Draft Prod"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "DraftPlan", "interval_unit": "month"},
    ).json()  # stays draft
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 100},
    ).json()
    resp = client.post(
        "/api/v1/quotes",
        json={"customer_id": _customer_id(client), "plan_id": plan["id"],
              "price_id": price["id"]},
    )
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Quote lifecycle -> subscription
# --------------------------------------------------------------------------- #


def _full_quote_flow(client: TestClient) -> str:
    quote, _ = _make_quote(client)
    quote_id = quote["id"]
    assert client.post(f"/api/v1/quotes/{quote_id}/send").json()["status"] == "sent"
    return quote_id


def test_accept_requires_sent_status(client: TestClient) -> None:
    _login(client, STAFF)
    quote, _ = _make_quote(client)
    resp = client.post(f"/api/v1/quotes/{quote['id']}/accept")
    assert resp.status_code == 422  # draft -> accepted is illegal


def test_accept_creates_subscription(client: TestClient) -> None:
    _login(client, STAFF)
    quote_id = _full_quote_flow(client)
    resp = client.post(f"/api/v1/quotes/{quote_id}/accept")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "accepted"

    subs = client.get("/api/v1/subscriptions", params={"limit": 10}).json()
    assert len(subs) == 1
    sub = subs[0]
    assert sub["quote_id"] == quote_id
    assert sub["status"] == "active"  # plan has 0 trial days
    assert sub["unit_amount_minor"] == 999_00
    assert sub["currency"] == "INR"
    assert sub["quantity"] == 2
    assert sub["current_period_start"] is not None
    assert sub["current_period_end"] is not None


def test_accept_twice_is_conflict(client: TestClient) -> None:
    _login(client, STAFF)
    quote_id = _full_quote_flow(client)
    assert client.post(f"/api/v1/quotes/{quote_id}/accept").status_code == 200
    resp = client.post(f"/api/v1/quotes/{quote_id}/accept")
    assert resp.status_code == 409  # already accepted


def test_only_one_subscription_per_quote(client: TestClient) -> None:
    _login(client, STAFF)
    quote_id = _full_quote_flow(client)
    client.post(f"/api/v1/quotes/{quote_id}/accept")
    resp = client.post(
        "/api/v1/subscriptions", json={"quote_id": quote_id}
    )
    assert resp.status_code in (409, 422)


def test_declined_quote_cannot_be_accepted(client: TestClient) -> None:
    _login(client, STAFF)
    quote_id = _full_quote_flow(client)
    assert client.post(f"/api/v1/quotes/{quote_id}/decline").status_code == 200
    resp = client.post(f"/api/v1/quotes/{quote_id}/accept")
    assert resp.status_code == 422


def test_expired_quote_cannot_be_accepted(client: TestClient) -> None:
    _login(client, STAFF)
    quote_id = _full_quote_flow(client)
    # Force the quote into the past.
    from app.core.db import get_session_factory
    from app.models.quotes import Quote

    factory = get_session_factory()
    session = factory()
    try:
        quote = session.get(Quote, uuid.UUID(quote_id))
        assert quote is not None
        quote.expires_at = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()

    resp = client.post(f"/api/v1/quotes/{quote_id}/accept")
    assert resp.status_code == 400


def test_customer_sees_only_own_quotes(client: TestClient) -> None:
    _login(client, STAFF)
    quote_id = _full_quote_flow(client)
    cid = _customer_id(client)
    client.post("/api/v1/auth/logout")
    _login(client, CUSTOMER)
    listing = client.get("/api/v1/quotes").json()
    assert all(q["customer_id"] == cid for q in listing)
    assert any(q["id"] == quote_id for q in listing)


def test_customer_cannot_send_quotes(client: TestClient) -> None:
    _login(client, STAFF)
    quote, _ = _make_quote(client)
    client.post("/api/v1/auth/logout")
    _login(client, CUSTOMER)
    resp = client.post(f"/api/v1/quotes/{quote['id']}/send")
    assert resp.status_code == 403


def test_customer_cannot_create_quotes(client: TestClient) -> None:
    _login(client, CUSTOMER)
    resp = client.post("/api/v1/quotes", json={})
    assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# Subscriptions lifecycle
# --------------------------------------------------------------------------- #


def _direct_subscription(client: TestClient) -> dict:
    plan_id, price_id, _ = _catalog(client)
    resp = client.post(
        "/api/v1/subscriptions",
        json={"customer_id": _customer_id(client), "plan_id": plan_id,
              "price_id": price_id},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_direct_subscription_active_month_period(client: TestClient) -> None:
    _login(client, STAFF)
    sub = _direct_subscription(client)
    assert sub["status"] == "active"
    start = datetime.fromisoformat(sub["current_period_start"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(sub["current_period_end"].replace("Z", "+00:00"))
    assert (end - start) >= timedelta(days=28)
    assert (end - start) <= timedelta(days=31)


def test_subscription_cancel(client: TestClient) -> None:
    _login(client, STAFF)
    sub = _direct_subscription(client)
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel", json={"reason": "churn"}
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "canceled"
    assert resp.json()["canceled_reason"] == "churn"
    # Terminal: cannot cancel again or pause.
    assert client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel", json={}
    ).status_code == 422
    assert client.post(f"/api/v1/subscriptions/{sub['id']}/pause").status_code == 422


def test_subscription_pause_and_resume(client: TestClient) -> None:
    _login(client, STAFF)
    sub = _direct_subscription(client)
    assert client.post(f"/api/v1/subscriptions/{sub['id']}/pause").json()["status"] == "paused"
    assert client.post(f"/api/v1/subscriptions/{sub['id']}/resume").json()["status"] == "active"


def test_past_due_from_active(client: TestClient) -> None:
    """The billing engine's main path: active -> past_due is legal."""
    from app.core.state_machine import assert_subscription_transition
    from app.models.subscriptions import SubscriptionStatus

    assert_subscription_transition(SubscriptionStatus.active, SubscriptionStatus.past_due)
    assert_subscription_transition(SubscriptionStatus.past_due, SubscriptionStatus.active)


def test_customer_can_see_own_subscription(client: TestClient) -> None:
    _login(client, STAFF)
    sub = _direct_subscription(client)
    client.post("/api/v1/auth/logout")
    _login(client, CUSTOMER)
    resp = client.get(f"/api/v1/subscriptions/{sub['id']}")
    assert resp.status_code == 200
    assert resp.json()["id"] == sub["id"]


def test_other_customer_cannot_see_subscription(client: TestClient) -> None:
    _login(client, STAFF)
    sub = _direct_subscription(client)
    # Second customer
    client.post(
        "/api/v1/auth/register",
        json={"email": "other@example.com", "password": PASSWORD, "full_name": "Other"},
    )
    client.post("/api/v1/auth/logout")
    _login(client, CUSTOMER)
    client.post("/api/v1/auth/logout")
    resp = client.post("/api/v1/auth/login", json={"email": "other@example.com",
                                                  "password": PASSWORD})
    assert resp.status_code == 200
    assert client.get(f"/api/v1/subscriptions/{sub['id']}").status_code == 403


# --------------------------------------------------------------------------- #
# Period arithmetic
# --------------------------------------------------------------------------- #


def test_add_interval_calendar_clamping() -> None:
    base = datetime(2026, 1, 31, tzinfo=UTC)
    assert add_interval(base, IntervalUnit.month, 1).month == 2
    assert add_interval(base, IntervalUnit.month, 1).day == 28  # Feb 2026
    assert add_interval(base, IntervalUnit.year, 1).year == 2027
    assert add_interval(base, IntervalUnit.day, 1) == base + timedelta(days=1)
    assert add_interval(base, IntervalUnit.week, 2) == base + timedelta(weeks=2)
