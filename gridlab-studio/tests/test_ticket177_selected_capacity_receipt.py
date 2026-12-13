"""Ticket 177 selected-only capacity receipt admission contracts."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.research_capacity import (
    TICKET118_DEVELOPMENT_CALENDAR_IDENTITY,
    capacity_admission_for_plan,
    load_selected_capacity_receipt,
    selected_configuration_capacity_scope,
    selected_capacity_receipt_identity,
    ticket118_development_range,
    validate_selected_capacity_receipt,
)
from backend.schemas import ResearchCapacityCalibration
from backend.research_search_service import _process_pool_kwargs
from backend.research_search_parallel import BoundedProcessPool


def _scope() -> dict:
    return {
        "execution_mode": "selected_configuration",
        "trial_count": 1,
        "strict_replay": True,
        "data_scope": "verified_development_only",
        "adaptive_execution": False,
        "diagnostic_mode": False,
        "automatic_retries": 0,
        "max_workers": 1,
        "dataset_identity": "dataset-sha256:fixture",
        "range_identity": "range-sha256:fixture",
        "benchmark_artifact_ids": ["benchmark-artifact:fixture"],
        "requested_start": "2025-01-01T00:00:00+00:00",
        "requested_end_exclusive": "2025-01-02T00:00:00+00:00",
        "development_calendar_identity": TICKET118_DEVELOPMENT_CALENDAR_IDENTITY,
        "planned_engine_configuration_identity": "planned-config:fixture",
        "effective_configuration_identity": "effective-config:fixture",
        "execution_policy_identity": "policy:fixture",
        "engine_identity": "engine:fixture",
        "range_length_bars": 1_440,
        "source_revision": "revision:fixture",
        "source_implementation_identity": "capacity-implementation:fixture",
        "dependency_identity": "dependencies:fixture",
        "workstation_identity": "workstation:fixture",
        "scope_identity": "scope:fixture",
    }


def _receipt(scope: dict | None = None) -> dict:
    scope = scope or _scope()
    caps = {
        "trial_count": 1,
        "range_length_bars": 1_440,
        "max_elapsed_seconds": 60,
        "max_retries": 0,
        "max_workers": 1,
        "max_coordinator_cpu_seconds": 30,
        "max_coordinator_peak_rss_bytes": 100_000_000,
        "max_worker_cpu_seconds": 30,
        "max_worker_peak_rss_bytes": 100_000_000,
        "max_process_tree_peak_rss_bytes": 200_000_000,
        "max_staging_peak_bytes": 1_000_000,
        "max_durable_write_bytes": 2_000_000,
    }
    observed = {
        "trial_count": 1,
        "range_length_bars": 1_440,
        "elapsed_seconds": 12.5,
        "retry_count": 0,
        "workers_used": 1,
        "coordinator_cpu_seconds": 10,
        "coordinator_peak_rss_bytes": 50_000_000,
        "worker_cpu_seconds": 10,
        "worker_peak_rss_bytes": 50_000_000,
        "process_tree_peak_rss_bytes": 100_000_000,
        "staging_peak_bytes": 100_000,
        "durable_write_bytes": 200_000,
    }
    payload = {
        "schema_version": "selected-search-capacity-receipt/v1",
        "scope": scope,
        "qualification_status": "QUALIFIED",
        "measured_at": "2026-03-01T12:00:00Z",
        "approval": {
            "status": "APPROVED",
            "approved_at": "2026-03-01T11:00:00Z",
            "scope_identity": scope["scope_identity"],
            "caps_identity": "",
        },
        "caps": caps,
        "observed": observed,
        "result_integrity": {
            "job_status": "COMPLETED",
            "trial_status": "COMPLETED",
            "completed_trial_count": 1,
            "run_identity": "run:fixture",
            "trial_identity": "trial:fixture",
            "artifact_id": "artifact:fixture",
            "manifest_digest": "sha256:fixture",
            "run_artifact_verified": True,
            "manifest_verified": True,
            "digest_verified": True,
        },
    }
    from backend.research_capacity import content_identity

    payload["approval"]["caps_identity"] = content_identity(
        "selected-search-capacity-caps/v1", caps
    )
    payload["receipt_identity"] = selected_capacity_receipt_identity(payload)
    return payload


def _unqualified_calibration() -> ResearchCapacityCalibration:
    return ResearchCapacityCalibration(workload_version="v1", status="UNQUALIFIED")


def test_ticket118_selected_capacity_window_is_half_open_and_development_only() -> None:
    utc = timezone.utc
    assert ticket118_development_range(
        datetime(2023, 4, 1, tzinfo=utc), datetime(2026, 2, 1, tzinfo=utc)
    ) is not None
    assert ticket118_development_range(
        datetime(2026, 2, 1, tzinfo=utc), datetime(2026, 3, 1, tzinfo=utc)
    ) is None
    assert ticket118_development_range(
        datetime(2025, 1, 1, tzinfo=utc), datetime(2025, 1, 2, 0, 0, 30, tzinfo=utc)
    ) is None


def test_selected_scope_binds_stable_inputs_and_requires_provenance_revision(monkeypatch) -> None:
    import backend.research_capacity as capacity

    monkeypatch.setattr(capacity, "_current_source_revision", lambda: "head:fixture")
    monkeypatch.setattr(capacity, "capacity_implementation_identity", lambda: "implementation:fixture")
    monkeypatch.setattr(capacity, "dependency_identity", lambda: "dependencies:fixture")
    monkeypatch.setattr(capacity, "workstation_identity", lambda: "workstation:fixture")
    args = {
        "dataset_identity": "dataset:fixture",
        "range_identity": "range:fixture",
        "benchmark_artifact_ids": ["b-artifact", "a-artifact"],
        "requested_start": datetime(2025, 1, 1, tzinfo=timezone.utc),
        "requested_end": datetime(2025, 1, 2, tzinfo=timezone.utc),
        "planned_engine_configuration_identity": "planned:fixture",
        "effective_configuration_identity": "effective:fixture",
        "execution_policy_identity": "policy:fixture",
        "engine_identity": "engine:fixture",
        "range_length_bars": 1_440,
    }
    absent_revision = selected_configuration_capacity_scope(**args)
    assert absent_revision["source_revision"] == ""
    assert absent_revision["benchmark_artifact_ids"] == ["a-artifact", "b-artifact"]
    present_revision = selected_configuration_capacity_scope(
        **args, source_revision="head:fixture"
    )
    assert present_revision["source_revision"] == "head:fixture"


def test_selected_receipt_requires_exact_approved_and_measured_scope() -> None:
    scope = _scope()
    receipt = _receipt(scope)
    result = validate_selected_capacity_receipt(receipt, scope)
    assert result["admitted"] is True

    wrong_scope = dict(scope, dataset_identity="dataset-sha256:other")
    denied = validate_selected_capacity_receipt(receipt, wrong_scope)
    assert denied["admitted"] is False
    assert any("scope does not match" in reason for reason in denied["reasons"])


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p["approval"].update(approved_at="not-a-date"), "approval timestamp"),
        (lambda p: p.update(measured_at="2026-03-01T12:00:00"), "measurement timestamp"),
        (lambda p: p["observed"].update(elapsed_seconds=True), "observation elapsed_seconds is invalid"),
        (lambda p: p["caps"].update(max_worker_cpu_seconds=10**10000), "cap max_worker_cpu_seconds is invalid"),
        (lambda p: p["approval"].update(approved_at="2026-03-01T12:00:00Z"), "approval must precede measurement"),
    ],
)
def test_selected_receipt_rejects_bad_times_and_unbounded_numeric_values(mutate, message) -> None:
    scope = _scope()
    receipt = _receipt(scope)
    mutate(receipt)
    result = validate_selected_capacity_receipt(receipt, scope)
    assert result["admitted"] is False
    assert any(message in reason for reason in result["reasons"])


def test_receipt_is_required_only_for_selected_fallback_and_admits_exact_plan() -> None:
    scope = _scope()
    receipt = validate_selected_capacity_receipt(_receipt(scope), scope)
    admitted = capacity_admission_for_plan(
        execution_mode="selected_configuration",
        available_bars=1_440,
        requested_trial_count=1,
        replayable_trial_count=1,
        projected_canonical_trial_count=1,
        raw_combination_count=1,
        finalist_count=0,
        storage_estimate_bytes=200_000,
        calibration=_unqualified_calibration(),
        selected_capacity_receipt=receipt,
    )
    assert admitted["admitted"] is True
    assert admitted["qualification_scope"] == "exact_selected_configuration_only"

    denied = capacity_admission_for_plan(
        execution_mode="selected_configuration",
        available_bars=1_441,
        requested_trial_count=1,
        replayable_trial_count=1,
        projected_canonical_trial_count=1,
        raw_combination_count=1,
        finalist_count=0,
        storage_estimate_bytes=200_000,
        calibration=_unqualified_calibration(),
        selected_capacity_receipt=receipt,
    )
    assert denied["admitted"] is False


@pytest.mark.parametrize(("bars", "codes"), [
    (525_601, ["range_too_long", "capacity_unqualified"]),
    (1_440, ["capacity_unqualified"]),
])
def test_preview_preserves_independent_capacity_blockers(bars, codes) -> None:
    boundary = capacity_admission_for_plan(
        execution_mode="selected_configuration",
        available_bars=bars,
        requested_trial_count=1,
        replayable_trial_count=1,
        projected_canonical_trial_count=1,
        raw_combination_count=1,
        finalist_count=0,
        storage_estimate_bytes=20_000,
        calibration=_unqualified_calibration(),
    )
    assert not boundary["admitted"]
    assert [issue["code"] for issue in boundary["issues"]] == codes
    if "range_too_long" in codes:
        assert boundary["issues"][0]["actual_bars"] == bars
        assert boundary["issues"][0]["limit_bars"] == 525_600


def test_selected_receipt_execution_disables_pool_retries_and_extra_workers() -> None:
    kwargs = _process_pool_kwargs(selected_receipt=True, diagnostic_mode=False)
    assert kwargs == {"max_retries": 0}
    pool = BoundedProcessPool(1, **kwargs)
    try:
        assert pool.worker_count == 1
        assert pool.max_retries == 0
    finally:
        pool.close()
    assert _process_pool_kwargs(
        selected_receipt=False, diagnostic_mode=False
    ) == {}


def test_selected_receipt_loader_bounds_bytes_before_json_decode(tmp_path, monkeypatch) -> None:
    import backend.research_capacity as capacity

    path = tmp_path / "oversized.json"
    path.write_bytes(b"x" * 20)
    monkeypatch.setattr(capacity, "MAX_SELECTED_CAPACITY_RECEIPT_BYTES", 8)
    result = load_selected_capacity_receipt(_scope(), path)
    assert result["admitted"] is False
    assert any("exceeds the local size limit" in reason for reason in result["reasons"])
