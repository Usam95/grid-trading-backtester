from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

import gridlab.runtime.binance_public as binance_public
import gridlab.runtime.testnet_application as testnet_application
from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.canonical.operator_controls import PreviewAvailability, StopDisposition
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.binance_public import (
    BinanceHttpResponse,
    BinancePublicMarketDataEnvironment,
    BinancePublicMarketDataConfig,
    normalize_binance_public_message,
)
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.testnet_application import (
    EnvironmentTestnetCredentialProvider,
    TestnetCredentialMaterial,
    TestnetApplicationControl,
    TestnetApplicationConfig,
    TestnetKlineBootstrap,
    TestnetMarketDataRuntimeIngress,
    TestnetMode,
    TestnetStartupReadinessEvidence,
    TestnetFeeReserveConfig,
    build_testnet_runtime_seed,
    initialize_testnet_runtime,
    main as application_main,
    reopen_testnet_application,
    reconcile_testnet_kline_overlap,
    start_new_testnet_application,
    fresh_testnet_klines_for_runtime_ingress,
)


_NOW = DomainTime(datetime(2026, 12, 8, 12, 2, tzinfo=timezone.utc))
_FIRST_OPEN_MS = int(datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)


class _RecordedKlineTransport:
    market_data_environment = BinancePublicMarketDataEnvironment.TESTNET

    def __init__(self, rows: list[list[object]]) -> None:
        self.rows = rows
        self.calls: list[dict[str, object]] = []

    def get_klines(self, **kwargs: object) -> BinanceHttpResponse:
        self.calls.append(kwargs)
        return BinanceHttpResponse(
            status_code=200,
            headers={},
            body=json.dumps(self.rows, separators=(",", ":")).encode("utf-8"),
        )


def _kline(open_time_ms: int, *, close: str = "100.50") -> list[object]:
    return [
        open_time_ms,
        "100.00",
        "101.00",
        "99.00",
        close,
        "2.5",
        open_time_ms + 59_999,
        "250.00",
        4,
        "1.25",
        "125.00",
        "0",
    ]


def test_ticket164_market_pump_shutdown_budget_covers_connector_cleanup_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    market_config = TestnetApplicationConfig().market_data_config()

    class _IdleConnector:
        def __init__(self, _config: object) -> None:
            pass

        def records(self, **_kwargs: object):
            return iter(())

    class _RecordingThread:
        instances: list[_RecordingThread] = []

        def __init__(self, **_kwargs: object) -> None:
            self.join_timeout: float | None = None
            self.instances.append(self)

        def start(self) -> None:
            pass

        def join(self, *, timeout: float) -> None:
            self.join_timeout = timeout

        def is_alive(self) -> bool:
            return False

    monkeypatch.setattr(binance_public, "BinancePublicMarketDataConnector", _IdleConnector)
    monkeypatch.setattr(testnet_application.threading, "Thread", _RecordingThread)

    pump = testnet_application._TestnetMarketRecordPump(TestnetApplicationConfig())
    pump.close()

    connector_cleanup_window = (
        market_config.connection_timeout_seconds
        + market_config.close_timeout_seconds
        + market_config.receive_poll_seconds
    )
    assert _RecordingThread.instances[0].join_timeout is not None
    assert _RecordingThread.instances[0].join_timeout >= connector_cleanup_window


def test_ticket164_market_pump_drains_bounded_queue_while_startup_consumer_is_paused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records = tuple(object() for _ in range(8))
    producer_finished = testnet_application.threading.Event()

    class _RecordedConnector:
        def __init__(self, _config: object, **_kwargs: object) -> None:
            pass

        def records(self, **_kwargs: object):
            yield from records
            producer_finished.set()

    monkeypatch.setattr(
        binance_public,
        "BinancePublicMarketDataConnector",
        _RecordedConnector,
    )
    pump = testnet_application._TestnetMarketRecordPump(TestnetApplicationConfig())
    try:
        # Model the synchronous authenticated REST pause: the main startup
        # thread does not consume any public records until the producer drains.
        assert producer_finished.wait(timeout=1)
        assert pump._queue.maxsize == TestnetApplicationConfig().market_data_config().max_buffered_frames
        assert tuple(pump.next(timeout_seconds=0.1) for _ in records) == records
    finally:
        pump.close()


def test_ticket164_startup_cleanup_preserves_the_original_failure() -> None:
    class _UncleanResource:
        def close(self) -> None:
            raise TimeoutError("secondary cleanup failure")

    with pytest.raises(RuntimeError, match="original readiness failure") as raised:
        try:
            raise RuntimeError("original readiness failure")
        except Exception as startup_error:
            testnet_application._close_testnet_startup_resources_preserving_error(
                startup_error,
                _UncleanResource(),
            )
            raise

    assert raised.value.__notes__ == [
        "Testnet startup resource cleanup also failed: TimeoutError"
    ]


def _legacy_testnet_plan_authorization(preview, *, operator_id: str):
    from gridlab.runtime.testnet import TestnetPlanAuthorization

    confirmed_payload = _NOW.identity_payload()
    authorization_id = content_identity(
        "testnet-plan-authorization/v1",
        {
            "preview_digest": preview.preview_digest,
            "operator_id": operator_id,
            "confirmed_at": confirmed_payload,
        },
    )
    return TestnetPlanAuthorization(
        schema_version="testnet-plan-authorization/v1",
        authorization_id=authorization_id,
        preview_digest=preview.preview_digest,
        epoch_id=preview.epoch_id,
        generation_id=preview.generation_id,
        operator_id=operator_id,
        confirmed_at=_NOW,
        expires_at=preview.expires_at,
    )


def test_testnet_application_config_selects_only_testnet_market_endpoints(
    tmp_path: Path,
) -> None:
    config = TestnetApplicationConfig(database_path=tmp_path / "testnet.sqlite3")
    market_data = config.market_data_config()

    assert config.environment == "testnet"
    assert config.mode is TestnetMode.STRATEGY
    assert market_data.market_data_environment is BinancePublicMarketDataEnvironment.TESTNET
    assert market_data.raw_trade_stream_enabled is False
    assert all("@trade" not in stream for stream in market_data.stream_names)
    assert market_data.websocket_url.startswith(
        "wss://stream.testnet.binance.vision/stream?streams="
    )
    assert market_data.rest_api_base_url == "https://testnet.binance.vision/api"
    assert market_data.generation_source_name == "binance-testnet-public"
    assert config.active_duration_seconds == 300
    assert config.max_open_managed_orders == 4
    assert config.max_new_placement_intents == 8
    assert config.max_order_notional_usdt == Decimal("25")
    assert config.max_managed_capital_usdt == Decimal("100")
    assert config.fee_headroom_usdt == Decimal("5")
    strategy_limits = config.runtime_limits()
    assert strategy_limits.purpose == "strategy_run"
    assert strategy_limits.active_duration_seconds == 300
    assert strategy_limits.max_cumulative_quote_notional is None
    assert strategy_limits.max_order_quote_notional.kind == "quote_quantity"
    assert strategy_limits.max_managed_capital_quote_equivalent.decimal == Decimal("100")
    assert config.strategy_rung_count == 3

    smoke = TestnetApplicationConfig(
        mode=TestnetMode.ORDER_SMOKE,
        database_path=tmp_path / "smoke.sqlite3",
    )
    assert smoke.max_open_managed_orders == 1
    assert smoke.max_new_placement_intents == 2
    assert smoke.active_duration_seconds == 300
    assert smoke.max_cumulative_submitted_notional_usdt == Decimal("50")
    assert smoke.max_managed_capital_usdt == Decimal("55")
    smoke_limits = smoke.runtime_limits()
    assert smoke_limits.purpose == "order_lifecycle_smoke"
    assert smoke_limits.active_duration_seconds == 300
    assert smoke_limits.max_cumulative_quote_notional.decimal == Decimal("50")
    assert smoke.strategy_rung_count == 2
    assert smoke_limits.fee_headroom_quote_equivalent.decimal == Decimal("5")

    with pytest.raises(ValueError, match="cannot exceed"):
        TestnetApplicationConfig(
            mode=TestnetMode.STRATEGY,
            database_path=tmp_path / "unsafe.sqlite3",
            max_open_managed_orders=5,
        )
    with pytest.raises(ValueError, match="cumulative cap"):
        TestnetApplicationConfig(
            mode=TestnetMode.STRATEGY,
            database_path=tmp_path / "strategy-cumulative.sqlite3",
            max_cumulative_submitted_notional_usdt=Decimal("100"),
        )


def test_testnet_explicit_fee_reserve_config_is_exact_and_selects_testnet_bbo() -> None:
    config = TestnetApplicationConfig(
        fee_reserves=(
            TestnetFeeReserveConfig(asset="BNB", quantity=Decimal("0.0100")),
        )
    )
    market_data = config.market_data_config()

    assert market_data.additional_bbo_symbols == ("BNBUSDT",)
    assert "bnbusdt@bookTicker" in market_data.stream_names
    assert TestnetApplicationConfig.from_environment(
        {"GRIDLAB_TESTNET_FEE_RESERVES": "BNB:0.01,FDUSD:2"}
    ).fee_reserves == (
        TestnetFeeReserveConfig(asset="BNB", quantity=Decimal("0.01")),
        TestnetFeeReserveConfig(asset="FDUSD", quantity=Decimal("2")),
    )
    assert TestnetApplicationConfig().fee_reserves == ()

    with pytest.raises(ValueError, match="positive decimal"):
        TestnetFeeReserveConfig(asset="BNB", quantity=Decimal("0"))
    with pytest.raises(ValueError, match="cannot repeat"):
        TestnetApplicationConfig.from_environment(
            {"GRIDLAB_TESTNET_FEE_RESERVES": "BNB:0.01,BNB:0.02"}
        )
    with pytest.raises(ValueError, match="must not reuse"):
        TestnetApplicationConfig(
            fee_reserves=(
                TestnetFeeReserveConfig(asset="BTC", quantity=Decimal("0.01")),
            )
        )

    fee_mark = normalize_binance_public_message(
        json.dumps(
            {
                "stream": "bnbusdt@bookTicker",
                "data": {
                    "u": 101,
                    "s": "BNBUSDT",
                    "b": "300.00",
                    "B": "5",
                    "a": "300.10",
                    "A": "5",
                },
            }
        ),
        config=market_data,
        received_time=_NOW,
        generation_identity=content_identity("fee-mark-generation", 1),
    )
    assert fee_mark is not None
    assert fee_mark.symbol == "BNBUSDT"
    assert fee_mark.book_ticker is not None
    assert fee_mark.book_ticker.bid_price == "300.00"


def test_local_credential_provider_and_repr_redact_synthetic_material() -> None:
    credential = EnvironmentTestnetCredentialProvider().load(
        {
            "GRIDLAB_TESTNET_API_KEY": "synthetic-testnet-key",
            "GRIDLAB_TESTNET_API_SECRET": "synthetic-testnet-secret",
            "GRIDLAB_TESTNET_CREDENTIAL_VERSION": "local-test-v1",
        }
    )

    rendered = repr(credential)
    assert "synthetic-testnet-key" not in rendered
    assert "synthetic-testnet-secret" not in rendered
    assert "local-test-v1" in rendered


