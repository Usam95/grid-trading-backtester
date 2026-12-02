from datetime import datetime, timedelta, timezone
from dataclasses import replace
from decimal import Decimal
from importlib.util import find_spec

import pytest

from gridlab.config.config import BacktestConfig
from gridlab.config.models import ExchangeRulesConfig, FeeConfig, FillConfig, SlippageConfig
from gridlab.core.enums import FillMode, Side
from gridlab.core.models import Candle
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from gridlab.engine.projection_accounting import (
    GridProjectionAccounting,
    GridProjectionAccountingContext,
)
from gridlab.execution.exchange_rules import ExchangeQuantizer
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.range import StaticRange
from gridlab.strategy.policies.sizing import FixedBaseSizing
from gridlab.strategy.policies.spacing import ArithmeticSpacing


def _three_candle_run(
    *,
    exchange_rules_enabled: bool,
    aligned: bool = False,
    maker_fee: float = 0.0,
    min_qty: float = 0.1,
    min_notional: float = 5.0,
    step_size: float = 0.1,
    candles: list[Candle] | None = None,
    spacing_policy=None,
    strategy_type=GridStrategy,
    execution: str = "reference",
):
    start = datetime(2025, 6, 1, tzinfo=timezone.utc)
    if candles is None:
        if aligned:
            candles = [
                Candle(start, 100.0, 100.0, 100.0, 100.0, 1000.0, index=0),
                Candle(start + timedelta(hours=1), 100.0, 100.0, 90.0, 90.0, 1000.0, index=1),
                Candle(start + timedelta(hours=2), 90.0, 100.0, 90.0, 100.0, 1000.0, index=2),
            ]
        else:
            candles = [
                Candle(start, 100.2, 100.2, 100.2, 100.2, 1000.0, index=0),
                Candle(start + timedelta(hours=1), 100.2, 100.2, 90.0, 90.0, 1000.0, index=1),
                Candle(start + timedelta(hours=2), 90.0, 100.3, 90.0, 100.0, 1000.0, index=2),
            ]
    lower, upper = (90.0, 110.0) if aligned else (90.13, 110.27)
    config = BacktestConfig(
        symbol="BTCUSDT",
        quote_currency="USDT",
        initial_cash=1000.0,
        fees=FeeConfig(maker_fee, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
        exchange_rules=ExchangeRulesConfig(
            enabled=exchange_rules_enabled,
            tick_size=1.0,
            step_size=step_size,
            min_qty=min_qty,
            min_notional=min_notional,
        ),
    )
    strategy = strategy_type(
        range_policy=StaticRange(lower, upper),
        spacing_policy=spacing_policy or ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(0.5),
        levels=3,
        direction="long",
    )
    accounting = GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id=f"run:ticket112:{exchange_rules_enabled}:{aligned}",
            allocation_id=f"allocation:ticket112:{exchange_rules_enabled}:{aligned}",
            base_asset="BTC",
            quote_asset="USDT",
            venue_quantity_step="0.1" if exchange_rules_enabled else None,
            venue_minimum_quantity="0.1" if exchange_rules_enabled else None,
        )
    )
    result = BacktestEngine(config).run(
        InMemoryDataSource(symbol="BTCUSDT", _candles=candles),
        strategy,
        accounting=accounting,
        execution=execution,
    )
    return result, accounting, strategy


