from __future__ import annotations

import pytest
from copy import deepcopy
from datetime import datetime, timezone

import gridlab.research.candidate_selection as candidate_selection_module
from gridlab.research.candidate_selection import (
    APPROVED_SEARCH_PARAMETERS,
    _development_input,
    _required_manifest_gates,
    enumerate_trials,
    select_candidates,
)
from gridlab.research.execution_identity import execution_configuration_identity
from gridlab.research.methodology import development_search_binding_identity
from gridlab.research.panel_robustness import (
    QUALIFICATION_POLICY_ID,
    required_hard_gate_manifest_for,
)
from gridlab.research.walk_forward import REQUIRED_HARD_GATE_MANIFEST
from gridlab.research.development_holdout import (
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
    add_months,
)


def _evidence(passed: bool = True) -> dict:
    return {
        "identity": {"artifact_id": "ticket"},
        "execution_policy": {"fill_mode": "conservative"},
        "summary": {"gates": {"upstream": {"passed": passed}}},
        "gates": {"upstream": {"passed": passed}},
    }


def _development_base() -> dict:
    records = []
    development_months = TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS
    for index in range(development_months):
        absolute_month = 2021 * 12 + 6 + index
        timestamp = datetime(
            absolute_month // 12,
            absolute_month % 12 + 1,
            1,
            tzinfo=timezone.utc,
        )
        price = 100.0 + (index % 4)
        records.append(
            {
                "timestamp": timestamp.isoformat(),
                "open": price,
                "high": price + 1.0,
                "low": price - 1.0,
                "close": price,
                "volume": 10.0,
            }
        )
    return {
        "symbol": "TESTUSDT",
        "initial_cash": 250.0,
        "data": {"kind": "dataframe", "records": records},
    }


def test_only_approved_dimensions_and_stable_enumeration() -> None:
    trials = enumerate_trials({"grid.levels": [8, 12], "sizing.value": [20, 30]}, seed=7, budget=8)
    assert [t["parameters"] for t in trials] == [
        {"grid.levels": 8, "sizing.value": 20}, {"grid.levels": 8, "sizing.value": 30},
        {"grid.levels": 12, "sizing.value": 20}, {"grid.levels": 12, "sizing.value": 30},
    ]
    assert set(k for t in trials for k in t["parameters"]) <= set(APPROVED_SEARCH_PARAMETERS)
    with pytest.raises(ValueError, match="outside"):
        enumerate_trials({"fees.maker": [0.001]}, seed=7, budget=1)


