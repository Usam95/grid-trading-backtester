from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import BinanceGenerationStarted, BinanceHttpResponse
from gridlab.runtime.binance_runner import BinancePublicRuntimeRunner
from gridlab.runtime.binance_safety_source import (
    BinanceSafetySourceCollector,
    BinanceSafetySourcePolicyV1,
)
from gridlab.runtime.isolated import RuntimePhase
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.paper import PaperModeAdapter
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_launch import _market_policy
from test_ticket21_online_runtime import engineering_profile


NOW = DomainTime(datetime(2026, 12, 6, tzinfo=timezone.utc))


class FakeTransport:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get(self, *, path: str, timeout_seconds: float, max_response_bytes: int):
        self.calls.append(path)
        body = (
            b'{"serverTime":1796515200000}'
            if path.endswith("/time")
            else b'{"symbols":[{"symbol":"BTCEUR","status":"TRADING",'
            b'"baseAsset":"BTC","quoteAsset":"EUR","filters":[{"filterType":"PRICE_FILTER"}]}]}'
        )
        return BinanceHttpResponse(200, {}, body)


class FakeClock:
    def __init__(self, value: DomainTime) -> None:
        self.value = value

    def __call__(self) -> DomainTime:
        return self.value


class Connector:
    def __init__(self, records: list[object]):
        self.records_to_yield = records

    def records(self, *, stop_event: threading.Event, max_reconnects: int):
        yield from self.records_to_yield


class Ingress:
    def bind_generation(self, record):
        self.generation = record.generation


class Runtime:
    def __init__(self):
        self.evidence = []
        self.process_count = 0

    def projection(self):
        return SimpleNamespace(runtime_phase=RuntimePhase.OPERATING)

    def admit_binance_safety_source_evidence(self, evidence, *, generation, committed_at):
        self.evidence.append((evidence, generation, committed_at))
        self.process_count += 1

    def process_next(self, *, committed_at):
        if self.process_count:
            self.process_count -= 1
            return object()
        return None

    def recover(self, *, recovered_at):
        self.recovered_at = recovered_at


def generation():
    return MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://stream.binance.com:9443/ws",
        subscriptions=("btceur@aggTrade",),
        source_identity="sha256:generation",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=NOW,
        ended_at=None,
    )


def runner(*, clock, transport, interval=timedelta(seconds=30), records=None):
    source = BinanceSafetySourceCollector(
        transport=transport,
        policy=BinanceSafetySourcePolicyV1(1.0, 4096, timedelta(seconds=2), timedelta(minutes=1)),
        clock=lambda: NOW,
    )
    runtime = Runtime()
    instance = BinancePublicRuntimeRunner(
        connector=Connector(records or [BinanceGenerationStarted(generation())]),
        ingress=Ingress(),
        runtime=runtime,
        clock=clock,
        safety_source_collector=source,
        safety_source_refresh_interval=interval,
    )
    return instance, runtime


def run(instance):
    return instance.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=10,
        max_seconds=1.0,
    )


def test_refreshes_both_safety_evidence_types_at_generation_start_and_processes_them():
    transport = FakeTransport()
    instance, runtime = runner(clock=lambda: NOW, transport=transport)

    result = run(instance)

    assert transport.calls == [
        "/api/v3/time",
        "/api/v3/exchangeInfo?symbol=BTCEUR",
    ]
    assert [type(item[0]).__name__ for item in runtime.evidence] == [
        "BinanceServerTimeEvidenceV1",
        "BinanceExchangeInfoEvidenceV1",
    ]
    assert all(item[1] == generation() for item in runtime.evidence)
    assert result.ingress_items_processed == 2


@pytest.mark.parametrize("elapsed, expected_refreshes", [(29, 1), (30, 2)])
def test_refreshes_only_at_or_after_required_interval(elapsed, expected_refreshes):
    transport = FakeTransport()
    later = DomainTime(NOW.value + timedelta(seconds=elapsed))
    clock = FakeClock(NOW)

    def records():
        yield BinanceGenerationStarted(generation())
        clock.value = later
        yield object()

    instance, _ = runner(
        clock=clock,
        transport=transport,
        records=records(),
    )

    with pytest.raises(TypeError, match="unsupported record"):
        run(instance)

    assert len(transport.calls) == expected_refreshes * 2


