"""Portable, digest-checked exports of exact Search result evidence."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from backend.research_artifacts import canonical_json

EVIDENCE_EXPORT_SCHEMA = "research-evidence-export/v1"
MAX_EVIDENCE_EXPORT_BYTES = 8 * 1024 * 1024
EXPORT_SECTION_KEYS = (
    "overview",
    "performance",
    "grid_and_trades",
    "evidence_and_audit",
)
GRID_AND_TRADES_SCOPE_NOTE = (
    "This is the immutable bounded grid-and-trades presentation partition. "
    "It is not the complete raw order, fill, or accounting ledger; chart sampling "
    "does not change the exact metrics included in this export."
)
_PROTECTED_INTERVAL_KEY_PARTS = (
    "reserved_interval",
    "reserved_range",
    "reserved_month",
    "reserved_period",
    "reserved_partition",
    "reserved_dataset",
    "reserved_data",
    "reserved_evidence",
)


class EvidenceExportError(ValueError):
    """The portable evidence export is incompatible, unreachable, or corrupt."""


def _digest(payload: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(payload)).hexdigest()


def _export_manifest(payload: Mapping[str, Any]) -> dict[str, Any]:
    identities = payload.get("identities")
    assumptions = payload.get("fixed_assumptions")
    parameters = payload.get("search_parameters")
    sections = payload.get("sections")
    if not isinstance(identities, Mapping) or not isinstance(sections, Mapping):
        raise EvidenceExportError("the export identity or section manifest is missing")
    section_manifest: dict[str, Any] = {}
    for key, record in sections.items():
        if key not in EXPORT_SECTION_KEYS or not isinstance(record, Mapping):
            raise EvidenceExportError("the export contains an invalid section record")
        section_payload = record.get("payload")
        if not isinstance(section_payload, Mapping):
            raise EvidenceExportError("the export section payload is invalid")
        section_bytes = canonical_json(section_payload)
        section_manifest[key] = {
            "artifact_id": record.get("artifact_id"),
            "artifact_digest": record.get("artifact_digest"),
            "artifact_byte_length": record.get("artifact_byte_length"),
            "payload_digest": _digest(section_payload),
            "payload_byte_length": len(section_bytes),
        }
    return {
        "project_id": payload.get("project_id"),
        "job_id": payload.get("job_id"),
        "trial_ordinal": payload.get("trial_ordinal"),
        "result_id": payload.get("result_id"),
        "dataset_identity": identities.get("dataset"),
        "range_identity": identities.get("range"),
        "assumptions_digest": _digest(assumptions)
        if isinstance(assumptions, Mapping)
        else None,
        "search_parameters_digest": _digest(parameters)
        if isinstance(parameters, Mapping)
        else None,
        "sections": section_manifest,
    }


def _contains_restricted_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = str(key).casefold().replace("-", "_")
            if "holdout" in normalized or any(
                part in normalized for part in _PROTECTED_INTERVAL_KEY_PARTS
            ):
                return True
            if _contains_restricted_key(child):
                return True
    elif isinstance(value, list):
        return any(_contains_restricted_key(child) for child in value)
    return False


def _validate_payload(payload: Mapping[str, Any]) -> None:
    required = {
        "project_id",
        "job_id",
        "trial_ordinal",
        "result_id",
        "identities",
        "search_parameters",
        "fixed_assumptions",
        "provenance",
        "overview",
        "section_availability",
        "sections",
        "scope_notes",
    }
    if not required.issubset(payload):
        raise EvidenceExportError("the evidence export is missing required bindings")
    identities = payload.get("identities")
    if not isinstance(identities, Mapping) or any(
        payload.get(field) != identities.get(identity_field)
        for field, identity_field in (
            ("project_id", "project"),
            ("job_id", "job"),
            ("result_id", "result"),
        )
    ):
        raise EvidenceExportError("the evidence export identities disagree")
    if (
        not all(
            isinstance(payload.get(field), str) and payload[field]
            for field in ("project_id", "job_id", "result_id")
        )
        or type(payload.get("trial_ordinal")) is not int
        or payload["trial_ordinal"] < 0
    ):
        raise EvidenceExportError("the evidence export run binding is invalid")
    for field in (
        "search_parameters",
        "fixed_assumptions",
        "provenance",
        "overview",
        "section_availability",
        "sections",
        "scope_notes",
    ):
        if not isinstance(payload.get(field), Mapping):
            raise EvidenceExportError(f"the evidence export {field} block is invalid")
    availability = payload["section_availability"]
    sections = payload["sections"]
    if set(availability) != set(EXPORT_SECTION_KEYS) or not sections:
        raise EvidenceExportError(
            "the evidence export section availability is incomplete"
        )
    for key, record in sections.items():
        if key not in EXPORT_SECTION_KEYS or not isinstance(record, Mapping):
            raise EvidenceExportError("the evidence export section record is invalid")
        state = availability[key]
        if not isinstance(state, Mapping) or state.get("status") == "unavailable":
            raise EvidenceExportError(
                "an unavailable section was included in the export"
            )
        if (
            not isinstance(record.get("artifact_id"), str)
            or not isinstance(record.get("artifact_digest"), str)
            or type(record.get("artifact_byte_length")) is not int
            or record["artifact_byte_length"] < 0
            or not isinstance(record.get("payload"), Mapping)
        ):
            raise EvidenceExportError("the evidence export section binding is invalid")


def create_evidence_export(payload: Mapping[str, Any]) -> bytes:
    """Encode a canonical bundle and bind its complete content with SHA-256."""
    material = dict(payload)
    sections = material.get("sections")
    if not isinstance(sections, Mapping) or not sections:
        raise EvidenceExportError("no immutable result evidence is available to export")
    if any(key not in EXPORT_SECTION_KEYS for key in sections):
        raise EvidenceExportError("the export contains an unsupported result section")
    if _contains_restricted_key(material):
        raise EvidenceExportError("reserved or holdout evidence cannot be exported")
    _validate_payload(material)
    material["manifest"] = _export_manifest(material)
    envelope = {
        "schema_version": EVIDENCE_EXPORT_SCHEMA,
        "content_digest": _digest(material),
        "payload": material,
    }
    encoded = canonical_json(envelope)
    if len(encoded) > MAX_EVIDENCE_EXPORT_BYTES:
        raise EvidenceExportError(
            "the exact evidence bundle exceeds the 8 MiB export limit"
        )
    return encoded


def verify_evidence_export(encoded: bytes) -> dict[str, Any]:
    """Independently verify and reopen a canonical export byte string."""
    if not isinstance(encoded, bytes) or not encoded:
        raise EvidenceExportError("the evidence export is empty or invalid")
    if len(encoded) > MAX_EVIDENCE_EXPORT_BYTES:
        raise EvidenceExportError("the evidence export exceeds the 8 MiB limit")
    try:
        envelope = json.loads(encoded)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceExportError("the evidence export is not valid JSON") from exc
    if not isinstance(envelope, dict) or set(envelope) != {
        "schema_version",
        "content_digest",
        "payload",
    }:
        raise EvidenceExportError("the evidence export envelope is incompatible")
    if envelope.get("schema_version") != EVIDENCE_EXPORT_SCHEMA:
        raise EvidenceExportError("the evidence export version is unsupported")
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        raise EvidenceExportError("the evidence export payload is invalid")
    if not isinstance(envelope.get("content_digest"), str) or envelope[
        "content_digest"
    ] != _digest(payload):
        raise EvidenceExportError("the evidence export digest does not match")
    sections = payload.get("sections")
    if (
        not isinstance(sections, dict)
        or not sections
        or any(key not in EXPORT_SECTION_KEYS for key in sections)
        or _contains_restricted_key(payload)
    ):
        raise EvidenceExportError("the evidence export sections are incompatible")
    _validate_payload(
        {key: value for key, value in payload.items() if key != "manifest"}
    )
    if payload.get("manifest") != _export_manifest(
        {key: value for key, value in payload.items() if key != "manifest"}
    ):
        raise EvidenceExportError("the evidence export manifest does not match")
    if canonical_json(envelope) != encoded:
        raise EvidenceExportError("the evidence export is not canonical JSON")
    return payload


def build_search_trial_evidence_export(
    project_id: str,
    job_id: str,
    ordinal: int,
    result_id: str,
    store: Any,
) -> bytes:
    """Export only exact, reachable partitions for one completed Search trial."""
    from backend.research_results import (
        build_search_trial_result,
        build_search_trial_section,
    )

    selected = build_search_trial_result(
        project_id,
        job_id,
        ordinal,
        store,
        expected_result_id=result_id,
    )
    if selected.result_id != result_id:
        raise EvidenceExportError(
            "the selected result does not match the requested identity"
        )

    states: dict[str, Any] = {state.key: state for state in selected.section_states}
    sections: dict[str, Any] = {}
    availability: dict[str, Any] = {}
    for key in EXPORT_SECTION_KEYS:
        state = states.get(key)
        if state is None:
            availability[key] = {
                "status": "unavailable",
                "reason": "The backend has no availability record for this section.",
            }
            continue
        availability[key] = {
            "status": state.status,
            "reason": state.reason,
        }
        if state.status == "unavailable":
            continue
        section = build_search_trial_section(
            project_id,
            job_id,
            ordinal,
            key,
            store,
            expected_result_id=result_id,
        )
        if section.result_id != result_id:
            raise EvidenceExportError(
                "a result section does not match the requested identity"
            )
        raw_payload = section.payload
        if hasattr(raw_payload, "model_dump"):
            raw_payload = raw_payload.model_dump(mode="json")
        if not isinstance(raw_payload, dict):
            raise EvidenceExportError("a result section has an incompatible payload")
        sections[key] = {
            "artifact_id": section.artifact_id,
            "artifact_digest": section.artifact_digest,
            "artifact_byte_length": section.artifact_byte_length,
            "payload": raw_payload,
        }

    if "overview" not in sections:
        raise EvidenceExportError("the immutable overview section is unavailable")
    payload = {
        "project_id": selected.project_id,
        "job_id": selected.job_id,
        "trial_ordinal": ordinal,
        "result_id": selected.result_id,
        "job_type": selected.job_type,
        "lifecycle": selected.lifecycle,
        "identities": selected.identities.model_dump(mode="json"),
        "search_parameters": selected.search_parameters,
        "fixed_assumptions": selected.fixed_assumptions,
        "provenance": selected.provenance.model_dump(mode="json"),
        "overview": selected.overview.model_dump(mode="json"),
        "section_availability": availability,
        "sections": sections,
        "scope_notes": {
            "grid_and_trades": GRID_AND_TRADES_SCOPE_NOTE,
            "protected_intervals": "Protected final intervals are excluded.",
        },
    }
    return create_evidence_export(payload)
