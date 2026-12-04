from datetime import datetime, timedelta, timezone
from dataclasses import replace
from decimal import Decimal
from importlib.util import find_spec
from math import inf, nextafter

import pytest

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderState,
    ValuationObservation,
    allocation_funding_batch,
    apply_posting_batch,
    bind_paired_order_batch,
    cumulative_grid_fill_batch,
    fee_quote_valuation,
    managed_order_state_batch,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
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
from gridlab.strategy.policies.base import GridPlan
from gridlab.strategy.policies.range import StaticRange
from gridlab.strategy.policies.sizing import FixedBaseSizing
from gridlab.strategy.policies.spacing import ArithmeticSpacing


def _exact(value: str, kind: str = "native_asset_quantity") -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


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
                Candle(start + timedelta(hours=2), 90.0, 101.0, 90.0, 100.0, 1000.0, index=2),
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
    start = datetime(2025, 6, 1, tzinfo=timezone.utc)
    candles = [
        Candle(start, 100.2, 100.2, 100.2, 100.2, 1000.0, index=0),
        Candle(start + timedelta(hours=1), 100.2, 100.2, 90.0, 90.0, 1000.0, index=1),
        Candle(start + timedelta(hours=2), 90.0, 101.0, 90.0, 100.0, 1000.0, index=2),
    ]
    result, accounting, strategy = _three_candle_run(
        exchange_rules_enabled=True,
        candles=candles,
    )

    assert result.allocation_projection is not None
    assert accounting.available is True
    assert accounting.unavailable_reason is None
    assert strategy.plan is not None
    assert strategy.plan.levels == [90.0, 100.0, 111.0]
    assert strategy.plan.activation_rung_index == 1
    assert len(result.allocation_projection.completed_cycles) == 1
    cycle = result.allocation_projection.completed_cycles[0]
    assert float(cycle.realized_quote_result) == pytest.approx(5.5)
    origin_fill = next(fill for fill in result.fills if fill.grid_provenance.role == "origin_buy")
    paired_fill = next(fill for fill in result.fills if fill.grid_provenance.role == "paired_sell")
    assert origin_fill.grid_provenance.rung_id == "rung:0"
    assert paired_fill.grid_provenance.rung_id == "rung:1"
    assert origin_fill.grid_provenance.grid_plan_epoch_id == paired_fill.grid_provenance.grid_plan_epoch_id
    assert origin_fill.grid_provenance.paired_price == 101.0
    assert paired_fill.price == 101.0
    assert paired_fill.grid_provenance.origin_order_id == origin_fill.order_id
    assert paired_fill.grid_provenance.paired_obligation_id == cycle.pair_obligation_id


def test_activation_rung_sell_does_not_fill_below_its_side_specific_tick_price():
    start = datetime(2025, 6, 1, tzinfo=timezone.utc)
    candles = [
        Candle(start, 100.2, 100.2, 100.2, 100.2, 1000.0, index=0),
        Candle(start + timedelta(hours=1), 100.2, 100.2, 90.0, 90.0, 1000.0, index=1),
    ]
    result, accounting, strategy = _three_candle_run(
        exchange_rules_enabled=True,
        candles=candles,
    )

    assert strategy.plan is not None
    assert strategy.plan.levels[1] == 100.0
    assert result.paired_cycle_evidence_available is True
    assert result.allocation_projection is not None
    assert result.allocation_projection.completed_cycles == ()
    assert not any(fill.grid_provenance.role == "paired_sell" for fill in result.fills)
    assert accounting.available is True


