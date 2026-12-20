"""Replay both cancelled exits from captured signed responses. No network or order access."""

from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sqlite3

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.persistence.allocation_journal import _decode_projection, _encode_projection
from gridlab.runtime.testnet_exit_settlement import _settle_trades
from gridlab.runtime.testnet import TestnetPlanPreview
from gridlab.runtime.testnet_exit_portfolio import recover_stopped_pairs
from gridlab.runtime.testnet_exit_restore import ExitReview
from gridlab.runtime.testnet_exit_review import _bound_cancel
from gridlab.runtime.testnet_rules import (
    testnet_exchange_info_source as info_source,
    venue_rules_from_exchange_info,
)
from gridlab.runtime.testnet_stopped_exit import stopped_exits
from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules as Rules


def test_reopen_joint_reservations_from_signed_cancelled_sell_receipts():
    path = os.environ.get("GRIDLAB_EXIT_PORTFOLIO")
    source = os.environ.get("GRIDLAB_STOPPED_PAIR_SOURCE")
    if not path or not source:
        pytest.skip("requires local two-epoch receipts and private portfolio review")
    directory = Path(source)
    lots = stopped_exits(directory)
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        ((digest, raw),) = db.execute("SELECT digest,payload FROM joint_review")
        data = json.loads(raw)
        assert content_identity("private-portfolio-review/v1", data) == digest
        assert digest == "sha256:2cb8d9c530a16b72a17ba36ac86ae84d8987de71e8aac5966e47da1ebc1f8686"
        records = data["receipts"]
        assert [r["path"].split("/")[-1] for r in records] == [
            "exchangeInfo",
            "order",
            "myTrades",
            "order",
            "myTrades",
            "openOrders",
            "account",
            "bookTicker",
        ]
        bodies = []
        for record in records:
            ((body,),) = db.execute(
                "SELECT payload FROM testnet_exit_response_bodies WHERE digest=?",
                (record["sha256"],),
            )
            assert record["method"] == "GET" and record["status_code"] == 200
            assert hashlib.sha256(body).hexdigest() == record["sha256"]
            bodies.append(json.loads(body))
    terminal = (directory / "financial-terminal.json").read_bytes()
    assert hashlib.sha256(terminal).hexdigest() == data["terminal"]
    ledger = json.loads(terminal)
    report = data["report"]
    assert report["source"] == ledger["campaign_id"]
    assert report["order_authority"] is False
    assert content_identity("testnet-portfolio-review/v1", records) == report["checkpoint"]
    assert bodies[5] == []
    free = {
        r["asset"]: Decimal(r["free"]) for r in bodies[6]["balances"] if Decimal(r["locked"]) == 0
    }
    assert len(free) == len(bodies[6]["balances"]) == 550
    assert free == {a: Decimal(v) for a, v in ledger["observed_account_balances"].items()}
    assert Decimal(bodies[7]["bidPrice"]) == Decimal(report["bid"])
    allocation = _decode_projection(data["allocation"])
    assert allocation.last_invariants.passed
    assert allocation.fingerprint == report["projection"]
    previews = [TestnetPlanPreview.from_payload(row) for row in data["previews"]]
    assert len(previews) == len(lots) == 2
    assert [p.preview_digest for p in previews] == [r["digest"] for r in report["previews"]]
    observed = DomainTime(datetime.fromisoformat(report["received"]))
    rules = venue_rules_from_exchange_info(
        bodies[0],
        symbol="ETHUSDT",
        source=info_source("ETHUSDT"),
        observed_at=DomainTime(datetime.fromisoformat(records[0]["received_at"])),
    )
    reviews = []
    for i, lot in enumerate(lots):
        order = bodies[1 + 2 * i]
        assert bodies[2 + 2 * i] == []
        (original,) = [
            o for o in ledger["grids"][0]["orders"] if o["command_id"] == lot.sell_command_id
        ]
        assert _bound_cancel(directory, lot, original, order["clientOrderId"])
        assert str(order["orderId"]) == lot.sell_venue_order_id
        assert (
            order["status"] == "CANCELED"
            and order["side"] == "SELL"
            and order["symbol"] == lot.symbol
        )
        assert Decimal(order["origQty"]) == lot.quantity and Decimal(order["price"]) == lot.target
        assert Decimal(order["executedQty"]) == Decimal(order["cummulativeQuoteQty"]) == 0
        reviews.append(
            ExitReview(
                lot.account_owner,
                "offline-replay",
                previews[0].generation_id,
                report["checkpoint"],
                observed,
                Rules(lot.symbol, rules),
                Decimal(report["bid"]),
                lot.sell_venue_order_id,
                Decimal(0),
                free,
                free["ETH"],
                (),
                False,
            )
        )
    recovered = recover_stopped_pairs(
        directory, tuple(reviews), DomainTime(datetime.fromisoformat(records[-1]["received_at"]))
    )
    assert recovered.allocation == allocation
    assert {e.obligation for e in recovered.exits} == {
        row["obligation"] for row in report["previews"]
    }
    assert not recovered.order_authority

    # All observations below are synthetic. Neither archived order was filled.
    for sequence in (recovered.exits, recovered.exits[::-1]):
        state = allocation
        expected = Decimal("25.234665")
        for index, leg in enumerate(sequence):
            (lot,) = [x for x in lots if x.pair.lot_id == leg.lot]
            (intent,) = leg.preview.order_intents
            stamp = observed.value + timedelta(seconds=index + 1)
            order = dict(
                orderId=99001 + index,
                clientOrderId=intent.client_order_id,
                status="FILLED",
                executedQty=str(leg.quantity),
                cummulativeQuoteQty=str(leg.price * leg.quantity),
            )
            trades = [
                dict(
                    symbol=lot.symbol,
                    orderId=order["orderId"],
                    id=99100 + 2 * index + i,
                    isBuyer=False,
                    isMaker=True,
                    time=int(stamp.timestamp() * 1000) + i,
                    price=str(leg.price),
                    qty=str(q),
                    quoteQty=str(leg.price * q),
                    commissionAsset="USDT",
                    commission="0.001",
                )
                for i, q in enumerate((Decimal("0.003"), Decimal("0.0041")))
            ]
            state, batches, executions = _settle_trades(
                lot,
                leg,
                state,
                ledger,
                order,
                trades,
                DomainTime(stamp + timedelta(milliseconds=10)),
            )
            assert len(batches) == len(executions) == 2
            expected += leg.price * leg.quantity - Decimal("0.002")
            state = _decode_projection(json.loads(json.dumps(_encode_projection(state))))
            assert state.last_invariants.passed
            assert state.balance("USDT") == expected
            assert state.balance("ETH") == Decimal("0.0071") * (1 - index)
            assert len(state.completed_cycles) == index + 1
            assert sum(
                r.quantity for r in state.reservations if r.native_asset == "ETH"
            ) == state.balance("ETH")
            assert not state.lot(leg.lot).inventory_quantity
        assert expected == Decimal("45.01588")
