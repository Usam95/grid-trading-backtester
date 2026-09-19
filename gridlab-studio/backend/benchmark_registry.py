"""Backend-owned benchmark identities, artifacts, and execution seam.

Benchmarks are diagnostic evidence.  This module deliberately keeps identity
construction separate from execution so a durable worker can be resumed while
the canonical engine remains the only producer of economic metrics.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

from backend import __version__ as STUDIO_VERSION
from backend.schemas import (
    ResearchBenchmarkAllocation,
    ResearchBenchmarkArtifact,
    ResearchBenchmarkCosts,
    ResearchBenchmarkExecution,
    ResearchBenchmarkHoldings,
    ResearchBenchmarkIdentity,
    ResearchBenchmarkMetrics,
    ResearchBenchmarkProvenance,
    ResearchBenchmarkRequest,
    ResearchBenchmarkVenue,
)
from gridlab.canonical._identity import content_identity
from gridlab.api.facade import run_backtest
from gridlab._version import __version__ as GRIDLAB_VERSION
from gridlab.canonical.benchmarks import buy_and_hold_with_terminal_disposal


CODE_IDENTITY = "gridlab/research-benchmark/v1"
ENGINE_IDENTITY = f"gridlab-engine/{GRIDLAB_VERSION}"
BUILD_IDENTITY = f"gridlab-studio-backend/{STUDIO_VERSION}"
SCHEMA_IDENTITY = "studio-research-benchmark/v2"


def _economic_payload(value: Any) -> Any:
    """Convert typed records to canonical data and drop UI-only metadata."""
    if hasattr(value, "model_dump"):
        value = value.model_dump(exclude_none=True)
    if isinstance(value, Mapping):
        return {
            str(key): _economic_payload(item)
            for key, item in value.items()
            if key not in {"presentation", "presentation_metadata"}
        }
    if isinstance(value, (tuple, list)):
        return [_economic_payload(item) for item in value]
    return value


def _decimal(value: Any, *, field: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be numeric, not boolean")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be numeric") from exc
    if not number.is_finite():
        raise ValueError(f"{field} must be finite")
    return number


def _rate(value: Any, *, field: str, default: Decimal) -> Decimal:
    rate = _decimal(value if value is not None else default, field=field)
    if rate < 0 or rate >= 1:
        raise ValueError(f"{field} must be between 0 (inclusive) and 1 (exclusive)")
    return rate


def _engine_float_mapping(
    values: Mapping[str, Any],
    keys: tuple[str, ...],
    *,
    field_prefix: str,
) -> dict[str, Any]:
    """Adapt validated Studio numerics to Grid Lab's float config contract.

    Studio keeps exact Decimal values for request identity, persistence, and
    benchmark accounting. Grid Lab's frozen execution configuration is a
    float-valued boundary, so conversion belongs here and nowhere in the
    canonical fee/accounting models.
    """
    normalized = dict(values)
    for key in keys:
        if key in normalized and normalized[key] is not None:
            normalized[key] = float(
                _decimal(normalized[key], field=f"{field_prefix}.{key}")
            )
    return normalized


def _side_fee_rate(costs: Mapping[str, Any], side: str) -> Decimal:
    direct_keys = (
        f"{side}_fee_rate",
        f"{side}_fee",
        "taker",
    )
    nested = costs.get(side)
    nested_map = nested if isinstance(nested, Mapping) else {}
    for key in direct_keys:
        if key in costs:
            return _rate(costs[key], field=f"costs.{key}", default=Decimal("0.0005"))
    for key in ("fee_rate", "rate", "taker"):
        if key in nested_map:
            return _rate(
                nested_map[key],
                field=f"costs.{side}.{key}",
                default=Decimal("0.0005"),
            )
    return Decimal("0.0005")


def _side_slippage(
    execution: Mapping[str, Any], costs: Mapping[str, Any], side: str
) -> Decimal:
    raw = execution.get("slippage", {})
    slippage = raw if isinstance(raw, Mapping) else {}
    nested = slippage.get(side)
    nested_map = nested if isinstance(nested, Mapping) else {}
    if side == "acquisition":
        keys: tuple[str, ...] = (
            "acquisition_slippage_frac",
            "acquisition_frac",
            "entry_slippage_frac",
            "buy_slippage_frac",
        )
    else:
        keys = (
            "terminal_disposal_slippage_frac",
            "disposal_slippage_frac",
            "disposal_frac",
            "exit_slippage_frac",
            "sell_slippage_frac",
        )
    for key in keys:
        if key in slippage:
            return _rate(
                slippage[key], field=f"execution.slippage.{key}", default=Decimal(0)
            )
        if key in nested_map:
            return _rate(
                nested_map[key],
                field=f"execution.slippage.{side}.{key}",
                default=Decimal(0),
            )
        if key in costs:
            return _rate(costs[key], field=f"costs.{key}", default=Decimal(0))
    spread = slippage.get("spread_frac", nested_map.get("spread_frac", 0))
    impact = slippage.get("impact_frac", nested_map.get("impact_frac", 0))
    return _rate(
        _decimal(spread, field="execution.slippage.spread_frac")
        + _decimal(impact, field="execution.slippage.impact_frac"),
        field=f"execution.slippage.{side}",
        default=Decimal(0),
    )


def normalize_parameters(kind: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """Return the complete versioned benchmark policy for identity/execution."""
    defaults: dict[str, dict[str, Any]] = {
        "buy_and_hold": {"calibration_bars": 100},
        "fixed_grid": {"calibration_bars": 100},
        "legacy_price_drift": {
            "calibration_bars": 100,
            "range_policy": "rolling",
            "lookback": 100,
            "atr_period": 14,
            "atr_mult": 2.0,
            "recenter_drift_frac": 0.25,
            "levels": 12,
            "spacing": "arithmetic",
        },
    }
    if kind not in defaults:
        raise ValueError(f"unsupported benchmark kind: {kind}")
    unknown = sorted(set(parameters) - set(defaults[kind]))
    if unknown:
        raise ValueError(
            f"unsupported {kind} benchmark parameters: {', '.join(unknown)}"
        )
    normalized = {**defaults[kind], **parameters}
    if int(normalized["calibration_bars"]) < 2:
        raise ValueError("benchmark calibration_bars must be at least 2")
    if kind == "legacy_price_drift":
        if normalized["range_policy"] != "rolling":
            raise ValueError("legacy price-drift benchmark uses rolling range policy")
        if int(normalized["lookback"]) < 2:
            raise ValueError("legacy price-drift lookback must be at least 2")
        if int(normalized["levels"]) < 2:
            raise ValueError("legacy price-drift levels must be at least 2")
        if normalized["spacing"] not in {"arithmetic", "geometric"}:
            raise ValueError(
                "legacy price-drift spacing must be arithmetic or geometric"
            )
        if not 0 <= float(normalized["recenter_drift_frac"]) <= 5:
            raise ValueError(
                "legacy price-drift recenter fraction must be between 0 and 5"
            )
    return normalized


_GENERIC_REQUIRED_METRICS = (
    "total_return",
    "final_equity",
    "max_drawdown",
    "fees_paid",
    "equity_curve",
)
_BUY_AND_HOLD_REQUIRED_METRICS = _GENERIC_REQUIRED_METRICS + (
    "quote_asset",
    "acquisition_market_price",
    "acquisition_price",
    "acquisition_slippage_frac",
    "acquisition_fee_rate",
    "acquisition_fee_quote",
    "base_holdings",
    "terminal_disposal_market_price",
    "terminal_disposal_price",
    "terminal_disposal_slippage_frac",
    "terminal_disposal_fee_rate",
    "terminal_disposal_gross_quote_proceeds",
    "terminal_disposal_fee_quote",
    "terminal_disposal_quote_proceeds",
    "final_base_holdings",
    "final_quote_holdings",
    "terminal_disposal",
)


def _missing_required_metrics(kind: str, metrics: Mapping[str, Any] | Any) -> list[str]:
    payload = (
        metrics.model_dump(exclude_none=True)
        if hasattr(metrics, "model_dump")
        else dict(metrics)
    )
    required = (
        _BUY_AND_HOLD_REQUIRED_METRICS
        if kind == "buy_and_hold"
        else _GENERIC_REQUIRED_METRICS
    )
    return [
        field for field in required if field not in payload or payload[field] is None
    ]


def _buy_and_hold_evidence_errors(
    request: ResearchBenchmarkRequest, metrics: Mapping[str, Any] | Any
) -> list[str]:
    """Reject complete-shaped buy-and-hold evidence that contradicts its seal."""
    if request.kind != "buy_and_hold":
        return []
    payload = (
        metrics.model_dump(exclude_none=True)
        if hasattr(metrics, "model_dump")
        else dict(metrics)
    )
    errors: list[str] = []
    try:
        quote = _decimal(request.allocation.quote, field="allocation.quote")
        acquisition_fee = _decimal(
            payload["acquisition_fee_quote"], field="acquisition_fee_quote"
        )
        acquisition_rate = _decimal(
            payload["acquisition_fee_rate"], field="acquisition_fee_rate"
        )
        disposal_fee = _decimal(
            payload["terminal_disposal_fee_quote"],
            field="terminal_disposal_fee_quote",
        )
        disposal_rate = _decimal(
            payload["terminal_disposal_fee_rate"],
            field="terminal_disposal_fee_rate",
        )
        market_buy = _decimal(
            payload["acquisition_market_price"], field="acquisition_market_price"
        )
        buy_price = _decimal(payload["acquisition_price"], field="acquisition_price")
        buy_slippage = _decimal(
            payload["acquisition_slippage_frac"],
            field="acquisition_slippage_frac",
        )
        market_sell = _decimal(
            payload["terminal_disposal_market_price"],
            field="terminal_disposal_market_price",
        )
        sell_price = _decimal(
            payload["terminal_disposal_price"], field="terminal_disposal_price"
        )
        sell_slippage = _decimal(
            payload["terminal_disposal_slippage_frac"],
            field="terminal_disposal_slippage_frac",
        )
        base = _decimal(payload["base_holdings"], field="base_holdings")
        gross = _decimal(
            payload["terminal_disposal_gross_quote_proceeds"],
            field="terminal_disposal_gross_quote_proceeds",
        )
        net = _decimal(
            payload["terminal_disposal_quote_proceeds"],
            field="terminal_disposal_quote_proceeds",
        )
        sealed_costs = _economic_payload(request.costs)
        sealed_execution = _economic_payload(request.execution)
        acquisition_expected = _side_fee_rate(sealed_costs, "acquisition")
        disposal_expected = _side_fee_rate(sealed_costs, "disposal")
        if acquisition_rate != acquisition_expected:
            errors.append("acquisition fee rate contradicts sealed costs")
        if disposal_rate != disposal_expected:
            errors.append("terminal disposal fee rate contradicts sealed costs")
        if buy_slippage != _side_slippage(
            sealed_execution, sealed_costs, "acquisition"
        ):
            errors.append("acquisition slippage contradicts sealed execution")
        if sell_slippage != _side_slippage(sealed_execution, sealed_costs, "disposal"):
            errors.append("terminal disposal slippage contradicts sealed execution")
        if buy_price != market_buy * (Decimal("1") + buy_slippage):
            errors.append("acquisition price contradicts sealed evidence")
        if sell_price != market_sell * (Decimal("1") - sell_slippage):
            errors.append("terminal disposal price contradicts sealed evidence")
        if acquisition_fee != quote * acquisition_rate:
            errors.append("acquisition fee contradicts sealed allocation")
        starting_base = _decimal(
            request.starting_holdings.base, field="starting_holdings.base"
        )
        acquired_base = (quote - acquisition_fee) / buy_price
        if base != starting_base + acquired_base:
            errors.append("base holdings contradict acquisition accounting")
        final_base = _decimal(
            payload["final_base_holdings"], field="final_base_holdings"
        )
        final_quote = _decimal(
            payload["final_quote_holdings"], field="final_quote_holdings"
        )
        final_equity = _decimal(payload["final_equity"], field="final_equity")
        fees_paid = _decimal(payload["fees_paid"], field="fees_paid")
        if (
            gross != base * sell_price
            or net != gross - disposal_fee
            or disposal_fee != gross * disposal_rate
        ):
            errors.append("terminal disposal accounting contradicts sealed evidence")
        if (
            final_base != 0
            or final_quote != net
            or final_equity != net
            or fees_paid != acquisition_fee + disposal_fee
        ):
            errors.append(
                "final holdings, equity, or total fees contradict terminal accounting"
            )
        total_return = _decimal(payload["total_return"], field="total_return")
        initial_equity = quote + starting_base * market_buy
        if total_return != final_quote / initial_equity - Decimal("1"):
            errors.append("total return contradicts final quote holdings")
        equity_curve = payload.get("equity_curve")
        if not isinstance(equity_curve, list) or not equity_curve:
            errors.append("equity curve is missing")
        else:
            exact_curve = [
                _decimal(value, field=f"equity_curve[{index}]")
                for index, value in enumerate(equity_curve)
            ]
            if any(value < 0 for value in exact_curve):
                errors.append("equity curve contains negative equity")
            if exact_curve[-1] != net:
                errors.append("terminal equity curve value contradicts final equity")
            peak: Decimal | None = None
            derived_drawdown = Decimal("0")
            for value in exact_curve:
                peak = value if peak is None else max(peak, value)
                if peak > 0:
                    derived_drawdown = min(derived_drawdown, (value - peak) / peak)
            reported_drawdown = _decimal(payload["max_drawdown"], field="max_drawdown")
            if reported_drawdown != derived_drawdown:
                errors.append("maximum drawdown contradicts the equity curve")
        terminal = payload.get("terminal_disposal")
        if not isinstance(terminal, Mapping) or terminal.get("status") != "DISPOSED":
            errors.append("terminal disposal subrecord is missing or invalid")
        elif (
            any(
                _decimal(terminal.get(key), field=key)
                != _decimal(payload.get(metric), field=metric)
                for key, metric in {
                    "market_price": "terminal_disposal_market_price",
                    "execution_price": "terminal_disposal_price",
                    "gross_quote_proceeds": "terminal_disposal_gross_quote_proceeds",
                    "fee_quote": "terminal_disposal_fee_quote",
                    "net_quote_proceeds": "terminal_disposal_quote_proceeds",
                }.items()
            )
            or _decimal(terminal.get("base_quantity"), field="base_quantity") != base
        ):
            errors.append("terminal disposal subrecord contradicts headline metrics")
    except (KeyError, ValueError, TypeError, InvalidOperation) as exc:
        errors.append(f"sealed buy-and-hold accounting is invalid: {exc}")
    return errors


def benchmark_identity(request: ResearchBenchmarkRequest) -> ResearchBenchmarkIdentity:
    """Build an identity from every material benchmark dimension.

    Dict values are included as canonical content, so adding a cost, venue
    rule, or starting-holdings field is a cache miss instead of an accidental
    reuse. Candle delivery is a worker-only concern covered by dataset/range
    identities and never enters the public request contract.
    """
    parameters = normalize_parameters(request.kind, request.parameters)
    benchmark_configuration = content_identity(
        "benchmark-configuration/v1",
        {
            "kind": request.kind,
            # Configuration records are project-scoped.  The optional
            # economic identity is what permits exact completed evidence to
            # be bound by another project without putting ownership in the
            # cache key.
            "primary_configuration": (
                request.configuration_economic_identity
                or request.configuration_identity
            ),
            "parameters": parameters,
        },
    )
    evaluation = content_identity(
        "benchmark-evaluation-window/v1",
        {
            "range": request.range_identity,
            "past_only_calibration_bars": parameters["calibration_bars"],
        },
    )
    dimensions = {
        "kind": request.kind,
        "dataset": request.dataset_identity,
        "range": request.range_identity,
        "configuration": benchmark_configuration,
        "allocation": _economic_payload(request.allocation),
        "starting_holdings": _economic_payload(request.starting_holdings),
        "costs": _economic_payload(request.costs),
        "execution": _economic_payload(request.execution),
        "venue": _economic_payload(request.venue),
        "engine": request.engine_identity,
        "build": request.build_identity,
        "schema": request.schema_identity,
        "seed": request.seed,
    }
    cache_key = content_identity(CODE_IDENTITY, dimensions)
    return ResearchBenchmarkIdentity(
        kind=request.kind,
        dataset=request.dataset_identity,
        range=request.range_identity,
        evaluation=evaluation,
        configuration=benchmark_configuration,
        allocation=content_identity(
            "benchmark-allocation/v1", _economic_payload(request.allocation)
        ),
        starting_holdings=content_identity(
            "benchmark-starting-holdings/v1",
            _economic_payload(request.starting_holdings),
        ),
        costs=content_identity("benchmark-costs/v1", _economic_payload(request.costs)),
        execution=content_identity(
            "benchmark-execution/v1", _economic_payload(request.execution)
        ),
        venue=content_identity("benchmark-venue/v1", _economic_payload(request.venue)),
        engine=request.engine_identity,
        build=request.build_identity,
        schema_identity=request.schema_identity,
        seed=None if request.seed is None else f"seed:{request.seed}",
        cache_key=cache_key,
    )


def run_benchmark(
    request: ResearchBenchmarkRequest,
    *,
    records: list[dict[str, Any]],
    base_spec: dict[str, Any],
) -> dict[str, Any]:
    """Run a benchmark using canonical benchmark helpers where possible.

    Candle records and the effective primary specification arrive only from
    the backend worker after resolving the project's immutable bindings.
    """
    parameters = normalize_parameters(request.kind, request.parameters)
    calibration_bars = int(parameters["calibration_bars"])
    if len(records) <= calibration_bars:
        raise ValueError(
            "benchmark requires its past-only calibration window and at least "
            "one later evaluation candle"
        )
    calibration_records = records[:calibration_bars]
    evaluation_records = records[calibration_bars:]
    allocation = _economic_payload(request.allocation)
    starting_holdings = _economic_payload(request.starting_holdings)
    costs = _economic_payload(request.costs)
    execution = _economic_payload(request.execution)
    quote = allocation.get("quote")
    if (
        isinstance(quote, bool)
        or not isinstance(quote, (int, float, Decimal))
        or quote <= 0
    ):
        raise ValueError("benchmark allocation must contain a positive quote amount")
    quote_amount = _decimal(quote, field="allocation.quote")
    declared_cash = base_spec.get("initial_cash")
    if isinstance(declared_cash, bool) or not isinstance(declared_cash, (int, float)):
        raise ValueError(
            "benchmark allocation does not match the execution initial quote allocation"
        )
    if _decimal(declared_cash, field="base_spec.initial_cash") != quote_amount:
        raise ValueError(
            "benchmark allocation does not match the execution initial quote allocation"
        )
    if request.kind == "buy_and_hold":
        closes = [
            _decimal(row["close"], field="benchmark.close")
            for row in evaluation_records
            if isinstance(row, dict) and row.get("close") is not None
        ]
        if not closes or any(close <= 0 for close in closes):
            raise ValueError(
                "buy-and-hold benchmark has no valid backend candle/allocation data"
            )

        starting_quote = _decimal(
            starting_holdings.get("quote", quote_amount),
            field="starting_holdings.quote",
        )
        starting_base = _decimal(
            starting_holdings.get("base", 0), field="starting_holdings.base"
        )
        if starting_quote != quote_amount:
            raise ValueError(
                "benchmark starting quote holdings do not match the declared allocation"
            )
        if starting_base < 0:
            raise ValueError("benchmark starting base holdings cannot be negative")
        allocated_base = _decimal(allocation.get("base", 0), field="allocation.base")
        if starting_base != allocated_base:
            raise ValueError(
                "benchmark starting base holdings do not match the declared allocation"
            )

        acquisition_fee_rate = _side_fee_rate(costs, "acquisition")
        disposal_fee_rate = _side_fee_rate(costs, "disposal")
        acquisition_slippage = _side_slippage(execution, costs, "acquisition")
        disposal_slippage = _side_slippage(execution, costs, "disposal")
        result = buy_and_hold_with_terminal_disposal(
            closes,
            quote_amount,
            acquisition_fee_rate=acquisition_fee_rate,
            disposal_fee_rate=disposal_fee_rate,
            acquisition_slippage_frac=acquisition_slippage,
            disposal_slippage_frac=disposal_slippage,
            starting_base=starting_base,
        )
        result["quote_asset"] = allocation.get("quote_asset")
        result["terminal_disposal"] = {
            "status": "DISPOSED",
            "base_quantity": result["base_holdings"],
            "market_price": result["terminal_disposal_market_price"],
            "execution_price": result["terminal_disposal_price"],
            "gross_quote_proceeds": result["terminal_disposal_gross_quote_proceeds"],
            "fee_quote": result["terminal_disposal_fee_quote"],
            "net_quote_proceeds": result["terminal_disposal_quote_proceeds"],
        }
        return result
    fees = {
        key: value for key, value in request.costs.items() if key in {"maker", "taker"}
    }
    fees = _engine_float_mapping(
        fees or dict(base_spec.get("fees", {})),
        ("maker", "taker"),
        field_prefix="costs",
    )
    raw_slippage = execution.get("slippage", base_spec.get("slippage", {}))
    slippage = (
        {
            key: value
            for key, value in raw_slippage.items()
            if key in {"spread_frac", "impact_frac"}
        }
        if isinstance(raw_slippage, dict)
        else dict(base_spec.get("slippage", {}))
    )
    slippage = _engine_float_mapping(
        slippage,
        ("spread_frac", "impact_frac"),
        field_prefix="execution.slippage",
    )
    raw_fill = execution.get("fill", base_spec.get("fill", {}))
    fill = (
        {
            key: value
            for key, value in raw_fill.items()
            if key in {"mode", "fill_on_touch", "fill_gaps_at_open", "participation"}
        }
        if isinstance(raw_fill, dict)
        else dict(base_spec.get("fill", {}))
    )
    fill = _engine_float_mapping(
        fill,
        ("participation",),
        field_prefix="execution.fill",
    )
    raw_venue = _economic_payload(request.venue) or base_spec.get("exchange_rules", {})
    venue = (
        {
            key: value
            for key, value in raw_venue.items()
            if key in {"enabled", "tick_size", "step_size", "min_qty", "min_notional"}
        }
        if isinstance(raw_venue, dict)
        else dict(base_spec.get("exchange_rules", {}))
    )
    venue = _engine_float_mapping(
        venue,
        ("tick_size", "step_size", "min_qty", "min_notional"),
        field_prefix="venue",
    )
    spec = {
        **base_spec,
        "initial_cash": float(quote),
        "fees": fees,
        "slippage": slippage,
        "fill": fill,
        "exchange_rules": venue,
        "data": {
            "kind": "dataframe",
            "records": evaluation_records,
            # The legacy rolling/ATR policies need the declared past-only
            # calibration history to warm their indicators, but execution and
            # reported metrics begin at the evaluation boundary.
            "calibration_records": calibration_records,
        },
    }
    grid = dict(spec.get("grid") or {})
    if request.kind == "fixed_grid":
        grid.pop("regime", None)
        grid.update({"adaptation_mode": "fixed", "adaptive": False})
        for field in (
            "range_policy",
            "lookback",
            "atr_period",
            "atr_mult",
            "recenter_drift_frac",
        ):
            grid.pop(field, None)
        calibration = [float(row["close"]) for row in calibration_records]
        if min(calibration) >= max(calibration):
            raise ValueError("fixed-grid calibration did not produce a non-empty range")
        grid["lower"] = min(calibration)
        grid["upper"] = max(calibration)
        grid.setdefault("levels", 12)
        grid.setdefault("spacing", "arithmetic")
    elif request.kind == "legacy_price_drift":
        grid.pop("regime", None)
        grid.update(
            {
                "adaptation_mode": "legacy_price_drift",
                "adaptive": True,
                "range_policy": parameters["range_policy"],
                "lookback": parameters["lookback"],
                "atr_period": parameters["atr_period"],
                "atr_mult": parameters["atr_mult"],
                "recenter_drift_frac": parameters["recenter_drift_frac"],
                "levels": parameters["levels"],
                "spacing": parameters["spacing"],
            }
        )
    else:
        raise ValueError(f"unsupported benchmark kind: {request.kind}")
    spec["grid"] = grid
    result = run_backtest(spec, include_trades=True)
    engine_metrics = result["metrics"]
    return {
        "label": request.kind,
        "total_return": engine_metrics.get("total_return", 0.0),
        "final_equity": engine_metrics.get(
            "final_equity", result.get("final_equity")
        ),
        "max_drawdown": engine_metrics.get("max_drawdown", 0.0),
        "fees_paid": engine_metrics.get("fees_paid", result.get("fees_paid", 0.0)),
        "equity_curve": result.get("equity_curve", []),
        "trades": result.get("trades", []),
        "policy": (
            "static-bounds/past-only-calibration-window/v1"
            if request.kind == "fixed_grid"
            else "legacy-price-drift/rolling-donchian-recenter/v1"
        ),
    }


def completed_artifact(
    request: ResearchBenchmarkRequest,
    metrics: dict[str, Any],
    *,
    created_at: datetime | None = None,
    provenance: dict[str, Any] | None = None,
    cache_hit: bool = False,
    cached_from_artifact_id: str | None = None,
) -> ResearchBenchmarkArtifact:
    identity = benchmark_identity(request)
    missing_metrics = _missing_required_metrics(request.kind, metrics)
    supplied_provenance = dict(provenance or {})
    evidence_errors = _buy_and_hold_evidence_errors(request, metrics)
    computed = (
        bool(supplied_provenance.pop("computed", True))
        and not missing_metrics
        and not evidence_errors
    )
    unverified_sections = list(supplied_provenance.pop("unverified_sections", []))
    if missing_metrics:
        unverified_sections.append(
            "required benchmark metrics are incomplete: " + ", ".join(missing_metrics)
        )
    if evidence_errors:
        unverified_sections.extend(evidence_errors)
    return ResearchBenchmarkArtifact(
        artifact_id=identity.cache_key,
        benchmark_kind=request.kind,
        identity=identity,
        status="COMPLETED",
        metrics=ResearchBenchmarkMetrics.model_validate(metrics),
        provenance=ResearchBenchmarkProvenance.model_validate(
            {
                "computed": computed,
                "source": "canonical_engine",
                "unverified_sections": unverified_sections,
                **supplied_provenance,
            }
        ),
        request=request,
        created_at=created_at or datetime.now(timezone.utc),
        eligible_for_comparison=computed,
        cache_hit=cache_hit,
        cached_from_artifact_id=cached_from_artifact_id,
    )


def project_benchmark_artifact_id(request: ResearchBenchmarkRequest) -> str:
    """Return the durable storage identity for project-owned benchmark evidence.

    The benchmark cache key remains the identity of the computation.  The
    stored artifact id additionally binds that immutable evidence to the
    project that requested it, so an equivalent request in another project
    cannot read or overwrite the first project's artifact record.
    """
    return content_identity(
        "project-benchmark-artifact/v1",
        {
            "project": request.project_id,
            "cache_key": benchmark_identity(request).cache_key,
        },
    )


def historical_artifact(
    request: ResearchBenchmarkRequest,
    metrics: dict[str, Any],
    *,
    source_provenance: dict[str, Any] | None = None,
    verified: bool = False,
    artifact_id: str | None = None,
    created_at: datetime | None = None,
) -> ResearchBenchmarkArtifact:
    """Preserve an old drift result without granting comparison eligibility."""
    identity = benchmark_identity(request)
    return ResearchBenchmarkArtifact(
        artifact_id=artifact_id or f"historical:{uuid4()}",
        benchmark_kind=request.kind,
        identity=identity,
        status="HISTORICAL" if verified else "UNVERIFIED",
        metrics=ResearchBenchmarkMetrics.model_validate(metrics),
        provenance=ResearchBenchmarkProvenance.model_validate(
            {
                "computed": False,
                "source": "historical_import",
                "limitations": [
                    "legacy drift-adaptive execution is not regime-aware",
                    "not eligible for quantitative comparison or promotion",
                ],
                **(source_provenance or {}),
            }
        ),
        request=request,
        created_at=created_at or datetime.now(timezone.utc),
        historical=True,
        eligible_for_comparison=False,
    )


def audited_legacy_drift_artifact() -> ResearchBenchmarkArtifact:
    """Return the immutable, explicitly unverified XRPEUR audit benchmark."""
    source_run_id = "441e95df-73c5-4280-8405-ec6a4370df13"
    request = ResearchBenchmarkRequest(
        kind="legacy_price_drift",
        parameters={
            "range_policy": "rolling",
            "lookback": 100,
            "recenter_drift_frac": 0.25,
            "levels": 12,
            "spacing": "arithmetic",
        },
        data_selection_id="historical-unverified:441e95df-data-selection",
        dataset_identity="historical-unverified:binance-spot-xrpeur-1m",
        range_identity="historical:2022-01-01/2023-03-01",
        configuration_identity=f"historical-run:{source_run_id}",
        allocation=ResearchBenchmarkAllocation(
            quote=Decimal("10000"), quote_asset="EUR"
        ),
        starting_holdings=ResearchBenchmarkHoldings(
            base=Decimal("0"), quote=Decimal("10000"), quote_asset="EUR"
        ),
        costs=ResearchBenchmarkCosts.model_validate(
            {"fees_paid_eur": 5_386.60, "rate_identity": "unverified"}
        ),
        execution=ResearchBenchmarkExecution.model_validate(
            {
                "range": "rolling-donchian-style",
                "transition": "drift-triggered-teardown-rebuild",
                "confirmation": "none",
                "persistence": "none",
            }
        ),
        venue=ResearchBenchmarkVenue.model_validate(
            {"venue": "binance", "market": "spot", "rules_identity": "unverified"}
        ),
        engine_identity="historical-gridlab-engine:unverified",
        build_identity="historical-build:unverified",
        schema_identity="historical-studio-backtest-run",
        project_id="historical-import",
    )
    return historical_artifact(
        request,
        {
            "net_return": -0.7175,
            "final_equity": 2825.21,
            "max_drawdown": -0.7232,
            "completed_trades": 67_198,
            "fees_paid": 5386.60,
            "epoch_count": 2298,
            "transition_count": 2297,
        },
        artifact_id=f"historical:{source_run_id}",
        created_at=datetime(2026, 8, 3, tzinfo=timezone.utc),
        verified=False,
        source_provenance={
            "audit_report": "analysis-reports/adaptive-grid-experiment-441e95df-analysis.md",
            "source_run_id": source_run_id,
            "dataset": {
                "symbol": "XRPEUR",
                "interval": "1m",
                "start": "2022-01-01T00:00:00Z",
                "end": "2023-03-01T00:00:00Z",
                "candle_count": 610_560,
            },
            "unverified_fields": [
                "dataset_identity",
                "range_identity",
                "fee_rate_identity",
                "venue_rules_identity",
                "engine_build_identity",
            ],
        },
    )


def compare_artifacts(
    artifacts: list[ResearchBenchmarkArtifact],
    *,
    required_artifact_ids: list[str] | None = None,
    jobs: list[Any] | None = None,
) -> dict[str, Any]:
    """Return exact incompatibility dimensions instead of ranking unlike data.

    A project selection is a promise that every listed identity is available.
    Comparison therefore stays unavailable until all selected artifacts have
    materialized as completed, eligible evidence; one completed artifact must
    not make a partially queued selection appear comparable.
    """
    mismatches: dict[str, list[str]] = {}
    if not artifacts:
        mismatches["availability"] = ["no_artifacts"]
    dimensions = (
        "dataset",
        "range",
        "evaluation",
        "allocation",
        "starting_holdings",
        "costs",
        "execution",
        "venue",
        "engine",
        "build",
        "schema_identity",
    )
    required = set(required_artifact_ids or [])
    present = {
        identifier
        for item in artifacts
        for identifier in (item.artifact_id, item.identity.cache_key)
    }
    missing = sorted(required - present)
    if missing:
        mismatches.setdefault("availability", []).extend(missing)
        mismatches["availability"] = sorted(set(mismatches["availability"]))
    if jobs:
        pending = sorted(
            job.identity.cache_key for job in jobs if job.status != "COMPLETED"
        )
        if pending:
            mismatches["lifecycle"] = pending
    for dimension in dimensions:
        values = {getattr(item.identity, dimension) for item in artifacts}
        if len(values) > 1:
            mismatches[dimension] = sorted(values)
    economic_configurations = {
        item.request.configuration_economic_identity
        or item.request.configuration_identity
        for item in artifacts
        if item.request is not None
    }
    if len(economic_configurations) > 1:
        mismatches["configuration"] = sorted(economic_configurations)
    incomplete = sorted(
        f"{item.artifact_id}:{item.status}"
        for item in artifacts
        if item.status != "COMPLETED"
    )
    if incomplete:
        mismatches["status"] = incomplete
    if any(not item.eligible_for_comparison for item in artifacts):
        mismatches["eligibility"] = [
            item.artifact_id for item in artifacts if not item.eligible_for_comparison
        ]
    if any(item.historical or not item.provenance.computed for item in artifacts):
        mismatches["provenance"] = [
            item.artifact_id
            for item in artifacts
            if item.historical or not item.provenance.computed
        ]
    return {"comparable": not mismatches, "mismatches": mismatches}


def economic_configuration_identity(effective: Mapping[str, Any]) -> str:
    """Identify configuration economics without project ownership metadata."""
    return content_identity(
        "benchmark-primary-configuration/v1",
        {"effective": _economic_payload(effective)},
    )


def project_benchmark_expectations(
    effective: Mapping[str, Any], selection: Any
) -> dict[str, Any]:
    """Build the shared benchmark inputs from the bound primary run."""
    declared_quote = effective.get("initial_cash")
    if isinstance(declared_quote, bool) or not isinstance(declared_quote, (int, float)):
        raise ValueError("bound configuration has no valid declared quote allocation")
    quote = Decimal(str(declared_quote))
    quote_asset = selection.quote_asset
    return {
        "dataset_identity": selection.dataset_identity,
        "range_identity": selection.range_identity,
        "configuration_economic_identity": economic_configuration_identity(effective),
        "allocation": ResearchBenchmarkAllocation(
            quote=quote, quote_asset=quote_asset, base=Decimal("0")
        ),
        "starting_holdings": {
            "base": Decimal("0"),
            "quote": quote,
            "quote_asset": quote_asset,
            "bootstrap": effective.get("bootstrap", {}),
        },
        "costs": ResearchBenchmarkCosts.model_validate(
            effective.get("fees", {})
        ).model_dump(exclude_none=True),
        "execution": ResearchBenchmarkExecution.model_validate(
            {
                "fill": effective.get("fill", {}),
                "slippage": effective.get("slippage", {}),
            }
        ).model_dump(exclude_none=True),
        "venue": ResearchBenchmarkVenue.model_validate(
            effective.get("exchange_rules", {})
        ).model_dump(exclude_none=True),
        "engine_identity": ENGINE_IDENTITY,
        "build_identity": BUILD_IDENTITY,
        "schema_identity": SCHEMA_IDENTITY,
    }


def benchmark_selection_admission_errors(
    selection: Any,
    *,
    artifacts: list[ResearchBenchmarkArtifact],
    jobs: list[Any],
    expected: Mapping[str, Any] | None = None,
) -> list[str]:
    """Return actionable reasons a project selection cannot enter research.

    Admission is project scoped.  A completed artifact is valid only when its
    sealed request belongs to the requesting project; active jobs are also
    considered only when they belong to that project.
    """
    expected = expected or {}
    references = list(selection.artifact_ids)
    artifact_by_reference = {
        reference: artifact
        for artifact in artifacts
        if artifact.request is not None
        and artifact.request.project_id == selection.project_id
        for reference in (artifact.artifact_id, artifact.identity.cache_key)
    }
    selected: list[ResearchBenchmarkArtifact] = []
    selected_jobs: list[Any] = []
    errors: list[str] = []
    for reference in references:
        artifact = artifact_by_reference.get(reference)
        artifact_cache_key = (
            artifact.identity.cache_key if artifact is not None else None
        )
        related_jobs = [
            job
            for job in jobs
            if job.request.project_id == selection.project_id
            and (
                job.id == reference
                or job.identity.cache_key == reference
                or job.identity.cache_key == artifact_cache_key
            )
        ]
        selected_jobs.extend(related_jobs)
        if artifact is None:
            if related_jobs:
                latest = sorted(related_jobs, key=lambda job: job.updated_at)[-1]
                if latest.status == "COMPLETED":
                    errors.append(
                        f"benchmark {reference} completed without a sealed artifact"
                    )
                else:
                    errors.append(
                        f"benchmark {reference} is {latest.status.lower()}; "
                        "wait for a completed comparable artifact"
                    )
            else:
                errors.append(
                    f"benchmark {reference} is missing; bind a completed comparable artifact"
                )
            continue
        selected.append(artifact)
        if artifact.status != "COMPLETED":
            errors.append(
                f"benchmark {reference} has lifecycle status {artifact.status}; "
                "only COMPLETED evidence is comparable"
            )
        if artifact.historical or not artifact.provenance.computed:
            errors.append(
                f"benchmark {reference} provenance is unverified; "
                "historical or unverified evidence cannot be compared"
            )
        if not artifact.eligible_for_comparison:
            errors.append(
                f"benchmark {reference} is ineligible for comparison; "
                "use a completed eligible artifact"
            )
        missing_metrics = _missing_required_metrics(
            artifact.benchmark_kind, artifact.metrics
        )
        if missing_metrics:
            errors.append(
                f"benchmark {reference} evidence is incomplete: missing metrics "
                + ", ".join(missing_metrics)
            )
        request = artifact.request
        if request is None:
            errors.append(
                f"benchmark {reference} provenance is incomplete: sealed backend request is unavailable"
            )
            continue
        for evidence_error in _buy_and_hold_evidence_errors(request, artifact.metrics):
            errors.append(
                f"benchmark {reference} evidence is contradictory: {evidence_error}"
            )
        try:
            sealed_identity = benchmark_identity(request)
        except ValueError as exc:
            errors.append(f"benchmark {reference} provenance is invalid: {exc}")
        else:
            if sealed_identity != artifact.identity:
                errors.append(
                    f"benchmark {reference} provenance is incompatible with its sealed identity"
                )
        field_expectations = {
            "dataset_identity": expected.get("dataset_identity"),
            "range_identity": expected.get("range_identity"),
            "allocation": expected.get("allocation"),
            "starting_holdings": expected.get("starting_holdings"),
            "costs": expected.get("costs"),
            "execution": expected.get("execution"),
            "venue": expected.get("venue"),
            "engine_identity": expected.get("engine_identity"),
            "build_identity": expected.get("build_identity"),
            "schema_identity": expected.get("schema_identity"),
        }
        for field, expected_value in field_expectations.items():
            if expected_value is None:
                continue
            if field.endswith("_identity"):
                actual_value = getattr(request, field)
            else:
                actual_value = _economic_payload(getattr(request, field))
                expected_value = _economic_payload(expected_value)
            if actual_value != expected_value:
                dimension = {
                    "dataset_identity": "dataset",
                    "range_identity": "range",
                    "engine_identity": "engine",
                    "build_identity": "build",
                    "schema_identity": "schema",
                }.get(field, field)
                errors.append(f"benchmark {reference} is incompatible on {dimension}")
        expected_configuration = expected.get("configuration_economic_identity")
        if expected_configuration is not None:
            if request.configuration_economic_identity != expected_configuration:
                errors.append(f"benchmark {reference} is incompatible on configuration")

    comparison = compare_artifacts(
        selected,
        required_artifact_ids=references,
        jobs=selected_jobs,
    )
    for dimension, values in comparison["mismatches"].items():
        # The per-artifact checks above provide lifecycle/provenance details;
        # this summary captures mutual incompatibility between selected rows.
        if dimension in {
            "status",
            "eligibility",
            "provenance",
            "availability",
            "lifecycle",
        }:
            continue
        errors.append(
            f"selected benchmarks are incompatible on {dimension}: "
            f"{', '.join(map(str, values))}"
        )
    return list(dict.fromkeys(errors))
