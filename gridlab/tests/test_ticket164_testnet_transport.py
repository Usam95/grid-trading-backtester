from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.order_decisions import ExactOrderIntent
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.testnet_campaign_ingress import decode_campaign_private_frames
from gridlab.runtime.testnet import (
    BinanceTestnetAdapter,
    BinanceTestnetCredential,
    TestnetAccountMarker,
    TestnetAuthorizationError,
    TestnetGenerationLedger,
    TestnetPlanAuthorization,
    TestnetPlanConsequenceAuthorization,
    TestnetPlanPreview,
    decode_execution_report,
    decode_testnet_account_state,
    decode_testnet_my_trade,
    decode_testnet_order_response,
    managed_client_order_id,
    preview_plan,
)
from gridlab.runtime.testnet_private_api import (
    BinanceSpotTestnetRestApi,
    TestnetApiError as _TestnetApiError,
)
from gridlab.runtime.testnet_reconciliation import (
    UnknownSubmissionState,
    collect_rest_campaign_overlap,
    collect_rest_overlap_evidence,
    execution_coverage,
    merge_testnet_executions,
    resolve_ambiguous_submission,
)
from gridlab.runtime.testnet_signing import user_data_stream_subscribe_params
from gridlab.runtime.testnet_transport import (
    RecordedExchange,
    RecordedTestnetTransport,
    RecordedTestnetUserStreamTransport,
    RecordedTestnetWebSocketSession,
    TestnetHttpResponse,
    TestnetReadDeadlineExceeded,
    TestnetReadRetryPolicy as ReadRetryPolicy,
    TestnetStreamTransportError,
    TestnetTransportError,
    request_safe_get,
)
from gridlab.runtime.testnet_user_stream import (
    BinanceSpotTestnetUserDataStreamClient,
    TestnetUserDataFrame as PrivateFrame,
    TestnetUserDataStreamConfig as UserDataStreamConfig,
    TestnetUserStreamInterrupted as UserStreamInterrupted,
    TestnetUserDataStreamSupervisor as UserDataStreamSupervisor,
)
from gridlab.runtime.testnet_rules import discover_testnet_venue_rules
from gridlab.runtime.isolated import CommandIntentKind, ManagedCommandIntent
from gridlab.runtime.contracts import (
    testnet_managed_order_id_for_exact_intent as _testnet_managed_order_id_for_exact_intent,
)


UTC = timezone.utc
ACCOUNT_SCOPE = content_identity("ticket164-test-scope/v1", {"key": "fixture"})
GENERATION = "sha256:" + "a" * 64
BASE_TIME_MS = 1_780_000_000_000


def at(milliseconds: int = BASE_TIME_MS) -> DomainTime:
    return DomainTime(datetime.fromtimestamp(milliseconds / 1000, tz=UTC))


def test_authenticated_timestamp_rejection_notifies_the_clock_once() -> None:
    rejection = TestnetHttpResponse(400, {}, {"code": -1021}, '{"code":-1021}')
    transport = RecordedTestnetTransport([
        RecordedExchange("GET", "/api/v3/account", response=rejection),
    ])
    invalidations = []
    api = BinanceSpotTestnetRestApi(
        transport, BinanceTestnetCredential(api_key="fixture", api_secret="fixture", key_vault_version="v1"),
        clock=at, on_timestamp_rejected=lambda: invalidations.append(True),
    )
    with pytest.raises(_TestnetApiError) as error:
        api.account()
    assert error.value.error_code == -1021
    assert invalidations == [True]
    assert len(transport.calls) == 1


def exact(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def execution_report(**changes: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "e": "executionReport",
        "E": BASE_TIME_MS,
        "s": "BTCUSDT",
        "c": "glmanaged-order-1",
        "S": "BUY",
        "o": "LIMIT_MAKER",
        "f": "GTC",
        "q": "0.02000000",
        "p": "50000.00",
        "x": "TRADE",
        "X": "PARTIALLY_FILLED",
        "i": 123,
        "l": "0.01000000",
        "z": "0.01000000",
        "L": "50000.00",
        "n": "0.00001000",
        "N": "BNB",
        "T": BASE_TIME_MS,
        "t": 42,
        "I": 8001,
        "Z": "500.00000000",
        "Y": "500.00000000",
    }
    payload.update(changes)
    return payload


def rest_trade(**changes: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "symbol": "BTCUSDT",
        "id": 42,
        "orderId": 123,
        "orderListId": -1,
        "price": "50000.00",
        "qty": "0.01000000",
        "quoteQty": "500.00000000",
        "commission": "0.00001000",
        "commissionAsset": "BNB",
        "time": BASE_TIME_MS,
        "isBuyer": True,
        "isMaker": True,
        "isBestMatch": True,
    }
    payload.update(changes)
    return payload


def order_row(**changes: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "symbol": "BTCUSDT",
        "orderId": 123,
        "clientOrderId": "glmanaged-order-1",
        "status": "NEW",
        "origQty": "0.02000000",
        "executedQty": "0.00000000",
        "cummulativeQuoteQty": "0.00000000",
        "updateTime": BASE_TIME_MS,
    }
    payload.update(changes)
    return payload


def response(status: int, body: object, *, headers: dict[str, str] | None = None) -> TestnetHttpResponse:
    raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    return TestnetHttpResponse(status, headers or {}, body, raw)


def test_cancel_execution_report_uses_original_client_order_id() -> None:
    update, trade = decode_execution_report(
        execution_report(
            c="cancel-request-id",
            C="original-client-id",
            x="CANCELED",
            X="CANCELED",
            t=-1,
        ),
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 20),
        source_channel="recorded-user-stream",
    )
    assert (update.client_order_id, update.venue_order_id) == ("original-client-id", "123")
    assert trade is None


def test_execution_report_separates_status_and_trade_and_dedupes_rest_overlap() -> None:
    first_report = execution_report()
    first_raw = json.dumps({"subscriptionId": 7, "event": first_report}, separators=(",", ":"))
    order_update, stream_trade = decode_execution_report(
        {"subscriptionId": 7, "event": first_report},
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 20),
        source_channel="binance-testnet-user-data-websocket-api",
        source_payload=first_raw,
    )
    assert stream_trade is not None
    assert order_update.order_status == "PARTIALLY_FILLED"
    assert stream_trade.trade_id == 42
    assert stream_trade.managed_order_id is None
    assert stream_trade.execution_identity == content_identity(
        "binance-testnet-trade/v1",
        {
            "environment": "testnet",
            "account_scope_id": ACCOUNT_SCOPE,
            "generation_id": GENERATION,
            "symbol": "BTCUSDT",
            "trade_id": 42,
        },
    )
    assert stream_trade.source_event_identity == stream_trade.execution_identity
    assert stream_trade.commission_quantity.kind == "native_asset_quantity"
    assert stream_trade.last_base_quantity.kind == "native_asset_quantity"
    assert stream_trade.last_quote_quantity.kind == "native_asset_quantity"
    assert stream_trade.commission_asset == "BNB"

    rest_trade_fact = decode_testnet_my_trade(
        rest_trade(),
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 45),
        source_payload_sha256="sha256:" + "b" * 64,
    )
    assert rest_trade_fact.client_order_id is None
    assert rest_trade_fact.source_event_identity == stream_trade.source_event_identity
    assert rest_trade_fact.execution_identity == stream_trade.execution_identity
    assert len(merge_testnet_executions((stream_trade,), (rest_trade_fact,))) == 1

    later_report = execution_report(**{
        "E": BASE_TIME_MS + 100,
        "T": BASE_TIME_MS,
        "X": "FILLED",
        "z": "0.02000000",
        "Z": "1000.00000000",
    })
    later_update, later_trade = decode_execution_report(
        {"subscriptionId": 7, "event": later_report},
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 200),
        source_channel="binance-testnet-user-data-websocket-api-reconnected",
    )
    assert later_update.order_status == "FILLED"
    assert later_trade is not None
    assert later_trade.execution_identity == stream_trade.execution_identity
    assert later_trade.source_event_identity == stream_trade.source_event_identity


def test_testnet_credential_repr_redacts_api_key_and_secret() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-api-key-marker",
        api_secret="fixture-api-secret-marker",
        key_vault_version="version-7",
    )
    rendered = repr(credential)
    assert "environment='testnet'" in rendered
    assert "key_vault_version='version-7'" in rendered
    assert "<redacted>" in rendered
    assert "fixture-api-key-marker" not in rendered
    assert "fixture-api-secret-marker" not in rendered


