from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import _ticket22_fixtures as f
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime import (
    EvidenceHold,
    RecoverablePoint,
    RecoverablePointKind,
    RecoverablePointStatus,
    RuntimePhase,
    SQLiteModeIsolatedRuntime,
    capture_recoverable_point,
    evaluate_retention,
    measure_protection,
    publish_recoverable_point,
    recoverable_point_due,
    restore_recoverable_point,
    run_disaster_recovery_drill,
    run_isolated_restore_drill,
)


UTC = timezone.utc
RELEASE_ID = "sha256:" + "7" * 64


def _runtime(tmp_path: Path) -> tuple[Path, object, SQLiteModeIsolatedRuntime]:
    source_db_path = tmp_path / "online-runtime.db"
    seed = f.runtime_seed(
        run_id=content_identity("ticket-30-runtime/v1", {"source_db": str(source_db_path)})
    )
    runtime = SQLiteModeIsolatedRuntime(source_db_path, seed=seed, ingress_policy=f.ingress_policy())
    return source_db_path, seed, runtime


def _admit_tail(runtime: SQLiteModeIsolatedRuntime, *, event_time: datetime) -> object:
    return runtime.admit_transport_observation(
        f.adaptation_item(event_time=event_time),
        committed_at=DomainTime(event_time + timedelta(seconds=1)),
    )


def _capture_point(
    source_db_path: Path,
    object_path: Path,
    *,
    kind: RecoverablePointKind,
    captured_at: datetime,
) -> RecoverablePoint:
    captured = capture_recoverable_point(
        source_db_path,
        object_path,
        kind=kind,
        captured_at=captured_at,
        release_identity=RELEASE_ID,
    )
    return publish_recoverable_point(captured, published_at=captured_at + timedelta(minutes=1))


def _restore(
    points: list[RecoverablePoint],
    *,
    target_path: Path,
    seed: object,
    started_at: datetime,
    finished_at: datetime,
    expected_schema_identity: str,
    late_evidence=(),
    venue_evidence_available: bool = True,
    trading_credentials_present: bool = False,
    reconcile=None,
):
    return restore_recoverable_point(
        points,
        target_path=target_path,
        seed=seed,
        ingress_policy=f.ingress_policy(),
        expected_schema_identity=expected_schema_identity,
        expected_release_identity=RELEASE_ID,
        started_at=started_at,
        finished_at=finished_at,
        late_evidence=late_evidence,
        venue_evidence_available=venue_evidence_available,
        reconcile=reconcile,
        trading_credentials_present=trading_credentials_present,
    )


def _published_variant(
    point: RecoverablePoint,
    *,
    kind: RecoverablePointKind,
    point_key: str,
    published_at: datetime,
    retention_deadline: datetime | None,
) -> RecoverablePoint:
    return replace(
        point,
        point_id=content_identity("recoverable-point/v1", {"kind": point_key}),
        kind=kind,
        status=RecoverablePointStatus.PUBLISHED,
        published_at=published_at,
        retention_deadline=retention_deadline,
    )


def test_backup_due_tracks_changed_state_and_nominal_cadence(tmp_path: Path) -> None:
    source_db_path, seed, runtime = _runtime(tmp_path)
    start = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)
    _admit_tail(runtime, event_time=start)
    point = _capture_point(
        source_db_path,
        tmp_path / "point.sqlite",
        kind=RecoverablePointKind.DAILY,
        captured_at=start,
    )
    advanced = replace(
        point.protected_position,
        processing_sequence=point.protected_position.processing_sequence + 1,
        committed_at=point.protected_position.committed_at + timedelta(minutes=10),
    )

    due = recoverable_point_due(
        current_position=advanced,
        last_point=point,
        last_backup_at=point.published_at,
        now=point.published_at + timedelta(minutes=10),
    )
    not_elapsed = recoverable_point_due(
        current_position=advanced,
        last_point=point,
        last_backup_at=point.published_at,
        now=point.published_at + timedelta(minutes=9),
    )
    unchanged = recoverable_point_due(
        current_position=point.protected_position,
        last_point=point,
        last_backup_at=point.published_at,
        now=point.published_at + timedelta(minutes=10),
    )

    assert seed.environment == "fake"
    assert due.due is True
    assert due.protected_state_advanced is True
    assert due.cadence_elapsed is True
    assert not_elapsed.due is False
    assert unchanged.due is False


