"""Collect an exit-only successor preview from a fresh Testnet read boundary."""

from contextlib import closing
from datetime import timedelta
import sqlite3
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from typing import Callable

from gridlab.canonical._identity import content_identity
from gridlab.runtime.testnet_campaign_control import _account_owner
from gridlab.runtime.testnet_exit_lineage import previous_exit, origin_marker
from gridlab.runtime.isolated import _decode_intent
from gridlab.runtime.testnet_exit_restore import ExitReview, RestoredExit, restore_exit
from gridlab.runtime.testnet_rules import (
    testnet_exchange_info_source,
    venue_rules_from_exchange_info,
)
from gridlab.runtime.testnet_stopped_exit import stopped_exit
from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules


def _bound_cancel(source, lot, original, client):
    """A cancelled order query can return the cancel request's new client ID."""
    if not isinstance(client, str) or not client.strip():
        return False
    if client == original["client_order_id"]:
        return True
    uri = (source / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        row = db.execute(
            """SELECT c.cancellation_command_id,b.command_json
               FROM testnet_campaign_cancellations c
               JOIN testnet_admission_outbox b ON b.command_id=c.cancellation_command_id
               JOIN testnet_admission_order_owners o ON o.command_id=c.placement_command_id
               WHERE c.placement_command_id=? AND c.state='RECONCILED' AND b.status='DISPATCHED'
               AND o.venue_order_id=? AND o.client_order_id=? AND o.campaign_id=?""",
            (
                lot.sell_command_id,
                lot.sell_venue_order_id,
                original["client_order_id"],
                lot.campaign_id,
            ),
        ).fetchone()
    if row is None:
        return False
    cancel = _decode_intent(json.loads(row[1]))
    return (
        cancel.command_id == row[0]
        and cancel.command_kind.value == "CANCEL_MANAGED_ORDER"
        and cancel.correlation_id == lot.sell_command_id
        and cancel.managed_order_id == lot.pair.paired_order_id
        and cancel.active_epoch_id == lot.pair.origin_epoch_id
        and cancel.side == "SELL"
        and cancel.price is not None
        and cancel.price.decimal == lot.target
        and cancel.quantity.decimal == lot.pair.paired_base_quantity
    )


def restore_latest_exit(
    *, io, owner_root: Path, campaign_id: str, stop_requested: Callable[[], bool]
) -> RestoredExit:
    return prepare_latest_exit(
        io=io, owner_root=owner_root, campaign_id=campaign_id, stop_requested=stop_requested
    )[0]


def prepare_latest_exit(
    *,
    io,
    owner_root: Path,
    campaign_id: str,
    stop_requested: Callable[[], bool],
    receipt_collector: list[dict[str, object]] | None = None,
    response_bodies: list[str] | None = None,
):
    """Discover the latest stopped pair automatically. No placement or STOP reset."""
    owner = _account_owner(io.account_evidence)
    marker_path = owner_root / (owner + ".json")
    marker_bytes = marker_path.read_bytes()
    marker = json.loads(marker_bytes)
    if marker.get("stage") == "RESTORED_EXIT":
        if marker.get("active") is not False:
            raise ValueError("exit restoration preflight refused")
        marker = origin_marker(marker)
    if (
        marker.get("active") is not False
        or marker.get("qualified") is not True
        or marker.get("readiness_passed") is not True
        or not io.clock_ready
        or io.generation.reset_detected
        or stop_requested() is not False
    ):
        raise ValueError("exit restoration preflight refused")
    source = Path(marker["evidence_directory"])
    if not source.is_absolute():
        raise ValueError("absolute predecessor path required")
    lot = stopped_exit(source)
    prior = previous_exit(marker_path, json.loads(marker_bytes), lot)
    if (
        lot.account_owner != owner
        or lot.campaign_id != marker["campaign_id"]
        or lot.generation_id == io.generation.generation_id
    ):
        raise ValueError("invalid exit recovery lineage")
    ledger = json.loads((source / "financial-terminal.json").read_bytes())
    (original,) = [
        o for o in ledger["grids"][0]["orders"] if o["command_id"] == lot.sell_command_id
    ]
    start = io.clock()
    receipts = []

    def read(response, path):
        if not (
            response.method == "GET"
            and response.status_code == 200
            and response.path == path
            and json.loads(response.raw_payload) == response.body
            and start.value <= response.received_at.value <= io.clock().value
            and stop_requested() is False
        ):
            raise ValueError("invalid exit review receipt")
        receipts.append(response.raw_payload)
        if response_bodies is not None:
            response_bodies.append(response.raw_payload)
        if receipt_collector is not None:
            raw = response.raw_payload
            receipt_collector.append(
                {
                    "method": response.method,
                    "path": response.path,
                    "status_code": response.status_code,
                    "received_at": response.received_at.value.isoformat(),
                    "signed": path not in {"/api/v3/exchangeInfo", "/api/v3/ticker/bookTicker"},
                    "sha256": hashlib.sha256(
                        raw.encode("utf-8") if isinstance(raw, str) else raw
                    ).hexdigest(),
                }
            )
        return response.body

    rest = io.rest
    info = rest.exchange_info(symbol=lot.symbol)
    rules = venue_rules_from_exchange_info(
        read(info, "/api/v3/exchangeInfo"),
        symbol=lot.symbol,
        source=testnet_exchange_info_source(lot.symbol),
        observed_at=info.received_at,
    )
    order = read(
        rest.query_order(symbol=lot.symbol, order_id=int(lot.sell_venue_order_id)), "/api/v3/order"
    )
    if not (
        order["symbol"] == lot.symbol
        and order["side"] == "SELL"
        and order["status"] == "CANCELED"
        and order["type"] == "LIMIT_MAKER"
        and str(order["orderId"]) == lot.sell_venue_order_id
        and _bound_cancel(source, lot, original, order["clientOrderId"])
        and Decimal(order["price"]) == lot.target
        and Decimal(order["origQty"]) == lot.pair.paired_base_quantity
        and Decimal(order["executedQty"]) == lot.pair.cumulative_sold_base_quantity
        and Decimal(order["cummulativeQuoteQty"]) == lot.pair.proceeds_quote_quantity
    ):
        raise ValueError("cancelled SELL no longer matches venue")
    trades = read(
        rest.my_trades(symbol=lot.symbol, order_id=int(lot.sell_venue_order_id)), "/api/v3/myTrades"
    )
    actual = {}
    for trade in trades:
        if (
            trade["symbol"] != lot.symbol
            or trade["isBuyer"] is not False
            or str(trade["orderId"]) != lot.sell_venue_order_id
            or str(trade["id"]) in actual
        ):
            raise ValueError("unattributed or repeated SELL execution")
        actual[str(trade["id"])] = (
            Decimal(trade["qty"]),
            Decimal(trade["quoteQty"]),
            trade["commissionAsset"],
            Decimal(trade["commission"]),
        )
    ids = {
        f["fill_id"]
        for f in ledger["grids"][0]["fills"]
        if f["managed_order_id"] == lot.pair.paired_order_id
    }
    expected = {
        str(e["trade_id"]): (
            Decimal(e["base_quantity"]),
            Decimal(e["quote_quantity"]),
            e["fee_asset"],
            Decimal(e["fee_quantity"]),
        )
        for e in ledger["executions"]
        if e["execution_identity"] in ids
    }
    if expected != actual or len(expected) != len(ids):
        raise ValueError("SELL trade history changed")
    if prior:
        closed = read(
            rest.query_order(symbol=lot.symbol, order_id=int(prior.native)), "/api/v3/order"
        )
        if not (
            closed["symbol"] == lot.symbol
            and str(closed["orderId"]) == prior.native
            and closed["side"] == "SELL"
            and closed["type"] == "LIMIT_MAKER"
            and closed["status"] == "CANCELED"
            and closed["clientOrderId"] == prior.reported_client
            and Decimal(closed["price"]) == lot.target
            and Decimal(closed["origQty"]) == lot.quantity
            and Decimal(closed["executedQty"]) == 0
            and Decimal(closed["cummulativeQuoteQty"]) == 0
            and read(
                rest.my_trades(symbol=lot.symbol, order_id=int(prior.native)), "/api/v3/myTrades"
            )
            == []
        ):
            raise ValueError("previous exit no longer reconciles")
    account = rest.account()
    body = read(account, "/api/v3/account")
    if _account_owner(account) != owner or read(rest.open_orders(), "/api/v3/openOrders") != []:
        raise ValueError("account changed or open orders remain")
    balances = {}
    for entry in body["balances"]:
        asset = entry["asset"]
        free = Decimal(entry["free"])
        if asset in balances or not free.is_finite() or free < 0 or Decimal(entry["locked"]) != 0:
            raise ValueError("duplicate or encumbered balance")
        balances[asset] = free
    quote = read(rest.book_ticker(symbol=lot.symbol), "/api/v3/ticker/bookTicker")
    bid = Decimal(quote["bidPrice"])
    now = io.clock()
    if not (
        quote["symbol"] == lot.symbol
        and 0 < bid < Decimal(quote["askPrice"])
        and timedelta(0) <= now.value - start.value < timedelta(seconds=5)
        and io.clock_ready
        and marker_path.read_bytes() == marker_bytes
        and stop_requested() is False
    ):
        raise ValueError("exit review no longer current")
    review = ExitReview(
        owner,
        campaign_id,
        io.generation.generation_id,
        content_identity("exit-review-receipts/v1", receipts),
        start,
        TestnetSymbolVenueRules(lot.symbol, rules),
        bid,
        lot.sell_venue_order_id,
        Decimal(order["executedQty"]),
        balances,
        balances[lot.pair.base_asset],
        (),
        False,
        prior,
    )
    return restore_exit(source, owner_root, review, now), review, account
