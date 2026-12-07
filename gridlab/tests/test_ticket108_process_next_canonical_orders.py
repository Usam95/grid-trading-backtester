from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from types import SimpleNamespace

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical.events import CanonicalEvent, DomainTime
from gridlab.canonical.safety import SafetyPosture
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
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


def _later_aggregate_trade_record(*, generation, policy, price: str, event_time: DomainTime):
    """Build distinct exact REST evidence for a later full Paper fill."""
    source = _record()
    trade = replace(
        source.observation.aggregate_trade,
        source_event_key="BTCEUR@aggTrade:24",
        source_sequence=24,
        aggregate_id=24,
        first_trade_id=47,
        last_trade_id=48,
        trade_time=event_time,
        received_time=event_time,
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
    request_started_at = DomainTime(event_time.value - timedelta(milliseconds=500))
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
                "response_received_at": event_time,
                "request_duration_seconds": 0.5,
                "source_payload_sha256": page_hash,
            },
        ),
        requested_from_id=trade.aggregate_id,
        request_started_at=request_started_at,
        response_received_at=event_time,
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
    tmp_path, *, initial_base: str = "0", initial_quote_holdings: str = "200"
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
        max_open_orders=10,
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
