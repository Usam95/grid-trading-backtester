from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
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
    BinanceDepthDerivedBBOObservationRecord,
    BinanceAggregateTradeRestObservation,
    BinanceGenerationStarted,
    BinancePublicMarketDataConfig,
    normalize_binance_public_message,
)
from gridlab.runtime.isolated import RuntimePhase
from gridlab.runtime.market_data import (
    DepthDerivedBBOObservation,
    MarketAggregateTrade,
    MarketDataGeneration,
    MarketIncident,
)
from gridlab.runtime.binance_runner import (
    BinancePublicRuntimeRunner,
    BinanceTradeFreshnessCounters,
)
from gridlab.runtime.paper import PaperModeAdapter
from gridlab.runtime.paper_launch import _market_policy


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


def depth_record(
    current_generation: MarketDataGeneration,
    *,
    event_time: DomainTime = NOW,
    received_time: DomainTime = NOW,
) -> BinanceDepthDerivedBBOObservationRecord:
    event_ms = int(event_time.value.timestamp() * 1000)
    depth_generation = "sha256:" + "a" * 64
    payload = json.dumps({
        "stream": "btceur@depth@100ms",
        "data": {
            "e": "depthUpdate",
            "E": event_ms,
            "s": "BTCEUR",
            "U": 100,
            "u": 101,
            "b": [["1.0", "2.0"]],
            "a": [["1.1", "3.0"]],
        },
    })
    source_event = normalize_binance_public_message(
        payload,
        config=BinancePublicMarketDataConfig(symbol="BTCEUR"),
        received_time=received_time,
        generation_identity=current_generation.source_identity,
    )
    observation = DepthDerivedBBOObservation(
        schema_version="market-depth-derived-bbo/v1",
        source_event_key=f"binance-depth-derived-bbo:BTCEUR:{depth_generation}:101",
        source_sequence_scope=f"depth-derived:{depth_generation}",
        source_sequence=101,
        symbol="BTCEUR",
        depth_generation_identity=depth_generation,
        transport_generation_identity=current_generation.source_identity,
        snapshot_identity="sha256:" + "b" * 64,
        snapshot_last_update_id=99,
        snapshot_limit=2,
        first_update_id=100,
        final_update_id=101,
        event_time=event_time,
        received_time=received_time,
        bid_price="1.0",
        bid_quantity="2.0",
        ask_price="1.1",
        ask_quantity="3.0",
        bid_coverage_bound="0.9",
        ask_coverage_bound="1.2",
        coverage_status="WITHIN_INITIAL_SNAPSHOT",
        derivation_rule_version="binance-depth-derived-bbo/v1",
        source_payload_identity=source_event.source_payload_sha256,
    )
    return BinanceDepthDerivedBBOObservationRecord(
        generation=current_generation,
        policy_identity="sha256:policy",
        source_event=source_event,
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


@pytest.mark.parametrize("urgent", [False, True])
def test_paper_keeps_book_tickers_out_of_the_durable_batch_boundary(monkeypatch, urgent):
    current_generation = generation()
    wire = normalize_binance_public_message(
        json.dumps({
            "stream": "btceur@bookTicker",
            "data": {"u": 4, "s": "BTCEUR", "b": "99", "B": "1", "a": "101", "A": "1"},
        }),
        config=BinancePublicMarketDataConfig(symbol="BTCEUR"),
        received_time=NOW,
        generation_identity=current_generation.source_identity,
    )
    assert wire is not None
    monkeypatch.setattr("gridlab.runtime.binance_runner._PAPER_MARKET_BATCH_MAX_WAIT_SECONDS", 60)
    trade = aggregate_record(current_generation)
    records = [BinanceGenerationStarted(current_generation), trade, wire, trade, wire, trade]
    if urgent:
        records.extend([trade] * 46)
    # The four-second Paper trade window flushes urgently inside its one-second
    # processing reserve, at three seconds of event age.
    now = DomainTime(NOW.value + timedelta(seconds=3.1)) if urgent else NOW
    ingress = BatchFakeIngress()
    runtime = BatchFakeRuntime()
    runtime.projection = lambda: SimpleNamespace(
        runtime_phase=runtime.phase, command_states=()
    )
    runner = BinancePublicRuntimeRunner(
        connector=FakeConnector(records), ingress=ingress, runtime=runtime, clock=lambda: now,
        paper_adapter=PaperModeAdapter(), paper_market_policy=_market_policy(),
    )
    result = runner.run(
        operator_start_confirmed=True, stop_event=threading.Event(), max_records=60, max_seconds=1,
    )
    assert result.records_seen == len(records)
    assert ingress.batch_sizes == ([48, 1] if urgent else [3])
    assert runtime.batch_sizes == ingress.batch_sizes
    assert result.paper_dispatches == 0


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


@pytest.mark.parametrize("fail_after_recovery", [False, True])
def test_paper_dispatch_pauses_until_a_new_reconciled_trade_is_processed(
    monkeypatch, fail_after_recovery
):
    monkeypatch.setattr("gridlab.runtime.binance_runner.MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE", 1)
    current_generation = replace(
        generation(), subscriptions=("btceur@aggTrade", "btceur@depth@100ms")
    )
    initial = aggregate_record(current_generation)
    initial_depth = depth_record(current_generation)
    now = NOW
    ready = []
    dispatch_times = []

    class Ingress(FakeIngress):
        def admit(self, record, *, committed_at):
            ready.append(record)
            return super().admit(record, committed_at=committed_at)

    class Runtime(FakeRuntime):
        def process_next_batch(self, *, max_items, clock):
                entries = []
                for _ in range(max_items):
                    record = ready.pop(0)
                    entries.append(SimpleNamespace(item=SimpleNamespace(
                        aggregate_trade_observation=(
                            record if isinstance(record, BinanceAggregateTradeObservationRecord) else None
                        ),
                        market_event=(
                            record.observation.aggregate_trade
                            if isinstance(record, BinanceAggregateTradeObservationRecord)
                            else record.observation
                        ),
                    )))
                return tuple(entries)

        def dispatch_next(self, adapter, *, dispatched_at):
            dispatch_times.append(dispatched_at)
            return None

    class Connector:
        def records(self, **_):
            nonlocal now
            yield BinanceGenerationStarted(current_generation)
            yield initial
            yield initial_depth
            now = DomainTime(NOW.value + timedelta(seconds=3.001))
            yield BinanceConnectorIncident(
                generation_identity=current_generation.source_identity,
                incident=MarketIncident("AGGREGATE_TRADE_SOURCE_QUIET", "no fresh cursor"),
                fatal=False,
            )
            now = DomainTime(NOW.value + timedelta(seconds=4))
            trade = replace(initial.observation.aggregate_trade, trade_time=now, received_time=now)
            yield replace(
                initial,
                observation=replace(
                    initial.observation, aggregate_trade=trade, response_received_at=now
                ),
            )
            yield depth_record(current_generation, event_time=now, received_time=now)
            if fail_after_recovery:
                raise RuntimeError("connector failed after recovery")

    runner = BinancePublicRuntimeRunner(
        connector=Connector(), ingress=Ingress(), runtime=Runtime(), clock=lambda: now,
        paper_adapter=PaperModeAdapter(), paper_market_policy=_market_policy(),
    )
    from gridlab.runtime.paper_campaign_coverage import PaperGridCoverage
    counters = BinanceTradeFreshnessCounters(coverage=PaperGridCoverage())
    options = dict(
        operator_start_confirmed=True, stop_event=threading.Event(), max_records=10, max_seconds=1,
        freshness_counters=counters,
    )
    if fail_after_recovery:
        with pytest.raises(RuntimeError, match="connector failed after recovery"):
            runner.run(**options)
    else:
        result = runner.run(**options)
        assert result.trade_freshness_pauses == 1
        assert result.trade_freshness_recoveries == 1
    assert dispatch_times == [NOW, now, now]
    assert counters.pauses == counters.recoveries == 1
    assert [event["trigger"] for event in counters.pause_events] == ["reconciliation_quiet"]
    assert counters.coverage_ended_at == now
    timing = counters.coverage.finish(now)
    assert timing["paused_ms"] == 999
    assert sum(timing.values()) == 4000


def test_stale_depth_is_not_admitted_and_dispatch_recovers_after_fresh_market_inputs(monkeypatch):
    monkeypatch.setattr("gridlab.runtime.binance_runner.MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE", 1)
    current_generation = replace(
        generation(), subscriptions=("btceur@aggTrade", "btceur@depth@100ms")
    )
    now = NOW
    queued = []
    admitted = []
    dispatch_times = []

    class Ingress(FakeIngress):
        def admit_batch(self, records, *, clock):
            admitted.extend(records)
            queued.extend(records)
            return tuple(SimpleNamespace(admitted=True, duplicate=False) for _ in records)

    class Runtime(FakeRuntime):
        def process_next_batch(self, *, max_items, clock):
            records = [queued.pop(0) for _ in range(max_items)]
            return tuple(
                SimpleNamespace(item=SimpleNamespace(
                    aggregate_trade_observation=(
                        record if isinstance(record, BinanceAggregateTradeObservationRecord) else None
                    ),
                    market_event=(
                        record.observation.aggregate_trade
                        if isinstance(record, BinanceAggregateTradeObservationRecord)
                        else record.observation
                    ),
                ))
                for record in records
            )

        def dispatch_next(self, adapter, *, dispatched_at):
            dispatch_times.append(dispatched_at)
            return None

    fresh_trade = aggregate_record(current_generation)
    fresh_depth = depth_record(current_generation)
    # At the resumed four-second clock, this observation is six seconds old
    # and must remain beyond the current five-second Paper freshness limit.
    stale_at = DomainTime(NOW.value - timedelta(seconds=2))
    stale_depth = depth_record(
        current_generation, event_time=stale_at, received_time=stale_at
    )
    resumed_at = DomainTime(NOW.value + timedelta(seconds=4))
    resumed_trade = replace(
        fresh_trade,
        observation=replace(
            fresh_trade.observation,
            aggregate_trade=replace(
                fresh_trade.observation.aggregate_trade,
                trade_time=resumed_at,
                received_time=resumed_at,
            ),
            response_received_at=resumed_at,
        ),
    )
    resumed_depth = depth_record(
        current_generation, event_time=resumed_at, received_time=resumed_at
    )

    class Connector:
        def records(self, **_):
            nonlocal now
            yield BinanceGenerationStarted(current_generation)
            yield fresh_trade
            yield fresh_depth
            now = resumed_at
            yield stale_depth
            yield resumed_trade
            yield resumed_depth

    runner = BinancePublicRuntimeRunner(
        connector=Connector(), ingress=Ingress(), runtime=Runtime(), clock=lambda: now,
        paper_adapter=PaperModeAdapter(), paper_market_policy=_market_policy(),
    )
    from gridlab.runtime.paper_campaign_coverage import PaperGridCoverage
    counters = BinanceTradeFreshnessCounters(coverage=PaperGridCoverage())
    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=20,
        max_seconds=10,
        freshness_counters=counters,
    )

    assert stale_depth not in admitted
    assert result.trade_freshness_pauses == 1
    assert result.trade_freshness_recoveries == 1
    assert [event["trigger"] for event in counters.pause_events] == ["depth_admission_age"]
    assert dispatch_times == [NOW, resumed_at, resumed_at]


