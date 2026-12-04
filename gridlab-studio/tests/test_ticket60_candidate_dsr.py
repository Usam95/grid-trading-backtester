from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from backend.research_candidate_dsr import (
    daily_dsr_inputs,
    deflated_sharpe_daily,
    evaluate_search_family_dsr,
)
from backend.research_performance_exposure import (
    PerformanceInspection,
    build_performance_exposure_ledger,
    PerformanceInventoryCoverage,
    REQUIRED_INVENTORY_SOURCES,
)
from backend.research_performance_exposure_registry import PerformanceExposureRegistry
from backend.schemas import ResearchSearchJob


def _job(*, extra_inspected_candidate: bool = False) -> ResearchSearchJob:
    now = datetime.now(timezone.utc)
    trials = [
        {
            "ordinal": 0,
            "configuration_identity": "config-a",
            "status": "COMPLETED",
            "execution_state": "executed",
            "result_summary": {"engine": {"metrics": {"total_return": 0.1}}},
        },
        {
            "ordinal": 1,
            "configuration_identity": "config-b",
            "status": "COMPLETED",
            "execution_state": "reused",
            "result_id": "result-b",
        },
        {
            "ordinal": 2,
            "configuration_identity": "config-b",
            "status": "DUPLICATE",
            "execution_state": "duplicate",
        },
        {
            "ordinal": 3,
            "configuration_identity": "config-c",
            "status": "REJECTED",
            "execution_state": "rejected",
        },
    ]
    if extra_inspected_candidate:
        trials.append({
            "ordinal": 4,
            "configuration_identity": "config-d",
            "status": "COMPLETED",
            "execution_state": "executed",
            "artifact_id": "artifact-d",
        })
    return ResearchSearchJob.model_validate({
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
            "raw_combination_count": 4,
            "evaluated_trial_budget": len(trials),
            "generated_trial_count": len(trials),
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
        "trials": trials,
        "planned_trials": len(trials),
        "completed_trials": sum(t["status"] == "COMPLETED" for t in trials),
    })


def _ticket16() -> dict:
    return {
        "artifact_kind": "ticket16-standalone-development/v1",
        "data_role": "development",
        "evidence": {
            "folds": [
                {"results": {"flow_adjusted_return": "0.01"}}
                for _ in range(8)
            ]
        },
    }


def _v2_calendar() -> dict:
    return {
        "schema": "development-holdout-calendar/v2",
        "policy": "calendar-slice-from-walk-forward-fold-geometry/v2",
        "geometry": {
            "training_months": 22,
            "rolling_folds": 4,
            "test_months": 3,
            "development_months": 34,
            "holdout_months": 10,
            "source_months": 44,
        },
    }


def test_dsr_fails_closed_and_counts_unique_inspected_trials_from_full_ledger() -> None:
    result = evaluate_search_family_dsr(
        _job(), candidate_ordinal=0, ticket16_artifact=_ticket16()
    )

    assert result["status"] == "NOT_EVALUATED"
    assert result["eligible"] is False
    assert result["family_trial_count"] == 4
    # config-b's duplicate row and structurally rejected config-c are not
    # independent inspected economic results.
    assert result["nonduplicated_trial_count"] == 2
    assert result["dsr_probability"] is None
    assert any("calendar is stale" in reason for reason in result["blockers"])
    assert any("cross-research performance-selection exposure" in reason for reason in result["blockers"])


def test_an_additional_inspected_configuration_changes_family_exposure() -> None:
    small = evaluate_search_family_dsr(
        _job(), candidate_ordinal=0, ticket16_artifact=_ticket16()
    )
    large = evaluate_search_family_dsr(
        _job(extra_inspected_candidate=True),
        candidate_ordinal=0,
        ticket16_artifact=_ticket16(),
    )

    assert small["nonduplicated_trial_count"] == 2
    assert large["nonduplicated_trial_count"] == 3
    # A numerical DSR delta cannot be reported from quarterly-only fixtures.
    assert small["dsr_probability"] is large["dsr_probability"] is None


