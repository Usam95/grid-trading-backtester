"""Profile isolation and reserved capacity for paired Testnet sells."""

import json
import sqlite3
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from gridlab.canonical._identity import identity_payload
from gridlab.runtime.isolated import (
    SQLiteModeIsolatedRuntime, _TestnetBuyCapacityExhausted,
    _decode_testnet_context, _encode_testnet_context,
)
from gridlab.runtime.contracts import CommandIntentKind, TestnetRuntimeContextV1
from gridlab.runtime.testnet import TestnetStartRefusal
from gridlab.runtime.testnet_application import TestnetApplicationConfig
from test_ticket164_testnet_runtime import _origin_marker, _testnet_generation


@pytest.mark.parametrize(
    ("reason", "details"),
    [
        ("FILL_PROFILE_BUY_NOT_PASSIVE", {"buy_price": "1443.52", "ask": "1442.35"}),
        ("FILL_PROFILE_PAIRED_ECONOMICS_REFUSED", {"net_cycle_margin_usdt": "-0.01"}),
    ],
)
def test_fill_profile_refusal_retains_exact_details_without_order_actions(reason, details):
    report = TestnetStartRefusal(reason, "fill profile refused", details=details).report()
    assert report["reason_code"] == reason
    assert report["details"] == details
    assert report["order_actions"] == "none"
    assert report["credentials_included"] is False


def profile(**overrides):
    settings = dict(
        symbol="ETHUSDT", base_asset="ETH", active_duration_seconds=21_600,
        grid_quote_principal_usdt=Decimal("15"), initial_quote_allocation_usdt=Decimal("150"),
        max_managed_capital_usdt=Decimal("160"), max_new_placement_intents=60,
        fill_observation_candidate="five-150",
    )
    return TestnetApplicationConfig(**(settings | overrides))


def test_fill_profile_is_explicit_and_binds_the_run_identity():
    preferred = profile()
    tighter = replace(preferred, fill_observation_candidate="five-100")
    assert preferred.strategy_rung_count == 5
    assert preferred.strategy_geometry == ("0.015", "0.020", "0.020", "0")
    assert tighter.strategy_geometry == ("0.010", "0.015", "0.015", "0")
    marker = "sha256:" + "1" * 64
    assert preferred.runtime_identity(account_generation_id=marker) != tighter.runtime_identity(account_generation_id=marker)
    assert preferred.runtime_limits().max_new_placement_intents == 60
    assert TestnetApplicationConfig().runtime_limits().max_new_placement_intents == 8
    assert "fill_observation_candidate" not in identity_payload(TestnetApplicationConfig().runtime_limits())
    with pytest.raises(ValueError, match="8 limit"):
        profile(fill_observation_candidate=None)
    with pytest.raises(ValueError, match="60 limit"):
        profile(max_new_placement_intents=61)
    with pytest.raises(ValueError, match="six-hour profile"):
        profile(active_duration_seconds=3600)


def test_fill_profile_requires_an_explicit_new_quote_allocation_and_zero_base():
    with pytest.raises(ValueError, match="15/150 zero-base six-hour profile"):
        profile(initial_quote_allocation_usdt=Decimal("135.095282"))
    with pytest.raises(ValueError, match="15/150 zero-base six-hour profile"):
        profile(initial_base_allocation=Decimal("0.0103"))


def test_fill_profile_candidate_and_cap_round_trip_in_persisted_context():
    marker = _origin_marker()
    generation = _testnet_generation(marker)
    config = profile(fill_observation_candidate="five-250")
    keys = config.runtime_identity(account_generation_id=generation.generation_id)
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1", account_scope_id=keys.account_scope_id,
        generation_id=keys.generation_id, allocation_id=keys.allocation_id,
        base_asset="ETH", quote_asset="USDT", limits=config.runtime_limits(),
        testnet_generation=generation, origin_account_marker=marker,
    )
    recovered = _decode_testnet_context(_encode_testnet_context(context))
    assert recovered.identity == context.identity
    assert recovered.limits == config.runtime_limits()
    assert recovered.limits.fill_observation_candidate == "five-250"
    assert recovered.limits.max_new_placement_intents == 60


def test_preserves_paired_sell_capacity_for_pending_and_partial_buys():
    connection = sqlite3.connect(":memory:")
    with connection:
        connection.executescript("""
            CREATE TABLE runtime_testnet_authorized_intents (command_id TEXT, intent_json TEXT);
            CREATE TABLE runtime_testnet_consequence_authorizations (command_id TEXT, intent_json TEXT);
            CREATE TABLE runtime_testnet_order_bindings (
                managed_order_id TEXT, order_status TEXT, reconciliation_required INT, cumulative_base_quantity TEXT
            );
            CREATE TABLE runtime_testnet_budget (singleton INT, placement_intents INT);
            INSERT INTO runtime_testnet_budget VALUES (1, 56);
        """)
        for key in ("pending", "partial", "paired", "empty_cancel"):
            connection.execute(
                "INSERT INTO runtime_testnet_authorized_intents VALUES (?, ?)",
                (key, json.dumps({"managed_order_id": key, "side": "BUY"})),
            )
        connection.executemany("INSERT INTO runtime_testnet_order_bindings VALUES (?, ?, ?, ?)", (
            ("partial", "PARTIALLY_FILLED", 0, "0.002"),
            ("paired", "FILLED", 0, "0.010"),
            ("empty_cancel", "CANCELED", 0, "0.0000"),
        ))
        connection.execute("INSERT INTO runtime_testnet_consequence_authorizations VALUES (?, ?)", (
            "sell", json.dumps({"side": "SELL", "exact_order_intent": {"origin_order_id": "paired"}}),
        ))
        runtime = SimpleNamespace(
            testnet_context=SimpleNamespace(limits=profile().runtime_limits()),
            _testnet_uncovered_buy_count=SQLiteModeIsolatedRuntime._testnet_uncovered_buy_count,
        )
        reserve = SQLiteModeIsolatedRuntime._reserve_testnet_placement_intent_budget
        command = SimpleNamespace(
            command_id="another-buy", environment="testnet", side="BUY",
            command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
        )
        assert runtime._testnet_uncovered_buy_count(connection) == 2
        reserve(runtime, connection, (command,))  # 56 + 2 outstanding + 2 new = 60
        with pytest.raises(_TestnetBuyCapacityExhausted, match="uncovered_buys=2"):
            reserve(runtime, connection, (command,))
        command.side = "SELL"
        reserve(runtime, connection, (command,))
        assert connection.execute("SELECT placement_intents FROM runtime_testnet_budget").fetchone() == (58,)
    connection.close()
