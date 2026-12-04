"""Focused Windows-spawn coverage for Ticket 76 process-parallel search."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import backend.app as backend_app
from backend.app import app
from backend.research_artifacts import build_artifact_record
from backend.gridlab_runs import (
    build_gridlab_run_configuration_preview,
    build_gridlab_studio_configuration,
    resolve_gridlab_dataset_selection,
)
from backend.research_search_parallel import (
    BoundedProcessPool,
    SearchWorkerCancelled,
    SearchWorkerTask,
    WorkerCrashedError,
    WorkerResult,
    _stage_worker_artifact,
    conservative_worker_count,
    discard_staged_artifact,
    read_staged_artifact,
    run_canonical_search_trial,
)
from backend.studio_runs import SqliteStudioRunStore
from backend.studio_panels import studio_production_panel_repository
from backend.studio_analysis import DatasetAnalysisService
from gridlab.data.binance_panel import read_synchronized_production_archive

from test_ticket64_research_job_lifecycle import _job
from test_ticket16_gridlab_evidence import _request
from test_ticket46_panel_robustness_jobs import _write_fixture_archive


def _task(tmp_path: Path, ordinal: int, **trial_values: object) -> SearchWorkerTask:
    return SearchWorkerTask(
        job_id="ticket76-pool-job",
        ordinal=ordinal,
        project_id="ticket76-project",
        family_identity="family-identity",
        dataset_identity="dataset-identity",
        range_identity="range-identity",
        benchmark_identity="benchmark-identity",
        engine_identity="engine/v1",
        build_identity="build/v1",
        request={"ordinal": ordinal},
        trial={
            "ordinal": ordinal,
            "configuration_identity": f"configuration-{ordinal}",
            **trial_values,
        },
        repository_root=str(tmp_path),
        staging_root=str(tmp_path / "staging"),
    )


def _cpu_worker(
    task: SearchWorkerTask, cancel_event: object, progress: object
) -> WorkerResult:
    del progress
    value = 0
    for index in range(int(task.trial.get("work", 250_000))):
        if cancel_event.is_set():  # type: ignore[attr-defined]
            raise SearchWorkerCancelled("cancelled by test")
        value = (value * 33 + index + task.ordinal) % 2_147_483_647
    fingerprint = hashlib.sha256(
        f"{task.trial['configuration_identity']}:{value}".encode()
    ).hexdigest()
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        engine_configuration_identity=task.engine_identity,
        result_summary={"fingerprint": fingerprint, "value": value},
        elapsed_seconds=0.001,
        cpu_seconds=0.001,
        peak_memory_bytes=1,
    )


def _slow_worker(
    task: SearchWorkerTask, cancel_event: object, progress: object
) -> WorkerResult:
    report = progress  # type: ignore[assignment]
    for index in range(100):
        if cancel_event.is_set():  # type: ignore[attr-defined]
            raise SearchWorkerCancelled("cancelled by test")
        if index % 10 == 0:
            report(index, 100)  # type: ignore[operator]
        time.sleep(0.01)
    return WorkerResult(
        job_id=task.job_id,
        ordinal=task.ordinal,
        worker_id="",
        status="COMPLETED",
        engine_configuration_identity=task.engine_identity,
        result_summary={"ordinal": task.ordinal},
        elapsed_seconds=1.0,
        cpu_seconds=0.01,
        peak_memory_bytes=1,
    )


def _crashing_worker(
    task: SearchWorkerTask, cancel_event: object, progress: object
) -> WorkerResult:
    del cancel_event, progress
    partial = Path(task.staging_root) / task.job_id / str(task.ordinal)
    partial.mkdir(parents=True, exist_ok=True)
    (partial / "partial-worker-output").write_bytes(b"incomplete")
    os._exit(23)


def _canonical_worker_with_fixed_snapshot_time(
    task: SearchWorkerTask, cancel_event: object, progress: object
) -> WorkerResult:
    import backend.gridlab_runs as gridlab_runs

    original_datetime = gridlab_runs.datetime

    class FixedDatetime(original_datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = original_datetime(2024, 1, 1, tzinfo=timezone.utc)
            return fixed if tz is None else fixed.astimezone(tz)

    gridlab_runs.datetime = FixedDatetime
    try:
        return run_canonical_search_trial(task, cancel_event, progress)
    finally:
        gridlab_runs.datetime = original_datetime


@pytest.mark.parametrize("workers", [1, 2, 4])
def test_serial_parallel_parity_for_one_two_and_several_workers(
    tmp_path: Path, workers: int
) -> None:
    tasks = [_task(tmp_path, ordinal, work=75_000) for ordinal in range(5)]
    serial = BoundedProcessPool(1, worker_fn=_cpu_worker).run(tasks)
    parallel = BoundedProcessPool(workers, worker_fn=_cpu_worker).run(tasks)

    serial_outcomes = [
        (result.ordinal, result.status, result.engine_configuration_identity, result.result_summary)
        for result in serial.results
    ]
    parallel_outcomes = [
        (result.ordinal, result.status, result.engine_configuration_identity, result.result_summary)
        for result in parallel.results
    ]
    assert parallel_outcomes == serial_outcomes
    assert [result.ordinal for result in parallel.results] == list(range(5))
    assert parallel.snapshot.configured_workers == workers
    assert parallel.snapshot.process_message_bytes > 0


def test_completion_order_does_not_change_result_order_or_metrics(tmp_path: Path) -> None:
    tasks = [_task(tmp_path, ordinal, work=180_000) for ordinal in range(6)]
    observed: list[int] = []
    pool = BoundedProcessPool(3, worker_fn=_cpu_worker)
    report = pool.run(
        tasks,
        on_result=lambda result, _snapshot: observed.append(result.ordinal),
    )

    assert sorted(observed) == list(range(6))
    assert [result.ordinal for result in report.results] == list(range(6))
    assert report.snapshot.throughput_per_second > 0
    assert report.snapshot.parallel_efficiency is not None
    assert report.snapshot.parallel_efficiency > 0
    assert report.snapshot.cpu_utilization_percent > 0
    assert report.snapshot.memory_high_water_bytes >= 0
    print(
        "Ticket 76 process metrics: "
        f"throughput={report.snapshot.throughput_per_second:.3f}/s, "
        f"efficiency={report.snapshot.parallel_efficiency:.3f}, "
        f"cpu={report.snapshot.cpu_utilization_percent:.1f}%, "
        f"memory_high_water={report.snapshot.memory_high_water_bytes} bytes, "
        f"messages={report.snapshot.process_message_bytes} bytes"
    )


def test_real_canonical_process_worker_uses_spawn_and_stages_immutable_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "production-archive"
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(days=7)
    _write_fixture_archive(archive, symbols=("SOLEUR",), start=start, end=end)
    index_path = archive / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    for dataset in index["datasets"]:
        for partition in dataset["partitions"]:
            manifest_path = archive / "symbols" / "SOLEUR" / "full.manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["source_kind"] = "monthly_archive"
            manifest["manifest_sha256"] = hashlib.sha256(
                json.dumps(
                    {
                        key: value
                        for key, value in manifest.items()
                        if key != "manifest_sha256"
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            partition.update(manifest)
            partition["interval"] = "1m"
            partition["verification_status"] = "verified"
            partition["source_kind"] = "monthly_archive"
            partition["quality"]["rows"] = partition["row_count"]
            partition["manifest_identity"] = manifest["manifest_sha256"]
    index_path.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    browser = DatasetAnalysisService(archive).datasets()
    panel = read_synchronized_production_archive(archive)
    selection = resolve_gridlab_dataset_selection(
        browser, panel, "SOLEUR", start, end, strict_replay=True
    )
    request = _request(selection)
    assert selection.dataset is not None
    engine_preview = build_gridlab_run_configuration_preview(
        request,
        build_gridlab_studio_configuration(),
        symbol="SOLEUR",
        base_asset=selection.dataset.base_asset,
        quote_asset=selection.dataset.quote_asset,
    )
    app.dependency_overrides[studio_production_panel_repository] = lambda: SimpleNamespace(
        root=archive, get=lambda: panel
    )
    monkeypatch.setenv("GRIDLAB_STUDIO_DATABASE", str(tmp_path / "studio.sqlite3"))
    monkeypatch.setattr(backend_app, "_dispatch_heavy_job", lambda *_args: None)
    try:
        with TestClient(app) as client:
            preview_response = client.post(
                "/api/studio/gridlab/runs/preview",
                json=request.model_dump(mode="json"),
            )
            run_response = client.post(
                "/api/studio/gridlab/runs",
                json=request.model_dump(mode="json"),
            )
        assert preview_response.status_code == 200, preview_response.text
        assert run_response.status_code == 202, run_response.text
        route_preview_identity = preview_response.json()["effective_identity"]
        run_identity = run_response.json()["identity"]["configuration"]
    finally:
        app.dependency_overrides.pop(studio_production_panel_repository, None)
    assert route_preview_identity == engine_preview.effective_identity == run_identity
    task = SearchWorkerTask(
        job_id="ticket76-real-engine-job",
        ordinal=0,
        project_id="ticket76-real-engine-project",
        family_identity="ticket76-real-engine-family",
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        benchmark_identity=None,
        engine_identity="gridlab-engine/v1",
        build_identity="gridlab-build/v1",
        request=request.model_dump(mode="json"),
        trial={
            "ordinal": 0,
            "parameters": {},
            "configuration_identity": "ticket76-real-engine-configuration",
            "planned_engine_configuration_identity": engine_preview.effective_identity,
            "engine_configuration_identity": None,
            "status": "PENDING",
            "execution_state": "not_attempted",
            "trial_cache_key": None,
        },
        repository_root=str(archive),
        staging_root=str(tmp_path / "staging"),
    )

    tasks = [task]
    for ordinal in (1, 2):
        trial = dict(task.trial)
        trial["ordinal"] = ordinal
        trial["configuration_identity"] = f"ticket76-real-engine-configuration-{ordinal}"
        tasks.append(replace(task, ordinal=ordinal, trial=trial))

    serial_tasks = [
        replace(task, staging_root=str(tmp_path / "serial-staging")) for task in tasks
    ]
    parallel_tasks = [
        replace(task, staging_root=str(tmp_path / "parallel-staging")) for task in tasks
    ]
    several_tasks = [
        replace(task, staging_root=str(tmp_path / "several-staging")) for task in tasks
    ]
    serial_report = BoundedProcessPool(
        1, worker_fn=_canonical_worker_with_fixed_snapshot_time
    ).run(serial_tasks)
    report = BoundedProcessPool(
        2, worker_fn=_canonical_worker_with_fixed_snapshot_time
    ).run(parallel_tasks)
    several_report = BoundedProcessPool(
        4, worker_fn=_canonical_worker_with_fixed_snapshot_time
    ).run(several_tasks)
    assert report.snapshot.configured_workers == 2
    assert serial_report.snapshot.configured_workers == 1
    assert several_report.snapshot.configured_workers == 4
    assert report.snapshot.throughput_per_second > 0
    assert report.snapshot.cpu_utilization_percent > 0
    assert report.snapshot.memory_high_water_bytes >= 0
    assert report.snapshot.process_message_bytes > 0
    print(
        "Ticket 76 real-engine process metrics: "
        f"throughput={report.snapshot.throughput_per_second:.3f}/s, "
        f"efficiency={report.snapshot.parallel_efficiency:.3f}, "
        f"cpu={report.snapshot.cpu_utilization_percent:.1f}%, "
        f"memory_high_water={report.snapshot.memory_high_water_bytes} bytes, "
        f"messages={report.snapshot.process_message_bytes} bytes"
    )

    def artifact_signature(run_report):
        signature = []
        for result in run_report.results:
            assert result.status == "COMPLETED", result.error
            assert (
                result.engine_configuration_identity
                == route_preview_identity
            )
            assert result.artifact_reference is not None
            record = read_staged_artifact(
                result.artifact_reference,
                expected_job_id=task.job_id,
                expected_ordinal=result.ordinal,
            )
            assert record["summary"]["provenance"]["computed"] is True
            signature.append(
                (
                    result.ordinal,
                    result.status,
                    result.engine_configuration_identity,
                    result.execution_identity,
                    result.result_summary,
                    result.artifact_reference["artifact_digest"],
                )
            )
            discard_staged_artifact(result.artifact_reference)
        return tuple(signature)

    serial_signature = artifact_signature(serial_report)
    parallel_signature = artifact_signature(report)
    several_signature = artifact_signature(several_report)
    assert [row[:4] for row in serial_signature] == [
        row[:4] for row in parallel_signature
    ]
    assert [row[:4] for row in serial_signature] == [
        row[:4] for row in several_signature
    ]
    for serial_row, parallel_row, several_row in zip(
        serial_signature, parallel_signature, several_signature
    ):
        assert serial_row[4] == parallel_row[4] == several_row[4]
        assert serial_row[5] == parallel_row[5] == several_row[5], (
            f"artifact digest differs for ordinal {serial_row[0]}"
        )
    assert [row[0] for row in parallel_signature] == [0, 1, 2]


def test_cancellation_stops_admission_and_reports_no_active_workers(tmp_path: Path) -> None:
    tasks = [_task(tmp_path, ordinal) for ordinal in range(8)]
    started = time.monotonic()
    pool = BoundedProcessPool(2, worker_fn=_slow_worker)
    report = pool.run(
        tasks,
        should_cancel=lambda: time.monotonic() - started >= 0.25,
    )

    assert report.cancelled is True
    assert report.snapshot.active_workers == 0
    assert report.snapshot.queued_trials > 0
    assert len(report.results) < len(tasks)
    assert not any(result.status == "CANCELLED" for result in report.results)
    assert all(not slot.process.is_alive() for slot in pool._slots)


def test_snapshot_counts_active_workers_and_serialized_task_envelope(
    tmp_path: Path,
) -> None:
    task = _task(tmp_path, 0)
    pool = BoundedProcessPool(1, worker_fn=_slow_worker, max_retries=0)

    report = pool.run([task])

    assert report.snapshot.active_workers_high_water == 1
    assert report.snapshot.active_workers == 0
    assert report.snapshot.process_message_bytes >= pool._serialised_size(
        ("task", task)
    )


def test_killed_worker_is_retried_without_false_completion_or_partial_artifact(
    tmp_path: Path,
) -> None:
    task = _task(tmp_path, 0)
    with pytest.raises(WorkerCrashedError):
        BoundedProcessPool(1, worker_fn=_crashing_worker, max_retries=1).run([task])
    assert not (Path(task.staging_root) / task.job_id / str(task.ordinal)).exists()


def test_partial_artifact_is_rejected_before_coordinator_publication(tmp_path: Path) -> None:
    job = SimpleNamespace(
        id="ticket76-artifact-job",
        project_id="ticket76-project",
        identity=SimpleNamespace(
            family="family",
            dataset="dataset",
            range="range",
            benchmark="benchmark",
            engine_identity="engine/v1",
            build_identity="build/v1",
        ),
    )
    trial = SimpleNamespace(
        ordinal=0,
        configuration_identity="configuration",
        engine_configuration_identity="engine-configuration",
        result_id=None,
    )
    record = build_artifact_record(
        job,
        trial,
        {"schema_version": "gridlab-run-evidence/v3", "engine": {"symbol": "BTCUSDT"}},
    )
    task = SearchWorkerTask(
        job_id=job.id,
        ordinal=0,
        project_id=job.project_id,
        family_identity=job.identity.family,
        dataset_identity=job.identity.dataset,
        range_identity=job.identity.range,
        benchmark_identity=job.identity.benchmark,
        engine_identity=job.identity.engine_identity,
        build_identity=job.identity.build_identity,
        request={},
        trial={"configuration_identity": trial.configuration_identity},
        repository_root=str(tmp_path),
        staging_root=str(tmp_path / "staging"),
    )
    reference = _stage_worker_artifact(task, record)
    overview = Path(reference["manifest_path"]).with_name("overview.bin")
    overview.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="section is corrupt"):
        read_staged_artifact(reference, expected_job_id=job.id, expected_ordinal=0)
    discard_staged_artifact(reference)


def test_staged_artifact_preserves_and_verifies_external_exact_bar_chunks(
    tmp_path: Path,
) -> None:
    job = SimpleNamespace(
        id="ticket76-exact-bars-job",
        project_id="ticket76-project",
        identity=SimpleNamespace(
            family="family",
            dataset="dataset",
            range="range",
            benchmark="benchmark",
            engine_identity="engine/v1",
            build_identity="build/v1",
        ),
    )
    trial = SimpleNamespace(
        ordinal=0,
        configuration_identity="configuration",
        engine_configuration_identity="engine-configuration",
        result_id=None,
    )
    result = {
        "schema_version": "gridlab-run-evidence/v3",
        "engine": {"symbol": "BTCUSDT"},
        "grid_trade_evidence": {
            "status": "computed",
            "identity": {"dataset_identity": "dataset", "range_identity": "range"},
            "exact_source": {"status": "computed", "bar_count": 2},
            "exact_bars": [
                {"bar_index": 0, "close": "10.00"},
                {"bar_index": 1, "close": "10.50"},
            ],
        },
    }
    record = build_artifact_record(job, trial, result)
    assert record["exact_bar_chunk_byte_length"] > 0
    task = SearchWorkerTask(
        job_id=job.id,
        ordinal=0,
        project_id=job.project_id,
        family_identity=job.identity.family,
        dataset_identity=job.identity.dataset,
        range_identity=job.identity.range,
        benchmark_identity=job.identity.benchmark,
        engine_identity=job.identity.engine_identity,
        build_identity=job.identity.build_identity,
        request={},
        trial={"configuration_identity": trial.configuration_identity},
        repository_root=str(tmp_path),
        staging_root=str(tmp_path / "staging"),
    )

    reference = _stage_worker_artifact(task, record)
    restored = read_staged_artifact(
        reference, expected_job_id=job.id, expected_ordinal=0
    )
    assert restored["artifact_byte_length"] == record["artifact_byte_length"]
    assert restored["exact_bar_chunks"] == record["exact_bar_chunks"]

    staged_chunk = Path(reference["manifest_path"]).parent / "exact-bars" / "00000000.bin"
    staged_chunk.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="exact-bar chunk is corrupt"):
        read_staged_artifact(reference, expected_job_id=job.id, expected_ordinal=0)
    discard_staged_artifact(reference)


def test_duplicate_claim_is_rejected_and_stale_coordinator_restarts_trials(
    tmp_path: Path,
) -> None:
    database, job = _job(tmp_path)
    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id="coordinator")

    barrier = threading.Barrier(2)

    def claim() -> bool:
        barrier.wait()
        with SqliteStudioRunStore(database) as store:
            return store.claim_research_search_trial(
                job.id, 0, worker_id="coordinator"
            ) is not None

    with ThreadPoolExecutor(max_workers=2) as executor:
        claimed = list(executor.map(lambda _index: claim(), range(2)))
    assert sum(claimed) == 1

    with SqliteStudioRunStore(database) as store:
        restarted = store.claim_research_search_job(
            job.id,
            worker_id="restarted-coordinator",
            now=time_to_datetime(time.time() + 10),
            lease_seconds=1,
        )
        assert restarted is not None
        assert restarted.trials[0].status == "PENDING"
        assert store.claim_research_search_trial(
            job.id, 0, worker_id="restarted-coordinator"
        ) is not None


def time_to_datetime(timestamp: float):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(timestamp, tz=timezone.utc)


def test_default_worker_count_is_conservative_and_bounded() -> None:
    assert conservative_worker_count(None, cpu_count=1) == 1
    assert conservative_worker_count(None, cpu_count=64) == 2
    assert conservative_worker_count(8, cpu_count=1) == 8
    with pytest.raises(ValueError):
        conservative_worker_count(9)


def test_durable_progress_persists_process_pool_telemetry_without_detail_reads(
    tmp_path: Path,
) -> None:
    database, job = _job(tmp_path)
    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id="coordinator")
        updated = store.heartbeat_research_search_job(
            job.id,
            worker_id="coordinator",
            work_completed=25,
            work_total=100,
            phase="REPLAYING",
            checkpoint="parallel-progress",
            configured_workers=4,
            active_workers=3,
            queued_trials=7,
            completed_throughput_per_second=1.25,
            parallel_efficiency=0.81,
            cpu_utilization_percent=185.0,
            memory_high_water_bytes=123456,
            process_message_bytes=7890,
        )

    assert updated is not None
    assert updated.configured_workers == 4
    assert updated.active_workers == 3
    assert updated.queued_trials == 7
    assert updated.completed_throughput_per_second == 1.25
    assert updated.parallel_efficiency == 0.81
    assert updated.cpu_utilization_percent == 185.0
    assert updated.memory_high_water_bytes == 123456
    assert updated.process_message_bytes == 7890
