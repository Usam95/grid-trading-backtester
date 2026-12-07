from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.accounting.allocation import (
    AllocationProjection,
    allocation_funding_batch,
    apply_posting_batch,
)
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import EvidenceCondition, EvidenceClass
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.market_data import DepthDerivedBBOObservation
from gridlab.runtime.binance_public import BinanceAggregateTradeReconciliationPolicy
from gridlab.runtime.paper_safety_inputs import (
    PaperLossBaselinesV1,
    PaperLiquidationCostPolicyV1,
    PaperMarketBindingV1,
    build_paper_valuation_loss_evidence,
)


AT = DomainTime(datetime(2025, 1, 2, 8, 1, tzinfo=timezone.utc))
RUN_ID = f"sha256:{'1' * 64}"
ALLOCATION_ID = f"sha256:{'2' * 64}"
EPOCH_ID = f"sha256:{'3' * 64}"
DEPTH_GENERATION_ID = f"sha256:{'5' * 64}"
TRANSPORT_GENERATION_ID = "binance-generation-17"


def _market_policy() -> BinanceAggregateTradeReconciliationPolicy:
    return BinanceAggregateTradeReconciliationPolicy(
        max_aggregate_event_age_seconds=3.0,
        max_websocket_receive_age_seconds=3.0,
        max_rest_response_duration_seconds=3.0,
        max_rest_latest_trade_age_seconds=3.0,
        max_last_reconciled_aggregate_age_seconds=3.0,
        reconciliation_deadline_seconds=5.0,
        max_depth_event_age_seconds=3.0,
        max_depth_receive_age_seconds=3.0,
        max_aggregate_depth_event_skew_seconds=1.0,
        max_exchange_future_skew_seconds=1.5,
        rest_poll_interval_seconds=1.0,
        rest_weight_budget_per_minute=240,
        max_pending_aggregate_events=256,
    )


POLICY_ID = _market_policy().identity


def _projection(*, base: str = "0.5", quote: str = "1000") -> AllocationProjection:
    initial = AllocationProjection.initial(RUN_ID, ALLOCATION_ID)
    batch = allocation_funding_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id=f"sha256:{'6' * 64}",
        event_time=AT,
        processing_position=1,
        assets={
            "BTC": ExactDecimal.parse(base, kind="native_asset_quantity"),
            "EUR": ExactDecimal.parse(quote, kind="native_asset_quantity"),
        },
        inventory_assets={"BTC"},
    )
    return apply_posting_batch(initial, batch)


def _binding() -> PaperMarketBindingV1:
    return PaperMarketBindingV1(
        schema_version="engineering-paper-market-binding/v1",
        symbol="BTCEUR",
        base_asset="BTC",
        quote_asset="EUR",
        market_policy_identity=POLICY_ID,
        market_generation_identity=TRANSPORT_GENERATION_ID,
        depth_generation_identity=DEPTH_GENERATION_ID,
    )


def _observation() -> DepthDerivedBBOObservation:
    update_id = 101
    return DepthDerivedBBOObservation(
        schema_version="market-depth-derived-bbo/v1",
        source_event_key=(f"binance-depth-derived-bbo:BTCEUR:{DEPTH_GENERATION_ID}:{update_id}"),
        source_sequence_scope=f"depth-derived:{DEPTH_GENERATION_ID}",
        source_sequence=update_id,
        symbol="BTCEUR",
        depth_generation_identity=DEPTH_GENERATION_ID,
        transport_generation_identity=TRANSPORT_GENERATION_ID,
        snapshot_identity=f"sha256:{'7' * 64}",
        snapshot_last_update_id=100,
        snapshot_limit=2,
        first_update_id=100,
        final_update_id=update_id,
        event_time=AT,
        received_time=DomainTime(AT.value + timedelta(milliseconds=100)),
        bid_price="99.00",
        bid_quantity="0.5",
        ask_price="101.00",
        ask_quantity="0.4",
        bid_coverage_bound="90.00",
        ask_coverage_bound="110.00",
        coverage_status="WITHIN_INITIAL_SNAPSHOT",
        derivation_rule_version="binance-depth-derived-bbo/v1",
        source_payload_identity="a" * 64,
    )


def _baselines() -> PaperLossBaselinesV1:
    return PaperLossBaselinesV1(
        schema_version="engineering-paper-loss-baselines/v1",
        initial_equity=ExactDecimal.parse("1050", kind="quote_quantity"),
        risk_day_baseline=ExactDecimal.parse("1040", kind="quote_quantity"),
        run_high_water_mark=ExactDecimal.parse("1060", kind="quote_quantity"),
        initial_equity_identity=content_identity("initial-equity", {"value": "1050"}),
        risk_day_baseline_identity=content_identity("risk-day", {"value": "1040"}),
        run_high_water_mark_identity=content_identity("high-water", {"value": "1060"}),
        prior_daily_loss_latched=False,
        prior_run_drawdown_latched=False,
        guardrail_recovery_approved=False,
        global_stop_latched=False,
    )


def _cost_policy() -> PaperLiquidationCostPolicyV1:
    return PaperLiquidationCostPolicyV1(
        schema_version="engineering-paper-liquidation-cost-policy/v1",
        fee_asset="EUR",
        quote_fee_rate=ExactDecimal.parse("0.001", kind="rate"),
        price_impact_rate=ExactDecimal.parse("0.002", kind="rate"),
        policy_identity=content_identity(
            "engineering-paper-liquidation-cost-policy/v1",
            {
                "fee_asset": "EUR",
                "quote_fee_rate": ExactDecimal.parse("0.001", kind="rate"),
                "price_impact_rate": ExactDecimal.parse("0.002", kind="rate"),
            },
        ),
    )


