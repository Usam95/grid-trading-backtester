"""Exercise the actual failed rehearsal without exchange access or marker changes."""

import json
import os
from pathlib import Path
import shutil
import pytest
from gridlab.runtime.testnet_campaign_application import _require_previous_stage, CampaignBlocked


def test_only_authenticated_flat_attempt_can_repeat_same_stage(tmp_path):
    base = os.environ.get("GRIDLAB_T07_FLAT_RETRY")
    if not base:
        pytest.skip("requires a closed failed adaptive rehearsal")
    src = Path(base)
    original = src.parent / "private-t07auto3-eth-20261215"
    failed = tmp_path / "failed"
    failed.mkdir()
    for name in (
        "opening.json",
        "financial-terminal.json",
        "status.json",
        "readiness.json",
        "readiness.terminal.json",
        "campaign.sqlite3",
        "events.jsonl",
    ):
        shutil.copyfile(src / name, failed / name)
    opening = json.loads((failed / "opening.json").read_bytes())
    marker = tmp_path / "authority.json"
    previous = dict(
        stage="t07auto4",
        active=False,
        qualified=False,
        readiness_passed=False,
        duration_seconds=1800,
        campaign_id=opening["campaign_id"],
        evidence_directory=str(failed),
    )
    marker.write_text(json.dumps(previous))

    def verify():
        return _require_previous_stage(
            "t07auto4", marker, retry=(original, failed), owner=opening["account_owner"]
        )

    proof = verify()
    assert proof["exit_cursor"] == 221473 and len(proof["observed_account_balances"]) == 550
    for changes in (
        dict(active=True),
        dict(qualified=True),
        dict(campaign_id="unrelated"),
        dict(stage="t06"),
    ):
        marker.write_text(json.dumps(previous | changes))
        with pytest.raises(CampaignBlocked):
            verify()
    marker.write_text(json.dumps(previous))
    for name in (
        "financial-terminal.json",
        "status.json",
        "campaign.sqlite3",
        "readiness.terminal.json",
    ):
        path = failed / name
        data = path.read_bytes()
        path.write_bytes(data + b" ")
        with pytest.raises(CampaignBlocked):
            verify()
        path.write_bytes(data)
