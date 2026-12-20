"""Reproduce a successor whose own range is exhausted before assessment."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_auto_epoch import AdaptiveCampaign, _activation_preflight, _same_window
from gridlab.runtime.testnet_campaign_control import CampaignBlocked
from gridlab.runtime.testnet_epoch_facts import SuccessorReview
from test_testnet_adaptive_application import _MovingVenue, _exercise, _read
from test_ticket168_testnet_shared_admission import NOW


def test_expiry_aborts_even_if_last_checkpoint_repeats_and_reactions_pending():
    expiry = timedelta(minutes=5)
    policy = SimpleNamespace(transition_expiry=expiry)
    epoch = SimpleNamespace(configuration=SimpleNamespace(adaptation_policy=policy))
    plan = SimpleNamespace(proposals=[SimpleNamespace(grid_id="btc", epoch=epoch)])
    now = NOW
    app = SimpleNamespace(
        epoch_budget=object(), io=SimpleNamespace(clock=lambda: now), pending_reactions={"fill"}
    )
    auth = SimpleNamespace(confirmed_at=NOW, expires_at=DomainTime(NOW.value + timedelta(hours=3)))
    campaign = AdaptiveCampaign(app, plan, auth)
    campaign.pending = "btc"
    campaign.requested = campaign.last_cut = NOW
    result = SimpleNamespace(checkpoint=SimpleNamespace(cutoff=NOW))
    now = DomainTime(NOW.value + expiry - timedelta(milliseconds=1))
    assert campaign.advance(result, plan, auth, ()) == (plan, auth, ())
    now = DomainTime(NOW.value + expiry)
    with pytest.raises(CampaignBlocked, match="transition expired"):
        campaign.advance(result, plan, auth, ())
    assert campaign.pending == "btc" and app.pending_reactions == {"fill"}


def test_exhausted_successor_keeps_source_buy_before_begin(tmp_path):
    class Outside(_MovingVenue):
        def market(self, at):
            market = super().market(at)
            if 300 <= self.seconds < 325:
                market.best_bid_offer = replace(
                    market.best_bid_offer, bid_price="1559.00", ask_price="1559.01"
                )
            return market

    _, _, venue, status = _exercise(tmp_path, Outside, "1552")
    refusal = status["adaptation_refusal"]
    assert refusal["gate_reason"] == "range_exhausted"
    assert Decimal(refusal["bid"]) >= Decimal(refusal["upper"])
    assert next(t for op, t in venue.writes if op == "DELETE") >= 325
    assert len(venue.placement_params) == 2


def test_exhausted_successor_waits_for_new_cut_without_touching_other_grid(tmp_path, monkeypatch):
    evaluate = SuccessorReview.evaluate
    first = True

    def shift_once(review, epoch):
        nonlocal first
        if first:
            first = False
            shifted = replace(
                review.market.best_bid_offer, bid_price="1559.00", ask_price="1559.01"
            )
            review = replace(review, market=replace(review.market, best_bid_offer=shifted))
        return evaluate(review, epoch)

    monkeypatch.setattr(SuccessorReview, "evaluate", shift_once)
    profile, path, venue, status = _exercise(tmp_path, _MovingVenue, "1552", dual=True)
    history = status["adaptation_history"]
    assert [row["phase"] for row in history] == ["CANCELLING", "RECONCILED", "ACTIVE"]
    assert {row["grid_id"] for row in history} == {profile.grid_id}
    [refusal] = [
        row
        for line in (path / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if (row := json.loads(line))["type"] == "successor_range_hold"
    ]
    assert refusal["gate_reason"] == "range_exhausted"
    assert refusal["bid"] == "1559.00"
    assert history[0]["at"] < refusal["at"] < history[1]["at"]
    assert refusal["phase"] == "assessment"
    assert sorted(p["symbol"] for p in venue.placement_params) == ["BTCUSDT", "ETHUSDT", "ETHUSDT"]
    ledger = _read(path / "financial-terminal.json")
    assert not ledger["unexplained_native_differences"] and not ledger["unsettled_native_deltas"]


def test_maker_hold_after_assessment_rechecks_before_consuming_one_slot(tmp_path, monkeypatch):
    record = AdaptiveCampaign._record
    assessed = False

    def observe(self, grid, phase, at, **details):
        nonlocal assessed
        record(self, grid, phase, at, **details)
        if phase == "RECONCILED":
            assessed = True

    class Delayed(_MovingVenue):
        stop_after = 340

        def market(self, at):
            market = super().market(at)
            if assessed and self.seconds < 325:
                market.best_bid_offer = replace(
                    market.best_bid_offer, bid_price="1550.00", ask_price="1550.01"
                )
            return market

    monkeypatch.setattr(AdaptiveCampaign, "_record", observe)
    _, path, venue, status = _exercise(tmp_path, Delayed, "1552")
    start, stale, fresh, active = status["adaptation_history"]
    assert [row["phase"] for row in (start, stale, fresh, active)] == [
        "CANCELLING",
        "RECONCILED",
        "RECONCILED",
        "ACTIVE",
    ]
    assert stale["evidence_id"] != fresh["evidence_id"]
    assert stale["successor"] != fresh["successor"] == active["successor"]
    [budget] = tmp_path.glob("*.epochs.json")
    [reservation] = _read(budget)["reservations"]
    assert reservation["successor"] == active["successor"]
    assert [method for method, _ in venue.writes] == ["POST", "DELETE", "POST", "DELETE"]
    assert venue.writes[2][1] >= 325
    ledger = _read(path / "financial-terminal.json")
    assert not ledger["unexplained_native_differences"] and not ledger["unsettled_native_deltas"]


def test_activation_rechecks_peer_positions_sells_and_age_against_signed_assessment():
    current = SimpleNamespace(phase="RECONCILED", sell_ids=("paired",))
    positions = dict(btc=3, eth=4, execution_count=2, campaign_decision_sequence=8)
    prior = dict(cutoff=NOW.identity_payload(), source_positions=positions)
    working = dict(side="SELL", managed_order_id="paired", execution_state="VENUE_ACKNOWLEDGED")
    report = dict(source_positions=positions.copy())
    grid = dict(orders=[working])

    def preview(db, evidence, prior, *, reassessing):
        assert reassessing is True
        return report, grid, 2

    ctrl = SimpleNamespace(
        journal=SimpleNamespace(_transaction=nullcontext, _owned=current),
        maximum_age=timedelta(seconds=5),
        _prior=lambda db: (current, prior),
        _snapshot=preview,
    )
    at = DomainTime(NOW.value + ctrl.maximum_age)
    evidence = SimpleNamespace(cutoff=at)
    assert _activation_preflight(ctrl, evidence, at) is current
    late = DomainTime(at.value + timedelta(microseconds=1))
    assert _activation_preflight(ctrl, evidence, late) is None
    for key in positions:
        report["source_positions"][key] += 1
        assert _activation_preflight(ctrl, evidence, at) is None
        report["source_positions"][key] -= 1
    working["execution_state"] = "FILLED"
    assert _activation_preflight(ctrl, evidence, at) is None


def test_changed_close_or_public_generation_invalidates_assessment():
    fields = dict(symbol="ETHUSDT", interval="1m", generation_identity="g1", candles=(10, 11))
    original = SimpleNamespace(**fields)
    assert _same_window(SimpleNamespace(**fields, received_at=NOW), original)
    for change in (dict(candles=(11, 12)), dict(generation_identity="g2"), dict(symbol="BTCUSDT")):
        assert not _same_window(SimpleNamespace(**{**fields, **change}), original)
