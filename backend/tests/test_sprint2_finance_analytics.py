"""Sprint 2: invoice operations, manual payments, reconciliation and AR analytics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.db import get_session_factory
from app.core.money import format_amount, minor_unit_exponent
from app.core.security import hash_password
from app.models.invoices import Invoice
from app.models.payments import Payment, PaymentMethodKind
from app.models.user import User, UserRole
from app.services.invoice_pdf import format_minor

ADMIN = "admin@example.com"
STAFF = "staff@example.com"
CUSTOMER = "customer@example.com"
PASSWORD = "Str0ng!Pass"

pytestmark = pytest.mark.usefixtures("_seed_sprint2f_users")


@pytest.fixture()
def _seed_sprint2f_users(client: TestClient) -> None:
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
    resp = client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert resp.status_code == 200


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _catalog(
    client: TestClient,
    *,
    amount: int = 999_00,
    currency: str = "INR",
    tax: bool = True,
    cost: int = 0,
) -> dict:
    product = client.post(
        "/api/v1/products",
        json={"name": "Suite", "cost_price_minor": cost},
    ).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Pro", "interval_unit": "month", "interval_count": 1},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": currency, "unit_amount_minor": amount},
    ).json()
    tax_rate = (
        client.post("/api/v1/taxes", json={"name": "GST", "basis_points": 1800}).json()
        if tax
        else None
    )
    return {
        "product_id": product["id"],
        "plan_id": plan["id"],
        "price_id": price["id"],
        "tax_rate_id": tax_rate["id"] if tax_rate else None,
    }


def _subscribe(client: TestClient, catalog: dict, **overrides: object) -> dict:
    payload: dict = {
        "customer_id": _customer_id(client),
        "plan_id": catalog["plan_id"],
        "price_id": catalog["price_id"],
        "tax_rate_id": catalog.get("tax_rate_id"),
    }
    payload.update(overrides)
    resp = client.post("/api/v1/subscriptions", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _invoice(client: TestClient, subscription_id: str) -> dict:
    invoices = client.get(
        "/api/v1/invoices", params={"subscription_id": subscription_id}
    ).json()
    assert invoices, "subscription has no invoice"
    return invoices[0]


def _set_invoice_due_date(subscription_id: str, days_from_now: int) -> None:
    factory = get_session_factory()
    session = factory()
    try:
        invoice = session.scalar(
            select(Invoice).where(Invoice.subscription_id == UUID(subscription_id))
        )
        assert invoice is not None
        invoice.due_date = datetime.now(UTC) + timedelta(days=days_from_now)
        session.commit()
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Invoice document operations
# --------------------------------------------------------------------------- #


def test_invoice_line_items_freeze_variant_snapshot(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client, amount=100_00)
    variant = client.post(
        f"/api/v1/products/{catalog['product_id']}/variants",
        json={"name": "Odoo", "price_adjustment_minor": 25_00},
    ).json()
    sub = _subscribe(client, catalog, variant_id=variant["id"])

    invoice = _invoice(client, sub["id"])
    assert len(invoice["line_items"]) == 1
    line = invoice["line_items"][0]
    assert line["variant_label"] == "Odoo"
    assert line["variant_price_adjustment_minor"] == 25_00
    assert line["unit_amount_minor"] == 125_00


def test_invoice_send_records_sent_at_and_queues_email(
    client: TestClient, email_sender
) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])
    assert invoice["sent_at"] is None

    sent = client.post(f"/api/v1/invoices/{invoice['id']}/send")
    assert sent.status_code == 200, sent.text
    assert sent.json()["sent_at"] is not None
    assert any(
        invoice["number"] in message["subject"] for message in email_sender.sent
    )

    # A second send is allowed (re-send) and refreshes sent_at.
    again = client.post(f"/api/v1/invoices/{invoice['id']}/send")
    assert again.status_code == 200
    assert again.json()["sent_at"] is not None


def test_invoice_send_is_staff_only(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])

    _login(client, CUSTOMER)
    denied = client.post(f"/api/v1/invoices/{invoice['id']}/send")
    assert denied.status_code == 403


def test_invoice_send_rejects_void_invoice(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])
    assert client.post(f"/api/v1/invoices/{invoice['id']}/void").status_code == 200

    sent = client.post(f"/api/v1/invoices/{invoice['id']}/send")
    assert sent.status_code == 409


def test_invoice_listing_filters_by_issue_date(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])

    now = datetime.now(UTC)
    inside = client.get(
        "/api/v1/invoices",
        params={
            "start_date": (now - timedelta(days=1)).isoformat(),
            "end_date": (now + timedelta(days=1)).isoformat(),
        },
    )
    assert [i["id"] for i in inside.json()] == [invoice["id"]]

    outside = client.get(
        "/api/v1/invoices",
        params={
            "start_date": (now + timedelta(days=2)).isoformat(),
            "end_date": (now + timedelta(days=3)).isoformat(),
        },
    )
    assert outside.json() == []


# --------------------------------------------------------------------------- #
# Manual payments
# --------------------------------------------------------------------------- #


def test_manual_payment_records_method_and_backdated_date(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])
    paid_on = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)

    _login(client, STAFF)
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={
            "amount_minor": invoice["total_minor"],
            "note": "cash at the counter",
            "payment_method": "cash",
            "payment_date": paid_on.isoformat(),
        },
    )
    assert resp.status_code == 201, resp.text
    payment = resp.json()
    assert payment["payment_method"] == "cash"
    assert datetime.fromisoformat(payment["payment_date"]) == paid_on

    listed = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    assert len(listed) == 1
    assert listed[0]["payment_method"] == "cash"
    assert listed[0]["payment_date"].startswith("2026-01-15")


def test_manual_payment_defaults_to_bank_transfer(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])

    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": 100},
    )
    assert resp.status_code == 201
    assert resp.json()["payment_method"] == "bank_transfer"
    assert resp.json()["payment_date"] is not None


def test_manual_payment_rejects_unknown_method(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])

    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": 100, "payment_method": "barter"},
    )
    assert resp.status_code == 422


# --------------------------------------------------------------------------- #
# Bank statement reconciliation
# --------------------------------------------------------------------------- #


def test_reconciliation_records_bank_transfer_on_statement_date(
    client: TestClient, email_sender
) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])

    content = (
        "date,description,amount_minor,currency\n"
        f"2026-02-03,Wire for {invoice['number']},"
        f"{invoice['total_minor']},INR\n"
    )
    imported = client.post(
        "/api/v1/reconciliation/statements",
        json={"filename": "feb.csv", "content": content},
    )
    assert imported.status_code == 201, imported.text
    body = imported.json()
    assert body["status_counts"]["matched"] == 1
    row = body["rows"][0]
    assert row["invoice_id"] == invoice["id"]
    assert row["payment_id"] is not None

    payment = client.get(f"/api/v1/payments/{row['payment_id']}").json()
    assert payment["payment_method"] == "bank_transfer"
    assert payment["payment_date"].startswith("2026-02-03")

    factory = get_session_factory()
    session = factory()
    try:
        stored = session.get(Payment, UUID(row["payment_id"]))
        assert stored is not None
        assert stored.payment_method == PaymentMethodKind.bank_transfer
    finally:
        session.close()


def test_reconciliation_amount_mismatch_records_no_payment(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])

    content = (
        "date,description,amount_minor,currency\n"
        f"2026-02-03,Wire for {invoice['number']},1,INR\n"
    )
    imported = client.post(
        "/api/v1/reconciliation/statements",
        json={"filename": "mismatch.csv", "content": content},
    )
    assert imported.status_code == 201, imported.text
    body = imported.json()
    assert body["status_counts"]["amount_mismatch"] == 1
    assert body["rows"][0]["payment_id"] is None
    assert client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json() == []


# --------------------------------------------------------------------------- #
# Zero-decimal currency formatting (JPY PDF bug)
# --------------------------------------------------------------------------- #


def test_jpy_amounts_never_render_fractional_minor_units() -> None:
    assert minor_unit_exponent("JPY") == 0
    assert minor_unit_exponent("KRW") == 0
    assert format_amount(1_500, "JPY") == "1,500 JPY"
    assert format_minor(1_500, "JPY") == "1,500 JPY"
    assert format_minor(1_500, "INR") == "15.00 INR"


# --------------------------------------------------------------------------- #
# Analytics: window/currency filters, AR aging, overdue worklist, CSV
# --------------------------------------------------------------------------- #


def _pay_invoice(client: TestClient, invoice: dict) -> dict:
    resp = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"]},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_analytics_snapshot_filters_window_and_currency(
    client: TestClient,
) -> None:
    _login(client, ADMIN)
    inr_catalog = _catalog(client, amount=100_00, currency="INR")
    usd_catalog = _catalog(client, amount=50_00, currency="USD")
    inr_sub = _subscribe(client, inr_catalog)
    usd_sub = _subscribe(client, usd_catalog)
    inr_invoice = _invoice(client, inr_sub["id"])
    usd_invoice = _invoice(client, usd_sub["id"])
    inr_payment = _pay_invoice(client, inr_invoice)
    usd_payment = _pay_invoice(client, usd_invoice)

    now = datetime.now(UTC)
    factory = get_session_factory()
    session = factory()
    try:
        # Put the INR payment outside the reporting window, keep USD inside.
        inr_row = session.get(Payment, UUID(inr_payment["id"]))
        assert inr_row is not None
        inr_row.succeeded_at = now - timedelta(days=90)
        usd_row = session.get(Payment, UUID(usd_payment["id"]))
        assert usd_row is not None
        usd_row.succeeded_at = now - timedelta(hours=2)
        session.commit()
    finally:
        session.close()

    params = {
        "start_date": (now - timedelta(days=2)).isoformat(),
        "end_date": now.isoformat(),
    }
    usd = client.get("/api/v1/admin/analytics", params=params).json()
    usd_revenue = {
        row["currency"]: row["amount_minor"]
        for row in usd["revenue_this_month_by_currency"]
    }
    assert usd_revenue == {"USD": usd_invoice["total_minor"]}
    assert usd["window"]["start_date"] == params["start_date"]

    inr = client.get(
        "/api/v1/admin/analytics", params={**params, "currency": "INR"}
    ).json()
    assert inr["revenue_this_month_by_currency"] == []
    assert inr["window"]["start_date"] == params["start_date"]

    bad = client.get(
        "/api/v1/admin/analytics", params={"currency": "XYZ"}
    )
    assert bad.status_code == 400


def test_margin_report_consumes_cost_price_by_currency(client: TestClient) -> None:
    _login(client, ADMIN)
    inr_catalog = _catalog(client, amount=100_00, currency="INR", cost=40_00)
    usd_catalog = _catalog(client, amount=50_00, currency="USD", cost=20_00)
    _subscribe(client, inr_catalog, quantity=2)
    _subscribe(client, usd_catalog)

    resp = client.get("/api/v1/admin/analytics/margins")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["basis"].startswith("Recurring subscription book")
    assert body["as_of"]

    by_currency = {row["currency"]: row for row in body["by_currency"]}
    assert set(by_currency) == {"INR", "USD"}

    inr = by_currency["INR"]
    assert inr["subscription_count"] == 1
    assert inr["quantity"] == 2
    assert inr["revenue_minor"] == 200_00
    assert inr["cost_minor"] == 80_00
    assert inr["margin_minor"] == 120_00
    assert inr["margin_bps"] == 6000
    assert inr["products"] == [
        {
            "product_id": inr_catalog["product_id"],
            "product_name": "Suite",
            "subscription_count": 1,
            "quantity": 2,
            "revenue_minor": 200_00,
            "cost_minor": 80_00,
            "margin_minor": 120_00,
            "margin_bps": 6000,
        }
    ]

    usd = by_currency["USD"]
    assert usd["revenue_minor"] == 50_00
    assert usd["cost_minor"] == 20_00
    assert usd["margin_minor"] == 30_00

    filtered = client.get(
        "/api/v1/admin/analytics/margins", params={"currency": "INR"}
    ).json()
    assert [row["currency"] for row in filtered["by_currency"]] == ["INR"]

    bad = client.get(
        "/api/v1/admin/analytics/margins", params={"currency": "XYZ"}
    )
    assert bad.status_code == 400


def test_margin_report_excludes_canceled_subscriptions(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client, amount=100_00, cost=25_00)
    sub = _subscribe(client, catalog, quantity=1)
    params = {"currency": "INR"}

    before = client.get("/api/v1/admin/analytics/margins", params=params).json()
    assert before["by_currency"][0]["margin_minor"] == 75_00

    cancelled = client.post(
        f"/api/v1/subscriptions/{sub['id']}/cancel", json={"reason": "test"}
    )
    assert cancelled.status_code == 200, cancelled.text

    after = client.get("/api/v1/admin/analytics/margins", params=params).json()
    assert after["by_currency"] == []


def test_ar_aging_buckets_by_currency(client: TestClient) -> None:
    _login(client, ADMIN)
    offsets = {
        "current": 10,
        "1_30_days": -10,
        "31_60_days": -45,
        "61_90_days": -75,
        "90_plus_days": -120,
    }
    totals: dict[str, int] = {}
    for bucket, days in offsets.items():
        # A live customer may hold only one subscription per plan, so each
        # bucket gets its own plan.
        catalog = _catalog(client, amount=100_00)
        sub = _subscribe(client, catalog)
        invoice = _invoice(client, sub["id"])
        _set_invoice_due_date(sub["id"], days)
        totals[bucket] = invoice["total_minor"]

    resp = client.get(
        "/api/v1/admin/analytics/ar-aging", params={"currency": "INR"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["buckets"] == [
        "current",
        "1_30_days",
        "31_60_days",
        "61_90_days",
        "90_plus_days",
    ]
    assert len(body["by_currency"]) == 1
    entry = body["by_currency"][0]
    assert entry["currency"] == "INR"
    for bucket, expected in totals.items():
        assert entry[bucket]["amount_minor"] == expected
        assert entry[bucket]["invoice_count"] == 1
    assert entry["total_minor"] == sum(totals.values())
    assert entry["invoice_count"] == len(offsets)


def test_ar_aging_ignores_paid_and_future_due_invoices(client: TestClient) -> None:
    _login(client, ADMIN)
    overdue_catalog = _catalog(client, amount=100_00)
    overdue_sub = _subscribe(client, overdue_catalog)
    overdue_invoice = _invoice(client, overdue_sub["id"])
    _set_invoice_due_date(overdue_sub["id"], -10)

    paid_catalog = _catalog(client, amount=200_00)
    paid_sub = _subscribe(client, paid_catalog)
    paid_invoice = _invoice(client, paid_sub["id"])
    _set_invoice_due_date(paid_sub["id"], -10)
    _pay_invoice(client, paid_invoice)

    body = client.get("/api/v1/admin/analytics/ar-aging").json()
    entry = body["by_currency"][0]
    assert entry["invoice_count"] == 1
    assert entry["1_30_days"]["amount_minor"] == overdue_invoice["total_minor"]


def test_overdue_worklist_and_csv_export(client: TestClient) -> None:
    _login(client, ADMIN)
    catalog = _catalog(client, amount=100_00)
    sub = _subscribe(client, catalog)
    invoice = _invoice(client, sub["id"])
    _set_invoice_due_date(sub["id"], -12)

    worklist = client.get("/api/v1/admin/analytics/overdue")
    assert worklist.status_code == 200, worklist.text
    rows = worklist.json()
    assert len(rows) == 1
    row = rows[0]
    assert row["invoice_id"] == invoice["id"]
    assert row["number"] == invoice["number"]
    assert row["customer_email"] == CUSTOMER
    assert row["remaining_minor"] == invoice["total_minor"]
    assert row["days_overdue"] >= 12

    csv_response = client.get("/api/v1/admin/analytics/overdue.csv")
    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert "attachment" in csv_response.headers["content-disposition"]
    lines = csv_response.text.strip().splitlines()
    assert lines[0].startswith("number,")
    assert any(invoice["number"] in line for line in lines[1:])

    _login(client, CUSTOMER)
    assert client.get("/api/v1/admin/analytics/overdue").status_code == 403
