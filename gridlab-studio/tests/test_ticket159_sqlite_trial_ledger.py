from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from backend.research_performance_exposure_inventory import _search_metadata_source
from backend.studio_runs import (
    _SEARCH_TRIAL_LEDGER_MIGRATION_ID,
    ResultArtifactIntegrityError,
    _summary_json,
    SqliteStudioRunStore,
)
from test_ticket57_results_workspace import NOW, _completed_trial, _project, _search_job


def _job(project_id: str, job_id: str, count: int, storage: str = "artifacts"):
    trials = [
        _completed_trial(ordinal).model_copy(
            update={"status": "PENDING", "result": None}
        )
        for ordinal in range(count)
    ]
    base = _search_job(
        project_id,
        job_id=job_id,
        status="QUEUED",
        trials=trials,
        winner_eligible=False,
    )
    return base.model_copy(
        update={
            "result_storage": storage,
            "request": base.request.model_copy(update={"trial_budget": count}),
            "preview": base.preview.model_copy(
                update={
                    "raw_combination_count": count,
                    "evaluated_trial_budget": count,
                    "generated_trial_count": count,
                }
            ),
            "planned_trials": count,
            "trials": trials,
            "status": "QUEUED",
            "phase": "QUEUED",
            "progress": 0,
            "started_at": None,
            "completed_at": None,
            "worker_id": None,
            "claimed_at": None,
        }
    )


def _writes(statements: list[str]) -> list[str]:
    return [
        statement
        for statement in statements
        if statement.lstrip().upper().startswith(
            ("INSERT", "UPDATE", "DELETE", "REPLACE")
        )
    ]


def test_trial_claim_and_seal_write_only_one_trial_row_and_artifact_reads_use_it(
    tmp_path: Path,
) -> None:
    project = _project()
    job = _job(project.id, "ticket159-normalized-artifacts", 64)
    database = tmp_path / "studio.sqlite3"

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        worker = "worker-159"
        assert store.claim_research_search_job(
            job.id, worker_id=worker, now=NOW + timedelta(minutes=1)
        )
        connection = store._connection
        payload_before = connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job.id,),
        ).fetchone()[0]
        summary_before = connection.execute(
            "SELECT summary_json FROM studio_research_search_job_summaries WHERE job_id = ?",
            (job.id,),
        ).fetchone()[0]
        assert json.loads(summary_before)["trials"] == []

        statements: list[str] = []
        connection.set_trace_callback(statements.append)
        claimed = store.claim_research_search_trial(
            job.id, 0, worker_id=worker, now=NOW + timedelta(minutes=2)
        )
        claim_writes = _writes(statements)
        assert claimed is not None and claimed.trials[0].status == "RUNNING"
        assert sum(
            "INSERT OR REPLACE INTO STUDIO_RESEARCH_SEARCH_JOB_TRIALS" in statement.upper()
            for statement in claim_writes
        ) == 1
        assert not any(
            "STUDIO_RESEARCH_SEARCH_JOB_SUMMARIES" in statement.upper()
            or "STUDIO_RESEARCH_SEARCH_JOBS " in statement.upper()
            for statement in claim_writes
        )

        statements.clear()
        sealed = store.seal_research_search_trial(
            job.id,
            0,
            _completed_trial(0),
            worker_id=worker,
            now=NOW + timedelta(minutes=3),
        )
        seal_writes = _writes(statements)
        connection.set_trace_callback(None)
        assert sealed is not None
        assert sealed.trials[0].status == "COMPLETED"
        assert sealed.trials[0].artifact_id
        assert sum(
            "INSERT OR REPLACE INTO STUDIO_RESEARCH_SEARCH_JOB_TRIALS" in statement.upper()
            for statement in seal_writes
        ) == 1
        assert not any(
            "STUDIO_RESEARCH_SEARCH_JOB_SUMMARIES" in statement.upper()
            or "STUDIO_RESEARCH_SEARCH_JOBS " in statement.upper()
            for statement in seal_writes
        )
        assert connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job.id,),
        ).fetchone()[0] == payload_before
        assert connection.execute(
            "SELECT summary_json FROM studio_research_search_job_summaries WHERE job_id = ?",
            (job.id,),
        ).fetchone()[0] == summary_before

        artifact = store.get_research_search_trial_artifact(
            project.id,
            job.id,
            0,
            "overview",
            expected_result_id=sealed.trials[0].result_id,
        )
        assert artifact["payload"]
        status = store.get_research_search_job_status(job.id)
        assert status is not None and status.trials[0].status == "COMPLETED"
        inventory = _search_metadata_source(store, [], project.id)
        inventory_job = next(item for item in inventory if item["id"] == job.id)
        assert inventory_job["trials"][0]["status"] == "COMPLETED"


