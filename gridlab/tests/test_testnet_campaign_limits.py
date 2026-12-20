from __future__ import annotations

from dataclasses import replace
from contextlib import closing
from pathlib import Path

import pytest

from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.testnet_shared_admission import (
    SQLiteTestnetAdmissionStore,
    TestnetCampaignLimits,
    testnet_command_for_proposal as _testnet_command_for_proposal,
)
from test_ticket168_testnet_shared_admission import (
    NOW,
    _manifest,
    _open_store,
    _proposals,
    _submit,
)


def test_campaign_policy_is_pinned_and_must_match_on_reopen(tmp_path: Path) -> None:
    path = tmp_path / "campaign.sqlite3"
    manifest = _manifest()
    _, store = _open_store(path, manifest)
    # The fixture helper initializes the legacy opt-out policy. A second store
    # cannot silently upgrade that durable campaign in place.
    with pytest.raises(ValueError, match="reopened campaign limits differ"):
        store.initialize_campaign(
            "campaign-v1", "generation-v1", initialized_at=NOW,
            campaign_limits=TestnetCampaignLimits(),
        )

    fresh_path = tmp_path / "bounded.sqlite3"
    from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore

    SQLiteTestnetAccountStore(fresh_path).pin_campaign(
        "campaign-v1", "generation-v1", manifest
    )
    bounded = SQLiteTestnetAdmissionStore(fresh_path)
    bounded.initialize_campaign(
        "campaign-v1", "generation-v1", initialized_at=NOW,
        campaign_limits=TestnetCampaignLimits(),
    )
    reopened = SQLiteTestnetAdmissionStore(fresh_path)
    with pytest.raises(ValueError, match="reopened campaign limits differ"):
        reopened.initialize_campaign(
            "campaign-v1", "generation-v1", initialized_at=NOW
        )
    reopened.initialize_campaign(
        "campaign-v1", "generation-v1", initialized_at=NOW,
        campaign_limits=TestnetCampaignLimits(),
    )


def test_pinned_limits_do_not_cap_unallocated_observed_quote(tmp_path: Path) -> None:
    manifest = replace(
        _manifest(),
        total_quote=ExactDecimal.parse("10000", kind="quote_quantity"),
        unallocated_quote=ExactDecimal.parse("9865", kind="quote_quantity"),
    )
    path = tmp_path / "large-account.sqlite3"
    from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore

    SQLiteTestnetAccountStore(path).pin_campaign("campaign-v1", "generation-v1", manifest)
    store = SQLiteTestnetAdmissionStore(path)
    store.initialize_campaign(
        "campaign-v1", "generation-v1", initialized_at=NOW,
        campaign_limits=TestnetCampaignLimits(),
    )
    proposals = _proposals(manifest, store)
    receipt = _submit(store, proposals, "eth-a")
    assert receipt.admitted


def test_policy_rejects_grid_initial_allocation_over_ceiling(tmp_path: Path) -> None:
    manifest = _manifest()
    eth = replace(
        next(grid for grid in manifest.grids if grid.grid_id == "eth-a"),
        allocated_quote=ExactDecimal.parse("160", kind="quote_quantity"),
    )
    grids = tuple(eth if grid.grid_id == "eth-a" else grid for grid in manifest.grids)
    manifest = replace(
        manifest,
        total_quote=ExactDecimal.parse("250", kind="quote_quantity"),
        grids=grids,
    )
    path = tmp_path / "over-grid.sqlite3"
    from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore

    SQLiteTestnetAccountStore(path).pin_campaign("campaign-v1", "generation-v1", manifest)
    store = SQLiteTestnetAdmissionStore(path)
    with pytest.raises(ValueError, match="campaign_grid_initial_quote_limit_exceeded"):
        store.initialize_campaign(
            "campaign-v1", "generation-v1", initialized_at=NOW,
            campaign_limits=TestnetCampaignLimits(),
        )


def test_policy_rejects_per_grid_fee_headroom_over_ceiling(tmp_path: Path) -> None:
    manifest = _manifest()
    eth = replace(
        next(grid for grid in manifest.grids if grid.grid_id == "eth-a"),
        allocated_quote=ExactDecimal.parse("65", kind="quote_quantity"),
        fee_reserve_quote=ExactDecimal.parse("6", kind="quote_quantity"),
    )
    manifest = replace(
        manifest,
        total_quote=ExactDecimal.parse("150", kind="quote_quantity"),
        unallocated_quote=ExactDecimal.parse("10", kind="quote_quantity"),
        grids=tuple(eth if grid.grid_id == "eth-a" else grid for grid in manifest.grids),
    )
    path = tmp_path / "over-fee-headroom.sqlite3"
    from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore

    SQLiteTestnetAccountStore(path).pin_campaign("campaign-v1", "generation-v1", manifest)
    store = SQLiteTestnetAdmissionStore(path)
    with pytest.raises(ValueError, match="campaign_grid_fee_headroom_limit_exceeded"):
        store.initialize_campaign(
            "campaign-v1", "generation-v1", initialized_at=NOW,
            campaign_limits=TestnetCampaignLimits(),
        )


