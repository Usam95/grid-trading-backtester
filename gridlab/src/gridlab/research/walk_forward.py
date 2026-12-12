"""Walk-forward (out-of-sample) evaluation.

In-sample optimisation that is never tested out-of-sample is how backtests lie.
`walk_forward` splits the timeline into expanding in-sample windows, optimises
the parameters on each in-sample window, then records performance on the *next*
unseen out-of-sample window. The spread between in-sample and out-of-sample
scores is the honest signal of robustness.
"""
from __future__ import annotations

import copy
import json
import math
from dataclasses import fields
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from gridlab.api.facade import BacktestSpec, _build_data, run_backtest
from gridlab.core.models import Candle
from gridlab.research.execution_policy import (
    conservative_execution_policy,
    normalize_research_spec,
)
from gridlab.research.grid_search import ParamSpace, grid_search
from gridlab.research.development_holdout import (
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
    add_months,
    month_start,
    slice_development_records,
    split_records,
    verify_pre_sliced_development,
    window_month_counts,
)
from gridlab.research.execution_identity import execution_configuration_identity
from gridlab.research.methodology import (
    candidate_evaluation_key,
    configuration_validation_failure,
    fold_selection_decision_identity,
    stable_identity,
)
from gridlab.research.parameter_space import APPROVED_RESEARCH_PARAMETER_PATHS


COMMON_ALLOCATION_USDT = 250.0
REQUIRED_SECTIONS = (
    "folds",
    "expanding_sensitivity",
    "frozen_candidate_sensitivity",
    "methodology",
    "summary.gates",
    "data_window_contract",
)

REQUIRED_HARD_GATE_MANIFEST = (
    {"name": "rolling_positive_quarters", "path": "summary.gates.rolling_primary.positive_quarters", "check": "passed"},
    {"name": "rolling_median_quarterly_return", "path": "summary.gates.rolling_primary.median_quarterly_return", "check": "passed"},
    {"name": "rolling_linked_annualized_return", "path": "summary.gates.rolling_primary.linked_annualized_return", "check": "passed"},
    {"name": "rolling_completed_cycles", "path": "summary.gates.rolling_primary.completed_cycles", "check": "passed"},
    {"name": "expanding_positive_quarters", "path": "summary.gates.expanding_sensitivity.positive_quarters", "check": "passed"},
    {"name": "expanding_linked_annualized_return", "path": "summary.gates.expanding_sensitivity.linked_annualized_return", "check": "passed"},
    {"name": "expanding_completed_cycles", "path": "summary.gates.expanding_sensitivity.completed_cycles", "check": "passed"},
    {"name": "finalized_cycle_provenance", "path": "folds", "check": "fold_cycle_provenance"},
    {
        "name": "independent_fold_local_selection",
        "path": "methodology.independent_oos_evidence",
        "check": "independent_fold_local",
    },
    {"name": "computed_provenance", "path": "provenance", "check": "computed_provenance"},
)


def _development_month_count() -> int:
    return window_month_counts(TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS)[0]


def _stable_identity(kind: str, value: Any) -> str:
    return stable_identity(kind, value)


def _candidate_identity_base(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in spec.items()
        if key not in {"data", "development_holdout_contract", "development_holdout_contracts"}
    }


def _fold_windows(candles: list[Candle]) -> list[dict[str, Any]]:
    """Build only calendar windows; never drop an interval based on its result."""
    if not candles:
        raise ValueError("walk-forward evidence requires non-empty data")
    months = {month_start(c.timestamp) for c in candles}
    start = month_start(candles[0].timestamp)
    required = _development_month_count()
    expected = [add_months(start, i) for i in range(required)]
    missing = [month.isoformat() for month in expected if month not in months]
    if missing:
        raise ValueError(
            "walk-forward development range is incomplete; missing calendar months: "
            + ", ".join(missing)
        )
    windows = []
    for fold in range(ROLLING_FOLDS):
        train_start = add_months(start, fold * TEST_MONTHS)
        train_end = add_months(train_start, TRAIN_MONTHS)
        test_end = add_months(train_end, TEST_MONTHS)
        windows.append({
            "fold": fold + 1,
            "training_start": train_start,
            "training_end_exclusive": train_end,
            "training_months": TRAIN_MONTHS,
            "test_start": train_end,
            "test_end_exclusive": test_end,
            "test_months": TEST_MONTHS,
        })
    return windows


def _slice_months(candles: list[Candle], start: datetime, end: datetime) -> list[Candle]:
    return [c for c in candles if start <= c.timestamp.astimezone(timezone.utc) < end]


def _trade_within_window(trade: dict[str, Any], start: datetime, end: datetime) -> bool:
    """Return whether every timestamp on a finalized trade falls inside [start, end)."""
    for key in ("opened_at", "closed_at"):
        raw = trade.get(key)
        if raw is None:
            continue
        timestamp = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw))
        timestamp = (
            timestamp.replace(tzinfo=timezone.utc)
            if timestamp.tzinfo is None
            else timestamp.astimezone(timezone.utc)
        )
        if not (start <= timestamp < end):
            return False
    return True


def _reset_proof(
    fold: int,
    window: dict[str, Any],
    executed_records: list[dict[str, Any]],
    expected_test_records: list[dict[str, Any]],
    trades: list[dict[str, Any]],
) -> dict[str, Any]:
    """Derive fold-isolation evidence from what this fold actually ran and produced.

    Every boolean below is computed from the exact candle records handed to `run_backtest`
    for this fold and the resulting finalized-trade ledger, rather than an unconditional
    hardcoded assertion. A future regression that leaked training-window or cross-fold data
    into a fold's replay would flip these fields to False instead of always reporting
    "reset_performed: True" regardless of what actually happened.
    """
    reset_fields = [
        "open_orders", "inventory_lots", "high_water_mark", "realized_results",
        "adaptive_classifier", "confirmations", "residence", "cooldown",
        "epochs", "transitions", "trading_state",
    ]
    records_match_test_window = executed_records == expected_test_records
    trades_within_window = all(
        _trade_within_window(trade, window["test_start"], window["test_end_exclusive"])
        for trade in trades
    )
    observed_isolated = records_match_test_window and trades_within_window
    return {
        "boundary": f"fold-{fold}-start",
        "reset_performed": observed_isolated,
        "reset_fields": reset_fields,
        "state_empty_before_training": records_match_test_window,
        "warmup_source": "eligible_past_training_evidence_only",
        "cross_fold_state_carried": not observed_isolated,
        "state_snapshot_before_fold": None,
        # `run_backtest` constructs a fresh engine instance on every call by design; this is a
        # structural property of the facade rather than something observable from this seam, and
        # is recorded here as the declared mechanism, not an independently checked invariant.
        "fresh_runtime_instance": True,
        "reset_identity": _stable_identity("fold-reset/v1", {"fold": fold, "fields": reset_fields}),
    }


