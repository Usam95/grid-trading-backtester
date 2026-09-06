from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.studio_runs import HEAVY_STUDIO_JOB_FAMILIES, SqliteStudioRunStore


UTC = timezone.utc


def _admit(database: Path, jobs: list[tuple[str, str, datetime]]) -> None:
    with SqliteStudioRunStore(database) as store:
        for family, job_id, created_at in jobs:
            store.register_heavy_job(family, job_id, created_at=created_at)


def test_unclassified_family_fails_closed_without_a_small_job_policy(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    with SqliteStudioRunStore(database) as store:
        with pytest.raises(ValueError, match="unclassified Studio job family"):
            store.register_heavy_job(
                "small", "small-1", created_at=datetime(2026, 1, 1, tzinfo=UTC)
            )


def test_cross_family_race_has_one_owner_and_preserves_submission_order(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    jobs = [("research", "research-1", now), ("benchmarks", "benchmark-1", now)]
    _admit(database, jobs)
    barrier = threading.Barrier(2)
    results: list[object] = []

    def contender(family: str, job_id: str, token: str) -> None:
        barrier.wait()
        with SqliteStudioRunStore(database) as store:
            results.append(
                store.claim_heavy_job(
                    family, job_id, lease_token=token, now=now
                )
            )

    threads = [
        threading.Thread(target=contender, args=(job[0], job[1], token))
        for job, token in zip(jobs, ("research-token", "benchmark-token"), strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    acquired = [result for result in results if result is not None and result.acquired]
    queued = [result for result in results if result is not None and not result.acquired]
    assert len(acquired) == 1
    assert len(queued) == 1
    assert acquired[0].admission_sequence == 1
    with SqliteStudioRunStore(database) as store:
        capacities = store.list_heavy_job_admissions()
    assert [item.job_id for item in capacities] == ["research-1", "benchmark-1"]
    assert all(item.capacity_class == "HEAVY" for item in capacities)
    assert capacities[1].queue_position == 1


def test_restart_reclaims_owner_and_retains_deterministic_queue(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    jobs = [
        ("research_search", "search-1", now),
        ("panel_robustness", "panel-1", now + timedelta(seconds=1)),
        ("gridlab_runs", "gridlab-1", now + timedelta(seconds=2)),
    ]
    _admit(database, jobs)
    with SqliteStudioRunStore(database) as store:
        assert store.claim_heavy_job(
            "research_search", "search-1", lease_token="crashed", now=now
        )

    with SqliteStudioRunStore(database) as restarted:
        capacities = restarted.recover_heavy_job_admissions(now=now + timedelta(hours=1))
        assert [item.job_id for item in capacities] == [
            "search-1",
            "panel-1",
            "gridlab-1",
        ]
        assert capacities[0].state == "INTERRUPTED"
        assert capacities[1].state == "QUEUED"
        first = restarted.claim_heavy_job(
            "research_search", "search-1", lease_token="recovered", now=now
        )
        assert first is not None and first.acquired
        assert not restarted.release_heavy_job(
            "search-1", lease_token="crashed", now=now
        )


def test_stale_owner_is_requeued_before_the_next_family(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    _admit(
        database,
        [
            ("archive_sync", "archive-1", now),
            ("experiments", "experiments-1", now + timedelta(seconds=1)),
        ],
    )
    with SqliteStudioRunStore(database) as store:
        assert store.claim_heavy_job(
            "archive_sync",
            "archive-1",
            lease_token="expired",
            now=now,
            lease_seconds=1,
        )
        blocked = store.claim_heavy_job(
            "experiments",
            "experiments-1",
            lease_token="next",
            now=now + timedelta(seconds=2),
            lease_seconds=1,
        )
        assert blocked is not None and not blocked.acquired
        assert blocked.blocking_job_id is None
        assert store.next_heavy_job() == ("archive_sync", "archive-1")
        recovered = store.claim_heavy_job(
            "archive_sync",
            "archive-1",
            lease_token="recovered",
            now=now + timedelta(seconds=2),
        )
        assert recovered is not None and recovered.acquired
        assert store.release_heavy_job(
            "archive-1", lease_token="recovered", now=now + timedelta(seconds=2)
        )
        admitted_next = store.claim_heavy_job(
            "experiments",
            "experiments-1",
            lease_token="next-after-recovery",
            now=now + timedelta(seconds=2),
        )
        assert admitted_next is not None and admitted_next.acquired
        capacities = store.list_heavy_job_admissions()
    assert capacities[0].state == "RELEASED"
    assert capacities[1].state == "RUNNING"


def test_queued_cancellation_never_claims_or_executes(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    _admit(
        database,
        [
            ("benchmarks", "benchmark-1", now),
            ("research", "research-1", now + timedelta(seconds=1)),
        ],
    )
    with SqliteStudioRunStore(database) as store:
        assert store.claim_heavy_job(
            "benchmarks", "benchmark-1", lease_token="owner", now=now
        )
        cancelled = store.cancel_heavy_job("research-1", now=now)
        assert cancelled is not None and cancelled.state == "CANCELLED"
        assert store.release_heavy_job(
            "benchmark-1", lease_token="owner", now=now
        )
        cancelled_claim = store.claim_heavy_job(
            "research", "research-1", lease_token="cancelled", now=now
        )
        assert cancelled_claim is not None and not cancelled_claim.acquired
        assert cancelled_claim.state == "CANCELLED"


def test_release_is_exactly_once_and_admits_next(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    _admit(
        database,
        [
            ("research", "research-1", now),
            ("research_search", "search-1", now + timedelta(seconds=1)),
        ],
    )
    with SqliteStudioRunStore(database) as store:
        assert store.claim_heavy_job(
            "research", "research-1", lease_token="owner", now=now
        )
        assert store.release_heavy_job(
            "research-1", lease_token="owner", now=now
        )
        assert not store.release_heavy_job(
            "research-1", lease_token="owner", now=now
        )
        assert store.next_heavy_job() == ("research_search", "search-1")


def test_injected_cross_family_workers_observe_maximum_concurrency_one(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    now = datetime(2026, 1, 1, tzinfo=UTC)
    jobs = [
        (family, f"{family}-job", now + timedelta(seconds=index))
        for index, family in enumerate(HEAVY_STUDIO_JOB_FAMILIES[:4])
    ]
    _admit(database, jobs)
    active = 0
    maximum = 0
    active_lock = threading.Lock()
    completed: list[str] = []

    def worker(family: str, job_id: str) -> None:
        nonlocal active, maximum
        token = f"token-{job_id}"
        while True:
            with SqliteStudioRunStore(database) as store:
                claim = store.claim_heavy_job(
                    family, job_id, lease_token=token, now=now
                )
            if claim is not None and claim.acquired:
                break
            time.sleep(0.002)
        with active_lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.01)
        with active_lock:
            active -= 1
            completed.append(job_id)
        with SqliteStudioRunStore(database) as store:
            assert store.release_heavy_job(job_id, lease_token=token, now=now)

    threads = [
        threading.Thread(target=worker, args=job[:2]) for job in jobs
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert all(not thread.is_alive() for thread in threads)
    assert completed == [job[1] for job in jobs]
    assert maximum == 1
