"""Direct behavioral checks for remaining finance and recovery criteria."""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from decimal import Decimal
from threading import Barrier

import pytest

from gridlab.accounting.allocation import Account
from gridlab.runtime.market_data import BestBidOffer
from gridlab.runtime.testnet_campaign_application import _maker_would_cross
from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore
from gridlab.runtime.testnet_report_liveness import (
    TestnetBackupError,
    capture_testnet_local_backup,
    verify_testnet_backup_for_restore,
)
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore, _sum_active_buy_reservations
from test_testnet_campaign_application import (
    CampaignApplication,
    FixtureVenue,
    _account,
    _account_owner,
    _manifest as _campaign_manifest,
    _quote as _campaign_quote,
    run_campaign,
)
from test_ticket168_testnet_shared_admission import (
    NOW,
    _manifest,
    _open_store,
    _proposals,
    _submit,
)
from test_ticket169_testnet_campaign_settlement import _execution
from test_ticket169_testnet_paired_admission import _setup as _paired_setup


def test_paired_sell_completes_origin_lot_once_and_creates_one_replacement_buy(tmp_path):
    store, proposal, request, buy_execution, safety, sell_command, preview, authorization, proof, _ = _paired_setup(tmp_path)
    path = tmp_path / "paired.sqlite3"
    admitted = store.admit_paired_sell(
        proposal, request, buy_execution, safety, sell_command, preview, authorization, proof,
        campaign_id="ticket169-campaign", account_generation_id="sha256:" + "a" * 64,
        idempotency_key="finance:paired-sell", admitted_at=NOW,
    )
    assert admitted.admitted and sell_command.side == "SELL"

    settlement = SQLiteTestnetCampaignSettlementStore(path)
    owner = settlement.bind_venue_order(sell_command.command_id, "venue-sell-501", bound_at=NOW)
    before = SQLiteTestnetAdmissionStore(path).allocation_projection(
        "ticket169-campaign", owner.generation_id, owner.grid_id,
    )
    sell_fill = _execution(
        owner, sell_command.exact_order_intent, trade_id=501,
        quantity=sell_command.quantity.decimal, fee_asset="USDT", fee="0.01",
        venue_order_id="venue-sell-501",
    )
    assert settlement.settle_execution(sell_fill, recorded_at=NOW).status == "APPLIED"
    reopened_settlement = SQLiteTestnetCampaignSettlementStore(path)
    assert reopened_settlement.settle_execution(sell_fill, recorded_at=NOW).status == "DUPLICATE"
    after = SQLiteTestnetAdmissionStore(path).allocation_projection(
        "ticket169-campaign", owner.generation_id, owner.grid_id,
    )

    assert len(after.completed_cycles) == 1
    cycle = after.completed_cycles[0]
    source_pair = next(item for item in before.pair_obligations if item.obligation_id == cycle.pair_obligation_id)
    assert cycle.lot_id == source_pair.lot_id
    assert source_pair.origin_order_id == buy_execution.managed_order_id
    assert after.balance("ETH", Account.INVENTORY) == 0
    assert len([item for item in after.managed_orders if item.side == "BUY"]) == 2
    assert len([item for item in after.managed_orders if item.side == "SELL"]) == 1
    assert after.completed_cycles[0] == cycle
    pending_sells = [item for item in SQLiteTestnetAdmissionStore(path).pending_commands() if item.side == "SELL"]
    assert [item.command_id for item in pending_sells] == [sell_command.command_id]


