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
# A legacy embedded result can predate the typed evidence envelope entirely.
# Migration may add this marker to the new immutable projection, but the exact
# source JSON remains preserved in the legacy payload table and the marker
# never grants candidate or capacity eligibility.
LEGACY_RESULT_SCHEMA_IDENTITY = "legacy-research-result/unqualified/v1"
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
                result.get("schema_version") if isinstance(result, dict) else None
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
    summary = {
        "schema_version": result.get("schema_version"),
        "engine": _compact_mapping(
            engine,
            ("symbol", "bars", "initial_cash", "final_equity", "fees_paid"),
        )
        | {"metrics": _mapping(engine.get("metrics"))},
        "provenance": _compact_mapping(
            result.get("provenance"),
            (
                "computed",
                "source",
                "schema_identity",
                "required_sections",
                "unverified_sections",
                "limitations",
                "build_identity",
                "source_revision",
                "source_status",
                "source_tree_identity",
                "dependency_lock_identity",
                "evidence_schema_identity",
                "execution_identity",
                "portable_reuse",
            ),
        ),
        "hard_gates": _compact_mapping(
            result.get("hard_gates", result.get("gates")),
            (
                "all_passed",
                "provenance_computed",
                "unverified_sections_empty",
                "required_evidence_sections_present",
            ),
        ),
        "submitted_configuration": _compact_mapping(
            result.get("submitted_configuration"),
            ("submitted_identity", "effective_identity", "summary"),
        ),
        "dataset": {
            **_compact_mapping(
                dataset,
                (
                    "dataset_identity",
                    "range_identity",
                    "symbol",
                    "quote_asset",
                    "base_asset",
                ),
            ),
            "selection": _compact_mapping(
                selected_dataset,
                ("dataset_id", "symbol", "quote_asset", "base_asset", "range_identity"),
            )
            | _compact_mapping(selection, ("dataset_identity", "range_identity")),
            "snapshot": _compact_mapping(
                snapshot,
                (
                    "dataset_id",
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
        "staged_search": _compact_mapping(
            result.get("staged_search"),
            (
                "stage",
                "evidence_level",
                "evidence_stage_identity",
                "replayed_from_ordinal",
            ),
        ),
        "available_sections": list(ARTIFACT_SECTIONS),
        "has_regime_evidence": bool(
            result.get("epochs")
            or result.get("transition_evidence")
            or result.get("posture_evidence")
            or result.get("regime_evidence")
            or (
                isinstance(engine.get("indicator_snapshots"), list)
                and engine.get("indicator_snapshots")
            )
            or (
                isinstance(engine.get("indicator_snapshots"), dict)
                and _mapping(engine.get("indicator_snapshots")).get("source_count", 0)
            )
        ),
    }
    if result.get("regime_evidence") is not None:
        summary["regime_evidence"] = _compact_mapping(
            result.get("regime_evidence"),
            (
                "schema_version",
                "evidence_id",
                "detail_evidence_id",
                "source_bar_count",
                "source_indicator_count",
                "source_record_count",
                "retained_event_count",
                "indicator_evidence_id",
            ),
        )
    return summary


def partition_payloads(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Split one result into bounded, independently verifiable sections."""
    engine = _mapping(result.get("engine"))
    overview = compact_result_summary(result)
    audit = {
        "schema_version": result.get("schema_version"),
        "provenance": result.get("provenance", {}),
        "hard_gates": result.get("hard_gates", result.get("gates", {})),
        "submitted_configuration": result.get("submitted_configuration", {}),
        "dataset": result.get("dataset", {}),
        "engine_identity": engine.get("effective_identity"),
        "warnings": result.get("warnings", []),
        "staged_search": result.get("staged_search", {}),
        "build_provenance": result.get("build_provenance", {}),
    }
    if result.get("regime_evidence") is not None:
        audit["regime_evidence"] = result.get("regime_evidence")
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
            "regime_evidence": result.get("regime_evidence"),
        },
        "robustness": _mapping(result.get("robustness")),
        "evidence_and_audit": audit,
        "compare": {
            "status": "backend_projection",
            "message": "Benchmark comparison is computed by the backend result projection.",
        },
    }


def build_artifact_record(
    job: Any, trial: Any, result: dict[str, Any], *, verify: bool = True
) -> dict[str, Any]:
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
    build_provenance = getattr(job.identity, "build_provenance", None)
    if build_provenance is not None and hasattr(build_provenance, "model_dump"):
        build_provenance = build_provenance.model_dump(mode="json")
    record = {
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
        "project_id": job.project_id,
        "source_job_id": job.id,
        "source_trial_ordinal": trial.ordinal,
        "configuration_identity": trial.configuration_identity,
        "engine_configuration_identity": trial.engine_configuration_identity,
        "dataset_identity": job.identity.dataset,
        "range_identity": job.identity.range,
        "benchmark_identity": job.identity.benchmark,
        "engine_identity": job.identity.engine_identity,
        "build_identity": job.identity.build_identity,
        "build_provenance": build_provenance,
        "execution_identity": _mapping(result.get("provenance")).get(
            "execution_identity"
        ),
        "stage": getattr(trial, "stage", None),
        "evidence_level": getattr(trial, "evidence_level", None),
        "evidence_stage_identity": getattr(trial, "evidence_stage_identity", None),
        "finalist_source_ordinal": getattr(trial, "finalist_source_ordinal", None),
    }
    if verify:
        verify_artifact_record(record, result=result)
    return record


def verify_artifact_record(
    record: dict[str, Any],
    *,
    expected_job: Any | None = None,
    expected_trial: Any | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    """Verify the complete artifact envelope before publication or reuse.

    The artifact is intentionally partitioned, but partitioning must not turn
    the summary or manifest into a second, independently mutable source of
    truth.  Every section is decoded and cross-checked here, even when a
    caller asks for only one lazy section.
    """

    def fail(message: str) -> None:
        raise ResultArtifactIntegrityError(message)

    sections = record.get("sections")
    section_bytes = record.get("section_bytes")
    if not isinstance(sections, dict) or set(sections) != set(ARTIFACT_SECTIONS):
        fail(f"research artifact sections are incomplete: {record.get('artifact_id')}")
    if not isinstance(section_bytes, dict) or set(section_bytes) != set(
        ARTIFACT_SECTIONS
    ):
        missing = set(ARTIFACT_SECTIONS) - set(section_bytes or {})
        if missing:
            fail(
                f"research artifact section is missing: {record.get('artifact_id')}:{sorted(missing)[0]}"
            )
        fail(
            f"research artifact section payloads are incomplete: {record.get('artifact_id')}"
        )

    decoded: dict[str, dict[str, Any]] = {}
    for section in ARTIFACT_SECTIONS:
        descriptor = sections.get(section)
        payload = section_bytes.get(section)
        if (
            not isinstance(descriptor, dict)
            or set(descriptor) != {"digest", "byte_length"}
            or not isinstance(descriptor.get("digest"), str)
            or type(descriptor.get("byte_length")) is not int
            or descriptor["byte_length"] < 0
            or not isinstance(payload, bytes)
        ):
            fail(
                f"research artifact section descriptor is invalid: {record.get('artifact_id')}:{section}"
            )
        if (
            len(payload) != descriptor["byte_length"]
            or hashlib.sha256(payload).hexdigest() != descriptor["digest"]
        ):
            fail(
                f"research artifact section failed integrity check: {record.get('artifact_id')}:{section}"
            )
        try:
            decoded_payload = decompress_json(payload)
        except (OSError, EOFError, ValueError, json.JSONDecodeError) as exc:
            fail(
                f"research artifact section cannot be decoded: {record.get('artifact_id')}:{section}"
            )
            raise AssertionError from exc
        if not isinstance(decoded_payload, dict):
            fail(
                f"research artifact section is not an object: {record.get('artifact_id')}:{section}"
            )
        decoded[section] = decoded_payload

    summary = record.get("summary")
    if (
        not isinstance(summary, dict)
        or decoded["overview"] != summary
        or summary.get("schema_version") != record.get("result_schema_identity")
        or summary.get("available_sections") != list(ARTIFACT_SECTIONS)
    ):
        fail(
            f"research artifact summary disagrees with overview: {record.get('artifact_id')}"
        )
    audit = decoded["evidence_and_audit"]
    if (
        not isinstance(audit.get("provenance"), dict)
        or not isinstance(audit.get("submitted_configuration"), dict)
        or not isinstance(audit.get("dataset"), dict)
        or audit.get("schema_version") != summary.get("schema_version")
        or _compact_mapping(
            audit.get("provenance"),
            (
                "computed",
                "source",
                "schema_identity",
                "required_sections",
                "unverified_sections",
                "limitations",
                "build_identity",
                "source_revision",
                "source_status",
                "source_tree_identity",
                "dependency_lock_identity",
                "evidence_schema_identity",
                "execution_identity",
                "portable_reuse",
            ),
        )
        != summary.get("provenance")
        or _compact_mapping(
            audit.get("hard_gates"),
            (
                "all_passed",
                "provenance_computed",
                "unverified_sections_empty",
                "required_evidence_sections_present",
            ),
        )
        != summary.get("hard_gates")
        or _compact_mapping(
            audit.get("submitted_configuration"),
            ("submitted_identity", "effective_identity", "summary"),
        )
        != summary.get("submitted_configuration")
        or compact_result_summary({"dataset": audit.get("dataset", {})}).get("dataset")
        != summary.get("dataset")
        or (
            ("regime_evidence" in summary or "regime_evidence" in audit)
            and _compact_mapping(
                audit.get("regime_evidence"),
                (
                    "schema_version",
                    "evidence_id",
                    "detail_evidence_id",
                    "source_bar_count",
                    "source_indicator_count",
                    "source_record_count",
                    "retained_event_count",
                    "indicator_evidence_id",
                ),
            )
            != summary.get("regime_evidence")
        )
        or audit.get("warnings", []) != summary.get("warnings")
        or _compact_mapping(
            audit.get("staged_search"),
            (
                "stage",
                "evidence_level",
                "evidence_stage_identity",
                "replayed_from_ordinal",
            ),
        )
        != summary.get("staged_search")
    ):
        fail(
            f"research artifact evidence section disagrees with summary: {record.get('artifact_id')}"
        )
    manifest = canonical_json(sections)
    if (
        record.get("schema_version") != RESULT_ARTIFACT_SCHEMA
        or not isinstance(record.get("artifact_id"), str)
        or not isinstance(record.get("result_id"), str)
        or not isinstance(record.get("result_digest"), str)
        or len(record["result_digest"]) != 64
        or not isinstance(record.get("manifest_digest"), str)
        or len(record["manifest_digest"]) != 64
        or not isinstance(record.get("result_schema_identity"), str)
        or type(record.get("result_byte_length")) is not int
        or record["result_byte_length"] < 0
        or type(record.get("artifact_byte_length")) is not int
        or record["artifact_byte_length"] < 0
        or type(record.get("manifest_byte_length")) is not int
        or record["manifest_byte_length"] < 0
        or hashlib.sha256(manifest).hexdigest() != record.get("manifest_digest")
        or len(manifest) != record.get("manifest_byte_length")
        or sum(len(payload) for payload in section_bytes.values())
        != record.get("artifact_byte_length")
        or artifact_identity(
            str(record.get("result_id")),
            str(record.get("result_digest")),
            int(record.get("result_byte_length", -1)),
        )
        != record.get("artifact_id")
    ):
        fail(
            f"research artifact manifest failed integrity check: {record.get('artifact_id')}"
        )

    if result is not None:
        expected_bytes = canonical_json(result)
        expected_digest = hashlib.sha256(expected_bytes).hexdigest()
        if (
            record.get("result_schema_identity") != result.get("schema_version")
            or record.get("result_digest") != expected_digest
            or record.get("result_byte_length") != len(expected_bytes)
            or summary != compact_result_summary(result)
        ):
            fail(
                f"research artifact result envelope disagrees with result: {record.get('artifact_id')}"
            )
        if expected_job is not None and expected_trial is not None:
            try:
                expected_result_id = trial_result_id(
                    expected_job, expected_trial, result
                )
            except ResultArtifactIntegrityError:
                raise
            if record.get("result_id") != expected_result_id:
                fail(
                    f"research artifact result identity disagrees with result: {record.get('artifact_id')}"
                )

    if expected_job is not None and expected_trial is not None:
        expected_identities = {
            "project_id": expected_job.project_id,
            "configuration_identity": expected_trial.configuration_identity,
            "dataset_identity": expected_job.identity.dataset,
            "range_identity": expected_job.identity.range,
            "benchmark_identity": expected_job.identity.benchmark,
            "engine_identity": expected_job.identity.engine_identity,
            "build_identity": expected_job.identity.build_identity,
        }
        for key, value in expected_identities.items():
            if record.get(key) != value:
                fail(
                    f"research artifact {key} identity disagrees: {record.get('artifact_id')}"
                )
        expected_build_provenance = getattr(
            expected_job.identity, "build_provenance", None
        )
        if expected_build_provenance is not None:
            expected_build_payload = (
                expected_build_provenance.model_dump(mode="json")
                if hasattr(expected_build_provenance, "model_dump")
                else dict(expected_build_provenance)
            )
            if record.get("build_provenance") != expected_build_payload:
                fail(
                    f"research artifact build provenance disagrees: {record.get('artifact_id')}"
                )
            provenance = summary.get("provenance")
            if not isinstance(provenance, dict):
                fail(
                    f"research artifact provenance is missing: {record.get('artifact_id')}"
                )
            for key in (
                "build_identity",
                "source_revision",
                "source_status",
                "source_tree_identity",
                "dependency_lock_identity",
                "evidence_schema_identity",
                "execution_identity",
            ):
                if provenance.get(key) != expected_build_payload.get(key):
                    fail(
                        f"research artifact {key} provenance disagrees: {record.get('artifact_id')}"
                    )
            expected_execution = getattr(
                expected_trial, "execution_identity", None
            ) or getattr(expected_trial, "planned_execution_identity", None)
            if (
                expected_execution is not None
                and record.get("execution_identity") != expected_execution
            ):
                fail(
                    f"research artifact execution identity disagrees: {record.get('artifact_id')}"
                )
        submitted = summary.get("submitted_configuration")
        if (
            isinstance(submitted, dict)
            and submitted.get("effective_identity") is not None
        ):
            if submitted.get("effective_identity") != record.get(
                "engine_configuration_identity"
            ):
                fail(
                    f"research artifact submitted configuration identity disagrees: {record.get('artifact_id')}"
                )
        dataset = summary.get("dataset")
        if isinstance(dataset, dict):
            if dataset.get("dataset_identity") not in {
                None,
                record.get("dataset_identity"),
            }:
                fail(
                    f"research artifact dataset identity disagrees: {record.get('artifact_id')}"
                )
            if dataset.get("range_identity") not in {
                None,
                record.get("range_identity"),
            }:
                fail(
                    f"research artifact range identity disagrees: {record.get('artifact_id')}"
                )
            selection_summary = dataset.get("selection")
            if isinstance(selection_summary, dict):
                if selection_summary.get("dataset_identity") not in {
                    None,
                    record.get("dataset_identity"),
                }:
                    fail(
                        f"research artifact selected dataset identity disagrees: {record.get('artifact_id')}"
                    )
                if selection_summary.get("range_identity") not in {
                    None,
                    record.get("range_identity"),
                }:
                    fail(
                        f"research artifact selected range identity disagrees: {record.get('artifact_id')}"
                    )
            snapshot_summary = dataset.get("snapshot")
            if isinstance(selection_summary, dict) and isinstance(
                snapshot_summary, dict
            ):
                selection_dataset_id = selection_summary.get("dataset_id")
                snapshot_dataset_id = snapshot_summary.get(
                    "dataset_id", snapshot_summary.get("dataset_identity")
                )
                if (
                    selection_dataset_id is not None
                    and snapshot_dataset_id is not None
                    and selection_dataset_id != snapshot_dataset_id
                ):
                    fail(
                        f"research artifact nested dataset identity disagrees: {record.get('artifact_id')}"
                    )
        if (
            expected_trial.engine_configuration_identity is not None
            and record.get("engine_configuration_identity")
            != expected_trial.engine_configuration_identity
        ):
            fail(
                f"research artifact engine configuration identity disagrees: {record.get('artifact_id')}"
            )
        for key in ("result_id", "artifact_id", "artifact_byte_length"):
            expected = getattr(expected_trial, key, None)
            if expected is not None and record.get(key) != expected:
                fail(
                    f"research artifact {key} disagrees with trial ledger: {record.get('artifact_id')}"
                )
        if (
            expected_trial.artifact_digest is not None
            and record.get("manifest_digest") != expected_trial.artifact_digest
        ):
            fail(
                f"research artifact digest disagrees with trial ledger: {record.get('artifact_id')}"
            )
        if expected_trial.artifact_sections and set(sections) != set(
            expected_trial.artifact_sections
        ):
            fail(
                f"research artifact sections disagree with trial ledger: {record.get('artifact_id')}"
            )
        if expected_trial.result_summary and expected_trial.result_summary != summary:
            fail(
                f"research artifact summary disagrees with trial ledger: {record.get('artifact_id')}"
            )
        if expected_trial.evidence_stage_identity != record.get(
            "evidence_stage_identity"
        ):
            fail(
                f"research artifact evidence stage identity disagrees: {record.get('artifact_id')}"
            )
        staged = summary.get("staged_search")
        if expected_trial.evidence_stage_identity:
            if (
                not isinstance(staged, dict)
                or staged.get("stage") != expected_trial.stage
                or staged.get("evidence_level") != expected_trial.evidence_level
                or staged.get("evidence_stage_identity")
                != expected_trial.evidence_stage_identity
                or staged.get("replayed_from_ordinal")
                != expected_trial.finalist_source_ordinal
            ):
                fail(
                    f"research artifact staged evidence identity disagrees: {record.get('artifact_id')}"
                )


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
