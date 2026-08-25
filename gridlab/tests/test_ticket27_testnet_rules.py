from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone

import pytest

from gridlab.canonical.events import DomainTime, EventSource
from gridlab.runtime.testnet_rules import (
    TestnetDiscoveryError,
    discover_symbols,
    server_time_ms,
    venue_rules_from_exchange_info,
)


UTC = timezone.utc
SOURCE = EventSource(system="binance-testnet", stream="exchangeInfo")
OBSERVED_AT = DomainTime(datetime(2026, 8, 25, 10, 35, tzinfo=UTC))


def _price_filter() -> dict[str, object]:
    return {
        "filterType": "PRICE_FILTER",
        "minPrice": "10000.00000000",
        "maxPrice": "1000000.00000000",
        "tickSize": "0.00010000",
    }


def _lot_size() -> dict[str, object]:
    return {
        "filterType": "LOT_SIZE",
        "minQty": "0.00001000",
        "maxQty": "100.00000000",
        "stepSize": "0.00001000",
    }


def _notional_filter() -> dict[str, object]:
    return {
        "filterType": "MIN_NOTIONAL",
        "minNotional": "10.00000000",
        "maxNotional": "100000.00000000",
    }


def _good_symbol() -> dict[str, object]:
    return {
        "symbol": "BTCUSDT",
        "status": "TRADING",
        "isSpotTradingAllowed": True,
        "permissions": ["SPOT"],
        "orderTypes": ["LIMIT", "LIMIT_MAKER", "MARKET"],
        "filters": [_price_filter(), _lot_size(), _notional_filter()],
    }


def _no_limit_maker_symbol() -> dict[str, object]:
    return {
        "symbol": "ETHUSDT",
        "status": "TRADING",
        "isSpotTradingAllowed": True,
        "permissions": ["SPOT"],
        "orderTypes": ["LIMIT", "MARKET"],
        "filters": [
            {
                "filterType": "PRICE_FILTER",
                "minPrice": "1000.00000000",
                "maxPrice": "100000.00000000",
                "tickSize": "0.01000000",
            },
            {
                "filterType": "LOT_SIZE",
                "minQty": "0.00100000",
                "maxQty": "1000.00000000",
                "stepSize": "0.00100000",
            },
            {
                "filterType": "NOTIONAL",
                "minNotional": "10.00000000",
            },
        ],
    }


def _halt_symbol() -> dict[str, object]:
    return {
        "symbol": "XRPUSDT",
        "status": "HALT",
        "isSpotTradingAllowed": True,
        "permissions": ["SPOT"],
        "orderTypes": ["LIMIT", "LIMIT_MAKER", "MARKET"],
        "filters": [
            {
                "filterType": "PRICE_FILTER",
                "minPrice": "0.01000000",
                "maxPrice": "100.00000000",
                "tickSize": "0.00010000",
            },
            {
                "filterType": "LOT_SIZE",
                "minQty": "1.00000000",
                "maxQty": "1000000.00000000",
                "stepSize": "1.00000000",
            },
            {
                "filterType": "NOTIONAL",
                "minNotional": "10.00000000",
            },
        ],
    }


def exchange_info_fixture() -> dict[str, object]:
    return {
        "serverTime": 1766610905000,
        "timezone": "UTC",
        "symbols": [_halt_symbol(), _good_symbol(), _no_limit_maker_symbol()],
    }


def test_discover_symbols_returns_sorted_unique_names() -> None:
    assert discover_symbols(exchange_info_fixture()) == ("BTCUSDT", "ETHUSDT", "XRPUSDT")


def test_server_time_ms_reads_payload_and_fails_closed_when_missing() -> None:
    payload = exchange_info_fixture()
    assert server_time_ms(payload) == 1766610905000
    with pytest.raises(TestnetDiscoveryError):
        server_time_ms({})


def test_venue_rules_from_exchange_info_builds_admissible_testnet_evidence() -> None:
    evidence = venue_rules_from_exchange_info(
        exchange_info_fixture(),
        symbol="BTCUSDT",
        source=SOURCE,
        observed_at=OBSERVED_AT,
    )

    assert evidence.environment == "testnet"
    assert evidence.tick_size.canonical == "0.00010000"
    assert evidence.step_size.canonical == "0.00001000"
    assert evidence.minimum_price.canonical == "10000.00000000"
    assert evidence.maximum_price is not None
    assert evidence.maximum_price.canonical == "1000000.00000000"
    assert evidence.minimum_quantity.canonical == "0.00001000"
    assert evidence.maximum_quantity is not None
    assert evidence.maximum_quantity.canonical == "100.00000000"
    assert evidence.minimum_notional.canonical == "10.00000000"
    assert evidence.maximum_notional is not None
    assert evidence.maximum_notional.canonical == "100000.00000000"
    assert evidence.limit_maker_supported is True
    assert evidence.contradictory is False


def test_missing_limit_maker_sets_contradictory_without_raising() -> None:
    evidence = venue_rules_from_exchange_info(
        exchange_info_fixture(),
        symbol="ETHUSDT",
        source=SOURCE,
        observed_at=OBSERVED_AT,
    )

    assert evidence.limit_maker_supported is False
    assert evidence.contradictory is True


def test_halt_symbol_is_marked_contradictory() -> None:
    evidence = venue_rules_from_exchange_info(
        exchange_info_fixture(),
        symbol="XRPUSDT",
        source=SOURCE,
        observed_at=OBSERVED_AT,
    )

    assert evidence.symbol_status == "HALT"
    assert evidence.contradictory is True


def test_missing_required_filter_raises_discovery_error() -> None:
    payload = deepcopy(exchange_info_fixture())
    del payload["symbols"][1]["filters"][0]

    with pytest.raises(TestnetDiscoveryError):
        venue_rules_from_exchange_info(
            payload,
            symbol="BTCUSDT",
            source=SOURCE,
            observed_at=OBSERVED_AT,
        )


def test_unknown_symbol_raises_discovery_error() -> None:
    with pytest.raises(TestnetDiscoveryError):
        venue_rules_from_exchange_info(
            exchange_info_fixture(),
            symbol="DOGEUSDT",
            source=SOURCE,
            observed_at=OBSERVED_AT,
        )


def test_tick_size_tracks_fixture_data_changes() -> None:
    original = venue_rules_from_exchange_info(
        exchange_info_fixture(),
        symbol="BTCUSDT",
        source=SOURCE,
        observed_at=OBSERVED_AT,
    )
    payload = deepcopy(exchange_info_fixture())
    payload["symbols"][1]["filters"][0]["tickSize"] = "0.00100000"

    changed = venue_rules_from_exchange_info(
        payload,
        symbol="BTCUSDT",
        source=SOURCE,
        observed_at=OBSERVED_AT,
    )

    assert changed.tick_size.canonical != original.tick_size.canonical
    assert changed.tick_size.canonical == payload["symbols"][1]["filters"][0]["tickSize"]
