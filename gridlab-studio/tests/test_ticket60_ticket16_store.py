from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import sqlite3
from types import SimpleNamespace

import pytest

from backend.research_ticket16_binding import (
    TICKET16_ARTIFACT_KIND,
    Ticket16ArtifactLookup,
    resolve_ticket16_artifact,
)
from backend.schemas import ResearchProject
from backend.studio_runs import (
    ImmutableResearchRecordConflictError,
    SqliteStudioRunStore,
)
from gridlab.research.methodology import stable_identity
from gridlab.research.walk_forward import REQUIRED_SECTIONS


def _project(project_id: str = "project-a") -> ResearchProject:
    now = datetime.now(timezone.utc)
    return ResearchProject(
        id=project_id,
        name="Ticket 16 artifact store",
        revision=1,
        lifecycle_state="completed",
        resume_step="candidates",
        created_at=now,
        updated_at=now,
    )


def _lookup() -> Ticket16ArtifactLookup:
    return Ticket16ArtifactLookup(
        artifact_kind=TICKET16_ARTIFACT_KIND,
        project_id="project-a",
        search_job_id="search-a",
        trial_ordinal=4,
        search_family_identity="family-a",
        candidate_configuration_identity="candidate-a",
        engine_configuration_identity="engine-a",
        selection_id="selection-a",
        source_dataset_identity="dataset-a",
        source_range_identity="range-a",
    )


def _artifact(lookup: Ticket16ArtifactLookup | None = None) -> dict:
    identity = lookup or _lookup()
    evidence = _evidence()
    return {
        "artifact_kind": TICKET16_ARTIFACT_KIND,
        "project_id": identity.project_id,
        "search_job_id": identity.search_job_id,
        "trial_ordinal": identity.trial_ordinal,
        "search_family_identity": identity.search_family_identity,
        "candidate_configuration_identity": identity.candidate_configuration_identity,
        "engine_configuration_identity": identity.engine_configuration_identity,
        "selection_id": identity.selection_id,
        "development_dataset_identity": "derived-dataset-a",
        "development_range_identity": "derived-range-a",
        "data_role": "development",
        "source_dataset_identity": identity.source_dataset_identity,
        "source_range_identity": identity.source_range_identity,
        "development_interval_policy": "ticket16-production-strict-snapshot/v1",
        "execution_configuration_identity": "ticket16-execution-a",
        "search_candidate_binding": _search_binding(identity),
        "evidence": evidence,
    }


def _search_binding(identity: Ticket16ArtifactLookup) -> dict:
    return {
        "schema": "ticket60-search-candidate-binding/v1",
        "search_job_id": identity.search_job_id,
        "trial_ordinal": identity.trial_ordinal,
        "search_family_identity": identity.search_family_identity,
        "candidate_configuration_identity": identity.candidate_configuration_identity,
        "engine_configuration_identity": identity.engine_configuration_identity,
    }


def _seal_evidence(
    evidence: dict,
    *,
    execution_identity: str = "ticket16-execution-a",
) -> None:
    payload = {key: value for key, value in evidence.items() if key != "identity"}
    evidence["identity"] = {
        "artifact_id": stable_identity("sha256", payload),
        "report_id": stable_identity("sha256", {"report": payload}),
        "execution_configuration_identity": execution_identity,
        "development_dataset_identity": "derived-dataset-a",
    }


def _rebind_execution_identity(evidence: dict, execution_identity: str) -> None:
    methodology = evidence["methodology"]
    methodology["evidence_binding"]["execution_configuration_identity"] = (
        execution_identity
    )
    methodology.pop("identity", None)
    methodology["identity"] = stable_identity(
        "walk-forward-methodology/v1", methodology
    )
    evidence.pop("identity", None)
    _seal_evidence(evidence, execution_identity=execution_identity)


