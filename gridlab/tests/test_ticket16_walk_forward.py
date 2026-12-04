from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from importlib import import_module

import pytest

from gridlab.research.walk_forward import _fold_windows, walk_forward_evidence
from gridlab.research.methodology import (
    fold_selection_decision_identity,
    independent_fold_local_evidence,
    stable_identity,
)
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
    assert len(windows) == 4
    assert all(w["training_months"] == 22 for w in windows)
    assert all(w["test_end_exclusive"] > w["test_start"] for w in windows)
    assert windows[1]["test_start"].year * 12 + windows[1]["test_start"].month == (
        windows[0]["test_start"].year * 12 + windows[0]["test_start"].month + 3
    )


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
    assert len(evidence["folds"]) == len(evidence["expanding_sensitivity"]) == 4
    assert evidence["methodology"]["schema"] == "walk-forward-methodology/v2"
    assert evidence["summary"]["gates"]["rolling_primary"]["positive_quarters"]["required"] == 3
    assert evidence["summary"]["gates"]["expanding_sensitivity"]["positive_quarters"]["required"] == 3
    assert evidence["methodology"]["independent_oos_evidence"]["eligible"] is False
    assert evidence["methodology"]["frozen_candidate_exposure"]["direct_interval_overlap_count"] is None
    assert evidence["methodology"]["frozen_candidate_exposure"]["unverified_fold_count"] == 4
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
            "family_identity": "search-family:2024-03",
            "request_identity": "search-request:2024-03",
            "dataset_identity": "search-dataset:2024-03",
            "range_identity": "search-range:2024-03",
            "range_start": "2024-03-01T00:00:00Z",
            "range_end_exclusive": "2024-04-01T00:00:00Z",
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
    assert evidence["methodology"]["development_search"]["dataset_identity"] == "search-dataset:2024-03"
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

    # Search is March 2024. It overlaps fold 4 directly and exposes all earlier
    # folds retrospectively even where their test intervals do not overlap.
    fold3_exposure = evidence["frozen_candidate_sensitivity"][2]["selection"]["selection_exposure"]
    fold4_exposure = evidence["frozen_candidate_sensitivity"][3]["selection"]["selection_exposure"]
    assert fold3_exposure["direct_interval_overlap"] is False
    assert fold3_exposure["retrospective_selection_exposure"] is True
    assert fold4_exposure["direct_interval_overlap"] is True
    assert fold4_exposure["retrospective_selection_exposure"] is True
    fold4_frozen = evidence["frozen_candidate_sensitivity"][3]
    assert fold4_frozen["training"]["start"] == "2024-03-01T00:00:00+00:00"
    assert fold4_frozen["training"]["end_exclusive"] == "2024-04-01T00:00:00+00:00"
    assert fold4_frozen["data_identities"]["training"]["dataset_identity"] is None
    assert evidence["methodology"]["frozen_candidate_exposure"]["direct_interval_overlap_count"] == 1
    assert evidence["methodology"]["frozen_candidate_exposure"]["retrospective_selection_exposure_count"] == 4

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
        assert expanding["training"]["months"] == 22 + index * 3
        assert rolling["selection"]["training_data_identity"] == rolling["data_identities"]["training"]["dataset_identity"]
        assert expanding["selection"]["training_data_identity"] == expanding["data_identities"]["training"]["dataset_identity"]
        assert rolling["selection"]["test_data_identity"] == rolling["data_identities"]["test"]["dataset_identity"]
    assert evidence["methodology"]["locked_promotion_holdout"]["values_read"] is False
    assert evidence["methodology"]["locked_promotion_holdout"]["values_exposed"] is False


def test_ticket113_accepts_a_search_admitted_regime_dimension_for_fold_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(walk_forward_module, "run_backtest", _deterministic_candidate_backtest)
    spec = _walk_forward_spec(candles)
    spec["grid"]["adaptation_mode"] = "regime_aware"
    candidates = [
        {"grid.regime.gates.cooldown_bars": 0},
        {"grid.regime.gates.cooldown_bars": 2},
    ]

    evidence = walk_forward_evidence(
        spec,
        {"grid.regime.gates.cooldown_bars": [0, 2]},
        candidate_configurations=candidates,
        methodology_context={"candidate_pool_result_independent": True},
    )

    assert evidence["methodology"]["independent_oos_evidence"]["eligible"] is True
    assert evidence["methodology"]["parameter_space"]["candidate_configurations"] == candidates


