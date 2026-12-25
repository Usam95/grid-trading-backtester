from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import threading
import time
from types import SimpleNamespace

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical.events import CanonicalEvent, DomainTime
from gridlab.canonical.operator_controls import StopDisposition
from gridlab.canonical.safety import SafetyPosture
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_runner import BinanceOperatingInterval, BinancePublicRuntimeRunner
from gridlab.runtime.binance_public import (
    BinanceAggregateTradeReconciliationPolicy,
    BinanceGenerationStarted,
    BinanceHttpResponse,
)
from gridlab.runtime.binance_safety_source import (
    BinanceSafetySourceCollector,
    BinanceSafetySourcePolicyV1,
)
from gridlab.runtime.isolated import (
    OperatorCommandKind,
    OperatorCommandRequest,
    OperatorCommandLifecycle,
    RuntimePhase,
    SQLiteModeIsolatedRuntime,
    make_engineering_allocation_ingress_item,
)
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.paper import PaperModeAdapter
from gridlab.runtime.paper_capital_policy import PaperCapitalSafetyPolicy
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from test_ticket108_aggregate_trade_provenance_ingress import _record
from test_ticket108_paper_initial_risk_baseline import _cost_policy, _depth_item_at
from test_ticket21_online_runtime import (
    adaptation_item,
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    runtime_seed,
)


UTC = timezone.utc
AT = DomainTime(datetime(2026, 12, 4, 12, 0, tzinfo=UTC))
GENERATION_ID = "sha256:" + "b" * 64


class _SafetyTransport:
    def __init__(self, *, symbol: str, epoch) -> None:
        rules = epoch.venue_rules
        self._responses = {
            "/api/v3/time": json.dumps({"serverTime": int(AT.value.timestamp() * 1000)}).encode(),
            f"/api/v3/exchangeInfo?symbol={symbol}": json.dumps(
                {
                    "symbols": [
                        {
                            "symbol": symbol,
                            "status": rules.symbol_status,
                            "baseAsset": epoch.configuration.base_asset,
                            "quoteAsset": epoch.configuration.quote_asset,
                            "isSpotTradingAllowed": rules.spot_trading_allowed,
                            "orderTypes": [
                                "LIMIT",
                                *(["LIMIT_MAKER"] if rules.limit_maker_supported else []),
                            ],
                            "filters": [
                                {
                                    "filterType": "PRICE_FILTER",
                                    "tickSize": format(rules.tick_size.decimal, "f"),
                                    "minPrice": format(rules.minimum_price.decimal, "f"),
                                    "maxPrice": format(
                                        rules.maximum_price.decimal
                                        if rules.maximum_price
                                        else Decimal(0),
                                        "f",
                                    ),
                                },
                                {
                                    "filterType": "LOT_SIZE",
                                    "stepSize": format(rules.step_size.decimal, "f"),
                                    "minQty": format(rules.minimum_quantity.decimal, "f"),
                                    "maxQty": format(
                                        rules.maximum_quantity.decimal
                                        if rules.maximum_quantity
                                        else Decimal(0),
                                        "f",
                                    ),
                                },
                                {
                                    "filterType": "MIN_NOTIONAL",
                                    "minNotional": format(rules.minimum_notional.decimal, "f"),
                                    "maxNotional": format(
                                        rules.maximum_notional.decimal
                                        if rules.maximum_notional
                                        else Decimal(0),
                                        "f",
                                    ),
                                },
                            ],
                        }
                    ]
                },
                separators=(",", ":"),
            ).encode(),
        }

    def get(self, *, path: str, timeout_seconds: float, max_response_bytes: int):
        assert timeout_seconds > 0
        assert max_response_bytes > 0
        return BinanceHttpResponse(200, {}, self._responses[path])


class _Clock:
    def __call__(self) -> DomainTime:
        return DomainTime(AT.value + timedelta(milliseconds=500))


def _market_policy() -> BinanceAggregateTradeReconciliationPolicy:
    return BinanceAggregateTradeReconciliationPolicy(
        max_aggregate_event_age_seconds=2.0,
        max_websocket_receive_age_seconds=1.0,
        max_rest_response_duration_seconds=2.0,
        max_rest_latest_trade_age_seconds=2.0,
        max_last_reconciled_aggregate_age_seconds=2.0,
        reconciliation_deadline_seconds=3.0,
        max_depth_event_age_seconds=2.0,
        max_depth_receive_age_seconds=1.0,
        max_aggregate_depth_event_skew_seconds=0.5,
        max_exchange_future_skew_seconds=0.25,
        rest_poll_interval_seconds=0.005,
        rest_weight_budget_per_minute=1200,
        max_pending_aggregate_events=256,
    )


def _generation() -> MarketDataGeneration:
    return MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://stream.binance.com:9443/ws",
        subscriptions=("btceur@aggTrade", "btceur@depth@100ms"),
        source_identity=GENERATION_ID,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=AT,
        ended_at=None,
    )


def _capital_policy(seed, profile, context, execution_policy) -> PaperCapitalSafetyPolicy:
    def exact(value: str, kind: str = "quote_quantity") -> ExactDecimal:
        return ExactDecimal.parse(value, kind=kind)

    return PaperCapitalSafetyPolicy(
        run_id=seed.run_id,
        allocation_id=context.allocation_id,
        epoch_id=seed.active_epoch.epoch_id,
        base_asset=context.base_asset,
        quote_asset=context.quote_asset,
        source_commitment_identity=content_identity(
            "ticket108-runtime-capital-source/v1", {"run_id": seed.run_id}
        ),
        source_commitment_value=exact("250"),
        capital_envelope=exact("250"),
        fee_reserve=exact("5"),
        projected_obligation_fees=exact("1"),
        projected_terminal_fees=exact("1"),
        proposed_maximum_inventory=exact("0.8", "base_quantity"),
        maximum_planned_inventory=exact("2", "base_quantity"),
        simulator_policy_identity=profile.simulator_identity,
        local_simulator_max_order_count=execution_policy.max_open_orders,
    )


