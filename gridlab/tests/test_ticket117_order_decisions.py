from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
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
    plan: object
    venue_rules: object


def epoch() -> Epoch:
    return Epoch(
        epoch_id="epoch-1",
        schema_version="grid-plan-epoch/v2",
        configuration=Configuration("BTC", "USDT", ex("98", "quote_quantity")),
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
        venue_rules=Rules("sha256:" + "a" * 64, ex("0.01", "quantity_increment"),
                          ex("0.01", "base_quantity"), ex("5", "quote_quantity"), 10, 0,
                          ex("0.01", "price_increment"), ex("0.01", "price"), None, None, None),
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
    order_id: str, *, side: str, state: ManagedOrderState, rung: str,
    paired_rung: str, price: str, qty: str, lot: str, obligation: str | None = None,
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
        cumulative_net_base_quantity=Decimal(qty) if state is ManagedOrderState.FILLED else Decimal(0),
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


def test_initial_exact_orders_use_side_prices_and_skip_inactive_activation_rung():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(
        projection,
        balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),
                  AccountBalance("BTC", Account.INVENTORY, Decimal("1"))),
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
    assert decide_initial_orders(request(projection, DecisionKind.INITIAL, "initial-event")).to_payload() == reloaded.to_payload()
    with pytest.raises(ValueError, match="unsupported order decision payload schema"):
        OrderDecision.from_payload({**result.to_payload(), "schema_version": "order-decision/v0"})
    with pytest.raises(ValueError, match="identity does not match"):
        OrderDecision.from_payload({**result.to_payload(), "decision_id": "sha256:" + "0" * 64})
    tampered_intent = result.intents[0].to_payload()
    tampered_intent["strategy_intent_id"] = "sha256:" + "0" * 64
    tampered = {**result.to_payload(), "intents": [tampered_intent, result.intents[1].to_payload()]}
    with pytest.raises(ValueError, match="intent identity does not match"):
        OrderDecision.from_payload(tampered)


def test_buy_fill_then_sell_fill_emit_bound_paired_and_fixed_principal_replacement():
    base = AllocationProjection.initial("run-1", "allocation-1")
    origin = order("buy-accepted", side="BUY", state=ManagedOrderState.FILLED,
                   rung="rung:0", paired_rung="rung:1", price="101", qty="1", lot="lot-1")
    pair_id = content_identity("cumulative-pair-obligation/v1", {
        "run_id": "run-1", "allocation_id": "allocation-1", "origin_epoch_id": "epoch-1",
        "origin_rung_id": "rung:0", "origin_order_id": "buy-accepted",
    })
    paired_order_id = content_identity(
        "cumulative-paired-order/v2",
        {"obligation_id": pair_id, "remaining_quantity": "0.99"},
    )
    obligation = PairObligation(
        obligation_id=pair_id, origin_order_id="buy-accepted", origin_epoch_id="epoch-1",
        origin_rung_id="rung:0", paired_rung_id="rung:1", paired_order_id=paired_order_id,
        lot_id="lot-1", base_asset="BTC", quote_asset="USDT", fixed_quote_principal=Decimal("98"),
        cumulative_net_base_quantity=Decimal("0.99"), paired_base_quantity=Decimal("0.99"),
        residual_base_quantity=Decimal("0"), cumulative_sold_base_quantity=Decimal("0"),
        acquisition_quote_quantity=Decimal("98"), proceeds_quote_quantity=Decimal("0"),
        attributable_fees=(("BTC", Decimal("0.01")),),
    )
    paired = order(paired_order_id, side="SELL", state=ManagedOrderState.ACTIVE,
                   rung="rung:1", paired_rung="rung:0", price="101", qty="0.99",
                   lot="lot-1", obligation=pair_id)
    buy_fill = FillRecord(
        "buy-fill", "buy-accepted", "epoch-1", "BUY", "BTC", "USDT", Decimal("1"),
        Decimal("98"), "BTC", Decimal("0.01"), Decimal("0.99"), "lot-1", "epoch-1",
        ManagedOrderState.FILLED, None,
    )
    after_buy = replace(base, managed_orders=(origin, paired), fills=(buy_fill,),
                         pair_obligations=(obligation,))
    paired_decision = decide_fill_reaction(
        request(after_buy, DecisionKind.FILL, "buy-event", "buy-fill")
    )
    assert paired_decision.refusal_reason is None
    sell_intent = paired_decision.intents[0]
    assert (sell_intent.role, sell_intent.side, sell_intent.base_quantity.decimal) == (
        "paired_sell", "SELL", Decimal("0.99")
    )
    assert sell_intent.origin_order_id == "buy-accepted"
    assert sell_intent.lot_id == "lot-1"
    assert sell_intent.paired_obligation_id == pair_id
    assert sell_intent.fee_asset == "BTC"
    assert sell_intent.fee_quantity == ex("0.01", "native_asset_quantity")
    assert sell_intent.net_base_quantity == ex("0.99", "base_quantity")

    sold_obligation = replace(obligation, cumulative_sold_base_quantity=Decimal("0.99"),
                              proceeds_quote_quantity=Decimal("104"))
    cycle_id = content_identity("completed-grid-cycle/v1", pair_id)
    replacement_id = content_identity("fixed-principal-replacement/v1", pair_id)
    cycle = CompletedCycle(
        cycle_id, pair_id, "epoch-1", "lot-1", Decimal("98"), Decimal("104"),
        (("BTC", Decimal("0.01")), ("USDT", Decimal("0.04"))), Decimal("5.96"),
        replacement_id, Decimal("98"),
    )
    replacement = order(replacement_id, side="BUY", state=ManagedOrderState.ACTIVE,
                         rung="rung:0", paired_rung="rung:1", price="101", qty="1", lot="replacement-lot")
    sell_fill = FillRecord(
        "sell-fill", paired_order_id, "epoch-1", "SELL", "BTC", "USDT", Decimal("0.99"),
        Decimal("104"), "USDT", Decimal("0.04"), Decimal("0.99"), "lot-1", "epoch-1",
        ManagedOrderState.FILLED, pair_id,
    )
    after_sell = replace(base, managed_orders=(origin, paired, replacement),
                         fills=(buy_fill, sell_fill), pair_obligations=(sold_obligation,),
                         completed_cycles=(cycle,))
    replacement_decision = decide_fill_reaction(
        request(after_sell, DecisionKind.FILL, "sell-event", "sell-fill")
    )
    assert replacement_decision.refusal_reason is None
    intent = replacement_decision.intents[0]
    assert (intent.role, intent.side, intent.price.decimal, intent.fixed_quote_principal.decimal) == (
        "replacement_buy", "BUY", Decimal("98"), Decimal("98")
    )
    assert intent.cycle_id == cycle_id
    assert intent.lot_id == "replacement-lot"
    assert intent.fee_asset == "USDT"
    assert intent.fee_quantity == ex("0.04", "native_asset_quantity")


