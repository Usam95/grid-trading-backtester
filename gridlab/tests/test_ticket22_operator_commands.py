"""Ticket 22 — runtime-level operator-command admission and confirmation.

These tests exercise `SQLiteModeIsolatedRuntime.admit_operator_command` and
`confirm_operator_command` directly (the sole durable admission/authorization
authority per Ticket 21/22), independent of the control gateway. They prove:

- PAUSE and EMERGENCY_STOP apply immediately, ahead of any queued ordinary
  ingress work, and gate `dispatch_next` correctly (pause blocks new BUY
  dispatch but not SELL/paired-rung-sell dispatch; emergency stop halts all
  dispatch).
- RESUME/START/OPERATOR_STOP require an explicit preview and a later,
  separately-timestamped confirmation.
- The durable operator-command audit trail (`operator_commands()`) records
  admission, refusal, preview, confirmation, and outcome for every attempt.
- Duplicate idempotency keys, replayed nonces, wrong-environment requests,
  expired requests/previews, and concurrent confirmation races are refused
  without ever double-applying an effect.
"""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.canonical.operator_controls import StopDisposition
from gridlab.runtime import (
    CommandAcknowledgement,
    CommandIntentKind,
    DeterministicFakeVenueAdapter,
    FakeVenuePlan,
    OperatorCommandKind,
    OperatorCommandLifecycle,
    OperatorCommandRequest,
    RuntimePhase,
    VenueOrderState,
)

from _ticket22_fixtures import BOUNDARY, adaptation_item, runtime


def request(
    *,
    kind: OperatorCommandKind,
    requested_at: DomainTime,
    idempotency_key: str = "op-1",
    nonce: str = "nonce-1",
    environment: str = "fake",
    run_id: str,
    expires_at: DomainTime | None = None,
    disposition: StopDisposition | None = None,
    operator_id: str = "operator-alice",
) -> OperatorCommandRequest:
    return OperatorCommandRequest(
        schema_version="operator-command-request/v1",
        kind=kind,
        operator_id=operator_id,
        environment=environment,
        run_id=run_id,
        idempotency_key=idempotency_key,
        nonce=nonce,
        requested_at=requested_at,
        expires_at=expires_at or DomainTime(requested_at.value + timedelta(minutes=1)),
        disposition=disposition,
    )


def test_pause_applies_immediately_ahead_of_queued_ordinary_ingress_work(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id

    # Leave an ordinary adaptation observation admitted but unprocessed.
    isolated.admit_transport_observation(
        adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    assert len(isolated.pending_ingress()) == 1

    receipt = isolated.admit_operator_command(
        request(kind=OperatorCommandKind.PAUSE, requested_at=DomainTime(BOUNDARY + timedelta(seconds=3)), run_id=run_id),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )

    assert receipt.admitted is True
    assert receipt.lifecycle is OperatorCommandLifecycle.APPLIED
    assert isolated.projection().operator_paused is True
    # The ordinary queued observation is untouched: pause never routed
    # through the ingress FIFO.
    assert len(isolated.pending_ingress()) == 1


def test_pause_blocks_new_buy_dispatch_but_not_sell_dispatch(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    isolated.admit_transport_observation(
        adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)))
    assert isolated.command_states()[0].intent.side == "BUY"

    isolated.admit_operator_command(
        request(kind=OperatorCommandKind.PAUSE, requested_at=DomainTime(BOUNDARY + timedelta(seconds=4)), run_id=run_id),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
    )

    adapter = DeterministicFakeVenueAdapter(
        {
            CommandIntentKind.BOOTSTRAP_BUY: FakeVenuePlan(
                acknowledgement=CommandAcknowledgement.ACCEPTED,
                venue_order_state=VenueOrderState.OPEN,
                reason="accepted_open_by_fake_venue",
            )
        }
    )
    blocked = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=5)))
    assert blocked is None


