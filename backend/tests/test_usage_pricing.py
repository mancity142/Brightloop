"""Phase 68: usage-based pricing, arrears invoicing and idempotency.

Policy under test: a metered price is per plan/currency/metric with a
per-period free allowance; usage is billed in arrears for the period that just
closed; the price in force at the period start governs the whole period; and a
closed window can be billed only once.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.db import get_session_factory
from app.models.catalog import UsagePrice
from app.models.invoices import InvoiceLineItem
from app.models.subscriptions import Subscription
from app.models.usage_billing import UsageCharge
from app.services.billing_engine import run_billing_cycle
from app.services.usage_billing import bill_usage_period
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    STAFF,
    _catalog,
    _create_subscription,
    _customer_id,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

PRICES = "/api/v1/plans/{plan_id}/usage-prices"


def _session():
    return get_session_factory()()


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _usage_price(
    client: TestClient,
    plan_id: str,
    *,
    metric: str = "api.calls",
    unit: int = 10,
    included: int = 0,
    currency: str = "INR",
) -> dict:
    _login(client, ADMIN)
    response = client.post(
        PRICES.format(plan_id=plan_id),
        json={
            "currency": currency,
            "metric_key": metric,
            "unit_amount_minor": unit,
            "included_quantity": included,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _record(
    client: TestClient,
    subscription_id: str,
    metric: str,
    quantity: int,
    occurred_at: datetime,
) -> None:
    response = client.post(
        f"/api/v1/subscriptions/{subscription_id}/usage",
        json={
            "samples": [
                {
                    "metric_key": metric,
                    "quantity": quantity,
                    "occurred_at": occurred_at.isoformat(),
                }
            ]
        },
    )
    assert response.status_code == 200, response.text


def _priced_subscription(
    client: TestClient,
    *,
    tax: bool = False,
    prices: list[dict] | None = None,
) -> dict:
    """Create a subscription whose usage prices already exist.

    A price must be created before the period starts to govern that period,
    so the catalog is built first and the subscription second.
    """
    catalog = _catalog(client, tax=tax)
    for spec in prices or []:
        _usage_price(client, catalog["plan_id"], **spec)
    body = {
        "customer_id": _customer_id(client),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
        "tax_rate_id": catalog["tax_rate_id"],
    }
    response = client.post("/api/v1/subscriptions", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _priced_trial_subscription(
    client: TestClient,
    *,
    trial_days: int = 14,
    prices: list[dict] | None = None,
) -> dict:
    """A trialing subscription whose plan already carries usage prices."""
    catalog = _catalog(client, trial_days=trial_days, tax=False)
    for spec in prices or []:
        _usage_price(client, catalog["plan_id"], **spec)
    body = {
        "customer_id": _customer_id(client),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
        "tax_rate_id": catalog["tax_rate_id"],
    }
    response = client.post("/api/v1/subscriptions", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _run_at(moment: datetime) -> dict:
    session = _session()
    try:
        stats = run_billing_cycle(session, now=moment)
        session.commit()
        return stats
    finally:
        session.close()


def _add_plan(
    client: TestClient,
    *,
    name: str,
    amount: int,
    metric: str,
    unit: int,
) -> dict:
    """Create an active monthly plan with one metered price."""
    _login(client, ADMIN)
    product = client.post(
        "/api/v1/products", json={"name": f"{name} product"}
    ).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": name, "interval_unit": "month", "interval_count": 1},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": amount},
    ).json()
    _usage_price(client, plan["id"], metric=metric, unit=unit)
    return {"plan_id": plan["id"], "price_id": price["id"]}


def _invoices(client: TestClient, subscription_id: str, kind: str | None = None):
    rows = client.get(
        "/api/v1/invoices", params={"subscription_id": subscription_id}
    ).json()
    if kind is not None:
        rows = [row for row in rows if row["kind"] == kind]
    return rows


def _usage_charges(subscription_id: str) -> list[UsageCharge]:
    session = _session()
    try:
        return list(
            session.scalars(
                select(UsageCharge).where(
                    UsageCharge.subscription_id == uuid.UUID(subscription_id)
                )
            )
        )
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Price configuration
# --------------------------------------------------------------------------- #


def test_usage_price_crud_and_archiving(client: TestClient) -> None:
    sub = _create_subscription(client, tax=False)
    created = _usage_price(
        client, sub["plan_id"], metric="api.calls", unit=25, included=100
    )
    assert created["metric_key"] == "api.calls"
    assert created["unit_amount_minor"] == 25
    assert created["included_quantity"] == 100
    assert created["archived_at"] is None

    listed = client.get(PRICES.format(plan_id=sub["plan_id"])).json()
    assert [row["id"] for row in listed] == [created["id"]]

    duplicate = client.post(
        PRICES.format(plan_id=sub["plan_id"]),
        json={
            "currency": "INR",
            "metric_key": "api.calls",
            "unit_amount_minor": 30,
        },
    )
    assert duplicate.status_code == 409, duplicate.text

    archived = client.post(f"/api/v1/usage-prices/{created['id']}/archive")
    assert archived.status_code == 200, archived.text
    assert archived.json()["archived_at"] is not None
    assert (
        client.post(f"/api/v1/usage-prices/{created['id']}/archive").status_code
        == 409
    )

    # Archiving frees the metric for a new live price.
    replacement = _usage_price(
        client, sub["plan_id"], metric="api.calls", unit=40, included=0
    )
    assert replacement["id"] != created["id"]


def test_usage_price_writes_are_admin_only(client: TestClient) -> None:
    sub = _create_subscription(client, tax=False)
    _login(client, CUSTOMER)
    assert (
        client.post(
            PRICES.format(plan_id=sub["plan_id"]),
            json={
                "currency": "INR",
                "metric_key": "api.calls",
                "unit_amount_minor": 10,
            },
        ).status_code
        == 403
    )
    _login(client, STAFF)
    assert client.get(PRICES.format(plan_id=sub["plan_id"])).status_code == 200
    assert (
        client.post(
            PRICES.format(plan_id=sub["plan_id"]),
            json={
                "currency": "INR",
                "metric_key": "api.calls",
                "unit_amount_minor": 10,
            },
        ).status_code
        == 403
    )


def test_usage_price_validates_metric_and_currency(client: TestClient) -> None:
    sub = _create_subscription(client, tax=False)
    _login(client, ADMIN)
    bad_metric = client.post(
        PRICES.format(plan_id=sub["plan_id"]),
        json={
            "currency": "INR",
            "metric_key": "API Calls (v2)",
            "unit_amount_minor": 10,
        },
    )
    assert bad_metric.status_code == 422, bad_metric.text
    bad_currency = client.post(
        PRICES.format(plan_id=sub["plan_id"]),
        json={
            "currency": "XXX",
            "metric_key": "api.calls",
            "unit_amount_minor": 10,
        },
    )
    assert bad_currency.status_code == 400, bad_currency.text


# --------------------------------------------------------------------------- #
# Estimate
# --------------------------------------------------------------------------- #


def test_estimate_applies_the_free_allowance_and_flags_unpriced_metrics(
    client: TestClient,
) -> None:
    sub = _priced_subscription(
        client,
        prices=[{"metric": "api.calls", "unit": 10, "included": 100}],
    )
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 150, start)
    _record(client, sub["id"], "storage.gb_hours", 7, start)

    _login(client, CUSTOMER)
    response = client.get(f"/api/v1/subscriptions/{sub['id']}/usage/estimate")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["currency"] == "INR"
    assert body["estimated_subtotal_minor"] == 50 * 10
    assert body["unpriced_metrics"] == ["storage.gb_hours"]
    by_metric = {line["metric_key"]: line for line in body["lines"]}
    assert by_metric["api.calls"]["included_quantity"] == 100
    assert by_metric["api.calls"]["billable_quantity"] == 50
    assert by_metric["api.calls"]["estimated_amount_minor"] == 500
    assert by_metric["storage.gb_hours"]["priced"] is False
    assert by_metric["storage.gb_hours"]["estimated_amount_minor"] is None


def test_estimate_is_scoped_to_the_owning_customer(client: TestClient) -> None:
    sub = _create_subscription(client, tax=False)
    client.post("/api/v1/auth/logout")
    assert (
        client.get(f"/api/v1/subscriptions/{sub['id']}/usage/estimate").status_code
        == 401
    )
    _login(client, STAFF)
    assert (
        client.get(f"/api/v1/subscriptions/{sub['id']}/usage/estimate").status_code
        == 200
    )


# --------------------------------------------------------------------------- #
# Arrears billing
# --------------------------------------------------------------------------- #


def test_renewal_bills_metered_usage_in_arrears_once(client: TestClient) -> None:
    sub = _priced_subscription(
        client,
        prices=[{"metric": "api.calls", "unit": 10, "included": 100}],
    )
    start = _at(sub["current_period_start"])
    end = _at(sub["current_period_end"])
    _record(client, sub["id"], "api.calls", 150, start)

    stats = _run_at(end + timedelta(seconds=1))
    assert stats["renewal_invoices"] == 1
    assert stats["usage_invoices"] == 1
    assert stats["usage_charges"] == 1

    usage = _invoices(client, sub["id"], kind="usage")
    assert len(usage) == 1
    invoice = usage[0]
    assert invoice["subtotal_minor"] == 50 * 10
    assert invoice["period_start"] == sub["current_period_start"]
    assert invoice["period_end"] == sub["current_period_end"]

    session = _session()
    try:
        lines = list(
            session.scalars(
                select(InvoiceLineItem).where(
                    InvoiceLineItem.invoice_id == uuid.UUID(invoice["id"])
                )
            )
        )
    finally:
        session.close()
    assert len(lines) == 1
    assert lines[0].metric_key == "api.calls"
    assert lines[0].quantity == 50
    assert lines[0].unit_amount_minor == 10
    assert lines[0].amount_minor == 500

    charges = _usage_charges(sub["id"])
    assert len(charges) == 1
    assert charges[0].quantity == 150
    assert charges[0].included_quantity == 100
    assert charges[0].billable_quantity == 50

    # Running again after the period advanced bills nothing more.
    _run_at(end + timedelta(minutes=5))
    assert len(_invoices(client, sub["id"], kind="usage")) == 1
    assert len(_usage_charges(sub["id"])) == 1


def test_a_closed_window_cannot_be_billed_twice(client: TestClient) -> None:
    sub = _priced_subscription(
        client, prices=[{"metric": "api.calls", "unit": 10}]
    )
    start = _at(sub["current_period_start"])
    end = _at(sub["current_period_end"])
    _record(client, sub["id"], "api.calls", 5, start)

    session = _session()
    try:
        subscription = session.get(Subscription, uuid.UUID(sub["id"]))
        assert subscription is not None
        first = bill_usage_period(
            session, subscription, period_start=start, period_end=end
        )
        session.commit()
        assert first.invoice is not None
        assert first.charges == 1
    finally:
        session.close()

    session = _session()
    try:
        subscription = session.get(Subscription, uuid.UUID(sub["id"]))
        assert subscription is not None
        second = bill_usage_period(
            session, subscription, period_start=start, period_end=end
        )
        session.commit()
        assert second.invoice is None
        assert second.already_billed is True
    finally:
        session.close()
    assert len(_invoices(client, sub["id"], kind="usage")) == 1


def test_usage_within_the_allowance_is_not_invoiced(client: TestClient) -> None:
    sub = _priced_subscription(
        client,
        prices=[{"metric": "api.calls", "unit": 10, "included": 100}],
    )
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 100, start)

    stats = _run_at(_at(sub["current_period_end"]) + timedelta(seconds=1))
    assert stats["renewal_invoices"] == 1
    assert stats["usage_invoices"] == 0
    assert _invoices(client, sub["id"], kind="usage") == []
    assert _usage_charges(sub["id"]) == []


def test_usage_without_a_price_is_never_charged(client: TestClient) -> None:
    sub = _create_subscription(client, tax=False)
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 1_000, start)

    stats = _run_at(_at(sub["current_period_end"]) + timedelta(seconds=1))
    assert stats["renewal_invoices"] == 1
    assert stats["usage_invoices"] == 0
    assert _invoices(client, sub["id"], kind="usage") == []


def test_multi_metric_usage_produces_one_invoice_with_several_lines(
    client: TestClient,
) -> None:
    sub = _priced_subscription(
        client,
        prices=[
            {"metric": "api.calls", "unit": 10, "included": 0},
            {"metric": "storage.gb_hours", "unit": 7, "included": 2},
        ],
    )
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 3, start)
    _record(client, sub["id"], "storage.gb_hours", 5, start)

    _run_at(_at(sub["current_period_end"]) + timedelta(seconds=1))
    usage = _invoices(client, sub["id"], kind="usage")
    assert len(usage) == 1
    assert usage[0]["subtotal_minor"] == 3 * 10 + 3 * 7
    assert len(_usage_charges(sub["id"])) == 2


def test_a_price_created_after_the_period_starts_applies_next_period(
    client: TestClient,
) -> None:
    sub = _create_subscription(client, tax=False)
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 10, start)
    # Created after the period started, so it does not govern this window.
    _usage_price(client, sub["plan_id"], metric="api.calls", unit=10)

    _run_at(_at(sub["current_period_end"]) + timedelta(seconds=1))
    assert _invoices(client, sub["id"], kind="usage") == []


def test_an_archived_price_still_bills_a_period_it_governed(
    client: TestClient,
) -> None:
    sub = _priced_subscription(
        client, prices=[{"metric": "api.calls", "unit": 10}]
    )
    created = client.get(PRICES.format(plan_id=sub["plan_id"])).json()[0]
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 4, start)
    _login(client, ADMIN)
    assert (
        client.post(f"/api/v1/usage-prices/{created['id']}/archive").status_code
        == 200
    )

    _run_at(_at(sub["current_period_end"]) + timedelta(seconds=1))
    usage = _invoices(client, sub["id"], kind="usage")
    assert len(usage) == 1
    assert usage[0]["subtotal_minor"] == 40


def test_scheduled_cancellation_bills_the_final_period(client: TestClient) -> None:
    sub = _priced_subscription(
        client, prices=[{"metric": "api.calls", "unit": 10}]
    )
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 6, start)

    _login(client, CUSTOMER)
    assert (
        client.post(
            f"/api/v1/subscriptions/{sub['id']}/cancel",
            json={"at_period_end": True},
        ).status_code
        == 200
    )
    stats = _run_at(_at(sub["current_period_end"]) + timedelta(seconds=1))
    assert stats["scheduled_cancellations"] == 1
    assert stats["renewal_invoices"] == 0
    assert stats["usage_invoices"] == 1
    usage = _invoices(client, sub["id"], kind="usage")
    assert len(usage) == 1
    assert usage[0]["subtotal_minor"] == 60


def test_immediate_cancellation_bills_elapsed_usage(client: TestClient) -> None:
    sub = _priced_subscription(
        client, prices=[{"metric": "api.calls", "unit": 10}]
    )
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 8, start)

    _login(client, CUSTOMER)
    response = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel",
        json={"reason": "Now", "at_period_end": False},
    )
    assert response.status_code == 200, response.text
    usage = _invoices(client, sub["id"], kind="usage")
    assert len(usage) == 1
    assert usage[0]["subtotal_minor"] == 80
    # Cancelling again must not bill the same elapsed window twice.
    assert (
        client.post(
            f"/api/v1/subscriptions/{sub['id']}/cancel",
            json={"at_period_end": False},
        ).status_code
        == 422
    )
    assert len(_invoices(client, sub["id"], kind="usage")) == 1


def test_immediate_cancellation_during_trial_bills_no_usage(
    client: TestClient,
) -> None:
    """Phase 76: trial usage is free even when the customer cancels today."""
    sub = _priced_trial_subscription(
        client, prices=[{"metric": "api.calls", "unit": 10}]
    )
    assert sub["status"] == "trialing"
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 9, start)

    _login(client, CUSTOMER)
    response = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel",
        json={"reason": "Changed mind", "at_period_end": False},
    )
    assert response.status_code == 200, response.text
    assert _invoices(client, sub["id"], kind="usage") == []
    assert _usage_charges(sub["id"]) == []


def test_scheduled_cancellation_at_trial_end_bills_no_usage(
    client: TestClient,
) -> None:
    """Phase 76: the promised free trial stays free through its boundary."""
    sub = _priced_trial_subscription(
        client, prices=[{"metric": "api.calls", "unit": 10}]
    )
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 9, start)

    _login(client, CUSTOMER)
    assert (
        client.post(
            f"/api/v1/subscriptions/{sub['id']}/cancel",
            json={"at_period_end": True},
        ).status_code
        == 200
    )
    stats = _run_at(_at(sub["trial_ends_at"]) + timedelta(seconds=1))
    assert stats["scheduled_cancellations"] == 1
    assert stats["usage_invoices"] == 0
    assert stats["usage_charges"] == 0
    assert _invoices(client, sub["id"], kind="usage") == []
    assert _usage_charges(sub["id"]) == []


def test_resume_after_the_period_ended_bills_the_closed_window(
    client: TestClient,
) -> None:
    sub = _priced_subscription(
        client, prices=[{"metric": "api.calls", "unit": 10}]
    )
    assert (
        client.post(f"/api/v1/subscriptions/{sub['id']}/pause").status_code == 200
    )
    # Move the whole window into the past to simulate a period that elapsed
    # while the subscription was paused.
    start = datetime.now(UTC) - timedelta(days=2)
    end = datetime.now(UTC) - timedelta(days=1)
    session = _session()
    try:
        row = session.get(Subscription, uuid.UUID(sub["id"]))
        assert row is not None
        row.current_period_start = start
        row.current_period_end = end
        row.usage_period_start = start
        # The price must predate the period it governs.
        price = session.scalars(
            select(UsagePrice).where(UsagePrice.plan_id == row.plan_id)
        ).one()
        price.created_at = start - timedelta(hours=1)
        session.commit()
    finally:
        session.close()
    _record(client, sub["id"], "api.calls", 9, start)

    resumed = client.post(f"/api/v1/subscriptions/{sub['id']}/resume")
    assert resumed.status_code == 200, resumed.text
    usage = _invoices(client, sub["id"], kind="usage")
    assert len(usage) == 1
    assert usage[0]["subtotal_minor"] == 90
    # The new period starts now, so the closed window is never billed again.
    assert resumed.json()["current_period_start"] > sub["current_period_start"]


def test_usage_invoice_applies_tax_and_discount_path(client: TestClient) -> None:
    sub = _priced_subscription(
        client, tax=True, prices=[{"metric": "api.calls", "unit": 100}]
    )
    start = _at(sub["current_period_start"])
    _record(client, sub["id"], "api.calls", 10, start)

    _run_at(_at(sub["current_period_end"]) + timedelta(seconds=1))
    usage = _invoices(client, sub["id"], kind="usage")
    assert len(usage) == 1
    invoice = usage[0]
    assert invoice["subtotal_minor"] == 1_000
    assert invoice["tax_minor"] == 180
    assert invoice["total_minor"] == 1_180


def test_plan_change_bills_each_usage_segment_under_its_own_plan(
    client: TestClient,
) -> None:
    """A mid-period change must not price old usage under the new plan."""
    from app.core.clock import FrozenClock, SystemClock

    start = datetime(2030, 1, 1, tzinfo=UTC)
    change_at = start + timedelta(days=10)

    catalog = _catalog(client, tax=False)
    _usage_price(client, catalog["plan_id"], metric="api.calls", unit=10)
    new_plan = _add_plan(
        client, name="Max", amount=2_999_00, metric="api.calls", unit=20
    )

    client.app.state.clock = FrozenClock(start)
    try:
        response = client.post(
            "/api/v1/subscriptions",
            json={
                "customer_id": _customer_id(client),
                "plan_id": catalog["plan_id"],
                "price_id": catalog["price_id"],
            },
        )
        assert response.status_code == 201, response.text
        sub = response.json()
        _record(client, sub["id"], "api.calls", 5, start)

        client.app.state.clock = FrozenClock(change_at)
        changed = client.post(
            f"/api/v1/subscriptions/{sub['id']}/plan-change",
            json={"plan_id": new_plan["plan_id"]},
        )
        assert changed.status_code == 200, changed.text
        _record(client, sub["id"], "api.calls", 3, change_at)
    finally:
        client.app.state.clock = SystemClock()

    end = _at(sub["current_period_end"])
    _run_at(end + timedelta(seconds=1))
    # A second tick must not bill either closed segment again.
    _run_at(end + timedelta(seconds=2))

    usage = _invoices(client, sub["id"], kind="usage")
    assert len(usage) == 2, usage
    old = next(row for row in usage if _at(row["period_start"]) == start)
    new = next(row for row in usage if _at(row["period_start"]) == change_at)
    # The old segment closes at the change and is priced by the old plan.
    assert _at(old["period_end"]) == change_at
    assert old["subtotal_minor"] == 5 * 10
    # The new segment starts at the change and is priced by the new plan.
    assert _at(new["period_end"]) == end
    assert new["subtotal_minor"] == 3 * 20

    charges = sorted(_usage_charges(sub["id"]), key=lambda row: row.period_start)
    assert [(row.billable_quantity, row.unit_amount_minor) for row in charges] == [
        (5, 10),
        (3, 20),
    ]
    # The two windows meet exactly; neither instant is billed twice.
    assert charges[0].period_end == charges[1].period_start


def test_paused_forever_period_is_closed_by_the_billing_cycle(
    client: TestClient,
) -> None:
    """A subscription paused without resuming still pays its final usage."""
    sub = _priced_subscription(
        client, prices=[{"metric": "api.calls", "unit": 10}]
    )
    assert (
        client.post(f"/api/v1/subscriptions/{sub['id']}/pause").status_code == 200
    )
    start = datetime.now(UTC) - timedelta(days=2)
    end = datetime.now(UTC) - timedelta(days=1)
    session = _session()
    try:
        row = session.get(Subscription, uuid.UUID(sub["id"]))
        assert row is not None
        row.current_period_start = start
        row.current_period_end = end
        row.usage_period_start = start
        price = session.scalars(
            select(UsagePrice).where(UsagePrice.plan_id == row.plan_id)
        ).one()
        price.created_at = start - timedelta(hours=1)
        session.commit()
    finally:
        session.close()
    _record(client, sub["id"], "api.calls", 4, start)

    stats = _run_at(datetime.now(UTC))
    assert stats["usage_invoices"] == 1
    assert stats["usage_charges"] == 1
    usage = _invoices(client, sub["id"], kind="usage")
    assert len(usage) == 1
    assert usage[0]["subtotal_minor"] == 40
    assert _at(usage[0]["period_start"]) == start
    assert _at(usage[0]["period_end"]) == end

    # The cursor advanced, so the next tick has nothing to bill.
    _run_at(datetime.now(UTC) + timedelta(minutes=5))
    assert len(_invoices(client, sub["id"], kind="usage")) == 1
    assert len(_usage_charges(sub["id"])) == 1

    # Resuming after the worker closed the window starts a new period and
    # never re-bills the old one.
    resumed = client.post(f"/api/v1/subscriptions/{sub['id']}/resume")
    assert resumed.status_code == 200, resumed.text
    assert len(_invoices(client, sub["id"], kind="usage")) == 1
