"""Ticket 92: enforce the measured capacity boundary before execution."""

from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tools import qualify_ticket92
from backend.research_capacity import (
    _CAPACITY_IMPLEMENTATION_SOURCE_PATHS,
    CAPACITY_WORKLOAD_VERSION,
    JOB_METADATA_BUDGET_BYTES,
    capacity_admission_for_plan,
    capacity_implementation_identity,
    declared_capacity_limit_ids,
    declared_capacity_workloads,
    dependency_identity,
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


def _ticket79_report_fixture(*, dependency: str = "current-dependency") -> dict:
    return {
        "schema_version": qualify_ticket92.CAPACITY_QUALIFICATION_SCHEMA_VERSION,
        "workload_version": CAPACITY_WORKLOAD_VERSION,
        "workloads": declared_capacity_workloads(),
        "workstation_identity": "current-workstation",
        "completion": {"status": "COMPLETED", "exit_code": 0},
        "environment": {
            "identity": "current-workstation",
            "source_revision": "current-revision",
            "dependency_identity": dependency,
            "capacity_implementation_identity": "current-capacity-scope",
            "capacity_scope_status": "measured-working-tree",
            "git_status": "dirty",
            "git_dirty_at_start": True,
        },
        "calibration": {
            "report_identity": "ticket79-report",
            "workstation_identity": "current-workstation",
            "source_revision": "current-revision",
        },
    }


def test_capacity_limit_contract_includes_bounded_production_probe() -> None:
    assert "staged-production-bounded-family" in declared_capacity_limit_ids()


def test_ticket79_raw_report_provenance_names_exact_current_inputs() -> None:
    payload = {
        "workstation_identity": "host",
        "environment": {
            "identity": "host",
            "source_revision": "revision",
            "capacity_implementation_identity": "capacity-scope",
            "dependency_identity": "dependencies",
        },
        "calibration": {"workstation_identity": "host"},
        "qualification": {
            "predecessor_report_identity": "raw-report",
            "predecessor_source_revision": "revision",
            "capacity_implementation_identity": "capacity-scope",
            "dependency_identity": "dependencies",
        },
    }

    note = qualify_ticket92._ticket79_provenance_note(payload)

    assert "raw-report" in note
    assert "pipeline order" in note
    assert "not a measurement from a prior workstation" in note
    payload["qualification"]["dependency_identity"] = "stale-dependencies"
    with pytest.raises(ValueError, match="does not match Ticket 92 inputs"):
        qualify_ticket92._ticket79_provenance_note(payload)


def test_qualification_completion_metadata_is_refreshed() -> None:
    payload = {"completion": {"completed_at": "2026-09-03T05:03:47+02:00"}}

    before = datetime.now().astimezone()
    qualify_ticket92._record_completion(payload)
    after = datetime.now().astimezone()

    completion = payload["completion"]
    completed_at = datetime.fromisoformat(completion["completed_at"])
    assert before <= completed_at <= after
    assert payload["generated_at"] == completion["completed_at"]
    assert completion["status"] == "COMPLETED"
    assert completion["exit_code"] == 0


def test_qualification_source_status_ignores_unrelated_worktree_edits(
    monkeypatch,
) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_git(*args: str) -> str:
        calls.append(args)
        return ""

    monkeypatch.setattr(qualify_ticket92, "_git", fake_git)

    assert qualify_ticket92._source_status() == ("clean", False)
    assert len(calls) == 1
    assert calls[0][:3] == ("status", "--short", "--")
    assert set(calls[0][3:]) == {
        *(path.as_posix() for path in _CAPACITY_IMPLEMENTATION_SOURCE_PATHS),
        "uv.lock",
    }


def test_search_executor_import_closure_is_capacity_scoped() -> None:
    repository_root = Path(__file__).resolve().parents[2]
    package_roots = {
        "backend": repository_root / "gridlab-studio" / "backend",
        "gridlab": repository_root / "gridlab" / "src" / "gridlab",
    }

    def resolve_module(module: str) -> Path | None:
        for package, package_root in package_roots.items():
            if module != package and not module.startswith(f"{package}."):
                continue
            module_path = package_root.joinpath(*module.split(".")[1:])
            source_file = module_path.with_suffix(".py")
            package_file = module_path / "__init__.py"
            if source_file.is_file():
                return source_file
            if package_file.is_file():
                return package_file
        return None

    def resolvable_alias_imports(
        target: str, aliases: list[ast.alias]
    ) -> list[str]:
        return [
            imported
            for imported in (f"{target}.{alias.name}" for alias in aliases)
            if resolve_module(imported) is not None
        ]

    def enqueue_import_with_package_initializers(module: str) -> None:
        parts = module.split(".")
        for length in range(1, len(parts) + 1):
            parent = ".".join(parts[:length])
            if resolve_module(parent) is not None:
                pending.append(parent)

    pending: list[str] = []
    for module in [
        "backend.research_search",
        "backend.research_search_service",
        "backend.research_search_parallel",
        "backend.gridlab_runs",
        "backend.research_results",
    ]:
        enqueue_import_with_package_initializers(module)
    closure: set[Path] = set()
    dynamic_imports: list[str] = []
    while pending:
        module = pending.pop()
        source_file = resolve_module(module)
        if source_file is None or source_file in closure:
            continue
        closure.add(source_file)
        syntax = ast.parse(source_file.read_text(encoding="utf-8"))
        for node in ast.walk(syntax):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if any(
                        alias.name == package
                        or alias.name.startswith(f"{package}.")
                        for package in package_roots
                    ):
                        enqueue_import_with_package_initializers(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    package = (
                        module
                        if source_file.name == "__init__.py"
                        else module.rpartition(".")[0]
                    )
                    parts = package.split(".")
                    target_parts = parts[: len(parts) - node.level + 1]
                    if node.module:
                        target_parts.extend(node.module.split("."))
                    target = ".".join(target_parts)
                else:
                    target = node.module or ""
                if target and any(
                    target == package or target.startswith(f"{package}.")
                    for package in package_roots
                ):
                    enqueue_import_with_package_initializers(target)
                    for imported in resolvable_alias_imports(target, node.names):
                        enqueue_import_with_package_initializers(imported)
            elif isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Name)
                and node.func.id == "__import__"
                or isinstance(node.func, ast.Attribute)
                and node.func.attr == "import_module"
            ):
                dynamic_imports.append(
                    f"{source_file.relative_to(repository_root).as_posix()}:{node.lineno}"
                )

    scoped_files = set()
    for relative in _CAPACITY_IMPLEMENTATION_SOURCE_PATHS:
        path = repository_root / relative
        if path.is_dir():
            scoped_files.update(path.rglob("*.py"))
        elif path.is_file():
            scoped_files.add(path)

    missing = sorted(
        path.relative_to(repository_root).as_posix()
        for path in closure
        if path not in scoped_files
    )
    assert not dynamic_imports, f"runtime source closure has dynamic imports: {dynamic_imports}"
    assert not missing, f"Search executor local imports are outside capacity scope: {missing}"
    package_alias = ast.parse("from backend import benchmark_registry").body[0]
    assert isinstance(package_alias, ast.ImportFrom)
    assert resolvable_alias_imports("backend", package_alias.names) == [
        "backend.benchmark_registry"
    ]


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


