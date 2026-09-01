"""Immutable, lazily readable search-trial result artifacts.

This module deliberately contains no SQLite code.  It defines the stable
identity, compact summary, and deterministic compressed partitions shared by
the durable store and the Results projections.  Legacy jobs continue to use
their embedded ``trial.result`` through the compatibility adapter in
``studio_runs``.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from gridlab.canonical._identity import content_identity


RESULT_ARTIFACT_SCHEMA = "research-trial-artifact/v1"
# Ticket 74 deliberately keeps an explicit, read-only escape hatch for a
# database that has not completed its expand-migrate-contract pass.  The
# store owns the adapter implementation; this stable name is shared with
# migration reports and operational evidence.
LEGACY_RESULT_COMPATIBILITY_POLICY = "read-only-preserved-source-v1"
ARTIFACT_SECTIONS = (
    "overview",
    "grid_and_trades",
    "performance",
    "regimes_and_adaptation",
    "robustness",
    "evidence_and_audit",
    "compare",
)


class ResultArtifactIntegrityError(ValueError):
    """An artifact is missing, corrupt, or bound to a different result."""


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"cannot persist {type(value).__name__} as exact JSON")


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        default=_json_default,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def compressed_json(value: Any) -> bytes:
    # A fixed mtime makes the bytes, digest, and integrity manifest stable
    # across processes and restarts.
    return gzip.compress(canonical_json(value), mtime=0)


def decompress_json(payload: bytes) -> Any:
    return json.loads(gzip.decompress(payload).decode("utf-8"))


def result_identity(
    *,
    project_id: str,
    job_id: str,
    family_identity: str,
    candidate_ordinal: int,
    configuration_identity: str,
    engine_configuration_identity: str | None,
    result: Any | None,
) -> str:
    digest = content_identity(
        "research-selected-result/v1",
        {
            "project_id": project_id,
            "job_id": job_id,
            "family_identity": family_identity,
            "candidate_ordinal": candidate_ordinal,
            "configuration_identity": configuration_identity,
            "engine_configuration_identity": engine_configuration_identity,
            "result_schema": (
                result.get("schema_version")
                if isinstance(result, dict)
                else None
            ),
            "result": result,
        },
    )
    return f"research-result:{digest}"


def trial_result_id(job: Any, trial: Any, result: Any | None = None) -> str:
    """Preserve the Ticket 57 result identity for embedded and new rows."""
    existing = getattr(trial, "result_id", None)
    computed = result_identity(
        project_id=job.project_id,
        job_id=job.id,
        family_identity=job.identity.family,
        candidate_ordinal=trial.ordinal,
        configuration_identity=trial.configuration_identity,
        engine_configuration_identity=trial.engine_configuration_identity,
        result=result,
    )
    if existing:
        if result is not None and str(existing) != computed:
            raise ResultArtifactIntegrityError(
                f"trial result identity does not match its result: {job.id}:{trial.ordinal}"
            )
        return str(existing)
    return computed


def artifact_identity(
    result_id: str, result_digest: str, result_byte_length: int
) -> str:
    """Bind the artifact address to the exact result digest and byte length."""
    digest = hashlib.sha256(
        f"{result_id}:{result_digest}:{result_byte_length}".encode("utf-8")
    ).hexdigest()
    return f"research-artifact:{digest}"


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _compact_mapping(value: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    source = _mapping(value)
    return {key: source[key] for key in keys if key in source}


def compact_result_summary(result: dict[str, Any]) -> dict[str, Any]:
    """Return only the small facts needed for lifecycle/catalogue reads."""
    engine = _mapping(result.get("engine"))
    paired = _mapping(result.get("paired_cycles"))
    dataset = _mapping(result.get("dataset"))
    selection = _mapping(dataset.get("selection"))
    selected_dataset = _mapping(selection.get("dataset")) or selection
    snapshot = _mapping(dataset.get("snapshot"))
    return {
        "schema_version": result.get("schema_version"),
        "engine": _compact_mapping(
            engine,
            ("symbol", "bars", "initial_cash", "final_equity", "fees_paid"),
        )
        | {"metrics": _mapping(engine.get("metrics"))},
        "provenance": _compact_mapping(
            result.get("provenance"),
            ("computed", "source", "schema_identity", "required_sections", "unverified_sections", "limitations"),
        ),
        "submitted_configuration": _compact_mapping(
            result.get("submitted_configuration"),
            ("submitted_identity", "effective_identity", "summary"),
        ),
        "dataset": {
            **_compact_mapping(
                dataset,
                ("dataset_identity", "range_identity", "symbol", "quote_asset", "base_asset"),
            ),
            "selection": _compact_mapping(
                selected_dataset,
                ("dataset_id", "symbol", "quote_asset", "base_asset", "range_identity"),
            ),
            "snapshot": _compact_mapping(
                snapshot,
                (
                    "dataset_identity",
                    "range_identity",
                    "symbol",
                    "quote_asset",
                    "base_asset",
                ),
            ),
        },
        "paired_cycles": _compact_mapping(
            paired,
            ("status", "available", "completed_cycle_count", "unavailable_reason"),
        ),
        "terminal_disposal": _compact_mapping(
            result.get("terminal_disposal"),
            (
                "terminal_disposal_status",
                "final_base_holdings",
                "final_base_holdings_status",
                "terminal_disposal_wave_id",
                "disposed_base_quantity",
                "disposal_quote_proceeds",
            ),
        ),
        "warnings": list(result.get("warnings", []))
        if isinstance(result.get("warnings"), list)
        else [],
        "available_sections": list(ARTIFACT_SECTIONS),
        "has_regime_evidence": bool(
            result.get("epochs")
            or result.get("transition_evidence")
            or result.get("posture_evidence")
            or engine.get("indicator_snapshots")
        ),
    }


def partition_payloads(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Split one result into bounded, independently verifiable sections."""
    engine = _mapping(result.get("engine"))
    overview = compact_result_summary(result)
    return {
        "overview": overview,
        "grid_and_trades": {
            "engine": _compact_mapping(engine, ("symbol", "rejections", "trades")),
            "paired_cycles": result.get("paired_cycles", {}),
        },
        "performance": {
            "engine": _compact_mapping(
                engine,
                (
                    "symbol",
                    "bars",
                    "start",
                    "end",
                    "initial_cash",
                    "final_equity",
                    "fees_paid",
                    "metrics",
                    "benchmarks",
                    "equity_curve",
                    "price_curve",
                ),
            )
        },
        "regimes_and_adaptation": {
            "indicator_snapshots": engine.get("indicator_snapshots", []),
            "epochs": result.get("epochs", []),
            "transition_evidence": result.get("transition_evidence", []),
            "posture_evidence": result.get("posture_evidence"),
        },
        "robustness": _mapping(result.get("robustness")),
        "evidence_and_audit": {
            "schema_version": result.get("schema_version"),
            "provenance": result.get("provenance", {}),
            "submitted_configuration": result.get("submitted_configuration", {}),
            "dataset": result.get("dataset", {}),
            "engine_identity": engine.get("effective_identity"),
            "warnings": result.get("warnings", []),
        },
        "compare": {
            "status": "backend_projection",
            "message": "Benchmark comparison is computed by the backend result projection.",
        },
    }


