"""Durable, owner-scoped settlement of native Testnet trade executions."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, fields, replace
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Mapping

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderState,
    ReservationState,
    apply_posting_batch,
    cumulative_grid_fill_batch,
    reservation_release_batch,
)
from gridlab.accounting.order_reservations import build_order_reservation_batch
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.persistence.allocation_journal import (
    _decode_batch,
    _decode_projection,
    _encode_batch,
    _encode_projection,
)
from gridlab.runtime.contracts import TestnetExecution
from gridlab.runtime.contracts import TestnetAccountState, TestnetOrderUpdate
from gridlab.runtime.isolated import _decode_intent
from gridlab.runtime.testnet_reconciliation import BOUND_ORDER_QUERY_CHANNEL
from gridlab.runtime.testnet_epoch_retirement import retiring_checkpoint
from gridlab.runtime.testnet_shared_admission import (
    SQLiteTestnetAdmissionStore,
    TestnetOrderOwner,
)


@dataclass(frozen=True, slots=True)
class TestnetSettlementReceipt:
    execution_identity: str
    status: str
    command_id: str | None
    allocation_id: str | None
    posting_batch_id: str | None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class TestnetTerminalReceipt:
    command_id: str
    status: str
    posting_batch_id: str | None = None


@dataclass(frozen=True, slots=True)
class TestnetCampaignCheckpoint:
    """One SQLite snapshot of every grid allocation and the account observation."""

    schema_version: str
    account_scope_id: str
    generation_id: str
    cutoff: DomainTime
    account_state_identity: str
    source_coverage_complete: bool
    allocation_fingerprints: tuple[tuple[str, str], ...]
    grid_balances: tuple[tuple[str, tuple[tuple[str, ExactDecimal], ...]], ...]
    unallocated_account_balances: tuple[tuple[str, ExactDecimal], ...]
    canonical_account_balances: tuple[tuple[str, ExactDecimal], ...]
    observed_account_balances: tuple[tuple[str, ExactDecimal], ...]
    unsettled_native_deltas: tuple[tuple[str, ExactDecimal], ...]
    unexplained_native_differences: tuple[tuple[str, ExactDecimal], ...]
    pending_execution_ids: tuple[str, ...]
    conflict_execution_ids: tuple[str, ...]
    quarantined_command_ids: tuple[str, ...]
    reconciliation_hold_reasons: tuple[str, ...]

    @property
    def checkpoint_id(self) -> str:
        return content_identity(self.schema_version, self)

    @property
    def ready_for_admission(self) -> bool:
        return not (
            not self.source_coverage_complete
            or self.pending_execution_ids
            or self.conflict_execution_ids
            or self.quarantined_command_ids
            or self.reconciliation_hold_reasons
            or self.unexplained_native_differences
        )


class _DrainConnection:
    """Keep up to five immutable projections for this drain's connection only."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self.projections: dict[str, tuple[tuple[object, ...], AllocationProjection]] = {}

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def remember(
        self,
        key: str,
        row: tuple[object, ...],
        projection: AllocationProjection,
    ) -> None:
        if key in self.projections or len(self.projections) < 5:
            self.projections[key] = (row, projection)


