"""Pure regime-aware transition gating.

This module converts past-only regime snapshots into deterministic adaptation
decisions. It does not place orders, activate epochs, or touch execution state.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Sequence

from gridlab.config.regime import RegimeActionPolicyConfig, RegimeGateConfig
from gridlab.indicators.regime import RegimeIndicatorSnapshot, RegimeState


class RegimeAction(str, Enum):
    HOLD = "hold"
    EXPOSURE_INCREASING_BUY = "exposure_increasing_buy"
    EXPOSURE_INCREASING_SELL = "exposure_increasing_sell"
    REDUCE_ONLY_SELL = "reduce_only_sell"


class RegimeDecisionOutcome(str, Enum):
    HOLD = "HOLD"
    BLOCK_EXPOSURE = "BLOCK_EXPOSURE"
    REQUEST_TRANSITION = "REQUEST_TRANSITION"


@dataclass(frozen=True, slots=True)
class GateEvidence:
    name: str
    passed: bool
    observed: Any
    threshold: Any
    reason: str


@dataclass(frozen=True, slots=True)
class RegimeTransitionDecision:
    outcome: RegimeDecisionOutcome
    confirmed_state: RegimeState
    previous_confirmed_state: RegimeState
    raw_state: RegimeState
    raw_state_streak: int
    persistence_bars_required: int
    epoch_age_bars: int
    proposed_center: float
    proposed_lower: float
    proposed_upper: float
    current_center: float
    current_lower: float
    current_upper: float
    current_atr: float | None
    requested_action: RegimeAction
    gates: tuple[GateEvidence, ...]
    reason: str


def decide_regime_transition(
    snapshots: Sequence[RegimeIndicatorSnapshot],
    *,
    epoch_age_bars: int,
    bars_since_last_transition: int,
    current_center: float,
    current_lower: float,
    current_upper: float,
    proposed_center: float,
    proposed_lower: float,
    proposed_upper: float,
    gates: RegimeGateConfig,
    action_policy: RegimeActionPolicyConfig,
    requested_action: RegimeAction | str = RegimeAction.HOLD,
    current_atr: float | None = None,
) -> RegimeTransitionDecision:
    """bars_since_last_transition counts from the last ACTIVATED transition,
    not from the last request, hold, or blocked attempt.
    """
    requested = _coerce_action(requested_action)
    _validate_geometry(current_lower, current_upper, proposed_lower, proposed_upper)

    raw_states = tuple(snapshot.state for snapshot in snapshots)
    raw_state, raw_state_streak = _tail_run(raw_states)
    current_atr = _resolve_current_atr(current_atr, snapshots)

    if raw_states:
        confirmed_state = _resolve_confirmed_state(raw_states, gates.persistence_bars)
        previous_confirmed_state = (
            _resolve_confirmed_state(raw_states[:-1], gates.persistence_bars)
            if len(raw_states) > 1
            else confirmed_state
        )
    else:
        confirmed_state = "UNCERTAIN"
        previous_confirmed_state = "UNCERTAIN"

    state_changed = confirmed_state != previous_confirmed_state

    current_width = current_upper - current_lower
    proposed_width = proposed_upper - proposed_lower
    center_movement_atr = None
    if current_atr is not None and current_atr > 0:
        center_movement_atr = abs(proposed_center - current_center) / current_atr
    width_change_frac = abs(proposed_width - current_width) / current_width

    enter_gate = GateEvidence(
        name="enter_persistence",
        passed=raw_state_streak >= gates.persistence_bars,
        observed={"raw_state": raw_state, "streak": raw_state_streak},
        threshold={"required": gates.persistence_bars},
        reason=(
            "latest regime state persisted long enough"
            if raw_state_streak >= gates.persistence_bars
            else "latest regime state has not persisted long enough"
        ),
    )
    exit_gate = GateEvidence(
        name="exit_persistence",
        passed=state_changed,
        observed={"previous": previous_confirmed_state, "confirmed": confirmed_state},
        threshold={"required": gates.persistence_bars},
        reason=(
            "prior confirmed state was contradicted long enough"
            if state_changed
            else "prior confirmed state still holds"
        ),
    )
    age_gate = GateEvidence(
        name="minimum_epoch_age",
        passed=epoch_age_bars >= gates.minimum_epoch_age_bars,
        observed=epoch_age_bars,
        threshold=gates.minimum_epoch_age_bars,
        reason=(
            "epoch age meets minimum"
            if epoch_age_bars >= gates.minimum_epoch_age_bars
            else "epoch is too young for another transition"
        ),
    )
    cooldown_gate = GateEvidence(
        name="cooldown",
        passed=bars_since_last_transition >= gates.cooldown_bars,
        observed=bars_since_last_transition,
        threshold=gates.cooldown_bars,
        reason=(
            "cooldown has elapsed"
            if bars_since_last_transition >= gates.cooldown_bars
            else "post-transition cooldown still active"
        ),
    )
    center_gate = GateEvidence(
        name="minimum_center_shift_atr",
        passed=center_movement_atr is not None
        and center_movement_atr >= gates.minimum_center_shift_atr,
        observed=center_movement_atr,
        threshold=gates.minimum_center_shift_atr,
        reason=(
            "center moved materially in ATR units"
            if center_movement_atr is not None
            and center_movement_atr >= gates.minimum_center_shift_atr
            else "center movement is below the material threshold"
        ),
    )
    width_gate = GateEvidence(
        name="minimum_range_width_change_fraction",
        passed=width_change_frac >= gates.minimum_range_width_change_fraction,
        observed=width_change_frac,
        threshold=gates.minimum_range_width_change_fraction,
        reason=(
            "range width changed materially"
            if width_change_frac >= gates.minimum_range_width_change_fraction
            else "range width change is below the material threshold"
        ),
    )
    # Material re-basing is allowed when either the grid center shifts materially
    # or the grid width changes materially; both measurements need not move at
    # the same time for a transition to be justified.
    material_gate = GateEvidence(
        name="material_change",
        passed=center_gate.passed or width_gate.passed,
        observed={
            "center_movement_atr": center_movement_atr,
            "width_change_fraction": width_change_frac,
            "minimum_center_shift_atr": gates.minimum_center_shift_atr,
            "minimum_range_width_change_fraction": gates.minimum_range_width_change_fraction,
        },
        threshold={
            "minimum_center_shift_atr": gates.minimum_center_shift_atr,
            "minimum_range_width_change_fraction": gates.minimum_range_width_change_fraction,
        },
        reason=(
            "proposed range differs materially"
            if center_gate.passed or width_gate.passed
            else "proposed range change is too small"
        ),
    )
    permission_gate = _permission_gate(
        confirmed_state=confirmed_state,
        requested_action=requested,
        action_policy=action_policy,
        current_center=current_center,
        current_lower=current_lower,
        proposed_center=proposed_center,
        proposed_lower=proposed_lower,
    )

    gates_out = (
        enter_gate,
        exit_gate,
        age_gate,
        cooldown_gate,
        center_gate,
        width_gate,
        material_gate,
        permission_gate,
    )

    transition_ready = (
        state_changed
        and enter_gate.passed
        and exit_gate.passed
        and age_gate.passed
        and cooldown_gate.passed
        and material_gate.passed
        and permission_gate.passed
    )
    permission_blocked = not permission_gate.passed

    if permission_blocked:
        outcome = RegimeDecisionOutcome.BLOCK_EXPOSURE
        reason = permission_gate.reason
    elif requested is RegimeAction.HOLD:
        outcome = RegimeDecisionOutcome.HOLD
        reason = "requested hold"
    elif transition_ready and requested is not RegimeAction.REDUCE_ONLY_SELL:
        outcome = RegimeDecisionOutcome.REQUEST_TRANSITION
        reason = "all transition gates passed"
    else:
        outcome = RegimeDecisionOutcome.HOLD
        reason = _hold_reason(transition_ready, state_changed)

    return RegimeTransitionDecision(
        outcome=outcome,
        confirmed_state=confirmed_state,
        previous_confirmed_state=previous_confirmed_state,
        raw_state=raw_state,
        raw_state_streak=raw_state_streak,
        persistence_bars_required=gates.persistence_bars,
        epoch_age_bars=epoch_age_bars,
        proposed_center=proposed_center,
        proposed_lower=proposed_lower,
        proposed_upper=proposed_upper,
        current_center=current_center,
        current_lower=current_lower,
        current_upper=current_upper,
        current_atr=current_atr,
        requested_action=requested,
        gates=gates_out,
        reason=reason,
    )


def _coerce_action(value: RegimeAction | str) -> RegimeAction:
    if isinstance(value, RegimeAction):
        return value
    return RegimeAction(value)


def _validate_geometry(
    current_lower: float,
    current_upper: float,
    proposed_lower: float,
    proposed_upper: float,
) -> None:
    if current_lower >= current_upper:
        raise ValueError("current_lower must be < current_upper")
    if proposed_lower >= proposed_upper:
        raise ValueError("proposed_lower must be < proposed_upper")


def _resolve_current_atr(
    current_atr: float | None,
    snapshots: Sequence[RegimeIndicatorSnapshot],
) -> float | None:
    if current_atr is not None:
        return current_atr
    for snapshot in reversed(snapshots):
        if snapshot.atr is not None:
            return snapshot.atr
    return None


def _tail_run(states: Sequence[RegimeState]) -> tuple[RegimeState, int]:
    if not states:
        return "UNCERTAIN", 0
    tail_state = states[-1]
    streak = 1
    for state in reversed(states[:-1]):
        if state != tail_state:
            break
        streak += 1
    return tail_state, streak


def _resolve_confirmed_state(
    states: Sequence[RegimeState],
    persistence_bars: int,
) -> RegimeState:
    if not states:
        return "UNCERTAIN"
    if persistence_bars < 1:
        raise ValueError("persistence_bars must be >= 1")

    confirmed = states[0]
    candidate = confirmed
    candidate_streak = 1

    for raw in states[1:]:
        if raw == confirmed:
            candidate = confirmed
            candidate_streak = 1
            continue
        if raw == candidate:
            candidate_streak += 1
        else:
            candidate = raw
            candidate_streak = 1
        if candidate_streak >= persistence_bars:
            confirmed = candidate
            candidate = confirmed
            candidate_streak = 1
    return confirmed


def _permission_gate(
    *,
    confirmed_state: RegimeState,
    requested_action: RegimeAction,
    action_policy: RegimeActionPolicyConfig,
    current_center: float,
    current_lower: float,
    proposed_center: float,
    proposed_lower: float,
) -> GateEvidence:
    allowed_actions = _allowed_actions(confirmed_state, action_policy)
    reasons: list[str] = []
    passed = True

    if requested_action.value not in allowed_actions:
        passed = False
        reasons.append(f"{confirmed_state} does not allow {requested_action.value}")

    if confirmed_state == "TREND_DOWN" and (
        proposed_center < current_center or proposed_lower < current_lower
    ):
        passed = False
        reasons.append("TREND_DOWN blocks downward bound shifts")

    if confirmed_state == "UNCERTAIN" and requested_action is not RegimeAction.HOLD:
        passed = False
        reasons.append("UNCERTAIN blocks new exposure")

    if passed:
        reason = f"{confirmed_state} permits {requested_action.value}"
    else:
        reason = "; ".join(reasons)

    return GateEvidence(
        name="state_permissions",
        passed=passed,
        observed={
            "state": confirmed_state,
            "requested_action": requested_action.value,
            "allowed_actions": allowed_actions,
        },
        threshold=allowed_actions,
        reason=reason,
    )


def _allowed_actions(
    state: RegimeState,
    action_policy: RegimeActionPolicyConfig,
) -> tuple[str, ...]:
    if state == "RANGE_NORMAL":
        return action_policy.range_normal_allowed_actions
    if state == "RANGE_HIGH_VOLATILITY":
        return action_policy.range_high_volatility_allowed_actions
    if state == "TREND_UP":
        return action_policy.trend_up_allowed_actions
    if state == "TREND_DOWN":
        return action_policy.trend_down_allowed_actions
    return action_policy.uncertain_allowed_actions


def _hold_reason(transition_ready: bool, state_changed: bool) -> str:
    if not state_changed:
        return "no confirmed regime change"
    if not transition_ready:
        return "transition gates not fully satisfied"
    return "requested action is non-transitioning"
