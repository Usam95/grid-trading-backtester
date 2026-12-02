from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from importlib import import_module

import pytest

from gridlab.research.walk_forward import _fold_windows, walk_forward_evidence
from gridlab.core.models import Candle


pytestmark = pytest.mark.research_integrity

walk_forward_module = import_module("gridlab.research.walk_forward")
development_holdout_module = import_module("gridlab.research.development_holdout")


def _monthly_candles(
    months: int = 60,
    *,
    start: datetime = datetime(2021, 1, 1, tzinfo=timezone.utc),
) -> list[Candle]:
    values = []
    for index in range(months):
        month_index = start.year * 12 + start.month - 1 + index
        year = month_index // 12
        month = month_index % 12 + 1
        at = datetime(year, month, 1, tzinfo=timezone.utc)
        price = 100.0 + (index % 4)
        values.append(Candle(at, price, price + 1, price - 1, price, 10.0, "T"))
    return values


def _walk_forward_spec(candles: list[Candle], *, levels: int = 8) -> dict:
    return {
        "symbol": "T",
        "initial_cash": 250.0,
        "grid": {"levels": levels, "lower": 85.0, "upper": 115.0, "direction": "neutral"},
        "sizing": {"mode": "fixed_quote", "value": 50.0},
        "data": {
            "kind": "dataframe",
            "start": candles[0].timestamp.isoformat(),
            "records": [
                {
                    "timestamp": candle.timestamp.isoformat(),
                    "open": candle.open,
                    "high": candle.high,
                    "low": candle.low,
                    "close": candle.close,
                    "volume": candle.volume,
                }
                for candle in candles
            ],
        },
    }


def _deterministic_candidate_backtest(spec: dict, *, include_trades: bool = True, **_kwargs) -> dict:
    records = spec["data"]["records"]
    levels = spec.get("grid", {}).get("levels", 8)
    mean_close = sum(float(record["close"]) for record in records) / len(records)
    preferred = 12 if mean_close < 102.0 else 8
    score = 1.0 if levels == preferred else 0.0
    return {
        "metrics": {"deflated_sharpe": score, "max_drawdown": -0.01},
        "final_equity": Decimal("250") + Decimal(str(levels)) + Decimal(str(mean_close)) / Decimal("100"),
        "trades": [],
    }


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
    assert evidence["methodology"]["independent_oos_evidence"]["eligible"] is False
    assert evidence["methodology"]["frozen_candidate_exposure"]["direct_interval_overlap_count"] is None
    assert evidence["methodology"]["frozen_candidate_exposure"]["unverified_fold_count"] == 8
    assert evidence["frozen_candidate_sensitivity"][0]["training"]["start"] is None
    assert evidence["frozen_candidate_sensitivity"][0]["data_identities"]["training"]["dataset_identity"] is None
    for fold in evidence["folds"]:
        assert fold["reset_proof"]["cross_fold_state_carried"] is False
        assert fold["cycle_accounting"]["open_or_unfinalized_excluded"] is True
        assert fold["allocation_denominator"]["value"] == 250
        final_equity = Decimal(str(fold["results"]["final_equity"]))
        flow_adjusted_return = Decimal(str(fold["results"]["flow_adjusted_return"]))
        assert flow_adjusted_return == (final_equity - Decimal("250")) / Decimal("250")


