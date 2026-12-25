from __future__ import annotations

import json
import hashlib
import threading
import urllib.error
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import pytest

from gridlab.runtime import paper_launch
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.plan import VenueRuleEvidence
from gridlab.canonical.values import ExactDecimal
from gridlab.canonical.candle_simulation import CandleBar
from gridlab.canonical._identity import content_identity
from gridlab.runtime.paper_capital_policy import PaperCapitalSafetyPolicy
from gridlab.runtime.paper_launch import (
    MAX_LIVE_KLINE_HANDOFF_SECONDS,
    MAX_RUN_RECORDS,
    MAX_SOURCE_RECORDS,
    SHAKEDOWN_CAPITAL,
    SHAKEDOWN_FEE_RESERVE,
    _market_data_config,
    _market_policy,
    _certified_duration_met,
    _await_live_kline_handoff,
    _parse_initial_kline_history,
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
    BINANCE_PUBLIC_REST_ENDPOINT,
    BinanceHttpResponse,
    BinanceGenerationStarted,
    BinancePublicMarketDataConfig,
    BinancePublicProtocolError,
    BinancePublicTransportError,
    BinanceSourceTimeError,
    _FrameBuffer,
    _FrameQueueError,
    _ReceivedFrame,
    normalize_binance_public_message,
)
from gridlab.runtime.binance_safety_source import BinanceServerTimeEvidenceV1
from gridlab.runtime.market_data import MarketDataGeneration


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


def test_paper_trade_polling_fits_its_weight_budget_with_bounded_commit_grace():
    from gridlab.runtime.binance_public import BINANCE_AGGREGATE_TRADES_REQUEST_WEIGHT

    policy = paper_launch._market_policy()
    assert policy.max_aggregate_event_age_seconds == 10
    assert policy.max_last_reconciled_aggregate_age_seconds == 10
    assert policy.max_depth_event_age_seconds == 5
    assert policy.max_depth_receive_age_seconds == 5
    assert policy.max_rest_latest_trade_age_seconds == 5
    assert policy.rest_poll_interval_seconds == 0.25
    assert (
        60 / policy.rest_poll_interval_seconds * BINANCE_AGGREGATE_TRADES_REQUEST_WEIGHT
        == policy.rest_weight_budget_per_minute == 960
    )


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
    assert configuration.fixed_quote_principal == _exact("20", "quote_quantity")
    assert configuration.maximum_quote_capital == _exact("500", "quote_quantity")
    assert configuration.fee_reserve == _exact("25", "quote_quantity")
    assert policy.normal_width == _exact("0.065", "ratio")
    assert policy.high_volatility_width == _exact("0.08", "ratio")
    assert configuration.stop_price.decimal == 60
    assert configuration.lower_bound_limit.decimal == 65
    assert configuration.upper_bound_limit.decimal == 140


def test_shakedown_preset_passes_canonical_capital_and_buy_principal_checks():
    from test_safety_posture import capital, evaluate_paper_safety

    configuration = engineering_paper_shakedown_configuration(
        reference_price=_exact("45000", "price"),
        execution_policy_identity="sha256:" + "b" * 64,
    )
    safety = evaluate_paper_safety(
        capital=replace(
            capital(),
            capital_envelope=configuration.maximum_quote_capital,
            committed_principal=paper_launch.SHAKEDOWN_QUOTE_ALLOCATION,
            fee_reserve=configuration.fee_reserve,
            exposure_increasing_buy_principals=(configuration.fixed_quote_principal,),
        )
    )
    assert safety.paper_placement_allowed, safety.paper_reason_codes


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


def _binance_server_time_evidence(server_time: datetime) -> BinanceServerTimeEvidenceV1:
    started_at = DomainTime(server_time - timedelta(seconds=1))
    received_at = DomainTime(server_time - timedelta(milliseconds=800))
    server_time_domain = DomainTime(server_time)
    raw_payload = json.dumps(
        {"serverTime": int(server_time.timestamp() * 1000)}, separators=(",", ":")
    ).encode("utf-8")
    return BinanceServerTimeEvidenceV1(
        policy_identity=_safety_source_policy().identity,
        endpoint="https://api.binance.com/api/v3/time",
        request_started_at=started_at,
        received_at=received_at,
        server_time=server_time_domain,
        raw_payload=raw_payload,
        payload_sha256=hashlib.sha256(raw_payload).hexdigest(),
    )


