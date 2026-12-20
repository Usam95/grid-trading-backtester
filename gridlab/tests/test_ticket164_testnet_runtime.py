from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import sqlite3

import _ticket22_fixtures as f
import pytest
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import PriorDecisionEvidence
from gridlab.canonical.candle_simulation import build_observation_from_closed_candles
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.canonical.safety import EvidenceCondition
from gridlab.canonical.initial_epoch import (
    BootstrapEvidence,
    PlanAdmissionContext,
    derive_initial_epoch,
)
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.contracts import (
    AdapterDispatchResult,
    CommandAcknowledgement,
    CommandDispatchObservation,
    CommandIntentKind,
    IngressItemKind,
    RuntimeIngressItem,
    TestnetAccountState,
    TestnetAssetBalance,
    TestnetDiagnosticQuoteEvidenceV1,
    TestnetDiagnosticReadinessV1,
    TestnetExecution,
    TestnetFillConsequenceDisposition as FillConsequenceDisposition,
    TestnetFillConsequenceResolutionV1 as FillConsequenceResolutionV1,
    TestnetFeeReserveV1,
    TestnetLossValuationV1,
    TestnetOrderUpdate,
    TestnetRunLimitsV1,
    TestnetRuntimeContextV1,
    TestnetSafetyAccountingSnapshotV1,
    TestnetUnresolvedFinancialFactV1,
    VenueOrderState,
    make_adaptation_ingress_item,
)
from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime
from gridlab.runtime.market_data import BestBidOffer, MarketDataGeneration, MarketKline
from gridlab.accounting.allocation import Account, ReservationState
from gridlab.runtime.testnet import (
    BinanceTestnetCredential,
    TestnetAccountMarker,
    TestnetGeneration,
    managed_client_order_id,
)
from gridlab.runtime.isolated import (
    OperatorCommandKind,
    OperatorCommandRequest,
)


def exact(value: str, kind: str = "native_asset_quantity") -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def digest(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    ("disposition", "retryable"),
    (
        (FillConsequenceDisposition.DEFERRED, True),
        (FillConsequenceDisposition.REFUSED, False),
        (FillConsequenceDisposition.NOT_ELIGIBLE, False),
    ),
)
def test_ticket164_blocked_fill_consequence_requires_durable_reason(
    disposition: FillConsequenceDisposition,
    retryable: bool,
) -> None:
    with pytest.raises(ValueError, match="requires a durable reason"):
        FillConsequenceResolutionV1(
            schema_version="testnet-fill-consequence-resolution/v1",
            managed_order_id=digest("managed-order"),
            source_execution_identity=None,
            disposition=disposition,
            reason=None,
            intent=None,
            attempt_count=0,
            retryable=retryable,
            evaluated_at=DomainTime(f.BOUNDARY),
        )


def _fresh_safety(evaluation, at: DomainTime, *, venue_evidence_id: str | None = None):
    return replace(
        evaluation,
        decision_time=at,
        venue_evidence_id=venue_evidence_id or evaluation.venue_evidence_id,
        freshness=tuple(
            replace(
                item,
                condition=EvidenceCondition.HEALTHY,
                observed_at=at,
            )
            for item in evaluation.freshness
        ),
    )


def _origin_marker(boundary: DomainTime | None = None) -> TestnetAccountMarker:
    marker_time = boundary.value if boundary is not None else f.BOUNDARY
    return TestnetAccountMarker(
        schema_version="testnet-account-marker/v1",
        account_type="SPOT",
        update_time_ms=int(marker_time.timestamp() * 1000),
        known_order_ids=(),
        balances_digest=digest("ticket164:origin-balances"),
    )


def _testnet_generation(marker: TestnetAccountMarker | None = None) -> TestnetGeneration:
    origin = marker or _origin_marker()
    credential = _credential()
    fingerprint = credential.credential_fingerprint
    vault_version = "fixture-version-1"
    generation_id = content_identity(
        "testnet-credential-generation/v1",
        {
            "credential_fingerprint": fingerprint,
            "key_vault_version": vault_version,
            "origin_marker_id": origin.marker_id,
            "predecessor_generation_id": None,
        },
    )
    return TestnetGeneration(
        schema_version="testnet-credential-generation/v1",
        generation_id=generation_id,
        credential_fingerprint=fingerprint,
        key_vault_version=vault_version,
        origin_marker_id=origin.marker_id,
        established_at=DomainTime(
            datetime.fromtimestamp(origin.update_time_ms / 1000, tz=timezone.utc)
        ),
        predecessor_generation_id=None,
        reset_detected=False,
    )


def _credential() -> BinanceTestnetCredential:
    return BinanceTestnetCredential(
        api_key="recorded-testnet-key",
        api_secret="recorded-testnet-secret",
        key_vault_version="fixture-version-1",
    )


def _limits() -> TestnetRunLimitsV1:
    return TestnetRunLimitsV1(
        schema_version="testnet-run-limits/v1",
        purpose="order_lifecycle_smoke",
        max_open_managed_orders=1,
        max_new_placement_intents=2,
        max_order_quote_notional=exact("25", "quote_quantity"),
        max_cumulative_quote_notional=exact("50", "quote_quantity"),
        max_managed_capital_quote_equivalent=exact("55", "quote_quantity"),
        fee_headroom_quote_equivalent=exact("5", "quote_quantity"),
        readiness_deadline_seconds=300,
        active_duration_seconds=300,
    )


def _strategy_limits() -> TestnetRunLimitsV1:
    return TestnetRunLimitsV1(
        schema_version="testnet-run-limits/v1",
        purpose="strategy_run",
        max_open_managed_orders=4,
        max_new_placement_intents=8,
        max_order_quote_notional=exact("25", "quote_quantity"),
        max_cumulative_quote_notional=None,
        max_managed_capital_quote_equivalent=exact("100", "quote_quantity"),
        fee_headroom_quote_equivalent=exact("5", "quote_quantity"),
        readiness_deadline_seconds=300,
        active_duration_seconds=300,
    )


def _seed(
    boundary: DomainTime | None = None,
    *,
    adaptation_policy=None,
    observation=None,
    rung_count: int = 3,
    maximum_quote_capital: str = "55",
    minimum_notional: str | None = None,
):
    legacy = f.active_fixture()
    configuration = replace(
        legacy.epoch.configuration,
        symbol="BTCUSDT",
        quote_asset="USDT",
        rung_count=rung_count,
        fixed_quote_principal=exact("10", "quote_quantity"),
        maximum_quote_capital=exact(maximum_quote_capital, "quote_quantity"),
        fee_reserve=exact("5", "quote_quantity"),
    )
    if adaptation_policy is not None:
        configuration = replace(configuration, adaptation_policy=adaptation_policy)
    if observation is None:
        observation = legacy.epoch.observation
    rules_at_epoch = replace(legacy.epoch.venue_rules, environment="testnet")
    if minimum_notional is not None:
        rules_at_epoch = replace(
            rules_at_epoch, minimum_notional=exact(minimum_notional, "quote_quantity"),
        )
    activation = derive_initial_epoch(
        configuration=configuration,
        observation=observation,
        decision_time=observation.event_time,
        activation_price=observation.reference_price,
        derivation_causation_id=observation.observation_id,
        venue_rules=replace(rules_at_epoch, observed_at=observation.event_time),
        bootstrap_evidence=BootstrapEvidence.incomplete(),
    )
    assert activation.epoch is not None
    rules = replace(
        rules_at_epoch,
        observed_at=boundary if boundary is not None else DomainTime(f.BOUNDARY),
    )
    active_epoch = replace(activation.epoch, venue_rules=rules)
    seed = f.runtime_seed(
        environment="testnet",
        run_id=content_identity("ticket164-runtime/v1", {"symbol": "BTCUSDT"}),
    )
    return replace(
        seed,
        active_epoch=active_epoch,
        venue_rules=rules,
        admission_context=PlanAdmissionContext.initial(),
    )


class _RecordedTestnetAdapter:
    environment = "testnet"

    def __init__(self, *, ambiguous_submission: bool = False, environment: str = "testnet") -> None:
        self.environment = environment
        self.ambiguous_submission = ambiguous_submission
        self.calls = 0
        self.follow_on_authorizations = []

    def dispatch(
        self,
        command,
        *,
        attempt_number: int,
        dispatched_at: DomainTime,
        follow_on_authorization=None,
    ):
        self.calls += 1
        self.follow_on_authorizations.append(follow_on_authorization)
        if self.ambiguous_submission:
            return AdapterDispatchResult(
                schema_version="runtime-adapter-dispatch-result/v1",
                command_id=command.command_id,
                transmitted=True,
                ingress_item=None,
                reason="recorded_submit_timeout_after_transmission",
            )
        observation = CommandDispatchObservation(
            schema_version="runtime-command-dispatch-observation/v1",
            command_id=command.command_id,
            managed_order_id=command.managed_order_id,
            acknowledgement=CommandAcknowledgement.ACCEPTED,
            venue_order_id=str(100 + self.calls),
            venue_order_state=VenueOrderState.OPEN,
            observed_at=dispatched_at,
            reason="recorded_testnet_acknowledgement",
            attempt_number=attempt_number,
        )
        event = CanonicalEvent.create(
            schema=observation.schema_version,
            source=EventSource("binance-testnet", "order-acknowledgement"),
            source_event_key=f"{command.command_id}:{attempt_number}",
            source_sequence=attempt_number,
            event_time=dispatched_at,
            received_time=dispatched_at,
            correlation_id=command.correlation_id,
            causation_id=command.command_id,
            payload={
                "command_id": observation.command_id,
                "managed_order_id": observation.managed_order_id,
                "acknowledgement": observation.acknowledgement.value,
                "venue_order_id": observation.venue_order_id,
                "venue_order_state": observation.venue_order_state.value,
                "reason": observation.reason,
            },
        )
        item = RuntimeIngressItem(
            schema_version="runtime-ingress-item/v1",
            kind=IngressItemKind.COMMAND_ACKNOWLEDGEMENT,
            event=event,
            command_observation=observation,
        )
        return AdapterDispatchResult(
            schema_version="runtime-adapter-dispatch-result/v1",
            command_id=command.command_id,
            transmitted=True,
            ingress_item=item,
            reason=observation.reason,
        )


def _new_update(
    *,
    seed,
    generation_id: str,
    client_order_id: str,
    original: ExactDecimal,
    status: str,
    cumulative_base: ExactDecimal,
    cumulative_quote: ExactDecimal,
    event_time: DomainTime,
    source_key: str,
    venue_order_id: str = "101",
    account_scope_id: str = "account-scope:ticket164",
) -> TestnetOrderUpdate:
    return TestnetOrderUpdate(
        schema_version="testnet-order-update/v1",
        environment="testnet",
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        symbol=seed.active_epoch.configuration.symbol,
        client_order_id=client_order_id,
        venue_order_id=venue_order_id,
        execution_type=None,
        order_status=status,
        original_base_quantity=original,
        cumulative_base_quantity=cumulative_base,
        cumulative_quote_quantity=cumulative_quote,
        exchange_update_time=event_time,
        received_time=DomainTime(event_time.value + timedelta(milliseconds=10)),
        source_channel="user-data-stream",
        source_event_identity=source_key,
        source_payload_sha256=digest(source_key),
    )


def _new_execution(
    *,
    seed,
    generation_id: str,
    trade_id: int,
    client_order_id: str | None,
    base_quantity: ExactDecimal,
    quote_quantity: ExactDecimal,
    price: ExactDecimal,
    commission_quantity: ExactDecimal,
    commission_asset: str | None,
    event_time: DomainTime,
    channel: str,
    side: str = "BUY",
    venue_order_id: str = "101",
    account_scope_id: str = "account-scope:ticket164",
) -> TestnetExecution:
    return TestnetExecution(
        schema_version="testnet-execution/v1",
        environment="testnet",
        account_scope_id=account_scope_id,
        generation_id=generation_id,
        symbol=seed.active_epoch.configuration.symbol,
        client_order_id=client_order_id,
        venue_order_id=venue_order_id,
        trade_id=trade_id,
        side=side,
        last_base_quantity=base_quantity,
        last_quote_quantity=quote_quantity,
        last_price=price,
        commission_quantity=commission_quantity,
        commission_asset=commission_asset,
        exchange_transaction_time=event_time,
        received_time=DomainTime(event_time.value + timedelta(milliseconds=20)),
        source_channel=channel,
        source_event_identity=f"{channel}:{trade_id}",
        source_payload_sha256=digest(f"{channel}:{trade_id}"),
    )


def _short_testnet_adaptation_inputs(boundary: DomainTime):
    policy = replace(
        f.active_fixture().epoch.configuration.adaptation_policy,
        observation_window=timedelta(minutes=5),
        maximum_observation_age=timedelta(minutes=5),
    )
    current_minute = int(boundary.value.timestamp() * 1000) // 60_000 * 60_000
    last_open = current_minute - 60_000
    received_at = DomainTime(boundary.value - timedelta(milliseconds=1))
    candles = tuple(
        MarketKline(
            schema_version="market-kline/v1",
            source_event_key=f"binance-spot:BTCUSDT:kline:1m:{last_open - (4 - index) * 60_000}",
            source_sequence=last_open - (4 - index) * 60_000,
            symbol="BTCUSDT",
            interval="1m",
            open_time_ms=last_open - (4 - index) * 60_000,
            close_time_ms=last_open - (4 - index) * 60_000 + 59_999,
            event_time=DomainTime(
                datetime.fromtimestamp(
                    (last_open - (4 - index) * 60_000 + 59_999) / 1000,
                    timezone.utc,
                )
            ),
            received_time=received_at,
            open="100",
            high="101",
            low="99",
            close="100",
            volume="12",
        )
        for index in range(5)
    )
    observation = build_observation_from_closed_candles(
        policy=policy,
        candles=tuple(item.candle_bar for item in candles),
        decision_time=boundary,
        source=EventSource("binance-testnet-public", "testnet-bootstrap-kline-window"),
    )
    return policy, observation, candles


def _admit_testnet_kline(
    runtime: SQLiteModeIsolatedRuntime,
    generation: MarketDataGeneration,
    kline: MarketKline,
    *,
    committed_at: DomainTime,
) -> None:
    source_payload = json.dumps(
        {
            "stream": "btcusdt@kline_1m",
            "data": {
                "e": "kline",
                "E": int(kline.event_time.value.timestamp() * 1000),
                "s": kline.symbol,
                "k": {
                    "s": kline.symbol,
                    "i": kline.interval,
                    "t": kline.open_time_ms,
                    "T": kline.close_time_ms,
                    "o": kline.open,
                    "h": kline.high,
                    "l": kline.low,
                    "c": kline.close,
                    "v": kline.volume,
                    "x": True,
                },
            },
        },
        separators=(",", ":"),
    )
    event = CanonicalEvent.create(
        schema=kline.schema_version,
        source=EventSource("binance-testnet-public", "btcusdt@kline_1m"),
        source_event_key=kline.source_event_key,
        source_sequence=kline.source_sequence,
        event_time=kline.event_time,
        received_time=kline.received_time,
        correlation_id=generation.source_identity,
        causation_id=None,
        payload={
            "interval": kline.interval,
            "open_time_ms": kline.open_time_ms,
            "close_time_ms": kline.close_time_ms,
            "event_time_ms": int(kline.event_time.value.timestamp() * 1000),
            "open": kline.open,
            "high": kline.high,
            "low": kline.low,
            "close": kline.close,
            "volume": kline.volume,
            "source_payload": source_payload,
            "source_payload_sha256": hashlib.sha256(source_payload.encode("utf-8")).hexdigest(),
        },
    )
    receipt = runtime.admit_testnet_market_observation(
        event=event,
        market_event=kline,
        generation=generation,
        committed_at=committed_at,
    )
    assert receipt.admitted, receipt.backpressure
    runtime.process_next(committed_at=DomainTime(committed_at.value + timedelta(milliseconds=1)))


def _started_testnet_strategy_runtime(
    tmp_path,
    *,
    case: str,
    adapter: _RecordedTestnetAdapter | None = None,
    dispatch: bool = True,
    account_quote_balance: str = "50",
    unallocated_base_balance: str = "0",
    rung_count: int = 2,
    maximum_quote_capital: str = "55",
    max_new_placement_intents: int = 8,
    confirmation_safety_advance_ms: int = 0,
    active_duration_seconds: int = 300,
    minimum_notional: str | None = None,
):
    boundary = DomainTime(datetime.now(timezone.utc))
    policy, observation, klines = _short_testnet_adaptation_inputs(boundary)
    seed = _seed(
        boundary,
        adaptation_policy=policy,
        observation=observation,
        rung_count=rung_count,
        maximum_quote_capital=maximum_quote_capital,
        minimum_notional=minimum_notional,
    )
    previewed_at = DomainTime(boundary.value + timedelta(milliseconds=30))
    seed_safety = replace(
        seed.safety,
        decision_time=previewed_at,
        freshness=tuple(replace(item, observed_at=previewed_at) for item in seed.safety.freshness),
    )
    seed = replace(seed, safety=seed_safety)
    marker = _origin_marker(boundary)
    account_generation = _testnet_generation(marker)
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id=content_identity(
            "ticket164-fill-reaction-account-scope/v1", {"case": case}
        ),
        generation_id=account_generation.generation_id,
        allocation_id=content_identity("ticket164-allocation/v1", {"fill-reaction": case}),
        base_asset="BTC",
        quote_asset="USDT",
        limits=replace(
            _strategy_limits(),
            active_duration_seconds=active_duration_seconds,
            max_new_placement_intents=max_new_placement_intents,
        ),
        testnet_generation=account_generation,
        origin_account_marker=marker,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint="wss://stream.testnet.binance.vision/ws",
        subscriptions=("btcusdt@bookTicker", "btcusdt@kline_1m"),
        source_identity=content_identity("ticket164-market-generation/v1", {"fill-reaction": case}),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(boundary.value - timedelta(minutes=10)),
        ended_at=None,
    )
    runtime = SQLiteModeIsolatedRuntime(
        tmp_path / f"ticket164-fill-reaction-{case}.db",
        seed=seed,
        ingress_policy=f.ingress_policy(max_freshness=timedelta(minutes=5)),
        testnet_context=context,
        testnet_readiness_started_at=boundary,
    )
    runtime.admit_testnet_market_generation(generation, committed_at=boundary)
    for sequence, kline in enumerate(klines, start=1):
        _admit_testnet_kline(
            runtime,
            generation,
            kline,
            committed_at=DomainTime(boundary.value + timedelta(milliseconds=sequence)),
        )
    _admit_testnet_bbo(
        runtime,
        generation,
        price="100",
        sequence=1,
        at=DomainTime(boundary.value + timedelta(milliseconds=10)),
    )
    bootstrap_base = seed.active_epoch.plan.bootstrap_obligation.net_base_required
    bootstrap_native = ExactDecimal.parse(
        format(bootstrap_base.decimal, "f"), kind="native_asset_quantity"
    )
    account_base_balance = ExactDecimal.parse(
        format(bootstrap_native.decimal + Decimal(unallocated_base_balance), "f"),
        kind="native_asset_quantity",
    )
    initial_account = TestnetAccountState(
        schema_version="testnet-account-state/v1",
        environment="testnet",
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        observation_kind="account_snapshot",
        balances=(
            TestnetAssetBalance("BTC", account_base_balance, exact("0")),
            TestnetAssetBalance("USDT", exact(account_quote_balance), exact("0")),
            TestnetAssetBalance("BNB", exact("10"), exact("0")),
        ),
        exchange_update_time=DomainTime(boundary.value + timedelta(milliseconds=14)),
        received_time=DomainTime(boundary.value + timedelta(milliseconds=15)),
        source_channel="account-rest",
        source_event_identity=f"ticket164:fill-reaction:{case}:account-initial",
        source_payload_sha256=digest(f"ticket164:fill-reaction:{case}:account-initial"),
    )
    runtime.admit_testnet_observation(
        account_state=initial_account,
        admitted_at=initial_account.received_time,
    )
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=16)))
    funded_assets = {"USDT": exact("50")}
    inventory_assets = frozenset()
    if bootstrap_native.decimal > 0:
        funded_assets["BTC"] = bootstrap_native
        inventory_assets = frozenset({"BTC"})
    runtime.fund_testnet_allocation(
        assets=funded_assets,
        inventory_assets=inventory_assets,
        source_event_id=f"ticket164:fill-reaction:{case}:funded",
        event_time=initial_account.received_time,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=17)),
    )
    # Derived from the recorded boundary, not the wall clock, so fixture build time
    # cannot age the recorded BBO past the five-second safety limit.
    previewed_at = DomainTime(boundary.value + timedelta(milliseconds=20))
    seed_safety = replace(
        seed_safety,
        decision_time=previewed_at,
        freshness=tuple(replace(item, observed_at=previewed_at) for item in seed_safety.freshness),
    )
    expires_at = DomainTime(previewed_at.value + timedelta(seconds=90))
    preview = runtime.testnet_initial_plan_preview(
        previewed_at=previewed_at,
        expires_at=expires_at,
        safety_evaluation=seed_safety,
    )
    start_request = OperatorCommandRequest(
        schema_version="operator-command-request/v1",
        kind=OperatorCommandKind.START,
        operator_id=f"ticket164-fill-reaction-{case}",
        environment="testnet",
        run_id=seed.run_id,
        idempotency_key=f"ticket164-fill-reaction-{case}:start",
        nonce=f"ticket164-fill-reaction-{case}:start-nonce",
        requested_at=previewed_at,
        expires_at=DomainTime(previewed_at.value + timedelta(seconds=30)),
    )
    start = runtime.admit_operator_command(start_request, admitted_at=previewed_at)
    assert start.admitted and start.preview is not None
    confirmed_start = runtime.confirm_operator_command(
        start_request.command_id,
        confirmed_at=DomainTime(previewed_at.value + timedelta(milliseconds=1)),
    )
    assert confirmed_start.admitted, confirmed_start.refusal_reason
    current_account = replace(
        initial_account,
        exchange_update_time=DomainTime(previewed_at.value + timedelta(milliseconds=2)),
        received_time=DomainTime(previewed_at.value + timedelta(milliseconds=3)),
        source_event_identity=f"ticket164:fill-reaction:{case}:account-start",
        source_payload_sha256=digest(f"ticket164:fill-reaction:{case}:account-start"),
    )
    runtime.admit_testnet_observation(
        account_state=current_account,
        admitted_at=current_account.received_time,
    )
    runtime.process_next(committed_at=DomainTime(previewed_at.value + timedelta(milliseconds=4)))
    intents = runtime.admit_testnet_initial_orders(
        preview_digest=preview.preview_digest,
        operator_id=f"ticket164-fill-reaction-{case}",
        committed_at=DomainTime(previewed_at.value + timedelta(milliseconds=5)),
        safety_evaluation=_fresh_safety(
            seed_safety,
            DomainTime(
                seed_safety.decision_time.value
                + timedelta(milliseconds=confirmation_safety_advance_ms)
            ),
            venue_evidence_id=seed.venue_rules.evidence_id,
        ),
    )
    runtime.process_next(committed_at=DomainTime(previewed_at.value + timedelta(milliseconds=6)))
    adapter = adapter or _RecordedTestnetAdapter()
    if dispatch:
        acknowledgement = runtime.dispatch_next(
            adapter,
            dispatched_at=DomainTime(previewed_at.value + timedelta(milliseconds=7)),
        )
        if acknowledgement is not None:
            runtime.admit_transport_observation(
                acknowledgement,
                committed_at=DomainTime(previewed_at.value + timedelta(milliseconds=8)),
            )
            runtime.process_next(
                committed_at=DomainTime(previewed_at.value + timedelta(milliseconds=9))
            )
            assert acknowledgement.command_observation is not None
            placed = next(
                intent for intent in intents
                if intent.command_id == acknowledgement.command_observation.command_id
            )
        else:
            unknown_command = next(
                command
                for command in runtime.command_states()
                if command.lifecycle.value == "OUTCOME_UNKNOWN"
            )
            placed = unknown_command.intent
    else:
        placed = intents[0]
    return runtime, seed, context, generation, seed_safety, placed, adapter, previewed_at