def test_high_price_tick_aligned_paired_rung_survives_execution_requantization():
    start = datetime(2025, 6, 1, tzinfo=timezone.utc)
    center = 91171.7542
    candles = [
        Candle(start, center, center, center, center, 1000.0, index=0),
        Candle(start + timedelta(hours=1), center, center, 90000.0, 90000.0, 1000.0, index=1),
        Candle(
            start + timedelta(hours=2),
            90000.0,
            center,
            90000.0,
            center,
            1000.0,
            index=2,
        ),
    ]
    config = BacktestConfig(
        symbol="BTCEUR",
        quote_currency="EUR",
        initial_cash=1000.0,
        fees=FeeConfig(0.001, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
        exchange_rules=ExchangeRulesConfig(
            enabled=True,
            tick_size=0.0001,
            step_size=0.0001,
            min_qty=0.0001,
            min_notional=5.0,
        ),
    )
    strategy = GridStrategy(
        range_policy=StaticRange(90000.0, 2 * center - 90000.0),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(0.001),
        levels=3,
        direction="long",
    )
    accounting = GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id="run:ticket112:high-price-aligned-rung",
            allocation_id="allocation:ticket112:high-price-aligned-rung",
            base_asset="BTC",
            quote_asset="EUR",
            venue_quantity_step="0.0001",
            venue_minimum_quantity="0.0001",
        )
    )

    result = BacktestEngine(config).run(
        InMemoryDataSource(symbol="BTCEUR", _candles=candles),
        strategy,
        accounting=accounting,
    )

    assert strategy.plan is not None
    assert strategy.plan.levels[1] == center
    assert accounting.available is True, accounting.unavailable_reason
    assert result.paired_cycle_evidence_available is True
    assert result.allocation_projection is not None
    assert len(result.allocation_projection.completed_cycles) == 1
    cycle = result.allocation_projection.completed_cycles[0]
    origin_fill = next(
        fill for fill in result.fills if fill.grid_provenance.role == "origin_buy"
    )
    paired_fill = next(
        fill for fill in result.fills if fill.grid_provenance.role == "paired_sell"
    )
    assert origin_fill.grid_provenance.paired_price == center
    assert paired_fill.price == center
    assert cycle.realized_quote_result > 0


