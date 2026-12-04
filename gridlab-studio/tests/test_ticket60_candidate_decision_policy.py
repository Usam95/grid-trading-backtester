from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.research_candidate_decision import decide_search_candidates
from backend.research_performance_exposure import (
    PerformanceInspection,
    build_performance_exposure_ledger,
)
from backend.schemas import ResearchSearchJob


def _job() -> ResearchSearchJob:
    now = datetime.now(timezone.utc)
    return ResearchSearchJob.model_validate(
        {
            "id": "search-a",
            "status": "COMPLETED",
            "created_at": now,
            "updated_at": now,
            "progress": 100,
            "phase": "complete",
            "project_id": "project-a",
            "request": {"expected_revision": 1, "execution_mode": "parameter_search"},
            "preview": {
                "valid": True,
                "project_revision": 1,
                "execution_mode": "parameter_search",
                "engine_identity": "engine",
                "build_identity": "build",
                "configuration_identity": "config",
                "raw_combination_count": 2,
                "evaluated_trial_budget": 2,
                "generated_trial_count": 2,
                "project_id": "project-a",
                "family_identity": "family-a",
                "dataset_identity": "dataset-a",
                "range_identity": "range-a",
            },
            "identity": {
                "code": "code",
                "engine_identity": "engine",
                "build_identity": "build",
                "project": "project-a",
                "configuration": "config",
                "dataset": "dataset-a",
                "range": "range-a",
                "family": "family-a",
                "request": "request",
                "cache_key": "cache",
            },
            "planned_trials": 2,
            "trials": [
                {
                    "ordinal": i,
                    "configuration_identity": f"candidate-{i}",
                    "engine_configuration_identity": f"engine-{i}",
                    "status": "COMPLETED",
                    "hard_gate_state": "PASSED",
                    "ranking_eligible": True,
                    "execution_state": "executed",
                    "result_summary": {
                        "provenance": {"computed": True, "unverified_sections": []},
                        "hard_gates": {"all_passed": True},
                        "median_quarterly_return": 0.1 - i * 0.01,
                        "max_drawdown": -0.1,
                        "worst_quarterly_return": 0.01,
                        "max_concurrent_effective_orders": 4,
                        "turnover": 1,
                    },
                }
                for i in range(2)
            ],
        }
    )


def _evidence(job: ResearchSearchJob, ordinal: int):
    trial = job.trials[ordinal]
    common = {
        "project_id": "project-a",
        "search_job_id": "search-a",
        "trial_ordinal": ordinal,
        "search_family_identity": "family-a",
        "candidate_configuration_identity": trial.configuration_identity,
        "engine_configuration_identity": trial.engine_configuration_identity,
        "development_dataset_identity": "derived-dataset-a",
        "development_range_identity": "derived-range-a",
        "source_dataset_identity": "dataset-a",
        "source_range_identity": "range-a",
    }
    ticket16 = {
        "artifact_kind": "ticket16-standalone-development/v1",
        **common,
        "execution_configuration_identity": f"ticket16-execution-{ordinal}",
        "data_role": "development",
        "evidence": {
            "schema": "walk-forward-return-activity-evidence/v1",
            "provenance": {
                "computed": True,
                "kind": "COMPUTED",
                "computed_sections": [
                    "folds",
                    "expanding_sensitivity",
                    "frozen_candidate_sensitivity",
                    "methodology",
                    "summary.gates",
                    "data_window_contract",
                ],
                "required_sections": [
                    "folds",
                    "expanding_sensitivity",
                    "frozen_candidate_sensitivity",
                    "methodology",
                    "summary.gates",
                    "data_window_contract",
                ],
                "unverified_sections": [],
                "development_only": True,
                "holdout_exposed": False,
            },
            "identity": {
                "development_dataset_identity": "derived-dataset-a",
                "execution_configuration_identity": f"ticket16-execution-{ordinal}",
            },
            "summary": {"gates": {}},
            "folds": [
                {
                    "path": "rolling_primary",
                    "results": {
                        "flow_adjusted_return": str(0.1 - ordinal * 0.01),
                        "drawdown": "-0.1",
                        "max_concurrent_effective_orders": 4,
                        "gross_quote_turnover": "1",
                    },
                }
                for _ in range(4)
            ],
            "data_window_contract": {
                "development": {
                    "dataset_identity": "derived-dataset-a",
                    "range_identity": "derived-range-a",
                }
            },
        },
    }
    ticket17 = {
        "job_status": "COMPLETED",
        "sealed": True,
        "binding": {**common},
        "artifact": {
            "schema": "panel-regime-adverse-evidence/v1",
            "identity": {
                "execution_configuration_identity": trial.engine_configuration_identity,
                "development_dataset_identity": "derived-dataset-a",
            },
            "provenance": {"computed": True, "unverified_sections": []},
        },
    }
    return {"ticket16": ticket16, "ticket17": ticket17}


