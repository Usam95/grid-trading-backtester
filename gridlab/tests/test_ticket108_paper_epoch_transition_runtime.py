from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import pytest

from gridlab.canonical.events import CanonicalEvent, DomainTime
from gridlab.runtime.paper import (
    PaperExecutionState,
    PaperModeAdapter,
    PaperOrderRequest,
    PaperSimulationEngine,
)
from test_ticket108_process_next_canonical_orders import (
    AT,
    _boot_runtime_with_accepted_initial_buy,
    _cost_policy,
    _depth_item_at,
    _later_aggregate_trade_record,
)
from test_ticket21_online_runtime import adaptation_item, ingress_policy
from test_ticket108_paper_adaptation_runtime import _closed_kline, _runtime


def test_closed_kline_requests_one_durable_transition_and_reopen_does_not_duplicate(tmp_path):
    path = tmp_path / "transition-request.sqlite3"
    runtime, ingress, seed, profile, context, generation, policy = _runtime(path)
    records = tuple(_closed_kline(index, generation) for index in range(3))
    for record in records:
        received = record.closed_kline.received_time
        assert received is not None
        assert ingress.admit_closed_kline(
            record, committed_at=DomainTime(received.value + timedelta(milliseconds=10))
        ).admitted
        assert (
            runtime.process_next(
                committed_at=DomainTime(received.value + timedelta(milliseconds=20))
            )
            is not None
        )
    queued = tuple(runtime.pending_ingress())
    assert len(queued) == 1
    assert queued[0].kind.value == "ADAPTATION_OBSERVATION"
    reopened = runtime.__class__(
        path,
        seed=seed,
        ingress_policy=ingress_policy(max_items=8),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=policy,
        market_data_generation_identity=generation.source_identity,
    )
    assert tuple(reopened.pending_ingress()) == queued


def test_cancel_eligible_unpaired_order_releases_paper_reservation_atomically():
    engine = PaperSimulationEngine(participation_cap=Decimal("1"), initial_quote=Decimal("100"))
    at = DomainTime(datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc))
    submitted = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="order-1",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("50"),
            submitted_at=at,
            queue_ahead=Decimal("0"),
        )
    )
    cancelled = engine.cancel(submitted.order_id, cancelled_at=at)
    assert cancelled.state is PaperExecutionState.CANCELLED
    assert engine.snapshot().state.orders[0].state is PaperExecutionState.CANCELLED
    assert engine.snapshot().state.quote_holdings == Decimal("100")


def test_gap_refusal_freezes_paper_without_leaking_a_transition_observation(tmp_path):
    runtime, ingress, *_rest = _runtime(tmp_path / "gap.sqlite3")
    for minute in (0, 2, 3):
        record = _closed_kline(minute, _rest[3])
        received = record.closed_kline.received_time
        assert received is not None
        assert ingress.admit_closed_kline(
            record, committed_at=DomainTime(received.value + timedelta(milliseconds=10))
        ).admitted
        entry = runtime.process_next(
            committed_at=DomainTime(received.value + timedelta(milliseconds=20))
        )
    assert entry is not None
    assert entry.transition_payload["kind"] == "paper-adaptation-refusal/v1"
    assert runtime.projection().safety_posture.value == "FROZEN"
    assert not runtime.pending_ingress()


def test_transition_request_is_not_activation_until_old_obligations_reconcile(tmp_path):
    runtime, ingress, *_rest = _runtime(tmp_path / "activation.sqlite3")
    record = _closed_kline(0, _rest[3])
    received = record.closed_kline.received_time
    assert received is not None
    assert ingress.admit_closed_kline(
        record, committed_at=DomainTime(received.value + timedelta(milliseconds=10))
    ).admitted
    runtime.process_next(committed_at=DomainTime(received.value + timedelta(milliseconds=20)))
    projection = runtime.projection()
    assert projection.proposed_epoch_id is None
    assert projection.engineering_paper_active_epoch is not None
    assert projection.active_epoch_id == projection.engineering_paper_active_epoch.epoch_id


