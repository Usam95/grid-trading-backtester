"""Order authorization, exact units and refusal integrity at the canonical boundary."""

from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal

import pytest
from test_epoch_transition import (
    BootstrapEvidence,
    TransitionCrashBoundary,
    evaluate_epoch_transition,
    facts,
)
from test_ticket108_order_decision_paper_v3 import _paper_safety, _request
from test_ticket117_order_decisions import (
    AdaptationState,
    Epoch,
    ex,
    normal_safety_evaluation,
    order,
    request,
)

from gridlab.accounting.allocation import (
    Account,
    AccountBalance,
    AllocationProjection,
    InventoryLot,
    ManagedOrderState,
)
from gridlab.canonical.epoch_transition import LateFillPosting, PaperEpochTransitionEvaluationV2
from gridlab.canonical.order_decisions import (
    DecisionKind,
    ExactOrderIntent,
    OrderDecision,
    decide_initial_orders,
    decide_reconciled_successor,
)


@pytest.fixture
def formal():
    allocation = replace(
        AllocationProjection.initial("run-1", "allocation-1"),
        balances=(
            AccountBalance("USDT", Account.AVAILABLE, Decimal("98")),
            AccountBalance("BTC", Account.INVENTORY, Decimal("1")),
        ),
        lots=(InventoryLot("seed-lot", "BTC", "epoch-1", Decimal("1"), Decimal("1")),),
    )
    return replace(
        request(allocation, DecisionKind.INITIAL, "initial-event"),
        schema_version="order-decision-input/v2",
        safety_evaluation=normal_safety_evaluation(),
    )


def refused(req, reason, producer=decide_initial_orders):
    result = producer(req)
    assert result.refusal_reason == reason
    assert result.intents == ()
    assert result.input_fingerprint == req.fingerprint
    assert OrderDecision.from_payload(result.to_payload()) == result


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schema_version": "unknown"}, "unsupported decision cause"),
        ({"source_sequence": -1}, "sequence"),
        ({"fill_id": "unexpected"}, "exactly one fill"),
        ({"kind": DecisionKind.FILL}, "exactly one fill"),
    ],
)
def test_cause_requires_consistent_event(formal, changes, message):
    with pytest.raises(ValueError, match=message):
        replace(formal.cause, **changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schema_version": "unknown"}, "unsupported order decision input"),
        ({"schema_version": "order-decision-input/v1"}, "cannot carry safety"),
        ({"fee_policy_id": ""}, "identities"),
        ({"run_id": "other"}, "projection identity"),
        ({"initial_roles": ()}, "supported initial"),
        ({"initial_roles": ("EXIT",)}, "supported initial"),
        ({"initial_roles": ("BUY", "BUY")}, "unique"),
    ],
)
def test_input_rejects_ambiguous_authority(formal, changes, message):
    with pytest.raises(ValueError, match=message):
        replace(formal, **changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schema_version": "unknown"}, "unsupported exact"),
        ({"side": "SHORT"}, "role or side"),
        ({"role": "disposal"}, "role or side"),
        ({"price": ex("0", "price")}, "prices"),
        ({"paired_price": ex("101", "quote_quantity")}, "prices"),
        ({"base_quantity": ex("1", "quote_quantity")}, "base quantity"),
        ({"fixed_quote_principal": ex("0", "quote_quantity")}, "principal"),
        ({"fee_asset": "BTC"}, "complete"),
    ],
)
def test_executable_intent_requires_exact_units(formal, changes, message):
    intent = decide_initial_orders(formal).intents[0]
    with pytest.raises(ValueError, match=message):
        replace(intent, **changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"fee_asset": ""}, "asset identity"),
        ({"fee_quantity": ex("1", "quote_quantity")}, "native asset"),
        ({"net_base_quantity": ex("0", "base_quantity")}, "positive base"),
    ],
)
def test_invalid_fee_evidence(formal, changes, message):
    intent = decide_initial_orders(formal).intents[0]
    provenance = {
        "fee_asset": "BTC",
        "fee_quantity": ex("0.01", "native_asset_quantity"),
        "net_base_quantity": ex("0.99", "base_quantity"),
    }
    with pytest.raises(ValueError, match=message):
        replace(intent, **(provenance | changes))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schema_version": "unknown"}, "unsupported order decision"),
        ({"profile_kind": "ENGINEERING_PAPER"}, "cannot carry Paper"),
        ({"schema_version": "order-decision/v2"}, "non-qualifying"),
        ({"refusal_reason": ""}, "cannot be empty"),
        ({"refusal_reason": "blocked"}, "cannot expose"),
    ],
)
def test_decision_cannot_mix_authorities_or_expose_refused_orders(formal, changes, message):
    decision = decide_initial_orders(formal)
    with pytest.raises(ValueError, match=message):
        replace(decision, **changes)


