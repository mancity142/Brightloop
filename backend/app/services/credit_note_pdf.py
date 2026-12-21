"""Deterministic PDF rendering for credit notes (Sprint 3).

Like :mod:`app.services.invoice_pdf`, this renderer is a pure function of the
refund's immutable ``billing_snapshot``. It reads no clock, performs no query
and fixes the PDF invariant flag, so the same credit note always renders to
byte-identical ``CN-000001.pdf`` bytes.

The layout intentionally mirrors an invoice so a customer or auditor can read
the two documents side by side: seller, bill-to, the original invoice number,
the refunded line items with their proportional tax, and the credit total.
"""

from __future__ import annotations

import io
from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.services.invoice_pdf import (
    ACCENT,
    CONTENT_WIDTH,
    DARK,
    MARGIN,
    MUTED,
    PAGE_HEIGHT,
    PAGE_WIDTH,
    RULE,
    _ensure_space,
    _text,
    _wrap,
    format_minor,
)


def _header(pdf: canvas.Canvas, snapshot: dict[str, Any]) -> float:
    seller = snapshot.get("seller", {})
    credit_note = snapshot.get("credit_note", {})
    y = PAGE_HEIGHT - MARGIN
    pdf.setFillColorRGB(*DARK)
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(MARGIN, y, _text(seller.get("name") or "Credit note"))
    y -= 18
    pdf.setFont("Helvetica", 9)
    pdf.setFillColorRGB(*MUTED)
    for line in str(seller.get("address") or "").splitlines():
        if line.strip():
            pdf.drawString(MARGIN, y, _text(line))
            y -= 12
    if seller.get("tax_id"):
        pdf.drawString(MARGIN, y, _text(f"Tax ID: {seller['tax_id']}"))
        y -= 12

    pdf.setFillColorRGB(*ACCENT)
    pdf.setFont("Helvetica-Bold", 24)
    pdf.drawRightString(PAGE_WIDTH - MARGIN, PAGE_HEIGHT - MARGIN, "CREDIT NOTE")
    pdf.setFillColorRGB(*DARK)
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawRightString(
        PAGE_WIDTH - MARGIN,
        PAGE_HEIGHT - MARGIN - 20,
        _text(credit_note.get("number")),
    )
    pdf.setFont("Helvetica", 9)
    pdf.setFillColorRGB(*MUTED)
    pdf.drawRightString(
        PAGE_WIDTH - MARGIN,
        PAGE_HEIGHT - MARGIN - 34,
        _text(f"Issued: {credit_note.get('issued_date')}"),
    )
    pdf.drawRightString(
        PAGE_WIDTH - MARGIN,
        PAGE_HEIGHT - MARGIN - 46,
        _text(f"For invoice: {snapshot.get('invoice', {}).get('number')}"),
    )
    return min(y, PAGE_HEIGHT - MARGIN - 70) - 16


def _party_block(pdf: canvas.Canvas, snapshot: dict[str, Any], y: float) -> float:
    customer = snapshot.get("customer", {})
    credit_note = snapshot.get("credit_note", {})
    pdf.setFillColorRGB(*MUTED)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(MARGIN, y, "CREDIT TO")
    y -= 13
    pdf.setFillColorRGB(*DARK)
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(MARGIN, y, _text(customer.get("name") or "Customer"))
    y -= 12
    pdf.setFont("Helvetica", 9)
    for line in str(customer.get("address") or "").splitlines():
        if line.strip():
            pdf.drawString(MARGIN, y, _text(line))
            y -= 11
    pdf.drawString(MARGIN, y, _text(customer.get("email") or ""))
    y -= 11

    pdf.setFillColorRGB(*MUTED)
    pdf.setFont("Helvetica-Bold", 8)
    label_x = PAGE_WIDTH - MARGIN - 180
    pdf.drawString(label_x, y + 23, "CURRENCY")
    pdf.setFillColorRGB(*DARK)
    pdf.setFont("Helvetica", 9)
    pdf.drawRightString(
        PAGE_WIDTH - MARGIN, y + 23, _text(credit_note.get("currency"))
    )
    if credit_note.get("reason"):
        pdf.setFillColorRGB(*MUTED)
        pdf.setFont("Helvetica-Bold", 8)
        pdf.drawString(label_x, y + 9, "REASON")
        pdf.setFillColorRGB(*DARK)
        pdf.setFont("Helvetica", 9)
        pdf.drawRightString(
            PAGE_WIDTH - MARGIN, y + 9, _text(str(credit_note["reason"])[:60])
        )
    return y - 22


