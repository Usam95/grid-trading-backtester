from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.isolated import (
    CommandIntentKind,
    CommandLifecycle,
    ManagedCommandIntent,
    ManagedCommandState,
    RuntimeCrashBoundary,
    RuntimePhase,
    SQLiteModeIsolatedRuntime,
    _encode_intent,
    make_engineering_allocation_ingress_item,
)
from gridlab.runtime.paper import PaperModeAdapter
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_store import EngineeringPaperSnapshotStore
from test_ticket108_engineering_context import _exact_intent, _intent
from test_ticket21_online_runtime import (
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    runtime_seed,
)


AT = DomainTime(datetime(2026, 12, 4, tzinfo=timezone.utc))


def _setup(path):
    seed = replace(runtime_seed(), environment="ENGINEERING_PAPER")
    policy = EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="EUR",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("0.05"),
        queue_ahead=Decimal("0"),
        max_open_orders=20,
        initial_roles=("BUY",),
    )
    profile = replace(
        engineering_profile(),
        simulator_identity=policy.identity,
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    context = engineering_run_context(profile, seed.run_id)
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=policy,
        market_data_generation_identity="sha256:accepted-order-generation",
    )
    allocation_item = make_engineering_allocation_ingress_item(
        context=context, event_time=AT, received_time=AT
    )
    runtime.admit_transport_observation(allocation_item, committed_at=AT)
    runtime.process_next(committed_at=AT)

    provisional = _intent(context, grid_plan_epoch_id=seed.active_epoch.epoch_id)
    exact = _exact_intent(provisional)
    managed_order_id = content_identity(
        "managed-order-identity/v2",
        {"run_context_id": context.identity, "strategy_intent_id": exact.strategy_intent_id},
    )
    online = _intent(
        context,
        grid_plan_epoch_id=seed.active_epoch.epoch_id,
        managed_order_id=managed_order_id,
    )
    command = ManagedCommandIntent(
        schema_version="runtime-command-intent/v2",
        environment="ENGINEERING_PAPER",
        command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
        causation_id=online.causation_id,
        correlation_id=online.correlation_id,
        active_epoch_id=online.grid_plan_epoch_id,
        proposed_epoch_id=None,
        managed_order_id=managed_order_id,
        side=online.side,
        quantity=online.base_quantity,
        price=online.limit_price,
        order_style="LIMIT",
        strategy_intent_id=exact.strategy_intent_id,
        online_order_intent=online,
        exact_order_intent=exact,
    )
    state = ManagedCommandState(
        intent=command,
        lifecycle=CommandLifecycle.DISPATCH_READY,
        venue_order_id=None,
        venue_order_state=None,
        dispatch_attempts=0,
        last_reason="test_exact_command_committed",
        last_event_id=None,
    )
    with runtime._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        projection = replace(
            runtime._projection(connection),
            command_states=(state,),
            # Narrow storage-seam fixture: START gating is proven elsewhere.
            runtime_phase=RuntimePhase.OPERATING,
            dispatch_interlock_active=False,
        )
        runtime._write_projection(connection, projection)
        connection.execute(
            """INSERT INTO runtime_outbox
               (command_id, processing_sequence, intent_json, lifecycle,
                venue_order_id, venue_order_state, dispatch_attempts, last_reason, last_event_id)
               VALUES (?, ?, ?, ?, NULL, NULL, 0, ?, NULL)""",
            (
                command.command_id,
                projection.processing_sequence,
                json.dumps(_encode_intent(command), separators=(",", ":"), sort_keys=True),
                CommandLifecycle.DISPATCH_READY.value,
                "test_exact_command_committed",
            ),
        )
        connection.commit()
    return runtime, profile, context, policy, command