def test_local_credential_provider_reads_ignored_file_lazily_and_process_values_override(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / ".env.testnet.local"
    env_file.write_text(
        "# synthetic provider fixture\n"
        "GRIDLAB_TESTNET_API_KEY=file-key-not-for-output\n"
        "GRIDLAB_TESTNET_API_SECRET='file-secret-not-for-output'\n"
        "GRIDLAB_TESTNET_CREDENTIAL_VERSION=file-version\n",
        encoding="utf-8",
    )
    provider = EnvironmentTestnetCredentialProvider(local_env_file=env_file)

    from_file = provider.load({})
    assert from_file.credential_version == "file-version"
    assert "file-key-not-for-output" not in repr(from_file)
    assert "file-secret-not-for-output" not in repr(from_file)

    overridden = provider.load(
        {
            "GRIDLAB_TESTNET_API_KEY": "process-key-not-for-output",
            "GRIDLAB_TESTNET_API_SECRET": "process-secret-not-for-output",
        }
    )
    assert overridden.credential_version == "file-version"
    assert "process-key-not-for-output" not in repr(overridden)
    assert "process-secret-not-for-output" not in repr(overridden)

    with pytest.raises(RuntimeError, match="not configured"):
        provider.load({"GRIDLAB_TESTNET_API_KEY": ""})


def test_observed_testnet_clock_helper_returns_typed_evidence() -> None:
    from gridlab.canonical.safety import ClockEvidence, EvidenceCondition
    from gridlab.runtime.testnet_application import _observed_testnet_clock_evidence

    venue_time = DomainTime(_NOW.value + timedelta(milliseconds=100))
    response_time = DomainTime(_NOW.value + timedelta(milliseconds=200))
    body = {"serverTime": int(venue_time.value.timestamp() * 1000)}
    response = SimpleNamespace(
        method="GET",
        path="/api/v3/time",
        status_code=200,
        body=body,
        raw_payload=json.dumps(body, separators=(",", ":")),
        received_at=response_time,
    )

    evidence = _observed_testnet_clock_evidence(
        discovery=SimpleNamespace(server_time_response=response),
        request_started_at=_NOW,
    )

    assert type(evidence) is ClockEvidence
    assert evidence.condition is EvidenceCondition.HEALTHY
    assert evidence.venue_time == venue_time
    assert evidence.scheduling_delay.decimal == Decimal("0.2")


def test_environment_config_reads_only_non_secret_limits_and_keeps_testnet_isolated(
    tmp_path: Path,
) -> None:
    config = TestnetApplicationConfig.from_environment(
        {
            "GRIDLAB_TESTNET_MODE": "order-smoke",
            "GRIDLAB_TESTNET_DATABASE": str(tmp_path / "isolated-testnet.sqlite3"),
            "GRIDLAB_TESTNET_MAX_ORDER_USDT": "12.50",
            "GRIDLAB_TESTNET_API_KEY": "synthetic-key-not-for-config",
            "GRIDLAB_TESTNET_API_SECRET": "synthetic-secret-not-for-config",
        }
    )

    assert config.database_path == tmp_path / "isolated-testnet.sqlite3"
    assert config.mode is TestnetMode.ORDER_SMOKE
    assert config.max_order_notional_usdt == Decimal("12.50")
    assert config.environment == "testnet"
    assert "synthetic-key-not-for-config" not in repr(config)
    assert "synthetic-secret-not-for-config" not in repr(config)
    assert config.capital_accounting_definition == (
        "Quote available and reserved plus base inventory/backing inventory valued at the "
        "conservative current Testnet best bid, plus only explicitly allocated third-asset fee "
        "reserve quantities valued at fresh Testnet best bids. Count reservations and "
        "outcome-unknown submissions once; exclude unrelated whole-account balances."
    )
    with pytest.raises(ValueError, match="denominated in USDT"):
        TestnetApplicationConfig(
            database_path=tmp_path / "unsupported-quote.sqlite3",
            symbol="BTCEUR",
            quote_asset="EUR",
        )


def test_testnet_kline_bootstrap_uses_closed_contiguous_testnet_bars() -> None:
    rows = [_kline(_FIRST_OPEN_MS + index * 60_000) for index in range(120)]
    rows.append(_kline(_FIRST_OPEN_MS + 120 * 60_000))
    transport = _RecordedKlineTransport(rows)
    config = TestnetApplicationConfig(database_path=Path("testnet.sqlite3"))
    bootstrap = TestnetKlineBootstrap(config=config, transport=transport)

    events = bootstrap.fetch_initial_window(
        generation_identity="market-generation-testnet-1",
        received_at=DomainTime(
            _NOW.value + timedelta(minutes=120)
        ),
        venue_server_time_ms=_FIRST_OPEN_MS + 120 * 60_000 + 30_000,
    )

    assert len(events) == 120
    assert events[0].closed_kline.open_time_ms == _FIRST_OPEN_MS
    assert events[-1].closed_kline.open_time_ms == _FIRST_OPEN_MS + 119 * 60_000
    assert all(event.generation_identity == "market-generation-testnet-1" for event in events)
    assert all(event.canonical_event.source.system == "binance-testnet-public" for event in events)
    assert transport.calls == [
        {
            "symbol": "BTCUSDT",
            "interval": "1m",
            "limit": 121,
            "timeout_seconds": 10.0,
            "max_response_bytes": 1_048_576,
        }
    ]


def test_testnet_kline_bootstrap_exposes_a_smaller_bounded_window() -> None:
    transport = _RecordedKlineTransport(
        [
            _kline(_FIRST_OPEN_MS),
            _kline(_FIRST_OPEN_MS + 60_000),
            _kline(_FIRST_OPEN_MS + 120_000),
        ]
    )
    bootstrap = TestnetKlineBootstrap(
        config=TestnetApplicationConfig(database_path=Path("testnet.sqlite3")),
        transport=transport,
    )

    events = bootstrap.fetch_closed_klines(
        2,
        generation_identity="market-generation-testnet-1",
        received_at=_NOW,
        venue_server_time_ms=_FIRST_OPEN_MS + 120_000 + 30_000,
    )

    assert len(events) == 2
    assert events[0].closed_kline.open_time_ms == _FIRST_OPEN_MS
    assert events[1].closed_kline.open_time_ms == _FIRST_OPEN_MS + 60_000
    assert transport.calls[0]["limit"] == 3


def test_testnet_kline_bootstrap_fails_closed_on_a_gap() -> None:
    rows = [
        _kline(_FIRST_OPEN_MS + index * 60_000)
        for index in range(121)
        if index != 50
    ]
    rows.append(_kline(_FIRST_OPEN_MS + 121 * 60_000))
    bootstrap = TestnetKlineBootstrap(
        config=TestnetApplicationConfig(database_path=Path("testnet.sqlite3")),
        transport=_RecordedKlineTransport(rows),
    )

    with pytest.raises(ValueError, match="continuous"):
        bootstrap.fetch_initial_window(
            generation_identity="market-generation-testnet-1",
            received_at=DomainTime(_NOW.value + timedelta(minutes=120)),
            venue_server_time_ms=_FIRST_OPEN_MS + 121 * 60_000 + 30_000,
        )


def test_testnet_kline_overlap_requires_an_exact_continuous_rest_bridge() -> None:
    rows = [_kline(_FIRST_OPEN_MS + index * 60_000) for index in range(5)]
    prior = TestnetKlineBootstrap(
        config=TestnetApplicationConfig(database_path=Path("prior.sqlite3")),
        transport=_RecordedKlineTransport(rows),
    ).fetch_closed_klines(
        3,
        generation_identity="sha256:" + "1" * 64,
        received_at=_NOW,
        venue_server_time_ms=_FIRST_OPEN_MS + 5 * 60_000 + 30_000,
    )
    replacement = TestnetKlineBootstrap(
        config=TestnetApplicationConfig(database_path=Path("replacement.sqlite3")),
        transport=_RecordedKlineTransport(rows),
    ).fetch_closed_klines(
        3,
        generation_identity="sha256:" + "2" * 64,
        received_at=_NOW,
        venue_server_time_ms=_FIRST_OPEN_MS + 5 * 60_000 + 30_000,
    )

    identity = reconcile_testnet_kline_overlap(
        previous_closed_klines=prior,
        replacement_closed_klines=replacement,
    )

    assert identity.startswith("sha256:")
    no_overlap = TestnetKlineBootstrap(
        config=TestnetApplicationConfig(database_path=Path("no-overlap.sqlite3")),
        transport=_RecordedKlineTransport(
            [_kline(_FIRST_OPEN_MS + index * 60_000) for index in range(6, 10)]
        ),
    ).fetch_closed_klines(
        3,
        generation_identity="sha256:" + "3" * 64,
        received_at=_NOW,
        venue_server_time_ms=_FIRST_OPEN_MS + 10 * 60_000 + 30_000,
    )
    with pytest.raises(ValueError, match="do not overlap"):
        reconcile_testnet_kline_overlap(
            previous_closed_klines=prior,
            replacement_closed_klines=no_overlap,
        )


def test_testnet_reconnect_admits_only_the_fresh_tail_of_its_rest_kline_bridge() -> None:
    rows = [_kline(_FIRST_OPEN_MS + index * 60_000) for index in range(120)]
    rows.append(_kline(_FIRST_OPEN_MS + 120 * 60_000))
    latest_close_ms = _FIRST_OPEN_MS + 119 * 60_000 + 59_999
    commit_time = DomainTime(
        datetime.fromtimestamp((latest_close_ms + 5_000) / 1000, tz=timezone.utc)
    )
    replacement = TestnetKlineBootstrap(
        config=TestnetApplicationConfig(database_path=Path("replacement.sqlite3")),
        transport=_RecordedKlineTransport(rows),
    ).fetch_initial_window(
        generation_identity="sha256:" + "2" * 64,
        received_at=commit_time,
        venue_server_time_ms=latest_close_ms + 30_000,
    )
    previous = (replacement[-20].closed_kline,)
    bridge_identity = reconcile_testnet_kline_overlap(
        previous_closed_klines=previous,
        replacement_closed_klines=replacement,
        prior_generation_identity="sha256:" + "1" * 64,
    )

    fresh_tail = fresh_testnet_klines_for_runtime_ingress(
        replacement,
        committed_at=commit_time,
    )
    assert bridge_identity.startswith("sha256:")
    assert fresh_tail == replacement[-2:]
    assert all(
        commit_time.value - event.canonical_event.event_time.value
        <= timedelta(seconds=75)
        for event in fresh_tail
    )
    assert fresh_testnet_klines_for_runtime_ingress(
        replacement,
        committed_at=DomainTime(commit_time.value + timedelta(seconds=76)),
    ) == ()


def test_testnet_startup_accepts_fresh_bbo_that_predates_the_account_response() -> None:
    config = TestnetApplicationConfig(database_path=Path("testnet.sqlite3"))
    market_config = config.market_data_config()
    generation_identity = content_identity(
        "testnet-market-generation/v1", {"test": "fresh-startup-bbo"}
    )
    # Both observations are independently within the five-second boundary.
    # Their ordering is not itself a financial safety condition.
    stale_at = DomainTime(_NOW.value - timedelta(seconds=4))
    stale_bbo = normalize_binance_public_message(
        json.dumps(
            {
                "stream": "btcusdt@bookTicker",
                "data": {
                    "u": 98,
                    "s": "BTCUSDT",
                    "b": "100.48",
                    "B": "0.5",
                    "a": "100.49",
                    "A": "0.5",
                },
            }
        ),
        config=market_config,
        received_time=stale_at,
        generation_identity=generation_identity,
    )
    fresh_bbo = normalize_binance_public_message(
        json.dumps(
            {
                "stream": "btcusdt@bookTicker",
                "data": {
                    "u": 99,
                    "s": "BTCUSDT",
                    "b": "100.49",
                    "B": "0.5",
                    "a": "100.50",
                    "A": "0.5",
                },
            }
        ),
        config=market_config,
        received_time=_NOW,
        generation_identity=generation_identity,
    )

    class _Pump:
        def next(self, *, timeout_seconds: float) -> object:
            assert 0 < timeout_seconds <= 1
            raise AssertionError("a fresh pre-account BBO must not be reacquired")

    class _Ingress:
        def __init__(self) -> None:
            self.admitted: list[object] = []

        def admit(self, event: object, *, committed_at: DomainTime) -> object:
            assert committed_at == _NOW
            self.admitted.append(event)
            return SimpleNamespace(admitted=True, duplicate=False)

    class _Runtime:
        def process_next(self, *, committed_at: DomainTime) -> None:
            assert committed_at == _NOW
            return None

    ingress = _Ingress()
    session = SimpleNamespace(
        rest_overlap_evidence=SimpleNamespace(
            account_state=SimpleNamespace(
                received_time=DomainTime(_NOW.value - timedelta(seconds=1))
            )
        ),
        config=config,
        active_market_generation=SimpleNamespace(source_identity=generation_identity),
        current_best_bid_event=stale_bbo,
        fee_reserve_best_bid_events=(),
        market_pump=_Pump(),
        market_ingress=ingress,
        runtime=_Runtime(),
        latest_closed_klines=(),
    )

    testnet_application._refresh_testnet_startup_market_marks(
        session,
        clock=lambda: _NOW,
    )

    assert ingress.admitted == []
    assert session.current_best_bid_event is stale_bbo


def test_testnet_startup_skips_stale_queued_bbo_and_uses_next_current_bbo() -> None:
    config = TestnetApplicationConfig(database_path=Path("testnet.sqlite3"))
    market_config = config.market_data_config()
    generation_identity = content_identity(
        "testnet-market-generation/v1", {"test": "stale-then-current-startup-bbo"}
    )

    def _bbo(update_id: int, received_at: DomainTime):
        return normalize_binance_public_message(
            json.dumps(
                {
                    "stream": "btcusdt@bookTicker",
                    "data": {
                        "u": update_id,
                        "s": "BTCUSDT",
                        "b": "100.49",
                        "B": "0.5",
                        "a": "100.50",
                        "A": "0.5",
                    },
                },
                separators=(",", ":"),
            ),
            config=market_config,
            received_time=received_at,
            generation_identity=generation_identity,
        )

    stale_bbo = _bbo(98, DomainTime(_NOW.value - timedelta(seconds=6)))
    current_bbo = _bbo(99, DomainTime(_NOW.value - timedelta(milliseconds=100)))

    class _Pump:
        def __init__(self) -> None:
            self.records = [stale_bbo, current_bbo]

        def next(self, *, timeout_seconds: float) -> object:
            assert 0 < timeout_seconds <= 1
            return self.records.pop(0)

    class _Ingress:
        def __init__(self) -> None:
            self.admitted: list[object] = []

        def admit(self, event: object, *, committed_at: DomainTime) -> object:
            assert committed_at == _NOW
            self.admitted.append(event)
            return SimpleNamespace(admitted=True, duplicate=False)

    class _Runtime:
        def process_next(self, *, committed_at: DomainTime) -> None:
            assert committed_at == _NOW
            return None

    pump = _Pump()
    ingress = _Ingress()
    session = SimpleNamespace(
        rest_overlap_evidence=SimpleNamespace(
            account_state=SimpleNamespace(
                received_time=DomainTime(_NOW.value - timedelta(seconds=1))
            )
        ),
        config=config,
        active_market_generation=SimpleNamespace(source_identity=generation_identity),
        current_best_bid_event=None,
        fee_reserve_best_bid_events=(),
        market_pump=pump,
        market_ingress=ingress,
        runtime=_Runtime(),
        latest_closed_klines=(),
    )

    testnet_application._refresh_testnet_startup_market_marks(
        session,
        clock=lambda: _NOW,
    )

    assert pump.records == []
    assert ingress.admitted == [current_bbo]
    assert session.current_best_bid_event is current_bbo


def test_testnet_startup_market_refresh_preserves_redacted_queue_diagnostics() -> None:
    from gridlab.runtime.market_data import MarketIncident
    from gridlab.runtime.binance_public import BinanceConnectorIncident

    config = TestnetApplicationConfig(database_path=Path("testnet.sqlite3"))
    generation_identity = content_identity(
        "testnet-market-generation/v1", {"test": "fatal-startup-market"}
    )
    incident = BinanceConnectorIncident(
        generation_identity=generation_identity,
        incident=MarketIncident(
            kind="STALE_MARKET_EVENT",
            detail=(
                "queue_age_ms=2384.000; limit_ms=2000.000; clock_domain=monotonic; "
                "phase=market_stream_delivery; stream=ethusdt@bookTicker"
            ),
            event_identity=content_identity("testnet-incident-frame/v1", "redacted"),
        ),
        fatal=True,
    )

    class _Pump:
        def next(self, *, timeout_seconds: float) -> object:
            assert 0 < timeout_seconds <= 1
            return incident

    session = SimpleNamespace(
        rest_overlap_evidence=SimpleNamespace(
            account_state=SimpleNamespace(
                received_time=DomainTime(_NOW.value - timedelta(seconds=1))
            )
        ),
        config=config,
        active_market_generation=SimpleNamespace(source_identity=generation_identity),
        current_best_bid_event=None,
        fee_reserve_best_bid_events=(),
        market_pump=_Pump(),
    )

    with pytest.raises(RuntimeError, match="STALE_MARKET_EVENT") as raised:
        testnet_application._refresh_testnet_startup_market_marks(
            session,
            clock=lambda: _NOW,
        )
    assert "phase=final_startup_market_mark_refresh" in str(raised.value)
    assert "queue_age_ms=2384.000" in str(raised.value)
    assert "limit_ms=2000.000" in str(raised.value)
    assert "clock_domain=monotonic" in str(raised.value)
    assert "stream=ethusdt@bookTicker" in str(raised.value)
    assert incident.incident.event_identity in str(raised.value)
    assert "source_payload" not in str(raised.value)


def test_testnet_market_incident_detail_includes_stale_metadata_only() -> None:
    from gridlab.runtime.market_data import MarketIncident

    stale = MarketIncident(
        kind="STALE_MARKET_EVENT",
        detail=(
            "queue_age_ms=2384.000; limit_ms=2000.000; clock_domain=monotonic; "
            "phase=depth_bootstrap; stream=ethusdt@depth@100ms"
        ),
        event_identity=content_identity("testnet-incident-frame/v1", "fixture"),
    )
    rendered = testnet_application._testnet_market_incident_detail(
        stale,
        application_phase="restart_market_readiness",
    )

    assert "application_phase=restart_market_readiness" in rendered
    assert "queue_age_ms=2384.000" in rendered
    assert "clock_domain=monotonic" in rendered
    assert "stream=ethusdt@depth@100ms" in rendered
    assert stale.event_identity in rendered
    assert "source_payload" not in rendered

    other = MarketIncident(
        kind="MALFORMED_FRAME",
        detail="untrusted payload fragment must not be forwarded",
        event_identity=content_identity("testnet-incident-frame/v1", "other"),
    )
    assert testnet_application._testnet_market_incident_detail(
        other,
        application_phase="restart_market_readiness",
    ) == "MALFORMED_FRAME"


def test_testnet_market_ingress_binds_received_book_ticker_to_testnet_generation() -> None:
    config = TestnetApplicationConfig(database_path=Path("testnet.sqlite3"))
    market_config = config.market_data_config()
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint=market_config.websocket_url,
        subscriptions=market_config.stream_names,
        source_identity=content_identity("testnet-market-generation/v1", {"test": "bbo"}),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_NOW,
        ended_at=None,
    )

    class _Runtime:
        def __init__(self) -> None:
            self.generations = []
            self.observations = []

        def admit_testnet_market_generation(self, generation, **kwargs):
            self.generations.append((generation, kwargs))

        def admit_testnet_market_observation(self, **kwargs):
            self.observations.append(kwargs)
            return "admitted"

    runtime = _Runtime()
    ingress = TestnetMarketDataRuntimeIngress(runtime=runtime, config=config)
    ingress.bind_generation(generation, committed_at=_NOW)
    event = normalize_binance_public_message(
        json.dumps(
            {
                "stream": "btcusdt@bookTicker",
                "data": {
                    "u": 99,
                    "s": "BTCUSDT",
                    "b": "100.49",
                    "B": "0.5",
                    "a": "100.50",
                    "A": "0.5",
                },
            }
        ),
        config=market_config,
        received_time=_NOW,
        generation_identity=generation.source_identity,
    )

    assert ingress.admit(event, committed_at=_NOW) == "admitted"
    assert len(runtime.generations) == 1
    admission = runtime.observations[0]
    assert admission["generation"] == generation
    assert admission["event"].source.system == "binance-testnet-public"
    assert admission["market_event"].bid_price == "100.49"
    assert admission["market_event"].event_time == _NOW


