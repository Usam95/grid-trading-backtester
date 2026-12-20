"""Grid Lab durable run helpers and replay evidence assembly."""

from __future__ import annotations

import hashlib
import json
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Literal, cast

from fastapi import HTTPException

from backend.presets import PRESET_INDEX
from backend.schemas import (
    DatasetBrowserResponse,
    GridLabActionOption,
    GridLabArchiveSyncGuidance,
    GridLabAttributedFeeEvidence,
    GridLabCompletedPairedCycleEvidence,
    GridLabDatasetSelectionResponse,
    GridLabEpochEvidence,
    GridLabEvidenceProvenance,
    GridLabRunConfigurationEvidence,
    GridLabRunDatasetEvidence,
    GridLabRunEngineEvidence,
    GridLabRunEvidence,
    GridLabRegimeEvidence,
    GridLabRunJob,
    GridLabRunJobIdentity,
    GridLabRunRequest,
    GridLabPairedCycleEvidence,
    GridLabTerminalDispositionEvidence,
    GridLabTransitionPostureEvidence,
    GridLabTurnoverEvidence,
    GridTradeSectionPayload,
    GridTradeSectionUnavailable,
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
from gridlab.engine.engine import BacktestEngine, EngineResult
from gridlab.engine.compiled import ExecutionProvenance, select_execution
from gridlab.engine.projection_accounting import (
    GridProjectionAccounting,
    GridProjectionAccountingContext,
)
from backend.research_identity import build_research_build_provenance
from gridlab.results.benchmarks import buy_and_hold, dca_benchmark
from gridlab.results.metrics import compute_metrics
from gridlab.research.execution_policy import (
    EXECUTION_SEMANTICS_VERSION,
    engine_execution_assumptions,
)
from gridlab.research.transition_posture import (
    COMPACTION_SCHEMA_VERSION,
)
from gridlab.research.regime_evidence import contract_regime_evidence
from gridlab.indicators.regime import (
    REGIME_CLASSIFIER_VERSION,
    classify_regime_snapshots,
)
from gridlab.indicators.rolling import rolling_min_max
from backend.research_cache import (
    ImmutableCandle,
    PreparedMarketData,
    RESEARCH_CACHE,
    estimate_market_cache_bytes,
    freeze_raw_market,
    preprocessing_identity,
    raw_market_identity,
)
from backend.research_timing import ResearchTimingRecorder
from backend.research_grid_trade_evidence import (
    build_grid_trade_evidence,
    grid_trade_source_from_engine,
)


GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION = "gridlab-run-evidence/v5"


@dataclass(frozen=True, slots=True)
class GridLabEngineEvidenceBlocks:
    """Ticket-48 evidence derived only from one completed engine result."""

    turnover: GridLabTurnoverEvidence
    paired_cycles: GridLabPairedCycleEvidence
    terminal_disposal: GridLabTerminalDispositionEvidence


def _decimal_evidence(value: Any) -> str:
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered or "0"


def build_gridlab_engine_evidence(
    result: EngineResult,
    *,
    quote_asset: str,
    paired_cycles_unavailable_reason: str | None = None,
) -> GridLabEngineEvidenceBlocks:
    """Serialize backend-computed turnover, Ticket-08 cycles, and holdings.

    The quote asset is deliberately supplied by the admitted dataset contract;
    it is never inferred from the engine symbol.
    """
    if not quote_asset:
        raise ValueError("quote asset identity is required for Grid Lab evidence")

    turnover = GridLabTurnoverEvidence(
        definition="executed_quote_notional_divided_by_initial_quote_allocation",
        quote_asset=quote_asset,
        initial_quote_allocation=result.initial_cash,
        executed_quote_notional=result.executed_quote_notional,
        bootstrap_executed_quote_notional=result.bootstrap_executed_quote_notional,
        strategy_or_other_executed_quote_notional=(
            result.strategy_or_other_executed_quote_notional
        ),
        flatten_or_margin_liquidation_executed_quote_notional=(
            result.flatten_or_margin_liquidation_executed_quote_notional
        ),
        turnover_ratio=result.turnover_ratio,
    )

    if (
        result.paired_cycle_evidence_available
        and result.allocation_projection is not None
    ):
        completed_cycles = [
            GridLabCompletedPairedCycleEvidence(
                cycle_id=cycle.cycle_id,
                pair_obligation_id=cycle.pair_obligation_id,
                origin_epoch_id=cycle.origin_epoch_id,
                lot_id=cycle.lot_id,
                acquisition_quote_quantity=_decimal_evidence(
                    cycle.acquisition_quote_quantity
                ),
                proceeds_quote_quantity=_decimal_evidence(
                    cycle.proceeds_quote_quantity
                ),
                attributable_fees=[
                    GridLabAttributedFeeEvidence(
                        asset=asset, quantity=_decimal_evidence(quantity)
                    )
                    for asset, quantity in cycle.attributable_fees
                ],
                realized_quote_result=_decimal_evidence(cycle.realized_quote_result),
                replacement_order_id=cycle.replacement_order_id,
                fixed_quote_principal=_decimal_evidence(cycle.fixed_quote_principal),
            )
            for cycle in result.allocation_projection.completed_cycles
        ]
        paired_cycles = GridLabPairedCycleEvidence(
            status="computed",
            available=True,
            completed_cycle_count=len(completed_cycles),
            completed_cycles=completed_cycles,
        )
    else:
        paired_cycles = GridLabPairedCycleEvidence(
            status="unavailable",
            available=False,
            unavailable_reason=(
                paired_cycles_unavailable_reason
                or result.paired_cycle_evidence_unavailable_reason
                or "ticket08_cycle_accounting_is_unavailable"
            ),
        )

    terminal_disposal = GridLabTerminalDispositionEvidence(
        terminal_disposal_status="not_triggered",
        final_base_holdings=_decimal_evidence(result.final_base_holdings),
        final_base_holdings_status=cast(
            Literal["retained_base_holdings", "no_remaining_base_holdings"],
            result.end_of_run_base_holdings_status,
        ),
    )
    return GridLabEngineEvidenceBlocks(
        turnover=turnover,
        paired_cycles=paired_cycles,
        terminal_disposal=terminal_disposal,
    )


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
            analysis_readiness="unavailable",
            strict_replay_readiness="unavailable",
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

    browser_base_asset = dataset.get("base_asset")
    panel_base_asset = panel_dataset.get("base_asset") if panel_dataset else None
    if (
        browser_base_asset is not None
        and panel_base_asset is not None
        and browser_base_asset != panel_base_asset
    ):
        raise HTTPException(
            status_code=409,
            detail=f"authoritative base-asset metadata disagrees for {symbol}",
        )
    admitted_base_asset = browser_base_asset or panel_base_asset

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
    # Analysis and strict replay readiness are distinct backend facts. Strict
    # replay demands a continuous verified range; descriptive analysis only
    # needs downloaded, checksum-valid coverage of the requested range even
    # when the dataset as a whole is partial.
    strict_replay_readiness = readiness
    if (
        dataset["readiness"] == "blocked"
        or dataset["validation"]["status"] == "blocked"
    ):
        analysis_readiness = "blocked"
    elif analysis_range is not None:
        analysis_readiness = "ready"
    elif dataset.get("analysis_ranges"):
        analysis_readiness = "partial"
    else:
        analysis_readiness = "unavailable"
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
                    "base_asset": admitted_base_asset,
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
        analysis_readiness=cast(
            Literal["ready", "partial", "blocked", "unavailable"], analysis_readiness
        ),
        strict_replay_readiness=cast(
            Literal["ready", "pending", "blocked", "unavailable"],
            strict_replay_readiness,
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
            candidate_start = (
                request.start
                if request.start is not None
                else _coerce_datetime(range_item["start"])
            )
            candidate_end = (
                request.end
                if request.end is not None
                else _coerce_datetime(range_item["end"])
            )
            verified_start = _coerce_datetime(range_item["start"])
            verified_end = _coerce_datetime(range_item["end"])
            if candidate_start < verified_start or candidate_end > verified_end:
                continue
            try:
                selection = resolve_gridlab_dataset_selection(
                    browser,
                    panel,
                    symbol,
                    candidate_start,
                    candidate_end,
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
    # Ticket 56 submits the complete project-bound effective configuration,
    # not only the grid block. Merge the non-grid blocks through the same
    # backend defaults used by the regular Grid Lab run path so research
    # execution cannot silently drop sizing, accounting, or safety controls.
    submitted_spec = request.spec.model_dump(exclude_none=True)
    for key, value in submitted_spec.items():
        if key != "grid":
            if isinstance(value, dict):
                existing = effective.get(key)
                effective[key] = _deep_merge(
                    existing if isinstance(existing, dict) else {}, value
                )
            else:
                effective[key] = value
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
    *,
    base_asset: str | None = None,
    quote_asset: str | None = None,
) -> GridLabRunConfigurationEvidence:
    """Backend-owned effective-configuration preview.

    Reuses the exact same merge (``_effective_grid_config``) and identity
    helpers used by job identity resolution and execution
    (``build_gridlab_run_job_identity`` / ``_run_engine``), so the preview the
    browser reviews before submission cannot diverge from what actually runs.
    When the dataset is known, its symbol and base/quote asset identities are
    folded into the effective configuration exactly as execution does, so the
    preview's ``effective_identity`` matches the identity bound to the
    submitted job and its result. An unavailable base asset is represented by
    an explicit ``None`` value, matching the execution configuration.
    """
    submitted = request.model_dump(exclude_none=True)
    effective = _effective_grid_config(request, configuration)
    if symbol is not None:
        if quote_asset is None:
            raise ValueError("a resolved dataset preview requires its quote asset")
        effective = {
            **effective,
            "symbol": symbol,
            "base_asset": base_asset,
            "quote_asset": quote_asset,
        }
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


def build_gridlab_execution_provenance(
    request: GridLabRunRequest,
    configuration: StudioConfiguration,
    symbol: str | None = None,
    base_asset: str | None = None,
    quote_asset: str | None = None,
) -> ExecutionProvenance:
    """Resolve the selected canonical implementation for a reviewed run."""
    effective = _effective_grid_config(request, configuration)
    if symbol is not None:
        effective = {**effective, "symbol": symbol}
    if base_asset is not None:
        effective = {**effective, "base_asset": base_asset}
    if quote_asset is not None:
        effective = {**effective, "quote_asset": quote_asset}
    spec = BacktestSpec.from_dict(effective)
    return select_execution(_build_config(spec), spec.execution).provenance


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


def _authoritative_base_asset(
    dataset: dict[str, Any], snapshot: dict[str, Any]
) -> str | None:
    """Read an admitted base-asset identity without decomposing a symbol."""
    candidates = [
        dataset.get("base_asset"),
        (dataset.get("symbol_metadata") or {}).get("base_asset")
        if isinstance(dataset.get("symbol_metadata"), dict)
        else None,
        snapshot.get("base_asset"),
        (snapshot.get("symbol_metadata") or {}).get("base_asset")
        if isinstance(snapshot.get("symbol_metadata"), dict)
        else None,
    ]
    identities = {
        value.strip()
        for value in candidates
        if isinstance(value, str) and value.strip()
    }
    if len(identities) > 1:
        raise ValueError("admitted dataset base-asset identities disagree")
    return next(iter(identities), None)


def _projection_accounting_for_gridlab(
    *,
    dataset: dict[str, Any],
    snapshot: dict[str, Any],
    config: Any,
    request_identity: str,
    dataset_identity: str,
) -> tuple[GridProjectionAccounting | None, str | None]:
    quote_asset = dataset.get("quote_asset")
    if not isinstance(quote_asset, str) or not quote_asset:
        return None, "authoritative_quote_asset_is_unavailable"
    base_asset = _authoritative_base_asset(dataset, snapshot)
    if base_asset is None:
        return None, "authoritative_base_asset_is_unavailable"
    if base_asset == quote_asset:
        return None, "admitted_base_and_quote_asset_identities_are_equal"

    rules = config.exchange_rules
    run_identity = _canonical_identity(
        "gridlab-ticket08-run/v1",
        {"request": request_identity, "dataset": dataset_identity},
    )
    return (
        GridProjectionAccounting(
            GridProjectionAccountingContext(
                run_id=run_identity,
                allocation_id=f"{run_identity}:grid-allocation",
                base_asset=base_asset,
                quote_asset=quote_asset,
                venue_quantity_step=(
                    str(rules.step_size)
                    if rules.enabled and rules.step_size > 0
                    else None
                ),
                venue_minimum_quantity=(str(rules.min_qty) if rules.enabled else None),
            )
        ),
        None,
    )


def _prepared_market_data(
    selection: GridLabDatasetSelectionResponse,
    repository_root: Path,
    execution_spec: Any,
) -> PreparedMarketData:
    """Resolve immutable market/preprocessing values once per exact input key."""
    dataset = (
        selection.dataset.model_dump(exclude_none=True) if selection.dataset else {}
    )
    interval = str(
        getattr(selection, "interval", None) or dataset.get("interval") or "1m"
    )
    symbol = str(dataset.get("symbol") or getattr(selection, "symbol", None) or "")
    root = str(repository_root.resolve())
    raw_key = raw_market_identity(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        interval=interval,
        repository_root=root,
    )
    grid_block = getattr(execution_spec, "grid", None)
    if isinstance(grid_block, dict):
        regime = grid_block.get("regime")
        if isinstance(regime, dict):
            regime = RegimeAdaptationConfig(**regime)
    else:
        regime = getattr(grid_block, "regime", None)
    indicator_inputs = asdict(regime.indicators) if regime is not None else {}
    prepared_key = preprocessing_identity(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        interval=interval,
        classifier_version=(
            REGIME_CLASSIFIER_VERSION if regime is not None else "none"
        ),
        indicator_inputs=indicator_inputs,
        range_lookback_bars=(
            int(regime.range_lookback_bars) if regime is not None else None
        ),
        repository_root=root,
    )
    prepared = RESEARCH_CACHE.get_indicators(prepared_key)
    if prepared is not None:
        return prepared

    raw = RESEARCH_CACHE.get_raw(raw_key)
    if raw is None:
        snapshot, loaded = _load_snapshot(selection, repository_root)
        RESEARCH_CACHE.record("archive_loads")
        RESEARCH_CACHE.record("normalization_passes")
        raw = freeze_raw_market(
            raw_key,
            snapshot,
            loaded.as_list(),
            symbol=symbol,
        )
        RESEARCH_CACHE.put_raw(raw)

    if regime is None:
        prepared = PreparedMarketData(
            key=prepared_key,
            symbol=raw.symbol,
            snapshot=raw.snapshot,
            candles=raw.candles,
            indicator_snapshots=(),
            byte_size=raw.byte_size,
        )
        RESEARCH_CACHE.put_indicators(prepared)
        return prepared

    snapshots = tuple(classify_regime_snapshots(raw.candles, regime.indicators))
    RESEARCH_CACHE.record("indicator_calculations")
    prepared_candles: list[ImmutableCandle] = []
    lookback = max(1, int(regime.range_lookback_bars))
    extrema = rolling_min_max((candle.close for candle in raw.candles), lookback)
    for candle, snapshot, (roll_low, roll_high) in zip(raw.candles, snapshots, extrema):
        extra = dict(candle.extra)
        extra.update(
            {
                "regime_state": snapshot.state,
                "regime_reason": snapshot.reason,
                "regime_warmup": snapshot.warmup,
                "regime_missing_values": snapshot.missing_values,
                "regime_classifier_version": snapshot.classifier_version,
                "atr": float(snapshot.atr or 0.0),
                "center": float(snapshot.fast_ema or candle.close),
                "trend_ema": float(snapshot.fast_ema or candle.close),
                "adx": float(snapshot.adx or 0.0),
                "rsi": float(snapshot.rsi or 0.0),
                "roll_low": roll_low,
                "roll_high": roll_high,
            }
        )
        prepared_candles.append(
            ImmutableCandle(
                timestamp=candle.timestamp,
                open=candle.open,
                high=candle.high,
                low=candle.low,
                close=candle.close,
                volume=candle.volume,
                index=candle.index,
                extra=MappingProxyType(extra),
            )
        )
    prepared = PreparedMarketData(
        key=prepared_key,
        symbol=raw.symbol,
        snapshot=raw.snapshot,
        candles=tuple(prepared_candles),
        indicator_snapshots=snapshots,
        byte_size=raw.byte_size
        + sum(
            estimate_market_cache_bytes(32 + len(candle.extra) * 16)
            for candle in prepared_candles
        ),
    )
    RESEARCH_CACHE.put_indicators(prepared)
    return prepared


def _run_engine(
    request: GridLabRunRequest,
    selection: GridLabDatasetSelectionResponse,
    repository_root: Path,
    configuration: StudioConfiguration,
    *,
    progress_callback: Callable[[int, int], None] | None = None,
    build_provenance: dict[str, Any] | None = None,
    timing: ResearchTimingRecorder | None = None,
) -> GridLabRunEvidence:
    dataset = (
        selection.dataset.model_dump(exclude_none=True)
        if selection.dataset is not None
        else {}
    )
    submitted = request.model_dump(exclude_none=True)
    effective = _effective_grid_config(request, configuration)
    effective["symbol"] = cast(str, dataset["symbol"])
    effective["base_asset"] = _authoritative_base_asset(dataset, {})
    effective["quote_asset"] = cast(str, dataset["quote_asset"])

    # The canonical run receives a fresh strategy/engine, while its market
    # array and past-only indicator traces are immutable process-scope values.
    with timing.phase("data_preparation") if timing else nullcontext():
        run_spec = BacktestSpec.from_dict({**effective})
        config = _build_config(run_spec)
        strategy = _build_strategy(run_spec)
        prepared = _prepared_market_data(selection, repository_root, run_spec)
    snapshot = prepared.snapshot_copy()
    data = prepared.data_source()
    engine = BacktestEngine(config)
    submitted_identity = _canonical_identity("gridlab-submitted/v1", submitted)
    accounting, accounting_unavailable_reason = _projection_accounting_for_gridlab(
        dataset=dataset,
        snapshot=snapshot,
        config=config,
        request_identity=submitted_identity,
        dataset_identity=selection.dataset_identity,
    )
    RESEARCH_CACHE.record("engine_executions")
    with timing.phase("canonical_replay") if timing else nullcontext():
        result = engine.run(
            data,
            strategy,
            accounting=accounting,
            progress_callback=progress_callback,
            execution=run_spec.execution,
        )
    if timing is not None:
        timing.set_engine_timings(result.timing)
        timing.update_counts(
            bars=len(data.as_list()),
            indicator_snapshots=len(
                getattr(getattr(strategy, "_regime_policy", None), "snapshots", [])
            ),
            compiled_match_calls=result.timing.compiled_match_calls,
        )
        timing.update_raw_bytes(prepared_market_data=prepared.byte_size)
    execution_provenance = result.execution_provenance.as_dict(include_timings=False)
    admitted_provenance = dict(build_provenance or {})
    if admitted_provenance:
        runtime_provenance = build_research_build_provenance(
            evidence_schema_identity=admitted_provenance.get(
                "evidence_schema_identity", GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION
            ),
            execution_provenance=result.execution_provenance,
            engine_identity=str(admitted_provenance.get("engine_identity", "unknown")),
            base_build_identity=str(
                admitted_provenance.get("base_build_identity", "unknown")
            ),
        ).as_dict()
        changed_inputs = [
            key
            for key in (
                "source_revision",
                "source_status",
                "source_tree_identity",
                "dependency_lock_identity",
                "evidence_schema_identity",
                "execution_identity",
            )
            if admitted_provenance.get(key) != runtime_provenance.get(key)
        ]
        if changed_inputs:
            raise ValueError(
                "admitted research build identity changed before execution: "
                + ", ".join(changed_inputs)
            )
    with timing.phase("evidence_construction") if timing else nullcontext():
        ticket48 = build_gridlab_engine_evidence(
            result,
            quote_asset=cast(str, dataset["quote_asset"]),
            paired_cycles_unavailable_reason=accounting_unavailable_reason,
        )
        metrics = compute_metrics(result)
        benchmarks = {
            "buy_and_hold": buy_and_hold(
                result.close, config.initial_cash, config.fees.taker
            ),
            "dca": dca_benchmark(
                result.close, config.initial_cash, fee=config.fees.taker
            ),
        }
        result_dict = facade_result_to_dict(result, metrics, benchmarks)
    raw_snapshots = tuple(
        getattr(getattr(strategy, "_regime_policy", None), "snapshots", [])
    )
    raw_epoch_records = list(getattr(strategy, "epochs", []))
    raw_epoch_count = sum(
        1
        for record in raw_epoch_records
        if record.get("grid_plan_epoch_id") is not None
    )
    # Contract the ordered strategy trace before constructing one Pydantic
    # object per replay bar or per repeated blocked outcome.
    run_completed = bool(raw_epoch_count) and len(raw_snapshots) == len(data.as_list())
    regime_contract = (
        contract_regime_evidence(
            raw_snapshots,
            raw_epoch_records,
            source_bar_count=len(data.as_list()),
            complete=run_completed,
            indicator_context=data.as_list(),
        )
        if raw_snapshots
        else None
    )
    with timing.phase("model_projection") if timing else nullcontext():
        engine_evidence = GridLabRunEngineEvidence(
            symbol=result_dict["symbol"],
            bars=result_dict["bars"],
            start=_coerce_datetime(result_dict["start"])
            if result_dict.get("start")
            else None,
            end=(
                _coerce_datetime(result_dict["end"]) if result_dict.get("end") else None
            ),
            initial_cash=result.initial_cash,
            final_equity=result.final_equity,
            fees_paid=result.fees_paid,
            metrics={
                **result_dict["metrics"],
                "drawdown_policy_identity": result.drawdown_policy_identity,
                "intrabar_order_ambiguous": result.intrabar_order_ambiguous,
            },
            benchmarks=result_dict["benchmarks"],
            execution_provenance={
                **execution_provenance,
                "replay_assumptions": engine_execution_assumptions(
                    config, closure_evidence="source_declares_closed_bars"
                ),
            },
            equity_curve=result_dict["equity_curve"],
            price_curve=result_dict["price_curve"],
            indicator_snapshots=(
                regime_contract.indicator_series if regime_contract is not None else []
            ),
            rejections=result_dict["rejections"],
            trades=result_dict["trades"],
            liquidated=result_dict["liquidated"],
        )
        epochs = (
            [
                GridLabEpochEvidence.model_validate(record)
                for record in (regime_contract.epoch_records if regime_contract else ())
            ]
            if regime_contract is not None
            else []
        )
        transition_records = (
            [
                GridLabEpochEvidence.model_validate(record)
                for record in (
                    regime_contract.transition_records if regime_contract else ()
                )
            ]
            if regime_contract is not None
            else []
        )
        transition_evidence = transition_records if run_completed else None
        posture_evidence = (
            GridLabTransitionPostureEvidence.model_validate(
                regime_contract.posture_evidence
            )
            if regime_contract is not None
            and regime_contract.posture_evidence is not None
            else None
        )
        regime_evidence = (
            GridLabRegimeEvidence.model_validate(regime_contract.to_payload())
            if regime_contract is not None
            else None
        )
    regime_present = bool(raw_snapshots)
    grid_trade_evidence = _grid_trade_evidence_for_run(
        result=result,
        candles=list(data.as_list()),
        dataset=dataset,
        snapshot=snapshot,
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        epoch_records=(epochs if run_completed else None)
        if regime_present
        else grid_plan_epoch_records(raw_epoch_records),
        transition_records=(transition_records if run_completed else None)
        if regime_present
        else None,
        posture_evidence=posture_evidence,
        adaptation_policy_present=regime_present,
    )
    warnings: list[str] = []
    for reason, count in sorted(getattr(strategy, "plan_rejection_counts", {}).items()):
        warnings.append(
            f"Grid admission failed on {count} seed attempts because {reason}."
        )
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
    if ticket48.paired_cycles.status == "unavailable":
        warnings.append(
            f"paired_cycles_unavailable:{ticket48.paired_cycles.unavailable_reason}"
        )
    warnings.extend(_economic_spacing_warnings(config, strategy))
    unverified_sections = (
        [] if run_completed else ["transition_evidence", "transition_posture_evidence"]
    )
    if not ticket48.paired_cycles.available:
        unverified_sections.append("paired_cycles")
    actual_execution_identity = result.execution_provenance.identity
    if admitted_provenance:
        limitations = list(admitted_provenance.get("limitations", []))
        if admitted_provenance.get("execution_identity") != actual_execution_identity:
            limitations.append(
                "executed implementation identity differs from the admitted plan"
            )
            admitted_provenance["portable_reuse"] = False
        admitted_provenance["execution_identity"] = actual_execution_identity
        admitted_provenance["execution"] = execution_provenance
        admitted_provenance["limitations"] = sorted(set(limitations))
    with timing.phase("model_projection") if timing else nullcontext():
        evidence = GridLabRunEvidence(
            schema_version=GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION,
            provenance=GridLabEvidenceProvenance(
                computed=run_completed,
                unverified_sections=unverified_sections,
                required_sections=[
                    "submitted_configuration",
                    "dataset",
                    "engine",
                    "epochs",
                    "transition_evidence",
                    "transition_posture_evidence",
                    *(["regime_evidence"] if regime_contract is not None else []),
                    "turnover",
                    *(
                        ["paired_cycles"]
                        if ticket48.paired_cycles.status == "computed"
                        else []
                    ),
                    "terminal_disposal",
                    "warnings",
                ],
                build_identity=admitted_provenance.get("build_identity"),
                source_revision=admitted_provenance.get("source_revision"),
                source_status=admitted_provenance.get("source_status"),
                source_tree_identity=admitted_provenance.get("source_tree_identity"),
                dependency_lock_identity=admitted_provenance.get(
                    "dependency_lock_identity"
                ),
                evidence_schema_identity=admitted_provenance.get(
                    "evidence_schema_identity", GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION
                ),
                execution_identity=actual_execution_identity,
                portable_reuse=admitted_provenance.get("portable_reuse"),
            ),
            submitted_configuration=GridLabRunConfigurationEvidence(
                submitted=submitted,
                effective=effective,
                submitted_identity=submitted_identity,
                effective_identity=_canonical_identity(
                    "gridlab-effective/v1", effective
                ),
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
            transition_evidence=transition_evidence,
            posture_evidence=posture_evidence,
            regime_evidence=regime_evidence,
            turnover=ticket48.turnover,
            paired_cycles=ticket48.paired_cycles,
            terminal_disposal=ticket48.terminal_disposal,
            warnings=warnings,
            grid_trade_evidence=grid_trade_evidence,
        )
    if timing is not None:
        timing.update_counts(
            fills=len(result.fills),
            epochs=len(epochs),
            transitions=len(transition_records),
            posture_intervals=(
                len(posture_evidence.blocked_postures)
                if posture_evidence is not None
                else 0
            ),
        )
    return evidence


def grid_plan_epoch_records(
    raw_records: list[dict[str, Any]],
) -> list[GridLabEpochEvidence]:
    """Typed plan-epoch records from the canonical strategy trace (non-regime grids).

    Records are appended once per plan build, so the immediate predecessor is the
    preceding index; no other fact is derived.
    """
    records: list[GridLabEpochEvidence] = []
    for record in raw_records:
        if record.get("grid_plan_epoch_id") is None:
            continue
        index = int(record["epoch_index"])
        records.append(
            GridLabEpochEvidence.model_validate(
                {**record, "previous_epoch_index": index - 1 if index > 0 else None}
            )
        )
    return records


def _grid_trade_evidence_for_run(
    *,
    result: Any,
    candles: list[Any],
    dataset: dict[str, Any],
    snapshot: dict[str, Any],
    dataset_identity: str,
    range_identity: str,
    epoch_records: list[GridLabEpochEvidence] | None,
    transition_records: list[GridLabEpochEvidence] | None,
    posture_evidence: GridLabTransitionPostureEvidence | None,
    adaptation_policy_present: bool = False,
) -> GridTradeSectionPayload:
    """Project the canonical run trace; the browser never receives reconstructed facts."""
    base_asset = _authoritative_base_asset(dataset, snapshot)
    quote_asset = dataset.get("quote_asset")
    if base_asset is None or not quote_asset:
        return GridTradeSectionUnavailable(
            reason_code="accounting_projection_unavailable",
            detail="The authoritative base or quote asset is unavailable, so the canonical trace has no asset identity.",
        )
    return build_grid_trade_evidence(
        grid_trade_source_from_engine(
            result,
            candles,
            symbol=result.symbol,
            base_asset=base_asset,
            quote_asset=str(quote_asset),
            dataset_identity=dataset_identity,
            range_identity=range_identity,
            execution_identity=result.execution_provenance.identity,
            epoch_records=epoch_records,
            transition_records=transition_records,
            posture_evidence=posture_evidence,
            adaptation_policy_present=adaptation_policy_present,
        )
    )


def compute_gridlab_run_evidence(
    request: GridLabRunRequest,
    browser: dict[str, Any],
    panel: dict[str, Any],
    repository_root: Path,
    configuration: StudioConfiguration | None = None,
    *,
    progress_callback: Callable[[int, int], None] | None = None,
    build_provenance: dict[str, Any] | None = None,
    timing: ResearchTimingRecorder | None = None,
) -> GridLabRunEvidence:
    configuration = configuration or build_gridlab_studio_configuration()
    with timing.phase("data_preparation") if timing else nullcontext():
        selection = resolve_gridlab_submission_selection(request, browser, panel)
    return _run_engine(
        request,
        selection,
        repository_root,
        configuration,
        progress_callback=progress_callback,
        build_provenance=build_provenance,
        timing=timing,
    )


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
                "result_schema_version": GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION,
                "replay_policy_version": EXECUTION_SEMANTICS_VERSION,
                "transition_posture_schema_version": COMPACTION_SCHEMA_VERSION,
            },
        ),
    )


def build_gridlab_run_job_identity(
    request: GridLabRunRequest,
    configuration: StudioConfiguration,
    symbol: str | None = None,
    *,
    base_asset: str | None = None,
    quote_asset: str | None = None,
) -> GridLabRunJobIdentity:
    submitted = request.model_dump(exclude_none=True)
    effective = _effective_grid_config(request, configuration)
    if symbol is not None:
        if quote_asset is None:
            raise ValueError("a resolved dataset identity requires its quote asset")
        effective = {
            **effective,
            "symbol": symbol,
            "base_asset": base_asset,
            "quote_asset": quote_asset,
        }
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
                "result_schema_version": GRIDLAB_RUN_EVIDENCE_SCHEMA_VERSION,
                "replay_policy_version": EXECUTION_SEMANTICS_VERSION,
                "transition_posture_schema_version": COMPACTION_SCHEMA_VERSION,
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
