import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BinanceHttpResponse,
    BinancePublicMarketDataEnvironment,
    UrllibBinancePublicKlineRestTransport,
)
from gridlab.runtime.paper_campaign import CampaignPreview
from gridlab.runtime.paper_campaign_history import (
    build_paper_campaign_preview,
    prepare_paper_campaign,
)
from test_ticket181_preflight import BUDGET

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")


class PublicFixture:
    def __init__(self):
        self.calls = []

    def get(self, *, path, timeout_seconds, max_response_bytes):
        self.calls.append(path)
        if path == "/api/v3/time":
            data = {"serverTime": int(NOW.timestamp() * 1000)}
        else:
            symbol = path.split("=")[-1]
            data = {
                "symbols": [
                    {
                        "symbol": symbol,
                        "status": "TRADING",
                        "baseAsset": symbol.removesuffix("USDT"),
                        "quoteAsset": "USDT",
                        "isSpotTradingAllowed": True,
                        "orderTypes": ["LIMIT", "LIMIT_MAKER"],
                        "filters": [
                            {
                                "filterType": "PRICE_FILTER",
                                "minPrice": "0.01",
                                "maxPrice": "10000000",
                                "tickSize": "0.01",
                            },
                            {
                                "filterType": "LOT_SIZE",
                                "minQty": "0.00001",
                                "maxQty": "9000",
                                "stepSize": "0.00001",
                            },
                            {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
                        ],
                    }
                ]
            }
        return BinanceHttpResponse(200, {}, json.dumps(data).encode())

    def get_klines(self, *, symbol, interval, limit, timeout_seconds, max_response_bytes):
        self.calls.append((symbol, interval, limit))
        price = 100 * (SYMBOLS.index(symbol) + 1)
        rows = []
        for i in range(-5, 1):
            opened = int((NOW + timedelta(minutes=i)).timestamp() * 1000)
            rows.append(
                [
                    opened,
                    str(price),
                    str(price + 1),
                    str(price - 1),
                    str(price),
                    "1",
                    opened + 59999,
                    "1",
                    1,
                    "1",
                    "1",
                    "0",
                ]
            )
        return BinanceHttpResponse(200, {}, json.dumps(rows).encode())


def options(transport):
    return dict(
        budgets=BUDGET,
        duration_ms=60_000,
        safety_transport=transport,
        kline_transport=transport,
        wall_clock=lambda: DomainTime(NOW),
        monotonic=lambda: 0.0,
    )


@pytest.mark.parametrize("count", [1, 2, 5])
def test_real_preview_binds_distinct_public_history_and_rules(count):
    transport = PublicFixture()
    prepared = prepare_paper_campaign(
        "campaign", {s: Decimal(75) for s in SYMBOLS[:count]}, **options(transport)
    )
    assert isinstance(prepared.preview, CampaignPreview)
    assert [p.symbol for p in prepared.preview.plans] == list(SYMBOLS[:count])
    assert len({p.generation_identity for p in prepared.preview.plans}) == count
    assert [
        p.activation.epoch.observation.reference_price.decimal for p in prepared.preview.plans
    ] == [Decimal(100 * i) for i in range(1, count + 1)]
    assert len(transport.calls) == 3 + 3 * count
    assert all(len(h.candles) == 5 for h in prepared.histories)


def test_five_grid_launch_counts_public_requests_beyond_aggregate_trades():
    from dataclasses import replace
    from gridlab.runtime.paper_campaign_preflight import required_launch_budgets

    required = required_launch_budgets(5)
    assert required.rest_weight_per_minute == 3 + 5 * (960 + 2 * 50 + 4 * 21 + 23 + 3)
    assert required.connections == 25
    transport = PublicFixture()
    for field in ("rest_weight_per_minute", "connections"):
        opts = options(transport)
        opts["budgets"] = replace(required, **{field: getattr(required, field) - 1})
        with pytest.raises(ValueError, match=field):
            prepare_paper_campaign("campaign", {s: Decimal(75) for s in SYMBOLS}, **opts)
    assert not transport.calls


def test_invalid_requests_fail_before_transport_and_testnet_is_rejected():
    transport = PublicFixture()
    with pytest.raises(ValueError):
        build_paper_campaign_preview("campaign", {"BADUSDT": Decimal(100)}, **options(transport))
    assert not transport.calls
    opts = options(transport)
    opts["kline_transport"] = UrllibBinancePublicKlineRestTransport(
        market_data_environment=BinancePublicMarketDataEnvironment.TESTNET
    )
    with pytest.raises(ValueError, match="production"):
        build_paper_campaign_preview("campaign", {"BTCUSDT": Decimal(100)}, **opts)
    assert not transport.calls
