"""One fail-closed admissibility decision for search evidence projections."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from backend.schemas import ResearchSearchTrial
from gridlab.data.derived_interval import classify_interval_evidence


AdmissibilityState = Literal["ELIGIBLE", "INELIGIBLE", "NOT_EVALUATED"]
HardGateState = Literal["PASSED", "FAILED", "NOT_EVALUATED"]


@dataclass(frozen=True, slots=True)
class SearchTrialAdmissibility:
    """The backend-owned decision and reason for one persisted trial."""

    ranking_admissible: bool
    eligibility_state: AdmissibilityState
    eligibility_reason: str
    hard_gate_state: HardGateState


def executed_identity_mismatch_reason(
    expected_identity: str | None, actual_identity: str | None
) -> str:
    """Return the stable durable reason used by serial and parallel workers."""
    return (
        "executed configuration identity mismatch: expected "
        f"{expected_identity}; got {actual_identity}"
    )


def _gate_decision(trial: ResearchSearchTrial) -> tuple[HardGateState, str | None]:
    if trial.hard_gate_state == "FAILED":
        return "FAILED", trial.error or "Search trial hard gates failed."
    result = trial.result_summary
    if not isinstance(result, dict):
        result = {}
    hard_gates = result.get("hard_gates")
    legacy_gates = result.get("gates")
    has_hard_gates = "hard_gates" in result
    has_legacy_gates = "gates" in result
    if has_hard_gates and has_legacy_gates:
        if (
            not isinstance(hard_gates, dict)
            or not isinstance(legacy_gates, dict)
            or type(hard_gates.get("all_passed")) is not bool
            or type(legacy_gates.get("all_passed")) is not bool
        ):
            return "NOT_EVALUATED", "Search trial hard-gate evidence is malformed."
        if hard_gates["all_passed"] != legacy_gates["all_passed"]:
            return "NOT_EVALUATED", "Search trial hard-gate evidence is contradictory."
        gates: Any = hard_gates
    elif has_hard_gates or has_legacy_gates:
        gates = hard_gates if has_hard_gates else legacy_gates
        if not isinstance(gates, dict) or type(gates.get("all_passed")) is not bool:
            return "NOT_EVALUATED", "Search trial hard-gate evidence is malformed."
    else:
        gates = None
    if gates is not None:
        if gates["all_passed"] is False:
            return "FAILED", "Search trial hard gates failed."
        return "PASSED", None
    if trial.hard_gate_state == "PASSED":
        return "PASSED", None
    return (
        "NOT_EVALUATED",
        "Search trial hard gates were not explicitly evaluated as passing.",
    )


def evaluate_search_trial_admissibility(
    trial: ResearchSearchTrial,
    *,
    artifact_reachable: bool | None = None,
) -> SearchTrialAdmissibility:
    """Evaluate one trial without strengthening any persisted authority.

    ``artifact_reachable`` is supplied by artifact-backed projections. A value
    of ``None`` keeps the planner/ranking contract usable for in-memory trial
    records and legacy embedded compatibility rows; ``False`` is an explicit
    durable-artifact refusal.
    """
    if trial.status != "COMPLETED":
        return SearchTrialAdmissibility(
            ranking_admissible=False,
            eligibility_state="INELIGIBLE",
            eligibility_reason=(
                trial.error or "Search trial did not reach a completed terminal state."
            ),
            hard_gate_state=(
                "FAILED"
                if trial.status in {"FAILED", "INVALID", "REJECTED"}
                else "NOT_EVALUATED"
            ),
        )
    if trial.execution_state not in {"executed", "reused"}:
        return SearchTrialAdmissibility(
            ranking_admissible=False,
            eligibility_state="INELIGIBLE",
            eligibility_reason="Search trial was not executed or verified-reused.",
            hard_gate_state="NOT_EVALUATED",
        )
    if artifact_reachable is False:
        return SearchTrialAdmissibility(
            ranking_admissible=False,
            eligibility_state="INELIGIBLE",
            eligibility_reason=(
                "Immutable result artifact is unavailable or its identity is stale."
            ),
            hard_gate_state="NOT_EVALUATED",
        )
    result = trial.result_summary
    interval_evidence = result.get("interval_evidence") if isinstance(result, dict) else None
    if isinstance(interval_evidence, dict):
        required_interval = interval_evidence.get("required_interval")
        if not isinstance(required_interval, str) or not required_interval:
            return SearchTrialAdmissibility(
                ranking_admissible=False,
                eligibility_state="INELIGIBLE",
                eligibility_reason=(
                    "Search trial native interval requirement is missing or malformed."
                ),
                hard_gate_state="NOT_EVALUATED",
            )
        interval_decision = classify_interval_evidence(
            interval_evidence, required_interval=required_interval
        )
        if not interval_decision.candidate_eligible:
            return SearchTrialAdmissibility(
                ranking_admissible=False,
                eligibility_state="INELIGIBLE",
                eligibility_reason=interval_decision.reason,
                hard_gate_state="NOT_EVALUATED",
            )
    provenance = result.get("provenance") if isinstance(result, dict) else None
    if not isinstance(provenance, dict) or provenance.get("computed") is not True:
        return SearchTrialAdmissibility(
            ranking_admissible=False,
            eligibility_state="INELIGIBLE",
            eligibility_reason="Search trial provenance is not fully computed.",
            hard_gate_state="NOT_EVALUATED",
        )
    if "unverified_sections" not in provenance:
        unverified: Any = []
    else:
        unverified = provenance["unverified_sections"]
        if not isinstance(unverified, list) or any(
            not isinstance(value, str) for value in unverified
        ):
            return SearchTrialAdmissibility(
                ranking_admissible=False,
                eligibility_state="INELIGIBLE",
                eligibility_reason="Search trial provenance has malformed unverified sections.",
                hard_gate_state="NOT_EVALUATED",
            )
    if unverified:
        detail = (
            ", ".join(unverified)
        )
        return SearchTrialAdmissibility(
            ranking_admissible=False,
            eligibility_state="INELIGIBLE",
            eligibility_reason=(
                "Search trial provenance contains unverified sections: "
                f"{detail}."
            ),
            hard_gate_state="NOT_EVALUATED",
        )
    if trial.planned_build_identity is not None:
        if provenance.get("build_identity") != trial.planned_build_identity:
            return SearchTrialAdmissibility(
                ranking_admissible=False,
                eligibility_state="INELIGIBLE",
                eligibility_reason=(
                    "Search trial source/build identity does not match the reviewed plan."
                ),
                hard_gate_state="NOT_EVALUATED",
            )
        if (
            trial.planned_execution_identity is not None
            and provenance.get("execution_identity")
            != trial.planned_execution_identity
        ):
            return SearchTrialAdmissibility(
                ranking_admissible=False,
                eligibility_state="INELIGIBLE",
                eligibility_reason=(
                    "Search trial execution identity does not match the reviewed plan."
                ),
                hard_gate_state="NOT_EVALUATED",
            )
        if provenance.get("portable_reuse") is not True:
            return SearchTrialAdmissibility(
                ranking_admissible=False,
                eligibility_state="INELIGIBLE",
                eligibility_reason=(
                    "Search trial source/build identity is not portable for reuse."
                ),
                hard_gate_state="NOT_EVALUATED",
            )
    hard_gate_state, gate_reason = _gate_decision(trial)
    if gate_reason is not None:
        return SearchTrialAdmissibility(
            ranking_admissible=False,
            eligibility_state="INELIGIBLE",
            eligibility_reason=gate_reason,
            hard_gate_state=hard_gate_state,
        )
    return SearchTrialAdmissibility(
        ranking_admissible=True,
        eligibility_state="ELIGIBLE",
        eligibility_reason="Search trial passed backend hard gates and provenance checks.",
        hard_gate_state=hard_gate_state,
    )