def test_exact_backing_permits_both_orders_and_strict_reload(formal):
    decision = decide_initial_orders(formal)
    assert [(i.side, i.lot_id) for i in decision.intents] == [("BUY", None), ("SELL", "seed-lot")]
    payload = decision.to_payload()
    assert OrderDecision.from_payload(payload) == decision
    with pytest.raises(ValueError, match="unknown fields"):
        OrderDecision.from_payload(payload | {"authority": "extra"})
    with pytest.raises(ValueError, match="unknown fields"):
        ExactOrderIntent.from_payload(payload["intents"][0] | {"override": True})
    with pytest.raises(ValueError, match="must be a list"):
        OrderDecision.from_payload(payload | {"intents": tuple(payload["intents"])})


def test_safety_and_adaptation_are_independent(formal):
    refused(replace(formal, safety_evaluation=None), "order_decision_safety_evaluation_required")
    safety = formal.safety_evaluation
    restricted = replace(formal, safety_evaluation=replace(safety, allowed_command_classes=()))
    refused(restricted, "safety_policy_blocks_exposure_increasing_buy")
    refused(
        replace(restricted, initial_roles=("SELL",)), "safety_policy_blocks_inventory_reduction"
    )
    decision = replace(formal.epoch.decision, permits_exposure_increasing_buy=False)
    blocked = replace(formal, epoch=replace(formal.epoch, decision=decision))
    refused(blocked, "adaptation_policy_blocks_exposure_increasing_buy")
    assert (
        decide_initial_orders(replace(blocked, initial_roles=("SELL",))).intents[0].side == "SELL"
    )
    uncertain = replace(
        blocked,
        epoch=replace(formal.epoch, decision=replace(decision, state=AdaptationState.UNCERTAIN)),
    )
    refused(uncertain, "safety_adaptation_state_mismatch")
    lifecycle = replace(safety.lifecycle, adaptation_state=AdaptationState.UNCERTAIN)
    refused(
        replace(uncertain, safety_evaluation=replace(safety, lifecycle=lifecycle)),
        "adaptation_policy_frozen",
    )


def with_plan(req, **changes):
    return replace(req, epoch=replace(req.epoch, plan=replace(req.epoch.plan, **changes)))


@pytest.mark.parametrize(
    ("index", "field", "reason"),
    [
        (0, "buy_price", "directional_buy_price_missing"),
        (1, "sell_price", "paired_sell_rung_unavailable"),
        (2, "sell_price", "directional_sell_price_missing"),
        (1, "buy_price", "paired_buy_rung_unavailable"),
    ],
)
def test_missing_directional_or_paired_price(formal, index, field, reason):
    rungs = list(formal.epoch.plan.rungs)
    rungs[index] = replace(rungs[index], **{field: None})
    refused(with_plan(formal, rungs=tuple(rungs)), reason)


def test_epoch_and_obligations_must_authorize_requested_orders(formal):
    refused(
        replace(formal, cause=replace(formal.cause, kind=DecisionKind.FILL, fill_id="fill")),
        "initial_decision_requires_initial_cause",
    )
    refused(
        replace(formal, epoch=replace(formal.epoch, schema_version="grid-plan-epoch/v1")),
        "unsupported_legacy_epoch",
    )
    refused(
        with_plan(formal, bootstrap_obligation="pending"), "bootstrap_rung_provenance_unavailable"
    )
    buy, sell = formal.epoch.plan.obligations
    refused(
        with_plan(formal, obligations=(replace(buy, role="SELL"), sell)),
        "epoch_obligation_configuration_mismatch",
    )
    refused(
        with_plan(formal, obligations=(buy, replace(sell, base_quantity=None))),
        "obligation_base_quantity_missing",
    )
    refused(
        with_plan(replace(formal, initial_roles=("SELL",)), obligations=(buy,)),
        "initial_policy_has_no_matching_epoch_obligations",
    )


