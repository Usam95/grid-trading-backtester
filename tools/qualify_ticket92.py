"""Seal Ticket 92's bounded capacity decision from existing measurements.

Ticket 79 already paid for the expensive representative replays.  Ticket 92
must not repeat those measurements merely to change their interpretation, so
this tool reuses their raw evidence by identity and runs one bounded
production-path probe through the existing Ticket 81 helper.  It writes the
same canonical report paths consumed by the backend.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "gridlab" / "src"))
sys.path.insert(0, str(ROOT / "gridlab-studio"))

from backend.research_capacity import (  # noqa: E402
    _CAPACITY_DEPENDENCY_LOCKFILES,
    _CAPACITY_IMPLEMENTATION_SOURCE_PATHS,
    CAPACITY_CALIBRATION_SCHEMA_VERSION,
    CAPACITY_QUALIFICATION_SCHEMA_VERSION,
    CAPACITY_REPORT_RELATIVE_PATH,
    CAPACITY_WORKLOAD_VERSION,
    capacity_implementation_identity,
    capacity_report_identity,
    declared_capacity_boundaries,
    declared_capacity_workloads,
    dependency_identity,
    workstation_identity,
)
from gridlab.canonical._identity import content_identity  # noqa: E402
from tools import benchmark_ticket79  # noqa: E402


JSON_PATH = ROOT / CAPACITY_REPORT_RELATIVE_PATH
MARKDOWN_PATH = ROOT / "analysis-reports/research-capacity-qualification.md"


def _git(*args: str) -> str:
    return subprocess.check_output(
        ["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
    ).strip()


def _source_status() -> tuple[str, bool]:
    paths = [
        *(path.as_posix() for path in _CAPACITY_IMPLEMENTATION_SOURCE_PATHS),
        *(path.as_posix() for path in _CAPACITY_DEPENDENCY_LOCKFILES),
    ]
    dirty = bool(_git("status", "--short", "--", *paths))
    return ("dirty" if dirty else "clean"), dirty


def _record_completion(payload: dict[str, Any]) -> None:
    completed_at = datetime.now().astimezone().isoformat()
    payload["generated_at"] = completed_at
    payload["completion"] = {
        "completed_at": completed_at,
        "exit_code": 0,
        "status": "COMPLETED",
    }


def _bounded_production_probe() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ticket92-capacity-") as temporary:
        return benchmark_ticket79._production_staged_capacity_probe(Path(temporary))


def _ticket79_reuse_error(
    payload: dict[str, Any],
    *,
    current_workstation: str,
    current_scope_identity: str,
    current_dependency_identity: str,
) -> str | None:
    """Reject raw measurements unless every reusable input identity matches."""
    calibration = payload.get("calibration")
    environment = payload.get("environment")
    if not isinstance(calibration, dict) or not isinstance(environment, dict):
        return "has no calibration/environment identity"
    source_revision = environment.get("source_revision")
    if not source_revision or calibration.get("source_revision") != source_revision:
        return "has inconsistent measured source-revision metadata"
    if payload.get("schema_version") != CAPACITY_QUALIFICATION_SCHEMA_VERSION:
        return "has an unsupported report schema"
    if (
        payload.get("workload_version") != CAPACITY_WORKLOAD_VERSION
        or payload.get("workloads") != declared_capacity_workloads()
    ):
        return "has a stale workload declaration"
    completion = payload.get("completion")
    if (
        not isinstance(completion, dict)
        or completion.get("status") != "COMPLETED"
        or completion.get("exit_code") != 0
    ):
        return "is not a completed measurement"
    if calibration.get("report_identity") != capacity_report_identity(payload):
        return "report identity does not match its measurements"
    if (
        payload.get("workstation_identity") != current_workstation
        or calibration.get("workstation_identity") != current_workstation
        or environment.get("identity") != current_workstation
    ):
        return "belongs to a different workstation"
    if environment.get("capacity_implementation_identity") != current_scope_identity:
        return "was measured against a different capacity source scope"
    if environment.get("dependency_identity") != current_dependency_identity:
        return "was measured against a different dependency identity"
    if environment.get("capacity_scope_status") not in {
        "clean",
        "measured-working-tree",
    }:
        return "has no valid capacity source status"
    git_status = environment.get("git_status")
    git_dirty_at_start = environment.get("git_dirty_at_start")
    if git_status not in {"clean", "dirty"} or type(git_dirty_at_start) is not bool:
        return "has no consistent source status"
    if git_dirty_at_start != (git_status == "dirty"):
        return "has inconsistent dirty-source metadata"
    return None


def _old_report() -> tuple[dict[str, Any], str]:
    current_workstation = workstation_identity()
    current_scope_identity = capacity_implementation_identity(ROOT)
    current_dependency_identity = dependency_identity(ROOT)
    if not current_scope_identity:
        raise RuntimeError("capacity implementation identity could not be computed")
    if not current_dependency_identity:
        raise RuntimeError("dependency identity could not be computed")
    if JSON_PATH.exists():
        try:
            current = json.loads(JSON_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("current capacity report could not be read") from exc
        if isinstance(current, dict) and "qualification" not in current:
            error = _ticket79_reuse_error(
                current,
                current_workstation=current_workstation,
                current_scope_identity=current_scope_identity,
                current_dependency_identity=current_dependency_identity,
            )
            if error:
                raise RuntimeError(
                    f"current Ticket 79 report {error}; rerun tools/benchmark_ticket79.py"
                )
            calibration = current["calibration"]
            return current, str(calibration["report_identity"])

    # Find the newest historical raw report with exact current input identities.
    # Older qualified reports can remain in history, but measurements whose
    # implementation, dependencies, workload, or workstation changed are skipped.
    payload: dict[str, Any] | None = None
    old_identity: str | None = None
    revisions = _git(
        "log",
        "--format=%H",
        "--",
        CAPACITY_REPORT_RELATIVE_PATH.as_posix(),
    ).splitlines()
    for revision in revisions:
        try:
            raw = subprocess.check_output(
                [
                    "git",
                    "show",
                    f"{revision}:{CAPACITY_REPORT_RELATIVE_PATH.as_posix()}",
                ],
                cwd=ROOT,
            )
        except subprocess.CalledProcessError:
            continue
        candidate = json.loads(raw.decode("utf-8"))
        if not isinstance(candidate, dict) or "qualification" in candidate:
            continue
        error = _ticket79_reuse_error(
            candidate,
            current_workstation=current_workstation,
            current_scope_identity=current_scope_identity,
            current_dependency_identity=current_dependency_identity,
        )
        if error:
            continue
        calibration = candidate.get("calibration")
        if not isinstance(calibration, dict):
            continue
        payload = candidate
        old_identity = str(calibration["report_identity"])
        break
    if payload is None or old_identity is None:
        raise RuntimeError(
            "no exact-identity Ticket 79 predecessor measurements were found; "
            "run tools/benchmark_ticket79.py on the current workstation/source/dependencies"
        )
    return payload, old_identity


def _ticket79_provenance_note(payload: dict[str, Any]) -> str:
    """Explain that Ticket 79's source-bound raw report is T92 input."""
    environment = payload["environment"]
    calibration = payload["calibration"]
    qualification = payload["qualification"]
    workstation = payload["workstation_identity"]
    exact_inputs_match = (
        environment["identity"] == workstation
        and calibration["workstation_identity"] == workstation
        and qualification["capacity_implementation_identity"]
        == environment["capacity_implementation_identity"]
        and qualification["dependency_identity"]
        == environment["dependency_identity"]
        and qualification["predecessor_source_revision"]
        == environment["source_revision"]
    )
    if not exact_inputs_match:
        raise ValueError(
            "Ticket 79 raw report provenance does not match Ticket 92 inputs"
        )
    return (
        f"Ticket 79 raw report `{qualification['predecessor_report_identity']}` "
        f"is the source-bound predecessor input to this Ticket 92 qualification. "
        f"Its workstation `{workstation}`, source revision "
        f"`{environment['source_revision']}`, capacity-scope identity "
        f"`{environment['capacity_implementation_identity']}`, and dependency "
        f"identity `{environment['dependency_identity']}` match the current "
        "qualification inputs. Here, `predecessor` describes pipeline order, "
        "not a measurement from a prior workstation. The Ticket 79 benchmark "
        "uses a deterministic synthetic fixture; Ticket 59's candidate evidence "
        "uses the checksum-verified production archive."
    )