def test_partial_fill_and_bootstrap_fail_closed():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(projection, balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),))
    bad_epoch = replace(epoch(), plan=replace(epoch().plan, bootstrap_obligation="bootstrap"))
    initial = request(projection, DecisionKind.INITIAL, "event")
    assert decide_initial_orders(replace(initial, epoch=bad_epoch)).refusal_reason == "bootstrap_rung_provenance_unavailable"

    partial = FillRecord(
        "partial", "order", "epoch-1", "BUY", "BTC", "USDT", Decimal("0.5"),
        Decimal("49"), "USDT", Decimal("0"), Decimal("0.5"), "lot", "epoch-1",
        ManagedOrderState.PARTIALLY_FILLED, None,
    )
    order_record = order("order", side="BUY", state=ManagedOrderState.PARTIALLY_FILLED,
                         rung="rung:0", paired_rung="rung:1", price="101", qty="1", lot="lot")
    projection = replace(projection, fills=(partial,), managed_orders=(order_record,))
    result = decide_fill_reaction(request(projection, DecisionKind.FILL, "partial-event", "partial"))
    assert result.intents == ()
    assert result.refusal_reason == "partial_grid_fills_are_not_supported"


def test_long_only_initial_policy_is_explicit_and_intent_identity_ignores_generation():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(projection, balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),))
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
    projection = replace(projection, balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),))
    req = request(projection, DecisionKind.INITIAL, "off-tick-event")
    rungs = (replace(req.epoch.plan.rungs[0], buy_price=ex("98.005", "price")),) + req.epoch.plan.rungs[1:]
    off_tick_epoch = replace(req.epoch, plan=replace(req.epoch.plan, rungs=rungs))
    refused = decide_initial_orders(replace(req, epoch=off_tick_epoch, initial_roles=("BUY",)))
    assert refused.intents == ()
    assert refused.refusal_reason == "obligation_quantity_violates_venue_rules"


