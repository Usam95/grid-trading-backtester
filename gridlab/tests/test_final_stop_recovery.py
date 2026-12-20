"""Rehearse only STOP recovery with a dual-grid fixture and synthetic custody."""

from decimal import Decimal
import json

import pytest

from gridlab.runtime.testnet_campaign_application import CampaignApplication, CampaignBlocked
from gridlab.runtime.testnet_campaign_control import recover_for_closeout
from test_testnet_adaptive_application import _MovingVenue, _exercise, _read
from test_testnet_epoch_closeout_recovery import InterruptedOwner


def test_dual_recovery_preserves_custody_and_retries_failed_backup(tmp_path, monkeypatch):
    class EarlyStop(_MovingVenue):
        stop_after = 8

    venues = []

    def interrupt(app, *args):
        venues.append(app.io)
        raise InterruptedOwner

    with monkeypatch.context() as patch:
        patch.setattr(CampaignApplication, "closeout", interrupt)
        with pytest.raises(InterruptedOwner):
            _exercise(tmp_path, EarlyStop, "1552", dual=True)

    [venue] = venues
    directory = venue.directory
    original = list(venue.placement_params)
    assert len(original) == 2
    # The fixture runs ordinary dual admission. Exercise the private recovery
    # branch with matching stopped fixture metadata, never a real marker.
    opening = _read(directory / "opening.json")
    authority = tmp_path / (opening["account_owner"] + ".json")
    status = _read(directory / "status.json")
    retained = dict(
        outside_new_grids=True,
        order_authority=False,
        trade_cursors=opening["opening_trade_cursors"],
        inventory_lots=[dict(asset="ETH", inventory="0.0072")],
    )
    opening["stage"] = "t07final"
    opening["protected_quote_usdt"] = opening["manifest"]["unallocated_quote"]["value"]
    status["retained_custody"] = retained
    active = dict(_read(authority), stage="t07final")
    for path, payload in (
        (directory / "opening.json", opening),
        (directory / "status.json", status),
        (directory / "retained-custody.json", retained),
        (authority, active),
    ):
        path.write_text(json.dumps(payload), encoding="utf-8")
    frozen = directory / "frozen-unresolved"
    frozen.mkdir()
    before = (directory / "status.json").read_bytes()
    (frozen / "status.json").write_bytes(before)

    def recover():
        venue.seconds += 1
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

    def collision(app):
        raise OSError("backup collision")

    with monkeypatch.context() as patch:
        patch.setattr(CampaignApplication, "backup", collision)
        with pytest.raises(OSError, match="backup collision"):
            recover()
    assert _read(authority) == active
    assert (frozen / "status.json").read_bytes() == before
    failed_ledger = (directory / "financial-terminal.json").read_bytes()
    assert recover()
    marker = _read(authority)
    assert marker["active"] is marker["qualified"] is marker["readiness_passed"] is False
    assert marker["retained_custody"] == retained
    assert marker["duration_seconds"] == 10_800
    assert marker["evidence_directory"] == str(directory.resolve())
    expected = Decimal(opening["protected_quote_usdt"]) + sum(
        Decimal(g["allocated_quote"]["value"]) for g in opening["manifest"]["grids"]
    )
    assert Decimal(marker["minimum_unallocated_quote"]) == expected
    assert venue.placement_params == original
    assert all(o["status"] == "CANCELED" for o in venue.orders.values())
    assert (frozen / "status.json").read_bytes() == before
    assert any(
        p.read_bytes() == failed_ledger for p in (directory / "stop-recovery-history").glob("*")
    )
    assert _read(directory / "status.json")["reason"] == "recovered_stop"
    with pytest.raises(CampaignBlocked, match="no pending closeout"):
        recover()
