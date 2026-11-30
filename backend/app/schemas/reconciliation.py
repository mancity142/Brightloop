"""Pydantic v2 schemas for bank-statement reconciliation."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.reconciliation import StatementRowStatus

# The one request body the edge treats differently. The nginx exact-match
# location for this route allows 4 MB (infra/nginx-edge/default.conf) because
# a 2,000,000-character CSV can grow when JSON-escaped; the frontend checks
# the same 2 MB bound before reading the file (frontend/src/lib/upload.ts).
MAX_STATEMENT_CHARS = 2_000_000


class StatementImportRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=MAX_STATEMENT_CHARS)


class StatementRowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    statement_id: uuid.UUID
    line_number: int
    occurred_on: date
    description: str
    amount_minor: int
    currency: str
    status: StatementRowStatus
    invoice_id: uuid.UUID | None
    payment_id: uuid.UUID | None
    note: str | None


class StatementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    filename: str
    row_count: int
    created_at: datetime


class StatementDetailOut(StatementOut):
    rows: list[StatementRowOut]
    status_counts: dict[str, int]
    recorded_payments_minor: int
