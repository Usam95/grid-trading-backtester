from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import numpy as np

from gridlab.config.regime import RegimeActionPolicyConfig, RegimeGateConfig
from gridlab.indicators.regime import (
    REGIME_CLASSIFIER_VERSION,
    REGIME_SNAPSHOT_SCHEMA_VERSION,
    RegimeIndicatorSnapshot,
)
from gridlab.strategy.regime_transition import (
    GateEvidence,
    RegimeAction,
    RegimeDecisionOutcome,
    decide_regime_transition,
)


BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_gate_evidence_normalizes_numpy_boolean_to_json_native_bool() -> None:
    evidence = GateEvidence(
        name="numeric_comparison",
        passed=np.bool_(True),
        observed=1.0,
        threshold=0.0,
        reason="passed",
    )

    assert evidence.passed is True


def test_gate_evidence_rejects_non_boolean_passed_values() -> None:
    with pytest.raises(TypeError, match="passed must be a boolean"):
        GateEvidence(
            name="malformed",
            passed="false",  # type: ignore[arg-type]
            observed=1.0,
            threshold=0.0,
            reason="invalid",
        )


def _snapshot(state: str, bar_index: int, *, atr: float = 10.0) -> RegimeIndicatorSnapshot:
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
        warmup=False,
        missing_values=False,
        state=state,
        reason=state.lower(),
    )


def _decision(
    states: list[str],
    *,
    gates: RegimeGateConfig,
    action_policy: RegimeActionPolicyConfig,
    requested_action: RegimeAction = RegimeAction.EXPOSURE_INCREASING_BUY,
    epoch_age_bars: int = 10,
    current_center: float = 100.0,
    current_lower: float = 90.0,
    current_upper: float = 110.0,
    proposed_center: float = 106.0,
    proposed_lower: float = 96.0,
    proposed_upper: float = 116.0,
    current_atr: float = 10.0,
    bars_since_last_transition: int | None = None,
):
    snapshots = [_snapshot(state, index, atr=current_atr) for index, state in enumerate(states)]
    return decide_regime_transition(
        snapshots,
        epoch_age_bars=epoch_age_bars,
        bars_since_last_transition=(
            epoch_age_bars if bars_since_last_transition is None else bars_since_last_transition
        ),
        current_center=current_center,
        current_lower=current_lower,
        current_upper=current_upper,
        proposed_center=proposed_center,
        proposed_lower=proposed_lower,
        proposed_upper=proposed_upper,
        gates=gates,
        action_policy=action_policy,
        requested_action=requested_action,
        current_atr=current_atr,
    )


