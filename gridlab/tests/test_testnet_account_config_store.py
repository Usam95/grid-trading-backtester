from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gridlab.canonical.configuration import Spacing
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime import testnet_profiles
from gridlab.runtime import contracts
from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore


def test_campaign_reopens_with_its_original_settings(tmp_path: Path) -> None:
    def quote(value: str) -> ExactDecimal:
        return ExactDecimal.parse(value, kind="quote_quantity")

    profile = testnet_profiles.TestnetGridProfile(
        schema_version="testnet-grid-profile/v1",
        grid_id="eth-a",
        symbol="ETHUSDT",
        allocation_id="allocation-eth-a",
        allocated_quote=quote("60.00"),
        fee_reserve_quote=quote("1.00"),
        level_count_including_bounds=3,
        spacing=Spacing.GEOMETRIC,
        principal_quote=quote("10.00"),
        local_max_open_buy_notional=quote("18.00"),
        candle_interval="1m",
    )
    original = testnet_profiles.TestnetAccountManifest(
        schema_version="testnet-account-manifest/v1",
        logical_account_id="synthetic-account",
        environment="testnet",
        quote_asset="USDT",
        total_quote=quote("75.00"),
        unallocated_quote=quote("15.00"),
        max_open_buy_notional=quote("20.00"),
        grids=(profile,),
    )
    edited = replace(original, grids=(replace(profile, level_count_including_bounds=4),))
    database = tmp_path / "account.sqlite3"
    store = SQLiteTestnetAccountStore(database)
    store.pin_campaign("campaign-1", "generation-1", original)
    store.pin_campaign("campaign-1", "generation-1", original)
    original_run = store.load_grid_run("campaign-1", "generation-1", "eth-a")
    assert original_run.canonical_allocation_id.startswith("sha256:")
    assert original_run.canonical_allocation_id != profile.allocation_id

    relocated_database = tmp_path / "relocated.sqlite3"
    database.rename(relocated_database)
    reopened = SQLiteTestnetAccountStore(relocated_database)
    assert reopened.load_pinned_manifest("campaign-1", "generation-1") == original
    assert reopened.load_grid_run("campaign-1", "generation-1", "eth-a") == original_run
    with pytest.raises(ValueError, match="outside"):
        reopened.load_grid_run("campaign-1", "generation-1", "btc-b")
    with pytest.raises(ValueError, match="pinned"):
        reopened.pin_campaign("campaign-1", "generation-1", edited)
    with pytest.raises(ValueError, match="generation"):
        reopened.load_pinned_manifest("campaign-1", "generation-2")
    with pytest.raises(ValueError, match="logical account"):
        foreign = replace(original, logical_account_id="foreign-account")
        reopened.pin_campaign(
            "campaign-2", "generation-1", foreign
        )

    reopened.pin_campaign("campaign-2", "generation-1", edited)
    assert reopened.load_pinned_manifest("campaign-2", "generation-1") == edited
    assert reopened.load_pinned_manifest("campaign-1", "generation-1") == original
    edited_run = reopened.load_grid_run("campaign-2", "generation-1", "eth-a")
    assert edited_run.account_scope_id == original_run.account_scope_id
    assert edited_run.profile.allocation_id == original_run.profile.allocation_id
    assert edited_run.canonical_allocation_id != original_run.canonical_allocation_id
    assert edited_run.run_id != original_run.run_id

    with closing(sqlite3.connect(relocated_database)) as changed, changed:
        changed.execute(
            "UPDATE testnet_manifest_snapshots SET payload_json = "
            "(SELECT payload_json FROM testnet_manifest_snapshots WHERE manifest_id = ?) "
            "WHERE manifest_id = ?",
            (edited.manifest_id, original.manifest_id),
        )
    with pytest.raises(ValueError, match="pinned manifest"):
        reopened.load_pinned_manifest("campaign-1", "generation-1")


def test_legacy_single_grid_store_is_refused_without_modification(tmp_path: Path) -> None:
    database = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(database)) as legacy, legacy:
        legacy.execute("CREATE TABLE runtime_metadata (singleton INTEGER PRIMARY KEY)")
    original_bytes = database.read_bytes()

    with pytest.raises(ValueError, match="legacy|incompatible"):
        SQLiteTestnetAccountStore(database)

    assert database.read_bytes() == original_bytes


def test_native_trade_identity_can_repeat_in_another_symbol_or_generation() -> None:
    event_time = DomainTime(datetime(2026, 12, 11, 12, tzinfo=timezone.utc))
    quantity = ExactDecimal.parse("0.004", kind="native_asset_quantity")
    execution = contracts.TestnetExecution(
        schema_version="testnet-execution/v1",
        environment="testnet",
        account_scope_id="synthetic-account",
        generation_id="generation-1",
        symbol="ETHUSDT",
        client_order_id="test-eth-order",
        venue_order_id="12",
        trade_id=9,
        side="BUY",
        last_base_quantity=quantity,
        last_quote_quantity=ExactDecimal.parse("6", kind="native_asset_quantity"),
        last_price=ExactDecimal.parse("1500", kind="price"),
        commission_quantity=ExactDecimal.parse("0.000004", kind="native_asset_quantity"),
        commission_asset="ETH",
        exchange_transaction_time=event_time,
        received_time=event_time,
        source_channel="recorded-testnet-user-stream",
        source_event_identity="sha256:" + "1" * 64,
        source_payload_sha256="sha256:" + "2" * 64,
    )
    without_client = replace(execution, client_order_id=None)
    other_symbol = replace(execution, symbol="BTCUSDT", client_order_id="test-btc-order")
    other_generation = replace(execution, generation_id="generation-2")

    assert without_client.execution_identity == execution.execution_identity
    assert len({
        execution.execution_identity,
        other_symbol.execution_identity,
        other_generation.execution_identity,
    }) == 3
