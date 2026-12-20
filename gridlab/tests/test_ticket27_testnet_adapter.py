from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import parse_qsl

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime import (
    BinanceTestnetAdapter,
    BinanceTestnetCredential,
    CommandAcknowledgement,
    CommandIntentKind,
    IngressItemKind,
    ManagedCommandIntent,
    ReconciliationItem,
    ReconciliationMateriality,
    ReconciliationResolution,
    ReconciliationScope,
    ReconciliationSectionKind,
    ReconciliationState,
    ReconciliationStopState,
    RecordedExchange,
    RecordedTestnetTransport,
    TestnetAccountMarker,
    TestnetAdmissionError,
    TestnetAuthorizationError,
    TestnetGeneration,
    TestnetGenerationLedger,
    TestnetHttpResponse,
    TestnetLiveCredentialDenied,
    TestnetPlanAuthorization,
    TestnetProfitEvidence,
    TestnetRateLimitGovernor,
    TestnetTransportError,
    VenueOrderState,
    build_testnet_reconciliation_case,
    deduplicate_execution_reports,
    managed_client_order_id,
    parse_execution_report,
    preview_plan,
)
from gridlab.runtime.testnet import (
    decode_testnet_order_response,
    testnet_account_marker_from_rest_snapshot,
)


UTC = timezone.utc


def t(hour: int, minute: int, second: int = 0) -> DomainTime:
    return DomainTime(datetime(2026, 8, 25, hour, minute, second, tzinfo=UTC))


PREVIEWED_AT = t(12, 0)
DISPATCHED_AT = t(12, 5)
EXPIRES_AT = t(13, 0)