def _development():
    return {
        "project_id": "project-a",
        "role": "strict_replay",
        "source_dataset_identity": "dataset-a",
        "source_range_identity": "range-a",
        "derived_dataset_identity": "derived-dataset-a",
        "derived_range_identity": "derived-range-a",
    }


def test_known_prior_inspections_increase_count_without_granting_eligibility():
    job = _job()
    ledger = build_performance_exposure_ledger(
        [
            PerformanceInspection(
                inspection_id="prior:1",
                configuration_identity="prior-config",
                research_job_id="prior-job",
                result_identity="prior-result",
                state="inspected",
                source_identities=("dataset:prior",),
            )
        ],
        scope_identity="project-a",
    )
    result = decide_search_candidates(job, {}, _development(), exposure_ledger=ledger)
    assert result["nonduplicated_trial_count"] == 3
    assert result["decision_status"] == "NO_ELIGIBLE_CANDIDATE"


def test_missing_canonical_gates_and_family_dsr_fail_closed_with_all_reasons():
    job = _job()
    evidence = {trial.ordinal: _evidence(job, trial.ordinal) for trial in job.trials}

    result = decide_search_candidates(job, evidence, _development())

    assert result["decision_status"] == "NO_ELIGIBLE_CANDIDATE"
    assert [item["ordinal"] for item in result["rejected_candidates"]] == [0, 1]
    first_reasons = result["rejected_candidates"][0]["reasons"]
    assert any(
        "Ticket 16 gate rolling_positive_quarters" in reason for reason in first_reasons
    )
    assert any("Ticket 17 gate" in reason for reason in first_reasons)
    assert any(
        "cross-research performance-selection exposure" in reason
        for reason in first_reasons
    )


def test_caller_subset_cannot_reduce_full_trial_family_multiple_testing_count():
    job = _job().model_copy(
        update={
            "diagnostics": {
                "multiple_testing_dsr": {
                    "semantics": "accepted-deflated-sharpe/v1",
                    "threshold": 0.95,
                    "nonduplicated_trial_count": 1,
                }
            }
        }
    )
    evidence = {0: _evidence(job, 0)}

    result = decide_search_candidates(job, evidence, _development())

    assert result["family_trial_count"] == 2
    reasons = result["rejected_candidates"][0]["reasons"]
    assert any(
        "cross-research performance-selection exposure" in reason for reason in reasons
    )
    assert any(item["ordinal"] == 1 for item in result["rejected_candidates"])


def test_dsr_uses_unique_configuration_count_from_complete_ledger_and_retains_raw_count():
    job = _job()
    duplicate = job.trials[0].model_copy(
        update={
            "ordinal": 2,
            "status": "DUPLICATE",
            "configuration_identity": "candidate-0",
            "execution_state": "duplicate",
        }
    )
    job = job.model_copy(
        update={
            "trials": [*job.trials, duplicate],
            "planned_trials": 3,
            "diagnostics": {
                "multiple_testing_dsr": {
                    "semantics": "accepted-deflated-sharpe/v1",
                    "threshold": 0.95,
                    "nonduplicated_trial_count": 2,
                }
            },
        }
    )

    result = decide_search_candidates(job, {0: _evidence(job, 0)}, _development())

    assert result["family_trial_count"] == 3
    assert result["nonduplicated_trial_count"] == 2
    reasons = result["rejected_candidates"][0]["reasons"]
    assert any(
        "cross-research performance-selection exposure" in reason for reason in reasons
    )
    assert [item["ordinal"] for item in result["rejected_candidates"]] == [0, 1, 2]


