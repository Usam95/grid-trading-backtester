from __future__ import annotations

from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
import hashlib
import json

import pytest

from gridlab.accounting.allocation import Account
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_public import BinanceGenerationStarted
from gridlab.runtime.isolated import RuntimeCrashBoundary, RuntimePhase, SQLiteModeIsolatedRuntime
from gridlab.runtime.paper import PaperExecutionState, PaperModeAdapter
from gridlab.runtime.paper_store import EngineeringPaperSnapshotStore, PaperSnapshotStoreError

from test_ticket108_aggregate_trade_provenance_ingress import _record
from test_ticket108_paper_accepted_order_atomic import AT, _setup


UTC = timezone.utc


def _full_fill_record(*, policy_identity: str, generation_identity: str, quantity: str = "100"):
    record = _record()
    generation = replace(record.generation, source_identity=generation_identity)
    trade = replace(
        record.observation.aggregate_trade,
        price="2",
        quantity=quantity,
    )
    source_row = {
        "a": trade.aggregate_id,
        "p": trade.price,
        "q": trade.quantity,
        "f": trade.first_trade_id,
        "l": trade.last_trade_id,
        "T": int(trade.trade_time.value.timestamp() * 1000),
        "m": trade.buyer_is_maker,
        "M": trade.is_best_match,
    }
    row_payload = json.dumps(source_row, separators=(",", ":"))
    page_payload = json.dumps([source_row], separators=(",", ":"))
    page_hash = hashlib.sha256(page_payload.encode("utf-8")).hexdigest()
    observation = replace(
        record.observation,
        aggregate_trade=trade,
        page_identity=content_identity(
            "binance-aggregate-trade-rest-page/v1",
            {
                "request_identity": record.observation.request_identity,
                "response_received_at": record.observation.response_received_at,
                "request_duration_seconds": record.observation.request_duration_seconds,
                "source_payload_sha256": page_hash,
            },
        ),
        source_row_payload=row_payload,
        source_row_payload_sha256=hashlib.sha256(row_payload.encode("utf-8")).hexdigest(),
        page_source_payload_sha256=page_hash,
    )
    return replace(
        record,
        generation=generation,
        policy_identity=policy_identity,
        observation=observation,
    )


def _accept_order(runtime, profile, policy, *, dispatched_at=AT) -> None:
    acknowledgement = runtime.dispatch_next(
        PaperModeAdapter(execution_policy=policy, profile=profile),
        dispatched_at=dispatched_at,
    )
    assert acknowledgement is not None
    runtime.admit_transport_observation(acknowledgement, committed_at=dispatched_at)
    runtime.process_next(committed_at=dispatched_at)


def _store(runtime, profile, context, policy):
    connection = runtime._connect()
    return connection, EngineeringPaperSnapshotStore(
        connection,
        profile=profile,
        run_context=context,
        run_identity=profile.bind_run(
            run_id=context.run_id,
            market_data_generation_identity="sha256:accepted-order-generation",
        ),
        market_data_generation_identity="sha256:accepted-order-generation",
        execution_policy=policy,
    )


def _admit_market(runtime, profile, record, *, committed_at=None):
    ingress = BinancePublicMarketDataRuntimeIngress(
        runtime,
        policy_identity=profile.market_data_policy_identity,
    )
    ingress.bind_generation(BinanceGenerationStarted(record.generation))
    receipt = ingress.admit(
        record,
        committed_at=committed_at or record.observation.response_received_at,
    )
    assert receipt.admitted
    return ingress, receipt


def _reopen(runtime, path, profile, context, policy):
    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=runtime._seed,
        ingress_policy=runtime._ingress_policy,
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=policy,
        market_data_generation_identity="sha256:accepted-order-generation",
    )
    projection = reopened.recover(recovered_at=AT)
    return reopened, projection


