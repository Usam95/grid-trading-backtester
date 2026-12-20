"""Shared canonical identity rules for Engineering Paper snapshots."""

from __future__ import annotations

import hashlib
import json
from dataclasses import fields, is_dataclass
from decimal import Decimal
from enum import Enum
from typing import Any, Callable

from gridlab.canonical.events import DomainTime

CODEC_VERSION = "paper-snapshot-codec/v1"
NON_QUALIFYING_AUTHORITY = "NON_QUALIFYING"
PAPER_RECORD_NAMES = frozenset(
    (
        "PaperSimulationSnapshot",
        "PaperSimulationState",
        "PaperOrderRecord",
        "PaperFillRecord",
        "PaperEvidenceReference",
        "PaperBalanceRecord",
    )
)
PAPER_ENUM_NAMES = frozenset(("PaperExecutionState", "PaperEvidenceKind"))


class PaperSnapshotCodecError(ValueError):
    """Raised when snapshot JSON is malformed, unsupported, or tampered with."""


def canonical_snapshot_identity(body: dict[str, Any]) -> str:
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _encode_snapshot_document(snapshot: Any) -> tuple[str, str]:
    body = {
        "codec_version": CODEC_VERSION,
        "authority": NON_QUALIFYING_AUTHORITY,
        "snapshot": encode_snapshot_value(snapshot),
    }
    identity = canonical_snapshot_identity(body)
    return (
        json.dumps(
            {**body, "identity": identity}, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ),
        identity,
    )


def paper_snapshot_identity(
    snapshot: Any,
    *,
    validate: Callable[[Any], Any] | None = None,
) -> str:
    """Return the durable codec identity after optional simulator validation."""
    if (
        type(snapshot).__module__ != "gridlab.runtime.paper"
        or type(snapshot).__name__ != "PaperSimulationSnapshot"
    ):
        raise PaperSnapshotCodecError("snapshot root must be a PaperSimulationSnapshot")
    if validate is not None:
        validate(snapshot)
    body = {
        "codec_version": CODEC_VERSION,
        "authority": NON_QUALIFYING_AUTHORITY,
        "snapshot": encode_snapshot_value(snapshot),
    }
    return canonical_snapshot_identity(body)


def encode_snapshot_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise PaperSnapshotCodecError("non-finite Decimal is not serializable")
        return {"$decimal": str(value)}
    if isinstance(value, DomainTime):
        return {"$domain_time": value.identity_payload()}
    if isinstance(value, Enum):
        if (
            type(value).__module__ != "gridlab.runtime.paper"
            or type(value).__name__ not in PAPER_ENUM_NAMES
        ):
            raise PaperSnapshotCodecError("unsupported enum type")
        return {"$enum": type(value).__name__, "value": value.value}
    if isinstance(value, tuple):
        return {"$tuple": [encode_snapshot_value(item) for item in value]}
    if isinstance(value, list):
        return {"$list": [encode_snapshot_value(item) for item in value]}
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise PaperSnapshotCodecError("evidence object keys must be strings")
        return {"$map": [[key, encode_snapshot_value(value[key])] for key in sorted(value)]}
    if (
        is_dataclass(value)
        and type(value).__module__ == "gridlab.runtime.paper"
        and type(value).__name__ in PAPER_RECORD_NAMES
    ):
        return {
            "$type": type(value).__name__,
            "fields": {
                field.name: encode_snapshot_value(getattr(value, field.name))
                for field in fields(value)
            },
        }
    raise PaperSnapshotCodecError(f"unsupported snapshot value type: {type(value).__name__}")
