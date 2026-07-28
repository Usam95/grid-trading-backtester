from __future__ import annotations

import pytest

from gridlab.research.candidate_selection import (
    APPROVED_SEARCH_PARAMETERS,
    enumerate_trials,
    select_candidates,
)


def _evidence(passed: bool = True) -> dict:
    return {"identity": {"artifact_id": "ticket"}, "summary": {"gates": {"upstream": {"passed": passed}}}, "gates": {"upstream": {"passed": passed}}}


def test_only_approved_dimensions_and_stable_enumeration() -> None:
    trials = enumerate_trials({"grid.levels": [8, 12], "sizing.value": [20, 30]}, seed=7, budget=8)
    assert [t["parameters"] for t in trials] == [
        {"grid.levels": 8, "sizing.value": 20}, {"grid.levels": 8, "sizing.value": 30},
        {"grid.levels": 12, "sizing.value": 20}, {"grid.levels": 12, "sizing.value": 30},
    ]
    assert set(k for t in trials for k in t["parameters"]) <= set(APPROVED_SEARCH_PARAMETERS)
    with pytest.raises(ValueError, match="outside"):
        enumerate_trials({"fees.maker": [0.001]}, seed=7, budget=1)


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


def test_hard_gates_and_dsr_precede_ranking_and_explain_no_candidate() -> None:
    artifact = select_candidates(
        {}, {"grid.levels": [8]}, seed=1, trial_budget=1,
        ticket16=_evidence(False), ticket17=_evidence(), dataset_identities=["dev"], fixed_assumptions={},
        evaluator=lambda _spec, _n: {"metrics": {"deflated_sharpe": 0.99, "total_return": 9, "max_drawdown": 0, "n_trades": 9}},
    )
    assert artifact["status"] == "NO_ELIGIBLE_CANDIDATE"
    assert artifact["rejected_candidates"][0]["failure_reasons"] == ["upstream"]
    assert artifact["ticket20_handoff_eligible"] is False
