"""Exchange symbol-filter enforcement (tick size, lot size, minimums).

This is the bridge between a clean backtest and an order a real venue will
actually accept. The :class:`ExchangeQuantizer` rounds prices to the symbol's
tick size and floors quantities to its step (lot) size, then reports whether
the rounded order still clears the venue's minimum quantity and notional. The
engine applies this *before* risk checks, so the equity curve only contains
fills that Binance / Interactive Brokers would have permitted.

``preset(name)`` returns realistic filters for common spot symbols so users can
opt in with one line instead of hand-entering exchange metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from gridlab.config.models import ExchangeRulesConfig
from gridlab.core.enums import Side


_INCREMENT_EPSILON = Decimal("1e-9")


def _floor_to_increment(value: float, increment: float) -> float:
    """Floor ``value`` to the nearest lower multiple of ``increment``."""
    if increment <= 0:
        return value
    decimal_increment = Decimal(str(increment))
    units = Decimal(str(value)) / decimal_increment + _INCREMENT_EPSILON
    return float(units.to_integral_value(rounding=ROUND_FLOOR) * decimal_increment)


def _round_to_increment(value: float, increment: float) -> float:
    """Round ``value`` to the nearest multiple of ``increment``."""
    if increment <= 0:
        return value
    decimal_increment = Decimal(str(increment))
    units = Decimal(str(value)) / decimal_increment + Decimal("0.5")
    return float(units.to_integral_value(rounding=ROUND_FLOOR) * decimal_increment)


def _ceil_to_increment(value: float, increment: float) -> float:
    """Ceil ``value`` to a venue tick, tolerating binary-float edge noise."""
    if increment <= 0:
        return value
    decimal_increment = Decimal(str(increment))
    units = Decimal(str(value)) / decimal_increment - _INCREMENT_EPSILON
    return float(units.to_integral_value(rounding=ROUND_CEILING) * decimal_increment)


@dataclass(frozen=True, slots=True)
class QuantizedOrder:
    """Result of applying symbol filters to a candidate order."""

    price: float
    qty: float
    ok: bool
    reason: str = "ok"  # ok | min_qty | min_notional | zero_qty


class ExchangeQuantizer:
    """Applies a symbol's trading rules to candidate order price/qty."""

    __slots__ = ("_cfg",)

    def __init__(self, cfg: ExchangeRulesConfig) -> None:
        self._cfg = cfg

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled

    def quantize_price(self, price: float, *, side: Side | None = None) -> float:
        """Quantize with side-preserving rounding when an order side is known."""
        if side is Side.BUY:
            return _floor_to_increment(price, self._cfg.tick_size)
        if side is Side.SELL:
            return _ceil_to_increment(price, self._cfg.tick_size)
        return _round_to_increment(price, self._cfg.tick_size)

    @staticmethod
    def quantize_exact_price(
        price: Decimal,
        tick_size: Decimal,
        *,
        side: Side | None = None,
    ) -> Decimal:
        """Quantize an exact canonical price with the same directional rule."""
        if tick_size <= 0:
            raise ValueError("tick size must be positive")
        if price <= 0:
            return price
        rounding = (
            ROUND_FLOOR
            if side is Side.BUY
            else ROUND_CEILING
            if side is Side.SELL
            else ROUND_FLOOR
        )
        units = price / tick_size
        if side is None:
            units += Decimal("0.5")
        return units.to_integral_value(rounding=rounding) * tick_size

    def quantize_qty(self, qty: float) -> float:
        return _floor_to_increment(qty, self._cfg.step_size)

    def apply(
        self,
        price: float,
        qty: float,
        *,
        side: Side | None = None,
    ) -> QuantizedOrder:
        """Round price/qty and validate against the symbol minimums.

        ``price`` is the order's reference price (limit price, or the bar
        reference for market orders) used only for the min-notional check.
        """
        if not self._cfg.enabled:
            return QuantizedOrder(price=price, qty=qty, ok=True)

        q_price = self.quantize_price(price, side=side) if price > 0 else price
        q_qty = self.quantize_qty(qty)

        if q_qty <= 0:
            return QuantizedOrder(q_price, 0.0, ok=False, reason="zero_qty")
        if self._cfg.min_qty > 0 and q_qty + 1e-12 < self._cfg.min_qty:
            return QuantizedOrder(q_price, q_qty, ok=False, reason="min_qty")
        notional = q_qty * (q_price if q_price > 0 else price)
        if self._cfg.min_notional > 0 and notional + 1e-9 < self._cfg.min_notional:
            return QuantizedOrder(q_price, q_qty, ok=False, reason="min_notional")
        return QuantizedOrder(q_price, q_qty, ok=True)


# ---------------------------------------------------------------------------
# Venue presets
# ---------------------------------------------------------------------------
#
# Spot symbol filters approximated from public exchange metadata. They are
# realistic defaults for research, not a live source of truth — fetch the
# exchange's current filters before trading real size.


def _binance_spot_rules(symbol: str) -> ExchangeRulesConfig:
    presets = {
        "BTCUSDT": ExchangeRulesConfig(
            enabled=True, tick_size=0.01, step_size=0.00001, min_qty=0.00001, min_notional=5.0
        ),
        "ETHUSDT": ExchangeRulesConfig(
            enabled=True, tick_size=0.01, step_size=0.0001, min_qty=0.0001, min_notional=5.0
        ),
        "BNBUSDT": ExchangeRulesConfig(
            enabled=True, tick_size=0.01, step_size=0.001, min_qty=0.001, min_notional=5.0
        ),
        "SOLUSDT": ExchangeRulesConfig(
            enabled=True, tick_size=0.01, step_size=0.001, min_qty=0.001, min_notional=5.0
        ),
        "XRPUSDT": ExchangeRulesConfig(
            enabled=True, tick_size=0.0001, step_size=1.0, min_qty=1.0, min_notional=5.0
        ),
        # Generic USDT pair fallback (Binance default min_notional is 5 USDT).
        "_DEFAULT": ExchangeRulesConfig(
            enabled=True, tick_size=0.0001, step_size=0.0001, min_qty=0.0001, min_notional=5.0
        ),
    }
    return presets.get(symbol.upper(), presets["_DEFAULT"])


def preset(name: str, symbol: str = "") -> ExchangeRulesConfig:
    """Return exchange rules for a venue/symbol.

    ``name`` is one of ``"binance"`` / ``"binance_spot"`` or ``"ibkr"`` /
    ``"ibkr_stock"``. For Binance the ``symbol`` selects the per-pair filter
    (falling back to a generic USDT pair). Unknown names return a disabled
    config so callers can pass through user input safely.
    """
    key = name.strip().lower()
    if key in ("binance", "binance_spot"):
        return _binance_spot_rules(symbol)
    if key in ("ibkr", "ibkr_stock", "interactive_brokers"):
        # Penny tick above $1 and whole-share lots. Real IBKR has additional
        # sub-penny and commission rules supplied by outside adapters.
        return ExchangeRulesConfig(
            enabled=True,
            tick_size=0.01,
            step_size=1.0,
            min_qty=1.0,
            min_notional=1.0,
        )
    if key in ("", "none", "off"):
        return ExchangeRulesConfig(enabled=False)
    return ExchangeRulesConfig(enabled=False)


def available_presets() -> list[str]:
    return ["binance", "ibkr"]
