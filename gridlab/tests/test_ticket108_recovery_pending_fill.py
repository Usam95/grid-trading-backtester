from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from gridlab.accounting.allocation import Account, ManagedOrderState
from gridlab.canonical.operator_controls import StopDisposition
from gridlab.runtime.isolated import (
    CommandIntentKind,
    OperatorCommandKind,
    OperatorCommandLifecycle,
    OperatorCommandRequest,
    RuntimeCrashBoundary,
    RuntimePhase,
)
from gridlab.runtime.paper import PaperModeAdapter
from test_ticket108_process_next_canonical_orders import (
    AT,
    _admit_fill,
    _admit_fresh_adaptation,
    _boot_runtime_with_accepted_initial_buy,
    _later_aggregate_trade_record,
)
from gridlab.canonical.events import DomainTime


def _at(ms: int) -> DomainTime:
    return DomainTime(AT.value + timedelta(milliseconds=ms))


def _recover(runtime, ms: int):
    return runtime.recover(recovered_at=_at(ms))


def _start(runtime, run_id: str, key: str, ms: int):
    """Request START/continuation through the real operator command interface."""
    requested = _at(ms)
    receipt = runtime.admit_operator_command(
        OperatorCommandRequest(
            schema_version="operator-command-request/v1",
            kind=OperatorCommandKind.START,
            operator_id="local-engineering-operator",
            environment="ENGINEERING_PAPER",
            run_id=run_id,
            idempotency_key=key,
            nonce=f"{key}-nonce",
            requested_at=requested,
            expires_at=DomainTime(requested.value + timedelta(minutes=1)),
        ),
        admitted_at=requested,
    )
    if not receipt.admitted:
        return receipt
    return runtime.confirm_operator_command(receipt.command_id, confirmed_at=_at(ms + 1))


def _continue(runtime, run_id: str, key: str, ms: int) -> None:
    result = _start(runtime, run_id, key, ms)
    assert result.admitted, result.refusal_reason
    assert result.lifecycle is OperatorCommandLifecycle.APPLIED
    assert runtime.projection().runtime_phase is RuntimePhase.OPERATING


def test_continuation_is_refused_for_unexplained_allocation_change(tmp_path) -> None:
    booted, _before, _ = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime
    with runtime._connect() as connection:
        connection.execute("DELETE FROM paper_fill_reactions")
        connection.commit()
    refused = _start(runtime, booted.seed.run_id, "ticket108-unexplained", 1160)
    assert not refused.admitted
    assert "unexplained_allocation_fill" in refused.refusal_reason
    assert runtime.projection().runtime_phase is RuntimePhase.FROZEN_READY


def test_initial_start_protection_is_preserved_before_any_operation(tmp_path) -> None:
    booted, _before, _ = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime
    with runtime._connect() as connection:
        connection.execute("DELETE FROM runtime_operating_boundary")
        connection.commit()
    refused = _start(runtime, booted.seed.run_id, "ticket108-initial-guard", 1160)
    assert not refused.admitted
    assert "allocation_changed_after_baseline" in refused.refusal_reason


def _admit_aggregate(booted, aggregate_id: int, ms: int) -> None:
    record = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price="100",
        event_time=_at(ms),
        aggregate_id=aggregate_id,
    )
    assert booted.ingress.admit(record, committed_at=_at(ms + 10)).admitted


def _facts(runtime):
    allocation = runtime.allocation_projection()
    return {
        "fills": tuple(f.fill_id for f in allocation.fills),
        "orders": tuple(sorted((o.order_id, o.state.value) for o in allocation.managed_orders)),
        "reservations": tuple(
            sorted((r.order_id, r.state.value, str(r.quantity)) for r in allocation.reservations)
        ),
        "fees": allocation.balance("EUR", Account.FEE_EXPENSE),
        "commands": tuple(sorted(c.command_id for c in runtime.command_states())),
    }


def _pending_fill_after_recovery(tmp_path):
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    before = _facts(runtime)
    _admit_fill(booted)
    projection = _recover(runtime, 1000)
    return booted, before, projection


def _follow_on_order_id(runtime):
    (reaction,) = runtime.paper_fill_reactions()
    (order_id,) = reaction["follow_on_order_ids"]
    return order_id


def _assert_bound_to_follow_on(runtime, command, follow_on_id) -> None:
    """The command binds to the fill-created order through its pair obligation."""
    allocation = runtime.allocation_projection()
    follow_on = next(o for o in allocation.managed_orders if o.order_id == follow_on_id)
    intent = command.intent.online_order_intent
    assert follow_on.paired_obligation_id == intent.paired_obligation_id is not None
    obligation = next(
        o for o in allocation.pair_obligations if o.obligation_id == intent.paired_obligation_id
    )
    assert obligation.paired_order_id == follow_on_id
    assert (intent.rung_id, intent.side, intent.inventory_lot_id) == (
        follow_on.rung_id,
        follow_on.side,
        follow_on.lot_id,
    )


