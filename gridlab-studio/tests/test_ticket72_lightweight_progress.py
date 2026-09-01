"""Regression coverage for Ticket 72's compact durable progress seam."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
import time

from backend.research_search import materialize_job
from backend.schemas import ResearchSearchJob
from backend.studio_runs import SqliteStudioRunStore

from test_ticket64_research_job_lifecycle import _job


def _job_with_result(
    tmp_path: Path,
    result_size: int,
    *,
    trial_count: int = 1,
    completed_count: int = 0,
) -> tuple[Path, ResearchSearchJob, str]:
    statuses = ["COMPLETED"] * completed_count + ["PENDING"] * (trial_count - completed_count)
    database, job = _job(tmp_path, statuses=statuses if trial_count > 1 else None)
    result = {"immutable_evidence": "x" * result_size}
    trials = [
        trial.model_copy(update={"result": result})
        for trial in job.trials
    ]
    job = job.model_copy(update={
        "trials": trials,
        "planned_trials": trial_count,
        "attempted_trials": completed_count,
        "completed_trials": completed_count,
    })
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job)
        payload = str(
            store._connection.execute(
                "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
                (job.id,),
            ).fetchone()[0]
        )
    return database, job, payload


def _heartbeat_samples(
    database: Path, *, result_payload: str, now: datetime
) -> tuple[list[float], list[str]]:
    samples: list[float] = []
    statements: list[str] = []
    worker = "ticket72-timing-worker"
    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job_id := "ticket64-job", worker_id=worker, now=now)
        store._connection.set_trace_callback(statements.append)

        def fail_detailed_read(_job_id: str):
            raise AssertionError("heartbeat loaded the detailed research job")

        def fail_summary_read(_job_id: str):
            raise AssertionError("heartbeat loaded the result-free summary")

        store._read_search_job_in_transaction = fail_detailed_read
        store._read_search_summary_in_transaction = fail_summary_read
        for offset in range(1, 6):
            started = time.perf_counter()
            updated = store.heartbeat_research_search_job(
                job_id,
                worker_id=worker,
                work_completed=offset,
                work_total=5,
                phase="REPLAYING",
                checkpoint=f"trial-0-bar-{offset}",
                now=now + timedelta(seconds=offset),
            )
            samples.append((time.perf_counter() - started) * 1000)
            assert updated is not None
        store._connection.set_trace_callback(None)

        persisted_payload = str(
            store._connection.execute(
                "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()[0]
        )
    assert persisted_payload == result_payload
    return samples, statements


def test_heartbeat_write_is_independent_of_detailed_result_size(tmp_path) -> None:
    small_pending_database, _small_pending_job, small_pending_payload = _job_with_result(
        tmp_path / "small-pending", 128, trial_count=5, completed_count=0
    )
    small_completed_database, _small_completed_job, small_completed_payload = _job_with_result(
        tmp_path / "small-completed", 128, trial_count=5, completed_count=4
    )
    large_pending_database, _large_pending_job, large_pending_payload = _job_with_result(
        tmp_path / "large-pending", 1_000_000, trial_count=5, completed_count=0
    )
    large_completed_database, _large_completed_job, large_completed_payload = _job_with_result(
        tmp_path / "large-completed", 1_000_000, trial_count=5, completed_count=4
    )
    now = datetime.now(timezone.utc)

    small_pending_samples, small_pending_statements = _heartbeat_samples(
        small_pending_database, result_payload=small_pending_payload, now=now
    )
    small_completed_samples, small_completed_statements = _heartbeat_samples(
        small_completed_database, result_payload=small_completed_payload, now=now
    )
    large_pending_samples, large_pending_statements = _heartbeat_samples(
        large_pending_database, result_payload=large_pending_payload, now=now
    )
    large_completed_samples, large_completed_statements = _heartbeat_samples(
        large_completed_database, result_payload=large_completed_payload, now=now
    )

    all_statements = (
        small_pending_statements,
        small_completed_statements,
        large_pending_statements,
        large_completed_statements,
    )
    for statements in all_statements:
        assert any("UPDATE studio_research_search_job_lifecycle" in statement for statement in statements)
        assert all("studio_research_search_jobs" not in statement for statement in statements)
        assert all("studio_research_search_job_summaries" not in statement for statement in statements)
    write_bytes = [
        len(statement)
        for statement in small_pending_statements
        if "UPDATE studio_research_search_job_lifecycle" in statement
    ]
    for statements in all_statements[1:]:
        assert [
            len(statement)
            for statement in statements
            if "UPDATE studio_research_search_job_lifecycle" in statement
        ] == write_bytes

    timing_sets = {
        "small pending": small_pending_samples,
        "small completed": small_completed_samples,
        "large pending": large_pending_samples,
        "large completed": large_completed_samples,
    }
    timing_report = "; ".join(
        f"{label} median={median(samples):.3f}ms worst={max(samples):.3f}ms"
        for label, samples in timing_sets.items()
    )
    print(
        f"Ticket 72 heartbeat timing: {timing_report}; "
        f"expanded UPDATE bytes={write_bytes}"
    )
    assert all(len(samples) == 5 for samples in timing_sets.values())


def test_large_legacy_payload_backfills_status_without_losing_evidence(tmp_path: Path) -> None:
    database, job, original_payload = _job_with_result(tmp_path, 1_000_000)
    with SqliteStudioRunStore(database) as store:
        store._connection.execute(
            "DROP TABLE studio_research_search_job_lifecycle"
        )
        store._connection.commit()

    with SqliteStudioRunStore(database) as restarted:
        status = restarted.get_research_search_job_status(job.id)
        assert status is not None
        assert status.status == "QUEUED"
        assert status.trials[0].result is None
        detailed = restarted.get_research_search_job(job.id)
        assert detailed is not None
        assert detailed.trials[0].result == {"immutable_evidence": "x" * 1_000_000}
        lifecycle_row = restarted._connection.execute(
            "SELECT status FROM studio_research_search_job_lifecycle WHERE job_id = ?",
            (job.id,),
        ).fetchone()
        payload = str(
            restarted._connection.execute(
                "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
                (job.id,),
            ).fetchone()[0]
        )
    assert lifecycle_row == ("QUEUED",)
    assert payload == original_payload


def test_lifecycle_schema_records_its_forward_migration(tmp_path: Path) -> None:
    database, job, _payload = _job_with_result(tmp_path, 64)
    with SqliteStudioRunStore(database) as store:
        lifecycle = store._lifecycle_from_job(job)
        migration = store._connection.execute(
            "SELECT sequence, source_version, target_version, checksum "
            "FROM studio_schema_migrations "
            "WHERE migration_id = ?",
            ("ticket-72-research-search-lifecycle-v1",),
        ).fetchone()
    assert lifecycle.schema_version == "research-search-lifecycle/v1"
    assert migration is not None
    assert migration[0:3] == (
        72,
        "legacy/research-search-job",
        "research-search-lifecycle/v1",
    )
    assert migration[3].startswith("sha256:")


def test_restart_reattaches_compact_progress_and_materializes_stale_state(tmp_path: Path) -> None:
    database, job, _payload = _job_with_result(tmp_path, 64)
    started = datetime.now(timezone.utc) - timedelta(minutes=2)
    worker = "ticket72-restart-worker"
    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id=worker, now=started)
        heartbeat = store.heartbeat_research_search_job(
            job.id,
            worker_id=worker,
            work_completed=40,
            work_total=100,
            phase="REPLAYING",
            checkpoint="trial-0-bar-40",
            now=started + timedelta(seconds=30),
        )
        assert heartbeat is not None

    with SqliteStudioRunStore(database) as restarted:
        status = restarted.get_research_search_job_status(job.id)
        statuses = restarted.list_research_search_job_statuses()

    assert status is not None
    assert status.status == "RUNNING"
    assert status.worker_id == worker
    assert status.work_completed == 40
    assert status.work_total == 100
    assert status.checkpoint == "trial-0-bar-40"
    assert status.trials[0].result is None
    assert (job.id, "RUNNING") in statuses
    assert materialize_job(status).activity_state == "STALE"


def test_status_recovery_does_not_rescan_backfilled_legacy_payload(tmp_path: Path) -> None:
    database, job, _payload = _job_with_result(tmp_path, 1_000_000)
    statements: list[str] = []
    with SqliteStudioRunStore(database) as store:
        store._connection.set_trace_callback(statements.append)
        assert (job.id, "QUEUED") in store.list_research_search_job_statuses()
        status = store.latest_research_search_job_status_by_cache_key(
            job.identity.cache_key, job.project_id
        )
        store._connection.set_trace_callback(None)
    assert status is not None and status.status == "QUEUED"
    assert all("payload_json" not in statement for statement in statements)


def test_stale_compatibility_snapshot_cannot_overwrite_lease_or_terminal_state(
    tmp_path: Path,
) -> None:
    database, job, _payload = _job_with_result(tmp_path, 64)
    now = datetime.now(timezone.utc)
    with SqliteStudioRunStore(database) as store:
        claimed = store.claim_research_search_job(job.id, worker_id="owner", now=now)
        assert claimed is not None
        store.save_research_search_job(
            job.model_copy(update={"status": "RUNNING", "phase": "STALE"})
        )
        live = store.get_research_search_job_status(job.id)
        assert live is not None
        assert live.status == "RUNNING"
        assert live.worker_id == "owner"
        finished = store.finalize_research_search_job(
            job.id, worker_id="owner", now=now + timedelta(seconds=1)
        )
        assert finished is not None and finished.status == "COMPLETED"
        store.save_research_search_job(
            job.model_copy(update={"status": "RESUMABLE", "phase": "STALE"})
        )
        terminal = store.get_research_search_job_status(job.id)
    assert terminal is not None and terminal.status == "COMPLETED"


def test_concurrent_claim_cancel_and_heartbeat_cannot_overwrite_terminal_state(
    tmp_path: Path,
) -> None:
    database, job, _payload = _job_with_result(tmp_path, 64)
    now = datetime.now(timezone.utc)

    def claim(worker: str):
        with SqliteStudioRunStore(database) as store:
            return worker, store.claim_research_search_job(job.id, worker_id=worker, now=now)

    with ThreadPoolExecutor(max_workers=2) as executor:
        claimed = list(executor.map(claim, ("worker-a", "worker-b")))
    winners = [worker for worker, result in claimed if result is not None]
    assert len(winners) == 1
    winner = winners[0]

    def heartbeat():
        with SqliteStudioRunStore(database) as store:
            return store.heartbeat_research_search_job(
                job.id,
                worker_id=winner,
                work_completed=1,
                work_total=2,
                phase="REPLAYING",
                checkpoint="trial-0-bar-1",
                now=now + timedelta(seconds=1),
            )

    def cancel():
        with SqliteStudioRunStore(database) as store:
            return store.cancel_research_search_job(job.id, now=now + timedelta(seconds=1))

    with ThreadPoolExecutor(max_workers=2) as executor:
        heartbeat_future = executor.submit(heartbeat)
        cancel_future = executor.submit(cancel)
        heartbeat_result = heartbeat_future.result()
        cancel_result = cancel_future.result()
    assert heartbeat_result is not None or cancel_result is not None

    with SqliteStudioRunStore(database) as store:
        cancelling = store.get_research_search_job_status(job.id)
        assert cancelling is not None
        assert cancelling.status == "CANCELLING"
        assert cancelling.worker_id == winner
        cancellation_flag = store._connection.execute(
            "SELECT cancellation_requested FROM studio_research_search_job_lifecycle "
            "WHERE job_id = ?",
            (job.id,),
        ).fetchone()
        assert cancellation_flag == (1,)
        cancelled = store.finalize_cancelling_research_search_job(
            job.id, now=now + timedelta(seconds=2)
        )
        assert cancelled is not None
        assert cancelled.status == "CANCELLED"
        assert store.heartbeat_research_search_job(
            job.id,
            worker_id=winner,
            work_completed=2,
            work_total=2,
            phase="REPLAYING",
            checkpoint="late-heartbeat",
            now=now + timedelta(seconds=3),
        ) is None
        assert store.claim_research_search_job(
            job.id, worker_id="late-worker", now=now + timedelta(seconds=3)
        ) is None
