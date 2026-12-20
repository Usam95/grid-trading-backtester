"""Durable STOP cancellation for orders owned by one shared Testnet campaign."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from gridlab.accounting.allocation import (
    ManagedOrderState,
    apply_posting_batch,
    reservation_release_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.contracts import (
    CommandAcknowledgement,
    ManagedCommandIntent,
    TestnetCancelRequestV1,
    VenueOrderState,
)
from gridlab.runtime.isolated import _decode_intent, _encode_intent, _testnet_cancel_intent
from gridlab.runtime.testnet import managed_client_order_id
from gridlab.runtime.testnet_campaign_dispatch import TestnetGridDispatchRoute
from gridlab.runtime.testnet_campaign_settlement import (
    SQLiteTestnetCampaignSettlementStore,
    TestnetSettlementReceipt,
    TestnetTerminalReceipt,
)
from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi
from gridlab.runtime.testnet_reconciliation import resolve_ambiguous_submission
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore, TestnetOrderOwner


@dataclass(frozen=True, slots=True)
class TestnetStopCancellation:
    placement_command_id: str
    cancellation_command_id: str
    state: str


class SQLiteTestnetCampaignCancellation:
    """Keep the original placement identity through cancel send and terminal reconciliation."""

    def __init__(
        self,
        path: str | Path,
        admission: SQLiteTestnetAdmissionStore,
        settlement: SQLiteTestnetCampaignSettlementStore,
    ) -> None:
        self._path = Path(path)
        self._admission = admission
        self._settlement = settlement
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """CREATE TABLE IF NOT EXISTS testnet_campaign_cancellations (
                    placement_command_id TEXT PRIMARY KEY REFERENCES testnet_admission_order_owners(command_id),
                    cancellation_command_id TEXT UNIQUE NOT NULL REFERENCES testnet_admission_outbox(command_id),
                    state TEXT NOT NULL CHECK (state IN ('IN_FLIGHT','ACKNOWLEDGED','AMBIGUOUS','RECONCILED')),
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS testnet_campaign_unsent_closures (
                    placement_command_id TEXT PRIMARY KEY REFERENCES testnet_admission_order_owners(command_id),
                    posting_batch_id TEXT,
                    recorded_at TEXT NOT NULL
                );"""
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=30)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def dispatch_stopped_orders(
        self,
        routes: Sequence[TestnetGridDispatchRoute],
        *,
        at: DomainTime,
    ) -> tuple[TestnetStopCancellation, ...]:
        routes_by_grid = {route.grid_id: route for route in routes}
        if len(routes_by_grid) != len(routes):
            raise ValueError("STOP cancellations require one route per grid")
        results = []
        for owner in self._admission.order_owners():
            if self._admission.stop_for_grid(owner.grid_id) is None:
                continue
            if owner.venue_order_id is None:
                self._close_unsent(owner, at)
                continue
            route = routes_by_grid.get(owner.grid_id)
            if route is None or (
                owner.symbol,
                owner.run_id,
                owner.allocation_id,
                owner.effective_profile_id,
                owner.generation_id,
            ) != (
                route.symbol,
                route.run_id,
                route.allocation_id,
                route.effective_profile_id,
                route.generation.generation_id,
            ):
                raise ValueError("STOP cancellation route differs from the durable order owner")
            claimed = self._queue_and_claim(owner, at)
            if claimed is None:
                continue
            results.append(self._dispatch_claim(route, owner, claimed, at))
        return tuple(results)

    def _dispatch_claim(self, route, owner, claimed, at) -> TestnetStopCancellation:
        try:
            result = route.adapter.dispatch(claimed, attempt_number=1, dispatched_at=at)
        except Exception:
            observed = None
        else:
            observed = (
                result.ingress_item.command_observation
                if result.command_id == claimed.command_id and result.ingress_item
                else None
            )
        accepted = (
            observed is not None
            and observed.command_id == claimed.command_id
            and observed.managed_order_id == owner.managed_order_id
            and observed.acknowledgement is CommandAcknowledgement.ACCEPTED
            and observed.venue_order_state is VenueOrderState.CANCELLED
            and observed.venue_order_id == owner.venue_order_id
        )
        state = "ACKNOWLEDGED" if accepted else "AMBIGUOUS"
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "UPDATE testnet_campaign_cancellations SET state=? WHERE placement_command_id=? "
                "AND state='IN_FLIGHT'",
                (state, owner.command_id),
            )
        return TestnetStopCancellation(owner.command_id, claimed.command_id, state)

    def dispatch_retiring_buys(
        self, routes, *, journal, session, authorization, at, placement_time
    ):
        from gridlab.runtime.testnet_epoch_journal import SQLiteEpochJournal

        if type(journal) is not SQLiteEpochJournal or journal._path != self._path.resolve():
            raise ValueError("foreign transition store")
        transition = journal.latest()
        if not transition or transition.phase != "CANCELLING" or journal.requires_reconciliation:
            raise ValueError("no owned cancelling transition")
        campaign, grid, run = journal._scope
        matching = [route for route in routes if route.grid_id == grid]
        if len(matching) != 1 or campaign != authorization.campaign_id:
            raise ValueError("missing or ambiguous transition route")
        route = matching[0]
        owners = {
            o.managed_order_id: o
            for o in self._admission.order_owners()
            if o.grid_id == grid and o.run_id == run and o.campaign_id == campaign
        }
        results = []
        for order_id in transition.buy_ids:
            at = placement_time(authorization, at)
            owner = owners.get(order_id)
            if (
                owner is None
                or owner.epoch_id != transition.source_epoch_id
                or owner.venue_order_id is None
                or owner.generation_id != authorization.account_generation_id
                or owner.account_scope_id != authorization.account_scope_id
                or (
                    owner.symbol,
                    owner.run_id,
                    owner.allocation_id,
                    owner.effective_profile_id,
                    owner.generation_id,
                )
                != (
                    route.symbol,
                    route.run_id,
                    route.allocation_id,
                    route.effective_profile_id,
                    route.generation.generation_id,
                )
            ):
                raise ValueError("retiring BUY differs from durable owner")

            def guard(db):
                session.require_active(
                    db, authorization.authorization_id, placement_time(authorization, at)
                )
                if (
                    journal._latest(db) != transition
                    or journal._owned != transition
                    or not journal._assessment(db, transition)
                ):
                    raise ValueError("financial transition assessment required")
                journal._guard(db, transition)

            claimed = self._queue_and_claim(owner, at, guard=guard)
            if claimed is not None:
                results.append(self._dispatch_claim(route, owner, claimed, at))
        return tuple(results)

    def _close_unsent(self, owner: TestnetOrderOwner, at: DomainTime) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            stop = self._admission.active_stop(connection, owner.grid_id)
            if (
                stop is None
                or stop.requested_at.value > at.value
                or self._settlement._owner_by_command(connection, owner.command_id) != owner
            ):
                return
            changed = connection.execute(
                "UPDATE testnet_admission_outbox SET status='DISPATCHED' "
                "WHERE command_id=? AND status='PENDING'",
                (owner.command_id,),
            ).rowcount
            if changed != 1:
                return
            projection = self._settlement._allocation_projection(connection, owner.allocation_id)
            batch_id = None
            if any(item.order_id == owner.managed_order_id for item in projection.reservations):
                batch = reservation_release_batch(
                    allocation=projection,
                    order_id=owner.managed_order_id,
                    source_event_id=content_identity(
                        "testnet-stopped-before-send/v1",
                        {"command_id": owner.command_id},
                    ),
                    event_time=at,
                )
                self._settlement._append_batch(
                    connection, batch, apply_posting_batch(projection, batch)
                )
                batch_id = batch.batch_id
            connection.execute(
                "INSERT INTO testnet_campaign_unsent_closures VALUES (?,?,?)",
                (owner.command_id, batch_id, at.identity_payload()),
            )

    def _queue_and_claim(
        self, owner: TestnetOrderOwner, at: DomainTime, *, guard=None
    ) -> ManagedCommandIntent | None:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            stop = self._admission.active_stop(connection, owner.grid_id)
            if guard is not None:
                guard(connection)
            elif stop is None or stop.requested_at.value > at.value:
                return None
            if self._settlement._owner_by_command(connection, owner.command_id) != owner:
                raise ValueError("STOP order owner changed before cancellation")
            projection = self._settlement._allocation_projection(connection, owner.allocation_id)
            order = next(
                (
                    item
                    for item in projection.managed_orders
                    if item.order_id == owner.managed_order_id
                ),
                None,
            )
            if order is None or order.state not in (
                ManagedOrderState.ACTIVE,
                ManagedOrderState.PARTIALLY_FILLED,
                ManagedOrderState.CANCELLATION_PENDING,
                ManagedOrderState.OUTCOME_UNKNOWN,
            ):
                return None
            if (
                connection.execute(
                    "SELECT 1 FROM testnet_campaign_cancellations WHERE placement_command_id=?",
                    (owner.command_id,),
                ).fetchone()
                is not None
            ):
                return None
            if (
                connection.execute(
                    "SELECT 1 FROM testnet_campaign_cancellations WHERE state='IN_FLIGHT' LIMIT 1"
                ).fetchone()
                is not None
            ):
                return None
            original = connection.execute(
                "SELECT command_json, decision_sequence FROM testnet_admission_outbox WHERE command_id=?",
                (owner.command_id,),
            ).fetchone()
            if original is None:
                raise ValueError("owned STOP order has no durable placement command")
            command = _decode_intent(json.loads(original[0]))
            if guard is not None and (
                command.side != "BUY"
                or order.side != "BUY"
                or order.state not in (ManagedOrderState.ACTIVE, ManagedOrderState.PARTIALLY_FILLED)
                or command.active_epoch_id != owner.epoch_id
            ):
                raise ValueError("only a known working BUY can retire")
            if (
                command.managed_order_id != owner.managed_order_id
                or managed_client_order_id(command) != owner.client_order_id
                or owner.venue_order_id is None
                or command.price is None
            ):
                raise ValueError("STOP order differs from durable placement terms")
            request = TestnetCancelRequestV1(
                schema_version="testnet-cancel-request/v1",
                account_scope_id=owner.account_scope_id,
                generation_id=owner.generation_id,
                managed_order_id=owner.managed_order_id,
                client_order_id=owner.client_order_id,
                venue_order_id=owner.venue_order_id,
                placement_command_id=owner.command_id,
                active_epoch_id=owner.epoch_id,
                side=command.side,
                quantity=command.quantity,
                price=command.price,
                requested_at=at,
            )
            cancel = _testnet_cancel_intent(request)
            connection.execute(
                "INSERT INTO testnet_admission_outbox VALUES (?, ?, ?, 'DISPATCHED')",
                (cancel.command_id, original[1], self._admission._json(_encode_intent(cancel))),
            )
            connection.execute(
                "INSERT INTO testnet_campaign_cancellations VALUES (?, ?, 'IN_FLIGHT', ?)",
                (owner.command_id, cancel.command_id, at.identity_payload()),
            )
            if guard is not None:
                connection.execute("""CREATE TABLE IF NOT EXISTS testnet_retiring_buys (
                    placement_command_id TEXT PRIMARY KEY REFERENCES testnet_campaign_cancellations(placement_command_id),
                    source_epoch TEXT NOT NULL)""")
                connection.execute(
                    "INSERT INTO testnet_retiring_buys VALUES (?,?)",
                    (owner.command_id, owner.epoch_id),
                )
            return cancel

    def reconcile_retiring_buy(
        self,
        command_id,
        apis_by_symbol,
        *,
        at,
        clock=None,
        on_execution: Callable[[TestnetSettlementReceipt], None] | None = None,
    ):
        owner = self._settlement.order_owner(command_id)
        with closing(self._connect()) as db:
            if (
                owner is None
                or not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='testnet_retiring_buys'"
                ).fetchone()
                or not db.execute(
                    "SELECT 1 FROM testnet_retiring_buys WHERE placement_command_id=? AND source_epoch=?",
                    (command_id, owner.epoch_id),
                ).fetchone()
            ):
                raise ValueError("missing durable retiring BUY claim")
        receipts: list[TestnetSettlementReceipt] = []
        result = self._reconcile(owner, command_id, apis_by_symbol, at, clock, receipts)
        # Finish posting and terminal resolution before invoking the application.
        if on_execution is not None:
            for receipt in receipts:
                on_execution(receipt)
        return result

    def reconcile_stop(
        self,
        command_id: str,
        apis_by_symbol: Mapping[str, BinanceSpotTestnetRestApi],
        *,
        at: DomainTime,
        clock: Callable[[], DomainTime] | None = None,
    ) -> TestnetTerminalReceipt:
        owner = self._settlement.order_owner(command_id)
        if owner is None or self._admission.stop_for_grid(owner.grid_id) is None:
            raise ValueError("STOP reconciliation requires a stopped, registry-owned order")
        return self._reconcile(owner, command_id, apis_by_symbol, at, clock)

    def _reconcile(
        self,
        owner,
        command_id,
        apis_by_symbol,
        at,
        clock,
        receipts: list[TestnetSettlementReceipt] | None = None,
    ) -> TestnetTerminalReceipt:
        with closing(self._connect()) as connection:
            cancellation = connection.execute(
                "SELECT 1 FROM testnet_campaign_cancellations WHERE placement_command_id=?",
                (command_id,),
            ).fetchone()
        # A successful Binance cancel can replace the original client order ID.
        # After our durable cancel claim, query the already-bound native order.
        bound_order_id = (
            int(owner.venue_order_id) if cancellation and owner.venue_order_id is not None else None
        )
        evidence = resolve_ambiguous_submission(
            apis_by_symbol[owner.symbol],
            symbol=owner.symbol,
            client_order_id=owner.client_order_id,
            account_scope_id=owner.account_scope_id,
            generation_id=owner.generation_id,
            received_at=clock or (lambda: at),
            max_queries=1,
            bound_order_id=bound_order_id,
        )
        if clock is not None:
            at = max(at, clock(), key=lambda value: value.value)
        order = evidence.order_update
        if order is None:
            return TestnetTerminalReceipt(command_id, "AWAITING_ORDER")
        if (
            order.symbol != owner.symbol
            or order.venue_order_id != owner.venue_order_id
            or (
                order.client_order_id != owner.client_order_id
                and (bound_order_id is None or order.order_status not in {"CANCELED", "CANCELLED"})
            )
            or any(
                item.symbol != owner.symbol or item.venue_order_id != owner.venue_order_id
                for item in evidence.executions
            )
        ):
            raise ValueError("STOP reconciliation differs from durable placement ownership")
        for execution in evidence.executions:
            receipt = self._settlement.settle_execution(execution, recorded_at=at)
            if receipts is not None and receipt.status == "APPLIED":
                if receipt.command_id != command_id or receipt.allocation_id != owner.allocation_id:
                    raise ValueError("retiring BUY execution differs from durable owner")
                receipts.append(receipt)
        if order.order_status in ("NEW", "PARTIALLY_FILLED", "PENDING_CANCEL"):
            return TestnetTerminalReceipt(command_id, "AWAITING_TERMINAL")
        result = self._settlement.reconcile_terminal_order(
            command_id,
            order,
            trade_history_complete=evidence.trade_history_complete is True,
            recorded_at=at,
        )
        if result.status in ("RECONCILED", "ALREADY_RECONCILED"):
            with closing(self._connect()) as connection, connection:
                connection.execute(
                    "UPDATE testnet_campaign_cancellations SET state='RECONCILED' "
                    "WHERE placement_command_id=?",
                    (command_id,),
                )
        return result