def _later_aggregate_trade_record(
    *,
    generation,
    policy,
    price: str,
    event_time: DomainTime,
    aggregate_id: int = 24,
    received_time: DomainTime | None = None,
):
    """Build distinct exact REST evidence for a later full Paper fill."""
    source = _record()
    local = received_time or event_time
    trade = replace(
        source.observation.aggregate_trade,
        source_event_key=f"BTCEUR@aggTrade:{aggregate_id}",
        source_sequence=aggregate_id,
        aggregate_id=aggregate_id,
        first_trade_id=aggregate_id * 2 - 1,
        last_trade_id=aggregate_id * 2,
        trade_time=event_time,
        received_time=local,
        price=price,
        quantity="100",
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
    request_started_at = DomainTime(local.value - timedelta(milliseconds=500))
    request_identity = content_identity(
        "binance-aggregate-trade-rest-request/v1",
        {
            "endpoint": source.observation.endpoint,
            "symbol": trade.symbol,
            "requested_from_id": trade.aggregate_id,
            "limit": source.observation.limit,
            "request_started_at": request_started_at,
        },
    )
    observation = replace(
        source.observation,
        aggregate_trade=trade,
        request_identity=request_identity,
        page_identity=content_identity(
            "binance-aggregate-trade-rest-page/v1",
            {
                "request_identity": request_identity,
                "response_received_at": local,
                "request_duration_seconds": 0.5,
                "source_payload_sha256": page_hash,
            },
        ),
        requested_from_id=trade.aggregate_id,
        request_started_at=request_started_at,
        response_received_at=local,
        request_duration_seconds=0.5,
        source_row_payload=row_payload,
        source_row_payload_sha256=hashlib.sha256(row_payload.encode("utf-8")).hexdigest(),
        page_source_payload_sha256=page_hash,
    )
    return replace(
        source,
        generation=generation,
        policy_identity=policy.identity,
        observation=observation,
    )


def _boot_runtime_with_accepted_initial_buy(
    tmp_path,
    *,
    initial_base: str = "0",
    initial_quote_holdings: str = "200",
    max_open_orders: int = 10,
) -> SimpleNamespace:
    """Boot an explicitly STARTed Paper runtime whose initial BUY was accepted."""
    seed = runtime_seed()
    exact_initial_base = ExactDecimal.parse(initial_base, kind="base_quantity")
    seed = replace(
        seed,
        environment="ENGINEERING_PAPER",
        inventory_basis=replace(seed.inventory_basis, quantity=exact_initial_base),
    )
    market_policy = _market_policy()
    safety_policy = BinanceSafetySourcePolicyV1(
        timeout_seconds=1.5,
        max_response_bytes=16_384,
        max_clock_skew=timedelta(seconds=5),
        max_observation_age=timedelta(seconds=5),
    )
    execution_policy = EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        # Quote-asset commissions keep the canonical paired sell fully backed
        # by the base quantity received from its origin buy.
        fee_asset="EUR",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("0.05"),
        queue_ahead=Decimal("0"),
        max_open_orders=max_open_orders,
        initial_roles=("BUY",),
    )
    profile = replace(
        engineering_profile(
            simulator_identity=execution_policy.identity,
            market_data_policy_identity=market_policy.identity,
        ),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    context = engineering_run_context(profile, seed.run_id)
    context = replace(
        context,
        base_allocation_commitment=exact_initial_base,
        initial_base_holdings=exact_initial_base,
        initial_quote_holdings=ExactDecimal.parse(initial_quote_holdings, kind="quote_quantity"),
    )
    capital_policy = _capital_policy(seed, profile, context, execution_policy)
    generation = _generation()
    path = tmp_path / "runtime-canonical-orders.sqlite"
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        paper_capital_safety_policy=capital_policy,
        engineering_safety_source_policy=safety_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=timedelta(seconds=5),
        market_data_generation_identity=GENERATION_ID,
        paper_market_freshness_policy=market_policy,
    )

    allocation = make_engineering_allocation_ingress_item(
        context=context, event_time=AT, received_time=AT
    )
    assert runtime.admit_transport_observation(allocation, committed_at=AT).admitted
    assert runtime.process_next(committed_at=AT) is not None

    depth = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(milliseconds=650)),
        received_time=DomainTime(AT.value + timedelta(milliseconds=660)),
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
            "market_data_policy_identity": market_policy.identity,
        },
    )
    depth = replace(depth, event=depth_event, market_data_generation=generation)
    assert runtime.admit_transport_observation(
        depth, committed_at=DomainTime(AT.value + timedelta(milliseconds=670))
    ).admitted
    baseline_entry = runtime.process_next(
        committed_at=DomainTime(AT.value + timedelta(milliseconds=680))
    )
    assert baseline_entry is not None
    assert runtime.projection().paper_initial_risk_baseline is not None

    collector = BinanceSafetySourceCollector(
        transport=_SafetyTransport(symbol=context.symbol, epoch=seed.active_epoch),
        policy=safety_policy,
        clock=_Clock(),
    )
    for index, evidence in enumerate(
        (collector.collect_server_time(), collector.collect_exchange_info(symbol=context.symbol))
    ):
        receipt = runtime.admit_binance_safety_source_evidence(
            evidence,
            generation=generation,
            committed_at=DomainTime(AT.value + timedelta(milliseconds=710 + index * 20)),
        )
        assert receipt.admitted
        assert (
            runtime.process_next(
                committed_at=DomainTime(AT.value + timedelta(milliseconds=720 + index * 20))
            )
            is not None
        )

    frozen = runtime.recover(recovered_at=DomainTime(AT.value + timedelta(milliseconds=750)))
    assert frozen.runtime_phase is RuntimePhase.FROZEN_READY
    start_at = DomainTime(AT.value + timedelta(milliseconds=760))
    start = runtime.admit_operator_command(
        OperatorCommandRequest(
            schema_version="operator-command-request/v1",
            kind=OperatorCommandKind.START,
            operator_id="local-engineering-operator",
            environment="ENGINEERING_PAPER",
            run_id=seed.run_id,
            idempotency_key="ticket108-start-once",
            nonce="ticket108-start-nonce",
            requested_at=start_at,
            expires_at=DomainTime(start_at.value + timedelta(minutes=1)),
        ),
        admitted_at=start_at,
    )
    assert start.admitted, start.refusal_reason
    assert start.lifecycle is OperatorCommandLifecycle.PREVIEW_ISSUED
    confirmed = runtime.confirm_operator_command(
        start.command_id,
        confirmed_at=DomainTime(start_at.value + timedelta(milliseconds=1)),
    )
    assert confirmed.admitted
    assert confirmed.lifecycle is OperatorCommandLifecycle.APPLIED
    assert runtime.projection().runtime_phase is RuntimePhase.OPERATING

    record = replace(
        _record(),
        generation=generation,
        policy_identity=market_policy.identity,
    )
    ingress = BinancePublicMarketDataRuntimeIngress(runtime, policy_identity=market_policy.identity)
    ingress.bind_generation(BinanceGenerationStarted(generation))
    receipt = ingress.admit(record, committed_at=DomainTime(AT.value + timedelta(milliseconds=780)))
    assert receipt.admitted
    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=800)))

    assert entry is not None
    assert entry.changed_commands, (
        "the runtime must consume the canonical producer after START; "
        f"transition={entry.transition_payload!r}"
    )
    commands = entry.changed_commands
    assert all(item.intent.schema_version == "runtime-command-intent/v2" for item in commands)
    assert all(item.intent.exact_order_intent is not None for item in commands)
    assert all(item.intent.online_order_intent is not None for item in commands)
    assert all(item.intent.causation_id == entry.item.event.event_id for item in commands)
    assert all(item.intent.environment == "ENGINEERING_PAPER" for item in commands)
    assert all(item.intent.managed_order_id.startswith("sha256:") for item in commands)

    # Pending BUY intents double-count still-available quote against the
    # capital envelope, so every initial command is accepted before any fill.
    adapter = PaperModeAdapter(execution_policy=execution_policy, profile=profile)
    for index in range(len(commands)):
        acknowledgement = runtime.dispatch_next(
            adapter,
            dispatched_at=DomainTime(AT.value + timedelta(milliseconds=810 + index)),
        )
        assert acknowledgement is not None
        assert runtime.admit_transport_observation(
            acknowledgement,
            committed_at=DomainTime(AT.value + timedelta(milliseconds=820 + index)),
        ).admitted
        assert (
            runtime.process_next(
                committed_at=DomainTime(AT.value + timedelta(milliseconds=830 + index))
            )
            is not None
        )
    allocation_after_acceptance = runtime.allocation_projection()
    top_command = max(commands, key=lambda item: item.intent.price.decimal)
    accepted_order = next(
        order
        for order in allocation_after_acceptance.managed_orders
        if order.rung_id == top_command.intent.exact_order_intent.rung_id
    )
    reservation = next(
        item
        for item in allocation_after_acceptance.reservations
        if item.order_id == accepted_order.order_id
    )
    assert reservation.native_asset == context.quote_asset
    assert reservation.quantity == accepted_order.fixed_quote_principal

    return SimpleNamespace(
        runtime=runtime,
        seed=seed,
        profile=profile,
        context=context,
        execution_policy=execution_policy,
        capital_policy=capital_policy,
        safety_policy=safety_policy,
        market_policy=market_policy,
        generation=generation,
        path=path,
        commands=commands,
        entry=entry,
        receipt=receipt,
        ingress=ingress,
        record=record,
        accepted_order=accepted_order,
    )


def _admit_fresh_adaptation(runtime, *, event_time: DomainTime) -> None:
    item = adaptation_item(
        event_time=event_time.value,
        volatility="0.0100",
        confirmation_state=AdaptationState.RANGE_NORMAL,
    )
    assert runtime.admit_transport_observation(item, committed_at=event_time).admitted
    assert runtime.process_next(committed_at=event_time) is not None


def _admit_fill(booted, *, quantity: str = "100", millis: int = 900):
    fill_record = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price=format(max(c.intent.price.decimal for c in booted.commands) - Decimal("0.01"), "f"),
        event_time=DomainTime(AT.value + timedelta(milliseconds=millis)),
    )
    observation = replace(
        fill_record.observation,
        aggregate_trade=replace(fill_record.observation.aggregate_trade, quantity=quantity),
    )
    if quantity != "100":
        row = json.loads(observation.source_row_payload)
        row["q"] = quantity
        row_payload = json.dumps(row, separators=(",", ":"))
        page_payload = json.dumps([row], separators=(",", ":"))
        page_hash = hashlib.sha256(page_payload.encode("utf-8")).hexdigest()
        observation = replace(
            observation,
            source_row_payload=row_payload,
            source_row_payload_sha256=hashlib.sha256(row_payload.encode("utf-8")).hexdigest(),
            page_source_payload_sha256=page_hash,
            page_identity=content_identity(
                "binance-aggregate-trade-rest-page/v1",
                {
                    "request_identity": observation.request_identity,
                    "response_received_at": observation.response_received_at,
                    "request_duration_seconds": observation.request_duration_seconds,
                    "source_payload_sha256": page_hash,
                },
            ),
        )
    fill_record = replace(fill_record, observation=observation)
    fill_ingress = BinancePublicMarketDataRuntimeIngress(
        booted.runtime, policy_identity=booted.market_policy.identity
    )
    fill_ingress.bind_generation(BinanceGenerationStarted(booted.generation))
    receipt = fill_ingress.admit(
        fill_record, committed_at=DomainTime(AT.value + timedelta(milliseconds=millis + 10))
    )
    assert receipt.admitted
    return fill_record, fill_ingress, receipt


