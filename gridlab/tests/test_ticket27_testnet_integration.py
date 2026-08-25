from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from urllib.parse import parse_qs

import _ticket22_fixtures as f
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationState, PriorDecisionEvidence
from gridlab.canonical.events import CanonicalEvent, DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime import (
    BinanceTestnetAdapter,
    BinanceTestnetCredential,
    CommandLifecycle,
    RecordedExchange,
    RecordedTestnetTransport,
    RuntimePhase,
    RuntimeSeed,
    SQLiteModeIsolatedRuntime,
    TestnetAccountMarker,
    TestnetGenerationLedger,
    TestnetHttpResponse,
    TestnetPlanAuthorization,
    TestnetTransportError,
    VenueOrderState,
    make_adaptation_ingress_item,
    managed_client_order_id,
    preview_plan,
)


BOUNDARY = f.BOUNDARY


class CountingRecordedTestnetTransport(RecordedTestnetTransport):
    def __init__(self, exchanges: list[RecordedExchange]):
        super().__init__(exchanges)
        self.request_count = 0

    def request(self, method: str, path: str, *, query: str = "", api_key: str | None = None, timeout_seconds: float = 10.0):
        self.request_count += 1
        return super().request(
            method,
            path,
            query=query,
            api_key=api_key,
            timeout_seconds=timeout_seconds,
        )


def exact(value: str, kind: str = "quote_quantity") -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def _testnet_seed() -> RuntimeSeed:
    seed = f.runtime_seed(
        environment="testnet",
        run_id=content_identity("ticket-27-runtime/v1", {"symbol": "BTCEUR"}),
    )
    return replace(seed, venue_rules=replace(seed.venue_rules, environment="testnet"))


def runtime(tmp_path) -> SQLiteModeIsolatedRuntime:
    return SQLiteModeIsolatedRuntime(
        tmp_path / "ticket27-testnet-runtime.db",
        seed=_testnet_seed(),
        ingress_policy=f.ingress_policy(),
    )


def downtrend_adaptation_item(
    *,
    event_time=BOUNDARY + timedelta(minutes=30),
    trend: str = "-0.0200",
    volatility: str = "0.0300",
) -> object:
    active = f.active_fixture()
    decision_time = DomainTime(event_time)
    observation = replace(
        active.observation,
        event_time=decision_time,
        window_start=DomainTime(event_time - timedelta(hours=24)),
        window_end=decision_time,
        trend=ExactDecimal.parse(trend, kind="ratio"),
        volatility=ExactDecimal.parse(volatility, kind="ratio"),
        prior_decision=PriorDecisionEvidence(
            state=active.epoch.decision.state,
            decision_id=active.epoch.decision.decision_id,
            decision_time=DomainTime(event_time - timedelta(hours=7)),
        ),
        confirmations=tuple(
            replace(
                confirmation,
                state=AdaptationState.TREND_DOWN,
                decision_time=DomainTime(event_time - timedelta(minutes=3 - index)),
            )
            for index, confirmation in enumerate(active.observation.confirmations, start=1)
        ),
    )
    event = CanonicalEvent.create(
        schema=observation.schema_version,
        source=observation.source,
        source_event_key=observation.observation_id,
        source_sequence=observation.sequence_end,
        event_time=observation.event_time,
        received_time=DomainTime(event_time + timedelta(seconds=1)),
        correlation_id=f"ticket-27:{observation.observation_id}",
        causation_id=None,
        payload={
            "observation_id": observation.observation_id,
            "trend": observation.trend,
            "volatility": observation.volatility,
            "reference_price": observation.reference_price,
        },
    )
    return make_adaptation_ingress_item(event, observation)


def build_testnet_adapter(
    *,
    runtime: SQLiteModeIsolatedRuntime,
    command,
    transport: CountingRecordedTestnetTransport,
    previewed_at: DomainTime,
    confirmed_at: DomainTime,
    dispatched_at: DomainTime,
) -> tuple[BinanceTestnetAdapter, str]:
    rules = _testnet_seed().venue_rules
    credential = BinanceTestnetCredential(
        api_key="testnet-api-key",
        api_secret="testnet-api-secret",
        key_vault_version="ticket-27",
    )
    generation = TestnetGenerationLedger(credential).establish(
        TestnetAccountMarker(
            schema_version="testnet-account-marker/v1",
            account_type="SPOT",
            update_time_ms=1_700_000_000_000,
            known_order_ids=(),
            balances_digest="sha256:" + "a" * 64,
        ),
        at=previewed_at,
    )
    preview = preview_plan(
        epoch_id=runtime.projection().active_epoch_id,
        symbol="BTCEUR",
        generation_id=generation.generation_id,
        rules=rules,
        rungs=(command.intent,),
        previewed_at=previewed_at,
        expires_at=DomainTime(dispatched_at.value + timedelta(minutes=10)),
        aggressive_allowed=True,
    )
    authorization = TestnetPlanAuthorization.authorize(
        preview,
        operator_id="ticket-27-operator",
        confirmed_at=confirmed_at,
        expires_at=DomainTime(dispatched_at.value + timedelta(minutes=10)),
    )
    adapter = BinanceTestnetAdapter(
        transport=transport,
        credential=credential,
        symbol="BTCEUR",
        rules=rules,
        generation=generation,
        authorization=authorization,
        aggressive_allowed=True,
    )
    return adapter, managed_client_order_id(command.intent)