def test_paper_processing_slices_recheck_depth_freshness_between_transactions():
    current_generation = replace(
        generation(), subscriptions=("btceur@aggTrade", "btceur@depth@100ms")
    )
    now = NOW
    admitted = []
    processed = []

    class Ingress(BatchFakeIngress):
        def __init__(self):
            super().__init__()
            self.pending = []

        def admit_batch(self, records, *, clock):
            admitted.extend(records)
            self.pending.extend(records)
            return super().admit_batch(records, clock=clock)

    class Runtime(BatchFakeRuntime):
        def process_next_batch(self, *, max_items, clock):
            nonlocal now
            entries = super().process_next_batch(max_items=max_items, clock=clock)
            processed.extend(ingress.pending[:max_items])
            del ingress.pending[:max_items]
            if len(self.batch_sizes) == 1:
                now = DomainTime(NOW.value + timedelta(seconds=6))
            return entries

    trades = []
    for position in range(95):
        record = aggregate_record(current_generation)
        trades.append(
            replace(
                record,
                observation=replace(record.observation, page_position=position),
            )
        )
    stale_depth = depth_record(current_generation)
    ingress = Ingress()
    runtime = Runtime()
    counters = BinanceTradeFreshnessCounters()
    runner = BinancePublicRuntimeRunner(
        connector=FakeConnector(
            [BinanceGenerationStarted(current_generation)]
            + trades
            + [stale_depth]
        ),
        ingress=ingress,
        runtime=runtime,
        clock=lambda: now,
        paper_adapter=PaperModeAdapter(),
        paper_market_policy=_market_policy(),
    )
    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=120,
        max_seconds=10,
        freshness_counters=counters,
    )

    assert runtime.batch_sizes == [48, 47]
    assert ingress.batch_sizes == [48, 47]
    assert admitted == trades
    assert processed == trades
    assert stale_depth not in admitted
    assert result.ingress_items_processed == len(trades)
    assert result.trade_freshness_pauses == 1
    assert [event["trigger"] for event in counters.pause_events] == ["depth_admission_age"]


