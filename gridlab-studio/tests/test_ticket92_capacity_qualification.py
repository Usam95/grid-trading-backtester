"""Ticket 92: enforce the measured capacity boundary before execution."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from backend.research_capacity import (
    CAPACITY_WORKLOAD_VERSION,
    JOB_METADATA_BUDGET_BYTES,
    capacity_admission_for_plan,
    capacity_implementation_identity,
    load_capacity_calibration,
    _source_revision_is_compatible,
)
from backend.schemas import ResearchCapacityCalibration
from backend.research_search import build_search_plan
from backend.schemas import ResearchSearchDomain, ResearchSearchRequest
from backend.studio_runs import SEARCH_STATUS_TRIAL_PREVIEW_LIMIT, SqliteStudioRunStore

from test_ticket64_research_job_lifecycle import _job
from test_ticket56_parameter_search import _inputs


def _bounded_calibration() -> ResearchCapacityCalibration:
    return ResearchCapacityCalibration(
        workload_version=CAPACITY_WORKLOAD_VERSION,
        status="BOUNDED",
        workstation_identity="ticket92-workstation",
        source_revision="ticket92-source",
        report_identity="ticket92-report",
        eta_confidence="medium",
    )


def test_bounded_canonical_search_is_admitted_inside_measured_envelope() -> None:
    decision = capacity_admission_for_plan(
        execution_mode="parameter_search",
        available_bars=129_600,
        requested_trial_count=32,
        replayable_trial_count=32,
        projected_canonical_trial_count=40,
        raw_combination_count=10_000,
        finalist_count=8,
        storage_estimate_bytes=32 * 129_600 * 256,
        calibration=_bounded_calibration(),
    )

    assert decision["admitted"] is True
    assert decision["status"] == "BOUNDED"
    assert decision["workload_class"] == "compact-staged-family"
    assert decision["concurrency"] == 1
    assert decision["expected_artifact_size_bytes"] > 0


def test_full_10000_trial_canonical_replay_is_rejected_before_execution() -> None:
    decision = capacity_admission_for_plan(
        execution_mode="parameter_search",
        available_bars=129_600,
        requested_trial_count=10_000,
        replayable_trial_count=10_000,
        projected_canonical_trial_count=10_000,
        raw_combination_count=10_000,
        finalist_count=8,
        storage_estimate_bytes=10_000 * 129_600 * 256,
        calibration=_bounded_calibration(),
    )

    assert decision["admitted"] is False
    assert decision["status"] == "UNQUALIFIED"
    assert decision["workload_class"] == "full-canonical-10000-trial-replay"
    assert any("UNQUALIFIED" in reason for reason in decision["reasons"])


def test_stage_expansion_cannot_exceed_canonical_replay_bound() -> None:
    decision = capacity_admission_for_plan(
        execution_mode="parameter_search",
        available_bars=90 * 1_440,
        requested_trial_count=512,
        replayable_trial_count=512,
        projected_canonical_trial_count=724,
        raw_combination_count=512,
        finalist_count=8,
        storage_estimate_bytes=1,
        calibration=_bounded_calibration(),
    )

    assert decision["admitted"] is False
    assert decision["status"] == "UNQUALIFIED"
    assert any("stage expansion" in reason for reason in decision["reasons"])


def test_capacity_scope_identity_is_required_even_when_source_revision_matches() -> None:
    payload = {
        "environment": {
            "capacity_implementation_identity": "sha256:changed",
        }
    }

    assert _source_revision_is_compatible("HEAD", payload) is False


def test_plan_rejects_a_search_range_outside_the_capacity_envelope() -> None:
    project, selection, configuration, benchmark = _inputs()
    long_selection = selection.model_copy(
        update={
            "requested_end": selection.requested_start + timedelta(minutes=129_601),
            "range_identity": "ticket92-range-over-bound",
        }
    )
    request = ResearchSearchRequest(
        expected_revision=project.revision,
        execution_mode="parameter_search",
        domains=[ResearchSearchDomain(path="grid.levels", values=[8, 12, 16, 20])],
        trial_budget=4,
        seed=92,
    )

    preview, _trials = build_search_plan(
        project, long_selection, configuration, benchmark, request
    )

    assert preview.valid is False
    assert any("capacity boundary rejected" in error for error in preview.errors)


def test_operator_status_strips_detail_and_stays_under_metadata_budget(
    tmp_path: Path,
) -> None:
    database, seeded = _job(tmp_path)
    trials = [
        seeded.trials[0].model_copy(
            update={
                "ordinal": ordinal,
                "configuration_identity": f"ticket92-config-{ordinal}",
                "status": "COMPLETED",
                "execution_state": "executed",
                "compact_outcome": {"large": "x" * 10_000},
                "result_summary": {"large": "y" * 10_000},
                "diagnostics": {"phase": "z" * 10_000},
            }
        )
        for ordinal in range(32)
    ]
    job = seeded.model_copy(
        update={
            "trials": trials,
            "planned_trials": 32,
            "attempted_trials": 32,
            "completed_trials": 32,
            "status": "COMPLETED",
            "phase": "SEALED",
            "progress": 100,
        }
    )
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(job)
        status = store.get_research_search_job_operator_status(job.id)
        detail = store.get_research_search_trial(job.id, 31)

    assert status is not None
    assert len(status.trials) == SEARCH_STATUS_TRIAL_PREVIEW_LIMIT == 4
    assert len(status.model_dump_json()) < JOB_METADATA_BUDGET_BYTES
    assert all(not trial.compact_outcome for trial in status.trials)
    assert all(not trial.result_summary and not trial.diagnostics for trial in status.trials)
    assert detail is not None
    assert detail.result_summary["large"] == "y" * 10_000


def test_capacity_report_is_source_scoped_and_not_portable_to_other_code() -> None:
    calibration = load_capacity_calibration()

    assert capacity_implementation_identity() is not None
    assert calibration.status == "BOUNDED"
    assert calibration.report_identity is not None
    assert calibration.workstation_identity is not None
