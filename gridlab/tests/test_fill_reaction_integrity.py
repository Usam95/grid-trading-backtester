"""Corrupt one reducer fact at a time and require a refusal without a command."""

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest
import test_testnet_terminal_partial_buy as partial
from test_ticket117_order_decisions import ex, request as decision_request

from gridlab.accounting.allocation import (
    AllocationProjection,
    ManagedOrderState,
    allocation_funding_batch,
    apply_posting_batch,
    bind_paired_order_batch,
    bind_replacement_order_batch,
    cumulative_grid_fill_batch,
    managed_order_state_batch,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.order_decisions import (
    DecisionKind,
    decide_fill_reaction,
    is_terminal_partial_buy,
)

campaign = partial.campaign


def _amount(value):
    return ex(value, "native_asset_quantity")


def _batch(position):
    return dict(
        run_id="run-1",
        allocation_id="allocation-1",
        grid_plan_epoch_id="epoch-1",
        source_event_id=f"event-{position}",
        processing_position=position,
        event_time=DomainTime(datetime(2025, 1, 1, tzinfo=timezone.utc)),
    )


@pytest.fixture(scope="module")
def cycle():
    state = AllocationProjection.initial("run-1", "allocation-1")
    state = apply_posting_batch(
        state, allocation_funding_batch(**_batch(1), assets={"USDT": _amount("500")})
    )
    terms = dict(base_asset="BTC", quote_asset="USDT", lot_id="lot-1")
    state = apply_posting_batch(
        state,
        managed_order_state_batch(
            **_batch(2),
            **terms,
            order_id="buy",
            side="BUY",
            rung_id="rung:0",
            state=ManagedOrderState.ACTIVE,
            requested_base_quantity=_amount("1"),
            fixed_quote_principal=_amount("98"),
            paired_rung_id="rung:1",
            paired_price=_amount("101"),
            venue_quantity_step=_amount("0.01"),
            venue_minimum_quantity=_amount("0.01"),
        ),
    )
    fill = dict(**terms, origin_epoch_id="epoch-1", order_state=ManagedOrderState.FILLED)
    acquired = apply_posting_batch(
        state,
        cumulative_grid_fill_batch(
            **_batch(3),
            **fill,
            side="BUY",
            order_id="buy",
            fill_id="buy-fill",
            base_quantity=_amount("1"),
            quote_quantity=_amount("98"),
            fee_asset="BTC",
            fee_quantity=_amount("0.01"),
        ),
    )
    (pair,) = acquired.pair_obligations
    bound = apply_posting_batch(
        acquired,
        bind_paired_order_batch(
            **_batch(4),
            obligation_id=pair.obligation_id,
            accepted_order_id="sell",
            accepted_rung_id="rung:1",
            accepted_base_quantity=_amount("0.99"),
            accepted_price=_amount("101"),
        ),
    )
    sold = apply_posting_batch(
        bound,
        cumulative_grid_fill_batch(
            **_batch(5),
            **fill,
            side="SELL",
            order_id="sell",
            fill_id="sell-fill",
            base_quantity=_amount("0.99"),
            quote_quantity=_amount("99.99"),
            fee_asset="USDT",
            fee_quantity=_amount("0.04"),
            paired_obligation_id=pair.obligation_id,
        ),
    )
    (sell,) = decide_fill_reaction(_input(acquired, "buy")).intents
    (buy,) = decide_fill_reaction(_input(sold, "sell")).intents
    assert sell.side == "SELL" and sell.base_quantity.decimal == Decimal("0.99")
    assert buy.side == "BUY" and buy.base_quantity.decimal == 1 and buy.price.decimal == 98
    return acquired, sold


def _input(state, side):
    return decision_request(
        state, DecisionKind.FILL, "event-3" if side == "buy" else "event-5", side + "-fill"
    )


def _refused(data, reason):
    result = decide_fill_reaction(data)
    assert not result.intents
    assert result.refusal_reason == reason


def _change(state, field, target, /, **updates):
    return replace(
        state,
        **{
            field: tuple(replace(x, **updates) if x == target else x for x in getattr(state, field))
        },
    )


@pytest.mark.parametrize(
    "side,record,updates,reason",
    [
        (
            "buy",
            "fill",
            dict(order_state=ManagedOrderState.CANCELLED),
            "fill_order_not_terminal_filled",
        ),
        ("buy", "fill", dict(order_id="unknown"), "origin_order_identity_missing_or_ambiguous"),
        ("buy", "fill", dict(grid_plan_epoch_id="old"), "fill_epoch_mismatch"),
        ("buy", "fill", dict(lot_id="other"), "fill_order_or_lot_mismatch"),
        ("buy", "fill", dict(base_asset="ETH"), "fill_asset_mismatch"),
        ("buy", "fill", dict(quote_asset="EUR"), "fill_asset_mismatch"),
        ("buy", "fill", dict(net_base_quantity=Decimal(0)), "fill_fee_or_net_base_invalid"),
        ("buy", "fill", dict(fee_quantity=Decimal("-1")), "fill_fee_or_net_base_invalid"),
        ("buy", "pair", dict(lot_id="other"), "buy_fill_pair_obligation_mismatch"),
        ("buy", "pair", dict(origin_epoch_id="other"), "buy_fill_order_terms_mismatch"),
        (
            "buy",
            "pair",
            dict(cumulative_sold_base_quantity=Decimal(".01")),
            "paired_order_identity_mismatch",
        ),
        ("buy", "exit", dict(state=ManagedOrderState.CANCELLED), "paired_sell_order_not_active"),
        ("buy", "exit", dict(lot_id="other"), "paired_sell_order_provenance_mismatch"),
        ("buy", "exit", dict(rung_id="rung:2"), "paired_sell_order_terms_mismatch"),
        (
            "buy",
            "exit",
            dict(requested_base_quantity=Decimal(".991")),
            "paired_sell_order_terms_mismatch",
        ),
        (
            "buy",
            "exit",
            dict(requested_base_quantity=Decimal("1")),
            "paired_sell_exceeds_net_acquired_base",
        ),
        ("sell", "fill", dict(paired_obligation_id=None), "sell_fill_pair_obligation_missing"),
        (
            "sell",
            "fill",
            dict(paired_obligation_id="unknown"),
            "sell_fill_pair_obligation_mismatch",
        ),
        ("sell", "exit", dict(paired_price=Decimal("101.001")), "sell_fill_order_terms_mismatch"),
        (
            "sell",
            "pair",
            dict(cumulative_sold_base_quantity=Decimal(".98")),
            "paired_sell_cycle_incomplete",
        ),
        ("sell", "cycle", dict(cycle_id="other"), "completed_cycle_identity_mismatch"),
        (
            "sell",
            "cycle",
            dict(replacement_order_id="other"),
            "replacement_order_identity_mismatch",
        ),
        (
            "sell",
            "replacement",
            dict(state=ManagedOrderState.SUPPRESSED),
            "replacement_buy_order_not_active",
        ),
        (
            "sell",
            "replacement",
            dict(rung_id="rung:2"),
            "replacement_buy_order_provenance_mismatch",
        ),
        (
            "sell",
            "replacement",
            dict(requested_base_quantity=Decimal("1.01")),
            "replacement_buy_order_terms_mismatch",
        ),
        (
            "sell",
            "replacement",
            dict(paired_price=Decimal("100")),
            "replacement_buy_order_terms_mismatch",
        ),
    ],
)
def test_inconsistent_fill_evidence_never_authorizes_order(cycle, side, record, updates, reason):
    state = cycle[side == "sell"]
    pair = state.pair_obligations[0]
    if record == "fill":
        field, target = "fills", next(f for f in state.fills if f.fill_id == side + "-fill")
    elif record == "pair":
        field, target = "pair_obligations", pair
    elif record == "cycle":
        field, target = "completed_cycles", state.completed_cycles[0]
    else:
        order_id = (
            pair.paired_order_id
            if record == "exit"
            else state.completed_cycles[0].replacement_order_id
        )
        field, target = "managed_orders", state.managed_order(order_id)
    _refused(_input(_change(state, field, target, **updates), side), reason)


def test_missing_or_ambiguous_provenance_blocks_recycling(cycle):
    acquired, sold = cycle
    _refused(
        decision_request(acquired, DecisionKind.INITIAL, "start"),
        "fill_decision_requires_fill_cause",
    )
    for copies in (0, 2):
        _refused(
            _input(replace(acquired, fills=acquired.fills * copies), "buy"),
            "fill_identity_missing_or_ambiguous",
        )
        _refused(
            _input(replace(sold, completed_cycles=sold.completed_cycles * copies), "sell"),
            "completed_cycle_identity_missing_or_ambiguous",
        )
        orders = (
            tuple(o for o in sold.managed_orders if o.order_id != "buy")
            + (sold.managed_order("buy"),) * copies
        )
        _refused(
            _input(replace(sold, managed_orders=orders), "sell"),
            "replacement_origin_order_missing_or_ambiguous",
        )


@pytest.mark.parametrize("rung", ["orphan", "rung:99", None])
def test_unknown_origin_price_blocks_both_sides(cycle, rung):
    for side, state, reason in zip(
        ("buy", "sell"),
        cycle,
        ("origin_buy_rung_price_unavailable", "replacement_buy_rung_price_unavailable"),
        strict=True,
    ):
        if rung is None:
            data = _input(state, side)
            plan = data.epoch.plan
            plan = replace(plan, rungs=(replace(plan.rungs[0], buy_price=None), *plan.rungs[1:]))
            data = replace(data, epoch=replace(data.epoch, plan=plan))
        else:
            pair = state.pair_obligations[0]
            key = "buy" if side == "buy" else state.completed_cycles[0].replacement_order_id
            changed = _change(state, "pair_obligations", pair, origin_rung_id=rung)
            data = _input(
                _change(changed, "managed_orders", state.managed_order(key), rung_id=rung), side
            )
        _refused(data, reason)


def test_repeated_fill_after_binding_cannot_place_a_second_order(cycle):
    acquired, sold = cycle
    pair = acquired.pair_obligations[0]
    completed = sold.completed_cycles[0]
    bound = apply_posting_batch(
        acquired,
        bind_paired_order_batch(
            **_batch(4),
            obligation_id=pair.obligation_id,
            accepted_order_id="accepted-exit",
            accepted_rung_id="rung:1",
            accepted_base_quantity=_amount("0.99"),
            accepted_price=_amount("101"),
        ),
    )
    _refused(_input(bound, "buy"), "paired_order_identity_mismatch")
    # A torn checkpoint still points at the virtual order despite the binding receipt.
    torn = replace(acquired, last_batch=bound.last_batch)
    _refused(_input(torn, "buy"), "paired_order_already_bound")
    replaced = apply_posting_batch(
        sold,
        bind_replacement_order_batch(
            **_batch(6),
            cycle_id=completed.cycle_id,
            accepted_order_id="accepted-replacement",
            accepted_rung_id="rung:0",
            accepted_base_quantity=_amount("1"),
            accepted_fixed_quote_principal=_amount("98"),
        ),
    )
    _refused(_input(replaced, "sell"), "replacement_order_identity_mismatch")
    torn = replace(sold, last_batch=replaced.last_batch)
    _refused(_input(torn, "sell"), "replacement_order_already_bound")


def test_partial_trade_replay_requires_each_execution_net_and_one_exit(campaign):
    data, _ = partial._cancel_partial(campaign, split=True)
    state = data.allocation
    first, second = state.fills
    pair = state.pair_obligations[0]
    exit_order = state.managed_order(pair.paired_order_id)
    assert is_terminal_partial_buy(state, first)
    for altered in (
        replace(state, fills=(first, first, second)),
        _change(state, "fills", second, net_base_quantity=second.base_quantity),
        _change(state, "fills", second, origin_epoch_id="prior"),
        _change(state, "managed_orders", exit_order, paired_price=exit_order.paired_price + 1),
        _change(state, "managed_orders", exit_order, cumulative_base_quantity=Decimal("0.01")),
    ):
        assert not is_terminal_partial_buy(altered, first)


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_virtual_order_id_is_never_an_idempotent_acceptance(cycle, side):
    acquired, sold = cycle
    pair = acquired.pair_obligations[0]
    completed = sold.completed_cycles[0]
    if side == "buy":
        state = acquired
        receipt = bind_paired_order_batch(
            **_batch(4),
            obligation_id=pair.obligation_id,
            accepted_order_id=pair.paired_order_id,
            accepted_rung_id="rung:1",
            accepted_base_quantity=_amount("0.99"),
            accepted_price=_amount("101"),
        )
    else:
        state = sold
        receipt = bind_replacement_order_batch(
            **_batch(6),
            cycle_id=completed.cycle_id,
            accepted_order_id=completed.replacement_order_id,
            accepted_rung_id="rung:0",
            accepted_base_quantity=_amount("1"),
            accepted_fixed_quote_principal=_amount("98"),
        )
    with pytest.raises(ValueError):
        apply_posting_batch(state, receipt)


@pytest.mark.parametrize("side", ["SELL", "BUY"])
def test_accepted_replay_rejects_changed_terms(cycle, side):
    acquired, sold = cycle
    if side == "SELL":
        state = acquired
        terms = dict(
            obligation_id=state.pair_obligations[0].obligation_id,
            accepted_order_id="accepted-sell",
            accepted_rung_id="rung:1",
            accepted_base_quantity=_amount("0.99"),
            accepted_price=_amount("101"),
        )
        build = bind_paired_order_batch
        position = 4
        price_change = dict(accepted_price=_amount("102"))
    else:
        state = sold
        terms = dict(
            cycle_id=state.completed_cycles[0].cycle_id,
            accepted_order_id="accepted-buy",
            accepted_rung_id="rung:0",
            accepted_base_quantity=_amount("1"),
            accepted_fixed_quote_principal=_amount("98"),
        )
        build = bind_replacement_order_batch
        position = 6
        price_change = dict(accepted_fixed_quote_principal=_amount("99"))
    evidence = build(**_batch(position), **terms)
    applied = apply_posting_batch(state, evidence)
    assert apply_posting_batch(applied, evidence) is applied
    for changed in (
        price_change,
        dict(accepted_rung_id="other"),
        dict(accepted_base_quantity=_amount("2")),
        dict(grid_plan_epoch_id="foreign"),
    ):
        with pytest.raises(ValueError):
            apply_posting_batch(applied, build(**(_batch(position + 1) | terms | changed)))


def test_fill_requires_current_epoch_and_explicit_reduction_permission(campaign):
    from gridlab.canonical.epoch_transition import TransitionPhase

    data, _ = partial._cancel_partial(campaign)
    assert decide_fill_reaction(data).intents
    transition = data.transition_evaluation
    _refused(
        replace(data, transition_evaluation=None), "fill_decision_transition_evidence_required"
    )
    for phase in (TransitionPhase.ACTIVE, TransitionPhase.CANCELLING):
        stale = replace(
            transition,
            current_phase=phase,
            active_epoch_id="foreign",
            proposed_epoch_id=None,
            proposed_epoch=None,
        )
        _refused(replace(data, transition_evaluation=stale), "transition_evaluation_epoch_mismatch")
    denied = replace(data.safety_evaluation, allowed_command_classes=())
    _refused(replace(data, safety_evaluation=denied), "safety_policy_blocks_inventory_reduction")


def test_frozen_adaptation_refuses_both_fill_reactions(cycle):
    from test_ticket117_order_decisions import AdaptationDecision, AdaptationState

    for state, side in zip(cycle, ("buy", "sell"), strict=True):
        data = _input(state, side)
        epoch = replace(data.epoch, decision=AdaptationDecision(AdaptationState.UNCERTAIN, False))
        _refused(
            replace(data, epoch=epoch, schema_version="order-decision-input/v2"),
            "adaptation_policy_frozen",
        )
