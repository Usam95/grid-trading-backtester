"""Transactional local persistence for non-qualifying Engineering Paper snapshots.

This module stores simulator checkpoints only. It does not dispatch commands or
apply economic effects; callers must keep those effects in the runtime's
authoritative journal/projection transaction.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from decimal import Decimal

from gridlab.canonical._identity import content_identity
from gridlab.runtime.engineering_context import EngineeringPaperRunContext
from gridlab.runtime.engineering_profile import EngineeringPaperProfile, EngineeringPaperRunIdentity
from gridlab.runtime.paper import (
    PaperEvidenceKind,
    PaperExecutionState,
    PaperSimulationEngine,
    PaperSimulationSnapshot,
    PaperSimulationState,
)
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_snapshot_codec import decode_snapshot, encode_snapshot


class PaperSnapshotStoreError(ValueError):
    """Raised when a stored snapshot is corrupt or bound to another run."""


class EngineeringPaperSnapshotStore:
    """Persist one run's exact checkpoint on the caller's SQLite transaction.

    Schema creation is an initialization operation. ``save`` requires the
    caller to have opened the transaction shared with runtime journal writes;
    this store never commits or rolls it back.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        profile: EngineeringPaperProfile,
        run_context: EngineeringPaperRunContext,
        run_identity: EngineeringPaperRunIdentity,
        market_data_generation_identity: str,
        execution_policy: EngineeringPaperExecutionPolicy,
    ) -> None:
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError("snapshot store requires the runtime SQLite connection")
        if not isinstance(profile, EngineeringPaperProfile):
            raise TypeError("snapshot store requires an explicit Engineering Paper profile")
        if not isinstance(run_context, EngineeringPaperRunContext):
            raise TypeError("snapshot store requires an explicit Engineering Paper run context")
        if not isinstance(run_identity, EngineeringPaperRunIdentity):
            raise TypeError("snapshot store requires an explicit Engineering Paper run identity")
        if not isinstance(execution_policy, EngineeringPaperExecutionPolicy):
            raise TypeError("snapshot store requires an explicit Paper execution policy")
        if not market_data_generation_identity:
            raise ValueError("market-data generation identity is required")
        if (
            profile.profile_identity != run_context.profile_identity
            or profile.strategy_configuration_identity
            != run_context.strategy_configuration_identity
            or profile.simulator_identity != execution_policy.identity
            or run_identity.profile_identity != profile.profile_identity
            or run_identity.run_id != run_context.run_id
            or run_identity.market_data_generation_identity != market_data_generation_identity
        ):
            raise ValueError(
                "Paper profile, run context, generation, and policy identities must agree"
            )
        self._connection = connection
        self._profile = profile
        self._context = run_context
        self._run_identity = run_identity
        self._policy = execution_policy
        self._generation_identity = market_data_generation_identity
        self._fingerprint = content_identity(
            "engineering-paper-snapshot-store-binding/v1",
            {
                "profile_identity": profile.profile_identity,
                "run_context_identity": run_context.identity,
                "run_identity": run_identity.identity,
                "strategy_configuration_identity": profile.strategy_configuration_identity,
                "source_identity": profile.source_identity,
                "build_identity": profile.build_identity,
                "release_identity": profile.release_identity,
                "market_data_generation_identity": market_data_generation_identity,
                "simulator_identity": profile.simulator_identity,
                "execution_policy_identity": execution_policy.identity,
            },
        )
        self._connection.execute(
            """CREATE TABLE IF NOT EXISTS engineering_paper_snapshots (
                run_id TEXT PRIMARY KEY,
                binding_fingerprint TEXT NOT NULL,
                snapshot_identity TEXT NOT NULL,
                payload TEXT NOT NULL
            )"""
        )

    def create_engine(self) -> PaperSimulationEngine:
        """Create the simulator from the explicitly bound policy and run allocation."""
        return PaperSimulationEngine(
            participation_cap=self._policy.participation_cap,
            initial_base=self._context.initial_base_holdings.decimal,
            initial_quote=self._context.initial_quote_holdings.decimal,
            max_open_orders=self._policy.max_open_orders,
            execution_profile="ENGINEERING_PAPER",
            fee_rate=self._policy.fee_rate,
            fee_asset=self._policy.fee_asset,
            base_asset=self._policy.base_asset,
            quote_asset=self._policy.quote_asset,
            market_data_policy_identity=self._profile.market_data_policy_identity,
            state=PaperSimulationState(
                schema_version="paper-simulation-state/v1",
                queue_ahead=self._policy.queue_ahead,
                liquidity_budget=Decimal("0"),
                participation_cap=self._policy.participation_cap,
                base_holdings=self._context.initial_base_holdings.decimal,
                quote_holdings=self._context.initial_quote_holdings.decimal,
            ),
        )

    def save(self, snapshot: PaperSimulationSnapshot) -> str:
        """Write into the caller's transaction; return the codec content identity."""
        if not self._connection.in_transaction:
            raise PaperSnapshotStoreError(
                "Paper snapshot save requires the caller's active SQLite transaction"
            )
        self._validate_snapshot(snapshot)
        payload = encode_snapshot(snapshot)
        envelope_identity = _payload_identity(payload)
        self._connection.execute(
            """INSERT INTO engineering_paper_snapshots
               (run_id, binding_fingerprint, snapshot_identity, payload)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(run_id) DO UPDATE SET
                 binding_fingerprint=excluded.binding_fingerprint,
                 snapshot_identity=excluded.snapshot_identity,
                 payload=excluded.payload""",
            (self._context.run_id, self._fingerprint, envelope_identity, payload),
        )
        return envelope_identity

    def restore_engine(self, snapshot: PaperSimulationSnapshot) -> PaperSimulationEngine:
        """Restore validated state while reinstating the bound open-order limit."""
        self._validate_snapshot(snapshot)
        typed_snapshot = _restore_enum_types(snapshot)
        if encode_snapshot(typed_snapshot) != encode_snapshot(snapshot):
            raise PaperSnapshotStoreError("typed Paper snapshot differs from its stored identity")
        return PaperSimulationEngine.restore(
            typed_snapshot, max_open_orders=self._policy.max_open_orders
        )

    def load(self) -> PaperSimulationSnapshot | None:
        row = self._connection.execute(
            "SELECT binding_fingerprint, snapshot_identity, payload "
            "FROM engineering_paper_snapshots WHERE run_id = ?",
            (self._context.run_id,),
        ).fetchone()
        if row is None:
            return None
        fingerprint, expected_identity, payload = row
        if fingerprint != self._fingerprint:
            raise PaperSnapshotStoreError("stored Paper snapshot binding identity mismatch")
        try:
            if _payload_identity(payload) != expected_identity:
                raise PaperSnapshotStoreError("stored Paper snapshot row identity mismatch")
            snapshot = decode_snapshot(payload)
            self._validate_snapshot(snapshot)
            self.restore_engine(snapshot)
        except PaperSnapshotStoreError:
            raise
        except (TypeError, ValueError) as exc:
            raise PaperSnapshotStoreError(
                "stored Paper snapshot failed identity or simulator validation"
            ) from exc
        return snapshot

    def _validate_snapshot(self, snapshot: PaperSimulationSnapshot) -> None:
        if not isinstance(snapshot, PaperSimulationSnapshot):
            raise TypeError("snapshot must be a PaperSimulationSnapshot")
        if (
            snapshot.execution_profile != "ENGINEERING_PAPER"
            or snapshot.fee_rate != self._policy.fee_rate
            or snapshot.fee_asset != self._policy.fee_asset
            or snapshot.base_asset != self._context.base_asset
            or snapshot.quote_asset != self._context.quote_asset
            or snapshot.market_data_policy_identity != self._profile.market_data_policy_identity
            or snapshot.state.participation_cap != self._policy.participation_cap
        ):
            raise PaperSnapshotStoreError(
                "snapshot assumptions differ from the explicit run policy"
            )