def test_testnet_startup_market_events_admit_latest_closed_kline_before_valuation() -> None:
    config = TestnetApplicationConfig(database_path=Path("testnet.sqlite3"))
    market_config = config.market_data_config()
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint=market_config.websocket_url,
        subscriptions=market_config.stream_names,
        source_identity=content_identity("testnet-market-generation/v1", {"test": "startup-kline"}),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_NOW,
        ended_at=None,
    )

    class _Runtime:
        def __init__(self) -> None:
            self.observations = []

        def admit_testnet_market_observation(self, **kwargs):
            self.observations.append(kwargs)
            return "admitted"

    latest_open_ms = _FIRST_OPEN_MS + 60_000
    kline = normalize_binance_public_message(
        json.dumps(
            {
                "stream": "btcusdt@kline_1m",
                "data": {
                    "e": "kline",
                    "E": latest_open_ms + 59_999,
                    "s": "BTCUSDT",
                    "k": {
                        "s": "BTCUSDT",
                        "i": "1m",
                        "t": latest_open_ms,
                        "T": latest_open_ms + 59_999,
                        "o": "100",
                        "h": "101",
                        "l": "99",
                        "c": "100.5",
                        "v": "12",
                        "x": True,
                    },
                },
            },
            separators=(",", ":"),
        ),
        config=market_config,
        received_time=_NOW,
        generation_identity=generation.source_identity,
    )
    bbo = normalize_binance_public_message(
        json.dumps(
            {
                "stream": "btcusdt@bookTicker",
                "data": {
                    "u": 99,
                    "s": "BTCUSDT",
                    "b": "100.49",
                    "B": "0.5",
                    "a": "100.50",
                    "A": "0.5",
                },
            },
            separators=(",", ":"),
        ),
        config=market_config,
        received_time=_NOW,
        generation_identity=generation.source_identity,
    )
    startup_events = testnet_application._testnet_startup_market_events(
        closed_kline_events=(kline,),
        current_best_bid_event=bbo,
        fee_reserve_events=(),
    )
    runtime = _Runtime()
    ingress = TestnetMarketDataRuntimeIngress(runtime=runtime, config=config)
    ingress.adopt_initial_generation(generation)

    for event in startup_events:
        ingress.admit(event, committed_at=_NOW)

    assert startup_events == (kline, bbo)
    assert runtime.observations[0]["market_event"] == kline.closed_kline
    assert runtime.observations[0]["generation"] == generation
    assert runtime.observations[1]["market_event"].bid_price == "100.49"


def test_testnet_cli_config_does_not_load_credentials_or_emit_secret_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret_values = {
        "GRIDLAB_TESTNET_API_KEY": "synthetic-key-for-cli-test",
        "GRIDLAB_TESTNET_API_SECRET": "synthetic-secret-for-cli-test",
    }
    env = {
        **secret_values,
        "GRIDLAB_TESTNET_DATABASE": str(tmp_path / "testnet.sqlite3"),
    }

    result = application_main(
        ["config"],
        runtime_factory=lambda _config: pytest.fail("config must not open the runtime"),
        environ=env,
    )

    rendered = capsys.readouterr().out
    assert result == 0
    assert '"credentials_resolved": false' in rendered
    assert "testnet.binance.vision" in rendered
    assert all(secret not in rendered for secret in secret_values.values())
    assert "GRIDLAB_TESTNET_API_KEY" not in rendered

    status_result = application_main(
        ["status"],
        runtime_factory=lambda _config: pytest.fail("missing status must remain offline"),
        environ=env,
    )
    status_report = json.loads(capsys.readouterr().out)
    assert status_result == 0
    assert status_report["initialized"] is False
    assert status_report["runtime_phase"] == "NOT_INITIALIZED"
    assert status_report["credentials_resolved"] is False
    assert status_report["network_access"] is False
    assert all(secret not in json.dumps(status_report) for secret in secret_values.values())


def test_new_testnet_run_requires_explicit_quote_allocation_before_credentials_or_network(
    tmp_path: Path,
) -> None:
    class _CredentialProvider:
        def load(self, _environ=None):
            pytest.fail("first-run allocation validation must precede credential resolution")

    config = TestnetApplicationConfig(
        database_path=tmp_path / "unallocated.sqlite3",
        credential_provider=_CredentialProvider(),
    )
    with pytest.raises(ValueError, match="INITIAL_QUOTE_ALLOCATION_USDT explicitly"):
        start_new_testnet_application(config)


def test_plan_preview_command_reports_exact_runtime_digest_without_starting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from gridlab.runtime.testnet import TestnetPlanPreview

    config = TestnetApplicationConfig(database_path=tmp_path / "preview.sqlite3")
    preview = TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=content_identity("testnet-preview-epoch/v1", 1),
        symbol="BTCUSDT",
        generation_id=content_identity("testnet-preview-generation/v1", 1),
        venue_rules_id=content_identity("testnet-preview-rules/v1", 1),
        rung_count=1,
        gross_base=ExactDecimal.parse("0.1", kind="base_quantity"),
        gross_quote=ExactDecimal.parse("10", kind="quote_quantity"),
        previewed_at=_NOW,
        expires_at=DomainTime(_NOW.value + timedelta(seconds=120)),
    )

    class _Runtime:
        def __init__(self) -> None:
            self.received = None

        def testnet_initial_plan_preview(self, **kwargs):
            self.received = kwargs
            return preview

    runtime = _Runtime()
    result = application_main(
        ["plan-preview"],
        runtime_factory=lambda _config: runtime,
        clock=lambda: _NOW,
        environ={"GRIDLAB_TESTNET_DATABASE": str(config.database_path)},
    )
    report = json.loads(capsys.readouterr().out)
    assert result == 0
    assert report["preview_digest"] == preview.preview_digest
    assert report["plan_confirmation_required"] is True
    assert report["start_confirmed"] is False
    assert runtime.received == {
        "previewed_at": _NOW,
        "expires_at": DomainTime(_NOW.value + timedelta(seconds=120)),
    }


def test_diagnostic_plan_preview_entrypoint_collects_readiness_before_preview(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridlab.runtime.testnet import TestnetPlanPreview
    from gridlab.runtime.testnet_application import TestnetApplicationStartupSession

    readiness_at = DomainTime(_NOW.value - timedelta(milliseconds=50))
    previewed_at = _NOW
    readiness = object()
    readiness_observations: list[DomainTime] = []
    times = iter((readiness_at, previewed_at))
    monkeypatch.setattr(
        TestnetApplicationStartupSession,
        "current_diagnostic_readiness",
        lambda _self, *, control_path_observed_at: (
            readiness_observations.append(control_path_observed_at) or readiness
        ),
    )

    preview = TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=content_identity("diagnostic-entrypoint-epoch/v1", 1),
        symbol="BTCUSDT",
        generation_id=content_identity("diagnostic-entrypoint-generation/v1", 1),
        venue_rules_id=content_identity("diagnostic-entrypoint-rules/v1", 1),
        rung_count=1,
        gross_base=ExactDecimal.parse("0.1", kind="base_quantity"),
        gross_quote=ExactDecimal.parse("10", kind="quote_quantity"),
        previewed_at=previewed_at,
        expires_at=DomainTime(previewed_at.value + timedelta(seconds=120)),
    )

    class _DiagnosticRuntime:
        is_testnet_diagnostic_order = True

        def __init__(self) -> None:
            self.received: dict[str, object] | None = None

        def testnet_initial_plan_preview(self, **kwargs):
            self.received = kwargs
            return preview

    config = TestnetApplicationConfig(database_path=tmp_path / "diagnostic-entrypoint.sqlite3")
    runtime = _DiagnosticRuntime()
    session = TestnetApplicationStartupSession(
        runtime=runtime,
        config=config,
        credential=object(),
        rest_api=None,
        market_pump=None,
        private_client=None,
        private_connection=None,
        market_ingress=None,
        active_market_generation=None,
        latest_closed_klines=(),
        venue_rules=None,
    )

    result = application_main(
        ["plan-preview"],
        runtime_factory=lambda _config: session,
        clock=lambda: next(times),
        environ={"GRIDLAB_TESTNET_DATABASE": str(config.database_path)},
    )

    report = json.loads(capsys.readouterr().out)
    assert result == 0
    assert report["preview_digest"] == preview.preview_digest
    assert readiness_observations == [readiness_at]
    assert runtime.received == {
        "previewed_at": previewed_at,
        "expires_at": DomainTime(previewed_at.value + timedelta(seconds=120)),
        "diagnostic_readiness": readiness,
    }