def test_incomplete_cross_research_snapshot_adds_known_inspections_but_cannot_authorize_dsr() -> None:
    ledger = build_performance_exposure_ledger([
        PerformanceInspection(
            inspection_id=f"older-search-{letter}",
            configuration_identity=f"config-{letter}",
            research_job_id="older-search",
            result_identity=f"older-result-{letter}",
            state="inspected",
            source_identities=(f"source-dataset-{letter}",),
        )
        for letter in "ac"
    ])

    result = evaluate_search_family_dsr(
        _job(), candidate_ordinal=0, ticket16_artifact=_ticket16(),
        exposure_ledger=ledger,
    )

    assert result["search_inspected_trial_count"] == 2
    assert result["nonduplicated_trial_count"] == 3
    assert result["exposure_snapshot_identity"] == ledger.snapshot_identity
    assert result["eligible"] is False
    assert result["dsr_probability"] is None
    assert any("cross-research" in reason for reason in result["blockers"])


def test_incomplete_ledger_cannot_be_used() -> None:
    job = _job()
    job.planned_trials += 1

    try:
        evaluate_search_family_dsr(
            job, candidate_ordinal=0, ticket16_artifact=_ticket16()
        )
    except ValueError as exc:
        assert "ledger does not match" in str(exc)
    else:
        raise AssertionError("incomplete Search ledger must fail closed")