def test_identity_mismatches_and_missing_evidence_are_preserved_per_trial():
    job = _job()
    evidence = {0: _evidence(job, 0)}
    evidence[0]["ticket17"]["binding"]["candidate_configuration_identity"] = "other"

    result = decide_search_candidates(job, evidence, _development())

    assert result["eligible_candidates"] == []
    assert len(result["rejected_candidates"]) == 2
    assert any(
        "Ticket 17 backend binding candidate_configuration_identity" in reason
        for reason in result["rejected_candidates"][0]["reasons"]
    )
    assert (
        "standalone Ticket 16 development evidence is unavailable"
        in result["rejected_candidates"][1]["reasons"]
    )
    assert (
        "sealed Ticket 17 evidence is unavailable"
        in result["rejected_candidates"][1]["reasons"]
    )


@pytest.mark.parametrize(
    "calendar, expected_reason",
    [
        (
            {
                "source": {
                    "start": "2023-05-01T00:00:00+00:00",
                    "end_exclusive": "2027-01-01T00:00:00+00:00",
                },
                "development": {
                    "start": "2023-05-01T00:00:00+00:00",
                    "end_exclusive": "2026-03-01T00:00:00+00:00",
                    "dataset_identity": "derived-dataset-a",
                    "range_identity": "derived-range-a",
                },
                "locked_holdout": {
                    "start": "2026-03-01T00:00:00+00:00",
                    "end_exclusive": "2027-01-01T00:00:00+00:00",
                },
            },
            "does not match the Ticket 118 campaign calendar",
        ),
        (
            {
                "development": {
                    "dataset_identity": "derived-dataset-a",
                    "range_identity": "derived-range-a",
                },
            },
            "Ticket 16 Ticket 118 campaign calendar boundaries are missing",
        ),
    ],
)
def test_shifted_or_missing_ticket118_calendar_never_admits_candidate(
    calendar, expected_reason, monkeypatch
):
    import backend.research_candidate_decision as decision

    monkeypatch.setattr(
        decision, "_ticket16_gate_passes", lambda evidence, gate: (True, "passed")
    )
    monkeypatch.setattr(decision, "_ticket17_reasons", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        decision,
        "evaluate_search_family_dsr",
        lambda *args, **kwargs: {"blockers": [], "nonduplicated_trial_count": 2},
    )
    job = _job()
    evidence = {trial.ordinal: _evidence(job, trial.ordinal) for trial in job.trials}
    for candidate_evidence in evidence.values():
        candidate_evidence["ticket16"]["evidence"]["data_window_contract"].update(
            calendar
        )

    result = decide_search_candidates(job, evidence, _development())

    assert result["eligible_candidates"] == []
    assert all(
        any(expected_reason in reason for reason in candidate["reasons"])
        for candidate in result["rejected_candidates"]
    )


def test_ticket118_calendar_gate_allows_matching_calendar(monkeypatch):
    import backend.research_candidate_decision as decision

    monkeypatch.setattr(
        decision, "_ticket16_gate_passes", lambda evidence, gate: (True, "passed")
    )
    monkeypatch.setattr(decision, "_ticket17_reasons", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        decision,
        "evaluate_search_family_dsr",
        lambda *args, **kwargs: {"blockers": [], "nonduplicated_trial_count": 2},
    )
    job = _job()
    evidence = {trial.ordinal: _evidence(job, trial.ordinal) for trial in job.trials}
    evidence[1]["ticket16"]["evidence"]["folds"] = [
        {
            "path": "rolling_primary",
            "results": {
                "flow_adjusted_return": "0.099",
                "drawdown": "-0.1",
                "max_concurrent_effective_orders": 4,
                "gross_quote_turnover": "1",
            },
        }
        for _ in range(4)
    ]
    matching = {
        "source": {
            "start": "2023-04-01T00:00:00Z",
            "end_exclusive": "2026-12-01T00:00:00Z",
        },
        "development": {
            "start": "2023-04-01T00:00:00+00:00",
            "end_exclusive": "2026-02-01T00:00:00+00:00",
            "dataset_identity": "derived-dataset-a",
            "range_identity": "derived-range-a",
        },
    }
    for candidate_evidence in evidence.values():
        candidate_evidence["ticket16"]["evidence"]["data_window_contract"].update(
            matching
        )

    result = decide_search_candidates(job, evidence, _development())

    assert len(result["eligible_candidates"]) == 2
    groups = {
        item["practical_equivalence"]["group"] for item in result["eligible_candidates"]
    }
    assert len(groups) == 1
    assert all(
        "0.25 percentage points" in item["practical_equivalence"]["summary"]
        for item in result["eligible_candidates"]
    )
    assert all(
        "(0.1)" in item["practical_equivalence"]["summary"]
        for item in result["eligible_candidates"]
    )