def first_command(runtime: SQLiteModeIsolatedRuntime, item: object | None = None):
    runtime.admit_transport_observation(
        item or f.adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    entry = runtime.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)))
    assert entry is not None
    command = runtime.command_states()[0]
    assert command.lifecycle is CommandLifecycle.DISPATCH_READY
    return command


def test_ticket27_guarded_epoch_transition_accepts_testnet_order(tmp_path) -> None:
    isolated = runtime(tmp_path)
    command = first_command(isolated)
    transport = CountingRecordedTestnetTransport(
        [
            RecordedExchange(
                method="POST",
                path="/api/v3/order",
                response=TestnetHttpResponse(
                    status_code=200,
                    headers={},
                    json_body={
                        "status": "NEW",
                        "clientOrderId": managed_client_order_id(command.intent),
                        "orderId": 11,
                    },
                    raw="{}",
                ),
            )
        ]
    )
    adapter, client_order_id = build_testnet_adapter(
        runtime=isolated,
        command=command,
        transport=transport,
        previewed_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
        confirmed_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
        dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )

    acknowledgement = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)))

    assert acknowledgement is not None
    assert transport.request_count == 1
    assert transport.calls == [("POST", "/api/v3/order", transport.calls[0][2])]
    params = parse_qs(transport.calls[0][2], keep_blank_values=True)
    assert params["newClientOrderId"] == [client_order_id]
    assert params["type"] == ["LIMIT"]
    assert params["timeInForce"] == ["GTC"]

    isolated.admit_transport_observation(
        acknowledgement,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=7)),
    )
    isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=8)))

    command_state = isolated.command_states()[0]
    assert command_state.lifecycle is CommandLifecycle.CONFIRMED_ACCEPTED
    assert command_state.venue_order_state is VenueOrderState.OPEN
    assert command_state.venue_order_id == client_order_id


def test_ticket27_would_take_rejection_confirms_rejected_order(tmp_path) -> None:
    isolated = runtime(tmp_path)
    command = first_command(isolated)
    transport = CountingRecordedTestnetTransport(
        [
            RecordedExchange(
                method="POST",
                path="/api/v3/order",
                response=TestnetHttpResponse(
                    status_code=400,
                    headers={},
                    json_body={"code": -2010, "msg": "Order would immediately match and take."},
                    raw='{"code":-2010}',
                ),
            )
        ]
    )
    adapter, client_order_id = build_testnet_adapter(
        runtime=isolated,
        command=command,
        transport=transport,
        previewed_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
        confirmed_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
        dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )

    acknowledgement = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)))

    assert acknowledgement is not None
    assert transport.request_count == 1
    params = parse_qs(transport.calls[0][2], keep_blank_values=True)
    assert params["newClientOrderId"] == [client_order_id]
    assert params["type"] == ["LIMIT"]

    isolated.admit_transport_observation(
        acknowledgement,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=7)),
    )
    isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=8)))

    command_state = isolated.command_states()[0]
    assert command_state.lifecycle is CommandLifecycle.CONFIRMED_REJECTED
    assert command_state.venue_order_state is VenueOrderState.REJECTED
    assert command_state.venue_order_id is None


def test_ticket27_ambiguous_rate_limited_restarts_frozen_ready(tmp_path) -> None:
    isolated = runtime(tmp_path)
    command = first_command(isolated)
    transport = CountingRecordedTestnetTransport(
        [
            RecordedExchange(
                method="POST",
                path="/api/v3/order",
                response=TestnetHttpResponse(
                    status_code=429,
                    headers={"Retry-After": "3"},
                    json_body={"code": -1003, "msg": "Too many requests"},
                    raw='{"code":-1003}',
                ),
            )
        ]
    )
    adapter, client_order_id = build_testnet_adapter(
        runtime=isolated,
        command=command,
        transport=transport,
        previewed_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
        confirmed_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
        dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )

    acknowledgement = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)))
    assert acknowledgement is None
    assert transport.request_count == 1
    params = parse_qs(transport.calls[0][2], keep_blank_values=True)
    assert params["newClientOrderId"] == [client_order_id]
    assert isolated.command_states()[0].lifecycle is CommandLifecycle.OUTCOME_UNKNOWN

    recovered_runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "ticket27-testnet-runtime.db",
        seed=_testnet_seed(),
        ingress_policy=f.ingress_policy(),
    )
    recovered = recovered_runtime.recover(recovered_at=DomainTime(BOUNDARY + timedelta(seconds=7)))

    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.command_states[0].lifecycle is CommandLifecycle.OUTCOME_UNKNOWN
    assert transport.request_count == 1