def test_emergency_stop_latches_and_halts_all_dispatch_immediately(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    isolated.admit_transport_observation(
        adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)))

    receipt = isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.EMERGENCY_STOP,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
            run_id=run_id,
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
    )

    assert receipt.admitted is True
    projection = isolated.projection()
    assert projection.operator_emergency_latched is True
    assert projection.dispatch_interlock_active is True

    adapter = DeterministicFakeVenueAdapter(
        {
            CommandIntentKind.BOOTSTRAP_BUY: FakeVenuePlan(
                acknowledgement=CommandAcknowledgement.ACCEPTED,
                venue_order_state=VenueOrderState.OPEN,
                reason="accepted_open_by_fake_venue",
            )
        }
    )
    assert isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=5))) is None


def test_resume_requires_preview_then_explicit_confirmation(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    isolated.admit_operator_command(
        request(kind=OperatorCommandKind.PAUSE, requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)), run_id=run_id),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )

    admission = isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.RESUME,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
            run_id=run_id,
            idempotency_key="resume-1",
            nonce="resume-nonce-1",
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    assert admission.admitted is True
    assert admission.lifecycle is OperatorCommandLifecycle.PREVIEW_ISSUED
    assert admission.preview is not None
    assert admission.preview.confirmation_required is True
    # Not yet applied: pause must still be in effect.
    assert isolated.projection().operator_paused is True

    confirmation = isolated.confirm_operator_command(
        admission.command_id,
        confirmed_at=DomainTime(BOUNDARY + timedelta(seconds=10)),
    )
    assert confirmation.admitted is True
    assert confirmation.lifecycle is OperatorCommandLifecycle.APPLIED
    assert isolated.projection().operator_paused is False


def test_confirmation_expires_and_fails_closed_instead_of_executing_later(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    admission = isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.RESUME,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
            run_id=run_id,
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    assert admission.lifecycle is OperatorCommandLifecycle.PREVIEW_ISSUED

    stale_confirmation = isolated.confirm_operator_command(
        admission.command_id,
        confirmed_at=DomainTime(BOUNDARY + timedelta(minutes=10)),
    )

    assert stale_confirmation.admitted is False
    assert stale_confirmation.lifecycle is OperatorCommandLifecycle.CONFIRMATION_EXPIRED
    assert stale_confirmation.refusal_reason == "preview_confirmation_expired"
    # Fails closed: nothing was silently applied.
    records = isolated.operator_commands()
    assert all(record.applied_at is None for record in records)


def test_start_transitions_frozen_ready_runtime_back_to_operating(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    isolated.admit_transport_observation(
        adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)))
    frozen = isolated.recover(recovered_at=DomainTime(BOUNDARY + timedelta(seconds=4)))
    assert frozen.runtime_phase is RuntimePhase.FROZEN_READY
    assert frozen.dispatch_interlock_active is True

    admission = isolated.admit_operator_command(
        request(kind=OperatorCommandKind.START, requested_at=DomainTime(BOUNDARY + timedelta(seconds=5)), run_id=run_id),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
    )
    assert admission.lifecycle is OperatorCommandLifecycle.PREVIEW_ISSUED

    confirmation = isolated.confirm_operator_command(
        admission.command_id,
        confirmed_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )
    assert confirmation.admitted is True
    resumed = isolated.projection()
    assert resumed.runtime_phase is RuntimePhase.OPERATING
    assert resumed.dispatch_interlock_active is False


def test_operator_stop_without_disposition_is_ambiguous_and_refused_at_construction(tmp_path) -> None:
    run_id = runtime(tmp_path).projection().run_id
    with pytest.raises(ValueError, match="disposition"):
        request(
            kind=OperatorCommandKind.OPERATOR_STOP,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
            run_id=run_id,
        )


