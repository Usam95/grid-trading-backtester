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


def _proven_undispatched(db, grid, order, side):
    """Prove that a canonical BTC obligation never obtained dispatch authority."""
    if (
        grid["symbol"] != "BTCUSDT"
        or order.state.value != "ACTIVE"
        or order.side != side
        or order.cumulative_base_quantity
        or order.cumulative_net_base_quantity
    ):
        return False
    matches = [row for row in grid["orders"] if row["managed_order_id"] == order.order_id]
    if len(matches) != 1:
        return False
    row = matches[0]
    if (
        row.get("execution_state") != "INTERNAL_OBLIGATION"
        or row.get("reservations") != []
        or any(
            key not in row or row[key] is not None
            for key in ("command_id", "client_order_id", "venue_order_id", "dispatch_state")
        )
    ):
        return False
    if db.execute(
        "SELECT 1 FROM testnet_admission_order_owners WHERE managed_order_id=?",
        (order.order_id,),
    ).fetchone():
        return False
    if db.execute(
        "SELECT 1 FROM testnet_admission_outbox "
        "WHERE json_extract(command_json, '$.managed_order_id')=?",
        (order.order_id,),
    ).fetchone():
        return False
    # A missing owner row cannot hide an attempted or ambiguous placement.
    if db.execute(
        "SELECT 1 FROM testnet_campaign_dispatch_facts f "
        "LEFT JOIN testnet_admission_order_owners o ON o.command_id=f.command_id "
        "LEFT JOIN testnet_admission_outbox b ON b.command_id=f.command_id "
        "WHERE f.state NOT IN ('ACKNOWLEDGED','REJECTED') "
        "OR o.command_id IS NULL OR b.command_id IS NULL "
        "OR o.campaign_id!=f.campaign_id OR o.generation_id!=f.account_generation_id "
        "OR o.grid_id!=f.grid_id OR o.symbol!=f.symbol "
        "OR json_extract(b.command_json, '$.managed_order_id') IS NOT o.managed_order_id"
    ).fetchone():
        return False
    return not (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='testnet_exit_transmissions'"
        ).fetchone()
        and db.execute("SELECT 1 FROM testnet_exit_transmissions LIMIT 1").fetchone()
    )


def _proven_undispatched_sell(db, grid, order):
    return _proven_undispatched(db, grid, order, "SELL")


def _opening_cursors(source, ledger, custody):
    cursors = dict(custody["cursors"])
    opening = json.loads((source / "opening.json").read_text(encoding="utf-8"))
    _require(opening.get("campaign_id") == ledger["campaign_id"], "opening campaign differs")
    for symbol, cursor in opening["opening_trade_cursors"].items():
        _require(symbol not in cursors or cursors[symbol] == cursor, "opening cursor differs")
        cursors[symbol] = cursor
    return cursors


def retain_stopped_campaign(
    source, ledger, custody, *, allow_internal_btc_sell=False, allow_internal_btc_buy=False
):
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
    cursors = _opening_cursors(source, ledger, custody)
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
    if allow_internal_btc_sell or allow_internal_btc_buy:
        _require(
            not any(
                ledger[key]
                for key in (
                    "conflict_execution_ids",
                    "quarantined_command_ids",
                    "unresolved_execution_ids",
                )
            ),
            "terminal executions or commands are unresolved",
        )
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
        internal_sells = set()
        internal_buys = set()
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
                internal = allow_internal_btc_sell and _proven_undispatched_sell(db, grid, order)
                internal_buy = allow_internal_btc_buy and _proven_undispatched(
                    db, grid, order, "BUY"
                )
                if internal_buy:
                    internal_buys.add(order.order_id)
                if internal:
                    internal_sells.add(order.order_id)
                _require(
                    internal
                    or internal_buy
                    or order.state.value in {"CANCELLED", "FILLED"}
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
                terminal_or_rejected = (
                    order.order_id in internal_sells
                    or order.state.value == "CANCELLED"
                    or (
                        order.state.value == "ACTIVE"
                        and _proven_rejected_sell(db, grid["grid_id"], order)
                    )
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
                        **(
                            {"paired_sell_dispatch": "PROVEN_NOT_DISPATCHED"}
                            if order.order_id in internal_sells
                            else {}
                        ),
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
        if allow_internal_btc_buy:
            _require(len(internal_buys) == 1, "expected exactly one undispatched internal BTC BUY")
        if allow_internal_btc_sell:
            _require(
                len(internal_sells) == 1
                and sum(
                    lot.get("paired_sell_dispatch") == "PROVEN_NOT_DISPATCHED"
                    for grid in protected
                    for lot in grid["lots"]
                )
                == 1,
                "expected exactly one protected internal BTC paired SELL",
            )
    digest = hashlib.sha256((source / "financial-terminal.json").read_bytes()).hexdigest()
    return dict(
        custody,
        balances=ledger["observed_account_balances"],
        cursors=cursors,
        protected_campaigns=[
            *custody.get("protected_campaigns", []),
            dict(
                campaign_id=ledger["campaign_id"],
                terminal_sha256=digest,
                grids=protected,
                **({"undispatched_internal_buys": sorted(internal_buys)} if internal_buys else {}),
            ),
        ],
        order_authority=False,
    )