def _build(**overrides):
    values = {
        "allocation": _projection(),
        "expected_run_id": RUN_ID,
        "expected_allocation_id": ALLOCATION_ID,
        "market_binding": _binding(),
        "expected_market_policy_identity": POLICY_ID,
        "market_data_policy": _market_policy(),
        "observation": _observation(),
        "decision_time": DomainTime(AT.value + timedelta(seconds=1)),
        "maximum_age": timedelta(seconds=5),
        "loss_baselines": _baselines(),
        "liquidation_cost_policy": _cost_policy(),
    }
    values.update(overrides)
    return build_paper_valuation_loss_evidence(**values)


def test_builds_current_and_conservative_equity_from_exact_allocation_and_depth() -> None:
    evidence = _build()

    assert evidence.current_equity.amount == 1050
    assert (
        evidence.conservative_equity.amount
        == ExactDecimal.parse("1049.351599", kind="quote_quantity").decimal
    )
    assert evidence.loss_facts.initial_equity.decimal == 1050
    assert evidence.loss_facts.risk_day_baseline.decimal == 1040
    assert evidence.loss_facts.run_high_water_mark.decimal == 1060
    assert (
        evidence.loss_facts.conservative_liquidation_equity.decimal
        == ExactDecimal.parse("1049.351599", kind="quote_quantity").decimal
    )
    assert evidence.liquidation_cost_policy == _cost_policy()
    assert evidence.freshness.evidence_class is EvidenceClass.VALUATION
    assert evidence.freshness.condition is EvidenceCondition.HEALTHY
    assert evidence.depth_observation_identity == _observation().content_identity


@pytest.mark.parametrize(
    ("binding", "observation", "decision_time", "allocation", "message"),
    [
        (
            replace(_binding(), symbol="ETHEUR"),
            _observation(),
            DomainTime(AT.value + timedelta(seconds=1)),
            _projection(),
            "symbol",
        ),
        (
            replace(_binding(), market_generation_identity="binance-generation-18"),
            _observation(),
            DomainTime(AT.value + timedelta(seconds=1)),
            _projection(),
            "market generation",
        ),
        (
            replace(_binding(), market_policy_identity=f"sha256:{'a' * 64}"),
            _observation(),
            DomainTime(AT.value + timedelta(seconds=1)),
            _projection(),
            "market policy identity",
        ),
        (
            replace(
                _binding(),
                depth_generation_identity=f"sha256:{'8' * 64}",
            ),
            _observation(),
            DomainTime(AT.value + timedelta(seconds=1)),
            _projection(),
            "depth generation",
        ),
        (
            _binding(),
            _observation(),
            DomainTime(AT.value + timedelta(seconds=6)),
            _projection(),
            "stale",
        ),
        (
            _binding(),
            replace(
                _observation(),
                received_time=DomainTime(AT.value + timedelta(seconds=2)),
            ),
            DomainTime(AT.value + timedelta(seconds=1)),
            _projection(),
            "received after",
        ),
        (
            _binding(),
            replace(
                _observation(),
                event_time=DomainTime(AT.value + timedelta(milliseconds=1601)),
            ),
            DomainTime(AT.value + timedelta(seconds=2)),
            _projection(),
            "future skew",
        ),
        (
            _binding(),
            _observation(),
            DomainTime(AT.value + timedelta(seconds=1)),
            _projection(base="0.6"),
            "does not cover",
        ),
    ],
)
def test_rejects_mismatched_stale_or_uncovered_inputs(
    binding: PaperMarketBindingV1,
    observation: DepthDerivedBBOObservation,
    decision_time: DomainTime,
    allocation: AllocationProjection,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        _build(
            market_binding=binding,
            observation=observation,
            decision_time=decision_time,
            allocation=allocation,
        )


def test_rejects_allocation_asset_without_source_bound_valuation() -> None:
    initial = AllocationProjection.initial(RUN_ID, ALLOCATION_ID)
    batch = allocation_funding_batch(
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        grid_plan_epoch_id=EPOCH_ID,
        source_event_id=f"sha256:{'9' * 64}",
        event_time=AT,
        processing_position=1,
        assets={
            "BTC": ExactDecimal.parse("0.5", kind="native_asset_quantity"),
            "EUR": ExactDecimal.parse("1000", kind="native_asset_quantity"),
            "BNB": ExactDecimal.parse("0.01", kind="native_asset_quantity"),
        },
        inventory_assets={"BTC"},
    )
    projection = apply_posting_batch(initial, batch)

    with pytest.raises(ValueError, match="unvalued allocation assets: BNB"):
        _build(allocation=projection)


def test_accepts_exchange_event_ahead_of_local_receipt_within_bound() -> None:
    observation = replace(
        _observation(),
        event_time=DomainTime(AT.value + timedelta(milliseconds=500)),
        received_time=DomainTime(AT.value + timedelta(milliseconds=100)),
    )

    evidence = _build(
        observation=observation,
        decision_time=DomainTime(AT.value + timedelta(milliseconds=800)),
    )

    assert evidence.observed_at == observation.event_time
    assert evidence.received_at == observation.received_time


def test_rejects_market_policy_that_does_not_match_the_run_binding() -> None:
    policy = replace(_market_policy(), max_exchange_future_skew_seconds=0.25)

    with pytest.raises(ValueError, match="market policy identity"):
        _build(market_data_policy=policy)


def test_rejects_allocation_from_another_persisted_run_binding() -> None:
    with pytest.raises(ValueError, match="persisted run binding"):
        _build(expected_run_id=f"sha256:{'a' * 64}")
