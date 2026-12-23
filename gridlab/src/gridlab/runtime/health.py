"""Ticket 23 — explain runtime health, incidents, and alerts.

This module is additive, read-only diagnostics built directly on top of the
Ticket 21/22 mode-isolated runtime's own durable evidence
(`RuntimeProjection`, `BackpressureSnapshot`, `SafetyEvaluation`). It is
deliberately *not* a second logging/telemetry system: every health signal and
incident here is a pure derivation from facts the runtime already computed
and persisted, so it can never disagree with, weaken, or duplicate canonical
runtime/safety state.

Building blocks, matching this ticket's acceptance criteria one-to-one:

- `DiagnosticRecord` / `redact_diagnostic_payload` — secret-safe structured
  diagnostics carrying stable identities.
- `HealthDimension` / `RuntimeHealthReport` / `evaluate_runtime_health` —
  separate liveness, readiness, freshness, safety, reconciliation,
  protection, storage, and external-alert health dimensions.
- `RootConditionIncident` / `IncidentRegistry` — one deterministic incident
  per root condition, updated (not duplicated) by repeated occurrences.
- `NotificationDispatcher` / `ExternalDeadManMonitor` — best-effort external
  notification with retry/dedup/repeat/escalation, structurally unable to
  feed back into canonical incident/health state.
- `DiagnosticRetentionPolicy` / `DiagnosticRing` — bounded local diagnostic
  rotation and metric-cardinality limits.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from enum import Enum
import re
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from typing import Any, Mapping, Protocol

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import EvidenceCondition, SafetyEvaluation, SafetyPosture
from gridlab.runtime.isolated import (
    BackpressureConsequence,
    BackpressureSnapshot,
    CommandLifecycle,
    DecisionReadiness,
    IngressCapacityPolicy,
    RuntimePhase,
    RuntimeProjection,
)

# ---------------------------------------------------------------------------
# Secret-safe structured diagnostics
# ---------------------------------------------------------------------------

#: Approved top-level diagnostic field names. Anything outside this allowlist
#: is refused (fail-closed) rather than silently admitted, regardless of
#: whether it also happens to look secret-like.
DIAGNOSTIC_APPROVED_FIELDS = frozenset(
    {
        "reason",
        "consequence",
        "runtime_phase",
        "decision_readiness",
        "safety_posture",
        "dispatch_interlock_active",
        "operator_paused",
        "operator_emergency_latched",
        "pending_items",
        "pending_bytes",
        "oldest_age_seconds",
        "persistence_latency_seconds",
        "freshness_seconds",
        "disk_headroom_bytes",
        "clock_offset_seconds",
        "scheduling_delay_seconds",
        "round_trip_latency_seconds",
        "authenticated_timestamp_rejected",
        "reconciliation_state",
        "unresolved_command_count",
        "occurrence_count",
        "root_condition",
        "external_alert_reachable",
        "heartbeat_overdue",
    }
)

# Keys matching any of these substrings (case-insensitive) are always
# redacted, even if a caller mistakenly added them to the approved-field
# allowlist above: the recursive redaction pass is defense-in-depth, not a
# replacement for the allowlist.
_SECRET_KEY_MARKERS = (
    "secret",
    "credential",
    "token",
    "signature",
    "signed",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "password",
    "private_key",
    "x-mbx-apikey",
)

# Canary patterns for secret-shaped *values* that can leak through an
# otherwise innocuous-looking field (for example a "reason" string that
# accidentally embeds a bearer token or a long hex/base64 fragment).
_CANARY_VALUE_PATTERN = re.compile(
    r"(?i)(bearer\s+[a-z0-9._-]{10,}|[a-f0-9]{32,}|[a-z0-9+/]{40,}={0,2})"
)

_REDACTED = "[REDACTED]"


def _looks_secret_key(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in _SECRET_KEY_MARKERS)


def redact_diagnostic_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Recursively redact credential/token/signature-shaped keys and values.

    Applies to arbitrarily nested dicts/lists so a secret cannot reach a sink
    by being buried inside a nested structure under an innocuous key name.
    """

    def _redact(value: Any) -> Any:
        if isinstance(value, Mapping):
            result: dict[str, Any] = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    raise TypeError("diagnostic payload keys must be strings")
                result[key] = _REDACTED if _looks_secret_key(key) else _redact(item)
            return result
        if isinstance(value, (list, tuple)):
            return [_redact(item) for item in value]
        if isinstance(value, str) and _CANARY_VALUE_PATTERN.search(value):
            return _REDACTED
        return value

    if not isinstance(payload, Mapping):
        raise TypeError("diagnostic payload must be a mapping")
    return _redact(dict(payload))


