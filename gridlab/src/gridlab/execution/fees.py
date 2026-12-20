"""Maker/taker fee model.

Resting limit orders that fill are charged the maker fee; market orders and
triggered stop orders pay the taker fee. Modeling these separately matters a
lot for grid trading, where the entire edge can be a few basis points per
round-trip and most fills are maker fills.
"""

from __future__ import annotations

from gridlab.config.models import FeeConfig
from gridlab.core.enums import Liquidity
from gridlab.core.enums import Side


class FeeModel:
    __slots__ = ("_cfg",)

    def __init__(self, cfg: FeeConfig) -> None:
        self._cfg = cfg

    def rate(self, liquidity: Liquidity) -> float:
        return self._cfg.maker if liquidity is Liquidity.MAKER else self._cfg.taker

    def fee(self, notional: float, liquidity: Liquidity) -> float:
        """Fee in quote currency for a fill of the given notional."""
        return abs(notional) * self.rate(liquidity)

    def native_fee(
        self,
        *,
        side: Side,
        quantity: float,
        price: float,
        liquidity: Liquidity,
        base_asset: str | None,
        quote_asset: str,
    ) -> tuple[float, str]:
        """Return the charged native quantity and its declared asset."""
        if side is Side.BUY and self._cfg.buy_fee_asset == "base":
            if not base_asset:
                raise ValueError("base fee asset is not declared")
            return quantity * self.rate(liquidity), base_asset
        return self.fee(price * quantity, liquidity), quote_asset
