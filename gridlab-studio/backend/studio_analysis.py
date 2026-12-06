"""Backend-owned dataset browser and deterministic descriptive analysis."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backend import service

MAX_POINTS = 2_000


def _extrema_preserving_indices(
    high: np.ndarray,
    low: np.ndarray,
    volume: np.ndarray,
    count: int,
) -> np.ndarray:
    """Choose bounded chronological samples while retaining key extrema."""
    length = len(high)
    if length <= count:
        return np.arange(length, dtype=int)
    priority = [
        0,
        length - 1,
        int(np.argmax(high)),
        int(np.argmin(low)),
        int(np.argmax(volume)),
    ]
    selected: list[int] = []
    for index in priority:
        if index not in selected and len(selected) < count:
            selected.append(index)
    if len(selected) < count:
        for index in np.linspace(0, length - 1, count).astype(int):
            value = int(index)
            if value not in selected:
                selected.append(value)
                if len(selected) == count:
                    break
    return np.asarray(sorted(selected), dtype=int)


def _analysis_ranges(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Read descriptive-analysis coverage, including legacy indexes."""
    return item.get("analysis_ranges") or item.get("verified_ranges", [])


def _interval_source_order_count(
    partitions: list[dict[str, Any]], start: datetime, end: datetime
) -> int | None:
    """Sum source-order findings only when full partition scopes cover the interval."""
    if start >= end or not partitions:
        return None

    scopes: list[tuple[datetime, datetime, int]] = []
    for partition in partitions:
        try:
            coverage_start = datetime.fromisoformat(partition["coverage_start"])
            coverage_end = datetime.fromisoformat(partition["coverage_end"])
        except (KeyError, TypeError, ValueError):
            return None

        quality = partition.get("quality")
        count = quality.get("out_of_order") if isinstance(quality, dict) else None
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            return None
        scopes.append((coverage_start, coverage_end, count))

    scopes.sort(key=lambda scope: scope[0])
    cursor = start
    total = 0
    for coverage_start, coverage_end, count in scopes:
        if (
            coverage_start != cursor
            or coverage_end <= coverage_start
            or coverage_end > end
        ):
            return None
        total += count
        cursor = coverage_end

    return total if cursor == end else None


