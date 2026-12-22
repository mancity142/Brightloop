"""Sprint 4: Stripe Elements publishable-key config endpoint.

The customer portal needs to know whether it can render Stripe Elements.
``GET /api/v1/payment-methods/config`` is the only place a publishable key
is exposed, and only to signed-in users and only when both halves of the
Stripe gateway configuration are present. Nothing here talks to Stripe.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    CUSTOMER,
    STAFF,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

CONFIG = "/api/v1/payment-methods/config"


@pytest.fixture()
def stripe_env(monkeypatch: pytest.MonkeyPatch):
    def _set(**values: str) -> None:
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()

    yield _set
    get_settings.cache_clear()


def test_config_defaults_to_token_attach_when_stripe_is_unconfigured(
    client: TestClient,
) -> None:
    _login(client, CUSTOMER)
    response = client.get(CONFIG)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "stripe_elements_enabled": False,
        "stripe_publishable_key": None,
        "token_attach_enabled": True,
    }


def test_config_exposes_publishable_key_only_when_both_stripe_keys_are_set(
    client: TestClient, stripe_env
) -> None:
    _login(client, STAFF)

    # Publishable key alone cannot charge a saved method: keep the fallback.
    stripe_env(STRIPE_PUBLISHABLE_KEY="pk_test_elements_demo")
    partial = client.get(CONFIG)
    assert partial.status_code == 200
    assert partial.json() == {
        "stripe_elements_enabled": False,
        "stripe_publishable_key": None,
        "token_attach_enabled": True,
    }

    # Secret key alone gives the browser nothing to initialize Stripe.js.
    stripe_env(STRIPE_PUBLISHABLE_KEY="", STRIPE_SECRET_KEY="sk_test_elements_demo")
    secret_only = client.get(CONFIG)
    assert secret_only.json()["stripe_elements_enabled"] is False
    assert secret_only.json()["stripe_publishable_key"] is None

    stripe_env(
        STRIPE_PUBLISHABLE_KEY="pk_test_elements_demo",
        STRIPE_SECRET_KEY="sk_test_elements_demo",
    )
    enabled = client.get(CONFIG)
    assert enabled.status_code == 200
    assert enabled.json() == {
        "stripe_elements_enabled": True,
        "stripe_publishable_key": "pk_test_elements_demo",
        "token_attach_enabled": True,
    }
    # The response is only the publishable half of the pair.
    assert "sk_test" not in enabled.text


def test_config_requires_a_signed_in_user(client: TestClient, stripe_env) -> None:
    stripe_env(
        STRIPE_PUBLISHABLE_KEY="pk_test_elements_demo",
        STRIPE_SECRET_KEY="sk_test_elements_demo",
    )
    assert client.get(CONFIG).status_code == 401


def test_non_publishable_key_fails_closed_at_startup(stripe_env) -> None:
    with pytest.raises(RuntimeError, match="STRIPE_PUBLISHABLE_KEY"):
        stripe_env(
            STRIPE_PUBLISHABLE_KEY="sk_test_mistakenly_public",
            STRIPE_SECRET_KEY="sk_test_elements_demo",
        )
        get_settings()
    with pytest.raises(RuntimeError, match="STRIPE_PUBLISHABLE_KEY"):
        stripe_env(STRIPE_PUBLISHABLE_KEY="not-a-key", STRIPE_SECRET_KEY="")
        get_settings()

    # ``Settings`` itself parses any string; the guard is the fail-closed
    # startup check in get_settings.
    assert (
        Settings(stripe_publishable_key="pk_live_example").stripe_publishable_key
        == "pk_live_example"
    )
