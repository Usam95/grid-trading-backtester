"""Build canonical adaptive observations from durable Engineering Paper candles.

This module adapts closed Binance candles to the existing canonical candle
simulation contract. It owns no strategy rules and makes no execution or
accounting decisions.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from gridlab.canonical.adaptation import AdaptationObservation, PriorDecisionEvidence
from gridlab.canonical.candle_simulation import build_observation_from_closed_candles
from gridlab.canonical.configuration import AdaptationPolicy
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.runtime.market_data import MarketKline

if TYPE_CHECKING:
    from gridlab.runtime.contracts import RuntimeIngressItem


# The current in-process Engineering Paper runtime supports the canonical
# 24-hour, one-minute adaptation window. Keep this capability bound here;
# canonical policies and historical simulation remain free to use longer
# windows, while a Paper run refuses unsupported resource requirements.
MAX_ENGINEERING_PAPER_ADAPTATION_WINDOW = timedelta(hours=24)


def build_paper_adaptation_observation(
    *,
    policy: AdaptationPolicy,
    candles: tuple[MarketKline, ...],
    symbol: str,
    generation_identity: str,
    decision_time: DomainTime,
    prior_decision: PriorDecisionEvidence | None = None,
    max_future_skew: timedelta = timedelta(0),
) -> AdaptationObservation:
    """Build an exact past-only observation from a complete closed-candle window.

    ``candles`` must come from the runtime's already admitted SQLite journal.
    This function validates the retained window and delegates all classification
    and observation math to the canonical candle simulation builder.
    """
    if type(policy) is not AdaptationPolicy:
        raise TypeError("Paper adaptation requires the canonical AdaptationPolicy")
    if not isinstance(decision_time, DomainTime):
        raise TypeError("Paper adaptation decision time must be a DomainTime")
    if type(symbol) is not str or not symbol:
        raise ValueError("Paper adaptation requires the run-bound market symbol")
    if type(generation_identity) is not str or not generation_identity.startswith("sha256:"):
        raise ValueError("Paper adaptation requires an exact market generation identity")
    if not isinstance(candles, tuple) or any(type(item) is not MarketKline for item in candles):
        raise TypeError("Paper adaptation requires a tuple of admitted MarketKline values")
    if not candles:
        raise ValueError("Paper adaptation candle history is empty")

    if any(item.symbol != symbol for item in candles):
        raise ValueError("Paper adaptation candle symbol differs from the run")
    if any(item.interval != "1m" for item in candles):
        raise ValueError("Paper adaptation accepts only the configured one-minute candles")
    sequences = tuple(item.candle_bar.sequence for item in candles)
    if sequences != tuple(sorted(set(sequences))):
        raise ValueError("Paper adaptation candle history must be uniquely ordered")

    interval = timedelta(minutes=1)
    expected_count = max(2, int(policy.observation_window / interval))
    if len(candles) < expected_count:
        raise ValueError("Paper adaptation candle history does not cover the policy window")
    window = candles[-expected_count:]
    window_sequences = tuple(item.candle_bar.sequence for item in window)
    if any(right != left + 1 for left, right in zip(window_sequences, window_sequences[1:])):
        raise ValueError("Paper adaptation candle sequence gap prevents a complete observation")
    if any(item.candle_bar.closed_at.value > decision_time.value for item in window):
        raise ValueError("Paper adaptation candle did not close before decision time")
    # Exchange stamps may lead the local receive clock by the configured skew.
    if any(item.event_time.value - item.received_time.value > max_future_skew for item in window):
        raise ValueError("Paper adaptation source event occurred after its receive time")
    if any(item.received_time.value > decision_time.value for item in window):
        raise ValueError("Paper adaptation candle was received after decision time")
    if prior_decision is not None:
        if type(prior_decision) is not PriorDecisionEvidence:
            raise TypeError("Paper adaptation prior decision evidence must be canonical")
        if prior_decision.decision_time.value > decision_time.value:
            raise ValueError("Paper adaptation prior decision follows the current decision time")

    source = EventSource(
        system="binance-public",
        stream=f"kline_1m:{generation_identity}",
    )
    observation = build_observation_from_closed_candles(
        policy=policy,
        candles=tuple(item.candle_bar for item in candles),
        decision_time=decision_time,
        source=source,
        prior_decision=prior_decision,
    )
    if observation.sequence_end - observation.sequence_start + 1 != observation.observed_count:
        raise ValueError("Paper adaptation canonical observation contains a candle sequence gap")
    return observation


def build_paper_adaptation_ingress_item(
    *,
    policy: AdaptationPolicy,
    candles: tuple[MarketKline, ...],
    symbol: str,
    generation_identity: str,
    decision_time: DomainTime,
    causation_event_id: str,
    prior_decision: PriorDecisionEvidence | None = None,
    bootstrap_history_identity: str | None = None,
    max_future_skew: timedelta = timedelta(0),
) -> RuntimeIngressItem:
    """Build a codec-ready adaptation ingress item from journaled closed candles.

    The caller supplies the identity of the admitted Kline event that triggered
    this evaluation. The adaptation observation remains the canonical payload;
    the event wrapper records its causal source and generation for the runtime
    journal and existing ingress codec.
    """
    if (
        type(causation_event_id) is not str
        or len(causation_event_id) != 71
        or not causation_event_id.startswith("sha256:")
        or any(character not in "0123456789abcdef" for character in causation_event_id[7:])
    ):
        raise ValueError("Paper adaptation ingress requires its admitted Kline event identity")

    observation = build_paper_adaptation_observation(
        policy=policy,
        candles=candles,
        symbol=symbol,
        generation_identity=generation_identity,
        decision_time=decision_time,
        prior_decision=prior_decision,
        max_future_skew=max_future_skew,
    )
    payload = {
        "generation_identity": generation_identity,
        "observation_id": observation.observation_id,
        "sequence_end": observation.sequence_end,
        "sequence_start": observation.sequence_start,
        "symbol": symbol,
        "window_end": observation.window_end.identity_payload(),
        "window_start": observation.window_start.identity_payload(),
    }
    if bootstrap_history_identity is not None:
        # Records that the window began in the REST history; the candles keep
        # their REST provenance and are not relabelled as live observations.
        payload["bootstrap_history_identity"] = bootstrap_history_identity
    event = CanonicalEvent.create(
        schema=observation.schema_version,
        source=observation.source,
        source_event_key=observation.observation_id,
        source_sequence=observation.sequence_end,
        event_time=observation.event_time,
        received_time=decision_time,
        correlation_id=observation.observation_id,
        causation_id=causation_event_id,
        payload=payload,
    )

    # Keep the runtime contract dependency local so the pure observation
    # builder can be reused without importing the runtime journal module.
    from gridlab.runtime.contracts import make_adaptation_ingress_item

    return make_adaptation_ingress_item(event, observation)