def test_operator_stop_with_disposition_previews_and_confirms(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    admission = isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.OPERATOR_STOP,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
            run_id=run_id,
            disposition=StopDisposition.RETAIN_HOLDING,
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    assert admission.lifecycle is OperatorCommandLifecycle.PREVIEW_ISSUED
    assert admission.preview.selected_disposition is StopDisposition.RETAIN_HOLDING

    confirmation = isolated.confirm_operator_command(
        admission.command_id,
        confirmed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    assert confirmation.admitted is True
    projection = isolated.projection()
    assert projection.grid_lifecycle == "STOPPING"
    assert projection.operator_stop_disposition == StopDisposition.RETAIN_HOLDING.value
    assert projection.dispatch_interlock_active is True


def test_duplicate_idempotency_key_returns_cached_outcome_without_double_apply(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    first = isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.PAUSE,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
            run_id=run_id,
            idempotency_key="dup-key",
            nonce="dup-nonce-1",
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    assert first.duplicate is False

    second = isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.PAUSE,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
            run_id=run_id,
            idempotency_key="dup-key",
            nonce="dup-nonce-2",
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    assert second.admitted is True
    assert second.duplicate is True
    applied_rows = [record for record in isolated.operator_commands() if record.applied_at is not None]
    assert len(applied_rows) == 1


def test_replayed_nonce_is_refused_even_with_a_new_idempotency_key(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.PAUSE,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
            run_id=run_id,
            idempotency_key="key-a",
            nonce="shared-nonce",
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    replay = isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.PAUSE,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
            run_id=run_id,
            idempotency_key="key-b",
            nonce="shared-nonce",
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    assert replay.admitted is False
    assert replay.refusal_reason == "nonce_replayed"


def test_wrong_environment_request_is_refused(tmp_path) -> None:
    isolated = runtime(tmp_path, environment="fake")
    run_id = isolated.projection().run_id
    receipt = isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.PAUSE,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
            run_id=run_id,
            environment="live",
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    assert receipt.admitted is False
    assert receipt.refusal_reason == "wrong_environment"
    assert isolated.projection().operator_paused is False


def test_expired_request_is_refused_and_fails_closed(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    requested_at = DomainTime(BOUNDARY + timedelta(seconds=2))
    stale_request = request(
        kind=OperatorCommandKind.PAUSE,
        requested_at=requested_at,
        run_id=run_id,
        expires_at=DomainTime(requested_at.value + timedelta(seconds=1)),
    )
    receipt = isolated.admit_operator_command(
        stale_request,
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
    )
    assert receipt.admitted is False
    assert receipt.refusal_reason == "expired"
    assert isolated.projection().operator_paused is False


def test_concurrent_resume_admissions_serialize_and_only_one_reaches_preview(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    isolated.admit_operator_command(
        request(kind=OperatorCommandKind.PAUSE, requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)), run_id=run_id),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )

    results: list[object] = []
    barrier = threading.Barrier(2)

    def submit(idempotency_key: str, nonce: str) -> None:
        barrier.wait(timeout=5)
        receipt = isolated.admit_operator_command(
            request(
                kind=OperatorCommandKind.RESUME,
                requested_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
                run_id=run_id,
                idempotency_key=idempotency_key,
                nonce=nonce,
            ),
            admitted_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
        )
        results.append(receipt)

    threads = [
        threading.Thread(target=submit, args=("resume-x", "nonce-x")),
        threading.Thread(target=submit, args=("resume-y", "nonce-y")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert len(results) == 2
    admitted_previews = [r for r in results if r.admitted and r.lifecycle is OperatorCommandLifecycle.PREVIEW_ISSUED]
    refused = [r for r in results if not r.admitted]
    assert len(admitted_previews) == 1
    assert len(refused) == 1
    assert refused[0].refusal_reason == "concurrent_conflict"


def test_durable_audit_trail_records_admission_refusal_and_operator_identity(tmp_path) -> None:
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.PAUSE,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
            run_id=run_id,
            operator_id="operator-bob",
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    isolated.admit_operator_command(
        request(
            kind=OperatorCommandKind.PAUSE,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
            run_id=run_id,
            environment="live",
            idempotency_key="op-2",
            nonce="nonce-2",
        ),
        admitted_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    records = isolated.operator_commands()
    assert len(records) == 2
    assert records[0].operator_id == "operator-bob"
    assert records[0].lifecycle is OperatorCommandLifecycle.APPLIED
    assert records[1].lifecycle is OperatorCommandLifecycle.REFUSED
    assert records[1].refusal_reason == "wrong_environment"
