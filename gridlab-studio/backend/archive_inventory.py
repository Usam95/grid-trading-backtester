"""Metadata-only production archive inventory and repair planning."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from gridlab.data.binance_panel import (
    ProductionArchiveError,
    _hash_file,
    _read_verified_partition_manifest,
)


class ArchiveInventoryError(ValueError):
    """The persisted production archive metadata cannot be inventoried safely."""


MAX_METADATA_AGE = timedelta(days=30)
MAX_INDEX_BYTES = 32 * 1024 * 1024


def _identity(value: object) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def read_archive_metadata(root: Path) -> dict[str, Any]:
    """Read only index.json; never call archive loaders that inspect Parquet."""
    path = root / "index.json"
    if not path.is_file():
        raise ArchiveInventoryError("production archive metadata is unavailable")
    if path.stat().st_size > MAX_INDEX_BYTES:
        raise ArchiveInventoryError(
            "production archive index exceeds the metadata size limit"
        )
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ArchiveInventoryError("production archive index is unreadable") from exc
    if not isinstance(index, dict) or not isinstance(index.get("datasets"), list):
        raise ArchiveInventoryError("production archive index has an invalid shape")
    return index


def _ranges_duration(
    ranges: list[dict[str, Any]],
) -> tuple[str | None, str | None, int]:
    parsed: list[tuple[datetime, datetime]] = []
    for item in ranges:
        try:
            start = datetime.fromisoformat(str(item["start"]))
            end = datetime.fromisoformat(str(item["end"]))
        except (KeyError, TypeError, ValueError):
            continue
        if start.tzinfo is not None and end.tzinfo is not None and start < end:
            parsed.append((start, end))
    if not parsed:
        return None, None, 0
    parsed.sort()
    start = parsed[0][0]
    end = parsed[0][1]
    seconds = 0
    for next_start, next_end in parsed[1:]:
        if next_start <= end:
            end = max(end, next_end)
        else:
            seconds += int((end - start).total_seconds())
            start, end = next_start, next_end
    seconds += int((end - start).total_seconds())
    return (
        parsed[0][0].isoformat(),
        max(value[1] for value in parsed).isoformat(),
        seconds,
    )


def _range_records(
    ranges: list[dict[str, Any]], dataset_id: str
) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    for item in ranges:
        start, end = item.get("start"), item.get("end")
        if not isinstance(start, str) or not isinstance(end, str):
            continue
        records.append(
            {
                "start": start,
                "end": end,
                "identity": _identity(
                    {"dataset_id": dataset_id, "start": start, "end": end}
                ),
            }
        )
    return records


def _source_duration(coverage: dict[str, Any]) -> int:
    try:
        first = date.fromisoformat(str(coverage["first_date"]))
        last = date.fromisoformat(str(coverage["last_date"]))
    except (KeyError, TypeError, ValueError):
        return 0
    return max(0, (last - first).days + 1) * 86_400


def _quality_findings(dataset: dict[str, Any]) -> list[str]:
    findings: list[str] = []
    for partition in dataset.get("partitions", []):
        if not isinstance(partition, dict) or partition.get("active") is not True:
            continue
        month = str(partition.get("month", "unknown"))
        quality = partition.get("quality", {})
        if isinstance(quality, dict):
            for key in ("gaps", "duplicates", "out_of_order", "invalid_records"):
                try:
                    count = int(quality.get(key, 0))
                except (TypeError, ValueError):
                    findings.append(f"{month}: invalid {key} metadata")
                    continue
                if count:
                    findings.append(f"{month}: {count} {key.replace('_', ' ')}")
        for key in ("gap_findings", "correction_findings"):
            values = partition.get(key, [])
            if isinstance(values, list):
                findings.extend(f"{month}: {value}" for value in values)
        if partition.get("verification_status") != "verified":
            findings.append(
                f"{month}: verification status is {partition.get('verification_status', 'missing')}"
            )
    coverage = dataset.get("coverage", {})
    if isinstance(coverage, dict):
        gap_dates = coverage.get("known_gap_dates", [])
        if isinstance(gap_dates, list):
            findings.extend(
                f"source coverage: known gap {value}" for value in gap_dates
            )
    return sorted(set(findings))


def _plan_for_symbol(
    dataset: dict[str, Any],
    preview_symbol: dict[str, Any],
    symbol: str,
    disk_findings: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    pending = {str(value) for value in dataset.get("pending_partition_months", [])}
    plans = preview_symbol.get("plans", [])
    plan_by_month = {
        str(plan.get("month")): plan
        for plan in plans
        if isinstance(plan, dict) and plan.get("month") is not None
    }
    repair: list[dict[str, Any]] = []
    for month in sorted(pending):
        preview = plan_by_month.get(month, {})
        reason = str(preview.get("reason", "missing"))
        repair.append(
            {
                "symbol": symbol,
                "month": month,
                "source_kind": preview.get("source_kind"),
                "reason": reason,
                "operation": (
                    "reconcile_metadata"
                    if reason == "rebuild_invalid_partition"
                    else "acquire_official_partition"
                ),
                "coverage_start": preview.get("coverage_start"),
                "coverage_end": preview.get("coverage_end"),
                "expected_rows": preview.get("expected_rows"),
                "estimated_download_bytes": int(
                    preview.get("estimated_download_bytes", 0)
                ),
                "estimated_storage_bytes": int(
                    preview.get("estimated_storage_bytes", 0)
                ),
                "source_labels": list(preview.get("source_labels", [])),
            }
        )
    for partition in dataset.get("partitions", []):
        if not isinstance(partition, dict) or partition.get("active") is not True:
            continue
        month = str(partition.get("month", "unknown"))
        quality = partition.get("quality", {})
        has_quality_failure = isinstance(quality, dict) and any(
            int(quality.get(key, 0) or 0)
            for key in ("gaps", "duplicates", "out_of_order", "invalid_records")
        )
        has_quality_failure = has_quality_failure or bool(
            partition.get("gap_findings") or partition.get("correction_findings")
        )
        if (
            partition.get("verification_status") == "verified"
            and not has_quality_failure
        ):
            if month not in (disk_findings or {}):
                continue
        if month in pending:
            continue
        repair.append(
            {
                "symbol": symbol,
                "month": month,
                "source_kind": partition.get("source_kind"),
                "reason": (
                    "disk_verification_failed"
                    if month in (disk_findings or {})
                    else "known_source_quality_gap"
                    if has_quality_failure
                    else f"verification_{partition.get('verification_status', 'missing')}"
                ),
                "operation": (
                    "reverify_existing_partition"
                    if month in (disk_findings or {})
                    else "review_known_source_quality_gap"
                    if has_quality_failure
                    else "reconcile_metadata_and_reverify_source"
                ),
                "preserves_admitted_partition": True,
                "coverage_start": partition.get("coverage_start"),
                "coverage_end": partition.get("coverage_end"),
                "expected_rows": partition.get("row_count"),
                "estimated_download_bytes": 0,
                "estimated_storage_bytes": 0,
                "source_labels": [],
            }
        )
    coverage = dataset.get("coverage", {})
    if isinstance(coverage, dict):
        for gap_date in sorted(
            set(str(value) for value in coverage.get("known_gap_dates", []))
        ):
            try:
                parsed_gap = date.fromisoformat(gap_date)
            except ValueError:
                continue
            month = parsed_gap.strftime("%Y-%m")
            if any(row["month"] == gap_date for row in repair):
                continue
            repair.append(
                {
                    "symbol": symbol,
                    "month": month,
                    "reason": f"source_known_gap:{gap_date}",
                    "operation": "review_gap_against_official_source_metadata",
                    "coverage_start": f"{gap_date}T00:00:00+00:00",
                    "coverage_end": None,
                    "expected_rows": None,
                    "estimated_download_bytes": 0,
                    "estimated_storage_bytes": 0,
                    "source_labels": [],
                }
            )
    return sorted(repair, key=lambda item: (item["month"], item["reason"]))


def build_archive_inventory(
    index: dict[str, Any],
    *,
    observed_at: datetime | None = None,
    disk_findings_by_symbol: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build deterministic readiness and repair evidence from persisted metadata."""
    datasets = index.get("datasets")
    if not isinstance(datasets, list):
        raise ArchiveInventoryError("production archive index has an invalid shape")
    preview = index.get("preview", {})
    preview_symbols = (
        {
            str(item.get("symbol")): item
            for item in preview.get("symbols", [])
            if isinstance(item, dict)
        }
        if isinstance(preview, dict)
        else {}
    )
    source_metadata = [
        item for item in index.get("sources", []) if isinstance(item, dict)
    ]
    source_identities = sorted(
        str(item.get("identity") or _identity(item)) for item in source_metadata
    )
    source_identity_records: dict[str, str] = {}
    conflicting_sources = False
    for source in source_metadata:
        identity = str(source.get("identity") or _identity(source))
        record_identity = _identity(source)
        previous = source_identity_records.setdefault(identity, record_identity)
        conflicting_sources = conflicting_sources or previous != record_identity
    evaluation_time = observed_at or datetime.now(timezone.utc)
    try:
        retrieved_at = datetime.fromisoformat(str(index.get("retrieved_at", "")))
        if retrieved_at.tzinfo is None:
            raise ValueError("retrieved_at must include a timezone")
        metadata_age = evaluation_time - retrieved_at
        stale_metadata = metadata_age > MAX_METADATA_AGE or metadata_age < timedelta(0)
    except ValueError:
        stale_metadata = True
    conflicting_sources = conflicting_sources or any(
        _source_is_after_snapshot(source, index.get("retrieved_at"))
        for source in source_metadata
    )
    metadata_state = (
        "conflicting"
        if conflicting_sources
        else "stale"
        if stale_metadata
        else "current"
    )
    metadata_findings = (
        ["source records reuse an identity with conflicting content"]
        if conflicting_sources
        else ["archive index is older than the 30-day metadata freshness window"]
        if stale_metadata
        else []
    )
    metadata_identity = _identity(index)
    rows: list[dict[str, Any]] = []
    seen_symbols: set[str] = set()
    for dataset in sorted(
        (item for item in datasets if isinstance(item, dict)),
        key=lambda item: str(item.get("symbol", "")),
    ):
        symbol = str(dataset.get("symbol", "unknown"))
        if symbol in seen_symbols:
            raise ArchiveInventoryError(f"duplicate archive dataset symbol: {symbol}")
        seen_symbols.add(symbol)
        preview_symbol = preview_symbols.get(symbol, {})
        analysis_ranges = (
            dataset.get("analysis_ranges") or dataset.get("verified_ranges") or []
        )
        verified_ranges = dataset.get("verified_ranges", [])
        if not isinstance(analysis_ranges, list):
            analysis_ranges = []
        if not isinstance(verified_ranges, list):
            verified_ranges = []
        local_start, local_end, local_seconds = _ranges_duration(analysis_ranges)
        verified_start, verified_end, verified_seconds = _ranges_duration(
            verified_ranges
        )
        disk_findings = (disk_findings_by_symbol or {}).get(symbol, {})
        quality = _quality_findings(dataset)
        quality.extend(
            f"{month}: on-disk verification failed: {reason}"
            for month, reason in sorted(disk_findings.items())
        )
        quality = sorted(set(quality))
        pending_months = sorted(
            str(value) for value in dataset.get("pending_partition_months", [])
        )
        blockers: list[str] = []
        if not verified_ranges:
            blockers.append("no continuous verified range is available")
        if quality:
            blockers.extend(quality)
        dataset_id = str(dataset.get("dataset_id", ""))
        bad_identity = not dataset_id or any(
            partition.get("dataset_id", dataset_id) != dataset_id
            for partition in dataset.get("partitions", [])
            if isinstance(partition, dict)
        )
        preview_dataset_id = preview_symbol.get("dataset_id")
        if preview_dataset_id and preview_dataset_id != dataset_id:
            bad_identity = True
        if bad_identity:
            blockers.append("dataset or partition identity metadata is inconsistent")
        if conflicting_sources:
            blockers.append("archive source metadata conflicts within the snapshot")
        if stale_metadata:
            blockers.append(
                "archive metadata is stale or has an invalid observation time"
            )
        source_start, source_end = _coverage_bounds(dataset.get("coverage", {}))
        complete_verified_range = len(
            verified_ranges
        ) == 1 and _range_covers_available_span(
            verified_ranges[0], source_start=source_start, source_end=source_end
        )
        if verified_ranges and not complete_verified_range:
            blockers.append(
                "verified coverage is partial or split into disjoint ranges"
            )
        strict_readiness = (
            "blocked"
            if bad_identity or quality or stale_metadata or conflicting_sources
            else "ready"
            if complete_verified_range
            else "partial"
            if verified_ranges
            else "pending"
            if pending_months
            else "unavailable"
        )
        partition_ids = sorted(
            str(value) for value in dataset.get("partition_identities", [])
        )
        partition_checksums = sorted(
            str(partition.get("normalized_sha256"))
            for partition in dataset.get("partitions", [])
            if isinstance(partition, dict)
            and partition.get("active") is True
            and partition.get("normalized_sha256")
        )
        manifest_identities = sorted(
            str(partition.get("manifest_identity"))
            for partition in dataset.get("partitions", [])
            if isinstance(partition, dict)
            and partition.get("active") is True
            and partition.get("manifest_identity")
        )
        partition_sources = sorted(
            {
                _identity(source)
                for partition in dataset.get("partitions", [])
                if isinstance(partition, dict)
                for source in partition.get("source_evidence", [])
                if isinstance(source, dict)
            }
        )
        rows.append(
            {
                "symbol": symbol,
                "quote_asset": dataset.get("quote_asset"),
                "interval": index.get("interval", "1m"),
                "source_coverage": dataset.get("coverage", {}),
                "source_duration_seconds": _source_duration(
                    dataset.get("coverage", {})
                ),
                "local_coverage": {"start": local_start, "end": local_end},
                "local_duration_seconds": local_seconds,
                "local_ranges": _range_records(analysis_ranges, dataset_id),
                "verified_coverage": {"start": verified_start, "end": verified_end},
                "verified_duration_seconds": verified_seconds,
                "verified_ranges": _range_records(verified_ranges, dataset_id),
                "actual_admitted_bytes": int(dataset.get("stored_bytes") or 0),
                "estimated_pending_download_bytes": int(
                    dataset.get("estimated_download_bytes")
                    or preview_symbol.get("estimated_download_bytes")
                    or 0
                ),
                "estimated_pending_storage_bytes": int(
                    dataset.get("estimated_additional_storage_bytes")
                    or preview_symbol.get("estimated_storage_bytes")
                    or 0
                ),
                "pending_partitions": pending_months,
                "quality_findings": quality,
                "analysis_readiness": "ready" if analysis_ranges else "unavailable",
                "strict_replay_readiness": strict_readiness,
                "strict_replay_blockers": sorted(set(blockers)),
                "metadata_state": metadata_state,
                "dataset_identity": dataset_id,
                "partition_identities": partition_ids,
                "partition_checksums": partition_checksums,
                "manifest_identities": manifest_identities,
                "source_identities": source_identities,
                "partition_source_identities": partition_sources,
                "preview_identity": preview.get("preview_id")
                if isinstance(preview, dict)
                else None,
                "repair_plan": _plan_for_symbol(
                    dataset, preview_symbol, symbol, disk_findings
                ),
            }
        )
    payload: dict[str, Any] = {
        "archive_id": index.get("archive_id"),
        "metadata_identity": metadata_identity,
        "retrieved_at": index.get("retrieved_at"),
        "observed_at": evaluation_time.isoformat(),
        "metadata_state": metadata_state,
        "metadata_findings": metadata_findings,
        "inventory_identity": "",
        "datasets": rows,
    }
    payload["inventory_identity"] = _identity(
        {
            key: value
            for key, value in payload.items()
            if key != "observed_at" and key != "inventory_identity"
        }
    )
    return payload


