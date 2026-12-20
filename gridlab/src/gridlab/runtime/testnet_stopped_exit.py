"""Offline custody evidence for cancelled paired rung sells. No order authority."""

from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
import json
from pathlib import Path
import sqlite3

from gridlab.accounting.allocation import AllocationProjection, PairObligation, apply_posting_batch
from gridlab.persistence.allocation_journal import _decode_batch, _decode_projection
from gridlab.runtime.isolated import _decode_intent
from gridlab.runtime.testnet_recenter import check_attribution


@dataclass(frozen=True, slots=True)
class StoppedExit:
    account_owner: str
    account_scope_id: str
    campaign_id: str
    generation_id: str
    grid_id: str
    run_id: str
    allocation_id: str
    symbol: str
    projection_fingerprint: str
    pair: PairObligation
    buy_command_id: str
    sell_command_id: str
    buy_venue_order_id: str
    sell_venue_order_id: str
    fill_ids: tuple[str, ...]
    target: Decimal
    quantity: Decimal


def _projection(db, ledger, grid) -> AllocationProjection:
    state = AllocationProjection.initial(grid["run_id"], grid["allocation_id"])
    rows = db.execute("""SELECT batch_json,batch_id,projection_fingerprint
                         FROM testnet_admission_posting_batches ORDER BY processing_position""")
    for (payload, identity, fingerprint), ref in zip(
        rows, ledger["posting_references"], strict=True
    ):
        batch = _decode_batch(json.loads(payload))
        state = apply_posting_batch(state, batch)
        if not (
            batch.batch_id == identity == ref["batch_id"]
            and state.fingerprint == fingerprint == ref["projection_fingerprint"]
            and batch.processing_position == ref["processing_position"]
            and batch.source_event_id == ref["source_event_id"]
            and batch.allocation_id == ref["allocation_id"] == grid["allocation_id"]
            and state.last_invariants.passed
        ):
            raise ValueError("unverified posting history")
    ((saved, digest),) = db.execute(
        "SELECT projection_json,fingerprint FROM testnet_admission_allocations"
    )
    if not (
        state == _decode_projection(json.loads(saved))
        and state.fingerprint == digest == grid["projection_fingerprint"]
        and state.processing_position
        == grid["processing_position"]
        == ledger["source_positions"][state.allocation_id]
        and all(
            r.state.value == "RECONCILED_TERMINAL" and not r.quantity for r in state.reservations
        )
    ):
        raise ValueError("unverified terminal projection")
    return state


def _orders(db, ledger, grid, status, state):
    reported = {r["managed_order_id"]: r for r in grid["orders"]}
    confirmed = {r["command_id"]: r for r in status["orders"]}
    if len(confirmed) != len(status["orders"]) or len(reported) != len(state.managed_orders):
        raise ValueError("incomplete terminal order history")
    commands = {}
    for order in state.managed_orders:
        row = reported.pop(order.order_id)
        ack = confirmed.pop(row["command_id"])
        ((raw, scope, venue, generation, campaign),) = db.execute(
            """SELECT command_json, o.account_scope_id, d.venue_order_id,
                      d.account_generation_id, d.campaign_id
               FROM testnet_admission_outbox b
               JOIN testnet_campaign_dispatch_facts d USING(command_id)
               JOIN testnet_admission_order_owners o USING(command_id)
               WHERE b.status='DISPATCHED' AND d.state='ACKNOWLEDGED' AND b.command_id=?""",
            (row["command_id"],),
        )
        command = _decode_intent(json.loads(raw))
        intent = command.exact_order_intent
        (reservation,) = row["reservations"]
        if not (
            scope == ledger["account_scope_id"]
            and generation == ledger["generation_id"]
            and campaign == ledger["campaign_id"]
            and venue
            and venue == row["venue_order_id"] == ack["venue_order_id"]
            and ack["client_order_id"] == row["client_order_id"]
            and ack["status"] == row["dispatch_state"] == "ACKNOWLEDGED"
            and order.state.value in ("FILLED", "CANCELLED")
            and reservation["state"] == "RECONCILED_TERMINAL"
            and Decimal(reservation["quantity"]) == 0
            and reservation["asset"]
            == (order.base_asset if order.side == "SELL" else order.quote_asset)
            and order.state.value
            == row["state"]
            == row["execution_state"]
            == ack["execution_state"]
            and command.environment == "testnet"
            and command.command_id == row["command_id"]
            and command.managed_order_id == order.order_id
            and command.active_epoch_id == order.grid_plan_epoch_id == row["epoch_id"]
            and command.side == order.side == row["side"]
            and command.quantity.decimal
            == order.requested_base_quantity
            == Decimal(row["requested_base_quantity"])
            and order.cumulative_base_quantity == Decimal(row["cumulative_base_quantity"])
            and order.cumulative_net_base_quantity == Decimal(row["cumulative_net_base_quantity"])
            and intent
            and command.price
            and command.side == intent.side
            and ack["grid_id"] == grid["grid_id"]
            and ack["symbol"] == grid["symbol"]
            and ("side" not in ack or command.side == ack["side"])
            and ("price" not in ack or command.price.decimal == Decimal(ack["price"]))
            and (
                "base_quantity" not in ack
                or command.quantity.decimal == Decimal(ack["base_quantity"])
            )
            and intent.price == command.price
            and intent.base_quantity == command.quantity
            and intent.run_id == state.run_id
            and intent.allocation_id == state.allocation_id
            and intent.epoch_id == order.grid_plan_epoch_id
            and intent.rung_id == order.rung_id
        ):
            raise ValueError("unverified original command or order")
        commands[order.order_id] = (intent, row)
    if confirmed or reported:
        raise ValueError("unattributed order")
    return commands


