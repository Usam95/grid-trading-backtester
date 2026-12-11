from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from decimal import Decimal

import pytest

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    allocation_funding_batch,
    apply_posting_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.paper import (
    PaperExecutionState,
    PaperOrderRequest,
    PaperSimulationEngine,
)
from gridlab.runtime.paper_economics import accepted_order_posting
from gridlab.runtime.paper_fill_economics import paper_fill_batch
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_snapshot_codec import encode_snapshot
from test_ticket108_paper_economics import _accepted
from test_ticket108_paper_mode_adapter import _command as _profiled_command, _profile_for
from test_ticket108_paper_exact import _aggregate_record


def _prepared():
    policy = EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.01"),
        fee_asset="BTC",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("1"),
        queue_ahead=Decimal("0"),
        max_open_orders=10,
        initial_roles=("BUY",),
    )
    profile = _profile_for(policy)
    command = _profiled_command(profile)
    accepted = _accepted(command)
    context = command.online_order_intent.run_context
    funded = apply_posting_batch(
        AllocationProjection.initial(context.run_id, context.allocation_id),
        allocation_funding_batch(
            run_id=context.run_id,
            allocation_id=context.allocation_id,
            grid_plan_epoch_id=command.active_epoch_id,
            source_event_id="sha256:funding-event",
            event_time=accepted.accepted_at,
            processing_position=1,
            assets={
                context.base_asset: ExactDecimal.parse("0.5", kind="native_asset_quantity"),
                context.quote_asset: ExactDecimal.parse("200", kind="native_asset_quantity"),
            },
            inventory_assets=frozenset({context.base_asset}),
        ),
    )
    market = _aggregate_record(
        price="2",
        quantity="10",
        policy_identity=profile.market_data_policy_identity,
    )
    trade = market.observation.aggregate_trade
    source_row = json.dumps(
        {
            "a": trade.aggregate_id,
            "p": trade.price,
            "q": trade.quantity,
            "f": trade.first_trade_id,
            "l": trade.last_trade_id,
            "T": int(trade.trade_time.value.timestamp() * 1000),
            "m": trade.buyer_is_maker,
            "M": trade.is_best_match,
        },
        separators=(",", ":"),
    )
    market = replace(
        market,
        observation=replace(
            market.observation,
            source_row_payload=source_row,
            source_row_payload_sha256=hashlib.sha256(source_row.encode("utf-8")).hexdigest(),
        ),
    )
    engine = PaperSimulationEngine(
        participation_cap=Decimal("1"),
        initial_base=Decimal("0.5"),
        initial_quote=Decimal("200"),
        execution_profile="ENGINEERING_PAPER",
        fee_rate=policy.fee_rate,
        fee_asset=policy.fee_asset,
        base_asset=policy.base_asset,
        quote_asset=policy.quote_asset,
        market_data_policy_identity=market.policy_identity,
    )
    order = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id=command.managed_order_id,
            symbol=context.symbol,
            side=command.side,
            quantity=command.quantity.decimal,
            limit_price=command.price.decimal,
            submitted_at=accepted.accepted_at,
            queue_ahead=Decimal("0"),
            strategy_intent_id=command.strategy_intent_id,
            epoch_id=command.active_epoch_id,
            rung_id=command.online_order_intent.rung_id,
            paired_rung_id=command.online_order_intent.paired_rung_id,
        )
    )
    accepted = replace(accepted, venue_order_id=order.accepted_order_id)
    snapshot = engine.snapshot()
    snapshot_identity = json.loads(encode_snapshot(snapshot))["identity"]
    posted = accepted_order_posting(
        command=command,
        accepted=accepted,
        allocation=funded,
        policy=policy,
        processing_position=2,
        venue_minimum_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
    )
    allocation = apply_posting_batch(funded, posted.managed_order_batch)
    (fill,) = engine.process_market_event(market)
    assert fill.state is PaperExecutionState.FILLED
    return command, accepted, profile, policy, allocation, market, fill, snapshot, snapshot_identity


def _market_with_quantity(market, quantity: str):
    trade = replace(market.observation.aggregate_trade, quantity=quantity)
    source_row = json.loads(market.observation.source_row_payload)
    source_row["q"] = trade.quantity
    encoded_row = json.dumps(source_row, separators=(",", ":"))
    return replace(
        market,
        observation=replace(
            market.observation,
            aggregate_trade=trade,
            source_row_payload=encoded_row,
            source_row_payload_sha256=hashlib.sha256(encoded_row.encode("utf-8")).hexdigest(),
        ),
    )