def test_lot_and_inventory_must_both_back_sell(formal):
    allocation = formal.allocation
    (lot,) = allocation.lots
    for lots in ((), (lot, replace(lot, lot_id="second"))):
        refused(
            replace(formal, allocation=replace(allocation, lots=lots)),
            "initial_sell_inventory_lot_missing_or_ambiguous",
        )
    quote, base = allocation.balances
    refused(
        replace(formal, allocation=replace(allocation, balances=(quote,))),
        "initial_sell_backing_inventory_insufficient",
    )
    refused(
        replace(formal, allocation=replace(allocation, balances=(base,))),
        "initial_buy_quote_allocation_insufficient",
    )


@pytest.mark.parametrize(
    ("rung", "paired", "reason"),
    [
        (0, 1, "initial_rung_already_occupied"),
        (1, 2, "initial_paired_rung_already_occupied"),
        (2, 0, "initial_rung_reserved_by_existing_pair"),
    ],
)
def test_rungs_are_exclusive(formal, rung, paired, reason):
    existing = order(
        "existing",
        side="BUY",
        state=ManagedOrderState.ACTIVE,
        rung=f"rung:{rung}",
        paired_rung=f"rung:{paired}",
        price="101",
        qty="1",
        lot="lot:x",
    )
    refused(
        replace(
            formal,
            allocation=replace(formal.allocation, managed_orders=(existing,)),
            initial_roles=("BUY",),
        ),
        reason,
    )


def test_foreign_orders_consume_venue_capacity(formal):
    rules = replace(formal.epoch.venue_rules, max_open_orders=2, foreign_open_orders=1)
    limited = replace(formal, epoch=replace(formal.epoch, venue_rules=rules))
    refused(limited, "venue_open_order_limit_exceeded")
    assert len(decide_initial_orders(replace(limited, initial_roles=("BUY",))).intents) == 1


@pytest.fixture
def successor(formal):
    activation = facts(
        bootstrap_evidence=BootstrapEvidence(
            "bootstrap-evidence/v1", True, ex("0.40040040", "base_quantity"), "sha256:" + "b" * 64
        ),
        activation_committed=True,
        restart_boundaries=(TransitionCrashBoundary.ACTIVATING, TransitionCrashBoundary.ACTIVE),
    )
    transition = evaluate_epoch_transition(activation)
    prior = tuple(
        replace(
            order(
                old.order_id,
                side=old.side,
                state=ManagedOrderState[old.state.value],
                rung="rung:0" if old.side == "BUY" else "rung:2",
                paired_rung="rung:1",
                price="101",
                qty="1",
                lot=f"lot:{old.order_id}",
            ),
            grid_plan_epoch_id=transition.active_epoch_id,
        )
        for old in transition.old_orders
    )
    allocation = replace(
        formal.allocation,
        balances=(
            AccountBalance(
                transition.proposed_epoch.configuration.quote_asset,
                Account.AVAILABLE,
                Decimal("100000"),
            ),
        ),
        managed_orders=prior,
        lots=(),
    )
    return replace(
        formal,
        epoch=transition.proposed_epoch,
        allocation=allocation,
        initial_roles=("BUY",),
        transition_evaluation=transition,
        safety_evaluation=activation.safety,
    )


def test_transition_cannot_be_reused_across_authorities(formal, successor):
    transition = successor.transition_evaluation
    refused(
        replace(formal, transition_evaluation=transition),
        "transition_evidence_without_predecessor_epoch",
    )
    with pytest.raises(ValueError, match="cannot carry transition"):
        replace(successor, schema_version="order-decision-input/v1", safety_evaluation=None)
    safety = _paper_safety()
    paper = _request(safety)
    with pytest.raises(TypeError, match="EngineeringPaperSafetyEvaluationV1"):
        replace(paper, safety_evaluation=formal.safety_evaluation)
    with pytest.raises(TypeError, match="Paper-bound"):
        replace(paper, transition_evaluation=transition)
    bound = PaperEpochTransitionEvaluationV2(
        "engineering-paper-epoch-transition-evaluation/v2",
        transition,
        safety.paper_input_fingerprint,
        safety.fingerprint,
        transition.active_epoch_id,
    )
    with pytest.raises(TypeError, match="formal EpochTransitionEvaluation"):
        replace(successor, transition_evaluation=bound)
    for field in ("paper_input_fingerprint", "paper_safety_fingerprint"):
        with pytest.raises(ValueError, match="does not bind"):
            replace(paper, transition_evaluation=replace(bound, **{field: "sha256:" + "c" * 64}))
    refused(
        replace(
            paper,
            allocation=replace(
                paper.allocation, processing_position=paper.allocation.processing_position + 1
            ),
        ),
        "paper_execution_evidence_allocation_mismatch",
    )


