"""UTC account transition limit across independent Testnet campaign journals."""

from datetime import datetime, timedelta, timezone
import json

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_campaign_control import CampaignBlocked
from gridlab.runtime.testnet_epoch_budget import AccountEpochBudget


def _at(seconds):
    return DomainTime(datetime(2026, 12, 12, tzinfo=timezone.utc) + timedelta(seconds=seconds))


def test_unknown_history_waits_until_utc_rollover_and_cooldown(tmp_path):
    authority = tmp_path / "owner.json"
    authority.write_text('{"active": false}', encoding="utf-8")
    budget = AccountEpochBudget(authority, _at(-4500))
    for instant in (-300, 0, 119):
        assert not budget.available(_at(instant))
        with pytest.raises(CampaignBlocked):
            budget.reserve("a", "initial", "next", _at(instant))
    assert AccountEpochBudget(authority, _at(120)).available(_at(120))


def test_crash_consumes_slot_across_campaigns_and_symbols(tmp_path):
    authority = tmp_path / "owner.json"
    first = AccountEpochBudget(authority, _at(-172800))
    first.reserve("eth-run", "eth-old", "eth-new", _at(-301))
    # Process lost before ACTIVE, no successful placement or terminal report.
    second = AccountEpochBudget(authority, _at(-181))
    second.reserve("btc-run", "btc-old", "btc-new", _at(-30))
    third = AccountEpochBudget(authority, _at(-10))
    assert third.count == 2
    assert not third.available(_at(-1))
    assert not third.available(_at(89))
    with pytest.raises(CampaignBlocked):
        second.check_activation_day(_at(0))
    third.reserve("other", "x", "y", _at(90))
    assert third.count == 1
    third.reserve("other", "y", "z", _at(210))
    with pytest.raises(CampaignBlocked):
        AccountEpochBudget(authority, _at(205))


def test_testnet_twelve_reservations_replay_without_reset_or_cooldown_bypass(tmp_path):
    authority = tmp_path / "owner.json"
    budget = AccountEpochBudget(authority, _at(-86400))
    for slot in range(12):
        instant = 120 * (slot + 1)
        if slot:
            budget = AccountEpochBudget(authority, _at(instant - 1))
            assert budget.count == slot
            assert not budget.available(_at(instant - 1))
        budget.reserve(f"run-{slot}", f"old-{slot}", f"new-{slot}", _at(instant))
    original = budget.path.read_bytes()
    reopened = AccountEpochBudget(authority, _at(1560))
    assert reopened.count == 12
    with pytest.raises(CampaignBlocked, match="budget unavailable"):
        reopened.reserve("thirteenth", "a", "b", _at(1560))
    assert reopened.path.read_bytes() == original
    reopened.reserve("tomorrow", "a", "b", _at(86400))
    assert reopened.count == 1
    assert len(AccountEpochBudget(authority, _at(86400)).records) == 13


def test_missing_changed_or_replayed_evidence_cannot_restore_capacity(tmp_path):
    authority = tmp_path / "owner.json"
    budget = AccountEpochBudget(authority, _at(-86400))
    budget.reserve("one", "a", "b", _at(200))
    with pytest.raises(CampaignBlocked):
        budget.reserve("two", "a", "b", _at(500))
    data = json.loads(budget.path.read_text(encoding="utf-8"))
    data["reservations"] = []
    budget.path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CampaignBlocked):
        budget.reserve("two", "b", "c", _at(500))
    with pytest.raises(CampaignBlocked):
        AccountEpochBudget(authority, _at(500))
    budget.path.rename(tmp_path / "lost.json")
    assert not AccountEpochBudget(authority, _at(500)).available(_at(500))


def test_unmigrated_preview_preserves_prior_authority(tmp_path, monkeypatch):
    import test_testnet_adaptive_application as fixture

    previous = fixture._prior_authority
    expected = {}

    def untracked(root, venue):
        assert root == tmp_path
        previous(root, venue)
        marker = root / (fixture._account_owner(venue.account_evidence) + ".json")
        marker.with_suffix(".epochs.json").rename(root / "absent-fixture-budget.json")
        expected[marker] = marker.read_bytes()

    monkeypatch.setattr(fixture, "_prior_authority", untracked)
    with pytest.raises(CampaignBlocked, match="transition budget unavailable"):
        fixture._exercise(tmp_path, fixture._MovingVenue, "1552")
    [(marker, prior)] = expected.items()
    assert marker.read_bytes() == prior
    assert fixture._read(marker.with_suffix(".epochs.json"))["reservations"] == []
    assert fixture._read(tmp_path / "t07" / "status.json")["state"] == "PREVIEW_REFUSED"
    assert not (tmp_path / "t07" / "authorization.json").exists()
