from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import StrEnum
import pytest
from gridlab.accounting.allocation import (
    Account,
    AccountBalance,
    AllocationProjection,
    CompletedCycle,
    FillRecord,
    InventoryLot,
    ManagedOrderRecord,
    ManagedOrderState,
    PairObligation,
    allocation_funding_batch,
    apply_posting_batch,
    bind_paired_order_batch,
    cumulative_grid_fill_batch,
    managed_order_state_batch,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.order_decisions import (
    DecisionCause,
    DecisionKind,
    OrderDecision,
    OrderDecisionInput,
    decide_fill_reaction,
    decide_initial_orders,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.values import ExactDecimal


def ex(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


@dataclass(frozen=True)
class Rung:
    index: int
    role: str
    buy_price: ExactDecimal
    sell_price: ExactDecimal


@dataclass(frozen=True)
class Obligation:
    rung_index: int
    role: str
    base_quantity: ExactDecimal
    fixed_quote_principal: ExactDecimal


@dataclass(frozen=True)
class Rules:
    evidence_id: str
    step_size: ExactDecimal
    minimum_quantity: ExactDecimal
    minimum_notional: ExactDecimal
    max_open_orders: int
    foreign_open_orders: int
    tick_size: ExactDecimal
    minimum_price: ExactDecimal
    maximum_price: ExactDecimal | None
    maximum_quantity: ExactDecimal | None
    maximum_notional: ExactDecimal | None


@dataclass(frozen=True)
class Configuration:
    base_asset: str
    quote_asset: str
    fixed_quote_principal: ExactDecimal


@dataclass(frozen=True)
class Plan:
    bootstrap_obligation: object | None
    rungs: tuple[Rung, ...]
    obligations: tuple[Obligation, ...]


@dataclass(frozen=True)
class Epoch:
    epoch_id: str
    schema_version: str
    configuration: object
    decision: object
    plan: object
    venue_rules: object
    predecessor_epoch_id: str | None = None


class AdaptationState(StrEnum):
    RANGE_NORMAL = "RANGE_NORMAL"
    UNCERTAIN = "UNCERTAIN"


@dataclass(frozen=True)
class AdaptationDecision:
    state: object
    permits_exposure_increasing_buy: bool


def epoch() -> Epoch:
    return Epoch(
        epoch_id="epoch-1",
        schema_version="grid-plan-epoch/v2",
        configuration=Configuration("BTC", "USDT", ex("98", "quote_quantity")),
        decision=AdaptationDecision(AdaptationState.RANGE_NORMAL, True),
        plan=Plan(
            None,
            (
                Rung(0, "BUY", ex("98", "price"), ex("99", "price")),
                Rung(1, "INACTIVE", ex("100", "price"), ex("101", "price")),
                Rung(2, "SELL", ex("102", "price"), ex("103", "price")),
            ),
            (
                Obligation(0, "BUY", ex("1", "base_quantity"), ex("98", "quote_quantity")),
                Obligation(2, "SELL", ex("1", "base_quantity"), ex("98", "quote_quantity")),
            ),
        ),
        venue_rules=Rules(
            "sha256:" + "a" * 64,
            ex("0.01", "quantity_increment"),
            ex("0.01", "base_quantity"),
            ex("5", "quote_quantity"),
            10,
            0,
            ex("0.01", "price_increment"),
            ex("0.01", "price"),
            None,
            None,
            None,
        ),
    )


def cause(kind: DecisionKind, event: str, fill: str | None = None) -> DecisionCause:
    return DecisionCause(
        schema_version="decision-cause/v1",
        kind=kind,
        event_id=event,
        source_system="historical-provider",
        source_stream="run-1",
        source_sequence=1,
        generation_id="generation-1",
        fill_id=fill,
    )


def order(
    order_id: str,
    *,
    side: str,
    state: ManagedOrderState,
    rung: str,
    paired_rung: str,
    price: str,
    qty: str,
    lot: str,
    obligation: str | None = None,
) -> ManagedOrderRecord:
    return ManagedOrderRecord(
        order_id=order_id,
        grid_plan_epoch_id="epoch-1",
        rung_id=rung,
        side=side,
        state=state,
        base_asset="BTC",
        quote_asset="USDT",
        requested_base_quantity=Decimal(qty),
        fixed_quote_principal=Decimal("98"),
        paired_rung_id=paired_rung,
        paired_price=Decimal(price),
        venue_quantity_step=Decimal("0.01"),
        venue_minimum_quantity=Decimal("0.01"),
        lot_id=lot,
        paired_obligation_id=obligation,
        cumulative_base_quantity=Decimal(qty) if state is ManagedOrderState.FILLED else Decimal(0),
        cumulative_net_base_quantity=Decimal(qty)
        if state is ManagedOrderState.FILLED
        else Decimal(0),
    )


def request(allocation, kind, event, fill=None) -> OrderDecisionInput:
    return OrderDecisionInput(
        schema_version="order-decision-input/v1",
        run_id="run-1",
        allocation_id="allocation-1",
        epoch=epoch(),
        allocation=allocation,
        cause=cause(kind, event, fill),
        fee_policy_id="fee-policy/v1",
        initial_roles=("BUY", "SELL"),
    )


def normal_safety_evaluation():
    from test_epoch_transition import safety

    return safety()


def test_initial_exact_orders_use_side_prices_and_skip_inactive_activation_rung():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection,
        balances=(
            AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),
            AccountBalance("BTC", Account.INVENTORY, Decimal("1")),
        ),
        lots=(InventoryLot("seed-lot", "BTC", "epoch-1", Decimal("1"), Decimal("1")),),
    )
    result = decide_initial_orders(request(projection, DecisionKind.INITIAL, "initial-event"))
    assert result.refusal_reason is None
    assert [(item.side, item.rung_id, item.paired_rung_id) for item in result.intents] == [
        ("BUY", "rung:0", "rung:1"),
        ("SELL", "rung:2", "rung:1"),
    ]
    assert result.intents[0].price == ex("98", "price")
    assert result.intents[0].paired_price == ex("101", "price")
    assert result.intents[1].price == ex("103", "price")
    assert result.intents[1].paired_price == ex("100", "price")
    assert result.intents[1].lot_id == "seed-lot"
    reloaded = OrderDecision.from_payload(result.to_payload())
    assert reloaded == result
    assert reloaded.decision_id == result.decision_id
    assert (
        decide_initial_orders(
            request(projection, DecisionKind.INITIAL, "initial-event")
        ).to_payload()
        == reloaded.to_payload()
    )
    with pytest.raises(ValueError, match="unsupported order decision payload schema"):
        OrderDecision.from_payload({**result.to_payload(), "schema_version": "order-decision/v0"})
    with pytest.raises(ValueError, match="identity does not match"):
        OrderDecision.from_payload({**result.to_payload(), "decision_id": "sha256:" + "0" * 64})
    tampered_intent = result.intents[0].to_payload()
    tampered_intent["strategy_intent_id"] = "sha256:" + "0" * 64
    tampered = {**result.to_payload(), "intents": [tampered_intent, result.intents[1].to_payload()]}
    with pytest.raises(ValueError, match="intent identity does not match"):
        OrderDecision.from_payload(tampered)


def test_initial_buy_plan_skips_rung_reserved_by_prior_buy_pair():
    base_epoch = epoch()
    conflicting_epoch = replace(
        base_epoch,
        plan=Plan(
            None,
            (
                Rung(0, "BUY", ex("98", "price"), ex("99", "price")),
                Rung(1, "BUY", ex("99", "price"), ex("100", "price")),
                Rung(2, "SELL", ex("100", "price"), ex("101", "price")),
            ),
            (
                Obligation(0, "BUY", ex("1", "base_quantity"), ex("98", "quote_quantity")),
                Obligation(1, "BUY", ex("1", "base_quantity"), ex("98", "quote_quantity")),
            ),
        ),
    )
    projection = replace(
        AllocationProjection.initial("run-1", "allocation-1"),
        balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),),
    )
    req = replace(
        request(projection, DecisionKind.INITIAL, "conflicting-initial-buy-plan"),
        epoch=conflicting_epoch,
        initial_roles=("BUY",),
    )

    result = decide_initial_orders(req)

    assert result.refusal_reason is None
    assert [(item.side, item.rung_id, item.paired_rung_id) for item in result.intents] == [
        ("BUY", "rung:0", "rung:1"),
    ]


