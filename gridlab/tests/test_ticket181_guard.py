import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_runner import _guarded_paper_dispatch

NOW = DomainTime(datetime(2026, 12, 24, tzinfo=timezone.utc))


@pytest.mark.parametrize("condition", ["stop", "stale", "frozen", "allowed"])
def test_guard_rechecks_after_wait_and_releases(condition):
    stop = threading.Event()
    state = {"locked": False, "now": NOW, "calls": []}

    @contextmanager
    def guard():
        state["locked"] = True
        state["now"] = DomainTime(NOW.value + timedelta(seconds=4))
        if condition == "stop":
            stop.set()
        try:
            yield
        finally:
            state["locked"] = False

    class Runtime:
        def projection(self):
            assert state["locked"]
            return condition != "frozen"

        def dispatch_next(self, adapter, *, dispatched_at):
            assert state["locked"]
            state["calls"].append(dispatched_at)
            return "ack"

    result = _guarded_paper_dispatch(
        runtime=Runtime(),
        adapter=object(),
        clock=lambda: state["now"],
        stop_event=stop,
        trade_is_current=lambda at: condition != "stale",
        enabled=bool,
        guard_factory=guard,
    )
    assert not state["locked"]
    assert result == ("ack" if condition == "allowed" else None)
    assert state["calls"] == ([state["now"]] if condition == "allowed" else [])


def test_unguarded_dispatch_preserves_existing_path():
    class Runtime:
        def dispatch_next(self, adapter, *, dispatched_at):
            return dispatched_at

    assert (
        _guarded_paper_dispatch(
            runtime=Runtime(),
            adapter=object(),
            clock=lambda: NOW,
            stop_event=threading.Event(),
            trade_is_current=lambda _: True,
            enabled=lambda _: False,
            guard_factory=None,
        )
        == NOW
    )