class SQLiteTestnetCampaignSettlementStore:
    """Settles execution evidence inside the shared admission database.

    Admission writes the provisional owner before dispatch. This module adds
    native-order binding and the execution journal without a second allocation
    authority; postings, execution identity, and owner updates share one SQLite
    transaction.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._admission = SQLiteTestnetAdmissionStore(self._path)
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS testnet_campaign_executions (
                    execution_identity TEXT PRIMARY KEY NOT NULL,
                    economic_facts_identity TEXT NOT NULL,
                    execution_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('UNRESOLVED','APPLIED','CONFLICT')),
                    command_id TEXT,
                    allocation_id TEXT,
                    posting_batch_id TEXT,
                    reason TEXT,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS testnet_campaign_execution_conflicts (
                    conflict_id TEXT PRIMARY KEY NOT NULL,
                    execution_identity TEXT NOT NULL,
                    prior_facts_identity TEXT NOT NULL,
                    incoming_facts_identity TEXT NOT NULL,
                    incoming_execution_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS testnet_campaign_settlement_quarantines (
                    command_id TEXT NOT NULL,
                    execution_identity TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (command_id, execution_identity)
                );
                CREATE TABLE IF NOT EXISTS testnet_campaign_reconciliation_holds (
                    hold_id TEXT PRIMARY KEY,
                    reason TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    cleared_at TEXT
                );
                CREATE TABLE IF NOT EXISTS testnet_campaign_opening_custody (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
                    account_state_id TEXT NOT NULL,
                    native_balances_json TEXT NOT NULL
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=30)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def _json(payload: object) -> str:
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def pin_opening_custody(self, observation: TestnetAccountState) -> None:
        """Pin authenticated pre-existing native holdings outside all new grid allocations."""
        if (
            type(observation) is not TestnetAccountState
            or observation.observation_kind != "account_snapshot"
        ):
            raise ValueError("opening custody requires a complete authenticated account snapshot")
        if any(item.locked.decimal for item in observation.balances):
            raise ValueError("opening custody requires an account with no locked assets")
        native_balances = {
            item.asset: format(item.free.decimal, "f")
            for item in observation.balances
            if item.asset != "USDT" and item.free.decimal
        }
        pinned = (observation.state_identity, self._json(native_balances))
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            identity = connection.execute(
                "SELECT account_scope_id, generation_id FROM testnet_admission_metadata WHERE singleton=1"
            ).fetchone()
            if identity != (observation.account_scope_id, observation.generation_id):
                raise ValueError("opening custody must belong to the initialized campaign")
            prior = connection.execute(
                "SELECT account_state_id, native_balances_json FROM testnet_campaign_opening_custody"
            ).fetchone()
            if prior == pinned:
                return
            owner = connection.execute(
                "SELECT 1 FROM testnet_admission_order_owners LIMIT 1"
            ).fetchone()
            if prior is not None or owner is not None:
                raise ValueError("opening custody cannot change after campaign initialization")
            connection.execute(
                "INSERT INTO testnet_campaign_opening_custody VALUES (1, ?, ?)", pinned
            )

    def order_owner(self, command_id: str) -> TestnetOrderOwner | None:
        """Return the durable owner needed to scope adapter dispatch."""
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT account_scope_id, generation_id, symbol, client_order_id, venue_order_id, "
                "managed_order_id, command_id, campaign_id, grid_id, allocation_id, run_id, "
                "manifest_id, effective_profile_id, epoch_id "
                "FROM testnet_admission_order_owners WHERE command_id = ?",
                (command_id,),
            ).fetchone()
        return None if row is None else TestnetOrderOwner(*row)

    def proven_execution(self, execution_identity: str) -> TestnetExecution | None:
        """Recover the settled original evidence with its durable managed-order identity."""
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT execution_json, command_id FROM testnet_campaign_executions "
                "WHERE execution_identity=? AND status='APPLIED'",
                (execution_identity,),
            ).fetchone()
            if row is None:
                return None
            owner = self._owner_by_command(connection, row[1])
        if owner is None:
            raise RuntimeError("applied execution has no durable order owner")
        return replace(
            _decode_execution(json.loads(row[0])),
            client_order_id=owner.client_order_id,
            managed_order_id=owner.managed_order_id,
        )

    def reconcile_terminal_order(
        self,
        command_id: str,
        update: TestnetOrderUpdate,
        *,
        trade_history_complete: bool,
        recorded_at: DomainTime,
    ) -> TestnetTerminalReceipt:
        """Close a proven owned order when all executed economics have posted."""
        if type(update) is not TestnetOrderUpdate or update.received_time.value > recorded_at.value:
            raise ValueError("terminal reconciliation requires a timely typed order update")
        cancelled = {"CANCELED", "CANCELLED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED"}
        if update.order_status not in cancelled | {"FILLED"}:
            raise ValueError("terminal reconciliation requires a terminal venue status")
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            owner = self._owner_by_command(connection, command_id)
            if owner is None or (
                owner.account_scope_id,
                owner.generation_id,
                owner.symbol,
                owner.venue_order_id,
            ) != (
                update.account_scope_id,
                update.generation_id,
                update.symbol,
                update.venue_order_id,
            ):
                raise ValueError("terminal order update differs from the durable campaign owner")
            if update.client_order_id != owner.client_order_id and not (
                update.source_channel == BOUND_ORDER_QUERY_CHANNEL
                and update.order_status in {"CANCELED", "CANCELLED"}
                and (
                    self._admission.active_stop(connection, owner.grid_id) is not None
                    or (
                        connection.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='testnet_retiring_buys'"
                        ).fetchone()
                        is not None
                        and connection.execute(
                            "SELECT 1 FROM testnet_retiring_buys WHERE placement_command_id=? AND source_epoch=?",
                            (command_id, owner.epoch_id),
                        ).fetchone()
                        is not None
                    )
                )
                and connection.execute(
                    "SELECT 1 FROM testnet_campaign_cancellations WHERE placement_command_id=?",
                    (command_id,),
                ).fetchone()
                is not None
            ):
                raise ValueError(
                    "terminal client order ID differs without a bound STOP cancellation"
                )
            projection = self._allocation_projection(connection, owner.allocation_id)
            order = next(
                (
                    item
                    for item in projection.managed_orders
                    if item.order_id == owner.managed_order_id
                ),
                None,
            )
            if (
                order is None
                or order.requested_base_quantity != update.original_base_quantity.decimal
            ):
                raise ValueError("terminal order original size differs from the managed order")
            applied_quote = sum(
                (
                    Fraction(fill.quote_quantity)
                    for fill in projection.fills
                    if fill.order_id == order.order_id
                ),
                Fraction(0),
            )
            if (
                not trade_history_complete
                or order.cumulative_base_quantity != update.cumulative_base_quantity.decimal
                or applied_quote != Fraction(update.cumulative_quote_quantity.decimal)
                or self._order_has_unresolved_evidence(connection, owner)
            ):
                return TestnetTerminalReceipt(command_id, "AWAITING_TRADE_DETAILS")
            if order.state is ManagedOrderState.FILLED and update.order_status == "FILLED":
                return TestnetTerminalReceipt(command_id, "ALREADY_RECONCILED")
            if order.state is ManagedOrderState.CANCELLED and update.order_status in cancelled:
                return TestnetTerminalReceipt(command_id, "ALREADY_RECONCILED")
            if update.order_status == "FILLED" or order.state in (
                ManagedOrderState.FILLED,
                ManagedOrderState.CANCELLED,
                ManagedOrderState.RECONCILED_TERMINAL,
            ):
                return TestnetTerminalReceipt(command_id, "TERMINAL_STATE_CONFLICT")
            batch = reservation_release_batch(
                allocation=projection,
                order_id=order.order_id,
                source_event_id=update.update_identity,
                event_time=recorded_at,
            )
            settled = apply_posting_batch(projection, batch)
            self._append_batch(connection, batch, settled)
            return TestnetTerminalReceipt(command_id, "RECONCILED", batch.batch_id)

    @staticmethod
    def _order_has_unresolved_evidence(
        connection: sqlite3.Connection, owner: TestnetOrderOwner
    ) -> bool:
        if (
            connection.execute(
                "SELECT 1 FROM testnet_campaign_settlement_quarantines WHERE command_id=? LIMIT 1",
                (owner.command_id,),
            ).fetchone()
            is not None
        ):
            return True
        return (
            connection.execute(
                "SELECT 1 FROM testnet_campaign_executions WHERE status IN ('UNRESOLVED', 'CONFLICT') "
                "AND json_extract(execution_json, '$.account_scope_id') = ? "
                "AND json_extract(execution_json, '$.generation_id') = ? "
                "AND json_extract(execution_json, '$.symbol') = ? "
                "AND (json_extract(execution_json, '$.client_order_id') = ? "
                "OR json_extract(execution_json, '$.venue_order_id') = ?) LIMIT 1",
                (
                    owner.account_scope_id,
                    owner.generation_id,
                    owner.symbol,
                    owner.client_order_id,
                    owner.venue_order_id,
                ),
            ).fetchone()
            is not None
        )

    def bind_venue_order(
        self, command_id: str, venue_order_id: str, *, bound_at: DomainTime | None = None
    ) -> TestnetOrderOwner:
        """Bind a definitive venue acknowledgement and reconcile early trades."""
        if not isinstance(command_id, str) or not command_id:
            raise ValueError("command identity is required")
        if not isinstance(venue_order_id, str) or not venue_order_id:
            raise ValueError("venue order identity is required")
        if bound_at is not None and not isinstance(bound_at, DomainTime):
            raise TypeError("venue binding time must be DomainTime")
        recorded_at = bound_at or DomainTime(datetime.now(timezone.utc))
        with closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                owner = self._owner_by_command(connection, command_id)
                if owner is None:
                    raise ValueError("accepted command has no durable admission owner")
                self._bind_canonical_paired_order(connection, owner, venue_order_id, recorded_at)
                self._bind_venue_order(connection, owner, venue_order_id)
                pending = connection.execute(
                    "SELECT execution_json FROM testnet_campaign_executions "
                    "WHERE status = 'UNRESOLVED' ORDER BY recorded_at, execution_identity"
                ).fetchall()
                for (raw,) in pending:
                    execution = _decode_execution(json.loads(raw))
                    if execution.venue_order_id == venue_order_id:
                        self._route_and_apply(connection, execution, execution.received_time)
                bound = self._owner_by_command(connection, command_id)
                assert bound is not None
                connection.commit()
                return bound
            except Exception:
                connection.rollback()
                raise

    def settle_execution(
        self, execution: TestnetExecution, *, recorded_at: DomainTime
    ) -> TestnetSettlementReceipt:
        with self.execution_batch() as settle:
            return settle(execution, recorded_at=recorded_at)

    @contextmanager
    def execution_batch(self):
        """Share a lazy connection across one drain, never a transaction across events."""
        with ExitStack() as stack:
            connection = None

            def settle(
                execution: TestnetExecution, *, recorded_at: DomainTime
            ) -> TestnetSettlementReceipt:
                nonlocal connection
                if connection is None:
                    connection = _DrainConnection(stack.enter_context(closing(self._connect())))
                return self._settle_one(connection, execution, recorded_at)

            yield settle

    def _settle_one(
        self,
        connection: sqlite3.Connection | _DrainConnection,
        execution: TestnetExecution,
        recorded_at: DomainTime,
    ) -> TestnetSettlementReceipt:
        if type(execution) is not TestnetExecution:
            raise TypeError("settlement requires a canonical TestnetExecution")
        if not isinstance(recorded_at, DomainTime):
            raise TypeError("settlement record time must be DomainTime")
        try:
            connection.execute("BEGIN IMMEDIATE")
            prior = connection.execute(
                "SELECT economic_facts_identity, status, command_id, allocation_id, "
                "posting_batch_id, execution_json FROM testnet_campaign_executions "
                "WHERE execution_identity = ?",
                (execution.execution_identity,),
            ).fetchone()
            if prior is not None:
                if prior[0] != execution.economic_facts_identity:
                    receipt = self._record_conflict(connection, execution, prior, recorded_at)
                    connection.commit()
                    return receipt
                if prior[1] == "APPLIED":
                    connection.commit()
                    return TestnetSettlementReceipt(
                        execution.execution_identity, "DUPLICATE", prior[2], prior[3], prior[4]
                    )
                if prior[1] == "CONFLICT":
                    connection.commit()
                    return TestnetSettlementReceipt(
                        execution.execution_identity,
                        "QUARANTINED",
                        prior[2],
                        prior[3],
                        None,
                        "execution identity already has conflicting economics",
                    )
            else:
                connection.execute(
                    "INSERT INTO testnet_campaign_executions VALUES (?, ?, ?, 'UNRESOLVED', "
                    "NULL, NULL, NULL, 'owner_not_resolved', ?)",
                    (
                        execution.execution_identity,
                        execution.economic_facts_identity,
                        self._json(_encode_execution(execution)),
                        recorded_at.identity_payload(),
                    ),
                )
            receipt = self._route_and_apply(connection, execution, recorded_at)
            connection.commit()
            return receipt
        except Exception:
            connection.rollback()
            raise

    def _route_and_apply(
        self,
        connection: sqlite3.Connection | _DrainConnection,
        execution: TestnetExecution,
        recorded_at: DomainTime,
    ) -> TestnetSettlementReceipt:
        metadata = connection.execute(
            "SELECT account_scope_id, generation_id FROM testnet_admission_metadata WHERE singleton = 1"
        ).fetchone()
        identity = execution.execution_identity
        if metadata is None or metadata != (execution.account_scope_id, execution.generation_id):
            return self._mark_unresolved(connection, identity, "account_or_generation_mismatch")
        owner_by_client = None
        owner_by_venue = None
        if execution.client_order_id is not None:
            owner_by_client = self._owner_by_client(
                connection,
                execution.account_scope_id,
                execution.generation_id,
                execution.symbol,
                execution.client_order_id,
            )
        owner_by_venue = self._owner_by_venue(
            connection,
            execution.account_scope_id,
            execution.generation_id,
            execution.symbol,
            execution.venue_order_id,
        )
        if (
            owner_by_client is not None
            and owner_by_venue is not None
            and owner_by_client.command_id != owner_by_venue.command_id
        ):
            self._record_route_conflict(connection, execution, owner_by_client, recorded_at)
            self._quarantine(
                connection,
                owner_by_venue.command_id,
                execution.execution_identity,
                "execution_owner_conflict",
                recorded_at,
            )
            return TestnetSettlementReceipt(
                execution.execution_identity,
                "QUARANTINED",
                owner_by_client.command_id,
                owner_by_client.allocation_id,
                None,
                "execution_owner_conflict",
            )
        if (
            owner_by_venue is not None
            and execution.client_order_id is not None
            and owner_by_venue.client_order_id != execution.client_order_id
        ):
            return self._record_route_conflict(connection, execution, owner_by_venue, recorded_at)
        if owner_by_client is not None and owner_by_client.venue_order_id not in (
            None,
            execution.venue_order_id,
        ):
            return self._record_route_conflict(connection, execution, owner_by_client, recorded_at)
        owner = owner_by_client or owner_by_venue
        if owner is None:
            return self._mark_unresolved(connection, identity, "order_owner_not_resolved")
        if connection.execute(
            "SELECT 1 FROM testnet_campaign_settlement_quarantines WHERE command_id=? LIMIT 1",
            (owner.command_id,),
        ).fetchone():
            connection.execute(
                "UPDATE testnet_campaign_executions SET status='CONFLICT', command_id=?, allocation_id=?, "
                "reason='order_owner_quarantined' WHERE execution_identity=?",
                (owner.command_id, owner.allocation_id, identity),
            )
            return TestnetSettlementReceipt(
                identity,
                "QUARANTINED",
                owner.command_id,
                owner.allocation_id,
                None,
                "order_owner_quarantined",
            )
        if (
            execution.managed_order_id is not None
            and execution.managed_order_id != owner.managed_order_id
        ):
            return self._record_route_conflict(connection, execution, owner, recorded_at)
        self._bind_canonical_paired_order(
            connection, owner, execution.venue_order_id, execution.received_time
        )
        self._bind_venue_order(connection, owner, execution.venue_order_id)
        return self._apply_owned_execution(connection, execution, owner, recorded_at)

    def _apply_owned_execution(
        self,
        connection: sqlite3.Connection | _DrainConnection,
        execution: TestnetExecution,
        owner: TestnetOrderOwner,
        recorded_at: DomainTime,
    ) -> TestnetSettlementReceipt:
        allocation = self._allocation_projection(connection, owner.allocation_id)
        managed_order = next(
            (item for item in allocation.managed_orders if item.order_id == owner.managed_order_id),
            None,
        )
        reservation = next(
            (item for item in allocation.reservations if item.order_id == owner.managed_order_id),
            None,
        )
        if managed_order is None or reservation is None:
            return self._mark_unresolved(
                connection, execution.execution_identity, "canonical_order_state_missing"
            )
        if managed_order.side != execution.side or owner.symbol != execution.symbol:
            return self._record_route_conflict(connection, execution, owner, recorded_at)
        command_row = connection.execute(
            "SELECT command_json FROM testnet_admission_outbox WHERE command_id=?",
            (owner.command_id,),
        ).fetchone()
        command = _decode_intent(json.loads(command_row[0])) if command_row is not None else None
        if command is None or command.price is None:
            return self._mark_unresolved(
                connection, execution.execution_identity, "canonical_limit_price_missing"
            )
        if (
            execution.side == "BUY"
            and execution.last_price.decimal > command.price.decimal
            or execution.side == "SELL"
            and execution.last_price.decimal < command.price.decimal
        ):
            return self._record_route_conflict(connection, execution, owner, recorded_at)
        base_asset = owner.symbol.removesuffix("USDT")
        quote_asset = "USDT"
        fee_asset = execution.commission_asset or quote_asset
        fill_quantity = execution.last_base_quantity
        fill_quote = execution.last_quote_quantity
        cumulative_base = managed_order.cumulative_base_quantity + fill_quantity.decimal
        if cumulative_base > managed_order.requested_base_quantity:
            return self._record_route_conflict(connection, execution, owner, recorded_at)
        terminal = cumulative_base == managed_order.requested_base_quantity
        state = ManagedOrderState.FILLED if terminal else ManagedOrderState.PARTIALLY_FILLED
        if terminal:
            reserved_to_consume = _native(reservation.quantity)
        elif execution.side == "BUY":
            reserved_to_consume = fill_quote
        else:
            reserved_to_consume = _native(
                fill_quantity.decimal
                + (
                    execution.commission_quantity.decimal
                    if fee_asset == base_asset
                    else Decimal("0")
                )
            )
        position = allocation.processing_position + 1
        batch = cumulative_grid_fill_batch(
            run_id=owner.run_id,
            allocation_id=owner.allocation_id,
            grid_plan_epoch_id=owner.epoch_id,
            source_event_id=execution.execution_identity,
            event_time=execution.exchange_transaction_time,
            processing_position=position,
            side=execution.side,
            base_asset=base_asset,
            quote_asset=quote_asset,
            base_quantity=fill_quantity,
            quote_quantity=fill_quote,
            fee_asset=fee_asset,
            fee_quantity=execution.commission_quantity,
            order_id=owner.managed_order_id,
            fill_id=execution.execution_identity,
            lot_id=managed_order.lot_id,
            origin_epoch_id=owner.epoch_id,
            order_state=state,
            paired_obligation_id=managed_order.paired_obligation_id,
            reservation_obligation_id=reservation.obligation_id,
            reservation_quantity=reserved_to_consume,
            reservation_terminal=terminal,
            bootstrap_requirement_release_quantity=reserved_to_consume
            if execution.side == "SELL"
            else None,
        )
        # A later partial can be the final trade before cancellation. Record
        # the resize in its own batch so unflagged historical fills replay unchanged.
        if execution.side == "BUY" and managed_order.cumulative_base_quantity > 0:
            batch = replace(batch, resize_virtual_pair_on_completion=True)
        try:
            if terminal and execution.side == "SELL":
                checkpoint = retiring_checkpoint(connection, owner)
                if checkpoint is not None:
                    batch = replace(batch, retiring_epoch_checkpoint=checkpoint)
            projection = apply_posting_batch(allocation, batch)
        except (ValueError, ArithmeticError):
            return self._mark_unresolved(
                connection, execution.execution_identity, "canonical_fill_invariants_failed"
            )
        if not projection.last_invariants.passed:
            return self._mark_unresolved(
                connection, execution.execution_identity, "canonical_fill_invariants_failed"
            )
        self._append_batch(connection, batch, projection)
        connection.execute(
            "UPDATE testnet_campaign_executions SET status='APPLIED', command_id=?, allocation_id=?, "
            "posting_batch_id=?, reason=NULL WHERE execution_identity=?",
            (owner.command_id, owner.allocation_id, batch.batch_id, execution.execution_identity),
        )
        return TestnetSettlementReceipt(
            execution.execution_identity,
            "APPLIED",
            owner.command_id,
            owner.allocation_id,
            batch.batch_id,
        )

    def _record_conflict(self, connection, execution, prior, recorded_at):
        identity = execution.execution_identity
        prior_execution = _decode_execution(json.loads(prior[5]))
        affected = tuple(
            {
                owner.command_id: owner
                for owner in (
                    self._resolve_owner(connection, prior_execution),
                    self._resolve_owner(connection, execution),
                )
                if owner is not None
            }.values()
        )
        command_id = prior[2] or (affected[0].command_id if affected else None)
        allocation_id = prior[3] or (affected[0].allocation_id if affected else None)
        conflict_id = content_identity(
            "testnet-execution-economics-conflict/v1",
            {"execution_identity": identity, "incoming_facts": execution.economic_facts_identity},
        )
        connection.execute(
            "INSERT OR IGNORE INTO testnet_campaign_execution_conflicts VALUES (?, ?, ?, ?, ?, ?)",
            (
                conflict_id,
                identity,
                prior[0],
                execution.economic_facts_identity,
                self._json(_encode_execution(execution)),
                recorded_at.identity_payload(),
            ),
        )
        for owner in affected:
            self._quarantine(
                connection,
                owner.command_id,
                identity,
                "conflicting_execution_economics",
                recorded_at,
            )
        connection.execute(
            "UPDATE testnet_campaign_executions SET status='CONFLICT', reason='conflicting_execution_economics' "
            "WHERE execution_identity=?",
            (identity,),
        )
        return TestnetSettlementReceipt(
            identity,
            "QUARANTINED",
            command_id,
            allocation_id,
            None,
            "conflicting_execution_economics",
        )

    def _record_route_conflict(self, connection, execution, owner, recorded_at):
        identity = execution.execution_identity
        self._quarantine(
            connection, owner.command_id, identity, "execution_owner_conflict", recorded_at
        )
        connection.execute(
            "UPDATE testnet_campaign_executions SET status='CONFLICT', command_id=?, allocation_id=?, "
            "reason='execution_owner_conflict' WHERE execution_identity=?",
            (owner.command_id, owner.allocation_id, identity),
        )
        return TestnetSettlementReceipt(
            identity,
            "QUARANTINED",
            owner.command_id,
            owner.allocation_id,
            None,
            "execution_owner_conflict",
        )

    def _resolve_owner(self, connection, execution):
        metadata = connection.execute(
            "SELECT account_scope_id, generation_id FROM testnet_admission_metadata WHERE singleton=1"
        ).fetchone()
        if metadata != (execution.account_scope_id, execution.generation_id):
            return None
        by_client = (
            None
            if execution.client_order_id is None
            else self._owner_by_client(
                connection,
                execution.account_scope_id,
                execution.generation_id,
                execution.symbol,
                execution.client_order_id,
            )
        )
        by_venue = self._owner_by_venue(
            connection,
            execution.account_scope_id,
            execution.generation_id,
            execution.symbol,
            execution.venue_order_id,
        )
        return by_client or by_venue

    def _quarantine(self, connection, command_id, execution_identity, reason, recorded_at):
        connection.execute(
            "INSERT OR IGNORE INTO testnet_campaign_settlement_quarantines VALUES (?, ?, ?, ?)",
            (command_id, execution_identity, reason, recorded_at.identity_payload()),
        )

    def _mark_unresolved(self, connection, identity, reason):
        connection.execute(
            "UPDATE testnet_campaign_executions SET status='UNRESOLVED', reason=? WHERE execution_identity=?",
            (reason, identity),
        )
        return TestnetSettlementReceipt(identity, "UNRESOLVED", None, None, None, reason)

    @staticmethod
    def _owner_by_command(connection, command_id):
        row = connection.execute(
            "SELECT account_scope_id, generation_id, symbol, client_order_id, venue_order_id, "
            "managed_order_id, command_id, campaign_id, grid_id, allocation_id, run_id, "
            "manifest_id, effective_profile_id, epoch_id FROM testnet_admission_order_owners "
            "WHERE command_id=?",
            (command_id,),
        ).fetchone()
        return None if row is None else TestnetOrderOwner(*row)

    @staticmethod
    def _owner_by_client(connection, account_scope_id, generation_id, symbol, client_order_id):
        row = connection.execute(
            "SELECT account_scope_id, generation_id, symbol, client_order_id, venue_order_id, "
            "managed_order_id, command_id, campaign_id, grid_id, allocation_id, run_id, "
            "manifest_id, effective_profile_id, epoch_id FROM testnet_admission_order_owners "
            "WHERE account_scope_id=? AND generation_id=? AND symbol=? AND client_order_id=?",
            (account_scope_id, generation_id, symbol, client_order_id),
        ).fetchone()
        return None if row is None else TestnetOrderOwner(*row)

    @staticmethod
    def _owner_by_venue(connection, account_scope_id, generation_id, symbol, venue_order_id):
        row = connection.execute(
            "SELECT account_scope_id, generation_id, symbol, client_order_id, venue_order_id, "
            "managed_order_id, command_id, campaign_id, grid_id, allocation_id, run_id, "
            "manifest_id, effective_profile_id, epoch_id FROM testnet_admission_order_owners "
            "WHERE account_scope_id=? AND generation_id=? AND symbol=? AND venue_order_id=?",
            (account_scope_id, generation_id, symbol, venue_order_id),
        ).fetchone()
        return None if row is None else TestnetOrderOwner(*row)

    def _bind_venue_order(self, connection, owner, venue_order_id):
        existing = self._owner_by_venue(
            connection, owner.account_scope_id, owner.generation_id, owner.symbol, venue_order_id
        )
        if existing is not None and existing.command_id != owner.command_id:
            raise ValueError("venue order identity is already bound to another owner")
        if owner.venue_order_id not in (None, venue_order_id):
            raise ValueError("command is already bound to a different venue order")
        connection.execute(
            "UPDATE testnet_admission_order_owners SET venue_order_id=? WHERE command_id=?",
            (venue_order_id, owner.command_id),
        )

    def _bind_canonical_paired_order(self, connection, owner, venue_order_id, event_time):
        allocation = self._allocation_projection(connection, owner.allocation_id)
        if any(item.order_id == owner.managed_order_id for item in allocation.reservations):
            return
        row = connection.execute(
            "SELECT command_json FROM testnet_admission_outbox WHERE command_id=?",
            (owner.command_id,),
        ).fetchone()
        if row is None:
            raise ValueError("paired command has no durable canonical command payload")
        command = _decode_intent(json.loads(row[0]))
        exact = command.exact_order_intent
        if (
            exact is None
            or exact.side != "SELL"
            or exact.role != "paired_sell"
            or exact.paired_obligation_id is None
        ):
            raise ValueError("command owner is missing its canonical reservation")
        managed = next(
            (item for item in allocation.managed_orders if item.order_id == owner.managed_order_id),
            None,
        )
        if (
            managed is None
            or managed.side != "SELL"
            or managed.state is not ManagedOrderState.ACTIVE
            or managed.paired_obligation_id != exact.paired_obligation_id
            or managed.lot_id != exact.lot_id
            or managed.rung_id != exact.rung_id
            or managed.requested_base_quantity != exact.base_quantity.decimal
            or managed.paired_price != exact.price.decimal
        ):
            raise ValueError("paired rung sell differs from its owned canonical obligation")
        batch = build_order_reservation_batch(
            run_id=owner.run_id,
            allocation_id=owner.allocation_id,
            epoch_id=owner.epoch_id,
            source_event_id=content_identity(
                "testnet-paired-venue-binding/v1",
                {"command_id": owner.command_id, "venue_order_id": venue_order_id},
            ),
            event_time=event_time,
            processing_position=allocation.processing_position + 1,
            order_id=owner.managed_order_id,
            reservation_id=content_identity(
                "testnet-grid-order-reservation/v1",
                {"command_id": owner.command_id},
            ),
            side="SELL",
            base_asset=owner.symbol.removesuffix("USDT"),
            quote_asset="USDT",
            requested_base_quantity=_native(exact.base_quantity.decimal),
            fixed_quote_principal=_native(exact.fixed_quote_principal.decimal),
            fee_asset="USDT",
            fee_rate=ExactDecimal.parse("0", kind="rate"),
            lot_id=exact.lot_id,
            origin_epoch_id=exact.epoch_id,
        )
        projection = apply_posting_batch(allocation, batch)
        if not projection.last_invariants.passed:
            raise ValueError("paired venue binding failed canonical allocation invariants")
        self._append_batch(connection, batch, projection)

    def _allocation_projection(self, connection, allocation_id):
        row = connection.execute(
            "SELECT projection_json, fingerprint FROM testnet_admission_allocations WHERE allocation_id=?",
            (allocation_id,),
        ).fetchone()
        if row is None:
            raise ValueError("settlement allocation is not initialized")
        # Always read inside the current transaction. A rollback, concurrent
        # writer or corrupted payload cannot reuse a different durable row.
        if isinstance(connection, _DrainConnection):
            cached = connection.projections.get(allocation_id)
            if cached is not None and row == cached[0]:
                return cached[1]
        projection = _decode_projection(json.loads(row[0]))
        if projection.fingerprint != row[1]:
            raise RuntimeError("canonical allocation projection fingerprint diverged")
        if isinstance(connection, _DrainConnection):
            connection.remember(allocation_id, row, projection)
        return projection

    def _append_batch(self, connection, batch, projection):
        # Both durable rows describe the same immutable post-fill projection.
        fingerprint = projection.fingerprint
        connection.execute(
            "INSERT INTO testnet_admission_posting_batches VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                batch.allocation_id,
                batch.processing_position,
                batch.schema_version,
                batch.source_event_id,
                batch.batch_id,
                self._json(_encode_batch(batch)),
                fingerprint,
            ),
        )
        encoded = self._json(_encode_projection(projection))
        connection.execute(
            "UPDATE testnet_admission_allocations SET projection_json=?, fingerprint=? WHERE allocation_id=?",
            (encoded, fingerprint, batch.allocation_id),
        )
        if isinstance(connection, _DrainConnection):
            connection.remember(batch.allocation_id, (encoded, fingerprint), projection)

    def pending_execution_ids(self) -> tuple[str, ...]:
        with closing(self._connect()) as connection:
            return tuple(
                row[0]
                for row in connection.execute(
                    "SELECT execution_identity FROM testnet_campaign_executions "
                    "WHERE status='UNRESOLVED' ORDER BY execution_identity"
                )
            )

    def quarantined_command_ids(self) -> tuple[str, ...]:
        with closing(self._connect()) as connection:
            return tuple(
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT command_id FROM testnet_campaign_settlement_quarantines ORDER BY command_id"
                )
            )

    @staticmethod
    def has_unresolved_evidence(connection: sqlite3.Connection) -> bool:
        """Transaction-local dispatch gate over retained unresolved evidence."""
        return any(
            connection.execute(statement).fetchone() is not None
            for statement in (
                "SELECT 1 FROM testnet_campaign_executions WHERE status IN ('UNRESOLVED','CONFLICT') LIMIT 1",
                "SELECT 1 FROM testnet_campaign_execution_conflicts LIMIT 1",
                "SELECT 1 FROM testnet_campaign_settlement_quarantines LIMIT 1",
                "SELECT 1 FROM testnet_campaign_reconciliation_holds WHERE cleared_at IS NULL LIMIT 1",
            )
        )

    def requires_reconciliation(self) -> bool:
        with closing(self._connect()) as connection:
            return self.has_unresolved_evidence(connection)

    def require_account_reconciliation(self, reason: str, *, recorded_at: DomainTime) -> None:
        hold_id = content_identity(
            "testnet-campaign-reconciliation-hold/v1",
            {"reason": reason, "recorded_at": recorded_at},
        )
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT OR IGNORE INTO testnet_campaign_reconciliation_holds VALUES (?, ?, ?, NULL)",
                (hold_id, reason, recorded_at.identity_payload()),
            )

    def checkpoint(
        self,
        *,
        observation: TestnetAccountState,
        cutoff: DomainTime,
        source_coverage_complete: bool = False,
        open_orders: tuple[TestnetOrderUpdate, ...] | None = None,
    ) -> TestnetCampaignCheckpoint:
        if not isinstance(cutoff, DomainTime):
            raise TypeError("campaign checkpoint cutoff must be DomainTime")
        if type(observation) is not TestnetAccountState:
            raise TypeError(
                "campaign checkpoint requires a typed Testnet account-state observation"
            )
        if type(source_coverage_complete) is not bool:
            raise TypeError("source coverage completeness must be boolean")
        if observation.observation_kind != "account_snapshot":
            raise ValueError("campaign checkpoint requires a complete account snapshot")
        if observation.received_time.value > cutoff.value:
            raise ValueError("account snapshot was received after the campaign checkpoint cutoff")
        if observation.exchange_update_time.value > observation.received_time.value:
            raise ValueError("account snapshot exchange time is after its local receipt")
        observed = {
            item.asset: item.free.decimal + item.locked.decimal for item in observation.balances
        }
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE" if open_orders is not None else "BEGIN")
            metadata = connection.execute(
                "SELECT account_scope_id, generation_id, campaign_id FROM testnet_admission_metadata WHERE singleton=1"
            ).fetchone()
            if metadata is None:
                raise ValueError("campaign settlement is not initialized")
            if (observation.account_scope_id, observation.generation_id) != metadata[:2]:
                raise ValueError("account snapshot identity differs from the active campaign")
            manifest = self._admission.account_store.load_pinned_manifest(metadata[2], metadata[1])
            max_effect_time = self._latest_ledger_effect_time(connection)
            if max_effect_time is not None and max_effect_time > cutoff.value:
                raise ValueError("checkpoint cutoff predates a committed ledger effect")
            rows = connection.execute(
                "SELECT grid_id, allocation_id, projection_json, fingerprint "
                "FROM testnet_admission_allocations ORDER BY grid_id"
            ).fetchall()
            grid_balances = []
            projections = []
            totals: dict[str, Decimal] = {}
            for grid_id, allocation_id, raw, fingerprint in rows:
                projection = _decode_projection(json.loads(raw))
                if projection.fingerprint != fingerprint:
                    raise RuntimeError("canonical allocation projection fingerprint diverged")
                projections.append(projection)
                balances = tuple(
                    sorted(
                        (
                            asset,
                            ExactDecimal.parse(
                                format(projection.balance(asset), "f"), kind="native_asset_quantity"
                            ),
                        )
                        for asset in {item.native_asset for item in projection.balances}
                        if projection.balance(asset) != 0
                    )
                )
                grid_balances.append((grid_id, balances))
                for asset, quantity in balances:
                    totals[asset] = totals.get(asset, Decimal("0")) + quantity.decimal
            unsettled: dict[str, Decimal] = {}
            pending_ids = []
            for identity, raw in connection.execute(
                "SELECT execution_identity, execution_json FROM testnet_campaign_executions WHERE status='UNRESOLVED'"
            ):
                pending_ids.append(identity)
                execution = _decode_execution(json.loads(raw))
                if (execution.account_scope_id, execution.generation_id) != metadata[:2]:
                    continue
                base = execution.symbol.removesuffix("USDT")
                quote = "USDT"
                signed: dict[str, Decimal] = {
                    base: execution.last_base_quantity.decimal,
                    quote: -execution.last_quote_quantity.decimal,
                }
                if execution.side == "SELL":
                    signed = {
                        base: -execution.last_base_quantity.decimal,
                        quote: execution.last_quote_quantity.decimal,
                    }
                if execution.commission_asset and execution.commission_quantity.decimal:
                    signed[execution.commission_asset] = (
                        signed.get(execution.commission_asset, Decimal("0"))
                        - execution.commission_quantity.decimal
                    )
                for asset, delta in signed.items():
                    unsettled[asset] = unsettled.get(asset, Decimal("0")) + delta
            opening = connection.execute(
                "SELECT native_balances_json FROM testnet_campaign_opening_custody"
            ).fetchone()
            unallocated = {manifest.quote_asset: manifest.unallocated_quote.decimal}
            if opening is not None:
                unallocated.update(
                    {asset: Decimal(amount) for asset, amount in json.loads(opening[0]).items()}
                )
            for asset, amount in unallocated.items():
                totals[asset] = totals.get(asset, Decimal("0")) + amount
            unexplained = {
                asset: observed.get(asset, Decimal("0"))
                - totals.get(asset, Decimal("0"))
                - unsettled.get(asset, Decimal("0"))
                for asset in set(observed) | set(totals) | set(unsettled)
            }
            quarantines = tuple(
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT command_id FROM testnet_campaign_settlement_quarantines ORDER BY command_id"
                )
            )
            conflict_ids = tuple(
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT execution_identity FROM testnet_campaign_execution_conflicts "
                    "ORDER BY execution_identity"
                )
            )
            if open_orders is not None:
                source_coverage_complete = source_coverage_complete and self._open_orders_match(
                    connection,
                    projections,
                    open_orders,
                )
            holds = connection.execute(
                "SELECT hold_id, reason, recorded_at FROM testnet_campaign_reconciliation_holds "
                "WHERE cleared_at IS NULL ORDER BY recorded_at, hold_id"
            ).fetchall()
            hold_reasons = []
            can_clear = (
                open_orders is not None
                and source_coverage_complete
                and not pending_ids
                and not quarantines
                and not conflict_ids
                and not any(unexplained.values())
            )
            for hold_id, reason, recorded in holds:
                required = datetime.fromisoformat(recorded.replace("Z", "+00:00"))
                if (
                    can_clear
                    and observation.received_time.value > required
                    and (
                        reason == "authenticated_private_stream_gap"
                        or observation.exchange_update_time.value >= required
                    )
                ):
                    connection.execute(
                        "UPDATE testnet_campaign_reconciliation_holds SET cleared_at=? WHERE hold_id=?",
                        (cutoff.identity_payload(), hold_id),
                    )
                else:
                    hold_reasons.append(reason)
            connection.commit()
        return TestnetCampaignCheckpoint(
            "testnet-campaign-checkpoint/v1",
            metadata[0],
            metadata[1],
            cutoff,
            observation.state_identity,
            source_coverage_complete,
            tuple((grid_id, fingerprint) for grid_id, _, _, fingerprint in rows),
            tuple(grid_balances),
            _exact_balances(unallocated),
            _exact_balances(totals),
            _exact_balances(observed),
            _exact_balances(unsettled),
            _exact_balances(unexplained),
            tuple(sorted(pending_ids)),
            conflict_ids,
            quarantines,
            tuple(dict.fromkeys(hold_reasons)),
        )

    @staticmethod
    def _open_orders_match(connection, projections, observations):
        observed = {
            (
                order.account_scope_id,
                order.generation_id,
                order.symbol,
                order.client_order_id,
                order.venue_order_id,
                order.original_base_quantity.decimal,
                order.cumulative_base_quantity.decimal,
                Fraction(order.cumulative_quote_quantity.decimal),
            )
            for order in observations
            if order.order_status in ("NEW", "PARTIALLY_FILLED")
        }
        projection_orders = {}
        executed_quote: defaultdict[str, Fraction] = defaultdict(Fraction)
        for projection in projections:
            reserved = {
                item.order_id
                for item in projection.reservations
                if item.state is not ReservationState.RECONCILED_TERMINAL
            }
            for order in projection.managed_orders:
                # The canonical fill can create an unbound virtual paired order.
                if order.order_id in reserved and order.state in (
                    ManagedOrderState.ACTIVE,
                    ManagedOrderState.PARTIALLY_FILLED,
                    ManagedOrderState.CANCELLATION_PENDING,
                    ManagedOrderState.OUTCOME_UNKNOWN,
                ):
                    projection_orders[order.order_id] = order
            for fill in projection.fills:
                executed_quote[fill.order_id] += Fraction(fill.quote_quantity)
        local = {
            (
                account,
                generation,
                symbol,
                client_id,
                venue_id,
                order.requested_base_quantity,
                order.cumulative_base_quantity,
                executed_quote[managed_id],
            )
            for account, generation, symbol, client_id, venue_id, managed_id in connection.execute(
                "SELECT account_scope_id, generation_id, symbol, client_order_id, "
                "venue_order_id, managed_order_id FROM testnet_admission_order_owners"
            )
            if (order := projection_orders.get(managed_id)) is not None
        }
        return (
            len(local) == len(projection_orders)
            and len(observed) == len(observations)
            and local == observed
        )

    @staticmethod
    def _latest_ledger_effect_time(connection: sqlite3.Connection):
        timestamps = []
        initialized = connection.execute(
            "SELECT initialized_at FROM testnet_admission_metadata WHERE singleton=1"
        ).fetchone()
        if initialized is not None:
            timestamps.append(
                DomainTime(datetime.fromisoformat(str(initialized[0]).replace("Z", "+00:00"))).value
            )
        timestamps.extend(
            DomainTime(datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))).value
            for row in connection.execute("SELECT recorded_at FROM testnet_campaign_executions")
        )
        timestamps.extend(
            DomainTime(datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))).value
            for row in connection.execute(
                "SELECT recorded_at FROM testnet_campaign_execution_conflicts"
            )
        )
        for (raw,) in connection.execute(
            "SELECT batch_json FROM testnet_admission_posting_batches"
        ):
            timestamps.append(_decode_batch(json.loads(raw)).event_time.value)
        return max(timestamps, default=None)


def _native(value: Decimal) -> ExactDecimal:
    return ExactDecimal.parse(format(value, "f"), kind="native_asset_quantity")


def _exact_balances(values: Mapping[str, Decimal]) -> tuple[tuple[str, ExactDecimal], ...]:
    return tuple(
        sorted((asset, _native(amount)) for asset, amount in values.items() if amount != 0)
    )


def _encode_execution(execution: TestnetExecution) -> dict[str, object]:
    return {
        "schema_version": execution.schema_version,
        "environment": execution.environment,
        "account_scope_id": execution.account_scope_id,
        "generation_id": execution.generation_id,
        "symbol": execution.symbol,
        "client_order_id": execution.client_order_id,
        "venue_order_id": execution.venue_order_id,
        "trade_id": execution.trade_id,
        "side": execution.side,
        "last_base_quantity": execution.last_base_quantity.to_payload(),
        "last_quote_quantity": execution.last_quote_quantity.to_payload(),
        "last_price": execution.last_price.to_payload(),
        "commission_quantity": execution.commission_quantity.to_payload(),
        "commission_asset": execution.commission_asset,
        "exchange_transaction_time": execution.exchange_transaction_time.identity_payload(),
        "received_time": execution.received_time.identity_payload(),
        "source_channel": execution.source_channel,
        "source_event_identity": execution.source_event_identity,
        "source_payload_sha256": execution.source_payload_sha256,
        "managed_order_id": execution.managed_order_id,
    }


_EXECUTION_FIELDS = frozenset(field.name for field in fields(TestnetExecution))


def _decode_execution(payload: Mapping[str, object]) -> TestnetExecution:
    if payload.keys() - _EXECUTION_FIELDS:
        raise ValueError("unexpected stored Testnet execution field")
    return TestnetExecution(
        schema_version=_required_string(payload, "schema_version"),
        environment=_required_string(payload, "environment"),
        account_scope_id=_required_string(payload, "account_scope_id"),
        generation_id=_required_string(payload, "generation_id"),
        symbol=_required_string(payload, "symbol"),
        client_order_id=_optional_string(payload, "client_order_id"),
        venue_order_id=_required_string(payload, "venue_order_id"),
        trade_id=_required_integer(payload, "trade_id"),
        side=_required_string(payload, "side"),
        last_base_quantity=_required_exact_decimal(payload, "last_base_quantity"),
        last_quote_quantity=_required_exact_decimal(payload, "last_quote_quantity"),
        last_price=_required_exact_decimal(payload, "last_price"),
        commission_quantity=_required_exact_decimal(payload, "commission_quantity"),
        commission_asset=_optional_string(payload, "commission_asset"),
        exchange_transaction_time=_required_domain_time(payload, "exchange_transaction_time"),
        received_time=_required_domain_time(payload, "received_time"),
        source_channel=_required_string(payload, "source_channel"),
        source_event_identity=_required_string(payload, "source_event_identity"),
        source_payload_sha256=_required_string(payload, "source_payload_sha256"),
        managed_order_id=_optional_string(payload, "managed_order_id")
        if "managed_order_id" in payload
        else None,
    )


def _required_value(payload: Mapping[str, object], name: str) -> object:
    try:
        return payload[name]
    except KeyError as exc:
        raise ValueError(f"stored Testnet execution is missing {name}") from exc


def _required_string(payload: Mapping[str, object], name: str) -> str:
    value = _required_value(payload, name)
    if not isinstance(value, str):
        raise ValueError(f"stored Testnet execution field {name} must be a string")
    return value


def _optional_string(payload: Mapping[str, object], name: str) -> str | None:
    value = _required_value(payload, name)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"stored Testnet execution field {name} must be a string or null")
    return value


def _required_integer(payload: Mapping[str, object], name: str) -> int:
    value = _required_value(payload, name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"stored Testnet execution field {name} must be an integer")
    return value


def _required_exact_decimal(payload: Mapping[str, object], name: str) -> ExactDecimal:
    value = _required_value(payload, name)
    if not isinstance(value, dict) or set(value) != {"kind", "value"}:
        raise ValueError(f"stored Testnet execution field {name} must be an exact decimal payload")
    kind, source = value["kind"], value["value"]
    if not isinstance(kind, str) or not isinstance(source, str):
        raise ValueError(f"stored Testnet execution field {name} has invalid exact decimal values")
    return ExactDecimal.parse(source, kind=kind)


def _required_domain_time(payload: Mapping[str, object], name: str) -> DomainTime:
    value = _required_string(payload, name)
    return DomainTime(datetime.fromisoformat(value.replace("Z", "+00:00")))
