from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.research_artifacts import (
    ARTIFACT_SECTIONS,
    ResultArtifactIntegrityError,
    partition_payloads,
)
from backend.research_results import build_results_catalogue, build_search_trial_result
from backend.studio_runs import SqliteStudioRunStore
from backend.studio_runs import studio_run_store

from test_ticket57_results_workspace import (
    _completed_trial,
    _project,
    _search_job,
)


def _artifact_job(project_id: str, job_id: str = "artifact-job"):
    completed = _completed_trial(0)
    failed_with_evidence = _completed_trial(1).model_copy(
        update={"status": "FAILED", "error": "engine identity mismatch"}
    )
    trials = [
        completed,
        failed_with_evidence,
        _completed_trial(0).model_copy(update={"ordinal": 2, "status": "INVALID", "result": None}),
        _completed_trial(0).model_copy(update={"ordinal": 3, "status": "DUPLICATE", "result": None}),
        _completed_trial(0).model_copy(update={"ordinal": 4, "status": "REJECTED", "result": None}),
        _completed_trial(0).model_copy(update={"ordinal": 5, "status": "FAILED", "result": None}),
        _completed_trial(0).model_copy(update={"ordinal": 6, "status": "CANCELLED", "result": None}),
        _completed_trial(0).model_copy(update={"ordinal": 7, "status": "PENDING", "result": None}),
    ]
    job = _search_job(
        project_id,
        job_id=job_id,
        status="CANCELLED",
        trials=trials,
        winner_eligible=False,
    )
    return job.model_copy(
        update={
            "result_storage": "artifacts",
            "preview": job.preview.model_copy(update={"generated_trial_count": 8}),
            "planned_trials": 8,
            "attempted_trials": 4,
            "completed_trials": 1,
            "failed_trials": 2,
            "invalid_trials": 1,
            "duplicate_trials": 1,
            "rejected_trials": 1,
        }
    )


def test_terminal_trial_outcomes_round_trip_as_compact_immutable_artifacts(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    job = _artifact_job(project.id)

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)

        raw_job = store._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job.id,),
        ).fetchone()[0]
        assert len(raw_job.encode()) < 100_000
        persisted = store.get_research_search_job(job.id)
        assert persisted is not None
        assert all(trial.result is None for trial in persisted.trials)
        assert persisted.trials[0].artifact_id
        assert persisted.trials[1].artifact_id
        assert [trial.status for trial in persisted.trials] == [
            "COMPLETED", "FAILED", "INVALID", "DUPLICATE", "REJECTED", "FAILED", "CANCELLED", "PENDING"
        ]

        for section in ARTIFACT_SECTIONS:
            actual = store.get_research_search_trial_artifact(
                project.id,
                job.id,
                0,
                section,
                expected_result_id=persisted.trials[0].result_id,
            )
            assert actual["payload"] == partition_payloads(job.trials[0].result)[section]

        detail = build_search_trial_result(project.id, job.id, 0, store)
        assert str(detail.overview.net_return) == "0.1"
        assert detail.identities.dataset == job.identity.dataset
        assert detail.provenance.unverified_sections == [
            "engine", "paired_cycles", "terminal_disposal"
        ]

        sizes = store.measure_research_trial_artifact_storage(job.id)
        assert sizes["job_row_bytes"] < 100_000
        assert sizes["summary_bytes"] > 0
        assert sizes["detailed_artifact_bytes"] > 0
        assert sizes["index_bytes"] >= 0


def test_results_catalogue_never_opens_artifact_or_legacy_detail_rows(tmp_path: Path, monkeypatch):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    job = _artifact_job(project.id)
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)

        def fail_detail(*_args, **_kwargs):
            raise AssertionError("catalogue must use compact summaries")

        def fail_artifact(*_args, **_kwargs):
            raise AssertionError("catalogue must not read artifact partitions")

        persisted = store.get_research_search_job_status(job.id)
        assert persisted is not None
        monkeypatch.setattr(store, "get_research_search_job", fail_detail)
        monkeypatch.setattr(store, "get_research_search_trial_artifact", fail_artifact)
        catalogue = build_results_catalogue(project.id, store)

    candidate = catalogue.items[0].candidates[0]
    assert candidate.result_id == persisted.trials[0].result_id
    assert str(candidate.net_return) == "0.1"