def test_v1_order_decision_identity_remains_byte_stable():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection,
        balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),),
    )
    req = replace(
        request(projection, DecisionKind.INITIAL, "golden-v1"),
        initial_roles=("BUY",),
    )
    decision = decide_initial_orders(req)
    assert (
        req.fingerprint == "sha256:80f1930830922989a2f4eec636d2f139c2026690681069c49ab8464e42ed690a"
    )
    assert (
        decision.decision_id
        == "sha256:f46de7b5c6da2195d1f52d79234a28d6573f1c4b8b2176612236bdb6741dbc1c"
    )
    assert (
        decision.intents[0].strategy_intent_id
        == "sha256:34521169c699738e6349408a728d5bffd8a47feff4dda0d94e33c5d06a1d9bcd"
    )


def test_v1_order_decision_retains_extended_allocation_evidence_and_v2_payload():
    allocation = AllocationProjection.initial("run-1", "allocation-1")
    base = request(allocation, DecisionKind.INITIAL, "ledger-evidence")
    at = DomainTime(datetime(2025, 1, 1, tzinfo=timezone.utc))
    identities = {base.fingerprint}
    for bar_index in (1, 2):
        extended = replace(allocation, fill_event_contexts=(("fill", bar_index, 1, at),))
        req = replace(base, allocation=extended)
        expected = content_identity(
            req.schema_version,
            {
                "schema_version": req.schema_version,
                "run_id": req.run_id,
                "allocation_id": req.allocation_id,
                "epoch": req.epoch,
                "allocation": extended,
                "cause": req.cause,
                "fee_policy_id": req.fee_policy_id,
                "initial_roles": req.initial_roles,
            },
        )
        assert req.fingerprint == expected
        identities.add(req.fingerprint)
    assert len(identities) == 3
    v2 = replace(
        base, schema_version="order-decision-input/v2", safety_evaluation=normal_safety_evaluation()
    )
    assert v2.fingerprint == content_identity(v2.schema_version, v2)


