import math

import pytest
from test_properties import _fill
from gridlab.accounting.ledger import Ledger, SpotInventoryViolation
from gridlab.core.enums import Side, MarketType


def test_positive_spot_dust_is_still_owned_until_disposal():
    ledger = Ledger(1000, MarketType.SPOT, "X")
    ledger.apply_fill(_fill(Side.BUY, 1, 1e-16, 0), bar_index=0)
    assert ledger.long_qty == 1e-16
    ledger.apply_fill(_fill(Side.SELL, 1, 1e-16, 0), bar_index=0)
    assert ledger.long_qty == ledger.short_qty == 0
    assert ledger.closed_trades[0].qty == 1e-16


def test_selling_every_lot_cannot_create_a_rounding_short():
    ledger = Ledger(1000, MarketType.SPOT, "X")
    for value in (5, 10, -1, -1, -1, -4, -7.556435304066846, 5, 3.976665566788166):
        ledger.apply_fill(
            _fill(Side.BUY if value > 0 else Side.SELL, 1, abs(value), 0), bar_index=0
        )
    ledger.apply_fill(_fill(Side.SELL, 1, ledger.long_qty, 0), bar_index=0)
    assert ledger.long_qty == ledger.short_qty == 0
    assert len(ledger.closed_trades) == 9
    assert not ledger.apply_fill(_fill(Side.BUY, 1, 1, 0), bar_index=0)
    assert ledger.long_qty == 1


@pytest.mark.parametrize("quantity", [math.nextafter(1.0, math.inf), 1.0000000000005])
def test_spot_oversell_never_creates_proceeds(quantity):
    ledger = Ledger(1000, MarketType.SPOT, "X")
    ledger.apply_fill(_fill(Side.BUY, 1, 1, 0), bar_index=0)
    with pytest.raises(SpotInventoryViolation):
        ledger.apply_fill(_fill(Side.SELL, 1, quantity, 0), bar_index=0)
    assert ledger.cash == 999 and ledger.long_qty == 1 and not ledger.closed_trades


@pytest.mark.parametrize("field", ["price", "qty", "fee"])
@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_nonfinite_fill_is_atomic(field, value):
    from dataclasses import replace

    ledger = Ledger(1000, MarketType.SPOT, "X")
    with pytest.raises(ValueError):
        ledger.apply_fill(replace(_fill(Side.BUY, 1, 1, 0), **{field: value}), bar_index=0)
    assert ledger.cash == 1000 and ledger.long_qty == ledger.fees_paid == 0
