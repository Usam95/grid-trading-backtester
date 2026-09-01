from __future__ import annotations

from decimal import Decimal
import json
import shutil
from time import perf_counter
from pathlib import Path

import pytest

from backend.research_results import build_search_trial_result
from backend.studio_runs import SqliteStudioRunStore

from test_ticket57_results_workspace import (
    _completed_trial,
    _project,
    _search_job,
)


def _legacy_job(project_id: str, job_id: str = "legacy-contract-job"):
    return _search_job(
        project_id,
        job_id=job_id,
        trials=[_completed_trial(0)],
        winner_eligible=True,
    )


def test_migration_preserves_source_and_api_identity_metric_parity(tmp_path: Path):
    representative_database = tmp_path / "representative-studio.sqlite3"
    database = tmp_path / "representative-studio-copy.sqlite3"
    project = _project()
    base = _legacy_job(project.id)
    result = dict(base.trials[0].result or {})
    engine = dict(result["engine"])
    engine["equity_curve"] = [
        {"timestamp": index, "equity": "275.0"} for index in range(10_000)
    ]
    result["engine"] = engine
    legacy = base.model_copy(
        update={
            "trials": [base.trials[0].model_copy(update={"result": result})]
        }
    )

    with SqliteStudioRunStore(representative_database) as source_store:
        source_store.save_project(project)
        source_store.save_research_search_job(legacy)
    shutil.copy2(representative_database, database)

    with SqliteStudioRunStore(database) as store:
        source_payload = store._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (legacy.id,),
        ).fetchone()[0]
        store._connection.execute(
            "DELETE FROM studio_research_search_job_summaries WHERE job_id = ?",
            (legacy.id,),
        )
        store._connection.commit()
        before_status_started = perf_counter()
        assert store.get_research_search_job_status(legacy.id) is not None
        before_status_seconds = perf_counter() - before_status_started
        before = build_search_trial_result(
            project.id,
            legacy.id,
            0,
            store,
            allow_legacy_compatibility=True,
        )

        report = store.migrate_research_result_payloads(
            legacy.id, fail_fast=True
        )
        assert report["completed"] is True
        assert report["migrated_jobs"] == 1
        assert report["migrated_trials"] == 1

        compact_payload = store._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (legacy.id,),
        ).fetchone()[0]
        compact = json.loads(compact_payload)
        assert compact["result_storage"] == "artifacts"
        assert compact["trials"][0]["result"] is None
        assert len(compact_payload.encode("utf-8")) < len(source_payload.encode("utf-8"))

        artifact_created_at = store._connection.execute(
            "SELECT created_at FROM studio_research_trial_artifacts "
            "WHERE source_job_id = ? AND source_trial_ordinal = 0",
            (legacy.id,),
        ).fetchone()[0]
        assert artifact_created_at == legacy.updated_at.isoformat()

        preserved = store._connection.execute(
            "SELECT payload_json FROM studio_research_legacy_job_payloads "
            "WHERE job_id = ?",
            (legacy.id,),
        ).fetchone()[0]
        assert preserved == source_payload

        after = build_search_trial_result(project.id, legacy.id, 0, store)
        assert after.identities == before.identities
        assert after.overview == before.overview
        assert after.benchmark_comparison == before.benchmark_comparison
        assert after.provenance == before.provenance
        assert after.result_id == before.result_id
        assert after.overview == before.overview

        status = store.get_research_search_job_status(legacy.id)
        assert status is not None
        assert status.result_storage == "artifacts"
        assert status.trials[0].result is None
        assert store.get_research_search_job_details(legacy.id).trials[0].result is not None

        stages = store._connection.execute(
            "SELECT stage FROM studio_research_result_migrations WHERE job_id = ?",
            (legacy.id,),
        ).fetchone()[0]
        trial_stage = store._connection.execute(
            "SELECT stage FROM studio_research_trial_result_migrations "
            "WHERE job_id = ? AND trial_ordinal = 0",
            (legacy.id,),
        ).fetchone()[0]
        assert stages == "JOB_COMPACTED"
        assert trial_stage == "ARTIFACT_VERIFIED"

        sizes = store.measure_research_trial_artifact_storage(legacy.id)
        assert sizes["job_row_bytes"] == len(compact_payload.encode("utf-8"))
        assert sizes["preserved_legacy_source_bytes"] == len(
            source_payload.encode("utf-8")
        )
        assert sizes["detailed_artifact_bytes"] > 0

        after_status_started = perf_counter()
        assert store.get_research_search_job_status(legacy.id) is not None
        after_status_seconds = perf_counter() - after_status_started
        print(
            "TICKET74_STATUS_LATENCY_SECONDS "
            f"result_free_legacy={before_status_seconds:.6f} "
            f"compact={after_status_seconds:.6f}"
        )

        second = store.migrate_research_result_payloads(legacy.id, fail_fast=True)
        assert second["completed"] is True
        assert second["compatibility_policy"] == "read-only-preserved-source-v1"
        assert store._connection.execute(
            "SELECT COUNT(*) FROM studio_research_trial_artifacts WHERE source_job_id = ?",
            (legacy.id,),
        ).fetchone()[0] == 1


