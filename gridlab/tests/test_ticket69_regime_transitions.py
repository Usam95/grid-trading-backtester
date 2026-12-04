from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import given, strategies as st

from gridlab.config.config import BacktestConfig
from gridlab.config.models import GridConfig
from gridlab.config.regime import RegimeActionPolicyConfig, RegimeAdaptationConfig, RegimeGateConfig
from gridlab.core.models import AccountState, Candle
from gridlab.data.source import InMemoryDataSource, synthetic
from gridlab.engine import BacktestEngine
from gridlab.indicators.regime import (
    REGIME_CLASSIFIER_VERSION,
    REGIME_SNAPSHOT_SCHEMA_VERSION,
    RegimeIndicatorSnapshot,
)
from gridlab.strategy.base import StrategyContext
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.base import GridPlan
from gridlab.strategy.policies.sizing import FixedBaseSizing
from gridlab.strategy.policies.regime_aware import RegimeAwareTransitionPolicy
from gridlab.strategy.regime_transition import (
    RegimeAction,
    RegimeDecisionOutcome,
    RegimeTransitionDecision,
    RegimeTransitionState,
    decide_regime_transition_incremental,
    decide_regime_transition_reference,
)


BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)
REGIME_STATES = (
    "RANGE_NORMAL",
    "RANGE_HIGH_VOLATILITY",
    "TREND_UP",
    "TREND_DOWN",
    "UNCERTAIN",
)


def _snapshot(state: str, bar_index: int, *, atr: float | None = 10.0) -> RegimeIndicatorSnapshot:
    return RegimeIndicatorSnapshot(
        schema_version=REGIME_SNAPSHOT_SCHEMA_VERSION,
        classifier_version=REGIME_CLASSIFIER_VERSION,
        bar_index=bar_index,
        timestamp=BASE_TIME + timedelta(minutes=bar_index),
        fast_ema=100.0,
        slow_ema=100.0,
        ema_relationship="flat",
        ema_slope=0.0,
        rsi=50.0,
        adx=10.0,
        atr=atr,
        atr_pct=0.01,
        volatility_percentile=0.5,
        warmup=state == "UNCERTAIN",
        missing_values=state == "UNCERTAIN",
        state=state,
        reason=state.lower(),
    )


def _decision_kwargs(
    gates: RegimeGateConfig,
    *,
    requested_action: RegimeAction = RegimeAction.EXPOSURE_INCREASING_BUY,
    proposed_center: float = 106.0,
    proposed_lower: float = 96.0,
    proposed_upper: float = 116.0,
) -> dict[str, object]:
    return {
        "epoch_age_bars": 100,
        "bars_since_last_transition": 100,
        "current_center": 100.0,
        "current_lower": 90.0,
        "current_upper": 110.0,
        "proposed_center": proposed_center,
        "proposed_lower": proposed_lower,
        "proposed_upper": proposed_upper,
        "gates": gates,
        "action_policy": RegimeActionPolicyConfig(),
        "requested_action": requested_action,
        "current_atr": 10.0,
    }


@given(
    states=st.lists(st.sampled_from(REGIME_STATES), min_size=1, max_size=80),
    persistence_bars=st.integers(min_value=1, max_value=8),
    requested_action=st.sampled_from(tuple(RegimeAction)),
)
def test_incremental_decisions_match_reference_for_random_time_ordered_histories(
    states: list[str], persistence_bars: int, requested_action: RegimeAction
) -> None:
    gates = RegimeGateConfig(
        persistence_bars=persistence_bars,
        minimum_epoch_age_bars=0,
        cooldown_bars=0,
        minimum_center_shift_atr=0.2,
        minimum_range_width_change_fraction=0.1,
    )
    snapshots = [_snapshot(state, index) for index, state in enumerate(states)]
    incremental_state = RegimeTransitionState()
    kwargs = _decision_kwargs(gates, requested_action=requested_action)

    for index, snapshot in enumerate(snapshots):
        incremental = decide_regime_transition_incremental(
            incremental_state,
            snapshot,
            **kwargs,
        )
        reference = decide_regime_transition_reference(
            snapshots[: index + 1],
            **kwargs,
        )
        assert incremental == reference


