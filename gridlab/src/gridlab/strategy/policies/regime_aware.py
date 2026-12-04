"""Regime-aware runtime transition policy.

This policy bridges the past-only regime classifier with the live grid strategy.
It is intentionally stateful: it prepares per-bar regime snapshots once, exposes
those snapshots to filters, and gives the strategy a deterministic decision
surface for guarded epoch transitions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from gridlab.canonical._identity import content_identity
from gridlab.config.config import BacktestConfig
from gridlab.config.models import GridConfig
from gridlab.config.regime import RegimeAdaptationConfig
from gridlab.core.enums import Side
from gridlab.core.models import Candle
from gridlab.indicators.regime import (
    REGIME_CLASSIFIER_VERSION,
    REGIME_SNAPSHOT_SCHEMA_VERSION,
    RegimeIndicatorSnapshot,
    classify_regime_snapshots,
)
from gridlab.strategy.base import StrategyContext
from gridlab.strategy.policies.base import FilterPolicy, GridPlan, RecenterPolicy
from gridlab.strategy.regime_transition import (
    RegimeAction,
    RegimeTransitionDecision,
    RegimeTransitionState,
    decide_regime_transition_incremental,
)

_VALID_REGIME_STATES = frozenset(
    {"RANGE_NORMAL", "RANGE_HIGH_VOLATILITY", "TREND_UP", "TREND_DOWN", "UNCERTAIN"}
)


@dataclass(slots=True)
class RegimeAwareTransitionPolicy(FilterPolicy, RecenterPolicy):
    """Stateful regime bridge used only when ``adaptation_mode='regime_aware'``."""

    regime: RegimeAdaptationConfig
    snapshots: list[RegimeIndicatorSnapshot] = field(default_factory=list)
    backtest_config: BacktestConfig | None = None
    transition_state: RegimeTransitionState = field(default_factory=RegimeTransitionState)

    def prepare_run(
        self,
        candles: Sequence[Candle],
        config: BacktestConfig,
        *,
        precomputed_snapshots: Sequence[RegimeIndicatorSnapshot] | None = None,
    ) -> None:
        self.backtest_config = config
        self.snapshots = list(
            precomputed_snapshots
            if precomputed_snapshots is not None
            else classify_regime_snapshots(candles, self.regime.indicators)
        )
        self.transition_state = RegimeTransitionState()
        if precomputed_snapshots is not None:
            return
        closes: list[float] = []
        lookback = max(1, self.regime.range_lookback_bars)
        for candle, snapshot in zip(candles, self.snapshots):
            closes.append(float(candle.close))
            roll_window = closes[-lookback:]
            candle.extra["regime_state"] = snapshot.state  # type: ignore[index]
            candle.extra["regime_reason"] = snapshot.reason  # type: ignore[index]
            candle.extra["regime_warmup"] = snapshot.warmup  # type: ignore[index]
            candle.extra["regime_missing_values"] = snapshot.missing_values  # type: ignore[index]
            candle.extra["regime_classifier_version"] = snapshot.classifier_version  # type: ignore[index]
            candle.extra["atr"] = float(snapshot.atr or 0.0)  # type: ignore[index]
            candle.extra["center"] = float(snapshot.fast_ema or candle.close)  # type: ignore[index]
            candle.extra["trend_ema"] = float(snapshot.fast_ema or candle.close)  # type: ignore[index]
            candle.extra["adx"] = float(snapshot.adx or 0.0)  # type: ignore[index]
            candle.extra["rsi"] = float(snapshot.rsi or 0.0)  # type: ignore[index]
            candle.extra["roll_low"] = min(roll_window) if roll_window else float(candle.close)  # type: ignore[index]
            candle.extra["roll_high"] = max(roll_window) if roll_window else float(candle.close)  # type: ignore[index]

    def snapshot_for(self, bar_index: int) -> RegimeIndicatorSnapshot | None:
        if 0 <= bar_index < len(self.snapshots):
            return self.snapshots[bar_index]
        return None

    def observe_bar(self, bar_index: int) -> RegimeTransitionState | None:
        """Advance transition state through the next requested bar.

        The strategy may spend more than one bar cancelling and reconciling a
        pending epoch transition.  Observing every bar here keeps the
        confirmation state causal even while no decision is requested.
        """
        if not (0 <= bar_index < len(self.snapshots)):
            return None
        next_bar = (
            0
            if self.transition_state.processed_bar_index is None
            else (self.transition_state.processed_bar_index + 1)
        )
        for index in range(next_bar, bar_index + 1):
            self.transition_state.advance(
                self.snapshots[index],
                self.regime.gates.persistence_bars,
            )
        return self.transition_state

    def allow(self, side: Side, ctx: StrategyContext) -> bool:
        if side is not Side.BUY:
            return True
        matched = self._matching_snapshot(ctx)
        if matched is None:
            return False
        state, _snapshot = matched
        return state not in {"TREND_DOWN", "UNCERTAIN"}

    def _matching_snapshot(
        self, ctx: StrategyContext
    ) -> tuple[str, RegimeIndicatorSnapshot] | None:
        snapshot = self.snapshot_for(ctx.bar_index)
        if (
            snapshot is None
            or snapshot.schema_version != REGIME_SNAPSHOT_SCHEMA_VERSION
            or snapshot.classifier_version != REGIME_CLASSIFIER_VERSION
            or snapshot.bar_index != ctx.bar_index
            or snapshot.timestamp != ctx.candle.timestamp
            or snapshot.state not in _VALID_REGIME_STATES
        ):
            return None
        if "regime_state" in ctx.candle.extra:
            explicit_state = ctx.candle.extra["regime_state"]
            if (
                not isinstance(explicit_state, str)
                or explicit_state not in _VALID_REGIME_STATES
                or explicit_state != snapshot.state
            ):
                return None
        return snapshot.state, snapshot

    def replacement_buy_denial(self, ctx: StrategyContext) -> dict[str, str | int] | None:
        """Return deterministic evidence only for this policy's BUY refusal."""
        matched = self._matching_snapshot(ctx)
        if matched is None:
            return None
        state, snapshot = matched
        if state not in {"TREND_DOWN", "UNCERTAIN"}:
            return None
        bar_index = ctx.bar_index
        reason = "adaptation_policy_blocks_exposure_increasing_buy"
        decision = {
            "policy_id": "regime-aware-filter/v1",
            "reason": reason,
            "observed_state": str(state),
            "bar_index": bar_index,
            "classifier_version": snapshot.classifier_version,
            "policy_config_id": self.regime.fingerprint,
            "snapshot_identity": content_identity("regime-indicator-snapshot/v1", snapshot),
        }
        decision["policy_decision_id"] = content_identity(
            "regime-filter-decision/v1",
            {
                **decision,
                "side": "BUY",
            },
        )
        return decision

    def should_recenter(self, plan: GridPlan, ctx: StrategyContext) -> bool:
        # The strategy owns the guarded transition state machine. This hook is
        # intentionally conservative so legacy recenter logic never fires when
        # regime-aware mode is selected.
        return False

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
        self.observe_bar(ctx.bar_index)
        return decide_regime_transition_incremental(
            self.transition_state,
            snapshot,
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
            current_atr=current_atr,
        )

    def build_candidate_grid(
        self, gc: GridConfig, ctx: StrategyContext
    ) -> tuple[float, float, list[float]] | None:
        if gc.regime is None:
            return None
        if self.regime.range_policy == "atr":
            from gridlab.strategy.policies.range import ATRRange

            lower_upper = ATRRange(
                atr_mult=self.regime.range_atr_multiplier,
                atr_period=self.regime.indicators.atr_period,
            ).compute(ctx)
        else:
            from gridlab.strategy.policies.range import RollingRange

            lower_upper = RollingRange(lookback=self.regime.range_lookback_bars).compute(ctx)
        if lower_upper is None:
            return None
        lower, upper = lower_upper
        if lower >= upper:
            return None
        if gc.spacing == "atr":
            from gridlab.strategy.policies.spacing import ATRSpacing

            levels = ATRSpacing(atr_mult=self.regime.spacing_atr_multiplier).levels(
                lower, upper, gc.levels, ctx
            )
        elif gc.spacing == "geometric":
            from gridlab.strategy.policies.spacing import GeometricSpacing

            levels = GeometricSpacing().levels(lower, upper, gc.levels, ctx)
        else:
            from gridlab.strategy.policies.spacing import ArithmeticSpacing

            levels = ArithmeticSpacing().levels(lower, upper, gc.levels, ctx)
        levels = sorted(price for price in levels if price > 0)
        if len(levels) < 2:
            return None
        return lower, upper, levels
