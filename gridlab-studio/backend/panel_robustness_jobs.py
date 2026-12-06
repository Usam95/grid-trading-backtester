"""Backend-owned Ticket 46 panel-resolution and resampling contract."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from backend.schemas import (
    PanelRobustnessCandidateBinding,
    PanelRobustnessCalendarReadiness,
    PanelRobustnessCalendarSymbolReadiness,
    PanelRobustnessJobIdentity,
    PanelRobustnessJobRequest,
)
from gridlab.canonical._identity import content_identity
from gridlab.core.models import Candle
from gridlab.data.binance_panel import iter_production_analysis_snapshot_candles
from gridlab.data.derived_interval import derived_interval_identity
from gridlab.research.panel_robustness import (
    EvidenceCancelled,
    PANEL_SYMBOLS,
    ROLLING_FOLDS,
    REQUIRED_MONTHS,
    TEST_MONTHS,
    TICKET17_CONCENTRATION_EVIDENCE_SCHEMA,
    TICKET17_CONCENTRATION_GATE_ID,
    TICKET17_EVIDENCE_SCHEMA,
    TRAIN_MONTHS,
)
from gridlab.research.development_holdout import (
    add_months,
    month_start,
    split_records,
    window_month_counts,
)
from gridlab.research.qualification_policy import QUALIFICATION_POLICY_ID


PANEL_ROBUSTNESS_JOB_CODE_IDENTITY = (
    "gridlab/ticket-59/development-only-panel-robustness-job/v12"
)
TICKET17_DEVELOPMENT_DERIVATION_POLICY = (
    "ticket17-production-analysis-calendar-slice/v2"
)
TICKET17_ANALYSIS_INPUT_CONTRACT_SCHEMA = "ticket17-analysis-input/v1"
TARGET_INTERVAL = "1d"
SOURCE_INTERVAL = "1m"
FINAL_PARTIAL_BUCKET_POLICY = "drop"
RESAMPLING_CONTRACT_KIND = "production-panel-resampling/v3"
RESAMPLING_ALGORITHM = "ohlcv_utc_bucket_aggregation"
RESAMPLING_ALGORITHM_VERSION = "v2"
CANDIDATE_CALENDAR_POLICY = "latest-maximum-canonical-breadth-analysis-calendar/v3"


@dataclass(frozen=True)
class ResolvedPanelSymbol:
    symbol: str
    dataset_id: str | None
    partition_identities: tuple[str, ...]
    status: str
    reason: str | None = None
    holdout_status: str = "NOT_READY"
    base_asset: str | None = None
    quote_asset: str | None = None


def _admitted_assets(dataset: dict[str, Any]) -> tuple[str | None, str | None]:
    metadata = dataset.get("symbol_metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    base_candidates = {
        value.strip().upper()
        for value in (dataset.get("base_asset"), metadata.get("base_asset"))
        if isinstance(value, str) and value.strip()
    }
    quote_candidates = {
        value.strip().upper()
        for value in (dataset.get("quote_asset"), metadata.get("quote_asset"))
        if isinstance(value, str) and value.strip()
    }
    if len(base_candidates) > 1 or len(quote_candidates) > 1:
        raise ValueError("admitted dataset asset identities disagree")
    base_asset = next(iter(base_candidates), None)
    quote_asset = next(iter(quote_candidates), None)
    symbol = str(dataset.get("symbol") or "").strip().upper()
    if base_asset and quote_asset:
        if base_asset == quote_asset:
            raise ValueError("admitted dataset base and quote assets must differ")
        if symbol and symbol != f"{base_asset}{quote_asset}":
            raise ValueError(
                "admitted dataset symbol conflicts with its base/quote asset identities"
            )
    return base_asset, quote_asset


@dataclass(frozen=True)
class ResolvedPanelRobustnessExecution:
    specification: dict[str, Any]
    proposed_symbol: str
    canonical_panel_symbols: tuple[str, ...]
    evaluation_symbols: tuple[str, ...]
    window_start: datetime
    window_end: datetime
    resampling_contract: dict[str, Any]
    symbols: tuple[ResolvedPanelSymbol, ...]
    qualification_track: str = "symbol_specific"
    qualification_policy_id: str = QUALIFICATION_POLICY_ID

    @property
    def development_end(self) -> datetime:
        development_months = window_month_counts(
            TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS
        )[0]
        return add_months(self.window_start, development_months)


def _range_covers(item: dict[str, Any], start: datetime, end: datetime) -> bool:
    return (
        _as_utc(datetime.fromisoformat(str(item["start"]))) <= start
        and _as_utc(datetime.fromisoformat(str(item["end"]))) >= end
    )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _resolve_candidate_calendar(
    request: PanelRobustnessJobRequest,
    archive: dict[str, Any],
    *,
    datasets: dict[str, dict[str, Any]],
    symbols: dict[str, dict[str, Any]],
    proposed_symbol: str,
    specification: dict[str, Any],
) -> ResolvedPanelRobustnessExecution:
    """Derive a candidate's panel calendar from local analytical coverage metadata."""
    development_months, source_months = window_month_counts(
        TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS
    )
    holdout_months = source_months - development_months
    evaluation_symbols = tuple(dict.fromkeys((*PANEL_SYMBOLS, proposed_symbol)))
    analysis_ranges: dict[str, list[dict[str, str]]] = {}
    range_bounds: list[tuple[datetime, datetime]] = []

    for symbol in evaluation_symbols:
        dataset = symbols.get(symbol)
        raw_ranges = dataset.get("analysis_ranges") if dataset is not None else None
        ranges: list[dict[str, str]] = []
        if isinstance(raw_ranges, list):
            for item in raw_ranges:
                if (
                    not isinstance(item, dict)
                    or not item.get("start")
                    or not item.get("end")
                ):
                    continue
                start = _as_utc(datetime.fromisoformat(str(item["start"])))
                end = _as_utc(datetime.fromisoformat(str(item["end"])))
                if end <= start:
                    continue
                ranges.append({"start": start.isoformat(), "end": end.isoformat()})
                range_bounds.append((start, end))
        analysis_ranges[symbol] = ranges

    if not range_bounds:
        raise ValueError(
            "no local analytical coverage metadata is available for the canonical panel; "
            "strict replay ranges are not substituted for analysis coverage"
        )

    earliest_start = min(start for start, _ in range_bounds)
    latest_end = max(end for _, end in range_bounds)
    first_possible_end = add_months(month_start(earliest_start), source_months)
    last_possible_end = month_start(latest_end)
    candidate_ends: list[datetime] = []
    cursor = last_possible_end
    while cursor >= first_possible_end:
        candidate_ends.append(cursor)
        cursor = add_months(cursor, -1)
    # Keep an archive-derived diagnostic window even when no complete source
    # range exists. It is reported as blocked and never sent to the loader.
    if not candidate_ends:
        candidate_ends = [last_possible_end]

    request_start = _as_utc(request.start)
    request_end = _as_utc(request.end)
    candidates: list[dict[str, Any]] = []
    for source_end in candidate_ends:
        source_start = add_months(source_end, -source_months)
        development_end = add_months(source_start, development_months)
        symbol_facts: list[dict[str, Any]] = []
        covered_symbols: list[str] = []
        for symbol in evaluation_symbols:
            dataset = symbols.get(symbol)
            dataset_id = str(dataset["dataset_id"]) if dataset is not None else None
            ranges = analysis_ranges[symbol]
            covered = bool(
                dataset is not None
                and any(
                    _range_covers(item, source_start, source_end) for item in ranges
                )
            )
            partition_ids = (
                _overlapping_partition_identities(
                    dataset, source_start, development_end
                )
                if dataset is not None
                else ()
            )
            if (
                covered
                and dataset is not None
                and isinstance(dataset.get("partitions"), list)
                and not partition_ids
            ):
                covered = False
            if covered:
                covered_symbols.append(symbol)
                status = "covered"
                failures: list[str] = []
            elif dataset is None:
                status = "unavailable"
                failures = [
                    "the frozen production archive has no dataset for this symbol"
                ]
            elif not ranges:
                status = "unavailable"
                failures = [
                    "local analysis_ranges metadata is unavailable; strict replay ranges are not substituted"
                ]
            elif not any(
                _range_covers(item, source_start, source_end) for item in ranges
            ):
                status = "insufficient_coverage"
                failures = [
                    f"available analysis ranges do not cover the required {source_months}-month calendar "
                    f"{source_start.isoformat()}..{source_end.isoformat()}"
                ]
            else:
                status = "unavailable"
                failures = [
                    "no active checksum-identified local production partitions overlap the development window"
                ]
            symbol_facts.append(
                {
                    "symbol": symbol,
                    "dataset_id": dataset_id,
                    "status": status,
                    "analysis_ranges": ranges,
                    "development_partition_identities": list(partition_ids),
                    "failure_reasons": failures,
                }
            )
        search_in_development = (
            source_start <= request_start and request_end <= development_end
        )
        candidates.append(
            {
                "start": source_start,
                "end": source_end,
                "development_end": development_end,
                "covered_symbols": covered_symbols,
                "canonical_covered_symbols": [
                    symbol for symbol in PANEL_SYMBOLS if symbol in covered_symbols
                ],
                "proposed_symbol_covered": proposed_symbol in covered_symbols,
                "symbol_facts": symbol_facts,
                "search_in_development": search_in_development,
            }
        )

    fitting = [
        candidate for candidate in candidates if candidate["search_in_development"]
    ]
    pool = fitting or candidates
    admissible = [
        candidate
        for candidate in pool
        if candidate["proposed_symbol_covered"]
        and len(candidate["canonical_covered_symbols"]) >= 4
    ]
    selection_pool = admissible or pool
    selected = max(
        selection_pool,
        key=lambda candidate: (
            len(candidate["canonical_covered_symbols"]),
            candidate["proposed_symbol_covered"],
            candidate["end"],
        ),
    )
    window_start = selected["start"]
    window_end = selected["end"]
    development_end = selected["development_end"]
    # When no archive calendar contains the exact Search range, the selected
    # window is diagnostic only. Its source ranges may cover the calendar, but
    # those symbols are not eligible for this candidate's requested Search.
    eligible_symbols = (
        list(selected["canonical_covered_symbols"])
        if selected["search_in_development"]
        else []
    )
    proposed_symbol_covered = bool(selected["proposed_symbol_covered"])
    search_in_development = bool(selected["search_in_development"])

    reasons: list[str] = []
    if not proposed_symbol_covered:
        reasons.append(
            f"proposed symbol {proposed_symbol} lacks complete analytical coverage for the selected calendar"
        )
    if len(eligible_symbols) < 4:
        reasons.append(
            f"only {len(eligible_symbols)} of {len(PANEL_SYMBOLS)} canonical panel symbols cover the selected calendar; 4 are required"
        )
    if not search_in_development:
        reasons.append(
            f"the exact Search range is not wholly contained in the selected {development_months}-month development window"
        )
    ready = not reasons

    calendar_facts = {
        "policy": CANDIDATE_CALENDAR_POLICY,
        "geometry": {
            "training_months": TRAIN_MONTHS,
            "rolling_test_folds": ROLLING_FOLDS,
            "test_months": TEST_MONTHS,
            "development_months": development_months,
            "locked_holdout_months": holdout_months,
            "source_months": source_months,
            "required_panel_members": 4,
        },
        "calendar": {
            "start": window_start.isoformat(),
            "end_exclusive": window_end.isoformat(),
            "development_start": window_start.isoformat(),
            "development_end_exclusive": development_end.isoformat(),
            "locked_holdout_start": development_end.isoformat(),
            "locked_holdout_end_exclusive": window_end.isoformat(),
        },
        "canonical_panel_symbols": list(PANEL_SYMBOLS),
        "proposed_symbol": proposed_symbol,
        "proposed_symbol_covered": proposed_symbol_covered,
        "eligible_symbols": eligible_symbols,
        "search_range": {
            "start": request_start.isoformat(),
            "end_exclusive": request_end.isoformat(),
            "inside_development": search_in_development,
        },
        "source_datasets": selected["symbol_facts"],
    }
    calendar_identity = content_identity("panel-robustness-calendar/v2", calendar_facts)
    readiness = PanelRobustnessCalendarReadiness(
        status="ready" if ready else "blocked",
        calendar_identity=calendar_identity,
        calendar_start=window_start,
        calendar_end_exclusive=window_end,
        development_start=window_start,
        development_end_exclusive=development_end,
        locked_holdout_start=development_end,
        locked_holdout_end_exclusive=window_end,
        development_months=development_months,
        locked_holdout_months=holdout_months,
        training_months=TRAIN_MONTHS,
        rolling_test_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        required_panel_members=4,
        canonical_panel_symbols=list(PANEL_SYMBOLS),
        proposed_symbol=proposed_symbol,
        eligible_symbols=eligible_symbols,
        search_range_start=request_start,
        search_range_end_exclusive=request_end,
        search_range_in_development=search_in_development,
        symbols=[
            PanelRobustnessCalendarSymbolReadiness.model_validate(item)
            for item in selected["symbol_facts"]
        ],
        reason=(
            "The archive-derived calendar satisfies the declared panel and Search-range requirements."
            if ready
            else "; ".join(reasons)
        ),
    )
    specification["symbol"] = proposed_symbol
    contract = {
        "kind": RESAMPLING_CONTRACT_KIND,
        "source_interval": SOURCE_INTERVAL,
        "target_interval": request.analysis_interval,
        "algorithm": "ohlcv_utc_bucket_aggregation",
        "algorithm_version": RESAMPLING_ALGORITHM_VERSION,
        "aggregation_boundary": "utc_day_start",
        "aggregation_timezone": "UTC",
        "aggregation": "open:first, high:max, low:min, close:last, volume:sum",
        "calendar_gap_policy": "preserve_missing_buckets",
        "final_partial_bucket_policy": FINAL_PARTIAL_BUCKET_POLICY,
        "window_start": window_start.isoformat(),
        "window_end": development_end.isoformat(),
        "source_window_end": window_end.isoformat(),
        "calendar_policy": CANDIDATE_CALENDAR_POLICY,
        "calendar_identity": calendar_identity,
        "calendar_readiness": readiness.model_dump(mode="json"),
        "locked_holdout": {
            "start": development_end.isoformat(),
            "end_exclusive": window_end.isoformat(),
            "required_months": holdout_months,
            "status": "NOT_EVALUATED",
            "values_exposed": False,
        },
    }
    resolved_symbols: list[ResolvedPanelSymbol] = []
    for fact in selected["symbol_facts"]:
        symbol = str(fact["symbol"])
        dataset = symbols.get(symbol)
        base_asset, quote_asset = (
            _admitted_assets(dataset) if dataset is not None else (None, None)
        )
        resolved_symbols.append(
            ResolvedPanelSymbol(
                symbol=symbol,
                dataset_id=str(dataset["dataset_id"]) if dataset is not None else None,
                partition_identities=tuple(fact["development_partition_identities"]),
                status="VERIFIED"
                if fact["status"] == "covered"
                else "INSUFFICIENT_COVERAGE",
                reason="; ".join(fact["failure_reasons"]) or None,
                holdout_status="NOT_EVALUATED",
                base_asset=base_asset,
                quote_asset=quote_asset,
            )
        )
    return ResolvedPanelRobustnessExecution(
        specification=specification,
        proposed_symbol=proposed_symbol,
        canonical_panel_symbols=tuple(PANEL_SYMBOLS),
        evaluation_symbols=evaluation_symbols,
        window_start=window_start,
        window_end=window_end,
        resampling_contract=contract,
        symbols=tuple(resolved_symbols),
        qualification_track=request.qualification_track,
        qualification_policy_id=request.qualification_policy_id,
    )


