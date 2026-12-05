"""Shared calendar and identity contract for development and locked holdout data."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from gridlab.canonical._identity import content_identity
from gridlab.core.models import Candle
from gridlab.data.derived_interval import derived_interval_identity


TRAIN_MONTHS = 22
ROLLING_FOLDS = 4
TEST_MONTHS = 3
HOLDOUT_MONTHS = 10
CONTRACT_SCHEMA = "development-holdout-calendar/v2"
DERIVATION_POLICY = "calendar-slice-from-walk-forward-fold-geometry/v2"


def _utc(value: datetime | str) -> datetime:
    stamp = (
        value
        if isinstance(value, datetime)
        else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    )
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def month_start(value: datetime | str) -> datetime:
    stamp = _utc(value)
    return datetime(stamp.year, stamp.month, 1, tzinfo=timezone.utc)


def add_months(value: datetime, count: int) -> datetime:
    index = value.year * 12 + value.month - 1 + count
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=timezone.utc)


def window_month_counts(
    training_months: int,
    rolling_folds: int,
    test_months: int,
    holdout_months: int = HOLDOUT_MONTHS,
) -> tuple[int, int]:
    """Return development and source durations from the accepted fold geometry."""
    if min(training_months, rolling_folds, test_months, holdout_months) < 1:
        raise ValueError("development/holdout calendar geometry must be positive")
    development_months = training_months + rolling_folds * test_months
    return development_months, development_months + holdout_months


def derive_window_contract(
    start: datetime | str,
    *,
    training_months: int,
    rolling_folds: int,
    test_months: int,
    holdout_months: int = HOLDOUT_MONTHS,
) -> dict[str, Any]:
    """Derive the exact half-open ranges without naming any calendar dates."""
    development_months, source_months = window_month_counts(
        training_months, rolling_folds, test_months, holdout_months
    )
    source_start = month_start(start)
    development_end = add_months(source_start, development_months)
    source_end = add_months(source_start, source_months)
    geometry = {
        "training_months": training_months,
        "rolling_folds": rolling_folds,
        "test_months": test_months,
        "development_months": development_months,
        "holdout_months": holdout_months,
        "source_months": source_months,
    }
    return {
        "schema": CONTRACT_SCHEMA,
        "policy": DERIVATION_POLICY,
        "geometry": geometry,
        "source": {
            "start": source_start.isoformat(),
            "end_exclusive": source_end.isoformat(),
        },
        "development": {
            "start": source_start.isoformat(),
            "end_exclusive": development_end.isoformat(),
            "required_months": development_months,
        },
        "locked_holdout": {
            "start": development_end.isoformat(),
            "end_exclusive": source_end.isoformat(),
            "required_months": holdout_months,
        },
    }


def _record_timestamp(record: Any) -> datetime:
    value = record.timestamp if isinstance(record, Candle) else record["timestamp"]
    return _utc(value)


def slice_development_records(
    records: Iterable[Any],
    *,
    source_start: datetime | str,
    training_months: int,
    rolling_folds: int,
    test_months: int,
    holdout_months: int = HOLDOUT_MONTHS,
    require_within_development: bool = False,
) -> tuple[list[Any], dict[str, Any]]:
    """Select development rows by timestamp before any holdout OHLC is read.

    The locked interval is represented by its calendar boundary only. This
    helper deliberately touches record timestamps and never reads record
    prices or volumes.
    """
    expected = derive_window_contract(
        source_start,
        training_months=training_months,
        rolling_folds=rolling_folds,
        test_months=test_months,
        holdout_months=holdout_months,
    )
    start = _utc(expected["development"]["start"])
    end = _utc(expected["development"]["end_exclusive"])
    source_end = _utc(expected["source"]["end_exclusive"])
    included: list[Any] = []
    outside = False
    for record in records:
        timestamp = _record_timestamp(record)
        if start <= timestamp < end:
            included.append(record)
        else:
            if require_within_development and end <= timestamp < source_end:
                raise ValueError("pre-sliced development data contains a locked holdout candle")
            outside = True
    if require_within_development and outside:
        raise ValueError("pre-sliced development data contains a non-development candle")
    return included, expected


def _record_value(record: Any, name: str) -> Any:
    return getattr(record, name) if isinstance(record, Candle) else record[name]


def _record_payload(record: Any) -> dict[str, Any]:
    return {
        "timestamp": _record_timestamp(record).isoformat().replace("+00:00", "Z"),
        "open": _record_value(record, "open"),
        "high": _record_value(record, "high"),
        "low": _record_value(record, "low"),
        "close": _record_value(record, "close"),
        "volume": _record_value(record, "volume"),
    }


def _month_key(value: datetime) -> tuple[int, int]:
    return value.year, value.month


def _calendar_months(start: datetime, end: datetime) -> list[datetime]:
    months: list[datetime] = []
    cursor = start
    while cursor < end:
        months.append(cursor)
        cursor = add_months(cursor, 1)
    return months


def _candle_series(records: Iterable[Any]) -> list[Candle]:
    return [
        Candle(
            timestamp=_record_timestamp(record),
            open=float(_record_value(record, "open")),
            high=float(_record_value(record, "high")),
            low=float(_record_value(record, "low")),
            close=float(_record_value(record, "close")),
            volume=float(_record_value(record, "volume")),
            index=index,
        )
        for index, record in enumerate(records)
    ]


def _slice_identity(
    *,
    source_identity: str,
    start: datetime,
    end: datetime,
    interval: str,
    policy: str,
    records: list[Any],
) -> dict[str, str]:
    source_range_identity = content_identity(
        "development-holdout-source-range/v1",
        {
            "source_dataset_identity": source_identity,
            "start": start.isoformat(),
            "end_exclusive": end.isoformat(),
            "interval": interval,
            "derivation_policy": policy,
        },
    )
    derived = derived_interval_identity(
        source_dataset_identity=source_identity,
        source_range_identity=source_range_identity,
        source_interval=interval,
        target_interval=interval,
        algorithm="utc_calendar_slice",
        algorithm_version="v1",
        aggregation_boundary="utc_month_start",
        aggregation_timezone="UTC",
        requested_start=start,
        requested_end=end,
        candles=_candle_series(records),
    )
    return {
        "dataset_identity": derived.dataset_identity,
        "range_identity": derived.range_identity,
        "sequence_identity": derived.sequence_identity,
    }


@dataclass(frozen=True)
class DevelopmentHoldoutSplit:
    """A verified source window separated into development and locked data."""

    development_records: list[Any]
    holdout_records: list[Any]
    contract: dict[str, Any]


def split_records(
    records: list[Any],
    *,
    training_months: int,
    rolling_folds: int,
    test_months: int,
    source_start: datetime | str | None = None,
    source_end: datetime | str | None = None,
    source_origin_identity: str | None = None,
    source_dataset_identity: str | None = None,
    symbol: str = "UNKNOWN",
    interval: str = "unknown",
    derivation_policy: str = DERIVATION_POLICY,
    calendar: dict[str, Any] | None = None,
    holdout_months: int = HOLDOUT_MONTHS,
) -> DevelopmentHoldoutSplit:
    """Split records on the fold-derived boundary and bind each slice separately.

    The development series identity depends on its own candles and stable source
    lineage. The locked holdout is bound only to backend-owned source dataset
    and range metadata; its candle values are not read or hashed here.
    """
    if source_start is None:
        if not records:
            raise ValueError("a source start or non-empty candle records are required")
        source_start = min(_record_timestamp(record) for record in records)
    base = derive_window_contract(
        source_start,
        training_months=training_months,
        rolling_folds=rolling_folds,
        test_months=test_months,
        holdout_months=holdout_months,
    )
    source_start_at = _utc(base["source"]["start"])
    development_end_at = _utc(base["development"]["end_exclusive"])
    source_end_at = _utc(base["source"]["end_exclusive"])
    if source_end is not None and _utc(source_end) != source_end_at:
        raise ValueError(
            "declared source end does not match the fold-derived development/holdout window"
        )

    timed_records = [(_record_timestamp(record), record) for record in records]
    development_records = [
        record for stamp, record in timed_records if source_start_at <= stamp < development_end_at
    ]
    holdout_timestamps = [
        stamp for stamp, _record in timed_records if development_end_at <= stamp < source_end_at
    ]

    expected_development_months = _calendar_months(source_start_at, development_end_at)
    expected_holdout_months = _calendar_months(development_end_at, source_end_at)
    observed_development = {_month_key(_record_timestamp(record)) for record in development_records}
    observed_holdout = {_month_key(stamp) for stamp in holdout_timestamps}
    missing_development_months = [
        month.strftime("%Y-%m")
        for month in expected_development_months
        if _month_key(month) not in observed_development
    ]
    missing_holdout_months = [
        month.strftime("%Y-%m")
        for month in expected_holdout_months
        if _month_key(month) not in observed_holdout
    ]

    development_start_at = source_start_at
    development_times = [_record_timestamp(record) for record in development_records]
    development_order_valid = development_times == sorted(development_times) and len(
        development_times
    ) == len(set(development_times))

    calendar_facts = calendar or {}
    has_gap_list = isinstance(calendar_facts.get("missing_bucket_starts"), list)
    development_gaps = [
        str(value)
        for value in calendar_facts.get("missing_bucket_starts", [])
        if development_start_at <= _utc(str(value)) < development_end_at
    ]
    holdout_gaps = [
        str(value)
        for value in calendar_facts.get("missing_bucket_starts", [])
        if development_end_at <= _utc(str(value)) < source_end_at
    ]
    calendar_unknown_gap = calendar_facts.get("coverage_complete") is False and not has_gap_list
    development_calendar_complete = not development_gaps and not calendar_unknown_gap
    holdout_calendar_complete = not holdout_gaps and not calendar_unknown_gap
    calendar_scope_verified = False
    calendar_window_start = calendar_facts.get("window_start")
    calendar_window_end = calendar_facts.get("window_end_exclusive")
    if calendar_window_start is not None and calendar_window_end is not None:
        try:
            calendar_scope_verified = (
                _utc(calendar_window_start) == development_start_at
                and _utc(calendar_window_end) == development_end_at
            )
        except (TypeError, ValueError):
            calendar_scope_verified = False

    # Aggregate counts and sub-daily gap totals are safe to expose as
    # development facts only when the calendar declares the exact development
    # window. Per-bucket gaps are filtered by timestamp above.
    development_calendar_facts = {
        "window_start": development_start_at.isoformat(),
        "window_end_exclusive": development_end_at.isoformat(),
        "calendar_scope_verified": calendar_scope_verified,
        "expected_bucket_count": (
            calendar_facts.get("expected_bucket_count") if calendar_scope_verified else None
        ),
        "observed_bucket_count": (
            calendar_facts.get("observed_bucket_count") if calendar_scope_verified else None
        ),
        "missing_bucket_starts": list(development_gaps),
        "dropped_partial_bucket_start": (
            calendar_facts.get("dropped_partial_bucket_start")
            if calendar_scope_verified
            else None
        ),
        "coverage_complete": development_calendar_complete,
        "sub_daily_gap_days": (
            calendar_facts.get("sub_daily_gap_days") if calendar_scope_verified else None
        ),
        "sub_daily_gap_minutes": (
            calendar_facts.get("sub_daily_gap_minutes") if calendar_scope_verified else None
        ),
        "window_admission": calendar_facts.get("window_admission"),
    }
    # Calendar gaps remain visible to the downstream coverage gate. A complete
    # calendar month sequence is the readiness boundary for fold evidence; a
    # missing intramonth bucket keeps descriptive evidence computable while the
    # separate calendar gate fails closed.
    development_ready = bool(
        development_records and not missing_development_months and development_order_valid
    )
    holdout_ready = bool(
        source_dataset_identity
        and holdout_timestamps
        and not missing_holdout_months
        and holdout_calendar_complete
    )

    if source_origin_identity:
        origin_identity = source_origin_identity
    else:
        origin_identity = content_identity(
            "development-holdout-source-origin/v1",
            {
                "symbol": symbol.upper(),
                "start": source_start_at.isoformat(),
                "end_exclusive": source_end_at.isoformat(),
                "interval": interval,
                "derivation_policy": derivation_policy,
            },
        )

    source_range_identity = content_identity(
        "development-holdout-source-range/v1",
        {
            "source_origin_identity": origin_identity,
            "start": source_start_at.isoformat(),
            "end_exclusive": source_end_at.isoformat(),
            "interval": interval,
            "derivation_policy": derivation_policy,
        },
    )
    development_identity = _slice_identity(
        source_identity=origin_identity,
        start=source_start_at,
        end=development_end_at,
        interval=interval,
        policy=derivation_policy,
        records=sorted(development_records, key=_record_timestamp),
    )
    holdout_reference = (
        {
            "source_dataset_identity": source_dataset_identity,
            "source_range_identity": source_range_identity,
            "start": development_end_at.isoformat(),
            "end_exclusive": source_end_at.isoformat(),
            "interval": interval,
            "derivation_policy": derivation_policy,
        }
        if source_dataset_identity
        else None
    )
    holdout_identity = {
        "dataset_identity": (
            content_identity("locked-holdout-range-reference/v1", holdout_reference)
            if holdout_reference is not None
            else None
        ),
        "range_identity": (
            content_identity("locked-holdout-range/v1", holdout_reference)
            if holdout_reference is not None
            else None
        ),
        "sequence_identity": None,
        "identity_kind": "SOURCE_RANGE_REFERENCE",
    }
    full_source_identity = source_dataset_identity
    source_sequence_identity = None

    result_contract = {
        **base,
        "symbol": symbol.upper(),
        "source_origin_identity": origin_identity,
        "source_dataset_identity": full_source_identity,
        "source_range_identity": source_range_identity,
        "source_sequence_identity": source_sequence_identity,
        "source": {
            **base["source"],
            "dataset_identity": full_source_identity,
            "range_identity": source_range_identity,
            "sequence_identity": source_sequence_identity,
            "identity_kind": (
                "BACKEND_SOURCE_DATASET" if source_dataset_identity else "UNBOUND_SOURCE_RANGE"
            ),
        },
        "interval": interval,
        "derivation_policy": derivation_policy,
        "development": {
            **base["development"],
            **development_identity,
            "status": "READY" if development_ready else "INCOMPLETE",
            "observed_months": len(observed_development),
            "missing_months": missing_development_months,
            "calendar_complete": development_calendar_complete,
            "missing_buckets": development_gaps,
            "calendar_facts": development_calendar_facts,
            "input_order_valid": development_order_valid,
            "engine_input_max_timestamp": (
                max(development_times).isoformat() if development_times else None
            ),
        },
        "locked_holdout": {
            **base["locked_holdout"],
            **holdout_identity,
            "status": "READY" if holdout_ready else "NOT_READY",
            "observed_months": len(observed_holdout),
            "missing_months": missing_holdout_months,
            "calendar_complete": holdout_calendar_complete,
            "missing_buckets": holdout_gaps,
            "values_read": False,
            "values_exposed": False,
        },
        "development_only": bool(
            development_ready
            and all(source_start_at <= stamp < development_end_at for stamp in development_times)
        ),
        "holdout_exposed": any(
            development_start_at <= stamp < source_end_at and stamp >= development_end_at
            for stamp in development_times
        ),
    }
    return DevelopmentHoldoutSplit(
        development_records=development_records,
        # Keep the promotion holdout sealed at the split boundary. Readiness is
        # derived from timestamps and backend dataset metadata; no holdout rows
        # escape this contract for research code to inspect or reuse.
        holdout_records=[],
        contract=result_contract,
    )


def verify_pre_sliced_development(
    records: list[Any],
    contract: dict[str, Any],
    *,
    training_months: int,
    rolling_folds: int,
    test_months: int,
    holdout_months: int = HOLDOUT_MONTHS,
) -> DevelopmentHoldoutSplit:
    """Verify backend-sliced development records without reopening holdout values."""
    source_start = contract.get("source", {}).get("start")
    expected = derive_window_contract(
        source_start,
        training_months=training_months,
        rolling_folds=rolling_folds,
        test_months=test_months,
        holdout_months=holdout_months,
    )
    for section in ("source", "development", "locked_holdout"):
        for key in ("start", "end_exclusive"):
            if contract.get(section, {}).get(key) != expected[section].get(key):
                raise ValueError(
                    "development/holdout contract boundaries do not match fold geometry"
                )
    if contract.get("geometry") != expected.get("geometry"):
        raise ValueError("development/holdout contract geometry does not match fold inputs")
    locked_holdout = contract.get("locked_holdout")
    locked_holdout = locked_holdout if isinstance(locked_holdout, dict) else {}
    if (
        locked_holdout.get("values_read") is not False
        or locked_holdout.get("values_exposed") is not False
    ):
        raise ValueError(
            "pre-sliced contract must prove locked holdout values were not read or exposed"
        )

    source = contract.get("source")
    source = source if isinstance(source, dict) else {}
    development_only_scope = (
        source.get("records_scope") == "development_only"
        and locked_holdout.get("status") == "NOT_EVALUATED"
        and locked_holdout.get("dataset_identity") is None
        and locked_holdout.get("range_identity") is None
        and locked_holdout.get("sequence_identity") is None
    )
    if not development_only_scope:
        source_origin_identity = contract.get("source_origin_identity")
        if not isinstance(source_origin_identity, str) or not source_origin_identity:
            source_origin_identity = content_identity(
                "development-holdout-source-origin/v1",
                {
                    "symbol": str(contract.get("symbol") or "UNKNOWN").upper(),
                    "start": expected["source"]["start"],
                    "end_exclusive": expected["source"]["end_exclusive"],
                    "interval": str(contract.get("interval") or "unknown"),
                    "derivation_policy": str(
                        contract.get("derivation_policy") or DERIVATION_POLICY
                    ),
                },
            )
        source_range_identity = content_identity(
            "development-holdout-source-range/v1",
            {
                "source_origin_identity": source_origin_identity,
                "start": expected["source"]["start"],
                "end_exclusive": expected["source"]["end_exclusive"],
                "interval": str(contract.get("interval") or "unknown"),
                "derivation_policy": str(contract.get("derivation_policy") or DERIVATION_POLICY),
            },
        )
        if (
            contract.get("source_range_identity") != source_range_identity
            or source.get("range_identity") != source_range_identity
        ):
            raise ValueError("pre-sliced source-range identity does not match its boundaries")
        source_dataset_identity = contract.get("source_dataset_identity")
        if isinstance(source_dataset_identity, str) and source_dataset_identity:
            holdout_reference = {
                "source_dataset_identity": source_dataset_identity,
                "source_range_identity": source_range_identity,
                "start": expected["locked_holdout"]["start"],
                "end_exclusive": expected["locked_holdout"]["end_exclusive"],
                "interval": str(contract.get("interval") or "unknown"),
                "derivation_policy": str(contract.get("derivation_policy") or DERIVATION_POLICY),
            }
            expected_holdout_dataset = content_identity(
                "locked-holdout-range-reference/v1", holdout_reference
            )
            expected_holdout_range = content_identity("locked-holdout-range/v1", holdout_reference)
            if (
                locked_holdout.get("dataset_identity") != expected_holdout_dataset
                or locked_holdout.get("range_identity") != expected_holdout_range
                or locked_holdout.get("identity_kind") != "SOURCE_RANGE_REFERENCE"
                or locked_holdout.get("sequence_identity") is not None
            ):
                raise ValueError(
                    "pre-sliced locked-holdout identity does not match its source range"
                )
        elif any(
            locked_holdout.get(key) is not None
            for key in ("dataset_identity", "range_identity", "sequence_identity")
        ):
            raise ValueError("pre-sliced holdout identity is not bound to a source dataset")

        if locked_holdout.get("status") == "READY" and (
            not isinstance(source_dataset_identity, str)
            or not source_dataset_identity
            or locked_holdout.get("observed_months") != locked_holdout.get("required_months")
            or locked_holdout.get("missing_months") != []
            or locked_holdout.get("calendar_complete") is not True
        ):
            raise ValueError(
                "pre-sliced locked-holdout readiness is not supported by range metadata"
            )

    development_records, _ = slice_development_records(
        records,
        source_start=source_start,
        training_months=training_months,
        rolling_folds=rolling_folds,
        test_months=test_months,
        holdout_months=holdout_months,
        require_within_development=True,
    )
    split = split_records(
        development_records,
        training_months=training_months,
        rolling_folds=rolling_folds,
        test_months=test_months,
        source_start=source_start,
        source_origin_identity=str(contract.get("source_origin_identity") or ""),
        source_dataset_identity=str(contract.get("source_dataset_identity") or ""),
        symbol=str(contract.get("symbol") or "UNKNOWN"),
        interval=str(contract.get("interval") or "unknown"),
        derivation_policy=str(contract.get("derivation_policy") or DERIVATION_POLICY),
        holdout_months=holdout_months,
    )
    development_start = _utc(expected["development"]["start"])
    development_end = _utc(expected["development"]["end_exclusive"])
    if any(
        not (development_start <= _record_timestamp(record) < development_end)
        for record in development_records
    ):
        raise ValueError("pre-sliced development data contains a locked holdout candle")
    if (
        contract.get("development", {}).get("dataset_identity")
        != split.contract["development"]["dataset_identity"]
    ):
        raise ValueError("pre-sliced development data identity does not match its candles")
    merged = {
        **split.contract,
        **{
            key: value
            for key, value in contract.items()
            if key not in {"development", "locked_holdout", "source", "geometry"}
        },
        "source": expected["source"],
        "geometry": expected["geometry"],
        "development": {
            **contract["development"],
            "status": "READY"
            if split.contract["development"]["status"] == "READY"
            else "INCOMPLETE",
            "missing_months": split.contract["development"]["missing_months"],
            "engine_input_max_timestamp": split.contract["development"][
                "engine_input_max_timestamp"
            ],
        },
        "locked_holdout": {
            **contract["locked_holdout"],
            "values_read": False,
            "values_exposed": False,
        },
        "development_only": bool(
            split.contract["development_only"]
            and all(
                development_start <= _record_timestamp(record) < development_end
                for record in records
            )
        ),
        "holdout_exposed": any(
            development_start <= _record_timestamp(record) < development_end
            and _record_timestamp(record) >= _utc(expected["locked_holdout"]["start"])
            for record in records
        ),
    }
    return DevelopmentHoldoutSplit(
        development_records=list(records),
        holdout_records=[],
        contract=merged,
    )
