from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, cast

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime


def _fact_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return tuple(
            (str(key), _fact_value(item))
            for key, item in sorted(value.items(), key=lambda item: str(item[0]))
        )
    if isinstance(value, (list, tuple)):
        return tuple(_fact_value(item) for item in value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, DomainTime):
        return value.identity_payload()
    return value


def canonical_fact(
    value: Mapping[str, Any] | tuple[tuple[str, Any], ...],
) -> tuple[tuple[str, Any], ...]:
    if isinstance(value, tuple) and all(
        isinstance(item, tuple) and len(item) == 2 for item in value
    ):
        return tuple((str(key), _fact_value(item)) for key, item in value)
    if isinstance(value, Mapping):
        return tuple(
            (str(key), _fact_value(item))
            for key, item in sorted(value.items(), key=lambda item: str(item[0]))
        )
    raise TypeError("reconciliation facts must be mappings or canonical fact tuples")


def payload_fact(value: tuple[tuple[str, Any], ...]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, item in value:
        if (
            isinstance(item, tuple)
            and item
            and all(isinstance(child, tuple) and len(child) == 2 for child in item)
        ):
            result[key] = payload_fact(item)
        elif isinstance(item, tuple):
            result[key] = [
                payload_fact(child)
                if isinstance(child, tuple)
                and child
                and all(
                    isinstance(grandchild, tuple) and len(grandchild) == 2 for grandchild in child
                )
                else child
                for child in item
            ]
        else:
            result[key] = item
    return result


class ReconciliationScope(str, Enum):
    STARTUP = "STARTUP"
    PERIODIC = "PERIODIC"
    PLANNED_SHUTDOWN = "PLANNED_SHUTDOWN"
    FORCED_TERMINATION = "FORCED_TERMINATION"
    RESTART = "RESTART"


class ReconciliationState(str, Enum):
    RECONCILED = "RECONCILED"
    PENDING_EVIDENCE = "PENDING_EVIDENCE"
    VENUE_AHEAD = "VENUE_AHEAD"
    LOCAL_AHEAD = "LOCAL_AHEAD"
    CONFLICTING_EVIDENCE = "CONFLICTING_EVIDENCE"
    UNEXPLAINED_DIFFERENCE = "UNEXPLAINED_DIFFERENCE"


class ReconciliationMateriality(str, Enum):
    IMMATERIAL = "IMMATERIAL"
    DECISION_MATERIAL = "DECISION_MATERIAL"


class ReconciliationResolution(str, Enum):
    NO_ACTION = "NO_ACTION"
    APPEND_AUTHORITATIVE_EVIDENCE = "APPEND_AUTHORITATIVE_EVIDENCE"
    APPEND_COMPENSATING_POSTING = "APPEND_COMPENSATING_POSTING"
    CANCEL_SURVIVORS = "CANCEL_SURVIVORS"
    OPERATOR_APPROVAL_REQUIRED = "OPERATOR_APPROVAL_REQUIRED"
    RESOLVE_BY_ORIGINAL_MANAGED_IDENTITY = "RESOLVE_BY_ORIGINAL_MANAGED_IDENTITY"
    AWAIT_DISPOSITION = "AWAIT_DISPOSITION"


class ReconciliationSectionKind(str, Enum):
    COMMANDS = "COMMANDS"
    ORDERS = "ORDERS"
    FILLS = "FILLS"
    FEES = "FEES"
    BALANCES = "BALANCES"
    ALLOCATION = "ALLOCATION"
    PERMISSIONS = "PERMISSIONS"
    LIMITS = "LIMITS"
    FOREIGN_ACTIVITY = "FOREIGN_ACTIVITY"
    RECENT_HISTORY = "RECENT_HISTORY"
    TERMINAL_HISTORY = "TERMINAL_HISTORY"
    SHUTDOWN = "SHUTDOWN"


class ReconciliationStopState(str, Enum):
    NOT_APPLICABLE = "NOT_APPLICABLE"
    COMPLETE = "COMPLETE"
    INCOMPLETE = "INCOMPLETE"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class ReconciliationItem:
    schema_version: str
    expected_fact: tuple[tuple[str, Any], ...] | Mapping[str, Any]
    observed_fact: tuple[tuple[str, Any], ...] | Mapping[str, Any]
    source: str
    event_time: DomainTime | None
    observed_at: DomainTime
    processing_boundary: str
    difference: tuple[tuple[str, Any], ...] | Mapping[str, Any]
    state: ReconciliationState
    materiality: ReconciliationMateriality
    deadline: DomainTime | None
    resolution: ReconciliationResolution
    evidence_backed: bool = True
    history_preserving: bool = True
    non_exposure_increasing: bool = True
    operator_approval_required: bool = False
    managed_identity: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-reconciliation-item/v1":
            raise ValueError("unsupported reconciliation item schema")
        object.__setattr__(self, "expected_fact", canonical_fact(self.expected_fact))
        object.__setattr__(self, "observed_fact", canonical_fact(self.observed_fact))
        object.__setattr__(self, "difference", canonical_fact(self.difference))
        if not self.source or not self.processing_boundary:
            raise ValueError("reconciliation items require source and processing boundary")
        if self.deadline is not None and not isinstance(self.deadline, DomainTime):
            raise TypeError("reconciliation item deadlines must be domain times")
        if self.managed_identity is not None and not self.managed_identity.startswith("sha256:"):
            raise ValueError("reconciliation item managed identity must be deterministic")

    @property
    def item_id(self) -> str:
        return content_identity("runtime-reconciliation-item/v1", self)

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "item_id": self.item_id,
            "expected_fact": payload_fact(cast(tuple[tuple[str, Any], ...], self.expected_fact)),
            "observed_fact": payload_fact(cast(tuple[tuple[str, Any], ...], self.observed_fact)),
            "source": self.source,
            "event_time": self.event_time.identity_payload()
            if self.event_time is not None
            else None,
            "observed_at": self.observed_at.identity_payload(),
            "processing_boundary": self.processing_boundary,
            "difference": payload_fact(cast(tuple[tuple[str, Any], ...], self.difference)),
            "state": self.state.value,
            "materiality": self.materiality.value,
            "deadline": self.deadline.identity_payload() if self.deadline is not None else None,
            "resolution": self.resolution.value,
            "evidence_backed": self.evidence_backed,
            "history_preserving": self.history_preserving,
            "non_exposure_increasing": self.non_exposure_increasing,
            "operator_approval_required": self.operator_approval_required,
            "managed_identity": self.managed_identity,
        }


