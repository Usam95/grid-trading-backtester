from dataclasses import replace
from test_testnet_adaptive_application import _MovingVenue, _exercise


def test_price_reversal_after_cancel_requires_fresh_overlap(tmp_path):
    class Rebound(_MovingVenue):
        def market(self, at):
            result = super().market(at)
            if self.seconds < 325 and any(op == "DELETE" for op, _ in self.writes):
                result.best_bid_offer = replace(
                    result.best_bid_offer, bid_price="1550.00", ask_price="1550.01"
                )
            return result

    _, _, venue, status = _exercise(tmp_path, Rebound, "1552")
    assert next(t for op, t in venue.writes if op == "DELETE") < 325
    assert [t for op, t in venue.writes if op == "POST"][1] >= 325
    assert len(venue.placement_params) == 2
    assert status["adaptation_refusal"]["gate"] == "maker_price"


def test_recenter_waits_for_executable_maker_before_cancelling(tmp_path):
    class Rebound(_MovingVenue):
        def market(self, at):
            result = super().market(at)
            if 300 <= self.seconds < 325:
                result.best_bid_offer = replace(
                    result.best_bid_offer, bid_price="1550.00", ask_price="1550.01"
                )
            return result

    _, _, venue, status = _exercise(tmp_path, Rebound, "1552")
    assert status["reason"] == "account_stop"
    assert [row["phase"] for row in status["adaptation_history"]] == [
        "CANCELLING",
        "RECONCILED",
        "ACTIVE",
    ]
    assert next(t for op, t in venue.writes if op == "DELETE") >= 325
    assert len(venue.placement_params) == 2
