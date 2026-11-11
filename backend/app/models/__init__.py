"""Registers every ORM model module so Alembic autogenerate sees all tables."""

from app.models.catalog import (  # noqa: F401
    IntervalUnit,
    Plan,
    PlanStatus,
    Price,
    Product,
    TaxRate,
)
from app.models.user import (  # noqa: F401
    PasswordResetToken,
    User,
    UserRole,
)