def _persisted_state(runtime):
    allocation = runtime.allocation_projection()
    with runtime._connect() as connection:
        outbox = {
            row[0]: row[1]
            for row in connection.execute(
                "SELECT command_id, lifecycle FROM runtime_outbox"
            ).fetchall()
        }
        unprocessed = connection.execute(
            "SELECT COUNT(*) FROM runtime_ingress WHERE processed = 0"
        ).fetchone()[0]
    return allocation, outbox, unprocessed


def test_paper_decision_accepts_exchange_stamp_ahead_of_local_commit_within_skew(
    tmp_path,
) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    ahead = DomainTime(at.value + timedelta(milliseconds=200))
    record = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price="100",
        event_time=ahead,
        received_time=at,
    )
    assert booted.ingress.admit(record, committed_at=at).admitted

    entry = booted.runtime.process_next(committed_at=at)

    assert entry is not None
    assert entry.projection.paper_safety_runtime_state is not None


def test_paper_decision_reuses_the_transaction_validated_projection(tmp_path, monkeypatch) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    record = _later_aggregate_trade_record(
        generation=booted.generation, policy=booted.market_policy, price="100", event_time=at
    )
    assert booted.ingress.admit(record, committed_at=at).admitted
    calls = 0
    projection = booted.runtime._projection

    def counted(connection, **kwargs):
        nonlocal calls
        calls += 1
        return projection(connection, **kwargs)

    monkeypatch.setattr(booted.runtime, "_projection", counted)
    entry = booted.runtime.process_next(committed_at=at)
    assert entry is not None
    assert (
        entry.projection.paper_safety_runtime_state.processing_sequence == entry.processing_sequence
    )
    assert calls == 1


def test_paper_no_decision_reuses_allocation_validated_by_safety(tmp_path, monkeypatch) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    record = _later_aggregate_trade_record(
        generation=booted.generation, policy=booted.market_policy, price="100", event_time=at
    )
    assert booted.ingress.admit(record, committed_at=at).admitted
    journal = runtime._allocation_journal
    assert journal is not None
    projection = journal._projection
    safety = runtime._build_current_paper_safety_in_transaction
    decision = runtime._record_paper_canonical_order_decision
    calls = 0
    calls_after_safety = None

    def counted_projection(connection):
        nonlocal calls
        calls += 1
        return projection(connection)

    def counted_safety(*args, **kwargs):
        nonlocal calls_after_safety
        result = safety(*args, **kwargs)
        calls_after_safety = calls
        return result

    def checked_decision(*args, **kwargs):
        result = decision(*args, **kwargs)
        assert calls_after_safety is not None
        assert calls == calls_after_safety
        return result

    monkeypatch.setattr(journal, "_projection", counted_projection)
    monkeypatch.setattr(runtime, "_build_current_paper_safety_in_transaction", counted_safety)
    monkeypatch.setattr(runtime, "_record_paper_canonical_order_decision", checked_decision)
    entry = runtime.process_next(committed_at=at)
    assert entry is not None
    assert not entry.changed_commands