@dataclass(frozen=True, slots=True)
class ReconciliationSection:
    schema_version: str
    kind: ReconciliationSectionKind
    items: tuple[ReconciliationItem, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "items", tuple(self.items))
        if self.schema_version != "runtime-reconciliation-section/v1":
            raise ValueError("unsupported reconciliation section schema")
        if not self.items:
            raise ValueError("reconciliation sections require at least one item")

    @property
    def section_id(self) -> str:
        return content_identity("runtime-reconciliation-section/v1", self)

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "section_id": self.section_id,
            "kind": self.kind.value,
            "items": [item.to_payload() for item in self.items],
        }


@dataclass(frozen=True, slots=True)
class ReconciliationCase:
    schema_version: str
    case_id: str
    scope: ReconciliationScope
    run_id: str
    environment: str
    evaluated_at: DomainTime
    processing_sequence: int
    runtime_phase: str
    safety_posture: str
    stop_state: ReconciliationStopState
    requires_operator_choice: bool
    unresolved_item_count: int
    material_item_count: int
    sections: tuple[ReconciliationSection, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "sections", tuple(self.sections))
        if self.schema_version != "runtime-reconciliation-case/v1":
            raise ValueError("unsupported reconciliation case schema")
        if not self.case_id.startswith("sha256:"):
            raise ValueError("reconciliation case requires a deterministic identity")
        if not self.run_id.startswith("sha256:"):
            raise ValueError("reconciliation case requires a deterministic run identity")
        if not self.environment or not self.runtime_phase or not self.safety_posture:
            raise ValueError("reconciliation case requires runtime context")
        if (
            self.processing_sequence < 0
            or self.unresolved_item_count < 0
            or self.material_item_count < 0
        ):
            raise ValueError("reconciliation case counts must be non-negative")
        if set(section.kind for section in self.sections) != set(ReconciliationSectionKind):
            raise ValueError("reconciliation case must expose every reconciliation section")
        if len(self.sections) != len(ReconciliationSectionKind):
            raise ValueError("reconciliation case sections must be unique")

    @property
    def clean_stop(self) -> bool:
        return self.stop_state is ReconciliationStopState.COMPLETE

    @property
    def complete(self) -> bool:
        return self.unresolved_item_count == 0

    @property
    def case_fingerprint(self) -> str:
        return content_identity("runtime-reconciliation-case/v1", self)

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "case_id": self.case_id,
            "scope": self.scope.value,
            "run_id": self.run_id,
            "environment": self.environment,
            "evaluated_at": self.evaluated_at.identity_payload(),
            "processing_sequence": self.processing_sequence,
            "runtime_phase": self.runtime_phase,
            "safety_posture": self.safety_posture,
            "stop_state": self.stop_state.value,
            "clean_stop": self.clean_stop,
            "complete": self.complete,
            "requires_operator_choice": self.requires_operator_choice,
            "unresolved_item_count": self.unresolved_item_count,
            "material_item_count": self.material_item_count,
            "case_fingerprint": self.case_fingerprint,
            "sections": [section.to_payload() for section in self.sections],
        }
