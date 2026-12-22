"""Bank statement formats beyond the original CSV (Sprint 4).

Reconciliation used to accept only the documented CSV (``date, description,
amount_minor, currency``). Real bank exports are ISO 20022 camt.053 XML or
OFX, so this module reads those into the same row tuple the CSV parser
produces: ``(line_number, occurred_on, description, amount_minor, currency)``.
Matching, duplicate-file protection and payment recording stay in
:class:`app.services.reconciliation_service.ReconciliationService` - these
parsers only translate.

Rules shared by both formats:

- Only **booked credit** entries become rows. A bank statement also lists
  debits (fees, transfers out) and may list pending entries; those can never
  pay an invoice and are skipped, not turned into negative or fake rows.
- Amounts are decimal text in the statement and converted exactly to integer
  minor units using the currency's ISO 4217 exponent (default 2). An amount
  with more decimal places than the currency allows is rejected rather than
  rounded: reconciliation must never invent or drop a minor unit.
- A statement with no eligible credit entries is a validation error, not an
  empty import.
- XML input rejects DTD/entity declarations before parsing (no external
  entity expansion), and only the standard library parser is used.

CAMT.053 notes: namespaces differ by version (``camt.053.001.02`` through
``.08``), so elements are matched by local name. An entry's description is
built from remittance information (``Ustrd``) plus ``AddtlNtryInf``; when
those are absent the end-to-end id / transaction id / reference is used so an
invoice reference still has a chance to match.

OFX notes: both the older SGML form (``OFXHEADER:100``) and the XML form
(OFX 2.x) are read by a tolerant tag tokenizer, because SGML OFX leaves are
not closed. ``CURDEF`` supplies the currency; ``TRNAMT``'s sign decides
credit vs debit; the date is the first eight digits of ``DTPOSTED`` (falling
back to ``DTUSER``); the description joins ``NAME`` and ``MEMO``.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

from app.core.errors import ValidationError

StatementFormat = Literal["csv", "camt053", "ofx"]
StatementRow = tuple[int, date, str, int, str]

_CAMT_NS_MARKER = "camt.053"

# ISO 4217 exponents that differ from the common 2-decimal default. Only
# currencies with 0 or 3 minor-unit digits need listing.
_CURRENCY_EXPONENTS: dict[str, int] = {
    "BIF": 0,
    "CLP": 0,
    "DJF": 0,
    "GNF": 0,
    "ISK": 0,
    "JPY": 0,
    "KMF": 0,
    "KRW": 0,
    "PYG": 0,
    "RWF": 0,
    "UGX": 0,
    "UYI": 0,
    "VND": 0,
    "VUV": 0,
    "XAF": 0,
    "XOF": 0,
    "XPF": 0,
    "BHD": 3,
    "IQD": 3,
    "JOD": 3,
    "KWD": 3,
    "LYD": 3,
    "OMR": 3,
    "TND": 3,
}

_OFX_TAG = re.compile(r"<\s*(/?)\s*([A-Za-z0-9_.]+)[^>]*>")


# --------------------------------------------------------------------------- #
# Format detection
# --------------------------------------------------------------------------- #


def detect_statement_format(content: str) -> StatementFormat:
    """Classify a statement by its leading bytes, not its filename.

    CSV is the fallback, so every file that was accepted before is still
    parsed as CSV. OFX 1.x starts with ``OFXHEADER:``; OFX 2.x is XML with an
    ``<?OFX ...?>`` header or an ``<OFX>`` root; anything else starting with
    ``<`` is treated as XML and validated as camt.053 by the parser.
    """
    stripped = content.lstrip("\ufeff \t\r\n")
    if not stripped:
        return "csv"
    head = stripped[:4096].upper()
    if (
        head.startswith("OFXHEADER:")
        or re.match(r"<\?OFX\b", head)
        or re.match(r"<OFX[ >]", head)
        or "<OFX" in head
    ):
        return "ofx"
    if stripped.startswith("<"):
        return "camt053"
    return "csv"


# --------------------------------------------------------------------------- #
# Shared amount / currency handling
# --------------------------------------------------------------------------- #


def _normalise_currency(raw: str | None, *, where: str) -> str:
    currency = (raw or "").strip().upper()
    if len(currency) != 3 or not currency.isalpha():
        raise ValidationError(
            f"{where}: currency must be a 3-letter ISO 4217 code, got {raw!r}."
        )
    return currency


def _to_minor(amount_text: str | None, currency: str, *, where: str) -> int:
    """Exact decimal -> integer minor units for ``currency``; no rounding."""
    if amount_text is None or not amount_text.strip():
        raise ValidationError(f"{where}: amount is missing.")
    try:
        value = Decimal(amount_text.strip())
    except InvalidOperation as exc:
        raise ValidationError(
            f"{where}: amount {amount_text!r} is not a decimal number."
        ) from exc
    if not value.is_finite():
        raise ValidationError(f"{where}: amount {amount_text!r} is not finite.")
    exponent = _CURRENCY_EXPONENTS.get(currency, 2)
    scaled = value.scaleb(exponent)
    if scaled != scaled.to_integral_value():
        raise ValidationError(
            f"{where}: amount {amount_text!r} has more decimal places than "
            f"{currency} allows."
        )
    return int(scaled)


# --------------------------------------------------------------------------- #
# ISO 20022 camt.053 (XML)
# --------------------------------------------------------------------------- #


def _local(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _child(node: ET.Element, name: str) -> ET.Element | None:
    for child in node:
        if _local(child.tag) == name:
            return child
    return None


def _text(node: ET.Element | None) -> str | None:
    if node is None:
        return None
    collapsed = " ".join((node.text or "").split())
    return collapsed or None


def _camt_entry_date(entry: ET.Element, where: str) -> date:
    for container_name in ("BookgDt", "ValDt"):
        container = _child(entry, container_name)
        if container is None:
            continue
        raw = _text(_child(container, "Dt")) or _text(_child(container, "DtTm"))
        if raw is None:
            continue
        if not re.match(r"^\d{4}-\d{2}-\d{2}(?:$|T)", raw):
            raise ValidationError(
                f"{where}: {container_name} must be an ISO date or datetime, got {raw!r}."
            )
        try:
            return date.fromisoformat(raw[:10])
        except ValueError as exc:
            raise ValidationError(
                f"{where}: {container_name} is not a valid date: {raw!r}."
            ) from exc
    raise ValidationError(f"{where}: BookgDt/ValDt is missing.")


def _camt_description(entry: ET.Element, ordinal: int) -> str:
    parts: list[str] = []
    for element in entry.iter():
        if element is entry or _local(element.tag) != "Ustrd":
            continue
        text = _text(element)
        if text:
            parts.append(text)
    addtl = _text(_child(entry, "AddtlNtryInf"))
    if addtl:
        parts.append(addtl)
    if not parts:
        fallback_names = ("EndToEndId", "TxId", "Ref", "NtryRef", "AcctSvcrRef")
        for element in entry.iter():
            if element is entry or _local(element.tag) not in fallback_names:
                continue
            text = _text(element)
            if text:
                parts.append(text)
                break
    deduped = list(dict.fromkeys(parts))
    return " - ".join(deduped) if deduped else f"Bank statement credit {ordinal}"


def parse_camt053(content: str) -> list[StatementRow]:
    """Parse an ISO 20022 camt.053 bank statement into reconciliation rows."""
    stripped = content.lstrip("\ufeff \t\r\n")
    upper = stripped.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ValidationError(
            "DTD and entity declarations are not accepted in XML statements."
        )
    try:
        root = ET.fromstring(stripped)
    except ET.ParseError as exc:
        raise ValidationError(f"The XML statement could not be parsed: {exc}.") from exc
    if _local(root.tag) != "Document" or _CAMT_NS_MARKER not in str(root.tag):
        raise ValidationError(
            "Unsupported XML statement: expected an ISO 20022 camt.053 bank "
            "statement (Document in the camt.053 namespace)."
        )

    entries = [element for element in root.iter() if _local(element.tag) == "Ntry"]
    if not entries:
        raise ValidationError("The statement contains no entries.")

    rows: list[StatementRow] = []
    for index, entry in enumerate(entries, start=1):
        where = f"Entry {index}"
        indicator = (_text(_child(entry, "CdtDbtInd")) or "").upper()
        if not indicator:
            raise ValidationError(f"{where}: CdtDbtInd is missing.")
        if indicator not in ("CRDT", "DBIT"):
            raise ValidationError(
                f"{where}: CdtDbtInd must be CRDT or DBIT, got {indicator!r}."
            )
        # Only booked credits can pay an invoice: debits are outflows and
        # pending/informational entries are not money yet.
        if indicator != "CRDT":
            continue
        status_element = _child(entry, "Sts")
        if status_element is not None:
            code = (
                _text(_child(status_element, "Cd")) or _text(status_element) or ""
            ).upper()
            if code and code != "BOOK":
                continue

        amount_element = _child(entry, "Amt")
        if amount_element is None:
            raise ValidationError(f"{where}: Amt is missing.")
        currency = _normalise_currency(amount_element.get("Ccy"), where=where)
        amount_minor = _to_minor(amount_element.text, currency, where=where)
        if amount_minor <= 0:
            raise ValidationError(f"{where}: credit amount must be positive.")
        occurred_on = _camt_entry_date(entry, where)
        description = _camt_description(entry, index)
        rows.append(
            (len(rows) + 1, occurred_on, description, amount_minor, currency)
        )

    if not rows:
        raise ValidationError("The statement contains no booked credit entries.")
    return rows


# --------------------------------------------------------------------------- #
# OFX (SGML 1.x and XML 2.x)
# --------------------------------------------------------------------------- #


@dataclass
class _OfxNode:
    name: str
    text: str = ""
    children: list[_OfxNode] = field(default_factory=list)

    def iter_descendants(self) -> Iterator[_OfxNode]:
        for child in self.children:
            yield child
            yield from child.iter_descendants()

    def find_all(self, name: str) -> list[_OfxNode]:
        return [node for node in self.iter_descendants() if node.name == name]

    def first(self, name: str) -> _OfxNode | None:
        for node in self.iter_descendants():
            if node.name == name:
                return node
        return None

    def child(self, name: str) -> _OfxNode | None:
        for node in self.children:
            if node.name == name:
                return node
        return None

    def child_text(self, name: str) -> str | None:
        node = self.child(name)
        if node is None:
            return None
        return " ".join(node.text.split()) or None


def _parse_ofx_tree(content: str) -> _OfxNode:
    """Build a tree from SGML or XML OFX using a tolerant tag tokenizer.

    In SGML OFX only aggregate tags are closed; leaf values run until the next
    ``<``. A tag that appears anywhere as a closing tag is therefore treated
    as a container, and every other start tag is a leaf value.
    """
    start = content.upper().find("<OFX")
    if start < 0:
        raise ValidationError("OFX statement has no <OFX> root element.")
    body = content[start:]
    tokens = list(_OFX_TAG.finditer(body))
    if not tokens or tokens[0].group(1) == "/" or tokens[0].group(2).upper() != "OFX":
        raise ValidationError("OFX statement must start with an <OFX> root element.")
    closing_names = {match.group(2).upper() for match in tokens if match.group(1) == "/"}

    root: _OfxNode | None = None
    stack: list[_OfxNode] = []
    for index, match in enumerate(tokens):
        name = match.group(2).upper()
        if match.group(1) == "/":
            while stack and stack[-1].name != name:
                stack.pop()
            if not stack:
                raise ValidationError(f"OFX statement has an unmatched </{name}> tag.")
            stack.pop()
            continue
        next_start = tokens[index + 1].start() if index + 1 < len(tokens) else len(body)
        text = body[match.end() : next_start].strip()
        node = _OfxNode(name=name, text=text)
        if stack:
            stack[-1].children.append(node)
        elif root is None:
            root = node
        else:
            raise ValidationError("OFX statement has more than one root element.")
        if name in closing_names:
            stack.append(node)
    if root is None:
        raise ValidationError("OFX statement has no <OFX> root element.")
    return root


def parse_ofx(content: str) -> list[StatementRow]:
    """Parse an OFX bank/credit-card statement into reconciliation rows."""
    root = _parse_ofx_tree(content)
    curdef = root.first("CURDEF")
    currency = _normalise_currency(
        " ".join((curdef.text if curdef else "").split()) or None,
        where="OFX statement",
    )
    transactions = root.find_all("STMTTRN")
    if not transactions:
        raise ValidationError("The OFX statement contains no transactions.")

    rows: list[StatementRow] = []
    for index, transaction in enumerate(transactions, start=1):
        where = f"Transaction {index}"
        amount_minor = _to_minor(
            transaction.child_text("TRNAMT"), currency, where=where
        )
        if amount_minor <= 0:
            continue  # debits/outflows are not payments received
        posted = transaction.child_text("DTPOSTED") or transaction.child_text("DTUSER")
        if posted is None:
            raise ValidationError(f"{where}: DTPOSTED is missing.")
        parts = re.match(r"^(\d{4})(\d{2})(\d{2})", posted)
        if parts is None:
            raise ValidationError(
                f"{where}: DTPOSTED must start with YYYYMMDD, got {posted!r}."
            )
        try:
            occurred_on = date(
                int(parts.group(1)), int(parts.group(2)), int(parts.group(3))
            )
        except ValueError as exc:
            raise ValidationError(
                f"{where}: DTPOSTED is not a valid date: {posted!r}."
            ) from exc
        description_parts: list[str] = []
        for tag in ("NAME", "MEMO"):
            text = transaction.child_text(tag)
            if text and text not in description_parts:
                description_parts.append(text)
        if not description_parts:
            fitid = transaction.child_text("FITID")
            description_parts.append(
                f"OFX transaction {fitid}" if fitid else f"OFX transaction {index}"
            )
        rows.append(
            (
                len(rows) + 1,
                occurred_on,
                " - ".join(description_parts),
                amount_minor,
                currency,
            )
        )

    if not rows:
        raise ValidationError("The statement contains no credit transactions.")
    return rows
