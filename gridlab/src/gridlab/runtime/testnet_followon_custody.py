"""Read-only replay of a stopped five-grid campaign before a successor."""

from contextlib import closing
from fractions import Fraction
import hashlib
import json
import sqlite3

from gridlab.accounting.allocation import AllocationProjection, apply_posting_batch
from gridlab.persistence.allocation_journal import _decode_batch, _decode_projection
from gridlab.runtime.testnet_campaign_control import CampaignBlocked


def _require(condition, reason):
    if not condition:
        raise CampaignBlocked("five-grid custody: " + reason)


def _amount(value):
    return Fraction(str(value))


def _proven_rejected_sell(db, grid_id, order):
    """An unbound local SELL can be protected only with a definitive rejection."""
    if order.side != "SELL" or order.cumulative_base_quantity or order.cumulative_net_base_quantity:
        return False
    rows = db.execute(
        "SELECT f.state, f.venue_order_id, f.reason, f.completed_at, o.venue_order_id "
        "FROM testnet_admission_order_owners o JOIN testnet_campaign_dispatch_facts f "
        "ON f.command_id=o.command_id AND f.campaign_id=o.campaign_id "
        "WHERE o.grid_id=? AND o.managed_order_id=?",
        (grid_id, order.order_id),
    ).fetchall()
    return (
        len(rows) == 1
        and rows[0][0] == "REJECTED"
        and rows[0][1] is None
        and rows[0][2] in {"order_would_take_or_rejected", "venue_rejected"}
        and bool(rows[0][3])
        and rows[0][4] is None
    )


def retain_stopped_campaign(source, ledger, custody):
    """Verify all postings, native balances and paired lots. Grants no orders."""
    database = (source / "campaign.sqlite3").resolve()
    _require(
        not any(
            p.stat().st_size
            for p in source.glob("campaign.sqlite3-*")
            if p.name.endswith(("-wal", "-journal"))
        ),
        "database is not closed",
    )
    expected = {k: _amount(v) for k, v in custody["balances"].items()}
    seen = set()
    cursors = dict(custody["cursors"])
    for execution in ledger["executions"]:
        symbol = execution["symbol"]
        identity = symbol, execution["trade_id"]
        _require(
            identity not in seen
            and execution["status"] == "APPLIED"
            and execution["side"] in ("BUY", "SELL"),
            "invalid execution",
        )
        seen.add(identity)
        base, quote, fee = (
            _amount(execution[k]) for k in ("base_quantity", "quote_quantity", "fee_quantity")
        )
        _require(base > 0 and quote > 0 and fee >= 0, "invalid execution amounts")
        sign = 1 if execution["side"] == "BUY" else -1
        asset, fee_asset = symbol[:-4], execution["fee_asset"]
        expected[asset] = expected.get(asset, Fraction()) + sign * base
        expected["USDT"] = expected.get("USDT", Fraction()) - sign * quote
        expected[fee_asset] = expected.get(fee_asset, Fraction()) - fee
        cursors[symbol] = max(cursors.get(symbol) or 0, int(execution["trade_id"]))
    actual = {k: _amount(v) for k, v in ledger["observed_account_balances"].items()}
    _require(
        all(expected.get(k, 0) == actual.get(k, 0) for k in expected.keys() | actual.keys()),
        "account movements differ",
    )
    refs = ledger["posting_references"]
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        refused = [
            json.loads(row[0])["reason"]
            for row in db.execute("SELECT receipt_json FROM testnet_admission_decisions")
            if not json.loads(row[0])["admitted"]
        ]
        _require(
            all(r == "campaign_grid_open_order_limit_exceeded" for r in refused),
            "unexpected admission failure",
        )
        batches = {
            row[1]: row
            for row in db.execute(
                "SELECT batch_json,batch_id,projection_fingerprint FROM testnet_admission_posting_batches"
            )
        }
        _require(len(batches) == len(refs), "posting count differs")
        protected = []
        for grid in ledger["grids"]:
            state = AllocationProjection.initial(grid["run_id"], grid["allocation_id"])
            for ref in (r for r in refs if r["allocation_id"] == grid["allocation_id"]):
                raw, _, fingerprint = batches[ref["batch_id"]]
                batch = _decode_batch(json.loads(raw))
                state = apply_posting_batch(state, batch)
                _require(
                    batch.batch_id == ref["batch_id"]
                    and batch.processing_position == ref["processing_position"]
                    and batch.source_event_id == ref["source_event_id"]
                    and state.fingerprint == fingerprint == ref["projection_fingerprint"]
                    and state.last_invariants.passed,
                    "posting replay differs",
                )
            saved, fingerprint = db.execute(
                "SELECT projection_json,fingerprint FROM testnet_admission_allocations WHERE grid_id=?",
                (grid["grid_id"],),
            ).fetchone()
            _require(
                state == _decode_projection(json.loads(saved))
                and state.fingerprint == fingerprint == grid["projection_fingerprint"]
                and all(not r.quantity for r in state.reservations),
                "projection differs",
            )
            for order in state.managed_orders:
                _require(
                    order.state.value in {"CANCELLED", "FILLED"}
                    or (
                        order.state.value == "ACTIVE"
                        and _proven_rejected_sell(db, grid["grid_id"], order)
                    ),
                    "unproven terminal order",
                )
            lots = []
            total = Fraction()
            for lot in state.lots:
                qty = Fraction(lot.inventory_quantity) + Fraction(lot.retained_quantity)
                if not qty:
                    continue
                pairs = [p for p in state.pair_obligations if p.lot_id == lot.lot_id]
                _require(len(pairs) == 1, "lot lacks unique paired obligation")
                pair = pairs[0]
                order = state.managed_order(pair.paired_order_id)
                terminal_or_rejected = order.state.value == "CANCELLED" or (
                    order.state.value == "ACTIVE"
                    and _proven_rejected_sell(db, grid["grid_id"], order)
                )
                _require(
                    terminal_or_rejected
                    and qty
                    == Fraction(pair.cumulative_net_base_quantity)
                    - Fraction(pair.cumulative_sold_base_quantity),
                    "paired lot differs",
                )
                total += qty
                lots.append(
                    dict(
                        lot_id=lot.lot_id,
                        obligation_id=pair.obligation_id,
                        asset=lot.native_asset,
                        quantity=str(qty),
                        paired_order_id=pair.paired_order_id,
                        order_authority=False,
                    )
                )
            asset = grid["symbol"][:-4]
            _require(
                total == _amount(grid["balances"].get(asset, "0")), "unattributed grid inventory"
            )
            protected.append(
                dict(
                    grid_id=grid["grid_id"],
                    allocation_id=grid["allocation_id"],
                    projection_fingerprint=fingerprint,
                    lots=lots,
                )
            )
    digest = hashlib.sha256((source / "financial-terminal.json").read_bytes()).hexdigest()
    return dict(
        custody,
        balances=ledger["observed_account_balances"],
        cursors=cursors,
        protected_campaigns=[
            *custody.get("protected_campaigns", []),
            dict(campaign_id=ledger["campaign_id"], terminal_sha256=digest, grids=protected),
        ],
        order_authority=False,
    )
