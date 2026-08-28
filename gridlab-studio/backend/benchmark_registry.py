"""Backend-owned benchmark identities, artifacts, and execution seam.

Benchmarks are diagnostic evidence.  This module deliberately keeps identity
construction separate from execution so a durable worker can be resumed while
the canonical engine remains the only producer of economic metrics.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from backend.schemas import (
    ResearchBenchmarkArtifact,
    ResearchBenchmarkIdentity,
    ResearchBenchmarkRequest,
)
from gridlab.canonical._identity import content_identity
from gridlab.results.benchmarks import buy_and_hold
from gridlab.api.facade import run_backtest


CODE_IDENTITY = "gridlab/research-benchmark/v1"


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
        raise ValueError(f"unsupported {kind} benchmark parameters: {', '.join(unknown)}")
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
            raise ValueError("legacy price-drift spacing must be arithmetic or geometric")
        if not 0 <= float(normalized["recenter_drift_frac"]) <= 5:
            raise ValueError("legacy price-drift recenter fraction must be between 0 and 5")
    return normalized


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
            "primary_configuration": request.configuration_identity,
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
        "allocation": request.allocation,
        "starting_holdings": request.starting_holdings,
        "costs": request.costs,
        "execution": request.execution,
        "venue": request.venue,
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
        allocation=content_identity("benchmark-allocation/v1", request.allocation),
        starting_holdings=content_identity(
            "benchmark-starting-holdings/v1", request.starting_holdings
        ),
        costs=content_identity("benchmark-costs/v1", request.costs),
        execution=content_identity("benchmark-execution/v1", request.execution),
        venue=content_identity("benchmark-venue/v1", request.venue),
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
    if request.kind == "buy_and_hold":
        closes = [
            row.get("close")
            for row in evaluation_records
            if isinstance(row, dict)
        ]
        quote = request.allocation.get("quote")
        if closes and isinstance(quote, (int, float)) and quote > 0:
            return buy_and_hold(closes, float(quote), float(request.costs.get("taker", 0.0005)))
        raise ValueError("buy-and-hold benchmark has no valid backend candle/allocation data")
    spec = {**base_spec, "data": {"kind": "dataframe", "records": records}}
    grid = dict(spec.get("grid") or {})
    if request.kind == "fixed_grid":
        grid.pop("regime", None)
        grid.update({"adaptation_mode": "fixed", "adaptive": False})
        for field in ("range_policy", "lookback", "atr_period", "atr_mult", "recenter_drift_frac"):
            grid.pop(field, None)
        calibration = [float(row["close"]) for row in calibration_records]
        if min(calibration) >= max(calibration):
            raise ValueError("fixed-grid calibration did not produce a non-empty range")
        grid["lower"] = min(calibration)
        grid["upper"] = max(calibration)
        grid.setdefault("levels", 12)
        grid.setdefault("spacing", "arithmetic")
        records = evaluation_records
    elif request.kind == "legacy_price_drift":
        grid.pop("regime", None)
        grid.update({
            "adaptation_mode": "legacy_price_drift",
            "adaptive": True,
            "range_policy": parameters["range_policy"],
            "lookback": parameters["lookback"],
            "atr_period": parameters["atr_period"],
            "atr_mult": parameters["atr_mult"],
            "recenter_drift_frac": parameters["recenter_drift_frac"],
            "levels": parameters["levels"],
            "spacing": parameters["spacing"],
        })
        records = evaluation_records
    else:
        raise ValueError(f"unsupported benchmark kind: {request.kind}")
    spec["grid"] = grid
    spec["data"] = {"kind": "dataframe", "records": records}
    result = run_backtest(spec, include_trades=True)
    return {
        "label": request.kind,
        "total_return": result["metrics"].get("total_return", 0.0),
        "final_equity": result.get("final_equity"),
        "max_drawdown": result["metrics"].get("max_drawdown", 0.0),
        "fees_paid": result.get("fees_paid", 0.0),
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
    return ResearchBenchmarkArtifact(
        artifact_id=identity.cache_key,
        benchmark_kind=request.kind,
        identity=identity,
        status="COMPLETED",
        metrics=metrics,
        provenance={
            "computed": True,
            "source": "canonical_engine",
            **(provenance or {}),
        },
        created_at=created_at or datetime.now(timezone.utc),
        eligible_for_comparison=True,
        cache_hit=cache_hit,
        cached_from_artifact_id=cached_from_artifact_id,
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
        metrics=metrics,
        provenance={
            "computed": False,
            "source": "historical_import",
            "limitations": [
                "legacy drift-adaptive execution is not regime-aware",
                "not eligible for quantitative comparison or promotion",
            ],
            **(source_provenance or {}),
        },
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
        allocation={"quote": 10_000, "quote_asset": "EUR"},
        starting_holdings={"base": 0, "quote": 10_000},
        costs={"fees_paid_eur": 5_386.60, "rate_identity": "unverified"},
        execution={
            "range": "rolling-donchian-style",
            "transition": "drift-triggered-teardown-rebuild",
            "confirmation": "none",
            "persistence": "none",
        },
        venue={"venue": "binance", "market": "spot", "rules_identity": "unverified"},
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
) -> dict[str, Any]:
    """Return exact incompatibility dimensions instead of ranking unlike data."""
    if not artifacts:
        return {"comparable": False, "mismatches": ["no_artifacts"]}
    dimensions = (
        "dataset", "range", "evaluation", "allocation", "starting_holdings", "costs",
        "execution", "venue", "engine", "build", "schema_identity",
    )
    mismatches: dict[str, list[str]] = {}
    for dimension in dimensions:
        values = {getattr(item.identity, dimension) for item in artifacts}
        if len(values) > 1:
            mismatches[dimension] = sorted(values)
    if any(not item.eligible_for_comparison for item in artifacts):
        mismatches["eligibility"] = [item.artifact_id for item in artifacts if not item.eligible_for_comparison]
    return {"comparable": not mismatches, "mismatches": mismatches}
