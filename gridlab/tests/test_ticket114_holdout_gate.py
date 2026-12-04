"""Ticket 114 metadata gate runs before any holdout evaluator callback."""

from datetime import datetime, timezone
from dataclasses import replace

import pytest

from test_ticket20_holdout_package import _candidate_handoff_artifacts
from test_ticket103_atomic_holdout import path_result
from gridlab.research.holdout_exposure import (
    ExposureCoverage,
    ExposureRange,
    ExposureSnapshot,
)
from gridlab.research.development_holdout import HOLDOUT_MONTHS, add_months
from gridlab.research.holdout_package import (
    HoldoutFreeze,
    SQLiteHoldoutPackageStore,
    evaluate_holdout,
)


def _time(year: int, month: int = 1) -> datetime:
    return datetime(year, month, 1, tzinfo=timezone.utc)


def _handoff(*, holdout_start: str = "2030-01-01T00:00:00Z"):
    start = datetime.fromisoformat(holdout_start.replace("Z", "+00:00"))
    end = add_months(start, HOLDOUT_MONTHS).isoformat().replace("+00:00", "Z")
    return _candidate_handoff_artifacts(
        "candidate-114", "family-114", holdout_start=holdout_start,
        holdout_end=end,
    )


def _reviewed_snapshot(store: SQLiteHoldoutPackageStore) -> ExposureSnapshot:
    baseline = store.current_exposure_snapshot()
    coverage = ExposureCoverage(
        source_system="binance-spot-official",
        source_lineage="binance-spot-official:BTCEUR",
        symbol="BTCEUR",
        start=_time(2030),
        end_exclusive=_time(2030, 11),
        reviewer_identity="synthetic-reviewer",
        inventory_identity="synthetic-complete-inventory",
        resolved_unknown_consumers=("ticket112-archive-wide-evidence-and-audit",),
    )
    snapshot = ExposureSnapshot.create(
        baseline.records, (*baseline.coverage, coverage), baseline.uncertainties
    )
    store.activate_exposure_snapshot(snapshot)
    return snapshot


def _freeze(snapshot: ExposureSnapshot) -> HoldoutFreeze:
    ticket16, ticket17, selection, identities = _handoff()
    return HoldoutFreeze.from_candidate_handoff(
        ticket16_artifact=ticket16,
        ticket17_artifact=ticket17,
        candidate_selection_artifact=selection,
        execution_identities=identities,
        exposure_snapshot=snapshot,
    )


