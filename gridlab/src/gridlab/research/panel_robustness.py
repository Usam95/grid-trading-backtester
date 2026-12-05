"""Computed Ticket 17 panel, regime, and adverse-execution evidence.

Every number this module reports is derived from a canonical engine execution.
There are three derivation paths, and no fourth:

1. **Direct engine output** — metrics and benchmarks returned by
   :func:`gridlab.api.facade.run_backtest`, or fold summaries returned by the
   canonical Ticket 16 :func:`~gridlab.research.walk_forward.walk_forward_evidence`.
2. **Attribution over real trades** — realized ``pnl`` bucketed by each trade's
   real ``closed_at`` timestamp. The engine downsamples ``equity_curve`` to 500
   points, so it cannot carry calendar attribution; the trade ledger can, and it
   is exact.
3. **Past-only classification** — regime labels from
   :mod:`gridlab.research.regime_classifiers`, which see only candles that
   closed strictly before the labelled month.

What this module must never do, and what its predecessor did do, is state a
literal constant as though it were a measurement. Where a value genuinely
cannot be computed the section is named in ``provenance.unverified_sections``
and ``provenance.computed`` is ``False``; it is never quietly defaulted.

A note on "computed" versus "complete". A cell of the regime grid may have no
observations because the market never entered that state during the declared
calendar. Determining that honestly *is* a computed result, so it does not make
the artifact fixture-backed. Calendar completeness is therefore reported and
gated separately, via ``regimes.coverage_complete``, rather than being folded
into ``provenance.computed``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from gridlab.api.facade import run_backtest
from gridlab.research.adverse_execution import (
    STRESS_NAMES,
    TRANSFORMS,
    _assumption_from_transform,
    assumption_of,
)
from gridlab.research.execution_policy import (
    conservative_execution_policy,
    normalize_research_spec,
)
from gridlab.research.execution_identity import execution_configuration_identity
from gridlab.research.development_holdout import (
    DERIVATION_POLICY,
    split_records,
    verify_pre_sliced_development,
    window_month_counts,
)
from gridlab.research.methodology import stable_identity
from gridlab.research.panel_constants import PANEL_SYMBOLS, REQUIRED_PANEL_SYMBOLS
from gridlab.research.regime_classifiers import (
    TrendParameters,
    VolatilityParameters,
    classify_trend,
    classify_volatility,
    realized_volatility,
)
from gridlab.research.walk_forward import (
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
    walk_forward_evidence,
)

PANEL_SIZE = 5
REGIME_TRENDS = ("DOWNTREND", "SIDEWAYS", "UPTREND")
REGIME_VOLATILITIES = ("LOW", "NORMAL", "HIGH")
ADAPTATION_STATES = ("RANGE_NORMAL", "RANGE_HIGH_VOLATILITY", "TREND_UP", "TREND_DOWN", "UNCERTAIN")
TICKET17_EVIDENCE_SCHEMA = "panel-regime-adverse-evidence/v3"
TICKET17_CONCENTRATION_EVIDENCE_SCHEMA = "ticket17-concentration-evidence/v1"
TICKET17_CONCENTRATION_GATE_ID = "ticket17-positive-regime-cell-net-result-share/v1"
TICKET17_METHODOLOGY_SCHEMA = "ticket118-panel-methodology/v3"
TICKET17_ROLLING_ATTRIBUTION_SCHEMA = "ticket17-rolling-test-attribution/v1"
TICKET17_REGIME_DAY_COVERAGE_SCHEMA = "ticket17-regime-day-coverage/v1"
QUALIFICATION_POLICY_ID = "candidate-qualification-policy/v1"
QUALIFICATION_TRACKS = ("symbol_specific", "cross_symbol_generalization")
MIN_PROPOSED_TREND_DAYS = 60
MIN_PROPOSED_VOLATILITY_DAYS = 60
MIN_PROPOSED_CELL_DAYS = 20
MIN_PANEL_CELL_SYMBOL_DAYS = 120
MIN_PANEL_CELL_SYMBOLS = 3
MIN_PANEL_CELL_FOLDS = 4

#: Derived from the canonical Ticket 16 fold geometry rather than guessed, so a
#: symbol is never declared panel-eligible on a calendar walk-forward rejects.
REQUIRED_MONTHS = window_month_counts(TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS)[1]


def _development_month_count() -> int:
    return window_month_counts(TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS)[0]


COMMON_ALLOCATION_USDT = 250.0
CONCENTRATION_LIMIT = 0.70
MAX_DRAWDOWN_LIMIT = -0.35
REQUIRED_POSITIVE_CELLS = 5

#: ``run_backtest`` caps the returned ledger. Attribution over a truncated
#: ledger would silently under-report later months, so it fails closed instead.
TRADE_LEDGER_LIMIT = 1000

#: Anything slower than this cannot honestly be called a synchronous request.
SYNCHRONOUS_BUDGET_SECONDS = 5.0

REQUIRED_SECTIONS = (
    "panel.symbol_results",
    "methodology",
    "rolling_test_attribution",
    "regimes.coverage",
    "regimes.cells",
    "adaptation",
    "economics",
    "diagnostics.whole_development_replay",
    "gates",
    "concentration",
    "stress",
    "invariants",
)
REQUIRED_INVARIANTS = (
    "accounting",
    "inventory",
    "cycles",
    "fees",
    "replay",
    "safety",
)
REQUIRED_HARD_GATE_MANIFEST = (
    {
        "name": "qualification_policy_identity",
        "path": "",
        "check": "qualification_policy_identity",
    },
    {
        "name": "selected_qualification_claim",
        "path": "methodology.qualification_claims",
        "check": "selected_qualification_claim",
    },
    {
        "name": "panel_breadth",
        "path": "panel.breadth_rule.passed",
        "check": "true",
        "claim_scope": "cross_symbol_generalization",
    },
    {
        "name": "independent_fold_local_panel_breadth",
        "path": "methodology.panel_candidate_eligibility.passed",
        "check": "true",
        "claim_scope": "cross_symbol_generalization",
    },
    {
        "name": "positive_regime_cells",
        "path": "gates.positive_regime_cells.passed",
        "check": "true",
    },
    {"name": "sideways_aggregate", "path": "gates.sideways_aggregate.passed", "check": "true"},
    {
        "name": "adverse_cells_within_risk",
        "path": "gates.adverse_cells_within_risk.passed",
        "check": "true",
    },
    {
        "name": "regime_coverage_gate",
        "path": "gates.regime_coverage_complete.passed",
        "check": "true",
    },
    {"name": "regime_coverage_complete", "path": "regimes.coverage_complete", "check": "true"},
    {
        "name": "panel_regime_day_coverage",
        "path": "gates.panel_regime_day_coverage.passed",
        "check": "true",
        "claim_scope": "cross_symbol_generalization",
    },
    {
        "name": "calendar_coverage_complete",
        "path": "regimes.calendar_coverage_complete",
        "check": "true",
    },
    {
        "name": "concentration",
        "gate_id": TICKET17_CONCENTRATION_GATE_ID,
        "path": "concentration",
        "check": "positive_regime_cell_concentration",
    },
    {
        "name": "adaptation_state_coverage",
        "path": "adaptation.states",
        "check": "named_values",
        "key": "state",
        "names": list(ADAPTATION_STATES),
        "field": "covered",
        "expected": True,
    },
    {"name": "downtrend_no_chase", "path": "adaptation.downtrend_no_chase.passed", "check": "true"},
    {
        "name": "uncertain_evidence_freeze",
        "path": "adaptation.uncertain_evidence_freeze.passed",
        "check": "true",
    },
    {
        "name": "adverse_stress_settings",
        "path": "stress.settings",
        "check": "named_fields",
        "key": "name",
        "names": list(STRESS_NAMES),
        "fields": {"changed_execution_path": True, "within_risk": True},
    },
    {
        "name": "every_stress_path_changed",
        "path": "stress.every_setting_changed_execution_path",
        "check": "true",
    },
    {
        "name": "combined_stress",
        "path": "stress.combined",
        "check": "fields",
        "fields": {"positive": True, "within_risk": True, "terminal_stop": False},
    },
    {
        "name": "invariants",
        "path": "invariants",
        "check": "children_passed",
        "names": list(REQUIRED_INVARIANTS),
    },
    {
        "name": "realized_paired_cycle_evidence",
        "path": "economics.positive_realized_paired_cycle_evidence",
        "check": "positive_paired_cycles",
    },
    {
        "name": "independent_fold_local_selection",
        "path": "methodology.independent_oos_evidence",
        "check": "independent_fold_local",
    },
    {"name": "computed_provenance", "path": "provenance", "check": "computed_provenance"},
)


def required_hard_gate_manifest_for(qualification_track: str) -> tuple[dict[str, Any], ...]:
    """Return the non-compensating Ticket 17 gates for one declared claim."""
    if qualification_track not in QUALIFICATION_TRACKS:
        raise ValueError(f"unsupported qualification track: {qualification_track!r}")
    return tuple(
        copy.deepcopy(gate)
        for gate in REQUIRED_HARD_GATE_MANIFEST
        if qualification_track == "cross_symbol_generalization"
        or gate.get("claim_scope") != "cross_symbol_generalization"
    )

Records = list[dict[str, Any]]
Month = tuple[int, int]


class EvidenceCancelled(RuntimeError):
    """Raised when a caller cancels a long-running evidence computation."""


def _identity(kind: str, value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return f"{kind}:sha256:{hashlib.sha256(raw).hexdigest()}"


def _parse(value: Any) -> datetime:
    if isinstance(value, datetime):
        stamp = value
    else:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _month_of(value: Any) -> Month:
    stamp = _parse(value)
    return stamp.year, stamp.month


def _records(base: dict[str, Any], symbol: str) -> Records:
    data = _series(base, symbol)
    if not isinstance(data, dict) or data.get("kind") != "dataframe":
        return []
    return [dict(row) for row in data.get("records", [])]


def _series(base: dict[str, Any], symbol: str) -> dict[str, Any] | None:
    panel = base.get("panel_data")
    data = panel.get(symbol) if isinstance(panel, dict) else None
    if data is None and symbol == str(base.get("symbol") or "").upper():
        data = base.get("data")
    return data if isinstance(data, dict) else None


def _series_dataset_identity(base: dict[str, Any], symbol: str, records: Records) -> str | None:
    series = _series(base, symbol) or {}
    identity = series.get("dataset_identity")
    if isinstance(identity, str) and identity:
        return identity
    return _identity("dataset/v1", {"symbol": symbol, "records": _candles(records)})


def _series_reason(base: dict[str, Any], symbol: str) -> str | None:
    series = _series(base, symbol) or {}
    reason = series.get("reason")
    return str(reason) if reason else None


def _series_calendar(base: dict[str, Any], symbol: str) -> dict[str, Any]:
    series = _series(base, symbol) or {}
    calendar = series.get("calendar")
    return dict(calendar) if isinstance(calendar, dict) else {}


def _development_panel_data(
    base: dict[str, Any], symbols: tuple[str, ...]
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Split each declared source series once before any Ticket 17 computation."""
    source_panel_data = base.get("panel_data") or {}
    panel_data = {
        symbol: dict(series) if isinstance(series, dict) else series
        for symbol, series in source_panel_data.items()
    }
    proposed = str(base.get("symbol") or "").upper()
    if (
        proposed not in panel_data
        and isinstance(base.get("data"), dict)
        and base["data"].get("records")
    ):
        panel_data[proposed] = dict(base["data"])
    panel_contract = base.get("panel_contract") or {}
    coverage_window = panel_contract.get("coverage_window") or {}
    contracts: dict[str, dict[str, Any]] = {}
    derivation_policy = str(
        panel_contract.get("contract_identity") or panel_contract.get("kind") or DERIVATION_POLICY
    )
    for symbol in symbols:
        series = panel_data.get(symbol)
        if not isinstance(series, dict):
            continue
        records = series.get("records")
        if not isinstance(records, list):
            records = []
        resampling = series.get("resampling") or {}
        source_start = (
            coverage_window.get("start") or resampling.get("window_start") or series.get("start")
        )
        source_end = (
            coverage_window.get("end_exclusive")
            or coverage_window.get("end")
            or resampling.get("window_end")
            or series.get("end_exclusive")
        )
        try:
            pre_sliced_contract = series.get("development_holdout_contract")
            if isinstance(pre_sliced_contract, dict):
                split = verify_pre_sliced_development(
                    records,
                    pre_sliced_contract,
                    training_months=TRAIN_MONTHS,
                    rolling_folds=ROLLING_FOLDS,
                    test_months=TEST_MONTHS,
                )
            else:
                if source_start is None and records:
                    source_start = records[0].get("timestamp")
                if source_start is None:
                    raise ValueError("panel source start is missing")
                split = split_records(
                    records,
                    training_months=TRAIN_MONTHS,
                    rolling_folds=ROLLING_FOLDS,
                    test_months=TEST_MONTHS,
                    source_start=source_start,
                    source_end=source_end,
                    source_origin_identity=(
                        series.get("source_dataset_id") or series.get("source_dataset_identity")
                    ),
                    source_dataset_identity=series.get("dataset_identity"),
                    symbol=symbol,
                    interval=str(
                        resampling.get("target_interval") or series.get("interval") or "unknown"
                    ),
                    derivation_policy=derivation_policy,
                    calendar=series.get("calendar")
                    if isinstance(series.get("calendar"), dict)
                    else None,
                )
        except ValueError as exc:
            series["records"] = []
            series["status"] = "INSUFFICIENT_COVERAGE"
            series["reason"] = str(series.get("reason") or exc)
            continue

        contract = split.contract
        if isinstance(pre_sliced_contract, dict):
            contract["source"]["records_scope"] = "development_only"
        contracts[symbol] = contract
        development = contract["development"]
        original_calendar = series.get("calendar")
        calendar = dict(original_calendar) if isinstance(original_calendar, dict) else {}
        calendar["missing_bucket_starts"] = list(development["missing_buckets"])
        calendar["coverage_complete"] = bool(development["calendar_complete"])
        calendar["coverage_note"] = (
            "development calendar is complete"
            if development["calendar_complete"]
            else "development calendar contains missing bucket(s)"
        )
        series["records"] = [dict(record) for record in split.development_records]
        series["dataset_identity"] = development["dataset_identity"]
        series["range_identity"] = development["range_identity"]
        series["calendar"] = calendar
        series["development_holdout_contract"] = contract
        if development["status"] != "READY":
            series["status"] = "INSUFFICIENT_COVERAGE"
            series["reason"] = "development range is incomplete; missing calendar months: " + (
                ", ".join(development["missing_months"]) or "verified coverage is incomplete"
            )

    base["panel_data"] = panel_data
    if proposed in panel_data:
        base["data"] = panel_data[proposed]
    base["development_holdout_contracts"] = contracts
    return panel_data, contracts


