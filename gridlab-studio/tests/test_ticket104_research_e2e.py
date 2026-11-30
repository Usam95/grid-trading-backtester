from __future__ import annotations

import json
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from tools.verify_research_e2e import (
    PIPELINE_STAGES,
    PipelineReport,
    StageStatus,
    _finalize_cli_timing,
    _kill_tree,
    main,
    write_reports,
)
import tools.verify_research_e2e as e2e


def test_a_failed_upstream_stage_blocks_a_later_stage() -> None:
    report = PipelineReport.for_profile(
        "integration",
        source_commit="source-commit",
        source_status="clean",
        source_tree_identity="tree-sha256",
        dependency_identity="lock-sha256",
        validation_id="validation-1",
    )

    report.record_stage("project", StageStatus.FAILED, details=["project create failed"])
    report.record_stage("dataset", StageStatus.PASSED, details=["unexpected pass"])

    assert report.stage("dataset").status is StageStatus.BLOCKED
    assert "project" in " ".join(report.stage("dataset").details)


def test_report_covers_every_workflow_stage_and_stays_validation_only(tmp_path) -> None:
    report = PipelineReport.for_profile(
        "smoke",
        source_commit="source-commit",
        source_status="dirty",
        source_tree_identity="tree-sha256",
        dependency_identity="lock-sha256",
        validation_id="validation-2",
    )
    report.record_stage("project", StageStatus.PASSED, details=["created and reopened"])

    json_path, markdown_path = write_reports(report, tmp_path)
    payload = json.loads(json_path.read_text(encoding="utf-8"))

    assert payload["schema"] == "research-e2e-validation/v1"
    assert payload["source_status"] == "dirty"
    assert payload["source_tree_identity"] == "tree-sha256"
    assert {stage["id"] for stage in payload["stages"]} == {
        stage.id for stage in PIPELINE_STAGES
    }
    assert payload["qualification"] == "VALIDATION_ONLY"
    assert payload["real_candidate_admission_allowed"] is False
    assert payload["production_holdout_consumed"] is False
    assert "VALIDATION_ONLY" in markdown_path.read_text(encoding="utf-8")
    assert "Warm canonical execution wall time: not measured" in markdown_path.read_text(
        encoding="utf-8"
    )


def test_report_records_nonzero_stage_duration_and_cold_warm_timing(tmp_path) -> None:
    report = PipelineReport.for_profile(
        "smoke",
        source_commit="source-commit",
        source_status="clean",
        source_tree_identity="tree-sha256",
        dependency_identity="lock-sha256",
        validation_id="validation-3",
    )
    report.cold_start_seconds = 0.125
    report.cold_canonical_execution_seconds = 0.75
    report.total_wall_seconds = 1.0
    report.stage("project").duration_seconds = 0.25

    json_path, markdown_path = write_reports(report, tmp_path)
    _finalize_cli_timing(tmp_path, 1.25)
    payload = json.loads(json_path.read_text(encoding="utf-8"))

    assert payload["total_wall_seconds"] == 1.25
    assert payload["worker_wall_seconds"] == 1.0
    assert payload["cold_start_seconds"] == 0.125
    assert payload["cold_canonical_execution_seconds"] == 0.75
    assert payload["warm_canonical_execution_seconds"] is None
    assert payload["stages"][0]["duration_seconds"] == 0.25
    assert "Cold start (child process through Studio API ready): 0.125s" in markdown_path.read_text(
        encoding="utf-8"
    )
    assert "Total wall time: 1.250s" in markdown_path.read_text(encoding="utf-8")
    assert "Worker wall time after process start: 1.000s" in markdown_path.read_text(
        encoding="utf-8"
    )


def test_search_artifact_retrieval_uses_exact_lazy_overview_section() -> None:
    result_id = "research-result:ticket104"
    artifact_id = "research-artifact:ticket104"
    digest = "sha256:sealed-ticket104"
    calls = []

    class Response:
        status_code = 200
        text = ""

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    class Client:
        def get(self, path, **kwargs):
            calls.append((path, kwargs))
            if len(calls) == 1:
                return Response({"result_id": result_id})
            return Response({
                "result_id": result_id,
                "section": "overview",
                "artifact_id": artifact_id,
                "artifact_digest": digest,
                "payload": {"engine": {"metrics": {"total_return": 0.1}}},
            })

    result, artifact = e2e._retrieve_search_result_artifact(
        Client(), "project", "job", 0
    )

    assert result["result_id"] == artifact["result_id"] == result_id
    assert artifact["artifact_id"] == artifact_id
    assert artifact["artifact_digest"] == digest
    assert calls == [
        ("/api/studio/research/projects/project/results/search-jobs/job/trials/0", {}),
        (
            "/api/studio/research/projects/project/results/search-jobs/job/trials/0/sections/overview",
            {"params": {"result_id": result_id}},
        ),
    ]


