"""Count paired intent slots from committed order evidence without rewriting history."""

import sqlite3
from collections.abc import Mapping

from gridlab.accounting.allocation import AllocationProjection, ManagedOrderState, ReservationState


def pending_slots(
    connection: sqlite3.Connection, projections: Mapping[str, AllocationProjection]
) -> dict[str, str]:
    pending = dict(
        connection.execute(
            "SELECT source_command_id,grid_id FROM testnet_campaign_paired_slots WHERE consumed_by_command_id IS NULL"
        )
    )
    if (
        not pending
        or not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='testnet_retiring_buys'"
        ).fetchone()
    ):
        return pending
    rows = connection.execute(
        """SELECT o.command_id,o.grid_id,o.run_id,o.allocation_id,o.managed_order_id,o.epoch_id
           FROM testnet_retiring_buys r
           JOIN testnet_campaign_cancellations c ON c.placement_command_id=r.placement_command_id
           JOIN testnet_admission_order_owners o ON o.command_id=c.placement_command_id
           WHERE c.state='RECONCILED' AND r.source_epoch=o.epoch_id AND o.venue_order_id IS NOT NULL"""
    )
    for command, grid, run, allocation_id, oid, epoch in rows:
        if pending.get(command) != grid:
            continue
        projection = projections[grid]
        if (projection.run_id, projection.allocation_id) != (run, allocation_id):
            raise ValueError("retiring order differs from grid allocation")
        (order,) = (o for o in projection.managed_orders if o.order_id == oid)
        if order.state is not ManagedOrderState.CANCELLED or order.cumulative_base_quantity:
            continue
        (reservation,) = (r for r in projection.reservations if r.order_id == oid)
        if not (
            projection.last_invariants.passed
            and order.side == "BUY"
            and order.grid_plan_epoch_id == epoch == reservation.grid_plan_epoch_id
            and not order.cumulative_net_base_quantity
            and reservation.native_asset == order.quote_asset
            and reservation.state is ReservationState.RECONCILED_TERMINAL
            and not reservation.quantity
            and not any(f.order_id == oid for f in projection.fills)
            and not any(pair.origin_order_id == oid for pair in projection.pair_obligations)
        ):
            raise ValueError("zero-fill retirement lacks complete release evidence")
        del pending[command]
    return pending
