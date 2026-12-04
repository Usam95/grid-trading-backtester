from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderRecord,
    ManagedOrderState,
)
from gridlab.canonical.order_decisions import (
    DecisionCause,
    DecisionKind,
    ExactOrderIntent,
    OrderDecision,
    OrderDecisionInput,
    decide_fill_reaction,
    decide_initial_orders,
)
from gridlab.canonical.configuration import Spacing
from gridlab.canonical.adaptation import AdaptationState, PriorDecisionEvidence
from gridlab.canonical.events import DomainTime
from gridlab.canonical.initial_epoch import BootstrapEvidence, derive_initial_epoch
from gridlab.canonical.epoch_transition import (
    TransitionCrashBoundary,
    evaluate_epoch_transition,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.config.config import BacktestConfig
from gridlab.config.models import ExchangeRulesConfig, FeeConfig, FillConfig, SlippageConfig
from gridlab.core.enums import FillMode, Side
from gridlab.core.models import AccountState, Candle
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from gridlab.engine.projection_accounting import (
    GridProjectionAccounting,
    GridProjectionAccountingContext,
)
from gridlab.strategy.base import StrategyContext
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.range import StaticRange
from gridlab.strategy.policies.sizing import FixedQuoteSizing
from gridlab.strategy.policies.spacing import ArithmeticSpacing, GeometricSpacing
import gridlab.strategy.grid as grid_module

# The canonical epoch fixture already proves admitted exact v2 plan construction.
from test_initial_epoch import BOUNDARY, derive, exact as canonical_exact
from test_initial_epoch import observation, strategy as canonical_strategy, venue_rules
from test_epoch_transition import facts as transition_facts, safety as transition_safety


def _no_transition_evaluation(epoch):
    """Produce real ACTIVE/no-change evidence for canonical v2 fill inputs."""
    base = transition_facts()
    decision_at = base.decision_time.value
    prior = PriorDecisionEvidence(
        state=epoch.decision.state,
        decision_id=epoch.decision.decision_id,
        decision_time=DomainTime(decision_at - timedelta(hours=7)),
    )
    observation = replace(
        base.observation,
        event_time=DomainTime(decision_at),
        window_start=DomainTime(decision_at - timedelta(hours=24)),
        window_end=DomainTime(decision_at),
        prior_decision=prior,
        trend=canonical_exact("0.0000", "ratio"),
        volatility=canonical_exact("0.0100", "ratio"),
        reference_price=epoch.observation.reference_price,
        confirmations=tuple(
            replace(
                confirmation,
                state=AdaptationState.RANGE_NORMAL,
                decision_time=DomainTime(decision_at - timedelta(minutes=2 - index)),
            )
            for index, confirmation in enumerate(base.observation.confirmations)
        ),
    )
    facts = replace(
        base,
        active_epoch=epoch,
        active_epoch_started_at=DomainTime(decision_at - timedelta(hours=8)),
        observation=observation,
        venue_rules=epoch.venue_rules,
        old_orders=(),
        late_fill_postings=(),
        request_submitted=False,
        cancellation_submitted=False,
        reconciliation_complete=False,
        activation_committed=False,
        replacement_order_ids=(),
        transition_requested_at=None,
    )
    evaluation = evaluate_epoch_transition(facts)
    assert evaluation.current_phase.value == "ACTIVE"
    assert evaluation.active_epoch_id == epoch.epoch_id
    assert evaluation.proposed_epoch_id is None
    # `no_change_confirmed` is the evaluator's reason for having no proposed
    # epoch; it still represents ACTIVE/no-transition status evidence.
    assert evaluation.refusal_reason == "no_change_confirmed"
    return evaluation


def _request() -> OrderDecisionInput:
    epoch = derive().epoch
    assert epoch is not None
    cause = DecisionCause(
        schema_version="decision-cause/v1",
        kind=DecisionKind.INITIAL,
        event_id="event:ticket117:initial",
        source_system="test-source",
        source_stream="BTCEUR:bar",
        source_sequence=1,
        generation_id="generation:ticket117",
    )
    return OrderDecisionInput(
        schema_version="order-decision-input/v1",
        run_id="run:ticket117",
        allocation_id="allocation:ticket117",
        epoch=epoch,
        allocation=AllocationProjection.initial("run:ticket117", "allocation:ticket117"),
        cause=cause,
        fee_policy_id="fee-policy:ticket117",
        initial_roles=("BUY",),
    )


def _strategy(*, canonical_configuration_id: str | None = None) -> GridStrategy:
    strategy = GridStrategy(
        range_policy=StaticRange(96.0, 104.0),
        spacing_policy=GeometricSpacing(),
        sizing_policy=FixedQuoteSizing(20.0),
        levels=5,
        direction="long",
        canonical_configuration_id=canonical_configuration_id,
    )
    strategy.prepare_run(
        (),
        BacktestConfig(
            symbol="BTCEUR",
            fees=FeeConfig(maker=0.001, taker=0.001),
        ),
    )
    return strategy


def _context(requests=(), *, enabled=True) -> StrategyContext:
    return StrategyContext(
        candle=Candle(
            timestamp=datetime(2025, 1, 2, tzinfo=timezone.utc),
            open=100.0,
            high=100.0,
            low=100.0,
            close=100.0,
            volume=1.0,
        ),
        account=AccountState(cash=100.0, equity=100.0, available_cash=100.0),
        open_orders=(),
        exact_order_decision_inputs=tuple(requests),
        exact_decision_mode=enabled,
    )


def _decision(request: OrderDecisionInput, *, price: ExactDecimal | None = None) -> OrderDecision:
    epoch = request.epoch
    rung = epoch.plan.rungs[0]
    paired = epoch.plan.rungs[rung.index + 1]
    obligation = next(item for item in epoch.plan.obligations if item.rung_index == rung.index)
    assert rung.buy_price is not None and paired.sell_price is not None
    intent = ExactOrderIntent(
        schema_version="exact-order-intent/v1",
        strategy_intent_id="intent:ticket117:stable",
        run_id=request.run_id,
        allocation_id=request.allocation_id,
        epoch_id=epoch.epoch_id,
        rung_id=f"rung:{rung.index}",
        paired_rung_id=f"rung:{paired.index}",
        role="initial_buy",
        side="BUY",
        price=price or rung.buy_price,
        paired_price=paired.sell_price,
        base_quantity=obligation.base_quantity,
        fixed_quote_principal=obligation.fixed_quote_principal,
        fee_asset=None,
        fee_quantity=None,
        net_base_quantity=None,
        venue_rules_id=epoch.venue_rules.evidence_id,
        fee_policy_id=request.fee_policy_id,
        cause_id=request.cause.event_id,
    )
    return OrderDecision(
        schema_version="order-decision/v1",
        decision_id="decision:ticket117:stable",
        input_fingerprint=request.fingerprint,
        intents=(intent,),
    )


@pytest.mark.parametrize("buy_fee_asset", ["quote", "base"])
@pytest.mark.parametrize("canonical_adapter", [False, True])
def test_real_exact_provider_initial_orders_and_full_paired_cycle(
    buy_fee_asset: str, canonical_adapter: bool
):
    configuration = replace(canonical_strategy(Spacing.ARITHMETIC), rung_count=3)
    result_epoch = derive_initial_epoch(
        configuration=configuration,
        observation=observation(reference_price="100.2"),
        decision_time=DomainTime(BOUNDARY),
        activation_price=canonical_exact("100.2", "price"),
        derivation_causation_id="sha256:" + "b" * 64,
        venue_rules=replace(venue_rules(), tick_size=canonical_exact("1", "price_increment")),
        bootstrap_evidence=BootstrapEvidence.incomplete(),
    )
    epoch = result_epoch.epoch
    assert epoch is not None
    no_transition = _no_transition_evaluation(epoch) if canonical_adapter else None
    safety_evaluation = transition_safety() if canonical_adapter else None
    activation = next(rung for rung in epoch.plan.rungs if rung.role == "INACTIVE")
    assert activation.sell_price == canonical_exact("101", "price")
    candles = [
        Candle(datetime(2025, 1, 2, tzinfo=timezone.utc), 100.2, 100.2, 100.2, 100.2, 1000, index=0),
        Candle(datetime(2025, 1, 2, 1, tzinfo=timezone.utc), 100.2, 100.2, 95, 100.2, 1000, index=1),
        Candle(datetime(2025, 1, 2, 2, tzinfo=timezone.utc), 100.2, 102, 100, 102, 1000, index=2),
    ]
    config = BacktestConfig(
        symbol="BTCEUR",
        base_asset="BTC",
        quote_currency="EUR",
        initial_cash=1000.0,
        fees=FeeConfig(maker=0.001, taker=0.001, buy_fee_asset=buy_fee_asset),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
        exchange_rules=ExchangeRulesConfig(
            enabled=True,
            tick_size=1,
            step_size=0.00001,
            min_qty=0.0001,
            min_notional=5.0,
        ),
    )
    accounting = GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id="run:ticket117:e2e",
            allocation_id="allocation:ticket117:e2e",
            base_asset="BTC",
            quote_asset="EUR",
            venue_quantity_step="0.00001",
            venue_minimum_quantity="0.0001",
            fee_policy_id="fee-policy:ticket117:e2e",
        )
    )
    strategy = GridStrategy(
        range_policy=StaticRange(
            1.0 if canonical_adapter else float(epoch.plan.lower.decimal),
            2.0 if canonical_adapter else float(epoch.plan.upper.decimal),
        ),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedQuoteSizing(20.0),
        levels=3,
        direction="long",
        canonical_configuration_id=(
            epoch.configuration.configuration_id if canonical_adapter else None
        ),
    )
    emitted_fill_ids: set[str] = set()
    captured_requests: list[OrderDecisionInput] = []
    provider_batches: list[tuple[str, int, int]] = []

    def provide(boundary):
        if boundary.phase == "initial":
            cause = DecisionCause(
                schema_version="decision-cause/v1",
                kind=DecisionKind.INITIAL,
                event_id="source:BTCEUR:bar:0:initial-grid",
                source_system="historical-market-source",
                source_stream="BTCEUR:1m",
                source_sequence=0,
                generation_id="generation:ticket117:e2e",
            )
            requests = (
                OrderDecisionInput(
                    schema_version=(
                        "order-decision-input/v2"
                        if canonical_adapter
                        else "order-decision-input/v1"
                    ),
                    run_id=boundary.run_id,
                    allocation_id=boundary.allocation_id,
                    epoch=epoch,
                    allocation=boundary.allocation,
                    cause=cause,
                    fee_policy_id=boundary.fee_policy_id,
                    initial_roles=("BUY",),
                    safety_evaluation=safety_evaluation,
                ),
            )
            captured_requests.extend(requests)
            provider_batches.append((boundary.phase, len(boundary.fills_this_bar), len(requests)))
            return requests
        requests = []
        for fill in boundary.fills_this_bar:
            matches = tuple(
                item
                for item in boundary.allocation.fills
                if item.order_id == fill.order_id
            )
            assert len(matches) == 1
            record = matches[0]
            if record.fill_id in emitted_fill_ids:
                continue
            emitted_fill_ids.add(record.fill_id)
            sequence = next(
                index
                for index, item in enumerate(boundary.allocation.fills, start=1)
                if item.fill_id == record.fill_id
            )
            cause = DecisionCause(
                schema_version="decision-cause/v1",
                kind=DecisionKind.FILL,
                event_id=record.fill_id,
                source_system="gridlab-historical-fill-ledger",
                source_stream="BTCEUR:simulated-fills",
                source_sequence=sequence,
                generation_id="generation:ticket117:e2e",
                fill_id=record.fill_id,
            )
            requests.append(
                OrderDecisionInput(
                    schema_version=(
                        "order-decision-input/v2"
                        if canonical_adapter
                        else "order-decision-input/v1"
                    ),
                    run_id=boundary.run_id,
                    allocation_id=boundary.allocation_id,
                    epoch=epoch,
                    allocation=boundary.allocation,
                    cause=cause,
                    fee_policy_id=boundary.fee_policy_id,
                    initial_roles=("BUY",),
                    transition_evaluation=no_transition,
                    safety_evaluation=safety_evaluation,
                )
            )
        captured_requests.extend(requests)
        provider_batches.append((boundary.phase, len(boundary.fills_this_bar), len(requests)))
        return tuple(requests)

    result = BacktestEngine(config).run(
        InMemoryDataSource(symbol="BTCEUR", _candles=candles),
        strategy,
        accounting=accounting,
        exact_order_decision_provider=provide,
        execution="reference",
    )

    assert accounting.available, (
        accounting.unavailable_reason,
        strategy.exact_decision_refusals,
        strategy.exact_order_decision_trace,
    )
    assert result.paired_cycle_evidence_available, result.paired_cycle_evidence_unavailable_reason
    assert len(result.allocation_projection.completed_cycles) == 1
    assert len([fill for fill in result.fills if fill.side is Side.BUY]) == 1
    assert len([fill for fill in result.fills if fill.side is Side.SELL]) == 1
    assert len(strategy.exact_order_decision_trace) == 3
    paired_sell_decision = strategy.exact_order_decision_trace[1]
    paired_sell = paired_sell_decision.intents[0]
    assert paired_sell.role == "paired_sell"
    assert paired_sell.rung_id == f"rung:{activation.index}"
    assert paired_sell.price.decimal == activation.sell_price.decimal
    assert strategy.exact_order_decision_trace[2].intents[0].role == "replacement_buy"
    direct_decisions = tuple(
        decide_initial_orders(request)
        if request.cause.kind is DecisionKind.INITIAL
        else decide_fill_reaction(request)
        for request in captured_requests
    )
    assert tuple(strategy.exact_order_decision_trace) == direct_decisions
    assert all(
        decision.intents[0].schema_version == "exact-order-intent/v1"
        for decision in strategy.exact_order_decision_trace
    )
    assert all(
        request.schema_version == (
            "order-decision-input/v2" if canonical_adapter else "order-decision-input/v1"
        )
        for request in captured_requests
    )
    if canonical_adapter:
        assert all(request.safety_evaluation is not None for request in captured_requests)
        assert all(
            request.transition_evaluation is not None
            and request.transition_evaluation.current_phase.value == "ACTIVE"
            and request.transition_evaluation.proposed_epoch_id is None
            for request in captured_requests
            if request.cause.kind is DecisionKind.FILL
        )
    assert any(phase == "bar" and fills == 0 and requests == 0
               for phase, fills, requests in provider_batches)
    assert paired_sell.fee_asset == ("BTC" if buy_fee_asset == "base" else "EUR")
    assert strategy.exact_decision_refusals == []


