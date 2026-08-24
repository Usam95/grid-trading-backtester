from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import json
from pathlib import Path
import shutil
import sqlite3
from typing import Any, Protocol

from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationObservation
from gridlab.canonical.epoch_transition import (
    EpochTransitionEvaluation,
    EpochTransitionFacts,
    LateFillPosting,
    OldEpochOrder,
    TransitionPhase,
    evaluate_epoch_transition,
)
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.canonical.initial_epoch import BootstrapEvidence, PlanAdmissionContext
from gridlab.canonical.operator_controls import InventoryBasis
from gridlab.canonical.plan import GridPlanEpoch, VenueRuleEvidence
from gridlab.canonical.safety import SafetyEvaluation, SafetyPosture
from gridlab.canonical.values import ExactDecimal
from gridlab.persistence.journal import JournalCodec


UTC = timezone.utc


class RuntimePhase(str, Enum):
    STARTING = "STARTING"
    RECOVERING = "RECOVERING"
    RECONCILING = "RECONCILING"
    FROZEN_READY = "FROZEN_READY"
    OPERATING = "OPERATING"
    SHUTTING_DOWN = "SHUTTING_DOWN"
    STOPPED = "STOPPED"


class DecisionReadiness(str, Enum):
    READY = "READY"
    FROZEN_STARTUP = "FROZEN_STARTUP"
    WAITING_COMMAND = "WAITING_COMMAND"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    DISPATCH_INTERLOCK = "DISPATCH_INTERLOCK"


class BackpressureConsequence(str, Enum):
    ACCEPT = "ACCEPT"
    THROTTLE_NON_CRITICAL = "THROTTLE_NON_CRITICAL"
    DECLARE_GAP = "DECLARE_GAP"
    FREEZE_RUNTIME = "FREEZE_RUNTIME"


class IngressItemKind(str, Enum):
    ADAPTATION_OBSERVATION = "ADAPTATION_OBSERVATION"
    COMMAND_ACKNOWLEDGEMENT = "COMMAND_ACKNOWLEDGEMENT"


class CommandIntentKind(str, Enum):
    BOOTSTRAP_BUY = "BOOTSTRAP_BUY"
    PLACE_RUNG_ORDER = "PLACE_RUNG_ORDER"
    CANCEL_MANAGED_ORDER = "CANCEL_MANAGED_ORDER"


class CommandLifecycle(str, Enum):
    COMMITTED = "COMMITTED"
    DEFERRED = "DEFERRED"
    DISPATCH_READY = "DISPATCH_READY"
    DISPATCHING = "DISPATCHING"
    CONFIRMED_ACCEPTED = "CONFIRMED_ACCEPTED"
    CONFIRMED_REJECTED = "CONFIRMED_REJECTED"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    RECONCILING = "RECONCILING"
    RESOLVED_ACCEPTED = "RESOLVED_ACCEPTED"
    PROVEN_NO_EFFECT = "PROVEN_NO_EFFECT"
    UNRESOLVED = "UNRESOLVED"