def test_catalogue_hides_completed_trial_when_artifact_binding_is_missing(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    job = _artifact_job(project.id, "missing-binding-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        store._connection.execute(
            "DELETE FROM studio_research_trial_artifact_bindings "
            "WHERE job_id = ? AND trial_ordinal = 0",
            (job.id,),
        )
        store._connection.commit()
        catalogue = build_results_catalogue(project.id, store)

    item = next(item for item in catalogue.items if item.job_id == job.id)
    candidate = next(candidate for candidate in item.candidates if candidate.ordinal == 0)
    assert candidate.result_id is None
    assert candidate.lifecycle == "stale"


def test_artifact_corruption_missing_partition_and_wrong_identity_fail_closed(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    job = _artifact_job(project.id)
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        artifact_id = store.get_research_search_job(job.id).trials[0].artifact_id

        store._connection.execute(
            "UPDATE studio_research_trial_artifact_sections SET payload_blob = "
            "substr(payload_blob, 1, 5) "
            "WHERE artifact_id = ? AND section_key = 'performance'",
            (artifact_id,),
        )
        store._connection.commit()
        with pytest.raises(ResultArtifactIntegrityError, match="integrity check"):
            store.get_research_search_trial_artifact(project.id, job.id, 0, "performance")

        store._connection.execute(
            "DELETE FROM studio_research_trial_artifact_sections "
            "WHERE artifact_id = ? AND section_key = 'performance'",
            (artifact_id,),
        )
        store._connection.commit()
        with pytest.raises(ResultArtifactIntegrityError, match="section is missing"):
            store.get_research_search_trial_artifact(project.id, job.id, 0, "performance")

        store._connection.execute(
            "UPDATE studio_research_trial_artifact_bindings SET result_id = ? "
            "WHERE job_id = ? AND trial_ordinal = 0",
            ("research-result:wrong", job.id),
        )
        store._connection.commit()
        with pytest.raises(ResultArtifactIntegrityError, match="identity mismatch"):
            store.get_research_search_trial_artifact(
                project.id, job.id, 0, "overview", expected_result_id=job.trials[0].result_id
            )


def test_artifact_publication_rejects_a_result_id_that_does_not_match_the_result(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    trial = _completed_trial(0).model_copy(update={"result_id": "research-result:wrong"})
    job = _artifact_job(project.id, "wrong-result-id-job").model_copy(
        update={"trials": [trial]}
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        with pytest.raises(ResultArtifactIntegrityError, match="does not match"):
            store.save_research_search_job(job)
        assert store._connection.execute(
            "SELECT COUNT(*) FROM studio_research_trial_artifacts"
        ).fetchone()[0] == 0


@pytest.mark.parametrize("column", ["result_digest", "result_byte_length"])
def test_result_digest_and_byte_length_tampering_fail_closed(tmp_path: Path, column: str):
    database = tmp_path / f"tampered-{column}.sqlite3"
    project = _project()
    job = _artifact_job(project.id, f"tampered-{column}-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        expression = f"{column} || 'tamper'" if column == "result_digest" else f"{column} + 1"
        store._connection.execute(
            f"UPDATE studio_research_trial_artifacts SET {column} = {expression} "
            "WHERE artifact_id = (SELECT artifact_id FROM "
            "studio_research_trial_artifact_bindings WHERE job_id = ? AND trial_ordinal = 0)",
            (job.id,),
        )
        store._connection.commit()
        with pytest.raises(ResultArtifactIntegrityError, match="integrity check"):
            store.get_research_search_trial_artifact(project.id, job.id, 0, "overview")


def test_partial_artifact_publication_rolls_back_without_reaching_the_trial_ledger(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    job = _artifact_job(project.id, "partial-job").model_copy(
        update={"trials": [_completed_trial(0)], "preview": _artifact_job(project.id).preview.model_copy(update={"generated_trial_count": 1})}
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store._artifact_write_hook = lambda stage: (_ for _ in ()).throw(
            RuntimeError(f"injected failure at {stage}")
        )
        with pytest.raises(RuntimeError, match="injected failure"):
            store.save_research_search_job(job)
        assert store._connection.execute(
            "SELECT COUNT(*) FROM studio_research_search_jobs"
        ).fetchone()[0] == 0
        assert store._connection.execute(
            "SELECT COUNT(*) FROM studio_research_trial_artifacts"
        ).fetchone()[0] == 0
        assert store._connection.execute(
            "SELECT COUNT(*) FROM studio_research_trial_artifact_sections"
        ).fetchone()[0] == 0


def test_restart_and_cache_hit_preserve_artifact_reachability(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    source = _artifact_job(project.id, "source-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(source)
        store.save_research_search_job(source)
        restored = store.get_research_search_job_status(source.id)
        assert restored is not None and restored.trials[0].artifact_id

        cached = restored.model_copy(
            update={
                "id": "cached-job",
                "cache_hit": True,
                "cached_from_job_id": source.id,
                "created_at": source.created_at,
                "updated_at": source.updated_at,
            }
        )
        store.save_research_search_job(cached)
        store.save_research_search_job(cached)
        cached_status = store.get_research_search_job_status("cached-job")
        assert cached_status is not None
        section = store.get_research_search_trial_artifact(
            project.id,
            "cached-job",
            0,
            "overview",
            expected_result_id=cached_status.trials[0].result_id,
        )
        assert section["artifact_id"] == restored.trials[0].artifact_id


def test_cancellation_materializes_unfinished_artifact_trial_outcomes(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    trials = [
        _completed_trial(0).model_copy(update={"status": "PENDING", "result": None}),
        _completed_trial(1).model_copy(update={"status": "RUNNING", "result": None}),
    ]
    job = _search_job(project.id, job_id="cancellation-job", status="RUNNING", trials=trials).model_copy(
        update={"result_storage": "artifacts"}
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        requested = store.cancel_research_search_job(job.id, include_details=False)
        assert requested is not None and requested.status == "CANCELLING"
        cancelled = store.finalize_cancelling_research_search_job(job.id)
        assert cancelled is not None and cancelled.status == "CANCELLED"
        assert [trial.status for trial in cancelled.trials] == ["CANCELLED", "CANCELLED"]
        assert all(trial.result is None for trial in cancelled.trials)


def test_http_section_route_returns_integrity_checked_partition(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    job = _artifact_job(project.id, "http-artifact-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        persisted = store.get_research_search_job_status(job.id)
        assert persisted is not None
        result_id = persisted.trials[0].result_id

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/studio/research/projects/{project.id}/results/"
                f"search-jobs/{job.id}/trials/0/sections/performance",
                params={"result_id": result_id},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["result_id"] == result_id
    assert payload["section"] == "performance"
    assert payload["payload"]["engine"]["metrics"]["total_return"] == 0.1


def test_legacy_embedded_projection_matches_artifact_projection(tmp_path: Path):
    database = tmp_path / "studio.sqlite3"
    project = _project()
    legacy = _search_job(project.id, job_id="migration-job", trials=[_completed_trial()])
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(legacy)
        embedded = build_search_trial_result(project.id, legacy.id, 0, store)

        migrated = legacy.model_copy(update={"result_storage": "artifacts"})
        store.save_research_search_job(migrated)
        artifact = build_search_trial_result(project.id, legacy.id, 0, store)

    assert artifact.result_id == embedded.result_id
    assert artifact.identities == embedded.identities
    assert artifact.overview == embedded.overview
    assert artifact.benchmark_comparison == embedded.benchmark_comparison
    assert artifact.provenance == embedded.provenance