def test_paper_frozen_boundary_keeps_capture_and_ingress_until_campaign_stop(monkeypatch):
    import gridlab.runtime.binance_runner as runner_module
    from gridlab.runtime.paper_campaign_coverage import PaperGridCoverage

    monkeypatch.setattr(runner_module, "MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE", 1)
    current_generation = replace(
        generation(), subscriptions=("btceur@aggTrade", "btceur@depth@100ms")
    )
    stop_event = threading.Event()
    captured = []
    admitted = []
    refused = []
    pending = []
    processed = []
    now = NOW
    monotonic = [10.0]

    class Ingress(BatchFakeIngress):
        def admit_batch(self, records, *, clock):
            batch = tuple(records)
            if runtime.interlocked and not refused:
                refused.extend(batch)
                return tuple(
                    SimpleNamespace(admitted=False, duplicate=False) for _ in batch
                )
            admitted.extend(batch)
            pending.extend(batch)
            return super().admit_batch(batch, clock=clock)

    class Runtime(BatchFakeRuntime):
        def __init__(self):
            super().__init__()
            self.interlocked = False
            self.dispatch_calls = 0
            self.boundaries = [
                runner_module.RuntimeOperatingBoundary(
                    sequence=1,
                    enabled=True,
                    observed_at=NOW,
                    monotonic_seconds=10.0,
                )
            ]
            self.processed_batches = 0

        def projection(self):
            return SimpleNamespace(
                runtime_phase=RuntimePhase.OPERATING,
                dispatch_interlock_active=self.interlocked,
                safety_posture="FROZEN" if self.interlocked else "NORMAL",
            )

        def operating_boundary_cursor(self):
            return len(self.boundaries)

        def operating_boundaries(self, *, after_sequence):
            return tuple(self.boundaries[after_sequence:])

        def process_next_batch(self, *, max_items, clock):
            self.batch_sizes.append(max_items)
            batch = tuple(pending[:max_items])
            del pending[:max_items]
            processed.extend(batch)
            self.processed_batches += 1
            if self.processed_batches == 3:
                self.interlocked = True
                self.boundaries.append(
                    runner_module.RuntimeOperatingBoundary(
                        sequence=len(self.boundaries) + 1,
                        enabled=False,
                        observed_at=DomainTime(now.value - timedelta(seconds=1)),
                        monotonic_seconds=11.0,
                    )
                )
            return tuple(
                SimpleNamespace(
                    projection=self.projection(),
                    item=SimpleNamespace(
                        aggregate_trade_observation=(
                            record
                            if isinstance(record, BinanceAggregateTradeObservationRecord)
                            else None
                        ),
                        market_event=(
                            record.observation
                            if isinstance(record, BinanceDepthDerivedBBOObservationRecord)
                            else None
                        ),
                    ),
                )
                for record in batch
            )

        def dispatch_next(self, adapter, *, dispatched_at):
            if self.interlocked:
                self.dispatch_calls += 1
            return None

    records = [
        BinanceGenerationStarted(current_generation),
        aggregate_record(current_generation),
        depth_record(current_generation),
        aggregate_record(current_generation),
        depth_record(current_generation),
        aggregate_record(current_generation),
        depth_record(current_generation),
    ]

    class Connector:
        def records(self, *, stop_event, max_reconnects):
            nonlocal now
            for index, record in enumerate(records):
                captured.append(record)
                yield record
                if index == 1:
                    now = DomainTime(NOW.value + timedelta(seconds=1))
                    monotonic[0] = 11.0
                elif index == 2:
                    now = DomainTime(NOW.value + timedelta(seconds=2))
                    monotonic[0] = 12.0
                elif index == 3:
                    now = DomainTime(NOW.value + timedelta(seconds=4))
                    monotonic[0] = 14.0
            # Keep the connector open until the runner's campaign deadline fires.
            stop_event.wait(1.0)

    ingress = Ingress()
    runtime = Runtime()
    interval = runner_module.BinanceOperatingInterval(
        clock=lambda: now, monotonic=lambda: monotonic[0]
    )
    runner = BinancePublicRuntimeRunner(
        connector=Connector(),
        ingress=ingress,
        runtime=runtime,
        clock=lambda: now,
        paper_adapter=PaperModeAdapter(),
        paper_market_policy=_market_policy(),
    )
    counters = BinanceTradeFreshnessCounters(coverage=PaperGridCoverage())

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=stop_event,
        max_records=20,
        max_seconds=0.05,
        freshness_counters=counters,
        operating_interval=interval,
    )

    assert captured == records
    assert admitted == records[1:4] + records[5:]
    assert refused == [records[4]]
    assert processed == admitted
    assert runtime.batch_sizes == [1, 1, 1, 1, 1]
    assert runtime.interlocked is True
    assert runtime.dispatch_calls == 0
    assert result.stop_reason == "runtime_disabled"
    coverage = counters.coverage.finish(counters.coverage_ended_at)
    assert coverage == {"active_ms": 0, "paused_ms": 3000, "unready_ms": 1000}


