from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app import app

_START = datetime(2016, 1, 1, tzinfo=timezone.utc)


def _candles(bars: int = 280) -> list[dict[str, object]]:
    """A gapped weekly series long enough to be classified but not panel-verified."""
    records: list[dict[str, object]] = []
    price = 100.0
    for index in range(bars):
        previous = price
        amplitude = 0.02 + 0.01 * math.sin(index / 31.0)
        price *= 1.0 + amplitude * math.sin(index / 4.3)
        open_price = previous * (1.0 + 0.006 * math.sin(index * 1.7))
        records.append(
            {
                "timestamp": (_START + timedelta(days=index * 7)).isoformat(),
                "open": open_price,
                "high": max(open_price, price) * (1.0 + amplitude),
                "low": min(open_price, price) * (1.0 - amplitude),
                "close": price,
                "volume": 40.0,
            }
        )
    return records


def _base() -> dict[str, object]:
    return {
        "symbol": "BTCEUR",
        "initial_cash": 250.0,
        "grid": {"levels": 10, "lower": 70.0, "upper": 150.0},
        "sizing": {"mode": "fixed_quote", "value": 20.0},
        "data": {"kind": "dataframe", "records": _candles()},
    }


def test_ticket17_evidence_route_exposes_stable_audit_dimensions() -> None:
    client = TestClient(app)
    response = client.post("/api/research/panel-robustness-evidence", json={"base": _base()})

    assert response.status_code == 200
    payload = response.json()
    assert payload["schema"] == "panel-regime-adverse-evidence/v2"
    assert payload["evidence_scope"]["final_promotion_status"] == "NOT_EVALUATED"
    assert payload["rolling_test_attribution"]["scope"] == (
        "development_rolling_primary_test_folds"
    )
    assert payload["regimes"]["coverage"]["schema"] == (
        "ticket17-regime-day-coverage/v1"
    )
    assert payload["identity"]["artifact_id"] == payload["identity"]["report_id"]
    assert payload["studio_seam"]["stable_dimensions"] == [
        "symbol",
        "regime_cell",
        "adaptation_state",
        "stress",
    ]


def test_ticket17_evidence_route_declares_its_provenance() -> None:
    """The route must never return evidence that hides how it was produced."""
    client = TestClient(app)
    payload = client.post(
        "/api/research/panel-robustness-evidence", json={"base": _base()}
    ).json()

    provenance = payload["provenance"]
    assert provenance["kind"] != "FIXTURE"
    assert provenance["execution_budget"]["measured_seconds"] > 0
    # A single-symbol request carries no panel data, so breadth cannot be
    # verified. The artifact must say so rather than presenting an unverified
    # panel as robustness evidence.
    assert provenance["computed"] is False
    assert "panel.symbol_results" in provenance["unverified_sections"]


def test_ticket17_evidence_route_fails_closed_without_declared_candles() -> None:
    """No data means no evidence: the route must refuse rather than invent one."""
    client = TestClient(app)
    response = client.post(
        "/api/research/panel-robustness-evidence", json={"base": {"symbol": "BTCEUR"}}
    )

    assert response.status_code == 400
    assert "proposed symbol" in response.json()["detail"]