class CommandAcknowledgement(str, Enum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


class VenueOrderState(str, Enum):
    OPEN = "OPEN"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"


class RuntimeCrashBoundary(str, Enum):
    INPUT_ADMITTED = "INPUT_ADMITTED"
    CONSEQUENCE_COMPUTED = "CONSEQUENCE_COMPUTED"
    PROJECTION_UPDATED = "PROJECTION_UPDATED"
    OUTBOX_INTENT_WRITTEN = "OUTBOX_INTENT_WRITTEN"
    DISPATCH_ATTEMPTED = "DISPATCH_ATTEMPTED"
    DISPATCH_ACKNOWLEDGED = "DISPATCH_ACKNOWLEDGED"


@dataclass(frozen=True, slots=True)
class IngressCapacityPolicy:
    schema_version: str
    max_items: int
    max_bytes: int
    max_oldest_age: timedelta
    max_persistence_latency: timedelta
    max_freshness: timedelta
    min_disk_headroom_bytes: int

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-ingress-capacity-policy/v1":
            raise ValueError("unsupported ingress capacity policy schema")
        if min(self.max_items, self.max_bytes, self.min_disk_headroom_bytes) <= 0:
            raise ValueError("ingress item, byte, and disk limits must be positive")
        for field_name in ("max_oldest_age", "max_persistence_latency", "max_freshness"):
            value = getattr(self, field_name)
            if value <= timedelta(0):
                raise ValueError(f"{field_name} must be a positive duration")


@dataclass(frozen=True, slots=True)
class BackpressureSnapshot:
    schema_version: str
    pending_items: int
    pending_bytes: int
    oldest_age: timedelta
    persistence_latency: timedelta
    freshness: timedelta
    disk_headroom_bytes: int
    consequence: BackpressureConsequence

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-backpressure-snapshot/v1":
            raise ValueError("unsupported backpressure snapshot schema")
        if min(self.pending_items, self.pending_bytes, self.disk_headroom_bytes) < 0:
            raise ValueError("backpressure counts must be non-negative")
        for field_name in ("oldest_age", "persistence_latency", "freshness"):
            if getattr(self, field_name) < timedelta(0):
                raise ValueError(f"{field_name} cannot be negative")


@dataclass(frozen=True, slots=True)
class IngressAdmissionReceipt:
    schema_version: str
    admitted: bool
    duplicate: bool
    ingress_sequence: int | None
    item_id: str
    committed_at: DomainTime
    backpressure: BackpressureSnapshot

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-ingress-admission-receipt/v1":
            raise ValueError("unsupported ingress admission receipt schema")
        if not self.item_id.startswith("sha256:"):
            raise ValueError("ingress admission receipt requires a deterministic item identity")
        if self.duplicate and self.ingress_sequence is None:
            raise ValueError("duplicate receipts retain the original ingress sequence")
        if self.admitted and self.ingress_sequence is None:
            raise ValueError("admitted receipts require an ingress sequence")


@dataclass(frozen=True, slots=True)
class CommandDispatchObservation:
    schema_version: str
    command_id: str
    managed_order_id: str
    acknowledgement: CommandAcknowledgement
    venue_order_id: str | None
    venue_order_state: VenueOrderState
    observed_at: DomainTime
    reason: str
    attempt_number: int

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-command-dispatch-observation/v1":
            raise ValueError("unsupported dispatch observation schema")
        if not self.command_id.startswith("sha256:") or not self.managed_order_id.startswith("sha256:"):
            raise ValueError("dispatch observations require deterministic command identities")
        if not self.reason:
            raise ValueError("dispatch observations require a reason")
        if self.attempt_number <= 0:
            raise ValueError("dispatch observation attempt number must be positive")
        if self.acknowledgement is CommandAcknowledgement.ACCEPTED and not self.venue_order_id:
            raise ValueError("accepted dispatch observations require a venue order identity")
        if self.acknowledgement is CommandAcknowledgement.REJECTED and self.venue_order_state is not VenueOrderState.REJECTED:
            raise ValueError("rejected dispatch observations must report REJECTED venue state")

    @property
    def observation_id(self) -> str:
        return content_identity("runtime-command-dispatch-observation/v1", self)


@dataclass(frozen=True, slots=True)
class RuntimeIngressItem:
    schema_version: str
    kind: IngressItemKind
    event: CanonicalEvent
    adaptation_observation: AdaptationObservation | None = None
    command_observation: CommandDispatchObservation | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-ingress-item/v1":
            raise ValueError("unsupported runtime ingress item schema")
        if self.kind is IngressItemKind.ADAPTATION_OBSERVATION:
            if self.adaptation_observation is None or self.command_observation is not None:
                raise ValueError("adaptation ingress items must carry exactly one adaptation observation")
            if self.event.schema != self.adaptation_observation.schema_version:
                raise ValueError("adaptation ingress event schema conflicts with observation")
        elif self.command_observation is None or self.adaptation_observation is not None:
            raise ValueError("command acknowledgement items must carry exactly one dispatch observation")

    @property
    def item_id(self) -> str:
        if self.kind is IngressItemKind.ADAPTATION_OBSERVATION:
            assert self.adaptation_observation is not None
            return self.adaptation_observation.observation_id
        assert self.command_observation is not None
        return self.command_observation.observation_id


@dataclass(frozen=True, slots=True)
class ManagedCommandIntent:
    schema_version: str
    environment: str
    command_kind: CommandIntentKind
    causation_id: str
    correlation_id: str
    active_epoch_id: str
    proposed_epoch_id: str | None
    managed_order_id: str
    side: str
    quantity: ExactDecimal
    price: ExactDecimal | None
    order_style: str

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-command-intent/v1":
            raise ValueError("unsupported runtime command intent schema")
        identities = (self.causation_id, self.correlation_id, self.active_epoch_id, self.managed_order_id)
        if any(not value for value in identities):
            raise ValueError("runtime command intent identities are required")
        if not self.managed_order_id.startswith("sha256:"):
            raise ValueError("managed order identity must be deterministic")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("command intent side must be BUY or SELL")
        if self.quantity.kind != "base_quantity" or self.quantity.decimal <= 0:
            raise ValueError("command intent quantity must be a positive base quantity")
        if self.price is not None and (self.price.kind != "price" or self.price.decimal <= 0):
            raise ValueError("command intent price must be a positive exact price when present")
        if not self.order_style:
            raise ValueError("command intent order style is required")

    @property
    def command_id(self) -> str:
        return content_identity("runtime-command-intent/v1", self)


@dataclass(frozen=True, slots=True)
class ManagedCommandState:
    intent: ManagedCommandIntent
    lifecycle: CommandLifecycle
    venue_order_id: str | None
    venue_order_state: VenueOrderState | None
    dispatch_attempts: int
    last_reason: str
    last_event_id: str | None

    def __post_init__(self) -> None:
        if self.dispatch_attempts < 0:
            raise ValueError("dispatch attempts must be non-negative")
        if not self.last_reason:
            raise ValueError("managed command state requires an explanatory reason")
        if self.lifecycle in {
            CommandLifecycle.CONFIRMED_ACCEPTED,
            CommandLifecycle.RESOLVED_ACCEPTED,
        } and not self.venue_order_id:
            raise ValueError("accepted command states require a venue order identity")
        if self.lifecycle is CommandLifecycle.CONFIRMED_REJECTED and self.venue_order_state is not VenueOrderState.REJECTED:
            raise ValueError("rejected command states must retain the rejected venue order state")
        if self.lifecycle is CommandLifecycle.DISPATCHING and self.dispatch_attempts <= 0:
            raise ValueError("dispatching command states require at least one attempt")

    @property
    def command_id(self) -> str:
        return self.intent.command_id

    @property
    def managed_order_id(self) -> str:
        return self.intent.managed_order_id


@dataclass(frozen=True, slots=True)
class RuntimeSeed:
    schema_version: str
    run_id: str
    environment: str
    active_epoch: GridPlanEpoch
    active_epoch_started_at: DomainTime
    last_transition_completed_at: DomainTime | None
    transitions_in_current_day: int
    venue_rules: VenueRuleEvidence
    bootstrap_evidence: BootstrapEvidence
    admission_context: PlanAdmissionContext
    safety: SafetyEvaluation
    inventory_basis: InventoryBasis
    old_orders: tuple[OldEpochOrder, ...]
    late_fill_postings: tuple[LateFillPosting, ...]
    request_submitted: bool
    cancellation_submitted: bool
    reconciliation_complete: bool
    activation_committed: bool
    replacement_order_ids: tuple[str, ...] = ()
    grid_lifecycle: str = "ACTIVE"

    def __post_init__(self) -> None:
        object.__setattr__(self, "old_orders", tuple(self.old_orders))
        object.__setattr__(self, "late_fill_postings", tuple(self.late_fill_postings))
        object.__setattr__(self, "replacement_order_ids", tuple(sorted(self.replacement_order_ids)))
        if self.schema_version != "mode-isolated-runtime-seed/v1":
            raise ValueError("unsupported runtime seed schema")
        if not self.run_id.startswith("sha256:"):
            raise ValueError("runtime seed requires a deterministic run identity")
        if self.transitions_in_current_day < 0:
            raise ValueError("transition count must be non-negative")
        if not self.grid_lifecycle:
            raise ValueError("grid lifecycle is required")

    @property
    def seed_id(self) -> str:
        return content_identity("mode-isolated-runtime-seed/v1", self)

    def transition_facts(self, observation: AdaptationObservation) -> EpochTransitionFacts:
        return EpochTransitionFacts(
            schema_version="epoch-transition-facts/v1",
            decision_time=observation.event_time,
            active_epoch=self.active_epoch,
            active_epoch_started_at=self.active_epoch_started_at,
            last_transition_completed_at=self.last_transition_completed_at,
            transitions_in_current_day=self.transitions_in_current_day,
            observation=observation,
            derivation_causation_id=self.active_epoch.derivation_causation_id,
            venue_rules=self.venue_rules,
            bootstrap_evidence=self.bootstrap_evidence,
            admission_context=self.admission_context,
            safety=self.safety,
            inventory_basis=self.inventory_basis,
            old_orders=self.old_orders,
            late_fill_postings=self.late_fill_postings,
            request_submitted=self.request_submitted,
            cancellation_submitted=self.cancellation_submitted,
            reconciliation_complete=self.reconciliation_complete,
            activation_committed=self.activation_committed,
            replacement_order_ids=self.replacement_order_ids,
            operator_preempted=False,
            restart_boundaries=(),
            transition_requested_at=observation.event_time if self.request_submitted else None,
        )


@dataclass(frozen=True, slots=True)
class RuntimeProjection:
    schema_version: str
    run_id: str
    runtime_phase: RuntimePhase
    grid_lifecycle: str
    safety_posture: SafetyPosture
    decision_readiness: DecisionReadiness
    dispatch_interlock_active: bool
    processing_sequence: int
    active_epoch_id: str
    proposed_epoch_id: str | None
    last_input_id: str | None
    last_transition_fingerprint: str | None
    command_states: tuple[ManagedCommandState, ...]
    replay_fingerprint: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "command_states", tuple(self.command_states))
        if self.schema_version != "mode-isolated-runtime-projection/v1":
            raise ValueError("unsupported runtime projection schema")
        if not self.run_id.startswith("sha256:") or not self.active_epoch_id.startswith("sha256:"):
            raise ValueError("runtime projection identities must be deterministic")
        if self.processing_sequence < 0:
            raise ValueError("runtime processing sequence must be non-negative")
        if self.processing_sequence == 0 and self.last_input_id is not None:
            raise ValueError("initial runtime projection cannot retain a last input")
        if self.processing_sequence > 0 and self.last_input_id is None:
            raise ValueError("processed runtime projections require a last input identity")
        if not self.grid_lifecycle:
            raise ValueError("grid lifecycle is required")
        if not self.replay_fingerprint.startswith("sha256:"):
            raise ValueError("runtime projection replay fingerprint is invalid")

    @classmethod
    def initial(
        cls,
        seed: RuntimeSeed,
        *,
        runtime_phase: RuntimePhase = RuntimePhase.OPERATING,
    ) -> RuntimeProjection:
        readiness = (
            DecisionReadiness.READY
            if runtime_phase is RuntimePhase.OPERATING
            else DecisionReadiness.FROZEN_STARTUP
        )
        dispatch_interlock = runtime_phase is not RuntimePhase.OPERATING
        fingerprint = content_identity(
            "mode-isolated-runtime-history/v1",
            {
                "run_id": seed.run_id,
                "runtime_phase": runtime_phase.value,
                "active_epoch_id": seed.active_epoch.epoch_id,
                "grid_lifecycle": seed.grid_lifecycle,
            },
        )
        return cls(
            schema_version="mode-isolated-runtime-projection/v1",
            run_id=seed.run_id,
            runtime_phase=runtime_phase,
            grid_lifecycle=seed.grid_lifecycle,
            safety_posture=seed.safety.posture,
            decision_readiness=readiness,
            dispatch_interlock_active=dispatch_interlock,
            processing_sequence=0,
            active_epoch_id=seed.active_epoch.epoch_id,
            proposed_epoch_id=None,
            last_input_id=None,
            last_transition_fingerprint=None,
            command_states=(),
            replay_fingerprint=fingerprint,
        )

    @property
    def fingerprint(self) -> str:
        return self.replay_fingerprint


