from fastapi.testclient import TestClient

from backend.app import app


def test_ticket18_route_is_typed_and_backend_owned() -> None:
    schema = app.openapi()
    operation = schema["paths"]["/api/research/candidate-selection"]["post"]
    assert operation["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("/CandidateSelectionBody")
    payload = TestClient(app).post("/api/research/candidate-selection", json={"search_space": {"grid.levels": [8]}, "trial_budget": 1}).json()
    assert payload["schema"] == "candidate-selection-artifact/v1"
    assert payload["development_only"] is False
    assert payload["holdout_exposed"] is True
    assert payload["data_window_contract"]["status"] == "UNVERIFIED"
    assert "trials" in payload and "identity" in payload
