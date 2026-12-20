"""Reopen a stopped or interrupted campaign for cancellation and reconciliation only."""

from pathlib import Path

from gridlab.runtime.testnet_campaign_application import CampaignApplication
from gridlab.runtime.testnet_campaign_control import recover_for_closeout


def reconcile_stopped_campaign(directory: Path, io, *, lock_root: Path | None = None) -> bool:
    return recover_for_closeout(
        directory, io, application_factory=CampaignApplication, lock_root=lock_root
    )
