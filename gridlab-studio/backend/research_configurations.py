"""Backend-owned regime-aware configuration catalogue and revision seam.

Ticket 54 deliberately keeps one semantic model: drafts are merged into the
same ``BacktestRequest``/``GridConfig``/``RegimeAdaptationConfig`` contracts
used by Grid Lab execution.  This module only adds catalogue metadata,
project-scoped review, and immutable persistence helpers; it does not perform
financial calculations in the browser or introduce another strategy model.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, cast

from pydantic import ValidationError

from backend.schemas import (
    BacktestRequest,
    ResearchConfigurationCatalogue,
    ResearchConfigurationExclusion,
    ResearchConfigurationError,
    ResearchConfigurationField,
    ResearchConfigurationGroup,
    ResearchConfigurationPreviewRequest,
    ResearchConfigurationRecord,
    ResearchConfigurationReview,
    ResearchConfigurationGroupName,
    ResearchProject,
)
from gridlab.config import RegimeAdaptationConfig
from gridlab.config.models import (
    BootstrapConfig,
    ConstraintConfig,
    ExchangeRulesConfig,
    FeeConfig,
    FillConfig,
    GridConfig,
    SlippageConfig,
    SizingConfig,
)
from gridlab.execution.exchange_rules import preset as exchange_rules_preset


CATALOGUE_SCHEMA_VERSION = "research-regime-aware-catalogue/v2"
_GROUPS = (
    "Core grid",
    "Range adaptation",
    "Regime classifier",
    "Transition policy",
    "State action policy",
    "Sizing and bootstrap",
    "Costs and execution",
    "Risk and constraints",
    "Venue rules",
)


def _field(
    path: str,
    group: str,
    name: str,
    purpose: str,
    unit: str,
    legal_range: str,
    *,
    allowed_values: list[Any] | None = None,
    value_type: str | None = None,
    supported_units: list[str] | None = None,
    supported_scales: list[str] | None = None,
    supported_resolutions: list[str] | None = None,
    supported_mappings: list[str] | None = None,
    nullable: bool | None = None,
    source: str = "gridlab.config.models",
    version: str = "engine-config/v1",
    fixed: bool = False,
    search_eligible: bool = True,
    interactions: list[str] | None = None,
    active_when: list[dict[str, Any]] | None = None,
    inactive_reason: str | None = None,
    increase: str | None = None,
    decrease: str | None = None,
) -> dict[str, Any]:
    allowed = allowed_values or []
    if value_type is None:
        if allowed and all(isinstance(value, bool) for value in allowed):
            value_type = "boolean"
        elif allowed:
            value_type = "enum"
        elif unit in {"levels", "bars", "steps", "orders"}:
            value_type = "integer"
        else:
            value_type = "number"
    if supported_scales is None:
        supported_scales = (
            ["linear"]
            if value_type in {"boolean", "enum", "action_set", "integer"}
            else ["linear", "log"]
        )
    if supported_resolutions is None:
        supported_resolutions = (
            ["values"]
            if value_type in {"boolean", "enum", "action_set"}
            else ["values", "step", "count"]
        )
    if supported_mappings is None:
        supported_mappings = (
            ["canonical_actions"] if value_type == "action_set" else ["identity"]
        )
    if supported_units is None:
        supported_units = [unit]
    if nullable is None:
        nullable = legal_range.lower().startswith("none or")
    return {
        "path": path,
        "canonical_path": path,
        "name": name,
        "canonical_name": path,
        "group": group,
        "purpose": purpose,
        "unit": unit,
        "legal_range": legal_range,
        "value_type": value_type,
        "supported_units": supported_units,
        "supported_scales": supported_scales,
        "supported_resolutions": supported_resolutions,
        "supported_mappings": supported_mappings,
        "nullable": nullable,
        "allowed_values": allowed,
        "default_source": source,
        "default_version": version,
        "fixed": fixed,
        "search_eligible": search_eligible and not fixed,
        "interactions": interactions or [],
        "active_when": active_when or [],
        "inactive_reason": inactive_reason,
        "increase_consequence": increase,
        "decrease_consequence": decrease,
    }


# This is intentionally a declarative catalogue, while its defaults and parity
# are checked against the canonical dataclass objects below.  No supported
# regime-aware parameter is hidden in frontend code.
_DEFINITIONS: tuple[dict[str, Any], ...] = (
    _field(
        "grid.adaptation_mode",
        "Core grid",
        "Strategy family",
        "Selects the primary editable strategy family.",
        "enum",
        "regime_aware only",
        allowed_values=["regime_aware"],
        fixed=True,
        search_eligible=False,
        source="Ticket 54 policy",
        version="research-regime-aware-catalogue/v1",
    ),
    _field(
        "grid.levels",
        "Core grid",
        "Grid levels",
        "Number of price rungs including both bounds.",
        "levels",
        "2–500",
        increase="More rungs create finer spacing and more potential obligations.",
        decrease="Fewer rungs create wider spacing and fewer potential obligations.",
    ),
    _field(
        "grid.spacing",
        "Core grid",
        "Grid spacing",
        "Geometry used between adjacent rungs.",
        "enum",
        "geometric, arithmetic, or atr",
        allowed_values=["geometric", "arithmetic", "atr"],
        interactions=["grid.levels", "grid.regime.spacing_atr_multiplier"],
    ),
    _field(
        "grid.direction",
        "Core grid",
        "Grid direction",
        "Spot inventory orientation for the grid.",
        "enum",
        "neutral or long",
        allowed_values=["neutral", "long"],
        interactions=["bootstrap.side"],
    ),
    _field(
        "grid.regime.range_policy",
        "Range adaptation",
        "Range policy",
        "Derives the adaptive range from rolling prices or ATR.",
        "enum",
        "rolling or atr",
        allowed_values=["rolling", "atr"],
        source="RegimeAdaptationConfig",
        version="regime-adaptation-config/v2",
        interactions=[
            "grid.regime.range_lookback_bars",
            "grid.regime.range_atr_multiplier",
        ],
    ),
    _field(
        "grid.regime.range_lookback_bars",
        "Range adaptation",
        "Range lookback",
        "Past one-minute bars used for a rolling range.",
        "bars",
        "1 or greater",
        source="RegimeAdaptationConfig",
        version="regime-adaptation-config/v2",
        interactions=["grid.regime.range_policy"],
        active_when=[
            {
                "path": "grid.regime.range_policy",
                "operator": "equals",
                "values": ["rolling"],
            }
        ],
        inactive_reason="Only used when Range policy is Rolling.",
        increase="Longer history makes the rolling range slower to change.",
        decrease="Shorter history makes the rolling range respond faster and noisier.",
    ),
    _field(
        "grid.regime.range_atr_multiplier",
        "Range adaptation",
        "Range ATR multiplier",
        "ATR multiple used to derive an ATR range.",
        "ATR multiples",
        "greater than 0",
        source="RegimeAdaptationConfig",
        version="regime-adaptation-config/v2",
        interactions=["grid.regime.range_policy", "grid.regime.indicators.atr_period"],
        active_when=[
            {
                "path": "grid.regime.range_policy",
                "operator": "equals",
                "values": ["atr"],
            }
        ],
        inactive_reason="Only used when Range policy is ATR.",
        increase="Widens an ATR-derived range.",
        decrease="Narrows an ATR-derived range.",
    ),
    _field(
        "grid.regime.spacing_atr_multiplier",
        "Range adaptation",
        "Spacing ATR multiplier",
        "ATR multiple used for rung spacing.",
        "ATR multiples",
        "greater than 0",
        source="RegimeAdaptationConfig",
        version="regime-adaptation-config/v2",
        interactions=["grid.spacing"],
        active_when=[{"path": "grid.spacing", "operator": "equals", "values": ["atr"]}],
        inactive_reason="Only used when Grid spacing is ATR.",
        increase="Widens ATR-based rung spacing.",
        decrease="Tightens ATR-based rung spacing and may increase thin-margin warnings.",
    ),
)


def _classifier_definitions() -> tuple[dict[str, Any], ...]:
    rows: list[dict[str, Any]] = []
    specs = (
        (
            "fast_ema_period",
            "Fast EMA period",
            "bars",
            "2 or greater",
            "Shortens/lengthens trend response.",
        ),
        (
            "slow_ema_period",
            "Slow EMA period",
            "bars",
            "2 or greater",
            "Controls the slower trend baseline.",
        ),
        (
            "ema_slope_lookback",
            "EMA slope lookback",
            "bars",
            "1 or greater",
            "Controls slope sensitivity.",
        ),
        ("rsi_period", "RSI period", "bars", "2 or greater", "Controls RSI smoothing."),
        (
            "rsi_trend_up_threshold",
            "Uptrend RSI threshold",
            "RSI points",
            "0–100",
            "Requires stronger/weaker upside confirmation.",
        ),
        (
            "rsi_trend_down_threshold",
            "Downtrend RSI threshold",
            "RSI points",
            "0–100",
            "Requires stronger/weaker downside confirmation.",
        ),
        (
            "adx_period",
            "ADX period",
            "bars",
            "2 or greater",
            "Controls trend-strength smoothing.",
        ),
        (
            "adx_trend_enter_threshold",
            "Trend entry ADX",
            "ADX points",
            "0 or greater",
            "Requires stronger/weaker trend strength to enter.",
        ),
        (
            "adx_trend_exit_threshold",
            "Trend exit ADX",
            "ADX points",
            "0 or greater",
            "Controls trend hysteresis on exit.",
        ),
        (
            "atr_period",
            "ATR period",
            "bars",
            "2 or greater",
            "Controls volatility/range sensitivity.",
        ),
        (
            "volatility_window",
            "Volatility window",
            "bars",
            "2 or greater",
            "Controls the past-only volatility percentile window.",
        ),
        (
            "high_volatility_enter_percentile",
            "High-volatility entry percentile",
            "0–1 percentile",
            "0–1",
            "Sets the high-volatility entry bar.",
        ),
        (
            "high_volatility_exit_percentile",
            "High-volatility exit percentile",
            "0–1 percentile",
            "0–1",
            "Sets the high-volatility hysteresis exit bar.",
        ),
        (
            "high_volatility_atr_pct_threshold",
            "High-volatility ATR confirmation",
            "ATR fraction",
            "none or 0 or greater",
            "Adds optional ATR percentage confirmation.",
        ),
    )
    for leaf, name, unit, legal, consequence in specs:
        rows.append(
            _field(
                f"grid.regime.indicators.{leaf}",
                "Regime classifier",
                name,
                f"Canonical past-only classifier control for {name.lower()}.",
                unit,
                legal,
                source="RegimeIndicatorConfig",
                version="regime-indicators/v2",
                interactions=["grid.regime.indicators"],
                increase=consequence,
                decrease="Reduces the corresponding threshold/window or confirmation requirement.",
            )
        )
    return tuple(rows)


def _gate_definitions() -> tuple[dict[str, Any], ...]:
    specs = (
        (
            "persistence_bars",
            "State persistence",
            "bars",
            "1 or greater",
            "Repeated raw states required before transition.",
        ),
        (
            "minimum_epoch_age_bars",
            "Minimum epoch age",
            "bars",
            "0 or greater",
            "Minimum residence before another transition.",
        ),
        (
            "cooldown_bars",
            "Transition cooldown",
            "bars",
            "0 or greater",
            "Minimum spacing after a successful transition.",
        ),
        (
            "minimum_center_shift_atr",
            "Minimum center shift",
            "ATR multiples",
            "greater than 0",
            "Material center movement required for rebasing.",
        ),
        (
            "minimum_range_width_change_fraction",
            "Minimum width change",
            "fraction",
            "greater than 0",
            "Material width movement required for rebasing.",
        ),
    )
    return tuple(
        _field(
            f"grid.regime.gates.{leaf}",
            "Transition policy",
            name,
            f"Canonical transition gate: {consequence.lower()}",
            unit,
            legal,
            source="RegimeGateConfig",
            version="regime-gates/v3",
            interactions=["grid.regime.gates"],
            increase=consequence,
            decrease="Makes the transition gate easier to satisfy.",
        )
        for leaf, name, unit, legal, consequence in specs
    )


def _action_definitions() -> tuple[dict[str, Any], ...]:
    states = (
        "range_normal",
        "range_high_volatility",
        "trend_up",
        "trend_down",
        "uncertain",
    )
    return tuple(
        _field(
            f"grid.regime.action_policy.{state}_allowed_actions",
            "State action policy",
            f"{state.replace('_', ' ').title()} actions",
            "Allowed action tokens for this adaptation state; hold and fail-closed states remain explicit.",
            "action set",
            "non-empty canonical action tokens",
            value_type="action_set",
            allowed_values=[
                "hold",
                "exposure_increasing_buy",
                "exposure_increasing_sell",
                "reduce_only_sell",
            ],
            source="RegimeActionPolicyConfig",
            version="regime-action-policy/v1",
            interactions=["grid.regime.action_policy"],
            increase="Allows more listed action classes in this state.",
            decrease="Restricts action classes and may reduce exposure activity.",
        )
        for state in states
    )


_DEFINITIONS += (
    _classifier_definitions()
    + _gate_definitions()
    + _action_definitions()
    + (
        _field(
            "sizing.mode",
            "Sizing and bootstrap",
            "Sizing mode",
            "Determines the per-rung sizing basis.",
            "enum",
            "fixed_quote, fixed_base, percent_equity, or martingale",
            allowed_values=[
                "fixed_quote",
                "fixed_base",
                "percent_equity",
                "martingale",
            ],
            interactions=["sizing.value", "sizing.martingale_factor"],
        ),
        _field(
            "sizing.value",
            "Sizing and bootstrap",
            "Sizing value",
            "Base, quote, or equity fraction according to sizing mode.",
            "mode-dependent",
            "greater than 0",
            interactions=["sizing.mode"],
            increase="Increases intended rung principal or quantity.",
            decrease="Decreases intended rung principal or quantity.",
        ),
        _field(
            "sizing.martingale_factor",
            "Sizing and bootstrap",
            "Martingale factor",
            "Multiplier applied by the martingale sizing policy.",
            "multiplier",
            "1 or greater",
            interactions=["sizing.mode", "sizing.max_martingale_steps"],
            active_when=[
                {
                    "path": "sizing.mode",
                    "operator": "equals",
                    "values": ["martingale"],
                }
            ],
            inactive_reason="Only used when Sizing mode is Martingale.",
            increase="Increases later exposure commitments.",
            decrease="Reduces later exposure growth.",
        ),
        _field(
            "sizing.max_martingale_steps",
            "Sizing and bootstrap",
            "Maximum martingale steps",
            "Caps martingale exposure growth.",
            "steps",
            "0 or greater",
            interactions=["sizing.martingale_factor"],
            active_when=[
                {
                    "path": "sizing.mode",
                    "operator": "equals",
                    "values": ["martingale"],
                }
            ],
            inactive_reason="Only used when Sizing mode is Martingale.",
            increase="Allows more sizing escalation steps.",
            decrease="Caps escalation earlier.",
        ),
        _field(
            "bootstrap.base_fraction",
            "Sizing and bootstrap",
            "Bootstrap base fraction",
            "Fraction of initial quote allocation converted into base holdings.",
            "fraction",
            "0–1",
            interactions=["bootstrap.side", "initial_cash"],
            increase="Starts with more base holdings and sell backing.",
            decrease="Starts with more quote holdings and fewer sell obligations.",
        ),
        _field(
            "bootstrap.side",
            "Sizing and bootstrap",
            "Bootstrap side",
            "Canonical side of the opening bootstrap acquisition.",
            "enum",
            "LONG only for Spot",
            allowed_values=["LONG"],
            fixed=True,
            search_eligible=False,
            source="Spot safety policy",
            version="research-regime-aware-catalogue/v1",
            interactions=["bootstrap.base_fraction", "grid.direction"],
        ),
        _field(
            "initial_cash",
            "Costs and execution",
            "Initial quote allocation",
            "Common quote-asset allocation fixed for comparable research evidence.",
            "quote asset",
            "250",
            fixed=True,
            search_eligible=False,
            source="Ticket 44 common research allocation",
            version="common-allocation/v1",
            interactions=["sizing.value", "bootstrap.base_fraction"],
        ),
        _field(
            "fees.maker",
            "Costs and execution",
            "Maker fee",
            "Fee fraction charged for maker fills.",
            "fraction",
            "0–0.05",
            interactions=["fees.taker", "grid.regime.spacing_atr_multiplier"],
            increase="Increases modeled maker costs.",
            decrease="Decreases modeled maker costs.",
        ),
        _field(
            "fees.taker",
            "Costs and execution",
            "Taker fee",
            "Fee fraction charged for taker fills.",
            "fraction",
            "0–0.05",
            interactions=["fees.maker", "slippage.impact_frac"],
            increase="Increases modeled taker costs.",
            decrease="Decreases modeled taker costs.",
        ),
        _field(
            "fees.buy_fee_asset",
            "Costs and execution",
            "Buy fee asset",
            "Charge Spot buy fees in quote asset or deduct them from received base holdings.",
            "asset",
            "quote or base",
            allowed_values=["quote", "base"],
            search_eligible=False,
            interactions=["fees.maker", "fees.taker"],
        ),
        _field(
            "slippage.spread_frac",
            "Costs and execution",
            "Spread slippage",
            "Adverse half-spread fraction for aggressive fills.",
            "fraction",
            "0–0.1",
            increase="Increases adverse execution allowance.",
            decrease="Decreases adverse execution allowance.",
        ),
        _field(
            "slippage.impact_frac",
            "Costs and execution",
            "Impact slippage",
            "Adverse market-impact fraction for aggressive fills.",
            "fraction",
            "0–0.1",
            increase="Increases adverse execution allowance.",
            decrease="Decreases adverse execution allowance.",
        ),
        _field(
            "fill.mode",
            "Costs and execution",
            "Fill mode",
            "Controls candle eligibility and intrabar ordering assumptions.",
            "enum",
            "optimistic or conservative",
            allowed_values=["optimistic", "conservative"],
            fixed=False,
            interactions=["fill.fill_on_touch", "fill.fill_gaps_at_open"],
        ),
        _field(
            "fill.fill_on_touch",
            "Costs and execution",
            "Fill on touch",
            "Whether equality with a rung counts as a fill.",
            "boolean",
            "true or false",
            allowed_values=[True, False],
            interactions=["fill.mode"],
        ),
        _field(
            "fill.fill_gaps_at_open",
            "Costs and execution",
            "Fill gaps at open",
            "Whether a gap-through fills at the better opening price.",
            "boolean",
            "true or false",
            allowed_values=[True, False],
            interactions=["fill.mode"],
        ),
        _field(
            "fill.participation",
            "Costs and execution",
            "Volume participation",
            "Optional fraction of candle volume available per order per bar.",
            "fraction",
            "none or greater than 0",
            interactions=["fill.mode"],
            increase="Allows more bar volume to be used by an order per bar.",
            decrease="Constrains the volume an order may fill per bar.",
        ),
        _field(
            "grid.take_profit_frac",
            "Risk and constraints",
            "Global take-profit fraction",
            "Optional reduce-only exit for all base holdings at a fraction above "
            "the grid upper bound.",
            "fraction",
            "0 or greater",
            increase="Moves the global exit farther above the grid upper bound.",
            decrease="Moves the global exit closer to the grid upper bound.",
        ),
        _field(
            "grid.stop_loss_frac",
            "Risk and constraints",
            "Stop-loss fraction",
            "Global stop-loss distance from the derived range.",
            "fraction",
            "0 or greater",
            increase="Places the stop boundary farther away.",
            decrease="Places the stop boundary closer.",
        ),
        _field(
            "constraints.max_base_inventory",
            "Risk and constraints",
            "Maximum base holdings",
            "Absolute cap on base holdings admitted to the grid.",
            "base asset",
            "none or 0 or greater",
            interactions=["bootstrap.base_fraction"],
            increase="Allows more base holdings.",
            decrease="Tightens base inventory risk.",
        ),
        _field(
            "constraints.max_gross_exposure_frac",
            "Risk and constraints",
            "Maximum gross exposure",
            "Cap on gross exposure relative to current equity.",
            "fraction",
            "none or 0 or greater",
            increase="Allows more gross exposure.",
            decrease="Tightens gross exposure risk.",
        ),
        _field(
            "constraints.max_open_orders",
            "Risk and constraints",
            "Maximum open orders",
            "Maximum simultaneously open managed orders.",
            "orders",
            "none or 1 or greater",
            increase="Allows more simultaneous obligations.",
            decrease="Tightens order-count exposure.",
        ),
        _field(
            "constraints.min_order_qty",
            "Risk and constraints",
            "Minimum order quantity",
            "Additional minimum base quantity constraint.",
            "base asset",
            "0 or greater",
            increase="Rejects more small orders.",
            decrease="Allows smaller orders.",
        ),
        _field(
            "constraints.min_notional",
            "Risk and constraints",
            "Minimum order notional",
            "Additional minimum quote notional constraint.",
            "quote asset",
            "0 or greater",
            increase="Rejects more small notionals.",
            decrease="Allows smaller notionals.",
        ),
        _field(
            "constraints.allow_negative_cash",
            "Risk and constraints",
            "Allow negative quote holdings",
            "Whether the constraint checker may admit negative quote holdings.",
            "boolean",
            "false only for safe research defaults",
            allowed_values=[False],
            fixed=True,
            search_eligible=False,
            source="Spot safety policy",
            version="research-regime-aware-catalogue/v1",
        ),
        _field(
            "exchange_rules.enabled",
            "Venue rules",
            "Venue rules enabled",
            "Whether venue filters and quantization are applied.",
            "boolean",
            "backend-derived",
            allowed_values=[True, False],
            fixed=True,
            search_eligible=False,
            source="Backend Binance research filter preset",
            version="gridlab-exchange-preset/v1",
        ),
        _field(
            "exchange_rules.tick_size",
            "Venue rules",
            "Price tick size",
            "Venue price increment used for quantization.",
            "price",
            "backend-derived",
            fixed=True,
            search_eligible=False,
            source="Backend Binance research filter preset",
            version="gridlab-exchange-preset/v1",
        ),
        _field(
            "exchange_rules.step_size",
            "Venue rules",
            "Quantity step size",
            "Venue base-quantity increment used for quantization.",
            "base asset",
            "backend-derived",
            fixed=True,
            search_eligible=False,
            source="Backend Binance research filter preset",
            version="gridlab-exchange-preset/v1",
        ),
        _field(
            "exchange_rules.min_qty",
            "Venue rules",
            "Venue minimum quantity",
            "Venue minimum base quantity.",
            "base asset",
            "backend-derived",
            fixed=True,
            search_eligible=False,
            source="Backend Binance research filter preset",
            version="gridlab-exchange-preset/v1",
        ),
        _field(
            "exchange_rules.min_notional",
            "Venue rules",
            "Venue minimum notional",
            "Venue minimum quote notional.",
            "quote asset",
            "backend-derived",
            fixed=True,
            search_eligible=False,
            source="Backend Binance research filter preset",
            version="gridlab-exchange-preset/v1",
        ),
    )
)


_EXCLUSIONS = (
    ("symbol", "Bound to the selected project data symbol."),
    ("base_asset", "Bound from admitted dataset metadata, not strategy configuration."),
    (
        "quote_asset",
        "Bound from admitted dataset metadata, not strategy configuration.",
    ),
    ("market_type", "Ticket 54 is Spot-only."),
    ("quote_currency", "Derived from the selected symbol."),
    ("venue", "Derived from the bound venue dataset."),
    ("data", "Bound by Ticket 53 data selection, not strategy configuration."),
    (
        "filter",
        "Legacy execution filters are not part of the canonical regime-aware strategy.",
    ),
    ("n_trials", "Owned by later search work (Ticket 56)."),
    ("periods_per_year", "Backend-derived from the data interval."),
    ("margin", "Futures/leverage authority is outside the Spot scope."),
    ("margin.leverage", "Futures/leverage authority is outside the Spot scope."),
    (
        "margin.maintenance_margin_frac",
        "Futures/leverage authority is outside the Spot scope.",
    ),
    (
        "margin.liquidation_fee_frac",
        "Futures/leverage authority is outside the Spot scope.",
    ),
    ("margin.allow_short", "Shorting authority is outside the Spot scope."),
    (
        "grid.lower",
        "Static-grid benchmark field; not editable in regime-aware strategy.",
    ),
    (
        "grid.upper",
        "Static-grid benchmark field; not editable in regime-aware strategy.",
    ),
    (
        "grid.adaptive",
        "Internal legacy discriminator; regime-aware mode owns this value.",
    ),
    ("grid.range_policy", "Legacy adaptive field; use grid.regime.range_policy."),
    ("grid.lookback", "Legacy adaptive field; use grid.regime.range_lookback_bars."),
    (
        "grid.atr_period",
        "Legacy adaptive field; use grid.regime.indicators.atr_period.",
    ),
    ("grid.atr_mult", "Legacy adaptive field; use grid.regime.range_atr_multiplier."),
    (
        "grid.recenter_drift_frac",
        "Legacy price-drift behaviour is not regime-aware execution.",
    ),
    ("grid.regime.schema_version", "Internal schema tag."),
    ("grid.regime.indicators.schema_version", "Internal schema tag."),
    ("grid.regime.gates.schema_version", "Internal schema tag."),
    ("grid.regime.action_policy.schema_version", "Internal schema tag."),
    (
        "constraints.allow_negative_cash",
        "Negative quote holdings are disabled by Spot safety policy.",
    ),
    ("exchange_rules", "Venue filters are derived from the bound dataset/venue."),
)

# Reject a supplied excluded container once rather than producing duplicate
# errors for each nested implementation detail (for example ``margin`` and
# ``margin.leverage``). Internal schema tags remain excluded individually.
_NON_EDITABLE_PATHS = frozenset(
    path
    for path, _reason in _EXCLUSIONS
    if not any(
        other != path and path.startswith(f"{other}.") for other, _ in _EXCLUSIONS
    )
)

# These request roots are useful while validating against ``BacktestRequest``,
# but they do not belong to a saved strategy configuration.  In particular,
# the Studio starter request carries BTCUSDT/synthetic-data placeholders.  A
# project-bound review must never present those placeholders as the effective
# data provenance for a different Ticket 53 selection.
_EFFECTIVE_REQUEST_ROOTS = frozenset(
    {
        "data",
        "filter",
        "margin",
        "market_type",
        "n_trials",
        "periods_per_year",
        "quote_currency",
        "symbol",
        "venue",
    }
)


def _path_get(value: dict[str, Any], path: str) -> Any:
    current: Any = value
    for leaf in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(leaf)
    return current


def _path_set(value: dict[str, Any], path: str, item: Any) -> None:
    current = value
    leaves = path.split(".")
    for leaf in leaves[:-1]:
        child = current.setdefault(leaf, {})
        if not isinstance(child, dict):
            child = {}
            current[leaf] = child
        current = child
    current[leaves[-1]] = item


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    output = copy.deepcopy(base)
    for key, item in patch.items():
        if isinstance(item, dict) and isinstance(output.get(key), dict):
            output[key] = _deep_merge(output[key], item)
        else:
            output[key] = copy.deepcopy(item)
    return output


def _leaf_paths(value: Any, prefix: str = "") -> set[str]:
    if not isinstance(value, dict) or not value:
        return {prefix} if prefix else set()
    paths: set[str] = set()
    for key, item in value.items():
        path = f"{prefix}.{key}" if prefix else key
        paths.update(_leaf_paths(item, path))
    return paths


def _json_safe(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _default_document(selection: Any = None) -> dict[str, Any]:
    regime = RegimeAdaptationConfig()
    # Keep the existing Studio defaults for non-regime blocks, but select the
    # regime-aware family and fill the connected regime block canonically.
    from backend.gridlab_runs import build_gridlab_studio_configuration

    document = build_gridlab_studio_configuration().default_spec.model_dump(
        exclude_none=True
    )
    # ``BacktestRequest`` keeps nested leaves optional so legacy callers can
    # defer to engine defaults. The catalogue cannot expose blank defaults, so
    # materialize every canonical leaf here while preserving the Studio's
    # existing starter values where it already has a recommendation.
    canonical_blocks = {
        "fees": asdict(FeeConfig()),
        "slippage": asdict(SlippageConfig()),
        "fill": asdict(FillConfig()),
        "bootstrap": asdict(BootstrapConfig()),
        "constraints": asdict(ConstraintConfig()),
        "sizing": asdict(SizingConfig()),
        "exchange_rules": asdict(ExchangeRulesConfig()),
    }
    for block, defaults in canonical_blocks.items():
        document[block] = _deep_merge(defaults, document.get(block, {}))
    if selection is not None:
        document["exchange_rules"] = asdict(
            exchange_rules_preset("binance", getattr(selection, "symbol", ""))
        )
    document.setdefault("grid", {})["adaptation_mode"] = "regime_aware"
    document["grid"]["adaptive"] = False
    document["grid"]["regime"] = asdict(regime)
    # Candidate-bearing walk-forward evidence is defined on one common 250
    # quote-asset allocation. Keeping it fixed here prevents a configuration
    # that the downstream research gate must reject.
    document["initial_cash"] = 250.0
    return _json_safe(document)


def _catalogue_fields(selection: Any = None) -> list[ResearchConfigurationField]:
    defaults = _default_document(selection)
    return [
        ResearchConfigurationField.model_validate(
            {**definition, "default_value": _path_get(defaults, definition["path"])}
        )
        for definition in _DEFINITIONS
    ]


def _schema_leaf_paths() -> set[str]:
    """Return every leaf accepted by the canonical backtest request schema.

    This deliberately derives coverage from Pydantic's schema rather than a
    second hand-maintained list.  A newly added backend parameter therefore
    fails the catalogue endpoint until it is either documented as a strategy
    field or explicitly classified as backend-owned/internal.
    """

    schema = BacktestRequest.model_json_schema()
    definitions = schema.get("$defs", {})

    def resolve(node: dict[str, Any]) -> dict[str, Any]:
        reference = node.get("$ref")
        if isinstance(reference, str) and reference.startswith("#/$defs/"):
            return definitions[reference.rsplit("/", 1)[-1]]
        for option in node.get("anyOf", []):
            resolved = resolve(option)
            if resolved.get("properties"):
                return resolved
        return node

    def walk(node: dict[str, Any], prefix: str = "") -> set[str]:
        resolved = resolve(node)
        properties = resolved.get("properties")
        if not isinstance(properties, dict) or not properties:
            return {prefix} if prefix else set()
        leaves: set[str] = set()
        for name, child in properties.items():
            path = f"{prefix}.{name}" if prefix else name
            leaves.update(walk(child, path))
        return leaves

    return walk(schema)


def _validate_catalogue_coverage() -> None:
    documented = {definition["path"] for definition in _DEFINITIONS}
    order = {definition["path"]: index for index, definition in enumerate(_DEFINITIONS)}
    excluded = {path for path, _reason in _EXCLUSIONS}
    uncovered = sorted(
        path
        for path in _schema_leaf_paths()
        if path not in documented
        and not any(path.startswith(f"{parent}.") for parent in excluded)
        and path not in excluded
    )
    if uncovered:
        raise RuntimeError(
            "Regime-aware catalogue is missing canonical backend fields: "
            + ", ".join(uncovered)
        )
    for definition in _DEFINITIONS:
        rules = definition.get("active_when", [])
        if rules and not definition.get("inactive_reason"):
            raise RuntimeError(
                f"Conditional field {definition['path']} requires an inactive reason"
            )
        for rule in rules:
            controller = rule["path"]
            if controller not in documented:
                raise RuntimeError(
                    f"Conditional field {definition['path']} references unknown controller {controller}"
                )
            if order[controller] >= order[definition["path"]]:
                raise RuntimeError(
                    f"Conditional field {definition['path']} must follow controller {controller}"
                )
            if rule["operator"] != "equals" or not rule["values"]:
                raise RuntimeError(
                    f"Conditional field {definition['path']} has an invalid activation rule"
                )


def build_catalogue(selection: Any = None) -> ResearchConfigurationCatalogue:
    _validate_catalogue_coverage()
    fields = _catalogue_fields(selection)
    groups = [
        ResearchConfigurationGroup(
            name=cast(ResearchConfigurationGroupName, name),
            fields=[field for field in fields if field.group == name],
        )
        for name in _GROUPS
    ]
    return ResearchConfigurationCatalogue(
        schema_version=CATALOGUE_SCHEMA_VERSION,
        strategy_family="regime_aware",
        groups=groups,
        fields=fields,
        exclusions=[
            ResearchConfigurationExclusion(path=path, reason=reason)
            for path, reason in _EXCLUSIONS
        ],
    )


def _body_values(request: ResearchConfigurationPreviewRequest) -> dict[str, Any]:
    raw = request.model_dump(exclude_none=True)
    values = raw.pop("values", {})
    if not isinstance(values, dict):
        values = {}
    for alias in ("configuration", "spec"):
        candidate = raw.pop(alias, None)
        if isinstance(candidate, dict):
            values = _deep_merge(values, candidate)
    for key in (
        "grid",
        "sizing",
        "bootstrap",
        "fees",
        "slippage",
        "fill",
        "constraints",
        "exchange_rules",
    ):
        candidate = raw.pop(key, None)
        if isinstance(candidate, dict):
            values[key] = _deep_merge(
                values.get(key, {}) if isinstance(values.get(key), dict) else {},
                candidate,
            )
    if "initial_cash" in raw:
        values["initial_cash"] = raw["initial_cash"]
    # Permit flat canonical paths (`grid.levels`) as well as nested JSON.
    normalized: dict[str, Any] = {}
    for key, item in values.items():
        if "." in key:
            _path_set(normalized, key, item)
        else:
            normalized[key] = (
                _deep_merge(
                    normalized.get(key, {})
                    if isinstance(normalized.get(key), dict)
                    else {},
                    item,
                )
                if isinstance(item, dict)
                else item
            )
    return normalized


def _identity(
    effective: dict[str, Any],
    *,
    project_id: str,
    selection: Any = None,
) -> str:
    # A saved configuration is a project- and data-bound research input, not a
    # globally owned preset. Including the bound identities prevents a data
    # rebind from accidentally reusing an older record with a different replay
    # range while keeping the economic configuration itself unchanged.
    identity_document = {
        "project_id": project_id,
        "dataset_identity": getattr(selection, "dataset_identity", None),
        "range_identity": getattr(selection, "range_identity", None),
        "effective": effective,
    }
    payload = json.dumps(
        identity_document,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
        allow_nan=False,
    ).encode()
    return f"research-config/v1:sha256:{hashlib.sha256(payload).hexdigest()}"


def _error(path: str, message: str) -> dict[str, Any]:
    return {
        "field": path,
        "message": message,
        "action": "Choose a value within the legal range or adjust the related field.",
    }


def _validation_errors(exc: Exception) -> list[dict[str, Any]]:
    if isinstance(exc, ValidationError):
        return [
            _error(
                ".".join(str(part) for part in item.get("loc", ())) or "configuration",
                str(item.get("msg", "invalid value")),
            )
            for item in exc.errors()
        ]
    message = str(exc)
    fields = {definition["path"] for definition in _DEFINITIONS}
    found = next(
        (
            path
            for path in sorted(fields, key=len, reverse=True)
            if path.rsplit(".", 1)[-1] in message
        ),
        "grid.regime",
    )
    return [_error(found, message)]


def _interval_seconds(interval: str | None) -> int | None:
    if not interval:
        return None
    match = re.fullmatch(r"(\d+)([mhdw])", interval.lower())
    if not match:
        return None
    amount = int(match.group(1))
    return amount * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[match.group(2)]


def _warmup(effective: dict[str, Any]) -> int:
    regime = _path_get(effective, "grid.regime") or {}
    indicators = regime.get("indicators", {})
    windows = [
        int(indicators.get("slow_ema_period", 1))
        + int(indicators.get("ema_slope_lookback", 0)),
        int(indicators.get("rsi_period", 1)),
        int(indicators.get("adx_period", 1)) * 2,
        int(indicators.get("atr_period", 1)),
        int(indicators.get("volatility_window", 1)),
    ]
    if regime.get("range_policy") == "rolling":
        windows.append(int(regime.get("range_lookback_bars", 1)))
    return max(windows)


def _definition_is_active(
    effective: dict[str, Any], definition: dict[str, Any]
) -> bool:
    for rule in definition.get("active_when", []):
        if rule["operator"] != "equals":
            raise RuntimeError(f"Unsupported activation operator: {rule['operator']}")
        if _path_get(effective, rule["path"]) not in rule["values"]:
            return False
    return True


def _normalize_inert(effective: dict[str, Any]) -> tuple[list[str], list[str]]:
    active: list[str] = []
    ignored_fields: list[str] = []
    defaults = _default_document()
    for definition in _DEFINITIONS:
        if definition["fixed"]:
            continue
        path = definition["path"]
        if _definition_is_active(effective, definition):
            active.append(path)
            continue
        ignored_fields.append(path)
        _path_set(effective, path, _path_get(defaults, path))
    return active, ignored_fields


def _feasibility(effective: dict[str, Any]) -> dict[str, Any]:
    """Compare sizing targets before the causal plan and venue prices exist."""
    allocation = Decimal(str(effective["initial_cash"]))
    levels = effective["grid"]["levels"]
    bootstrap = allocation * Decimal(str(effective["bootstrap"]["base_fraction"]))
    sizing = effective["sizing"]
    target = (
        levels * Decimal(str(sizing["value"]))
        if sizing["mode"] == "fixed_quote"
        else None
    )
    limited = target is not None and target > allocation
    rules = effective["exchange_rules"]
    maker = Decimal(str(effective["fees"]["maker"]))
    fee_budget = 2 * maker
    message = (
        f"{levels} planned levels share {allocation:f} quote units. "
        f"Bootstrap targets {bootstrap:f}, leaving {allocation - bootstrap:f} "
        "before quantity rounding and fees. "
    )
    if target is not None:
        message += (
            f"At {sizing['value']} per level, targeting every level would use "
            f"{target:f} quote units before rounding. "
        )
    if limited:
        message += (
            "This exceeds the allocation. A smaller subset may still trade. "
            "Review the order size or number of levels. "
        )
    if rules.get("enabled"):
        message += (
            f"Venue minimums are {rules['min_qty']} base units and "
            f"{rules['min_notional']} quote units per order. Quantity step "
            f"{rules['step_size']}, price tick {rules['tick_size']}. "
        )
    message += (
        f"Two maker fees cost approximately {fee_budget:.3%} of equal notional. "
        "Check the actual spacing after rounding when the grid forms. "
    )
    return {
        "status": "limited" if limited else "runtime_checks_required",
        "allocation": str(allocation),
        "bootstrap_target": str(bootstrap),
        "quote_target_after_bootstrap": str(allocation - bootstrap),
        "two_maker_fee_fraction": str(fee_budget),
        "planned_levels": levels,
        "target_principal": format(target.normalize(), "f")
        if target is not None
        else None,
        "message": message
        + "Executable levels depend on market prices, regime permissions "
        "and available base and quote holdings at each plan change.",
    }


def build_review(
    request: ResearchConfigurationPreviewRequest,
    *,
    project_id: str,
    selection: Any = None,
) -> ResearchConfigurationReview:
    submitted = _body_values(request)
    effective = _deep_merge(_default_document(selection), submitted)
    errors: list[dict[str, Any]] = []
    documented = {definition["path"] for definition in _DEFINITIONS}
    excluded = {path for path, _reason in _EXCLUSIONS}
    for path in sorted(_leaf_paths(submitted)):
        if (
            path in documented
            or path in excluded
            or any(path.startswith(f"{parent}.") for parent in excluded)
        ):
            continue
        errors.append(
            _error(
                path,
                "This field is not supported by the canonical regime-aware configuration schema.",
            )
        )
    if _path_get(submitted, "grid.adaptation_mode") not in (None, "regime_aware"):
        errors.append(
            _error(
                "grid.adaptation_mode",
                "Only the regime-aware strategy is editable in Research Studio.",
            )
        )
    if _path_get(submitted, "grid.direction") == "short":
        errors.append(
            _error(
                "grid.direction",
                "Short exposure is outside the Spot-only Research Studio scope.",
            )
        )
    if _path_get(submitted, "bootstrap.side") == "SHORT":
        errors.append(
            _error(
                "bootstrap.side",
                "Short exposure is outside the Spot-only Research Studio scope.",
            )
        )
    _path_set(effective, "grid.adaptation_mode", "regime_aware")
    _path_set(effective, "grid.adaptive", False)
    # Fixed safety/venue fields cannot become operator-controlled inputs.
    defaults = _default_document(selection)
    for path in _NON_EDITABLE_PATHS:
        submitted_value = _path_get(submitted, path)
        if submitted_value is not None:
            errors.append(
                _error(
                    path,
                    "This field is backend-owned or excluded from the regime-aware strategy and must not be supplied.",
                )
            )
            if path not in {
                "grid.regime.schema_version",
                "grid.regime.indicators.schema_version",
                "grid.regime.gates.schema_version",
                "grid.regime.action_policy.schema_version",
            }:
                _path_set(effective, path, _path_get(defaults, path))
    for definition in _DEFINITIONS:
        if not definition["fixed"]:
            continue
        submitted_value = _path_get(submitted, definition["path"])
        if submitted_value is not None and submitted_value != _path_get(
            defaults, definition["path"]
        ):
            errors.append(
                _error(
                    definition["path"],
                    "This field is backend-bound and cannot be edited.",
                )
            )
            _path_set(
                effective, definition["path"], _path_get(defaults, definition["path"])
            )
    active, ignored = _normalize_inert(effective)
    try:
        validated = BacktestRequest.model_validate(effective)
        effective = validated.model_dump(mode="json", exclude_none=True)
        canonical_regime = RegimeAdaptationConfig(**effective["grid"]["regime"])
        effective["grid"]["regime"] = _json_safe(asdict(canonical_regime))
        GridConfig(**effective["grid"])
        FeeConfig(**effective["fees"])
        SlippageConfig(**effective["slippage"])
        FillConfig(**effective["fill"])
        BootstrapConfig(**effective["bootstrap"])
        ConstraintConfig(**effective["constraints"])
        SizingConfig(**effective["sizing"])
        ExchangeRulesConfig(**effective["exchange_rules"])
        for root in _EFFECTIVE_REQUEST_ROOTS:
            effective.pop(root, None)
    except (ValidationError, TypeError, ValueError) as exc:
        errors.extend(_validation_errors(exc))
    bars = _warmup(effective)
    interval = getattr(selection, "interval", None) if selection is not None else None
    seconds = _interval_seconds(interval)
    start = (
        getattr(selection, "requested_start", None) if selection is not None else None
    )
    eligible = (
        start + timedelta(seconds=bars * seconds)
        if start is not None and seconds is not None
        else None
    )
    identity = (
        _identity(effective, project_id=project_id, selection=selection)
        if not errors
        else None
    )
    return ResearchConfigurationReview(
        valid=not errors,
        requested=submitted,
        effective=effective,
        derived={
            "feasibility": _feasibility(effective)
            if not errors
            else {"status": "invalid"},
            "strategy_family": "regime_aware",
            "warmup_bars": bars,
            "range_policy": _path_get(effective, "grid.regime.range_policy"),
            "interval_seconds": seconds,
            "warmup_duration_seconds": bars * seconds if seconds is not None else None,
            "estimated_eligible_replay_start": eligible,
            "bound_range_start": start,
            "bound_range_end": getattr(selection, "requested_end", None)
            if selection is not None
            else None,
        },
        dataset_interval=interval,
        bound_dataset_identity=getattr(selection, "dataset_identity", None)
        if selection is not None
        else None,
        bound_range_identity=getattr(selection, "range_identity", None)
        if selection is not None
        else None,
        warmup_bars=bars,
        warmup_duration_seconds=bars * seconds if seconds is not None else None,
        estimated_eligible_replay_start=eligible,
        active_fields=active,
        ignored_fields=ignored,
        errors=[ResearchConfigurationError.model_validate(error) for error in errors],
        configuration_identity=identity,
    )


def build_record(
    project: ResearchProject, review: ResearchConfigurationReview, *, now: datetime
) -> ResearchConfigurationRecord:
    if not review.valid or not review.configuration_identity:
        raise ValueError("cannot save an invalid regime-aware configuration")
    return ResearchConfigurationRecord(
        configuration_id=review.configuration_identity,
        project_id=project.id,
        # The record is owned by the project revision created by the atomic
        # bind below, not by the stale revision used to submit the draft.
        project_revision=project.revision + 1,
        schema_version="strategy-configuration/v1",
        strategy_family="regime_aware",
        requested=review.requested,
        effective=review.effective,
        review=review,
        created_at=now,
    )


def bind_configuration(
    project: ResearchProject, record: ResearchConfigurationRecord, *, now: datetime
) -> tuple[ResearchProject, dict[str, str]]:
    previous = project.references
    changed = (
        previous.configuration is not None
        and previous.configuration != record.configuration_id
    )
    stale: dict[str, str] = {}
    updates: dict[str, Any] = {
        "configuration": record.configuration_id,
        "resume_step": "research",
        "revision": project.revision + 1,
        "updated_at": now,
    }
    if changed:
        for field in ("benchmark", "search"):
            identity = getattr(previous, field)
            if identity is not None:
                stale[field] = identity
                updates.setdefault(
                    "references", previous.model_copy(update={field: None})
                )
        if "references" not in updates:
            updates["references"] = previous
    else:
        updates["references"] = previous.model_copy(
            update={"configuration": record.configuration_id}
        )
    if changed:
        references = previous.model_copy(
            update={
                "configuration": record.configuration_id,
                "benchmark": None,
                "search": None,
            }
        )
        updates["references"] = references
    return project.model_copy(update=updates), stale
