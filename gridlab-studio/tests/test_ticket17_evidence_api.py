from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app import app


def test_ticket17_evidence_route_exposes_stable_audit_dimensions() -> None:
    client = TestClient(app)
    response = client.post("/api/research/panel-robustness-evidence", json={"base": {"symbol": "BTCEUR"}})

    assert response.status_code == 200
    payload = response.json()
    assert payload["schema"] == "panel-regime-adverse-evidence/v1"
    assert payload["identity"]["artifact_id"] == payload["identity"]["report_id"]
    assert payload["studio_seam"]["stable_dimensions"] == ["symbol", "regime_cell", "adaptation_state", "stress"]