def test_nontrade_zero_fee_and_missing_trade_facts_never_create_synthetic_fills() -> None:
    status_update, no_trade = decode_execution_report(
        execution_report(
            x="NEW",
            X="NEW",
            l="0.00000000",
            z="0.00000000",
            Z="0.00000000",
            L="0.00000000",
            Y="0.00000000",
            n="0",
            N=None,
            t=-1,
        ),
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(),
        source_channel="binance-testnet-user-data-websocket-api",
    )
    assert status_update.order_status == "NEW"
    assert no_trade is None

    _, sentinel_trade = decode_execution_report(
        execution_report(**{"t": -1}),
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 1),
        source_channel="binance-testnet-user-data-websocket-api",
    )
    assert sentinel_trade is None

    zero_fee_update, zero_fee_trade = decode_execution_report(
        execution_report(**{"t": 43, "I": 8002, "n": "0", "N": None}),
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 1),
        source_channel="binance-testnet-user-data-websocket-api",
    )
    assert zero_fee_update.execution_type == "TRADE"
    assert zero_fee_trade is not None
    assert zero_fee_trade.commission_quantity.decimal == 0
    assert zero_fee_trade.commission_asset is None

    missing_quote_update, missing_quote_trade = decode_execution_report(
        execution_report(**{"t": 44, "I": 8003, "Y": None}),
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 2),
        source_channel="binance-testnet-user-data-websocket-api",
    )
    assert missing_quote_trade is None
    coverage = execution_coverage(missing_quote_update, ())
    assert coverage.cumulative_ahead_of_trades is True
    assert coverage.accounted_base_quantity.decimal == 0
    assert coverage.accounted_quote_quantity.decimal == 0


@pytest.mark.parametrize("fee_asset", ["BTC", "BNB"])
def test_nonquote_commission_assets_are_preserved_as_native_quantities(fee_asset: str) -> None:
    _, execution = decode_execution_report(
        execution_report(**{"t": 45, "I": 8004, "n": "0.00001000", "N": fee_asset}),
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 3),
        source_channel="binance-testnet-user-data-websocket-api",
    )
    assert execution is not None
    assert execution.commission_quantity.kind == "native_asset_quantity"
    assert execution.commission_quantity.decimal == ExactDecimal.parse(
        "0.00001000", kind="native_asset_quantity"
    ).decimal
    assert execution.commission_asset == fee_asset


def test_rest_order_and_account_decoders_preserve_snapshot_boundaries() -> None:
    update = decode_testnet_order_response(
        order_row(),
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 1),
    )
    assert update.execution_type is None
    assert update.order_status == "NEW"
    assert update.cumulative_base_quantity.decimal == 0

    stream_account = decode_testnet_account_state(
        {
            "subscriptionId": 7,
            "event": {
                "e": "outboundAccountPosition",
                "E": BASE_TIME_MS,
                "u": BASE_TIME_MS - 1,
                "B": [{"a": "BTC", "f": "0.100", "l": "0.200"}],
            },
        },
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 2),
        source_channel="binance-testnet-user-data-outboundAccountPosition-partial",
    )
    rest_account = decode_testnet_account_state(
        {
            "updateTime": BASE_TIME_MS,
            "balances": [
                {"asset": "BTC", "free": "0.100", "locked": "0.200"},
                {"asset": "USDT", "free": "50.00", "locked": "0.00"},
            ],
        },
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 3),
        source_channel="binance-testnet-rest-account-snapshot",
    )
    assert stream_account.observation_kind == "changed_balances"
    assert len(stream_account.balances) == 1
    assert stream_account.balances[0].asset == "BTC"
    assert stream_account.balances[0].free.kind == "native_asset_quantity"
    assert stream_account.source_channel == (
        "binance-testnet-user-data-outboundAccountPosition-partial"
    )
    assert stream_account.received_time == at(BASE_TIME_MS + 2)
    assert rest_account.observation_kind == "account_snapshot"
    assert len(rest_account.balances) == 2


def test_identical_rest_account_repoll_gets_fresh_identity_without_changing_payload_identity() -> None:
    payload = {
        "updateTime": BASE_TIME_MS,
        "balances": [
            {"asset": "BTC", "free": "0.100", "locked": "0.200"},
            {"asset": "USDT", "free": "50.00", "locked": "0.00"},
        ],
    }
    raw_payload = json.dumps(payload, separators=(",", ":"))

    first = decode_testnet_account_state(
        payload,
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 3),
        source_channel="binance-testnet-rest-account-snapshot",
        source_payload=raw_payload,
    )
    same_observation = decode_testnet_account_state(
        payload,
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 3),
        source_channel="binance-testnet-rest-account-snapshot",
        source_payload=raw_payload,
    )
    repoll = decode_testnet_account_state(
        payload,
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        received_at=at(BASE_TIME_MS + 3_000),
        source_channel="binance-testnet-rest-account-snapshot",
        source_payload=raw_payload,
    )

    assert first.source_event_identity == same_observation.source_event_identity
    assert first.source_event_identity != repoll.source_event_identity
    assert first.state_identity == same_observation.state_identity
    assert first.state_identity != repoll.state_identity
    assert first.source_payload_sha256 == repoll.source_payload_sha256
    assert first.exchange_update_time == repoll.exchange_update_time
    assert first.balances == repoll.balances


def test_public_discovery_preserves_exchange_responses_and_normalizes_rules() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    exchange_info = {
        "timezone": "UTC",
        "serverTime": BASE_TIME_MS,
        "symbols": [
            {
                "symbol": "BTCUSDT",
                "status": "TRADING",
                "isSpotTradingAllowed": True,
                "permissions": ["SPOT"],
                "orderTypes": ["LIMIT", "LIMIT_MAKER"],
                "filters": [
                    {
                        "filterType": "PRICE_FILTER",
                        "minPrice": "0.01",
                        "maxPrice": "0.00",
                        "tickSize": "0.01",
                    },
                    {
                        "filterType": "LOT_SIZE",
                        "minQty": "0.001",
                        "maxQty": "0.000",
                        "stepSize": "0.001",
                    },
                    {"filterType": "MIN_NOTIONAL", "minNotional": "10.00"},
                ],
            }
        ],
    }
    transport = RecordedTestnetTransport(
        [
            RecordedExchange("GET", "/api/v3/time", response=response(200, {"serverTime": BASE_TIME_MS})),
            RecordedExchange(
                "GET",
                "/api/v3/exchangeInfo",
                response=response(200, exchange_info),
            ),
        ]
    )
    api = BinanceSpotTestnetRestApi(
        transport,
        credential,
        clock=lambda: at(BASE_TIME_MS + 20),
        sleep=lambda _: None,
    )

    evidence = discover_testnet_venue_rules(
        api,
        symbol="BTCUSDT",
        source=EventSource("binance-spot-testnet", "BTCUSDT:exchangeInfo"),
    )

    assert evidence.server_time_ms == BASE_TIME_MS
    assert evidence.symbols == ("BTCUSDT",)
    assert evidence.venue_rules.environment == "testnet"
    assert evidence.venue_rules.observed_at == at(BASE_TIME_MS + 20)
    assert evidence.venue_rules.tick_size == exact("0.01", "price_increment")
    assert evidence.venue_rules.minimum_notional == exact("10.00", "quote_quantity")
    assert evidence.server_time_response.raw_payload == '{"serverTime":1780000000000}'
    assert '"filterType":"PRICE_FILTER"' in evidence.exchange_info_response.raw_payload
    assert transport.calls == [
        ("GET", "/api/v3/time", ""),
        ("GET", "/api/v3/exchangeInfo", "symbol=BTCUSDT"),
    ]