@pytest.mark.parametrize(
    ("mutate", "expected_reason"),
    [
        (lambda point: replace(point, status=RecoverablePointStatus.CAPTURED), "point-not-published"),
        (lambda point: replace(point, reader_verified=False), "point-unverified"),
        (lambda point: replace(point, release_identity="sha256:" + "9" * 64), "incompatible-release"),
    ],
)
def test_restore_rejects_partial_corrupt_incompatible_and_unverified_points_without_overwriting_target(
    tmp_path: Path,
    mutate,
    expected_reason: str,
) -> None:
    source_db_path, seed, runtime = _runtime(tmp_path)
    start = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)
    _admit_tail(runtime, event_time=start)
    point = _capture_point(
        source_db_path,
        tmp_path / "point.sqlite",
        kind=RecoverablePointKind.DAILY,
        captured_at=start,
    )
    candidate = mutate(point)
    target_path = tmp_path / "restore-target.sqlite"
    target_path.write_bytes(b"keep")

    outcome = _restore(
        [candidate],
        target_path=target_path,
        seed=seed,
        started_at=start,
        finished_at=start + timedelta(minutes=1),
        expected_schema_identity=point.schema_identity,
    )

    assert outcome.accepted is False
    assert outcome.selected_point_id is None
    assert expected_reason in ",".join(outcome.reasons + tuple(reason for _, reason in outcome.rejection_reasons))
    assert target_path.read_bytes() == b"keep"


def test_restore_rejects_checksum_corruption_without_overwriting_target(tmp_path: Path) -> None:
    source_db_path, seed, runtime = _runtime(tmp_path)
    start = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)
    _admit_tail(runtime, event_time=start)
    point = _capture_point(
        source_db_path,
        tmp_path / "point.sqlite",
        kind=RecoverablePointKind.DAILY,
        captured_at=start,
    )
    point.object_path.write_bytes(point.object_path.read_bytes() + b"tamper")
    target_path = tmp_path / "restore-target.sqlite"
    target_path.write_bytes(b"keep")

    outcome = _restore(
        [point],
        target_path=target_path,
        seed=seed,
        started_at=start,
        finished_at=start + timedelta(minutes=1),
        expected_schema_identity=point.schema_identity,
    )

    assert outcome.accepted is False
    assert any("checksum-mismatch" in reason for _, reason in outcome.rejection_reasons)
    assert target_path.read_bytes() == b"keep"


def test_restore_newest_point_reaches_frozen_ready_with_late_evidence_and_reconcile(
    tmp_path: Path,
) -> None:
    source_db_path, seed, runtime = _runtime(tmp_path)
    start = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)
    _admit_tail(runtime, event_time=start)
    point = _capture_point(
        source_db_path,
        tmp_path / "newest.sqlite",
        kind=RecoverablePointKind.POST_CHANGE,
        captured_at=start,
    )
    late_item = f.adaptation_item(event_time=start + timedelta(minutes=2))
    reconcile_calls: list[int] = []

    def reconcile(target_runtime: SQLiteModeIsolatedRuntime) -> str:
        reconcile_calls.append(target_runtime.projection().processing_sequence)
        case = target_runtime.reconciliation_case(
            evaluated_at=DomainTime(start + timedelta(minutes=12)),
            runtime_phase=RuntimePhase.FROZEN_READY,
            dispatch_interlock_active=True,
        )
        assert case.runtime_phase == RuntimePhase.FROZEN_READY
        return "RECONCILED"

    outcome = _restore(
        [point],
        target_path=tmp_path / "newest-restore.sqlite",
        seed=seed,
        started_at=start + timedelta(minutes=2),
        finished_at=start + timedelta(minutes=12),
        expected_schema_identity=point.schema_identity,
        late_evidence=[(late_item, DomainTime(start + timedelta(minutes=2, seconds=1)))],
        reconcile=reconcile,
    )

    assert outcome.accepted is True
    assert outcome.final_runtime_phase == "FROZEN_READY"
    assert outcome.dispatch_interlock_active is True
    assert outcome.late_evidence_admitted == (late_item.item_id,)
    assert outcome.replayed_tail_length >= 1
    assert outcome.invariants_ok is True
    assert outcome.reconciliation_state == "RECONCILED"
    assert outcome.used_fallback is False
    assert reconcile_calls == [outcome.replayed_tail_length]