@dataclass(frozen=True, slots=True)
class RuntimeJournalEntry:
    schema_version: str
    processing_sequence: int
    ingress_sequence: int
    item: RuntimeIngressItem
    transition_payload: dict[str, Any] | None
    transition_fingerprint: str | None
    changed_commands: tuple[ManagedCommandState, ...]
    projection: RuntimeProjection
    committed_at: DomainTime
    fingerprint: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "changed_commands", tuple(self.changed_commands))
        if self.schema_version != "mode-isolated-runtime-journal-entry/v1":
            raise ValueError("unsupported runtime journal entry schema")
        if self.processing_sequence <= 0 or self.ingress_sequence <= 0:
            raise ValueError("runtime journal positions must be positive")
        if not self.fingerprint.startswith("sha256:"):
            raise ValueError("runtime journal fingerprint is invalid")


@dataclass(frozen=True, slots=True)
class AdapterDispatchResult:
    schema_version: str
    command_id: str
    transmitted: bool
    ingress_item: RuntimeIngressItem | None
    reason: str

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-adapter-dispatch-result/v1":
            raise ValueError("unsupported adapter dispatch result schema")
        if not self.command_id.startswith("sha256:"):
            raise ValueError("adapter dispatch result requires a deterministic command identity")
        if not self.reason:
            raise ValueError("adapter dispatch result requires a reason")
        if not self.transmitted and self.ingress_item is not None:
            raise ValueError("non-transmitted dispatch results cannot contain a transport acknowledgement")


class ModeAdapter(Protocol):
    environment: str

    def dispatch(
        self,
        command: ManagedCommandIntent,
        *,
        attempt_number: int,
        dispatched_at: DomainTime,
    ) -> AdapterDispatchResult: ...


@dataclass(frozen=True, slots=True)
class FakeVenuePlan:
    acknowledgement: CommandAcknowledgement
    venue_order_state: VenueOrderState
    reason: str
    transmitted: bool = True

    def __post_init__(self) -> None:
        if not self.reason:
            raise ValueError("fake venue plan requires a reason")
        if self.acknowledgement is CommandAcknowledgement.REJECTED and self.venue_order_state is not VenueOrderState.REJECTED:
            raise ValueError("rejected fake venue plans must use the rejected venue order state")


class DeterministicFakeVenueAdapter:
    environment = "fake"

    def __init__(self, plans: dict[CommandIntentKind, FakeVenuePlan] | None = None) -> None:
        self._plans = dict(plans or {})
        self.dispatch_count = 0

    def dispatch(
        self,
        command: ManagedCommandIntent,
        *,
        attempt_number: int,
        dispatched_at: DomainTime,
    ) -> AdapterDispatchResult:
        self.dispatch_count += 1
        plan = self._plans.get(
            command.command_kind,
            FakeVenuePlan(
                acknowledgement=CommandAcknowledgement.ACCEPTED,
                venue_order_state=VenueOrderState.OPEN,
                reason="accepted_by_deterministic_fake_venue",
            ),
        )
        if not plan.transmitted:
            return AdapterDispatchResult(
                schema_version="runtime-adapter-dispatch-result/v1",
                command_id=command.command_id,
                transmitted=True,
                ingress_item=None,
                reason=plan.reason,
            )
        venue_order_id = content_identity(
            "fake-venue-order/v1",
            {
                "command_id": command.command_id,
                "attempt_number": attempt_number,
                "state": plan.venue_order_state.value,
            },
        )
        observation = CommandDispatchObservation(
            schema_version="runtime-command-dispatch-observation/v1",
            command_id=command.command_id,
            managed_order_id=command.managed_order_id,
            acknowledgement=plan.acknowledgement,
            venue_order_id=venue_order_id if plan.acknowledgement is CommandAcknowledgement.ACCEPTED else None,
            venue_order_state=plan.venue_order_state,
            observed_at=dispatched_at,
            reason=plan.reason,
            attempt_number=attempt_number,
        )
        event = CanonicalEvent.create(
            schema=observation.schema_version,
            source=EventSource("fake-venue", self.environment),
            source_event_key=f"{command.command_id}:{attempt_number}",
            source_sequence=attempt_number,
            event_time=observation.observed_at,
            received_time=observation.observed_at,
            correlation_id=command.correlation_id,
            causation_id=command.command_id,
            payload={
                "command_id": observation.command_id,
                "managed_order_id": observation.managed_order_id,
                "acknowledgement": observation.acknowledgement.value,
                "venue_order_id": observation.venue_order_id,
                "venue_order_state": observation.venue_order_state.value,
                "reason": observation.reason,
            },
        )
        return AdapterDispatchResult(
            schema_version="runtime-adapter-dispatch-result/v1",
            command_id=command.command_id,
            transmitted=True,
            ingress_item=RuntimeIngressItem(
                schema_version="runtime-ingress-item/v1",
                kind=IngressItemKind.COMMAND_ACKNOWLEDGEMENT,
                event=event,
                command_observation=observation,
            ),
            reason=plan.reason,
        )


def make_adaptation_ingress_item(
    event: CanonicalEvent,
    observation: AdaptationObservation,
) -> RuntimeIngressItem:
    return RuntimeIngressItem(
        schema_version="runtime-ingress-item/v1",
        kind=IngressItemKind.ADAPTATION_OBSERVATION,
        event=event,
        adaptation_observation=observation,
    )


def managed_order_identity(
    *,
    run_id: str,
    epoch_id: str,
    purpose: str,
    side: str,
) -> str:
    return content_identity(
        "managed-order-identity/v1",
        {
            "run_id": run_id,
            "epoch_id": epoch_id,
            "purpose": purpose,
            "side": side,
        },
    )


def _exact_payload(value: ExactDecimal | None) -> dict[str, str] | None:
    return None if value is None else value.to_payload()


def _parse_exact(payload: dict[str, str] | None) -> ExactDecimal | None:
    if payload is None:
        return None
    return ExactDecimal.parse(str(payload["value"]), kind=str(payload["kind"]))