def test_safe_reads_retry_but_ambiguous_placement_is_never_retried() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )

    class CapturingTransport(RecordedTestnetTransport):
        def __init__(self, exchanges):
            super().__init__(exchanges)
            self.api_keys: list[str | None] = []

        def request(self, method, path, *, query="", api_key=None, timeout_seconds=10.0):
            self.api_keys.append(api_key)
            return super().request(
                method,
                path,
                query=query,
                api_key=api_key,
                timeout_seconds=timeout_seconds,
            )

    reads = CapturingTransport(
        [
            RecordedExchange(
                "GET",
                "/api/v3/time",
                response=response(429, {"code": -1003}, headers={"Retry-After": "0"}),
            ),
            RecordedExchange("GET", "/api/v3/time", response=response(200, {"serverTime": BASE_TIME_MS})),
        ]
    )
    api = BinanceSpotTestnetRestApi(
        reads,
        credential,
        retry_policy=ReadRetryPolicy(
            max_attempts=2,
            attempt_timeout_seconds=0.5,
            total_deadline_seconds=2.0,
            initial_backoff_seconds=0.01,
            max_backoff_seconds=0.1,
        ),
        clock=lambda: at(),
        sleep=lambda _: None,
    )
    time_evidence = api.server_time()
    assert time_evidence.raw_payload == '{"serverTime":1780000000000}'
    assert reads.calls == [
        ("GET", "/api/v3/time", ""),
        ("GET", "/api/v3/time", ""),
    ]
    assert reads.api_keys == [None, None]

    # A single placement transport error remains ambiguous and has one POST.
    signed = CapturingTransport(
        [
            RecordedExchange(
                "POST",
                "/api/v3/order",
                error=TestnetTransportError("connection timed out"),
            )
        ]
    )
    now = at()
    rules = VenueRuleEvidence(
        schema_version="venue-rules/v1",
        source=EventSource("testnet-fixture", "BTCUSDT:rules"),
        observed_at=now,
        environment="testnet",
        tick_size=exact("0.01", "price_increment"),
        step_size=exact("0.001", "quantity_increment"),
        minimum_price=exact("0.01", "price"),
        maximum_price=None,
        minimum_quantity=exact("0.001", "base_quantity"),
        maximum_quantity=None,
        minimum_notional=exact("10", "quote_quantity"),
        maximum_notional=None,
        symbol_status="TRADING",
        spot_trading_allowed=True,
        limit_maker_supported=True,
    )
    generation = TestnetGenerationLedger(credential).establish(
        TestnetAccountMarker(
            schema_version="testnet-account-marker/v1",
            account_type="SPOT",
            update_time_ms=BASE_TIME_MS,
            known_order_ids=(),
            balances_digest="fixture-digest",
        ),
        at=now,
    )
    intent = ManagedCommandIntent(
        schema_version="runtime-command-intent/v1",
        environment="testnet",
        command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
        causation_id="fixture-causation",
        correlation_id="fixture-correlation",
        active_epoch_id="fixture-epoch",
        proposed_epoch_id=None,
        managed_order_id=content_identity("ticket164-managed-order/v1", {"n": 1}),
        side="BUY",
        quantity=exact("0.010", "base_quantity"),
        price=exact("20000.00", "price"),
        order_style="MAKER",
    )
    preview = preview_plan(
        epoch_id="fixture-epoch",
        symbol="BTCUSDT",
        generation_id=generation.generation_id,
        rules=rules,
        rungs=(intent,),
        previewed_at=now,
        expires_at=DomainTime(now.value.replace(year=now.value.year + 1)),
    )
    authorization = TestnetPlanAuthorization.authorize(
        preview,
        operator_id="fixture-operator",
        confirmed_at=now,
        expires_at=DomainTime(now.value.replace(year=now.value.year + 1)),
    )
    adapter = BinanceTestnetAdapter(
        transport=signed,
        credential=credential,
        symbol="BTCUSDT",
        rules=rules,
        generation=generation,
        authorization=authorization,
    )
    result = adapter.dispatch(intent, attempt_number=1, dispatched_at=now)
    assert result.transmitted is True
    assert result.ingress_item is None
    assert signed.calls[0][0:2] == ("POST", "/api/v3/order")
    assert len(signed.calls) == 1


