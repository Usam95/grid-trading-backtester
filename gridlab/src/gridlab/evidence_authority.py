"""Shared checks for evidence that cannot authorize formal candidate selection."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


ENGINEERING_PAPER_PROFILE_KIND = "ENGINEERING_PAPER"
ENGINEERING_PAPER_SCHEMA_PREFIX = "engineering-paper-"
NON_QUALIFYING_EVIDENCE_AUTHORITY = "NON_QUALIFYING"

_NON_QUALIFYING_VALUES = {
    ENGINEERING_PAPER_PROFILE_KIND,
    NON_QUALIFYING_EVIDENCE_AUTHORITY,
}
_AUTHORITY_FIELDS = {
    "authority",
    "evidence_authority",
    "evidence_classification",
    "qualification",
    "qualification_status",
    "profile_kind",
}


def contains_non_qualifying_evidence(value: Any) -> bool:
    """Detect declared non-qualifying markers anywhere in an evidence payload."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(item, str):
                normalized = item.strip()
                if (
                    str(key).casefold() in _AUTHORITY_FIELDS
                    and normalized.upper() in _NON_QUALIFYING_VALUES
                ):
                    return True
                if str(key).casefold() == "schema" and normalized.casefold().startswith(
                    ENGINEERING_PAPER_SCHEMA_PREFIX
                ):
                    return True
            if contains_non_qualifying_evidence(item):
                return True
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return any(contains_non_qualifying_evidence(item) for item in value)
    return False


def is_non_qualifying_evidence(value: Any) -> bool:
    """Compatibility name for the shared recursive authority check."""
    return contains_non_qualifying_evidence(value)