def _rest_kline_row(open_time: datetime) -> list[object]:
    open_time_ms = int(open_time.timestamp() * 1000)
    return [
        open_time_ms,
        "100.0100",
        "100.0200",
        "99.9900",
        "100.0000",
        "0.2500",
        open_time_ms + 59_999,
        "25.0000",
        1,
        "0.1250",
        "12.5000",
        "0",
    ]


def _history_response(rows: list[list[object]], *, server_time: datetime = AT):
    server_evidence = _binance_server_time_evidence(server_time)
    request_started = DomainTime(server_time + timedelta(milliseconds=100))
    response_received = DomainTime(server_time + timedelta(milliseconds=250))
    response_payload = json.dumps(rows, separators=(",", ":")).encode("utf-8")
    return _parse_initial_kline_history(
        response=BinanceHttpResponse(200, {}, response_payload),
        symbol="BTCUSDT",
        request_started_at=request_started,
        response_received_at=response_received,
        request_duration_seconds=0.15,
        server_time_evidence=server_evidence,
        adaptation_policy=engineering_paper_shakedown_adaptation_policy(),
        safety_policy=_safety_source_policy(),
        maximum_response_seconds=3.0,
    )


def test_rest_initial_history_uses_exact_recent_closed_candles():
    rows = [_rest_kline_row(AT - timedelta(minutes=5 - minute)) for minute in range(6)]

    history = _history_response(rows)

    assert history.endpoint == f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/klines"
    assert history.source_identity.startswith("sha256:")
    assert len(history.candles) == 5
    assert history.candles[-1].open_time_ms == int((AT - timedelta(minutes=1)).timestamp() * 1000)
    assert history.candles[-1].close == "100.0000"
    assert (
        history.row_payload_sha256[-1]
        == hashlib.sha256(history.row_payloads[-1].encode("utf-8")).hexdigest()
    )


