"""Backend-owned Ticket 46 panel-resolution and resampling contract."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from backend.schemas import (
    PanelRobustnessCandidateBinding,
    PanelRobustnessJobIdentity,
    PanelRobustnessJobRequest,
)
from gridlab.canonical._identity import content_identity
from gridlab.core.models import Candle
from gridlab.data.binance_panel import load_production_analysis_snapshot_candles
from gridlab.data.derived_interval import derived_interval_identity
from gridlab.research.panel_robustness import (
    EvidenceCancelled,
    PANEL_SYMBOLS,
    ROLLING_FOLDS,
    REQUIRED_MONTHS,
    TEST_MONTHS,
    TRAIN_MONTHS,
)
from gridlab.research.development_holdout import add_months, month_start, window_month_counts


PANEL_ROBUSTNESS_JOB_CODE_IDENTITY = "gridlab/ticket-46/panel-robustness-job/v1"
TARGET_INTERVAL = "1d"
SOURCE_INTERVAL = "1m"
FINAL_PARTIAL_BUCKET_POLICY = "drop"


@dataclass(frozen=True)
class ResolvedPanelSymbol:
    symbol: str
    dataset_id: str | None
    partition_identities: tuple[str, ...]
    status: str
    reason: str | None = None
    holdout_status: str = "NOT_READY"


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

    @property
    def development_end(self) -> datetime:
        development_months = window_month_counts(
            TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS
        )[0]
        return add_months(self.window_start, development_months)


def _range_covers(item: dict[str, Any], start: datetime, end: datetime) -> bool:
    return (
        datetime.fromisoformat(str(item["start"])) <= start
        and datetime.fromisoformat(str(item["end"])) >= end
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
    window_end = month_start(request.end)
    if window_end <= request.start.astimezone(timezone.utc):
        raise ValueError(
            "the selected verified range does not contain a full closed month for Ticket 17 evidence"
        )
    window_start = add_months(window_end, -REQUIRED_MONTHS)
    development_months = window_month_counts(
        TRAIN_MONTHS, ROLLING_FOLDS, TEST_MONTHS
    )[0]
    development_end = add_months(window_start, development_months)
    specification = request.base.to_spec()
    specification["symbol"] = proposed_symbol

    contract = {
        "kind": "production-panel-resampling/v1",
        "source_interval": SOURCE_INTERVAL,
        "target_interval": request.analysis_interval,
        "algorithm": "ohlcv_utc_bucket_aggregation",
        "algorithm_version": "v1",
        "aggregation_boundary": "utc_day_start",
        "aggregation_timezone": "UTC",
        "aggregation": "open:first, high:max, low:min, close:last, volume:sum",
        "calendar_gap_policy": "preserve_missing_buckets",
        "final_partial_bucket_policy": FINAL_PARTIAL_BUCKET_POLICY,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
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
        # Ticket 49: use daily-analysis-interval admission (analysis_ranges) instead of
        # 1-minute strict verified_ranges for window selection. This is the declared
        # daily-coverage gate distinct from strict replay (Ticket 19).
        coverage_ranges = dataset.get("analysis_ranges") or dataset.get("verified_ranges", [])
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
                        dataset, window_start, window_end
                    ),
                    status="INSUFFICIENT_COVERAGE",
                    reason=(
                        f"verified local production coverage does not contain the required "
                        f"{development_months}-month development window "
                        f"{window_start.isoformat()}..{development_end.isoformat()}; "
                        f"available verified ranges: {available}"
                    ),
                )
            )
            continue
        resolved_symbols.append(
            ResolvedPanelSymbol(
                symbol=symbol,
                dataset_id=str(dataset["dataset_id"]),
                partition_identities=_overlapping_partition_identities(
                    dataset, window_start, window_end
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
    )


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
        "datasets": [
            {
                "symbol": item.symbol,
                "dataset_id": item.dataset_id,
                "status": item.status,
                "reason": item.reason,
                "partition_identities": list(item.partition_identities),
            }
            for item in resolved.symbols
        ],
    }
    if candidate_binding is not None:
        # Unbound requests keep their pre-existing identity; a bound request is
        # reusable only for this exact candidate, engine, dataset, and producer.
        request_payload["candidate_binding"] = candidate_binding.model_dump(mode="json")
    request = content_identity("panel-robustness-request/v1", request_payload)
    cache_key = content_identity("panel-robustness-cache/v1", {"request": request})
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
    candles: list[Any],
    contract: dict[str, Any],
) -> dict[str, Any]:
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

    by_bucket: dict[datetime, list[Any]] = {}
    for candle in candles:
        stamp = candle.timestamp.astimezone(timezone.utc)
        bucket = datetime(stamp.year, stamp.month, stamp.day, tzinfo=timezone.utc)
        by_bucket.setdefault(bucket, []).append(candle)

    for bucket_start in expected_bucket_starts:
        bucket_candles = by_bucket.get(bucket_start, [])
        expected_minutes = int(bucket_size.total_seconds() // 60)
        if not bucket_candles:
            missing_bucket_starts.append(bucket_start.isoformat())
            continue
        if len(bucket_candles) < expected_minutes:
            if (
                bucket_start + bucket_size >= end
                and FINAL_PARTIAL_BUCKET_POLICY == "drop"
            ):
                dropped_partial_bucket_start = bucket_start.isoformat()
                continue
            # Otherwise: emit daily bar with sub-daily gap tracking
            sub_daily_gap_days += 1
            sub_daily_gap_minutes += expected_minutes - len(bucket_candles)

        # Emit the daily OHLCV record (for full and partial days >= 1 minute)
        first = bucket_candles[0]
        last = bucket_candles[-1]
        records.append(
            {
                "timestamp": bucket_start.isoformat(),
                "open": float(first.open),
                "high": max(float(item.high) for item in bucket_candles),
                "low": min(float(item.low) for item in bucket_candles),
                "close": float(last.close),
                "volume": sum(float(item.volume) for item in bucket_candles),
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
        algorithm=str(
            contract.get("algorithm", "ohlcv_utc_bucket_aggregation")
        ),
        algorithm_version=str(contract.get("algorithm_version", "v1")),
        aggregation_boundary=str(
            contract.get("aggregation_boundary", "utc_day_start")
        ),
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
            else f"resampled {TARGET_INTERVAL} calendar is complete"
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
            **contract,
            "contract_identity": content_identity(
                "panel-resampling-contract/v1", contract
            ),
            "series_identity": series_identity,
            "range_identity": derived_identity.range_identity,
            "source_dataset_identity": source_dataset_identity,
            "source_range_identity": source_range_identity,
            "sequence_identity": derived_identity.sequence_identity,
        },
        "calendar": {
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
        include_holdout = item.holdout_status == "READY"
        snapshot_end = resolved.window_end if include_holdout else resolved.development_end
        snapshot = panel_repository.create_analysis_snapshot(
            item.dataset_id, resolved.window_start, snapshot_end
        )
        minute_candles = load_production_analysis_snapshot_candles(
            Path(snapshot["manifest_path"])
        )
        resampling_contract = (
            resolved.resampling_contract
            if include_holdout
            else {
                **resolved.resampling_contract,
                "window_end": snapshot_end.isoformat(),
            }
        )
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
        panel_data[item.symbol]["holdout_archive_status"] = item.holdout_status

    base["symbol"] = resolved.proposed_symbol
    base["panel_data"] = panel_data
    base["data"] = panel_data[resolved.proposed_symbol]
    base["panel_contract"] = {
        **resolved.resampling_contract,
        "canonical_panel_symbols": list(resolved.canonical_panel_symbols),
        "evaluation_symbols": list(resolved.evaluation_symbols),
        "coverage_window": {
            "start": resolved.window_start.isoformat(),
            "end": resolved.window_end.isoformat(),
        },
    }
    return base
