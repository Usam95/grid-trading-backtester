from __future__ import annotations

from backend.app import app


def test_ticket16_evidence_route_is_typed_and_separate_from_legacy_walk_forward() -> None:
    schema = app.openapi()
    assert "/api/research/walk-forward-evidence" in schema["paths"]
    operation = schema["paths"]["/api/research/walk-forward-evidence"]["post"]
    request_schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert request_schema["$ref"].endswith("/WalkForwardEvidenceBody")
    assert "/api/research/walk-forward" in schema["paths"]
