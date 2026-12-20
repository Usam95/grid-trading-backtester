from __future__ import annotations

import copy
import math
from datetime import datetime, timezone
from importlib import import_module

import pytest

from gridlab.api.facade import run_backtest
from gridlab.canonical._identity import content_identity
from gridlab.research.candidate_selection import select_candidates
from gridlab.research.panel_robustness import (
    PANEL_SYMBOLS,
    REQUIRED_SECTIONS,
    panel_regime_adverse_evidence,
)
from gridlab.research.development_holdout import (
    HOLDOUT_MONTHS,
    add_months,
    split_records,
)
from gridlab.research.walk_forward import (
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
    walk_forward_evidence,
)


pytestmark = pytest.mark.research_integrity

START = datetime(2021, 7, 1, tzinfo=timezone.utc)
DEVELOPMENT_END = add_months(START, TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS)
SOURCE_END = add_months(DEVELOPMENT_END, HOLDOUT_MONTHS)


def _month_start(index: int) -> datetime:
    absolute_month = START.year * 12 + START.month - 1 + index
    return datetime(
        absolute_month // 12,
        absolute_month % 12 + 1,
        1,
        tzinfo=timezone.utc,
    )


def _records(seed: int = 0) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    price = 100.0 + seed
    for index in range(60):
        open_price = price
        price = 100.0 + seed + 12.0 * math.sin(index * 0.9) + 3.0 * math.cos(index * 0.31)
        records.append(
            {
                "timestamp": _month_start(index).isoformat(),
                "open": open_price,
                "high": max(open_price, price) * 1.03,
                "low": min(open_price, price) * 0.97,
                "close": price,
                "volume": 100.0,
            }
        )
    return records


def _synthetic_source_identity(records: list[dict[str, object]]) -> str:
    """Model the immutable identity supplied by a synthetic backend archive."""
    return content_identity("ticket101-synthetic-source/v1", records)


def _panel_base() -> dict[str, object]:
    panel_data = {
        symbol: {
            "kind": "dataframe",
            "records": _records(index),
            "dataset_identity": _synthetic_source_identity(_records(index)),
        }
        for index, symbol in enumerate(PANEL_SYMBOLS)
    }
    return {
        "symbol": PANEL_SYMBOLS[0],
        "initial_cash": 250.0,
        "grid": {"levels": 8, "lower": 80.0, "upper": 120.0},
        "sizing": {"mode": "fixed_quote", "value": 20.0},
        "panel_space": {"grid.levels": [8]},
        "panel_contract": {
            "asset_metadata": {
                "BTCEUR": {"base_asset": "BTC", "quote_asset": "EUR"},
                "ETHEUR": {"base_asset": "ETH", "quote_asset": "EUR"},
                "SOLEUR": {"base_asset": "SOL", "quote_asset": "EUR"},
                "XRPEUR": {"base_asset": "XRP", "quote_asset": "EUR"},
                "ADAEUR": {"base_asset": "ADA", "quote_asset": "EUR"},
            },
        },
        "data": panel_data[PANEL_SYMBOLS[0]],
        "panel_data": panel_data,
    }


def _with_holdout_shock(base: dict[str, object]) -> dict[str, object]:
    altered = copy.deepcopy(base)
    panel_data = altered["panel_data"]
    assert isinstance(panel_data, dict)
    for series in panel_data.values():
        records = series["records"]
        series["records"] = [
            {
                **record,
                **(
                    {
                        key: float(record[key]) * 1.7
                        for key in ("open", "high", "low", "close")
                    }
                    if DEVELOPMENT_END
                    <= datetime.fromisoformat(str(record["timestamp"]))
                    < SOURCE_END
                    else {}
                ),
            }
            for record in records
        ]
        # This identity is synthetic backend metadata. The research producer
        # binds it and does not calculate a holdout identity from candle values.
        series["dataset_identity"] = _synthetic_source_identity(series["records"])
    altered["data"] = panel_data[PANEL_SYMBOLS[0]]
    return altered


def _development_sections(artifact: dict) -> dict:
    return {
        key: artifact[key]
        for key in (
            "panel",
            "regimes",
            "adaptation",
            "economics",
            "gates",
            "concentration",
            "stress",
            "invariants",
        )
    }


