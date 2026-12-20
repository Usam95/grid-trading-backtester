from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from urllib.parse import parse_qs

import _ticket22_fixtures as f
import test_ticket164_testnet_runtime as ticket164
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationState, PriorDecisionEvidence
from gridlab.canonical.events import CanonicalEvent, DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime import (
    BinanceTestnetAdapter,
    CommandLifecycle,
    RecordedExchange,
    RecordedTestnetTransport,
    RuntimePhase,
    SQLiteModeIsolatedRuntime,
    TestnetHttpResponse,
    TestnetTransportError,
    VenueOrderState,
    make_adaptation_ingress_item,
    managed_client_order_id,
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


def runtime(tmp_path) -> SQLiteModeIsolatedRuntime:
    original_datetime = ticket164.datetime

    class _RecordedDateTime(original_datetime):
        @classmethod
        def now(cls, tz=None):
            return BOUNDARY if tz is not None else BOUNDARY.replace(tzinfo=None)

    ticket164.datetime = _RecordedDateTime
    try:
        recorded, *_ = ticket164._started_testnet_strategy_runtime(
            tmp_path,
            case="ticket27-authorized-initial-plan",
            dispatch=False,
            active_duration_seconds=300,
        )
    finally:
        ticket164.datetime = original_datetime
    return recorded


def reopened_runtime(tmp_path, source: SQLiteModeIsolatedRuntime) -> SQLiteModeIsolatedRuntime:
    return SQLiteModeIsolatedRuntime(
        tmp_path / "ticket164-fill-reaction-ticket27-authorized-initial-plan.db",
        seed=source._seed,
        ingress_policy=f.ingress_policy(max_freshness=timedelta(minutes=5)),
        testnet_context=source.testnet_context,
        testnet_readiness_started_at=DomainTime(BOUNDARY),
    )


def downtrend_adaptation_item(
    *,
    event_time=BOUNDARY + timedelta(minutes=30),
    trend: str = "-0.0200",
    volatility: str = "0.0300",
) -> object:
    decision_time = DomainTime(event_time)
    policy, source_observation, _ = ticket164._short_testnet_adaptation_inputs(decision_time)
    observation = replace(
        source_observation,
        event_time=decision_time,
        window_start=DomainTime(event_time - policy.observation_window),
        window_end=decision_time,
        trend=ExactDecimal.parse(trend, kind="ratio"),
        volatility=ExactDecimal.parse(volatility, kind="ratio"),
        prior_decision=PriorDecisionEvidence(
            state=AdaptationState.RANGE_NORMAL,
            decision_id=content_identity("ticket27-prior-decision/v1", {"at": event_time.isoformat()}),
            decision_time=DomainTime(event_time - timedelta(hours=7)),
        ),
        confirmations=tuple(
            replace(
                confirmation,
                state=AdaptationState.TREND_DOWN,
                decision_time=DomainTime(event_time - timedelta(minutes=3 - index)),
            )
            for index, confirmation in enumerate(
                (source_observation.confirmations * policy.confirmation_count)[: policy.confirmation_count],
                start=1,
            )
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
) -> tuple[BinanceTestnetAdapter, str]:
    context = runtime.testnet_context
    authorization = runtime.testnet_plan_authorization
    preview = runtime.testnet_plan_preview
    assert authorization is not None and preview is not None
    seed = runtime._seed
    rules = seed.venue_rules
    credential = ticket164._credential()
    generation = context.testnet_generation
    symbol = f"{context.base_asset}{context.quote_asset}"
    adapter = BinanceTestnetAdapter(
        transport=transport,
        credential=credential,
        symbol=symbol,
        rules=rules,
        generation=generation,
        authorization=authorization,
        aggressive_allowed=False,
    )
    return adapter, managed_client_order_id(command.intent)


def first_command(runtime: SQLiteModeIsolatedRuntime, item: object | None = None):
    command = runtime.command_states()[0]
    assert command.lifecycle is CommandLifecycle.DISPATCH_READY
    assert runtime.testnet_plan_authorization is not None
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
    )

    acknowledgement = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=1)))

    assert acknowledgement is not None
    assert transport.request_count == 1
    assert transport.calls == [("POST", "/api/v3/order", transport.calls[0][2])]
    params = parse_qs(transport.calls[0][2], keep_blank_values=True)
    assert params["newClientOrderId"] == [client_order_id]
    assert params["type"] == ["LIMIT_MAKER"]
    assert "timeInForce" not in params

    isolated.admit_transport_observation(
        acknowledgement,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)))

    command_state = isolated.command_states()[0]
    assert command_state.lifecycle is CommandLifecycle.CONFIRMED_ACCEPTED
    assert command_state.venue_order_state is VenueOrderState.OPEN
    assert command_state.venue_order_id == "11"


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
    )

    acknowledgement = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=1)))

    assert acknowledgement is not None
    assert transport.request_count == 1
    params = parse_qs(transport.calls[0][2], keep_blank_values=True)
    assert params["newClientOrderId"] == [client_order_id]
    assert params["type"] == ["LIMIT_MAKER"]

    isolated.admit_transport_observation(
        acknowledgement,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)))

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
    )

    acknowledgement = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=1)))
    assert acknowledgement is None
    assert transport.request_count == 1
    params = parse_qs(transport.calls[0][2], keep_blank_values=True)
    assert params["newClientOrderId"] == [client_order_id]
    assert isolated.command_states()[0].lifecycle is CommandLifecycle.OUTCOME_UNKNOWN

    recovered_runtime = reopened_runtime(tmp_path, isolated)
    recovered = recovered_runtime.recover(recovered_at=DomainTime(BOUNDARY + timedelta(seconds=2)))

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
    )

    acknowledgement = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=1)))
    assert acknowledgement is None
    assert transport.request_count == 1
    # The transport records the attempted request before surfacing its timeout;
    # the runtime must preserve the outcome as unknown and avoid retrying it.
    assert len(transport.calls) == 1
    assert transport.calls[0][:2] == ("POST", "/api/v3/order")
    assert isolated.command_states()[0].lifecycle is CommandLifecycle.OUTCOME_UNKNOWN
    assert client_order_id.startswith("gl")

    recovered_runtime = reopened_runtime(tmp_path, isolated)
    recovered = recovered_runtime.recover(recovered_at=DomainTime(BOUNDARY + timedelta(seconds=2)))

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
    )

    first = adapter.dispatch(command.intent, attempt_number=1, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=1)))
    second = adapter.dispatch(command.intent, attempt_number=2, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=2)))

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
    )
    first_ack = isolated.dispatch_next(adapter, dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=1)))
    assert first_ack is not None
    assert transport.request_count == 1
    assert parse_qs(transport.calls[0][2], keep_blank_values=True)["newClientOrderId"] == [client_order_id]

    isolated.admit_transport_observation(
        first_ack,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)))
    assert isolated.command_states()[0].lifecycle is CommandLifecycle.CONFIRMED_ACCEPTED

    downtrend_item = downtrend_adaptation_item(event_time=BOUNDARY + timedelta(minutes=1))
    isolated.admit_transport_observation(
        downtrend_item,
        committed_at=DomainTime(BOUNDARY + timedelta(minutes=1, seconds=2)),
    )
    downtrend_entry = isolated.process_next(committed_at=DomainTime(BOUNDARY + timedelta(minutes=1, seconds=3)))

    assert downtrend_entry is not None
    assert downtrend_entry.transition_payload["phase"] == "ACTIVE"
    assert downtrend_entry.transition_payload["posture"] == "REDUCE_ONLY", downtrend_entry.transition_payload.get("evidence")
    assert downtrend_entry.transition_payload["evidence"]["adaptation_state"] == "TREND_DOWN"
    assert isolated.projection().safety_posture.value == "REDUCE_ONLY"
    assert len(isolated.command_states()) == 1
    assert transport.request_count == 1
    assert len(transport.calls) == 1