def test_preview_authorization_binds_exact_order_terms_and_roundtrips() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    now = at()
    rules = VenueRuleEvidence(
        schema_version="venue-rules/v1",
        source=EventSource("testnet-fixture", "BTCUSDT:rules"),
        observed_at=now,
        environment="testnet",
        tick_size=exact("0.01", "price_increment"),
        step_size=exact("0.001", "quantity_increment"),
        minimum_price=exact("0.01", "price"),
        maximum_price=None,
        minimum_quantity=exact("0.001", "base_quantity"),
        maximum_quantity=None,
        minimum_notional=exact("10", "quote_quantity"),
        maximum_notional=None,
        symbol_status="TRADING",
        spot_trading_allowed=True,
        limit_maker_supported=True,
    )
    generation = TestnetGenerationLedger(credential).establish(
        TestnetAccountMarker(
            schema_version="testnet-account-marker/v1",
            account_type="SPOT",
            update_time_ms=BASE_TIME_MS,
            known_order_ids=(),
            balances_digest="fixture-digest",
        ),
        at=now,
    )
    run_id = content_identity("ticket164-plan-run/v1", 1)
    allocation_id = content_identity("ticket164-plan-allocation/v1", 1)
    configuration_id = content_identity("ticket164-plan-configuration/v1", 1)
    risk_limits_identity = content_identity("testnet-run-limits/v1", {"orders": 1})

    def make_v3_intent(
        *,
        side: str = "BUY",
        quantity: str = "0.010",
        price: str = "20000.00",
        role: str | None = None,
        strategy_rung: int = 1,
        rung_id: str | None = None,
        paired_rung_id: str | None = None,
        cause_id: str | None = None,
        origin_order_id: str | None = None,
        paired_obligation_id: str | None = None,
    ) -> ManagedCommandIntent:
        strategy_intent_id = content_identity(
            "ticket164-strategy-intent/v1", {"rung": strategy_rung}
        )
        price_value = exact(price, "price")
        quantity_value = exact(quantity, "base_quantity")
        order_terms = ExactOrderIntent(
            schema_version="exact-order-intent/v1",
            strategy_intent_id=strategy_intent_id,
            run_id=run_id,
            allocation_id=allocation_id,
            epoch_id="fixture-epoch",
            rung_id=rung_id or f"rung:{strategy_rung}",
            paired_rung_id=paired_rung_id or f"rung:{strategy_rung + 1}",
            role=role or ("initial_buy" if side == "BUY" else "initial_sell"),
            side=side,
            price=price_value,
            paired_price=exact("21000.00", "price"),
            base_quantity=quantity_value,
            fixed_quote_principal=exact(
                format(price_value.decimal * quantity_value.decimal, "f"),
                "quote_quantity",
            ),
            fee_asset=None,
            fee_quantity=None,
            net_base_quantity=None,
            venue_rules_id=rules.evidence_id,
            fee_policy_id=content_identity("ticket164-fee-policy/v1", 1),
            cause_id=cause_id
            or content_identity("ticket164-cause/v1", {"rung": strategy_rung}),
            origin_order_id=origin_order_id,
            paired_obligation_id=(
                paired_obligation_id
                or (
                    content_identity("ticket164-paired-obligation/v1", origin_order_id)
                    if role in {"paired_sell", "replacement_buy"}
                    else None
                )
            ),
        )
        return ManagedCommandIntent(
            schema_version="runtime-command-intent/v3",
            environment="testnet",
            command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
            causation_id=order_terms.cause_id,
            correlation_id=content_identity("ticket164-correlation/v1", strategy_rung),
            active_epoch_id=order_terms.epoch_id,
            proposed_epoch_id=None,
            managed_order_id=_testnet_managed_order_id_for_exact_intent(order_terms),
            side=side,
            quantity=quantity_value,
            price=price_value,
            order_style="LIMIT",
            strategy_intent_id=strategy_intent_id,
            online_order_intent=None,
            exact_order_intent=order_terms,
        )

    intent = make_v3_intent()
    expires_at = DomainTime(now.value.replace(year=now.value.year + 1))
    preview = preview_plan(
        epoch_id="fixture-epoch",
        symbol="BTCUSDT",
        generation_id=generation.generation_id,
        rules=rules,
        rungs=(intent,),
        previewed_at=now,
        expires_at=expires_at,
        run_id=run_id,
        allocation_id=allocation_id,
        configuration_id=configuration_id,
        risk_limits_identity=risk_limits_identity,
    )
    authorization = TestnetPlanAuthorization.authorize(
        preview,
        operator_id="fixture-operator",
        confirmed_at=now,
        expires_at=expires_at,
    )

    assert preview.intent_fingerprint.startswith("sha256:")
    assert preview.order_intents[0].side == "BUY"
    assert preview.order_intents[0].quantity == exact("0.010", "base_quantity")
    assert preview.order_intents[0].price == exact("20000.00", "price")
    assert preview.order_intents[0].notional == exact("200.00000", "quote_quantity")
    assert preview.order_intents[0].order_type == "LIMIT_MAKER"
    assert preview.order_intents[0].time_in_force is None
    assert preview.order_intents[0].command_schema_version == "runtime-command-intent/v3"
    assert preview.order_intents[0].aggressive_allowed is False
    assert preview.run_id == run_id
    assert preview.allocation_id == allocation_id
    assert preview.configuration_id == configuration_id
    assert preview.risk_limits_identity == risk_limits_identity
    assert dict(preview.order_intents[0].wire_parameters)["side"] == "BUY"
    restored_preview = TestnetPlanPreview.from_payload(preview.to_payload())
    restored_authorization = TestnetPlanAuthorization.from_payload(authorization.to_payload())
    assert restored_preview == preview
    assert restored_preview.preview_digest == preview.preview_digest
    assert restored_authorization == authorization
    tampered_authorization = authorization.to_payload()
    tampered_authorization["operator_id"] = "different-operator"
    with pytest.raises(ValueError, match="authorization ID"):
        TestnetPlanAuthorization.from_payload(tampered_authorization)
    assert authorization.covers_intent(
        intent,
        symbol="BTCUSDT",
        generation_id=generation.generation_id,
        rules=rules,
        aggressive_allowed=False,
        at=now,
        run_id=run_id,
        allocation_id=allocation_id,
        configuration_id=configuration_id,
        risk_limits_identity=risk_limits_identity,
    )
    just_before_expiry = DomainTime(expires_at.value - timedelta(microseconds=1))
    assert authorization.covers(
        epoch_id=preview.epoch_id,
        generation_id=generation.generation_id,
        at=just_before_expiry,
    )
    assert not authorization.covers(
        epoch_id=preview.epoch_id,
        generation_id=generation.generation_id,
        at=expires_at,
    )
    assert not authorization.covers_intent(
        intent,
        symbol="BTCUSDT",
        generation_id=generation.generation_id,
        rules=rules,
        aggressive_allowed=False,
        at=expires_at,
        run_id=run_id,
        allocation_id=allocation_id,
        configuration_id=configuration_id,
        risk_limits_identity=risk_limits_identity,
    )

    changed_terms = (
        make_v3_intent(side="SELL"),
        make_v3_intent(quantity="0.011"),
        make_v3_intent(price="20001.00"),
    )
    for changed in changed_terms:
        assert not authorization.covers_intent(
            changed,
            symbol="BTCUSDT",
            generation_id=generation.generation_id,
            rules=rules,
            aggressive_allowed=False,
            at=now,
            run_id=run_id,
            allocation_id=allocation_id,
            configuration_id=configuration_id,
            risk_limits_identity=risk_limits_identity,
        )

    changed_type = ManagedCommandIntent(
        schema_version="runtime-command-intent/v1",
        environment="testnet",
        command_kind=CommandIntentKind.PLACE_RUNG_ORDER,
        causation_id="fixture-causation",
        correlation_id="fixture-correlation",
        active_epoch_id="fixture-epoch",
        proposed_epoch_id=None,
        managed_order_id=intent.managed_order_id,
        side="BUY",
        quantity=intent.quantity,
        price=intent.price,
        order_style="AGGRESSIVE",
    )
    assert not authorization.covers_intent(
        changed_type,
        symbol="BTCUSDT",
        generation_id=generation.generation_id,
        rules=rules,
        aggressive_allowed=True,
        at=now,
    )

    signed = RecordedTestnetTransport(
        [
            RecordedExchange(
                "POST", "/api/v3/order",
                response=response(200, {
                    "status": "NEW",
                    "clientOrderId": managed_client_order_id(intent),
                    "orderId": 123,
                }),
            )
        ]
    )
    adapter = BinanceTestnetAdapter(
        transport=signed,
        credential=credential,
        symbol="BTCUSDT",
        rules=rules,
        generation=generation,
        authorization=authorization,
        aggressive_allowed=False,
    )
    for changed in changed_terms:
        with pytest.raises(TestnetAuthorizationError):
            adapter.dispatch(changed, attempt_number=1, dispatched_at=now)
    assert signed.calls == []

    aggressive_adapter = BinanceTestnetAdapter(
        transport=signed,
        credential=credential,
        symbol="BTCUSDT",
        rules=rules,
        generation=generation,
        authorization=authorization,
        aggressive_allowed=True,
    )
    with pytest.raises(TestnetAuthorizationError):
        aggressive_adapter.dispatch(intent, attempt_number=1, dispatched_at=now)
    with pytest.raises(TestnetAuthorizationError):
        aggressive_adapter.dispatch(changed_type, attempt_number=1, dispatched_at=now)
    assert signed.calls == []

    accepted = adapter.dispatch(intent, attempt_number=1, dispatched_at=now)
    assert accepted.transmitted is True
    assert accepted.ingress_item is not None
    request_params = parse_qs(signed.calls[0][2])
    assert request_params["side"] == ["BUY"]
    assert request_params["type"] == ["LIMIT_MAKER"]
    assert "timeInForce" not in request_params

    short_authorization = TestnetPlanAuthorization.authorize(
        preview,
        operator_id="fixture-operator",
        confirmed_at=now,
        expires_at=DomainTime(now.value + timedelta(seconds=1)),
    )
    cancel_intent = ManagedCommandIntent(
        schema_version="runtime-command-intent/v1",
        environment="testnet",
        command_kind=CommandIntentKind.CANCEL_MANAGED_ORDER,
        causation_id="fixture-stop-causation",
        correlation_id="fixture-stop-correlation",
        active_epoch_id="previous-epoch",
        proposed_epoch_id=None,
        managed_order_id=intent.managed_order_id,
        side="BUY",
        quantity=intent.quantity,
        price=None,
        order_style="CANCEL",
    )
    cancel_transport = RecordedTestnetTransport(
        [
            RecordedExchange(
                "DELETE",
                "/api/v3/order",
                response=response(200, {
                    "status": "CANCELED",
                    "orderId": 123,
                    "origClientOrderId": managed_client_order_id(cancel_intent),
                    "clientOrderId": "cancel-request-id",
                }),
            )
        ]
    )
    expired_adapter = BinanceTestnetAdapter(
        transport=cancel_transport,
        credential=credential,
        symbol="BTCUSDT",
        rules=rules,
        generation=generation,
        authorization=short_authorization,
    )
    after_expiry = DomainTime(now.value + timedelta(seconds=2))
    with pytest.raises(TestnetAuthorizationError):
        expired_adapter.dispatch(intent, attempt_number=1, dispatched_at=after_expiry)
    cancelled = expired_adapter.dispatch(
        cancel_intent,
        attempt_number=1,
        dispatched_at=after_expiry,
    )
    assert cancelled.ingress_item is not None
    assert cancel_transport.calls[0][0:2] == ("DELETE", "/api/v3/order")

    limits_changed_preview = preview_plan(
        epoch_id="fixture-epoch",
        symbol="BTCUSDT",
        generation_id=generation.generation_id,
        rules=rules,
        rungs=(intent,),
        previewed_at=now,
        expires_at=expires_at,
        run_id=run_id,
        allocation_id=allocation_id,
        configuration_id=configuration_id,
        risk_limits_identity=content_identity("testnet-run-limits/v1", {"orders": 2}),
    )
    assert limits_changed_preview.intent_fingerprint != preview.intent_fingerprint
    assert limits_changed_preview.preview_digest != preview.preview_digest

    source_execution = decode_testnet_my_trade(
        rest_trade(),
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=generation.generation_id,
        received_at=now,
        source_payload_sha256="sha256:" + "d" * 64,
    )
    assert source_execution.managed_order_id is None
    bound_source_execution = replace(
        source_execution,
        managed_order_id=intent.managed_order_id,
    )
    fill_cause_id = content_identity(
        "ticket164-fill-cause/v1",
        {"execution_identity": source_execution.execution_identity},
    )
    follow_on_intent = make_v3_intent(
        side="SELL",
        price="21000.00",
        role="paired_sell",
        strategy_rung=2,
        rung_id="rung:2",
        paired_rung_id="rung:1",
        cause_id=fill_cause_id,
        origin_order_id=intent.managed_order_id,
    )
    issued_at = DomainTime(now.value + timedelta(milliseconds=5))
    with pytest.raises(TestnetAuthorizationError):
        TestnetPlanConsequenceAuthorization.issue(
            authorization,
            follow_on_intent,
            source_execution=source_execution,
            symbol="BTCUSDT",
            rules=rules,
            aggressive_allowed=False,
            issued_at=issued_at,
        )
    consequence = TestnetPlanConsequenceAuthorization.issue(
        authorization,
        follow_on_intent,
        source_execution=bound_source_execution,
        symbol="BTCUSDT",
        rules=rules,
        aggressive_allowed=False,
        issued_at=issued_at,
    )
    assert consequence.original_authorization_id == authorization.authorization_id
    assert consequence.original_preview_digest == preview.preview_digest
    assert consequence.source_execution_identity == source_execution.execution_identity
    assert consequence.source_managed_order_id == intent.managed_order_id
    assert consequence.source_trade_id == source_execution.trade_id
    assert consequence.expires_at == authorization.expires_at
    restored_consequence = TestnetPlanConsequenceAuthorization.from_payload(
        consequence.to_payload()
    )
    assert restored_consequence == consequence
    assert authorization.covers_intent(
        follow_on_intent,
        symbol="BTCUSDT",
        generation_id=generation.generation_id,
        rules=rules,
        aggressive_allowed=False,
        at=issued_at,
        run_id=run_id,
        allocation_id=allocation_id,
        configuration_id=configuration_id,
        risk_limits_identity=risk_limits_identity,
        consequence_authorization=restored_consequence,
    )
    tampered_consequence = consequence.to_payload()
    tampered_consequence["source_execution_identity"] = content_identity(
        "ticket164-fake-execution/v1", 1
    )
    with pytest.raises(ValueError, match="proof ID"):
        TestnetPlanConsequenceAuthorization.from_payload(tampered_consequence)

    follow_on_transport = RecordedTestnetTransport(
        [
            RecordedExchange(
                "POST", "/api/v3/order",
                response=response(200, {
                    "status": "NEW",
                    "clientOrderId": managed_client_order_id(follow_on_intent),
                    "orderId": 124,
                }),
            )
        ]
    )
    follow_on_adapter = BinanceTestnetAdapter(
        transport=follow_on_transport,
        credential=credential,
        symbol="BTCUSDT",
        rules=rules,
        generation=generation,
        authorization=authorization,
    )
    with pytest.raises(TestnetAuthorizationError):
        follow_on_adapter.dispatch(
            follow_on_intent,
            attempt_number=1,
            dispatched_at=issued_at,
        )
    changed_pair_intent = make_v3_intent(
        side="SELL",
        price="21000.00",
        role="paired_sell",
        strategy_rung=2,
        rung_id="rung:2",
        paired_rung_id="rung:3",
        cause_id=fill_cause_id,
        origin_order_id=intent.managed_order_id,
    )
    with pytest.raises(TestnetAuthorizationError):
        follow_on_adapter.dispatch(
            changed_pair_intent,
            attempt_number=1,
            dispatched_at=issued_at,
            follow_on_authorization=restored_consequence,
        )
    assert follow_on_transport.calls == []
    accepted_consequence = follow_on_adapter.dispatch(
        follow_on_intent,
        attempt_number=1,
        dispatched_at=issued_at,
        follow_on_authorization=restored_consequence,
    )
    assert accepted_consequence.ingress_item is not None
    assert len(follow_on_transport.calls) == 1

    short_consequence_authorization = TestnetPlanAuthorization.authorize(
        preview,
        operator_id="fixture-operator",
        confirmed_at=now,
        expires_at=DomainTime(now.value + timedelta(seconds=2)),
    )
    short_consequence = TestnetPlanConsequenceAuthorization.issue(
        short_consequence_authorization,
        follow_on_intent,
        source_execution=bound_source_execution,
        symbol="BTCUSDT",
        rules=rules,
        aggressive_allowed=False,
        issued_at=issued_at,
    )
    assert short_consequence.expires_at == short_consequence_authorization.expires_at
    expired_follow_on_transport = RecordedTestnetTransport([])
    expired_follow_on_adapter = BinanceTestnetAdapter(
        transport=expired_follow_on_transport,
        credential=credential,
        symbol="BTCUSDT",
        rules=rules,
        generation=generation,
        authorization=short_consequence_authorization,
    )
    with pytest.raises(TestnetAuthorizationError):
        expired_follow_on_adapter.dispatch(
            follow_on_intent,
            attempt_number=1,
            dispatched_at=DomainTime(now.value + timedelta(seconds=3)),
            follow_on_authorization=short_consequence,
        )
    assert expired_follow_on_transport.calls == []