def test_retired_orders_and_late_fills_must_reconcile(successor):
    assert decide_initial_orders(successor).intents
    allocation = successor.allocation
    refused(
        replace(successor, allocation=replace(allocation, managed_orders=())),
        "prior_epoch_orders_not_fully_reconciled",
    )
    first, *others = allocation.managed_orders
    changed = replace(first, state=ManagedOrderState.FILLED)
    refused(
        replace(successor, allocation=replace(allocation, managed_orders=(changed, *others))),
        "prior_epoch_order_state_mismatch",
    )
    transition = successor.transition_evaluation
    posting = LateFillPosting(
        "sha256:" + "1" * 64,
        first.order_id,
        transition.active_epoch_id,
        transition.proposed_epoch_id,
    )
    refused(
        replace(
            successor, transition_evaluation=replace(transition, late_fill_postings=(posting,))
        ),
        "prior_epoch_late_fill_identity_mismatch",
    )


def test_preservation_requires_matching_inventory_and_ownership(formal, successor):
    refused(formal, "successor_evidence_required", decide_reconciled_successor)
    transition = successor.transition_evaluation
    first, *others = transition.old_orders
    live = replace(first, state=type(first.state).OPEN, terminal_proven=False)
    refused(
        replace(successor, transition_evaluation=replace(transition, old_orders=(live, *others))),
        "successor_sell_ownership_unproven",
        decide_reconciled_successor,
    )
    refused(successor, "successor_inventory_mismatch", decide_reconciled_successor)


def test_stale_safety_cannot_authorize_the_current_epoch(formal):
    @dataclass(frozen=True)
    class ObservedEpoch(Epoch):
        observation: object = None

    epoch = ObservedEpoch(**vars(formal.epoch), observation=facts().active_epoch.observation)
    assert decide_initial_orders(replace(formal, epoch=epoch)).intents
    observation = epoch.observation.event_time
    stale = replace(observation, value=observation.value - timedelta(seconds=1))
    refused(
        replace(
            formal,
            epoch=epoch,
            initial_roles=("BUY",),
            safety_evaluation=replace(formal.safety_evaluation, decision_time=stale),
        ),
        "safety_evaluation_stale_for_epoch",
    )


def test_preserved_sell_requires_exact_remaining_reservation(successor):
    from test_restored_paired_sell import _initial_sell

    source = _initial_sell()
    transition = successor.transition_evaluation
    buy, sell = transition.old_orders
    live = replace(sell, state=type(sell.state).OPEN, terminal_proven=False)
    reserve = replace(
        source.reservations[-1], order_id=sell.order_id, grid_plan_epoch_id=sell.epoch_id
    )
    paired = replace(
        source.pair_obligations[0], paired_order_id=sell.order_id, origin_epoch_id=sell.epoch_id
    )
    working = replace(
        source.managed_orders[-1],
        order_id=sell.order_id,
        grid_plan_epoch_id=sell.epoch_id,
        quote_asset=successor.epoch.configuration.quote_asset,
    )
    basis = replace(transition.inventory_basis, quantity=ex(str(reserve.quantity), "base_quantity"))
    evidence = replace(transition, old_orders=(buy, live), inventory_basis=basis)
    allocation = replace(
        successor.allocation,
        managed_orders=(successor.allocation.managed_orders[0], working),
        pair_obligations=(paired,),
        reservations=(reserve,),
        lots=source.lots,
    )
    req = replace(successor, allocation=allocation, transition_evaluation=evidence)
    result = decide_reconciled_successor(req)
    assert result.refusal_reason is None
    assert result.intents and all(intent.side == "BUY" for intent in result.intents)
    short = replace(reserve, quantity=reserve.quantity - working.venue_quantity_step)
    refused(
        replace(req, allocation=replace(allocation, reservations=(short,))),
        "successor_sell_reservation_mismatch",
        decide_reconciled_successor,
    )
