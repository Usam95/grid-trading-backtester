import json
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import testnet_application as app, testnet_rules, testnet_user_stream
from gridlab.runtime.binance_public import (
    BinanceGenerationStarted,
    normalize_binance_public_message,
)
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.testnet_private_api import TestnetRestEvidence as RestEvidence
from gridlab.runtime.testnet_readiness import (
    TestnetReadinessDeadline as ReadinessDeadline,
    TestnetReadinessTrace as ReadinessTrace,
)
from test_ticket164_testnet_application import _FIRST_OPEN_MS, _RecordedKlineTransport, _kline


def test_readiness_retains_failed_clock_evidence_after_successful_recheck():
    ticks = [1.0]
    trace = ReadinessTrace(monotonic=lambda: ticks[0], startup_seconds=10)
    trace.observe_clock({
        "reason": "corrected_clock_offset_exceeds_500ms",
        "corrected_residual_ms": "-25",
        "validation_uncertainty_ms": "484",
        "validation_round_trip_ms": "547",
    })
    ticks[0] += 0.9
    trace.observe_clock({
        "reason": None,
        "corrected_residual_ms": "3",
        "validation_uncertainty_ms": "422",
        "validation_round_trip_ms": "420",
    })

    report = trace.report()
    assert report["clock_validation_counts"] == {
        "corrected_clock_offset_exceeds_500ms": 1, "healthy": 1,
    }
    assert report["clock_observations"][0]["effective_bound_ms"] == 509
    assert report["clock_observations"][0]["phase"] == "startup"
    assert report["clock_observations"][0]["exact_measurements"]["effective_bound_ms"] == "509"
    assert report["clock_historical_bound_comparison"]["startup"]["exceedances"] == {
        "500": 1, "600": 0, "750": 0,
    }
    assert report["clock_distributions"]["validation_round_trip_ms"] == {
        "count": 2, "min": 420, "p50": 420, "p95": 547, "max": 547,
    }


def test_readiness_trace_binds_deadline_and_measures_elapsed_intervals():
    ticks = [1.0]
    trace = ReadinessTrace(monotonic=lambda: ticks[0], startup_seconds=10)
    trace.sample(("bbo_pending",), {})
    ticks[0] = 3.0
    trace.begin_observation(5)
    trace.sample((), {})
    ticks[0] = 6.0
    trace.sample(("clock_uncertain",), {})
    ticks[0] = 7.0
    trace.sample((), {})
    with pytest.raises(ReadinessDeadline):
        with trace.stage("slow_read", kind="rest"):
            ticks[0] = 9.0
    trace.observe_read({
        "path": "/api/v3/account?signature=do-not-retain", "attempt": 2,
        "status_category": "2xx", "duration_seconds": 0.3, "backoff_seconds": 0.2,
    })
    report = trace.report()
    assert report["failed_stage"] == "slow_read"
    assert report["startup_ms"] == 2000
    assert report["readiness"]["ready_percent"] == 50
    assert report["readiness"]["longest_ready_ms"] == 3000
    assert report["readiness"]["interruptions_by_reason"] == {"clock_uncertain": 1}
    assert report["safe_get_by_endpoint"]["/api/v3/account"]["backoff_ms"] == 200
    assert "signature" not in json.dumps(report)
    trace.finish_sampling()
    report = trace.report()
    assert report["readiness"]["post_sync_observation_ms"] == 5000
    assert report["readiness"]["post_sync_ready_percent"] == 80
    assert report["readiness"]["completed_recovery_ms"] == [1000]


def test_market_gap_histogram_records_streams_independently():
    ticks = [1.0]
    trace = ReadinessTrace(monotonic=lambda: ticks[0], startup_seconds=10)
    for tick, label in ((1.0, "bookTicker"), (2.0, "depth"), (7.5, "bookTicker")):
        ticks[0] = tick
        trace.observe_market({"event": "raw_frame_received", "stream": label})
    market = trace.report()["market"]
    assert market["frames_by_stream"] == {"bookTicker": 2, "depth": 1}
    assert market["interarrival_by_stream"]["bookTicker"]["max_ms"] == 6500