def _custody(db, ledger, grid, state):
    ((raw,),) = db.execute("SELECT native_balances_json FROM testnet_campaign_opening_custody")
    outside = json.loads(raw)
    outside["USDT"] = ledger["manifest"]["unallocated_quote"]["value"]
    expected = ledger["expected_unallocated_balances"]
    observed = ledger["observed_account_balances"]
    canonical = ledger["canonical_account_balances"]
    for asset in (
        set(outside) | set(expected) | set(observed) | set(canonical) | set(grid["balances"])
    ):
        owned = Fraction(state.balance(asset))
        if not (
            Fraction(outside.get(asset, 0)) == Fraction(expected.get(asset, 0))
            and owned == Fraction(grid["balances"].get(asset, 0))
            and owned + Fraction(outside.get(asset, 0))
            == Fraction(observed.get(asset, 0))
            == Fraction(canonical.get(asset, 0))
        ):
            raise ValueError("native balance differs")


def _inspect(directory: Path) -> tuple[StoppedExit, ...]:
    def read(name):
        return json.loads((directory / name).read_text(encoding="utf-8"))

    opening = read("opening.json")
    status = read("status.json")
    ledger = read("financial-terminal.json")
    (grid,) = ledger["grids"]
    if not (
        opening["account_owner"]
        and opening["manifest"]["environment"] == "testnet"
        and opening["manifest"] == ledger["manifest"]
        and status["manifest_id"] == ledger["manifest_id"] == ledger["manifest"]["manifest_id"]
        and ledger["manifest"]["grids"] == [grid["profile"]]
        and all(
            grid[k] == grid["profile"][k] for k in ("grid_id", "symbol", "effective_profile_id")
        )
        and not any(
            grid["history_limits"][key + "_truncated"]
            for key in ("inventory_lots", "orders", "fills", "completed_cycles")
        )
        and all(opening[k] == status[k] == ledger[k] for k in ("generation_id", "campaign_id"))
        and status["state"] == "STOPPED"
        and status["order_authority"] is False
        and status["reconciled"] is True
        and status["private_handoff_pending"] is False
        and ledger["account_stop_state"]["status"] == grid["stop_state"]["status"] == "STOPPED"
        and ledger["source_coverage_complete"] is True
        and ledger["report_readiness"]
        == dict(consistent=True, reason_codes=[], status="CONSISTENT")
        and ledger["unexplained_native_differences"] == ledger["unsettled_native_deltas"] == {}
        and all(
            ledger[k] == []
            for k in (
                "conflict_execution_ids",
                "quarantined_command_ids",
                "unresolved_execution_ids",
                "reconciliation_hold_reasons",
                "reason_codes",
            )
        )
    ):
        raise ValueError("complete reconciled account STOP required")
    check_attribution(directory, ledger)
    uri = (directory / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM testnet_campaign_stops WHERE scope='account' AND requested_at=?",
            (ledger["account_stop_state"]["requested_at"],),
        ).fetchone():
            raise ValueError("missing durable account STOP")
        state = _projection(db, ledger, grid)
        _custody(db, ledger, grid, state)
        commands = _orders(db, ledger, grid, status, state)
    lots = [item for item in state.lots if item.inventory_quantity]
    exits = tuple(_inspect_lot(opening, ledger, grid, state, commands, lot) for lot in lots)
    if not exits:
        raise ValueError("no stopped inventory")
    (asset,) = {item.pair.base_asset for item in exits}
    if (
        len({lot.lot_id for lot in lots}) != len(lots)
        or len({item.sell_venue_order_id for item in exits}) != len(lots)
        or sum(Fraction(lot.inventory_quantity) for lot in lots) != Fraction(state.balance(asset))
    ):
        raise ValueError("stopped inventory does not reconcile")
    return exits