def test_ticket164_initial_plan_admission_keeps_reviewed_intents_after_safety_refresh(
    tmp_path,
) -> None:
    from gridlab.runtime.isolated import _decode_intent

    runtime, _seed_value, _context, _generation, seed_safety, _placed, _adapter, _at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="initial-plan-safety-refresh",
            dispatch=False,
            confirmation_safety_advance_ms=1,
        )
    )
    refreshed_safety = _fresh_safety(
        seed_safety,
        DomainTime(seed_safety.decision_time.value + timedelta(milliseconds=1)),
    )
    assert refreshed_safety.fingerprint != seed_safety.fingerprint
    with runtime._connect() as connection:
        row = connection.execute(
            "SELECT intents_json FROM runtime_testnet_plan_state WHERE singleton = 1"
        ).fetchone()
        assert row is not None
        reviewed_payload = json.loads(str(row[0]))
    reviewed_intents = tuple(_decode_intent(item) for item in reviewed_payload["intents"])
    admitted_intents = tuple(state.intent for state in runtime.command_states())
    assert admitted_intents == reviewed_intents
    assert runtime.testnet_budget_snapshot().placement_intents == len(reviewed_intents)
    assert runtime.testnet_budget_snapshot().stop_reason is None


def test_ticket164_fresh_account_snapshot_uses_receipt_time_for_ingress_freshness(
    tmp_path,
) -> None:
    runtime, seed, context, _generation, _safety, _placed, _adapter, _previewed_at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="fresh-account-snapshot-with-old-update-time",
            dispatch=False,
        )
    )
    received_at = DomainTime(datetime.now(timezone.utc) + timedelta(seconds=1))
    bootstrap_base = seed.active_epoch.plan.bootstrap_obligation.net_base_required
    native_base = ExactDecimal.parse(
        format(bootstrap_base.decimal, "f"), kind="native_asset_quantity"
    )
    stale_update = DomainTime(received_at.value - timedelta(hours=1))
    snapshot = TestnetAccountState(
        schema_version="testnet-account-state/v1",
        environment="testnet",
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        observation_kind="account_snapshot",
        balances=(
            TestnetAssetBalance("BTC", native_base, exact("0")),
            TestnetAssetBalance("USDT", exact("50"), exact("0")),
            TestnetAssetBalance("BNB", exact("10"), exact("0")),
        ),
        exchange_update_time=stale_update,
        received_time=received_at,
        source_channel="account-rest",
        source_event_identity="ticket164:fresh-account-snapshot-with-old-update-time",
        source_payload_sha256=digest("ticket164:fresh-account-snapshot-with-old-update-time"),
    )

    receipt = runtime.admit_testnet_observation(
        account_state=snapshot,
        admitted_at=received_at,
    )

    assert receipt.admitted, receipt.backpressure
    assert receipt.backpressure.freshness == timedelta(0)


def test_ticket164_prerun_split_keeps_owned_and_post_origin_trades_admissible() -> None:
    from gridlab.runtime.testnet_reconciliation import split_prerun_unowned_executions

    seed = _seed(DomainTime(datetime.now(timezone.utc)))
    origin = datetime.now(timezone.utc).replace(microsecond=0)
    origin_ms = int(origin.timestamp() * 1000)

    def trade(trade_id: int, order_id: str, at: datetime):
        return _new_execution(
            seed=seed,
            generation_id="g",
            trade_id=trade_id,
            client_order_id=None,
            base_quantity=exact("0.01"),
            quote_quantity=exact("1"),
            price=exact("100", "price"),
            commission_quantity=exact("0"),
            commission_asset=None,
            event_time=DomainTime(at),
            channel="binance-testnet-rest-myTrades",
            venue_order_id=order_id,
        )

    old_unowned = trade(1, "900", origin - timedelta(hours=16))
    old_owned = trade(2, "101", origin - timedelta(hours=16))
    post_origin_unowned = trade(3, "901", origin + timedelta(milliseconds=1))
    recent_owned = trade(4, "101", origin + timedelta(seconds=5))
    admitted, prerun = split_prerun_unowned_executions(
        (old_unowned, old_owned, post_origin_unowned, recent_owned),
        origin_update_time_ms=origin_ms,
        bound_venue_order_ids={"101"},
    )
    assert prerun == (old_unowned,)
    assert admitted == (old_owned, post_origin_unowned, recent_owned)
    assert old_unowned.exchange_transaction_time == DomainTime(origin - timedelta(hours=16))


def test_ticket164_rest_recovered_old_execution_is_admissible_but_ws_old_is_frozen(
    tmp_path,
) -> None:
    runtime, seed, context, _generation, _safety, _placed, _adapter, _previewed_at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="rest-recovered-old-execution",
            dispatch=False,
        )
    )
    now = datetime.now(timezone.utc) + timedelta(seconds=1)
    old = DomainTime(now - timedelta(hours=16))

    def old_trade(trade_id: int, channel: str):
        item = _new_execution(
            seed=seed,
            generation_id=context.generation_id,
            account_scope_id=context.account_scope_id,
            trade_id=trade_id,
            client_order_id=None,
            base_quantity=exact("0.01"),
            quote_quantity=exact("1"),
            price=exact("100", "price"),
            commission_quantity=exact("0"),
            commission_asset=None,
            event_time=old,
            channel=channel,
        )
        return replace(item, received_time=DomainTime(now))

    rest = old_trade(7001, "binance-testnet-rest-myTrades")
    receipt = runtime.admit_testnet_observation(execution=rest, admitted_at=rest.received_time)
    assert receipt.admitted, receipt.backpressure
    assert receipt.backpressure.freshness == timedelta(0)

    live = old_trade(7002, "user-data-stream")
    live_receipt = runtime.admit_testnet_observation(
        execution=live, admitted_at=live.received_time
    )
    assert not live_receipt.admitted and not live_receipt.duplicate
    assert live_receipt.backpressure.consequence.name == "FREEZE_RUNTIME"


def test_ticket164_account_reconciliation_preserves_unallocated_base_and_quote_holdings(
    tmp_path,
) -> None:
    runtime, _seed, _context, _generation, _safety, _placed, _adapter, _previewed_at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="unallocated-same-asset-wallet-holdings",
            dispatch=False,
            account_quote_balance="250",
            unallocated_base_balance="0.0005",
        )
    )

    status = runtime.testnet_account_reconciliation_status(
        at=DomainTime(datetime.now(timezone.utc) + timedelta(seconds=1))
    )

    assert status.ready, status.reason


def test_ticket164_normalized_public_bbo_is_validated_and_processed_by_runtime(tmp_path) -> None:
    from gridlab.runtime.binance_public import normalize_binance_public_message
    from gridlab.runtime.testnet_application import (
        TestnetApplicationConfig,
        TestnetMarketDataRuntimeIngress,
    )

    runtime, _seed, _context, generation, _safety, _placed, _adapter, _previewed_at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="normalized-public-bbo",
            dispatch=False,
        )
    )
    config = TestnetApplicationConfig(database_path=tmp_path / "unused.sqlite3")
    market_config = config.market_data_config()
    observed_at = DomainTime(datetime.now(timezone.utc) + timedelta(seconds=1))
    ingress = TestnetMarketDataRuntimeIngress(runtime=runtime, config=config)
    ingress.bind_generation(generation, committed_at=observed_at)
    normalized = normalize_binance_public_message(
        json.dumps(
            {
                "stream": "btcusdt@bookTicker",
                "data": {
                    "u": 99,
                    "s": "BTCUSDT",
                    "b": "100.00",
                    "B": "1.0",
                    "a": "100.10",
                    "A": "1.0",
                },
            },
            separators=(",", ":"),
        ),
        config=market_config,
        received_time=observed_at,
        generation_identity=generation.source_identity,
    )

    receipt = ingress.admit(normalized, committed_at=observed_at)
    processed = runtime.process_next(
        committed_at=DomainTime(observed_at.value + timedelta(milliseconds=1))
    )

    assert receipt.admitted, receipt.backpressure
    assert processed is not None


def test_ticket164_rest_bootstrap_kline_is_admitted_to_testnet_runtime(tmp_path) -> None:
    from gridlab.runtime.binance_public import (
        BinanceHttpResponse,
        parse_binance_public_klines_rest_page,
    )
    from gridlab.runtime.testnet_application import (
        TestnetApplicationConfig,
        TestnetMarketDataRuntimeIngress,
        testnet_ingress_capacity_policy,
    )

    _prior_runtime, seed, context, generation, _safety, _placed, _adapter, _previewed_at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="rest-bootstrap-kline-admission",
            dispatch=False,
        )
    )
    observed_at = DomainTime(datetime.now(timezone.utc))
    open_time_ms = int(observed_at.value.timestamp() * 1000) // 60_000 * 60_000 - 60_000
    close_time_ms = open_time_ms + 59_999
    event_time = DomainTime(datetime.fromtimestamp(close_time_ms / 1000, timezone.utc))
    received_at = DomainTime(event_time.value + timedelta(seconds=5))
    committed_at = DomainTime(event_time.value + timedelta(seconds=30))
    row = [
        open_time_ms,
        "100",
        "101",
        "99",
        "100.5",
        "12",
        close_time_ms,
        "1200",
        1,
        "5",
        "500",
        "0",
    ]
    config = TestnetApplicationConfig(database_path=tmp_path / "rest-kline-config.sqlite3")
    market_config = config.market_data_config()
    events = parse_binance_public_klines_rest_page(
        BinanceHttpResponse(
            status_code=200,
            headers={"content-type": "application/json"},
            body=json.dumps([row], separators=(",", ":")).encode("utf-8"),
        ),
        config=market_config,
        received_time=received_at,
        venue_server_time_ms=int(received_at.value.timestamp() * 1000),
        generation_identity=generation.source_identity,
    )
    assert len(events) == 1
    runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "rest-bootstrap-kline-runtime.sqlite3",
        seed=seed,
        ingress_policy=testnet_ingress_capacity_policy(),
        testnet_context=context,
        testnet_readiness_started_at=committed_at,
    )
    runtime.admit_testnet_market_generation(
        generation,
        committed_at=DomainTime(event_time.value - timedelta(milliseconds=1)),
    )
    ingress = TestnetMarketDataRuntimeIngress(runtime=runtime, config=config)
    ingress.adopt_initial_generation(generation)

    receipt = ingress.admit(events[0], committed_at=committed_at)
    processed = runtime.process_next(
        committed_at=DomainTime(committed_at.value + timedelta(milliseconds=1))
    )

    assert receipt.admitted, receipt.backpressure
    assert processed is not None


