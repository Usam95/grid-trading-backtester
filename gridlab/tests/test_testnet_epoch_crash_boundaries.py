"""Crash across durable activation, rotation and a venue-accepted successor."""

from contextlib import closing
import sqlite3

import pytest

from gridlab.runtime.testnet_campaign_application import CampaignApplication, CampaignBlocked
from gridlab.runtime.testnet_campaign_control import recover_for_closeout
from gridlab.runtime.testnet_campaign_runner import TestnetCampaignRunner
from gridlab.runtime.testnet_epoch_coordinator import TestnetEpochCoordinator
from test_testnet_adaptive_application import _MovingVenue, _exercise, _read
from test_testnet_epoch_closeout_recovery import InterruptedOwner


@pytest.mark.parametrize("cut", ["activated", "rotated", "submitted"])
def test_restart_across_successor_dispatch_never_reissues(tmp_path, monkeypatch, cut):
    venues = []

    class CrashVenue(_MovingVenue):
        def __init__(self, *args):
            super().__init__(*args)
            venues.append(self)

        def request(self, method, path, **kwargs):
            result = super().request(method, path, **kwargs)
            if cut == "submitted" and method == "POST" and len(self.placement_params) == 2:
                # The fixture accepted the order but transport never returned the ack.
                raise InterruptedOwner
            return result

    def interrupt(*args, **kwargs):
        raise InterruptedOwner

    initial = TestnetCampaignRunner.dispatch_initial_orders

    def interrupt_second_dispatch(runner, *args, **kwargs):
        if venues[0].placement_params:
            raise InterruptedOwner
        return initial(runner, *args, **kwargs)

    with monkeypatch.context() as patch:
        if cut == "activated":
            patch.setattr(TestnetEpochCoordinator, "successor_proposal", interrupt)
        if cut == "rotated":
            patch.setattr(
                TestnetCampaignRunner, "dispatch_initial_orders", interrupt_second_dispatch
            )
        patch.setattr(CampaignApplication, "closeout", interrupt)
        with pytest.raises(InterruptedOwner):
            _exercise(tmp_path, CrashVenue, "1552")

    (venue,) = venues
    directory = tmp_path / "t07"
    db = (directory / "campaign.sqlite3").resolve().as_uri() + "?mode=ro"
    count = 2 if cut == "submitted" else 1
    assert len(venue.placement_params) == count
    with closing(sqlite3.connect(db, uri=True)) as conn:
        phase, successor = conn.execute(
            "SELECT phase,successor FROM testnet_epoch_handoffs"
        ).fetchone()
        assert phase == "ACTIVE"
        rotations = conn.execute(
            "SELECT successor_epoch FROM testnet_campaign_epoch_rotations"
        ).fetchall()
        assert rotations == ([] if cut == "activated" else [(successor,)])
        facts = conn.execute(
            "SELECT state,venue_order_id FROM testnet_campaign_dispatch_facts ORDER BY rowid"
        ).fetchall()
        assert len(facts) == count
        if cut == "submitted":
            assert facts[-1] == ("IN_FLIGHT", None)
            assert venue.orders[venue.placement_params[-1]["newClientOrderId"]]["status"] == "NEW"

    venue.seconds += 1

    def recover():
        return recover_for_closeout(
            directory,
            venue,
            lock_root=tmp_path,
            application_factory=lambda *args: CampaignApplication(
                *args,
                monotonic=lambda: venue.seconds,
                sleep=venue.sleep,
            ),
        )

    assert recover()
    final = _read(directory / "status.json")
    assert final["state"] == "STOPPED" and final["reconciled"] is True
    assert final["order_authority"] is False
    assert len(final["orders"]) == count
    assert all(o["execution_state"] == "CANCELLED" for o in final["orders"])
    for order in final["orders"]:
        accepted = venue.orders[order["client_order_id"]]
        assert str(accepted["orderId"]) == order["venue_order_id"]
    assert [m for m, _ in venue.writes] == ["POST", "DELETE"] * count
    ledger = _read(directory / "financial-terminal.json")
    assert not ledger["unsettled_native_deltas"] and not ledger["unexplained_native_differences"]
    assert ledger["observed_account_balances"] == ledger["canonical_account_balances"]
    assert ledger["report_readiness"]["consistent"] is True
    assert not ledger["executions"]
    assert not venue.trades
    writes = list(venue.writes)
    with pytest.raises(CampaignBlocked, match="no pending closeout"):
        recover()
    assert venue.writes == writes