def _candles(records: Records) -> Records:
    fields = ("timestamp", "open", "high", "low", "close", "volume")
    return [{key: row[key] for key in fields if key in row} for row in records]


#: Relative half-width applied when a symbol's grid bounds must be derived from
#: its own price instead of reused verbatim from the caller's declared grid.
_AUTO_GRID_MARGIN = 0.1


def _spec_for(base: dict[str, Any], symbol: str, records: Records) -> dict[str, Any]:
    spec = copy.deepcopy(base)
    spec.pop("panel_data", None)
    spec.pop("panel_space", None)
    spec.pop("panel_candidate_configurations", None)
    spec.pop("panel_fold_selection_contract", None)
    spec.pop("development_holdout_contracts", None)
    spec.pop("development_holdout_contract", None)
    base_symbol = str(base.get("symbol") or "").upper()
    spec["symbol"] = symbol
    spec["initial_cash"] = float(base.get("initial_cash") or COMMON_ALLOCATION_USDT)
    panel_contract = base.get("panel_contract")
    panel_contract = panel_contract if isinstance(panel_contract, dict) else {}
    asset_metadata = panel_contract.get("asset_metadata")
    asset_metadata = asset_metadata if isinstance(asset_metadata, dict) else {}
    symbol_assets = asset_metadata.get(symbol.upper())
    if not isinstance(symbol_assets, dict) and symbol.upper() == base_symbol:
        symbol_assets = {
            "base_asset": base.get("base_asset"),
            "quote_asset": base.get("quote_asset"),
        }
    symbol_assets = symbol_assets if isinstance(symbol_assets, dict) else {}
    base_asset = symbol_assets.get("base_asset")
    quote_asset = symbol_assets.get("quote_asset")
    normalized_base_asset = base_asset.strip().upper() if isinstance(base_asset, str) else None
    normalized_quote_asset = quote_asset.strip().upper() if isinstance(quote_asset, str) else None
    assets_admitted = (
        bool(normalized_base_asset)
        and bool(normalized_quote_asset)
        and normalized_base_asset != normalized_quote_asset
        and symbol.upper() == f"{normalized_base_asset}{normalized_quote_asset}"
    )
    if assets_admitted:
        assert normalized_base_asset is not None
        assert normalized_quote_asset is not None
        spec["base_asset"] = normalized_base_asset
        spec["quote_asset"] = normalized_quote_asset
    else:
        # A panel symbol's accounting identities must come from its admitted
        # dataset. Do not carry the proposed symbol's assets or infer from its
        # display symbol when those facts are missing.
        spec.pop("base_asset", None)
        spec.pop("quote_asset", None)
    spec["data"] = {
        "kind": "dataframe",
        "records": _candles(records),
        "symbol_metadata": {
            "base_asset": base_asset,
            "quote_asset": quote_asset,
            "asset_identity_status": "admitted" if assets_admitted else "unavailable",
        },
    }
    declared_grid = spec.get("grid")
    # A caller-declared static grid's ``lower``/``upper`` are calibrated to the
    # *proposed* symbol's own unit price (e.g. thousands of EUR for BTCEUR).
    # Reusing that same absolute-price grid verbatim for a different, far
    # cheaper panel symbol (e.g. sub-1-EUR XRPEUR/ADAEUR) leaves every rung
    # priced orders of magnitude away from that symbol's real market, and the
    # static stop-loss/take-profit levels derived from it
    # (``StopTakeExit.stop_take_prices`` == ``plan.lower``/``plan.upper``
    # scaled by ``stop_loss_frac``/``take_profit_frac``) end up detached from
    # the traded range too — triggering on the very first bar and filling at
    # that stale, absurd level instead of anywhere near the real price. That
    # produced the implausible multi-thousand-x per-fold returns tracked by
    # Ticket 51. Every symbol other than the one the grid was declared for
    # must therefore get its own price-scaled bounds; only non-price grid
    # parameters (levels, spacing, direction, stop/take fractions, ...) are
    # inherited from the declared grid.
    needs_price_scaled_bounds = not declared_grid or symbol.upper() != base_symbol
    if needs_price_scaled_bounds:
        closes = [float(row["close"]) for row in records if "close" in row]
        centre = closes[0] if closes else 100.0
        rescaled_grid = dict(declared_grid) if declared_grid else {"levels": 8}
        rescaled_grid["lower"] = centre * (1.0 - _AUTO_GRID_MARGIN)
        rescaled_grid["upper"] = centre * (1.0 + _AUTO_GRID_MARGIN)
        spec["grid"] = rescaled_grid
    return spec


def _execution_identity(spec: dict[str, Any]) -> str:
    """Identity of the assumptions that decide *how* orders fill, not what data."""
    return execution_configuration_identity(
        spec,
        development_dataset_identity=None,
    )


def _configuration_identity(spec: dict[str, Any]) -> str:
    without_data = {
        key: value
        for key, value in spec.items()
        if key not in {"data", "development_holdout_contract", "development_holdout_contracts"}
    }
    return _identity("configuration/v1", without_data)


def _run(spec: dict[str, Any], *, include_paired_cycle_evidence: bool = False) -> dict[str, Any]:
    return run_backtest(
        spec,
        include_trades=True,
        include_paired_cycle_evidence=include_paired_cycle_evidence,
    )


