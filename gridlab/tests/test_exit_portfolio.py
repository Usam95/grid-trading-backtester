"""No transport. Use actual stopped custody and controlled cancellation receipts."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_exit_portfolio import recover_stopped_pairs
from gridlab.runtime.testnet_exit_restore import ExitReview
from gridlab.runtime.testnet_stopped_exit import stopped_exits
from test_ticket167_testnet_symbol_decisions import _rules


def test_recover_both_pairs_without_crossing_or_double_reservation():
    location = os.environ.get("GRIDLAB_STOPPED_PAIR_SOURCE")
    if not location:
        pytest.skip("requires stopped two-epoch receipts")
    source = Path(location)
    ledger = json.loads((source / "financial-terminal.json").read_bytes())
    at = DomainTime(datetime.fromisoformat(ledger["cutoff"]) + timedelta(seconds=10))
    lots = stopped_exits(source)
    reviews = tuple(
        ExitReview(
            owner=x.account_owner,
            campaign="offline-multi",
            generation="sha256:" + "a" * 64,
            checkpoint="paired-receipts",
            observed_at=at,
            rules=_rules(x.symbol, at),
            bid=Decimal("1390"),
            cancelled_order=x.sell_venue_order_id,
            executed=Decimal(0),
            balances={a: Decimal(v) for a, v in ledger["observed_account_balances"].items()},
            free_base=Decimal("0.0142"),
            open_orders=(),
            stop=False,
        )
        for x in lots
    )
    result = recover_stopped_pairs(source, reviews, at)
    assert result == recover_stopped_pairs(source, reviews[::-1], at)
    assert not result.order_authority and len(result.exits) == 2
    assert {e.lot for e in result.exits} == {x.pair.lot_id for x in lots}
    assert len({e.order_id for e in result.exits}) == 2
    assert len({e.command.command_id for e in result.exits}) == 2
    assert all(e.command.side == "SELL" and not e.order_authority for e in result.exits)
    assert {e.command.active_epoch_id for e in result.exits} == {
        x.pair.origin_epoch_id for x in lots
    }
    assert result.allocation.balance("ETH") == Decimal("0.0142")
    assert result.allocation.balance("USDT") == Decimal("25.234665")
    for e in result.exits:
        (reservation,) = [r for r in result.allocation.reservations if r.order_id == e.order_id]
        assert reservation.native_asset == "ETH" and reservation.quantity == e.quantity == Decimal(
            "0.0071"
        )
        (original,) = [x for x in lots if x.pair.lot_id == e.lot]
        assert original.target == e.price == e.command.price.decimal
    for invalid in (
        reviews[:1],
        reviews * 2,
        (reviews[0], reviews[0]),
        tuple(replace(x, free_base=Decimal("0.0071")) for x in reviews),
        tuple(replace(x, bid=Decimal("1393")) for x in reviews),
        (reviews[0], replace(reviews[1], stop=True)),
        (reviews[0], replace(reviews[1], checkpoint="other")),
        (reviews[0], replace(reviews[1], generation="sha256:" + "b" * 64)),
        (reviews[0], replace(reviews[1], executed=Decimal("0.0001"))),
    ):
        with pytest.raises(ValueError):
            recover_stopped_pairs(source, invalid, at)
    with pytest.raises(ValueError):
        recover_stopped_pairs(source, reviews, DomainTime(at.value + timedelta(seconds=5)))
