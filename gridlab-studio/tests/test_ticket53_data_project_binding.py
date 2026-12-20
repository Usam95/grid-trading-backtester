from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app import app, studio_production_panel_repository
from backend.studio_analysis import DatasetAnalysisService
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from archive_test_support import PRODUCTION_ARCHIVE as ARCHIVE


@pytest.fixture(autouse=True)
def _bind_test_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRIDLAB_STUDIO_PRODUCTION_ARCHIVE", str(ARCHIVE))


def _client(tmp_path: Path, *, raise_server_exceptions: bool = True) -> TestClient:
    def override_store():
        with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


class _PendingArchiveRepository:
    def get(self, *, refresh: bool = False) -> dict[str, Any]:
        del refresh
        return {
            "preview": {
                "symbols": [
                    {"symbol": "LTCEUR", "pending_partitions": 2},
                    {"symbol": "DOGEEUR", "pending_partitions": 3},
                ]
            }
        }


def _use_pending_archive_repository() -> None:
    app.dependency_overrides[studio_production_panel_repository] = (
        lambda: _PendingArchiveRepository()
    )


def _iso(value: object) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _dataset(symbol: str) -> dict[str, Any]:
    browser = DatasetAnalysisService(ARCHIVE).datasets()
    return next(item for item in browser["datasets"] if item["symbol"] == symbol)