def test_one_not_found_does_not_resolve_ambiguous_order_and_rest_overlap_is_inclusive() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    not_found = response(400, {"code": -2013, "msg": "Order does not exist."})
    order_payload = order_row()
    api_transport = RecordedTestnetTransport(
        [
            RecordedExchange("GET", "/api/v3/order", response=not_found),
            RecordedExchange("GET", "/api/v3/order", response=response(200, order_payload)),
            RecordedExchange("GET", "/api/v3/myTrades", response=response(200, [])),
            RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [order_payload])),
            RecordedExchange("GET", "/api/v3/myTrades", response=response(200, [rest_trade()])),
            RecordedExchange(
                "GET",
                "/api/v3/account",
                response=response(
                    200,
                    {
                        "updateTime": BASE_TIME_MS,
                        "balances": [{"asset": "BTC", "free": "0.10", "locked": "0.20"}],
                    },
                ),
            ),
        ]
    )
    api = BinanceSpotTestnetRestApi(
        api_transport,
        credential,
        clock=lambda: at(),
        sleep=lambda _: None,
    )
    resolution = resolve_ambiguous_submission(
        api,
        symbol="BTCUSDT",
        client_order_id="glmanaged-order-1",
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        max_queries=2,
        sleep=lambda _: None,
        received_at=lambda: at(BASE_TIME_MS + 1),
    )
    assert resolution.query_attempts == 2
    assert resolution.state is UnknownSubmissionState.ORDER_FOUND
    assert resolution.order_update is not None
    assert resolution.order_update.execution_type is None
    assert api_transport.calls[:3] == [
        ("GET", "/api/v3/order", api_transport.calls[0][2]),
        ("GET", "/api/v3/order", api_transport.calls[1][2]),
        ("GET", "/api/v3/myTrades", api_transport.calls[2][2]),
    ]

    overlap = collect_rest_overlap_evidence(
        api,
        symbol="BTCUSDT",
        last_observed_trade_id=42,
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
    )
    trade_query = parse_qs(api_transport.calls[4][2])
    assert trade_query["fromId"] == ["42"]
    assert overlap.requested_from_trade_id == 42
    assert overlap.trade_history_complete is True
    assert overlap.account_state.observation_kind == "account_snapshot"
    assert overlap.executions[0].client_order_id is None

    one_not_found_transport = RecordedTestnetTransport(
        [RecordedExchange("GET", "/api/v3/order", response=not_found)]
    )
    one_not_found_api = BinanceSpotTestnetRestApi(
        one_not_found_transport,
        credential,
        clock=lambda: at(),
        sleep=lambda _: None,
    )
    unresolved = resolve_ambiguous_submission(
        one_not_found_api,
        symbol="BTCUSDT",
        client_order_id="glmanaged-order-1",
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        max_queries=1,
        sleep=lambda _: None,
    )
    assert unresolved.state is UnknownSubmissionState.UNRESOLVED
    assert len(one_not_found_transport.calls) == 1
    assert all(call[0] == "GET" for call in one_not_found_transport.calls)


def test_ambiguous_order_resolution_retains_order_and_bounded_trade_page_evidence() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    order_payload = order_row()
    transport = RecordedTestnetTransport(
        [
            RecordedExchange("GET", "/api/v3/order", response=response(200, order_payload)),
            RecordedExchange(
                "GET",
                "/api/v3/myTrades",
                response=response(200, [rest_trade(**{"id": 42})]),
            ),
            RecordedExchange(
                "GET",
                "/api/v3/myTrades",
                response=response(200, [rest_trade(**{"id": 43})]),
            ),
        ]
    )
    api = BinanceSpotTestnetRestApi(
        transport,
        credential,
        clock=lambda: at(),
        sleep=lambda _: None,
    )
    resolution = resolve_ambiguous_submission(
        api,
        symbol="BTCUSDT",
        client_order_id="glmanaged-order-1",
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        max_queries=1,
        max_trade_pages=2,
        trade_page_size=1,
        received_at=lambda: at(BASE_TIME_MS + 5),
    )
    assert resolution.state is UnknownSubmissionState.ORDER_FOUND
    assert resolution.order_evidence is not None
    assert resolution.order_evidence.raw_payload == json.dumps(
        order_payload, separators=(",", ":")
    )
    assert len(resolution.trade_evidence_pages) == 2
    assert [item.trade_id for item in resolution.executions] == [42, 43]
    assert resolution.trade_history_complete is False
    assert parse_qs(transport.calls[1][2])["orderId"] == ["123"]
    assert parse_qs(transport.calls[2][2])["fromId"] == ["43"]


