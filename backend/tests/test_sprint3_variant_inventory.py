"""Phase 78: variants as an inventory/seat dimension.

Covers stock onboarding, reservation enforcement at subscription creation and
plan changes, release on cancellation, frozen seat snapshots and the
append-only stock ledger.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.user import User, UserRole

ADMIN = "admin@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"


@pytest.fixture()
def _seed_inventory_users(client: TestClient) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        session.add_all(
            [
                User(
                    email=ADMIN,
                    password_hash=hash_password(PASSWORD),
                    full_name="Admin",
                    role=UserRole.admin,
                ),
                User(
                    email=CUSTOMER,
                    password_hash=hash_password(PASSWORD),
                    full_name="Customer",
                    role=UserRole.customer,
                ),
            ]
        )
        session.commit()
    finally:
        session.close()


pytestmark = pytest.mark.usefixtures("_seed_inventory_users")


def _login(client: TestClient, email: str = ADMIN) -> None:
    client.post("/api/v1/auth/logout")
    resp = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert resp.status_code == 200


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _product(client: TestClient, name: str = "Suite") -> dict:
    resp = client.post("/api/v1/products", json={"name": name})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _plan(client: TestClient, product_id: str, *, name: str = "Pro") -> dict:
    plan = client.post(
        f"/api/v1/products/{product_id}/plans",
        json={"name": name, "interval_unit": "month", "interval_count": 1},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 100_00},
    ).json()
    return {"plan_id": plan["id"], "price_id": price["id"]}


def _variant(
    client: TestClient,
    product_id: str,
    *,
    name: str = "Odoo",
    seats_per_unit: int = 1,
    track_inventory: bool = False,
    stock_on_hand: int = 0,
) -> dict:
    resp = client.post(
        f"/api/v1/products/{product_id}/variants",
        json={
            "name": name,
            "price_adjustment_minor": 0,
            "seats_per_unit": seats_per_unit,
            "track_inventory": track_inventory,
            "stock_on_hand": stock_on_hand,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _subscribe(
    client: TestClient, catalog: dict, *, quantity: int = 1, **overrides: object
) -> dict:
    payload: dict = {
        "customer_id": _customer_id(client),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
        "quantity": quantity,
    }
    payload.update(overrides)
    resp = client.post("/api/v1/subscriptions", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _stock(client: TestClient, variant_id: str) -> dict:
    resp = client.get(f"/api/v1/variants/{variant_id}/stock")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_untracked_variant_keeps_sprint2_behaviour(client: TestClient) -> None:
    _login(client)
    product = _product(client)
    catalog = _plan(client, product["id"])
    variant = _variant(client, product["id"])
    assert variant["seats_per_unit"] == 1
    assert variant["track_inventory"] is False
    assert variant["stock_on_hand"] == 0

    # No stock and no tracking: the old price-only behaviour is unchanged.
    sub = _subscribe(client, catalog, quantity=7, variant_id=variant["id"])
    assert sub["seats_per_unit"] == 1
    assert sub["seats_total"] == 7
    assert _stock(client, variant["id"])["available_seats"] == 0


def test_tracked_variant_reserves_seats_and_rejects_oversell(
    client: TestClient,
) -> None:
    _login(client)
    product = _product(client)
    plan_a = _plan(client, product["id"], name="Starter")
    plan_b = _plan(client, product["id"], name="Growth")
    variant = _variant(
        client,
        product["id"],
        seats_per_unit=2,
        track_inventory=True,
        stock_on_hand=3,
    )
    assert _stock(client, variant["id"]) == {
        "variant_id": variant["id"],
        "track_inventory": True,
        "seats_per_unit": 2,
        "stock_on_hand": 3,
        "reserved_seats": 0,
        "available_seats": 3,
    }

    first = _subscribe(client, plan_a, variant_id=variant["id"])
    assert first["seats_per_unit"] == 2
    assert first["seats_total"] == 2
    assert _stock(client, variant["id"])["reserved_seats"] == 2
    assert _stock(client, variant["id"])["available_seats"] == 1

    # One unit of this variant needs two seats; only one is left.
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": _customer_id(client),
            "plan_id": plan_b["plan_id"],
            "price_id": plan_b["price_id"],
            "quantity": 1,
            "variant_id": variant["id"],
        },
    )
    assert resp.status_code == 409
    detail = resp.json()["error"]["details"]
    assert detail["requested_seats"] == 2
    assert detail["available_seats"] == 1

    # Restocking makes room for the second subscription.
    restock = client.post(
        f"/api/v1/variants/{variant['id']}/stock-adjustments",
        json={"delta": 2, "reason": "restock", "note": "New batch"},
    )
    assert restock.status_code == 200, restock.text
    assert restock.json()["stock_on_hand"] == 5
    assert restock.json()["available_seats"] == 3

    _subscribe(client, plan_b, variant_id=variant["id"])
    assert _stock(client, variant["id"])["reserved_seats"] == 4

    # Cancelling releases the seats immediately (reservations are derived).
    cancel = client.post(f"/api/v1/subscriptions/{first['id']}/cancel", json={})
    assert cancel.status_code == 200, cancel.text
    assert _stock(client, variant["id"])["reserved_seats"] == 2
    assert _stock(client, variant["id"])["available_seats"] == 3


def test_paused_subscription_still_holds_its_seats(client: TestClient) -> None:
    _login(client)
    product = _product(client)
    catalog = _plan(client, product["id"])
    variant = _variant(
        client, product["id"], track_inventory=True, stock_on_hand=1
    )
    sub = _subscribe(client, catalog, variant_id=variant["id"])
    assert _stock(client, variant["id"])["available_seats"] == 0

    pause = client.post(f"/api/v1/subscriptions/{sub['id']}/pause")
    assert pause.status_code == 200, pause.text
    # A paused subscription may resume, so it keeps its reservation.
    assert _stock(client, variant["id"])["reserved_seats"] == 1
    assert _stock(client, variant["id"])["available_seats"] == 0


def test_plan_change_checks_new_seat_demand_and_keeps_frozen_terms(
    client: TestClient,
) -> None:
    _login(client)
    product = _product(client)
    plan_a = _plan(client, product["id"], name="Starter")
    plan_b = _plan(client, product["id"], name="Growth")
    variant = _variant(
        client,
        product["id"],
        seats_per_unit=2,
        track_inventory=True,
        stock_on_hand=4,
    )
    sub = _subscribe(client, plan_a, variant_id=variant["id"])

    # Current subscription holds 2 seats; growing to quantity 3 needs 6 total,
    # but stock is only 4.
    resp = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={"plan_id": plan_b["plan_id"], "quantity": 3},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["details"]["requested_seats"] == 6

    # A change that still fits is allowed; the frozen seats_per_unit (2) is
    # used, not a re-read of a larger catalogue value.
    client.patch(
        f"/api/v1/variants/{variant['id']}",
        json={"seats_per_unit": 5},
    )
    changed = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={"plan_id": plan_b["plan_id"], "quantity": 1},
    )
    assert changed.status_code == 200, changed.text
    body = changed.json()["subscription"]
    assert body["seats_per_unit"] == 2
    assert body["seats_total"] == 2

    # Cross-product change clears the variant and therefore its reservation.
    other = _product(client, "Add-on")
    plan_c = _plan(client, other["id"], name="Add-on plan")
    crossed = client.post(
        f"/api/v1/subscriptions/{sub['id']}/plan-change",
        json={"plan_id": plan_c["plan_id"]},
    )
    assert crossed.status_code == 200, crossed.text
    assert crossed.json()["subscription"]["variant_id"] is None
    assert crossed.json()["subscription"]["seats_total"] == 1
    assert _stock(client, variant["id"])["reserved_seats"] == 0


def test_quote_freezes_seats_and_acceptance_enforces_stock(
    client: TestClient,
) -> None:
    _login(client)
    customer_id = _customer_id(client)
    product = _product(client)
    plan_a = _plan(client, product["id"], name="Starter")
    plan_b = _plan(client, product["id"], name="Growth")
    variant = _variant(
        client,
        product["id"],
        seats_per_unit=2,
        track_inventory=True,
        stock_on_hand=2,
    )

    quote = client.post(
        "/api/v1/quotes",
        json={
            "customer_id": customer_id,
            "plan_id": plan_a["plan_id"],
            "price_id": plan_a["price_id"],
            "quantity": 1,
            "variant_id": variant["id"],
        },
    ).json()
    assert quote["seats_per_unit"] == 2
    assert quote["seats_total"] == 2
    assert quote["line_items"][0]["seats_total"] == 2
    client.post(f"/api/v1/quotes/{quote['id']}/send")

    # Another live subscription consumes the only unit before the quote is
    # accepted. The offer still shows its frozen seats, but acceptance fails.
    _subscribe(client, plan_b, variant_id=variant["id"])
    accepted = client.post(f"/api/v1/quotes/{quote['id']}/accept")
    assert accepted.status_code == 409
    assert accepted.json()["error"]["details"]["requested_seats"] == 2

    # Cancel the competing subscription; the accepted offer can now proceed.
    subs = client.get("/api/v1/subscriptions").json()
    assert len(subs) == 1
    client.post(f"/api/v1/subscriptions/{subs[0]['id']}/cancel", json={})
    accepted = client.post(f"/api/v1/quotes/{quote['id']}/accept")
    assert accepted.status_code == 200, accepted.text
    created = client.get("/api/v1/subscriptions").json()
    live = [sub for sub in created if sub["status"] != "canceled"]
    assert len(live) == 1
    assert live[0]["seats_per_unit"] == 2
    assert live[0]["seats_total"] == 2


def test_multiline_quote_line_inherits_header_variant_seats(
    client: TestClient,
) -> None:
    _login(client)
    product = _product(client)
    catalog = _plan(client, product["id"])
    variant = _variant(
        client,
        product["id"],
        seats_per_unit=2,
        track_inventory=True,
        stock_on_hand=4,
    )

    # A plan line that omits its own variant is priced with the header variant,
    # so its seat snapshot must use that variant too.
    quote = client.post(
        "/api/v1/quotes",
        json={
            "customer_id": _customer_id(client),
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "quantity": 1,
            "variant_id": variant["id"],
            "line_items": [
                {"product_id": product["id"], "quantity": 1},
            ],
        },
    ).json()
    line = quote["line_items"][0]
    assert line["variant_id"] == variant["id"]
    assert line["seats_per_unit"] == 2
    assert line["seats_total"] == 2

    client.post(f"/api/v1/quotes/{quote['id']}/send")
    accepted = client.post(f"/api/v1/quotes/{quote['id']}/accept")
    assert accepted.status_code == 200, accepted.text
    subs = [
        sub
        for sub in client.get("/api/v1/subscriptions").json()
        if sub["status"] != "canceled"
    ]
    assert len(subs) == 1
    assert subs[0]["seats_total"] == 2
    assert _stock(client, variant["id"])["reserved_seats"] == 2


def test_stock_ledger_is_append_only_and_guards_reservations(
    client: TestClient,
) -> None:
    _login(client)
    product = _product(client)
    catalog = _plan(client, product["id"])
    variant = _variant(
        client, product["id"], track_inventory=True, stock_on_hand=5
    )

    movements = client.get(
        f"/api/v1/variants/{variant['id']}/stock-movements"
    ).json()
    assert len(movements) == 1
    assert movements[0]["reason"] == "initial"
    assert movements[0]["delta"] == 5
    assert movements[0]["stock_after"] == 5

    write_off = client.post(
        f"/api/v1/variants/{variant['id']}/stock-adjustments",
        json={"delta": -10, "reason": "write_off"},
    )
    assert write_off.status_code == 400

    zero = client.post(
        f"/api/v1/variants/{variant['id']}/stock-adjustments",
        json={"delta": 0, "reason": "correction"},
    )
    assert zero.status_code == 400

    _subscribe(client, catalog, quantity=3, variant_id=variant["id"])
    too_low = client.post(
        f"/api/v1/variants/{variant['id']}/stock-adjustments",
        json={"delta": -3, "reason": "write_off"},
    )
    assert too_low.status_code == 409
    assert too_low.json()["error"]["details"]["reserved_seats"] == 3

    # Appending is allowed as long as the balance still covers reservations
    # (5 - 2 = 3, and 3 seats are reserved); a direct SQL edit of the ledger
    # is not.
    ok = client.post(
        f"/api/v1/variants/{variant['id']}/stock-adjustments",
        json={"delta": -2, "reason": "write_off"},
    )
    assert ok.status_code == 200
    assert ok.json()["stock_on_hand"] == 3

    session = get_session_factory()()
    try:
        with pytest.raises(DBAPIError, match="append-only"):
            session.execute(
                text(
                    "UPDATE stock_movements SET delta = delta + 1 "
                    "WHERE variant_id = :variant_id"
                ),
                {"variant_id": UUID(variant["id"])},
            )
        session.rollback()
        with pytest.raises(DBAPIError, match="append-only"):
            session.execute(
                text(
                    "DELETE FROM stock_movements WHERE variant_id = :variant_id"
                ),
                {"variant_id": UUID(variant["id"])},
            )
        session.rollback()
    finally:
        session.close()


def test_invoice_lines_and_snapshot_freeze_reserved_seats(
    client: TestClient,
) -> None:
    _login(client)
    product = _product(client)
    catalog = _plan(client, product["id"])
    variant = _variant(
        client,
        product["id"],
        seats_per_unit=3,
        track_inventory=True,
        stock_on_hand=3,
    )
    _subscribe(client, catalog, variant_id=variant["id"])

    invoices = client.get("/api/v1/invoices").json()
    assert len(invoices) == 1
    line = invoices[0]["line_items"][0]
    assert line["seats_per_unit"] == 3
    assert line["seats_total"] == 3

    session = get_session_factory()()
    try:
        from app.models.invoices import Invoice

        invoice = session.get(Invoice, UUID(invoices[0]["id"]))
        assert invoice is not None
        assert invoice.billing_snapshot["schema_version"] == 2
        assert invoice.billing_snapshot["subscription"]["seats_total"] == 3
        assert invoice.billing_snapshot["line_items"][0]["seats_total"] == 3
    finally:
        session.close()


def test_enabling_tracking_refuses_to_oversell_existing_reservations(
    client: TestClient,
) -> None:
    _login(client)
    product = _product(client)
    catalog = _plan(client, product["id"])
    variant = _variant(client, product["id"], seats_per_unit=1)
    _subscribe(client, catalog, quantity=2, variant_id=variant["id"])

    # Existing live subscriptions already reserve 2 seats; enabling tracking
    # with zero stock would be a silent oversell.
    resp = client.patch(
        f"/api/v1/variants/{variant['id']}",
        json={"track_inventory": True},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["details"]["reserved_seats"] == 2
