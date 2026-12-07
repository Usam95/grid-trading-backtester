from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import threading
from types import SimpleNamespace

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BINANCE_AGGREGATE_TRADES_REST_ENDPOINT,
    BinanceAggregateTradeObservationRecord,
    BinanceConnectorIncident,
    BinanceAggregateTradeRestObservation,
    BinanceGenerationStarted,
    BinancePublicMarketDataConfig,
    normalize_binance_public_message,
)
from gridlab.runtime.isolated import RuntimePhase
from gridlab.runtime.market_data import MarketAggregateTrade, MarketDataGeneration, MarketIncident
from gridlab.runtime.binance_runner import BinancePublicRuntimeRunner
from gridlab.runtime.paper import PaperModeAdapter


NOW = DomainTime(datetime(2026, 12, 4, tzinfo=timezone.utc))


def generation(identity: str = "generation-one") -> MarketDataGeneration:
    return MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://stream.binance.com:9443/ws",
        subscriptions=("btceur@aggTrade",),
        source_identity=identity,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=NOW,
        ended_at=None,
    )


class FakeConnector:
    """Offline connector double; it never opens a socket or requests Binance data."""

    def __init__(self, records: list[object]) -> None:
        self._records = records
        self.calls: list[dict[str, object]] = []

    def records(self, *, stop_event: threading.Event, max_reconnects: int):
        self.calls.append({"stop_event": stop_event, "max_reconnects": max_reconnects})
        yield from self._records


class FakeIngress:
    def __init__(self) -> None:
        self.generations: list[MarketDataGeneration] = []

    def bind_generation(self, record: BinanceGenerationStarted) -> None:
        self.generations.append(record.generation)

    def admit(self, record, *, committed_at: DomainTime):
        if not self.generations or record.generation != self.generations[0]:
            raise ValueError("test ingress rejects an unbound generation")
        return SimpleNamespace(admitted=True)


class BatchFakeIngress(FakeIngress):
    def __init__(self) -> None:
        super().__init__()
        self.batch_sizes: list[int] = []

    def admit_batch(self, records, *, clock):
        self.batch_sizes.append(len(records))
        return tuple(SimpleNamespace(admitted=True, duplicate=False) for _ in records)


class FakeRuntime:
    def __init__(self, phase: RuntimePhase = RuntimePhase.OPERATING) -> None:
        self.phase = phase
        self.process_calls = 0
        self.pending_to_process = 0
        self.recovery_calls: list[DomainTime] = []

    def projection(self):
        return SimpleNamespace(runtime_phase=self.phase)

    def process_next(self, *, committed_at: DomainTime):
        self.process_calls += 1
        if self.pending_to_process:
            self.pending_to_process -= 1
            return object()
        return None

    def recover(self, *, recovered_at: DomainTime):
        self.recovery_calls.append(recovered_at)
        self.phase = RuntimePhase.FROZEN_READY
        return self.projection()


class BatchFakeRuntime(FakeRuntime):
    def __init__(self) -> None:
        super().__init__()
        self.batch_sizes: list[int] = []

    def process_next_batch(self, *, max_items: int, clock):
        self.batch_sizes.append(max_items)
        self.process_calls += max_items
        return tuple(object() for _ in range(max_items))


class PaperDispatchRuntime(FakeRuntime):
    def __init__(self) -> None:
        super().__init__()
        self.dispatch_calls = 0
        self.acknowledgements: list[object] = []

    def dispatch_next(self, adapter, *, dispatched_at: DomainTime):
        if self.dispatch_calls:
            return None
        self.dispatch_calls += 1
        result = adapter.dispatch(
            SimpleNamespace(
                schema_version="runtime-command-intent/v1",
                command_id="sha256:command",
                managed_order_id="sha256:managed-order",
            ),
            attempt_number=1,
            dispatched_at=dispatched_at,
        )
        return result.ingress_item

    def admit_transport_observation(self, item, *, committed_at: DomainTime):
        self.acknowledgements.append(item)
        self.pending_to_process += 1
        return SimpleNamespace(admitted=True, duplicate=False)


