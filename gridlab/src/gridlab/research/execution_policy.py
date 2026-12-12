"""Execution policy shared by evidence-producing research entry points."""

from __future__ import annotations

from dataclasses import asdict
from copy import deepcopy
from typing import Any

from gridlab.config.models import (
    ExchangeRulesConfig,
    FeeConfig,
    FillConfig,
    SlippageConfig,
)
from gridlab.core.enums import FillMode
from gridlab.execution.exchange_rules import preset as exchange_rules_preset
from gridlab.canonical._identity import content_identity

CONSERVATIVE_FILL_MODE = "conservative"
EXECUTION_SEMANTICS_VERSION = "gridlab-engine-conservative-d1-t119-t127-t128/v2"


def engine_execution_assumptions(
    config: Any,
    *,
    closure_evidence: str = "direct_ohlc_closure_unverified",
) -> dict[str, Any]:
    """Return the versioned effective candle policy used by the direct engine.

    Closure evidence describes the source and deliberately remains outside the
    policy identity: identical execution semantics have one identity even when
    one caller can prove that its bars are closed and another cannot.
    """
    if closure_evidence not in {
        "direct_ohlc_closure_unverified",
        "source_declares_closed_bars",
    }:
        raise ValueError("unsupported candle closure evidence")
    effective = _effective_execution_configuration(
        {
            "symbol": config.symbol,
            "fill": asdict(config.fill),
            "fees": asdict(config.fees),
            "slippage": asdict(config.slippage),
            "exchange_rules": asdict(config.exchange_rules),
        },
        require_conservative=False,
    )
    if effective["fill"]["mode"] == FillMode.CONSERVATIVE.value:
        policy = conservative_execution_policy(effective)
    else:
        policy = {
            "semantics_version": "gridlab-engine-optimistic/v1",
            "fill_mode": FillMode.OPTIMISTIC.value,
            "resting_order_eligibility": "placement_candle",
            "bootstrap_acquisition": "separate_candle_zero_open_fill",
            "default_fill_assumptions": {
                "fill_on_touch": True,
                "fill_gaps_at_open": True,
                "participation": None,
            },
            "limit_fill_on_touch": effective["fill"]["fill_on_touch"],
            "favorable_limit_gap_fill": (
                "candle_open" if effective["fill"]["fill_gaps_at_open"] else "limit_price"
            ),
            "participation_cap": (
                "unlimited"
                if effective["fill"]["participation"] is None
                else effective["fill"]["participation"]
            ),
            "stop_market_gap_reference": "first_tradable_candle_open_before_adverse_slippage",
            "spot_exit_policy": "exit_priority_clamp_to_holdings_cancel_unbacked_sell_reservations",
            "spot_reduce_only_quantity_policy": (
                "floor_sell_quantity_to_venue_step_when_configured_preserve_visible_residual"
            ),
            "effective_configuration": effective,
        }
    policy.update(
        {
            "market_type": config.market_type.value,
            "fee_asset_policy": {
                "buy_fee_asset": effective["fees"].get("buy_fee_asset"),
                "sell_fee_asset": "quote",
            },
            "ordering_policy": {
                "version": "engine-two-leg-trigger-sorted/v1",
                "down_bar": "high_then_low",
                "up_bar": "low_then_high",
                "within_leg": "trigger_price_ascending_on_high_descending_on_low",
            },
            "venue_rule_identity": content_identity(
                "gridlab-effective-venue-rules/v1", effective["exchange_rules"]
            ),
        }
    )
    return {
        "policy": policy,
        "policy_identity": content_identity("gridlab-engine-execution-assumptions/v1", policy),
        "closure_evidence": closure_evidence,
    }


def require_conservative_fill_mode(mode: object | None = None) -> str:
    """Resolve the engine default explicitly and reject contradictory evidence."""
    value = getattr(mode, "value", mode)
    if value is None:
        return CONSERVATIVE_FILL_MODE
    if value != CONSERVATIVE_FILL_MODE:
        raise ValueError(f"research evidence requires conservative fill mode; received {value!r}")
    return CONSERVATIVE_FILL_MODE