class HealthDimension(str, Enum):
    LIVENESS = "LIVENESS"
    SERVICE_READINESS = "SERVICE_READINESS"
    DECISION_READINESS = "DECISION_READINESS"
    EVIDENCE_FRESHNESS = "EVIDENCE_FRESHNESS"
    SAFETY_POSTURE = "SAFETY_POSTURE"
    RECONCILIATION = "RECONCILIATION"
    PROTECTION = "PROTECTION"
    STORAGE = "STORAGE"
    EXTERNAL_ALERT = "EXTERNAL_ALERT"


class IncidentSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True, slots=True)
class DiagnosticRecord:
    """One secret-safe, identity-carrying structured diagnostic fact.

    Identities are optional (`None` where not applicable to this record) but
    every non-`None` identity must be the same deterministic `sha256:...`
    identity already used elsewhere in the runtime, never a fresh ad-hoc id.
    """

    schema_version: str
    dimension: HealthDimension
    severity: IncidentSeverity
    message: str
    environment: str
    run_id: str
    configuration_id: str | None
    release_id: str | None
    event_id: str | None
    command_id: str | None
    order_id: str | None
    cycle_id: str | None
    reconciliation_id: str | None
    incident_id: str | None
    recorded_at: DomainTime
    fields: tuple[tuple[str, Any], ...]

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-diagnostic-record/v1":
            raise ValueError("unsupported diagnostic record schema")
        if not self.environment or not self.run_id or not self.message:
            raise ValueError("diagnostic record requires environment, run, and message")
        for name, value in (
            ("configuration_id", self.configuration_id),
            ("release_id", self.release_id),
            ("event_id", self.event_id),
            ("command_id", self.command_id),
            ("order_id", self.order_id),
            ("cycle_id", self.cycle_id),
            ("reconciliation_id", self.reconciliation_id),
            ("incident_id", self.incident_id),
        ):
            if value is not None and not value.startswith("sha256:"):
                raise ValueError(f"diagnostic record {name} must be a deterministic identity")
        field_map = dict(self.fields)
        if len(field_map) != len(self.fields):
            raise ValueError("diagnostic record fields must have unique names")
        unapproved = set(field_map) - DIAGNOSTIC_APPROVED_FIELDS
        if unapproved:
            raise ValueError(f"diagnostic record fields are not approved: {sorted(unapproved)}")
        redacted = redact_diagnostic_payload(field_map)
        object.__setattr__(self, "fields", tuple(sorted(redacted.items())))


# ---------------------------------------------------------------------------
# Separate health dimensions
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HealthSignal:
    schema_version: str
    dimension: HealthDimension
    status: IncidentSeverity
    reason: str

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-health-signal/v1":
            raise ValueError("unsupported health signal schema")
        if not self.reason:
            raise ValueError("health signal requires a reason")


@dataclass(frozen=True, slots=True)
class RuntimeHealthReport:
    schema_version: str
    run_id: str
    environment: str
    evaluated_at: DomainTime
    signals: tuple[HealthSignal, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "signals", tuple(self.signals))
        if self.schema_version != "runtime-health-report/v1":
            raise ValueError("unsupported runtime health report schema")
        if not self.run_id or not self.environment:
            raise ValueError("runtime health report requires run and environment identity")
        dimensions = tuple(signal.dimension for signal in self.signals)
        if set(dimensions) != set(HealthDimension) or len(dimensions) != len(HealthDimension):
            raise ValueError("runtime health report requires exactly one signal per dimension")

    def signal(self, dimension: HealthDimension) -> HealthSignal:
        return next(item for item in self.signals if item.dimension is dimension)