def _inspect_lot(opening, ledger, grid, state, commands, lot) -> StoppedExit:
    (pair,) = [p for p in state.pair_obligations if p.lot_id == lot.lot_id]
    buy, origin = commands[pair.origin_order_id]
    sell, exit_row = commands[pair.paired_order_id]
    reported = exit_row["paired_obligation"]
    (held,) = [r for r in grid["inventory_lots"] if r["lot_id"] == lot.lot_id]
    fills = tuple(f for f in state.fills if f.lot_id == lot.lot_id)
    quantity = pair.paired_base_quantity - pair.cumulative_sold_base_quantity
    if not (
        not any(item.retained_quantity for item in state.lots)
        and lot.origin_epoch_id == pair.origin_epoch_id == buy.epoch_id == sell.epoch_id
        and buy.side == "BUY"
        and sell.role == "paired_sell"
        and origin["state"] in ("CANCELLED", "FILLED")
        and exit_row["state"] == "CANCELLED"
        and held["stop_latched"] is True
        and held["paired_order_state"] == "CANCELLED"
        and held["paired_order_id"] == pair.paired_order_id
        and pair.lot_id == sell.lot_id == reported["lot_id"]
        and pair.obligation_id == sell.paired_obligation_id == reported["id"]
        and pair.origin_order_id == sell.origin_order_id == reported["origin_order_id"]
        and reported["origin_fill_id"] == sell.cause_id
        and sell.cause_id in {f.fill_id for f in fills if f.side == "BUY"}
        and sum(Fraction(f.base_quantity) for f in fills if f.side == "BUY")
        == Fraction(reported["acquired_base"])
        and buy.paired_price == sell.price
        and sell.price.decimal == Decimal(reported["intended_price"])
        and pair.paired_base_quantity
        == sell.base_quantity.decimal
        == Decimal(reported["paired_base"])
        and pair.cumulative_sold_base_quantity == Decimal(reported["sold_base"])
        and pair.residual_base_quantity == Decimal(reported["residual_base"])
        and pair.cumulative_net_base_quantity == Decimal(reported["net_base"])
        and quantity > 0
        and Fraction(quantity) + Fraction(pair.residual_base_quantity)
        == Fraction(lot.inventory_quantity)
        and lot.inventory_quantity == Decimal(held["inventory"])
    ):
        raise ValueError("released inventory differs from original paired rung sell")
    for asset in set(grid["fees_by_asset"]) | {f.fee_asset for f in state.fills}:
        if sum(Fraction(f.fee_quantity) for f in state.fills if f.fee_asset == asset) != Fraction(
            grid["fees_by_asset"].get(asset, 0)
        ):
            raise ValueError("fee totals differ")
    return StoppedExit(
        opening["account_owner"],
        ledger["account_scope_id"],
        ledger["campaign_id"],
        ledger["generation_id"],
        grid["grid_id"],
        state.run_id,
        state.allocation_id,
        grid["symbol"],
        state.fingerprint,
        pair,
        origin["command_id"],
        exit_row["command_id"],
        origin["venue_order_id"],
        exit_row["venue_order_id"],
        tuple(f.fill_id for f in fills),
        sell.price.decimal,
        quantity,
    )


def stopped_exits(directory: Path) -> tuple[StoppedExit, ...]:
    """Return historical economics only. Does not authorize or construct a replacement."""
    try:
        return _inspect(directory)
    except (OSError, sqlite3.Error, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("incomplete stopped exit evidence") from exc


def stopped_exit(directory: Path) -> StoppedExit:
    """Keep single-order restoration closed when selection would be ambiguous."""
    exits = stopped_exits(directory)
    if len(exits) != 1:
        raise ValueError("restoration requires exactly one stopped lot")
    return exits[0]
