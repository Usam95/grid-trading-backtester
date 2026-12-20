"""Focused acceptance coverage for Ticket 86 research phase diagnostics."""

from __future__ import annotations

import time
from pathlib import Path
from statistics import median

import pytest

from backend.research_search_parallel import (
    BoundedProcessPool,
    SearchWorkerTask,
    WorkerResult,
)
from backend.research_timing import RESEARCH_PHASES, ResearchTimingRecorder
from backend.studio_runs import SqliteStudioRunStore
from gridlab.engine.compiled import ExecutionProvenance
from gridlab.engine.engine import EngineTiming

from test_ticket64_research_job_lifecycle import _job
from test_ticket85_worker_tracing import _normalise_bars, _raw_bars


def _timed_task(tmp_path: Path, bars: int) -> SearchWorkerTask:
    return SearchWorkerTask(
        job_id="ticket86-timing-job",
        ordinal=0,
        project_id="ticket86-project",
        family_identity="ticket86-family",
        dataset_identity="ticket86-dataset",
        range_identity=f"ticket86-range-{bars}",
        benchmark_identity=None,
        engine_identity="ticket86-engine",
        build_identity="ticket86-build",
        request={"bars": bars},
        trial={
            "ordinal": 0,
            "configuration_identity": "ticket86-configuration",
            "bars": bars,
        },
        repository_root=str(tmp_path),
        staging_root=str(tmp_path / "staging"),
    )


def _timed_bounded_fixture_worker(
    task: SearchWorkerTask, cancel_event: object, progress: object
) -> WorkerResult:
    del progress
    timing = ResearchTimingRecorder()
    started = time.perf_counter()
    if cancel_event.is_set():  # type: ignore[attr-defined]
        return WorkerResult(
            job_id=task.job_id,
            ordinal=task.ordinal,
            worker_id="",
            status="CANCELLED",
            elapsed_seconds=0.0,
            diagnostics=timing.finalize(
                status="CANCELLED",
                worker_elapsed_seconds=0.0,
                process_elapsed_seconds=0.0,
                end_to_end_elapsed_seconds=0.0,
            ),
        )
    bars = int(task.trial["bars"])
    with timing.phase("data_preparation"):
        data = _normalise_bars(_raw_bars(bars, seed=86))
    with timing.phase("canonical_replay"):
        close_total = sum(candle.close for candle in data.as_list())
    with timing.phase("evidence_construction"):
        result_summary = {
            "bars": len(data.as_list()),
            "close_total": close_total,
        }
    timing.update_counts(bars=bars, fills=0)
    timing.update_raw_bytes(market_data=len(data))
    timing.update_peak_working_set(1)
    elapsed = time.perf_counter() - started
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        engine_configuration_identity=task.engine_identity,
        result_summary=result_summary,
        elapsed_seconds=elapsed,
        diagnostics=timing.finalize(
            status="COMPLETED",
            worker_elapsed_seconds=elapsed,
            process_elapsed_seconds=elapsed,
            peak_working_set_bytes=1,
        ),
    )


def test_93000_bar_bounded_fixture_reports_expensive_phases(tmp_path: Path) -> None:
    report = BoundedProcessPool(1, worker_fn=_timed_bounded_fixture_worker).run(
        [_timed_task(tmp_path, 93_000)]
    )
    diagnostics = report.results[0].diagnostics
    assert diagnostics is not None, report.results[0].error
    assert diagnostics["status"] == "COMPLETED"
    assert diagnostics["record_counts"]["bars"] == 93_000
    assert set(RESEARCH_PHASES).issubset(diagnostics["phase_durations"])
    assert len(diagnostics["most_expensive_phases"]) == 3
    assert diagnostics["reconciliation"]["within_tolerance"]
    assert diagnostics["reconciliation"]["worker_within_tolerance"]
    print(
        "Ticket 86 93,000-bar phases: "
        f"{diagnostics['most_expensive_phases']} "
        f"total={diagnostics['phase_total_seconds']:.6f}s"
    )


