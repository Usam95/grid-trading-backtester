from decimal import Decimal as D
import pytest
from gridlab.canonical.quote_grid import QuoteGrid
from gridlab.runtime.testnet_quote_grid import QuoteGridSession
from gridlab.runtime.testnet import parse_execution_report


def warm(variant):
    g = QuoteGrid(variant)
    for i in range(60):
        g.close(i, D(80000), D(80000), D(80000))
    return g


@pytest.mark.parametrize("variant", ["C", "D"])
def test_buy_first_reserves_and_bound(variant):
    g = warm(variant)
    assert len(g.levels) == 12 and len(g.orders) == 3 and g.base == 0 and g.quote == 250
    for i in range(60, 68):
        bid = next(o for o in g.orders.values() if o.side == "BUY")
        g.fill(bid.key, bid.qty, bid.price, bid.price * bid.qty * D(".001"))
        g.close(i, D(80000), D(80000), D(80000))
        assert len(g.orders) <= 8 and g.quote >= 50
        assert sum(o.qty for o in g.orders.values() if o.side == "SELL") == g.base
    assert all(o.side == "SELL" for o in g.orders.values())
    sell = next(iter(g.orders.values()))
    g.fill(sell.key, sell.qty, sell.price, D(".02"))
    g.close(68, D(80000), D(80000), D(80000))
    assert any(o.side == "BUY" and o.rung == sell.rung for o in g.orders.values())


def test_adaptation_and_acknowledgement():
    c, d = warm("C"), warm("D")
    assert c.levels[-2] == 79600 and d.levels[-2] == 79760
    for g in (c, d):
        for i in range(60, 120):
            g.close(i, D(78000), D(78000), D(78000))
    assert not c.cancelling and d.cancelling == set(d.orders)
    for key in list(d.cancelling):
        d.cancelled(key)
    assert not d.orders


def test_partial_execution_and_duplicate_rejection():
    session = QuoteGridSession("C", 60000)
    g = session.grid = warm("C")
    bid = next(iter(g.orders.values()))
    data = dict(
        e="executionReport",
        s="BTCEUR",
        c=bid.key,
        i=1,
        x="TRADE",
        X="PARTIALLY_FILLED",
        l="0.0001",
        z="0.0001",
        N="EUR",
        n="0.008",
        E=60000,
        t=1,
    )
    event = parse_execution_report(data)
    session.report(event, last_price=bid.price)
    assert all(o.side == "BUY" for o in g.orders.values())
    with pytest.raises(ValueError):
        session.report(event, last_price=bid.price)
    data.update(X="FILLED", z=str(bid.qty), l=str(bid.qty - D(".0001")), t=2)
    session.report(parse_execution_report(data), last_price=bid.price)
    sell = next(o for o in g.orders.values() if o.side == "SELL")
    assert sell.qty == bid.qty and sell.price == g.levels[bid.rung + 1]


def test_quote_grid_rejects_unreconciled_events_without_mutating_the_book():
    grid = warm("C")
    bid = next(iter(grid.orders.values()))
    orders = dict(grid.orders)
    with pytest.raises(ValueError, match="invalid or duplicate fill"):
        grid.fill(bid.key, bid.qty * 2, bid.price, D(0))
    with pytest.raises(ValueError, match="limit violated"):
        grid.fill(bid.key, bid.qty, bid.price + D(1), D(0))
    with pytest.raises(ValueError, match="reconcile balances"):
        grid.fill(bid.key, bid.qty, bid.price, grid.quote)
    with pytest.raises(ValueError, match="unexpected cancellation"):
        grid.cancelled(bid.key)
    with pytest.raises(ValueError, match="missing closed minute"):
        grid.close(61, D(80000), D(80000), D(80000))
    assert grid.orders == orders
    assert grid.minute == 59 and grid.quote == D(250) and grid.base == D(0)
    assert not grid.partial and not grid.cancelling and not grid.lot_cost


def test_budget_bootstrap_and_dust():
    from gridlab.canonical.quote_grid import GridBudget

    for allocation in (D(100), D(51)):
        g = QuoteGrid("C", GridBudget(allocation=allocation, bootstrap=True, active_buys=2))
        for i in range(60):
            g.close(i, D(100), D(100), D(100))
        if allocation == 51:
            assert not g.orders
            continue
        assert len(g.orders) == 2 and not g.base
        seed = next(iter(g.orders.values()))
        assert seed.price == 100 and seed.qty * seed.price * D("1.001") <= D("6.25")
        g.fill(seed.key, seed.qty, D(99), D(".01"))
        assert g.lot_cost[seed.rung] == seed.qty * 99
        assert any(o.side == "SELL" and o.price == D("100.5") for o in g.orders.values())


def test_testnet_preview_uses_admitted_market_and_limits():
    from datetime import datetime, timezone
    from types import SimpleNamespace as NS
    from threading import Event
    from gridlab.runtime.testnet_application import (
        TestnetApplicationStartupSession,
        TestnetApplicationConfig,
    )
    from gridlab.runtime.market_data import MarketKline
    from gridlab.canonical.events import DomainTime

    time = DomainTime(datetime.now(timezone.utc))
    bars = [
        MarketKline(
            "market-kline/v1",
            f"binance-spot:BTCUSDT:kline:1m:{ms}",
            ms,
            "BTCUSDT",
            "1m",
            ms,
            ms + 59999,
            time,
            time,
            "80000",
            "80000",
            "80000",
            "80000",
            "1",
        )
        for ms in range(60000, 3660000, 60000)
    ]
    source = NS(
        config=TestnetApplicationConfig(initial_quote_allocation_usdt=D(90)),
        runtime=NS(testnet_latest_closed_klines=lambda limit: bars[-limit:]),
        market_gap_open=False,
        private_gap_open=Event(),
        venue_rules=NS(
            environment="testnet",
            contradictory=False,
            foreign_open_orders=0,
            symbol_status="TRADING",
            spot_trading_allowed=True,
            max_open_orders=2,
            tick_size=NS(decimal=D(".01")),
            step_size=NS(decimal=D(".00001")),
            minimum_notional=NS(decimal=D(5)),
        ),
    )
    preview = TestnetApplicationStartupSession.start_quote_grid_preview(source, "C")
    assert preview.grid.quote == 90 and len(preview.grid.orders) == 2
    assert all(o.qty * o.price <= 10 for o in preview.grid.orders.values())
    source.market_gap_open = True
    with pytest.raises(ValueError):
        TestnetApplicationStartupSession.start_quote_grid_preview(source, "C")
    source.market_gap_open = False
    from dataclasses import fields
    values = {field.name: getattr(source.config, field.name) for field in fields(source.config)}
    for name in (
        "max_managed_capital_usdt", "max_open_managed_orders",
        "max_order_notional_usdt", "grid_quote_principal_usdt",
    ):
        source.config = NS(**{**values, name: None})
        with pytest.raises(ValueError, match="quote grid needs"):
            TestnetApplicationStartupSession.start_quote_grid_preview(source, "C")