@pytest.mark.parametrize(
    ("max_new_placement_intents", "first_sell", "operator_stop"),
    [(2, None, False), (8, None, True), (8, None, False),
     (8, "0.04000", False), (8, "0.06414", False), (8, "0.05207", False)],
)
def test_ticket164_fill_reaction_requires_full_fill_and_queues_canonical_paired_orders(
    tmp_path,
    monkeypatch,
    max_new_placement_intents: int,
    first_sell: str | None,
    operator_stop: bool,
) -> None:
    from gridlab.runtime.testnet import decode_execution_report

    database_path = tmp_path / "ticket164-fill-reaction-paired-cycle.db"
    (
        runtime,
        seed,
        context,
        _generation,
        seed_safety,
        placed,
        _adapter,
        previewed_at,
    ) = _started_testnet_strategy_runtime(
        tmp_path,
        case="paired-cycle",
        max_new_placement_intents=max_new_placement_intents,
        minimum_notional="5",
    )
    _use_fixture_valuation_time(monkeypatch, previewed_at)
    assert placed.side == "BUY"
    assert placed.exact_order_intent is not None
    assert len(runtime.command_states()) == 1

    client_order_id = managed_client_order_id(placed)
    order_id = placed.managed_order_id
    original = placed.quantity
    assert original is not None
    original_native = ExactDecimal.parse(
        format(original.decimal, "f"), kind="native_asset_quantity"
    )
    price = placed.price
    assert price is not None
    full_quote = exact(format(original.decimal * price.decimal, "f"))
    starting_base = ExactDecimal.parse(
        format(seed.active_epoch.plan.bootstrap_obligation.net_base_required.decimal, "f"),
        kind="native_asset_quantity",
    )
    partial_base = ExactDecimal.parse(
        format(seed.venue_rules.step_size.decimal, "f"), kind="native_asset_quantity"
    )
    partial_account_base = ExactDecimal.parse(
        format(starting_base.decimal + partial_base.decimal, "f"),
        kind="native_asset_quantity",
    )
    filled_account_base = ExactDecimal.parse(
        format(starting_base.decimal + original.decimal - Decimal("0.00002"), "f"),
        kind="native_asset_quantity",
    )
    partial_quote = ExactDecimal.parse(
        format(partial_base.decimal * price.decimal, "f"), kind="native_asset_quantity"
    )

    def account_state(*, at: DomainTime, base_free: ExactDecimal, quote_free: ExactDecimal, quote_locked: ExactDecimal, key: str):
        snapshot = TestnetAccountState(
            schema_version="testnet-account-state/v1",
            environment="testnet",
            account_scope_id=context.account_scope_id,
            generation_id=context.generation_id,
            observation_kind="account_snapshot",
            balances=(
                TestnetAssetBalance("BTC", base_free, exact("0")),
                TestnetAssetBalance("USDT", quote_free, quote_locked),
                TestnetAssetBalance("BNB", exact("10"), exact("0")),
            ),
            exchange_update_time=DomainTime(at.value - timedelta(milliseconds=1)),
            received_time=at,
            source_channel="account-rest",
            source_event_identity=key,
            source_payload_sha256=digest(key),
        )
        runtime.admit_testnet_observation(account_state=snapshot, admitted_at=at)
        runtime.process_next(committed_at=DomainTime(at.value + timedelta(milliseconds=1)))
        return snapshot

    partial_event_time = DomainTime(previewed_at.value + timedelta(milliseconds=15))
    partial_update = _new_update(
        seed=seed,
        generation_id=context.generation_id,
        client_order_id=client_order_id,
        account_scope_id=context.account_scope_id,
        original=original_native,
        status="PARTIALLY_FILLED",
        cumulative_base=partial_base,
        cumulative_quote=partial_quote,
        event_time=partial_event_time,
        source_key="ticket164:paired-cycle:partial-status",
    )
    partial_execution = _new_execution(
        seed=seed,
        generation_id=context.generation_id,
        account_scope_id=context.account_scope_id,
        trade_id=2001,
        client_order_id=client_order_id,
        base_quantity=partial_base,
        quote_quantity=partial_quote,
        price=price,
        commission_quantity=exact("0"),
        commission_asset=None,
        event_time=partial_event_time,
        channel="user-data-stream",
    )
    runtime.admit_testnet_observation(
        order_update=partial_update,
        execution=partial_execution,
        admitted_at=partial_execution.received_time,
    )
    runtime.process_next(
        committed_at=DomainTime(partial_execution.received_time.value + timedelta(milliseconds=1))
    )
    partial_snapshot_at = DomainTime(partial_execution.received_time.value + timedelta(milliseconds=3))
    partial_account_snapshot = account_state(
        at=partial_snapshot_at,
            base_free=partial_account_base,
        quote_free=ExactDecimal.parse(
            format(Decimal("50") - full_quote.decimal, "f"),
            kind="native_asset_quantity",
        ),
        quote_locked=ExactDecimal.parse(
            format(full_quote.decimal - partial_quote.decimal, "f"),
            kind="native_asset_quantity",
        ),
        key="ticket164:paired-cycle:account-partial",
    )
    partial_safety_snapshot = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(partial_snapshot_at.value + timedelta(milliseconds=2))
    )
    partial_projection = runtime.allocation_projection()
    expected_quote_free = sum(
        balance.quantity
        for balance in partial_projection.balances
        if balance.native_asset == "USDT"
        and balance.account in {Account.AVAILABLE, Account.INVENTORY, Account.RETAINED}
    )
    expected_quote_locked = sum(
        balance.quantity
        for balance in partial_projection.balances
        if balance.native_asset == "USDT" and balance.account is Account.RESERVED
    )
    expected_base_free = sum(
        balance.quantity
        for balance in partial_projection.balances
        if balance.native_asset == "BTC"
        and balance.account in {Account.AVAILABLE, Account.INVENTORY, Account.RETAINED}
    )
    expected_base_locked = sum(
        balance.quantity
        for balance in partial_projection.balances
        if balance.native_asset == "BTC" and balance.account is Account.RESERVED
    )
    assert partial_safety_snapshot.safety_inputs_ready, (
        partial_safety_snapshot.reason,
        f"expected USDT free={expected_quote_free}; locked={expected_quote_locked}",
        f"expected BTC free={expected_base_free}; locked={expected_base_locked}",
        tuple(
            f"{item.asset}:free={item.free.decimal},locked={item.locked.decimal}"
            for item in partial_account_snapshot.balances
            if item.asset in {"BTC", "USDT"}
        ),
        f"order={original.decimal}@{price.decimal}; full_quote={full_quote.decimal}; partial_quote={partial_quote.decimal}",
    )
    assert partial_safety_snapshot.loss_facts is not None
    assert partial_safety_snapshot.managed_execution_count == 1
    partial_safety = _fresh_safety(
        seed_safety,
        DomainTime(partial_snapshot_at.value + timedelta(milliseconds=2)),
        venue_evidence_id=seed.venue_rules.evidence_id,
    )
    partial_projection_before_reaction = runtime.projection()
    assert runtime.testnet_budget_snapshot().stop_reason is None
    assert partial_projection_before_reaction.runtime_phase.value == "OPERATING"
    assert not partial_projection_before_reaction.dispatch_interlock_active
    with pytest.raises(ValueError, match="requires one reconciled terminal FILLED execution"):
        runtime.admit_testnet_fill_reaction(
            source_execution_identity=partial_execution.execution_identity,
            safety_evaluation=partial_safety,
            committed_at=partial_safety.decision_time,
        )
    assert len(runtime.command_states()) == 1
    assert runtime.testnet_budget_snapshot().stop_reason is None

    remaining_base = ExactDecimal.parse(
        format(original.decimal - partial_base.decimal, "f"), kind="native_asset_quantity"
    )
    remaining_quote = ExactDecimal.parse(
        format(full_quote.decimal - partial_quote.decimal, "f"), kind="native_asset_quantity"
    )
    full_event_time = DomainTime(partial_snapshot_at.value + timedelta(milliseconds=4))
    full_update = _new_update(
        seed=seed,
        generation_id=context.generation_id,
        client_order_id=client_order_id,
        account_scope_id=context.account_scope_id,
        original=original_native,
        status="FILLED",
        cumulative_base=original_native,
        cumulative_quote=full_quote,
        event_time=full_event_time,
        source_key="ticket164:paired-cycle:filled-status",
    )
    full_execution = _new_execution(
        seed=seed,
        generation_id=context.generation_id,
        trade_id=2002,
        client_order_id=client_order_id,
        account_scope_id=context.account_scope_id,
        base_quantity=remaining_base,
        quote_quantity=remaining_quote,
        price=price,
        commission_quantity=exact("0.00002"),
        commission_asset="BTC",
        event_time=full_event_time,
        channel="user-data-stream",
    )
    runtime.admit_testnet_observation(
        order_update=full_update,
        execution=full_execution,
        admitted_at=full_execution.received_time,
    )
    runtime.process_next(
        committed_at=DomainTime(full_execution.received_time.value + timedelta(milliseconds=1))
    )
    full_snapshot_at = DomainTime(full_execution.received_time.value + timedelta(milliseconds=3))
    full_account_snapshot = account_state(
        at=full_snapshot_at,
            base_free=filled_account_base,
        quote_free=ExactDecimal.parse(
            format(Decimal("50") - full_quote.decimal, "f"),
            kind="native_asset_quantity",
        ),
        quote_locked=exact("0"),
        key="ticket164:paired-cycle:account-buy-filled",
    )
    full_safety_snapshot = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(full_snapshot_at.value + timedelta(milliseconds=2))
    )
    assert full_safety_snapshot.safety_inputs_ready
    assert full_safety_snapshot.loss_facts is not None
    assert full_safety_snapshot.high_water_mark_evidence_complete
    history_after_buy = runtime.testnet_loss_valuation_history(limit=20)
    assert history_after_buy[-1].allocation_fingerprint == full_safety_snapshot.allocation_fingerprint
    assert history_after_buy[-1].allocation_processing_position == full_safety_snapshot.allocation_processing_position

    full_safety = _fresh_safety(
        seed_safety,
        DomainTime(full_snapshot_at.value + timedelta(milliseconds=2)),
        venue_evidence_id=seed.venue_rules.evidence_id,
    )
    pending_snapshot_at = DomainTime(full_safety.decision_time.value + timedelta(milliseconds=1))
    pending_account_snapshot = replace(
        full_account_snapshot,
        exchange_update_time=DomainTime(pending_snapshot_at.value - timedelta(milliseconds=1)),
        received_time=pending_snapshot_at,
        source_event_identity="ticket164:paired-cycle:account-pending-overlap",
        source_payload_sha256=digest("ticket164:paired-cycle:account-pending-overlap"),
    )
    runtime.admit_testnet_observation(
        account_state=pending_account_snapshot,
        admitted_at=pending_snapshot_at,
    )
    pending_resolution = runtime.resolve_testnet_fill_consequence(
        managed_order_id=order_id,
        safety_evaluation=full_safety,
        committed_at=DomainTime(pending_snapshot_at.value + timedelta(milliseconds=1)),
    )
    assert pending_resolution.disposition.value == "DEFERRED"
    assert pending_resolution.reason is not None
    assert "pending Testnet ingress" in pending_resolution.reason
    assert pending_resolution.retryable is True
    assert runtime.testnet_stop_budget_snapshot().placement_intents == 1
    runtime.process_next(
        committed_at=DomainTime(pending_snapshot_at.value + timedelta(milliseconds=2))
    )
    full_safety = _fresh_safety(
        seed_safety,
        DomainTime(pending_snapshot_at.value + timedelta(milliseconds=3)),
        venue_evidence_id=seed.venue_rules.evidence_id,
    )
    deferred = runtime.resolve_testnet_fill_consequence(
        managed_order_id=order_id,
        safety_evaluation=None,
        committed_at=full_safety.decision_time,
    )
    assert deferred.disposition.value == "DEFERRED"
    assert deferred.reason == "current_safety_evidence_unavailable"
    assert deferred.retryable is True
    deferred_candidates = runtime.testnet_fill_consequence_candidates()
    assert len(deferred_candidates) == 1
    assert deferred_candidates[0].managed_order_id == order_id
    assert deferred_candidates[0].source_execution_identity == full_execution.execution_identity
    assert runtime.testnet_stop_budget_snapshot().placement_intents == 1

    admitted = runtime.resolve_testnet_fill_consequence(
        managed_order_id=order_id,
        safety_evaluation=full_safety,
        committed_at=full_safety.decision_time,
    )
    assert admitted.disposition.value == "ADMITTED"
    assert admitted.intent is not None
    assert admitted.command_id == admitted.intent.command_id
    assert admitted.source_execution_identity == full_execution.execution_identity
    assert runtime.testnet_budget_snapshot().placement_intents == 2
    duplicate_admission = runtime.resolve_testnet_fill_consequence(
        managed_order_id=order_id,
        safety_evaluation=full_safety,
        committed_at=full_safety.decision_time,
    )
    assert duplicate_admission.identity == admitted.identity
    paired_sell = admitted.intent
    assert paired_sell.exact_order_intent is not None
    assert paired_sell.exact_order_intent.role == "paired_sell"
    assert paired_sell.side == "SELL"
    assert paired_sell.exact_order_intent.origin_order_id == order_id
    filled_order = next(
        order for order in runtime.allocation_projection().managed_orders
        if order.order_id == order_id
    )
    assert paired_sell.quantity is not None
    assert paired_sell.quantity.decimal == filled_order.cumulative_net_base_quantity
    assert paired_sell.quantity.decimal == original.decimal - Decimal("0.00002")
    assert paired_sell.quantity.decimal != remaining_base.decimal
    assert runtime.allocation_projection().fee_paid("BTC") == Decimal("0.00002")
    existing_sell_orders = tuple(
        order
        for order in runtime.allocation_projection().managed_orders
        if order.side == "SELL" and order.state.value == "ACTIVE"
    )
    assert len(existing_sell_orders) == 1
    assert paired_sell.managed_order_id == existing_sell_orders[0].order_id, (
        paired_sell.managed_order_id,
        existing_sell_orders[0].order_id,
        paired_sell.exact_order_intent.strategy_intent_id,
    )
    runtime.process_next(committed_at=DomainTime(full_safety.decision_time.value + timedelta(milliseconds=1)))
    assert paired_sell in tuple(state.intent for state in runtime.command_states())
    with runtime._connect() as connection:
        authorization_ok = runtime._testnet_authorization_covers_intent(
            connection,
            paired_sell,
            at=DomainTime(full_safety.decision_time.value + timedelta(milliseconds=2)),
        )
    assert authorization_ok, (
        runtime.testnet_plan_authorization,
        runtime.command_states(),
    )
    budget_before_restart = runtime.testnet_stop_budget_snapshot()
    restart_at = DomainTime(full_safety.decision_time.value + timedelta(seconds=1))
    rest_overlap = replace(
        full_execution,
        client_order_id=None,
        received_time=restart_at,
        source_channel="myTrades-rest",
        source_event_identity="myTrades:2002:fill-consequence-restart",
        source_payload_sha256=digest("myTrades:2002:fill-consequence-restart"),
    )
    restart_database_path = tmp_path / "ticket164-fill-reaction-paired-cycle-restart.db"
    with sqlite3.connect(database_path) as source_connection:
        with sqlite3.connect(restart_database_path) as restart_connection:
            source_connection.backup(restart_connection)
    restarted = SQLiteModeIsolatedRuntime.reopen_testnet(
        restart_database_path,
        ingress_policy=f.ingress_policy(max_freshness=timedelta(minutes=5)),
        account_marker=runtime.latest_testnet_account_marker,
        credential=_credential(),
        observed_at=restart_at,
        authenticated_observations=(rest_overlap, full_account_snapshot),
        recovered_at=restart_at,
    )
    assert restarted.testnet_stop_budget_snapshot().active_since == budget_before_restart.active_since
    assert restarted.testnet_stop_budget_snapshot().placement_intents == budget_before_restart.placement_intents
    assert restarted.testnet_fill_consequence_candidates() == ()
    assert restarted.resolve_testnet_fill_consequence(
        managed_order_id=order_id,
        safety_evaluation=None,
        committed_at=restart_at,
    ).identity == admitted.identity
    assert restarted.dispatch_next(_adapter, dispatched_at=restart_at) is None

    paired_ack = runtime.dispatch_next(
        _adapter,
        dispatched_at=DomainTime(restart_at.value + timedelta(milliseconds=1)),
    )
    assert paired_ack is not None, runtime.testnet_budget_snapshot().stop_reason
    assert _adapter.follow_on_authorizations[-1] is not None
    runtime.admit_transport_observation(
        paired_ack,
        committed_at=DomainTime(paired_ack.event.received_time.value + timedelta(milliseconds=1)),
    )
    runtime.process_next(committed_at=DomainTime(paired_ack.event.received_time.value + timedelta(milliseconds=2)))
    paired_client_id = managed_client_order_id(paired_sell)
    paired_binding = runtime.testnet_order_binding(paired_client_id)
    assert paired_binding.venue_order_id == "102"

    def decode_sell_report(update, execution):
        decoded_update, decoded_execution = decode_execution_report(
            {
                "e": "executionReport", "s": update.symbol, "i": 102, "c": paired_client_id,
                "x": "TRADE", "X": update.order_status, "S": "SELL", "t": execution.trade_id,
                "q": format(update.original_base_quantity.decimal, "f"),
                "z": format(update.cumulative_base_quantity.decimal, "f"),
                "Z": format(update.cumulative_quote_quantity.decimal, "f"),
                "l": format(execution.last_base_quantity.decimal, "f"),
                "Y": format(execution.last_quote_quantity.decimal, "f"),
                "L": format(paired_sell.price.decimal, "f"),
                "T": int(update.exchange_update_time.value.timestamp() * 1000), "n": "0", "N": None,
            },
            account_scope_id=context.account_scope_id, generation_id=context.generation_id,
            received_at=execution.received_time, source_channel="user-data-stream",
        )
        assert decoded_execution is not None
        return decoded_update, decoded_execution

    sell_quote = ExactDecimal.parse(
        format(paired_sell.quantity.decimal * paired_sell.price.decimal, "f"),
        kind="native_asset_quantity",
    )
    paired_base = ExactDecimal.parse(
        format(paired_sell.quantity.decimal, "f"), kind="native_asset_quantity"
    )
    sell_time = DomainTime(paired_ack.event.received_time.value + timedelta(milliseconds=3))
    assert paired_base.decimal == Decimal("0.10414")
    assert paired_sell.price.decimal == Decimal("104")
    terminal_base = paired_base
    terminal_quote = sell_quote
    if first_sell is not None:
        partial_base = exact(first_sell)
        partial_quote = exact(format(partial_base.decimal * paired_sell.price.decimal, "f"))
        terminal_base = exact(format(paired_base.decimal - partial_base.decimal, "f"))
        terminal_quote = exact(format(sell_quote.decimal - partial_quote.decimal, "f"))
        partial_update = _new_update(
            seed=seed, generation_id=context.generation_id, account_scope_id=context.account_scope_id,
            client_order_id=paired_client_id, venue_order_id="102", original=paired_base,
            status="PARTIALLY_FILLED", cumulative_base=partial_base, cumulative_quote=partial_quote,
            event_time=sell_time, source_key="ticket164:paired-cycle:sell-status-partial",
        )
        partial_execution = _new_execution(
            seed=seed, generation_id=context.generation_id, account_scope_id=context.account_scope_id,
            trade_id=2004, client_order_id=paired_client_id, venue_order_id="102", side="SELL",
            base_quantity=partial_base, quote_quantity=partial_quote, price=paired_sell.price,
            commission_quantity=exact("0"), commission_asset=None, event_time=sell_time,
            channel="user-data-stream",
        )
        partial_update, partial_execution = decode_sell_report(partial_update, partial_execution)
        runtime.admit_testnet_observation(
            order_update=partial_update, execution=partial_execution,
            admitted_at=partial_execution.received_time,
        )
        runtime.process_next(committed_at=DomainTime(partial_execution.received_time.value + timedelta(milliseconds=1)))
        assert not runtime.allocation_projection().completed_cycles
        assert runtime.testnet_stop_budget_snapshot().placement_intents == 2
        sell_time = DomainTime(partial_execution.received_time.value + timedelta(milliseconds=2))
    sell_update = _new_update(
        seed=seed,
        generation_id=context.generation_id,
        account_scope_id=context.account_scope_id,
        client_order_id=paired_client_id,
        venue_order_id="102",
        original=paired_base,
        status="FILLED",
        cumulative_base=paired_base,
        cumulative_quote=sell_quote,
        event_time=sell_time,
        source_key="ticket164:paired-cycle:sell-status-filled",
    )
    sell_execution = _new_execution(
        seed=seed,
        generation_id=context.generation_id,
        account_scope_id=context.account_scope_id,
        trade_id=2003,
        client_order_id=paired_client_id,
        venue_order_id="102",
        side="SELL",
        base_quantity=terminal_base,
        quote_quantity=terminal_quote,
        price=paired_sell.price,
        commission_quantity=exact("0"),
        commission_asset=None,
        event_time=sell_time,
        channel="user-data-stream",
    )
    sell_update, sell_execution = decode_sell_report(sell_update, sell_execution)
    runtime.admit_testnet_observation(
        order_update=sell_update,
        execution=sell_execution,
        admitted_at=sell_execution.received_time,
    )
    runtime.process_next(
        committed_at=DomainTime(sell_execution.received_time.value + timedelta(milliseconds=1))
    )
    assert any(
        fill.fill_id == sell_execution.execution_identity
        for fill in runtime.allocation_projection().fills
    ), (
        runtime.testnet_budget_snapshot().stop_reason,
        tuple(fact.reason for fact in runtime.testnet_unresolved_financial_facts()),
    )
    settled_projection = runtime.allocation_projection()
    duplicate_time = DomainTime(sell_execution.received_time.value + timedelta(milliseconds=2))
    duplicate_trade = replace(
        sell_execution, client_order_id=None, received_time=duplicate_time,
        source_channel="myTrades-rest", source_event_identity="myTrades:2003",
        source_payload_sha256=digest("myTrades:2003"),
    )
    runtime.admit_testnet_observation(execution=duplicate_trade, admitted_at=duplicate_time)
    runtime.process_next(committed_at=duplicate_time)
    assert runtime.allocation_projection() == settled_projection
    sell_snapshot_at = DomainTime(sell_execution.received_time.value + timedelta(milliseconds=3))
    sell_account_snapshot = account_state(
        at=sell_snapshot_at,
        base_free=starting_base,
        quote_free=ExactDecimal.parse(
            format(Decimal("50") - full_quote.decimal + sell_quote.decimal, "f"),
            kind="native_asset_quantity",
        ),
        quote_locked=exact("0"),
        key="ticket164:paired-cycle:account-sell-filled",
    )
    sell_safety_snapshot = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(sell_snapshot_at.value + timedelta(milliseconds=2))
    )
    sell_projection = runtime.allocation_projection()
    assert len(sell_projection.completed_cycles) == 1
    assert sell_projection.balance("USDT", Account.AVAILABLE) == Decimal("50") - full_quote.decimal + sell_quote.decimal
    assert sell_projection.balance("USDT", Account.RESERVED) == 0
    assert sell_projection.balance("BTC", Account.RESERVED) == 0
    assert sell_projection.fee_paid("BTC") == Decimal("0.00002")
    expected_sell_quote = sum(
        balance.quantity
        for balance in sell_projection.balances
        if balance.native_asset == "USDT"
        and balance.account in {Account.AVAILABLE, Account.INVENTORY, Account.RETAINED}
    )
    expected_sell_reserved = sum(
        balance.quantity
        for balance in sell_projection.balances
        if balance.native_asset == "USDT" and balance.account is Account.RESERVED
    )
    assert sell_safety_snapshot.safety_inputs_ready, (
        sell_safety_snapshot.reason,
        f"ledger USDT free={expected_sell_quote};locked={expected_sell_reserved}",
        f"stop_reason={runtime.testnet_budget_snapshot().stop_reason}",
        f"order_reconciliation_required={runtime.testnet_order_reconciliation_required(paired_client_id)}",
        runtime.testnet_unresolved_financial_facts(),
        tuple(
            f"{item.asset}:free={item.free.decimal},locked={item.locked.decimal}"
            for item in sell_account_snapshot.balances
            if item.asset in {"BTC", "USDT"}
        ),
    )
    assert sell_safety_snapshot.loss_facts is not None
    assert sell_safety_snapshot.high_water_mark_evidence_complete
    history_after_sell = runtime.testnet_loss_valuation_history(limit=20)
    assert history_after_sell[-1].allocation_fingerprint == sell_safety_snapshot.allocation_fingerprint
    assert history_after_sell[-1].allocation_processing_position == sell_safety_snapshot.allocation_processing_position
    sell_safety = _fresh_safety(
        seed_safety,
        DomainTime(sell_snapshot_at.value + timedelta(milliseconds=2)),
        venue_evidence_id=seed.venue_rules.evidence_id,
    )
    if max_new_placement_intents == 2:
        refused = runtime.resolve_testnet_fill_consequence(
            managed_order_id=paired_sell.managed_order_id,
            safety_evaluation=sell_safety,
            committed_at=sell_safety.decision_time,
        )
        assert "placement intent budget" in (refused.reason or "").lower()
        assert runtime.testnet_stop_budget_snapshot().placement_intents == 2
    elif operator_stop:
        runtime._latch_testnet_stop("operator_stop")
        refused = runtime.resolve_testnet_fill_consequence(
            managed_order_id=paired_sell.managed_order_id,
            safety_evaluation=sell_safety,
            committed_at=sell_safety.decision_time,
        )
        assert refused.reason == "Testnet fill reaction requires an operating, non-stopped run"
    else:
        replacement = runtime.resolve_testnet_fill_consequence(
            managed_order_id=paired_sell.managed_order_id,
            safety_evaluation=sell_safety,
            committed_at=sell_safety.decision_time,
        )
        assert replacement.disposition.value == "ADMITTED", replacement
        duplicate = runtime.resolve_testnet_fill_consequence(
            managed_order_id=paired_sell.managed_order_id,
            safety_evaluation=sell_safety,
            committed_at=sell_safety.decision_time,
        )
        assert duplicate == replacement
        assert runtime.testnet_stop_budget_snapshot().placement_intents == 3
        assert len(runtime.allocation_projection().completed_cycles) == 1
        return
    assert refused.disposition.value == "REFUSED"
    assert refused.retryable is False
    assert any(fill.fill_id == sell_execution.execution_identity for fill in runtime.allocation_projection().fills)
    assert not any(
        state.intent.side == "BUY" and state.intent.managed_order_id != placed.managed_order_id
        for state in runtime.command_states()
    )


def _admit_testnet_bbo(
    runtime: SQLiteModeIsolatedRuntime,
    generation: MarketDataGeneration,
    *,
    price: str,
    sequence: int,
    at: DomainTime,
) -> None:
    bid = Decimal(price)
    event_time = at
    bbo = BestBidOffer(
        schema_version="market-bbo/v1",
        source_event_key=f"ticket164:hwm:bbo:{sequence}",
        source_sequence=sequence,
        symbol="BTCUSDT",
        event_time=event_time,
        received_time=event_time,
        bid_price=format(bid, "f"),
        bid_quantity="1",
        ask_price=format(bid + Decimal("0.1"), "f"),
        ask_quantity="1",
    )
    event = CanonicalEvent.create(
        schema=bbo.schema_version,
        source=EventSource("binance-testnet-public", "btcusdt@bookTicker"),
        source_event_key=bbo.source_event_key,
        source_sequence=bbo.source_sequence,
        event_time=bbo.event_time,
        received_time=bbo.received_time,
        correlation_id=generation.source_identity,
        causation_id=None,
        payload={"bid_price": bbo.bid_price, "ask_price": bbo.ask_price},
    )
    runtime.admit_testnet_market_observation(
        event=event,
        market_event=bbo,
        generation=generation,
        committed_at=DomainTime(at.value + timedelta(milliseconds=1)),
    )
    runtime.process_next(committed_at=DomainTime(at.value + timedelta(milliseconds=2)))