def _simulator_orders(runtime):
    from gridlab.runtime.paper_store import EngineeringPaperSnapshotStore

    with runtime._connect() as connection:
        store = EngineeringPaperSnapshotStore(
            connection,
            profile=runtime._engineering_profile,
            run_context=runtime._engineering_run_context,
            run_identity=runtime._engineering_run_identity,
            market_data_generation_identity=(
                runtime._engineering_run_identity.market_data_generation_identity
            ),
            execution_policy=runtime._engineering_execution_policy,
        )
        return {o.accepted_order_id: o for o in store.load().state.orders}


def test_recover_twice_keeps_one_fill_one_follow_on_and_one_pending_reaction(tmp_path) -> None:
    booted, before, projection = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime

    assert projection.runtime_phase is RuntimePhase.FROZEN_READY
    assert projection.dispatch_interlock_active
    first = _facts(runtime)
    reactions = runtime.paper_fill_reactions()
    assert len(first["fills"]) == 1
    assert len(reactions) == 1 and reactions[0]["status"] == "PENDING"
    follow_on_id = _follow_on_order_id(runtime)
    follow_on = next(
        o for o in runtime.allocation_projection().managed_orders if o.order_id == follow_on_id
    )
    assert follow_on.state is ManagedOrderState.ACTIVE and follow_on.side == "SELL"
    assert first["commands"] == before["commands"]

    _recover(runtime, 1100)
    assert _facts(runtime) == first
    assert runtime.paper_fill_reactions() == reactions
    assert (
        runtime.dispatch_next(
            PaperModeAdapter(execution_policy=booted.execution_policy, profile=booted.profile),
            dispatched_at=_at(1200),
        )
        is None
    )


def test_resume_decides_pending_reaction_once_using_the_original_follow_on(tmp_path) -> None:
    booted, before, _ = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime
    follow_on_id = _follow_on_order_id(runtime)
    economics = _facts(runtime)

    _admit_fresh_adaptation(runtime, event_time=_at(1150))
    _continue(runtime, booted.seed.run_id, "ticket108-resume-once", 1160)
    assert runtime.paper_fill_reactions()[0]["status"] == "PENDING"
    _admit_aggregate(booted, 25, 1200)
    entry = runtime.process_next(committed_at=_at(1220))

    assert entry is not None
    (reaction,) = runtime.paper_fill_reactions()
    assert reaction["status"] == "RESOLVED"
    assert reaction["disposition"] == "COMMANDS_COMMITTED"
    assert entry.transition_payload["deferred_fill_reaction"]["fill_id"] == reaction["fill_id"]
    (command,) = (c for c in entry.changed_commands)
    assert command.intent.command_kind is CommandIntentKind.PLACE_RUNG_ORDER
    assert command.intent.online_order_intent.origin_order_id == booted.accepted_order.order_id
    _assert_bound_to_follow_on(runtime, command, follow_on_id)
    after = _facts(runtime)
    assert after["fills"] == economics["fills"]
    assert after["fees"] == economics["fees"]
    assert after["reservations"] == economics["reservations"]
    assert after["orders"] == economics["orders"]
    assert follow_on_id in {o for o, _ in after["orders"]}
    assert len(after["commands"]) == len(before["commands"]) + 1

    # No further reaction work: later observations and repeated recovery add nothing.
    _admit_aggregate(booted, 26, 1300)
    runtime.process_next(committed_at=_at(1320))
    assert _facts(runtime)["commands"] == after["commands"]
    _recover(runtime, 1400)
    _recover(runtime, 1500)
    final = _facts(runtime)
    assert final["fills"] == after["fills"] and final["fees"] == after["fees"]
    assert final["reservations"] == after["reservations"]
    assert final["commands"] == after["commands"]
    assert runtime.paper_fill_reactions() == (reaction,)


def test_unsuitable_evidence_keeps_the_reaction_tracked_until_resumed(tmp_path) -> None:
    booted, before, _ = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime

    # No fresh adaptation: the canonical refusal freezes and must not drop the obligation.
    _continue(runtime, booted.seed.run_id, "ticket108-resume-unsuitable", 1160)
    _admit_aggregate(booted, 25, 1200)
    runtime.process_next(committed_at=_at(1220))
    assert runtime.paper_fill_reactions()[0]["status"] == "PENDING"
    assert runtime.projection().dispatch_interlock_active
    assert _facts(runtime)["commands"] == before["commands"]

    # Interlock stays until the operator resumes; evidence alone does not clear it.
    _admit_fresh_adaptation(runtime, event_time=_at(1250))
    _admit_aggregate(booted, 26, 1300)
    runtime.process_next(committed_at=_at(1320))
    assert runtime.projection().dispatch_interlock_active
    assert runtime.paper_fill_reactions()[0]["status"] == "PENDING"

    _recover(runtime, 1400)
    _continue(runtime, booted.seed.run_id, "ticket108-resume-suitable", 1410)
    _admit_aggregate(booted, 27, 1450)
    runtime.process_next(committed_at=_at(1470))
    assert runtime.paper_fill_reactions()[0]["status"] == "RESOLVED"
    assert len(_facts(runtime)["commands"]) == len(before["commands"]) + 1