def production_archive_inventory(
    root: Path,
    *,
    symbol: str | None = None,
    start: datetime | None = None,
    end_exclusive: datetime | None = None,
) -> dict[str, Any]:
    """Inventory metadata and verify disk manifests in the declared scope.

    Default calls retain archive-wide verification. Scoped callers receive only
    the selected symbol, with explicit integrity bounds in the content identity.
    Market values are never parsed by this boundary.
    """
    if (start is None) != (end_exclusive is None):
        raise ArchiveInventoryError("integrity interval requires both boundaries")
    if start is not None and end_exclusive is not None:
        if (
            not symbol
            or start.tzinfo is None
            or end_exclusive.tzinfo is None
            or end_exclusive <= start
        ):
            raise ArchiveInventoryError(
                "integrity interval requires a symbol and valid aware boundaries"
            )
    requested_symbol = symbol
    index = read_archive_metadata(root)
    if requested_symbol is not None:
        index = {
            **index,
            "datasets": [
                row
                for row in index["datasets"]
                if isinstance(row, dict) and row.get("symbol") == requested_symbol
            ],
        }
    disk_findings: dict[str, dict[str, str]] = {}
    for dataset in index["datasets"]:
        if not isinstance(dataset, dict):
            continue
        symbol = str(dataset.get("symbol", "unknown"))
        for partition in dataset.get("partitions", []):
            if not isinstance(partition, dict) or partition.get("active") is not True:
                continue
            month = str(partition.get("month", "unknown"))
            if start is not None and end_exclusive is not None:
                try:
                    first = datetime.strptime(month, "%Y-%m").replace(
                        tzinfo=timezone.utc
                    )
                    following = datetime(
                        first.year + (first.month == 12),
                        first.month % 12 + 1,
                        1,
                        tzinfo=timezone.utc,
                    )
                except ValueError:
                    pass  # malformed scope metadata is checked, never skipped
                else:
                    if following <= start or first >= end_exclusive:
                        continue
            path_value = partition.get("path")
            manifest_path_value = partition.get("manifest_path")
            try:
                if not isinstance(path_value, str) or not isinstance(
                    manifest_path_value, str
                ):
                    raise ProductionArchiveError(
                        "partition evidence paths are malformed"
                    )
                if any(
                    not (root / value).resolve().is_relative_to(root.resolve())
                    for value in (path_value, manifest_path_value)
                ):
                    raise ProductionArchiveError(
                        "partition evidence path escapes archive root"
                    )
                _read_verified_partition_manifest(
                    root,
                    partition,
                    expected_dataset_id=str(dataset.get("dataset_id", "")),
                    expected_symbol=symbol,
                )
            except (
                OSError,
                ValueError,
                ProductionArchiveError,
                json.JSONDecodeError,
            ) as exc:
                evidence_hashes: list[str] = []
                for value in (path_value, manifest_path_value):
                    if isinstance(value, str):
                        evidence_path = root / value
                        if (
                            evidence_path.is_file()
                            and evidence_path.resolve().is_relative_to(root.resolve())
                        ):
                            evidence_hashes.append(
                                f"{value}={_hash_file(evidence_path)}"
                            )
                suffix = (
                    f"; current file hashes: {', '.join(evidence_hashes)}"
                    if evidence_hashes
                    else ""
                )
                disk_findings.setdefault(symbol, {})[month] = f"{exc}{suffix}"
    payload = build_archive_inventory(index, disk_findings_by_symbol=disk_findings)
    if requested_symbol is not None:
        payload["integrity_scope"] = {
            "symbol": requested_symbol,
            "start": start.isoformat() if start else None,
            "end_exclusive": end_exclusive.isoformat() if end_exclusive else None,
        }
        payload["inventory_identity"] = _identity(
            {
                key: value
                for key, value in payload.items()
                if key not in {"observed_at", "inventory_identity"}
            }
        )
    return payload