def test_buy_fill_then_sell_fill_emit_bound_paired_and_fixed_principal_replacement():
    base = AllocationProjection.initial("run-1", "allocation-1")
    origin = order(
        "buy-accepted",
        side="BUY",
        state=ManagedOrderState.FILLED,
        rung="rung:0",
        paired_rung="rung:1",
        price="101",
        qty="1",
        lot="lot-1",
    )
    pair_id = content_identity(
        "cumulative-pair-obligation/v1",
        {
            "run_id": "run-1",
            "allocation_id": "allocation-1",
            "origin_epoch_id": "epoch-1",
            "origin_rung_id": "rung:0",
            "origin_order_id": "buy-accepted",
        },
    )
    paired_order_id = content_identity(
        "cumulative-paired-order/v2",
        {"obligation_id": pair_id, "remaining_quantity": "0.99"},
    )
    obligation = PairObligation(
        obligation_id=pair_id,
        origin_order_id="buy-accepted",
        origin_epoch_id="epoch-1",
        origin_rung_id="rung:0",
        paired_rung_id="rung:1",
        paired_order_id=paired_order_id,
        lot_id="lot-1",
        base_asset="BTC",
        quote_asset="USDT",
        fixed_quote_principal=Decimal("98"),
        cumulative_net_base_quantity=Decimal("0.99"),
        paired_base_quantity=Decimal("0.99"),
        residual_base_quantity=Decimal("0"),
        cumulative_sold_base_quantity=Decimal("0"),
        acquisition_quote_quantity=Decimal("98"),
        proceeds_quote_quantity=Decimal("0"),
        attributable_fees=(("BTC", Decimal("0.01")),),
    )
    paired = order(
        paired_order_id,
        side="SELL",
        state=ManagedOrderState.ACTIVE,
        rung="rung:1",
        paired_rung="rung:0",
        price="101",
        qty="0.99",
        lot="lot-1",
        obligation=pair_id,
    )
    buy_fill = FillRecord(
        "buy-fill",
        "buy-accepted",
        "epoch-1",
        "BUY",
        "BTC",
        "USDT",
        Decimal("1"),
        Decimal("98"),
        "BTC",
        Decimal("0.01"),
        Decimal("0.99"),
        "lot-1",
        "epoch-1",
        ManagedOrderState.FILLED,
        None,
    )
    after_buy = replace(
        base, managed_orders=(origin, paired), fills=(buy_fill,), pair_obligations=(obligation,)
    )
    paired_decision = decide_fill_reaction(
        request(after_buy, DecisionKind.FILL, "buy-event", "buy-fill")
    )
    assert paired_decision.refusal_reason is None
    sell_intent = paired_decision.intents[0]
    assert (sell_intent.role, sell_intent.side, sell_intent.base_quantity.decimal) == (
        "paired_sell",
        "SELL",
        Decimal("0.99"),
    )
    assert sell_intent.origin_order_id == "buy-accepted"
    assert sell_intent.lot_id == "lot-1"
    assert sell_intent.paired_obligation_id == pair_id
    assert sell_intent.fee_asset == "BTC"
    assert sell_intent.fee_quantity == ex("0.01", "native_asset_quantity")
    assert sell_intent.net_base_quantity == ex("0.99", "base_quantity")

    reducing_only_request = replace(
        request(after_buy, DecisionKind.FILL, "buy-event", "buy-fill"),
        schema_version="order-decision-input/v2",
    )
    reducing_only_request = replace(
        reducing_only_request,
        safety_evaluation=normal_safety_evaluation(),
        epoch=replace(
            reducing_only_request.epoch,
            decision=replace(
                reducing_only_request.epoch.decision,
                permits_exposure_increasing_buy=False,
            ),
        ),
    )
    reducing_only_sell = decide_fill_reaction(reducing_only_request)
    assert reducing_only_sell.intents == ()
    assert reducing_only_sell.refusal_reason == "fill_decision_transition_evidence_required"

    sold_obligation = replace(
        obligation,
        cumulative_sold_base_quantity=Decimal("0.99"),
        proceeds_quote_quantity=Decimal("104"),
    )
    cycle_id = content_identity("completed-grid-cycle/v1", pair_id)
    replacement_id = content_identity("fixed-principal-replacement/v1", pair_id)
    cycle = CompletedCycle(
        cycle_id,
        pair_id,
        "epoch-1",
        "lot-1",
        Decimal("98"),
        Decimal("104"),
        (("BTC", Decimal("0.01")), ("USDT", Decimal("0.04"))),
        Decimal("5.96"),
        replacement_id,
        Decimal("98"),
    )
    replacement = order(
        replacement_id,
        side="BUY",
        state=ManagedOrderState.ACTIVE,
        rung="rung:0",
        paired_rung="rung:1",
        price="101",
        qty="1",
        lot="replacement-lot",
    )
    sell_fill = FillRecord(
        "sell-fill",
        paired_order_id,
        "epoch-1",
        "SELL",
        "BTC",
        "USDT",
        Decimal("0.99"),
        Decimal("104"),
        "USDT",
        Decimal("0.04"),
        Decimal("0.99"),
        "lot-1",
        "epoch-1",
        ManagedOrderState.FILLED,
        pair_id,
    )
    after_sell = replace(
        base,
        managed_orders=(origin, paired, replacement),
        fills=(buy_fill, sell_fill),
        pair_obligations=(sold_obligation,),
        completed_cycles=(cycle,),
    )
    replacement_decision = decide_fill_reaction(
        request(after_sell, DecisionKind.FILL, "sell-event", "sell-fill")
    )
    assert replacement_decision.refusal_reason is None
    intent = replacement_decision.intents[0]
    assert (
        intent.role,
        intent.side,
        intent.price.decimal,
        intent.fixed_quote_principal.decimal,
    ) == ("replacement_buy", "BUY", Decimal("98"), Decimal("98"))
    assert intent.cycle_id == cycle_id
    assert intent.lot_id == "replacement-lot"
    assert intent.fee_asset == "USDT"
    assert intent.fee_quantity == ex("0.04", "native_asset_quantity")
    eth_epoch = epoch()
    eth_epoch = replace(
        eth_epoch,
        configuration=Configuration("ETH", "USDT", ex("15", "quote_quantity")),
        plan=replace(
            eth_epoch.plan,
            rungs=(
                replace(eth_epoch.plan.rungs[0], buy_price=ex("1500", "price")),
                *eth_epoch.plan.rungs[1:],
            ),
        ),
        venue_rules=replace(
            eth_epoch.venue_rules,
            step_size=ex("0.001", "quantity_increment"),
            minimum_quantity=ex("0.001", "base_quantity"),
            minimum_notional=ex("10", "quote_quantity"),
        ),
    )
    eth_terms = dict(
        base_asset="ETH",
        fixed_quote_principal=Decimal("15"),
        paired_price=Decimal("1530"),
        requested_base_quantity=Decimal("0.010"),
    )
    first_execution = replace(
        sell_fill,
        fill_id="eth-first",
        base_asset="ETH",
        base_quantity=Decimal("0.009"),
        net_base_quantity=Decimal("0.009"),
        quote_quantity=Decimal("13.770"),
        fee_quantity=Decimal("0"),
        order_state=ManagedOrderState.PARTIALLY_FILLED,
    )
    terminal_execution = replace(
        first_execution,
        fill_id="eth-terminal",
        base_quantity=Decimal("0.001"),
        net_base_quantity=Decimal("0.001"),
        quote_quantity=Decimal("1.530"),
        order_state=ManagedOrderState.FILLED,
    )
    eth_projection = replace(
        after_sell,
        managed_orders=(
            replace(origin, **eth_terms),
            replace(paired, state=ManagedOrderState.FILLED, **eth_terms),
            replace(replacement, **eth_terms),
        ),
        pair_obligations=(
            replace(
                sold_obligation,
                base_asset="ETH",
                fixed_quote_principal=Decimal("15"),
                paired_base_quantity=Decimal("0.010"),
                cumulative_sold_base_quantity=Decimal("0.010"),
                cumulative_net_base_quantity=Decimal("0.010"),
                acquisition_quote_quantity=Decimal("15"),
                proceeds_quote_quantity=Decimal("15.30"),
            ),
        ),
        completed_cycles=(
            replace(
                cycle,
                fixed_quote_principal=Decimal("15"),
                acquisition_quote_quantity=Decimal("15"),
                proceeds_quote_quantity=Decimal("15.30"),
                realized_quote_result=Decimal("0.30"),
                attributable_fees=(),
            ),
        ),
        fills=(first_execution, terminal_execution),
    )
    eth_replacement = decide_fill_reaction(
        replace(
            request(eth_projection, DecisionKind.FILL, "eth-terminal-event", "eth-terminal"),
            epoch=eth_epoch,
        )
    )
    assert eth_replacement.refusal_reason is None
    assert eth_replacement.intents[0].base_quantity.decimal == Decimal("0.010")
    denied_replacement = decide_fill_reaction(
        replace(
            request(after_sell, DecisionKind.FILL, "sell-event", "sell-fill"),
            schema_version="order-decision-input/v2",
            safety_evaluation=normal_safety_evaluation(),
            epoch=replace(
                epoch(),
                decision=AdaptationDecision(AdaptationState.RANGE_NORMAL, False),
            ),
        )
    )
    assert denied_replacement.intents == ()
    assert denied_replacement.refusal_reason == "fill_decision_transition_evidence_required"


