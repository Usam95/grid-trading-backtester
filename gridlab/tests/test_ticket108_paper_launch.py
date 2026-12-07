from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.values import ExactDecimal
from gridlab.canonical.candle_simulation import CandleBar
from gridlab.canonical._identity import content_identity
from gridlab.runtime.paper_capital_policy import PaperCapitalSafetyPolicy
from gridlab.runtime.paper_launch import (
    MAX_RUN_RECORDS,
    MAX_WARMUP_RECORDS,
    MAX_WARMUP_SECONDS,
    SHAKEDOWN_CAPITAL,
    SHAKEDOWN_FEE_RESERVE,
    _market_data_config,
    _market_policy,
    _await_initial_generation_and_candles,
    _close_failed_warmup_records,
    _finish_warmup_generation,
    _runtime_seed,
    _safety_source_policy,
    _startup_failure_report,
    derive_engineering_paper_shakedown_epoch,
    engineering_paper_shakedown_adaptation_policy,
    engineering_paper_shakedown_configuration,
    engineering_paper_shakedown_execution_policy,
    validate_shakedown_duration,
    _runtime_ingress_progress,
)
from gridlab.runtime.binance_public import (
    BinanceCaptureMetrics,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    BinancePublicMarketDataConfig,
    BinanceSourceTimeError,
    normalize_binance_public_message,
)
from gridlab.runtime.market_data import CaptureQuality, DepthDecision, MarketDataGeneration


UTC = timezone.utc
AT = datetime(2026, 12, 7, 12, 5, tzinfo=UTC)
GENERATION = "sha256:" + "a" * 64