def test_ticket164_authenticated_partial_fills_are_atomic_exact_and_idempotent(
    tmp_path,
    monkeypatch,
) -> None:
    import gridlab.runtime.isolated as isolated_runtime

    boundary = DomainTime(datetime.now(timezone.utc) - timedelta(seconds=1))
    runtime_wall_clock = [boundary.value + timedelta(milliseconds=10)]

    class _ControlledRuntimeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = runtime_wall_clock[0]
            return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)

    monkeypatch.setattr(isolated_runtime, "datetime", _ControlledRuntimeDateTime)
    seed = _seed(boundary)
    origin_marker = _origin_marker(boundary)
    account_generation = _testnet_generation(origin_marker)
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id="account-scope:ticket164",
        generation_id=account_generation.generation_id,
        allocation_id=content_identity("ticket164-allocation/v1", {"run_id": seed.run_id}),
        base_asset="BTC",
        quote_asset="USDT",
        limits=_limits(),
        testnet_generation=account_generation,
        origin_account_marker=origin_marker,
        fee_reserves=(TestnetFeeReserveV1("BNB", exact("0.001")),),
    )
    path = tmp_path / "ticket164-runtime.db"
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=f.ingress_policy(),
        testnet_context=context,
        testnet_readiness_started_at=boundary,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint="wss://stream.testnet.binance.vision/ws",
        subscriptions=("btcusdt@bookTicker", "btcusdt@kline_1m", "bnbusdt@bookTicker"),
        source_identity=content_identity("ticket164-market-generation/v1", {"n": 1}),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=boundary,
        ended_at=None,
    )
    runtime.admit_testnet_market_generation(generation, committed_at=boundary)
    bbo = BestBidOffer(
        schema_version="market-bbo/v1",
        source_event_key="ticket164:bbo:1",
        source_sequence=1,
        symbol="BTCUSDT",
        event_time=boundary,
        received_time=DomainTime(boundary.value + timedelta(milliseconds=1)),
        bid_price="100",
        bid_quantity="1",
        ask_price="100.1",
        ask_quantity="1",
    )
    bbo_event = CanonicalEvent.create(
        schema="market-bbo/v1",
        source=EventSource("binance-testnet-public", "btcusdt@bookTicker"),
        source_event_key=bbo.source_event_key,
        source_sequence=bbo.source_sequence,
        event_time=bbo.event_time,
        received_time=bbo.received_time,
        correlation_id=generation.source_identity,
        causation_id=None,
        payload={"bid_price": bbo.bid_price, "ask_price": bbo.ask_price},
    )
    runtime.admit_testnet_market_observation(
        event=bbo_event,
        market_event=bbo,
        generation=generation,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=2)),
    )
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=3)))

    fee_bbo = BestBidOffer(
        schema_version="market-bbo/v1",
        source_event_key="ticket164:bbo:bnb:1",
        source_sequence=2,
        symbol="BNBUSDT",
        event_time=boundary,
        received_time=DomainTime(boundary.value + timedelta(milliseconds=1)),
        bid_price="300",
        bid_quantity="1",
        ask_price="301",
        ask_quantity="1",
    )
    fee_bbo_event = CanonicalEvent.create(
        schema="market-bbo/v1",
        source=EventSource("binance-testnet-public", "bnbusdt@bookTicker"),
        source_event_key=fee_bbo.source_event_key,
        source_sequence=fee_bbo.source_sequence,
        event_time=fee_bbo.event_time,
        received_time=fee_bbo.received_time,
        correlation_id=generation.source_identity,
        causation_id=None,
        payload={"bid_price": fee_bbo.bid_price, "ask_price": fee_bbo.ask_price},
    )
    runtime.admit_testnet_market_observation(
        event=fee_bbo_event,
        market_event=fee_bbo,
        generation=generation,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=2)),
    )
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=3)))

    open_time_ms = int(boundary.value.timestamp() * 1000) // 60_000 * 60_000
    kline = MarketKline(
        schema_version="market-kline/v1",
        source_event_key=f"binance-spot:BTCUSDT:kline:1m:{open_time_ms}",
        source_sequence=open_time_ms,
        symbol="BTCUSDT",
        interval="1m",
        open_time_ms=open_time_ms,
        close_time_ms=open_time_ms + 59_999,
        event_time=DomainTime(datetime.fromtimestamp((open_time_ms + 59_999) / 1000, timezone.utc)),
        received_time=DomainTime(boundary.value + timedelta(milliseconds=4)),
        open="100",
        high="101",
        low="99",
        close="100.5",
        volume="12",
    )
    source_payload = (
        '{"stream":"btcusdt@kline_1m","data":{"e":"kline","E":'
        + str(int(kline.event_time.value.timestamp() * 1000))
        + ',"s":"BTCUSDT","k":{"s":"BTCUSDT","i":"1m","t":'
        + str(kline.open_time_ms)
        + ',"T":'
        + str(kline.close_time_ms)
        + ',"o":"100","h":"101","l":"99","c":"100.5","v":"12","x":true}}}'
    )
    source_payload_sha256 = hashlib.sha256(source_payload.encode("utf-8")).hexdigest()
    kline_event = CanonicalEvent.create(
        schema=kline.schema_version,
        source=EventSource("binance-testnet-public", "btcusdt@kline_1m"),
        source_event_key=kline.source_event_key,
        source_sequence=kline.source_sequence,
        event_time=kline.event_time,
        received_time=kline.received_time,
        correlation_id=generation.source_identity,
        causation_id=None,
        payload={
            "interval": kline.interval,
            "open_time_ms": kline.open_time_ms,
            "close_time_ms": kline.close_time_ms,
            "event_time_ms": int(kline.event_time.value.timestamp() * 1000),
            "open": kline.open,
            "high": kline.high,
            "low": kline.low,
            "close": kline.close,
            "volume": kline.volume,
            "source_payload": source_payload,
            "source_payload_sha256": source_payload_sha256,
        },
    )
    runtime.admit_testnet_market_observation(
        event=kline_event,
        market_event=kline,
        generation=generation,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=5)),
    )
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=6)))
    assert runtime.active_testnet_market_generation == generation
    assert runtime.testnet_latest_closed_klines() == (kline,)

    account = TestnetAccountState(
        schema_version="testnet-account-state/v1",
        environment="testnet",
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        observation_kind="account_snapshot",
        balances=(
            TestnetAssetBalance("BTC", exact("0"), exact("0")),
            TestnetAssetBalance("USDT", exact("49"), exact("0")),
            TestnetAssetBalance("BNB", exact("10"), exact("0")),
        ),
        exchange_update_time=boundary,
        received_time=DomainTime(boundary.value + timedelta(milliseconds=4)),
        source_channel="account-rest",
        source_event_identity="ticket164:account:1",
        source_payload_sha256=digest("ticket164:account:1"),
    )
    runtime.admit_testnet_observation(account_state=account, admitted_at=account.received_time)
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=5)))
    runtime.fund_testnet_allocation(
        assets={"USDT": exact("49"), "BNB": exact("0.001")},
        inventory_assets=frozenset(),
        source_event_id="ticket164:operator-allocation",
        event_time=account.received_time,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=6)),
    )
    baseline_snapshot = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(boundary.value + timedelta(milliseconds=7))
    )
    assert type(baseline_snapshot) is TestnetSafetyAccountingSnapshotV1
    assert baseline_snapshot.safety_inputs_ready
    assert baseline_snapshot.loss_facts is not None
    assert baseline_snapshot.loss_facts.initial_equity == exact("49", "quote_quantity")
    assert baseline_snapshot.loss_facts.risk_day_baseline == exact("49", "quote_quantity")
    assert baseline_snapshot.current_quote_available == exact("49")
    assert baseline_snapshot.fee_reserve_quote_equivalent.decimal == Decimal("0.3")
    assert baseline_snapshot.fee_reserve_valuations[0].quantity == exact("0.001")

    start_at = DomainTime(boundary.value + timedelta(seconds=2))
    runtime_wall_clock[0] = start_at.value + timedelta(milliseconds=200)
    prestart_at = DomainTime(start_at.value - timedelta(milliseconds=200))
    prestart_account = replace(
        account,
        exchange_update_time=prestart_at,
        received_time=prestart_at,
        source_event_identity="ticket164:account:pre-start",
        source_payload_sha256=digest("ticket164:account:pre-start"),
    )
    runtime.admit_testnet_observation(
        account_state=prestart_account,
        admitted_at=prestart_account.received_time,
    )
    runtime.process_next(
        committed_at=DomainTime(prestart_at.value + timedelta(milliseconds=1))
    )
    _admit_testnet_bbo(
        runtime,
        generation,
        price="100",
        sequence=2,
        at=prestart_at,
    )
    prestart_fee_mark = BestBidOffer(
        schema_version="market-bbo/v1",
        source_event_key="ticket164:bbo:bnb:pre-start",
        source_sequence=3,
        symbol="BNBUSDT",
        event_time=prestart_at,
        received_time=prestart_at,
        bid_price="300",
        bid_quantity="1",
        ask_price="301",
        ask_quantity="1",
    )
    prestart_fee_mark_event = CanonicalEvent.create(
        schema=prestart_fee_mark.schema_version,
        source=EventSource("binance-testnet-public", "bnbusdt@bookTicker"),
        source_event_key=prestart_fee_mark.source_event_key,
        source_sequence=prestart_fee_mark.source_sequence,
        event_time=prestart_fee_mark.event_time,
        received_time=prestart_fee_mark.received_time,
        correlation_id=generation.source_identity,
        causation_id=None,
        payload={"bid_price": prestart_fee_mark.bid_price, "ask_price": prestart_fee_mark.ask_price},
    )
    prestart_fee_receipt = runtime.admit_testnet_market_observation(
        event=prestart_fee_mark_event,
        market_event=prestart_fee_mark,
        generation=generation,
        committed_at=DomainTime(prestart_at.value + timedelta(milliseconds=1)),
    )
    assert prestart_fee_receipt.admitted, prestart_fee_receipt.backpressure
    runtime.process_next(
        committed_at=DomainTime(prestart_at.value + timedelta(milliseconds=2))
    )
    start_request = OperatorCommandRequest(
        schema_version="operator-command-request/v1",
        kind=OperatorCommandKind.START,
        operator_id="ticket164-operator",
        environment="testnet",
        run_id=seed.run_id,
        idempotency_key="ticket164-start",
        nonce="ticket164-start-nonce",
        requested_at=start_at,
        expires_at=DomainTime(start_at.value + timedelta(minutes=1)),
    )
    start_admission = runtime.admit_operator_command(start_request, admitted_at=start_at)
    assert start_admission.admitted and start_admission.preview is not None
    started = runtime.confirm_operator_command(
        start_request.command_id,
        confirmed_at=DomainTime(start_at.value + timedelta(milliseconds=1)),
    )
    assert started.admitted, started.refusal_reason

    fresh_account = replace(
        account,
        exchange_update_time=DomainTime(start_at.value + timedelta(milliseconds=100)),
        received_time=DomainTime(start_at.value + timedelta(milliseconds=101)),
        source_event_identity="ticket164:account:pre-placement",
        source_payload_sha256=digest("ticket164:account:pre-placement"),
    )
    runtime.admit_testnet_observation(
        account_state=fresh_account,
        admitted_at=fresh_account.received_time,
    )
    runtime.process_next(
        committed_at=DomainTime(start_at.value + timedelta(milliseconds=102))
    )
    assert runtime.testnet_budget_snapshot().stop_reason is None

    source_adaptation = f.adaptation_item(
        event_time=start_at.value + timedelta(seconds=1)
    )
    adaptation_observation = replace(
        source_adaptation.adaptation_observation,
        prior_decision=PriorDecisionEvidence(
            state=seed.active_epoch.decision.state,
            decision_id=seed.active_epoch.decision.decision_id,
            decision_time=DomainTime(boundary.value - timedelta(hours=7)),
        ),
    )
    adaptation_event = CanonicalEvent.create(
        schema=adaptation_observation.schema_version,
        source=adaptation_observation.source,
        source_event_key=adaptation_observation.observation_id,
        source_sequence=adaptation_observation.sequence_end,
        event_time=adaptation_observation.event_time,
        received_time=source_adaptation.event.received_time,
        correlation_id=f"ticket-164:{adaptation_observation.observation_id}",
        causation_id=None,
        payload={
            "observation_id": adaptation_observation.observation_id,
            "trend": adaptation_observation.trend,
            "volatility": adaptation_observation.volatility,
            "reference_price": adaptation_observation.reference_price,
        },
    )
    adaptation = make_adaptation_ingress_item(adaptation_event, adaptation_observation)
    runtime.admit_transport_observation(
        adaptation,
        committed_at=DomainTime(source_adaptation.event.received_time.value + timedelta(milliseconds=1)),
    )
    runtime.process_next(committed_at=DomainTime(source_adaptation.event.received_time.value + timedelta(milliseconds=2)))
    fresh_fee_mark_time = DomainTime(start_at.value + timedelta(seconds=1, milliseconds=900))
    runtime_wall_clock[0] = fresh_fee_mark_time.value + timedelta(milliseconds=100)
    fresh_fee_mark = BestBidOffer(
        schema_version="market-bbo/v1",
        source_event_key="ticket164:bbo:bnb:before-dispatch",
        source_sequence=4,
        symbol="BNBUSDT",
        event_time=fresh_fee_mark_time,
        received_time=fresh_fee_mark_time,
        bid_price="300",
        bid_quantity="1",
        ask_price="301",
        ask_quantity="1",
    )
    fresh_fee_mark_event = CanonicalEvent.create(
        schema="market-bbo/v1",
        source=EventSource("binance-testnet-public", "bnbusdt@bookTicker"),
        source_event_key=fresh_fee_mark.source_event_key,
        source_sequence=fresh_fee_mark.source_sequence,
        event_time=fresh_fee_mark.event_time,
        received_time=fresh_fee_mark.received_time,
        correlation_id=generation.source_identity,
        causation_id=None,
        payload={"bid_price": fresh_fee_mark.bid_price, "ask_price": fresh_fee_mark.ask_price},
    )
    runtime.admit_testnet_market_observation(
        event=fresh_fee_mark_event,
        market_event=fresh_fee_mark,
        generation=generation,
        committed_at=fresh_fee_mark.received_time,
    )
    runtime.process_next(committed_at=DomainTime(fresh_fee_mark.received_time.value + timedelta(milliseconds=2)))
    command = runtime.command_states()[0]
    assert command.intent.quantity.decimal * command.intent.price.decimal <= Decimal("25")
    assert runtime.testnet_budget_snapshot().placement_intents == 1
    adapter = _RecordedTestnetAdapter()
    acknowledgement = runtime.dispatch_next(
        adapter,
        dispatched_at=DomainTime(start_at.value + timedelta(seconds=2)),
    )
    assert acknowledgement is not None, runtime.testnet_budget_snapshot()
    assert adapter.calls == 1
    client_order_id = managed_client_order_id(command.intent)
    binding = runtime.testnet_order_binding(client_order_id)
    assert binding.managed_order_id == command.managed_order_id
    assert binding.venue_order_id is None
    assert runtime.testnet_budget_snapshot().placement_intents == 1

    original = ExactDecimal.parse(format(command.intent.quantity.decimal, "f"), kind="native_asset_quantity")
    price = command.intent.price
    assert price is not None
    fill_base = ExactDecimal.parse(
        format(seed.venue_rules.step_size.decimal, "f"), kind="native_asset_quantity"
    )
    fill_quote = ExactDecimal.parse(
        format(fill_base.decimal * price.decimal, "f"), kind="native_asset_quantity"
    )
    first_time = DomainTime(boundary.value + timedelta(seconds=5))
    new_status = _new_update(
        seed=seed,
        generation_id=context.generation_id,
        client_order_id=client_order_id,
        original=original,
        status="NEW",
        cumulative_base=exact("0"),
        cumulative_quote=exact("0"),
        event_time=first_time,
        source_key="ticket164:status:new",
    )
    runtime.admit_testnet_observation(order_update=new_status, admitted_at=new_status.received_time)
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(seconds=6)))
    assert runtime.allocation_projection().fills == ()

    partial_status = _new_update(
        seed=seed,
        generation_id=context.generation_id,
        client_order_id=client_order_id,
        original=original,
        status="PARTIALLY_FILLED",
        cumulative_base=fill_base,
        cumulative_quote=fill_quote,
        event_time=DomainTime(boundary.value + timedelta(seconds=7)),
        source_key="ticket164:status:partial-1",
    )
    first_trade = _new_execution(
        seed=seed,
        generation_id=context.generation_id,
        trade_id=1001,
        client_order_id=client_order_id,
        base_quantity=fill_base,
        quote_quantity=fill_quote,
        price=price,
        commission_quantity=exact("0.00001"),
        commission_asset="BNB",
        event_time=partial_status.exchange_update_time,
        channel="user-data-stream",
    )
    runtime.admit_testnet_observation(
        order_update=partial_status,
        execution=first_trade,
        admitted_at=first_trade.received_time,
    )
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(seconds=8)))
    reservation_id = content_identity("testnet-order-reservation/v1", command.managed_order_id)
    partial_projection = runtime.allocation_projection()
    partial_reservation = partial_projection.reservation(reservation_id)
    assert partial_reservation.state is ReservationState.ACTIVE
    assert partial_reservation.quantity > 0
    assert len(partial_projection.fills) == 1
    assert partial_projection.fills[0].base_quantity == fill_base.decimal
    assert partial_projection.fee_paid("BNB") == Decimal("0.00001")
    post_fill_safety = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(fresh_account.received_time.value + timedelta(seconds=6))
    )
    assert not post_fill_safety.safety_inputs_ready
    # This direct runtime test does not model the application's REST account
    # refresh after each fill, so the last account snapshot has aged out.
    assert post_fill_safety.reason == "testnet_full_account_snapshot_stale"
    assert post_fill_safety.managed_execution_count == 1
    assert post_fill_safety.loss_facts is None

    rest_duplicate = replace(
        first_trade,
        client_order_id=None,
        received_time=DomainTime(boundary.value + timedelta(seconds=9)),
        source_channel="myTrades-rest",
        source_event_identity="myTrades:1001",
        source_payload_sha256=digest("myTrades:1001"),
    )
    duplicate = runtime.admit_testnet_observation(
        execution=rest_duplicate,
        admitted_at=rest_duplicate.received_time,
    )
    assert duplicate.admitted
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(seconds=9, milliseconds=1)))
    assert len(runtime.allocation_projection().fills) == 1
    assert runtime.allocation_projection().fee_paid("BNB") == Decimal("0.00001")

    second_base = fill_base
    second_quote = fill_quote
    second_trade = _new_execution(
        seed=seed,
        generation_id=context.generation_id,
        trade_id=1002,
        client_order_id=client_order_id,
        base_quantity=second_base,
        quote_quantity=second_quote,
        price=price,
        commission_quantity=exact("0.02"),
        commission_asset="USDT",
        event_time=DomainTime(boundary.value + timedelta(seconds=10)),
        channel="user-data-stream",
    )
    duplicate_status_with_new_trade = runtime.admit_testnet_observation(
        order_update=partial_status,
        execution=second_trade,
        admitted_at=second_trade.received_time,
    )
    assert duplicate_status_with_new_trade.admitted
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(seconds=11)))
    assert len(runtime.allocation_projection().fills) == 2
    assert runtime.testnet_order_reconciliation_required(client_order_id)

    total_base = ExactDecimal.parse(
        format(fill_base.decimal + second_base.decimal, "f"), kind="native_asset_quantity"
    )
    total_quote = ExactDecimal.parse(
        format(fill_quote.decimal + second_quote.decimal, "f"), kind="native_asset_quantity"
    )
    canceled = _new_update(
        seed=seed,
        generation_id=context.generation_id,
        client_order_id=client_order_id,
        original=original,
        status="CANCELED",
        cumulative_base=total_base,
        cumulative_quote=total_quote,
        event_time=DomainTime(boundary.value + timedelta(seconds=12)),
        source_key="ticket164:status:canceled",
    )
    runtime.admit_testnet_observation(order_update=canceled, admitted_at=canceled.received_time)
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(seconds=13)))
    terminal_projection = runtime.allocation_projection()
    terminal_reservation = terminal_projection.reservation(reservation_id)
    assert terminal_reservation.quantity == 0
    assert terminal_reservation.state is ReservationState.RECONCILED_TERMINAL
    expected_quote = Decimal("49") - total_quote.decimal - Decimal("0.02")
    assert terminal_projection.balance("USDT", Account.AVAILABLE) == expected_quote
    assert terminal_projection.balance("BTC", Account.INVENTORY) == total_base.decimal
    assert terminal_projection.fee_paid("USDT") == Decimal("0.02")
    assert terminal_projection.fee_paid("BNB") == Decimal("0.00001")
    assert not runtime.testnet_order_reconciliation_required(client_order_id)
    cancellation_candidates = runtime.testnet_fill_consequence_candidates()
    assert len(cancellation_candidates) == 1
    assert cancellation_candidates[0].managed_order_id == command.managed_order_id
    assert cancellation_candidates[0].terminal_order_state == "CANCELLED"
    cancelled_partial_resolution = runtime.resolve_testnet_fill_consequence(
        managed_order_id=command.managed_order_id,
        safety_evaluation=None,
        committed_at=DomainTime(canceled.received_time.value + timedelta(milliseconds=1)),
    )
    assert cancelled_partial_resolution.disposition.value == "REFUSED"
    assert cancelled_partial_resolution.reason == "terminal_order_cancelled_with_partial_fills"
    assert cancelled_partial_resolution.retryable is False
    assert runtime.testnet_budget_snapshot().stop_reason is not None
    assert runtime.testnet_fill_consequence_candidates() == ()
    assert len(runtime.command_states()) == 1

    # A later full account snapshot reconciles exact execution-derived balances.
    full_snapshot = replace(
        account,
        balances=(
            TestnetAssetBalance("BTC", exact(format(total_base.decimal, "f")), exact("0")),
            TestnetAssetBalance("USDT", exact(format(expected_quote, "f")), exact("0")),
            TestnetAssetBalance("BNB", exact("9.99999"), exact("0")),
        ),
        exchange_update_time=DomainTime(boundary.value + timedelta(seconds=14)),
        received_time=DomainTime(boundary.value + timedelta(seconds=14, milliseconds=1)),
        source_event_identity="ticket164:account:final",
        source_payload_sha256=digest("ticket164:account:final"),
    )
    runtime.admit_testnet_observation(
        account_state=full_snapshot,
        admitted_at=full_snapshot.received_time,
    )
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(seconds=14, milliseconds=2)))
    unmanaged = runtime.testnet_unmanaged_balance_deltas()
    assert all(item.asset != "BNB" for item in unmanaged)
    assert runtime.testnet_account_reconciliation_status(
        at=DomainTime(boundary.value + timedelta(seconds=15))
    ).ready
    bnb_available = runtime.allocation_projection().balance("BNB", Account.AVAILABLE)
    assert bnb_available == Decimal("0.00099")

    # Partial account updates are retained as facts; they never replace the full
    # snapshot or mutate allocation journal balances.
    before_snapshot = runtime.allocation_projection()
    changed_snapshot = replace(
        full_snapshot,
        observation_kind="changed_balances",
        balances=(TestnetAssetBalance("USDT", exact("1"), exact("0")),),
        exchange_update_time=DomainTime(boundary.value + timedelta(seconds=14)),
        received_time=DomainTime(boundary.value + timedelta(seconds=14, milliseconds=1)),
        source_channel="user-data-stream",
        source_event_identity="ticket164:account:changed",
        source_payload_sha256=digest("ticket164:account:changed"),
    )
    runtime.admit_testnet_observation(
        account_state=changed_snapshot,
        admitted_at=changed_snapshot.received_time,
    )
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(seconds=15)))
    assert runtime.allocation_projection() == before_snapshot

    # The delayed submit acknowledgement cannot regress the authenticated status,
    # and restart does not repeat the already transmitted placement.
    runtime.admit_transport_observation(
        acknowledgement,
        committed_at=DomainTime(boundary.value + timedelta(seconds=16)),
    )
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(seconds=17)))
    assert runtime.command_states()[0].venue_order_state is VenueOrderState.CANCELLED
    rest_cursor_overlap = replace(
        second_trade,
        client_order_id=None,
        received_time=DomainTime(boundary.value + timedelta(seconds=17, milliseconds=1)),
        source_channel="myTrades-rest",
        source_event_identity="myTrades:1002",
        source_payload_sha256=digest("myTrades:1002"),
    )
    account_marker = TestnetAccountMarker(
        schema_version="testnet-account-marker/v1",
        account_type="SPOT",
        update_time_ms=int((boundary.value + timedelta(seconds=18)).timestamp() * 1000),
        known_order_ids=(),
        balances_digest=digest("ticket164:account-final-marker"),
    )
    recovery_market_at = DomainTime(boundary.value + timedelta(seconds=17, milliseconds=500))
    runtime_wall_clock[0] = recovery_market_at.value + timedelta(milliseconds=500)
    _admit_testnet_bbo(
        runtime,
        generation,
        price="100",
        sequence=3,
        at=recovery_market_at,
    )
    fee_bbo = BestBidOffer(
        schema_version="market-bbo/v1",
        source_event_key="ticket164:bbo:bnb:recovery-refresh",
        source_sequence=5,
        symbol="BNBUSDT",
        event_time=recovery_market_at,
        received_time=recovery_market_at,
        bid_price="300",
        bid_quantity="1",
        ask_price="301",
        ask_quantity="1",
    )
    fee_bbo_event = CanonicalEvent.create(
        schema=fee_bbo.schema_version,
        source=EventSource("binance-testnet-public", "bnbusdt@bookTicker"),
        source_event_key=fee_bbo.source_event_key,
        source_sequence=fee_bbo.source_sequence,
        event_time=fee_bbo.event_time,
        received_time=fee_bbo.received_time,
        correlation_id=generation.source_identity,
        causation_id=None,
        payload={"bid_price": fee_bbo.bid_price, "ask_price": fee_bbo.ask_price},
    )
    fee_bbo_receipt = runtime.admit_testnet_market_observation(
        event=fee_bbo_event,
        market_event=fee_bbo,
        generation=generation,
        committed_at=DomainTime(recovery_market_at.value + timedelta(milliseconds=1)),
    )
    assert fee_bbo_receipt.admitted, fee_bbo_receipt.backpressure
    runtime.process_next(
        committed_at=DomainTime(recovery_market_at.value + timedelta(milliseconds=2))
    )
    restarted = SQLiteModeIsolatedRuntime.reopen_testnet(
        path,
        ingress_policy=f.ingress_policy(),
        account_marker=account_marker,
        credential=_credential(),
        observed_at=DomainTime(boundary.value + timedelta(seconds=18)),
        authenticated_observations=(rest_cursor_overlap,),
        recovered_at=DomainTime(boundary.value + timedelta(seconds=18)),
    )
    assert restarted.allocation_projection() == before_snapshot
    recovery_status = restarted.testnet_recovery_status(
        at=DomainTime(boundary.value + timedelta(seconds=19))
    )
    assert recovery_status.ready
    assert recovery_status.open_managed_orders == 0
    assert recovery_status.unresolved_command_ids == ()
    assert restarted.dispatch_next(adapter, dispatched_at=DomainTime(boundary.value + timedelta(seconds=19))) is None
    assert adapter.calls == 1

    # A trade may arrive after an authenticated terminal cancel snapshot. It
    # remains a financial fact and is booked exactly once while reconciliation
    # STOP stays latched.
    late_trade = _new_execution(
        seed=seed,
        generation_id=context.generation_id,
        trade_id=1003,
        client_order_id=None,
        base_quantity=fill_base,
        quote_quantity=fill_quote,
        price=price,
        commission_quantity=exact("0.00001"),
        commission_asset="BNB",
        event_time=DomainTime(boundary.value + timedelta(seconds=20)),
        channel="myTrades-rest",
    )
    restarted.admit_testnet_observation(
        execution=late_trade,
        admitted_at=late_trade.received_time,
    )
    restarted.process_next(committed_at=DomainTime(late_trade.received_time.value + timedelta(milliseconds=1)))
    late_projection = restarted.allocation_projection()
    assert tuple(fill.fill_id for fill in late_projection.fills).count(
        late_trade.execution_identity
    ) == 1
    assert late_projection.balance("BTC", Account.INVENTORY) == total_base.decimal + fill_base.decimal
    assert late_projection.fee_paid("BNB") == Decimal("0.00002")
    assert late_projection.reservation(reservation_id).state is ReservationState.RECONCILED_TERMINAL
    assert restarted.testnet_order_reconciliation_required(client_order_id)
    assert restarted.testnet_budget_snapshot().stop_reason is not None

    duplicate_late_trade = replace(
        late_trade,
        received_time=DomainTime(late_trade.received_time.value + timedelta(seconds=1)),
        source_event_identity="myTrades:1003:overlap",
        source_payload_sha256=digest("myTrades:1003:overlap"),
    )
    restarted.admit_testnet_observation(
        execution=duplicate_late_trade,
        admitted_at=duplicate_late_trade.received_time,
    )
    restarted.process_next(
        committed_at=DomainTime(duplicate_late_trade.received_time.value + timedelta(milliseconds=1))
    )
    deduped_projection = restarted.allocation_projection()
    assert len(deduped_projection.fills) == 3
    assert deduped_projection.balance("BTC", Account.INVENTORY) == late_projection.balance(
        "BTC", Account.INVENTORY
    )
    assert deduped_projection.fee_paid("BNB") == Decimal("0.00002")

    unvalued_fee_trade = _new_execution(
        seed=seed,
        generation_id=context.generation_id,
        trade_id=1004,
        client_order_id=None,
        base_quantity=fill_base,
        quote_quantity=fill_quote,
        price=price,
        commission_quantity=exact("0.25"),
        commission_asset="DOGE",
        event_time=DomainTime(boundary.value + timedelta(seconds=22)),
        channel="user-data-stream",
    )
    restarted.admit_testnet_observation(
        execution=unvalued_fee_trade,
        admitted_at=unvalued_fee_trade.received_time,
    )
    restarted.process_next(
        committed_at=DomainTime(unvalued_fee_trade.received_time.value + timedelta(milliseconds=1))
    )
    unresolved = restarted.testnet_unresolved_financial_facts()
    assert len(unresolved) == 1
    assert type(unresolved[0]) is TestnetUnresolvedFinancialFactV1
    assert unresolved[0].execution_identity == unvalued_fee_trade.execution_identity
    assert unresolved[0].managed_order_id == runtime.testnet_order_binding(client_order_id).managed_order_id
    assert unresolved[0].execution.commission_asset == "DOGE"
    assert unresolved[0].execution.commission_quantity == exact("0.25")
    assert unresolved[0].reason == "testnet_unsupported_fee_asset_requires_valuation"
    assert len(restarted.allocation_projection().fills) == 3
    assert restarted.testnet_budget_snapshot().stop_reason is not None

    duplicate_unvalued_fee = replace(
        unvalued_fee_trade,
        received_time=DomainTime(unvalued_fee_trade.received_time.value + timedelta(seconds=1)),
        source_channel="myTrades-rest",
        source_event_identity="myTrades:1004",
        source_payload_sha256=digest("myTrades:1004"),
    )
    restarted.admit_testnet_observation(
        execution=duplicate_unvalued_fee,
        admitted_at=duplicate_unvalued_fee.received_time,
    )
    restarted.process_next(
        committed_at=DomainTime(duplicate_unvalued_fee.received_time.value + timedelta(milliseconds=1))
    )
    assert restarted.testnet_unresolved_financial_facts() == unresolved
    assert len(restarted.allocation_projection().fills) == 3