def test_initial_safety_collection_does_not_stop_the_connector_from_being_drained():
    pulled = threading.Event()
    seen_during_collection = []

    class BlockingTransport(FakeTransport):
        def get(self, **kwargs):
            # A synchronous collector would deadlock here: the generator below
            # can only advance while the collector is still waiting.
            seen_during_collection.append(pulled.wait(timeout=5))
            return super().get(**kwargs)

    def records():
        for _ in range(3):
            yield object()
        pulled.set()
        yield object()

    instance, runtime = runner(clock=lambda: NOW, transport=BlockingTransport(), records=records())

    with pytest.raises(TypeError, match="unsupported record"):
        instance.run(
            operator_start_confirmed=True,
            stop_event=threading.Event(),
            max_records=10,
            max_seconds=1.0,
            records=records(),
            initial_generation=generation(),
        )

    assert seen_during_collection[0] is True
    assert len(runtime.evidence) == 2


def test_collector_failure_stops_runner_and_fails_closed():
    class BrokenTransport(FakeTransport):
        def get(self, **kwargs):
            raise OSError("offline fake transport failure")

    stop_event = threading.Event()
    instance, _ = runner(clock=lambda: NOW, transport=BrokenTransport())
    with pytest.raises(OSError, match="offline fake"):
        instance.run(
            operator_start_confirmed=True,
            stop_event=stop_event,
            max_records=10,
            max_seconds=1.0,
        )
    assert stop_event.is_set()


def test_periodic_paper_safety_fetch_does_not_block_connector_consumption():
    started = threading.Event()
    connector_advanced = threading.Event()
    observed_release = threading.Event()
    after_release = []
    clock = FakeClock(NOW)

    class BlockingRefresh(FakeTransport):
        def get(self, **kwargs):
            if len(self.calls) == 2:
                started.set()
                after_release.append(connector_advanced.wait(timeout=2))
                observed_release.set()
            return super().get(**kwargs)

    def records():
        yield BinanceGenerationStarted(generation())
        clock.value = DomainTime(NOW.value + timedelta(seconds=20))
        # A non-economic wire record is enough to start the periodic poll.
        from gridlab.runtime.binance_public import (
            BinancePublicMarketDataConfig,
            normalize_binance_public_message,
        )

        raw = normalize_binance_public_message(
            '{"stream":"btceur@bookTicker",'
            '"data":{"u":1,"s":"BTCEUR","b":"99","B":"1","a":"101","A":"1"}}',
            config=BinancePublicMarketDataConfig(symbol="BTCEUR"),
            received_time=NOW,
            generation_identity=generation().source_identity,
        )
        yield raw
        assert started.wait(timeout=2)
        connector_advanced.set()
        assert observed_release.wait(timeout=2)
        yield raw

    instance, _ = runner(
        clock=clock, transport=BlockingRefresh(), interval=timedelta(seconds=20), records=records()
    )
    instance._paper_adapter = PaperModeAdapter()
    instance._paper_market_policy = _market_policy()
    run(instance)
    assert connector_advanced.is_set()
    assert after_release == [True]


def test_refresh_interval_is_mandatory_when_collector_is_enabled():
    with pytest.raises(ValueError, match="positive refresh interval"):
        BinancePublicRuntimeRunner(
            connector=Connector([]),
            ingress=Ingress(),
            runtime=Runtime(),
            clock=lambda: NOW,
            safety_source_collector=BinanceSafetySourceCollector(
                transport=FakeTransport(),
                policy=BinanceSafetySourcePolicyV1(
                    1.0, 4096, timedelta(seconds=2), timedelta(minutes=1)
                ),
                clock=lambda: NOW,
            ),
        )


def test_engineering_paper_runner_requires_public_safety_source_collector():
    execution_policy = EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="EUR",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("0.5"),
        queue_ahead=Decimal("0"),
        max_open_orders=8,
        initial_roles=("BUY", "SELL"),
    )
    profile = engineering_profile(simulator_identity=execution_policy.identity)

    with pytest.raises(ValueError, match="requires explicit public safety-source collection"):
        BinancePublicRuntimeRunner(
            connector=Connector([]),
            ingress=Ingress(),
            runtime=Runtime(),
            clock=lambda: NOW,
            paper_adapter=PaperModeAdapter(execution_policy=execution_policy, profile=profile),
        )