@pytest.mark.parametrize("legacy_seed_flags", [False, True])
def test_admitted_adaptation_observation_persists_transition_evaluation_across_reopen(
    tmp_path, monkeypatch, legacy_seed_flags
):
    """A confirmed change cancels an accepted BUY atomically, then reopens frozen."""
    if legacy_seed_flags:
        import test_ticket108_process_next_canonical_orders as fixture

        original_seed = fixture.runtime_seed
        monkeypatch.setattr(
            fixture, "runtime_seed", lambda: replace(
                original_seed(), request_submitted=False, cancellation_submitted=False,
                reconciliation_complete=True, activation_committed=True,
            ),
        )
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    old_epoch_id = booted.seed.active_epoch.epoch_id
    adaptation = adaptation_item(event_time=(AT.value + timedelta(seconds=1)))
    receipt = runtime.admit_transport_observation(
        adaptation, committed_at=DomainTime(AT.value + timedelta(seconds=1))
    )
    assert receipt.admitted

    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))

    assert entry is not None
    assert entry.item.kind.value == "ADAPTATION_OBSERVATION"
    assert entry.transition_payload is not None
    assert entry.transition_payload["kind"] == "paper-epoch-transition/v1", entry.transition_payload
    projection = runtime.projection()
    state = projection.paper_epoch_transition_state
    assert state is not None
    assert state.transition_id is not None
    assert state.request_observation_id == adaptation.adaptation_observation.observation_id
    assert state.cancellation_submitted
    assert projection.active_epoch_id == old_epoch_id
    assert state.active_epoch_id == old_epoch_id
    allocation = runtime.allocation_projection()
    assert allocation.managed_orders[0].state.value == "CANCELLED"
    assert allocation.reservations[0].state.value == "RECONCILED_TERMINAL"
    assert runtime.command_states()[0].venue_order_state.value == "CANCELLED"

    reopened = runtime.__class__(
        booted.path,
        seed=booted.seed,
        ingress_policy=ingress_policy(),
        engineering_profile=booted.profile,
        engineering_run_context=booted.context,
        engineering_execution_policy=booted.execution_policy,
        paper_capital_safety_policy=booted.capital_policy,
        engineering_safety_source_policy=booted.safety_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=timedelta(seconds=5),
        market_data_generation_identity=booted.generation.source_identity,
        paper_market_freshness_policy=booted.market_policy,
    )
    recovered = reopened.recover(recovered_at=DomainTime(AT.value + timedelta(seconds=3)))
    assert recovered.runtime_phase.value == "FROZEN_READY"
    recovered_state = reopened.projection().paper_epoch_transition_state
    assert recovered_state == state
    assert reopened.allocation_projection().fingerprint == allocation.fingerprint