def _render(payload: dict[str, Any]) -> str:
    calibration = payload["calibration"]
    qualification = payload["qualification"]
    staged = payload["staged_family"]
    production = staged["production_path"]
    lines = [
        "# Ticket 92 — Research capacity qualification boundary",
        "",
        f"- Qualification schema: `{payload['schema_version']}`",
        f"- Boundary schema: `{payload['capacity_boundary']['version']}`",
        f"- Workload declaration: `{payload['workload_version']}`",
        f"- Report identity: `{calibration['report_identity']}`",
        f"- Workstation identity: `{calibration['workstation_identity']}`",
        f"- Capacity-scope identity: `{qualification['capacity_implementation_identity']}`",
        f"- Decision: **{calibration['status']}**",
        "",
        "This is a bounded local research-capacity decision. Capacity evidence is not profitability evidence, does not validate a strategy, and grants no Paper, Testnet, live, or real-funds authority.",
        "",
        "## Enforced workload boundary",
        "",
        "The backend rejects a plan before durable job creation when it falls outside these classes. Compact outcome generation is kept separate from canonical economic replay.",
        "",
        "| Workload class | Boundary | Fidelity/stage | Decision |",
        "| --- | --- | --- | --- |",
    ]
    for name, item in payload["capacity_boundary"]["workload_classes"].items():
        if name == "selected-canonical-replay":
            boundary = "1 trial; ≤525,600 bars"
        elif name == "bounded-canonical-search":
            boundary = "≤512 total canonical replays; ≤129,600 bars; ≤8 finalists"
        elif name == "compact-staged-family":
            boundary = "≤10,000 compact rows; ≤512 total canonical replays"
        else:
            boundary = "10,000 canonical trials"
        lines.append(
            f"| `{name}` | {boundary} | `{item['fidelity']}` / `{item['stage']}` | **{item['status']}** |"
        )
    lines.extend(
        [
            "",
            "The full 10,000-trial canonical workload remains explicitly **UNQUALIFIED** and cannot be presented as production-ready. The shared heavy-job lease keeps concurrency at one.",
            "",
            "## Measurements",
            "",
            "Ticket 79's expensive raw measurements are retained with their source/report identities and reused only after exact workstation, source, capacity-scope, dependency, and workload checks. The new bounded probe separately exercises the production search service, durable SQLite lifecycle, status projection, artifact sealing, cache reuse, restart/reattachment path, and one finalist.",
            "",
            "| Evidence | Measurement | Interpretation |",
            "| --- | ---: | --- |",
            f"| Warm 93,000-bar canonical replay | {payload['replay']['93000']['warm_seconds']['median']:.6f}s; RSS {payload['replay']['93000']['peak_rss_bytes']['median']:.0f} B | Ticket 79 raw measurement; exact current-host inputs |",
            f"| Warm 525,600-bar canonical replay | {payload['replay']['525600']['warm_seconds']['median']:.6f}s; RSS {payload['replay']['525600']['peak_rss_bytes']['median']:.0f} B | Ticket 79 raw measurement; exact current-host inputs |",
            f"| 512-trial / 90-day family | {payload['trial_families']['512']['elapsed_seconds']['median']:.6f}s; CPU {payload['trial_families']['512']['cpu_utilization_percent']['median']:.3f}%; memory {payload['trial_families']['512']['memory_high_water_bytes']} B | Ticket 79 raw measurement; exact current-host inputs |",
            f"| Bounded production path | {production['first_elapsed_seconds']:.6f}s; {production['bounded_trial_count']} trials; {production['immutable_artifact_bindings']} artifact bindings | current scoped implementation |",
            f"| Restart/cache reuse | executed {production['second_executed_trials']}; reused {production['second_reused_trials']}; cache reuse `{production['cache_reused_after_restart']}` | proven |",
            f"| Artifact sealing / disk growth | {staged['artifact_sealing_seconds']:.6f}s; {staged['database_growth_bytes']} B | raw staged evidence |",
            f"| Heartbeat | max {payload['controls']['heartbeat']['max_milliseconds']:.3f} ms vs {payload['controls']['heartbeat']['budget_milliseconds']:.1f} ms target | bounded lifecycle policy; target missed |",
            f"| Lifecycle metadata | full snapshot {payload['metadata']['bytes']:,} B; Ticket 81 operator projection {production['operator_status_bytes']:,} B | polling uses compact projection; full snapshot target not supported |",
            f"| Cancellation / retry | {payload['controls']['cancellation']['latency_milliseconds']:.3f} ms; worker retry `{payload['controls']['restart']['worker_crash_retried']}` | proven in predecessor controls |",
            "",
            "## Identity and reuse rules",
            "",
            _ticket79_provenance_note(payload),
            "",
            f"- Raw measurement source revision: `{payload['environment']['source_revision']}`; Ticket 92 qualification source revision: `{qualification['source_revision']}`; capacity-scope identity: `{qualification['capacity_implementation_identity']}`.",
            f"- Dependency identity: `{qualification['dependency_identity']}`; workload identity: `{qualification['workload_identity']}`; data/input identity: `{qualification['data_identity']}`; search identity: `{qualification['search_identity']}`.",
            f"- Reused exact-input Ticket 79 raw report `{qualification['predecessor_report_identity']}` as the Ticket 92 predecessor input. Here `predecessor` describes pipeline order, not a prior-workstation measurement. A changed economic, engine, build, dependency, data, or search identity invalidates artifact reuse; the existing exact cache identity remains authoritative.",
            f"- Capacity source status at measurement: `{qualification['capacity_scope_status']}`. Only the declared Search source paths and `uv.lock` determine this status; unrelated documentation, frontend, test, and report edits do not mark capacity inputs dirty.",
            "",
            "## Operational measurement scope",
            "",
            "The infrastructure capacity-report contract also names isolation, cost, log, and incident measurements. This is a local research workstation with no venue connection or cloud billing path, so those dimensions are recorded explicitly below rather than inferred from benchmark output:",
            "",
            """| Dimension | Outcome | Boundary |
| --- | --- | --- |
| Resource | **MEASURED** | CPU, memory, disk growth, artifact size, and wall time come from the exact-input Ticket 79 raw run plus the bounded current Ticket 92 production path. |
| Latency | **MEASURED** | Heartbeat, cancellation, sealing, and bounded lifecycle timings are recorded; heartbeat target remains missed. |
| Recovery | **MEASURED** | Restart/reattachment, cache reuse, cancellation, and worker retry are recorded. |
| Isolation | **BOUNDED** | Project-scoped durable SQLite identity and one heavy-job lease are measured; no multi-tenant or venue isolation claim. |
| Cost | **NOT_MEASURED** | No cloud/venue spend is incurred by this local qualification path. |
| Log | **NOT_MEASURED** | No production log-volume/retention telemetry is part of this local run. |
| Incident | **NOT_MEASURED** | No production incident history is being generalized from this research workstation. |
""",
            "",
            "## Decision and remaining limits",
            "",
            "**BOUNDED.** Selected canonical replay and bounded search are admitted only within the declared range/total-canonical-replay/fidelity/concurrency envelopes. Compact staged planning may retain 10,000 outcomes, but it cannot authorize 10,000 canonical economic replays. Heartbeat latency and full lifecycle snapshots remain outside their original targets and are represented as bounded operational policies, not hidden as passes.",
            "",
            "This qualification does not prove profitability, robustness, candidate eligibility, promotion readiness, or trading authority.",
            "",
            "## Raw warnings",
            "",
        ]
    )
    lines.extend(f"- {warning}" for warning in payload["warnings"])
    return "\n".join(lines) + "\n"


