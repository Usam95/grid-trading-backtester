"""Ticket 79: versioned capacity declaration and reviewed-plan calibration."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from backend.app import app
from backend.research_capacity import (
    CAPACITY_CALIBRATION_SCHEMA_VERSION,
    CAPACITY_WORKLOAD_VERSION,
    HEARTBEAT_BUDGET_MILLISECONDS,
    JOB_METADATA_BUDGET_BYTES,
    REPRESENTATIVE_BAR_COUNTS,
    REPRESENTATIVE_TRIAL_COUNTS,
    STAGED_TRIAL_COUNT,
    capacity_implementation_identity,
    capacity_calibration_for_plan,
    capacity_report_identity,
    declared_capacity_workloads,
    dependency_identity,
    load_capacity_calibration,
    workstation_identity,
)
from test_ticket56_parameter_search import _persisted_client


def _report(path: Path, *, workstation: str | None = None) -> None:
    root = Path(__file__).resolve().parents[2]
    payload = json.loads(
        (root / "analysis-reports/research-capacity-qualification.json").read_text(
            encoding="utf-8"
        )
    )
    source_revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()
    payload["workstation_identity"] = workstation or workstation_identity()
    payload["environment"].update(
        {
            "identity": payload["workstation_identity"],
            "capacity_implementation_identity": capacity_implementation_identity(),
            "capacity_scope_status": "measured-working-tree",
            "dependency_identity": dependency_identity(),
            "source_revision": source_revision,
            "git_status": "dirty",
            "git_dirty_at_start": True,
        }
    )
    for limit in payload["limits"]:
        limit.update(
            {
                "status": "PROVEN",
                "observed": limit.get("observed") or 0.0,
                "samples": max(1, int(limit.get("samples") or 0)),
                "median": limit.get("median") or 0.0,
                "spread": limit.get("spread") or 0.0,
            }
        )
    payload["calibration"].update(
        {
            "schema_version": CAPACITY_CALIBRATION_SCHEMA_VERSION,
            "workload_version": CAPACITY_WORKLOAD_VERSION,
            "report_identity": capacity_report_identity(payload),
            "workstation_identity": payload["workstation_identity"],
            "source_revision": source_revision,
            "status": "QUALIFIED",
            "eta_confidence": "high",
            "eta_model": {
                "warm_replay_seconds_per_bar": 0.0001,
                "trial_throughput_per_second": 2.0,
                "qualified_workers": 2.0,
            },
            "limits": payload["limits"],
            "warnings": payload["warnings"],
        }
    )
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_capacity_declaration_is_versioned_and_complete() -> None:
    declaration = declared_capacity_workloads()

    assert declaration["version"] == CAPACITY_WORKLOAD_VERSION
    assert tuple(map(int, declaration["bar_workloads"])) == REPRESENTATIVE_BAR_COUNTS
    assert tuple(map(int, declaration["trial_workloads"])) == REPRESENTATIVE_TRIAL_COUNTS
    assert declaration["staged_workload"]["declared_trials"] == STAGED_TRIAL_COUNT
    assert declaration["budgets"]["heartbeat_milliseconds"] == HEARTBEAT_BUDGET_MILLISECONDS
    assert declaration["budgets"]["job_metadata_bytes"] == JOB_METADATA_BUDGET_BYTES


def test_missing_capacity_report_is_explicitly_unqualified(tmp_path: Path) -> None:
    calibration = load_capacity_calibration(tmp_path / "missing.json")

    assert calibration.status == "UNQUALIFIED"
    assert calibration.eta_confidence == "not_available"
    assert calibration.warnings


def test_capacity_calibration_projects_conservative_eta(tmp_path: Path) -> None:
    report = tmp_path / "capacity.json"
    _report(report)

    calibration = capacity_calibration_for_plan(
        available_bars=4_000,
        trial_count=32,
        path=report,
    )

    assert calibration.status == "QUALIFIED"
    assert calibration.estimated_runtime_seconds == 1280
    assert calibration.eta_confidence == "high"


def test_missed_512_trial_capacity_withholds_plan_eta(tmp_path: Path) -> None:
    report = tmp_path / "capacity.json"
    _report(report)
    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["calibration"]["status"] = "PARTIALLY_QUALIFIED"
    missed = next(
        limit for limit in payload["limits"]
        if limit["workload_id"] == "trial-512-90-day"
    )
    missed.update(
        {
            "status": "MISSED",
            "observed": 901.0,
            "budget": 900.0,
            "median": 901.0,
            "spread": 2.0,
        }
    )
    payload["calibration"]["limits"] = payload["limits"]
    payload["calibration"]["report_identity"] = capacity_report_identity(payload)
    report.write_text(json.dumps(payload), encoding="utf-8")

    calibration = capacity_calibration_for_plan(
        available_bars=129_600,
        trial_count=512,
        path=report,
    )

    assert calibration.status == "PARTIALLY_QUALIFIED"
    assert calibration.estimated_runtime_seconds is None
    assert calibration.eta_confidence == "not_available"
    assert any("ETA is withheld" in warning for warning in calibration.warnings)


def test_other_workstation_never_receives_portable_capacity_claim(tmp_path: Path) -> None:
    report = tmp_path / "capacity.json"
    _report(report, workstation="research-capacity-workstation:other")

    calibration = load_capacity_calibration(report)

    assert calibration.status == "ENVIRONMENT_SPECIFIC"
    assert calibration.eta_confidence == "low"
    assert any("different workstation" in warning for warning in calibration.warnings)


def test_foreign_capacity_report_revision_is_explicitly_unqualified(tmp_path: Path) -> None:
    report = tmp_path / "capacity.json"
    _report(report)
    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["calibration"]["source_revision"] = "0" * 40
    report.write_text(json.dumps(payload), encoding="utf-8")

    calibration = load_capacity_calibration(report)

    assert calibration.status == "UNQUALIFIED"
    assert any("source revision" in warning for warning in calibration.warnings)


def test_operation_count_guard_is_deterministic_and_linear() -> None:
    import pytest

    from gridlab.engine.compiled import NUMBA_AVAILABLE

    if not NUMBA_AVAILABLE:
        pytest.skip("Ticket 79 compiled operation count requires optional numba")

    from tools.benchmark_ticket79 import (
        _normalise_bars,
        _raw_bars,
        _run_replay_counted,
    )

    _, small_operations = _run_replay_counted(
        _normalise_bars(_raw_bars(1_000, seed=79))
    )
    _, large_operations = _run_replay_counted(
        _normalise_bars(_raw_bars(4_000, seed=79))
    )

    assert small_operations == 1_000
    assert large_operations == 4_000
    assert large_operations / small_operations <= 4.8


def test_preview_route_surfaces_backend_capacity_calibration(tmp_path: Path) -> None:
    client, project, _database = _persisted_client(tmp_path)
    request = {
        "expected_revision": project["revision"],
        "execution_mode": "selected_configuration",
        "domains": [],
        "trial_budget": 1,
        "seed": 79,
    }
    try:
        response = client.post(
            f"/api/studio/research/projects/{project['id']}/search/preview",
            json=request,
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["capacity_calibration"]["schema_version"] == CAPACITY_CALIBRATION_SCHEMA_VERSION
        assert payload["validation_plan"]["capacity_calibration"]["status"] in {
            "QUALIFIED",
            "PARTIALLY_QUALIFIED",
            "ENVIRONMENT_SPECIFIC",
            "UNQUALIFIED",
        }
    finally:
        app.dependency_overrides.clear()