def test_partial_fill_and_bootstrap_fail_closed():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection, balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),)
    )
    bad_epoch = replace(epoch(), plan=replace(epoch().plan, bootstrap_obligation="bootstrap"))
    initial = request(projection, DecisionKind.INITIAL, "event")
    assert (
        decide_initial_orders(replace(initial, epoch=bad_epoch)).refusal_reason
        == "bootstrap_rung_provenance_unavailable"
    )

    partial = FillRecord(
        "partial",
        "order",
        "epoch-1",
        "BUY",
        "BTC",
        "USDT",
        Decimal("0.5"),
        Decimal("49"),
        "USDT",
        Decimal("0"),
        Decimal("0.5"),
        "lot",
        "epoch-1",
        ManagedOrderState.PARTIALLY_FILLED,
        None,
    )
    order_record = order(
        "order",
        side="BUY",
        state=ManagedOrderState.PARTIALLY_FILLED,
        rung="rung:0",
        paired_rung="rung:1",
        price="101",
        qty="1",
        lot="lot",
    )
    projection = replace(projection, fills=(partial,), managed_orders=(order_record,))
    result = decide_fill_reaction(
        request(projection, DecisionKind.FILL, "partial-event", "partial")
    )
    assert result.intents == ()
    assert result.refusal_reason == "partial_grid_fills_are_not_supported"


def test_long_only_initial_policy_is_explicit_and_intent_identity_ignores_generation():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection, balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),)
    )
    req = request(projection, DecisionKind.INITIAL, "stable-event")
    req = replace(req, initial_roles=("BUY",))
    first = decide_initial_orders(req)
    changed_generation = replace(
        req,
        cause=replace(req.cause, generation_id="reconnected-generation"),
    )
    second = decide_initial_orders(changed_generation)
    assert first.refusal_reason is None and second.refusal_reason is None
    assert tuple(intent.side for intent in first.intents) == ("BUY",)
    assert first.intents[0].strategy_intent_id == second.intents[0].strategy_intent_id
    assert first.decision_id != second.decision_id


def test_off_tick_initial_price_is_refused_by_exact_exchange_quantizer():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection, balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),)
    )
    req = request(projection, DecisionKind.INITIAL, "off-tick-event")
    rungs = (
        replace(req.epoch.plan.rungs[0], buy_price=ex("98.005", "price")),
    ) + req.epoch.plan.rungs[1:]
    off_tick_epoch = replace(req.epoch, plan=replace(req.epoch.plan, rungs=rungs))
    refused = decide_initial_orders(replace(req, epoch=off_tick_epoch, initial_roles=("BUY",)))
    assert refused.intents == ()
    assert refused.refusal_reason == "obligation_quantity_violates_venue_rules"


