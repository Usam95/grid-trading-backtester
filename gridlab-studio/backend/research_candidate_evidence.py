"""Backend-owned composition of Ticket 17 evidence for one Search candidate.

Every gate is evaluated here from the sealed artifact against the canonical
manifest declared by ``gridlab.research.panel_robustness``. Gates never offset
one another, there is no composite score, and a missing or unsupported check is
``MISSING`` rather than a default pass. The browser only renders this result.
"""

from __future__ import annotations

from typing import Any

from backend.schemas import (
    PanelRobustnessCandidateBinding,
    PanelRobustnessJob,
    ResearchCandidateEvidence,
    ResearchCandidateGate,
    ResearchCandidateRobustnessEvidence,
)
from gridlab.research.panel_robustness import REQUIRED_HARD_GATE_MANIFEST

_JOB_STATUS_TO_ROBUSTNESS = {
    "QUEUED": "queued",
    "RUNNING": "running",
    "RESUMABLE": "resumable",
    "COMPLETED": "completed",
    "CANCELLED": "cancelled",
    "FAILED": "failed",
}


def _at(value: Any, path: str) -> Any:
    current = value
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _label(name: str) -> str:
    return name.replace("_", " ").capitalize()


def _evaluate_gate(artifact: dict[str, Any], gate: dict[str, Any]) -> ResearchCandidateGate:
    name = str(gate["name"])
    path = str(gate["path"])
    check = str(gate["check"])
    value = _at(artifact, path)

    def result(status: str, reason: str) -> ResearchCandidateGate:
        return ResearchCandidateGate(
            name=name, label=_label(name), status=status, path=path, reason=reason
        )

    if check == "true":
        if value is None:
            return result("MISSING", f"{path} is absent from the sealed artifact")
        return (
            result("PASSED", f"{path} is true")
            if value is True
            else result("FAILED", f"{path} is {value!r}")
        )

    if check == "computed_provenance":
        if value is None:
            return result("MISSING", "provenance is absent from the sealed artifact")
        unverified = value.get("unverified_sections") or []
        if value.get("computed") is True and not unverified:
            return result("PASSED", "every required section was computed from canonical executions")
        return result(
            "FAILED",
            f"unverified sections: {', '.join(unverified) or 'computed is false'}",
        )

    if check == "children_passed":
        if not isinstance(value, dict):
            return result("MISSING", f"{path} is absent from the sealed artifact")
        names = list(gate.get("names", []))
        children = {child: value.get(child) for child in names}
        missing = [child for child, item in children.items() if not isinstance(item, dict)]
        if missing:
            return result("MISSING", f"missing invariant(s): {', '.join(missing)}")
        failed = [child for child, item in children.items() if item.get("passed") is not True]
        if failed:
            return result("FAILED", f"failed invariant(s): {', '.join(failed)}")
        return result("PASSED", "all required invariants passed on the real ledger")

    if check in {"named_fields", "named_values"}:
        if not isinstance(value, list):
            return result("MISSING", f"{path} is absent from the sealed artifact")
        key = str(gate["key"])
        by_name = {item.get(key): item for item in value if isinstance(item, dict)}
        names = list(gate.get("names", []))
        expected_fields: dict[str, Any] = (
            dict(gate["fields"])
            if check == "named_fields"
            else {str(gate["field"]): gate["expected"]}
        )
        missing = [item for item in names if item not in by_name]
        if missing:
            return result("MISSING", f"no evidence for: {', '.join(missing)}")
        failed = [
            item
            for item in names
            if any(
                by_name[item].get(field) != expected
                for field, expected in expected_fields.items()
            )
        ]
        if failed:
            return result("FAILED", f"not satisfied for: {', '.join(failed)}")
        return result("PASSED", f"satisfied for all {len(names)} declared entries")

    if check == "fields":
        if not isinstance(value, dict):
            return result("MISSING", f"{path} is absent from the sealed artifact")
        expected_fields = dict(gate.get("fields", {}))
        missing = [field for field in expected_fields if field not in value]
        if missing:
            return result("MISSING", f"missing field(s): {', '.join(missing)}")
        failed = [
            field for field, expected in expected_fields.items() if value.get(field) != expected
        ]
        if failed:
            return result("FAILED", f"field(s) not satisfied: {', '.join(failed)}")
        return result("PASSED", "every required field is satisfied")

    if check == "positive_paired_cycles":
        if not isinstance(value, dict):
            return result("MISSING", f"{path} is absent from the sealed artifact")
        provenance = value.get("cycle_provenance") or {}
        amount = value.get("value")
        cycles = value.get("cycles")
        if amount is None or cycles is None:
            return result("MISSING", "realized paired-cycle value or count is absent")
        if (
            float(amount) > 0
            and int(cycles) > 0
            and provenance.get("computed") is True
            and provenance.get("matches_trade_ledger") is True
        ):
            return result(
                "PASSED", "realized paired-cycle evidence is positive and ledger-reconciled"
            )
        return result(
            "FAILED", "realized paired-cycle evidence is not positive or not ledger-reconciled"
        )

    return result("MISSING", f"unsupported gate check '{check}' fails closed")