def test_resume_and_embedded_detail_reads_use_normalized_trial_state(
    tmp_path: Path,
) -> None:
    project = _project()
    job = _job(project.id, "ticket159-normalized-legacy", 2, storage="embedded")
    pending = job.trials[0].model_copy(update={"status": "RUNNING"})
    prior_result = dict(_completed_trial(1).result)
    prior_result["synthetic_legacy_marker"] = "preserve-me"
    completed = _completed_trial(1).model_copy(
        update={"status": "COMPLETED", "result": prior_result}
    )
    job = job.model_copy(
        update={
            "status": "RUNNING",
            "phase": "REPLAYING",
            "started_at": NOW,
            "updated_at": NOW,
            "worker_id": "dead-worker",
            "claimed_at": NOW,
            "attempt_count": 1,
            "attempted_trials": 2,
            "completed_trials": 1,
            "trials": [pending, completed],
        }
    )
    database = tmp_path / "legacy.sqlite3"

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        payload_before = store._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job.id,),
        ).fetchone()[0]

    with SqliteStudioRunStore(database) as store:
        resumed = store.claim_research_search_job(
            job.id,
            worker_id="replacement-worker",
            now=NOW + timedelta(seconds=45),
        )
        assert resumed is not None
        assert resumed.trials[0].status == "PENDING"
        assert resumed.trials[1].status == "COMPLETED"
        detail = store.get_research_search_job(job.id)
        assert detail is not None
        assert detail.trials[1].result["synthetic_legacy_marker"] == "preserve-me"

        claimed = store.claim_research_search_trial(
            job.id,
            0,
            worker_id="replacement-worker",
            now=NOW + timedelta(seconds=46),
        )
        assert claimed is not None and claimed.trials[0].status == "RUNNING"
        sealed = store.seal_research_search_trial(
            job.id,
            0,
            _completed_trial(0),
            worker_id="replacement-worker",
            now=NOW + timedelta(seconds=47),
        )
        assert sealed is not None and sealed.trials[0].status == "COMPLETED"
        assert sealed.trials[1].result["synthetic_legacy_marker"] == "preserve-me"
        assert store._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job.id,),
        ).fetchone()[0] == payload_before

        detail_after = store.get_research_search_job(job.id)
        assert detail_after is not None
        assert detail_after.trials[0].result == _completed_trial(0).result
        assert detail_after.trials[1].result["synthetic_legacy_marker"] == "preserve-me"


def test_pre_ticket159_summary_is_readable_and_rows_backfill_on_resume(
    tmp_path: Path,
) -> None:
    project = _project()
    job = _job(project.id, "ticket159-pre-migration", 2)
    database = tmp_path / "pre-migration.sqlite3"

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        # Recreate the pre-Ticket 159 format: the whole result-free trial
        # ledger lives in summary_json and no normalized trial table exists.
        store._connection.execute(
            "UPDATE studio_research_search_job_summaries SET summary_json = ? "
            "WHERE job_id = ?",
            (_summary_json(job), job.id),
        )
        store._connection.execute(
            "DROP TABLE studio_research_search_job_trials"
        )
        store._connection.execute(
            "DELETE FROM studio_schema_migrations WHERE migration_id = ?",
            (_SEARCH_TRIAL_LEDGER_MIGRATION_ID,),
        )
        store._connection.commit()

    with SqliteStudioRunStore(database) as store:
        legacy_status = store.get_research_search_job_status(job.id)
        assert legacy_status is not None
        assert [trial.status for trial in legacy_status.trials] == ["PENDING", "PENDING"]
        legacy_page, legacy_count = store._read_search_trial_page_in_transaction(
            job.id, limit=2
        )
        assert legacy_count == 2
        assert [trial.ordinal for trial in legacy_page] == [0, 1]
        assert store.get_research_search_trial(job.id, 1).ordinal == 1
        assert store._connection.execute(
            "SELECT COUNT(*) FROM studio_research_search_job_trials WHERE job_id = ?",
            (job.id,),
        ).fetchone()[0] == 0

        resumed = store.claim_research_search_job(
            job.id, worker_id="migration-worker", now=NOW + timedelta(minutes=1)
        )
        assert resumed is not None and len(resumed.trials) == 2
        rows = store._connection.execute(
            "SELECT trial_ordinal, trial_json FROM studio_research_search_job_trials "
            "WHERE job_id = ? ORDER BY trial_ordinal",
            (job.id,),
        ).fetchall()
        assert [row[0] for row in rows] == [0, 1]
        assert all(json.loads(row[1])["status"] == "PENDING" for row in rows)


def test_store_migration_does_not_change_the_legacy_job_payload(
    tmp_path: Path,
) -> None:
    project = _project()
    job = _job(project.id, "ticket159-migration-payload", 1)
    database = tmp_path / "migration-payload.sqlite3"
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        before = store._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job.id,),
        ).fetchone()[0]
        store._connection.execute(
            "DROP TABLE studio_research_search_job_trials"
        )
        store._connection.execute(
            "DELETE FROM studio_schema_migrations WHERE migration_id = ?",
            (_SEARCH_TRIAL_LEDGER_MIGRATION_ID,),
        )
        store._connection.commit()

    with SqliteStudioRunStore(database) as store:
        after = store._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job.id,),
        ).fetchone()[0]
        assert after == before


def test_partial_normalized_ledger_fails_closed_for_status_and_inventory(
    tmp_path: Path,
) -> None:
    project = _project()
    job = _job(project.id, "ticket159-partial-ledger", 2)
    with SqliteStudioRunStore(tmp_path / "partial-ledger.sqlite3") as store:
        store.save_project(project)
        store.save_research_search_job(job)
        store._connection.execute(
            "DELETE FROM studio_research_search_job_trials "
            "WHERE job_id = ? AND trial_ordinal = 1",
            (job.id,),
        )
        store._connection.commit()

        with pytest.raises(ResultArtifactIntegrityError, match="ledger is incomplete"):
            store.get_research_search_job_status(job.id)
        with pytest.raises(ResultArtifactIntegrityError, match="ledger is incomplete"):
            store.get_research_search_job_operator_status(job.id)
        with pytest.raises(ResultArtifactIntegrityError, match="ledger is incomplete"):
            store.get_research_search_trial(job.id, 0)

        errors: list[str] = []
        rows = _search_metadata_source(store, errors, project.id)
        assert rows == []
        assert errors == [
            f"Search normalized trial ledger is incomplete for job {job.id}"
        ]
