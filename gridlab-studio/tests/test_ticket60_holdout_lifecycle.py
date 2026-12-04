import pytest
from datetime import datetime, timezone

from gridlab.research.holdout_package import SQLiteHoldoutPackageStore
from gridlab.research.holdout_exposure import (
    ExposureCoverage, ExposureSnapshot, historical_baseline_snapshot,
)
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

    noncanonical = resolve_project_holdout_lifecycle(
        project=project,
        decision_record=decision,
        holdout_store=object(),
    )
    assert noncanonical.state == "UNKNOWN"
    assert "not configured" in noncanonical.reasons[0]

    result = resolve_project_holdout_lifecycle(
        project=project,
        decision_record=decision,
        holdout_store=holdout_store,
    )
    assert result.state == "UNKNOWN"
    assert "Exact locked-holdout source" in result.reasons[-1]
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


def test_exact_reviewed_source_coverage_resolves_unseen_metadata_only(holdout_store):
    project, decision = _bound_records()
    start = datetime(2026, 2, 1, tzinfo=timezone.utc)
    end = datetime(2026, 12, 1, tzinfo=timezone.utc)
    baseline = historical_baseline_snapshot()
    snapshot = ExposureSnapshot.create(baseline.records, (
        *baseline.coverage,
        ExposureCoverage(
            source_system="binance-spot-official",
            source_lineage="binance-spot-official:TESTEUR",
            symbol="TESTEUR",
            start=start,
            end_exclusive=end,
            reviewer_identity="reviewer-test",
            inventory_identity="inventory-test",
            resolved_unknown_consumers=("ticket112-archive-wide-evidence-and-audit",),
        ),
    ), baseline.uncertainties)
    holdout_store.activate_exposure_snapshot(snapshot)

    result = resolve_project_holdout_lifecycle(
        project=project,
        decision_record=decision,
        holdout_store=holdout_store,
        source_system="binance-spot-official",
        source_lineage="binance-spot-official:TESTEUR",
        symbol="TESTEUR",
        start=start,
        end_exclusive=end,
    )

    assert result.state == "UNSEEN"
    assert result.available is True
    assert result.exposure_snapshot_id == snapshot.snapshot_id
    assert result.candidate_id == "config-1"


def test_locked_lifecycle_holds_sqlite_writer_lock_until_handoff_finishes(holdout_store):
    from backend.research_holdout_lifecycle import locked_project_holdout_lifecycle
    import sqlite3

    project, decision = _bound_records()
    with locked_project_holdout_lifecycle(
        project=project, decision_record=decision, holdout_store=holdout_store,
        source_system="binance-spot-official",
        source_lineage="binance-spot-official:TESTEUR", symbol="TESTEUR",
        start=datetime(2026, 2, 1, tzinfo=timezone.utc),
        end_exclusive=datetime(2026, 12, 1, tzinfo=timezone.utc),
    ):
        competing = sqlite3.connect(holdout_store._connection.execute("PRAGMA database_list").fetchone()[2], timeout=0.01)
        try:
            with pytest.raises(sqlite3.OperationalError):
                competing.execute("BEGIN IMMEDIATE")
        finally:
            competing.close()


def test_locked_lifecycle_reads_consumption_without_opening_a_nested_snapshot(holdout_store):
    from backend.research_holdout_lifecycle import locked_project_holdout_lifecycle

    project, decision = _bound_records()
    holdout_store._connection.execute(
        "INSERT INTO holdout_consumption(family_id, candidate_id, bundle_id, status) "
        "VALUES (?, ?, ?, ?)",
        ("family-1", "previous-candidate", "intent-1", "CLAIMED"),
    )
    holdout_store._connection.commit()
    with locked_project_holdout_lifecycle(
        project=project, decision_record=decision, holdout_store=holdout_store,
        source_system="binance-spot-official",
        source_lineage="binance-spot-official:TESTEUR", symbol="TESTEUR",
        start=datetime(2026, 2, 1, tzinfo=timezone.utc),
        end_exclusive=datetime(2026, 12, 1, tzinfo=timezone.utc),
    ) as result:
        assert result.state == "CONSUMED"
        assert "previous-candidate" in " ".join(result.reasons)