def evaluate_gate_matrix(artifact: dict[str, Any]) -> list[ResearchCandidateGate]:
    """Evaluate every canonical gate independently, in manifest order."""
    return [_evaluate_gate(artifact, dict(gate)) for gate in REQUIRED_HARD_GATE_MANIFEST]


def _gate_outcome(gates: list[ResearchCandidateGate]) -> str:
    if any(gate.status == "FAILED" for gate in gates):
        return "FAILED"
    if any(gate.status == "MISSING" for gate in gates):
        return "NOT_EVALUATED"
    return "PASSED"


def _regime_cells(artifact: dict[str, Any]) -> list[dict[str, Any]]:
    cells = _at(artifact, "regimes.cells")
    if not isinstance(cells, list):
        return []
    keys = ("cell", "trend", "volatility", "status", "reason", "calendar_months", "flow_adjusted_return")
    return [{key: cell.get(key) for key in keys} for cell in cells if isinstance(cell, dict)]


def _panel_symbols(artifact: dict[str, Any]) -> list[dict[str, Any]]:
    results = _at(artifact, "panel.symbol_results")
    if not isinstance(results, list):
        return []
    keys = (
        "symbol",
        "status",
        "calendar_months",
        "required_months",
        "calendar_coverage",
        "dataset_identity",
        "configuration_identity",
        "execution_configuration_identity",
        "rolling_positive_folds",
        "expanding_positive_folds",
        "total_folds",
        "rolling_passed",
        "expanding_passed",
        "flow_adjusted_return",
        "expanding_return",
        "max_drawdown",
        "completed_cycles",
        "reason",
    )
    return [{key: item.get(key) for key in keys} for item in results if isinstance(item, dict)]


_NOT_SEALED_REASONS = {
    "queued": "The Ticket 17 job is queued on the durable worker.",
    "running": "The Ticket 17 job is running on the durable worker.",
    "resumable": "The Ticket 17 job stopped before sealing and can be resumed.",
    "cancelled": "The Ticket 17 job was cancelled before sealing.",
    "failed": "The Ticket 17 job failed before sealing.",
}