def exact(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def make_credential(**changes: object) -> BinanceTestnetCredential:
    payload = {
        "api_key": "k",
        "api_secret": "s",
        "key_vault_version": "v1",
    }
    payload.update(changes)
    return BinanceTestnetCredential(**payload)


def make_rules(**changes: object) -> VenueRuleEvidence:
    payload = {
        "schema_version": "venue-rules/v1",
        "source": EventSource("binance-testnet", "testnet"),
        "observed_at": PREVIEWED_AT,
        "environment": "testnet",
        "tick_size": exact("0.01", "price_increment"),
        "step_size": exact("0.001", "quantity_increment"),
        "minimum_price": exact("0.01", "price"),
        "maximum_price": None,
        "minimum_quantity": exact("0.001", "base_quantity"),
        "maximum_quantity": None,
        "minimum_notional": exact("10", "quote_quantity"),
        "maximum_notional": None,
        "symbol_status": "TRADING",
        "spot_trading_allowed": True,
        "limit_maker_supported": True,
    }
    payload.update(changes)
    return VenueRuleEvidence(**payload)


def make_marker(**changes: object) -> TestnetAccountMarker:
    payload = {
        "schema_version": "testnet-account-marker/v1",
        "account_type": "SPOT",
        "update_time_ms": 1000,
        "known_order_ids": (),
        "balances_digest": "d0",
    }
    payload.update(changes)
    return TestnetAccountMarker(**payload)


def make_intent(
    *,
    n: int = 1,
    command_kind: CommandIntentKind = CommandIntentKind.PLACE_RUNG_ORDER,
    environment: str = "testnet",
    active_epoch_id: str = "epoch-1",
    side: str = "BUY",
    quantity: str = "0.010",
    price: str | None = "20000.00",
    order_style: str = "MAKER",
) -> ManagedCommandIntent:
    return ManagedCommandIntent(
        schema_version="runtime-command-intent/v1",
        environment=environment,
        command_kind=command_kind,
        causation_id="c",
        correlation_id="corr",
        active_epoch_id=active_epoch_id,
        proposed_epoch_id=None,
        managed_order_id=content_identity("test-order/v1", {"n": n}),
        side=side,
        quantity=exact(quantity, "base_quantity"),
        price=exact(price, "price") if price is not None else None,
        order_style=order_style,
    )


def make_response(status_code: int, body: object | None, headers: dict[str, str] | None = None) -> TestnetHttpResponse:
    return TestnetHttpResponse(
        status_code=status_code,
        headers=headers or {},
        json_body=body,
        raw=json.dumps(body, separators=(",", ":")) if body is not None else "",
    )


def establish_generation(
    credential: BinanceTestnetCredential | None = None,
) -> tuple[BinanceTestnetCredential, TestnetGenerationLedger, TestnetGeneration]:
    credential = credential or make_credential()
    ledger = TestnetGenerationLedger(credential)
    generation = ledger.establish(make_marker(), at=PREVIEWED_AT)
    return credential, ledger, generation


def make_authorization(
    *,
    preview_intent: ManagedCommandIntent,
    rules: VenueRuleEvidence,
    generation: TestnetGeneration,
    epoch_id: str,
    confirmed_at: DomainTime | None = None,
    expires_at: DomainTime | None = None,
    previewed_at: DomainTime | None = None,
    aggressive_allowed: bool = False,
) -> TestnetPlanAuthorization:
    previewed_at = previewed_at or PREVIEWED_AT
    confirmed_at = confirmed_at or previewed_at
    expires_at = expires_at or EXPIRES_AT
    preview = preview_plan(
        epoch_id=epoch_id,
        symbol="BTCUSDT",
        generation_id=generation.generation_id,
        rules=rules,
        rungs=[preview_intent],
        previewed_at=previewed_at,
        expires_at=expires_at,
        aggressive_allowed=aggressive_allowed,
    )
    return TestnetPlanAuthorization.authorize(
        preview,
        operator_id="op",
        confirmed_at=confirmed_at,
        expires_at=expires_at,
    )


def make_adapter(
    *,
    transport: RecordedTestnetTransport,
    credential: BinanceTestnetCredential,
    rules: VenueRuleEvidence,
    generation: TestnetGeneration,
    authorization: TestnetPlanAuthorization,
    aggressive_allowed: bool = False,
    clock: object | None = None,
) -> BinanceTestnetAdapter:
    return BinanceTestnetAdapter(
        transport=transport,
        credential=credential,
        symbol="BTCUSDT",
        rules=rules,
        generation=generation,
        authorization=authorization,
        recv_window_ms=5000,
        aggressive_allowed=aggressive_allowed,
        clock=clock,
    )


def test_dispatch_order_response_classification() -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    intent = make_intent()
    authorization = make_authorization(preview_intent=intent, rules=rules, generation=generation, epoch_id="epoch-1")
    client_order_id = managed_client_order_id(intent)

    cases = [
        (
            "new",
            200,
            {"status": "NEW", "clientOrderId": client_order_id, "orderId": 5},
            None,
            CommandAcknowledgement.ACCEPTED,
            VenueOrderState.OPEN,
            "venue_accepted",
            True,
        ),
        (
            "filled",
            200,
            {"status": "FILLED", "clientOrderId": client_order_id, "orderId": 5},
            None,
            CommandAcknowledgement.ACCEPTED,
            VenueOrderState.FILLED,
            "venue_filled",
            True,
        ),
        (
            "would-match",
            400,
            {"code": -2010, "msg": "would match"},
            None,
            CommandAcknowledgement.REJECTED,
            VenueOrderState.REJECTED,
            "order_would_take_or_rejected",
            True,
        ),
        (
            "filter-failure",
            400,
            {"code": -1013, "msg": "filter failure"},
            None,
            CommandAcknowledgement.REJECTED,
            VenueOrderState.REJECTED,
            "filter_failure",
            True,
        ),
        (
            "clock-rejected",
            400,
            {"code": -1021, "msg": "clock rejected"},
            None,
            CommandAcknowledgement.REJECTED,
            VenueOrderState.REJECTED,
            "clock_rejected",
            True,
        ),
        (
            "permission-denied",
            400,
            {"code": -2015, "msg": "permission denied"},
            None,
            CommandAcknowledgement.REJECTED,
            VenueOrderState.REJECTED,
            "permission_denied",
            True,
        ),
        (
            "rate-limited",
            429,
            {"code": -1003, "msg": "too many requests"},
            None,
            None,
            None,
            "rate_limited",
            False,
        ),
        (
            "banned",
            418,
            {"code": -1003, "msg": "banned"},
            None,
            None,
            None,
            "banned",
            False,
        ),
        (
            "malformed",
            200,
            {},
            None,
            None,
            None,
            "malformed_response",
            False,
        ),
        (
            "transport-failure",
            None,
            None,
            TestnetTransportError("boom"),
            None,
            None,
            "transport_failure:boom",
            False,
        ),
    ]

    for _, status_code, body, error, expected_ack, expected_state, expected_reason, definitive in cases:
        exchange = (
            RecordedExchange("POST", "/api/v3/order", error=error)
            if error is not None
            else RecordedExchange("POST", "/api/v3/order", response=make_response(status_code, body))
        )
        recorded = RecordedTestnetTransport([exchange])
        adapter = make_adapter(
            transport=recorded,
            credential=credential,
            rules=rules,
            generation=generation,
            authorization=authorization,
        )

        result = adapter.dispatch(intent, attempt_number=1, dispatched_at=DISPATCHED_AT)

        if definitive:
            assert result.ingress_item is not None
            assert result.ingress_item.kind is IngressItemKind.COMMAND_ACKNOWLEDGEMENT
            observation = result.ingress_item.command_observation
            assert observation is not None
            assert observation.acknowledgement is expected_ack
            assert observation.venue_order_state is expected_state
            if expected_ack is CommandAcknowledgement.ACCEPTED:
                assert observation.venue_order_id is not None
            else:
                assert observation.venue_order_id is None
            assert observation.reason == expected_reason
        else:
            assert result.ingress_item is None
            assert result.transmitted is True
        assert result.reason == expected_reason


def test_dispatch_cancel_response_classification() -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    cancel_intent = make_intent(
        command_kind=CommandIntentKind.CANCEL_MANAGED_ORDER,
        price=None,
        order_style="CANCEL",
    )
    preview_intent = make_intent(n=2)
    authorization = make_authorization(
        preview_intent=preview_intent,
        rules=rules,
        generation=generation,
        epoch_id="epoch-1",
    )
    client_order_id = managed_client_order_id(cancel_intent)

    cases = [
        (
            200,
            {"status": "CANCELED", "origClientOrderId": client_order_id, "orderId": 5},
            CommandAcknowledgement.ACCEPTED,
            VenueOrderState.CANCELLED,
            "venue_cancelled",
        ),
        (
            400,
            {"code": -2011, "msg": "unknown order"},
            None,
            None,
            "cancel_unknown_order",
        ),
    ]

    for status_code, body, expected_ack, expected_state, expected_reason in cases:
        recorded = RecordedTestnetTransport(
            [RecordedExchange("DELETE", "/api/v3/order", response=make_response(status_code, body))]
        )
        adapter = make_adapter(
            transport=recorded,
            credential=credential,
            rules=rules,
            generation=generation,
            authorization=authorization,
        )

        result = adapter.dispatch(cancel_intent, attempt_number=1, dispatched_at=DISPATCHED_AT)

        if expected_ack is None:
            assert result.ingress_item is None
            assert result.transmitted is True
        else:
            assert result.ingress_item is not None
            observation = result.ingress_item.command_observation
            assert observation is not None
            assert observation.acknowledgement is expected_ack
            assert observation.venue_order_state is expected_state
            assert observation.venue_order_id is not None
        assert result.reason == expected_reason


def test_placement_ack_binds_native_order_id_and_requires_matching_client_id() -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    intent = make_intent()
    client_order_id = managed_client_order_id(intent)
    authorization = make_authorization(
        preview_intent=intent, rules=rules, generation=generation, epoch_id="epoch-1"
    )

    for body, expected_id in (
        ({"status": "NEW", "clientOrderId": client_order_id, "orderId": 1995199}, "1995199"),
        ({"status": "NEW", "clientOrderId": client_order_id, "orderId": "1995199"}, "1995199"),
    ):
        adapter = make_adapter(
            transport=RecordedTestnetTransport(
                [RecordedExchange("POST", "/api/v3/order", response=make_response(200, body))]
            ),
            credential=credential,
            rules=rules,
            generation=generation,
            authorization=authorization,
        )

        result = adapter.dispatch(intent, attempt_number=1, dispatched_at=DISPATCHED_AT)

        assert result.ingress_item is not None
        observation = result.ingress_item.command_observation
        assert observation is not None
        assert observation.venue_order_id == expected_id


@pytest.mark.parametrize(
    "body",
    [
        {"status": "NEW", "clientOrderId": "other-client", "orderId": 1995199},
        {
            "status": "NEW",
            "clientOrderId": managed_client_order_id(make_intent()),
            "orderId": 1995199,
            "symbol": "ETHUSDT",
        },
        {
            "status": "REJECTED",
            "clientOrderId": managed_client_order_id(make_intent()),
            "orderId": 1995199,
            "symbol": "ETHUSDT",
        },
        {"status": "NEW", "clientOrderId": managed_client_order_id(make_intent()), "orderId": ""},
        {"status": "NEW", "clientOrderId": managed_client_order_id(make_intent()), "orderId": -1},
    ],
)
def test_placement_ack_with_mismatched_or_invalid_identity_is_ambiguous(body: dict[str, object]) -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    intent = make_intent()
    authorization = make_authorization(
        preview_intent=intent, rules=rules, generation=generation, epoch_id="epoch-1"
    )
    adapter = make_adapter(
        transport=RecordedTestnetTransport(
            [RecordedExchange("POST", "/api/v3/order", response=make_response(200, body))]
        ),
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
    )

    result = adapter.dispatch(intent, attempt_number=1, dispatched_at=DISPATCHED_AT)

    assert result.transmitted is True
    assert result.ingress_item is None


def test_cancel_ack_uses_native_order_id_and_original_client_id() -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    cancel_intent = make_intent(
        command_kind=CommandIntentKind.CANCEL_MANAGED_ORDER, price=None, order_style="CANCEL"
    )
    target_client_id = managed_client_order_id(cancel_intent)
    authorization = make_authorization(
        preview_intent=make_intent(n=2),
        rules=rules,
        generation=generation,
        epoch_id="epoch-1",
    )
    body = {
        "status": "CANCELED",
        "orderId": 1995199,
        "origClientOrderId": target_client_id,
        "clientOrderId": "distinct-cancel-request-id",
    }
    adapter = make_adapter(
        transport=RecordedTestnetTransport(
            [RecordedExchange("DELETE", "/api/v3/order", response=make_response(200, body))]
        ),
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
    )

    result = adapter.dispatch(cancel_intent, attempt_number=1, dispatched_at=DISPATCHED_AT)

    assert result.ingress_item is not None
    observation = result.ingress_item.command_observation
    assert observation is not None
    assert observation.venue_order_id == "1995199"
    assert observation.venue_order_state is VenueOrderState.CANCELLED


def test_pending_cancel_with_matching_identity_remains_ambiguous() -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    cancel_intent = make_intent(
        command_kind=CommandIntentKind.CANCEL_MANAGED_ORDER, price=None, order_style="CANCEL"
    )
    authorization = make_authorization(
        preview_intent=make_intent(n=2),
        rules=rules,
        generation=generation,
        epoch_id="epoch-1",
    )
    body = {
        "status": "PENDING_CANCEL",
        "orderId": 1995199,
        "origClientOrderId": managed_client_order_id(cancel_intent),
        "clientOrderId": "distinct-cancel-request-id",
    }
    adapter = make_adapter(
        transport=RecordedTestnetTransport(
            [RecordedExchange("DELETE", "/api/v3/order", response=make_response(200, body))]
        ),
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
    )

    result = adapter.dispatch(cancel_intent, attempt_number=1, dispatched_at=DISPATCHED_AT)

    assert result.transmitted is True
    assert result.ingress_item is None


@pytest.mark.parametrize(
    "body",
    [
        {
            "status": "CANCELED",
            "orderId": 1995199,
            "origClientOrderId": "wrong-target",
            "clientOrderId": "distinct-cancel-request-id",
        },
        {
            "status": "CANCELED",
            "orderId": 1995199,
            "origClientOrderId": managed_client_order_id(
                make_intent(
                    command_kind=CommandIntentKind.CANCEL_MANAGED_ORDER,
                    price=None,
                    order_style="CANCEL",
                )
            ),
            "clientOrderId": "distinct-cancel-request-id",
            "symbol": "ETHUSDT",
        },
        {
            "status": "CANCELED",
            "orderId": 1995199,
            "clientOrderId": "distinct-cancel-request-id",
        },
        {
            "status": "CANCELED",
            "orderId": "not-numeric",
            "origClientOrderId": managed_client_order_id(
                make_intent(
                    command_kind=CommandIntentKind.CANCEL_MANAGED_ORDER,
                    price=None,
                    order_style="CANCEL",
                )
            ),
            "clientOrderId": "distinct-cancel-request-id",
        },
    ],
)
def test_cancel_ack_with_mismatched_or_missing_native_identity_is_ambiguous(body: dict[str, object]) -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    cancel_intent = make_intent(
        command_kind=CommandIntentKind.CANCEL_MANAGED_ORDER, price=None, order_style="CANCEL"
    )
    authorization = make_authorization(
        preview_intent=make_intent(n=2),
        rules=rules,
        generation=generation,
        epoch_id="epoch-1",
    )
    adapter = make_adapter(
        transport=RecordedTestnetTransport(
            [RecordedExchange("DELETE", "/api/v3/order", response=make_response(200, body))]
        ),
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
    )

    result = adapter.dispatch(cancel_intent, attempt_number=1, dispatched_at=DISPATCHED_AT)

    assert result.transmitted is True
    assert result.ingress_item is None


def test_unhealthy_clock_blocks_placement_but_allows_signed_cancel() -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    placement = make_intent(n=41)
    authorization = make_authorization(
        preview_intent=placement,
        rules=rules,
        generation=generation,
        epoch_id="epoch-1",
    )

    class UnhealthyClock:
        def __init__(self) -> None:
            self.guard_calls = 0
            self.now_calls = 0

        def now(self) -> DomainTime:
            self.now_calls += 1
            return DISPATCHED_AT

        def require_placement_ready(self) -> None:
            self.guard_calls += 1
            raise RuntimeError("calibration is stale")

    clock = UnhealthyClock()
    placement_transport = RecordedTestnetTransport([])
    placement_adapter = make_adapter(
        transport=placement_transport,
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
        clock=clock,
    )
    with pytest.raises(TestnetAdmissionError, match="fresh validated clock evidence"):
        placement_adapter.dispatch(placement, attempt_number=1, dispatched_at=DISPATCHED_AT)
    assert placement_transport.calls == []

    cancel = make_intent(
        n=41,
        command_kind=CommandIntentKind.CANCEL_MANAGED_ORDER,
        price=None,
        order_style="CANCEL",
    )
    client_order_id = managed_client_order_id(cancel)
    cancel_transport = RecordedTestnetTransport(
        [
            RecordedExchange(
                "DELETE",
                "/api/v3/order",
                response=make_response(
                    200,
                    {"status": "CANCELED", "origClientOrderId": client_order_id, "orderId": 5},
                ),
            )
        ]
    )
    cancel_adapter = make_adapter(
        transport=cancel_transport,
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
        clock=clock,
    )

    result = cancel_adapter.dispatch(cancel, attempt_number=1, dispatched_at=DISPATCHED_AT)

    assert result.reason == "venue_cancelled"
    assert result.ingress_item is not None
    assert cancel_transport.calls[0][0:2] == ("DELETE", "/api/v3/order")
    assert clock.guard_calls == 1
    assert clock.now_calls == 1


def test_timestamp_rejection_blocks_the_next_order_before_transport() -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    placement = make_intent(n=41)
    authorization = make_authorization(
        preview_intent=placement, rules=rules, generation=generation, epoch_id="epoch-1",
    )

    class Clock:
        rejected = False

        def now(self) -> DomainTime:
            return DISPATCHED_AT

        def require_placement_ready(self) -> None:
            if self.rejected:
                raise RuntimeError("fresh venue validation required")

        def record_timestamp_rejection(self) -> None:
            self.rejected = True

    transport = RecordedTestnetTransport([
        RecordedExchange(
            "POST", "/api/v3/order",
            response=make_response(400, {"code": -1021, "msg": "clock rejected"}),
        )
    ])
    adapter = make_adapter(
        transport=transport, credential=credential, rules=rules, generation=generation,
        authorization=authorization, clock=Clock(),
    )
    result = adapter.dispatch(placement, attempt_number=1, dispatched_at=DISPATCHED_AT)
    assert result.reason == "clock_rejected"
    with pytest.raises(TestnetAdmissionError, match="fresh validated clock evidence"):
        adapter.dispatch(placement, attempt_number=2, dispatched_at=DISPATCHED_AT)
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "intent_changes, rule_changes, auth_epoch_id",
    [
        ({}, {"contradictory": True}, "epoch-1"),
        ({}, {"symbol_status": "HALT"}, "epoch-1"),
        ({"environment": "production"}, {}, "epoch-1"),
        ({"price": "20000.005"}, {}, "epoch-1"),
        ({"order_style": "AGGRESSIVE"}, {}, "epoch-1"),
    ],
)
def test_dispatch_refuses_local_conditions_without_transmitting(
    intent_changes: dict[str, object],
    rule_changes: dict[str, object],
    auth_epoch_id: str,
) -> None:
    credential, _, generation = establish_generation()
    rules = make_rules(**rule_changes)
    preview_intent = make_intent(n=99)
    intent = make_intent(**intent_changes)
    authorization = make_authorization(
        preview_intent=preview_intent,
        rules=rules,
        generation=generation,
        epoch_id=auth_epoch_id,
    )
    recorded = RecordedTestnetTransport([])
    adapter = make_adapter(
        transport=recorded,
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
        aggressive_allowed=False,
    )

    with pytest.raises(TestnetAdmissionError):
        adapter.dispatch(intent, attempt_number=1, dispatched_at=DISPATCHED_AT)

    assert recorded.calls == []


