"""Pure, run-bound STRATEGY_INPUT freshness derivation for Paper market ingress.

This derives evidence from caller-supplied ingress items and receipts. Receipt
matching does not prove durable database commitment. Transactional runtime
lookup and verification are required before using this as authoritative safety
evidence. It also cannot establish that Binance or an upstream transport
delivered every source event.
"""

from __future__ import annotations

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import EvidenceClass, EvidenceCondition, FreshnessEvidence
from gridlab.runtime.binance_public import (
    BinanceAggregateTradeReconciliationPolicy,
)
from gridlab.runtime.engineering_profile import (
    EngineeringPaperProfile,
    EngineeringPaperRunIdentity,
)
from gridlab.runtime.contracts import (
    BackpressureConsequence,
    IngressAdmissionReceipt,
    IngressItemKind,
    RuntimeIngressItem,
)
from gridlab.runtime.market_data import DepthDerivedBBOObservation, MarketAggregateTrade


def derive_strategy_input_freshness(
    *,
    aggregate_item: RuntimeIngressItem,
    aggregate_receipt: IngressAdmissionReceipt,
    depth_item: RuntimeIngressItem,
    depth_receipt: IngressAdmissionReceipt,
    profile: EngineeringPaperProfile,
    run_identity: EngineeringPaperRunIdentity,
    policy: BinanceAggregateTradeReconciliationPolicy,
    decision_time: DomainTime,
) -> FreshnessEvidence:
    """Derive conservative freshness from two receipt-bound, run-bound inputs.

    `policy` must be the same typed policy used to configure the run. The profile
    binds its identity; the run identity binds its transport generation. A
    missing or mismatched identity is rejected instead of downgraded to healthy
    evidence. The result describes only the supplied observations, not proof of
    durable database commitment or complete upstream delivery. Receipts are
    caller-supplied; transactional runtime lookup and verification are required
    before using this as authoritative safety evidence.
    """
    if type(profile) is not EngineeringPaperProfile:
        raise TypeError("strategy freshness requires the bound Engineering Paper profile")
    if type(run_identity) is not EngineeringPaperRunIdentity:
        raise TypeError("strategy freshness requires the bound Engineering Paper run identity")
    if type(policy) is not BinanceAggregateTradeReconciliationPolicy:
        raise TypeError("strategy freshness requires the run's typed Binance policy")
    if not isinstance(decision_time, DomainTime):
        raise TypeError("strategy freshness decision time must be a domain time")
    policy_identity = policy.identity
    profile_identity = profile.profile_identity
    if profile.market_data_policy_identity != policy_identity:
        raise ValueError("Binance reconciliation policy does not match the run profile")
    if run_identity.profile_identity != profile_identity:
        raise ValueError("Engineering Paper run identity does not match its profile")

    aggregate, aggregate_item_id = _require_receipt_bound_item(aggregate_item, aggregate_receipt)
    depth, depth_item_id = _require_receipt_bound_item(depth_item, depth_receipt)
    if aggregate.kind is not IngressItemKind.MARKET_EVENT or not isinstance(
        aggregate.market_event, MarketAggregateTrade
    ):
        raise TypeError("strategy freshness requires receipt-bound aggregate-trade market ingress")
    if aggregate.aggregate_trade_observation is None:
        raise ValueError("aggregate-trade ingress is missing its REST reconciliation provenance")
    if depth.kind is not IngressItemKind.MARKET_EVENT or not isinstance(
        depth.market_event, DepthDerivedBBOObservation
    ):
        raise TypeError(
            "strategy freshness requires receipt-bound depth-derived BBO market ingress"
        )
    if aggregate.market_data_generation is None or depth.market_data_generation is None:
        raise ValueError("strategy freshness ingress is missing its market-data generation")
    generation = run_identity.market_data_generation_identity
    if (
        aggregate.market_data_generation.source_identity != generation
        or depth.market_data_generation.source_identity != generation
        or aggregate.source_generation_identity != depth.source_generation_identity
    ):
        raise ValueError("strategy freshness observations do not share the run generation")

    aggregate_record = aggregate.aggregate_trade_observation
    rest = aggregate_record.observation
    trade = rest.aggregate_trade
    bbo = depth.market_event
    if (
        aggregate_record.generation != aggregate.market_data_generation
        or aggregate_record.policy_identity != policy_identity
        or depth.event.payload.get("market_data_policy_identity") != policy_identity
        or aggregate.event.payload.get("market_data_policy_identity") != policy_identity
        or aggregate.event.event_time != trade.trade_time
        or aggregate.event.received_time != rest.response_received_at
        or trade.received_time != rest.response_received_at
        or aggregate.event.payload.get("trade_time") != trade.trade_time.identity_payload()
        or aggregate.event.payload.get("rest_response_received_at")
        != rest.response_received_at.identity_payload()
        or depth.event.event_time != bbo.event_time
        or depth.event.received_time != bbo.received_time
        or bbo.transport_generation_identity != generation
        or bbo.symbol != trade.symbol
    ):
        raise ValueError("strategy freshness source identity or timestamp provenance conflicts")

    receipt_times = (aggregate_receipt.committed_at, depth_receipt.committed_at)
    if (
        aggregate_receipt.committed_at.value < rest.response_received_at.value
        or depth_receipt.committed_at.value < bbo.received_time.value
    ):
        raise ValueError("ingress receipt timestamp predates its source observation")
    if any(item.value > decision_time.value for item in receipt_times):
        condition = EvidenceCondition.STALE
    elif _has_gap(aggregate_receipt, depth_receipt):
        condition = EvidenceCondition.GAPPED
    elif _is_stale(
        trade_time=trade.trade_time,
        response_time=rest.response_received_at,
        depth_event_time=bbo.event_time,
        depth_received_time=bbo.received_time,
        decision_time=decision_time,
        aggregate_depth_skew_limit=policy.max_aggregate_depth_event_skew_seconds,
        policy=policy,
        request_duration_seconds=rest.request_duration_seconds,
    ):
        condition = EvidenceCondition.STALE
    else:
        condition = EvidenceCondition.HEALTHY

    observed_at = min((trade.trade_time, bbo.event_time), key=lambda value: value.value)
    evidence_id = content_identity(
        "paper-strategy-input-freshness/v1",
        {
            "profile_identity": profile_identity,
            "run_identity": run_identity.identity,
            "policy_identity": policy_identity,
            "generation_identity": generation,
            "aggregate_item_id": aggregate_item_id,
            "aggregate_receipt_item_id": aggregate_receipt.item_id,
            "aggregate_ingress_sequence": aggregate_receipt.ingress_sequence,
            "depth_item_id": depth_item_id,
            "depth_receipt_item_id": depth_receipt.item_id,
            "depth_ingress_sequence": depth_receipt.ingress_sequence,
            "decision_time": decision_time,
            "condition": condition.value,
        },
    )
    return FreshnessEvidence(
        schema_version="freshness-evidence/v1",
        evidence_class=EvidenceClass.STRATEGY_INPUT,
        condition=condition,
        observed_at=observed_at,
        evidence_id=evidence_id,
    )


