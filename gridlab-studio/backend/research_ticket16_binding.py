"""Fail-closed resolution of standalone Ticket 16 Search evidence.

Ticket 17 embeds a walk-forward projection, but it is not the standalone
Ticket 16 artifact.  This boundary accepts only backend-resolved Search and
project records plus a lookup that is scoped to the exact development trial.
The current immutable Search result store has no standalone Ticket 16 artifact
namespace, so its ordinary trial artifacts cannot satisfy this resolver.
Resolution verifies storage and identity binding only; it does not validate
Ticket 16 evidence completeness, economic gates, or qualification eligibility.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any


TICKET16_ARTIFACT_KIND = "ticket16-standalone-development/v1"


class Ticket16ArtifactBindingError(ValueError):
    """The selected Search trial cannot be bound to standalone Ticket 16 evidence."""


@dataclass(frozen=True)
class Ticket16ArtifactLookup:
    """Exact Search and source-selection identity sent to the artifact store.

    The producer derives a separate development dataset/range identity from
    the development-only snapshot. Those derived identities are artifact
    outputs and must never be used as source-selection lookup keys.
    """

    artifact_kind: str
    project_id: str
    search_job_id: str
    trial_ordinal: int
    search_family_identity: str
    candidate_configuration_identity: str
    engine_configuration_identity: str
    selection_id: str
    source_dataset_identity: str
    source_range_identity: str


@dataclass(frozen=True)
class Ticket16ArtifactResolution:
    """A resolved artifact or an explicit fail-closed blocker."""

    lookup: Ticket16ArtifactLookup
    artifact: Mapping[str, Any] | None
    blocker: str | None

    @property
    def retrieved(self) -> bool:
        return self.artifact is not None and self.blocker is None


ArtifactLookup = Callable[[Ticket16ArtifactLookup], Mapping[str, Any] | None]


def _read(record: Any, key: str, *, default: Any = None) -> Any:
    if isinstance(record, Mapping):
        return record.get(key, default)
    return getattr(record, key, default)


def resolve_ticket16_artifact(
    *,
    project: Any,
    search_job: Any,
    trial_ordinal: int,
    development_selection: Any,
    effective_configuration: Mapping[str, Any],
    candidate_configuration_identity: str,
    engine_configuration_identity: str,
    artifact_lookup: ArtifactLookup,
) -> Ticket16ArtifactResolution:
    """Resolve one exact standalone Ticket 16 artifact without caller evidence.

    All object inputs must come from the backend's project, Search-job/trial,
    and bound development-selection stores.  The caller cannot supply an
    artifact. ``artifact_lookup`` receives Search identities plus the source
    selection ID/dataset/range. The producer-derived development dataset/range
    IDs are checked against the returned evidence contract and are never used
    as source lookup keys. This function never queries a holdout namespace.
    """
    project_id = _read(project, "id")
    job_id = _read(search_job, "id")
    preview = _read(search_job, "preview")
    identity = _read(search_job, "identity")
    references = _read(project, "references")
    selection_project = _read(development_selection, "project_id")
    selection_role = _read(development_selection, "role")
    dataset_identity = _read(development_selection, "dataset_identity")
    range_identity = _read(development_selection, "range_identity")

    if not project_id or not job_id or _read(search_job, "project_id") != project_id:
        raise Ticket16ArtifactBindingError(
            "Search job is not bound to the exact project"
        )
    if selection_project != project_id:
        raise Ticket16ArtifactBindingError(
            "development selection belongs to another project"
        )
    if selection_role != "strict_replay":
        raise Ticket16ArtifactBindingError(
            "project development selection is not strict replay"
        )
    if _read(references, "search") != job_id or _read(references, "data") != _read(
        development_selection, "selection_id"
    ):
        raise Ticket16ArtifactBindingError(
            "project does not reference this Search job and data selection"
        )
    if _read(search_job, "status") != "COMPLETED":
        raise Ticket16ArtifactBindingError("Search job is not complete")

    trials = _read(search_job, "trials", default=()) or ()
    trial = next(
        (item for item in trials if _read(item, "ordinal") == trial_ordinal), None
    )
    if trial is None or _read(trial, "status") != "COMPLETED":
        raise Ticket16ArtifactBindingError(
            "exact completed Search trial is unavailable"
        )
    family_identity = _read(preview, "family_identity") or _read(identity, "family")
    if not family_identity:
        raise Ticket16ArtifactBindingError("Search family identity is missing")
    if _read(identity, "family") != family_identity:
        raise Ticket16ArtifactBindingError("Search family identities disagree")
    if (
        _read(preview, "project_id") != project_id
        or _read(identity, "project") != project_id
    ):
        raise Ticket16ArtifactBindingError("Search family belongs to another project")
    if (
        _read(preview, "dataset_identity") != dataset_identity
        or _read(preview, "range_identity") != range_identity
        or _read(identity, "dataset") != dataset_identity
        or _read(identity, "range") != range_identity
    ):
        raise Ticket16ArtifactBindingError(
            "Search data identities do not match development selection"
        )
    if not isinstance(effective_configuration, Mapping):
        raise Ticket16ArtifactBindingError(
            "effective candidate configuration is unavailable"
        )
    if (
        effective_configuration.get("symbol", "").upper()
        != str(_read(development_selection, "symbol", default="")).upper()
    ):
        raise Ticket16ArtifactBindingError(
            "candidate configuration symbol does not match selection"
        )
    if _read(trial, "configuration_identity") != candidate_configuration_identity:
        raise Ticket16ArtifactBindingError(
            "candidate configuration identity does not match Search trial"
        )
    if _read(trial, "engine_configuration_identity") != engine_configuration_identity:
        raise Ticket16ArtifactBindingError(
            "engine configuration identity does not match Search trial"
        )

    lookup = Ticket16ArtifactLookup(
        artifact_kind=TICKET16_ARTIFACT_KIND,
        project_id=project_id,
        search_job_id=job_id,
        trial_ordinal=trial_ordinal,
        search_family_identity=family_identity,
        candidate_configuration_identity=candidate_configuration_identity,
        engine_configuration_identity=engine_configuration_identity,
        selection_id=_read(development_selection, "selection_id"),
        source_dataset_identity=dataset_identity,
        source_range_identity=range_identity,
    )
    found = artifact_lookup(lookup)
    if found is None:
        return Ticket16ArtifactResolution(
            lookup=lookup,
            artifact=None,
            blocker="standalone Ticket 16 development artifact is unavailable",
        )
    if (
        not isinstance(found, Mapping)
        or found.get("artifact_kind") != TICKET16_ARTIFACT_KIND
    ):
        return Ticket16ArtifactResolution(
            lookup=lookup,
            artifact=None,
            blocker="artifact is not a standalone Ticket 16 development artifact",
        )
    expected = {
        "project_id": project_id,
        "search_job_id": job_id,
        "trial_ordinal": trial_ordinal,
        "search_family_identity": family_identity,
        "candidate_configuration_identity": candidate_configuration_identity,
        "engine_configuration_identity": engine_configuration_identity,
        "source_dataset_identity": dataset_identity,
        "source_range_identity": range_identity,
    }
    if any(found.get(key) != value for key, value in expected.items()):
        return Ticket16ArtifactResolution(
            lookup=lookup,
            artifact=None,
            blocker="standalone Ticket 16 artifact identity does not match Search trial",
        )
    evidence = found.get("evidence")
    data_window = (
        evidence.get("data_window_contract") if isinstance(evidence, Mapping) else None
    )
    development_window = (
        data_window.get("development") if isinstance(data_window, Mapping) else None
    )
    derived_dataset_identity = found.get("development_dataset_identity")
    derived_range_identity = found.get("development_range_identity")
    evidence_identity = (
        evidence.get("identity") if isinstance(evidence, Mapping) else None
    )
    methodology = evidence.get("methodology") if isinstance(evidence, Mapping) else None
    search_binding = (
        methodology.get("development_search")
        if isinstance(methodology, Mapping)
        else None
    )
    expected_search_binding = {
        "schema": "ticket60-search-candidate-binding/v1",
        "search_job_id": job_id,
        "trial_ordinal": trial_ordinal,
        "search_family_identity": family_identity,
        "candidate_configuration_identity": candidate_configuration_identity,
        "engine_configuration_identity": engine_configuration_identity,
    }
    if (
        found.get("data_role") != "development"
        or not isinstance(evidence, Mapping)
        or evidence.get("schema") != "walk-forward-return-activity-evidence/v1"
        or not isinstance(development_window, Mapping)
        or not derived_dataset_identity
        or not derived_range_identity
        or development_window.get("dataset_identity") != derived_dataset_identity
        or development_window.get("range_identity") != derived_range_identity
        or found.get("execution_configuration_identity") is None
        or not isinstance(evidence_identity, Mapping)
        or evidence_identity.get("execution_configuration_identity")
        != found.get("execution_configuration_identity")
        or search_binding != expected_search_binding
    ):
        return Ticket16ArtifactResolution(
            lookup=lookup,
            artifact=None,
            blocker="standalone Ticket 16 artifact has no identity-bound development evidence",
        )
    return Ticket16ArtifactResolution(lookup=lookup, artifact=found, blocker=None)