def _exact(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def _venue_rules() -> VenueRuleEvidence:
    return VenueRuleEvidence(
        schema_version="venue-rules/v1",
        source=EventSource(system="binance-public", stream="exchangeInfo:test-fixture"),
        observed_at=DomainTime(AT - timedelta(seconds=1)),
        environment="production",
        tick_size=_exact("0.01", "price_increment"),
        step_size=_exact("0.00001", "quantity_increment"),
        minimum_price=_exact("0.01", "price"),
        maximum_price=None,
        minimum_quantity=_exact("0.00001", "base_quantity"),
        maximum_quantity=None,
        minimum_notional=_exact("5", "quote_quantity"),
        maximum_notional=None,
        max_open_orders=200,
        foreign_open_orders=0,
        symbol_status="TRADING",
        spot_trading_allowed=True,
        limit_maker_supported=True,
        contradictory=False,
    )


def _candles(scale: Decimal = Decimal("1")) -> tuple[CandleBar, ...]:
    values = ("99.98", "99.99", "100.00", "100.00", "100.00")
    return tuple(
        CandleBar(
            sequence=index,
            closed_at=DomainTime(AT - timedelta(minutes=5 - index)),
            open=_exact(format(Decimal(value) * scale, "f"), "price"),
            high=_exact(format(Decimal("100.10") * scale, "f"), "price"),
            low=_exact(format(Decimal("99.90") * scale, "f"), "price"),
            close=_exact(format(Decimal(value) * scale, "f"), "price"),
            volume=_exact("1", "base_quantity"),
            complete=True,
        )
        for index, value in enumerate(values, start=1)
    )


def _closed_kline_event(open_time: datetime, generation_identity: str):
    opened_at_ms = int(open_time.timestamp() * 1000)
    closed_at_ms = opened_at_ms + 59_999
    received_at = DomainTime(datetime.fromtimestamp((closed_at_ms + 1) / 1000, tz=UTC))
    raw = json.dumps(
        {
            "stream": "btcusdt@kline_1m",
            "data": {
                "e": "kline",
                "E": closed_at_ms,
                "s": "BTCUSDT",
                "k": {
                    "t": opened_at_ms,
                    "T": closed_at_ms,
                    "s": "BTCUSDT",
                    "i": "1m",
                    "o": "100.00",
                    "c": "100.00",
                    "h": "100.10",
                    "l": "99.90",
                    "v": "1.000",
                    "x": True,
                },
            },
        },
        separators=(",", ":"),
    )
    event = normalize_binance_public_message(
        raw,
        config=BinancePublicMarketDataConfig(
            symbol="BTCUSDT",
            kline_1m_enabled=True,
            max_exchange_event_age_seconds=2.0,
            max_exchange_future_skew_seconds=0.25,
        ),
        received_time=received_at,
        generation_identity=generation_identity,
    )
    assert event is not None
    return event


def _book_ticker_event(generation_identity: str):
    raw = json.dumps(
        {
            "stream": "btcusdt@bookTicker",
            "data": {
                "u": 123,
                "s": "BTCUSDT",
                "b": "99.99",
                "B": "0.01",
                "a": "100.01",
                "A": "0.01",
            },
        },
        separators=(",", ":"),
    )
    event = normalize_binance_public_message(
        raw,
        config=BinancePublicMarketDataConfig(symbol="BTCUSDT"),
        received_time=DomainTime(AT),
        generation_identity=generation_identity,
    )
    assert event is not None
    return event


def test_paper_shakedown_configuration_is_short_bounded_and_non_qualifying_by_use():
    policy = engineering_paper_shakedown_adaptation_policy()
    configuration = engineering_paper_shakedown_configuration(
        reference_price=_exact("100", "price"),
        execution_policy_identity="sha256:" + "b" * 64,
    )

    assert policy.observation_window == timedelta(minutes=5)
    assert policy.maximum_observation_age == timedelta(minutes=2)
    assert configuration.symbol == "BTCUSDT"
    assert configuration.rung_count == 3
    assert configuration.fixed_quote_principal == _exact("100", "quote_quantity")
    assert configuration.maximum_quote_capital == _exact("500", "quote_quantity")
    assert configuration.fee_reserve == _exact("25", "quote_quantity")
    assert policy.normal_width == _exact("0.025", "ratio")
    assert policy.high_volatility_width == _exact("0.03", "ratio")
    assert configuration.stop_price.decimal == 60
    assert configuration.lower_bound_limit.decimal == 65
    assert configuration.upper_bound_limit.decimal == 140


def test_initial_epoch_uses_canonical_plan_and_has_no_unfunded_bootstrap_sell():
    configuration = engineering_paper_shakedown_configuration(
        reference_price=_exact("100", "price"),
        execution_policy_identity="sha256:" + "b" * 64,
    )

    activation = derive_engineering_paper_shakedown_epoch(
        configuration=configuration,
        candles=_candles(),
        decision_time=DomainTime(AT),
        generation_identity=GENERATION,
        venue_rules=_venue_rules(),
    )

    assert activation.epoch is not None
    assert activation.lifecycle.value == "ACTIVE"
    assert activation.ladder_placement_allowed
    assert activation.epoch.configuration == configuration
    assert activation.epoch.observation.observed_count == 5
    assert activation.epoch.plan.bootstrap_obligation.gross_base_required.decimal > 0


def test_btc_scale_initial_plan_clears_exact_lot_and_fee_cycle_gates():
    configuration = engineering_paper_shakedown_configuration(
        reference_price=_exact("100000", "price"),
        execution_policy_identity="sha256:" + "b" * 64,
    )

    activation = derive_engineering_paper_shakedown_epoch(
        configuration=configuration,
        candles=_candles(Decimal("1000")),
        decision_time=DomainTime(AT),
        generation_identity=GENERATION,
        venue_rules=_venue_rules(),
    )

    assert activation.epoch is not None
    assert activation.ladder_placement_allowed
    assert activation.admission_assessment is not None
    assert activation.admission_assessment.total_quote_commitment.decimal <= Decimal("500")
    assert activation.adjacent_cycle_economics
    assert all(cycle.positive for cycle in activation.adjacent_cycle_economics)


def test_refused_plan_reports_only_failed_gate_names_and_reasons():
    configuration = engineering_paper_shakedown_configuration(
        reference_price=_exact("100", "price"),
        execution_policy_identity="sha256:" + "b" * 64,
    )
    narrow_policy = replace(
        configuration.adaptation_policy,
        normal_width=_exact("0.0002", "ratio"),
    )
    configuration = replace(configuration, adaptation_policy=narrow_policy)

    with pytest.raises(ValueError, match="adjacent_cycle_economics=") as error:
        derive_engineering_paper_shakedown_epoch(
            configuration=configuration,
            candles=_candles(),
            decision_time=DomainTime(AT),
            generation_identity=GENERATION,
            venue_rules=_venue_rules(),
        )

    assert "qualified_sideways_range" not in str(error.value)


def test_initial_epoch_accepts_the_connectors_transport_generation_identity():
    configuration = engineering_paper_shakedown_configuration(
        reference_price=_exact("100", "price"),
        execution_policy_identity="sha256:" + "b" * 64,
    )

    activation = derive_engineering_paper_shakedown_epoch(
        configuration=configuration,
        candles=_candles(),
        decision_time=DomainTime(AT),
        generation_identity="binance-spot-public:BTCUSDT:fixture-generation",
        venue_rules=_venue_rules(),
    )

    assert activation.epoch is not None


def test_startup_warmup_uses_generation_from_kline_event_record():
    generation_identity = "binance-spot-public:BTCUSDT:fixture-generation"
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://data-stream.binance.vision",
        subscriptions=("btcusdt@kline_1m",),
        source_identity=generation_identity,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(AT - timedelta(minutes=6)),
        ended_at=None,
    )
    records = [BinanceGenerationStarted(generation), _book_ticker_event(generation_identity)]
    records.extend(
        _closed_kline_event(
            datetime(2026, 12, 7, 12, minute, tzinfo=UTC),
            generation_identity,
        )
        for minute in range(0, 5)
    )

    actual_generation, candles, warmup_records_seen, ignored_non_kline_records = (
        _await_initial_generation_and_candles(
            iter(records),
            stop_event=threading.Event(),
        )
    )

    assert actual_generation == generation
    assert len(candles) == 5
    assert all(record.generation_identity == generation_identity for record in candles)
    assert warmup_records_seen == 6
    assert ignored_non_kline_records == 1