def build_artifact_record(job: Any, trial: Any, result: dict[str, Any]) -> dict[str, Any]:
    """Build immutable metadata and compressed section bytes for one trial."""
    result_bytes = canonical_json(result)
    result_digest = hashlib.sha256(result_bytes).hexdigest()
    result_id = trial_result_id(job, trial, result)
    partitions = partition_payloads(result)
    section_records: dict[str, dict[str, Any]] = {}
    section_bytes: dict[str, bytes] = {}
    for section, payload in partitions.items():
        data = compressed_json(payload)
        section_bytes[section] = data
        section_records[section] = {
            "digest": hashlib.sha256(data).hexdigest(),
            "byte_length": len(data),
        }
    manifest = canonical_json(section_records)
    manifest_digest = hashlib.sha256(manifest).hexdigest()
    artifact_byte_length = sum(len(data) for data in section_bytes.values())
    artifact_id = artifact_identity(result_id, result_digest, len(result_bytes))
    return {
        "artifact_id": artifact_id,
        "result_id": result_id,
        "schema_version": RESULT_ARTIFACT_SCHEMA,
        "result_schema_identity": result.get("schema_version"),
        "result_digest": result_digest,
        "result_byte_length": len(result_bytes),
        "artifact_byte_length": artifact_byte_length,
        "manifest_digest": manifest_digest,
        "manifest_byte_length": len(manifest),
        "sections": section_records,
        "section_bytes": section_bytes,
        "summary": compact_result_summary(result),
    }


def artifact_trial_fields(record: dict[str, Any]) -> dict[str, Any]:
    """Return the result-free compact fields written into the trial ledger."""
    return {
        "result": None,
        "result_id": record["result_id"],
        "artifact_id": record["artifact_id"],
        "artifact_digest": record["manifest_digest"],
        "artifact_byte_length": record["artifact_byte_length"],
        "artifact_sections": list(record["sections"]),
        "result_summary": record["summary"],
    }