def _source_is_after_snapshot(source: dict[str, Any], retrieved_at: object) -> bool:
    observed = source.get("observed_at")
    if observed is None:
        return False
    try:
        source_time = datetime.fromisoformat(str(observed))
        snapshot_time = datetime.fromisoformat(str(retrieved_at))
    except ValueError:
        return True
    return (
        source_time.tzinfo is None
        or snapshot_time.tzinfo is None
        or source_time > snapshot_time + timedelta(minutes=15)
    )


def _coverage_bounds(coverage: object) -> tuple[str | None, str | None]:
    if not isinstance(coverage, dict):
        return None, None
    try:
        first = date.fromisoformat(str(coverage["first_date"]))
        last = date.fromisoformat(str(coverage["last_date"])) + timedelta(days=1)
    except (KeyError, TypeError, ValueError):
        return None, None
    return (
        f"{first.isoformat()}T00:00:00+00:00",
        f"{last.isoformat()}T00:00:00+00:00",
    )


def _range_covers_available_span(
    range_item: object, *, source_start: str | None, source_end: str | None
) -> bool:
    """Allow an intraday first observation on a date-only listing boundary.

    Catalog coverage records calendar dates, while verified partition ranges
    begin at the first admitted candle. A market first observed partway through
    its first date must not be classified as incomplete solely for lacking
    candles before its first observation. The verified range must still end at
    the exclusive end of source coverage and start within that first UTC day.
    """
    if source_start is None or source_end is None or not isinstance(range_item, dict):
        return False
    try:
        first_date_start = datetime.fromisoformat(source_start)
        available_end = datetime.fromisoformat(source_end)
        range_start = datetime.fromisoformat(str(range_item["start"]))
        range_end = datetime.fromisoformat(str(range_item["end"]))
    except (KeyError, TypeError, ValueError):
        return False
    if any(
        value.tzinfo is None
        for value in (first_date_start, available_end, range_start, range_end)
    ):
        return False
    return (
        first_date_start <= range_start < first_date_start + timedelta(days=1)
        and range_end == available_end
    )