@pytest.mark.parametrize(
    "preview_epoch_id, expires_at, dispatched_at",
    [
        ("other", EXPIRES_AT, DISPATCHED_AT),
        ("epoch-1", t(12, 1), DISPATCHED_AT),
    ],
)
def test_dispatch_refuses_when_authorization_does_not_cover_or_is_expired(
    preview_epoch_id: str,
    expires_at: DomainTime,
    dispatched_at: DomainTime,
) -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    intent = make_intent()
    authorization = make_authorization(
        preview_intent=intent,
        rules=rules,
        generation=generation,
        epoch_id=preview_epoch_id,
        confirmed_at=PREVIEWED_AT,
        expires_at=expires_at,
    )
    recorded = RecordedTestnetTransport([])
    adapter = make_adapter(
        transport=recorded,
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
    )

    with pytest.raises(TestnetAuthorizationError):
        adapter.dispatch(intent, attempt_number=1, dispatched_at=dispatched_at)

    assert recorded.calls == []


@pytest.mark.parametrize(
    "credential_changes",
    [
        {"rest_base_url": "https://api.binance.com"},
        {"environment": "production"},
    ],
)
def test_credential_rejects_live_endpoints_and_environments(
    credential_changes: dict[str, object],
) -> None:
    with pytest.raises(TestnetLiveCredentialDenied):
        make_credential(**credential_changes)