def test_ticket101_holdout_only_mutation_preserves_ticket17_development_evidence() -> None:
    baseline = panel_regime_adverse_evidence(_panel_base())
    shocked = panel_regime_adverse_evidence(_with_holdout_shock(_panel_base()))

    assert _development_sections(baseline) == _development_sections(shocked)
    baseline_walk_forward = baseline["panel"]["symbol_results"][0]["walk_forward"]
    shocked_walk_forward = shocked["panel"]["symbol_results"][0]["walk_forward"]
    assert baseline_walk_forward["identity"] == shocked_walk_forward["identity"]
    assert baseline_walk_forward["summary"]["holdout"]["status"] == "NOT_EVALUATED"
    assert shocked_walk_forward["summary"]["holdout"]["status"] == "NOT_EVALUATED"
    assert baseline_walk_forward["summary"]["holdout"].get("dataset_identity") is None
    assert baseline_walk_forward["data_window_contract"]["source"]["records_scope"] == "development_only"
    baseline_contract = baseline["data_window_contracts"][PANEL_SYMBOLS[0]]
    shocked_contract = shocked["data_window_contracts"][PANEL_SYMBOLS[0]]
    assert (
        baseline_contract["development"]["dataset_identity"]
        == shocked_contract["development"]["dataset_identity"]
    )
    # The test supplies immutable synthetic source identities. The producer
    # binds the range to that metadata without hashing holdout OHLC values.
    assert baseline_contract["source_dataset_identity"] != shocked_contract["source_dataset_identity"]
    assert baseline_contract["locked_holdout"]["dataset_identity"] != (
        shocked_contract["locked_holdout"]["dataset_identity"]
    )
    assert baseline_contract["locked_holdout"]["status"] == "READY"
    assert baseline_contract["locked_holdout"]["observed_months"] == 10
    assert baseline_contract["locked_holdout"]["values_read"] is False
    assert baseline_contract["locked_holdout"]["identity_kind"] == "SOURCE_RANGE_REFERENCE"
    assert baseline_contract["source_range_identity"] == shocked_contract["source_range_identity"]


def _candidate_base() -> dict[str, object]:
    return {
        "symbol": PANEL_SYMBOLS[0],
        "initial_cash": 250.0,
        "grid": {"levels": 8, "lower": 80.0, "upper": 120.0},
        "sizing": {"mode": "fixed_quote", "value": 20.0},
        "data": {
            "kind": "dataframe",
            "records": _records(),
            "dataset_identity": _synthetic_source_identity(_records()),
        },
    }


def _candidate_artifact(base: dict[str, object], observed: list[dict] | None = None) -> dict:
    ticket16 = {
        "execution_policy": {"fill_mode": "conservative"},
        "summary": {"gates": {}},
    }
    ticket17 = {
        "execution_policy": {"fill_mode": "conservative"},
        "provenance": {
            "computed": True,
            "kind": "COMPUTED",
            "computed_sections": list(REQUIRED_SECTIONS),
            "unverified_sections": [],
        },
        "gates": {},
    }
    def evaluate(spec: dict, _count: int) -> dict:
        records = spec["data"]["records"]
        if observed is not None:
            observed.extend(copy.deepcopy(records))
        return run_backtest(spec, include_trades=True)

    return select_candidates(
        base,
        {"grid.levels": [8]},
        seed=7,
        trial_budget=1,
        ticket16=ticket16,
        ticket17=ticket17,
        dataset_identities=["source-dataset"],
        fixed_assumptions={},
        evaluator=evaluate,
    )