def test_paper_operator_stop_records_its_committed_operating_boundary(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    before = runtime.operating_boundaries(after_sequence=0)
    at = DomainTime(AT.value + timedelta(seconds=1))
    request = OperatorCommandRequest(
        schema_version="operator-command-request/v1",
        kind=OperatorCommandKind.OPERATOR_STOP,
        operator_id="local-test",
        environment="ENGINEERING_PAPER",
        run_id=booted.seed.run_id,
        idempotency_key="stop-boundary",
        nonce="stop-boundary",
        requested_at=at,
        expires_at=DomainTime(at.value + timedelta(minutes=1)),
        disposition=StopDisposition.RETAIN_HOLDING,
    )
    preview = runtime.admit_operator_command(request, admitted_at=at)
    assert preview.lifecycle is OperatorCommandLifecycle.PREVIEW_ISSUED
    result = runtime.confirm_operator_command(preview.command_id, confirmed_at=at)
    assert result.lifecycle is OperatorCommandLifecycle.APPLIED
    projection = runtime.projection()
    assert projection.runtime_phase is RuntimePhase.OPERATING
    assert projection.dispatch_interlock_active
    after = runtime.operating_boundaries(after_sequence=before[-1].sequence)
    assert len(after) == 1
    assert not after[0].enabled
    assert after[0].observed_at is not None
    assert after[0].monotonic_seconds is not None


def test_paper_operator_stop_boundary_rolls_back_with_projection(tmp_path, monkeypatch) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    before = runtime.projection()
    cursor = runtime.operating_boundary_cursor()
    at = DomainTime(AT.value + timedelta(seconds=1))
    preview = runtime.admit_operator_command(
        OperatorCommandRequest(
            schema_version="operator-command-request/v1",
            kind=OperatorCommandKind.OPERATOR_STOP,
            operator_id="local-test",
            environment="ENGINEERING_PAPER",
            run_id=booted.seed.run_id,
            idempotency_key="rollback-stop",
            nonce="rollback-stop",
            requested_at=at,
            expires_at=DomainTime(at.value + timedelta(minutes=1)),
            disposition=StopDisposition.RETAIN_HOLDING,
        ),
        admitted_at=at,
    )

    def fail_before_commit(connection, *, before, after):
        assert before and not after
        connection.execute("INSERT INTO runtime_operating_boundary (enabled) VALUES (0)")
        raise RuntimeError("injected boundary commit failure")

    monkeypatch.setattr(runtime, "_commit_operating_transition", fail_before_commit)
    with pytest.raises(RuntimeError, match="injected boundary commit failure"):
        runtime.confirm_operator_command(preview.command_id, confirmed_at=at)
    assert runtime.projection() == before
    assert runtime.operating_boundaries(after_sequence=cursor) == ()


def test_disabled_boundary_is_sampled_before_commit_and_survives_scheduling_delay(
    tmp_path, monkeypatch
) -> None:
    import gridlab.runtime.isolated as isolated

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    cursor = runtime.operating_boundary_cursor()
    clock = SimpleNamespace(seconds=2.0)
    monkeypatch.setattr(isolated, "time", SimpleNamespace(monotonic=lambda: clock.seconds))

    class DelayedCommit:
        def __init__(self, connection):
            self.connection = connection
            self.commits = 0

        def execute(self, *args):
            return self.connection.execute(*args)

        def commit(self):
            self.commits += 1
            clock.seconds = 3.0
            self.connection.commit()
            clock.seconds = 13.0

    with runtime._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        delayed = DelayedCommit(connection)
        runtime._commit_operating_transition(delayed, before=True, after=False)
    (boundary,) = runtime.operating_boundaries(after_sequence=cursor)
    assert delayed.commits == 1
    assert boundary.monotonic_seconds == 2.0
    assert boundary.monotonic_seconds <= 3.0
    assert boundary.clock_domain == isolated._OPERATING_CLOCK_DOMAIN


def test_missing_start_evidence_does_not_prevent_frozen_recovery(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    with booted.runtime._connect() as connection:
        connection.execute("DELETE FROM runtime_operating_boundary")
    with pytest.raises(RuntimeError, match="no durable enabled START"):
        booted.runtime.operating_start_certificate()
    recovered = booted.runtime.recover(recovered_at=DomainTime(AT.value + timedelta(seconds=2)))
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.dispatch_interlock_active


@pytest.mark.parametrize("external_signal", [False, True])
def test_runner_certifies_timer_freeze_but_not_unobserved_stop_signal(
    tmp_path, external_signal
) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    stop = threading.Event()
    interval = BinanceOperatingInterval(clock=lambda: DomainTime(AT.value + timedelta(seconds=2)))
    runner = BinancePublicRuntimeRunner(
        connector=None,
        ingress=SimpleNamespace(bind_generation=lambda record: None),
        runtime=booted.runtime,
        clock=lambda: DomainTime(AT.value + timedelta(seconds=2)),
    )

    def records():
        if external_signal:
            stop.set()
        else:
            assert stop.wait(5)
        yield from ()

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=stop,
        max_records=10,
        max_seconds=0.1,
        records=records(),
        initial_generation=booted.generation,
        operating_interval=interval,
    )
    assert booted.runtime.projection().runtime_phase is RuntimePhase.FROZEN_READY
    if external_signal:
        assert result.stop_reason == "operator_stop"
        assert not interval.certified
    else:
        assert result.stop_reason == "time_budget"
        assert interval.certified
        assert interval.seconds >= 0.1


def test_unobserved_stop_before_durable_freeze_cannot_certify_duration(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    stop = threading.Event()
    at = DomainTime(AT.value + timedelta(seconds=2))
    interval = BinanceOperatingInterval(clock=lambda: at)
    runner = BinancePublicRuntimeRunner(
        connector=None,
        ingress=SimpleNamespace(bind_generation=lambda record: None),
        runtime=booted.runtime,
        clock=lambda: at,
    )

    def records():
        stop.set()
        assert booted.runtime.freeze_operation(stopped_at=at)
        yield from ()

    runner.run(
        operator_start_confirmed=True,
        stop_event=stop,
        max_records=10,
        max_seconds=10,
        records=records(),
        initial_generation=booted.generation,
        operating_interval=interval,
    )
    assert not interval.certified
    assert booted.runtime.projection().runtime_phase is RuntimePhase.FROZEN_READY


@pytest.mark.parametrize("transition", ["stop", "freeze", "unknown-domain"])
def test_paper_runner_uses_independent_disabled_boundary(tmp_path, transition, monkeypatch) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    ready = threading.Event()
    stopped = threading.Event()
    errors = []
    boundary = []
    released = []
    disabled_committed = []
    start = runtime.operating_boundaries(after_sequence=0)[-1]
    assert start.enabled
    at = DomainTime(AT.value + timedelta(seconds=1))

    def operator() -> None:
        try:
            assert ready.wait(5)
            cursor = runtime.operating_boundary_cursor()
            if transition in {"stop", "unknown-domain"}:
                if transition == "unknown-domain":
                    import gridlab.runtime.isolated as isolated

                    monkeypatch.setattr(isolated, "_OPERATING_CLOCK_DOMAIN", "different-process")
                request = OperatorCommandRequest(
                    schema_version="operator-command-request/v1",
                    kind=OperatorCommandKind.OPERATOR_STOP,
                    operator_id="local-test",
                    environment="ENGINEERING_PAPER",
                    run_id=booted.seed.run_id,
                    idempotency_key="independent-stop",
                    nonce="independent-stop",
                    requested_at=at,
                    expires_at=DomainTime(at.value + timedelta(minutes=1)),
                    disposition=StopDisposition.RETAIN_HOLDING,
                )
                preview = runtime.admit_operator_command(request, admitted_at=at)
                result = runtime.confirm_operator_command(preview.command_id, confirmed_at=at)
                assert result.lifecycle is OperatorCommandLifecycle.APPLIED
            else:
                _admit_fill(booted)
                entry = runtime.process_next(
                    committed_at=DomainTime(AT.value + timedelta(milliseconds=920))
                )
                assert entry is not None
                assert entry.projection.safety_posture is SafetyPosture.FROZEN
            disabled_committed.append(time.monotonic())
            boundary.extend(runtime.operating_boundaries(after_sequence=cursor))
            projection = runtime.projection()
            assert projection.runtime_phase is RuntimePhase.OPERATING
            assert projection.dispatch_interlock_active
        except Exception as exc:
            errors.append(exc)
        finally:
            stopped.set()

    def records():
        ready.set()
        assert stopped.wait(5)
        time.sleep(0.2)
        released.append(time.monotonic())
        yield from ()

    def clock():
        return DomainTime(AT.value + timedelta(seconds=2))

    interval = BinanceOperatingInterval(clock=clock)
    runner = BinancePublicRuntimeRunner(
        connector=None,
        ingress=SimpleNamespace(bind_generation=lambda record: None),
        runtime=runtime,
        clock=clock,
    )
    worker = threading.Thread(target=operator)
    worker.start()
    before_runner = time.monotonic()
    try:
        options = dict(
            operator_start_confirmed=True,
            stop_event=threading.Event(),
            max_records=10,
            max_seconds=10,
            records=records(),
            initial_generation=booted.generation,
            operating_interval=interval,
        )
        if transition == "unknown-domain":
            with pytest.raises(RuntimeError, match="operating-boundary"):
                runner.run(**options)
            result = None
        else:
            result = runner.run(**options)
    finally:
        worker.join(timeout=5)
    assert not worker.is_alive()
    assert not errors
    assert len(boundary) == 1
    if transition == "unknown-domain":
        assert not interval.certified
        assert runtime.projection().runtime_phase is RuntimePhase.FROZEN_READY
        return
    assert result is not None
    assert result.stop_reason == "runtime_disabled"
    assert interval.certified
    assert interval._started_monotonic >= before_runner
    assert boundary[0].monotonic_seconds <= disabled_committed[0]
    assert interval.seconds <= disabled_committed[0] - before_runner
    assert interval.ended_at == boundary[0].observed_at
    assert released[0] - boundary[0].monotonic_seconds >= 0.2


def test_current_safety_derives_capital_once_per_market_observation(tmp_path, monkeypatch) -> None:
    from gridlab.runtime import isolated, paper_current_safety

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 26):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted

    calls = 0
    derive_capital = paper_current_safety.build_paper_capital_commitment_facts

    def measured_capital(*args, **kwargs):
        nonlocal calls
        calls += 1
        return derive_capital(*args, **kwargs)

    monkeypatch.setattr(
        isolated, "build_paper_capital_commitment_facts", measured_capital, raising=False
    )
    monkeypatch.setattr(
        paper_current_safety, "build_paper_capital_commitment_facts", measured_capital
    )
    entries = booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
    assert len(entries) == 2
    assert all(entry.projection.paper_safety_runtime_state is not None for entry in entries)
    assert calls == len(entries)


def test_batch_reuses_simulator_state_without_losing_market_observations(
    tmp_path, monkeypatch
) -> None:
    from gridlab.runtime.paper_store import EngineeringPaperSnapshotStore

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 28):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted

    loads = 0
    original_load = EngineeringPaperSnapshotStore._load_owned_engine

    def measured_load(store, owner):
        nonlocal loads
        loads += 1
        return original_load(store, owner)

    monkeypatch.setattr(EngineeringPaperSnapshotStore, "_load_owned_engine", measured_load)
    entries = booted.runtime.process_next_batch(max_items=4, clock=lambda: at)
    assert len(entries) == 4
    assert all(
        entry.projection.paper_safety_runtime_state.processing_sequence == entry.processing_sequence
        for entry in entries
    )
    assert loads < 2 * len(entries)
    with booted.runtime._connect() as connection:
        snapshot = EngineeringPaperSnapshotStore(
            connection,
            profile=booted.profile,
            run_context=booted.context,
            run_identity=booted.profile.bind_run(
                run_id=booted.context.run_id,
                market_data_generation_identity=booted.generation.source_identity,
            ),
            market_data_generation_identity=booted.generation.source_identity,
            execution_policy=booted.execution_policy,
        ).load()
    assert snapshot is not None
    assert tuple(entry.item.market_event.aggregate_id for entry in entries) == (24, 25, 26, 27)
    assert snapshot.engineering_seen_aggregate_ids == ()
    assert snapshot.engineering_sequences_by_generation == ((booted.generation.source_identity, 27),)
    assert not snapshot.state.fills


def test_batch_discards_simulator_mutated_before_savepoint_rollback(tmp_path, monkeypatch) -> None:
    from gridlab.runtime.paper import PaperSimulationEngine
    from gridlab.runtime.paper_store import EngineeringPaperSnapshotStore

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 26):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted

    original_process = PaperSimulationEngine.process_market_event
    failed = False

    def fail_after_mutation(simulator, event):
        nonlocal failed
        result = original_process(simulator, event)
        if not failed:
            failed = True
            raise ValueError("injected failure after simulator mutation")
        return result

    monkeypatch.setattr(PaperSimulationEngine, "process_market_event", fail_after_mutation)
    entries = booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
    assert len(entries) == 2
    assert entries[0].transition_payload["kind"] == "paper-fill-refusal/v1"
    assert entries[0].projection.dispatch_interlock_active
    with booted.runtime._connect() as connection:
        snapshot = EngineeringPaperSnapshotStore(
            connection,
            profile=booted.profile,
            run_context=booted.context,
            run_identity=booted.profile.bind_run(
                run_id=booted.context.run_id,
                market_data_generation_identity=booted.generation.source_identity,
            ),
            market_data_generation_identity=booted.generation.source_identity,
            execution_policy=booted.execution_policy,
        ).load()
    assert snapshot is not None
    assert "BTCEUR:24" not in snapshot.engineering_seen_aggregate_ids
    assert snapshot.engineering_sequences_by_generation == ((booted.generation.source_identity, 25),)
    assert not snapshot.state.fills


