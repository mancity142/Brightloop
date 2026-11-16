"""Error-format guarantees: every failure is JSON-serializable 4xx/5xx.

Regression for a real bug found in Stage D Phase 26: a request body that
failed parsing (missing Content-Type, malformed JSON) made
``RequestValidationError.errors()`` embed the raw ``bytes`` body, and the
validation handler's ``json.dumps`` raised - turning a client mistake into
a 500.
"""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_unparsed_body_returns_422_not_500(client: TestClient) -> None:
    # No Content-Type header: FastAPI does not parse the body as JSON, so the
    # validation error embeds the raw bytes.
    resp = client.post(
        "/api/v1/auth/login", content=b'{"email":"a@example.com"}'
    )
    assert resp.status_code == 422
    error = resp.json()["error"]
    assert error["code"] == "validation_error"
    # The offending bytes body is shown as a lossless repr, not swallowed.
    offending = error["details"]["errors"][0]["input"]
    assert offending == 'b\'{"email":"a@example.com"}\''


def test_malformed_json_with_content_type_returns_422(
    client: TestClient,
) -> None:
    resp = client.post(
        "/api/v1/auth/login",
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"