def test_preview_preserves_stage_evidence_when_initial_reads_exhaust_shared_budget(tmp_path, monkeypatch):
    ticks = [1.0]
    trace = ReadinessTrace(monotonic=lambda: ticks[0], startup_seconds=10)
    instant = datetime(2026, 12, 10, tzinfo=timezone.utc)
    clock = lambda: DomainTime(instant + timedelta(seconds=ticks[0]))
    monkeypatch.setenv("GRIDLAB_TESTNET_API_KEY", "fixture-key")
    monkeypatch.setenv("GRIDLAB_TESTNET_API_SECRET", "fixture-secret")
    monkeypatch.setattr(app, "TestnetReadinessTrace", lambda **kwargs: trace)

    def evidence(path, body):
        return RestEvidence("GET", path, body, json.dumps(body), clock(), 200)

    class Rest:
        def open_orders(self, **kwargs):
            ticks[0] += 2
            return evidence("/api/v3/openOrders", [])

        def account(self):
            ticks[0] += 7
            return evidence("/api/v3/account", {
                "accountType": "SPOT", "updateTime": int(instant.timestamp() * 1000),
                "balances": [{"asset": "USDT", "free": "1000", "locked": "0"}],
            })

    def calibrated(*args, **kwargs):
        assert kwargs["readiness_trace"] is trace
        ticks[0] += 2
        return Rest(), None, clock

    monkeypatch.setattr(app, "_create_testnet_rest_api", calibrated)
    monkeypatch.setattr(
        testnet_rules, "discover_testnet_venue_rules", lambda *args, **kwargs: SimpleNamespace(
            venue_rules=SimpleNamespace(environment="testnet"),
            server_time_response=evidence("/api/v3/time", {"serverTime": int(clock().value.timestamp() * 1000)}),
        ),
    )
    monkeypatch.setattr(app, "_TestnetMarketRecordPump", lambda *args, **kwargs: pytest.fail("late market startup"))
    database = tmp_path / "must-not-exist.sqlite3"
    evidence_file = tmp_path / "refusal.json"
    assert app.main(
        ["plan-preview", "--evidence-file", str(evidence_file)],
        clock=clock,
        environ={
            "GRIDLAB_TESTNET_MODE": "strategy",
            "GRIDLAB_TESTNET_DATABASE": str(database),
            "GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT": "150",
            "GRIDLAB_TESTNET_MAX_MANAGED_CAPITAL_USDT": "160",
        },
    ) == 4
    report = json.loads(evidence_file.read_text())
    assert not database.exists()
    assert report["reason_code"] == "TestnetReadinessDeadline"
    assert report["timing"]["failed_stage"] == "origin_account"
    assert report["timing"]["elapsed_ms"] == 11_000
    assert report["timing"]["stages"][-1]["elapsed_ms"] == 7000
    assert "fixture-secret" not in evidence_file.read_text()


