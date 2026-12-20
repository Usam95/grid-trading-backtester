"""Interrupted activation with a previously backed paired SELL still at the venue."""

from contextlib import closing
from decimal import Decimal
import sqlite3

import pytest

from gridlab.runtime.testnet_campaign_application import CampaignApplication
from gridlab.runtime.testnet_campaign_control import recover_for_closeout
from gridlab.runtime.testnet_epoch_coordinator import TestnetEpochCoordinator
from gridlab.runtime.testnet_stopped_exit import stopped_exit
from test_testnet_adaptive_application import _MovingVenue, _exercise, _read
from test_testnet_stopped_exit import _Released
from test_testnet_epoch_closeout_recovery import InterruptedOwner
from test_ticket164_testnet_transport import response


def test_recover_activation_with_working_paired_sell(tmp_path, monkeypatch):
    venues = []

    class BackedVenue(_Released):
        partial = True
        stop_after = _MovingVenue.stop_after

        def __init__(self, *args):
            super().__init__(*args)
            venues.append(self)

        def market(self, at):
            if self.seconds >= 180:
                return _MovingVenue.market(self, at)
            return super().market(at)

        def request(self, method, path, **kwargs):
            receipt = super().request(method, path, **kwargs)
            if path != "/api/v3/account":
                return receipt
            # FixtureVenue only models quote locks and the BTC recovery case.
            # The unsold part of an ETH SELL remains locked until cancellation.
            (eth,) = (b for b in receipt.json_body["balances"] if b["asset"] == "ETH")
            locked = sum(
                Decimal(o["origQty"]) - Decimal(o["executedQty"])
                for o in self.orders.values()
                if o["side"] == "SELL" and o["status"] in ("NEW", "PARTIALLY_FILLED")
            )
            eth.update(locked=str(locked), free=str(self.base_total - locked))
            return response(receipt.status_code, receipt.json_body, headers=receipt.headers)

    def interrupt(*args, **kwargs):
        raise InterruptedOwner

    def crash_closeout(app, routes, reason):
        assert reason == "runtime_interrupted", (reason, app.status.get("failure_site"))
        raise InterruptedOwner

    with monkeypatch.context() as patch:
        patch.setattr(TestnetEpochCoordinator, "successor_proposal", interrupt)
        patch.setattr(CampaignApplication, "closeout", crash_closeout)
        with pytest.raises(InterruptedOwner):
            _exercise(tmp_path, BackedVenue, "1548")

    (venue,) = venues
    directory = tmp_path / "t07"
    buy, sell = venue.orders.values()
    assert buy["side"] == "BUY" and buy["status"] == "FILLED"
    assert sell["side"] == "SELL" and sell["status"] == "PARTIALLY_FILLED"
    db = (directory / "campaign.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(db, uri=True)) as conn:
        phase, source = conn.execute("SELECT phase,source FROM testnet_epoch_handoffs").fetchone()
        assert phase == "ACTIVE"
        assert not conn.execute("SELECT * FROM testnet_campaign_epoch_rotations").fetchall()

    venue.seconds += 1
    assert recover_for_closeout(
        directory,
        venue,
        lock_root=tmp_path,
        application_factory=lambda *args: CampaignApplication(
            *args,
            monotonic=lambda: venue.seconds,
            sleep=venue.sleep,
        ),
    )
    final = _read(directory / "status.json")
    assert final["state"] == "STOPPED" and final["reconciled"] is True
    assert final["order_authority"] is False
    assert [m for m, _ in venue.writes] == ["POST", "POST", "DELETE"]
    history = stopped_exit(directory)
    assert history.sell_venue_order_id == str(sell["orderId"])
    assert history.buy_venue_order_id == str(buy["orderId"])
    assert history.pair.origin_epoch_id == source
    assert history.quantity == Decimal(sell["origQty"]) - Decimal(sell["executedQty"])
    assert history.target == Decimal(sell["price"])
    assert len(history.fill_ids) == len(venue.trades) == 3
