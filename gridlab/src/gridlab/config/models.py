"""Frozen configuration objects describing market microstructure and risk.

All configs are immutable (frozen dataclasses) so a run's parameters cannot be
mutated mid-backtest, and so they hash/serialize cleanly for caching and for
the research layer (grid search / walk-forward).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from gridlab.core.enums import FillMode, PositionSide
from gridlab.canonical._identity import content_identity
from gridlab.config.regime import RegimeAdaptationConfig


# ---------------------------------------------------------------------------
# Fees
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class FeeConfig:
    """Maker/taker fees as fractions (e.g. 0.001 == 0.10%).

    Limit orders that rest and get filled are charged the maker fee; market and
    triggered stop orders are charged the taker fee. This is the single biggest
    correctness gap fixed relative to a flat-fee model.
    """
    maker: float = 0.0002
    taker: float = 0.0005
    # A received-base fee is supported for buys. Sells remain quote-denominated;
    # debiting extra base on a sell needs a separately funded obligation.
    buy_fee_asset: Literal["quote", "base"] = "quote"

    def __post_init__(self) -> None:
        if self.maker < 0 or self.taker < 0:
            raise ValueError("fees must be non-negative")
        if self.buy_fee_asset not in {"quote", "base"}:
            raise ValueError("buy fee asset must be quote or base")
        if self.buy_fee_asset == "base" and (self.maker >= 1 or self.taker >= 1):
            raise ValueError("base-denominated buy fee rate must be below one")


# ---------------------------------------------------------------------------
# Slippage / spread
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class SlippageConfig:
    """Slippage applied to *market* and *triggered stop* fills only.

    Resting limit orders fill at their limit price (no slippage) — that's the
    whole point of a limit order. `spread_frac` models half the bid/ask spread;
    `impact_frac` models size-independent market-impact slippage. Both are
    fractions of price and are applied adversely (buy higher, sell lower).
    """
    spread_frac: float = 0.0
    impact_frac: float = 0.0005

    def __post_init__(self) -> None:
        if self.spread_frac < 0 or self.impact_frac < 0:
            raise ValueError("slippage components must be non-negative")


# ---------------------------------------------------------------------------
# Fill model
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class FillConfig:
    """How intrabar fills are resolved.

    OPTIMISTIC: an order is eligible the same bar it is placed and fills if the
        bar's range touches its price. Fast, but optimistic — documented bias.
    CONSERVATIVE: an order becomes eligible only on the bar AFTER it was placed,
        and within a bar the engine processes the adverse leg first (sells then
        buys for a falling bar, etc.). Removes the worst of the lookahead bias.

    `fill_on_touch` controls whether price == level counts as a fill (True) or
    strict penetration is required (False).
    """
    mode: FillMode = FillMode.CONSERVATIVE
    fill_on_touch: bool = True
    # If a bar gaps through a limit price, fill at the (better) open price
    # rather than the limit price. Realistic for gap opens.
    fill_gaps_at_open: bool = True
    # Partial fills: cap the base qty filled per bar per order at this fraction
    # of the bar's volume. None = unlimited (always full fill). This is a coarse
    # but useful liquidity model for thinly traded markets.
    participation: Optional[float] = None

    def __post_init__(self) -> None:
        if self.participation is not None and self.participation <= 0:
            raise ValueError("participation must be > 0 or None")


# ---------------------------------------------------------------------------
# Exchange trading rules (symbol filters)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ExchangeRulesConfig:
    """Exchange symbol filters: price/qty rounding and minimum order size.

    Real venues (Binance spot, Interactive Brokers) reject orders that violate
    a symbol's tick size (price increment), step/lot size (qty increment),
    minimum quantity, or minimum notional. A grid backtest that ignores these
    silently models orders the exchange would never accept — making the result
    untradeable. When ``enabled`` the engine rounds every order's price to
    ``tick_size`` and floors its quantity to ``step_size`` before risk checks,
    then drops the order if it falls below ``min_qty`` / ``min_notional``.

    All values are in the symbol's own units. ``tick_size``/``step_size`` of 0
    mean "no rounding on that axis". Defaults are off so existing runs are
    unchanged; use :func:`gridlab.execution.exchange_rules.preset` for venues.
    """
    enabled: bool = False
    tick_size: float = 0.0       # price increment (e.g. 0.01 USDT)
    step_size: float = 0.0       # base-qty increment / lot size (e.g. 0.00001 BTC)
    min_qty: float = 0.0         # minimum base quantity per order
    min_notional: float = 0.0    # minimum quote notional per order

    def __post_init__(self) -> None:
        for name in ("tick_size", "step_size", "min_qty", "min_notional"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be non-negative")


# ---------------------------------------------------------------------------
# Margin / leverage / liquidation (futures)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class MarginConfig:
    """Leverage and liquidation settings. Ignored for SPOT markets."""
    leverage: float = 1.0
    maintenance_margin_frac: float = 0.005   # 0.5% maintenance margin
    liquidation_fee_frac: float = 0.0        # extra fee on forced liquidation
    allow_short: bool = False

    def __post_init__(self) -> None:
        if self.leverage < 1.0:
            raise ValueError("leverage must be >= 1.0")
        if not 0 <= self.maintenance_margin_frac < 1:
            raise ValueError("maintenance_margin_frac must be in [0, 1)")


# ---------------------------------------------------------------------------
# Bootstrap (initial inventory)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class BootstrapConfig:
    """Seed initial inventory so a neutral/long grid can sell from bar 0.

    `base_fraction` of starting equity is converted to base inventory at the
    first candle's price (charged a taker fee). This inventory is registered
    with the ledger so the trade list and equity curve agree (a bug in the old
    engine where bootstrap inventory bypassed the trade builder).
    """
    base_fraction: float = 0.0     # 0.0 == start flat; 0.5 == half in base
    side: PositionSide = PositionSide.LONG

    def __post_init__(self) -> None:
        if not 0 <= self.base_fraction <= 1:
            raise ValueError("base_fraction must be in [0, 1]")


# ---------------------------------------------------------------------------
# Constraints (inventory / exposure caps)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ConstraintConfig:
    """Risk caps enforced before an order is accepted."""
    max_base_inventory: Optional[float] = None     # absolute base units
    max_gross_exposure_frac: Optional[float] = None  # |notional| / equity cap
    max_open_orders: Optional[int] = None
    min_order_qty: float = 0.0
    min_notional: float = 0.0
    allow_negative_cash: bool = False


# ---------------------------------------------------------------------------
# Sizing (default order size policy when strategy doesn't override)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class SizingConfig:
    """Default per-rung sizing. Strategies/policies may override per order."""
    mode: str = "fixed_quote"     # fixed_base | fixed_quote | percent_equity
    value: float = 50.0           # base units, quote units, or fraction
    # Martingale multiplier for averaging-down rungs (1.0 == off).
    martingale_factor: float = 1.0
    max_martingale_steps: int = 0   # ruin guard; 0 == unlimited disabled


# ---------------------------------------------------------------------------
# Grid geometry config
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class GridConfig:
    """High-level description of the grid the GridStrategy should run."""
    levels: int = 10
    lower: Optional[float] = None    # absolute lower bound (static grid)
    upper: Optional[float] = None    # absolute upper bound (static grid)
    spacing: str = "arithmetic"      # arithmetic | geometric | atr
    direction: str = "neutral"       # neutral | long | short
    # Adaptive grids: derive range from rolling window / ATR instead of fixed bounds
    adaptive: bool = False
    adaptation_mode: Optional[str] = None
    # Explicit range-derivation policy for adaptive grids. ``None`` falls back
    # to "atr" only when spacing is also "atr", and "rolling" otherwise — but
    # callers that want a specific policy (independent of spacing) should set
    # this explicitly rather than relying on that inference.
    range_policy: Optional[str] = None   # "rolling" | "atr" | None (infer)
    lookback: int = 100
    atr_period: int = 14
    atr_mult: float = 2.0
    recenter_drift_frac: float = 0.0   # >0 enables recentre when price drifts out
    regime: Optional[RegimeAdaptationConfig] = None
    take_profit_frac: float = 0.0      # per-rung TP offset (0 == grid-paired exits)
    stop_loss_frac: float = 0.0        # global SL as fraction below/above range

    def _legacy_adaptive_fields_are_default(self) -> bool:
        return (
            self.range_policy is None
            and self.lookback == 100
            and self.atr_period == 14
            and self.atr_mult == 2.0
            and self.recenter_drift_frac == 0.0
        )

    def _coerce_regime(self) -> Optional[RegimeAdaptationConfig]:
        regime = self.regime
        if regime is None or isinstance(regime, RegimeAdaptationConfig):
            return regime
        if isinstance(regime, dict):
            return RegimeAdaptationConfig(**regime)
        raise TypeError("regime must be a RegimeAdaptationConfig or mapping")

    def _resolved_adaptation_mode(self) -> str:
        if self.adaptation_mode is not None:
            return self.adaptation_mode
        return "legacy_price_drift" if self.adaptive else "fixed"

    @property
    def effective_adaptation_mode(self) -> str:
        return self._resolved_adaptation_mode()

    def __post_init__(self) -> None:
        if self.levels < 2:
            raise ValueError("grid needs at least 2 levels")
        if not self.adaptive and (self.lower is None or self.upper is None):
            raise ValueError("static grid requires lower and upper bounds")
        if self.lower is not None and self.upper is not None and self.lower >= self.upper:
            raise ValueError("lower must be < upper")
        if self.direction not in ("neutral", "long", "short"):
            raise ValueError("direction must be neutral|long|short")
        if self.spacing not in ("arithmetic", "geometric", "atr"):
            raise ValueError("spacing must be arithmetic|geometric|atr")
        if self.range_policy is not None and self.range_policy not in ("rolling", "atr"):
            raise ValueError("range_policy must be rolling|atr")
        regime = self._coerce_regime()
        if regime is not self.regime:
            object.__setattr__(self, "regime", regime)
        adaptation_mode = self.adaptation_mode
        if adaptation_mode is not None and adaptation_mode not in (
            "fixed",
            "legacy_price_drift",
            "regime_aware",
        ):
            raise ValueError(
                "adaptation_mode must be fixed|legacy_price_drift|regime_aware"
            )
        mode = self._resolved_adaptation_mode()
        explicit_mode = adaptation_mode is not None
        if not explicit_mode and regime is not None:
            raise ValueError(
                "regime configuration requires adaptation_mode='regime_aware'"
            )
        if mode == "fixed":
            if self.adaptive:
                raise ValueError(
                    "adaptation_mode='fixed' cannot be combined with adaptive=True"
                )
            if self.regime is not None:
                raise ValueError("adaptation_mode='fixed' cannot include regime configuration")
            if explicit_mode and not self._legacy_adaptive_fields_are_default():
                raise ValueError(
                    "adaptation_mode='fixed' cannot be combined with legacy adaptive fields"
                )
        elif mode == "legacy_price_drift":
            if self.regime is not None:
                raise ValueError(
                    "adaptation_mode='legacy_price_drift' cannot include regime configuration"
                )
            if not self.adaptive:
                raise ValueError(
                    "adaptation_mode='legacy_price_drift' requires adaptive=True"
                )
        else:
            if self.adaptive:
                raise ValueError(
                    "adaptation_mode='regime_aware' cannot be combined with adaptive=True"
                )
            if self.regime is None:
                raise ValueError(
                    "adaptation_mode='regime_aware' requires regime configuration"
                )
            if not self._legacy_adaptive_fields_are_default():
                raise ValueError(
                    "adaptation_mode='regime_aware' cannot include legacy adaptive fields"
                )
        if mode == "legacy_price_drift":
            if self.lookback < 2:
                raise ValueError("adaptive lookback must be >= 2")
            if self.atr_period < 2:
                raise ValueError("adaptive atr_period must be >= 2")
            if self.atr_period >= self.lookback:
                raise ValueError(
                    "adaptive atr_period must be less than lookback "
                    "(ATR needs a shorter window than the range lookback it feeds)"
                )
            if self.atr_mult <= 0:
                raise ValueError("adaptive atr_mult must be > 0")
            if self.recenter_drift_frac < 0:
                raise ValueError("recenter_drift_frac must be >= 0")

    @property
    def fingerprint(self) -> str:
        return content_identity("grid-config/v2", self)