def _resolve(
    client: TestClient, symbol: str, start: str, end: str, **extra: object
) -> dict[str, Any]:
    response = client.post(
        "/api/studio/gridlab/datasets/selection",
        json={"symbol": symbol, "start": _iso(start), "end": _iso(end), **extra},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _project(client: TestClient, name: str = "Ticket 53") -> dict[str, Any]:
    created = client.post("/api/studio/research/projects", json={"name": name})
    assert created.status_code == 201, created.text
    return created.json()


# --- Readiness are two distinct backend facts -------------------------------


def test_selection_exposes_separate_analysis_and_strict_replay_readiness(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    try:
        dataset = _dataset("BTCEUR")
        verified = dataset["verified_ranges"][0]
        resolved = _resolve(client, "BTCEUR", verified["start"], verified["end"])
        assert resolved["analysis_readiness"] == "ready"
        assert resolved["strict_replay_readiness"] == "ready"
        # The unqualified field never presents partial descriptive coverage as
        # strict-replay ready; here both agree because the range is verified.
        assert resolved["readiness"] == "ready"
    finally:
        app.dependency_overrides.clear()


# --- Blocked descriptive analysis validates against the typed contract ------


def test_blocked_analysis_validates_against_typed_contract(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        dataset = _dataset("BTCEUR")
        # A range far outside any downloaded coverage is refused, not analysed.
        response = client.post(
            f"/api/studio/datasets/{dataset['dataset_id']}/analysis",
            json={
                "start": "1999-01-01T00:00:00+00:00",
                "end": "1999-01-02T00:00:00+00:00",
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "blocked"
        assert body["analysis"] is None
        assert body["quality"] is None
        assert body["failure_reasons"], "a blocked analysis must state its reason"
    finally:
        app.dependency_overrides.clear()


def test_analysis_profile_is_constrained_to_versioned_values(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        dataset = _dataset("BTCEUR")
        response = client.post(
            f"/api/studio/datasets/{dataset['dataset_id']}/analysis",
            json={
                "start": "2025-01-02T00:00:00+00:00",
                "end": "2025-01-03T00:00:00+00:00",
                "profile": "descriptive.v99",
            },
        )
        assert response.status_code == 422, response.text
    finally:
        app.dependency_overrides.clear()


# --- Explicit binding, refresh, durable identities --------------------------


def test_strict_range_binds_explicitly_and_survives_refresh(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        dataset = _dataset("BTCEUR")
        verified = dataset["verified_ranges"][0]
        resolved = _resolve(client, "BTCEUR", verified["start"], verified["end"])
        project = _project(client)

        # Merely resolving a selection never binds it to the project.
        assert (
            client.get(
                f"/api/studio/research/projects/{project['id']}/data-selection"
            ).status_code
            == 404
        )

        bind = client.post(
            f"/api/studio/research/projects/{project['id']}/data-selection",
            json={
                "expected_revision": project["revision"],
                "symbol": "BTCEUR",
                "start": _iso(verified["start"]),
                "end": _iso(verified["end"]),
                "role": "strict_replay",
                "dataset_identity": resolved["dataset_identity"],
                "range_identity": resolved["range_identity"],
            },
        )
        assert bind.status_code == 201, bind.text
        payload = bind.json()
        selection = payload["selection"]
        assert payload["project"]["revision"] == project["revision"] + 1
        assert payload["project"]["references"]["data"] == selection["selection_id"]
        assert selection["role"] == "strict_replay"
        assert selection["dataset_identity"] == resolved["dataset_identity"]
        assert selection["range_identity"] == resolved["range_identity"]
        assert float(selection["activation_price"]) > 0
        assert verified["start"] <= selection["activation_timestamp"] < verified["end"]
        assert selection["strict_replay_readiness"] == "ready"

        # A refresh resolves the same durable record and identities.
        refreshed = client.get(
            f"/api/studio/research/projects/{project['id']}/data-selection"
        )
        assert refreshed.status_code == 200, refreshed.text
        stored = refreshed.json()
        assert stored["selection_id"] == selection["selection_id"]
        assert stored["dataset_identity"] == resolved["dataset_identity"]
        assert stored["range_identity"] == resolved["range_identity"]
        assert stored["activation_price"] == selection["activation_price"]
        assert stored["activation_timestamp"] == selection["activation_timestamp"]
        assert stored["partition_identities"] == selection["partition_identities"]
        assert stored["project_revision"] == project["revision"] + 1
    finally:
        app.dependency_overrides.clear()


def test_workspace_lists_symbol_states_and_bound_selection(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        project = _project(client)
        workspace = client.get(
            f"/api/studio/research/projects/{project['id']}/data-workspace"
        )
        assert workspace.status_code == 200, workspace.text
        body = workspace.json()
        states = {item["symbol"]: item["state"] for item in body["symbols"]}
        assert states, "every backend-listed symbol carries a text state"
        assert set(states.values()) <= {
            "available_locally",
            "partially_downloaded",
            "not_downloaded",
            "blocked",
        }
        # A symbol with pending partitions reads as partially downloaded.
        assert states.get("LTCEUR") == "partially_downloaded"
        assert all(
            item["analysis_readiness"] in {"ready", "partial", "blocked", "unavailable"}
            and item["strict_replay_readiness"]
            in {"ready", "pending", "blocked", "unavailable"}
            for item in body["symbols"]
        )
        assert body["selection"] is None
    finally:
        app.dependency_overrides.clear()


def test_workspace_projects_only_selected_symbol_facts(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        project = _project(client)
        response = client.get(
            f"/api/studio/research/projects/{project['id']}/data-workspace",
            params={"symbol": "BTCEUR"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert "BTCEUR" in {item["symbol"] for item in body["symbols"]}
        assert [item["symbol"] for item in body["datasets"]] == ["BTCEUR"]
        assert all(
            job["scope"] == "all" or job["symbol"] == "BTCEUR"
            for job in body["acquisitions"]
        )
        assert all(reason.startswith("BTCEUR") for reason in body["blocking_reasons"])
    finally:
        app.dependency_overrides.clear()


# --- Fail-closed guards ------------------------------------------------------


def test_descriptive_role_cannot_be_admitted_to_executable_project(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    try:
        dataset = _dataset("BTCEUR")
        verified = dataset["verified_ranges"][0]
        resolved = _resolve(client, "BTCEUR", verified["start"], verified["end"])
        project = _project(client)
        response = client.post(
            f"/api/studio/research/projects/{project['id']}/data-selection",
            json={
                "expected_revision": project["revision"],
                "symbol": "BTCEUR",
                "start": _iso(verified["start"]),
                "end": _iso(verified["end"]),
                "role": "descriptive",
                "dataset_identity": resolved["dataset_identity"],
                "range_identity": resolved["range_identity"],
            },
        )
        assert response.status_code == 400, response.text
        assert "descriptive-only" in response.json()["detail"]
        assert (
            client.get(
                f"/api/studio/research/projects/{project['id']}/data-selection"
            ).status_code
            == 404
        )
    finally:
        app.dependency_overrides.clear()


def test_pending_strict_range_is_refused_and_binds_nothing(tmp_path: Path) -> None:
    client = _client(tmp_path)
    try:
        dataset = _dataset("BTCEUR")
        pending = dataset["analysis_ranges"][0]
        resolved = _resolve(client, "BTCEUR", pending["start"], pending["end"])
        assert resolved["strict_replay_readiness"] in {"pending", "unavailable"}
        project = _project(client)
        response = client.post(
            f"/api/studio/research/projects/{project['id']}/data-selection",
            json={
                "expected_revision": project["revision"],
                "symbol": "BTCEUR",
                "start": _iso(pending["start"]),
                "end": _iso(pending["end"]),
                "role": "strict_replay",
                "dataset_identity": resolved["dataset_identity"],
                "range_identity": resolved["range_identity"],
            },
        )
        assert response.status_code == 400, response.text
        assert "strict replay requires a verified range" in response.json()["detail"]
        assert (
            client.get(
                f"/api/studio/research/projects/{project['id']}/data-selection"
            ).status_code
            == 404
        )
    finally:
        app.dependency_overrides.clear()


def test_stale_revision_bind_is_refused_without_creating_a_record(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    try:
        dataset = _dataset("BTCEUR")
        verified = dataset["verified_ranges"][0]
        resolved = _resolve(client, "BTCEUR", verified["start"], verified["end"])
        project = _project(client)
        response = client.post(
            f"/api/studio/research/projects/{project['id']}/data-selection",
            json={
                "expected_revision": project["revision"] + 5,
                "symbol": "BTCEUR",
                "start": _iso(verified["start"]),
                "end": _iso(verified["end"]),
                "role": "strict_replay",
                "dataset_identity": resolved["dataset_identity"],
                "range_identity": resolved["range_identity"],
            },
        )
        assert response.status_code == 409, response.text
        assert "stale project revision" in response.json()["detail"]
        current = client.get(f"/api/studio/research/projects/{project['id']}").json()
        assert current["revision"] == project["revision"]
        assert current["references"]["data"] is None
    finally:
        app.dependency_overrides.clear()


def test_generic_project_patch_cannot_bypass_verified_data_binding(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    try:
        project = _project(client)
        response = client.patch(
            f"/api/studio/research/projects/{project['id']}",
            json={
                "expected_revision": project["revision"],
                "references": {"data": "unverified-selection"},
            },
        )
        assert response.status_code == 400, response.text
        assert "verified data-selection binding endpoint" in response.json()["detail"]
        current = client.get(f"/api/studio/research/projects/{project['id']}").json()
        assert current["revision"] == project["revision"]
        assert current["references"]["data"] is None
    finally:
        app.dependency_overrides.clear()


def test_atomic_bind_rolls_back_selection_when_project_write_fails(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path, raise_server_exceptions=False)
    try:
        dataset = _dataset("BTCEUR")
        verified = dataset["verified_ranges"][0]
        resolved = _resolve(client, "BTCEUR", verified["start"], verified["end"])
        project = _project(client)
        with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
            store._connection.execute(  # noqa: SLF001 - fault-injection seam
                "CREATE TRIGGER fail_ticket53_project_update "
                "BEFORE UPDATE ON studio_research_projects "
                "BEGIN SELECT RAISE(ABORT, 'forced project failure'); END"
            )
            store._connection.commit()  # noqa: SLF001

        response = client.post(
            f"/api/studio/research/projects/{project['id']}/data-selection",
            json={
                "expected_revision": project["revision"],
                "symbol": "BTCEUR",
                "start": _iso(verified["start"]),
                "end": _iso(verified["end"]),
                "role": "strict_replay",
                "dataset_identity": resolved["dataset_identity"],
                "range_identity": resolved["range_identity"],
            },
        )
        assert response.status_code == 500
        with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
            selection_count = store._connection.execute(  # noqa: SLF001
                "SELECT COUNT(*) FROM studio_research_data_selections"
            ).fetchone()[0]
            current = store.get_project(project["id"])
        assert selection_count == 0
        assert current is not None
        assert current.revision == project["revision"]
        assert current.references.data is None
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("identity_field", ["dataset_identity", "range_identity"])
def test_identity_mismatch_bind_is_refused(
    tmp_path: Path, identity_field: str
) -> None:
    client = _client(tmp_path)
    try:
        dataset = _dataset("BTCEUR")
        verified = dataset["verified_ranges"][0]
        resolved = _resolve(client, "BTCEUR", verified["start"], verified["end"])
        project = _project(client)
        bogus = "0" * 64
        bind_request = {
            "expected_revision": project["revision"],
            "symbol": "BTCEUR",
            "start": _iso(verified["start"]),
            "end": _iso(verified["end"]),
            "role": "strict_replay",
            "dataset_identity": resolved["dataset_identity"],
            "range_identity": resolved["range_identity"],
        }
        bind_request[identity_field] = bogus
        response = client.post(
            f"/api/studio/research/projects/{project['id']}/data-selection",
            json=bind_request,
        )
        assert response.status_code == 400, response.text
        assert f"{identity_field.replace('_', ' ')} mismatch" in response.json()[
            "detail"
        ]
        current = client.get(
            f"/api/studio/research/projects/{project['id']}"
        ).json()
        assert current["revision"] == project["revision"]
        assert current["references"]["data"] is None
        assert client.get(
            f"/api/studio/research/projects/{project['id']}/data-selection"
        ).status_code == 404
    finally:
        app.dependency_overrides.clear()


# --- Rebind preserves completed work and stales dependent drafts ------------


def test_rebind_stales_dependent_drafts_but_preserves_completed_results(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    try:
        btc = _dataset("BTCEUR")
        btc_range = btc["verified_ranges"][0]
        btc_resolved = _resolve(client, "BTCEUR", btc_range["start"], btc_range["end"])
        project = _project(client)
        first = client.post(
            f"/api/studio/research/projects/{project['id']}/data-selection",
            json={
                "expected_revision": project["revision"],
                "symbol": "BTCEUR",
                "start": _iso(btc_range["start"]),
                "end": _iso(btc_range["end"]),
                "role": "strict_replay",
                "dataset_identity": btc_resolved["dataset_identity"],
                "range_identity": btc_resolved["range_identity"],
            },
        ).json()
        revision = first["project"]["revision"]

        # Attach an in-flight draft and a completed, immutable result.
        # Generic PATCH no longer binds project references; seed this focused
        # pre-rebind state directly through the store boundary instead.
        with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
            current = store.get_project(project["id"])
            assert current is not None
            patched = current.model_copy(
                update={
                    "revision": current.revision + 1,
                    "references": current.references.model_copy(
                        update={
                            "configuration": "config:draft-1",
                            "results": "results:immutable-1",
                        }
                    ),
                }
            )
            store.save_project(patched)
        revision = patched.revision

        # Rebind to a different symbol/dataset entirely.
        sol = _dataset("SOLEUR")
        sol_range = sol["verified_ranges"][0]
        sol_resolved = _resolve(client, "SOLEUR", sol_range["start"], sol_range["end"])
        rebind = client.post(
            f"/api/studio/research/projects/{project['id']}/data-selection",
            json={
                "expected_revision": revision,
                "symbol": "SOLEUR",
                "start": _iso(sol_range["start"]),
                "end": _iso(sol_range["end"]),
                "role": "strict_replay",
                "dataset_identity": sol_resolved["dataset_identity"],
                "range_identity": sol_resolved["range_identity"],
            },
        )
        assert rebind.status_code == 201, rebind.text
        payload = rebind.json()
        assert payload["staled_dependencies"] == ["configuration"]
        references = payload["project"]["references"]
        # The draft is staled; the completed result is preserved untouched.
        assert references["configuration"] is None
        assert references["results"] == "results:immutable-1"
        assert references["data"] == payload["selection"]["selection_id"]
        assert payload["selection"]["symbol"] == "SOLEUR"
        assert payload["selection"]["staled_dependencies"] == {
            "configuration": "config:draft-1"
        }
        refreshed = client.get(
            f"/api/studio/research/projects/{project['id']}/data-selection"
        ).json()
        assert refreshed["staled_dependencies"] == {"configuration": "config:draft-1"}
    finally:
        app.dependency_overrides.clear()


def test_rebinding_same_range_creates_new_immutable_selection_record(
    tmp_path: Path,
) -> None:
    client = _client(tmp_path)
    try:
        dataset = _dataset("BTCEUR")
        verified = dataset["verified_ranges"][0]
        resolved = _resolve(client, "BTCEUR", verified["start"], verified["end"])
        project = _project(client)

        def bind(revision: int) -> dict[str, Any]:
            response = client.post(
                f"/api/studio/research/projects/{project['id']}/data-selection",
                json={
                    "expected_revision": revision,
                    "symbol": "BTCEUR",
                    "start": _iso(verified["start"]),
                    "end": _iso(verified["end"]),
                    "role": "strict_replay",
                    "dataset_identity": resolved["dataset_identity"],
                    "range_identity": resolved["range_identity"],
                },
            )
            assert response.status_code == 201, response.text
            return response.json()

        first = bind(project["revision"])
        second = bind(first["project"]["revision"])
        assert second["selection"]["selection_id"] != first["selection"]["selection_id"]
        with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
            original = store.get_data_selection(first["selection"]["selection_id"])
            replacement = store.get_data_selection(second["selection"]["selection_id"])
        assert original is not None and replacement is not None
        assert original.project_revision == first["project"]["revision"]
        assert replacement.project_revision == second["project"]["revision"]
    finally:
        app.dependency_overrides.clear()


# --- Acquisition lifecycle ---------------------------------------------------


def test_overlapping_acquisition_reuses_active_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Keep the job durable and QUEUED by stubbing the worker thread body.
    monkeypatch.setattr("backend.app._execute_archive_sync_job", lambda *_: None)
    # This route needs only the pending-symbol inventory. The real repository
    # probes Binance metadata while constructing it.
    _use_pending_archive_repository()
    client = _client(tmp_path)
    try:
        first = client.post(
            "/api/studio/archives/binance/eur/synchronize/jobs?symbol=LTCEUR"
        )
        assert first.status_code == 202, first.text
        second = client.post(
            "/api/studio/archives/binance/eur/synchronize/jobs?symbol=LTCEUR"
        )
        assert second.status_code == 202, second.text
        # The same active job is reused rather than duplicating the download.
        assert second.json()["id"] == first.json()["id"]
        # The archive has one authoritative writer. An unrelated symbol is not
        # incorrectly reused, but it cannot start a concurrent index writer.
        other = client.post(
            "/api/studio/archives/binance/eur/synchronize/jobs?symbol=DOGEEUR"
        )
        assert other.status_code == 409, other.text
        assert "already active" in other.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_symbol_acquisition_reuses_active_all_symbol_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("backend.app._execute_archive_sync_job", lambda *_: None)
    _use_pending_archive_repository()
    client = _client(tmp_path)
    try:
        all_symbols = client.post("/api/studio/archives/binance/eur/synchronize/jobs")
        assert all_symbols.status_code == 202, all_symbols.text
        symbol = client.post(
            "/api/studio/archives/binance/eur/synchronize/jobs?symbol=LTCEUR"
        )
        assert symbol.status_code == 202, symbol.text
        assert symbol.json()["id"] == all_symbols.json()["id"]
    finally:
        app.dependency_overrides.clear()


def test_cancel_transitions_active_job_and_is_idempotent_on_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend import app as app_module

    execute_archive_sync_job = app_module._execute_archive_sync_job
    monkeypatch.setattr("backend.app._execute_archive_sync_job", lambda *_: None)
    _use_pending_archive_repository()
    client = _client(tmp_path)
    try:
        job = client.post(
            "/api/studio/archives/binance/eur/synchronize/jobs?symbol=LTCEUR"
        ).json()
        cancel = client.post(
            f"/api/studio/archives/binance/eur/synchronize/jobs/{job['id']}/cancel"
        )
        assert cancel.status_code == 200, cancel.text
        assert cancel.json()["status"] == "CANCELLING"

        execute_archive_sync_job(job["id"], tmp_path / "studio.sqlite3")
        with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
            stopped = store.get_archive_job(job["id"])
        assert stopped is not None
        assert stopped.status == "CANCELLED"

        # A terminal job is returned unchanged (idempotent cancel).
        with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
            store.save_archive_job(stopped.model_copy(update={"status": "COMPLETED"}))
        again = client.post(
            f"/api/studio/archives/binance/eur/synchronize/jobs/{job['id']}/cancel"
        )
        assert again.status_code == 200
        assert again.json()["status"] == "COMPLETED"
    finally:
        app.dependency_overrides.clear()


def test_worker_marks_job_cancelled_when_synchronize_reports_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "studio.sqlite3"

    class _FakeRepo:
        def synchronize(self, **_: object) -> dict[str, object]:
            return {"cancelled": True, "blocking_reasons": []}

    monkeypatch.setattr(
        "backend.app.studio_production_panel_repository", lambda: _FakeRepo()
    )
    from backend import app as app_module
    from backend.schemas import ArchiveSyncJob

    now = datetime.now().astimezone()
    job = ArchiveSyncJob(
        id="job-cancel",
        status="QUEUED",
        scope="symbol",
        symbol="LTCEUR",
        created_at=now,
        updated_at=now,
        total_partitions=3,
        completed_partitions=0,
        failed_partitions=0,
        progress=0,
        phase="QUEUED",
    )
    with SqliteStudioRunStore(database) as store:
        store.save_archive_job(job)

    app_module._execute_archive_sync_job("job-cancel", database)

    with SqliteStudioRunStore(database) as store:
        finalised = store.get_archive_job("job-cancel")
    assert finalised is not None
    assert finalised.status == "CANCELLED"
    assert finalised.phase == "CANCELLED"


def test_concurrent_cancel_cannot_be_overwritten_by_worker_completion(
    tmp_path: Path,
) -> None:
    from backend import app as app_module
    from backend.schemas import ArchiveSyncJob

    database = tmp_path / "studio.sqlite3"
    now = datetime.now().astimezone()
    job = ArchiveSyncJob(
        id="job-race",
        status="RUNNING",
        scope="symbol",
        symbol="LTCEUR",
        created_at=now,
        updated_at=now,
        total_partitions=2,
        completed_partitions=1,
        failed_partitions=0,
        progress=50,
        phase="DOWNLOADING",
    )
    with SqliteStudioRunStore(database) as store:
        store.save_archive_job(job)
        cancelling = store.update_archive_job_atomic(
            job.id,
            updates={"status": "CANCELLING", "phase": "CANCELLING", "updated_at": now},
        )
    assert cancelling is not None and cancelling.status == "CANCELLING"

    # A worker that made its terminal decision from a stale RUNNING snapshot
    # cannot erase the newer cancellation request.
    app_module._save_archive_job(
        database, job.id, status="COMPLETED", phase="COMPLETED", progress=100
    )
    with SqliteStudioRunStore(database) as store:
        finalised = store.get_archive_job(job.id)
    assert finalised is not None
    assert finalised.status == "CANCELLED"
    assert finalised.phase == "CANCELLED"
