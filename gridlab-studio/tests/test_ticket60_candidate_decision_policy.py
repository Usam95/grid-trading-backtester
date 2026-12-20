from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from backend.panel_robustness_jobs import (
    PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
    TICKET17_ANALYSIS_INPUT_CONTRACT_SCHEMA,
    TICKET17_DEVELOPMENT_DERIVATION_POLICY,
)
from backend.research_candidate_decision import (
    TICKET118_DEVELOPMENT_END,
    TICKET118_SOURCE_END,
    TICKET118_SOURCE_START,
    _ticket17_reasons,
    decide_search_candidates,
)
from backend.research_performance_exposure import (
    PerformanceInspection,
    build_performance_exposure_ledger,
)
from backend.schemas import ResearchSearchJob
from gridlab.canonical._identity import content_identity
from gridlab.research.panel_robustness import TICKET17_CONCENTRATION_GATE_ID
from gridlab.research.qualification_policy import QUALIFICATION_POLICY_ID


def _concentration_summary(source_execution_ids: list[str]) -> dict[str, object]:
    return {
        "schema": "ticket17-concentration-evidence/v1",
        "gate_id": TICKET17_CONCENTRATION_GATE_ID,
        "scope": "development_rolling_primary_test_folds",
        "metric": "positive_regime_cell_net_pnl_share",
        "units": {"net_result": "EUR", "share": "fraction"},
        "numerator": 1.0,
        "denominator": 2.0,
        "share": 0.5,
        "accepted_limit": 0.70,
        "positive_cell_results": [
            {"cell": "SIDEWAYS:LOW", "net_pnl": 1.0, "source_execution_ids": source_execution_ids},
            {"cell": "UPTREND:LOW", "net_pnl": 1.0, "source_execution_ids": source_execution_ids},
        ],
        "source_execution_ids": source_execution_ids,
        "status": "PASSED",
        "passed": True,
        "reason": None,
        "diagnostics": {
            "max_symbol_share": 0.99,
            "max_interval_share": 0.99,
            "contributing_symbols": 1,
            "contributing_intervals": 1,
        },
    }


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
    symbol = "BTCEUR"
    symbol_contract = {
        "development": {
            "start": TICKET118_SOURCE_START.isoformat(),
            "end_exclusive": TICKET118_DEVELOPMENT_END.isoformat(),
        }
    }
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
        "selection_id": "selection-a",
        "development_interval_policy": "ticket16-production-strict-snapshot/v1",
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
                "symbol": "BTCEUR",
                "interval": "1m",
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
            "schema": "panel-regime-adverse-evidence/v3",
            "identity": {
                "execution_configuration_identity": trial.engine_configuration_identity,
                "development_dataset_identity": "derived-dataset-a",
            },
            "provenance": {"computed": True, "unverified_sections": []},
            "evidence_scope": {
                "classification": "development_rolling_test_evidence",
                "primary_path": "rolling_primary_test_folds",
                "training_contributes_to_economic_results": False,
                "holdout_exposed": False,
                "final_promotion_status": "NOT_EVALUATED",
            },
            "data_window_contracts": {symbol: symbol_contract},
            "rolling_test_attribution": {
                "schema": "ticket17-rolling-test-attribution/v1",
                "scope": "development_rolling_primary_test_folds",
                "primary_path": "rolling_primary",
                "fold_count": 4,
                "holdout_exposed": False,
                "training_contributes_to_economic_results": False,
                "coverage_schema": "ticket17-regime-day-coverage/v1",
                "source_execution_count": 4,
                "source_executions": [
                    {
                        "symbol": symbol,
                        "fold": fold,
                        "source_execution_id": f"source-execution-{ordinal}-{fold}",
                        "test_data_identity": f"test-data-{fold}",
                        "test_range_identity": f"test-range-{fold}",
                        "configuration_identity": f"configuration-{fold}",
                        "selected_configuration_identity": trial.configuration_identity,
                        "execution_configuration_identity": f"execution-config-{fold}",
                        "reset_proof": {
                            "reset_performed": True,
                            "state_empty_before_training": True,
                            "cross_fold_state_carried": False,
                        },
                        "test": {
                            "start": f"2024-0{fold}-01T00:00:00+00:00",
                            "end_exclusive": f"2024-0{fold + 1}-01T00:00:00+00:00",
                        },
                    }
                    for fold in range(1, 5)
                ],
            },
            "concentration": _concentration_summary(
                [f"source-execution-{ordinal}-{fold}" for fold in range(1, 5)]
            ),
        },
    }
    return {"ticket16": ticket16, "ticket17": ticket17}