def test_signed_user_stream_subscription_reconnects_only_after_rest_overlap() -> None:
    first_id = "sub-1"
    second_id = "sub-2"
    first_session = RecordedTestnetWebSocketSession(
        [
            json.dumps({"id": first_id, "status": 200, "result": {"subscriptionId": 1}}),
            json.dumps({"subscriptionId": 1, "event": execution_report(**{"t": 51, "I": 9001})}),
        ]
    )
    second_session = RecordedTestnetWebSocketSession(
        [
            json.dumps({"id": second_id, "status": 200, "result": {"subscriptionId": 2}}),
            json.dumps({"subscriptionId": 2, "event": execution_report(**{"t": 52, "I": 9002})}),
        ]
    )
    transport = RecordedTestnetUserStreamTransport([first_session, second_session])
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    overlap_transport = RecordedTestnetTransport(
        [
            RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [])),
            RecordedExchange(
                "GET",
                "/api/v3/myTrades",
                response=response(200, [rest_trade(**{"id": 51})]),
            ),
            RecordedExchange(
                "GET",
                "/api/v3/account",
                response=response(
                    200,
                    {
                        "updateTime": BASE_TIME_MS,
                        "balances": [{"asset": "BTC", "free": "0.10", "locked": "0.00"}],
                    },
                ),
            ),
        ]
    )
    overlap_api = BinanceSpotTestnetRestApi(
        overlap_transport,
        credential,
        clock=lambda: at(BASE_TIME_MS + 10),
        sleep=lambda _: None,
    )
    request_ids = iter((first_id, second_id))
    client = BinanceSpotTestnetUserDataStreamClient(
        transport,
        credential,
        config=UserDataStreamConfig(receive_poll_seconds=0.1),
        clock=lambda: at(),
        request_id=lambda: next(request_ids),
    )
    callbacks: list[object] = []

    def reconcile_after_gap(received_at: DomainTime | None) -> bool:
        overlap = collect_rest_overlap_evidence(
            overlap_api,
            symbol="BTCUSDT",
            last_observed_trade_id=51,
            account_scope_id=ACCOUNT_SCOPE,
            generation_id=GENERATION,
        )
        callbacks.append(("rest-overlap", received_at, overlap))
        return overlap.trade_history_complete

    supervisor = UserDataStreamSupervisor(
        client,
        max_reconnects=1,
        reconnect_initial_seconds=0.01,
        reconnect_max_seconds=0.1,
        on_gap=lambda received_at: callbacks.append(("gap", received_at)),
        reconcile_overlap=reconcile_after_gap,
        sleep=lambda _: None,
    )
    iterator = supervisor.frames()
    first = next(iterator)
    assert first.event["e"] == "executionReport"
    second = next(iterator)
    assert callbacks[0][0] == "gap"
    assert callbacks[1][0] == "rest-overlap"
    overlap = callbacks[1][2]
    assert overlap.requested_from_trade_id == 51
    assert overlap.executions[0].trade_id == 51
    assert overlap.executions[0].client_order_id is None
    assert overlap.account_state.observation_kind == "account_snapshot"
    assert overlap.trade_history_complete is True
    assert overlap_transport.calls[1][2].find("fromId=51") >= 0
    assert second.event["t"] == 52
    assert supervisor.gap_open is False
    assert len(transport.calls) == 2
    with pytest.raises(UserStreamInterrupted):
        next(iterator)
    assert callbacks[2][0] == "gap"
    assert supervisor.gap_open is True

    first_request = json.loads(first_session.sent[0])
    assert first_request["method"] == "userDataStream.subscribe.signature"
    assert first_request["params"]["apiKey"] == credential.api_key
    assert first_request["params"]["signature"]
    iterator.close()

    params = user_data_stream_subscribe_params(
        api_key="fixture-key",
        secret="fixture-secret",
        timestamp_ms=BASE_TIME_MS,
    )
    assert params["recvWindow"] == 5000


@pytest.mark.parametrize("eth_cursor", [42, 41])
def test_campaign_overlap_reads_each_symbol_then_one_account_snapshot(eth_cursor: int) -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key", api_secret="fixture-secret", key_vault_version="campaign-fixture",
    )
    account_payload = {
        "updateTime": BASE_TIME_MS,
        "balances": [{"asset": "USDT", "free": "120", "locked": "24"}],
    }
    transport = RecordedTestnetTransport([
        RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [])),
        RecordedExchange(
            "GET", "/api/v3/myTrades",
            response=response(200, [rest_trade(symbol="BTCUSDT", id=42)]),
        ),
        RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [])),
        RecordedExchange(
            "GET", "/api/v3/myTrades",
            response=response(200, [rest_trade(symbol="ETHUSDT", id=42)]),
        ),
        RecordedExchange("GET", "/api/v3/account", response=response(200, account_payload)),
    ])
    api = BinanceSpotTestnetRestApi(transport, credential, clock=lambda: at(), sleep=lambda _: None)

    evidence = collect_rest_campaign_overlap(
        api,
        symbol_cursors={"ETHUSDT": eth_cursor, "BTCUSDT": 42},
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
    )

    assert [item.symbol for item in evidence.symbols] == ["BTCUSDT", "ETHUSDT"]
    assert evidence.complete is (eth_cursor == 42)
    identities = {
        item.executions[0].execution_identity
        for item in evidence.symbols
    }
    assert len(identities) == 2  # Each venue symbol may reuse the same numeric trade ID.
    assert [path for _, path, _ in transport.calls] == [
        "/api/v3/openOrders", "/api/v3/myTrades",
        "/api/v3/openOrders", "/api/v3/myTrades", "/api/v3/account",
    ]
    assert parse_qs(transport.calls[1][2])["fromId"] == ["42"]
    assert parse_qs(transport.calls[3][2])["fromId"] == [str(eth_cursor)]
    assert evidence.account_state.balances[0].locked.decimal == 24


def test_campaign_private_stream_routes_interleaved_symbols_without_merging_trade_ids() -> None:
    events = [
        execution_report(s="ETHUSDT", c="owned-eth", N="ETH"),
        execution_report(s="BTCUSDT", c="owned-btc", N="BTC"),
        {"e": "outboundAccountPosition", "E": BASE_TIME_MS, "u": BASE_TIME_MS,
         "B": [{"a": "USDT", "f": "120", "l": "24"}]},
        {"e": "balanceUpdate", "E": BASE_TIME_MS, "a": "USDT", "d": "1"},
    ]
    frames = (
        PrivateFrame(
            raw_payload=json.dumps({"event": event}),
            message={"event": event},
            event=event,
            subscription_id=1,
            received_at=at(),
        )
        for event in events
    )
    eth, btc, balances, delta = decode_campaign_private_frames(
        frames, account_scope_id=ACCOUNT_SCOPE, generation_id=GENERATION,
    )

    assert eth.execution is not None and btc.execution is not None
    assert eth.execution.symbol == "ETHUSDT" and btc.execution.symbol == "BTCUSDT"
    assert eth.execution.account_scope_id == btc.execution.account_scope_id == ACCOUNT_SCOPE
    assert eth.execution.trade_id == btc.execution.trade_id == 42
    assert eth.execution.execution_identity != btc.execution.execution_identity
    assert balances.account_state is not None
    assert balances.account_state.observation_kind == "changed_balances"
    assert delta.reconciliation_required == "authenticated_balance_delta_requires_full_snapshot"
    assert delta.balance_delta is not None
    assert delta.balance_delta.asset == "USDT"
    assert delta.balance_delta.quantity == "1"
    assert delta.balance_delta.event_time_ms == BASE_TIME_MS