def aggregate_record(current_generation: MarketDataGeneration):
    row_payload = '{"a":7,"p":"1.0","q":"2.0"}'
    trade = MarketAggregateTrade(
        schema_version="market-aggregate-trade/v1",
        source_event_key="binance-agg-trade:BTCEUR:7",
        source_sequence=7,
        symbol="BTCEUR",
        aggregate_id=7,
        first_trade_id=11,
        last_trade_id=12,
        trade_time=NOW,
        received_time=NOW,
        price="1.0",
        quantity="2.0",
        buyer_is_maker=False,
        is_best_match=True,
    )
    observation = BinanceAggregateTradeRestObservation(
        schema_version="binance-aggregate-trade-rest-observation/v2",
        aggregate_trade=trade,
        request_identity="sha256:request",
        page_identity="sha256:page",
        page_position=0,
        endpoint=BINANCE_AGGREGATE_TRADES_REST_ENDPOINT,
        requested_from_id=7,
        limit=1,
        request_started_at=NOW,
        response_received_at=NOW,
        request_duration_seconds=0.01,
        source_row_payload=row_payload,
        source_row_payload_sha256=hashlib.sha256(row_payload.encode()).hexdigest(),
        page_source_payload_sha256=hashlib.sha256(b"page").hexdigest(),
    )
    return BinanceAggregateTradeObservationRecord(
        generation=current_generation,
        policy_identity="sha256:policy",
        observation=observation,
    )


def test_runner_requires_explicit_operator_start_and_operating_runtime() -> None:
    connector = FakeConnector([])
    runtime = PaperDispatchRuntime()
    adapter = PaperModeAdapter()
    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=FakeIngress(),
        runtime=runtime,
        clock=lambda: NOW,
        paper_adapter=adapter,
    )

    with pytest.raises(ValueError, match="operator start confirmation"):
        runner.run(
            operator_start_confirmed=False,
            stop_event=threading.Event(),
            max_records=2,
            max_seconds=1.0,
        )
    assert runtime.dispatch_calls == 0
    runtime.phase = RuntimePhase.FROZEN_READY
    with pytest.raises(RuntimeError, match="not OPERATING"):
        runner.run(
            operator_start_confirmed=True,
            stop_event=threading.Event(),
            max_records=2,
            max_seconds=1.0,
        )
    assert connector.calls == []


def test_runner_binds_only_initial_generation_and_forbids_reconnect() -> None:
    first = generation()
    second = generation("generation-two")
    connector = FakeConnector([BinanceGenerationStarted(first), BinanceGenerationStarted(second)])
    ingress = FakeIngress()
    runtime = FakeRuntime()
    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=ingress,
        runtime=runtime,
        clock=lambda: NOW,
    )
    stop_event = threading.Event()

    with pytest.raises(RuntimeError, match="second generation"):
        runner.run(
            operator_start_confirmed=True,
            stop_event=stop_event,
            max_records=5,
            max_seconds=1.0,
        )

    assert ingress.generations == [first]
    assert connector.calls[0]["max_reconnects"] == 0
    assert stop_event.is_set()


def test_runner_preserves_connector_incident_detail_for_failure_evidence() -> None:
    first = generation()
    incident = BinanceConnectorIncident(
        generation_identity=first.source_identity,
        incident=MarketIncident(
            kind="BACKPRESSURE_OVERFLOW",
            detail="queued_frames=1024; peak_frames=1024; incoming_frame_bytes=512",
        ),
        fatal=True,
    )
    connector = FakeConnector([BinanceGenerationStarted(first), incident])
    runtime = FakeRuntime()
    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=FakeIngress(),
        runtime=runtime,
        clock=lambda: NOW,
    )

    with pytest.raises(RuntimeError, match="queued_frames=1024; peak_frames=1024"):
        runner.run(
            operator_start_confirmed=True,
            stop_event=threading.Event(),
            max_records=5,
            max_seconds=1.0,
        )

    assert runtime.recovery_calls == [NOW]


