"""Pure catalogue of safe, stable Research API failure descriptions."""

from __future__ import annotations

from dataclasses import dataclass

from backend.schemas import ResearchApiErrorCode, ResearchApiErrorDetail


@dataclass(frozen=True)
class _ResearchError:
    status_code: int
    message: str
    retryable: bool
    guidance: str


_ERRORS: dict[ResearchApiErrorCode, _ResearchError] = {
    "stale_project_revision": _ResearchError(
        409,
        "The project changed after this Search plan was reviewed.",
        False,
        "Refresh the project and preview Search again before submitting.",
    ),
    "project_not_found": _ResearchError(
        404,
        "This research project is no longer available.",
        False,
        "Return to the project catalogue and open a current project.",
    ),
    "invalid_search_plan": _ResearchError(
        400,
        "Search cannot start because its current plan is invalid.",
        False,
        "Review the Search preview. If capacity is unqualified, have the current "
        "workload qualified on this workstation before retrying.",
    ),
    "research_temporarily_unavailable": _ResearchError(
        503,
        "Research could not complete this request because a temporary service failure occurred.",
        True,
        "Retry shortly. If a Search job may already exist, refresh the job list before submitting again.",
    ),
    "search_job_retryable_failure": _ResearchError(
        503,
        "Search paused after a temporary worker failure.",
        True,
        "Resume this job to retry within its configured attempt budget.",
    ),
    "search_job_not_found": _ResearchError(
        404,
        "This Search job is not available in the selected project.",
        False,
        "Refresh the project job list and select a current Search job.",
    ),
    "search_execution_failed": _ResearchError(
        500,
        "Search stopped after an execution failure.",
        False,
        "Review the project inputs and backend diagnostics before starting a new Search.",
    ),
    "search_retry_budget_exhausted": _ResearchError(
        503,
        "Search exhausted its bounded retry budget before completing.",
        False,
        "Review backend diagnostics, then submit a new Search only after addressing the cause.",
    ),
    "trial_execution_failed": _ResearchError(
        500,
        "This trial did not produce research evidence.",
        False,
        "Review the Search inputs and backend diagnostics before running a new Search.",
    ),
    "benchmark_execution_failed": _ResearchError(
        500,
        "The benchmark stopped before producing a complete artifact.",
        False,
        "Review benchmark inputs and backend diagnostics before starting another benchmark.",
    ),
    "invalid_result_range": _ResearchError(
        422,
        "The requested result bar range is invalid.",
        False,
        "Choose a range within the bars available for this result.",
    ),
    "result_not_found": _ResearchError(
        404,
        "The requested research result is not available.",
        False,
        "Refresh Results and select a currently listed candidate.",
    ),
    "candidate_not_found": _ResearchError(
        404,
        "The requested candidate is not available in this project.",
        False,
        "Refresh Results and select a currently listed candidate.",
    ),
    "result_identity_mismatch": _ResearchError(
        409,
        "The selected link no longer identifies the current saved result.",
        False,
        "Refresh Results and open the current result for this candidate.",
    ),
    "stale_result": _ResearchError(
        410,
        "The requested result evidence is no longer available.",
        False,
        "Refresh Results and select a current candidate or request evidence recovery.",
    ),
    "result_integrity_failure": _ResearchError(
        500,
        "The saved result failed an integrity check and cannot be displayed safely.",
        False,
        "Do not rely on this result. Refresh once; if the failure persists, review backend diagnostics.",
    ),
}


def research_api_error_detail(code: ResearchApiErrorCode) -> ResearchApiErrorDetail:
    error = _ERRORS[code]
    return ResearchApiErrorDetail(
        code=code,
        message=error.message,
        retryable=error.retryable,
        guidance=error.guidance,
    )


def research_api_error_status(code: ResearchApiErrorCode) -> int:
    return _ERRORS[code].status_code