#: Matches the safety layer's own accepted clock-offset freeze boundary
#: (`gridlab.canonical.safety.evaluate_safety_posture`'s
#: "clock_offset_exceeds_500ms" hazard) so this dimension can only ever
#: agree with that hazard, never contradict or loosen it.
_CLOCK_FREEZE_OFFSET_SECONDS = Decimal("0.5")


def evaluate_runtime_health(
    *,
    environment: str,
    projection: RuntimeProjection,
    backpressure: BackpressureSnapshot,
    safety: SafetyEvaluation,
    ingress_policy: IngressCapacityPolicy,
    external_alert_reachable: bool,
    evaluated_at: DomainTime,
) -> RuntimeHealthReport:
    """Derive independent health dimensions from real runtime/safety evidence.

    Every dimension below is computed only from facts the runtime already
    persisted (`RuntimeProjection`, `BackpressureSnapshot`, `SafetyEvaluation`)
    — this function never invents evidence and never overrides the
    underlying canonical decision (for example, it never weakens the safety
    layer's own `authenticated_timestamp_rejection` hazard; it only reports
    that hazard honestly under a separate `EVIDENCE_FRESHNESS` dimension).
    """
    signals: list[HealthSignal] = []

    liveness_ok = projection.runtime_phase is not RuntimePhase.STOPPED
    signals.append(
        HealthSignal(
            schema_version="runtime-health-signal/v1",
            dimension=HealthDimension.LIVENESS,
            status=IncidentSeverity.INFO if liveness_ok else IncidentSeverity.CRITICAL,
            reason=f"runtime_phase={projection.runtime_phase.value}",
        )
    )

    if projection.runtime_phase in {RuntimePhase.OPERATING, RuntimePhase.FROZEN_READY}:
        readiness_status = IncidentSeverity.INFO
    elif projection.runtime_phase in {
        RuntimePhase.STARTING,
        RuntimePhase.RECOVERING,
        RuntimePhase.RECONCILING,
    }:
        readiness_status = IncidentSeverity.WARNING
    else:
        readiness_status = IncidentSeverity.CRITICAL
    signals.append(
        HealthSignal(
            schema_version="runtime-health-signal/v1",
            dimension=HealthDimension.SERVICE_READINESS,
            status=readiness_status,
            reason=f"runtime_phase={projection.runtime_phase.value}",
        )
    )

    decision_status = {
        DecisionReadiness.READY: IncidentSeverity.INFO,
        DecisionReadiness.WAITING_COMMAND: IncidentSeverity.INFO,
        DecisionReadiness.FROZEN_STARTUP: IncidentSeverity.WARNING,
        DecisionReadiness.OUTCOME_UNKNOWN: IncidentSeverity.WARNING,
        DecisionReadiness.DISPATCH_INTERLOCK: IncidentSeverity.CRITICAL,
    }[projection.decision_readiness]
    signals.append(
        HealthSignal(
            schema_version="runtime-health-signal/v1",
            dimension=HealthDimension.DECISION_READINESS,
            status=decision_status,
            reason=f"decision_readiness={projection.decision_readiness.value}",
        )
    )

    # Evidence freshness combines the ingress backpressure freshness signal
    # with the safety layer's clock evidence. The clock metric is the same
    # representative request/response round-trip observation the safety
    # layer already computed (`clock_offset`/`round_trip_latency`) rather
    # than an event-loop delay measurement, and the accepted freeze boundary
    # (500ms) is exercised here purely as a read: it can only ever agree with
    # or be a subset of the safety layer's own hazard, never replace it.
    non_healthy_freshness = tuple(
        item for item in safety.freshness if item.condition is not EvidenceCondition.HEALTHY
    )
    if "authenticated_timestamp_rejection" in safety.reason_codes:
        freshness_status = IncidentSeverity.CRITICAL
        freshness_reason = "authenticated_timestamp_rejected"
    elif backpressure.consequence in {BackpressureConsequence.FREEZE_RUNTIME}:
        freshness_status = IncidentSeverity.CRITICAL
        freshness_reason = f"backpressure_consequence={backpressure.consequence.value}"
    elif abs(safety.clock_offset.decimal) > _CLOCK_FREEZE_OFFSET_SECONDS:
        freshness_status = IncidentSeverity.CRITICAL
        freshness_reason = "clock_offset_exceeds_freeze_boundary"
    elif non_healthy_freshness or backpressure.consequence is BackpressureConsequence.DECLARE_GAP:
        freshness_status = IncidentSeverity.WARNING
        freshness_reason = "degraded_freshness_evidence"
    elif backpressure.consequence is BackpressureConsequence.THROTTLE_NON_CRITICAL:
        freshness_status = IncidentSeverity.WARNING
        freshness_reason = "backpressure_consequence=THROTTLE_NON_CRITICAL"
    else:
        freshness_status = IncidentSeverity.INFO
        freshness_reason = "freshness_within_bounds"
    signals.append(
        HealthSignal(
            schema_version="runtime-health-signal/v1",
            dimension=HealthDimension.EVIDENCE_FRESHNESS,
            status=freshness_status,
            reason=freshness_reason,
        )
    )

    safety_status = {
        SafetyPosture.NORMAL: IncidentSeverity.INFO,
        SafetyPosture.REDUCE_ONLY: IncidentSeverity.WARNING,
        SafetyPosture.TERMINAL_LIQUIDATION: IncidentSeverity.WARNING,
        SafetyPosture.FROZEN: IncidentSeverity.CRITICAL,
        SafetyPosture.CLOSED: IncidentSeverity.CRITICAL,
    }[safety.posture]
    signals.append(
        HealthSignal(
            schema_version="runtime-health-signal/v1",
            dimension=HealthDimension.SAFETY_POSTURE,
            status=safety_status,
            reason=f"safety_posture={safety.posture.value}",
        )
    )

    unresolved_commands = tuple(
        command
        for command in projection.command_states
        if command.lifecycle
        in {
            CommandLifecycle.OUTCOME_UNKNOWN,
            CommandLifecycle.UNRESOLVED,
            CommandLifecycle.RECONCILING,
        }
    )
    if safety.lifecycle.reconciliation_state != "RECONCILED":
        reconciliation_status = IncidentSeverity.WARNING
        reconciliation_reason = f"reconciliation_state={safety.lifecycle.reconciliation_state}"
    elif unresolved_commands:
        reconciliation_status = IncidentSeverity.WARNING
        reconciliation_reason = f"unresolved_command_count={len(unresolved_commands)}"
    else:
        reconciliation_status = IncidentSeverity.INFO
        reconciliation_reason = "reconciliation_state=RECONCILED"
    signals.append(
        HealthSignal(
            schema_version="runtime-health-signal/v1",
            dimension=HealthDimension.RECONCILIATION,
            status=reconciliation_status,
            reason=reconciliation_reason,
        )
    )

    # PROTECTION reports whether the dispatch interlock mechanism itself is
    # behaving consistently with the latched safety-command state it exists
    # to enforce — an emergency latch without an active interlock would be a
    # genuine protection defect, distinct from the safety posture itself.
    protection_defect = (
        projection.operator_emergency_latched and not projection.dispatch_interlock_active
    )
    signals.append(
        HealthSignal(
            schema_version="runtime-health-signal/v1",
            dimension=HealthDimension.PROTECTION,
            status=IncidentSeverity.CRITICAL if protection_defect else IncidentSeverity.INFO,
            reason=(
                "emergency_latched_without_dispatch_interlock"
                if protection_defect
                else "dispatch_interlock_consistent"
            ),
        )
    )

    soft_headroom = ingress_policy.min_disk_headroom_bytes * 2
    if backpressure.disk_headroom_bytes < ingress_policy.min_disk_headroom_bytes:
        storage_status = IncidentSeverity.CRITICAL
        storage_reason = "disk_headroom_below_minimum"
    elif backpressure.disk_headroom_bytes < soft_headroom:
        storage_status = IncidentSeverity.WARNING
        storage_reason = "disk_headroom_below_soft_bound"
    else:
        storage_status = IncidentSeverity.INFO
        storage_reason = "disk_headroom_within_bounds"
    signals.append(
        HealthSignal(
            schema_version="runtime-health-signal/v1",
            dimension=HealthDimension.STORAGE,
            status=storage_status,
            reason=storage_reason,
        )
    )

    signals.append(
        HealthSignal(
            schema_version="runtime-health-signal/v1",
            dimension=HealthDimension.EXTERNAL_ALERT,
            status=IncidentSeverity.INFO if external_alert_reachable else IncidentSeverity.CRITICAL,
            reason="external_alert_reachable"
            if external_alert_reachable
            else "external_alert_unreachable",
        )
    )

    return RuntimeHealthReport(
        schema_version="runtime-health-report/v1",
        run_id=projection.run_id,
        environment=environment,
        evaluated_at=evaluated_at,
        signals=tuple(signals),
    )


