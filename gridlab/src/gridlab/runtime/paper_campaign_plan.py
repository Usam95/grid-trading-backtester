"""Per-grid canonical initial Paper plans from independently bound warmups."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.initial_epoch import InitialEpochActivation
from gridlab.canonical.configuration import StrategyConfiguration
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.market_data import MarketKline
from gridlab.runtime.paper_campaign_preflight import PaperCampaignPreflight
from gridlab.runtime.paper_launch import (
    SHAKEDOWN_CAPITAL,
    derive_engineering_paper_shakedown_epoch,
    engineering_paper_shakedown_configuration,
    engineering_paper_shakedown_execution_policy,
)
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy


@dataclass(frozen=True, slots=True)
class PaperGridWarmup:
    symbol: str
    generation_identity: str
    candles: tuple[MarketKline, ...]


@dataclass(frozen=True, slots=True)
class PaperGridPlan:
    grid_id: str
    symbol: str
    generation_identity: str
    configuration: StrategyConfiguration
    execution_policy: EngineeringPaperExecutionPolicy
    activation: InitialEpochActivation


def build_paper_campaign_plans(
    preflight: PaperCampaignPreflight,
    warmups: tuple[PaperGridWarmup, ...],
    *,
    now: DomainTime,
) -> tuple[PaperGridPlan, ...]:
    """Derive each plan from its own source candles and preflight rule evidence."""
    by_symbol = {window.symbol: window for window in warmups}
    if len(by_symbol) != len(warmups) or set(by_symbol) != {g.symbol for g in preflight.grids}:
        raise ValueError("Paper warmups must uniquely cover the preflight symbols")
    if len({window.generation_identity for window in warmups}) != len(warmups):
        raise ValueError("Paper grids require separate market generations")
    plans = []
    for grid, rules in zip(preflight.grids, preflight.rules, strict=True):
        window = by_symbol[grid.symbol]
        if not window.generation_identity or len(window.candles) < 5:
            raise ValueError("Paper warmup requires a generation and five closed candles")
        if any(
            c.symbol != grid.symbol or c.interval != "1m" or c.received_time.value > now.value
            for c in window.candles
        ):
            raise ValueError("Paper warmup symbol or receipt time mismatch")
        latest = window.candles[-1].candle_bar
        if not timedelta(0) <= now.value - latest.closed_at.value <= timedelta(minutes=2):
            raise ValueError("Paper warmup is stale or future-dated")
        if rules.environment != "production" or not timedelta(
            0
        ) <= now.value - rules.observed_at.value <= timedelta(seconds=30):
            raise ValueError("Paper venue rules are stale or from another environment")
        policy = replace(engineering_paper_shakedown_execution_policy(), base_asset=grid.base_asset)
        preset = engineering_paper_shakedown_configuration(
            reference_price=latest.close,
            execution_policy_identity=policy.identity,
        )
        if (
            grid.symbol == "BTCUSDT"
            and grid.allocation == 400
            and preflight.capital == SHAKEDOWN_CAPITAL.decimal
        ):
            configuration = preset
        else:
            configuration = replace(
                preset,
                symbol=grid.symbol,
                base_asset=grid.base_asset,
                quote_asset=grid.quote_asset,
                maximum_quote_capital=ExactDecimal.parse(
                    format(grid.allocation + preset.fee_reserve.decimal, "f"), kind="quote_quantity"
                ),
                risk_profile_id=content_identity(
                    "engineering-paper-grid-risk-profile/v1",
                    {
                        "grid_id": grid.grid_id,
                        "symbol": grid.symbol,
                        "allocation": grid.allocation,
                        "fee_reserve": preset.fee_reserve,
                        "evidence_authority": "NON_QUALIFYING",
                    },
                ),
            )
        activation = derive_engineering_paper_shakedown_epoch(
            configuration=configuration,
            candles=tuple(c.candle_bar for c in window.candles),
            decision_time=now,
            generation_identity=window.generation_identity,
            venue_rules=rules,
        )
        plans.append(
            PaperGridPlan(
                grid.grid_id,
                grid.symbol,
                window.generation_identity,
                configuration,
                policy,
                activation,
            )
        )
    return tuple(plans)