def test_unreconciled_prior_epoch_orders_block_initial_decisions():
    projection = AllocationProjection.initial("run-1", "allocation-1")
    projection = replace(projection, balances=(AccountBalance("USDT", Account.AVAILABLE, Decimal("500")),))
    prior = replace(
        order("old-order", side="BUY", state=ManagedOrderState.ACTIVE,
              rung="rung:0", paired_rung="rung:1", price="101", qty="1", lot="old-lot"),
        grid_plan_epoch_id="previous-epoch",
    )
    projection = replace(projection, managed_orders=(prior,))
    result = decide_initial_orders(request(projection, DecisionKind.INITIAL, "new-epoch"))
    assert result.intents == ()
    assert result.refusal_reason == "prior_epoch_managed_orders_unreconciled"


def test_real_allocation_reducer_supplies_v2_pair_and_replacement_order_facts():
    when = DomainTime(datetime(2025, 1, 1, tzinfo=timezone.utc))
    projection = AllocationProjection.initial("run-1", "allocation-1")

    def apply(batch):
        nonlocal projection
        projection = apply_posting_batch(projection, batch)

    apply(allocation_funding_batch(
        run_id="run-1", allocation_id="allocation-1", grid_plan_epoch_id="epoch-1",
        source_event_id="funding", event_time=when, processing_position=1,
        assets={"USDT": ex("500", "native_asset_quantity")},
    ))
    apply(managed_order_state_batch(
        run_id="run-1", allocation_id="allocation-1", grid_plan_epoch_id="epoch-1",
        source_event_id="buy-accepted-event", event_time=when, processing_position=2,
        order_id="buy-accepted", rung_id="rung:0", side="BUY", state=ManagedOrderState.ACTIVE,
        base_asset="BTC", quote_asset="USDT", requested_base_quantity=ex("1", "native_asset_quantity"),
        fixed_quote_principal=ex("98", "native_asset_quantity"), paired_rung_id="rung:1",
        paired_price=ex("101", "native_asset_quantity"), venue_quantity_step=ex("0.01", "native_asset_quantity"),
        venue_minimum_quantity=ex("0.01", "native_asset_quantity"), lot_id="lot-1",
    ))
    apply(cumulative_grid_fill_batch(
        run_id="run-1", allocation_id="allocation-1", grid_plan_epoch_id="epoch-1",
        source_event_id="buy-fill-event", event_time=when, processing_position=3,
        side="BUY", base_asset="BTC", quote_asset="USDT", base_quantity=ex("1", "native_asset_quantity"),
        quote_quantity=ex("98", "native_asset_quantity"), fee_asset="BTC",
        fee_quantity=ex("0.01", "native_asset_quantity"), order_id="buy-accepted", fill_id="buy-fill",
        lot_id="lot-1", origin_epoch_id="epoch-1", order_state=ManagedOrderState.FILLED,
    ))
    paired_decision = decide_fill_reaction(
        request(projection, DecisionKind.FILL, "buy-fill-event", "buy-fill")
    )
    assert paired_decision.refusal_reason is None
    obligation = projection.pair_obligations[0]
    assert obligation.paired_order_id.startswith("sha256:")
    assert paired_decision.intents[0].base_quantity.decimal == Decimal("0.99")

    apply(bind_paired_order_batch(
        run_id="run-1", allocation_id="allocation-1", grid_plan_epoch_id="epoch-1",
        source_event_id="sell-accepted-event", event_time=when, processing_position=4,
        obligation_id=obligation.obligation_id, accepted_order_id="sell-accepted",
        accepted_rung_id="rung:1", accepted_base_quantity=ex("0.99", "native_asset_quantity"),
        accepted_price=ex("101", "native_asset_quantity"),
    ))
    apply(cumulative_grid_fill_batch(
        run_id="run-1", allocation_id="allocation-1", grid_plan_epoch_id="epoch-1",
        source_event_id="sell-fill-event", event_time=when, processing_position=5,
        side="SELL", base_asset="BTC", quote_asset="USDT", base_quantity=ex("0.99", "native_asset_quantity"),
        quote_quantity=ex("104", "native_asset_quantity"), fee_asset="USDT",
        fee_quantity=ex("0.04", "native_asset_quantity"), order_id="sell-accepted", fill_id="sell-fill",
        lot_id="lot-1", origin_epoch_id="epoch-1", order_state=ManagedOrderState.FILLED,
        paired_obligation_id=obligation.obligation_id,
    ))
    replacement_decision = decide_fill_reaction(
        request(projection, DecisionKind.FILL, "sell-fill-event", "sell-fill")
    )
    assert replacement_decision.refusal_reason is None
    assert replacement_decision.intents[0].role == "replacement_buy"
    assert replacement_decision.intents[0].price == ex("98", "price")