def test_savepoint_rollback_invalidates_owned_fill_transition_in_same_batch(
    tmp_path, monkeypatch
) -> None:
    import gridlab.runtime.paper_fill_economics as economics
    from gridlab.runtime.paper_store import EngineeringPaperSnapshotStore, PaperSnapshotStoreError

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    _admit_fill(booted)
    at = DomainTime(AT.value + timedelta(milliseconds=920))
    record = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price="100",
        event_time=at,
        aggregate_id=25,
    )
    assert booted.ingress.admit(record, committed_at=at).admitted
    captured = []
    original_process = EngineeringPaperSnapshotStore._process_owned_market_event

    def reject_after_fill(**kwargs):
        captured.append((kwargs["transition"], kwargs["fill"], kwargs["market"]))
        raise ValueError("injected failure after owned fill")

    def check_after_rollback(store, *args):
        if captured:
            transition, fill, market = captured[0]
            with pytest.raises(PaperSnapshotStoreError, match="not the owned market transition"):
                transition.assert_bound(fill, market)
        return original_process(store, *args)

    monkeypatch.setattr(economics, "_paper_fill_batch_from_owned_transition", reject_after_fill)
    monkeypatch.setattr(
        EngineeringPaperSnapshotStore, "_process_owned_market_event", check_after_rollback
    )
    entries = booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
    assert len(entries) == 2
    assert len(captured) == 1
    assert entries[0].transition_payload["kind"] == "paper-fill-refusal/v1"
    assert not booted.runtime.allocation_projection().fills


def test_batch_rejects_changed_simulator_snapshot_and_rolls_back(tmp_path, monkeypatch) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 26):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    prior = booted.runtime.projection()
    original_safety = booted.runtime._build_current_paper_safety_in_transaction
    calls = 0

    def tamper_snapshot(connection, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            connection.execute(
                "UPDATE engineering_paper_snapshots SET payload = ?",
                ('{"codec_version":"paper-snapshot-codec/v1"}',),
            )
        return original_safety(connection, **kwargs)

    monkeypatch.setattr(
        booted.runtime, "_build_current_paper_safety_in_transaction", tamper_snapshot
    )
    with pytest.raises(ValueError, match="snapshot"):
        booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
    assert booted.runtime.projection() == prior
    assert len(booted.runtime.pending_ingress()) == 2
    monkeypatch.setattr(
        booted.runtime, "_build_current_paper_safety_in_transaction", original_safety
    )
    assert len(booted.runtime.process_next_batch(max_items=2, clock=lambda: at)) == 2


def test_current_safety_selection_is_bounded_across_transactions(tmp_path, monkeypatch) -> None:
    import gridlab.runtime.isolated as isolated

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    in_safety = False
    counts = []
    decodes = 0
    original_safety = booted.runtime._build_current_paper_safety_in_transaction
    original_decode = isolated._decode_ingress_item

    def measured_safety(*args, **kwargs):
        nonlocal in_safety, decodes
        decodes = 0
        in_safety = True
        try:
            return original_safety(*args, **kwargs)
        finally:
            in_safety = False
            counts.append(decodes)

    def measured_decode(payload):
        nonlocal decodes
        if in_safety:
            decodes += 1
        return original_decode(payload)

    monkeypatch.setattr(
        booted.runtime, "_build_current_paper_safety_in_transaction", measured_safety
    )
    monkeypatch.setattr(isolated, "_decode_ingress_item", measured_decode)
    for aggregate_id in range(24, 46):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
        assert booted.runtime.process_next(committed_at=at) is not None

    assert len(counts) == 22
    assert counts[-1] <= counts[0] + 2


def test_current_safety_does_not_select_future_admitted_depth(tmp_path, monkeypatch) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    aggregate = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price="100",
        event_time=at,
        aggregate_id=24,
    )
    assert booted.ingress.admit(aggregate, committed_at=at).admitted
    depth = _depth_item_at(event_time=at, received_time=at, source_sequence=1003)
    event = CanonicalEvent.create(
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
    depth = replace(depth, event=event, market_data_generation=booted.generation)
    assert booted.runtime.admit_transport_observation(depth, committed_at=at).admitted
    observed = []
    original = booted.runtime._build_current_paper_safety_in_transaction

    def capture(*args, **kwargs):
        result = original(*args, **kwargs)
        observed.append(result.bundle.valuation_evidence.observed_at)
        return result

    monkeypatch.setattr(booted.runtime, "_build_current_paper_safety_in_transaction", capture)
    assert booted.runtime.process_next(committed_at=at) is not None
    assert booted.runtime.process_next(committed_at=at) is not None
    next_aggregate = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price="100",
        event_time=at,
        aggregate_id=25,
    )
    assert booted.ingress.admit(next_aggregate, committed_at=at).admitted
    assert booted.runtime.process_next(committed_at=at) is not None
    assert observed == [DomainTime(AT.value + timedelta(milliseconds=650)), at]


def test_stale_current_safety_refuses_dispatch_without_stopping_market_processing(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    stale_at = DomainTime(AT.value + timedelta(seconds=6))
    stale_trade = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price="100",
        event_time=stale_at,
        aggregate_id=24,
    )
    assert booted.ingress.admit(stale_trade, committed_at=stale_at).admitted

    refusal = booted.runtime.process_next(committed_at=stale_at)

    assert refusal is not None
    assert refusal.transition_payload["kind"] == "paper-canonical-order-decision/v1"
    assert (
        refusal.transition_payload["refusal_reason"]
        == "engineering_paper_current_safety_market_data_stale"
    )
    assert refusal.transition_payload["safety_refusal"]["reason_code"] == (
        "engineering_paper_current_safety_market_data_stale"
    )
    assert refusal.changed_commands == ()
    assert booted.runtime.projection().safety_posture is SafetyPosture.FROZEN
    assert booted.runtime.projection().dispatch_interlock_active
    assert booted.runtime.projection().runtime_phase is RuntimePhase.OPERATING

    next_at = DomainTime(stale_at.value + timedelta(seconds=1))
    fresh_depth = _depth_item_at(
        event_time=next_at,
        received_time=next_at,
        source_sequence=1003,
    )
    fresh_depth_event = CanonicalEvent.create(
        schema=fresh_depth.event.schema,
        source=fresh_depth.event.source,
        source_event_key=fresh_depth.event.source_event_key,
        source_sequence=fresh_depth.event.source_sequence,
        event_time=fresh_depth.event.event_time,
        received_time=fresh_depth.event.received_time,
        correlation_id=fresh_depth.event.correlation_id,
        causation_id=fresh_depth.event.causation_id,
        payload={
            **fresh_depth.event.payload,
            "market_data_policy_identity": booted.market_policy.identity,
        },
    )
    fresh_depth = replace(
        fresh_depth,
        event=fresh_depth_event,
        market_data_generation=booted.generation,
    )
    receipt = booted.runtime.admit_transport_observation(fresh_depth, committed_at=next_at)
    assert receipt.admitted

    continued = booted.runtime.process_next(committed_at=next_at)

    assert continued is not None
    assert booted.runtime.pending_ingress() == ()
    assert booted.runtime.projection().dispatch_interlock_active
    assert booted.runtime.projection().runtime_phase is RuntimePhase.OPERATING


@pytest.mark.parametrize("corruption", ["watermark", "generation"])
def test_current_evidence_rebuild_and_binding_refusal(tmp_path, corruption) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    with booted.runtime._connect() as connection:
        before = connection.execute("SELECT * FROM paper_current_evidence").fetchone()
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM paper_current_evidence")
        booted.runtime._rebuild_paper_current_evidence(connection)
        assert connection.execute("SELECT * FROM paper_current_evidence").fetchone() == before
        connection.commit()
        if corruption == "watermark":
            connection.execute(
                "UPDATE paper_current_evidence SET processing_watermark = processing_watermark - 1"
            )
        else:
            connection.execute(
                "UPDATE paper_current_evidence SET generation = ?",
                ("sha256:incompatible-generation",),
            )
        connection.commit()
    aggregate = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price="100",
        event_time=at,
        aggregate_id=24,
    )
    assert booted.ingress.admit(aggregate, committed_at=at).admitted
    with pytest.raises(ValueError, match="watermark"):
        booted.runtime.process_next(committed_at=at)
    assert len(booted.runtime.pending_ingress()) == 1


def test_batch_safety_does_not_redecode_unchanged_ingress_history(tmp_path, monkeypatch) -> None:
    import gridlab.runtime.isolated as isolated

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 28):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    with booted.runtime._connect() as connection:
        history_count = connection.execute(
            "SELECT count(*) FROM runtime_ingress WHERE processed = 1"
        ).fetchone()[0]

    in_safety = False
    decodes = 0
    original_safety = booted.runtime._build_current_paper_safety_in_transaction
    original_decode = isolated._decode_ingress_item

    def measured_safety(*args, **kwargs):
        nonlocal in_safety
        in_safety = True
        try:
            return original_safety(*args, **kwargs)
        finally:
            in_safety = False

    def measured_decode(payload):
        nonlocal decodes
        if in_safety:
            decodes += 1
        return original_decode(payload)

    monkeypatch.setattr(
        booted.runtime, "_build_current_paper_safety_in_transaction", measured_safety
    )
    monkeypatch.setattr(isolated, "_decode_ingress_item", measured_decode)
    entries = booted.runtime.process_next_batch(max_items=4, clock=lambda: at)
    assert len(entries) == 4
    assert all(
        entry.projection.paper_safety_runtime_state.processing_sequence == entry.processing_sequence
        for entry in entries
    )
    # Three selected historical facts are decoded again for each later decision.
    assert decodes <= history_count + 16


