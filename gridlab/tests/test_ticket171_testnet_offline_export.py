from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from gridlab.accounting.allocation import ValuationObservation
from gridlab.canonical.events import DomainTime
from gridlab.runtime.contracts import TestnetAssetBalance as AssetBalance
from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore
from gridlab.runtime.testnet_report_checkpoint import TestnetReportMark, read_testnet_report_checkpoint
from gridlab.runtime.testnet_report_spool import TestnetReportReader, TestnetReportSpool
from test_ticket168_testnet_shared_admission import NOW, _open_store, _proposals, _submit
from test_ticket169_testnet_campaign_settlement import _account_state, _execution, _n


def test_offline_export_rebuilds_real_admission_fill_and_refusal(tmp_path: Path) -> None:
    database = tmp_path / "campaign.sqlite3"
    manifest, admission = _open_store(database)
    settlement = SQLiteTestnetCampaignSettlementStore(database)
    proposals = _proposals(manifest, admission)
    admitted = _submit(admission, proposals, "eth-a")
    refused = _submit(admission, proposals, "btc-b")
    assert admitted.admitted and refused.reason == "shared_open_buy_cap_exceeded"
    owner = settlement.order_owner(admitted.command.command_id)

    def report(balances, **valuation):
        state = _account_state(
            owner,
            tuple(AssetBalance(asset=asset, free=_n(value), locked=_n("0")) for asset, value in balances.items()),
        )
        return read_testnet_report_checkpoint(
            database, observation=state, cutoff=NOW, source_revision="controlled-ticket171-build",
            source_coverage_complete=True,
            **valuation,
        ).to_payload()

    first = report({"USDT": "150"})
    spool_path = tmp_path / "spool"
    spool = TestnetReportSpool(spool_path, max_batches=1)
    reader = TestnetReportReader(
        spool_path, tmp_path / "reader", account_id=manifest.logical_account_id,
        account_scope_id=owner.account_scope_id,
    )
    assert spool.publish(first).sequence == 1
    assert reader.scan().last_good_payload == first

    fill = _execution(
        owner, proposals["eth-a"][1], trade_id=51, quantity=Decimal("0.001"),
        fee_asset="ETH", fee="0.000001", venue_order_id="123",
    )
    assert settlement.settle_execution(fill, recorded_at=NOW).status == "APPLIED"
    second = report({
        "ETH": "0.000999", "USDT": format(150 - fill.last_quote_quantity.decimal, "f"),
    })
    with pytest.raises(ValueError, match="spool capacity"):
        spool.publish(second)
    assert reader.last_good_payload() == first

    recovered_sink = TestnetReportSpool(spool_path, max_batches=2)
    assert recovered_sink.publish(second).sequence == 2
    incremental = reader.scan()
    assert incremental.accepted == (second,)
    fresh = TestnetReportReader(
        spool_path, tmp_path / "fresh-reader", account_id=manifest.logical_account_id,
        account_scope_id=owner.account_scope_id,
    ).scan()
    assert fresh.accepted == (first, second)
    assert fresh.last_good_payload == incremental.last_good_payload
    assert second["executions"][0]["execution_identity"] == fill.execution_identity
    assert second["canonical_account_balances"]["ETH"] == "0.000999"
    assert second["outside_account_balances"] == {"USDT": "15"}
    assert [item["admitted"] for item in second["admission_decisions"]] == [True, False]
    assert len(second["epoch_configurations"]) == 2
    eth_epoch = next(item for item in second["epoch_configurations"] if item["allocation_id"] == owner.allocation_id)
    assert eth_epoch["configuration_id"] == proposals["eth-a"][0].strategy_configuration.configuration_id
    assert eth_epoch["configuration"]["fixed_quote_principal"]["value"] == "10.00"
    assert second["valuation"]["missing_assets"] == ["ETH"]
    assert second["valuation"]["missing_fee_conversion_execution_ids"] == [fill.execution_identity]

    rate = ValuationObservation.create("ETH", "USDT", "1500", "1490")
    current = TestnetReportMark(rate, NOW, NOW, "controlled-mark-observation")
    stale = TestnetReportMark(
        rate, DomainTime(NOW.value - timedelta(minutes=3)), NOW, "controlled-stale-mark-observation",
    )
    valued = report(
        second["observed_account_balances"],
        market_marks=(current,), fee_conversion_marks={fill.execution_identity: current},
    )
    assert valued["valuation"]["complete"] and valued["valuation"]["fee_conversion_complete"]
    assert valued["valuation"]["account_current_equity_quote"] == "149.5485"
    assert valued["valuation"]["equity_change_net_of_flows_quote"] == "-0.4515"
    assert valued["executions"][0]["fee_value_quote"] == "0.0015"
    stale_market = report(
        second["observed_account_balances"],
        market_marks=(stale,), fee_conversion_marks={fill.execution_identity: current},
    )
    assert not stale_market["valuation"]["complete"] and stale_market["valuation"]["fee_conversion_complete"]
    assert stale_market["valuation"]["account_current_equity_quote"] is None