def _require_receipt_bound_item(
    item: RuntimeIngressItem,
    receipt: IngressAdmissionReceipt,
) -> tuple[RuntimeIngressItem, str]:
    if not isinstance(item, RuntimeIngressItem) or not isinstance(receipt, IngressAdmissionReceipt):
        raise TypeError("strategy freshness requires typed runtime ingress and admission receipt")
    if not receipt.admitted and not receipt.duplicate:
        raise ValueError("strategy freshness requires an admitted or duplicate ingress receipt")
    item_id = item.item_id
    if receipt.item_id != item_id or receipt.ingress_sequence is None:
        raise ValueError("ingress receipt does not identify the supplied market observation")
    return item, item_id


def _has_gap(
    aggregate_receipt: IngressAdmissionReceipt,
    depth_receipt: IngressAdmissionReceipt,
) -> bool:
    return any(
        receipt.backpressure.consequence
        in {BackpressureConsequence.DECLARE_GAP, BackpressureConsequence.FREEZE_RUNTIME}
        for receipt in (aggregate_receipt, depth_receipt)
    )


def _is_stale(
    *,
    trade_time: DomainTime,
    response_time: DomainTime,
    depth_event_time: DomainTime,
    depth_received_time: DomainTime,
    decision_time: DomainTime,
    aggregate_depth_skew_limit: float,
    policy: BinanceAggregateTradeReconciliationPolicy,
    request_duration_seconds: float,
) -> bool:
    def age(time: DomainTime) -> float:
        return (decision_time.value - time.value).total_seconds()

    response_trade_age = (response_time.value - trade_time.value).total_seconds()
    event_skew = abs((trade_time.value - depth_event_time.value).total_seconds())
    future = policy.max_exchange_future_skew_seconds
    return (
        age(trade_time) > policy.max_aggregate_event_age_seconds
        or age(response_time) > policy.max_last_reconciled_aggregate_age_seconds
        or age(depth_event_time) > policy.max_depth_event_age_seconds
        or age(depth_received_time) > policy.max_depth_receive_age_seconds
        or response_trade_age < -future
        or response_trade_age > policy.max_rest_latest_trade_age_seconds
        or request_duration_seconds > policy.max_rest_response_duration_seconds
        or event_skew > aggregate_depth_skew_limit
        or any(
            age(time) < -future
            for time in (trade_time, response_time, depth_event_time, depth_received_time)
        )
    )
