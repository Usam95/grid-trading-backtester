import pytest

from gridlab.research.holdout_package import SQLiteHoldoutPackageStore
from backend.research_holdout_lifecycle import resolve_project_holdout_lifecycle


def _bound_records():
    project = {
        "id": "project-1",
        "references": {"search": "search-1", "candidate": "decision-1"},
    }
    decision = {
        "project_id": "project-1",
        "decision_id": "decision-1",
        "payload": {
            "candidate": {"job_id": "search-1", "candidate_ordinal": 3},
            "evidence_identities": {
                "search_family": "family-1",
                "configuration": "config-1",
                "holdout_exposed": False,
                "holdout_status": "READY",
            },
        },
    }
    return project, decision


@pytest.fixture
def holdout_store(tmp_path):
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    try:
        yield store
    finally:
        store.close()


def test_missing_store_or_unconsumed_family_stays_unknown(holdout_store):
    project, decision = _bound_records()
    no_store = resolve_project_holdout_lifecycle(
        project=project,
        decision_record=decision,
        holdout_store=None,
    )
    assert no_store.state == "UNKNOWN"

    result = resolve_project_holdout_lifecycle(
        project=project,
        decision_record=decision,
        holdout_store=holdout_store,
    )
    assert result.state == "UNKNOWN"
    assert "unseen status is unavailable" in result.reasons[-1]
    assert result.advisory_only is True


def test_durable_family_consumption_blocks_runner_up(holdout_store):
    project, decision = _bound_records()
    holdout_store._connection.execute(
        "INSERT INTO holdout_consumption(family_id, candidate_id, bundle_id, status) "
        "VALUES (?, ?, ?, ?)",
        ("family-1", "previous-candidate", "intent-1", "CLAIMED"),
    )
    holdout_store._connection.commit()
    result = resolve_project_holdout_lifecycle(
        project=project,
        decision_record=decision,
        holdout_store=holdout_store,
    )
    assert result.state == "CONSUMED"
    assert result.candidate_id == "config-1"
    assert "previous-candidate" in " ".join(result.reasons)


def test_unbound_candidate_or_caller_flags_cannot_claim_unseen(holdout_store):
    project, decision = _bound_records()
    unbound = {**project, "references": {"search": "search-1", "candidate": None}}
    result = resolve_project_holdout_lifecycle(
        project=unbound,
        decision_record=decision,
        holdout_store=holdout_store,
    )
    assert result.state == "UNKNOWN"

    wrong_project = {**project, "id": "other-project"}
    mismatch = resolve_project_holdout_lifecycle(
        project=wrong_project,
        decision_record=decision,
        holdout_store=holdout_store,
    )
    assert mismatch.state == "UNKNOWN"


def test_unavailable_store_fails_closed(holdout_store):
    project, decision = _bound_records()
    holdout_store.close()
    result = resolve_project_holdout_lifecycle(
        project=project, decision_record=decision, holdout_store=holdout_store
    )
    assert result.state == "UNKNOWN"
    assert "metadata is unavailable" in result.reasons[0]

