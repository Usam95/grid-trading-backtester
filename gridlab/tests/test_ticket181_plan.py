from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.market_data import MarketKline
from gridlab.runtime.paper_campaign_plan import PaperGridWarmup, build_paper_campaign_plans
from gridlab.runtime.paper_campaign_preflight import preflight_paper_campaign
from gridlab.runtime.paper_launch import (
    derive_engineering_paper_shakedown_epoch,
    engineering_paper_shakedown_configuration,
    engineering_paper_shakedown_execution_policy,
)
from test_ticket181_preflight import BUDGET, NOW, grid


def warmup(symbol, scale=Decimal(1)):
    candles = []
    for i in range(5):
        opened = NOW.value - timedelta(minutes=5 - i)
        ms = int(opened.timestamp() * 1000)
        close = ms + 59_999

        def price(value):
            return format(Decimal(value) * scale, "f")

        candles.append(
            MarketKline(
                schema_version="market-kline/v1",
                source_event_key=f"binance-spot:{symbol}:kline:1m:{ms}",
                source_sequence=ms,
                symbol=symbol,
                interval="1m",
                open_time_ms=ms,
                close_time_ms=close,
                event_time=DomainTime(opened + timedelta(minutes=1)),
                received_time=DomainTime(opened + timedelta(minutes=1)),
                open=price("100"),
                high=price("100.1"),
                low=price("99.9"),
                close=price("100"),
                volume="1",
            )
        )
    return PaperGridWarmup(symbol, "generation-" + symbol, tuple(candles))


def test_single_grid_matches_ticket108_canonical_activation():
    btc = grid("BTC", "400")
    preflight = preflight_paper_campaign((btc,), now=NOW, budgets=BUDGET)
    window = warmup(btc.symbol)
    (plan,) = build_paper_campaign_plans(preflight, (window,), now=NOW)
    policy = engineering_paper_shakedown_execution_policy()
    config = engineering_paper_shakedown_configuration(
        reference_price=window.candles[-1].candle_bar.close,
        execution_policy_identity=policy.identity,
    )
    expected = derive_engineering_paper_shakedown_epoch(
        configuration=config,
        candles=tuple(c.candle_bar for c in window.candles),
        decision_time=NOW,
        generation_identity=window.generation_identity,
        venue_rules=preflight.rules[0],
    )
    assert plan.configuration == config
    assert plan.execution_policy == policy
    assert plan.activation == expected


def test_five_grids_use_distinct_prices_and_generations():
    grids = tuple(grid(base, "75") for base in ("BTC", "ETH", "SOL", "BNB", "XRP"))
    preflight = preflight_paper_campaign(grids, now=NOW, budgets=BUDGET)
    windows = tuple(warmup(g.symbol, Decimal(i)) for i, g in enumerate(grids, 1))
    plans = build_paper_campaign_plans(preflight, windows, now=NOW)
    assert [p.configuration.symbol for p in plans] == [g.symbol for g in grids]
    assert len({p.activation.epoch.epoch_id for p in plans}) == 5
    prices = [tuple(r.price.decimal for r in p.activation.epoch.plan.rungs) for p in plans]
    assert all(max(lower) < min(upper) for lower, upper in zip(prices, prices[1:]))
    assert [p.activation.epoch.observation.reference_price.decimal for p in plans] == [
        Decimal(100 * i) for i in range(1, 6)
    ]
    with pytest.raises(ValueError, match="symbol"):
        build_paper_campaign_plans(
            preflight, (replace(windows[0], candles=windows[1].candles), *windows[1:]), now=NOW
        )