# ---------------------------------------------------------------------------
# Durable root-condition incidents
# ---------------------------------------------------------------------------


class IncidentLifecycle(str, Enum):
    OPEN = "OPEN"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    RECOVERED = "RECOVERED"
    REVIEWED = "REVIEWED"


def root_condition_signature(dimension: HealthDimension, root_condition: str) -> str:
    """The deterministic identity one root condition maps to.

    Two occurrences with the same `(dimension, root_condition)` always
    resolve to the same incident identity, which is what lets
    `IncidentRegistry.record_occurrence` update one incident instead of
    creating a new one every time.
    """
    return content_identity(
        "runtime-health-root-condition/v1",
        {"dimension": dimension.value, "root_condition": root_condition},
    )


@dataclass(frozen=True, slots=True)
class RootConditionIncident:
    schema_version: str
    incident_id: str
    dimension: HealthDimension
    root_condition: str
    severity: IncidentSeverity
    lifecycle: IncidentLifecycle
    occurrence_count: int
    first_observed_at: DomainTime
    last_observed_at: DomainTime
    acknowledged_by: str | None
    acknowledged_at: DomainTime | None
    recovered_at: DomainTime | None
    reviewed_at: DomainTime | None

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-root-condition-incident/v1":
            raise ValueError("unsupported root condition incident schema")
        if not self.incident_id.startswith("sha256:"):
            raise ValueError("root condition incident requires a deterministic identity")
        if self.occurrence_count <= 0:
            raise ValueError("root condition incident occurrence count must be positive")
        if self.last_observed_at.value < self.first_observed_at.value:
            raise ValueError("root condition incident cannot observe out of order")
        if self.lifecycle is IncidentLifecycle.ACKNOWLEDGED and (
            self.acknowledged_by is None or self.acknowledged_at is None
        ):
            raise ValueError("acknowledged incidents require an acknowledger and a time")
        if self.lifecycle is IncidentLifecycle.RECOVERED and self.recovered_at is None:
            raise ValueError("recovered incidents require a recovery time")
        if self.lifecycle is IncidentLifecycle.REVIEWED and self.reviewed_at is None:
            raise ValueError("reviewed incidents require a review time")