def test_unreconciled_prior_epoch_orders_block_initial_decisions():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection, balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),)
    )
    prior = replace(
        order(
            "old-order",
            side="BUY",
            state=ManagedOrderState.ACTIVE,
            rung="rung:0",
            paired_rung="rung:1",
            price="101",
            qty="1",
            lot="old-lot",
        ),
        grid_plan_epoch_id="previous-epoch",
    )
    projection = replace(projection, managed_orders=(prior,))
    result = decide_initial_orders(request(projection, DecisionKind.INITIAL, "new-epoch"))
    assert result.intents == ()
    assert result.refusal_reason == "prior_epoch_managed_orders_unreconciled"


def test_new_v2_epoch_is_explicitly_bound_and_prior_terminal_orders_need_transition_evidence():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection, balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),)
    )
    req = replace(request(projection, DecisionKind.INITIAL, "new-epoch"), initial_roles=("BUY",))
    first = decide_initial_orders(req)
    new_epoch = replace(req.epoch, epoch_id="epoch-2")
    second = decide_initial_orders(replace(req, epoch=new_epoch))
    assert first.refusal_reason is None and second.refusal_reason is None
    assert first.intents[0].epoch_id == "epoch-1"
    assert second.intents[0].epoch_id == "epoch-2"
    assert first.decision_id != second.decision_id
    assert first.intents[0].strategy_intent_id != second.intents[0].strategy_intent_id

    old_terminal = replace(
        order(
            "old-terminal",
            side="BUY",
            state=ManagedOrderState.FILLED,
            rung="rung:0",
            paired_rung="rung:1",
            price="101",
            qty="1",
            lot="old-lot",
        ),
        grid_plan_epoch_id="epoch-1",
    )
    transitioned_projection = replace(projection, managed_orders=(old_terminal,))
    replacement_epoch = replace(new_epoch, predecessor_epoch_id="epoch-1")
    result = decide_initial_orders(
        replace(
            request(transitioned_projection, DecisionKind.INITIAL, "new-epoch"),
            schema_version="order-decision-input/v2",
            epoch=replacement_epoch,
            initial_roles=("BUY",),
        )
    )
    assert result.intents == ()
    assert result.refusal_reason == "prior_epoch_transition_evidence_required"
    legacy = decide_initial_orders(
        replace(
            request(transitioned_projection, DecisionKind.INITIAL, "new-epoch"),
            epoch=replacement_epoch,
            initial_roles=("BUY",),
        )
    )
    assert legacy.refusal_reason is None
    assert legacy.intents[0].epoch_id == replacement_epoch.epoch_id


def test_real_epoch_transition_evidence_gates_new_epoch_placement():
    from test_epoch_transition import (
        BootstrapEvidence,
        TransitionCrashBoundary,
        evaluate_epoch_transition,
        facts as transition_facts,
    )

    activation_facts = transition_facts(
        bootstrap_evidence=BootstrapEvidence(
            schema_version="bootstrap-evidence/v1",
            complete=True,
            net_base_confirmed=ex("0.40040040", "base_quantity"),
            evidence_id="sha256:" + "b" * 64,
        ),
        activation_committed=True,
        restart_boundaries=(TransitionCrashBoundary.ACTIVATING, TransitionCrashBoundary.ACTIVE),
    )
    evidence = evaluate_epoch_transition(activation_facts)
    assert evidence.current_phase.value == "ACTIVE"
    assert evidence.proposed_epoch is not None
    assert evidence.replacement_activation is not None
    assert evidence.replacement_activation.ladder_placement_allowed

    prior_orders = tuple(
        order(
            old.order_id,
            side=old.side,
            state=ManagedOrderState[old.state.value],
            rung="rung:0" if old.side == "BUY" else "rung:2",
            paired_rung="rung:1",
            price="101",
            qty="1",
            lot=f"lot:{old.order_id}",
        )
        for old in evidence.old_orders
    )
    prior_orders = tuple(
        replace(item, grid_plan_epoch_id=evidence.active_epoch_id) for item in prior_orders
    )
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection,
        balances=(
            AccountBalance(
                evidence.proposed_epoch.configuration.quote_asset,
                Account.AVAILABLE,
                Decimal("100000"),
            ),
        ),
        managed_orders=prior_orders,
    )
    req = OrderDecisionInput(
        schema_version="order-decision-input/v2",
        run_id="run-1",
        allocation_id="allocation-1",
        epoch=evidence.proposed_epoch,
        allocation=projection,
        cause=cause(DecisionKind.INITIAL, "activated-epoch-event"),
        fee_policy_id="fee-policy/v1",
        initial_roles=("BUY",),
        transition_evaluation=evidence,
        safety_evaluation=activation_facts.safety,
    )
    accepted = decide_initial_orders(req)
    assert accepted.refusal_reason is None
    assert accepted.intents
    assert all(intent.epoch_id == evidence.proposed_epoch_id for intent in accepted.intents)

    pre_activation = evaluate_epoch_transition(
        transition_facts(
            bootstrap_evidence=BootstrapEvidence(
                schema_version="bootstrap-evidence/v1",
                complete=True,
                net_base_confirmed=ex("0.40040040", "base_quantity"),
                evidence_id="sha256:" + "c" * 64,
            ),
            activation_committed=False,
        )
    )
    refused = decide_initial_orders(
        replace(req, epoch=pre_activation.proposed_epoch, transition_evaluation=pre_activation)
    )
    assert refused.intents == ()
    assert refused.refusal_reason == "replacement_epoch_not_activated_for_placement"

    cancelling_facts = transition_facts(
        cancellation_submitted=True,
        reconciliation_complete=False,
    )
    cancelling_facts = replace(
        cancelling_facts,
        old_orders=(
            replace(
                cancelling_facts.old_orders[0],
                state=type(cancelling_facts.old_orders[0].state).OPEN,
                terminal_proven=False,
            ),
            *cancelling_facts.old_orders[1:],
        ),
    )
    cancelling = evaluate_epoch_transition(cancelling_facts)
    assert cancelling.current_phase.value == "CANCELLING"
    in_transition_epoch = replace(
        evidence.proposed_epoch,
        predecessor_epoch_id=cancelling.active_epoch_id,
    )
    cancelling_refusal = decide_initial_orders(
        replace(
            req,
            epoch=in_transition_epoch,
            transition_evaluation=cancelling,
        )
    )
    assert cancelling_refusal.intents == ()
    assert cancelling_refusal.refusal_reason is not None

    effective = replace(prior_orders[0], state=ManagedOrderState.ACTIVE)
    blocked_projection = replace(projection, managed_orders=(effective, *prior_orders[1:]))
    blocked = decide_initial_orders(replace(req, allocation=blocked_projection))
    assert blocked.intents == ()
    assert blocked.refusal_reason == "prior_epoch_managed_orders_unreconciled"