def conservative_execution_policy(
    effective_configuration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The selected D1 engine semantics and effective execution settings."""
    effective_fill = (effective_configuration or {}).get("fill", {})
    fill_on_touch = effective_fill.get("fill_on_touch", True)
    fill_gaps_at_open = effective_fill.get("fill_gaps_at_open", True)
    participation = effective_fill.get("participation")
    return {
        "semantics_version": EXECUTION_SEMANTICS_VERSION,
        "fill_mode": CONSERVATIVE_FILL_MODE,
        "resting_order_eligibility": "first_later_candle",
        "bootstrap_acquisition": "separate_candle_zero_open_fill",
        "default_fill_assumptions": {
            "fill_on_touch": True,
            "fill_gaps_at_open": True,
            "participation": None,
        },
        "limit_fill_on_touch": fill_on_touch,
        "favorable_limit_gap_fill": "candle_open" if fill_gaps_at_open else "limit_price",
        "participation_cap": "unlimited" if participation is None else participation,
        "stop_market_gap_reference": "first_tradable_candle_open_before_adverse_slippage",
        "spot_exit_policy": "exit_priority_clamp_to_holdings_cancel_unbacked_sell_reservations",
        "spot_reduce_only_quantity_policy": (
            "floor_sell_quantity_to_venue_step_when_configured_preserve_visible_residual"
        ),
        "effective_configuration": effective_configuration or {},
    }


def _effective_execution_configuration(
    spec: dict[str, Any], *, require_conservative: bool = True
) -> dict[str, Any]:
    """Resolve cost, fill, and venue defaults exactly as engine config does."""
    fill_values = dict(spec.get("fill") or {})
    fill_values["mode"] = FillMode(
        require_conservative_fill_mode(fill_values.get("mode"))
        if require_conservative
        else (getattr(fill_values.get("mode"), "value", fill_values.get("mode")) or "conservative")
    )
    fill = asdict(FillConfig(**fill_values))
    fill["mode"] = fill["mode"].value
    if fill["participation"] is not None:
        fill["participation"] = float(fill["participation"])

    fees = asdict(FeeConfig(**(spec.get("fees") or {})))
    for key in ("maker", "taker"):
        fees[key] = float(fees[key])
    slippage = asdict(SlippageConfig(**(spec.get("slippage") or {})))
    for key in ("spread_frac", "impact_frac"):
        slippage[key] = float(slippage[key])

    explicit_rules = spec.get("exchange_rules")
    venue = str(spec.get("venue") or "").strip().lower()
    if explicit_rules:
        rules = ExchangeRulesConfig(**explicit_rules)
    elif venue:
        rules = exchange_rules_preset(venue, str(spec.get("symbol") or ""))
    else:
        rules = ExchangeRulesConfig()
    exchange_rules = asdict(rules)
    for key in ("tick_size", "step_size", "min_qty", "min_notional"):
        exchange_rules[key] = float(exchange_rules[key])

    return {
        "fees": fees,
        "slippage": slippage,
        "fill": fill,
        "exchange_rules": exchange_rules,
    }


def normalize_research_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Resolve execution defaults while preserving strategy inputs and backend.

    AC3's semantic normalization scope is all fill, fee, slippage, and venue
    rule fields. Other strategy/economic inputs remain identity-bound as
    declared because their default resolution belongs to their own builders.
    """
    normalized = deepcopy(spec)
    effective = _effective_execution_configuration(spec)
    normalized.update(effective)
    normalized["venue"] = ""
    return normalized


def declared_fill_mode(mode: object) -> str:
    """Normalize a recorded path mode while preserving contradictory outcomes."""
    value = getattr(mode, "value", mode)
    if value not in {"conservative", "optimistic"}:
        raise ValueError(f"unknown fill mode {value!r}")
    return str(value)