def test_dispatch_refuses_aggressive_orders_when_not_allowed() -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    preview_intent = make_intent()
    aggressive_intent = make_intent(order_style="AGGRESSIVE")
    authorization = make_authorization(
        preview_intent=preview_intent,
        rules=rules,
        generation=generation,
        epoch_id="epoch-1",
    )
    recorded = RecordedTestnetTransport([])
    adapter = make_adapter(
        transport=recorded,
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
        aggressive_allowed=False,
    )

    with pytest.raises(TestnetAdmissionError):
        adapter.dispatch(aggressive_intent, attempt_number=1, dispatched_at=DISPATCHED_AT)

    assert recorded.calls == []


def test_dispatch_allows_aggressive_orders_when_enabled() -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    aggressive_intent = make_intent(order_style="AGGRESSIVE")
    authorization = make_authorization(
        preview_intent=aggressive_intent,
        rules=rules,
        generation=generation,
        epoch_id="epoch-1",
        aggressive_allowed=True,
    )
    recorded = RecordedTestnetTransport(
        [RecordedExchange("POST", "/api/v3/order", response=make_response(200, {"status": "NEW", "clientOrderId": managed_client_order_id(aggressive_intent), "orderId": 5}))]
    )
    adapter = make_adapter(
        transport=recorded,
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
        aggressive_allowed=True,
    )

    result = adapter.dispatch(aggressive_intent, attempt_number=1, dispatched_at=DISPATCHED_AT)

    assert result.ingress_item is not None
    assert result.ingress_item.kind is IngressItemKind.COMMAND_ACKNOWLEDGEMENT
    assert result.ingress_item.command_observation is not None
    assert result.ingress_item.command_observation.acknowledgement is CommandAcknowledgement.ACCEPTED
    assert result.ingress_item.command_observation.venue_order_state is VenueOrderState.OPEN
    assert result.reason == "venue_accepted"
    assert "type=LIMIT" in recorded.calls[-1][2]
    assert "timeInForce=GTC" in recorded.calls[-1][2]