def _development():
    return {
        "project_id": "project-a",
        "role": "strict_replay",
        "selection_id": "selection-a",
        "source_dataset_id": "archive-dataset-a",
        "symbol": "BTCEUR",
        "source_dataset_identity": "dataset-a",
        "source_range_identity": "range-a",
        "derived_dataset_identity": "derived-dataset-a",
        "derived_range_identity": "derived-range-a",
    }


def _bound_ticket17(job: ResearchSearchJob, ordinal: int):
    trial = job.trials[ordinal]
    source_start = TICKET118_SOURCE_START.isoformat()
    development_end = TICKET118_DEVELOPMENT_END.isoformat()
    source_end = TICKET118_SOURCE_END.isoformat()
    symbol = "BTCEUR"
    calendar_identity = "ticket17-calendar-a"
    archive_dataset_id = "archive-dataset-a"
    manifest_identity = "manifest-a"
    partition_identities = ["partition-a"]
    analysis_source_identity = content_identity(
        "panel-source-dataset/v1",
        {
            "symbol": symbol,
            "dataset_id": archive_dataset_id,
            "manifest_identity": manifest_identity,
            "partition_identities": partition_identities,
        },
    )
    analysis_source_range_identity = content_identity(
        "panel-source-range/v1",
        {
            "dataset_identity": analysis_source_identity,
            "source_interval": "1m",
            "start": TICKET118_SOURCE_START,
            "end": TICKET118_DEVELOPMENT_END,
        },
    )
    resampling_contract = {
        "source_interval": "1m",
        "target_interval": "1d",
        "algorithm": "ohlcv_utc_bucket_aggregation",
        "algorithm_version": "v1",
        "aggregation_boundary": "utc_day_start",
        "aggregation_timezone": "UTC",
        "window_start": source_start,
        "window_end": development_end,
        "source_window_end": source_end,
        "calendar_identity": calendar_identity,
    }
    analysis = {
        "schema": TICKET17_ANALYSIS_INPUT_CONTRACT_SCHEMA,
        "symbol": symbol,
        "source_dataset_id": archive_dataset_id,
        "source_manifest_identity": manifest_identity,
        "source_partition_identities": partition_identities,
        "source_dataset_identity": analysis_source_identity,
        "source_range_identity": analysis_source_range_identity,
        "resampled_series_dataset_identity": "daily-series-a",
        "resampled_series_range_identity": "daily-range-a",
        "resampled_series_sequence_identity": "daily-sequence-a",
        "source_interval": "1m",
        "target_interval": "1d",
        "algorithm": "ohlcv_utc_bucket_aggregation",
        "algorithm_version": "v1",
        "aggregation_boundary": "utc_day_start",
        "aggregation_timezone": "UTC",
        "resampling_contract_identity": content_identity(
            "panel-resampling-contract/v1", resampling_contract
        ),
        "resampling_contract": resampling_contract,
        "calendar_identity": calendar_identity,
    }
    symbol_contract = {
        "symbol": symbol,
        "source_origin_identity": archive_dataset_id,
        "interval": "1d",
        "derivation_policy": TICKET17_DEVELOPMENT_DERIVATION_POLICY,
        "source": {
            "start": source_start,
            "end_exclusive": source_end,
            "records_scope": "development_only",
        },
        "development": {
            "start": source_start,
            "end_exclusive": development_end,
            "dataset_identity": "daily-development-a",
            "range_identity": "daily-development-range-a",
        },
        "development_snapshot": {
            "start": source_start,
            "end_exclusive": development_end,
            "dataset_identity": "daily-series-a",
            "range_identity": "daily-range-a",
            "sequence_identity": "daily-sequence-a",
        },
        "source_dataset_identity": "daily-series-a",
        "source_range_identity": "daily-range-a",
        "source_sequence_identity": "daily-sequence-a",
        "analysis_input_contract": analysis,
    }
    ticket17 = {
        "job_status": "COMPLETED",
        "sealed": True,
        "data_window_contract": symbol_contract,
        "binding": {
            "project_id": job.project_id,
            "search_job_id": job.id,
            "trial_ordinal": ordinal,
            "search_family_identity": job.preview.family_identity,
            "candidate_configuration_identity": trial.configuration_identity,
            "engine_configuration_identity": trial.engine_configuration_identity,
            "selection_id": "selection-a",
            "source_dataset_id": archive_dataset_id,
            "source_dataset_identity": "dataset-a",
            "source_range_identity": "range-a",
            "symbol": symbol,
            "calendar_identity": calendar_identity,
            "producer_identity": PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
            "request_start": source_start,
            "request_end_exclusive": development_end,
            "analysis_interval": "1d",
            "analysis_input_contract": analysis,
            "data_window_contract": symbol_contract,
            "development_dataset_identity": "daily-development-a",
            "development_range_identity": "daily-development-range-a",
        },
        "artifact": {
            "schema": "panel-regime-adverse-evidence/v3",
            "identity": {
                "artifact_id": "sealed-panel-artifact-a",
                "execution_configuration_identity": "ticket17-execution-a",
                "development_dataset_identity": "daily-development-a",
            },
            "qualification_track": "symbol_specific",
            "qualification_policy_id": QUALIFICATION_POLICY_ID,
            "data_window_contracts": {symbol: symbol_contract},
            "evidence_scope": {
                "classification": "development_rolling_test_evidence",
                "primary_path": "rolling_primary_test_folds",
                "training_contributes_to_economic_results": False,
                "holdout_exposed": False,
                "final_promotion_status": "NOT_EVALUATED",
            },
            "rolling_test_attribution": {
                "schema": "ticket17-rolling-test-attribution/v1",
                "scope": "development_rolling_primary_test_folds",
                "primary_path": "rolling_primary",
                "fold_count": 4,
                "holdout_exposed": False,
                "training_contributes_to_economic_results": False,
                "coverage_schema": "ticket17-regime-day-coverage/v1",
                "source_execution_count": 4,
                "source_executions": [
                    {
                        "symbol": symbol,
                        "fold": fold,
                        "source_execution_id": f"source-execution:{ordinal}:{fold}",
                        "test_data_identity": f"test-data-{fold}",
                        "test_range_identity": f"test-range-{fold}",
                        "configuration_identity": f"configuration-{fold}",
                        "selected_configuration_identity": trial.configuration_identity,
                        "execution_configuration_identity": f"execution-config-{fold}",
                        "reset_proof": {
                            "reset_performed": True,
                            "state_empty_before_training": True,
                            "cross_fold_state_carried": False,
                        },
                        "test": {
                            "start": f"2024-0{fold}-01T00:00:00+00:00",
                            "end_exclusive": f"2024-0{fold + 1}-01T00:00:00+00:00",
                        },
                    }
                    for fold in range(1, 5)
                ],
            },
            "concentration": _concentration_summary(
                [f"source-execution:{ordinal}:{fold}" for fold in range(1, 5)]
            ),
            "methodology": {
                "candidate_configuration_identity": trial.configuration_identity,
                "development_search": {
                    "search_family_identity": job.preview.family_identity,
                    "candidate_configuration_identity": trial.configuration_identity,
                },
                "evidence_binding": {
                    "execution_configuration_identity": "ticket17-execution-a",
                    "development_dataset_identity": "daily-development-a",
                },
            },
            "provenance": {"computed": True, "unverified_sections": []},
        },
    }
    ticket16 = {
        "artifact_kind": "ticket16-standalone-development/v1",
        "development_dataset_identity": "derived-dataset-a",
        "development_range_identity": "derived-range-a",
        "evidence": {
            "data_window_contract": {
                "source": {
                    "start": source_start,
                    "end_exclusive": source_end,
                },
                "development": {
                    "start": source_start,
                    "end_exclusive": development_end,
                },
            }
        },
    }
    development = {
        **_development(),
        "selection_id": "selection-a",
        "source_dataset_id": archive_dataset_id,
        "symbol": symbol,
        "calendar_identity": calendar_identity,
        "project_request_boundaries": {
            "start": source_start,
            "end_exclusive": development_end,
        },
        "request_boundaries": {
            "source_start": source_start,
            "development_start": source_start,
            "development_end_exclusive": development_end,
            "source_end_exclusive": source_end,
        },
    }
    return ticket17, ticket16, development