def test_restore_older_point_reaches_frozen_ready_with_late_evidence_and_reconcile(
    tmp_path: Path,
) -> None:
    source_db_path, seed, runtime = _runtime(tmp_path)
    start = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)
    _admit_tail(runtime, event_time=start)
    older = _capture_point(
        source_db_path,
        tmp_path / "older.sqlite",
        kind=RecoverablePointKind.PRE_CHANGE,
        captured_at=start,
    )
    _admit_tail(runtime, event_time=start + timedelta(minutes=1))
    newer = _capture_point(
        source_db_path,
        tmp_path / "newer.sqlite",
        kind=RecoverablePointKind.POST_CHANGE,
        captured_at=start + timedelta(minutes=1),
    )
    late_item = f.adaptation_item(event_time=start + timedelta(minutes=2))
    reconcile_calls: list[int] = []

    def reconcile(target_runtime: SQLiteModeIsolatedRuntime) -> str:
        reconcile_calls.append(target_runtime.projection().processing_sequence)
        case = target_runtime.reconciliation_case(
            evaluated_at=DomainTime(start + timedelta(minutes=18)),
            runtime_phase=RuntimePhase.FROZEN_READY,
            dispatch_interlock_active=True,
        )
        assert case.runtime_phase == RuntimePhase.FROZEN_READY
        return "RECONCILED"

    outcome = _restore(
        [
            replace(newer, release_identity="sha256:" + "a" * 64),
            older,
        ],
        target_path=tmp_path / "older-restore.sqlite",
        seed=seed,
        started_at=start + timedelta(minutes=2),
        finished_at=start + timedelta(minutes=18),
        expected_schema_identity=newer.schema_identity,
        late_evidence=[(late_item, DomainTime(start + timedelta(minutes=2, seconds=1)))],
        reconcile=reconcile,
    )

    assert outcome.accepted is True
    assert outcome.final_runtime_phase == "FROZEN_READY"
    assert outcome.dispatch_interlock_active is True
    assert outcome.late_evidence_admitted == (late_item.item_id,)
    assert outcome.replayed_tail_length >= 1
    assert outcome.invariants_ok is True
    assert outcome.reconciliation_state == "RECONCILED"
    assert outcome.used_fallback is True
    assert outcome.selected_point_id == older.point_id
    assert reconcile_calls == [outcome.replayed_tail_length]


def test_restore_reports_credential_isolation(tmp_path: Path) -> None:
    source_db_path, seed, runtime = _runtime(tmp_path)
    start = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)
    _admit_tail(runtime, event_time=start)
    point = _capture_point(
        source_db_path,
        tmp_path / "credential.sqlite",
        kind=RecoverablePointKind.REFERENCE,
        captured_at=start,
    )

    credential_failure = _restore(
        [point],
        target_path=tmp_path / "credential-restore.sqlite",
        seed=seed,
        started_at=start,
        finished_at=start + timedelta(minutes=10),
        expected_schema_identity=point.schema_identity,
        trading_credentials_present=True,
    )

    assert credential_failure.accepted is False
    assert credential_failure.credential_isolation_verified is False


def test_restore_missing_venue_evidence_stays_fail_closed(tmp_path: Path) -> None:
    source_db_path, seed, runtime = _runtime(tmp_path)
    start = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)
    _admit_tail(runtime, event_time=start)
    point = _capture_point(
        source_db_path,
        tmp_path / "point.sqlite",
        kind=RecoverablePointKind.REFERENCE,
        captured_at=start,
    )

    credential_failure = _restore(
        [point],
        target_path=tmp_path / "credential-restore.sqlite",
        seed=seed,
        started_at=start,
        finished_at=start + timedelta(minutes=10),
        expected_schema_identity=point.schema_identity,
        trading_credentials_present=True,
    )
    no_venue_evidence = _restore(
        [point],
        target_path=tmp_path / "venue-restore.sqlite",
        seed=seed,
        started_at=start,
        finished_at=start + timedelta(minutes=10),
        expected_schema_identity=point.schema_identity,
        late_evidence=(),
        venue_evidence_available=False,
    )

    assert no_venue_evidence.accepted is True
    assert no_venue_evidence.reconciliation_state == "PENDING_EVIDENCE"