@pytest.mark.parametrize(
    (
        "states",
        "persistence_bars",
        "requested_action",
        "proposed_center",
        "proposed_lower",
        "proposed_upper",
    ),
    [
        (
            ["UNCERTAIN", "UNCERTAIN", "RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL"],
            3,
            RegimeAction.HOLD,
            100.0,
            90.0,
            110.0,
        ),
        (
            ["RANGE_NORMAL"] * 3 + ["TREND_UP"] * 3,
            3,
            RegimeAction.EXPOSURE_INCREASING_BUY,
            106.0,
            96.0,
            116.0,
        ),
        (
            ["RANGE_NORMAL", "TREND_UP"] * 5,
            2,
            RegimeAction.REDUCE_ONLY_SELL,
            106.0,
            96.0,
            116.0,
        ),
        (
            ["TREND_DOWN"] * 4,
            2,
            RegimeAction.EXPOSURE_INCREASING_BUY,
            98.0,
            88.0,
            108.0,
        ),
    ],
)
def test_incremental_decisions_match_fixed_golden_histories(
    states: list[str],
    persistence_bars: int,
    requested_action: RegimeAction,
    proposed_center: float,
    proposed_lower: float,
    proposed_upper: float,
) -> None:
    gates = RegimeGateConfig(
        persistence_bars=persistence_bars,
        minimum_epoch_age_bars=0,
        cooldown_bars=0,
        minimum_center_shift_atr=0.2,
        minimum_range_width_change_fraction=0.1,
    )
    snapshots = [
        _snapshot(raw, index, atr=None if index == 0 else 10.0)
        for index, raw in enumerate(states)
    ]
    kwargs = _decision_kwargs(
        gates,
        requested_action=requested_action,
        proposed_center=proposed_center,
        proposed_lower=proposed_lower,
        proposed_upper=proposed_upper,
    )
    kwargs["current_atr"] = None
    state = RegimeTransitionState()

    for index, snapshot in enumerate(snapshots):
        incremental = decide_regime_transition_incremental(state, snapshot, **kwargs)
        reference = decide_regime_transition_reference(snapshots[: index + 1], **kwargs)
        assert incremental == reference


def _run_incremental(
    states: list[str],
    *,
    gates: RegimeGateConfig,
    **overrides: object,
) -> tuple[list[RegimeTransitionDecision], RegimeTransitionState]:
    state = RegimeTransitionState()
    kwargs = _decision_kwargs(gates)
    kwargs.update(overrides)
    decisions = [
        decide_regime_transition_incremental(state, snapshot, **kwargs)
        for snapshot in (_snapshot(raw, index) for index, raw in enumerate(states))
    ]
    return decisions, state


@pytest.mark.parametrize(
    ("case", "states", "expected_confirmed", "expected_candidate", "expected_count"),
    [
        (
            "warmup completion",
            ["UNCERTAIN", "UNCERTAIN", "RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL"],
            "RANGE_NORMAL",
            "RANGE_NORMAL",
            1,
        ),
        (
            "persistence reset",
            ["RANGE_NORMAL"] * 3 + ["TREND_UP"] * 2 + ["RANGE_NORMAL"],
            "RANGE_NORMAL",
            "RANGE_NORMAL",
            1,
        ),
        (
            "alternating candidates",
            ["RANGE_NORMAL", "TREND_UP"] * 8,
            "RANGE_NORMAL",
            "TREND_UP",
            1,
        ),
        (
            "uncertain state",
            ["TREND_UP"] * 3 + ["UNCERTAIN"] * 3,
            "UNCERTAIN",
            "UNCERTAIN",
            1,
        ),
        (
            "repeated confirmed state",
            ["RANGE_NORMAL"] * 8,
            "RANGE_NORMAL",
            "RANGE_NORMAL",
            1,
        ),
    ],
)
def test_incremental_boundary_state_is_explicit(
    case: str,
    states: list[str],
    expected_confirmed: str,
    expected_candidate: str,
    expected_count: int,
) -> None:
    del case
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=0)
    decisions, state = _run_incremental(states, gates=gates)

    assert state.confirmed_state == expected_confirmed
    assert state.candidate_state == expected_candidate
    assert state.candidate_persistence_count == expected_count
    assert state.processed_bar_index == len(states) - 1
    assert decisions[-1].raw_state == states[-1]


def test_incremental_permission_gate_stays_fail_closed_for_downtrend() -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=0)
    decisions, state = _run_incremental(
        ["TREND_DOWN"] * 3,
        gates=gates,
        proposed_center=98.0,
        proposed_lower=88.0,
        proposed_upper=108.0,
    )

    assert state.confirmed_state == "TREND_DOWN"
    assert decisions[-1].outcome is RegimeDecisionOutcome.BLOCK_EXPOSURE
    assert "TREND_DOWN" in decisions[-1].gates[-1].reason


