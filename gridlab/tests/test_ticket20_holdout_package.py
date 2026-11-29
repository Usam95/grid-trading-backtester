from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from gridlab.research.holdout_package import (
    HoldoutConsumptionRegistry,
    HoldoutFreeze,
    HoldoutPathResult,
    SQLiteHoldoutPackageStore,
    admit_package,
    evaluate_holdout,
    expose_holdout,
    prepare_package,
    seal_package,
    transfer_package,
)


def freeze(candidate: str = "candidate") -> HoldoutFreeze:
    return HoldoutFreeze.create(
        family_id="family",
        candidate_id=candidate,
        identities={
            "adaptation_policy": "policy",
            "grid_epoch_semantics": "epoch",
            "selection_procedure": "selection",
            "code": "commit",
            "schemas": "schemas",
            "minute_dataset": "minute-data",
            "event_dataset": "event-data",
            "costs": "costs",
            "venue_rules": "rules",
            "minute_execution": "minute-execution",
            "event_execution": "event-execution",
            "thresholds": "thresholds",
            "seeds": "seeds",
        },
        holdout_start="2025-01-01T00:00:00Z",
        holdout_end_exclusive="2026-01-01T00:00:00Z",
    )


def path(
    *,
    net_return: str = "0.05",
    max_drawdown: str = "-0.02",
    cycles: int = 12,
    active_months: int = 8,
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
        replay_fingerprint="sha256:" + "a" * 64,
        fill_mode="conservative",
    )


def test_complete_minute_and_event_bundle_is_atomic_and_gate_owned() -> None:
    calls: list[str] = []

    bundle = evaluate_holdout(
        freeze(),
        minute_runner=lambda: calls.append("minute") or path(),
        event_runner=lambda: calls.append("event") or path(net_return="0.045"),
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

    with pytest.raises(RuntimeError, match="bundle was not produced"):
        evaluate_holdout(
            freeze(),
            minute_runner=lambda: path(),
            event_runner=lambda: (_ for _ in ()).throw(RuntimeError("event failed")),
        )


def test_path_and_fidelity_gates_fail_closed_with_classified_reasons() -> None:
    bundle = evaluate_holdout(
        freeze(),
        minute_runner=lambda: path(net_return="0.03", cycles=11),
        event_runner=lambda: path(net_return="0.05", max_drawdown="-0.04"),
    )

    assert bundle.status == "BLOCKED"
    assert bundle.promotion_eligible is False
    assert "minute.minimum_net_return" in bundle.unresolved_gates
    assert "minute.completed_cycle_activity" in bundle.unresolved_gates
    assert "fidelity.return_difference" in bundle.unresolved_gates
    assert "fidelity.max_drawdown_difference" in bundle.unresolved_gates


def test_ticket20_blocks_a_path_whose_effective_fill_mode_disagrees_with_the_freeze() -> None:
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
    bundle = evaluate_holdout(freeze(), minute_runner=optimistic, event_runner=path)
    conservative = evaluate_holdout(freeze(), minute_runner=path, event_runner=path)

    assert bundle.status == "BLOCKED"
    assert "minute.fill_mode_matches_freeze" in bundle.unresolved_gates
    assert bundle.bundle_id != conservative.bundle_id


def test_ticket20_freeze_rejects_optimistic_mode() -> None:
    frozen = freeze()
    with pytest.raises(ValueError, match="conservative"):
        HoldoutFreeze.create(
            family_id="family",
            candidate_id="candidate",
            identities=frozen.identities,
            fill_mode="optimistic",
            holdout_start="2025-01-01T00:00:00Z",
            holdout_end_exclusive="2026-01-01T00:00:00Z",
        )


def test_exposure_consumes_family_and_prevents_runner_up_substitution() -> None:
    registry = HoldoutConsumptionRegistry()
    bundle = evaluate_holdout(
        freeze(),
        minute_runner=path,
        event_runner=path,
    )

    exposed = expose_holdout(bundle, registry)

    assert exposed.holdout_exposed is True
    assert registry.consumed_candidate("family") == "candidate"
    with pytest.raises(ValueError, match="already consumed"):
        expose_holdout(
            evaluate_holdout(
                freeze("runner-up"),
                minute_runner=path,
                event_runner=path,
            ),
            registry,
        )


def test_prepare_seal_transfer_and_admit_are_distinct_no_paper_actions() -> None:
    exposed = expose_holdout(
        evaluate_holdout(freeze(), minute_runner=path, event_runner=path),
        HoldoutConsumptionRegistry(),
    )
    prepared = prepare_package(
        exposed,
        artifacts={"candidate": b"candidate", "bundle": b"bundle"},
        incidents=(),
        warnings=("reviewed locally",),
    )
    sealed = seal_package(prepared)
    transferred = transfer_package(sealed, receipt_id="transfer-1")
    admitted = admit_package(transferred, verifier_id="operations-1")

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

    with pytest.raises(ValueError, match="SEALED"):
        transfer_package(prepared, receipt_id="bad")


def test_package_admission_rejects_blocked_or_tampered_evidence() -> None:
    blocked = expose_holdout(
        evaluate_holdout(
            freeze(),
            minute_runner=lambda: path(net_return="0.01"),
            event_runner=path,
        ),
        HoldoutConsumptionRegistry(),
    )
    with pytest.raises(ValueError, match="unresolved"):
        prepare_package(blocked, artifacts={"bundle": b"bundle"})

    eligible = expose_holdout(
        evaluate_holdout(freeze("eligible"), minute_runner=path, event_runner=path),
        HoldoutConsumptionRegistry(),
    )
    prepared = prepare_package(eligible, artifacts={"bundle": b"bundle"})
    sealed = seal_package(prepared)
    transferred = transfer_package(sealed, receipt_id="transfer")

    with pytest.raises(ValueError, match="verification"):
        admit_package(
            transferred,
            verifier_id="operations",
            observed_artifact_hashes={"bundle": "sha256:" + "0" * 64},
        )


def test_freeze_requires_exactly_twelve_months_and_complete_identities() -> None:
    with pytest.raises(ValueError, match="12 consecutive months"):
        HoldoutFreeze.create(
            family_id="family",
            candidate_id="candidate",
            identities=dict(freeze().identities),
            holdout_start="2025-01-01T00:00:00Z",
            holdout_end_exclusive="2025-12-01T00:00:00Z",
        )

    identities = dict(freeze().identities)
    identities.pop("code")
    with pytest.raises(ValueError, match="incomplete"):
        HoldoutFreeze.create(
            family_id="family",
            candidate_id="candidate",
            identities=identities,
            holdout_start="2025-01-01T00:00:00Z",
            holdout_end_exclusive="2026-01-01T00:00:00Z",
        )


def test_consumption_and_package_lifecycle_survive_store_restart(tmp_path: Path) -> None:
    database = tmp_path / "holdout.sqlite3"
    bundle = evaluate_holdout(freeze(), minute_runner=path, event_runner=path)
    store = SQLiteHoldoutPackageStore(database)
    exposed = store.expose(bundle)
    prepared = prepare_package(exposed, artifacts={"bundle": b"bundle"})
    store.record(prepared)
    sealed = seal_package(prepared)
    store.record(sealed)
    store.close()

    reopened = SQLiteHoldoutPackageStore(database)
    loaded = reopened.load(sealed.package_id)

    assert reopened.consumed_candidate("family") == "candidate"
    assert loaded == sealed
    with pytest.raises(ValueError, match="already consumed"):
        reopened.expose(
            evaluate_holdout(
                freeze("runner-up"),
                minute_runner=path,
                event_runner=path,
            )
        )
