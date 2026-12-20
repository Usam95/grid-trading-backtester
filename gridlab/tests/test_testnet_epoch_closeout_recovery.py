"""Interrupt an offline campaign without orderly closeout, then reopen its journal."""

import pytest

from gridlab.runtime.testnet_auto_epoch import AdaptiveCampaign
from gridlab.runtime.testnet_campaign_application import CampaignApplication, CampaignBlocked
from gridlab.runtime.testnet_campaign_control import recover_for_closeout
from test_testnet_adaptive_application import _MovingVenue, _exercise, _read


class InterruptedOwner(BaseException):
    pass


@pytest.mark.parametrize("phase", ["ACTIVE", "CANCELLING", "RECONCILED", "CANCEL_ACK_LOST"])
def test_restart_only_closes_owned_orders_once(tmp_path, monkeypatch, phase):
    events = []
    queries = []

    class LostCancel(_MovingVenue):
        def request(self, method, path, **kwargs):
            receipt = super().request(method, path, **kwargs)
            if method == "DELETE" and not events:
                events.append(self)
                raise InterruptedOwner
            if events and method == "GET" and path == "/api/v3/order":
                queries.append(receipt.json_body)
            return receipt

    original = AdaptiveCampaign._record

    def interrupt(self, grid, state, at, **details):
        original(self, grid, state, at, **details)
        if state == phase:
            events.append(self.app.io)
            raise InterruptedOwner

    def lost_owner(self, routes, reason):
        assert events and reason == "runtime_interrupted", (
            f"campaign stopped before the injected {phase} interruption",
            reason,
            self.status.get("failure_sites"),
        )
        raise InterruptedOwner

    with monkeypatch.context() as patch:
        patch.setattr(AdaptiveCampaign, "_record", interrupt)
        patch.setattr(CampaignApplication, "closeout", lost_owner)
        with pytest.raises(InterruptedOwner):
            _exercise(tmp_path, LostCancel if phase == "CANCEL_ACK_LOST" else _MovingVenue, "1552")

    assert len(events) == 1
    venue = events[0]
    venue.seconds += 1
    directory = tmp_path / "t07"
    prior = list(venue.placement_params)
    assert len(prior) == (2 if phase == "ACTIVE" else 1)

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
    assert all(o["execution_state"] == "CANCELLED" for o in final["orders"])
    assert len(final["orders"]) == len(prior)
    if phase == "CANCEL_ACK_LOST":
        (order,) = final["orders"]
        assert any(
            str(row["orderId"]) == order["venue_order_id"] and row["status"] == "CANCELED"
            for row in queries
        )
        ledger = _read(directory / "financial-terminal.json")
        assert ledger["observed_account_balances"] == ledger["canonical_account_balances"]
        assert (
            not ledger["unsettled_native_deltas"] and not ledger["unexplained_native_differences"]
        )
    assert [m for m, _ in venue.writes] == ["POST", "DELETE"] * len(prior)
    writes = list(venue.writes)
    with pytest.raises(CampaignBlocked, match="no pending closeout"):
        recover()
    assert venue.placement_params == prior and venue.writes == writes
