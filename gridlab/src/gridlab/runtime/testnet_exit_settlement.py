"""Reconcile a restored Testnet SELL from a complete, authenticated REST overlap.

The account coordinator owns the exclusive lock, verifies dispatch provenance
and fetches fresh receipts. This module makes no transport or authority change.
"""

from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderState,
    apply_posting_batch,
    cumulative_grid_fill_batch,
    reservation_release_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.persistence.allocation_journal import _decode_batch, _encode_batch
from gridlab.runtime.isolated import _encode_intent
from gridlab.runtime.testnet import decode_testnet_my_trade
from gridlab.runtime.testnet_campaign_control import _account_owner
from gridlab.runtime.testnet_exit_restore import RestoredExit
from gridlab.runtime.testnet_exit_lineage import source_identity, journal_path
from gridlab.runtime.testnet_stopped_exit import _projection, stopped_exit

_OPEN = {"NEW", "PARTIALLY_FILLED"}
_CANCEL = {"CANCELED", "EXPIRED", "EXPIRED_IN_MATCH"}


@dataclass(frozen=True, slots=True)
class ExitSettlement:
    projection: AllocationProjection
    status: str
    venue_order_id: str
    terminal: bool
    remaining: Decimal

    @property
    def order_authority(self) -> bool:
        return False


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _starting_projection(db, source, lot, ledger, restored):
    identity = source_identity(lot, restored.prior)
    uri = (source / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as prior:
        original = _projection(prior, ledger, ledger["grids"][0])
    ((generation, recorded, raw, fingerprint),) = db.execute(
        """SELECT generation,recorded,batch,projection FROM testnet_restored_exits
           WHERE obligation=? AND lot=? AND source=?""",
        (lot.pair.obligation_id, lot.pair.lot_id, identity),
    )
    command = json.dumps(_encode_intent(restored.command), sort_keys=True)
    preview = json.dumps(restored.preview.to_payload(), sort_keys=True)
    ((evidence, reviewed, digest),) = db.execute(
        """SELECT evidence,reviewed,digest FROM testnet_restoration_reviews
           WHERE obligation=? AND command=? AND preview=?""",
        (restored.obligation, command, preview),
    )
    batch = _decode_batch(json.loads(raw))
    prior = restored.prior.replay(original, lot) if restored.prior else original
    state = apply_posting_batch(prior, batch)
    _require(
        original.fingerprint == lot.projection_fingerprint
        and digest
        == content_identity("restored-review/v1", (identity, evidence, reviewed, command, preview))
        and generation == restored.preview.generation_id
        and batch.event_time.value.isoformat() == recorded
        and batch.source_event_id == identity
        and restored.command.causation_id == "restored-exit/" + identity
        and state.fingerprint == fingerprint == restored.fingerprint
        and state.processing_position == restored.position
        and restored.lot == lot.pair.lot_id
        and restored.obligation == lot.pair.obligation_id
        and restored.order_id == restored.command.managed_order_id
        and restored.quantity == lot.quantity
        and restored.price == lot.target
        and state.last_invariants.passed,
        "restored reservation or review mismatch",
    )
    return state


def _amount(value):
    _require(isinstance(value, str), "native amount requires exact text")
    amount = Decimal(value)
    _require(amount.is_finite() and amount >= 0, "invalid native amount")
    return Fraction(amount)


def _check_order(restored, lot, order, open_orders):
    (terms,) = restored.preview.order_intents
    status = order["status"]
    oid = str(order["orderId"])

    def same(row):
        return (
            row["side"] == "SELL"
            and row["type"] == "LIMIT_MAKER"
            and row["symbol"] == lot.symbol
            and row["status"] == status
            and str(row["orderId"]) == oid
            and row["clientOrderId"] == terms.client_order_id
            and _amount(row["price"]) == lot.target
            and _amount(row["origQty"]) == lot.quantity
            and _amount(row["executedQty"]) == _amount(order["executedQty"])
            and _amount(row["cummulativeQuoteQty"]) == _amount(order["cummulativeQuoteQty"])
        )

    _require(
        same(order)
        and oid.isascii()
        and oid.isdigit()
        and int(oid) > 0
        and oid not in {lot.sell_venue_order_id, lot.buy_venue_order_id}
        and (not restored.prior or oid != restored.prior.native)
        and (
            (status in _OPEN and len(open_orders) == 1 and same(open_orders[0]))
            or (status in _CANCEL | {"FILLED"} and open_orders == [])
        ),
        "foreign or unresolved restored order",
    )
    return status, oid


def _settle_trades(lot, restored, state, ledger, order, trades, at):
    seen = {int(e["trade_id"]) for e in ledger["executions"] if e["symbol"] == lot.symbol}
    sold = Fraction()
    proceeds = Fraction()
    batches = []
    executions = []
    (reservation,) = [r for r in state.reservations if r.order_id == restored.order_id]
    previous_time = restored.preview.previewed_at.value
    for row in sorted(trades, key=lambda item: item["id"]):
        trade = decode_testnet_my_trade(
            row,
            account_scope_id=lot.account_scope_id,
            generation_id=restored.preview.generation_id,
            received_at=at,
            source_payload_sha256=content_identity("restored-testnet-trade/v1", row),
        )
        fee_asset = trade.commission_asset or lot.pair.quote_asset
        qty = trade.last_base_quantity
        quote = trade.last_quote_quantity
        sold += Fraction(qty.decimal)
        proceeds += Fraction(quote.decimal)
        _require(
            trade.trade_id not in seen
            and trade.side == "SELL"
            and row["isMaker"] is True
            and trade.symbol == lot.symbol
            and trade.venue_order_id == str(order["orderId"])
            and trade.client_order_id in (None, order["clientOrderId"])
            and previous_time <= trade.exchange_transaction_time.value <= at.value
            and trade.last_price.decimal >= lot.target
            and Fraction(quote.decimal)
            == Fraction(qty.decimal) * Fraction(trade.last_price.decimal)
            and sold <= lot.quantity
            and not (fee_asset == lot.pair.base_asset and trade.commission_quantity.decimal),
            "unverified or duplicate restored execution",
        )
        previous_time = trade.exchange_transaction_time.value
        seen.add(trade.trade_id)
        terminal = sold == lot.quantity
        batch = cumulative_grid_fill_batch(
            run_id=lot.run_id,
            allocation_id=lot.allocation_id,
            grid_plan_epoch_id=lot.pair.origin_epoch_id,
            source_event_id=trade.execution_identity,
            event_time=trade.exchange_transaction_time,
            processing_position=state.processing_position + 1,
            side="SELL",
            base_asset=lot.pair.base_asset,
            quote_asset=lot.pair.quote_asset,
            base_quantity=qty,
            quote_quantity=quote,
            fee_asset=fee_asset,
            fee_quantity=trade.commission_quantity,
            order_id=restored.order_id,
            fill_id=trade.execution_identity,
            lot_id=lot.pair.lot_id,
            origin_epoch_id=lot.pair.origin_epoch_id,
            order_state=ManagedOrderState.FILLED
            if terminal
            else ManagedOrderState.PARTIALLY_FILLED,
            paired_obligation_id=restored.obligation,
            reservation_obligation_id=reservation.obligation_id,
            reservation_quantity=qty,
            reservation_terminal=terminal,
            bootstrap_requirement_release_quantity=qty,
        )
        if terminal:
            batch = replace(batch, retiring_epoch_checkpoint=restored.fingerprint)
        state = apply_posting_batch(state, batch)
        batches.append(_encode_batch(batch))
        executions.append((lot.symbol, trade.trade_id))
    status = order["status"]
    _require(
        sold == _amount(order["executedQty"])
        and proceeds == _amount(order["cummulativeQuoteQty"])
        and (status == "FILLED") == (sold == lot.quantity)
        and (status not in _OPEN or (status == "NEW") == (sold == 0)),
        "restored execution totals do not reconcile",
    )
    return state, batches, executions


def _check_account(account, ledger, lot, state, locked):
    _require(
        _account_owner(SimpleNamespace(body=account)) == lot.account_owner,
        "foreign settlement account",
    )
    outside = ledger["expected_unallocated_balances"]
    rows = {b["asset"]: b for b in account["balances"]}
    _require(
        len(rows) == len(account["balances"])
        and rows.keys() == ledger["observed_account_balances"].keys(),
        "missing or duplicated account balance",
    )
    for asset, row in rows.items():
        held = _amount(row["locked"])
        _require(
            held == (locked if asset == lot.pair.base_asset else 0)
            and _amount(row["free"]) + held
            == Fraction(outside.get(asset, 0)) + Fraction(state.balance(asset)),
            "restored account balance mismatch",
        )


def _record(db, source, lot, ledger, restored, order, trades, account, open_orders, at):
    status, oid = _check_order(restored, lot, order, open_orders)
    state = _starting_projection(db, source, lot, ledger, restored)
    _require(at.value >= restored.preview.previewed_at.value, "settlement clock regressed")
    state, batches, executions = _settle_trades(lot, restored, state, ledger, order, trades, at)
    db.execute("""CREATE TABLE IF NOT EXISTS testnet_exit_settlements(
        obligation TEXT PRIMARY KEY, command TEXT NOT NULL UNIQUE, symbol TEXT NOT NULL,
        venue TEXT NOT NULL, status TEXT NOT NULL, observed TEXT NOT NULL,
        batches TEXT NOT NULL, fingerprint TEXT NOT NULL, digest TEXT NOT NULL,
        UNIQUE(symbol,venue))""")
    db.execute("""CREATE TABLE IF NOT EXISTS testnet_exit_trade_owners(
        symbol TEXT NOT NULL, trade INTEGER NOT NULL, obligation TEXT NOT NULL,
        PRIMARY KEY(symbol,trade))""")
    prior = db.execute(
        "SELECT * FROM testnet_exit_settlements WHERE obligation=?", (restored.obligation,)
    ).fetchone()
    observed = at.value
    if prior:
        _require(
            prior[-1] == content_identity("testnet-exit-settlement/v1", prior[:-1])
            and prior[1:4] == (restored.command.command_id, lot.symbol, oid)
            and datetime.fromisoformat(prior[5]) <= observed,
            "changed or regressed settlement identity",
        )
        if prior[4] not in _OPEN:
            _require(status == prior[4], "restored exit already terminal")
            observed = datetime.fromisoformat(prior[5])
    if status in _CANCEL:
        release = reservation_release_batch(
            allocation=state,
            order_id=restored.order_id,
            source_event_id=content_identity(
                "testnet-exit-cancel/v1", (restored.order_id, oid, status)
            ),
            event_time=DomainTime(observed),
        )
        state = apply_posting_batch(state, release)
        batches.append(_encode_batch(release))
    prior_fills = 0
    if prior:
        history = json.loads(prior[6])
        prior_fills = len(history) - int(prior[4] in _CANCEL)
        _require(
            history == batches[: len(history)]
            and (prior[4] in _OPEN or state.fingerprint == prior[7]),
            "previous settlement no longer reproducible",
        )
    remaining = lot.quantity - state.managed_order(restored.order_id).cumulative_base_quantity
    _require(state.last_invariants.passed, "restored settlement invariant failed")
    _check_account(account, ledger, lot, state, remaining if status in _OPEN else Decimal(0))
    owned = db.execute(
        "SELECT symbol,trade FROM testnet_exit_trade_owners WHERE obligation=? ORDER BY trade",
        (restored.obligation,),
    ).fetchall()
    _require(
        len(owned) == prior_fills and owned == executions[:prior_fills],
        "trade ownership mismatch",
    )
    for symbol, tid in executions[len(owned) :]:
        db.execute(
            "INSERT INTO testnet_exit_trade_owners VALUES(?,?,?)",
            (symbol, tid, restored.obligation),
        )
    values = (
        restored.obligation,
        restored.command.command_id,
        lot.symbol,
        oid,
        status,
        observed.isoformat(),
        json.dumps(batches, sort_keys=True),
        state.fingerprint,
    )
    db.execute(
        """INSERT INTO testnet_exit_settlements VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(obligation) DO UPDATE SET status=excluded.status,observed=excluded.observed,
        batches=excluded.batches,fingerprint=excluded.fingerprint,digest=excluded.digest""",
        (*values, content_identity("testnet-exit-settlement/v1", values)),
    )
    return ExitSettlement(state, status, oid, status not in _OPEN, remaining)


def settle_exit(
    source: Path,
    owner_root: Path,
    restored: RestoredExit,
    *,
    order: dict,
    trades: list[dict],
    account: dict,
    open_orders: list[dict],
    at: DomainTime,
) -> ExitSettlement:
    """Under exclusive account ownership, verify and commit cumulative settlement once."""
    try:
        lot = stopped_exit(source)
        ledger = json.loads((source / "financial-terminal.json").read_bytes())
        uri = (
            journal_path(owner_root / (lot.account_owner + ".json"), restored.prior, lot)
            .resolve()
            .as_uri()
            + "?mode=rw"
        )
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            return _record(
                db, source, lot, ledger, restored, order, trades, account, open_orders, at
            )
    except (OSError, sqlite3.Error, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        raise ValueError("incomplete restored settlement evidence") from exc
