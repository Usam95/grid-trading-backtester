"""Content identities and UTC OHLCV aggregation for derived market intervals."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from gridlab.canonical._identity import content_identity
from gridlab.core.models import Candle


_INTERVAL_PATTERN = re.compile(r"^(?P<count>[1-9][0-9]*)(?P<unit>[mhd])$")
_UNIT_SECONDS = {"m": 60, "h": 60 * 60, "d": 24 * 60 * 60}


@dataclass(frozen=True, slots=True)
class DerivedIntervalIdentity:
    """The immutable identity of one transformed market range."""

    dataset_identity: str
    range_identity: str
    sequence_identity: str
    contract_identity: str
    source_dataset_identity: str
    source_range_identity: str
    source_interval: str
    target_interval: str
    requested_start: str
    requested_end: str


@dataclass(frozen=True, slots=True)
class IntervalEvidenceAdmissibility:
    """Fail-closed interval classification for immutable research evidence."""

    classification: str
    reason: str
    comparison_compatible: bool
    finalist_eligible: bool
    candidate_eligible: bool


def _interval_seconds(interval: str) -> int:
    match = _INTERVAL_PATTERN.fullmatch(interval)
    if match is None:
        raise ValueError(f"unsupported market interval: {interval!r}")
    return int(match.group("count")) * _UNIT_SECONDS[match.group("unit")]


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("derived market ranges require timezone-aware timestamps")
    return value.astimezone(timezone.utc)


def _utc_iso(value: datetime) -> str:
    return _utc(value).isoformat().replace("+00:00", "Z")


def _candle_records(candles: Sequence[Candle]) -> list[dict[str, Any]]:
    return [
        {
            "timestamp": _utc_iso(candle.timestamp),
            "open": candle.open,
            "high": candle.high,
            "low": candle.low,
            "close": candle.close,
            "volume": candle.volume,
        }
        for candle in candles
    ]


def derived_interval_identity(
    *,
    source_dataset_identity: str,
    source_range_identity: str,
    source_interval: str,
    target_interval: str,
    algorithm: str,
    algorithm_version: str,
    aggregation_boundary: str,
    aggregation_timezone: str,
    requested_start: datetime,
    requested_end: datetime,
    candles: Sequence[Candle],
) -> DerivedIntervalIdentity:
    """Bind source, transformation contract, requested range and output bytes.

    The two returned identities are intentionally namespaced and never reuse
    the source dataset or range identity.  Downstream caches and durable jobs
    can consume these values through their existing dataset/range identity
    fields without a second cache key contract.
    """

    if not source_dataset_identity or not source_range_identity:
        raise ValueError("source dataset and range identities are required")
    if not algorithm or not algorithm_version:
        raise ValueError("resampling algorithm and version are required")
    if not aggregation_boundary or not aggregation_timezone:
        raise ValueError("aggregation boundary and timezone are required")
    start = _utc(requested_start)
    end = _utc(requested_end)
    if end <= start:
        raise ValueError("derived market range end must be after start")

    records = _candle_records(candles)
    sequence_identity = content_identity("derived-interval-sequence/v1", records)
    contract = {
        "source_dataset_identity": source_dataset_identity,
        "source_range_identity": source_range_identity,
        "source_interval": source_interval,
        "target_interval": target_interval,
        "algorithm": algorithm,
        "algorithm_version": algorithm_version,
        "aggregation_boundary": aggregation_boundary,
        "aggregation_timezone": aggregation_timezone,
        "requested_start": _utc_iso(start),
        "requested_end": _utc_iso(end),
        "sequence_identity": sequence_identity,
    }
    contract_identity = content_identity("derived-interval-contract/v1", contract)
    dataset_identity = content_identity(
        "derived-interval-dataset/v1",
        {"contract_identity": contract_identity, **contract},
    )
    range_identity = content_identity(
        "derived-interval-range/v1",
        {
            "dataset_identity": dataset_identity,
            "source_range_identity": source_range_identity,
            "requested_start": _utc_iso(start),
            "requested_end": _utc_iso(end),
            "sequence_identity": sequence_identity,
        },
    )
    return DerivedIntervalIdentity(
        dataset_identity=dataset_identity,
        range_identity=range_identity,
        sequence_identity=sequence_identity,
        contract_identity=contract_identity,
        source_dataset_identity=source_dataset_identity,
        source_range_identity=source_range_identity,
        source_interval=source_interval,
        target_interval=target_interval,
        requested_start=_utc_iso(start),
        requested_end=_utc_iso(end),
    )


def classify_interval_evidence(
    metadata: dict[str, Any], *, required_interval: str
) -> IntervalEvidenceAdmissibility:
    """Classify native versus resampled evidence without repairing old identity.

    Resampled intervals remain useful for discovery. They cannot satisfy a
    native interval requirement, enter comparisons, or cross finalist and
    candidate gates. Legacy metadata that names the source dataset/range for
    transformed observations receives a specific, visible reason.
    """

    source_interval = metadata.get("source_interval")
    replay_interval = metadata.get("replay_interval", metadata.get("target_interval"))
    if not isinstance(source_interval, str) or not isinstance(replay_interval, str):
        return IntervalEvidenceAdmissibility(
            classification="NOT_EVALUATED",
            reason="interval provenance is missing; native evidence compatibility was not established.",
            comparison_compatible=False,
            finalist_eligible=False,
            candidate_eligible=False,
        )

    source_dataset_identity = metadata.get("source_dataset_identity")
    source_range_identity = metadata.get("source_range_identity")
    dataset_identity = metadata.get("dataset_identity")
    range_identity = metadata.get("range_identity")
    reuses_source_identity = (
        isinstance(source_dataset_identity, str)
        and dataset_identity == source_dataset_identity
    ) or (
        isinstance(source_range_identity, str)
        and range_identity == source_range_identity
    )
    legacy_without_source_fields = not isinstance(
        source_dataset_identity, str
    ) or not isinstance(source_range_identity, str)

    if source_interval != replay_interval:
        reason = (
            "legacy resampled artifact retains the source identity; it remains "
            "exploratory and is excluded from comparisons, finalist replay, and candidate eligibility."
            if reuses_source_identity or legacy_without_source_fields
            else (
                f"derived {replay_interval} evidence cannot satisfy native "
                f"{required_interval} evidence or enter comparisons, finalist replay, "
                "or candidate eligibility."
            )
        )
        return IntervalEvidenceAdmissibility(
            classification="EXPLORATORY",
            reason=reason,
            comparison_compatible=False,
            finalist_eligible=False,
            candidate_eligible=False,
        )

    if replay_interval != required_interval:
        return IntervalEvidenceAdmissibility(
            classification="EXPLORATORY",
            reason=(
                f"{replay_interval} evidence cannot satisfy the required native "
                f"{required_interval} interval."
            ),
            comparison_compatible=False,
            finalist_eligible=False,
            candidate_eligible=False,
        )

    return IntervalEvidenceAdmissibility(
        classification="NATIVE",
        reason=f"evidence uses the required native {required_interval} interval.",
        comparison_compatible=True,
        finalist_eligible=True,
        candidate_eligible=True,
    )


def resample_ohlcv_candles(
    candles: Sequence[Candle],
    *,
    source_interval: str,
    target_interval: str,
    requested_start: datetime,
    requested_end: datetime,
) -> list[Candle]:
    """Aggregate complete source buckets on UTC epoch boundaries.

    Incomplete buckets at the requested range edges are omitted. An
    incomplete bucket wholly inside the requested range is rejected so a
    missing source observation cannot silently become qualifying evidence.
    """

    source_seconds = _interval_seconds(source_interval)
    target_seconds = _interval_seconds(target_interval)
    if target_seconds < source_seconds or target_seconds % source_seconds:
        raise ValueError("target interval must be an integer multiple of source interval")
    start = _utc(requested_start)
    end = _utc(requested_end)
    if end <= start:
        raise ValueError("requested range end must be after start")
    if not candles:
        raise ValueError("resampling requires source candles")

    by_bucket: dict[datetime, dict[datetime, Candle]] = {}
    target_delta = timedelta(seconds=target_seconds)
    source_delta = timedelta(seconds=source_seconds)
    epoch_seconds = int(datetime(1970, 1, 1, tzinfo=timezone.utc).timestamp())
    for candle in candles:
        stamp = _utc(candle.timestamp)
        if stamp < start or stamp >= end:
            continue
        offset = int(stamp.timestamp()) - epoch_seconds
        bucket_offset = offset // target_seconds * target_seconds
        bucket_start = datetime.fromtimestamp(
            epoch_seconds + bucket_offset, tz=timezone.utc
        )
        bucket = by_bucket.setdefault(bucket_start, {})
        if stamp in bucket:
            raise ValueError(f"duplicate source observation at {stamp.isoformat()}")
        bucket[stamp] = candle

    # Only full UTC-aligned target buckets inside the requested range qualify.
    start_epoch = int(start.timestamp()) - epoch_seconds
    first_bucket_offset = (
        (start_epoch + target_seconds - 1) // target_seconds
    ) * target_seconds
    expected_starts: list[datetime] = []
    cursor = datetime.fromtimestamp(epoch_seconds + first_bucket_offset, tz=timezone.utc)
    while cursor + target_delta <= end:
        expected_starts.append(cursor)
        cursor += target_delta

    result: list[Candle] = []
    expected_count = target_seconds // source_seconds
    for bucket_start in expected_starts:
        bucket = by_bucket.get(bucket_start, {})
        expected_timestamps = [
            bucket_start + index * source_delta for index in range(expected_count)
        ]
        if len(bucket) != expected_count or any(
            stamp not in bucket for stamp in expected_timestamps
        ):
            raise ValueError(
                f"incomplete source bucket at {bucket_start.isoformat()}"
            )
        ordered = [bucket[stamp] for stamp in expected_timestamps]
        result.append(
            Candle(
                timestamp=bucket_start,
                open=float(ordered[0].open),
                high=max(float(item.high) for item in ordered),
                low=min(float(item.low) for item in ordered),
                close=float(ordered[-1].close),
                volume=sum(float(item.volume) for item in ordered),
                index=len(result),
                extra={},
            )
        )
    if not result:
        raise ValueError("requested range contains no complete target interval buckets")
    return result
