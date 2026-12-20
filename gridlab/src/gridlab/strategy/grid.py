"""The unified grid strategy.

One implementation covers classic and adaptive grids by composing policies:
range + spacing build the rung ladder; sizing sets order size; filters gate new
exposure; an exit policy overlays SL/TP; a recenter policy rebuilds a drifting
grid. The core grid mechanic is fill-driven and lives in `on_bar`:

    when a BUY rung fills  -> ensure a SELL exists one rung higher (take profit)
    when a SELL rung fills -> ensure a BUY exists one rung lower (re-buy dip)

This pairing works for long-only spot grids (no seed inventory needed — sells
appear only after a buy fills) and for neutral grids (seeded both sides from
bootstrap inventory). All order placement goes through EngineActions, so the
engine remains the single authority over cash and order state.
"""

from __future__ import annotations

from decimal import Decimal
from math import isfinite
from typing import Optional, Sequence

from gridlab.canonical._identity import content_identity
from gridlab.canonical.order_decisions import (
    DecisionKind,
    OrderDecision,
    OrderDecisionInput,
    decide_fill_reaction,
    decide_initial_orders,
)
from gridlab.canonical.configuration import Spacing
from gridlab.canonical.epoch_transition import EpochTransitionEvaluation
from gridlab.config.models import GridConfig
from gridlab.config.config import BacktestConfig
from gridlab.core.actions import EngineAction, GridOrderIntent, ReplacementSuppressionIntent
from gridlab.core.enums import MarketType, Side
from gridlab.core.models import Candle, Fill
from gridlab.execution.exchange_rules import ExchangeQuantizer
from gridlab.strategy.base import Strategy, StrategyContext
from gridlab.strategy.policies.base import (
    ExitPolicy,
    FilterPolicy,
    GridPlan,
    RangePolicy,
    RecenterPolicy,
    SizingPolicy,
    SpacingPolicy,
)
from gridlab.strategy.policies.filters import NoFilter
from gridlab.strategy.policies.regime_aware import RegimeAwareTransitionPolicy
from gridlab.strategy.policies.range import StaticRange, ATRRange, RollingRange
from gridlab.strategy.policies.recenter import DriftRecenter, NoRecenter
from gridlab.strategy.policies.sltp import NoExit, StopTakeExit
from gridlab.strategy.policies.sizing import FixedQuoteSizing
from gridlab.strategy.policies.spacing import (
    ArithmeticSpacing,
    ATRSpacing,
    GeometricSpacing,
)
from gridlab.strategy.regime_transition import RegimeDecisionOutcome

_EPS = 1e-9


class _CompositeFilterPolicy:
    def __init__(self, first: FilterPolicy, second: FilterPolicy) -> None:
        self.first = first
        self.second = second

    def allow(self, side: Side, ctx: StrategyContext) -> bool:
        return self.first.allow(side, ctx) and self.second.allow(side, ctx)

    def replacement_buy_denial(self, ctx: StrategyContext):
        if not self.first.allow(Side.BUY, ctx):
            return None
        decision = getattr(self.second, "replacement_buy_denial", None)
        return decision(ctx) if decision is not None else None


