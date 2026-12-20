"""Regression coverage for Ticket 68's live research progress contract."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.app import app
from backend.research_search import materialize_job
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
import backend.studio_runs as studio_runs_module
import backend.research_search_service as service_module
from gridlab.config.config import BacktestConfig
from gridlab.config.models import FeeConfig, SlippageConfig
from gridlab.core.models import Candle
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from gridlab.strategy.base import Strategy

from test_ticket56_parameter_search import _inputs
from test_ticket56_parameter_search import (
    isolate_planner_tests_from_workstation_capacity as isolate_planner_tests_from_workstation_capacity,
)
from test_ticket64_research_job_lifecycle import _job


class NoopStrategy(Strategy):
    def on_bar(self, ctx):
        return []


def test_store_does_not_rebuild_schema_on_every_request(tmp_path, monkeypatch) -> None:
    database = tmp_path / "studio.sqlite3"
    real_connect = sqlite3.connect
    schema_writes = 0

    class RecordingConnection:
        def __init__(self, connection):
            self._connection = connection

        def execute(self, sql, *args):
            nonlocal schema_writes
            if sql.lstrip().upper().startswith(("CREATE TABLE", "CREATE INDEX")):
                schema_writes += 1
            return self._connection.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._connection, name)

    def connect(*args, **kwargs):
        return RecordingConnection(real_connect(*args, **kwargs))

    monkeypatch.setattr(studio_runs_module.sqlite3, "connect", connect)
    with SqliteStudioRunStore(database):
        pass
    schema_writes = 0

    with SqliteStudioRunStore(database):
        pass

    assert schema_writes == 0


def _candles(count: int) -> list[Candle]:
    start = datetime(2021, 1, 1, tzinfo=timezone.utc)
    return [
        Candle(
            timestamp=start + timedelta(minutes=index),
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.0,
            volume=1.0,
            index=index,
        )
        for index in range(count)
    ]


def test_engine_reports_bounded_bar_progress_without_changing_result() -> None:
    candles = _candles(2_048)
    data = InMemoryDataSource(symbol="TEST", _candles=candles)
    config = BacktestConfig(
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
    )

    expected = BacktestEngine(config).run(data, NoopStrategy())
    reports: list[tuple[int, int]] = []
    actual = BacktestEngine(config).run(
        data,
        NoopStrategy(),
        progress_callback=lambda completed, total: reports.append((completed, total)),
    )

    assert reports[0] == (0, 2_048)
    assert reports[-1] == (2_048, 2_048)
    assert any(0 < completed < 2_048 for completed, _total in reports)
    assert all(0 <= completed <= total == 2_048 for completed, total in reports)
    assert actual.bars == expected.bars
    assert actual.final_equity == expected.final_equity
    assert actual.fills == expected.fills


def test_search_heartbeat_persists_work_rate_and_renews_lease(tmp_path) -> None:
    database, job = _job(tmp_path)
    started = datetime(2026, 1, 1, tzinfo=timezone.utc)
    worker = "ticket-68-worker"

    with SqliteStudioRunStore(database) as store:
        claimed = store.claim_research_search_job(job.id, worker_id=worker, now=started)
        assert claimed is not None
        claimed = store.claim_research_search_trial(
            job.id, 0, worker_id=worker, now=started + timedelta(seconds=1)
        )
        assert claimed is not None
        updated = store.heartbeat_research_search_job(
            job.id,
            worker_id=worker,
            work_completed=50,
            work_total=100,
            phase="REPLAYING",
            checkpoint="trial-0-bar-50",
            now=started + timedelta(seconds=21),
        )

        assert updated is not None
        assert updated.last_activity_at == started + timedelta(seconds=21)
        assert updated.claimed_at == started + timedelta(seconds=21)
        assert updated.work_completed == 50
        assert updated.work_total == 100
        assert updated.work_unit == "one_minute_bars"
        assert updated.work_rate_per_second == 50 / 21
        assert updated.estimated_remaining_seconds == 21
        assert updated.activity_state == "ACTIVE"
        assert updated.phase == "REPLAYING"
        assert updated.checkpoint == "trial-0-bar-50"
        assert updated.completed_trials == 0
        assert updated.attempted_trials == 1

        slow = store.heartbeat_research_search_job(
            job.id,
            worker_id=worker,
            work_completed=51,
            work_total=10_000,
            phase="REPLAYING",
            checkpoint="trial-0-bar-51-of-10000",
            now=started + timedelta(seconds=22),
        )
        assert slow is not None
        assert slow.activity_state == "SLOW"


def test_materialize_job_marks_old_running_work_stale(tmp_path) -> None:
    database, job = _job(tmp_path)
    now = datetime.now(timezone.utc)
    old = job.model_copy(
        update={
            "status": "RUNNING",
            "started_at": now - timedelta(minutes=5),
            "updated_at": now - timedelta(minutes=5),
            "last_activity_at": now - timedelta(minutes=2),
            "activity_state": "ACTIVE",
        }
    )

    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(old)
        persisted = store.get_research_search_job(job.id)

    assert persisted is not None
    materialized = materialize_job(persisted)
    assert materialized.activity_state == "STALE"
    assert materialized.elapsed_seconds >= 300


def test_search_status_api_omits_immutable_trial_evidence(tmp_path) -> None:
    database, job = _job(tmp_path)
    project, _selection, _configuration, _benchmark = _inputs()
    evidence = {"large": "immutable evidence"}
    completed_trial = job.trials[0].model_copy(
        update={"status": "COMPLETED", "result": evidence}
    )
    completed_job = job.model_copy(
        update={
            "status": "COMPLETED",
            "phase": "SEALED",
            "progress": 100,
            "completed_at": datetime.now(timezone.utc),
            "trials": [completed_trial],
            "completed_trials": 1,
            "attempted_trials": 1,
        }
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(completed_job)
        assert store.list_research_search_job_statuses() == [(completed_job.id, "COMPLETED")]
        summary = store.list_research_search_job_summaries(project.id)
        assert summary[0].trials[0].result is None
        streamed = list(store.iter_research_search_jobs(project.id))
        assert streamed[0].trials[0].result == evidence
        token = store.research_results_catalogue_token(project.id)
        store.save_research_results_catalogue_cache(project.id, token, '{"items":[]}')
        assert (
            store.get_research_results_catalogue_cache(project.id, token)
            == '{"items":[]}'
        )
        project_revision_update = project.model_copy(
            update={"updated_at": project.updated_at + timedelta(seconds=1)}
        )
        store.save_project(project_revision_update)
        assert store.research_results_catalogue_token(project.id) == token
        assert (
            store.get_research_results_catalogue_cache(project.id, token)
            == '{"items":[]}'
        )

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/studio/research/projects/{project.id}/search/jobs"
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload[0]["trials"][0]["result"] is None
    with SqliteStudioRunStore(database) as store:
        persisted = store.get_research_search_job(completed_job.id)
    assert persisted is not None
    assert persisted.trials[0].result == evidence


def test_planner_does_not_present_a_ten_second_estimate_for_a_long_range(tmp_path: Path) -> None:
    _database, job = _job(tmp_path)

    assert job.preview.estimated_runtime_seconds is not None
    assert job.preview.estimated_runtime_seconds >= 400
    assert "runtime_estimate_policy" in job.preview.validation_plan


def test_canonical_search_executor_receives_progress_callback(tmp_path: Path, monkeypatch) -> None:
    database, job = _job(tmp_path)
    project, selection, configuration, benchmark = _inputs()
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )

    class FakeRepository:
        root = tmp_path

        @staticmethod
        def get():
            return {}

    monkeypatch.setattr(
        service_module,
        "studio_production_panel_repository",
        lambda: FakeRepository(),
    )
    monkeypatch.setattr(
        service_module,
        "DatasetAnalysisService",
        lambda _root: SimpleNamespace(datasets=lambda: {}),
    )
    reports: list[tuple[int, int]] = []

    class Evidence:
        submitted_configuration = SimpleNamespace(
            effective_identity=job.trials[0].planned_engine_configuration_identity
        )

        @staticmethod
        def model_dump(**_kwargs):
            return {
                "provenance": {
                    "execution_identity": job.trials[0].planned_execution_identity,
                },
            }

    def executor(*_args, progress_callback, **_kwargs):
        progress_callback(0, 100)
        progress_callback(50, 100)
        progress_callback(100, 100)
        reports.extend([(0, 100), (50, 100), (100, 100)])
        return Evidence()

    monkeypatch.setattr(service_module, "compute_gridlab_run_evidence", executor)
    service_module.execute_research_search_job(job.id, database)

    with SqliteStudioRunStore(database) as store:
        final = store.get_research_search_job(job.id)
    assert final is not None
    assert final.status == "COMPLETED", final.error
    assert reports == [(0, 100), (50, 100), (100, 100)], final.trials
    assert final.work_completed == 100
    assert final.work_total == 100
    assert final.activity_state == "TERMINAL"
