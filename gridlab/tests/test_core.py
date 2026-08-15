"""Core models, enums and action validation."""
from __future__ import annotations

import pytest

from gridlab.core.actions import ActionType, EngineAction, GridOrderIntent
from gridlab.core.enums import OrderType, Side, PositionSide
from gridlab.core.models import GridOrderProvenance, Order, Position


def test_side_sign_and_opposite():
    assert Side.BUY.sign == 1
    assert Side.SELL.sign == -1
    assert Side.BUY.opposite is Side.SELL
    assert Side.SELL.opposite is Side.BUY


def test_order_remaining_and_active():
    o = Order(symbol="X", side=Side.BUY, type=OrderType.LIMIT, qty=2.0, price=10.0)
    assert o.remaining_qty == 2.0
    o.filled_qty = 0.5
    assert o.remaining_qty == 1.5
    assert o.is_active


def test_place_order_requires_qty():
    with pytest.raises(ValueError):
        EngineAction(ActionType.PLACE_ORDER, side=Side.BUY, qty=0.0,
                     order_type=OrderType.LIMIT, price=10.0)


def test_limit_requires_price():
    with pytest.raises(ValueError):
        EngineAction(ActionType.PLACE_ORDER, side=Side.BUY, qty=1.0,
                     order_type=OrderType.LIMIT)


def test_stop_requires_stop_price():
    with pytest.raises(ValueError):
        EngineAction(ActionType.PLACE_ORDER, side=Side.SELL, qty=1.0,
                     order_type=OrderType.STOP)


def test_cancel_requires_id():
    with pytest.raises(ValueError):
        EngineAction(ActionType.CANCEL_ORDER)


def test_ergonomic_constructors():
    a = EngineAction.place_limit(Side.BUY, 100.0, 1.0, client_tag="grid:1")
    assert a.type is ActionType.PLACE_ORDER and a.order_type is OrderType.LIMIT
    b = EngineAction.cancel("o1")
    assert b.order_id == "o1"
    c = EngineAction.flatten()
    assert c.type is ActionType.FLATTEN


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"grid_plan_epoch_id": "", "rung_id": "buy:1", "paired_rung_id": "sell:1"},
            "grid order intent requires epoch and rung identities",
        ),
        (
            {"paired_price": 0.0},
            "grid order intent paired price must be positive",
        ),
        (
            {"role": "terminal_disposal"},
            "unsupported grid order intent role",
        ),
        (
            {"role": "paired_sell"},
            "paired sell intent requires its origin order identity",
        ),
    ],
)
def test_grid_order_intent_rejects_incomplete_or_unsupported_provenance(kwargs, message):
    defaults = {
        "grid_plan_epoch_id": "epoch:1",
        "rung_id": "buy:1",
        "paired_rung_id": "sell:1",
        "paired_price": 101.0,
        "role": "origin_buy",
    }

    with pytest.raises(ValueError, match=message):
        GridOrderIntent(**(defaults | kwargs))


def test_grid_order_intent_and_accepted_provenance_remain_identity_bound():
    intent = GridOrderIntent(
        grid_plan_epoch_id="epoch:1",
        rung_id="buy:1",
        paired_rung_id="sell:1",
        paired_price=101.0,
        role="paired_sell",
        origin_order_id="order:origin",
    )
    action = EngineAction.place_limit(Side.SELL, 101.0, 0.5, grid_intent=intent)
    provenance = GridOrderProvenance(
        run_id="run:1",
        allocation_id="allocation:1",
        grid_plan_epoch_id=intent.grid_plan_epoch_id,
        rung_id=intent.rung_id,
        paired_rung_id=intent.paired_rung_id,
        role=intent.role,
        lot_id="lot:1",
        fixed_quote_principal=50.5,
        paired_price=intent.paired_price,
        quantity_precision_provenance="venue_filter",
        origin_order_id=intent.origin_order_id,
        paired_obligation_id="obligation:1",
    )
    order = Order(
        symbol="BTCUSDT",
        side=Side.SELL,
        type=OrderType.LIMIT,
        qty=0.5,
        price=101.0,
        grid_provenance=provenance,
    )

    assert action.grid_intent is intent
    assert order.grid_provenance is provenance
    assert order.is_buy is False
    assert provenance.origin_order_id == "order:origin"
    assert provenance.paired_obligation_id == "obligation:1"


def test_place_order_requires_side():
    with pytest.raises(ValueError, match="PLACE_ORDER requires a side"):
        EngineAction(ActionType.PLACE_ORDER, qty=1.0)


def test_position_pnl():
    p = Position(symbol="X", side=PositionSide.LONG, qty=2.0, entry_price=100.0,
                 opened_at=None)
    assert p.unrealized_pnl(110.0) == pytest.approx(20.0)
    s = Position(symbol="X", side=PositionSide.SHORT, qty=2.0, entry_price=100.0,
                 opened_at=None)
    assert s.unrealized_pnl(90.0) == pytest.approx(20.0)