def test_pending_reaction_is_not_decided_while_interlock_is_active(tmp_path) -> None:
    booted, before, _ = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime
    _admit_fresh_adaptation(runtime, event_time=_at(1150))
    _admit_aggregate(booted, 25, 1200)
    runtime.process_next(committed_at=_at(1220))

    assert runtime.paper_fill_reactions()[0]["status"] == "PENDING"
    assert _facts(runtime)["commands"] == before["commands"]
    assert (
        runtime.dispatch_next(
            PaperModeAdapter(execution_policy=booted.execution_policy, profile=booted.profile),
            dispatched_at=_at(1230),
        )
        is None
    )


def test_reaction_resolution_commits_with_decision_and_outbox_or_not_at_all(tmp_path) -> None:
    booted, before, _ = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime
    _admit_fresh_adaptation(runtime, event_time=_at(1150))
    _continue(runtime, booted.seed.run_id, "ticket108-resume-crash", 1160)
    _admit_aggregate(booted, 25, 1200)

    with pytest.raises(RuntimeError, match="OUTBOX_INTENT_WRITTEN"):
        runtime.process_next(
            committed_at=_at(1220), crash_after=RuntimeCrashBoundary.OUTBOX_INTENT_WRITTEN
        )
    assert runtime.paper_fill_reactions()[0]["status"] == "PENDING"
    assert _facts(runtime)["commands"] == before["commands"]
    assert len(runtime.pending_ingress()) == 1

    entry = runtime.process_next(committed_at=_at(1230))
    assert entry is not None and len(entry.changed_commands) == 1
    reaction = runtime.paper_fill_reactions()[0]
    assert reaction["status"] == "RESOLVED"
    assert reaction["resolved_processing_sequence"] == entry.processing_sequence
    assert len(_facts(runtime)["commands"]) == len(before["commands"]) + 1


def test_operator_continuation_lifecycle_reuses_the_original_follow_on(tmp_path) -> None:
    booted, before, _ = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime
    baseline = runtime.projection().paper_initial_risk_baseline
    follow_on_id = _follow_on_order_id(runtime)
    economics = _facts(runtime)
    assert runtime.projection().dispatch_interlock_active

    _admit_fresh_adaptation(runtime, event_time=_at(1150))
    _continue(runtime, booted.seed.run_id, "ticket108-continue", 1160)
    assert runtime.paper_fill_reactions()[0]["status"] == "PENDING"
    _admit_aggregate(booted, 25, 1200)
    entry = runtime.process_next(committed_at=_at(1220))
    (command,) = entry.changed_commands
    assert runtime.paper_fill_reactions()[0]["status"] == "RESOLVED"

    _assert_bound_to_follow_on(runtime, command, follow_on_id)
    before_ack = _facts(runtime)
    adapter = PaperModeAdapter(execution_policy=booted.execution_policy, profile=booted.profile)
    acknowledgement = runtime.dispatch_next(adapter, dispatched_at=_at(1240))
    assert acknowledgement is not None
    assert runtime.admit_transport_observation(acknowledgement, committed_at=_at(1250)).admitted
    assert runtime.process_next(committed_at=_at(1260)) is not None

    # The existing paired-order binding re-keys the fill-created order to the
    # accepted venue identity: one order and one reservation, same terms.
    after = _facts(runtime)
    venue_id = next(
        c for c in runtime.command_states() if c.command_id == command.command_id
    ).venue_order_id
    assert venue_id is not None and venue_id != follow_on_id
    allocation = runtime.allocation_projection()
    obligation = next(
        o
        for o in allocation.pair_obligations
        if o.obligation_id == command.intent.online_order_intent.paired_obligation_id
    )
    assert obligation.paired_order_id == venue_id
    assert after["fills"] == economics["fills"]
    assert after["fees"] == economics["fees"]
    assert len(after["orders"]) == len(before_ack["orders"])
    assert len(after["reservations"]) == len(before_ack["reservations"])
    assert follow_on_id not in {order_id for order_id, _ in after["orders"]}
    assert follow_on_id not in {order_id for order_id, *_ in after["reservations"]}
    reservation = next(r for r in allocation.reservations if r.order_id == venue_id)
    assert (reservation.state.value, str(reservation.quantity)) == ("ACTIVE", "0.20018")
    assert _simulator_orders(runtime)[venue_id].state not in {"FILLED", "CANCELED"}
    assert runtime.projection().paper_initial_risk_baseline == baseline

    _recover(runtime, 1400)
    _continue(runtime, booted.seed.run_id, "ticket108-continue-again", 1410)
    _recover(runtime, 1500)
    assert _facts(runtime) == after


