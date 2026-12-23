from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from decimal import Decimal
import multiprocessing
import time

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.runtime import paper_campaign_workers as workers
from gridlab.runtime.paper_campaign_session import PaperRuntimeSession
from test_ticket181_history import PublicFixture, prepare_paper_campaign, SYMBOLS, options


def _check(directory, prepared, binding, runs, deadline, symbol):
    session = workers._attach(
        directory, prepared, binding, runs, deadline, symbol, workers._worker_stops
    )
    with session.dispatch_guard(symbol):
        return session.runtimes[symbol].runtime.allocation_projection().balance("USDT")


def test_runner_propagates_stop_to_process_event():
    from test_ticket108_binance_runner import (
        BinancePublicRuntimeRunner, BinanceGenerationStarted, generation,
        FakeConnector, FakeIngress, FakeRuntime, NOW,
    )
    stop = multiprocessing.get_context("spawn").Event()
    runner = BinancePublicRuntimeRunner(
        connector=FakeConnector([BinanceGenerationStarted(generation())]),
        ingress=FakeIngress(), runtime=FakeRuntime(), clock=lambda: NOW,
    )
    result = runner.run(operator_start_confirmed=True, stop_event=stop, max_records=1, max_seconds=1)
    assert result.stop_reason == "record_budget"
    assert stop.is_set()


def test_recording_failure_fences_peer_before_buffer_unwinds(tmp_path, monkeypatch):
    from contextlib import contextmanager

    prepared = prepare_paper_campaign(
        "campaign", {s: Decimal(75) for s in SYMBOLS[:2]}, **options(PublicFixture())
    )
    session = PaperRuntimeSession.create(
        tmp_path / "run", prepared.preview, confirmation=prepared.preview.digest,
        source_identity=content_identity("source/v1", "test"),
        build_identity=content_identity("build/v1", "test"), now=prepared.preview.decision_time,
    )
    history = prepared.histories[0]
    peer = next(key for key in session.stops if key != history.symbol)

    @contextmanager
    def broken(*args, **kwargs):
        def write(value):
            raise OSError("disk full")
        yield write

    def run(session, prepared, history, record):
        with pytest.raises(OSError, match="disk full"):
            record(history.symbol, object())
        assert all(event.is_set() for event in session.stops.values())
        with pytest.raises(RuntimeError, match="fenced"), session.dispatch_guard(peer):
            pytest.fail("peer dispatch after capture fault")
        raise RuntimeError("buffer unwound")

    monkeypatch.setattr(workers, "_worker_stops", session.stops, raising=False)
    monkeypatch.setattr(workers, "_operator_id", None, raising=False)
    monkeypatch.setattr(workers, "_attach", lambda *args: session)
    monkeypatch.setattr(workers, "capture_writer", broken)
    monkeypatch.setattr(workers, "_run_grid", run)
    with pytest.raises(RuntimeError, match="buffer unwound"):
        workers._run_owned_grid(session.directory, prepared, None, None, None, history)


def test_spawn_binds_grant_and_respects_parent_stop(tmp_path):
    prepared = prepare_paper_campaign(
        "campaign", {s: Decimal(75) for s in SYMBOLS[:2]}, **options(PublicFixture())
    )
    prepared = replace(
        prepared, clock=replace(prepared.clock, midpoint=time.monotonic(), monotonic=time.monotonic)
    )
    session = PaperRuntimeSession.create(
        tmp_path / "run",
        prepared.preview,
        confirmation=prepared.preview.digest,
        source_identity=content_identity("source/v1", "test"),
        build_identity=content_identity("build/v1", "test"),
        now=prepared.preview.decision_time,
    )
    ctx = multiprocessing.get_context("spawn")
    workers.ForkingPickler.register(workers.MappingProxyType, workers._reduce_proxy)
    session.stops = {symbol: ctx.Event() for symbol in session.stops}
    args = session.directory, prepared, session._binding, session._run_ids, session._deadline
    with ProcessPoolExecutor(
        max_workers=1,
        mp_context=ctx,
        initializer=workers._initialize_worker,
        initargs=(session.stops,),
    ) as pool:
        assert pool.submit(_check, *args, SYMBOLS[0]).result(timeout=30) == 75
        session.stop(reason="test")
        with pytest.raises(RuntimeError, match="fenced"):
            pool.submit(_check, *args, SYMBOLS[1]).result(timeout=30)
