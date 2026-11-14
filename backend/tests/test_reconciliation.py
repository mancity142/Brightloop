"""Phase 15 tests: bank-statement reconciliation (DECISIONS-029).

Statements are imported through the API; assertions go through the API
(invoices paid, payments recorded, row statuses) - measured, not invented.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_session_factory
from app.core.security import hash_password
from app.models.user import User, UserRole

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
    product = client.post("/api/v1/products", json={"name": "Rec Suite"}).json()
    plan = client.post(
        f"/api/v1/products/{product['id']}/plans",
        json={"name": "Rec Pro", "interval_unit": "month"},
    ).json()
    client.patch(f"/api/v1/plans/{plan['id']}", json={"status": "active"})
    price = client.post(
        f"/api/v1/plans/{plan['id']}/prices",
        json={"currency": "INR", "unit_amount_minor": 999_00},
    ).json()
    return {"plan_id": plan["id"], "price_id": price["id"]}


def _customer_id(client: TestClient) -> str:
    return next(
        u for u in client.get("/api/v1/admin/users").json() if u["email"] == CUSTOMER
    )["id"]


def _subscription(client: TestClient) -> str:
    catalog = _catalog(client)
    resp = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": _customer_id(client),
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _invoice(client: TestClient, sub_id: str) -> dict:
    invoices = client.get("/api/v1/invoices", params={"subscription_id": sub_id}).json()
    assert len(invoices) == 1
    return invoices[0]


def _csv(*lines: str) -> str:
    header = "date,description,amount_minor,currency"
    return "\n".join([header, *lines]) + "\n"


def _import(client: TestClient, content: str, filename: str = "bank.csv"):
    _login(client, STAFF)
    return client.post(
        "/api/v1/reconciliation/statements",
        json={"filename": filename, "content": content},
    )


# --------------------------------------------------------------------------- #
# Matching rules
# --------------------------------------------------------------------------- #


def test_reference_match_records_payment_and_pays_invoice(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub)

    resp = _import(
        client,
        _csv(f"2026-11-01,Bank transfer for {invoice['number']},99900,INR"),
    )
    assert resp.status_code == 201, resp.text
    detail = resp.json()
    assert detail["row_count"] == 1
    assert detail["status_counts"] == {"matched": 1}
    assert detail["recorded_payments_minor"] == 999_00

    row = detail["rows"][0]
    assert row["status"] == "matched"
    assert row["invoice_id"] == invoice["id"]
    assert row["payment_id"] is not None
    assert "Recorded manual payment" in row["note"]

    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "paid"

    payments = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    assert payments[0]["gateway"] == "manual"
    assert "Bank statement" in payments[0]["note"]


def test_reference_match_with_wrong_amount_is_flagged_not_recorded(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub)

    resp = _import(
        client, _csv(f"2026-11-01,{invoice['number']} partial,50000,INR")
    )
    assert resp.status_code == 201, resp.text
    row = resp.json()["rows"][0]
    assert row["status"] == "amount_mismatch"
    assert row["payment_id"] is None
    assert "remaining due" in row["note"]

    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "open"
    assert after["amount_paid_minor"] == 0


def test_unique_amount_match_without_reference(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub)

    resp = _import(
        client, _csv("2026-11-02,UTR 882134098,99900,INR")
    )
    assert resp.status_code == 201, resp.text
    row = resp.json()["rows"][0]
    assert row["status"] == "matched"
    assert row["invoice_id"] == invoice["id"]
    assert "unique amount" in row["note"]

    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "paid"


def test_ambiguous_amount_match_needs_reference(client: TestClient) -> None:
    first_sub = _subscription(client)
    second_sub = _subscription(client)
    first = _invoice(client, first_sub)
    second = _invoice(client, second_sub)
    assert first["total_minor"] == second["total_minor"] == 999_00

    resp = _import(
        client, _csv("2026-11-03,Wire without reference,99900,INR")
    )
    assert resp.status_code == 201, resp.text
    row = resp.json()["rows"][0]
    assert row["status"] == "ambiguous"
    assert "2 open invoices" in row["note"]
    assert row["payment_id"] is None

    for invoice in (first, second):
        after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
        assert after["status"] == "open"


def test_unknown_reference_and_wrong_currency_unmatched(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub)

    resp = _import(
        client,
        _csv(
            "2026-11-04,INV-999999 transfer,99900,INR",          # nonexistent
            f"2026-11-05,{invoice['number']} in USD,99900,USD",  # currency mismatch
        ),
    )
    assert resp.status_code == 201, resp.text
    rows = resp.json()["rows"]
    assert rows[0]["status"] == "unmatched"
    assert "does not exist" in rows[0]["note"]
    assert rows[1]["status"] == "unmatched"
    assert "USD" in rows[1]["note"]

    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "open"


def test_second_row_for_invoice_paid_in_same_statement_is_unmatched(
    client: TestClient,
) -> None:
    """A row matched earlier in the same statement pays the invoice in full;
    a second row for the same invoice must not double-record."""
    sub = _subscription(client)
    invoice = _invoice(client, sub)

    resp = _import(
        client,
        _csv(
            f"2026-11-06,{invoice['number']} wire,99900,INR",
            f"2026-11-06,{invoice['number']} duplicate wire,99900,INR",
        ),
    )
    assert resp.status_code == 201, resp.text
    detail = resp.json()
    assert detail["status_counts"] == {"matched": 1, "unmatched": 1}
    assert detail["rows"][0]["status"] == "matched"
    assert detail["rows"][1]["status"] == "unmatched"
    assert "not open" in detail["rows"][1]["note"]

    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "paid"
    assert after["amount_paid_minor"] == 999_00


# --------------------------------------------------------------------------- #
# Idempotency + malformed input
# --------------------------------------------------------------------------- #


def test_reimporting_same_content_is_rejected(client: TestClient) -> None:
    _subscription(client)  # an open invoice exists so the first import matches
    content = _csv("2026-11-08,UTR 555,99900,INR")

    first = _import(client, content, "bank-nov.csv")
    assert first.status_code == 201, first.text

    second = _import(client, content, "bank-nov-copy.csv")
    assert second.status_code == 409
    assert "already been imported" in second.json()["error"]["message"]


def test_malformed_csv_rejected_with_line_details(client: TestClient) -> None:
    _subscription(client)

    bad_header = _import(client, "day,desc,amt\n2026-11-01,x,100\n")
    assert bad_header.status_code == 400
    assert "missing required column(s)" in bad_header.json()["error"]["message"]

    bad_date = _import(client, _csv("01-11-2026,x,100,INR"))
    assert bad_date.status_code == 400
    assert "Line 2" in bad_date.json()["error"]["message"]

    bad_amount = _import(client, _csv("2026-11-01,x,10.50,INR"))
    assert bad_amount.status_code == 400
    assert "minor units" in bad_amount.json()["error"]["message"]

    no_rows = _import(client, _csv())
    assert no_rows.status_code == 400
    assert "no rows" in no_rows.json()["error"]["message"]


# --------------------------------------------------------------------------- #
# RBAC + listing
# --------------------------------------------------------------------------- #


def test_customer_cannot_import_or_list_statements(client: TestClient) -> None:
    _subscription(client)
    _login(client, CUSTOMER)
    resp = client.post(
        "/api/v1/reconciliation/statements",
        json={"filename": "bank.csv", "content": _csv("2026-11-08,x,100,INR")},
    )
    assert resp.status_code == 403
    resp = client.get("/api/v1/reconciliation/statements")
    assert resp.status_code == 403


def test_statements_list_and_detail_roundtrip(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub)

    created = _import(
        client,
        _csv(f"2026-11-09,{invoice['number']},99900,INR"),
        "statement-a.csv",
    )
    assert created.status_code == 201, created.text
    statement_id = created.json()["id"]

    listed = client.get("/api/v1/reconciliation/statements")
    assert listed.status_code == 200
    assert [s["id"] for s in listed.json()] == [statement_id]

    detail = client.get(f"/api/v1/reconciliation/statements/{statement_id}")
    assert detail.status_code == 200
    assert detail.json()["filename"] == "statement-a.csv"
    assert detail.json()["rows"][0]["status"] == "matched"

    missing = client.get("/api/v1/reconciliation/statements")
    assert missing.status_code == 200
    unknown = client.get(
        "/api/v1/reconciliation/statements/00000000-0000-0000-0000-00000000000f"
    )
    assert unknown.status_code == 404
