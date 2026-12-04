from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from backend import research_ticket16_worker as worker
from backend.schemas import (
    Ticket16CandidateEvidenceIdentity,
    Ticket16CandidateEvidenceJob,
    Ticket16CandidateEvidenceRequest,
)
from backend.studio_runs import SqliteStudioRunStore


def _job() -> Ticket16CandidateEvidenceJob:
    now = datetime.now(timezone.utc)
    request = Ticket16CandidateEvidenceRequest(
        project_id="project-worker",
        search_job_id="search-worker",
        candidate_ordinal=2,
        result_id="result-worker",
        selection_id="selection-worker",
        search_family_identity="family-worker",
        candidate_configuration_identity="configuration-worker",
        engine_configuration_identity="engine-worker",
        source_dataset_identity="dataset-worker",
        source_range_identity="range-worker",
    )
    identity = Ticket16CandidateEvidenceIdentity(
        **request.model_dump(),
        request_digest="digest-request",
        cache_key="cache-worker",
    )
    return Ticket16CandidateEvidenceJob(
        id="ticket16-worker",
        status="QUEUED",
        created_at=now,
        updated_at=now,
        request=request,
        identity=identity,
    )


def _admit(store: SqliteStudioRunStore, job: Ticket16CandidateEvidenceJob) -> None:
    assert store.save_ticket16_candidate_evidence_job(job)
    store.register_heavy_job(
        worker.TICKET16_CANDIDATE_FAMILY, job.id, created_at=job.created_at
    )
    admission = store.claim_heavy_job(
        worker.TICKET16_CANDIDATE_FAMILY, job.id, lease_token="capacity-worker"
    )
    assert admission is not None and admission.acquired


def _resolved() -> worker._ResolvedInputs:
    identity = worker.Ticket16CandidateIdentity(
        project_id="project-worker",
        selection_id="selection-worker",
        search_job_id="search-worker",
        trial_ordinal=2,
        search_family_identity="family-worker",
        candidate_configuration_identity="configuration-worker",
        engine_configuration_identity="engine-worker",
        source_dataset_identity="dataset-worker",
        source_range_identity="range-worker",
    )
    return worker._ResolvedInputs(
        identity=identity,
        selection=SimpleNamespace(selection_id="selection-worker"),
        base_configuration={"symbol": "BTCEUR", "initial_cash": 250},
        search_space={"grid.initial_width": [0.1, 0.2]},
        candidate_configurations=[
            {"grid.initial_width": 0.1},
            {"grid.initial_width": 0.2},
        ],
    )


def test_worker_publishes_artifact_before_completed_job(tmp_path: Path, monkeypatch):
    database = tmp_path / "studio.sqlite"
    queued = _job()
    with SqliteStudioRunStore(database) as store:
        _admit(store, queued)

    resolved = _resolved()
    monkeypatch.setattr(worker, "_resolve_inputs", lambda _job, _store: resolved)
    published: list[dict] = []

    def produce(**kwargs):
        assert kwargs["identity"] == resolved.identity
        assert kwargs["search_space"] == resolved.search_space
        assert kwargs["candidate_configurations"] == resolved.candidate_configurations
        return {"artifact_kind": "ticket16-standalone-development/v1"}

    def save_artifact(self, artifact):
        published.append(artifact)
        return {**artifact, "content_digest": "sha256:published-artifact"}

    monkeypatch.setattr(worker, "produce_ticket16_candidate_artifact", produce)
    monkeypatch.setattr(
        SqliteStudioRunStore, "save_ticket16_development_artifact", save_artifact
    )
    worker.execute_ticket16_candidate_evidence_job(
        queued.id, database, archive_repository=object(), worker_id="ticket16-test"
    )

    with SqliteStudioRunStore(database) as store:
        completed = store.get_ticket16_candidate_evidence_job(queued.id)
    assert published == [{"artifact_kind": "ticket16-standalone-development/v1"}]
    assert completed is not None
    assert completed.status == "COMPLETED"
    assert completed.artifact_id == "sha256:published-artifact"
    assert completed.progress == 100