def test_adaptation_decision_blocks_exposure_increasing_initial_buys():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection, balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),)
    )
    req = request(projection, DecisionKind.INITIAL, "reduce-only")
    req = replace(
        req,
        schema_version="order-decision-input/v2",
        safety_evaluation=normal_safety_evaluation(),
    )
    reduce_only = replace(req.epoch.decision, permits_exposure_increasing_buy=False)
    result = decide_initial_orders(replace(req, epoch=replace(req.epoch, decision=reduce_only)))
    assert result.intents == ()
    assert result.refusal_reason == "adaptation_policy_blocks_exposure_increasing_buy"


def test_v2_safety_snapshot_blocks_frozen_or_mismatched_policy_state():
    from test_safety_posture import evaluate as evaluate_safety

    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection,
        balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),),
    )
    req = replace(
        request(projection, DecisionKind.INITIAL, "safety-check"),
        schema_version="order-decision-input/v2",
    )
    frozen = evaluate_safety(prior_global_stop_latched=True)
    blocked = decide_initial_orders(replace(req, safety_evaluation=frozen))
    assert blocked.intents == ()
    assert blocked.refusal_reason == "safety_policy_blocks_initial_placement"

    normal = normal_safety_evaluation()
    mismatched = replace(
        normal,
        lifecycle=replace(
            normal.lifecycle,
            adaptation_state=type(normal.lifecycle.adaptation_state).TREND_DOWN,
        ),
    )
    stale_policy = decide_initial_orders(replace(req, safety_evaluation=mismatched))
    assert stale_policy.intents == ()
    assert stale_policy.refusal_reason == "safety_adaptation_state_mismatch"