def _encode_dispatch_observation(value: CommandDispatchObservation) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "command_id": value.command_id,
        "managed_order_id": value.managed_order_id,
        "acknowledgement": value.acknowledgement.value,
        "venue_order_id": value.venue_order_id,
        "venue_order_state": value.venue_order_state.value,
        "observed_at": value.observed_at.identity_payload(),
        "reason": value.reason,
        "attempt_number": value.attempt_number,
    }


def _decode_dispatch_observation(payload: dict[str, Any]) -> CommandDispatchObservation:
    return CommandDispatchObservation(
        schema_version=str(payload["schema_version"]),
        command_id=str(payload["command_id"]),
        managed_order_id=str(payload["managed_order_id"]),
        acknowledgement=CommandAcknowledgement(str(payload["acknowledgement"])),
        venue_order_id=payload["venue_order_id"],
        venue_order_state=VenueOrderState(str(payload["venue_order_state"])),
        observed_at=DomainTime(datetime.fromisoformat(str(payload["observed_at"]).replace("Z", "+00:00"))),
        reason=str(payload["reason"]),
        attempt_number=int(payload["attempt_number"]),
    )


def _encode_ingress_item(value: RuntimeIngressItem) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "kind": value.kind.value,
        "event": JournalCodec._encode_event(value.event),
        "adaptation_observation": (
            JournalCodec._encode_observation(value.adaptation_observation)
            if value.adaptation_observation is not None
            else None
        ),
        "command_observation": (
            _encode_dispatch_observation(value.command_observation)
            if value.command_observation is not None
            else None
        ),
    }


def _decode_ingress_item(payload: dict[str, Any]) -> RuntimeIngressItem:
    return RuntimeIngressItem(
        schema_version=str(payload["schema_version"]),
        kind=IngressItemKind(str(payload["kind"])),
        event=JournalCodec._decode_event(payload["event"]),
        adaptation_observation=(
            JournalCodec._decode_observation(payload["adaptation_observation"])
            if payload["adaptation_observation"] is not None
            else None
        ),
        command_observation=(
            _decode_dispatch_observation(payload["command_observation"])
            if payload["command_observation"] is not None
            else None
        ),
    )


def _encode_intent(value: ManagedCommandIntent) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "environment": value.environment,
        "command_kind": value.command_kind.value,
        "causation_id": value.causation_id,
        "correlation_id": value.correlation_id,
        "active_epoch_id": value.active_epoch_id,
        "proposed_epoch_id": value.proposed_epoch_id,
        "managed_order_id": value.managed_order_id,
        "side": value.side,
        "quantity": value.quantity.to_payload(),
        "price": _exact_payload(value.price),
        "order_style": value.order_style,
    }


def _decode_intent(payload: dict[str, Any]) -> ManagedCommandIntent:
    return ManagedCommandIntent(
        schema_version=str(payload["schema_version"]),
        environment=str(payload["environment"]),
        command_kind=CommandIntentKind(str(payload["command_kind"])),
        causation_id=str(payload["causation_id"]),
        correlation_id=str(payload["correlation_id"]),
        active_epoch_id=str(payload["active_epoch_id"]),
        proposed_epoch_id=payload["proposed_epoch_id"],
        managed_order_id=str(payload["managed_order_id"]),
        side=str(payload["side"]),
        quantity=ExactDecimal.parse(
            str(payload["quantity"]["value"]),
            kind=str(payload["quantity"]["kind"]),
        ),
        price=_parse_exact(payload["price"]),
        order_style=str(payload["order_style"]),
    )


def _encode_command_state(value: ManagedCommandState) -> dict[str, Any]:
    return {
        "intent": _encode_intent(value.intent),
        "lifecycle": value.lifecycle.value,
        "venue_order_id": value.venue_order_id,
        "venue_order_state": value.venue_order_state.value if value.venue_order_state is not None else None,
        "dispatch_attempts": value.dispatch_attempts,
        "last_reason": value.last_reason,
        "last_event_id": value.last_event_id,
    }


def _decode_command_state(payload: dict[str, Any]) -> ManagedCommandState:
    return ManagedCommandState(
        intent=_decode_intent(payload["intent"]),
        lifecycle=CommandLifecycle(str(payload["lifecycle"])),
        venue_order_id=payload["venue_order_id"],
        venue_order_state=(
            VenueOrderState(str(payload["venue_order_state"]))
            if payload["venue_order_state"] is not None
            else None
        ),
        dispatch_attempts=int(payload["dispatch_attempts"]),
        last_reason=str(payload["last_reason"]),
        last_event_id=payload["last_event_id"],
    )


def _encode_projection(value: RuntimeProjection) -> dict[str, Any]:
    return {
        "schema_version": value.schema_version,
        "run_id": value.run_id,
        "runtime_phase": value.runtime_phase.value,
        "grid_lifecycle": value.grid_lifecycle,
        "safety_posture": value.safety_posture.value,
        "decision_readiness": value.decision_readiness.value,
        "dispatch_interlock_active": value.dispatch_interlock_active,
        "processing_sequence": value.processing_sequence,
        "active_epoch_id": value.active_epoch_id,
        "proposed_epoch_id": value.proposed_epoch_id,
        "last_input_id": value.last_input_id,
        "last_transition_fingerprint": value.last_transition_fingerprint,
        "command_states": [_encode_command_state(item) for item in value.command_states],
        "replay_fingerprint": value.replay_fingerprint,
    }


def _decode_projection(payload: dict[str, Any]) -> RuntimeProjection:
    return RuntimeProjection(
        schema_version=str(payload["schema_version"]),
        run_id=str(payload["run_id"]),
        runtime_phase=RuntimePhase(str(payload["runtime_phase"])),
        grid_lifecycle=str(payload["grid_lifecycle"]),
        safety_posture=SafetyPosture(str(payload["safety_posture"])),
        decision_readiness=DecisionReadiness(str(payload["decision_readiness"])),
        dispatch_interlock_active=bool(payload["dispatch_interlock_active"]),
        processing_sequence=int(payload["processing_sequence"]),
        active_epoch_id=str(payload["active_epoch_id"]),
        proposed_epoch_id=payload["proposed_epoch_id"],
        last_input_id=payload["last_input_id"],
        last_transition_fingerprint=payload["last_transition_fingerprint"],
        command_states=tuple(_decode_command_state(item) for item in payload["command_states"]),
        replay_fingerprint=str(payload["replay_fingerprint"]),
    )


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _readiness_for(
    phase: RuntimePhase,
    posture: SafetyPosture,
    commands: tuple[ManagedCommandState, ...],
    *,
    dispatch_interlock_active: bool,
) -> DecisionReadiness:
    if phase is not RuntimePhase.OPERATING:
        return DecisionReadiness.FROZEN_STARTUP
    if dispatch_interlock_active or posture is SafetyPosture.FROZEN:
        return DecisionReadiness.DISPATCH_INTERLOCK
    if any(
        command.lifecycle in {
            CommandLifecycle.OUTCOME_UNKNOWN,
            CommandLifecycle.RECONCILING,
            CommandLifecycle.UNRESOLVED,
        }
        for command in commands
    ):
        return DecisionReadiness.OUTCOME_UNKNOWN
    if any(
        command.lifecycle in {
            CommandLifecycle.COMMITTED,
            CommandLifecycle.DEFERRED,
            CommandLifecycle.DISPATCH_READY,
            CommandLifecycle.DISPATCHING,
        }
        for command in commands
    ):
        return DecisionReadiness.WAITING_COMMAND
    return DecisionReadiness.READY


