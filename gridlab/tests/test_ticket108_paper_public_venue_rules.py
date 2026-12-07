from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_safety_source import BinanceExchangeInfoEvidenceV1
from gridlab.runtime.paper_clock_venue import production_venue_rules_from_exchange_info


NOW = DomainTime(datetime(2026, 12, 7, tzinfo=timezone.utc))


def exchange_info(*, status: str = "TRADING") -> bytes:
    payload = {
        "symbols": [
            {
                "symbol": "BTCUSDT",
                "status": status,
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "isSpotTradingAllowed": True,
                "orderTypes": ["LIMIT", "LIMIT_MAKER"],
                "filters": [
                    {
                        "filterType": "PRICE_FILTER",
                        "minPrice": "0.01",
                        "maxPrice": "10000000.00",
                        "tickSize": "0.01",
                    },
                    {
                        "filterType": "LOT_SIZE",
                        "minQty": "0.00001",
                        "maxQty": "9000.00000",
                        "stepSize": "0.00001",
                    },
                    {"filterType": "MIN_NOTIONAL", "minNotional": "5.00"},
                    {"filterType": "MAX_NUM_ORDERS", "maxNumOrders": 200},
                ],
            }
        ]
    }
    return json.dumps(payload, separators=(",", ":")).encode()


def evidence(raw: bytes, *, status: str = "TRADING") -> BinanceExchangeInfoEvidenceV1:
    return BinanceExchangeInfoEvidenceV1(
        policy_identity="sha256:" + "1" * 64,
        endpoint="https://data-api.binance.vision/api/v3/exchangeInfo?symbol=BTCUSDT",
        symbol="BTCUSDT",
        received_at=NOW,
        raw_payload=raw,
        payload_sha256=hashlib.sha256(raw).hexdigest(),
        symbol_status=status,
        base_asset="BTC",
        quote_asset="USDT",
        filter_types=("PRICE_FILTER", "LOT_SIZE", "MIN_NOTIONAL", "MAX_NUM_ORDERS"),
    )


def test_public_exchange_info_becomes_exact_production_venue_rules():
    item = evidence(exchange_info())

    rules = production_venue_rules_from_exchange_info(item)

    assert rules.environment == "production"
    assert rules.tick_size.decimal == Decimal("0.01")
    assert rules.step_size.decimal == Decimal("0.00001")
    assert rules.minimum_notional.decimal == Decimal("5.00")
    assert rules.minimum_quantity.decimal == Decimal("0.00001")
    assert rules.max_open_orders == 200
    assert rules.observed_at == NOW
    assert rules.source.system == "binance-public"
    assert item.identity in rules.source.stream
    assert rules.spot_trading_allowed is True
    assert rules.limit_maker_supported is True
    assert rules.contradictory is False


def test_public_exchange_info_rejects_mismatched_summary_and_nontrading_symbol():
    raw = exchange_info(status="BREAK")
    item = evidence(raw, status="TRADING")

    with pytest.raises(ValueError, match="summary differs"):
        production_venue_rules_from_exchange_info(item)

    nontrading = evidence(raw, status="BREAK")
    with pytest.raises(ValueError, match="TRADING"):
        production_venue_rules_from_exchange_info(nontrading)
