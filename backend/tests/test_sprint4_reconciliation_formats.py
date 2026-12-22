"""Sprint 4: CAMT.053 and OFX bank-statement parsing through reconciliation."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.core.errors import ValidationError
from app.services.statement_parsers import (
    detect_statement_format,
    parse_camt053,
    parse_ofx,
)
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    STAFF,
    _create_subscription,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

STATEMENTS = "/api/v1/reconciliation/statements"
CAMT_NS = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"


def _invoice(client: TestClient) -> dict:
    sub = _create_subscription(client, tax=False)
    invoices = client.get(
        "/api/v1/invoices", params={"subscription_id": sub["id"]}
    ).json()
    assert len(invoices) == 1
    return invoices[0]


def _post(client: TestClient, content: str, filename: str = "statement.xml"):
    return client.post(
        STATEMENTS, json={"filename": filename, "content": content}
    )


def _import(client: TestClient, content: str, filename: str = "statement.xml"):
    _login(client, STAFF)
    return _post(client, content, filename)


def _camt_entry(
    *,
    amount: str = "999.00",
    ccy: str = "INR",
    indicator: str = "CRDT",
    status: str = "BOOK",
    status_plain: bool = False,
    booking: str | None = "2026-11-01",
    value: str | None = None,
    remittance: str | None = None,
    addtl: str | None = None,
    end_to_end: str | None = None,
    tx_dtls: bool = True,
) -> str:
    if status_plain:
        sts = f"<Sts>{status}</Sts>" if status else ""
    else:
        sts = f"<Sts><Cd>{status}</Cd></Sts>" if status else ""
    dates = ""
    if booking is not None:
        dates += f"<BookgDt><Dt>{booking}</Dt></BookgDt>"
    if value is not None:
        dates += f"<ValDt><DtTm>{value}</DtTm></ValDt>"
    details = ""
    if tx_dtls or remittance or end_to_end:
        refs = f"<Refs><EndToEndId>{end_to_end}</EndToEndId></Refs>" if end_to_end else ""
        rmt = f"<RmtInf><Ustrd>{remittance}</Ustrd></RmtInf>" if remittance else ""
        details = f"<NtryDtls><TxDtls>{refs}{rmt}</TxDtls></NtryDtls>"
    extra = f"<AddtlNtryInf>{addtl}</AddtlNtryInf>" if addtl else ""
    return (
        f'<Ntry><Amt Ccy="{ccy}">{amount}</Amt>'
        f"<CdtDbtInd>{indicator}</CdtDbtInd>{sts}{dates}{details}{extra}</Ntry>"
    )


def _camt(*entries: str, namespace: str = CAMT_NS) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<Document xmlns="{namespace}"><BkToCstmrStmt><Stmt>'
        "<Id>STMT-1</Id><Acct><Id><IBAN>IN00TEST0001</IBAN></Id></Acct>"
        f"{''.join(entries)}"
        "</Stmt></BkToCstmrStmt></Document>"
    )


OFX_SGML_TEMPLATE = (
    "OFXHEADER:100\n"
    "DATA:OFXSGML\n"
    "VERSION:102\n"
    "SECURITY:NONE\n"
    "ENCODING:USASCII\n"
    "CHARSET:1252\n"
    "COMPRESSION:NONE\n"
    "OLDFILEUID:NONE\n"
    "NEWFILEUID:NONE\n"
    "\n"
    "<OFX>\n"
    "<SIGNONMSGSRSV1><SONRS><STATUS><CODE>0<SEVERITY>INFO</STATUS>\n"
    "<DTSERVER>20261101120000<LANGUAGE>ENG</SONRS></SIGNONMSGSRSV1>\n"
    "<BANKMSGSRSV1><STMTTRNRS><TRNUID>1<STATUS><CODE>0<SEVERITY>INFO</STATUS>\n"
    "<STMTRS><CURDEF>INR<BANKACCTFROM><BANKID>123<ACCTID>456"
    "<ACCTTYPE>CHECKING</BANKACCTFROM>\n"
    "<BANKTRANLIST><DTSTART>20261101<DTEND>20261130\n"
    "<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261101100000<TRNAMT>-250.00"
    "<FITID>D1<NAME>Bank fee</STMTTRN>\n"
    "<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261102120000<TRNAMT>999.00<FITID>C1"
    "<NAME>Acme Corp<MEMO>Payment for {invoice_number}</STMTTRN>\n"
    "</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1>\n"
    "</OFX>\n"
)

OFX_XML_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<?OFX OFXHEADER="200" VERSION="220" SECURITY="NONE" OLDFILEUID="NONE" NEWFILEUID="NONE"?>
<OFX>
<BANKMSGSRSV1><STMTTRNRS><STMTRS><CURDEF>{currency}</CURDEF>
<BANKTRANLIST>
{transactions}
</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1>
</OFX>
"""