def test_persistence_noise_does_not_confirm_transition() -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=0)
    decision = _decision(
        ["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP", "TREND_UP", "RANGE_NORMAL"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
    )

    assert decision.outcome is RegimeDecisionOutcome.HOLD
    assert decision.confirmed_state == "RANGE_NORMAL"
    assert decision.previous_confirmed_state == "RANGE_NORMAL"
    assert decision.gates[0].passed is False
    assert decision.gates[0].observed["streak"] == 1


def test_exact_persistence_confirms_transition() -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=0)
    decision = _decision(
        ["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP", "TREND_UP", "TREND_UP"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
    )

    assert decision.outcome is RegimeDecisionOutcome.REQUEST_TRANSITION
    assert decision.confirmed_state == "TREND_UP"
    assert decision.previous_confirmed_state == "RANGE_NORMAL"
    assert decision.gates[0].passed is True
    assert decision.gates[1].passed is True


def test_minimum_age_blocks_a_valid_signal() -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=2, cooldown_bars=0)
    decision = _decision(
        ["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP", "TREND_UP", "TREND_UP"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        epoch_age_bars=1,
    )

    assert decision.outcome is RegimeDecisionOutcome.HOLD
    assert decision.gates[2].passed is False
    assert decision.gates[2].observed == 1


def test_cooldown_blocks_a_second_transition() -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=2)
    decision = _decision(
        ["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP", "TREND_UP", "TREND_UP"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        epoch_age_bars=1,
    )

    assert decision.outcome is RegimeDecisionOutcome.HOLD
    assert decision.gates[3].passed is False
    assert decision.gates[3].observed == 1


@pytest.mark.parametrize(
    "proposed_center, outcome",
    [
        (101.9, RegimeDecisionOutcome.HOLD),
        (102.1, RegimeDecisionOutcome.REQUEST_TRANSITION),
    ],
)
def test_center_movement_threshold_bounds(proposed_center: float, outcome: RegimeDecisionOutcome) -> None:
    gates = RegimeGateConfig(
        persistence_bars=3,
        minimum_epoch_age_bars=0,
        cooldown_bars=0,
        minimum_center_shift_atr=0.2,
        minimum_range_width_change_fraction=0.1,
    )
    decision = _decision(
        ["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP", "TREND_UP", "TREND_UP"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        proposed_center=proposed_center,
        proposed_lower=proposed_center - 10.0,
        proposed_upper=proposed_center + 10.0,
    )

    assert decision.outcome is outcome
    assert decision.gates[4].observed == pytest.approx(abs(proposed_center - 100.0) / 10.0)
    assert decision.gates[4].threshold == 0.2
    assert decision.gates[5].threshold == 0.1


@pytest.mark.parametrize(
    "proposed_lower, proposed_upper, outcome",
    [
        (90.95, 109.05, RegimeDecisionOutcome.HOLD),
        (91.05, 108.95, RegimeDecisionOutcome.REQUEST_TRANSITION),
    ],
)
def test_range_width_threshold_bounds(
    proposed_lower: float,
    proposed_upper: float,
    outcome: RegimeDecisionOutcome,
) -> None:
    gates = RegimeGateConfig(
        persistence_bars=3,
        minimum_epoch_age_bars=0,
        cooldown_bars=0,
        minimum_center_shift_atr=0.5,
        minimum_range_width_change_fraction=0.1,
    )
    decision = _decision(
        ["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP", "TREND_UP", "TREND_UP"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        proposed_center=100.0,
        proposed_lower=proposed_lower,
        proposed_upper=proposed_upper,
    )

    assert decision.outcome is outcome
    assert decision.gates[5].observed == pytest.approx(
        abs((proposed_upper - proposed_lower) - 20.0) / 20.0
    )
    assert decision.gates[4].threshold == 0.5
    assert decision.gates[5].threshold == 0.1


def test_material_change_transition_requires_only_one_threshold() -> None:
    gates = RegimeGateConfig(
        persistence_bars=3,
        minimum_epoch_age_bars=0,
        cooldown_bars=0,
        minimum_center_shift_atr=0.5,
        minimum_range_width_change_fraction=0.1,
    )
    decision = _decision(
        ["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP", "TREND_UP", "TREND_UP"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        proposed_center=106.0,
        proposed_lower=96.0,
        proposed_upper=116.0,
        current_atr=10.0,
    )

    assert decision.outcome is RegimeDecisionOutcome.REQUEST_TRANSITION
    assert decision.gates[4].passed is True
    assert decision.gates[5].passed is False
    assert decision.gates[6].passed is True


def test_material_change_transition_requires_only_width_threshold() -> None:
    gates = RegimeGateConfig(
        persistence_bars=3,
        minimum_epoch_age_bars=0,
        cooldown_bars=0,
        minimum_center_shift_atr=0.5,
        minimum_range_width_change_fraction=0.1,
    )
    decision = _decision(
        ["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP", "TREND_UP", "TREND_UP"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        proposed_center=100.4,
        proposed_lower=89.0,
        proposed_upper=111.0,
        current_atr=10.0,
    )

    assert decision.outcome is RegimeDecisionOutcome.REQUEST_TRANSITION
    assert decision.gates[4].passed is False
    assert decision.gates[5].passed is True
    assert decision.gates[6].passed is True


def test_material_change_transition_blocks_when_neither_threshold_is_met() -> None:
    gates = RegimeGateConfig(
        persistence_bars=3,
        minimum_epoch_age_bars=0,
        cooldown_bars=0,
        minimum_center_shift_atr=0.5,
        minimum_range_width_change_fraction=0.1,
    )
    decision = _decision(
        ["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP", "TREND_UP", "TREND_UP"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        proposed_center=100.2,
        proposed_lower=90.1,
        proposed_upper=110.3,
        current_atr=10.0,
    )

    assert decision.outcome is RegimeDecisionOutcome.HOLD
    assert decision.gates[4].passed is False
    assert decision.gates[5].passed is False
    assert decision.gates[6].passed is False
    assert decision.gates[6].observed["center_movement_atr"] == pytest.approx(0.02)
    assert decision.gates[6].observed["width_change_fraction"] == pytest.approx(0.01)
    assert decision.gates[6].observed["minimum_center_shift_atr"] == 0.5
    assert decision.gates[6].observed["minimum_range_width_change_fraction"] == 0.1
    assert decision.gates[6].threshold == {
        "minimum_center_shift_atr": 0.5,
        "minimum_range_width_change_fraction": 0.1,
    }


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"minimum_center_shift_atr": 0.0}, "minimum_center_shift_atr"),
        ({"minimum_range_width_change_fraction": 0.0}, "minimum_range_width_change_fraction"),
    ],
)
def test_regime_gate_config_rejects_non_positive_material_thresholds(kwargs, expected) -> None:
    with pytest.raises(ValueError, match=expected):
        RegimeGateConfig(**kwargs)


def test_trend_down_blocks_exposure_increasing_buy_and_downward_bound_shift() -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=0)
    decision = _decision(
        ["TREND_UP", "TREND_UP", "TREND_UP", "TREND_DOWN", "TREND_DOWN", "TREND_DOWN"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        requested_action=RegimeAction.EXPOSURE_INCREASING_BUY,
        proposed_center=98.0,
        proposed_lower=88.0,
        proposed_upper=108.0,
    )

    assert decision.outcome is RegimeDecisionOutcome.BLOCK_EXPOSURE
    assert decision.confirmed_state == "TREND_DOWN"
    assert "TREND_DOWN" in decision.gates[-1].reason


def test_uncertain_blocks_new_exposure_by_default() -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=0)
    decision = _decision(
        ["TREND_UP", "TREND_UP", "TREND_UP", "UNCERTAIN", "UNCERTAIN", "UNCERTAIN"],
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        requested_action=RegimeAction.EXPOSURE_INCREASING_BUY,
        proposed_center=98.0,
        proposed_lower=88.0,
        proposed_upper=108.0,
    )

    assert decision.outcome is RegimeDecisionOutcome.BLOCK_EXPOSURE
    assert decision.confirmed_state == "UNCERTAIN"
    assert decision.gates[-1].observed["allowed_actions"] == ("hold",)


@pytest.mark.parametrize(
    "history, expected_reason",
    [
        (["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL"], "no confirmed regime change"),
        (["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP"], "no confirmed regime change"),
    ],
)
def test_stable_range_and_one_bar_spike_stay_closed(history, expected_reason) -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=0)
    decision = _decision(
        history,
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        requested_action=RegimeAction.EXPOSURE_INCREASING_BUY,
    )

    assert decision.outcome is RegimeDecisionOutcome.HOLD
    assert decision.confirmed_state == "RANGE_NORMAL"
    assert decision.previous_confirmed_state == "RANGE_NORMAL"
    assert decision.reason == expected_reason
    if history[-1] == "TREND_UP":
        assert decision.raw_state == "TREND_UP"
        assert decision.raw_state_streak == 1
        assert decision.gates[0].passed is False
    else:
        assert decision.raw_state == "RANGE_NORMAL"
        assert decision.raw_state_streak == len(history)
        assert decision.gates[0].passed is True
    assert decision.gates[1].passed is False


