"""Database access for discounts."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.discounts import Discount


class DiscountRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create(self, **fields: object) -> Discount:
        discount = Discount(**fields)
        self._session.add(discount)
        self._session.flush()
        return discount

    def get(self, discount_id: uuid.UUID) -> Discount | None:
        return self._session.get(Discount, discount_id)

    def get_by_code(self, code: str) -> Discount | None:
        return self._session.scalar(
            select(Discount).where(Discount.code == code.strip().upper())
        )

    def list(self) -> list[Discount]:
        return list(self._session.scalars(select(Discount).order_by(Discount.created_at)))
