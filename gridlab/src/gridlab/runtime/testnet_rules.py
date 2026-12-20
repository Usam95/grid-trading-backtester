from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.values import ExactDecimal

if TYPE_CHECKING:
    from gridlab.runtime.testnet_private_api import BinanceSpotTestnetRestApi, TestnetRestEvidence


class TestnetDiscoveryError(ValueError):
    __test__ = False

    pass


def testnet_exchange_info_source(symbol: str) -> EventSource:
    return EventSource("binance-testnet", f"exchangeInfo:{symbol}")


def discover_symbols(exchange_info: Mapping[str, Any]) -> tuple[str, ...]:
    symbols = _require_sequence(exchange_info, "symbols")
    discovered: set[str] = set()
    for item in symbols:
        symbol_entry = _require_mapping(item, "symbols entry")
        symbol = symbol_entry.get("symbol")
        if not isinstance(symbol, str) or not symbol:
            raise TestnetDiscoveryError("exchangeInfo symbols entries require a symbol name")
        discovered.add(symbol)
    return tuple(sorted(discovered))


def server_time_ms(payload: Mapping[str, Any]) -> int:
    if "serverTime" not in payload:
        raise TestnetDiscoveryError("serverTime is required")
    server_time = payload["serverTime"]
    if not isinstance(server_time, int) or isinstance(server_time, bool):
        raise TestnetDiscoveryError("serverTime must be an integer")
    return server_time


@dataclass(frozen=True, slots=True)
class TestnetVenueDiscoveryEvidence:
    """Normalized venue rules together with their exact public REST evidence."""

    server_time_ms: int
    server_time_response: TestnetRestEvidence
    exchange_info_response: TestnetRestEvidence
    symbols: tuple[str, ...]
    symbol: str
    venue_rules: VenueRuleEvidence


def discover_testnet_venue_rules(
    api: BinanceSpotTestnetRestApi,
    *,
    symbol: str,
    source: EventSource,
) -> TestnetVenueDiscoveryEvidence:
    """Fetch Testnet public time and symbol rules through bounded safe GETs.

    The REST evidence objects retain both parsed bodies and exact raw response
    bytes. Rule observation time is the local receipt time of ``exchangeInfo``;
    the separate server-time fact is retained for clock/provenance checks.
    """

    if not isinstance(symbol, str) or not symbol:
        raise TestnetDiscoveryError("Testnet rule discovery requires a symbol")
    server_response = api.server_time()
    timestamp_ms = server_time_ms(_require_mapping(server_response.body, "server-time response"))
    try:
        # Validate that the exchange's millisecond timestamp is representable.
        datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise TestnetDiscoveryError("serverTime is outside the supported time range") from exc

    exchange_response = api.exchange_info(symbol=symbol)
    exchange_payload = _require_mapping(exchange_response.body, "exchangeInfo response")
    symbols = discover_symbols(exchange_payload)
    venue_rules = venue_rules_from_exchange_info(
        exchange_payload,
        symbol=symbol,
        source=source,
        observed_at=exchange_response.received_at,
        environment="testnet",
    )
    return TestnetVenueDiscoveryEvidence(
        server_time_ms=timestamp_ms,
        server_time_response=server_response,
        exchange_info_response=exchange_response,
        symbols=symbols,
        symbol=symbol,
        venue_rules=venue_rules,
    )