def test_accepted_ack_snapshot_and_allocation_commit_atomically_and_recover_frozen(tmp_path):
    path = tmp_path / "accepted-order.sqlite"
    runtime, profile, context, policy, command = _setup(path)
    ack = runtime.dispatch_next(
        PaperModeAdapter(execution_policy=policy, profile=profile),
        dispatched_at=AT,
    )
    assert ack is not None
    runtime.admit_transport_observation(ack, committed_at=AT)

    try:
        runtime.process_next(committed_at=AT, crash_after=RuntimeCrashBoundary.PROJECTION_UPDATED)
    except RuntimeError as exc:
        assert "PROJECTION_UPDATED" in str(exc)
    else:
        raise AssertionError("injected transaction crash did not occur")

    assert runtime.allocation_projection().processing_position == 1
    with runtime._connect() as connection:
        store = EngineeringPaperSnapshotStore(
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
        snapshot = store.load()
        assert snapshot is not None and snapshot.state.orders == ()
        assert (
            connection.execute(
                "SELECT processed FROM runtime_ingress WHERE item_id = ?", (ack.item_id,)
            ).fetchone()[0]
            == 0
        )

    recovered = runtime.recover(recovered_at=AT)
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.dispatch_interlock_active
    assert runtime.command_states()[0].lifecycle is CommandLifecycle.CONFIRMED_ACCEPTED
    allocation = runtime.allocation_projection()
    assert allocation.processing_position == 2
    accepted_order = allocation.managed_orders[0]
    assert accepted_order.order_id == ack.command_observation.venue_order_id
    assert accepted_order.grid_plan_epoch_id == command.online_order_intent.grid_plan_epoch_id
    assert accepted_order.rung_id == command.online_order_intent.rung_id

    with runtime._connect() as connection:
        store = EngineeringPaperSnapshotStore(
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
        snapshot = store.load()
        assert snapshot is not None
        assert len(snapshot.state.orders) == 1
        assert snapshot.state.orders[0].accepted_order_id == accepted_order.order_id
        transition = connection.execute(
            "SELECT transition_json FROM runtime_journal ORDER BY processing_sequence DESC LIMIT 1"
        ).fetchone()[0]
        assert json.loads(transition)["kind"] == "paper-accepted-order-transaction/v1"
        assert (
            connection.execute(
                "SELECT processed FROM runtime_ingress WHERE item_id = ?", (ack.item_id,)
            ).fetchone()[0]
            == 1
        )
    duplicate = runtime.admit_transport_observation(ack, committed_at=AT)
    assert duplicate.duplicate
    assert runtime.process_next(committed_at=AT) is None
    assert runtime.allocation_projection().processing_position == 2


def test_accepted_ack_with_mismatched_simulator_identity_rolls_back_without_economic_effects(
    tmp_path,
):
    path = tmp_path / "accepted-order-mismatch.sqlite"
    runtime, profile, context, policy, _command = _setup(path)
    ack = runtime.dispatch_next(
        PaperModeAdapter(execution_policy=policy, profile=profile),
        dispatched_at=AT,
    )
    assert ack is not None
    bad_observation = replace(
        ack.command_observation,
        venue_order_id="sha256:" + "f" * 64,
    )
    mismatched_ack = replace(ack, command_observation=bad_observation)
    runtime.admit_transport_observation(mismatched_ack, committed_at=AT)

    try:
        runtime.process_next(committed_at=AT)
    except ValueError as exc:
        assert "deterministic simulated acceptance" in str(exc)
    else:
        raise AssertionError("mismatched Paper accepted identity was not rejected")

    assert runtime.allocation_projection().processing_position == 1
    assert len(runtime.pending_ingress()) == 1
    with runtime._connect() as connection:
        store = EngineeringPaperSnapshotStore(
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
        snapshot = store.load()
        assert snapshot is not None and snapshot.state.orders == ()


def test_accepted_ack_without_persisted_dispatch_attempt_is_rejected(tmp_path) -> None:
    runtime, profile, context, policy, command = _setup(tmp_path / "forged-ack.sqlite")
    result = PaperModeAdapter(execution_policy=policy, profile=profile).dispatch(
        command, attempt_number=1, dispatched_at=AT
    )
    assert result.ingress_item is not None
    runtime.admit_transport_observation(result.ingress_item, committed_at=AT)

    try:
        runtime.process_next(committed_at=AT)
    except ValueError as exc:
        assert "persisted dispatch attempt" in str(exc)
    else:
        raise AssertionError("Paper acknowledgement without runtime dispatch was accepted")

    assert runtime.allocation_projection().processing_position == 1
    assert len(runtime.pending_ingress()) == 1
    with runtime._connect() as connection:
        store = EngineeringPaperSnapshotStore(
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
        snapshot = store.load()
        assert snapshot is not None and snapshot.state.orders == ()
