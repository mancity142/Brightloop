"""Phase 76: sandbox gateways are dev/test only and production config fails closed.

``mock``/``chaos`` fabricate a successful capture. Shipping either to a
production checkout would make a fake payment look real, so the gateway
registry refuses them there and ``APP_ENV=production`` refuses to boot unless
the default is a real, fully configured gateway.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core import config
from app.core.errors import ValidationError
from app.services import gateways

REAL_JWT = "a-real-production-jwt-secret-0123456789abcdef"
REAL_WEBHOOK = "a-real-production-webhook-secret-0123456789abcdef"


def test_sandbox_gateways_are_refused_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        gateways, "get_settings", lambda: SimpleNamespace(app_env="production")
    )
    for name in ("mock", "chaos"):
        with pytest.raises(ValidationError, match="only outside production"):
            gateways.get_gateway(name)
    # Real adapters are not blocked by the sandbox guard (they are resolved
    # from the registry, which exists in every environment).
    assert gateways.get_gateway("razorpay").name == "razorpay"


def test_sandbox_gateways_work_outside_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        gateways, "get_settings", lambda: SimpleNamespace(app_env="test")
    )
    assert gateways.get_gateway("mock").name == "mock"
    assert gateways.get_gateway("chaos").name == "chaos"


def test_unknown_gateway_is_still_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        gateways, "get_settings", lambda: SimpleNamespace(app_env="test")
    )
    with pytest.raises(ValidationError, match="Unknown gateway"):
        gateways.get_gateway("paypal")


def _production_env(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
    env = {
        "APP_ENV": "production",
        "JWT_SECRET": REAL_JWT,
        "PAYMENT_WEBHOOK_SECRET": REAL_WEBHOOK,
        "GATEWAY_DEFAULT": "razorpay",
        "RAZORPAY_KEY_ID": "rzp_key",
        "RAZORPAY_KEY_SECRET": "rzp_secret",
        "RAZORPAY_WEBHOOK_SECRET": "rzp_wh",
        "STRIPE_SECRET_KEY": "",
        "STRIPE_WEBHOOK_SECRET": "",
    }
    env.update(overrides)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    config.get_settings.cache_clear()


def test_production_rejects_a_sandbox_default_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _production_env(monkeypatch, GATEWAY_DEFAULT="mock")
    try:
        with pytest.raises(RuntimeError, match="GATEWAY_DEFAULT"):
            config.get_settings()
    finally:
        config.get_settings.cache_clear()


def test_production_requires_razorpay_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _production_env(monkeypatch, RAZORPAY_KEY_SECRET="")
    try:
        with pytest.raises(RuntimeError, match="RAZORPAY_KEY_ID"):
            config.get_settings()
    finally:
        config.get_settings.cache_clear()


def test_production_requires_stripe_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _production_env(
        monkeypatch,
        GATEWAY_DEFAULT="stripe",
        STRIPE_SECRET_KEY="",
        STRIPE_WEBHOOK_SECRET="test-stripe-wh-secret",
    )
    try:
        with pytest.raises(RuntimeError, match="STRIPE_SECRET_KEY"):
            config.get_settings()
    finally:
        config.get_settings.cache_clear()


def test_production_accepts_a_fully_configured_real_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _production_env(monkeypatch)
    try:
        settings = config.get_settings()
        assert settings.gateway_default == "razorpay"
        assert settings.cookie_secure is True
        assert settings.debug is False
    finally:
        config.get_settings.cache_clear()