class IncidentRegistry:
    """The durable-shaped, deterministic root-condition incident ledger.

    This is not a second incident store: it holds only derived state keyed
    by `root_condition_signature`, recomputable at any time from the
    runtime's own evidence stream. A recurrence of a previously
    recovered/reviewed root condition reopens the same incident rather than
    silently continuing to count occurrences under its old closed lifecycle.
    """

    def __init__(self) -> None:
        self._incidents: dict[str, RootConditionIncident] = {}

    def record_occurrence(
        self,
        *,
        dimension: HealthDimension,
        root_condition: str,
        severity: IncidentSeverity,
        at: DomainTime,
    ) -> RootConditionIncident:
        signature = root_condition_signature(dimension, root_condition)
        existing = self._incidents.get(signature)
        if existing is None:
            incident = RootConditionIncident(
                schema_version="runtime-root-condition-incident/v1",
                incident_id=signature,
                dimension=dimension,
                root_condition=root_condition,
                severity=severity,
                lifecycle=IncidentLifecycle.OPEN,
                occurrence_count=1,
                first_observed_at=at,
                last_observed_at=at,
                acknowledged_by=None,
                acknowledged_at=None,
                recovered_at=None,
                reviewed_at=None,
            )
        else:
            reopening = existing.lifecycle in {
                IncidentLifecycle.RECOVERED,
                IncidentLifecycle.REVIEWED,
            }
            incident = replace(
                existing,
                severity=severity,
                lifecycle=IncidentLifecycle.OPEN if reopening else existing.lifecycle,
                occurrence_count=existing.occurrence_count + 1,
                last_observed_at=at,
                acknowledged_by=None if reopening else existing.acknowledged_by,
                acknowledged_at=None if reopening else existing.acknowledged_at,
                recovered_at=None if reopening else existing.recovered_at,
                reviewed_at=None if reopening else existing.reviewed_at,
            )
        self._incidents[signature] = incident
        return incident

    def acknowledge(self, incident_id: str, *, by: str, at: DomainTime) -> RootConditionIncident:
        incident = self._require(incident_id)
        updated = replace(
            incident,
            lifecycle=IncidentLifecycle.ACKNOWLEDGED,
            acknowledged_by=by,
            acknowledged_at=at,
        )
        self._incidents[incident_id] = updated
        return updated

    def recover(self, incident_id: str, *, at: DomainTime) -> RootConditionIncident:
        incident = self._require(incident_id)
        updated = replace(incident, lifecycle=IncidentLifecycle.RECOVERED, recovered_at=at)
        self._incidents[incident_id] = updated
        return updated

    def review(self, incident_id: str, *, at: DomainTime) -> RootConditionIncident:
        incident = self._require(incident_id)
        if incident.lifecycle is not IncidentLifecycle.RECOVERED:
            raise ValueError("only a recovered incident can be reviewed")
        updated = replace(incident, lifecycle=IncidentLifecycle.REVIEWED, reviewed_at=at)
        self._incidents[incident_id] = updated
        return updated

    def get(self, incident_id: str) -> RootConditionIncident | None:
        return self._incidents.get(incident_id)

    def all(self) -> tuple[RootConditionIncident, ...]:
        return tuple(self._incidents.values())

    def _require(self, incident_id: str) -> RootConditionIncident:
        incident = self._incidents.get(incident_id)
        if incident is None:
            raise KeyError(f"unknown root condition incident: {incident_id}")
        return incident