def test_worker_fails_closed_when_backend_candidate_rebinding_fails(
    tmp_path: Path, monkeypatch
):
    database = tmp_path / "studio.sqlite"
    queued = _job()
    with SqliteStudioRunStore(database) as store:
        _admit(store, queued)

    def reject(_job, _store):
        raise worker.Ticket16CandidateWorkerError("exact Search trial is unavailable")

    monkeypatch.setattr(worker, "_resolve_inputs", reject)
    worker.execute_ticket16_candidate_evidence_job(
        queued.id, database, archive_repository=object(), worker_id="ticket16-test"
    )
    with SqliteStudioRunStore(database) as store:
        failed = store.get_ticket16_candidate_evidence_job(queued.id)
    assert failed is not None
    assert failed.status == "FAILED"
    assert failed.artifact_id is None
    assert failed.error == "Ticket16CandidateWorkerError: exact Search trial is unavailable"


def test_worker_observes_cancellation_from_producer_progress(tmp_path: Path, monkeypatch):
    database = tmp_path / "studio.sqlite"
    queued = _job()
    with SqliteStudioRunStore(database) as store:
        _admit(store, queued)
    monkeypatch.setattr(worker, "_resolve_inputs", lambda _job, _store: _resolved())
    published: list[dict] = []

    def produce(**kwargs):
        with SqliteStudioRunStore(database) as store:
            store.cancel_ticket16_candidate_evidence_job(queued.id)
        kwargs["progress"]("walk-forward", 0.5)
        raise AssertionError("cancelled producer should stop at the callback")

    monkeypatch.setattr(worker, "produce_ticket16_candidate_artifact", produce)
    monkeypatch.setattr(
        SqliteStudioRunStore,
        "save_ticket16_development_artifact",
        lambda _self, artifact: published.append(artifact),
    )
    worker.execute_ticket16_candidate_evidence_job(
        queued.id, database, archive_repository=object(), worker_id="ticket16-test"
    )
    with SqliteStudioRunStore(database) as store:
        cancelled = store.get_ticket16_candidate_evidence_job(queued.id)
    assert cancelled is not None
    assert cancelled.status == "CANCELLED"
    assert cancelled.artifact_id is None
    assert published == []


def test_worker_does_not_run_without_shared_heavy_capacity(tmp_path: Path, monkeypatch):
    database = tmp_path / "studio.sqlite"
    queued = _job()
    with SqliteStudioRunStore(database) as store:
        assert store.save_ticket16_candidate_evidence_job(queued)
    monkeypatch.setattr(
        worker,
        "_resolve_inputs",
        lambda *_args: pytest.fail("candidate resolution should wait for admission"),
    )
    with pytest.raises(worker.Ticket16CandidateWorkerError, match="capacity admission"):
        worker.execute_ticket16_candidate_evidence_job(
            queued.id, database, archive_repository=object(), worker_id="ticket16-test"
        )


