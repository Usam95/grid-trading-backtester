"""R41 credential redaction and fail-closed account/generation hygiene."""

from __future__ import annotations

import gzip
import json
import sqlite3
from contextlib import nullcontext
from dataclasses import replace

import pytest

from gridlab.runtime.testnet_campaign_application import (
    CampaignApplication,
    CampaignBlocked,
    _account_owner,
    run_campaign,
)
from gridlab.runtime.testnet_campaign_control import recover_for_closeout
from test_testnet_campaign_application import (
    FixtureVenue,
    _account,
    _manifest,
)
from test_ticket168_testnet_shared_admission import _quote


def _artifact_payloads(directory):
    """Return raw, decompressed, and SQLite logical artifact content."""
    payloads = []
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        payloads.append((str(path.relative_to(directory)), raw))
        if path.suffix == ".gz":
            with gzip.open(path, "rb") as stream:
                payloads.append((str(path.relative_to(directory)) + " (gzip body)", stream.read()))
        if path.suffix in {".sqlite", ".sqlite3", ".db"}:
            with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as connection:
                payloads.append((str(path.relative_to(directory)) + " (SQLite dump)",
                                 "\n".join(connection.iterdump()).encode("utf-8")))
    return payloads


def _run_hygiene_campaign(directory, tmp_path):
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2,
                principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    venue = FixtureVenue(manifest, directory)

    class AuditedCloseout(CampaignApplication):
        def closeout(self, routes, reason):
            before = (directory / "authorization.json").read_bytes()
            result = super().closeout(routes, reason)
            assert (directory / "authorization.json").read_bytes() == before
            return result

    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="hygiene-campaign",
        directory=directory, seconds=2, source_revision="1" * 40, io=venue,
        power_guard=nullcontext(), lock_root=tmp_path / "authority",
        application_factory=lambda *args: AuditedCloseout(
            *args, monotonic=lambda: venue.seconds, sleep=venue.sleep,
        ),
    )
    return venue


def test_fixture_campaign_redacts_credentials_from_every_artifact_and_closeout_preserves_authority(tmp_path):
    directory = tmp_path / "campaign"
    venue = _run_hygiene_campaign(directory, tmp_path)
    assert len(venue.placement_params) > 0
    payloads = _artifact_payloads(directory)
    assert any(".sqlite3.gz" in name for name, _ in payloads)
    assert any(name.endswith("financial-terminal.json") for name, _ in payloads)
    for name, payload in payloads:
        assert b"fixture-key" not in payload, f"credential key leaked in {name}"
        assert b"fixture-secret" not in payload, f"credential secret leaked in {name}"
    status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "STOPPED" and status["order_authority"] is False


@pytest.mark.parametrize("identity_change", ["generation", "account"])
def test_stop_recovery_rejects_changed_generation_or_account_before_any_placement(tmp_path, identity_change):
    directory = tmp_path / "campaign"
    venue = _run_hygiene_campaign(directory, tmp_path)
    placement_count = len(venue.placement_params)
    owner = _account_owner(venue.account_evidence)
    marker = tmp_path / "authority" / f"{owner}.json"
    marker.write_text(json.dumps({
        "active": True, "campaign_id": "hygiene-campaign", "stage": "stage-a",
    }), encoding="utf-8")
    if identity_change == "generation":
        venue.generation = replace(venue.generation, key_vault_version="changed-vault-version")
        expected = "original campaign credential generation"
    else:
        venue.account_evidence = _account(uid=72)
        expected = "original authenticated account"
    with pytest.raises(CampaignBlocked, match=expected):
        recover_for_closeout(
            directory, venue,
            application_factory=lambda *args: CampaignApplication(
                *args, monotonic=lambda: venue.seconds, sleep=venue.sleep,
            ),
            lock_root=tmp_path / "authority",
        )
    assert len(venue.placement_params) == placement_count