def test_paper_coverage_update_serializes_external_freeze_commit(monkeypatch):
    import gridlab.runtime.binance_runner as runner_module
    from gridlab.runtime.paper_campaign_coverage import PaperGridCoverage

    monkeypatch.setattr(runner_module, "MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE", 1)
    current_generation = replace(
        generation(), subscriptions=("btceur@aggTrade", "btceur@depth@100ms")
    )
    pending = []
    now = [NOW]
    monotonic = [10.0]
    writer_started = threading.Event()
    writer_finished = threading.Event()
    writer_thread = None

    class Runtime(BatchFakeRuntime):
        def __init__(self):
            super().__init__()
            self.guard = threading.Lock()
            self.guard_active = False
            self.interlocked = False
            self.boundaries = [
                runner_module.RuntimeOperatingBoundary(
                    sequence=1,
                    enabled=True,
                    observed_at=NOW,
                    monotonic_seconds=10.0,
                    clock_domain="test-paper-clock",
                )
            ]

        def projection(self):
            return SimpleNamespace(
                runtime_phase=RuntimePhase.OPERATING,
                dispatch_interlock_active=self.interlocked,
                safety_posture="FROZEN" if self.interlocked else "NORMAL",
            )

        def operating_boundary_cursor(self):
            return len(self.boundaries)

        def operating_boundaries(self, *, after_sequence):
            return tuple(self.boundaries[after_sequence:])

        def operating_boundary_guard(self):
            from contextlib import contextmanager

            @contextmanager
            def guard():
                with self.guard:
                    self.guard_active = True
                    try:
                        yield
                    finally:
                        self.guard_active = False
                if writer_started.is_set():
                    assert writer_finished.wait(timeout=1.0)

            return guard()

        def process_next_batch(self, *, max_items, clock):
            batch = tuple(pending[:max_items])
            del pending[:max_items]
            self.batch_sizes.append(len(batch))
            self.process_calls += len(batch)
            return tuple(
                SimpleNamespace(
                    projection=self.projection(),
                    item=SimpleNamespace(
                        aggregate_trade_observation=(
                            record
                            if isinstance(record, BinanceAggregateTradeObservationRecord)
                            else None
                        ),
                        market_event=(
                            record.observation
                            if isinstance(record, BinanceDepthDerivedBBOObservationRecord)
                            else None
                        ),
                    ),
                )
                for record in batch
            )

        def dispatch_next(self, adapter, *, dispatched_at):
            return None

        def freeze_from_external_writer(self, *, guard_was_active):
            with self.guard:
                boundary_time = (
                    DomainTime(NOW.value + timedelta(seconds=2))
                    if guard_was_active
                    else DomainTime(NOW.value + timedelta(milliseconds=500))
                )
                boundary_monotonic = 12.0 if guard_was_active else 10.5
                self.interlocked = True
                self.boundaries.append(
                    runner_module.RuntimeOperatingBoundary(
                        sequence=2,
                        enabled=False,
                        observed_at=boundary_time,
                        monotonic_seconds=boundary_monotonic,
                        clock_domain="test-paper-clock",
                    )
                )
                if boundary_time.value > now[0].value:
                    now[0] = boundary_time
                monotonic[0] = boundary_monotonic
            writer_finished.set()

    class Ingress(BatchFakeIngress):
        def admit_batch(self, records, *, clock):
            pending.extend(records)
            return super().admit_batch(records, clock=clock)

    runtime = Runtime()

    def clock():
        nonlocal writer_thread
        if (
            runtime.process_calls >= 2
            and not writer_started.is_set()
            and runtime.guard_active
        ):
            now[0] = DomainTime(NOW.value + timedelta(seconds=1))
            monotonic[0] = 11.0
            guard_was_active = runtime.guard_active

            def freeze():
                writer_started.set()
                runtime.freeze_from_external_writer(guard_was_active=guard_was_active)

            writer_thread = threading.Thread(target=freeze, daemon=True)
            writer_thread.start()
        return now[0]

    class Connector:
        def records(self, *, stop_event, max_reconnects):
            yield BinanceGenerationStarted(current_generation)
            yield aggregate_record(current_generation)
            yield depth_record(current_generation)
            assert writer_finished.wait(timeout=1.0)
            stop_event.wait(1.0)

    interval = runner_module.BinanceOperatingInterval(
        clock=clock, monotonic=lambda: monotonic[0]
    )
    runner = BinancePublicRuntimeRunner(
        connector=Connector(),
        ingress=Ingress(),
        runtime=runtime,
        clock=clock,
        paper_adapter=PaperModeAdapter(),
        paper_market_policy=_market_policy(),
    )
    counters = BinanceTradeFreshnessCounters(coverage=PaperGridCoverage())

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=10,
        max_seconds=5,
        freshness_counters=counters,
        operating_interval=interval,
    )

    if writer_thread is not None:
        writer_thread.join(timeout=1.0)
        assert not writer_thread.is_alive()
    assert writer_finished.is_set()
    assert result.records_seen == 3
    assert result.stop_reason == "connector_exhausted"
    assert counters.coverage.finish(counters.coverage_ended_at) == {
        "active_ms": 1000,
        "paused_ms": 0,
        "unready_ms": 1000,
    }