def test_known_historical_exposure_blocks_freeze_without_values(tmp_path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    ticket16, ticket17, selection, identities = _candidate_handoff_artifacts(
        "candidate-114", "family-114",
        holdout_start="2025-07-01T00:00:00Z",
        holdout_end="2026-05-01T00:00:00Z",
    )
    with pytest.raises(ValueError, match="historical research exposed"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=identities,
            exposure_snapshot=store.current_exposure_snapshot(),
        )
    assert store.consumed_candidate("family-114") is None


def test_unknown_inventory_and_legacy_freeze_never_run(tmp_path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    ticket16, ticket17, selection, identities = _handoff()
    with pytest.raises(ValueError, match="historical audit exposure scope remains unverified"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=identities,
            exposure_snapshot=store.current_exposure_snapshot(),
        )
    with pytest.raises(ValueError, match="authoritative exposure snapshot"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=identities,
        )
    current = _freeze(_reviewed_snapshot(store))
    legacy = HoldoutFreeze._create(
        family_id=current.family_id,
        candidate_id=current.candidate_id,
        identities=current.identities,
        fill_mode=current.fill_mode,
        holdout_start=current.holdout_start.isoformat(),
        holdout_end_exclusive=current.holdout_end_exclusive.isoformat(),
        candidate_handoff_id=current.candidate_handoff_id,
        _handoff_verified=True,
        methodology_verification_version=current.methodology_verification_version,
    )
    calls = []
    with pytest.raises(ValueError, match="exposure-bound Ticket 118 freeze"):
        evaluate_holdout(
            legacy, store=store,
            minute_runner=lambda: calls.append("minute") or path_result(),
            event_runner=lambda: calls.append("event") or path_result(fingerprint="b"),
        )
    assert calls == []


def test_coverage_without_ticket112_resolution_remains_unknown(tmp_path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    baseline = store.current_exposure_snapshot()
    unreviewed = ExposureCoverage(
        source_system="binance-spot-official",
        source_lineage="binance-spot-official:BTCEUR",
        symbol="BTCEUR", start=_time(2030), end_exclusive=_time(2030, 11),
        reviewer_identity="synthetic-reviewer", inventory_identity="incomplete-inventory",
    )
    snapshot = ExposureSnapshot.create(
        baseline.records, (unreviewed,), baseline.uncertainties
    )
    store.activate_exposure_snapshot(snapshot)
    ticket16, ticket17, selection, identities = _handoff()
    with pytest.raises(ValueError, match="historical audit exposure scope remains unverified"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=identities,
            exposure_snapshot=snapshot,
        )
    assert store.consumed_candidate("family-114") is None


def test_snapshot_is_bound_and_stale_or_overlapping_recheck_blocks_runner(tmp_path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    reviewed = _reviewed_snapshot(store)
    freeze = _freeze(reviewed)
    assert freeze.schema == "holdout-freeze/v3"
    assert freeze.exposure_snapshot_id == reviewed.snapshot_id
    calls = []
    newer = ExposureSnapshot.create(
        (*reviewed.records, ExposureRange(
            source_system="binance-spot-official",
            source_lineage="binance-spot-official:BTCEUR",
            source_dataset_identity="synthetic-source",
            derived_dataset_identity="synthetic-derived",
            symbol="BTCEUR", interval="1h", derivation_policy="1m-to-1h/v1",
            start=_time(2030), end_exclusive=_time(2030, 11),
            exposure_kind="development_research", consumer_identity="later-artifact",
        )),
        reviewed.coverage,
        reviewed.uncertainties,
    )
    store.activate_exposure_snapshot(newer)
    with pytest.raises(ValueError, match="snapshot is stale"):
        evaluate_holdout(
            freeze, store=store,
            minute_runner=lambda: calls.append("minute") or path_result(),
            event_runner=lambda: calls.append("event") or path_result(fingerprint="b"),
        )
    assert calls == []


def test_reviewed_unseen_snapshot_allows_one_synthetic_bundle(tmp_path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    freeze = _freeze(_reviewed_snapshot(store))
    calls = []
    bundle = evaluate_holdout(
        freeze, store=store,
        minute_runner=lambda: calls.append("minute") or path_result(),
        event_runner=lambda: calls.append("event") or path_result(fingerprint="b"),
    )
    assert calls == ["minute", "event"]
    assert bundle.freeze.exposure_outcome == "UNSEEN"
    assert bundle.freeze.exposure_snapshot_id == freeze.exposure_snapshot_id


def test_concurrent_inventory_change_cannot_stale_a_claimed_evaluation(tmp_path) -> None:
    database = tmp_path / "holdout.sqlite3"
    owner = SQLiteHoldoutPackageStore(database)
    freeze = _freeze(_reviewed_snapshot(owner))
    contender = SQLiteHoldoutPackageStore(database)
    current = owner.current_exposure_snapshot()
    changed = ExposureSnapshot.create(
        current.records,
        (*current.coverage, ExposureCoverage(
            source_system="binance-spot-official",
            source_lineage="binance-spot-official:ETHEUR",
            symbol="ETHEUR", start=_time(2030), end_exclusive=_time(2030, 11),
            reviewer_identity="second-reviewer", inventory_identity="second-inventory",
        )),
        current.uncertainties,
    )
    calls = []

    def minute():
        calls.append("minute")
        with pytest.raises(ValueError, match="while a holdout evaluation is claimed"):
            contender.activate_exposure_snapshot(changed)
        return path_result()

    evaluate_holdout(
        freeze, store=owner, minute_runner=minute,
        event_runner=lambda: calls.append("event") or path_result(fingerprint="b"),
    )
    assert calls == ["minute", "event"]
    assert contender.current_exposure_snapshot().snapshot_id == freeze.exposure_snapshot_id


def test_second_live_evaluator_cannot_resume_claimed_intent(tmp_path) -> None:
    database = tmp_path / "holdout.sqlite3"
    owner = SQLiteHoldoutPackageStore(database)
    freeze = _freeze(_reviewed_snapshot(owner))
    contender = SQLiteHoldoutPackageStore(database)
    first_calls = []
    second_calls = []

    def minute():
        first_calls.append("minute")
        with pytest.raises(ValueError, match="may still have an active evaluator"):
            evaluate_holdout(
                freeze, store=contender, resume_after_restart=True,
                minute_runner=lambda: second_calls.append("minute") or path_result(),
                event_runner=lambda: second_calls.append("event") or path_result(fingerprint="b"),
            )
        return path_result()

    evaluate_holdout(
        freeze, store=owner, minute_runner=minute,
        event_runner=lambda: first_calls.append("event") or path_result(fingerprint="b"),
    )
    assert first_calls == ["minute", "event"]
    assert second_calls == []


def test_snapshot_survives_reopen_and_cannot_erase_historical_exposure(tmp_path) -> None:
    database = tmp_path / "holdout.sqlite3"
    first = SQLiteHoldoutPackageStore(database)
    reviewed = _reviewed_snapshot(first)
    freeze = _freeze(reviewed)
    first.close()
    reopened = SQLiteHoldoutPackageStore(database)
    assert reopened.current_exposure_snapshot().snapshot_id == reviewed.snapshot_id
    with pytest.raises(ValueError, match="cannot erase existing lineage"):
        reopened.activate_exposure_snapshot(ExposureSnapshot.create((), reviewed.coverage))
    assert reopened.current_exposure_snapshot().snapshot_id == reviewed.snapshot_id
    calls = []
    evaluate_holdout(
        freeze, store=reopened,
        minute_runner=lambda: calls.append("minute") or path_result(),
        event_runner=lambda: calls.append("event") or path_result(fingerprint="b"),
    )
    assert calls == ["minute", "event"]


def test_freeze_source_lineage_tamper_cannot_start_runner(tmp_path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    freeze = _freeze(_reviewed_snapshot(store))
    changed = replace(freeze, exposure_source_dataset_identity="different-source")
    calls = []
    with pytest.raises(ValueError, match="freeze identity"):
        evaluate_holdout(
            changed, store=store,
            minute_runner=lambda: calls.append("minute") or path_result(),
            event_runner=lambda: calls.append("event") or path_result(fingerprint="b"),
        )
    assert calls == []