def test_recovery_audits_historical_ingress_mutation(tmp_path, monkeypatch) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 26):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    original_safety = booted.runtime._build_current_paper_safety_in_transaction
    calls = 0

    def mutate_history(connection, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            connection.execute(
                "UPDATE runtime_ingress SET item_json = ? WHERE ingress_sequence = 1",
                ("{tampered",),
            )
        return original_safety(connection, **kwargs)

    monkeypatch.setattr(
        booted.runtime, "_build_current_paper_safety_in_transaction", mutate_history
    )
    assert len(booted.runtime.process_next_batch(max_items=2, clock=lambda: at)) == 2
    monkeypatch.setattr(
        booted.runtime, "_build_current_paper_safety_in_transaction", original_safety
    )
    with pytest.raises(ValueError, match="processed Paper ingress differs from its journal"):
        booted.runtime.recover(recovered_at=at)


def test_current_evidence_rebuild_rejects_changed_historical_projection(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    with booted.runtime._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT processing_sequence, projection_json FROM runtime_journal "
            "ORDER BY processing_sequence LIMIT 1"
        ).fetchone()
        payload = json.loads(row[1])
        payload["replay_fingerprint"] = "sha256:" + "0" * 64
        connection.execute(
            "UPDATE runtime_journal SET projection_json = ? WHERE processing_sequence = ?",
            (json.dumps(payload), row[0]),
        )
        with pytest.raises(ValueError, match="journal projection"):
            booted.runtime._rebuild_paper_current_evidence(connection)
        connection.rollback()


def test_committed_batch_projection_bytes_match_journal_and_returned_state(tmp_path) -> None:
    import gridlab.runtime.isolated as isolated

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 26):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    entries = booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
    assert len(entries) == 2
    with booted.runtime._connect() as connection:
        for entry in entries:
            row = connection.execute(
                "SELECT projection_json, projection_fingerprint FROM runtime_journal "
                "WHERE processing_sequence = ?",
                (entry.processing_sequence,),
            ).fetchone()
            assert row == (
                isolated._json(isolated._encode_projection(entry.projection)),
                entry.projection.fingerprint,
            )
        assert (
            connection.execute(
                "SELECT projection_json, projection_fingerprint FROM runtime_projection"
            ).fetchone()
            == row
        )


def test_batch_revalidates_unchanged_baseline_without_reconstructing_it(tmp_path, monkeypatch):
    import gridlab.runtime.isolated as isolated

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 28):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    in_baseline_validation = False
    decodes = 0
    original_validate = booted.runtime._validate_paper_baseline_journal
    original_decode = isolated._decode_projection

    def measured_validate(*args, **kwargs):
        nonlocal in_baseline_validation
        in_baseline_validation = True
        try:
            return original_validate(*args, **kwargs)
        finally:
            in_baseline_validation = False

    def measured_decode(payload):
        nonlocal decodes
        if in_baseline_validation:
            decodes += 1
        return original_decode(payload)

    monkeypatch.setattr(booted.runtime, "_validate_paper_baseline_journal", measured_validate)
    monkeypatch.setattr(isolated, "_decode_projection", measured_decode)
    assert len(booted.runtime.process_next_batch(max_items=4, clock=lambda: at)) == 4
    assert decodes == 2


def test_batch_baseline_journal_mutation_invalidates_reuse_and_rolls_back(tmp_path, monkeypatch):
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 26):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    before = booted.runtime.projection()
    validate = booted.runtime._validate_paper_baseline_journal
    calls = 0

    def mutate(connection, baseline, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            connection.execute(
                "UPDATE runtime_journal SET transition_json = ? WHERE processing_sequence = ?",
                ("{}", baseline.processing_sequence),
            )
        return validate(connection, baseline, **kwargs)

    monkeypatch.setattr(booted.runtime, "_validate_paper_baseline_journal", mutate)
    with pytest.raises(ValueError, match="baseline journal transition identity is invalid"):
        booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
    assert booted.runtime.projection() == before
    assert len(booted.runtime.pending_ingress()) == 2
    monkeypatch.setattr(booted.runtime, "_validate_paper_baseline_journal", validate)
    assert len(booted.runtime.process_next_batch(max_items=2, clock=lambda: at)) == 2


def test_batch_reuses_exact_just_written_safety_projection(tmp_path, monkeypatch):
    import gridlab.runtime.isolated as isolated

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 28):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    in_validation = False
    decodes = 0
    validate = booted.runtime._validate_paper_safety_runtime_state_journal
    decode = isolated._decode_projection

    def measured_validate(*args, **kwargs):
        nonlocal in_validation
        in_validation = True
        try:
            return validate(*args, **kwargs)
        finally:
            in_validation = False

    def measured_decode(payload):
        nonlocal decodes
        if in_validation:
            decodes += 1
        return decode(payload)

    monkeypatch.setattr(
        booted.runtime, "_validate_paper_safety_runtime_state_journal", measured_validate
    )
    monkeypatch.setattr(isolated, "_decode_projection", measured_decode)
    assert len(booted.runtime.process_next_batch(max_items=4, clock=lambda: at)) == 4
    assert decodes == 1


def test_batch_safety_journal_mutation_invalidates_reuse_and_rolls_back(tmp_path, monkeypatch):
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 26):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    before = booted.runtime.projection()
    validate = booted.runtime._validate_paper_safety_runtime_state_journal
    calls = 0

    def mutate(connection, state, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            connection.execute(
                "UPDATE runtime_journal SET projection_json = ? WHERE processing_sequence = ?",
                ("{}", state.processing_sequence),
            )
        return validate(connection, state, **kwargs)

    monkeypatch.setattr(booted.runtime, "_validate_paper_safety_runtime_state_journal", mutate)
    with pytest.raises((KeyError, ValueError)):
        booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
    assert booted.runtime.projection() == before
    assert len(booted.runtime.pending_ingress()) == 2
    monkeypatch.setattr(booted.runtime, "_validate_paper_safety_runtime_state_journal", validate)
    assert len(booted.runtime.process_next_batch(max_items=2, clock=lambda: at)) == 2


def test_batch_reuses_exact_just_written_runtime_projection(tmp_path, monkeypatch):
    import gridlab.runtime.isolated as isolated

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 28):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    in_projection = False
    decodes = 0
    projection = booted.runtime._projection
    decode = isolated._decode_projection

    def measured_projection(*args, **kwargs):
        nonlocal in_projection
        in_projection = True
        try:
            return projection(*args, **kwargs)
        finally:
            in_projection = False

    def measured_decode(payload):
        nonlocal decodes
        if in_projection:
            decodes += 1
        return decode(payload)

    monkeypatch.setattr(booted.runtime, "_projection", measured_projection)
    monkeypatch.setattr(isolated, "_decode_projection", measured_decode)
    assert len(booted.runtime.process_next_batch(max_items=4, clock=lambda: at)) == 4
    assert decodes == 4