@pytest.mark.performance_budget
def test_timing_recorder_overhead_is_bounded() -> None:
    fixture_bars = 93_000
    data = _normalise_bars(_raw_bars(fixture_bars, seed=86))
    replay_passes = 200

    def run_plain() -> float:
        return sum(
            sum(candle.close for candle in data.as_list())
            for _ in range(replay_passes)
        )

    def run_timed() -> float:
        recorder = ResearchTimingRecorder()
        with recorder.phase("canonical_replay"):
            result = sum(
                sum(candle.close for candle in data.as_list())
                for _ in range(replay_passes)
            )
        recorder.finalize(status="COMPLETED")
        return result

    run_plain()
    run_timed()
    plain_samples: list[float] = []
    timed_samples: list[float] = []
    paired_overheads: list[float] = []

    def measure(replay):
        started = time.perf_counter()
        result = replay()
        return result, time.perf_counter() - started

    # Pair adjacent runs in alternating order so a scheduling interruption in
    # one replay does not determine the comparison for the entire benchmark.
    for repetition in range(20):
        if repetition % 2 == 0:
            plain_result, plain_seconds = measure(run_plain)
            timed_result, timed_seconds = measure(run_timed)
        else:
            timed_result, timed_seconds = measure(run_timed)
            plain_result, plain_seconds = measure(run_plain)
        assert timed_result == plain_result
        plain_samples.append(plain_seconds)
        timed_samples.append(timed_seconds)
        paired_overheads.append(timed_seconds / plain_seconds - 1.0)
    overhead = median(paired_overheads)
    print(
        "Ticket 86 recorder overhead: "
        f"plain_median={median(plain_samples):.6f}s "
        f"timed_median={median(timed_samples):.6f}s "
        f"paired_median_relative={overhead:.2%}"
    )
    assert overhead <= 0.02, paired_overheads


def test_timing_diagnostics_survive_sqlite_restart_and_do_not_change_identity(
    tmp_path: Path,
) -> None:
    database, job = _job(tmp_path)
    recorder = ResearchTimingRecorder()
    recorder.add_duration("canonical_replay", 1.25)
    diagnostics = recorder.finalize(
        status="COMPLETED",
        worker_elapsed_seconds=1.25,
        process_elapsed_seconds=1.25,
        end_to_end_elapsed_seconds=1.25,
    )
    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id="ticket86")
        claimed = store.claim_research_search_trial(job.id, 0, worker_id="ticket86")
        assert claimed is not None
        sealed = claimed.trials[0].model_copy(
            update={"status": "COMPLETED", "result": {"evidence": True}}
        )
        assert store.seal_research_search_trial(
            job.id, 0, sealed, worker_id="ticket86"
        ) is not None
        assert store.record_research_search_trial_diagnostics(
            job.id, 0, diagnostics, worker_id="ticket86"
        ) is not None
        terminal = store.finalize_research_search_job(job.id, worker_id="ticket86")
        assert terminal is not None
        assert terminal.status == "COMPLETED"
        assert (
            store.record_research_search_trial_diagnostics(
                job.id, 0, {"status": "STALE"}, worker_id="ticket86"
            )
            is None
        )
    with SqliteStudioRunStore(database) as store:
        status = store.get_research_search_job_status(job.id)
    assert status is not None
    assert status.identity == job.identity
    assert status.trials[0].diagnostics == diagnostics
    assert status.diagnostics["trial_timings"]["0"] == diagnostics


def test_execution_timing_can_be_retained_without_entering_implementation_identity() -> None:
    provenance = ExecutionProvenance.reference().with_timings(
        cold_compile_seconds=4.0, warm_replay_seconds=2.0
    )
    diagnostic_payload = provenance.as_dict()
    evidence_payload = provenance.as_dict(include_timings=False)
    assert diagnostic_payload["cold_compile_seconds"] == 4.0
    assert diagnostic_payload["warm_replay_seconds"] == 2.0
    assert "cold_compile_seconds" not in evidence_payload
    assert "warm_replay_seconds" not in evidence_payload
    assert diagnostic_payload["implementation_identity"] == evidence_payload[
        "implementation_identity"
    ]
    recorder = ResearchTimingRecorder()
    recorder.set_engine_timings(
        EngineTiming(
            input_materialization_seconds=0.1,
            strategy_preparation_seconds=0.2,
            replay_seconds=0.3,
            result_finalization_seconds=0.4,
        )
    )
    diagnostics = recorder.finalize(status="COMPLETED")
    assert diagnostics["engine_timings"]["replay_seconds"] == 0.3
