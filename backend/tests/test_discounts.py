"""Phase 5 tests: discounts across quotes, subscriptions and invoices."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.discounts import Discount
from app.models.subscriptions import Subscription
from app.models.user import User, UserRole
from app.services.discount_service import compute_discount_minor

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


def _catalog(client: TestClient) -> dict:
    _login(client, ADMIN)
    product = client.post("/api/v1/products", json={"name": "Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": "month"},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 999_00},
    ).json()
    tax = client.post("/api/v1/taxes", json={"name": "GST", "basis_points": 1800}).json()
    return {"plan_id": plan["id"], "price_id": price["id"], "tax_rate_id": tax["id"]}


def _discount(client: TestClient, **overrides: object) -> dict:
    body = {
        "code": overrides.pop("code", "LAUNCH10"),
        "name": overrides.pop("name", "Launch discount"),
        "type": overrides.pop("type", "percent"),
        "value": overrides.pop("value", 1000),  # 10%
        **overrides,
    }
    _login(client, ADMIN)
    resp = client.post("/api/v1/discounts", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _make_quote(client: TestClient, *, discount_id: str | None = None) -> dict:
    catalog = _catalog(client)
    body = {
        "customer_id": _customer_id(client),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
        "tax_rate_id": catalog["tax_rate_id"],
        "quantity": 2,
        "discount_id": discount_id,
    }
    resp = client.post("/api/v1/quotes", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _full_quote_flow(client: TestClient, **kwargs: object) -> dict:
    quote = _make_quote(client, **kwargs)
    client.post(f"/api/v1/quotes/{quote['id']}/send")
    assert client.post(f"/api/v1/quotes/{quote['id']}/accept").status_code == 200
    return quote


def _subscription(client: TestClient, *, discount_id: str | None = None) -> dict:
    catalog = _catalog(client)
    body = {
        "customer_id": _customer_id(client),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
        "tax_rate_id": catalog["tax_rate_id"],
        "discount_id": discount_id,
    }
    resp = client.post("/api/v1/subscriptions", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _invoices(client: TestClient, sub_id: str) -> list[dict]:
    return client.get("/api/v1/invoices", params={"subscription_id": sub_id}).json()


def _run_cycle() -> None:
    from app.services.billing_engine import run_billing_cycle

    factory = get_session_factory()
    session = factory()
    try:
        run_billing_cycle(session)
        session.commit()
    finally:
        session.close()


def _expire_period(sub_id: str) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        sub = session.get(Subscription, UUID(sub_id))
        assert sub is not None
        sub.current_period_end = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Discount CRUD + validation
# --------------------------------------------------------------------------- #


def test_create_percent_and_fixed_discounts(client: TestClient) -> None:
    percent = _discount(client, code="PCT10")
    assert percent["type"] == "percent"
    assert percent["times_redeemed"] == 0

    fixed = _discount(client, code="FLAT500", type="fixed", value=500, currency="INR")
    assert fixed["currency"] == "INR"


def test_fixed_discount_requires_supported_currency(client: TestClient) -> None:
    _login(client, ADMIN)
    resp = client.post(
        "/api/v1/discounts",
        json={"code": "FLATX", "name": "X", "type": "fixed", "value": 500},
    )
    assert resp.status_code == 400  # missing currency

    resp = client.post(
        "/api/v1/discounts",
        json={"code": "FLATY", "name": "Y", "type": "fixed", "value": 500,
              "currency": "XYZ"},
    )
    assert resp.status_code == 400  # unsupported currency


def test_duplicate_code_rejected_case_insensitive(client: TestClient) -> None:
    _discount(client, code="SAVE20")
    _login(client, ADMIN)
    resp = client.post(
        "/api/v1/discounts",
        json={"code": "save20", "name": "Dup", "type": "percent", "value": 500},
    )
    assert resp.status_code == 409


def test_staff_cannot_manage_discounts(client: TestClient) -> None:
    _login(client, STAFF)
    assert client.post(
        "/api/v1/discounts",
        json={"code": "STAFF1", "name": "X", "type": "percent", "value": 100},
    ).status_code == 403
    assert client.get("/api/v1/discounts").status_code == 200  # staff can read


# --------------------------------------------------------------------------- #
# Quote math with discounts (tax on discounted subtotal)
# --------------------------------------------------------------------------- #


def test_percent_discount_quote_totals(client: TestClient) -> None:
    discount = _discount(client, code="Q10")
    quote = _make_quote(client, discount_id=discount["id"])
    # subtotal 2 x 99900 = 199800; 10% off = 19980; net 179820
    # tax 18% of net = 32367.6 -> half-up 32368; total 212188
    assert quote["subtotal_minor"] == 199_800
    assert quote["discount_minor"] == 19_980
    assert quote["tax_minor"] == 32_368
    assert quote["total_minor"] == 212_188


def test_fixed_discount_capped_at_subtotal(client: TestClient) -> None:
    discount = _discount(client, code="BIGFLAT", type="fixed", value=500_000,
                         currency="INR")
    quote = _make_quote(client, discount_id=discount["id"])
    # Fixed 500000 > subtotal 199800 -> capped at subtotal
    assert quote["discount_minor"] == 199_800
    assert quote["tax_minor"] == 0
    assert quote["total_minor"] == 0


def test_expired_discount_rejected_on_quote(client: TestClient) -> None:
    discount = _discount(
        client,
        code="OLD1",
        expires_at=(datetime.now(UTC) - timedelta(days=1)).isoformat(),
    )
    _login(client, ADMIN)
    catalog = _catalog(client)
    resp = client.post(
        "/api/v1/quotes",
        json={
            "customer_id": _customer_id(client),
            "plan_id": catalog["plan_id"],
            "discount_id": discount["id"],
            "price_id": catalog["price_id"],
        },
    )
    assert resp.status_code == 400


def test_exhausted_redemption_limit(client: TestClient) -> None:
    discount = _discount(client, code="ONCE1", max_redemptions=1)
    _subscription(client, discount_id=discount["id"])  # redemption 1
    catalog = _catalog(client)
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": _customer_id(client),
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "discount_id": discount["id"],
        },
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["details"]["field"] == "discount_id"


def test_fixed_discount_currency_mismatch(client: TestClient) -> None:
    discount = _discount(client, code="EUR5", type="fixed", value=500, currency="EUR")
    _login(client, ADMIN)
    catalog = _catalog(client)
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": _customer_id(client),
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "discount_id": discount["id"],
        },
    )
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Discount flows into subscription + invoices
# --------------------------------------------------------------------------- #


def test_quote_discount_carries_into_subscription_and_invoice(client: TestClient) -> None:
    discount = _discount(client, code="FLOW10")
    _full_quote_flow(client, discount_id=discount["id"])

    subs = client.get("/api/v1/subscriptions").json()
    assert len(subs) == 1
    sub = subs[0]
    assert sub["discount_id"] == discount["id"]

    invoices = _invoices(client, sub["id"])
    assert len(invoices) == 1
    assert invoices[0]["discount_minor"] == 19_980
    assert invoices[0]["total_minor"] == 212_188

    # times_redeemed counted on quote acceptance
    detail = client.get(f"/api/v1/discounts/{discount['id']}").json()
    assert detail["times_redeemed"] == 1


def test_forever_discount_applies_on_renewals(client: TestClient) -> None:
    discount = _discount(client, code="ALWAYS5", value=500)  # 5% forever
    sub = _subscription(client, discount_id=discount["id"])
    first = _invoices(client, sub["id"])[0]
    assert first["discount_minor"] == 4_995  # 5% of 99900

    factory = get_session_factory()
    session = factory()
    try:
        s = session.get(Subscription, UUID(sub["id"]))
        s.current_period_end = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()

    _run_cycle()
    invoices = _invoices(client, sub["id"])
    assert len(invoices) == 2
    renewal = next(i for i in invoices if i["id"] != first["id"])
    assert renewal["discount_minor"] == 4_995


def test_once_discount_stops_after_first_invoice(client: TestClient) -> None:
    discount = _discount(client, code="WELCOME", value=1000, duration="once")
    sub = _subscription(client, discount_id=discount["id"])
    first = _invoices(client, sub["id"])[0]
    assert first["discount_minor"] == 9_990

    factory = get_session_factory()
    session = factory()
    try:
        s = session.get(Subscription, UUID(sub["id"]))
        s.current_period_end = datetime.now(UTC) - timedelta(days=1)
        session.commit()
    finally:
        session.close()

    _run_cycle()
    invoices = _invoices(client, sub["id"])
    renewal = next(i for i in invoices if i["id"] != first["id"])
    assert renewal["discount_minor"] == 0
    assert renewal["total_minor"] == 999_00 + 179_820 // 10  # 99900 + 17982


def test_deactivated_discount_stops_future_quotes_but_keeps_subscription(
    client: TestClient,
) -> None:
    discount = _discount(client, code="STOP1")
    sub = _subscription(client, discount_id=discount["id"])
    _login(client, ADMIN)
    resp = client.patch(f"/api/v1/discounts/{discount['id']}", json={"is_active": False})
    assert resp.status_code == 200
    # Existing subscription keeps its discount (stored on the subscription).
    assert _invoices(client, sub["id"])[0]["discount_minor"] == 9_990


# --------------------------------------------------------------------------- #
# Pure helper checks
# --------------------------------------------------------------------------- #


def test_compute_discount_minor_rules() -> None:

    percent = Discount(code="P", name="P", type="percent", value=1000)
    fixed = Discount(code="F", name="F", type="fixed", value=300, currency="INR")
    once_percent = Discount(code="O", name="O", type="percent", value=1000,
                            duration="once")

    assert compute_discount_minor(percent, subtotal_minor=99900,
                                  has_prior_invoice=False) == 9_990
    assert compute_discount_minor(fixed, subtotal_minor=200,
                                  has_prior_invoice=False) == 200  # capped
    assert compute_discount_minor(fixed, subtotal_minor=1000,
                                  has_prior_invoice=False) == 300
    assert compute_discount_minor(once_percent, subtotal_minor=99900,
                                  has_prior_invoice=True) == 0


# --------------------------------------------------------------------------- #
# Phase 76: discount eligibility is re-checked at every invoice
# --------------------------------------------------------------------------- #


def test_deactivated_discount_stops_applying_to_renewal(client: TestClient) -> None:
    discount = _discount(client, code="STOPRENEW")
    sub = _subscription(client, discount_id=discount["id"])
    first = _invoices(client, sub["id"])[0]
    assert first["discount_minor"] == 9_990

    _login(client, ADMIN)
    assert client.patch(
        f"/api/v1/discounts/{discount['id']}", json={"is_active": False}
    ).status_code == 200
    _expire_period(sub["id"])
    _run_cycle()

    renewal = next(
        i for i in _invoices(client, sub["id"]) if i["id"] != first["id"]
    )
    assert renewal["discount_minor"] == 0
    assert renewal["total_minor"] == 999_00 + 179_820 // 10


def test_expired_discount_stops_applying_to_renewal(client: TestClient) -> None:
    discount = _discount(
        client,
        code="EXPIRERENEW",
        expires_at=(datetime.now(UTC) + timedelta(days=1)).isoformat(),
    )
    sub = _subscription(client, discount_id=discount["id"])
    first = _invoices(client, sub["id"])[0]
    assert first["discount_minor"] == 9_990

    # Expire the row after the subscription already carries the discount.
    factory = get_session_factory()
    session = factory()
    try:
        row = session.get(Discount, UUID(discount["id"]))
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        session.commit()
    finally:
        session.close()

    _expire_period(sub["id"])
    _run_cycle()
    renewal = next(
        i for i in _invoices(client, sub["id"]) if i["id"] != first["id"]
    )
    assert renewal["discount_minor"] == 0


def test_cap_equality_keeps_existing_subscription_discounting(
    client: TestClient,
) -> None:
    """``times_redeemed == max_redemptions`` is exhausted for NEW redemptions
    but must keep discounting the subscription that already consumed the cap."""
    discount = _discount(client, code="CAPEQ", max_redemptions=1)
    sub = _subscription(client, discount_id=discount["id"])
    assert client.get(
        f"/api/v1/discounts/{discount['id']}"
    ).json()["times_redeemed"] == 1

    _expire_period(sub["id"])
    _run_cycle()
    invoices = _invoices(client, sub["id"])
    assert len(invoices) == 2
    renewal = next(i for i in invoices if i["period_start"] != sub["current_period_start"])
    assert renewal["discount_minor"] == 9_990


def test_over_cap_and_eligibility_rules_in_the_pure_helper() -> None:
    now = datetime.now(UTC)
    over_cap = Discount(
        code="OVER", name="Over", type="percent", value=1000,
        max_redemptions=1, times_redeemed=2,
    )
    at_cap = Discount(
        code="ATCAP", name="At cap", type="percent", value=1000,
        max_redemptions=1, times_redeemed=1,
    )
    inactive = Discount(
        code="OFF", name="Off", type="percent", value=1000, is_active=False,
    )
    expired = Discount(
        code="EXP", name="Expired", type="percent", value=1000,
        expires_at=now - timedelta(seconds=1),
    )
    future = Discount(
        code="FUT", name="Future", type="percent", value=1000,
        expires_at=now + timedelta(days=1),
    )

    assert compute_discount_minor(over_cap, subtotal_minor=1000,
                                  has_prior_invoice=False) == 0
    assert compute_discount_minor(at_cap, subtotal_minor=1000,
                                  has_prior_invoice=False) == 100
    assert compute_discount_minor(inactive, subtotal_minor=1000,
                                  has_prior_invoice=False) == 0
    assert compute_discount_minor(expired, subtotal_minor=1000,
                                  has_prior_invoice=False) == 0
    assert compute_discount_minor(future, subtotal_minor=1000,
                                  has_prior_invoice=False) == 100


def test_record_redemption_is_atomic_and_refuses_past_the_cap(
    client: TestClient,
) -> None:
    from app.core.errors import ValidationError
    from app.services.discount_service import DiscountService

    factory = get_session_factory()
    session = factory()
    try:
        discount = Discount(
            code="ATOMIC1", name="Atomic", type="percent", value=1000,
            max_redemptions=1, times_redeemed=0,
        )
        session.add(discount)
        session.commit()
        service = DiscountService(session)

        service.record_redemption(discount)
        assert discount.times_redeemed == 1
        session.commit()

        # A second redemption must be refused by the conditional UPDATE, not
        # by a stale in-memory pre-check.
        with pytest.raises(ValidationError):
            service.record_redemption(discount)
        session.rollback()
        session.refresh(discount)
        assert discount.times_redeemed == 1
    finally:
        session.close()