def test_full_aggregate_trade_fill_is_atomic_and_survives_duplicate_and_restart(
    tmp_path, monkeypatch
) -> None:
    import gridlab.runtime.paper_fill_economics as economics

    path = tmp_path / "runtime-paper-fill.sqlite"
    runtime, profile, context, policy, _command = _setup(path)
    _accept_order(runtime, profile, policy)
    record = _full_fill_record(
        policy_identity=profile.market_data_policy_identity,
        generation_identity="sha256:accepted-order-generation",
    )
    ingress, receipt = _admit_market(runtime, profile, record)

    original_build = economics._paper_fill_batch_from_owned_transition
    transitions = []

    def capture_owned_transition(**kwargs):
        transition = kwargs["transition"]
        transition.assert_bound(kwargs["fill"], kwargs["market"])
        with pytest.raises(PaperSnapshotStoreError, match="not the owned market transition"):
            transition.assert_bound(replace(kwargs["fill"], fee=Decimal("0")), kwargs["market"])
        transitions.append((transition, kwargs["fill"], kwargs["market"]))
        return original_build(**kwargs)

    monkeypatch.setattr(
        economics, "_paper_fill_batch_from_owned_transition", capture_owned_transition
    )
    entry = runtime.process_next(committed_at=record.observation.response_received_at)

    assert entry is not None
    assert len(transitions) == 1
    with pytest.raises(PaperSnapshotStoreError, match="another transaction or store"):
        transitions[0][0].assert_bound(transitions[0][1], transitions[0][2])
    assert entry.transition_payload is not None
    assert entry.transition_payload["kind"] == "paper-fill-transaction/v1"
    allocation = runtime.allocation_projection()
    accepted_order = allocation.managed_orders[0]
    assert accepted_order.state.value == "FILLED"
    # The quote-asset fee leaves the full 3.3 BTC lot, reserved by its paired SELL.
    assert allocation.balance("BTC", Account.INVENTORY) == Decimal("0.6")
    assert allocation.balance("BTC", Account.RESERVED) == Decimal("3.3")
    assert allocation.balance("EUR", Account.AVAILABLE) == Decimal("193.3934")
    assert allocation.processing_position == 3

    connection, store = _store(runtime, profile, context, policy)
    try:
        snapshot = store.load()
        assert snapshot is not None
        assert snapshot.state.base_holdings == Decimal("3.9")
        assert snapshot.state.quote_holdings == Decimal("193.3934")
        assert snapshot.state.orders[0].state == PaperExecutionState.FILLED
        assert (
            connection.execute(
                "SELECT processed FROM runtime_ingress WHERE item_id = ?", (receipt.item_id,)
            ).fetchone()[0]
            == 1
        )
    finally:
        connection.close()

    duplicate = ingress.admit(
        record,
        committed_at=record.observation.response_received_at,
    )
    assert duplicate.duplicate
    assert runtime.process_next(committed_at=record.observation.response_received_at) is None
    assert runtime.allocation_projection().processing_position == 3

    reopened, projection = _reopen(runtime, path, profile, context, policy)
    assert projection.runtime_phase is RuntimePhase.FROZEN_READY
    assert reopened.allocation_projection().processing_position == 3
    assert (
        reopened.dispatch_next(
            PaperModeAdapter(execution_policy=policy, profile=profile),
            dispatched_at=AT,
        )
        is None
    )


def test_partial_trade_rejects_without_snapshot_or_allocation_effects(tmp_path) -> None:
    path = tmp_path / "runtime-paper-partial-fill.sqlite"
    runtime, profile, context, policy, _command = _setup(path)
    _accept_order(runtime, profile, policy)
    record = _full_fill_record(
        policy_identity=profile.market_data_policy_identity,
        generation_identity="sha256:accepted-order-generation",
        quantity="20",
    )
    _ingress, receipt = _admit_market(runtime, profile, record)

    entry = runtime.process_next(committed_at=record.observation.response_received_at)

    assert entry is not None
    assert entry.transition_payload["kind"] == "paper-fill-refusal/v1"
    assert "partial_grid_fills_are_not_supported" in entry.transition_payload["refusal_reason"]
    assert runtime.projection().dispatch_interlock_active
    assert runtime.allocation_projection().processing_position == 2
    connection, store = _store(runtime, profile, context, policy)
    try:
        snapshot = store.load()
        assert snapshot is not None
        assert snapshot.state.base_holdings == Decimal("0.6")
        assert snapshot.state.quote_holdings == Decimal("200")
        assert snapshot.state.orders[0].state == PaperExecutionState.ACKNOWLEDGED
        assert snapshot.state.fills == ()
        assert (
            connection.execute(
                "SELECT processed FROM runtime_ingress WHERE item_id = ?", (receipt.item_id,)
            ).fetchone()[0]
            == 1
        )
    finally:
        connection.close()


