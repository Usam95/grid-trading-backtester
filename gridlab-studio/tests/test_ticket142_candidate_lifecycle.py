from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.app import record_research_candidate_decision
from backend.schemas import (
    ResearchCandidateDecisionRequest,
    ResearchProject,
    ResearchProjectReferences,
)
from backend.studio_runs import SqliteStudioRunStore


@pytest.mark.parametrize(
    (
        "lifecycle_state",
        "search_reference",
        "resolved_job_id",
        "job_project_id",
        "job_status",
        "detail_fragment",
    ),
    [
        ("completed", None, None, None, None, "exact project-bound Search job"),
        (
            "completed",
            "search-bound",
            None,
            None,
            None,
            "Search job is unavailable",
        ),
        (
            "completed",
            "search-bound",
            "search-other",
            "project-142",
            "COMPLETED",
            "does not match the project's bound Search job ID",
        ),
        (
            "completed",
            "search-bound",
            "search-bound",
            "other-project",
            "COMPLETED",
            "must belong to the same project",
        ),
        (
            "completed",
            "search-bound",
            "search-bound",
            "project-142",
            "RUNNING",
            "to be COMPLETED",
        ),
        (
            "running",
            "search-bound",
            "search-bound",
            "project-142",
            "COMPLETED",
            "lifecycle state 'completed'",
        ),
    ],
)
def test_candidate_decision_requires_exact_completed_bound_search(
    tmp_path,
    monkeypatch,
    lifecycle_state,
    search_reference,
    resolved_job_id,
    job_project_id,
    job_status,
    detail_fragment,
):
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    now = datetime.now(timezone.utc)
    project = ResearchProject(
        id="project-142",
        name="Manual lifecycle does not establish evidence",
        revision=1,
        lifecycle_state=lifecycle_state,
        resume_step="candidates",
        created_at=now,
        updated_at=now,
        references=ResearchProjectReferences(search=search_reference),
    )
    store.save_project(project)
    resolved_job = (
        SimpleNamespace(
            id=resolved_job_id,
            project_id=job_project_id,
            identity=SimpleNamespace(project=job_project_id),
            status=job_status,
        )
        if resolved_job_id is not None
        else None
    )
    monkeypatch.setattr(
        store,
        "get_research_search_job",
        lambda _job_id: resolved_job,
    )
    request = ResearchCandidateDecisionRequest(
        expected_revision=1,
        candidate={
            "job_id": search_reference or "unbound-search",
            "candidate_ordinal": 0,
            "result_id": "result-142",
        },
        rationale="Manual lifecycle state is not candidate evidence.",
    )

    try:
        with pytest.raises(HTTPException) as rejected:
            record_research_candidate_decision(
                project.id,
                request,
                store=store,
                archives=SimpleNamespace(root=tmp_path),
            )

        assert rejected.value.status_code == 409
        assert detail_fragment in str(rejected.value.detail)
        persisted = store.get_project(project.id)
        assert persisted is not None
        assert persisted.revision == project.revision
        assert persisted.lifecycle_state == project.lifecycle_state
        assert persisted.references == project.references
        assert store.list_candidate_decisions(project.id) == []
    finally:
        store.close()


@pytest.mark.parametrize(
    ("candidate_job_id", "rejection_fragment"),
    [("search-bound", None), ("search-other", "exact bound Search job")],
)
def test_candidate_decision_preflight_checks_exact_candidate_search_id(
    tmp_path,
    monkeypatch,
    candidate_job_id,
    rejection_fragment,
):
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    now = datetime.now(timezone.utc)
    project = ResearchProject(
        id="project-142",
        name="Completed workflow with bound Search evidence",
        revision=1,
        lifecycle_state="completed",
        resume_step="candidates",
        created_at=now,
        updated_at=now,
        references=ResearchProjectReferences(search="search-bound"),
    )
    store.save_project(project)
    job = SimpleNamespace(
        id="search-bound",
        project_id=project.id,
        identity=SimpleNamespace(project=project.id),
        status="COMPLETED",
    )
    monkeypatch.setattr(store, "get_research_search_job", lambda job_id: job)

    class EvidenceCheckReached(Exception):
        pass

    evidence_check_called = False

    def resolve_candidate_evidence(*args, **kwargs):
        nonlocal evidence_check_called
        evidence_check_called = True
        assert args[0] == project.id
        assert kwargs["store"] is store
        raise EvidenceCheckReached

    monkeypatch.setattr(
        "backend.app.get_research_candidate_decision_view",
        resolve_candidate_evidence,
    )
    request = ResearchCandidateDecisionRequest(
        expected_revision=1,
        candidate={
            "job_id": candidate_job_id,
            "candidate_ordinal": 0,
            "result_id": "result-142",
        },
        rationale="The exact completed project Search is bound.",
    )

    try:
        if rejection_fragment:
            with pytest.raises(HTTPException) as rejected:
                record_research_candidate_decision(
                    project.id,
                    request,
                    store=store,
                    archives=SimpleNamespace(root=tmp_path),
                )
            assert rejection_fragment in str(rejected.value.detail)
            assert evidence_check_called is False
        else:
            with pytest.raises(EvidenceCheckReached):
                record_research_candidate_decision(
                    project.id,
                    request,
                    store=store,
                    archives=SimpleNamespace(root=tmp_path),
                )
            assert evidence_check_called is True

        persisted = store.get_project(project.id)
        assert persisted is not None
        assert persisted.revision == project.revision
        assert store.list_candidate_decisions(project.id) == []
    finally:
        store.close()