class _NoHistorySlice(list[RegimeIndicatorSnapshot]):
    def __getitem__(self, item):
        if isinstance(item, slice):
            raise AssertionError("transition evaluation copied a history prefix")
        return super().__getitem__(item)


class _ReferenceRegimeAwarePolicy(RegimeAwareTransitionPolicy):
    """Compatibility policy used to compare the full replay with the seam."""

    def decide_transition(
        self,
        plan: GridPlan,
        ctx: StrategyContext,
        *,
        epoch_age_bars: int,
        bars_since_last_transition: int,
        proposed_lower: float,
        proposed_upper: float,
        proposed_center: float,
        current_atr: float | None = None,
        requested_action: RegimeAction = RegimeAction.EXPOSURE_INCREASING_BUY,
    ) -> RegimeTransitionDecision | None:
        snapshot = self.snapshot_for(ctx.bar_index)
        if snapshot is None:
            return None
        return decide_regime_transition_reference(
            self.snapshots[: ctx.bar_index + 1],
            epoch_age_bars=epoch_age_bars,
            bars_since_last_transition=bars_since_last_transition,
            current_center=plan.center,
            current_lower=plan.lower,
            current_upper=plan.upper,
            proposed_center=proposed_center,
            proposed_lower=proposed_lower,
            proposed_upper=proposed_upper,
            gates=self.regime.gates,
            action_policy=self.regime.action_policy,
            requested_action=requested_action,
            current_atr=current_atr if current_atr is not None else snapshot.atr,
        )


def test_policy_observes_bars_without_history_slicing_or_copying() -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=0)
    policy = RegimeAwareTransitionPolicy(RegimeAdaptationConfig(gates=gates))
    policy.snapshots = _NoHistorySlice(
        [_snapshot("RANGE_NORMAL", index) for index in range(4)]
    )
    plan = GridPlan(lower=90.0, upper=110.0, levels=[90.0, 100.0, 110.0])

    for index, snapshot in enumerate(policy.snapshots):
        candle = Candle(
            timestamp=snapshot.timestamp or BASE_TIME,
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.0,
            volume=1_000.0,
            index=index,
        )
        account = AccountState(
            cash=10_000.0,
            equity=10_000.0,
            available_cash=10_000.0,
            last_price=100.0,
            bar_index=index,
            timestamp=candle.timestamp,
        )
        policy.decide_transition(
            plan,
            StrategyContext(candle, account, (), (), index),
            epoch_age_bars=index,
            bars_since_last_transition=index,
            proposed_lower=96.0,
            proposed_upper=116.0,
            proposed_center=106.0,
        )

    assert policy.transition_state.processed_bar_index == 3


def test_long_regime_aware_replay_matches_reference_economics() -> None:
    grid_config = GridConfig(
        levels=6,
        lower=90.0,
        upper=110.0,
        spacing="arithmetic",
        direction="long",
        adaptation_mode="regime_aware",
        regime=RegimeAdaptationConfig(
            range_policy="atr",
            range_atr_multiplier=5.0,
            gates=RegimeGateConfig(
                persistence_bars=3,
                minimum_epoch_age_bars=0,
                cooldown_bars=0,
                minimum_center_shift_atr=0.3,
                minimum_range_width_change_fraction=0.3,
            ),
        ),
    )
    config = BacktestConfig(initial_cash=10_000.0)
    incremental_strategy = GridStrategy.from_config(
        grid_config, FixedBaseSizing(1.0)
    )
    reference_strategy = GridStrategy.from_config(
        grid_config, FixedBaseSizing(1.0)
    )
    assert incremental_strategy._regime_policy is not None
    reference_strategy._regime_policy = _ReferenceRegimeAwarePolicy(grid_config.regime)
    reference_strategy.filter_policy = reference_strategy._regime_policy

    incremental_result = BacktestEngine(config).run(
        InMemoryDataSource(
            symbol="BTCUSDT",
            _candles=synthetic(
                n=1_200, start_price=100.0, regime="trend", seed=19, sigma=0.01, mu=0.001
            ).as_list(),
        ),
        incremental_strategy,
    )
    reference_result = BacktestEngine(config).run(
        InMemoryDataSource(
            symbol="BTCUSDT",
            _candles=synthetic(
                n=1_200, start_price=100.0, regime="trend", seed=19, sigma=0.01, mu=0.001
            ).as_list(),
        ),
        reference_strategy,
    )

    assert incremental_result.final_equity == pytest.approx(reference_result.final_equity)
    assert incremental_result.equity == pytest.approx(reference_result.equity)
    assert incremental_result.equity_high == pytest.approx(reference_result.equity_high)
    assert incremental_result.equity_low == pytest.approx(reference_result.equity_low)
    assert incremental_result.invested_frac == pytest.approx(reference_result.invested_frac)
    assert incremental_result.close == pytest.approx(reference_result.close)
    assert incremental_result.fees_paid == pytest.approx(reference_result.fees_paid)
    assert incremental_result.realized_pnl == pytest.approx(reference_result.realized_pnl)
    assert incremental_result.executed_quote_notional == pytest.approx(
        reference_result.executed_quote_notional
    )
    assert incremental_result.bootstrap_executed_quote_notional == pytest.approx(
        reference_result.bootstrap_executed_quote_notional
    )
    assert incremental_result.strategy_or_other_executed_quote_notional == pytest.approx(
        reference_result.strategy_or_other_executed_quote_notional
    )
    assert incremental_result.flatten_or_margin_liquidation_executed_quote_notional == pytest.approx(
        reference_result.flatten_or_margin_liquidation_executed_quote_notional
    )
    assert incremental_result.turnover_ratio == pytest.approx(reference_result.turnover_ratio)
    assert incremental_result.closed_trades == reference_result.closed_trades
    assert incremental_result.fills == reference_result.fills
    assert incremental_result.events == reference_result.events
    assert incremental_result.rejections == reference_result.rejections
    assert incremental_result.liquidated == reference_result.liquidated
    assert incremental_result.final_base_holdings == reference_result.final_base_holdings
    assert (
        incremental_result.end_of_run_base_holdings_status
        == reference_result.end_of_run_base_holdings_status
    )
    assert incremental_result.allocation_projection == reference_result.allocation_projection
    assert incremental_strategy.epochs == reference_strategy.epochs