def test_failed_hard_gate_high_return_trial_cannot_rank_above_survivor(monkeypatch):
    import backend.research_candidate_decision as decision

    monkeypatch.setattr(
        decision, "_ticket16_gate_passes", lambda evidence, gate: (True, "passed")
    )
    monkeypatch.setattr(decision, "_ticket118_calendar_reasons", lambda evidence: [])
    monkeypatch.setattr(decision, "_ticket17_reasons", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        decision,
        "evaluate_search_family_dsr",
        lambda *args, **kwargs: {
            "blockers": [],
            "nonduplicated_trial_count": 2,
            "status": "EVALUATED",
            "eligible": True,
            "dsr_probability": 0.99,
            "threshold": 0.95,
            "family_trial_count": 2,
            "exposure_snapshot_identity": "inventory-a",
        },
    )
    job = _job()
    trials = list(job.trials)
    trials[1] = trials[1].model_copy(
        update={
            "hard_gate_state": "FAILED",
            "ranking_eligible": False,
        }
    )
    job = job.model_copy(update={"trials": trials})
    evidence = {trial.ordinal: _evidence(job, trial.ordinal) for trial in job.trials}
    # The failing candidate has the stronger Ticket 16 return path; it must
    # remain rejected and never enter survivor ranking.
    lower_return = _evidence(job, 0)["ticket16"]
    lower_return["evidence"]["folds"] = [
        {
            "path": "rolling_primary",
            "results": {
                "flow_adjusted_return": "0.01",
                "drawdown": "-0.1",
                "max_concurrent_effective_orders": 4,
                "gross_quote_turnover": "1",
            },
        }
        for _ in range(4)
    ]
    evidence[0]["ticket16"] = lower_return

    result = decide_search_candidates(job, evidence, _development())

    assert [item["ordinal"] for item in result["eligible_candidates"]] == [0]
    assert result["eligible_candidates"][0]["rank"] == 1
    rejected = next(
        item for item in result["rejected_candidates"] if item["ordinal"] == 1
    )
    assert rejected["rank"] is None
    assert "Search trial hard gates did not pass" in rejected["reasons"]


def test_missing_derived_development_identity_returns_complete_rejected_ledger():
    selected_source_only = {
        "project_id": "project-a",
        "role": "strict_replay",
        "source_dataset_identity": "dataset-a",
        "source_range_identity": "range-a",
    }

    result = decide_search_candidates(_job(), {}, selected_source_only)

    assert result["development_dataset_identity"] is None
    assert result["family_trial_count"] == 2
    assert result["eligible_candidates"] == []
    assert [item["ordinal"] for item in result["rejected_candidates"]] == [0, 1]
    for candidate in result["rejected_candidates"]:
        assert (
            "derived development dataset identity is unavailable"
            in candidate["reasons"]
        )
        assert (
            "derived development range identity is unavailable" in candidate["reasons"]
        )


@pytest.mark.parametrize(
    "change, message",
    [
        ({"role": "holdout"}, "strict-replay development selection"),
        ({"project_id": "other"}, "another project"),
    ],
)
def test_non_development_or_mismatched_selection_fails_closed(change, message):
    with pytest.raises(ValueError, match=message):
        decide_search_candidates(_job(), {}, {**_development(), **change})