def test_ticket113_invalid_search_combinations_are_recorded_without_aborting_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    executed_regime_candidates: list[tuple[int, int]] = []
    spec = _walk_forward_spec(candles)
    spec["grid"]["adaptation_mode"] = "regime_aware"

    def checked_backtest(spec: dict, **kwargs) -> dict:
        indicators = spec.get("grid", {}).get("regime", {}).get("indicators", {})
        fast = int(indicators.get("fast_ema_period", 21))
        slow = int(indicators.get("slow_ema_period", 42))
        assert fast < slow
        executed_regime_candidates.append((fast, slow))
        return _deterministic_candidate_backtest(spec, **kwargs)

    monkeypatch.setattr(walk_forward_module, "run_backtest", checked_backtest)
    evidence = walk_forward_evidence(
        spec,
        {
            "grid.regime.indicators.fast_ema_period": [10, 20],
            "grid.regime.indicators.slow_ema_period": [15, 30],
        },
        methodology_context={"candidate_pool_result_independent": True},
    )

    evaluations = evidence["folds"][0]["selection"]["candidate_evaluations"]
    invalid = [item for item in evaluations if item["status"] == "INVALID_CONFIGURATION"]
    assert len(invalid) == 1
    assert invalid[0]["parameters"] == {
        "grid.regime.indicators.fast_ema_period": 20,
        "grid.regime.indicators.slow_ema_period": 15,
    }
    assert invalid[0]["score"] is None
    assert "fast_ema_period must be less than slow_ema_period" in invalid[0][
        "failure_reasons"
    ][0]
    assert (20, 15) not in executed_regime_candidates
    assert evidence["methodology"]["independent_oos_evidence"]["eligible"] is True
    assert independent_fold_local_evidence(evidence)[0] is True

    misclassified = deepcopy(evidence)
    first_fold = misclassified["folds"][0]
    selection = first_fold["selection"]
    bad_evaluation = next(
        item
        for item in selection["candidate_evaluations"]
        if item["status"] == "INVALID_CONFIGURATION"
    )
    bad_evaluation["status"] = "COMPLETED"
    bad_evaluation["failure_reasons"] = []
    bad_evaluation["score"] = -1.0
    selection["decision_identity"] = fold_selection_decision_identity(
        training_data_identity=selection["training_data_identity"],
        parameter_space_identity=selection["parameter_space_identity"],
        selection_policy_identity=selection["selection_policy_identity"],
        candidate_evaluations=selection["candidate_evaluations"],
        selected_params=first_fold["selected_params"],
    )
    payload = {key: value for key, value in misclassified.items() if key != "identity"}
    misclassified["identity"]["artifact_id"] = stable_identity("sha256", payload)
    misclassified["identity"]["report_id"] = stable_identity(
        "sha256", {"report": payload}
    )

    eligible, reason = independent_fold_local_evidence(misclassified)

    assert eligible is False
    assert "misclassifies an invalid candidate configuration" in reason


def test_ticket113_fill_assumptions_cannot_be_fold_local_search_dimensions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(
        walk_forward_module,
        "_build_data",
        lambda _spec: pytest.fail("fixed fill assumptions must be rejected before data access"),
    )

    with pytest.raises(ValueError, match="outside the approved research search space"):
        walk_forward_evidence(
            _walk_forward_spec(candles),
            {"fill.mode": ["conservative", "optimistic"]},
        )


def test_ticket113_undefined_scores_do_not_select_an_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    spec = _walk_forward_spec(candles)
    spec["grid"]["adaptation_mode"] = "regime_aware"
    executed: list[tuple[int, int]] = []

    def undefined_score_backtest(candidate_spec: dict, **_kwargs) -> dict:
        indicators = candidate_spec.get("grid", {}).get("regime", {}).get("indicators", {})
        fast = int(indicators.get("fast_ema_period", 21))
        slow = int(indicators.get("slow_ema_period", 42))
        assert fast < slow
        executed.append((fast, slow))
        return {"metrics": {"deflated_sharpe": None}, "trades": []}

    monkeypatch.setattr(walk_forward_module, "run_backtest", undefined_score_backtest)
    evidence = walk_forward_evidence(
        spec,
        {
            "grid.regime.indicators.fast_ema_period": [10, 20],
            "grid.regime.indicators.slow_ema_period": [15, 30],
        },
        methodology_context={"candidate_pool_result_independent": True},
    )

    fold = evidence["folds"][0]
    evaluations = fold["selection"]["candidate_evaluations"]
    assert evaluations[0]["status"] == "COMPLETED"
    assert fold["selected_params"] == evaluations[0]["parameters"]
    assert all(fast < slow for fast, slow in executed)
    assert fold["selection"]["qualified_for_independent_oos"] is False
    assert evidence["methodology"]["independent_oos_evidence"]["eligible"] is False


