import pytest

from gridlab.runtime.paper_campaign_control import (
    PaperCampaignControl,
    PaperCampaignPhase,
    PaperGridControl,
)


def campaign():
    return PaperCampaignControl(
        {s: PaperGridControl(s, f"generation-{s}") for s in ("BTCUSDT", "ETHUSDT")},
        duration_ms=10_000,
    )


def observe(c, symbol, time, quiet=False):
    c.observe(symbol, f"generation-{symbol}", time, quiet=quiet, now_ms=time)


def test_freshness_silence_quiet_and_expiry_coverage():
    c = campaign()
    c.start(0, confirmed=True, preflight_passed=True)
    observe(c, "BTCUSDT", 100)
    observe(c, "ETHUSDT", 100, quiet=True)
    assert c.can_dispatch("BTCUSDT", 3100)
    assert not c.can_dispatch("BTCUSDT", 3101)
    assert not c.can_dispatch("ETHUSDT", 3101)
    c.pause("BTCUSDT", 4000)
    assert c.coverage_totals("BTCUSDT", 6000) == {
        "active_ms": 3001,
        "paused_ms": 2000,
        "unready_ms": 999,
    }
    observe(c, "BTCUSDT", 6000)
    c.resume("BTCUSDT", 6000, confirmed=True)
    assert c.coverage_totals("BTCUSDT", 12000) == {
        "active_ms": 6002,
        "paused_ms": 2000,
        "unready_ms": 1998,
    }
    assert c.coverage_totals("ETHUSDT", 12000)["unready_ms"] == 10000
    assert c.phase is PaperCampaignPhase.EXPIRED
    assert not c.can_dispatch("BTCUSDT", 12000)


def test_incident_stop_and_frozen_restore():
    c = campaign()
    c.start(0, confirmed=True, preflight_passed=True)
    for symbol in c.grids:
        observe(c, symbol, 100)
    c.incident(100, "ETHUSDT")
    assert c.coverage("ETHUSDT", 100) == "paused"
    assert c.can_dispatch("BTCUSDT", 100)
    c.stop_grid("ETHUSDT", 100)
    c = PaperCampaignControl.restore(c.checkpoint())
    assert not c.can_dispatch("BTCUSDT", 100)
    with pytest.raises(ValueError):
        c.continue_after_reconciliation(200, confirmed=True, reconciled=False)
    c.continue_after_reconciliation(200, confirmed=True, reconciled=True)
    observe(c, "BTCUSDT", 200)
    c.resume("BTCUSDT", 200, confirmed=True)
    assert c.can_dispatch("BTCUSDT", 200)
    assert not c.can_dispatch("ETHUSDT", 200)
    c.stop_account(201)
    restored = PaperCampaignControl.restore(c.checkpoint())
    assert restored.phase is PaperCampaignPhase.STOPPED
    assert not restored.can_dispatch("BTCUSDT", 201)
    with pytest.raises(ValueError):
        restored.continue_after_reconciliation(202, confirmed=True, reconciled=True)


def test_invalid_inputs_and_rollback_fail_closed():
    with pytest.raises(ValueError):
        PaperCampaignControl({"BTC": PaperGridControl("BTC", "g")}, True)
    c = campaign()
    with pytest.raises(ValueError):
        c.start(0, confirmed=1, preflight_passed=True)
    c.start(0, confirmed=True, preflight_passed=True)
    with pytest.raises(ValueError):
        c.observe("BTCUSDT", "generation-BTCUSDT", 100, quiet=False, now_ms=99)
    with pytest.raises(ValueError):
        c.observe("BTCUSDT", "generation-BTCUSDT", 100, quiet=0, now_ms=100)
    observe(c, "BTCUSDT", 100)
    with pytest.raises(ValueError):
        c.can_dispatch("BTCUSDT", 99)
    assert c.phase is PaperCampaignPhase.FROZEN
    assert not c.can_dispatch("BTCUSDT", 100)
    with pytest.raises(ValueError):
        PaperCampaignControl.restore({"version": True})


def test_stop_before_start_and_account_incident():
    c = campaign()
    c.stop_grid("BTCUSDT", 0)
    with pytest.raises(ValueError):
        c.start(0, confirmed=True, preflight_passed=True)
    c = campaign()
    c.stop_account(0)
    with pytest.raises(ValueError):
        c.start(0, confirmed=True, preflight_passed=True)
    c = campaign()
    c.start(5, confirmed=True, preflight_passed=True)
    c.incident(10)
    assert all(c.coverage(s, 10) == "paused" for s in c.grids)
    with pytest.raises(ValueError):
        c.continue_after_reconciliation(10005, confirmed=True, reconciled=True)
