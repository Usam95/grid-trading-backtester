"""Verify that the full runtime observation cannot submit an order."""

from datetime import datetime, timedelta, timezone
import json
from threading import Event
from types import SimpleNamespace

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import testnet_application as application
from gridlab.runtime.testnet_active_monitor import TestnetActiveRunMonitor
from gridlab.runtime.testnet_transport import (
    OrderDisabledTestnetRestTransport,
    _SubscriptionOnlyTestnetWebSocket,
)


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/v3/order"),
    ("DELETE", "/api/v3/order"),
    ("PUT", "/api/v3/order"),
    ("GET", "/api/v3/order/cancelReplace"),
])
def test_observation_rest_never_forwards_a_mutation(monkeypatch, method, path):
    transport = OrderDisabledTestnetRestTransport()
    monkeypatch.setattr(transport, "_open", lambda *_args: pytest.fail("unexpected network call"))
    with pytest.raises(PermissionError):
        transport.request(method, path)


def test_observation_private_stream_only_forwards_subscription():
    outbound = []
    connection = _SubscriptionOnlyTestnetWebSocket(SimpleNamespace(send=outbound.append))
    subscription = '{"method":"userDataStream.subscribe.signature"}'
    connection.send(subscription)
    for action in ("order.place", "order.cancel", "order.cancelReplace"):
        with pytest.raises(PermissionError):
            connection.send(json.dumps({"method": action}))
    assert outbound == [subscription]


def test_actual_observer_continues_to_deadline_without_start_or_dispatch(monkeypatch, tmp_path):
    def forbid(*_args, **_kwargs):
        pytest.fail("order or operator command invoked")

    elapsed = [0.0]
    start = datetime(2026, 12, 11, tzinfo=timezone.utc)
    budget = SimpleNamespace(active_since=None, placement_intents=0, open_managed_orders=0)
    runtime = SimpleNamespace(
        testnet_budget_snapshot=lambda: budget, command_states=lambda: (),
        process_next=lambda **_kwargs: None,
    )
    session = application.TestnetApplicationStartupSession(
        runtime=runtime, config=application.TestnetApplicationConfig(), credential=None,
        rest_api=None, market_pump=None, private_client=None, private_connection=None,
        market_ingress=None, active_market_generation=None, latest_closed_klines=(),
        venue_rules=None, private_frame_pump=SimpleNamespace(poll=lambda **_kwargs: None),
        order_disabled=True, seed=SimpleNamespace(
            run_id="recorded-observer", active_epoch=SimpleNamespace(
                configuration=SimpleNamespace(configuration_id="recorded-config"),
            ),
        ),
    )

    class RecordedObserver(application._ExtendedTestnetObservation):
        def advance(self):
            pass

        def _facts(self):
            return ("current_bbo_unavailable",), {
                "unknown_gates": [], "evidence_hold_seconds": 1.25,
            }

    monkeypatch.setattr(application, "_ExtendedTestnetObservation", RecordedObserver)
    monkeypatch.setattr(application, "_dispatch_testnet_outbox_until_idle", forbid)
    monkeypatch.setattr(application.TestnetApplicationControl, "invoke", forbid)
    monitor_path = tmp_path / "observer.json"
    result = application.run_testnet_active_session(
        session, None, action="observe", operator_id="recorded",
        monitor_evidence_file=monitor_path, observe_seconds=4,
        clock=lambda: DomainTime(start + timedelta(seconds=elapsed[0])),
        monotonic=lambda: elapsed[0], sleep=lambda _delay: elapsed.__setitem__(0, elapsed[0]+1),
    )
    assert result["elapsed_seconds"] == 4
    assert result["observation_end_reason"] == "active_window_expired"
    assert result["readiness"]["ready_percent"] == 0
    assert result["durable_command_count"] == 0
    assert json.loads(monitor_path.read_text())["readiness"]["known_unavailable_seconds"] == 4
    with pytest.raises(ValueError, match="order-disabled|guarded"):
        application.run_testnet_active_session(
            session, object(), action="observe", operator_id="recorded",
            monitor_evidence_file=monitor_path, observe_seconds=4,
        )


def test_held_clock_worker_does_not_block_monitor_capture(monkeypatch, tmp_path):
    entered, release = Event(), Event()
    elapsed = [0.0]
    original, renewed = object(), object()
    discipline = SimpleNamespace(refresh_due=True, validation_retry_due=False)
    session = SimpleNamespace(
        clock_discipline=discipline, clock_evidence=original, rest_api=None,
        market_gap_open=False, private_gap_open=SimpleNamespace(is_set=lambda: False),
    )
    monitor = TestnetActiveRunMonitor(
        tmp_path / "session.json", 10, lambda: elapsed[0], resource_reader=lambda: {},
    )
    observer = application._ExtendedTestnetObservation(session, monitor, clock=lambda: None)

    def clock_read(*_args):
        entered.set()
        if not release.wait(5):
            raise TimeoutError("test did not release the worker")
        return renewed

    monkeypatch.setattr(application, "_read_testnet_clock_evidence", clock_read)
    observer._facts = lambda: ((), {"unknown_gates": [], "evidence_hold_seconds": 1.25})
    observer.advance_observation_clock()
    worker = observer.clock_read
    assert entered.wait(1)
    try:
        for second in range(4):
            elapsed[0] = float(second)
            observer.advance_observation_clock()
            assert observer.clock_read is worker
            assert observer.capture()
            assert session.clock_evidence is original
        assert monitor.qualification_at(3)["unknown_seconds"] == 0
    finally:
        release.set()
    assert worker.result(timeout=1) is renewed
    discipline.refresh_due = False
    observer.advance_observation_clock()
    assert session.clock_evidence is renewed
    assert observer.clock_read is None


def test_six_hour_monitor_preserves_all_checkpoint_cutoffs(tmp_path):
    elapsed = [20.0]
    monitor_path = tmp_path / "six.json"
    monitor = TestnetActiveRunMonitor(
        monitor_path, 21600, lambda: elapsed[0], resource_reader=lambda: {},
        hourly_summaries=True, start_on_first_sample=True,
    )
    monitor.observe((), {}, valid_for_seconds=1.25)
    for second in range(1, 21601):
        elapsed[0] = 20 + second
        monitor.observe(("injected_quote_refusal",) if 100 <= second < 105 else (), {},
                        valid_for_seconds=1.25, final=second == 21600)
    assert monitor.elapsed_seconds == 21600
    for hour in range(1, 7):
        assert (tmp_path / f"six.hour-{hour:04d}.json").exists()
    assert len(list(tmp_path.glob("six.interval-*.json"))) == 72
    score = monitor.qualification_at(21600)
    assert score["ready_seconds"] == 21595
    assert score["known_unavailable_seconds"] == 5
    assert score["unknown_seconds"] == 0