_BENCHMARK_WARMUP_BARS = 128


def _count_incremental_transition_work(
    snapshots: list[RegimeIndicatorSnapshot],
    monkeypatch: pytest.MonkeyPatch,
) -> int:
    gates = RegimeGateConfig(persistence_bars=5, minimum_epoch_age_bars=0, cooldown_bars=0)
    kwargs = _decision_kwargs(gates)
    advance_calls = 0
    original_advance = RegimeTransitionState.advance

    def count_advance(
        state: RegimeTransitionState,
        snapshot: RegimeIndicatorSnapshot,
        persistence_bars: int,
    ) -> RegimeTransitionState:
        nonlocal advance_calls
        advance_calls += 1
        return original_advance(state, snapshot, persistence_bars)

    monkeypatch.setattr(RegimeTransitionState, "advance", count_advance)
    state = RegimeTransitionState()
    for snapshot in snapshots[:_BENCHMARK_WARMUP_BARS]:
        decide_regime_transition_incremental(state, snapshot, **kwargs)
    advance_calls = 0
    for snapshot in snapshots[_BENCHMARK_WARMUP_BARS:]:
        decide_regime_transition_incremental(state, snapshot, **kwargs)
    return advance_calls


def test_incremental_transition_scaling_is_bounded_near_linear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshots_1k = [
        _snapshot(REGIME_STATES[index % 4], index)
        for index in range(_BENCHMARK_WARMUP_BARS + 1_000)
    ]
    snapshots_4k = [
        _snapshot(REGIME_STATES[index % 4], index)
        for index in range(_BENCHMARK_WARMUP_BARS + 4_000)
    ]

    one_thousand_work = _count_incremental_transition_work(snapshots_1k, monkeypatch)
    four_thousand_work = _count_incremental_transition_work(snapshots_4k, monkeypatch)

    assert one_thousand_work == 1_000
    assert four_thousand_work == 4_000
    assert four_thousand_work <= one_thousand_work * 5.5


def test_engine_reports_replay_separately_from_preparation() -> None:
    candles = [
        Candle(
            timestamp=BASE_TIME + timedelta(minutes=index),
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.0,
            volume=1_000.0,
            index=index,
        )
        for index in range(100)
    ]
    strategy = GridStrategy.from_config(
        GridConfig(levels=4, lower=90.0, upper=110.0, direction="long"),
        FixedBaseSizing(1.0),
    )
    result = BacktestEngine(BacktestConfig()).run(
        InMemoryDataSource(symbol="BTCUSDT", _candles=candles),
        strategy,
    )

    assert result.timing.input_materialization_seconds >= 0.0
    assert result.timing.strategy_preparation_seconds >= 0.0
    assert result.timing.replay_seconds >= 0.0
    assert result.timing.result_finalization_seconds >= 0.0
