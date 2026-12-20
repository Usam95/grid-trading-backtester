"""Fail-closed continuity checks over detached Testnet report checkpoints.

This consumes trusted committed reports. It does not authenticate a report,
infer venue order status or grant permission to dispatch.
"""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
import json

from gridlab.accounting.allocation import AllocationProjection, apply_posting_batch
from gridlab.canonical._identity import content_identity
from gridlab.persistence.allocation_journal import _decode_batch
from gridlab.runtime.testnet_recenter import check_pairs
from gridlab.runtime.testnet_epoch_retirement import check_suppressed


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _amount(raw):
    if not isinstance(raw, str):
        raise ValueError("expected native decimal text")
    value = Decimal(raw)
    _require(value.is_finite() and value >= 0, "invalid native amount")
    return Fraction(value)


def _index(rows, key):
    result = {}
    for row in rows:
        identity = row[key]
        _require(identity and identity not in result, f"missing or duplicate {key}")
        result[identity] = row
    return result


def _same(before, after, keys):
    for key in keys:
        _require(before[key] == after[key], f"{key} changed")


def _amounts(mapping):
    return {asset: _amount(value) for asset, value in mapping.items()}


def _match(expected, actual):
    values = _amounts(actual)
    _require(
        all(expected.get(k, 0) == values.get(k, 0) for k in expected.keys() | values.keys()),
        "native amounts differ",
    )


def _check_pending_pair(grid, order, orders, fills, lots, inventory):
    """Prove an unbound cumulative obligation solely to retire its partial BUY."""
    pair = order["paired_obligation"]
    _require(isinstance(pair, dict), "missing internal obligation")
    buy = orders.get(pair["origin_order_id"])
    lot = lots.get(pair["lot_id"])
    _require(
        buy
        and lot
        and buy["side"] == "BUY"
        and buy["state"] == "PARTIALLY_FILLED"
        and buy["epoch_id"] == order["epoch_id"]
        and buy["symbol"] == order["symbol"]
        and order["side"] == "SELL"
        and order["state"] == lot["paired_order_state"] == "ACTIVE"
        and lot["paired_order_id"] == order["managed_order_id"]
        and pair["origin_fill_id"] is None
        and not order["reservations"]
        and all(
            order[k] is None
            for k in ("venue_order_id", "client_order_id", "command_id", "dispatch_state")
        ),
        "ambiguous internal obligation",
    )
    expected = content_identity(
        "cumulative-pair-obligation/v1",
        {
            "run_id": grid["run_id"],
            "allocation_id": grid["allocation_id"],
            "origin_epoch_id": buy["epoch_id"],
            "origin_rung_id": buy["rung_id"],
            "origin_order_id": buy["managed_order_id"],
        },
    )
    qty = _amount(pair["paired_base"])
    net = _amount(pair["net_base"])
    _require(
        pair["id"] == expected
        and 0 < qty == _amount(order["requested_base_quantity"])
        and not any(
            _amount(order[k]) for k in ("cumulative_base_quantity", "cumulative_net_base_quantity")
        )
        and not _amount(pair["sold_base"])
        and 0 < _amount(pair["acquired_base"]) == _amount(buy["cumulative_base_quantity"])
        and net == qty + _amount(pair["residual_base"]) == inventory[pair["lot_id"]]
        and net == _amount(buy["cumulative_net_base_quantity"])
        and all(
            (f["lot_id"] == pair["lot_id"]) == (f["managed_order_id"] == buy["managed_order_id"])
            for f in fills.values()
        ),
        "unbacked internal obligation",
    )


