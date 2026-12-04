"""Ticket 60 durable immutable candidate decision and handoff records."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.schemas import ResearchProject
from backend.research_artifacts import ResultArtifactIntegrityError
from backend.studio_runs import (
    ImmutableResearchRecordConflictError,
    SqliteStudioRunStore,
)


def _project(project_id: str) -> ResearchProject:
    now = datetime.now(timezone.utc)
    return ResearchProject(
        id=project_id,
        name="Candidate record store",
        revision=1,
        lifecycle_state="completed",
        resume_step="candidates",
        created_at=now,
        updated_at=now,
    )


def test_candidate_decisions_are_project_scoped_immutable_and_durable(tmp_path) -> None:
    database = tmp_path / "studio.sqlite3"
    store = SqliteStudioRunStore(database)
    store.save_project(_project("project-a"))
    store.save_project(_project("project-b"))
    payload = {
        "search_family": "family-a",
        "selected_candidate": "result-a",
        "alternatives": [{"result_id": "result-b", "eligible": False}],
        "rationale": "Stable risk profile under the declared policy.",
    }

    first = store.save_candidate_decision("project-a", "decision-a", payload)
    reused = store.save_candidate_decision(
        "project-a", "decision-a", dict(reversed(list(payload.items())))
    )

    assert first == reused
    assert first["content_digest"].startswith("sha256:")
    assert store.get_candidate_decision("project-b", "decision-a") is None
    assert store.list_candidate_decisions("project-a") == [first]
    assert store.list_candidate_decisions("project-b") == []
    with pytest.raises(ImmutableResearchRecordConflictError):
        store.save_candidate_decision(
            "project-a", "decision-a", {**payload, "rationale": "Changed"}
        )

    store.close()
    reopened = SqliteStudioRunStore(database)
    assert reopened.get_candidate_decision("project-a", "decision-a") == first
    reopened.close()


def test_prepared_handoffs_are_insert_once_and_project_owned(tmp_path) -> None:
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    store.save_project(_project("project-a"))
    manifest = {
        "schema": "candidate-handoff/v1",
        "decision_id": "decision-a",
        "source_artifacts": ["result-a", "walk-forward-a", "panel-a"],
        "preparation_only": True,
    }

    handoff = store.save_candidate_handoff("project-a", "handoff-a", manifest)
    assert store.save_candidate_handoff("project-a", "handoff-a", manifest) == handoff
    assert store.get_candidate_handoff("other-project", "handoff-a") is None
    assert store.list_candidate_handoffs("project-a") == [handoff]
    with pytest.raises(ImmutableResearchRecordConflictError):
        store.save_candidate_handoff(
            "project-a", "handoff-a", {**manifest, "preparation_only": False}
        )
    store.close()


def test_candidate_records_cannot_be_saved_for_unknown_projects(tmp_path) -> None:
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    with pytest.raises(KeyError, match="missing-project"):
        store.save_candidate_decision("missing-project", "decision-a", {})
    with pytest.raises(KeyError, match="missing-project"):
        store.save_candidate_handoff("missing-project", "handoff-a", {})
    store.close()


@pytest.mark.parametrize("kind", ["decision", "handoff"])
def test_corrupt_candidate_record_is_rejected_after_reopen(tmp_path, kind):
    database = tmp_path / "studio.sqlite3"
    store = SqliteStudioRunStore(database)
    store.save_project(_project("project-a"))
    getattr(store, f"save_candidate_{kind}")("project-a", "record-a", {"rationale": "original"})
    table = "studio_research_candidate_decisions" if kind == "decision" else "studio_research_candidate_handoffs"
    store._connection.execute(
        f"UPDATE {table} SET payload_json = ?", ('{"rationale":"altered"}',)
    )
    store._connection.commit()
    store.close()
    reopened = SqliteStudioRunStore(database)
    try:
        with pytest.raises(ResultArtifactIntegrityError, match="digest mismatch"):
            getattr(reopened, f"get_candidate_{kind}")("project-a", "record-a")
    finally:
        reopened.close()