def test_managed_client_order_id_is_stable_and_used_for_retry_idempotency() -> None:
    credential, _, generation = establish_generation()
    rules = make_rules()
    intent = make_intent()
    authorization = make_authorization(
        preview_intent=intent,
        rules=rules,
        generation=generation,
        epoch_id="epoch-1",
    )
    recorded = RecordedTestnetTransport(
        [
            RecordedExchange(
                "POST",
                "/api/v3/order",
                response=make_response(200, {"status": "NEW", "clientOrderId": managed_client_order_id(intent), "orderId": 5}),
            ),
            RecordedExchange(
                "POST",
                "/api/v3/order",
                response=make_response(200, {"status": "NEW", "clientOrderId": managed_client_order_id(intent), "orderId": 6}),
            ),
        ]
    )
    adapter = make_adapter(
        transport=recorded,
        credential=credential,
        rules=rules,
        generation=generation,
        authorization=authorization,
    )

    first = managed_client_order_id(intent)
    second = managed_client_order_id(intent)
    assert first == second
    assert len(first) <= 36
    assert re.fullmatch(r"^[A-Za-z0-9_-]+$", first)

    adapter.dispatch(intent, attempt_number=1, dispatched_at=DISPATCHED_AT)
    adapter.dispatch(intent, attempt_number=2, dispatched_at=t(12, 6))

    first_query = dict(parse_qsl(recorded.calls[0][2]))
    second_query = dict(parse_qsl(recorded.calls[1][2]))
    assert first_query["newClientOrderId"] == second_query["newClientOrderId"] == first