def test_real_transition_permissions_gate_pair_sell_and_replacement_buy():
    from test_epoch_transition import (
        ManagedOrderState as TransitionOrderState,
        evaluate_epoch_transition,
        facts as transition_facts,
    )
    from test_initial_epoch import derive as derive_epoch

    activation = derive_epoch()
    assert activation.epoch is not None
    canonical_epoch = activation.epoch
    transition_input = transition_facts()
    old_transition_order = replace(
        transition_input.old_orders[0],
        epoch_id=canonical_epoch.epoch_id,
        state=TransitionOrderState.OPEN,
        terminal_proven=False,
        outcome_unknown=False,
    )
    transition_input = replace(
        transition_input,
        active_epoch=canonical_epoch,
        venue_rules=canonical_epoch.venue_rules,
        old_orders=(old_transition_order,),
        late_fill_postings=(),
        reconciliation_complete=False,
    )
    transition = evaluate_epoch_transition(transition_input)
    assert transition.current_phase.value == "CANCELLING"
    assert transition.permissions.inventory_reduction_allowed
    assert not transition.permissions.replacement_allowed

    from gridlab.canonical.adaptation import AdaptationState as CanonicalAdaptationState

    downtrend_facts = transition_facts()
    downtrend_facts = replace(
        downtrend_facts,
        active_epoch=canonical_epoch,
        venue_rules=canonical_epoch.venue_rules,
        observation=replace(
            downtrend_facts.observation,
            trend=ExactDecimal.parse("-0.0200", kind="ratio"),
            volatility=ExactDecimal.parse("0.0100", kind="ratio"),
            confirmations=tuple(
                replace(item, state=CanonicalAdaptationState.TREND_DOWN)
                for item in downtrend_facts.observation.confirmations
            ),
        ),
        old_orders=(),
        late_fill_postings=(),
    )
    downtrend_evaluation = evaluate_epoch_transition(downtrend_facts)
    assert downtrend_evaluation.current_phase.value == "ACTIVE"
    assert downtrend_evaluation.refusal_reason == "downtrend_recovery_only"

    when = DomainTime(datetime(2025, 1, 1, tzinfo=timezone.utc))
    projection = AllocationProjection.initial("run-1", "allocation-1")

    def native(value):
        return ex(format(getattr(value, "decimal", value), "f"), "native_asset_quantity")

    def apply(batch):
        nonlocal projection
        projection = apply_posting_batch(projection, batch)

    apply(
        allocation_funding_batch(
            run_id="run-1",
            allocation_id="allocation-1",
            grid_plan_epoch_id=canonical_epoch.epoch_id,
            source_event_id="funding",
            event_time=when,
            processing_position=1,
            assets={canonical_epoch.configuration.quote_asset: ex("250", "native_asset_quantity")},
        )
    )
    rules = canonical_epoch.venue_rules
    obligation = next(item for item in canonical_epoch.plan.obligations if item.role == "BUY")
    paired_rung = canonical_epoch.plan.rungs[obligation.rung_index + 1]
    old_id = old_transition_order.order_id
    apply(
        managed_order_state_batch(
            run_id="run-1",
            allocation_id="allocation-1",
            grid_plan_epoch_id=canonical_epoch.epoch_id,
            source_event_id="old-order",
            event_time=when,
            processing_position=2,
            order_id=old_id,
            rung_id="rung:4",
            side="BUY",
            state=ManagedOrderState.ACTIVE,
            base_asset=canonical_epoch.configuration.base_asset,
            quote_asset=canonical_epoch.configuration.quote_asset,
            requested_base_quantity=ex("0.1", "native_asset_quantity"),
            fixed_quote_principal=native(canonical_epoch.configuration.fixed_quote_principal),
            paired_rung_id="rung:3",
            paired_price=native(canonical_epoch.plan.rungs[3].sell_price),
            venue_quantity_step=native(rules.step_size),
            venue_minimum_quantity=native(rules.minimum_quantity),
            lot_id="lot:old",
        )
    )
    lot_id = "lot:buy"
    origin_order_id = "buy:origin"
    apply(
        managed_order_state_batch(
            run_id="run-1",
            allocation_id="allocation-1",
            grid_plan_epoch_id=canonical_epoch.epoch_id,
            source_event_id="buy-order",
            event_time=when,
            processing_position=3,
            order_id=origin_order_id,
            rung_id=f"rung:{obligation.rung_index}",
            side="BUY",
            state=ManagedOrderState.ACTIVE,
            base_asset=canonical_epoch.configuration.base_asset,
            quote_asset=canonical_epoch.configuration.quote_asset,
            requested_base_quantity=native(obligation.base_quantity),
            fixed_quote_principal=native(obligation.fixed_quote_principal),
            paired_rung_id=f"rung:{paired_rung.index}",
            paired_price=native(paired_rung.sell_price),
            venue_quantity_step=native(rules.step_size),
            venue_minimum_quantity=native(rules.minimum_quantity),
            lot_id=lot_id,
        )
    )
    fill_qty = obligation.base_quantity
    apply(
        cumulative_grid_fill_batch(
            run_id="run-1",
            allocation_id="allocation-1",
            grid_plan_epoch_id=canonical_epoch.epoch_id,
            source_event_id="buy-fill-event",
            event_time=when,
            processing_position=4,
            side="BUY",
            base_asset=canonical_epoch.configuration.base_asset,
            quote_asset=canonical_epoch.configuration.quote_asset,
            base_quantity=native(fill_qty),
            quote_quantity=native(obligation.fixed_quote_principal),
            fee_asset=canonical_epoch.configuration.quote_asset,
            fee_quantity=ex("0", "native_asset_quantity"),
            order_id=origin_order_id,
            fill_id="buy-fill",
            lot_id=lot_id,
            origin_epoch_id=canonical_epoch.epoch_id,
            order_state=ManagedOrderState.FILLED,
        )
    )
    decision_input = OrderDecisionInput(
        schema_version="order-decision-input/v2",
        run_id="run-1",
        allocation_id="allocation-1",
        epoch=canonical_epoch,
        allocation=projection,
        cause=cause(DecisionKind.FILL, "buy-fill-event", "buy-fill"),
        fee_policy_id="fee-policy/v1",
        initial_roles=("BUY",),
        transition_evaluation=transition,
        safety_evaluation=transition_input.safety,
    )
    paired_sell = decide_fill_reaction(decision_input)
    assert paired_sell.refusal_reason is None
    assert paired_sell.intents[0].role == "paired_sell"

    stale_safety = replace(
        transition_input.safety,
        decision_time=DomainTime(transition.decision_time.value - timedelta(seconds=1)),
    )
    stale_safety_result = decide_fill_reaction(
        replace(decision_input, safety_evaluation=stale_safety)
    )
    assert stale_safety_result.intents == ()
    assert stale_safety_result.refusal_reason == "safety_transition_time_mismatch"

    downtrend_input = replace(
        decision_input,
        transition_evaluation=downtrend_evaluation,
        safety_evaluation=downtrend_facts.safety,
    )
    recovery_sell = decide_fill_reaction(downtrend_input)
    assert recovery_sell.refusal_reason is None
    assert recovery_sell.intents[0].role == "paired_sell"

    mismatch = decide_fill_reaction(
        replace(
            decision_input,
            epoch=replace(canonical_epoch, predecessor_epoch_id="different-predecessor"),
        )
    )
    assert mismatch.intents == ()
    assert mismatch.refusal_reason == "transition_evaluation_epoch_mismatch"

    sell_fill = FillRecord(
        "sell-fill",
        "sell-order",
        canonical_epoch.epoch_id,
        "SELL",
        canonical_epoch.configuration.base_asset,
        canonical_epoch.configuration.quote_asset,
        Decimal("0.1"),
        Decimal("10"),
        canonical_epoch.configuration.quote_asset,
        Decimal("0"),
        Decimal("0.1"),
        "sell-lot",
        canonical_epoch.epoch_id,
        ManagedOrderState.FILLED,
        "pair:id",
    )
    sell_order = replace(
        order(
            "sell-order",
            side="SELL",
            state=ManagedOrderState.FILLED,
            rung="rung:1",
            paired_rung="rung:0",
            price="101",
            qty="0.1",
            lot="sell-lot",
        ),
        grid_plan_epoch_id=canonical_epoch.epoch_id,
        base_asset=canonical_epoch.configuration.base_asset,
        quote_asset=canonical_epoch.configuration.quote_asset,
    )
    replacement_projection = replace(
        projection,
        managed_orders=projection.managed_orders + (sell_order,),
        fills=projection.fills + (sell_fill,),
    )
    denied_replacement = decide_fill_reaction(
        replace(
            decision_input,
            allocation=replacement_projection,
            cause=cause(DecisionKind.FILL, "sell-fill-event", "sell-fill"),
        )
    )
    assert denied_replacement.intents == ()
    assert denied_replacement.refusal_reason == "transition_blocks_exposure_increasing_replacement"
    downtrend_replacement = decide_fill_reaction(
        replace(
            downtrend_input,
            allocation=replacement_projection,
            cause=cause(DecisionKind.FILL, "sell-fill-event", "sell-fill"),
        )
    )
    assert downtrend_replacement.intents == ()
    assert (
        downtrend_replacement.refusal_reason == "adaptation_policy_blocks_exposure_increasing_buy"
    )


