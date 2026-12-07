from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.canonical.adaptation import PriorDecisionEvidence
from gridlab.canonical.events import DomainTime
from gridlab.runtime.market_data import MarketKline
from gridlab.runtime.paper_adaptation import build_paper_adaptation_observation
from test_ticket21_online_runtime import runtime_seed


_GENERATION = "sha256:" + "a" * 64
_START = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def _policy():
    policy = runtime_seed().active_epoch.configuration.adaptation_policy
    return replace(
        policy,
        observation_window=timedelta(minutes=3),
        confirmation_count=2,
    )


def _kline(minute: int, close: str = "100") -> MarketKline:
    open_time = _START + timedelta(minutes=minute)
    open_ms = int(open_time.timestamp() * 1000)
    return MarketKline(
        schema_version="market-kline/v1",
        source_event_key=f"binance-spot:BTCEUR:kline:1m:{open_ms}",
        source_sequence=open_ms,
        symbol="BTCEUR",
        interval="1m",
        open_time_ms=open_ms,
        close_time_ms=open_ms + 59_999,
        event_time=DomainTime(open_time + timedelta(minutes=1)),
        received_time=DomainTime(open_time + timedelta(minutes=1, seconds=1)),
        open="100",
        high="101",
        low="99",
        close=close,
        volume="2",
    )


def test_closed_paper_kline_window_builds_canonical_past_only_observation() -> None:
    candles = tuple(_kline(index) for index in range(4))
    decision_time = DomainTime(_START + timedelta(minutes=4, seconds=2))

    observation = build_paper_adaptation_observation(
        policy=_policy(),
        candles=candles,
        symbol="BTCEUR",
        generation_identity=_GENERATION,
        decision_time=decision_time,
    )

    assert observation.complete
    assert observation.observed_count == observation.expected_count == 3
    assert observation.sequence_end - observation.sequence_start == 2
    assert observation.event_time == candles[-1].candle_bar.closed_at
    assert observation.source.system == "binance-public"
    assert _GENERATION in observation.source.stream


def test_paper_adaptation_observation_preserves_prior_decision_evidence() -> None:
    prior = PriorDecisionEvidence(
        state=runtime_seed().active_epoch.decision.state,
        decision_id="sha256:" + "b" * 64,
        decision_time=DomainTime(_START + timedelta(minutes=1)),
    )

    observation = build_paper_adaptation_observation(
        policy=_policy(),
        candles=tuple(_kline(index) for index in range(4)),
        symbol="BTCEUR",
        generation_identity=_GENERATION,
        decision_time=DomainTime(_START + timedelta(minutes=4, seconds=2)),
        prior_decision=prior,
    )

    assert observation.prior_decision == prior


@pytest.mark.parametrize(
    ("candles", "symbol", "generation", "expected"),
    [
        (tuple(_kline(index) for index in (0, 1, 3)), "BTCEUR", _GENERATION, "sequence gap"),
        (tuple(_kline(index) for index in range(4)), "ETHEUR", _GENERATION, "symbol"),
        (tuple(_kline(index) for index in range(4)), "BTCEUR", "", "generation"),
        (tuple(_kline(index) for index in range(2)), "BTCEUR", _GENERATION, "history"),
    ],
)
def test_paper_adaptation_window_fails_closed_for_invalid_source_or_coverage(
    candles, symbol, generation, expected
) -> None:
    with pytest.raises(ValueError, match=expected):
        build_paper_adaptation_observation(
            policy=_policy(),
            candles=candles,
            symbol=symbol,
            generation_identity=generation,
            decision_time=DomainTime(_START + timedelta(minutes=4, seconds=2)),
        )


def test_paper_adaptation_window_rejects_future_received_or_unclosed_candle() -> None:
    future = replace(
        _kline(3),
        received_time=DomainTime(_START + timedelta(minutes=5)),
    )
    with pytest.raises(ValueError, match="received after"):
        build_paper_adaptation_observation(
            policy=_policy(),
            candles=tuple(_kline(index) for index in range(3)) + (future,),
            symbol="BTCEUR",
            generation_identity=_GENERATION,
            decision_time=DomainTime(_START + timedelta(minutes=4, seconds=2)),
        )

    last = _kline(3)
    closes_at = last.candle_bar.closed_at.value
    unclosed = replace(
        last,
        event_time=DomainTime(closes_at - timedelta(milliseconds=2)),
        received_time=DomainTime(closes_at - timedelta(milliseconds=1)),
    )
    with pytest.raises(ValueError, match="did not close"):
        build_paper_adaptation_observation(
            policy=_policy(),
            candles=tuple(_kline(index) for index in range(3)) + (unclosed,),
            symbol="BTCEUR",
            generation_identity=_GENERATION,
            decision_time=DomainTime(closes_at - timedelta(microseconds=500)),
        )