def test_venue_quantized_rungs_bind_paired_cycle_obligations_exactly():
    result, accounting, strategy = _three_candle_run(exchange_rules_enabled=True)

    assert result.allocation_projection is not None
    assert accounting.available is True
    assert accounting.unavailable_reason is None
    assert strategy.plan is not None
    assert strategy.plan.levels == [90.0, 100.0, 111.0]
    assert strategy.plan.activation_rung_index == 1
    assert len(result.allocation_projection.completed_cycles) == 1
    cycle = result.allocation_projection.completed_cycles[0]
    assert cycle.realized_quote_result == pytest.approx(5.0)
    origin_fill = next(fill for fill in result.fills if fill.grid_provenance.role == "origin_buy")
    paired_fill = next(fill for fill in result.fills if fill.grid_provenance.role == "paired_sell")
    assert origin_fill.grid_provenance.rung_id == "rung:0"
    assert paired_fill.grid_provenance.rung_id == "rung:1"
    assert origin_fill.grid_provenance.grid_plan_epoch_id == paired_fill.grid_provenance.grid_plan_epoch_id
    assert origin_fill.grid_provenance.paired_price == 100.0
    assert paired_fill.price == 100.0
    assert paired_fill.grid_provenance.origin_order_id == origin_fill.order_id
    assert paired_fill.grid_provenance.paired_obligation_id == cycle.pair_obligation_id


@pytest.mark.parametrize(
    ("exchange_rules_enabled", "aligned", "expected_result"),
    [
        (False, True, 5.0),
        (True, True, 5.0),
        (False, False, 5.035),
        (True, False, 5.0),
    ],
)
def test_tick_aligned_and_unaligned_plans_with_rules_enabled_and_disabled(
    exchange_rules_enabled: bool,
    aligned: bool,
    expected_result: float,
) -> None:
    result, accounting, _ = _three_candle_run(
        exchange_rules_enabled=exchange_rules_enabled,
        aligned=aligned,
    )

    assert accounting.available is True, accounting.unavailable_reason
    assert result.allocation_projection is not None
    assert len(result.allocation_projection.completed_cycles) == 1
    assert float(
        result.allocation_projection.completed_cycles[0].realized_quote_result
    ) == pytest.approx(expected_result)


def test_side_specific_quantization_is_owned_by_exchange_quantizer() -> None:
    quantizer = ExchangeQuantizer(
        ExchangeRulesConfig(enabled=True, tick_size=1.0, step_size=0.1)
    )

    assert quantizer.quantize_price(90.13, side=Side.BUY) == 90.0
    assert quantizer.quantize_price(110.27, side=Side.SELL) == 111.0
    assert quantizer.quantize_price(100.2) == 100.0


def test_deliberately_wrong_accepted_paired_price_remains_unavailable():
    class WrongPairedPriceGridStrategy(GridStrategy):
        def _draft_seed_actions(self, plan, ctx, *, grid_plan_epoch_id):
            actions = super()._draft_seed_actions(
                plan, ctx, grid_plan_epoch_id=grid_plan_epoch_id
            )
            for action in actions:
                if action.grid_intent is not None and action.grid_intent.role == "origin_buy":
                    action.grid_intent = replace(
                        action.grid_intent,
                        paired_price=action.grid_intent.paired_price + 0.01,
                    )
            return actions

    result, accounting, _ = _three_candle_run(
        exchange_rules_enabled=True,
        strategy_type=WrongPairedPriceGridStrategy,
    )

    assert accounting.available is False
    assert accounting.unavailable_reason == "accepted_paired_order_contract_mismatch"
    assert result.allocation_projection is None
    assert result.paired_cycle_evidence_available is False
    assert result.paired_cycle_evidence_unavailable_reason == (
        "accepted_paired_order_contract_mismatch"
    )


def test_computed_zero_cycles_remain_distinct_from_unavailable_evidence():
    start = datetime(2025, 6, 1, tzinfo=timezone.utc)
    result, accounting, _ = _three_candle_run(
        exchange_rules_enabled=True,
        aligned=True,
        candles=[Candle(start, 100.0, 100.0, 100.0, 100.0, 1000.0, index=0)],
    )

    assert accounting.available is True
    assert result.paired_cycle_evidence_available is True
    assert result.allocation_projection is not None
    assert result.allocation_projection.completed_cycles == ()


class _ExplicitSpacing:
    def __init__(self, levels: list[float]) -> None:
        self._levels = levels

    def levels(self, lower: float, upper: float, n: int, ctx) -> list[float]:
        return list(self._levels)


