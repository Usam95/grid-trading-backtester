"""Grid Lab durable run helpers and replay evidence assembly."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, cast

from fastapi import HTTPException

from backend.presets import PRESET_INDEX
from backend.schemas import (
    DatasetBrowserResponse,
    GridLabActionOption,
    GridLabArchiveSyncGuidance,
    GridLabDatasetSelectionResponse,
    GridLabIndicatorSnapshotEvidence,
    GridLabEpochEvidence,
    GridLabEvidenceProvenance,
    GridLabRunConfigurationEvidence,
    GridLabRunDatasetEvidence,
    GridLabRunEngineEvidence,
    GridLabRunEvidence,
    GridLabRunJob,
    GridLabRunJobIdentity,
    GridLabRunRequest,
    RegimeConfigurationPresentation,
    StudioConfiguration,
    StudioVerifiedRange,
    SynchronizedProductionDatasetEvidence,
)
from backend.studio_analysis import DatasetAnalysisService
from backend.studio_runs import SqliteStudioRunStore
from gridlab.api.facade import BacktestSpec, _build_config, _build_strategy
from gridlab.api.facade import result_to_dict as facade_result_to_dict
from gridlab.config import ACTION_OPTIONS, RegimeAdaptationConfig
from gridlab.data.binance_panel import (
    create_production_snapshot_manifest,
    load_production_snapshot_candles,
    read_synchronized_production_archive,
)
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from gridlab.results.benchmarks import buy_and_hold, dca_benchmark
from gridlab.results.metrics import compute_metrics


def build_gridlab_studio_configuration() -> StudioConfiguration:
    regime_defaults = RegimeAdaptationConfig()
    return StudioConfiguration(
        default_spec=PRESET_INDEX["spot-neutral-range"]["spec"],
        adaptation_modes=["fixed", "legacy_price_drift", "regime_aware"],
        spacing=["geometric", "arithmetic"],
        data_regimes=["range", "trend", "random"],
        regime_defaults=RegimeConfigurationPresentation.model_validate(
            {
                "schema_version": regime_defaults.schema_version,
                "adaptation_mode": "regime_aware",
                "range_policy": regime_defaults.range_policy,
                "range_lookback_bars": regime_defaults.range_lookback_bars,
                "range_atr_multiplier": regime_defaults.range_atr_multiplier,
                "spacing_atr_multiplier": regime_defaults.spacing_atr_multiplier,
                "indicators": asdict(regime_defaults.indicators),
                "gates": asdict(regime_defaults.gates),
                "action_policy": asdict(regime_defaults.action_policy),
                "fingerprint": regime_defaults.fingerprint,
            }
        ),
        action_options=[
            GridLabActionOption.model_validate(option) for option in ACTION_OPTIONS
        ],
    )


def _canonical_identity(kind: str, value: Any) -> str:
    payload = json.dumps(
        value, sort_keys=True, separators=(",", ":"), default=str
    ).encode()
    return f"{kind}:sha256:{hashlib.sha256(payload).hexdigest()}"


def _coerce_datetime(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


def _range_identity(dataset_id: str, start: datetime, end: datetime) -> str:
    return hashlib.sha256(
        f"{dataset_id}:{start.isoformat()}:{end.isoformat()}".encode()
    ).hexdigest()


def _selection_identity(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        str(
            (
                payload["dataset_id"],
                payload["symbol"],
                payload["requested_range"],
                payload["readiness"],
                payload["actual_admitted_bytes"],
                tuple(payload["partition_identities"]),
                tuple(payload["verified_range_identities"]),
                tuple(payload["pending_partition_months"]),
                tuple(payload["blocking_reasons"]),
            )
        ).encode()
    ).hexdigest()


def _verified_range_within(
    range_item: dict[str, Any], verified_ranges: list[dict[str, Any]]
) -> dict[str, Any] | None:
    start = _coerce_datetime(range_item["start"])
    end = _coerce_datetime(range_item["end"])
    return next(
        (
            verified
            for verified in verified_ranges
            if _coerce_datetime(verified["start"]) <= start
            and end <= _coerce_datetime(verified["end"])
        ),
        None,
    )


def resolve_gridlab_dataset_selection(
    browser: dict[str, Any],
    panel: dict[str, Any],
    symbol: str,
    start: datetime,
    end: datetime,
    *,
    strict_replay: bool = False,
    dataset_identity: str | None = None,
    range_identity: str | None = None,
) -> GridLabDatasetSelectionResponse:
    dataset = next(
        (item for item in browser["datasets"] if item["symbol"] == symbol), None
    )
    panel_dataset = next(
        (item for item in panel.get("datasets", []) if item["symbol"] == symbol),
        None,
    )
    guidance = {
        "list_jobs_path": "/api/studio/archives/binance/eur/synchronize/jobs",
        "create_job_path": "/api/studio/archives/binance/eur/synchronize/jobs",
        "create_symbol_job_path": f"/api/studio/archives/binance/eur/synchronize/jobs?symbol={symbol}",
    }
    if dataset is None:
        response = GridLabDatasetSelectionResponse(
            browser=DatasetBrowserResponse.model_validate(browser),
            dataset=None,
            selected_range=None,
            dataset_identity=hashlib.sha256(
                f"unavailable:{symbol}:{start.isoformat()}:{end.isoformat()}".encode()
            ).hexdigest(),
            range_identity=_range_identity(symbol, start, end),
            readiness="unavailable",
            strict_replay=strict_replay,
            actual_admitted_bytes=0,
            estimated_pending_download_bytes=0,
            estimated_pending_storage_bytes=0,
            blocking_reasons=[f"{symbol} is not available in the synchronized archive"],
            archive_sync=GridLabArchiveSyncGuidance.model_validate(guidance),
        )
        if strict_replay:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"{symbol} is not available in the synchronized archive; "
                    "use /api/studio/archives/binance/eur/synchronize/jobs"
                ),
            )
        return response

    requested_range = {"start": start, "end": end}
    requested_range_identity = _range_identity(dataset["dataset_id"], start, end)
    verified_range = _verified_range_within(requested_range, dataset["verified_ranges"])
    analysis_range = _verified_range_within(requested_range, dataset["analysis_ranges"])
    readiness = "ready" if verified_range is not None else "pending"
    blocking_reasons = list(dataset.get("blocking_reasons", []))
    if dataset["readiness"] == "blocked":
        readiness = "blocked"
    elif dataset["pending_partition_months"] and verified_range is None:
        readiness = "pending"
    elif verified_range is None and not analysis_range:
        readiness = "unavailable"
        if not blocking_reasons:
            blocking_reasons = [f"{symbol} does not cover the requested range"]
    elif verified_range is None and dataset["validation"]["status"] == "partial":
        readiness = "pending"
    if dataset["validation"]["status"] == "blocked":
        readiness = "blocked"
    selected_range = (
        {
            "start": start,
            "end": end,
            "identity": requested_range_identity,
            "start_open_price": verified_range.get("start_open_price")
            if verified_range
            else None,
            "end_close_price": verified_range.get("end_close_price")
            if verified_range
            else None,
        }
        if verified_range is not None
        else None
    )
    dataset_payload = {
        "dataset_id": dataset["dataset_id"],
        "symbol": dataset["symbol"],
        "requested_range": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "identity": requested_range_identity,
        },
        "readiness": readiness,
        "actual_admitted_bytes": dataset["stored_bytes"],
        "partition_identities": dataset.get("partition_identities", []),
        "verified_range_identities": [
            range_item.get("identity")
            for range_item in dataset.get("verified_ranges", [])
        ],
        "pending_partition_months": dataset.get("pending_partition_months", []),
        "blocking_reasons": blocking_reasons,
    }
    computed_identity = _selection_identity(dataset_payload)
    if dataset_identity is not None and dataset_identity != computed_identity:
        raise HTTPException(
            status_code=400,
            detail="dataset identity mismatch; the selected range was not silently re-resolved",
        )
    if range_identity is not None and range_identity != requested_range_identity:
        raise HTTPException(
            status_code=400,
            detail="range identity mismatch; the selected range was not silently re-resolved",
        )
    if strict_replay and readiness != "ready":
        raise HTTPException(
            status_code=400,
            detail=(
                f"strict replay requires a verified range for {symbol}; "
                f"missing or blocked data can be synchronized via "
                f"/api/studio/archives/binance/eur/synchronize/jobs?symbol={symbol}"
            ),
        )
    return GridLabDatasetSelectionResponse(
        browser=DatasetBrowserResponse.model_validate(browser),
        dataset=(
            SynchronizedProductionDatasetEvidence.model_validate(
                {
                    "symbol": dataset["symbol"],
                    "dataset_id": dataset["dataset_id"],
                    "quote_asset": dataset["quote_asset"],
                    "display_order": panel_dataset["display_order"]
                    if panel_dataset
                    else 1,
                    "interval": dataset["interval"],
                    "coverage": dataset["coverage"],
                    "local_coverage": dataset["local_coverage"],
                    "total_rows": dataset["total_rows"],
                    "stored_bytes": dataset["stored_bytes"],
                    "estimated_download_bytes": dataset["estimated_download_bytes"],
                    "estimated_additional_storage_bytes": dataset[
                        "estimated_additional_storage_bytes"
                    ],
                    "partition_count": dataset["partition_count"],
                    "partition_identities": dataset["partition_identities"],
                    "pending_partition_months": dataset["pending_partition_months"],
                    "analysis_ranges": dataset["analysis_ranges"],
                    "verified_ranges": dataset["verified_ranges"],
                    "partitions": panel_dataset["partitions"] if panel_dataset else [],
                    "quality_findings": dataset["quality_findings"],
                    "validation": dataset["validation"],
                    "readiness": dataset["readiness"],
                    "blocking_reasons": dataset["blocking_reasons"],
                    "archive_id": panel["archive_id"],
                    "freshness": panel["retrieved_at"],
                }
            )
            if dataset is not None
            else None
        ),
        selected_range=(
            StudioVerifiedRange.model_validate(selected_range)
            if selected_range is not None
            else None
        ),
        dataset_identity=computed_identity,
        range_identity=requested_range_identity,
        readiness=cast(
            Literal["ready", "pending", "blocked", "unavailable"], readiness
        ),
        strict_replay=strict_replay,
        actual_admitted_bytes=dataset["stored_bytes"],
        estimated_pending_download_bytes=dataset["estimated_download_bytes"],
        estimated_pending_storage_bytes=dataset["estimated_additional_storage_bytes"],
        blocking_reasons=blocking_reasons,
        archive_sync=GridLabArchiveSyncGuidance.model_validate(guidance),
    )


def resolve_gridlab_submission_selection(
    request: GridLabRunRequest,
    browser: dict[str, Any],
    panel: dict[str, Any],
) -> GridLabDatasetSelectionResponse:
    for dataset in browser["datasets"]:
        symbol = cast(str, dataset["symbol"])
        for range_item in dataset.get("verified_ranges", []):
            try:
                selection = resolve_gridlab_dataset_selection(
                    browser,
                    panel,
                    symbol,
                    _coerce_datetime(range_item["start"]),
                    _coerce_datetime(range_item["end"]),
                    strict_replay=request.strict_replay,
                    dataset_identity=request.dataset_identity,
                    range_identity=request.range_identity,
                )
            except HTTPException:
                continue
            if (
                selection.dataset_identity == request.dataset_identity
                and selection.range_identity == request.range_identity
            ):
                return selection
    raise HTTPException(
        status_code=400,
        detail="gridlab submission identity did not match any verified dataset range",
    )


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge ``override`` onto ``base``.

    Dict-valued keys are merged field-by-field so that a partial submitted
    override (e.g. only ``spacing_atr_multiplier``) still inherits every
    other backend-owned default at that nesting level instead of discarding
    them. Non-dict values (including lists such as allowed-action tuples)
    are replaced wholesale by the override, matching submitted-overrides
    semantics for leaf values.
    """
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