def _audit_grid(grid, events, references, pending):
    symbol = grid["symbol"]
    base = symbol.removesuffix("USDT")
    _require(base and symbol.endswith("USDT"), "unsupported asset pair")
    limits = grid["history_limits"]
    for field in ("orders", "fills", "inventory_lots", "completed_cycles"):
        _require(
            limits[field + "_truncated"] is False and limits[field + "_total"] == len(grid[field]),
            "incomplete grid history",
        )
    orders = _index(grid["orders"], "managed_order_id")
    fills = _index(grid["fills"], "fill_id")
    cycles = _index(grid["completed_cycles"], "cycle_id")
    retirements = {
        key: ref["retiring_epoch_checkpoint"]
        for key, ref in references.items()
        if ref["allocation_id"] == grid["allocation_id"] and "retiring_epoch_checkpoint" in ref
    }
    for oid, row in tuple(orders.items()):
        if row["state"] == "SUPPRESSED":
            check_suppressed(row, orders, fills, cycles)
            proof = row["retirement"]
            _require(
                retirements.pop(proof["posting_batch_id"], None) == proof["checkpoint"],
                "retirement checkpoint differs",
            )
            del orders[oid]
        else:
            _require("retirement" not in row, "retirement on venue order")
    _require(not retirements, "missing retired order")
    lots = _index(grid["inventory_lots"], "lot_id")
    bound = {oid: o for oid, o in orders.items() if oid not in pending}
    _index(bound.values(), "venue_order_id")
    _index(grid["fills"], "posting_batch_id")
    _require(fills.keys() == events.keys(), "execution coverage differs")
    _require(len(set(grid["epoch_ids"])) == len(grid["epoch_ids"]), "duplicate epoch")
    positions = [
        r["processing_position"]
        for r in references.values()
        if r["allocation_id"] == grid["allocation_id"]
    ]
    _require(sorted(positions) == list(range(1, grid["processing_position"] + 1)), "posting gap")

    balances = {base: Fraction(0), "USDT": _amount(grid["profile"]["allocated_quote"]["value"])}
    fees: defaultdict[str, Fraction] = defaultdict(Fraction)
    cumulative: defaultdict[str, Fraction] = defaultdict(Fraction)
    net: defaultdict[str, Fraction] = defaultdict(Fraction)
    inventory: defaultdict[str, Fraction] = defaultdict(Fraction)
    latest = {}
    for fid, fill in sorted(
        fills.items(),
        key=lambda item: references[item[1]["posting_batch_id"]]["processing_position"],
    ):
        event = events[fid]
        order_id = fill["managed_order_id"]
        lot = fill["lot_id"]
        posting = references[fill["posting_batch_id"]]
        _require(
            posting["source_event_id"] == fid
            and posting["allocation_id"] == grid["allocation_id"]
            and event["status"] == "APPLIED",
            "fill posting differs",
        )
        _same(fill, event, ("side", "posting_batch_id", "fee_asset"))
        _same(fill, orders[order_id], ("epoch_id", "side"))
        _require(
            fill["base_asset"] == base
            and fill["quote_asset"] == "USDT"
            and fill["fee_asset"] in balances
            and lots[lot]["origin_epoch_id"] == fill["epoch_id"],
            "asset or lot origin differs",
        )
        names = ("base_quantity", "quote_quantity", "fee_quantity")
        qty, quote, fee = (_amount(fill[k]) for k in names)
        _require(
            min(qty, quote) > 0 and all(_amount(fill[k]) == _amount(event[k]) for k in names),
            "execution quantities differ",
        )
        sign = 1 if fill["side"] == "BUY" else -1
        if sign == 1:
            latest[lot] = fid
        else:
            _require(lots[lot]["paired_order_id"] == order_id, "wrong SELL lot")
        cumulative[order_id] += qty
        net[order_id] += qty - (fee if sign == 1 and fill["fee_asset"] == base else 0)
        balances[base] += sign * qty
        balances["USDT"] -= sign * quote
        balances[fill["fee_asset"]] -= fee
        fees[fill["fee_asset"]] += fee
        inventory[lot] += sign * qty - (fee if fill["fee_asset"] == base else 0)
        _require(inventory[lot] >= 0 and min(balances.values()) >= 0, "negative inventory or quote")
    _match(balances, grid["balances"])
    _match(fees, grid["fees_by_asset"])
    _require(latest.keys() == lots.keys(), "unattributed lot")
    check_pairs(bound, fills, lots, base)
    locked: defaultdict[str, Fraction] = defaultdict(Fraction)
    for oid, order in orders.items():
        if oid in pending:
            _check_pending_pair(grid, order, orders, fills, lots, inventory)
            continue
        state = order["state"]
        sell = order["side"] == "SELL"
        active = state in ("ACTIVE", "PARTIALLY_FILLED")
        requested = _amount(order["requested_base_quantity"])
        filled = cumulative[oid]
        _require(
            order["symbol"] == symbol
            and order["epoch_id"] in grid["epoch_ids"]
            and order["side"] in ("BUY", "SELL")
            and order["dispatch_state"] == "ACKNOWLEDGED"
            and (active or state == "FILLED" or (state == "CANCELLED" and not sell))
            and order["execution_state"] == ("VENUE_ACKNOWLEDGED" if active else state)
            and requested > 0
            and filled == _amount(order["cumulative_base_quantity"]) <= requested
            and net[oid] == _amount(order["cumulative_net_base_quantity"])
            and (state == "FILLED") == (filled == requested)
            and (not active or (state == "PARTIALLY_FILLED") == (filled > 0)),
            "unresolved or inconsistent order",
        )
        (reservation,) = order["reservations"]
        amount = _amount(reservation["quantity"])
        asset = base if sell else "USDT"
        _require(
            reservation["asset"] == asset
            and (amount > 0) == active
            and reservation["state"] == ("ACTIVE" if active else "RECONCILED_TERMINAL"),
            "invalid order reservation",
        )
        locked[asset] += amount
        if sell:
            lot = order["paired_obligation"]["lot_id"]
            _require(
                amount == requested - filled and lots[lot]["paired_order_state"] == state,
                "unbacked paired SELL",
            )
            inventory[lot] -= amount
        else:
            _require(order["paired_obligation"] is None, "BUY claims a SELL obligation")

    for key, lot in lots.items():
        _require(
            lot["latest_buy_fill_id"] == latest[key]
            and lot["asset"] == base
            and lot["stop_latched"] is False
            and lot["paired_order_id"] in orders
            and orders[lot["paired_order_id"]]["paired_obligation"]["lot_id"] == key
            and inventory[key] == _amount(lot["inventory"])
            and not _amount(lot["retained"]),
            "orphaned or inconsistent inventory",
        )
    breakdown = grid["balance_breakdown"]
    _require(breakdown.keys() <= balances.keys(), "unknown grid balance")
    for asset, total in balances.items():
        row = _amounts(breakdown.get(asset, {}))
        _require(
            row.get("owned", 0) == total
            and row.get("reserved", 0) == locked[asset]
            and row.get("inventory", 0) == (sum(inventory.values()) if asset == base else 0)
            and not row.get("retained", 0)
            and row.get("available", 0) + locked[asset] + row.get("inventory", 0) == total,
            "balance breakdown differs",
        )
    return orders