def test_full_reconciled_paper_fill_builds_canonical_batch_with_exact_fee() -> None:
    command, accepted, profile, policy, allocation, market, fill, snapshot, snapshot_identity = (
        _prepared()
    )

    batch = paper_fill_batch(
        fill=fill,
        accepted=accepted,
        command=command,
        profile=profile,
        policy=policy,
        allocation=allocation,
        market=market,
        expected_generation_identity=market.generation.source_identity,
        prior_snapshot=snapshot,
        prior_snapshot_identity=snapshot_identity,
        processing_position=3,
    )

    evidence = batch.fill_evidence
    assert evidence is not None
    assert evidence.order_id == accepted.venue_order_id
    assert evidence.grid_plan_epoch_id == command.active_epoch_id
    assert evidence.base_quantity.decimal == accepted.accepted_base_quantity.decimal
    assert evidence.quote_quantity.decimal == fill.quantity * fill.price
    assert evidence.fee_asset == policy.base_asset
    assert evidence.fee_quantity.decimal == fill.quantity * policy.fee_rate
    posted = apply_posting_batch(allocation, batch)
    assert posted.balance(policy.base_asset, Account.INVENTORY) == (
        Decimal("0.5") + fill.quantity - fill.fee
    )
    assert posted.balance(policy.quote_asset, Account.AVAILABLE) == (
        Decimal("200") - fill.quantity * fill.price
    )
    assert posted.managed_order(accepted.venue_order_id).state.value == "FILLED"


@pytest.mark.parametrize(
    "change", ["partial", "fee", "trade", "policy", "profile", "generation", "snapshot_identity"]
)
def test_paper_fill_builder_fails_closed_on_economic_or_evidence_mismatch(change: str) -> None:
    command, accepted, profile, policy, allocation, market, fill, snapshot, snapshot_identity = (
        _prepared()
    )
    kwargs = {}
    if change == "partial":
        kwargs["fill"] = replace(fill, state=PaperExecutionState.PARTIALLY_FILLED)
    elif change == "fee":
        kwargs["fill"] = replace(fill, fee=fill.fee + Decimal("0.0001"))
    elif change == "trade":
        trade = replace(market.observation.aggregate_trade, price="3")
        source_row = json.loads(market.observation.source_row_payload)
        source_row["p"] = trade.price
        encoded_row = json.dumps(source_row, separators=(",", ":"))
        kwargs["market"] = replace(
            market,
            observation=replace(
                market.observation,
                aggregate_trade=trade,
                source_row_payload=encoded_row,
                source_row_payload_sha256=hashlib.sha256(encoded_row.encode("utf-8")).hexdigest(),
            ),
        )
        kwargs["fill"] = replace(fill, price=Decimal("3"))
    elif change == "policy":
        kwargs["market"] = replace(market, policy_identity="sha256:" + "5" * 64)
    elif change == "profile":
        profile = replace(profile, simulator_identity="sha256:foreign-simulator")
    elif change == "snapshot_identity":
        snapshot_identity = "sha256:" + "0" * 64
    else:
        kwargs["expected_generation_identity"] = "sha256:foreign-generation"

    expected_error = "did not trade through" if change == "trade" else None
    with pytest.raises(ValueError, match=expected_error):
        paper_fill_batch(
            fill=kwargs.get("fill", fill),
            accepted=accepted,
            command=command,
            profile=profile,
            policy=policy,
            allocation=allocation,
            market=kwargs.get("market", market),
            expected_generation_identity=kwargs.get(
                "expected_generation_identity", market.generation.source_identity
            ),
            prior_snapshot=snapshot,
            prior_snapshot_identity=snapshot_identity,
            processing_position=3,
        )


def test_paper_fill_builder_replays_queue_and_volume_before_posting_full_fill() -> None:
    command, accepted, profile, policy, allocation, market, fill, snapshot, snapshot_identity = (
        _prepared()
    )
    insufficient_market = _market_with_quantity(market, "0.01")
    reference = fill.evidence[0]
    trade = insufficient_market.observation.aggregate_trade
    reconciliation_id = content_identity(
        "paper-aggregate-trade-reconciliation-evidence/v1",
        {
            "policy_identity": insufficient_market.policy_identity,
            "generation_identity": insufficient_market.generation.source_identity,
            "request_identity": insufficient_market.observation.request_identity,
            "page_identity": insufficient_market.observation.page_identity,
            "aggregate_trade_identity": trade.normalized_content_identity,
        },
    )
    details = dict(reference.details)
    details["reconciliation_identity"] = reconciliation_id
    forged_reference = replace(
        reference,
        event_id=trade.source_event_key,
        source_event_key=trade.source_event_key,
        source_sequence=trade.aggregate_id,
        event_time=trade.trade_time,
        details=tuple(details.items()),
    )
    forged_fill = replace(
        fill,
        fill_id=content_identity(
            "paper-fill-record/v1",
            {"order_id": fill.order_id, "event": forged_reference.evidence_id},
        ),
        evidence=(forged_reference,),
    )

    with pytest.raises(ValueError, match="deterministically process"):
        paper_fill_batch(
            fill=forged_fill,
            accepted=accepted,
            command=command,
            profile=profile,
            policy=policy,
            allocation=allocation,
            market=insufficient_market,
            expected_generation_identity=market.generation.source_identity,
            prior_snapshot=snapshot,
            prior_snapshot_identity=snapshot_identity,
            processing_position=3,
        )