def _replace_command(
    commands: tuple[ManagedCommandState, ...],
    command_id: str,
    replacement: ManagedCommandState,
) -> tuple[ManagedCommandState, ...]:
    items = list(commands)
    for index, command in enumerate(items):
        if command.command_id == command_id:
            items[index] = replacement
            return tuple(items)
    raise RuntimeError(f"runtime command {command_id} does not exist")


def _derive_command_intents(
    seed: RuntimeSeed,
    evaluation: EpochTransitionEvaluation,
    existing: tuple[ManagedCommandState, ...],
) -> tuple[ManagedCommandIntent, ...]:
    existing_ids = {command.command_id for command in existing}
    intents: list[ManagedCommandIntent] = []
    activation = evaluation.replacement_activation
    if (
        evaluation.current_phase is TransitionPhase.BOOTSTRAPPING
        and activation is not None
        and activation.bootstrap_obligation is not None
        and evaluation.proposed_epoch is not None
    ):
        managed_order_id = managed_order_identity(
            run_id=seed.run_id,
            epoch_id=evaluation.proposed_epoch.epoch_id,
            purpose="bootstrap",
            side="BUY",
        )
        intent = ManagedCommandIntent(
            schema_version="runtime-command-intent/v1",
            environment=seed.environment,
            command_kind=CommandIntentKind.BOOTSTRAP_BUY,
            causation_id=evaluation.decision.decision_id,
            correlation_id=evaluation.decision.observation_id,
            active_epoch_id=evaluation.active_epoch_id,
            proposed_epoch_id=evaluation.proposed_epoch.epoch_id,
            managed_order_id=managed_order_id,
            side="BUY",
            quantity=activation.bootstrap_obligation.gross_base_required,
            price=evaluation.proposed_epoch.plan.reference_price,
            order_style="BOOTSTRAP_AGGRESSIVE_LIMIT",
        )
        if intent.command_id not in existing_ids:
            intents.append(intent)
    return tuple(intents)


def apply_ingress_item(
    *,
    seed: RuntimeSeed,
    prior_projection: RuntimeProjection,
    ingress_sequence: int,
    item: RuntimeIngressItem,
    committed_at: DomainTime,
    runtime_phase: RuntimePhase | None = None,
    dispatch_interlock_active: bool | None = None,
) -> RuntimeJournalEntry:
    processing_sequence = prior_projection.processing_sequence + 1
    next_phase = prior_projection.runtime_phase if runtime_phase is None else runtime_phase
    next_interlock = (
        prior_projection.dispatch_interlock_active
        if dispatch_interlock_active is None
        else dispatch_interlock_active
    )
    transition_payload: dict[str, Any] | None = None
    transition_fingerprint: str | None = None
    changed_commands: tuple[ManagedCommandState, ...]
    command_states = prior_projection.command_states
    safety_posture = prior_projection.safety_posture
    proposed_epoch_id = prior_projection.proposed_epoch_id

    if item.kind is IngressItemKind.ADAPTATION_OBSERVATION:
        assert item.adaptation_observation is not None
        evaluation = evaluate_epoch_transition(seed.transition_facts(item.adaptation_observation))
        transition_payload = evaluation.to_payload()
        transition_fingerprint = evaluation.fingerprint
        safety_posture = evaluation.posture
        proposed_epoch_id = evaluation.proposed_epoch_id
        changed_commands = tuple(
            ManagedCommandState(
                intent=intent,
                lifecycle=(
                    CommandLifecycle.DISPATCH_READY
                    if next_phase is RuntimePhase.OPERATING and not next_interlock
                    else CommandLifecycle.COMMITTED
                ),
                venue_order_id=None,
                venue_order_state=None,
                dispatch_attempts=0,
                last_reason="command_intent_committed_before_dispatch",
                last_event_id=item.event.event_id,
            )
            for intent in _derive_command_intents(seed, evaluation, command_states)
        )
        command_states = tuple([*command_states, *changed_commands])
    else:
        assert item.command_observation is not None
        observation = item.command_observation
        current = next(
            (command for command in command_states if command.command_id == observation.command_id),
            None,
        )
        if current is None:
            raise RuntimeError(f"runtime command acknowledgement references unknown command {observation.command_id}")
        lifecycle = (
            CommandLifecycle.CONFIRMED_ACCEPTED
            if observation.acknowledgement is CommandAcknowledgement.ACCEPTED
            else CommandLifecycle.CONFIRMED_REJECTED
        )
        changed = ManagedCommandState(
            intent=current.intent,
            lifecycle=lifecycle,
            venue_order_id=observation.venue_order_id,
            venue_order_state=observation.venue_order_state,
            dispatch_attempts=max(current.dispatch_attempts, observation.attempt_number),
            last_reason=observation.reason,
            last_event_id=item.event.event_id,
        )
        changed_commands = (changed,)
        command_states = _replace_command(command_states, observation.command_id, changed)

    readiness = _readiness_for(
        next_phase,
        safety_posture,
        command_states,
        dispatch_interlock_active=next_interlock,
    )
    projection = RuntimeProjection(
        schema_version="mode-isolated-runtime-projection/v1",
        run_id=seed.run_id,
        runtime_phase=next_phase,
        grid_lifecycle=seed.grid_lifecycle,
        safety_posture=safety_posture,
        decision_readiness=readiness,
        dispatch_interlock_active=next_interlock,
        processing_sequence=processing_sequence,
        active_epoch_id=seed.active_epoch.epoch_id,
        proposed_epoch_id=proposed_epoch_id,
        last_input_id=item.item_id,
        last_transition_fingerprint=transition_fingerprint or prior_projection.last_transition_fingerprint,
        command_states=command_states,
        replay_fingerprint=content_identity(
            "mode-isolated-runtime-history/v1",
            {
                "prior_fingerprint": prior_projection.fingerprint,
                "processing_sequence": processing_sequence,
                "ingress_sequence": ingress_sequence,
                "item_id": item.item_id,
                "transition_fingerprint": transition_fingerprint,
                "commands": [command.command_id for command in command_states],
                "runtime_phase": next_phase.value,
                "dispatch_interlock_active": next_interlock,
            },
        ),
    )
    fingerprint = content_identity(
        "mode-isolated-runtime-journal-entry/v1",
        {
            "prior_fingerprint": prior_projection.fingerprint,
            "processing_sequence": processing_sequence,
            "ingress_sequence": ingress_sequence,
            "item": item,
            "projection_fingerprint": projection.fingerprint,
            "committed_at": committed_at,
        },
    )
    return RuntimeJournalEntry(
        schema_version="mode-isolated-runtime-journal-entry/v1",
        processing_sequence=processing_sequence,
        ingress_sequence=ingress_sequence,
        item=item,
        transition_payload=transition_payload,
        transition_fingerprint=transition_fingerprint,
        changed_commands=changed_commands,
        projection=projection,
        committed_at=committed_at,
        fingerprint=fingerprint,
    )