def _robustness_from_job(
    job: PanelRobustnessJob,
    binding: PanelRobustnessCandidateBinding,
    panel_cache_key: str | None,
) -> ResearchCandidateRobustnessEvidence:
    stale_reasons: list[str] = []
    stored_binding = job.request.candidate_binding
    if stored_binding is None:
        stale_reasons.append("stored job has no candidate_binding")
    else:
        expected = binding.model_dump(mode="json")
        actual = stored_binding.model_dump(mode="json")
        stale_reasons.extend(
            f"candidate_binding.{field} differs from the current candidate"
            for field, value in expected.items()
            if actual.get(field) != value
        )
    if panel_cache_key is not None and job.identity.cache_key != panel_cache_key:
        stale_reasons.append("panel_cache_key differs from the current candidate")

    job_status = _JOB_STATUS_TO_ROBUSTNESS.get(job.status, "unavailable")
    status = "stale" if stale_reasons else job_status
    freshness = "stale" if stale_reasons else "current"
    base: dict[str, Any] = {
        "status": status,
        "freshness": freshness,
        "failure_reasons": stale_reasons,
        "job_id": job.id,
        "job_status": job.status,
        "progress": job.progress,
        "phase": job.phase,
        "error": job.error,
        "submitted_at": job.created_at,
        "updated_at": job.updated_at,
        "cache_hit": job.cache_hit,
        "identities": {
            "panel_request": job.identity.request,
            "panel_configuration": job.identity.configuration,
            "panel_contract": job.identity.contract,
            "panel_cache_key": job.identity.cache_key,
            "producer": job.identity.code,
        },
    }
    if job_status != "completed":
        return ResearchCandidateRobustnessEvidence(
            **base,
            reason=(
                "; ".join(stale_reasons)
                if stale_reasons
                else _NOT_SEALED_REASONS.get(
                    job_status, "The Ticket 17 job has no sealed artifact."
                )
            ),
        )

    artifact = job.result
    if not isinstance(artifact, dict) or artifact.get("schema") != "panel-regime-adverse-evidence/v1":
        return ResearchCandidateRobustnessEvidence(
            **{
                **base,
                "status": "stale" if stale_reasons else "failed",
                "failure_reasons": [
                    *stale_reasons,
                    "completed job has no sealed panel-regime-adverse artifact",
                ],
            },
            reason=(
                "; ".join(stale_reasons)
                if stale_reasons
                else "The completed job has no sealed panel-regime-adverse artifact; it fails closed."
            ),
        )

    provenance = artifact.get("provenance") or {}
    regimes = artifact.get("regimes") or {}
    identity = artifact.get("identity") or {}
    cells = _regime_cells(artifact)
    panel = artifact.get("panel") or {}
    symbol_results = panel.get("symbol_results") or []
    proposed_symbol = panel.get("proposed_symbol")
    proposed = next(
        (
            item
            for item in symbol_results
            if isinstance(item, dict) and item.get("symbol") == proposed_symbol
        ),
        None,
    )
    walk_forward = proposed.get("walk_forward") if isinstance(proposed, dict) else None
    if isinstance(walk_forward, dict):
        walk_forward = {
            **walk_forward,
            "candidate_identity": {
                "search_configuration": binding.candidate_configuration_identity,
                "engine_configuration": binding.engine_configuration_identity,
                "source_dataset": binding.dataset_identity,
                "source_range": binding.range_identity,
                "development_dataset": (
                    (walk_forward.get("development") or {}).get("dataset_identity")
                    if isinstance(walk_forward.get("development"), dict)
                    else None
                ),
            },
        }
    economics = artifact.get("economics") or {}
    attribution = {
        key: economics[key]
        for key in (
            "buy_and_hold_base_appreciation",
            "positive_realized_paired_cycle_evidence",
            "regime_attribution",
        )
        if key in economics
    }
    gates = [] if stale_reasons else evaluate_gate_matrix(artifact)
    computed = provenance.get("computed") is True
    return ResearchCandidateRobustnessEvidence(
        **{
            **base,
            "identities": {
                **base["identities"],
                "artifact": identity.get("artifact_id"),
                "configuration": identity.get("configuration_identity"),
                "execution_configuration": identity.get("execution_configuration_identity"),
                "development_dataset": identity.get("development_dataset_identity"),
                "candidate_configuration": binding.candidate_configuration_identity,
                "engine_configuration": binding.engine_configuration_identity,
                "source_dataset": binding.dataset_identity,
                "source_range": binding.range_identity,
                "producer": binding.producer_identity,
            },
        },
        reason=(
            "; ".join(stale_reasons)
            if stale_reasons
            else (
                "Every required section is computed from canonical executions."
                if computed
                else "Required sections are unverified; the artifact is not robustness evidence."
            )
        ),
        computed=computed,
        provenance_kind=str(provenance["kind"]) if provenance.get("kind") else None,
        required_sections=list(provenance.get("required_sections") or []),
        unverified_sections=list(provenance.get("unverified_sections") or []),
        populated_cells=sum(1 for cell in cells if cell.get("status") == "VERIFIED"),
        total_cells=len(cells),
        coverage_complete=regimes.get("coverage_complete") is True,
        calendar_coverage_complete=regimes.get("calendar_coverage_complete") is True,
        regime_cells=cells,
        adaptation_states=list((artifact.get("adaptation") or {}).get("states") or []),
        walk_forward=walk_forward,
        attribution=attribution,
        gates=gates,
        gate_outcome=(
            "NOT_EVALUATED"
            if stale_reasons or not computed
            else _gate_outcome(gates)
        ),
        concentration=dict(artifact.get("concentration") or {}),
        stress=dict(artifact.get("stress") or {}),
        invariants=dict(artifact.get("invariants") or {}),
        panel_symbols=_panel_symbols(artifact),
    )


