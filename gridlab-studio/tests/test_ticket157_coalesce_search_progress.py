"""Regression coverage for Ticket 157's coalesced durable progress writes."""

from datetime import datetime, timedelta, timezone

from backend.research_search_service import _CoalescedSearchProgressWriter
from backend.studio_runs import SqliteStudioRunStore
from test_ticket64_research_job_lifecycle import _job


def test_progress_updates_coalesce_and_phase_and_completion_flush(tmp_path) -> None:
    database, job = _job(tmp_path)
    worker_id = "ticket157-worker"
    monotonic_now = [0.0]
    persisted: list[tuple[str, tuple[int, int, str]]] = []

    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id=worker_id) is not None
    started_at = datetime.now(timezone.utc)

    def persist(phase: str, payload: tuple[int, int, str]) -> None:
        completed, total, checkpoint = payload
        now = started_at + timedelta(seconds=monotonic_now[0])
        with SqliteStudioRunStore(database) as store:
            lifecycle = store.heartbeat_research_search_job(
                job.id,
                worker_id=worker_id,
                work_completed=completed,
                work_total=total,
                phase=phase,
                checkpoint=checkpoint,
                now=now,
            )
        assert lifecycle is not None
        persisted.append((phase, payload))

    writer = _CoalescedSearchProgressWriter(
        persist,
        interval_seconds=0.5,
        monotonic=lambda: monotonic_now[0],
    )

    writer.update("EXECUTING", (0, 200, "started"))
    writer.update("REPLAYING", (1, 200, "bar-1"))
    for completed in range(2, 102):
        writer.update("REPLAYING", (completed, 200, f"bar-{completed}"))

    assert len(persisted) == 2
    with SqliteStudioRunStore(database) as store:
        lifecycle = store.get_research_search_job_status(job.id)
    assert lifecycle is not None
    assert lifecycle.phase == "REPLAYING"
    assert lifecycle.work_completed == 1
    assert lifecycle.checkpoint == "bar-1"

    monotonic_now[0] = 0.5
    writer.update("REPLAYING", (102, 200, "bar-102"))
    assert len(persisted) == 3

    writer.update("REPLAYING", (103, 200, "completed"))
    assert len(persisted) == 3
    writer.flush()
    writer.flush()

    assert len(persisted) == 4
    assert persisted[-1] == ("REPLAYING", (103, 200, "completed"))
    with SqliteStudioRunStore(database) as store:
        lifecycle = store.get_research_search_job_status(job.id)
    assert lifecycle is not None
    assert lifecycle.status == "RUNNING"
    assert lifecycle.phase == "REPLAYING"
    assert lifecycle.work_completed == 103
    assert lifecycle.checkpoint == "completed"
    assert lifecycle.claimed_at == started_at + timedelta(seconds=0.5)


def test_100hz_progress_sequence_uses_seven_durable_writes(tmp_path) -> None:
    database, job = _job(tmp_path)
    worker_id = "ticket157-100hz-worker"
    monotonic_now = [0.0]
    started_at = datetime.now(timezone.utc)
    trace_counts = {"begin": 0, "commit": 0, "update": 0, "bytes": 0}

    with SqliteStudioRunStore(database) as store:
        assert store.claim_research_search_job(job.id, worker_id=worker_id) is not None

    def persist(phase: str, payload: tuple[int, int, str]) -> None:
        completed, total, checkpoint = payload
        statements: list[str] = []
        with SqliteStudioRunStore(database) as store:
            store._connection.set_trace_callback(statements.append)
            lifecycle = store.heartbeat_research_search_job(
                job.id,
                worker_id=worker_id,
                work_completed=completed,
                work_total=total,
                phase=phase,
                checkpoint=checkpoint,
                now=started_at + timedelta(seconds=monotonic_now[0]),
            )
        assert lifecycle is not None
        for statement in statements:
            normalized = statement.lstrip().upper()
            if normalized.startswith("BEGIN IMMEDIATE"):
                trace_counts["begin"] += 1
            elif normalized == "COMMIT":
                trace_counts["commit"] += 1
            elif normalized.startswith("UPDATE"):
                trace_counts["update"] += 1
            trace_counts["bytes"] += len(statement.encode("utf-8"))

    writer = _CoalescedSearchProgressWriter(
        persist,
        interval_seconds=0.5,
        monotonic=lambda: monotonic_now[0],
    )
    for completed in range(1, 301):
        monotonic_now[0] = (completed - 1) * 0.01
        writer.update("REPLAYING", (completed, 300, f"bar-{completed}"))
    writer.flush()

    assert trace_counts["begin"] == 7
    assert trace_counts["commit"] == 7
    assert trace_counts["update"] == 7
    assert trace_counts["bytes"] > 0
    with SqliteStudioRunStore(database) as store:
        lifecycle = store.get_research_search_job_status(job.id)
    assert lifecycle is not None
    assert lifecycle.status == "RUNNING"
    assert lifecycle.phase == "REPLAYING"
    assert lifecycle.work_completed == 300
    assert lifecycle.checkpoint == "bar-300"
