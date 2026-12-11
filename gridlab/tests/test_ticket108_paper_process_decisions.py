from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

from gridlab.canonical.events import DomainTime
from gridlab.runtime import (
    OperatorCommandKind,
    OperatorCommandRequest,
    SQLiteModeIsolatedRuntime,
)
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_public import BinanceGenerationStarted
from gridlab.runtime.isolated import make_engineering_allocation_ingress_item
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from test_ticket108_aggregate_trade_provenance_ingress import _record
from test_ticket21_online_runtime import (
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    runtime_seed,
)


AT = DomainTime(datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc))


def test_process_next_stays_fail_closed_without_current_paper_safety_sources(tmp_path) -> None:
    seed = replace(runtime_seed(), environment="ENGINEERING_PAPER")
    execution_policy = EngineeringPaperExecutionPolicy(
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
        simulator_identity=execution_policy.identity,
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    context = engineering_run_context(profile, seed.run_id)
    generation = replace(
        _record().generation,
        source_identity="sha256:accepted-order-generation",
    )
    runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "paper-process-next-incomplete-safety.sqlite",
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        market_data_generation_identity=generation.source_identity,
    )

    # Constructing an ENGINEERING_PAPER runtime does not grant activation.
    assert runtime.projection().runtime_phase.value == "FROZEN_READY"
    assert runtime.projection().dispatch_interlock_active is True

    allocation = make_engineering_allocation_ingress_item(
        context=context, event_time=AT, received_time=AT
    )
    runtime.admit_transport_observation(allocation, committed_at=AT)
    runtime.process_next(committed_at=AT)

    # A recovered process starts frozen. Without the current safety sources,
    # the explicit START request is refused and processing stays fail-closed.
    runtime.recover(recovered_at=AT)
    request = OperatorCommandRequest(
        schema_version="operator-command-request/v1",
        kind=OperatorCommandKind.START,
        operator_id="operator-test",
        environment="ENGINEERING_PAPER",
        run_id=seed.run_id,
        idempotency_key="paper-start-1",
        nonce="paper-start-nonce-1",
        requested_at=AT,
        expires_at=DomainTime(AT.value.replace(minute=1)),
    )
    admission = runtime.admit_operator_command(request, admitted_at=AT)
    assert not admission.admitted
    assert admission.refusal_reason == (
        "blocked:engineering_paper_start_requires_persisted_source_bound_safety_baseline"
    )
    assert runtime.projection().runtime_phase.value == "FROZEN_READY"

    record = replace(
        _record(),
        generation=generation,
        policy_identity=profile.market_data_policy_identity,
    )
    ingress = BinancePublicMarketDataRuntimeIngress(
        runtime, policy_identity=profile.market_data_policy_identity
    )
    ingress.bind_generation(BinanceGenerationStarted(generation))
    admitted = ingress.admit(record, committed_at=record.observation.response_received_at)
    assert admitted.admitted

    entry = runtime.process_next(committed_at=record.observation.response_received_at)

    # The local REST trade is journaled, but the incomplete run-policy, clock,
    # depth baseline, and current safety evidence cannot authorize an order.
    assert entry is not None
    assert entry.item.aggregate_trade_observation == record
    assert runtime.command_states() == ()
    with runtime._connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM runtime_outbox").fetchone()[0] == 0
        assert (
            connection.execute(
                "SELECT processed FROM runtime_ingress WHERE item_id = ?", (admitted.item_id,)
            ).fetchone()[0]
            == 1
        )