# ---------------------------------------------------------------------------
# External notification and dead-man alerting
# ---------------------------------------------------------------------------


class NotificationDeliveryOutcome(str, Enum):
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"
    SUPPRESSED_DUPLICATE = "SUPPRESSED_DUPLICATE"


class NotificationSink(Protocol):
    def send(
        self,
        *,
        destination: str,
        severity: IncidentSeverity,
        message: str,
        dedup_key: str,
    ) -> bool:
        """Attempt one delivery; return True only on confirmed delivery."""


@dataclass(frozen=True, slots=True)
class NotificationAttempt:
    schema_version: str
    destination: str
    severity: IncidentSeverity
    dedup_key: str
    attempt_number: int
    outcome: NotificationDeliveryOutcome
    attempted_at: DomainTime

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-notification-attempt/v1":
            raise ValueError("unsupported notification attempt schema")
        if not self.destination or not self.dedup_key:
            raise ValueError("notification attempt requires a destination and dedup key")


class NotificationDispatcher:
    """Best-effort critical/warning notification delivery.

    Structurally decoupled from canonical state: this class has no method
    that can mutate a `RootConditionIncident` or a `RuntimeHealthReport`.
    Delivery success/failure only ever affects `attempts()` (its own audit
    trail), never the posture that caused the notification, matching the
    requirement that delivery success cannot change canonical posture.
    """

    def __init__(
        self,
        sink: NotificationSink,
        *,
        max_attempts: int = 3,
        repeat_interval: timedelta,
        escalate_after_repeats: int,
    ) -> None:
        if max_attempts <= 0:
            raise ValueError("notification dispatcher requires at least one attempt")
        if repeat_interval <= timedelta(0):
            raise ValueError("notification dispatcher repeat interval must be positive")
        if escalate_after_repeats <= 0:
            raise ValueError("notification dispatcher escalation threshold must be positive")
        self._sink = sink
        self._max_attempts = max_attempts
        self._repeat_interval = repeat_interval
        self._escalate_after_repeats = escalate_after_repeats
        self._attempts: list[NotificationAttempt] = []
        self._last_sent_at: dict[str, DomainTime] = {}
        self._sent_counts: dict[str, int] = {}

    def notify(
        self,
        *,
        destination: str,
        severity: IncidentSeverity,
        message: str,
        dedup_key: str,
        at: DomainTime,
    ) -> NotificationAttempt:
        last_sent = self._last_sent_at.get(dedup_key)
        if last_sent is not None and (at.value - last_sent.value) < self._repeat_interval:
            attempt = NotificationAttempt(
                schema_version="runtime-notification-attempt/v1",
                destination=destination,
                severity=severity,
                dedup_key=dedup_key,
                attempt_number=self._sent_counts.get(dedup_key, 0),
                outcome=NotificationDeliveryOutcome.SUPPRESSED_DUPLICATE,
                attempted_at=at,
            )
            self._attempts.append(attempt)
            return attempt

        repeats = self._sent_counts.get(dedup_key, 0)
        escalated_severity = (
            IncidentSeverity.CRITICAL
            if severity is IncidentSeverity.WARNING and repeats >= self._escalate_after_repeats
            else severity
        )
        delivered = False
        attempt_number = 0
        for attempt_number in range(1, self._max_attempts + 1):
            try:
                delivered = self._sink.send(
                    destination=destination,
                    severity=escalated_severity,
                    message=message,
                    dedup_key=dedup_key,
                )
            except Exception:
                delivered = False
            if delivered:
                break
        attempt = NotificationAttempt(
            schema_version="runtime-notification-attempt/v1",
            destination=destination,
            severity=escalated_severity,
            dedup_key=dedup_key,
            attempt_number=attempt_number,
            outcome=(
                NotificationDeliveryOutcome.DELIVERED
                if delivered
                else NotificationDeliveryOutcome.FAILED
            ),
            attempted_at=at,
        )
        self._attempts.append(attempt)
        self._last_sent_at[dedup_key] = at
        self._sent_counts[dedup_key] = repeats + 1
        return attempt

    def attempts(self) -> tuple[NotificationAttempt, ...]:
        return tuple(self._attempts)