def _ofx_xml(*transactions: str, currency: str = "INR") -> str:
    return OFX_XML_TEMPLATE.replace("{currency}", currency).replace(
        "{transactions}", "\n".join(transactions)
    )


def _ofx_txn(
    *,
    amount: str = "999.00",
    posted: str = "20261103",
    name: str | None = "Acme Corp",
    memo: str | None = None,
    fitid: str = "C1",
) -> str:
    parts = [
        "<STMTTRN>",
        "<TRNTYPE>CREDIT</TRNTYPE>",
        f"<DTPOSTED>{posted}</DTPOSTED>",
        f"<TRNAMT>{amount}</TRNAMT>",
        f"<FITID>{fitid}</FITID>",
    ]
    if name is not None:
        parts.append(f"<NAME>{name}</NAME>")
    if memo is not None:
        parts.append(f"<MEMO>{memo}</MEMO>")
    parts.append("</STMTTRN>")
    return "".join(parts)


# --------------------------------------------------------------------------- #
# CAMT.053
# --------------------------------------------------------------------------- #


def test_camt053_matches_booked_credit_and_skips_debits_and_pending(
    client: TestClient,
) -> None:
    invoice = _invoice(client)
    content = _camt(
        # Debit (outflow) and pending credit (not booked yet) are skipped.
        _camt_entry(amount="250.00", indicator="DBIT", remittance="Bank charges"),
        _camt_entry(amount="999.00", status="PDNG", remittance=invoice["number"]),
        _camt_entry(
            amount="999.00",
            remittance=f"Bank transfer for {invoice['number']}",
        ),
        _camt_entry(amount="500.00", remittance="Unrelated credit"),
    )
    response = _import(client, content, "november.xml")
    assert response.status_code == 201, response.text
    detail = response.json()
    assert detail["row_count"] == 2
    assert detail["status_counts"] == {"matched": 1, "unmatched": 1}
    assert detail["recorded_payments_minor"] == 999_00

    matched, unmatched = detail["rows"]
    assert matched["status"] == "matched"
    assert matched["invoice_id"] == invoice["id"]
    assert matched["payment_id"] is not None
    assert matched["amount_minor"] == 999_00
    assert matched["currency"] == "INR"
    assert matched["occurred_on"] == "2026-11-01"
    assert matched["description"] == f"Bank transfer for {invoice['number']}"
    assert matched["line_number"] == 1
    assert unmatched["status"] == "unmatched"
    assert unmatched["amount_minor"] == 500_00
    assert unmatched["line_number"] == 2

    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "paid"
    payments = client.get(
        "/api/v1/payments", params={"invoice_id": invoice["id"]}
    ).json()
    assert payments[0]["gateway"] == "manual"
    assert payments[0]["amount_minor"] == 999_00
    assert "november.xml line 1" in payments[0]["note"]


def test_camt053_falls_back_to_value_date_and_end_to_end_reference(
    client: TestClient,
) -> None:
    invoice = _invoice(client)
    content = _camt(
        _camt_entry(
            booking=None,
            value="2026-11-02T10:15:00+05:30",
            end_to_end=invoice["number"],
            remittance=None,
            status="BOOK",
            status_plain=True,
        )
    )
    response = _import(client, content, "fallback.xml")
    assert response.status_code == 201, response.text
    row = response.json()["rows"][0]
    assert row["status"] == "matched"
    assert row["occurred_on"] == "2026-11-02"
    # No remittance text: the end-to-end id is used as the description so the
    # invoice reference still matches.
    assert row["description"] == invoice["number"]
    assert row["payment_id"] is not None