def test_runner_stops_at_record_budget_and_closes_the_fake_stream() -> None:
    first = generation()
    connector = FakeConnector([BinanceGenerationStarted(first)] * 4)
    ingress = FakeIngress()
    runtime = FakeRuntime()
    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=ingress,
        runtime=runtime,
        clock=lambda: NOW,
    )
    stop_event = threading.Event()

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=stop_event,
        max_records=1,
        max_seconds=1.0,
    )

    assert result.records_seen == 1
    assert result.stop_reason == "record_budget"
    assert stop_event.is_set()
    assert runtime.process_calls == 0


def test_runner_uses_bounded_ordered_batches_for_market_observations() -> None:
    first = generation()
    records = [BinanceGenerationStarted(first)] + [aggregate_record(first) for _ in range(9)]
    connector = FakeConnector(records)
    ingress = BatchFakeIngress()
    runtime = BatchFakeRuntime()
    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=ingress,
        runtime=runtime,
        clock=lambda: NOW,
    )

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=20,
        max_seconds=1.0,
    )

    assert ingress.batch_sizes == [8, 1]
    assert result.observations_admitted == 9
    assert result.ingress_items_processed == 9
    assert runtime.process_calls == 9
    assert runtime.batch_sizes == [8, 1]


def test_runner_freezes_and_requires_explicit_resume_after_generation_ends() -> None:
    current_generation = generation()
    connector = FakeConnector([BinanceGenerationStarted(current_generation)])
    runtime = FakeRuntime()
    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=FakeIngress(),
        runtime=runtime,
        clock=lambda: NOW,
    )

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=5,
        max_seconds=1.0,
    )

    assert result.stop_reason == "connector_exhausted"
    assert runtime.recovery_calls == [NOW]
    assert runtime.projection().runtime_phase is RuntimePhase.FROZEN_READY
    with pytest.raises(RuntimeError, match="not OPERATING"):
        runner.run(
            operator_start_confirmed=True,
            stop_event=threading.Event(),
            max_records=5,
            max_seconds=1.0,
        )
    assert len(connector.calls) == 1


def test_runner_admits_only_bound_aggregate_observations_and_drains_sqlite_queue() -> None:
    current_generation = generation()
    connector = FakeConnector(
        [BinanceGenerationStarted(current_generation), aggregate_record(current_generation)]
    )
    ingress = FakeIngress()
    runtime = FakeRuntime()
    runtime.pending_to_process = 2
    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=ingress,
        runtime=runtime,
        clock=lambda: NOW,
    )

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=5,
        max_seconds=1.0,
    )

    assert result.records_seen == 2
    assert result.observations_admitted == 1
    assert result.ingress_items_processed == 2
    assert runtime.process_calls == 3


def test_runner_explicitly_dispatches_and_processes_one_local_paper_acknowledgement() -> None:
    current_generation = generation()
    connector = FakeConnector(
        [BinanceGenerationStarted(current_generation), aggregate_record(current_generation)]
    )
    runtime = PaperDispatchRuntime()
    adapter = PaperModeAdapter()
    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=FakeIngress(),
        runtime=runtime,
        clock=lambda: NOW,
        paper_adapter=adapter,
    )

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=5,
        max_seconds=1.0,
    )

    assert result.paper_dispatches == 1
    assert runtime.dispatch_calls == 1
    assert adapter.dispatch_count == 1
    assert len(runtime.acknowledgements) == 1
    assert runtime.acknowledgements[0].event.source_event_key == "sha256:command:1"
    assert result.ingress_items_processed == 1
    assert (
        runtime.process_calls == 3
    )  # market drain and acknowledgement drain, including empty polls


def test_runner_never_dispatches_outbox_when_paper_adapter_is_omitted() -> None:
    current_generation = generation()
    connector = FakeConnector(
        [BinanceGenerationStarted(current_generation), aggregate_record(current_generation)]
    )
    runtime = PaperDispatchRuntime()
    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=FakeIngress(),
        runtime=runtime,
        clock=lambda: NOW,
    )

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=5,
        max_seconds=1.0,
    )

    assert result.paper_dispatches == 0
    assert runtime.dispatch_calls == 0
    assert runtime.acknowledgements == []


