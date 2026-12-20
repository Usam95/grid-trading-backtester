"""Transactional local persistence for non-qualifying Engineering Paper snapshots.

This module stores simulator checkpoints only. It does not dispatch commands or
apply economic effects; callers must keep those effects in the runtime's
authoritative journal/projection transaction.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Protocol

from gridlab.canonical._identity import content_identity
from gridlab.runtime.binance_public import BinanceAggregateTradeObservationRecord
from gridlab.runtime.engineering_context import EngineeringPaperRunContext
from gridlab.runtime.engineering_profile import EngineeringPaperProfile, EngineeringPaperRunIdentity
from gridlab.runtime.paper import (
    PaperEvidenceKind,
    PaperExecutionState,
    PaperFillRecord,
    PaperSimulationEngine,
    PaperSimulationIntegrity,
    PaperSimulationSnapshot,
    PaperSimulationState,
)
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_snapshot_codec import (
    _decode_snapshot_document,
    decode_snapshot,
    encode_snapshot,
)


class PaperSnapshotStoreError(ValueError):
    """Raised when a stored snapshot is corrupt or bound to another run."""


class _PaperTransactionOwner(Protocol):
    connection: sqlite3.Connection
    active: bool


@dataclass(frozen=True, slots=True)
class _OwnedPaperMarketTransition:
    store: EngineeringPaperSnapshotStore
    snapshot: PaperSimulationSnapshot
    snapshot_identity: str
    market: BinanceAggregateTradeObservationRecord
    fills: tuple[PaperFillRecord, ...]

    def assert_bound(
        self, fill: PaperFillRecord, market: BinanceAggregateTradeObservationRecord
    ) -> None:
        self.store._assert_owner()
        if (
            self.store._owned_transition is not self
            or self.store._owned_snapshot is not self.snapshot
            or self.market is not market
            or self.fills != (fill,)
        ):
            raise PaperSnapshotStoreError("Paper fill is not the owned market transition")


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
        self._owned_engine: PaperSimulationEngine | None = None
        self._owner: _PaperTransactionOwner | None = None
        self._owned_snapshot: PaperSimulationSnapshot | None = None
        self._owned_identity: str | None = None
        self._owned_transition: _OwnedPaperMarketTransition | None = None
        self._owned_transition_pending = False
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
        self.restore_engine(snapshot)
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
        engine = PaperSimulationEngine.restore(
            typed_snapshot, max_open_orders=self._policy.max_open_orders
        )
        engine._prepare_current_snapshot()
        return engine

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

    def _load_owned_engine(
        self,
        owner: _PaperTransactionOwner,
    ) -> (
        tuple[
            PaperSimulationEngine,
            PaperSimulationSnapshot,
            PaperSimulationIntegrity,
            tuple[str, str, str],
            str,
        ]
        | None
    ):
        if (
            not self._connection.in_transaction
            or owner.connection is not self._connection
            or not owner.active
        ):
            raise PaperSnapshotStoreError("Paper simulator load requires an active transaction")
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
            snapshot, envelope_identity = _decode_snapshot_document(payload)
            if envelope_identity != expected_identity:
                raise PaperSnapshotStoreError("stored Paper snapshot row identity mismatch")
            self._validate_snapshot(snapshot)
            engine = PaperSimulationEngine.restore(
                _restore_enum_types(snapshot), max_open_orders=self._policy.max_open_orders
            )
            typed_snapshot, integrity, prepared_payload = engine._prepare_current_snapshot()
            if integrity.snapshot_identity != expected_identity:
                raise PaperSnapshotStoreError(
                    "typed Paper snapshot differs from its stored identity"
                )
        except PaperSnapshotStoreError:
            raise
        except (TypeError, ValueError) as exc:
            raise PaperSnapshotStoreError(
                "stored Paper snapshot failed identity or simulator validation"
            ) from exc
        self._owned_engine = engine
        self._owner = owner
        self._owned_snapshot = typed_snapshot
        self._owned_identity = integrity.snapshot_identity
        return engine, typed_snapshot, integrity, row, prepared_payload

    def _assert_owner(self) -> None:
        if (
            self._owner is None
            or not self._owner.active
            or self._owner.connection is not self._connection
            or not self._connection.in_transaction
        ):
            raise PaperSnapshotStoreError("Paper simulator belongs to another transaction or store")

    def _invalidate_owned_engine(self) -> None:
        self._owned_engine = None
        self._owned_snapshot = None
        self._owned_identity = None
        self._owned_transition = None
        self._owned_transition_pending = False

    def _process_owned_market_event(
        self,
        engine: PaperSimulationEngine,
        snapshot: PaperSimulationSnapshot,
        snapshot_identity: str,
        market: BinanceAggregateTradeObservationRecord,
    ) -> _OwnedPaperMarketTransition:
        self._assert_owner()
        if (
            self._owned_engine is None
            or engine is not self._owned_engine
            or snapshot is not self._owned_snapshot
            or snapshot_identity != self._owned_identity
            or self._owned_transition_pending
        ):
            raise PaperSnapshotStoreError("Paper simulator belongs to another transaction or store")
        if engine.max_open_orders != self._policy.max_open_orders:
            raise PaperSnapshotStoreError("Paper simulator order limit differs from its policy")
        self._owned_transition = None
        self._owned_transition_pending = True
        fills = engine.process_market_event(market)
        transition = _OwnedPaperMarketTransition(self, snapshot, snapshot_identity, market, fills)
        self._owned_transition = transition
        return transition

    def _save_owned_engine(
        self, engine: PaperSimulationEngine
    ) -> tuple[PaperSimulationSnapshot, PaperSimulationIntegrity, tuple[str, str, str]]:
        self._assert_owner()
        if (
            self._owned_engine is None
            or engine is not self._owned_engine
            or (self._owned_transition_pending and self._owned_transition is None)
        ):
            raise PaperSnapshotStoreError("Paper simulator belongs to another transaction or store")
        succeeded = False
        try:
            if engine.max_open_orders != self._policy.max_open_orders:
                raise PaperSnapshotStoreError("Paper simulator order limit differs from its policy")
            snapshot, integrity, payload = engine._prepare_current_snapshot()
            self._validate_snapshot(snapshot)
            self._connection.execute(
                """INSERT INTO engineering_paper_snapshots
                   (run_id, binding_fingerprint, snapshot_identity, payload)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(run_id) DO UPDATE SET
                     binding_fingerprint=excluded.binding_fingerprint,
                     snapshot_identity=excluded.snapshot_identity,
                     payload=excluded.payload""",
                (self._context.run_id, self._fingerprint, integrity.snapshot_identity, payload),
            )
            row = self._connection.execute(
                "SELECT binding_fingerprint, snapshot_identity, payload "
                "FROM engineering_paper_snapshots WHERE run_id = ?",
                (self._context.run_id,),
            ).fetchone()
            expected = (self._fingerprint, integrity.snapshot_identity, payload)
            if row != expected:
                raise PaperSnapshotStoreError("persisted Paper snapshot row is missing or changed")
            self._owned_snapshot = snapshot
            self._owned_identity = integrity.snapshot_identity
            self._owned_transition = None
            self._owned_transition_pending = False
            succeeded = True
            return snapshot, integrity, row
        finally:
            if not succeeded:
                self._invalidate_owned_engine()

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
