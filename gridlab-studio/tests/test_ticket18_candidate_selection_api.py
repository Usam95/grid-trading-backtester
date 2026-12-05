import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from backend.app import app
from gridlab.research.holdout_package import HoldoutFreeze


def _monthly_records() -> list[dict[str, object]]:
    records = []
    for index in range(60):
        month = 2021 * 12 + 6 + index
        stamp = datetime(month // 12, month % 12 + 1, 1, tzinfo=timezone.utc)
        close = 100.0 + (index % 5)
        records.append(
            {
                "timestamp": stamp.isoformat(),
                "open": close,
                "high": close + 1.0,
                "low": close - 1.0,
                "close": close,
                "volume": 100.0,
            }
        )
    return records


def test_ticket18_route_is_typed_and_backend_owned() -> None:
    schema = app.openapi()
    operation = schema["paths"]["/api/research/candidate-selection"]["post"]
    assert operation["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("/CandidateSelectionBody")
    payload = TestClient(app).post("/api/research/candidate-selection", json={"search_space": {"grid.levels": [8]}, "trial_budget": 1}).json()
    assert payload["schema"] == "candidate-selection-artifact/v1"
    assert payload["qualification_track"] == "symbol_specific"
    assert payload["qualification_policy_id"] == "candidate-qualification-policy/v1"
    assert payload["development_only"] is False
    assert payload["holdout_exposed"] is True
    assert payload["data_window_contract"]["status"] == "UNVERIFIED"
    assert "trials" in payload and "identity" in payload


def test_ticket102_candidate_route_uses_identity_bound_selector() -> None:
    """Legacy fixture artifacts cannot make either real route trial eligible."""
    request = {
        "base": {
            "symbol": "TESTUSDT",
            "initial_cash": 250.0,
            "grid": {"levels": 8, "lower": 80.0, "upper": 120.0},
            "sizing": {"mode": "fixed_quote", "value": 20.0},
            "data": {
                "kind": "dataframe",
                "interval": "1mo",
                "records": _monthly_records(),
            },
        },
        "search_space": {"grid.levels": [8, 24]},
        "trial_budget": 2,
        "ticket16_artifact": {"summary": {"gates": {"legacy": {"passed": True}}}},
        "ticket17_artifact": {
            "gates": {"legacy": {"passed": True}},
            "provenance": {
                "computed": True,
                "kind": "COMPUTED",
                "computed_sections": ["panel.symbol_results", "gates"],
                "unverified_sections": [],
            },
        },
    }

    async def post_candidate_selection() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://studio.test"
        ) as client:
            return await client.post("/api/research/candidate-selection", json=request)

    response = asyncio.run(post_candidate_selection())

    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["trials"]) == 2
    assert all(
        item["outcome"] == "GATE_FAILED" for item in payload["trials"]
    ), [(item["outcome"], item.get("failure_reasons")) for item in payload["trials"]]
    assert all(
        "ticket16_execution_identity" in item["failure_reasons"]
        and "ticket17_execution_identity" in item["failure_reasons"]
        for item in payload["trials"]
    )
    identities = {
        item["execution_configuration_identity"] for item in payload["trials"]
    }
    assert len(identities) == 2


def test_ticket103_unverified_candidate_handoff_cannot_create_a_holdout_freeze():
    payload = TestClient(app).post(
        "/api/research/candidate-selection",
        json={"search_space": {"grid.levels": [8]}, "trial_budget": 1},
    ).json()

    assert payload["data_window_contract"]["status"] == "UNVERIFIED"
    assert payload["ticket20_handoff_eligible"] is False
    with pytest.raises(ValueError):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact={},
            ticket17_artifact={},
            candidate_selection_artifact=payload,
            execution_identities={},
        )