def _audit(report, *, cancellation_grid=None):
    _require(
        report["source_coverage_complete"] is True
        and report["report_readiness"]["consistent"] is True
        and report["report_readiness"]["status"] == "CONSISTENT"
        and report["fees"]["complete"] is True
        and report["account_stop_state"]["status"] == "RUNNING",
        "unreconciled or stopped account",
    )
    for key in (
        "unresolved_execution_ids",
        "conflict_execution_ids",
        "quarantined_command_ids",
        "reconciliation_hold_reasons",
        "unexplained_native_differences",
        "unsettled_native_deltas",
    ):
        _require(report[key] in ([], {}), f"unresolved {key}")
    grids = _index(report["grids"], "grid_id")
    symbols = _index(report["grids"], "symbol")
    _index(report["grids"], "allocation_id")
    all_orders = _index((o for g in grids.values() for o in g["orders"]), "managed_order_id")
    pending = {
        o["managed_order_id"]
        for g in grids.values()
        if g["grid_id"] == cancellation_grid
        for o in g["orders"]
        if o["execution_state"] == "INTERNAL_OBLIGATION"
    }
    for key in ("command_id", "client_order_id"):
        _index(
            (
                o
                for oid, o in all_orders.items()
                if oid not in pending and o["state"] != "SUPPRESSED"
            ),
            key,
        )
    refs = _index(report["posting_references"], "batch_id")
    allocations = {g["allocation_id"] for g in grids.values()}
    _require(
        all(r["allocation_id"] in allocations for r in refs.values()), "unknown posting allocation"
    )
    events = _index(report["executions"], "execution_identity")
    _index(report["executions"], "posting_batch_id")
    _require(all(e["symbol"] in symbols for e in events.values()), "unknown execution symbol")
    expected = defaultdict(Fraction, _amounts(report["expected_unallocated_balances"]))
    fees: defaultdict[str, Fraction] = defaultdict(Fraction)
    orders = {}
    for key, grid in grids.items():
        _require(grid["stop_state"]["status"] == "RUNNING", "stopped grid")
        subset = {k: e for k, e in events.items() if e["symbol"] == grid["symbol"]}
        _index(subset.values(), "trade_id")
        orders[key] = _audit_grid(grid, subset, refs, pending)
        for asset, amount in _amounts(grid["balances"]).items():
            expected[asset] += amount
        for asset, amount in _amounts(grid["fees_by_asset"]).items():
            fees[asset] += amount
    _match(expected, report["observed_account_balances"])
    _match(expected, report["canonical_account_balances"])
    _match(fees, report["fees"]["by_asset"])
    return grids, orders, refs