def test_decision_cause_does_not_infer_missing_source_identity():
    with pytest.raises(ValueError, match="requires source and event identities"):
        DecisionCause(
            schema_version="decision-cause/v1",
            kind=DecisionKind.INITIAL,
            event_id="event",
            source_system="",
            source_stream="stream",
            source_sequence=1,
            generation_id="generation",
        )


def test_real_allocation_reducer_supplies_v2_pair_and_replacement_order_facts():
    when = DomainTime(datetime(2025, 1, 1, tzinfo=timezone.utc))
    projection = AllocationProjection.initial("run-1", "allocation-1")

    def apply(batch):
        nonlocal projection
        projection = apply_posting_batch(projection, batch)

    apply(
        allocation_funding_batch(
            run_id="run-1",
            allocation_id="allocation-1",
            grid_plan_epoch_id="epoch-1",
            source_event_id="funding",
            event_time=when,
            processing_position=1,
            assets={"USDT": ex("500", "native_asset_quantity")},
        )
    )
    apply(
        managed_order_state_batch(
            run_id="run-1",
            allocation_id="allocation-1",
            grid_plan_epoch_id="epoch-1",
            source_event_id="buy-accepted-event",
            event_time=when,
            processing_position=2,
            order_id="buy-accepted",
            rung_id="rung:0",
            side="BUY",
            state=ManagedOrderState.ACTIVE,
            base_asset="BTC",
            quote_asset="USDT",
            requested_base_quantity=ex("1", "native_asset_quantity"),
            fixed_quote_principal=ex("98", "native_asset_quantity"),
            paired_rung_id="rung:1",
            paired_price=ex("101", "native_asset_quantity"),
            venue_quantity_step=ex("0.01", "native_asset_quantity"),
            venue_minimum_quantity=ex("0.01", "native_asset_quantity"),
            lot_id="lot-1",
        )
    )
    apply(
        cumulative_grid_fill_batch(
            run_id="run-1",
            allocation_id="allocation-1",
            grid_plan_epoch_id="epoch-1",
            source_event_id="buy-fill-event",
            event_time=when,
            processing_position=3,
            side="BUY",
            base_asset="BTC",
            quote_asset="USDT",
            base_quantity=ex("1", "native_asset_quantity"),
            quote_quantity=ex("98", "native_asset_quantity"),
            fee_asset="BTC",
            fee_quantity=ex("0.01", "native_asset_quantity"),
            order_id="buy-accepted",
            fill_id="buy-fill",
            lot_id="lot-1",
            origin_epoch_id="epoch-1",
            order_state=ManagedOrderState.FILLED,
        )
    )
    paired_decision = decide_fill_reaction(
        request(projection, DecisionKind.FILL, "buy-fill-event", "buy-fill")
    )
    assert paired_decision.refusal_reason is None
    obligation = projection.pair_obligations[0]
    assert obligation.paired_order_id.startswith("sha256:")
    assert paired_decision.intents[0].base_quantity.decimal == Decimal("0.99")

    apply(
        bind_paired_order_batch(
            run_id="run-1",
            allocation_id="allocation-1",
            grid_plan_epoch_id="epoch-1",
            source_event_id="sell-accepted-event",
            event_time=when,
            processing_position=4,
            obligation_id=obligation.obligation_id,
            accepted_order_id="sell-accepted",
            accepted_rung_id="rung:1",
            accepted_base_quantity=ex("0.99", "native_asset_quantity"),
            accepted_price=ex("101", "native_asset_quantity"),
        )
    )
    apply(
        cumulative_grid_fill_batch(
            run_id="run-1",
            allocation_id="allocation-1",
            grid_plan_epoch_id="epoch-1",
            source_event_id="sell-fill-event",
            event_time=when,
            processing_position=5,
            side="SELL",
            base_asset="BTC",
            quote_asset="USDT",
            base_quantity=ex("0.99", "native_asset_quantity"),
            quote_quantity=ex("104", "native_asset_quantity"),
            fee_asset="USDT",
            fee_quantity=ex("0.04", "native_asset_quantity"),
            order_id="sell-accepted",
            fill_id="sell-fill",
            lot_id="lot-1",
            origin_epoch_id="epoch-1",
            order_state=ManagedOrderState.FILLED,
            paired_obligation_id=obligation.obligation_id,
        )
    )
    replacement_decision = decide_fill_reaction(
        request(projection, DecisionKind.FILL, "sell-fill-event", "sell-fill")
    )
    assert replacement_decision.refusal_reason is None
    assert replacement_decision.intents[0].role == "replacement_buy"
    assert replacement_decision.intents[0].price == ex("98", "price")