class ExternalDeadManMonitor:
    """External-side detector for a missing expected health heartbeat.

    Matches the `External dead-man alert` glossary entry
    (`docs/domain/online-runtime/CONTEXT.md`): it fires from *outside* the
    trading process, so it can detect the process being unable to report its
    own failure — a heartbeat that simply stops arriving is itself the
    signal, with no cooperation required from the failed process.
    """

    def __init__(self, *, expected_interval: timedelta) -> None:
        if expected_interval <= timedelta(0):
            raise ValueError("dead-man monitor expected interval must be positive")
        self._expected_interval = expected_interval
        self._last_heartbeat: DomainTime | None = None

    def record_heartbeat(self, at: DomainTime) -> None:
        if self._last_heartbeat is not None and at.value < self._last_heartbeat.value:
            raise ValueError("dead-man heartbeats must arrive in order")
        self._last_heartbeat = at

    def is_overdue(self, *, at: DomainTime) -> bool:
        if self._last_heartbeat is None:
            return True
        return (at.value - self._last_heartbeat.value) > self._expected_interval


# ---------------------------------------------------------------------------
# Bounded local diagnostic retention
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DiagnosticRetentionPolicy:
    schema_version: str
    max_records: int
    max_distinct_label_combinations: int

    def __post_init__(self) -> None:
        if self.schema_version != "runtime-diagnostic-retention-policy/v1":
            raise ValueError("unsupported diagnostic retention policy schema")
        if self.max_records <= 0 or self.max_distinct_label_combinations <= 0:
            raise ValueError("diagnostic retention bounds must be positive")


