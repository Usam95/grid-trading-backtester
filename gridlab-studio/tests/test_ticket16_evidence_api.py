from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app import app


def test_ticket16_evidence_route_is_typed_and_separate_from_legacy_walk_forward() -> None:
    schema = app.openapi()
    assert "/api/research/walk-forward-evidence" in schema["paths"]
    operation = schema["paths"]["/api/research/walk-forward-evidence"]["post"]
    request_schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert request_schema["$ref"].endswith("/WalkForwardEvidenceBody")
    assert "/api/research/walk-forward" in schema["paths"]


def test_ticket16_evidence_rejects_allocation_other_than_the_common_denominator() -> None:
    """The artifact claims a common 250 USDT denominator, so the route must enforce it.

    Without this the fold return is computed as (final_equity - initial_cash) / 250, which
    silently scales every reported return by initial_cash / 250.
    """
    client = TestClient(app)
    response = client.post(
        "/api/research/walk-forward-evidence",
        json={
            "base": {"symbol": "T", "initial_cash": 10_000.0},
            "space": {"grid.levels": [8]},
        },
    )
    assert response.status_code == 400
    assert "250" in response.json()["detail"]