def _metric(out: dict[str, Any], name: str, default: float = 0.0) -> float:
    value = (out.get("metrics") or {}).get(name, default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _trades(out: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for t in (out.get("trades") or []) if t.get("closed_at")]


def _ledger_truncated(out: dict[str, Any]) -> bool:
    return len(out.get("trades") or []) >= TRADE_LEDGER_LIMIT


def _monthly_realized(trades: list[dict[str, Any]]) -> dict[Month, float]:
    """Bucket realized PnL by the real close timestamp of each completed cycle."""
    buckets: dict[Month, float] = {}
    for trade in trades:
        month = _month_of(trade["closed_at"])
        buckets[month] = buckets.get(month, 0.0) + float(trade.get("pnl", 0.0) or 0.0)
    return buckets


def _adaptation_state(label: tuple[str | None, str | None]) -> str:
    trend, volatility = label
    if trend is None or volatility is None:
        return "UNCERTAIN"
    if trend == "UPTREND":
        return "TREND_UP"
    if trend == "DOWNTREND":
        return "TREND_DOWN"
    if volatility == "HIGH":
        return "RANGE_HIGH_VOLATILITY"
    return "RANGE_NORMAL"


def _rolling_test_day_observations(
    executions_by_symbol: dict[str, list[dict[str, Any]]],
    labels_by_symbol: dict[str, dict[Month, tuple[str | None, str | None]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Count only distinct, observed, classified UTC dates from rolling tests.

    Training records are deliberately not accepted as a separate input. They
    can influence the past-only monthly classifier labels, but only records
    carried by a canonical rolling test execution can add coverage.
    """
    observed: dict[tuple[str, str], dict[str, Any]] = {}
    first_records: dict[tuple[str, str], dict[str, Any]] = {}
    duplicates: dict[tuple[str, str], dict[str, Any]] = {}
    unclassified: set[tuple[str, str]] = set()
    for symbol in sorted(executions_by_symbol):
        labels = labels_by_symbol.get(symbol, {})
        for execution in sorted(
            executions_by_symbol[symbol], key=lambda item: int(item.get("fold", 0))
        ):
            test = execution.get("test")
            if not isinstance(test, dict):
                raise ValueError("rolling test execution has no exact test boundary")
            start = _parse(test.get("start"))
            end = _parse(test.get("end_exclusive"))
            if end <= start:
                raise ValueError("rolling test execution has an invalid test interval")
            fold = int(execution.get("fold", 0))
            records = execution.get("test_records")
            if not isinstance(records, list):
                raise ValueError("rolling test execution has no exact test records")
            for record in records:
                if not isinstance(record, dict) or record.get("timestamp") is None:
                    raise ValueError("rolling test execution contains a malformed candle")
                timestamp = _parse(record["timestamp"])
                if not start <= timestamp < end:
                    raise ValueError(
                        "rolling test candle falls outside its declared test interval"
                    )
                day = timestamp.date().isoformat()
                key = (symbol, day)
                previous = first_records.get(key)
                if previous is not None:
                    duplicate = duplicates.setdefault(key, previous)
                    duplicate.setdefault("duplicate_folds", [previous["fold"]])
                    if fold not in duplicate["duplicate_folds"]:
                        duplicate["duplicate_folds"].append(fold)
                    continue
                first_records[key] = {
                    "symbol": symbol,
                    "date": day,
                    "fold": fold,
                    "source_execution_id": execution.get("source_execution_id"),
                }
                label = labels.get((timestamp.year, timestamp.month))
                classified = (
                    isinstance(label, tuple) and len(label) == 2 and None not in label
                )
                if not classified:
                    unclassified.add(key)
                    label = (None, None)
                trend, volatility = label
                observed[key] = {
                    "symbol": symbol,
                    "date": day,
                    "fold": fold,
                    "trend": trend,
                    "volatility": volatility,
                    "cell": f"{trend}:{volatility}" if classified else None,
                    "adaptation_state": _adaptation_state(label),
                    "classified": classified,
                    "source_execution_id": execution.get("source_execution_id"),
                }
    return (
        [observed[key] for key in sorted(observed)],
        [duplicates[key] for key in sorted(duplicates)],
        len(unclassified),
    )


def _rolling_regime_day_coverage(
    observations: list[dict[str, Any]],
    *,
    proposed_symbol: str,
    panel_symbols: tuple[str, ...],
) -> dict[str, Any]:
    observations = [item for item in observations if item.get("classified") is True]
    proposed = [item for item in observations if item["symbol"] == proposed_symbol]
    proposed_trends = {
        trend: sum(item["trend"] == trend for item in proposed)
        for trend in REGIME_TRENDS
    }
    proposed_volatility = {
        volatility: sum(item["volatility"] == volatility for item in proposed)
        for volatility in REGIME_VOLATILITIES
    }
    proposed_cells: list[dict[str, Any]] = []
    panel_cells: list[dict[str, Any]] = []
    panel_symbol_set = set(panel_symbols)
    for trend in REGIME_TRENDS:
        for volatility in REGIME_VOLATILITIES:
            cell_name = f"{trend}:{volatility}"
            proposed_days = [item for item in proposed if item["cell"] == cell_name]
            proposed_folds = sorted({item["fold"] for item in proposed_days})
            proposed_cells.append(
                {
                    "cell": cell_name,
                    "trend": trend,
                    "volatility": volatility,
                    "classified_days": len(proposed_days),
                    "required_days": MIN_PROPOSED_CELL_DAYS,
                    "folds": proposed_folds,
                    "source_execution_ids": sorted(
                        {
                            item["source_execution_id"]
                            for item in proposed_days
                            if item.get("source_execution_id")
                        }
                    ),
                    "passed": len(proposed_days) >= MIN_PROPOSED_CELL_DAYS,
                }
            )
            panel_days = [
                item
                for item in observations
                if item["symbol"] in panel_symbol_set and item["cell"] == cell_name
            ]
            panel_symbols_observed = sorted({item["symbol"] for item in panel_days})
            panel_folds = sorted({item["fold"] for item in panel_days})
            panel_cells.append(
                {
                    "cell": cell_name,
                    "trend": trend,
                    "volatility": volatility,
                    "symbol_days": len(panel_days),
                    "required_symbol_days": MIN_PANEL_CELL_SYMBOL_DAYS,
                    "symbols": panel_symbols_observed,
                    "symbol_count": len(panel_symbols_observed),
                    "required_symbols": MIN_PANEL_CELL_SYMBOLS,
                    "folds": panel_folds,
                    "fold_count": len(panel_folds),
                    "required_folds": MIN_PANEL_CELL_FOLDS,
                    "source_execution_ids": sorted(
                        {
                            item["source_execution_id"]
                            for item in panel_days
                            if item.get("source_execution_id")
                        }
                    ),
                    "passed": (
                        len(panel_days) >= MIN_PANEL_CELL_SYMBOL_DAYS
                        and len(panel_symbols_observed) >= MIN_PANEL_CELL_SYMBOLS
                        and len(panel_folds) >= MIN_PANEL_CELL_FOLDS
                    ),
                }
            )
    trend_rows = [
        {
            "class": trend,
            "classified_days": proposed_trends[trend],
            "required_days": MIN_PROPOSED_TREND_DAYS,
            "passed": proposed_trends[trend] >= MIN_PROPOSED_TREND_DAYS,
        }
        for trend in REGIME_TRENDS
    ]
    volatility_rows = [
        {
            "class": volatility,
            "classified_days": proposed_volatility[volatility],
            "required_days": MIN_PROPOSED_VOLATILITY_DAYS,
            "passed": proposed_volatility[volatility] >= MIN_PROPOSED_VOLATILITY_DAYS,
        }
        for volatility in REGIME_VOLATILITIES
    ]
    proposed_passed = (
        all(item["passed"] for item in trend_rows)
        and all(item["passed"] for item in volatility_rows)
        and all(item["passed"] for item in proposed_cells)
    )
    panel_passed = all(item["passed"] for item in panel_cells)
    return {
        "schema": TICKET17_REGIME_DAY_COVERAGE_SCHEMA,
        "counting_unit": "distinct observed classified UTC dates",
        "training_days_counted": False,
        "zero_exposure_dates_counted": True,
        "source_gaps_counted": False,
        "unclassified_dates_counted": False,
        "stress_reruns_counted": False,
        "proposed_symbol": {
            "symbol": proposed_symbol,
            "trend_classes": trend_rows,
            "volatility_classes": volatility_rows,
            "cells": proposed_cells,
            "passed": proposed_passed,
        },
        "panel": {
            "symbols": sorted(panel_symbol_set),
            "cells": panel_cells,
            "passed": panel_passed,
        },
    }


def _rolling_test_attribution_contract(
    executions_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    proposed_symbol: str,
    verified_symbols: set[str],
) -> tuple[dict[str, Any], list[str]]:
    source_executions: list[dict[str, Any]] = []
    errors: list[str] = []
    for symbol in sorted(executions_by_symbol):
        executions = sorted(
            executions_by_symbol[symbol], key=lambda item: int(item.get("fold", 0))
        )
        folds = [item.get("fold") for item in executions]
        if symbol in verified_symbols and folds != list(range(1, ROLLING_FOLDS + 1)):
            errors.append(
                f"{symbol} does not expose exactly {ROLLING_FOLDS} canonical rolling test executions"
            )
        intervals: list[tuple[datetime, datetime]] = []
        for execution in executions:
            test = execution.get("test")
            reset = execution.get("reset_proof")
            required_strings = (
                "source_execution_id",
                "test_data_identity",
                "test_range_identity",
                "selected_configuration_identity",
                "execution_configuration_identity",
            )
            if any(
                not isinstance(execution.get(field), str) or not execution[field]
                for field in required_strings
            ):
                errors.append(f"{symbol} fold {execution.get('fold')} has incomplete identities")
                continue
            if not isinstance(test, dict) or not isinstance(reset, dict):
                errors.append(f"{symbol} fold {execution.get('fold')} lacks test or reset evidence")
                continue
            if (
                reset.get("reset_performed") is not True
                or reset.get("state_empty_before_training") is not True
                or reset.get("cross_fold_state_carried") is not False
            ):
                errors.append(f"{symbol} fold {execution.get('fold')} lacks an independent reset proof")
            try:
                start = _parse(test.get("start"))
                end = _parse(test.get("end_exclusive"))
            except (TypeError, ValueError):
                errors.append(f"{symbol} fold {execution.get('fold')} has invalid test boundaries")
                continue
            if end <= start:
                errors.append(f"{symbol} fold {execution.get('fold')} has invalid test boundaries")
                continue
            intervals.append((start, end))
            source_executions.append(
                {
                    "symbol": symbol,
                    "fold": execution.get("fold"),
                    "source_execution_id": execution["source_execution_id"],
                    "test_data_identity": execution["test_data_identity"],
                    "test_range_identity": execution["test_range_identity"],
                    "configuration_identity": execution.get("configuration_identity"),
                    "selected_configuration_identity": execution[
                        "selected_configuration_identity"
                    ],
                    "execution_configuration_identity": execution[
                        "execution_configuration_identity"
                    ],
                    "reset_proof": copy.deepcopy(reset),
                    "test": copy.deepcopy(test),
                }
            )
        for prior, current in zip(intervals, intervals[1:]):
            if current[0] < prior[1]:
                errors.append(f"{symbol} rolling test intervals overlap")
    proposed_folds = sorted(
        item["fold"] for item in source_executions if item["symbol"] == proposed_symbol
    )
    if proposed_folds != list(range(1, ROLLING_FOLDS + 1)):
        errors.append("proposed symbol is missing one or more rolling test executions")
    return (
        {
            "schema": TICKET17_ROLLING_ATTRIBUTION_SCHEMA,
            "scope": "development_rolling_primary_test_folds",
            "primary_path": "rolling_primary",
            "fold_count": ROLLING_FOLDS,
            "holdout_exposed": False,
            "training_use": [
                "causal_classifier_warmup",
                "fold_local_configuration_selection",
            ],
            "training_contributes_to_economic_results": False,
            "coverage_schema": TICKET17_REGIME_DAY_COVERAGE_SCHEMA,
            "source_execution_count": len(source_executions),
            "source_executions": source_executions,
        },
        errors,
    )


def _drawdown_of(sequence: list[float]) -> float:
    """Worst peak-to-trough decline of a cumulative realized-PnL path.

    Returned as a negative fraction of the peak so it is directly comparable
    with the engine's own ``max_drawdown`` sign convention.
    """
    peak = 0.0
    cumulative = 0.0
    worst = 0.0
    for value in sequence:
        cumulative += value
        peak = max(peak, cumulative)
        if peak > 0:
            worst = min(worst, (cumulative - peak) / peak)
    return worst


def _observed_months(records: Records) -> list[Month]:
    return sorted({_month_of(row["timestamp"]) for row in records if row.get("timestamp")})


def _monthly_closes(records: Records) -> dict[Month, list[float]]:
    buckets: dict[Month, list[float]] = {}
    for row in sorted(records, key=lambda item: str(item.get("timestamp"))):
        if "close" not in row or not row.get("timestamp"):
            continue
        buckets.setdefault(_month_of(row["timestamp"]), []).append(float(row["close"]))
    return buckets


def label_months(
    records: Records,
    *,
    trend_parameters: TrendParameters | None = None,
    volatility_parameters: VolatilityParameters | None = None,
) -> dict[Month, tuple[str | None, str | None]]:
    """Label every observed month using only closes that precede it.

    The history handed to each classifier is rebuilt month by month, so a
    month's label can never move when later candles arrive. This is the
    property :func:`test_ticket17_regime_labels_are_past_only` proves by
    appending future candles and re-labelling.
    """
    trend_parameters = trend_parameters or TrendParameters()
    volatility_parameters = volatility_parameters or VolatilityParameters()
    monthly = _monthly_closes(records)
    history: list[float] = []
    volatility_history: list[float] = []
    labels: dict[Month, tuple[str | None, str | None]] = {}
    for month in sorted(monthly):
        labels[month] = (
            classify_trend(history, trend_parameters),
            classify_volatility(history, volatility_history, volatility_parameters),
        )
        for close in monthly[month]:
            history.append(close)
            observed = realized_volatility(history, volatility_parameters.window)
            if observed is not None:
                volatility_history.append(observed)
    return labels


def _panel_symbol_result(
    base: dict[str, Any],
    symbol: str,
    records: Records,
    space: dict[str, Any],
    *,
    progress: Callable[[str, float], None] | None = None,
    execution_sink: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run the real Ticket 16 machinery for one panel symbol, or fail closed."""
    if not records:
        reason = _series_reason(base, symbol) or "no declared candles for this panel symbol"
        return {
            "symbol": symbol,
            "status": "INSUFFICIENT_COVERAGE",
            "reason": reason,
            "calendar_months": 0,
            "required_months": _development_month_count(),
            "rolling_passed": False,
            "expanding_passed": False,
            "flow_adjusted_return": None,
        }

    months = _observed_months(records)
    spec = _spec_for(base, symbol, records)
    symbol_metadata = (spec.get("data") or {}).get("symbol_metadata") or {}
    if symbol_metadata.get("asset_identity_status") != "admitted":
        return {
            "symbol": symbol,
            "status": "UNVERIFIED_ASSET_IDENTITY",
            "reason": "authoritative base/quote asset identity is missing or invalid for this panel symbol",
            "calendar_months": len(months),
            "required_months": _development_month_count(),
            "rolling_passed": False,
            "expanding_passed": False,
            "flow_adjusted_return": None,
        }
    result: dict[str, Any] = {
        "symbol": symbol,
        "calendar_months": len(months),
        "required_months": _development_month_count(),
        "calendar_coverage": f"{months[0][0]}-{months[0][1]:02d}..{months[-1][0]}-{months[-1][1]:02d}",
        "dataset_identity": _series_dataset_identity(base, symbol, records),
        "configuration_identity": _configuration_identity(spec),
        "execution_configuration_identity": _execution_identity(spec),
    }

    if len(months) < _development_month_count():
        result.update(
            status="INSUFFICIENT_COVERAGE",
            reason=(
                f"{len(months)} verified months is below the {_development_month_count()} "
                "development months the canonical walk-forward fold geometry requires"
            ),
            rolling_passed=False,
            expanding_passed=False,
            flow_adjusted_return=None,
        )
        return result

    try:
        contract = (base.get("development_holdout_contracts") or {}).get(symbol)
        if isinstance(contract, dict):
            spec["development_holdout_contract"] = _development_only_walk_forward_contract(contract)
        fold_selection = base.get("panel_fold_selection_contract")
        fold_selection = fold_selection if isinstance(fold_selection, dict) else None
        candidate_configurations = base.get("panel_candidate_configurations")
        candidate_configurations = (
            candidate_configurations
            if isinstance(candidate_configurations, list)
            and len(candidate_configurations) >= 2
            and (fold_selection or {}).get("candidate_pool_result_independent") is True
            else None
        )
        methodology_context: dict[str, Any] = (
            {"fold_local_price_calibration": "training_first_close_margin_10pct/v1"}
            if not base.get("grid") or symbol.upper() != str(base.get("symbol") or "").upper()
            else {}
        )
        if fold_selection is not None:
            methodology_context.update(
                {
                    "candidate_configuration_identity": fold_selection.get(
                        "candidate_configuration_identity"
                    ),
                    "candidate_pool_result_independent": fold_selection.get(
                        "candidate_pool_result_independent"
                    ),
                    "development_search": {
                        "classification": "development_search",
                        "family_identity": fold_selection.get("search_family_identity"),
                        "request_identity": fold_selection.get("search_request_identity"),
                        "dataset_identity": fold_selection.get("search_dataset_identity"),
                        "range_identity": fold_selection.get("search_range_identity"),
                        "range_start": fold_selection.get("search_range_start"),
                        "range_end_exclusive": fold_selection.get("search_range_end_exclusive"),
                        "parameter_space_identity": fold_selection.get("parameter_space_identity"),
                        "candidate_configurations_identity": fold_selection.get(
                            "candidate_configurations_identity"
                        ),
                        "candidate_pool_source": fold_selection.get("candidate_pool_source"),
                    },
                    "candidate_source": fold_selection.get("candidate_pool_source"),
                }
            )
        evidence = walk_forward_evidence(
            spec,
            space,
            candidate_configurations=candidate_configurations,
            methodology_context=methodology_context,
            progress=progress,
            _capture_rolling_test_execution=execution_sink,
        )
    except (ValueError, KeyError) as exc:
        # Recorded, never swallowed: an unexplained gap must be visible.
        result.update(
            status="INSUFFICIENT_COVERAGE",
            reason=f"walk-forward rejected this symbol: {exc}",
            rolling_passed=False,
            expanding_passed=False,
            flow_adjusted_return=None,
        )
        return result

    summary = evidence["summary"]
    rolling = summary["rolling_primary"]
    expanding = summary["expanding_sensitivity"]
    rolling_return = float(rolling["linked_return"])
    expanding_return = float(expanding["linked_return"])
    rolling_drawdown = float(rolling.get("drawdown", 0.0) or 0.0)
    gates = summary.get("gates", {}).get("rolling_primary", {})
    cycles = int(rolling.get("completed_cycle_breadth", {}).get("total_finalized_cycles", 0) or 0)
    window_contract = evidence["data_window_contract"]
    development = window_contract["development"]
    walk_forward_gates = summary.get("gates", {})

    def gate_failures(path: str) -> list[str]:
        path_gates = walk_forward_gates.get(path, {})
        return [
            f"{name}: required {gate.get('required')}, actual {gate.get('actual')}"
            for name, gate in path_gates.items()
            if isinstance(gate, dict) and gate.get("passed") is False
        ]

    walk_forward = {
        "schema": "walk-forward-evidence-projection/v1",
        "source_artifact_schema": evidence["schema"],
        "identity": evidence["identity"],
        "data_window_contract": window_contract,
        "provenance": {
            "computed": evidence["provenance"]["computed"],
            "kind": evidence["provenance"]["kind"],
            "development_only": evidence["provenance"]["development_only"],
            "holdout_exposed": evidence["provenance"]["holdout_exposed"],
        },
        "development": {
            "dataset_identity": development.get("dataset_identity"),
            "start": development["start"],
            "end_exclusive": development["end_exclusive"],
        },
        "selection": evidence["selection"],
        "methodology": evidence["methodology"],
        "summary": {
            "rolling_primary": rolling,
            "expanding_sensitivity": expanding,
            "gates": walk_forward_gates,
            "holdout": summary.get("holdout"),
            "common_allocation_denominator": summary["common_allocation_denominator"],
        },
        "rolling_primary": {
            "summary": rolling,
            "gates": walk_forward_gates.get("rolling_primary", {}),
            "failure_reasons": gate_failures("rolling_primary"),
            "folds": evidence["folds"],
        },
        "expanding_sensitivity": {
            "summary": expanding,
            "gates": walk_forward_gates.get("expanding_sensitivity", {}),
            "failure_reasons": gate_failures("expanding_sensitivity"),
            "folds": evidence["expanding_sensitivity"],
        },
        "frozen_candidate_sensitivity": {
            "summary": summary.get("frozen_candidate_sensitivity", {}),
            "folds": evidence["frozen_candidate_sensitivity"],
            "classification": "frozen_configuration_historical_evaluation",
        },
    }

    result.update(
        status="VERIFIED",
        rolling_positive_folds=int(rolling["quarterly_positive"]),
        expanding_positive_folds=int(expanding["quarterly_positive"]),
        total_folds=ROLLING_FOLDS,
        rolling_passed=bool(gates) and bool(all(gate.get("passed") for gate in gates.values())),
        expanding_passed=bool(expanding_return > 0),
        flow_adjusted_return=rolling_return,
        expanding_return=expanding_return,
        max_drawdown=rolling_drawdown,
        completed_cycles=cycles,
        walk_forward=walk_forward,
    )
    return result


def _panel_methodology(
    base: dict[str, Any],
    symbol_results: list[dict[str, Any]],
    canonical_panel_symbols: tuple[str, ...],
    proposed_symbol: str,
    data_window_contracts: dict[str, dict[str, Any]],
    qualification_track: str,
    qualification_policy_id: str,
) -> dict[str, Any]:
    """Aggregate per-symbol methodology without reclassifying backend evidence."""
    fold_contract = base.get("panel_fold_selection_contract")
    fold_contract = fold_contract if isinstance(fold_contract, dict) else None
    symbols: list[dict[str, Any]] = []
    for symbol_result in symbol_results:
        walk_forward = symbol_result.get("walk_forward")
        walk_forward = walk_forward if isinstance(walk_forward, dict) else {}
        method = walk_forward.get("methodology")
        method = method if isinstance(method, dict) else {}
        independent = method.get("independent_oos_evidence")
        independent = independent if isinstance(independent, dict) else {}
        symbols.append(
            {
                "symbol": symbol_result.get("symbol"),
                "classification": independent.get("classification")
                or "not_independent_out_of_sample_evidence",
                "eligible": independent.get("eligible") is True,
                "reason": independent.get("reason")
                or symbol_result.get("reason")
                or "walk-forward methodology is unavailable for this symbol",
                "walk_forward_artifact_identity": (walk_forward.get("identity") or {}).get(
                    "artifact_id"
                ),
                "candidate_space_identity": independent.get("candidate_space_identity"),
                "selection_policy_identity": independent.get("selection_policy_identity"),
            }
        )
    by_symbol = {item["symbol"]: item for item in symbols}
    eligible_count = sum(
        by_symbol.get(symbol, {}).get("eligible") is True for symbol in canonical_panel_symbols
    )
    proposed_eligible = by_symbol.get(proposed_symbol, {}).get("eligible") is True
    eligible = eligible_count >= REQUIRED_PANEL_SYMBOLS and proposed_eligible
    if eligible:
        reason = (
            "The proposed symbol and the required panel breadth have computed rolling folds "
            "with distinct candidates selected from past-only training data."
        )
    else:
        missing = [
            item["symbol"]
            for item in symbols
            if item.get("eligible") is not True and item.get("symbol") in canonical_panel_symbols
        ]
        reason = (
            f"Independent fold-local evidence requires {REQUIRED_PANEL_SYMBOLS} eligible "
            f"panel symbols and an eligible proposed symbol; {eligible_count} panel symbols "
            f"and proposed={proposed_eligible} qualify."
        )
        if missing:
            reason += " Ineligible symbols: " + ", ".join(missing) + "."
    economic_symbols = {
        str(item.get("symbol"))
        for item in symbol_results
        if item.get("rolling_passed") is True and item.get("expanding_passed") is True
    }
    independent_symbols = {
        str(item.get("symbol")) for item in symbols if item.get("eligible") is True
    }
    joint_panel_symbols = [
        symbol
        for symbol in PANEL_SYMBOLS
        if symbol in economic_symbols and symbol in independent_symbols
    ]
    joint_proposed = proposed_symbol in economic_symbols and proposed_symbol in independent_symbols
    candidate_eligible = len(joint_panel_symbols) >= REQUIRED_PANEL_SYMBOLS and joint_proposed
    candidate_reason = (
        "The proposed symbol and required panel breadth pass both independent fold-local "
        "selection and the existing rolling/expanding economic gates."
        if candidate_eligible
        else (
            f"Candidate handoff requires {REQUIRED_PANEL_SYMBOLS} canonical symbols and the "
            f"proposed symbol to pass both independent fold-local selection and the existing "
            f"rolling/expanding economic gates; {len(joint_panel_symbols)} panel symbols and "
            f"proposed={joint_proposed} qualify."
        )
    )
    search_exposure = None
    if fold_contract is not None:
        search_exposure = {
            "classification": "development_search",
            "family_identity": fold_contract.get("search_family_identity"),
            "request_identity": fold_contract.get("search_request_identity"),
            "dataset_identity": fold_contract.get("search_dataset_identity"),
            "range_identity": fold_contract.get("search_range_identity"),
            "range_start": fold_contract.get("search_range_start"),
            "range_end_exclusive": fold_contract.get("search_range_end_exclusive"),
            "parameter_space_identity": fold_contract.get("parameter_space_identity"),
            "candidate_configurations_identity": fold_contract.get(
                "candidate_configurations_identity"
            ),
            "candidate_pool_source": fold_contract.get("candidate_pool_source"),
            "candidate_configuration_identity": fold_contract.get(
                "candidate_configuration_identity"
            ),
            "search_results_used_for_fold_candidate_pool": False,
        }
    proposed_contract = data_window_contracts.get(proposed_symbol) or {}
    locked_holdout = proposed_contract.get("locked_holdout") or {}
    proposed_development = proposed_contract.get("development") or {}
    symbol_specific_eligible = proposed_eligible and proposed_symbol in economic_symbols
    proposed_spec = _spec_for(base, proposed_symbol, _records(base, proposed_symbol))
    bound_execution_configuration_identity = execution_configuration_identity(
        proposed_spec,
        development_dataset_identity=proposed_development.get("dataset_identity"),
        interval=proposed_contract.get("interval"),
    )
    methodology = {
        "schema": TICKET17_METHODOLOGY_SCHEMA,
        "classifications": {
            "frozen_configuration_historical_evaluation": "COMPUTED"
            if any(item.get("walk_forward_artifact_identity") for item in symbols)
            else "NOT_COMPUTED",
            "genuine_fold_local_parameter_selection": "COMPUTED" if eligible else "NOT_QUALIFIED",
            "rolling_walk_forward_evaluation": "COMPUTED"
            if any(item.get("walk_forward_artifact_identity") for item in symbols)
            else "NOT_COMPUTED",
            "expanding_window_sensitivity": "COMPUTED"
            if any(item.get("walk_forward_artifact_identity") for item in symbols)
            else "NOT_COMPUTED",
            "development_search": "BOUND" if search_exposure else "NOT_BOUND",
            "independent_out_of_sample_evidence": "ELIGIBLE" if eligible else "INELIGIBLE",
            "locked_promotion_holdout": "SEALED_NOT_EVALUATED",
        },
        "primary_regime_evidence": {
            "scope": "development_rolling_primary_test_folds",
            "training_contributes_to_economic_results": False,
            "attribution_schema": TICKET17_ROLLING_ATTRIBUTION_SCHEMA,
            "coverage_schema": TICKET17_REGIME_DAY_COVERAGE_SCHEMA,
            "holdout_exposed": False,
        },
        "independent_oos_evidence": {
            "classification": "independent_out_of_sample_evidence"
            if eligible
            else "not_independent_out_of_sample_evidence",
            "eligible": eligible,
            "evidence_path": "rolling_primary",
            "selection_exposed": False if eligible else None,
            "reason": reason,
            "required_symbol_count": REQUIRED_PANEL_SYMBOLS,
            "eligible_symbol_count": eligible_count,
            "proposed_symbol": proposed_symbol,
            "proposed_symbol_eligible": proposed_eligible,
        },
        "panel_candidate_eligibility": {
            "classification": "independent_fold_local_and_economic_panel_breadth",
            "passed": candidate_eligible,
            "required_symbol_count": REQUIRED_PANEL_SYMBOLS,
            "eligible_symbol_count": len(joint_panel_symbols),
            "eligible_symbols": joint_panel_symbols,
            "proposed_symbol": proposed_symbol,
            "proposed_symbol_eligible": joint_proposed,
            "reason": candidate_reason,
        },
        "qualification_claims": {
            "policy_id": qualification_policy_id,
            "selected_track": qualification_track,
            "symbol_specific": {
                "classification": (
                    "symbol_specific_qualification"
                    if symbol_specific_eligible
                    else "not_symbol_specific_qualified"
                ),
                "proposed_symbol": proposed_symbol,
                "independent_fold_local": proposed_eligible,
                "rolling_and_expanding_economics": proposed_symbol in economic_symbols,
                "eligible": symbol_specific_eligible,
                "reason": (
                    "The proposed symbol passes its own rolling-fold selection and economic gates."
                    if symbol_specific_eligible
                    else "The proposed symbol must pass its own rolling-fold selection and rolling/expanding economic gates."
                ),
            },
            "cross_symbol_generalization": {
                "classification": (
                    "selection_procedure_cross_symbol_generalization"
                    if candidate_eligible
                    else "cross_symbol_generalization_not_qualified"
                ),
                "claim_scope": "selection_procedure_not_frozen_configuration_transfer",
                "required_symbol_count": REQUIRED_PANEL_SYMBOLS,
                "eligible_symbol_count": len(joint_panel_symbols),
                "eligible_symbols": joint_panel_symbols,
                "proposed_symbol": proposed_symbol,
                "eligible": candidate_eligible,
                "reason": candidate_reason,
            },
            "reserved_dates_support_unseen_holdout_claim": False,
        },
        "candidate_configuration_identity": (
            fold_contract.get("candidate_configuration_identity") if fold_contract else None
        ),
        "evidence_binding": {
            "execution_configuration_identity": bound_execution_configuration_identity,
            "development_dataset_identity": proposed_development.get("dataset_identity"),
        },
        "development_search": search_exposure
        or {"status": "NOT_BOUND", "reason": "no backend Search identity was supplied"},
        "symbol_results": symbols,
        "frozen_candidate_exposure": {
            item["symbol"]: (
                next(
                    (
                        result.get("walk_forward", {})
                        .get("methodology", {})
                        .get("frozen_candidate_exposure")
                        for result in symbol_results
                        if result.get("symbol") == item["symbol"]
                        and isinstance(result.get("walk_forward"), dict)
                    ),
                    None,
                )
            )
            for item in symbols
        },
        "locked_promotion_holdout": {
            "classification": "locked_promotion_holdout",
            "status": locked_holdout.get("status", "NOT_EVALUATED"),
            "start": locked_holdout.get("start"),
            "end_exclusive": locked_holdout.get("end_exclusive"),
            "values_read": False,
            "values_exposed": False,
        },
    }
    methodology["identity"] = stable_identity(TICKET17_METHODOLOGY_SCHEMA, methodology)
    return methodology


def _execution_budget(
    symbol_results: list[dict[str, Any]],
    *,
    space: dict[str, Any],
    candidate_configurations: Any,
    candidate_pool_result_independent: bool,
    primary_path_executed: bool,
) -> dict[str, Any]:
    """Report the canonical run count added by fold-local candidate scoring."""
    if (
        candidate_pool_result_independent
        and isinstance(candidate_configurations, list)
        and len(candidate_configurations) >= 2
    ):
        candidate_count = len(candidate_configurations)
    else:
        domain_sizes = [
            len(values) for values in space.values() if isinstance(values, list) and values
        ]
        candidate_count = math.prod(domain_sizes) if domain_sizes else 1
    walk_forward_runs = sum(1 for item in symbol_results if item.get("status") == "VERIFIED")
    candidate_evaluation_runs = walk_forward_runs * ROLLING_FOLDS * 2 * candidate_count
    fold_test_runs = walk_forward_runs * ROLLING_FOLDS * 3
    producer_runs = (
        1 + ROLLING_FOLDS * (1 + len(STRESS_NAMES))
        if primary_path_executed
        else 0
    )
    return {
        "fold_candidate_evaluation_runs": candidate_evaluation_runs,
        "fold_candidate_count": candidate_count,
        "candidate_pool_result_independent": candidate_pool_result_independent,
        "fold_test_evaluation_runs": fold_test_runs,
        "producer_evaluation_runs": producer_runs,
        "engine_runs": candidate_evaluation_runs + fold_test_runs + producer_runs,
        "walk_forward_runs": walk_forward_runs,
        "rolling_test_execution_capture": True,
        "supports_progress_and_cancellation": True,
    }


def _development_only_walk_forward_contract(
    contract: dict[str, Any],
) -> dict[str, Any]:
    """Keep fold identities bound to development inputs alone.

    The panel contract may retain source-window and holdout identities for
    separate audit, but the walk-forward producer receives only development
    candles. Do not copy holdout-derived identities or coverage facts into its
    embedded artifact.
    """
    result = copy.deepcopy(contract)
    development = result.get("development")
    development = development if isinstance(development, dict) else {}
    development_identity = development.get("dataset_identity")
    development_range = development.get("range_identity")
    development_sequence = development.get("sequence_identity")
    locked = result.get("locked_holdout")
    locked = locked if isinstance(locked, dict) else {}
    result["locked_holdout"] = {
        key: locked[key]
        for key in ("start", "end_exclusive", "required_months", "archive_status")
        if key in locked
    }
    result["locked_holdout"].update(
        status="NOT_EVALUATED",
        values_read=False,
        values_exposed=False,
    )
    result["source_dataset_identity"] = development_identity
    result["source_sequence_identity"] = development_sequence
    source = result.get("source")
    source = source if isinstance(source, dict) else {}
    result["source"] = {
        key: source[key] for key in ("start", "end_exclusive", "range_identity") if key in source
    }
    result["source"].update(
        dataset_identity=development_identity,
        sequence_identity=development_sequence,
        records_scope="development_only",
    )
    result["development_snapshot"] = {
        "start": development.get("start"),
        "end_exclusive": development.get("end_exclusive"),
        "dataset_identity": development_identity,
        "range_identity": development_range,
        "sequence_identity": development_sequence,
    }
    result["holdout_exposed"] = False
    return result


def _regime_cells(
    observations: list[dict[str, Any]],
    coverage: dict[str, Any],
    monthly_pnl: dict[Month, float],
    net_pnl_by_day: dict[str, float],
    initial_cash: float,
    proposed_symbol: str,
) -> list[dict[str, Any]]:
    """Attribute only canonical rolling test executions to the nine cells."""
    cells: list[dict[str, Any]] = []
    coverage_by_cell = {
        item["cell"]: item for item in coverage["proposed_symbol"]["cells"]
    }
    for trend in REGIME_TRENDS:
        for volatility in REGIME_VOLATILITIES:
            name = f"{trend}:{volatility}"
            cell_observations = [
                item
                for item in observations
                if item.get("classified") is True
                and item["symbol"] == proposed_symbol
                and item["cell"] == name
            ]
            days = sorted({item["date"] for item in cell_observations})
            months = sorted({_month_of(day) for day in days})
            series = [monthly_pnl.get(month, 0.0) for month in months]
            realized = sum(series)
            net = sum(net_pnl_by_day.get(day, 0.0) for day in days)
            coverage_item = coverage_by_cell[name]
            enough_days = len(days) >= MIN_PROPOSED_CELL_DAYS
            cells.append(
                {
                    "cell": name,
                    "scope": "development_rolling_primary_test_folds",
                    "trend": trend,
                    "volatility": volatility,
                    "status": "VERIFIED" if enough_days else "INSUFFICIENT_COVERAGE",
                    "reason": None
                    if enough_days
                    else (
                        f"{len(days)} distinct classified rolling test days; "
                        f"{MIN_PROPOSED_CELL_DAYS} required"
                    ),
                    "calendar_months": len(months),
                    "calendar_days": len(days),
                    "required_days": MIN_PROPOSED_CELL_DAYS,
                    "months": [f"{year}-{month:02d}" for year, month in months],
                    "folds": sorted({item["fold"] for item in cell_observations}),
                    "source_execution_ids": sorted(
                        {
                            item["source_execution_id"]
                            for item in cell_observations
                            if item.get("source_execution_id")
                        }
                    ),
                    "realized_pnl": realized,
                    "realized_only_flow_adjusted_return": realized / initial_cash,
                    "net_pnl": net,
                    "net_flow_adjusted_return": net / initial_cash,
                    "net_minus_realized_pnl": net - realized,
                    "attribution_basis": "realized_completed_cycle_pnl_by_close_month",
                    "flow_adjusted_return": (
                        realized / initial_cash if enough_days else None
                    ),
                    "risk": {
                        "max_drawdown": _drawdown_of(series) if enough_days else None
                    },
                    "coverage_passed": coverage_item["passed"],
                }
            )
    return cells


def _positive_regime_cell_concentration(
    cells: list[dict[str, Any]],
    *,
    quote_asset: str | None,
    source_execution_ids: list[str],
    diagnostics: dict[str, Any],
) -> dict[str, Any]:
    """Measure positive net-result concentration across the nine regime cells.

    The historical symbol/month shares are carried as diagnostics only. The
    gate's numerator and denominator use each rolling-test cell's ``net_pnl``
    in the proposed symbol's quote asset; realized-only attribution is a
    separate measure and must not be substituted here.
    """
    result: dict[str, Any] = {
        "schema": TICKET17_CONCENTRATION_EVIDENCE_SCHEMA,
        "gate_id": TICKET17_CONCENTRATION_GATE_ID,
        "scope": "development_rolling_primary_test_folds",
        "metric": "positive_regime_cell_net_pnl_share",
        "units": {
            "net_result": quote_asset,
            "share": "fraction",
        },
        "numerator": 0.0,
        "denominator": 0.0,
        "share": None,
        "accepted_limit": CONCENTRATION_LIMIT,
        "positive_cell_results": [],
        "source_execution_ids": sorted(set(source_execution_ids)),
        "status": "INSUFFICIENT_POSITIVE_RESULT",
        "passed": False,
        "reason": None,
        "diagnostics": copy.deepcopy(diagnostics),
    }

    expected_cells = {
        f"{trend}:{volatility}"
        for trend in REGIME_TRENDS
        for volatility in REGIME_VOLATILITIES
    }
    by_name: dict[str, Decimal] = {}
    for cell in cells:
        name = cell.get("cell") if isinstance(cell, dict) else None
        raw_result = cell.get("net_pnl") if isinstance(cell, dict) else None
        if (
            not isinstance(name, str)
            or name not in expected_cells
            or name in by_name
            or isinstance(raw_result, bool)
            or not isinstance(raw_result, (int, float, Decimal))
        ):
            result["reason"] = "one or more regime cells have missing or invalid net-result evidence"
            return result
        try:
            net_result = Decimal(str(raw_result))
        except (InvalidOperation, ValueError):
            result["reason"] = "one or more regime cells have missing or invalid net-result evidence"
            return result
        if not net_result.is_finite():
            result["reason"] = "one or more regime cells have non-finite net-result evidence"
            return result
        by_name[name] = net_result

    if set(by_name) != expected_cells:
        result["reason"] = "all nine regime cells are required to evaluate concentration"
        return result
    if not isinstance(quote_asset, str) or not quote_asset.strip():
        result["reason"] = "the proposed symbol quote asset is unavailable, so result units cannot be verified"
        return result

    positive = [
        (name, value)
        for name, value in by_name.items()
        if value > Decimal(0)
    ]
    denominator = sum((value for _, value in positive), Decimal(0))
    result["denominator"] = float(denominator)
    result["positive_cell_results"] = [
        {
            "cell": name,
            "net_pnl": float(value),
            "source_execution_ids": sorted(
                set(
                    next(
                        item.get("source_execution_ids", [])
                        for item in cells
                        if item.get("cell") == name
                    )
                )
            ),
        }
        for name, value in positive
    ]
    if denominator <= Decimal(0):
        result["reason"] = "no regime cell has a strictly positive net result"
        return result

    numerator = max(value for _, value in positive)
    share = numerator / denominator
    result.update(
        {
            "numerator": float(numerator),
            "share": float(share),
            "status": "PASSED"
            if numerator * Decimal(100) <= denominator * Decimal(70)
            else "FAILED",
            "passed": numerator * Decimal(100) <= denominator * Decimal(70),
            "reason": None
            if numerator * Decimal(100) <= denominator * Decimal(70)
            else "one regime cell exceeds 70% of the sum of strictly positive regime-cell net results",
        }
    )
    return result


def _adaptation(
    labels: dict[Month, tuple[str | None, str | None]],
    monthly_pnl: dict[Month, float],
    trades: list[dict[str, Any]],
    grid: dict[str, Any],
    initial_cash: float,
    *,
    observations: list[dict[str, Any]],
    source_execution_ids: list[str],
) -> dict[str, Any]:
    """Observed market states and the two behavioural claims that are checkable.

    These are *analytical* states derived from realized evidence, kept
    deliberately distinct from the nine regime cells above. The engine under
    test is a static grid with no runtime adaptor, so the claims checked here
    are exactly the ones a static grid can be held to: it must not buy below the
    band it declared, and it must not open exposure in months it could not yet
    classify.
    """
    state_of: dict[Month, str] = {}
    for month, (trend, volatility) in labels.items():
        state_of[month] = _adaptation_state((trend, volatility))

    states = []
    for state in ADAPTATION_STATES:
        months = sorted(month for month, value in state_of.items() if value == state)
        realized = sum(monthly_pnl.get(month, 0.0) for month in months)
        state_days = [
            item for item in observations if item["adaptation_state"] == state
        ]
        states.append(
            {
                "state": state,
                "covered": bool(months),
                "calendar_months": len(months),
                "calendar_days": len({item["date"] for item in state_days}),
                "source_execution_ids": sorted(
                    {
                        item["source_execution_id"]
                        for item in state_days
                        if item.get("source_execution_id")
                    }
                ),
                "realized_pnl": realized if months else None,
                "flow_adjusted_return": (realized / initial_cash) if months else None,
            }
        )

    lower = float(grid.get("lower", 0.0) or 0.0)
    downtrend_months = {month for month, value in state_of.items() if value == "TREND_DOWN"}
    chasing = [
        trade
        for trade in trades
        if _month_of(trade.get("opened_at") or trade["closed_at"]) in downtrend_months
        and float(trade.get("entry_price", 0.0) or 0.0) < lower
    ]
    uncertain_months = {month for month, value in state_of.items() if value == "UNCERTAIN"}
    opened_while_uncertain = [
        trade
        for trade in trades
        if _month_of(trade.get("opened_at") or trade["closed_at"]) in uncertain_months
    ]

    return {
        "scope": "development_rolling_primary_test_folds",
        "source_execution_ids": source_execution_ids,
        "training_economic_results_included": False,
        "states": states,
        "downtrend_no_chase": {
            "rule": "no entry may fill below the declared grid lower bound during a TREND_DOWN month",
            "exposure_increasing_buys": len(chasing),
            "passed": not chasing,
        },
        "uncertain_evidence_freeze": {
            "rule": "no cycle may open in a month with insufficient history to classify",
            "new_exposure_intents": len(opened_while_uncertain),
            "passed": not opened_while_uncertain,
        },
        "states_are_separate_from_regime_cells": True,
    }


def _invariants(
    out: dict[str, Any], spec: dict[str, Any], trades: list[dict[str, Any]]
) -> dict[str, Any]:
    """Check each invariant against the real ledger, so each one can fail."""
    replay = _run(copy.deepcopy(spec))
    return {
        "accounting": {
            "checked": "final equity is finite and non-negative",
            "passed": _metric(out, "final_equity", -1.0) >= 0.0,
        },
        "inventory": {
            "checked": "every completed cycle has a strictly positive quantity",
            "passed": all(float(t.get("qty", 0.0) or 0.0) > 0 for t in trades),
        },
        "cycles": {
            "checked": "every completed cycle has both an entry and an exit price",
            "passed": all(t.get("entry_price") and t.get("exit_price") for t in trades),
        },
        "fees": {
            "checked": "net pnl never exceeds gross pnl, so fees only ever subtract",
            "passed": all(
                float(t.get("pnl", 0.0) or 0.0) <= float(t.get("gross_pnl", 0.0) or 0.0) + 1e-9
                for t in trades
            ),
        },
        "replay": {
            "checked": "re-running the identical spec reproduces the identical result",
            "passed": _metric(replay, "total_return") == _metric(out, "total_return"),
        },
        "safety": {
            "checked": "the run did not terminate in liquidation",
            "passed": not bool(out.get("liquidated", False)),
        },
    }


def _stress(
    spec: dict[str, Any],
    records: Records,
    baseline: dict[str, Any],
    *,
    progress: Callable[[str, float], None] | None = None,
) -> list[dict[str, Any]]:
    """Re-run the engine once per adverse setting over transformed inputs."""
    baseline_return = _metric(baseline, "total_return")
    baseline_identity = _execution_identity(spec)
    items: list[dict[str, Any]] = []
    for index, name in enumerate(STRESS_NAMES):
        if progress is not None:
            progress(f"stress:{name}", index / max(len(STRESS_NAMES), 1))
        stressed_spec, stressed_records = TRANSFORMS[name](spec, records)
        stressed_spec = copy.deepcopy(stressed_spec)
        stressed_spec["data"] = {"kind": "dataframe", "records": _candles(stressed_records)}
        out = _run(stressed_spec)
        result = _metric(out, "total_return")
        drawdown = _metric(out, "max_drawdown")
        identity = _execution_identity(stressed_spec)
        inputs_changed = _candles(stressed_records) != _candles(records)
        assumption = _assumption_from_transform(name, stressed_spec, records, stressed_records)
        items.append(
            {
                "name": name,
                "assumption": assumption,
                "execution_configuration_identity": identity,
                "changed_execution_configuration": identity != baseline_identity,
                "changed_replay_inputs": inputs_changed,
                "changed_execution_path": identity != baseline_identity or inputs_changed,
                # Whether the outcome actually moved is a property of this
                # dataset, not of the setting. Reported, never assumed.
                "changed_result": result != baseline_return,
                "baseline_result": baseline_return,
                "result": result,
                "drawdown": drawdown,
                "within_risk": drawdown > MAX_DRAWDOWN_LIMIT,
                "terminal_stop": bool(out.get("liquidated", False)),
                "completed_cycles": len(_trades(out)),
            }
        )
    return items


def _aggregate_rolling_stress(
    fold_stresses: list[dict[str, Any]],
) -> dict[str, Any]:
    """Keep every adverse replay fold-local and summarize without compounding."""
    settings: list[dict[str, Any]] = []
    for name in STRESS_NAMES:
        rows = [
            setting
            for fold in fold_stresses
            for setting in fold.get("settings", [])
            if setting.get("name") == name
        ]
        identities = [
            row.get("execution_configuration_identity")
            for row in rows
            if row.get("execution_configuration_identity")
        ]
        results = [float(row["result"]) for row in rows if row.get("result") is not None]
        baseline_results = [
            float(row["baseline_result"])
            for row in rows
            if row.get("baseline_result") is not None
        ]
        drawdowns = [
            float(row["drawdown"]) for row in rows if row.get("drawdown") is not None
        ]
        settings.append(
            {
                "name": name,
                "assumption": rows[0].get("assumption") if rows else None,
                "assumptions_by_fold": [
                    {"fold": fold["fold"], "assumption": setting.get("assumption")}
                    for fold in fold_stresses
                    for setting in fold.get("settings", [])
                    if setting.get("name") == name
                ],
                "execution_configuration_identity": _identity(
                    "ticket17-rolling-stress-configurations/v1", identities
                )
                if identities
                else None,
                "changed_execution_configuration": bool(rows)
                and all(row.get("changed_execution_configuration") is True for row in rows),
                "changed_replay_inputs": bool(rows)
                and all(row.get("changed_replay_inputs") is True for row in rows),
                "changed_execution_path": bool(rows)
                and len(rows) == len(fold_stresses)
                and all(row.get("changed_execution_path") is True for row in rows),
                "changed_result": any(row.get("changed_result") is True for row in rows),
                "baseline_result": sum(baseline_results) if rows else None,
                "result": sum(results) if rows else None,
                "drawdown": min(drawdowns) if drawdowns else None,
                "within_risk": bool(rows)
                and len(rows) == len(fold_stresses)
                and all(row.get("within_risk") is True for row in rows),
                "terminal_stop": any(row.get("terminal_stop") is True for row in rows),
                "completed_cycles": sum(
                    int(row.get("completed_cycles", 0) or 0) for row in rows
                ),
                "source_execution_ids": [fold.get("source_execution_id") for fold in fold_stresses],
                "folds": [
                    {
                        "fold": fold.get("fold"),
                        "source_execution_id": fold.get("source_execution_id"),
                        **setting,
                    }
                    for fold in fold_stresses
                    for setting in fold.get("settings", [])
                    if setting.get("name") == name
                ],
            }
        )
    inert = [item["name"] for item in settings if not item["changed_execution_path"]]
    ineffective = [item["name"] for item in settings if not item["changed_result"]]
    combined = next(item for item in settings if item["name"] == "combined")
    return {
        "scope": "development_rolling_primary_test_folds",
        "folds": fold_stresses,
        "settings": settings,
        "every_setting_changed_execution_path": not inert,
        "settings_without_execution_change": inert,
        "settings_without_result_change": ineffective,
        "combined": {
            "positive": (combined["result"] or 0.0) > 0.0,
            "flow_adjusted_total_result": combined["result"],
            "drawdown": combined["drawdown"],
            "terminal_stop": combined["terminal_stop"],
            "within_risk": combined["within_risk"],
            "event_capable": True,
            "source_execution_ids": combined["source_execution_ids"],
        },
    }


def _insufficient_regime_cells(reason: str) -> list[dict[str, Any]]:
    cells: list[dict[str, Any]] = []
    for trend in REGIME_TRENDS:
        for volatility in REGIME_VOLATILITIES:
            cells.append(
                {
                    "cell": f"{trend}:{volatility}",
                    "trend": trend,
                    "volatility": volatility,
                    "status": "INSUFFICIENT_COVERAGE",
                    "reason": reason,
                    "calendar_months": 0,
                    "flow_adjusted_return": None,
                    "risk": {"max_drawdown": None},
                }
            )
    return cells


def _insufficient_adaptation(reason: str) -> dict[str, Any]:
    return {
        "states": [
            {
                "state": state,
                "covered": False,
                "calendar_months": 0,
                "realized_pnl": None,
                "flow_adjusted_return": None,
                "reason": reason,
            }
            for state in ADAPTATION_STATES
        ],
        "downtrend_no_chase": {
            "rule": "no entry may fill below the declared grid lower bound during a TREND_DOWN month",
            "exposure_increasing_buys": None,
            "passed": False,
            "reason": reason,
        },
        "uncertain_evidence_freeze": {
            "rule": "no cycle may open in a month with insufficient history to classify",
            "new_exposure_intents": None,
            "passed": False,
            "reason": reason,
        },
        "states_are_separate_from_regime_cells": True,
    }


def _insufficient_stress(spec: dict[str, Any], reason: str) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "assumption": assumption_of(name, spec, []),
            "execution_configuration_identity": None,
            "changed_execution_configuration": False,
            "changed_replay_inputs": False,
            "changed_execution_path": False,
            "changed_result": False,
            "baseline_result": None,
            "result": None,
            "drawdown": None,
            "within_risk": False,
            "terminal_stop": None,
            "completed_cycles": 0,
            "reason": reason,
        }
        for name in STRESS_NAMES
    ]


def _insufficient_invariants(reason: str) -> dict[str, Any]:
    return {
        "accounting": {
            "checked": "final equity is finite and non-negative",
            "passed": False,
            "reason": reason,
        },
        "inventory": {
            "checked": "every completed cycle has a strictly positive quantity",
            "passed": False,
            "reason": reason,
        },
        "cycles": {
            "checked": "every completed cycle has both an entry and an exit price",
            "passed": False,
            "reason": reason,
        },
        "fees": {
            "checked": "net pnl never exceeds gross pnl, so fees only ever subtract",
            "passed": False,
            "reason": reason,
        },
        "replay": {
            "checked": "re-running the identical spec reproduces the identical result",
            "passed": False,
            "reason": reason,
        },
        "safety": {
            "checked": "the run did not terminate in liquidation",
            "passed": False,
            "reason": reason,
        },
    }


def panel_regime_adverse_evidence(
    base: dict[str, Any] | None = None,
    *,
    progress: Callable[[str, float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Compute the Ticket 17 evidence artifact from real engine executions.

    ``base`` carries the proposed spec plus two research-only keys:
    ``panel_data`` maps each panel symbol to its declared candles, and
    ``panel_space`` is the parameter space handed to the canonical walk-forward.

    ``progress`` and ``should_cancel`` exist because this is measured in tens of
    seconds, not milliseconds: the caller is expected to drive it from the
    durable job machinery, and ``provenance.execution_budget`` reports the
    measured cost and says so explicitly.
    """
    started = time.monotonic()
    raw_base = dict(base or {})
    qualification_track = raw_base.get("qualification_track", "symbol_specific")
    qualification_policy_id = raw_base.get(
        "qualification_policy_id", QUALIFICATION_POLICY_ID
    )
    if qualification_track not in QUALIFICATION_TRACKS:
        raise ValueError(f"unsupported qualification track: {qualification_track!r}")
    if qualification_policy_id != QUALIFICATION_POLICY_ID:
        raise ValueError(
            f"unsupported qualification policy: {qualification_policy_id!r}"
        )
    raw_panel_data = raw_base.pop("panel_data", None)
    raw_data_value = raw_base.get("data")
    raw_data: dict[str, Any] = raw_data_value if isinstance(raw_data_value, dict) else {}
    raw_records = raw_data.get("records")
    normalization_base = dict(raw_base)
    normalization_base.pop("qualification_track", None)
    normalization_base.pop("qualification_policy_id", None)
    normalization_base["data"] = {key: value for key, value in raw_data.items() if key != "records"}
    base = normalize_research_spec(normalization_base)
    base["qualification_track"] = qualification_track
    base["qualification_policy_id"] = qualification_policy_id
    base["data"] = {**base.get("data", {}), "records": raw_records}
    base["panel_data"] = raw_panel_data or {}
    raw_space = base.get("panel_space")
    space: dict[str, Any] = raw_space if isinstance(raw_space, dict) else {}
    proposed = str(base.get("symbol") or PANEL_SYMBOLS[0]).upper()
    canonical_panel_symbols = tuple(PANEL_SYMBOLS)
    symbols = tuple(dict.fromkeys((*canonical_panel_symbols, proposed)))
    _, data_window_contracts = _development_panel_data(base, symbols)

    def _tick(stage: str, fraction: float) -> None:
        if should_cancel is not None and should_cancel():
            raise EvidenceCancelled(f"cancelled during {stage}")
        if progress is not None:
            progress(stage, fraction)

    unverified: list[str] = []

    # --- Panel breadth -----------------------------------------------------
    symbol_results: list[dict[str, Any]] = []
    rolling_executions_by_symbol: dict[str, list[dict[str, Any]]] = {}
    for index, symbol in enumerate(symbols):
        _tick(f"panel:{symbol}", 0.6 * index / max(len(symbols), 1))

        def symbol_progress(stage: str, fraction: float, *, current_index: int = index) -> None:
            _tick(
                stage,
                0.6 * (current_index + fraction) / max(len(symbols), 1),
            )

        rolling_executions_by_symbol[symbol] = []

        def capture_execution(
            execution: dict[str, Any], *, current_symbol: str = symbol
        ) -> None:
            rolling_executions_by_symbol[current_symbol].append(execution)

        symbol_results.append(
            _panel_symbol_result(
                base,
                symbol,
                _records(base, symbol),
                space,
                progress=symbol_progress,
                execution_sink=capture_execution,
            )
        )

    verified_symbols = {
        str(item["symbol"])
        for item in symbol_results
        if item.get("status") == "VERIFIED"
    }
    rolling_test_attribution, attribution_errors = _rolling_test_attribution_contract(
        rolling_executions_by_symbol,
        proposed_symbol=proposed,
        verified_symbols=verified_symbols,
    )
    if attribution_errors:
        unverified.append("rolling_test_attribution")
    labels_by_symbol = {
        symbol: label_months(_records(base, symbol)) for symbol in symbols
    }
    try:
        rolling_day_observations, duplicate_days, unclassified_test_days = (
            _rolling_test_day_observations(
                rolling_executions_by_symbol,
                labels_by_symbol,
            )
        )
    except (TypeError, ValueError) as exc:
        rolling_day_observations = []
        duplicate_days = []
        unclassified_test_days = 0
        attribution_errors.append(str(exc))
        unverified.append("rolling_test_attribution")
    if duplicate_days:
        attribution_errors.append(
            f"{len(duplicate_days)} duplicate symbol-days were excluded from rolling coverage"
        )
        unverified.append("rolling_test_attribution")
    rolling_coverage = _rolling_regime_day_coverage(
        rolling_day_observations,
        proposed_symbol=proposed,
        panel_symbols=symbols,
    )
    rolling_coverage.update(
        {
            "unclassified_test_days": unclassified_test_days,
            "duplicate_symbol_days_excluded": len(duplicate_days),
            "duplicate_day_details": duplicate_days,
        }
    )
    evidence_scope = {
        "classification": "development_rolling_test_evidence",
        "primary_path": "rolling_primary_test_folds",
        "training_data_use": [
            "causal_classifier_warmup",
            "fold_local_configuration_selection",
        ],
        "training_contributes_to_economic_results": False,
        "holdout_exposed": False,
        "final_promotion_status": "NOT_EVALUATED",
    }

    methodology = _panel_methodology(
        base,
        symbol_results,
        canonical_panel_symbols,
        proposed,
        data_window_contracts,
        qualification_track,
        qualification_policy_id,
    )

    dataset_identities = {
        item["symbol"]: item["dataset_identity"]
        for item in symbol_results
        if item.get("dataset_identity")
    }
    if any(item.get("status") == "UNVERIFIED_ASSET_IDENTITY" for item in symbol_results):
        unverified.append("panel.symbol_results")
    if any(item["status"] != "VERIFIED" for item in symbol_results):
        unverified.append("panel.symbol_results")

    # --- Descriptive whole-development replay -----------------------------
    # This run is retained for comparison only. Candidate gates consume the
    # independently executed rolling tests captured above.
    _tick("whole-development-diagnostic", 0.6)
    primary_records = _records(base, proposed)
    primary_window_contract = data_window_contracts.get(proposed) or {}
    primary_development = primary_window_contract.get("development") or {}
    if not primary_records or primary_development.get("status") != "READY":
        primary_reason = _series_reason(base, proposed)
        if primary_reason is None and proposed not in (base.get("panel_data") or {}):
            raise ValueError(
                f"Ticket 17 requires declared candles for the proposed symbol {proposed}"
            )
        reason = primary_reason or (
            "the proposed symbol "
            + proposed
            + " development range is incomplete; missing calendar months: "
            + (
                ", ".join(primary_development.get("missing_months") or [])
                or "verified coverage is incomplete"
            )
        )
        unverified.extend(
            [
                "regimes.cells",
                "adaptation",
                "economics",
                "gates",
                "concentration",
                "stress",
                "invariants",
                "diagnostics.whole_development_replay",
            ]
        )
        elapsed = time.monotonic() - started
        trend_parameters = TrendParameters()
        volatility_parameters = VolatilityParameters()
        proposed_result = next(item for item in symbol_results if item["symbol"] == proposed)
        panel_passing = [
            item
            for item in symbol_results
            if item["symbol"] in canonical_panel_symbols
            and item["rolling_passed"]
            and item["expanding_passed"]
        ]
        cells = _insufficient_regime_cells(reason)
        concentration = _positive_regime_cell_concentration(
            cells,
            quote_asset=base.get("quote_asset"),
            source_execution_ids=[
                item["source_execution_id"]
                for item in rolling_test_attribution["source_executions"]
                if item.get("symbol") == proposed and item.get("source_execution_id")
            ],
            diagnostics={
                "max_symbol_share": None,
                "max_interval_share": None,
                "contributing_symbols": 0,
                "contributing_intervals": 0,
            },
        )
        concentration["reason"] = reason
        adaptation = _insufficient_adaptation(reason)
        stress_items = _insufficient_stress(base, reason)
        rolling_test_attribution["validation_errors"] = list(attribution_errors)
        incomplete_artifact: dict[str, Any] = {
            "schema": TICKET17_EVIDENCE_SCHEMA,
            "qualification_track": qualification_track,
            "qualification_policy_id": qualification_policy_id,
            "data_window_contracts": data_window_contracts,
            "execution_policy": conservative_execution_policy(),
            "evidence_scope": evidence_scope,
            "rolling_test_attribution": rolling_test_attribution,
            "provenance": {
                "computed": False,
                "kind": "INCOMPLETE",
                "computed_sections": [s for s in REQUIRED_SECTIONS if s not in unverified],
                "unverified_sections": sorted(dict.fromkeys(unverified)),
                "required_sections": list(REQUIRED_SECTIONS),
                "headline": "Some required sections could not be computed from the declared data.",
                "detail": "Sections listed in unverified_sections are not evidence and must not be read as robustness. See each section's reason field.",
                "tracking_ticket": "45",
                "dataset_identities": dataset_identities,
                "execution_budget": {
                    **_execution_budget(
                        symbol_results,
                        space=space if isinstance(space, dict) else {},
                        candidate_configurations=base.get("panel_candidate_configurations"),
                        candidate_pool_result_independent=(
                            base.get("panel_fold_selection_contract") or {}
                        ).get("candidate_pool_result_independent")
                        is True,
                        primary_path_executed=False,
                    ),
                    "measured_seconds": round(elapsed, 3),
                    "synchronous_budget_seconds": SYNCHRONOUS_BUDGET_SECONDS,
                    "mode": (
                        "bounded_synchronous"
                        if elapsed <= SYNCHRONOUS_BUDGET_SECONDS
                        else "durable_job_required"
                    ),
                },
                "required_gate_manifest": [
                    copy.deepcopy(gate)
                    for gate in required_hard_gate_manifest_for(qualification_track)
                ],
            },
            "method": {
                "selection": "frozen-before-outcomes",
                "non_duplicated": True,
                "regime_classifiers": {
                    "trend": trend_parameters.as_identity(),
                    "volatility": volatility_parameters.as_identity(),
                },
                "attribution_basis": "rolling test-fold realized pnl by real closed_at",
                "panel_resolution": copy.deepcopy(base.get("panel_contract") or {}),
            },
            "methodology": methodology,
            "panel": {
                "symbols": list(symbols),
                "evaluation_symbols": list(symbols),
                "canonical_panel_symbols": list(canonical_panel_symbols),
                "proposed_symbol": proposed,
                "breadth_rule": {
                    "symbols_passing": len(panel_passing),
                    "required_symbols": REQUIRED_PANEL_SYMBOLS,
                    "proposed_symbol_passing": bool(
                        proposed_result["rolling_passed"] and proposed_result["expanding_passed"]
                    ),
                    "passed": (
                        len(panel_passing) >= REQUIRED_PANEL_SYMBOLS
                        and bool(
                            proposed_result["rolling_passed"]
                            and proposed_result["expanding_passed"]
                        )
                    ),
                },
                "symbol_results": symbol_results,
            },
            "regimes": {
                "scope": "development_rolling_primary_test_folds",
                "classifier": "past-only-trend-volatility/v1",
                "threshold_identities": {
                    "trend": trend_parameters.as_identity(),
                    "volatility": volatility_parameters.as_identity(),
                },
                "cells": cells,
                "observed_cells": 0,
                "total_cells": len(cells),
                "coverage_complete": False,
                "coverage": rolling_coverage,
                "coverage_note": reason,
                "calendar_coverage_complete": False,
                "calendar_gap_facts": copy.deepcopy(
                    primary_development.get("calendar_facts") or {}
                ),
                "analytical_cells_separate_from_adaptation_states": True,
                "coverage_is_non_duplicated": True,
            },
            "adaptation": adaptation,
            "diagnostics": {
                "whole_development_replay": {
                    "status": "NOT_RUN",
                    "scope": "complete_development_range_in_sample",
                    "eligible_for_candidate_gates": False,
                    "reason": reason,
                }
            },
            "economics": {
                "flow_adjusted_total_result": {
                    "value": 0.0,
                    "denominator": COMMON_ALLOCATION_USDT,
                    "per_symbol_allocation": COMMON_ALLOCATION_USDT,
                    "verified_symbols": 0,
                    "currency": "quote",
                    "reason": reason,
                },
                "positive_realized_paired_cycle_evidence": {
                    "value": 0.0,
                    "flow_adjusted_return": 0.0,
                    "cycles": 0,
                    "separate_gate": True,
                    "reason": reason,
                },
                "regime_attribution": {
                    "attributed_to_cells": 0.0,
                    "unattributed_warmup": 0.0,
                    "unclassified_months": 0,
                    "note": reason,
                },
                "buy_and_hold_base_appreciation": {
                    "value": None,
                    "attribution": "benchmark_only",
                    "note": reason,
                },
            },
            "gates": {
                "positive_regime_cells": {
                    "required": REQUIRED_POSITIVE_CELLS,
                    "actual": 0,
                    "observed_cells": 0,
                    "passed": False,
                },
                "sideways_aggregate": {"value": None, "cells": 0, "passed": False},
                "adverse_cells_within_risk": {
                    "required": True,
                    "actual": False,
                    "passed": False,
                },
                "regime_coverage_complete": {
                    "required": len(cells),
                    "actual": 0,
                    "passed": False,
                },
                "panel_regime_day_coverage": {
                    "required": {
                        "symbol_days_per_cell": MIN_PANEL_CELL_SYMBOL_DAYS,
                        "symbols_per_cell": MIN_PANEL_CELL_SYMBOLS,
                        "folds_per_cell": MIN_PANEL_CELL_FOLDS,
                    },
                    "actual": rolling_coverage["panel"]["cells"],
                    "passed": False,
                },
            },
            "concentration": concentration,
            "stress": {
                "scope": "development_rolling_primary_test_folds",
                "source_execution_ids": [],
                "settings": stress_items,
                "every_setting_changed_execution_path": False,
                "settings_without_execution_change": list(STRESS_NAMES),
                "settings_without_result_change": list(STRESS_NAMES),
                "combined": {
                    "positive": False,
                    "flow_adjusted_total_result": None,
                    "drawdown": None,
                    "terminal_stop": None,
                    "within_risk": False,
                    "event_capable": True,
                    "reason": reason,
                },
            },
            "invariants": _insufficient_invariants(reason),
            "studio_seam": {
                "evidence_artifact": "ticket17/panel-regime-adverse-evidence.json",
                "stable_dimensions": [
                    "symbol",
                    "regime_cell",
                    "adaptation_state",
                    "stress",
                ],
                "failure_reasons": [item["reason"] for item in symbol_results if item.get("reason")]
                + [reason],
            },
        }
        incomplete_artifact["identity"] = {
            "artifact_id": _identity("sha256", incomplete_artifact),
            "report_id": _identity("sha256", incomplete_artifact),
            "schema_identity": _identity("schema", TICKET17_EVIDENCE_SCHEMA),
            "configuration_identity": _configuration_identity(base),
            "execution_configuration_identity": execution_configuration_identity(
                base,
                development_dataset_identity=primary_development.get("dataset_identity"),
                interval=primary_window_contract.get("interval"),
            ),
            "development_dataset_identity": primary_development.get("dataset_identity"),
        }
        return incomplete_artifact
    primary_spec = _spec_for(base, proposed, primary_records)
    initial_cash = float(primary_spec["initial_cash"])
    diagnostic_primary = _run(primary_spec, include_paired_cycle_evidence=True)
    diagnostic_trades = _trades(diagnostic_primary)
    proposed_executions = sorted(
        rolling_executions_by_symbol.get(proposed, []),
        key=lambda item: int(item.get("fold", 0)),
    )
    if len(proposed_executions) != ROLLING_FOLDS:
        unverified.append("rolling_test_attribution")
    if any(_ledger_truncated(item["execution_result"]) for item in proposed_executions):
        unverified.extend(["regimes.cells", "adaptation", "concentration"])

    trades: list[dict[str, Any]] = []
    for execution in proposed_executions:
        for trade in _trades(execution["execution_result"]):
            trades.append(
                {
                    **trade,
                    "source_fold": execution["fold"],
                    "source_execution_id": execution["source_execution_id"],
                }
            )
    monthly_pnl = _monthly_realized(trades)
    trend_parameters = TrendParameters()
    volatility_parameters = VolatilityParameters()
    labels = labels_by_symbol.get(proposed, {})
    proposed_test_months = {
        _month_of(item["date"])
        for item in rolling_day_observations
        if item["symbol"] == proposed
    }
    labels = {month: labels[month] for month in proposed_test_months if month in labels}
    proposed_observations = [
        item for item in rolling_day_observations if item["symbol"] == proposed
    ]
    proposed_source_execution_ids = sorted(
        {
            item["source_execution_id"]
            for item in proposed_executions
            if item.get("source_execution_id")
        }
    )
    net_pnl_by_day: dict[str, float] = {}
    rolling_net_pnl = 0.0
    observed_dates = {item["date"] for item in proposed_observations}
    for execution in proposed_executions:
        for daily in execution.get("daily_flow_adjusted_returns", []):
            if not isinstance(daily, dict) or not isinstance(daily.get("date"), str):
                continue
            day = daily["date"]
            daily_pnl = float(daily.get("return", 0.0)) * initial_cash
            rolling_net_pnl += daily_pnl
            if day in observed_dates and day not in net_pnl_by_day:
                net_pnl_by_day[day] = daily_pnl
    rolling_flow_adjusted_return = sum(
        float(item.get("flow_adjusted_return", 0.0))
        for item in proposed_executions
    )

    # --- Regime evidence ---------------------------------------------------
    _tick("regimes", 0.7)
    cells = _regime_cells(
        proposed_observations,
        rolling_coverage,
        monthly_pnl,
        net_pnl_by_day,
        initial_cash,
        proposed,
    )
    verified_cells = [cell for cell in cells if cell["status"] == "VERIFIED"]
    primary_calendar = _series_calendar(base, proposed)
    calendar_coverage_complete = bool(primary_calendar.get("coverage_complete", True))
    proposed_day_coverage_passed = rolling_coverage["proposed_symbol"]["passed"]
    panel_day_coverage_passed = rolling_coverage["panel"]["passed"]
    coverage_complete = proposed_day_coverage_passed and calendar_coverage_complete

    # --- Adaptation --------------------------------------------------------
    _tick("adaptation", 0.75)
    adaptation = _adaptation(
        labels,
        monthly_pnl,
        trades,
        primary_spec.get("grid") or {},
        initial_cash,
        observations=proposed_observations,
        source_execution_ids=proposed_source_execution_ids,
    )

    # --- Adverse execution -------------------------------------------------
    _tick("stress", 0.8)
    fold_stresses: list[dict[str, Any]] = []
    for index, execution in enumerate(proposed_executions):
        stress_start = 0.8 + 0.12 * index / max(len(proposed_executions), 1)
        stress_span = 0.12 / max(len(proposed_executions), 1)
        fold_stresses.append(
            {
                "fold": execution["fold"],
                "source_execution_id": execution["source_execution_id"],
                "test": copy.deepcopy(execution["test"]),
                "test_data_identity": execution["test_data_identity"],
                "settings": _stress(
                    execution["execution_spec"],
                    execution["test_records"],
                    execution["execution_result"],
                    progress=lambda stage, fraction, low=stress_start, span=stress_span: _tick(
                        stage, low + fraction * span
                    ),
                ),
            }
        )
    stress_summary = _aggregate_rolling_stress(fold_stresses)
    stress_items = stress_summary["settings"]
    # A setting that changed neither the execution configuration nor the replay
    # inputs never ran as a stress at all, and that *is* an uncomputed section.
    # A setting that changed the inputs but not the outcome is a finding about
    # this dataset, reported plainly rather than hidden or treated as a defect.
    inert = stress_summary["settings_without_execution_change"]
    if inert:
        unverified.append("stress")

    # --- Invariants --------------------------------------------------------
    _tick("invariants", 0.95)
    invariant_folds = []
    for index, execution in enumerate(proposed_executions):
        _tick(
            f"replay-invariant:fold-{execution['fold']}",
            0.95 + 0.04 * index / max(len(proposed_executions), 1),
        )
        invariant_folds.append(
            {
                "fold": execution["fold"],
                "source_execution_id": execution["source_execution_id"],
                "invariants": _invariants(
                    execution["execution_result"],
                    execution["execution_spec"],
                    _trades(execution["execution_result"]),
                ),
            }
        )
    invariants = {
        "scope": "development_rolling_primary_test_folds",
        "folds": invariant_folds,
        "source_execution_ids": proposed_source_execution_ids,
        **{
            name: {
                "checked": next(
                    (
                        fold["invariants"][name]["checked"]
                        for fold in invariant_folds
                        if name in fold["invariants"]
                    ),
                    name,
                ),
                "passed": bool(invariant_folds)
                and all(
                    fold["invariants"].get(name, {}).get("passed") is True
                    for fold in invariant_folds
                ),
            }
            for name in REQUIRED_INVARIANTS
        },
    }

    # --- Concentration and attribution ------------------------------------
    positive_symbols = {
        item["symbol"]: item["flow_adjusted_return"]
        for item in symbol_results
        if isinstance(item.get("flow_adjusted_return"), (int, float))
        and item["flow_adjusted_return"] > 0
    }
    symbol_total = sum(positive_symbols.values())
    max_symbol_share = max(positive_symbols.values()) / symbol_total if symbol_total > 0 else None

    positive_months = {month: value for month, value in monthly_pnl.items() if value > 0}
    interval_total = sum(positive_months.values())
    max_interval_share = (
        max(positive_months.values()) / interval_total if interval_total > 0 else None
    )
    concentration = _positive_regime_cell_concentration(
        cells,
        quote_asset=primary_spec.get("quote_asset"),
        source_execution_ids=proposed_source_execution_ids,
        diagnostics={
            "max_symbol_share": max_symbol_share,
            "max_interval_share": max_interval_share,
            "contributing_symbols": len(positive_symbols),
            "contributing_intervals": len(positive_months),
        },
    )

    realized_total = sum(float(t.get("pnl", 0.0) or 0.0) for t in trades)
    paired_cycles: list[dict[str, Any]] = []
    pair_cycle_reports: list[dict[str, Any]] = []
    for execution in proposed_executions:
        execution_result = execution["execution_result"]
        fold_cycles = execution_result.get("paired_cycles")
        if isinstance(fold_cycles, list):
            paired_cycles.extend(
                {
                    **cycle,
                    "source_fold": execution["fold"],
                    "source_execution_id": execution["source_execution_id"],
                }
                for cycle in fold_cycles
                if isinstance(cycle, dict)
            )
        pair_cycle_reports.append(
            {
                "fold": execution["fold"],
                "source_execution_id": execution["source_execution_id"],
                "report": execution_result.get("paired_cycle_provenance"),
            }
        )
    cycle_ids = [
        f"{item.get('source_fold')}:{item.get('cycle_id')}"
        for item in paired_cycles
        if isinstance(item, dict)
    ]
    obligation_ids = [
        f"{item.get('source_fold')}:{item.get('paired_obligation_id')}"
        for item in paired_cycles
        if isinstance(item, dict)
    ]
    cycle_results: list[float] = []
    cycle_values_valid = True
    for item in paired_cycles:
        if not isinstance(item, dict) or item.get("status") != "FINALIZED":
            cycle_values_valid = False
            continue
        try:
            cycle_results.append(float(item["realized_quote_result"]))
        except (KeyError, TypeError, ValueError):
            cycle_values_valid = False
    cycle_realized_total = sum(cycle_results)
    cycle_trace_valid = (
        len(pair_cycle_reports) == ROLLING_FOLDS
        and all(
            isinstance(item.get("report"), dict)
            and item["report"].get("available") is True
            and item["report"].get("source") == "canonical-allocation-projection/v1"
            and isinstance(item["report"].get("identity"), str)
            and bool(item["report"].get("identity"))
            and item["report"].get("count")
            == sum(cycle.get("source_fold") == item["fold"] for cycle in paired_cycles)
            for item in pair_cycle_reports
        )
        and len(cycle_ids) == len(paired_cycles)
        and len(obligation_ids) == len(paired_cycles)
        and all(isinstance(value, str) and value for value in cycle_ids)
        and all(isinstance(value, str) and value for value in obligation_ids)
        and len(set(cycle_ids)) == len(cycle_ids)
        and cycle_values_valid
    )
    cycle_result_matches_ledger = (
        cycle_trace_valid and abs(cycle_realized_total - realized_total) <= 1e-7
    )
    if not cycle_result_matches_ledger:
        unverified.append("economics")
    # Months whose history was too short to classify belong to no analytical
    # cell. Their economics must be visible rather than silently dropped, or the
    # nine cells would appear to account for more than the run actually earned.
    classified_months = {month for month, label in labels.items() if None not in label}
    attributed_realized = sum(
        value for month, value in monthly_pnl.items() if month in classified_months
    )
    unattributed_realized = realized_total - attributed_realized
    attributed_net = sum(float(cell["net_pnl"]) for cell in cells)
    proposed_unclassified_days = sum(
        item["symbol"] == proposed and item.get("classified") is False
        for item in rolling_day_observations
    )
    buy_and_hold = sum(
        float(
            (((execution["execution_result"].get("benchmarks") or {}).get("buy_and_hold") or {}).get("total_return", 0.0))
            or 0.0
        )
        for execution in proposed_executions
    )

    verified_returns = [
        item["flow_adjusted_return"]
        for item in symbol_results
        if item["status"] == "VERIFIED"
        and isinstance(item.get("flow_adjusted_return"), (int, float))
    ]

    positive_cells = [cell for cell in verified_cells if (cell["flow_adjusted_return"] or 0.0) > 0]
    sideways = [cell for cell in verified_cells if cell["trend"] == "SIDEWAYS"]
    sideways_value = sum(cell["flow_adjusted_return"] for cell in sideways) if sideways else None
    panel_passing = [
        item
        for item in symbol_results
        if item["symbol"] in canonical_panel_symbols
        and item["rolling_passed"]
        and item["expanding_passed"]
    ]
    proposed_result = next(item for item in symbol_results if item["symbol"] == proposed)

    elapsed = time.monotonic() - started
    unverified = sorted(dict.fromkeys(unverified))
    computed = not unverified
    rolling_test_attribution["validation_errors"] = list(attribution_errors)

    artifact: dict[str, Any] = {
        "schema": TICKET17_EVIDENCE_SCHEMA,
        "qualification_track": qualification_track,
        "qualification_policy_id": qualification_policy_id,
        "data_window_contracts": data_window_contracts,
        "execution_policy": conservative_execution_policy(),
        "evidence_scope": evidence_scope,
        "rolling_test_attribution": rolling_test_attribution,
        "provenance": {
            "computed": computed,
            "kind": "COMPUTED" if computed else "INCOMPLETE",
            "computed_sections": [s for s in REQUIRED_SECTIONS if s not in unverified],
            "unverified_sections": unverified,
            "required_sections": list(REQUIRED_SECTIONS),
            "headline": (
                "Every reported value is computed from canonical engine executions."
                if computed
                else "Some required sections could not be computed from the declared data."
            ),
            "detail": (
                "Primary regime, adaptation, stress, and concentration evidence comes only "
                "from independently executed rolling test folds; training is used only for "
                "past-only classifier warmup and fold-local selection. Whole-development "
                "replay is descriptive."
                if computed
                else "Sections listed in unverified_sections are not evidence and must not be "
                "read as robustness. See each section's reason field."
            ),
            "tracking_ticket": None if computed else "45",
            "dataset_identities": dataset_identities,
            "execution_budget": {
                **_execution_budget(
                    symbol_results,
                    space=space if isinstance(space, dict) else {},
                    candidate_configurations=base.get("panel_candidate_configurations"),
                    candidate_pool_result_independent=(
                        base.get("panel_fold_selection_contract") or {}
                    ).get("candidate_pool_result_independent")
                    is True,
                    primary_path_executed=True,
                ),
                "measured_seconds": round(elapsed, 3),
                "synchronous_budget_seconds": SYNCHRONOUS_BUDGET_SECONDS,
                "mode": (
                    "bounded_synchronous"
                    if elapsed <= SYNCHRONOUS_BUDGET_SECONDS
                    else "durable_job_required"
                ),
            },
            "required_gate_manifest": [
                copy.deepcopy(gate)
                for gate in required_hard_gate_manifest_for(qualification_track)
            ],
        },
        "method": {
            "selection": "frozen-before-outcomes",
            "non_duplicated": True,
            "regime_classifiers": {
                "trend": trend_parameters.as_identity(),
                "volatility": volatility_parameters.as_identity(),
            },
            "attribution_basis": "rolling test-fold realized pnl by real closed_at",
            "panel_resolution": copy.deepcopy(base.get("panel_contract") or {}),
        },
        "methodology": methodology,
        "panel": {
            "symbols": list(symbols),
            "evaluation_symbols": list(symbols),
            "canonical_panel_symbols": list(canonical_panel_symbols),
            "proposed_symbol": proposed,
            "breadth_rule": {
                "symbols_passing": len(panel_passing),
                "required_symbols": REQUIRED_PANEL_SYMBOLS,
                "proposed_symbol_passing": bool(
                    proposed_result["rolling_passed"] and proposed_result["expanding_passed"]
                ),
                "passed": (
                    len(panel_passing) >= REQUIRED_PANEL_SYMBOLS
                    and bool(
                        proposed_result["rolling_passed"] and proposed_result["expanding_passed"]
                    )
                ),
            },
            "symbol_results": symbol_results,
        },
        "regimes": {
            "scope": "development_rolling_primary_test_folds",
            "classifier": "past-only-trend-volatility/v1",
            "threshold_identities": {
                "trend": trend_parameters.as_identity(),
                "volatility": volatility_parameters.as_identity(),
            },
            "cells": cells,
            "observed_cells": len(verified_cells),
            "total_cells": len(cells),
            "coverage_complete": coverage_complete,
            "coverage": rolling_coverage,
            "coverage_note": (
                "Every proposed-symbol regime coverage minimum was met in rolling test dates."
                if coverage_complete
                else (
                    str(primary_calendar.get("coverage_note"))
                    if not calendar_coverage_complete and primary_calendar.get("coverage_note")
                    else "One or more proposed-symbol rolling test classes or cells did not meet "
                    "the specified distinct-day minimum; insufficient evidence is not a negative result."
                )
            ),
            "calendar_coverage_complete": calendar_coverage_complete,
            "calendar_gap_facts": copy.deepcopy(
                primary_development.get("calendar_facts") or {}
            ),
            "analytical_cells_separate_from_adaptation_states": True,
            "coverage_is_non_duplicated": True,
        },
        "adaptation": adaptation,
        "diagnostics": {
            "whole_development_replay": {
                "status": "COMPUTED",
                "scope": "complete_development_range_in_sample",
                "eligible_for_candidate_gates": False,
                "training_contributes_to_economic_results": True,
                "holdout_exposed": False,
                "source_dataset_identity": primary_development.get("dataset_identity"),
                "start": primary_development.get("start"),
                "end_exclusive": primary_development.get("end_exclusive"),
                "flow_adjusted_return": _metric(diagnostic_primary, "total_return"),
                "realized_pnl": sum(
                    float(trade.get("pnl", 0.0) or 0.0) for trade in diagnostic_trades
                ),
                "completed_cycles": len(diagnostic_trades),
                "max_drawdown": _metric(diagnostic_primary, "max_drawdown"),
            }
        },
        "economics": {
            "flow_adjusted_total_result": {
                "value": sum(verified_returns),
                "denominator": initial_cash * max(len(verified_returns), 1),
                "per_symbol_allocation": initial_cash,
                "verified_symbols": len(verified_returns),
                "currency": "quote",
                "scope": "development_rolling_primary_test_folds",
            },
            "proposed_symbol_rolling_result": {
                "value": rolling_flow_adjusted_return,
                "folds": len(proposed_executions),
                "denominator_per_fold": initial_cash,
                "aggregation": "sum_of_independent_fixed_allocation_fold_returns",
                "source_execution_ids": proposed_source_execution_ids,
            },
            "positive_realized_paired_cycle_evidence": {
                "value": realized_total,
                "flow_adjusted_return": realized_total / initial_cash,
                "cycles": len(paired_cycles),
                "cycle_provenance": {
                    "computed": cycle_trace_valid,
                    "source": "canonical-allocation-projection/v1",
                    "identity": _identity(
                        "ticket17-rolling-paired-cycle-provenance/v1",
                        pair_cycle_reports,
                    ),
                    "count": len(paired_cycles),
                    "cycle_ids": cycle_ids,
                    "paired_obligation_ids": obligation_ids,
                    "cycle_realized_result": cycle_realized_total,
                    "matches_trade_ledger": cycle_result_matches_ledger,
                    "scope": "development_rolling_primary_test_folds",
                    "source_execution_ids": proposed_source_execution_ids,
                    "reports_by_fold": pair_cycle_reports,
                },
                "separate_gate": True,
            },
            "regime_attribution": {
                "scope": "development_rolling_primary_test_folds",
                "source_execution_ids": proposed_source_execution_ids,
                "attributed_to_cells": attributed_realized,
                "unattributed_warmup": unattributed_realized,
                "unclassified_months": len(labels) - len(classified_months),
                "unclassified_test_days": proposed_unclassified_days,
                "net_flow_adjusted_attributed_to_cells": attributed_net,
                "net_flow_adjusted_test_result": rolling_net_pnl,
                "net_minus_realized_attributed_result": attributed_net
                - attributed_realized,
                "realized_only_and_net_results_are_distinct": True,
                "note": (
                    "Only rolling test-fold economics are attributed. Training candles warm "
                    "the past-only classifier but contribute no results or coverage. Cell "
                    "flow_adjusted_return remains realized-only; net daily mark-to-market "
                    "attribution is reported separately so the two measures are not conflated."
                ),
            },
            "buy_and_hold_base_appreciation": {
                "value": buy_and_hold,
                "attribution": "benchmark_only",
                "note": (
                    "Base appreciation is reported beside, never inside, realized grid "
                    "economics; a net-long grid inherits this exposure and it is not alpha."
                ),
            },
        },
        "gates": {
            "positive_regime_cells": {
                "required": REQUIRED_POSITIVE_CELLS,
                "actual": len(positive_cells),
                "observed_cells": len(verified_cells),
                "passed": len(positive_cells) >= REQUIRED_POSITIVE_CELLS,
            },
            "sideways_aggregate": {
                "value": sideways_value,
                "cells": len(sideways),
                "passed": sideways_value is not None and sideways_value > 0,
            },
            "adverse_cells_within_risk": {
                "required": True,
                "actual": all(item["within_risk"] for item in stress_items),
                "passed": all(item["within_risk"] for item in stress_items),
            },
            "regime_coverage_complete": {
                "required": len(cells),
                "actual": len(verified_cells),
                "minimums": rolling_coverage["proposed_symbol"],
                "passed": coverage_complete,
            },
            "panel_regime_day_coverage": {
                "required": {
                    "symbol_days_per_cell": MIN_PANEL_CELL_SYMBOL_DAYS,
                    "symbols_per_cell": MIN_PANEL_CELL_SYMBOLS,
                    "folds_per_cell": MIN_PANEL_CELL_FOLDS,
                },
                "actual": rolling_coverage["panel"]["cells"],
                "passed": panel_day_coverage_passed,
            },
        },
        "concentration": concentration,
        "stress": stress_summary,
        "invariants": invariants,
        "studio_seam": {
            "evidence_artifact": "ticket17/panel-regime-adverse-evidence.json",
            "stable_dimensions": ["symbol", "regime_cell", "adaptation_state", "stress"],
            "failure_reasons": [item["reason"] for item in symbol_results if item.get("reason")]
            + [cell["reason"] for cell in cells if cell.get("reason")],
        },
    }

    artifact["identity"] = {
        "artifact_id": _identity("sha256", artifact),
        "report_id": _identity("sha256", artifact),
        "schema_identity": _identity("schema", TICKET17_EVIDENCE_SCHEMA),
        "configuration_identity": _configuration_identity(primary_spec),
        "execution_configuration_identity": methodology["evidence_binding"][
            "execution_configuration_identity"
        ],
        "development_dataset_identity": methodology["evidence_binding"][
            "development_dataset_identity"
        ],
    }
    return artifact
