"""Phase 74: issued invoices are database-enforced immutable documents.

Only lifecycle/courtesy fields may change after issuance. The billing snapshot
is write-once and may be rewritten only under the GDPR erasure opt-in. Line
items never change; refunds create credit notes instead.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.core.db import get_session_factory
from app.models.invoices import Invoice, InvoiceLineItem, InvoiceStatus
from tests.test_payments import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    _invoice,
    _login,
    _seed_users,
    _subscription,
)

pytestmark = pytest.mark.usefixtures("_seed_users")


def _invoice_row(invoice_id: str) -> Invoice:
    session = get_session_factory()()
    try:
        row = session.get(Invoice, uuid.UUID(invoice_id))
        assert row is not None
        session.expunge(row)
        return row
    finally:
        session.close()


def _first_line_item_id(invoice_id: str) -> uuid.UUID:
    session = get_session_factory()()
    try:
        item_id = session.scalar(
            select(InvoiceLineItem.id).where(
                InvoiceLineItem.invoice_id == uuid.UUID(invoice_id)
            )
        )
        assert item_id is not None
        return item_id
    finally:
        session.close()


def test_direct_financial_update_is_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    session = get_session_factory()()
    try:
        with pytest.raises(DBAPIError, match="immutable financial documents"):
            session.execute(
                text(
                    "UPDATE invoices SET total_minor = total_minor + 1 "
                    "WHERE id = :id"
                ),
                {"id": uuid.UUID(invoice["id"])},
            )
        session.rollback()
    finally:
        session.close()

    assert _invoice_row(invoice["id"]).total_minor == invoice["total_minor"]


def test_direct_delete_is_rejected(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    session = get_session_factory()()
    try:
        with pytest.raises(DBAPIError, match="DELETE is forbidden"):
            session.execute(
                text("DELETE FROM invoices WHERE id = :id"),
                {"id": uuid.UUID(invoice["id"])},
            )
        session.rollback()
    finally:
        session.close()

    assert _invoice_row(invoice["id"]).number == invoice["number"]


def test_payment_and_void_lifecycle_fields_are_still_allowed(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    _login(client, ADMIN)
    paid = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"]},
    )
    assert paid.status_code == 201, paid.text
    row = _invoice_row(invoice["id"])
    assert row.status == InvoiceStatus.paid
    assert row.amount_paid_minor == invoice["total_minor"]
    assert row.paid_at is not None

    # A fresh invoice can still be voided; the financial fields stay intact.
    other = _subscription(client)
    voidable = _invoice(client, other["id"])
    voided = client.post(f"/api/v1/invoices/{voidable['id']}/void")
    assert voided.status_code == 200, voided.text
    row = _invoice_row(voidable["id"])
    assert row.status == InvoiceStatus.void
    assert row.voided_at is not None
    assert row.total_minor == voidable["total_minor"]


def test_line_items_cannot_be_updated_or_deleted(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    item_id = _first_line_item_id(invoice["id"])

    session = get_session_factory()()
    try:
        with pytest.raises(DBAPIError, match="line items are immutable"):
            session.execute(
                text(
                    "UPDATE invoice_line_items "
                    "SET amount_minor = amount_minor + 1 WHERE id = :id"
                ),
                {"id": item_id},
            )
        session.rollback()

        with pytest.raises(DBAPIError, match="line items are immutable"):
            session.execute(
                text("DELETE FROM invoice_line_items WHERE id = :id"),
                {"id": item_id},
            )
        session.rollback()
    finally:
        session.close()

    assert _first_line_item_id(invoice["id"]) == item_id


def test_gdpr_erasure_rewrites_only_the_customer_block(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    before = _invoice_row(invoice["id"])
    before_snapshot = before.billing_snapshot
    assert isinstance(before_snapshot, dict)
    before_totals = dict(before_snapshot["totals"])

    _login(client, CUSTOMER)
    erased = client.post("/api/v1/me/erasure")
    assert erased.status_code == 200, erased.text

    after = _invoice_row(invoice["id"])
    assert isinstance(after.billing_snapshot, dict)
    assert after.billing_snapshot["customer"]["name"] == "Erased customer"
    assert after.billing_snapshot["customer"]["email"].startswith("deleted+")
    # Only personal data changed: the financial document is intact.
    assert after.billing_snapshot["totals"] == before_totals
    assert after.total_minor == invoice["total_minor"]
    assert after.billing_snapshot["invoice"] == before_snapshot["invoice"]

    # The opt-in is transaction-local. A later direct rewrite is refused again.
    session = get_session_factory()()
    try:
        with pytest.raises(DBAPIError, match="frozen after issuance"):
            session.execute(
                text(
                    "UPDATE invoices SET billing_snapshot = '{}'::jsonb "
                    "WHERE id = :id"
                ),
                {"id": uuid.UUID(invoice["id"])},
            )
        session.rollback()
    finally:
        session.close()
