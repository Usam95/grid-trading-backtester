"""Ticket 23 — focused regression coverage for runtime health/incident/alert.

Deliberately proportional (not the large Ticket 22 pattern): one or two
high-value, real-evidence tests per acceptance criterion rather than an
adversarial matrix. Reuses the shared, non-collected fixture builders in
`_ticket22_fixtures.py` so these tests exercise the same real canonical/
runtime types already proven in Tickets 21/22, instead of shape-only doubles.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

import _ticket22_fixtures as f
from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import ClockEvidence, EvidenceCondition, SafetyPosture
from gridlab.runtime import BackpressureConsequence, BackpressureSnapshot, RuntimeProjection, SQLiteModeIsolatedRuntime
from gridlab.runtime.health import (
    DiagnosticRecord,
    DiagnosticRetentionPolicy,
    DiagnosticRing,
    ExternalDeadManMonitor,
    HealthDimension,
    IncidentLifecycle,
    IncidentRegistry,
    IncidentSeverity,
    NotificationDeliveryOutcome,
    NotificationDispatcher,
    evaluate_runtime_health,
    redact_diagnostic_payload,
)


def test_redact_diagnostic_payload_recursively_strips_secrets_and_canaries():
    payload = {
        "reason": "ok",
        "nested": {"api_key": "abc123", "inner": {"Authorization": "Bearer sometoken1234567890"}},
        "list_field": ["clean", {"signature": "deadbeefdeadbeefdeadbeefdeadbeef"}],
        "looks_fine_but_leaks": "prefix " + ("a" * 40) + " suffix",
    }
    redacted = redact_diagnostic_payload(payload)
    assert redacted["reason"] == "ok"
    assert redacted["nested"]["api_key"] == "[REDACTED]"
    assert redacted["nested"]["inner"]["Authorization"] == "[REDACTED]"
    assert redacted["list_field"][0] == "clean"
    assert redacted["list_field"][1]["signature"] == "[REDACTED]"
    assert redacted["looks_fine_but_leaks"] == "[REDACTED]"


def test_diagnostic_record_enforces_approved_field_allowlist_and_deterministic_identities():
    with pytest.raises(ValueError):
        DiagnosticRecord(
            schema_version="runtime-diagnostic-record/v1",
            dimension=HealthDimension.STORAGE,
            severity=IncidentSeverity.WARNING,
            message="disk low",
            environment="fake",
            run_id="sha256:" + "1" * 64,
            configuration_id=None,
            release_id=None,
            event_id=None,
            command_id=None,
            order_id=None,
            cycle_id=None,
            reconciliation_id=None,
            incident_id=None,
            recorded_at=DomainTime(f.BOUNDARY),
            fields=(("api_key", "should-not-be-admitted"),),
        )

    with pytest.raises(ValueError):
        DiagnosticRecord(
            schema_version="runtime-diagnostic-record/v1",
            dimension=HealthDimension.STORAGE,
            severity=IncidentSeverity.WARNING,
            message="disk low",
            environment="fake",
            run_id="sha256:" + "1" * 64,
            configuration_id=None,
            release_id=None,
            event_id=None,
            command_id="not-a-deterministic-identity",
            order_id=None,
            cycle_id=None,
            reconciliation_id=None,
            incident_id=None,
            recorded_at=DomainTime(f.BOUNDARY),
            fields=(),
        )

    record = DiagnosticRecord(
        schema_version="runtime-diagnostic-record/v1",
        dimension=HealthDimension.STORAGE,
        severity=IncidentSeverity.WARNING,
        message="disk low",
        environment="fake",
        run_id="sha256:" + "1" * 64,
        configuration_id=None,
        release_id="sha256:" + "2" * 64,
        event_id=None,
        command_id="sha256:" + "3" * 64,
        order_id=None,
        cycle_id=None,
        reconciliation_id=None,
        incident_id="sha256:" + "4" * 64,
        recorded_at=DomainTime(f.BOUNDARY),
        fields=(("disk_headroom_bytes", 512), ("reason", "disk_headroom_below_soft_bound")),
    )
    assert dict(record.fields) == {"disk_headroom_bytes": 512, "reason": "disk_headroom_below_soft_bound"}
    assert record.command_id.startswith("sha256:")
    assert record.release_id.startswith("sha256:")


def _accept_backpressure() -> BackpressureSnapshot:
    return BackpressureSnapshot(
        schema_version="runtime-backpressure-snapshot/v1",
        pending_items=0,
        pending_bytes=0,
        oldest_age=timedelta(0),
        persistence_latency=timedelta(0),
        freshness=timedelta(0),
        disk_headroom_bytes=10_000_000,
        consequence=BackpressureConsequence.ACCEPT,
    )


def _health_report(*, safety):
    seed = f.runtime_seed()
    policy = f.ingress_policy()
    return evaluate_runtime_health(
        environment=seed.environment,
        projection=RuntimeProjection.initial(seed),
        backpressure=_accept_backpressure(),
        safety=safety,
        ingress_policy=policy,
        external_alert_reachable=True,
        evaluated_at=DomainTime(f.BOUNDARY),
    )


def test_runtime_health_report_keeps_dimensions_independent(tmp_path):
    generous_seed = f.runtime_seed(run_id=f.content_identity("ticket23-healthy/v1", {"case": "a"}))
    generous_policy = f.ingress_policy(max_items=8, min_disk_headroom_bytes=1)
    healthy_runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "healthy.db", seed=generous_seed, ingress_policy=generous_policy
    )
    committed_at = DomainTime(f.BOUNDARY)
    healthy_receipt = healthy_runtime.admit_transport_observation(
        f.adaptation_item(event_time=f.BOUNDARY), committed_at=committed_at
    )
    assert healthy_receipt.admitted
    assert healthy_receipt.backpressure.consequence is BackpressureConsequence.ACCEPT
    healthy_report = evaluate_runtime_health(
        environment=generous_seed.environment,
        projection=healthy_runtime.projection(),
        backpressure=healthy_receipt.backpressure,
        safety=generous_seed.safety,
        ingress_policy=generous_policy,
        external_alert_reachable=True,
        evaluated_at=committed_at,
    )

    tight_seed = f.runtime_seed(run_id=f.content_identity("ticket23-degraded/v1", {"case": "b"}))
    tight_policy = f.ingress_policy(max_items=1, min_disk_headroom_bytes=1)
    degraded_runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "degraded.db", seed=tight_seed, ingress_policy=tight_policy
    )
    degraded_runtime.admit_transport_observation(
        f.adaptation_item(event_time=f.BOUNDARY), committed_at=committed_at
    )
    degraded_receipt = degraded_runtime.admit_transport_observation(
        f.adaptation_item(event_time=f.BOUNDARY + timedelta(seconds=1)), committed_at=committed_at
    )
    assert not degraded_receipt.admitted
    assert degraded_receipt.backpressure.consequence is BackpressureConsequence.DECLARE_GAP
    degraded_report = evaluate_runtime_health(
        environment=tight_seed.environment,
        projection=degraded_runtime.projection(),
        backpressure=degraded_receipt.backpressure,
        safety=tight_seed.safety,
        ingress_policy=tight_policy,
        external_alert_reachable=True,
        evaluated_at=committed_at,
    )

    # Real, materially different backpressure evidence changes only the
    # dimension it is actually evidence for.
    assert healthy_report.signal(HealthDimension.EVIDENCE_FRESHNESS).status is IncidentSeverity.INFO
    assert degraded_report.signal(HealthDimension.EVIDENCE_FRESHNESS).status is IncidentSeverity.WARNING
    for dimension in (
        HealthDimension.LIVENESS,
        HealthDimension.SERVICE_READINESS,
        HealthDimension.DECISION_READINESS,
        HealthDimension.SAFETY_POSTURE,
        HealthDimension.RECONCILIATION,
        HealthDimension.PROTECTION,
    ):
        assert healthy_report.signal(dimension).status is degraded_report.signal(dimension).status


def _clock(*, offset_ms: int, rejected: bool, big_latency: bool = False) -> ClockEvidence:
    decision_time = DomainTime(f.BOUNDARY)
    request_sent_at = DomainTime(
        f.BOUNDARY - (timedelta(seconds=2) if big_latency else timedelta(milliseconds=100))
    )
    midpoint = request_sent_at.value + (decision_time.value - request_sent_at.value) / 2
    return ClockEvidence(
        schema_version="clock-evidence/v1",
        condition=EvidenceCondition.HEALTHY,
        request_sent_at=request_sent_at,
        response_received_at=decision_time,
        venue_time=DomainTime(midpoint + timedelta(milliseconds=offset_ms)),
        scheduling_delay=f.exact("0.025000", "duration_seconds"),
        authenticated_timestamp_rejected=rejected,
        evidence_id="sha256:" + "c" * 64,
    )


def test_clock_skew_uses_representative_round_trip_and_preserves_freeze_boundary():
    healthy_safety = f.safety(clock=_clock(offset_ms=10, rejected=False))
    assert healthy_safety.posture is SafetyPosture.NORMAL
    assert _health_report(safety=healthy_safety).signal(HealthDimension.EVIDENCE_FRESHNESS).status is IncidentSeverity.INFO

    # A large one-sided round-trip latency (an event-loop-delay-shaped
    # measurement) with the venue time still centered on the request/response
    # midpoint must NOT trip the freeze boundary: only the representative
    # offset matters, not raw latency.
    latency_only_safety = f.safety(clock=_clock(offset_ms=0, rejected=False, big_latency=True))
    assert latency_only_safety.posture is SafetyPosture.NORMAL
    assert latency_only_safety.round_trip_latency.decimal >= 2
    assert (
        _health_report(safety=latency_only_safety).signal(HealthDimension.EVIDENCE_FRESHNESS).status
        is IncidentSeverity.INFO
    )

    # An offset beyond the accepted freeze boundary trips the existing
    # safety-layer hazard and this dimension in agreement, never in conflict.
    skewed_safety = f.safety(clock=_clock(offset_ms=600, rejected=False))
    assert "clock_offset_exceeds_500ms" in skewed_safety.reason_codes
    assert skewed_safety.posture is SafetyPosture.FROZEN
    skewed_report = _health_report(safety=skewed_safety)
    assert skewed_report.signal(HealthDimension.EVIDENCE_FRESHNESS).status is IncidentSeverity.CRITICAL
    assert skewed_report.signal(HealthDimension.SAFETY_POSTURE).status is IncidentSeverity.CRITICAL

    # Immediate authenticated-timestamp rejection is never weakened by this
    # dimension, even when its raw offset is small.
    rejected_safety = f.safety(clock=_clock(offset_ms=5, rejected=True))
    assert "authenticated_timestamp_rejection" in rejected_safety.reason_codes
    rejected_report = _health_report(safety=rejected_safety)
    assert rejected_report.signal(HealthDimension.EVIDENCE_FRESHNESS).status is IncidentSeverity.CRITICAL
    assert (
        rejected_report.signal(HealthDimension.EVIDENCE_FRESHNESS).reason
        == "authenticated_timestamp_rejected"
    )


def test_root_condition_incident_dedupes_and_tracks_full_lifecycle():
    registry = IncidentRegistry()
    at1 = DomainTime(f.BOUNDARY)
    at2 = DomainTime(f.BOUNDARY + timedelta(minutes=5))
    first = registry.record_occurrence(
        dimension=HealthDimension.STORAGE,
        root_condition="disk_headroom_below_minimum",
        severity=IncidentSeverity.CRITICAL,
        at=at1,
    )
    assert first.occurrence_count == 1
    assert first.lifecycle is IncidentLifecycle.OPEN

    second = registry.record_occurrence(
        dimension=HealthDimension.STORAGE,
        root_condition="disk_headroom_below_minimum",
        severity=IncidentSeverity.CRITICAL,
        at=at2,
    )
    assert second.incident_id == first.incident_id
    assert second.occurrence_count == 2
    assert second.first_observed_at == at1
    assert second.last_observed_at == at2

    acknowledged = registry.acknowledge(first.incident_id, by="operator-1", at=at2)
    assert acknowledged.lifecycle is IncidentLifecycle.ACKNOWLEDGED
    with pytest.raises(ValueError):
        registry.review(first.incident_id, at=at2)
    recovered = registry.recover(first.incident_id, at=at2)
    assert recovered.lifecycle is IncidentLifecycle.RECOVERED
    reviewed = registry.review(first.incident_id, at=at2)
    assert reviewed.lifecycle is IncidentLifecycle.REVIEWED

    at3 = DomainTime(f.BOUNDARY + timedelta(hours=1))
    reopened = registry.record_occurrence(
        dimension=HealthDimension.STORAGE,
        root_condition="disk_headroom_below_minimum",
        severity=IncidentSeverity.CRITICAL,
        at=at3,
    )
    assert reopened.incident_id == first.incident_id
    assert reopened.lifecycle is IncidentLifecycle.OPEN
    assert reopened.occurrence_count == 3
    assert reopened.acknowledged_at is None
    assert reopened.recovered_at is None

    distinct = registry.record_occurrence(
        dimension=HealthDimension.STORAGE,
        root_condition="disk_headroom_below_soft_bound",
        severity=IncidentSeverity.WARNING,
        at=at1,
    )
    assert distinct.incident_id != first.incident_id
    assert len(registry.all()) == 2


class _FlakySink:
    def __init__(self, fail_times: int) -> None:
        self.fail_times = fail_times
        self.calls: list[tuple] = []

    def send(self, *, destination, severity, message, dedup_key) -> bool:
        self.calls.append((destination, severity, message, dedup_key))
        return len(self.calls) > self.fail_times


def test_notification_dispatcher_retries_dedupes_escalates_and_is_decoupled_from_incident_state():
    registry = IncidentRegistry()
    at = DomainTime(f.BOUNDARY)
    incident = registry.record_occurrence(
        dimension=HealthDimension.EVIDENCE_FRESHNESS,
        root_condition="backpressure_consequence=DECLARE_GAP",
        severity=IncidentSeverity.WARNING,
        at=at,
    )

    sink = _FlakySink(fail_times=1)
    dispatcher = NotificationDispatcher(
        sink, max_attempts=3, repeat_interval=timedelta(minutes=5), escalate_after_repeats=1
    )

    first = dispatcher.notify(
        destination="ops-pager", severity=IncidentSeverity.WARNING, message="gap",
        dedup_key=incident.incident_id, at=at,
    )
    assert first.outcome is NotificationDeliveryOutcome.DELIVERED
    assert first.attempt_number == 2
    assert len(sink.calls) == 2

    duplicate = dispatcher.notify(
        destination="ops-pager", severity=IncidentSeverity.WARNING, message="gap",
        dedup_key=incident.incident_id, at=DomainTime(f.BOUNDARY + timedelta(seconds=1)),
    )
    assert duplicate.outcome is NotificationDeliveryOutcome.SUPPRESSED_DUPLICATE
    assert len(sink.calls) == 2

    escalated = dispatcher.notify(
        destination="ops-pager", severity=IncidentSeverity.WARNING, message="gap",
        dedup_key=incident.incident_id, at=DomainTime(f.BOUNDARY + timedelta(minutes=10)),
    )
    assert escalated.severity is IncidentSeverity.CRITICAL

    # Delivery activity never mutates canonical incident state: the
    # dispatcher exposes no incident-mutating method, and the registry's own
    # record is unaffected by notification attempts.
    assert not hasattr(dispatcher, "record_occurrence")
    assert registry.get(incident.incident_id) == incident


def test_external_dead_man_monitor_fires_when_heartbeat_missing():
    monitor = ExternalDeadManMonitor(expected_interval=timedelta(minutes=2))
    at0 = DomainTime(f.BOUNDARY)
    assert monitor.is_overdue(at=at0)
    monitor.record_heartbeat(at0)
    assert not monitor.is_overdue(at=DomainTime(f.BOUNDARY + timedelta(minutes=1)))
    assert monitor.is_overdue(at=DomainTime(f.BOUNDARY + timedelta(minutes=3)))


def _diagnostic(dimension: HealthDimension, incident_id: str, seq: int) -> DiagnosticRecord:
    return DiagnosticRecord(
        schema_version="runtime-diagnostic-record/v1",
        dimension=dimension,
        severity=IncidentSeverity.INFO,
        message=f"message-{seq}",
        environment="fake",
        run_id="sha256:" + "1" * 64,
        configuration_id=None,
        release_id=None,
        event_id=None,
        command_id=None,
        order_id=None,
        cycle_id=None,
        reconciliation_id=None,
        incident_id=incident_id,
        recorded_at=DomainTime(f.BOUNDARY + timedelta(seconds=seq)),
        fields=(("reason", f"reason-{seq}"),),
    )


def test_diagnostic_ring_enforces_rotation_and_label_cardinality_bounds():
    policy = DiagnosticRetentionPolicy(
        schema_version="runtime-diagnostic-retention-policy/v1",
        max_records=5,
        max_distinct_label_combinations=2,
    )
    ring = DiagnosticRing(policy)
    label_a = "sha256:" + "a" * 64
    label_b = "sha256:" + "b" * 64
    label_c = "sha256:" + "c" * 64

    ring.append(_diagnostic(HealthDimension.STORAGE, label_a, 1))
    ring.append(_diagnostic(HealthDimension.STORAGE, label_a, 2))
    ring.append(_diagnostic(HealthDimension.EVIDENCE_FRESHNESS, label_b, 3))
    # A third distinct label combination forces eviction of the oldest one to
    # respect the cardinality bound of 2.
    ring.append(_diagnostic(HealthDimension.SAFETY_POSTURE, label_c, 4))

    labels = {(record.dimension, record.incident_id) for record in ring.records()}
    assert len(labels) <= 2
    assert (HealthDimension.STORAGE, label_a) not in labels

    for seq in range(5, 12):
        ring.append(_diagnostic(HealthDimension.SAFETY_POSTURE, label_c, seq))
    assert len(ring.records()) <= policy.max_records
