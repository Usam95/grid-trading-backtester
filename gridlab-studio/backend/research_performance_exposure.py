"""Immutable metadata model for cross-research performance inspection exposure.

This module deliberately does not resolve or declare the historical inventory.
Its snapshots are incomplete unless a future trusted backend resolver has
established the full scope. A Search job's local trial list is not that proof.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Literal


InspectionState = Literal["inspected", "not_inspected", "unknown"]
LineageState = Literal["known", "unknown"]


@dataclass(frozen=True, slots=True)
class PerformanceInspection:
    """One metadata-only record about a configuration's performance exposure."""

    inspection_id: str
    configuration_identity: str | None
    research_job_id: str | None
    result_identity: str | None
    state: InspectionState
    lineage_state: LineageState = "known"
    source_identities: tuple[str, ...] = ()
    unknown_reason: str | None = None

    def __post_init__(self) -> None:
        # Normalize mutable inputs before freezing so callers cannot mutate a
        # record indirectly by retaining a list passed as source_identities.
        object.__setattr__(self, "source_identities", tuple(self.source_identities))
        if not self.inspection_id.strip():
            raise ValueError("performance inspection requires an identity")
        if self.state not in {"inspected", "not_inspected", "unknown"}:
            raise ValueError("performance inspection state is invalid")
        if self.lineage_state not in {"known", "unknown"}:
            raise ValueError("performance inspection lineage state is invalid")
        if self.state == "inspected" and not self.result_identity:
            raise ValueError("inspected performance record requires a result identity")
        if self.state == "inspected" and not self.configuration_identity:
            raise ValueError("inspected performance record requires a configuration identity")
        if self.state == "inspected" and self.lineage_state == "known" and not self.source_identities:
            raise ValueError("inspected performance record requires source lineage identities")
        if self.lineage_state == "unknown" and not self.unknown_reason:
            raise ValueError("unknown performance lineage requires a reason")


@dataclass(frozen=True, slots=True)
class PerformanceExposureLedger:
    """Deterministic immutable snapshot of known and unknown inspection records.

    ``complete`` intentionally defaults to false. Setting it true is reserved
    for a backend resolver that has proven the inventory scope; this value
    object itself does not confer that authority.
    """

    records: tuple[PerformanceInspection, ...]
    scope_identity: str | None = None
    # Completeness is not caller supplied in this value object. A future
    # backend resolver must attach its own authority proof before DSR can use
    # a snapshot as a complete family count.
    complete: bool = field(default=False, init=False)
    unknown_reasons: tuple[str, ...] = ()
    snapshot_identity: str = ""

    def __post_init__(self) -> None:
        records = tuple(sorted(tuple(self.records), key=lambda row: row.inspection_id))
        reasons = tuple(sorted(set(self.unknown_reasons)))
        object.__setattr__(self, "records", records)
        object.__setattr__(self, "unknown_reasons", reasons)
        digest_payload = {
            "scope_identity": self.scope_identity,
            "complete": self.complete,
            "unknown_reasons": reasons,
            "records": [
                {
                    "inspection_id": row.inspection_id,
                    "configuration_identity": row.configuration_identity,
                    "research_job_id": row.research_job_id,
                    "result_identity": row.result_identity,
                    "state": row.state,
                    "lineage_state": row.lineage_state,
                    "source_identities": row.source_identities,
                    "unknown_reason": row.unknown_reason,
                }
                for row in records
            ],
        }
        digest = hashlib.sha256(
            json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if self.snapshot_identity and self.snapshot_identity != digest:
            raise ValueError("exposure snapshot identity does not match its contents")
        object.__setattr__(self, "snapshot_identity", digest)

    @property
    def inspected_configuration_count(self) -> int:
        """Known unique configurations with a recorded inspected result.

        This count is descriptive even for an incomplete ledger and must not be
        used as a complete-family DSR trial count unless ``complete`` is true.
        """
        return len({
            row.configuration_identity
            for row in self.records
            if row.state == "inspected"
            and row.lineage_state == "known"
            and row.configuration_identity
        })

    @property
    def is_usable_for_complete_dsr(self) -> bool:
        return self.complete and not self.unknown_reasons


def build_performance_exposure_ledger(
    records: tuple[PerformanceInspection, ...] | list[PerformanceInspection],
    *,
    scope_identity: str | None = None,
    unknown_reasons: tuple[str, ...] | list[str] = (),
) -> PerformanceExposureLedger:
    """Build a canonical immutable snapshot; default scope is always incomplete."""
    materialized = tuple(records)
    if len({record.inspection_id for record in materialized}) != len(materialized):
        raise ValueError("performance exposure ledger contains duplicate inspection identities")
    derived_reasons = list(unknown_reasons)
    if scope_identity is None:
        derived_reasons.append("authoritative cross-research inventory scope is unresolved")
    if any(record.state == "unknown" for record in materialized):
        derived_reasons.append("legacy or unresolved performance inspection history exists")
    if any(record.lineage_state == "unknown" for record in materialized):
        derived_reasons.append("one or more performance records have unknown source lineage")
    return PerformanceExposureLedger(
        records=materialized,
        scope_identity=scope_identity,
        unknown_reasons=tuple(derived_reasons),
    )