def test_distinct_strict_and_daily_identities_can_pass_candidate_binding_policy(
    monkeypatch: pytest.MonkeyPatch,
):
    """Synthetic gates and economics prove policy eligibility only, not profitability."""
    import backend.research_candidate_decision as policy

    job = _job()
    t17_by_trial = {}
    t16_by_trial = {}
    development = None
    for trial in job.trials:
        t17_by_trial[trial.ordinal], t16_by_trial[trial.ordinal], development = (
            _bound_ticket17(job, trial.ordinal)
        )
    assert development is not None
    evidence = {
        trial.ordinal: {
            "ticket16": {
                **_evidence(job, trial.ordinal)["ticket16"],
                "selection_id": "selection-a",
                "development_interval_policy": "ticket16-production-strict-snapshot/v1",
                "evidence": {
                    **_evidence(job, trial.ordinal)["ticket16"]["evidence"],
                    "data_window_contract": {
                        **t16_by_trial[trial.ordinal]["evidence"]["data_window_contract"],
                        "symbol": "BTCEUR",
                        "interval": "1m",
                        "development": {
                            **t16_by_trial[trial.ordinal]["evidence"]["data_window_contract"]["development"],
                            "dataset_identity": "derived-dataset-a",
                            "range_identity": "derived-range-a",
                        },
                    },
                },
            },
            "ticket17": t17_by_trial[trial.ordinal],
        }
        for trial in job.trials
    }
    monkeypatch.setattr(policy, "_ticket16_gate_passes", lambda *_: (True, "synthetic pass"))
    monkeypatch.setattr(
        policy,
        "evaluate_search_family_dsr",
        lambda *_args, **_kwargs: {
            "blockers": [],
            "nonduplicated_trial_count": 2,
            "family_trial_count": 2,
            "eligible": True,
        },
    )
    monkeypatch.setattr(
        policy,
        "evaluate_gate_matrix",
        lambda _artifact, **_kwargs: [
            SimpleNamespace(
                name="synthetic_economic_gates",
                status="PASSED",
                reason="synthetic test fixture",
            )
        ],
    )
    monkeypatch.setattr(policy, "missing_ranking_metrics", lambda _trial: [])

    result = decide_search_candidates(job, evidence, development)

    assert result["decision_status"] == "ELIGIBLE", [
        candidate["reasons"] for candidate in result["rejected_candidates"]
    ]
    assert [candidate["ordinal"] for candidate in result["eligible_candidates"]]
    assert all(
        candidate["eligible"]
        for candidate in result["eligible_candidates"]
    )