def test_runner_time_budget_signals_connector_stop() -> None:
    class WaitingFakeConnector(FakeConnector):
        def records(self, *, stop_event: threading.Event, max_reconnects: int):
            self.calls.append({"stop_event": stop_event, "max_reconnects": max_reconnects})
            if stop_event.wait(1.0):
                return
            yield BinanceGenerationStarted(generation())

    connector = WaitingFakeConnector([])
    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=FakeIngress(),
        runtime=FakeRuntime(),
        clock=lambda: NOW,
    )
    stop_event = threading.Event()

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=stop_event,
        max_records=5,
        max_seconds=0.01,
    )

    assert result.stop_reason == "time_budget"
    assert result.records_seen == 0
    assert stop_event.is_set()


def test_prebound_session_waits_for_durable_start_baseline_before_paper_dispatch():
    current_generation = generation("sha256:prebound-generation")
    open_time_ms = int(NOW.value.timestamp() * 1000) // 60_000 * 60_000 - 60_000
    event_time_ms = open_time_ms + 60_000
    raw = json.dumps(
        {
            "stream": "btceur@kline_1m",
            "data": {
                "e": "kline",
                "E": event_time_ms,
                "s": "BTCEUR",
                "k": {
                    "t": open_time_ms,
                    "T": open_time_ms + 59_999,
                    "s": "BTCEUR",
                    "i": "1m",
                    "f": 1,
                    "L": 2,
                    "o": "100",
                    "c": "100",
                    "h": "101",
                    "l": "99",
                    "v": "2",
                    "n": 2,
                    "x": True,
                    "q": "200",
                    "V": "1",
                    "Q": "100",
                    "B": "0",
                },
            },
        },
        separators=(",", ":"),
    )
    event_time = DomainTime(datetime.fromtimestamp(event_time_ms / 1000, tz=timezone.utc))
    kline = normalize_binance_public_message(
        raw,
        config=BinancePublicMarketDataConfig(symbol="BTCEUR", kline_1m_enabled=True),
        received_time=event_time,
        generation_identity=current_generation.source_identity,
    )
    assert kline is not None and kline.closed_kline is not None

    class KlineIngress(FakeIngress):
        def admit_closed_kline(self, record, *, committed_at):
            assert record.generation_identity == current_generation.source_identity
            return SimpleNamespace(admitted=True)

    class StartableRuntime(PaperDispatchRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.phase = RuntimePhase.FROZEN_READY
            self.baseline_ready = False
            self.order: list[str] = []

        def projection(self):
            return SimpleNamespace(
                runtime_phase=self.phase,
                paper_initial_risk_baseline=object() if self.baseline_ready else None,
            )

        def process_next(self, *, committed_at):
            self.process_calls += 1
            if self.pending_to_process:
                self.pending_to_process -= 1
                if not self.baseline_ready:
                    self.baseline_ready = True
                    self.order.append("baseline_committed")
                return object()
            return None

        def dispatch_next(self, adapter, *, dispatched_at):
            assert self.phase is RuntimePhase.OPERATING
            if self.dispatch_calls == 0:
                self.order.append("paper_dispatch")
            return super().dispatch_next(adapter, dispatched_at=dispatched_at)

    connector = FakeConnector([])
    ingress = KlineIngress()
    ingress.bind_generation(BinanceGenerationStarted(current_generation))
    runtime = StartableRuntime()
    runtime.pending_to_process = 1

    def confirm_start(at: DomainTime) -> None:
        assert runtime.projection().paper_initial_risk_baseline is not None
        runtime.order.append("operator_start_confirmed")
        runtime.phase = RuntimePhase.OPERATING

    runner = BinancePublicRuntimeRunner(
        connector=connector,
        ingress=ingress,
        runtime=runtime,
        clock=lambda: NOW,
        paper_adapter=PaperModeAdapter(),
    )

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=5,
        max_seconds=1.0,
        records=iter((kline,)),
        initial_generation=current_generation,
        start_after_initial_baseline=confirm_start,
    )

    assert connector.calls == []
    assert result.start_confirmed is True
    assert result.paper_dispatches == 1
    assert runtime.order == [
        "baseline_committed",
        "operator_start_confirmed",
        "paper_dispatch",
    ]