def test_exact_adapter_projects_decision_batch_and_retains_canonical_trace(monkeypatch):
    request = _request()
    decision = _decision(request)
    monkeypatch.setattr(grid_module, "decide_initial_orders", lambda _request: decision)
    strategy = _strategy()

    actions = strategy.on_start(_context((request,)))

    assert len(actions) == 1
    action = actions[0]
    exact_intent = decision.intents[0]
    assert action.side is Side.BUY
    assert Decimal(str(action.price)) == exact_intent.price.decimal
    assert Decimal(str(action.qty)) == exact_intent.base_quantity.decimal
    assert action.grid_intent is not None
    assert action.grid_intent.grid_plan_epoch_id == exact_intent.epoch_id
    assert action.grid_intent.rung_id == exact_intent.rung_id
    assert action.grid_intent.paired_rung_id == exact_intent.paired_rung_id
    assert Decimal(str(action.grid_intent.paired_price)) == exact_intent.paired_price.decimal
    assert action.grid_intent.fixed_quote_principal == exact_intent.fixed_quote_principal.decimal
    assert action.grid_intent.strategy_intent_id == exact_intent.strategy_intent_id
    assert action.client_tag == f"grid:exact:{exact_intent.strategy_intent_id}"
    assert strategy.exact_order_decision_trace == [decision]
    assert strategy.exact_decision_refusals == []

    assert strategy.on_bar(_context((request,))) == []
    assert strategy.exact_decision_refusals[-1] == "duplicate_exact_decision_cause"