def test_search_artifact_retrieval_covers_every_completed_trial() -> None:
    calls = []

    class Response:
        status_code = 200
        text = ""

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    class Client:
        def get(self, path, **kwargs):
            calls.append((path, kwargs))
            ordinal = int(path.rsplit("/", 1)[1]) if "/sections/" not in path else int(
                path.split("/trials/", 1)[1].split("/", 1)[0]
            )
            if "/sections/" not in path:
                return Response({"result_id": f"result-{ordinal}"})
            return Response({
                "result_id": f"result-{ordinal}",
                "section": "overview",
                "artifact_id": f"artifact-{ordinal}",
                "artifact_digest": f"digest-{ordinal}",
                "payload": {"ordinal": ordinal},
            })

    retrieved = e2e._retrieve_search_result_artifacts(
        Client(), "project", "job", 2
    )

    assert [ordinal for ordinal, _result, _artifact in retrieved] == [0, 1]
    assert [artifact["artifact_digest"] for _ordinal, _result, artifact in retrieved] == [
        "digest-0",
        "digest-1",
    ]
    assert [path for path, _kwargs in calls] == [
        "/api/studio/research/projects/project/results/search-jobs/job/trials/0",
        "/api/studio/research/projects/project/results/search-jobs/job/trials/0/sections/overview",
        "/api/studio/research/projects/project/results/search-jobs/job/trials/1",
        "/api/studio/research/projects/project/results/search-jobs/job/trials/1/sections/overview",
    ]


def test_recovery_profile_explains_non_applicable_workflow_stages(tmp_path, monkeypatch) -> None:
    report = PipelineReport.for_profile(
        "recovery",
        source_commit="source-commit",
        source_status="clean",
        source_tree_identity="tree-sha256",
        dependency_identity="lock-sha256",
        validation_id="recovery-1",
    )
    monkeypatch.setattr(e2e, "_run_bounded", lambda command, *, timeout: (0, "passed", 0.01))
    monkeypatch.setattr(e2e, "_resources", lambda _run_dir: {})

    assert e2e._recovery(report, tmp_path, time.perf_counter(), lambda: None) == 0

    assert len(report.stage_results) == len(PIPELINE_STAGES)
    assert all(stage.status is StageStatus.NOT_APPLICABLE for stage in report.stage_results)
    assert all(stage.details for stage in report.stage_results)
    assert all(
        "recovery profile" in " ".join(stage.details).lower()
        for stage in report.stage_results
    )


def test_cli_refuses_to_overwrite_an_existing_report_directory(tmp_path) -> None:
    report_dir = tmp_path / "previous-run"
    report_dir.mkdir()
    evidence = report_dir / "report.json"
    evidence.write_text("previous evidence", encoding="utf-8")

    with pytest.raises(SystemExit) as exc_info:
        main(["--profile", "smoke", "--report-dir", str(report_dir)])

    assert exc_info.value.code == 2
    assert evidence.read_text(encoding="utf-8") == "previous evidence"


def test_process_tree_kill_uses_bounded_windows_fallback(monkeypatch) -> None:
    actions: list[str] = []

    class ProcessNode:
        def __init__(self, name: str) -> None:
            self.name = name

        def kill(self) -> None:
            actions.append(self.name)

    class PsutilError(Exception):
        pass

    parent = ProcessNode("parent")
    parent.children = lambda recursive: [ProcessNode("worker")]
    monkeypatch.setitem(
        sys.modules,
        "psutil",
        SimpleNamespace(Process=lambda pid: parent, Error=PsutilError),
    )
    monkeypatch.setattr(e2e.os, "name", "nt")

    class TimedOutProcess:
        pid = 1234
        waits = 0

        def wait(self, timeout: int) -> int:
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("worker", timeout)
            return -9

    process = TimedOutProcess()
    monkeypatch.setattr(
        e2e.subprocess,
        "run",
        lambda command, **kwargs: actions.append("taskkill") or SimpleNamespace(returncode=0),
    )

    _kill_tree(process)  # type: ignore[arg-type]

    assert actions == ["worker", "parent", "taskkill"]
    assert process.waits == 2


def test_timeout_preserves_partial_report_when_tree_cleanup_is_unconfirmed(
    tmp_path, monkeypatch
) -> None:
    class TimedOutProcess:
        pid = 4321

        def wait(self, timeout: int) -> None:
            raise subprocess.TimeoutExpired("worker", timeout)

    monkeypatch.setattr(e2e.subprocess, "Popen", lambda *args, **kwargs: TimedOutProcess())
    monkeypatch.setattr(e2e, "_kill_tree", lambda process: (_ for _ in ()).throw(
        RuntimeError("test cleanup failure")
    ))
    monkeypatch.setattr(
        e2e,
        "_identities",
        lambda: ("source", "dirty", "tree", "dependencies"),
    )
    report_dir = tmp_path / "timed-out"

    exit_code = main([
        "--profile", "smoke", "--report-dir", str(report_dir), "--timeout-seconds", "1"
    ])

    assert exit_code == 1
    payload = json.loads((report_dir / "report.json").read_text(encoding="utf-8"))
    assert "profile timeout after 1s" in payload["failure"]
    assert "termination was not confirmed" in payload["failure"]
    assert payload["stages"][0]["status"] == "FAILED"
    assert "test cleanup failure" in (report_dir / "report.md").read_text(encoding="utf-8")