@pytest.mark.parametrize("ambiguous_submission", (False, True))
def test_order_smoke_main_builds_epoch_free_plan_from_recorded_rest_evidence(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    ambiguous_submission: bool,
) -> None:
    """Exercise the real first-run CLI orchestration without strategy market inputs."""
    from dataclasses import replace

    from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime
    from gridlab.runtime.testnet_private_api import TestnetRestEvidence

    ticks = 0
    clock_base = DomainTime(datetime.now(timezone.utc))

    def clock() -> DomainTime:
        nonlocal ticks
        ticks += 1
        return DomainTime(clock_base.value + timedelta(milliseconds=ticks * 10))

    class _ClockDiscipline:
        def now(self) -> DomainTime:
            return clock()

        def require_placement_ready(self) -> None:
            return None

        def observe(self, _response, *, request_started_at):
            return SimpleNamespace(
                healthy=True,
                evidence_id=content_identity(
                    "recorded-diagnostic-clock-observation/v1", request_started_at
                ),
            )

        def report(self) -> dict[str, object]:
            return {
                "placement_ready": True,
                "calibration_evidence_id": content_identity(
                    "recorded-diagnostic-clock-calibration/v1", 1
                ),
                "corrected_residual_ms": 0,
                "calibration_quality": {
                    "sample_age_seconds": 0.1,
                    "sample_round_trip_ms": 10,
                    "uncertainty_ms": 5,
                    "validation_age_seconds": 0.1,
                    "validation_round_trip_ms": 10,
                    "validation_uncertainty_ms": 5,
                },
            }

    class _RecordedRestApi:
        def __init__(self) -> None:
            self.paths: list[str] = []

        def evidence(self, path: str, body: object) -> TestnetRestEvidence:
            self.paths.append(path)
            raw = json.dumps(body, separators=(",", ":"))
            return TestnetRestEvidence(
                method="GET",
                path=path,
                body=body,
                raw_payload=raw,
                received_at=clock(),
                status_code=200,
            )

        def server_time(self):
            return self.evidence(
                "/api/v3/time",
                {"serverTime": int(clock().value.timestamp() * 1000)},
            )

        def exchange_info(self, *, symbol: str):
            assert symbol == "BTCUSDT"
            return self.evidence(
                "/api/v3/exchangeInfo",
                {
                    "symbols": [
                        {
                            "symbol": symbol,
                            "status": "TRADING",
                            "isSpotTradingAllowed": True,
                            "permissions": ["SPOT"],
                            "orderTypes": ["LIMIT_MAKER"],
                            "filters": [
                                {
                                    "filterType": "PRICE_FILTER",
                                    "minPrice": "0.01",
                                    "maxPrice": "1000000",
                                    "tickSize": "0.01",
                                },
                                {
                                    "filterType": "LOT_SIZE",
                                    "minQty": "0.00001",
                                    "maxQty": "1000",
                                    "stepSize": "0.00001",
                                },
                                {
                                    "filterType": "MIN_NOTIONAL",
                                    "minNotional": "5",
                                },
                            ],
                        }
                    ]
                },
            )

        def open_orders(self, *, symbol: str | None = None):
            assert symbol == "BTCUSDT"
            return self.evidence("/api/v3/openOrders", [])

        def my_trades(self, *, symbol: str, order_id=None, from_id=None, limit=1000):
            assert symbol == "BTCUSDT"
            assert order_id is None
            assert from_id is None
            assert limit == 1000
            return self.evidence("/api/v3/myTrades", [])

        def account(self):
            return self.evidence(
                "/api/v3/account",
                {
                    "accountType": "SPOT",
                    "updateTime": int(_NOW.value.timestamp() * 1000),
                    "balances": [
                        {"asset": "BTC", "free": "0", "locked": "0"},
                        {"asset": "USDT", "free": "100", "locked": "0"},
                    ],
                },
            )

        def book_ticker(self, *, symbol: str):
            assert symbol == "BTCUSDT"
            return self.evidence(
                "/api/v3/ticker/bookTicker",
                {"symbol": symbol, "bidPrice": "100.49", "bidQty": "1", "askPrice": "100.50", "askQty": "1"},
            )

    class _CredentialProvider:
        def load(self, _environ=None) -> TestnetCredentialMaterial:
            return TestnetCredentialMaterial(
                api_key="recorded-testnet-key",
                api_secret="recorded-testnet-secret",
                credential_version="recorded-testnet-v1",
            )

    class _PrivateConnection:
        subscription_id = 1

        def close(self) -> None:
            return None

    class _PrivateClient:
        def __init__(self) -> None:
            self.connection = _PrivateConnection()

        def connect(self):
            return self.connection

        def close(self) -> None:
            return None

    api = _RecordedRestApi()
    discipline = _ClockDiscipline()
    sessions: list[object] = []
    monkeypatch.setattr(
        testnet_application,
        "_create_testnet_rest_api",
        lambda _credential, **_kwargs: (api, discipline, clock),
    )

    def fresh_run(config: TestnetApplicationConfig):
        configured = replace(config, credential_provider=_CredentialProvider())
        session = start_new_testnet_application(
            configured,
            clock=clock,
            monotonic=lambda: 0.0,
            public_record_pump_factory=lambda _config: pytest.fail(
                "order-smoke must not open the strategy public WebSocket"
            ),
            private_stream_client_factory=lambda _credential: _PrivateClient(),
        )
        sessions.append(session)
        return session

    result = application_main(
        ["plan-preview"],
        fresh_run_factory=fresh_run,
        clock=clock,
        environ={
            "GRIDLAB_TESTNET_MODE": "order-smoke",
            "GRIDLAB_TESTNET_DATABASE": str(tmp_path / "diagnostic-cli.sqlite3"),
            "GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT": "25",
        },
    )
    report = json.loads(capsys.readouterr().out)
    database = tmp_path / "diagnostic-cli.sqlite3"
    snapshot = SQLiteModeIsolatedRuntime.load_testnet_seed_snapshot(database)
    preview = SQLiteModeIsolatedRuntime.load_testnet_plan_preview(database)

    assert result == 0
    assert report["environment"] == "testnet"
    assert report["preview_digest"] == preview.preview_digest
    assert report["plan_confirmation_required"] is True
    assert report["start_confirmed"] is False
    assert snapshot.seed.active_epoch is None
    assert snapshot.seed.diagnostic_quote_evidence.path == "/api/v3/ticker/bookTicker"
    assert snapshot.seed.diagnostic_quote_evidence.request_started_at.value < (
        snapshot.seed.diagnostic_quote_evidence.response_received_at.value
    )
    assert len(preview.order_intents) == 1
    assert preview.order_intents[0].command_kind == "DIAGNOSTIC_LIMIT_ORDER"
    assert preview.order_intents[0].order_type == "LIMIT_MAKER"
    assert "/api/v3/account" in api.paths
    assert "/api/v3/openOrders" in api.paths
    assert "/api/v3/myTrades" in api.paths
    assert "/api/v3/exchangeInfo" in api.paths
    assert "/api/v3/ticker/bookTicker" in api.paths
    assert not any("klines" in path.lower() for path in api.paths)

    # Continue through the public CLI START boundary with fresh recorded REST
    # readiness, a digest-bound adapter, and the active-session dispatch seam.
    from gridlab.accounting.allocation import Account
    from gridlab.canonical.events import CanonicalEvent, EventSource
    from gridlab.runtime.contracts import (
        AdapterDispatchResult,
        CommandAcknowledgement,
        CommandDispatchObservation,
        IngressItemKind,
        RuntimeIngressItem,
        VenueOrderState,
    )
    from gridlab.runtime.testnet import managed_client_order_id

    session = sessions[0]
    active_sessions: list[object] = []
    open_existing = testnet_application._open_existing_testnet_application_session

    def open_existing_for_test(config, *, clock=None):
        reopened = open_existing(
            replace(config, credential_provider=_CredentialProvider()),
            clock=clock,
            monotonic=lambda: 0.0,
            public_record_pump_factory=lambda _config: pytest.fail(
                "diagnostic reopen must not open the strategy public WebSocket"
            ),
            private_stream_client_factory=lambda _credential: _PrivateClient(),
        )
        active_sessions.append(reopened)
        return reopened

    monkeypatch.setattr(
        testnet_application,
        "_open_existing_testnet_application_session",
        open_existing_for_test,
    )

    class _AcknowledgingAdapter:
        environment = "testnet"

        def __init__(self) -> None:
            self.calls = 0

        def dispatch(
            self,
            command,
            *,
            attempt_number,
            dispatched_at,
            follow_on_authorization=None,
        ):
            self.calls += 1
            assert command.command_kind.value == "DIAGNOSTIC_LIMIT_ORDER"
            runtime = active_sessions[-1].runtime
            binding = runtime.testnet_order_binding(managed_client_order_id(command))
            assert binding.venue_order_id is None
            assert runtime.allocation_projection().balance("USDT", Account.RESERVED) > 0
            if ambiguous_submission:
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
                venue_order_id="7001",
                venue_order_state=VenueOrderState.OPEN,
                observed_at=dispatched_at,
                reason="recorded_cli_start_acknowledgement",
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
            ingress_item = RuntimeIngressItem(
                schema_version="runtime-ingress-item/v1",
                kind=IngressItemKind.COMMAND_ACKNOWLEDGEMENT,
                event=event,
                command_observation=observation,
            )
            return AdapterDispatchResult(
                schema_version="runtime-adapter-dispatch-result/v1",
                command_id=command.command_id,
                transmitted=True,
                ingress_item=ingress_item,
                reason=observation.reason,
            )

    adapter = _AcknowledgingAdapter()
    adapter_factory_calls: list[dict[str, object]] = []

    def adapter_factory(*_args, **kwargs):
        adapter_factory_calls.append(kwargs)
        return adapter

    runner_calls: list[dict[str, object]] = []

    def session_runner(
        current_session,
        current_adapter,
        *,
        action,
        operator_id,
        clock,
        stop_command_applied,
    ):
        runtime = current_session.runtime
        runner_calls.append(
            {
                "action": action,
                "operator_id": operator_id,
                "stop_command_applied": stop_command_applied,
            }
        )
        assert current_session is active_sessions[-1]
        assert current_adapter is adapter
        assert action == "start"
        while runtime.process_next(committed_at=clock()) is not None:
            pass
        acknowledgement = runtime.dispatch_next(current_adapter, dispatched_at=clock())
        if ambiguous_submission:
            assert acknowledgement is None
            assert runtime.dispatch_next(current_adapter, dispatched_at=clock()) is None
            return {"lifecycle_action": "start", "started": True, "ambiguous": True}
        assert acknowledgement is not None
        receipt = runtime.admit_transport_observation(acknowledgement, committed_at=clock())
        assert receipt.admitted
        while runtime.process_next(committed_at=clock()) is not None:
            pass
        return {"lifecycle_action": "start", "started": True, "ambiguous": False}

    start_result = application_main(
        [
            "start",
            "--confirm-start",
            "--confirm-plan-digest",
            preview.preview_digest,
            "--operator-id",
            "local-testnet-operator",
        ],
        adapter_factory=adapter_factory,
        session_runner=session_runner,
        clock=clock,
        environ={
            "GRIDLAB_TESTNET_MODE": "order-smoke",
            "GRIDLAB_TESTNET_DATABASE": str(database),
            "GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT": "25",
        },
    )
    start_report = json.loads(capsys.readouterr().out)
    runtime = active_sessions[-1].runtime
    assert start_result == 0
    assert start_report["lifecycle_action"] == "start"
    assert adapter.calls == 1
    assert adapter_factory_calls[0]["confirmed_preview_digest"] == preview.preview_digest
    assert runner_calls == [
        {
            "action": "start",
            "operator_id": "local-testnet-operator",
            "stop_command_applied": False,
        }
    ]
    assert runtime.testnet_budget_snapshot().placement_intents == 1
    if ambiguous_submission:
        unknown = [
            state for state in runtime.command_states()
            if state.lifecycle.value == "OUTCOME_UNKNOWN"
        ]
        assert len(unknown) == 1
        assert runtime.testnet_budget_snapshot().stop_reason == "testnet_command_outcome_unknown"
    else:
        assert runtime.testnet_budget_snapshot().open_managed_orders == 1


def test_testnet_exposure_cli_requires_an_exact_plan_digest_before_opening_runtime(
    tmp_path: Path,
) -> None:
    database = tmp_path / "existing-testnet.sqlite3"
    database.touch()
    opened = []

    with pytest.raises(SystemExit):
        application_main(
            ["start", "--confirm-start"],
            runtime_factory=lambda _config: opened.append(True),
            environ={"GRIDLAB_TESTNET_DATABASE": str(database)},
        )
    assert opened == []


def test_testnet_restart_refuses_without_explicit_runtime_plan_continuation(
    tmp_path: Path,
) -> None:
    from gridlab.runtime.testnet import TestnetPlanPreview

    config = TestnetApplicationConfig(database_path=tmp_path / "restart.sqlite3")
    preview = TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=content_identity("restart-epoch", 1),
        symbol="BTCUSDT",
        generation_id=content_identity("restart-generation", 1),
        venue_rules_id=content_identity("restart-rules", 1),
        rung_count=1,
        gross_base=ExactDecimal.parse("0.1", kind="base_quantity"),
        gross_quote=ExactDecimal.parse("10", kind="quote_quantity"),
        previewed_at=_NOW,
        expires_at=DomainTime(_NOW.value + timedelta(seconds=120)),
    )

    class _Runtime:
        testnet_plan_preview = preview

        def __init__(self) -> None:
            self.operator_calls = 0

        def projection(self):
            return SimpleNamespace(run_id=content_identity("restart-run", 1))

        def admit_operator_command(self, *_args, **_kwargs):
            self.operator_calls += 1
            raise AssertionError("restart must fail before applying START without continuation")

    runtime = _Runtime()
    with pytest.raises(RuntimeError, match="explicit same-plan Testnet continuation"):
        TestnetApplicationControl(config=config, clock=lambda: _NOW).invoke(
            runtime,
            action="restart",
            operator_id="operator-1",
            confirmed=True,
            confirmed_plan_digest=preview.preview_digest,
        )
    assert runtime.operator_calls == 0


def test_testnet_start_refuses_runtime_without_fresh_safety_evaluator(
    tmp_path: Path,
) -> None:
    from gridlab.runtime.testnet import TestnetPlanPreview

    config = TestnetApplicationConfig(database_path=tmp_path / "safety-required.sqlite3")
    preview = TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=content_identity("safety-required-epoch", 1),
        symbol="BTCUSDT",
        generation_id=content_identity("safety-required-generation", 1),
        venue_rules_id=content_identity("safety-required-rules", 1),
        rung_count=1,
        gross_base=ExactDecimal.parse("0.1", kind="base_quantity"),
        gross_quote=ExactDecimal.parse("10", kind="quote_quantity"),
        previewed_at=_NOW,
        expires_at=DomainTime(_NOW.value + timedelta(seconds=120)),
    )

    class _Runtime:
        testnet_plan_preview = preview

        def __init__(self) -> None:
            self.operator_calls = 0

        def testnet_safety_accounting_snapshot(self, *, at):
            raise AssertionError("the launcher must provide current typed safety evidence")

        def admit_operator_command(self, *_args, **_kwargs):
            self.operator_calls += 1
            raise AssertionError("START must not be admitted without current safety evidence")

    runtime = _Runtime()
    with pytest.raises(RuntimeError, match="fresh typed current-safety evaluator"):
        TestnetApplicationControl(config=config, clock=lambda: _NOW).invoke(
            runtime,
            action="start",
            operator_id="operator-1",
            confirmed=True,
            confirmed_plan_digest=preview.preview_digest,
        )
    assert runtime.operator_calls == 0


def test_testnet_restart_confirms_start_then_continues_same_plan_after_preview_expiry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gridlab.runtime.testnet_application as testnet_application
    from gridlab.runtime.isolated import OperatorCommandLifecycle
    from gridlab.runtime.testnet import TestnetPlanAuthorization, TestnetPlanPreview

    config = TestnetApplicationConfig(database_path=tmp_path / "restart-continuation.sqlite3")
    preview = TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=content_identity("restart-continuation-epoch", 1),
        symbol="BTCUSDT",
        generation_id=content_identity("restart-continuation-generation", 1),
        venue_rules_id=content_identity("restart-continuation-rules", 1),
        rung_count=1,
        gross_base=ExactDecimal.parse("0.1", kind="base_quantity"),
        gross_quote=ExactDecimal.parse("10", kind="quote_quantity"),
        previewed_at=DomainTime(_NOW.value - timedelta(minutes=3)),
        expires_at=DomainTime(_NOW.value - timedelta(minutes=1)),
    )

    class _Runtime:
        testnet_plan_preview = preview

        def __init__(self) -> None:
            self.operator_requests = []
            self.continuation_calls = []
            self.testnet_plan_authorization = None

        def projection(self):
            return SimpleNamespace(run_id=content_identity("restart-continuation-run", 1))

        def admit_operator_command(self, request, *, admitted_at):
            self.operator_requests.append(request)
            return SimpleNamespace(
                admitted=True,
                command_id=request.command_id,
                lifecycle=OperatorCommandLifecycle.PREVIEW_ISSUED,
                refusal_reason=None,
            )

        def confirm_operator_command(self, command_id, *, confirmed_at):
            return SimpleNamespace(
                admitted=True,
                command_id=command_id,
                lifecycle=OperatorCommandLifecycle.APPLIED,
                refusal_reason=None,
            )

        def continue_testnet_plan(self, *, preview_digest, operator_id, continued_at):
            self.continuation_calls.append((preview_digest, operator_id, continued_at))
            authorization_id = content_identity(
                "testnet-plan-authorization/v1",
                {
                    "preview_digest": preview_digest,
                    "operator_id": operator_id,
                    "confirmed_at": continued_at.identity_payload(),
                },
            )
            authorization = TestnetPlanAuthorization(
                schema_version="testnet-plan-authorization/v1",
                authorization_id=authorization_id,
                preview_digest=preview_digest,
                epoch_id=preview.epoch_id,
                generation_id=preview.generation_id,
                operator_id=operator_id,
                confirmed_at=continued_at,
                expires_at=DomainTime(continued_at.value + timedelta(seconds=30)),
            )
            self.testnet_plan_authorization = authorization
            return authorization

    runtime = _Runtime()
    monkeypatch.setattr(
        testnet_application,
        "testnet_application_evidence_report",
        lambda _config, _runtime, *, lifecycle_action, **_kwargs: {
            "lifecycle_action": lifecycle_action
        },
    )

    report = TestnetApplicationControl(config=config, clock=lambda: _NOW).invoke(
        runtime,
        action="restart",
        operator_id="operator-1",
        confirmed=True,
        confirmed_plan_digest=preview.preview_digest,
    )

    assert report["lifecycle_action"] == "restart"
    assert report["restart_recovered"] is True
    assert runtime.operator_requests[-1].kind.value == "START"
    assert runtime.continuation_calls == [
        (preview.preview_digest, "operator-1", _NOW)
    ]
    assert runtime.testnet_plan_authorization.covers(
        epoch_id=preview.epoch_id,
        generation_id=preview.generation_id,
        at=_NOW,
    )

    failed_runtime = _Runtime()

    def fail_continuation(**_kwargs):
        raise RuntimeError("fresh restart reconciliation failed")

    failed_runtime.continue_testnet_plan = fail_continuation
    with pytest.raises(RuntimeError, match="fresh restart reconciliation failed"):
        TestnetApplicationControl(config=config, clock=lambda: _NOW).invoke(
            failed_runtime,
            action="restart",
            operator_id="operator-1",
            confirmed=True,
            confirmed_plan_digest=preview.preview_digest,
        )
    assert [request.kind.value for request in failed_runtime.operator_requests] == [
        "START",
        "OPERATOR_STOP",
    ]
    assert failed_runtime.testnet_plan_authorization is None