def test_paper_coverage_maps_durable_freeze_into_calibrated_clock_domain(monkeypatch):
    import gridlab.runtime.binance_runner as runner_module
    from gridlab.runtime.binance_runner import BinanceOperatingInterval
    from gridlab.runtime.paper_campaign_coverage import PaperGridCoverage

    monkeypatch.setattr(runner_module, "MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE", 1)
    current_generation = replace(
        generation(), subscriptions=("btceur@aggTrade", "btceur@depth@100ms")
    )
    monotonic = [10.0]
    host_start = NOW
    clock_offset_seconds = 30

    def paper_clock():
        return DomainTime(
            host_start.value
            + timedelta(seconds=clock_offset_seconds + monotonic[0] - 10.0)
        )

    market_trade_time = DomainTime(host_start.value + timedelta(seconds=31))
    trade = aggregate_record(current_generation)
    trade_observation = replace(
        trade.observation,
        aggregate_trade=replace(
            trade.observation.aggregate_trade,
            trade_time=market_trade_time,
            received_time=market_trade_time,
        ),
        response_received_at=market_trade_time,
    )
    trade = replace(trade, observation=trade_observation)
    later_trade_time = DomainTime(host_start.value + timedelta(seconds=32))
    later_trade = replace(
        trade,
        observation=replace(
            trade.observation,
            aggregate_trade=replace(
                trade.observation.aggregate_trade,
                source_event_key="binance-agg-trade:BTCEUR:8",
                source_sequence=8,
                aggregate_id=8,
                first_trade_id=13,
                last_trade_id=14,
                trade_time=later_trade_time,
                received_time=later_trade_time,
            ),
            response_received_at=later_trade_time,
        ),
    )
    depth = depth_record(
        current_generation,
        event_time=market_trade_time,
        received_time=market_trade_time,
    )
    pending = []

    class Runtime(BatchFakeRuntime):
        def __init__(self):
            super().__init__()
            self.guard = threading.Lock()
            self.interlocked = False
            self.boundaries = [
                runner_module.RuntimeOperatingBoundary(
                    sequence=1,
                    enabled=True,
                    observed_at=host_start,
                    monotonic_seconds=10.0,
                    clock_domain="test-host-operating-clock",
                )
            ]

        def projection(self):
            return SimpleNamespace(
                runtime_phase=RuntimePhase.OPERATING,
                dispatch_interlock_active=self.interlocked,
                safety_posture="FROZEN" if self.interlocked else "NORMAL",
            )

        def operating_boundary_cursor(self):
            return 1

        def operating_boundaries(self, *, after_sequence):
            return tuple(self.boundaries[after_sequence:])

        def operating_boundary_guard(self):
            from contextlib import contextmanager

            @contextmanager
            def guard():
                with self.guard:
                    yield

            return guard()

        def process_next_batch(self, *, max_items, clock):
            batch = tuple(pending[:max_items])
            del pending[:max_items]
            self.batch_sizes.append(len(batch))
            self.process_calls += len(batch)
            if self.process_calls == 1:
                monotonic[0] = 11.0
            elif self.process_calls == 3:
                monotonic[0] = 12.0
                self.interlocked = True
                self.boundaries.append(
                    runner_module.RuntimeOperatingBoundary(
                        sequence=2,
                        enabled=False,
                        observed_at=DomainTime(
                            host_start.value + timedelta(seconds=2)
                        ),
                        monotonic_seconds=12.0,
                        clock_domain="test-host-operating-clock",
                    )
                )
            return tuple(
                SimpleNamespace(
                    projection=self.projection(),
                    item=SimpleNamespace(
                        aggregate_trade_observation=(
                            record
                            if isinstance(record, BinanceAggregateTradeObservationRecord)
                            else None
                        ),
                        market_event=(
                            record.observation
                            if isinstance(record, BinanceDepthDerivedBBOObservationRecord)
                            else None
                        ),
                    ),
                )
                for record in batch
            )

        def dispatch_next(self, adapter, *, dispatched_at):
            return None

    class Ingress(BatchFakeIngress):
        def admit_batch(self, records, *, clock):
            pending.extend(records)
            return super().admit_batch(records, clock=clock)

    runtime = Runtime()
    interval = BinanceOperatingInterval(
        clock=paper_clock, monotonic=lambda: monotonic[0]
    )
    runner = BinancePublicRuntimeRunner(
        connector=FakeConnector(
            [BinanceGenerationStarted(current_generation), trade, depth, later_trade]
        ),
        ingress=Ingress(),
        runtime=runtime,
        clock=paper_clock,
        paper_adapter=PaperModeAdapter(),
        paper_market_policy=_market_policy(),
    )
    counters = BinanceTradeFreshnessCounters(coverage=PaperGridCoverage())

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=10,
        max_seconds=5,
        freshness_counters=counters,
        operating_interval=interval,
    )

    assert runtime.interlocked is True
    assert result.records_seen == 4
    assert counters.coverage.finish(counters.coverage_ended_at) == {
        "active_ms": 1000,
        "paused_ms": 0,
        "unready_ms": 1000,
    }


