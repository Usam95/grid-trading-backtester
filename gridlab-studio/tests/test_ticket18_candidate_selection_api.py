import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
import backend.app as app_module
from backend.app import app
from gridlab.research.holdout_package import HoldoutFreeze
from backend.schemas import CandidateSelectionBody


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


@pytest.mark.parametrize(
    "qualification_track",
    ["symbol_specific", "cross_symbol_generalization"],
)
def test_ticket135_candidate_selection_route_forwards_qualification_identity(
    qualification_track: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    route = next(
        route
        for route in app.routes
        if getattr(route, "path", None) == "/api/research/candidate-selection"
        and "POST" in getattr(route, "methods", set())
    )
    seen: dict[str, object] = {}

    def run_candidate_selection(
        _base: object, _search_space: object, **kwargs: object
    ) -> dict[str, object]:
        seen.update(kwargs)
        return {
            "schema": "candidate-selection-artifact/v1",
            "qualification_track": kwargs["qualification_track"],
            "qualification_policy_id": kwargs["qualification_policy_id"],
        }

    monkeypatch.setattr(
        app_module.service, "run_candidate_selection", run_candidate_selection
    )

    body = CandidateSelectionBody.model_validate(
        {
            "search_space": {"grid.levels": [8]},
            "trial_budget": 1,
            "qualification_track": qualification_track,
        }
    )
    payload = route.endpoint(body)

    assert payload["schema"] == "candidate-selection-artifact/v1"
    assert payload["qualification_track"] == qualification_track
    assert payload["qualification_policy_id"] == "candidate-qualification-policy/v1"
    assert seen["qualification_track"] == qualification_track
    assert seen["qualification_policy_id"] == "candidate-qualification-policy/v1"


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