def compose_candidate_evidence(
    *,
    result_id: str,
    project_id: str,
    job_id: str,
    candidate_ordinal: int,
    binding: PanelRobustnessCandidateBinding | None,
    binding_error: str | None,
    panel_cache_key: str | None,
    job: PanelRobustnessJob | None,
) -> ResearchCandidateEvidence:
    if binding is None:
        reason = binding_error or "The candidate cannot be bound to Ticket 17 evidence."
        stored_artifact = job.result if job is not None and isinstance(job.result, dict) else {}
        stored_provenance = stored_artifact.get("provenance")
        stored_provenance = stored_provenance if isinstance(stored_provenance, dict) else {}
        stored_identity = stored_artifact.get("identity")
        stored_identity = stored_identity if isinstance(stored_identity, dict) else {}
        stored_binding = job.request.candidate_binding if job is not None else None
        robustness = ResearchCandidateRobustnessEvidence(
            status="stale" if job is not None else "unavailable",
            reason=(
                f"The stored artifact cannot be verified against a current candidate binding: {reason}"
                if job is not None
                else reason
            ),
            freshness="stale" if job is not None else "unknown",
            failure_reasons=[reason] if job is not None else [],
            job_id=job.id if job is not None else None,
            job_status=job.status if job is not None else None,
            progress=job.progress if job is not None else None,
            phase=job.phase if job is not None else None,
            error=job.error if job is not None else None,
            submitted_at=job.created_at if job is not None else None,
            updated_at=job.updated_at if job is not None else None,
            cache_hit=job.cache_hit if job is not None else False,
            computed=stored_provenance.get("computed"),
            provenance_kind=stored_provenance.get("kind"),
            required_sections=list(stored_provenance.get("required_sections") or []),
            unverified_sections=list(
                stored_provenance.get("unverified_sections") or []
            ),
            gate_outcome="NOT_EVALUATED" if job is not None else None,
            identities={
                "panel_request": job.identity.request if job is not None else None,
                "panel_configuration": (
                    job.identity.configuration if job is not None else None
                ),
                "panel_contract": job.identity.contract if job is not None else None,
                "panel_cache_key": job.identity.cache_key if job is not None else None,
                "producer": job.identity.code if job is not None else None,
                "artifact": stored_identity.get("artifact_id"),
                "candidate_configuration": (
                    stored_binding.candidate_configuration_identity
                    if stored_binding is not None
                    else None
                ),
                "engine_configuration": (
                    stored_binding.engine_configuration_identity
                    if stored_binding is not None
                    else None
                ),
                "source_dataset": (
                    stored_binding.dataset_identity
                    if stored_binding is not None
                    else None
                ),
                "source_range": (
                    stored_binding.range_identity
                    if stored_binding is not None
                    else None
                ),
            },
        )
        return ResearchCandidateEvidence(
            result_id=result_id,
            project_id=project_id,
            job_id=job_id,
            candidate_ordinal=candidate_ordinal,
            binding_status="unavailable",
            binding_reason=reason,
            robustness=robustness,
        )
    robustness = (
        ResearchCandidateRobustnessEvidence(
            status="not_submitted",
            reason="No Ticket 17 evidence exists for this exact candidate yet. Submit it as a durable job.",
        )
        if job is None
        else _robustness_from_job(job, binding, panel_cache_key)
    )
    return ResearchCandidateEvidence(
        result_id=result_id,
        project_id=project_id,
        job_id=job_id,
        candidate_ordinal=candidate_ordinal,
        binding_status="bound",
        binding_reason="Bound to this exact Search trial, its engine identity, and its bound data range.",
        binding=binding,
        panel_cache_key=panel_cache_key,
        robustness=robustness,
    )