def test_protection_boundary_trips_at_rpo_and_retention_honours_holds(tmp_path: Path) -> None:
    source_db_path, _, runtime = _runtime(tmp_path)
    start = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)
    _admit_tail(runtime, event_time=start)
    point = _capture_point(
        source_db_path,
        tmp_path / "point.sqlite",
        kind=RecoverablePointKind.ROUTINE,
        captured_at=start,
    )
    current_14_59 = replace(
        point.protected_position,
        processing_sequence=point.protected_position.processing_sequence + 1,
        committed_at=point.protected_position.committed_at + timedelta(minutes=14, seconds=59),
    )
    current_15 = replace(
        point.protected_position,
        processing_sequence=point.protected_position.processing_sequence + 1,
        committed_at=point.protected_position.committed_at + timedelta(minutes=15),
    )

    within = measure_protection([point], current_14_59, measured_at=start + timedelta(minutes=14, seconds=59))
    boundary = measure_protection([point], current_15, measured_at=start + timedelta(minutes=15))

    held_point = _published_variant(
        point,
        kind=RecoverablePointKind.ROUTINE,
        point_key="routine-held",
        published_at=start + timedelta(minutes=1),
        retention_deadline=start + timedelta(hours=1),
    )
    expired_routine = _published_variant(
        point,
        kind=RecoverablePointKind.ROUTINE,
        point_key="routine-expired",
        published_at=start - timedelta(days=2),
        retention_deadline=start - timedelta(days=1),
    )
    expired_daily = _published_variant(
        point,
        kind=RecoverablePointKind.DAILY,
        point_key="daily-old",
        published_at=start + timedelta(minutes=1),
        retention_deadline=start + timedelta(days=30, minutes=1),
    )
    newer_daily = _published_variant(
        point,
        kind=RecoverablePointKind.DAILY,
        point_key="daily-new",
        published_at=start + timedelta(hours=1),
        retention_deadline=start + timedelta(days=30, hours=1),
    )
    hold = EvidenceHold(
        schema_version="evidence-preservation-hold/v1",
        hold_id="sha256:" + "b" * 64,
        reason="incident-review",
        actor="operator-1",
        started_at=start - timedelta(minutes=1),
        expires_at=start + timedelta(days=3),
        content_identities=(held_point.point_id,),
    )
    retention = evaluate_retention(
        [
            held_point,
            expired_routine,
            expired_daily,
            newer_daily,
            _published_variant(
                point,
                kind=RecoverablePointKind.PRE_CHANGE,
                point_key="pre-change",
                published_at=start + timedelta(minutes=1),
                retention_deadline=None,
            ),
            _published_variant(
                point,
                kind=RecoverablePointKind.POST_CHANGE,
                point_key="post-change",
                published_at=start + timedelta(minutes=1),
                retention_deadline=None,
            ),
            _published_variant(
                point,
                kind=RecoverablePointKind.FALLBACK,
                point_key="fallback",
                published_at=start + timedelta(minutes=1),
                retention_deadline=None,
            ),
            _published_variant(
                point,
                kind=RecoverablePointKind.REFERENCE,
                point_key="reference",
                published_at=start + timedelta(minutes=1),
                retention_deadline=None,
            ),
        ],
        now=start + timedelta(days=2),
        holds=[hold],
    )

    assert within.within_rpo is True
    assert within.protection_failure is False
    assert boundary.within_rpo is False
    assert boundary.protection_failure is True
    assert held_point.point_id in retention.retained_point_ids
    assert held_point.point_id in retention.held_point_ids
    assert expired_routine.point_id in retention.expired_point_ids
    assert expired_daily.point_id in retention.expired_point_ids
    assert newer_daily.point_id in retention.retained_point_ids
    assert {held_point.point_id, expired_daily.point_id, newer_daily.point_id}.issubset(
        {point_id for point_id, _ in retention.reasons}
    )


def test_weekly_isolated_and_full_disaster_drills_emit_identified_reports(tmp_path: Path) -> None:
    source_db_path, seed, runtime = _runtime(tmp_path)
    start = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)
    _admit_tail(runtime, event_time=start)
    older = _capture_point(
        source_db_path,
        tmp_path / "older.sqlite",
        kind=RecoverablePointKind.PRE_CHANGE,
        captured_at=start,
    )
    _admit_tail(runtime, event_time=start + timedelta(minutes=1))
    newer = _capture_point(
        source_db_path,
        tmp_path / "newer.sqlite",
        kind=RecoverablePointKind.POST_CHANGE,
        captured_at=start + timedelta(minutes=1),
    )

    isolated = run_isolated_restore_drill(
        newer,
        target_path=tmp_path / "isolated-drill.sqlite",
        seed=seed,
        ingress_policy=f.ingress_policy(),
        expected_schema_identity=newer.schema_identity,
        expected_release_identity=RELEASE_ID,
        started_at=start,
        finished_at=start + timedelta(minutes=20),
    )
    disaster = run_disaster_recovery_drill(
        newer,
        older,
        newest_target_path=tmp_path / "newest-drill.sqlite",
        fallback_target_path=tmp_path / "fallback-drill.sqlite",
        seed=seed,
        ingress_policy=f.ingress_policy(),
        expected_schema_identity=newer.schema_identity,
        expected_release_identity=RELEASE_ID,
        started_at=start,
        newest_finished_at=start + timedelta(minutes=25),
        fallback_finished_at=start + timedelta(minutes=35),
    )

    assert isolated.report_id.startswith("sha256:")
    assert isolated.passed is True
    assert isolated.rto <= timedelta(minutes=60)
    assert disaster.report_id.startswith("sha256:")
    assert disaster.passed is True
    assert disaster.fallback_proven is True
    assert disaster.rto <= timedelta(minutes=60)
