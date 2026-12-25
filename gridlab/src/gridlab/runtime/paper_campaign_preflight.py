"""Pure preflight for bounded local Paper campaigns. No venue authority or I/O."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal

from gridlab.canonical.events import DomainTime
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.runtime.binance_safety_source import BinanceExchangeInfoEvidenceV1
from gridlab.runtime.binance_public import BINANCE_DEPTH_SNAPSHOT_REQUEST_WEIGHT
from gridlab.runtime.paper_clock_venue import production_venue_rules_from_exchange_info
from gridlab.runtime.paper_launch import (
    MAX_BUFFERED_MARKET_BYTES,
    MAX_BUFFERED_MARKET_FRAMES,
    PAPER_SAFETY_REFRESH_SECONDS,
    SHAKEDOWN_CAPITAL,
    SHAKEDOWN_FEE_RESERVE,
    SHAKEDOWN_PRINCIPAL,
    _ingress_policy,
    _market_data_config,
    _market_policy,
)

SUPPORTED_SYMBOLS = frozenset({"BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"})
CAMPAIGN_SNAPSHOT_ATTEMPTS = 2


@dataclass(frozen=True, slots=True)
class PaperGridPreflight:
    grid_id: str
    symbol: str
    base_asset: str
    quote_asset: str
    allocation: Decimal
    exchange_info: BinanceExchangeInfoEvidenceV1


@dataclass(frozen=True, slots=True)
class PaperCampaignBudgets:
    connections: int
    rest_weight_per_minute: int
    queue_items: int
    queue_bytes: int
    depth_recovery_seconds: int = 0


@dataclass(frozen=True, slots=True)
class PaperCampaignPreflight:
    grids: tuple[PaperGridPreflight, ...]
    rules: tuple[VenueRuleEvidence, ...]
    capital: Decimal
    unallocated: Decimal
    budgets_required: PaperCampaignBudgets


def required_paper_campaign_budgets(symbol_count: int) -> PaperCampaignBudgets:
    """Sum the independently bounded connector, ingress and runner FIFO per grid."""
    if type(symbol_count) is not int or symbol_count not in (1, 2, 5):
        raise ValueError("Paper requires one, two or five grids")
    policy = _market_policy()
    config = _market_data_config(policy)
    ingress = _ingress_policy()
    return PaperCampaignBudgets(
        connections=symbol_count,
        rest_weight_per_minute=symbol_count * policy.rest_weight_budget_per_minute,
        queue_items=symbol_count
        * (
            config.max_buffered_frames
            + config.generation_mailbox_capacity
            + ingress.max_items
            + MAX_BUFFERED_MARKET_FRAMES
        ),
        queue_bytes=symbol_count
        * (
            config.max_buffered_bytes
            + config.max_snapshot_bytes
            + ingress.max_bytes
            + MAX_BUFFERED_MARKET_BYTES
        ),
    )


def required_launch_budgets(symbol_count: int) -> PaperCampaignBudgets:
    """Include auxiliary public routes before I/O, preserving legacy preview identities."""
    base = required_paper_campaign_budgets(symbol_count)
    config = _market_data_config(_market_policy())
    if config.depth_snapshot_limit > 1000 or config.max_reconnects != 0:
        raise ValueError("unbudgeted Paper market configuration")
    # Binance Spot GET time=1, exchangeInfo=20, klines=2, depth(1000)=50.
    # Charge startup and the bounded in-generation depth recovery together with
    # the maximum polling load; a recovery cannot exceed its declared budget.
    calibration = 3
    initial = 20 + 1 + 2
    handoff_backfill = 1 + 2
    safety = (1 + 60 // PAPER_SAFETY_REFRESH_SECONDS) * (1 + 20)
    depth_snapshots = (
        CAMPAIGN_SNAPSHOT_ATTEMPTS + config.max_depth_snapshot_recoveries
    ) * BINANCE_DEPTH_SNAPSHOT_REQUEST_WEIGHT
    auxiliary = initial + handoff_backfill + safety + depth_snapshots
    return replace(
        base,
        # WebSocket, aggregate REST, depth, time, and rules or candle REST.
        connections=5 * symbol_count,
        rest_weight_per_minute=base.rest_weight_per_minute + calibration + symbol_count * auxiliary,
        depth_recovery_seconds=(
            symbol_count
            * config.max_depth_snapshot_recoveries
            * math.ceil(config.connection_timeout_seconds + config.depth_bridge_timeout_seconds)
        ),
    )


def validate_paper_campaign_budgets(
    budgets: PaperCampaignBudgets, required: PaperCampaignBudgets
) -> None:
    for field in (
        "connections",
        "rest_weight_per_minute",
        "queue_items",
        "queue_bytes",
        "depth_recovery_seconds",
    ):
        available = getattr(budgets, field)
        if type(available) is not int or available < getattr(required, field):
            raise ValueError(f"insufficient Paper {field} budget")


def preflight_paper_campaign(
    grids: tuple[PaperGridPreflight, ...],
    *,
    now: DomainTime,
    budgets: PaperCampaignBudgets,
    capital: Decimal = SHAKEDOWN_CAPITAL.decimal,
) -> PaperCampaignPreflight:
    """Validate exact public rules and combined resource limits before START.

    Each grid uses the Ticket 108 principal and fee reserve. The account retains
    the remainder of its bounded virtual quote capital as unallocated holdings.
    """
    if len(grids) not in (1, 2, 5):
        raise ValueError("Paper requires one, two or five grids")
    if (
        not isinstance(capital, Decimal)
        or not capital.is_finite()
        or not 0 < capital <= SHAKEDOWN_CAPITAL.decimal
    ):
        raise ValueError("invalid Paper capital envelope")
    if any(
        len({getattr(g, field) for g in grids}) != len(grids)
        for field in ("grid_id", "symbol", "base_asset")
    ):
        raise ValueError("duplicate Paper grid, symbol or base asset")
    rules = []
    total = Decimal(0)
    for grid in grids:
        if (
            grid.symbol not in SUPPORTED_SYMBOLS
            or not grid.grid_id
            or not grid.base_asset
            or grid.quote_asset != "USDT"
            or grid.base_asset == grid.quote_asset
            or grid.symbol != grid.base_asset + grid.quote_asset
        ):
            raise ValueError("unsupported Paper asset mapping")
        evidence = grid.exchange_info
        if (
            evidence.symbol != grid.symbol
            or evidence.base_asset != grid.base_asset
            or evidence.quote_asset != grid.quote_asset
            or not timedelta(0) <= now.value - evidence.received_at.value <= timedelta(seconds=30)
        ):
            raise ValueError("stale or mismatched Paper symbol rules")
        rules.append(production_venue_rules_from_exchange_info(evidence))
        if (
            not isinstance(grid.allocation, Decimal)
            or not grid.allocation.is_finite()
            or grid.allocation < 2 * SHAKEDOWN_PRINCIPAL.decimal + SHAKEDOWN_FEE_RESERVE.decimal
        ):
            raise ValueError("infeasible Paper grid allocation")
        total += grid.allocation
    # The canonical safety policy adds the reserve to committed principal.
    # These amounts stay outside the journals and cannot fund another grid.
    if total + len(grids) * SHAKEDOWN_FEE_RESERVE.decimal > capital:
        raise ValueError("Paper allocations exceed shared quote holdings")
    required = required_paper_campaign_budgets(len(grids))
    validate_paper_campaign_budgets(budgets, required)
    return PaperCampaignPreflight(tuple(grids), tuple(rules), capital, capital - total, required)
