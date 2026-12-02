from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from gridlab.research.holdout_package import (
    HoldoutFreeze,
    HoldoutPathResult,
    SQLiteHoldoutPackageStore,
    admit_package,
    evaluate_holdout,
    prepare_package,
    seal_package,
    transfer_package,
)
from gridlab.research.development_holdout import add_months


def _content_identity(prefix: str, value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return f"{prefix}:{hashlib.sha256(raw).hexdigest()}"


def _independent_ticket16_methodology() -> tuple[list[dict], dict]:
    folds = []
    source_start = datetime(2021, 1, 1, tzinfo=timezone.utc)
    for index in range(8):
        train_start = add_months(source_start, index * 3)
        train_end = add_months(train_start, 24)
        test_end = add_months(train_end, 3)
        train_id = f"development-train-{index + 1}"
        test_id = f"development-test-{index + 1}"
        folds.append(
            {
                "fold": index + 1,
                "path": "rolling_primary",
                "selected_params": {"grid.levels": 12},
                "training": {
                    "start": train_start.isoformat(),
                    "end_exclusive": train_end.isoformat(),
                },
                "test": {
                    "start": train_end.isoformat(),
                    "end_exclusive": test_end.isoformat(),
                },
                "data_identities": {
                    "training": {
                        "dataset_identity": train_id,
                        "range_identity": f"{train_id}-range",
                    },
                    "test": {
                        "dataset_identity": test_id,
                        "range_identity": f"{test_id}-range",
                    },
                },
                "selection": {
                    "classification": "genuine_fold_local_parameter_selection",
                    "selection_exposed": False,
                    "qualified_for_independent_oos": True,
                    "candidate_count": 2,
                    "objective": "deflated_sharpe",
                    "candidate_evaluations": [
                        {"parameters": {"grid.levels": 12}, "score": 0.8},
                        {"parameters": {"grid.levels": 8}, "score": 0.4},
                    ],
                    "decision_identity": f"selection-decision-{index + 1}",
                    "parameter_space_identity": "parameter-space",
                    "selection_policy_identity": "selection-policy",
                    "selected_configuration_identity": f"selected-configuration-{index + 1}",
                    "training_data_identity": train_id,
                    "test_data_identity": test_id,
                },
            }
        )
    return folds, {
        "schema": "walk-forward-methodology/v1",
        "independent_oos_evidence": {
            "classification": "independent_out_of_sample_evidence",
            "eligible": True,
            "evidence_path": "rolling_primary",
            "selection_exposed": False,
        },
    }


def _candidate_handoff_artifacts(
    candidate: str = "candidate",
    family: str = "family",
    holdout_end: str = "2026-01-01T00:00:00Z",
) -> tuple[dict, dict, dict[str, str]]:
    configuration_id = f"synthetic-execution-configuration:{candidate}"
    data_window = {
        "development_only": True,
        "holdout_exposed": False,
        "development": {
            "status": "READY",
            "dataset_identity": "development-dataset",
        },
        "locked_holdout": {
            "status": "READY",
            "dataset_identity": "locked-holdout-dataset",
            "start": "2025-01-01T00:00:00Z",
            "end_exclusive": holdout_end,
            "values_exposed": False,
        },
    }
    ticket16 = {
        "schema": "walk-forward-return-activity-evidence/v1",
        "provenance": {"computed": True, "unverified_sections": []},
        "data_window_contract": data_window,
    }
    ticket16["folds"], ticket16["methodology"] = _independent_ticket16_methodology()
    ticket16["identity"] = {
        "execution_configuration_identity": configuration_id,
        "development_dataset_identity": "development-dataset",
        "artifact_id": _content_identity("sha256", ticket16),
    }
    ticket17_id = f"synthetic-ticket17:{candidate}"
    finalist = {
        "outcome": "ELIGIBLE",
        "failure_reasons": [],
        "execution_configuration_identity": configuration_id,
        "upstream_evidence": {
            "ticket16_artifact_id": ticket16["identity"]["artifact_id"],
            "ticket17_artifact_id": ticket17_id,
            "execution_configuration_identity": configuration_id,
            "development_dataset_identity": "development-dataset",
        },
    }
    selection = {
        "schema": "candidate-selection-artifact/v1",
        "status": "ELIGIBLE_FOR_TICKET_20_HANDOFF",
        "ticket20_handoff_eligible": True,
        "development_only": True,
        "holdout_exposed": False,
        "promotion_allowed": False,
        "data_window_contract": data_window,
        "trial_family_identity": family,
        "selection_profile_identity": "synthetic-selection-profile",
        "trials": [finalist],
        "recommended_candidate": finalist,
        "methodology": {
            "independent_oos_evidence": {
                "classification": "independent_out_of_sample_evidence",
                "eligible": True,
                "evidence_path": "ticket16_and_ticket17_rolling_primary",
                "selection_exposed": False,
                "ticket16_artifact_id": ticket16["identity"]["artifact_id"],
                "ticket17_artifact_id": ticket17_id,
            }
        },
    }
    selection["identity"] = {
        "artifact_id": _content_identity("candidate-selection/v1:sha256", selection)
    }
    execution_identities = {
        "adaptation_policy": "synthetic-adaptation-policy",
        "grid_epoch_semantics": "synthetic-grid-epoch-semantics",
        "selection_procedure": "synthetic-selection-profile",
        "code": "synthetic-code",
        "schemas": "synthetic-schemas",
        "minute_dataset": "synthetic-minute-dataset",
        "event_dataset": "synthetic-event-dataset",
        "costs": "synthetic-costs",
        "venue_rules": "synthetic-venue-rules",
        "minute_execution": "synthetic-minute-execution",
        "event_execution": "synthetic-event-execution",
        "thresholds": "synthetic-thresholds",
        "seeds": "synthetic-seeds",
    }
    return ticket16, selection, execution_identities


def freeze(candidate: str = "candidate", family: str = "family") -> HoldoutFreeze:
    ticket16, selection, execution_identities = _candidate_handoff_artifacts(candidate, family)
    return HoldoutFreeze.from_candidate_handoff(
        ticket16_artifact=ticket16,
        candidate_selection_artifact=selection,
        execution_identities=execution_identities,
    )


def path(
    *,
    net_return: str = "0.05",
    max_drawdown: str = "-0.02",
    cycles: int = 12,
    active_months: int = 8,
    fingerprint: str = "a",
) -> HoldoutPathResult:
    return HoldoutPathResult.create(
        net_return=net_return,
        max_drawdown=max_drawdown,
        fills=30,
        cycles=cycles,
        active_months=active_months,
        realized_cycle_result="1.25",
        ending_inventory="0.01",
        costs="2.00",
        decisions=20,
        risk_passed=True,
        accounting_passed=True,
        data_passed=True,
        replay_fingerprint="sha256:" + fingerprint * 64,
        fill_mode="conservative",
    )


def evaluate(
    store: SQLiteHoldoutPackageStore,
    frozen: HoldoutFreeze | None = None,
    *,
    minute_runner=path,
    event_runner=path,
    resume_after_restart: bool = False,
):
    return evaluate_holdout(
        frozen or freeze(),
        store=store,
        minute_runner=minute_runner,
        event_runner=event_runner,
        resume_after_restart=resume_after_restart,
    )


def test_complete_minute_and_event_bundle_is_atomic_and_gate_owned(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    calls: list[str] = []

    bundle = evaluate(
        store,
        minute_runner=lambda: calls.append("minute") or path(),
        event_runner=lambda: calls.append("event") or path(net_return="0.045", fingerprint="b"),
    )

    assert calls == ["minute", "event"]
    assert bundle.status == "SEALED"
    assert bundle.promotion_eligible is True
    assert bundle.unresolved_gates == ()
    assert bundle.minute_result.net_return == Decimal("0.05")
    assert bundle.event_result.net_return == Decimal("0.045")
    assert bundle.bundle_id.startswith("sha256:")
    assert bundle.freeze.fill_mode == "conservative"
    assert bundle.minute_result.fill_mode == bundle.event_result.fill_mode == "conservative"


def test_path_and_fidelity_gates_fail_closed(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    bundle = evaluate(
        store,
        minute_runner=lambda: path(net_return="0.03", cycles=11),
        event_runner=lambda: path(net_return="0.05", max_drawdown="-0.04", fingerprint="b"),
    )

    assert bundle.status == "BLOCKED"
    assert bundle.promotion_eligible is False
    assert "minute.minimum_net_return" in bundle.unresolved_gates
    assert "minute.completed_cycle_activity" in bundle.unresolved_gates
    assert "fidelity.return_difference" in bundle.unresolved_gates
    assert "fidelity.max_drawdown_difference" in bundle.unresolved_gates
    with pytest.raises(ValueError, match="unresolved"):
        prepare_package(bundle, store=store, artifacts={"bundle": b"bundle"})


def test_ticket20_blocks_effective_fill_mode_that_disagrees_with_freeze(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")

    def optimistic() -> HoldoutPathResult:
        return HoldoutPathResult.create(
            net_return="0.05",
            max_drawdown="-0.02",
            fills=30,
            cycles=12,
            active_months=8,
            realized_cycle_result="1.25",
            ending_inventory="0.01",
            costs="2.00",
            decisions=20,
            risk_passed=True,
            accounting_passed=True,
            data_passed=True,
            replay_fingerprint="sha256:" + "b" * 64,
            fill_mode="optimistic",
        )

    blocked = evaluate(store, minute_runner=optimistic)
    assert blocked.status == "BLOCKED"
    assert "minute.fill_mode_matches_freeze" in blocked.unresolved_gates


def test_ticket20_freeze_rejects_optimistic_mode() -> None:
    ticket16, selection, execution_identities = _candidate_handoff_artifacts()
    with pytest.raises(ValueError, match="conservative"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
            fill_mode="optimistic",
        )


@pytest.mark.parametrize("mutation", ["frozen", "exposed"])
def test_ticket20_rejects_non_independent_fold_evidence(mutation: str) -> None:
    ticket16, selection, execution_identities = _candidate_handoff_artifacts()
    fold = ticket16["folds"][0]
    if mutation == "frozen":
        fold["selection"]["classification"] = "frozen_configuration_historical_evaluation"
    else:
        fold["selection"]["selection_exposed"] = True
    ticket16_payload = {key: value for key, value in ticket16.items() if key != "identity"}
    ticket16["identity"]["artifact_id"] = _content_identity("sha256", ticket16_payload)

    with pytest.raises(ValueError, match="not independent fold-local evidence"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


def test_second_candidate_is_rejected_by_durable_family_claim(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    evaluate(store, freeze("candidate-a"))
    calls: list[str] = []

    with pytest.raises(ValueError, match="already consumed"):
        evaluate(
            store,
            freeze("candidate-b"),
            minute_runner=lambda: calls.append("minute") or path(),
            event_runner=lambda: calls.append("event") or path(fingerprint="b"),
        )
    assert calls == []


def test_prepare_seal_transfer_and_admit_are_distinct_no_paper_actions(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    bundle = evaluate(store)
    artifacts = {"candidate": b"candidate", "bundle": b"bundle"}
    prepared = prepare_package(
        bundle, store=store, artifacts=artifacts, warnings=("reviewed locally",)
    )
    store.record(prepared)
    sealed = seal_package(prepared)
    store.record(sealed)
    transferred = transfer_package(sealed, receipt_id="transfer-1")
    store.record(transferred)
    admitted = admit_package(
        transferred,
        verifier_id="operations-1",
        observed_artifact_bytes=artifacts,
    )
    store.record(admitted)

    assert [item.action for item in admitted.history] == [
        "PREPARE",
        "SEAL",
        "TRANSFER",
        "VERIFY_ADMIT",
    ]
    assert admitted.state == "ADMITTED"
    assert admitted.unresolved_gates == ()
    assert admitted.artifact_hashes["candidate"].startswith("sha256:")
    assert admitted.paper_start_authorized is False
    assert not hasattr(admitted, "start_paper")
    assert store.load(admitted.package_id) == admitted

    with pytest.raises(ValueError, match="SEALED"):
        transfer_package(prepared, receipt_id="bad")


def test_admission_rejects_incorrect_independently_observed_hashes(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    bundle = evaluate(store, freeze("eligible"))
    prepared = prepare_package(bundle, store=store, artifacts={"bundle": b"bundle"})
    transferred = transfer_package(seal_package(prepared), receipt_id="transfer")

    with pytest.raises(ValueError, match="independent artifact verification"):
        admit_package(
            transferred,
            verifier_id="operations",
            observed_artifact_hashes={"bundle": "sha256:" + "0" * 64},
        )


def test_freeze_requires_exactly_twelve_months_and_complete_identities() -> None:
    ticket16, selection, execution_identities = _candidate_handoff_artifacts(
        holdout_end="2025-12-01T00:00:00Z"
    )
    with pytest.raises(ValueError, match="12 consecutive months"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )

    ticket16, selection, execution_identities = _candidate_handoff_artifacts()
    execution_identities.pop("code")
    with pytest.raises(ValueError, match="incomplete"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


def test_consumption_and_package_lifecycle_survive_store_restart(tmp_path: Path) -> None:
    database = tmp_path / "holdout.sqlite3"
    frozen = freeze()
    first = SQLiteHoldoutPackageStore(database)
    bundle = evaluate(first, frozen)
    prepared = prepare_package(bundle, store=first, artifacts={"bundle": b"bundle"})
    first.record(prepared)
    sealed = seal_package(prepared)
    first.record(sealed)
    first.close()

    reopened = SQLiteHoldoutPackageStore(database)
    loaded = reopened.load(sealed.package_id)
    assert reopened.consumed_candidate("family") == frozen.candidate_id
    assert loaded == sealed

    calls: list[str] = []
    replayed = evaluate(
        reopened,
        frozen,
        minute_runner=lambda: calls.append("minute") or path(fingerprint="b"),
        event_runner=lambda: calls.append("event") or path(fingerprint="c"),
    )
    assert calls == []
    assert replayed.bundle_id == bundle.bundle_id

    with pytest.raises(ValueError, match="already consumed"):
        evaluate(reopened, freeze("runner-up"))