def test_input_resolution_rebuilds_backend_fold_selection_and_exact_result(
    monkeypatch,
):
    from backend.research_ticket16_binding import resolve_ticket16_artifact

    queued = _job()
    trial = SimpleNamespace(
        ordinal=2,
        status="COMPLETED",
        result_id="result-worker",
        configuration_identity="configuration-worker",
        engine_configuration_identity="engine-worker",
        parameters={"grid.initial_width": 0.1},
    )
    selection = SimpleNamespace(
        selection_id="selection-worker",
        project_id="project-worker",
        role="strict_replay",
        strict_replay_readiness="ready",
        dataset_identity="dataset-worker",
        range_identity="range-worker",
        symbol="BTCEUR",
        quote_asset="EUR",
        dataset_id="archive-dataset",
        requested_start=datetime(2020, 1, 1, tzinfo=timezone.utc),
        requested_end=datetime(2025, 1, 1, tzinfo=timezone.utc),
        interval="1mo",
    )

    class SearchJob(SimpleNamespace):
        def model_copy(self, *, update):
            return SearchJob(**{**vars(self), **update})

    search_job = SearchJob(
        id="search-worker",
        project_id="project-worker",
        status="COMPLETED",
        preview=SimpleNamespace(
            project_id="project-worker",
            family_identity="family-worker",
            dataset_identity="dataset-worker",
            range_identity="range-worker",
            execution_mode="parameter_search",
            normalized_domains=[
                SimpleNamespace(path="grid.initial_width", values=[0.1, 0.2])
            ],
        ),
        identity=SimpleNamespace(
            project="project-worker",
            family="family-worker",
            request="request-worker",
            dataset="dataset-worker",
            range="range-worker",
        ),
        trials=[trial],
    )
    project = SimpleNamespace(
        id="project-worker",
        references=SimpleNamespace(
            search="search-worker",
            data="selection-worker",
            configuration="configuration-record",
        ),
    )
    configuration = SimpleNamespace(project_id="project-worker")

    class Store:
        def get_project(self, _key):
            return project

        def get_data_selection(self, _key):
            return selection

        def get_research_search_job(self, _key):
            return search_job

        def get_research_search_trial(self, _job, _ordinal):
            return trial

        def get_configuration(self, _key):
            return configuration

        def get_ticket16_development_artifact(self, _lookup):
            return None

    class Spec:
        def model_dump(self, **_kwargs):
            return {"initial_cash": 250}

    monkeypatch.setattr(
        worker,
        "_trial_request",
        lambda *_args: SimpleNamespace(spec=Spec()),
    )
    monkeypatch.setattr(worker, "_trial_result_id", lambda *_args: "result-worker")
    monkeypatch.setattr(worker, "build_search_trial_result", lambda *_a, **_k: object())
    monkeypatch.setattr(
        worker,
        "build_gridlab_studio_configuration",
        lambda: object(),
    )
    monkeypatch.setattr(
        worker,
        "build_gridlab_run_configuration_preview",
        lambda *_args, **_kwargs: SimpleNamespace(
            effective_identity="engine-worker",
            effective={"symbol": "BTCEUR", "initial_cash": 250},
        ),
    )

    class Backtest:
        def model_dump(self, **_kwargs):
            return {"symbol": "BTCEUR", "initial_cash": 250}

    monkeypatch.setattr(worker, "effective_spec_to_backtest_request", lambda _x: Backtest())
    monkeypatch.setattr(worker, "assert_engine_parity", lambda *_args: None)
    monkeypatch.setattr(worker, "resolve_ticket16_artifact", resolve_ticket16_artifact)

    resolved = worker._resolve_inputs(queued, Store())
    assert resolved.identity.search_job_id == "search-worker"
    assert resolved.identity.candidate_configuration_identity == "configuration-worker"
    assert resolved.search_space == {"grid.initial_width": [0.1, 0.2]}
    assert resolved.candidate_configurations == [
        {"grid.initial_width": 0.1},
        {"grid.initial_width": 0.2},
    ]


def test_worker_renews_job_lease_during_quiet_producer_stage(tmp_path, monkeypatch):
    database = tmp_path / "studio.sqlite"
    queued = _job()
    with SqliteStudioRunStore(database) as store:
        _admit(store, queued)
    monkeypatch.setattr(worker, "_resolve_inputs", lambda _job, _store: _resolved())
    monkeypatch.setattr(worker, "JOB_LEASE_HEARTBEAT_SECONDS", 0.01)
    producer_started = threading.Event()
    release_producer = threading.Event()
    saved_artifacts: list[dict] = []

    def produce(**_kwargs):
        producer_started.set()
        assert release_producer.wait(timeout=2)
        return {"artifact_kind": "ticket16-standalone-development/v1"}

    def save_artifact(_self, artifact):
        saved_artifacts.append(artifact)
        return {**artifact, "content_digest": "sha256:heartbeat-artifact"}

    monkeypatch.setattr(worker, "produce_ticket16_candidate_artifact", produce)
    monkeypatch.setattr(
        SqliteStudioRunStore, "save_ticket16_development_artifact", save_artifact
    )
    thread = threading.Thread(
        target=worker.execute_ticket16_candidate_evidence_job,
        args=(queued.id, database, object()),
        kwargs={"worker_id": "ticket16-heartbeat-test"},
    )
    thread.start()
    try:
        assert producer_started.wait(timeout=2)
        deadline = time.monotonic() + 2
        heartbeat_seen = False
        while time.monotonic() < deadline:
            with SqliteStudioRunStore(database) as store:
                row = store._connection.execute(
                    "SELECT lease_expires_at FROM "
                    "studio_ticket16_candidate_evidence_jobs WHERE job_id = ?",
                    (queued.id,),
                ).fetchone()
                heartbeat_seen = (
                    row is not None
                    and datetime.fromisoformat(row[0]).timestamp()
                    > datetime.now(timezone.utc).timestamp() + 55
                )
            if heartbeat_seen:
                break
            time.sleep(0.01)
        assert heartbeat_seen
    finally:
        release_producer.set()
        thread.join(timeout=3)
    assert not thread.is_alive()
    with SqliteStudioRunStore(database) as store:
        result = store.get_ticket16_candidate_evidence_job(queued.id)
    assert result is not None and result.status == "COMPLETED"
    assert result.artifact_id == "sha256:heartbeat-artifact"
    assert saved_artifacts