def test_ticket164_ambiguous_dispatch_stops_all_new_placements_without_retry(tmp_path) -> None:
    adapter = _RecordedTestnetAdapter(ambiguous_submission=True)
    runtime, _seed, _context, _generation, _safety, placed, _adapter, at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="ambiguous-submit",
            adapter=adapter,
        )
    )

    command = next(
        state for state in runtime.command_states()
        if state.intent.command_id == placed.command_id
    )
    assert command.lifecycle.value == "OUTCOME_UNKNOWN"
    assert runtime.testnet_budget_snapshot().stop_reason == "testnet_command_outcome_unknown"

    assert runtime.dispatch_next(
        adapter,
        dispatched_at=DomainTime(at.value + timedelta(seconds=1)),
    ) is None
    assert adapter.calls == 1
    assert next(
        state for state in runtime.command_states()
        if state.intent.command_id == placed.command_id
    ).lifecycle.value == "OUTCOME_UNKNOWN"


def test_ticket164_production_adapter_is_rejected_before_dispatch_mutation(tmp_path) -> None:
    adapter = _RecordedTestnetAdapter(environment="production")
    runtime, _seed, _context, _generation, _safety, placed, _adapter, at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="environment-mismatch",
            adapter=adapter,
            dispatch=False,
        )
    )
    before = runtime.command_states()

    with pytest.raises(
        ValueError,
        match="Testnet runtime requires an environment-bound Testnet adapter",
    ):
        runtime.dispatch_next(
            adapter,
            dispatched_at=DomainTime(at.value + timedelta(milliseconds=7)),
        )

    assert adapter.calls == 0
    assert runtime.command_states() == before
    assert next(
        state for state in runtime.command_states()
        if state.intent.command_id == placed.command_id
    ).lifecycle.value == "DISPATCH_READY"


def test_ticket164_unmanaged_balance_drift_blocks_new_exposure(tmp_path) -> None:
    boundary = DomainTime(datetime.now(timezone.utc) - timedelta(seconds=1))
    seed = _seed(boundary)
    origin_marker = _origin_marker(boundary)
    account_generation = _testnet_generation(origin_marker)
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id="account-scope:ticket164-unmanaged",
        generation_id=account_generation.generation_id,
        allocation_id=content_identity("ticket164-allocation/v1", {"run_id": seed.run_id, "case": "unmanaged"}),
        base_asset="BTC",
        quote_asset="USDT",
        limits=_limits(),
        testnet_generation=account_generation,
        origin_account_marker=origin_marker,
    )
    runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "ticket164-unmanaged.db",
        seed=seed,
        ingress_policy=f.ingress_policy(),
        testnet_context=context,
        testnet_readiness_started_at=boundary,
    )
    baseline = TestnetAccountState(
        schema_version="testnet-account-state/v1",
        environment="testnet",
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        observation_kind="account_snapshot",
        balances=(
            TestnetAssetBalance("BTC", exact("0"), exact("0")),
            TestnetAssetBalance("USDT", exact("50"), exact("0")),
            TestnetAssetBalance("BNB", exact("10"), exact("0")),
        ),
        exchange_update_time=boundary,
        received_time=DomainTime(boundary.value + timedelta(milliseconds=1)),
        source_channel="account-rest",
        source_event_identity="ticket164:unmanaged:baseline",
        source_payload_sha256=digest("ticket164:unmanaged:baseline"),
    )
    runtime.admit_testnet_observation(account_state=baseline, admitted_at=baseline.received_time)
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=2)))
    runtime.fund_testnet_allocation(
        assets={"USDT": exact("50")},
        inventory_assets=frozenset(),
        source_event_id="ticket164:unmanaged:allocation",
        event_time=baseline.received_time,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=3)),
    )
    changed = replace(
        baseline,
        balances=(
            TestnetAssetBalance("BTC", exact("0"), exact("0")),
            TestnetAssetBalance("USDT", exact("50"), exact("0")),
            TestnetAssetBalance("BNB", exact("9.5"), exact("0")),
        ),
        exchange_update_time=DomainTime(boundary.value + timedelta(seconds=1)),
        received_time=DomainTime(boundary.value + timedelta(seconds=1, milliseconds=1)),
        source_event_identity="ticket164:unmanaged:changed",
        source_payload_sha256=digest("ticket164:unmanaged:changed"),
    )
    runtime.admit_testnet_observation(account_state=changed, admitted_at=changed.received_time)
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(seconds=1, milliseconds=2)))

    report = runtime.testnet_unmanaged_balance_deltas()
    bnb = next(item for item in report if item.asset == "BNB")
    assert (bnb.baseline_free, bnb.current_free, bnb.free_change) == (
        exact("10"), exact("9.5"), exact("-0.5")
    )
    assert runtime.testnet_budget_snapshot().stop_reason == (
        "testnet_unmanaged_account_balance_changed_requires_reconciliation"
    )


def test_ticket164_saved_plan_preview_is_available_offline_before_runtime_reopen(tmp_path) -> None:
    boundary = DomainTime(datetime.now(timezone.utc) - timedelta(seconds=1))
    seed = _seed(boundary)
    marker = _origin_marker(boundary)
    generation = _testnet_generation(marker)
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id="account-scope:ticket164-preview",
        generation_id=generation.generation_id,
        allocation_id=content_identity("ticket164-allocation/v1", {"run_id": seed.run_id, "case": "preview"}),
        base_asset="BTC",
        quote_asset="USDT",
        limits=_limits(),
        testnet_generation=generation,
        origin_account_marker=marker,
    )
    path = tmp_path / "ticket164-preview.db"
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=f.ingress_policy(),
        testnet_context=context,
        testnet_readiness_started_at=boundary,
    )

    assert runtime.testnet_plan_preview is None
    assert SQLiteModeIsolatedRuntime.load_testnet_plan_preview(path) is None


_READINESS_ANCHOR = DomainTime(datetime(2026, 12, 10, 8, 0, 0, tzinfo=timezone.utc))


def _readiness_runtime(tmp_path, *, anchor: DomainTime = _READINESS_ANCHOR):
    seed = _seed(anchor)
    marker = _origin_marker(anchor)
    generation = _testnet_generation(marker)
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id="account-scope:ticket164-readiness",
        generation_id=generation.generation_id,
        allocation_id=content_identity("ticket164-allocation/v1", {"case": "readiness"}),
        base_asset="BTC",
        quote_asset="USDT",
        limits=_limits(),
        testnet_generation=generation,
        origin_account_marker=marker,
    )
    path = tmp_path / "ticket164-readiness.db"

    def open_runtime(started_at: DomainTime | None):
        return SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=f.ingress_policy(),
            testnet_context=context,
            testnet_readiness_started_at=started_at,
        )

    return path, open_runtime


def _stored_readiness_anchor(path) -> str:
    connection = sqlite3.connect(path)
    try:
        return str(
            connection.execute(
                "SELECT readiness_started_at FROM runtime_testnet_budget WHERE singleton = 1"
            ).fetchone()[0]
        )
    finally:
        connection.close()


def _confirm_start_at(runtime, at: DomainTime, label: str):
    request = OperatorCommandRequest(
        schema_version="operator-command-request/v1",
        kind=OperatorCommandKind.START,
        operator_id="ticket164-readiness",
        environment="testnet",
        run_id=runtime.projection().run_id,
        idempotency_key=f"ticket164-readiness:{label}",
        nonce=f"ticket164-readiness:{label}:nonce",
        requested_at=at,
        expires_at=DomainTime(at.value + timedelta(seconds=30)),
    )
    runtime.admit_operator_command(request, admitted_at=at)
    return runtime.confirm_operator_command(request.command_id, confirmed_at=at)


def test_ticket164_readiness_anchor_is_the_supplied_clock_and_survives_reopen(tmp_path) -> None:
    path, open_runtime = _readiness_runtime(tmp_path)
    open_runtime(_READINESS_ANCHOR)
    assert _stored_readiness_anchor(path) == _READINESS_ANCHOR.identity_payload()

    # A host wall clock far from the injected clock cannot move the anchor on reopen.
    open_runtime(DomainTime(datetime.now(timezone.utc)))
    open_runtime(None)
    assert _stored_readiness_anchor(path) == _READINESS_ANCHOR.identity_payload()


def test_ticket164_new_testnet_runtime_requires_authoritative_readiness_time(tmp_path) -> None:
    _path, open_runtime = _readiness_runtime(tmp_path)
    with pytest.raises(ValueError, match="authoritative readiness start time"):
        open_runtime(None)


@pytest.mark.parametrize(
    ("elapsed", "expired"),
    (
        (timedelta(0), False),
        (timedelta(seconds=299, milliseconds=999), False),
        (timedelta(seconds=300), True),
        (timedelta(seconds=300, milliseconds=1), True),
        (timedelta(milliseconds=-1), True),
    ),
)
def test_ticket164_start_readiness_deadline_boundary_uses_injected_clock(
    tmp_path, elapsed: timedelta, expired: bool
) -> None:
    _path, open_runtime = _readiness_runtime(tmp_path)
    runtime = open_runtime(_READINESS_ANCHOR)

    receipt = _confirm_start_at(
        runtime, DomainTime(_READINESS_ANCHOR.value + elapsed), "boundary"
    )

    assert (receipt.refusal_reason == "testnet_readiness_deadline_expired") is expired


def test_ticket164_stop_remains_available_after_readiness_expiry(tmp_path) -> None:
    from gridlab.canonical.operator_controls import StopDisposition

    _path, open_runtime = _readiness_runtime(tmp_path)
    runtime = open_runtime(_READINESS_ANCHOR)
    late = DomainTime(_READINESS_ANCHOR.value + timedelta(seconds=301))
    refused = _confirm_start_at(runtime, late, "late-start")
    assert refused.refusal_reason == "testnet_readiness_deadline_expired"

    stop = OperatorCommandRequest(
        schema_version="operator-command-request/v1",
        kind=OperatorCommandKind.OPERATOR_STOP,
        operator_id="ticket164-readiness",
        environment="testnet",
        run_id=runtime.projection().run_id,
        idempotency_key="ticket164-readiness:stop",
        nonce="ticket164-readiness:stop-nonce",
        requested_at=late,
        expires_at=DomainTime(late.value + timedelta(seconds=30)),
        disposition=StopDisposition.RETAIN_HOLDING,
    )
    admitted = runtime.admit_operator_command(stop, admitted_at=late)
    assert admitted.admitted
    applied = runtime.confirm_operator_command(stop.command_id, confirmed_at=late)
    assert applied.admitted
    assert applied.refusal_reason is None


def test_ticket164_diagnostic_order_preview_start_and_durable_dispatch(tmp_path) -> None:
    from gridlab.canonical.operator_controls import InventoryBasis
    from gridlab.canonical.safety import ClockEvidence
    from gridlab.runtime.testnet import decode_testnet_account_state, testnet_account_marker_from_rest_snapshot
    from gridlab.runtime.testnet_application import (
        TestnetApplicationConfig,
        TestnetApplicationControl,
        TestnetMode,
    )

    boundary = DomainTime(datetime.now(timezone.utc))
    rules = replace(
        _seed(boundary).venue_rules,
        observed_at=boundary,
        environment="testnet",
        tick_size=exact("0.01", "price_increment"),
        step_size=exact("0.00001", "quantity_increment"),
        minimum_price=exact("0.01", "price"),
        minimum_quantity=exact("0.00001", "base_quantity"),
        minimum_notional=exact("5", "quote_quantity"),
        maximum_quantity=None,
        maximum_notional=None,
        symbol_status="TRADING",
        spot_trading_allowed=True,
        limit_maker_supported=True,
        contradictory=False,
        foreign_open_orders=0,
    )
    account_payload = {
        "accountType": "SPOT",
        "updateTime": int(boundary.value.timestamp() * 1000),
        "balances": [
            {"asset": "BTC", "free": "0", "locked": "0"},
            {"asset": "USDT", "free": "100", "locked": "0"},
        ],
    }
    account_marker = testnet_account_marker_from_rest_snapshot(account_payload, ())
    generation = _testnet_generation(account_marker)
    account_scope_id = "account-scope:ticket164-diagnostic"
    account_state = decode_testnet_account_state(
        account_payload,
        account_scope_id=account_scope_id,
        generation_id=generation.generation_id,
        received_at=boundary,
        source_channel="recorded-testnet-rest-account",
        source_payload=json.dumps(account_payload, separators=(",", ":")),
    )
    quote = TestnetDiagnosticQuoteEvidenceV1(
        schema_version="testnet-diagnostic-quote-evidence/v1",
        environment="testnet",
        symbol="BTCUSDT",
        bid_price=exact("100.49", "price"),
        ask_price=exact("100.50", "price"),
        request_started_at=DomainTime(boundary.value - timedelta(milliseconds=100)),
        response_received_at=boundary,
        method="GET",
        path="/api/v3/ticker/bookTicker",
        status_code=200,
        response_payload_sha256=digest("recorded-diagnostic-book-ticker"),
    )
    base_seed = _seed(boundary)
    seed = replace(
        base_seed,
        environment="testnet",
        active_epoch=None,
        active_epoch_started_at=boundary,
        last_transition_completed_at=None,
        venue_rules=rules,
        bootstrap_evidence=None,
        admission_context=None,
        safety=None,
        inventory_basis=InventoryBasis(
            basis_id=content_identity("ticket164-diagnostic-inventory/v1", account_state.state_identity),
            source=f"recorded-testnet-account:{account_state.state_identity}",
            base_asset="BTC",
            quantity=exact("0", "base_quantity"),
            authoritative=True,
            reconciled_at=boundary,
        ),
        old_orders=(),
        late_fill_postings=(),
        request_submitted=False,
        cancellation_submitted=False,
        reconciliation_complete=True,
        activation_committed=False,
        grid_lifecycle="DIAGNOSTIC_ORDER_SMOKE",
        diagnostic_quote_evidence=quote,
    )
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id=account_scope_id,
        generation_id=generation.generation_id,
        allocation_id=content_identity("ticket164-diagnostic-allocation/v1", seed.run_id),
        base_asset="BTC",
        quote_asset="USDT",
        limits=_limits(),
        testnet_generation=generation,
        origin_account_marker=account_marker,
    )
    path = tmp_path / "ticket164-diagnostic.db"
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=f.ingress_policy(),
        testnet_context=context,
        testnet_readiness_started_at=boundary,
    )
    account_receipt = runtime.admit_testnet_observation(
        account_state=account_state,
        admitted_at=boundary,
    )
    assert account_receipt.admitted
    assert runtime.process_next(committed_at=boundary) is not None
    runtime.fund_testnet_allocation(
        assets={"USDT": exact("25")},
        inventory_assets=frozenset(),
        source_event_id=account_state.state_identity,
        event_time=boundary,
        committed_at=boundary,
    )
    decision_at = DomainTime(datetime.now(timezone.utc))
    account_status = runtime.testnet_account_reconciliation_status(at=decision_at)
    allocation = runtime.allocation_projection()
    readiness = TestnetDiagnosticReadinessV1(
        schema_version="testnet-diagnostic-readiness/v1",
        run_id=seed.run_id,
        account_scope_id=account_scope_id,
        generation_id=generation.generation_id,
        observed_at=decision_at,
        quote_evidence=replace(
            quote,
            request_started_at=DomainTime(decision_at.value - timedelta(milliseconds=200)),
            response_received_at=DomainTime(decision_at.value - timedelta(milliseconds=100)),
        ),
        venue_rules_id=rules.evidence_id,
        venue_rules_observed_at=boundary,
        clock_evidence=ClockEvidence(
            schema_version="clock-evidence/v1",
            condition=EvidenceCondition.HEALTHY,
            request_sent_at=DomainTime(decision_at.value - timedelta(seconds=1)),
            response_received_at=DomainTime(decision_at.value - timedelta(milliseconds=100)),
            venue_time=decision_at,
            scheduling_delay=exact("1", "duration_seconds"),
            authenticated_timestamp_rejected=False,
            evidence_id=digest("recorded-diagnostic-clock"),
        ),
        account_snapshot_identity=account_status.snapshot_identity,
        account_received_at=account_status.observed_at,
        account_reconciliation_identity=content_identity(
            "testnet-diagnostic-account-reconciliation/v1", account_status
        ),
        rest_overlap_identity=digest("recorded-diagnostic-rest-overlap"),
        allocation_fingerprint=allocation.fingerprint,
        allocation_processing_position=allocation.processing_position,
        order_quote_principal=exact("10", "quote_quantity"),
        clock_calibration_identity=digest("recorded-clock-calibration"),
        clock_sample_age_seconds=Decimal("1"),
        clock_sample_round_trip_ms=Decimal("1000"),
        clock_calibration_uncertainty_ms=Decimal("250"),
        clock_validation_age_seconds=Decimal("1"),
        clock_validation_round_trip_ms=Decimal("1000"),
        corrected_time_uncertainty_ms=Decimal("750"),
        corrected_time_residual_ms=Decimal("50"),
    )
    # Exercise the inclusive 800 ms effective boundary through durable plan
    # admission and final command dispatch, while retaining the independent
    # 500 ms calibration uncertainty and measured residual ceilings.
    with pytest.raises(ValueError, match="clock calibration quality"):
        replace(readiness, corrected_time_uncertainty_ms=Decimal("750.001"))
    with pytest.raises(ValueError, match="clock calibration quality"):
        replace(readiness, corrected_time_residual_ms=Decimal("500"))
    with pytest.raises(ValueError, match="clock calibration quality"):
        replace(readiness, clock_calibration_uncertainty_ms=Decimal("500.001"))
    with pytest.raises(ValueError, match="clock calibration quality"):
        replace(readiness, clock_validation_round_trip_ms=Decimal("1000.001"))
    replace(
        readiness,
        clock_sample_age_seconds=Decimal("90"),
        clock_validation_age_seconds=Decimal("90"),
        corrected_time_uncertainty_ms=Decimal("0"),
        corrected_time_residual_ms=Decimal("500"),
    )
    with pytest.raises(ValueError, match="clock calibration quality"):
        replace(readiness, corrected_time_residual_ms=Decimal("500.001"))
    preview = runtime.testnet_initial_plan_preview(
        previewed_at=decision_at,
        expires_at=DomainTime(decision_at.value + timedelta(seconds=120)),
        diagnostic_readiness=readiness,
    )
    assert preview.schema_version == "testnet-plan-preview/v2"
    assert preview.epoch_id == seed.runtime_scope_id
    assert preview.order_intents[0].command_kind == CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER.value
    assert preview.order_intents[0].order_type == "LIMIT_MAKER"
    assert preview.gross_quote.decimal <= Decimal("10")

    config = TestnetApplicationConfig(
        mode=TestnetMode.ORDER_SMOKE,
        database_path=path,
        initial_quote_allocation_usdt=Decimal("25"),
    )
    control = TestnetApplicationControl(config=config, clock=lambda: decision_at)
    control.invoke(
        runtime,
        action="start",
        operator_id="diagnostic-operator",
        confirmed=True,
        confirmed_plan_digest=preview.preview_digest,
        diagnostic_readiness_factory=lambda _at: readiness,
    )
    while runtime.process_next(committed_at=decision_at) is not None:
        pass
    assert runtime.testnet_plan_authorization.preview_digest == preview.preview_digest
    assert runtime.testnet_budget_snapshot().placement_intents == len(preview.order_intents)

    class _CaptureAdapter(_RecordedTestnetAdapter):
        def dispatch(self, command, *, attempt_number, dispatched_at, follow_on_authorization=None):
            assert command.command_kind is CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER
            binding = runtime.testnet_order_binding(managed_client_order_id(command))
            assert binding.managed_order_id == command.managed_order_id
            assert binding.venue_order_id is None
            assert runtime.allocation_projection().balance("USDT", Account.RESERVED) > 0
            return super().dispatch(
                command,
                attempt_number=attempt_number,
                dispatched_at=dispatched_at,
                follow_on_authorization=follow_on_authorization,
            )

    adapter = _CaptureAdapter()
    dispatched_at = DomainTime(decision_at.value + timedelta(milliseconds=500))
    acknowledgement = runtime.dispatch_next(adapter, dispatched_at=dispatched_at)
    assert acknowledgement is not None, runtime.testnet_budget_snapshot().stop_reason
    receipt = runtime.admit_transport_observation(acknowledgement, committed_at=dispatched_at)
    assert receipt.admitted
    assert runtime.process_next(committed_at=dispatched_at) is not None
    assert adapter.calls == 1
    assert runtime.testnet_budget_snapshot().placement_intents == 1
    assert runtime.testnet_budget_snapshot().open_managed_orders == 1

    command_count = len(runtime.projection().command_states)
    with pytest.raises(ValueError, match="readiness expired"):
        TestnetApplicationControl(
            config=config,
            clock=lambda: DomainTime(decision_at.value + timedelta(seconds=6)),
        ).invoke(
            runtime,
            action="start",
            operator_id="diagnostic-operator",
            confirmed=True,
            confirmed_plan_digest=preview.preview_digest,
            diagnostic_readiness_factory=lambda _at: readiness,
        )
    assert len(runtime.projection().command_states) == command_count
    assert adapter.calls == 1

    order_intent = runtime.testnet_plan_preview.order_intents[0]
    client_order_id = managed_client_order_id(
        next(
            state.intent
            for state in runtime.projection().command_states
            if state.intent.command_kind is CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER
        )
    )
    fill_at = DomainTime(decision_at.value + timedelta(seconds=1))
    fill_quantity = exact("0.01", "native_asset_quantity")
    fill_quote = ExactDecimal.parse(
        format(fill_quantity.decimal * order_intent.price.decimal, "f"),
        kind="native_asset_quantity",
    )
    execution = TestnetExecution(
        schema_version="testnet-execution/v1",
        environment="testnet",
        account_scope_id=account_scope_id,
        generation_id=generation.generation_id,
        symbol="BTCUSDT",
        client_order_id=client_order_id,
        venue_order_id="101",
        trade_id=1,
        side="BUY",
        last_base_quantity=fill_quantity,
        last_quote_quantity=fill_quote,
        last_price=order_intent.price,
        commission_quantity=exact("0.001", "native_asset_quantity"),
        commission_asset="USDT",
        exchange_transaction_time=fill_at,
        received_time=fill_at,
        source_channel="recorded-testnet-user-stream",
        source_event_identity=digest("recorded-diagnostic-fill-event"),
        source_payload_sha256=digest("recorded-diagnostic-fill-payload"),
    )
    order_update = TestnetOrderUpdate(
        schema_version="testnet-order-update/v1",
        environment="testnet",
        account_scope_id=account_scope_id,
        generation_id=generation.generation_id,
        symbol="BTCUSDT",
        client_order_id=client_order_id,
        venue_order_id="101",
        execution_type="CANCELED",
        order_status="CANCELED",
        original_base_quantity=exact(order_intent.quantity.source, "native_asset_quantity"),
        cumulative_base_quantity=fill_quantity,
        cumulative_quote_quantity=fill_quote,
        exchange_update_time=fill_at,
        received_time=fill_at,
        source_channel="recorded-testnet-user-stream",
        source_event_identity=digest("recorded-diagnostic-cancelled-order-update"),
        source_payload_sha256=digest("recorded-diagnostic-cancelled-order-payload"),
    )

    class _CancelRaceAdapter(_RecordedTestnetAdapter):
        def dispatch(self, command, *, attempt_number, dispatched_at, follow_on_authorization=None):
            if command.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER:
                for observation in (execution, order_update):
                    receipt = runtime.admit_testnet_observation(
                        **({"execution": observation} if type(observation) is TestnetExecution else {"order_update": observation}),
                        admitted_at=dispatched_at,
                    )
                    assert receipt.admitted or receipt.duplicate
                    while runtime.process_next(committed_at=dispatched_at) is not None:
                        pass
            return super().dispatch(
                command,
                attempt_number=attempt_number,
                dispatched_at=dispatched_at,
                follow_on_authorization=follow_on_authorization,
            )

    # STOP remains available after the six-second negative START check has
    # shown the saved readiness is stale.
    stop_at = DomainTime(decision_at.value + timedelta(seconds=7))
    TestnetApplicationControl(config=config, clock=lambda: stop_at).invoke(
        runtime,
        action="stop",
        operator_id="diagnostic-operator",
        confirmed=True,
    )
    while runtime.process_next(committed_at=stop_at) is not None:
        pass
    cancel_adapter = _CancelRaceAdapter()
    cancel_acknowledgement = runtime.dispatch_next(
        cancel_adapter,
        dispatched_at=stop_at,
    )
    assert cancel_acknowledgement is not None
    receipt = runtime.admit_transport_observation(
        cancel_acknowledgement,
        committed_at=stop_at,
    )
    assert receipt.admitted
    while runtime.process_next(committed_at=stop_at) is not None:
        pass
    assert runtime.testnet_budget_snapshot().open_managed_orders == 0
    assert runtime.testnet_budget_snapshot().stop_reason is not None
    assert runtime.testnet_unmanaged_balance_deltas() == ()

    rest_at = DomainTime(stop_at.value + timedelta(seconds=1))
    final_account_payload = {
        "accountType": "SPOT",
        "updateTime": int(rest_at.value.timestamp() * 1000),
        "balances": [
            {"asset": "BTC", "free": "0.01", "locked": "0"},
            {"asset": "USDT", "free": format(Decimal("100") - fill_quote.decimal - Decimal("0.001"), "f"), "locked": "0"},
        ],
    }
    final_account = decode_testnet_account_state(
        final_account_payload,
        account_scope_id=account_scope_id,
        generation_id=generation.generation_id,
        received_at=rest_at,
        source_channel="recorded-testnet-rest-account-reconciliation",
        source_payload=json.dumps(final_account_payload, separators=(",", ":")),
    )
    rest_order_update = replace(
        order_update,
        exchange_update_time=rest_at,
        received_time=rest_at,
        source_channel="recorded-testnet-rest-openOrders",
        source_event_identity=digest("recorded-diagnostic-rest-cancelled-order-update"),
        source_payload_sha256=digest("recorded-diagnostic-rest-cancelled-order-payload"),
    )
    for observation in (replace(execution, received_time=rest_at, source_channel="recorded-testnet-rest-myTrades"),
                        rest_order_update,
                        final_account):
        kwargs = (
            {"execution": observation}
            if type(observation) is TestnetExecution
            else {"order_update": observation}
            if type(observation) is TestnetOrderUpdate
            else {"account_state": observation}
        )
        receipt = runtime.admit_testnet_observation(**kwargs, admitted_at=rest_at)
        assert receipt.admitted or receipt.duplicate
        while runtime.process_next(committed_at=rest_at) is not None:
            pass
    recovery = runtime.testnet_recovery_status(at=rest_at)
    with runtime._connect() as connection:
        binding_debug = connection.execute(
            "SELECT order_status, last_exchange_update_time, reported_cumulative_base_quantity, "
            "reported_cumulative_quote_quantity, cumulative_base_quantity, cumulative_quote_quantity "
            "FROM runtime_testnet_order_bindings"
        ).fetchall()
        unresolved_debug = connection.execute(
            "SELECT reason FROM runtime_testnet_unresolved_financial_facts"
        ).fetchall()
    assert recovery.ready is True, (recovery, binding_debug, unresolved_debug)
    assert recovery.open_managed_orders == 0
    assert recovery.unresolved_command_ids == ()
    assert runtime.testnet_account_reconciliation_status(at=rest_at).ready is True
    assert runtime.dispatch_next(cancel_adapter, dispatched_at=rest_at) is None
    allocation = runtime.allocation_projection()
    expected_quote_available = Decimal("25") - fill_quote.decimal - Decimal("0.001")
    assert allocation.balance("BTC", Account.INVENTORY) == Decimal("0.01")
    assert allocation.balance("USDT", Account.AVAILABLE) == expected_quote_available
    assert allocation.fee_paid("USDT") == Decimal("0.001")
    with runtime._connect() as connection:
        reservation_row = connection.execute(
            "SELECT reservation_id FROM runtime_testnet_order_bindings WHERE client_order_id = ?",
            (client_order_id,),
        ).fetchone()
    assert reservation_row is not None
    terminal_reservation = allocation.reservation(str(reservation_row[0]))
    assert terminal_reservation.quantity == 0
    assert terminal_reservation.state is ReservationState.RECONCILED_TERMINAL

    # A diagnostic order-smoke run reopens from its persisted epoch-free seed,
    # preserves exact balances, and remains reconciled without a strategy epoch.
    restarted = SQLiteModeIsolatedRuntime.reopen_testnet(
        path,
        ingress_policy=f.ingress_policy(),
        account_marker=testnet_account_marker_from_rest_snapshot(final_account_payload, ()),
        credential=_credential(),
        observed_at=rest_at,
        authenticated_observations=(execution, rest_order_update, final_account),
        recovered_at=rest_at,
    )
    assert SQLiteModeIsolatedRuntime.load_testnet_seed_snapshot(path).seed.active_epoch is None
    assert restarted.testnet_recovery_status(at=rest_at).ready is True
    assert restarted.testnet_recovery_status(at=rest_at).open_managed_orders == 0
    assert restarted.testnet_recovery_status(at=rest_at).unresolved_command_ids == ()
    assert restarted.allocation_projection().balance("BTC", Account.INVENTORY) == Decimal("0.01")
    assert restarted.allocation_projection().balance("USDT", Account.AVAILABLE) == expected_quote_available
    assert restarted.allocation_projection().fee_paid("USDT") == Decimal("0.001")