def test_failed_start_confirmation_never_admits_or_dispatches_initial_orders(
    tmp_path: Path,
) -> None:
    from gridlab.runtime.isolated import OperatorCommandLifecycle
    from gridlab.runtime.testnet import TestnetPlanAuthorization, TestnetPlanPreview
    from gridlab.runtime.testnet_application import TestnetApplicationStartupSession

    config = TestnetApplicationConfig(database_path=tmp_path / "failed-start.sqlite3")
    preview = TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=content_identity("failed-start-epoch/v1", 1),
        symbol="BTCUSDT",
        generation_id=content_identity("failed-start-generation/v1", 1),
        venue_rules_id=content_identity("failed-start-rules/v1", 1),
        rung_count=1,
        gross_base=ExactDecimal.parse("0.1", kind="base_quantity"),
        gross_quote=ExactDecimal.parse("10", kind="quote_quantity"),
        previewed_at=_NOW,
        expires_at=DomainTime(_NOW.value + timedelta(seconds=120)),
    )

    class _Resource:
        def close(self):
            return None

    class _Runtime:
        testnet_plan_preview = preview
        testnet_plan_authorization = None

        def __init__(self) -> None:
            self.requests = []
            self.admission_calls = 0
            self.transport_calls = 0

        def projection(self):
            return SimpleNamespace(run_id=content_identity("failed-start-run/v1", 1))

        def testnet_budget_snapshot(self):
            raise AssertionError("failed START must not read or start the active session")

        def admit_operator_command(self, request, *, admitted_at):
            self.requests.append(request)
            return SimpleNamespace(
                admitted=True,
                command_id=request.command_id,
                lifecycle=OperatorCommandLifecycle.PREVIEW_ISSUED,
                refusal_reason=None,
            )

        def confirm_operator_command(self, command_id, *, confirmed_at):
            return SimpleNamespace(
                admitted=False,
                command_id=command_id,
                lifecycle=OperatorCommandLifecycle.PREVIEW_ISSUED,
                refusal_reason="synthetic confirmation failure",
            )

        def admit_testnet_initial_orders(self, **kwargs):
            self.admission_calls += 1
            return (object(),)

    runtime = _Runtime()
    session = TestnetApplicationStartupSession(
        runtime=runtime,
        config=config,
        credential=object(),
        rest_api=object(),
        market_pump=_Resource(),
        private_client=object(),
        private_connection=_Resource(),
        market_ingress=object(),
        active_market_generation=object(),
        latest_closed_klines=(),
        venue_rules=object(),
    )
    adapter_calls = []

    with pytest.raises(RuntimeError, match="confirmation did not apply"):
        application_main(
            [
                "start",
                "--confirm-start",
                "--confirm-plan-digest",
                preview.preview_digest,
            ],
            runtime_factory=lambda _config: session,
            adapter_factory=lambda *_args, **_kwargs: adapter_calls.append(True),
            clock=lambda: _NOW,
            environ={"GRIDLAB_TESTNET_DATABASE": str(config.database_path)},
        )

    assert runtime.admission_calls == 0
    assert runtime.transport_calls == 0
    assert adapter_calls == []


@pytest.mark.parametrize("interrupt", [False, True])
def test_testnet_cli_runner_uses_confirmed_active_clock_and_cancel_after_expiry(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    interrupt: bool,
) -> None:
    from dataclasses import replace

    from gridlab.runtime.isolated import OperatorCommandLifecycle, SQLiteModeIsolatedRuntime
    from gridlab.runtime.testnet import TestnetPlanPreview
    from gridlab.runtime.testnet_application import (
        TestnetApplicationStartupSession,
        run_testnet_active_session,
    )
    import gridlab.runtime.testnet_application as testnet_application

    database = tmp_path / "runner.sqlite3"
    preview = TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=content_identity("runner-epoch", 1),
        symbol="BTCUSDT",
        generation_id=content_identity("runner-generation", 1),
        venue_rules_id=content_identity("runner-rules", 1),
        rung_count=1,
        gross_base=ExactDecimal.parse("0.1", kind="base_quantity"),
        gross_quote=ExactDecimal.parse("10", kind="quote_quantity"),
        previewed_at=_NOW,
        expires_at=DomainTime(_NOW.value + timedelta(seconds=120)),
    )
    authorization = replace(
        _legacy_testnet_plan_authorization(preview, operator_id="operator-1"),
        expires_at=DomainTime(_NOW.value + timedelta(milliseconds=500)),
    )
    active_clock = [_NOW.value]

    def clock() -> DomainTime:
        return DomainTime(active_clock[0])

    class _Resource:
        def __init__(self) -> None:
            self.poll_count = 0

        def poll(self, *, timeout_seconds):
            self.poll_count += 1
            return None

        def close(self):
            return None

    class _Adapter:
        def __init__(self) -> None:
            self.commands: list[tuple[str, DomainTime]] = []

        def dispatch(self, command, *, attempt_number, dispatched_at):
            assert attempt_number == 1
            if command == "PLACE":
                assert dispatched_at.value < authorization.expires_at.value
            elif command == "CANCEL":
                assert dispatched_at.value >= authorization.expires_at.value
            else:
                raise AssertionError("the runner must dispatch only runtime-provided commands")
            self.commands.append((command, dispatched_at))

    class _Runtime:
        testnet_plan_preview = preview
        testnet_plan_authorization = authorization

        def __init__(self) -> None:
            self.active_since = None
            self.stopped = False
            self.placement_pending = True
            self.cancel_pending = False
            self.open_managed_orders = 0
            self.command_requests = []
            self.dispatch_calls = []

        def projection(self):
            return SimpleNamespace(
                run_id=content_identity("runner-run", 1),
                dispatch_interlock_active=self.stopped,
            )

        def admit_operator_command(self, request, *, admitted_at):
            self.command_requests.append(request)
            return SimpleNamespace(
                admitted=True,
                command_id=request.command_id,
                lifecycle=OperatorCommandLifecycle.PREVIEW_ISSUED,
                refusal_reason=None,
                preview=SimpleNamespace(availability=PreviewAvailability.PREVIEW_REQUIRED),
            )

        def confirm_operator_command(self, command_id, *, confirmed_at):
            request = next(item for item in self.command_requests if item.command_id == command_id)
            if request.kind.value == "START":
                self.active_since = confirmed_at
            else:
                self.stopped = True
                self.cancel_pending = self.open_managed_orders > 0
            return SimpleNamespace(
                admitted=True,
                command_id=command_id,
                lifecycle=OperatorCommandLifecycle.APPLIED,
                refusal_reason=None,
                preview=SimpleNamespace(availability=PreviewAvailability.PREVIEW_REQUIRED),
            )

        def admit_testnet_initial_orders(self, *, preview_digest, operator_id, committed_at):
            assert self.active_since == committed_at == _NOW
            return (object(),)

        def testnet_budget_snapshot(self):
            return SimpleNamespace(
                effective_limits=SimpleNamespace(active_duration_seconds=1),
                active_since=self.active_since,
                open_managed_orders=self.open_managed_orders,
                placement_intents=1,
                cumulative_submitted_quote_notional=ExactDecimal.parse(
                    "10", kind="quote_quantity"
                ),
                managed_capital_quote_equivalent=ExactDecimal.parse(
                    "15", kind="quote_quantity"
                ),
                stop_reason=None,
            )

        def process_next(self, *, committed_at):
            return None

        def dispatch_next(self, adapter, *, dispatched_at):
            self.dispatch_calls.append((adapter, dispatched_at, self.stopped))
            if not self.stopped and self.placement_pending:
                self.placement_pending = False
                self.open_managed_orders = 1
                adapter.dispatch("PLACE", attempt_number=1, dispatched_at=dispatched_at)
                return object()
            if self.stopped and self.cancel_pending:
                self.cancel_pending = False
                self.open_managed_orders = 0
                adapter.dispatch("CANCEL", attempt_number=1, dispatched_at=dispatched_at)
                return object()
            return None

        def testnet_unmanaged_balance_deltas(self):
            return ()

        def testnet_account_reconciliation_status(self, *, at):
            return SimpleNamespace(
                ready=True,
                reason=None,
                snapshot_identity=content_identity("runner-account-snapshot", 1),
                observed_at=at,
            )

        def testnet_recovery_status(self, *, at):
            account_status = self.testnet_account_reconciliation_status(at=at)
            return SimpleNamespace(
                ready=(self.open_managed_orders == 0 and account_status.ready),
                open_managed_orders=self.open_managed_orders,
                unresolved_command_ids=(),
                account_reconciliation=account_status,
            )

    runtime = _Runtime()
    resource = _Resource()
    session_config = TestnetApplicationConfig(database_path=database, active_duration_seconds=1)
    session = TestnetApplicationStartupSession(
        runtime=runtime,
        config=session_config,
        credential=object(),
        rest_api=object(),
        market_pump=resource,
        private_client=_Resource(),
        private_connection=_Resource(),
        market_ingress=object(),
        active_market_generation=object(),
        latest_closed_klines=(),
        venue_rules=object(),
        private_stream_client=_Resource(),
        private_frame_pump=_Resource(),
    )
    adapter = _Adapter()
    monkeypatch.setattr(
        testnet_application,
        "reopen_testnet_application",
        lambda *_args, **_kwargs: runtime,
    )
    monkeypatch.setattr(
        testnet_application,
        "testnet_application_evidence_report",
        lambda _config, _runtime, *, lifecycle_action, **_kwargs: {
            "lifecycle_action": lifecycle_action
        },
    )
    monkeypatch.setattr(
        SQLiteModeIsolatedRuntime,
        "load_testnet_recovery_targets",
        staticmethod(lambda _path: ()),
    )

    def sleep(_seconds: float) -> None:
        active_clock[0] += timedelta(seconds=1)

    interrupt_checks = 0

    def stop_requested() -> bool:
        nonlocal interrupt_checks
        interrupt_checks += 1
        if interrupt and interrupt_checks == 2:
            active_clock[0] += timedelta(seconds=1)
            return True
        return False

    def run_session(supplied_session, supplied_adapter, **kwargs):
        return run_testnet_active_session(
            supplied_session,
            supplied_adapter,
            sleep=sleep,
            stop_requested=stop_requested if interrupt else (lambda: False),
            **kwargs,
        )

    result = application_main(
        [
            "start",
            "--confirm-start",
            "--confirm-plan-digest",
            preview.preview_digest,
            "--operator-id",
            "operator-1",
        ],
        runtime_factory=lambda _config: session,
        adapter_factory=lambda *_args, **_kwargs: adapter,
        session_runner=run_session,
        clock=clock,
        environ={
            "GRIDLAB_TESTNET_DATABASE": str(database),
            "GRIDLAB_TESTNET_ACTIVE_SECONDS": "1",
        },
    )
    report = json.loads(capsys.readouterr().out)

    assert result == 0
    assert [request.kind.value for request in runtime.command_requests] == [
        "START",
        "OPERATOR_STOP",
    ]
    assert runtime.active_since == _NOW
    assert resource.poll_count > 0
    assert [command for command, _at in adapter.commands] == ["PLACE", "CANCEL"]
    assert adapter.commands[1][1].value > authorization.expires_at.value
    assert all(call[0] is adapter for call in runtime.dispatch_calls)
    assert report["stop_reason"] == (
        "operator_interrupt" if interrupt else "active_window_expired"
    )
    assert report["stop_reconciliation"]["complete"] is True


@pytest.mark.parametrize(
    ("failure", "expected_complete"),
    [
        ("clean", True),
        ("unmanaged_unchanged", True),
        ("open_order", False),
        ("unresolved", False),
        ("unmanaged_delta", False),
        ("unmanaged_locked_delta", False),
        ("account_divergence", False),
        ("overlap_failure", False),
    ],
)
def test_testnet_stop_runner_reports_only_clean_reconciliation_complete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    expected_complete: bool,
) -> None:
    from gridlab.runtime.isolated import OperatorCommandLifecycle, SQLiteModeIsolatedRuntime
    from gridlab.runtime.testnet_application import (
        TestnetApplicationStartupSession,
        run_testnet_active_session,
    )
    import gridlab.runtime.testnet_application as testnet_application

    class _Resource:
        def poll(self, *, timeout_seconds):
            return None

        def close(self):
            return None

    class _Runtime:
        def __init__(self) -> None:
            self.stopped = False

        def projection(self):
            return SimpleNamespace(
                run_id=content_identity("stop-run", 1),
                dispatch_interlock_active=self.stopped,
            )

        def admit_operator_command(self, request, *, admitted_at):
            return SimpleNamespace(
                admitted=True,
                command_id=request.command_id,
                lifecycle=OperatorCommandLifecycle.PREVIEW_ISSUED,
                refusal_reason=None,
                preview=SimpleNamespace(availability=PreviewAvailability.PREVIEW_REQUIRED),
            )

        def confirm_operator_command(self, command_id, *, confirmed_at):
            self.stopped = True
            return SimpleNamespace(
                admitted=True,
                command_id=command_id,
                lifecycle=OperatorCommandLifecycle.APPLIED,
                refusal_reason=None,
                preview=SimpleNamespace(availability=PreviewAvailability.PREVIEW_REQUIRED),
            )

        def testnet_budget_snapshot(self):
            return SimpleNamespace(
                effective_limits=SimpleNamespace(active_duration_seconds=1),
                active_since=None,
                open_managed_orders=1 if failure == "open_order" else 0,
                placement_intents=0,
                cumulative_submitted_quote_notional=ExactDecimal.parse(
                    "0", kind="quote_quantity"
                ),
                managed_capital_quote_equivalent=ExactDecimal.parse(
                    "5", kind="quote_quantity"
                ),
                stop_reason="operator_stop",
            )

        def dispatch_next(self, adapter, *, dispatched_at):
            return None

        def testnet_unmanaged_balance_deltas(self):
            if failure == "unmanaged_unchanged":
                return (
                    SimpleNamespace(
                        free_change=ExactDecimal.parse("0", kind="native_asset_quantity"),
                        locked_change=ExactDecimal.parse("0", kind="native_asset_quantity"),
                    ),
                )
            if failure == "unmanaged_delta":
                return (
                    SimpleNamespace(
                        free_change=ExactDecimal.parse("0.5", kind="native_asset_quantity"),
                        locked_change=ExactDecimal.parse("0", kind="native_asset_quantity"),
                    ),
                )
            if failure == "unmanaged_locked_delta":
                return (
                    SimpleNamespace(
                        free_change=ExactDecimal.parse("0", kind="native_asset_quantity"),
                        locked_change=ExactDecimal.parse("0.25", kind="native_asset_quantity"),
                    ),
                )
            return ()

        def testnet_account_reconciliation_status(self, *, at):
            ready = failure != "account_divergence"
            return SimpleNamespace(
                ready=ready,
                reason=None if ready else "testnet_account_snapshot_allocation_divergence",
                snapshot_identity=content_identity("stop-account-snapshot", failure),
                observed_at=at,
            )

        def testnet_recovery_status(self, *, at):
            account_status = self.testnet_account_reconciliation_status(at=at)
            unresolved = (content_identity("stop-unresolved-command", 1),) if failure == "unresolved" else ()
            open_orders = 1 if failure == "open_order" else 0
            return SimpleNamespace(
                ready=(open_orders == 0 and not unresolved and account_status.ready),
                open_managed_orders=open_orders,
                unresolved_command_ids=unresolved,
                account_reconciliation=account_status,
            )

    runtime = _Runtime()
    config = TestnetApplicationConfig(database_path=tmp_path / f"{failure}.sqlite3")
    session = TestnetApplicationStartupSession(
        runtime=runtime,
        config=config,
        credential=object(),
        rest_api=object(),
        market_pump=_Resource(),
        private_client=_Resource(),
        private_connection=_Resource(),
        market_ingress=object(),
        active_market_generation=object(),
        latest_closed_klines=(),
        venue_rules=object(),
        private_stream_client=_Resource(),
        private_frame_pump=_Resource(),
    )
    monkeypatch.setattr(
        testnet_application,
        "testnet_application_evidence_report",
        lambda _config, _runtime, *, lifecycle_action, **_kwargs: {
            "lifecycle_action": lifecycle_action
        },
    )
    monkeypatch.setattr(
        SQLiteModeIsolatedRuntime,
        "load_testnet_recovery_targets",
        staticmethod(
            lambda _path: (object(),) if failure == "unresolved" else ()
        ),
    )
    if failure == "overlap_failure":
        monkeypatch.setattr(
            testnet_application,
            "reopen_testnet_application",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                RuntimeError("synthetic REST overlap failure")
            ),
        )
    else:
        monkeypatch.setattr(
            testnet_application,
            "reopen_testnet_application",
            lambda *_args, **_kwargs: runtime,
        )

    report = run_testnet_active_session(
        session,
        object(),
        action="stop",
        operator_id="operator-1",
        clock=lambda: _NOW,
    )

    assert report["stop_reconciliation"]["complete"] is expected_complete
    if failure == "clean":
        assert report["stop_reconciliation"]["unmanaged_balance_deltas"] == 0
        assert report["stop_reconciliation"]["unmanaged_balance_assets_examined"] == 0
        assert report["stop_reconciliation"]["account_reconciliation"]["ready"] is True
    if failure == "unmanaged_unchanged":
        assert report["stop_reconciliation"]["unmanaged_balance_deltas"] == 0
        assert report["stop_reconciliation"]["unmanaged_balance_assets_examined"] == 1
    if failure in {"unmanaged_delta", "unmanaged_locked_delta"}:
        assert report["stop_reconciliation"]["unmanaged_balance_deltas"] == 1
    if failure == "account_divergence":
        assert (
            report["stop_reconciliation"]["account_reconciliation"]["reason"]
            == "testnet_account_snapshot_allocation_divergence"
        )


