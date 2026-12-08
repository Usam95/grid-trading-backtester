"""Strict deterministic JSON codec for local Paper simulation snapshots."""

from __future__ import annotations

import json
from dataclasses import fields
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from gridlab.canonical.events import DomainTime
from gridlab.runtime.paper_snapshot_identity import (
    CODEC_VERSION,
    NON_QUALIFYING_AUTHORITY,
    PAPER_ENUM_NAMES,
    PaperSnapshotCodecError,
    canonical_snapshot_identity,
    encode_snapshot_value,
)
from gridlab.runtime.paper import (
    PaperBalanceRecord,
    PaperEvidenceKind,
    PaperEvidenceReference,
    PaperExecutionState,
    PaperFillRecord,
    PaperOrderRecord,
    PaperSimulationEngine,
    PaperSimulationSnapshot,
    PaperSimulationState,
)

_TYPES = {
    cls.__name__: cls
    for cls in (
        PaperSimulationSnapshot,
        PaperSimulationState,
        PaperOrderRecord,
        PaperFillRecord,
        PaperEvidenceReference,
        PaperBalanceRecord,
    )
}
_ENUMS = {
    cls.__name__: cls
    for cls in (PaperExecutionState, PaperEvidenceKind)
    if cls.__name__ in PAPER_ENUM_NAMES
}


def encode_snapshot(snapshot: PaperSimulationSnapshot) -> str:
    """Return canonical JSON with an integrity identity and fixed non-qualifying authority."""
    if not isinstance(snapshot, PaperSimulationSnapshot):
        raise TypeError("snapshot must be a PaperSimulationSnapshot")
    if (
        snapshot.schema_version != "paper-simulation-snapshot/v2"
        or snapshot.execution_profile != "ENGINEERING_PAPER"
    ):
        raise PaperSnapshotCodecError(
            "only non-qualifying Engineering Paper snapshots are supported"
        )
    PaperSimulationEngine.restore(snapshot)
    return _encode_snapshot_document(snapshot)[0]


def _encode_snapshot_document(snapshot: PaperSimulationSnapshot) -> tuple[str, str]:
    body = {
        "codec_version": CODEC_VERSION,
        "authority": NON_QUALIFYING_AUTHORITY,
        "snapshot": _encode(snapshot),
    }
    identity = _identity(body)
    return (
        json.dumps(
            {**body, "identity": identity}, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ),
        identity,
    )


def decode_snapshot(payload: str) -> PaperSimulationSnapshot:
    """Decode only complete, known schemas and verify the full-payload content identity."""
    result, _identity_value = _decode_snapshot_document(payload)
    try:
        PaperSimulationEngine.restore(result)
    except (TypeError, ValueError) as exc:
        raise PaperSnapshotCodecError("Paper snapshot cannot be restored by the simulator") from exc
    return result


def _decode_snapshot_document(payload: str) -> tuple[PaperSimulationSnapshot, str]:
    try:
        document = json.loads(payload, object_pairs_hook=_unique_object)
    except (json.JSONDecodeError, TypeError) as exc:
        raise PaperSnapshotCodecError("invalid Paper snapshot JSON") from exc
    _require_keys(document, {"codec_version", "authority", "snapshot", "identity"}, "document")
    if document["codec_version"] != CODEC_VERSION:
        raise PaperSnapshotCodecError("unsupported Paper snapshot codec version")
    if document["authority"] != NON_QUALIFYING_AUTHORITY:
        raise PaperSnapshotCodecError("Paper snapshot authority must remain NON_QUALIFYING")
    body = {key: document[key] for key in ("codec_version", "authority", "snapshot")}
    if not isinstance(document["identity"], str) or document["identity"] != _identity(body):
        raise PaperSnapshotCodecError("Paper snapshot identity mismatch")
    result = _decode(document["snapshot"])
    if not isinstance(result, PaperSimulationSnapshot):
        raise PaperSnapshotCodecError("payload root is not a Paper simulation snapshot")
    if (
        result.schema_version != "paper-simulation-snapshot/v2"
        or result.execution_profile != "ENGINEERING_PAPER"
    ):
        raise PaperSnapshotCodecError(
            "only non-qualifying Engineering Paper snapshots are supported"
        )
    return result, document["identity"]