def test_capacity_admission_fails_closed_for_invalid_identity_on_one_trial() -> None:
    calibration = _bounded_calibration().model_copy(update={"status": "UNQUALIFIED"})
    decision = capacity_admission_for_plan(
        execution_mode="parameter_search",
        available_bars=1_000,
        requested_trial_count=1,
        replayable_trial_count=1,
        projected_canonical_trial_count=1,
        raw_combination_count=1,
        finalist_count=0,
        storage_estimate_bytes=1_000 * 256,
        calibration=calibration,
    )

    assert decision["admitted"] is False
    assert decision["status"] == "UNQUALIFIED"
    assert any("current workstation/source identity" in reason for reason in decision["reasons"])


def test_stale_capacity_report_identity_is_denied_for_a_one_trial_plan(
    tmp_path: Path,
) -> None:
    report_path = (
        Path(__file__).resolve().parents[2]
        / "analysis-reports/research-capacity-qualification.json"
    )
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    payload["environment"]["capacity_implementation_identity"] = "sha256:stale"
    payload["qualification"]["capacity_implementation_identity"] = "sha256:stale"
    invalid_report = tmp_path / "stale-capacity-report.json"
    invalid_report.write_text(json.dumps(payload), encoding="utf-8")

    calibration = load_capacity_calibration(invalid_report)
    decision = capacity_admission_for_plan(
        execution_mode="parameter_search",
        available_bars=1_000,
        requested_trial_count=1,
        replayable_trial_count=1,
        projected_canonical_trial_count=1,
        raw_combination_count=1,
        finalist_count=0,
        storage_estimate_bytes=1_000 * 256,
        calibration=calibration,
    )

    assert calibration.status == "UNQUALIFIED"
    assert decision["admitted"] is False
    assert decision["status"] == "UNQUALIFIED"


