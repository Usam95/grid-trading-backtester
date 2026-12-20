from __future__ import annotations

import json
from pathlib import Path

import pytest

from gridlab.canonical.configuration import Spacing
from gridlab.runtime.testnet_application import main
from gridlab.runtime.testnet_profiles import load_testnet_account_manifest


def _write_v9(tmp_path: Path, *, eth_levels: int = 3, reverse: bool = False) -> Path:
    eth = {
        "purpose": "offline_design_example_only",
        "order_authority": False,
        "grid_id": "eth-a",
        "symbol": "ETHUSDT",
        "level_count_including_bounds": eth_levels,
        "spacing": "GEOMETRIC",
        "principal_usdt": "10.00",
        "fee_reserve_usdt_within_allocation": "1.00",
        "local_max_open_buy_notional_usdt": "18.00",
        "closed_candle_interval": "1m",
    }
    btc = {
        "purpose": "offline_design_example_only",
        "order_authority": False,
        "grid_id": "btc-b",
        "symbol": "BTCUSDT",
        "level_count_including_bounds": 5,
        "spacing": "GEOMETRIC",
        "principal_usdt": "12.50",
        "fee_reserve_usdt_within_allocation": "2.00",
        "local_max_open_buy_notional_usdt": "19.00",
        "closed_candle_interval": "1m",
    }
    (tmp_path / "eth-a.example.json").write_text(json.dumps(eth), encoding="utf-8")
    (tmp_path / "btc-b.example.json").write_text(json.dumps(btc), encoding="utf-8")
    grids = [
        {
            "grid_id": "eth-a",
            "allocation_id": "allocation-eth-a",
            "allocated_quote": "60.00",
            "profile_file": "eth-a.example.json",
        },
        {
            "grid_id": "btc-b",
            "allocation_id": "allocation-btc-b",
            "allocated_quote": "75.00",
            "profile_file": "btc-b.example.json",
        },
    ]
    if reverse:
        grids.reverse()
    account = {
        "purpose": "offline_design_example_only",
        "order_authority": False,
        "account_fixture": "synthetic-account-v9",
        "quote_asset": "USDT",
        "total_quote": "150.00",
        "outside_quote": "15.00",
        "max_open_buy_notional": "20.00",
        "grids": grids,
    }
    path = tmp_path / "account.example.json"
    path.write_text(json.dumps(account), encoding="utf-8")
    return path


def test_v9_loader_resolves_independent_profiles_and_stable_digests(tmp_path: Path) -> None:
    first = load_testnet_account_manifest(_write_v9(tmp_path))
    profiles = {profile.grid_id: profile for profile in first.grids}

    assert first.logical_account_id == "synthetic-account-v9"
    assert first.total_quote.decimal == 150
    assert first.unallocated_quote.decimal == 15
    assert first.manifest_id.startswith("sha256:")
    assert profiles["eth-a"].allocated_quote.decimal == 60
    assert profiles["eth-a"].fee_reserve_quote.decimal == 1
    assert profiles["eth-a"].level_count_including_bounds == 3
    assert profiles["eth-a"].spacing is Spacing.GEOMETRIC
    assert profiles["eth-a"].principal_quote.decimal == 10
    assert profiles["eth-a"].local_max_open_buy_notional.decimal == 18
    assert profiles["btc-b"].allocated_quote.decimal == 75
    assert profiles["btc-b"].fee_reserve_quote.decimal == 2
    assert profiles["btc-b"].level_count_including_bounds == 5
    assert profiles["btc-b"].principal_quote.decimal == 12.5
    assert profiles["btc-b"].local_max_open_buy_notional.decimal == 19
    assert profiles["eth-a"].effective_profile_id != profiles["btc-b"].effective_profile_id

    changed = load_testnet_account_manifest(_write_v9(tmp_path, eth_levels=4))
    changed_profiles = {profile.grid_id: profile for profile in changed.grids}
    assert changed_profiles["eth-a"].effective_profile_id != profiles["eth-a"].effective_profile_id
    assert changed_profiles["btc-b"].effective_profile_id == profiles["btc-b"].effective_profile_id
    assert changed.manifest_id != first.manifest_id

    reordered = load_testnet_account_manifest(_write_v9(tmp_path, eth_levels=3, reverse=True))
    assert reordered.manifest_id == first.manifest_id


def test_v9_manifest_payload_round_trip_is_self_contained(tmp_path: Path) -> None:
    manifest = load_testnet_account_manifest(_write_v9(tmp_path))
    restored = type(manifest).from_payload(json.loads(json.dumps(manifest.to_payload())))

    assert restored == manifest
    assert restored.manifest_id == manifest.manifest_id
    assert {grid.grid_id for grid in restored.grids} == {"eth-a", "btc-b"}

    tampered = manifest.to_payload()
    tampered["grids"][0]["symbol"] = "SOLUSDT"
    with pytest.raises(ValueError, match="digest"):
        type(manifest).from_payload(tampered)


def test_config_manifest_cli_is_offline_and_skips_legacy_environment(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write_v9(tmp_path)

    assert main(
        ["config", "--manifest-file", str(path)],
        environ={"GRIDLAB_TESTNET_DATABASE": "", "GRIDLAB_TESTNET_MODE": "not-a-mode"},
    ) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["order_authority"] is False
    assert output["manifest_id"].startswith("sha256:")
    assert all(grid["effective_profile_id"].startswith("sha256:") for grid in output["grids"])


@pytest.mark.parametrize(
    ("profile_change", "account_change"),
    [
        ({"principal_usdt": 10.0}, {}),
        ({"principal_usdt": "1e1"}, {}),
        ({"ignored_setting": True}, {}),
        ({}, {"outside_quote": "14.99"}),
        ({}, {"order_authority": True}),
    ],
)
def test_loader_rejects_ambiguous_or_unsafe_inputs(
    tmp_path: Path, profile_change: dict[str, object], account_change: dict[str, object]
) -> None:
    account_path = _write_v9(tmp_path)
    eth_path = tmp_path / "eth-a.example.json"
    profile = json.loads(eth_path.read_text(encoding="utf-8"))
    profile.update(profile_change)
    eth_path.write_text(json.dumps(profile), encoding="utf-8")
    account = json.loads(account_path.read_text(encoding="utf-8"))
    account.update(account_change)
    account_path.write_text(json.dumps(account), encoding="utf-8")

    with pytest.raises((TypeError, ValueError)):
        load_testnet_account_manifest(account_path)


def test_loader_does_not_round_away_tiny_allocation_oversubscription(tmp_path: Path) -> None:
    account_path = _write_v9(tmp_path)
    account = json.loads(account_path.read_text(encoding="utf-8"))
    account["outside_quote"] = "15.00000000000000000000000000000000000000000000000000000001"
    account_path.write_text(json.dumps(account), encoding="utf-8")

    with pytest.raises(ValueError, match="equal total quote"):
        load_testnet_account_manifest(account_path)