def _verified_checkpoint(report):
    body = {k: v for k, v in report.items() if k != "source_checkpoint_id"}
    _require(
        content_identity("testnet-offline-source-checkpoint/v1", body)
        == report["source_checkpoint_id"],
        "changed rotation checkpoint",
    )


def _peer_epochs(db, before, after, old, new):
    """Each added epoch needs a matching ACTIVE assessment and session rotation."""
    known = set()
    start = datetime.fromisoformat(before["cutoff"])
    finish = datetime.fromisoformat(after["cutoff"])
    latest = None
    last_at = None
    for source, target, rotated, checkpoint, saved, plan, evidence in db.execute(
        """SELECT r.source_epoch,r.successor_epoch,r.rotated_at,r.checkpoint,
                  a.report,h.plan,h.evidence
           FROM testnet_campaign_epoch_rotations r
           JOIN testnet_epoch_handoffs h ON h.run_id=? AND h.source=r.source_epoch
               AND h.successor=r.successor_epoch AND h.phase='ACTIVE'
           JOIN testnet_epoch_assessments a ON a.run_id=h.run_id AND a.source=h.source
               AND a.checkpoint=r.checkpoint AND a.decision=h.plan
           WHERE r.grid_id=? ORDER BY r.rowid""",
        (old["run_id"], old["grid_id"]),
    ):
        at = datetime.fromisoformat(rotated)
        if latest is None:
            known.add(source)
        prior = json.loads(saved)
        decision = json.loads(plan)
        _verified_checkpoint(prior)
        _same(before, prior, ("campaign_id", "generation_id", "manifest_id", "account_scope_id"))
        peer = _index(prior["grids"], "grid_id")[old["grid_id"]]
        _require(
            datetime.fromisoformat(prior["cutoff"]) <= at <= finish
            and (last_at is None or last_at < datetime.fromisoformat(prior["cutoff"]))
            and (target in old["epoch_ids"]) == (at <= start)
            and checkpoint == prior["source_checkpoint_id"]
            and decision["checkpoint"] == evidence
            and decision["activation_safety"]
            and decision["evaluation"]["active_epoch_id"] == source
            and decision["evaluation"]["proposed_epoch_id"] == target
            and peer["run_id"] == old["run_id"]
            and peer["allocation_id"] == old["allocation_id"]
            and set(peer["epoch_ids"]) == known
            and source in known
            and target not in known
            and (latest is None or latest == source)
            and all(
                o["side"] != "BUY" or o["state"] in ("CANCELLED", "FILLED", "SUPPRESSED")
                for o in peer["orders"]
            ),
            "peer rotation not backed by a completed activation",
        )
        known.add(target)
        latest = target
        last_at = at
    if latest is None:
        _require(len(old["epoch_ids"]) == 1, "prior peer rotation missing")
        known.update(old["epoch_ids"])
    _require(known == set(new["epoch_ids"]), "unproven peer epoch")


def _terminal_facts(row, report, events):
    """Prove the displayed age at its own cutoff and compare the underlying BUY time."""
    pair = row["paired_obligation"]
    if pair is None or pair["origin_fill_id"] is None:
        return row
    origin = events[pair["origin_fill_id"]]
    age = datetime.fromisoformat(report["cutoff"]) - datetime.fromisoformat(origin["exchange_time"])
    _require(
        origin["side"] == "BUY"
        and age.total_seconds() >= 0
        and type(pair["age_seconds"]) in (int, float)
        and pair["age_seconds"] == age.total_seconds(),
        "invalid peer pair age",
    )
    immutable = {k: v for k, v in pair.items() if k != "age_seconds"}
    return {**row, "paired_obligation": immutable}, origin["exchange_time"]