def test_ticket164_canonical_strategy_preview_persists_exact_terms_and_reuses_digest(tmp_path) -> None:
    boundary = DomainTime(datetime(2025, 1, 2, 12, 0, 12, tzinfo=timezone.utc))
    seed = _seed(boundary, rung_count=6, maximum_quote_capital="100")
    safety_time = DomainTime(boundary.value + timedelta(milliseconds=100))
    fresh_safety = replace(
        seed.safety,
        decision_time=safety_time,
        freshness=tuple(replace(item, observed_at=safety_time) for item in seed.safety.freshness),
    )
    seed = replace(seed, safety=fresh_safety)
    marker = _origin_marker(boundary)
    account_generation = _testnet_generation(marker)
    limits = TestnetRunLimitsV1(
        schema_version="testnet-run-limits/v1",
        purpose="strategy_run",
        max_open_managed_orders=4,
        max_new_placement_intents=8,
        max_order_quote_notional=exact("25", "quote_quantity"),
        max_cumulative_quote_notional=None,
        max_managed_capital_quote_equivalent=exact("100", "quote_quantity"),
        fee_headroom_quote_equivalent=exact("5", "quote_quantity"),
        readiness_deadline_seconds=300,
        active_duration_seconds=300,
    )
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id="account-scope:ticket164-plan-preview",
        generation_id=account_generation.generation_id,
        allocation_id=content_identity("ticket164-allocation/v1", {"run_id": seed.run_id, "preview": True}),
        base_asset="BTC",
        quote_asset="USDT",
        limits=limits,
        testnet_generation=account_generation,
        origin_account_marker=marker,
    )
    path = tmp_path / "ticket164-plan-preview.db"
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=f.ingress_policy(),
        testnet_context=context,
        testnet_readiness_started_at=boundary,
    )
    market_generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint="wss://stream.testnet.binance.vision/ws",
        subscriptions=("btcusdt@bookTicker", "btcusdt@kline_1m"),
        source_identity=content_identity("ticket164-market-generation/v1", {"preview": 1}),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=boundary,
        ended_at=None,
    )
    runtime.admit_testnet_market_generation(market_generation, committed_at=boundary)
    bbo = BestBidOffer(
        schema_version="market-bbo/v1",
        source_event_key="ticket164:preview:bbo",
        source_sequence=1,
        symbol="BTCUSDT",
        event_time=boundary,
        received_time=DomainTime(boundary.value + timedelta(milliseconds=10)),
        bid_price="100",
        bid_quantity="1",
        ask_price="100.1",
        ask_quantity="1",
    )
    bbo_event = CanonicalEvent.create(
        schema=bbo.schema_version,
        source=EventSource("binance-testnet-public", "btcusdt@bookTicker"),
        source_event_key=bbo.source_event_key,
        source_sequence=bbo.source_sequence,
        event_time=bbo.event_time,
        received_time=bbo.received_time,
        correlation_id=market_generation.source_identity,
        causation_id=None,
        payload={"bid_price": bbo.bid_price, "ask_price": bbo.ask_price},
    )
    runtime.admit_testnet_market_observation(
        event=bbo_event,
        market_event=bbo,
        generation=market_generation,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=11)),
    )
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=12)))

    open_time_ms = int((boundary.value - timedelta(minutes=1)).timestamp() * 1000) // 60_000 * 60_000
    close_time_ms = open_time_ms + 59_999
    kline_event_time = DomainTime(boundary.value + timedelta(milliseconds=1))
    kline = MarketKline(
        schema_version="market-kline/v1",
        source_event_key=f"binance-spot:BTCUSDT:kline:1m:{open_time_ms}",
        source_sequence=open_time_ms,
        symbol="BTCUSDT",
        interval="1m",
        open_time_ms=open_time_ms,
        close_time_ms=close_time_ms,
        event_time=kline_event_time,
        received_time=DomainTime(boundary.value + timedelta(milliseconds=20)),
        open="100",
        high="101",
        low="99",
        close="100",
        volume="10",
    )
    source_payload = (
        '{"stream":"btcusdt@kline_1m","data":{"e":"kline","E":'
        + str(int(kline_event_time.value.timestamp() * 1000))
        + ',"s":"BTCUSDT","k":{"s":"BTCUSDT","i":"1m","t":'
        + str(open_time_ms)
        + ',"T":'
        + str(close_time_ms)
        + ',"o":"100","h":"101","l":"99","c":"100","v":"10","x":true}}}'
    )
    source_sha = hashlib.sha256(source_payload.encode("utf-8")).hexdigest()
    kline_event = CanonicalEvent.create(
        schema=kline.schema_version,
        source=EventSource("binance-testnet-public", "btcusdt@kline_1m"),
        source_event_key=kline.source_event_key,
        source_sequence=kline.source_sequence,
        event_time=kline.event_time,
        received_time=kline.received_time,
        correlation_id=market_generation.source_identity,
        causation_id=None,
        payload={
            "interval": kline.interval,
            "open_time_ms": kline.open_time_ms,
            "close_time_ms": kline.close_time_ms,
            "event_time_ms": int(kline.event_time.value.timestamp() * 1000),
            "open": kline.open,
            "high": kline.high,
            "low": kline.low,
            "close": kline.close,
            "volume": kline.volume,
            "source_payload": source_payload,
            "source_payload_sha256": source_sha,
        },
    )
    runtime.admit_testnet_market_observation(
        event=kline_event,
        market_event=kline,
        generation=market_generation,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=21)),
    )
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=22)))
    account = TestnetAccountState(
        schema_version="testnet-account-state/v1",
        environment="testnet",
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        observation_kind="account_snapshot",
        balances=(
            TestnetAssetBalance("BTC", exact("0"), exact("0")),
            TestnetAssetBalance("USDT", exact("50"), exact("0")),
            TestnetAssetBalance("BNB", exact("10"), exact("0")),
        ),
        exchange_update_time=boundary,
        received_time=DomainTime(boundary.value + timedelta(milliseconds=30)),
        source_channel="account-rest",
        source_event_identity="ticket164:preview:account",
        source_payload_sha256=digest("ticket164:preview:account"),
    )
    runtime.admit_testnet_observation(account_state=account, admitted_at=account.received_time)
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=31)))
    runtime.fund_testnet_allocation(
        assets={"USDT": exact("50")},
        inventory_assets=frozenset(),
        source_event_id="ticket164:preview:allocation",
        event_time=account.received_time,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=32)),
    )

    previewed_at = DomainTime(boundary.value + timedelta(seconds=1))
    preview = runtime.testnet_initial_plan_preview(
        previewed_at=previewed_at,
        expires_at=DomainTime(previewed_at.value + timedelta(seconds=90)),
    )
    assert preview.schema_version == "testnet-plan-preview/v2"
    assert preview.rung_count == 2
    assert {item.side for item in preview.order_intents} == {"BUY"}
    assert tuple(item.notional.decimal for item in preview.order_intents) == (
        Decimal("9.9993600"), Decimal("9.9992256")
    )
    assert preview.intent_fingerprint.startswith("sha256:")
    assert preview.risk_limits_identity == content_identity("testnet-run-limits/v1", limits)
    assert SQLiteModeIsolatedRuntime.load_testnet_plan_preview(path) == preview
    later = DomainTime(previewed_at.value + timedelta(seconds=1))
    refreshed_preview = runtime.testnet_initial_plan_preview(
        previewed_at=later,
        expires_at=DomainTime(later.value + timedelta(seconds=90)),
    )
    assert refreshed_preview.preview_digest != preview.preview_digest
    assert SQLiteModeIsolatedRuntime.load_testnet_plan_preview(path) == refreshed_preview
    preview = refreshed_preview

    start_request = OperatorCommandRequest(
        schema_version="operator-command-request/v1",
        kind=OperatorCommandKind.START,
        operator_id="ticket164-plan-operator",
        environment="testnet",
        run_id=seed.run_id,
        idempotency_key="ticket164-plan-start",
        nonce="ticket164-plan-start-nonce",
        requested_at=later,
        expires_at=DomainTime(later.value + timedelta(seconds=30)),
    )
    start = runtime.admit_operator_command(start_request, admitted_at=later)
    assert start.admitted and start.preview is not None
    assert runtime.confirm_operator_command(
        start_request.command_id,
        confirmed_at=DomainTime(later.value + timedelta(milliseconds=1)),
    ).admitted
    current_account = replace(
        account,
        exchange_update_time=DomainTime(later.value + timedelta(milliseconds=2)),
        received_time=DomainTime(later.value + timedelta(milliseconds=3)),
        source_event_identity="ticket164:preview:account-confirmation",
        source_payload_sha256=digest("ticket164:preview:account-confirmation"),
    )
    runtime.admit_testnet_observation(
        account_state=current_account,
        admitted_at=current_account.received_time,
    )
    runtime.process_next(committed_at=DomainTime(later.value + timedelta(milliseconds=4)))

    admitted_intents = runtime.admit_testnet_initial_orders(
        preview_digest=preview.preview_digest,
        operator_id="ticket164-plan-operator",
        committed_at=DomainTime(later.value + timedelta(milliseconds=5)),
    )
    assert admitted_intents == runtime.admit_testnet_initial_orders(
        preview_digest=preview.preview_digest,
        operator_id="ticket164-plan-operator",
        committed_at=DomainTime(later.value + timedelta(milliseconds=6)),
    )
    assert len(runtime.testnet_plan_authorization.allowed_intent_fingerprints) == 2
    runtime.process_next(committed_at=DomainTime(later.value + timedelta(milliseconds=7)))
    assert tuple(state.intent for state in runtime.command_states()) == admitted_intents
    adapter = _RecordedTestnetAdapter()
    placement_ack = runtime.dispatch_next(
        adapter,
        dispatched_at=DomainTime(later.value + timedelta(milliseconds=8)),
    )
    assert placement_ack is not None
    assert adapter.calls == 1
    assert runtime.testnet_budget_snapshot().placement_intents == len(admitted_intents)
    runtime.admit_transport_observation(
        placement_ack,
        committed_at=DomainTime(later.value + timedelta(milliseconds=9)),
    )
    runtime.process_next(committed_at=DomainTime(later.value + timedelta(milliseconds=10)))
    assert placement_ack.command_observation is not None
    placed = next(
        intent
        for intent in admitted_intents
        if intent.command_id == placement_ack.command_observation.command_id
    )
    acknowledged_binding = runtime.testnet_order_binding(managed_client_order_id(placed))
    assert acknowledged_binding.venue_order_id == "101"
    runtime.mark_testnet_private_stream_gap(
        reason="cancel-after-expired-placement-authorization",
        observed_at=DomainTime(later.value + timedelta(seconds=301)),
    )
    assert runtime.testnet_order_binding(managed_client_order_id(placed)).venue_order_id == "101"
    cancel_intent = runtime.queue_testnet_cancel_for_managed_order(
        managed_order_id=placed.managed_order_id,
        requested_at=DomainTime(later.value + timedelta(seconds=301, milliseconds=1)),
    )
    assert cancel_intent.command_kind.value == "CANCEL_MANAGED_ORDER"
    runtime.process_next(committed_at=DomainTime(later.value + timedelta(seconds=301, milliseconds=2)))
    assert runtime.testnet_plan_authorization.expires_at.value < (
        later.value + timedelta(seconds=301)
    )
    cancel_acknowledgement = runtime.dispatch_next(
        adapter,
        dispatched_at=DomainTime(later.value + timedelta(seconds=301, milliseconds=3)),
    )
    assert cancel_acknowledgement is not None
    assert adapter.calls == 2
    assert runtime.testnet_budget_snapshot().placement_intents == len(admitted_intents)
    assert runtime.dispatch_next(
        adapter,
        dispatched_at=DomainTime(later.value + timedelta(seconds=301, milliseconds=4)),
    ) is None
    assert adapter.calls == 2


def test_ticket164_no_fill_high_water_mark_tracks_rising_then_falling_active_bbo(tmp_path) -> None:
    boundary = DomainTime(datetime.now(timezone.utc) - timedelta(seconds=1))
    seed = _seed(boundary)
    marker = _origin_marker(boundary)
    account_generation = _testnet_generation(marker)
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id="account-scope:ticket164-hwm",
        generation_id=account_generation.generation_id,
        allocation_id=content_identity("ticket164-allocation/v1", {"hwm": True}),
        base_asset="BTC",
        quote_asset="USDT",
        limits=_limits(),
        testnet_generation=account_generation,
        origin_account_marker=marker,
    )
    runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "ticket164-hwm.db",
        seed=seed,
        ingress_policy=f.ingress_policy(),
        testnet_context=context,
        testnet_readiness_started_at=boundary,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint="wss://stream.testnet.binance.vision/ws",
        subscriptions=("btcusdt@bookTicker", "btcusdt@kline_1m"),
        source_identity=content_identity("ticket164-market-generation/v1", {"hwm": True}),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=boundary,
        ended_at=None,
    )
    runtime.admit_testnet_market_generation(generation, committed_at=boundary)
    _admit_testnet_bbo(runtime, generation, price="100", sequence=1, at=boundary)
    account = TestnetAccountState(
        schema_version="testnet-account-state/v1",
        environment="testnet",
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        observation_kind="account_snapshot",
        balances=(
            TestnetAssetBalance("BTC", exact("0.1"), exact("0")),
            TestnetAssetBalance("USDT", exact("30"), exact("0")),
        ),
        exchange_update_time=DomainTime(boundary.value + timedelta(milliseconds=3)),
        received_time=DomainTime(boundary.value + timedelta(milliseconds=4)),
        source_channel="account-rest",
        source_event_identity="ticket164:hwm:account",
        source_payload_sha256=digest("ticket164:hwm:account"),
    )
    runtime.admit_testnet_observation(account_state=account, admitted_at=account.received_time)
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=5)))
    runtime.fund_testnet_allocation(
        assets={"USDT": exact("30"), "BTC": exact("0.1")},
        inventory_assets=frozenset({"BTC"}),
        source_event_id="ticket164:hwm:allocation",
        event_time=account.received_time,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=6)),
    )

    initial = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(boundary.value + timedelta(milliseconds=7))
    )
    assert initial.safety_inputs_ready
    assert initial.loss_facts is not None
    assert initial.loss_facts.initial_equity.decimal == Decimal("40")
    assert initial.loss_facts.run_high_water_mark.decimal == Decimal("40")
    assert initial.high_water_mark_evidence_complete
    assert initial.high_water_mark_evidence_identity is not None

    rising_at = DomainTime(boundary.value + timedelta(seconds=1))
    _admit_testnet_bbo(runtime, generation, price="120", sequence=2, at=rising_at)
    rising = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(rising_at.value + timedelta(milliseconds=3))
    )
    assert rising.safety_inputs_ready
    assert rising.loss_facts is not None
    assert rising.loss_facts.run_high_water_mark.decimal > Decimal("40")

    falling_at = DomainTime(boundary.value + timedelta(seconds=2))
    _admit_testnet_bbo(runtime, generation, price="80", sequence=3, at=falling_at)
    falling = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(falling_at.value + timedelta(milliseconds=3))
    )
    assert falling.safety_inputs_ready
    assert falling.loss_facts is not None
    assert falling.loss_facts.conservative_liquidation_equity.decimal < (
        falling.loss_facts.run_high_water_mark.decimal
    )
    assert falling.loss_facts.run_high_water_mark == rising.loss_facts.run_high_water_mark
    history = runtime.testnet_loss_valuation_history(limit=10)
    assert all(type(item) is TestnetLossValuationV1 for item in history)
    assert tuple(item.valuation_sequence for item in history) == (1, 2, 3)
    assert tuple(item.bid_price.decimal for item in history) == (
        Decimal("100"), Decimal("120"), Decimal("80")
    )
    assert tuple(item.generation_id for item in history) == (generation.source_identity,) * 3
    assert history[1].high_water_mark.decimal > history[0].high_water_mark.decimal
    assert history[2].high_water_mark.decimal == history[1].high_water_mark.decimal
    assert falling.high_water_mark_evidence_complete


