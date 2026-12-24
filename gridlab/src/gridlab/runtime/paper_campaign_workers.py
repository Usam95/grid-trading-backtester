"""Spawn one local process per journal, retaining a common durable STOP fence."""

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
import multiprocessing
from multiprocessing.reduction import ForkingPickler
from threading import Timer
import time
from types import MappingProxyType

from gridlab.runtime.paired_capture import MAX_HOURLY_STREAM_BYTES, capture_writer
from gridlab.runtime.paper_campaign_recovery import writer_lease
from gridlab.runtime.paper_campaign_runner import _run_grid
from gridlab.runtime.paper_campaign_runtime import recover_grid_runtime
from gridlab.runtime.paper_campaign_session import PaperRuntimeSession


def _immutable(mapping):
    return MappingProxyType(mapping)


def _reduce_proxy(mapping):
    return _immutable, (dict(mapping),)


@dataclass(frozen=True)
class WorkerResult:
    stop_reason: str
    start_confirmed: bool
    paper_dispatches: int
    records_seen: int
    trade_freshness_pauses: int


def _initialize_worker(stops, operator_id=None):
    global _worker_stops, _operator_id
    _worker_stops = stops
    _operator_id = operator_id


def _attach(directory, prepared, binding, runs, deadline, symbol, stops):
    session = PaperRuntimeSession(directory, prepared.preview, clock=time.monotonic)
    if binding[0] != prepared.preview.digest or set(runs) != set(session.stops):
        raise ValueError("Paper worker binding mismatch")
    session._deadline = deadline
    session._binding = binding
    session._run_ids = runs
    session.stops = stops
    if session.remaining() <= 0 or stops[symbol].is_set():
        raise RuntimeError("Paper worker fenced")
    grid = recover_grid_runtime(
        directory / (symbol + ".sqlite3"),
        preview=prepared.preview,
        symbol=symbol,
        source_identity=binding[1],
        build_identity=binding[2],
        recovered_at=prepared.clock.now(),
    )
    if grid.seed.run_id != runs[symbol] or grid.runtime.command_states():
        raise ValueError("Paper worker requires unused matching grant")
    session.runtimes[symbol] = grid
    session._started = True
    return session


def _worker(directory, prepared, binding, runs, deadline, history, manifest=None):
    try:
        with writer_lease(directory, history.symbol):
            return _run_owned_grid(directory, prepared, binding, runs, deadline, history, manifest)
    except BaseException:
        # Includes writer startup and sealing faults. Never wait for the
        # coordinator to join a different worker before fencing dispatch.
        for event in _worker_stops.values():
            event.set()
        raise


def _run_owned_grid(directory, prepared, binding, runs, deadline, history, manifest=None):
    symbol = history.symbol
    session = _attach(directory, prepared, binding, runs, deadline, symbol, _worker_stops)
    session.operator_id = _operator_id
    with capture_writer(
        directory.parent / symbol,
        "production_public",
        symbol,
        manifest=manifest,
        hourly=True,
        max_bytes=MAX_HOURLY_STREAM_BYTES,
        utc_clock=lambda: prepared.clock.now().value,
    ) as write:

        def record(key, value):
            try:
                if key != symbol:
                    raise ValueError("Paper recording symbol mismatch")
                write(value)
            except BaseException:
                # The producer may still have queued records. Fence every
                # grant before the consumer observes the delayed exception.
                session.stop(reason="market_capture_failed")
                raise

        # A parent process exit must not extend a worker's campaign window.
        watchdog = Timer(max(0, session.remaining()), session.stops[symbol].set)
        watchdog.start()
        try:
            result = _run_grid(session, prepared, history, record)
        finally:
            watchdog.cancel()
            watchdog.join()
        return WorkerResult(
            result.stop_reason,
            result.start_confirmed,
            result.paper_dispatches,
            result.records_seen,
            result.trade_freshness_pauses,
        )