def test_operator_stop_after_continuation_prevents_dispatch_of_the_reaction_command(
    tmp_path,
) -> None:
    booted, before, _ = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime
    _admit_fresh_adaptation(runtime, event_time=_at(1150))
    _continue(runtime, booted.seed.run_id, "ticket108-stop-continue", 1160)
    _admit_aggregate(booted, 25, 1200)
    assert runtime.process_next(committed_at=_at(1220)) is not None
    assert len(_facts(runtime)["commands"]) == len(before["commands"]) + 1

    stop_at = _at(1300)
    preview = runtime.admit_operator_command(
        OperatorCommandRequest(
            schema_version="operator-command-request/v1",
            kind=OperatorCommandKind.OPERATOR_STOP,
            operator_id="local-engineering-operator",
            environment="ENGINEERING_PAPER",
            run_id=booted.seed.run_id,
            idempotency_key="ticket108-stop",
            nonce="ticket108-stop",
            requested_at=stop_at,
            expires_at=DomainTime(stop_at.value + timedelta(minutes=1)),
            disposition=StopDisposition.RETAIN_HOLDING,
        ),
        admitted_at=stop_at,
    )
    assert runtime.confirm_operator_command(preview.command_id, confirmed_at=stop_at).admitted
    assert runtime.projection().dispatch_interlock_active
    assert (
        runtime.dispatch_next(
            PaperModeAdapter(execution_policy=booted.execution_policy, profile=booted.profile),
            dispatched_at=_at(1310),
        )
        is None
    )


def _register_stub(runtime, **overrides) -> None:
    with runtime._connect() as connection:
        row = connection.execute("SELECT * FROM paper_fill_reactions").fetchone()
        columns = [
            d[0] for d in connection.execute("SELECT * FROM paper_fill_reactions").description
        ]
    data = dict(zip(columns, row, strict=True))
    data.update(overrides)
    entry = SimpleNamespace(
        transition_payload={
            "kind": "paper-fill-transaction/v1",
            "allocation_fill_ids": [data["fill_id"]],
            "follow_on_order_ids": json.loads(data["follow_on_order_ids_json"]),
        },
        projection=SimpleNamespace(active_epoch_id=data["origin_epoch_id"]),
        ingress_sequence=data["fill_ingress_sequence"],
        processing_sequence=data["fill_processing_sequence"],
    )
    item = SimpleNamespace(
        event=SimpleNamespace(
            event_id=data["source_event_id"],
            source=SimpleNamespace(system=data["source_system"], stream=data["source_stream"]),
            source_sequence=data["source_sequence"],
        ),
        market_data_generation=SimpleNamespace(source_identity=data["source_generation_identity"]),
    )
    if "follow_on_order_ids" in overrides:
        entry.transition_payload["follow_on_order_ids"] = overrides["follow_on_order_ids"]
    if "origin_epoch_id" in overrides:
        entry.projection.active_epoch_id = overrides["origin_epoch_id"]
    if "source_event_id" in overrides:
        item.event.event_id = overrides["source_event_id"]
    with runtime._connect() as connection:
        runtime._register_paper_fill_reaction(connection, entry=entry, item=item)
        connection.commit()


def test_reaction_registration_is_idempotent_and_conflicts_are_not_ignored(tmp_path) -> None:
    booted, _before, _ = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime
    original = runtime.paper_fill_reactions()
    _register_stub(runtime)
    assert runtime.paper_fill_reactions() == original
    for override in (
        {"follow_on_order_ids": ["sha256:other"]},
        {"origin_epoch_id": "sha256:other-epoch"},
        {"source_event_id": "sha256:other-event"},
    ):
        with pytest.raises(RuntimeError, match="reaction_binding_conflict"):
            _register_stub(runtime, **override)
    assert runtime.paper_fill_reactions() == original


def test_resolved_reaction_cannot_become_pending_again(tmp_path) -> None:
    booted, _before, _ = _pending_fill_after_recovery(tmp_path)
    runtime = booted.runtime
    _admit_fresh_adaptation(runtime, event_time=_at(1150))
    _continue(runtime, booted.seed.run_id, "ticket108-resolved", 1160)
    _admit_aggregate(booted, 25, 1200)
    assert runtime.process_next(committed_at=_at(1220)) is not None
    resolved = runtime.paper_fill_reactions()
    assert resolved[0]["status"] == "RESOLVED"
    _register_stub(runtime)
    assert runtime.paper_fill_reactions() == resolved