def _evidence() -> dict:
    required_sections = list(REQUIRED_SECTIONS)
    development = {
        "dataset_identity": "derived-dataset-a",
        "range_identity": "derived-range-a",
    }
    methodology = {
        "schema": "walk-forward-methodology/v1",
        "evidence_binding": {
            "execution_configuration_identity": "ticket16-execution-a",
            "development_dataset_identity": "derived-dataset-a",
        },
        "development_search": _search_binding(_lookup()),
    }
    methodology["identity"] = stable_identity(
        "walk-forward-methodology/v1", methodology
    )
    evidence = {
        "schema": "walk-forward-return-activity-evidence/v1",
        "provenance": {
            "computed": True,
            "computed_sections": required_sections,
            "required_sections": required_sections,
            "unverified_sections": [],
            "development_only": True,
            "holdout_exposed": False,
        },
        "data_window_contract": {
            "development": development,
            "locked_holdout": {
                "status": "NOT_EVALUATED",
                "values_read": False,
                "values_exposed": False,
            },
        },
        "development_snapshot": development,
        "methodology": methodology,
    }
    _seal_evidence(evidence)
    return evidence


def test_standalone_ticket16_artifact_is_immutable_exact_and_restart_safe(tmp_path):
    database = tmp_path / "studio.sqlite3"
    lookup = _lookup()
    with SqliteStudioRunStore(database) as store:
        store.save_project(_project())
        saved = store.save_ticket16_development_artifact(_artifact())
        assert saved["content_digest"].startswith("sha256:")
        assert (
            saved["engine_configuration_identity"]
            != saved["evidence"]["identity"]["execution_configuration_identity"]
        )
        assert store.save_ticket16_development_artifact(_artifact()) == saved
        assert store.get_ticket16_development_artifact(lookup) == {
            **_artifact(),
            "content_digest": saved["content_digest"],
        }
        assert (
            store.get_ticket16_development_artifact(
                replace(lookup, source_range_identity="range-other")
            )
            is None
        )
        assert (
            store.get_ticket16_development_artifact(
                replace(lookup, project_id="project-other")
            )
            is None
        )
        for field, value in (
            ("search_job_id", "search-other"),
            ("trial_ordinal", 5),
            ("search_family_identity", "family-other"),
            ("candidate_configuration_identity", "candidate-other"),
            ("engine_configuration_identity", "engine-other"),
            ("selection_id", "selection-other"),
            ("source_dataset_identity", "dataset-other"),
            ("source_range_identity", "range-other"),
        ):
            assert (
                store.get_ticket16_development_artifact(
                    replace(lookup, **{field: value})
                )
                is None
            )

    with SqliteStudioRunStore(database) as reopened:
        assert reopened.get_ticket16_development_artifact(lookup) == {
            **_artifact(),
            "content_digest": saved["content_digest"],
        }


def test_ticket16_store_lookup_integrates_with_backend_binding(tmp_path):
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    store.save_project(_project())
    artifact = _artifact()
    store.save_ticket16_development_artifact(artifact)
    project = SimpleNamespace(
        id="project-a",
        references=SimpleNamespace(search="search-a", data="selection-a"),
    )
    selection = SimpleNamespace(
        selection_id="selection-a",
        project_id="project-a",
        role="strict_replay",
        dataset_identity="dataset-a",
        range_identity="range-a",
        symbol="BTCUSDT",
    )
    trial = SimpleNamespace(
        ordinal=4,
        status="COMPLETED",
        configuration_identity="candidate-a",
        engine_configuration_identity="engine-a",
    )
    search_job = SimpleNamespace(
        id="search-a",
        project_id="project-a",
        status="COMPLETED",
        preview=SimpleNamespace(
            project_id="project-a",
            family_identity="family-a",
            dataset_identity="dataset-a",
            range_identity="range-a",
        ),
        identity=SimpleNamespace(
            project="project-a",
            family="family-a",
            dataset="dataset-a",
            range="range-a",
        ),
        trials=[trial],
    )

    resolved = resolve_ticket16_artifact(
        project=project,
        search_job=search_job,
        trial_ordinal=4,
        development_selection=selection,
        effective_configuration={"symbol": "BTCUSDT"},
        candidate_configuration_identity="candidate-a",
        engine_configuration_identity="engine-a",
        artifact_lookup=store.get_ticket16_development_artifact,
    )

    assert resolved.retrieved
    assert resolved.artifact["selection_id"] == "selection-a"
    assert resolved.artifact["development_dataset_identity"] == "derived-dataset-a"
    assert (
        resolved.artifact["evidence"]["identity"]["execution_configuration_identity"]
        != "engine-a"
    )
    store.close()


