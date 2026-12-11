"""Deterministic PDF rendering for invoices (Phase 56).

The renderer is a pure function of the invoice's immutable
``billing_snapshot``: it never queries the database, never reads the current
clock and never uses random identifiers. ``Canvas(invariant=1)`` removes
PDF creation timestamps and document IDs, so rendering the same snapshot
twice produces byte-identical output (pinned by a test).

Only built-in Helvetica fonts are used; all text is sanitised to Latin-1 so
a customer name containing e.g. a CJK character cannot crash a payroll run.
"""

from __future__ import annotations

import io
from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN = 50
CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN
DARK = (0.12, 0.14, 0.18)
MUTED = (0.38, 0.41, 0.46)
RULE = (0.78, 0.80, 0.84)
ACCENT = (0.10, 0.36, 0.72)


def _text(value: object) -> str:
    """Latin-1-safe text for the built-in fonts."""
    return str(value if value is not None else "").encode(
        "latin-1", "replace"
    ).decode("latin-1")


def format_minor(amount_minor: int, currency: str) -> str:
    """Format integer minor units without ever using a float.

    Zero-decimal currencies (JPY, KRW) must not render a fractional part;
    they share ``core.money.minor_unit_exponent`` with emails and the UI.
    """
    from app.core.money import minor_unit_exponent

    digits = minor_unit_exponent(currency)
    sign = "-" if amount_minor < 0 else ""
    value = abs(int(amount_minor))
    whole, fraction = divmod(value, 10**digits)
    if digits == 0:
        return f"{sign}{whole:,} {currency}"
    return f"{sign}{whole:,}.{fraction:0{digits}d} {currency}"


def _wrap(
    pdf: canvas.Canvas, text: str, *, font: str, size: float, width: float
) -> list[str]:
    words = _text(text).split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if pdf.stringWidth(candidate, font, size) <= width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _header(pdf: canvas.Canvas, snapshot: dict[str, Any]) -> float:
    seller = snapshot.get("seller", {})
    invoice = snapshot.get("invoice", {})
    y = PAGE_HEIGHT - MARGIN
    pdf.setFillColorRGB(*DARK)
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(MARGIN, y, _text(seller.get("name") or "Invoice"))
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
    pdf.setFont("Helvetica-Bold", 26)
    pdf.drawRightString(PAGE_WIDTH - MARGIN, PAGE_HEIGHT - MARGIN, "INVOICE")
    pdf.setFillColorRGB(*DARK)
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawRightString(
        PAGE_WIDTH - MARGIN, PAGE_HEIGHT - MARGIN - 20, _text(invoice.get("number"))
    )
    pdf.setFont("Helvetica", 9)
    pdf.setFillColorRGB(*MUTED)
    pdf.drawRightString(
        PAGE_WIDTH - MARGIN,
        PAGE_HEIGHT - MARGIN - 34,
        _text(f"Issued: {invoice.get('issued_date')}"),
    )
    pdf.drawRightString(
        PAGE_WIDTH - MARGIN,
        PAGE_HEIGHT - MARGIN - 46,
        _text(f"Due: {invoice.get('due_date')}"),
    )
    return min(y, PAGE_HEIGHT - MARGIN - 70) - 16


def _party_block(pdf: canvas.Canvas, snapshot: dict[str, Any], y: float) -> float:
    customer = snapshot.get("customer", {})
    invoice = snapshot.get("invoice", {})
    pdf.setFillColorRGB(*MUTED)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(MARGIN, y, "BILL TO")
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
    pdf.drawString(label_x, y + 23, "BILLING PERIOD")
    pdf.setFillColorRGB(*DARK)
    pdf.setFont("Helvetica", 9)
    period = f"{invoice.get('period_start_date')} - {invoice.get('period_end_date')}"
    pdf.drawRightString(PAGE_WIDTH - MARGIN, y + 23, _text(period))
    pdf.setFillColorRGB(*MUTED)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(label_x, y + 9, "CURRENCY")
    pdf.setFillColorRGB(*DARK)
    pdf.setFont("Helvetica", 9)
    pdf.drawRightString(PAGE_WIDTH - MARGIN, y + 9, _text(invoice.get("currency")))
    return y - 22


def _table_header(pdf: canvas.Canvas, y: float) -> float:
    pdf.setFillColorRGB(*ACCENT)
    pdf.rect(MARGIN, y - 4, CONTENT_WIDTH, 18, stroke=0, fill=1)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(MARGIN + 6, y + 1, "DESCRIPTION")
    pdf.drawRightString(MARGIN + CONTENT_WIDTH - 150, y + 1, "QTY")
    pdf.drawRightString(MARGIN + CONTENT_WIDTH - 70, y + 1, "UNIT")
    pdf.drawRightString(MARGIN + CONTENT_WIDTH - 6, y + 1, "AMOUNT")
    return y - 18


def _ensure_space(pdf: canvas.Canvas, y: float, needed: float) -> tuple[float, bool]:
    if y - needed >= MARGIN + 80:
        return y, False
    pdf.showPage()
    return PAGE_HEIGHT - MARGIN - 20, True


def render_invoice_pdf(snapshot: dict[str, Any]) -> bytes:
    """Render ``snapshot`` to deterministic PDF bytes."""
    if not isinstance(snapshot, dict) or "invoice" not in snapshot:
        raise ValueError("billing_snapshot is missing or malformed")
    invoice = snapshot["invoice"]
    currency = str(invoice.get("currency") or "")
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4, invariant=1)
    pdf.setTitle(_text(f"Invoice {invoice.get('number')}"))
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
            MARGIN + CONTENT_WIDTH - 150,
            y - 10,
            _text(str(item.get("quantity", 0))),
        )
        pdf.drawRightString(
            MARGIN + CONTENT_WIDTH - 70,
            y - 10,
            _text(format_minor(int(item.get("unit_amount_minor", 0)), currency)),
        )
        pdf.drawRightString(
            MARGIN + CONTENT_WIDTH - 6,
            y - 10,
            _text(format_minor(int(item.get("amount_minor", 0)), currency)),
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
    for label, key in (("Subtotal", "subtotal_minor"), ("Discount", "discount_minor")):
        amount = int(totals.get(key, 0))
        if key == "discount_minor" and amount == 0:
            continue
        pdf.drawString(label_x, y, label)
        pdf.setFillColorRGB(*DARK)
        pdf.drawRightString(value_x, y, _text(format_minor(amount, currency)))
        pdf.setFillColorRGB(*MUTED)
        y -= 14
    tax = int(totals.get("tax_minor", 0))
    if tax:
        tax_row = snapshot.get("tax") or {}
        label = f"Tax ({tax_row.get('name') or 'tax'})"
        pdf.drawString(label_x, y, _text(label))
        pdf.setFillColorRGB(*DARK)
        pdf.drawRightString(value_x, y, _text(format_minor(tax, currency)))
        y -= 14

    pdf.setStrokeColorRGB(*DARK)
    pdf.setLineWidth(0.8)
    pdf.line(label_x, y + 4, value_x, y + 4)
    y -= 12
    pdf.setFillColorRGB(*DARK)
    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(label_x, y, "TOTAL")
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
            "This invoice was generated from an immutable billing snapshot. "
            "Amounts are recorded in minor units."
        ),
    )
    pdf.drawString(
        MARGIN,
        MARGIN + 12,
        _text(f"Invoice {invoice.get('number')} - page 1"),
    )
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