def _overlapping_partition_identities(
    dataset: dict[str, Any], start: datetime, end: datetime
) -> tuple[str, ...]:
    identities = []
    for item in dataset.get("partitions", []):
        if item.get("active") is not True:
            continue
        partition_start = datetime.fromisoformat(str(item["coverage_start"]))
        partition_end = datetime.fromisoformat(str(item["coverage_end"]))
        if partition_end > start and partition_start < end:
            identities.append(str(item["partition_id"]))
    return tuple(sorted(identities))


def resolve_panel_robustness_request(
    request: PanelRobustnessJobRequest,
    archive: dict[str, Any],
    *,
    candidate_calendar: bool = False,
) -> ResolvedPanelRobustnessExecution:
    datasets = {
        str(dataset["dataset_id"]): dataset for dataset in archive.get("datasets", [])
    }
    symbols = {
        str(dataset["symbol"]): dataset for dataset in archive.get("datasets", [])
    }
    proposed_dataset = datasets.get(request.dataset_id)
    if proposed_dataset is None:
        raise ValueError(
            f"production dataset {request.dataset_id} is not available locally"
        )

    proposed_symbol = str(proposed_dataset["symbol"]).upper()
    specification = request.base.to_spec()
    specification["symbol"] = proposed_symbol
    archive_base_asset, archive_quote_asset = _admitted_assets(proposed_dataset)
    explicitly_set = request.base.model_fields_set
    requested_quote_asset = str(request.base.quote_asset or "").upper()
    requested_base_asset = str(request.base.base_asset or "").upper()
    if (
        "quote_asset" in explicitly_set
        and requested_quote_asset
        and requested_quote_asset != archive_quote_asset
    ):
        raise ValueError(
            f"requested quote asset {requested_quote_asset} conflicts with "
            f"production dataset quote asset {archive_quote_asset or 'unavailable'} for {proposed_symbol}"
        )
    if (
        "base_asset" in explicitly_set
        and requested_base_asset
        and requested_base_asset != archive_base_asset
    ):
        raise ValueError(
            f"requested base asset {requested_base_asset} conflicts with "
            f"production dataset base asset {archive_base_asset or 'unavailable'} for {proposed_symbol}"
        )
    if archive_quote_asset:
        specification["quote_asset"] = archive_quote_asset
    else:
        specification.pop("quote_asset", None)
    if archive_base_asset:
        specification["base_asset"] = archive_base_asset
    else:
        specification.pop("base_asset", None)
    if candidate_calendar:
        return _resolve_candidate_calendar(
            request,
            archive,
            datasets=datasets,
            symbols=symbols,
            proposed_symbol=proposed_symbol,
            specification=specification,
        )

    window_end = month_start(request.end)
    if window_end <= request.start.astimezone(timezone.utc):
        raise ValueError(
            "the selected verified range does not contain a full closed month for Ticket 17 evidence"
        )
    window_start = add_months(window_end, -REQUIRED_MONTHS)
    development_months = window_month_counts(TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS)[
        0
    ]
    development_end = add_months(window_start, development_months)

    contract = {
        "kind": RESAMPLING_CONTRACT_KIND,
        "source_interval": SOURCE_INTERVAL,
        "target_interval": request.analysis_interval,
        "algorithm": "ohlcv_utc_bucket_aggregation",
        "algorithm_version": RESAMPLING_ALGORITHM_VERSION,
        "aggregation_boundary": "utc_day_start",
        "aggregation_timezone": "UTC",
        "aggregation": "open:first, high:max, low:min, close:last, volume:sum",
        "calendar_gap_policy": "preserve_missing_buckets",
        "final_partial_bucket_policy": FINAL_PARTIAL_BUCKET_POLICY,
        "window_start": window_start.isoformat(),
        "window_end": development_end.isoformat(),
        "source_window_end": window_end.isoformat(),
    }

    evaluation_symbols = tuple(dict.fromkeys((*PANEL_SYMBOLS, proposed_symbol)))
    resolved_symbols: list[ResolvedPanelSymbol] = []
    for symbol in evaluation_symbols:
        dataset = symbols.get(symbol)
        if dataset is None:
            resolved_symbols.append(
                ResolvedPanelSymbol(
                    symbol=symbol,
                    dataset_id=None,
                    partition_identities=(),
                    status="INSUFFICIENT_COVERAGE",
                    reason="the frozen production archive has no dataset for this symbol",
                )
            )
            continue
        base_asset, quote_asset = _admitted_assets(dataset)
        # Ticket 49: use daily-analysis-interval admission (analysis_ranges) instead of
        # 1-minute strict verified_ranges for window selection. This is the declared
        # daily-coverage gate distinct from strict replay (Ticket 19).
        coverage_ranges = dataset.get("analysis_ranges") or dataset.get(
            "verified_ranges", []
        )
        if not any(
            _range_covers(item, window_start, development_end)
            for item in coverage_ranges
        ):
            available = (
                ", ".join(f"{item['start']}..{item['end']}" for item in coverage_ranges)
                or "none"
            )
            resolved_symbols.append(
                ResolvedPanelSymbol(
                    symbol=symbol,
                    dataset_id=str(dataset["dataset_id"]),
                    partition_identities=_overlapping_partition_identities(
                        dataset, window_start, development_end
                    ),
                    status="INSUFFICIENT_COVERAGE",
                    reason=(
                        f"verified local production coverage does not contain the required "
                        f"{development_months}-month development window "
                        f"{window_start.isoformat()}..{development_end.isoformat()}; "
                        f"available verified ranges: {available}"
                    ),
                    base_asset=base_asset,
                    quote_asset=quote_asset,
                )
            )
            continue
        resolved_symbols.append(
            ResolvedPanelSymbol(
                symbol=symbol,
                dataset_id=str(dataset["dataset_id"]),
                partition_identities=_overlapping_partition_identities(
                    dataset, window_start, development_end
                ),
                status="VERIFIED",
                holdout_status=(
                    "READY"
                    if any(
                        _range_covers(item, development_end, window_end)
                        for item in coverage_ranges
                    )
                    else "NOT_READY"
                ),
                base_asset=base_asset,
                quote_asset=quote_asset,
            )
        )

    return ResolvedPanelRobustnessExecution(
        specification=specification,
        proposed_symbol=proposed_symbol,
        canonical_panel_symbols=tuple(PANEL_SYMBOLS),
        evaluation_symbols=evaluation_symbols,
        window_start=window_start,
        window_end=window_end,
        resampling_contract=contract,
        symbols=tuple(resolved_symbols),
        qualification_track=request.qualification_track,
        qualification_policy_id=request.qualification_policy_id,
    )


