from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from importlib import import_module

import pytest

from gridlab.research.walk_forward import _fold_windows, walk_forward_evidence
from gridlab.core.models import Candle


pytestmark = pytest.mark.research_integrity

walk_forward_module = import_module("gridlab.research.walk_forward")


def _monthly_candles(months: int = 60) -> list[Candle]:
    values = []
    for index in range(months):
        year = 2021 + index // 12
        month = index % 12 + 1
        at = datetime(year, month, 1, tzinfo=timezone.utc)
        price = 100.0 + (index % 4)
        values.append(Candle(at, price, price + 1, price - 1, price, 10.0, "T"))
    return values


def test_ticket16_windows_are_fixed_calendar_boundaries() -> None:
    windows = _fold_windows(_monthly_candles())
    assert len(windows) == 8
    assert all((w["training_end_exclusive"] - w["training_start"]).days >= 720 for w in windows)
    assert all(w["test_end_exclusive"] > w["test_start"] for w in windows)
    assert windows[1]["test_start"] == windows[0]["test_start"].replace(month=4)


def test_ticket16_rejects_missing_calendar_months() -> None:
    candles = _monthly_candles()
    del candles[11]
    with pytest.raises(ValueError, match="missing calendar months"):
        _fold_windows(candles)


def test_ticket16_separates_primary_and_expanding_paths() -> None:
    spec = {
        "symbol": "T",
        "initial_cash": 250.0,
        "grid": {"levels": 8, "lower": 85.0, "upper": 115.0, "direction": "neutral"},
        "sizing": {"mode": "fixed_quote", "value": 50.0},
        "data": {"kind": "dataframe", "records": [
            {"timestamp": c.timestamp.isoformat(), "open": c.open, "high": c.high,
             "low": c.low, "close": c.close, "volume": c.volume}
            for c in _monthly_candles()
        ]},
    }
    evidence = walk_forward_evidence(spec, {"grid.levels": [8]})
    assert evidence["identity"]["artifact_id"].startswith("sha256:")
    assert evidence["identity"]["report_id"].startswith("sha256:")
    assert evidence["execution_policy"]["fill_mode"] == "conservative"
    assert evidence["selection"]["expanding_influences_primary"] is False
    assert evidence["validation_policy"]["random_cross_validation"] == "DISALLOWED"
    assert len(evidence["folds"]) == len(evidence["expanding_sensitivity"]) == 8
    for fold in evidence["folds"]:
        assert fold["reset_proof"]["cross_fold_state_carried"] is False
        assert fold["cycle_accounting"]["open_or_unfinalized_excluded"] is True
        assert fold["allocation_denominator"]["value"] == 250
        final_equity = Decimal(str(fold["results"]["final_equity"]))
        flow_adjusted_return = Decimal(str(fold["results"]["flow_adjusted_return"]))
        assert flow_adjusted_return == (final_equity - Decimal("250")) / Decimal("250")


def test_ticket16_requires_common_allocation_denominator() -> None:
    spec = {
        "symbol": "T",
        "initial_cash": 10_000.0,
        "grid": {"levels": 8, "lower": 85.0, "upper": 115.0, "direction": "neutral"},
        "sizing": {"mode": "fixed_quote", "value": 50.0},
        "data": {"kind": "dataframe", "records": [
            {"timestamp": c.timestamp.isoformat(), "open": c.open, "high": c.high,
             "low": c.low, "close": c.close, "volume": c.volume}
            for c in _monthly_candles()
        ]},
    }
    with pytest.raises(ValueError, match=r"requires initial_cash to equal 250\.0 USDT; received 10000\.0"):
        walk_forward_evidence(spec, {"grid.levels": [8]})


def test_ticket16_rejects_optimistic_fill_mode_before_loading_research_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        walk_forward_module,
        "_build_data",
        lambda _spec: pytest.fail("contradictory fill mode must be rejected before data access"),
    )
    with pytest.raises(ValueError, match="conservative"):
        walk_forward_evidence(
            {"initial_cash": 250.0, "fill": {"mode": "optimistic"}},
            {"grid.levels": [8]},
        )


def test_ticket16_reset_folds_do_not_compound_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = {
        "symbol": "T",
        "initial_cash": 250.0,
        "grid": {"levels": 8, "lower": 85.0, "upper": 115.0, "direction": "neutral"},
        "sizing": {"mode": "fixed_quote", "value": 50.0},
        "data": {"kind": "dataframe", "records": [
            {"timestamp": c.timestamp.isoformat(), "open": c.open, "high": c.high,
             "low": c.low, "close": c.close, "volume": c.volume}
            for c in _monthly_candles()
        ]},
    }

    monkeypatch.setattr(walk_forward_module, "grid_search", lambda *args, **kwargs: [{"params": {}}])
    monkeypatch.setattr(
        walk_forward_module,
        "run_backtest",
        lambda *args, **kwargs: {
            "metrics": {"max_drawdown": 0.0},
            "final_equity": 750.0,
            "trades": [],
        },
    )

    evidence = walk_forward_evidence(spec, {"grid.levels": [8]})

    assert evidence["summary"]["rolling_primary"]["linked_return"] == Decimal("16")
    assert evidence["summary"]["expanding_sensitivity"]["linked_return"] == Decimal("16")
    assert evidence["summary"]["rolling_primary"]["linked_annualized_return"] == Decimal("8")
