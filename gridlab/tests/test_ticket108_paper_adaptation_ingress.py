from __future__ import annotations

from datetime import timedelta

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.isolated import (
    IngressItemKind,
    _decode_ingress_item,
    _encode_ingress_item,
)
from gridlab.runtime.paper_adaptation import build_paper_adaptation_ingress_item
from test_ticket108_paper_adaptation import (
    _GENERATION,
    _START,
    _kline,
    _policy,
)


def test_closed_kline_window_builds_codec_stable_canonical_adaptation_ingress() -> None:
    candles = tuple(_kline(index) for index in range(4))
    decision_time = DomainTime(_START + timedelta(minutes=4, seconds=2))
    source_event_id = "sha256:" + "c" * 64

    item = build_paper_adaptation_ingress_item(
        policy=_policy(),
        candles=candles,
        symbol="BTCEUR",
        generation_identity=_GENERATION,
        decision_time=decision_time,
        causation_event_id=source_event_id,
    )

    assert item.kind is IngressItemKind.ADAPTATION_OBSERVATION
    assert item.adaptation_observation is not None
    observation = item.adaptation_observation
    assert observation.complete
    assert observation.observed_count == observation.expected_count == 3
    assert observation.source.stream == f"kline_1m:{_GENERATION}"
    assert item.event.schema == observation.schema_version
    assert item.event.source == observation.source
    assert item.event.source_event_key == observation.observation_id
    assert item.event.source_sequence == observation.sequence_end
    assert item.event.event_time == observation.event_time
    assert item.event.received_time == decision_time
    assert item.event.causation_id == source_event_id
    assert item.event.payload == {
        "generation_identity": _GENERATION,
        "observation_id": observation.observation_id,
        "sequence_end": observation.sequence_end,
        "sequence_start": observation.sequence_start,
        "symbol": "BTCEUR",
        "window_end": observation.window_end.identity_payload(),
        "window_start": observation.window_start.identity_payload(),
    }

    restored = _decode_ingress_item(_encode_ingress_item(item))
    assert restored == item
    assert restored.item_id == observation.observation_id


def test_paper_adaptation_ingress_requires_an_admitted_cause_identity() -> None:
    with pytest.raises(ValueError, match="requires its admitted Kline event identity"):
        build_paper_adaptation_ingress_item(
            policy=_policy(),
            candles=tuple(_kline(index) for index in range(4)),
            symbol="BTCEUR",
            generation_identity=_GENERATION,
            decision_time=DomainTime(_START + timedelta(minutes=4, seconds=2)),
            causation_event_id="not-an-event-id",
        )