@pytest.mark.parametrize(
    ("mutation", "expected_reason"),
    [
        ("wrong_symbol", "proposed symbol"),
        ("missing_contract", "versioned per-symbol analysis-input contract is missing"),
        ("changed_source", "selected archive dataset"),
        ("changed_calendar", "candidate calendar"),
        ("changed_configuration", "candidate_configuration_identity"),
        ("changed_trial", "trial_ordinal does not match"),
        ("changed_derivation", "resampling policy identity"),
        ("stale_schema", "contract version is stale"),
        ("stale_producer", "producer"),
        ("legacy_artifact_schema", "sealed panel-regime-adverse artifact"),
        (
            "legacy_35_concentration_schema",
            "superseded 35% symbol/month concentration policy",
        ),
        ("wrong_concentration_identity", "concentration gate identity"),
        ("missing_rolling_attribution", "rolling-test attribution"),
        ("missing_rolling_scope", "rolling-test attribution"),
        ("wrong_rolling_scope", "rolling-test attribution"),
        ("incomplete_source_executions", "rolling-test attribution"),
        ("duplicate_source_execution_fold", "rolling-test attribution"),
        ("holdout_exposed", "rolling-test attribution"),
    ],
)
def test_ticket17_binding_negative_controls_fail_closed(
    mutation: str, expected_reason: str
):
    job = _job()
    trial = job.trials[0]
    ticket17, ticket16, development = _bound_ticket17(job, trial.ordinal)
    if mutation == "wrong_symbol":
        proposed_symbol = "ETHEUR"
    else:
        proposed_symbol = "BTCEUR"
        if mutation == "missing_contract":
            ticket17["binding"].pop("analysis_input_contract")
        elif mutation == "changed_source":
            ticket17["binding"]["analysis_input_contract"][
                "source_dataset_id"
            ] = "other-archive"
        elif mutation == "changed_calendar":
            ticket17["binding"]["calendar_identity"] = "other-calendar"
        elif mutation == "changed_configuration":
            ticket17["binding"]["candidate_configuration_identity"] = "other-config"
        elif mutation == "changed_trial":
            ticket17["binding"]["trial_ordinal"] = 9
        elif mutation == "changed_derivation":
            ticket17["binding"]["analysis_input_contract"][
                "resampling_contract"
            ]["algorithm"] = "other-resampling-algorithm"
        elif mutation == "stale_schema":
            ticket17["binding"]["analysis_input_contract"]["schema"] = "ticket17-analysis-input/v0"
        elif mutation == "stale_producer":
            ticket17["binding"]["producer_identity"] = "gridlab/ticket-59/development-only-panel-robustness-job/v8"
        elif mutation == "legacy_artifact_schema":
            ticket17["artifact"]["schema"] = "panel-regime-adverse-evidence/v1"
        elif mutation == "legacy_35_concentration_schema":
            ticket17["artifact"]["schema"] = "panel-regime-adverse-evidence/v2"
        elif mutation == "wrong_concentration_identity":
            ticket17["artifact"]["concentration"]["gate_id"] = (
                "ticket17-symbol-month-share-35/v1"
            )
        elif mutation == "missing_rolling_attribution":
            ticket17["artifact"].pop("rolling_test_attribution")
        elif mutation == "missing_rolling_scope":
            ticket17["artifact"]["rolling_test_attribution"].pop("scope")
        elif mutation == "wrong_rolling_scope":
            ticket17["artifact"]["rolling_test_attribution"]["scope"] = "holdout"
        elif mutation == "incomplete_source_executions":
            ticket17["artifact"]["rolling_test_attribution"]["source_executions"].pop()
        elif mutation == "duplicate_source_execution_fold":
            executions = ticket17["artifact"]["rolling_test_attribution"]["source_executions"]
            executions[-1]["fold"] = executions[0]["fold"]
        elif mutation == "holdout_exposed":
            ticket17["artifact"]["rolling_test_attribution"]["holdout_exposed"] = True

    reasons = _ticket17_reasons(
        ticket17,
        job=job,
        trial=trial,
        development=development,
        ticket16=ticket16,
        symbol=proposed_symbol,
        calendar_identity=development["calendar_identity"],
    )
    assert any(expected_reason in reason for reason in reasons), reasons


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
