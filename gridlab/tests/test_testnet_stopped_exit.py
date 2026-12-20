"""Reconcile a released paired rung sell without granting new authority."""

from contextlib import closing
from dataclasses import replace
from decimal import Decimal
import json
import sqlite3

import pytest

from gridlab.runtime.testnet_stopped_exit import stopped_exit
from test_testnet_adaptive_application import _MovingVenue, _exercise


class _Released(_MovingVenue):
    stop_after = 10
    partial = False

    def market(self, at):
        snapshot = super().market(at)
        if self.trades:
            snapshot.best_bid_offer = replace(
                snapshot.best_bid_offer, bid_price="1549.96", ask_price="1549.98"
            )
        return snapshot

    def drain_private(self):
        if self.orders:
            row = list(self.orders.values())[-1]
            if row["side"] == "BUY" and row["status"] in ("NEW", "PARTIALLY_FILLED"):
                return (self.fill(row),)
            if self.partial and row["side"] == "SELL" and row["status"] == "NEW":
                return (self.fill(row),)
        return ()


@pytest.mark.parametrize("partial", [False, True])
def test_stopped_exit_replays_original_pair_and_never_issues_orders(tmp_path, partial):
    class Venue(_Released):
        pass

    Venue.partial = partial
    _, directory, venue, status = _exercise(tmp_path, Venue, "1550")
    buy, sell = status["orders"]
    before = list(venue.writes)
    evidence = stopped_exit(directory)
    assert evidence == stopped_exit(directory)
    assert venue.writes == before
    assert evidence.target == Decimal(sell["price"])
    assert evidence.sell_command_id == sell["command_id"]
    assert evidence.buy_command_id == buy["command_id"]
    assert evidence.pair.residual_base_quantity == 0
    sold = Decimal("0.003") if partial else Decimal(0)
    assert evidence.pair.cumulative_sold_base_quantity == sold
    assert evidence.quantity == Decimal(sell["base_quantity"]) - sold
    assert evidence.pair.attributable_fees == (("USDT", Decimal("0.003" if partial else "0.002")),)
    assert len(evidence.fill_ids) == (3 if partial else 2)

    report = directory / "financial-terminal.json"
    original = report.read_bytes()
    for field in ("intended_price", "net_base", "residual_base", "sold_base"):
        ledger = json.loads(original)
        order = next(o for o in ledger["grids"][0]["orders"] if o["side"] == "SELL")
        order["paired_obligation"][field] = "90"
        report.write_text(json.dumps(ledger), encoding="utf-8")
        with pytest.raises(ValueError):
            stopped_exit(directory)
    for path in (
        ("grids", 0, "fees_by_asset", "USDT"),
        ("grids", 0, "projection_fingerprint"),
        ("grids", 0, "orders", 0, "reservations", 0, "quantity"),
        ("observed_account_balances", "ETH"),
        ("expected_unallocated_balances", "USDT"),
        ("account_stop_state", "status"),
    ):
        ledger = json.loads(original)
        obj = ledger
        for key in path[:-1]:
            obj = obj[key]
        obj[path[-1]] = "90"
        report.write_text(json.dumps(ledger), encoding="utf-8")
        with pytest.raises(ValueError):
            stopped_exit(directory)
    report.write_bytes(original)
    with closing(sqlite3.connect(directory / "campaign.sqlite3")) as db:
        db.execute(
            "UPDATE testnet_admission_outbox SET command_json='{}' WHERE command_id=?",
            (sell["command_id"],),
        )
        db.commit()
    with pytest.raises(ValueError):
        stopped_exit(directory)
