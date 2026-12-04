"""Adapter from the float backtest engine to canonical Ticket-08 accounting.

The engine simulates with binary floats. At this boundary, each already
executed runtime value is converted through its shortest round-trippable
decimal spelling. That makes the projection deterministic for the simulation;
it does not claim the source market data was source-exact decimal input.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from gridlab.accounting import (
    AllocationProjection,
    ManagedOrderState,
    ReplacementSuppressionEvidence,
    allocation_funding_batch,
    apply_posting_batch,
    bind_paired_order_batch,
    bind_replacement_order_batch,
    suppress_replacement_order_batch,
    cumulative_grid_fill_batch,
    managed_order_state_batch,
    spot_fill_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.core.actions import GridOrderIntent
from gridlab.core.enums import OrderStatus
from gridlab.core.models import Fill, GridOrderProvenance, Order


@dataclass(frozen=True, slots=True)
class GridProjectionAccountingContext:
    run_id: str
    allocation_id: str
    base_asset: str
    quote_asset: str
    venue_quantity_step: str | None
    venue_minimum_quantity: str | None
    fee_policy_id: str | None = None

    def __post_init__(self) -> None:
        if not all(
            (
                self.run_id,
                self.allocation_id,
                self.base_asset,
                self.quote_asset,
            )
        ):
            raise ValueError("grid projection accounting context is incomplete")
        if self.base_asset == self.quote_asset:
            raise ValueError("grid projection accounting assets must differ")
        if (
            self.venue_quantity_step is not None
            and _exact_source(self.venue_quantity_step).decimal <= 0
        ):
            raise ValueError("venue quantity step must be positive")
        if (
            self.venue_minimum_quantity is not None
            and _exact_source(self.venue_minimum_quantity).decimal < 0
        ):
            raise ValueError("venue minimum quantity must be non-negative")


class GridProjectionAccounting:
    """Own one canonical AllocationProjection for a backtest execution."""

    def __init__(self, context: GridProjectionAccountingContext) -> None:
        self.context = context
        self.projection = AllocationProjection.initial(context.run_id, context.allocation_id)
        self.available = True
        self.unavailable_reason: str | None = None
        self._started = False
        self._fill_sequence = 0
        self._bootstrap_lot_id: str | None = None
        self._accepted_managed_order_ids: set[str] = set()
        self._bar_fill_ids: dict[int, list[str]] = {}
        self._action_batch_bar_index: int | None = None
        self._action_batch_fill_ids: tuple[str, ...] = ()

    @property
    def decision_snapshot(self) -> AllocationProjection | None:
        """Return the immutable accounting state only while it is trustworthy.

        AllocationProjection is frozen and all collection members are tuples.
        The accounting adapter advances by replacing ``self.projection``, so a
        caller may safely retain this exact prior-state snapshot for one pure
        strategy decision. Unstarted or unavailable accounting is never
        presented as an empty allocation.
        """

        if not self._started or not self.available:
            return None
        return self.projection

    def start(self, *, initial_quote_allocation: float, event_time: DomainTime) -> None:
        if self._started:
            raise RuntimeError("grid projection accounting was already started")
        self._started = True
        self._apply(
            allocation_funding_batch(
                run_id=self.context.run_id,
                allocation_id=self.context.allocation_id,
                grid_plan_epoch_id="grid-plan-epoch:funding",
                source_event_id="engine:allocation-funding",
                event_time=event_time,
                processing_position=self._next_position,
                assets={self.context.quote_asset: _exact_float(initial_quote_allocation)},
            )
        )

    def accepted_order(
        self,
        order: Order,
        intent: GridOrderIntent,
        *,
        event_time: DomainTime,
    ) -> GridOrderProvenance:
        lot_id = f"lot:{order.id}"
        obligation_id: str | None = None
        fixed_quote_principal = (
            float(intent.fixed_quote_principal)
            if intent.fixed_quote_principal is not None
            else order.qty * float(order.price or 0.0)
        )
        fixed_quote_principal_exact = (
            intent.fixed_quote_principal
            if intent.fixed_quote_principal is not None
            else _exact_float(fixed_quote_principal).decimal
        )
        quantity_step, minimum_quantity, precision_provenance = self._quantity_contract(order.qty)

        if intent.role == "paired_sell":
            obligation = next(
                (
                    item
                    for item in self.projection.pair_obligations
                    if item.origin_order_id == intent.origin_order_id
                ),
                None,
            )
            if obligation is None:
                self._mark_unavailable("paired_sell_origin_obligation_is_unavailable")
            else:
                virtual_order = self.projection.managed_order(obligation.paired_order_id)
                accepted_price = _exact_float(float(order.price or 0.0)).decimal
                if (
                    intent.rung_id != virtual_order.rung_id
                    or _exact_float(order.qty).decimal != virtual_order.requested_base_quantity
                    or accepted_price != virtual_order.paired_price
                ):
                    self._mark_unavailable("accepted_paired_order_contract_mismatch")
                if not self.available:
                    return GridOrderProvenance(
                        run_id=self.context.run_id,
                        allocation_id=self.context.allocation_id,
                        grid_plan_epoch_id=intent.grid_plan_epoch_id,
                        rung_id=intent.rung_id,
                        paired_rung_id=intent.paired_rung_id,
                        role=intent.role,
                        lot_id=obligation.lot_id,
                        fixed_quote_principal=float(obligation.fixed_quote_principal),
                        paired_price=intent.paired_price,
                        quantity_precision_provenance=precision_provenance,
                        origin_order_id=intent.origin_order_id,
                        paired_obligation_id=obligation.obligation_id,
                    )
                lot_id = obligation.lot_id
                obligation_id = obligation.obligation_id
                fixed_quote_principal = float(obligation.fixed_quote_principal)
                fixed_quote_principal_exact = obligation.fixed_quote_principal
                self._apply(
                    bind_paired_order_batch(
                        run_id=self.context.run_id,
                        allocation_id=self.context.allocation_id,
                        grid_plan_epoch_id=intent.grid_plan_epoch_id,
                        source_event_id=f"engine:bind:{order.id}",
                        event_time=event_time,
                        processing_position=self._next_position,
                        obligation_id=obligation.obligation_id,
                        accepted_order_id=order.id,
                        accepted_rung_id=intent.rung_id,
                        accepted_base_quantity=_exact_float(order.qty),
                        accepted_price=_exact_float(float(order.price or 0.0)),
                    )
                )
                if self.available:
                    self._accepted_managed_order_ids.add(order.id)
        elif intent.role == "origin_buy":
            replacement_candidates = []
            for cycle in self.projection.completed_cycles:
                if cycle.origin_epoch_id != intent.grid_plan_epoch_id:
                    continue
                replacement = next(
                    (
                        item
                        for item in self.projection.managed_orders
                        if item.order_id == cycle.replacement_order_id
                        and item.rung_id == intent.rung_id
                    ),
                    None,
                )
                if replacement is not None and replacement.state is ManagedOrderState.ACTIVE:
                    replacement_candidates.append((cycle, replacement))
            if len(replacement_candidates) > 1:
                self._mark_unavailable("replacement_buy_binding_is_ambiguous")
            elif replacement_candidates:
                cycle, replacement = replacement_candidates[0]
                if (
                    intent.rung_id != replacement.rung_id
                    or _exact_float(order.qty).decimal != replacement.requested_base_quantity
                    or fixed_quote_principal_exact != replacement.fixed_quote_principal
                ):
                    self._mark_unavailable("accepted_replacement_order_contract_mismatch")
                if not self.available:
                    lot_id = replacement.lot_id
                    fixed_quote_principal = float(replacement.fixed_quote_principal)
                    fixed_quote_principal_exact = replacement.fixed_quote_principal
                else:
                    self._apply(
                        bind_replacement_order_batch(
                            run_id=self.context.run_id,
                            allocation_id=self.context.allocation_id,
                            grid_plan_epoch_id=intent.grid_plan_epoch_id,
                            source_event_id=f"engine:bind-replacement:{order.id}",
                            event_time=event_time,
                            processing_position=self._next_position,
                            cycle_id=cycle.cycle_id,
                            accepted_order_id=order.id,
                            accepted_rung_id=intent.rung_id,
                            accepted_base_quantity=_exact_float(order.qty),
                            accepted_fixed_quote_principal=_exact_decimal(
                                fixed_quote_principal_exact
                            ),
                        )
                    )
                    if self.available:
                        self._accepted_managed_order_ids.add(order.id)
                lot_id = replacement.lot_id
                fixed_quote_principal = float(replacement.fixed_quote_principal)
                fixed_quote_principal_exact = replacement.fixed_quote_principal
            else:
                self._apply(
                    managed_order_state_batch(
                        run_id=self.context.run_id,
                        allocation_id=self.context.allocation_id,
                        grid_plan_epoch_id=intent.grid_plan_epoch_id,
                        source_event_id=f"engine:accepted:{order.id}",
                        event_time=event_time,
                        processing_position=self._next_position,
                        order_id=order.id,
                        rung_id=intent.rung_id,
                        side="BUY",
                        state=ManagedOrderState.ACTIVE,
                        base_asset=self.context.base_asset,
                        quote_asset=self.context.quote_asset,
                        requested_base_quantity=_exact_float(order.qty),
                        fixed_quote_principal=_exact_decimal(fixed_quote_principal_exact),
                        paired_rung_id=intent.paired_rung_id,
                        paired_price=_exact_float(intent.paired_price),
                        venue_quantity_step=quantity_step,
                        venue_minimum_quantity=minimum_quantity,
                        lot_id=lot_id,
                    )
                )
                if self.available:
                    self._accepted_managed_order_ids.add(order.id)

        return GridOrderProvenance(
            run_id=self.context.run_id,
            allocation_id=self.context.allocation_id,
            grid_plan_epoch_id=intent.grid_plan_epoch_id,
            rung_id=intent.rung_id,
            paired_rung_id=intent.paired_rung_id,
            role=intent.role,
            lot_id=lot_id,
            fixed_quote_principal=fixed_quote_principal,
            paired_price=intent.paired_price,
            quantity_precision_provenance=precision_provenance,
            origin_order_id=intent.origin_order_id,
            paired_obligation_id=obligation_id,
        )

    def filled_order(self, fill: Fill, order: Order) -> None:
        if not self.available:
            return
        if fill.fee_asset is None:
            self._mark_unavailable("canonical_fill_fee_asset_missing")
            return
        if fill.fee_asset not in {self.context.quote_asset, self.context.base_asset}:
            self._mark_unavailable("non_quote_fee_asset_not_supported_by_engine_accounting")
            return
        provenance = order.grid_provenance
        if provenance is None:
            self._mark_unavailable("unprovenanced_inventory_changing_fill")
            return
        if order.status is OrderStatus.PARTIALLY_FILLED:
            self._mark_unavailable("partial_grid_fills_are_not_supported")
            return
        if provenance.role == "seeded_sell":
            if self._bootstrap_lot_id is None:
                self._mark_unavailable("seeded_sell_inventory_provenance_is_unavailable")
                return
            self._apply_spot_fill(
                fill,
                lot_id=self._bootstrap_lot_id,
                origin_epoch_id="grid-plan-epoch:bootstrap",
            )
            return

        self._fill_sequence += 1
        fill_id = f"fill:{fill.order_id}:{self._fill_sequence}"
        self._apply(
            cumulative_grid_fill_batch(
                run_id=self.context.run_id,
                allocation_id=self.context.allocation_id,
                grid_plan_epoch_id=provenance.grid_plan_epoch_id,
                source_event_id=f"engine:fill:{fill.order_id}:{self._fill_sequence}",
                event_time=DomainTime(fill.timestamp),
                processing_position=self._next_position,
                side=fill.side.value,
                base_asset=self.context.base_asset,
                quote_asset=self.context.quote_asset,
                base_quantity=_exact_float(fill.qty),
                quote_quantity=_exact_float(fill.notional),
                fee_asset=fill.fee_asset,
                fee_quantity=_exact_float(fill.fee),
                order_id=fill.order_id,
                fill_id=fill_id,
                lot_id=provenance.lot_id,
                origin_epoch_id=provenance.grid_plan_epoch_id,
                order_state=ManagedOrderState.FILLED,
                paired_obligation_id=provenance.paired_obligation_id,
                source_bar_index=fill.bar_index,
            )
        )
        if self.available:
            self._bar_fill_ids.setdefault(fill.bar_index, []).append(fill_id)

    def bootstrap_fill(self, fill: Fill) -> None:
        if not self.available:
            return
        self._bootstrap_lot_id = "lot:bootstrap-engine"
        self._apply_spot_fill(
            fill,
            lot_id=self._bootstrap_lot_id,
            origin_epoch_id="grid-plan-epoch:bootstrap",
        )

    def cancelled_order(self, order: Order, *, event_time: DomainTime) -> None:
        provenance = order.grid_provenance
        if provenance is None or provenance.role == "seeded_sell" or not self.available:
            return
        try:
            canonical = self.projection.managed_order(order.id)
        except KeyError:
            self._mark_unavailable("cancelled_grid_order_is_missing_from_projection")
            return
        self._apply(
            managed_order_state_batch(
                run_id=self.context.run_id,
                allocation_id=self.context.allocation_id,
                grid_plan_epoch_id=canonical.grid_plan_epoch_id,
                source_event_id=f"engine:cancelled:{order.id}",
                event_time=event_time,
                processing_position=self._next_position,
                order_id=canonical.order_id,
                rung_id=canonical.rung_id,
                side=canonical.side,
                state=ManagedOrderState.CANCELLED,
                base_asset=canonical.base_asset,
                quote_asset=canonical.quote_asset,
                requested_base_quantity=_exact_decimal(canonical.requested_base_quantity),
                fixed_quote_principal=_exact_decimal(canonical.fixed_quote_principal),
                paired_rung_id=canonical.paired_rung_id,
                paired_price=_exact_decimal(canonical.paired_price),
                venue_quantity_step=_exact_decimal(canonical.venue_quantity_step),
                venue_minimum_quantity=_exact_decimal(canonical.venue_minimum_quantity),
                lot_id=canonical.lot_id,
                paired_obligation_id=canonical.paired_obligation_id,
            )
        )

    def rejected_order(self, intent: GridOrderIntent) -> None:
        if intent.role == "seeded_sell":
            return
        if intent.role == "paired_sell":
            if any(
                item.origin_order_id == intent.origin_order_id
                for item in self.projection.pair_obligations
            ):
                self._mark_unavailable("grid_order_rejected")
            return
        replacement_is_expected = any(
            item.state is ManagedOrderState.ACTIVE
            and item.grid_plan_epoch_id == intent.grid_plan_epoch_id
            and item.rung_id == intent.rung_id
            and any(
                cycle.replacement_order_id == item.order_id
                for cycle in self.projection.completed_cycles
            )
            for item in self.projection.managed_orders
        )
        if replacement_is_expected:
            self._mark_unavailable("grid_order_rejected")

    def begin_order_batch(self, bar_index: int) -> None:
        self._action_batch_bar_index = bar_index
        self._action_batch_fill_ids = tuple(self._bar_fill_ids.get(bar_index, ()))

    def suppress_replacement(self, intent, *, event_time: DomainTime) -> None:
        if not self.available:
            return
        if intent.bar_index != self._action_batch_bar_index or not self._action_batch_fill_ids:
            self._mark_unavailable("replacement_suppression_outside_causal_action_batch")
            return
        fills = [
            item
            for item in self.projection.fills
            if item.order_id == intent.causal_order_id
            and item.fill_id in self._action_batch_fill_ids
            and item.side == "SELL"
            and item.paired_obligation_id is not None
        ]
        if len(fills) != 1:
            self._mark_unavailable("replacement_suppression_causal_fill_missing_or_ambiguous")
            return
        fill = fills[0]
        cycle = next(
            (
                item
                for item in self.projection.completed_cycles
                if item.pair_obligation_id == fill.paired_obligation_id
            ),
            None,
        )
        if cycle is None:
            self._mark_unavailable("replacement_suppression_cycle_missing")
            return
        position = self._next_position
        evidence = ReplacementSuppressionEvidence(
            cycle_id=cycle.cycle_id,
            replacement_order_id=cycle.replacement_order_id,
            causal_fill_id=fill.fill_id,
            causal_order_id=intent.causal_order_id,
            grid_plan_epoch_id=intent.grid_plan_epoch_id,
            policy_decision_id=intent.policy_decision_id,
            policy_id=intent.policy_id,
            reason=intent.reason,
            observed_state=intent.observed_state,
            classifier_version=intent.classifier_version,
            policy_config_id=intent.policy_config_id,
            snapshot_identity=intent.snapshot_identity,
            bar_index=intent.bar_index,
            action_batch_id=content_identity(
                "strategy-action-batch/v1",
                {
                    "bar_index": intent.bar_index,
                    "fill_ids": tuple(sorted(self._action_batch_fill_ids)),
                },
            ),
            action_batch_fill_ids=self._action_batch_fill_ids,
            processing_position=position,
        )
        self._apply(
            suppress_replacement_order_batch(
                run_id=self.context.run_id,
                allocation_id=self.context.allocation_id,
                source_event_id=f"engine:suppress:{cycle.cycle_id}:{fill.fill_id}",
                event_time=event_time,
                processing_position=position,
                evidence=evidence,
            )
        )

    def unprovenanced_fill(self, fill: Fill) -> None:
        del fill
        self._mark_unavailable("unprovenanced_inventory_changing_fill")

    def no_candles(self) -> None:
        self._mark_unavailable("no_candles_executed")

    def end_order_batch(self) -> None:
        """Validate pending order bindings after one strategy action batch."""

        if self.available and self._effective_unbound_orders():
            self._mark_unavailable("unbound_paired_order_obligation")
        self._action_batch_bar_index = None
        self._action_batch_fill_ids = ()

    def finalize(self) -> None:
        self.end_order_batch()

    def _effective_unbound_orders(self) -> tuple[str, ...]:
        effective_states = {
            ManagedOrderState.ACTIVE,
            ManagedOrderState.PARTIALLY_FILLED,
            ManagedOrderState.CANCELLATION_PENDING,
            ManagedOrderState.OUTCOME_UNKNOWN,
        }
        return tuple(
            item.order_id
            for item in self.projection.managed_orders
            if item.state in effective_states
            and item.order_id not in self._accepted_managed_order_ids
        )

    def _quantity_contract(
        self, accepted_quantity: float
    ) -> tuple[ExactDecimal, ExactDecimal, str]:
        if self.context.venue_quantity_step is not None:
            minimum = self.context.venue_minimum_quantity or "0"
            return (
                _exact_source(self.context.venue_quantity_step),
                _exact_source(minimum),
                "configured_venue_filters",
            )
        rendered = format(Decimal(str(accepted_quantity)), "f")
        exponent = Decimal(rendered).as_tuple().exponent
        if not isinstance(exponent, int):
            raise ValueError("accepted quantity must be a finite decimal")
        step = format(Decimal(1).scaleb(exponent), "f")
        return _exact_source(step), _exact_source("0"), "simulation_float_roundtrip"

    @property
    def _next_position(self) -> int:
        return self.projection.processing_position + 1

    def _apply_spot_fill(self, fill: Fill, *, lot_id: str, origin_epoch_id: str) -> None:
        if fill.fee_asset is None:
            self._mark_unavailable("canonical_fill_fee_asset_missing")
            return
        if fill.fee_asset not in {self.context.quote_asset, self.context.base_asset}:
            self._mark_unavailable("non_quote_fee_asset_not_supported_by_engine_accounting")
            return
        self._fill_sequence += 1
        self._apply(
            spot_fill_batch(
                run_id=self.context.run_id,
                allocation_id=self.context.allocation_id,
                grid_plan_epoch_id=origin_epoch_id,
                source_event_id=f"engine:spot-fill:{fill.order_id}:{self._fill_sequence}",
                event_time=DomainTime(fill.timestamp),
                processing_position=self._next_position,
                side=fill.side.value,
                base_asset=self.context.base_asset,
                quote_asset=self.context.quote_asset,
                base_quantity=_exact_float(fill.qty),
                quote_quantity=_exact_float(fill.notional),
                fee_asset=fill.fee_asset,
                fee_quantity=_exact_float(fill.fee),
                order_id=fill.order_id,
                fill_id=f"fill:{fill.order_id}:{self._fill_sequence}",
                lot_id=lot_id,
                origin_epoch_id=origin_epoch_id,
            )
        )

    def _apply(self, batch) -> None:
        if not self.available:
            return
        try:
            self.projection = apply_posting_batch(self.projection, batch)
        except (TypeError, ValueError) as exc:
            self._mark_unavailable(f"ticket08_projection_rejected_engine_evidence: {exc}")

    def _mark_unavailable(self, reason: str) -> None:
        if self.available:
            self.available = False
            self.unavailable_reason = reason


def _exact_float(value: float) -> ExactDecimal:
    return _exact_source(format(Decimal(str(value)), "f"))


def _exact_decimal(value: Decimal) -> ExactDecimal:
    return _exact_source(format(value, "f"))


def _exact_source(source: str) -> ExactDecimal:
    return ExactDecimal.parse(source, kind="native_asset_quantity")