def test_testnet_cli_start_stop_use_explicit_durable_operator_confirmation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from gridlab.runtime.isolated import OperatorCommandLifecycle
    from gridlab.runtime.testnet import TestnetPlanAuthorization, TestnetPlanPreview

    config = TestnetApplicationConfig(database_path=tmp_path / "testnet.sqlite3")
    preview = TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=content_identity("testnet-control-epoch/v1", 1),
        symbol="BTCUSDT",
        generation_id=content_identity("testnet-control-generation/v1", 1),
        venue_rules_id=content_identity("testnet-control-rules/v1", 1),
        rung_count=1,
        gross_base=ExactDecimal.parse("0.1", kind="base_quantity"),
        gross_quote=ExactDecimal.parse("10", kind="quote_quantity"),
        previewed_at=_NOW,
        expires_at=DomainTime(_NOW.value + timedelta(seconds=120)),
    )

    class _Runtime:
        def __init__(self) -> None:
            self.testnet_context = SimpleNamespace(
                account_scope_id=content_identity("test-scope", 1),
                generation_id=content_identity("test-generation", 1),
                allocation_id=content_identity("test-allocation", 1),
            )
            self.requests = []
            self.testnet_plan_preview = preview
            self.testnet_plan_authorization = _legacy_testnet_plan_authorization(
                preview,
                operator_id="operator-1",
            )
            self.admitted_preview_digests = []

        def projection(self):
            return SimpleNamespace(
                run_id=content_identity("test-run", 1),
                runtime_phase=SimpleNamespace(value="READY"),
                safety_posture=SimpleNamespace(value="NORMAL"),
            )

        def testnet_budget_snapshot(self):
            return SimpleNamespace(
                effective_limits=config.runtime_limits(),
                placement_intents=0,
                cumulative_submitted_quote_notional=ExactDecimal.parse(
                    "0", kind="quote_quantity"
                ),
                open_managed_orders=0,
                managed_capital_quote_equivalent=ExactDecimal.parse(
                    "0", kind="quote_quantity"
                ),
                active_since=None,
                stop_reason=None,
            )

        def admit_operator_command(self, request, *, admitted_at):
            self.requests.append(request)
            return SimpleNamespace(
                admitted=True,
                command_id=request.command_id,
                lifecycle=OperatorCommandLifecycle.PREVIEW_ISSUED,
                refusal_reason=None,
                preview=SimpleNamespace(availability=PreviewAvailability.PREVIEW_REQUIRED),
            )

        def confirm_operator_command(self, command_id, *, confirmed_at):
            return SimpleNamespace(
                admitted=True,
                command_id=command_id,
                lifecycle=OperatorCommandLifecycle.APPLIED,
                refusal_reason=None,
                preview=SimpleNamespace(availability=PreviewAvailability.PREVIEW_REQUIRED),
            )

        def admit_testnet_initial_orders(self, *, preview_digest, operator_id, committed_at):
            self.admitted_preview_digests.append((preview_digest, operator_id, committed_at))
            return (object(),)

    runtime = _Runtime()
    main_env = {"GRIDLAB_TESTNET_DATABASE": str(config.database_path)}
    result = application_main(
        [
            "start",
            "--confirm-start",
            "--confirm-plan-digest",
            preview.preview_digest,
            "--operator-id",
            "operator-1",
        ],
        runtime_factory=lambda _config: runtime,
        clock=lambda: _NOW,
        environ=main_env,
    )
    assert result == 0
    start_report = json.loads(capsys.readouterr().out)
    assert start_report["lifecycle_action"] == "start"
    assert start_report["operator_command"]["lifecycle"] == "APPLIED"
    assert runtime.requests[-1].kind.value == "START"
    assert runtime.admitted_preview_digests == [
        (preview.preview_digest, "operator-1", _NOW)
    ]
    with pytest.raises(ValueError, match="does not match the persisted Testnet preview"):
        TestnetApplicationControl(config=config, clock=lambda: _NOW).invoke(
            runtime,
            action="start",
            operator_id="operator-1",
            confirmed=True,
            confirmed_plan_digest=content_identity("wrong-testnet-plan", 1),
        )
    assert len(runtime.admitted_preview_digests) == 1
    fresh_runtime = _Runtime()
    fresh_calls = []
    result = application_main(
        [
            "start",
            "--confirm-start",
            "--confirm-plan-digest",
            preview.preview_digest,
            "--operator-id",
            "operator-1",
        ],
        fresh_run_factory=lambda supplied_config: (
            fresh_calls.append(supplied_config) or fresh_runtime
        ),
        clock=lambda: _NOW,
        environ=main_env,
    )
    fresh_report = json.loads(capsys.readouterr().out)
    assert result == 0
    assert fresh_calls == [config]
    assert fresh_report["lifecycle_action"] == "start"
    assert fresh_runtime.requests[-1].kind.value == "START"
    config.database_path.touch()
    with pytest.raises(ValueError, match="explicit --confirm-stop"):
        TestnetApplicationControl(config=config, clock=lambda: _NOW).invoke(
            runtime,
            action="stop",
            operator_id="operator-1",
            confirmed=False,
        )
    result = application_main(
        ["stop", "--confirm-stop", "--operator-id", "operator-1"],
        runtime_factory=lambda _config: runtime,
        clock=lambda: _NOW,
        environ=main_env,
    )
    assert result == 0
    stop_report = json.loads(capsys.readouterr().out)
    assert stop_report["lifecycle_action"] == "stop"
    assert runtime.requests[-1].kind.value == "OPERATOR_STOP"
    assert runtime.requests[-1].disposition is StopDisposition.RETAIN_HOLDING


def test_testnet_order_smoke_cli_uses_confirmed_canonical_plan_admission(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gridlab.runtime.testnet_application as testnet_application
    from gridlab.runtime.isolated import OperatorCommandLifecycle
    from gridlab.runtime.testnet import TestnetPlanPreview

    preview = TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=content_identity("testnet-smoke-epoch/v1", 1),
        symbol="BTCUSDT",
        generation_id=content_identity("testnet-smoke-generation/v1", 1),
        venue_rules_id=content_identity("testnet-smoke-rules/v1", 1),
        rung_count=1,
        gross_base=ExactDecimal.parse("0.001", kind="base_quantity"),
        gross_quote=ExactDecimal.parse("10", kind="quote_quantity"),
        previewed_at=_NOW,
        expires_at=DomainTime(_NOW.value + timedelta(seconds=120)),
    )

    class _Runtime:
        testnet_plan_preview = preview
        testnet_plan_authorization = _legacy_testnet_plan_authorization(
            preview,
            operator_id="smoke-operator",
        )

        def __init__(self) -> None:
            self.operator_requests = []
            self.admission_calls = []

        def projection(self):
            return SimpleNamespace(run_id=content_identity("testnet-smoke-run", 1))

        def admit_operator_command(self, request, *, admitted_at):
            self.operator_requests.append(request)
            return SimpleNamespace(
                admitted=True,
                command_id=request.command_id,
                lifecycle=OperatorCommandLifecycle.PREVIEW_ISSUED,
                refusal_reason=None,
            )

        def confirm_operator_command(self, command_id, *, confirmed_at):
            return SimpleNamespace(
                admitted=True,
                command_id=command_id,
                lifecycle=OperatorCommandLifecycle.APPLIED,
                refusal_reason=None,
            )

        def admit_testnet_initial_orders(self, **kwargs):
            self.admission_calls.append(kwargs)
            return (object(),)

    runtime = _Runtime()
    observed_configs = []
    monkeypatch.setattr(
        testnet_application,
        "testnet_application_evidence_report",
        lambda config, _runtime, *, lifecycle_action, **_kwargs: {
            "lifecycle_action": lifecycle_action
        },
    )

    result = application_main(
        [
            "start",
            "--confirm-start",
            "--confirm-plan-digest",
            preview.preview_digest,
            "--operator-id",
            "smoke-operator",
        ],
        runtime_factory=lambda config: observed_configs.append(config) or runtime,
        clock=lambda: _NOW,
        environ={
            "GRIDLAB_TESTNET_MODE": "order-smoke",
            "GRIDLAB_TESTNET_DATABASE": str(tmp_path / "smoke.sqlite3"),
        },
    )

    assert result == 0
    assert json.loads(capsys.readouterr().out)["lifecycle_action"] == "start"
    assert len(observed_configs) == 1
    limits = observed_configs[0].runtime_limits()
    assert limits.purpose == "order_lifecycle_smoke"
    assert limits.max_open_managed_orders == 1
    assert limits.max_new_placement_intents == 2
    assert limits.max_order_quote_notional.decimal == Decimal("25")
    assert limits.max_cumulative_quote_notional.decimal == Decimal("50")
    assert limits.max_managed_capital_quote_equivalent.decimal == Decimal("55")
    assert limits.active_duration_seconds == 300
    assert runtime.operator_requests[-1].kind.value == "START"
    assert runtime.admission_calls == [
        {
            "preview_digest": preview.preview_digest,
            "operator_id": "smoke-operator",
            "committed_at": _NOW,
        }
    ]


def test_testnet_restart_collects_order_cursor_and_account_overlap_before_reopen(
    tmp_path: Path,
) -> None:
    from gridlab.runtime.testnet import TestnetAccountMarker
    from gridlab.runtime.testnet_private_api import TestnetRestEvidence
    from gridlab.runtime.testnet_reconciliation import TestnetRestOverlapEvidence

    config = TestnetApplicationConfig(database_path=tmp_path / "persisted.sqlite3")
    scope_id = content_identity("recovery-scope", 1)
    generation_id = content_identity("recovery-generation", 1)
    prior_marker = TestnetAccountMarker(
        schema_version="testnet-account-marker/v1",
        account_type="SPOT",
        update_time_ms=int(_NOW.value.timestamp() * 1000) - 1000,
        known_order_ids=(),
        balances_digest=content_identity("recovery-balances", 1),
    )
    account_payload = {
        "accountType": "SPOT",
        "updateTime": int(_NOW.value.timestamp() * 1000),
        "balances": [
            {"asset": "BTC", "free": "0", "locked": "0"},
            {"asset": "USDT", "free": "100", "locked": "0"},
        ],
    }
    account_raw = json.dumps(account_payload, separators=(",", ":"))
    trade_payload = [
        {
            "symbol": "BTCUSDT",
            "id": 0,
            "orderId": 10,
            "orderListId": -1,
            "price": "100",
            "qty": "0.001",
            "quoteQty": "0.1",
            "commission": "0",
            "commissionAsset": "",
            "time": int(_NOW.value.timestamp() * 1000) - 1000,
            "isBuyer": True,
            "isMaker": True,
            "isBestMatch": True,
        }
    ]
    trade_raw = json.dumps(trade_payload, separators=(",", ":"))

    class _RuntimeAPI:
        captured = None

        @classmethod
        def load_testnet_seed_snapshot(cls, _path):
            return SimpleNamespace(
                context=SimpleNamespace(
                    account_scope_id=scope_id,
                    generation_id=generation_id,
                ),
                seed=SimpleNamespace(
                    active_epoch=SimpleNamespace(
                        configuration=SimpleNamespace(symbol="BTCUSDT")
                    )
                ),
            )

        @classmethod
        def load_latest_testnet_account_marker(cls, _path):
            return prior_marker

        @classmethod
        def load_testnet_recovery_targets(cls, _path):
            return ()

        @classmethod
        def load_testnet_last_observed_trade_id(cls, _path):
            return 0

        @classmethod
        def reopen_testnet(cls, _path, **kwargs):
            cls.captured = kwargs
            return "reopened"

    class _RestApi:
        trade_cursor = None

        def open_orders(self, *, symbol=None):
            return TestnetRestEvidence(
                method="GET",
                path="/api/v3/openOrders",
                body=[],
                raw_payload="[]",
                received_at=_NOW,
                status_code=200,
            )

        def my_trades(self, *, symbol, order_id=None, from_id=None, limit=1000):
            self.trade_cursor = from_id
            return TestnetRestEvidence(
                method="GET",
                path="/api/v3/myTrades",
                body=trade_payload,
                raw_payload=trade_raw,
                received_at=_NOW,
                status_code=200,
            )

        def account(self):
            return TestnetRestEvidence(
                method="GET",
                path="/api/v3/account",
                body=account_payload,
                raw_payload=account_raw,
                received_at=_NOW,
                status_code=200,
            )

    rest_api = _RestApi()
    credential = TestnetCredentialMaterial(
        api_key="synthetic-recovery-key",
        api_secret="synthetic-recovery-secret",
        credential_version="recorded-test-v1",
    ).for_adapter()

    retained_overlap = []
    result = reopen_testnet_application(
        config,
        credential=credential,
        rest_api=rest_api,
        runtime_api=_RuntimeAPI,
        clock=lambda: _NOW,
        evidence_sink=retained_overlap.append,
    )

    assert result == "reopened"
    assert len(retained_overlap) == 1
    assert type(retained_overlap[0]) is TestnetRestOverlapEvidence
    assert retained_overlap[0].trade_history_complete is True
    assert rest_api.trade_cursor == 0
    assert _RuntimeAPI.captured["account_marker"].known_order_ids == ()
    observations = _RuntimeAPI.captured["authenticated_observations"]
    assert any(getattr(item, "trade_id", None) == 0 for item in observations)
    assert _RuntimeAPI.captured["observed_at"] == _NOW
    assert "synthetic-recovery-secret" not in repr(credential)


