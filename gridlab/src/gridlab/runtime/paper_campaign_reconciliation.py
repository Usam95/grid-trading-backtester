"""Read-only comparison of frozen Paper simulator evidence and canonical allocation."""

from dataclasses import dataclass
import json
import sqlite3

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    ManagedOrderState,
    ReservationState,
)
from gridlab.runtime.paper import PaperExecutionState, PaperSimulationSnapshot
from gridlab.runtime.paper_snapshot_codec import encode_snapshot
from gridlab.runtime.paper_snapshot_codec import decode_snapshot
from gridlab.persistence.allocation_journal import _decode_projection


@dataclass(frozen=True)
class FrozenPaperOrderComparison:
    matched_order_ids: tuple[str, ...]
    pending_intent_ids: tuple[str, ...]
    findings: tuple[str, ...]

    @property
    def reconciled(self) -> bool:
        return not self.findings and not self.pending_intent_ids


def reconcile_frozen_paper_orders(
    *,
    symbol: str,
    allocation: AllocationProjection,
    snapshot: PaperSimulationSnapshot,
    pending_intent_ids: tuple[str, ...] = (),
) -> FrozenPaperOrderComparison:
    """Compare persisted facts without changing orders, reservations or balances.

    Pending intent IDs must come from the caller's durable decision boundary.
    They remain unresolved even when an acknowledged order matches a rung.
    """
    if not isinstance(allocation, AllocationProjection) or not allocation.last_invariants.passed:
        raise ValueError("valid canonical allocation required")
    if (
        not snapshot.base_asset
        or not snapshot.quote_asset
        or symbol != snapshot.base_asset + snapshot.quote_asset
    ):
        raise ValueError("Paper reconciliation symbol mismatch")
    if not isinstance(pending_intent_ids, tuple) or len(set(pending_intent_ids)) != len(
        pending_intent_ids
    ):
        raise ValueError("pending intent identities must be unique")
    if any(not isinstance(i, str) or not i.startswith("sha256:") for i in pending_intent_ids):
        raise ValueError("invalid pending intent identity")
    # Validate the simulator's full identity and internal evidence before comparison.
    encode_snapshot(snapshot)
    findings = []
    matched = []
    orders = {o.order_id: o for o in allocation.managed_orders}
    simulated = {o.accepted_order_id: o for o in snapshot.state.orders}
    if len(orders) != len(allocation.managed_orders) or len(simulated) != len(
        snapshot.state.orders
    ):
        raise ValueError("duplicate order identity")
    states = {
        ManagedOrderState.ACTIVE: PaperExecutionState.ACKNOWLEDGED,
        ManagedOrderState.PARTIALLY_FILLED: PaperExecutionState.PARTIALLY_FILLED,
        ManagedOrderState.FILLED: PaperExecutionState.FILLED,
        ManagedOrderState.CANCELLED: PaperExecutionState.CANCELLED,
    }
    for order_id in sorted(set(orders) | set(simulated)):
        order = orders.get(order_id)
        paper = simulated.get(order_id)
        if order is None or paper is None:
            findings.append(f"missing-order-evidence:{order_id}")
            continue
        if order.state not in states:
            findings.append(f"unsupported-order-state:{order_id}")
            continue
        expected = states[order.state]
        if (
            paper.state != expected
            or paper.schema_version != "paper-order-record/v2"
            or paper.symbol != symbol
            or paper.side != order.side
            or order.base_asset != snapshot.base_asset
            or order.quote_asset != snapshot.quote_asset
            or paper.quantity != order.requested_base_quantity
            or paper.epoch_id != order.grid_plan_epoch_id
            or paper.rung_id != order.rung_id
            or paper.paired_rung_id != order.paired_rung_id
            or not paper.accepted_order_id
            or paper.accepted_quantity != paper.quantity
            or paper.accepted_price != paper.limit_price
            or len(
                [
                    a
                    for a in paper.acknowledgements
                    if a.kind == "ORDER_ACCEPTANCE"
                    and a.event_id == order_id
                    and a.source_event_key == paper.order_id
                ]
            )
            != 1
        ):
            findings.append(f"order-terms-conflict:{order_id}")
            continue
        reservations = [
            r
            for r in allocation.reservations
            if r.order_id == order_id and r.state is not ReservationState.RECONCILED_TERMINAL
        ]
        simulated_fills = [f for f in snapshot.state.fills if f.order_id == paper.order_id]
        if sum((f.quantity for f in simulated_fills), start=0) != order.cumulative_base_quantity:
            findings.append(f"fill-quantity-conflict:{order_id}")
            continue
        asset = order.quote_asset if order.side == "BUY" else order.base_asset
        if order.state in (ManagedOrderState.FILLED, ManagedOrderState.CANCELLED):
            if reservations:
                findings.append(f"terminal-reservation-conflict:{order_id}")
                continue
            matched.append(order_id)
            continue
        if (
            len(reservations) != 1
            or reservations[0].state is not ReservationState.ACTIVE
            or reservations[0].grid_plan_epoch_id != order.grid_plan_epoch_id
            or reservations[0].native_asset != asset
            or reservations[0].quantity <= 0
        ):
            findings.append(f"reservation-conflict:{order_id}")
            continue
        matched.append(order_id)
    for asset in {r.native_asset for r in allocation.reservations}:
        reserved = sum(r.quantity for r in allocation.reservations if r.native_asset == asset)
        if allocation.balance(asset, Account.RESERVED) != reserved:
            findings.append(f"reserved-balance-conflict:{asset}")
    for reservation in allocation.reservations:
        if (
            reservation.state is not ReservationState.RECONCILED_TERMINAL
            and reservation.order_id not in orders
        ):
            findings.append(f"orphan-reservation:{reservation.obligation_id}")
    return FrozenPaperOrderComparison(
        tuple(matched), tuple(sorted(pending_intent_ids)), tuple(findings)
    )


def compare_paper_runtime_journal(
    connection: sqlite3.Connection, *, symbol: str, run_id: str
) -> FrozenPaperOrderComparison:
    """Read an existing runtime journal inside the caller's consistent read transaction.

    The caller supplies the expected run binding. This is diagnostic evidence only.
    """
    if not connection.in_transaction:
        raise ValueError("Paper comparison requires a consistent transaction")
    row = connection.execute(
        "SELECT state_json, fingerprint FROM allocation_projection WHERE singleton=1"
    ).fetchone()
    if row is None:
        raise ValueError("missing allocation projection")
    allocation = _decode_projection(json.loads(row[0]))
    if allocation.fingerprint != row[1] or allocation.run_id != run_id:
        raise ValueError("allocation projection binding mismatch")
    row = connection.execute(
        "SELECT snapshot_identity, payload FROM engineering_paper_snapshots WHERE run_id=?",
        (run_id,),
    ).fetchone()
    if row is None:
        raise ValueError("missing Paper snapshot")
    snapshot = decode_snapshot(row[1])
    if json.loads(row[1])["identity"] != row[0]:
        raise ValueError("Paper snapshot identity mismatch")
    terminal = {"CONFIRMED_ACCEPTED", "RESOLVED_ACCEPTED", "CONFIRMED_REJECTED", "PROVEN_NO_EFFECT"}
    pending = tuple(
        command_id
        for command_id, lifecycle in connection.execute(
            "SELECT command_id, lifecycle FROM runtime_outbox ORDER BY command_id"
        )
        if lifecycle not in terminal
    )
    return reconcile_frozen_paper_orders(
        symbol=symbol, allocation=allocation, snapshot=snapshot, pending_intent_ids=pending
    )
