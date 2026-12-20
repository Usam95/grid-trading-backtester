from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

import gridlab.runtime.binance_public as binance_public
import gridlab.runtime.testnet_application as testnet_application
from gridlab.runtime.testnet import TestnetStartRefusal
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


def test_testnet_strategy_capital_envelope_is_mode_scoped(tmp_path: Path) -> None:
    config = TestnetApplicationConfig(
        database_path=tmp_path / "strategy.sqlite3",
        symbol="ETHUSDT",
        base_asset="ETH",
        grid_quote_principal_usdt=Decimal("15"),
        initial_quote_allocation_usdt=Decimal("150"),
        max_managed_capital_usdt=Decimal("160"),
    )
    limits = config.runtime_limits()
    assert limits.max_managed_capital_quote_equivalent.decimal == Decimal("160")
    assert limits.fee_headroom_quote_equivalent.decimal == Decimal("5")
    assert limits.max_order_quote_notional.decimal == Decimal("25")
    assert config.max_open_managed_orders == 4
    assert config.max_new_placement_intents == 8

    for mode, ceiling in ((TestnetMode.STRATEGY, "160"), (TestnetMode.ORDER_SMOKE, "55")):
        with pytest.raises(ValueError, match=ceiling):
            TestnetApplicationConfig(
                mode=mode,
                database_path=tmp_path / "unsafe.sqlite3",
                max_managed_capital_usdt=Decimal(ceiling) + Decimal("0.01"),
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
            "limit": 122,
            "timeout_seconds": 10.0,
            "max_response_bytes": 1_048_576,
        }
    ]


def test_testnet_kline_bootstrap_preserves_the_closed_window_when_the_request_rolls_over() -> None:
    rows = [_kline(_FIRST_OPEN_MS + index * 60_000) for index in range(122)]

    class _LatestKlinesTransport(_RecordedKlineTransport):
        def get_klines(self, **kwargs: object) -> BinanceHttpResponse:
            limit = kwargs["limit"]
            assert isinstance(limit, int)
            self.calls.append(kwargs)
            return BinanceHttpResponse(200, {}, json.dumps(self.rows[-limit:]).encode())

    transport = _LatestKlinesTransport(rows)
    bootstrap = TestnetKlineBootstrap(
        config=TestnetApplicationConfig(database_path=Path("testnet.sqlite3")),
        transport=transport,
    )
    events = bootstrap.fetch_initial_window(
        generation_identity="market-generation-testnet-rollover",
        received_at=_NOW,
        venue_server_time_ms=_FIRST_OPEN_MS + 121 * 60_000 - 2,
    )
    assert transport.calls[0]["limit"] == 122
    assert len(events) == 120
    assert events[0].closed_kline.open_time_ms == _FIRST_OPEN_MS
    assert events[-1].closed_kline.open_time_ms == _FIRST_OPEN_MS + 119 * 60_000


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
    assert transport.calls[0]["limit"] == 4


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


def test_order_disabled_overlap_refuses_strategy_and_retains_the_conflict(monkeypatch, tmp_path):
    from concurrent.futures import Future

    start = _FIRST_OPEN_MS
    config = TestnetApplicationConfig(database_path=tmp_path / "observer.sqlite3")
    generation = "sha256:" + "1" * 64

    def candles(volume):
        rows = [_kline(start + index * 60_000) for index in range(3)]
        rows[-1][5] = volume
        return TestnetKlineBootstrap(
            config=config, transport=_RecordedKlineTransport(rows),
        ).fetch_closed_klines(
            3, generation_identity=generation, received_at=_NOW,
            venue_server_time_ms=start + 4 * 60_000,
        )

    previous = candles("1.0")
    disagreeing = candles("2.0")
    with pytest.raises(testnet_application.TestnetKlineOverlapConflict) as failure:
        reconcile_testnet_kline_overlap(
            previous_closed_klines=previous, replacement_closed_klines=disagreeing,
        )
    session = SimpleNamespace(
        order_disabled=True, observation_incidents={}, latest_closed_klines=previous,
        active_market_generation=SimpleNamespace(source_identity=generation),
    )
    monitor_file = tmp_path / "observer.json"
    monitor = testnet_application.TestnetActiveRunMonitor(monitor_file, 3600)
    observer = testnet_application._ExtendedTestnetObservation(session, monitor, clock=lambda: _NOW)
    observer.next_overlap_at = observer.next_klines_at = float("inf")
    observer.refresh_timing["kline"] = {}
    observer.klines = Future()
    observer.klines.set_exception(failure.value)
    observer.advance()
    assert observer.kline_overlap_conflict is failure.value
    assert session.latest_closed_klines == previous
    assert session.observation_incidents["kline_overlap"]["details"]["differing_fields"] == {
        "volume": {"prior": "1.0", "replacement": "2.0"},
    }
    recorded = json.loads(monitor_file.with_name("observer.kline-conflict-0001.json").read_text())
    assert recorded["details"]["prior_public_row"]["row"]["volume"] == "1.0"
    assert recorded["details"]["replacement_public_row"]["row"]["volume"] == "2.0"
    assert recorded["details"]["replacement_public_row"]["source_payload_sha256"] == (
        disagreeing[-1].source_payload_sha256
    )

    admitted = []
    monkeypatch.setattr(
        testnet_application, "_admit_refreshed_testnet_klines",
        lambda _session, events, **_kwargs: admitted.append(events),
    )
    observer.klines = Future()
    observer.klines.set_result((generation, previous))
    observer.advance()
    assert admitted == [previous]
    assert observer.kline_overlap_conflict is None
    assert session.observation_incidents["kline_overlap"]["count"] == 1

    session.order_disabled = False
    observer.klines = Future()
    observer.klines.set_exception(failure.value)
    with pytest.raises(testnet_application.TestnetKlineOverlapConflict):
        observer.advance()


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


def test_testnet_startup_replaces_bbo_that_aged_during_reconciliation() -> None:
    config = TestnetApplicationConfig(database_path=Path("testnet.sqlite3"))
    market_config = config.market_data_config()
    generation_identity = content_identity(
        "testnet-market-generation/v1", {"test": "bbo-aged-before-decision"}
    )

    def _bbo(update_id: int, received_at: DomainTime):
        return normalize_binance_public_message(
            json.dumps(
                {
                    "stream": "btcusdt@bookTicker",
                    "data": {"u": update_id, "s": "BTCUSDT", "b": "100.49",
                             "B": "0.5", "a": "100.50", "A": "0.5"},
                },
                separators=(",", ":"),
            ),
            config=market_config,
            received_time=received_at,
            generation_identity=generation_identity,
        )

    aged = _bbo(98, DomainTime(_NOW.value - timedelta(seconds=8)))
    current = _bbo(99, DomainTime(_NOW.value - timedelta(milliseconds=100)))

    class _Pump:
        def __init__(self, records: list[object]) -> None:
            self.records = records

        def next(self, *, timeout_seconds: float) -> object:
            if not self.records:
                raise TimeoutError("no BBO")
            return self.records.pop(0)

    def refresh(pump: _Pump):
        return testnet_application._refresh_testnet_startup_bbo_before_decision(
            config=config,
            market_pump=pump,
            generation=SimpleNamespace(source_identity=generation_identity),
            best_bid_event=aged,
            fee_reserve_events={},
            wall_clock=lambda: _NOW,
            monotonic_clock=lambda: 0.0,
            deadline=10.0,
        )

    best, reserves = refresh(_Pump([aged, current]))
    assert best is current and reserves == {}
    with pytest.raises(TimeoutError):
        refresh(_Pump([]))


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

    timeout = MarketIncident(
        kind="DEPTH_BRIDGE_TIMEOUT",
        detail="snapshot_last_update_id=100; next_expected_update_id=101; buffered_depth_frame_count=2",
        event_identity=None,
    )
    rendered_timeout = testnet_application._testnet_market_incident_detail(
        timeout,
        application_phase="first_run_market_readiness",
    )
    assert "snapshot_last_update_id=100" in rendered_timeout
    assert "application_phase=first_run_market_readiness" in rendered_timeout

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