def test_camt053_rejects_unsupported_xml_bad_amounts_and_empty_statements(
    client: TestClient,
) -> None:
    _login(client, STAFF)
    cases: list[tuple[str, str]] = [
        (
            '<?xml version="1.0"?><Document xmlns="urn:example:other"><Foo/></Document>',
            "camt.053",
        ),
        (
            '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            f'<Document xmlns="{CAMT_NS}"><BkToCstmrStmt><Stmt/></BkToCstmrStmt></Document>',
            "DTD",
        ),
        (
            f'<Document xmlns="{CAMT_NS}"><BkToCstmrStmt><Stmt>',
            "could not be parsed",
        ),
        (
            _camt(_camt_entry(amount="999.005", remittance="INV-000001")),
            "more decimal places",
        ),
        (
            _camt(_camt_entry(amount="250.00", indicator="DBIT")),
            "no booked credit entries",
        ),
        (
            _camt(_camt_entry(ccy="RUPEE", remittance="INV-000001")),
            "ISO 4217",
        ),
        (
            _camt(_camt_entry(amount="0.00", remittance="INV-000001")),
            "must be positive",
        ),
        (
            _camt(
                _camt_entry(
                    status="INFO", amount="999.00", remittance="INV-000001"
                )
            ),
            "no booked credit entries",
        ),
        (
            f'<Document xmlns="{CAMT_NS}"><BkToCstmrStmt><Stmt/></BkToCstmrStmt></Document>',
            "no entries",
        ),
        (
            _camt(_camt_entry(indicator="BOTH", remittance="INV-000001")),
            "CRDT or DBIT",
        ),
        (
            _camt(
                _camt_entry(
                    booking="01-11-2026",
                    remittance="INV-000001",
                )
            ),
            "ISO date",
        ),
    ]
    for content, expected in cases:
        response = _post(client, content)
        assert response.status_code == 400, (expected, response.text)
        error = response.json()["error"]
        assert error["code"] == "validation_error"
        assert expected in error["message"], (expected, error["message"])
    assert client.get(STATEMENTS).json() == []


# --------------------------------------------------------------------------- #
# OFX
# --------------------------------------------------------------------------- #


def test_ofx_sgml_matches_credit_by_reference_and_skips_debit(
    client: TestClient,
) -> None:
    invoice = _invoice(client)
    content = OFX_SGML_TEMPLATE.format(invoice_number=invoice["number"])
    response = _import(client, content, "november.ofx")
    assert response.status_code == 201, response.text
    detail = response.json()
    assert detail["row_count"] == 1
    assert detail["status_counts"] == {"matched": 1}
    assert detail["recorded_payments_minor"] == 999_00
    row = detail["rows"][0]
    assert row["status"] == "matched"
    assert row["invoice_id"] == invoice["id"]
    assert row["payment_id"] is not None
    assert row["occurred_on"] == "2026-11-02"
    assert row["description"] == f"Acme Corp - Payment for {invoice['number']}"
    assert row["line_number"] == 1
    after = client.get(f"/api/v1/invoices/{invoice['id']}").json()
    assert after["status"] == "paid"


def test_ofx_xml_matches_unique_amount_without_invoice_reference(
    client: TestClient,
) -> None:
    invoice = _invoice(client)
    content = _ofx_xml(_ofx_txn(amount="999.00", posted="20261103"))
    response = _import(client, content, "november.xml")
    assert response.status_code == 201, response.text
    detail = response.json()
    assert detail["row_count"] == 1
    assert detail["status_counts"] == {"matched": 1}
    row = detail["rows"][0]
    assert row["status"] == "matched"
    assert row["occurred_on"] == "2026-11-03"
    assert row["description"] == "Acme Corp"
    assert row["note"] == (
        f"Recorded manual payment for invoice {invoice['number']} "
        "(matched by unique amount)."
    )


