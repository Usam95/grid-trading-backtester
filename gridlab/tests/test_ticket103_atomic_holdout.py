from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread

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


def _identity(value: object, prefix: str) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return f"{prefix}:sha256:{hashlib.sha256(raw).hexdigest()}"


def _domain_identity(schema: str, value: object) -> str:
    raw = json.dumps(
        {"schema": schema, "value": value},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode()
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _handoff(
    candidate: str = "candidate-a", family: str = "family-ticket103"
) -> tuple[dict, dict, dict[str, str]]:
    execution_identity = (
        "execution-configuration/v1:sha256:" + hashlib.sha256(candidate.encode()).hexdigest()
    )
    data_window = {
        "development_only": True,
        "holdout_exposed": False,
        "development": {
            "status": "READY",
            "dataset_identity": "development-dataset",
            "start": "2021-07-01T00:00:00+00:00",
            "end_exclusive": "2025-07-01T00:00:00+00:00",
        },
        "locked_holdout": {
            "status": "READY",
            "dataset_identity": "locked-holdout-dataset",
            "start": "2025-07-01T00:00:00+00:00",
            "end_exclusive": "2026-07-01T00:00:00+00:00",
            "values_exposed": False,
        },
    }
    ticket16: dict = {
        "schema": "walk-forward-return-activity-evidence/v1",
        "provenance": {
            "computed": True,
            "unverified_sections": [],
            "development_only": True,
            "holdout_exposed": False,
        },
        "data_window_contract": copy.deepcopy(data_window),
        "summary": {"gates": {"all_required": {"passed": True}}},
    }
    ticket16["identity"] = {
        "artifact_id": "sha256:"
        + hashlib.sha256(
            json.dumps(ticket16, sort_keys=True, separators=(",", ":"), default=str).encode()
        ).hexdigest(),
        "execution_configuration_identity": execution_identity,
        "development_dataset_identity": "development-dataset",
    }
    ticket17_identity = f"ticket17-{candidate}"
    finalist = {
        "outcome": "ELIGIBLE",
        "failure_reasons": [],
        "execution_configuration_identity": execution_identity,
        "development_dataset_identity": "development-dataset",
        "upstream_evidence": {
            "ticket16_artifact_id": ticket16["identity"]["artifact_id"],
            "ticket17_artifact_id": ticket17_identity,
            "execution_configuration_identity": execution_identity,
            "development_dataset_identity": "development-dataset",
        },
        "gates": [{"name": "all_required", "passed": True}],
        "parameters": {"grid.levels": 8},
    }
    selection: dict = {
        "schema": "candidate-selection-artifact/v1",
        "status": "ELIGIBLE_FOR_TICKET_20_HANDOFF",
        "development_only": True,
        "holdout_exposed": False,
        "data_window_contract": copy.deepcopy(data_window),
        "promotion_allowed": False,
        "selection_profile_identity": "search-profile-identity",
        "trial_family_identity": family,
        "seed": 18018,
        "dataset_identities": ["development-dataset"],
        "upstream": {
            "ticket16_artifact_id": ticket16["identity"]["artifact_id"],
            "ticket17_artifact_id": ticket17_identity,
        },
        "trials": [copy.deepcopy(finalist)],
        "recommended_candidate": finalist,
        "rejected_candidates": [],
        "ticket20_handoff_eligible": True,
    }
    selection["identity"] = {
        "artifact_id": _identity(selection, "candidate-selection/v1"),
        "report_id": "candidate-selection-report-id",
    }
    execution_identities = {
        "adaptation_policy": "adaptation-policy",
        "grid_epoch_semantics": "grid-epoch-semantics",
        "selection_procedure": "search-profile-identity",
        "code": "source-build",
        "schemas": "schema-set",
        "minute_dataset": "minute-holdout-dataset",
        "event_dataset": "event-holdout-dataset",
        "costs": "cost-model",
        "venue_rules": "venue-rules",
        "minute_execution": "minute-execution",
        "event_execution": "event-execution",
        "thresholds": "promotion-thresholds",
        "seeds": "holdout-seeds",
    }
    return ticket16, selection, execution_identities


def freeze(candidate: str = "candidate-a", family: str = "family-ticket103") -> HoldoutFreeze:
    ticket16, selection, identities = _handoff(candidate, family)
    return HoldoutFreeze.from_candidate_handoff(
        ticket16_artifact=ticket16,
        candidate_selection_artifact=selection,
        execution_identities=identities,
    )


def path_result(*, fingerprint: str = "a", net_return: str = "0.05") -> HoldoutPathResult:
    return HoldoutPathResult.create(
        net_return=net_return,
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
        replay_fingerprint="sha256:" + fingerprint * 64,
        fill_mode="conservative",
    )


def evaluate(store: SQLiteHoldoutPackageStore, frozen: HoldoutFreeze, *, runner=None):
    calls = runner if runner is not None else []

    def minute():
        calls.append("minute")
        return path_result()

    def event():
        calls.append("event")
        return path_result(fingerprint="b")

    bundle = evaluate_holdout(
        frozen,
        store=store,
        minute_runner=minute,
        event_runner=event,
    )
    return bundle, calls


def _prepared(tmp_path: Path, name: str = "holdout.sqlite3"):
    store = SQLiteHoldoutPackageStore(tmp_path / name)
    bundle, _calls = evaluate(store, freeze())
    package = prepare_package(bundle, store=store, artifacts={"bundle": b"bundle"})
    return store, bundle, package


def test_ticket103_binds_freeze_to_recommended_candidate_and_exact_ticket16_holdout() -> None:
    ticket16, selection, identities = _handoff()
    frozen = HoldoutFreeze.from_candidate_handoff(
        ticket16_artifact=ticket16,
        candidate_selection_artifact=selection,
        execution_identities=identities,
    )

    assert frozen.family_id == selection["trial_family_identity"]
    assert frozen.candidate_id
    assert (
        frozen.identities["candidate_configuration"]
        == selection["recommended_candidate"]["execution_configuration_identity"]
    )
    finalist_id = _domain_identity("ticket20-finalist/v1", selection["recommended_candidate"])
    assert frozen.identities["finalist"] == finalist_id
    assert frozen.candidate_id == _domain_identity(
        "ticket20-candidate/v1",
        {
            "family_id": selection["trial_family_identity"],
            "execution_configuration_identity": frozen.identities["candidate_configuration"],
            "finalist_identity": finalist_id,
        },
    )
    assert frozen.identities["ticket16_evidence"] == ticket16["identity"]["artifact_id"]
    assert frozen.identities["candidate_selection_artifact"] == selection["identity"]["artifact_id"]
    assert frozen.identities["locked_holdout_dataset"] == "locked-holdout-dataset"
    assert frozen.holdout_start.isoformat() == "2025-07-01T00:00:00+00:00"
    assert frozen.holdout_end_exclusive.isoformat() == "2026-07-01T00:00:00+00:00"

    mismatched = copy.deepcopy(selection)
    mismatched["data_window_contract"]["locked_holdout"]["end_exclusive"] = (
        "2026-06-01T00:00:00+00:00"
    )
    mismatched["identity"]["artifact_id"] = _identity(
        {key: value for key, value in mismatched.items() if key != "identity"},
        "candidate-selection/v1",
    )
    with pytest.raises(ValueError, match="Ticket 16 holdout boundary"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            candidate_selection_artifact=mismatched,
            execution_identities=identities,
        )

    mismatched_development = copy.deepcopy(ticket16)
    mismatched_development["identity"]["development_dataset_identity"] = "wrong-development-data"
    with pytest.raises(ValueError, match="Ticket 16 evidence is not bound"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=mismatched_development,
            candidate_selection_artifact=selection,
            execution_identities=identities,
        )


def test_ticket103_unattested_freeze_cannot_start_a_runner(tmp_path: Path) -> None:
    verified = freeze()
    unverified = replace(verified, _handoff_verified=False)
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    calls: list[str] = []

    with pytest.raises(ValueError, match="verified candidate freeze"):
        evaluate_holdout(
            unverified,
            store=store,
            minute_runner=lambda: calls.append("minute") or path_result(),
            event_runner=lambda: calls.append("event") or path_result(fingerprint="b"),
        )

    assert calls == []
    assert store.consumed_candidate(verified.family_id) is None
    store.close()


def test_ticket103_family_is_consumed_before_runner_up_can_start(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    bundle_a, calls_a = evaluate(store, freeze("candidate-a"))
    calls_b: list[str] = []

    with pytest.raises(ValueError, match="candidate"):
        evaluate_holdout(
            freeze("candidate-b"),
            store=store,
            minute_runner=lambda: calls_b.append("minute") or path_result(),
            event_runner=lambda: calls_b.append("event") or path_result(fingerprint="b"),
        )

    assert calls_a == ["minute", "event"]
    assert calls_b == []
    assert bundle_a.holdout_exposed is True
    assert store.consumed_candidate(bundle_a.freeze.family_id) == bundle_a.freeze.candidate_id


def test_ticket103_two_sqlite_connections_have_one_winner_without_timing_race(
    tmp_path: Path,
) -> None:
    database = tmp_path / "race.sqlite3"
    first_started = Event()
    release_first = Event()
    first_bundles = []
    first_errors: list[BaseException] = []
    calls_b: list[str] = []

    def first_runner():
        first_started.set()
        assert release_first.wait(5), "controlled transaction interleaving was not released"
        return path_result()

    def first_connection():
        store_a = SQLiteHoldoutPackageStore(database)
        try:
            first_bundles.append(
                evaluate_holdout(
                    freeze("candidate-a"),
                    store=store_a,
                    minute_runner=first_runner,
                    event_runner=lambda: path_result(fingerprint="b"),
                )
            )
        except BaseException as exc:  # retained for assertion in the test thread
            first_errors.append(exc)
        finally:
            store_a.close()

    thread = Thread(target=first_connection)
    thread.start()
    assert first_started.wait(5)
    store_b = SQLiteHoldoutPackageStore(database)
    winner = freeze("candidate-a")
    assert store_b.consumed_candidate(winner.family_id) == winner.candidate_id
    with pytest.raises(ValueError, match="candidate"):
        evaluate_holdout(
            freeze("candidate-b"),
            store=store_b,
            minute_runner=lambda: calls_b.append("minute") or path_result(),
            event_runner=lambda: calls_b.append("event") or path_result(fingerprint="c"),
        )
    release_first.set()
    thread.join(5)

    assert not thread.is_alive()
    assert first_errors == []
    assert len(first_bundles) == 1
    assert first_bundles[0].holdout_exposed is True
    assert calls_b == []
    assert store_b.consumed_candidate(first_bundles[0].freeze.family_id) == (
        first_bundles[0].freeze.candidate_id
    )
    store_b.close()


def test_ticket103_failed_runner_is_unexposed_and_exact_restart_recovery_is_bound(
    tmp_path: Path,
) -> None:
    database = tmp_path / "restart.sqlite3"
    store = SQLiteHoldoutPackageStore(database)
    frozen = freeze("candidate-a")
    calls: list[str] = []

    with pytest.raises(RuntimeError, match="bundle was not produced"):
        evaluate_holdout(
            frozen,
            store=store,
            minute_runner=lambda: calls.append("minute") or path_result(),
            event_runner=lambda: (
                calls.append("event") or (_ for _ in ()).throw(RuntimeError("event failed"))
            ),
        )
    assert store.consumed_candidate(frozen.family_id) == frozen.candidate_id
    store.close()

    reopened = SQLiteHoldoutPackageStore(database)
    with pytest.raises(ValueError, match="restart recovery"):
        evaluate_holdout(
            frozen,
            store=reopened,
            minute_runner=lambda: calls.append("unexpected"),
            event_runner=lambda: calls.append("unexpected"),
        )
    recovered = evaluate_holdout(
        frozen,
        store=reopened,
        minute_runner=lambda: calls.append("minute-recovered") or path_result(),
        event_runner=lambda: calls.append("event-recovered") or path_result(fingerprint="b"),
        resume_after_restart=True,
    )
    assert recovered.holdout_exposed is True
    assert calls == ["minute", "event", "minute-recovered", "event-recovered"]
    reopened.close()

    final = SQLiteHoldoutPackageStore(database)
    repeated_calls: list[str] = []
    repeated = evaluate_holdout(
        frozen,
        store=final,
        minute_runner=lambda: repeated_calls.append("minute"),
        event_runner=lambda: repeated_calls.append("event"),
    )
    assert repeated == recovered
    assert repeated_calls == []
    final.close()


def test_ticket103_mutable_exposed_flag_cannot_authorize_package_preparation(
    tmp_path: Path,
) -> None:
    source = SQLiteHoldoutPackageStore(tmp_path / "source.sqlite3")
    bundle, _calls = evaluate(source, freeze())
    forged = replace(bundle, holdout_exposed=True)
    unrelated_store = SQLiteHoldoutPackageStore(tmp_path / "unrelated.sqlite3")

    with pytest.raises(ValueError, match="durable consumption"):
        prepare_package(forged, store=unrelated_store, artifacts={"bundle": b"bundle"})

    unrelated_store.close()
    source.close()


@pytest.mark.parametrize(
    "changes",
    [
        {"artifact_hashes": {"bundle": "sha256:" + "0" * 64}},
        {"manifest_hash": "sha256:" + "0" * 64},
        {"gate_matrix": {"tampered": False}},
        {"replay_fingerprints": ("sha256:" + "0" * 64, "sha256:" + "1" * 64)},
        {"candidate_id": "different-candidate"},
        {"family_id": "different-family"},
        {"freeze_id": "different-freeze"},
        {"candidate_handoff_id": "different-handoff"},
        {"holdout_start": "2025-08-01T00:00:00+00:00"},
        {"holdout_end_exclusive": "2026-08-01T00:00:00+00:00"},
        {"holdout_identities": {"tampered": "identity"}},
        {"holdout_bundle_id": "different-bundle"},
        {"unresolved_gates": ("tampered",)},
        {"incidents": ("tampered",)},
        {"warnings": ("tampered",)},
        {"history": ()},
        {"transfer_receipt_id": "premature-receipt"},
        {"paper_start_authorized": True},
    ],
)
def test_ticket103_same_state_package_write_rejects_changed_immutable_facts(
    tmp_path: Path, changes: dict
) -> None:
    store, _bundle, package = _prepared(tmp_path)
    store.record(package)  # exact same bytes are idempotent
    with pytest.raises(ValueError, match="same-state"):
        store.record(replace(package, **changes))
    assert store.load(package.package_id) == package
    store.close()


def test_ticket103_transitions_allow_only_the_declared_lifecycle_fields(tmp_path: Path) -> None:
    store, _bundle, prepared = _prepared(tmp_path)
    sealed = seal_package(prepared)
    with pytest.raises(ValueError, match="only permitted"):
        store.record(replace(sealed, transfer_receipt_id="premature-receipt"))
    store.record(sealed)

    with pytest.raises(ValueError, match="same-state"):
        store.record(replace(sealed, artifact_hashes={"bundle": "sha256:" + "0" * 64}))

    transferred = transfer_package(sealed, receipt_id="receipt-1")
    with pytest.raises(ValueError, match="immutable package facts"):
        store.record(replace(transferred, artifact_hashes={"bundle": "sha256:" + "0" * 64}))
    store.record(transferred)

    admitted = admit_package(
        transferred,
        verifier_id="operations-1",
        observed_artifact_hashes=dict(transferred.artifact_hashes),
    )
    with pytest.raises(ValueError, match="transition allowlist"):
        store.record(replace(admitted, paper_start_authorized=True))
    store.record(admitted)
    assert [item.action for item in store.load(admitted.package_id).history] == [
        "PREPARE",
        "SEAL",
        "TRANSFER",
        "VERIFY_ADMIT",
    ]
    assert admitted.paper_start_authorized is False
    store.close()


@pytest.mark.parametrize(
    "observed",
    [None, {}, {"other": "sha256:" + "a" * 64}, {"bundle": ""}, {"bundle": "sha256:" + "0" * 64}],
)
def test_ticket103_admission_rejects_missing_empty_incomplete_or_mismatched_hashes(
    tmp_path: Path, observed
) -> None:
    store, _bundle, prepared = _prepared(tmp_path)
    transferred = transfer_package(seal_package(prepared), receipt_id="receipt")
    with pytest.raises(ValueError, match="independent artifact verification"):
        admit_package(
            transferred,
            verifier_id="operations-1",
            observed_artifact_hashes=observed,
        )
    store.close()


def test_ticket103_admission_accepts_independent_hashes_or_rehashed_bytes(tmp_path: Path) -> None:
    store, _bundle, prepared = _prepared(tmp_path)
    transferred = transfer_package(seal_package(prepared), receipt_id="receipt")
    admitted = admit_package(
        transferred,
        verifier_id="operations-1",
        observed_artifact_bytes={"bundle": b"bundle"},
    )
    assert admitted.state == "ADMITTED"
    assert admitted.paper_start_authorized is False

    second_store, _bundle_2, prepared_2 = _prepared(tmp_path, "hashes.sqlite3")
    transferred_2 = transfer_package(seal_package(prepared_2), receipt_id="receipt-2")
    admitted_2 = admit_package(
        transferred_2,
        verifier_id="operations-2",
        observed_artifact_hashes=dict(transferred_2.artifact_hashes),
    )
    assert admitted_2.state == "ADMITTED"
    assert admitted_2.paper_start_authorized is False
    second_store.close()
    store.close()


def test_ticket103_migrates_legacy_holdout_rows_and_keeps_packages_readable(
    tmp_path: Path,
) -> None:
    database = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE holdout_consumption (
            family_id TEXT PRIMARY KEY,
            candidate_id TEXT NOT NULL,
            bundle_id TEXT NOT NULL
        );
        CREATE TABLE paper_candidate_packages (
            package_id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            payload TEXT NOT NULL
        );
        CREATE TABLE paper_candidate_actions (
            action_id TEXT PRIMARY KEY,
            package_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            action TEXT NOT NULL,
            UNIQUE(package_id, ordinal)
        );
        """
    )
    legacy_payload = {
        "schema": "paper-candidate-package/v1",
        "package_id": "legacy-package",
        "state": "PREPARED",
        "holdout_bundle_id": "legacy-bundle",
        "freeze_id": "legacy-freeze",
        "artifact_hashes": {"bundle": "sha256:" + "a" * 64},
        "gate_matrix": {"legacy-gate": True},
        "unresolved_gates": [],
        "incidents": [],
        "warnings": [],
        "replay_fingerprints": ["legacy-minute", "legacy-event"],
        "manifest_hash": "legacy-manifest",
        "history": [{"action": "PREPARE", "action_id": "legacy-action"}],
        "paper_start_authorized": False,
    }
    connection.execute(
        "INSERT INTO holdout_consumption VALUES (?, ?, ?)",
        ("legacy-family", "legacy-candidate", "legacy-bundle"),
    )
    connection.execute(
        "INSERT INTO paper_candidate_packages VALUES (?, ?, ?)",
        ("legacy-package", "PREPARED", json.dumps(legacy_payload)),
    )
    connection.commit()
    connection.close()

    store = SQLiteHoldoutPackageStore(database)
    assert store.consumed_candidate("legacy-family") == "legacy-candidate"
    assert store.load("legacy-package").candidate_id is None
    calls: list[str] = []
    with pytest.raises(ValueError, match="legacy-candidate"):
        evaluate_holdout(
            freeze("new-candidate", "legacy-family"),
            store=store,
            minute_runner=lambda: calls.append("minute") or path_result(),
            event_runner=lambda: calls.append("event") or path_result(fingerprint="b"),
        )
    assert calls == []
    store.close()