def test_exact_adapter_refuses_lossy_float_projection_as_a_whole_batch(monkeypatch):
    request = _request()
    lossy = ExactDecimal.parse("96.00000000000000000001", kind="price")
    decision = _decision(request, price=lossy)
    monkeypatch.setattr(grid_module, "decide_initial_orders", lambda _request: decision)
    strategy = _strategy()

    assert strategy.on_start(_context((request,))) == []
    assert strategy.exact_order_decision_trace == [decision]
    assert strategy.exact_decision_refusals[-1] == "exact_order_term_float_projection_loss"


def test_exact_mode_never_falls_back_to_legacy_float_policy():
    strategy = _strategy()
    strategy.sizing_policy = object()

    assert strategy.on_start(_context((_request(),))) == []
    assert strategy.exact_decision_refusals == ["historical_exact_adapter_policy_unsupported"]


def test_canonical_opt_in_refuses_legacy_execution_without_exact_decision_provider():
    request = _request()
    strategy = _strategy(
        canonical_configuration_id=request.epoch.configuration.configuration_id
    )

    assert strategy.on_start(_context(enabled=False)) == []
    assert strategy.exact_decision_refusals == ["canonical_exact_decision_mode_required"]


def test_canonical_adapter_consumes_real_active_epoch_transition_evidence():
    fixture = transition_facts(
        bootstrap_evidence=BootstrapEvidence(
            schema_version="bootstrap-evidence/v1",
            complete=True,
            net_base_confirmed=canonical_exact("0.40040040", "base_quantity"),
            evidence_id="sha256:" + "9" * 64,
        ),
        activation_committed=True,
        restart_boundaries=(TransitionCrashBoundary.ACTIVATING, TransitionCrashBoundary.ACTIVE),
    )
    # The transition test helpers also cover legacy v1 epochs. Ticket 117's
    # adapter is intentionally restricted to canonical v2, so bind the same
    # real transition facts to an admitted v2 initial epoch and preserve every
    # old-order/late-fill epoch identity in that fixture.
    active_epoch = derive().epoch
    assert active_epoch is not None
    fixture = replace(
        fixture,
        active_epoch=active_epoch,
        # Keep one real terminal old order in both the canonical transition
        # evaluation and allocation snapshot. There are no effective old orders.
        old_orders=(replace(fixture.old_orders[0], epoch_id=active_epoch.epoch_id),),
        late_fill_postings=(),
        admission_context=replace(
            fixture.admission_context,
            still_effective_quote_commitment=canonical_exact("0", "quote_quantity"),
            still_effective_inventory_commitment=canonical_exact(
                "0.00000000", "base_quantity"
            ),
            still_effective_order_count=0,
        ),
    )
    evaluation = evaluate_epoch_transition(fixture)
    assert evaluation.current_phase.value == "ACTIVE"
    assert evaluation.replacement_activation is not None
    assert evaluation.replacement_activation.ladder_placement_allowed
    assert evaluation.proposed_epoch is not None

    projection_accounting = GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id="run:ticket117:transition",
            allocation_id="allocation:ticket117:transition",
            base_asset="BTC",
            quote_asset="EUR",
            venue_quantity_step="0.00001",
            venue_minimum_quantity="0.00010",
            fee_policy_id="fee-policy:ticket117:transition",
        )
    )
    projection_accounting.start(
        initial_quote_allocation=1000,
        event_time=DomainTime(BOUNDARY),
    )
    allocation = projection_accounting.projection
    assert allocation is not None and not allocation.managed_orders
    old_order = evaluation.old_orders[0]
    allocation = replace(
        allocation,
        managed_orders=(
            ManagedOrderRecord(
                order_id=old_order.order_id,
                grid_plan_epoch_id=active_epoch.epoch_id,
                rung_id="rung:0",
                side=old_order.side,
                state=ManagedOrderState(old_order.state.value),
                base_asset=active_epoch.configuration.base_asset,
                quote_asset=active_epoch.configuration.quote_asset,
                requested_base_quantity=Decimal("0.20000"),
                fixed_quote_principal=Decimal("20.00"),
                paired_rung_id="rung:1",
                paired_price=Decimal("101.00"),
                venue_quantity_step=Decimal("0.00001"),
                venue_minimum_quantity=Decimal("0.00010"),
                lot_id="lot:ticket117:terminal-old",
                paired_obligation_id=None,
                cumulative_base_quantity=Decimal("0"),
                cumulative_net_base_quantity=Decimal("0"),
            ),
        ),
    )

    strategy = GridStrategy(
        range_policy=StaticRange(1.0, 2.0),
        spacing_policy=GeometricSpacing(),
        sizing_policy=FixedQuoteSizing(20.0),
        levels=active_epoch.configuration.rung_count,
        direction="long",
        canonical_configuration_id=active_epoch.configuration.configuration_id,
    )
    strategy.prepare_run(
        (),
        BacktestConfig(
            symbol=active_epoch.configuration.symbol,
            fees=FeeConfig(maker=0.001, taker=0.001),
        ),
    )
    initial_request = OrderDecisionInput(
        schema_version="order-decision-input/v2",
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        epoch=active_epoch,
        allocation=allocation,
        cause=DecisionCause(
            schema_version="decision-cause/v1",
            kind=DecisionKind.INITIAL,
            event_id="event:ticket117:transition-initial",
            source_system="canonical-transition-test",
            source_stream="BTCEUR:epoch",
            source_sequence=1,
            generation_id="generation:ticket117:transition",
        ),
        fee_policy_id="fee-policy:ticket117:transition",
        initial_roles=("BUY",),
        safety_evaluation=transition_safety(),
    )
    initial_actions = strategy.on_start(_context((initial_request,)))
    assert initial_actions, (
        strategy.exact_decision_refusals,
        strategy.exact_order_decision_trace,
    )
    assert strategy.exact_order_decision_trace[0].intents

    next_request = OrderDecisionInput(
        schema_version="order-decision-input/v2",
        run_id=allocation.run_id,
        allocation_id=allocation.allocation_id,
        epoch=evaluation.proposed_epoch,
        allocation=allocation,
        cause=DecisionCause(
            schema_version="decision-cause/v1",
            kind=DecisionKind.INITIAL,
            event_id="event:ticket117:transition-next",
            source_system="canonical-transition-test",
            source_stream="BTCEUR:epoch",
            source_sequence=2,
            generation_id="generation:ticket117:transition",
        ),
        fee_policy_id="fee-policy:ticket117:transition",
        initial_roles=("BUY",),
        transition_evaluation=evaluation,
        safety_evaluation=transition_safety(),
    )
    missing_transition_strategy = _strategy(
        canonical_configuration_id=active_epoch.configuration.configuration_id
    )
    missing_transition_strategy.on_start(_context((initial_request,)))
    assert missing_transition_strategy.on_bar(
        _context((replace(next_request, transition_evaluation=None),))
    ) == []
    assert (
        missing_transition_strategy.exact_decision_refusals[-1]
        == "canonical_epoch_transition_evidence_missing_or_invalid"
    )

    next_actions = strategy.on_bar(_context((next_request,)))

    assert next_actions, (
        strategy.exact_decision_refusals,
        strategy.exact_order_decision_trace,
    )
    assert len(strategy.exact_order_decision_trace) == 2
    first, second = strategy.exact_order_decision_trace
    assert first.decision_id != second.decision_id
    assert {intent.epoch_id for intent in first.intents} == {active_epoch.epoch_id}
    assert {intent.epoch_id for intent in second.intents} == {evaluation.proposed_epoch.epoch_id}
    assert {intent.strategy_intent_id for intent in first.intents}.isdisjoint(
        intent.strategy_intent_id for intent in second.intents
    )
    assert len(allocation.managed_orders) == 1
    assert allocation.managed_orders[0].state is ManagedOrderState.CANCELLED
    assert strategy.exact_decision_refusals == []