def test_testnet_seed_factory_binds_only_current_testnet_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace
    from gridlab.canonical.events import EventSource
    from gridlab.canonical.plan import VenueRuleEvidence
    from gridlab.runtime.testnet import (
        TestnetGeneration,
        decode_testnet_account_state,
        decode_testnet_order_response,
    )
    from gridlab.canonical.safety import ClockEvidence, EvidenceCondition
    from gridlab.runtime.testnet_private_api import TestnetRestEvidence
    from gridlab.runtime.testnet_reconciliation import TestnetRestOverlapEvidence
    from gridlab.canonical import initial_epoch as canonical_initial_epoch

    requested_initial_roles: list[tuple[str, ...]] = []
    derive_initial_epoch = canonical_initial_epoch.derive_initial_epoch

    def observe_initial_roles(*args, **kwargs):
        requested_initial_roles.append(tuple(kwargs["initial_roles"]))
        return derive_initial_epoch(*args, **kwargs)

    monkeypatch.setattr(canonical_initial_epoch, "derive_initial_epoch", observe_initial_roles)

    config = TestnetApplicationConfig(
        mode=TestnetMode.STRATEGY,
        database_path=tmp_path / "seed.sqlite3",
        initial_quote_allocation_usdt=Decimal("25"),
        initial_base_allocation=Decimal("0.001"),
        fee_reserves=(
            TestnetFeeReserveConfig(asset="BNB", quantity=Decimal("0.01")),
        ),
    )
    decision_time = DomainTime(_NOW.value + timedelta(minutes=120))
    account_payload = json.dumps(
        {
            "accountType": "SPOT",
            "updateTime": int(decision_time.value.timestamp() * 1000),
            "balances": [
                {"asset": "BTC", "free": "0.00100000", "locked": "0.00000000"},
                {"asset": "USDT", "free": "1000.00000000", "locked": "0.00000000"},
                {"asset": "BNB", "free": "0.03000000", "locked": "0.00000000"},
            ],
        },
        separators=(",", ":"),
    )
    from gridlab.runtime.testnet import testnet_account_marker_from_rest_snapshot

    origin_marker = testnet_account_marker_from_rest_snapshot(
        json.loads(account_payload), ()
    )
    account_generation = TestnetGeneration(
        schema_version="testnet-credential-generation/v1",
        generation_id=content_identity("testnet-credential-generation/v1", {"fixture": 1}),
        credential_fingerprint=content_identity("testnet-credential/v1", {"fixture": 1}),
        key_vault_version="local-test-v1",
        origin_marker_id=origin_marker.marker_id,
        established_at=DomainTime(decision_time.value - timedelta(minutes=1)),
        predecessor_generation_id=None,
        reset_detected=False,
    )
    identity = config.runtime_identity(
        account_generation_id=account_generation.generation_id
    )
    market_config = config.market_data_config()
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint=market_config.websocket_endpoint,
        subscriptions=market_config.stream_names,
        source_identity=content_identity("testnet-market-generation/v1", {"run": "1"}),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(_NOW.value),
        ended_at=None,
    )
    kline_rows = [_kline(_FIRST_OPEN_MS + index * 60_000) for index in range(120)]
    kline_rows.append(_kline(_FIRST_OPEN_MS + 120 * 60_000))
    klines = TestnetKlineBootstrap(
        config=config,
        transport=_RecordedKlineTransport(kline_rows),
    ).fetch_initial_window(
        generation_identity=generation.source_identity,
        received_at=decision_time,
        venue_server_time_ms=_FIRST_OPEN_MS + 120 * 60_000 + 30_000,
    )
    best_bid = normalize_binance_public_message(
        json.dumps(
            {
                "stream": "btcusdt@bookTicker",
                "data": {
                    "u": 99,
                    "s": "BTCUSDT",
                    "b": "100.49",
                    "B": "0.5",
                    "a": "100.50",
                    "A": "0.5",
                },
            }
        ),
        config=market_config,
        received_time=decision_time,
        generation_identity=generation.source_identity,
    )
    fee_reserve_bid = normalize_binance_public_message(
        json.dumps(
            {
                "stream": "bnbusdt@bookTicker",
                "data": {
                    "u": 100,
                    "s": "BNBUSDT",
                    "b": "300.00",
                    "B": "5",
                    "a": "300.10",
                    "A": "5",
                },
            }
        ),
        config=market_config,
        received_time=decision_time,
        generation_identity=generation.source_identity,
    )
    venue_rules = VenueRuleEvidence(
        schema_version="venue-rules/v1",
        source=EventSource("binance-testnet", "rest-exchangeInfo"),
        observed_at=decision_time,
        environment="testnet",
        tick_size=ExactDecimal.parse("0.01", kind="price_increment"),
        step_size=ExactDecimal.parse("0.00001", kind="quantity_increment"),
        minimum_price=ExactDecimal.parse("0.01", kind="price"),
        maximum_price=None,
        minimum_quantity=ExactDecimal.parse("0.00001", kind="base_quantity"),
        maximum_quantity=None,
        minimum_notional=ExactDecimal.parse("5", kind="quote_quantity"),
        maximum_notional=None,
        max_open_orders=100,
        symbol_status="TRADING",
        spot_trading_allowed=True,
        limit_maker_supported=True,
        contradictory=False,
    )
    account_state = decode_testnet_account_state(
        json.loads(account_payload),
        account_scope_id=identity.account_scope_id,
        generation_id=identity.generation_id,
        received_at=decision_time,
        source_channel="binance-testnet-rest-account-snapshot",
        source_payload=account_payload,
    )
    account_evidence = TestnetRestEvidence(
        method="GET",
        path="/api/v3/account",
        body=json.loads(account_payload),
        raw_payload=account_payload,
        received_at=decision_time,
        status_code=200,
    )
    open_orders_evidence = TestnetRestEvidence(
        method="GET",
        path="/api/v3/openOrders",
        body=[],
        raw_payload="[]",
        received_at=decision_time,
        status_code=200,
    )
    trades_evidence = TestnetRestEvidence(
        method="GET",
        path="/api/v3/myTrades",
        body=[],
        raw_payload="[]",
        received_at=decision_time,
        status_code=200,
    )
    rest_evidence = TestnetRestOverlapEvidence(
        requested_from_trade_id=0,
        open_orders=(),
        executions=(),
        account_state=account_state,
        open_orders_evidence=open_orders_evidence,
        my_trades_evidence=trades_evidence,
        my_trades_pages=(trades_evidence,),
        trade_history_complete=True,
        account_evidence=account_evidence,
    )
    startup_readiness = TestnetStartupReadinessEvidence(
        clock_evidence=ClockEvidence(
            schema_version="clock-evidence/v1",
            condition=EvidenceCondition.HEALTHY,
            request_sent_at=DomainTime(decision_time.value - timedelta(seconds=2)),
            response_received_at=decision_time,
            venue_time=DomainTime(decision_time.value - timedelta(seconds=1)),
            scheduling_delay=ExactDecimal.parse("2", kind="duration_seconds"),
            authenticated_timestamp_rejected=False,
            evidence_id=content_identity("testnet-clock-test-evidence/v1", 1),
        ),
        private_stream_subscribed_at=DomainTime(decision_time.value - timedelta(seconds=1)),
        private_stream_subscription_id=17,
        control_path_observed_at=decision_time,
    )

    built = build_testnet_runtime_seed(
        config=config,
        market_data_generation=generation,
        account_generation=account_generation,
        account_origin_marker=origin_marker,
        closed_kline_events=klines,
        current_best_bid_event=best_bid,
        fee_reserve_best_bid_events=(fee_reserve_bid,),
        fee_reserve_venue_rules={"BNBUSDT": venue_rules},
        venue_rules=venue_rules,
        rest_evidence=rest_evidence,
        startup_readiness=startup_readiness,
        decision_time=decision_time,
    )

    assert built.seed.environment == "testnet"
    assert built.seed.safety.posture.value == "NORMAL"
    assert built.seed.safety.placement_allowed is True
    assert built.seed.active_epoch.configuration.symbol == "BTCUSDT"
    assert built.seed.active_epoch.observation.source.system == "binance-testnet-public"
    assert built.seed.venue_rules.environment == "testnet"
    assert len(built.seed.active_epoch.plan.obligations) == 2
    assert sum(
        obligation.role == "BUY"
        for obligation in built.seed.active_epoch.plan.obligations
    ) == 1
    assert built.seed.inventory_basis.authoritative is True
    assert built.seed.inventory_basis.quantity.decimal == Decimal("0.001")
    assert requested_initial_roles == [("BUY",)]
    assert built.seed.inventory_basis.source.startswith("binance-testnet")
    assert built.seed.active_epoch.plan.allocation_assumptions.quote_allocation.decimal <= 25
    assert built.initial_quote_allocation_usdt == Decimal("25")
    assert built.context.account_scope_id == identity.account_scope_id
    assert built.context.generation_id == identity.generation_id
    assert built.context.generation_id == account_generation.generation_id
    assert built.context.generation_id != built.market_data_generation_identity
    assert built.context.allocation_id == identity.allocation_id
    assert built.context.testnet_generation == account_generation
    assert built.context.origin_account_marker == origin_marker
    assert tuple(
        (reserve.asset, reserve.quantity.decimal)
        for reserve in built.context.fee_reserves
    ) == (("BNB", Decimal("0.01")),)
    assert all(
        value.startswith("sha256:")
        for value in (
            built.seed.run_id,
            built.context.account_scope_id,
            built.context.generation_id,
            built.context.allocation_id,
        )
    )
    assert all(
        "paper" not in value.casefold()
        for value in (
            built.seed.run_id,
            built.context.account_scope_id,
            built.context.generation_id,
            built.context.allocation_id,
        )
    )

    initialization_calls = []

    class _InitializedRuntime:
        def admit_testnet_market_generation(self, supplied_generation, **kwargs):
            initialization_calls.append(("market_generation", supplied_generation))

        def admit_testnet_observation(self, **kwargs):
            initialization_calls.append(("account_snapshot", kwargs["account_state"]))
            return SimpleNamespace(admitted=True)

        def process_next(self, **kwargs):
            initialization_calls.append(("process_snapshot", kwargs["committed_at"]))
            return object()

        def fund_testnet_allocation(self, **kwargs):
            initialization_calls.append(("allocation", kwargs["assets"]))

    initialized = initialize_testnet_runtime(
        config,
        built,
        runtime_factory=lambda *_args, **_kwargs: _InitializedRuntime(),
    )
    assert initialized is not None
    assert [call[0] for call in initialization_calls] == [
        "market_generation",
        "account_snapshot",
        "process_snapshot",
        "allocation",
    ]
    assert initialization_calls[1][1] == account_state
    assert initialization_calls[3][1] == {
        "USDT": ExactDecimal.parse("25", kind="native_asset_quantity"),
        "BTC": ExactDecimal.parse("0.001", kind="native_asset_quantity"),
        "BNB": ExactDecimal.parse("0.01", kind="native_asset_quantity"),
    }

    from gridlab.canonical.safety import LossFacts, SafetyEvaluation
    from gridlab.runtime.contracts import (
        TestnetAccountReconciliationStatusV1,
        TestnetFeeReserveValuationV1,
        TestnetSafetyAccountingSnapshotV1,
        TestnetUnmanagedBalanceDeltaV1,
    )
    from gridlab.runtime.testnet_application import TestnetApplicationStartupSession

    quote_equity = Decimal("25") + Decimal("0.001") * Decimal("100.49")
    terminal_fee = (
        built.seed.active_epoch.plan.maximum_planned_inventory.decimal
        * Decimal("100.49")
        * built.seed.active_epoch.configuration.taker_fee.decimal
    )
    conservative_equity = ExactDecimal.parse(
        format(max(quote_equity - terminal_fee, Decimal("0")), "f"),
        kind="quote_quantity",
    )
    reserve = built.context.fee_reserves[0]
    reserve_bid = Decimal(fee_reserve_bid.book_ticker.bid_price)
    accounting_snapshot = TestnetSafetyAccountingSnapshotV1(
        schema_version="testnet-safety-accounting-snapshot/v1",
        observed_at=decision_time,
        safety_inputs_ready=True,
        reason=None,
        high_water_mark_evidence_complete=True,
        high_water_mark_evidence_identity=content_identity(
            "testnet-hwm-test-evidence/v1", 1
        ),
        loss_facts=LossFacts(
            schema_version="loss-facts/v1",
            initial_equity=conservative_equity,
            risk_day_baseline=conservative_equity,
            run_high_water_mark=conservative_equity,
            conservative_liquidation_equity=conservative_equity,
            prior_daily_loss_latched=False,
            prior_run_drawdown_latched=False,
            guardrail_recovery_approved=False,
            global_stop_latched=False,
        ),
        current_conservative_equity=conservative_equity,
        current_quote_available=ExactDecimal.parse("25", kind="native_asset_quantity"),
        current_quote_reserved=ExactDecimal.parse("0", kind="native_asset_quantity"),
        current_base_available=ExactDecimal.parse("0", kind="native_asset_quantity"),
        current_base_inventory=ExactDecimal.parse("0.001", kind="native_asset_quantity"),
        current_base_reserved=ExactDecimal.parse("0", kind="native_asset_quantity"),
        current_base_retained=ExactDecimal.parse("0", kind="native_asset_quantity"),
        fee_reserve_quantities=built.context.fee_reserves,
        fee_reserve_valuations=(
            TestnetFeeReserveValuationV1(
                asset=reserve.asset,
                quantity=ExactDecimal.parse("0.01", kind="native_asset_quantity"),
                bid_price=ExactDecimal.parse("300", kind="price"),
                quote_equivalent=ExactDecimal.parse("3", kind="quote_quantity"),
                generation_id=generation.source_identity,
                observed_at=fee_reserve_bid.book_ticker.received_time,
            ),
        ),
        fee_reserve_quote_equivalent=ExactDecimal.parse("3", kind="quote_quantity"),
        allocation_id=built.context.allocation_id,
        allocation_fingerprint=content_identity("testnet-allocation-fingerprint", 1),
        allocation_processing_position=1,
        managed_execution_count=0,
        managed_execution_identities=(),
        account_reconciliation=TestnetAccountReconciliationStatusV1(
            schema_version="testnet-account-reconciliation-status/v1",
            ready=True,
            reason=None,
            snapshot_identity=account_state.state_identity,
            observed_at=decision_time,
        ),
        active_bbo_generation_id=generation.source_identity,
        active_bbo_bid=ExactDecimal.parse("100.49", kind="price"),
        active_bbo_observed_at=best_bid.book_ticker.received_time,
    )
    accounting_snapshot = replace(
        accounting_snapshot,
        managed_execution_count=1,
        managed_execution_identities=(content_identity("reconciled-testnet-fill", 1),),
    )

    class _SafetyRuntime:
        testnet_context = built.context

        def projection(self):
            return SimpleNamespace(runtime_phase=SimpleNamespace(value="OPERATING"))

        def testnet_budget_snapshot(self):
            return SimpleNamespace(open_managed_orders=0)

        def testnet_order_binding(self, client_order_id):
            raise KeyError(client_order_id)

        def testnet_order_reconciliation_required(self, client_order_id):
            return False

        def testnet_unmanaged_balance_deltas(self):
            return (
                TestnetUnmanagedBalanceDeltaV1(
                    schema_version="testnet-unmanaged-balance-delta/v1",
                    asset="BNB",
                    baseline_free=ExactDecimal.parse("0", kind="native_asset_quantity"),
                    baseline_locked=ExactDecimal.parse("0", kind="native_asset_quantity"),
                    current_free=ExactDecimal.parse("0", kind="native_asset_quantity"),
                    current_locked=ExactDecimal.parse("0", kind="native_asset_quantity"),
                    free_change=ExactDecimal.parse("0", kind="native_asset_quantity"),
                    locked_change=ExactDecimal.parse("0", kind="native_asset_quantity"),
                ),
            )

        def testnet_safety_accounting_snapshot(self, *, at):
            assert at == decision_time
            return accounting_snapshot

    current_session = TestnetApplicationStartupSession(
        runtime=_SafetyRuntime(),
        config=config,
        credential=object(),
        rest_api=object(),
        market_pump=object(),
        private_client=object(),
        private_connection=SimpleNamespace(subscription_id=17),
        market_ingress=object(),
        active_market_generation=generation,
        latest_closed_klines=klines,
        venue_rules=venue_rules,
        seed=built.seed,
        rest_overlap_evidence=rest_evidence,
        clock_evidence=startup_readiness.clock_evidence,
        private_stream_subscribed_at=startup_readiness.private_stream_subscribed_at,
        current_best_bid_event=best_bid,
        fee_reserve_best_bid_events=(fee_reserve_bid,),
    )
    current_safety = current_session.current_safety_evaluation(
        control_path_observed_at=decision_time
    )
    assert type(current_safety) is SafetyEvaluation
    assert current_safety.decision_time == decision_time
    assert current_safety.placement_allowed is True
    assert current_safety.lifecycle.runtime_lifecycle == "OPERATING"

    monkeypatch.setattr(
        current_session.runtime,
        "testnet_unmanaged_balance_deltas",
        lambda: (
            TestnetUnmanagedBalanceDeltaV1(
                schema_version="testnet-unmanaged-balance-delta/v1",
                asset="BNB",
                baseline_free=ExactDecimal.parse("0", kind="native_asset_quantity"),
                baseline_locked=ExactDecimal.parse("0", kind="native_asset_quantity"),
                current_free=ExactDecimal.parse("1", kind="native_asset_quantity"),
                current_locked=ExactDecimal.parse("0", kind="native_asset_quantity"),
                free_change=ExactDecimal.parse("1", kind="native_asset_quantity"),
                locked_change=ExactDecimal.parse("0", kind="native_asset_quantity"),
            ),
        ),
    )
    with pytest.raises(RuntimeError, match="unmanaged Testnet balance changes"):
        current_session.current_safety_evaluation(
            control_path_observed_at=decision_time
        )

    open_order_payload = {
        "symbol": "BTCUSDT",
        "orderId": 123,
        "clientOrderId": "glmanaged-order-123",
        "status": "NEW",
        "origQty": "0.00100000",
        "executedQty": "0.00000000",
        "cummulativeQuoteQty": "0.00000000",
        "updateTime": int(decision_time.value.timestamp() * 1000),
    }
    open_order_raw = json.dumps(open_order_payload, separators=(",", ":"))
    open_order = decode_testnet_order_response(
        open_order_payload,
        account_scope_id=built.context.account_scope_id,
        generation_id=built.context.generation_id,
        received_at=decision_time,
        source_payload=open_order_raw,
    )
    managed_order_id = content_identity("active-managed-order", 1)
    command_id = content_identity("active-managed-command", 1)
    open_managed_order = SimpleNamespace(
        order_id=managed_order_id,
        state=SimpleNamespace(value="ACTIVE"),
        side="BUY",
        requested_base_quantity=Decimal("0.001"),
        cumulative_base_quantity=Decimal("0"),
    )
    open_intent = SimpleNamespace(
        command_id=command_id,
        managed_order_id=managed_order_id,
        side="BUY",
        quantity=ExactDecimal.parse("0.001", kind="base_quantity"),
        price=ExactDecimal.parse("100", kind="price"),
    )
    open_order_overlap = replace(
        rest_evidence,
        open_orders=(open_order,),
        open_orders_evidence=replace(
            rest_evidence.open_orders_evidence,
            body=[open_order_payload],
            raw_payload=f"[{open_order_raw}]",
        ),
    )

    class _OpenOrderSafetyRuntime(_SafetyRuntime):
        def testnet_budget_snapshot(self):
            return SimpleNamespace(open_managed_orders=1)

        def testnet_order_binding(self, client_order_id):
            if client_order_id != open_order.client_order_id:
                raise KeyError(client_order_id)
            return SimpleNamespace(
                client_order_id=client_order_id,
                venue_order_id=open_order.venue_order_id,
                managed_order_id=managed_order_id,
                command_id=command_id,
            )

        def allocation_projection(self):
            return SimpleNamespace(managed_orders=(open_managed_order,), fills=())

        def command_states(self):
            return (SimpleNamespace(intent=open_intent),)

    open_order_session = replace(
        current_session,
        runtime=_OpenOrderSafetyRuntime(),
        rest_overlap_evidence=open_order_overlap,
    )
    open_order_safety = open_order_session.current_safety_evaluation(
        control_path_observed_at=decision_time
    )
    assert open_order_safety.placement_allowed is True

    foreign_order = replace(open_order, client_order_id="manual-order-1")
    foreign_overlap = replace(open_order_overlap, open_orders=(foreign_order,))
    foreign_order_session = replace(
        open_order_session,
        rest_overlap_evidence=foreign_overlap,
    )
    with pytest.raises(RuntimeError, match="not registry-bound"):
        foreign_order_session.current_safety_evaluation(
            control_path_observed_at=decision_time
        )

    invalid_snapshots = (
        replace(
            accounting_snapshot,
            active_bbo_observed_at=DomainTime(decision_time.value - timedelta(seconds=1)),
        ),
        replace(
            accounting_snapshot,
            fee_reserve_valuations=(
                replace(
                    accounting_snapshot.fee_reserve_valuations[0],
                    observed_at=DomainTime(decision_time.value - timedelta(seconds=1)),
                ),
            ),
        ),
    )
    expected_reasons = (
        "active_bbo_observed_at",
        "fee-reserve valuation does not match its retained market event",
    )
    for invalid_snapshot, expected_reason in zip(
        invalid_snapshots, expected_reasons, strict=True
    ):
        invalid_runtime = _SafetyRuntime()
        invalid_runtime.testnet_safety_accounting_snapshot = (
            lambda *, at, snapshot=invalid_snapshot: snapshot
        )
        invalid_session = replace(current_session, runtime=invalid_runtime)
        with pytest.raises(RuntimeError, match=expected_reason):
            invalid_session.current_safety_evaluation(
                control_path_observed_at=decision_time
            )