def venue_rules_from_exchange_info(
    exchange_info: Mapping[str, Any],
    *,
    symbol: str,
    source: EventSource,
    observed_at: DomainTime,
    environment: str = "testnet",
) -> VenueRuleEvidence:
    if environment not in {"production", "testnet"}:
        raise TestnetDiscoveryError("venue-rule environment must be production or testnet")
    symbol_entry = _symbol_entry(exchange_info, symbol)
    filters = _require_sequence(symbol_entry, "filters")
    filter_map = _filters_by_type(filters)

    price_filter = _require_filter(filter_map, "PRICE_FILTER")
    lot_size = _require_filter(filter_map, "LOT_SIZE")
    notional_filter = _select_notional_filter(filter_map)

    tick_size = _parse_required_decimal(
        price_filter,
        "tickSize",
        kind="price_increment",
        context="PRICE_FILTER tickSize",
    )
    step_size = _parse_required_decimal(
        lot_size,
        "stepSize",
        kind="quantity_increment",
        context="LOT_SIZE stepSize",
    )
    minimum_price = _parse_required_decimal(
        price_filter,
        "minPrice",
        kind="price",
        context="PRICE_FILTER minPrice",
    )
    maximum_price = _parse_optional_decimal(
        price_filter,
        "maxPrice",
        kind="price",
        context="PRICE_FILTER maxPrice",
    )
    minimum_quantity = _parse_required_decimal(
        lot_size,
        "minQty",
        kind="base_quantity",
        context="LOT_SIZE minQty",
    )
    maximum_quantity = _parse_optional_decimal(
        lot_size,
        "maxQty",
        kind="base_quantity",
        context="LOT_SIZE maxQty",
    )
    minimum_notional = _parse_required_decimal(
        notional_filter,
        "minNotional",
        kind="quote_quantity",
        context=f"{notional_filter['filterType']} minNotional",
    )
    maximum_notional = _parse_optional_decimal(
        notional_filter,
        "maxNotional",
        kind="quote_quantity",
        context=f"{notional_filter['filterType']} maxNotional",
    )

    max_open_orders = None
    if "MAX_NUM_ORDERS" in filter_map:
        max_orders_filter = filter_map["MAX_NUM_ORDERS"]
        raw_max_orders = max_orders_filter.get("maxNumOrders")
        if raw_max_orders is None:
            raise TestnetDiscoveryError("MAX_NUM_ORDERS requires maxNumOrders")
        if not isinstance(raw_max_orders, int) or isinstance(raw_max_orders, bool):
            raise TestnetDiscoveryError("maxNumOrders must be an integer")
        max_open_orders = raw_max_orders

    symbol_status = symbol_entry.get("status")
    if not isinstance(symbol_status, str) or not symbol_status:
        raise TestnetDiscoveryError("symbol status is required")
    permissions = symbol_entry.get("permissions", [])
    if not isinstance(permissions, Sequence) or isinstance(permissions, (str, bytes)):
        raise TestnetDiscoveryError("permissions must be a sequence")
    spot_trading_allowed = bool(symbol_entry.get("isSpotTradingAllowed", "SPOT" in permissions))
    order_types = symbol_entry.get("orderTypes", [])
    if not isinstance(order_types, Sequence) or isinstance(order_types, (str, bytes)):
        raise TestnetDiscoveryError("orderTypes must be a sequence")
    limit_maker_supported = "LIMIT_MAKER" in order_types

    contradictory = (
        symbol_status != "TRADING" or not spot_trading_allowed or not limit_maker_supported
    )

    try:
        return VenueRuleEvidence(
            schema_version="venue-rules/v1",
            source=source,
            observed_at=observed_at,
            environment=environment,
            tick_size=tick_size,
            step_size=step_size,
            minimum_price=minimum_price,
            maximum_price=maximum_price,
            minimum_quantity=minimum_quantity,
            maximum_quantity=maximum_quantity,
            minimum_notional=minimum_notional,
            maximum_notional=maximum_notional,
            max_open_orders=max_open_orders,
            foreign_open_orders=0,
            symbol_status=symbol_status,
            spot_trading_allowed=spot_trading_allowed,
            limit_maker_supported=limit_maker_supported,
            contradictory=contradictory,
        )
    except (TypeError, ValueError) as exc:
        raise TestnetDiscoveryError(str(exc)) from exc


def _symbol_entry(exchange_info: Mapping[str, Any], symbol: str) -> Mapping[str, Any]:
    symbols = _require_sequence(exchange_info, "symbols")
    for item in symbols:
        symbol_entry = _require_mapping(item, "symbols entry")
        if symbol_entry.get("symbol") == symbol:
            return symbol_entry
    raise TestnetDiscoveryError(f"symbol {symbol!r} not found in exchangeInfo")


def _filters_by_type(filters: Sequence[Any]) -> dict[str, Mapping[str, Any]]:
    result: dict[str, Mapping[str, Any]] = {}
    for item in filters:
        filter_entry = _require_mapping(item, "filter")
        filter_type = filter_entry.get("filterType")
        if not isinstance(filter_type, str) or not filter_type:
            raise TestnetDiscoveryError("filterType is required")
        if filter_type in result:
            raise TestnetDiscoveryError(f"duplicate filterType {filter_type!r}")
        result[filter_type] = filter_entry
    return result


def _select_notional_filter(filters: Mapping[str, Mapping[str, Any]]) -> Mapping[str, Any]:
    if "NOTIONAL" in filters:
        return filters["NOTIONAL"]
    if "MIN_NOTIONAL" in filters:
        return filters["MIN_NOTIONAL"]
    raise TestnetDiscoveryError("notional filter is required")


def _require_filter(
    filters: Mapping[str, Mapping[str, Any]],
    filter_type: str,
) -> Mapping[str, Any]:
    if filter_type not in filters:
        raise TestnetDiscoveryError(f"{filter_type} filter is required")
    return filters[filter_type]


def _parse_required_decimal(
    payload: Mapping[str, Any],
    field: str,
    *,
    kind: str,
    context: str,
) -> ExactDecimal:
    raw_value = payload.get(field)
    if raw_value is None:
        raise TestnetDiscoveryError(f"{context} is required")
    return _parse_exact_decimal(raw_value=raw_value, kind=kind, context=context)


def _parse_optional_decimal(
    payload: Mapping[str, Any],
    field: str,
    *,
    kind: str,
    context: str,
) -> ExactDecimal | None:
    raw_value = payload.get(field)
    if raw_value is None:
        return None
    parsed = _parse_exact_decimal(raw_value=raw_value, kind=kind, context=context)
    if parsed.decimal == 0:
        return None
    return parsed


def _parse_exact_decimal(*, raw_value: Any, kind: str, context: str) -> ExactDecimal:
    if not isinstance(raw_value, str):
        raise TestnetDiscoveryError(f"{context} must be a decimal string")
    try:
        return ExactDecimal.parse(raw_value, kind=kind)
    except (TypeError, ValueError) as exc:
        raise TestnetDiscoveryError(f"{context} is invalid") from exc


def _require_sequence(payload: Mapping[str, Any], field: str) -> Sequence[Any]:
    if field not in payload:
        raise TestnetDiscoveryError(f"{field} is required")
    value = payload[field]
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise TestnetDiscoveryError(f"{field} must be a sequence")
    return value


def _require_mapping(value: Any, context: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TestnetDiscoveryError(f"{context} must be a mapping")
    return value