@pytest.mark.parametrize(
    ("account_drift", "strategy_refusal"),
    ((False, False), (True, False), (False, True)),
)
def test_read_only_diagnostic_keeps_technical_readiness_separate_from_regime(
    tmp_path, monkeypatch, account_drift, strategy_refusal,
):
    rows = [_kline(_FIRST_OPEN_MS + index * 60_000) for index in range(120)]
    base = datetime.fromtimestamp((int(rows[-1][6]) + 4000) / 1000, tz=timezone.utc)
    start = time.monotonic()
    clock = lambda: DomainTime(base + timedelta(seconds=time.monotonic() - start))
    config = app.TestnetApplicationConfig(
        database_path=tmp_path / "must-not-exist.sqlite3",
        initial_quote_allocation_usdt=app.Decimal("150"),
        max_managed_capital_usdt=app.Decimal("160"),
        readiness_deadline_seconds=8,
    )
    trace = ReadinessTrace(monotonic=time.monotonic, startup_seconds=8)
    market_config = config.market_data_config()
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1", source_name="binance-testnet-public",
        endpoint=market_config.websocket_endpoint, subscriptions=market_config.stream_names,
        source_identity="sha256:" + "1" * 64, started_at=clock(), ended_at=None,
        predecessor_identity=None, continuity="new", closure_reason=None,
    )
    monkeypatch.setenv("GRIDLAB_TESTNET_API_KEY", "readiness-test-key")
    monkeypatch.setenv("GRIDLAB_TESTNET_API_SECRET", "readiness-test-secret")

    def evidence(path, body):
        return RestEvidence("GET", path, body, json.dumps(body), clock(), 200)

    class Rest:
        accounts = 0

        def server_time(self):
            return evidence("/api/v3/time", {"serverTime": int(clock().value.timestamp() * 1000)})

        def open_orders(self, **kwargs):
            return evidence("/api/v3/openOrders", [])

        def my_trades(self, **kwargs):
            return evidence("/api/v3/myTrades", [])

        def account(self):
            self.accounts += 1
            free = "500" if account_drift and self.accounts >= 2 else "1000"
            return evidence("/api/v3/account", {
                "accountType": "SPOT", "updateTime": int(base.timestamp() * 1000),
                "balances": [{"asset": "USDT", "free": free, "locked": "0"}],
            })

    rest = Rest()
    discipline = SimpleNamespace(
        refresh_due=False, validation_retry_due=False, placement_ready=True,
        report=lambda: {"reason": None, "validation_reason": None, "placement_ready": True},
        observe=lambda *args, **kwargs: SimpleNamespace(healthy=True, evidence_id="sha256:" + "2" * 64),
    )
    monkeypatch.setattr(app, "_create_testnet_rest_api", lambda *args, **kwargs: (rest, discipline, clock))
    monkeypatch.setattr(
        testnet_rules, "discover_testnet_venue_rules", lambda *args, **kwargs: SimpleNamespace(
            venue_rules=SimpleNamespace(environment="testnet"), server_time_response=rest.server_time()
        ),
    )
    init = app.TestnetKlineBootstrap.__init__
    monkeypatch.setattr(
        app.TestnetKlineBootstrap, "__init__",
        lambda self, **kwargs: init(self, transport=_RecordedKlineTransport(rows), **kwargs),
    )

    class Private:
        subscription_id = 1
        stopped = threading.Event()

        def receive(self):
            self.stopped.wait(0.01)
            raise testnet_user_stream.TestnetStreamIdle("fixture")

        def close(self):
            self.stopped.set()

    private = Private()
    monkeypatch.setattr(
        testnet_user_stream, "BinanceSpotTestnetUserDataStreamClient",
        lambda *args, **kwargs: SimpleNamespace(connect=lambda: private),
    )

    class Pump:
        sequence = 0

        def poll(self, *, timeout_seconds):
            self.sequence += 1
            if self.sequence == 1:
                return BinanceGenerationStarted(generation)
            time.sleep(min(timeout_seconds, 0.03))
            return normalize_binance_public_message(json.dumps({
                "stream": "btcusdt@bookTicker", "data": {
                    "u": self.sequence, "s": "BTCUSDT", "b": "100", "B": "1", "a": "101", "A": "1",
                },
            }), config=market_config, received_time=clock(), generation_identity=generation.source_identity)

        def close(self):
            pass

    monkeypatch.setattr(app, "_TestnetMarketRecordPump", lambda *args, **kwargs: Pump())

    def ineligible(**kwargs):
        if strategy_refusal:
            from gridlab.runtime.testnet import TestnetStartRefusal

            raise TestnetStartRefusal("SAFETY_POSTURE_REFUSED", "recorded strategy refusal")
        raise app.TestnetCanonicalPlanRejected(
            activation=SimpleNamespace(gates=(SimpleNamespace(
                name="regime_confirmed", reason="unconfirmed_classification",
                outcome=SimpleNamespace(value="REJECTED"),
            ),)),
            economic_diagnostic=None,
        )

    monkeypatch.setattr(app, "build_testnet_runtime_seed", ineligible)
    monkeypatch.setattr(app, "initialize_testnet_runtime", lambda *args, **kwargs: pytest.fail("diagnostic journal"))
    monkeypatch.setattr(app, "build_confirmed_testnet_adapter", lambda *args, **kwargs: pytest.fail("diagnostic adapter"))
    report = app._run_testnet_readiness_diagnostic(config, observe_seconds=1, trace=trace, clock=clock)
    assert not config.database_path.exists()
    assert report["order_actions"] == "none"
    assert "readiness-test-secret" not in json.dumps(report)
    if account_drift:
        assert report["failure"]["category"] == "TestnetOriginIntegrityError"
        assert report["timing"]["failed_stage"] == "authenticated_rest_overlap"
    else:
        assert report["status"] == "OBSERVED", report
        if strategy_refusal:
            assert report["strategy_eligibility"] == {
                "status": "REFUSED", "reason_code": "SAFETY_POSTURE_REFUSED",
            }
        else:
            assert report["strategy_eligibility"]["status"] == "INELIGIBLE"
        assert report["timing"]["readiness"]["ready_ms"] >= 900
        assert report["timing"]["clock_validation_counts"]["healthy"] >= 1
        assert private.stopped.is_set()