def test_ticket101_holdout_only_mutation_preserves_ticket18_evaluation() -> None:
    baseline_inputs: list[dict] = []
    shocked_inputs: list[dict] = []
    baseline = _candidate_artifact(_candidate_base(), baseline_inputs)
    shocked = _candidate_artifact(
        _with_holdout_shock(
            {
                **_candidate_base(),
                "panel_data": {PANEL_SYMBOLS[0]: _candidate_base()["data"]},
            }
        ),
        shocked_inputs,
    )

    assert baseline["trials"][0]["metrics"] == shocked["trials"][0]["metrics"]
    assert baseline_inputs == shocked_inputs
    assert max(datetime.fromisoformat(str(row["timestamp"])) for row in baseline_inputs) < DEVELOPMENT_END
    assert (
        baseline["data_window_contract"]["development"]["dataset_identity"]
        == shocked["data_window_contract"]["development"]["dataset_identity"]
    )
    assert baseline["data_window_contract"]["locked_holdout"]["dataset_identity"] != (
        shocked["data_window_contract"]["locked_holdout"]["dataset_identity"]
    )
    assert baseline["data_window_contract"]["locked_holdout"]["status"] == "READY"
    assert baseline["data_window_contract"]["locked_holdout"]["observed_months"] == 10
    assert baseline["data_window_contract"]["locked_holdout"]["values_read"] is False


def test_ticket101_fold_geometry_derives_exact_half_open_boundary_and_distinct_identities() -> None:
    split = split_records(
        _records(),
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        source_start=START,
        source_end=SOURCE_END,
        source_dataset_identity="ticket101-source-dataset",
        symbol="BTCEUR",
        interval="1mo",
    )

    contract = split.contract
    assert contract["schema"] == "development-holdout-calendar/v2"
    assert contract["policy"] == "calendar-slice-from-walk-forward-fold-geometry/v2"
    assert contract["geometry"] == {
        "training_months": 22,
        "rolling_folds": 4,
        "test_months": 3,
        "development_months": 34,
        "holdout_months": 10,
        "source_months": 44,
    }
    assert contract["source"]["start"] == "2021-07-01T00:00:00+00:00"
    assert contract["source"]["end_exclusive"] == SOURCE_END.isoformat()
    assert contract["development"]["end_exclusive"] == DEVELOPMENT_END.isoformat()
    assert contract["locked_holdout"]["start"] == DEVELOPMENT_END.isoformat()
    assert contract["locked_holdout"]["end_exclusive"] == SOURCE_END.isoformat()
    assert max(datetime.fromisoformat(str(row["timestamp"])) for row in split.development_records) < DEVELOPMENT_END
    assert split.holdout_records == []
    assert contract["locked_holdout"]["observed_months"] == 10
    assert contract["locked_holdout"]["values_read"] is False
    identities = {
        contract["source_dataset_identity"],
        contract["development"]["dataset_identity"],
        contract["locked_holdout"]["dataset_identity"],
    }
    assert len(identities) == 3


def test_ticket131_development_contract_preserves_calendar_gap_facts() -> None:
    calendar = {
        "expected_bucket_count": 34,
        "observed_bucket_count": 34,
        "window_start": START.isoformat(),
        "window_end_exclusive": DEVELOPMENT_END.isoformat(),
        "missing_bucket_starts": [],
        "dropped_partial_bucket_start": None,
        "coverage_complete": True,
        "sub_daily_gap_days": 1,
        "sub_daily_gap_minutes": 1439,
        "window_admission": "analysis-interval-coverage/v1",
    }

    split = split_records(
        _records(),
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        source_start=START,
        source_end=SOURCE_END,
        source_dataset_identity="ticket131-source-dataset",
        symbol="BTCEUR",
        interval="1d",
        calendar=calendar,
    )

    development = split.contract["development"]
    assert development["calendar_complete"] is True
    assert development["missing_buckets"] == []
    assert development["calendar_facts"] == {
        **calendar,
        "calendar_scope_verified": True,
        "window_start": START.isoformat(),
        "window_end_exclusive": DEVELOPMENT_END.isoformat(),
    }


