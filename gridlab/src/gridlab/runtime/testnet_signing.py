from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Sequence
from decimal import Decimal
from urllib.parse import quote, urlencode

from gridlab.canonical.events import DomainTime
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.runtime.contracts import CommandIntentKind, ManagedCommandIntent


TESTNET_SPOT_REST_BASE: str = "https://testnet.binance.vision"


class TestnetSigningError(ValueError):
    pass


setattr(TestnetSigningError, "__test__", False)


_SYMBOL_PATTERN = re.compile(r"^[A-Z0-9]+$")
_CLIENT_ORDER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


def binance_timestamp_ms(t: DomainTime) -> int:
    return int(t.value.timestamp() * 1000)


def encode_query(params: Sequence[tuple[str, str]]) -> str:
    return urlencode(list(params), quote_via=quote)


def sign_query(query_string: str, *, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        query_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def signed_query(
    params: Sequence[tuple[str, str]],
    *,
    secret: str,
    timestamp_ms: int,
    recv_window_ms: int,
) -> str:
    if not 1 <= recv_window_ms <= 60000:
        raise TestnetSigningError("recvWindow must be between 1 and 60000 milliseconds")
    signed_params = list(params) + [
        ("recvWindow", str(recv_window_ms)),
        ("timestamp", str(timestamp_ms)),
    ]
    query_string = encode_query(signed_params)
    signature = sign_query(query_string, secret=secret)
    return f"{query_string}&signature={signature}"


def user_data_stream_subscribe_params(
    *,
    api_key: str,
    secret: str,
    timestamp_ms: int,
    recv_window_ms: int = 5000,
) -> dict[str, str | int]:
    """Build parameters for the HMAC-compatible Testnet WS user-stream method.

    Binance's ``userDataStream.subscribe`` requires an Ed25519-authenticated
    WebSocket session. The signature variant accepts any API key type and is
    the supported method for the HMAC credentials represented by
    ``BinanceTestnetCredential``.
    """

    if not api_key or not secret:
        raise TestnetSigningError("user-data subscription requires an API key and secret")
    if type(timestamp_ms) is not int or timestamp_ms < 0:
        raise TestnetSigningError("user-data subscription timestamp must be non-negative ms")
    if not 1 <= recv_window_ms <= 60000:
        raise TestnetSigningError("recvWindow must be between 1 and 60000 milliseconds")
    params: tuple[tuple[str, str], ...] = (
        ("apiKey", api_key),
        ("recvWindow", str(recv_window_ms)),
        ("timestamp", str(timestamp_ms)),
    )
    payload = encode_query(tuple(sorted(params)))
    return {
        "apiKey": api_key,
        "recvWindow": recv_window_ms,
        "timestamp": timestamp_ms,
        "signature": sign_query(payload, secret=secret),
    }


def order_request_params(
    intent: ManagedCommandIntent,
    *,
    rules: VenueRuleEvidence,
    symbol: str,
    client_order_id: str,
    aggressive_allowed: bool = False,
) -> tuple[tuple[str, str], ...]:
    if intent.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER:
        raise TestnetSigningError("cancel intents cannot be mapped to order request parameters")
    if intent.command_kind not in {
        CommandIntentKind.BOOTSTRAP_BUY,
        CommandIntentKind.PLACE_RUNG_ORDER,
        CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER,
    }:
        raise TestnetSigningError("unsupported command intent kind for order submission")
    if intent.environment != "testnet" or rules.environment != "testnet":
        raise TestnetSigningError("order requests require testnet intent and venue rules")
    _validate_symbol(symbol)
    _validate_client_order_id(client_order_id)

    quantity = intent.quantity
    if quantity.kind != "base_quantity" or quantity.decimal <= 0:
        raise TestnetSigningError("order quantity must be a positive base quantity")

    price = intent.price
    if price is None:
        raise TestnetSigningError("maker and aggressive order requests require a limit price")
    if price.kind != "price" or price.decimal <= 0:
        raise TestnetSigningError("order price must be a positive price value")

    if not _is_aligned(quantity.decimal, rules.minimum_quantity.decimal, rules.step_size.decimal):
        raise TestnetSigningError("order quantity is not aligned to the venue step size")
    if quantity.decimal < rules.minimum_quantity.decimal:
        raise TestnetSigningError("order quantity is below the venue minimum")
    if rules.maximum_quantity is not None and quantity.decimal > rules.maximum_quantity.decimal:
        raise TestnetSigningError("order quantity exceeds the venue maximum")

    if not _is_aligned(price.decimal, rules.minimum_price.decimal, rules.tick_size.decimal):
        raise TestnetSigningError("order price is not aligned to the venue tick size")
    if price.decimal < rules.minimum_price.decimal:
        raise TestnetSigningError("order price is below the venue minimum")
    if rules.maximum_price is not None and price.decimal > rules.maximum_price.decimal:
        raise TestnetSigningError("order price exceeds the venue maximum")

    notional = price.decimal * quantity.decimal
    if notional < rules.minimum_notional.decimal:
        raise TestnetSigningError("order notional is below the venue minimum")
    if rules.maximum_notional is not None and notional > rules.maximum_notional.decimal:
        raise TestnetSigningError("order notional exceeds the venue maximum")

    is_aggressive = _is_aggressive_order(intent.order_style)
    extra: tuple[tuple[str, str], ...]
    if is_aggressive:
        if not aggressive_allowed:
            raise TestnetSigningError("aggressive order styles are not permitted")
        order_type = "LIMIT"
        extra = (("timeInForce", "GTC"),)
    else:
        if not rules.limit_maker_supported:
            raise TestnetSigningError("LIMIT_MAKER is not supported by the venue rules")
        order_type = "LIMIT_MAKER"
        extra = ()

    params = (
        ("symbol", symbol),
        ("side", intent.side),
        ("type", order_type),
        *extra,
        ("quantity", quantity.canonical),
        ("price", price.canonical),
        ("newClientOrderId", client_order_id),
        ("newOrderRespType", "FULL"),
    )
    return params


def cancel_request_params(
    intent: ManagedCommandIntent,
    *,
    symbol: str,
    client_order_id: str,
) -> tuple[tuple[str, str], ...]:
    if intent.command_kind is not CommandIntentKind.CANCEL_MANAGED_ORDER:
        raise TestnetSigningError("only cancel intents may be mapped to cancel parameters")
    if intent.environment != "testnet":
        raise TestnetSigningError("cancel requests require a testnet intent")
    _validate_symbol(symbol)
    _validate_client_order_id(client_order_id)
    return (
        ("symbol", symbol),
        ("origClientOrderId", client_order_id),
    )


def _is_aggressive_order(order_style: str) -> bool:
    upper = order_style.upper()
    return "AGGRESSIVE" in upper or "TAKER" in upper


def _is_aligned(value: Decimal, minimum: Decimal, increment: Decimal) -> bool:
    return (value - minimum) % increment == 0


def _validate_symbol(symbol: str) -> None:
    if not symbol or not _SYMBOL_PATTERN.fullmatch(symbol):
        raise TestnetSigningError("symbol must be uppercase letters and digits")


def _validate_client_order_id(client_order_id: str) -> None:
    if not 1 <= len(client_order_id) <= 36 or not _CLIENT_ORDER_ID_PATTERN.fullmatch(
        client_order_id
    ):
        raise TestnetSigningError("client order id must be 1..36 characters of [A-Za-z0-9_-]")
