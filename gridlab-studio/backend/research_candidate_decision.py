"""Pure, fail-closed policy for ordering one complete Search family.

Evidence is already resolved by backend stores. This module performs no I/O
and has no holdout loader or holdout-value access path.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from backend.research_candidate_evidence import evaluate_gate_matrix
from backend.research_candidate_dsr import evaluate_search_family_dsr
from backend.research_performance_exposure import PerformanceExposureLedger
from backend.research_candidate_ranking import (
    PRACTICAL_EQUIVALENCE_BAND,
    group_candidate_survivors,
    missing_ranking_metrics,
)
from backend.research_candidate_metrics import apply_ticket16_ranking_metrics
from backend.research_search import _metric_value
from backend.schemas import ResearchSearchJob, ResearchSearchTrial
from gridlab.research.candidate_selection import _fold_cycle_provenance_is_valid
from gridlab.research.methodology import independent_fold_local_evidence
from gridlab.research.walk_forward import (
    REQUIRED_HARD_GATE_MANIFEST as TICKET16_GATE_MANIFEST,
    REQUIRED_SECTIONS as TICKET16_REQUIRED_SECTIONS,
    ROLLING_FOLDS,
)


TICKET118_SOURCE_START = datetime(2023, 4, 1, tzinfo=timezone.utc)
TICKET118_DEVELOPMENT_END = datetime(2026, 2, 1, tzinfo=timezone.utc)
TICKET118_SOURCE_END = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _utc_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _ticket118_calendar_reasons(evidence: Mapping[str, Any]) -> list[str]:
    contract = evidence.get("data_window_contract")
    if not isinstance(contract, Mapping):
        return ["Ticket 16 Ticket 118 campaign calendar is missing"]
    source = contract.get("source")
    development = contract.get("development")
    if not isinstance(source, Mapping) or not isinstance(development, Mapping):
        return ["Ticket 16 Ticket 118 campaign calendar boundaries are missing"]

    expected = (
        (source, "start", TICKET118_SOURCE_START, "source start"),
        (source, "end_exclusive", TICKET118_SOURCE_END, "source end"),
        (development, "start", TICKET118_SOURCE_START, "development start"),
        (development, "end_exclusive", TICKET118_DEVELOPMENT_END, "development end"),
    )
    reasons = []
    for section, key, expected_value, label in expected:
        if _utc_datetime(section.get(key)) != expected_value:
            reasons.append(
                f"Ticket 16 {label} does not match the Ticket 118 campaign calendar"
            )
    return reasons


def _at(value: Any, path: str) -> Any:
    current = value
    for part in path.split("."):
        current = current.get(part) if isinstance(current, Mapping) else None
    return current


def _ticket16_gate_passes(
    evidence: Mapping[str, Any], gate: Mapping[str, Any]
) -> tuple[bool, str]:
    value = _at(evidence, str(gate["path"]))
    check = gate.get("check")
    if check == "passed":
        if not isinstance(value, Mapping) or type(value.get("passed")) is not bool:
            return False, "passed field is absent"
        return value["passed"], str(value.get("passed"))
    if check == "fold_cycle_provenance":
        if not isinstance(value, list) or len(value) != ROLLING_FOLDS:
            return False, "rolling fold cycle ledger is incomplete"
        passed = all(_fold_cycle_provenance_is_valid(fold) for fold in value)
        return passed, "passed" if passed else "fold cycle provenance did not pass"
    if check == "computed_provenance":
        provenance = value if isinstance(value, Mapping) else {}
        required = set(provenance.get("required_sections") or [])
        computed = set(provenance.get("computed_sections") or [])
        passed = (
            provenance.get("computed") is True
            and provenance.get("kind") == "COMPUTED"
            and not provenance.get("unverified_sections")
            and required == set(TICKET16_REQUIRED_SECTIONS)
            and computed == set(TICKET16_REQUIRED_SECTIONS)
            and provenance.get("fixture_backed") is not True
        )
        return (
            passed,
            "passed"
            if passed
            else "computed provenance does not satisfy the Ticket 16 manifest",
        )
    if check == "independent_fold_local":
        passed, detail = independent_fold_local_evidence(dict(evidence))
        return passed, detail
    return False, f"unsupported gate check {check!r}"


def _ticket16_reasons(
    artifact: Any,
    *,
    job: ResearchSearchJob,
    trial: ResearchSearchTrial,
    development: Mapping[str, Any],
    exposure_ledger: PerformanceExposureLedger | None = None,
    dsr_result: Mapping[str, Any] | None = None,
) -> list[str]:
    if not isinstance(artifact, Mapping):
        return ["standalone Ticket 16 development evidence is unavailable"]
    expected_identity = {
        "project_id": job.project_id,
        "search_job_id": job.id,
        "trial_ordinal": trial.ordinal,
        "search_family_identity": job.preview.family_identity,
        "candidate_configuration_identity": trial.configuration_identity,
        "engine_configuration_identity": trial.engine_configuration_identity,
        "development_dataset_identity": development.get("derived_dataset_identity"),
        "development_range_identity": development.get("derived_range_identity"),
        "source_dataset_identity": development.get("source_dataset_identity"),
        "source_range_identity": development.get("source_range_identity"),
    }
    reasons = [
        f"Ticket 16 {key} does not match the Search trial/development identity"
        for key, expected in expected_identity.items()
        if artifact.get(key) is None or artifact.get(key) != expected
    ]
    if artifact.get("artifact_kind") != "ticket16-standalone-development/v1":
        reasons.append("evidence is not a standalone Ticket 16 artifact")
    evidence = artifact.get("evidence")
    if (
        artifact.get("data_role") != "development"
        or not isinstance(evidence, Mapping)
        or evidence.get("schema") != "walk-forward-return-activity-evidence/v1"
    ):
        return [*reasons, "Ticket 16 artifact has no verified development evidence"]
    evidence_identity = evidence.get("identity")
    if not isinstance(evidence_identity, Mapping):
        reasons.append("Ticket 16 evidence identity is missing")
    elif evidence_identity.get("development_dataset_identity") != development.get(
        "derived_dataset_identity"
    ):
        reasons.append(
            "Ticket 16 evidence identity does not match resolved derived development data"
        )

    provenance = evidence.get("provenance")
    if not isinstance(provenance, Mapping):
        reasons.append("Ticket 16 provenance is missing")
    else:
        required = set(provenance.get("required_sections") or [])
        computed = set(provenance.get("computed_sections") or [])
        if (
            provenance.get("computed") is not True
            or provenance.get("kind") != "COMPUTED"
            or provenance.get("unverified_sections")
            or required != set(TICKET16_REQUIRED_SECTIONS)
            or computed != set(TICKET16_REQUIRED_SECTIONS)
            or provenance.get("fixture_backed") is True
        ):
            reasons.append("Ticket 16 provenance is incomplete or unverified")
        if provenance.get("development_only") is not True:
            reasons.append("Ticket 16 evidence is not declared development-only")
        if provenance.get("holdout_exposed") is not False:
            reasons.append("Ticket 16 holdout exposure is not explicitly false")
    data_window = evidence.get("data_window_contract")
    reasons.extend(_ticket118_calendar_reasons(evidence))
    derived_window = (
        data_window.get("development") if isinstance(data_window, Mapping) else None
    )
    if not isinstance(derived_window, Mapping):
        reasons.append("Ticket 16 derived development data-window identity is missing")
    elif derived_window.get("dataset_identity") != development.get(
        "derived_dataset_identity"
    ) or derived_window.get("range_identity") != development.get(
        "derived_range_identity"
    ):
        reasons.append(
            "Ticket 16 derived development identity does not match resolved evidence"
        )

    for gate in TICKET16_GATE_MANIFEST:
        passed, detail = _ticket16_gate_passes(evidence, gate)
        if not passed:
            reasons.append(
                f"Ticket 16 gate {gate['name']} failed or is missing: {detail}"
            )

    dsr = (
        dsr_result
        if dsr_result is not None
        else evaluate_search_family_dsr(
            job,
            candidate_ordinal=trial.ordinal,
            ticket16_artifact=artifact,
            exposure_ledger=exposure_ledger,
        )
    )
    reasons.extend(dsr["blockers"])
    return reasons


def _ticket17_reasons(
    evidence: Any,
    *,
    job: ResearchSearchJob,
    trial: ResearchSearchTrial,
    development: Mapping[str, Any],
    ticket16: Any,
) -> list[str]:
    if not isinstance(evidence, Mapping):
        return ["sealed Ticket 17 evidence is unavailable"]
    artifact = evidence.get("artifact")
    binding = evidence.get("binding")
    if not isinstance(artifact, Mapping) or not isinstance(binding, Mapping):
        return ["sealed Ticket 17 artifact or backend binding envelope is unavailable"]
    if artifact.get("schema") != "panel-regime-adverse-evidence/v1":
        return ["Ticket 17 evidence is not a sealed panel-regime-adverse artifact"]
    if evidence.get("job_status") != "COMPLETED" or evidence.get("sealed") is not True:
        reasons = ["Ticket 17 job is not completed with a sealed artifact"]
    else:
        reasons = []

    expected_binding = {
        "project_id": job.project_id,
        "search_job_id": job.id,
        "trial_ordinal": trial.ordinal,
        "search_family_identity": job.preview.family_identity,
        "candidate_configuration_identity": trial.configuration_identity,
        "engine_configuration_identity": trial.engine_configuration_identity,
        "development_dataset_identity": development.get("derived_dataset_identity"),
        "development_range_identity": development.get("derived_range_identity"),
        "source_dataset_identity": development.get("source_dataset_identity"),
        "source_range_identity": development.get("source_range_identity"),
    }
    reasons.extend(
        [
            f"Ticket 17 backend binding {key} does not match the Search trial/development identity"
            for key, expected in expected_binding.items()
            if binding.get(key) is None or binding.get(key) != expected
        ]
    )
    identity = artifact.get("identity")
    if not isinstance(identity, Mapping):
        reasons.append("Ticket 17 artifact identity is missing")
    else:
        ticket16_identity = (
            ticket16.get("execution_configuration_identity")
            if isinstance(ticket16, Mapping)
            else None
        )
        if (
            not ticket16_identity
            or identity.get("execution_configuration_identity") != ticket16_identity
        ):
            reasons.append(
                "Ticket 17 execution configuration identity does not match standalone Ticket 16"
            )
        if identity.get("development_dataset_identity") != development.get(
            "derived_dataset_identity"
        ):
            reasons.append(
                "Ticket 17 development dataset identity does not match selected development data"
            )
    provenance = artifact.get("provenance")
    if (
        not isinstance(provenance, Mapping)
        or provenance.get("computed") is not True
        or provenance.get("unverified_sections")
    ):
        reasons.append("Ticket 17 provenance is incomplete or unverified")
    gates = evaluate_gate_matrix(dict(artifact))
    reasons.extend(
        f"Ticket 17 gate {gate.name} is {gate.status}: {gate.reason}"
        for gate in gates
        if gate.status != "PASSED"
    )
    return reasons


def decide_search_candidates(
    search_job: ResearchSearchJob,
    per_trial_evidence: Mapping[int, Mapping[str, Any]],
    development_identity: Mapping[str, Any],
    *,
    exposure_ledger: PerformanceExposureLedger | None = None,
) -> dict[str, Any]:
    """Apply identity and hard gates, full-family DSR, then canonical ranking.

    Evidence maps contain backend-resolved ``ticket16`` artifacts and
    ``ticket17`` envelopes (sealed artifact plus its durable-job binding).
    The complete Search ledger supplies the family count, including rejected
    or duplicate trials. Extra caller evidence never changes that count.
    """
    if search_job.status != "COMPLETED":
        raise ValueError("Search job must be complete before candidate decisions")
    if development_identity.get("project_id") != search_job.project_id:
        raise ValueError("development identity belongs to another project")
    if development_identity.get("role") != "strict_replay":
        raise ValueError(
            "candidate decision requires the project's strict-replay development selection"
        )
    identity_fields = ("source_dataset_identity", "source_range_identity")
    if any(not development_identity.get(field) for field in identity_fields):
        raise ValueError("source and derived development identities are required")
    if (
        search_job.preview.project_id != search_job.project_id
        or search_job.identity.project != search_job.project_id
        or search_job.identity.family != search_job.preview.family_identity
        or search_job.identity.dataset != search_job.preview.dataset_identity
        or search_job.identity.range != search_job.preview.range_identity
        or development_identity.get("source_dataset_identity")
        != search_job.preview.dataset_identity
        or development_identity.get("source_range_identity")
        != search_job.preview.range_identity
    ):
        raise ValueError(
            "Search family or selected source-data identity is inconsistent"
        )
    if not search_job.trials:
        raise ValueError("complete Search family has no trial ledger")
    ordinals = [trial.ordinal for trial in search_job.trials]
    if len(set(ordinals)) != len(ordinals):
        raise ValueError("Search family contains duplicate trial ordinals")

    family_count = len(search_job.trials)
    unique_trial_count = evaluate_search_family_dsr(
        search_job,
        candidate_ordinal=search_job.trials[0].ordinal,
        ticket16_artifact=None,
        exposure_ledger=exposure_ledger,
    )["nonduplicated_trial_count"]
    derived_identity_available = bool(
        development_identity.get("derived_dataset_identity")
        and development_identity.get("derived_range_identity")
    )
    evaluations: list[dict[str, Any]] = []
    rankable: list[ResearchSearchTrial] = []
    for trial in search_job.trials:
        evidence = per_trial_evidence.get(trial.ordinal, {})
        dsr_result = evaluate_search_family_dsr(
            search_job,
            candidate_ordinal=trial.ordinal,
            ticket16_artifact=evidence.get("ticket16"),
            exposure_ledger=exposure_ledger,
        )
        reasons = list(trial.rejection_reasons)
        binding_errors = evidence.get("binding_errors")
        if isinstance(binding_errors, list):
            reasons.extend(str(reason) for reason in binding_errors if reason)
        if trial.status != "COMPLETED":
            reasons.append(f"Search trial status is {trial.status}")
        if trial.hard_gate_state != "PASSED" or not trial.ranking_eligible:
            reasons.append("Search trial hard gates did not pass")
        ranking_trial = apply_ticket16_ranking_metrics(trial, evidence.get("ticket16"))
        missing_metrics = missing_ranking_metrics(ranking_trial)
        if missing_metrics:
            reasons.append(
                "Candidate ranking evidence is unavailable: "
                + ", ".join(missing_metrics)
            )
        if not development_identity.get("derived_dataset_identity"):
            reasons.append("derived development dataset identity is unavailable")
        if not development_identity.get("derived_range_identity"):
            reasons.append("derived development range identity is unavailable")
        if derived_identity_available:
            reasons.extend(
                _ticket16_reasons(
                    evidence.get("ticket16"),
                    job=search_job,
                    trial=trial,
                    development=development_identity,
                    exposure_ledger=exposure_ledger,
                    dsr_result=dsr_result,
                )
            )
            reasons.extend(
                _ticket17_reasons(
                    evidence.get("ticket17"),
                    job=search_job,
                    trial=trial,
                    development=development_identity,
                    ticket16=evidence.get("ticket16"),
                )
            )
        reasons = list(dict.fromkeys(reasons))
        evaluations.append(
            {
                "ordinal": trial.ordinal,
                "configuration_identity": trial.configuration_identity,
                "eligible": not reasons,
                "reasons": reasons,
                "dsr": dsr_result,
                "trial": trial,
            }
        )
        if not reasons:
            rankable.append(
                ranking_trial.model_copy(
                    update={
                        "hard_gate_state": "PASSED",
                        "ranking_eligible": True,
                    }
                )
            )

    equivalence_groups = group_candidate_survivors(rankable)
    ranked = [trial for group in equivalence_groups for trial in group]
    rank_by_ordinal = {
        trial.ordinal: rank for rank, trial in enumerate(ranked, start=1)
    }
    equivalence_by_ordinal = {}
    visible_group_index = 0
    for group in equivalence_groups:
        if len(group) < 2:
            continue
        visible_group_index += 1
        anchor_values = [
            _metric_value(trial, "median_quarterly_return") for trial in group
        ]
        anchor = max(value for value in anchor_values if value is not None)
        band = f"{(PRACTICAL_EQUIVALENCE_BAND * 100).normalize():g} percentage points"
        summary = (
            f"Median quarterly returns are within {band} of the group's highest return "
            f"({anchor}); candidates in this group are ordered by maximum drawdown, worst quarterly return, "
            "maximum concurrent effective orders, turnover, spacing preference, "
            "then configuration identity."
        )
        for trial in group:
            equivalence_by_ordinal[trial.ordinal] = {
                "group": f"Return-equivalence group {visible_group_index}",
                "summary": summary,
            }
    for item in evaluations:
        item["rank"] = rank_by_ordinal.get(item["ordinal"])
        item["practical_equivalence"] = equivalence_by_ordinal.get(item["ordinal"])
        item.pop("trial")
    evaluations.sort(
        key=lambda item: (item["rank"] is None, item["rank"] or 0, item["ordinal"])
    )
    return {
        "search_job_id": search_job.id,
        "search_family_identity": search_job.preview.family_identity,
        "development_dataset_identity": development_identity.get(
            "derived_dataset_identity"
        ),
        "family_trial_count": family_count,
        "nonduplicated_trial_count": unique_trial_count,
        "inspection_inventory_identity": exposure_ledger.snapshot_identity
        if exposure_ledger
        else None,
        "eligible_candidates": [item for item in evaluations if item["eligible"]],
        "rejected_candidates": [item for item in evaluations if not item["eligible"]],
        "decision_status": "ELIGIBLE" if ranked else "NO_ELIGIBLE_CANDIDATE",
    }
