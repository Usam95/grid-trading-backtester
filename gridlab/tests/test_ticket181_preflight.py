from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_safety_source import BinanceExchangeInfoEvidenceV1
from gridlab.runtime.paper_campaign_preflight import (
    PaperCampaignBudgets,
    PaperGridPreflight,
    preflight_paper_campaign,
    required_paper_campaign_budgets,
    required_launch_budgets,
    validate_paper_campaign_budgets,
)

NOW = DomainTime(datetime(2026, 12, 24, tzinfo=timezone.utc))
BUDGET = PaperCampaignBudgets(25, 6603, 110000, 256 * 1024 * 1024, 225)


@pytest.mark.parametrize("count", [1, 2, 5])
def test_required_budgets_include_each_connector_ingress_and_runner_fifo(count):
    from gridlab.runtime.paper_launch import (
        MAX_BUFFERED_MARKET_BYTES,
        MAX_BUFFERED_MARKET_FRAMES,
        _ingress_policy,
        _market_data_config,
        _market_policy,
    )

    config = _market_data_config(_market_policy())
    ingress = _ingress_policy()
    required = required_paper_campaign_budgets(count)
    assert required.queue_items == count * (
        config.max_buffered_frames
        + config.generation_mailbox_capacity
        + ingress.max_items
        + MAX_BUFFERED_MARKET_FRAMES
    )
    assert required.queue_bytes == count * (
        config.max_buffered_bytes
        + config.max_snapshot_bytes
        + ingress.max_bytes
        + MAX_BUFFERED_MARKET_BYTES
    )
    grids = tuple(grid(base, "75") for base in ("BTC", "ETH", "SOL", "BNB", "XRP")[:count])
    for field in ("queue_items", "queue_bytes"):
        with pytest.raises(ValueError, match=field):
            preflight_paper_campaign(
                grids, now=NOW, budgets=replace(required, **{field: getattr(required, field) - 1})
            )


def test_launch_budget_includes_configured_depth_snapshot_recovery():
    from gridlab.runtime.binance_public import BINANCE_DEPTH_SNAPSHOT_REQUEST_WEIGHT
    from gridlab.runtime.paper_campaign_preflight import (
        CAMPAIGN_SNAPSHOT_ATTEMPTS,
        PAPER_SAFETY_REFRESH_SECONDS,
    )
    from gridlab.runtime.paper_launch import _market_data_config, _market_policy

    config = _market_data_config(_market_policy())
    base = required_paper_campaign_budgets(1)
    required = required_launch_budgets(1)
    fixed_auxiliary = 3 + (20 + 1 + 2) + (1 + 2) + (
        1 + 60 // PAPER_SAFETY_REFRESH_SECONDS
    ) * (1 + 20)
    expected_depth_weight = (
        CAMPAIGN_SNAPSHOT_ATTEMPTS + config.max_depth_snapshot_recoveries
    ) * BINANCE_DEPTH_SNAPSHOT_REQUEST_WEIGHT

    assert config.max_depth_snapshot_recoveries == 3
    assert required.rest_weight_per_minute == (
        base.rest_weight_per_minute + fixed_auxiliary + expected_depth_weight
    )
    assert required.depth_recovery_seconds == 45
    with pytest.raises(ValueError, match="depth_recovery_seconds"):
        validate_paper_campaign_budgets(
            replace(BUDGET, depth_recovery_seconds=0),
            required,
        )


def grid(base, allocation="80"):
    symbol = base + "USDT"
    raw = json.dumps(
        {
            "symbols": [
                {
                    "symbol": symbol,
                    "status": "TRADING",
                    "baseAsset": base,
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
    ).encode()
    info = BinanceExchangeInfoEvidenceV1(
        policy_identity="sha256:" + "1" * 64,
        endpoint=f"https://data-api.binance.vision/api/v3/exchangeInfo?symbol={symbol}",
        symbol=symbol,
        received_at=NOW,
        raw_payload=raw,
        payload_sha256=hashlib.sha256(raw).hexdigest(),
        symbol_status="TRADING",
        base_asset=base,
        quote_asset="USDT",
        filter_types=("PRICE_FILTER", "LOT_SIZE", "MIN_NOTIONAL"),
    )
    return PaperGridPreflight(base, symbol, base, "USDT", Decimal(allocation), info)


def test_five_grants_must_leave_separate_fee_reserves():
    grids = tuple(grid(base, "100") for base in ("BTC", "ETH", "SOL", "BNB", "XRP"))
    with pytest.raises(ValueError, match="shared quote"):
        preflight_paper_campaign(grids, now=NOW, budgets=BUDGET)


@pytest.mark.parametrize("count", [1, 2, 5])
def test_preflight_validates_each_symbol_and_shared_capital(count):
    grids = tuple(grid(base, "75") for base in ("BTC", "ETH", "SOL", "BNB", "XRP")[:count])
    result = preflight_paper_campaign(grids, now=NOW, budgets=BUDGET)
    assert result.unallocated == Decimal(500 - 75 * count)
    assert len(result.rules) == count
    assert len({rule.source.stream for rule in result.rules}) == count
    assert result.budgets_required.connections == count


def test_preflight_rejects_mismatch_staleness_overspend_and_resource_shortage():
    btc, eth = grid("BTC"), grid("ETH")
    for grids, budgets in (
        ((replace(btc, exchange_info=eth.exchange_info),), BUDGET),
        ((replace(btc, allocation=Decimal(501)),), BUDGET),
        ((replace(btc, allocation=Decimal(10)),), BUDGET),
        ((btc, btc), BUDGET),
        ((btc, eth), replace(BUDGET, connections=1)),
        ((btc, eth), replace(BUDGET, rest_weight_per_minute=100)),
        ((btc,), replace(BUDGET, queue_bytes=1)),
    ):
        with pytest.raises(ValueError):
            preflight_paper_campaign(grids, now=NOW, budgets=budgets)
    with pytest.raises(ValueError, match="stale"):
        preflight_paper_campaign(
            (btc,), now=DomainTime(NOW.value + timedelta(seconds=31)), budgets=BUDGET
        )