def test_ticket131_development_facts_do_not_inherit_holdout_calendar_quality() -> None:
    holdout_gap = DEVELOPMENT_END.isoformat()
    calendar = {
        "expected_bucket_count": 44,
        "observed_bucket_count": 43,
        "window_start": START.isoformat(),
        "window_end_exclusive": SOURCE_END.isoformat(),
        "missing_bucket_starts": [holdout_gap],
        "dropped_partial_bucket_start": holdout_gap,
        "coverage_complete": False,
        "sub_daily_gap_days": 2,
        "sub_daily_gap_minutes": 17,
        "window_admission": "analysis-interval-coverage/v1",
    }

    split = split_records(
        _records(),
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        source_start=START,
        source_end=SOURCE_END,
        source_dataset_identity="ticket131-source-dataset",
        symbol="BTCEUR",
        interval="1d",
        calendar=calendar,
    )

    development = split.contract["development"]
    assert development["calendar_complete"] is True
    assert development["calendar_facts"] == {
        "window_start": START.isoformat(),
        "window_end_exclusive": DEVELOPMENT_END.isoformat(),
        "calendar_scope_verified": False,
        "expected_bucket_count": None,
        "observed_bucket_count": None,
        "missing_bucket_starts": [],
        "dropped_partial_bucket_start": None,
        "coverage_complete": True,
        "sub_daily_gap_days": None,
        "sub_daily_gap_minutes": None,
        "window_admission": "analysis-interval-coverage/v1",
    }
    assert split.contract["locked_holdout"]["missing_buckets"] == [holdout_gap]


def test_ticket113_split_does_not_read_or_return_locked_holdout_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    development_holdout_module = import_module("gridlab.research.development_holdout")
    read_record_value = development_holdout_module._record_value

    def reject_holdout_values(record: dict[str, object], name: str) -> object:
        timestamp = datetime.fromisoformat(str(record["timestamp"]))
        if timestamp >= DEVELOPMENT_END:
            pytest.fail("locked holdout candle value was read")
        return read_record_value(record, name)

    monkeypatch.setattr(
        development_holdout_module, "_record_value", reject_holdout_values
    )
    split = split_records(
        _records(),
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        source_start=START,
        source_end=SOURCE_END,
        source_dataset_identity="ticket113-source-dataset",
        symbol="BTCEUR",
        interval="1mo",
    )

    assert split.holdout_records == []
    assert split.contract["locked_holdout"]["status"] == "READY"
    assert split.contract["locked_holdout"]["dataset_identity"] is not None
    assert split.contract["locked_holdout"]["values_read"] is False


def test_ticket101_development_mutation_changes_ticket18_evaluation() -> None:
    base = _candidate_base()
    mutated = copy.deepcopy(base)
    data = mutated["data"]
    records = data["records"]
    data["records"] = [
        {
            **row,
            **(
                {key: float(row[key]) * 1.7 for key in ("open", "high", "low", "close")}
                if START <= datetime.fromisoformat(str(row["timestamp"])) < DEVELOPMENT_END
                else {}
            ),
        }
        for row in records
    ]

    baseline = _candidate_artifact(base)
    changed = _candidate_artifact(mutated)
    assert baseline["trials"][0]["metrics"] != changed["trials"][0]["metrics"]


def test_ticket101_missing_development_month_fails_candidate_evaluation_closed() -> None:
    base = _candidate_base()
    base["data"]["records"] = [
        record
        for index, record in enumerate(base["data"]["records"])
        if index != 20
    ]
    evaluated: list[bool] = []
    artifact = select_candidates(
        base,
        {"grid.levels": [8]},
        seed=7,
        trial_budget=1,
        ticket16={},
        ticket17={},
        dataset_identities=[],
        fixed_assumptions={},
        evaluator=lambda *_: evaluated.append(True) or {},
    )

    assert evaluated == []
    assert artifact["trials"][0]["outcome"] == "FAILED"
    assert artifact["data_window_contract"]["development"]["status"] == "INCOMPLETE"
    assert artifact["data_window_contract"]["development"]["missing_months"]


def test_ticket101_missing_holdout_month_does_not_change_candidate_metrics() -> None:
    baseline = _candidate_artifact(_candidate_base())
    missing_holdout = _candidate_base()
    missing_holdout["data"]["records"] = [
        record
        for index, record in enumerate(missing_holdout["data"]["records"])
        if index != 40
    ]
    changed = _candidate_artifact(missing_holdout)

    assert baseline["trials"][0]["metrics"] == changed["trials"][0]["metrics"]
    assert changed["data_window_contract"]["development"]["status"] == "READY"
    assert changed["data_window_contract"]["locked_holdout"]["status"] == "NOT_READY"