def test_rejected_canonical_plan_writes_non_actionable_economic_diagnostic(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from gridlab.runtime.testnet_application import TestnetCanonicalPlanRejected

    database = tmp_path / "eth-strategy.sqlite3"
    rejection_file = tmp_path / "eth-strategy-rejected.json"
    env = {
        "GRIDLAB_TESTNET_MODE": "strategy",
        "GRIDLAB_TESTNET_DATABASE": str(database),
        "GRIDLAB_TESTNET_SYMBOL": "ETHUSDT",
        "GRIDLAB_TESTNET_BASE_ASSET": "ETH",
        "GRIDLAB_TESTNET_QUOTE_ASSET": "USDT",
        "GRIDLAB_TESTNET_READINESS_SECONDS": "300",
        "GRIDLAB_TESTNET_ACTIVE_SECONDS": "300",
        "GRIDLAB_TESTNET_MAX_OPEN_ORDERS": "4",
        "GRIDLAB_TESTNET_MAX_PLACEMENT_INTENTS": "8",
        "GRIDLAB_TESTNET_MAX_ORDER_USDT": "25",
        "GRIDLAB_TESTNET_MAX_MANAGED_CAPITAL_USDT": "100",
        "GRIDLAB_TESTNET_FEE_HEADROOM_USDT": "5",
        "GRIDLAB_TESTNET_GRID_PRINCIPAL_USDT": "15",
        "GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT": "50",
        "GRIDLAB_TESTNET_INITIAL_BASE_ALLOCATION": "0",
    }
    config_result = application_main(["config"], environ=env)
    config_report = json.loads(capsys.readouterr().out)
    assert config_result == 0
    assert config_report["mode"] == "strategy"
    assert config_report["symbol"] == "ETHUSDT"
    assert config_report["readiness_deadline_seconds"] == 300
    assert config_report["active_duration_seconds"] == 300
    assert config_report["max_open_managed_orders"] == 4
    assert config_report["max_new_placement_intents"] == 8
    assert config_report["max_order_quote_notional_usdt"] == "25"
    assert config_report["max_managed_capital_usdt"] == "100"
    assert config_report["fee_headroom_usdt"] == "5"
    assert config_report["grid_quote_principal_usdt"] == "15"
    assert config_report["initial_quote_allocation_usdt"] == "50"

    activation = SimpleNamespace(
        epoch=None,
        lifecycle=SimpleNamespace(value="REJECTED"),
        ladder_placement_allowed=False,
        gates=(
            SimpleNamespace(
                name="adjacent_cycle_economics",
                outcome=SimpleNamespace(value="FAILED"),
                reason="adjacent_cycle_not_positive_after_fees_rounding_allowance_and_margin",
            ),
        ),
    )
    diagnostic = {
        "schema_version": "initial-epoch-economic-diagnostic/v1",
        "symbol": "ETHUSDT",
        "economic_status": "REJECTED",
        "quote_envelope": ExactDecimal.parse("50", kind="quote_quantity"),
        "cycles": [
            {
                "gross_buy_cost": ExactDecimal.parse("15", kind="quote_quantity"),
                "gross_sell_proceeds": ExactDecimal.parse("15.312", kind="quote_quantity"),
                "net_cycle_margin": ExactDecimal.parse("-0.2988336", kind="quote_quantity"),
                "required_inequality": "net_cycle_margin > 0",
                "shortfall": ExactDecimal.parse("0.2988336", kind="quote_quantity"),
            }
        ],
    }
    rejected = TestnetCanonicalPlanRejected(
        activation=activation,
        economic_diagnostic=diagnostic,
    )
    factory_calls: list[TestnetApplicationConfig] = []

    def reject_plan(config: TestnetApplicationConfig) -> object:
        factory_calls.append(config)
        raise rejected

    result = application_main(
        ["plan-preview", "--economic-rejection-file", str(rejection_file)],
        fresh_run_factory=reject_plan,
        clock=lambda: _NOW,
        environ=env,
    )
    report = json.loads(capsys.readouterr().out)
    artifact = json.loads(rejection_file.read_text(encoding="utf-8"))

    assert result == 2
    assert factory_calls and factory_calls[0].symbol == "ETHUSDT"
    assert report == artifact
    assert report["status"] == "REJECTED"
    assert report["actionable"] is False
    assert report["start_authorization_allowed"] is False
    assert report["order_submission_authorized"] is False
    assert report["preview_digest"] is None
    assert report["plan_authorization"] is None
    assert report["economic_diagnostic"]["cycles"][0]["net_cycle_margin"] == {
        "kind": "quote_quantity",
        "value": "-0.2988336",
    }
    assert report["economic_diagnostic"]["cycles"][0]["shortfall"]["value"] == "0.2988336"
    assert not database.exists()
    assert report["credentials_included"] is False
    assert report["secrets_included"] is False


def test_strategy_plan_preview_carries_diagnostic_separately_from_digest(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from gridlab.runtime.testnet import TestnetPlanPreview
    from gridlab.runtime.testnet_application import TestnetApplicationStartupSession

    config = TestnetApplicationConfig(
        database_path=tmp_path / "strategy-preview.sqlite3",
        mode=TestnetMode.STRATEGY,
        symbol="ETHUSDT",
        base_asset="ETH",
        grid_quote_principal_usdt=Decimal("15"),
        initial_quote_allocation_usdt=Decimal("50"),
    )
    preview = TestnetPlanPreview(
        schema_version="testnet-plan-preview/v1",
        epoch_id=content_identity("testnet-eth-preview-epoch/v1", 1),
        symbol="ETHUSDT",
        generation_id=content_identity("testnet-eth-preview-generation/v1", 1),
        venue_rules_id=content_identity("testnet-eth-preview-rules/v1", 1),
        rung_count=3,
        gross_base=ExactDecimal.parse("0.15", kind="base_quantity"),
        gross_quote=ExactDecimal.parse("30", kind="quote_quantity"),
        previewed_at=_NOW,
        expires_at=DomainTime(_NOW.value + timedelta(seconds=120)),
    )

    class _Runtime:
        testnet_plan_preview = preview

    diagnostic = {
        "schema_version": "initial-epoch-economic-diagnostic/v1",
        "economic_status": "PASS",
        "quote_envelope": ExactDecimal.parse("50", kind="quote_quantity"),
        "cycles": [
            {
                "net_cycle_margin": ExactDecimal.parse("0.12", kind="quote_quantity"),
                "required_inequality": "net_cycle_margin > 0",
            }
        ],
    }
    session = TestnetApplicationStartupSession(
        runtime=_Runtime(),
        config=config,
        credential=None,
        rest_api=None,
        market_pump=None,
        private_client=None,
        private_connection=None,
        market_ingress=None,
        active_market_generation=None,
        latest_closed_klines=(),
        venue_rules=None,
        economic_diagnostic=diagnostic,
    )

    result = application_main(
        ["plan-preview"],
        runtime_factory=lambda _config: session,
        clock=lambda: _NOW,
        environ={"GRIDLAB_TESTNET_DATABASE": str(config.database_path)},
    )
    report = json.loads(capsys.readouterr().out)

    assert result == 0
    assert report["preview_digest"] == preview.preview_digest
    assert report["economic_assessment"]["economic_status"] == "PASS"
    assert report["economic_assessment"]["quote_envelope"] == {
        "kind": "quote_quantity",
        "value": "50",
    }
    assert report["economic_assessment"]["cycles"][0]["net_cycle_margin"]["value"] == "0.12"
    assert report["preview_digest"] != report["economic_assessment"]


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
            self.lifecycle_events = []
            self.fill_resolution_calls = []
            self.testnet_plan_authorization = None
            self.active_since = DomainTime(_NOW.value - timedelta(seconds=30))
            self.active_duration_seconds = 300
            self.placement_intents = 1
            self.open_managed_orders = 0
            self.initial_order_admissions = 0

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
            self.lifecycle_events.append("continue")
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

        def testnet_fill_consequence_candidates(self):
            return (SimpleNamespace(managed_order_id=content_identity("restart-deferred-fill", 1)),)

        def resolve_testnet_fill_consequence(
            self,
            *,
            managed_order_id,
            safety_evaluation,
            committed_at,
        ):
            authorization = self.testnet_plan_authorization
            if authorization is None or not authorization.covers(
                epoch_id=preview.epoch_id,
                generation_id=preview.generation_id,
                at=committed_at,
            ):
                raise RuntimeError("deferred fill consequence requires renewed plan authorization")
            self.lifecycle_events.append("resolve")
            self.fill_resolution_calls.append(
                (managed_order_id, safety_evaluation, committed_at)
            )
            return SimpleNamespace(disposition=SimpleNamespace(value="DEFERRED"))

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
    assert runtime.lifecycle_events == ["continue", "resolve"]
    assert runtime.fill_resolution_calls == [
        (content_identity("restart-deferred-fill", 1), None, _NOW)
    ]
    assert runtime.testnet_plan_authorization.covers(
        epoch_id=preview.epoch_id,
        generation_id=preview.generation_id,
        at=_NOW,
    )
    assert runtime.active_since == DomainTime(_NOW.value - timedelta(seconds=30))
    assert runtime.active_duration_seconds == 300
    assert runtime.placement_intents == 1
    assert runtime.initial_order_admissions == 0

    failed_runtime = _Runtime()

    def fail_continuation(**_kwargs):
        failed_runtime.open_managed_orders = 1
        raise RuntimeError("recovered open managed order remains unresolved")

    failed_runtime.continue_testnet_plan = fail_continuation
    with pytest.raises(RuntimeError, match="recovered open managed order remains unresolved"):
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
    assert failed_runtime.active_since == DomainTime(_NOW.value - timedelta(seconds=30))
    assert failed_runtime.active_duration_seconds == 300
    assert failed_runtime.placement_intents == 1
    assert failed_runtime.initial_order_admissions == 0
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

    exit_code = application_main(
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

    assert exit_code == 4
    assert runtime.admission_calls == 0
    assert runtime.transport_calls == 0
    assert adapter_calls == []


@pytest.mark.parametrize(
    ("interrupt", "active_seconds", "checkpoint_failure"),
    [(False, 1, False), (True, 1, False), (False, 3600, False),
     (False, 21600, False), (False, 21600, True)],
)
def test_testnet_cli_runner_uses_confirmed_active_clock_and_cancel_after_expiry(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    interrupt: bool,
    active_seconds: int,
    checkpoint_failure: bool,
) -> None:
    from dataclasses import replace
    from gridlab.runtime.binance_public import (
        BinanceDepthSnapshotRecord,
        BinanceHttpResponse,
        DepthDecision,
        parse_binance_depth_snapshot,
    )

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
    elapsed = [0.0]

    def clock() -> DomainTime:
        return DomainTime(active_clock[0])

    class _Resource:
        def __init__(self, records=()) -> None:
            self.poll_count = 0
            self.records = iter(records)

        def poll(self, *, timeout_seconds):
            self.poll_count += 1
            return next(self.records, None)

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
                effective_limits=SimpleNamespace(active_duration_seconds=active_seconds),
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

        def admit_transport_observation(self, _result, *, committed_at):
            return SimpleNamespace(admitted=True, duplicate=False)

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
    records = ()
    if active_seconds == 21600:
        # A book ticker can satisfy startup before the connector finishes its
        # depth bridge and delivers the accepted bootstrap snapshot.
        snapshot = parse_binance_depth_snapshot(
            BinanceHttpResponse(
                status_code=200,
                body=b'{"lastUpdateId":10,"bids":[["99","1"]],"asks":[["101","1"]]}',
                headers={},
            ),
            symbol="BTCUSDT",
            limit=5,
            max_response_bytes=1024,
            received_time=_NOW,
        )
        records = (
            BinanceDepthSnapshotRecord(
                preview.generation_id, snapshot, DepthDecision.ACCEPT
            ),
        )
    resource = _Resource(records)
    session_config = TestnetApplicationConfig(
        database_path=database, active_duration_seconds=active_seconds,
    )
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
    if active_seconds == 21600:
        class RecordedCheckpointObserver(testnet_application._ExtendedTestnetObservation):
            monitor_error = None
            critical_reason = None
            startup_verified = True

            def advance(self):
                session.rest_overlap_evidence = SimpleNamespace(
                    account_state=SimpleNamespace(received_time=self.clock()),
                )

            def _facts(self):
                return (), {
                    "unknown_gates": [], "evidence_hold_seconds": 21_600,
                    "quote_age_seconds": 0.125,
                }

            def first_hour_checkpoint(self):
                assert elapsed[0] == 3600
                startup = self.monitor.path.with_name(f"{self.monitor.path.stem}.startup.json")
                report = json.loads(startup.read_text())
                assert report["numeric_samples"] == {}
                interval = json.loads(self.monitor._interval_path(1).read_text())
                assert interval["numeric_samples"]["quote_age_seconds"]["p50"] == 0.125
                return {"failed_checks": ["readiness_evidence_incomplete"] if checkpoint_failure else []}

        monkeypatch.setattr(testnet_application, "_ExtendedTestnetObservation", RecordedCheckpointObserver)
    adapter = _Adapter()
    monkeypatch.setattr(
        testnet_application,
        "reopen_testnet_application",
        lambda *_args, **_kwargs: runtime,
    )
    monkeypatch.setattr(
        testnet_application,
        "_refresh_testnet_active_account_overlap",
        lambda *_args, **_kwargs: None,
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
        if active_seconds == 21600 and elapsed[0] < 3600:
            elapsed[0] = elapsed[0] + 1 if elapsed[0] < 6 else 3600
        else:
            elapsed[0] = active_seconds

    interrupt_checks = 0

    def stop_requested() -> bool:
        nonlocal interrupt_checks
        interrupt_checks += 1
        if interrupt and interrupt_checks == 2:
            active_clock[0] += timedelta(seconds=1)
            return True
        return False

    def run_session(supplied_session, supplied_adapter, **kwargs):
        if active_seconds == 3600:
            # The strict deadline test uses a stub without the observer's
            # typed feeds. The recorded lifecycle exercises those feeds.
            kwargs.pop("monitor_evidence_file", None)
        return run_testnet_active_session(
            supplied_session,
            supplied_adapter,
            sleep=sleep,
            monotonic=lambda: elapsed[0],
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
            "GRIDLAB_TESTNET_ACTIVE_SECONDS": str(active_seconds),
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
    if active_seconds == 3600:
        assert elapsed[0] == 3600
        assert adapter.commands[1][1] == DomainTime(_NOW.value + timedelta(seconds=1))
    if active_seconds == 21600:
        assert elapsed[0] == (3600 if checkpoint_failure else 21600)
        assert bool(report["first_hour_checkpoint"]["failed_checks"]) == checkpoint_failure
    assert all(call[0] is adapter for call in runtime.dispatch_calls)
    assert report["stop_reason"] == (
        "first_hour_qualification_failed" if checkpoint_failure
        else "operator_interrupt" if interrupt else "active_window_expired"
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
            self.dispatch_interlock_active = False

        def projection(self):
            return SimpleNamespace(
                run_id=content_identity("test-run", 1),
                runtime_phase=SimpleNamespace(value="READY"),
                safety_posture=SimpleNamespace(value="NORMAL"),
                dispatch_interlock_active=self.dispatch_interlock_active,
                command_states=(),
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
            if self.requests[-1].kind.value == "OPERATOR_STOP":
                self.dispatch_interlock_active = True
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

    recovered_candidate_id = content_identity("recovered-rest-terminal-order", 1)

    class _RecoveredRuntime:
        def __init__(self) -> None:
            self.active_since = DomainTime(_NOW.value - timedelta(seconds=45))
            self.active_duration_seconds = 300
            self.placement_intents = 2
            self.resolutions = []
            self.dispatch_calls = 0

        def testnet_fill_consequence_candidates(self):
            return (SimpleNamespace(managed_order_id=recovered_candidate_id),)

        def resolve_testnet_fill_consequence(self, **kwargs):
            self.resolutions.append(kwargs)
            return SimpleNamespace(disposition=SimpleNamespace(value="DEFERRED"))

    class _RuntimeAPI:
        captured = None
        reopened = _RecoveredRuntime()

        @classmethod
        def load_testnet_seed_snapshot(cls, _path):
            return SimpleNamespace(
                context=SimpleNamespace(
                    origin_account_marker=SimpleNamespace(update_time_ms=0),
                    account_scope_id=scope_id,
                    generation_id=generation_id,
                    limits=config.runtime_limits(),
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
            return cls.reopened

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

    assert result is _RuntimeAPI.reopened
    assert len(retained_overlap) == 1
    assert type(retained_overlap[0]) is TestnetRestOverlapEvidence
    assert retained_overlap[0].trade_history_complete is True
    assert rest_api.trade_cursor == 0
    assert _RuntimeAPI.captured["account_marker"].known_order_ids == ()
    observations = _RuntimeAPI.captured["authenticated_observations"]
    assert any(getattr(item, "trade_id", None) == 0 for item in observations)
    assert _RuntimeAPI.captured["observed_at"] == _NOW
    assert "synthetic-recovery-secret" not in repr(credential)
    assert _RuntimeAPI.reopened.resolutions == [
        {
            "managed_order_id": recovered_candidate_id,
            "safety_evaluation": None,
            "committed_at": _NOW,
        }
    ]
    assert _RuntimeAPI.reopened.active_since == DomainTime(
        _NOW.value - timedelta(seconds=45)
    )
    assert _RuntimeAPI.reopened.active_duration_seconds == 300
    assert _RuntimeAPI.reopened.placement_intents == 2
    assert _RuntimeAPI.reopened.dispatch_calls == 0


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
    derive_initial_epoch_with_diagnostic = (
        canonical_initial_epoch.derive_initial_epoch_with_economic_diagnostic
    )

    def observe_initial_roles(*args, **kwargs):
        requested_initial_roles.append(tuple(kwargs["initial_roles"]))
        return derive_initial_epoch_with_diagnostic(*args, **kwargs)

    monkeypatch.setattr(
        canonical_initial_epoch,
        "derive_initial_epoch_with_economic_diagnostic",
        observe_initial_roles,
    )

    config = TestnetApplicationConfig(
        mode=TestnetMode.STRATEGY,
        database_path=tmp_path / "seed.sqlite3",
        initial_quote_allocation_usdt=Decimal("25"),
        initial_base_allocation=Decimal("0.001"),
        grid_quote_principal_usdt=Decimal("6.5"),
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

    with pytest.raises(
        ValueError,
        match="canonical Testnet strategy plan was refused: capital_and_fee_coverage=planned_obligations_exceed_capital_envelope",
    ):
        build_testnet_runtime_seed(
            config=replace(config, initial_quote_allocation_usdt=Decimal("15")),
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
    assert len(built.seed.active_epoch.plan.obligations) == 3
    assert sum(
        obligation.role == "BUY"
        for obligation in built.seed.active_epoch.plan.obligations
    ) == 2
    assert sum(
        obligation.role == "SELL"
        for obligation in built.seed.active_epoch.plan.obligations
    ) == 1
    assert built.seed.inventory_basis.authoritative is True
    assert built.seed.inventory_basis.quantity.decimal == Decimal("0.001")
    assert requested_initial_roles == [("BUY",), ("BUY",)]
    assert built.seed.inventory_basis.source.startswith("binance-testnet")
    quote_plan = built.seed.active_epoch.plan.allocation_assumptions
    assert quote_plan.quote_allocation.decimal + quote_plan.fee_reserve.decimal <= 25
    assert quote_plan.fee_reserve.decimal == Decimal("5")
    assert all(
        Decimal("5")
        <= obligation.fixed_quote_principal.decimal
        <= Decimal("6.5")
        for obligation in built.seed.active_epoch.plan.obligations
    )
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
    ("status", "expected_fill_consequence_resolutions"),
    [("PARTIALLY_FILLED", 0), ("FILLED", 1)],
)
def test_authenticated_active_fill_refreshes_rest_and_only_full_fill_resolves_consequence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    expected_fill_consequence_resolutions: int,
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
        testnet_bound_venue_order_ids = frozenset()
        testnet_context = SimpleNamespace(
            origin_account_marker=SimpleNamespace(update_time_ms=0),
            account_scope_id=scope_id,
            generation_id=generation_id,
        )
        testnet_last_observed_trade_id = 42

        def __init__(self) -> None:
            self.observations = []
            self.fill_consequence_candidates = []
            self.fill_consequence_resolutions = []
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

        def testnet_fill_consequence_candidates(self):
            return tuple(self.fill_consequence_candidates)

        def resolve_testnet_fill_consequence(self, **kwargs):
            self.fill_consequence_resolutions.append(kwargs)
            return SimpleNamespace(
                disposition=SimpleNamespace(value="DEFERRED"),
            )

    runtime = _Runtime()
    managed_order_id = content_identity("active-fill-managed-order", 1)
    if status == "FILLED":
        runtime.fill_consequence_candidates.append(
            SimpleNamespace(managed_order_id=managed_order_id)
        )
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
        seed=SimpleNamespace(active_epoch=SimpleNamespace(epoch_id=content_identity("active-fill-epoch", 1))),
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
    assert len(runtime.fill_consequence_resolutions) == expected_fill_consequence_resolutions
    if expected_fill_consequence_resolutions:
        assert runtime.fill_consequence_resolutions == [
            {
                "managed_order_id": managed_order_id,
                "safety_evaluation": None,
                "committed_at": _NOW,
            }
        ]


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
        best_bid_offer=object(),
    )
    current_fee = SimpleNamespace(
        kind=SimpleNamespace(value="BBO"),
        symbol="BNBUSDT",
        best_bid_offer=object(),
    )

    _retain_testnet_live_market_evidence(session, newest_kline)
    _retain_testnet_live_market_evidence(session, current_btc)
    _retain_testnet_live_market_evidence(session, current_fee)

    assert len(session.latest_closed_klines) == config.initial_kline_bars
    assert session.latest_closed_klines[-1] is newest_kline
    assert session.latest_closed_klines[0].source_sequence == 2
    assert session.current_best_bid_event is current_btc
    assert session.fee_reserve_best_bid_events == (current_fee,)


@pytest.mark.parametrize(
    "scenario",
    [
        "same_bar",
        "completed_bar_rollover",
        "venue_rules_changed_after_rollover",
        "digest_mismatch",
        "expired_preview",
        "bbo_aged_past_five_seconds",
        "bbo_ages_after_start_confirmation",
        "operator_stopped_before_start",
        "strategy_trend_after_rollover",
        "frozen_posture_at_start",
        "long_startup_same_bar",
        "fill_restart_stop",
        "rest_depth_fallback_m3_lifecycle",
        "active_depth_snapshot_after_ack",
    ],
)
def test_recorded_strategy_application_previews_starts_and_dispatches_first_canonical_order(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    _run_recorded_strategy_application(tmp_path, capsys, monkeypatch, scenario)


def _run_recorded_strategy_application(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    *,
    app_started_at: datetime | None = None,
) -> dict[str, object] | None:
    from dataclasses import replace

    from gridlab.accounting.allocation import Account
    from gridlab.runtime.binance_public import BinanceGenerationStarted
    from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime
    from gridlab.runtime.testnet_application import TestnetApplicationStartupSession
    from gridlab.runtime.testnet import (
        BinanceTestnetAdapter,
        BinanceTestnetCredential,
        TestnetPlanAuthorization,
        managed_client_order_id,
    )
    from gridlab.runtime.testnet_private_api import TestnetRestEvidence
    from gridlab.runtime.testnet_transport import (
        RecordedTestnetUserStreamTransport,
        RecordedTestnetWebSocketSession,
        TestnetHttpResponse,
    )
    from gridlab.runtime.testnet_user_stream import BinanceSpotTestnetUserDataStreamClient
    from urllib.parse import parse_qs

    active_depth_boundary = scenario == "active_depth_snapshot_after_ack"
    if active_depth_boundary or app_started_at is not None:
        import socket

        def deny_network_connect(*_args, **_kwargs):
            raise AssertionError("recorded Testnet characterization attempted network I/O")

        monkeypatch.setattr(socket.socket, "connect", deny_network_connect)
        monkeypatch.setattr(socket.socket, "connect_ex", deny_network_connect)
    if active_depth_boundary:
        scenario = "rest_depth_fallback_m3_lifecycle"

    # Pin the wall clock to :20 of a minute so a completed 1m bar can roll over
    # deterministically between preview and START.
    app_start = DomainTime(
        app_started_at or datetime.now(timezone.utc).replace(second=20, microsecond=0)
    )
    app_clock = [app_start.value]

    import gridlab.runtime.isolated as isolated_runtime

    class _ControlledRuntimeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = app_clock[0]
            return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)

    monkeypatch.setattr(isolated_runtime, "datetime", _ControlledRuntimeDateTime)

    account_calls = 0
    joined_restart_lifecycle = scenario in {
        "fill_restart_stop",
        "rest_depth_fallback_m3_lifecycle",
    }

    def clock() -> DomainTime:
        return DomainTime(app_clock[0])

    class _RecordedRestApi:
        def __init__(self) -> None:
            self.paths: list[str] = []
            self.open_order_rows: list[dict[str, object]] = []
            self.trade_rows: list[dict[str, object]] = []
            self.balances = {
                "BTC": {
                    "free": Decimal(
                        "0.0103" if scenario == "rest_depth_fallback_m3_lifecycle" else "0.001"
                    ),
                    "locked": Decimal("0"),
                },
                "USDT": {"free": Decimal("1000"), "locked": Decimal("0")},
            }
            self.next_order_id = 7010
            self.tick_size = "0.01"
            self.account_update_time_ms: int | None = None
            self.reconciled_order_counts: list[int] = []
            self.venue_order_ids_by_client_id: dict[str, str] = {}
            self.query_order_selectors: list[tuple[int | None, str | None]] = []
            self.runtime = None

        def accept_order(self, command) -> str:
            order_id = self.next_order_id
            self.next_order_id += 1
            quantity = command.quantity.decimal
            price = command.price.decimal
            client_order_id = managed_client_order_id(command)
            if command.side == "BUY":
                locked_asset = "USDT"
                locked_amount = quantity * price
            else:
                locked_asset = "BTC"
                locked_amount = quantity
            balance = self.balances[locked_asset]
            balance["free"] -= locked_amount
            balance["locked"] += locked_amount
            self.account_update_time_ms = int(clock().value.timestamp() * 1000)
            self.open_order_rows.append(
                {
                    "symbol": "BTCUSDT",
                    "clientOrderId": client_order_id,
                    "orderId": order_id,
                    "status": "NEW",
                    "origQty": format(quantity, "f"),
                    "executedQty": "0",
                    "cummulativeQuoteQty": "0",
                    "updateTime": int(clock().value.timestamp() * 1000),
                }
            )
            self.venue_order_ids_by_client_id[client_order_id] = str(order_id)
            return str(order_id)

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
                                {"filterType": "PRICE_FILTER", "minPrice": "0.01", "maxPrice": "1000000", "tickSize": self.tick_size},
                                {"filterType": "LOT_SIZE", "minQty": "0.00001", "maxQty": "1000", "stepSize": "0.00001"},
                                {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
                                {"filterType": "MAX_NUM_ORDERS", "maxNumOrders": 100},
                            ],
                        }
                    ]
                },
            )

        def open_orders(self, *, symbol: str | None = None):
            assert symbol == "BTCUSDT"
            return self.evidence(
                "/api/v3/openOrders",
                [
                    row for row in self.open_order_rows
                    if row["status"] in {"NEW", "PARTIALLY_FILLED"}
                ],
            )

        def query_order(
            self,
            *,
            symbol: str,
            order_id: int | None = None,
            orig_client_order_id: str | None = None,
        ):
            assert symbol == "BTCUSDT"
            assert (order_id is None) != (orig_client_order_id is None)
            self.query_order_selectors.append((order_id, orig_client_order_id))
            row = next(
                item for item in self.open_order_rows
                if (
                    item["orderId"] == order_id
                    if order_id is not None
                    else item["clientOrderId"] == orig_client_order_id
                )
            )
            return self.evidence("/api/v3/order", dict(row))

        def my_trades(self, *, symbol: str, order_id=None, from_id=None, limit=1000):
            assert symbol == "BTCUSDT"
            # Recorded pre-run account history: an old trade of an unrelated order.
            history = [
                {
                    "symbol": "BTCUSDT",
                    "id": 41,
                    "orderId": 9001,
                    "orderListId": -1,
                    "price": "99.00000000",
                    "qty": "0.01000000",
                    "quoteQty": "0.99000000",
                    "commission": "0.00000100",
                    "commissionAsset": "BTC",
                    "time": int((app_start.value - timedelta(hours=16)).timestamp() * 1000),
                    "isBuyer": True,
                    "isMaker": True,
                    "isBestMatch": True,
                }
            ]
            return self.evidence(
                "/api/v3/myTrades",
                [
                    row
                    for row in (*history, *self.trade_rows)
                    if (from_id is None or row["id"] >= from_id)
                    and (order_id is None or row["orderId"] == order_id)
                ],
            )

        def cancel_order(self, command) -> str:
            intent = next(
                state.intent
                for state in self.runtime.command_states()
                if state.intent.managed_order_id == command.managed_order_id
                and state.intent.command_kind.value != "CANCEL_MANAGED_ORDER"
            )
            client_order_id = managed_client_order_id(intent)
            venue_order_id = self.venue_order_ids_by_client_id[client_order_id]
            for row in self.open_order_rows:
                if row["clientOrderId"] == client_order_id:
                    row["status"] = "CANCELED"
                    row["updateTime"] = int(clock().value.timestamp() * 1000)
                    remaining = Decimal(row["origQty"]) - Decimal(row["executedQty"])
                    asset = "USDT" if intent.side == "BUY" else "BTC"
                    release = (
                        remaining * Decimal(intent.price.decimal)
                        if intent.side == "BUY"
                        else remaining
                    )
                    self.balances[asset]["locked"] -= release
                    self.balances[asset]["free"] += release
            self.account_update_time_ms = int(clock().value.timestamp() * 1000)
            return venue_order_id

        def account(self):
            nonlocal account_calls
            if account_calls == 0:
                # The long-startup case simulates authenticated bootstrap work
                # exceeding the connector's raw-frame residence window.
                app_clock[0] += timedelta(
                    seconds=16 if scenario == "long_startup_same_bar" else 4
                )
            account_calls += 1
            if self.account_update_time_ms is None:
                self.account_update_time_ms = int(clock().value.timestamp() * 1000)
            self.reconciled_order_counts.append(len(self.open_order_rows))
            return self.evidence(
                "/api/v3/account",
                {
                    "accountType": "SPOT",
                    "updateTime": self.account_update_time_ms,
                    "balances": [
                        {
                            "asset": asset,
                            "free": format(balance["free"], "f"),
                            "locked": format(balance["locked"], "f"),
                        }
                        for asset, balance in sorted(self.balances.items())
                    ],
                },
            )

    class _CredentialProvider:
        def load(self, _environ=None) -> TestnetCredentialMaterial:
            return TestnetCredentialMaterial(
                api_key="recorded-strategy-key",
                api_secret="recorded-strategy-secret",
                credential_version="recorded-strategy-testnet-v1",
            )

    class _Resource:
        def close(self) -> None:
            return None

    class _PrivateClient(_Resource):
        def connect(self):
            return SimpleNamespace(subscription_id=17, close=lambda: None)

    class _Pump(_Resource):
        def __init__(self, records: list[object]) -> None:
            self.records = list(records)
            self.consumed: list[object] = []

        def next(self, *, timeout_seconds: float) -> object:
            assert timeout_seconds > 0
            if not self.records:
                raise TimeoutError("recorded stream has no current BBO")
            item = self.records.pop(0)
            if callable(item):
                item = item()
            self.consumed.append(item)
            return item

        def poll(self, *, timeout_seconds: float) -> object | None:
            return self.next(timeout_seconds=1.0) if self.records else None

    config = TestnetApplicationConfig(
        mode=TestnetMode.STRATEGY,
        database_path=tmp_path / "recorded-strategy.sqlite3",
        max_managed_capital_usdt=(
            Decimal("160") if scenario == "rest_depth_fallback_m3_lifecycle" else None
        ),
        initial_quote_allocation_usdt=(
            Decimal("150") if scenario == "rest_depth_fallback_m3_lifecycle" else Decimal("25")
        ),
        initial_base_allocation=(
            Decimal("0") if scenario == "rest_depth_fallback_m3_lifecycle" else Decimal("0.001")
        ),
        grid_quote_principal_usdt=(
            Decimal("15") if scenario == "rest_depth_fallback_m3_lifecycle" else Decimal("6.5")
        ),
        credential_provider=_CredentialProvider(),
    )
    market_config = config.market_data_config()
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint=market_config.websocket_endpoint,
        subscriptions=market_config.stream_names,
        source_identity=content_identity("recorded-strategy-market-generation", 1),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(app_start.value - timedelta(minutes=2)),
        ended_at=None,
    )

    def bbo(update_id: int, received_at: DomainTime, generation_identity: str | None = None):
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
            generation_identity=generation_identity or generation.source_identity,
        )

    def rest_depth_bbo(generation_identity: str):
        from gridlab.runtime.testnet_bbo import testnet_rest_depth_quote

        request_started_at = clock()
        response_received_at = DomainTime(
            request_started_at.value + timedelta(milliseconds=300)
        )
        app_clock[0] = response_received_at.value
        return testnet_rest_depth_quote(
            symbol=config.symbol,
            generation_identity=generation_identity,
            request_started_at=request_started_at,
            response_received_at=response_received_at,
            source_payload=json.dumps(
                {
                    "lastUpdateId": 510,
                    "bids": [["100.49", "0.5"]],
                    "asks": [["100.50", "0.5"]],
                },
                separators=(",", ":"),
            ),
        )

    stale_bbo = bbo(98, DomainTime(app_start.value - timedelta(seconds=6)))
    current_bbo = bbo(99, app_start)
    first_open_ms = (
        int(app_start.value.replace(second=0, microsecond=0).timestamp() * 1000)
        - 120 * 60_000
    )
    rows = [_kline(first_open_ms + index * 60_000) for index in range(120)]
    rows.append(_kline(first_open_ms + 120 * 60_000))
    bootstrap_init = TestnetKlineBootstrap.__init__

    def recorded_bootstrap_init(self, *, config, transport=None):
        bootstrap_init(self, config=config, transport=_RecordedKlineTransport(rows))

    monkeypatch.setattr(TestnetKlineBootstrap, "__init__", recorded_bootstrap_init)
    api = _RecordedRestApi()

    def rest_api_factory(_credential):
        return api

    stale_config = replace(config, database_path=tmp_path / "recorded-stale.sqlite3")
    with pytest.raises(TimeoutError, match="no current BBO"):
        start_new_testnet_application(
            stale_config,
            clock=clock,
            monotonic=lambda: 0.0,
            rest_api_factory=rest_api_factory,
            public_record_pump_factory=lambda _config: _Pump(
                [BinanceGenerationStarted(generation), stale_bbo]
            ),
            private_stream_client_factory=lambda _credential: _PrivateClient(),
        )

    # A real connector bridge failure must reach the CLI evidence artifact with
    # its bounded timing and update-ID detail, for both depth-bridge incidents.
    from test_ticket164_testnet_public_market import (
        _ControlledMonotonic,
        _OpenAfterMessagesWebSocketSession,
        _RecordedWebSocketSession,
        _connector,
        _depth_message,
        _restore_frame_buffer,
    )

    def failing_bridge_records(scenario: str) -> list[object]:
        monotonic = _ControlledMonotonic()
        if scenario == "stale":
            connector, _rest, _ws = _connector(
                sessions=(_RecordedWebSocketSession((_depth_message(),)),),
                monotonic=monotonic,
                advances_by_request=(2.25,),
            )
        else:
            connector, _rest, _ws = _connector(
                sessions=(
                    _OpenAfterMessagesWebSocketSession(
                        (_depth_message(first_update_id=100, final_update_id=100),),
                        monotonic=monotonic,
                    ),
                ),
                monotonic=monotonic,
            )
        try:
            return list(connector.records(max_reconnects=0))
        finally:
            _restore_frame_buffer(connector)

    for bridge_scenario, kind in (("stale", "STALE_MARKET_EVENT"), ("timeout", "DEPTH_BRIDGE_TIMEOUT")):
        bridge_records = failing_bridge_records(bridge_scenario)
        generation_started = next(
            record for record in bridge_records if isinstance(record, BinanceGenerationStarted)
        )
        assert generation_started.generation.source_name == "binance-testnet-public"
        artifact = tmp_path / f"bridge-{bridge_scenario}.json"

        def failing_run(supplied_config, _records=bridge_records):
            return start_new_testnet_application(
                replace(supplied_config, credential_provider=_CredentialProvider()),
                clock=clock,
                monotonic=lambda: 0.0,
                rest_api_factory=rest_api_factory,
                public_record_pump_factory=lambda _config: _Pump(list(_records)),
                private_stream_client_factory=lambda _credential: _PrivateClient(),
            )

        app_clock[0] = app_start.value
        assert application_main(
            ["plan-preview", "--evidence-file", str(artifact)],
            fresh_run_factory=failing_run,
            clock=clock,
            environ={
                "GRIDLAB_TESTNET_MODE": "strategy",
                "GRIDLAB_TESTNET_DATABASE": str(tmp_path / f"bridge-{bridge_scenario}.sqlite3"),
                "GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT": "25",
                "GRIDLAB_TESTNET_INITIAL_BASE_ALLOCATION": "0.001",
                "GRIDLAB_TESTNET_GRID_PRINCIPAL_USDT": "6.5",
            },
        ) == 3
        capsys.readouterr()
        evidence = json.loads(artifact.read_text(encoding="utf-8"))
        fields = evidence["connector_detail_fields"]
        assert evidence["failed_condition"] == kind
        assert evidence["startup_phase"] == "first_run_market_readiness"
        assert evidence["order_actions"] == "none"
        assert fields["snapshot_last_update_id"] == "100"
        assert fields["snapshot_request_ms"].isdigit()
        assert fields["snapshot_attempt"] == "1"
        assert fields["queue_capacity_frames"].isdigit()
        assert fields["max_event_age_ms"] == "2000"
        assert fields["next_expected_update_id"] == "101"
        assert fields["frames_buffered_at_snapshot_return"].isdigit()
        assert evidence["reader_received_frames_during_snapshot"] is True
        assert "frame_residence_ms_max" in fields or "queue_age_ms" in fields
        if bridge_scenario == "stale":
            assert fields["frame_first_update_id"] == "101"
            assert fields["frame_final_update_id"] == "101"
            assert float(fields["queue_age_ms"]) > 2000
        else:
            assert fields["observed_update_ranges"] == "[100-100]"
            assert fields["bridge_timeout_ms"] == "500"
            assert fields["bridge_elapsed_ms"].isdigit()
        assert _depth_message() not in artifact.read_text(encoding="utf-8")

    app_clock[0] = app_start.value
    account_calls = 0
    api = _RecordedRestApi()
    pumps: list[_Pump] = []
    sessions: list[TestnetApplicationStartupSession] = []

    def fresh_run(supplied_config: TestnetApplicationConfig):
        pump = _Pump(
            [
                BinanceGenerationStarted(generation),
                stale_bbo,
                *(
                    [lambda: rest_depth_bbo(generation.source_identity)]
                    if scenario == "rest_depth_fallback_m3_lifecycle"
                    else []
                ),
                *(
                    [lambda index=index: bbo(100 + index, clock()) for index in range(8)]
                    if scenario == "long_startup_same_bar"
                    else (
                        []
                        if scenario == "rest_depth_fallback_m3_lifecycle"
                        else [current_bbo]
                    )
                ),
            ]
        )
        pumps.append(pump)

        def start_public_pump(_config):
            if scenario == "long_startup_same_bar":
                assert account_calls >= 2, "authenticated preparation opened a live queue"
                # Model the observed 7.750 s wait from initial account overlap
                # to seed funding while the public generation becomes ready.
                app_clock[0] += timedelta(milliseconds=7750)
            return pump

        session = start_new_testnet_application(
            replace(supplied_config, credential_provider=_CredentialProvider()),
            clock=clock,
            monotonic=lambda: 0.0,
            rest_api_factory=rest_api_factory,
            public_record_pump_factory=start_public_pump,
            private_stream_client_factory=lambda _credential: _PrivateClient(),
        )
        sessions.append(session)
        return session

    env = {
        "GRIDLAB_TESTNET_MODE": "strategy",
        "GRIDLAB_TESTNET_DATABASE": str(config.database_path),
        "GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT": "25",
        "GRIDLAB_TESTNET_INITIAL_BASE_ALLOCATION": "0.001",
        "GRIDLAB_TESTNET_GRID_PRINCIPAL_USDT": "6.5",
        "GRIDLAB_TESTNET_API_KEY": "recorded-strategy-key",
        "GRIDLAB_TESTNET_API_SECRET": "recorded-strategy-secret",
        "GRIDLAB_TESTNET_CREDENTIAL_VERSION": "recorded-strategy-testnet-v1",
    }
    if scenario == "long_startup_same_bar":
        env.update(
            GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT="150",
            GRIDLAB_TESTNET_MAX_MANAGED_CAPITAL_USDT="160",
            GRIDLAB_TESTNET_GRID_PRINCIPAL_USDT="15",
            GRIDLAB_TESTNET_INITIAL_BASE_ALLOCATION="0",
        )
    elif scenario == "rest_depth_fallback_m3_lifecycle":
        env.update(
            GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT="150",
            GRIDLAB_TESTNET_MAX_MANAGED_CAPITAL_USDT="160",
            GRIDLAB_TESTNET_GRID_PRINCIPAL_USDT="15",
            GRIDLAB_TESTNET_INITIAL_BASE_ALLOCATION="0",
        )
    assert application_main(
        ["plan-preview"],
        fresh_run_factory=fresh_run,
        clock=clock,
        environ=env,
    ) == 0
    preview_report = json.loads(capsys.readouterr().out)
    preview = SQLiteModeIsolatedRuntime.load_testnet_plan_preview(config.database_path)
    startup_session = sessions[0]
    assert preview_report["preview_digest"] == preview.preview_digest
    assert preview_report["plan_confirmation_required"] is True
    if scenario == "long_startup_same_bar":
        # Strategy input, account, clock and BBO were each re-observed at the final
        # boundary; none is a relabelled copy of the long-startup observation.
        final_at = clock().value
        assert startup_session.runtime.allocation_projection().balance(
            "USDT", Account.AVAILABLE
        ) == Decimal("150")
        assert startup_session.runtime.testnet_budget_snapshot().managed_capital_quote_equivalent.decimal == Decimal("155")
        assert startup_session.latest_closed_klines[-1].received_time.value >= (
            app_start.value + timedelta(seconds=16)
        )
        for observed_at in (
            startup_session.latest_closed_klines[-1].received_time,
            startup_session.rest_overlap_evidence.account_state.received_time,
            startup_session.clock_evidence.response_received_at,
            startup_session.current_best_bid_event.received_time,
        ):
            assert timedelta(0) <= final_at - observed_at.value <= timedelta(seconds=5)
    elif scenario == "rest_depth_fallback_m3_lifecycle":
        # Free account base holdings are not implicitly assigned to a new run.
        allocation = startup_session.runtime.allocation_projection()
        assert api.balances["BTC"]["free"] == Decimal("0.0103")
        assert allocation.balance("BTC", Account.INVENTORY) == 0
        assert allocation.balance("USDT", Account.AVAILABLE) == 150
        selected = startup_session.current_best_bid_event
        assert selected is not None
        assert selected.stream_name == "depth-rest-bbo"
        assert selected.book_ticker is None
        assert selected.canonical_event is not None
        assert selected.canonical_event.schema == "binance-testnet-rest-depth-bbo/v1"
        assert selected.best_bid_offer is not None
        assert selected.best_bid_offer.bid_price == "100.49"
        assert selected.best_bid_offer.event_time.value < selected.best_bid_offer.received_time.value
        assert startup_session.rest_overlap_evidence.account_state.received_time.value >= (
            selected.best_bid_offer.received_time.value
        )
    else:
        assert startup_session.rest_overlap_evidence.account_state.received_time.value - (
            current_bbo.received_time.value
        ) == timedelta(seconds=4)
        assert pumps[0].consumed[1:] == [stale_bbo, current_bbo]
    assert api.paths.count("/api/v3/account") >= 2
    assert preview.order_intents
    assert all(
        intent.command_kind in {"BOOTSTRAP_BUY", "PLACE_RUNG_ORDER"}
        and intent.schema_version == "testnet-plan-order-terms/v1"
        and intent.intent_fingerprint.startswith("sha256:")
        and intent.symbol == config.symbol
        and dict(intent.wire_parameters)["newClientOrderId"] == intent.client_order_id
        for intent in preview.order_intents
    )

    active_sessions: list[TestnetApplicationStartupSession] = []
    private_events: list[dict[str, object]] = []
    private_event_ack_counts: list[int] = []
    duplicate_terminal_frame: list[object] = []

    def admit_recorded_private_event(event: dict[str, object]) -> object:
        assert active_sessions
        request_id = f"recorded-private-{len(private_events) + 1}"
        subscription_id = 17
        socket = RecordedTestnetWebSocketSession(
            [
                json.dumps({"id": request_id, "status": 200, "result": {"subscriptionId": subscription_id}}),
                json.dumps({"subscriptionId": subscription_id, "event": event}),
            ]
        )
        ws_transport = RecordedTestnetUserStreamTransport([socket])
        credential = BinanceTestnetCredential(
            api_key="recorded-strategy-key",
            api_secret="recorded-strategy-secret",
            key_vault_version="recorded-strategy-testnet-v1",
        )
        connection = BinanceSpotTestnetUserDataStreamClient(
            ws_transport,
            credential,
            clock=clock,
            timestamp_clock=clock,
            request_id=lambda: request_id,
        ).connect()
        assert ws_transport.calls == ["wss://ws-api.testnet.binance.vision/ws-api/v3"]
        sent = json.loads(socket.sent[0])
        assert sent["method"] == "userDataStream.subscribe.signature"
        assert sent["params"]["apiKey"] == credential.api_key
        assert sent["params"]["signature"]
        frame = connection.receive()
        private_events.append(dict(event))
        private_event_ack_counts.append(adapter.dispatch_count)
        from gridlab.runtime.testnet_application import _admit_testnet_private_frame

        _admit_testnet_private_frame(active_sessions[-1], frame, clock=clock)
        connection.close()
        return frame

    def execution_report_for_order(command, order_id: str, *, status: str) -> dict[str, object]:
        client_id = managed_client_order_id(command)
        row = next(item for item in api.open_order_rows if item["clientOrderId"] == client_id)
        event_at = int(clock().value.timestamp() * 1000)
        return {
            "e": "executionReport",
            "E": event_at,
            "s": config.symbol,
            "c": f"cancel-{order_id}" if status == "CANCELED" else client_id,
            "C": client_id if status == "CANCELED" else "",
            "S": command.side,
            "o": "LIMIT_MAKER",
            "f": "GTC",
            "q": str(row["origQty"]),
            "p": format(command.price.decimal, "f"),
            "x": status,
            "X": status,
            "i": int(order_id),
            "l": "0",
            "z": str(row["executedQty"]),
            "L": "0",
            "n": "0",
            "N": "USDT",
            "T": event_at,
            "t": -1,
            "I": 1,
            "Z": str(row["cummulativeQuoteQty"]),
            "Y": "0",
        }

    class _RecordedOrderTransport:
        base_url = "https://testnet.binance.vision"

        def __init__(self) -> None:
            self.requests: list[tuple[str, str, dict[str, list[str]]]] = []
            self.commands: list[object] = []
            self.responses: list[dict[str, object]] = []

        def request(self, method, path, *, query="", api_key=None, timeout_seconds=10.0):
            assert api_key == "recorded-strategy-key"
            assert timeout_seconds > 0
            params = parse_qs(query, keep_blank_values=True)
            self.requests.append((method, path, params))
            client_id = params.get("newClientOrderId", params.get("origClientOrderId", [None]))[0]
            assert client_id is not None
            runtime = api.runtime
            command = next(
                state.intent
                for state in runtime.command_states()
                if managed_client_order_id(state.intent) == client_id
            )
            self.commands.append(command)
            if method == "POST" and path == "/api/v3/order":
                venue_id = api.accept_order(command)
                if not any(item["x"] == "NEW" for item in private_events):
                    # The authenticated user stream may establish the venue
                    # identity before the REST submission acknowledgement.
                    admit_recorded_private_event(
                        execution_report_for_order(command, venue_id, status="NEW")
                    )
                body = {
                    "symbol": "BTCUSDT",
                    "orderId": int(venue_id),
                    "clientOrderId": client_id,
                    "status": "NEW",
                    "transactTime": int(clock().value.timestamp() * 1000),
                }
            else:
                assert method == "DELETE" and path == "/api/v3/order"
                order_command = next(
                    state.intent
                    for state in runtime.command_states()
                    if managed_client_order_id(state.intent) == client_id
                    and state.intent.command_kind.value != "CANCEL_MANAGED_ORDER"
                )
                venue_id = api.cancel_order(order_command)
                terminal_event = execution_report_for_order(
                    order_command, venue_id, status="CANCELED"
                )
                duplicate_terminal_frame[:] = [
                    admit_recorded_private_event(terminal_event)
                ]
                body = {
                    "symbol": "BTCUSDT",
                    "orderId": int(venue_id),
                    "origClientOrderId": client_id,
                    "clientOrderId": f"cancel-{venue_id}",
                    "status": "CANCELED",
                    "transactTime": int(clock().value.timestamp() * 1000),
            }
            raw = json.dumps(body, separators=(",", ":"))
            self.responses.append(body)
            return TestnetHttpResponse(200, {}, body, raw)

    recorded_transport = _RecordedOrderTransport()
    authorization = TestnetPlanAuthorization.authorize(
        preview,
        operator_id="recorded-strategy-operator",
        confirmed_at=clock(),
        expires_at=preview.expires_at,
    )
    adapter = BinanceTestnetAdapter(
        transport=recorded_transport,
        credential=BinanceTestnetCredential(
            api_key="recorded-strategy-key",
            api_secret="recorded-strategy-secret",
            key_vault_version="recorded-strategy-testnet-v1",
        ),
        symbol=config.symbol,
        rules=startup_session.venue_rules,
        generation=startup_session.runtime.testnet_context.testnet_generation,
        authorization=authorization,
        clock=None,
    )

    original_open = testnet_application._open_existing_testnet_application_session
    session_clock = lambda: DomainTime(app_clock[0])  # noqa: E731
    reopened_pumps: list[_Pump] = []
    resumed_sessions: list[TestnetApplicationStartupSession] = []
    strategy_budget_before_restart: list[tuple[DomainTime, int]] = []

    def open_existing(_config, *, clock=None, cancel_only=False):
        if cancel_only:
            return original_open(
                _config,
                clock=session_clock,
                monotonic=lambda: 0.0,
                rest_api_factory=rest_api_factory,
                cancel_only=True,
            )
        if scenario in {
            "completed_bar_rollover",
            "venue_rules_changed_after_rollover",
            "strategy_trend_after_rollover",
            "fill_restart_stop",
            "rest_depth_fallback_m3_lifecycle",
        }:
            # Production reopen path: fresh Kline REST window, new generation, and
            # a stale queued BBO that must be skipped in favour of the current one.
            replacement = replace(
                generation,
                source_identity=content_identity(
                    "recorded-strategy-market-generation",
                    2 + len(reopened_pumps),
                ),
                started_at=session_clock(),
            )
            pump = _Pump(
                [
                    BinanceGenerationStarted(replacement),
                    bbo(
                        120,
                        DomainTime(session_clock().value - timedelta(seconds=6)),
                        replacement.source_identity,
                    ),
                    *(
                        [lambda: rest_depth_bbo(replacement.source_identity)]
                        if scenario == "rest_depth_fallback_m3_lifecycle"
                        else [bbo(121, session_clock(), replacement.source_identity)]
                    ),
                ]
            )
            reopened_pumps.append(pump)
            return original_open(
                _config,
                clock=session_clock,
                monotonic=lambda: 0.0,
                rest_api_factory=rest_api_factory,
                public_record_pump_factory=lambda _config: pump,
                private_stream_client_factory=lambda _credential: _PrivateClient(),
            )
        if scenario == "bbo_ages_after_start_confirmation":
            reopened = replace(
                startup_session,
                market_pump=_Pump(
                    [lambda: bbo(130, session_clock(), generation.source_identity)]
                ),
                private_client=_Resource(),
                private_connection=SimpleNamespace(subscription_id=17, close=lambda: None),
                private_supervisor=None,
                private_stream_client=None,
                private_frame_pump=_Resource(),
            )
            reopened_start_sessions.append(reopened)
            reopened.refresh_strategy_readiness = lambda: (
                testnet_application._refresh_testnet_admission_readiness(
                    reopened,
                    clock=session_clock,
                    monotonic=lambda: 0.0,
                    deadline=300.0,
                )
            )
            return reopened
        return replace(
            startup_session,
            market_pump=_Resource(),
            private_client=_Resource(),
            private_connection=SimpleNamespace(subscription_id=17, close=lambda: None),
            private_supervisor=None,
            private_stream_client=None,
            private_frame_pump=_Resource(),
        )

    monkeypatch.setattr(
        testnet_application,
        "_open_existing_testnet_application_session",
        open_existing,
    )

    def session_runner(
        session,
        supplied_adapter,
        *,
        action,
        operator_id,
        clock,
        stop_command_applied,
    ):
        assert supplied_adapter is adapter
        active_sessions.append(session)
        runtime = session.runtime
        api.runtime = runtime
        if action == "restart":
            assert joined_restart_lifecycle
            assert stop_command_applied is False
            before_active, before_intents = strategy_budget_before_restart[-1]
            budget = runtime.testnet_budget_snapshot()
            assert budget.active_since == before_active
            assert budget.placement_intents == before_intents
            assert budget.open_managed_orders == 1
            resumed_sessions.append(session)
            return {"lifecycle_action": "restart", "restart_recovered": True}
        if action == "stop":
            assert joined_restart_lifecycle
            assert stop_command_applied is True
            assert session.market_pump is None
            assert session.current_best_bid_event is None
            from gridlab.runtime.testnet_application import run_testnet_active_session

            report = run_testnet_active_session(
                session,
                supplied_adapter,
                action="stop",
                operator_id=operator_id,
                clock=clock,
                stop_command_applied=True,
            )
            resumed_sessions.append(session)
            return report
        assert action == "start"
        assert stop_command_applied is False
        while runtime.process_next(committed_at=clock()) is not None:
            pass
        budget = runtime.testnet_budget_snapshot()
        if scenario == "bbo_ages_after_start_confirmation":
            assert budget.active_since == DomainTime(clock().value - timedelta(seconds=6))
        else:
            assert budget.active_since == clock()
        assert budget.effective_limits.active_duration_seconds == 300
        assert budget.placement_intents == len(preview.order_intents)
        if scenario == "rest_depth_fallback_m3_lifecycle":
            monitor_time = [0.0]
            monitor_path = tmp_path / "recorded-active-monitor.json"
            session.active_trace = testnet_application.TestnetReadinessTrace(
                monotonic=lambda: monitor_time[0], startup_seconds=300,
            )
            monitor = testnet_application.TestnetActiveRunMonitor(
                monitor_path, 21_600, lambda: monitor_time[0], resource_reader=lambda: {},
            )
            observer = testnet_application._ExtendedTestnetObservation(
                session, monitor, clock=clock,
            )
            observer.capture()
            monitor_time[0] = 300.0
            observer.capture()
            report_path = tmp_path / "recorded-active-monitor.interval-0001.json"
            assert report_path.is_file(), monitor.monitor_error
            snapshot = json.loads(report_path.read_text(encoding="utf-8"))
            assert snapshot["monitor_error"] is None
            facts = snapshot["latest_redacted_details"]
            assert facts["placement_intents"] == len(preview.order_intents)
            assert facts["allocation"]["accounting_invariants_pass"]
            assert facts["latest_closed_kline_age_seconds"] > 0
            assert "continuity_events" in facts["network"]["market"]
            with monkeypatch.context() as unavailable:
                def unavailable_facts():
                    raise ValueError("recorded monitor sample failure")

                unavailable.setattr(observer, "_facts", unavailable_facts)
                monitor_time[0] = 600.0
                observer.capture()
            error_path = tmp_path / "recorded-active-monitor.interval-0002.json"
            error_report = json.loads(error_path.read_text(encoding="utf-8"))
            assert error_report["monitor_error"] == "ValueError"
            assert error_report["readiness"]["current_unknown_reasons"] == ["monitor_sample_failed"]
            with monkeypatch.context() as unavailable:
                def unavailable_snapshot(*_args, **_kwargs):
                    raise IndexError("recorded snapshot assembly failure")

                unavailable.setattr(monitor, "observe", unavailable_snapshot)
                assert observer.capture(final=True)
                assert monitor.monitor_error == "IndexError"
        initial_states = tuple(
            state
            for state in runtime.projection().command_states
            if state.intent.command_kind.value in {"BOOTSTRAP_BUY", "PLACE_RUNG_ORDER"}
        )
        assert len(initial_states) == len(preview.order_intents)
        initial = next(
            state for state in initial_states
        )
        observed_causes.extend(
            state.intent.exact_order_intent.cause_id for state in initial_states
        )
        assert initial.intent.exact_order_intent is not None
        if joined_restart_lifecycle:
            expired_at = DomainTime(clock().value + timedelta(seconds=6))
            capital_before = runtime.allocation_projection()
            assert runtime.dispatch_next(supplied_adapter, dispatched_at=expired_at) is None
            assert runtime.allocation_projection() == capital_before
            assert not recorded_transport.requests
            assert runtime.testnet_budget_snapshot().stop_reason is None
        dispatched_count = testnet_application._dispatch_testnet_outbox_until_idle(
            session,
            supplied_adapter,
            clock=clock,
            max_commands=len(initial_states) + 1,
        )
        assert dispatched_count == len(initial_states), (
            f"stop_reason={runtime.testnet_budget_snapshot().stop_reason!r}; "
            f"placement_intents={runtime.testnet_budget_snapshot().placement_intents}; "
            f"runtime_phase={runtime.projection().runtime_phase!r}; "
            f"commands={tuple(
                (state.intent.command_kind.value, state.lifecycle.value, state.last_reason)
                for state in runtime.projection().command_states
            )!r}"
        )
        assert runtime.testnet_budget_snapshot().placement_intents == dispatched_count
        if joined_restart_lifecycle:
            from gridlab.runtime.testnet_application import _testnet_restart_checkpoint

            checkpoint = _testnet_restart_checkpoint(session, clock=clock)
            assert checkpoint is not None, "reconciled open order should permit restart checkpoint"
            assert checkpoint["lifecycle_action"] == "controlled-restart-checkpoint"
            assert checkpoint["checkpoint"]["venue_order_ids"] == sorted(
                runtime.testnet_bound_venue_order_ids
            )
            # The first order's authenticated NEW report was admitted while its
            # REST request was still in flight; follow-on NEW arrives after ACK.
            assert [item["c"] for item in private_events if item["x"] == "NEW"] == [
                managed_client_order_id(recorded_transport.commands[0]),
            ]
        dispatched = next(
            state
            for state in runtime.projection().command_states
            if state.intent.command_id == initial.intent.command_id
        )
        assert runtime.testnet_order_binding(
            managed_client_order_id(dispatched.intent)
        ).venue_order_id == api.venue_order_ids_by_client_id[
            managed_client_order_id(dispatched.intent)
        ]
        if scenario == "rest_depth_fallback_m3_lifecycle":
            mark = runtime.testnet_safety_accounting_snapshot(at=clock())
            selected = session.current_best_bid_event
            assert selected is not None
            assert selected.stream_name == "depth-rest-bbo"
            assert selected.book_ticker is None
            assert selected.canonical_event is not None
            assert selected.canonical_event.schema == "binance-testnet-rest-depth-bbo/v1"
            assert selected.best_bid_offer is not None
            assert mark.active_bbo_generation_id == selected.generation_identity
            assert mark.active_bbo_bid is not None
            assert mark.active_bbo_bid.decimal == Decimal("100.49")
            assert mark.active_bbo_observed_at == selected.best_bid_offer.event_time
        if active_depth_boundary:
            from gridlab.runtime.binance_public import (
                BinanceDepthSnapshotRecord,
                BinanceHttpResponse,
                DepthDecision,
                parse_binance_depth_snapshot,
            )

            class UnsupportedMarketRecord:
                pass

            client_id = managed_client_order_id(dispatched.intent)
            binding = runtime.testnet_order_binding(client_id)
            assert binding.venue_order_id is not None
            assert any(row["status"] == "NEW" for row in api.open_order_rows)
            budget_before = runtime.testnet_budget_snapshot()
            allocation_before = runtime.allocation_projection()
            old_quote = session.current_best_bid_event
            assert old_quote is not None
            old_mark = runtime.testnet_safety_accounting_snapshot(at=clock())
            source_generation = session.market_ingress.generation.source_identity
            monitor_time = [0.0]
            monitor_path = tmp_path / "active-depth-monitor.json"
            session.active_trace = testnet_application.TestnetReadinessTrace(
                monotonic=lambda: monitor_time[0], startup_seconds=300,
            )
            monitor = testnet_application.TestnetActiveRunMonitor(
                monitor_path, 21_600, lambda: monitor_time[0], resource_reader=lambda: {},
            )
            observer = testnet_application._ExtendedTestnetObservation(
                session, monitor, clock=clock,
            )
            assert observer.capture()
            assert monitor.monitor_error is None
            app_clock[0] += timedelta(milliseconds=10)
            snapshot = parse_binance_depth_snapshot(
                BinanceHttpResponse(
                    status_code=200,
                    body=b'{"lastUpdateId":511,"bids":[["99","1"]],"asks":[["101","1"]]}',
                    headers={},
                ),
                symbol=config.symbol,
                limit=5,
                max_response_bytes=1024,
                received_time=clock(),
            )
            sample = BinanceDepthSnapshotRecord(
                source_generation, snapshot, DepthDecision.ACCEPT
            )
            next_quote = bbo(512, clock(), source_generation)

            def after_snapshot():
                assert session.current_best_bid_event is old_quote
                assert session.active_depth_snapshot_count == 1
                assert session.latest_active_depth_snapshot["source_payload_sha256"] == (
                    snapshot.source_payload_sha256
                )
                mark = runtime.testnet_safety_accounting_snapshot(at=clock())
                assert mark.active_bbo_observed_at == old_mark.active_bbo_observed_at
                assert mark.active_bbo_bid == old_mark.active_bbo_bid
                monitor_time[0] = 300.0
                assert observer.capture()
                assert monitor.monitor_error is None
                return next_quote

            def after_quote():
                assert session.current_best_bid_event is next_quote
                mark = runtime.testnet_safety_accounting_snapshot(at=clock())
                assert mark.active_bbo_observed_at == next_quote.best_bid_offer.event_time
                assert runtime.testnet_order_binding(client_id) == binding
                assert runtime.testnet_budget_snapshot() == budget_before
                assert runtime.allocation_projection() == allocation_before
                assert len(recorded_transport.requests) == dispatched_count
                monitor_time[0] = 600.0
                assert observer.capture()
                assert monitor.monitor_error is None
                return UnsupportedMarketRecord()

            session.market_pump = _Pump([sample, after_snapshot, after_quote])
            session.private_frame_pump = SimpleNamespace(
                poll=lambda **_kwargs: None, close=lambda: None,
            )
            with pytest.raises(RuntimeError, match=r"unrecognized record \(UnsupportedMarketRecord\)"):
                testnet_application.run_testnet_active_session(
                    session, supplied_adapter, action="start", operator_id=operator_id,
                    clock=clock, monotonic=lambda: 0.0, sleep=lambda _delay: None,
                )
            assert session.unsupported_active_market_record["record_type"] == "UnsupportedMarketRecord"
            assert runtime.testnet_budget_snapshot().stop_reason == "operator_stop"
            assert runtime.testnet_order_binding(client_id).venue_order_id == binding.venue_order_id
            return testnet_application.run_testnet_active_session(
                session, supplied_adapter, action="stop", operator_id=operator_id,
                clock=clock, stop_command_applied=True,
            )
        if joined_restart_lifecycle:
            from test_ticket164_testnet_runtime import _new_execution, _new_update

            buy_state = next(
                state
                for state in runtime.command_states()
                if state.intent.command_kind.value in {"BOOTSTRAP_BUY", "PLACE_RUNG_ORDER"}
                and state.intent.side == "BUY"
            )
            buy = buy_state.intent
            client_id = managed_client_order_id(buy)
            binding = runtime.testnet_order_binding(client_id)
            assert binding.venue_order_id is not None
            original = ExactDecimal.parse(
                format(buy.quantity.decimal, "f"), kind="native_asset_quantity"
            )
            venue_order_id = api.venue_order_ids_by_client_id[client_id]
            row = next(item for item in api.open_order_rows if item["clientOrderId"] == client_id)
            first_base = ExactDecimal.parse(
                format(session.venue_rules.step_size.decimal, "f"),
                kind="native_asset_quantity",
            )
            assert first_base.decimal < original.decimal
            first_quote = ExactDecimal.parse(
                format(first_base.decimal * buy.price.decimal, "f"),
                kind="native_asset_quantity",
            )
            total_quote = ExactDecimal.parse(
                format(original.decimal * buy.price.decimal, "f"),
                kind="native_asset_quantity",
            )

            def post_execution(
                *, trade_id: int, quantity: ExactDecimal, cumulative_base: ExactDecimal,
                cumulative_quote: ExactDecimal, status: str, occurred_at: DomainTime,
            ) -> None:
                quote_quantity = ExactDecimal.parse(
                    format(quantity.decimal * buy.price.decimal, "f"),
                    kind="native_asset_quantity",
                )
                update = _new_update(
                    seed=session.seed,
                    generation_id=runtime.testnet_context.generation_id,
                    account_scope_id=runtime.testnet_context.account_scope_id,
                    client_order_id=client_id,
                    venue_order_id=venue_order_id,
                    original=original,
                    status=status,
                    cumulative_base=cumulative_base,
                    cumulative_quote=cumulative_quote,
                    event_time=occurred_at,
                    source_key=f"application-recorded:{trade_id}:status",
                )
                execution = _new_execution(
                    seed=session.seed,
                    generation_id=runtime.testnet_context.generation_id,
                    account_scope_id=runtime.testnet_context.account_scope_id,
                    client_order_id=client_id,
                    venue_order_id=venue_order_id,
                    trade_id=trade_id,
                    side="BUY",
                    base_quantity=quantity,
                    quote_quantity=quote_quantity,
                    price=buy.price,
                    commission_quantity=ExactDecimal.parse("0.005", kind="native_asset_quantity"),
                    commission_asset="USDT",
                    event_time=occurred_at,
                    channel="user-data-stream",
                )
                receipt = runtime.admit_testnet_observation(
                    order_update=update,
                    execution=execution,
                    admitted_at=execution.received_time,
                )
                assert receipt.admitted
                app_clock[0] = execution.received_time.value + timedelta(milliseconds=1)
                while runtime.process_next(committed_at=clock()) is not None:
                    pass
                self_amount = quantity.decimal
                gross_quote = quote_quantity.decimal
                fee_quote = Decimal("0.005")
                api.balances["USDT"]["locked"] -= gross_quote
                api.balances["USDT"]["free"] -= fee_quote
                api.balances["BTC"]["free"] += self_amount
                api.account_update_time_ms = int(occurred_at.value.timestamp() * 1000)
                row["status"] = status
                row["executedQty"] = format(cumulative_base.decimal, "f")
                row["cummulativeQuoteQty"] = format(cumulative_quote.decimal, "f")
                row["updateTime"] = int(occurred_at.value.timestamp() * 1000)
                api.trade_rows.append(
                    {
                        "symbol": "BTCUSDT",
                        "id": trade_id,
                        "orderId": int(venue_order_id),
                        "orderListId": -1,
                        "price": format(buy.price.decimal, "f"),
                        "qty": format(quantity.decimal, "f"),
                        "quoteQty": format(quote_quantity.decimal, "f"),
                        "commission": "0.005",
                        "commissionAsset": "USDT",
                        "time": int(occurred_at.value.timestamp() * 1000),
                        "isBuyer": True,
                        "isMaker": True,
                        "isBestMatch": True,
                    }
                )

            partial_at = clock()
            post_execution(
                trade_id=42,
                quantity=first_base,
                cumulative_base=first_base,
                cumulative_quote=first_quote,
                status="PARTIALLY_FILLED",
                occurred_at=partial_at,
            )
            testnet_application._refresh_testnet_active_account_overlap(session, clock=clock)
            assert len(runtime.allocation_projection().fills) == 1
            assert runtime.allocation_projection().fills[0].base_quantity == first_base.decimal

            remaining = ExactDecimal.parse(
                format(original.decimal - first_base.decimal, "f"),
                kind="native_asset_quantity",
            )
            post_execution(
                trade_id=43,
                quantity=remaining,
                cumulative_base=original,
                cumulative_quote=total_quote,
                status="FILLED",
                occurred_at=clock(),
            )
            testnet_application._refresh_testnet_active_account_overlap(session, clock=clock)
            fills = runtime.allocation_projection().fills
            assert len(fills) == 2  # REST overlap is financially idempotent.
            assert sum((fill.base_quantity for fill in fills), Decimal("0")) == original.decimal
            assert sum((fill.quote_quantity for fill in fills), Decimal("0")) == total_quote.decimal
            assert runtime.allocation_projection().fee_paid("USDT") == Decimal("0.01")

            resolved_fill_consequences = testnet_application._resolve_testnet_session_fill_consequences(
                session, clock=clock
            )
            while runtime.process_next(committed_at=clock()) is not None:
                pass
            # The authenticated REST refresh above resolves the terminal fill
            # before this explicit retry. The saved canonical pair must be
            # dispatched once and must not be re-admitted by a second resolution.
            assert resolved_fill_consequences == 0
            paired_states = tuple(
                state
                for state in runtime.command_states()
                if state.intent.exact_order_intent is not None
                and state.intent.exact_order_intent.role == "paired_sell"
            )
            assert len(paired_states) == 1, paired_states
            paired_state = paired_states[0]
            paired = paired_state.intent
            app_clock[0] += timedelta(milliseconds=10)
            # START persists its confirmed authorization in the runtime. Reuse
            # that exact authorization for the production adapter's follow-on
            # placement after the authenticated fill consequence was admitted.
            supplied_adapter._authorization = runtime.testnet_plan_authorization
            assert testnet_application._dispatch_testnet_outbox_until_idle(
                session,
                supplied_adapter,
                clock=clock,
                max_commands=4,
            ) >= 1
            paired_order_id = api.venue_order_ids_by_client_id[managed_client_order_id(paired)]
            admit_recorded_private_event(
                execution_report_for_order(paired, paired_order_id, status="NEW")
            )
            assert private_events[-1]["c"] == managed_client_order_id(paired)
            assert private_events[-1]["x"] == "NEW"
            assert private_event_ack_counts[:2] == [
                0,
                len(preview.order_intents) + 1,
            ]
            assert runtime.testnet_order_binding(
                managed_client_order_id(paired)
            ).venue_order_id == api.venue_order_ids_by_client_id[
                managed_client_order_id(paired)
            ]
            budget = runtime.testnet_budget_snapshot()
            assert budget.open_managed_orders == 1
            assert budget.placement_intents == len(preview.order_intents) + 1
            strategy_budget_before_restart.append((budget.active_since, budget.placement_intents))
        return {"lifecycle_action": "start", "started": True}

    preview_cause = (
        f"binance-spot:{config.symbol}:kline:1m:{first_open_ms + 119 * 60_000}"
    )
    observed_causes: list[str] = []
    rolled_bars: list[int] = []
    reopened_start_sessions: list[TestnetApplicationStartupSession] = []
    inner_runner = session_runner

    def recording_runner(session, supplied_adapter, **kwargs):
        if kwargs["action"] == "start":
            rolled_bars.append(session.latest_closed_klines[-1].closed_kline.open_time_ms)
            if scenario == "bbo_ages_after_start_confirmation":
                assert session.current_best_bid_event.received_time == clock()
                assert session.current_best_bid_event.generation_identity == generation.source_identity
                assert clock().value - session.current_best_bid_event.received_time.value <= timedelta(seconds=5)
        return inner_runner(session, supplied_adapter, **kwargs)

    confirmed_digest = preview.preview_digest
    monkeypatch.setenv("GRIDLAB_TESTNET_API_KEY", "recorded-strategy-key")
    monkeypatch.setenv("GRIDLAB_TESTNET_API_SECRET", "recorded-strategy-secret")
    monkeypatch.setenv("GRIDLAB_TESTNET_CREDENTIAL_VERSION", "recorded-strategy-testnet-v1")
    if scenario in {
        "completed_bar_rollover",
        "venue_rules_changed_after_rollover",
        "strategy_trend_after_rollover",
    }:
        app_clock[0] += timedelta(seconds=45)
        if scenario == "venue_rules_changed_after_rollover":
            api.tick_size = "0.1"
        if scenario == "strategy_trend_after_rollover":
            # Only the newly completed bar may differ; restating overlapping
            # history is refused at reopen. A sharp move in it must not be
            # silently accepted under the flat-regime preview.
            row = list(rows[-1])
            row[1:5] = ["100.00", "104.00", "99.00", "103.00"]
            rows[-1] = row
    elif scenario == "frozen_posture_at_start":
        from dataclasses import replace as _replace
        from gridlab.canonical.safety import SafetyPosture

        real_safety = testnet_application.TestnetApplicationStartupSession.current_safety_evaluation

        def frozen_safety(self, **kwargs):
            return _replace(
                real_safety(self, **kwargs),
                posture=SafetyPosture.FROZEN,
                placement_allowed=False,
            )

        monkeypatch.setattr(
            testnet_application.TestnetApplicationStartupSession,
            "current_safety_evaluation",
            frozen_safety,
        )
    elif scenario == "expired_preview":
        app_clock[0] += timedelta(seconds=121)
    elif scenario == "bbo_aged_past_five_seconds":
        app_clock[0] += timedelta(seconds=6)
    elif scenario == "bbo_ages_after_start_confirmation":
        original_confirm = startup_session.runtime.confirm_operator_command

        def confirm_then_age_bbo(command_id, *, confirmed_at):
            receipt = original_confirm(command_id, confirmed_at=confirmed_at)
            app_clock[0] += timedelta(seconds=6)
            stale_mark = reopened_start_sessions[-1].current_best_bid_event
            assert stale_mark is not None
            assert clock().value - stale_mark.received_time.value > timedelta(seconds=5)
            return receipt

        monkeypatch.setattr(
            startup_session.runtime,
            "confirm_operator_command",
            confirm_then_age_bbo,
        )
    elif scenario == "digest_mismatch":
        confirmed_digest = "sha256:" + "0" * 64
    elif scenario == "operator_stopped_before_start":
        testnet_application.TestnetApplicationControl(
            config=config,
            clock=session_clock,
        ).invoke(
            startup_session.runtime,
            action="stop",
            operator_id="recorded-strategy-operator",
            confirmed=True,
        )

    evidence_file = tmp_path / "start-refusal.json"
    result = application_main(
        [
            "start",
            "--confirm-start",
            "--confirm-plan-digest",
            confirmed_digest,
            "--operator-id",
            "recorded-strategy-operator",
            "--evidence-file",
            str(evidence_file),
        ],
        adapter_factory=lambda *_args, **_kwargs: adapter,
        session_runner=recording_runner,
        clock=session_clock,
        environ=env,
    )
    start_report = json.loads(capsys.readouterr().out)
    if active_depth_boundary:
        assert result == 0
        assert start_report["stop_reconciliation"]["complete"] is True
        assert start_report["stop_reconciliation"]["open_managed_orders"] == 0
        assert [method for method, _path, _params in recorded_transport.requests] == [
            "POST", "DELETE"
        ]
        assert start_report["budget"]["placement_intents"] == len(preview.order_intents)
        return None
    if scenario not in {
        "same_bar", "completed_bar_rollover", "long_startup_same_bar", "fill_restart_stop",
        "bbo_ages_after_start_confirmation",
        "rest_depth_fallback_m3_lifecycle",
    }:
        expected_codes = {
            "venue_rules_changed_after_rollover": {"VENUE_RULES_CHANGED"},
            "digest_mismatch": {"PREVIEW_DIGEST_MISMATCH"},
            "expired_preview": {"PREVIEW_EXPIRED"},
            "bbo_aged_past_five_seconds": {
                "MARKET_EVIDENCE_STALE",
                "SAFETY_POSTURE_REFUSED",
                "ACCOUNT_STATE_CHANGED",
            },
            "operator_stopped_before_start": {"RUNTIME_NOT_STARTABLE"},
            "strategy_trend_after_rollover": {
                "CLASSIFICATION_UNCONFIRMED",
                "STRATEGY_ELIGIBILITY_CHANGED",
            },
            "frozen_posture_at_start": {"SAFETY_POSTURE_REFUSED"},
        }[scenario]
        assert result == 4, start_report
        assert start_report["schema_version"] == "testnet-start-refusal/v1"
        assert start_report["status"] == "REFUSED"
        assert start_report["reason_code"] in expected_codes, start_report
        assert start_report["order_actions"] == "none"
        assert json.loads(evidence_file.read_text(encoding="utf-8")) == start_report
        # No refusal may place, queue, or dispatch an order.
        assert recorded_transport.commands == []
        assert not any(
            state.intent.command_kind.value in {"BOOTSTRAP_BUY", "PLACE_RUNG_ORDER"}
            for state in startup_session.runtime.projection().command_states
        )
        return None
    assert result == 0, start_report
    assert start_report["lifecycle_action"] == "start"
    # START re-derives the reviewed terms from the preview-bound Kline, even when
    # a newer 1m bar completed between preview and START.
    assert set(observed_causes) == {preview_cause}
    expected_bar = first_open_ms + (
        120 if scenario == "completed_bar_rollover" else 119
    ) * 60_000
    assert rolled_bars == [expected_bar]
    if scenario == "completed_bar_rollover":
        assert [item.received_time for item in reopened_pumps[0].consumed[1:]] == [
            DomainTime(app_clock[0] - timedelta(seconds=6)),
            DomainTime(app_clock[0]),
        ]
    if not joined_restart_lifecycle:
        assert len(recorded_transport.commands) == len(preview.order_intents)
        assert [managed_client_order_id(command) for command in recorded_transport.commands] == [
            intent.client_order_id for intent in preview.order_intents
        ]
        assert api.reconciled_order_counts[-len(recorded_transport.commands):] == list(
            range(1, len(recorded_transport.commands) + 1)
        )
        assert all(command.command_kind.value in {
            "BOOTSTRAP_BUY",
            "PLACE_RUNG_ORDER",
        } for command in recorded_transport.commands)
    else:
        assert len(recorded_transport.commands) == len(preview.order_intents) + 1
        assert [managed_client_order_id(command) for command in recorded_transport.commands[:len(preview.order_intents)]] == [
            intent.client_order_id for intent in preview.order_intents
        ]
        assert recorded_transport.commands[-1].exact_order_intent.role == "paired_sell"
    expected_placement_count = len(preview.order_intents) + (
        1 if joined_restart_lifecycle else 0
    )
    assert startup_session.runtime.testnet_budget_snapshot().placement_intents == expected_placement_count
    if not joined_restart_lifecycle:
        # Durable quote reservation covers exactly the placed orders: planned BUY
        # rungs may outnumber placed orders (a BUY rung that is the paired target of
        # an earlier initial BUY is not placed), but never the reverse.
        placed_notional = sum(
            (intent.price.decimal * intent.quantity.decimal for intent in preview.order_intents),
            Decimal("0"),
        )
        reserved = startup_session.runtime.allocation_projection().balance(
            "USDT", Account.RESERVED
        )
        assert reserved == placed_notional, (reserved, placed_notional)

    if joined_restart_lifecycle:
        assert strategy_budget_before_restart
        app_clock[0] += timedelta(seconds=1)
        restart_result = application_main(
            [
                "restart",
                "--confirm-start",
                "--confirm-plan-digest",
                preview.preview_digest,
                "--operator-id",
                "recorded-strategy-restart",
            ],
            adapter_factory=lambda *_args, **_kwargs: adapter,
            session_runner=recording_runner,
            clock=session_clock,
            environ=env,
        )
        restart_report = json.loads(capsys.readouterr().out)
        assert restart_result == 0, restart_report
        assert restart_report["lifecycle_action"] == "restart"
        assert restart_report["restart_recovered"] is True
        resumed = resumed_sessions[-1]
        assert resumed.venue_rules.evidence_id != startup_session.venue_rules.evidence_id
        assert resumed.venue_rules.tick_size == startup_session.venue_rules.tick_size
        assert resumed.venue_rules.step_size == startup_session.venue_rules.step_size
        assert resumed.runtime.testnet_budget_snapshot().active_since == strategy_budget_before_restart[-1][0]
        assert resumed.runtime.testnet_budget_snapshot().placement_intents == strategy_budget_before_restart[-1][1]

        # The STOP request uses a REST-only reopen and succeeds without a usable
        # public market stream. Advance beyond the last mark to cover valuation-free
        # cancellation and terminal reconciliation.
        app_clock[0] += timedelta(seconds=6)
        stop_result = application_main(
            ["stop", "--confirm-stop", "--operator-id", "recorded-strategy-stop"],
            adapter_factory=lambda *_args, **_kwargs: adapter,
            session_runner=recording_runner,
            clock=session_clock,
            environ=env,
        )
        stop_report = json.loads(capsys.readouterr().out)
        assert stop_result == 0, stop_report
        assert stop_report["lifecycle_action"] == "active-session-stopped"
        assert stop_report["stop_reconciliation"]["complete"] is True, stop_report["stop_reconciliation"]
        assert stop_report["stop_reconciliation"]["open_managed_orders"] == 0
        final_session = resumed_sessions[-1]
        final_runtime = final_session.runtime
        final_budget = final_runtime.testnet_stop_budget_snapshot()
        assert final_budget.open_managed_orders == 0
        assert api.open_orders(symbol="BTCUSDT").body == []
        assert duplicate_terminal_frame
        before_duplicate = final_runtime.allocation_projection()
        from gridlab.runtime.testnet_application import _admit_testnet_private_frame

        assert _admit_testnet_private_frame(
            final_session, duplicate_terminal_frame[0], clock=clock
        ) is True
        assert final_runtime.allocation_projection() == before_duplicate
        assert private_events[-1]["x"] == "CANCELED"
        order_requests = [
            params
            for method, path, params in recorded_transport.requests
            if method == "POST" and path == "/api/v3/order"
        ]
        cancel_requests = [
            params
            for method, path, params in recorded_transport.requests
            if method == "DELETE" and path == "/api/v3/order"
        ]
        placement_client_ids = [params["newClientOrderId"][0] for params in order_requests]
        placement_order_ids = [api.venue_order_ids_by_client_id[item] for item in placement_client_ids]
        assert len(placement_client_ids) == len(set(placement_client_ids))
        assert len(placement_order_ids) == len(set(placement_order_ids))
        assert all(order_id.isdecimal() for order_id in placement_order_ids)
        assert len(cancel_requests) == 1
        assert cancel_requests[0]["origClientOrderId"][0] == placement_client_ids[-1]
        assert cancel_requests[0]["origClientOrderId"][0] in placement_client_ids
        cancel_ack = recorded_transport.responses[-1]
        assert cancel_ack["origClientOrderId"] == cancel_requests[0]["origClientOrderId"][0]
        assert cancel_ack["clientOrderId"] == f"cancel-{cancel_ack['orderId']}"
        assert cancel_ack["clientOrderId"] != cancel_ack["origClientOrderId"]
        assert any(order_id is not None for order_id, _client_id in api.query_order_selectors)
        assert private_events[-1]["c"] == cancel_ack["clientOrderId"]
        assert private_events[-1]["C"] == cancel_ack["origClientOrderId"]
        assert private_event_ack_counts[-1] == len(order_requests)
        assert adapter.dispatch_count == len(recorded_transport.requests)
        assert final_runtime.allocation_projection().balance("USDT", Account.RESERVED) == Decimal("0")
        assert final_runtime.allocation_projection().balance("BTC", Account.RESERVED) == Decimal("0")
        assert not any(
            state.lifecycle.value in {"OUTCOME_UNKNOWN", "UNRESOLVED", "CANCELLATION_PENDING"}
            for state in final_runtime.command_states()
        )
        if app_started_at is not None:
            projection = final_runtime.projection()
            allocation = final_runtime.allocation_projection()
            # The legacy account scope includes the DB path and changes the
            # projection's fill-ID order. Compare the multiset of economics
            # and compare order ownership by the recorded venue bindings.
            return {
                "run_id": projection.run_id,
                "symbol": preview.symbol,
                "rung_count": preview.rung_count,
                "preview_terms": tuple(
                    (intent.side, intent.price.decimal, intent.quantity.decimal)
                    for intent in preview.order_intents
                ),
                "order_terms": tuple(
                    (command.command_kind.value, command.side, command.price, command.quantity)
                    for command in recorded_transport.commands
                ),
                "owned_venue_orders": tuple(
                    final_runtime.testnet_order_binding(client_id).venue_order_id
                    for client_id in placement_client_ids
                ),
                "cancelled_venue_order": str(cancel_ack["orderId"]),
                "balances": allocation.balances,
                "fills": sorted(
                    (fill.side, fill.base_quantity, fill.quote_quantity,
                     fill.fee_asset, fill.fee_quantity)
                    for fill in allocation.fills
                ),
                "fees_paid_usdt": allocation.fee_paid("USDT"),
                "interlock": projection.dispatch_interlock_active,
                "runtime_phase": projection.runtime_phase,
                "safety_posture": projection.safety_posture,
                "stop_disposition": projection.operator_stop_disposition,
                "budget": final_budget,
                "stop_complete": stop_report["stop_reconciliation"]["complete"],
            }
    return None


def test_recorded_single_grid_reference_replays_on_two_fresh_stores(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_started_at = datetime.now(timezone.utc).replace(second=20, microsecond=0)
    observed = []
    for directory in ("first", "second"):
        store = tmp_path / directory
        store.mkdir()
        with monkeypatch.context() as replay:
            result = _run_recorded_strategy_application(
                store, capsys, replay, "rest_depth_fallback_m3_lifecycle",
                app_started_at=app_started_at,
            )
        assert result is not None
        assert (store / "recorded-strategy.sqlite3").is_file()
        observed.append(result)

    first, second = observed
    assert first.pop("run_id") != second.pop("run_id")
    assert first == second
    assert len(first["fills"]) == 2  # One partial execution and one completing execution.
    assert first["fees_paid_usdt"] == Decimal("0.010")
    assert first["interlock"] is True
    assert first["stop_complete"] is True


def test_strategy_stop_schedules_only_registry_bound_strategy_order_cancellations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridlab.runtime.contracts import CommandIntentKind, VenueOrderState
    from gridlab.runtime.isolated import OperatorCommandLifecycle

    strategy_bootstrap_id = content_identity("strategy-stop-bootstrap", 1)
    strategy_rung_id = content_identity("strategy-stop-rung", 1)
    strategy_partial_rung_id = content_identity("strategy-stop-partial-rung", 1)
    diagnostic_id = content_identity("strategy-stop-diagnostic", 1)
    unrelated_id = content_identity("strategy-stop-unrelated", 1)

    def command_state(managed_order_id: str, kind: CommandIntentKind):
        return SimpleNamespace(
            intent=SimpleNamespace(
                managed_order_id=managed_order_id,
                command_kind=kind,
            ),
            venue_order_state=VenueOrderState.OPEN,
        )

    states = (
        command_state(strategy_bootstrap_id, CommandIntentKind.BOOTSTRAP_BUY),
        command_state(strategy_rung_id, CommandIntentKind.PLACE_RUNG_ORDER),
        # A partially-filled venue order remains OPEN in the durable command
        # projection until its remainder is terminal.
        command_state(strategy_partial_rung_id, CommandIntentKind.PLACE_RUNG_ORDER),
        command_state(diagnostic_id, CommandIntentKind.DIAGNOSTIC_LIMIT_ORDER),
        command_state(unrelated_id, CommandIntentKind.CANCEL_MANAGED_ORDER),
    )

    class _Runtime:
        is_testnet_diagnostic_order = False

        def __init__(self) -> None:
            self.stop_latched = False
            self.queued: list[tuple[str, DomainTime]] = []

        def projection(self):
            return SimpleNamespace(
                run_id=content_identity("strategy-stop-run", 1),
                dispatch_interlock_active=self.stop_latched,
                command_states=states,
            )

        def admit_operator_command(self, request, *, admitted_at):
            return SimpleNamespace(
                admitted=True,
                command_id=request.command_id,
                lifecycle=OperatorCommandLifecycle.PREVIEW_ISSUED,
                refusal_reason=None,
            )

        def confirm_operator_command(self, command_id, *, confirmed_at):
            self.stop_latched = True
            return SimpleNamespace(
                admitted=True,
                command_id=command_id,
                lifecycle=OperatorCommandLifecycle.APPLIED,
                refusal_reason=None,
            )

        def testnet_order_binding(self, client_order_id):
            digest = client_order_id.removeprefix("gl")
            managed_order_id = next(
                identity
                for identity in (
                    strategy_bootstrap_id,
                    strategy_rung_id,
                    strategy_partial_rung_id,
                    diagnostic_id,
                    unrelated_id,
                )
                if identity.split(":", 1)[1].startswith(digest)
            )
            return SimpleNamespace(
                venue_order_id=(
                    "701" if managed_order_id in {
                        strategy_bootstrap_id,
                        strategy_rung_id,
                        strategy_partial_rung_id,
                    }
                    else "702"
                )
            )

        def queue_testnet_cancel_for_managed_order(self, *, managed_order_id, requested_at):
            assert self.stop_latched is True
            self.queued.append((managed_order_id, requested_at))

        def process_next(self, *, committed_at):
            return None

    runtime = _Runtime()
    monkeypatch.setattr(
        testnet_application,
        "testnet_application_evidence_report",
        lambda _config, _runtime, *, lifecycle_action, **_kwargs: {
            "lifecycle_action": lifecycle_action
        },
    )

    result = TestnetApplicationControl(
        config=TestnetApplicationConfig(database_path=tmp_path / "strategy-stop.sqlite3"),
        clock=lambda: _NOW,
    ).invoke(
        runtime,
        action="stop",
        operator_id="strategy-stop-operator",
        confirmed=True,
    )

    assert runtime.stop_latched is True
    assert result["lifecycle_action"] == "stop"
    assert {managed_order_id for managed_order_id, _at in runtime.queued} == {
        strategy_bootstrap_id,
        strategy_rung_id,
        strategy_partial_rung_id,
    }
    assert all(queued_at == _NOW for _managed_order_id, queued_at in runtime.queued)


def test_stop_during_placement_dispatch_cancels_the_late_acknowledgement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridlab.runtime.contracts import CommandIntentKind, VenueOrderState

    managed_order_id = content_identity("stop-during-dispatch-order", 1)
    placement_command_id = content_identity("stop-during-dispatch-command", 1)
    cancel_command_id = content_identity("stop-during-dispatch-cancel", 1)
    placement_state = SimpleNamespace(
        intent=SimpleNamespace(
            managed_order_id=managed_order_id,
            command_kind=CommandIntentKind.BOOTSTRAP_BUY,
        ),
        venue_order_state=None,
    )

    class _Runtime:
        def __init__(self) -> None:
            self.stop_latched = False
            self.expected_managed_order_id = managed_order_id
            self.stop_scan_queued = 0
            self.cancel_pending = False
            self.cancel_dispatched = False
            self.dispatched_command_ids: list[str] = []

        def projection(self):
            return SimpleNamespace(
                dispatch_interlock_active=self.stop_latched,
                command_states=(placement_state,),
            )

        def testnet_order_binding(self, _client_order_id):
            return SimpleNamespace(venue_order_id="venue-order-1")

        def queue_testnet_cancel_for_managed_order(self, *, managed_order_id, requested_at):
            assert managed_order_id == self.expected_managed_order_id
            assert requested_at == _NOW
            self.cancel_pending = True

        def process_next(self, *, committed_at):
            return None

        def admit_transport_observation(self, _result, *, committed_at):
            return SimpleNamespace(admitted=True, duplicate=False)

        def dispatch_next(self, _adapter, *, dispatched_at):
            if not self.dispatched_command_ids:
                self.dispatched_command_ids.append(placement_command_id)
                # The durable STOP path runs while dispatch_next is still in
                # its adapter call and therefore sees no open venue binding.
                self.stop_latched = True
                self.stop_scan_queued = testnet_application._queue_testnet_strategy_stop_cancellations(
                    self,
                    requested_at=_NOW,
                )
                assert self.stop_scan_queued == 0
                placement_state.venue_order_state = VenueOrderState.OPEN
                return SimpleNamespace(command_id=placement_command_id)
            if self.cancel_pending and not self.cancel_dispatched:
                self.cancel_dispatched = True
                self.dispatched_command_ids.append(cancel_command_id)
                return SimpleNamespace(command_id=cancel_command_id)
            return None

    runtime = _Runtime()
    config = TestnetApplicationConfig(database_path=tmp_path / "stop-dispatch-race.sqlite3")
    market_generation = SimpleNamespace(source_identity=content_identity("stop-dispatch-generation", 1))
    session = testnet_application.TestnetApplicationStartupSession(
        runtime=runtime,
        config=config,
        credential=object(),
        rest_api=object(),
        market_pump=object(),
        private_client=object(),
        private_connection=object(),
        market_ingress=SimpleNamespace(generation=market_generation),
        active_market_generation=market_generation,
        latest_closed_klines=(),
        venue_rules=object(),
    )
    monkeypatch.setattr(
        testnet_application,
        "_refresh_testnet_active_account_overlap",
        lambda *_args, **_kwargs: SimpleNamespace(),
    )

    dispatched = testnet_application._dispatch_testnet_outbox_until_idle(
        session,
        object(),
        clock=lambda: _NOW,
        max_commands=3,
    )

    assert dispatched == 2
    assert runtime.dispatched_command_ids == [placement_command_id, cancel_command_id]
    assert runtime.cancel_pending is True
    assert runtime.cancel_dispatched is True


def test_recorded_strategy_fill_follow_on_dispatch_and_application_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Join authenticated fill accounting, paired dispatch, and operator STOP."""
    from gridlab.accounting.allocation import Account
    from gridlab.runtime.contracts import CommandIntentKind
    from gridlab.runtime.testnet import managed_client_order_id
    from gridlab.runtime.testnet_application import (
        TestnetApplicationConfig,
        TestnetApplicationControl,
        TestnetApplicationStartupSession,
        TestnetMode,
    )
    from test_ticket164_testnet_runtime import (
        _fresh_safety,
        _new_execution,
        _new_update,
        _started_testnet_strategy_runtime,
    )

    runtime, seed, context, _generation, seed_safety, buy, adapter, started_at = (
        _started_testnet_strategy_runtime(
            tmp_path,
            case="application-fill-follow-on-stop",
            max_new_placement_intents=2,
        )
    )
    import gridlab.runtime.isolated as isolated_runtime

    runtime_wall_clock = [started_at.value + timedelta(milliseconds=100)]

    class _ControlledRuntimeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = runtime_wall_clock[0]
            return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)

    monkeypatch.setattr(isolated_runtime, "datetime", _ControlledRuntimeDateTime)
    assert buy.side == "BUY"
    assert buy.quantity is not None and buy.price is not None
    binding = runtime.testnet_order_binding(managed_client_order_id(buy))
    assert binding.venue_order_id is not None

    step = seed.venue_rules.step_size
    assert step.decimal < buy.quantity.decimal
    first_base = ExactDecimal.parse(
        format(step.decimal, "f"), kind="native_asset_quantity"
    )
    first_quote = ExactDecimal.parse(
        format(first_base.decimal * buy.price.decimal, "f"),
        kind="native_asset_quantity",
    )
    total_base = ExactDecimal.parse(
        format(buy.quantity.decimal, "f"), kind="native_asset_quantity"
    )
    total_quote = ExactDecimal.parse(
        format(buy.quantity.decimal * buy.price.decimal, "f"),
        kind="native_asset_quantity",
    )

    def admit_fill(
        *, trade_id: int, base: ExactDecimal, quote: ExactDecimal, status: str,
        cumulative_base: ExactDecimal, cumulative_quote: ExactDecimal,
        event_at: DomainTime,
    ) -> None:
        update = _new_update(
            seed=seed,
            generation_id=context.generation_id,
            account_scope_id=context.account_scope_id,
            client_order_id=managed_client_order_id(buy),
            venue_order_id=binding.venue_order_id,
            original=total_base,
            status=status,
            cumulative_base=cumulative_base,
            cumulative_quote=cumulative_quote,
            event_time=event_at,
            source_key=f"application-fill:{trade_id}:status",
        )
        execution = _new_execution(
            seed=seed,
            generation_id=context.generation_id,
            account_scope_id=context.account_scope_id,
            client_order_id=managed_client_order_id(buy),
            venue_order_id=binding.venue_order_id,
            trade_id=trade_id,
            side="BUY",
            base_quantity=base,
            quote_quantity=quote,
            price=buy.price,
            commission_quantity=ExactDecimal.parse("0", kind="native_asset_quantity"),
            commission_asset=None,
            event_time=event_at,
            channel="user-data-stream",
        )
        receipt = runtime.admit_testnet_observation(
            order_update=update,
            execution=execution,
            admitted_at=execution.received_time,
        )
        assert receipt.admitted
        while runtime.process_next(
            committed_at=DomainTime(execution.received_time.value + timedelta(milliseconds=1))
        ) is not None:
            pass

    first_at = DomainTime(started_at.value + timedelta(milliseconds=20))
    admit_fill(
        trade_id=16401,
        base=first_base,
        quote=first_quote,
        status="PARTIALLY_FILLED",
        cumulative_base=first_base,
        cumulative_quote=first_quote,
        event_at=first_at,
    )
    assert len(runtime.allocation_projection().fills) == 1
    assert runtime.allocation_projection().fills[0].base_quantity == first_base.decimal

    remainder_base = ExactDecimal.parse(
        format(total_base.decimal - first_base.decimal, "f"),
        kind="native_asset_quantity",
    )
    remainder_quote = ExactDecimal.parse(
        format(total_quote.decimal - first_quote.decimal, "f"),
        kind="native_asset_quantity",
    )
    final_at = DomainTime(first_at.value + timedelta(milliseconds=20))
    admit_fill(
        trade_id=16402,
        base=remainder_base,
        quote=remainder_quote,
        status="FILLED",
        cumulative_base=total_base,
        cumulative_quote=total_quote,
        event_at=final_at,
    )
    projection = runtime.allocation_projection()
    assert len(projection.fills) == 2
    assert sum((fill.base_quantity for fill in projection.fills), Decimal("0")) == total_base.decimal
    assert sum((fill.quote_quantity for fill in projection.fills), Decimal("0")) == total_quote.decimal

    # Reconcile the current account projection before resolving the durable fill
    # consequence; this is the same evidence boundary used by the app workflow.
    balances = {}
    for asset in (context.base_asset, context.quote_asset):
        free = sum(
            item.quantity for item in projection.balances
            if item.native_asset == asset
            and item.account in {Account.AVAILABLE, Account.INVENTORY, Account.RETAINED}
        )
        locked = sum(
            item.quantity for item in projection.balances
            if item.native_asset == asset and item.account is Account.RESERVED
        )
        balances[asset] = (free, locked)
    from gridlab.runtime.contracts import TestnetAccountState, TestnetAssetBalance

    account_at = DomainTime(final_at.value + timedelta(milliseconds=50))
    account = TestnetAccountState(
        schema_version="testnet-account-state/v1",
        environment="testnet",
        account_scope_id=context.account_scope_id,
        generation_id=context.generation_id,
        observation_kind="account_snapshot",
        balances=tuple(
            TestnetAssetBalance(
                asset,
                ExactDecimal.parse(format(free, "f"), kind="native_asset_quantity"),
                ExactDecimal.parse(format(locked, "f"), kind="native_asset_quantity"),
            )
            for asset, (free, locked) in balances.items()
        ) + (TestnetAssetBalance("BNB", ExactDecimal.parse("10", kind="native_asset_quantity"), ExactDecimal.parse("0", kind="native_asset_quantity")),),
        exchange_update_time=DomainTime(account_at.value - timedelta(milliseconds=1)),
        received_time=account_at,
        source_channel="account-rest",
        source_event_identity="application-fill:account-reconciled",
        source_payload_sha256=content_identity("application-fill-account", 1),
    )
    runtime.admit_testnet_observation(account_state=account, admitted_at=account_at)
    while runtime.process_next(committed_at=DomainTime(account_at.value + timedelta(milliseconds=1))) is not None:
        pass
    safety = _fresh_safety(
        seed_safety,
        DomainTime(account_at.value + timedelta(milliseconds=2)),
        venue_evidence_id=seed.venue_rules.evidence_id,
    )
    consequence = runtime.resolve_testnet_fill_consequence(
        managed_order_id=buy.managed_order_id,
        safety_evaluation=safety,
        committed_at=safety.decision_time,
    )
    assert consequence.disposition.value == "ADMITTED"
    paired = consequence.intent
    assert paired is not None and paired.exact_order_intent is not None
    assert paired.exact_order_intent.role == "paired_sell"
    runtime.process_next(committed_at=DomainTime(safety.decision_time.value + timedelta(milliseconds=1)))

    # Use the application outbox dispatcher for the follow-on placement. REST
    # reads are stubbed at this seam; runtime intent, ack, and binding remain real.
    config = TestnetApplicationConfig(
        mode=TestnetMode.STRATEGY,
        database_path=tmp_path / "application-fill-follow-on-stop.db",
    )
    session = TestnetApplicationStartupSession(
        runtime=runtime,
        config=config,
        credential=object(),
        rest_api=object(),
        market_pump=object(),
        private_client=object(),
        private_connection=object(),
        market_ingress=SimpleNamespace(generation=None),
        active_market_generation=None,
        latest_closed_klines=(),
        venue_rules=seed.venue_rules,
    )
    monkeypatch.setattr(
        testnet_application,
        "_refresh_testnet_active_account_overlap",
        lambda *_args, **_kwargs: None,
    )
    dispatch_at = DomainTime(safety.decision_time.value + timedelta(milliseconds=5))
    runtime_wall_clock[0] = dispatch_at.value
    dispatched = testnet_application._dispatch_testnet_outbox_until_idle(
        session,
        adapter,
        clock=lambda: dispatch_at,
        max_commands=8,
    )
    assert dispatched >= 1
    paired_binding = runtime.testnet_order_binding(managed_client_order_id(paired))
    assert paired_binding.venue_order_id is not None
    assert runtime.testnet_budget_snapshot().placement_intents == 2

    monkeypatch.setattr(
        testnet_application,
        "testnet_application_evidence_report",
        lambda _config, _runtime, *, lifecycle_action, **_kwargs: {
            "lifecycle_action": lifecycle_action
        },
    )
    stop_report = TestnetApplicationControl(config=config, clock=lambda: dispatch_at).invoke(
        runtime,
        action="stop",
        operator_id="recorded-application-lifecycle",
        confirmed=True,
    )
    assert stop_report["lifecycle_action"] == "stop"
    assert runtime.projection().dispatch_interlock_active is True
    assert runtime.testnet_budget_snapshot().stop_reason is not None
    assert any(
        state.intent.command_kind is CommandIntentKind.CANCEL_MANAGED_ORDER
        and state.intent.managed_order_id == paired.managed_order_id
        for state in runtime.command_states()
    )


def test_testnet_active_session_refuses_old_generation_bbo_after_close(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from gridlab.runtime.binance_public import (
        BinanceCaptureMetrics,
        BinanceGenerationClosed,
    )
    from gridlab.runtime.market_data import CaptureQuality, DepthDecision
    from gridlab.runtime.testnet_application import (
        TestnetApplicationStartupSession,
        run_testnet_active_session,
    )

    config = TestnetApplicationConfig(database_path=tmp_path / "closed-market.sqlite3")
    market_config = config.market_data_config()
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint=market_config.websocket_endpoint,
        subscriptions=market_config.stream_names,
        source_identity=content_identity("closed-market-generation", 1),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(_NOW.value - timedelta(minutes=1)),
        ended_at=None,
    )
    closed_generation = replace(
        generation,
        ended_at=_NOW,
        closure_reason="recorded_stream_closed",
    )
    bbo = normalize_binance_public_message(
        json.dumps(
            {
                "stream": "btcusdt@bookTicker",
                "data": {
                    "u": 1,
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

    class _Runtime:
        def __init__(self) -> None:
            self.generation_active = True
            self.stop_latched = False

        def testnet_budget_snapshot(self):
            return SimpleNamespace(
                active_since=_NOW,
                effective_limits=SimpleNamespace(active_duration_seconds=300),
            )

        def close_testnet_market_generation(self, *_args, **_kwargs):
            self.generation_active = False

        def admit_testnet_market_observation(self, **_kwargs):
            if not self.generation_active:
                raise ValueError("Testnet market observation requires its active registered generation")
            return SimpleNamespace(admitted=True, duplicate=False)

        def process_next(self, *, committed_at):
            return None

    class _Pump:
        def __init__(self) -> None:
            self.records = [
                BinanceGenerationClosed(
                    generation=closed_generation,
                    depth_decision=DepthDecision.ACCEPT,
                    quality=CaptureQuality.HEALTHY,
                    metrics=BinanceCaptureMetrics(0, 0, 0, 0, 0, 1, 1, 0),
                ),
                bbo,
            ]

        def poll(self, *, timeout_seconds):
            return self.records.pop(0) if self.records else None

    runtime = _Runtime()
    ingress = TestnetMarketDataRuntimeIngress(runtime=runtime, config=config)
    ingress.adopt_initial_generation(generation)
    session = TestnetApplicationStartupSession(
        runtime=runtime,
        config=config,
        credential=object(),
        rest_api=object(),
        market_pump=_Pump(),
        private_client=object(),
        private_connection=object(),
        market_ingress=ingress,
        active_market_generation=generation,
        latest_closed_klines=(),
        venue_rules=object(),
        private_frame_pump=SimpleNamespace(poll=lambda **_kwargs: None),
    )

    actions = []

    def latch_stop(_control, runtime_arg, *, action, **_kwargs):
        actions.append(action)
        runtime_arg.stop_latched = True

    monkeypatch.setattr(TestnetApplicationControl, "invoke", latch_stop)
    monkeypatch.setattr(
        testnet_application,
        "_dispatch_testnet_outbox_until_idle",
        lambda *_args, **_kwargs: 0,
    )

    with pytest.raises(ValueError, match="active registered generation"):
        run_testnet_active_session(
            session,
            adapter=object(),
            action="start",
            operator_id="closed-market-operator",
            clock=lambda: _NOW,
            sleep=lambda _seconds: None,
        )

    assert runtime.generation_active is False
    assert runtime.stop_latched is True
    assert actions == ["stop"]


@pytest.mark.parametrize("has_rest_kline_overlap", [True, False])
def test_testnet_application_reconnect_requires_recorded_rest_kline_bridge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    has_rest_kline_overlap: bool,
) -> None:
    from gridlab.runtime.binance_public import BinanceGenerationStarted
    from gridlab.runtime.testnet_private_api import TestnetRestEvidence
    from gridlab.runtime.testnet_application import (
        TestnetApplicationStartupSession,
        _rebind_testnet_market_generation,
    )

    config = TestnetApplicationConfig(database_path=tmp_path / "reconnect.sqlite3")
    market_config = config.market_data_config()
    previous_generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint=market_config.websocket_endpoint,
        subscriptions=market_config.stream_names,
        source_identity=content_identity("reconnect-prior-generation", 1),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_NOW,
        ended_at=None,
    )
    replacement_generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint=market_config.websocket_endpoint,
        subscriptions=market_config.stream_names,
        source_identity=content_identity("reconnect-next-generation", 1),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_NOW,
        ended_at=None,
    )
    prior_rows = [
        _kline(_FIRST_OPEN_MS + index * 60_000)
        for index in range(config.initial_kline_bars)
    ]
    if has_rest_kline_overlap:
        replacement_rows = prior_rows
    else:
        replacement_rows = [
            _kline(
                _FIRST_OPEN_MS
                + (config.initial_kline_bars + index) * 60_000
            )
            for index in range(config.initial_kline_bars)
        ]
    prior_events = TestnetKlineBootstrap(
        config=config,
        transport=_RecordedKlineTransport(prior_rows),
    ).fetch_closed_klines(
        config.initial_kline_bars,
        generation_identity=previous_generation.source_identity,
        received_at=_NOW,
        venue_server_time_ms=_FIRST_OPEN_MS + config.initial_kline_bars * 60_000 + 30_000,
    )
    latest_close = int(replacement_rows[-1][6])
    reconnect_at = DomainTime(
        datetime.fromtimestamp((latest_close + 5_000) / 1000, tz=timezone.utc)
    )
    recorded_rest = _RecordedKlineTransport(replacement_rows)
    bootstrap_init = TestnetKlineBootstrap.__init__

    def reconnect_bootstrap_init(self, *, config, transport=None):
        bootstrap_init(self, config=config, transport=recorded_rest)

    monkeypatch.setattr(TestnetKlineBootstrap, "__init__", reconnect_bootstrap_init)

    class _RestApi:
        def server_time(self):
            body = {"serverTime": latest_close + 30_000}
            return TestnetRestEvidence(
                method="GET",
                path="/api/v3/time",
                body=body,
                raw_payload=json.dumps(body, separators=(",", ":")),
                received_at=reconnect_at,
                status_code=200,
            )

    class _Runtime:
        def __init__(self) -> None:
            self.active_generation = previous_generation.source_identity
            self.generation_events = []
            self.admitted_events = []

        def close_testnet_market_generation(self, identity, *, closed_at, reason):
            self.generation_events.append(("closed", identity, closed_at, reason))
            self.active_generation = None

        def admit_testnet_market_generation(
            self, generation, *, committed_at, gap_reconciliation_identity
        ):
            self.generation_events.append(
                ("reconciled", generation, committed_at, gap_reconciliation_identity)
            )
            self.active_generation = generation.source_identity

        def testnet_latest_closed_klines(self, *, limit, interval):
            assert limit == config.initial_kline_bars
            assert interval == "1m"
            return (prior_events[-1].closed_kline,)

        def admit_testnet_market_observation(self, **kwargs):
            assert self.active_generation == kwargs["generation"].source_identity
            self.admitted_events.append(kwargs)
            return SimpleNamespace(admitted=True, duplicate=False)

        def process_next(self, *, committed_at):
            return None

    runtime = _Runtime()
    ingress = TestnetMarketDataRuntimeIngress(runtime=runtime, config=config)
    ingress.adopt_initial_generation(previous_generation)
    adaptation_policy = SimpleNamespace(observation_window=timedelta(minutes=5))
    session = TestnetApplicationStartupSession(
        runtime=runtime,
        config=config,
        credential=object(),
        rest_api=_RestApi(),
        market_pump=object(),
        private_client=object(),
        private_connection=object(),
        market_ingress=ingress,
        active_market_generation=previous_generation,
        latest_closed_klines=prior_events,
        venue_rules=object(),
        seed=SimpleNamespace(
            active_epoch=SimpleNamespace(
                configuration=SimpleNamespace(adaptation_policy=adaptation_policy)
            )
        ),
        market_gap_open=True,
    )

    if not has_rest_kline_overlap:
        with pytest.raises(ValueError, match="do not overlap"):
            _rebind_testnet_market_generation(
                session,
                BinanceGenerationStarted(replacement_generation),
                clock=lambda: reconnect_at,
            )
        assert runtime.generation_events == []
        assert session.market_ingress.generation == previous_generation
        return

    _rebind_testnet_market_generation(
        session,
        BinanceGenerationStarted(replacement_generation),
        clock=lambda: reconnect_at,
    )

    assert session.market_ingress.generation.predecessor_identity == previous_generation.source_identity
    assert session.market_ingress.generation.continuity == "reconciled"
    assert runtime.generation_events[0][0] == "closed"
    assert runtime.generation_events[1][0] == "reconciled"
    assert runtime.generation_events[1][3].startswith("sha256:")
    assert len(runtime.admitted_events) == 5
    assert tuple(item["market_event"].open_time_ms for item in runtime.admitted_events) == tuple(
        int(row[0]) for row in prior_rows[-5:]
    )
    assert all(
        item["generation"].source_identity == session.market_ingress.generation.source_identity
        for item in runtime.admitted_events
    )
    assert session.market_gap_open is True


def test_testnet_private_interruption_recovery_requires_explicit_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gridlab.runtime.testnet_user_stream as testnet_user_stream
    from gridlab.runtime.testnet_application import (
        TestnetApplicationStartupSession,
        _ExtendedTestnetObservation,
        _attach_testnet_private_supervisor,
    )
    from gridlab.runtime.testnet_active_monitor import TestnetActiveRunMonitor

    config = TestnetApplicationConfig(database_path=tmp_path / "private-recovery.sqlite3")
    market_config = config.market_data_config()
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-testnet-public",
        endpoint=market_config.websocket_endpoint,
        subscriptions=market_config.stream_names,
        source_identity=content_identity("private-recovery-generation", 1),
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_NOW,
        ended_at=None,
    )

    class _Runtime:
        def __init__(self) -> None:
            self.closed = []
            self.gaps = []

        def close_testnet_market_generation(self, identity, *, closed_at, reason):
            self.closed.append((identity, closed_at, reason))

        def mark_testnet_private_stream_gap(self, *, reason, observed_at):
            self.gaps.append((reason, observed_at))

    class _Supervisor:
        def __init__(self, _client, **kwargs):
            self.callbacks = kwargs

    runtime = _Runtime()
    ingress = TestnetMarketDataRuntimeIngress(runtime=runtime, config=config)
    ingress.adopt_initial_generation(generation)
    session = TestnetApplicationStartupSession(
        runtime=runtime,
        config=config,
        credential=object(),
        rest_api=object(),
        market_pump=object(),
        private_client=object(),
        private_connection=object(),
        market_ingress=ingress,
        active_market_generation=generation,
        latest_closed_klines=(),
        venue_rules=object(),
    )
    reopened = SimpleNamespace(continuation_calls=[])
    monkeypatch.setattr(testnet_user_stream, "TestnetUserDataStreamSupervisor", _Supervisor)
    monkeypatch.setattr(
        testnet_application,
        "reopen_testnet_application",
        lambda *_args, **_kwargs: reopened,
    )

    _attach_testnet_private_supervisor(session)
    elapsed = [1811.313]
    monitor_path = tmp_path / "standby-rehearsal.json"
    monitor = TestnetActiveRunMonitor(
        monitor_path, 21600, lambda: elapsed[0],
        elapsed_before_monitor=elapsed[0], resource_reader=lambda: {},
    )
    observer = _ExtendedTestnetObservation(session, monitor, clock=lambda: _NOW)

    def recorded_facts():
        reasons = ("private_stream_gap", "public_market_gap") if session.private_gap_open.is_set() else ()
        return reasons, {"unknown_gates": [], "evidence_hold_seconds": 1.25}

    monkeypatch.setattr(observer, "_facts", recorded_facts)
    observer.capture()
    elapsed[0] = 2079.125
    on_gap = session.private_supervisor.callbacks["on_gap"]
    reconcile = session.private_supervisor.callbacks["reconcile_overlap"]
    on_gap(_NOW)
    completed = reconcile(_NOW)
    observer.capture(final=True)
    report = json.loads(monitor_path.read_text(encoding="utf-8"))
    assert report["readiness"]["current_reasons"] == ["private_stream_gap", "public_market_gap"]
    assert report["readiness"]["intervals"][-1] == {
        "start_seconds": 1812.563, "end_seconds": 2079.125,
        "failed": [], "unknown": ["monitor_coverage_expired"],
    }

    assert session.private_gap_open.is_set()
    assert session.market_gap_open is True
    assert runtime.closed == [
        (generation.source_identity, _NOW, "testnet_private_stream_gap")
    ]
    assert runtime.gaps == [("testnet_private_stream_interrupted", _NOW)]
    assert completed is False
    assert session.runtime is reopened
    assert reopened.continuation_calls == []
    session.order_disabled = True
    session.private_stream_client._active_connection = SimpleNamespace(close=lambda: None)
    session.private_stream_client.close()
    on_gap(_NOW)
    assert runtime.gaps == [("testnet_private_stream_interrupted", _NOW)]


def _final_readiness_session(monkeypatch, *, strategy_age, account_age, clock_age, bbo_age):
    now = _NOW
    ago = lambda seconds: DomainTime(now.value - timedelta(seconds=seconds))
    bbo = SimpleNamespace(
        symbol="ETHUSDT",
        best_bid_offer=SimpleNamespace(event_time=ago(bbo_age)),
        source_payload_sha256="bbo-id",
        rest_depth_quote=None,
    )
    session = SimpleNamespace(
        seed=SimpleNamespace(active_epoch=object()),
        latest_closed_klines=(
            SimpleNamespace(received_time=ago(strategy_age), source_payload_sha256="kline-id"),
        ),
        rest_overlap_evidence=SimpleNamespace(
            account_state=SimpleNamespace(received_time=ago(account_age), state_identity="acct-id")
        ),
        clock_evidence=SimpleNamespace(response_received_at=ago(clock_age), evidence_id="clock-id"),
        current_best_bid_event=bbo,
        fee_reserve_best_bid_events=(),
        config=SimpleNamespace(readiness_deadline_seconds=300),
        eligibility_calls=[],
    )
    session.require_strategy_still_eligible = lambda *, at: session.eligibility_calls.append(at)
    for name in (
        "_refresh_testnet_strategy_input",
        "_refresh_testnet_active_account_overlap",
        "_refresh_testnet_startup_market_marks",
    ):
        monkeypatch.setattr(testnet_application, name, lambda *_a, **_k: None)
    return session


@pytest.mark.parametrize(
    ("kwargs", "evidence"),
    [
        ({"strategy_age": 16}, "STRATEGY_INPUT"),
        ({"account_age": 6}, "ACCOUNT_SNAPSHOT"),
        ({"bbo_age": 6}, "BBO:ETHUSDT"),
        ({"clock_age": 301}, "CLOCK"),
    ],
)
def test_final_readiness_refuses_each_genuinely_stale_input(monkeypatch, kwargs, evidence):
    ages = {"strategy_age": 1, "account_age": 1, "clock_age": 1, "bbo_age": 1} | kwargs
    session = _final_readiness_session(monkeypatch, **ages)

    with pytest.raises(TestnetStartRefusal) as refusal:
        testnet_application._establish_testnet_final_readiness(
            session, clock=lambda: _NOW, monotonic=lambda: 0.0, deadline=10.0
        )

    assert refusal.value.reason_code == "STARTUP_EVIDENCE_STALE"
    assert refusal.value.details["required_evidence"] == evidence
    assert refusal.value.details["order_binding_persisted"] is False
    assert session.eligibility_calls == []


def test_final_readiness_accepts_mutually_current_evidence(monkeypatch):
    session = _final_readiness_session(
        monkeypatch, strategy_age=14, account_age=4, clock_age=4, bbo_age=4
    )

    testnet_application._establish_testnet_final_readiness(
        session, clock=lambda: _NOW, monotonic=lambda: 0.0, deadline=10.0
    )

    assert session.eligibility_calls == [_NOW]