def test_generation_ledger_returns_same_generation_for_same_marker() -> None:
    credential, ledger, generation = establish_generation()
    same_marker = make_marker()

    observed = ledger.observe(same_marker, at=t(12, 1))

    assert observed is generation
    assert ledger.archived == ()
    assert credential.credential_fingerprint == generation.credential_fingerprint


def test_generation_ledger_detects_reset_from_lower_update_time() -> None:
    _, ledger, generation = establish_generation()

    successor = ledger.observe(
        make_marker(update_time_ms=999, known_order_ids=("order-1",), balances_digest="d1"),
        at=t(12, 1),
    )

    assert successor is not generation
    assert successor.reset_detected is True
    assert successor.predecessor_generation_id == generation.generation_id
    assert successor.generation_id != generation.generation_id
    assert ledger.archived == (generation.closed(reason="testnet_account_reset_detected"),)
    assert ledger.archived[0].closure_reason == "testnet_account_reset_detected"


def test_generation_ledger_waits_for_terminal_status_before_advancing_marker() -> None:
    _, ledger, generation = establish_generation()
    origin_marker = make_marker(known_order_ids=("1",), balances_digest="d0")
    ledger = TestnetGenerationLedger(make_credential())
    generation = ledger.establish(origin_marker, at=PREVIEWED_AT)
    next_marker = make_marker(
        update_time_ms=1001,
        known_order_ids=(),
        balances_digest="d1",
    )

    unexplained = ledger.observe_with_result(
        next_marker,
        at=t(12, 1),
    )

    assert unexplained.generation is generation
    assert unexplained.reset_detected is False
    assert unexplained.reconciliation_required is True
    assert ledger.latest_marker is origin_marker

    terminal_order = decode_testnet_order_response(
        {
            "symbol": "BTCUSDT",
            "orderId": 1,
            "clientOrderId": "managed-order-1",
            "status": "FILLED",
            "origQty": "0.001",
            "executedQty": "0.001",
            "cummulativeQuoteQty": "10.00",
            "updateTime": 1001,
        },
        account_scope_id="scope-1",
        generation_id=generation.generation_id,
        received_at=t(12, 1),
    )
    terminal_observation = ledger.observe_with_result(
        next_marker,
        at=t(12, 1),
        reconciled_terminal_order_ids=(terminal_order.venue_order_id,),
    )

    assert terminal_order.order_status == "FILLED"
    assert terminal_observation.reset_detected is False
    assert terminal_observation.reconciliation_required is False
    assert ledger.current is generation
    assert ledger.latest_marker is next_marker
    assert ledger.archived == ()


