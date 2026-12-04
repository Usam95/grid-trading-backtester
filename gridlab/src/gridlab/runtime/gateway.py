"""Ticket 22 — the loopback-only control gateway.

This module is the thin, fail-closed forwarder described by the online
runtime's `Control gateway` vocabulary
(`docs/domain/online-runtime/CONTEXT.md`): it authenticates operator sessions,
enforces origin/CSRF protection, environment/run/allocation scope, and session
freshness, then forwards typed `OperatorCommandRequest`s to the mode-isolated
runtime's own durable admission path
(`SQLiteModeIsolatedRuntime.admit_operator_command` /
`confirm_operator_command`).

The gateway itself never mutates authoritative runtime state, never touches a
database directly, never holds a venue credential, and exposes no arbitrary
shell or direct venue command path. It is designed to run as a small local
process reachable only on loopback (127.0.0.1), suitable for being reached by
an operator over an SSH tunnel from a trusted machine — not as a public Studio
browser API. See the Ticket 22 Answer in
`.scratch/grid-trading-mvp-implementation/issues/22-admit-authenticated-operator-commands.md`
for the placement rationale.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import cast

from gridlab.canonical.events import DomainTime
from gridlab.canonical.operator_controls import StopDisposition
from gridlab.runtime.isolated import (
    OperatorCommandAdmissionReceipt,
    OperatorCommandKind,
    OperatorCommandRequest,
    RuntimeProjection,
    SQLiteModeIsolatedRuntime,
)


class OperatorRole(str, Enum):
    OPERATOR = "OPERATOR"
    VIEWER = "VIEWER"


class GatewayRefusalReason(str, Enum):
    UNKNOWN_SESSION = "unknown_session"
    SESSION_REVOKED = "session_revoked"
    SESSION_EXPIRED = "session_expired"
    ORIGIN_MISMATCH = "origin_mismatch"
    CSRF_MISMATCH = "csrf_mismatch"
    READ_ONLY_ROLE = "read_only_role"
    SCOPE_MISMATCH = "scope_mismatch"
    AMBIGUOUS_REQUEST = "ambiguous_request"
    RUNTIME_REFUSED = "runtime_refused"


@dataclass(frozen=True, slots=True)
class OperatorIdentity:
    operator_id: str
    display_name: str
    role: OperatorRole

    def __post_init__(self) -> None:
        if not self.operator_id or not self.display_name:
            raise ValueError("operator identity requires an id and a display name")


@dataclass(frozen=True, slots=True)
class GatewaySession:
    """A gateway-local (non-authoritative) authenticated operator session.

    Sessions are intentionally NOT part of the runtime's durable command
    lifecycle: they exist only to gate whether the gateway will ever forward a
    request to the runtime's authority. Losing a session (expiry, revocation,
    process restart) can only ever make the gateway more restrictive, never
    grant it authority the runtime did not already durably record.
    """

    schema_version: str
    session_id: str
    operator: OperatorIdentity
    environment: str
    run_id: str
    allocation_id: str
    expected_origin: str
    csrf_token: str
    issued_at: DomainTime
    expires_at: DomainTime
    revoked: bool = False

    def __post_init__(self) -> None:
        if self.schema_version != "gateway-session/v1":
            raise ValueError("unsupported gateway session schema")
        if not self.session_id.startswith("sha256:"):
            raise ValueError("gateway session requires a deterministic session identity")
        if not self.environment or not self.run_id or not self.allocation_id:
            raise ValueError("gateway session requires environment, run, and allocation scope")
        if not self.expected_origin or not self.csrf_token:
            raise ValueError("gateway session requires an expected origin and a CSRF token")
        if self.expires_at.value <= self.issued_at.value:
            raise ValueError("gateway session expiry must be strictly after issuance")

    def is_fresh(self, at: DomainTime) -> bool:
        return not self.revoked and at.value < self.expires_at.value


class GatewaySessionStore:
    """An in-memory, non-authoritative session registry for the gateway.

    Deliberately not durable/shared with the runtime store: a restarted
    gateway process starts with zero live sessions, which is the correct
    fail-closed behavior for "stale or disconnected browsers cannot queue a
    capital-affecting command for later execution".
    """

    def __init__(self) -> None:
        self._sessions: dict[str, GatewaySession] = {}

    def put(self, session: GatewaySession) -> None:
        self._sessions[session.session_id] = session

    def get(self, session_id: str) -> GatewaySession | None:
        return self._sessions.get(session_id)

    def revoke(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is None:
            return
        self._sessions[session_id] = GatewaySession(
            schema_version=session.schema_version,
            session_id=session.session_id,
            operator=session.operator,
            environment=session.environment,
            run_id=session.run_id,
            allocation_id=session.allocation_id,
            expected_origin=session.expected_origin,
            csrf_token=session.csrf_token,
            issued_at=session.issued_at,
            expires_at=session.expires_at,
            revoked=True,
        )


@dataclass(frozen=True, slots=True)
class GatewayCommandOutcome:
    schema_version: str
    admitted: bool
    refusal_reason: str | None
    receipt: OperatorCommandAdmissionReceipt | None

    def __post_init__(self) -> None:
        if self.schema_version != "gateway-command-outcome/v1":
            raise ValueError("unsupported gateway command outcome schema")
        if not self.admitted and self.refusal_reason is None:
            raise ValueError("refused gateway command outcomes require a refusal reason")


@dataclass(frozen=True, slots=True)
class GatewayReadOutcome:
    schema_version: str
    authorized: bool
    refusal_reason: str | None
    projection: RuntimeProjection | None

    def __post_init__(self) -> None:
        if self.schema_version != "gateway-read-outcome/v1":
            raise ValueError("unsupported gateway read outcome schema")
        if not self.authorized and self.refusal_reason is None:
            raise ValueError("refused gateway read outcomes require a refusal reason")


def _refused_command(reason: GatewayRefusalReason) -> GatewayCommandOutcome:
    return GatewayCommandOutcome(
        schema_version="gateway-command-outcome/v1",
        admitted=False,
        refusal_reason=reason.value,
        receipt=None,
    )


class ControlGateway:
    """The loopback-only, fail-closed operator-command forwarder.

    Every method here re-validates session freshness at the moment of the
    call using the caller-supplied "now" (`requested_at`/`confirmed_at`/`at`)
    rather than trusting any cached state, so a session that goes stale
    between a preview and a later confirmation attempt fails closed instead
    of silently executing.
    """

    def __init__(self, runtime: SQLiteModeIsolatedRuntime, sessions: GatewaySessionStore) -> None:
        self._runtime = runtime
        self._sessions = sessions

    def _authorize(
        self,
        *,
        session_id: str,
        csrf_token: str | None,
        origin: str,
        environment: str,
        run_id: str,
        allocation_id: str,
        at: DomainTime,
        require_operator_role: bool,
    ) -> tuple[GatewaySession | None, GatewayRefusalReason | None]:
        session = self._sessions.get(session_id)
        if session is None:
            return None, GatewayRefusalReason.UNKNOWN_SESSION
        if session.revoked:
            return None, GatewayRefusalReason.SESSION_REVOKED
        if not session.is_fresh(at):
            return None, GatewayRefusalReason.SESSION_EXPIRED
        if session.expected_origin != origin:
            return None, GatewayRefusalReason.ORIGIN_MISMATCH
        # Read-only requests are state-safe and do not carry a CSRF token;
        # only state-changing (command) requests are required to prove it.
        if csrf_token is not None and session.csrf_token != csrf_token:
            return None, GatewayRefusalReason.CSRF_MISMATCH
        if require_operator_role and session.operator.role is not OperatorRole.OPERATOR:
            # A read-only viewer session must never be able to escalate to
            # command execution: refused here, before the runtime is ever
            # called.
            return None, GatewayRefusalReason.READ_ONLY_ROLE
        if (session.environment, session.run_id, session.allocation_id) != (
            environment,
            run_id,
            allocation_id,
        ):
            return None, GatewayRefusalReason.SCOPE_MISMATCH
        return session, None

    def submit_command(
        self,
        *,
        session_id: str,
        csrf_token: str,
        origin: str,
        nonce: str,
        idempotency_key: str,
        kind: OperatorCommandKind,
        environment: str,
        run_id: str,
        allocation_id: str,
        requested_at: DomainTime,
        expires_at: DomainTime,
        disposition: StopDisposition | None = None,
    ) -> GatewayCommandOutcome:
        _session, refusal = self._authorize(
            session_id=session_id,
            csrf_token=csrf_token,
            origin=origin,
            environment=environment,
            run_id=run_id,
            allocation_id=allocation_id,
            at=requested_at,
            require_operator_role=True,
        )
        if refusal is not None:
            return _refused_command(refusal)
        try:
            request = OperatorCommandRequest(
                schema_version="operator-command-request/v1",
                kind=kind,
                operator_id=cast(GatewaySession, _session).operator.operator_id,
                environment=environment,
                run_id=run_id,
                idempotency_key=idempotency_key,
                nonce=nonce,
                requested_at=requested_at,
                expires_at=expires_at,
                disposition=disposition,
            )
        except ValueError:
            return _refused_command(GatewayRefusalReason.AMBIGUOUS_REQUEST)
        receipt = self._runtime.admit_operator_command(request, admitted_at=requested_at)
        if not receipt.admitted:
            return GatewayCommandOutcome(
                schema_version="gateway-command-outcome/v1",
                admitted=False,
                refusal_reason=f"{GatewayRefusalReason.RUNTIME_REFUSED.value}:{receipt.refusal_reason}",
                receipt=receipt,
            )
        return GatewayCommandOutcome(
            schema_version="gateway-command-outcome/v1",
            admitted=True,
            refusal_reason=None,
            receipt=receipt,
        )

    def confirm_command(
        self,
        *,
        session_id: str,
        csrf_token: str,
        origin: str,
        environment: str,
        run_id: str,
        allocation_id: str,
        command_id: str,
        confirmed_at: DomainTime,
    ) -> GatewayCommandOutcome:
        _session, refusal = self._authorize(
            session_id=session_id,
            csrf_token=csrf_token,
            origin=origin,
            environment=environment,
            run_id=run_id,
            allocation_id=allocation_id,
            at=confirmed_at,
            require_operator_role=True,
        )
        if refusal is not None:
            return _refused_command(refusal)
        receipt = self._runtime.confirm_operator_command(command_id, confirmed_at=confirmed_at)
        if not receipt.admitted:
            return GatewayCommandOutcome(
                schema_version="gateway-command-outcome/v1",
                admitted=False,
                refusal_reason=f"{GatewayRefusalReason.RUNTIME_REFUSED.value}:{receipt.refusal_reason}",
                receipt=receipt,
            )
        return GatewayCommandOutcome(
            schema_version="gateway-command-outcome/v1",
            admitted=True,
            refusal_reason=None,
            receipt=receipt,
        )

    def read_projection(
        self,
        *,
        session_id: str,
        origin: str,
        environment: str,
        run_id: str,
        allocation_id: str,
        at: DomainTime,
    ) -> GatewayReadOutcome:
        _session, refusal = self._authorize(
            session_id=session_id,
            csrf_token=None,
            origin=origin,
            environment=environment,
            run_id=run_id,
            allocation_id=allocation_id,
            at=at,
            require_operator_role=False,
        )
        if refusal is not None:
            return GatewayReadOutcome(
                schema_version="gateway-read-outcome/v1",
                authorized=False,
                refusal_reason=refusal.value,
                projection=None,
            )
        return GatewayReadOutcome(
            schema_version="gateway-read-outcome/v1",
            authorized=True,
            refusal_reason=None,
            projection=self._runtime.projection(),
        )