def test_ticket164_high_water_evidence_accepts_only_reconciled_generation_overlaps(
    tmp_path,
) -> None:
    boundary = DomainTime(datetime.now(timezone.utc) - timedelta(seconds=5))
    seed = _seed(boundary)
    marker = _origin_marker(boundary)
    account_generation = _testnet_generation(marker)
    context = TestnetRuntimeContextV1(
        schema_version="testnet-runtime-context/v1",
        account_scope_id="account-scope:ticket164-hwm-overlap",
        generation_id=account_generation.generation_id,
        allocation_id=content_identity("ticket164-allocation/v1", {"hwm-overlap": True}),
        base_asset="BTC",
        quote_asset="USDT",
        limits=_limits(),
        testnet_generation=account_generation,
        origin_account_marker=marker,
    )
    runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "ticket164-hwm-overlap.db",
        seed=seed,
        ingress_policy=f.ingress_policy(),
        testnet_context=context,
        testnet_readiness_started_at=boundary,
    )
    initial_generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint="wss://stream.testnet.binance.vision/ws",
        subscriptions=("btcusdt@bookTicker", "btcusdt@kline_1m"),
        source_identity=content_identity("ticket164-market-generation/v1", {"hwm-overlap": 1}),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=boundary,
        ended_at=None,
    )
    runtime.admit_testnet_market_generation(initial_generation, committed_at=boundary)
    _admit_testnet_bbo(runtime, initial_generation, price="100", sequence=1, at=boundary)
    account = TestnetAccountState(
        schema_version="testnet-account-state/v1",
        environment="testnet",
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        observation_kind="account_snapshot",
        balances=(
            TestnetAssetBalance("BTC", exact("0.1"), exact("0")),
            TestnetAssetBalance("USDT", exact("30"), exact("0")),
        ),
        exchange_update_time=DomainTime(boundary.value + timedelta(milliseconds=3)),
        received_time=DomainTime(boundary.value + timedelta(milliseconds=4)),
        source_channel="account-rest",
        source_event_identity="ticket164:hwm-overlap:account",
        source_payload_sha256=digest("ticket164:hwm-overlap:account"),
    )
    runtime.admit_testnet_observation(account_state=account, admitted_at=account.received_time)
    runtime.process_next(committed_at=DomainTime(boundary.value + timedelta(milliseconds=5)))
    runtime.fund_testnet_allocation(
        assets={"USDT": exact("30"), "BTC": exact("0.1")},
        inventory_assets=frozenset({"BTC"}),
        source_event_id="ticket164:hwm-overlap:allocation",
        event_time=account.received_time,
        committed_at=DomainTime(boundary.value + timedelta(milliseconds=6)),
    )
    first_snapshot = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(boundary.value + timedelta(milliseconds=7))
    )
    assert first_snapshot.safety_inputs_ready
    assert first_snapshot.high_water_mark_evidence_complete

    replacement_started_at = DomainTime(boundary.value + timedelta(seconds=1))
    previous_ended_at = DomainTime(boundary.value + timedelta(seconds=2))
    runtime.close_testnet_market_generation(
        initial_generation.source_identity,
        closed_at=previous_ended_at,
        reason="ticket164_reconciled_reconnect",
    )
    replacement = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint="wss://stream.testnet.binance.vision/ws",
        subscriptions=("btcusdt@bookTicker", "btcusdt@kline_1m"),
        source_identity=content_identity("ticket164-market-generation/v1", {"hwm-overlap": 2}),
        predecessor_identity=initial_generation.source_identity,
        continuity="reconciled",
        closure_reason=None,
        started_at=replacement_started_at,
        ended_at=None,
    )
    with pytest.raises(ValueError, match="durable REST-overlap reconciliation identity"):
        runtime.admit_testnet_market_generation(
            replacement,
            committed_at=previous_ended_at,
        )
    assert runtime.admit_testnet_market_generation(
        replacement,
        committed_at=previous_ended_at,
        gap_reconciliation_identity=digest("ticket164:hwm-overlap:reconciled-bridge"),
    )
    _admit_testnet_bbo(
        runtime,
        replacement,
        price="101",
        sequence=2,
        at=DomainTime(boundary.value + timedelta(seconds=3)),
    )

    refreshed = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(boundary.value + timedelta(seconds=3, milliseconds=3))
    )
    assert refreshed.safety_inputs_ready, refreshed.reason
    assert refreshed.reason is None
    assert refreshed.high_water_mark_evidence_complete

    third_started_at = DomainTime(boundary.value + timedelta(seconds=3, milliseconds=500))
    second_ended_at = DomainTime(boundary.value + timedelta(seconds=4))
    runtime.close_testnet_market_generation(
        replacement.source_identity,
        closed_at=second_ended_at,
        reason="ticket164_reconciled_reconnect_again",
    )
    third_generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint="wss://stream.testnet.binance.vision/ws",
        subscriptions=("btcusdt@bookTicker", "btcusdt@kline_1m"),
        source_identity=content_identity("ticket164-market-generation/v1", {"hwm-overlap": 3}),
        predecessor_identity=replacement.source_identity,
        continuity="reconciled",
        closure_reason=None,
        started_at=third_started_at,
        ended_at=None,
    )
    assert runtime.admit_testnet_market_generation(
        third_generation,
        committed_at=second_ended_at,
        gap_reconciliation_identity=digest("ticket164:hwm-overlap:second-bridge"),
    )
    _admit_testnet_bbo(
        runtime,
        third_generation,
        price="102",
        sequence=3,
        at=DomainTime(boundary.value + timedelta(seconds=4, milliseconds=500)),
    )
    chained = runtime.testnet_safety_accounting_snapshot(
        at=DomainTime(boundary.value + timedelta(seconds=4, milliseconds=503))
    )
    assert chained.safety_inputs_ready, chained.reason
    assert chained.high_water_mark_evidence_complete


@pytest.mark.parametrize("active_seconds", [300, 3600])
def test_ticket164_strategy_restart_continues_with_reconciled_open_order(
    tmp_path, monkeypatch, active_seconds,
) -> None:
    from gridlab.runtime import isolated
    from gridlab.runtime.testnet import (
        decode_testnet_account_state,
        testnet_account_marker_from_rest_snapshot,
    )
    from gridlab.runtime.testnet_application import (
        TestnetApplicationConfig,
        TestnetApplicationControl,
    )

    runtime, seed, context, _generation, seed_safety, placed, adapter, _previewed_at = (
        _started_testnet_strategy_runtime(
            tmp_path, case="restart-open-order", active_duration_seconds=active_seconds,
        )
    )
    assert runtime.testnet_budget_snapshot().open_managed_orders == 1
    binding = runtime.testnet_order_binding(managed_client_order_id(placed))
    assert binding.venue_order_id is not None
    preview = runtime.testnet_plan_preview
    budget_before = runtime.testnet_budget_snapshot()
    command_ids_before = tuple(state.intent.command_id for state in runtime.command_states())

    rest_at = DomainTime(
        datetime.now(timezone.utc) + (
            timedelta(minutes=10) if active_seconds == 3600 else timedelta(milliseconds=10)
        )
    )
    if active_seconds == 3600:
        _admit_testnet_bbo(
            runtime,
            _generation,
            price="100",
            sequence=2,
            at=DomainTime(rest_at.value - timedelta(milliseconds=1)),
        )
    open_update = _new_update(
        seed=seed,
        generation_id=context.generation_id,
        account_scope_id=context.account_scope_id,
        client_order_id=managed_client_order_id(placed),
        venue_order_id=binding.venue_order_id,
        original=ExactDecimal.parse(
            format(placed.quantity.decimal, "f"), kind="native_asset_quantity"
        ),
        status="NEW",
        cumulative_base=exact("0"),
        cumulative_quote=exact("0"),
        event_time=DomainTime(rest_at.value - timedelta(milliseconds=10)),
        source_key="ticket164:restart-open-order:rest-order",
    )
    open_update = replace(
        open_update,
        source_channel="open-orders-rest",
        source_event_identity="openOrders:101:restart-open-order",
        source_payload_sha256=digest("openOrders:101:restart-open-order"),
    )
    allocation = runtime.allocation_projection()
    quote_free = sum(
        balance.quantity
        for balance in allocation.balances
        if balance.native_asset == context.quote_asset
        and balance.account in {Account.AVAILABLE, Account.INVENTORY, Account.RETAINED}
    )
    quote_locked = sum(
        balance.quantity
        for balance in allocation.balances
        if balance.native_asset == context.quote_asset and balance.account is Account.RESERVED
    )
    base_free = sum(
        balance.quantity
        for balance in allocation.balances
        if balance.native_asset == context.base_asset
        and balance.account in {Account.AVAILABLE, Account.INVENTORY, Account.RETAINED}
    )
    account_payload = {
        "accountType": "SPOT",
        "updateTime": int(rest_at.value.timestamp() * 1000),
        "balances": [
            {"asset": context.base_asset, "free": format(base_free, "f"), "locked": "0"},
            {
                "asset": context.quote_asset,
                "free": format(quote_free, "f"),
                "locked": format(quote_locked, "f"),
            },
            {"asset": "BNB", "free": "10", "locked": "0"},
        ],
    }
    account_raw = json.dumps(account_payload, separators=(",", ":"))
    account_state = decode_testnet_account_state(
        account_payload,
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        received_at=rest_at,
        source_channel="account-rest",
        source_payload=account_raw,
    )
    account_marker = testnet_account_marker_from_rest_snapshot(
        account_payload,
        (open_update,),
    )
    restart_database = tmp_path / "ticket164-restart-open-order.db"
    with sqlite3.connect(runtime._path) as source_connection:
        with sqlite3.connect(restart_database) as restart_connection:
            source_connection.backup(restart_connection)
    restarted = SQLiteModeIsolatedRuntime.reopen_testnet(
        restart_database,
        ingress_policy=f.ingress_policy(max_freshness=timedelta(minutes=5)),
        account_marker=account_marker,
        credential=_credential(),
        observed_at=rest_at,
        authenticated_observations=(open_update, account_state),
        recovered_at=rest_at,
    )
    recovered_budget = restarted.testnet_stop_budget_snapshot()
    assert recovered_budget.active_since == budget_before.active_since
    assert recovered_budget.placement_intents == budget_before.placement_intents
    assert recovered_budget.open_managed_orders == 1
    assert tuple(state.intent.command_id for state in restarted.command_states()) == command_ids_before

    continued_at = DomainTime(rest_at.value + timedelta(milliseconds=5))

    class ContinuationClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return continued_at.value.astimezone(tz)

    monkeypatch.setattr(isolated, "datetime", ContinuationClock)
    report = TestnetApplicationControl(
        config=TestnetApplicationConfig(
            database_path=restart_database, active_duration_seconds=active_seconds,
        ),
        clock=lambda: continued_at,
    ).invoke(
        restarted,
        action="restart",
        operator_id="ticket164-restart-open-order",
        confirmed=True,
        confirmed_plan_digest=preview.preview_digest,
        safety_evaluation_factory=lambda at: _fresh_safety(
            seed_safety,
            at,
            venue_evidence_id=seed.venue_rules.evidence_id,
        ),
    )
    assert report["restart_recovered"] is True
    continued_budget = restarted.testnet_stop_budget_snapshot()
    assert continued_budget.active_since == budget_before.active_since
    assert continued_budget.placement_intents == budget_before.placement_intents
    assert continued_budget.effective_limits == budget_before.effective_limits
    assert continued_budget.open_managed_orders == 1
    assert tuple(state.intent.command_id for state in restarted.command_states()) == command_ids_before
    assert adapter.calls == 1


def _use_fixture_valuation_time(monkeypatch, preview):
    """Keep the valuation clock on the recorded timeline even under coverage instrumentation."""
    from gridlab.runtime import isolated

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (preview.value + timedelta(seconds=1)).astimezone(tz)

    monkeypatch.setattr(isolated, "datetime", FixtureClock)


def test_ticket164_restart_rebinds_pending_consequence_with_reconciled_open_order(
    tmp_path,
    monkeypatch,
) -> None:
    from gridlab.runtime.testnet import (
        decode_testnet_account_state,
        testnet_account_marker_from_rest_snapshot,
    )
    from gridlab.runtime.testnet_application import (
        TestnetApplicationConfig,
        TestnetApplicationControl,
    )

    runtime, seed, context, generation, seed_safety, source_order, adapter, _previewed_at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="restart-pending-consequence",
            rung_count=6,
            maximum_quote_capital="100",
        )
    )
    initial_intents = tuple(state.intent for state in runtime.command_states())
    assert len(initial_intents) >= 2
    assert source_order.side == "BUY"
    initial_rung_ids = {
        intent.exact_order_intent.rung_id
        for intent in initial_intents
        if intent.exact_order_intent is not None
    }
    assert all(
        intent.exact_order_intent is not None
        and intent.exact_order_intent.paired_rung_id not in initial_rung_ids
        for intent in initial_intents
    )

    def account_payload(at: DomainTime) -> dict[str, object]:
        projection = runtime.allocation_projection()

        def amounts(asset: str) -> tuple[Decimal, Decimal]:
            free = sum(
                balance.quantity
                for balance in projection.balances
                if balance.native_asset == asset
                and balance.account in {Account.AVAILABLE, Account.INVENTORY, Account.RETAINED}
            )
            locked = sum(
                balance.quantity
                for balance in projection.balances
                if balance.native_asset == asset and balance.account is Account.RESERVED
            )
            return free, locked

        base_free, base_locked = amounts(context.base_asset)
        quote_free, quote_locked = amounts(context.quote_asset)
        return {
            "accountType": "SPOT",
            "updateTime": int(at.value.timestamp() * 1000),
            "balances": [
                {
                    "asset": context.base_asset,
                    "free": format(base_free, "f"),
                    "locked": format(base_locked, "f"),
                },
                {
                    "asset": context.quote_asset,
                    "free": format(quote_free, "f"),
                    "locked": format(quote_locked, "f"),
                },
                {"asset": "BNB", "free": "10", "locked": "0"},
            ],
        }

    _use_fixture_valuation_time(monkeypatch, _previewed_at)
    refreshed_account_at = DomainTime(_previewed_at.value + timedelta(milliseconds=110))
    refreshed_account_payload = account_payload(refreshed_account_at)
    refreshed_account = decode_testnet_account_state(
        refreshed_account_payload,
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        received_at=refreshed_account_at,
        source_channel="account-rest",
        source_payload=json.dumps(refreshed_account_payload, separators=(",", ":")),
    )
    runtime.admit_testnet_observation(
        account_state=refreshed_account,
        admitted_at=refreshed_account_at,
    )
    runtime.process_next(
        committed_at=DomainTime(refreshed_account_at.value + timedelta(milliseconds=1))
    )
    assert runtime.testnet_budget_snapshot().stop_reason is None

    # Persist a venue binding for every initially authorized strategy order so
    # continuation can retain one unrelated reconciled/open strategy order.
    dispatch_at = DomainTime(_previewed_at.value + timedelta(milliseconds=120))
    initial_command_ids = {intent.command_id for intent in initial_intents}
    while True:
        acknowledgement = runtime.dispatch_next(adapter, dispatched_at=dispatch_at)
        if acknowledgement is None:
            break
        assert acknowledgement.command_observation is not None
        assert acknowledgement.command_observation.command_id in initial_command_ids
        runtime.admit_transport_observation(
            acknowledgement,
            committed_at=DomainTime(dispatch_at.value + timedelta(milliseconds=1)),
        )
        runtime.process_next(
            committed_at=DomainTime(dispatch_at.value + timedelta(milliseconds=2))
        )
        dispatch_at = DomainTime(dispatch_at.value + timedelta(milliseconds=3))
    assert runtime.testnet_budget_snapshot().open_managed_orders == len(initial_intents)

    source_binding = runtime.testnet_order_binding(managed_client_order_id(source_order))
    assert source_binding.venue_order_id is not None
    original = source_order.quantity
    price = source_order.price
    assert original is not None and price is not None
    original_native = ExactDecimal.parse(
        format(original.decimal, "f"), kind="native_asset_quantity"
    )
    quote_quantity = ExactDecimal.parse(
        format(original.decimal * price.decimal, "f"), kind="native_asset_quantity"
    )
    fill_at = DomainTime(dispatch_at.value + timedelta(milliseconds=5))
    source_update = _new_update(
        seed=seed,
        generation_id=context.generation_id,
        account_scope_id=context.account_scope_id,
        client_order_id=managed_client_order_id(source_order),
        venue_order_id=source_binding.venue_order_id,
        original=original_native,
        status="FILLED",
        cumulative_base=original_native,
        cumulative_quote=quote_quantity,
        event_time=fill_at,
        source_key="ticket164:restart-pending-consequence:source-filled",
    )
    source_execution = _new_execution(
        seed=seed,
        generation_id=context.generation_id,
        account_scope_id=context.account_scope_id,
        trade_id=2601,
        client_order_id=managed_client_order_id(source_order),
        venue_order_id=source_binding.venue_order_id,
        base_quantity=original_native,
        quote_quantity=quote_quantity,
        price=price,
        commission_quantity=exact("0"),
        commission_asset=None,
        event_time=fill_at,
        channel="user-data-stream",
    )
    source_receipt = runtime.admit_testnet_observation(
        order_update=source_update,
        execution=source_execution,
        admitted_at=source_execution.received_time,
    )
    assert source_receipt.admitted, source_receipt.backpressure
    runtime.process_next(
        committed_at=DomainTime(source_execution.received_time.value + timedelta(milliseconds=1))
    )
    pending_commit_at = DomainTime(source_execution.received_time.value + timedelta(milliseconds=2))
    while runtime.pending_ingress():
        runtime.process_next(committed_at=pending_commit_at)
        pending_commit_at = DomainTime(pending_commit_at.value + timedelta(milliseconds=1))
    source_allocation_order = next(
        order
        for order in runtime.allocation_projection().managed_orders
        if order.order_id == source_order.managed_order_id
    )
    source_fills = tuple(
        fill
        for fill in runtime.allocation_projection().fills
        if fill.order_id == source_order.managed_order_id
    )
    with runtime._connect() as connection:
        source_order_state = connection.execute(
            "SELECT order_status, reconciliation_required "
            "FROM runtime_testnet_order_bindings WHERE managed_order_id = ?",
            (source_order.managed_order_id,),
        ).fetchone()
        prior_resolution = connection.execute(
            "SELECT disposition FROM runtime_testnet_fill_consequences "
            "WHERE managed_order_id = ?",
            (source_order.managed_order_id,),
        ).fetchone()
    assert source_allocation_order.state.value == "FILLED", (
        source_receipt,
        source_order_state,
        source_allocation_order,
        source_fills,
        runtime.pending_ingress(),
    )
    assert source_fills
    assert source_order_state == ("FILLED", 0)
    assert prior_resolution is None or prior_resolution[0] == "DEFERRED"
    assert any(
        item.managed_order_id == source_order.managed_order_id
        for item in runtime.testnet_fill_consequence_candidates()
    ), (
        source_allocation_order,
        source_order_state,
        source_fills,
        prior_resolution,
        runtime.pending_ingress(),
    )
    _admit_testnet_bbo(
        runtime,
        generation,
        price="100",
        sequence=2,
        at=DomainTime(pending_commit_at.value + timedelta(milliseconds=2)),
    )

    account_at = DomainTime(pending_commit_at.value + timedelta(milliseconds=10))
    first_account_payload = account_payload(account_at)
    first_account_raw = json.dumps(first_account_payload, separators=(",", ":"))
    first_account = decode_testnet_account_state(
        first_account_payload,
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        received_at=account_at,
        source_channel="account-rest",
        source_payload=first_account_raw,
    )
    runtime.admit_testnet_observation(account_state=first_account, admitted_at=account_at)
    runtime.process_next(committed_at=DomainTime(account_at.value + timedelta(milliseconds=1)))
    safety_at = DomainTime(account_at.value + timedelta(milliseconds=2))
    safety_snapshot = runtime.testnet_safety_accounting_snapshot(at=safety_at)
    assert safety_snapshot.safety_inputs_ready, safety_snapshot.reason
    safety = _fresh_safety(
        seed_safety,
        safety_at,
        venue_evidence_id=seed.venue_rules.evidence_id,
    )
    resolution = runtime.resolve_testnet_fill_consequence(
        managed_order_id=source_order.managed_order_id,
        safety_evaluation=safety,
        committed_at=safety_at,
    )
    assert resolution.disposition.value == "ADMITTED"
    assert resolution.intent is not None
    consequence = resolution.intent
    runtime.process_next(committed_at=DomainTime(safety_at.value + timedelta(milliseconds=1)))
    with runtime._connect() as connection:
        pending = connection.execute(
            "SELECT o.lifecycle, a.authorization_id FROM runtime_outbox AS o "
            "JOIN runtime_testnet_consequence_authorizations AS a USING (command_id) "
            "WHERE o.command_id = ?",
            (consequence.command_id,),
        ).fetchone()
        assert pending is not None and pending[0] == "DISPATCH_READY"
        assert connection.execute(
            "SELECT 1 FROM runtime_testnet_order_bindings WHERE managed_order_id = ?",
            (consequence.managed_order_id,),
        ).fetchone() is None
    preview = runtime.testnet_plan_preview
    budget_before_restart = runtime.testnet_budget_snapshot()

    rest_at = DomainTime(safety_at.value + timedelta(seconds=1))
    open_orders = tuple(
        intent for intent in initial_intents if intent.managed_order_id != source_order.managed_order_id
    )
    assert open_orders
    open_updates = []
    for index, intent in enumerate(open_orders, start=1):
        binding = runtime.testnet_order_binding(managed_client_order_id(intent))
        assert binding.venue_order_id is not None
        update = _new_update(
            seed=seed,
            generation_id=context.generation_id,
            account_scope_id=context.account_scope_id,
            client_order_id=managed_client_order_id(intent),
            venue_order_id=binding.venue_order_id,
            original=ExactDecimal.parse(
                format(intent.quantity.decimal, "f"), kind="native_asset_quantity"
            ),
            status="NEW",
            cumulative_base=exact("0"),
            cumulative_quote=exact("0"),
            event_time=DomainTime(rest_at.value - timedelta(milliseconds=50 + index)),
            source_key=f"ticket164:restart-pending-consequence:open-order:{index}",
        )
        open_updates.append(
            replace(
                update,
                source_channel="open-orders-rest",
                source_event_identity=f"openOrders:{binding.venue_order_id}:restart-pending-consequence",
                source_payload_sha256=digest(
                    f"openOrders:{binding.venue_order_id}:restart-pending-consequence"
                ),
            )
        )
    rest_account_payload = account_payload(rest_at)
    rest_account_raw = json.dumps(rest_account_payload, separators=(",", ":"))
    rest_account = decode_testnet_account_state(
        rest_account_payload,
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        received_at=rest_at,
        source_channel="account-rest",
        source_payload=rest_account_raw,
    )
    account_marker = testnet_account_marker_from_rest_snapshot(rest_account_payload, open_updates)
    overlap = replace(
        source_execution,
        client_order_id=None,
        received_time=DomainTime(rest_at.value - timedelta(milliseconds=1)),
        source_channel="myTrades-rest",
        source_event_identity="myTrades:2601:restart-pending-consequence",
        source_payload_sha256=digest("myTrades:2601:restart-pending-consequence"),
    )
    restart_database = tmp_path / "ticket164-restart-pending-consequence.db"
    with sqlite3.connect(runtime._path) as source_connection:
        with sqlite3.connect(restart_database) as restart_connection:
            source_connection.backup(restart_connection)
    restarted = SQLiteModeIsolatedRuntime.reopen_testnet(
        restart_database,
        ingress_policy=f.ingress_policy(max_freshness=timedelta(minutes=5)),
        account_marker=account_marker,
        credential=_credential(),
        observed_at=rest_at,
        authenticated_observations=(overlap, *open_updates, rest_account),
        recovered_at=rest_at,
    )
    assert restarted.testnet_budget_snapshot().placement_intents == budget_before_restart.placement_intents
    assert restarted.testnet_budget_snapshot().open_managed_orders == len(open_orders)

    continued_at = DomainTime(rest_at.value + timedelta(milliseconds=5))
    report = TestnetApplicationControl(
        config=TestnetApplicationConfig(database_path=restart_database),
        clock=lambda: continued_at,
    ).invoke(
        restarted,
        action="restart",
        operator_id="ticket164-restart-pending-consequence",
        confirmed=True,
        confirmed_plan_digest=preview.preview_digest,
        safety_evaluation_factory=lambda at: _fresh_safety(
            seed_safety,
            at,
            venue_evidence_id=seed.venue_rules.evidence_id,
        ),
    )
    assert report["restart_recovered"] is True
    assert restarted.testnet_budget_snapshot().placement_intents == budget_before_restart.placement_intents

    calls_before_dispatch = adapter.calls
    acknowledgement = restarted.dispatch_next(
        adapter,
        dispatched_at=DomainTime(continued_at.value + timedelta(milliseconds=1)),
    )
    assert acknowledgement is not None, restarted.testnet_budget_snapshot().stop_reason
    assert acknowledgement.command_observation is not None
    assert acknowledgement.command_observation.command_id == consequence.command_id
    assert adapter.calls == calls_before_dispatch + 1
    assert adapter.follow_on_authorizations[-1] is not None
    assert (
        adapter.follow_on_authorizations[-1].original_authorization_id
        == restarted.testnet_plan_authorization.authorization_id
    )
    restarted.admit_transport_observation(
        acknowledgement,
        committed_at=DomainTime(acknowledgement.event.received_time.value + timedelta(milliseconds=1)),
    )
    restarted.process_next(
        committed_at=DomainTime(acknowledgement.event.received_time.value + timedelta(milliseconds=2))
    )
    assert restarted.dispatch_next(
        adapter,
        dispatched_at=DomainTime(acknowledgement.event.received_time.value + timedelta(milliseconds=3)),
    ) is None
    assert adapter.calls == calls_before_dispatch + 1