def test_rest_overlap_pages_trades_and_marks_bounded_incomplete_history() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    account_payload = {
        "updateTime": BASE_TIME_MS,
        "balances": [{"asset": "BTC", "free": "0.10", "locked": "0.00"}],
    }
    transport = RecordedTestnetTransport(
        [
            RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [])),
            RecordedExchange(
                "GET",
                "/api/v3/myTrades",
                response=response(200, [rest_trade(**{"id": 42})]),
            ),
            RecordedExchange(
                "GET",
                "/api/v3/myTrades",
                response=response(200, [rest_trade(**{"id": 43})]),
            ),
            RecordedExchange("GET", "/api/v3/myTrades", response=response(200, [])),
            RecordedExchange("GET", "/api/v3/account", response=response(200, account_payload)),
        ]
    )
    api = BinanceSpotTestnetRestApi(
        transport,
        credential,
        clock=lambda: at(),
        sleep=lambda _: None,
    )
    evidence = collect_rest_overlap_evidence(
        api,
        symbol="BTCUSDT",
        last_observed_trade_id=42,
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        max_trade_pages=3,
        trade_page_size=1,
    )
    assert [item.trade_id for item in evidence.executions] == [42, 43]
    assert len(evidence.my_trades_pages) == 3
    assert evidence.my_trades_evidence == evidence.my_trades_pages[0]
    assert evidence.trade_history_complete is True
    assert [parse_qs(transport.calls[index][2])["fromId"][0] for index in (1, 2, 3)] == [
        "42",
        "43",
        "44",
    ]

    capped_transport = RecordedTestnetTransport(
        [
            RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [])),
            RecordedExchange(
                "GET",
                "/api/v3/myTrades",
                response=response(200, [rest_trade(**{"id": 42})]),
            ),
            RecordedExchange("GET", "/api/v3/account", response=response(200, account_payload)),
        ]
    )
    capped_api = BinanceSpotTestnetRestApi(
        capped_transport,
        credential,
        clock=lambda: at(),
        sleep=lambda _: None,
    )
    capped = collect_rest_overlap_evidence(
        capped_api,
        symbol="BTCUSDT",
        last_observed_trade_id=42,
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
        max_trade_pages=1,
        trade_page_size=1,
    )
    assert capped.trade_history_complete is False


def test_rest_overlap_is_incomplete_when_persisted_trade_anchor_disappears() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    account_payload = {
        "updateTime": BASE_TIME_MS,
        "balances": [{"asset": "BTC", "free": "0.10", "locked": "0.00"}],
    }
    transport = RecordedTestnetTransport(
        [
            RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [])),
            RecordedExchange("GET", "/api/v3/myTrades", response=response(200, [])),
            RecordedExchange("GET", "/api/v3/account", response=response(200, account_payload)),
        ]
    )
    api = BinanceSpotTestnetRestApi(
        transport,
        credential,
        clock=lambda: at(),
        sleep=lambda _: None,
    )

    evidence = collect_rest_overlap_evidence(
        api,
        symbol="BTCUSDT",
        last_observed_trade_id=42,
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
    )

    assert evidence.requested_from_trade_id == 42
    assert parse_qs(transport.calls[1][2])["fromId"] == ["42"]
    assert evidence.executions == ()
    assert evidence.trade_history_complete is False


def test_rest_overlap_uses_none_for_first_run_and_accepts_trade_id_zero() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    account_payload = {
        "updateTime": BASE_TIME_MS,
        "balances": [{"asset": "BTC", "free": "0.10", "locked": "0.00"}],
    }

    first_run_transport = RecordedTestnetTransport(
        [
            RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [])),
            RecordedExchange("GET", "/api/v3/myTrades", response=response(200, [])),
            RecordedExchange("GET", "/api/v3/account", response=response(200, account_payload)),
        ]
    )
    first_run_api = BinanceSpotTestnetRestApi(
        first_run_transport,
        credential,
        clock=lambda: at(),
        sleep=lambda _: None,
    )
    first_run = collect_rest_overlap_evidence(
        first_run_api,
        symbol="BTCUSDT",
        last_observed_trade_id=None,
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
    )

    assert first_run.requested_from_trade_id is None
    assert "fromId" not in parse_qs(first_run_transport.calls[1][2])
    assert first_run.trade_history_complete is True

    zero_trade_transport = RecordedTestnetTransport(
        [
            RecordedExchange("GET", "/api/v3/openOrders", response=response(200, [])),
            RecordedExchange(
                "GET", "/api/v3/myTrades", response=response(200, [rest_trade(**{"id": 0})])
            ),
            RecordedExchange("GET", "/api/v3/account", response=response(200, account_payload)),
        ]
    )
    zero_trade_api = BinanceSpotTestnetRestApi(
        zero_trade_transport,
        credential,
        clock=lambda: at(),
        sleep=lambda _: None,
    )
    zero_trade = collect_rest_overlap_evidence(
        zero_trade_api,
        symbol="BTCUSDT",
        last_observed_trade_id=0,
        account_scope_id=ACCOUNT_SCOPE,
        generation_id=GENERATION,
    )

    assert zero_trade.requested_from_trade_id == 0
    assert parse_qs(zero_trade_transport.calls[1][2])["fromId"] == ["0"]
    assert [execution.trade_id for execution in zero_trade.executions] == [0]
    assert zero_trade.trade_history_complete is True


def test_user_stream_keeps_gap_open_when_bounded_overlap_is_incomplete() -> None:
    first_id = "sub-initial"
    replacement_id = "sub-replacement"
    first_session = RecordedTestnetWebSocketSession(
        [
            json.dumps({"id": first_id, "status": 200, "result": {"subscriptionId": 1}}),
            json.dumps({"subscriptionId": 1, "event": execution_report(**{"t": 61})}),
        ]
    )
    replacement_session = RecordedTestnetWebSocketSession(
        [
            json.dumps({"id": replacement_id, "status": 200, "result": {"subscriptionId": 2}}),
            json.dumps({"subscriptionId": 2, "event": execution_report(**{"t": 62})}),
        ]
    )
    stream_transport = RecordedTestnetUserStreamTransport(
        [first_session, replacement_session]
    )
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    request_ids = iter((first_id, replacement_id))
    client = BinanceSpotTestnetUserDataStreamClient(
        stream_transport,
        credential,
        config=UserDataStreamConfig(receive_poll_seconds=0.1),
        clock=lambda: at(),
        request_id=lambda: next(request_ids),
    )
    gap_markers: list[DomainTime | None] = []
    supervisor = UserDataStreamSupervisor(
        client,
        max_reconnects=1,
        reconnect_initial_seconds=0.01,
        reconnect_max_seconds=0.1,
        on_gap=gap_markers.append,
        reconcile_overlap=lambda _: False,
        sleep=lambda _: None,
    )
    iterator = supervisor.frames()
    assert next(iterator).event["t"] == 61
    with pytest.raises(UserStreamInterrupted):
        next(iterator)
    assert supervisor.gap_open is True
    assert len(gap_markers) == 1
    assert len(stream_transport.calls) == 2


def test_signed_transport_errors_do_not_echo_query_signatures() -> None:
    error = TestnetTransportError(
        "request failed: https://testnet.binance.vision/api/v3/order?signature=do-not-print"
    )
    assert "signature" not in error.reason.casefold()
    assert "do-not-print" not in str(error)

    transport = RecordedTestnetTransport(
        [RecordedExchange("GET", "/api/v3/time", error=error)]
    )
    with pytest.raises(TestnetTransportError) as exc_info:
        request_safe_get(
            transport,
            "/api/v3/time",
            policy=ReadRetryPolicy(
                max_attempts=1,
                attempt_timeout_seconds=0.2,
                total_deadline_seconds=0.5,
                initial_backoff_seconds=0.01,
                max_backoff_seconds=0.1,
            ),
        )
    assert "signature" not in str(exc_info.value).casefold()
    assert "do-not-print" not in str(exc_info.value)


def test_safe_get_clamps_global_deadline_and_rejects_late_response() -> None:
    now = [5.0]
    observed: list[dict[str, object]] = []

    class SlowTransport:
        def __init__(self) -> None:
            self.timeout: float | None = None

        def request(self, method, path, *, query="", api_key=None, timeout_seconds=10.0):
            self.timeout = timeout_seconds
            now[0] += 0.6
            return response(200, {"serverTime": 1})

    transport = SlowTransport()
    with pytest.raises(Exception, match="bounded read deadline") as exc_info:
        request_safe_get(
            transport,
            "/api/v3/time",
            policy=ReadRetryPolicy(
                max_attempts=1,
                attempt_timeout_seconds=2.0,
                total_deadline_seconds=4.0,
                initial_backoff_seconds=0.1,
                max_backoff_seconds=0.2,
            ),
            monotonic=lambda: now[0],
            read_deadline=lambda: 5.5,
            read_observer=observed.append,
        )

    assert transport.timeout == pytest.approx(0.5)
    assert isinstance(exc_info.value, TestnetReadDeadlineExceeded)
    assert observed[0]["path"] == "/api/v3/time"
    assert observed[0]["outcome"] == "late_response"
    assert observed[0]["status_category"] == "2xx"