def test_startup_warmup_rejects_a_kline_from_a_different_generation():
    generation_identity = "binance-spot-public:BTCUSDT:fixture-generation"
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://data-stream.binance.vision",
        subscriptions=("btcusdt@kline_1m",),
        source_identity=generation_identity,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(AT - timedelta(minutes=6)),
        ended_at=None,
    )

    with pytest.raises(
        ValueError, match="startup source record is not bound to the initial generation"
    ):
        _await_initial_generation_and_candles(
            iter(
                (
                    BinanceGenerationStarted(generation),
                    _closed_kline_event(
                        datetime(2026, 12, 7, 12, 0, tzinfo=UTC),
                        "binance-spot-public:BTCUSDT:other-generation",
                    ),
                )
            ),
            stop_event=threading.Event(),
        )


def test_warmup_connector_is_stopped_and_closed_before_runtime_setup():
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://data-stream.binance.vision",
        subscriptions=("btcusdt@kline_1m",),
        source_identity="binance-spot-public:BTCUSDT:warmup-generation",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(AT - timedelta(minutes=6)),
        ended_at=None,
    )
    closed_generation = MarketDataGeneration(
        schema_version=generation.schema_version,
        source_name=generation.source_name,
        endpoint=generation.endpoint,
        subscriptions=generation.subscriptions,
        source_identity=generation.source_identity,
        predecessor_identity=None,
        continuity="new",
        closure_reason="STOP_REQUESTED",
        started_at=generation.started_at,
        ended_at=DomainTime(AT),
    )
    metrics = BinanceCaptureMetrics(
        observed_frames=0,
        retained_events=0,
        deduplicated_events=0,
        anomalies=0,
        source_bytes_retained=0,
        maximum_buffered_frames=0,
        maximum_buffered_bytes=0,
        maximum_queue_age_milliseconds=0,
    )
    closed = BinanceGenerationClosed(
        generation=closed_generation,
        depth_decision=DepthDecision.ACCEPT,
        quality=CaptureQuality.HEALTHY,
        metrics=metrics,
    )
    stop_event = threading.Event()

    actual, records_seen, discarded_klines, unadmitted_non_klines = _finish_warmup_generation(
        iter(
            (
                _book_ticker_event(generation.source_identity),
                _closed_kline_event(
                    datetime(2026, 12, 7, 12, 0, tzinfo=UTC),
                    generation.source_identity,
                ),
                closed,
            )
        ),
        expected_generation=generation,
        stop_event=stop_event,
    )

    assert stop_event.is_set()
    assert actual == closed
    assert records_seen == 2
    assert discarded_klines == 1
    assert unadmitted_non_klines == 1

    degraded = replace(closed, quality=CaptureQuality.DEGRADED)
    with pytest.raises(RuntimeError, match="without healthy capture quality: DEGRADED"):
        _finish_warmup_generation(
            iter((degraded,)),
            expected_generation=generation,
            stop_event=threading.Event(),
        )


