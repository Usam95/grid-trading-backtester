"""Fail-closed, replay-free feasibility checks for Research trials.

This module is deliberately a dry-run of the canonical strategy admission
path.  It builds the same static seed actions as ``GridStrategy`` and applies
the same ``ExchangeQuantizer`` and ``ConstraintChecker`` rules used by the
engine.  A range or spacing that is derived from replay observations is
reported as deferred rather than guessed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Mapping

from gridlab.api.facade import BacktestSpec, _build_config, _build_sizing
from gridlab.config.models import GridConfig
from gridlab.core.enums import Side
from gridlab.core.models import AccountState, Candle
from gridlab.execution.constraints import ConstraintChecker, RejectReason
from gridlab.execution.exchange_rules import ExchangeQuantizer
from gridlab.strategy.base import StrategyContext
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.base import GridPlan


STATIC_FEASIBILITY_CATEGORIES = (
    "invalid_input",
    "insufficient_declared_principal",
    "venue_invalid_plan",
    "economically_non_positive_adjacent_cycle",
    "inactive_fixed_range",
    "unavailable_range",
    "unsupported_execution_combination",
)


@dataclass(frozen=True, slots=True)
class StaticFeasibilityResult:
    """Backend-owned result of a static feasibility review."""

    checked: bool
    feasible: bool
    category: str | None
    reasons: tuple[str, ...]
    required_quote: Decimal = Decimal("0")
    available_quote: Decimal = Decimal("0")
    required_base: Decimal = Decimal("0")
    available_base: Decimal = Decimal("0")
    planned_order_count: int = 0
    available_order_capacity: int | None = None
    deferred_reason: str | None = None

    def as_payload(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "feasible": self.feasible,
            "category": self.category,
            "reasons": list(self.reasons),
            "required_quote": _render(self.required_quote),
            "available_quote": _render(self.available_quote),
            "required_base": _render(self.required_base),
            "available_base": _render(self.available_base),
            "planned_order_count": self.planned_order_count,
            "available_order_capacity": self.available_order_capacity,
            "deferred_reason": self.deferred_reason,
        }


def _render(value: Decimal) -> str:
    rendered = format(
        value.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP), "f"
    )
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered or "0"


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value))


def _result(
    category: str,
    reasons: list[str],
    *,
    required_quote: Decimal = Decimal("0"),
    available_quote: Decimal = Decimal("0"),
    required_base: Decimal = Decimal("0"),
    available_base: Decimal = Decimal("0"),
    planned_order_count: int = 0,
    available_order_capacity: int | None = None,
) -> StaticFeasibilityResult:
    return StaticFeasibilityResult(
        checked=True,
        feasible=False,
        category=category,
        reasons=tuple(reasons),
        required_quote=required_quote,
        available_quote=available_quote,
        required_base=required_base,
        available_base=available_base,
        planned_order_count=planned_order_count,
        available_order_capacity=available_order_capacity,
    )


def _deferred(reason: str) -> StaticFeasibilityResult:
    return StaticFeasibilityResult(
        checked=False,
        feasible=True,
        category=None,
        reasons=(),
        deferred_reason=reason,
    )


def _seed_context(
    *,
    reference_price: float,
    available_cash: Decimal,
    base_inventory: Decimal,
) -> StrategyContext:
    timestamp = datetime(1970, 1, 1, tzinfo=timezone.utc)
    candle = Candle(
        timestamp=timestamp,
        open=reference_price,
        high=reference_price,
        low=reference_price,
        close=reference_price,
        volume=0.0,
        index=0,
    )
    equity = available_cash + base_inventory * _decimal(reference_price)
    account = AccountState(
        cash=float(available_cash),
        equity=float(equity),
        available_cash=float(available_cash),
        base_inventory=float(base_inventory),
        last_price=reference_price,
        bar_index=0,
        timestamp=timestamp,
    )
    return StrategyContext(candle, account, (), (), 0)


def review_static_grid_feasibility(
    effective: Mapping[str, Any],
    *,
    activation_price: str | int | float | Decimal | None = None,
) -> StaticFeasibilityResult:
    """Review only what can be proven without reading market history.

    Regime-aware, rolling, legacy-drift, and ATR-derived ranges are future
    dependent.  They are intentionally deferred here; the replay engine keeps
    responsibility for admitting the actual observed epoch.  Fixed static
    geometry is dry-run through the canonical strategy and execution rules.
    """

    grid_values = effective.get("grid")
    sizing_values = effective.get("sizing")
    if not isinstance(grid_values, Mapping) or not isinstance(sizing_values, Mapping):
        return _result("invalid_input", ["invalid_input: grid and sizing are required"])

    adaptation_mode = grid_values.get("adaptation_mode")
    if (
        isinstance(adaptation_mode, str)
        and adaptation_mode in {"regime_aware", "legacy_price_drift"}
    ) or grid_values.get("adaptive", False):
        return _deferred(
            "static feasibility deferred: grid bounds are derived from past-only replay"
        )
    if grid_values.get("spacing") == "atr":
        return _deferred(
            "static feasibility deferred: ATR spacing requires past-only replay observations"
        )

    mode = sizing_values.get("mode", "fixed_quote")
    if not isinstance(mode, str) or mode not in {
        "fixed_quote",
        "fixed_base",
        "percent_equity",
        "martingale",
    }:
        return _result(
            "unsupported_execution_combination",
            [f"unsupported_execution_combination: sizing mode {mode!r} is unsupported"],
        )
    market_type = effective.get("market_type", "spot")
    if not isinstance(market_type, str) or market_type.upper() not in {
        "SPOT",
        "FUTURES",
    }:
        return _result(
            "invalid_input",
            [f"invalid_input: market type {market_type!r} is unsupported"],
        )
    if market_type.upper() != "SPOT":
        return _result(
            "unsupported_execution_combination",
            ["unsupported_execution_combination: static feasibility is Spot-only"],
        )
    if grid_values.get("direction") == "short":
        return _result(
            "unsupported_execution_combination",
            [
                "unsupported_execution_combination: short direction is not admitted for Spot"
            ],
        )
    bootstrap_values = effective.get("bootstrap", {})
    if not isinstance(bootstrap_values, Mapping):
        return _result("invalid_input", ["invalid_input: bootstrap must be a mapping"])
    bootstrap_side = bootstrap_values.get("side", "LONG")
    if not isinstance(bootstrap_side, str) or bootstrap_side.upper() != "LONG":
        return _result(
            "unsupported_execution_combination",
            ["unsupported_execution_combination: Spot bootstrap must be LONG"],
        )

    lower = grid_values.get("lower")
    upper = grid_values.get("upper")
    if lower is None or upper is None:
        return _result(
            "invalid_input",
            ["invalid_input: fixed static geometry requires lower and upper bounds"],
        )

    try:
        activation_value = (
            _decimal(activation_price) if activation_price is not None else None
        )
        if activation_value is not None and (
            not activation_value.is_finite() or activation_value <= 0
        ):
            return _result(
                "invalid_input",
                ["invalid_input: activation price must be a finite positive number"],
            )
        spec = BacktestSpec.from_dict(dict(effective))
        config = _build_config(spec)
        lower_value = float(lower)
        upper_value = float(upper)
        if not math.isfinite(lower_value) or not math.isfinite(upper_value):
            return _result(
                "invalid_input",
                ["invalid_input: static geometry bounds must be finite numbers"],
            )
        grid = GridConfig(
            **{
                **dict(grid_values),
                "adaptation_mode": "fixed",
                "adaptive": False,
                "regime": None,
            }
        )
        strategy = GridStrategy.from_config(grid, _build_sizing(spec))
        reference_price = (
            float(activation_value)
            if activation_value is not None
            else (lower_value + upper_value) / 2.0
        )
        if not math.isfinite(reference_price) or reference_price <= 0:
            return _result(
                "invalid_input",
                [
                    "invalid_input: activation price must be a finite positive number"
                    if activation_price is not None
                    else "invalid_input: static geometry midpoint must be finite and positive"
                ],
            )
        context = _seed_context(
            reference_price=reference_price,
            available_cash=_decimal(config.initial_cash),
            base_inventory=Decimal("0"),
        )
        levels = sorted(
            price
            for price in strategy.spacing_policy.levels(
                lower_value, upper_value, grid.levels, context
            )
            if price > 0 and math.isfinite(price)
        )
        if len(levels) < 2:
            return _result(
                "invalid_input",
                [
                    "invalid_input: static geometry produces fewer than two positive levels"
                ],
            )
        plan = GridPlan(lower=lower_value, upper=upper_value, levels=levels)
    except (TypeError, ValueError, KeyError, ArithmeticError) as exc:
        return _result("invalid_input", [f"invalid_input: {exc}"])

    quantizer = ExchangeQuantizer(config.exchange_rules)
    if (
        activation_price is not None
        and strategy.direction == "long"
        and reference_price <= levels[0] + 1e-12
    ):
        return _result(
            "inactive_fixed_range",
            [
                "inactive_fixed_range: long grid "
                f"[{_render(_decimal(lower_value))}, {_render(_decimal(upper_value))}] "
                "has no initial buy rung below activation price "
                f"{_render(activation_value if activation_value is not None else Decimal('0'))}"
            ],
        )
    bootstrap_spend = _decimal(config.initial_cash) * _decimal(
        config.bootstrap.base_fraction
    )
    bootstrap_qty = (
        bootstrap_spend / _decimal(reference_price)
        if reference_price > 0
        else Decimal("0")
    )
    if quantizer.enabled:
        bootstrap_qty = _decimal(quantizer.quantize_qty(float(bootstrap_qty)))
    slip_fraction = _decimal(config.slippage.spread_frac + config.slippage.impact_frac)
    bootstrap_price = _decimal(reference_price) * (Decimal("1") + slip_fraction)
    bootstrap_fee = bootstrap_price * bootstrap_qty * _decimal(config.fees.taker)
    available_quote = (
        _decimal(config.initial_cash) - bootstrap_price * bootstrap_qty - bootstrap_fee
    )
    available_base = bootstrap_qty
    context = _seed_context(
        reference_price=reference_price,
        available_cash=available_quote,
        base_inventory=available_base,
    )
    actions = strategy._draft_seed_actions(
        plan, context, grid_plan_epoch_id="static-feasibility"
    )
    if not actions:
        return _result(
            "invalid_input",
            ["invalid_input: static geometry and sizing produce no seed orders"],
        )

    checker = ConstraintChecker(
        config.constraints,
        config.market_type,
        config.margin.allow_short,
        config.margin.leverage,
    )
    required_quote = Decimal("0")
    required_base = Decimal("0")
    reserved_quote = Decimal("0")
    reserved_base = Decimal("0")
    quantized_orders: dict[int, tuple[float, float]] = {}
    reasons: list[str] = []
    venue_capacity = config.constraints.max_open_orders

    for action in actions:
        if action.side is None or action.price is None:
            reasons.append("invalid_input: generated seed order has no side or price")
            continue
        if quantizer.enabled:
            quantized = quantizer.apply(float(action.price), float(action.qty or 0.0))
            if not quantized.ok:
                reasons.append(
                    "venue_invalid_plan: "
                    f"rung {action.client_tag or '?'} fails canonical {quantized.reason} "
                    f"after tick/step quantization"
                )
                continue
            price = quantized.price
            qty = quantized.qty
        else:
            price = float(action.price)
            qty = float(action.qty or 0.0)
        quantized_orders[int((action.client_tag or "grid:-1").split(":")[-1])] = (
            price,
            qty,
        )
        notional = _decimal(price) * _decimal(qty)
        fee = notional * _decimal(config.fees.maker)
        if action.side is Side.BUY:
            required_quote += notional + fee
        else:
            required_base += _decimal(qty)
        reason = checker.check(
            side=action.side,
            qty=qty,
            price=price,
            base_inventory=float(available_base),
            equity=context.account.equity,
            last_price=reference_price,
            open_orders=len(quantized_orders) - 1,
            available_cash=float(available_quote - reserved_quote),
            available_base=float(available_base - reserved_base),
        )
        if reason is not RejectReason.OK:
            if reason is RejectReason.INSUFFICIENT_CASH:
                reasons.append(
                    "insufficient_declared_principal: "
                    f"rung {action.client_tag or '?'} requires quote {_render(notional + fee)} "
                    f"but available quote allocation after bootstrap is {_render(available_quote - reserved_quote)}"
                )
            elif reason is RejectReason.INSUFFICIENT_BASE:
                reasons.append(
                    "insufficient_declared_principal: "
                    f"rung {action.client_tag or '?'} requires base {_render(_decimal(qty))} "
                    f"but available base allocation after bootstrap is {_render(available_base - reserved_base)}"
                )
            else:
                reasons.append(
                    "venue_invalid_plan: "
                    f"rung {action.client_tag or '?'} fails canonical constraint {reason.value}"
                )
        if action.side is Side.BUY:
            reserved_quote += notional + fee
        else:
            reserved_base += _decimal(qty)

    # A future paired sell is still a static economic obligation.  Use the
    # same maker fee and quantizer as the engine, without observing fills.
    for index, (buy_price, buy_qty) in quantized_orders.items():
        if index < 0 or index + 1 >= len(plan.levels):
            continue
        paired_price = float(plan.levels[index + 1])
        paired_qty = buy_qty
        if quantizer.enabled:
            paired = quantizer.apply(paired_price, paired_qty)
            if not paired.ok:
                reasons.append(
                    "venue_invalid_plan: paired sell for "
                    f"rung:{index} fails canonical {paired.reason}"
                )
                continue
            paired_price, paired_qty = paired.price, paired.qty
        buy_cost = (
            _decimal(buy_price)
            * _decimal(buy_qty)
            * (Decimal("1") + _decimal(config.fees.maker))
        )
        sell_proceeds = (
            _decimal(paired_price)
            * _decimal(paired_qty)
            * (Decimal("1") - _decimal(config.fees.maker))
        )
        if sell_proceeds <= buy_cost:
            reasons.append(
                "economically_non_positive_adjacent_cycle: "
                f"rung:{index}->rung:{index + 1} yields net quote edge "
                f"{_render(sell_proceeds - buy_cost)} after maker fees"
            )

    if required_quote > available_quote:
        reasons.append(
            "insufficient_declared_principal: initial grid requires quote "
            f"{_render(required_quote)} but available quote allocation is "
            f"{_render(available_quote)}"
        )
    if required_base > available_base:
        reasons.append(
            "insufficient_declared_principal: initial grid requires base "
            f"{_render(required_base)} but available base allocation is "
            f"{_render(available_base)}"
        )

    if reasons:
        primary = (
            "economically_non_positive_adjacent_cycle"
            if any(
                reason.startswith("economically_non_positive_adjacent_cycle")
                for reason in reasons
            )
            else "insufficient_declared_principal"
            if any(
                reason.startswith("insufficient_declared_principal")
                for reason in reasons
            )
            else "venue_invalid_plan"
            if any(reason.startswith("venue_invalid_plan") for reason in reasons)
            else "invalid_input"
        )
        return _result(
            primary,
            reasons,
            required_quote=required_quote,
            available_quote=available_quote,
            required_base=required_base,
            available_base=available_base,
            planned_order_count=len(actions),
            available_order_capacity=venue_capacity,
        )
    return StaticFeasibilityResult(
        checked=True,
        feasible=True,
        category=None,
        reasons=(),
        required_quote=required_quote,
        available_quote=available_quote,
        required_base=required_base,
        available_base=available_base,
        planned_order_count=len(actions),
        available_order_capacity=venue_capacity,
    )
