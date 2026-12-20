"""Backend-owned projections for the Research Studio V2 Results workspace.

The projection reads the existing durable stores.  It does not create a job
store, rank candidates, infer promotion eligibility, or recalculate canonical
engine evidence.  Its only calculations are identified presentation facts such
as a compatible benchmark difference over already-produced backend metrics.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, cast

from pydantic import TypeAdapter

from backend.research_grid_trade_evidence import (
    MAX_EXACT_BARS_PER_REQUEST,
    exact_bar_slice,
)
from backend.schemas import (
    GridTradeExactBar,
    GridTradeSectionUnavailable,
    GridTradeUnavailable,
    ResearchGridTradeBarsComputed,
    ResearchGridTradeBarsUnavailable,
    ResearchGridTradeBarsResponse,
)
from urllib.parse import quote

from backend.benchmark_registry import compare_artifacts
from backend.schemas import (
    ResearchCandidateComparison,
    ResearchCandidateComparisonDimensions,
    ResearchCandidateComparisonExclusion,
    ResearchCandidateComparisonGroup,
    ResearchCandidateComparisonRequest,
    ResearchCandidateComparisonRow,
    ResearchCandidateComparisonReference,
    ResearchBenchmarkJob,
    ResearchResultBenchmarkComparison,
    ResearchResultBenchmarkDifference,
    ResearchResultCandidateSummary,
    ResearchResultCatalogueItem,
    ResearchResultGateState,
    ResearchResultIdentities,
    ResearchResultInventoryContext,
    ResearchResultLifecycle,
    ResearchResultLinks,
    ResearchResultOverview,
    ResearchResultProvenance,
    ResearchResultSectionState,
    ResearchResultSearchSummary,
    ResearchResultTerminalResult,
    ResearchResultsCatalogue,
    ResearchSearchJob,
    ResearchSearchTrial,
    ResearchSelectedResult,
    ResearchResultSectionResponse,
    ResearchGridTradeSectionResponse,
    ResearchResultSectionAnyResponse,
    ResearchResultSectionKey,
    ResearchGenericResultSectionKey,
    ResearchResultJobType,
    GridTradeEvidenceSection,
    GridTradeSectionPayload,
)
from gridlab.data.derived_interval import classify_interval_evidence
from backend.research_artifacts import (
    ResultArtifactIntegrityError,
    _compact_mapping,
    partition_payloads,
    trial_result_id,
)
from backend.research_admissibility import (
    SearchTrialAdmissibility,
    evaluate_search_trial_admissibility,
)
from backend.studio_runs import SqliteStudioRunStore


RESULT_SECTIONS: list[ResearchResultSectionKey] = [
    "overview",
    "grid_and_trades",
    "performance",
    "regimes_and_adaptation",
    "robustness",
    "evidence_and_audit",
    "compare",
]
_GRID_TRADE_PAYLOAD_ADAPTER: TypeAdapter[GridTradeSectionPayload] = TypeAdapter(
    GridTradeSectionPayload
)
GRID_TRADE_EXACT_RANGE_RESPONSE_BYTE_BUDGET = 1024 * 1024
SUPPORTED_JOB_FAMILIES: list[ResearchResultJobType] = [
    "selected_configuration_run",
    "parameter_search_family",
    "benchmark",
]
UNSUPPORTED_JOB_FAMILIES = [
    "legacy_adaptive_research_job",
    "classic_experiments_job",
    "classic_gridlab_run_job",
    "panel_robustness_job",
    "candidate_selection_artifact",
]
LIFECYCLE_VALUES: list[ResearchResultLifecycle] = [
    "running",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
    "partial",
    "stale",
]


class ResultIdentityMismatchError(ValueError):
    """A copied result URL no longer identifies the exact persisted result."""


class StaleResultError(ValueError):
    """The immutable job exists, but its declared result evidence is missing."""


def _ensure_search_job_artifacts(
    job: ResearchSearchJob, store: SqliteStudioRunStore
) -> ResearchSearchJob:
    """Complete a terminal legacy migration before a production Results read."""
    if job.result_storage == "artifacts":
        return job
    if job.status not in {"COMPLETED", "FAILED", "CANCELLED", "RESUMABLE"}:
        raise StaleResultError(
            "the search job is not yet migrated to immutable result artifacts"
        )
    try:
        store.migrate_research_result_payloads(job.id, fail_fast=True)
    except Exception as exc:  # noqa: BLE001
        raise StaleResultError(
            "the search job's immutable result migration could not complete"
        ) from exc
    migrated = store.get_research_search_job_status(job.id)
    if migrated is None or migrated.result_storage != "artifacts":
        raise StaleResultError(
            "the search job's immutable result migration is still pending"
        )
    return migrated


def _legacy_detail_trial(
    job_id: str,
    ordinal: int,
    store: SqliteStudioRunStore,
) -> tuple[ResearchSearchJob, ResearchSearchTrial] | None:
    """Resolve a legacy result only for an explicit compatibility caller."""
    detailed = store.get_research_search_job_details(job_id)
    if detailed is None:
        return None
    trial = next((item for item in detailed.trials if item.ordinal == ordinal), None)
    if trial is None or not isinstance(trial.result, dict):
        return None
    return detailed, trial


def _project_or_error(project_id: str, store: SqliteStudioRunStore):
    project = store.get_project(project_id)
    if project is None:
        raise KeyError(f"research project not found: {project_id}")
    return project


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list_of_strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _job_type(job: ResearchSearchJob) -> ResearchResultJobType:
    return (
        "selected_configuration_run"
        if job.request.execution_mode == "selected_configuration"
        else "parameter_search_family"
    )


def _trial_has_evidence(
    job: ResearchSearchJob,
    trial: ResearchSearchTrial,
    artifact_ordinals: set[int] | None = None,
) -> bool:
    if trial.status != "COMPLETED" or not (
        trial.result_id or trial.artifact_id or trial.result is not None
    ):
        return False
    return (
        job.result_storage != "artifacts"
        or artifact_ordinals is None
        or trial.ordinal in artifact_ordinals
    )


def _build_provenance_fields(job: ResearchSearchJob) -> dict[str, Any]:
    provenance = job.preview.build_provenance or job.identity.build_provenance
    if provenance is None:
        return {}
    return provenance.model_dump(mode="json")


def _execution_path(provenance: dict[str, Any]) -> str | None:
    execution = provenance.get("execution")
    return execution.get("selected_path") if isinstance(execution, dict) else None


def _search_lifecycle(
    job: ResearchSearchJob,
    artifact_ordinals: set[int] | None = None,
) -> ResearchResultLifecycle:
    completed_with_evidence = sum(
        _trial_has_evidence(job, trial, artifact_ordinals) for trial in job.trials
    )
    completed_without_evidence = any(
        trial.status == "COMPLETED"
        and not _trial_has_evidence(job, trial, artifact_ordinals)
        for trial in job.trials
    )
    if job.status in {"QUEUED", "RUNNING", "CANCELLING"}:
        return "running"
    if job.status == "RESUMABLE":
        return "interrupted"
    if job.status == "CANCELLED":
        return "partial" if completed_with_evidence else "cancelled"
    if job.status == "FAILED":
        return "partial" if completed_with_evidence else "failed"
    if completed_without_evidence or not completed_with_evidence:
        return "stale"
    if not job.winner_eligible or any(
        trial.status != "COMPLETED" for trial in job.trials
    ):
        return "partial"
    return "completed"


def _benchmark_lifecycle(job: ResearchBenchmarkJob) -> ResearchResultLifecycle:
    if job.status in {"QUEUED", "RUNNING", "CANCELLING"}:
        return "running"
    if job.status == "RESUMABLE":
        return "interrupted"
    if job.status == "CANCELLED":
        return "cancelled"
    if job.status == "FAILED":
        return "failed"
    if job.artifact is None:
        return "stale"
    return "completed"


def _trial_result_id(job: ResearchSearchJob, trial: ResearchSearchTrial) -> str:
    return trial_result_id(job, trial, trial.result)


def _candidate_links(
    project_id: str,
    job_id: str,
    ordinal: int,
    result_id: str | None,
) -> ResearchResultLinks:
    api = (
        f"/api/studio/research/projects/{quote(project_id, safe='')}/results/"
        f"search-jobs/{quote(job_id, safe='')}/trials/{ordinal}"
    )
    frontend = None
    if result_id is not None:
        frontend = (
            f"#/projects/{quote(project_id, safe='')}/results/search/"
            f"{quote(job_id, safe='')}/trials/{ordinal}"
            f"?result={quote(result_id, safe='')}"
        )
    return ResearchResultLinks(
        project=f"/api/studio/research/projects/{quote(project_id, safe='')}",
        detail=api,
        result=frontend,
    )


def _selected_result_projection_key(
    selection_kind: str,
    job_id: str,
    result_id: str,
    ordinal: int | None = None,
) -> str:
    """Build a stable cache key without changing the immutable result id."""
    ordinal_part = "" if ordinal is None else f":{ordinal}"
    return f"{selection_kind}:{job_id}{ordinal_part}:{result_id}"


def _cached_selected_result(
    project_id: str,
    projection_key: str,
    store: SqliteStudioRunStore,
    *,
    job_id: str,
    result_id: str,
    candidate_ordinal: int | None,
) -> ResearchSelectedResult | None:
    """Return a validated compact projection, never a latest-result fallback."""
    payload = store.get_research_selected_result_projection(project_id, projection_key)
    if payload is None:
        return None
    try:
        selected = ResearchSelectedResult.model_validate_json(payload)
    except ValueError:
        # A partial/corrupt cache entry must never hide the durable source of
        # truth. The caller will rebuild it from the immutable job instead.
        return None
    if (
        selected.project_id != project_id
        or selected.job_id != job_id
        or selected.result_id != result_id
        or selected.candidate_ordinal != candidate_ordinal
    ):
        return None
    return selected


def _project_trial_eligibility(
    trial: ResearchSearchTrial,
    admissibility: SearchTrialAdmissibility,
    *,
    result_id: str | None,
) -> tuple[Literal["ELIGIBLE", "INELIGIBLE", "NOT_EVALUATED"], str, bool]:
    """Project one durable admissibility decision without strengthening it."""
    ranking_eligible = bool(trial.ranking_eligible and admissibility.ranking_admissible)
    if trial.finalist and ranking_eligible and result_id is not None:
        return (
            "ELIGIBLE",
            trial.finalist_rationale
            or "Frozen finalist passed development hard gates.",
            ranking_eligible,
        )
    if trial.finalist:
        reason = (
            admissibility.eligibility_reason
            if not admissibility.ranking_admissible
            else "Backend ranking_eligible is false or exact result evidence is unavailable; this finalist is not admissible."
        )
        return "INELIGIBLE", reason, ranking_eligible
    if not admissibility.ranking_admissible:
        return "INELIGIBLE", admissibility.eligibility_reason, ranking_eligible
    if trial.hard_gate_state == "FAILED" or trial.status in {
        "FAILED",
        "INVALID",
        "DUPLICATE",
        "REJECTED",
    }:
        return (
            "INELIGIBLE",
            trial.error or "This trial did not produce admissible result evidence.",
            ranking_eligible,
        )
    return (
        "NOT_EVALUATED",
        "This discovery/refinement outcome is retained, but is not a frozen finalist.",
        ranking_eligible,
    )


def _candidate_summary(
    job: ResearchSearchJob,
    trial: ResearchSearchTrial,
    *,
    artifact_reachable: bool = True,
) -> ResearchResultCandidateSummary:
    result = _mapping(trial.result_summary)
    engine = _mapping(result.get("engine"))
    metrics = _mapping(engine.get("metrics"))
    has_evidence = _trial_has_evidence(job, trial) and artifact_reachable
    result_id = (
        (trial.result_id or _trial_result_id(job, trial)) if has_evidence else None
    )
    admissibility = evaluate_search_trial_admissibility(
        trial, artifact_reachable=artifact_reachable and has_evidence
    )
    if trial.status == "COMPLETED" and result_id is not None:
        lifecycle: ResearchResultLifecycle = "completed"
    elif trial.status == "COMPLETED":
        lifecycle = "stale"
    elif trial.status == "CANCELLED":
        lifecycle = "cancelled"
    elif trial.status in {"PENDING", "RUNNING"}:
        lifecycle = "running"
    else:
        lifecycle = "failed"
    eligibility_state, eligibility_reason, projected_ranking_eligible = (
        _project_trial_eligibility(trial, admissibility, result_id=result_id)
    )
    return ResearchResultCandidateSummary(
        ordinal=trial.ordinal,
        configuration_identity=trial.configuration_identity,
        result_id=result_id,
        lifecycle=lifecycle,
        eligibility_state=eligibility_state,
        eligibility_reason=eligibility_reason,
        execution_state=trial.execution_state,
        stage=trial.stage,
        evidence_level=trial.evidence_level,
        hard_gate_state=admissibility.hard_gate_state,
        ranking_eligible=projected_ranking_eligible,
        finalist=trial.finalist,
        finalist_rationale=trial.finalist_rationale,
        evidence_stage_identity=trial.evidence_stage_identity,
        finalist_source_ordinal=trial.finalist_source_ordinal,
        net_return=_decimal(metrics.get("total_return")),
        max_drawdown=_decimal(metrics.get("max_drawdown")),
        links=_candidate_links(job.project_id, job.id, trial.ordinal, result_id),
    )


def _search_provenance(
    job: ResearchSearchJob,
    artifact_ordinals: set[int] | None = None,
) -> ResearchResultProvenance:
    completed_results = [
        _mapping(trial.result_summary)
        for trial in job.trials
        if _trial_has_evidence(job, trial, artifact_ordinals)
    ]
    provenances = [_mapping(result.get("provenance")) for result in completed_results]
    required_sections: list[str] = []
    unverified_sections: list[str] = []
    limitations: list[str] = []
    for provenance, result in zip(provenances, completed_results):
        for value in _list_of_strings(provenance.get("required_sections")):
            if value not in required_sections:
                required_sections.append(value)
        for value in _list_of_strings(provenance.get("unverified_sections")):
            if value not in unverified_sections:
                unverified_sections.append(value)
        for value in _list_of_strings(result.get("warnings")):
            if value not in limitations:
                limitations.append(value)
    schema_identity = next(
        (
            result.get("schema_version")
            for result in completed_results
            if isinstance(result.get("schema_version"), str)
        ),
        None,
    )
    build_provenance = _build_provenance_fields(job)
    first_provenance = provenances[0] if provenances else {}
    if not build_provenance:
        limitations.append("Legacy evidence has no reconstructible build provenance.")
    elif build_provenance.get("portable_reuse") is not True:
        limitations.extend(
            item
            for item in build_provenance.get("limitations", [])
            if item not in limitations
        )
    return ResearchResultProvenance(
        computed=bool(provenances)
        and all(bool(provenance.get("computed", False)) for provenance in provenances),
        source=(
            "canonical_search_trial"
            if completed_results
            and build_provenance
            and all(
                provenance.get("portable_reuse") is True for provenance in provenances
            )
            else "legacy_unqualified_search_trial"
            if completed_results
            else "durable_search_job"
        ),
        schema_identity=schema_identity,
        required_sections=required_sections,
        unverified_sections=unverified_sections,
        limitations=limitations,
        build_identity=first_provenance.get(
            "build_identity",
            build_provenance.get("build_identity", job.identity.build_identity),
        ),
        source_revision=first_provenance.get(
            "source_revision", build_provenance.get("source_revision")
        ),
        source_status=first_provenance.get(
            "source_status", build_provenance.get("source_status")
        ),
        source_tree_identity=first_provenance.get(
            "source_tree_identity", build_provenance.get("source_tree_identity")
        ),
        dependency_lock_identity=first_provenance.get(
            "dependency_lock_identity", build_provenance.get("dependency_lock_identity")
        ),
        evidence_schema_identity=first_provenance.get(
            "evidence_schema_identity", build_provenance.get("evidence_schema_identity")
        ),
        execution_identity=first_provenance.get(
            "execution_identity", build_provenance.get("execution_identity")
        ),
        portable_reuse=first_provenance.get(
            "portable_reuse", build_provenance.get("portable_reuse")
        ),
    )


def _search_catalogue_item(
    job: ResearchSearchJob, store: SqliteStudioRunStore
) -> ResearchResultCatalogueItem:
    # Catalogue reads intentionally remain summary-only.  Artifact envelope
    # verification happens at publication/reuse and on explicit result reads;
    # opening partitions here would violate the bounded Results contract.
    artifact_ordinals = (
        store.get_research_search_trial_artifact_reachability(job.id)
        if job.result_storage == "artifacts"
        else None
    )
    candidates = [
        _candidate_summary(
            job,
            trial,
            artifact_reachable=(
                artifact_ordinals is None or trial.ordinal in artifact_ordinals
            ),
        )
        for trial in job.trials
    ]
    has_openable_candidate = any(item.result_id is not None for item in candidates)
    lifecycle = _search_lifecycle(job, artifact_ordinals)
    failure_reason = job.error
    if lifecycle == "stale":
        failure_reason = (
            "Completed search evidence is missing from its immutable trial record."
        )
    elif job.status == "RESUMABLE" and not failure_reason:
        failure_reason = (
            "This search was interrupted at a durable checkpoint and can be resumed "
            "without replacing its completed trial evidence."
        )
    elif job.status == "CANCELLED" and not failure_reason:
        failure_reason = (
            "This search was cancelled. Any completed trial evidence remains inspectable, "
            "but the family is not a completed search."
        )
    elif lifecycle == "partial" and not failure_reason:
        failure_reason = (
            "This search family is partial: not every declared trial produced "
            "admissible completed evidence. Review each trial before using it."
        )
    detail = f"/api/studio/research/projects/{quote(job.project_id, safe='')}/search/jobs/{quote(job.id, safe='')}"
    stage_policy = job.preview.stage_policy
    is_staged_search = (
        job.request.execution_mode == "parameter_search"
        and job.preview.deterministic_policy == "deterministic_staged_search/v1"
        and bool(stage_policy)
    )
    selection_metric_identity = (
        stage_policy.get("selection_metric_identity")
        if (
            is_staged_search
            and isinstance(stage_policy.get("selection_metric_identity"), str)
        )
        else None
    )
    candidate_ordering: Literal[
        "trial_ordinal_no_ranking",
        "staged_hard_gated_ranking/v1",
        "staged_hard_gated_ranking/v2",
    ] = "trial_ordinal_no_ranking"
    if is_staged_search:
        candidate_ordering = (
            "staged_hard_gated_ranking/v2"
            if stage_policy.get("version") == "deterministic-staged-search/v2"
            else "staged_hard_gated_ranking/v1"
        )
    return ResearchResultCatalogueItem(
        job_id=job.id,
        job_type=_job_type(job),
        result_type="search_candidate" if has_openable_candidate else "search_family",
        lifecycle=lifecycle,
        source_status=job.status,
        created_at=job.created_at,
        updated_at=job.updated_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        progress=job.progress,
        phase=job.phase,
        failure_reason=failure_reason,
        identities=ResearchResultIdentities(
            project=job.project_id,
            job=job.id,
            family=job.identity.family,
            configuration=job.identity.configuration,
            dataset=job.identity.dataset,
            range=job.identity.range,
            benchmark=job.identity.benchmark,
            engine=job.identity.engine_identity,
            build=job.identity.build_identity,
            source_revision=_build_provenance_fields(job).get("source_revision"),
            source_status=_build_provenance_fields(job).get("source_status"),
            source_tree_identity=_build_provenance_fields(job).get(
                "source_tree_identity"
            ),
            dependency_lock_identity=_build_provenance_fields(job).get(
                "dependency_lock_identity"
            ),
            execution=_execution_path(_build_provenance_fields(job)),
            execution_identity=_build_provenance_fields(job).get("execution_identity"),
            portable_reuse=_build_provenance_fields(job).get("portable_reuse"),
        ),
        provenance=_search_provenance(job, artifact_ordinals),
        search_summary=ResearchResultSearchSummary(
            execution_mode=job.request.execution_mode,
            fixed_assumptions=job.preview.fixed_parameters,
            benchmark_identity=job.preview.benchmark_identity,
            candidate_ordering=candidate_ordering,
            selection_metric_identity=selection_metric_identity,
            planned_trials=job.planned_trials,
            evaluated_trials=job.completed_trials + job.failed_trials,
            completed_trials=job.completed_trials,
            failed_trials=job.failed_trials,
            executed_trials=job.executed_trials,
            reused_trials=job.reused_trials,
            rejected_trials=job.rejected_trials,
            duplicate_trials=job.duplicate_trials,
            invalid_trials=job.invalid_trials,
            stage_summary={
                "current_stage": job.stage,
                "stage_index": job.stage_index,
                "stage_progress": job.stage_progress,
                "consumed_budget": job.consumed_budget,
                "remaining_budget": job.remaining_budget,
                "neighborhood_decisions": job.neighborhood_decisions,
            }
            if (is_staged_search)
            else {},
            finalist_count=len(job.finalist_ordinals),
            finalist_identities=list(job.finalist_identities),
            finalist_rationale=list(job.finalist_rationale),
            holdout_exposed=False,
        ),
        candidates=candidates,
        links=ResearchResultLinks(
            project=f"/api/studio/research/projects/{quote(job.project_id, safe='')}",
            detail=detail,
        ),
    )


def _benchmark_catalogue_item(job: ResearchBenchmarkJob) -> ResearchResultCatalogueItem:
    artifact = job.artifact
    lifecycle = _benchmark_lifecycle(job)
    artifact_id = artifact.artifact_id if artifact else None
    frontend = (
        f"#/projects/{quote(job.request.project_id, safe='')}/results/benchmark/"
        f"{quote(job.id, safe='')}?artifact={quote(artifact_id, safe='')}"
        if artifact_id
        else None
    )
    provenance = artifact.provenance if artifact else None
    return ResearchResultCatalogueItem(
        job_id=job.id,
        job_type="benchmark",
        result_type="benchmark_artifact" if artifact else "none",
        lifecycle=lifecycle,
        source_status=job.status,
        created_at=job.created_at,
        updated_at=job.updated_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        progress=job.progress,
        phase=job.phase,
        failure_reason=(
            "Completed benchmark artifact is missing from its immutable job record."
            if lifecycle == "stale"
            else job.error
        ),
        identities=ResearchResultIdentities(
            project=job.request.project_id,
            job=job.id,
            result=artifact_id,
            configuration=job.request.configuration_identity,
            dataset=job.identity.dataset,
            range=job.identity.range,
            engine=job.identity.engine,
            build=job.identity.build,
            schema_identity=job.identity.schema_identity,
        ),
        provenance=ResearchResultProvenance(
            computed=bool(provenance and provenance.computed),
            source=provenance.source if provenance else "durable_benchmark_job",
            schema_identity=job.identity.schema_identity,
            unverified_sections=list(provenance.unverified_sections)
            if provenance
            else [],
            limitations=list(provenance.limitations) if provenance else [],
        ),
        links=ResearchResultLinks(
            project=f"/api/studio/research/projects/{quote(job.request.project_id, safe='')}",
            detail=(
                f"/api/studio/research/benchmarks/jobs/{quote(job.id, safe='')}"
                f"?project_id={quote(job.request.project_id, safe='')}"
            ),
            result=frontend,
        ),
    )


def build_results_catalogue(
    project_id: str, store: SqliteStudioRunStore
) -> ResearchResultsCatalogue:
    """Aggregate project-owned immutable work without changing its family."""
    project = _project_or_error(project_id, store)
    items = [
        _search_catalogue_item(job, store)
        for job in store.list_research_search_job_summaries(project_id)
    ]
    items.extend(
        _benchmark_catalogue_item(job) for job in store.list_benchmark_jobs(project_id)
    )
    items.sort(
        key=lambda item: (
            -item.updated_at.timestamp(),
            item.job_type,
            item.job_id,
        )
    )
    return ResearchResultsCatalogue(
        project_id=project.id,
        project_revision=project.revision,
        generated_at=datetime.now(timezone.utc),
        items=items,
        supported_job_families=SUPPORTED_JOB_FAMILIES,
        unsupported_job_families=UNSUPPORTED_JOB_FAMILIES,
        lifecycle_values=LIFECYCLE_VALUES,
        sort_fields=["updated_at", "created_at", "job_type", "lifecycle"],
    )


def _benchmark_comparison(
    job: ResearchSearchJob,
    candidate_net_return: Decimal | None,
    store: SqliteStudioRunStore,
    *,
    interval_evidence: dict[str, Any] | None = None,
) -> ResearchResultBenchmarkComparison:
    if interval_evidence is not None:
        required_interval = interval_evidence.get("required_interval")
        if not isinstance(required_interval, str) or not required_interval:
            reason = "candidate interval evidence has no native interval requirement."
        else:
            decision = classify_interval_evidence(
                interval_evidence, required_interval=required_interval
            )
            reason = decision.reason if not decision.comparison_compatible else ""
        if reason:
            return ResearchResultBenchmarkComparison(
                compatible=False,
                mismatches={"interval": [reason]},
                reason=(f"Benchmark comparison is unavailable because {reason}"),
            )
    selection_id = job.preview.benchmark_identity
    if not selection_id:
        return ResearchResultBenchmarkComparison(
            compatible=False,
            mismatches={"availability": ["no_benchmark_selection"]},
            reason="No benchmark selection was sealed into this search family.",
        )
    selection = store.get_benchmark_selection(selection_id)
    if selection is None or selection.project_id != job.project_id:
        return ResearchResultBenchmarkComparison(
            compatible=False,
            mismatches={"availability": [selection_id]},
            reason="The exact benchmark selection sealed into this search is unavailable.",
        )
    all_artifacts = store.list_benchmark_artifacts(job.project_id)
    artifact_by_reference = {
        reference: artifact
        for artifact in all_artifacts
        if artifact.request is not None
        and artifact.request.project_id == job.project_id
        for reference in (artifact.artifact_id, artifact.identity.cache_key)
    }
    selected = [
        artifact_by_reference[reference]
        for reference in selection.artifact_ids
        if reference in artifact_by_reference
    ]
    related_jobs = [
        item
        for item in store.list_benchmark_jobs(job.project_id)
        if item.request.project_id == job.project_id
        and item.identity.cache_key in selection.artifact_ids
    ]
    comparison = compare_artifacts(
        selected,
        required_artifact_ids=selection.artifact_ids,
        jobs=related_jobs,
    )
    if not comparison["comparable"]:
        return ResearchResultBenchmarkComparison(
            compatible=False,
            mismatches=comparison["mismatches"],
            reason="Benchmark differences are hidden because the backend found incompatible or incomplete evidence.",
        )
    differences: list[ResearchResultBenchmarkDifference] = []
    if candidate_net_return is not None:
        for artifact in selected:
            benchmark_return = artifact.metrics.total_return
            if benchmark_return is None:
                continue
            difference = candidate_net_return - benchmark_return
            differences.append(
                ResearchResultBenchmarkDifference(
                    benchmark_artifact_id=artifact.artifact_id,
                    benchmark_kind=artifact.benchmark_kind,
                    benchmark_net_return=benchmark_return,
                    candidate_net_return=candidate_net_return,
                    net_return_difference=difference,
                    display_difference=f"{difference * Decimal('100'):+.2f} percentage points",
                )
            )
    return ResearchResultBenchmarkComparison(
        compatible=True,
        differences=differences,
        reason=(
            "Compatible benchmark differences are diagnostic only; candidate hard gates and ranking remain unevaluated."
        ),
    )


def _terminal_result(value: Any) -> ResearchResultTerminalResult:
    terminal = _mapping(value)
    return ResearchResultTerminalResult(
        status=str(terminal.get("terminal_disposal_status", "unavailable")),
        final_base_holdings=_decimal(terminal.get("final_base_holdings")),
        final_base_holdings_status=(
            terminal.get("final_base_holdings_status")
            if isinstance(terminal.get("final_base_holdings_status"), str)
            else None
        ),
        terminal_disposal_wave_id=(
            terminal.get("terminal_disposal_wave_id")
            if isinstance(terminal.get("terminal_disposal_wave_id"), str)
            else None
        ),
        disposed_base_quantity=_decimal(terminal.get("disposed_base_quantity")),
        disposal_quote_proceeds=_decimal(terminal.get("disposal_quote_proceeds")),
    )


def _display_percent(value: Decimal | None) -> str:
    return "Unavailable" if value is None else f"{value * Decimal('100'):.2f}%"


def _display_number(value: Decimal | None) -> str:
    return "Unavailable" if value is None else format(value, "f")


def build_benchmark_result(
    project_id: str,
    job_id: str,
    store: SqliteStudioRunStore,
    *,
    expected_artifact_id: str | None = None,
) -> ResearchSelectedResult:
    """Open one project-owned benchmark artifact without changing its family."""
    project = _project_or_error(project_id, store)
    if expected_artifact_id is not None:
        cached = _cached_selected_result(
            project_id,
            _selected_result_projection_key("benchmark", job_id, expected_artifact_id),
            store,
            job_id=job_id,
            result_id=expected_artifact_id,
            candidate_ordinal=None,
        )
        if cached is not None:
            return cached
    job = store.get_benchmark_job(job_id)
    if job is None or job.request.project_id != project.id:
        raise KeyError("research benchmark job not found")
    artifact = job.artifact
    if artifact is None:
        raise StaleResultError(
            "the exact benchmark job exists, but its immutable artifact is unavailable"
        )
    if (
        expected_artifact_id is not None
        and expected_artifact_id != artifact.artifact_id
    ):
        raise ResultIdentityMismatchError(
            "copied benchmark artifact identity does not match the persisted job"
        )
    metrics = artifact.metrics
    terminal_disposal = metrics.terminal_disposal
    terminal = ResearchResultTerminalResult(
        status=terminal_disposal.status.lower() if terminal_disposal else "unavailable",
        final_base_holdings=metrics.final_base_holdings,
        final_base_holdings_status=(
            "no_remaining_base_holdings"
            if metrics.final_base_holdings == Decimal("0")
            else "retained_base_holdings"
            if metrics.final_base_holdings is not None
            else None
        ),
        disposed_base_quantity=(
            terminal_disposal.base_quantity if terminal_disposal else None
        ),
        disposal_quote_proceeds=(
            terminal_disposal.net_quote_proceeds if terminal_disposal else None
        ),
    )
    limitations = [
        *artifact.provenance.limitations,
        "This record is a benchmark artifact, not a regime-aware candidate or promotion decision.",
        "Interactive grid/trade, robustness, and candidate handoff evidence are unavailable for this result family.",
    ]
    overview = ResearchResultOverview(
        net_return=metrics.total_return,
        final_equity=metrics.final_equity,
        max_drawdown=metrics.max_drawdown,
        fees_paid=metrics.fees_paid,
        completed_paired_cycles=None,
        terminal_result=terminal,
        inventory=ResearchResultInventoryContext(
            quote_asset=metrics.quote_asset or job.request.allocation.quote_asset,
            base_asset=job.request.allocation.base_asset,
            initial_quote_allocation=job.request.allocation.quote,
            final_base_holdings=metrics.final_base_holdings,
            final_quote_equity=metrics.final_equity,
            accounting_basis=(
                "Immutable benchmark accounting; this artifact is never merged with a primary run or another symbol."
            ),
        ),
        hard_gate_state=ResearchResultGateState(
            outcome="NOT_EVALUATED",
            reason="Candidate hard gates do not apply to a standalone benchmark artifact.",
            blocking=True,
        ),
        display={
            "net_return": _display_percent(metrics.total_return),
            "final_equity": _display_number(metrics.final_equity),
            "max_drawdown": _display_percent(metrics.max_drawdown),
            "fees_paid": _display_number(metrics.fees_paid),
            "completed_paired_cycles": "Not applicable",
        },
        limitations=limitations,
    )
    comparison = ResearchResultBenchmarkComparison(
        compatible=False,
        mismatches={"result_family": ["benchmark_artifact"]},
        reason="Open a compatible regime-aware result to view backend-approved benchmark differences.",
    )
    frontend = (
        f"#/projects/{quote(project.id, safe='')}/results/benchmark/"
        f"{quote(job.id, safe='')}?artifact={quote(artifact.artifact_id, safe='')}"
    )
    links = ResearchResultLinks(
        project=f"/api/studio/research/projects/{quote(project.id, safe='')}",
        detail=(
            f"/api/studio/research/projects/{quote(project.id, safe='')}/results/"
            f"benchmark-jobs/{quote(job.id, safe='')}"
        ),
        result=frontend,
    )
    section_states = [
        ResearchResultSectionState(
            key="overview",
            label="Overview",
            status="available",
            reason="Backend-produced benchmark metrics and accounting are available.",
        ),
        ResearchResultSectionState(
            key="grid_and_trades",
            label="Grid & trades",
            status="unavailable",
            reason="This benchmark artifact has no Ticket 58 interactive candidate explorer.",
        ),
        ResearchResultSectionState(
            key="performance",
            label="Performance",
            status="available",
            reason="Immutable benchmark performance metrics are available.",
        ),
        ResearchResultSectionState(
            key="regimes_and_adaptation",
            label="Regimes & adaptation",
            status="unavailable",
            reason="Regime-aware adaptation evidence does not apply to this benchmark artifact.",
        ),
        ResearchResultSectionState(
            key="robustness",
            label="Robustness",
            status="unavailable",
            reason="No composed robustness artifact is bound to this benchmark result.",
        ),
        ResearchResultSectionState(
            key="evidence_and_audit",
            label="Evidence & audit",
            status="available",
            reason="Benchmark identity and provenance are available.",
        ),
        ResearchResultSectionState(
            key="compare",
            label="Compare",
            status="unavailable",
            reason=comparison.reason,
        ),
    ]
    selected = ResearchSelectedResult(
        result_id=artifact.artifact_id,
        project_id=project.id,
        job_id=job.id,
        job_type="benchmark",
        source_status=job.status,
        lifecycle=_benchmark_lifecycle(job),
        candidate_ordinal=None,
        identities=ResearchResultIdentities(
            project=project.id,
            job=job.id,
            result=artifact.artifact_id,
            configuration=job.request.configuration_identity,
            dataset=artifact.identity.dataset,
            range=artifact.identity.range,
            engine=artifact.identity.engine,
            build=artifact.identity.build,
            schema_identity=artifact.identity.schema_identity,
        ),
        search_parameters={},
        fixed_assumptions={
            "allocation": job.request.allocation.model_dump(mode="json"),
            "costs": job.request.costs.model_dump(mode="json"),
            "execution": job.request.execution.model_dump(mode="json"),
            "venue": job.request.venue.model_dump(mode="json"),
        },
        configuration_summary={"Benchmark kind": artifact.benchmark_kind},
        overview=overview,
        benchmark_comparison=comparison,
        provenance=ResearchResultProvenance(
            computed=artifact.provenance.computed,
            source=artifact.provenance.source,
            schema_identity=artifact.identity.schema_identity,
            unverified_sections=artifact.provenance.unverified_sections,
            limitations=artifact.provenance.limitations,
        ),
        sections=RESULT_SECTIONS,
        section_states=section_states,
        limitations=limitations,
        links=links,
    )
    store.save_research_selected_result_projection(
        project.id,
        job.id,
        artifact.artifact_id,
        _selected_result_projection_key("benchmark", job.id, artifact.artifact_id),
        selected.model_dump_json(),
    )
    return selected


def build_search_trial_result(
    project_id: str,
    job_id: str,
    ordinal: int,
    store: SqliteStudioRunStore,
    *,
    expected_result_id: str | None = None,
    allow_legacy_compatibility: bool = False,
) -> ResearchSelectedResult:
    """Open one exact immutable search trial without latest-result fallback.

    Production callers migrate a terminal legacy row before reading it.  The
    compatibility flag is reserved for direct callers that explicitly accept
    the preserved legacy source adapter.
    """
    project = _project_or_error(project_id, store)
    job = store.get_research_search_job_operator_status(job_id)
    if job is None or job.project_id != project.id:
        raise KeyError("research search job not found")
    compatibility_detail = None
    if job.result_storage != "artifacts":
        if allow_legacy_compatibility:
            compatibility_detail = _legacy_detail_trial(job_id, ordinal, store)
        else:
            job = _ensure_search_job_artifacts(job, store)
    trial = (
        next((item for item in job.trials if item.ordinal == ordinal), None)
        if compatibility_detail is not None
        else store.get_research_search_trial(job_id, ordinal)
    )
    if trial is None:
        raise KeyError("research search trial not found")
    if compatibility_detail is None:
        job = job.model_copy(update={"trials": [trial]})
    result_id = trial.result_id or (
        _trial_result_id(*compatibility_detail)
        if compatibility_detail is not None
        else _trial_result_id(job, trial)
    )
    if expected_result_id is not None and expected_result_id != result_id:
        raise ResultIdentityMismatchError(
            "copied result identity does not match the persisted search trial"
        )

    artifact_envelope: dict[str, Any] | None = None
    if trial.artifact_id and job.result_storage == "artifacts":
        # Even a projection-cache hit verifies the overview partition before
        # presenting it.  Corruption can therefore never be hidden by a warm
        # Results projection cache.
        artifact_envelope = store.get_research_search_trial_artifact(
            project.id,
            job.id,
            ordinal,
            "overview",
            expected_result_id=result_id,
        )
        identities = artifact_envelope["identities"]
        if any(
            (
                identities.get("configuration") != trial.configuration_identity,
                identities.get("dataset") != job.identity.dataset,
                identities.get("range") != job.identity.range,
                identities.get("benchmark") != job.identity.benchmark,
                identities.get("engine") != job.identity.engine_identity,
                identities.get("build") != job.identity.build_identity,
            )
        ):
            raise ResultArtifactIntegrityError(
                "immutable result artifact identities do not match the search job"
            )
        if (
            trial.artifact_digest != artifact_envelope["manifest_digest"]
            or trial.artifact_byte_length != artifact_envelope["artifact_byte_length"]
        ):
            raise ResultArtifactIntegrityError(
                "immutable result artifact summary does not match its manifest"
            )
    admissibility = evaluate_search_trial_admissibility(
        trial,
        artifact_reachable=(
            artifact_envelope is not None or compatibility_detail is not None
        ),
    )
    eligibility_state, eligibility_reason, projected_ranking_eligible = (
        _project_trial_eligibility(trial, admissibility, result_id=result_id)
    )
    if expected_result_id is not None:
        cached = _cached_selected_result(
            project_id,
            _selected_result_projection_key(
                "search", job_id, expected_result_id, ordinal
            ),
            store,
            job_id=job_id,
            result_id=expected_result_id,
            candidate_ordinal=ordinal,
        )
        if (
            cached is not None
            and cached.hard_gate_state == admissibility.hard_gate_state
            and cached.eligibility_state == eligibility_state
            and cached.eligibility_reason == eligibility_reason
            and cached.ranking_eligible == projected_ranking_eligible
        ):
            return cached

    if trial.status != "COMPLETED" or (
        artifact_envelope is None and compatibility_detail is None
    ):
        raise StaleResultError(
            "the exact search trial exists, but its immutable completed evidence is unavailable"
        )
    if artifact_envelope is None:
        if compatibility_detail is None:
            raise StaleResultError(
                "the exact search trial exists, but its immutable completed evidence is unavailable"
            )
        detailed, detailed_trial = compatibility_detail
        result = _mapping(detailed_trial.result)
    else:
        result = _mapping(artifact_envelope["payload"])
    engine = _mapping(result.get("engine"))
    metrics = _mapping(engine.get("metrics"))
    submitted = _mapping(result.get("submitted_configuration"))
    provenance_value = _mapping(result.get("provenance"))
    build_provenance = _build_provenance_fields(job)
    paired_cycles = _mapping(result.get("paired_cycles"))
    terminal = _terminal_result(result.get("terminal_disposal"))
    net_return = _decimal(metrics.get("total_return"))
    final_equity = _decimal(engine.get("final_equity"))
    max_drawdown = _decimal(metrics.get("max_drawdown"))
    fees_paid = _decimal(engine.get("fees_paid"))
    completed_cycles = paired_cycles.get("completed_cycle_count")
    if not isinstance(completed_cycles, int) or completed_cycles < 0:
        completed_cycles = None
    if admissibility.hard_gate_state == "PASSED":
        hard_gate = ResearchResultGateState(
            outcome="PASSED",
            reason="Backend hard gates passed on the sealed development evidence.",
            blocking=False,
        )
    elif admissibility.hard_gate_state == "FAILED":
        hard_gate = ResearchResultGateState(
            outcome="FAILED",
            reason=admissibility.eligibility_reason,
            blocking=True,
        )
    else:
        hard_gate = ResearchResultGateState(
            outcome="NOT_EVALUATED",
            reason=admissibility.eligibility_reason,
            blocking=True,
        )
    warnings = _list_of_strings(result.get("warnings"))
    limitations = [
        *warnings,
        "Candidate eligibility is backend-owned; this record is only a finalist when its sealed trial says so.",
    ]
    drawdown_policy = metrics.get("drawdown_policy_identity")
    if isinstance(drawdown_policy, str):
        limitations.append(
            "Maximum drawdown starts from the opening allocation and marks equity at "
            f"ordered replay prices and fills ({drawdown_policy})."
        )
        if metrics.get("intrabar_order_ambiguous") is True:
            limitations.append(
                "The replay assumes high before low while inventory is stable. "
                "During a candle with an intrabar fill, it uses the open, fills and close "
                "because the extrema cannot be assigned to the inventory before or after the fill."
            )
    elif max_drawdown is not None:
        limitations.append(
            "This historical drawdown has no recorded causal marking policy."
        )
    interval_evidence = _mapping(result.get("interval_evidence")) or _mapping(
        _mapping(result.get("dataset")).get("interval_evidence")
    )
    if not interval_evidence:
        interval_evidence = _compact_mapping(
            _mapping(result.get("dataset")),
            (
                "required_interval",
                "dataset_identity",
                "range_identity",
                "source_dataset_identity",
                "source_range_identity",
                "source_interval",
                "replay_interval",
                "target_interval",
            ),
        )
    comparison = _benchmark_comparison(
        job,
        net_return,
        store,
        interval_evidence=interval_evidence or None,
    )
    if not comparison.compatible:
        limitations.append(comparison.reason)
    dataset = _mapping(result.get("dataset"))
    sealed_selection = _mapping(dataset.get("selection"))
    sealed_dataset = _mapping(sealed_selection.get("dataset")) or sealed_selection
    snapshot = _mapping(dataset.get("snapshot"))
    quote_asset = next(
        (
            value
            for value in (
                sealed_dataset.get("quote_asset"),
                snapshot.get("quote_asset"),
            )
            if isinstance(value, str) and value
        ),
        None,
    )
    base_asset = next(
        (
            value
            for value in (
                sealed_dataset.get("base_asset"),
                _mapping(sealed_dataset.get("symbol_metadata")).get("base_asset"),
                snapshot.get("base_asset"),
                _mapping(snapshot.get("symbol_metadata")).get("base_asset"),
            )
            if isinstance(value, str) and value
        ),
        None,
    )
    allocation = _decimal(engine.get("initial_cash"))
    excess = _decimal(metrics.get("return_over_buy_hold"))
    trades = _decimal(metrics.get("n_trades"))
    if trades is not None and trades <= 1:
        limitations.append(
            "At most one closed trade was observed. This run cannot establish repeatability."
        )
    overview = ResearchResultOverview(
        net_return=net_return,
        final_equity=final_equity,
        max_drawdown=max_drawdown,
        fees_paid=fees_paid,
        completed_paired_cycles=completed_cycles,
        terminal_result=terminal,
        inventory=ResearchResultInventoryContext(
            quote_asset=quote_asset,
            base_asset=base_asset,
            initial_quote_allocation=_decimal(engine.get("initial_cash")),
            final_base_holdings=terminal.final_base_holdings,
            final_quote_equity=final_equity,
            accounting_basis=(
                "Canonical engine evidence: final equity is quote-valued; retained base holdings remain explicit and are not merged with unrelated runs."
            ),
        ),
        hard_gate_state=hard_gate,
        display={
            "net_return": _display_percent(net_return),
            "net_pnl": _display_number(
                final_equity - allocation
                if final_equity is not None and allocation is not None
                else None
            ),
            "closed_trades": _display_number(trades),
            "realized_pnl": _display_number(_decimal(metrics.get("realized_pnl"))),
            "average_utilization": _display_percent(
                _decimal(metrics.get("avg_capital_utilization"))
            ),
            "fee_free_hold": _display_percent(
                net_return - excess
                if net_return is not None and excess is not None
                else None
            ),
            "excess_over_hold": _display_percent(excess),
            "final_equity": _display_number(final_equity),
            "max_drawdown": _display_percent(max_drawdown),
            **(
                {"drawdown_policy_identity": drawdown_policy}
                if isinstance(drawdown_policy, str)
                else {}
            ),
            "fees_paid": _display_number(fees_paid),
            "completed_paired_cycles": (
                str(completed_cycles) if completed_cycles is not None else "Unavailable"
            ),
        },
        limitations=limitations,
    )
    section_states = [
        ResearchResultSectionState(
            key="overview",
            label="Overview",
            status="available",
            reason="Backend-produced headline, accounting, gate, and limitation evidence.",
        ),
        ResearchResultSectionState(
            key="grid_and_trades",
            label="Grid & trades",
            status="available"
            if _grid_trade_state(trial.result_summary)[0] == "computed"
            else "unavailable",
            reason=_grid_trade_state(trial.result_summary)[1],
        ),
        ResearchResultSectionState(
            key="performance",
            label="Performance",
            status="available" if metrics else "unavailable",
            reason="Canonical engine metrics are available."
            if metrics
            else "No canonical performance metric block is present.",
        ),
        ResearchResultSectionState(
            key="regimes_and_adaptation",
            label="Regimes & adaptation",
            status="summary_only"
            if trial.result_summary.get("has_regime_evidence") or result.get("epochs")
            else "unavailable",
            reason="Contracted regime events and posture intervals are preserved in a lazy artifact partition."
            if trial.result_summary.get("has_regime_evidence") or result.get("epochs")
            else "No epoch evidence is present in this result.",
        ),
        ResearchResultSectionState(
            key="robustness",
            label="Robustness",
            status="unavailable",
            reason="Review this candidate's robustness evidence in the candidate evidence panel.",
        ),
        ResearchResultSectionState(
            key="evidence_and_audit",
            label="Evidence & audit",
            status="available",
            reason="Immutable identities and backend provenance are available.",
        ),
        ResearchResultSectionState(
            key="compare",
            label="Compare",
            status="available" if comparison.compatible else "unavailable",
            reason=comparison.reason,
        ),
    ]
    links = _candidate_links(project.id, job.id, trial.ordinal, result_id)
    selected = ResearchSelectedResult(
        result_id=result_id,
        project_id=project.id,
        job_id=job.id,
        job_type=_job_type(job),
        source_status=job.status,
        lifecycle=_search_lifecycle(job),
        candidate_ordinal=trial.ordinal,
        evidence_level=trial.evidence_level,
        finalist=trial.finalist,
        evidence_stage_identity=trial.evidence_stage_identity,
        finalist_source_ordinal=trial.finalist_source_ordinal,
        hard_gate_state=admissibility.hard_gate_state,
        eligibility_state=eligibility_state,
        eligibility_reason=eligibility_reason,
        ranking_eligible=projected_ranking_eligible,
        identities=ResearchResultIdentities(
            project=project.id,
            job=job.id,
            family=job.identity.family,
            candidate=trial.configuration_identity,
            result=result_id,
            configuration=trial.configuration_identity,
            dataset=job.identity.dataset,
            range=job.identity.range,
            benchmark=job.identity.benchmark,
            engine=job.identity.engine_identity,
            build=job.identity.build_identity,
            schema_identity=result.get("schema_version")
            if isinstance(result.get("schema_version"), str)
            else None,
            source_revision=provenance_value.get(
                "source_revision", build_provenance.get("source_revision")
            ),
            source_status=provenance_value.get(
                "source_status", build_provenance.get("source_status")
            ),
            source_tree_identity=provenance_value.get(
                "source_tree_identity", build_provenance.get("source_tree_identity")
            ),
            dependency_lock_identity=provenance_value.get(
                "dependency_lock_identity",
                build_provenance.get("dependency_lock_identity"),
            ),
            execution=_execution_path(build_provenance),
            execution_identity=provenance_value.get(
                "execution_identity", build_provenance.get("execution_identity")
            ),
            portable_reuse=provenance_value.get(
                "portable_reuse", build_provenance.get("portable_reuse")
            ),
        ),
        search_parameters=trial.parameters,
        fixed_assumptions=job.preview.fixed_parameters,
        configuration_summary={
            str(key): str(value)
            for key, value in _mapping(submitted.get("summary")).items()
        },
        overview=overview,
        benchmark_comparison=comparison,
        provenance=ResearchResultProvenance(
            computed=bool(provenance_value.get("computed", False)),
            source=(
                "canonical_search_trial"
                if admissibility.ranking_admissible
                else "legacy_unqualified_search_trial"
            ),
            schema_identity=result.get("schema_version")
            if isinstance(result.get("schema_version"), str)
            else None,
            required_sections=_list_of_strings(
                provenance_value.get("required_sections")
            ),
            unverified_sections=_list_of_strings(
                provenance_value.get("unverified_sections")
            ),
            limitations=warnings,
            build_identity=provenance_value.get(
                "build_identity", build_provenance.get("build_identity")
            ),
            source_revision=provenance_value.get(
                "source_revision", build_provenance.get("source_revision")
            ),
            source_status=provenance_value.get(
                "source_status", build_provenance.get("source_status")
            ),
            source_tree_identity=provenance_value.get(
                "source_tree_identity", build_provenance.get("source_tree_identity")
            ),
            dependency_lock_identity=provenance_value.get(
                "dependency_lock_identity",
                build_provenance.get("dependency_lock_identity"),
            ),
            evidence_schema_identity=provenance_value.get(
                "evidence_schema_identity",
                build_provenance.get("evidence_schema_identity"),
            ),
            execution_identity=provenance_value.get(
                "execution_identity", build_provenance.get("execution_identity")
            ),
            portable_reuse=provenance_value.get(
                "portable_reuse", build_provenance.get("portable_reuse")
            ),
        ),
        sections=RESULT_SECTIONS,
        section_states=section_states,
        limitations=limitations,
        links=links,
    )
    store.save_research_selected_result_projection(
        project.id,
        job.id,
        result_id,
        _selected_result_projection_key("search", job.id, result_id, trial.ordinal),
        selected.model_dump_json(),
    )
    return selected


def build_search_trial_bar_range(
    project_id: str,
    job_id: str,
    ordinal: int,
    start_bar_index: int,
    end_bar_index: int,
    store: SqliteStudioRunStore,
    *,
    expected_result_id: str | None = None,
) -> ResearchGridTradeBarsResponse:
    """Return one bounded exact-bar range from the same immutable artifact as the section.

    Identity is checked by the section boundary first; the stored partition's digest and
    artifact identity must still match before any bar is returned.
    """
    section = build_search_trial_section(
        project_id,
        job_id,
        ordinal,
        "grid_and_trades",
        store,
        expected_result_id=expected_result_id,
    )
    if not isinstance(section, ResearchGridTradeSectionResponse):
        raise ResultArtifactIntegrityError(
            "grid and trade section did not return its typed evidence contract"
        )
    typed = section.payload
    base: dict[str, Any] = {
        "result_id": section.result_id,
        "project_id": section.project_id,
        "job_id": section.job_id,
        "candidate_ordinal": section.candidate_ordinal or ordinal,
        "section": "grid_and_trades",
        "requested_start_bar_index": start_bar_index,
        "requested_end_bar_index": end_bar_index,
        "max_bars_per_request": MAX_EXACT_BARS_PER_REQUEST,
    }
    if isinstance(typed, GridTradeSectionUnavailable):
        return ResearchGridTradeBarsUnavailable(
            **base,
            reason_code=typed.reason_code,
            detail=typed.detail,
        )
    if isinstance(typed.exact_source, GridTradeUnavailable):
        return ResearchGridTradeBarsUnavailable(
            **base,
            reason_code=typed.exact_source.reason_code,
            detail=typed.exact_source.detail,
        )
    bar_count = typed.exact_source.bar_count
    if start_bar_index >= bar_count:
        raise ValueError("the requested exact bar range starts beyond the source bars")
    end = min(end_bar_index, bar_count - 1)
    if typed.exact_source.chunks:
        stored = store.get_research_search_trial_exact_bar_range(
            project_id,
            job_id,
            ordinal,
            expected_result_id=section.result_id,
            expected_artifact_id=section.artifact_id or "",
            expected_artifact_digest=section.artifact_digest or "",
            exact_source=typed.exact_source.model_dump(mode="json"),
            identity=typed.identity.model_dump(mode="json"),
            start_bar_index=start_bar_index,
            end_bar_index=end,
        )
        bars = [GridTradeExactBar.model_validate(bar) for bar in stored]
    else:
        # Read-only compatibility for artifacts created before exact bars were
        # split into immutable chunks. Newly published artifacts never take this path.
        stored = [bar.model_dump(mode="json") for bar in typed.exact_bars]
        if not stored:
            return ResearchGridTradeBarsUnavailable(
                **base,
                reason_code="exact_source_budget_exceeded",
                detail="The immutable result has no persisted exact-bar chunks.",
            )
        bars = exact_bar_slice(stored, start_bar_index, end)
    computed = ResearchGridTradeBarsComputed(
        **base,
        artifact_id=section.artifact_id or "",
        artifact_digest=section.artifact_digest or "",
        dataset_identity=typed.identity.dataset_identity,
        range_identity=typed.identity.range_identity,
        execution_identity=typed.identity.execution_identity,
        source_trace_identity=typed.identity.source_trace_identity,
        manifest_identity=typed.exact_source.manifest_identity,
        start_bar_index=start_bar_index,
        end_bar_index=end,
        bars=bars,
    )
    if (
        len(computed.model_dump_json().encode("utf-8"))
        > GRID_TRADE_EXACT_RANGE_RESPONSE_BYTE_BUDGET
    ):
        return ResearchGridTradeBarsUnavailable(
            **base,
            reason_code="exact_source_storage_budget_exceeded",
            detail=(
                "The requested exact-bar range exceeds the declared 1 MiB response budget; "
                "request a smaller range."
            ),
        )
    return computed


def _grid_trade_state(summary: dict[str, Any]) -> tuple[str, str]:
    """The catalogue state is backend-owned; the browser never infers it from a payload."""
    grid = _mapping(summary.get("grid_and_trades"))
    if grid.get("status") == "computed":
        return (
            "computed",
            "Canonical grid and trade evidence is an immutable artifact partition loaded on demand.",
        )
    code = str(grid.get("reason_code") or "grid_trade_trace_not_recorded")
    return "unavailable", f"Unavailable: {code.replace('_', ' ')}."


def _section_response(
    *,
    section: ResearchResultSectionKey,
    payload: dict[str, Any],
    project_id: str,
    job_id: str,
    ordinal: int,
    result_id: str,
    execution_identity: str | None,
    artifact_id: str | None = None,
    artifact_digest: str | None = None,
    artifact_byte_length: int | None = None,
) -> ResearchResultSectionAnyResponse:
    """Type the one section whose payload is a Ticket 58 evidence contract."""
    common: dict[str, Any] = {
        "result_id": result_id,
        "project_id": project_id,
        "job_id": job_id,
        "candidate_ordinal": ordinal,
        "artifact_id": artifact_id,
        "artifact_digest": artifact_digest,
        "artifact_byte_length": artifact_byte_length,
    }
    if section != "grid_and_trades":
        generic_section: ResearchGenericResultSectionKey = section
        return ResearchResultSectionResponse(
            section=generic_section, payload=payload, **common
        )
    typed = _GRID_TRADE_PAYLOAD_ADAPTER.validate_python(
        {key: value for key, value in payload.items() if key != "exact_bars"}
    )
    if (
        isinstance(typed, GridTradeEvidenceSection)
        and typed.identity.execution_identity != execution_identity
    ):
        raise ResultArtifactIntegrityError(
            "grid and trade trace execution identity does not match the search trial"
        )
    # Older traces grouped rungs only from managed orders. A recorded plan
    # with no such rows cannot establish the absence of planned levels.
    # Correct the read projection only, after validating execution identity.
    if (
        isinstance(typed, GridTradeEvidenceSection)
        and typed.epochs.status == "computed"
        and any((epoch.levels or 0) > 0 for epoch in typed.epochs.items)
        and typed.rungs.status == "computed"
        and not typed.rungs.items
    ):
        typed = typed.model_copy(
            update={
                "rungs": GridTradeUnavailable(
                    reason_code="not_recorded_by_canonical_source",
                    detail="The plan records a level count but no individual rung records. "
                    "Inspect the epoch boundaries and orders or rerun to capture new evidence.",
                    source_identity=typed.rungs.source_identity,
                )
            }
        )
    return ResearchGridTradeSectionResponse(
        section="grid_and_trades", payload=typed, **common
    )


def build_search_trial_section(
    project_id: str,
    job_id: str,
    ordinal: int,
    section: str,
    store: SqliteStudioRunStore,
    *,
    expected_result_id: str | None = None,
    allow_legacy_compatibility: bool = False,
) -> ResearchResultSectionAnyResponse:
    """Return one exact section, loading only its artifact partition.

    Production callers migrate a terminal legacy row before reading it.  The
    compatibility flag is reserved for direct callers that explicitly accept
    the preserved legacy source adapter.
    """
    if section not in RESULT_SECTIONS:
        raise KeyError(f"unknown result section: {section}")
    result_section = cast(ResearchResultSectionKey, section)
    project = _project_or_error(project_id, store)
    job = store.get_research_search_job_operator_status(job_id)
    if job is None or job.project_id != project.id:
        raise KeyError("research search job not found")
    compatibility_detail = None
    if job.result_storage != "artifacts":
        if allow_legacy_compatibility:
            compatibility_detail = _legacy_detail_trial(job_id, ordinal, store)
        else:
            job = _ensure_search_job_artifacts(job, store)
    trial = (
        next((item for item in job.trials if item.ordinal == ordinal), None)
        if compatibility_detail is not None
        else store.get_research_search_trial(job_id, ordinal)
    )
    if trial is None:
        raise KeyError("research search trial not found")
    if compatibility_detail is None:
        job = job.model_copy(update={"trials": [trial]})
    result_id = trial.result_id or (
        _trial_result_id(*compatibility_detail)
        if compatibility_detail is not None
        else _trial_result_id(job, trial)
    )
    if expected_result_id is not None and expected_result_id != result_id:
        raise ResultIdentityMismatchError(
            "copied result identity does not match the persisted search trial"
        )
    if trial.status != "COMPLETED" or (
        not trial.artifact_id and compatibility_detail is None
    ):
        raise StaleResultError(
            "the exact search trial exists, but its immutable completed evidence is unavailable"
        )
    if trial.artifact_id and job.result_storage == "artifacts":
        envelope = store.get_research_search_trial_artifact(
            project.id,
            job.id,
            ordinal,
            section,
            expected_result_id=result_id,
        )
        identities = envelope["identities"]
        if (
            identities.get("configuration") != trial.configuration_identity
            or identities.get("dataset") != job.identity.dataset
            or identities.get("range") != job.identity.range
            or identities.get("benchmark") != job.identity.benchmark
            or identities.get("engine") != job.identity.engine_identity
            or identities.get("build") != job.identity.build_identity
        ):
            raise ResultArtifactIntegrityError(
                "immutable result artifact identities do not match the search job"
            )
        if (
            trial.artifact_digest != envelope["manifest_digest"]
            or trial.artifact_byte_length != envelope["artifact_byte_length"]
        ):
            raise ResultArtifactIntegrityError(
                "immutable result artifact summary does not match its manifest"
            )
        return _section_response(
            section=result_section,
            payload=envelope["payload"],
            project_id=project.id,
            job_id=job.id,
            ordinal=ordinal,
            result_id=result_id,
            execution_identity=trial.execution_identity,
            artifact_id=envelope["artifact_id"],
            artifact_digest=envelope["manifest_digest"],
            artifact_byte_length=envelope["artifact_byte_length"],
        )

    # Compatibility adapter for an explicitly opted-in direct caller.
    if compatibility_detail is None:
        raise StaleResultError("the exact search trial evidence is unavailable")
    _detailed, detailed_trial = compatibility_detail
    if not isinstance(detailed_trial.result, dict):
        raise StaleResultError("the exact search trial evidence is unavailable")
    payload = partition_payloads(detailed_trial.result).get(section, {})
    return _section_response(
        section=result_section,
        payload=payload,
        project_id=project.id,
        job_id=job.id,
        ordinal=ordinal,
        result_id=result_id,
        execution_identity=trial.execution_identity,
    )


def _comparison_identity(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _comparison_parameters(result: ResearchSelectedResult) -> dict[str, Any]:
    parameters = dict(result.fixed_assumptions)
    parameters.update(result.search_parameters)
    return parameters


def _comparison_dimensions(
    result: ResearchSelectedResult, job: ResearchSearchJob
) -> tuple[ResearchCandidateComparisonDimensions, list[str]]:
    parameters = _comparison_parameters(result)
    reasons: list[str] = []
    fee_parameters = {
        key: parameters[key]
        for key in sorted(parameters)
        if key == "fees" or key.startswith("fees.")
    }
    execution_parameters = {
        key: parameters[key]
        for key in sorted(parameters)
        if key.startswith(("fill.", "slippage.", "exchange_rules."))
    }
    allocation_parameters = {
        key: parameters[key]
        for key in sorted(parameters)
        if key == "initial_cash" or key.startswith(("bootstrap.", "sizing."))
    }
    identities = result.identities
    provenance = result.provenance
    inventory = result.overview.inventory

    if not result.provenance.computed:
        reasons.append("provenance.computed is false")
    if provenance.unverified_sections:
        reasons.append(
            "provenance.unverified_sections: "
            + ", ".join(sorted(provenance.unverified_sections))
        )
    if not identities.dataset:
        reasons.append("dataset identity is missing")
    if not identities.range:
        reasons.append("range identity is missing")
    if (
        not identities.engine
        or not identities.build
        or not provenance.execution_identity
    ):
        reasons.append("execution identity is incomplete")
    if (
        inventory.initial_quote_allocation is None
        or not inventory.quote_asset
        or not inventory.base_asset
    ):
        reasons.append("allocation identity is incomplete")
    if not fee_parameters:
        reasons.append("fee identity is missing from the sealed candidate parameters")

    schema_identity = (
        provenance.evidence_schema_identity
        or provenance.schema_identity
        or identities.schema_identity
    )
    if not schema_identity:
        reasons.append("evidence schema identity is missing")
    if provenance.source_status != "clean":
        reasons.append(
            f"evidence source status is {provenance.source_status or 'unavailable'}, not clean"
        )
    if not provenance.source_tree_identity:
        reasons.append("evidence source-tree identity is missing")
    if not provenance.dependency_lock_identity:
        reasons.append("evidence dependency-lock identity is missing")

    benchmark_artifacts = sorted(
        {item.benchmark_artifact_id for item in result.benchmark_comparison.differences}
    )
    if identities.benchmark and not result.benchmark_comparison.compatible:
        reasons.append(
            "benchmark evidence is incomplete: " + result.benchmark_comparison.reason
        )

    execution_identity = None
    if identities.engine and identities.build and provenance.execution_identity:
        execution_identity = _comparison_identity(
            {
                "mode": job.preview.execution_mode,
                "engine": identities.engine,
                "build": identities.build,
                "execution": identities.execution,
                "execution_identity": provenance.execution_identity,
                "parameters": execution_parameters,
                "drawdown_policy": result.overview.display.get(
                    "drawdown_policy_identity"
                ),
            }
        )
    allocation_identity = None
    if (
        inventory.initial_quote_allocation is not None
        and inventory.quote_asset
        and inventory.base_asset
    ):
        allocation_identity = _comparison_identity(
            {
                "quote_asset": inventory.quote_asset,
                "base_asset": inventory.base_asset,
                "initial_quote_allocation": inventory.initial_quote_allocation,
                "parameters": allocation_parameters,
            }
        )
    fee_identity = _comparison_identity(fee_parameters) if fee_parameters else None
    benchmark_identity = _comparison_identity(
        {
            "selection": identities.benchmark,
            "artifacts": benchmark_artifacts,
        }
    )
    evidence_identity = None
    if (
        schema_identity
        and provenance.build_identity
        and provenance.source_tree_identity
    ):
        evidence_identity = _comparison_identity(
            {
                "kind": provenance.source,
                "schema": schema_identity,
                "build": provenance.build_identity,
                "source_revision": provenance.source_revision,
                "source_status": provenance.source_status,
                "source_tree": provenance.source_tree_identity,
                "dependency_lock": provenance.dependency_lock_identity,
                "execution": provenance.execution_identity,
                "portable_reuse": provenance.portable_reuse,
            }
        )

    return (
        ResearchCandidateComparisonDimensions(
            dataset_identity=identities.dataset,
            range_identity=identities.range,
            execution_identity=execution_identity,
            allocation_identity=allocation_identity,
            fee_identity=fee_identity,
            benchmark_identity=benchmark_identity,
            evidence_identity=evidence_identity,
        ),
        reasons,
    )


def _comparison_row(
    reference: ResearchCandidateComparisonReference,
    result: ResearchSelectedResult,
) -> ResearchCandidateComparisonRow:
    return ResearchCandidateComparisonRow(
        candidate=reference,
        identities=result.identities,
        evidence_kind=result.provenance.source,
        hard_gate_state=result.hard_gate_state,
        eligibility_state=result.eligibility_state,
        eligibility_reason=result.eligibility_reason,
        ranking_eligible=result.ranking_eligible,
        net_return=result.overview.net_return,
        max_drawdown=result.overview.max_drawdown,
        fees_paid=result.overview.fees_paid,
        completed_paired_cycles=result.overview.completed_paired_cycles,
    )


def compare_search_candidates(
    project_id: str,
    request: ResearchCandidateComparisonRequest,
    store: SqliteStudioRunStore,
) -> ResearchCandidateComparison:
    """Compare only exact, complete Search results sharing every identity."""
    project = _project_or_error(project_id, store)
    compatible: list[
        tuple[
            ResearchCandidateComparisonReference,
            ResearchSelectedResult,
            ResearchCandidateComparisonDimensions,
        ]
    ] = []
    exclusions: list[ResearchCandidateComparisonExclusion] = []

    for reference in request.candidates:
        try:
            job = store.get_research_search_job_operator_status(reference.job_id)
            if job is None or job.project_id != project.id:
                raise KeyError("search job is not available in this project")
            result = build_search_trial_result(
                project.id,
                reference.job_id,
                reference.candidate_ordinal,
                store,
                expected_result_id=reference.result_id,
            )
        except (
            KeyError,
            ResultArtifactIntegrityError,
            ResultIdentityMismatchError,
            StaleResultError,
        ) as exc:
            exclusions.append(
                ResearchCandidateComparisonExclusion(
                    candidate=reference,
                    reasons=[str(exc).strip("'") or type(exc).__name__],
                )
            )
            continue

        dimensions, reasons = _comparison_dimensions(result, job)
        if reasons:
            exclusions.append(
                ResearchCandidateComparisonExclusion(
                    candidate=reference,
                    dimensions=dimensions,
                    reasons=reasons,
                )
            )
            continue
        compatible.append((reference, result, dimensions))

    cohorts: dict[
        str,
        list[
            tuple[
                ResearchCandidateComparisonReference,
                ResearchSelectedResult,
                ResearchCandidateComparisonDimensions,
            ]
        ],
    ] = {}
    for candidate in compatible:
        key = _comparison_identity(candidate[2].model_dump(mode="json"))
        cohorts.setdefault(key, []).append(candidate)

    groups: list[ResearchCandidateComparisonGroup] = []
    grouped_references: set[tuple[str, int, str]] = set()
    for cohort in cohorts.values():
        if len(cohort) >= 2:
            groups.append(
                ResearchCandidateComparisonGroup(
                    dimensions=cohort[0][2],
                    candidates=[
                        _comparison_row(reference, result)
                        for reference, result, _dimensions in cohort
                    ],
                )
            )
            grouped_references.update(
                (reference.job_id, reference.candidate_ordinal, reference.result_id)
                for reference, _result, _dimensions in cohort
            )

    dimension_fields = (
        "dataset_identity",
        "range_identity",
        "execution_identity",
        "allocation_identity",
        "fee_identity",
        "benchmark_identity",
        "evidence_identity",
    )
    for reference, _result, dimensions in compatible:
        reference_key = (
            reference.job_id,
            reference.candidate_ordinal,
            reference.result_id,
        )
        if reference_key in grouped_references:
            continue
        mismatches = [
            field
            for field in dimension_fields
            if any(
                other_dimensions.model_dump(mode="json").get(field)
                != dimensions.model_dump(mode="json").get(field)
                for other_reference, _other_result, other_dimensions in compatible
                if other_reference != reference
            )
        ]
        reasons = (
            [
                f"no compatible peer shares this candidate's {field}"
                for field in mismatches
            ]
            if mismatches
            else ["no fully computed compatible peer was provided"]
        )
        exclusions.append(
            ResearchCandidateComparisonExclusion(
                candidate=reference,
                dimensions=dimensions,
                reasons=reasons,
            )
        )

    return ResearchCandidateComparison(
        project_id=project.id,
        groups=groups,
        exclusions=exclusions,
        reason=(
            "Exact-identity cohorts are aligned for diagnostic comparison only; "
            "candidate ranking and gate decisions remain backend-owned."
            if groups
            else "No pair of fully computed results shares every required identity; "
            "see the explicit exclusions. No candidates were ranked."
        ),
    )