def request_with_admitted_assets(
    request: PanelRobustnessJobRequest,
    resolved: ResolvedPanelRobustnessExecution,
) -> PanelRobustnessJobRequest:
    proposed = next(
        (item for item in resolved.symbols if item.symbol == resolved.proposed_symbol),
        None,
    )
    base_asset = (
        proposed.base_asset
        if proposed is not None
        else resolved.specification.get("base_asset")
    )
    quote_asset = (
        proposed.quote_asset
        if proposed is not None
        else resolved.specification.get("quote_asset")
    )
    if not base_asset or not quote_asset:
        return request
    base = request.base.model_copy(
        update={
            "base_asset": base_asset,
            "quote_asset": quote_asset,
        }
    )
    return request.model_copy(update={"base": base})


def identity_for(
    resolved: ResolvedPanelRobustnessExecution,
    candidate_binding: PanelRobustnessCandidateBinding | None = None,
) -> PanelRobustnessJobIdentity:
    configuration = content_identity(
        "panel-robustness-configuration/v1",
        {key: value for key, value in resolved.specification.items() if key != "data"},
    )
    contract = content_identity(
        "panel-robustness-contract/v1", resolved.resampling_contract
    )
    request_payload: dict[str, Any] = {
        "configuration": configuration,
        "contract": contract,
        "proposed_symbol": resolved.proposed_symbol,
        "window_start": resolved.window_start.isoformat(),
        "window_end": resolved.window_end.isoformat(),
        "canonical_panel_symbols": list(resolved.canonical_panel_symbols),
        "evaluation_symbols": list(resolved.evaluation_symbols),
        "producer": PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
        "qualification_track": resolved.qualification_track,
        "qualification_policy_id": resolved.qualification_policy_id,
        "evidence_policy": {
            "ticket17_schema": TICKET17_EVIDENCE_SCHEMA,
            "concentration_schema": TICKET17_CONCENTRATION_EVIDENCE_SCHEMA,
            "concentration_gate_id": TICKET17_CONCENTRATION_GATE_ID,
        },
        "input_scope": "development-only/v1",
        "development_window": {
            "start": resolved.window_start.isoformat(),
            "end_exclusive": resolved.development_end.isoformat(),
        },
        "datasets": [
            {
                "symbol": item.symbol,
                "base_asset": item.base_asset,
                "quote_asset": item.quote_asset,
                "dataset_id": item.dataset_id,
                "status": item.status,
                "reason": item.reason,
                "partition_identities": list(item.partition_identities),
            }
            for item in resolved.symbols
        ],
    }
    calendar_identity = resolved.resampling_contract.get("calendar_identity")
    if isinstance(calendar_identity, str):
        request_payload["calendar_identity"] = calendar_identity
    if candidate_binding is not None:
        # Unbound requests keep their pre-existing identity; a bound request is
        # reusable only for this exact candidate, engine, dataset, and producer.
        request_payload["candidate_binding"] = candidate_binding.model_dump(mode="json")
    request = content_identity("panel-robustness-request/v4", request_payload)
    cache_key = content_identity("panel-robustness-cache/v4", {"request": request})
    proposed_dataset = next(
        (
            item.dataset_id
            for item in resolved.symbols
            if item.symbol == resolved.proposed_symbol and item.dataset_id
        ),
        "missing",
    )
    return PanelRobustnessJobIdentity(
        code=PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
        configuration=configuration,
        contract=contract,
        request=request,
        proposed_dataset=proposed_dataset,
        cache_key=cache_key,
    )


