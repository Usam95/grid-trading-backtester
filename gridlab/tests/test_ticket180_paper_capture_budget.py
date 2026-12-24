from threading import Event
from types import SimpleNamespace


def test_paper_worker_passes_a_sustained_hourly_capture_budget(monkeypatch, tmp_path):
    from gridlab.runtime import paper_campaign_workers as workers

    captured = {}

    class Capture:
        def __enter__(self):
            return lambda _record: None

        def __exit__(self, *_args):
            return None

    def capture_writer(*args, **kwargs):
        captured.update(kwargs)
        return Capture()

    session = SimpleNamespace(
        operator_id=None,
        stops={"BTCUSDT": Event()},
        remaining=lambda: 3600,
        stop=lambda **_kwargs: None,
    )
    monkeypatch.setattr(workers, "_attach", lambda *_args: session)
    monkeypatch.setattr(workers, "capture_writer", capture_writer)
    monkeypatch.setattr(workers, "_worker_stops", session.stops, raising=False)
    monkeypatch.setattr(workers, "_operator_id", "pilot-operator", raising=False)

    def run_grid(_session, _prepared, _history, record):
        record("BTCUSDT", object())
        return SimpleNamespace(
            stop_reason="completed", start_confirmed=True, paper_dispatches=0,
            records_seen=1, trade_freshness_pauses=0,
        )

    monkeypatch.setattr(workers, "_run_grid", run_grid)
    prepared = SimpleNamespace(clock=SimpleNamespace(now=lambda: None))
    result = workers._run_owned_grid(
        tmp_path, prepared, ("preview", "source", "build"), {"BTCUSDT": "run"},
        0, SimpleNamespace(symbol="BTCUSDT"), manifest=None,
    )

    assert result.stop_reason == "completed"
    assert captured["hourly"] is True
    assert captured["max_bytes"] == workers.MAX_HOURLY_STREAM_BYTES
    assert captured["max_bytes"] == 64 * 1024**3
