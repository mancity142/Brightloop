"""Registers every ORM model module so Alembic autogenerate sees all tables."""

from app.models.user import PasswordResetToken, User, UserRole  # noqa: F401