def test_paper_shutdown_does_not_flush_unadmitted_market_batch():
    current_generation = generation()
    stop_event = threading.Event()
    ingress = FakeIngress()

    class Connector:
        def records(self, **_):
            yield BinanceGenerationStarted(current_generation)
            yield aggregate_record(current_generation)
            stop_event.set()

    result = BinancePublicRuntimeRunner(
        connector=Connector(), ingress=ingress, runtime=FakeRuntime(),
        clock=lambda: NOW, paper_adapter=PaperModeAdapter(), paper_market_policy=_market_policy(),
    ).run(operator_start_confirmed=True, stop_event=stop_event, max_records=10, max_seconds=1)
    assert result.stop_reason == "operator_stop"
    assert result.observations_admitted == 0


def test_paper_start_confirms_before_a_later_market_row_advances_the_seed():
    current_generation = generation()
    trade = aggregate_record(current_generation)
    runtime = FakeRuntime(RuntimePhase.FROZEN_READY)
    processed_phases = []
    pending = iter((None, trade))

    def process_next(*, committed_at):
        record = next(pending, False)
        if record is False:
            return None
        processed_phases.append(runtime.phase)
        return SimpleNamespace(item=SimpleNamespace(aggregate_trade_observation=record))

    runtime.process_next = process_next
    runtime.projection = lambda: SimpleNamespace(
        runtime_phase=runtime.phase, paper_initial_risk_baseline=bool(processed_phases) or None
    )
    runtime.dispatch_next = lambda *_args, **_kwargs: None
    records = iter((trade, trade))
    runner = BinancePublicRuntimeRunner(
        connector=FakeConnector([]), ingress=FakeIngress(), runtime=runtime, clock=lambda: NOW,
        paper_adapter=PaperModeAdapter(), paper_market_policy=_market_policy(),
    )

    def confirm_start(_):
        assert len(processed_phases) == 1
        runtime.phase = RuntimePhase.OPERATING

    result = runner.run(
        operator_start_confirmed=True, stop_event=threading.Event(), max_records=10, max_seconds=1,
        records=records, initial_generation=current_generation,
        start_after_initial_baseline=confirm_start,
    )
    assert result.start_confirmed
    assert processed_phases == [RuntimePhase.FROZEN_READY, RuntimePhase.OPERATING]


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


