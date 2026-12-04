"""Atomic Ticket 60 candidate project bindings."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.schemas import ResearchProject, ResearchProjectReferences
from backend.studio_runs import (
    ImmutableResearchRecordConflictError,
    ProjectRevisionConflictError,
    SqliteStudioRunStore,
)


def _project() -> ResearchProject:
    now = datetime.now(timezone.utc)
    return ResearchProject(
        id="project-a",
        name="Atomic candidate workflow",
        revision=1,
        lifecycle_state="completed",
        resume_step="candidates",
        created_at=now,
        updated_at=now,
    )


def _next(
    project: ResearchProject,
    *,
    revision: int,
    lifecycle_state: str,
    candidate: str,
) -> ResearchProject:
    return project.model_copy(
        update={
            "revision": revision,
            "lifecycle_state": lifecycle_state,
            "references": ResearchProjectReferences(candidate=candidate),
            "updated_at": datetime.now(timezone.utc),
        }
    )


def test_decision_and_handoff_records_bind_project_atomically_and_retry(tmp_path) -> None:
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    initial = _project()
    store.save_project(initial)
    decision_payload = {
        "search_family": "family-a",
        "selected_candidate": "result-a",
        "evidence_identity": "sha256:evidence-a",
        "rationale": "Stable risk profile under the declared policy.",
    }
    selected = _next(
        initial,
        revision=2,
        lifecycle_state="candidate_selected",
        candidate="decision-a",
    )

    decision = store.bind_candidate_decision_atomic(
        selected, "decision-a", decision_payload, expected_revision=1
    )
    assert store.get_candidate_decision("project-a", "decision-a") == decision
    assert store.get_project("project-a") == selected
    assert (
        store.bind_candidate_decision_atomic(
            selected, "decision-a", decision_payload, expected_revision=1
        )
        == decision
    )

    handoff_payload = {
        "schema": "candidate-handoff/v1",
        "decision_id": "decision-a",
        "source_evidence_identity": "sha256:evidence-a",
        "preparation_only": True,
    }
    handed_off = _next(
        selected,
        revision=3,
        lifecycle_state="handed_off",
        candidate="decision-a",
    )
    handoff = store.bind_candidate_handoff_atomic(
        handed_off, "handoff-a", handoff_payload, expected_revision=2
    )
    assert store.get_candidate_handoff("project-a", "handoff-a") == handoff
    assert store.get_project("project-a") == handed_off
    assert (
        store.bind_candidate_handoff_atomic(
            handed_off, "handoff-a", handoff_payload, expected_revision=2
        )
        == handoff
    )
    store.close()


def test_stale_revision_changed_content_and_invalid_handoff_do_not_mutate(tmp_path) -> None:
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    initial = _project()
    store.save_project(initial)
    decision_payload = {"evidence_identity": "sha256:evidence-a"}
    selected = _next(
        initial,
        revision=2,
        lifecycle_state="candidate_selected",
        candidate="decision-a",
    )
    store.bind_candidate_decision_atomic(
        selected, "decision-a", decision_payload, expected_revision=1
    )

    changed = {**decision_payload, "evidence_identity": "sha256:evidence-b"}
    with pytest.raises(ImmutableResearchRecordConflictError):
        store.bind_candidate_decision_atomic(
            selected, "decision-a", changed, expected_revision=1
        )
    with pytest.raises(ProjectRevisionConflictError):
        store.bind_candidate_decision_atomic(
            _next(
                initial,
                revision=2,
                lifecycle_state="candidate_selected",
                candidate="decision-b",
            ),
            "decision-b",
            decision_payload,
            expected_revision=1,
        )
    unrelated_base = _project().model_copy(update={"id": "project-b"})
    store.save_project(unrelated_base)
    unrelated_reference_change = _next(
        unrelated_base,
        revision=2,
        lifecycle_state="candidate_selected",
        candidate="decision-b",
    ).model_copy(
        update={
            "references": ResearchProjectReferences(
                data="dataset-unrelated", candidate="decision-b"
            )
        }
    )
    with pytest.raises(ValueError, match="unrelated project references"):
        store.bind_candidate_decision_atomic(
            unrelated_reference_change,
            "decision-b",
            decision_payload,
            expected_revision=1,
        )
    with pytest.raises(ValueError, match="preparation_only"):
        store.bind_candidate_handoff_atomic(
            _next(
                selected,
                revision=3,
                lifecycle_state="handed_off",
                candidate="decision-a",
            ),
            "handoff-b",
            {"decision_id": "decision-a", "preparation_only": False},
            expected_revision=2,
        )

    assert store.get_project("project-a") == selected
    assert store.get_project("project-b") == unrelated_base
    assert store.get_candidate_handoff("project-a", "handoff-b") is None
    assert store.get_candidate_decision("project-a", "decision-b") is None
    store.close()