def test_ofx_rejects_missing_currency_bad_rows_and_no_credits(
    client: TestClient,
) -> None:
    _login(client, STAFF)
    cases: list[tuple[str, str]] = [
        (_ofx_xml(_ofx_txn(), currency=""), "ISO 4217"),
        (_ofx_xml(_ofx_txn(), currency="RUPEE"), "ISO 4217"),
        (_ofx_xml(_ofx_txn(amount="not-a-number")), "not a decimal"),
        (_ofx_xml(_ofx_txn(amount="999.005")), "more decimal places"),
        (_ofx_xml(_ofx_txn(posted="03/11/2026")), "YYYYMMDD"),
        (_ofx_xml(_ofx_txn(posted="20261399")), "not a valid date"),
        (_ofx_xml(_ofx_txn(amount="-999.00")), "no credit transactions"),
        (_ofx_xml(_ofx_txn(amount="0.00")), "no credit transactions"),
        ("OFXHEADER:100\n<NOTOFX></NOTOFX>", "root element"),
        (
            "OFXHEADER:100\n<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS>"
            "<CURDEF>INR</CURDEF></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>",
            "no transactions",
        ),
        (_ofx_xml(_ofx_txn()).replace("</STMTTRN>", "</WRONG>"), "unmatched"),
    ]
    for content, expected in cases:
        response = _post(client, content, "bad.ofx")
        assert response.status_code == 400, (expected, response.text)
        error = response.json()["error"]
        assert error["code"] == "validation_error"
        assert expected in error["message"], (expected, error["message"])
    assert client.get(STATEMENTS).json() == []


# --------------------------------------------------------------------------- #
# Idempotency and exact minor units
# --------------------------------------------------------------------------- #


def test_reimporting_the_same_xml_statement_is_blocked_by_content_hash(
    client: TestClient,
) -> None:
    invoice = _invoice(client)
    content = _camt(
        _camt_entry(remittance=f"Payment {invoice['number']}")
    )
    _login(client, STAFF)
    first = _post(client, content, "same.xml")
    assert first.status_code == 201, first.text
    second = _post(client, content, "renamed.xml")
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "conflict"
    assert len(client.get(STATEMENTS).json()) == 1


def test_format_detection_and_currency_minor_units_are_exact() -> None:
    assert detect_statement_format("date,description,amount_minor,currency\n") == "csv"
    camt_doc = f"\ufeff  <?xml version='1.0'?><Document xmlns='{CAMT_NS}'/>"
    assert detect_statement_format(camt_doc) == "camt053"
    assert detect_statement_format("OFXHEADER:100\n<OFX></OFX>") == "ofx"
    ofx_xml = '<?xml version="1.0"?>\n<?OFX OFXHEADER="200"?><OFX/>'
    assert detect_statement_format(ofx_xml) == "ofx"
    assert detect_statement_format("<OFX></OFX>") == "ofx"

    # Zero-decimal JPY: "1000" is 1000 minor units, not 100000.
    jpy = parse_camt053(_camt(_camt_entry(amount="1000", ccy="JPY")))
    assert jpy == [
        (1, date(2026, 11, 1), "Bank statement credit 1", 1000, "JPY")
    ]
    # Three-decimal KWD: 1.234 dinars is 1234 fils.
    kwd = parse_camt053(_camt(_camt_entry(amount="1.234", ccy="KWD")))
    assert kwd[0][3] == 1234
    # A fractional minor unit is rejected, never rounded.
    with pytest.raises(ValidationError):
        parse_camt053(_camt(_camt_entry(amount="1000.5", ccy="JPY")))
    # OFX honours the same currency exponent via CURDEF.
    ofx = parse_ofx(
        _ofx_xml(_ofx_txn(amount="1234"), currency="JPY")
    )
    assert ofx[0][3] == 1234
    assert ofx[0][4] == "JPY"