def test_generation_ledger_restores_latest_clean_marker_and_detects_rollback_from_it() -> None:
    credential, ledger, generation = establish_generation()
    origin_marker = ledger.origin_marker
    latest_marker = make_marker(
        update_time_ms=1500,
        known_order_ids=("managed-order-2",),
        balances_digest="latest-clean-balances",
    )
    clean = ledger.observe_with_result(latest_marker, at=t(12, 1))
    assert clean.reset_detected is False
    assert ledger.latest_marker is latest_marker

    restored = TestnetGenerationLedger.restore(
        credential,
        generation=generation,
        origin_marker=origin_marker,
        latest_marker=latest_marker,
    )
    assert restored.current is generation
    assert restored.origin_marker is origin_marker
    assert restored.latest_marker is latest_marker

    # This update time is newer than the seed but older than the latest clean
    # marker, so comparing only against the seed would miss the rollback.
    reset_marker = make_marker(
        update_time_ms=1200,
        known_order_ids=(),
        balances_digest="reset-balances",
    )
    reset = restored.observe_with_result(reset_marker, at=t(12, 2))

    assert reset.reset_detected is True
    assert reset.reset_reason == "account_update_time_regressed_from_latest_clean_marker"
    assert reset.reconciliation_required is False
    assert reset.generation.predecessor_generation_id == generation.generation_id
    assert restored.archived[0].origin_marker_id == generation.origin_marker_id
    assert restored.archived[0].closure_reason == "testnet_account_reset_detected"
    assert restored.origin_marker is reset_marker
    assert restored.latest_marker is reset_marker

    restored_after_reset = TestnetGenerationLedger.restore(
        credential,
        generation=restored.current,
        origin_marker=restored.origin_marker,
        latest_marker=restored.latest_marker,
        archived=restored.archived,
    )
    assert restored_after_reset.current.generation_id == restored.current.generation_id
    assert restored_after_reset.current.origin_marker_id == reset_marker.marker_id
    assert restored_after_reset.archived == restored.archived


def test_generation_restore_fails_closed_for_key_or_key_version_mismatch() -> None:
    credential, ledger, generation = establish_generation()
    persisted = {
        "generation": generation,
        "origin_marker": ledger.origin_marker,
        "latest_marker": ledger.latest_marker,
    }

    with pytest.raises(TestnetLiveCredentialDenied):
        TestnetGenerationLedger.restore(
            make_credential(api_key="different-key"), **persisted
        )
    with pytest.raises(TestnetLiveCredentialDenied):
        TestnetGenerationLedger.restore(
            make_credential(key_vault_version="v2"), **persisted
        )


def test_rest_snapshot_marker_uses_full_balances_and_open_order_facts() -> None:
    account_payload = {
        "accountType": "SPOT",
        "updateTime": 1000,
        "balances": [
            {"asset": "BTC", "free": "0.10", "locked": "0.20"},
            {"asset": "USDT", "free": "50.00", "locked": "0.00"},
        ],
    }
    order_update = decode_testnet_order_response(
        {
            "symbol": "BTCUSDT",
            "orderId": 123,
            "clientOrderId": "managed-order-1",
            "status": "NEW",
            "origQty": "0.001",
            "executedQty": "0.000",
            "cummulativeQuoteQty": "0.000",
            "updateTime": 1000,
        },
        account_scope_id="scope-1",
        generation_id="sha256:" + "a" * 64,
        received_at=PREVIEWED_AT,
    )

    marker = testnet_account_marker_from_rest_snapshot(account_payload, (order_update,))
    reordered = testnet_account_marker_from_rest_snapshot(
        {**account_payload, "balances": list(reversed(account_payload["balances"]))},
        (order_update,),
    )
    changed = testnet_account_marker_from_rest_snapshot(
        {
            **account_payload,
            "balances": [
                {"asset": "BTC", "free": "0.10", "locked": "0.20"},
                {"asset": "USDT", "free": "49.00", "locked": "0.00"},
            ],
        },
        (),
    )

    assert marker.account_type == "SPOT"
    assert marker.update_time_ms == 1000
    assert marker.known_order_ids == ("123",)
    assert marker.balances_digest.startswith("sha256:")
    assert marker.marker_id == reordered.marker_id
    assert marker.balances_digest != changed.balances_digest


def test_generation_ledger_assert_single_generation_gate() -> None:
    _, ledger, generation = establish_generation()

    ledger.assert_single_generation([generation.generation_id])

    with pytest.raises(TestnetAdmissionError):
        ledger.assert_single_generation([generation.generation_id, "sha256:other"])


def test_execution_report_parses_exact_commission_and_filled_quantity() -> None:
    report = parse_execution_report(
        {
            "e": "executionReport",
            "s": "BTCUSDT",
            "c": "gl..",
            "i": "12",
            "t": 7,
            "x": "TRADE",
            "X": "PARTIALLY_FILLED",
            "l": "0.001",
            "z": "0.001",
            "n": "0.02",
            "N": "USDT",
            "E": 1700000000000,
        }
    )

    assert report.commission.canonical == "0.02"
    assert report.commission_asset == "USDT"
    assert report.last_filled_quantity.canonical == "0.001"


def test_deduplicate_execution_reports_preserves_identity_and_seen_set() -> None:
    first_message = {
        "e": "executionReport",
        "s": "BTCUSDT",
        "c": "gl..",
        "i": "12",
        "t": 7,
        "x": "TRADE",
        "X": "PARTIALLY_FILLED",
        "l": "0.001",
        "z": "0.001",
        "n": "0.02",
        "N": "USDT",
        "E": 1700000000000,
    }
    second_message = dict(first_message, n="0.03")

    identical = deduplicate_execution_reports([first_message, first_message])
    assert len(identical) == 1

    distinct = deduplicate_execution_reports([first_message, second_message])
    assert len(distinct) == 2
    assert {report.commission.canonical for report in distinct} == {"0.02", "0.03"}

    seen: set[str] = set()
    first = deduplicate_execution_reports([first_message], seen=seen)
    second = deduplicate_execution_reports([first_message], seen=seen)
    assert len(first) == 1
    assert second == ()


