"""Ticket 47 — Studio's typed durable backtest route runs the real adaptive
engine path, not just a fixed grid with an ``adaptive`` label.

These tests hit the same ``/api/studio/backtests`` route the Strategy Lab UI
uses and assert on backend-owned adaptive evidence (epochs, recenter events,
provenance, candidate-eligibility) rather than shape-only fields.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import app
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from gridlab.api.facade import run_backtest


FIXED_SPEC = {
    "symbol": "TESTUSDT",
    "market_type": "spot",
    "initial_cash": 10_000.0,
    "grid": {
        "levels": 8,
        "lower": 90.0,
        "upper": 110.0,
        "spacing": "geometric",
        "direction": "neutral",
    },
    "sizing": {"mode": "fixed_quote", "value": 50.0},
    "data": {
        "kind": "synthetic",
        "n": 400,
        "start_price": 100.0,
        "seed": 7,
        "sigma": 0.01,
        "regime": "trend",
    },
}

ADAPTIVE_SPEC = {
    "symbol": "TESTUSDT",
    "market_type": "spot",
    "initial_cash": 10_000.0,
    "grid": {
        "levels": 8,
        "direction": "neutral",
        "adaptive": True,
        "range_policy": "rolling",
        "lookback": 30,
        "atr_period": 10,
        "recenter_drift_frac": 0.05,
    },
    "sizing": {"mode": "fixed_quote", "value": 50.0},
    "data": {
        "kind": "synthetic",
        "n": 400,
        "start_price": 100.0,
        "seed": 7,
        "sigma": 0.01,
        "regime": "trend",
    },
}


@contextmanager
def _client(database: Path) -> Iterator[TestClient]:
    def override_store() -> Iterator[SqliteStudioRunStore]:
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def test_adaptive_backtest_reports_backend_owned_evidence(tmp_path: Path) -> None:
    with _client(tmp_path / "studio.sqlite3") as client:
        response = client.post(
            "/api/studio/backtests",
            json={"spec": ADAPTIVE_SPEC, "options": {"include_trades": False}},
        )
        assert response.status_code == 201, response.text
        result = response.json()["result"]

        evidence = result["adaptive_evidence"]
        assert evidence is not None
        assert evidence["adaptive"] is True
        assert evidence["range_policy"] == "rolling"
        assert len(evidence["epochs"]) >= 1
        assert evidence["epochs"][0]["reason"] == "initial"
        assert evidence["provenance"]["computed"] is True
        assert evidence["candidate_eligible"] is False
        assert "not " not in evidence["message"] or "recenter" in evidence["message"]


def test_fixed_backtest_reports_no_adaptive_evidence(tmp_path: Path) -> None:
    direct = run_backtest(FIXED_SPEC, include_trades=False)
    with _client(tmp_path / "studio.sqlite3") as client:
        response = client.post(
            "/api/studio/backtests",
            json={"spec": FIXED_SPEC, "options": {"include_trades": False}},
        )
        assert response.status_code == 201, response.text
        result = response.json()["result"]
        assert result["adaptive_evidence"] is None
        assert result["execution_assumptions"] == direct["execution_assumptions"]
        assert result["metrics"] == direct["metrics"]


def test_no_recenter_adaptive_result_is_honestly_distinguishable(tmp_path: Path) -> None:
    """A wide drift tolerance on ranging data should genuinely never recenter,
    and the evidence must say so rather than implying dynamic behavior."""
    spec = {
        **ADAPTIVE_SPEC,
        "grid": {**ADAPTIVE_SPEC["grid"], "recenter_drift_frac": 5.0},
        "data": {**ADAPTIVE_SPEC["data"], "regime": "range", "sigma": 0.002},
    }
    with _client(tmp_path / "studio.sqlite3") as client:
        response = client.post(
            "/api/studio/backtests",
            json={"spec": spec, "options": {"include_trades": False}},
        )
        assert response.status_code == 201, response.text
        evidence = response.json()["result"]["adaptive_evidence"]
        assert evidence["recenter_count"] == 0
        assert "no recenter trigger occurred" in evidence["message"]
        # Distinguishable from "missing evidence": epochs/initial_epoch exist.
        assert evidence["initial_epoch"] is not None


def test_recentering_adaptive_result_reports_epoch_transitions(tmp_path: Path) -> None:
    spec = {
        **ADAPTIVE_SPEC,
        "data": {**ADAPTIVE_SPEC["data"], "regime": "trend", "sigma": 0.02},
        "grid": {**ADAPTIVE_SPEC["grid"], "recenter_drift_frac": 0.03},
    }
    with _client(tmp_path / "studio.sqlite3") as client:
        response = client.post(
            "/api/studio/backtests",
            json={"spec": spec, "options": {"include_trades": False}},
        )
        assert response.status_code == 201, response.text
        evidence = response.json()["result"]["adaptive_evidence"]
        assert evidence["recenter_count"] >= 1
        first_recenter = evidence["recenter_events"][0]
        assert first_recenter["previous_lower"] is not None
        # Not every recenter necessarily has resting orders to cancel (they
        # may have all filled already), but the field must always be present
        # and correctly typed as evidence, not omitted.
        assert isinstance(first_recenter["cancelled_order_tags"], list)


def test_invalid_adaptive_configuration_is_rejected_backend_side(tmp_path: Path) -> None:
    bad_spec = {
        **ADAPTIVE_SPEC,
        "grid": {**ADAPTIVE_SPEC["grid"], "atr_period": 200, "lookback": 30},
    }
    with _client(tmp_path / "studio.sqlite3") as client:
        response = client.post(
            "/api/studio/backtests",
            json={"spec": bad_spec, "options": {"include_trades": False}},
        )
        assert response.status_code == 422, response.text


def test_adaptive_range_policy_field_is_selectable() -> None:
    from backend.schemas import GridSpec

    rolling = GridSpec(adaptive=True, range_policy="rolling", lookback=30, atr_period=10)
    assert rolling.range_policy == "rolling"
    atr = GridSpec(adaptive=True, range_policy="atr", lookback=30, atr_period=10)
    assert atr.range_policy == "atr"


def test_adaptive_atr_period_must_be_less_than_lookback() -> None:
    import pytest
    from pydantic import ValidationError

    from backend.schemas import GridSpec

    with pytest.raises(ValidationError):
        GridSpec(adaptive=True, atr_period=50, lookback=30)