def test_partial_mixed_fees_conserve_native_assets_and_preserve_remaining_reservations(tmp_path):
    path = tmp_path / "mixed-fees.sqlite3"
    manifest, admission = _open_store(path, _manifest(shared_cap="30"))
    proposals = _proposals(manifest, admission)
    admitted = _submit(admission, proposals, "eth-a")
    settlement = SQLiteTestnetCampaignSettlementStore(path)
    owner = settlement.order_owner(admitted.command.command_id)
    intent = proposals["eth-a"][1]
    initial = admission.allocation_projection("campaign-v1", "generation-v1", "eth-a")
    owned_buckets = (Account.AVAILABLE, Account.INVENTORY, Account.RESERVED, Account.RETAINED)
    start_eth = sum((initial.balance("ETH", bucket) for bucket in owned_buckets), Decimal(0))
    start_quote = sum((initial.balance("USDT", bucket) for bucket in owned_buckets), Decimal(0))
    first = _execution(
        owner, intent, trade_id=6101, quantity=Decimal("0.001"), fee_asset="ETH", fee="0.00001",
    )
    second = replace(
        first, trade_id=6102, commission_asset="USDT",
        commission_quantity=type(first.commission_quantity).parse("0.01", kind="native_asset_quantity"),
        source_event_identity="sha256:" + "6" * 64,
        source_payload_sha256="sha256:" + "7" * 64,
    )
    assert settlement.settle_execution(first, recorded_at=NOW).status == "APPLIED"
    after_first = SQLiteTestnetAdmissionStore(path).allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert after_first.balance("ETH", Account.INVENTORY) == Decimal("0.00099")
    assert after_first.balance("USDT", Account.RESERVED) < initial.balance("USDT", Account.RESERVED)
    assert settlement.settle_execution(second, recorded_at=NOW).status == "APPLIED"

    reopened = SQLiteTestnetCampaignSettlementStore(path)
    projection = SQLiteTestnetAdmissionStore(path).allocation_projection("campaign-v1", "generation-v1", "eth-a")
    final_eth = sum((projection.balance("ETH", bucket) for bucket in owned_buckets), Decimal(0))
    final_quote = sum((projection.balance("USDT", bucket) for bucket in owned_buckets), Decimal(0))
    assert len(projection.fills) == 2
    assert final_eth - start_eth == Decimal("0.00199")
    assert final_quote - start_quote == -first.last_quote_quantity.decimal - second.last_quote_quantity.decimal - Decimal("0.01")
    assert reopened.proven_execution(first.execution_identity) is not None
    assert reopened.proven_execution(second.execution_identity) is not None
    assert projection.balance("USDT", Account.RESERVED) > 0


@pytest.mark.parametrize(
    ("side", "price", "bid", "ask", "crosses"),
    [
        ("BUY", "100", "99", "100", True),
        ("BUY", "99.99", "99", "100", False),
        ("BUY", "100.01", "99", "100", True),
        ("SELL", "99", "99", "100", True),
        ("SELL", "99.01", "99", "100", False),
        ("SELL", "98.99", "99", "100", True),
    ],
)
def test_maker_equality_crossing_and_passive_book_edges(side, price, bid, ask, crosses):
    quote = BestBidOffer(
        "market-bbo/v1", "offline-maker-edge", 1, "ETHUSDT", NOW, NOW,
        bid, "1", ask, "1",
    )
    assert _maker_would_cross(side, Decimal(price), quote) is crosses