def test_ticket113_all_invalid_configurations_fail_before_out_of_sample_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    spec = _walk_forward_spec(candles)
    spec["grid"]["adaptation_mode"] = "regime_aware"
    monkeypatch.setattr(
        walk_forward_module,
        "run_backtest",
        lambda *_args, **_kwargs: pytest.fail("invalid candidates must not be replayed"),
    )

    with pytest.raises(ValueError, match="no valid fold-local candidate configuration"):
        walk_forward_evidence(
            spec,
            {
                "grid.regime.indicators.fast_ema_period": [20, 30],
                "grid.regime.indicators.slow_ema_period": [10, 15],
            },
            methodology_context={"candidate_pool_result_independent": True},
        )


def test_ticket113_later_test_data_mutation_cannot_change_earlier_fold_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    original_spec = _walk_forward_spec(candles)
    changed = list(candles)
    changed[31:] = [
        Candle(c.timestamp, 5_000.0, 5_001.0, 4_999.0, 5_000.0, 10.0, c.index)
        for c in changed[31:]
    ]
    changed_spec = _walk_forward_spec(changed)
    monkeypatch.setattr(walk_forward_module, "run_backtest", _deterministic_candidate_backtest)
    kwargs = {
        "candidate_configurations": [{"grid.levels": 8}, {"grid.levels": 12}],
        "methodology_context": {"candidate_pool_result_independent": True},
    }

    original = walk_forward_evidence(original_spec, {"grid.levels": [8, 12]}, **kwargs)
    mutated = walk_forward_evidence(changed_spec, {"grid.levels": [8, 12]}, **kwargs)

    for path in ("folds", "expanding_sensitivity"):
        assert original[path][:3] == mutated[path][:3]
        assert original[path][3]["data_identities"]["test"]["dataset_identity"] != (
            mutated[path][3]["data_identities"]["test"]["dataset_identity"]
        )
        assert original[path][3]["results"]["final_equity"] != (
            mutated[path][3]["results"]["final_equity"]
        )


@pytest.mark.parametrize("mutation", ["range_identity", "outside_development"])
def test_ticket113_independent_gate_rejects_resealed_fold_boundary_claims(
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(walk_forward_module, "run_backtest", _deterministic_candidate_backtest)
    evidence = walk_forward_evidence(
        _walk_forward_spec(candles),
        {"grid.levels": [8, 12]},
        candidate_configurations=[{"grid.levels": 8}, {"grid.levels": 12}],
        methodology_context={"candidate_pool_result_independent": True},
    )
    if mutation == "range_identity":
        evidence["folds"][0]["data_identities"]["training"]["range_identity"] = "forged-range"
        expected_reason = "range identities do not match"
    else:
        evidence["folds"][0]["training"]["start"] = "2021-10-01T00:00:00+00:00"
        expected_reason = "versioned training/test calendar geometry"
    payload = {key: value for key, value in evidence.items() if key != "identity"}
    evidence["identity"]["artifact_id"] = stable_identity("sha256", payload)
    evidence["identity"]["report_id"] = stable_identity("sha256", {"report": payload})

    eligible, reason = independent_fold_local_evidence(evidence)

    assert eligible is False
    assert expected_reason in reason


def test_ticket113_independent_gate_rejects_a_resealed_nonadjacent_holdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(walk_forward_module, "run_backtest", _deterministic_candidate_backtest)
    evidence = walk_forward_evidence(
        _walk_forward_spec(candles),
        {"grid.levels": [8, 12]},
        candidate_configurations=[{"grid.levels": 8}, {"grid.levels": 12}],
        methodology_context={"candidate_pool_result_independent": True},
    )
    evidence["data_window_contract"]["locked_holdout"]["start"] = (
        "2024-06-01T00:00:00+00:00"
    )
    payload = {key: value for key, value in evidence.items() if key != "identity"}
    evidence["identity"]["artifact_id"] = stable_identity("sha256", payload)
    evidence["identity"]["report_id"] = stable_identity("sha256", {"report": payload})

    eligible, reason = independent_fold_local_evidence(evidence)

    assert eligible is False
    assert "locked holdout must begin at the development boundary" in reason


def test_ticket113_rejects_data_assumption_or_ceiling_paths_before_loading_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        walk_forward_module,
        "_build_data",
        lambda _spec: pytest.fail("unapproved candidate paths must be rejected before data access"),
    )
    spec = _walk_forward_spec(_monthly_candles(60))

    for path in (
        "data.records",
        "initial_cash",
        "bootstrap.base_fraction",
        "constraints.max_open_orders",
        "fees.taker",
        "fill.mode",
        "slippage.spread_frac",
    ):
        with pytest.raises(ValueError, match="outside the approved research search space"):
            walk_forward_evidence(spec, {path: ["mutation"]})


