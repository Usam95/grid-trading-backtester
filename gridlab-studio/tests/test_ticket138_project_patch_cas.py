from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.schemas import ResearchProject
from backend.studio_runs import (
    ProjectRevisionConflictError,
    SqliteStudioRunStore,
    studio_run_store,
)


REFERENCE_FIELDS = (
    "data",
    "configuration",
    "benchmark",
    "search",
    "results",
    "candidate",
)


def _client(tmp_path: Path) -> TestClient:
    database = tmp_path / "studio.sqlite3"

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    return TestClient(app)


def test_project_patch_uses_store_revision_cas_across_connections(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    now = datetime.now(timezone.utc)
    project = ResearchProject(
        id="ticket138-project",
        name="Initial",
        revision=1,
        lifecycle_state="draft",
        resume_step="data",
        created_at=now,
        updated_at=now,
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)

    with (
        SqliteStudioRunStore(database) as first_writer,
        SqliteStudioRunStore(database) as stale_writer,
    ):
        first_snapshot = first_writer.get_project(project.id)
        stale_snapshot = stale_writer.get_project(project.id)
        assert first_snapshot is not None
        assert stale_snapshot is not None
        first_update = first_snapshot.model_copy(
            update={
                "name": "First writer",
                "revision": 2,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        stale_update = stale_snapshot.model_copy(
            update={
                "name": "Stale writer",
                "revision": 2,
                "updated_at": datetime.now(timezone.utc),
            }
        )

        first_writer.update_project_atomic(first_update, expected_revision=1)
        with pytest.raises(ProjectRevisionConflictError) as conflict:
            stale_writer.update_project_atomic(stale_update, expected_revision=1)

        current = stale_writer.get_project(project.id)

    assert conflict.value.expected_revision == 1
    assert conflict.value.actual_revision == 2
    assert current is not None
    assert current.name == "First writer"
    assert current.revision == 2


@pytest.mark.parametrize("reference_field", REFERENCE_FIELDS)
def test_generic_project_patch_rejects_every_reference_field(
    tmp_path: Path, reference_field: str
) -> None:
    client = _client(tmp_path)
    try:
        created = client.post(
            "/api/studio/research/projects", json={"name": "Reference guard"}
        )
        assert created.status_code == 201, created.text
        project = created.json()

        response = client.patch(
            f"/api/studio/research/projects/{project['id']}",
            json={
                "expected_revision": project["revision"],
                "references": {reference_field: "unverified-reference"},
            },
        )

        assert response.status_code == 400, response.text
        detail = response.json()["detail"]
        assert "verified" in detail and "endpoint" in detail
        current = client.get(
            f"/api/studio/research/projects/{project['id']}"
        ).json()
        assert current["revision"] == project["revision"]
        assert current["references"][reference_field] is None
    finally:
        app.dependency_overrides.clear()