def test_rate_limit_governor_tracks_weight_and_ban_windows() -> None:
    governor = TestnetRateLimitGovernor(max_weight=1180)
    governor.observe(make_response(200, {"ok": True}, headers={"x-mbx-used-weight-1m": "1180"}), now_ms=1_000_000)
    assert governor.used_weight == 1180
    assert governor.should_pause(now_ms=1_000_000) is True

    banned = TestnetRateLimitGovernor(max_weight=2000)
    banned.observe(make_response(418, {"code": -1003}, headers={"retry-after": "120"}), now_ms=1_000_000)
    assert banned.should_pause(now_ms=1_000_001) is True
    assert banned.should_pause(now_ms=1_120_001) is False


def test_testnet_profit_evidence_never_qualifies_production_gates() -> None:
    _, _, generation = establish_generation()
    evidence = TestnetProfitEvidence(
        schema_version="testnet-profit-evidence/v1",
        generation_id=generation.generation_id,
        realized_quote=exact("5", "quote_quantity"),
        fees_quote=exact("1", "quote_quantity"),
        computed_at=PREVIEWED_AT,
    )

    assert evidence.environment == "testnet"
    assert evidence.qualifies_production_gates is False
    assert evidence.production_gate_reason


def test_preview_plan_rejects_invalid_rung_and_summarizes_valid_plan() -> None:
    _, _, generation = establish_generation()
    rules = make_rules()

    with pytest.raises(TestnetAdmissionError):
        preview_plan(
            epoch_id="epoch-1",
            symbol="BTCUSDT",
            generation_id=generation.generation_id,
            rules=rules,
            rungs=[
                make_intent(
                    n=11,
                    quantity="0.001",
                    price="5000.00",
                )
            ],
            previewed_at=PREVIEWED_AT,
            expires_at=EXPIRES_AT,
        )

    preview = preview_plan(
        epoch_id="epoch-1",
        symbol="BTCUSDT",
        generation_id=generation.generation_id,
        rules=rules,
        rungs=[
            make_intent(n=21, quantity="0.010", price="20000.00"),
            make_intent(n=22, quantity="0.020", price="21000.00", side="SELL"),
        ],
        previewed_at=PREVIEWED_AT,
        expires_at=EXPIRES_AT,
    )

    assert preview.rung_count == 2
    assert preview.gross_base.decimal == Decimal("0.030")
    assert preview.gross_quote.decimal == Decimal("620.000")


def test_plan_authorization_covers_exact_scope_and_expiry() -> None:
    _, _, generation = establish_generation()
    rules = make_rules()
    intent = make_intent()
    authorization = make_authorization(
        preview_intent=intent,
        rules=rules,
        generation=generation,
        epoch_id="epoch-1",
    )

    assert authorization.covers(epoch_id="epoch-1", generation_id=generation.generation_id, at=t(12, 30)) is True
    assert authorization.covers(epoch_id="other", generation_id=generation.generation_id, at=t(12, 30)) is False
    assert authorization.covers(epoch_id="epoch-1", generation_id="sha256:" + "b" * 64, at=t(12, 30)) is False
    assert authorization.covers(epoch_id="epoch-1", generation_id=generation.generation_id, at=t(13, 1)) is False


def test_build_testnet_reconciliation_case_fills_all_sections() -> None:
    item = ReconciliationItem(
        schema_version="runtime-reconciliation-item/v1",
        expected_fact={"expected": "a"},
        observed_fact={"observed": "b"},
        source="binance-testnet",
        event_time=None,
        observed_at=PREVIEWED_AT,
        processing_boundary="testnet-reconciliation",
        difference={"difference": "a->b"},
        state=ReconciliationState.UNEXPLAINED_DIFFERENCE,
        materiality=ReconciliationMateriality.DECISION_MATERIAL,
        deadline=None,
        resolution=ReconciliationResolution.OPERATOR_APPROVAL_REQUIRED,
    )
    case = build_testnet_reconciliation_case(
        scope=ReconciliationScope.STARTUP,
        run_id=content_identity("test-run/v1", {"n": 1}),
        evaluated_at=PREVIEWED_AT,
        processing_sequence=3,
        runtime_phase="OPERATING",
        safety_posture="NORMAL",
        stop_state=ReconciliationStopState.COMPLETE,
        sections={ReconciliationSectionKind.COMMANDS: (item,)},
    )

    assert case.environment == "testnet"
    assert case.requires_operator_choice is True
    assert case.unresolved_item_count >= 1
    assert len(case.sections) == len(ReconciliationSectionKind)
    assert {section.kind for section in case.sections} == set(ReconciliationSectionKind)
