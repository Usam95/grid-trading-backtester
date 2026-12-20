"""Inject a veto at the strategy boundary while two higher closes invite rotation."""

from types import SimpleNamespace

from gridlab.runtime import testnet_auto_epoch as auto
from test_testnet_adaptive_application import _MovingVenue, _exercise


def test_ineligible_regime_records_reason_and_keeps_existing_buy(tmp_path, monkeypatch):
    evaluate = auto.build_campaign_decision_safety

    def refuse(*args, **kwargs):
        result = evaluate(*args, **kwargs)
        return SimpleNamespace(
            safety=result.safety,
            loss_baselines=result.loss_baselines,
            adaptation=SimpleNamespace(
                permits_exposure_increasing_buy=False,
                state=SimpleNamespace(value="UNCERTAIN"),
            ),
        )

    monkeypatch.setattr(auto, "build_campaign_decision_safety", refuse)
    profile, _, venue, status = _exercise(tmp_path, _MovingVenue, "1552")
    assert [op for op, _ in venue.writes] == ["POST", "DELETE"]
    assert venue.writes[-1][1] >= venue.stop_after
    assert not status.get("adaptation_history")
    assert status["adaptation_refusal"] == {
        "grid_id": profile.grid_id,
        "regime": "UNCERTAIN",
        "reason": "regime_ineligible",
    }


def test_missing_candles_after_cancel_hold_successor_until_recovery(tmp_path):
    class Gap(_MovingVenue):
        held = 0

        def market(self, at):
            market = super().market(at)
            if self.seconds < 325 and any(op == "DELETE" for op, _ in self.writes):
                self.held += 1
                market.candles = None
            return market

    _, _, venue, status = _exercise(tmp_path, Gap, "1552")
    assert venue.held > 0
    assert [op for op, _ in venue.writes] == ["POST", "DELETE", "POST", "DELETE"]
    assert venue.writes[1][1] < 325 <= venue.writes[2][1]
    assert [event["phase"] for event in status["adaptation_history"]] == [
        "CANCELLING",
        "RECONCILED",
        "ACTIVE",
    ]