def test_batch_runtime_projection_mutation_invalidates_reuse_and_rolls_back(tmp_path, monkeypatch):
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 26):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    before = booted.runtime.projection()
    projection = booted.runtime._projection
    calls = 0

    def mutate(connection, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            connection.execute("UPDATE runtime_projection SET projection_json = '{}'")
        return projection(connection, **kwargs)

    monkeypatch.setattr(booted.runtime, "_projection", mutate)
    with pytest.raises((KeyError, ValueError)):
        booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
    assert booted.runtime.projection() == before
    assert len(booted.runtime.pending_ingress()) == 2
    monkeypatch.setattr(booted.runtime, "_projection", projection)
    assert len(booted.runtime.process_next_batch(max_items=2, clock=lambda: at)) == 2


def test_paper_fifo_and_backpressure_use_pending_ingress_index(tmp_path):
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    queries = (
        "SELECT ingress_sequence, item_json, item_id FROM runtime_ingress "
        "WHERE processed = 0 ORDER BY ingress_sequence LIMIT 1",
        "SELECT COUNT(*), COALESCE(SUM(item_bytes), 0), MIN(admitted_at) "
        "FROM runtime_ingress WHERE processed = 0",
    )
    with booted.runtime._connect() as connection:
        for query in queries:
            plan = connection.execute("EXPLAIN QUERY PLAN " + query).fetchall()
            assert any("runtime_ingress_pending_idx" in row[3] for row in plan), plan


def test_full_paper_market_batch_retains_every_trade_and_its_order(tmp_path, monkeypatch):
    from gridlab.runtime import isolated

    original_ingress_policy = ingress_policy
    monkeypatch.setitem(
        globals(), "ingress_policy",
        lambda: original_ingress_policy(max_items=224, max_bytes=2 * 1024 * 1024),
    )
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    previous_allocation = booted.runtime.allocation_projection()
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    from gridlab.runtime import engineering_context

    compute = engineering_context.content_identity
    run_hashes = 0

    def count_identity(namespace, value):
        nonlocal run_hashes
        if namespace == "engineering-paper-run-context/v1":
            run_hashes += 1
        return compute(namespace, value)

    monkeypatch.setattr(engineering_context, "content_identity", count_identity)
    records = tuple(
        _later_aggregate_trade_record(
            generation=booted.generation, policy=booted.market_policy, price="200",
            event_time=at, aggregate_id=aggregate_id,
        )
        for aggregate_id in range(24, 216)
    )
    assert all(
        receipt.admitted for receipt in booted.ingress.admit_batch(records, clock=lambda: at)
    )
    decode_intent = isolated._decode_intent
    decode_ingress = isolated._decode_ingress_item
    decoded_intents = 0
    decoded_burst_items = 0
    aggregate_ids = {record.observation.aggregate_trade.aggregate_id for record in records}

    def count_decode(payload):
        nonlocal decoded_intents
        decoded_intents += 1
        return decode_intent(payload)

    def count_ingress_decode(payload):
        nonlocal decoded_burst_items
        decoded = decode_ingress(payload)
        observation = decoded.aggregate_trade_observation
        if observation and observation.observation.aggregate_trade.aggregate_id in aggregate_ids:
            decoded_burst_items += 1
        return decoded

    monkeypatch.setattr(isolated, "_decode_intent", count_decode)
    monkeypatch.setattr(isolated, "_decode_ingress_item", count_ingress_decode)
    entries = booted.runtime.process_next_batch(max_items=len(records), clock=lambda: at)

    assert decoded_intents < len(entries)
    assert decoded_burst_items == 0
    assert run_hashes < len(records)
    assert tuple(entry.item.aggregate_trade_observation for entry in entries) == records
    assert all(not entry.projection.dispatch_interlock_active for entry in entries)
    assert tuple(booted.runtime.pending_ingress()) == ()
    assert booted.runtime.allocation_projection().fills == ()
    assert booted.runtime.allocation_projection().fingerprint == previous_allocation.fingerprint
    from gridlab.runtime.paper import PaperSimulationEngine
    from gridlab.runtime.paper_snapshot_codec import decode_snapshot

    with booted.runtime._connect() as connection:
        snapshot = decode_snapshot(connection.execute(
            "SELECT payload FROM engineering_paper_snapshots"
        ).fetchone()[0])
        mismatched_rows = connection.execute(
            """SELECT COUNT(*) FROM runtime_ingress AS ingress
               JOIN runtime_journal AS journal USING (ingress_sequence)
               WHERE journal.processing_sequence >= ? AND ingress.item_json != journal.item_json""",
            (entries[0].processing_sequence,),
        ).fetchone()[0]
    assert mismatched_rows == 0
    assert snapshot.engineering_seen_aggregate_ids == ()
    assert snapshot.engineering_sequences_by_generation == ((booted.generation.source_identity, 215),)
    restored = PaperSimulationEngine.restore(snapshot)
    assert restored.process_market_event(records[0]) == ()
    assert restored.snapshot() == snapshot
    assert booted.ingress.admit(records[0], committed_at=at).duplicate


def test_paper_batch_writer_reuses_one_connection_across_durable_transactions(
    tmp_path, monkeypatch
):
    import sqlite3
    from contextlib import closing

    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    records = tuple(
        _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="200",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        for aggregate_id in range(24, 28)
    )
    connect = booted.runtime._connect
    opened = []
    with closing(connect()) as connection:
        expected_mode = connection.execute("PRAGMA journal_mode").fetchone()
        expected_sync = connection.execute("PRAGMA synchronous").fetchone()

    def track_connection():
        connection = connect()
        opened.append(connection)
        return connection

    monkeypatch.setattr(booted.runtime, "_connect", track_connection)
    with closing(sqlite3.connect(booted.path)) as reader, booted.runtime.paper_batch_writer():
        for page in (records[:2], records[2:]):
            receipts = booted.ingress.admit_batch(page, clock=lambda: at)
            assert all(receipt.admitted for receipt in receipts)
            assert reader.execute(
                "SELECT COUNT(*) FROM runtime_ingress WHERE processed = 0"
            ).fetchone() == (2,)
            times = iter((at,))

            def interrupted_clock():
                try:
                    return next(times)
                except StopIteration:
                    raise RuntimeError("interrupted batch") from None

            with pytest.raises(RuntimeError, match="interrupted batch"):
                booted.runtime.process_next_batch(max_items=2, clock=interrupted_clock)
            assert reader.execute(
                "SELECT COUNT(*) FROM runtime_ingress WHERE processed = 0"
            ).fetchone() == (2,)
            entries = booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
            assert tuple(entry.item.aggregate_trade_observation for entry in entries) == page
            assert reader.execute(
                "SELECT COUNT(*) FROM runtime_ingress WHERE processed = 0"
            ).fetchone() == (0,)
        (writer,) = opened
        assert writer.execute("PRAGMA journal_mode").fetchone() == expected_mode
        assert writer.execute("PRAGMA synchronous").fetchone() == expected_sync
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        writer.execute("SELECT 1")
    assert booted.ingress.admit(records[0], committed_at=at).duplicate


def test_batch_rejects_ingress_row_changed_after_admission(tmp_path):
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    record = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price="200",
        event_time=at,
        aggregate_id=24,
    )
    (receipt,) = booted.ingress.admit_batch((record,), clock=lambda: at)
    assert receipt.admitted
    before = booted.runtime.projection()
    with booted.runtime._connect() as connection:
        (original_json,) = connection.execute(
            "SELECT item_json FROM runtime_ingress WHERE ingress_sequence = ?",
            (receipt.ingress_sequence,),
        ).fetchone()
        connection.execute(
            "UPDATE runtime_ingress SET item_json = '{}' WHERE ingress_sequence = ?",
            (receipt.ingress_sequence,),
        )
    with pytest.raises((KeyError, ValueError)):
        booted.runtime.process_next_batch(max_items=1, clock=lambda: at)
    assert booted.runtime.projection() == before
    with booted.runtime._connect() as connection:
        connection.execute(
            "UPDATE runtime_ingress SET item_json = ? WHERE ingress_sequence = ?",
            (original_json, receipt.ingress_sequence),
        )
    (entry,) = booted.runtime.process_next_batch(max_items=1, clock=lambda: at)
    assert entry.item.aggregate_trade_observation == record
    assert booted.ingress.admit(record, committed_at=at).duplicate


def test_batch_revalidates_changed_outbox_rows(tmp_path, monkeypatch):
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 26):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="200",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    before = booted.runtime.projection()
    process = booted.runtime.process_next

    def corrupt_outbox_after_first_trade(**kwargs):
        entry = process(**kwargs)
        if entry.processing_sequence == before.processing_sequence + 1:
            kwargs["_paper_safety_batch_history"].connection.execute(
                "UPDATE runtime_outbox SET intent_json = '{}'"
            )
        return entry

    monkeypatch.setattr(booted.runtime, "process_next", corrupt_outbox_after_first_trade)
    with pytest.raises((KeyError, ValueError)):
        booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
    assert booted.runtime.projection() == before
    assert len(booted.runtime.pending_ingress()) == 2
    monkeypatch.setattr(booted.runtime, "process_next", process)
    assert len(booted.runtime.process_next_batch(max_items=2, clock=lambda: at)) == 2


def test_batch_mutated_cached_projection_is_reconstructed_from_storage(tmp_path, monkeypatch):
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    at = DomainTime(AT.value + timedelta(milliseconds=900))
    for aggregate_id in range(24, 26):
        record = _later_aggregate_trade_record(
            generation=booted.generation,
            policy=booted.market_policy,
            price="100",
            event_time=at,
            aggregate_id=aggregate_id,
        )
        assert booted.ingress.admit(record, committed_at=at).admitted
    expected_lifecycle = booted.runtime.projection().grid_lifecycle
    process = booted.runtime.process_next
    calls = 0

    def mutate_cached(**kwargs):
        nonlocal calls
        entry = process(**kwargs)
        calls += 1
        if calls == 1:
            object.__setattr__(entry.projection, "grid_lifecycle", "TAMPERED")
        return entry

    monkeypatch.setattr(booted.runtime, "process_next", mutate_cached)
    entries = booted.runtime.process_next_batch(max_items=2, clock=lambda: at)
    assert len(entries) == 2
    assert entries[1].projection.grid_lifecycle == expected_lifecycle
    assert booted.runtime.projection().grid_lifecycle == expected_lifecycle