def _peer_progress(db, before, after, old, new, refs, orders):
    """Reconstruct peer activity between rotations from the locked campaign journal."""
    _verified_checkpoint(before)
    _verified_checkpoint(after)
    _peer_epochs(db, before, after, old, new)
    for section, key in (("fills", "fill_id"), ("completed_cycles", "cycle_id")):
        rows = _index(new[section], key)
        _require(all(rows[r[key]] == r for r in old[section]), "prior peer history changed")
    allocation = new["allocation_id"]
    state = AllocationProjection.initial(new["run_id"], allocation)
    for raw, identity, digest in db.execute(
        """SELECT batch_json,batch_id,projection_fingerprint
           FROM testnet_admission_posting_batches WHERE allocation_id=?
           AND processing_position<=? ORDER BY processing_position""",
        (allocation, new["processing_position"]),
    ):
        batch = _decode_batch(json.loads(raw))
        state = apply_posting_batch(state, batch)
        ref = refs[identity]
        _require(
            state.last_invariants.passed
            and state.fingerprint == digest == ref["projection_fingerprint"]
            and batch.batch_id == identity
            and batch.source_event_id == ref["source_event_id"]
            and batch.allocation_id == ref["allocation_id"] == allocation
            and batch.processing_position == ref["processing_position"],
            "peer posting replay differs",
        )
        if state.processing_position == old["processing_position"]:
            _require(
                state.fingerprint == old["projection_fingerprint"], "prior peer projection changed"
            )
    _require(
        state.processing_position
        == new["processing_position"]
        == after["source_positions"][allocation]
        and state.fingerprint == new["projection_fingerprint"],
        "unverified peer projection",
    )
    owners = dict(
        (oid, (command, client, venue, epoch))
        for oid, command, client, venue, epoch in db.execute(
            """SELECT o.managed_order_id,o.command_id,o.client_order_id,o.venue_order_id,o.epoch_id
           FROM testnet_admission_order_owners o JOIN testnet_campaign_dispatch_facts d
           ON d.command_id=o.command_id AND d.campaign_id=o.campaign_id AND d.grid_id=o.grid_id
           AND d.venue_order_id=o.venue_order_id AND d.symbol=o.symbol AND d.state='ACKNOWLEDGED'
           WHERE o.allocation_id=? AND o.run_id=? AND o.campaign_id=? AND o.grid_id=?
           AND o.generation_id=? AND o.account_scope_id=? AND o.symbol=?""",
            (
                allocation,
                new["run_id"],
                after["campaign_id"],
                new["grid_id"],
                after["generation_id"],
                after["account_scope_id"],
                new["symbol"],
            ),
        )
    )
    rows = _index(new["orders"], "managed_order_id")
    _require({o.order_id for o in state.managed_orders} == rows.keys(), "peer orders differ")
    for managed in state.managed_orders:
        order = rows[managed.order_id]
        _require(
            order["side"] == managed.side
            and order["state"] == managed.state.value
            and order["epoch_id"] == managed.grid_plan_epoch_id
            and order["rung_id"] == managed.rung_id
            and _amount(order["requested_base_quantity"]) == managed.requested_base_quantity
            and _amount(order["cumulative_base_quantity"]) == managed.cumulative_base_quantity,
            "peer order differs from replay",
        )
    for oid, row in orders.items():
        _require(
            owners[oid]
            == (row["command_id"], row["client_order_id"], row["venue_order_id"], row["epoch_id"]),
            "peer dispatch ownership differs",
        )
    earlier = _index(before["executions"], "execution_identity")
    later = _index(after["executions"], "execution_identity")
    for prior in old["orders"]:
        oid = prior["managed_order_id"]
        if prior["state"] in ("SUPPRESSED", "FILLED", "CANCELLED"):
            _require(
                _terminal_facts(prior, before, earlier) == _terminal_facts(rows[oid], after, later),
                "peer terminal order changed",
            )
        else:
            _same(
                prior,
                orders[oid],
                (
                    "command_id",
                    "client_order_id",
                    "venue_order_id",
                    "side",
                    "epoch_id",
                    "rung_id",
                    "requested_base_quantity",
                    "fixed_quote_principal",
                ),
            )


