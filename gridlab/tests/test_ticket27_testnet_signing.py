from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac

import pytest

from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.isolated import CommandIntentKind, ManagedCommandIntent
from gridlab.runtime.testnet_signing import (
    TESTNET_SPOT_REST_BASE,
    TestnetSigningError,
    binance_timestamp_ms,
    cancel_request_params,
    encode_query,
    order_request_params,
    sign_query,
    signed_query,
)


UTC = timezone.utc
FIXED_TIME = datetime(2026, 8, 25, 12, 34, 56, 789000, tzinfo=UTC)


def exact(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def observed_at() -> DomainTime:
    return DomainTime(FIXED_TIME)


def venue_rules(**changes: object) -> VenueRuleEvidence:
    payload = {
        "schema_version": "venue-rules/v1",
        "source": EventSource("test-fixture", "BTCUSDT:rules"),
        "observed_at": observed_at(),
        "environment": "testnet",
        "tick_size": exact("0.01", "price_increment"),
        "step_size": exact("0.001", "quantity_increment"),
        "minimum_price": exact("100.00", "price"),
        "maximum_price": exact("200.00", "price"),
        "minimum_quantity": exact("0.010", "base_quantity"),
        "maximum_quantity": exact("10.000", "base_quantity"),
        "minimum_notional": exact("10.00", "quote_quantity"),
        "maximum_notional": exact("2000.00", "quote_quantity"),
        "max_open_orders": 10,
        "symbol_status": "TRADING",
        "spot_trading_allowed": True,
        "limit_maker_supported": True,
    }
    payload.update(changes)
    return VenueRuleEvidence(**payload)


def managed_intent(**changes: object) -> ManagedCommandIntent:
    payload = {
        "schema_version": "runtime-command-intent/v1",
        "environment": "testnet",
        "command_kind": CommandIntentKind.BOOTSTRAP_BUY,
        "causation_id": "sha256:" + "1" * 64,
        "correlation_id": "sha256:" + "2" * 64,
        "active_epoch_id": "sha256:" + "3" * 64,
        "proposed_epoch_id": None,
        "managed_order_id": "sha256:" + "4" * 64,
        "side": "BUY",
        "quantity": exact("0.100", "base_quantity"),
        "price": exact("123.45", "price"),
        "order_style": "LIMIT_MAKER",
    }
    payload.update(changes)
    return ManagedCommandIntent(**payload)


def test_known_answer_hmac_matches_python_hmac() -> None:
    query = "symbol=BTCUSDT&side=BUY"
    expected = hmac.new(b"secret", query.encode("utf-8"), hashlib.sha256).hexdigest()
    assert sign_query(query, secret="secret") == expected


def test_encode_query_preserves_order_and_percent_encodes() -> None:
    assert encode_query(
        [("symbol", "BTC USDT"), ("newClientOrderId", "alpha+beta")]
    ) == "symbol=BTC%20USDT&newClientOrderId=alpha%2Bbeta"


def test_signed_query_appends_window_timestamp_and_verifiable_signature() -> None:
    params = [("symbol", "BTCUSDT"), ("side", "BUY")]
    query = signed_query(
        params,
        secret="secret",
        timestamp_ms=1_700_000_000_123,
        recv_window_ms=5_000,
    )
    prefix = "symbol=BTCUSDT&side=BUY&recvWindow=5000&timestamp=1700000000123&signature="
    assert query.startswith(prefix)
    payload, signature = query.rsplit("&signature=", 1)
    assert signature == hmac.new(
        b"secret",
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


@pytest.mark.parametrize("recv_window_ms", [0, 60001])
def test_signed_query_rejects_out_of_range_receive_windows(recv_window_ms: int) -> None:
    with pytest.raises(TestnetSigningError):
        signed_query([], secret="secret", timestamp_ms=1, recv_window_ms=recv_window_ms)


def test_order_request_params_produces_limit_maker_with_canonical_decimal_strings() -> None:
    intent = managed_intent()
    params = order_request_params(
        intent,
        rules=venue_rules(),
        symbol="BTCUSDT",
        client_order_id="client_order_1",
    )
    assert params == (
        ("symbol", "BTCUSDT"),
        ("side", "BUY"),
        ("type", "LIMIT_MAKER"),
        ("quantity", "0.100"),
        ("price", "123.45"),
        ("newClientOrderId", "client_order_1"),
        ("newOrderRespType", "FULL"),
    )
    numeric = dict((key, value) for key, value in params if key in {"quantity", "price"})
    assert Decimal(numeric["quantity"]) == intent.quantity.decimal
    assert Decimal(numeric["price"]) == intent.price.decimal
    assert numeric["quantity"] == intent.quantity.canonical
    assert numeric["price"] == intent.price.canonical


@pytest.mark.parametrize(
    ("intent_changes", "rule_changes", "aggressive_allowed"),
    [
        ({"price": exact("123.451", "price")}, {}, False),
        ({"quantity": exact("0.1005", "base_quantity")}, {}, False),
        ({"price": exact("100.00", "price"), "quantity": exact("0.050", "base_quantity")}, {}, False),
        ({"price": None}, {}, False),
        ({}, {"environment": "production"}, False),
        ({}, {"limit_maker_supported": False}, False),
        ({"order_style": "AGGRESSIVE"}, {}, False),
    ],
)
def test_order_request_params_fail_closed_on_rule_and_mapping_violations(
    intent_changes: dict[str, object],
    rule_changes: dict[str, object],
    aggressive_allowed: bool,
) -> None:
    with pytest.raises(TestnetSigningError):
        order_request_params(
            managed_intent(**intent_changes),
            rules=venue_rules(**rule_changes),
            symbol="BTCUSDT",
            client_order_id="client_order_1",
            aggressive_allowed=aggressive_allowed,
        )


def test_aggressive_order_style_maps_to_limit_with_gtc_when_explicitly_allowed() -> None:
    params = order_request_params(
        managed_intent(order_style="AGGRESSIVE_TAKER", command_kind=CommandIntentKind.PLACE_RUNG_ORDER),
        rules=venue_rules(),
        symbol="BTCUSDT",
        client_order_id="client_order_2",
        aggressive_allowed=True,
    )
    assert params[2] == ("type", "LIMIT")
    assert params[3] == ("timeInForce", "GTC")


def test_cancel_request_params_returns_symbol_and_orig_client_order_id() -> None:
    params = cancel_request_params(
        managed_intent(
            command_kind=CommandIntentKind.CANCEL_MANAGED_ORDER,
            price=None,
            order_style="CANCEL",
        ),
        symbol="BTCUSDT",
        client_order_id="client_order_3",
    )
    assert params == (
        ("symbol", "BTCUSDT"),
        ("origClientOrderId", "client_order_3"),
    )


def test_cancel_request_params_rejects_non_cancel_intents() -> None:
    with pytest.raises(TestnetSigningError):
        cancel_request_params(
            managed_intent(),
            symbol="BTCUSDT",
            client_order_id="client_order_3",
        )


def test_binance_timestamp_ms_is_epoch_millis_and_base_constant_is_real_endpoint() -> None:
    assert TESTNET_SPOT_REST_BASE == "https://testnet.binance.vision"
    assert binance_timestamp_ms(observed_at()) == int(FIXED_TIME.timestamp() * 1000)