def test_concurrent_grids_cannot_reserve_shared_capacity_twice_after_restart(tmp_path):
    path = tmp_path / "shared-account.sqlite3"
    manifest, admission = _open_store(path, _manifest(shared_cap="20"))
    proposals = _proposals(manifest, admission)
    before = {
        grid_id: admission.allocation_projection("campaign-v1", "generation-v1", grid_id)
        for grid_id in ("eth-a", "btc-b")
    }
    barrier = Barrier(2)

    def submit(grid_id):
        barrier.wait()
        return _submit(admission, proposals, grid_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = tuple(pool.map(submit, ("eth-a", "btc-b")))
    assert sum(result.admitted is True for result in outcomes) == 1
    assert sum(result.admitted is False for result in outcomes) == 1

    reopened = SQLiteTestnetAdmissionStore(path)
    active = tuple(
        reopened.allocation_projection("campaign-v1", "generation-v1", grid.grid_id)
        for grid in manifest.grids
    )
    reserved = _sum_active_buy_reservations(active)
    assert reserved <= manifest.max_open_buy_notional.decimal
    assert len(reopened.pending_commands()) == len(reopened.order_owners()) == 1
    for grid_id, result in zip(("eth-a", "btc-b"), outcomes):
        if not result.admitted:
            assert reopened.allocation_projection("campaign-v1", "generation-v1", grid_id) == before[grid_id]
        else:
            assert reopened.allocation_projection("campaign-v1", "generation-v1", grid_id) != before[grid_id]


def test_backup_restore_checks_identity_allocation_positions_and_tamper(tmp_path):
    source = tmp_path / "campaign.sqlite3"
    manifest, admission = _open_store(source)
    proposals = _proposals(manifest, admission)
    _submit(admission, proposals, "eth-a")
    before = {
        grid.grid_id: admission.allocation_projection("campaign-v1", "generation-v1", grid.grid_id)
        for grid in manifest.grids
    }
    bundle = capture_testnet_local_backup(
        source, tmp_path / "backup", captured_at=NOW, max_bytes=8 * 1024 * 1024,
        pages_per_step=1, compression="gzip",
    )
    restored_path = tmp_path / "restored.sqlite3"
    verified = verify_testnet_backup_for_restore(
        bundle.manifest_path, expected_account_scope_id=bundle.account_scope_id,
        expected_campaign_id=bundle.campaign_id, expected_generation_id=bundle.generation_id,
        expected_manifest_id=manifest.manifest_id, restore_to=restored_path,
    )
    assert verified.allocation_positions == bundle.allocation_positions
    restored = SQLiteTestnetAdmissionStore(restored_path)
    for grid in manifest.grids:
        assert restored.allocation_projection("campaign-v1", "generation-v1", grid.grid_id) == before[grid.grid_id]
    with sqlite3.connect(restored_path) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    with pytest.raises(TestnetBackupError, match="another account scope"):
        verify_testnet_backup_for_restore(
            bundle.manifest_path, expected_account_scope_id="sha256:" + "0" * 64,
            expected_campaign_id=bundle.campaign_id, expected_generation_id=bundle.generation_id,
            expected_manifest_id=manifest.manifest_id,
        )
    with bundle.artifact_path.open("ab") as artifact:
        artifact.write(b"tamper")
    with pytest.raises(TestnetBackupError, match="checksum or length"):
        verify_testnet_backup_for_restore(
            bundle.manifest_path, expected_account_scope_id=bundle.account_scope_id,
            expected_campaign_id=bundle.campaign_id, expected_generation_id=bundle.generation_id,
            expected_manifest_id=manifest.manifest_id,
        )


def test_signed_campaign_owner_authority_and_redaction_are_persisted_safely(tmp_path):
    assert _account_owner(_account(uid=72)) != _account_owner(_account(uid=73))
    template = _campaign_manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2,
                principal_quote=_campaign_quote("15"), fee_reserve_quote=_campaign_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "redaction"
    venue = FixtureVenue(manifest, directory)

    class AuthorityAuditApplication(CampaignApplication):
        def closeout(self, routes, reason):
            approved = (directory / "authorization.json").read_bytes()
            result = super().closeout(routes, reason)
            assert (directory / "authorization.json").read_bytes() == approved
            return result

    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="remaining-finance-redaction",
        directory=directory, seconds=2, source_revision="1" * 40, io=venue,
        power_guard=nullcontext(), lock_root=tmp_path / "authority",
        application_factory=lambda *args: AuthorityAuditApplication(
            *args, monotonic=lambda: venue.seconds, sleep=venue.sleep,
        ),
    )
    status_text = (directory / "status.json").read_text(encoding="utf-8")
    events_text = (directory / "events.jsonl").read_text(encoding="utf-8")
    for credential_fact in ("fixture-key", "fixture-secret"):
        assert credential_fact not in status_text and credential_fact not in events_text
    status = json.loads(status_text)
    assert status["state"] == "STOPPED" and status["order_authority"] is False
    authorization = (directory / "authorization.json").read_bytes()
    assert authorization and b"fixture-secret" not in authorization