def test_high_volatility_state_enforces_its_configured_action_policy() -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=0)
    action_policy = RegimeActionPolicyConfig(range_high_volatility_allowed_actions=("hold",))
    decision = _decision(
        [
            "RANGE_NORMAL",
            "RANGE_NORMAL",
            "RANGE_NORMAL",
            "RANGE_HIGH_VOLATILITY",
            "RANGE_HIGH_VOLATILITY",
            "RANGE_HIGH_VOLATILITY",
        ],
        gates=gates,
        action_policy=action_policy,
        requested_action=RegimeAction.EXPOSURE_INCREASING_BUY,
    )

    assert decision.outcome is RegimeDecisionOutcome.BLOCK_EXPOSURE
    assert decision.confirmed_state == "RANGE_HIGH_VOLATILITY"
    assert decision.previous_confirmed_state == "RANGE_NORMAL"
    assert decision.gates[-1].observed["allowed_actions"] == ("hold",)
    assert "RANGE_HIGH_VOLATILITY does not allow exposure_increasing_buy" in decision.gates[-1].reason


def test_decision_is_deterministic_in_value_and_evidence() -> None:
    gates = RegimeGateConfig(
        persistence_bars=3,
        minimum_epoch_age_bars=0,
        cooldown_bars=0,
        minimum_center_shift_atr=0.2,
        minimum_range_width_change_fraction=0.1,
    )
    history = ["RANGE_NORMAL", "RANGE_NORMAL", "RANGE_NORMAL", "TREND_UP", "TREND_UP", "TREND_UP"]

    first = _decision(history, gates=gates, action_policy=RegimeActionPolicyConfig())
    second = _decision(history, gates=gates, action_policy=RegimeActionPolicyConfig())

    assert first == second
    assert first.gates == second.gates