def validate_transition(
    before, after, *, grid_id=None, successor_epoch_id=None, rotation_db=None, progress_db=None
):
    """Raise ValueError unless the old BUYs are terminal and SELL backing is continuous.

    Activation freezes peers. A fresh assessment or retirement can prove
    intervening activity from the locked journal without granting authority.
    """
    try:
        _same(
            before,
            after,
            (
                "account_id",
                "account_scope_id",
                "generation_id",
                "campaign_id",
                "campaign_digest",
                "manifest_id",
                "source_revision",
                "expected_unallocated_balances",
            ),
        )
        previous, old_orders, old_refs = _audit(before)
        current, orders, refs = _audit(after)
        if grid_id is None:
            (grid_id,) = previous
        _require(previous.keys() == current.keys() and grid_id in previous, "grid scope differs")
        _require(all(refs[k] == row for k, row in old_refs.items()), "posting history changed")
        executions = _index(after["executions"], "execution_identity")
        for event in before["executions"]:
            _same(
                event,
                executions[event["execution_identity"]],
                (
                    "trade_id",
                    "symbol",
                    "side",
                    "posting_batch_id",
                    "base_quantity",
                    "quote_quantity",
                    "fee_asset",
                    "fee_quantity",
                ),
            )
        for key in previous:
            _same(
                previous[key],
                current[key],
                ("symbol", "run_id", "allocation_id", "effective_profile_id", "profile"),
            )
            if key != grid_id:
                if (
                    progress_db is not None
                    and previous[key]["processing_position"] != current[key]["processing_position"]
                ):
                    # Source BUYs must still be terminal. Admission requires a
                    # separate activation against the new, unchanged snapshot.
                    _require(
                        successor_epoch_id is None and rotation_db is None,
                        "peer progress cannot activate an epoch",
                    )
                    _peer_progress(
                        progress_db, before, after, previous[key], current[key], refs, orders[key]
                    )
                    continue
                if successor_epoch_id is not None and rotation_db is not None:
                    _require(
                        rotation_db.execute(
                            """SELECT 1 FROM testnet_campaign_epoch_rotations
                               WHERE grid_id=? AND successor_epoch=? AND checkpoint=?""",
                            (grid_id, successor_epoch_id, before["source_checkpoint_id"]),
                        ).fetchone(),
                        "missing committed source rotation",
                    )
                    _peer_progress(
                        rotation_db, before, after, previous[key], current[key], refs, orders[key]
                    )
                    continue
                _same(
                    previous[key],
                    current[key],
                    (
                        "processing_position",
                        "projection_fingerprint",
                        "epoch_ids",
                        "balances",
                        "fills",
                        "inventory_lots",
                    ),
                )
                _require(old_orders[key].keys() == orders[key].keys(), "other grid orders changed")
                for oid, row in old_orders[key].items():
                    _same(
                        row,
                        orders[key][oid],
                        (
                            "command_id",
                            "client_order_id",
                            "venue_order_id",
                            "state",
                            "reservations",
                            "side",
                            "epoch_id",
                            "requested_base_quantity",
                        ),
                    )
        old, new = previous[grid_id], current[grid_id]
        retired = {o["managed_order_id"]: o for o in new["orders"] if o["state"] == "SUPPRESSED"}
        _require(
            all(
                retired.get(o["managed_order_id"]) == o
                for o in old["orders"]
                if o["state"] == "SUPPRESSED"
            ),
            "prior retirement changed",
        )
        epochs = set(old["epoch_ids"])
        if successor_epoch_id is not None:
            _require(successor_epoch_id and successor_epoch_id not in epochs, "repeated successor")
            _require(
                all(
                    o["side"] != "BUY" or o["state"] in ("FILLED", "CANCELLED")
                    for o in old_orders[grid_id].values()
                ),
                "BUY cancellation checkpoint required",
            )
            epochs.add(successor_epoch_id)
        _require(epochs == set(new["epoch_ids"]), "unexpected epochs")
        for section, identity in (("fills", "fill_id"), ("completed_cycles", "cycle_id")):
            rows = _index(new[section], identity)
            _require(
                all(rows[r[identity]] == r for r in old[section]), "prior economic evidence changed"
            )
        for oid, prior in old_orders[grid_id].items():
            order = orders[grid_id][oid]
            _same(
                prior,
                order,
                (
                    "command_id",
                    "client_order_id",
                    "venue_order_id",
                    "side",
                    "epoch_id",
                    "requested_base_quantity",
                    "fixed_quote_principal",
                    "rung_id",
                ),
            )
            if prior["state"] in ("FILLED", "CANCELLED"):
                _same(
                    prior,
                    order,
                    ("state", "cumulative_base_quantity", "cumulative_net_base_quantity"),
                )
            if prior["side"] == "SELL":
                _same(
                    prior["paired_obligation"],
                    order["paired_obligation"],
                    (
                        "id",
                        "lot_id",
                        "origin_fill_id",
                        "origin_order_id",
                        "intended_price",
                        "paired_base",
                    ),
                )
        for oid, order in orders[grid_id].items():
            if order["side"] == "BUY":
                if oid in old_orders[grid_id]:
                    _require(
                        order["state"] in ("FILLED", "CANCELLED"), "obsolete BUY remains active"
                    )
                else:
                    _require(
                        successor_epoch_id and order["epoch_id"] == successor_epoch_id,
                        "unapproved BUY",
                    )
    except (KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("missing or malformed transition evidence") from exc
