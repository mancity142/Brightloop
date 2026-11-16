"""Tests for the production bootstrap script `app.scripts.create_admin`."""

from __future__ import annotations

import pytest

from app.core.db import get_session_factory
from app.repositories.user_repository import UserRepository
from app.scripts.create_admin import main


def test_missing_env_refuses_to_create_admin(client, capsys) -> None:
    rc = main()
    assert rc == 2
    assert "ADMIN_EMAIL" in capsys.readouterr().err


def test_weak_password_refuses(client, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_EMAIL", "ops@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "weak")
    rc = main()
    assert rc == 2
    assert "Password must" in capsys.readouterr().err


def test_reserved_tld_email_refuses(
    client, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same email validation as the API, so the bootstrap account can log in."""
    monkeypatch.setenv("ADMIN_EMAIL", "ops@brightloop.test")
    monkeypatch.setenv("ADMIN_PASSWORD", "Str0ng!Pass")
    rc = main()
    assert rc == 2
    assert "not a valid email" in capsys.readouterr().err


def test_create_admin_then_idempotent(
    client, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADMIN_EMAIL", "bootstrap@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "Str0ng!Pass")

    rc = main()
    assert rc == 0
    factory = get_session_factory()
    session = factory()
    try:
        user = UserRepository(session).get_by_email("bootstrap@example.com")
        assert user is not None
        assert user.role.value == "admin"
    finally:
        session.close()

    # Second run reports and changes nothing (no duplicate, no error).
    rc = main()
    assert rc == 0
    assert "already exists" in capsys.readouterr().out