def test_ticket27_ambiguous_transport_error_restarts_frozen_ready(tmp_path) -> None:
    isolated = runtime(tmp_path)
    command = first_command(isolated)
    transport = CountingRecordedTestnetTransport(
        [RecordedExchange(method="POST", path="/api/v3/order", error=TestnetTransportError("timeout"))]
    )
    adapter, client_order_id = build_testnet_adapter(
        runtime=isolated,
        command=command,
        transport=transport,
        previewed_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
        confirmed_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
        dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )

    acknowledgement = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)))
    assert acknowledgement is None
    assert transport.request_count == 1
    assert transport.calls == []
    assert isolated.command_states()[0].lifecycle is CommandLifecycle.OUTCOME_UNKNOWN
    assert client_order_id.startswith("gl")

    recovered_runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "ticket27-testnet-runtime.db",
        seed=_testnet_seed(),
        ingress_policy=f.ingress_policy(),
    )
    recovered = recovered_runtime.recover(recovered_at=DomainTime(BOUNDARY + timedelta(seconds=7)))

    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.command_states[0].lifecycle is CommandLifecycle.OUTCOME_UNKNOWN
    assert transport.request_count == 1


def test_ticket27_idempotent_re_dispatch_reuses_client_order_id(tmp_path) -> None:
    isolated = runtime(tmp_path)
    command = first_command(isolated)
    transport = CountingRecordedTestnetTransport(
        [
            RecordedExchange(
                method="POST",
                path="/api/v3/order",
                response=TestnetHttpResponse(
                    status_code=429,
                    headers={"Retry-After": "3"},
                    json_body={"code": -1003, "msg": "Too many requests"},
                    raw='{"code":-1003}',
                ),
            ),
            RecordedExchange(
                method="POST",
                path="/api/v3/order",
                response=TestnetHttpResponse(
                    status_code=429,
                    headers={"Retry-After": "3"},
                    json_body={"code": -1003, "msg": "Too many requests"},
                    raw='{"code":-1003}',
                ),
            ),
        ]
    )
    adapter, client_order_id = build_testnet_adapter(
        runtime=isolated,
        command=command,
        transport=transport,
        previewed_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
        confirmed_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
        dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )

    first = adapter.dispatch(command.intent, attempt_number=1, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)))
    second = adapter.dispatch(command.intent, attempt_number=2, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=7)))

    assert first.ingress_item is None
    assert second.ingress_item is None
    assert transport.request_count == 2
    assert len(transport.calls) == 2
    first_params = parse_qs(transport.calls[0][2], keep_blank_values=True)
    second_params = parse_qs(transport.calls[1][2], keep_blank_values=True)
    assert first_params["newClientOrderId"] == [client_order_id]
    assert second_params["newClientOrderId"] == [client_order_id]
    assert first_params["newClientOrderId"] == second_params["newClientOrderId"]


def test_ticket27_downtrend_recovery_boundary_holds_reduce_only_without_second_submit(tmp_path) -> None:
    isolated = runtime(tmp_path)

    # Downtrend-recovery boundary family: after the accepted bootstrap in A, a
    # later downtrend observation is processed as a guarded, reduce-only
    # transition with no second venue submission.
    first_item = f.adaptation_item()
    isolated.admit_transport_observation(
        first_item,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    first_entry = isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)))
    assert first_entry is not None
    first_command = isolated.command_states()[0]
    assert first_command.lifecycle is CommandLifecycle.DISPATCH_READY

    transport = CountingRecordedTestnetTransport(
        [
            RecordedExchange(
                method="POST",
                path="/api/v3/order",
                response=TestnetHttpResponse(
                    status_code=200,
                    headers={},
                    json_body={
                        "status": "NEW",
                        "clientOrderId": managed_client_order_id(first_command.intent),
                        "orderId": 11,
                    },
                    raw="{}",
                ),
            )
        ]
    )
    adapter, client_order_id = build_testnet_adapter(
        runtime=isolated,
        command=first_command,
        transport=transport,
        previewed_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
        confirmed_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
        dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )
    first_ack = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=6)))
    assert first_ack is not None
    assert transport.request_count == 1
    assert parse_qs(transport.calls[0][2], keep_blank_values=True)["newClientOrderId"] == [client_order_id]

    isolated.admit_transport_observation(
        first_ack,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=7)),
    )
    isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=8)))
    assert isolated.command_states()[0].lifecycle is CommandLifecycle.CONFIRMED_ACCEPTED

    downtrend_item = downtrend_adaptation_item(event_time=BOUNDARY + timedelta(hours=1))
    isolated.admit_transport_observation(
        downtrend_item,
        committed_at=DomainTime(BOUNDARY + timedelta(hours=1, seconds=2)),
    )
    downtrend_entry = isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(hours=1, seconds=3)))

    assert downtrend_entry is not None
    assert downtrend_entry.transition_payload["phase"] == "ACTIVE"
    assert downtrend_entry.transition_payload["posture"] == "REDUCE_ONLY"
    assert downtrend_entry.transition_payload["evidence"]["adaptation_state"] == "TREND_DOWN"
    assert isolated.projection().safety_posture.value == "REDUCE_ONLY"
    assert len(isolated.command_states()) == 1
    assert transport.request_count == 1
    assert len(transport.calls) == 1
