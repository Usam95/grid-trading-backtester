"""Stable identities and performance budgets for durable Experiments jobs."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from backend.schemas import (
    ExperimentsJobIdentity,
    ExperimentsPerformanceBudget,
    ManifestedBacktestBody,
    ProductionArchiveBacktestBody,
    RunBacktestBody,
)
from gridlab.canonical._identity import content_identity


EXPERIMENTS_JOB_CODE_IDENTITY = "gridlab/ticket-41/experiments-job/v1"


@dataclass(frozen=True)
class ResolvedExperimentsExecution:
    run_kind: Literal["synthetic", "manifested", "production_archive"]
    specification: dict[str, Any]
    options: dict[str, Any]
    dataset_identity: str
    expected_candles: int
    requested_range_days: float
    manifest_path: Path | None = None
    manifest: dict[str, Any] | None = None
    snapshot: dict[str, Any] | None = None


def identity_for(resolved: ResolvedExperimentsExecution) -> ExperimentsJobIdentity:
    configuration = content_identity(
        "experiments-configuration/v1", resolved.specification
    )
    options = content_identity("experiments-options/v1", resolved.options)
    request = content_identity(
        "experiments-request/v1",
        {
            "run_kind": resolved.run_kind,
            "configuration": configuration,
            "options": options,
            "dataset": resolved.dataset_identity,
            "expected_candles": resolved.expected_candles,
            "requested_range_days": round(resolved.requested_range_days, 8),
        },
    )
    cache_key = content_identity("experiments-cache/v1", {"request": request})
    return ExperimentsJobIdentity(
        code=EXPERIMENTS_JOB_CODE_IDENTITY,
        run_kind=resolved.run_kind,
        configuration=configuration,
        options=options,
        dataset=resolved.dataset_identity,
        request=request,
        cache_key=cache_key,
    )


def performance_budget(
    resolved: ResolvedExperimentsExecution,
) -> ExperimentsPerformanceBudget:
    """Report the size of a requested Experiments replay.

    This is informational provenance only -- the requested candle count and
    calendar span of the replay. Experiments no longer enforces an upper size
    limit: verified ranges spanning the full local archive (multi-year, back to
    2020) are admissible, and durable jobs run outside the request lifecycle so
    a long replay does not block the API.
    """
    return ExperimentsPerformanceBudget(
        requested_candles=resolved.expected_candles,
        requested_range_days=resolved.requested_range_days,
    )


def synthetic_dataset_identity(
    body: RunBacktestBody, specification: dict[str, Any]
) -> str:
    return content_identity(
        "experiments-synthetic-dataset/v1",
        {"symbol": body.spec.symbol, "data": specification.get("data", {})},
    )


def manifested_dataset_identity(
    body: ManifestedBacktestBody, manifest: dict[str, Any]
) -> str:
    return content_identity(
        "experiments-manifested-dataset/v1",
        {
            "dataset_id": body.dataset_id,
            "manifest_identity": manifest["manifest_sha256"],
            "candle_sequence_sha256": manifest["normalization"][
                "candle_sequence_sha256"
            ],
            "rows": manifest["normalization"]["rows"],
        },
    )


def production_dataset_identity(
    body: ProductionArchiveBacktestBody,
    snapshot: dict[str, Any],
) -> str:
    return content_identity(
        "experiments-production-archive-dataset/v1",
        {
            "dataset_id": body.dataset_id,
            "requested_start": body.start.isoformat(),
            "requested_end": body.end.isoformat(),
            "archive_id": snapshot.get("archive_id"),
            "manifest_identity": snapshot["manifest_sha256"],
            "partition_identities": snapshot["partition_identities"],
            "candle_sequence_sha256": snapshot["candle_sequence_sha256"],
            "candle_count": snapshot["candle_count"],
        },
    )