@pytest.mark.parametrize(
    ("search_space", "budget", "message"),
    [
        ({"grid.levels": [8]}, 0, "positive"),
        ({"grid.levels": []}, 1, "at least one value"),
        ({"grid.levels": "8"}, 1, "at least one value"),
    ],
)
def test_trial_enumeration_rejects_invalid_bounds(
    search_space: dict[str, list[object]], budget: int, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        enumerate_trials(search_space, seed=7, budget=budget)


def test_trial_enumeration_enforces_budget_and_marks_invalid_values() -> None:
    assert len(
        enumerate_trials({"grid.levels": [8, 12, 16]}, seed=7, budget=2)
    ) == 2

    trials = enumerate_trials(
        {
            "grid.levels": ["many", 101],
            "grid.spacing": ["unsupported", "arithmetic"],
        },
        seed=7,
        budget=4,
    )

    assert all(not trial["valid"] for trial in trials[:3])
    assert "must be an approved spacing value" in " ".join(
        trials[0]["failure_reasons"]
    )
    assert "is not numeric" in " ".join(trials[1]["failure_reasons"])
    assert "is outside" in " ".join(trials[3]["failure_reasons"])


def test_ticket135_symbol_specific_manifest_keeps_claim_and_own_symbol_gates() -> None:
    symbol_specific = {
        gate["name"]: gate
        for gate in required_hard_gate_manifest_for("symbol_specific")
    }
    cross_symbol = {
        gate["name"]: gate
        for gate in required_hard_gate_manifest_for("cross_symbol_generalization")
    }

    optional_panel = {
        "panel_breadth",
        "independent_fold_local_panel_breadth",
        "panel_regime_day_coverage",
    }
    assert optional_panel.isdisjoint(symbol_specific)
    assert optional_panel.issubset(cross_symbol)
    assert "selected_qualification_claim" in symbol_specific
    assert "selected_qualification_claim" in cross_symbol
    assert {
        "positive_regime_cells",
        "adverse_stress_settings",
        "independent_fold_local_selection",
        "computed_provenance",
    }.issubset(symbol_specific)


@pytest.mark.parametrize("claim_eligible", [True, False])
def test_ticket135_selected_claim_gate_blocks_failed_rolling_expanding_claim(
    claim_eligible: bool,
) -> None:
    descriptor = {
        "name": "selected_qualification_claim",
        "path": "methodology.qualification_claims",
        "check": "selected_qualification_claim",
    }
    artifact = {
        "qualification_track": "symbol_specific",
        "qualification_policy_id": QUALIFICATION_POLICY_ID,
        "provenance": {"required_gate_manifest": [descriptor]},
        "methodology": {
            "qualification_claims": {
                "policy_id": QUALIFICATION_POLICY_ID,
                "selected_track": "symbol_specific",
                "symbol_specific": {"eligible": claim_eligible},
            }
        },
    }

    gates = _required_manifest_gates(
        artifact,
        source="ticket17",
        manifest=(descriptor,),
        qualification_track="symbol_specific",
    )

    assert gates[0]["passed"] is True
    assert gates[1]["passed"] is claim_eligible


def test_duplicate_and_failed_trials_are_retained() -> None:
    artifact = select_candidates(
        {}, {"grid.levels": [8, 8, 12]}, seed=1, trial_budget=3,
        ticket16=_evidence(), ticket17=_evidence(), dataset_identities=["dev"],
        fixed_assumptions={"fees": "fixed"}, evaluator=lambda _spec, _n: {"metrics": {"deflated_sharpe": 0.99, "total_return": .1, "max_drawdown": -.01, "n_trades": 2}},
    )
    assert len(artifact["trials"]) == 3
    assert artifact["trials"][1]["outcome"] == "DUPLICATE"
    assert artifact["trial_family_identity"] == select_candidates(
        {}, {"grid.levels": [8, 8, 12]}, seed=1, trial_budget=3,
        ticket16=_evidence(), ticket17=_evidence(), dataset_identities=["dev"], fixed_assumptions={"fees": "fixed"},
        evaluator=lambda _spec, _n: {"metrics": {"deflated_sharpe": 0.99, "total_return": .1, "max_drawdown": -.01, "n_trades": 2}},
    )["trial_family_identity"]


def test_ticket18_normalizes_implicit_fill_mode_and_records_it_in_identity() -> None:
    observed: list[dict] = []
    artifact = select_candidates(
        _development_base(), {"grid.levels": [8]}, seed=1, trial_budget=1,
        ticket16=_evidence(), ticket17=_evidence(), dataset_identities=["dev"],
        fixed_assumptions={},
        evaluator=lambda spec, _n: observed.append(spec) or {"metrics": {}},
    )

    assert observed[0]["fill"]["mode"] == "conservative"
    assert artifact["execution_policy"]["fill_mode"] == "conservative"
    assert artifact["identity"]["artifact_id"].startswith("candidate-selection/v1:sha256:")


def test_ticket18_rejects_contradictory_optimistic_fill_mode() -> None:
    with pytest.raises(ValueError, match="conservative"):
        select_candidates(
            {**_development_base(), "fill": {"mode": "optimistic"}}, {"grid.levels": [8]}, seed=1,
            trial_budget=1, ticket16=_evidence(), ticket17=_evidence(),
            dataset_identities=["dev"], fixed_assumptions={},
        )


def test_ticket18_fails_closed_when_upstream_evidence_omits_fill_mode() -> None:
    ticket16 = _evidence()
    ticket16.pop("execution_policy")
    artifact = select_candidates(
        _development_base(), {"grid.levels": [8]}, seed=1, trial_budget=1,
        ticket16=ticket16, ticket17=_evidence(), dataset_identities=["dev"],
        fixed_assumptions={}, evaluator=lambda _spec, _n: {"metrics": {}},
    )

    assert "ticket16_conservative_fill_mode" in artifact["trials"][0]["failure_reasons"]


@pytest.mark.parametrize(
    ("binding_mode", "methodology_eligible"),
    [
        ("matching", True),
        ("different_search_family", False),
        ("wrong_candidate_identity", False),
        ("missing_sibling", True),
    ],
)
def test_ticket18_binds_exact_search_family_without_conflating_economic_gates(
    monkeypatch: pytest.MonkeyPatch,
    binding_mode: str,
    methodology_eligible: bool,
) -> None:
    monkeypatch.setattr(
        candidate_selection_module,
        "independent_fold_local_evidence",
        lambda _artifact, **_kwargs: (True, "synthetic independent fold-local evidence"),
    )
    base = _development_base()
    development_base, contract = _development_input(base)
    execution_ids = {}
    for level in (8, 12):
        candidate = deepcopy(development_base)
        candidate.setdefault("grid", {})["levels"] = level
        execution_ids[level] = execution_configuration_identity(
            candidate,
            development_dataset_identity=contract["development"].get("dataset_identity"),
            interval=contract.get("interval"),
        )

    def ticket17(level: int, *, family: str) -> dict:
        search = {
            "classification": "development_search",
            "candidate_pool_source": "normalized_search_parameter_space/v1",
            "family_identity": family,
            "request_identity": "search-request:ticket18",
            "dataset_identity": "search-dataset:ticket18",
            "range_identity": "search-range:ticket18",
            "range_start": "2020-01-01T00:00:00+00:00",
            "range_end_exclusive": "2020-02-01T00:00:00+00:00",
            "parameter_space_identity": "search-space:ticket18",
            "candidate_configurations_identity": "search-candidates:ticket18",
        }
        search["identity"] = development_search_binding_identity(search)
        return {
            "identity": {
                "artifact_id": f"ticket17:{level}",
                "execution_configuration_identity": execution_ids[level],
            },
            "methodology": {"development_search": search},
            "development_search": search,
        }

    second_family = (
        "search-family:other"
        if binding_mode == "different_search_family"
        else "search-family:ticket18"
    )
    ticket17_by_identity = {
        execution_ids[8]: ticket17(8, family="search-family:ticket18"),
    }
    if binding_mode not in {"missing_sibling", "wrong_candidate_identity"}:
        ticket17_by_identity[execution_ids[12]] = ticket17(12, family=second_family)
    if binding_mode == "wrong_candidate_identity":
        ticket17_by_identity[execution_ids[8]]["identity"][
            "execution_configuration_identity"
        ] = execution_ids[12]
    ticket16_by_identity = {
        identity: {
            "identity": {
                "artifact_id": f"ticket16:{level}",
                "execution_configuration_identity": identity,
            }
        }
        for level, identity in execution_ids.items()
    }

    artifact = select_candidates(
        base,
        {"grid.levels": [8, 12]},
        seed=3,
        trial_budget=2,
        ticket16={"by_execution_configuration_identity": ticket16_by_identity},
        ticket17={"by_execution_configuration_identity": ticket17_by_identity},
        dataset_identities=["development-dataset"],
        fixed_assumptions={},
        evaluator=lambda _spec, _count: {"metrics": {}},
    )

    independent = artifact["methodology"]["independent_oos_evidence"]
    assert independent["eligible"] is methodology_eligible
    assert artifact["status"] == "NO_ELIGIBLE_CANDIDATE"
    assert artifact["ticket20_handoff_eligible"] is False
    if methodology_eligible:
        assert independent["source_search"]["identity"]
    if binding_mode == "missing_sibling":
        trials_by_level = {
            trial["parameters"]["grid.levels"]: trial for trial in artifact["trials"]
        }
        assert trials_by_level[8]["methodology"]["independent_oos_evidence"]["eligible"] is True
        assert next(
            gate
            for gate in trials_by_level[12]["gates"]
            if gate["name"] == "ticket17_execution_identity"
        )["passed"] is False
        assert all(trial["outcome"] == "GATE_FAILED" for trial in artifact["trials"])
    elif not methodology_eligible:
        assert independent["source_search"] is None
        assert all(
            "ticket17_search_family_identity" in trial["failure_reasons"]
            for trial in artifact["trials"]
        )


def test_hard_gates_and_dsr_precede_ranking_and_explain_no_candidate() -> None:
    artifact = select_candidates(
        _development_base(), {"grid.levels": [8]}, seed=1, trial_budget=1,
        ticket16=_evidence(False), ticket17=_evidence(), dataset_identities=["dev"], fixed_assumptions={},
        evaluator=lambda _spec, _n: {"metrics": {"deflated_sharpe": 0.99, "total_return": 9, "max_drawdown": 0, "n_trades": 9}},
    )
    assert artifact["status"] == "NO_ELIGIBLE_CANDIDATE"
    assert "ticket16_execution_identity" in artifact["rejected_candidates"][0]["failure_reasons"]
    assert "ticket17_execution_identity" in artifact["rejected_candidates"][0]["failure_reasons"]
    assert "ticket17_gate_manifest" in artifact["rejected_candidates"][0]["failure_reasons"]
    assert "ticket17_computed_provenance" in artifact["rejected_candidates"][0]["failure_reasons"]
    assert "ticket16_independent_fold_local_selection" in artifact["rejected_candidates"][0]["failure_reasons"]
    assert artifact["ticket20_handoff_eligible"] is False


def test_ticket18_gate_rejects_misclassified_or_exposed_ticket16_folds() -> None:
    def evidence() -> dict:
        folds = []
        start = datetime(2021, 1, 1, tzinfo=timezone.utc)
        for index in range(ROLLING_FOLDS):
            train_start = add_months(start, index * TEST_MONTHS)
            train_end = add_months(train_start, TRAIN_MONTHS)
            test_end = add_months(train_end, TEST_MONTHS)
            train_id = f"train-{index + 1}"
            test_id = f"test-{index + 1}"
            folds.append(
                {
                    "fold": index + 1,
                    "path": "rolling_primary",
                    "selected_params": {"grid.levels": 12},
                    "training": {"start": train_start.isoformat(), "end_exclusive": train_end.isoformat()},
                    "test": {"start": train_end.isoformat(), "end_exclusive": test_end.isoformat()},
                    "data_identities": {
                        "training": {"dataset_identity": train_id, "range_identity": f"{train_id}-range"},
                        "test": {"dataset_identity": test_id, "range_identity": f"{test_id}-range"},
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
                        "decision_identity": f"decision-{index + 1}",
                        "parameter_space_identity": "space",
                        "selection_policy_identity": "policy",
                        "selected_configuration_identity": f"selected-{index + 1}",
                        "training_data_identity": train_id,
                        "test_data_identity": test_id,
                    },
                }
            )
        return {
            "schema": "walk-forward-return-activity-evidence/v1",
            "provenance": {
                "required_gate_manifest": [dict(gate) for gate in REQUIRED_HARD_GATE_MANIFEST]
            },
            "methodology": {
                "independent_oos_evidence": {
                    "classification": "independent_out_of_sample_evidence",
                    "eligible": True,
                    "evidence_path": "rolling_primary",
                    "selection_exposed": False,
                }
            },
            "folds": folds,
        }

    for mutation in ("frozen", "exposed"):
        artifact = evidence()
        if mutation == "frozen":
            artifact["folds"][0]["selection"]["classification"] = (
                "frozen_configuration_historical_evaluation"
            )
        else:
            artifact["folds"][0]["selection"]["selection_exposed"] = True
        gates = _required_manifest_gates(
            artifact,
            source="ticket16",
            manifest=REQUIRED_HARD_GATE_MANIFEST,
        )
        method_gate = next(
            gate for gate in gates if gate["name"] == "ticket16_independent_fold_local_selection"
        )
        assert method_gate["passed"] is False


def test_invalid_and_failed_trials_remain_auditable() -> None:
    missing_gates = {"identity": {"artifact_id": "ticket"}}

    invalid = select_candidates(
        {},
        {"grid.levels": [101]},
        seed=1,
        trial_budget=1,
        ticket16=missing_gates,
        ticket17=missing_gates,
        dataset_identities=["dev"],
        fixed_assumptions={},
    )
    assert invalid["trials"][0]["outcome"] == "INVALID"

    failed = select_candidates(
        _development_base(),
        {"grid.levels": [8]},
        seed=1,
        trial_budget=1,
        ticket16=missing_gates,
        ticket17=missing_gates,
        dataset_identities=["dev"],
        fixed_assumptions={},
        evaluator=lambda _spec, _n: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert failed["trials"][0]["outcome"] == "FAILED"
    assert failed["trials"][0]["failure_reasons"] == ["evaluation failed: boom"]