def test_ticket16_artifact_rejects_replacement_and_non_standalone_payloads(tmp_path):
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    store.save_project(_project())
    artifact = _artifact()
    store.save_ticket16_development_artifact(artifact)

    with pytest.raises(ImmutableResearchRecordConflictError):
        changed_evidence = _artifact()
        _rebind_execution_identity(changed_evidence["evidence"], "ticket16-execution-b")
        changed_evidence["execution_configuration_identity"] = "ticket16-execution-b"
        store.save_ticket16_development_artifact(changed_evidence)
    with pytest.raises(ImmutableResearchRecordConflictError):
        store.save_ticket16_development_artifact(
            {**artifact, "selection_id": "selection-other"}
        )
    for kind in ("ticket17-panel-robustness/v1", "research-trial-artifact/v1"):
        with pytest.raises(ValueError, match="only standalone Ticket 16"):
            store.save_ticket16_development_artifact(
                {**artifact, "artifact_kind": kind}
            )
    nested_projection = {
        **artifact,
        "artifact_kind": "ticket17-panel-robustness/v1",
        "evidence": {"panel": {"walk_forward": {"identity": "nested"}}},
    }
    with pytest.raises(ValueError, match="only standalone Ticket 16"):
        store.save_ticket16_development_artifact(nested_projection)
    store.close()


def test_ticket16_artifact_requires_project_and_development_evidence(tmp_path):
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    with pytest.raises(KeyError, match="missing-project"):
        store.save_ticket16_development_artifact(
            {**_artifact(), "project_id": "missing-project"}
        )
    store.save_project(_project())
    with pytest.raises(ValueError, match="development scoped"):
        store.save_ticket16_development_artifact(
            {**_artifact(), "data_role": "holdout"}
        )
    with pytest.raises(ValueError, match="invalid envelope"):
        store.save_ticket16_development_artifact(
            {**_artifact(), "panel": {"walk_forward": {}}}
        )
    store.close()


def test_ticket16_store_rejects_shape_only_and_mismatched_development_evidence(
    tmp_path,
):
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    store.save_project(_project())
    arbitrary = _artifact()
    arbitrary["evidence"] = {
        "schema": "walk-forward-return-activity-evidence/v1",
        "identity": {},
    }
    with pytest.raises(ValueError, match="content identity"):
        store.save_ticket16_development_artifact(arbitrary)

    mismatched = _artifact()
    mismatched["evidence"]["identity"]["development_dataset_identity"] = (
        "other-derived-data"
    )
    with pytest.raises(ValueError, match="development snapshot"):
        store.save_ticket16_development_artifact(mismatched)
    store.close()


def test_ticket16_store_accepts_current_walk_forward_methodology_identity(
    tmp_path,
):
    artifact = _artifact()
    evidence = artifact["evidence"]
    methodology = evidence["methodology"]
    methodology["schema"] = "walk-forward-methodology/v2"
    methodology.pop("identity", None)
    methodology["identity"] = stable_identity(
        "walk-forward-methodology/v2", methodology
    )
    snapshot = evidence.pop("development_snapshot")
    evidence["data_window_contract"]["development_snapshot"] = snapshot
    _seal_evidence(evidence)

    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    store.save_project(_project())
    store.save_ticket16_development_artifact(artifact)
    store.close()


def test_ticket16_artifact_retrieval_verifies_persisted_content_digest(tmp_path):
    database = tmp_path / "studio.sqlite3"
    store = SqliteStudioRunStore(database)
    store.save_project(_project())
    store.save_ticket16_development_artifact(_artifact())
    store.close()

    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE studio_research_ticket16_artifacts SET artifact_json = ?",
            ('{"artifact_kind":"ticket16-standalone-development/v1"}',),
        )

    with SqliteStudioRunStore(database) as reopened:
        with pytest.raises(ValueError, match="digest mismatch"):
            reopened.get_ticket16_development_artifact(_lookup())