@pytest.mark.parametrize(
    ("spacing", "min_qty", "min_notional", "step_size"),
    [
        (_ExplicitSpacing([99.1, 99.2, 99.3]), 0.1, 0.0, 0.1),
        (_ExplicitSpacing([90.0, 110.0, 100.0]), 0.1, 0.0, 0.1),
        (_ExplicitSpacing([90.0, 100.0, 110.0]), 0.6, 0.0, 0.1),
        (_ExplicitSpacing([90.0, 100.0, 110.0]), 0.1, 50.0, 0.1),
        (_ExplicitSpacing([90.0, 100.0, 110.0]), 0.1, 0.0, 1.0),
    ],
    ids=("collapsed-rungs", "unordered-rungs", "minimum-quantity", "minimum-notional", "quantity-step"),
)
def test_invalid_venue_rung_plans_are_rejected_before_order_placement(
    spacing: _ExplicitSpacing,
    min_qty: float,
    min_notional: float,
    step_size: float,
) -> None:
    start = datetime(2025, 6, 1, tzinfo=timezone.utc)
    result, accounting, strategy = _three_candle_run(
        exchange_rules_enabled=True,
        aligned=True,
        candles=[Candle(start, 100.0, 100.0, 100.0, 100.0, 1000.0, index=0)],
        spacing_policy=spacing,
        min_qty=min_qty,
        min_notional=min_notional,
        step_size=step_size,
    )

    assert strategy.plan is None
    assert result.fills == []
    assert accounting.projection.managed_orders == ()


def test_plan_with_nonpositive_post_fee_cycle_economics_is_rejected():
    result, accounting, strategy = _three_candle_run(
        exchange_rules_enabled=True,
        aligned=True,
        maker_fee=0.1,
        candles=[
            Candle(datetime(2025, 6, 1, tzinfo=timezone.utc), 100.0, 100.0, 100.0, 100.0, 1000.0, index=0)
        ],
    )

    assert strategy.plan is None
    assert result.fills == []
    assert accounting.projection.managed_orders == ()


def test_quote_fees_reconcile_cycle_result_to_filled_order_ledger():
    result, accounting, _ = _three_candle_run(
        exchange_rules_enabled=True,
        maker_fee=0.001,
    )

    assert accounting.available is True
    assert result.allocation_projection is not None
    cycle = result.allocation_projection.completed_cycles[0]
    origin_fill = next(fill for fill in result.fills if fill.grid_provenance.role == "origin_buy")
    paired_fill = next(fill for fill in result.fills if fill.grid_provenance.role == "paired_sell")
    quote_fees = Decimal(str(origin_fill.fee + paired_fill.fee))
    ledger_result = Decimal(str(paired_fill.notional - origin_fill.notional)) - quote_fees

    assert cycle.acquisition_quote_quantity == Decimal("45.0")
    assert cycle.proceeds_quote_quantity == Decimal("50.0")
    assert dict(cycle.attributable_fees) == {"USDT": quote_fees}
    assert cycle.realized_quote_result == ledger_result == Decimal("4.90500")


@pytest.mark.skipif(find_spec("numba") is None, reason="compiled parity requires numba")
def test_reference_and_compiled_paths_match_with_venue_rules_enabled():
    reference, reference_accounting, _ = _three_candle_run(
        exchange_rules_enabled=True,
        execution="reference",
    )
    compiled, compiled_accounting, _ = _three_candle_run(
        exchange_rules_enabled=True,
        execution="compiled",
    )

    assert reference.economic_fingerprint == compiled.economic_fingerprint
    assert reference_accounting.projection == compiled_accounting.projection
    assert reference.paired_cycle_evidence_available is True
    assert compiled.paired_cycle_evidence_available is True
    assert len(compiled.allocation_projection.completed_cycles) == 1
    assert compiled.execution_provenance.selected_path == "compiled"
