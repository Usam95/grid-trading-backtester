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

#: Derived from the canonical Ticket 16 fold geometry rather than guessed, so a
#: symbol is never declared panel-eligible on a calendar walk-forward rejects.
REQUIRED_MONTHS = window_month_counts(TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS)[1]


def _development_month_count() -> int:
    return window_month_counts(TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS)[0]


COMMON_ALLOCATION_USDT = 250.0
CONCENTRATION_LIMIT = 0.35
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
    "regimes.cells",
    "adaptation",
    "economics",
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
    {"name": "panel_breadth", "path": "panel.breadth_rule.passed", "check": "true"},
    {
        "name": "independent_fold_local_panel_breadth",
        "path": "methodology.panel_candidate_eligibility.passed",
        "check": "true",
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
        "name": "calendar_coverage_complete",
        "path": "regimes.calendar_coverage_complete",
        "check": "true",
    },
    {"name": "concentration", "path": "concentration.passed", "check": "true"},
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
    proposed_spec = _spec_for(base, proposed_symbol, _records(base, proposed_symbol))
    bound_execution_configuration_identity = execution_configuration_identity(
        proposed_spec,
        development_dataset_identity=proposed_development.get("dataset_identity"),
        interval=proposed_contract.get("interval"),
    )
    methodology = {
        "schema": "ticket118-panel-methodology/v2",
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
    methodology["identity"] = stable_identity("ticket118-panel-methodology/v2", methodology)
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
    producer_runs = 2 + len(STRESS_NAMES) if primary_path_executed else 0
    return {
        "fold_candidate_evaluation_runs": candidate_evaluation_runs,
        "fold_candidate_count": candidate_count,
        "candidate_pool_result_independent": candidate_pool_result_independent,
        "fold_test_evaluation_runs": fold_test_runs,
        "producer_evaluation_runs": producer_runs,
        "engine_runs": candidate_evaluation_runs + fold_test_runs + producer_runs,
        "walk_forward_runs": walk_forward_runs,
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
    records: Records,
    labels: dict[Month, tuple[str | None, str | None]],
    monthly_pnl: dict[Month, float],
    initial_cash: float,
) -> list[dict[str, Any]]:
    """Attribute one contiguous run's realized economics to the nine cells.

    Deliberately *not* nine separate backtests over stitched months: splicing
    non-contiguous months into one series manufactures price jumps that never
    happened, and every jump would be attributed to the strategy.
    """
    cells: list[dict[str, Any]] = []
    for trend in REGIME_TRENDS:
        for volatility in REGIME_VOLATILITIES:
            months = sorted(m for m, label in labels.items() if label == (trend, volatility))
            if not months:
                cells.append(
                    {
                        "cell": f"{trend}:{volatility}",
                        "trend": trend,
                        "volatility": volatility,
                        "status": "INSUFFICIENT_COVERAGE",
                        "reason": "the declared calendar contains no month classified into this cell",
                        "calendar_months": 0,
                        "flow_adjusted_return": None,
                        "risk": {"max_drawdown": None},
                    }
                )
                continue
            series = [monthly_pnl.get(month, 0.0) for month in months]
            realized = sum(series)
            cells.append(
                {
                    "cell": f"{trend}:{volatility}",
                    "trend": trend,
                    "volatility": volatility,
                    "status": "VERIFIED",
                    "calendar_months": len(months),
                    "months": [f"{year}-{month:02d}" for year, month in months],
                    "realized_pnl": realized,
                    "flow_adjusted_return": realized / initial_cash,
                    "risk": {"max_drawdown": _drawdown_of(series)},
                }
            )
    return cells


def _adaptation(
    labels: dict[Month, tuple[str | None, str | None]],
    monthly_pnl: dict[Month, float],
    trades: list[dict[str, Any]],
    grid: dict[str, Any],
    initial_cash: float,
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
        if trend is None or volatility is None:
            state_of[month] = "UNCERTAIN"
        elif trend == "UPTREND":
            state_of[month] = "TREND_UP"
        elif trend == "DOWNTREND":
            state_of[month] = "TREND_DOWN"
        elif volatility == "HIGH":
            state_of[month] = "RANGE_HIGH_VOLATILITY"
        else:
            state_of[month] = "RANGE_NORMAL"

    states = []
    for state in ADAPTATION_STATES:
        months = sorted(month for month, value in state_of.items() if value == state)
        realized = sum(monthly_pnl.get(month, 0.0) for month in months)
        states.append(
            {
                "state": state,
                "covered": bool(months),
                "calendar_months": len(months),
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
    spec: dict[str, Any], records: Records, baseline: dict[str, Any]
) -> list[dict[str, Any]]:
    """Re-run the engine once per adverse setting over transformed inputs."""
    baseline_return = _metric(baseline, "total_return")
    baseline_identity = _execution_identity(spec)
    items: list[dict[str, Any]] = []
    for name in STRESS_NAMES:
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
    raw_panel_data = raw_base.pop("panel_data", None)
    raw_data_value = raw_base.get("data")
    raw_data: dict[str, Any] = raw_data_value if isinstance(raw_data_value, dict) else {}
    raw_records = raw_data.get("records")
    normalization_base = dict(raw_base)
    normalization_base["data"] = {key: value for key, value in raw_data.items() if key != "records"}
    base = normalize_research_spec(normalization_base)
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
    for index, symbol in enumerate(symbols):
        _tick(f"panel:{symbol}", 0.6 * index / max(len(symbols), 1))

        def symbol_progress(stage: str, fraction: float, *, current_index: int = index) -> None:
            _tick(
                stage,
                0.6 * (current_index + fraction) / max(len(symbols), 1),
            )

        symbol_results.append(
            _panel_symbol_result(
                base,
                symbol,
                _records(base, symbol),
                space,
                progress=symbol_progress,
            )
        )

    methodology = _panel_methodology(
        base,
        symbol_results,
        canonical_panel_symbols,
        proposed,
        data_window_contracts,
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

    # --- Proposed-symbol contiguous run -----------------------------------
    _tick("primary-run", 0.6)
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
        adaptation = _insufficient_adaptation(reason)
        stress_items = _insufficient_stress(base, reason)
        incomplete_artifact: dict[str, Any] = {
            "schema": "panel-regime-adverse-evidence/v1",
            "data_window_contracts": data_window_contracts,
            "execution_policy": conservative_execution_policy(),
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
                    copy.deepcopy(gate) for gate in REQUIRED_HARD_GATE_MANIFEST
                ],
            },
            "method": {
                "selection": "frozen-before-outcomes",
                "non_duplicated": True,
                "regime_classifiers": {
                    "trend": trend_parameters.as_identity(),
                    "volatility": volatility_parameters.as_identity(),
                },
                "attribution_basis": "realized pnl of completed cycles bucketed by real closed_at",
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
                "classifier": "past-only-trend-volatility/v1",
                "threshold_identities": {
                    "trend": trend_parameters.as_identity(),
                    "volatility": volatility_parameters.as_identity(),
                },
                "cells": cells,
                "observed_cells": 0,
                "total_cells": len(cells),
                "coverage_complete": False,
                "coverage_note": reason,
                "calendar_coverage_complete": False,
                "calendar_gap_facts": copy.deepcopy(
                    primary_development.get("calendar_facts") or {}
                ),
                "analytical_cells_separate_from_adaptation_states": True,
                "coverage_is_non_duplicated": True,
            },
            "adaptation": adaptation,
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
            },
            "concentration": {
                "one_symbol_or_interval_dominates": None,
                "max_symbol_share": None,
                "max_interval_share": None,
                "contributing_symbols": 0,
                "contributing_intervals": 0,
                "accepted_limit": CONCENTRATION_LIMIT,
                "passed": False,
                "reason": reason,
            },
            "stress": {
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
            "schema_identity": _identity("schema", "panel-regime-adverse-evidence/v1"),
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
    primary = _run(primary_spec, include_paired_cycle_evidence=True)
    trades = _trades(primary)

    if _ledger_truncated(primary):
        # Attribution over a truncated ledger under-reports the tail of the
        # calendar, which would quietly bias every later month toward zero.
        unverified.extend(["regimes.cells", "adaptation", "concentration"])

    monthly_pnl = _monthly_realized(trades)
    trend_parameters = TrendParameters()
    volatility_parameters = VolatilityParameters()
    labels = label_months(
        primary_records,
        trend_parameters=trend_parameters,
        volatility_parameters=volatility_parameters,
    )

    # --- Regime evidence ---------------------------------------------------
    _tick("regimes", 0.7)
    cells = _regime_cells(primary_records, labels, monthly_pnl, initial_cash)
    verified_cells = [cell for cell in cells if cell["status"] == "VERIFIED"]
    primary_calendar = _series_calendar(base, proposed)
    calendar_coverage_complete = bool(primary_calendar.get("coverage_complete", True))
    coverage_complete = len(verified_cells) == len(cells) and calendar_coverage_complete

    # --- Adaptation --------------------------------------------------------
    _tick("adaptation", 0.75)
    adaptation = _adaptation(
        labels, monthly_pnl, trades, primary_spec.get("grid") or {}, initial_cash
    )

    # --- Adverse execution -------------------------------------------------
    _tick("stress", 0.8)
    stress_items = _stress(primary_spec, primary_records, primary)
    combined = next(item for item in stress_items if item["name"] == "combined")
    # A setting that changed neither the execution configuration nor the replay
    # inputs never ran as a stress at all, and that *is* an uncomputed section.
    # A setting that changed the inputs but not the outcome is a finding about
    # this dataset, reported plainly rather than hidden or treated as a defect.
    inert = [item["name"] for item in stress_items if not item["changed_execution_path"]]
    ineffective = [item["name"] for item in stress_items if not item["changed_result"]]
    if inert:
        unverified.append("stress")

    # --- Invariants --------------------------------------------------------
    _tick("invariants", 0.95)
    invariants = _invariants(primary, primary_spec, trades)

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
    shares = [share for share in (max_symbol_share, max_interval_share) if share is not None]
    dominated = any(share > CONCENTRATION_LIMIT for share in shares)

    realized_total = sum(float(t.get("pnl", 0.0) or 0.0) for t in trades)
    paired_cycles = primary.get("paired_cycles")
    pair_cycle_report = primary.get("paired_cycle_provenance")
    if not isinstance(paired_cycles, list):
        paired_cycles = []
    cycle_ids = [item.get("cycle_id") for item in paired_cycles if isinstance(item, dict)]
    obligation_ids = [
        item.get("paired_obligation_id") for item in paired_cycles if isinstance(item, dict)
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
        isinstance(pair_cycle_report, dict)
        and pair_cycle_report.get("available") is True
        and pair_cycle_report.get("source") == "canonical-allocation-projection/v1"
        and isinstance(pair_cycle_report.get("identity"), str)
        and bool(pair_cycle_report.get("identity"))
        and pair_cycle_report.get("count") == len(paired_cycles)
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
    buy_and_hold = float(
        ((primary.get("benchmarks") or {}).get("buy_and_hold") or {}).get("total_return", 0.0)
        or 0.0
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

    artifact: dict[str, Any] = {
        "schema": "panel-regime-adverse-evidence/v1",
        "data_window_contracts": data_window_contracts,
        "execution_policy": conservative_execution_policy(),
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
                "Panel breadth comes from independent walk-forward executions per symbol; "
                "regime and interval economics are attributed from the real trade ledger; "
                "each adverse setting is a separate engine run over transformed inputs."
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
            "required_gate_manifest": [copy.deepcopy(gate) for gate in REQUIRED_HARD_GATE_MANIFEST],
        },
        "method": {
            "selection": "frozen-before-outcomes",
            "non_duplicated": True,
            "regime_classifiers": {
                "trend": trend_parameters.as_identity(),
                "volatility": volatility_parameters.as_identity(),
            },
            "attribution_basis": "realized pnl of completed cycles bucketed by real closed_at",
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
            "classifier": "past-only-trend-volatility/v1",
            "threshold_identities": {
                "trend": trend_parameters.as_identity(),
                "volatility": volatility_parameters.as_identity(),
            },
            "cells": cells,
            "observed_cells": len(verified_cells),
            "total_cells": len(cells),
            "coverage_complete": coverage_complete,
            "coverage_note": (
                "Every analytical cell was observed in the declared calendar."
                if coverage_complete
                else (
                    str(primary_calendar.get("coverage_note"))
                    if not calendar_coverage_complete and primary_calendar.get("coverage_note")
                    else "The declared calendar never entered every cell; unobserved cells report "
                    "INSUFFICIENT_COVERAGE rather than a filled-in value."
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
        "economics": {
            "flow_adjusted_total_result": {
                "value": sum(verified_returns),
                "denominator": initial_cash * max(len(verified_returns), 1),
                "per_symbol_allocation": initial_cash,
                "verified_symbols": len(verified_returns),
                "currency": "quote",
            },
            "positive_realized_paired_cycle_evidence": {
                "value": realized_total,
                "flow_adjusted_return": realized_total / initial_cash,
                "cycles": len(paired_cycles),
                "cycle_provenance": {
                    "computed": cycle_trace_valid,
                    "source": (
                        pair_cycle_report.get("source")
                        if isinstance(pair_cycle_report, dict)
                        else None
                    ),
                    "identity": (
                        pair_cycle_report.get("identity")
                        if isinstance(pair_cycle_report, dict)
                        else None
                    ),
                    "count": len(paired_cycles),
                    "cycle_ids": cycle_ids,
                    "paired_obligation_ids": obligation_ids,
                    "cycle_realized_result": cycle_realized_total,
                    "matches_trade_ledger": cycle_result_matches_ledger,
                },
                "separate_gate": True,
            },
            "regime_attribution": {
                "attributed_to_cells": attributed_realized,
                "unattributed_warmup": unattributed_realized,
                "unclassified_months": len(labels) - len(classified_months),
                "note": (
                    "Realized pnl from months whose preceding history was too short to "
                    "classify is reported here rather than assigned to a cell, so the nine "
                    "cells never appear to account for more than the run earned."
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
                "passed": coverage_complete,
            },
        },
        "concentration": {
            "one_symbol_or_interval_dominates": dominated,
            "max_symbol_share": max_symbol_share,
            "max_interval_share": max_interval_share,
            "contributing_symbols": len(positive_symbols),
            "contributing_intervals": len(positive_months),
            "accepted_limit": CONCENTRATION_LIMIT,
            "passed": not dominated,
        },
        "stress": {
            "settings": stress_items,
            "every_setting_changed_execution_path": not inert,
            "settings_without_execution_change": inert,
            "settings_without_result_change": ineffective,
            "combined": {
                "positive": combined["result"] > 0,
                "flow_adjusted_total_result": combined["result"],
                "drawdown": combined["drawdown"],
                "terminal_stop": combined["terminal_stop"],
                "within_risk": combined["within_risk"],
                "event_capable": True,
            },
        },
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
        "schema_identity": _identity("schema", "panel-regime-adverse-evidence/v1"),
        "configuration_identity": _configuration_identity(primary_spec),
        "execution_configuration_identity": methodology["evidence_binding"][
            "execution_configuration_identity"
        ],
        "development_dataset_identity": methodology["evidence_binding"][
            "development_dataset_identity"
        ],
    }
    return artifact