@pytest.mark.parametrize(
    ("exchange_rules_enabled", "aligned", "expected_result"),
    [
        (False, True, 5.0),
        (True, True, 5.0),
        (False, False, 5.035),
        (True, False, 5.5),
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

    # Large venue prices divided by small ticks can lose enough binary
    # precision to move a tick-aligned value by one tick on a second pass.
    high_price_quantizer = ExchangeQuantizer(
        ExchangeRulesConfig(enabled=True, tick_size=0.0001, step_size=0.0001)
    )
    aligned_price = 91171.7542
    assert high_price_quantizer.quantize_price(aligned_price, side=Side.BUY) == aligned_price
    assert high_price_quantizer.quantize_price(aligned_price, side=Side.SELL) == aligned_price
    assert high_price_quantizer.quantize_price(aligned_price) == aligned_price


def test_float_price_quantization_never_crosses_candidate_direction_at_tick_boundary() -> None:
    quantizer = ExchangeQuantizer(
        ExchangeRulesConfig(enabled=True, tick_size=0.01, step_size=0.0001)
    )
    just_below_tick = nextafter(100.0, -inf)
    just_above_tick = nextafter(100.0, inf)

    buy_price = quantizer.quantize_price(just_below_tick, side=Side.BUY)
    sell_price = quantizer.quantize_price(just_above_tick, side=Side.SELL)

    assert buy_price == 99.99
    assert sell_price == 100.01


def test_quantity_floor_does_not_round_nextafter_above_available_quantity() -> None:
    quantizer = ExchangeQuantizer(
        ExchangeRulesConfig(enabled=True, tick_size=0.01, step_size=0.1)
    )
    just_below_lot = nextafter(0.3, -inf)

    assert quantizer.quantize_qty(just_below_lot) == 0.2
    assert quantizer.quantize_qty(0.3) == 0.3


def test_legacy_grid_plan_constructor_remains_v1_compatible() -> None:
    plan = GridPlan(lower=90.0, upper=110.0, levels=[90.0, 100.0, 110.0])

    assert plan.schema_version == "grid-plan/v1"
    assert plan.logical_levels == ()
    assert plan.buy_prices == ()
    assert plan.sell_prices == ()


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
    assert cycle.proceeds_quote_quantity == Decimal("50.5")
    assert dict(cycle.attributable_fees) == {"USDT": quote_fees}
    assert cycle.realized_quote_result == ledger_result == Decimal("5.4045")


def test_venue_quantized_canonical_cycle_retains_native_asset_fee_and_quote_ledger():
    run_id = "run:ticket112:native-fee"
    allocation_id = "allocation:ticket112:native-fee"
    epoch_id = "grid-plan-epoch:ticket112:native-fee"
    event_time = DomainTime(datetime(2025, 6, 1, tzinfo=timezone.utc))
    state = apply_posting_batch(
        AllocationProjection.initial(run_id, allocation_id),
        allocation_funding_batch(
            run_id=run_id,
            allocation_id=allocation_id,
            grid_plan_epoch_id=epoch_id,
            source_event_id="event:funding",
            event_time=event_time,
            processing_position=1,
            assets={"EUR": _exact("1000.00"), "BNB": _exact("1.00000000")},
        ),
    )
    state = apply_posting_batch(
        state,
        managed_order_state_batch(
            run_id=run_id,
            allocation_id=allocation_id,
            grid_plan_epoch_id=epoch_id,
            source_event_id="event:origin-order",
            event_time=event_time,
            processing_position=2,
            order_id="order:origin",
            rung_id="rung:0",
            side="BUY",
            state=ManagedOrderState.ACTIVE,
            base_asset="BTC",
            quote_asset="EUR",
            requested_base_quantity=_exact("0.50000000"),
            fixed_quote_principal=_exact("45.00"),
            paired_rung_id="rung:1",
            paired_price=_exact("100.00"),
            venue_quantity_step=_exact("0.10000000"),
            venue_minimum_quantity=_exact("0.10000000"),
            lot_id="lot:origin",
        ),
    )
    state = apply_posting_batch(
        state,
        cumulative_grid_fill_batch(
            run_id=run_id,
            allocation_id=allocation_id,
            grid_plan_epoch_id=epoch_id,
            source_event_id="event:origin-fill",
            event_time=event_time,
            processing_position=3,
            side="BUY",
            base_asset="BTC",
            quote_asset="EUR",
            base_quantity=_exact("0.50000000"),
            quote_quantity=_exact("45.00"),
            fee_asset="BNB",
            fee_quantity=_exact("0.00100000"),
            order_id="order:origin",
            fill_id="fill:origin",
            lot_id="lot:origin",
            origin_epoch_id=epoch_id,
            order_state=ManagedOrderState.FILLED,
        ),
    )
    obligation = state.pair_obligations[0]
    state = apply_posting_batch(
        state,
        bind_paired_order_batch(
            run_id=run_id,
            allocation_id=allocation_id,
            grid_plan_epoch_id=epoch_id,
            source_event_id="event:accepted-pair",
            event_time=event_time,
            processing_position=4,
            obligation_id=obligation.obligation_id,
            accepted_order_id="order:accepted-pair",
            accepted_rung_id="rung:1",
            accepted_base_quantity=_exact("0.50000000"),
            accepted_price=_exact("100.00"),
        ),
    )
    state = apply_posting_batch(
        state,
        cumulative_grid_fill_batch(
            run_id=run_id,
            allocation_id=allocation_id,
            grid_plan_epoch_id=epoch_id,
            source_event_id="event:paired-fill",
            event_time=event_time,
            processing_position=5,
            side="SELL",
            base_asset="BTC",
            quote_asset="EUR",
            base_quantity=_exact("0.50000000"),
            quote_quantity=_exact("50.00"),
            fee_asset="BNB",
            fee_quantity=_exact("0.00100000"),
            order_id="order:accepted-pair",
            fill_id="fill:paired",
            lot_id="lot:origin",
            origin_epoch_id=epoch_id,
            order_state=ManagedOrderState.FILLED,
            paired_obligation_id=obligation.obligation_id,
        ),
    )

    assert len(state.completed_cycles) == 1
    cycle = state.completed_cycles[0]
    assert cycle.origin_epoch_id == epoch_id
    assert cycle.attributable_fees == (("BNB", Decimal("0.00200000")),)
    assert cycle.acquisition_quote_quantity == Decimal("45.00")
    assert cycle.proceeds_quote_quantity == Decimal("50.00")
    assert cycle.realized_quote_result == Decimal("5.00")
    assert state.balance("EUR") == Decimal("1005.00")
    assert state.balance("BNB") == Decimal("0.99800000")
    fees_in_quote = fee_quote_valuation(
        state,
        quote_asset="EUR",
        observations=(ValuationObservation.create("BNB", "EUR", "250.00", "240.00"),),
    )
    assert fees_in_quote["BNB"].native_amount == Decimal("0.00200000")
    assert fees_in_quote["BNB"].amount == Decimal("0.5000000000")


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
