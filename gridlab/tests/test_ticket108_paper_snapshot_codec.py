from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.paper import (
    PaperBalanceRecord,
    PaperEvidenceKind,
    PaperEvidenceReference,
    PaperExecutionState,
    PaperFillRecord,
    PaperOrderRecord,
    PaperSimulationSnapshot,
    PaperSimulationState,
    PaperSimulationEngine,
)
from gridlab.runtime.paper_snapshot_codec import (
    PaperSnapshotCodecError,
    decode_snapshot,
    encode_snapshot,
)


def _snapshot() -> PaperSimulationSnapshot:
    occurred = DomainTime(datetime(2026, 12, 4, 9, 30, tzinfo=timezone.utc))
    rest_evidence = PaperEvidenceReference(
        schema_version="paper-evidence-reference/v2",
        kind=PaperEvidenceKind.TRADE,
        event_id="aggTrade:91:generation-2",
        source_event_key="binance-aggTrade:91",
        source_sequence=91,
        event_time=occurred,
        details=(("generation_id", "generation-2"), ("source", "REST_RECONCILIATION")),
    )
    order = PaperOrderRecord(
        schema_version="paper-order-record/v2",
        order_id="intent-order-1",
        execution_mode="PAPER_SIMULATED",
        symbol="ETHUSDT",
        side="BUY",
        quantity=Decimal("0.2500"),
        limit_price=Decimal("2000.10"),
        state=PaperExecutionState.FILLED,
        acknowledgements=(replace(rest_evidence, kind=PaperEvidenceKind.BBO),),
        fills=(rest_evidence,),
        accepted_order_id="sha256:" + "a" * 64,
        accepted_quantity=Decimal("0.2500"),
        accepted_price=Decimal("2000.10"),
        strategy_intent_id="sha256:" + "b" * 64,
        epoch_id="epoch-7",
        rung_id="rung-3",
        paired_rung_id="rung-4",
    )
    fill = PaperFillRecord(
        schema_version="paper-fill-record/v1",
        fill_id="paper-fill-1",
        order_id=order.order_id,
        execution_mode="PAPER_SIMULATED",
        quantity=Decimal("0.2500"),
        price=Decimal("2000.10"),
        fee=Decimal("0.50002500"),
        state=PaperExecutionState.FILLED,
        evidence=(rest_evidence,),
    )
    balance = PaperBalanceRecord(
        schema_version="paper-balance-record/v1",
        asset="ETH",
        execution_mode="PAPER_SIMULATED",
        available=Decimal("1.2500"),
        locked=Decimal("0"),
        event_time=occurred,
    )
    state = PaperSimulationState(
        schema_version="paper-simulation-state/v1",
        queue_ahead=Decimal("0.000"),
        liquidity_budget=Decimal("100"),
        participation_cap=Decimal("0.10"),
        base_holdings=Decimal("1.2500"),
        quote_holdings=Decimal("7500.000000"),
        orders=(order,),
        fills=(fill,),
        balances=(balance,),
        journal=("accepted:1", "fill:1"),
    )
    return PaperSimulationSnapshot(
        schema_version="paper-simulation-snapshot/v2",
        state=state,
        last_event_key="binance-aggTrade:91",
        last_source_sequence=91,
        execution_profile="ENGINEERING_PAPER",
        fee_rate=Decimal("0.001"),
        fee_asset="USDT",
        base_asset="ETH",
        quote_asset="USDT",
        market_data_policy_identity="sha256:" + "c" * 64,
        engineering_sequences_by_generation=(("generation-2", 91),),
        engineering_seen_aggregate_ids=("aggTrade:91:generation-2",),
    )


def test_snapshot_codec_round_trips_exact_accepted_order_and_rest_fill_evidence() -> None:
    snapshot = _snapshot()

    payload = encode_snapshot(snapshot)
    restored = decode_snapshot(payload)

    assert restored == snapshot
    assert encode_snapshot(restored) == payload
    assert restored.state.orders[0].accepted_order_id == snapshot.state.orders[0].accepted_order_id
    assert restored.state.orders[0].accepted_price == Decimal("2000.10")
    assert restored.state.fills[0].evidence[0].details == (
        ("generation_id", "generation-2"),
        ("source", "REST_RECONCILIATION"),
    )
    assert restored.state.fills[0].price.as_tuple() == Decimal("2000.10").as_tuple()
    assert PaperSimulationEngine.restore(restored).snapshot().state == snapshot.state


def test_snapshot_codec_rejects_legacy_paper_as_non_qualifying_evidence() -> None:
    legacy = replace(
        _snapshot(),
        schema_version="paper-simulation-snapshot/v1",
        execution_profile="PAPER_SIMULATED",
    )
    with pytest.raises(PaperSnapshotCodecError, match="Engineering Paper"):
        encode_snapshot(legacy)


@pytest.mark.parametrize("field", ["authority", "codec_version", "identity"])
def test_snapshot_codec_rejects_tampered_envelope(field: str) -> None:
    doc = json.loads(encode_snapshot(_snapshot()))
    if field == "identity":
        doc[field] = "sha256:" + "0" * 64
    elif field == "authority":
        doc[field] = "QUALIFYING"
    else:
        doc[field] = "paper-snapshot-codec/v999"

    with pytest.raises(PaperSnapshotCodecError):
        decode_snapshot(json.dumps(doc))


@pytest.mark.parametrize("mutation", ["missing", "unknown"])
def test_snapshot_codec_rejects_missing_or_unknown_record_fields(mutation: str) -> None:
    doc = json.loads(encode_snapshot(_snapshot()))
    record = doc["snapshot"]["fields"]
    if mutation == "missing":
        del record["last_source_sequence"]
    else:
        record["authority"] = "NON_QUALIFYING"
    # Recompute the envelope digest so the schema, rather than the digest, rejects it.
    from gridlab.runtime.paper_snapshot_codec import _identity

    body = {key: doc[key] for key in ("codec_version", "authority", "snapshot")}
    doc["identity"] = _identity(body)

    with pytest.raises(PaperSnapshotCodecError):
        decode_snapshot(json.dumps(doc))


def test_snapshot_codec_rejects_duplicate_json_fields() -> None:
    payload = encode_snapshot(_snapshot())
    duplicate = payload[:-1] + ',"authority":"NON_QUALIFYING"}'
    with pytest.raises(PaperSnapshotCodecError, match="duplicate JSON field"):
        decode_snapshot(duplicate)