@pytest.mark.parametrize("outcome", ["closed_candles", "wrong_route", "throttled", "offline"])
def test_paper_history_fetch_keeps_the_public_data_boundary(monkeypatch, outcome):
    row_bytes = json.dumps([
        _rest_kline_row(AT - timedelta(minutes=5 - minute)) for minute in range(6)
    ]).encode()
    server_evidence = _binance_server_time_evidence(AT)
    collector = paper_launch.BinanceSafetySourceCollector(
        transport=paper_launch.UrllibBinanceSafetyRestTransport(),
        policy=_safety_source_policy(),
    )
    monkeypatch.setattr(collector, "collect_server_time", lambda: server_evidence)
    monkeypatch.setattr(
        paper_launch, "_utc_now", lambda: DomainTime(AT + timedelta(milliseconds=250))
    )

    class FixtureResponse(BytesIO):
        status = 200

        def geturl(self):
            return self.url

    class FixtureOpener:
        def open(self, request, *, timeout):
            assert request.get_method() == "GET"
            assert request.full_url.startswith(f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/klines?")
            assert "symbol=BTCUSDT" in request.full_url
            assert "interval=1m" in request.full_url
            assert timeout == 3
            if outcome == "throttled":
                raise urllib.error.HTTPError(request.full_url, 429, "limited", {}, None)
            if outcome == "offline":
                raise urllib.error.URLError("fixture offline")
            response = FixtureResponse(row_bytes)
            response.url = (
                "https://example.invalid" if outcome == "wrong_route" else request.full_url
            )
            return response

    monkeypatch.setattr(paper_launch.urllib.request, "build_opener", lambda *_: FixtureOpener())
    arguments = dict(
        symbol="BTCUSDT",
        safety_collector=collector,
        adaptation_policy=engineering_paper_shakedown_adaptation_policy(),
        maximum_response_seconds=3.0,
    )
    if outcome == "closed_candles":
        history = paper_launch._fetch_initial_kline_history(**arguments)
        assert len(history.candles) == 5
        assert history.response_payload_sha256 == hashlib.sha256(row_bytes).hexdigest()
    else:
        with pytest.raises(BinancePublicTransportError) as refused:
            paper_launch._fetch_initial_kline_history(**arguments)
        if outcome == "throttled":
            assert refused.value.status_code == 429


def test_paper_cli_requires_confirmation_and_preserves_early_failure_evidence(
    tmp_path, monkeypatch, capsys
):
    assert paper_launch.main(["--duration-seconds", "60"]) == 1
    assert "explicitly start local Paper" in capsys.readouterr().err
    monkeypatch.setattr(paper_launch, "_repository_root", lambda _: tmp_path)
    monkeypatch.setattr(paper_launch, "_reproducible_revision", lambda _: "a" * 40)

    def unavailable(**_):
        raise BinancePublicTransportError("fixture public source unavailable")

    monkeypatch.setattr(
        paper_launch, "BinanceSafetySourceCollector",
        lambda **_: SimpleNamespace(collect_exchange_info=unavailable),
    )
    assert paper_launch.main(["--confirm-start", "--duration-seconds", "60"]) == 1
    assert "startup evidence saved" in capsys.readouterr().err
    report, = tmp_path.glob("analysis-reports/engineering-paper/reports/*startup-*.json")
    evidence = json.loads(report.read_text(encoding="utf-8"))
    assert evidence["run_state"] == "STARTUP_ABORTED_BEFORE_RUNTIME"
    assert evidence["evidence_authority"] == "NON_QUALIFYING"
    assert not list(tmp_path.rglob("*.sqlite3"))


@pytest.mark.parametrize(
    ("input_kind", "reason"),
    [
        ("invalid_json", "not valid UTF-8 JSON"),
        ("too_few_rows", "too few initial Kline rows"),
        ("wrong_row_shape", "invalid shape"),
        ("duplicate_row", "unordered or malformed"),
        ("slow_response", "exceeded its deadline"),
        ("stale_clock", "server-time evidence is stale"),
        ("oversized_payload", "exceeded its byte limit"),
        ("incomplete_candles", "fewer than five closed candles"),
    ],
)
def test_paper_history_refuses_unusable_source_evidence(input_kind, reason):
    rows = [_rest_kline_row(AT - timedelta(minutes=5 - minute)) for minute in range(6)]
    if input_kind == "too_few_rows":
        rows.pop()
        rows.pop()
    if input_kind == "wrong_row_shape":
        rows[0].pop()
    if input_kind == "duplicate_row":
        rows[1] = rows[0]
    if input_kind == "incomplete_candles":
        rows = [_rest_kline_row(AT + timedelta(minutes=minute)) for minute in range(5)]
    body = b"invalid json" if input_kind == "invalid_json" else json.dumps(rows).encode()
    if input_kind == "oversized_payload":
        body = b" " * (paper_launch.MAX_INITIAL_KLINE_RESPONSE_BYTES + 1)
    clock = AT - timedelta(minutes=10) if input_kind == "stale_clock" else AT
    with pytest.raises(BinancePublicProtocolError, match=reason):
        _parse_initial_kline_history(
            response=BinanceHttpResponse(200, {}, body),
            symbol="BTCUSDT",
            request_started_at=DomainTime(AT),
            response_received_at=DomainTime(AT + timedelta(milliseconds=250)),
            request_duration_seconds=4.0 if input_kind == "slow_response" else 0.25,
            server_time_evidence=_binance_server_time_evidence(clock),
            adaptation_policy=engineering_paper_shakedown_adaptation_policy(),
            safety_policy=_safety_source_policy(),
            maximum_response_seconds=3.0,
        )


@pytest.mark.parametrize(
    ("changes", "error", "reason"),
    [
        ({"safety_collector": None}, TypeError, "validated Binance server-time"),
        ({"adaptation_policy": None}, TypeError, "canonical adaptation policy"),
        ({"maximum_response_seconds": 0.0}, ValueError, "deadline must be positive"),
        ({"symbol": "ETHUSDT"}, ValueError, "fixed Paper preset"),
    ],
)
def test_paper_history_refuses_unbound_requests_before_public_io(
    monkeypatch, changes, error, reason
):
    collector = paper_launch.BinanceSafetySourceCollector(
        transport=paper_launch.UrllibBinanceSafetyRestTransport(),
        policy=_safety_source_policy(),
    )

    def network_forbidden():
        pytest.fail("unbound source request reached public IO")

    monkeypatch.setattr(collector, "collect_server_time", network_forbidden)
    arguments = dict(
        symbol="BTCUSDT",
        safety_collector=collector,
        adaptation_policy=engineering_paper_shakedown_adaptation_policy(),
        maximum_response_seconds=3.0,
    )
    with pytest.raises(error, match=reason):
        paper_launch._fetch_initial_kline_history(**(arguments | changes))


@pytest.mark.parametrize(
    ("revision", "status", "reason"),
    [
        ("a" * 40, "", None),
        ("a" * 40, " M gridlab/source.py", "requires a clean committed source"),
        ("not-a-revision", "", "could not establish the committed source revision"),
    ],
)
def test_paper_launch_reproducibility_gate_checks_revision_and_worktree(
    tmp_path, monkeypatch, revision, status, reason
):
    outputs = iter((revision, status))

    def git(command, **options):
        assert command[:3] == ["git", "-C", str(tmp_path)]
        assert options == {"check": True, "capture_output": True, "text": True}
        return SimpleNamespace(stdout=next(outputs) + "\n")

    monkeypatch.setattr(paper_launch.subprocess, "run", git)
    if reason is None:
        assert paper_launch._reproducible_revision(tmp_path) == revision
    else:
        with pytest.raises(RuntimeError, match=reason):
            paper_launch._reproducible_revision(tmp_path)


@pytest.mark.parametrize("handoff_available", [False, True])
def test_paper_launch_without_a_safety_baseline_persists_unqualified_evidence(
    tmp_path, monkeypatch, handoff_available
):
    history = _history_response(
        [_rest_kline_row(AT - timedelta(minutes=5 - minute)) for minute in range(6)]
    )
    exchange_info = SimpleNamespace(symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT")

    class FixtureSafetyCollector(paper_launch.BinanceSafetySourceCollector):
        def collect_exchange_info(self, *, symbol):
            assert symbol == "BTCUSDT"
            return exchange_info

        def collect_server_time(self):
            raise BinancePublicProtocolError("fixture has no current server-time evidence")

    class FixtureConnector:
        def __init__(
            self,
            _config,
            *,
            generation_identity_factory,
            wall_clock,
            aggregate_trade_rest_transport,
            diagnostic_observer,
        ):
            self.generation_identity = generation_identity_factory()
            assert wall_clock() == DomainTime(AT)
            assert callable(diagnostic_observer)
            assert isinstance(
                aggregate_trade_rest_transport,
                paper_launch.PersistentBinancePublicAggregateTradesRestTransport,
            )

        def records(self, *, stop_event, max_reconnects):
            assert not stop_event.is_set() and max_reconnects == 0
            if handoff_available:
                yield BinanceGenerationStarted(_live_generation(self.generation_identity))
                yield _closed_kline_event(AT, self.generation_identity)

    monkeypatch.setattr(paper_launch, "_reproducible_revision", lambda _root: "a" * 40)
    monkeypatch.setattr(paper_launch, "_utc_now", lambda: DomainTime(AT))
    from gridlab.runtime.paper_clock import PaperClock

    monkeypatch.setattr(
        paper_launch, "calibrate_paper_clock",
        lambda _: PaperClock(DomainTime(AT), 0, timedelta(0), timedelta(0), (), lambda: 0),
    )
    monkeypatch.setattr(
        paper_launch,
        "BinanceSafetySourceCollector",
        FixtureSafetyCollector,
    )
    monkeypatch.setattr(paper_launch, "_fetch_initial_kline_history", lambda **_: history)
    monkeypatch.setattr(
        paper_launch, "production_venue_rules_from_exchange_info", lambda _: _venue_rules()
    )
    monkeypatch.setattr(paper_launch, "BinancePublicMarketDataConnector", FixtureConnector)

    with pytest.raises(RuntimeError, match="Paper runner failed"):
        paper_launch.launch_local_engineering_paper(
            duration_seconds=60, confirm_start=True, repository_root=tmp_path
        )

    report, = tmp_path.glob("analysis-reports/engineering-paper/reports/*shakedown-*.json")
    evidence = json.loads(report.read_text(encoding="utf-8"))
    assert evidence["run_state"] != "BOUNDED_PAPER_RUN_COMPLETED"
    assert evidence["depth_recovery_diagnostics"] == []
    assert evidence["market"]["live_kline_handoff"]["gap_free"] is handoff_available
    assert evidence["evidence_authority"] == "NON_QUALIFYING"
    assert evidence["persistence"]["managed_orders"] == 0
    assert evidence["persistence"]["fills"] == 0


@pytest.mark.parametrize(
    ("offset_ms", "expected_minutes_before"),
    [(-1, 2), (0, 1), (1, 1)],
)
def test_rest_initial_history_selects_latest_closed_minute_at_boundary(
    offset_ms, expected_minutes_before
):
    rows = [_rest_kline_row(AT - timedelta(minutes=6 - minute)) for minute in range(7)]

    history = _history_response(rows, server_time=AT + timedelta(milliseconds=offset_ms))

    assert history.candles[-1].open_time_ms == int(
        (AT - timedelta(minutes=expected_minutes_before)).timestamp() * 1000
    )


def test_rest_initial_history_rejects_a_gap_in_the_selected_closed_candles():
    row_minutes = (0, 1, 3, 4, 5, 6)
    rows = [_rest_kline_row(AT - timedelta(minutes=5 - minute)) for minute in row_minutes]

    with pytest.raises(BinancePublicProtocolError, match="contains a gap"):
        _history_response(rows, server_time=AT + timedelta(minutes=2))


def test_rest_initial_history_rejects_stale_closed_candles():
    rows = [_rest_kline_row(AT - timedelta(minutes=5 - minute)) for minute in range(6)]

    with pytest.raises(BinancePublicProtocolError, match="exceeds adaptation freshness"):
        _history_response(rows, server_time=AT + timedelta(minutes=10))


def _live_generation(generation_identity: str) -> MarketDataGeneration:
    return MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://data-stream.binance.vision",
        subscriptions=("btcusdt@bookTicker", "btcusdt@depth@100ms", "btcusdt@kline_1m"),
        source_identity=generation_identity,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(AT - timedelta(minutes=1)),
        ended_at=None,
    )


def test_live_handoff_requires_and_returns_the_next_contiguous_kline():
    generation_identity = "binance-spot-public:BTCUSDT:active-fixture"
    generation = _live_generation(generation_identity)
    next_open = AT
    first_kline = _closed_kline_event(next_open, generation_identity)

    actual_generation, actual_kline, remaining, skipped, _elapsed = _await_live_kline_handoff(
        iter(
            (
                BinanceGenerationStarted(generation),
                _book_ticker_event(generation_identity),
                first_kline,
            )
        ),
        expected_generation_identity=generation_identity,
        expected_sequence=int(next_open.timestamp() * 1000),
        stop_event=threading.Event(),
    )

    assert actual_generation == generation
    assert actual_kline == first_kline
    assert skipped == 1
    with pytest.raises(StopIteration):
        next(remaining)


def test_live_handoff_fails_closed_when_the_first_kline_skips_a_minute():
    generation_identity = "binance-spot-public:BTCUSDT:active-fixture"
    generation = _live_generation(generation_identity)

    with pytest.raises(ValueError, match="sequence is not contiguous"):
        _await_live_kline_handoff(
            iter(
                (
                    BinanceGenerationStarted(generation),
                    _closed_kline_event(AT + timedelta(minutes=1), generation_identity),
                )
            ),
            expected_generation_identity=generation_identity,
            expected_sequence=int(AT.timestamp() * 1000),
            stop_event=threading.Event(),
        )


def test_live_handoff_backfills_only_a_bounded_missed_interval_through_the_callback():
    generation_identity = "binance-spot-public:BTCUSDT:active-fixture"
    generation = _live_generation(generation_identity)
    expected = int(AT.timestamp() * 1000)
    calls: list[tuple[int, int]] = []

    def records():
        return iter(
            (
                BinanceGenerationStarted(generation),
                _closed_kline_event(AT + timedelta(minutes=1), generation_identity),
            )
        )

    _generation, kline, _remaining, _skipped, _elapsed = _await_live_kline_handoff(
        records(),
        expected_generation_identity=generation_identity,
        expected_sequence=expected,
        stop_event=threading.Event(),
        backfill=lambda first, observed: calls.append((first, observed)),
    )
    assert calls == [(expected, expected + 60_000)]
    assert kline.closed_kline.source_sequence == expected + 60_000

    with pytest.raises(ValueError, match="sequence is not contiguous"):
        _await_live_kline_handoff(
            records(),
            expected_generation_identity=generation_identity,
            expected_sequence=expected + 120_000,  # live candle precedes the REST history
            stop_event=threading.Event(),
            backfill=lambda first, observed: calls.append((first, observed)),
        )
    assert len(calls) == 1


def test_pre_runtime_failure_report_is_nonqualifying_and_records_zero_effects():
    policy = _market_policy()
    report = _startup_failure_report(
        attempt_identity="sha256:attempt",
        started_at=DomainTime(AT),
        failed_at=DomainTime(AT + timedelta(seconds=1)),
        failure_stage="public_rest_kline_history",
        failure="AGGREGATE_RECONCILIATION_STALE: REST trade age exceeded limit",
        source_revision="a" * 40,
        source_identity="sha256:source",
        build_identity="sha256:build",
        operator_start_confirmed=True,
        market_policy=policy,
        connector_config=_market_data_config(policy),
        requested_duration_seconds=1800,
        database_path=None,
        initial_candle_history=None,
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


@pytest.mark.parametrize(
    ("seconds", "certified", "expected"),
    [
        (None, False, False),
        (1800.0, False, False),
        (1799.999, True, False),
        (1800.0, True, True),
        (float("inf"), True, False),
    ],
)
def test_30_minute_duration_requires_a_finite_certified_lower_bound(seconds, certified, expected):
    assert _certified_duration_met(seconds, certified=certified, minimum_seconds=1800) is expected


def test_shakedown_execution_policy_leaves_canonical_order_headroom():
    policy = engineering_paper_shakedown_execution_policy()

    assert policy.max_open_orders == 20
    assert policy.initial_roles == ("BUY",)


def test_shakedown_caps_bound_live_handoff_and_runtime_records():
    assert MAX_LIVE_KLINE_HANDOFF_SECONDS == 90
    assert MAX_RUN_RECORDS == 500_000
    assert MAX_SOURCE_RECORDS == 1_000_000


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


def test_paper_generation_drains_a_bounded_burst_before_reconciliation():
    from types import SimpleNamespace

    from gridlab.runtime.binance_public import BinancePublicMarketDataConnector

    records = tuple(object() for _ in range(16))
    connector = SimpleNamespace(
        config=_market_data_config(_market_policy()),
        _records_one_generation=lambda **kwargs: iter(records),
    )
    worker = BinancePublicMarketDataConnector._new_generation_worker(
        connector, predecessor=None, stop_event=None, incoming_continuity="gap", arm_rotation=True
    )
    try:
        assert worker.done.wait(1)
        assert worker.mailbox.full()
        assert tuple(worker.receive(timeout=1) for _ in records) == records
    finally:
        worker.abandon()
        worker.join(timeout=1)
        worker.ensure_stopped()


def test_live_freshness_policies_share_the_validated_clock_skew_bound():
    market_policy = _market_policy()
    clock_policy = _safety_source_policy()

    assert market_policy.max_exchange_future_skew_seconds == 1.5
    assert market_policy.max_aggregate_event_age_seconds == 10.0
    assert market_policy.max_rest_latest_trade_age_seconds == 5.0
    assert market_policy.max_last_reconciled_aggregate_age_seconds == 10.0
    assert market_policy.max_depth_event_age_seconds == 5.0
    assert market_policy.max_depth_receive_age_seconds == 5.0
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


def test_engineering_paper_frame_queue_absorbs_a_burst_within_its_memory_bound():
    config = _market_data_config(_market_policy())
    buffer = _FrameBuffer(
        max_frames=config.max_buffered_frames,
        max_bytes=config.max_buffered_bytes,
        max_message_bytes=config.max_message_bytes,
    )

    for arrival_order in range(1, config.max_buffered_frames + 1):
        raw = f'{{"frame":{arrival_order}}}'
        encoded = raw.encode("utf-8")
        assert buffer.append(
            _ReceivedFrame(
                raw_message=raw,
                received_time=DomainTime(AT),
                received_monotonic=float(arrival_order),
                arrival_order=arrival_order,
                byte_count=len(encoded),
                payload_sha256=hashlib.sha256(encoded).hexdigest(),
            )
        )

    observed, peak_frames, peak_bytes, queued_bytes, queued_frames = buffer.stats()
    assert observed == config.max_buffered_frames
    assert peak_frames == queued_frames == config.max_buffered_frames
    assert peak_bytes == queued_bytes < config.max_buffered_bytes

    raw = '{"frame":overflow}'
    encoded = raw.encode("utf-8")
    assert not buffer.append(
        _ReceivedFrame(
            raw_message=raw,
            received_time=DomainTime(AT),
            received_monotonic=float(config.max_buffered_frames + 1),
            arrival_order=config.max_buffered_frames + 1,
            byte_count=len(encoded),
            payload_sha256=hashlib.sha256(encoded).hexdigest(),
        )
    )
    with pytest.raises(_FrameQueueError) as overflow:
        buffer.snapshot()
    assert overflow.value.failure.kind == "BACKPRESSURE_OVERFLOW"
    assert f"{config.max_buffered_frames}-frame" in overflow.value.failure.detail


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
