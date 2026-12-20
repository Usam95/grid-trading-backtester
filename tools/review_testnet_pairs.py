"""Read-only rehearsal of outstanding paired rung sells on Binance Spot Testnet."""

import argparse
from contextlib import closing
import sqlite3
from datetime import timedelta
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import time
from uuid import uuid4

from gridlab.canonical._identity import content_identity
from gridlab.runtime.testnet import BinanceTestnetCredential
from gridlab.runtime.testnet_application import (
    EnvironmentTestnetCredentialProvider,
    _create_testnet_rest_api,
)
from gridlab.runtime.testnet_campaign_control import _account_authority, _account_owner
from gridlab.runtime.testnet_exit_portfolio import recover_stopped_pairs
from gridlab.runtime.testnet_exit_restore import ExitReview
from gridlab.runtime.testnet_exit_receipts import store_exit_receipts
from gridlab.persistence.allocation_journal import _encode_projection
from gridlab.runtime.testnet_exit_review import _bound_cancel
from gridlab.runtime.testnet_private_host import reference_clock
from gridlab.runtime.testnet_private_policy import review
from gridlab.runtime.testnet_rules import (
    testnet_exchange_info_source,
    venue_rules_from_exchange_info,
)
from gridlab.runtime.testnet_stopped_exit import stopped_exits
from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolVenueRules


def inspect_pairs(source, rest, clock, evidence):
    lots = stopped_exits(source)
    owner = lots[0].account_owner
    symbol = lots[0].symbol
    campaign = uuid4().hex
    terminal = source / "financial-terminal.json"
    original_bytes = terminal.read_bytes()
    ledger = json.loads(original_bytes)
    with _account_authority(owner, campaign) as marker:
        before = marker.read_bytes()
        prior = json.loads(before)
        if not (
            prior["active"] is False
            and prior["qualified"] is True
            and prior["readiness_passed"] is True
            and prior["stage"] == "t07auto5"
            and prior["campaign_id"] == ledger["campaign_id"]
            and Path(prior["evidence_directory"]).resolve() == source
            and not review(source, prior["stage"], prior["campaign_id"], owner)
        ):
            raise ValueError("unverified account predecessor")
        start = clock()
        receipts = []
        bodies = []

        def read(response, path):
            raw = response.raw_payload
            if not (
                response.method == "GET"
                and response.status_code == 200
                and response.path == "/api/v3/" + path
                and start.value <= response.received_at.value <= clock().value
                and json.loads(raw) == response.body
            ):
                raise ValueError("unexpected review receipt")
            bodies.append(raw)
            receipts.append(
                dict(
                    method=response.method,
                    path=response.path,
                    status_code=response.status_code,
                    received_at=response.received_at.value.isoformat(),
                    sha256=hashlib.sha256(
                        raw.encode() if isinstance(raw, str) else raw
                    ).hexdigest(),
                )
            )
            return response.body

        info = rest.exchange_info(symbol=symbol)
        rules = venue_rules_from_exchange_info(
            read(info, "exchangeInfo"),
            symbol=symbol,
            source=testnet_exchange_info_source(symbol),
            observed_at=info.received_at,
        )
        for lot in lots:
            (original,) = [
                row
                for row in ledger["grids"][0]["orders"]
                if row["command_id"] == lot.sell_command_id
            ]
            native = int(lot.sell_venue_order_id)
            sell = read(rest.query_order(symbol=symbol, order_id=native), "order")
            if not (
                sell["symbol"] == lot.symbol == symbol
                and sell["side"] == "SELL"
                and sell["type"] == "LIMIT_MAKER"
                and sell["status"] == "CANCELED"
                and str(sell["orderId"]) == lot.sell_venue_order_id
                and _bound_cancel(source, lot, original, sell["clientOrderId"])
                and Decimal(sell["origQty"])
                == lot.quantity
                == lot.pair.paired_base_quantity
                and Decimal(sell["price"]) == lot.target
                and Decimal(sell["executedQty"])
                == Decimal(sell["cummulativeQuoteQty"])
                == 0
                and read(rest.my_trades(symbol=symbol, order_id=native), "myTrades")
                == []
            ):
                raise ValueError("cancelled SELL no longer matches")
        if read(rest.open_orders(), "openOrders") != []:
            raise ValueError("account has open orders")
        account = rest.account()
        rows = read(account, "account")["balances"]
        free = {
            row["asset"]: Decimal(row["free"])
            for row in rows
            if Decimal(row["locked"]) == 0
        }
        if _account_owner(account) != owner or len(free) != len(rows):
            raise ValueError("foreign, locked or duplicate account balance")
        book = read(rest.book_ticker(symbol=symbol), "ticker/bookTicker")
        bid = Decimal(book["bidPrice"])
        if book["symbol"] != symbol or not 0 < bid < Decimal(book["askPrice"]):
            raise ValueError("invalid market quote")
        checkpoint = content_identity("testnet-portfolio-review/v1", receipts)
        generation = content_identity("testnet-review-only/v1", (campaign, checkpoint))
        reviews = tuple(
            ExitReview(
                owner,
                campaign,
                generation,
                checkpoint,
                start,
                TestnetSymbolVenueRules(symbol, rules),
                bid,
                lot.sell_venue_order_id,
                Decimal(0),
                free,
                free[lot.pair.base_asset],
                (),
                False,
            )
            for lot in lots
        )
        result = recover_stopped_pairs(source, reviews, clock())
        if (
            stopped_exits(source) != lots
            or marker.read_bytes() != before
            or terminal.read_bytes() != original_bytes
            or not timedelta(0) <= clock().value - start.value < timedelta(seconds=5)
        ):
            raise ValueError("review expired or owner changed")
        report = dict(
            source=prior["campaign_id"],
            checkpoint=checkpoint,
            received=start.value.isoformat(),
            assets=len(free),
            bid=str(bid),
            order_authority=result.order_authority,
            projection=result.allocation.fingerprint,
            previews=[
                dict(
                    lot=e.lot,
                    obligation=e.obligation,
                    command=e.command.command_id,
                    reservation_projection=e.fingerprint,
                    epoch=e.command.active_epoch_id,
                    quantity=str(e.quantity),
                    price=str(e.price),
                    digest=e.preview.preview_digest,
                )
                for e in result.exits
            ],
        )
        evidence.touch(exist_ok=False)
        with closing(sqlite3.connect(evidence)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            store_exit_receipts(db, receipts, bodies)
            db.execute(
                "CREATE TABLE joint_review(digest TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
            data = dict(
                report=report,
                receipts=receipts,
                terminal=hashlib.sha256(original_bytes).hexdigest(),
                allocation=_encode_projection(result.allocation),
                previews=[e.preview.to_payload() for e in result.exits],
            )
            digest = content_identity("private-portfolio-review/v1", data)
            db.execute(
                "INSERT INTO joint_review VALUES(?,?)",
                (digest, json.dumps(data, sort_keys=True)),
            )
            if marker.read_bytes() != before or terminal.read_bytes() != original_bytes:
                raise ValueError("review source changed during commit")
        return dict(report, evidence_digest=digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--credential-file", type=Path, required=True)
    args = parser.parse_args()
    if args.credential_file.name != ".env.testnet.local":
        parser.error("Testnet credential file required")
    raw = EnvironmentTestnetCredentialProvider(args.credential_file).load()
    rest, _, clock = _create_testnet_rest_api(
        BinanceTestnetCredential(raw.api_key, raw.api_secret, raw.credential_version),
        local_clock=reference_clock(),
        monotonic=time.monotonic,
        rest_api_factory=None,
    )
    print(
        json.dumps(
            inspect_pairs(args.source.resolve(strict=True), rest, clock, args.evidence),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(f"Testnet review refused ({type(exc).__name__})") from None
