"""The exit supervisor must service validation retries during quiet periods."""

from types import SimpleNamespace
from tools.supervise_testnet_exit import _service_interval, _failure


def test_recovery_services_validation_and_stop_without_busy_wait():
    ticks = [0.0]
    signals = []
    polls = []
    io = SimpleNamespace(
        private_ready=True,
        clock_ready=False,
        clock_problem=None,
        clock_discipline=SimpleNamespace(report=lambda: {"validation_reason": "uncertain"}),
    )

    def poll():
        polls.append(ticks[0])
        io.clock_ready = ticks[0] >= 0.5

    io.poll = poll
    io.drain_market_events = lambda: (SimpleNamespace(kind="closed"),)
    _service_interval(
        io,
        5,
        lambda name, **data: signals.append((name, data)),
        lambda: ticks[0] >= 1.1,
        monotonic=lambda: ticks[0],
        sleep=lambda seconds: ticks.__setitem__(0, ticks[0] + seconds),
    )
    assert 1.1 <= ticks[0] <= 1.21
    assert len(polls) == len([s for s in signals if s[0] == "market"])
    assert [s[1]["ready"] for s in signals if s[0] == "clock"] == [False, True]
    assert max(b - a for a, b in zip(polls, polls[1:])) < 0.101
    try:
        raise ValueError("private response must not be logged")
    except ValueError as exc:
        data = _failure(exc, io)
        assert data["location"].startswith("test_supervise_testnet_exit.py:")
        assert "private response" not in str(data)
