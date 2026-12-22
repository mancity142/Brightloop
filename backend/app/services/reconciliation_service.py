"""Bank-statement reconciliation (Phase 15, DECISIONS-029; Sprint 4 formats).

A staff member uploads a bank statement - the documented CSV, ISO 20022
camt.053 XML, or OFX (SGML 1.x or XML 2.x); the format is detected from the
content, not the filename (parsers live in ``statement_parsers.py``). Every
booked credit row is matched against open invoices by deterministic rules
and, when matched, recorded as a manual payment through
:class:`PaymentService` - the same audited path as a hand-entered transfer,
never a simulated amount. Debits and pending entries are skipped by the
camt.053/OFX parsers because they cannot be incoming payments.

Matching rules, in order (deterministic, no invention):
1. The description references exactly one invoice number (``INV-######``)
   and the row amount equals that invoice's remaining due -> **matched**
   (a manual payment is recorded with a statement note).
2. The description references an invoice but the amount (or currency)
   disagrees, or the invoice is not open -> **amount_mismatch** /
   **unmatched**; nothing is recorded.
3. No reference: the amount matches the remaining due of exactly one open
   invoice -> **matched** with an explanatory note.
4. No reference and several open invoices fit -> **ambiguous**.
5. Otherwise -> **unmatched**.

Re-importing the exact same file is rejected on the SHA-256 content hash:
bookkeeping stays idempotent, no double payments.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import uuid
from datetime import UTC, date, datetime, time

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import PaymentMethodKind
from app.models.reconciliation import (
    BankStatement,
    BankStatementRow,
    StatementRowStatus,
)
from app.models.user import User, UserRole
from app.services.payment_service import PaymentService
from app.services.statement_parsers import (
    detect_statement_format,
    parse_camt053,
    parse_ofx,
)

logger = structlog.get_logger(__name__)

INVOICE_REFERENCE = re.compile(r"\bINV-\d{6}\b")
STATEMENT_COLUMNS = ("date", "description", "amount_minor", "currency")


class ReconciliationService:
    def __init__(self, session: Session) -> None:
        self._session = session

    # -- Import ------------------------------------------------------------------

    def import_statement(
        self, *, actor: User, filename: str, content: str
    ) -> tuple[BankStatement, list[BankStatementRow]]:
        """Parse, match and store a bank statement CSV (one transaction).

        Returns the statement and its rows; the rows are returned from
        memory (the request session does not autoflush, so re-querying
        would see nothing until commit).
        """
        if actor.role == UserRole.customer:
            raise PermissionDeniedError(
                "Customers cannot import bank statements."
            )
        rows = self._parse_rows(content)
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if self._session.scalar(
            select(BankStatement).where(BankStatement.content_hash == content_hash)
        ):
            raise ConflictError(
                "This statement has already been imported; re-importing is "
                "blocked to prevent double payments."
            )

        statement = BankStatement(
            filename=filename[:255] or "statement.csv",
            content_hash=content_hash,
            row_count=len(rows),
            imported_by_id=actor.id,
        )
        self._session.add(statement)
        self._session.flush()

        payment_service = PaymentService(self._session)
        matched = 0
        all_rows: list[BankStatementRow] = []
        for line_number, occurred_on, description, amount_minor, currency in rows:
            row = self._match_row(
                actor=actor,
                statement=statement,
                line_number=line_number,
                occurred_on=occurred_on,
                description=description,
                amount_minor=amount_minor,
                currency=currency,
                payment_service=payment_service,
            )
            if row.status == StatementRowStatus.matched:
                matched += 1
            self._session.add(row)
            all_rows.append(row)
        # The request session does not autoflush; flush here so the returned
        # rows have ids/PKs assigned and the endpoint can serialize them.
        self._session.flush()
        logger.info(
            "statement_imported",
            statement_id=str(statement.id),
            rows=len(rows),
            matched=matched,
        )
        return statement, all_rows

    def _parse_rows(
        self, content: str
    ) -> list[tuple[int, date, str, int, str]]:
        """Detect the format from the content and parse to reconciliation rows."""
        statement_format = detect_statement_format(content)
        if statement_format == "camt053":
            return parse_camt053(content)
        if statement_format == "ofx":
            return parse_ofx(content)
        return self._parse_csv(content)

    def _parse_csv(
        self, content: str
    ) -> list[tuple[int, date, str, int, str]]:
        """Parse the documented CSV format; malformed input is a hard error.

        Returns ``(csv_line_number, occurred_on, description, amount_minor,
        currency)`` tuples; the line number is kept for audit notes.
        """
        reader = csv.DictReader(io.StringIO(content))
        if reader.fieldnames is None:
            raise ValidationError(
                "The statement CSV must have a header row with columns: "
                "date, description, amount_minor, currency."
            )
        missing = [c for c in STATEMENT_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValidationError(
                "The statement CSV is missing required column(s): "
                f"{', '.join(missing)}.",
                details={"missing": missing},
            )
        rows: list[tuple[int, date, str, int, str]] = []
        for line_number, record in enumerate(reader, start=2):  # header is line 1
            raw = {k: (v or "").strip() for k, v in record.items() if k}
            if not any(raw.values()):
                continue  # tolerate trailing blank lines
            try:
                occurred_on = date.fromisoformat(raw["date"])
            except ValueError as exc:
                raise ValidationError(
                    f"Line {line_number}: 'date' must be an ISO date "
                    f"(YYYY-MM-DD), got {raw['date']!r}."
                ) from exc
            try:
                amount_minor = int(raw["amount_minor"])
            except ValueError as exc:
                raise ValidationError(
                    f"Line {line_number}: 'amount_minor' must be an integer "
                    f"of minor units, got {raw['amount_minor']!r}."
                ) from exc
            if amount_minor <= 0:
                raise ValidationError(
                    f"Line {line_number}: 'amount_minor' must be positive."
                )
            description = raw["description"]
            currency = raw["currency"].upper()
            if len(currency) != 3 or not currency.isalpha():
                raise ValidationError(
                    f"Line {line_number}: 'currency' must be a 3-letter "
                    f"ISO 4217 code, got {raw['currency']!r}."
                )
            if not description:
                raise ValidationError(
                    f"Line {line_number}: 'description' must not be empty."
                )
            rows.append((line_number, occurred_on, description, amount_minor, currency))
        if not rows:
            raise ValidationError("The statement contains no rows.")
        return rows

    def _match_row(
        self,
        *,
        actor: User,
        statement: BankStatement,
        line_number: int,
        occurred_on: date,
        description: str,
        amount_minor: int,
        currency: str,
        payment_service: PaymentService,
    ) -> BankStatementRow:
        """Apply the deterministic matching rules to one statement row."""
        row = BankStatementRow(
            statement_id=statement.id,
            line_number=line_number,
            occurred_on=occurred_on,
            description=description[:500],
            amount_minor=amount_minor,
            currency=currency,
            status=StatementRowStatus.unmatched,
        )

        references = INVOICE_REFERENCE.findall(description)
        if references:
            invoice = self._session.scalar(
                select(Invoice).where(Invoice.number == references[0])
            )
            if invoice is None:
                row.note = f"Referenced invoice {references[0]} does not exist."
                return row
            row.invoice_id = invoice.id
            if invoice.status != InvoiceStatus.open:
                row.note = f"Invoice {invoice.number} is {invoice.status.value}, not open."
                return row
            if invoice.currency != currency:
                row.note = (
                    f"Invoice {invoice.number} is in {invoice.currency}, "
                    f"statement row is {currency}."
                )
                return row
            remaining = invoice.total_minor - invoice.amount_paid_minor
            if amount_minor != remaining:
                row.status = StatementRowStatus.amount_mismatch
                row.note = (
                    f"Amount {amount_minor} does not equal the remaining due "
                    f"{remaining} of invoice {invoice.number}."
                )
                return row
            self._record_match(
                actor=actor,
                row=row,
                invoice=invoice,
                amount_minor=amount_minor,
                line_number=line_number,
                statement=statement,
                payment_service=payment_service,
            )
            return row

        # No explicit reference: match by unique remaining amount.
        candidates = list(
            self._session.scalars(
                select(Invoice)
                .where(
                    Invoice.status == InvoiceStatus.open,
                    Invoice.currency == currency,
                    Invoice.total_minor - Invoice.amount_paid_minor == amount_minor,
                )
                .order_by(Invoice.issued_at.asc())
            )
        )
        if len(candidates) == 1:
            invoice = candidates[0]
            row.invoice_id = invoice.id
            self._record_match(
                actor=actor,
                row=row,
                invoice=invoice,
                amount_minor=amount_minor,
                line_number=line_number,
                statement=statement,
                payment_service=payment_service,
                note_suffix="matched by unique amount",
            )
            return row
        if len(candidates) > 1:
            row.status = StatementRowStatus.ambiguous
            row.note = (
                f"{len(candidates)} open invoices have a remaining due of "
                f"{amount_minor} {currency}; the row needs an invoice "
                "reference."
            )
            return row
        row.note = "No open invoice has this remaining amount."
        return row

    def _record_match(
        self,
        *,
        actor: User,
        row: BankStatementRow,
        invoice: Invoice,
        amount_minor: int,
        line_number: int,
        statement: BankStatement,
        payment_service: PaymentService,
        note_suffix: str = "matched by reference",
    ) -> None:
        payment = payment_service.record_manual(
            invoice.id,
            actor=actor,
            amount_minor=amount_minor,
            note=(
                f"Bank statement {statement.filename} line {line_number} "
                f"({note_suffix})"
            ),
            payment_method=PaymentMethodKind.bank_transfer,
            payment_date=datetime.combine(
                row.occurred_on, time.min, tzinfo=UTC
            ),
        )
        row.status = StatementRowStatus.matched
        row.invoice_id = invoice.id
        row.payment_id = payment.id
        row.note = (
            f"Recorded manual payment for invoice {invoice.number} "
            f"({note_suffix})."
        )

    # -- Read --------------------------------------------------------------------

    def list_statements(self) -> list[BankStatement]:
        return list(
            self._session.scalars(
                select(BankStatement).order_by(BankStatement.created_at.desc())
            )
        )

    def get_statement(
        self, statement_id: uuid.UUID
    ) -> tuple[BankStatement, list[BankStatementRow]]:
        statement = self._session.get(BankStatement, statement_id)
        if statement is None:
            raise NotFoundError("Statement not found.")
        rows = list(
            self._session.scalars(
                select(BankStatementRow)
                .where(BankStatementRow.statement_id == statement_id)
                .order_by(BankStatementRow.line_number.asc())
            )
        )
        return statement, rows

    def statement_summary(
        self, statement: BankStatement, rows: list[BankStatementRow]
    ) -> dict[str, object]:
        counts: dict[str, int] = {}
        for row in rows:
            counts[row.status.value] = counts.get(row.status.value, 0) + 1
        payments_total = sum(
            row.amount_minor for row in rows if row.payment_id is not None
        )
        return {
            "status_counts": counts,
            "recorded_payments_minor": payments_total,
        }