def resample_panel_minutes(
    *,
    symbol: str,
    source_dataset_id: str,
    source_manifest_identity: str,
    partition_identities: list[str],
    start: datetime,
    end: datetime,
    candles: Iterable[Any],
    contract: dict[str, Any],
) -> dict[str, Any]:
    final_partial_bucket_policy = str(
        contract.get("final_partial_bucket_policy", FINAL_PARTIAL_BUCKET_POLICY)
    )
    if final_partial_bucket_policy != FINAL_PARTIAL_BUCKET_POLICY:
        raise ValueError(
            f"unsupported final partial bucket policy: {final_partial_bucket_policy}"
        )
    versioned_contract = {
        **contract,
        "kind": RESAMPLING_CONTRACT_KIND,
        "algorithm": RESAMPLING_ALGORITHM,
        "algorithm_version": RESAMPLING_ALGORITHM_VERSION,
        "final_partial_bucket_policy": final_partial_bucket_policy,
    }
    records: list[dict[str, Any]] = []
    missing_bucket_starts: list[str] = []
    dropped_partial_bucket_start: str | None = None
    sub_daily_gap_days = 0
    sub_daily_gap_minutes = 0
    bucket_size = timedelta(days=1)
    expected_bucket_starts: list[datetime] = []
    cursor = start
    while cursor < end:
        expected_bucket_starts.append(cursor)
        cursor += bucket_size

    by_bucket: dict[datetime, dict[str, Any]] = {}
    previous_stamp: datetime | None = None
    for candle in candles:
        stamp = candle.timestamp.astimezone(timezone.utc)
        if previous_stamp is not None and stamp <= previous_stamp:
            raise ValueError(
                "panel resampling requires strictly increasing, unique minute timestamps"
            )
        previous_stamp = stamp
        bucket = datetime(stamp.year, stamp.month, stamp.day, tzinfo=timezone.utc)
        aggregate = by_bucket.get(bucket)
        if aggregate is None:
            by_bucket[bucket] = {
                "count": 1,
                "first": candle,
                "last": candle,
                "high": float(candle.high),
                "low": float(candle.low),
                "volume": float(candle.volume),
            }
        else:
            aggregate["count"] += 1
            aggregate["last"] = candle
            aggregate["high"] = max(aggregate["high"], float(candle.high))
            aggregate["low"] = min(aggregate["low"], float(candle.low))
            aggregate["volume"] += float(candle.volume)

    for bucket_start in expected_bucket_starts:
        # A partial final bucket is dropped only when the requested window ends
        # inside it. Equality means the endpoint is aligned; missing source
        # minutes in that full day are a data gap governed by Ticket 49.
        if (
            bucket_start + bucket_size > end
            and final_partial_bucket_policy == "drop"
        ):
            dropped_partial_bucket_start = bucket_start.isoformat()
            continue
        aggregate = by_bucket.get(bucket_start)
        expected_minutes = int(bucket_size.total_seconds() // 60)
        if aggregate is None:
            missing_bucket_starts.append(bucket_start.isoformat())
            continue
        if aggregate["count"] < expected_minutes:
            # Otherwise: emit daily bar with sub-daily gap tracking
            sub_daily_gap_days += 1
            sub_daily_gap_minutes += expected_minutes - aggregate["count"]

        # Emit the daily OHLCV record (for full and partial days >= 1 minute)
        first = aggregate["first"]
        last = aggregate["last"]
        records.append(
            {
                "timestamp": bucket_start.isoformat(),
                "open": float(first.open),
                "high": aggregate["high"],
                "low": aggregate["low"],
                "close": float(last.close),
                "volume": aggregate["volume"],
            }
        )

    coverage_complete = not missing_bucket_starts
    source_dataset_identity = content_identity(
        "panel-source-dataset/v1",
        {
            "symbol": symbol,
            "dataset_id": source_dataset_id,
            "manifest_identity": source_manifest_identity,
            "partition_identities": partition_identities,
        },
    )
    source_range_identity = content_identity(
        "panel-source-range/v1",
        {
            "dataset_identity": source_dataset_identity,
            "source_interval": contract.get("source_interval", SOURCE_INTERVAL),
            "start": start,
            "end": end,
        },
    )
    derived_candles = [
        Candle(
            timestamp=datetime.fromisoformat(record["timestamp"]),
            open=record["open"],
            high=record["high"],
            low=record["low"],
            close=record["close"],
            volume=record["volume"],
            index=index,
        )
        for index, record in enumerate(records)
    ]
    derived_identity = derived_interval_identity(
        source_dataset_identity=source_dataset_identity,
        source_range_identity=source_range_identity,
        source_interval=str(contract.get("source_interval", SOURCE_INTERVAL)),
        target_interval=str(contract.get("target_interval", TARGET_INTERVAL)),
        algorithm=RESAMPLING_ALGORITHM,
        algorithm_version=RESAMPLING_ALGORITHM_VERSION,
        aggregation_boundary=str(contract.get("aggregation_boundary", "utc_day_start")),
        aggregation_timezone=str(contract.get("aggregation_timezone", "UTC")),
        requested_start=start,
        requested_end=end,
        candles=derived_candles,
    )
    series_identity = derived_identity.dataset_identity
    note = (
        f"resampled {TARGET_INTERVAL} calendar contains missing bucket(s): "
        + ", ".join(missing_bucket_starts[:5])
        if missing_bucket_starts
        else (
            f"dropped the trailing partial {TARGET_INTERVAL} bucket starting "
            f"{dropped_partial_bucket_start} by contract"
            if dropped_partial_bucket_start is not None
            else (
                f"resampled {TARGET_INTERVAL} calendar is complete with "
                f"{sub_daily_gap_days} sub-daily gap day(s) and "
                f"{sub_daily_gap_minutes} missing minute(s)"
                if sub_daily_gap_days
                else f"resampled {TARGET_INTERVAL} calendar is complete"
            )
        )
    )
    return {
        "kind": "dataframe",
        "records": records,
        "dataset_identity": series_identity,
        "range_identity": derived_identity.range_identity,
        "source_dataset_id": source_dataset_id,
        "source_dataset_identity": source_dataset_identity,
        "source_range_identity": source_range_identity,
        "source_manifest_identity": source_manifest_identity,
        "source_partition_identities": partition_identities,
        "resampling": {
            **versioned_contract,
            "contract_identity": content_identity(
                "panel-resampling-contract/v1", versioned_contract
            ),
            "series_identity": series_identity,
            "range_identity": derived_identity.range_identity,
            "source_dataset_identity": source_dataset_identity,
            "source_range_identity": source_range_identity,
            "sequence_identity": derived_identity.sequence_identity,
        },
        "calendar": {
            "window_start": start.astimezone(timezone.utc).isoformat(),
            "window_end_exclusive": end.astimezone(timezone.utc).isoformat(),
            "expected_bucket_count": len(expected_bucket_starts),
            "observed_bucket_count": len(records),
            "missing_bucket_starts": missing_bucket_starts,
            "dropped_partial_bucket_start": dropped_partial_bucket_start,
            "coverage_complete": coverage_complete,
            "coverage_note": note,
            "sub_daily_gap_days": sub_daily_gap_days,
            "sub_daily_gap_minutes": sub_daily_gap_minutes,
            "window_admission": "analysis-interval-coverage/v1",
        },
    }


def build_panel_robustness_base(
    resolved: ResolvedPanelRobustnessExecution,
    panel_repository,
    *,
    progress: Callable[[str, float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    readiness = resolved.resampling_contract.get("calendar_readiness")
    if isinstance(readiness, dict) and readiness.get("status") != "ready":
        raise ValueError(
            str(readiness.get("reason") or "candidate panel calendar is blocked")
        )

    def tick(stage: str, fraction: float) -> None:
        if should_cancel is not None and should_cancel():
            raise EvidenceCancelled(f"cancelled during {stage}")
        if progress is not None:
            progress(stage, fraction)

    base = copy.deepcopy(resolved.specification)
    panel_data: dict[str, Any] = {}
    symbols = list(resolved.symbols)
    for index, item in enumerate(symbols):
        tick(
            f"resolve:{item.symbol}",
            0.05 + (0.35 * index / max(len(symbols), 1)),
        )
        if item.status != "VERIFIED" or item.dataset_id is None:
            panel_data[item.symbol] = {
                "kind": "dataframe",
                "records": [],
                "symbol_metadata": {
                    "base_asset": item.base_asset,
                    "quote_asset": item.quote_asset,
                },
                "status": item.status,
                "reason": item.reason,
                "calendar": {
                    "coverage_complete": False,
                    "coverage_note": item.reason,
                    "missing_bucket_starts": [],
                    "dropped_partial_bucket_start": None,
                },
            }
            continue
        snapshot_end = resolved.development_end
        snapshot = panel_repository.create_analysis_snapshot(
            item.dataset_id, resolved.window_start, snapshot_end
        )
        minute_candles = iter_production_analysis_snapshot_candles(
            Path(snapshot["manifest_path"])
        )
        resampling_contract = {
            **resolved.resampling_contract,
            "window_end": snapshot_end.isoformat(),
        }
        panel_data[item.symbol] = resample_panel_minutes(
            symbol=item.symbol,
            source_dataset_id=item.dataset_id,
            source_manifest_identity=str(snapshot["manifest_sha256"]),
            partition_identities=list(snapshot["partition_identities"]),
            start=resolved.window_start,
            end=snapshot_end,
            candles=minute_candles,
            contract=resampling_contract,
        )
        series = panel_data[item.symbol]
        series["symbol_metadata"] = {
            "base_asset": item.base_asset,
            "quote_asset": item.quote_asset,
        }
        series["holdout_archive_status"] = item.holdout_status
        split = split_records(
            list(series.get("records") or []),
            training_months=TRAIN_MONTHS,
            rolling_folds=ROLLING_FOLDS,
            test_months=TEST_MONTHS,
            source_start=resolved.window_start,
            source_end=resolved.window_end,
            source_origin_identity=item.dataset_id,
            source_dataset_identity=series.get("dataset_identity"),
            symbol=item.symbol,
            interval=str(resampling_contract.get("target_interval") or TARGET_INTERVAL),
            derivation_policy=TICKET17_DEVELOPMENT_DERIVATION_POLICY,
            calendar=(
                series.get("calendar")
                if isinstance(series.get("calendar"), dict)
                else None
            ),
        )
        development_contract = split.contract
        resampling_identity = series.get("resampling")
        resampling_identity = (
            resampling_identity if isinstance(resampling_identity, dict) else {}
        )
        development_snapshot = {
            "start": resolved.window_start.isoformat(),
            "end_exclusive": resolved.development_end.isoformat(),
            "dataset_identity": series.get("dataset_identity"),
            "range_identity": series.get("range_identity"),
            "sequence_identity": resampling_identity.get("sequence_identity"),
        }
        # The source geometry includes the locked interval, while this producer
        # receives a development-only snapshot. Keep the two identities
        # separate so no partial development sequence is mislabeled as a
        # full-window source identity.
        development_contract["source_dataset_identity"] = series.get("dataset_identity")
        development_contract["source_range_identity"] = series.get("range_identity")
        development_contract["source_sequence_identity"] = resampling_identity.get(
            "sequence_identity"
        )
        development_contract["source"] = {
            "start": development_contract["source"]["start"],
            "end_exclusive": development_contract["source"]["end_exclusive"],
            "records_scope": "development_only",
        }
        development_contract["development_snapshot"] = development_snapshot
        development_contract["analysis_input_contract"] = {
            "schema": TICKET17_ANALYSIS_INPUT_CONTRACT_SCHEMA,
            "symbol": item.symbol,
            "source_dataset_id": item.dataset_id,
            "source_manifest_identity": str(snapshot["manifest_sha256"]),
            "source_partition_identities": list(
                snapshot.get("partition_identities") or []
            ),
            "source_dataset_identity": resampling_identity.get(
                "source_dataset_identity"
            ),
            "source_range_identity": resampling_identity.get("source_range_identity"),
            "resampled_series_dataset_identity": series.get("dataset_identity"),
            "resampled_series_range_identity": series.get("range_identity"),
            "resampled_series_sequence_identity": resampling_identity.get(
                "sequence_identity"
            ),
            "source_interval": resampling_identity.get("source_interval"),
            "target_interval": resampling_identity.get("target_interval"),
            "algorithm": resampling_identity.get("algorithm"),
            "algorithm_version": resampling_identity.get("algorithm_version"),
            "aggregation_boundary": resampling_identity.get(
                "aggregation_boundary"
            ),
            "aggregation_timezone": resampling_identity.get(
                "aggregation_timezone"
            ),
            "resampling_contract_identity": resampling_identity.get(
                "contract_identity"
            ),
            "resampling_contract": copy.deepcopy(resampling_contract),
            "calendar_identity": resolved.resampling_contract.get(
                "calendar_identity"
            ),
        }
        development_contract["locked_holdout"] = {
            "start": development_contract["locked_holdout"]["start"],
            "end_exclusive": development_contract["locked_holdout"]["end_exclusive"],
            "required_months": development_contract["locked_holdout"][
                "required_months"
            ],
            "status": "NOT_EVALUATED",
            "archive_status": item.holdout_status,
            "values_read": False,
            "values_exposed": False,
        }
        series["development_holdout_contract"] = development_contract

    base["symbol"] = resolved.proposed_symbol
    base["panel_data"] = panel_data
    base["data"] = panel_data[resolved.proposed_symbol]
    base["panel_contract"] = {
        **resolved.resampling_contract,
        "canonical_panel_symbols": list(resolved.canonical_panel_symbols),
        "evaluation_symbols": list(resolved.evaluation_symbols),
        "asset_metadata": {
            item.symbol: {
                "base_asset": item.base_asset,
                "quote_asset": item.quote_asset,
            }
            for item in resolved.symbols
        },
        "coverage_window": {
            "start": resolved.window_start.isoformat(),
            "end": resolved.window_end.isoformat(),
        },
        "development_snapshot_window": {
            "start": resolved.window_start.isoformat(),
            "end_exclusive": resolved.development_end.isoformat(),
        },
    }
    return base