def test_requalification_finds_historical_unqualified_capacity_measurements(
    monkeypatch,
) -> None:
    reports = {
        "current": {
            "qualification": {"schema_version": "ticket92-research-capacity-qualification/v1"},
            "calibration": {"report_identity": "current-report"},
        },
        "previous-qualified": {
            "qualification": {"schema_version": "ticket92-research-capacity-qualification/v1"},
            "calibration": {"report_identity": "previous-report"},
        },
        "ticket79": _ticket79_report_fixture(),
    }

    def fake_check_output(command, **_kwargs):
        if command[:2] == ["git", "log"]:
            return "current\nprevious-qualified\nticket79\n"
        revision = command[2].split(":", maxsplit=1)[0]
        return json.dumps(reports[revision]).encode("utf-8")

    monkeypatch.setattr(qualify_ticket92.subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(
        qualify_ticket92, "workstation_identity", lambda: "current-workstation"
    )
    monkeypatch.setattr(
        qualify_ticket92,
        "capacity_implementation_identity",
        lambda _root: "current-capacity-scope",
    )
    monkeypatch.setattr(
        qualify_ticket92, "dependency_identity", lambda _root=None: "current-dependency"
    )
    monkeypatch.setattr(
        qualify_ticket92, "capacity_report_identity", lambda _payload: "ticket79-report"
    )

    report, identity = qualify_ticket92._old_report()

    assert report == reports["ticket79"]
    assert identity == "ticket79-report"


def test_requalification_prefers_verified_current_ticket79_measurements(
    monkeypatch, tmp_path: Path
) -> None:
    report = _ticket79_report_fixture()
    report["calibration"]["report_identity"] = "current-raw-report"
    raw_path = tmp_path / "ticket79-current.json"
    raw_path.write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.setattr(qualify_ticket92, "JSON_PATH", raw_path)
    monkeypatch.setattr(
        qualify_ticket92,
        "workstation_identity",
        lambda: "current-workstation",
        raising=False,
    )
    monkeypatch.setattr(
        qualify_ticket92,
        "capacity_implementation_identity",
        lambda _root: "current-capacity-scope",
        raising=False,
    )
    monkeypatch.setattr(
        qualify_ticket92,
        "dependency_identity",
        lambda _root=None: "current-dependency",
        raising=False,
    )
    monkeypatch.setattr(
        qualify_ticket92,
        "capacity_report_identity",
        lambda _payload: "current-raw-report",
    )

    def historical_lookup_must_not_run(*_args, **_kwargs):
        raise AssertionError("the current Ticket 79 evidence should be reused")

    monkeypatch.setattr(qualify_ticket92.subprocess, "check_output", historical_lookup_must_not_run)

    selected, identity = qualify_ticket92._old_report()

    assert selected == report
    assert identity == "current-raw-report"


def test_current_ticket79_measurements_cannot_be_reused_after_dependency_change(
    monkeypatch, tmp_path: Path
) -> None:
    report = _ticket79_report_fixture(dependency="stale-dependency")
    raw_path = tmp_path / "ticket79-stale-dependency.json"
    raw_path.write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.setattr(qualify_ticket92, "JSON_PATH", raw_path)
    monkeypatch.setattr(
        qualify_ticket92, "workstation_identity", lambda: "current-workstation"
    )
    monkeypatch.setattr(
        qualify_ticket92,
        "capacity_implementation_identity",
        lambda _root: "current-capacity-scope",
    )
    monkeypatch.setattr(
        qualify_ticket92, "dependency_identity", lambda _root=None: "current-dependency"
    )
    monkeypatch.setattr(
        qualify_ticket92,
        "capacity_report_identity",
        lambda _payload: "ticket79-report",
    )

    def historical_lookup_must_not_run(*_args, **_kwargs):
        raise AssertionError("stale current measurements must not fall back to history")

    monkeypatch.setattr(
        qualify_ticket92.subprocess,
        "check_output",
        historical_lookup_must_not_run,
    )

    with pytest.raises(RuntimeError, match="different dependency identity"):
        qualify_ticket92._old_report()


def test_capacity_scope_identity_normalizes_checkout_line_endings(tmp_path: Path) -> None:
    def write_source_scope(root: Path, newline: bytes) -> None:
        for relative in _CAPACITY_IMPLEMENTATION_SOURCE_PATHS:
            path = root / relative
            if relative.suffix:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"source_value = 1" + newline)
            else:
                path.mkdir(parents=True, exist_ok=True)
                (path / "identity.py").write_bytes(b"source_value = 1" + newline)

    crlf_root = tmp_path / "crlf"
    lf_root = tmp_path / "lf"
    write_source_scope(crlf_root, b"\r\n")
    write_source_scope(lf_root, b"\n")

    assert capacity_implementation_identity(crlf_root) == capacity_implementation_identity(lf_root)

    changed_source = lf_root / "gridlab-studio/backend/research_search.py"
    changed_source.write_bytes(b"source_value = 2\n")
    assert capacity_implementation_identity(crlf_root) != capacity_implementation_identity(lf_root)


def test_dependency_identity_ignores_frontend_locks_and_checkout_line_endings(
    tmp_path: Path,
) -> None:
    root = tmp_path / "dependencies"
    runtime_lock = root / "uv.lock"
    typed_lock = root / "gridlab-studio/frontend-typed/pnpm-lock.yaml"
    research_lock = root / "gridlab-studio/frontend-research-v2/pnpm-lock.yaml"
    runtime_lock.parent.mkdir(parents=True)
    typed_lock.parent.mkdir(parents=True)
    research_lock.parent.mkdir(parents=True)
    runtime_lock.write_bytes(b"runtime-package = 1\r\n")
    typed_lock.write_bytes(b"frontend-package = 1\r\n")
    research_lock.write_bytes(b"research-frontend-package = 1\r\n")
    crlf_identity = dependency_identity(root)

    runtime_lock.write_bytes(b"runtime-package = 1\n")
    typed_lock.write_bytes(b"frontend-package = 2\n")
    research_lock.write_bytes(b"research-frontend-package = 3\n")
    assert dependency_identity(root) == crlf_identity

    runtime_lock.write_bytes(b"runtime-package = 2\n")
    assert dependency_identity(root) != crlf_identity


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