# Range-policy determines which of these two fields the canonical engine
# actually reads (gridlab.strategy.policies.regime_aware.RegimeAwarePolicy.
# build_candidate_grid branches on range_policy and only ever consults one).
# The other is inert: it must not change execution behaviour or identity.
_RANGE_POLICY_IGNORED_FIELD = {
    "rolling": "range_atr_multiplier",
    "atr": "range_lookback_bars",
}


def _ignored_field_for_policy(range_policy: Any) -> str | None:
    """Look up the inert range-policy field, tolerating a non-string value."""
    if not isinstance(range_policy, str):
        return None
    return _RANGE_POLICY_IGNORED_FIELD.get(range_policy)


def _effective_grid_config(
    request: GridLabRunRequest, configuration: StudioConfiguration
) -> dict[str, Any]:
    effective = configuration.default_spec.model_dump(exclude_none=True)
    effective_grid = dict(effective.get("grid", {}))
    submitted_grid = request.spec.grid.model_dump(exclude_none=True)
    submitted_regime = submitted_grid.get("regime")
    effective_adaptation_mode = submitted_grid.get(
        "adaptation_mode", effective_grid.get("adaptation_mode")
    )
    if submitted_regime is not None and effective_adaptation_mode == "regime_aware":
        # Regime-aware submissions may omit fields the operator did not
        # change; inherit those from the backend-owned regime defaults
        # (the same defaults exposed via GET configuration) rather than
        # leaving the effective configuration incomplete.
        regime_defaults = configuration.regime_defaults.model_dump(
            exclude={"adaptation_mode", "fingerprint"}
        )
        submitted_grid = dict(submitted_grid)
        submitted_grid["regime"] = _deep_merge(regime_defaults, submitted_regime)
    effective_grid = _deep_merge(effective_grid, submitted_grid)
    regime = effective_grid.get("regime")
    if isinstance(regime, dict):
        ignored_field = _ignored_field_for_policy(regime.get("range_policy"))
        if ignored_field is not None:
            # Normalize the inert field to the backend default *before*
            # identity is computed, so editing an ignored value can never
            # change execution behaviour or cache/configuration identity.
            default_value = configuration.regime_defaults.model_dump().get(
                ignored_field
            )
            if default_value is not None and regime.get(ignored_field) != default_value:
                regime = dict(regime)
                regime[ignored_field] = default_value
                effective_grid["regime"] = regime
    effective["grid"] = effective_grid
    effective.pop("data", None)
    return effective


