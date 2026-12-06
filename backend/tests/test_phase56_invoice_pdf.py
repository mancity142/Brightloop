"""Phase 56: immutable invoice snapshots, deterministic PDFs and email."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core.db import get_session_factory
from app.models.invoices import Invoice
from app.models.outbox import OutboxEmail, OutboxStatus
from app.services.email import EmailAttachment
from app.services.invoice_pdf import render_invoice_pdf
from tests.test_payments import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    _invoice,
    _login,
    _seed_users,
    _subscription,
)

pytestmark = pytest.mark.usefixtures("_seed_users")


def _snapshot(invoice_id: str) -> dict:
    session = get_session_factory()()
    try:
        invoice = session.get(Invoice, uuid.UUID(invoice_id))
        assert invoice is not None and invoice.billing_snapshot is not None
        return invoice.billing_snapshot
    finally:
        session.close()


def test_pdf_is_rendered_from_a_stored_immutable_snapshot(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    snapshot = _snapshot(invoice["id"])

    assert snapshot["invoice"]["number"] == invoice["number"]
    assert snapshot["totals"]["total_minor"] == invoice["total_minor"]
    assert snapshot["line_items"]
    assert snapshot["customer"]["email"] == CUSTOMER

    _login(client, CUSTOMER)
    response = client.get(f"/api/v1/invoices/{invoice['id']}/pdf")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert (
        response.headers["content-disposition"]
        == f'attachment; filename="{invoice["number"]}.pdf"'
    )
    assert response.content.startswith(b"%PDF")
    assert len(response.content) > 1_000

    # Byte-identical rendering: no clock, random id or mutable state.
    assert render_invoice_pdf(snapshot) == response.content
    assert render_invoice_pdf(snapshot) == render_invoice_pdf(snapshot)


def test_invoice_email_carries_the_pdf_and_blanks_bytes_after_send(
    client: TestClient, email_sender
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    attached = [
        message
        for message in email_sender.sent
        if isinstance(message.get("attachment"), EmailAttachment)
    ]
    assert len(attached) == 1
    attachment = attached[0]["attachment"]
    assert attachment.filename == f"{invoice['number']}.pdf"
    assert attachment.content_type == "application/pdf"
    assert attachment.data.startswith(b"%PDF")

    session = get_session_factory()()
    try:
        row = session.scalar(
            select(OutboxEmail).where(
                OutboxEmail.subject.contains(invoice["number"])
            )
        )
        assert row is not None
        assert row.status == OutboxStatus.sent
        assert row.attachment_data is None
        assert row.body == ""
    finally:
        session.close()


def test_pdf_reflects_the_snapshot_after_a_refund(
    client: TestClient,
) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    before = _snapshot(invoice["id"])

    _login(client, ADMIN)
    manual = client.post(
        f"/api/v1/invoices/{invoice['id']}/payments",
        json={"amount_minor": invoice["total_minor"]},
    )
    assert manual.status_code == 201
    refund = client.post(
        f"/api/v1/invoices/{invoice['id']}/refunds",
        json={"amount_minor": 100_00, "reason": "Goodwill"},
    )
    assert refund.status_code == 201, refund.text

    after = _snapshot(invoice["id"])
    assert after == before  # the document itself never mutates
    assert client.get(
        f"/api/v1/invoices/{invoice['id']}/pdf"
    ).content == render_invoice_pdf(before)


def test_pre_snapshot_invoice_has_no_pdf(client: TestClient) -> None:
    sub = _subscription(client)
    invoice = _invoice(client, sub["id"])
    session = get_session_factory()()
    try:
        # Phase 74 freezes the snapshot in the database. This test simulates a
        # legacy pre-snapshot invoice, so it bypasses the guard explicitly.
        session.execute(text("ALTER TABLE invoices DISABLE TRIGGER invoices_immutable"))
        row = session.get(Invoice, uuid.UUID(invoice["id"]))
        row.billing_snapshot = None
        session.flush()
        session.execute(text("ALTER TABLE invoices ENABLE TRIGGER invoices_immutable"))
        session.commit()
    finally:
        session.close()

    _login(client, ADMIN)
    response = client.get(f"/api/v1/invoices/{invoice['id']}/pdf")
    assert response.status_code == 409
    assert "snapshot" in response.json()["error"]["message"].lower()