def test_policy_rejects_one_order_over_25_quote(tmp_path: Path) -> None:
    manifest = _manifest()
    path = tmp_path / "over-order.sqlite3"
    from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore

    SQLiteTestnetAccountStore(path).pin_campaign("campaign-v1", "generation-v1", manifest)
    store = SQLiteTestnetAdmissionStore(path)
    store.initialize_campaign(
        "campaign-v1", "generation-v1", initialized_at=NOW,
        campaign_limits=TestnetCampaignLimits(),
    )
    proposal, exact = _proposals(manifest, store)["eth-a"]
    oversized = replace(exact, price=ExactDecimal.parse("5000", kind="price"))
    command = _testnet_command_for_proposal(proposal, oversized)
    with closing(store._connect()) as connection:
        reason = store._campaign_limit_refusal(
            connection, command=command,
            profile=next(grid for grid in manifest.grids if grid.grid_id == "eth-a"),
            manifest=manifest,
        )
    assert reason == "campaign_order_notional_limit_exceeded"


def test_buy_admission_reserves_future_paired_order_and_intent_slots(tmp_path: Path) -> None:
    manifest = _manifest()
    path = tmp_path / "bounded-policy.sqlite3"
    from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore

    SQLiteTestnetAccountStore(path).pin_campaign("campaign-v1", "generation-v1", manifest)
    bounded = SQLiteTestnetAdmissionStore(path)
    bounded.initialize_campaign(
        "campaign-v1", "generation-v1", initialized_at=NOW,
        campaign_limits=TestnetCampaignLimits(),
    )
    proposal, exact = _proposals(manifest, bounded)["eth-a"]
    profile = next(grid for grid in manifest.grids if grid.grid_id == "eth-a")
    with closing(bounded._connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        from gridlab.runtime.testnet_shared_admission import testnet_command_for_proposal

        command = testnet_command_for_proposal(proposal, exact)
        reason = bounded._campaign_limit_refusal(
            connection, command=command, profile=profile, manifest=manifest,
            reserve_paired_slot=True,
        )
        assert reason is None
        connection.execute(
            "INSERT INTO testnet_admission_order_owners VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("scope", "generation-v1", "ETHUSDT", "client", command.managed_order_id,
             command.command_id, "campaign-v1", "eth-a", "allocation", "run", manifest.manifest_id,
             manifest.grids[0].effective_profile_id, exact.epoch_id),
        )
        connection.execute(
            "INSERT INTO testnet_campaign_paired_slots VALUES (?, ?, NULL)",
            (command.command_id, "eth-a"),
        )
        for index in range(58):
            connection.execute(
                "INSERT INTO testnet_admission_order_owners VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("scope", "generation-v1", "ETHUSDT", f"client-{index}", f"managed-{index}",
                 f"command-{index}", "campaign-v1", "eth-a", "allocation", "run", manifest.manifest_id,
                 manifest.grids[0].effective_profile_id, exact.epoch_id),
            )
        reason = bounded._campaign_limit_refusal(
            connection, command=command, profile=profile, manifest=manifest,
            reserve_paired_slot=True,
        )
        assert reason == "campaign_grid_placement_intent_limit_exceeded", reason


def test_dispatch_rechecks_durable_intent_and_pair_headroom(tmp_path: Path) -> None:
    manifest = _manifest()
    path = tmp_path / "dispatch-check.sqlite3"
    from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore

    SQLiteTestnetAccountStore(path).pin_campaign("campaign-v1", "generation-v1", manifest)
    store = SQLiteTestnetAdmissionStore(path)
    store.initialize_campaign(
        "campaign-v1", "generation-v1", initialized_at=NOW,
        campaign_limits=TestnetCampaignLimits(),
    )
    receipt = _submit(store, _proposals(manifest, store), "eth-a")
    assert receipt.admitted and receipt.command is not None
    profile = next(grid for grid in manifest.grids if grid.grid_id == "eth-a")
    with closing(store._connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        for index in range(59):
            connection.execute(
                "INSERT INTO testnet_admission_order_owners VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("scope", "generation-v1", "ETHUSDT", f"dispatch-client-{index}",
                 f"dispatch-managed-{index}", f"dispatch-command-{index}", "campaign-v1",
                 "eth-a", profile.allocation_id, "run", manifest.manifest_id,
                 profile.effective_profile_id, receipt.command.active_epoch_id),
            )
        with pytest.raises(ValueError, match="campaign_grid_placement_intent_limit_exceeded"):
            store.require_campaign_limits(connection, receipt.command)