def test_ticket113_raw_holdout_ohlc_is_not_read_for_fold_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    spec = _walk_forward_spec(candles)
    spec["data"]["dataset_identity"] = "backend-source-dataset:ticket113"
    actual_build_data = walk_forward_module._build_data
    build_lengths: list[int] = []
    holdout_start = datetime(2024, 5, 1, tzinfo=timezone.utc)

    class HoldoutRowMustNotBeCopied(dict):
        def __deepcopy__(self, _memo):
            pytest.fail("locked holdout candle was copied")

    spec["data"]["records"] = [
        HoldoutRowMustNotBeCopied(record)
        if datetime.fromisoformat(record["timestamp"]) >= holdout_start
        else record
        for record in spec["data"]["records"]
    ]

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

    assert build_lengths == [34]
    assert evidence["data_window_contract"]["locked_holdout"]["start"] == "2024-05-01T00:00:00+00:00"
    assert evidence["methodology"]["locked_promotion_holdout"]["status"] == "NOT_EVALUATED"
    assert evidence["methodology"]["locked_promotion_holdout"]["values_read"] is False
    holdout = evidence["data_window_contract"]["locked_holdout"]
    assert holdout["dataset_identity"] is not None
    assert holdout["range_identity"] is not None


def test_ticket113_candidate_gate_rejects_misclassified_and_exposed_fold_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _monthly_candles(60, start=datetime(2021, 7, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(walk_forward_module, "run_backtest", _deterministic_candidate_backtest)
    evidence = walk_forward_evidence(
        _walk_forward_spec(candles),
        {"grid.levels": [8, 12]},
        candidate_configurations=[{"grid.levels": 8}, {"grid.levels": 12}],
        methodology_context={"candidate_pool_result_independent": True},
    )
    assert independent_fold_local_evidence(evidence)[0] is True

    for mutation, expected in (
        ("frozen", "genuine fold-local selection"),
        ("exposed", "selection exposure"),
    ):
        changed = {**evidence, "folds": [dict(fold) for fold in evidence["folds"]]}
        changed["folds"][0] = {
            **changed["folds"][0],
            "selection": dict(changed["folds"][0]["selection"]),
        }
        if mutation == "frozen":
            changed["folds"][0]["selection"]["classification"] = (
                "frozen_configuration_historical_evaluation"
            )
        else:
            changed["folds"][0]["selection"]["selection_exposed"] = True
        payload = {key: value for key, value in changed.items() if key != "identity"}
        changed["identity"] = {
            **evidence["identity"],
            "artifact_id": stable_identity("sha256", payload),
            "report_id": stable_identity("sha256", {"report": payload}),
        }

        eligible, reason = independent_fold_local_evidence(changed)
        assert eligible is False
        assert expected in reason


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

    assert evidence["summary"]["rolling_primary"]["linked_return"] == Decimal("8")
    assert evidence["summary"]["expanding_sensitivity"]["linked_return"] == Decimal("8")
    assert evidence["summary"]["rolling_primary"]["linked_annualized_return"] == Decimal("8")
