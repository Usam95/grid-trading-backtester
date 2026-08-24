"""Ticket 22 — control gateway session/auth/scope enforcement, end-to-end.

These are end-to-end tests: a real `SQLiteModeIsolatedRuntime` is exercised
through `ControlGateway`, proving the gateway is a thin, fail-closed
forwarder rather than a second authority. Six adversarial categories are each
covered explicitly and are the acceptance-critical proof for Ticket 22:

- duplicate (same idempotency key, new nonce -> cached outcome, no re-apply)
- expired (stale session cannot execute a queued command later)
- wrong-environment (gateway scope check refuses before the runtime is called)
- concurrent (two operators racing a confirmation-required command)
- unauthorized (unknown session, CSRF/origin mismatch, read-only role)
- ambiguous (OPERATOR_STOP with no disposition is refused before the runtime)

Plus: a read-only viewer can read the projection but never escalates to
command execution.
"""

from __future__ import annotations

import threading
from datetime import timedelta

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime import OperatorCommandKind, OperatorCommandLifecycle
from gridlab.runtime.gateway import (
    ControlGateway,
    GatewayRefusalReason,
    GatewaySession,
    GatewaySessionStore,
    OperatorIdentity,
    OperatorRole,
)

from _ticket22_fixtures import BOUNDARY, runtime

ENVIRONMENT = "fake"
ALLOCATION_ID = "sha256:" + "a" * 64
ORIGIN = "https://operator.local.invalid"


def session_id(label: str) -> str:
    return content_identity("gateway-session/v1", {"label": label})


def make_session(
    *,
    label: str,
    run_id: str,
    role: OperatorRole = OperatorRole.OPERATOR,
    issued_at: DomainTime = DomainTime(BOUNDARY),
    expires_at: DomainTime = DomainTime(BOUNDARY + timedelta(minutes=5)),
    origin: str = ORIGIN,
    csrf_token: str = "csrf-token-1",
    environment: str = ENVIRONMENT,
    allocation_id: str = ALLOCATION_ID,
) -> GatewaySession:
    return GatewaySession(
        schema_version="gateway-session/v1",
        session_id=session_id(label),
        operator=OperatorIdentity(operator_id=f"operator-{label}", display_name=label.title(), role=role),
        environment=environment,
        run_id=run_id,
        allocation_id=allocation_id,
        expected_origin=origin,
        csrf_token=csrf_token,
        issued_at=issued_at,
        expires_at=expires_at,
    )


def make_gateway(tmp_path):
    isolated = runtime(tmp_path)
    run_id = isolated.projection().run_id
    sessions = GatewaySessionStore()
    gateway = ControlGateway(isolated, sessions)
    return isolated, sessions, gateway, run_id


def submit_pause(gateway, session, run_id, *, at, idempotency_key="op-1", nonce="nonce-1", origin=ORIGIN, csrf_token="csrf-token-1"):
    return gateway.submit_command(
        session_id=session.session_id,
        csrf_token=csrf_token,
        origin=origin,
        nonce=nonce,
        idempotency_key=idempotency_key,
        kind=OperatorCommandKind.PAUSE,
        environment=session.environment,
        run_id=run_id,
        allocation_id=session.allocation_id,
        requested_at=at,
        expires_at=DomainTime(at.value + timedelta(minutes=1)),
    )


# ---------------------------------------------------------------------------
# 1. duplicate
# ---------------------------------------------------------------------------