@pytest.mark.parametrize(
    ("status", "expected_fill_reactions"),
    [("PARTIALLY_FILLED", 0), ("FILLED", 1)],
)
def test_authenticated_active_fill_refreshes_rest_and_only_full_fill_admits_consequence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    expected_fill_reactions: int,
) -> None:
    import hashlib

    from gridlab.runtime.testnet import (
        decode_testnet_account_state,
        decode_testnet_my_trade,
    )
    from gridlab.runtime.testnet_application import (
        TestnetApplicationStartupSession,
        _admit_testnet_private_frame,
    )
    from gridlab.runtime.testnet_private_api import TestnetRestEvidence
    from gridlab.runtime.testnet_reconciliation import TestnetRestOverlapEvidence
    import gridlab.runtime.testnet_reconciliation as testnet_reconciliation

    scope_id = content_identity("active-fill-scope", 1)
    generation_id = content_identity("active-fill-generation", 1)
    account_payload = {
        "accountType": "SPOT",
        "updateTime": int(_NOW.value.timestamp() * 1000),
        "balances": [
            {"asset": "BTC", "free": "0.01", "locked": "0"},
            {"asset": "USDT", "free": "950", "locked": "0"},
        ],
    }
    account_raw = json.dumps(account_payload, separators=(",", ":"))
    trade_payload = [
        {
            "symbol": "BTCUSDT",
            "id": 42,
            "orderId": 123,
            "orderListId": -1,
            "price": "50000.00",
            "qty": "0.01000000",
            "quoteQty": "500.00000000",
            "commission": "0.00001000",
            "commissionAsset": "BNB",
            "time": int(_NOW.value.timestamp() * 1000),
            "isBuyer": True,
            "isMaker": True,
            "isBestMatch": True,
        }
    ]
    trade_raw = json.dumps(trade_payload, separators=(",", ":"))
    trade = decode_testnet_my_trade(
        trade_payload[0],
        account_scope_id=scope_id,
        generation_id=generation_id,
        received_at=_NOW,
        source_payload_sha256="sha256:" + hashlib.sha256(
            trade_raw.encode("utf-8")
        ).hexdigest(),
    )
    account_state = decode_testnet_account_state(
        account_payload,
        account_scope_id=scope_id,
        generation_id=generation_id,
        received_at=_NOW,
        source_channel="binance-testnet-rest-account-snapshot",
        source_payload=account_raw,
    )

    def evidence(path: str, body: object, raw: str) -> TestnetRestEvidence:
        return TestnetRestEvidence(
            method="GET",
            path=path,
            body=body,
            raw_payload=raw,
            received_at=_NOW,
            status_code=200,
        )

    overlap = TestnetRestOverlapEvidence(
        requested_from_trade_id=42,
        open_orders=(),
        executions=(trade,),
        account_state=account_state,
        open_orders_evidence=evidence("/api/v3/openOrders", [], "[]"),
        my_trades_evidence=evidence("/api/v3/myTrades", trade_payload, trade_raw),
        my_trades_pages=(evidence("/api/v3/myTrades", trade_payload, trade_raw),),
        trade_history_complete=True,
        account_evidence=evidence("/api/v3/account", account_payload, account_raw),
    )
    clock_payload = {"serverTime": int(_NOW.value.timestamp() * 1000)}
    clock_raw = json.dumps(clock_payload, separators=(",", ":"))

    class _RestApi:
        def server_time(self):
            return evidence("/api/v3/time", clock_payload, clock_raw)

    monkeypatch.setattr(
        testnet_reconciliation,
        "collect_rest_overlap_evidence",
        lambda *_args, **_kwargs: overlap,
    )
    safety_evaluation = object()

    class _Runtime:
        testnet_context = SimpleNamespace(
            account_scope_id=scope_id,
            generation_id=generation_id,
        )
        testnet_last_observed_trade_id = 42

        def __init__(self) -> None:
            self.observations = []
            self.fill_reactions = []
            self.marker = None

        def admit_testnet_observation(self, **kwargs):
            self.observations.append(kwargs)
            return SimpleNamespace(admitted=True, duplicate=False)

        def process_next(self, *, committed_at):
            return None

        def validate_testnet_account_marker(self, marker, *, credential, observed_at):
            self.marker = (marker, credential, observed_at)
            return True

        def testnet_account_reconciliation_status(self, *, at):
            return SimpleNamespace(
                ready=True,
                reason=None,
                snapshot_identity=account_state.state_identity,
                observed_at=account_state.received_time,
            )

        def admit_testnet_fill_reaction(self, **kwargs):
            self.fill_reactions.append(kwargs)
            return object()

    runtime = _Runtime()
    session = TestnetApplicationStartupSession(
        runtime=runtime,
        config=TestnetApplicationConfig(database_path=tmp_path / "active-fill.sqlite3"),
        credential=object(),
        rest_api=_RestApi(),
        market_pump=object(),
        private_client=object(),
        private_connection=object(),
        market_ingress=object(),
        active_market_generation=object(),
        latest_closed_klines=(),
        venue_rules=object(),
    )
    monkeypatch.setattr(
        TestnetApplicationStartupSession,
        "current_safety_evaluation",
        lambda _self, *, control_path_observed_at: safety_evaluation,
    )
    report = {
        "e": "executionReport",
        "E": int(_NOW.value.timestamp() * 1000),
        "s": "BTCUSDT",
        "c": "glmanaged-order-123",
        "S": "BUY",
        "o": "LIMIT_MAKER",
        "f": "GTC",
        "q": "0.02000000" if status == "PARTIALLY_FILLED" else "0.01000000",
        "p": "50000.00",
        "x": "TRADE",
        "X": status,
        "i": 123,
        "l": "0.01000000",
        "z": "0.01000000",
        "L": "50000.00",
        "n": "0.00001000",
        "N": "BNB",
        "T": int(_NOW.value.timestamp() * 1000),
        "t": 42,
        "I": 8001,
        "Z": "500.00000000",
        "Y": "500.00000000",
    }
    frame = SimpleNamespace(
        message={"event": report},
        received_at=_NOW,
        source_channel="user-data-stream",
        raw_payload=json.dumps(report, separators=(",", ":")),
    )

    assert _admit_testnet_private_frame(session, frame, clock=lambda: _NOW) is True

    assert session.rest_overlap_evidence is overlap
    assert session.clock_evidence.condition.value == "HEALTHY"
    assert runtime.marker is not None
    assert any("execution" in item for item in runtime.observations)
    assert any("account_state" in item for item in runtime.observations)
    assert len(runtime.fill_reactions) == expected_fill_reactions
    if expected_fill_reactions:
        assert runtime.fill_reactions[0]["source_execution_identity"] == trade.execution_identity
        assert runtime.fill_reactions[0]["safety_evaluation"] is safety_evaluation


def test_testnet_active_session_retains_latest_kline_and_bbo_evidence(
    tmp_path: Path,
) -> None:
    from gridlab.runtime.testnet_application import (
        TestnetApplicationStartupSession,
        _retain_testnet_live_market_evidence,
    )

    config = TestnetApplicationConfig(
        database_path=tmp_path / "live-market-evidence.sqlite3",
        fee_reserves=(TestnetFeeReserveConfig(asset="BNB", quantity=Decimal("0.01")),),
    )
    session = TestnetApplicationStartupSession(
        runtime=object(),
        config=config,
        credential=object(),
        rest_api=object(),
        market_pump=object(),
        private_client=object(),
        private_connection=object(),
        market_ingress=object(),
        active_market_generation=object(),
        latest_closed_klines=tuple(
            SimpleNamespace(
                source_event_key=f"kline-{sequence}",
                source_sequence=sequence,
                closed_kline=object(),
            )
            for sequence in range(1, config.initial_kline_bars + 1)
        ),
        venue_rules=object(),
    )
    newest_kline = SimpleNamespace(
        kind=SimpleNamespace(value="KLINE"),
        source_event_key="kline-newest",
        source_sequence=config.initial_kline_bars + 1,
        closed_kline=object(),
    )
    current_btc = SimpleNamespace(
        kind=SimpleNamespace(value="BBO"),
        symbol="BTCUSDT",
        book_ticker=object(),
    )
    current_fee = SimpleNamespace(
        kind=SimpleNamespace(value="BBO"),
        symbol="BNBUSDT",
        book_ticker=object(),
    )

    _retain_testnet_live_market_evidence(session, newest_kline)
    _retain_testnet_live_market_evidence(session, current_btc)
    _retain_testnet_live_market_evidence(session, current_fee)

    assert len(session.latest_closed_klines) == config.initial_kline_bars
    assert session.latest_closed_klines[-1] is newest_kline
    assert session.latest_closed_klines[0].source_sequence == 2
    assert session.current_best_bid_event is current_btc
    assert session.fee_reserve_best_bid_events == (current_fee,)