def run_isolated_campaign(
    directory, prepared, *, confirmation, source_identity, build_identity,
    pairing=None, paired_confirmation=None, on_ready=None, operator_id=None,
):
    from gridlab.runtime.paper_campaign_manifest import prepare_paired_manifest
    from gridlab.runtime.paper_campaign_preflight import (
        required_launch_budgets, validate_paper_campaign_budgets,
    )
    from gridlab.runtime.paper_launch import _write_json_atomically
    from gridlab.runtime.paper_opening_capture import write_opening_capture

    preview = prepared.preview
    validate_paper_campaign_budgets(preview.budgets, required_launch_budgets(len(preview.plans)))
    manifest = None
    if pairing is not None:
        manifest, digest = prepare_paired_manifest(
            prepared, source_identity=source_identity, build_identity=build_identity, **pairing
        )
        if digest != paired_confirmation:
            raise ValueError("invalid paired confirmation")
    elif paired_confirmation is not None:
        raise ValueError("paired confirmation requires paired inputs")
    for history, warmup in zip(prepared.histories, preview.warmups, strict=True):
        if history.symbol != warmup.symbol or history.candles != warmup.candles:
            raise ValueError("Paper history binding changed")
    ctx = multiprocessing.get_context("spawn")
    ForkingPickler.register(MappingProxyType, _reduce_proxy)
    session = PaperRuntimeSession.create(
        directory,
        preview,
        confirmation=confirmation,
        source_identity=source_identity,
        build_identity=build_identity,
        now=prepared.clock.now(),
    )
    with writer_lease(directory, "coordinator"):
        try:
            write_opening_capture(directory / "opening", prepared)
        except BaseException:
            session.stop(reason="opening_capture_failed")
            raise
        session.on_ready = on_ready
        session.operator_id = operator_id
        if manifest is not None:
            try:
                paper = manifest["runs"]["ENGINEERING_PAPER"]
                if session._run_ids != {g["symbol"]: g["runtime_run_id"] for g in paper["grids"]}:
                    raise ValueError("paired journal identity mismatch")
                _write_json_atomically(directory / "paired-binding.json", {
                    "manifest_identity": digest, "paper": paper,
                })
            except BaseException:
                session.stop(reason="paired_binding_failed")
                raise
        return _supervise(ctx, session, prepared, manifest)


def _supervise(ctx, session, prepared, manifest=None):
    directory = session.directory
    session.stops = {symbol: ctx.Event() for symbol in session.stops}
    timer = Timer(max(0, session.remaining()), session.stop, kwargs={"reason": "deadline"})
    timer.start()
    try:
        if session.on_ready is not None:
            session.on_ready(session)
        with ProcessPoolExecutor(
            max_workers=len(session.stops),
            mp_context=ctx,
            initializer=_initialize_worker,
            initargs=(session.stops, session.operator_id),
        ) as pool:
            jobs = {
                h.symbol: pool.submit(
                    _worker,
                    directory,
                    prepared,
                    session._binding,
                    session._run_ids,
                    session._deadline,
                    h,
                    manifest,
                )
                for h in prepared.histories
            }
            results = {}
            failures = []
            for key, job in jobs.items():
                try:
                    results[key] = job.result()
                except Exception as exc:
                    exc.add_note(f"Paper worker {key}")
                    failures.append(exc)
            if failures:
                raise ExceptionGroup("Paper grid failures", failures)
            return results
    finally:
        timer.cancel()
        session.stop(reason="campaign_exit")
        timer.join()
        _seal_terminal(session, prepared)


def _seal_terminal(session, prepared):
    from gridlab.runtime.campaign_capture import export_terminal_journal
    from gridlab.runtime.paper_launch import _write_json_atomically

    holdings = session.reconcile_stop(prepared.clock.now)
    root = session.directory / "ingress"
    root.mkdir(exist_ok=False)
    journals = {}
    for plan in prepared.preview.plans:
        symbol = plan.symbol
        journals[symbol] = export_terminal_journal(
            session.directory / (symbol + ".sqlite3"), root / symbol,
            mode="paper", campaign_id=session._run_ids[symbol],
            generation_id=plan.generation_identity, control_path=session.path,
        )
    _write_json_atomically(session.directory / "terminal.json", {
        "schema": "paper-terminal-journals/v1", "preview_digest": prepared.preview.digest,
        "holdings": {asset: str(amount) for asset, amount in holdings.items()},
        "journals": journals,
    })
    if not all(report["watermark"]["complete"] for report in journals.values()):
        raise RuntimeError("Paper terminal journal evidence incomplete")