@pytest.mark.parametrize(
    "outcome",
    [
        "no_start",
        "deadline",
        "deadline_in_batch",
        "stop",
        "freeze",
        "failure",
        "expired_before_start",
        "expired_during_start",
        "async_stop",
    ],
)
def test_operating_duration_tracks_durable_start_and_disabled_boundary(monkeypatch, outcome):
    import gridlab.runtime.binance_runner as runner_module

    class FakeClock:
        def __init__(self):
            self.seconds = 0.0
            self.timers = []

        def domain_time(self):
            return DomainTime(NOW.value + timedelta(seconds=self.seconds))

        def timer(self, seconds, callback):
            clock = self

            class Timer:
                cancelled = False

                def start(self):
                    self.due = clock.seconds + seconds
                    clock.timers.append(self)

                def cancel(self):
                    self.cancelled = True

                def fire(self):
                    self.cancelled = True
                    callback()

            return Timer()

        def advance(self, seconds):
            target = self.seconds + seconds
            while True:
                due = [
                    timer for timer in self.timers if not timer.cancelled and timer.due <= target
                ]
                if not due:
                    break
                timer = min(due, key=lambda item: item.due)
                self.seconds = timer.due
                timer.fire()
            self.seconds = target

    clock = FakeClock()
    fake_clock = clock
    monkeypatch.setattr(runner_module.threading, "Timer", clock.timer)
    interval = runner_module.BinanceOperatingInterval(
        clock=clock.domain_time, monotonic=lambda: clock.seconds
    )
    current_generation = generation()

    class Runtime(FakeRuntime):
        def __init__(self):
            super().__init__(RuntimePhase.FROZEN_READY)
            self.baseline = False
            self.interlocked = True
            self.safety_posture = "NORMAL"
            self.batches = 0
            self.boundaries = []

        def operating_boundary_cursor(self):
            return len(self.boundaries)

        def operating_boundaries(self, *, after_sequence):
            return tuple(self.boundaries[after_sequence:])

        def record_boundary(self, enabled):
            self.boundaries.append(
                runner_module.RuntimeOperatingBoundary(
                    sequence=len(self.boundaries) + 1,
                    enabled=enabled,
                    observed_at=clock.domain_time(),
                    monotonic_seconds=clock.seconds,
                )
            )

        def projection(self):
            return SimpleNamespace(
                runtime_phase=self.phase,
                dispatch_interlock_active=self.interlocked,
                safety_posture=self.safety_posture,
                paper_initial_risk_baseline=object() if self.baseline else None,
            )

        def process_next_batch(self, *, max_items, clock):
            self.batches += 1
            self.baseline = True
            if self.batches == 1 and outcome == "expired_before_start":
                fake_clock.advance(71)
            if self.batches == 2 and outcome == "deadline_in_batch":
                fake_clock.advance(8)
            if self.batches == 2 and outcome in {"stop", "freeze"}:
                self.interlocked = True
                if outcome == "freeze":
                    self.safety_posture = "FROZEN"
                self.record_boundary(False)
            return tuple(SimpleNamespace(projection=self.projection()) for _ in range(max_items))

        def dispatch_next(self, adapter, *, dispatched_at):
            return None

        def recover(self, *, recovered_at):
            if self.phase is RuntimePhase.OPERATING and not self.interlocked:
                self.interlocked = True
                self.record_boundary(False)
            clock.advance(100)
            return super().recover(recovered_at=recovered_at)

    runtime = Runtime()

    def confirm_start(_at):
        if outcome == "expired_during_start":
            clock.advance(71)
        runtime.phase = RuntimePhase.OPERATING
        runtime.interlocked = False
        runtime.record_boundary(True)

    def records():
        if outcome == "no_start":
            clock.advance(91)
            return
        clock.advance(20)
        yield from [aggregate_record(current_generation)] * 8
        if outcome in {"expired_before_start", "expired_during_start"}:
            return
        if outcome == "async_stop":

            def disable():
                runtime.interlocked = True
                runtime.record_boundary(False)

            clock.timer(3, disable).start()
            clock.advance(10)
            return
        if outcome == "deadline":
            clock.advance(10)
            return
        clock.advance(3)
        if outcome == "failure":
            raise RuntimeError("fixture failure")
        yield from [aggregate_record(current_generation)] * 8

    runner = BinancePublicRuntimeRunner(
        connector=FakeConnector([]),
        ingress=BatchFakeIngress(),
        runtime=runtime,
        clock=clock.domain_time,
        paper_adapter=PaperModeAdapter(),
    )
    options = dict(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=100,
        max_seconds=10,
        max_startup_seconds=90,
        records=iter(records()),
        initial_generation=current_generation,
        start_after_initial_baseline=confirm_start,
        operating_interval=interval,
    )
    if outcome == "failure":
        with pytest.raises(RuntimeError, match="fixture failure"):
            runner.run(**options)
    else:
        result = runner.run(**options)
        if outcome == "async_stop":
            assert interval.seconds == 3
        assert (
            result.stop_reason
            == {
                "no_start": "startup_time_budget",
                "deadline": "time_budget",
                "deadline_in_batch": "time_budget",
                "stop": "runtime_disabled",
                "freeze": "runtime_disabled",
                "expired_before_start": "startup_time_budget",
                "expired_during_start": "startup_time_budget",
                "async_stop": "runtime_disabled",
            }[outcome]
        )
    if outcome in {"no_start", "expired_before_start"}:
        assert interval.started_at is None
        assert interval.ended_at is None
        assert interval.seconds == 0
    elif outcome == "expired_during_start":
        assert interval.started_at == DomainTime(NOW.value + timedelta(seconds=91))
        assert interval.ended_at == interval.started_at
        assert interval.seconds == 0
    else:
        assert interval.started_at == DomainTime(NOW.value + timedelta(seconds=20))
        assert interval.seconds == (
            10 if outcome == "deadline" else 11 if outcome == "deadline_in_batch" else 3
        )
        assert interval.ended_at == DomainTime(
            NOW.value
            + timedelta(
                seconds=30
                if outcome == "deadline"
                else 31
                if outcome == "deadline_in_batch"
                else 23
            )
        )