def _table_header(pdf: canvas.Canvas, y: float) -> float:
    pdf.setFillColorRGB(*ACCENT)
    pdf.rect(MARGIN, y - 4, CONTENT_WIDTH, 18, stroke=0, fill=1)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(MARGIN + 6, y + 1, "DESCRIPTION")
    pdf.drawRightString(MARGIN + CONTENT_WIDTH - 140, y + 1, "NET")
    pdf.drawRightString(MARGIN + CONTENT_WIDTH - 70, y + 1, "TAX")
    pdf.drawRightString(MARGIN + CONTENT_WIDTH - 6, y + 1, "CREDIT")
    return y - 18


def render_credit_note_pdf(snapshot: dict[str, Any]) -> bytes:
    """Render ``snapshot`` to deterministic credit-note PDF bytes."""
    if not isinstance(snapshot, dict) or "credit_note" not in snapshot:
        raise ValueError("credit note billing_snapshot is missing or malformed")
    credit_note = snapshot["credit_note"]
    currency = str(credit_note.get("currency") or "")
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4, invariant=1)
    pdf.setTitle(_text(f"Credit note {credit_note.get('number')}"))
    pdf.setAuthor(_text(snapshot.get("seller", {}).get("name") or "Brightloop"))

    y = _header(pdf, snapshot)
    y = _party_block(pdf, snapshot, y)
    y = _table_header(pdf, y)

    pdf.setFillColorRGB(*DARK)
    for item in snapshot.get("line_items", []):
        lines = _wrap(
            pdf,
            str(item.get("description") or ""),
            font="Helvetica",
            size=9,
            width=CONTENT_WIDTH - 190,
        )
        row_height = 12 * len(lines) + 8
        y, _ = _ensure_space(pdf, y, row_height)
        pdf.setFont("Helvetica", 9)
        text_y = y - 10
        for line in lines:
            pdf.drawString(MARGIN + 6, text_y, line)
            text_y -= 12
        pdf.drawRightString(
            MARGIN + CONTENT_WIDTH - 140,
            y - 10,
            _text(format_minor(int(item.get("amount_minor", 0)), currency)),
        )
        pdf.drawRightString(
            MARGIN + CONTENT_WIDTH - 70,
            y - 10,
            _text(format_minor(int(item.get("tax_minor", 0)), currency)),
        )
        pdf.drawRightString(
            MARGIN + CONTENT_WIDTH - 6,
            y - 10,
            _text(
                format_minor(
                    int(item.get("amount_minor", 0)) + int(item.get("tax_minor", 0)),
                    currency,
                )
            ),
        )
        y -= row_height
        pdf.setStrokeColorRGB(*RULE)
        pdf.setLineWidth(0.4)
        pdf.line(MARGIN, y + 4, MARGIN + CONTENT_WIDTH, y + 4)

    totals = snapshot.get("totals", {})
    y, _ = _ensure_space(pdf, y, 110)
    y -= 10
    label_x = MARGIN + CONTENT_WIDTH - 190
    value_x = MARGIN + CONTENT_WIDTH - 6
    pdf.setFont("Helvetica", 9)
    pdf.setFillColorRGB(*MUTED)
    pdf.drawString(label_x, y, "Net credit")
    pdf.setFillColorRGB(*DARK)
    pdf.drawRightString(
        value_x, y, _text(format_minor(int(totals.get("subtotal_minor", 0)), currency))
    )
    y -= 14
    pdf.setFillColorRGB(*MUTED)
    pdf.drawString(label_x, y, "Tax reversed")
    pdf.setFillColorRGB(*DARK)
    pdf.drawRightString(
        value_x, y, _text(format_minor(int(totals.get("tax_minor", 0)), currency))
    )
    y -= 14

    pdf.setStrokeColorRGB(*DARK)
    pdf.setLineWidth(0.8)
    pdf.line(label_x, y + 4, value_x, y + 4)
    y -= 12
    pdf.setFillColorRGB(*DARK)
    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(label_x, y, "TOTAL CREDIT")
    pdf.drawRightString(
        value_x, y, _text(format_minor(int(totals.get("total_minor", 0)), currency))
    )
    y -= 26

    pdf.setFillColorRGB(*MUTED)
    pdf.setFont("Helvetica", 8)
    pdf.drawString(
        MARGIN,
        MARGIN + 24,
        _text(
            "This credit note was generated from an immutable snapshot. "
            "Tax is reversed in proportion to the original invoice."
        ),
    )
    pdf.drawString(
        MARGIN,
        MARGIN + 12,
        _text(f"Credit note {credit_note.get('number')} - page 1"),
    )
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


__all__ = ["render_credit_note_pdf"]
