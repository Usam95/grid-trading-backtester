"""Canonical construction and binding rules for a project's market data.

Ticket 53 turns a resolved production-archive range into a durable,
backend-owned :class:`ResearchDataSelection` and binds it to the open research
project. The record is retrievable (not a transient hash): refreshing the
project resolves the same selection and identities.

This module holds only deterministic logic. Persistence lives in
:class:`backend.studio_runs.SqliteStudioRunStore` and HTTP wiring lives in
:mod:`backend.app`. No financial or admissibility authority lives here — the
resolved selection is produced by the canonical selection path
(:func:`backend.gridlab_runs.resolve_gridlab_dataset_selection`) and only its
already-decided facts are recorded.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Literal, cast

from backend.research_capacity import (
    MAX_SUPPORTED_SELECTED_REPLAY_BARS,
    TICKET118_DEVELOPMENT_END,
    TICKET118_DEVELOPMENT_START,
    ticket118_development_range,
)

from backend.schemas import (
    GridLabDatasetSelectionResponse,
    ResearchDataSelection,
    ResearchDataSelectionRole,
    ResearchProject,
    ResearchReplayRangeSuggestion,
    StudioDatasetBrowserEntry,
)


# References that name in-flight drafts derived from the previous data. When the
# bound data identity changes, these are explicitly staled (cleared), not
# silently carried forward against a different dataset. Completed, immutable
# results/candidate references are never touched by a rebind.
_DEPENDENT_DRAFT_REFERENCES = ("configuration", "benchmark", "search")


def replay_range_suggestions(
    dataset: StudioDatasetBrowserEntry,
) -> list[ResearchReplayRangeSuggestion]:
    """Recommend continuous development windows within the single-run bar cap."""
    if (
        dataset.interval != "1m"
        or dataset.validation.status == "blocked"
        or dataset.readiness == "blocked"
    ):
        return []
    windows = [
        (
            max(interval.start, TICKET118_DEVELOPMENT_START),
            min(interval.end, TICKET118_DEVELOPMENT_END),
            interval.identity,
        )
        for interval in dataset.verified_ranges
    ]
    windows = [
        (start, end, identity)
        for start, end, identity in windows
        if ticket118_development_range(start, end) is not None
    ]
    if not windows:
        return []
    suggestions: list[ResearchReplayRangeSuggestion] = []
    recent = max(windows, key=lambda window: window[1])
    cap = timedelta(minutes=MAX_SUPPORTED_SELECTED_REPLAY_BARS)
    longest = max(
        windows, key=lambda window: (min(window[1] - window[0], cap), window[1])
    )
    for kind, window, duration in (
        ("recent", recent, timedelta(days=30)),
        ("longest", longest, cap),
    ):
        start, end, identity = window
        start = max(start, end - duration)
        if any(
            item.start == start and item.end_exclusive == end for item in suggestions
        ):
            continue
        suggestions.append(
            ResearchReplayRangeSuggestion(
                symbol=dataset.symbol,
                kind=cast(Literal["recent", "longest"], kind),
                verified_range_identity=identity,
                start=start,
                end_exclusive=end,
                bars=int((end - start).total_seconds() // 60),
            )
        )
    return suggestions


def selection_identity(
    project_id: str,
    project_revision: int,
    dataset_identity: str,
    range_identity: str,
    role: ResearchDataSelectionRole,
) -> str:
    """Immutable identity for one project revision's bound market evidence."""
    return hashlib.sha256(
        (
            f"{project_id}:{project_revision}:{dataset_identity}:"
            f"{range_identity}:{role}"
        ).encode()
    ).hexdigest()


def build_data_selection(
    project: ResearchProject,
    resolved: GridLabDatasetSelectionResponse,
    entry: StudioDatasetBrowserEntry,
    *,
    role: ResearchDataSelectionRole,
    project_revision: int,
    now: datetime,
    activation_price: str | None = None,
    activation_timestamp: datetime | None = None,
) -> ResearchDataSelection:
    """Capture the resolved range's backend facts as a durable record.

    ``entry`` is the typed backend-owned dataset browser record for the symbol.
    ``project_revision`` is the revision the project will carry once the bind
    commits, so the record and project agree on the immutable revision that owns
    this selection.
    """
    if resolved.dataset is None or resolved.selected_range is None:
        raise ValueError(
            "cannot bind data selection: the resolved range has no admitted "
            "dataset or verified range"
        )
    return ResearchDataSelection(
        selection_id=selection_identity(
            project.id,
            project_revision,
            resolved.dataset_identity,
            resolved.range_identity,
            role,
        ),
        project_id=project.id,
        project_revision=project_revision,
        archive_id=entry.archive_id,
        dataset_id=resolved.dataset.dataset_id,
        dataset_identity=resolved.dataset_identity,
        symbol=resolved.dataset.symbol,
        quote_asset=resolved.dataset.quote_asset,
        # Carry only base-asset metadata admitted by the production archive;
        # absent metadata remains absent rather than being inferred from the symbol.
        base_asset=resolved.dataset.base_asset,
        interval=entry.interval,
        role=role,
        requested_start=resolved.selected_range.start,
        requested_end=resolved.selected_range.end,
        range_identity=resolved.range_identity,
        activation_price=activation_price,
        activation_timestamp=activation_timestamp,
        partition_identities=[
            partition.partition_id
            for partition in resolved.dataset.partitions
            if partition.active
            and partition.coverage_start < resolved.selected_range.end
            and resolved.selected_range.start < partition.coverage_end
        ],
        analysis_readiness=resolved.analysis_readiness,
        strict_replay_readiness=resolved.strict_replay_readiness,
        blocking_reasons=list(resolved.blocking_reasons),
        findings=list(entry.quality_findings),
        created_at=now,
    )


def bind_data_selection(
    project: ResearchProject,
    selection: ResearchDataSelection,
    *,
    now: datetime,
) -> tuple[ResearchProject, dict[str, str]]:
    """Atomically attach ``selection`` to ``project`` as a new revision.

    Returns the next project revision and the exact dependent draft identities
    that were durably marked stale on the new selection record because the
    bound data identity changed.
    Completed, immutable results/candidate references are preserved untouched.
    """
    previous = project.references
    changed = previous.data is not None and previous.data != selection.selection_id
    staled: dict[str, str] = {}
    update: dict[str, object] = {"data": selection.selection_id}
    if changed:
        for field in _DEPENDENT_DRAFT_REFERENCES:
            if getattr(previous, field) is not None:
                update[field] = None
                staled[field] = getattr(previous, field)
    references = previous.model_copy(update=update)
    updated = project.model_copy(
        update={
            "references": references,
            "revision": project.revision + 1,
            "resume_step": "research"
            if project.resume_step == "data"
            else project.resume_step,
            "updated_at": now,
        }
    )
    return updated, staled
