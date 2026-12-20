"""Publish a disposable five-grid checkpoint for the Operations browser test."""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "gridlab" / "src"), str(ROOT / "gridlab" / "tests")]

from gridlab.runtime.contracts import TestnetAssetBalance  # noqa: E402
from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore  # noqa: E402
from gridlab.runtime.testnet_report_checkpoint import read_testnet_report_checkpoint  # noqa: E402
from gridlab.runtime.testnet_report_spool import TestnetReportSpool  # noqa: E402
from test_ticket168_testnet_shared_admission import NOW, _manifest, _open_store, _profile, _proposals, _quote, _submit  # noqa: E402
from test_ticket169_testnet_campaign_settlement import _account_state, _execution, _n  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    options = parser.parse_args()
    directory = options.directory
    directory.mkdir(parents=True, exist_ok=True)
    manifest = _manifest()
    manifest = replace(
        manifest, total_quote=_quote("330"),
        grids=(*manifest.grids, *(
            _profile(
                grid_id=f"{asset.lower()}-grid", symbol=f"{asset}USDT",
                allocation_id=f"allocation-{asset.lower()}", allocated="60",
                principal="10", fee_reserve="1", local_cap="18",
            )
            for asset in ("SOL", "ADA", "XRP")
        )),
    )
    database = directory / "disposable-campaign.sqlite3"
    manifest, admission = _open_store(database, manifest)
    proposals = _proposals(manifest, admission)
    accepted = _submit(admission, proposals, "eth-a")
    refused = _submit(admission, proposals, "btc-b")
    assert accepted.admitted and refused.reason == "shared_open_buy_cap_exceeded"
    settlement = SQLiteTestnetCampaignSettlementStore(database)
    owner = settlement.order_owner(accepted.command.command_id)
    execution = _execution(
        owner, proposals["eth-a"][1], trade_id=51, quantity=Decimal("0.001"),
        fee_asset="ETH", fee="0.000001", venue_order_id="123",
    )
    assert settlement.settle_execution(execution, recorded_at=NOW).status == "APPLIED"
    balances = (
        TestnetAssetBalance(asset="USDT", free=_n(format(330 - execution.last_quote_quantity.decimal, "f")), locked=_n("0")),
        TestnetAssetBalance(asset="ETH", free=_n("0.000999"), locked=_n("0")),
    )
    checkpoint = read_testnet_report_checkpoint(
        database, observation=_account_state(owner, balances), cutoff=NOW,
        source_revision="controlled-ticket172-browser-fixture", source_coverage_complete=True,
    )
    TestnetReportSpool(directory / "spool").publish(checkpoint.to_payload(), published_at=NOW)
    print(f"GRIDLAB_TESTNET_REPORT_ACCOUNT_ID={manifest.logical_account_id}")
    print(f"GRIDLAB_TESTNET_REPORT_ACCOUNT_SCOPE_ID={owner.account_scope_id}")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    main()