def test_duplicate_submission_returns_cached_outcome_without_reapplying(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    session = make_session(label="alice", run_id=run_id)
    sessions.put(session)

    first = submit_pause(gateway, session, run_id, at=DomainTime(BOUNDARY + timedelta(seconds=2)))
    second = submit_pause(
        gateway,
        session,
        run_id,
        at=DomainTime(BOUNDARY + timedelta(seconds=3)),
        nonce="nonce-2",
    )

    assert first.admitted is True
    assert first.receipt.duplicate is False
    assert second.admitted is True
    assert second.receipt.duplicate is True
    applied = [r for r in isolated.operator_commands() if r.applied_at is not None]
    assert len(applied) == 1


# ---------------------------------------------------------------------------
# 2. expired
# ---------------------------------------------------------------------------


def test_expired_session_cannot_queue_a_command_for_later_execution(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    session = make_session(
        label="alice",
        run_id=run_id,
        issued_at=DomainTime(BOUNDARY),
        expires_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
    )
    sessions.put(session)

    # The operator's browser goes stale/disconnected; by the time the
    # request actually lands, the session has expired.
    outcome = submit_pause(gateway, session, run_id, at=DomainTime(BOUNDARY + timedelta(seconds=30)))

    assert outcome.admitted is False
    assert outcome.refusal_reason == GatewayRefusalReason.SESSION_EXPIRED.value
    assert isolated.projection().operator_paused is False
    assert isolated.operator_commands() == ()


def test_expired_session_also_cannot_confirm_a_previously_issued_preview(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    session = make_session(
        label="alice",
        run_id=run_id,
        issued_at=DomainTime(BOUNDARY),
        expires_at=DomainTime(BOUNDARY + timedelta(seconds=10)),
    )
    sessions.put(session)

    admission = gateway.submit_command(
        session_id=session.session_id,
        csrf_token="csrf-token-1",
        origin=ORIGIN,
        nonce="resume-nonce",
        idempotency_key="resume-key",
        kind=OperatorCommandKind.RESUME,
        environment=session.environment,
        run_id=run_id,
        allocation_id=session.allocation_id,
        requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
        expires_at=DomainTime(BOUNDARY + timedelta(minutes=1)),
    )
    assert admission.admitted is True

    # Session has since gone stale; the operator's browser reconnects late
    # and tries to confirm.
    confirmation = gateway.confirm_command(
        session_id=session.session_id,
        csrf_token="csrf-token-1",
        origin=ORIGIN,
        environment=session.environment,
        run_id=run_id,
        allocation_id=session.allocation_id,
        command_id=admission.receipt.command_id,
        confirmed_at=DomainTime(BOUNDARY + timedelta(seconds=20)),
    )

    assert confirmation.admitted is False
    assert confirmation.refusal_reason == GatewayRefusalReason.SESSION_EXPIRED.value
    # Never reached the runtime's confirm path: still just previewed.
    records = isolated.operator_commands()
    assert len(records) == 1
    assert records[0].lifecycle is OperatorCommandLifecycle.PREVIEW_ISSUED


# ---------------------------------------------------------------------------
# 3. wrong-environment
# ---------------------------------------------------------------------------


def test_wrong_environment_scope_is_refused_before_the_runtime_is_called(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    session = make_session(label="alice", run_id=run_id, environment="live")
    sessions.put(session)

    outcome = gateway.submit_command(
        session_id=session.session_id,
        csrf_token="csrf-token-1",
        origin=ORIGIN,
        nonce="nonce-1",
        idempotency_key="op-1",
        kind=OperatorCommandKind.PAUSE,
        environment=ENVIRONMENT,  # the actual runtime's environment
        run_id=run_id,
        allocation_id=session.allocation_id,
        requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
        expires_at=DomainTime(BOUNDARY + timedelta(minutes=1)),
    )

    assert outcome.admitted is False
    assert outcome.refusal_reason == GatewayRefusalReason.SCOPE_MISMATCH.value
    assert isolated.operator_commands() == ()


# ---------------------------------------------------------------------------
# 4. concurrent
# ---------------------------------------------------------------------------


def test_concurrent_operators_racing_a_confirmation_required_command_serialize_correctly(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    alice = make_session(label="alice", run_id=run_id, csrf_token="csrf-alice")
    bob = make_session(label="bob", run_id=run_id, csrf_token="csrf-bob")
    sessions.put(alice)
    sessions.put(bob)
    submit_pause(gateway, alice, run_id, at=DomainTime(BOUNDARY + timedelta(seconds=2)))

    results: list[object] = []
    barrier = threading.Barrier(2)

    def resume(session, idempotency_key: str, nonce: str) -> None:
        barrier.wait(timeout=5)
        outcome = gateway.submit_command(
            session_id=session.session_id,
            csrf_token=session.csrf_token,
            origin=ORIGIN,
            nonce=nonce,
            idempotency_key=idempotency_key,
            kind=OperatorCommandKind.RESUME,
            environment=session.environment,
            run_id=run_id,
            allocation_id=session.allocation_id,
            requested_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
            expires_at=DomainTime(BOUNDARY + timedelta(minutes=1)),
        )
        results.append(outcome)

    threads = [
        threading.Thread(target=resume, args=(alice, "resume-alice", "nonce-alice")),
        threading.Thread(target=resume, args=(bob, "resume-bob", "nonce-bob")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert len(results) == 2
    admitted = [r for r in results if r.admitted]
    refused = [r for r in results if not r.admitted]
    assert len(admitted) == 1
    assert len(refused) == 1
    assert "concurrent_conflict" in refused[0].refusal_reason


# ---------------------------------------------------------------------------
# 5. unauthorized
# ---------------------------------------------------------------------------


def test_unknown_session_is_refused(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    outcome = gateway.submit_command(
        session_id="sha256:" + "9" * 64,
        csrf_token="csrf-token-1",
        origin=ORIGIN,
        nonce="nonce-1",
        idempotency_key="op-1",
        kind=OperatorCommandKind.PAUSE,
        environment=ENVIRONMENT,
        run_id=run_id,
        allocation_id=ALLOCATION_ID,
        requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
        expires_at=DomainTime(BOUNDARY + timedelta(minutes=1)),
    )
    assert outcome.admitted is False
    assert outcome.refusal_reason == GatewayRefusalReason.UNKNOWN_SESSION.value
    assert isolated.operator_commands() == ()


def test_csrf_mismatch_is_refused(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    session = make_session(label="alice", run_id=run_id)
    sessions.put(session)
    outcome = submit_pause(gateway, session, run_id, at=DomainTime(BOUNDARY + timedelta(seconds=2)), csrf_token="wrong-token")
    assert outcome.admitted is False
    assert outcome.refusal_reason == GatewayRefusalReason.CSRF_MISMATCH.value
    assert isolated.operator_commands() == ()


def test_origin_mismatch_is_refused(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    session = make_session(label="alice", run_id=run_id)
    sessions.put(session)
    outcome = submit_pause(
        gateway, session, run_id, at=DomainTime(BOUNDARY + timedelta(seconds=2)), origin="https://evil.invalid"
    )
    assert outcome.admitted is False
    assert outcome.refusal_reason == GatewayRefusalReason.ORIGIN_MISMATCH.value
    assert isolated.operator_commands() == ()


def test_read_only_viewer_cannot_escalate_to_command_execution(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    viewer = make_session(label="viewer", run_id=run_id, role=OperatorRole.VIEWER)
    sessions.put(viewer)

    outcome = submit_pause(gateway, viewer, run_id, at=DomainTime(BOUNDARY + timedelta(seconds=2)))

    assert outcome.admitted is False
    assert outcome.refusal_reason == GatewayRefusalReason.READ_ONLY_ROLE.value
    assert isolated.operator_commands() == ()

    # But the same viewer session CAN read the projection.
    read = gateway.read_projection(
        session_id=viewer.session_id,
        origin=ORIGIN,
        environment=viewer.environment,
        run_id=run_id,
        allocation_id=viewer.allocation_id,
        at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    assert read.authorized is True
    assert read.projection is not None


def test_revoked_session_is_refused(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    session = make_session(label="alice", run_id=run_id)
    sessions.put(session)
    sessions.revoke(session.session_id)

    outcome = submit_pause(gateway, session, run_id, at=DomainTime(BOUNDARY + timedelta(seconds=2)))

    assert outcome.admitted is False
    assert outcome.refusal_reason == GatewayRefusalReason.SESSION_REVOKED.value


# ---------------------------------------------------------------------------
# 6. ambiguous
# ---------------------------------------------------------------------------


def test_operator_stop_without_disposition_is_refused_as_ambiguous_before_the_runtime(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    session = make_session(label="alice", run_id=run_id)
    sessions.put(session)

    outcome = gateway.submit_command(
        session_id=session.session_id,
        csrf_token="csrf-token-1",
        origin=ORIGIN,
        nonce="nonce-1",
        idempotency_key="op-1",
        kind=OperatorCommandKind.OPERATOR_STOP,
        environment=session.environment,
        run_id=run_id,
        allocation_id=session.allocation_id,
        requested_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
        expires_at=DomainTime(BOUNDARY + timedelta(minutes=1)),
        disposition=None,
    )

    assert outcome.admitted is False
    assert outcome.refusal_reason == GatewayRefusalReason.AMBIGUOUS_REQUEST.value
    assert isolated.operator_commands() == ()


# ---------------------------------------------------------------------------
# Read-only projections remain available without implying command authority.
# ---------------------------------------------------------------------------


def test_read_projection_never_requires_operator_role(tmp_path) -> None:
    isolated, sessions, gateway, run_id = make_gateway(tmp_path)
    viewer = make_session(label="viewer", run_id=run_id, role=OperatorRole.VIEWER)
    operator = make_session(label="operator", run_id=run_id, role=OperatorRole.OPERATOR)
    sessions.put(viewer)
    sessions.put(operator)

    for session in (viewer, operator):
        read = gateway.read_projection(
            session_id=session.session_id,
            origin=ORIGIN,
            environment=session.environment,
            run_id=run_id,
            allocation_id=session.allocation_id,
            at=DomainTime(BOUNDARY + timedelta(seconds=2)),
        )
        assert read.authorized is True