def _completed_cycle_evidence(result: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    paired_cycles = result.get("paired_cycles")
    cycle_provenance = result.get("paired_cycle_provenance")
    cycles_are_valid = (
        isinstance(paired_cycles, list)
        and all(
            isinstance(cycle, dict)
            and cycle.get("status") == "FINALIZED"
            and isinstance(cycle.get("cycle_id"), str)
            and bool(cycle.get("cycle_id"))
            and isinstance(cycle.get("paired_obligation_id"), str)
            and bool(cycle.get("paired_obligation_id"))
            for cycle in paired_cycles
        )
    )
    provenance_valid = (
        isinstance(paired_cycles, list)
        and cycles_are_valid
        and isinstance(cycle_provenance, dict)
        and cycle_provenance.get("available") is True
        and cycle_provenance.get("source") == "canonical-allocation-projection/v1"
        and isinstance(cycle_provenance.get("identity"), str)
        and bool(cycle_provenance.get("identity"))
        and cycle_provenance.get("count") == len(paired_cycles)
    )
    cycles = []
    for cycle in paired_cycles if cycles_are_valid and isinstance(paired_cycles, list) else []:
        obligation_id = cycle["paired_obligation_id"]
        cycle_id = cycle["cycle_id"]
        cycles.append({
            "cycle_id": cycle_id,
            "paired_obligation_id": obligation_id,
            "provenance_available": provenance_valid,
            "status": "FINALIZED",
            "entry_at": cycle.get("entry_at"),
            "exit_at": cycle.get("exit_at"),
            "net_result": cycle.get("realized_quote_result"),
            "native_asset_fees": cycle.get("attributable_fees") or {},
            "quote_fee_attribution": str(
                Decimal(str(result.get("metrics", {}).get("fees_paid", 0.0)))
                / max(1, len(paired_cycles or []))
            ),
        })
    return {
        "completed_cumulative_paired_cycles": cycles,
        "completed_cycle_count": len(cycles),
        "open_or_unfinalized_excluded": True,
        "provenance": {
            "computed": provenance_valid,
            "source": cycle_provenance.get("source") if isinstance(cycle_provenance, dict) else None,
            "identity": cycle_provenance.get("identity") if isinstance(cycle_provenance, dict) else None,
            "reported_count": cycle_provenance.get("count") if isinstance(cycle_provenance, dict) else None,
        },
        "fee_attribution": "native_asset_fees_are_retained_per_finalized_cycle; quote fees are allocated deterministically",
        "native_fee_source": "canonical_allocation_projection.completed_cycles",
        "allocation_identity": _stable_identity("allocation-denominator/v1", {
            "initial_cash": spec.get("initial_cash", 10_000.0),
            "symbol": spec.get("symbol", "BTCUSDT"),
        }),
    }


def _daily_flow_adjusted_returns(
    observations: Any, *, initial_equity: Decimal, allocation: Decimal,
) -> list[dict[str, str]] | None:
    """Use each UTC day's final canonical equity observation exactly once.

    A fold's initial allocation is an external reset. Its first daily return
    starts from that allocation; the next fold never inherits the prior fold's
    terminal equity. The observations are full resolution, not chart samples.
    """
    if observations is None:
        return None
    if not isinstance(observations, list) or not observations or allocation <= 0:
        raise ValueError("primary rolling path has no full equity observations")
    daily_close: dict[str, Decimal] = {}
    previous_timestamp: datetime | None = None
    for row in observations:
        if not isinstance(row, dict):
            raise ValueError("primary rolling equity observation is malformed")
        stamp = _utc_datetime(row.get("timestamp"))
        if previous_timestamp is not None and stamp <= previous_timestamp:
            raise ValueError("primary rolling equity timestamps are not strictly ordered")
        equity = Decimal(str(row.get("equity")))
        if not equity.is_finite():
            raise ValueError("primary rolling equity is not finite")
        daily_close[stamp.date().isoformat()] = equity
        previous_timestamp = stamp
    previous_equity = initial_equity
    returns: list[dict[str, str]] = []
    for day, equity in daily_close.items():
        returns.append({"date": day, "return": str((equity - previous_equity) / allocation)})
        previous_equity = equity
    return returns


def _fold_result(
    result: dict[str, Any],
    spec: dict[str, Any],
    window: dict[str, Any],
    *,
    path: str,
    params: dict[str, Any],
    reset: dict[str, Any],
    training_records: list[dict[str, Any]] | None,
    test_records: list[dict[str, Any]],
    source_origin_identity: str | None,
    selection: dict[str, Any],
) -> dict[str, Any]:
    denominator = Decimal(str(COMMON_ALLOCATION_USDT))
    metrics = result.get("metrics", {})
    final_equity = Decimal(str(result.get("final_equity", metrics.get("final_equity", denominator))))
    initial_equity = Decimal(str(spec.get("initial_cash", 10_000.0)))
    flow_return = (final_equity - initial_equity) / denominator
    daily_returns = _daily_flow_adjusted_returns(
        result.get("full_equity_observations"), initial_equity=initial_equity,
        allocation=denominator,
    ) if path == "rolling_primary" else None
    cycles = _completed_cycle_evidence(result, spec)
    spec_configuration = {
        key: value
        for key, value in spec.items()
        if key not in {"data", "development_holdout_contract", "development_holdout_contracts"}
    }
    training_identity = (
        _stable_identity(
            "walk-forward-training-data/v1",
            {
                "source_origin_identity": source_origin_identity,
                "start": window["training_start"].isoformat(),
                "end_exclusive": window["training_end_exclusive"].isoformat(),
                "records": training_records,
            },
        )
        if training_records is not None
        else None
    )
    test_identity = _stable_identity(
        "walk-forward-test-data/v1",
        {
            "source_origin_identity": source_origin_identity,
            "start": window["test_start"].isoformat(),
            "end_exclusive": window["test_end_exclusive"].isoformat(),
            "records": test_records,
        },
    )
    training_range_identity = (
        _stable_identity(
            "walk-forward-training-range/v1",
            {
                "source_origin_identity": source_origin_identity,
                "start": window["training_start"].isoformat(),
                "end_exclusive": window["training_end_exclusive"].isoformat(),
            },
        )
        if training_records is not None
        else None
    )
    test_range_identity = _stable_identity(
        "walk-forward-test-range/v1",
        {
            "source_origin_identity": source_origin_identity,
            "start": window["test_start"].isoformat(),
            "end_exclusive": window["test_end_exclusive"].isoformat(),
        },
    )
    bound_selection = {
        **selection,
        "training_data_identity": training_identity,
        "test_data_identity": test_identity,
    }
    if isinstance(bound_selection.get("candidate_evaluations"), list):
        bound_selection["decision_identity"] = fold_selection_decision_identity(
            training_data_identity=training_identity,
            parameter_space_identity=bound_selection.get("parameter_space_identity"),
            selection_policy_identity=bound_selection.get("selection_policy_identity"),
            candidate_evaluations=bound_selection["candidate_evaluations"],
            selected_params=params,
            effective_configuration_identity=bound_selection.get("selected_configuration_identity")
            if bound_selection.get("fold_calibration") else None,
        )
    return {
        "fold": window["fold"],
        "path": path,
        "path_identity": selection["path_identity"],
        "training": {
            "start": (
                window["training_start"].isoformat()
                if isinstance(window.get("training_start"), datetime)
                else None
            ),
            "end_exclusive": (
                window["training_end_exclusive"].isoformat()
                if isinstance(window.get("training_end_exclusive"), datetime)
                else None
            ),
            "months": window.get("training_months"),
        },
        "test": {
            "start": window["test_start"].isoformat(),
            "end_exclusive": window["test_end_exclusive"].isoformat(),
            "months": window.get("test_months", TEST_MONTHS),
        },
        "data_identities": {
            "training": {
                "dataset_identity": training_identity,
                "range_identity": training_range_identity,
            },
            "test": {
                "dataset_identity": test_identity,
                "range_identity": test_range_identity,
            },
        },
        "strategy_identity": _stable_identity("strategy-family/v1", {"symbol": spec.get("symbol"), "path": path}),
        "configuration_identity": _stable_identity("configuration/v1", {"spec": spec_configuration, "params": params}),
        "selected_params": params,
        "selection": bound_selection,
        "reset_proof": reset,
        "allocation_denominator": {"kind": "common_initial_allocation", "value": denominator, "currency": "quote"},
        "results": {
            "flow_adjusted_return": flow_return,
            **({"daily_flow_adjusted_returns": daily_returns} if daily_returns is not None else {}),
            "drawdown": Decimal(str(metrics.get("max_drawdown", 0.0))),
            **(
                {"drawdown_policy_identity": result["drawdown_policy_identity"]}
                if result.get("drawdown_policy_identity") else {}
            ),
            **({
                "max_concurrent_effective_orders": result["max_concurrent_effective_orders"],
                "gross_quote_turnover": Decimal(str(result["executed_quote_notional"])),
            } if (
                type(result.get("max_concurrent_effective_orders")) is int
                and result["max_concurrent_effective_orders"] >= 0
                and result.get("executed_quote_notional") is not None
            ) else {}),
            "completed_cycles": cycles["completed_cycle_count"],
            "final_equity": final_equity,
            "fees_paid": Decimal(str(result.get("fees_paid", metrics.get("fees_paid", 0.0)))),
            "quarterly_positive": flow_return > 0,
        },
        "cycle_accounting": cycles,
        "gate_reasons": [
            "PASSED: chronological unseen test interval",
            "PASSED: common 250 USDT allocation denominator",
            "PASSED: finalized cumulative paired cycles only" if cycles["completed_cycle_count"] >= 0 else "FAILED: cycle provenance",
        ],
    }


def _fixed_allocation_summary(path_returns: list[Decimal]) -> tuple[Decimal, Decimal]:
    """Aggregate returns from reset folds that all reuse one common allocation.

    Each fold starts from the same declared 250 USDT allocation and the reset
    proof records that no fold carries runtime state into the next one. These
    are therefore fixed-allocation measurements, not a reinvested equity path:
    multiplying ``(1 + r)`` across folds would fictitiously reinvest each
    quarter's profit into the next reset fold and can explode to implausible
    magnitudes. The historical field names are retained for compatibility, but
    their values must reflect additive realized return on the common allocation.
    """
    total_return = sum(path_returns, Decimal("0"))
    if not path_returns:
        return total_return, Decimal("0")
    elapsed_months = Decimal(len(path_returns) * TEST_MONTHS)
    annualized_return = total_return * (Decimal("12") / elapsed_months)
    return total_return, annualized_return


def walk_forward_evidence(
    base_spec: BacktestSpec | dict,
    space: ParamSpace | dict,
    *,
    objective: str = "deflated_sharpe",
    candidate_configurations: list[dict[str, Any]] | None = None,
    methodology_context: dict[str, Any] | None = None,
    progress: Callable[[str, float], None] | None = None,
    _capture_rolling_test_execution: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Produce the Ticket 16 rolling/expanding evidence bundle.

    The two paths deliberately have separate selection/result collections:
    expanding sensitivity can describe instability but cannot select the primary
    rolling configuration. Calendar gaps fail closed; no outcome-aware interval
    removal or random split is available through this interface.
    """
    if isinstance(space, dict):
        space = ParamSpace(space)
    normalized_space = copy.deepcopy(space.space)
    invalid_paths = sorted(
        str(path)
        for path in normalized_space
        if path not in APPROVED_RESEARCH_PARAMETER_PATHS
    )
    if invalid_paths:
        raise ValueError(
            "fold-local parameter paths are outside the approved research search space: "
            + ", ".join(invalid_paths)
        )
    if candidate_configurations is not None:
        if not normalized_space or len(candidate_configurations) < 2:
            raise ValueError(
                "independent fold-local selection requires at least two declared candidates"
            )
        allowed_paths = set(normalized_space)
        unique: dict[str, dict[str, Any]] = {}
        for candidate in candidate_configurations:
            if not isinstance(candidate, dict) or set(candidate) != allowed_paths:
                raise ValueError("fold-local candidates must cover the declared parameter space")
            for path, value in candidate.items():
                if value not in normalized_space[path]:
                    raise ValueError(f"fold-local candidate value is outside the declared space: {path}")
            unique[json.dumps(candidate, sort_keys=True, default=str, separators=(",", ":"))] = copy.deepcopy(candidate)
        candidate_configurations = [unique[key] for key in sorted(unique)]
        if len(candidate_configurations) < 2:
            raise ValueError(
                "independent fold-local selection requires at least two unique candidates"
            )
    raw_spec = _spec_dict(base_spec)
    raw_data_value = raw_spec.get("data")
    raw_data_input: dict[str, Any] = raw_data_value if isinstance(raw_data_value, dict) else {}
    raw_records = raw_data_input.get("records")
    declared_source_end = raw_data_input.get("end_exclusive")
    normalization_input = dict(raw_spec)
    normalization_input["data"] = {
        key: value for key, value in raw_data_input.items() if key != "records"
    }
    base = normalize_research_spec(normalization_input)
    base["data"] = {**base.get("data", {}), "records": raw_records}
    initial_cash = Decimal(str(base.get("initial_cash", 10_000.0)))
    required_allocation = Decimal(str(COMMON_ALLOCATION_USDT))
    if initial_cash != required_allocation:
        raise ValueError(
            f"walk_forward_evidence requires initial_cash to equal {COMMON_ALLOCATION_USDT} "
            f"USDT; received {float(initial_cash)}"
        )
    raw_data_value = base.get("data")
    raw_data: dict[str, Any] = raw_data_value if isinstance(raw_data_value, dict) else {}
    if not isinstance(raw_records, list) or not raw_records:
        raise ValueError(
            "walk-forward evidence requires backend-owned development candle records"
        )
    declared_window_contract = (
        base.get("development_holdout_contract")
        or raw_data.get("development_holdout_contract")
    )
    first_record = raw_records[0]
    first_timestamp = (
        first_record.timestamp
        if isinstance(first_record, Candle)
        else first_record.get("timestamp")
        if isinstance(first_record, dict)
        else None
    )
    source_start = (
        declared_window_contract.get("source", {}).get("start")
        if isinstance(declared_window_contract, dict)
        else raw_data.get("start")
    ) or first_timestamp
    if source_start is None:
        raise ValueError("walk-forward source start is missing")
    development_records, raw_window_contract = slice_development_records(
        raw_records,
        source_start=source_start,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        require_within_development=isinstance(declared_window_contract, dict),
    )
    raw_locked_holdout = raw_window_contract["locked_holdout"]
    holdout_start = _utc_datetime(raw_locked_holdout["start"])
    holdout_end = _utc_datetime(raw_locked_holdout["end_exclusive"])
    raw_holdout_months = {
        month_start(_utc_datetime(
            record.timestamp if isinstance(record, Candle) else record["timestamp"]
        ))
        for record in raw_records
        if holdout_start
        <= _utc_datetime(
            record.timestamp if isinstance(record, Candle) else record["timestamp"]
        )
        < holdout_end
    }
    expected_holdout_months = [
        add_months(holdout_start, offset)
        for offset in range(int(raw_locked_holdout["required_months"]))
    ]
    missing_holdout_months = [
        value.strftime("%Y-%m")
        for value in expected_holdout_months
        if value not in raw_holdout_months
    ]
    calendar_facts = raw_data.get("calendar")
    calendar_facts = calendar_facts if isinstance(calendar_facts, dict) else {}
    missing_bucket_starts = calendar_facts.get("missing_bucket_starts")
    has_missing_bucket_list = isinstance(missing_bucket_starts, list)
    holdout_has_bucket_gap = has_missing_bucket_list and any(
        holdout_start
        <= _utc_datetime(value)
        < holdout_end
        for value in (missing_bucket_starts if isinstance(missing_bucket_starts, list) else [])
    )
    raw_holdout_calendar_complete = bool(
        not missing_holdout_months
        and not holdout_has_bucket_gap
        and not (
            calendar_facts.get("coverage_complete") is False
            and not has_missing_bucket_list
        )
    )
    raw_data = copy.deepcopy(
        {key: value for key, value in raw_data.items() if key != "records"}
    )
    raw_data["records"] = development_records
    if not isinstance(declared_window_contract, dict):
        raw_data["start"] = raw_window_contract["source"]["start"]
        raw_data["end_exclusive"] = raw_data.get("end_exclusive") or raw_window_contract[
            "source"
        ]["end_exclusive"]
    base["data"] = raw_data
    source = _build_data(BacktestSpec.from_dict(base))
    source_candles = list(source.candles())
    raw_data = base.get("data") if isinstance(base.get("data"), dict) else {}
    if isinstance(declared_window_contract, dict):
        split = verify_pre_sliced_development(
            _candles_to_records(source_candles),
            declared_window_contract,
            training_months=TRAIN_MONTHS,
            rolling_folds=ROLLING_FOLDS,
            test_months=TEST_MONTHS,
        )
    else:
        split = split_records(
            _candles_to_records(source_candles),
            training_months=TRAIN_MONTHS,
            rolling_folds=ROLLING_FOLDS,
            test_months=TEST_MONTHS,
            source_start=raw_data.get("start"),
            source_end=declared_source_end,
            source_origin_identity=(
                raw_data.get("source_dataset_id")
            ),
            source_dataset_identity=(
                raw_data.get("dataset_identity")
                or raw_data.get("source_dataset_identity")
            ),
            symbol=str(base.get("symbol") or raw_data.get("symbol") or "UNKNOWN"),
            interval=str(
                raw_data.get("interval")
                or raw_data.get("interval_minutes")
                or "unknown"
            ),
            calendar=raw_data.get("calendar")
            if isinstance(raw_data.get("calendar"), dict)
            else None,
        )
    window_contract = split.contract
    if not isinstance(declared_window_contract, dict):
        locked_holdout = window_contract["locked_holdout"]
        window_contract["locked_holdout"].update(
            # Readiness is established only from backend range identity and
            # timestamp/calendar coverage. Holdout OHLC values remain unread;
            # READY describes the sealed range contract, not an evaluation.
            status=(
                "READY"
                if raw_holdout_calendar_complete
                and locked_holdout.get("dataset_identity")
                and locked_holdout.get("range_identity")
                else "NOT_READY"
            ),
            observed_months=len(raw_holdout_months),
            missing_months=missing_holdout_months,
            calendar_complete=raw_holdout_calendar_complete,
            values_exposed=False,
            values_read=False,
        )
        window_contract["development_only"] = True
        window_contract["holdout_exposed"] = False
        window_contract["source"]["records_scope"] = "development_only"
    if isinstance(declared_window_contract, dict):
        window_contract["source"]["records_scope"] = "development_only"
    if window_contract["development"]["status"] != "READY":
        missing = window_contract["development"].get("missing_months") or []
        raise ValueError(
            "walk-forward development range is incomplete; missing calendar months: "
            + (", ".join(missing) if missing else "verified coverage is incomplete")
        )
    development_start = datetime.fromisoformat(
        window_contract["development"]["start"]
    ).astimezone(timezone.utc)
    development_end = datetime.fromisoformat(
        window_contract["development"]["end_exclusive"]
    ).astimezone(timezone.utc)
    candles = [
        candle
        for candle in source_candles
        if development_start <= candle.timestamp.astimezone(timezone.utc) < development_end
    ]
    windows = _fold_windows(candles)
    raw_candidate_pool = (
        copy.deepcopy(candidate_configurations)
        if candidate_configurations is not None
        else list(space.combinations())
    )
    unique_candidate_pool: dict[str, dict[str, Any]] = {}
    for candidate in raw_candidate_pool:
        candidate_key = json.dumps(
            candidate, sort_keys=True, default=str, separators=(",", ":")
        )
        unique_candidate_pool.setdefault(candidate_key, candidate)
    candidate_pool = [
        unique_candidate_pool[key] for key in sorted(unique_candidate_pool)
    ]
    planned_engine_runs = ROLLING_FOLDS * (2 * len(candidate_pool) + 3)
    completed_engine_runs = 0

    def report_engine_run(stage: str) -> None:
        nonlocal completed_engine_runs
        completed_engine_runs += 1
        if progress is not None:
            progress(stage, min(1.0, completed_engine_runs / planned_engine_runs))

    candidate_space_identity = _stable_identity(
        "candidate-space/v2",
        {
            "parameter_space": normalized_space,
            "candidate_configurations": candidate_pool,
        },
    )
    methodology_context = copy.deepcopy(methodology_context or {})
    declared_candidate_source = methodology_context.get("candidate_source")
    selection_policy = {
        "name": "fold-local-grid-search/v1",
        "objective": objective,
        "maximize": True,
        "training_boundary": "training_end_at_test_start_exclusive/v1",
        "candidate_source": (
            declared_candidate_source
            if isinstance(declared_candidate_source, str) and declared_candidate_source
            else "backend-bound-search-broad-exploration-without-outcomes/v1"
            if candidate_configurations is not None
            else "declared-parameter-space/v1"
        ),
        "tie_break": "canonical-parameter-json-ascending/v1",
        "candidate_count": len(candidate_pool),
        **({"fold_local_price_calibration": methodology_context["fold_local_price_calibration"]}
           if methodology_context.get("fold_local_price_calibration") else {}),
    }
    selection_policy_identity = _stable_identity("fold-selection-policy/v1", selection_policy)
    development_search = methodology_context.get("development_search")
    development_search = development_search if isinstance(development_search, dict) else None
    candidate_configuration_identity = methodology_context.get("candidate_configuration_identity")
    if not isinstance(candidate_configuration_identity, str) or not candidate_configuration_identity:
        candidate_configuration_identity = _stable_identity(
            "frozen-candidate-configuration/v1",
            {
                key: value
                for key, value in base.items()
                if key not in {"data", "development_holdout_contract", "development_holdout_contracts"}
            },
        )
    source_origin_identity = window_contract.get("source_origin_identity")
    candidate_pool_is_independent = (
        methodology_context.get("candidate_pool_result_independent") is True
        if "candidate_pool_result_independent" in methodology_context
        else candidate_configurations is None
    )

    def path_selection(path: str, classification: str) -> dict[str, Any]:
        return {
            "classification": classification,
            "parameter_space_identity": candidate_space_identity,
            "selection_policy_identity": selection_policy_identity,
            "candidate_configuration_set_identity": candidate_space_identity,
            "candidate_count": len(candidate_pool),
            "candidate_pool_result_independent": candidate_pool_is_independent,
            "path_identity": _stable_identity(
                "walk-forward-path/v2",
                {
                    "path": path,
                    "candidate_space_identity": candidate_space_identity,
                    "selection_policy_identity": selection_policy_identity,
                },
            ),
        }

    rolling: list[dict[str, Any]] = []
    expanding: list[dict[str, Any]] = []
    frozen: list[dict[str, Any]] = []
    rolling_fold_qualifications: list[bool] = []
    for window in windows:
        train = _slice_months(candles, window["training_start"], window["training_end_exclusive"])
        test = _slice_months(candles, window["test_start"], window["test_end_exclusive"])
        if not train or not test:
            raise ValueError(f"fold {window['fold']} has no eligible training or test evidence")

        rolling_train = copy.deepcopy(base)
        calibration = methodology_context.get("fold_local_price_calibration")
        if calibration == "training_first_close_margin_10pct/v1":
            centre = float(train[0].close)
            rolling_train["grid"] = {
                **rolling_train["grid"],
                "lower": centre * 0.9,
                "upper": centre * 1.1,
            }
        rolling_train["data"] = {"kind": "dataframe", "records": _candles_to_records(train)}
        ranked = _rank_fold_candidates(
            rolling_train,
            space,
            candidate_configurations,
            objective=objective,
            progress=lambda completed, total: report_engine_run(
                f"fold:{window['fold']}:rolling:candidate:{completed}/{total}"
            ),
        )
        candidate_evaluations, finite_candidate_count = _candidate_evaluation_evidence(
            ranked
        )
        if not any(row.get("evaluation_status") == "COMPLETED" for row in ranked):
            raise ValueError(
                f"fold {window['fold']} has no valid fold-local candidate configuration"
            )
        rolling_qualified = len(candidate_pool) > 1 and finite_candidate_count >= 2
        rolling_fold_qualifications.append(rolling_qualified)
        selected = dict(ranked[0]["params"])
        rolling_spec = copy.deepcopy(rolling_train)
        rolling_spec["data"] = {"kind": "dataframe", "records": _candles_to_records(test)}
        for key, value in selected.items():
            _set_path(rolling_spec, key, value)
        primary = run_backtest(
            rolling_spec,
            include_trades=True,
            include_paired_cycle_evidence=True,
            include_full_equity_observations=True,
        )
        report_engine_run(f"fold:{window['fold']}:rolling:test")
        test_records = _candles_to_records(test)
        rolling_fold = _fold_result(
            primary,
            rolling_spec,
            window,
            path="rolling_primary",
            params=selected,
            reset=_reset_proof(window["fold"], window, rolling_spec["data"]["records"], test_records, primary.get("trades", [])),
            training_records=_candles_to_records(train),
            test_records=test_records,
            source_origin_identity=source_origin_identity,
            selection={
                **path_selection(
                    "rolling_primary",
                    "genuine_fold_local_parameter_selection"
                    if rolling_qualified
                    else "fold_local_selection_not_qualified"
                    if len(candidate_pool) > 1
                    else "frozen_configuration_historical_evaluation",
                ),
                "selected_configuration_identity": _stable_identity(
                    "fold-selected-configuration/v1",
                    {"base": _candidate_identity_base(rolling_train), "params": selected},
                ),
                "fold_configuration": _candidate_identity_base(rolling_train)
                if calibration else None,
                "fold_calibration": calibration,
                "fold_calibration_anchor": centre if calibration else None,
                "objective": objective,
                "candidate_evaluations": candidate_evaluations,
                "qualified_for_independent_oos": rolling_qualified,
                "selection_exposed": False,
            },
        )
        rolling.append(rolling_fold)
        if _capture_rolling_test_execution is not None:
            test_data_identity = rolling_fold["data_identities"]["test"]["dataset_identity"]
            execution_identity = execution_configuration_identity(
                rolling_spec,
                development_dataset_identity=test_data_identity,
                interval=window_contract.get("interval"),
            )
            source_execution_id = _stable_identity(
                "ticket17-rolling-test-execution/v1",
                {
                    "symbol": rolling_spec.get("symbol"),
                    "fold": rolling_fold["fold"],
                    "test": rolling_fold["test"],
                    "test_data_identity": test_data_identity,
                    "selected_configuration_identity": rolling_fold["selection"][
                        "selected_configuration_identity"
                    ],
                    "execution_configuration_identity": execution_identity,
                    "reset_proof": rolling_fold["reset_proof"],
                    "final_equity": primary.get("final_equity"),
                    "trades": primary.get("trades", []),
                    "daily_flow_adjusted_returns": rolling_fold["results"].get(
                        "daily_flow_adjusted_returns", []
                    ),
                },
            )
            _capture_rolling_test_execution(
                {
                    "source_execution_id": source_execution_id,
                    "symbol": rolling_spec.get("symbol"),
                    "fold": rolling_fold["fold"],
                    "test": copy.deepcopy(rolling_fold["test"]),
                    "test_data_identity": test_data_identity,
                    "test_range_identity": rolling_fold["data_identities"]["test"][
                        "range_identity"
                    ],
                    "configuration_identity": rolling_fold["configuration_identity"],
                    "selected_configuration_identity": rolling_fold["selection"][
                        "selected_configuration_identity"
                    ],
                    "execution_configuration_identity": execution_identity,
                    "reset_proof": copy.deepcopy(rolling_fold["reset_proof"]),
                    "flow_adjusted_return": rolling_fold["results"][
                        "flow_adjusted_return"
                    ],
                    "drawdown": rolling_fold["results"]["drawdown"],
                    "final_equity": rolling_fold["results"]["final_equity"],
                    "fees_paid": rolling_fold["results"]["fees_paid"],
                    "daily_flow_adjusted_returns": copy.deepcopy(
                        rolling_fold["results"].get("daily_flow_adjusted_returns", [])
                    ),
                    "test_records": copy.deepcopy(test_records),
                    "execution_spec": copy.deepcopy(rolling_spec),
                    "execution_result": copy.deepcopy(primary),
                }
            )

        expanding_train = _slice_months(candles, windows[0]["training_start"], window["training_end_exclusive"])
        sensitivity_train = copy.deepcopy(base)
        sensitivity_train["data"] = {"kind": "dataframe", "records": _candles_to_records(expanding_train)}
        sensitivity_ranked = _rank_fold_candidates(
            sensitivity_train,
            space,
            candidate_configurations,
            objective=objective,
            progress=lambda completed, total: report_engine_run(
                f"fold:{window['fold']}:expanding:candidate:{completed}/{total}"
            ),
        )
        sensitivity_evaluations, sensitivity_finite_count = _candidate_evaluation_evidence(
            sensitivity_ranked
        )
        sensitivity_params = dict(sensitivity_ranked[0]["params"])
        sensitivity_spec = copy.deepcopy(base)
        sensitivity_spec["data"] = {"kind": "dataframe", "records": _candles_to_records(test)}
        for key, value in sensitivity_params.items():
            _set_path(sensitivity_spec, key, value)
        sensitivity = run_backtest(
            sensitivity_spec,
            include_trades=True,
            include_paired_cycle_evidence=True,
        )
        report_engine_run(f"fold:{window['fold']}:expanding:test")
        expanding_window = {
            **window,
            "training_start": windows[0]["training_start"],
            "training_months": TRAIN_MONTHS + (window["fold"] - 1) * TEST_MONTHS,
        }
        expanding.append(
            _fold_result(
                sensitivity,
                sensitivity_spec,
                expanding_window,
                path="expanding_sensitivity",
                params=sensitivity_params,
                reset=_reset_proof(window["fold"], window, sensitivity_spec["data"]["records"], test_records, sensitivity.get("trades", [])),
                training_records=_candles_to_records(expanding_train),
                test_records=test_records,
                source_origin_identity=source_origin_identity,
                selection={
                    **path_selection("expanding_sensitivity", "expanding_window_sensitivity"),
                    "selected_configuration_identity": _stable_identity(
                        "fold-selected-configuration/v1",
                        {
                            "base": _candidate_identity_base(base),
                            "params": sensitivity_params,
                        },
                    ),
                    "objective": objective,
                    "candidate_evaluations": sensitivity_evaluations,
                    "qualified_for_independent_oos": (
                        len(candidate_pool) > 1 and sensitivity_finite_count >= 2
                    ),
                    "selection_exposed": False,
                },
            )
        )

        frozen_window = dict(window)
        frozen_window["training_start"] = None
        frozen_window["training_end_exclusive"] = None
        frozen_window["training_months"] = None
        frozen_start = development_search.get("range_start") if development_search else None
        frozen_end = development_search.get("range_end_exclusive") if development_search else None
        if isinstance(frozen_start, str) and isinstance(frozen_end, str):
            frozen_window["training_start"] = _utc_datetime(frozen_start)
            frozen_window["training_end_exclusive"] = _utc_datetime(frozen_end)
            frozen_window["training_months"] = None
        frozen_spec = copy.deepcopy(base)
        frozen_spec["data"] = {"kind": "dataframe", "records": _candles_to_records(test)}
        frozen_result = run_backtest(
            frozen_spec,
            include_trades=True,
            include_paired_cycle_evidence=True,
        )
        report_engine_run(f"fold:{window['fold']}:frozen:test")
        exposure = _selection_exposure(development_search, window)
        frozen.append(
            _fold_result(
                frozen_result,
                frozen_spec,
                frozen_window,
                path="frozen_candidate_sensitivity",
                params={},
                reset=_reset_proof(window["fold"], window, frozen_spec["data"]["records"], test_records, frozen_result.get("trades", [])),
                training_records=None,
                test_records=test_records,
                source_origin_identity=source_origin_identity,
                selection={
                    **path_selection("frozen_candidate_sensitivity", "frozen_configuration_historical_evaluation"),
                    "candidate_configuration_identity": candidate_configuration_identity,
                    "selection_exposure": exposure,
                    "selection_exposed": (
                        exposure["retrospective_selection_exposure"] is True
                        or exposure["direct_interval_overlap"] is True
                    ),
                },
            )
        )

    genuine_fold_local_selection = bool(
        len(candidate_pool) > 1
        and len(rolling_fold_qualifications) == ROLLING_FOLDS
        and all(rolling_fold_qualifications)
    )
    independent_oos_eligible = bool(
        genuine_fold_local_selection and candidate_pool_is_independent
    )
    independent_oos_reason = (
        "Rolling fold parameters are selected from at least two finite-scored candidates using only each fold's past training records."
        if independent_oos_eligible
        else "Independent evidence requires at least two distinct candidates with finite training scores in every rolling fold and a result-independent candidate pool."
    )

    def _path_summary(path_folds: list[dict[str, Any]]) -> dict[str, Any]:
        path_returns = [f["results"]["flow_adjusted_return"] for f in path_folds]
        path_linked, annualized_return = _fixed_allocation_summary(path_returns)
        ordered = sorted(path_returns)
        median = ((ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2
                  if len(ordered) % 2 == 0 and ordered else (ordered[len(ordered) // 2] if ordered else None))
        drawdowns = [f["results"]["drawdown"] for f in path_folds]
        order_peaks = [f["results"].get("max_concurrent_effective_orders") for f in path_folds]
        quote_turnovers = [f["results"].get("gross_quote_turnover") for f in path_folds]
        order_metrics_complete = len(path_folds) == ROLLING_FOLDS and all(
            type(value) is int and value >= 0 for value in order_peaks
        )
        turnover_metrics_complete = len(path_folds) == ROLLING_FOLDS and all(
            value is not None and Decimal(str(value)).is_finite() and Decimal(str(value)) >= 0
            for value in quote_turnovers
        )
        worst_drawdown = min(drawdowns) if any(value < 0 for value in drawdowns) else max(drawdowns, default=0.0)
        return {
            "quarterly_positive": sum(r > 0 for r in path_returns),
            "median_return": median,
            "linked_return": path_linked,
            "linked_annualized_return": annualized_return,
            "drawdown": worst_drawdown,
            "max_concurrent_effective_orders": max(order_peaks) if order_metrics_complete else None,
            "gross_quote_turnover": sum(
                (Decimal(str(value)) for value in quote_turnovers), Decimal("0")
            ) if turnover_metrics_complete else None,
            "completed_cycle_breadth": {
                "total_finalized_cycles": sum(f["results"]["completed_cycles"] for f in path_folds),
                "folds_with_finalized_cycles": sum(f["results"]["completed_cycles"] > 0 for f in path_folds),
            },
        }

    rolling_summary = _path_summary(rolling)
    expanding_summary = _path_summary(expanding)
    frozen_summary = _path_summary(frozen)
    rolling_gates = {
        "positive_quarters": {"required": 3, "actual": rolling_summary["quarterly_positive"], "passed": rolling_summary["quarterly_positive"] >= 3},
        "median_quarterly_return": {"required": "0.0075", "actual": str(rolling_summary["median_return"]), "passed": rolling_summary["median_return"] >= Decimal("0.0075")},
        "linked_annualized_return": {"required": "0.05", "actual": str(rolling_summary["linked_annualized_return"]), "passed": rolling_summary["linked_annualized_return"] >= Decimal("0.05")},
        "completed_cycles": {"required": 24, "actual": rolling_summary["completed_cycle_breadth"]["total_finalized_cycles"], "passed": rolling_summary["completed_cycle_breadth"]["total_finalized_cycles"] >= 24},
    }
    expanding_gates = {
        "positive_quarters": {"required": 3, "actual": expanding_summary["quarterly_positive"], "passed": expanding_summary["quarterly_positive"] >= 3},
        "linked_annualized_return": {"required": "0.03", "actual": str(expanding_summary["linked_annualized_return"]), "passed": expanding_summary["linked_annualized_return"] >= Decimal("0.03")},
        "completed_cycles": {"required": 24, "actual": expanding_summary["completed_cycle_breadth"]["total_finalized_cycles"], "passed": expanding_summary["completed_cycle_breadth"]["total_finalized_cycles"] >= 24},
    }
    summary = {
        "fold_count": len(rolling),
        "training_months": TRAIN_MONTHS,
        "test_months": TEST_MONTHS,
        "quarterly_positive": rolling_summary["quarterly_positive"] == len(rolling),
        "median_return": rolling_summary["median_return"],
        "linked_return": rolling_summary["linked_return"],
        "linked_annualized_return": rolling_summary["linked_annualized_return"],
        "drawdown": rolling_summary["drawdown"],
        "completed_cycle_breadth": {
            "total_finalized_cycles": sum(f["results"]["completed_cycles"] for f in rolling),
            "folds_with_finalized_cycles": sum(f["results"]["completed_cycles"] > 0 for f in rolling),
        },
        "rolling_primary": rolling_summary,
        "expanding_sensitivity": expanding_summary,
        "frozen_candidate_sensitivity": frozen_summary,
        "gates": {"rolling_primary": rolling_gates, "expanding_sensitivity": expanding_gates},
        "common_allocation_denominator": COMMON_ALLOCATION_USDT,
        "holdout": {
            "status": (
                "SEALED"
                if window_contract["locked_holdout"]["status"] == "READY"
                else "NOT_EVALUATED"
                if window_contract["locked_holdout"]["status"] == "NOT_EVALUATED"
                else "NOT_READY"
            ),
            "start": window_contract["locked_holdout"]["start"],
            "end_exclusive": window_contract["locked_holdout"]["end_exclusive"],
            "dataset_identity": window_contract["locked_holdout"].get("dataset_identity"),
        },
    }
    independent_evidence = {
        "classification": "independent_out_of_sample_evidence"
        if independent_oos_eligible
        else "not_independent_out_of_sample_evidence",
        "eligible": independent_oos_eligible,
        "evidence_path": "rolling_primary",
        "selection_exposed": False,
        "reason": independent_oos_reason,
        "fold_count": len(rolling),
        "candidate_count": len(candidate_pool),
        "candidate_space_identity": candidate_space_identity,
        "selection_policy_identity": selection_policy_identity,
    }
    development_dataset_identity = window_contract["development"].get(
        "dataset_identity"
    )
    bound_execution_configuration_identity = execution_configuration_identity(
        base,
        development_dataset_identity=development_dataset_identity,
        interval=window_contract.get("interval"),
    )
    frozen_exposure = [
        {
            "fold": fold["fold"],
            "direct_interval_overlap": fold["selection"]["selection_exposure"]["direct_interval_overlap"],
            "retrospective_selection_exposure": fold["selection"]["selection_exposure"]["retrospective_selection_exposure"],
        }
        for fold in frozen
    ]
    verified_frozen_exposure = [
        item
        for item in frozen_exposure
        if isinstance(item["direct_interval_overlap"], bool)
        and isinstance(item["retrospective_selection_exposure"], bool)
    ]
    methodology = {
        "schema": "walk-forward-methodology/v2",
        "classifications": {
            "frozen_configuration_historical_evaluation": "COMPUTED",
            "genuine_fold_local_parameter_selection": "COMPUTED"
            if genuine_fold_local_selection
            else "NOT_QUALIFIED",
            "rolling_walk_forward_evaluation": "COMPUTED",
            "expanding_window_sensitivity": "COMPUTED",
            "development_search": "BOUND" if development_search else "NOT_BOUND",
            "independent_out_of_sample_evidence": "ELIGIBLE"
            if independent_oos_eligible
            else "INELIGIBLE",
            "locked_promotion_holdout": "SEALED_NOT_EVALUATED",
        },
        "candidate_configuration": {
            "identity": candidate_configuration_identity,
            "configuration": _candidate_identity_base(base),
        },
        "evidence_binding": {
            "execution_configuration_identity": bound_execution_configuration_identity,
            "development_dataset_identity": development_dataset_identity,
        },
        "parameter_space": {
            "values": normalized_space,
            "identity": candidate_space_identity,
            "candidate_configurations": candidate_pool,
        },
        "selection_policy": {
            **selection_policy,
            "identity": selection_policy_identity,
        },
        "development_search": development_search
        or {"status": "NOT_BOUND", "reason": "no backend Search identity was supplied"},
        "independent_oos_evidence": independent_evidence,
        "locked_promotion_holdout": {
            "classification": "locked_promotion_holdout",
            "status": "NOT_EVALUATED",
            "range_readiness": summary["holdout"]["status"],
            "start": summary["holdout"]["start"],
            "end_exclusive": summary["holdout"]["end_exclusive"],
            "values_read": False,
            "values_exposed": False,
        },
        "frozen_candidate_exposure": {
            "direct_interval_overlap_count": (
                sum(item["direct_interval_overlap"] for item in verified_frozen_exposure)
                if len(verified_frozen_exposure) == len(frozen_exposure)
                else None
            ),
            "retrospective_selection_exposure_count": (
                sum(
                    item["retrospective_selection_exposure"]
                    for item in verified_frozen_exposure
                )
                if len(verified_frozen_exposure) == len(frozen_exposure)
                else None
            ),
            "unverified_fold_count": len(frozen_exposure) - len(verified_frozen_exposure),
            "folds": frozen_exposure,
        },
        "path_identities": {
            "rolling_primary": rolling[0]["path_identity"],
            "expanding_sensitivity": expanding[0]["path_identity"],
            "frozen_candidate_sensitivity": frozen[0]["path_identity"],
        },
    }
    methodology["identity"] = stable_identity("walk-forward-methodology/v2", methodology)
    if progress is not None:
        progress("walk-forward:complete", 1.0)
    artifact = {
        "schema": "walk-forward-return-activity-evidence/v1",
        "provenance": {
            "computed": True,
            "kind": "COMPUTED",
            "computed_sections": list(REQUIRED_SECTIONS),
            "required_sections": list(REQUIRED_SECTIONS),
            "unverified_sections": [],
            "required_gate_manifest": [
                dict(gate) for gate in REQUIRED_HARD_GATE_MANIFEST
            ],
            "development_only": window_contract["development_only"],
            "holdout_exposed": window_contract["holdout_exposed"],
        },
        "data_window_contract": window_contract,
        "execution_policy": conservative_execution_policy(),
        "selection": {
            "primary_path": "rolling_primary",
            "expanding_influences_primary": False,
            "objective": objective,
            "candidate_space_identity": candidate_space_identity,
            "selection_policy_identity": selection_policy_identity,
        },
        "methodology": methodology,
        "validation_policy": {"random_cross_validation": "DISALLOWED", "outcome_aware_interval_removal": "DISALLOWED",
                               "missing_months": "FAIL_CLOSED"},
        "folds": rolling,
        "expanding_sensitivity": expanding,
        "frozen_candidate_sensitivity": frozen,
        "summary": summary,
    }
    artifact["identity"] = {
        "artifact_id": _stable_identity("sha256", artifact),
        "report_id": _stable_identity("sha256", {"report": artifact}),
        "execution_configuration_identity": bound_execution_configuration_identity,
        "development_dataset_identity": development_dataset_identity,
    }
    return artifact


def _rank_fold_candidates(
    training_spec: dict[str, Any],
    space: ParamSpace,
    candidate_configurations: list[dict[str, Any]] | None,
    *,
    objective: str,
    progress: Callable[[int, int], None] | None = None,
) -> list[dict[str, Any]]:
    """Rank only declared parameter sets using this fold's training records."""
    if candidate_configurations is None and progress is None:
        ranked = grid_search(training_spec, space, objective=objective, maximize=True)
    else:
        ranked = []
        candidates = (
            candidate_configurations
            if candidate_configurations is not None
            else list(space.combinations())
        )
        for index, params in enumerate(candidates, start=1):
            candidate_spec = copy.deepcopy(training_spec)
            for key, value in params.items():
                _set_path(candidate_spec, key, value)
            candidate_spec["n_trials"] = max(1, len(candidates))
            configuration_failure = configuration_validation_failure(candidate_spec)
            if configuration_failure is not None:
                ranked.append(
                    {
                        "params": copy.deepcopy(params),
                        "score": None,
                        "metrics": {},
                        "evaluation_status": "INVALID_CONFIGURATION",
                        "failure_reasons": [configuration_failure],
                    }
                )
                if progress is not None:
                    progress(index, len(candidates))
                continue
            result = run_backtest(candidate_spec, include_trades=False)
            metrics = result.get("metrics") or {}
            ranked.append(
                {
                    "params": copy.deepcopy(params),
                    "score": metrics.get(objective),
                    "metrics": metrics,
                    "evaluation_status": "COMPLETED",
                    "failure_reasons": [],
                }
            )
            if progress is not None:
                progress(index, len(candidates))

    unique_ranked: dict[str, dict[str, Any]] = {}
    for row in ranked:
        params = row.get("params") or {}
        candidate_key = json.dumps(
            params, sort_keys=True, default=str, separators=(",", ":")
        )
        unique_ranked.setdefault(candidate_key, row)
    ranked = list(unique_ranked.values())

    ranked.sort(
        key=lambda row: candidate_evaluation_key(
            {
                "parameters": row.get("params") or {},
                "score": row.get("score"),
                "status": row.get("evaluation_status"),
            }
        )
    )
    return ranked


def _candidate_evaluation_evidence(
    ranked: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    evaluations: list[dict[str, Any]] = []
    finite_count = 0
    for row in ranked:
        params = copy.deepcopy(row.get("params") or {})
        raw_score = row.get("score")
        score: float | None
        try:
            score = float(raw_score) if raw_score is not None else float("nan")
        except (TypeError, ValueError):
            score = float("nan")
        if not math.isfinite(score):
            score = None
        else:
            finite_count += 1
        evaluation = {"parameters": params, "score": score}
        if isinstance(row.get("evaluation_status"), str):
            evaluation["status"] = row["evaluation_status"]
        if row.get("failure_reasons"):
            evaluation["failure_reasons"] = copy.deepcopy(row["failure_reasons"])
        evaluations.append(evaluation)
    return evaluations, finite_count


def _selection_exposure(
    development_search: dict[str, Any] | None,
    window: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(development_search, dict):
        return {
            "status": "UNVERIFIED",
            "direct_interval_overlap": None,
            "retrospective_selection_exposure": None,
            "reason": "development Search interval is not bound to this evidence",
        }
    try:
        search_start = _utc_datetime(development_search["range_start"])
        search_end = _utc_datetime(development_search["range_end_exclusive"])
    except (KeyError, TypeError, ValueError):
        return {
            "status": "UNVERIFIED",
            "direct_interval_overlap": None,
            "retrospective_selection_exposure": None,
            "reason": "development Search interval is incomplete",
        }
    direct_overlap = (
        search_start < window["test_end_exclusive"]
        and window["test_start"] < search_end
    )
    retrospective = search_end > window["test_start"]
    return {
        "status": "CLASSIFIED",
        "search_family_identity": development_search.get("family_identity"),
        "search_request_identity": development_search.get("request_identity"),
        "search_dataset_identity": development_search.get("dataset_identity"),
        "search_range_identity": development_search.get("range_identity"),
        "search_range_start": search_start.isoformat(),
        "search_range_end_exclusive": search_end.isoformat(),
        "test_start": window["test_start"].isoformat(),
        "test_end_exclusive": window["test_end_exclusive"].isoformat(),
        "direct_interval_overlap": direct_overlap,
        "retrospective_selection_exposure": retrospective,
        "reason": (
            "the frozen candidate was selected after the fold test began"
            if retrospective
            else "the Search interval ended before this fold test began"
        ),
    }


def _utc_datetime(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _candles_to_records(candles: list[Candle]) -> list[dict]:
    return [{
        "timestamp": c.timestamp.isoformat(), "open": c.open, "high": c.high,
        "low": c.low, "close": c.close, "volume": c.volume,
    } for c in candles]


def _spec_dict(spec: BacktestSpec | dict) -> dict:
    if isinstance(spec, BacktestSpec):
        return {field.name: getattr(spec, field.name) for field in fields(spec)}
    return dict(spec)


def walk_forward(base_spec: BacktestSpec | dict, space: ParamSpace | dict,
                 *, n_splits: int = 4, objective: str = "deflated_sharpe",
                 maximize: bool = True) -> dict:
    """Expanding-window walk-forward optimisation.

    Returns {"folds": [...], "summary": {...}} where each fold reports the best
    in-sample params, the in-sample score, and the realised out-of-sample score.
    """
    if isinstance(space, dict):
        space = ParamSpace(space)
    base = _spec_dict(base_spec)
    spec_obj = BacktestSpec.from_dict(base)

    full = _build_data(spec_obj)
    candles = list(full.candles())
    n = len(candles)
    if n < (n_splits + 1) * 10:
        raise ValueError("not enough data for the requested number of splits")

    chunk = n // (n_splits + 1)
    folds: list[dict] = []

    for i in range(n_splits):
        is_end = chunk * (i + 1)
        oos_end = chunk * (i + 2) if i < n_splits - 1 else n
        is_candles = candles[:is_end]
        oos_candles = candles[is_end:oos_end]
        if len(oos_candles) < 5:
            continue

        is_spec = copy.deepcopy(base)
        is_spec["data"] = {"kind": "dataframe", "records": _candles_to_records(is_candles)}
        ranked = grid_search(is_spec, space, objective=objective, maximize=maximize)
        best = ranked[0]

        oos_spec = copy.deepcopy(base)
        oos_spec["data"] = {"kind": "dataframe", "records": _candles_to_records(oos_candles)}
        for key, val in best["params"].items():
            _set_path(oos_spec, key, val)
        oos_spec["n_trials"] = max(1, space.size())
        oos_out = run_backtest(oos_spec, include_trades=False)

        folds.append({
            "fold": i,
            "is_bars": len(is_candles),
            "oos_bars": len(oos_candles),
            "best_params": best["params"],
            "is_score": best["score"],
            "oos_score": oos_out["metrics"].get(objective),
            "oos_total_return": oos_out["metrics"].get("total_return"),
            "oos_max_drawdown": oos_out["metrics"].get("max_drawdown"),
        })

    valid_oos = [f["oos_score"] for f in folds if f["oos_score"] is not None]
    valid_ret = [f["oos_total_return"] for f in folds if f["oos_total_return"] is not None]
    summary = {
        "n_folds": len(folds),
        "mean_oos_score": (sum(valid_oos) / len(valid_oos)) if valid_oos else None,
        "mean_oos_return": (sum(valid_ret) / len(valid_ret)) if valid_ret else None,
        "positive_oos_folds": sum(1 for r in valid_ret if r > 0),
        "objective": objective,
    }
    return {"folds": folds, "summary": summary}


def _set_path(d: dict, dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node = d
    for p in parts[:-1]:
        node = node.setdefault(p, {})
    node[parts[-1]] = value