def test_ticket101_ticket16_engine_receives_development_records_only(monkeypatch: pytest.MonkeyPatch) -> None:
    walk_forward_module = import_module("gridlab.research.walk_forward")

    seen: list[list[dict]] = []

    def observe_search(spec, *_args, **_kwargs):
        records = spec["data"]["records"]
        seen.append(records)
        return [{"params": {}}]

    def observe_run(spec, **_kwargs):
        records = spec["data"]["records"]
        seen.append(records)
        return {"metrics": {"max_drawdown": 0.0}, "final_equity": 250.0, "trades": []}

    monkeypatch.setattr(walk_forward_module, "grid_search", observe_search)
    monkeypatch.setattr(walk_forward_module, "run_backtest", observe_run)
    walk_forward_evidence(
        {
            "symbol": "BTCEUR",
            "initial_cash": 250.0,
            "grid": {"levels": 8, "lower": 80.0, "upper": 120.0},
            "sizing": {"mode": "fixed_quote", "value": 20.0},
            "data": {"kind": "dataframe", "records": _records()},
        },
        {"grid.levels": [8]},
    )

    assert seen
    assert all(
        max(datetime.fromisoformat(str(row["timestamp"])) for row in rows)
        < DEVELOPMENT_END
        for rows in seen
    )


def test_ticket101_ticket16_reports_missing_holdout_without_blocking_development(monkeypatch: pytest.MonkeyPatch) -> None:
    walk_forward_module = import_module("gridlab.research.walk_forward")

    monkeypatch.setattr(walk_forward_module, "grid_search", lambda *_args, **_kwargs: [{"params": {}}])
    monkeypatch.setattr(
        walk_forward_module,
        "run_backtest",
        lambda *_args, **_kwargs: {
            "metrics": {"max_drawdown": 0.0},
            "final_equity": 250.0,
            "trades": [],
        },
    )
    evidence = walk_forward_evidence(
        {
            "symbol": "BTCEUR",
            "initial_cash": 250.0,
            "grid": {"levels": 8, "lower": 80.0, "upper": 120.0},
            "sizing": {"mode": "fixed_quote", "value": 20.0},
            "data": {"kind": "dataframe", "records": _records()[:43]},
        },
        {"grid.levels": [8]},
    )

    contract = evidence["data_window_contract"]
    assert contract["development"]["status"] == "READY"
    assert contract["locked_holdout"]["status"] == "NOT_READY"
    assert evidence["summary"]["holdout"]["status"] == "NOT_READY"


def test_ticket101_ticket16_missing_development_month_fails_closed() -> None:
    records = [record for index, record in enumerate(_records()) if index != 20]
    with pytest.raises(ValueError, match="development range is incomplete"):
        walk_forward_evidence(
            {
                "symbol": "BTCEUR",
                "initial_cash": 250.0,
                "data": {"kind": "dataframe", "records": records},
            },
            {"grid.levels": [8]},
        )


def test_ticket101_ticket17_engine_receives_development_records_only(monkeypatch: pytest.MonkeyPatch) -> None:
    import gridlab.research.panel_robustness as panel_module
    walk_forward_module = import_module("gridlab.research.walk_forward")

    observed: list[list[dict]] = []
    original_panel_run = panel_module._run
    original_search = walk_forward_module.grid_search
    original_walk_forward_run = walk_forward_module.run_backtest

    def check(spec: dict) -> None:
        records = spec["data"]["records"]
        observed.append(records)
        assert max(datetime.fromisoformat(str(row["timestamp"])) for row in records) < DEVELOPMENT_END

    def panel_run(spec: dict, **kwargs) -> dict:
        check(spec)
        return original_panel_run(spec, **kwargs)

    def search(spec: dict, *args, **kwargs):
        check(spec)
        return original_search(spec, *args, **kwargs)

    def walk_forward_run(spec: dict, *args, **kwargs):
        check(spec)
        return original_walk_forward_run(spec, *args, **kwargs)

    monkeypatch.setattr(panel_module, "_run", panel_run)
    monkeypatch.setattr(walk_forward_module, "grid_search", search)
    monkeypatch.setattr(walk_forward_module, "run_backtest", walk_forward_run)
    panel_regime_adverse_evidence(_panel_base())

    assert observed