@pytest.mark.parametrize("expire_during_admission", [True, False])
def test_paper_deadline_freeze_waits_for_inflight_market_batch_write(
    monkeypatch, expire_during_admission
):
    import sqlite3
    import time

    import gridlab.runtime.binance_runner as runner_module
    from gridlab.runtime.binance_runner import RuntimeOperatingBoundary

    monkeypatch.setattr(
        runner_module,
        "MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE",
        1 if expire_during_admission else 2,
    )
    timer_fired = threading.Event()
    freeze_completed = threading.Event()
    write_active = threading.Event()
    overlapping_freeze = threading.Event()
    timers = []

    class GatedTimer:
        def __init__(self, _seconds, callback):
            self._callback = callback
            self._thread = None
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            pass

        def fire(self):
            def invoke():
                timer_fired.set()
                self._callback()

            self._thread = threading.Thread(target=invoke, daemon=True)
            self._thread.start()

        def join(self, timeout=None):
            if self._thread is not None:
                self._thread.join(timeout)

    monkeypatch.setattr(runner_module.threading, "Timer", GatedTimer)
    current_generation = generation()

    class Runtime(FakeRuntime):
        def __init__(self):
            super().__init__()
            self.interlocked = False
            self.freeze_calls = 0
            self.boundaries = [
                RuntimeOperatingBoundary(
                    sequence=1,
                    enabled=True,
                    observed_at=NOW,
                    monotonic_seconds=time.monotonic(),
                    clock_domain="paper-deadline-test",
                )
            ]

        def projection(self):
            return SimpleNamespace(
                runtime_phase=self.phase,
                dispatch_interlock_active=self.interlocked,
                safety_posture="FROZEN" if self.interlocked else "NORMAL",
            )

        def operating_boundary_cursor(self):
            return len(self.boundaries)

        def operating_start_certificate(self):
            return self.boundaries[0]

        def operating_boundaries(self, *, after_sequence):
            return tuple(self.boundaries[after_sequence:])

        def freeze_operation(self, *, stopped_at):
            self.freeze_calls += 1
            if write_active.is_set():
                overlapping_freeze.set()
                raise sqlite3.OperationalError("database is locked")
            self.interlocked = True
            self.phase = RuntimePhase.FROZEN_READY
            self.boundaries.append(
                RuntimeOperatingBoundary(
                    sequence=2,
                    enabled=False,
                    observed_at=stopped_at,
                    monotonic_seconds=time.monotonic(),
                    clock_domain="paper-deadline-test",
                )
            )
            freeze_completed.set()
            return True

        def process_next_batch(self, *, max_items, clock):
            return tuple(
                SimpleNamespace(
                    projection=self.projection(),
                    item=SimpleNamespace(
                        aggregate_trade_observation=aggregate_record(current_generation),
                        market_event=None,
                    ),
                )
                for _ in range(max_items)
            )

        def dispatch_next(self, adapter, *, dispatched_at):
            return None

    class BlockingIngress(BatchFakeIngress):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def admit_batch(self, records, *, clock):
            self.calls += 1
            assert timers
            write_active.set()
            try:
                timers[0].fire()
                assert timer_fired.wait(timeout=1.0)
                # Without runner serialization the timer gets the SQLite lock
                # while this admission is still active. With it, freeze waits.
                time.sleep(0.03)
                return tuple(
                    SimpleNamespace(admitted=True, duplicate=False) for _ in records
                )
            finally:
                write_active.clear()

    class Connector:
        def records(self, **_):
            yield BinanceGenerationStarted(current_generation)
            yield aggregate_record(current_generation)
            if not expire_during_admission:
                timers[0].fire()
                assert freeze_completed.wait(timeout=1.0)

    runtime = Runtime()
    ingress = BlockingIngress()
    runner = BinancePublicRuntimeRunner(
        connector=Connector(),
        ingress=ingress,
        runtime=runtime,
        clock=lambda: NOW,
        paper_adapter=PaperModeAdapter(),
        paper_market_policy=_market_policy(),
    )

    result = runner.run(
        operator_start_confirmed=True,
        stop_event=threading.Event(),
        max_records=10,
        max_seconds=1.0,
    )

    assert ingress.calls == (1 if expire_during_admission else 0), result
    assert timer_fired.is_set()
    assert runtime.freeze_calls == 1
    assert not overlapping_freeze.is_set()
    assert result.stop_reason == "runtime_disabled"
    assert runtime.interlocked is True