def test_daily_dsr_path_reconciles_every_fold_and_rejects_duplicate_days() -> None:
    start = datetime(2023, 4, 1, tzinfo=timezone.utc)
    folds = []
    for fold in range(4):
        month_index = start.year * 12 + start.month - 1 + fold * 3
        fold_start = datetime(month_index // 12, month_index % 12 + 1, 1, tzinfo=timezone.utc)
        end_index = month_index + 3
        fold_end = datetime(end_index // 12, end_index % 12 + 1, 1, tzinfo=timezone.utc)
        day_count = (fold_end - fold_start).days
        daily = [{
            "date": (fold_start + timedelta(days=day)).date().isoformat(),
            "return": "0.001",
        } for day in range(day_count)]
        folds.append({
            "path": "rolling_primary",
            "test": {
                "start": fold_start.isoformat(),
                "end_exclusive": fold_end.isoformat(),
            },
            "results": {
                "daily_flow_adjusted_returns": daily,
                "flow_adjusted_return": str(day_count * 0.001),
            },
        })
    artifact = {"evidence": {"data_window_contract": _v2_calendar(), "folds": folds}}
    assert daily_dsr_inputs(artifact) == pytest.approx(
        [0.001] * sum(len(fold["results"]["daily_flow_adjusted_returns"]) for fold in folds)
    )
    folds[1]["results"]["daily_flow_adjusted_returns"][0]["date"] = folds[0]["results"]["daily_flow_adjusted_returns"][-1]["date"]
    with pytest.raises(ValueError, match="duplicate or missing dates"):
        daily_dsr_inputs(artifact)


def test_daily_dsr_rejects_v1_or_stale_calendar_evidence() -> None:
    artifact = {
        "artifact_kind": "ticket16-standalone-development/v1",
        "evidence": {"folds": []},
    }
    with pytest.raises(ValueError, match="calendar is stale"):
        daily_dsr_inputs(artifact)


def test_daily_dsr_rejects_stale_48_12_geometry() -> None:
    stale = _v2_calendar()
    stale["geometry"] = {
        "training_months": 24,
        "rolling_folds": 8,
        "test_months": 3,
        "development_months": 48,
        "holdout_months": 12,
        "source_months": 60,
    }
    with pytest.raises(ValueError, match="calendar is stale"):
        daily_dsr_inputs({"evidence": {"data_window_contract": stale, "folds": []}})


def test_daily_dsr_rejects_truncated_fold_returns() -> None:
    start = datetime(2023, 4, 1, tzinfo=timezone.utc)
    folds = []
    for index in range(4):
        month_index = start.year * 12 + start.month - 1 + index * 3
        fold_start = datetime(month_index // 12, month_index % 12 + 1, 1, tzinfo=timezone.utc)
        end_index = month_index + 3
        fold_end = datetime(end_index // 12, end_index % 12 + 1, 1, tzinfo=timezone.utc)
        days = (fold_end - fold_start).days - (1 if index == 0 else 0)
        daily = [{
            "date": (fold_start + timedelta(days=day)).date().isoformat(),
            "return": "0.001",
        } for day in range(days)]
        folds.append({
            "path": "rolling_primary",
            "test": {"start": fold_start.isoformat(), "end_exclusive": fold_end.isoformat()},
            "results": {
                "daily_flow_adjusted_returns": daily,
                "flow_adjusted_return": str(len(daily) * 0.001),
            },
        })
    artifact = {
        "evidence": {
            "data_window_contract": _v2_calendar(),
            "folds": folds,
        }
    }
    with pytest.raises(ValueError, match="full three-month test fold"):
        daily_dsr_inputs(artifact)


def test_more_trials_and_positive_serial_dependence_reduce_dsr() -> None:
    clustered = ([0.02] * 5 + [-0.01] * 5) * 10
    alternating = ([0.02, -0.01] * 5) * 10
    one = deflated_sharpe_daily(clustered, 1)
    many = deflated_sharpe_daily(clustered, 50)
    independent = deflated_sharpe_daily(alternating, 50)
    assert one["probability"] > many["probability"]
    assert many["serial_variance_inflation"] > 1
    assert independent["serial_variance_inflation"] == 1
    assert many["probability"] < independent["probability"]
    assert many["annualization_days"] == 365
    assert many["benchmark_daily_sharpe"] > 0


def test_zero_mean_single_trial_has_half_probability() -> None:
    balanced = [-0.01, 0.01] * 50
    result = deflated_sharpe_daily(balanced, 1)
    assert result["daily_mean"] == 0
    assert result["benchmark_daily_sharpe"] == 0
    assert result["probability"] == pytest.approx(0.5)
    assert deflated_sharpe_daily(balanced, 20)["probability"] < 0.5


def _daily_artifact(mean: float) -> dict:
    start = datetime(2023, 4, 1, tzinfo=timezone.utc)
    folds = []
    for fold in range(4):
        month_index = start.year * 12 + start.month - 1 + fold * 3
        fold_start = datetime(month_index // 12, month_index % 12 + 1, 1, tzinfo=timezone.utc)
        end_index = month_index + 3
        fold_end = datetime(end_index // 12, end_index % 12 + 1, 1, tzinfo=timezone.utc)
        days = (fold_end - fold_start).days
        daily = [{
            "date": (fold_start + timedelta(days=day)).date().isoformat(),
            "return": str(mean + (0.001 if day % 2 else -0.001)),
        } for day in range(days)]
        folds.append({
            "path": "rolling_primary",
            "test": {"start": fold_start.isoformat(), "end_exclusive": fold_end.isoformat()},
            "results": {
                "daily_flow_adjusted_returns": daily,
                "flow_adjusted_return": str(sum(float(row["return"]) for row in daily)),
            },
        })
    return {"evidence": {"data_window_contract": _v2_calendar(), "folds": folds}}


def _complete_exposure(job: ResearchSearchJob):
    connection = sqlite3.connect(":memory:")
    registry = PerformanceExposureRegistry(connection)
    ids = ["a", "b", "c"]
    records = [PerformanceInspection(
        inspection_id=inspection_id,
        configuration_identity=f"outside-{index}",
        research_job_id=f"historic-job-{index}", result_identity=f"result-{index}",
        state="inspected", source_identities=(f"dataset-{index}",),
    ) for index, inspection_id in enumerate(ids)]
    sources = tuple((name, f"{name}-inventory-sha") for name in sorted(REQUIRED_INVENTORY_SOURCES))
    return registry.record_inventory(
        scope_identity="project-a/all-performance/v1",
        coverage=PerformanceInventoryCoverage("cross-research-inventory/v1", sources),
        expected_inspection_ids=ids, records=records,
    )


def test_complete_verified_inventory_enables_dsr_and_applies_probability_threshold() -> None:
    job = _job()
    exposure = _complete_exposure(job)
    assert exposure.is_usable_for_complete_dsr

    high = evaluate_search_family_dsr(
        job, candidate_ordinal=0, ticket16_artifact=_daily_artifact(0.01), exposure_ledger=exposure,
    )
    low = evaluate_search_family_dsr(
        job, candidate_ordinal=0, ticket16_artifact=_daily_artifact(0.0), exposure_ledger=exposure,
    )
    assert high["status"] == "EVALUATED"
    assert high["dsr_probability"] >= high["threshold"]
    assert high["eligible"] is True
    assert low["status"] == "EVALUATED"
    assert low["dsr_probability"] < low["threshold"]
    assert low["eligible"] is False