class DatasetAnalysisService:
    def __init__(self, root: Path, *, max_points: int = MAX_POINTS) -> None:
        self.root = root
        self.max_points = max_points

    def index(self) -> dict[str, Any]:
        return service.read_synchronized_production_archive(self.root)

    def datasets(self) -> dict[str, Any]:
        index = self.index()
        available = index["datasets"]
        return {
            "archive_id": index["archive_id"],
            "status": index["status"],
            "retrieved_at": index["retrieved_at"],
            "symbols": [item["symbol"] for item in available],
            "blocking_reasons": index["blocking_reasons"],
            "datasets": [self._dataset(item, index) for item in available],
        }

    def analyze(
        self,
        dataset_id: str,
        start: datetime,
        end: datetime,
        profile: str = "descriptive.v1",
        max_points: int = MAX_POINTS,
        range_identity: str | None = None,
    ) -> dict[str, Any]:
        index = self.index()
        dataset = next(
            (item for item in index["datasets"] if item["dataset_id"] == dataset_id),
            None,
        )
        if dataset is None:
            raise ValueError(f"dataset not found: {dataset_id}")
        dataset_view = self._dataset(dataset, index)
        reasons = (
            list(dataset_view["blocking_reasons"])
            if dataset_view["readiness"] == "blocked"
            else []
        )
        if start >= end:
            reasons.append("requested range start must be before end")
        selected_analysis_range = next(
            (
                range_item
                for range_item in _analysis_ranges(dataset)
                if datetime.fromisoformat(range_item["start"]) <= start
                and end <= datetime.fromisoformat(range_item["end"])
            ),
            None,
        )
        expected_range_identity = self._range_identity(
            dataset_id, selected_analysis_range
        )
        requested_range_identity = self._requested_range_identity(
            dataset_id, start, end
        )
        if range_identity is not None and range_identity not in {
            expected_range_identity,
            requested_range_identity,
        }:
            reasons.append(
                "requested range identity does not match the downloaded analysis range"
            )
        if selected_analysis_range is None:
            reasons.append("requested range is not covered by downloaded analysis data")
        if not selected_analysis_range or reasons:
            return self._blocked(dataset, index, start, end, profile, reasons)

        frames: list[pd.DataFrame] = []
        analysis_partitions: list[dict[str, Any]] = []
        for partition in dataset["partitions"]:
            if (
                not partition.get("active")
                or partition.get("verification_status") != "verified"
            ):
                continue
            if (
                datetime.fromisoformat(partition["coverage_end"]) <= start
                or datetime.fromisoformat(partition["coverage_start"]) >= end
            ):
                continue
            path = self.root / Path(partition["path"])
            if path.is_file():
                frames.append(pd.read_parquet(path))
                analysis_partitions.append(partition)
        if not frames:
            return self._blocked(
                dataset,
                index,
                start,
                end,
                profile,
                ["verified partition data is unavailable"],
            )
        frame = pd.concat(frames, ignore_index=True)
        frame["open_time"] = pd.to_datetime(frame["open_time"], utc=True)
        frame = frame[(frame.open_time >= start) & (frame.open_time < end)].sort_values(
            "open_time"
        )
        if frame.empty:
            return self._blocked(
                dataset,
                index,
                start,
                end,
                profile,
                ["requested range contains no candles"],
            )
        timestamps = pd.DatetimeIndex(frame["open_time"])
        expected_timestamps = pd.date_range(
            start=start, end=end, freq="1min", inclusive="left"
        )
        duplicate_count = int(timestamps.duplicated().sum())
        unique_timestamps = timestamps.drop_duplicates()
        selected_invalid_open_times = {
            datetime.fromisoformat(value)
            for partition in dataset["partitions"]
            if partition.get("active")
            for value in partition.get("invalid_open_times", [])
            if start <= datetime.fromisoformat(value) < end
        }
        interval_quality = {
            "rows": len(frame),
            "gaps": len(expected_timestamps.difference(unique_timestamps)),
            "duplicates": duplicate_count,
            "out_of_order": _interval_source_order_count(
                analysis_partitions, start, end
            ),
            "invalid_records": len(selected_invalid_open_times),
        }
        close = pd.to_numeric(frame["close"], errors="coerce").astype(float).to_numpy()
        open_ = pd.to_numeric(frame["open"], errors="coerce").astype(float).to_numpy()
        high = pd.to_numeric(frame["high"], errors="coerce").astype(float).to_numpy()
        low = pd.to_numeric(frame["low"], errors="coerce").astype(float).to_numpy()
        volume = (
            pd.to_numeric(frame["volume"], errors="coerce").astype(float).to_numpy()
        )
        returns = np.concatenate(([0.0], np.diff(close) / close[:-1]))
        normalized = close / close[0] - 1.0
        peak = np.maximum.accumulate(close)
        drawdown = close / peak - 1.0
        volatility = (
            pd.Series(returns).rolling(60, min_periods=2).std().fillna(0).to_numpy()
        )
        count = min(max(1, max_points), self.max_points)
        indices = _extrema_preserving_indices(high, low, volume, count)
        downsampled = len(indices) < len(close)
        series = [
            {
                "timestamp": frame.iloc[i].open_time.isoformat(),
                "open": float(open_[i]),
                "high": float(high[i]),
                "low": float(low[i]),
                "close": float(close[i]),
                "volume": float(volume[i]),
                "normalized_performance": float(normalized[i]),
                "return": float(returns[i]),
                "drawdown": float(drawdown[i]),
                "rolling_volatility": float(volatility[i]),
                "high_low_range": float(high[i] / low[i] - 1.0),
            }
            for i in indices
        ]
        payload = {
            "dataset_id": dataset_id,
            "range": {"start": start.isoformat(), "end": end.isoformat()},
            "profile": profile,
            "series": series,
            "statistics": {
                "observations": len(close),
                "mean_return": float(np.mean(returns)),
                "return_std": float(np.std(returns)),
                "high": float(np.max(high)),
                "low": float(np.min(low)),
                "close": float(close[-1]),
            },
            "buy_and_hold": {
                "total_return": float(close[-1] / close[0] - 1.0),
                "base_appreciation": float(close[-1] - close[0]),
            },
        }
        identity = hashlib.sha256(
            json.dumps(
                payload, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()
        return {
            "dataset": self._dataset(dataset, index),
            "range": {"start": start, "end": end, "identity": requested_range_identity},
            "artifact_id": identity,
            "report_id": hashlib.sha256(f"report:{identity}".encode()).hexdigest(),
            "profile": profile,
            "freshness": index["retrieved_at"],
            "source_interval": "1m",
            "source_rows": len(close),
            "returned_points": len(series),
            "downsampled": downsampled,
            "downsampling_method": ("time_extrema.v1" if downsampled else "none"),
            "status": "ready",
            "quality": interval_quality,
            "coverage": {"start": start, "end": end},
            "failure_reasons": [],
            "analysis": {**payload, "regime_overlays": None},
        }

    @staticmethod
    def _range_identity(
        dataset_id: str, range_item: dict[str, Any] | None
    ) -> str | None:
        if range_item is None:
            return None
        return hashlib.sha256(
            f"{dataset_id}:{range_item['start']}:{range_item['end']}".encode()
        ).hexdigest()

    @staticmethod
    def _requested_range_identity(
        dataset_id: str, start: datetime, end: datetime
    ) -> str:
        return hashlib.sha256(
            f"{dataset_id}:{start.isoformat()}:{end.isoformat()}".encode()
        ).hexdigest()

    @staticmethod
    def _local_coverage(item: dict[str, Any]) -> dict[str, Any] | None:
        ranges = _analysis_ranges(item)
        if not ranges:
            return None
        starts = [datetime.fromisoformat(value["start"]) for value in ranges]
        ends = [datetime.fromisoformat(value["end"]) for value in ranges]
        return {
            "first_date": min(starts).date(),
            "last_date": max(ends).date(),
            "intervals": ["1m"],
            "known_gap_dates": [],
            "evidence_urls": [],
        }

    @staticmethod
    def _validation(item: dict[str, Any]) -> dict[str, Any]:
        partitions = [
            partition
            for partition in item.get("partitions", [])
            if partition.get("active")
        ]
        quality = {
            key: sum(
                partition.get("quality", {}).get(key, 0) for partition in partitions
            )
            for key in ("rows", "gaps", "duplicates", "out_of_order", "invalid_records")
        }
        verified = sum(
            1
            for partition in partitions
            if partition.get("active")
            and partition.get("verification_status") == "verified"
        )
        blocked = sum(
            1
            for partition in partitions
            if partition.get("active")
            and partition.get("verification_status") != "verified"
        )
        has_failures = any(
            quality[key]
            for key in ("gaps", "duplicates", "out_of_order", "invalid_records")
        )
        if not partitions:
            status = "not_downloaded"
        elif blocked or has_failures:
            status = "partial" if verified else "blocked"
        else:
            status = "verified"
        return {
            "status": status,
            **quality,
            "verified_partitions": verified,
            "blocked_partitions": blocked,
            "total_partitions": len(partitions),
            "checks": [
                "official source checksum and manifest identity",
                "1-minute timestamp continuity",
                "OHLCV and candle-duration validity",
                "ordering and duplicate detection",
            ],
        }

    def _dataset(self, item: dict[str, Any], index: dict[str, Any]) -> dict[str, Any]:
        reasons: list[str] = []
        analysis_ranges = _analysis_ranges(item)
        pending_months = item.get("pending_partition_months", [])
        preview_symbol: dict[str, Any] = next(
            (
                candidate
                for candidate in index.get("preview", {}).get("symbols", [])
                if candidate.get("symbol") == item["symbol"]
            ),
            {},
        )
        if not analysis_ranges:
            reasons.append(f"{item['symbol']} has no downloaded historical range")
        if pending_months:
            reasons.append(
                f"{item['symbol']} is missing {len(pending_months)} local month(s): "
                f"{', '.join(pending_months)}"
            )
        for partition in item.get("partitions", []):
            if (
                partition.get("active")
                and partition.get("verification_status") != "verified"
            ):
                reasons.append(
                    f"{item['symbol']} {partition.get('month', 'unknown')} is not verified"
                )
        status = (
            "ready"
            if analysis_ranges and not reasons
            else "partial"
            if analysis_ranges
            else "blocked"
        )
        active_partitions = [
            partition
            for partition in item.get("partitions", [])
            if partition.get("active")
        ]
        quality_findings = [
            f"{partition.get('month', 'unknown')}: {finding}"
            for partition in item.get("partitions", [])
            if partition.get("active")
            for finding in (
                *partition.get("gap_findings", []),
                *partition.get("correction_findings", []),
            )
        ]
        serialized_analysis_ranges = [
            {
                **range_item,
                "identity": self._range_identity(item["dataset_id"], range_item),
            }
            for range_item in analysis_ranges
        ]
        serialized_verified_ranges = [
            {
                **range_item,
                "identity": self._range_identity(item["dataset_id"], range_item),
            }
            for range_item in item.get("verified_ranges", [])
        ]
        return {
            "symbol": item["symbol"],
            "dataset_id": item["dataset_id"],
            "quote_asset": item["quote_asset"],
            "base_asset": item.get("base_asset"),
            "interval": item["partitions"][0]["interval"]
            if item.get("partitions")
            else "1m",
            "coverage": item["coverage"],
            "local_coverage": self._local_coverage(item),
            "total_rows": item.get("total_rows", 0),
            "stored_bytes": item.get("stored_bytes", 0),
            "estimated_download_bytes": item.get(
                "estimated_download_bytes",
                preview_symbol.get("estimated_download_bytes", 0),
            ),
            "estimated_additional_storage_bytes": item.get(
                "estimated_additional_storage_bytes",
                preview_symbol.get("estimated_storage_bytes", 0),
            ),
            "partition_count": len(active_partitions),
            "partition_identities": item.get(
                "partition_identities",
                [partition["partition_id"] for partition in active_partitions],
            ),
            "partition_checksums": [
                partition["normalized_sha256"]
                for partition in active_partitions
                if partition.get("normalized_sha256")
            ],
            "pending_partition_months": pending_months,
            "analysis_ranges": serialized_analysis_ranges,
            "verified_ranges": serialized_verified_ranges,
            "quality_findings": quality_findings,
            "validation": self._validation(item),
            "readiness": status,
            "blocking_reasons": reasons,
            "archive_id": index["archive_id"],
            "freshness": index["retrieved_at"],
        }

    def _blocked(
        self,
        item: dict[str, Any],
        index: dict[str, Any],
        start: datetime,
        end: datetime,
        profile: str,
        reasons: list[str],
    ) -> dict[str, Any]:
        return {
            "dataset": self._dataset(item, index),
            "range": {
                "start": start,
                "end": end,
                "identity": self._requested_range_identity(
                    item["dataset_id"], start, end
                ),
            },
            "artifact_id": None,
            "report_id": None,
            "profile": profile,
            "freshness": index["retrieved_at"],
            "source_interval": "1m",
            "source_rows": 0,
            "returned_points": 0,
            "downsampled": False,
            "downsampling_method": "none",
            "status": "blocked",
            "quality": None,
            "coverage": None,
            "failure_reasons": list(dict.fromkeys(reasons)),
            "analysis": None,
        }
