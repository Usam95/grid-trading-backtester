"""Bounded local Engineering Paper campaign. No authenticated venue adapter."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Timer

from gridlab.runtime import paper_launch as launch
from gridlab.runtime.paper_campaign_history import fetch_campaign_history
from gridlab.runtime.paper_campaign_coverage import PaperGridCoverage
from gridlab.runtime.paper_campaign_safety import campaign_safety_transport
from gridlab.runtime.paper_campaign_stream import campaign_stream
from gridlab.runtime.paper_campaign_session import PaperRuntimeSession
from gridlab.runtime.paper_campaign_preflight import (
    required_launch_budgets, validate_paper_campaign_budgets,
)


def _run_grid(session, prepared, history, recorder):
    symbol = history.symbol
    grid = session.runtimes[symbol]
    runtime = grid.runtime
    clock = prepared.clock.now
    stop = session.stops[symbol]
    counters = launch.BinanceTradeFreshnessCounters(coverage=PaperGridCoverage())

    def guard():
        return session.dispatch_guard(symbol)

    def start(at):
        with guard():
            launch._confirm_paper_start(
                runtime, grid.seed, at, clock, operator_id=getattr(session, "operator_id", None)
            )

    try:
        with campaign_safety_transport() as safety_transport, campaign_stream(
            grid.plan, clock, stop, recorder
        ) as (connector, records):
            runtime.admit_paper_bootstrap_candles(
                history_identity=history.source_identity,
                endpoint=history.endpoint,
                response_payload_sha256=history.response_payload_sha256,
                candles=history.candles,
                row_payloads=history.row_payloads,
                row_payload_sha256=history.row_payload_sha256,
            )
            collector = launch.BinanceSafetySourceCollector(
                transport=safety_transport,
                policy=launch._safety_source_policy(),
                clock=clock,
                clock_uncertainty=prepared.clock.uncertainty,
            )

            def backfill(expected, observed):
                fresh = fetch_campaign_history(symbol, collector, prepared.clock)
                launch._admit_missing_klines(runtime, fresh, expected, observed)

            generation, first, records, _, _ = launch._await_live_kline_handoff(
                records,
                expected_generation_identity=grid.plan.generation_identity,
                expected_sequence=history.latest_sequence + 60_000,
                stop_event=stop,
                symbol=symbol,
                backfill=backfill,
            )
            runner = launch.BinancePublicRuntimeRunner(
                connector=connector,
                ingress=grid.ingress,
                runtime=runtime,
                clock=clock,
                paper_adapter=grid.adapter,
                safety_source_collector=collector,
                safety_source_refresh_interval=timedelta(
                    seconds=launch.PAPER_SAFETY_REFRESH_SECONDS
                ),
                paper_market_policy=launch._market_policy(),
                paper_dispatch_guard=guard,
            )
            with runtime.paper_batch_writer():
                return runner.run(
                    operator_start_confirmed=True,
                    stop_event=stop,
                    max_records=launch.MAX_RUN_RECORDS,
                    max_seconds=prepared.preview.duration_ms / 1000,
                    records=launch._prepend_record(first, records),
                    initial_generation=generation,
                    start_after_initial_baseline=start,
                    max_startup_seconds=launch.MAX_INITIAL_BASELINE_START_SECONDS,
                    freshness_counters=counters,
                )
    finally:
        session.stop(symbol, reason="grid_exit")
        if counters.coverage_ended_at is not None:
            summary = counters.coverage.finish(counters.coverage_ended_at)
            launch._write_json_atomically(session.directory / f"{symbol}.coverage.json", {
                "schema": "paper-grid-market-freshness/v1",
                "symbol": symbol, "run_id": grid.seed.run_id,
                "generation": grid.plan.generation_identity,
                "pauses": counters.pauses, "recoveries": counters.recoveries,
                "pause_events": counters.pause_events,
                "timing": summary,
            })


def run_campaign(directory, prepared, *, confirmation, source_identity, build_identity, recorder):
    """Run all confirmed grids once. Duration includes opening and market warmup."""
    preview = prepared.preview
    validate_paper_campaign_budgets(preview.budgets, required_launch_budgets(len(preview.plans)))
    if not callable(recorder) or len(prepared.histories) != len(preview.warmups):
        raise ValueError("missing Paper recorder or history")
    for history, warmup in zip(prepared.histories, preview.warmups, strict=True):
        if history.symbol != warmup.symbol or history.candles != warmup.candles:
            raise ValueError("Paper history binding changed")
    session = PaperRuntimeSession.create(
        directory,
        preview,
        confirmation=confirmation,
        source_identity=source_identity,
        build_identity=build_identity,
        now=prepared.clock.now(),
    )
    timer = Timer(max(0, session.remaining()), session.stop, kwargs={"reason": "deadline"})
    timer.start()
    try:
        with ThreadPoolExecutor(max_workers=len(prepared.histories)) as pool:
            jobs = {
                h.symbol: pool.submit(_run_grid, session, prepared, h, recorder)
                for h in prepared.histories
            }
            return {symbol: job.result() for symbol, job in jobs.items()}
    finally:
        timer.cancel()
        session.stop(reason="campaign_exit")
        timer.join()
        session.reconcile_stop(prepared.clock.now)
