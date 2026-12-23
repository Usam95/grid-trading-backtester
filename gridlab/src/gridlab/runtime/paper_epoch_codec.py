"""Strict JSON-compatible persistence codec for canonical grid plan epochs."""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, Mapping

from gridlab.canonical.adaptation import (
    AdaptationDecision,
    AdaptationObservation,
    AdaptationState,
    ConfirmationEvidence,
    DecisionIntent,
    EvidenceQuality,
    PriorDecisionEvidence,
)
from gridlab.canonical.configuration import (
    AdaptationPolicy,
    Spacing,
    StrategyConfiguration,
)
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.plan import (
    AllocationAssumptions,
    BootstrapObligation,
    DerivedGridPlan,
    GridObligation,
    GridPlanEpoch,
    QuantizedRung,
    VenueRuleEvidence,
)
from gridlab.canonical.values import ExactDecimal


_DATACLASSES = {
    cls.__name__: cls
    for cls in (
        AdaptationDecision,
        AdaptationObservation,
        AdaptationPolicy,
        AllocationAssumptions,
        BootstrapObligation,
        ConfirmationEvidence,
        DerivedGridPlan,
        DomainTime,
        EventSource,
        ExactDecimal,
        GridObligation,
        GridPlanEpoch,
        PriorDecisionEvidence,
        QuantizedRung,
        StrategyConfiguration,
        VenueRuleEvidence,
    )
}
_ENUMS = {cls.__name__: cls for cls in (AdaptationState, DecisionIntent, EvidenceQuality, Spacing)}
_FIELD_NAMES = {cls: tuple(field.name for field in fields(cls)) for cls in _DATACLASSES.values()}
_FORMAT = "grid-plan-epoch-json/v1"


def encode_grid_plan_epoch(epoch: GridPlanEpoch) -> dict[str, object]:
    """Return a deterministic JSON-compatible envelope, including its identity."""
    if not isinstance(epoch, GridPlanEpoch):
        raise TypeError("epoch must be a canonical GridPlanEpoch")
    return {
        "format": _FORMAT,
        "epoch_id": epoch.epoch_id,
        "epoch": _encode(epoch),
    }


def decode_grid_plan_epoch(payload: Mapping[str, object]) -> GridPlanEpoch:
    """Decode an envelope and reject malformed fields or any identity mismatch."""
    if not isinstance(payload, Mapping) or set(payload) != {"format", "epoch_id", "epoch"}:
        raise ValueError("epoch payload must contain exactly format, epoch_id, and epoch")
    if payload["format"] != _FORMAT:
        raise ValueError("unsupported epoch payload format")
    expected_id = payload["epoch_id"]
    if not isinstance(expected_id, str) or not expected_id:
        raise ValueError("epoch identity is required")
    epoch = _decode(payload["epoch"])
    if not isinstance(epoch, GridPlanEpoch):
        raise ValueError("payload root must be GridPlanEpoch")
    if epoch.epoch_id != expected_id:
        raise ValueError("decoded grid plan epoch identity does not match payload")
    return epoch


def _encode(value: Any) -> Any:
    value_type = type(value)
    if value is None or value_type in (str, bool, int):
        return value
    names = _FIELD_NAMES.get(value_type)
    if names is not None:
        return {
            "$type": value_type.__name__,
            "fields": {name: _encode(getattr(value, name)) for name in names},
        }
    if value_type is tuple:
        return {"$tuple": [_encode(item) for item in value]}
    if isinstance(value, Enum):
        if value_type.__name__ not in _ENUMS:
            raise TypeError("unregistered epoch enum")
        return {"$enum": value_type.__name__, "value": value.value}
    if isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        raise TypeError("epoch JSON cannot contain binary floats")
    if isinstance(value, Decimal):
        return {"$decimal": format(value, "f")}
    if isinstance(value, timedelta):
        micros = (value.days * 86400 + value.seconds) * 1_000_000 + value.microseconds
        return {"$timedelta_us": micros}
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise TypeError("epoch datetimes must be timezone-aware")
        return {"$datetime": value.isoformat().replace("+00:00", "Z")}
    if is_dataclass(value) and not isinstance(value, type):
        raise TypeError("unregistered epoch dataclass")
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("epoch JSON mapping keys must be strings")
        return {key: _encode(item) for key, item in sorted(value.items())}
    if isinstance(value, tuple):
        return {"$tuple": [_encode(item) for item in value]}
    if isinstance(value, list):
        return [_encode(item) for item in value]
    raise TypeError(f"unsupported epoch JSON value {value_type.__name__}")


def _decode(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        raise ValueError("epoch JSON cannot contain binary floats")
    if isinstance(value, list):
        return [_decode(item) for item in value]
    if not isinstance(value, Mapping):
        raise ValueError("malformed epoch JSON value")
    if "$type" in value:
        if set(value) != {"$type", "fields"} or not isinstance(value["$type"], str):
            raise ValueError("malformed typed epoch object")
        cls = _DATACLASSES.get(value["$type"])
        data = value["fields"]
        if cls is None or not isinstance(data, Mapping):
            raise ValueError("unknown typed epoch object")
        expected = {field.name for field in fields(cls)}
        if set(data) != expected:
            raise ValueError(f"invalid fields for {cls.__name__}")
        return cls(**{key: _decode(item) for key, item in data.items()})
    if "$enum" in value:
        if set(value) != {"$enum", "value"} or not isinstance(value["$enum"], str):
            raise ValueError("malformed epoch enum")
        cls = _ENUMS.get(value["$enum"])
        if cls is None:
            raise ValueError("unknown epoch enum")
        try:
            return cls(value["value"])
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid epoch enum value") from exc
    if "$tuple" in value:
        if set(value) != {"$tuple"} or not isinstance(value["$tuple"], list):
            raise ValueError("malformed epoch tuple")
        return tuple(_decode(item) for item in value["$tuple"])
    if "$decimal" in value:
        if set(value) != {"$decimal"} or not isinstance(value["$decimal"], str):
            raise ValueError("malformed exact decimal")
        result = Decimal(value["$decimal"])
        if not result.is_finite() or format(result, "f") != value["$decimal"]:
            raise ValueError("noncanonical exact decimal")
        return result
    if "$timedelta_us" in value:
        raw = value["$timedelta_us"]
        if set(value) != {"$timedelta_us"} or isinstance(raw, bool) or not isinstance(raw, int):
            raise ValueError("malformed exact duration")
        return timedelta(microseconds=raw)
    if "$datetime" in value:
        raw = value["$datetime"]
        if set(value) != {"$datetime"} or not isinstance(raw, str):
            raise ValueError("malformed exact datetime")
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("invalid epoch datetime") from exc
    if any(key.startswith("$") for key in value):
        raise ValueError("unknown epoch JSON tag")
    if any(not isinstance(key, str) for key in value):
        raise ValueError("epoch JSON mapping keys must be strings")
    return {key: _decode(item) for key, item in value.items()}