def main() -> None:
    payload, predecessor_identity = _old_report()
    production = _bounded_production_probe()
    source_revision = _git("rev-parse", "HEAD")
    git_status, git_dirty = _source_status()
    implementation_identity = capacity_implementation_identity(ROOT)
    if implementation_identity is None:
        raise RuntimeError("capacity implementation identity could not be computed")
    dependency = dependency_identity()
    if dependency is None:
        raise RuntimeError("dependency identity could not be computed")
    boundary = declared_capacity_boundaries()
    workload_identity = content_identity(
        "ticket92-research-capacity-workload/v1",
        {"workloads": payload["workloads"], "boundary": boundary},
    )
    data_identity = content_identity(
        "ticket92-capacity-input/v1",
        {
            "source": "ticket79-deterministic-synthetic-qualification-fixture",
            "range": payload["workloads"]["bar_workloads"],
        },
    )
    search_identity = str(payload["staged_family"]["family_identity"])
    build_identity = content_identity(
        "ticket92-research-capacity-build/v1",
        {
            "source_revision": source_revision,
            "capacity_implementation_identity": implementation_identity,
            "dependency_identity": dependency,
            "workload_identity": workload_identity,
        },
    )
    payload["capacity_boundary"] = boundary
    payload["schema_version"] = CAPACITY_QUALIFICATION_SCHEMA_VERSION
    payload["workload_version"] = CAPACITY_WORKLOAD_VERSION
    payload["staged_family"]["production_path"] = production
    payload["staged_family"]["canonical_replay_capacity"] = "UNQUALIFIED"
    payload["qualification"] = {
        "schema_version": "ticket92-research-capacity-qualification/v1",
        "decision": "BOUNDED",
        "source_revision": source_revision,
        "source_status": git_status,
        "capacity_scope_status": "measured-working-tree" if git_dirty else "clean",
        "capacity_implementation_identity": implementation_identity,
        "build_identity": build_identity,
        "dependency_identity": dependency,
        "workload_identity": workload_identity,
        "data_identity": data_identity,
        "search_identity": search_identity,
        "predecessor_source_revision": payload["environment"]["source_revision"],
        "predecessor_report_identity": predecessor_identity,
        "reuse_policy": "exact_identity_only; changed economic, engine, build, dependency, data, or search identity invalidates reuse",
        "production_path": production,
        "operational_measurements": {
            "resource": {
                "status": "MEASURED",
                "evidence": "predecessor replay/trial/staged measurements plus bounded production path",
            },
            "latency": {
                "status": "MEASURED",
                "evidence": "heartbeat, cancellation, artifact sealing, and wall-time measurements",
            },
            "recovery": {
                "status": "MEASURED",
                "evidence": "restart/reattachment, cache reuse, and worker retry measurements",
            },
            "isolation": {
                "status": "BOUNDED",
                "evidence": "project-scoped durable store and one-heavy-job lease",
            },
            "cost": {
                "status": "NOT_MEASURED",
                "evidence": "local workstation qualification has no cloud or venue billing path",
            },
            "log": {
                "status": "NOT_MEASURED",
                "evidence": "production log-volume and retention telemetry are outside this local run",
            },
            "incident": {
                "status": "NOT_MEASURED",
                "evidence": "no production incident history is generalized",
            },
        },
        "capacity_evidence_is_not_profitability": True,
        "trading_authority_granted": False,
    }
    payload["warnings"] = [
        *payload["warnings"],
        "Ticket 92 decision is BOUNDED: only the declared workload classes are admitted before execution.",
        "The full 10,000-trial canonical replay remains UNQUALIFIED and is rejected before durable job creation.",
        "Heartbeat target was missed; bounded lifecycle status uses compact projections and slow/stale states rather than claiming the 50 ms target.",
        "Full lifecycle snapshots exceed the original metadata target; operator polling uses the Ticket 81 compact projection and never loads the full trial ledger.",
        "Isolation is bounded to the project-scoped local durable store; cost, production log-volume, and incident-history dimensions were not measured and are not generalized.",
        "Capacity evidence is not profitability evidence and grants no Paper, Testnet, live, or real-funds authority.",
    ]
    payload["calibration"].update(
        {
            "schema_version": CAPACITY_CALIBRATION_SCHEMA_VERSION,
            "workload_version": CAPACITY_WORKLOAD_VERSION,
            "status": "BOUNDED",
            "limits": payload["limits"],
            "warnings": payload["warnings"],
        }
    )
    payload["calibration"]["report_identity"] = capacity_report_identity(payload)
    _record_completion(payload)
    JSON_PATH.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    MARKDOWN_PATH.write_text(_render(payload), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": payload["calibration"]["status"],
                "report_identity": payload["calibration"]["report_identity"],
                "source_revision": source_revision,
                "capacity_implementation_identity": implementation_identity,
                "production_path": production,
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
