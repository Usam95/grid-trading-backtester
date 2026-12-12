from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from backend import research_evidence_export
from backend.app import app
from backend.research_artifacts import canonical_json
from backend.research_evidence_export import (
    EVIDENCE_EXPORT_SCHEMA,
    EvidenceExportError,
    build_search_trial_evidence_export,
    verify_evidence_export,
)
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from test_ticket73_trial_artifacts import _artifact_job, _completed_trial, _project


def _saved_fixture(tmp_path: Path):
    project = _project()
    trial = _completed_trial(0)
    trial.result["engine"].update(
        rejections={"INSUFFICIENT_QUOTE": 3},
        equity_curve=[[0, 250.0], [99, 275.0]],
        bars=100,
    )
    job = _artifact_job(project.id, "export-job").model_copy(
        update={"trials": [trial]}
    )
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    store.save_project(project)
    store.save_research_search_job(job)
    persisted = store.get_research_search_job_status(job.id)
    assert persisted is not None
    result_id = persisted.trials[0].result_id
    assert result_id
    return project, persisted, result_id, store


def test_portable_export_reopens_exact_bound_result_and_metrics(tmp_path: Path):
    project, job, result_id, store = _saved_fixture(tmp_path)
    try:
        encoded = build_search_trial_evidence_export(
            project.id, job.id, 0, result_id, store
        )
        payload = verify_evidence_export(encoded)
    finally:
        store.close()

    assert payload["result_id"] == result_id
    assert payload["project_id"] == project.id
    assert payload["job_id"] == job.id
    assert payload["trial_ordinal"] == 0
    assert payload["identities"]["dataset"] == "dataset-57"
    assert payload["search_parameters"] == {"grid.levels": 12}
    assert payload["overview"]["net_return"] == 0.1
    engine = payload["sections"]["performance"]["payload"]["engine"]
    assert engine["bars"] == 100
    assert len(engine["equity_curve"]) == 2
    assert engine["rejections"] == {"INSUFFICIENT_QUOTE": 3}
    assert engine["metrics"] == {
        "total_return": 0.1,
        "max_drawdown": -0.04,
    }
    assert payload["manifest"]["dataset_identity"] == "dataset-57"
    assert payload["manifest"]["trial_ordinal"] == 0
    assert payload["manifest"]["sections"]["performance"]["payload_digest"].startswith(
        "sha256:"
    )
    assert set(payload["sections"]) == {
        "overview",
        "performance",
        "evidence_and_audit",
    }
    assert payload["section_availability"]["grid_and_trades"]["status"] == "unavailable"


def test_export_route_requires_exact_identity_and_uses_safe_fixed_filename(
    tmp_path: Path, monkeypatch
):
    project, job, result_id, store = _saved_fixture(tmp_path)
    monkeypatch.setitem(app.dependency_overrides, studio_run_store, lambda: store)
    try:
        base = (
            f"/api/studio/research/projects/{project.id}/results/"
            f"search-jobs/{job.id}/trials/0/export"
        )

        async def request_routes():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://studio.test"
            ) as client:
                success = await client.get(base, params={"result_id": result_id})
                mismatch = await client.get(
                    base, params={"result_id": "research-result:wrong"}
                )
                return success, mismatch

        response, stale = asyncio.run(request_routes())
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/json")
        assert response.headers["content-disposition"] == (
            'attachment; filename="research-evidence-0.json"'
        )
        assert response.headers["cache-control"] == "no-store"
        assert verify_evidence_export(response.content)["result_id"] == result_id
        operation = app.openapi()["paths"][
            "/api/studio/research/projects/{project_id}/results/"
            "search-jobs/{job_id}/trials/{ordinal}/export"
        ]["get"]
        assert "application/json" in operation["responses"]["200"]["content"]

        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "result_identity_mismatch"
    finally:
        app.dependency_overrides.pop(studio_run_store, None)
        store.close()


def test_independent_reader_rejects_tampering_version_and_restricted_sections():
    payload = {
        "project_id": "project",
        "job_id": "job",
        "trial_ordinal": 0,
        "result_id": "result",
        "identities": {"project": "project", "job": "job", "result": "result"},
        "search_parameters": {},
        "fixed_assumptions": {},
        "provenance": {},
        "overview": {"net_return": 0.1},
        "section_availability": {
            key: {"status": "available", "reason": "fixture"}
            for key in research_evidence_export.EXPORT_SECTION_KEYS
        },
        "sections": {
            "overview": {
                "artifact_id": "artifact",
                "artifact_digest": "sha256:artifact",
                "artifact_byte_length": 10,
                "payload": {"net_return": 0.1},
            }
        },
        "scope_notes": {},
    }
    encoded = research_evidence_export.create_evidence_export(payload)
    envelope = json.loads(encoded)
    assert envelope["schema_version"] == EVIDENCE_EXPORT_SCHEMA

    tampered = json.loads(encoded)
    tampered["payload"]["sections"]["overview"]["payload"]["net_return"] = 0.2
    with pytest.raises(EvidenceExportError, match="digest"):
        verify_evidence_export(canonical_json(tampered))

    wrong_version = json.loads(encoded)
    wrong_version["schema_version"] = "research-evidence-export/v99"
    with pytest.raises(EvidenceExportError, match="version"):
        verify_evidence_export(canonical_json(wrong_version))

    with pytest.raises(EvidenceExportError, match="holdout"):
        research_evidence_export.create_evidence_export(
            {
                **payload,
                "sections": {
                    "overview": {
                        "artifact_id": "artifact",
                        "artifact_digest": "sha256:artifact",
                        "artifact_byte_length": 10,
                        "payload": {"net_return": 0.1},
                    },
                    "evidence_and_audit": {
                        "artifact_id": "artifact",
                        "artifact_digest": "sha256:artifact",
                        "artifact_byte_length": 10,
                        "payload": {"locked_holdout": {}},
                    },
                },
            }
        )


def test_export_allows_order_reservations_but_rejects_protected_intervals():
    payload = {
        "project_id": "project",
        "job_id": "job",
        "trial_ordinal": 0,
        "result_id": "result",
        "identities": {"project": "project", "job": "job", "result": "result"},
        "search_parameters": {},
        "fixed_assumptions": {},
        "provenance": {},
        "overview": {},
        "section_availability": {
            key: {
                "status": "available" if key in {"overview", "grid_and_trades"} else "unavailable",
                "reason": "fixture",
            }
            for key in research_evidence_export.EXPORT_SECTION_KEYS
        },
        "sections": {
            key: {
                "artifact_id": "artifact",
                "artifact_digest": "sha256:artifact",
                "artifact_byte_length": 10,
                "payload": {"reserved_quote": "12.50"} if key == "grid_and_trades" else {},
            }
            for key in ("overview", "grid_and_trades")
        },
        "scope_notes": {},
    }
    reopened = verify_evidence_export(
        research_evidence_export.create_evidence_export(payload)
    )
    assert reopened["sections"]["grid_and_trades"]["payload"]["reserved_quote"] == "12.50"

    restricted = {
        **payload,
        "sections": {
            **payload["sections"],
            "evidence_and_audit": {
                "artifact_id": "artifact",
                "artifact_digest": "sha256:artifact",
                "artifact_byte_length": 10,
                "payload": {"reserved_interval": {"start": "2026-01"}},
            },
        },
    }
    with pytest.raises(EvidenceExportError, match="reserved or holdout"):
        research_evidence_export.create_evidence_export(restricted)