def test_reconciled_transition_activates_exact_successor_and_initial_decision_atomically(tmp_path):
    # Keep the transition fixture's live capital commitment below the envelope
    # so the candidate's new BUY obligations have explicit funded headroom.
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path, initial_quote_holdings="100")
    runtime = booted.runtime
    old_epoch_id = booted.seed.active_epoch.epoch_id
    adaptation = adaptation_item(event_time=(AT.value + timedelta(seconds=1)))
    assert runtime.admit_transport_observation(
        adaptation, committed_at=DomainTime(AT.value + timedelta(seconds=1))
    ).admitted

    request_entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))

    assert request_entry is not None
    assert request_entry.transition_payload["kind"] == "paper-epoch-transition/v1"
    assert runtime.projection().paper_epoch_transition_state.phase.value == "CANCELLING"

    depth = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(milliseconds=1400)),
        received_time=DomainTime(AT.value + timedelta(milliseconds=1410)),
        source_sequence=1003,
    )
    depth_event = CanonicalEvent.create(
        schema=depth.event.schema,
        source=depth.event.source,
        source_event_key=depth.event.source_event_key,
        source_sequence=depth.event.source_sequence,
        event_time=depth.event.event_time,
        received_time=depth.event.received_time,
        correlation_id=depth.event.correlation_id,
        causation_id=depth.event.causation_id,
        payload={
            **depth.event.payload,
            "market_data_policy_identity": booted.market_policy.identity,
        },
    )
    depth = replace(depth, event=depth_event, market_data_generation=booted.generation)
    assert runtime.admit_transport_observation(
        depth, committed_at=DomainTime(AT.value + timedelta(milliseconds=1420))
    ).admitted
    assert (
        runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=1430)))
        is not None
    )

    aggregate = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price="100",
        event_time=DomainTime(AT.value + timedelta(milliseconds=1500)),
    )
    assert booted.ingress.admit(
        aggregate, committed_at=DomainTime(AT.value + timedelta(milliseconds=1510))
    ).admitted
    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=1520)))

    assert entry is not None
    assert entry.transition_payload is not None
    assert entry.transition_payload["kind"] == "paper-epoch-transition-activated/v1", (
        entry.transition_payload
    )
    projection = runtime.projection()
    active_epoch = projection.engineering_paper_active_epoch
    transition_state = projection.paper_epoch_transition_state
    assert active_epoch is not None
    assert active_epoch.epoch_id != old_epoch_id
    assert active_epoch.predecessor_epoch_id == old_epoch_id
    assert projection.active_epoch_id == active_epoch.epoch_id
    assert transition_state is not None
    assert transition_state.active_epoch_id == active_epoch.epoch_id
    assert transition_state.phase.value == "ACTIVE"
    assert transition_state.last_transition_completed_at == DomainTime(
        AT.value + timedelta(milliseconds=1520)
    )
    initial_commands = tuple(
        command
        for command in entry.changed_commands
        if command.intent.active_epoch_id == active_epoch.epoch_id
    )
    assert initial_commands
    assert all(command.intent.online_order_intent is not None for command in initial_commands)
    assert all(command.intent.exact_order_intent is not None for command in initial_commands)
    assert all(command.intent.exact_order_intent.side == "BUY" for command in initial_commands)
    assert all(
        order.grid_plan_epoch_id != old_epoch_id or order.state.value in {"CANCELLED", "FILLED"}
        for order in runtime.allocation_projection().managed_orders
    )

    adapter = PaperModeAdapter(
        execution_policy=booted.execution_policy,
        profile=booted.profile,
    )
    acknowledgement = runtime.dispatch_next(
        adapter,
        dispatched_at=DomainTime(AT.value + timedelta(milliseconds=1530)),
    )
    assert acknowledgement is not None
    assert runtime.admit_transport_observation(
        acknowledgement,
        committed_at=DomainTime(AT.value + timedelta(milliseconds=1540)),
    ).admitted
    accepted_entry = runtime.process_next(
        committed_at=DomainTime(AT.value + timedelta(milliseconds=1550))
    )
    assert accepted_entry is not None
    accepted_order = next(
        order
        for order in runtime.allocation_projection().managed_orders
        if order.order_id == acknowledgement.command_observation.venue_order_id
    )
    assert accepted_order.grid_plan_epoch_id == active_epoch.epoch_id

    reopened = runtime.__class__(
        booted.path,
        seed=booted.seed,
        ingress_policy=ingress_policy(),
        engineering_profile=booted.profile,
        engineering_run_context=booted.context,
        engineering_execution_policy=booted.execution_policy,
        paper_capital_safety_policy=booted.capital_policy,
        engineering_safety_source_policy=booted.safety_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=timedelta(seconds=5),
        market_data_generation_identity=booted.generation.source_identity,
        paper_market_freshness_policy=booted.market_policy,
    )
    recovered = reopened.recover(recovered_at=DomainTime(AT.value + timedelta(seconds=3)))
    assert recovered.runtime_phase.value == "FROZEN_READY"
    assert reopened.projection().active_epoch_id == active_epoch.epoch_id
    assert reopened.command_states() == runtime.command_states()
    assert reopened.pending_ingress() == ()