def test_exact_adapter_rejects_conflicting_and_reordered_causes(monkeypatch):
    request = _request()
    monkeypatch.setattr(grid_module, "decide_initial_orders", _decision)
    strategy = _strategy()

    assert strategy.on_start(_context((request,)))
    conflicting = replace(
        request,
        allocation=replace(request.allocation, processing_position=1),
    )
    assert strategy.on_bar(_context((conflicting,))) == []
    assert strategy.exact_decision_refusals[-1] == "conflicting_exact_decision_cause"

    older_cause = replace(
        request.cause,
        event_id="event:ticket117:older",
        source_sequence=request.cause.source_sequence - 1,
    )
    older = replace(request, cause=older_cause)
    assert strategy.on_bar(_context((older,))) == []
    assert strategy.exact_decision_refusals[-1] == "reordered_or_stale_exact_decision_cause"


def test_exact_adapter_rejects_decision_bound_to_a_different_epoch(monkeypatch):
    request = _request()
    other_epoch = replace(request.epoch, predecessor_epoch_id="sha256:" + "c" * 64)
    changed_request = replace(request, epoch=other_epoch)
    assert changed_request.epoch.epoch_id != request.epoch.epoch_id
    assert (
        decide_initial_orders(changed_request).decision_id
        != decide_initial_orders(request).decision_id
    )
    decision = _decision(changed_request)
    monkeypatch.setattr(grid_module, "decide_initial_orders", lambda _request: decision)
    strategy = _strategy()

    assert strategy.on_start(_context((request,))) == []
    assert strategy.exact_decision_refusals[-1] == "exact_decision_input_fingerprint_mismatch"