def _payload_identity(payload: str) -> str:
    """Return the codec envelope identity after it has verified itself."""
    # The codec rejects malformed payloads and recomputes this field on decode.
    import json

    try:
        document = json.loads(payload)
        identity = document["identity"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise PaperSnapshotStoreError("stored Paper snapshot row identity mismatch") from exc
    if not isinstance(identity, str):
        raise PaperSnapshotStoreError("stored Paper snapshot row identity mismatch")
    return identity


def _restore_enum_types(snapshot: PaperSimulationSnapshot) -> PaperSimulationSnapshot:
    """Rehydrate string-backed enums before simulator invariants inspect them."""

    def restore_reference(reference):
        return replace(
            reference,
            kind=(
                reference.kind
                if isinstance(reference.kind, PaperEvidenceKind)
                else PaperEvidenceKind(reference.kind)
            ),
        )

    state = replace(
        snapshot.state,
        orders=tuple(
            replace(
                order,
                state=(
                    order.state
                    if isinstance(order.state, PaperExecutionState)
                    else PaperExecutionState(order.state)
                ),
                acknowledgements=tuple(restore_reference(item) for item in order.acknowledgements),
                fills=tuple(restore_reference(item) for item in order.fills),
            )
            for order in snapshot.state.orders
        ),
        fills=tuple(
            replace(
                fill,
                state=(
                    fill.state
                    if isinstance(fill.state, PaperExecutionState)
                    else PaperExecutionState(fill.state)
                ),
                evidence=tuple(restore_reference(item) for item in fill.evidence),
            )
            for fill in snapshot.state.fills
        ),
    )
    return replace(snapshot, state=state)