def test_alternating_states_do_not_create_repeated_transitions() -> None:
    gates = RegimeGateConfig(persistence_bars=3, minimum_epoch_age_bars=0, cooldown_bars=0)
    history = [
        "RANGE_NORMAL" if index % 2 == 0 else "TREND_UP"
        for index in range(20)
    ]

    transitions = 0
    for end in range(1, len(history) + 1):
        decision = _decision(
            history[:end],
            gates=gates,
            action_policy=RegimeActionPolicyConfig(),
        )
        if decision.outcome is RegimeDecisionOutcome.REQUEST_TRANSITION:
            transitions += 1

    assert transitions == 0


@pytest.mark.parametrize("streak", [1, 2])
def test_default_bar_gates_block_transition_until_persistence_is_met(streak: int) -> None:
    gates = RegimeGateConfig()
    history = ["RANGE_NORMAL"] * 8 + ["TREND_UP"] * streak

    decision = _decision(
        history,
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        epoch_age_bars=240,
        bars_since_last_transition=240,
        proposed_center=116.0,
        proposed_lower=106.0,
        proposed_upper=126.0,
    )

    assert decision.outcome is RegimeDecisionOutcome.HOLD
    assert decision.gates[0].passed is False
    assert decision.gates[0].observed["streak"] == streak
    assert decision.gates[1].passed is False
    assert decision.gates[2].passed is True
    assert decision.gates[3].passed is True


def test_cooldown_uses_bars_since_last_transition_not_epoch_age() -> None:
    gates = RegimeGateConfig()
    decision = _decision(
        ["RANGE_NORMAL"] * 8 + ["TREND_UP"] * 5,
        gates=gates,
        action_policy=RegimeActionPolicyConfig(),
        epoch_age_bars=240,
        bars_since_last_transition=3,
        proposed_center=116.0,
        proposed_lower=106.0,
        proposed_upper=126.0,
    )

    assert decision.outcome is RegimeDecisionOutcome.HOLD
    assert decision.gates[2].passed is True
    assert decision.gates[3].passed is False
    assert decision.gates[3].observed == 3