def test_warmup_generation_shutdown_fails_closed_without_its_close_record():
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://data-stream.binance.vision",
        subscriptions=("btcusdt@kline_1m",),
        source_identity="binance-spot-public:BTCUSDT:warmup-generation",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(AT - timedelta(minutes=6)),
        ended_at=None,
    )
    stop_event = threading.Event()

    with pytest.raises(RuntimeError, match="did not close cleanly"):
        _finish_warmup_generation(
            iter(()),
            expected_generation=generation,
            stop_event=stop_event,
        )


def test_warmup_handoff_rejects_a_buffered_event_from_another_generation():
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://data-stream.binance.vision",
        subscriptions=("btcusdt@kline_1m",),
        source_identity="binance-spot-public:BTCUSDT:warmup-generation",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(AT - timedelta(minutes=6)),
        ended_at=None,
    )
    stop_event = threading.Event()

    with pytest.raises(ValueError, match="buffered record belongs to a different generation"):
        _finish_warmup_generation(
            iter((_book_ticker_event("binance-spot-public:BTCUSDT:other-generation"),)),
            expected_generation=generation,
            stop_event=stop_event,
        )


def test_failed_warmup_closes_connector_without_draining_more_records():
    closed = []

    def records():
        try:
            yield "buffered-event"
            raise AssertionError("failed warmup cleanup must not drain buffered records")
        finally:
            closed.append(True)

    iterator = records()
    assert next(iterator) == "buffered-event"
    stop_event = threading.Event()

    _close_failed_warmup_records(iterator, stop_event=stop_event)

    assert stop_event.is_set()
    assert closed == [True]


def test_pre_runtime_failure_report_is_nonqualifying_and_records_zero_effects():
    policy = _market_policy()
    report = _startup_failure_report(
        attempt_identity="sha256:attempt",
        started_at=DomainTime(AT),
        failed_at=DomainTime(AT + timedelta(seconds=1)),
        failure_stage="public_warmup",
        failure="AGGREGATE_RECONCILIATION_STALE: REST trade age exceeded limit",
        source_revision="a" * 40,
        source_identity="sha256:source",
        build_identity="sha256:build",
        operator_start_confirmed=True,
        market_policy=policy,
        connector_config=_market_data_config(policy),
        requested_duration_seconds=1800,
        database_path=None,
        warmup_generation=None,
        warmup_generation_close=None,
    )

    assert report["run_state"] == "STARTUP_ABORTED_BEFORE_RUNTIME"
    assert report["profile_kind"] == "ENGINEERING_PAPER"
    assert report["evidence_authority"] == "NON_QUALIFYING"
    assert report["credentials_used"] is False
    assert report["real_orders_sent"] is False
    assert report["qualification_credit"] is False
    assert report["virtual_allocation_preset"]["effects_committed"] is False
    assert report["operation"]["paper_dispatches"] == 0
    assert report["operation"]["operator_start_confirmed"] is True
    assert report["failure"].endswith("REST trade age exceeded limit")


def test_shakedown_execution_policy_leaves_canonical_order_headroom():
    policy = engineering_paper_shakedown_execution_policy()

    assert policy.max_open_orders == 20
    assert policy.initial_roles == ("BUY",)


def test_shakedown_record_caps_cover_the_bounded_warmup_and_runtime():
    assert MAX_WARMUP_SECONDS == 600
    assert MAX_WARMUP_RECORDS == 150_000
    assert MAX_RUN_RECORDS == 500_000


