from decimal import Decimal
from dataclasses import replace
import pytest

from gridlab.runtime.paper_campaign import PaperCampaign, preview_campaign
from gridlab.runtime.paper_campaign_account import PaperCampaignAccount
from gridlab.runtime.paper_campaign_control import PaperCampaignPhase
from test_ticket181_plan import warmup
from test_ticket181_preflight import BUDGET, NOW, grid


def preview(count):
    grids = tuple(grid(base, "100") for base in ("BTC", "ETH", "BNB", "SOL", "XRP")[:count])
    return preview_campaign(
        "paper-test",
        grids,
        tuple(warmup(g.symbol, Decimal(i)) for i, g in enumerate(grids, 1)),
        BUDGET,
        NOW,
        60000,
    )


@pytest.mark.parametrize("count", [1, 2, 5])
def test_atomic_activation_stale_grid_stop_and_restart(tmp_path, count):
    request = preview(count)
    path = tmp_path / "paper.db"
    with pytest.raises(ValueError, match="confirmation"):
        PaperCampaign.start(path, request, "wrong", NOW, 0)
    assert not path.exists()
    campaign = PaperCampaign.start(path, request, request.digest, NOW, 0)
    assert campaign.account.holdings() == {"USDT": Decimal("500")}
    for plan in request.plans:
        campaign.observe(plan.symbol, plan.generation_identity, 1, False, 1)
    assert campaign.control.can_dispatch("BTCUSDT", 1)
    if count > 1:
        campaign.observe("ETHUSDT", "generation-ETHUSDT", 4000, False, 4000)
        assert not campaign.control.can_dispatch("BTCUSDT", 4000)
        assert campaign.control.can_dispatch("ETHUSDT", 4000)
    campaign.stop(4010, "BTCUSDT")
    assert not campaign.control.can_dispatch("BTCUSDT", 4010)
    campaign.stop(4011)
    recovered = PaperCampaign.recover(path, request)
    assert recovered.control.phase is PaperCampaignPhase.STOPPED
    assert recovered.account.holdings() == {"USDT": Decimal("500")}
    with pytest.raises(ValueError, match="frozen"):
        campaign.observe("BTCUSDT", "generation-BTCUSDT", 4020, False, 4020)


def test_frozen_restart_without_stop(tmp_path):
    request = preview(2)
    path = tmp_path / "paper.db"
    campaign = PaperCampaign.start(path, request, request.digest, NOW, 0)
    campaign.observe("BTCUSDT", "generation-BTCUSDT", 10, False, 10)
    restored = PaperCampaign.recover(path, request)
    assert restored.control.phase is PaperCampaignPhase.FROZEN
    assert not restored.control.can_dispatch("BTCUSDT", 11)
    assert isinstance(restored.account, PaperCampaignAccount)


def test_forged_preflight_refused_before_database_creation(tmp_path):
    request = preview(2)
    forged = replace(request, preflight=replace(request.preflight, capital=Decimal("999")))
    path = tmp_path / "forged.db"
    with pytest.raises(ValueError, match="canonical preflight"):
        PaperCampaign.start(path, forged, forged.digest, NOW, 0)
    assert not path.exists()


def test_reconciled_flat_restart_fences_old_writer_and_requires_new_data(tmp_path):
    request = preview(2)
    path = tmp_path / "restart.db"
    old = PaperCampaign.start(path, request, request.digest, NOW, 0)
    old.observe("BTCUSDT", "generation-BTCUSDT", 1, False, 1)
    restored = PaperCampaign.recover(path, request)
    restored.continue_flat(2, confirmation=request.digest)
    assert not restored.control.can_dispatch("BTCUSDT", 2)
    with pytest.raises(ValueError, match="stale Paper writer"):
        old.observe("BTCUSDT", "generation-BTCUSDT", 3, False, 3)
    restored.observe("BTCUSDT", "generation-BTCUSDT", 3, False, 3)
    restored.resume("BTCUSDT", 3, confirmed=True)
    assert restored.control.can_dispatch("BTCUSDT", 3)
    assert not restored.control.can_dispatch("ETHUSDT", 3)


def test_failed_checkpoint_freezes_and_replays_last_committed_state(tmp_path, monkeypatch):
    request = preview(1)
    path = tmp_path / "crash.db"
    campaign = PaperCampaign.start(path, request, request.digest, NOW, 0)

    def full(*_):
        raise OSError("disk full")

    monkeypatch.setattr(campaign, "_save", full)
    with pytest.raises(OSError):
        campaign.observe("BTCUSDT", "generation-BTCUSDT", 1, False, 1)
    assert campaign.control.phase is PaperCampaignPhase.FROZEN
    assert PaperCampaign.recover(path, request).control.last_clock_ms == 0


def test_stopped_grid_refuses_acceptance_before_simulator_effects(tmp_path):
    request = preview(1)
    campaign = PaperCampaign.start(tmp_path / "stop.db", request, request.digest, NOW, 0)
    campaign.observe("BTCUSDT", "generation-BTCUSDT", 1, False, 1)
    campaign.stop(2)
    with pytest.raises(ValueError, match="dispatch inhibited"):
        campaign.accept_initial(
            "BTCUSDT", inputs=None, cause=None, command=None, accepted=None, snapshot=None, now_ms=3
        )
    assert campaign.account.holdings() == {"USDT": Decimal("500")}