@pytest.mark.parametrize(
    "checkpoint",
    [
        "source-preserved",
        "artifact-sealed",
        "artifact-verified",
        "artifacts-verified",
        "job-compacted",
    ],
)
def test_interrupted_migration_resumes_after_each_committed_checkpoint(
    tmp_path: Path, checkpoint: str
):
    database = tmp_path / f"{checkpoint}.sqlite3"
    project = _project()
    legacy = _legacy_job(project.id, f"{checkpoint}-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(legacy)

        def interrupt(stage: str, job_id: str, ordinal: int | None):
            if stage == checkpoint and job_id == legacy.id:
                raise RuntimeError(f"stop at {stage}:{ordinal}")

        store._research_migration_hook = interrupt
        with pytest.raises(RuntimeError, match=f"stop at {checkpoint}"):
            store.migrate_research_result_payloads(legacy.id, fail_fast=True)

        preserved = store._connection.execute(
            "SELECT COUNT(*) FROM studio_research_legacy_job_payloads WHERE job_id = ?",
            (legacy.id,),
        ).fetchone()[0]
        assert preserved == 1

    with SqliteStudioRunStore(database) as resumed:
        report = resumed.migrate_research_result_payloads(
            legacy.id, fail_fast=True
        )
        assert report["completed"] is True
        compact = resumed.get_research_search_job_status(legacy.id)
        assert compact is not None
        assert compact.result_storage == "artifacts"
        assert compact.trials[0].result is None
        assert build_search_trial_result(project.id, legacy.id, 0, resumed).result_id


def test_status_and_job_list_are_result_free_for_a_pending_legacy_row(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    legacy = _legacy_job(project.id, "pending-compatibility-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(legacy)
        store._connection.execute(
            "DELETE FROM studio_research_search_job_summaries WHERE job_id = ?",
            (legacy.id,),
        )
        store._connection.commit()

        status = store.get_research_search_job_status(legacy.id)
        listed = store.list_research_search_jobs(project.id)

        assert status is not None
        assert status.trials[0].result is None
        assert listed[0].trials[0].result is None
        # The explicit compatibility adapter remains available until the
        # migration can be retried successfully.
        assert store.get_research_search_job_details(legacy.id).trials[0].result


def test_generic_cache_lookup_is_status_only_for_legacy_rows(tmp_path: Path, monkeypatch):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    legacy = _legacy_job(project.id, "cache-compatibility-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(legacy)

        def fail_detail(*_args, **_kwargs):
            raise AssertionError("cache lookup must not load legacy evidence")

        monkeypatch.setattr(store, "get_research_search_job_details", fail_detail)
        status = store.latest_research_search_job_by_cache_key(
            legacy.identity.cache_key, project.id
        )

    assert status is not None
    assert status.trials[0].result is None


def test_production_result_read_migrates_before_opening_legacy_detail(
    tmp_path: Path, monkeypatch
):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    legacy = _legacy_job(project.id, "result-read-migration-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(legacy)

        def fail_detail(*_args, **_kwargs):
            raise AssertionError("production Results must use migrated artifacts")

        monkeypatch.setattr(store, "get_research_search_job_details", fail_detail)
        result = build_search_trial_result(project.id, legacy.id, 0, store)

        persisted = store.get_research_search_job_status(legacy.id)

    assert result.overview.net_return == Decimal("0.1")
    assert persisted is not None
    assert persisted.result_storage == "artifacts"
    assert persisted.trials[0].artifact_id


def test_production_persistence_rejects_new_embedded_snapshot(
    tmp_path: Path,
):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    legacy = _legacy_job(project.id, "strict-persistence-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(legacy)
        with pytest.raises(
            ValueError, match="require immutable result artifacts"
        ):
            store.save_research_search_job(
                legacy, allow_legacy_embedded=False
            )
