from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from functools import lru_cache
from typing import Any


@lru_cache(maxsize=256)
def _identity_field_names(cls: type) -> tuple[str, ...]:
    return tuple(field.name for field in fields(cls) if field.name != "presentation")


def identity_payload(value: Any) -> Any:
    if type(value) in (str, int, float, bool) or value is None:
        return value
    custom_payload = getattr(value, "identity_payload", None)
    if custom_payload is not None:
        return custom_payload()
    if type(value) is dict and all(type(key) is str for key in value):
        return {key: identity_payload(value[key]) for key in sorted(value)}
    if type(value) in (tuple, list):
        return [identity_payload(item) for item in value]
    if is_dataclass(value):
        return {
            name: identity_payload(getattr(value, name))
            for name in _identity_field_names(type(value))
        }
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, timedelta):
        return int(value.total_seconds() * 1_000_000)
    if isinstance(value, Mapping):
        return {
            str(key): identity_payload(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (tuple, list)):
        return [identity_payload(item) for item in value]
    return value


def content_identity(namespace: str, value: Any) -> str:
    encoded = json.dumps(
        {"namespace": namespace, "value": identity_payload(value)},
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"