def test_ticket164_strategy_stop_cancel_race_reconciles_late_paired_sell_fill(
    tmp_path,
    monkeypatch,
) -> None:
    import gridlab.runtime.isolated as isolated_runtime
    from gridlab.runtime.testnet_application import (
        TestnetApplicationConfig,
        TestnetApplicationControl,
        TestnetMode,
    )
    import gridlab.runtime.testnet_application as testnet_application

    (
        runtime,
        seed,
        context,
        _generation,
        seed_safety,
        source_buy,
        adapter,
        previewed_at,
    ) = _started_testnet_strategy_runtime(
        tmp_path,
        case="strategy-stop-cancel-fill-race",
        rung_count=6,
        maximum_quote_capital="100",
    )
    cursor = [previewed_at.value + timedelta(milliseconds=20)]
    runtime_wall_clock = [cursor[0]]

    class _ControlledRuntimeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = runtime_wall_clock[0]
            return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)

    monkeypatch.setattr(isolated_runtime, "datetime", _ControlledRuntimeDateTime)
    initial_buys = tuple(
        state.intent
        for state in runtime.command_states()
        if state.intent.command_kind
        in {CommandIntentKind.BOOTSTRAP_BUY, CommandIntentKind.PLACE_RUNG_ORDER}
    )
    assert len(initial_buys) >= 2
    assert source_buy in initial_buys
    assert all(intent.side == "BUY" for intent in initial_buys)
    initial_rung_ids = {
        intent.exact_order_intent.rung_id
        for intent in initial_buys
        if intent.exact_order_intent is not None
    }
    initial_paired_rung_ids = {
        intent.exact_order_intent.paired_rung_id
        for intent in initial_buys
        if intent.exact_order_intent is not None
    }
    assert all(
        intent.exact_order_intent is not None
        and intent.exact_order_intent.paired_rung_id not in initial_rung_ids
        for intent in initial_buys
    )
    assert len(initial_paired_rung_ids) == len(initial_buys)

    def tick() -> DomainTime:
        cursor[0] += timedelta(milliseconds=5)
        runtime_wall_clock[0] = cursor[0]
        return DomainTime(cursor[0])

    def process_until_idle(at: DomainTime) -> None:
        cursor[0] = max(cursor[0], at.value)
        committed_at = DomainTime(cursor[0] + timedelta(milliseconds=1))
        runtime_wall_clock[0] = committed_at.value
        while runtime.process_next(committed_at=committed_at) is not None:
            pass
        cursor[0] = max(cursor[0], committed_at.value)

    def reconcile_account_snapshot(source_key: str) -> TestnetAccountState:
        at = tick()
        projection = runtime.allocation_projection()

        def amounts(asset: str) -> tuple[Decimal, Decimal]:
            free = sum(
                balance.quantity
                for balance in projection.balances
                if balance.native_asset == asset
                and balance.account in {Account.AVAILABLE, Account.INVENTORY, Account.RETAINED}
            )
            locked = sum(
                balance.quantity
                for balance in projection.balances
                if balance.native_asset == asset and balance.account is Account.RESERVED
            )
            return free, locked

        base_free, base_locked = amounts(context.base_asset)
        quote_free, quote_locked = amounts(context.quote_asset)
        snapshot = TestnetAccountState(
            schema_version="testnet-account-state/v1",
            environment="testnet",
            account_scope_id=context.account_scope_id,
            generation_id=context.generation_id,
            observation_kind="account_snapshot",
            balances=(
                TestnetAssetBalance(
                    context.base_asset,
                    exact(format(base_free, "f")),
                    exact(format(base_locked, "f")),
                ),
                TestnetAssetBalance(
                    context.quote_asset,
                    exact(format(quote_free, "f")),
                    exact(format(quote_locked, "f")),
                ),
                TestnetAssetBalance("BNB", exact("10"), exact("0")),
            ),
            exchange_update_time=DomainTime(at.value - timedelta(milliseconds=1)),
            received_time=at,
            source_channel="account-rest",
            source_event_identity=source_key,
            source_payload_sha256=digest(source_key),
        )
        receipt = runtime.admit_testnet_observation(
            account_state=snapshot,
            admitted_at=at,
        )
        assert receipt.admitted or receipt.duplicate
        process_until_idle(at)
        return snapshot

    def admit_acknowledgement(item) -> None:
        committed_at = DomainTime(
            max(cursor[0], item.event.received_time.value) + timedelta(milliseconds=1)
        )
        receipt = runtime.admit_transport_observation(
            item,
            committed_at=committed_at,
        )
        assert receipt.admitted or receipt.duplicate
        process_until_idle(committed_at)

    # Reconcile the accepted first BUY, then dispatch the remaining initial
    # BUY orders against fresh account state so they remain registry-bound.
    reconcile_account_snapshot("ticket164:strategy-stop:account-first-buy")
    for index, intent in enumerate(
        (item for item in initial_buys if item.managed_order_id != source_buy.managed_order_id),
        start=1,
    ):
        acknowledgement = runtime.dispatch_next(adapter, dispatched_at=tick())
        assert acknowledgement is not None
        assert acknowledgement.command_observation is not None
        assert acknowledgement.command_observation.command_id == intent.command_id
        admit_acknowledgement(acknowledgement)
        binding = runtime.testnet_order_binding(managed_client_order_id(intent))
        assert binding.venue_order_id is not None
        reconcile_account_snapshot(f"ticket164:strategy-stop:account-initial-buy-{index}")

    source_binding = runtime.testnet_order_binding(managed_client_order_id(source_buy))
    assert source_binding.venue_order_id is not None
    source_quantity = source_buy.quantity
    source_price = source_buy.price
    assert source_quantity is not None and source_price is not None
    source_base = ExactDecimal.parse(
        format(source_quantity.decimal, "f"), kind="native_asset_quantity"
    )
    source_quote = ExactDecimal.parse(
        format(source_quantity.decimal * source_price.decimal, "f"),
        kind="native_asset_quantity",
    )
    fill_at = tick()
    source_update = _new_update(
        seed=seed,
        generation_id=context.generation_id,
        account_scope_id=context.account_scope_id,
        client_order_id=managed_client_order_id(source_buy),
        venue_order_id=source_binding.venue_order_id,
        original=source_base,
        status="FILLED",
        cumulative_base=source_base,
        cumulative_quote=source_quote,
        event_time=fill_at,
        source_key="ticket164:strategy-stop:source-buy-filled",
    )
    source_execution = _new_execution(
        seed=seed,
        generation_id=context.generation_id,
        account_scope_id=context.account_scope_id,
        client_order_id=managed_client_order_id(source_buy),
        venue_order_id=source_binding.venue_order_id,
        trade_id=2801,
        side="BUY",
        base_quantity=source_base,
        quote_quantity=source_quote,
        price=source_price,
        commission_quantity=exact("0"),
        commission_asset=None,
        event_time=fill_at,
        channel="user-data-stream",
    )
    source_receipt = runtime.admit_testnet_observation(
        order_update=source_update,
        execution=source_execution,
        admitted_at=source_execution.received_time,
    )
    assert source_receipt.admitted, source_receipt.backpressure
    process_until_idle(source_execution.received_time)
    assert any(
        fill.fill_id == source_execution.execution_identity
        for fill in runtime.allocation_projection().fills
    ), runtime.allocation_projection()
    reconcile_account_snapshot("ticket164:strategy-stop:account-source-filled")
    safety_at = tick()
    safety_snapshot = runtime.testnet_safety_accounting_snapshot(at=safety_at)
    assert safety_snapshot.safety_inputs_ready, safety_snapshot.reason
    resolution = runtime.resolve_testnet_fill_consequence(
        managed_order_id=source_buy.managed_order_id,
        safety_evaluation=_fresh_safety(
            seed_safety,
            safety_at,
            venue_evidence_id=seed.venue_rules.evidence_id,
        ),
        committed_at=safety_at,
    )
    assert resolution.disposition.value == "ADMITTED", (
        runtime.testnet_fill_consequence_candidates(),
        runtime.allocation_projection().managed_orders,
        runtime.allocation_projection().fills,
    )
    paired_sell = resolution.intent
    assert paired_sell is not None and paired_sell.exact_order_intent is not None
    assert paired_sell.exact_order_intent.role == "paired_sell"
    runtime.process_next(committed_at=DomainTime(safety_at.value + timedelta(milliseconds=1)))

    sell_acknowledgement = runtime.dispatch_next(adapter, dispatched_at=tick())
    assert sell_acknowledgement is not None
    assert sell_acknowledgement.command_observation is not None
    assert sell_acknowledgement.command_observation.command_id == paired_sell.command_id
    admit_acknowledgement(sell_acknowledgement)
    sell_client_order_id = managed_client_order_id(paired_sell)
    sell_binding = runtime.testnet_order_binding(sell_client_order_id)
    assert sell_binding.venue_order_id is not None
    canonical_placement_ids_before_stop = frozenset(
        state.intent.command_id
        for state in runtime.command_states()
        if state.intent.command_kind
        in {CommandIntentKind.BOOTSTRAP_BUY, CommandIntentKind.PLACE_RUNG_ORDER}
    )

    open_initial_buys = tuple(
        intent for intent in initial_buys if intent.managed_order_id != source_buy.managed_order_id
    )
    assert open_initial_buys
    expected_cancel_targets = {
        *(intent.managed_order_id for intent in open_initial_buys),
        paired_sell.managed_order_id,
    }
    open_strategy_order_by_id = {
        intent.managed_order_id: intent
        for intent in (*open_initial_buys, paired_sell)
    }
    for managed_order_id in expected_cancel_targets:
        intent = open_strategy_order_by_id[managed_order_id]
        assert runtime.testnet_order_binding(managed_client_order_id(intent)).venue_order_id is not None

    # The cancel response races with authenticated terminal order updates. The
    # paired SELL reports CANCELED before its delayed REST execution is seen.
    class _CancelRaceAdapter(_RecordedTestnetAdapter):
        def __init__(self) -> None:
            super().__init__()
            self.cancel_targets: list[str] = []
            self.terminal_updates: dict[str, TestnetOrderUpdate] = {}

        def dispatch(
            self,
            command,
            *,
            attempt_number,
            dispatched_at,
            follow_on_authorization=None,
        ):
            if command.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER:
                self.cancel_targets.append(command.managed_order_id)
                target = open_strategy_order_by_id[command.managed_order_id]
                original = ExactDecimal.parse(
                    format(target.quantity.decimal, "f"),
                    kind="native_asset_quantity",
                )
                target_binding = runtime.testnet_order_binding(
                    managed_client_order_id(target)
                )
                assert target_binding.venue_order_id is not None
                canceled_update = _new_update(
                    seed=seed,
                    generation_id=context.generation_id,
                    account_scope_id=context.account_scope_id,
                    client_order_id=managed_client_order_id(target),
                    venue_order_id=target_binding.venue_order_id,
                    original=original,
                    status="CANCELED",
                    cumulative_base=exact("0"),
                    cumulative_quote=exact("0"),
                    event_time=dispatched_at,
                    source_key=f"ticket164:strategy-stop:canceled:{command.managed_order_id}",
                )
                self.terminal_updates[command.managed_order_id] = canceled_update
                receipt = runtime.admit_testnet_observation(
                    order_update=canceled_update,
                    admitted_at=canceled_update.received_time,
                )
                assert receipt.admitted or receipt.duplicate
                process_until_idle(canceled_update.received_time)
            return super().dispatch(
                command,
                attempt_number=attempt_number,
                dispatched_at=dispatched_at,
                follow_on_authorization=follow_on_authorization,
            )

    monkeypatch.setattr(
        testnet_application,
        "testnet_application_evidence_report",
        lambda _config, _runtime, *, lifecycle_action, **_kwargs: {
            "lifecycle_action": lifecycle_action
        },
    )
    stop_at = tick()
    stop_report = TestnetApplicationControl(
        config=TestnetApplicationConfig(
            mode=TestnetMode.STRATEGY,
            database_path=tmp_path / "ticket164-fill-reaction-strategy-stop-cancel-fill-race.db",
        ),
        clock=lambda: stop_at,
    ).invoke(
        runtime,
        action="stop",
        operator_id="ticket164-strategy-stop-race-operator",
        confirmed=True,
    )
    assert stop_report["lifecycle_action"] == "stop"
    assert runtime.projection().dispatch_interlock_active is True
    cancel_commands = tuple(
        state.intent
        for state in runtime.command_states()
        if state.intent.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER
    )
    assert {intent.managed_order_id for intent in cancel_commands} == expected_cancel_targets

    race_adapter = _CancelRaceAdapter()
    while True:
        cancel_acknowledgement = runtime.dispatch_next(
            race_adapter,
            dispatched_at=tick(),
        )
        if cancel_acknowledgement is None:
            break
        assert cancel_acknowledgement.command_observation is not None
        dispatched_state = next(
            state
            for state in runtime.command_states()
            if state.command_id == cancel_acknowledgement.command_observation.command_id
        )
        assert dispatched_state.intent.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER
        admit_acknowledgement(cancel_acknowledgement)

    assert set(race_adapter.cancel_targets) == expected_cancel_targets
    assert len(race_adapter.cancel_targets) == len(expected_cancel_targets)
    assert runtime.testnet_budget_snapshot().open_managed_orders == 0
    calls_after_cancellation = race_adapter.calls
    assert runtime.dispatch_next(race_adapter, dispatched_at=tick()) is None
    assert race_adapter.calls == calls_after_cancellation

    # A REST trade may arrive after the venue has reported the paired SELL
    # canceled. Its later cumulative reconciliation must retain the fill once.
    sell_quantity = paired_sell.quantity
    sell_price = paired_sell.price
    assert sell_quantity is not None and sell_price is not None
    partial_base = ExactDecimal.parse(
        format(seed.venue_rules.step_size.decimal, "f"),
        kind="native_asset_quantity",
    )
    assert partial_base.decimal < sell_quantity.decimal
    partial_quote = ExactDecimal.parse(
        format(partial_base.decimal * sell_price.decimal, "f"),
        kind="native_asset_quantity",
    )
    partial_fee = exact("0.000001")
    canceled_sell = next(
        state
        for state in runtime.projection().command_states
        if state.intent.managed_order_id == paired_sell.managed_order_id
        and state.intent.command_kind is not CommandIntentKind.CANCEL_MANAGED_ORDER
    )
    assert canceled_sell.venue_order_state is VenueOrderState.CANCELLED
    sell_cancel_update = race_adapter.terminal_updates[paired_sell.managed_order_id]
    late_fill_event_time = DomainTime(
        sell_cancel_update.exchange_update_time.value - timedelta(milliseconds=1)
    )
    late_fill_received_at = tick()
    late_execution = _new_execution(
        seed=seed,
        generation_id=context.generation_id,
        account_scope_id=context.account_scope_id,
        client_order_id=None,
        venue_order_id=sell_binding.venue_order_id,
        trade_id=2802,
        side="SELL",
        base_quantity=partial_base,
        quote_quantity=partial_quote,
        price=sell_price,
        commission_quantity=partial_fee,
        commission_asset=context.quote_asset,
        event_time=late_fill_event_time,
        channel="myTrades-rest",
    )
    late_execution = replace(
        late_execution,
        received_time=late_fill_received_at,
        source_event_identity="myTrades:ticket164:strategy-stop:sell-late-fill",
        source_payload_sha256=digest("myTrades:ticket164:strategy-stop:sell-late-fill"),
    )
    late_receipt = runtime.admit_testnet_observation(
        execution=late_execution,
        admitted_at=late_execution.received_time,
    )
    assert late_receipt.admitted or late_receipt.duplicate
    process_until_idle(late_fill_received_at)
    assert runtime.testnet_order_reconciliation_required(sell_client_order_id) is True

    reconciled_canceled_sell = replace(
        sell_cancel_update,
        cumulative_base_quantity=partial_base,
        cumulative_quote_quantity=partial_quote,
        exchange_update_time=DomainTime(
            sell_cancel_update.exchange_update_time.value + timedelta(milliseconds=1)
        ),
        received_time=DomainTime(late_execution.received_time.value + timedelta(milliseconds=1)),
        source_channel="rest-order-query",
        source_event_identity="ticket164:strategy-stop:sell-canceled-rest-reconciled",
        source_payload_sha256=digest("ticket164:strategy-stop:sell-canceled-rest-reconciled"),
    )
    reconcile_receipt = runtime.admit_testnet_observation(
        order_update=reconciled_canceled_sell,
        admitted_at=reconciled_canceled_sell.received_time,
    )
    assert reconcile_receipt.admitted or reconcile_receipt.duplicate
    process_until_idle(reconciled_canceled_sell.received_time)
    assert runtime.testnet_order_reconciliation_required(sell_client_order_id) is False

    duplicate_late_execution = replace(
        late_execution,
        received_time=DomainTime(reconciled_canceled_sell.received_time.value + timedelta(milliseconds=1)),
        source_event_identity="myTrades:ticket164:strategy-stop:sell-late-fill-overlap",
        source_payload_sha256=digest("myTrades:ticket164:strategy-stop:sell-late-fill-overlap"),
    )
    duplicate_receipt = runtime.admit_testnet_observation(
        execution=duplicate_late_execution,
        admitted_at=duplicate_late_execution.received_time,
    )
    assert duplicate_receipt.admitted or duplicate_receipt.duplicate
    process_until_idle(duplicate_late_execution.received_time)
    reconcile_account_snapshot("ticket164:strategy-stop:account-final-rest-overlap")

    late_sell_consequences = tuple(
        candidate
        for candidate in runtime.testnet_fill_consequence_candidates()
        if candidate.managed_order_id == paired_sell.managed_order_id
    )
    assert len(late_sell_consequences) == 1
    refused_after_stop = runtime.resolve_testnet_fill_consequence(
        managed_order_id=paired_sell.managed_order_id,
        safety_evaluation=None,
        committed_at=tick(),
    )
    assert refused_after_stop.disposition.value == "REFUSED"
    assert refused_after_stop.reason == "terminal_order_cancelled_with_partial_fills"
    assert frozenset(
        state.intent.command_id
        for state in runtime.command_states()
        if state.intent.command_kind
        in {CommandIntentKind.BOOTSTRAP_BUY, CommandIntentKind.PLACE_RUNG_ORDER}
    ) == canonical_placement_ids_before_stop

    allocation = runtime.allocation_projection()
    bootstrap_base = seed.active_epoch.plan.bootstrap_obligation.net_base_required.decimal
    assert allocation.balance(context.base_asset, Account.INVENTORY) == (
        bootstrap_base + source_quantity.decimal - partial_base.decimal
    )
    assert allocation.balance(context.quote_asset, Account.AVAILABLE) == (
        Decimal("50") - source_quote.decimal + partial_quote.decimal - partial_fee.decimal
    )
    assert allocation.fee_paid(context.quote_asset) == partial_fee.decimal
    assert sum(
        balance.quantity
        for balance in allocation.balances
        if balance.account is Account.RESERVED
    ) == 0
    assert all(
        reservation.state is ReservationState.RECONCILED_TERMINAL
        for reservation in allocation.reservations
    )
    assert tuple(fill.fill_id for fill in allocation.fills).count(
        late_execution.execution_identity
    ) == 1
    assert runtime.testnet_budget_snapshot().open_managed_orders == 0
    recovery = runtime.testnet_recovery_status(at=DomainTime(cursor[0] + timedelta(seconds=1)))
    assert recovery.ready is True, recovery
    assert recovery.open_managed_orders == 0
    assert recovery.unresolved_command_ids == ()
    assert recovery.account_reconciliation.ready is True
    assert runtime.testnet_unresolved_financial_facts() == ()
    assert runtime.projection().dispatch_interlock_active is True
    assert runtime.dispatch_next(race_adapter, dispatched_at=tick()) is None
    assert race_adapter.calls == calls_after_cancellation
