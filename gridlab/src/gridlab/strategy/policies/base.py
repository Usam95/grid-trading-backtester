"""Composable grid policies.

A grid is assembled from small, swappable policy objects so that classic and
adaptive grids share one strategy implementation:

* RangePolicy   -> where are the grid bounds? (static / rolling / ATR)
* SpacingPolicy -> how are rungs distributed? (arithmetic / geometric / ATR)
* SizingPolicy  -> how big is each rung? (fixed base / fixed quote / %equity / martingale)
* FilterPolicy  -> should we add exposure now? (trend / regime filter)
* ExitPolicy    -> stop-loss / take-profit overlay
* RecenterPolicy-> when price drifts out of range, rebuild the grid

This is the open/closed extension point: new behaviours are new policy classes,
not edits to the engine or strategy.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, runtime_checkable

from gridlab.core.enums import Side
from gridlab.strategy.base import StrategyContext


@dataclass(slots=True)
class GridPlan:
    """Concrete rung targets and side prices produced by range + spacing policies."""
    lower: float
    upper: float
    levels: list[float]   # ascending rung prices
    activation_rung_index: int | None = None
    logical_levels: tuple[float, ...] = ()
    buy_prices: tuple[float, ...] = ()
    sell_prices: tuple[float, ...] = ()
    schema_version: str = "grid-plan/v1"

    def __post_init__(self) -> None:
        if self.schema_version not in {"grid-plan/v1", "grid-plan/v2"}:
            raise ValueError("unsupported historical grid-plan schema")
        if self.schema_version == "grid-plan/v2":
            if not (
                len(self.levels)
                == len(self.logical_levels)
                == len(self.buy_prices)
                == len(self.sell_prices)
            ):
                raise ValueError("grid plan v2 requires one logical and directional price per rung")
            if any(
                buy > logical or logical > sell
                for buy, logical, sell in zip(
                    self.buy_prices,
                    self.logical_levels,
                    self.sell_prices,
                    strict=True,
                )
            ):
                raise ValueError("directional rung prices cannot cross the logical target")

    @property
    def center(self) -> float:
        return (self.lower + self.upper) / 2.0

    @property
    def step(self) -> float:
        return (self.upper - self.lower) / max(1, len(self.levels) - 1)


@runtime_checkable
class RangePolicy(Protocol):
    def compute(self, ctx: StrategyContext) -> Optional[tuple[float, float]]:
        """Return (lower, upper) bounds, or None if not ready yet (warmup)."""
        ...


@runtime_checkable
class SpacingPolicy(Protocol):
    def levels(self, lower: float, upper: float, n: int, ctx: StrategyContext) -> list[float]:
        ...


@runtime_checkable
class SizingPolicy(Protocol):
    def size(self, price: float, step_index: int, ctx: StrategyContext) -> float:
        """Return order size in base units for a rung at `price`."""
        ...


@runtime_checkable
class FilterPolicy(Protocol):
    def allow(self, side: Side, ctx: StrategyContext) -> bool:
        """Gate new entries on a given side (e.g. block buys in a downtrend)."""
        ...


@runtime_checkable
class ExitPolicy(Protocol):
    def stop_take_prices(self, plan: GridPlan, ctx: StrategyContext
                         ) -> tuple[Optional[float], Optional[float]]:
        """Return (stop_loss_price, take_profit_price) for the whole position."""
        ...


@runtime_checkable
class RecenterPolicy(Protocol):
    def should_recenter(self, plan: GridPlan, ctx: StrategyContext) -> bool:
        ...
