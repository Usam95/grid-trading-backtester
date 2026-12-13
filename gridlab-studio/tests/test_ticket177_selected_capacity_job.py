"""Exercise exact capacity admission through the durable Search service."""

from datetime import timedelta

import backend.research_search as search
import pytest
import test_ticket56_parameter_search as fixtures
from backend.app import app
from backend.research_capacity import validate_selected_capacity_receipt
from backend.research_search_service import (
    ResearchSearchApplicationService,
    ResearchSearchServiceError,
)
from backend.schemas import ResearchSearchRequest
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from test_ticket177_selected_capacity_receipt import _receipt, _unqualified_calibration


def test_manual_backtest_requires_a_fresh_plan_and_admits_one_attempt(tmp_path, monkeypatch):
    project, selection, configuration, benchmark = fixtures._inputs()
    selection = selection.model_copy(update={"requested_end": selection.requested_start + timedelta(days=1)})
    monkeypatch.setattr(fixtures, "_inputs", lambda: (project, selection, configuration, benchmark))
    client, fields, database = fixtures._persisted_client(tmp_path)
    client.close()
    monkeypatch.delitem(app.dependency_overrides, studio_run_store)
    monkeypatch.setattr(search, "capacity_calibration_for_plan", lambda **_: _unqualified_calibration())
    monkeypatch.setattr(search, "load_selected_capacity_receipt", lambda scope: validate_selected_capacity_receipt(None, scope))
    service = ResearchSearchApplicationService()
    request = ResearchSearchRequest(expected_revision=fields["revision"], execution_mode="selected_configuration", trial_budget=1)
    manual = request.model_copy(update={"allow_unqualified_backtest": True})

    with SqliteStudioRunStore(database) as store:
        assert not service.preview(project.id, request, store).valid
        preview = service.preview(project.id, manual, store)
        assert preview.valid, preview.errors
        assert preview.validation_plan["capacity_boundary"]["qualification_scope"] == "manual_single_backtest"
        assert preview.evidence_scope == "exploratory_only"
        with pytest.raises(ResearchSearchServiceError, match="Review the manual backtest"):
            service.create(project.id, manual, store)
        reviewed = manual.model_copy(update={"reviewed_plan_identity": preview.family_identity})
        job = service.create(project.id, reviewed, store)
        assert job.status == "QUEUED"
        assert job.max_attempts == 1


def test_exact_receipt_binds_durable_job_and_denies_when_replaced(tmp_path, monkeypatch):
    project, selection, configuration, benchmark = fixtures._inputs()
    selection = selection.model_copy(
        update={"requested_end": selection.requested_start + timedelta(days=1)}
    )
    monkeypatch.setattr(fixtures, "_inputs", lambda: (project, selection, configuration, benchmark))
    client, project_fields, database = fixtures._persisted_client(tmp_path)
    client.close()
    monkeypatch.delitem(app.dependency_overrides, studio_run_store)
    monkeypatch.setattr(search, "capacity_calibration_for_plan", lambda **_: _unqualified_calibration())
    scope_seen = []
    receipt = None

    def load_receipt(scope):
        scope_seen.append(scope)
        return validate_selected_capacity_receipt(receipt, scope)

    monkeypatch.setattr(search, "load_selected_capacity_receipt", load_receipt)
    service = ResearchSearchApplicationService()
    request = ResearchSearchRequest(
        expected_revision=project_fields["revision"],
        execution_mode="selected_configuration",
        trial_budget=1,
    )

    with SqliteStudioRunStore(database) as store:
        denied = service.preview(project.id, request, store)
        assert not denied.valid
        assert "capacity receipt is missing" in " ".join(denied.errors)
        scope = scope_seen[-1]
        assert scope["range_length_bars"] == 1440
        receipt = _receipt(scope)

        valid = service.preview(project.id, request, store)
        assert valid.valid, valid.errors
        assert valid.validation_plan["capacity_boundary"]["qualification_identity"] == receipt["receipt_identity"]
        reviewed = request.model_copy(update={"reviewed_plan_identity": valid.family_identity})

        receipt = _receipt({**scope, "range_identity": "a-different-range"})
        with pytest.raises(ResearchSearchServiceError, match="capacity scope does not match"):
            service.create(project.id, reviewed, store)
        assert store.list_research_search_jobs(project.id) == []

        receipt = _receipt(scope)
        started = service.create(project.id, reviewed, store)
        assert started.status == "QUEUED"
        assert started.max_attempts == 1
        saved = store.get_research_search_job_status(started.id)
        assert saved is not None
        assert saved.identity.family == valid.family_identity

    receipt = None
    executed = False

    def unexpected_execution(*_args, **_kwargs):
        nonlocal executed
        executed = True
        raise AssertionError("a stale receipt must prevent engine dispatch")

    service.execute(started.id, database, trial_executor=unexpected_execution)
    with SqliteStudioRunStore(database) as store:
        failed = store.get_research_search_job_status(started.id)
        assert failed is not None
        assert failed.status == "FAILED"
    assert not executed