def test_ticket113_fold_local_selection_is_past_only_and_methodology_paths_are_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(
        60, start=datetime(2021, 7, 1, tzinfo=timezone.utc)
    )
    spec = _walk_forward_spec(candles)
    candidates = [{"grid.levels": 8}, {"grid.levels": 12}]
    context = {
        "candidate_configuration_identity": "candidate-config:fixed-8",
        "candidate_pool_result_independent": True,
        "development_search": {
            "family_identity": "search-family:2025-06",
            "request_identity": "search-request:2025-06",
            "dataset_identity": "search-dataset:2025-06",
            "range_identity": "search-range:2025-06",
            "range_start": "2025-06-01T00:00:00Z",
            "range_end_exclusive": "2025-07-01T00:00:00Z",
        },
    }
    monkeypatch.setattr(walk_forward_module, "run_backtest", _deterministic_candidate_backtest)

    evidence = walk_forward_evidence(
        spec,
        {"grid.levels": [8, 12]},
        candidate_configurations=candidates,
        methodology_context=context,
    )

    assert {
        candidate["grid.levels"]
        for candidate in evidence["methodology"]["parameter_space"]["candidate_configurations"]
    } == {8, 12}
    assert evidence["methodology"]["development_search"]["dataset_identity"] == "search-dataset:2025-06"
    assert evidence["methodology"]["independent_oos_evidence"]["eligible"] is True
    assert evidence["folds"][0]["selected_params"] == {"grid.levels": 12}
    assert evidence["folds"][0]["selection"]["classification"] == "genuine_fold_local_parameter_selection"
    assert evidence["frozen_candidate_sensitivity"][0]["selection"]["classification"] == (
        "frozen_configuration_historical_evaluation"
    )
    assert evidence["methodology"]["candidate_configuration"]["configuration"]["grid"]["levels"] == 8
    assert (
        evidence["folds"][0]["results"]["final_equity"]
        != evidence["frozen_candidate_sensitivity"][0]["results"]["final_equity"]
    )

    # Search is June 2025. It overlaps fold 8 directly and exposes all earlier
    # folds retrospectively even where their test intervals do not overlap.
    fold7_exposure = evidence["frozen_candidate_sensitivity"][6]["selection"]["selection_exposure"]
    fold8_exposure = evidence["frozen_candidate_sensitivity"][7]["selection"]["selection_exposure"]
    assert fold7_exposure["direct_interval_overlap"] is False
    assert fold7_exposure["retrospective_selection_exposure"] is True
    assert fold8_exposure["direct_interval_overlap"] is True
    assert fold8_exposure["retrospective_selection_exposure"] is True
    fold8_frozen = evidence["frozen_candidate_sensitivity"][7]
    assert fold8_frozen["training"]["start"] == "2025-06-01T00:00:00+00:00"
    assert fold8_frozen["training"]["end_exclusive"] == "2025-07-01T00:00:00+00:00"
    assert fold8_frozen["data_identities"]["training"]["dataset_identity"] is None
    assert evidence["methodology"]["frozen_candidate_exposure"]["direct_interval_overlap_count"] == 1
    assert evidence["methodology"]["frozen_candidate_exposure"]["retrospective_selection_exposure_count"] == 8

    rolling_identity = evidence["methodology"]["path_identities"]["rolling_primary"]
    expanding_identity = evidence["methodology"]["path_identities"]["expanding_sensitivity"]
    assert rolling_identity != expanding_identity
    for index, (rolling, expanding) in enumerate(
        zip(evidence["folds"], evidence["expanding_sensitivity"], strict=True)
    ):
        test_start = datetime.fromisoformat(rolling["test"]["start"])
        rolling_end = datetime.fromisoformat(rolling["training"]["end_exclusive"])
        expanding_end = datetime.fromisoformat(expanding["training"]["end_exclusive"])
        assert rolling_end <= test_start
        assert expanding_end <= test_start
        assert expanding["training"]["start"] == "2021-07-01T00:00:00+00:00"
        assert expanding["training"]["months"] == 24 + index * 3
        assert rolling["selection"]["training_data_identity"] == rolling["data_identities"]["training"]["dataset_identity"]
        assert expanding["selection"]["training_data_identity"] == expanding["data_identities"]["training"]["dataset_identity"]
        assert rolling["selection"]["test_data_identity"] == rolling["data_identities"]["test"]["dataset_identity"]
    assert evidence["methodology"]["locked_promotion_holdout"]["values_read"] is False
    assert evidence["methodology"]["locked_promotion_holdout"]["values_exposed"] is False


def test_ticket113_later_test_data_mutation_cannot_change_earlier_fold_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    original_spec = _walk_forward_spec(candles)
    changed = list(candles)
    changed[45:] = [
        Candle(c.timestamp, 5_000.0, 5_001.0, 4_999.0, 5_000.0, 10.0, c.index)
        for c in changed[45:]
    ]
    changed_spec = _walk_forward_spec(changed)
    monkeypatch.setattr(walk_forward_module, "run_backtest", _deterministic_candidate_backtest)
    kwargs = {
        "candidate_configurations": [{"grid.levels": 8}, {"grid.levels": 12}],
        "methodology_context": {"candidate_pool_result_independent": True},
    }

    original = walk_forward_evidence(original_spec, {"grid.levels": [8, 12]}, **kwargs)
    mutated = walk_forward_evidence(changed_spec, {"grid.levels": [8, 12]}, **kwargs)

    assert [fold["selected_params"] for fold in original["folds"][:7]] == [
        fold["selected_params"] for fold in mutated["folds"][:7]
    ]
    assert original["folds"][0]["selection"]["training_data_identity"] == (
        mutated["folds"][0]["selection"]["training_data_identity"]
    )
    assert original["folds"][7]["data_identities"]["test"]["dataset_identity"] != (
        mutated["folds"][7]["data_identities"]["test"]["dataset_identity"]
    )
    assert original["folds"][7]["results"]["final_equity"] != (
        mutated["folds"][7]["results"]["final_equity"]
    )


def test_ticket113_raw_holdout_ohlc_is_not_read_for_fold_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    spec = _walk_forward_spec(candles)
    actual_build_data = walk_forward_module._build_data
    build_lengths: list[int] = []
    holdout_start = datetime(2025, 7, 1, tzinfo=timezone.utc)

    def checked_build_data(value):
        records = value.data["records"]
        build_lengths.append(len(records))
        assert all(datetime.fromisoformat(record["timestamp"]) < holdout_start for record in records)
        return actual_build_data(value)

    actual_record_value = development_holdout_module._record_value

    def checked_record_value(record, name):
        timestamp = development_holdout_module._record_timestamp(record)
        if timestamp >= holdout_start:
            pytest.fail("locked holdout OHLC value was read")
        return actual_record_value(record, name)

    monkeypatch.setattr(walk_forward_module, "_build_data", checked_build_data)
    monkeypatch.setattr(development_holdout_module, "_record_value", checked_record_value)
    monkeypatch.setattr(walk_forward_module, "run_backtest", _deterministic_candidate_backtest)

    evidence = walk_forward_evidence(
        spec,
        {"grid.levels": [8, 12]},
        candidate_configurations=[{"grid.levels": 8}, {"grid.levels": 12}],
        methodology_context={"candidate_pool_result_independent": True},
    )

    assert build_lengths == [48]
    assert evidence["data_window_contract"]["locked_holdout"]["start"] == "2025-07-01T00:00:00+00:00"
    assert evidence["methodology"]["locked_promotion_holdout"]["status"] == "NOT_EVALUATED"
    assert evidence["methodology"]["locked_promotion_holdout"]["values_read"] is False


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