class DiagnosticSink(Protocol):
    def append(self, record: DiagnosticRecord) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class DiagnosticSinkHealth:
    configured: bool
    write_failures: int
    consecutive_failures: int
    last_error_type: str | None
    dropped_records: int


class DiagnosticRing:
    """A bounded local diagnostic-rotation buffer.

    Enforces both a maximum record count (rotation) and a maximum number of
    distinct `(dimension, incident_id)` label combinations (cardinality
    bound) by dropping the oldest records first, matching an accepted
    retention profile rather than growing without bound.
    """

    def __init__(self, policy: DiagnosticRetentionPolicy, *, sink: DiagnosticSink | None = None) -> None:
        self._policy = policy
        self._records: deque[DiagnosticRecord] = deque()
        self._sink = sink
        self._lock = Lock()
        self._write_failures = 0
        self._consecutive_failures = 0
        self._last_error_type: str | None = None
        self._dropped_records = 0
        self._queue: Queue[DiagnosticRecord] = Queue(maxsize=policy.max_records)
        self._closing = Event()
        self._worker = Thread(target=self._deliver, args=(sink,), daemon=True) if sink is not None else None
        if self._worker is not None:
            self._worker.start()

    @staticmethod
    def _label(record: DiagnosticRecord) -> tuple[str, str]:
        return (record.dimension.value, record.incident_id or "")

    def append(self, record: DiagnosticRecord) -> None:
        if not isinstance(record, DiagnosticRecord):
            raise TypeError("diagnostic ring accepts diagnostic records only")
        with self._lock:
            self._records.append(record)
            while len(self._records) > self._policy.max_records:
                self._records.popleft()
            while self._distinct_label_count() > self._policy.max_distinct_label_combinations:
                self._records.popleft()
            if self._sink is not None:
                try:
                    self._queue.put_nowait(record)
                except Full:
                    self._dropped_records = min(2**63 - 1, self._dropped_records + 1)

    def _deliver(self, sink: DiagnosticSink) -> None:
        # Disk I/O never runs on the producer's execution path.
        while not self._closing.is_set() or not self._queue.empty():
            try:
                record = self._queue.get(timeout=0.05)
            except Empty:
                continue
            try:
                sink.append(record)
            except Exception as exc:
                with self._lock:
                    self._sink_failure(exc)
            else:
                with self._lock:
                    self._consecutive_failures = 0
                    self._last_error_type = None
            finally:
                self._queue.task_done()
        try:
            sink.close()
        except Exception as exc:
            with self._lock:
                self._sink_failure(exc)

    def _sink_failure(self, exc: Exception) -> None:
        # Bound counters and retain only the exception class, never its message.
        ceiling = 2**63 - 1
        self._write_failures = min(ceiling, self._write_failures + 1)
        self._consecutive_failures = min(ceiling, self._consecutive_failures + 1)
        self._last_error_type = type(exc).__name__

    def sink_health(self) -> DiagnosticSinkHealth:
        """Observability only. This snapshot cannot authorize execution."""
        with self._lock:
            return DiagnosticSinkHealth(self._sink is not None, self._write_failures,
                                        self._consecutive_failures, self._last_error_type,
                                        self._dropped_records)

    def close_sink(self) -> None:
        with self._lock:
            self._closing.set()
            self._sink = None
            worker = self._worker
        if worker is not None:
            worker.join(timeout=1)

    def _distinct_label_count(self) -> int:
        return len({self._label(record) for record in self._records})

    def records(self) -> tuple[DiagnosticRecord, ...]:
        with self._lock:
            return tuple(self._records)
