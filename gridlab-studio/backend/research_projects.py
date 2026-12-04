"""Pure lifecycle logic for the Ticket 52 research project spine.

The backend owns the canonical project record: its identity, revision,
lifecycle state, and resume step. This module holds only the deterministic
construction and transition rules; persistence lives in
:class:`backend.studio_runs.SqliteStudioRunStore` and HTTP wiring lives in
:mod:`backend.app`. No financial or admissibility authority lives here — a
project is an orchestration record that references immutable identities.
"""

from __future__ import annotations

from datetime import datetime

from backend.schemas import (
    ResearchProject,
    ResearchProjectCreateRequest,
    ResearchProjectLifecycleState,
    ResearchProjectReferences,
    ResearchProjectStep,
    ResearchProjectUpdateRequest,
)


INITIAL_LIFECYCLE_STATE: ResearchProjectLifecycleState = "draft"
INITIAL_RESUME_STEP: ResearchProjectStep = "data"

# Forward progression with explicit, limited rework edges. Staying in the same
# state is always allowed so a rename/reference/resume update never has to move
# the lifecycle. Every other move must be listed here or it fails closed.
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "draft": frozenset({"draft", "ready"}),
    "ready": frozenset({"ready", "draft", "running"}),
    "running": frozenset({"running", "ready", "completed"}),
    "completed": frozenset({"completed", "running", "candidate_selected"}),
    "candidate_selected": frozenset({"candidate_selected", "completed", "handed_off"}),
    "handed_off": frozenset({"handed_off"}),
}


class StaleProjectRevisionError(Exception):
    """Raised when an update targets a revision that is no longer current."""

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"stale project revision: update expected revision {expected} but "
            f"the current project revision is {actual}. Reload the project and "
            "reapply your change."
        )


def new_project(
    request: ResearchProjectCreateRequest,
    *,
    project_id: str,
    now: datetime,
) -> ResearchProject:
    """Construct a fresh draft project at revision 1."""
    return ResearchProject(
        id=project_id,
        name=request.name.strip(),
        revision=1,
        lifecycle_state=INITIAL_LIFECYCLE_STATE,
        resume_step=INITIAL_RESUME_STEP,
        created_at=now,
        updated_at=now,
        references=ResearchProjectReferences(),
    )


def _merge_references(
    current: ResearchProjectReferences,
    patch: ResearchProjectReferences,
) -> ResearchProjectReferences:
    """Overlay only the reference fields the caller actually set."""
    provided = patch.model_dump(exclude_none=True)
    return current.model_copy(update=provided)


def apply_update(
    project: ResearchProject,
    request: ResearchProjectUpdateRequest,
    *,
    now: datetime,
) -> ResearchProject:
    """Return the next project revision, enforcing concurrency and lifecycle.

    Raises :class:`StaleProjectRevisionError` when the optimistic token does not
    match, and :class:`ValueError` when a lifecycle transition is not allowed.
    Both are fail-closed: the stored project is never mutated on rejection.
    """
    if request.expected_revision != project.revision:
        raise StaleProjectRevisionError(request.expected_revision, project.revision)

    next_state = request.lifecycle_state or project.lifecycle_state
    allowed = ALLOWED_TRANSITIONS[project.lifecycle_state]
    if next_state not in allowed:
        allowed_forward = sorted(allowed - {project.lifecycle_state})
        raise ValueError(
            f"invalid lifecycle transition from '{project.lifecycle_state}' to "
            f"'{next_state}'. Allowed next states are: "
            f"{', '.join(allowed_forward) or 'none (terminal state)'}."
        )

    references = project.references
    if request.references is not None:
        references = _merge_references(references, request.references)

    return project.model_copy(
        update={
            "name": request.name.strip() if request.name is not None else project.name,
            "lifecycle_state": next_state,
            "resume_step": request.resume_step or project.resume_step,
            "references": references,
            "revision": project.revision + 1,
            "updated_at": now,
        }
    )