def test_reusing_strategy_resets_exact_cause_and_trace_state_for_replay(monkeypatch):
    request = _request()
    monkeypatch.setattr(grid_module, "decide_initial_orders", _decision)
    strategy = _strategy()
    config = strategy._backtest_config
    assert config is not None

    first_actions = strategy.on_start(_context((request,)))
    first_decision_id = strategy.exact_order_decision_trace[0].decision_id
    assert first_actions

    strategy.prepare_run((), config)
    second_actions = strategy.on_start(_context((request,)))
    assert second_actions == first_actions
    assert strategy.exact_order_decision_trace[0].decision_id == first_decision_id
    assert strategy.exact_decision_refusals == []

    strategy.prepare_run_cached((), config, object())
    third_actions = strategy.on_start(_context((request,)))
    assert third_actions == first_actions
    assert strategy.exact_order_decision_trace[0].decision_id == first_decision_id
    assert strategy.exact_decision_refusals == []


def test_legacy_mode_remains_on_existing_historical_path(monkeypatch):
    called = False

    def forbidden(_request):
        nonlocal called
        called = True
        raise AssertionError("exact producer must not run in legacy mode")

    monkeypatch.setattr(grid_module, "decide_initial_orders", forbidden)
    strategy = _strategy()
    strategy._maybe_build_and_seed = lambda _ctx, **_kwargs: []

    assert strategy.on_start(_context((_request(),), enabled=False)) == []
    assert called is False
