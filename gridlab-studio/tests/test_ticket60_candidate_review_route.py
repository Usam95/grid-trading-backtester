"""Ticket 60 project-scoped review reads the whole Search ledger and fails closed."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import app
from backend.schemas import ResearchSearchTrial
from backend.studio_panels import studio_production_panel_repository
from backend.studio_runs import studio_run_store


def test_review_preserves_complete_family_when_standalone_ticket16_is_absent(monkeypatch):
    project = SimpleNamespace(
        id="project-a",
        revision=4,
        lifecycle_state="completed",
        references=SimpleNamespace(
            search="search-a", data="selection-a", benchmark=None, candidate=None
        ),
    )
    selection = SimpleNamespace(
        selection_id="selection-a",
        project_id="project-a",
        role="strict_replay",
        strict_replay_readiness="ready",
        dataset_identity="source-data-a",
        range_identity="source-range-a",
        symbol="BTCEUR",
        requested_start=datetime(2024, 1, 1, tzinfo=timezone.utc),
        requested_end=datetime(2024, 2, 1, tzinfo=timezone.utc),
    )
    trials = [
        ResearchSearchTrial(
            ordinal=ordinal,
            status="COMPLETED",
            result_id=f"result-{ordinal}",
            configuration_identity=f"config-{ordinal}",
            engine_configuration_identity=f"engine-{ordinal}",
            hard_gate_state="PASSED",
            ranking_eligible=True,
            rejection_reasons=[],
        )
        for ordinal in (0, 1)
    ]
    job = SimpleNamespace(
        id="search-a",
        project_id="project-a",
        status="COMPLETED",
        identity=SimpleNamespace(
            project="project-a",
            family="family-a",
            dataset="source-data-a",
            range="source-range-a",
        ),
        preview=SimpleNamespace(
            project_id="project-a",
            family_identity="family-a",
            dataset_identity="source-data-a",
            range_identity="source-range-a",
            effective={"symbol": "BTCEUR"},
            fixed_parameters={"initial_cash": "250"},
        ),
        planned_trials=2,
        trials=trials,
    )

    class Store:
        database = Path("unused-ticket60.sqlite")
        queued = None

        def get_project(self, project_id):
            return project if project_id == project.id else None

        def get_data_selection(self, selection_id):
            return selection if selection_id == selection.selection_id else None

        def get_research_search_job(self, job_id):
            return job if job_id == job.id else None

        def list_candidate_handoffs(self, project_id):
            return []

        def get_candidate_decision(self, project_id, decision_id):
            return None

        def get_ticket16_development_artifact(self, lookup):
            return None

        def latest_ticket16_candidate_evidence_job(self, *, cache_key):
            return None

        def save_ticket16_candidate_evidence_job(self, candidate_job):
            self.queued = candidate_job
            return True

        def attach_heavy_job_capacity(self, candidate_job, family):
            assert family == "ticket16_candidate"
            return candidate_job

    store = Store()
    dispatched = []
    monkeypatch.setattr(
        "backend.app._dispatch_heavy_job",
        lambda family, job_id, database: dispatched.append((family, job_id, database)),
    )
    app.dependency_overrides[studio_run_store] = lambda: store
    app.dependency_overrides[studio_production_panel_repository] = lambda: object()
    try:
        response = TestClient(app).get("/api/studio/research/projects/project-a/candidates")
        assert response.status_code == 200, response.text
        view = response.json()
        assert view["search_family_identity"] == "family-a"
        assert view["project_revision"] == 4
        assert [row["candidate"]["candidate_ordinal"] for row in view["candidates"]] == [0, 1]
        assert all(row["eligibility"] == "rejected" for row in view["candidates"])
        assert all(row["eligibility_reasons"] for row in view["candidates"])
        assert all(
            "standalone Ticket 16 development artifact is unavailable"
            in row["eligibility_reasons"]
            for row in view["candidates"]
        )
        assert all(
            any(
                gate["label"].startswith("Ticket 16:")
                and gate["state"] == "unavailable"
                for gate in row["gates"]
            )
            for row in view["candidates"]
        )
        assert view["selection"] is None
        assert view["handoff"]["eligible"] is False
        refused = TestClient(app).post(
            "/api/studio/research/projects/project-a/candidates/decision",
            json={
                "expected_revision": 4,
                "candidate": view["candidates"][0]["candidate"],
                "rationale": "Would prefer this candidate.",
            },
        )
        assert refused.status_code == 409
        assert "backend prerequisites" in refused.json()["detail"]

        queued = TestClient(app).post(
            "/api/studio/research/projects/project-a/search/jobs/search-a/"
            "trials/0/ticket16-job"
        )
        assert queued.status_code == 202, queued.text
        assert queued.json()["request"] == {
            "project_id": "project-a",
            "search_job_id": "search-a",
            "candidate_ordinal": 0,
            "result_id": "result-0",
            "selection_id": "selection-a",
            "search_family_identity": "family-a",
            "candidate_configuration_identity": "config-0",
            "engine_configuration_identity": "engine-0",
            "source_dataset_identity": "source-data-a",
            "source_range_identity": "source-range-a",
        }
        assert dispatched == [("ticket16_candidate", store.queued.id, store.database)]

        def conflicting_ticket16(**kwargs):
            ordinal = kwargs["trial_ordinal"]
            return SimpleNamespace(
                retrieved=True,
                artifact={
                    "development_dataset_identity": f"derived-dataset-{ordinal}",
                    "development_range_identity": f"derived-range-{ordinal}",
                },
            )

        monkeypatch.setattr(
            "backend.app.resolve_ticket16_artifact", conflicting_ticket16
        )
        monkeypatch.setattr(
            "backend.app._resolve_candidate_panel_binding",
            lambda *args: (None, None, "panel binding unavailable"),
        )
        conflict = TestClient(app).get(
            "/api/studio/research/projects/project-a/candidates"
        )
        assert conflict.status_code == 200, conflict.text
        for row in conflict.json()["candidates"]:
            assert row["eligibility"] == "rejected"
            assert any(
                "conflicting derived development" in reason
                for reason in row["eligibility_reasons"]
            )
        project.references.candidate = "decision-a"
        project.lifecycle_state = "candidate_selected"
        blocked_handoff = TestClient(app).post(
            "/api/studio/research/projects/project-a/candidates/handoff",
            json={"expected_revision": 4, "selection_id": "decision-a"},
        )
        assert blocked_handoff.status_code == 409
        assert "candidate decision record is missing" in blocked_handoff.json()["detail"]
    finally:
        app.dependency_overrides.clear()