class SQLiteModeIsolatedRuntime:
    def __init__(
        self,
        path: str | Path,
        *,
        seed: RuntimeSeed,
        ingress_policy: IngressCapacityPolicy,
    ) -> None:
        self._path = Path(path)
        self._seed = seed
        self._ingress_policy = ingress_policy
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runtime_metadata (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    seed_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    environment TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_ingress (
                    ingress_sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id TEXT NOT NULL UNIQUE,
                    source_system TEXT NOT NULL,
                    source_stream TEXT NOT NULL,
                    source_event_key TEXT NOT NULL,
                    admitted_at TEXT NOT NULL,
                    item_json TEXT NOT NULL,
                    item_bytes INTEGER NOT NULL,
                    processed INTEGER NOT NULL DEFAULT 0,
                    processing_sequence INTEGER UNIQUE
                );
                CREATE UNIQUE INDEX IF NOT EXISTS runtime_ingress_source_idx
                ON runtime_ingress (source_system, source_stream, source_event_key);
                CREATE TABLE IF NOT EXISTS runtime_journal (
                    processing_sequence INTEGER PRIMARY KEY,
                    ingress_sequence INTEGER NOT NULL UNIQUE,
                    item_json TEXT NOT NULL,
                    transition_json TEXT,
                    transition_fingerprint TEXT,
                    changed_command_ids_json TEXT NOT NULL,
                    projection_json TEXT NOT NULL,
                    projection_fingerprint TEXT NOT NULL,
                    committed_at TEXT NOT NULL,
                    journal_fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_outbox (
                    command_id TEXT PRIMARY KEY,
                    processing_sequence INTEGER NOT NULL,
                    intent_json TEXT NOT NULL,
                    lifecycle TEXT NOT NULL,
                    venue_order_id TEXT,
                    venue_order_state TEXT,
                    dispatch_attempts INTEGER NOT NULL,
                    last_reason TEXT NOT NULL,
                    last_event_id TEXT
                );
                CREATE TABLE IF NOT EXISTS runtime_projection (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    projection_json TEXT NOT NULL,
                    projection_fingerprint TEXT NOT NULL
                );
                """
            )
            metadata = connection.execute(
                "SELECT seed_id, run_id, environment FROM runtime_metadata WHERE singleton = 1"
            ).fetchone()
            expected = (self._seed.seed_id, self._seed.run_id, self._seed.environment)
            if metadata is None:
                connection.execute(
                    "INSERT INTO runtime_metadata VALUES (1, ?, ?, ?)",
                    expected,
                )
            elif tuple(metadata) != expected:
                raise ValueError("runtime seed identity does not match the existing isolated store")
            initial = RuntimeProjection.initial(self._seed)
            connection.execute(
                """
                INSERT OR IGNORE INTO runtime_projection (singleton, projection_json, projection_fingerprint)
                VALUES (1, ?, ?)
                """,
                (_json(_encode_projection(initial)), initial.fingerprint),
            )

    def projection(self) -> RuntimeProjection:
        with self._connect() as connection:
            return self._projection(connection)

    @staticmethod
    def _projection(connection: sqlite3.Connection) -> RuntimeProjection:
        row = connection.execute(
            "SELECT projection_json FROM runtime_projection WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise RuntimeError("runtime projection is not initialized")
        return _decode_projection(json.loads(row[0]))

    @staticmethod
    def _write_projection(
        connection: sqlite3.Connection,
        projection: RuntimeProjection,
    ) -> None:
        connection.execute(
            """
            UPDATE runtime_projection
            SET projection_json = ?, projection_fingerprint = ?
            WHERE singleton = 1
            """,
            (_json(_encode_projection(projection)), projection.fingerprint),
        )

    def command_states(self) -> tuple[ManagedCommandState, ...]:
        return self.projection().command_states

    def pending_ingress(self) -> tuple[RuntimeIngressItem, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT item_json FROM runtime_ingress
                WHERE processed = 0
                ORDER BY ingress_sequence
                """
            ).fetchall()
        return tuple(_decode_ingress_item(json.loads(row[0])) for row in rows)

    def _backpressure_snapshot(
        self,
        connection: sqlite3.Connection,
        *,
        candidate_bytes: int,
        candidate_received_at: DomainTime,
        candidate_event_time: DomainTime,
        committed_at: DomainTime,
    ) -> BackpressureSnapshot:
        row = connection.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(item_bytes), 0), MIN(admitted_at)
            FROM runtime_ingress
            WHERE processed = 0
            """
        ).fetchone()
        pending_items = int(row[0]) + 1
        pending_bytes = int(row[1]) + candidate_bytes
        oldest_age = timedelta(0)
        if row[2] is not None:
            admitted_oldest = datetime.fromisoformat(str(row[2]).replace("Z", "+00:00"))
            oldest_age = max(committed_at.value - admitted_oldest, timedelta(0))
        persistence_latency = max(committed_at.value - candidate_received_at.value, timedelta(0))
        freshness = max(committed_at.value - candidate_event_time.value, timedelta(0))
        headroom = shutil.disk_usage(self._path.parent).free
        soft_items = pending_items >= max(int(self._ingress_policy.max_items * 0.8), 1)
        soft_bytes = pending_bytes >= max(int(self._ingress_policy.max_bytes * 0.8), 1)
        consequence = BackpressureConsequence.ACCEPT
        if headroom < self._ingress_policy.min_disk_headroom_bytes:
            consequence = BackpressureConsequence.FREEZE_RUNTIME
        elif oldest_age > self._ingress_policy.max_oldest_age:
            consequence = BackpressureConsequence.FREEZE_RUNTIME
        elif persistence_latency > self._ingress_policy.max_persistence_latency:
            consequence = BackpressureConsequence.FREEZE_RUNTIME
        elif freshness > self._ingress_policy.max_freshness:
            consequence = BackpressureConsequence.FREEZE_RUNTIME
        elif pending_items > self._ingress_policy.max_items or pending_bytes > self._ingress_policy.max_bytes:
            consequence = BackpressureConsequence.DECLARE_GAP
        elif soft_items or soft_bytes:
            consequence = BackpressureConsequence.THROTTLE_NON_CRITICAL
        return BackpressureSnapshot(
            schema_version="runtime-backpressure-snapshot/v1",
            pending_items=pending_items,
            pending_bytes=pending_bytes,
            oldest_age=oldest_age,
            persistence_latency=persistence_latency,
            freshness=freshness,
            disk_headroom_bytes=headroom,
            consequence=consequence,
        )

    def admit_transport_observation(
        self,
        item: RuntimeIngressItem,
        *,
        committed_at: DomainTime,
    ) -> IngressAdmissionReceipt:
        item_json = _json(_encode_ingress_item(item))
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT ingress_sequence FROM runtime_ingress WHERE item_id = ?",
                (item.item_id,),
            ).fetchone()
            if existing is not None:
                snapshot = self._backpressure_snapshot(
                    connection,
                    candidate_bytes=0,
                    candidate_received_at=item.event.received_time,
                    candidate_event_time=item.event.event_time,
                    committed_at=committed_at,
                )
                connection.commit()
                return IngressAdmissionReceipt(
                    schema_version="runtime-ingress-admission-receipt/v1",
                    admitted=False,
                    duplicate=True,
                    ingress_sequence=int(existing[0]),
                    item_id=item.item_id,
                    committed_at=committed_at,
                    backpressure=snapshot,
                )
            snapshot = self._backpressure_snapshot(
                connection,
                candidate_bytes=len(item_json.encode("utf-8")),
                candidate_received_at=item.event.received_time,
                candidate_event_time=item.event.event_time,
                committed_at=committed_at,
            )
            if snapshot.consequence in {
                BackpressureConsequence.DECLARE_GAP,
                BackpressureConsequence.FREEZE_RUNTIME,
            }:
                connection.commit()
                return IngressAdmissionReceipt(
                    schema_version="runtime-ingress-admission-receipt/v1",
                    admitted=False,
                    duplicate=False,
                    ingress_sequence=None,
                    item_id=item.item_id,
                    committed_at=committed_at,
                    backpressure=snapshot,
                )
            cursor = connection.execute(
                """
                INSERT INTO runtime_ingress (
                    item_id, source_system, source_stream, source_event_key,
                    admitted_at, item_json, item_bytes
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.item_id,
                    item.event.source.system,
                    item.event.source.stream,
                    item.event.source_event_key,
                    committed_at.identity_payload(),
                    item_json,
                    len(item_json.encode("utf-8")),
                ),
            )
            connection.commit()
            return IngressAdmissionReceipt(
                schema_version="runtime-ingress-admission-receipt/v1",
                admitted=True,
                duplicate=False,
                ingress_sequence=int(cursor.lastrowid),
                item_id=item.item_id,
                committed_at=committed_at,
                backpressure=snapshot,
            )
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def process_next(
        self,
        *,
        committed_at: DomainTime,
        crash_after: RuntimeCrashBoundary | None = None,
        runtime_phase: RuntimePhase | None = None,
        dispatch_interlock_active: bool | None = None,
    ) -> RuntimeJournalEntry | None:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT ingress_sequence, item_json
                FROM runtime_ingress
                WHERE processed = 0
                ORDER BY ingress_sequence
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            ingress_sequence = int(row[0])
            item = _decode_ingress_item(json.loads(row[1]))
            prior = self._projection(connection)
            entry = apply_ingress_item(
                seed=self._seed,
                prior_projection=prior,
                ingress_sequence=ingress_sequence,
                item=item,
                committed_at=committed_at,
                runtime_phase=runtime_phase,
                dispatch_interlock_active=dispatch_interlock_active,
            )
            if crash_after is RuntimeCrashBoundary.CONSEQUENCE_COMPUTED:
                raise RuntimeError(f"injected crash after {crash_after.value}")
            projection_json = _json(_encode_projection(entry.projection))
            self._write_projection(connection, entry.projection)
            if crash_after is RuntimeCrashBoundary.PROJECTION_UPDATED:
                raise RuntimeError(f"injected crash after {crash_after.value}")
            for command in entry.changed_commands:
                connection.execute(
                    """
                    INSERT OR REPLACE INTO runtime_outbox (
                        command_id, processing_sequence, intent_json, lifecycle,
                        venue_order_id, venue_order_state, dispatch_attempts,
                        last_reason, last_event_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        command.command_id,
                        entry.processing_sequence,
                        _json(_encode_intent(command.intent)),
                        command.lifecycle.value,
                        command.venue_order_id,
                        command.venue_order_state.value if command.venue_order_state is not None else None,
                        command.dispatch_attempts,
                        command.last_reason,
                        command.last_event_id,
                    ),
                )
            if crash_after is RuntimeCrashBoundary.OUTBOX_INTENT_WRITTEN:
                raise RuntimeError(f"injected crash after {crash_after.value}")
            connection.execute(
                """
                INSERT INTO runtime_journal (
                    processing_sequence, ingress_sequence, item_json, transition_json,
                    transition_fingerprint, changed_command_ids_json, projection_json,
                    projection_fingerprint, committed_at, journal_fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.processing_sequence,
                    entry.ingress_sequence,
                    _json(_encode_ingress_item(entry.item)),
                    _json(entry.transition_payload) if entry.transition_payload is not None else None,
                    entry.transition_fingerprint,
                    _json({"command_ids": [command.command_id for command in entry.changed_commands]}),
                    projection_json,
                    entry.projection.fingerprint,
                    committed_at.identity_payload(),
                    entry.fingerprint,
                ),
            )
            connection.execute(
                """
                UPDATE runtime_ingress
                SET processed = 1, processing_sequence = ?
                WHERE ingress_sequence = ?
                """,
                (entry.processing_sequence, ingress_sequence),
            )
            connection.commit()
            return entry
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def dispatch_next(
        self,
        adapter: ModeAdapter,
        *,
        dispatched_at: DomainTime,
        crash_after: RuntimeCrashBoundary | None = None,
    ) -> RuntimeIngressItem | None:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT command_id, intent_json, dispatch_attempts
                FROM runtime_outbox
                WHERE lifecycle = ?
                ORDER BY processing_sequence, command_id
                LIMIT 1
                """,
                (CommandLifecycle.DISPATCH_READY.value,),
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            command_id = str(row[0])
            intent = _decode_intent(json.loads(row[1]))
            attempt_number = int(row[2]) + 1
            projection = self._projection(connection)
            current = next(
                command for command in projection.command_states if command.command_id == command_id
            )
            dispatching = ManagedCommandState(
                intent=current.intent,
                lifecycle=CommandLifecycle.DISPATCHING,
                venue_order_id=current.venue_order_id,
                venue_order_state=current.venue_order_state,
                dispatch_attempts=attempt_number,
                last_reason="dispatch_attempt_recorded",
                last_event_id=current.last_event_id,
            )
            connection.execute(
                """
                UPDATE runtime_outbox
                SET lifecycle = ?, dispatch_attempts = ?, last_reason = ?
                WHERE command_id = ?
                """,
                (
                    CommandLifecycle.DISPATCHING.value,
                    attempt_number,
                    "dispatch_attempt_recorded",
                    command_id,
                ),
            )
            self._write_projection(
                connection,
                RuntimeProjection(
                    schema_version=projection.schema_version,
                    run_id=projection.run_id,
                    runtime_phase=projection.runtime_phase,
                    grid_lifecycle=projection.grid_lifecycle,
                    safety_posture=projection.safety_posture,
                    decision_readiness=_readiness_for(
                        projection.runtime_phase,
                        projection.safety_posture,
                        _replace_command(
                            projection.command_states,
                            command_id,
                            dispatching,
                        ),
                        dispatch_interlock_active=projection.dispatch_interlock_active,
                    ),
                    dispatch_interlock_active=projection.dispatch_interlock_active,
                    processing_sequence=projection.processing_sequence,
                    active_epoch_id=projection.active_epoch_id,
                    proposed_epoch_id=projection.proposed_epoch_id,
                    last_input_id=projection.last_input_id,
                    last_transition_fingerprint=projection.last_transition_fingerprint,
                    command_states=_replace_command(
                        projection.command_states,
                        command_id,
                        dispatching,
                    ),
                    replay_fingerprint=content_identity(
                        "mode-isolated-runtime-history/v1",
                        {
                            "prior_fingerprint": projection.fingerprint,
                            "command_id": command_id,
                            "lifecycle": CommandLifecycle.DISPATCHING.value,
                            "attempt_number": attempt_number,
                        },
                    ),
                ),
            )
            connection.commit()
        finally:
            connection.close()
        if crash_after is RuntimeCrashBoundary.DISPATCH_ATTEMPTED:
            raise RuntimeError(f"injected crash after {crash_after.value}")
        result = adapter.dispatch(intent, attempt_number=attempt_number, dispatched_at=dispatched_at)
        if result.ingress_item is None:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                projection = self._projection(connection)
                unknown = ManagedCommandState(
                    intent=intent,
                    lifecycle=CommandLifecycle.OUTCOME_UNKNOWN,
                    venue_order_id=None,
                    venue_order_state=VenueOrderState.UNKNOWN,
                    dispatch_attempts=attempt_number,
                    last_reason=result.reason,
                    last_event_id=None,
                )
                connection.execute(
                    """
                    UPDATE runtime_outbox
                    SET lifecycle = ?, venue_order_state = ?, last_reason = ?
                    WHERE command_id = ?
                    """,
                    (
                        CommandLifecycle.OUTCOME_UNKNOWN.value,
                        VenueOrderState.UNKNOWN.value,
                        result.reason,
                        command_id,
                    ),
                )
                self._write_projection(
                    connection,
                    RuntimeProjection(
                        schema_version=projection.schema_version,
                        run_id=projection.run_id,
                        runtime_phase=projection.runtime_phase,
                        grid_lifecycle=projection.grid_lifecycle,
                        safety_posture=projection.safety_posture,
                        decision_readiness=_readiness_for(
                            projection.runtime_phase,
                            projection.safety_posture,
                            _replace_command(projection.command_states, command_id, unknown),
                            dispatch_interlock_active=projection.dispatch_interlock_active,
                        ),
                        dispatch_interlock_active=projection.dispatch_interlock_active,
                        processing_sequence=projection.processing_sequence,
                        active_epoch_id=projection.active_epoch_id,
                        proposed_epoch_id=projection.proposed_epoch_id,
                        last_input_id=projection.last_input_id,
                        last_transition_fingerprint=projection.last_transition_fingerprint,
                        command_states=_replace_command(projection.command_states, command_id, unknown),
                        replay_fingerprint=content_identity(
                            "mode-isolated-runtime-history/v1",
                            {
                                "prior_fingerprint": projection.fingerprint,
                                "command_id": command_id,
                                "lifecycle": CommandLifecycle.OUTCOME_UNKNOWN.value,
                                "reason": result.reason,
                            },
                        ),
                    ),
                )
                connection.commit()
            return None
        return result.ingress_item

    def recover(self, *, recovered_at: DomainTime) -> RuntimeProjection:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            projection = self._projection(connection)
            replacements: dict[str, ManagedCommandState] = {}
            for command in projection.command_states:
                if command.lifecycle is CommandLifecycle.DISPATCHING:
                    replacements[command.command_id] = ManagedCommandState(
                        intent=command.intent,
                        lifecycle=CommandLifecycle.OUTCOME_UNKNOWN,
                        venue_order_id=command.venue_order_id,
                        venue_order_state=VenueOrderState.UNKNOWN,
                        dispatch_attempts=max(command.dispatch_attempts, 1),
                        last_reason="restart_after_dispatch_attempt",
                        last_event_id=command.last_event_id,
                    )
            connection.execute(
                """
                UPDATE runtime_outbox
                SET lifecycle = ?, venue_order_state = ?, last_reason = ?
                WHERE lifecycle = ?
                """,
                (
                    CommandLifecycle.OUTCOME_UNKNOWN.value,
                    VenueOrderState.UNKNOWN.value,
                    "restart_after_dispatch_attempt",
                    CommandLifecycle.DISPATCHING.value,
                ),
            )
            if replacements:
                updated_commands = tuple(
                    replacements.get(command.command_id, command)
                    for command in projection.command_states
                )
                self._write_projection(
                    connection,
                    RuntimeProjection(
                        schema_version=projection.schema_version,
                        run_id=projection.run_id,
                        runtime_phase=projection.runtime_phase,
                        grid_lifecycle=projection.grid_lifecycle,
                        safety_posture=projection.safety_posture,
                        decision_readiness=_readiness_for(
                            projection.runtime_phase,
                            projection.safety_posture,
                            updated_commands,
                            dispatch_interlock_active=projection.dispatch_interlock_active,
                        ),
                        dispatch_interlock_active=projection.dispatch_interlock_active,
                        processing_sequence=projection.processing_sequence,
                        active_epoch_id=projection.active_epoch_id,
                        proposed_epoch_id=projection.proposed_epoch_id,
                        last_input_id=projection.last_input_id,
                        last_transition_fingerprint=projection.last_transition_fingerprint,
                        command_states=updated_commands,
                        replay_fingerprint=content_identity(
                            "mode-isolated-runtime-history/v1",
                            {
                                "prior_fingerprint": projection.fingerprint,
                                "restart_promoted_unknown": sorted(replacements),
                            },
                        ),
                    ),
                )
            connection.commit()
        finally:
            connection.close()
        while True:
            entry = self.process_next(
                committed_at=recovered_at,
                runtime_phase=RuntimePhase.FROZEN_READY,
                dispatch_interlock_active=True,
            )
            if entry is None:
                break
        projection = self.projection()
        final = RuntimeProjection(
            schema_version=projection.schema_version,
            run_id=projection.run_id,
            runtime_phase=RuntimePhase.FROZEN_READY,
            grid_lifecycle=projection.grid_lifecycle,
            safety_posture=projection.safety_posture,
            decision_readiness=_readiness_for(
                RuntimePhase.FROZEN_READY,
                projection.safety_posture,
                projection.command_states,
                dispatch_interlock_active=True,
            ),
            dispatch_interlock_active=True,
            processing_sequence=projection.processing_sequence,
            active_epoch_id=projection.active_epoch_id,
            proposed_epoch_id=projection.proposed_epoch_id,
            last_input_id=projection.last_input_id,
            last_transition_fingerprint=projection.last_transition_fingerprint,
            command_states=projection.command_states,
            replay_fingerprint=content_identity(
                "mode-isolated-runtime-history/v1",
                {
                    "prior_fingerprint": projection.fingerprint,
                    "recovered_at": recovered_at,
                    "runtime_phase": RuntimePhase.FROZEN_READY.value,
                    "dispatch_interlock_active": True,
                },
            ),
        )
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE runtime_projection
                SET projection_json = ?, projection_fingerprint = ?
                WHERE singleton = 1
                """,
                (_json(_encode_projection(final)), final.fingerprint),
            )
            connection.commit()
        return final

    def rebuild_projection(self) -> RuntimeProjection:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT processing_sequence, projection_json
                FROM runtime_journal
                ORDER BY processing_sequence
                """
            ).fetchall()
            current = self._projection(connection)
            outbox_rows = connection.execute(
                """
                SELECT intent_json, lifecycle, venue_order_id, venue_order_state,
                       dispatch_attempts, last_reason, last_event_id
                FROM runtime_outbox
                ORDER BY command_id
                """
            ).fetchall()
        expected_sequence = 1
        for processing_sequence, projection_json in rows:
            if int(processing_sequence) != expected_sequence:
                raise RuntimeError("runtime journal processing positions are not contiguous")
            persisted = _decode_projection(json.loads(projection_json))
            if persisted.processing_sequence != expected_sequence:
                raise RuntimeError("runtime journal projection sequence is inconsistent")
            expected_sequence += 1
        outbox_states = tuple(
            ManagedCommandState(
                intent=_decode_intent(json.loads(intent_json)),
                lifecycle=CommandLifecycle(str(lifecycle)),
                venue_order_id=venue_order_id,
                venue_order_state=(
                    VenueOrderState(str(venue_order_state))
                    if venue_order_state is not None
                    else None
                ),
                dispatch_attempts=int(dispatch_attempts),
                last_reason=str(last_reason),
                last_event_id=last_event_id,
            )
            for (
                intent_json,
                lifecycle,
                venue_order_id,
                venue_order_state,
                dispatch_attempts,
                last_reason,
                last_event_id,
            ) in outbox_rows
        )
        if set(command.command_id for command in current.command_states) != {
            command.command_id for command in outbox_states
        }:
            raise RuntimeError("runtime projection command identities diverged from the outbox")
        if current.command_states != outbox_states:
            raise RuntimeError("runtime projection command states diverged from the outbox")
        if rows and _decode_projection(json.loads(rows[-1][1])).processing_sequence != current.processing_sequence:
            raise RuntimeError("runtime projection processing sequence diverged from the journal")
        return current