def test_pre_acceptance_aggregate_trade_is_persisted_without_paper_economic_effects(
    tmp_path,
) -> None:
    path = tmp_path / "runtime-paper-pre-acceptance.sqlite"
    runtime, profile, context, policy, _command = _setup(path)
    record = _full_fill_record(
        policy_identity=profile.market_data_policy_identity,
        generation_identity="sha256:accepted-order-generation",
    )
    accepted_at = DomainTime(record.observation.response_received_at.value + timedelta(seconds=1))
    _accept_order(runtime, profile, policy, dispatched_at=accepted_at)
    committed_at = DomainTime(accepted_at.value + timedelta(milliseconds=100))
    _ingress, receipt = _admit_market(runtime, profile, record, committed_at=committed_at)

    entry = runtime.process_next(committed_at=committed_at)

    assert entry is not None
    assert (
        entry.transition_payload is None
        or entry.transition_payload["kind"] != "paper-fill-transaction/v1"
    )
    assert runtime.allocation_projection().processing_position == 2
    connection, store = _store(runtime, profile, context, policy)
    try:
        snapshot = store.load()
        assert snapshot is not None
        assert snapshot.state.base_holdings == Decimal("0.6")
        assert snapshot.state.quote_holdings == Decimal("200")
        assert snapshot.state.orders[0].state == PaperExecutionState.ACKNOWLEDGED
        assert snapshot.state.fills == ()
        acceptance = snapshot.state.orders[0].acknowledgements[0]
        assert acceptance.event_time == accepted_at
        assert (
            connection.execute(
                "SELECT processed FROM runtime_ingress WHERE item_id = ?", (receipt.item_id,)
            ).fetchone()[0]
            == 1
        )
    finally:
        connection.close()


def test_fill_snapshot_and_allocation_roll_back_at_projection_crash_boundary(tmp_path) -> None:
    path = tmp_path / "runtime-paper-fill-crash.sqlite"
    runtime, profile, context, policy, _command = _setup(path)
    _accept_order(runtime, profile, policy)
    record = _full_fill_record(
        policy_identity=profile.market_data_policy_identity,
        generation_identity="sha256:accepted-order-generation",
    )
    _ingress, receipt = _admit_market(runtime, profile, record)

    with pytest.raises(RuntimeError, match="PROJECTION_UPDATED"):
        runtime.process_next(
            committed_at=record.observation.response_received_at,
            crash_after=RuntimeCrashBoundary.PROJECTION_UPDATED,
        )

    assert runtime.allocation_projection().processing_position == 2
    connection, store = _store(runtime, profile, context, policy)
    try:
        snapshot = store.load()
        assert snapshot is not None
        assert snapshot.state.base_holdings == Decimal("0.6")
        assert snapshot.state.quote_holdings == Decimal("200")
        assert snapshot.state.orders[0].state == PaperExecutionState.ACKNOWLEDGED
        assert (
            connection.execute(
                "SELECT processed FROM runtime_ingress WHERE item_id = ?", (receipt.item_id,)
            ).fetchone()[0]
            == 0
        )
    finally:
        connection.close()

    reopened, projection = _reopen(runtime, path, profile, context, policy)
    assert projection.runtime_phase is RuntimePhase.FROZEN_READY
    assert reopened.allocation_projection().processing_position == 3
    assert reopened.pending_ingress() == ()
    connection, store = _store(reopened, profile, context, policy)
    try:
        recovered_snapshot = store.load()
        assert recovered_snapshot is not None
        assert recovered_snapshot.state.base_holdings == Decimal("3.9")
        assert recovered_snapshot.state.quote_holdings == Decimal("193.3934")
        assert len(recovered_snapshot.state.fills) == 1
    finally:
        connection.close()
    assert (
        reopened.dispatch_next(
            PaperModeAdapter(execution_policy=policy, profile=profile),
            dispatched_at=AT,
        )
        is None
    )