def test_safe_get_observer_failure_does_not_change_success() -> None:
    transport = RecordedTestnetTransport(
        [RecordedExchange("GET", "/api/v3/time", response=response(200, {"serverTime": 1}))]
    )

    result = request_safe_get(
        transport,
        "/api/v3/time",
        read_observer=lambda _: (_ for _ in ()).throw(RuntimeError("diagnostic failure")),
    )

    assert result.status_code == 200


def test_safe_get_retries_attempt_timeout_until_shared_budget_expires() -> None:
    now = [0.0]
    observed: list[dict[str, object]] = []

    class TimeoutThenSuccess:
        calls = 0

        def request(self, method, path, *, query="", api_key=None, timeout_seconds=10.0):
            self.calls += 1
            if self.calls == 1:
                now[0] += timeout_seconds
                raise TestnetTransportError("attempt timed out")
            return response(200, {"serverTime": 1})

    transport = TimeoutThenSuccess()
    result = request_safe_get(
        transport,
        "/api/v3/time",
        policy=ReadRetryPolicy(
            max_attempts=2,
            attempt_timeout_seconds=0.5,
            total_deadline_seconds=2.0,
            initial_backoff_seconds=0.1,
            max_backoff_seconds=0.2,
        ),
        monotonic=lambda: now[0],
        sleep=lambda delay: now.__setitem__(0, now[0] + delay),
        read_deadline=lambda: 1.5,
        read_observer=observed.append,
    )

    assert result.status_code == 200
    assert transport.calls == 2
    assert len(observed) == 2
    assert observed[0]["outcome"] == "retry"
    assert observed[0]["status_category"] == "transport_error"
    assert observed[0]["backoff_seconds"] == pytest.approx(0.1)


def test_safe_get_uses_retry_after_only_for_its_response_and_observes_once() -> None:
    transport = RecordedTestnetTransport(
        [
            RecordedExchange(
                "GET", "/api/v3/time",
                response=response(429, {"code": -1003}, headers={"Retry-After": "5"}),
            ),
            RecordedExchange(
                "GET", "/api/v3/time", error=TestnetTransportError("connection reset")
            ),
            RecordedExchange(
                "GET", "/api/v3/time", response=response(200, {"serverTime": 1})
            ),
        ]
    )
    observed: list[dict[str, object]] = []
    sleeps: list[float] = []
    now = [0.0]

    result = request_safe_get(
        transport,
        "/api/v3/time",
        policy=ReadRetryPolicy(
            max_attempts=3,
            attempt_timeout_seconds=2.0,
            total_deadline_seconds=20.0,
            initial_backoff_seconds=0.25,
            max_backoff_seconds=1.0,
        ),
        monotonic=lambda: now[0],
        sleep=lambda delay: (sleeps.append(delay), now.__setitem__(0, now[0] + delay)),
        read_observer=observed.append,
    )

    assert result.status_code == 200
    assert sleeps == [5.0, 0.5]
    assert len(observed) == 3
    assert [event["attempt"] for event in observed] == [1, 2, 3]
    assert observed[1]["status_category"] == "transport_error"
    assert observed[1]["backoff_seconds"] == pytest.approx(0.5)


def test_depth_top_is_a_fixed_public_limit_five_get() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )

    class CapturingTransport(RecordedTestnetTransport):
        def __init__(self):
            super().__init__(
                [
                    RecordedExchange(
                        "GET",
                        "/api/v3/depth",
                        response=response(
                            200,
                            {"lastUpdateId": 7, "bids": [["10", "2"]], "asks": [["11", "3"]]},
                        ),
                    )
                ]
            )
            self.api_keys: list[str | None] = []

        def request(self, method, path, *, query="", api_key=None, timeout_seconds=10.0):
            self.api_keys.append(api_key)
            return super().request(
                method, path, query=query, api_key=api_key, timeout_seconds=timeout_seconds
            )

    transport = CapturingTransport()
    api = BinanceSpotTestnetRestApi(transport, credential, clock=lambda: at(), sleep=lambda _: None)

    evidence = api.depth_top(symbol="ETHUSDT")

    assert evidence.path == "/api/v3/depth"
    assert parse_qs(transport.calls[0][2]) == {"symbol": ["ETHUSDT"], "limit": ["5"]}
    assert transport.calls == [("GET", "/api/v3/depth", "symbol=ETHUSDT&limit=5")]
    assert transport.api_keys == [None]
    assert evidence.body["lastUpdateId"] == 7


def test_depth_top_clamps_deadline_and_rejects_late_rest_response() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    now = [0.0]

    class SlowTransport:
        base_url = "https://testnet.binance.vision"
        timeout: float | None = None

        def request(self, method, path, *, query="", api_key=None, timeout_seconds=10.0):
            self.timeout = timeout_seconds
            now[0] += 0.4
            return response(200, {"lastUpdateId": 7, "bids": [], "asks": []})

    transport = SlowTransport()
    api = BinanceSpotTestnetRestApi(
        transport,
        credential,
        clock=lambda: at(),
        monotonic=lambda: now[0],
        sleep=lambda _: None,
    )

    with pytest.raises(TestnetReadDeadlineExceeded) as exc_info:
        api.depth_top(symbol="ETHUSDT", read_deadline=lambda: 0.3)

    assert transport.timeout == pytest.approx(0.3)
    assert exc_info.value.last_response is not None
    assert exc_info.value.last_response.status_code == 200


def test_depth_top_intersects_supplied_and_shared_read_deadlines() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    now = [0.0]

    class CapturingTransport:
        base_url = "https://testnet.binance.vision"
        timeout: float | None = None

        def request(self, method, path, *, query="", api_key=None, timeout_seconds=10.0):
            self.timeout = timeout_seconds
            now[0] += 0.1
            return response(200, {"lastUpdateId": 7, "bids": [], "asks": []})

    transport = CapturingTransport()
    api = BinanceSpotTestnetRestApi(
        transport,
        credential,
        clock=lambda: at(),
        monotonic=lambda: now[0],
        sleep=lambda _: None,
        read_deadline=lambda: 0.2,
    )

    evidence = api.depth_top(symbol="ETHUSDT", read_deadline=lambda: 0.3)

    assert evidence.status_code == 200
    assert transport.timeout == pytest.approx(0.2)


def test_depth_top_short_timeout_is_bounded_by_supplied_deadline() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    now = [0.0]

    class TimeoutTransport:
        base_url = "https://testnet.binance.vision"
        timeouts: list[float] = []

        def request(self, method, path, *, query="", api_key=None, timeout_seconds=10.0):
            self.timeouts.append(timeout_seconds)
            now[0] += timeout_seconds
            raise TestnetTransportError("fixture timeout")

    transport = TimeoutTransport()
    api = BinanceSpotTestnetRestApi(
        transport,
        credential,
        clock=lambda: at(),
        monotonic=lambda: now[0],
        sleep=lambda _: None,
    )

    with pytest.raises(TestnetReadDeadlineExceeded):
        api.depth_top(symbol="ETHUSDT", read_deadline=lambda: 0.4)

    assert transport.timeouts == [pytest.approx(0.4)]


def test_depth_top_returns_retry_after_for_rate_limit_scheduling() -> None:
    credential = BinanceTestnetCredential(
        api_key="fixture-key",
        api_secret="fixture-secret",
        key_vault_version="ticket164-test",
    )
    transport = RecordedTestnetTransport(
        [
            RecordedExchange(
                "GET",
                "/api/v3/depth",
                response=response(
                    429,
                    {"code": -1003, "msg": "too many requests"},
                    headers={"Retry-After": "60"},
                ),
            )
        ]
    )
    api = BinanceSpotTestnetRestApi(
        transport,
        credential,
        clock=lambda: at(),
        sleep=lambda _: None,
    )

    with pytest.raises(_TestnetApiError) as exc_info:
        api.depth_top(symbol="ETHUSDT")

    assert exc_info.value.retry_after_seconds == 60
    assert transport.calls == [("GET", "/api/v3/depth", "symbol=ETHUSDT&limit=5")]
