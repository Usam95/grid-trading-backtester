from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import app
from backend.schemas import ResearchProject
from backend.studio_runs import SqliteStudioRunStore, studio_run_store


def _client(tmp_path: Path) -> TestClient:
    database = tmp_path / "studio.sqlite3"

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    return TestClient(app)


def test_resume_cursor_is_durable_without_advancing_project_revision(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    try:
        created = client.post(
            "/api/studio/research/projects", json={"name": "Resume"}
        )
        assert created.status_code == 201, created.text
        project = created.json()

        response = client.patch(
            f"/api/studio/research/projects/{project['id']}/resume-step",
            json={"resume_step": "results"},
        )

        assert response.status_code == 200, response.text
        updated = response.json()
        assert updated["resume_step"] == "results"
        assert updated["revision"] == project["revision"]
        assert updated["updated_at"] == project["updated_at"]

        reopened = client.get(
            f"/api/studio/research/projects/{project['id']}"
        )
        assert reopened.status_code == 200, reopened.text
        assert reopened.json()["resume_step"] == "results"
    finally:
        app.dependency_overrides.clear()


def test_core_patch_preserves_resume_cursor_written_after_its_snapshot(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    now = datetime.now(timezone.utc)
    initial = ResearchProject(
        id="ticket148-project",
        name="Initial",
        revision=1,
        lifecycle_state="draft",
        resume_step="data",
        created_at=now,
        updated_at=now,
    )
    with SqliteStudioRunStore(database) as seed:
        seed.save_project(initial)

    with (
        SqliteStudioRunStore(database) as stale_writer,
        SqliteStudioRunStore(database) as cursor_writer,
    ):
        stale_snapshot = stale_writer.get_project(initial.id)
        assert stale_snapshot is not None
        saved_cursor = cursor_writer.update_project_resume_step(
            initial.id, "candidates"
        )
        assert saved_cursor is not None
        core_update = stale_snapshot.model_copy(
            update={
                "name": "Renamed",
                "revision": 2,
                "updated_at": datetime.now(timezone.utc),
            }
        )

        stale_writer.update_project_atomic(
            core_update,
            expected_revision=1,
            preserve_resume_step=True,
        )
        current = stale_writer.get_project(initial.id)

    assert current is not None
    assert current.name == "Renamed"
    assert current.revision == 2
    assert current.resume_step == "candidates"