def test_runtime_ingress_progress_reports_durable_events_and_generation(tmp_path):
    import json
    import sqlite3

    database = tmp_path / "runtime-progress.sqlite"
    trade_time_1 = AT.isoformat().replace("+00:00", "Z")
    trade_time_2 = (AT + timedelta(seconds=2)).isoformat().replace("+00:00", "Z")

    def aggregate_payload(trade_time: str, response_time: datetime) -> str:
        return json.dumps(
            {
                "kind": "MARKET_EVENT",
                "event": {},
                "aggregate_trade_observation": {
                    "observation": {
                        "response_received_at": response_time.isoformat().replace("+00:00", "Z"),
                        "aggregate_trade": {"event_time": trade_time},
                    }
                },
            }
        )

    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE runtime_ingress ("
            "ingress_sequence INTEGER PRIMARY KEY, item_json TEXT NOT NULL, "
            "processed INTEGER NOT NULL, source_generation_identity TEXT NOT NULL, "
            "admitted_at TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE runtime_journal (ingress_sequence INTEGER, committed_at TEXT)"
        )
        connection.executemany(
            "INSERT INTO runtime_ingress VALUES (?, ?, ?, ?, ?)",
            [
                (
                    1,
                    aggregate_payload(trade_time_1, AT + timedelta(milliseconds=500)),
                    1,
                    "sha256:generation",
                    (AT + timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
                ),
                (
                    2,
                    aggregate_payload(trade_time_2, AT + timedelta(seconds=2, milliseconds=250)),
                    0,
                    "sha256:generation",
                    (AT + timedelta(seconds=3, milliseconds=500))
                    .isoformat()
                    .replace("+00:00", "Z"),
                ),
                (
                    3,
                    json.dumps({"kind": "BINANCE_SAFETY_SOURCE_EVIDENCE"}),
                    1,
                    "sha256:generation",
                    (AT + timedelta(milliseconds=200)).isoformat().replace("+00:00", "Z"),
                ),
            ],
        )
        connection.execute(
            "INSERT INTO runtime_journal VALUES (?, ?)",
            (
                1,
                (AT + timedelta(seconds=1, milliseconds=100)).isoformat().replace("+00:00", "Z"),
            ),
        )
        connection.execute(
            "INSERT INTO runtime_journal VALUES (?, ?)",
            (
                3,
                (AT + timedelta(milliseconds=300)).isoformat().replace("+00:00", "Z"),
            ),
        )

    progress = _runtime_ingress_progress(database)

    assert progress == {
        "admitted_items": 3,
        "processed_items": 2,
        "pending_items": 1,
        "market_observations_admitted": 2,
        "market_observations_processed": 1,
        "generation_identities": ["sha256:generation"],
        "aggregate_trade_freshness": {
            "event_age_at_rest_response_seconds": {
                "count": 2,
                "minimum_seconds": 0.25,
                "median_seconds": 0.375,
                "p95_seconds": 0.5,
                "maximum_seconds": 0.5,
            },
            "event_age_at_runtime_ingress_seconds": {
                "count": 2,
                "minimum_seconds": 1.0,
                "median_seconds": 1.25,
                "p95_seconds": 1.5,
                "maximum_seconds": 1.5,
            },
            "event_age_at_journal_commit_seconds": {
                "count": 1,
                "minimum_seconds": 1.1,
                "median_seconds": 1.1,
                "p95_seconds": 1.1,
                "maximum_seconds": 1.1,
            },
        },
    }


def test_live_freshness_policies_share_the_validated_clock_skew_bound():
    market_policy = _market_policy()
    clock_policy = _safety_source_policy()

    assert market_policy.max_exchange_future_skew_seconds == 1.5
    assert market_policy.max_rest_latest_trade_age_seconds == 3.0
    assert market_policy.max_last_reconciled_aggregate_age_seconds == 3.0
    assert clock_policy.max_clock_skew == timedelta(milliseconds=1500)
    assert (
        market_policy.max_exchange_future_skew_seconds
        == clock_policy.max_clock_skew.total_seconds()
    )
    connector_config = _market_data_config(market_policy)
    assert (
        connector_config.max_exchange_future_skew_seconds
        == market_policy.max_exchange_future_skew_seconds
    )
    assert connector_config.depth_snapshot_limit == 1000
    assert connector_config.raw_trade_stream_enabled is False
    assert "btcusdt@trade" not in connector_config.stream_names
    assert "btcusdt@aggTrade" in connector_config.stream_names
    assert "btcusdt@depth@100ms" in connector_config.stream_names
    assert "btcusdt@kline_1m" in connector_config.stream_names
    assert connector_config.max_buffered_frames == 8192
    assert connector_config.max_buffered_bytes == 2 * 1024 * 1024
    assert connector_config.max_snapshot_bytes == 2 * 1024 * 1024


def test_engineering_paper_normalizer_accepts_depth_event_inside_clock_skew_bound():
    received_at = DomainTime(AT)
    config = _market_data_config(_market_policy())

    def normalize_depth_event(future_skew_milliseconds: int):
        event_time = AT + timedelta(milliseconds=future_skew_milliseconds)
        raw = json.dumps(
            {
                "stream": "btcusdt@depth@100ms",
                "data": {
                    "e": "depthUpdate",
                    "E": int(event_time.timestamp() * 1000),
                    "s": "BTCUSDT",
                    "U": 100,
                    "u": 103,
                    "b": [["90000.00", "0.01"]],
                    "a": [["90001.00", "0.02"]],
                },
            },
            separators=(",", ":"),
        )
        return normalize_binance_public_message(
            raw,
            config=config,
            received_time=received_at,
            generation_identity=GENERATION,
        )

    observed_event = normalize_depth_event(751)
    maximum_skew_event = normalize_depth_event(1500)

    assert observed_event is not None
    assert observed_event.exchange_event_time_ms == int(
        (AT + timedelta(milliseconds=751)).timestamp() * 1000
    )
    assert maximum_skew_event is not None
    with pytest.raises(BinanceSourceTimeError, match="ahead of receive time") as error:
        normalize_depth_event(1501)
    assert error.value.kind == "FUTURE_EXCHANGE_TIME"


def test_seed_starts_frozen_until_source_bound_paper_evidence_is_persisted():
    execution_policy = engineering_paper_shakedown_execution_policy()
    configuration = engineering_paper_shakedown_configuration(
        reference_price=_exact("100", "price"),
        execution_policy_identity=execution_policy.identity,
    )
    activation = derive_engineering_paper_shakedown_epoch(
        configuration=configuration,
        candles=_candles(),
        decision_time=DomainTime(AT),
        generation_identity=GENERATION,
        venue_rules=_venue_rules(),
    )
    assert activation.epoch is not None
    run_id = content_identity("ticket108-launch-seed-test/v1", {})
    source_identity = content_identity("ticket108-launch-allocation-test/v1", {})
    capital_policy = PaperCapitalSafetyPolicy(
        run_id=run_id,
        allocation_id=content_identity("ticket108-launch-allocation/v1", {}),
        epoch_id=activation.epoch.epoch_id,
        base_asset="BTC",
        quote_asset="USDT",
        source_commitment_identity=source_identity,
        source_commitment_value=SHAKEDOWN_CAPITAL,
        capital_envelope=SHAKEDOWN_CAPITAL,
        fee_reserve=SHAKEDOWN_FEE_RESERVE,
        projected_obligation_fees=_exact("1", "quote_quantity"),
        projected_terminal_fees=_exact("1", "quote_quantity"),
        proposed_maximum_inventory=activation.epoch.plan.maximum_planned_inventory,
        maximum_planned_inventory=activation.epoch.plan.maximum_planned_inventory,
        simulator_policy_identity=execution_policy.identity,
        local_simulator_max_order_count=execution_policy.max_open_orders,
    )

    seed = _runtime_seed(
        run_id=run_id,
        epoch=activation.epoch,
        venue_rules=_venue_rules(),
        decision_time=DomainTime(AT),
        execution_policy=execution_policy,
        capital_policy=capital_policy,
    )

    assert seed.safety.posture.value == "FROZEN"
    assert all(item.condition.value == "MISSING" for item in seed.safety.freshness)


@pytest.mark.parametrize("duration", [0, -1, 1801, 1.5, True])
def test_shakedown_duration_rejects_unbounded_or_non_integer_values(duration):
    with pytest.raises(ValueError):
        validate_shakedown_duration(duration)


@pytest.mark.parametrize("duration", [60, 900, 1800])
def test_shakedown_duration_accepts_only_bounded_operator_runs(duration):
    assert validate_shakedown_duration(duration) == duration
