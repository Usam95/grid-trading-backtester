from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import app
from backend.studio_runs import SqliteStudioRunStore, studio_run_store


def _client(tmp_path: Path) -> TestClient:
    def override_store():
        with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    return TestClient(app)


def test_create_list_open_project_is_backend_owned(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        created = client.post(
            "/api/studio/research/projects", json={"name": "  BTCEUR sweep  "}
        )
        assert created.status_code == 201, created.text
        project = created.json()
        assert project["name"] == "BTCEUR sweep"
        assert project["revision"] == 1
        assert project["lifecycle_state"] == "draft"
        assert project["resume_step"] == "data"
        assert project["created_at"] and project["updated_at"]
        # Typed optional references are exposed but empty on a fresh project.
        assert set(project["references"]) == {
            "data",
            "configuration",
            "benchmark",
            "search",
            "results",
            "candidate",
        }
        assert all(value is None for value in project["references"].values())

        listing = client.get("/api/studio/research/projects").json()
        assert [item["id"] for item in listing] == [project["id"]]

        opened = client.get(f"/api/studio/research/projects/{project['id']}")
        assert opened.status_code == 200
        assert opened.json()["id"] == project["id"]
    finally:
        app.dependency_overrides.clear()


def test_missing_project_returns_404(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        assert client.get("/api/studio/research/projects/nope").status_code == 404
        stale = client.patch(
            "/api/studio/research/projects/nope",
            json={"expected_revision": 1, "name": "x"},
        )
        assert stale.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_candidate_reference_requires_verified_decision_endpoint(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "Candidate guard"}
        ).json()
        response = client.patch(
            f"/api/studio/research/projects/{project['id']}",
            json={
                "expected_revision": project["revision"],
                "references": {"candidate": "fabricated-selection"},
            },
        )
        assert response.status_code == 400
        assert "verified candidate-decision endpoint" in response.json()["detail"]
        current = client.get(f"/api/studio/research/projects/{project['id']}").json()
        assert current["revision"] == project["revision"]
        assert current["references"]["candidate"] is None
    finally:
        app.dependency_overrides.clear()


def test_rename_and_resume_update_increments_revision_without_binding_references(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "Initial"}
        ).json()
        renamed = client.patch(
            f"/api/studio/research/projects/{project['id']}",
            json={
                "expected_revision": 1,
                "name": "Renamed",
                "resume_step": "research",
            },
        )
        assert renamed.status_code == 200, renamed.text
        body = renamed.json()
        assert body["name"] == "Renamed"
        assert body["revision"] == 2
        assert body["resume_step"] == "research"
        assert body["references"]["data"] is None
        blocked_reference_update = client.patch(
            f"/api/studio/research/projects/{project['id']}",
            json={
                "expected_revision": 2,
                "references": {"configuration": "config:v1"},
            },
        )
        assert blocked_reference_update.status_code == 400
        assert "verified binding endpoints" in blocked_reference_update.json()["detail"]
        current = client.get(f"/api/studio/research/projects/{project['id']}").json()
        assert current["references"]["configuration"] is None
        assert current["revision"] == 2
    finally:
        app.dependency_overrides.clear()


def test_stale_revision_is_rejected_not_last_write_wins(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "Race"}
        ).json()
        first = client.patch(
            f"/api/studio/research/projects/{project['id']}",
            json={"expected_revision": 1, "name": "First writer"},
        )
        assert first.status_code == 200
        assert first.json()["revision"] == 2
        # A second browser view still holding revision 1 must be refused.
        stale = client.patch(
            f"/api/studio/research/projects/{project['id']}",
            json={"expected_revision": 1, "name": "Stale writer"},
        )
        assert stale.status_code == 409, stale.text
        assert "stale project revision" in stale.json()["detail"]
        current = client.get(
            f"/api/studio/research/projects/{project['id']}"
        ).json()
        assert current["name"] == "First writer"
        assert current["revision"] == 2
    finally:
        app.dependency_overrides.clear()


def test_valid_lifecycle_progression(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "Lifecycle"}
        ).json()
        revision = project["revision"]
        for state in [
            "ready",
            "running",
            "completed",
        ]:
            response = client.patch(
                f"/api/studio/research/projects/{project['id']}",
                json={"expected_revision": revision, "lifecycle_state": state},
            )
            assert response.status_code == 200, (state, response.text)
            body = response.json()
            assert body["lifecycle_state"] == state
            revision = body["revision"]
        for state in ("candidate_selected", "handed_off"):
            response = client.patch(
                f"/api/studio/research/projects/{project['id']}",
                json={"expected_revision": revision, "lifecycle_state": state},
            )
            assert response.status_code == 400
            assert "verified decision endpoints" in response.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_invalid_lifecycle_transition_fails_closed(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "Bad transition"}
        ).json()
        # draft -> handed_off is not a legal edge.
        response = client.patch(
            f"/api/studio/research/projects/{project['id']}",
            json={"expected_revision": 1, "lifecycle_state": "handed_off"},
        )
        assert response.status_code == 400, response.text
        assert "verified decision endpoints" in response.json()["detail"]
        # The stored record is untouched by the rejected transition.
        current = client.get(
            f"/api/studio/research/projects/{project['id']}"
        ).json()
        assert current["lifecycle_state"] == "draft"
        assert current["revision"] == 1
    finally:
        app.dependency_overrides.clear()


def test_project_survives_reopen_from_a_fresh_store(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "Durable"}
        ).json()
    finally:
        app.dependency_overrides.clear()
    # Simulate a browser refresh reopening the same backend project id.
    with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
        reopened = store.get_project(project["id"])
    assert reopened is not None
    assert reopened.name == "Durable"
    assert reopened.revision == 1


def test_empty_update_is_rejected(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        project = client.post(
            "/api/studio/research/projects", json={"name": "NoOp"}
        ).json()
        response = client.patch(
            f"/api/studio/research/projects/{project['id']}",
            json={"expected_revision": 1},
        )
        assert response.status_code == 422, response.text
    finally:
        app.dependency_overrides.clear()
