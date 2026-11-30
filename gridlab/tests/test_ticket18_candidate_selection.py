from __future__ import annotations

import pytest
from datetime import datetime, timezone

from gridlab.research.candidate_selection import (
    APPROVED_SEARCH_PARAMETERS,
    enumerate_trials,
    select_candidates,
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
    for index in range(48):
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
    assert artifact["ticket20_handoff_eligible"] is False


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