def _regime_field_activity(
    effective_grid: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """Report which regime range-policy field is active vs. ignored.

    Only meaningful when ``adaptation_mode == "regime_aware"``; returns two
    empty lists otherwise (Fixed/Legacy submissions have no regime block to
    mark).
    """
    regime = effective_grid.get("regime")
    if not isinstance(regime, dict):
        return [], []
    ignored_field = _ignored_field_for_policy(regime.get("range_policy"))
    if ignored_field is None:
        return [], []
    active_field = (
        "range_lookback_bars"
        if ignored_field == "range_atr_multiplier"
        else "range_atr_multiplier"
    )
    return [f"grid.regime.{active_field}"], [f"grid.regime.{ignored_field}"]


def _not_configured(value: Any) -> str:
    if value is None:
        return "Not configured"
    return str(value)


def build_gridlab_run_configuration_summary(
    request: GridLabRunRequest, effective: dict[str, Any]
) -> dict[str, str]:
    """Backend-prepared human-readable summary of the effective configuration.

    Every value here is read directly from the already-merged effective
    configuration (the same dict used for identity/execution) — nothing is
    recomputed or invented. Absent values are reported as the literal
    string "Not configured" rather than a fabricated default.
    """
    grid = effective.get("grid", {}) if isinstance(effective.get("grid"), dict) else {}
    sizing = (
        effective.get("sizing", {}) if isinstance(effective.get("sizing"), dict) else {}
    )
    fees = effective.get("fees", {}) if isinstance(effective.get("fees"), dict) else {}
    bootstrap = (
        effective.get("bootstrap", {})
        if isinstance(effective.get("bootstrap"), dict)
        else {}
    )
    fill = effective.get("fill", {}) if isinstance(effective.get("fill"), dict) else {}
    constraints = (
        effective.get("constraints", {})
        if isinstance(effective.get("constraints"), dict)
        else {}
    )
    regime = grid.get("regime") if isinstance(grid.get("regime"), dict) else None

    summary: dict[str, str] = {
        "adaptation_mode": _not_configured(grid.get("adaptation_mode")),
        "dataset_identity": _not_configured(request.dataset_identity),
        "range_identity": _not_configured(request.range_identity),
        "strict_replay": str(request.strict_replay),
        "initial_quote_allocation": _not_configured(effective.get("initial_cash")),
        "base_holdings_bootstrap_allocation": (
            f"{bootstrap.get('base_fraction')} of initial allocation ({bootstrap.get('side')})"
            if bootstrap.get("base_fraction") is not None
            else "Not configured"
        ),
        "direction": _not_configured(grid.get("direction")),
        "spacing": _not_configured(grid.get("spacing")),
        "grid_levels": _not_configured(grid.get("levels")),
        "sizing_mode": _not_configured(sizing.get("mode")),
        "sizing_value": _not_configured(sizing.get("value")),
        "maker_fee": _not_configured(fees.get("maker")),
        "taker_fee": _not_configured(fees.get("taker")),
        "fill_mode": _not_configured(fill.get("mode")),
        "take_profit_fraction": _not_configured(grid.get("take_profit_frac")),
        "stop_loss_fraction": _not_configured(grid.get("stop_loss_frac")),
        "max_base_inventory": _not_configured(constraints.get("max_base_inventory")),
    }
    if regime is not None:
        active_field, ignored_field = _regime_field_activity(grid)
        active_name = active_field[0].rsplit(".", 1)[-1] if active_field else None
        ignored_name = ignored_field[0].rsplit(".", 1)[-1] if ignored_field else None
        summary["range_policy"] = _not_configured(regime.get("range_policy"))
        summary["active_range_parameter"] = (
            f"{active_name} = {regime.get(active_name)}"
            if active_name
            else "Not configured"
        )
        summary["ignored_range_parameter"] = (
            f"{ignored_name} (inactive for this range policy)"
            if ignored_name
            else "Not configured"
        )
        summary["spacing_atr_multiplier"] = _not_configured(
            regime.get("spacing_atr_multiplier")
        )
        action_policy = (
            regime.get("action_policy")
            if isinstance(regime.get("action_policy"), dict)
            else {}
        )
        summary["classifier_fingerprint"] = _not_configured(
            regime.get("schema_version")
        )
        summary["action_policy_fingerprint"] = (
            _canonical_identity("gridlab-action-policy/v1", action_policy)
            if action_policy
            else "Not configured"
        )
    return summary


def build_gridlab_run_configuration_preview(
    request: GridLabRunRequest,
    configuration: StudioConfiguration,
    symbol: str | None = None,
) -> GridLabRunConfigurationEvidence:
    """Backend-owned effective-configuration preview.

    Reuses the exact same merge (``_effective_grid_config``) and identity
    helpers used by job identity resolution and execution
    (``build_gridlab_run_job_identity`` / ``_run_engine``), so the preview the
    browser reviews before submission cannot diverge from what actually runs.
    When ``symbol`` is known (the submission identity matched a verified
    dataset range), it is folded into the effective configuration exactly as
    execution does, so the preview's ``effective_identity`` matches the
    identity bound to the submitted job and its result.
    """
    submitted = request.model_dump(exclude_none=True)
    effective = _effective_grid_config(request, configuration)
    if symbol is not None:
        effective = {**effective, "symbol": symbol}
    active_fields, ignored_fields = _regime_field_activity(effective.get("grid", {}))
    summary = build_gridlab_run_configuration_summary(request, effective)
    return GridLabRunConfigurationEvidence(
        submitted=submitted,
        effective=effective,
        submitted_identity=_canonical_identity("gridlab-submitted/v1", submitted),
        effective_identity=_canonical_identity("gridlab-effective/v1", effective),
        active_fields=active_fields,
        ignored_fields=ignored_fields,
        summary=summary,
    )


def _economic_spacing_warnings(config: Any, strategy: Any) -> list[str]:
    """Advisory-only spacing warning based on rung geometry and taker fees.

    This is not a complete economic-viability gate. It currently compares a
    round-trip taker fee fraction against the rung spacing fraction, assumes
    both legs are taker fills (a conservative worst-case assumption for venues
    where maker fees would be cheaper), and uses the same lower/upper/levels
    geometry for every spacing mode. It does not model maker-vs-taker fee
    differences, slippage, minimum cycle margin or profit requirements,
    exchange precision or minimum-notional constraints, or any spacing-mode-
    specific economics beyond the shared rung fraction formula.
    """
    round_trip_fee_fraction = 2.0 * float(
        getattr(getattr(config, "fees", None), "taker", 0.0) or 0.0
    )
    active_epochs = [
        epoch
        for epoch in getattr(strategy, "epochs", [])
        if isinstance(epoch, dict)
        and (epoch.get("active") or epoch.get("status") == "activated")
    ]
    if not active_epochs:
        grid = getattr(config, "grid", None)
        lower = getattr(grid, "lower", None) if grid is not None else None
        upper = getattr(grid, "upper", None) if grid is not None else None
        levels = getattr(grid, "levels", None) if grid is not None else None
        if lower is None or upper is None or levels is None:
            return []
        active_epochs = [
            {
                "epoch_index": 0,
                "lower": lower,
                "upper": upper,
                "levels": levels,
            }
        ]

    warnings: list[str] = []
    seen: set[str] = set()
    for epoch in active_epochs:
        epoch_index = epoch.get("epoch_index")
        lower = epoch.get("lower")
        upper = epoch.get("upper")
        levels = epoch.get("levels")
        if epoch_index is None or lower is None or upper is None or levels is None:
            continue
        rung_width = (float(upper) - float(lower)) / max(int(levels) - 1, 1)
        reference_price = (float(upper) + float(lower)) / 2.0
        if reference_price <= 0:
            continue
        rung_fraction = rung_width / reference_price
        if rung_fraction < round_trip_fee_fraction:
            warning = (
                f"tight_spacing_economic_risk:epoch={epoch_index}:"
                f"rung_fraction={rung_fraction:.6f}:"
                f"round_trip_fee_fraction={round_trip_fee_fraction:.6f}"
            )
        elif round_trip_fee_fraction <= rung_fraction < round_trip_fee_fraction * 1.5:
            warning = (
                f"thin_spacing_margin:epoch={epoch_index}:"
                f"rung_fraction={rung_fraction:.6f}:"
                f"round_trip_fee_fraction={round_trip_fee_fraction:.6f}"
            )
        else:
            continue
        if warning not in seen:
            seen.add(warning)
            warnings.append(warning)
    return warnings


def _load_snapshot(
    selection: GridLabDatasetSelectionResponse,
    repository_root: Path,
) -> tuple[dict[str, Any], InMemoryDataSource]:
    if selection.dataset is None or selection.selected_range is None:
        raise HTTPException(status_code=400, detail="gridlab selection is incomplete")
    dataset = selection.dataset.model_dump(exclude_none=True)
    selected_range = selection.selected_range.model_dump(exclude_none=True)
    snapshot = create_production_snapshot_manifest(
        repository_root,
        cast(str, dataset["dataset_id"]),
        _coerce_datetime(selected_range["start"]),
        _coerce_datetime(selected_range["end"]),
        retrieved_at=datetime.now(timezone.utc),
    )
    manifest_path = snapshot.get("manifest_path")
    if not isinstance(manifest_path, str):
        raise HTTPException(
            status_code=500, detail="snapshot manifest path is unavailable"
        )
    candles = load_production_snapshot_candles(Path(manifest_path))
    data = InMemoryDataSource(symbol=cast(str, dataset["symbol"]), _candles=candles)
    snapshot = dict(snapshot)
    snapshot.pop("manifest_path", None)
    return snapshot, data


def _run_engine(
    request: GridLabRunRequest,
    selection: GridLabDatasetSelectionResponse,
    repository_root: Path,
    configuration: StudioConfiguration,
) -> GridLabRunEvidence:
    snapshot, data = _load_snapshot(selection, repository_root)
    dataset = (
        selection.dataset.model_dump(exclude_none=True)
        if selection.dataset is not None
        else {}
    )
    submitted = request.model_dump(exclude_none=True)
    effective = _effective_grid_config(request, configuration)
    effective["symbol"] = cast(str, dataset["symbol"])

    run_spec = BacktestSpec.from_dict(
        {
            **effective,
            "data": {
                "kind": "dataframe",
                "records": [
                    {
                        "timestamp": candle.timestamp.isoformat(),
                        "open": candle.open,
                        "high": candle.high,
                        "low": candle.low,
                        "close": candle.close,
                        "volume": candle.volume,
                    }
                    for candle in data.as_list()
                ],
            },
        }
    )
    config = _build_config(run_spec)
    strategy = _build_strategy(run_spec)
    engine = BacktestEngine(config)
    result = engine.run(data, strategy)
    metrics = compute_metrics(result)
    benchmarks = {
        "buy_and_hold": buy_and_hold(
            result.close, config.initial_cash, config.fees.taker
        ),
        "dca": dca_benchmark(result.close, config.initial_cash, fee=config.fees.taker),
    }
    result_dict = facade_result_to_dict(result, metrics, benchmarks)
    engine_evidence = GridLabRunEngineEvidence(
        symbol=result_dict["symbol"],
        bars=result_dict["bars"],
        start=_coerce_datetime(result_dict["start"])
        if result_dict.get("start")
        else None,
        end=_coerce_datetime(result_dict["end"]) if result_dict.get("end") else None,
        initial_cash=result.initial_cash,
        final_equity=result.final_equity,
        fees_paid=result.fees_paid,
        metrics=result_dict["metrics"],
        benchmarks=result_dict["benchmarks"],
        equity_curve=result_dict["equity_curve"],
        price_curve=result_dict["price_curve"],
        indicator_snapshots=[
            GridLabIndicatorSnapshotEvidence.model_validate(
                {
                    "schema_version": snapshot.schema_version,
                    "classifier_version": snapshot.classifier_version,
                    "bar_index": snapshot.bar_index,
                    "timestamp": snapshot.timestamp,
                    "close": candle.close,
                    "fast_ema": snapshot.fast_ema,
                    "slow_ema": snapshot.slow_ema,
                    "ema_relationship": snapshot.ema_relationship,
                    "ema_slope": snapshot.ema_slope,
                    "rsi": snapshot.rsi,
                    "adx": snapshot.adx,
                    "atr": snapshot.atr,
                    "atr_pct": snapshot.atr_pct,
                    "volatility_percentile": snapshot.volatility_percentile,
                    "warmup": snapshot.warmup,
                    "missing_values": snapshot.missing_values,
                    "state": snapshot.state,
                    "reason": snapshot.reason,
                }
            )
            for candle, snapshot in zip(
                data.as_list(),
                getattr(getattr(strategy, "_regime_policy", None), "snapshots", []),
            )
        ],
        rejections=result_dict["rejections"],
        trades=result_dict["trades"],
        liquidated=result_dict["liquidated"],
    )
    epochs = [
        GridLabEpochEvidence.model_validate(record)
        for record in getattr(strategy, "epochs", [])
    ]
    transition_evidence = [record for record in epochs if record.status is not None]
    # ``computed`` tracks whether the run reached the evidence-producing end of
    # replay, not whether any transitions happened. A completed run can have
    # zero transitions and still produce trustworthy evidence; an incomplete
    # run leaves the epoch stream empty or truncated.
    run_completed = bool(epochs) and len(engine_evidence.indicator_snapshots) == len(
        data.as_list()
    )
    warnings: list[str] = []
    if result.liquidated:
        warnings.append("liquidated")
    if result.rejections:
        warnings.extend(
            f"rejection:{reason}={count}"
            for reason, count in sorted(result.rejections.items())
            if count
        )
    if result.fees_paid > 0:
        warnings.append("fees_paid_recorded")
    warnings.extend(_economic_spacing_warnings(config, strategy))
    evidence = GridLabRunEvidence(
        schema_version="gridlab-run-evidence/v1",
        provenance=GridLabEvidenceProvenance(
            computed=run_completed,
            unverified_sections=[] if run_completed else ["transition_evidence"],
            required_sections=[
                "submitted_configuration",
                "dataset",
                "engine",
                "epochs",
                "transition_evidence",
                "warnings",
            ],
        ),
        submitted_configuration=GridLabRunConfigurationEvidence(
            submitted=submitted,
            effective=effective,
            submitted_identity=_canonical_identity("gridlab-submitted/v1", submitted),
            effective_identity=_canonical_identity("gridlab-effective/v1", effective),
            active_fields=_regime_field_activity(effective.get("grid", {}))[0],
            ignored_fields=_regime_field_activity(effective.get("grid", {}))[1],
            summary=build_gridlab_run_configuration_summary(request, effective),
        ),
        dataset=GridLabRunDatasetEvidence(
            selection=selection,
            snapshot=snapshot,
        ),
        engine=engine_evidence,
        epochs=epochs,
        transition_evidence=transition_evidence if run_completed else None,
        warnings=warnings,
    )
    return evidence


def compute_gridlab_run_evidence(
    request: GridLabRunRequest,
    browser: dict[str, Any],
    panel: dict[str, Any],
    repository_root: Path,
    configuration: StudioConfiguration | None = None,
) -> GridLabRunEvidence:
    configuration = configuration or build_gridlab_studio_configuration()
    selection = resolve_gridlab_submission_selection(request, browser, panel)
    return _run_engine(request, selection, repository_root, configuration)


def _job_identity(
    request: GridLabRunRequest, evidence: GridLabRunEvidence
) -> GridLabRunJobIdentity:
    return GridLabRunJobIdentity(
        code="gridlab-run/v1",
        configuration=evidence.submitted_configuration.effective_identity,
        dataset=evidence.dataset.selection.dataset_identity,
        request=evidence.submitted_configuration.submitted_identity,
        cache_key=_canonical_identity(
            "gridlab-run-cache/v1",
            {
                "request": request.model_dump(exclude_none=True),
                "selection": evidence.dataset.selection.dataset_identity,
                "range_identity": request.range_identity,
                "effective_identity": evidence.submitted_configuration.effective_identity,
            },
        ),
    )


def build_gridlab_run_job_identity(
    request: GridLabRunRequest,
    configuration: StudioConfiguration,
    symbol: str | None = None,
) -> GridLabRunJobIdentity:
    submitted = request.model_dump(exclude_none=True)
    effective = _effective_grid_config(request, configuration)
    if symbol is not None:
        effective = {**effective, "symbol": symbol}
    return GridLabRunJobIdentity(
        code="gridlab-run/v1",
        configuration=_canonical_identity("gridlab-effective/v1", effective),
        dataset=request.dataset_identity,
        request=_canonical_identity("gridlab-submitted/v1", submitted),
        cache_key=_canonical_identity(
            "gridlab-run-cache/v1",
            {
                "request": submitted,
                "range_identity": request.range_identity,
                "dataset_identity": request.dataset_identity,
                "effective_identity": _canonical_identity(
                    "gridlab-effective/v1", effective
                ),
            },
        ),
    )


def run_gridlab_job(
    job_id: str,
    request: GridLabRunRequest,
    database: Path,
    repository_root: Path,
    configuration: StudioConfiguration | None = None,
) -> None:
    configuration = configuration or build_gridlab_studio_configuration()
    try:
        browser = DatasetAnalysisService(repository_root).datasets()
        panel = read_synchronized_production_archive(repository_root)
        selection = resolve_gridlab_submission_selection(request, browser, panel)
        with SqliteStudioRunStore(database) as store:
            current = store.get_gridlab_run_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            store.save_gridlab_run_job(
                current.model_copy(
                    update={
                        "status": "RUNNING",
                        "started_at": datetime.now(timezone.utc),
                        "updated_at": datetime.now(timezone.utc),
                        "phase": "REPLAYING",
                        "progress": 60,
                        "checkpoint": "snapshot-resolved",
                        "worker_history": [
                            *current.worker_history,
                            {"phase": "REPLAYING", "checkpoint": "snapshot-resolved"},
                        ],
                    }
                )
            )
        evidence = _run_engine(request, selection, repository_root, configuration)
        with SqliteStudioRunStore(database) as store:
            current = store.get_gridlab_run_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            store.save_gridlab_run_job(
                current.model_copy(
                    update={
                        "status": "COMPLETED",
                        "completed_at": datetime.now(timezone.utc),
                        "updated_at": datetime.now(timezone.utc),
                        "phase": "SEALED",
                        "progress": 100,
                        "checkpoint": "sealed-result",
                        "result": evidence,
                        "worker_history": [
                            *current.worker_history,
                            {"phase": "SEALED", "checkpoint": "sealed-result"},
                        ],
                    }
                )
            )
    except Exception as exc:  # noqa: BLE001
        with SqliteStudioRunStore(database) as store:
            current = store.get_gridlab_run_job(job_id)
            if current is not None:
                store.save_gridlab_run_job(
                    current.model_copy(
                        update={
                            "status": "RESUMABLE",
                            "updated_at": datetime.now(timezone.utc),
                            "phase": "FAILED",
                            "checkpoint": "failure",
                            "error": f"{type(exc).__name__}: {exc}",
                            "worker_history": [
                                *current.worker_history,
                                {"phase": "FAILED", "checkpoint": "failure"},
                            ],
                        }
                    )
                )


def materialize_gridlab_run_job(job: GridLabRunJob) -> GridLabRunJob:
    if job.started_at is None or job.status in {"COMPLETED", "CANCELLED", "FAILED"}:
        return job
    return job.model_copy(
        update={
            "elapsed_seconds": max(
                int((datetime.now(timezone.utc) - job.started_at).total_seconds()), 0
            )
        }
    )
