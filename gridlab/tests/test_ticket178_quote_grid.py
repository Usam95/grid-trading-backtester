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