def test_process_next_emits_canonical_paper_orders_after_confirmed_start_and_recovers_frozen(
    tmp_path,
) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    seed = booted.seed
    profile = booted.profile
    context = booted.context
    execution_policy = booted.execution_policy
    capital_policy = booted.capital_policy
    safety_policy = booted.safety_policy
    market_policy = booted.market_policy
    path = booted.path
    commands = booted.commands
    entry = booted.entry
    receipt = booted.receipt
    ingress = booted.ingress
    record = booted.record
    accepted_order = booted.accepted_order
    _admit_fresh_adaptation(runtime, event_time=DomainTime(AT.value + timedelta(milliseconds=850)))
    fill_record, fill_ingress, fill_receipt = _admit_fill(booted)
    fill_entry = runtime.process_next(
        committed_at=DomainTime(AT.value + timedelta(milliseconds=920))
    )
    assert fill_entry is not None
    initial_command_ids = {command.command_id for command in commands}
    follow_on_commands = tuple(
        command
        for command in fill_entry.changed_commands
        if command.intent.command_kind.value == "PLACE_RUNG_ORDER"
        and command.command_id not in initial_command_ids
    )
    assert len(follow_on_commands) == 1, (
        "a canonical full BUY fill must produce its paired SELL through the online runtime; "
        f"transition={fill_entry.transition_payload!r}"
    )
    follow_on = follow_on_commands[0].intent.online_order_intent
    assert follow_on is not None
    assert (follow_on.role, follow_on.side) == ("paired_sell", "SELL")
    assert follow_on.origin_order_id == accepted_order.order_id
    assert follow_on.inventory_lot_id is not None
    assert follow_on.paired_obligation_id is not None
    canonical_fill = runtime.allocation_projection().fills[-1]
    assert fill_entry.transition_payload["decision_cause"]["kind"] == "FILL"
    assert fill_entry.transition_payload["decision_cause"]["fill_id"] == canonical_fill.fill_id

    with runtime._connect() as connection:
        persisted = connection.execute(
            "SELECT processed, processing_sequence FROM runtime_ingress WHERE item_id = ?",
            (receipt.item_id,),
        ).fetchone()
        outbox_ids = {
            row[0] for row in connection.execute("SELECT command_id FROM runtime_outbox").fetchall()
        }
        journal_row = connection.execute(
            "SELECT transition_json FROM runtime_journal WHERE ingress_sequence = ?",
            (receipt.ingress_sequence,),
        ).fetchone()
    assert persisted == (1, entry.processing_sequence)
    assert outbox_ids == {command.command_id for command in (*commands, *follow_on_commands)}
    assert journal_row is not None and journal_row[0] is not None
    transition = json.loads(journal_row[0])
    assert transition["kind"] == "paper-canonical-order-decision/v1"
    assert transition["evidence_authority"] == "NON_QUALIFYING"
    assert transition["profile_kind"] == "ENGINEERING_PAPER"
    assert transition["source_event_id"] == entry.item.event.event_id

    duplicate = ingress.admit(
        record, committed_at=DomainTime(AT.value + timedelta(milliseconds=800))
    )
    assert duplicate.duplicate
    assert (
        runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=800)))
        is None
    )
    duplicate_fill = fill_ingress.admit(
        fill_record, committed_at=DomainTime(AT.value + timedelta(milliseconds=930))
    )
    assert duplicate_fill.duplicate
    assert (
        runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=930)))
        is None
    )
    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        paper_capital_safety_policy=capital_policy,
        engineering_safety_source_policy=safety_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=timedelta(seconds=5),
        market_data_generation_identity=GENERATION_ID,
        paper_market_freshness_policy=market_policy,
    )
    recovered = reopened.recover(recovered_at=DomainTime(AT.value + timedelta(seconds=1)))
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.dispatch_interlock_active
    assert reopened.command_states() == runtime.command_states()
    assert (
        reopened.dispatch_next(
            PaperModeAdapter(execution_policy=execution_policy, profile=profile),
            dispatched_at=DomainTime(AT.value + timedelta(seconds=1)),
        )
        is None
    )


def _snapshot_accounting(runtime):
    allocation, outbox, unprocessed = _persisted_state(runtime)
    return (
        len(allocation.fills),
        len(allocation.managed_orders),
        tuple(sorted(outbox)),
        unprocessed,
    )


def test_fill_without_fresh_adaptation_is_accounted_once_and_refuses_reaction(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    commands_before = tuple(sorted(command.command_id for command in runtime.command_states()))
    _record_fill, _ingress, receipt = _admit_fill(booted)
    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=920)))

    assert entry is not None
    payload = entry.transition_payload
    assert payload["kind"] == "paper-canonical-order-decision/v1"
    assert payload["refusal_reason"] == "paper_fresh_adaptation_observation_missing"
    assert payload["command_ids"] == []
    assert payload["paper_market_effects"]["allocation_fill_ids"]
    projection = runtime.projection()
    assert projection.safety_posture is SafetyPosture.FROZEN
    assert projection.dispatch_interlock_active
    assert tuple(sorted(c.command_id for c in runtime.command_states())) == commands_before
    allocation, outbox, unprocessed = _persisted_state(runtime)
    assert len(allocation.fills) == 1
    assert unprocessed == 0
    assert set(outbox) == set(commands_before)
    assert (
        runtime.dispatch_next(
            PaperModeAdapter(execution_policy=booted.execution_policy, profile=booted.profile),
            dispatched_at=DomainTime(AT.value + timedelta(milliseconds=940)),
        )
        is None
    )
    assert (
        runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=950)))
        is None
    )


def test_multi_order_fill_shape_is_durably_refused_without_partial_accounting(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    runtime = booted.runtime
    _admit_fresh_adaptation(runtime, event_time=DomainTime(AT.value + timedelta(milliseconds=850)))
    before = _snapshot_accounting(runtime)
    fill_record = _later_aggregate_trade_record(
        generation=booted.generation,
        policy=booted.market_policy,
        price=format(min(c.intent.price.decimal for c in booted.commands) - Decimal("1"), "f"),
        event_time=DomainTime(AT.value + timedelta(milliseconds=900)),
    )
    fill_ingress = BinancePublicMarketDataRuntimeIngress(
        runtime, policy_identity=booted.market_policy.identity
    )
    fill_ingress.bind_generation(BinanceGenerationStarted(booted.generation))
    assert fill_ingress.admit(
        fill_record, committed_at=DomainTime(AT.value + timedelta(milliseconds=910))
    ).admitted
    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=920)))

    assert entry is not None
    assert entry.transition_payload["kind"] == "paper-fill-refusal/v1"
    assert (
        entry.transition_payload["refusal_reason"]
        == "multiple_paper_fills_per_aggregate_event_are_not_supported"
    )
    after = _snapshot_accounting(runtime)
    assert after[:3] == before[:3]
    assert after[3] == 0
    projection = runtime.projection()
    assert projection.safety_posture is SafetyPosture.FROZEN
    assert projection.dispatch_interlock_active
    assert (
        runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=930)))
        is None
    )


def test_runtime_refuses_base_asset_fee_policy_before_any_effect(tmp_path) -> None:
    booted = _boot_runtime_with_accepted_initial_buy(tmp_path)
    base_fee_policy = replace(booted.execution_policy, fee_asset="BTC")
    base_fee_profile = replace(booted.profile, simulator_identity=base_fee_policy.identity)
    with pytest.raises(ValueError, match="only quote-asset fees"):
        SQLiteModeIsolatedRuntime(
            tmp_path / "base-fee.sqlite3",
            seed=booted.seed,
            ingress_policy=ingress_policy(),
            engineering_profile=base_fee_profile,
            engineering_run_context=engineering_run_context(base_fee_profile, booted.seed.run_id),
            engineering_execution_policy=base_fee_policy,
            paper_capital_safety_policy=replace(
                booted.capital_policy, simulator_policy_identity=base_fee_policy.identity
            ),
            engineering_safety_source_policy=booted.safety_policy,
            paper_liquidation_cost_policy=_cost_policy(),
            paper_valuation_maximum_age=timedelta(seconds=5),
            market_data_generation_identity=GENERATION_ID,
            paper_market_freshness_policy=booted.market_policy,
        )