def _identity(body: dict[str, Any]) -> str:
    return canonical_snapshot_identity(body)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PaperSnapshotCodecError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _encode(value: Any) -> Any:
    return encode_snapshot_value(value)


def _decode(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, list):
        raise PaperSnapshotCodecError("untyped JSON arrays are not allowed")
    if not isinstance(value, dict):
        raise PaperSnapshotCodecError("unsupported JSON value")
    if "$decimal" in value:
        _require_keys(value, {"$decimal"}, "decimal")
        try:
            result = Decimal(value["$decimal"])
        except (InvalidOperation, TypeError) as exc:
            raise PaperSnapshotCodecError("invalid Decimal") from exc
        if (
            not result.is_finite()
            or not isinstance(value["$decimal"], str)
            or str(result) != value["$decimal"]
        ):
            raise PaperSnapshotCodecError("Decimal must use its exact canonical string")
        return result
    if "$domain_time" in value:
        _require_keys(value, {"$domain_time"}, "domain time")
        raw = value["$domain_time"]
        if not isinstance(raw, str):
            raise PaperSnapshotCodecError("invalid DomainTime")
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            result = DomainTime(parsed)
        except (ValueError, TypeError) as exc:
            raise PaperSnapshotCodecError("invalid DomainTime") from exc
        if result.identity_payload() != raw:
            raise PaperSnapshotCodecError("DomainTime must use canonical UTC format")
        return result
    if "$enum" in value:
        _require_keys(value, {"$enum", "value"}, "enum")
        cls = _ENUMS.get(value["$enum"])
        if cls is None:
            raise PaperSnapshotCodecError("unsupported enum type")
        try:
            return cls(value["value"])
        except ValueError as exc:
            raise PaperSnapshotCodecError("unknown enum value") from exc
    if "$tuple" in value or "$list" in value:
        key = "$tuple" if "$tuple" in value else "$list"
        _require_keys(value, {key}, key[1:])
        if not isinstance(value[key], list):
            raise PaperSnapshotCodecError("invalid sequence")
        decoded = [_decode(item) for item in value[key]]
        return tuple(decoded) if key == "$tuple" else decoded
    if "$map" in value:
        _require_keys(value, {"$map"}, "map")
        entries = value["$map"]
        if not isinstance(entries, list):
            raise PaperSnapshotCodecError("invalid map")
        result: dict[str, Any] = {}
        for pair in entries:
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or not isinstance(pair[0], str)
                or pair[0] in result
            ):
                raise PaperSnapshotCodecError("invalid or duplicate map entry")
            result[pair[0]] = _decode(pair[1])
        if list(result) != sorted(result):
            raise PaperSnapshotCodecError("map entries are not canonical")
        return result
    if "$type" in value:
        _require_keys(value, {"$type", "fields"}, "record")
        cls = _TYPES.get(value["$type"])
        if cls is None or not isinstance(value["fields"], dict):
            raise PaperSnapshotCodecError("unsupported Paper record type")
        expected = {field.name for field in fields(cls)}
        _require_keys(value["fields"], expected, value["$type"])
        try:
            return cls(**{name: _decode(item) for name, item in value["fields"].items()})
        except (TypeError, ValueError) as exc:
            raise PaperSnapshotCodecError(f"invalid {value['$type']} record") from exc
    raise PaperSnapshotCodecError("unrecognized tagged value")


def _require_keys(value: Any, expected: set[str], label: str) -> None:
    if not isinstance(value, dict) or set(value) != expected:
        raise PaperSnapshotCodecError(f"{label} fields do not match the supported schema")