class GridStrategy(Strategy):
    def __init__(
        self,
        *,
        range_policy: RangePolicy,
        spacing_policy: SpacingPolicy,
        sizing_policy: SizingPolicy,
        levels: int = 10,
        direction: str = "neutral",
        filter_policy: Optional[FilterPolicy] = None,
        exit_policy: Optional[ExitPolicy] = None,
        recenter_policy: Optional[RecenterPolicy] = None,
        regime_policy: Optional[RegimeAwareTransitionPolicy] = None,
        grid_config: Optional[GridConfig] = None,
        canonical_configuration_id: str | None = None,
    ) -> None:
        self.range_policy = range_policy
        self.spacing_policy = spacing_policy
        self.sizing_policy = sizing_policy
        self.levels = levels
        self.direction = direction
        self.filter_policy = filter_policy or NoFilter()
        self.exit_policy = exit_policy or NoExit()
        self.recenter_policy = recenter_policy or NoRecenter()
        self._regime_policy = regime_policy
        self._regime_mode = regime_policy is not None
        self._backtest_config: BacktestConfig | None = None
        self._grid_config = grid_config
        if canonical_configuration_id is not None and not canonical_configuration_id:
            raise ValueError("canonical configuration identity cannot be empty")
        # Exact historical execution may opt into a canonical configuration
        # identity. In that mode the canonical producer owns adaptation and
        # range changes; legacy policies remain untouched for ordinary runs.
        self._canonical_configuration_id = canonical_configuration_id

        self.plan: Optional[GridPlan] = None
        self._seeded = False
        self._stop_price: Optional[float] = None
        self._take_price: Optional[float] = None
        self._untradeable_exit_base_qty = 0.0
        self._current_epoch_started_bar: int = -1
        self._current_grid_plan_epoch_id: str | None = None
        self._last_transition_activated_bar: int | None = None
        self._transition_pending: bool = False
        self._transition_record: dict | None = None
        self._last_plan_admission_failure: tuple[str, dict] | None = None
        self.plan_rejection_counts: dict[str, int] = {}
        self._last_candidate_activation_rung_index: int | None = None
        self._last_candidate_logical_levels: tuple[float, ...] = ()
        self._last_candidate_buy_prices: tuple[float, ...] = ()
        self._last_candidate_sell_prices: tuple[float, ...] = ()
        self._pending_transition_late_fills: list[Fill] = []
        self._pending_transition_late_fill_order_ids_seen: set[str] = set()
        # Net base acquired at each origin rung that still needs a paired sell.
        self._unpaired_base_by_rung: dict[int, float] = {}
        # Portion of each obligation not represented by an active paired sell.
        self._pending_paired_sell_qty_by_rung: dict[int, float] = {}

        # Grid-plan epoch evidence: one record per (re)build of ``self.plan``,
        # in execution order. Adaptive Studio evidence and tests read this
        # directly off the strategy instance after a run — it is never
        # inferred or reconstructed after the fact.
        self.epochs: list[dict] = []
        # Exact decisions remain the authoritative request evidence. EngineAction
        # values below are only the historical float execution projection.
        self.exact_order_decision_trace: list[OrderDecision] = []
        self.exact_decision_refusals: list[str] = []
        self._exact_decision_fingerprints_seen: set[str] = set()
        self._exact_cause_fingerprints: dict[tuple[str, str, str, str], str] = {}
        self._exact_last_source_sequence: dict[tuple[str, str, str], int] = {}
        self._exact_active_epoch_id: str | None = None

    # ---------------------------------------------------------------- factory

    @classmethod
    def from_config(
        cls,
        gc: GridConfig,
        sizing_policy: SizingPolicy,
        *,
        filter_policy: Optional[FilterPolicy] = None,
        exit_policy: Optional[ExitPolicy] = None,
    ) -> "GridStrategy":
        adaptation_mode = gc.effective_adaptation_mode

        if adaptation_mode == "regime_aware":
            if gc.regime is None:
                raise ValueError("regime-aware adaptation requires regime configuration")
            regime_policy = RegimeAwareTransitionPolicy(gc.regime)
            if gc.regime.range_policy == "atr":
                # Share the regime indicator ATR period with range sizing so
                # the engine and the Studio's effective configuration surface
                # stay on the same past-only ATR series.
                range_policy: RangePolicy = ATRRange(
                    atr_mult=gc.regime.range_atr_multiplier,
                    atr_period=gc.regime.indicators.atr_period,
                )
            else:
                range_policy = RollingRange(lookback=gc.regime.range_lookback_bars)

            if gc.spacing == "geometric":
                spacing: SpacingPolicy = GeometricSpacing()
            elif gc.spacing == "atr":
                spacing = ATRSpacing(atr_mult=gc.regime.spacing_atr_multiplier)
            else:
                spacing = ArithmeticSpacing()

            if exit_policy is None and (gc.stop_loss_frac > 0 or gc.take_profit_frac > 0):
                exit_policy = StopTakeExit(
                    stop_frac=gc.stop_loss_frac, take_frac=gc.take_profit_frac
                )

            effective_filter = (
                regime_policy
                if filter_policy is None
                else _CompositeFilterPolicy(filter_policy, regime_policy)
            )

            return cls(
                range_policy=range_policy,
                spacing_policy=spacing,
                sizing_policy=sizing_policy,
                levels=gc.levels,
                direction=gc.direction,
                filter_policy=effective_filter,
                exit_policy=exit_policy,
                recenter_policy=regime_policy,
                regime_policy=regime_policy,
                grid_config=gc,
            )

        # Range policy
        if gc.adaptive:
            if gc.range_policy is not None:
                policy_name = gc.range_policy
            else:
                # Backward-compatible inference for callers that predate the
                # explicit ``range_policy`` field (Ticket 47): ATR spacing, or
                # any non-zero atr_mult, implies an ATR range.
                policy_name = "atr" if (gc.spacing == "atr" or gc.atr_mult) else "rolling"
            if policy_name == "atr":
                range_policy = ATRRange(
                    atr_mult=gc.atr_mult,
                    atr_period=gc.atr_period,
                )
            else:
                range_policy = RollingRange(lookback=gc.lookback)
            recenter: RecenterPolicy = DriftRecenter(drift_frac=gc.recenter_drift_frac or 0.25)
        else:
            assert gc.lower is not None and gc.upper is not None
            range_policy = StaticRange(gc.lower, gc.upper)
            recenter = (
                DriftRecenter(gc.recenter_drift_frac)
                if gc.recenter_drift_frac > 0
                else NoRecenter()
            )

        # Spacing policy
        if gc.spacing == "geometric":
            spacing = GeometricSpacing()
        elif gc.spacing == "atr":
            spacing = ATRSpacing(atr_mult=gc.atr_mult)
        else:
            spacing = ArithmeticSpacing()

        # Exit policy
        if exit_policy is None and (gc.stop_loss_frac > 0 or gc.take_profit_frac > 0):
            exit_policy = StopTakeExit(stop_frac=gc.stop_loss_frac, take_frac=gc.take_profit_frac)

        return cls(
            range_policy=range_policy,
            spacing_policy=spacing,
            sizing_policy=sizing_policy,
            levels=gc.levels,
            direction=gc.direction,
            filter_policy=filter_policy,
            exit_policy=exit_policy,
            recenter_policy=recenter,
            grid_config=gc,
        )

    # ------------------------------------------------------------------ hooks

    def prepare_run(self, candles: Sequence[Candle], config: BacktestConfig | None = None) -> None:
        """Optional engine hook for regime-aware runs.

        Legacy paths ignore this hook. Regime-aware runs cache the full
        past-only snapshot series here so the per-bar loop can remain
        deterministic and causal.
        """
        self._reset_exact_decision_state()
        if config is not None:
            self._backtest_config = config
        if not self._regime_mode or self._regime_policy is None:
            return
        self._regime_policy.prepare_run(
            candles, config or self._backtest_config or BacktestConfig()
        )

    def prepare_run_cached(
        self,
        candles: Sequence[Candle],
        config: BacktestConfig | None,
        prepared_data: object,
    ) -> None:
        """Bind one fresh strategy to immutable, precomputed market traces."""
        self._reset_exact_decision_state()
        if config is not None:
            self._backtest_config = config
        if not self._regime_mode or self._regime_policy is None:
            return
        snapshots = getattr(prepared_data, "indicator_snapshots", None)
        self._regime_policy.prepare_run(
            candles,
            config or self._backtest_config or BacktestConfig(),
            precomputed_snapshots=snapshots,
        )

    def _reset_exact_decision_state(self) -> None:
        """Start a clean exact-decision trace and deduplication scope per run."""
        self.exact_order_decision_trace = []
        self.exact_decision_refusals = []
        self._exact_decision_fingerprints_seen = set()
        self._exact_cause_fingerprints = {}
        self._exact_last_source_sequence = {}
        self._exact_active_epoch_id = None

    def on_start(self, ctx: StrategyContext) -> list[EngineAction]:
        if ctx.exact_decision_mode:
            return self._consume_exact_decisions(ctx, initial_boundary=True)
        if self._canonical_configuration_id is not None:
            self.exact_decision_refusals.append("canonical_exact_decision_mode_required")
            return []
        if self._regime_mode:
            return self._regime_on_start(ctx)
        return self._maybe_build_and_seed(ctx)

    def on_bar(self, ctx: StrategyContext) -> list[EngineAction]:
        if ctx.exact_decision_mode:
            return self._consume_exact_decisions(ctx, initial_boundary=False)
        if self._canonical_configuration_id is not None:
            self.exact_decision_refusals.append("canonical_exact_decision_mode_required")
            return []
        if self._regime_mode:
            return self._regime_on_bar(ctx)
        actions: list[EngineAction] = []

        # 1) (Re)build only after the replacement ladder has been admitted.
        # A failed drift replacement must leave the existing plan and its
        # reservations intact; canceling first could strand the run with no
        # active epoch or silently discard backed obligations.
        if self.plan is None:
            actions += self._maybe_build_and_seed(ctx, reason="initial")
        elif self.recenter_policy.should_recenter(self.plan, ctx):
            previous_plan = self.plan
            cancelled_tags = sorted(o.client_tag for o in ctx.open_orders if o.client_tag)
            replacement = self._maybe_build_and_seed(
                ctx, reason="recenter", cancelled_tags=cancelled_tags
            )
            if self.plan is not previous_plan:
                actions.append(EngineAction.cancel_all())
                actions += replacement
            # After a rebuild we still process this bar's fills below.

        if self.plan is None:
            return actions

        # 2) Fill-driven pairing: react to this bar's fills.
        actions += self._react_to_fills(ctx)

        # 3) Exit overlay (SL / TP) as reduce-only resting orders.
        actions += self._manage_exits(ctx)

        return actions

    def on_finish(self, ctx: StrategyContext) -> list[EngineAction]:
        if self._canonical_configuration_id is not None and not ctx.exact_decision_mode:
            self.exact_decision_refusals.append("canonical_exact_decision_mode_required")
            return []
        if not ctx.exact_decision_mode and self.plan is not None and ctx.fills_this_bar:
            return self._react_to_fills(ctx)
        # Leave positions open by default; the engine/report mark-to-market the
        # final bar. Callers that want realized-only results can flatten here.
        return []

    @property
    def pending_paired_sell_quantities(self) -> dict[int, float]:
        """Unpaired base not currently covered by an active paired sell."""
        return dict(self._pending_paired_sell_qty_by_rung)

    @property
    def untradeable_exit_base_qty(self) -> float:
        """Spot base below the configured venue step after exit sizing."""
        return self._untradeable_exit_base_qty

    def _exact_mode_is_supported(self, request: OrderDecisionInput) -> bool:
        """Keep the opt-in adapter within the legacy policy it can prove equivalent."""
        if self._canonical_configuration_id is not None:
            return self._canonical_exact_mode_is_supported(request)
        if (
            self._backtest_config is None
            or self._backtest_config.symbol != request.epoch.configuration.symbol
            or self._regime_mode
            or self.direction != "long"
            or type(self.range_policy) is not StaticRange
            or type(self.spacing_policy) not in {ArithmeticSpacing, GeometricSpacing}
            or type(self.filter_policy) is not NoFilter
            or type(self.exit_policy) is not NoExit
            or type(self.recenter_policy) is not NoRecenter
            or type(self.sizing_policy) is not FixedQuoteSizing
            or request.initial_roles != ("BUY",)
        ):
            return False
        try:
            legacy_principal = Decimal(str(self.sizing_policy.quote))
            legacy_lower = Decimal(str(self.range_policy.lower))
            legacy_upper = Decimal(str(self.range_policy.upper))
        except Exception:
            return False
        expected_spacing = (
            ArithmeticSpacing
            if request.epoch.configuration.spacing is Spacing.ARITHMETIC
            else GeometricSpacing
        )
        return (
            legacy_principal == request.epoch.plan.fixed_quote_principal.decimal
            and self.levels == request.epoch.configuration.rung_count
            and type(self.spacing_policy) is expected_spacing
            and legacy_lower == request.epoch.plan.lower.decimal
            and legacy_upper == request.epoch.plan.upper.decimal
            and Decimal(str(self._backtest_config.fees.maker))
            == request.epoch.configuration.maker_fee.decimal
            and Decimal(str(self._backtest_config.fees.taker))
            == request.epoch.configuration.taker_fee.decimal
        )

    def _canonical_exact_mode_is_supported(self, request: OrderDecisionInput) -> bool:
        """Validate the declared canonical strategy envelope without recomputing it.

        A canonical epoch may legitimately change its derived bounds after a
        regime transition. The stable configuration identity binds immutable
        strategy choices while the supplied epoch and transition evaluation
        bind those derived values.
        """
        if (
            self._backtest_config is None
            or self._regime_mode
            or self._backtest_config.symbol != request.epoch.configuration.symbol
            or request.epoch.configuration.configuration_id != self._canonical_configuration_id
            or self.direction != "long"
            or type(self.filter_policy) is not NoFilter
            or type(self.exit_policy) is not NoExit
            or type(self.recenter_policy) is not NoRecenter
            or type(self.sizing_policy) is not FixedQuoteSizing
            or request.initial_roles != ("BUY",)
        ):
            return False
        try:
            principal = Decimal(str(self.sizing_policy.quote))
            expected_spacing = (
                ArithmeticSpacing
                if request.epoch.configuration.spacing is Spacing.ARITHMETIC
                else GeometricSpacing
            )
            return (
                principal == request.epoch.plan.fixed_quote_principal.decimal
                and self.levels == request.epoch.configuration.rung_count
                and type(self.spacing_policy) is expected_spacing
                and Decimal(str(self._backtest_config.fees.maker))
                == request.epoch.configuration.maker_fee.decimal
                and Decimal(str(self._backtest_config.fees.taker))
                == request.epoch.configuration.taker_fee.decimal
            )
        except (AttributeError, TypeError, ValueError):
            return False

    def _canonical_epoch_is_authorized(self, request: OrderDecisionInput) -> bool:
        """Require canonical transition evidence before changing active epochs."""
        active_epoch_id = self._exact_active_epoch_id
        if active_epoch_id is None:
            return request.transition_evaluation is None
        if request.epoch.epoch_id == active_epoch_id:
            evaluation = request.transition_evaluation
            if evaluation is None:
                return True
            if (
                not isinstance(evaluation, EpochTransitionEvaluation)
                or evaluation.schema_version != "epoch-transition-evaluation/v1"
                or evaluation.active_epoch_id != active_epoch_id
            ):
                return False
            # Existing fills may need an inventory-reducing paired SELL while
            # a proposed epoch is held. The producer owns side-specific
            # permissions. A repeated initial placement must wait until the
            # existing epoch is again the active placement authority.
            return request.cause.kind is DecisionKind.FILL or (
                evaluation.current_phase.value == "ACTIVE" and evaluation.refusal_reason is None
            )
        evaluation = request.transition_evaluation
        return bool(
            request.cause.kind is DecisionKind.INITIAL
            and isinstance(evaluation, EpochTransitionEvaluation)
            and evaluation.schema_version == "epoch-transition-evaluation/v1"
            and evaluation.active_epoch_id == active_epoch_id
            and evaluation.proposed_epoch_id == request.epoch.epoch_id
            and evaluation.proposed_epoch == request.epoch
            and evaluation.refusal_reason is None
            and evaluation.current_phase.value == "ACTIVE"
            and evaluation.replacement_activation is not None
            and evaluation.replacement_activation.ladder_placement_allowed
        )

    @staticmethod
    def _float_projection(value: object) -> float:
        exact = getattr(value, "decimal", None)
        if not isinstance(exact, Decimal) or not exact.is_finite() or exact <= 0:
            raise ValueError("exact order term is invalid")
        projected = float(exact)
        if not isfinite(projected) or Decimal(str(projected)) != exact:
            raise ValueError("exact order term cannot round-trip through historical float")
        return projected

    def _consume_exact_decisions(
        self,
        ctx: StrategyContext,
        *,
        initial_boundary: bool,
    ) -> list[EngineAction]:
        """Consume only caller-supplied canonical inputs; never rebuild policy here."""
        if not ctx.exact_order_decision_inputs:
            if initial_boundary:
                self.exact_decision_refusals.append("exact_initial_decision_input_missing")
            return []

        actions: list[EngineAction] = []
        seen_causes: set[tuple[str, str, str, str]] = set()
        for request in ctx.exact_order_decision_inputs:
            if not isinstance(request, OrderDecisionInput):
                self.exact_decision_refusals.append("exact_decision_input_has_unsupported_type")
                continue
            if request.schema_version not in {
                "order-decision-input/v1",
                "order-decision-input/v2",
            }:
                self.exact_decision_refusals.append(
                    "historical_non_qualifying_decision_input_rejected"
                )
                continue
            cause = request.cause
            source_key = (cause.source_system, cause.source_stream, cause.generation_id)
            cause_key = (*source_key, cause.event_id)
            previous_fingerprint = self._exact_cause_fingerprints.get(cause_key)
            if previous_fingerprint is not None:
                reason = (
                    "duplicate_exact_decision_cause"
                    if previous_fingerprint == request.fingerprint
                    else "conflicting_exact_decision_cause"
                )
                self.exact_decision_refusals.append(reason)
                continue
            if cause_key in seen_causes:
                self.exact_decision_refusals.append("duplicate_exact_decision_cause")
                continue
            last_sequence = self._exact_last_source_sequence.get(source_key)
            if last_sequence is not None and cause.source_sequence <= last_sequence:
                self.exact_decision_refusals.append("reordered_or_stale_exact_decision_cause")
                continue
            seen_causes.add(cause_key)
            self._exact_cause_fingerprints[cause_key] = request.fingerprint
            self._exact_last_source_sequence[source_key] = cause.source_sequence
            if not self._exact_mode_is_supported(request):
                self.exact_decision_refusals.append("historical_exact_adapter_policy_unsupported")
                continue
            if (
                self._canonical_configuration_id is not None
                and not self._canonical_epoch_is_authorized(request)
            ):
                self.exact_decision_refusals.append(
                    "canonical_epoch_transition_evidence_missing_or_invalid"
                )
                continue
            if request.fingerprint in self._exact_decision_fingerprints_seen:
                self.exact_decision_refusals.append("duplicate_exact_decision_input")
                continue
            self._exact_decision_fingerprints_seen.add(request.fingerprint)
            if request.cause.kind is DecisionKind.INITIAL:
                decision = decide_initial_orders(request)
            elif request.cause.kind is DecisionKind.FILL:
                decision = decide_fill_reaction(request)
            else:
                self.exact_decision_refusals.append("unsupported_exact_decision_cause")
                continue
            self.exact_order_decision_trace.append(decision)
            if decision.refusal_reason:
                self.exact_decision_refusals.append(decision.refusal_reason)
                continue
            if decision.input_fingerprint != request.fingerprint:
                self.exact_decision_refusals.append("exact_decision_input_fingerprint_mismatch")
                continue
            if decision.schema_version != "order-decision/v1" or not decision.decision_id:
                self.exact_decision_refusals.append("exact_decision_identity_invalid")
                continue
            candidate_actions: list[EngineAction] = []
            intent_ids: set[str] = set()
            batch_invalid = False
            for intent in decision.intents:
                if (
                    intent.run_id != request.run_id
                    or intent.allocation_id != request.allocation_id
                    or intent.epoch_id != request.epoch.epoch_id
                    or intent.cause_id != request.cause.event_id
                    or intent.venue_rules_id != request.epoch.venue_rules.evidence_id
                    or intent.fee_policy_id != request.fee_policy_id
                ):
                    self.exact_decision_refusals.append("exact_order_intent_identity_mismatch")
                    batch_invalid = True
                    break
                if not intent.strategy_intent_id or intent.strategy_intent_id in intent_ids:
                    self.exact_decision_refusals.append("duplicate_exact_strategy_intent_id")
                    batch_invalid = True
                    break
                intent_ids.add(intent.strategy_intent_id)
                if (
                    request.cause.kind is DecisionKind.INITIAL
                    and intent.side not in request.initial_roles
                ):
                    self.exact_decision_refusals.append("exact_initial_role_not_selected_by_input")
                    batch_invalid = True
                    break
                try:
                    price = self._float_projection(intent.price)
                    qty = self._float_projection(intent.base_quantity)
                    paired_price = self._float_projection(intent.paired_price)
                except ValueError:
                    self.exact_decision_refusals.append("exact_order_term_float_projection_loss")
                    batch_invalid = True
                    break
                side = Side.BUY if intent.side == "BUY" else Side.SELL
                if self._backtest_config is None:
                    self.exact_decision_refusals.append("historical_execution_config_missing")
                    batch_invalid = True
                    break
                quantized = ExchangeQuantizer(self._backtest_config.exchange_rules).apply(
                    price, qty, side=side
                )
                if (
                    not quantized.ok
                    or Decimal(str(quantized.price)) != intent.price.decimal
                    or Decimal(str(quantized.qty)) != intent.base_quantity.decimal
                ):
                    self.exact_decision_refusals.append("venue_quantizer_would_change_exact_terms")
                    batch_invalid = True
                    break
                role = {
                    "initial_buy": "origin_buy",
                    "initial_sell": "seeded_sell",
                    "paired_sell": "paired_sell",
                    "replacement_buy": "origin_buy",
                }.get(intent.role)
                if role is None:
                    self.exact_decision_refusals.append("unsupported_exact_order_intent_role")
                    batch_invalid = True
                    break
                try:
                    grid_intent = GridOrderIntent(
                        grid_plan_epoch_id=intent.epoch_id,
                        rung_id=intent.rung_id,
                        paired_rung_id=intent.paired_rung_id,
                        paired_price=paired_price,
                        role=role,
                        origin_order_id=intent.origin_order_id,
                        fixed_quote_principal=intent.fixed_quote_principal.decimal,
                        strategy_intent_id=intent.strategy_intent_id,
                    )
                except (TypeError, ValueError):
                    self.exact_decision_refusals.append("exact_order_intent_legacy_binding_invalid")
                    batch_invalid = True
                    break
                candidate_actions.append(
                    EngineAction.place_limit(
                        side,
                        price,
                        qty,
                        client_tag=f"grid:exact:{intent.strategy_intent_id}",
                        grid_intent=grid_intent,
                    )
                )
            if not batch_invalid:
                actions.extend(candidate_actions)
                if self._canonical_configuration_id is not None:
                    self._exact_active_epoch_id = request.epoch.epoch_id
        return actions

    # -------------------------------------------------------------- internals

    def _level_price(self, i: int) -> float:
        plan = self.plan
        assert plan is not None
        return plan.levels[i]

    def _regime_snapshot_state(self, bar_index: int) -> str | None:
        if not self._regime_mode or self._regime_policy is None:
            return None
        snapshot = self._regime_policy.snapshot_for(bar_index)
        return snapshot.state if snapshot is not None else None

    def _candidate_plan(self, ctx: StrategyContext) -> tuple[float, float, list[float]] | None:
        self._last_plan_admission_failure = None
        self._last_candidate_activation_rung_index = None
        self._last_candidate_logical_levels = ()
        self._last_candidate_buy_prices = ()
        self._last_candidate_sell_prices = ()
        if self._regime_mode and self._regime_policy is not None:
            if self._grid_config is None:
                return None
            candidate = self._regime_policy.build_candidate_grid(self._grid_config, ctx)
            if candidate is None:
                return None
            lower, upper, levels = candidate
        else:
            bounds = self.range_policy.compute(ctx)
            if bounds is None:
                return None
            lower, upper = bounds
            levels = self.spacing_policy.levels(lower, upper, self.levels, ctx)
        if lower >= upper:
            return None
        if len(levels) < 2:
            return None
        if any(not isfinite(price) or price <= 0 for price in levels):
            self._last_plan_admission_failure = (
                "grid_plan_contains_invalid_rung_price",
                {"levels": tuple(levels)},
            )
            return None
        if any(right <= left for left, right in zip(levels, levels[1:])):
            self._last_plan_admission_failure = (
                "grid_plan_rungs_are_not_strictly_ordered",
                {"levels": tuple(levels)},
            )
            return None

        config = self._backtest_config
        quantizer = ExchangeQuantizer(config.exchange_rules) if config is not None else None
        reference_price = ctx.candle.close
        activation_indexes = [
            index for index, price in enumerate(levels) if abs(price - reference_price) <= _EPS
        ]
        if len(activation_indexes) > 1:
            self._last_plan_admission_failure = (
                "grid_plan_has_multiple_activation_rungs",
                {"activation_rung_indexes": tuple(activation_indexes)},
            )
            return None
        activation_rung_index = activation_indexes[0] if activation_indexes else None

        buy_prices = tuple(
            quantizer.quantize_price(price, side=Side.BUY)
            if quantizer is not None and quantizer.enabled
            else price
            for price in levels
        )
        sell_prices = tuple(
            quantizer.quantize_price(price, side=Side.SELL)
            if quantizer is not None and quantizer.enabled
            else price
            for price in levels
        )
        normalized_levels: list[float] = []
        for index, price in enumerate(levels):
            normalized = (
                buy_prices[index]
                if index == activation_rung_index or price < reference_price
                else sell_prices[index]
            )
            if not isfinite(normalized) or normalized <= 0:
                self._last_plan_admission_failure = (
                    "venue_quantization_produced_invalid_rung_price",
                    {"rung_index": index, "price": price, "normalized_price": normalized},
                )
                return None
            normalized_levels.append(normalized)

        if len(set(normalized_levels)) != len(normalized_levels):
            self._last_plan_admission_failure = (
                "venue_quantization_collapsed_rungs",
                {"levels": tuple(normalized_levels)},
            )
            return None
        if any(right < left for left, right in zip(normalized_levels, normalized_levels[1:])):
            self._last_plan_admission_failure = (
                "venue_quantization_broke_rung_ordering",
                {"levels": tuple(normalized_levels)},
            )
            return None
        if any(
            len(set(prices)) != len(prices)
            or any(right <= left for left, right in zip(prices, prices[1:]))
            for prices in (buy_prices, sell_prices)
        ):
            self._last_plan_admission_failure = (
                "venue_quantization_collapsed_directional_rungs",
                {"buy_prices": buy_prices, "sell_prices": sell_prices},
            )
            return None

        center = len(normalized_levels) // 2
        admitted_quantities: list[float] = []
        for index, price in enumerate(normalized_levels):
            quantity = self.sizing_policy.size(price, abs(index - center), ctx)
            if not isfinite(quantity) or quantity <= 0:
                self._last_plan_admission_failure = (
                    "grid_plan_contains_invalid_rung_quantity",
                    {"rung_index": index, "quantity": quantity},
                )
                return None
            if quantizer is not None and quantizer.enabled:
                side = None
                if index != activation_rung_index:
                    side = Side.BUY if levels[index] < reference_price else Side.SELL
                else:
                    side = Side.BUY
                result = quantizer.apply(price, quantity, side=side)
                if not result.ok:
                    self._last_plan_admission_failure = (
                        f"exchange_rules_rejected_candidate_order:{result.reason}",
                        {
                            "rung_index": index,
                            "price": price,
                            "quantity": quantity,
                            "reason": result.reason,
                        },
                    )
                    return None
                if result.price != price:
                    self._last_plan_admission_failure = (
                        "venue_rung_price_changed_during_admission",
                        {
                            "rung_index": index,
                            "price": price,
                            "accepted_price": result.price,
                        },
                    )
                    return None
                quantity = result.qty
            admitted_quantities.append(quantity)

        maker_fee = Decimal(str(config.fees.maker)) if config is not None else Decimal("0")
        for index, (buy_price, sell_price) in enumerate(zip(buy_prices, sell_prices[1:])):
            for quantity in (admitted_quantities[index], admitted_quantities[index + 1]):
                if quantizer is not None and quantizer.enabled:
                    buy_order = quantizer.apply(buy_price, quantity, side=Side.BUY)
                    sell_order = quantizer.apply(sell_price, quantity, side=Side.SELL)
                    if not buy_order.ok or not sell_order.ok:
                        reason = buy_order.reason if not buy_order.ok else sell_order.reason
                        self._last_plan_admission_failure = (
                            f"exchange_rules_rejected_paired_cycle:{reason}",
                            {"lower_rung_index": index, "quantity": quantity},
                        )
                        return None
                quantity_value = Decimal(str(quantity))
                cycle_result = Decimal(str(sell_price)) * quantity_value * (
                    Decimal("1") - maker_fee
                ) - Decimal(str(buy_price)) * quantity_value * (Decimal("1") + maker_fee)
                if cycle_result <= 0:
                    self._last_plan_admission_failure = (
                        "adjacent_cycle_not_positive_after_maker_fees",
                        {
                            "lower_rung_index": index,
                            "buy_price": buy_price,
                            "sell_price": sell_price,
                            "quantity": quantity,
                        },
                    )
                    return None

        self._last_candidate_activation_rung_index = activation_rung_index
        self._last_candidate_logical_levels = tuple(levels)
        self._last_candidate_buy_prices = buy_prices
        self._last_candidate_sell_prices = sell_prices
        return normalized_levels[0], normalized_levels[-1], normalized_levels

    def _nearest_index_below(self, price: float) -> int:
        plan = self.plan
        assert plan is not None
        idx = 0
        for i, lv in enumerate(plan.levels):
            if lv <= price + _EPS:
                idx = i
            else:
                break
        return idx

    def _maybe_build_and_seed(
        self,
        ctx: StrategyContext,
        *,
        reason: str = "initial",
        cancelled_tags: Optional[list[str]] = None,
    ) -> list[EngineAction]:
        candidate = self._candidate_plan(ctx)
        if candidate is None:
            return []  # warmup; try again next bar
        lower, upper, levels = candidate
        previous = self.plan
        preview_plan = GridPlan(
            lower=lower,
            upper=upper,
            levels=levels,
            activation_rung_index=self._last_candidate_activation_rung_index,
            logical_levels=self._last_candidate_logical_levels,
            buy_prices=self._last_candidate_buy_prices,
            sell_prices=self._last_candidate_sell_prices,
            schema_version="grid-plan/v2",
        )
        grid_plan_epoch_id = content_identity(
            "grid-plan-epoch/v2",
            {
                "epoch_index": len(self.epochs),
                "bar_index": ctx.bar_index,
                "reason": reason,
                "lower": lower,
                "upper": upper,
                "levels": tuple(levels),
                "logical_levels": preview_plan.logical_levels,
                "buy_prices": preview_plan.buy_prices,
                "sell_prices": preview_plan.sell_prices,
                "schema_version": preview_plan.schema_version,
            },
        )
        preview_actions = self._draft_seed_actions(
            preview_plan, ctx, grid_plan_epoch_id=grid_plan_epoch_id
        )
        if (self._regime_mode or previous is not None) and not preview_actions:
            return []
        cfg = self._backtest_config
        replacing_spot_orders = (
            previous is not None and cfg is not None and cfg.market_type is MarketType.SPOT
        )
        if cfg is not None and (cfg.exchange_rules.enabled or replacing_spot_orders):
            ok, validation_reason, details = self._validate_candidate(
                preview_actions, ctx, replacing_orders=replacing_spot_orders
            )
            if not ok:
                self._last_plan_admission_failure = (validation_reason, details)
                counts = self.plan_rejection_counts
                counts[validation_reason] = counts.get(validation_reason, 0) + 1
                return []
        self.plan = preview_plan
        self._stop_price = None
        self._take_price = None
        self._current_epoch_started_bar = ctx.bar_index
        self._current_grid_plan_epoch_id = grid_plan_epoch_id
        self.epochs.append(
            {
                "grid_plan_epoch_id": grid_plan_epoch_id,
                "epoch_index": len(self.epochs),
                "bar_index": ctx.bar_index,
                "timestamp": ctx.candle.timestamp,
                "reason": reason,
                "lower": lower,
                "upper": upper,
                "levels": len(self.plan.levels),
                "previous_lower": previous.lower if previous is not None else None,
                "previous_upper": previous.upper if previous is not None else None,
                "cancelled_order_tags": list(cancelled_tags or []),
                "validation_details": {
                    "planned_prices": list(self.plan.levels),
                    "requested_seed_intents": [
                        {
                            "rung_id": action.grid_intent.rung_id,
                            "paired_rung_id": action.grid_intent.paired_rung_id,
                            "side": action.side.value,
                            "price": action.price,
                            "quantity": action.qty,
                            "client_tag": action.client_tag,
                            "role": action.grid_intent.role,
                        }
                        for action in preview_actions
                        if action.grid_intent is not None
                    ],
                },
                "active": True,
            }
        )
        self._seeded = True
        return preview_actions

    def _draft_seed_actions(
        self,
        plan: GridPlan,
        ctx: StrategyContext,
        *,
        grid_plan_epoch_id: str,
    ) -> list[EngineAction]:
        price = ctx.candle.close
        center = len(plan.levels) // 2
        actions: list[EngineAction] = []
        for i, lv in enumerate(plan.levels):
            if i == plan.activation_rung_index or abs(lv - price) <= _EPS:
                continue
            below = lv < price
            if below:
                if self.direction == "short":
                    continue
                side = Side.BUY
            else:
                if self.direction == "long":
                    continue
                side = Side.SELL
            if not self.filter_policy.allow(side, ctx):
                continue
            order_price = (
                plan.buy_prices[i]
                if side is Side.BUY and plan.buy_prices
                else plan.sell_prices[i]
                if side is Side.SELL and plan.sell_prices
                else lv
            )
            qty = self.sizing_policy.size(order_price, abs(i - center), ctx)
            if qty <= 0:
                continue
            paired_index = i + 1 if side is Side.BUY else i - 1
            if paired_index < 0 or paired_index >= len(plan.levels):
                continue
            paired_price = (
                plan.sell_prices[paired_index]
                if side is Side.BUY and plan.sell_prices
                else plan.buy_prices[paired_index]
                if side is Side.SELL and plan.buy_prices
                else plan.levels[paired_index]
            )
            role = "origin_buy" if side is Side.BUY else "seeded_sell"
            actions.append(
                EngineAction.place_limit(
                    side,
                    order_price,
                    qty,
                    client_tag=f"grid:{i}",
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id=grid_plan_epoch_id,
                        rung_id=f"rung:{i}",
                        paired_rung_id=f"rung:{paired_index}",
                        paired_price=paired_price,
                        role=role,
                    ),
                )
            )
        return actions

    def _seed(self, ctx: StrategyContext) -> list[EngineAction]:
        """Place the initial ladder of resting orders straddling current price."""
        plan = self.plan
        assert plan is not None
        if self._current_grid_plan_epoch_id is None:
            raise RuntimeError("grid plan epoch identity is unavailable")
        actions = self._draft_seed_actions(
            plan, ctx, grid_plan_epoch_id=self._current_grid_plan_epoch_id
        )
        self._seeded = True
        return actions

    def _validate_candidate(
        self,
        actions: list[EngineAction],
        ctx: StrategyContext,
        *,
        replacing_orders: bool = False,
    ) -> tuple[bool, str, dict]:
        cfg = self._backtest_config
        if cfg is None:
            return True, "no runtime config available", {"orders": len(actions)}
        quantizer = ExchangeQuantizer(cfg.exchange_rules)
        buy_cost = 0.0
        sell_qty = 0.0
        order_details: list[dict] = []
        # A Spot replacement cancels this run's whole order book. The
        # ledger's owned balances already include reserved assets.
        available_cash = ctx.account.cash if replacing_orders else ctx.account.available_cash
        available_base = max(ctx.account.base_inventory, 0.0)
        for action in actions:
            if action.price is None:
                return False, "candidate order missing price", {"orders": order_details}
            qty = float(action.qty or 0.0)
            price = float(action.price)
            if qty <= 0 or price <= 0:
                return (
                    False,
                    "candidate order has non-positive price or quantity",
                    {"orders": order_details},
                )
            if quantizer.enabled:
                result = quantizer.apply(price, qty, side=action.side)
                if not result.ok:
                    return (
                        False,
                        f"exchange rules rejected candidate order: {result.reason}",
                        {
                            "orders": order_details,
                            "rejected_order": {
                                "side": action.side.value if action.side is not None else None,
                                "price": price,
                                "qty": qty,
                                "reason": result.reason,
                            },
                        },
                    )
                qty = result.qty
                price = result.price
            notional = qty * price
            fee = notional * cfg.fees.maker
            order_details.append(
                {
                    "side": action.side.value if action.side is not None else None,
                    "price": price,
                    "qty": qty,
                    "notional": notional,
                    "fee": fee,
                }
            )
            if action.side is Side.BUY:
                buy_cost += notional + fee
            else:
                sell_qty += qty

        if buy_cost > available_cash + 1e-9:
            return (
                False,
                "candidate plan exceeds available quote holdings",
                {
                    "available_cash": available_cash,
                    "required_cash": buy_cost,
                    "orders": order_details,
                },
            )
        if sell_qty > available_base + 1e-9:
            return (
                False,
                "candidate plan exceeds available base holdings",
                {
                    "available_base": available_base,
                    "required_base": sell_qty,
                    "orders": order_details,
                },
            )
        return (
            True,
            "candidate plan validated",
            {
                "available_cash": available_cash,
                "available_base": available_base,
                "orders": order_details,
            },
        )

    def _active_buy_cancels(self, ctx: StrategyContext) -> list[EngineAction]:
        return [
            EngineAction.cancel(order.id)
            for order in ctx.open_orders
            if order.side is Side.BUY and order.is_active
        ]

    def _regime_on_start(self, ctx: StrategyContext) -> list[EngineAction]:
        if self.plan is not None:
            return []
        return self._maybe_build_and_seed(ctx)

    def _record_pending_transition_late_fills(self, ctx: StrategyContext) -> None:
        if not self._transition_pending:
            return
        for fill in ctx.fills_this_bar:
            if not (fill.client_tag and fill.client_tag.startswith("grid:")):
                continue
            if fill.order_id in self._pending_transition_late_fill_order_ids_seen:
                continue
            self._pending_transition_late_fill_order_ids_seen.add(fill.order_id)
            self._pending_transition_late_fills.append(fill)

    def _pending_transition_late_fill_evidence(self) -> dict[str, object]:
        late_fill_order_ids: list[str] = []
        late_fill_client_tags: list[str] = []
        seen_order_ids: set[str] = set()
        seen_client_tags: set[str] = set()
        for fill in self._pending_transition_late_fills:
            if fill.order_id not in seen_order_ids:
                seen_order_ids.add(fill.order_id)
                late_fill_order_ids.append(fill.order_id)
            if fill.client_tag and fill.client_tag not in seen_client_tags:
                seen_client_tags.add(fill.client_tag)
                late_fill_client_tags.append(fill.client_tag)
        return {
            "late_fill_order_ids_during_cancellation": late_fill_order_ids,
            "late_fill_client_tags_during_cancellation": late_fill_client_tags,
            "had_late_fill_during_cancellation": bool(late_fill_order_ids),
        }

    def _clear_pending_transition(self) -> None:
        self._transition_pending = False
        self._transition_record = None
        self._pending_transition_late_fills.clear()
        self._pending_transition_late_fill_order_ids_seen.clear()

    def _regime_on_bar(self, ctx: StrategyContext) -> list[EngineAction]:
        assert self._regime_policy is not None
        actions: list[EngineAction] = []
        # Advance the bounded transition state before any pending-transition
        # branch can return.  Cancellation/reconciliation may span bars, but
        # those bars still belong to the causal regime history.
        self._regime_policy.observe_bar(ctx.bar_index)
        snapshot = self._regime_policy.snapshot_for(ctx.bar_index)
        state = snapshot.state if snapshot is not None else None

        if self._transition_pending and self._transition_record is not None:
            self._record_pending_transition_late_fills(ctx)
            if ctx.open_orders:
                # Safe here: BacktestEngine owns one strategy and one symbol per
                # run, and ctx.open_orders is the engine's own order book for
                # this strategy instance. cancel_all() cannot reach outside
                # this strategy's ownership boundary.
                return [EngineAction.cancel_all()]
            candidate = self._candidate_plan(ctx)
            if candidate is None:
                if self._last_plan_admission_failure is not None:
                    reason, details = self._last_plan_admission_failure
                    self._transition_record.update(
                        {
                            "status": "failed",
                            "validation_passed": False,
                            "validation_reason": reason,
                            "validation_details": details,
                            "failure_reason": reason,
                            **self._pending_transition_late_fill_evidence(),
                        }
                    )
                    self._clear_pending_transition()
                return []
            lower, upper, levels = candidate
            preview_plan = GridPlan(
                lower=lower,
                upper=upper,
                levels=levels,
                activation_rung_index=self._last_candidate_activation_rung_index,
                logical_levels=self._last_candidate_logical_levels,
                buy_prices=self._last_candidate_buy_prices,
                sell_prices=self._last_candidate_sell_prices,
                schema_version="grid-plan/v2",
            )
            preview_epoch_id = content_identity(
                "grid-plan-epoch/v2",
                {
                    "epoch_index": len(self.epochs),
                    "bar_index": ctx.bar_index,
                    "reason": "regime_transition",
                    "lower": lower,
                    "upper": upper,
                    "levels": tuple(levels),
                    "logical_levels": preview_plan.logical_levels,
                    "buy_prices": preview_plan.buy_prices,
                    "sell_prices": preview_plan.sell_prices,
                    "schema_version": preview_plan.schema_version,
                },
            )
            preview_actions = self._draft_seed_actions(
                preview_plan, ctx, grid_plan_epoch_id=preview_epoch_id
            )
            ok, reason, details = self._validate_candidate(preview_actions, ctx)
            if not ok:
                self._transition_record.update(
                    {
                        "status": "failed",
                        "validation_passed": False,
                        "validation_reason": reason,
                        "validation_details": details,
                        "failure_reason": reason,
                        **self._pending_transition_late_fill_evidence(),
                    }
                )
                self._clear_pending_transition()
                return []
            actions = self._maybe_build_and_seed(
                ctx,
                reason="regime_transition",
                cancelled_tags=list(self._transition_record.get("cancelled_order_tags", [])),
            )
            if actions and self.plan is not None and self.epochs:
                previous_epoch_index = self._transition_record["previous_epoch_index"]
                if previous_epoch_index is not None and 0 <= previous_epoch_index < len(
                    self.epochs
                ):
                    self.epochs[previous_epoch_index]["active"] = False
                epoch_record = self.epochs[-1]
                epoch_record.update(
                    {
                        "status": "activated",
                        "transition_from_epoch_index": self._transition_record[
                            "previous_epoch_index"
                        ],
                        "transition_record_index": self._transition_record["epoch_index"],
                        "regime_state": state,
                    }
                )
                self._transition_record.update(
                    {
                        "status": "activated",
                        "activation_bar_index": ctx.bar_index,
                        "activation_timestamp": ctx.candle.timestamp,
                        "validation_passed": ok,
                        "validation_reason": reason,
                        "validation_details": details,
                        **self._pending_transition_late_fill_evidence(),
                        "reconciled_base_inventory_at_activation": ctx.account.base_inventory,
                        "reconciled_quote_holdings_at_activation": ctx.account.cash,
                        "activated_epoch_index": epoch_record["epoch_index"],
                        "replacement_order_tags": [a.client_tag for a in actions if a.client_tag],
                    }
                )
                self._last_transition_activated_bar = ctx.bar_index
            self._clear_pending_transition()
            return actions

        if self.plan is None:
            # Re-evaluate affordability and permissions even when geometry
            # repeats. Build and normalize the candidate only once per bar.
            return self._maybe_build_and_seed(ctx)

        epoch_age_bars = max(0, ctx.bar_index - self._current_epoch_started_bar)
        candidate = self._candidate_plan(ctx)
        if candidate is not None:
            lower, upper, levels = candidate
            decision = self._regime_policy.decide_transition(
                self.plan,
                ctx,
                epoch_age_bars=epoch_age_bars,
                bars_since_last_transition=(
                    epoch_age_bars
                    if self._last_transition_activated_bar is None
                    else max(0, ctx.bar_index - self._last_transition_activated_bar)
                ),
                proposed_lower=lower,
                proposed_upper=upper,
                proposed_center=(lower + upper) / 2.0,
                current_atr=snapshot.atr if snapshot is not None else None,
            )
        else:
            decision = None

        if decision is not None and decision.outcome is not RegimeDecisionOutcome.HOLD:
            if decision.outcome is RegimeDecisionOutcome.BLOCK_EXPOSURE:
                blocked_record = {
                    "epoch_index": len(self.epochs),
                    "previous_epoch_index": len(self.epochs) - 1 if self.epochs else None,
                    "bar_index": ctx.bar_index,
                    "timestamp": ctx.candle.timestamp,
                    "reason": "regime_transition",
                    "status": "blocked",
                    "decision_outcome": decision.outcome.value,
                    "confirmed_state": decision.confirmed_state,
                    "candidate_state": decision.candidate_state,
                    "candidate_persistence_count": decision.candidate_persistence_count,
                    "previous_confirmed_state": decision.previous_confirmed_state,
                    "raw_state": decision.raw_state,
                    "raw_state_streak": decision.raw_state_streak,
                    "persistence_bars_required": decision.persistence_bars_required,
                    "requested_action": decision.requested_action.value,
                    "gates": [
                        {
                            "name": gate.name,
                            "passed": gate.passed,
                            "observed": gate.observed,
                            "threshold": gate.threshold,
                            "reason": gate.reason,
                        }
                        for gate in decision.gates
                    ],
                    "current_lower": self.plan.lower,
                    "current_upper": self.plan.upper,
                    "current_center": self.plan.center,
                    "proposed_lower": lower,
                    "proposed_upper": upper,
                    "proposed_center": (lower + upper) / 2.0,
                    "reconciled_base_inventory": ctx.account.base_inventory,
                    "reconciled_quote_holdings": ctx.account.cash,
                    "late_fill_order_ids": [
                        fill.order_id
                        for fill in ctx.fills_this_bar
                        if fill.client_tag and fill.client_tag.startswith("grid:")
                    ],
                    "late_fill_client_tags": [
                        fill.client_tag
                        for fill in ctx.fills_this_bar
                        if fill.client_tag and fill.client_tag.startswith("grid:")
                    ],
                    "cancelled_order_tags": sorted(
                        order.client_tag
                        for order in ctx.open_orders
                        if order.client_tag and order.client_tag.startswith("grid:")
                    ),
                    "candidate_signature": (
                        decision.confirmed_state,
                        lower,
                        upper,
                        tuple(levels),
                    ),
                }
                self.epochs.append(blocked_record)
                actions.extend(self._active_buy_cancels(ctx))
                actions.extend(self._manage_exits(ctx))
                return actions

            cancelled_tags = sorted(
                order.client_tag
                for order in ctx.open_orders
                if order.client_tag and order.client_tag.startswith("grid:")
            )
            self._transition_record = {
                "epoch_index": len(self.epochs),
                "previous_epoch_index": len(self.epochs) - 1 if self.epochs else None,
                "bar_index": ctx.bar_index,
                "timestamp": ctx.candle.timestamp,
                "reason": "regime_transition",
                "status": "pending_cancel",
                "decision_outcome": decision.outcome.value,
                "confirmed_state": decision.confirmed_state,
                "candidate_state": decision.candidate_state,
                "candidate_persistence_count": decision.candidate_persistence_count,
                "previous_confirmed_state": decision.previous_confirmed_state,
                "raw_state": decision.raw_state,
                "raw_state_streak": decision.raw_state_streak,
                "persistence_bars_required": decision.persistence_bars_required,
                "requested_action": decision.requested_action.value,
                "gates": [
                    {
                        "name": gate.name,
                        "passed": gate.passed,
                        "observed": gate.observed,
                        "threshold": gate.threshold,
                        "reason": gate.reason,
                    }
                    for gate in decision.gates
                ],
                "current_lower": self.plan.lower,
                "current_upper": self.plan.upper,
                "current_center": self.plan.center,
                "proposed_lower": lower,
                "proposed_upper": upper,
                "proposed_center": (lower + upper) / 2.0,
                "reconciled_base_inventory": ctx.account.base_inventory,
                "reconciled_quote_holdings": ctx.account.cash,
                "late_fill_order_ids": [
                    fill.order_id
                    for fill in ctx.fills_this_bar
                    if fill.client_tag and fill.client_tag.startswith("grid:")
                ],
                "late_fill_client_tags": [
                    fill.client_tag
                    for fill in ctx.fills_this_bar
                    if fill.client_tag and fill.client_tag.startswith("grid:")
                ],
                "cancelled_order_tags": cancelled_tags,
                "candidate_signature": (
                    decision.confirmed_state,
                    lower,
                    upper,
                    tuple(levels),
                ),
            }
            self.epochs.append(self._transition_record)
            self._transition_pending = True
            self._pending_transition_late_fills.clear()
            self._pending_transition_late_fill_order_ids_seen.clear()
            # Safe here for the same reason as the polling branch above: the
            # backtest engine exposes only this strategy's own order book for
            # one symbol/run, so cancel_all() cannot affect unrelated orders.
            actions.append(EngineAction.cancel_all())
            self.plan = None
            self._seeded = False
            return actions

        actions += self._react_to_fills(ctx)
        actions += self._manage_exits(ctx)
        return actions

    def _react_to_fills(self, ctx: StrategyContext) -> list[EngineAction]:
        plan = self.plan
        assert plan is not None
        actions: list[EngineAction] = []
        reaction_order: list[tuple[str, int | list[EngineAction]]] = []
        active_tags = {o.client_tag for o in ctx.open_orders if o.client_tag}
        top = len(plan.levels) - 1
        buy_rungs_touched: dict[int, Fill] = {}

        for fill in ctx.fills_this_bar:
            tag = fill.client_tag
            if not tag or not tag.startswith("grid:"):
                continue
            if fill.side is Side.SELL and tag in {"grid:take", "grid:stop"}:
                # Global exits consume the same Spot base as paired obligations.
                # Attribute their sold quantity deterministically across the
                # outstanding rung obligations so later fills cannot recreate
                # a paired sale against inventory already exited.
                remaining_exit_qty = fill.qty
                for origin_rung in sorted(tuple(self._unpaired_base_by_rung)):
                    outstanding = self._unpaired_base_by_rung[origin_rung]
                    consumed = min(outstanding, remaining_exit_qty)
                    outstanding -= consumed
                    remaining_exit_qty -= consumed
                    if outstanding <= _EPS:
                        self._unpaired_base_by_rung.pop(origin_rung, None)
                    else:
                        self._unpaired_base_by_rung[origin_rung] = outstanding
                    if remaining_exit_qty <= _EPS:
                        break
                continue
            try:
                i = int(tag.split(":", 1)[1])
            except ValueError:
                continue

            if fill.side is Side.BUY:
                # Bought at rung i -> place a take-profit SELL one rung up.
                j = i + 1
                if j <= top:
                    qty = (
                        fill.qty - fill.fee
                        if self._backtest_config is not None
                        and fill.fee_asset == self._backtest_config.base_asset
                        else fill.qty
                    )
                    if qty > 0:
                        self._unpaired_base_by_rung[i] = (
                            self._unpaired_base_by_rung.get(i, 0.0) + qty
                        )
                        if i not in buy_rungs_touched:
                            reaction_order.append(("paired_sell", i))
                        buy_rungs_touched[i] = fill
                continue
            else:
                # Sold at rung i -> place a re-buy BUY one rung down.
                sell_reactions: list[EngineAction] = []
                if fill.grid_provenance is not None:
                    paired_tag = fill.grid_provenance.paired_rung_id
                    try:
                        origin_rung = int(paired_tag.split(":", 1)[1])
                    except (AttributeError, IndexError, ValueError):
                        origin_rung = i - 1
                else:
                    origin_rung = i - 1
                if origin_rung >= 0:
                    pending = self._unpaired_base_by_rung.get(origin_rung, 0.0)
                    remaining = max(0.0, pending - fill.qty)
                    if remaining <= _EPS:
                        self._unpaired_base_by_rung.pop(origin_rung, None)
                    else:
                        self._unpaired_base_by_rung[origin_rung] = remaining
                j = i - 1
                if j >= 0 and f"grid:{j}" not in active_tags:
                    policy_allows_buy = self.filter_policy.allow(Side.BUY, ctx)
                    allow_buy = self.direction != "short" and policy_allows_buy
                    if allow_buy:
                        price = plan.buy_prices[j] if plan.buy_prices else self._level_price(j)
                        qty = self.sizing_policy.size(price, abs(j - len(plan.levels) // 2), ctx)
                        epoch_id = (
                            fill.grid_provenance.grid_plan_epoch_id
                            if fill.grid_provenance is not None
                            else self._current_grid_plan_epoch_id
                        )
                        if epoch_id is None:
                            continue
                        sell_reactions.append(
                            EngineAction.place_limit(
                                Side.BUY,
                                price,
                                qty,
                                client_tag=f"grid:{j}",
                                grid_intent=GridOrderIntent(
                                    grid_plan_epoch_id=epoch_id,
                                    rung_id=f"rung:{j}",
                                    paired_rung_id=f"rung:{i}",
                                    paired_price=fill.price,
                                    role="origin_buy",
                                ),
                            )
                        )
                        active_tags.add(f"grid:{j}")
                    elif self.direction != "short" and not policy_allows_buy:
                        decision_method = getattr(
                            self.filter_policy, "replacement_buy_denial", None
                        )
                        decision = decision_method(ctx) if decision_method is not None else None
                        provenance = fill.grid_provenance
                        if (
                            decision is not None
                            and provenance is not None
                            and provenance.paired_obligation_id
                        ):
                            sell_reactions.append(
                                EngineAction.suppress_replacement(
                                    ReplacementSuppressionIntent(
                                        causal_order_id=fill.order_id,
                                        grid_plan_epoch_id=provenance.grid_plan_epoch_id,
                                        policy_decision_id=str(decision["policy_decision_id"]),
                                        policy_id=str(decision["policy_id"]),
                                        reason=str(decision["reason"]),
                                        observed_state=str(decision["observed_state"]),
                                        classifier_version=str(decision["classifier_version"]),
                                        policy_config_id=str(decision["policy_config_id"]),
                                        snapshot_identity=str(decision["snapshot_identity"]),
                                        bar_index=int(decision["bar_index"]),
                                    )
                                )
                            )
                if sell_reactions:
                    reaction_order.append(("actions", sell_reactions))

        active_pair_quantity_by_origin: dict[int, float] = {}
        for order in ctx.open_orders:
            if order.side is not Side.SELL or not order.client_tag:
                continue
            try:
                paired_rung = int(order.client_tag.split(":", 1)[1])
            except (IndexError, ValueError):
                continue
            origin_rung = paired_rung - 1
            if origin_rung >= 0:
                active_pair_quantity_by_origin[origin_rung] = (
                    active_pair_quantity_by_origin.get(origin_rung, 0.0) + order.remaining_qty
                )

        for origin_rung, total in self._unpaired_base_by_rung.items():
            pending = max(0.0, total - active_pair_quantity_by_origin.get(origin_rung, 0.0))
            if pending <= _EPS:
                self._pending_paired_sell_qty_by_rung.pop(origin_rung, None)
            else:
                self._pending_paired_sell_qty_by_rung[origin_rung] = pending
        for origin_rung in tuple(self._pending_paired_sell_qty_by_rung):
            if origin_rung not in self._unpaired_base_by_rung:
                self._pending_paired_sell_qty_by_rung.pop(origin_rung, None)

        for reaction_kind, payload in reaction_order:
            if reaction_kind == "actions":
                assert isinstance(payload, list)
                actions.extend(payload)
                continue
            assert isinstance(payload, int)
            origin_rung = payload
            fill = buy_rungs_touched[origin_rung]
            paired_rung = origin_rung + 1
            if not self.filter_policy.allow(Side.SELL, ctx):
                continue
            price = (
                plan.sell_prices[paired_rung]
                if plan.sell_prices
                else self._level_price(paired_rung)
            )
            quantity = self._unpaired_base_by_rung.get(origin_rung, 0.0)
            if quantity <= _EPS:
                continue
            provenance = fill.grid_provenance
            epoch_id = (
                provenance.grid_plan_epoch_id
                if provenance is not None
                else self._current_grid_plan_epoch_id
            )
            if epoch_id is None:
                continue

            paired_tag = f"grid:{paired_rung}"
            existing = next(
                (
                    order
                    for order in ctx.open_orders
                    if order.client_tag == paired_tag and order.side is Side.SELL
                ),
                None,
            )
            if existing is not None:
                if abs(existing.remaining_qty - quantity) <= _EPS:
                    continue
                actions.append(EngineAction.cancel(existing.id))
            elif paired_tag in active_tags:
                # Another active order occupies this rung; retain the pending
                # quantity until that occupancy is gone.
                continue

            actions.append(
                EngineAction.place_limit(
                    Side.SELL,
                    price,
                    quantity,
                    client_tag=paired_tag,
                    grid_intent=GridOrderIntent(
                        grid_plan_epoch_id=epoch_id,
                        rung_id=f"rung:{paired_rung}",
                        paired_rung_id=f"rung:{origin_rung}",
                        paired_price=fill.price,
                        role="paired_sell",
                        origin_order_id=fill.order_id,
                    ),
                )
            )
        return actions

    def _manage_exits(self, ctx: StrategyContext) -> list[EngineAction]:
        plan = self.plan
        assert plan is not None
        stop, take = self.exit_policy.stop_take_prices(plan, ctx)
        actions: list[EngineAction] = []
        net = ctx.account.base_inventory
        spot_mode = (
            self._backtest_config is not None and self._backtest_config.market_type.value == "SPOT"
        )
        if spot_mode and net <= _EPS:
            for order in ctx.open_orders:
                if order.client_tag in {"grid:stop", "grid:take"}:
                    actions.append(EngineAction.cancel(order.id))
            self._stop_price = None
            self._take_price = None
            self._untradeable_exit_base_qty = 0.0
            return actions
        if stop is None and take is None:
            return []
        if abs(net) <= _EPS:
            return []
        side = Side.SELL if net > 0 else Side.BUY
        qty = abs(net)
        desired_qty = qty
        if (
            spot_mode
            and self._backtest_config is not None
            and self._backtest_config.exchange_rules.enabled
            and self._backtest_config.exchange_rules.step_size > 0
        ):
            desired_qty = ExchangeQuantizer(self._backtest_config.exchange_rules).quantize_qty(qty)
        self._untradeable_exit_base_qty = max(0.0, qty - desired_qty)

        if desired_qty <= _EPS:
            for order in ctx.open_orders:
                if order.client_tag in {"grid:stop", "grid:take"}:
                    actions.append(EngineAction.cancel(order.id))
            self._stop_price = None
            self._take_price = None
            return actions

        def update_exit(
            *,
            tag: str,
            price: float,
            stop_order: bool,
        ) -> None:
            stored_price = self._stop_price if stop_order else self._take_price
            existing = next((order for order in ctx.open_orders if order.client_tag == tag), None)
            existing_price = (
                (existing.stop_price if stop_order else existing.price)
                if existing is not None
                else None
            )
            if (
                existing is not None
                and existing_price is not None
                and abs(existing_price - price) <= _EPS
                and abs(existing.remaining_qty - desired_qty) <= _EPS
            ):
                return
            if existing is not None:
                actions.append(EngineAction.cancel(existing.id))
            elif stored_price is not None and abs(stored_price - price) <= _EPS:
                return
            if stop_order:
                actions.append(
                    EngineAction.place_stop(
                        side, price, desired_qty, reduce_only=True, client_tag=tag
                    )
                )
                self._stop_price = price
            else:
                actions.append(
                    EngineAction.place_limit(
                        side, price, desired_qty, reduce_only=True, client_tag=tag
                    )
                )
                self._take_price = price

        if stop is not None:
            update_exit(tag="grid:stop", price=stop, stop_order=True)
        if take is not None:
            update_exit(tag="grid:take", price=take, stop_order=False)
        return actions
