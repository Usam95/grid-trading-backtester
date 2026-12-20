"""Synthetic, metadata-only route contract for candidate handoff preparation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from fastapi.testclient import TestClient
from fastapi import Depends, FastAPI

from backend.app import (
    app,
    candidate_holdout_package_store,
    get_research_candidate_decision_view,
    record_research_candidate_decision,
)
from backend.app import _assess_candidate_handoff, _ticket60_holdout_source
from backend.schemas import (
    ResearchCandidateDecisionRequest,
    ResearchProject,
    ResearchProjectReferences,
    ResearchSearchTrial,
)
from backend.studio_panels import studio_production_panel_repository
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from backend.panel_robustness_jobs import PANEL_ROBUSTNESS_JOB_CODE_IDENTITY
from gridlab.research.holdout_exposure import (
    ExposureCoverage,
    ExposureRange,
    ExposureSnapshot,
    historical_baseline_snapshot,
)
from gridlab.research.holdout_package import SQLiteHoldoutPackageStore
from gridlab.research.qualification_policy import QUALIFICATION_POLICY_ID
from backend.research_holdout_lifecycle import resolve_project_holdout_lifecycle


def test_holdout_source_resolves_only_exact_verified_interval_and_binds_inventory(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / "archive"
    root.mkdir()
    (root / "index.json").write_text("{}", encoding="utf-8")
    range_row = {
        "start": "2026-02-01T00:00:00+00:00",
        "end": "2026-12-01T00:00:00+00:00",
        "identity": "enclosing-verified-range",
    }
    inventory = {
        "metadata_state": "current",
        "inventory_identity": "snapshot-checksum-set-a",
        "datasets": [
            {
                "symbol": "TESTEUR",
                "dataset_identity": "dataset-a",
                "metadata_state": "current",
                "verified_ranges": [range_row],
            }
        ],
    }
    monkeypatch.setattr(
        "backend.app.production_archive_inventory", lambda *_args, **_kwargs: inventory
    )
    first = _ticket60_holdout_source(SimpleNamespace(root=root), "TESTEUR")
    assert first is not None
    assert first["range_identity"] != "enclosing-verified-range"

    inventory["inventory_identity"] = "snapshot-checksum-set-b"
    second = _ticket60_holdout_source(SimpleNamespace(root=root), "TESTEUR")
    assert second is not None
    assert second["range_identity"] != first["range_identity"]

    inventory["datasets"][0]["quality_findings"] = ["2026-01: unrelated gap"]
    assert _ticket60_holdout_source(SimpleNamespace(root=root), "TESTEUR") is not None
    inventory["datasets"][0]["quality_findings"] = [
        "2026-04: on-disk verification failed: checksum mismatch"
    ]
    assert _ticket60_holdout_source(SimpleNamespace(root=root), "TESTEUR") is None
    inventory["datasets"][0]["quality_findings"] = []
    inventory["datasets"][0]["verified_ranges"] = [
        {
            **range_row,
            "end": "2026-11-30T00:00:00+00:00",
        }
    ]
    assert _ticket60_holdout_source(SimpleNamespace(root=root), "TESTEUR") is None
    inventory["datasets"][0]["verified_ranges"] = [range_row]
    inventory["inventory_identity"] = ""
    assert _ticket60_holdout_source(SimpleNamespace(root=root), "TESTEUR") is None
    inventory["inventory_identity"] = "snapshot-checksum-set-b"
    inventory["datasets"][0]["dataset_identity"] = ""
    assert _ticket60_holdout_source(SimpleNamespace(root=root), "TESTEUR") is None
    inventory["datasets"][0]["dataset_identity"] = "dataset-a"
    inventory["datasets"][0]["verified_ranges"] = [{**range_row, "identity": ""}]
    assert _ticket60_holdout_source(SimpleNamespace(root=root), "TESTEUR") is None


def test_holdout_source_rejects_real_target_partition_checksum_corruption(tmp_path):
    import hashlib
    import json

    from backend.archive_inventory import production_archive_inventory
    from gridlab.data.binance_panel import _canonical_json
    from test_ticket116_archive_inventory import _index

    root = tmp_path / "corrupt-archive"
    root.mkdir()
    index = _index()
    dataset = index["datasets"][0]
    dataset["symbol"] = "TESTEUR"
    dataset["coverage"].update(
        {
            "first_date": "2026-02-01",
            "last_date": "2026-11-30",
            "known_gap_dates": [],
        }
    )
    dataset["analysis_ranges"] = [
        {
            "start": "2026-02-01T00:00:00+00:00",
            "end": "2026-12-01T00:00:00+00:00",
        }
    ]
    dataset["verified_ranges"] = [
        {
            "start": "2026-02-01T00:00:00+00:00",
            "end": "2026-12-01T00:00:00+00:00",
        }
    ]
    partition = dataset["partitions"][0]
    partition.update(
        {
            "partition_id": "partition-apr",
            "month": "2026-04",
            "path": "TESTEUR/2026-04/data.parquet",
            "manifest_path": "TESTEUR/2026-04/manifest.json",
            "coverage_start": "2026-04-01T00:00:00+00:00",
            "coverage_end": "2026-05-01T00:00:00+00:00",
            "source_kind": "monthly_archive",
            "row_count": 1,
            "normalized_sha256": "0" * 64,
            "dataset_id": dataset["dataset_id"],
            "active": True,
            "verification_status": "verified",
        }
    )
    parquet_path = root / partition["path"]
    parquet_path.parent.mkdir(parents=True)
    parquet_path.write_bytes(b"corrupt normalized partition")
    manifest = {
        key: partition[key]
        for key in (
            "partition_id",
            "dataset_id",
            "month",
            "coverage_start",
            "coverage_end",
            "source_kind",
            "row_count",
            "normalized_sha256",
            "path",
            "manifest_path",
            "verification_status",
            "active",
        )
    }
    manifest["symbol"] = "TESTEUR"
    manifest_hash = hashlib.sha256(_canonical_json(manifest)).hexdigest()
    manifest["manifest_sha256"] = manifest_hash
    partition["manifest_identity"] = manifest_hash
    (root / partition["manifest_path"]).write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (root / "index.json").write_text(json.dumps(index), encoding="utf-8")

    inventory = production_archive_inventory(
        root,
        symbol="TESTEUR",
        start=datetime(2026, 2, 1, tzinfo=timezone.utc),
        end_exclusive=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    assert inventory["datasets"][0]["metadata_state"] == "current"
    assert any(
        "on-disk verification failed" in item
        for item in inventory["datasets"][0]["quality_findings"]
    )
    assert _ticket60_holdout_source(SimpleNamespace(root=root), "TESTEUR") is None


def test_configured_holdout_dependency_never_bootstraps_an_empty_or_wrong_store(
    tmp_path,
    monkeypatch,
):
    bad_path = tmp_path / "not-ticket103.sqlite3"
    import sqlite3

    with sqlite3.connect(bad_path) as connection:
        connection.execute("CREATE TABLE unrelated (value TEXT)")
    monkeypatch.setenv("GRIDLAB_HOLDOUT_DATABASE", str(bad_path))
    dependency = candidate_holdout_package_store()
    assert next(dependency) is None
    dependency.close()
    with sqlite3.connect(bad_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert tables == {"unrelated"}

    monkeypatch.delenv("GRIDLAB_HOLDOUT_DATABASE", raising=False)
    assert next(candidate_holdout_package_store()) is None


def test_request_scoped_holdout_store_closes_after_cross_thread_request(
    tmp_path,
    monkeypatch,
):
    path = tmp_path / "ticket103-request.sqlite3"
    initialized = _holdout_store(path)
    initialized.close()
    monkeypatch.setenv("GRIDLAB_HOLDOUT_DATABASE", str(path))
    request_app = FastAPI()

    @request_app.get("/holdout-probe")
    def holdout_probe(
        holdout_store: SQLiteHoldoutPackageStore | None = Depends(
            candidate_holdout_package_store
        ),
    ):
        assert holdout_store is not None
        return {
            "has_snapshot": bool(
                holdout_store.lifecycle_metadata("test-family").snapshot.snapshot_id
            )
        }

    with TestClient(request_app) as client:
        response = client.get("/holdout-probe")
    assert response.status_code == 200
    assert response.json() == {"has_snapshot": True}


def _holdout_store(path: Path) -> SQLiteHoldoutPackageStore:
    holdout = SQLiteHoldoutPackageStore(path)
    baseline = historical_baseline_snapshot()
    start = datetime(2026, 2, 1, tzinfo=timezone.utc)
    end = datetime(2026, 12, 1, tzinfo=timezone.utc)
    holdout.activate_exposure_snapshot(
        ExposureSnapshot.create(
            baseline.records,
            (
                *baseline.coverage,
                ExposureCoverage(
                    source_system="binance-spot-official",
                    source_lineage="binance-spot-official:TESTEUR",
                    symbol="TESTEUR",
                    start=start,
                    end_exclusive=end,
                    reviewer_identity="synthetic-test-reviewer",
                    inventory_identity="synthetic-test-source-inventory",
                    resolved_unknown_consumers=(
                        "ticket112-archive-wide-evidence-and-audit",
                    ),
                ),
            ),
            baseline.uncertainties,
        )
    )
    return holdout


def test_handoff_route_persists_immutable_preparation_only_manifest(
    tmp_path,
    monkeypatch,
):
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    holdout_path = tmp_path / "ticket103.sqlite3"
    seeded_holdout = _holdout_store(holdout_path)
    seeded_holdout.close()
    decision_id = "decision-a"
    candidate_ref = {
        "job_id": "search-a",
        "candidate_ordinal": 0,
        "result_id": "result-a",
    }
    evidence_ids = {
        "search_family": "family-a",
        "complete_family_snapshot": "family-snapshot-a",
        "source_dataset": "source-dataset-a",
        "source_range": "source-range-a",
        "development_dataset": "development-dataset-a",
        "development_range": "development-range-a",
        "configuration": "config-a",
        "engine_configuration": "engine-a",
        "candidate_result": "result-a",
        "candidate_configuration": "config-a",
        "benchmark": "benchmark-a",
        "walk_forward": "walk-forward-a",
        "panel_regime": "panel-a",
        "adverse_execution": "adverse-a",
        "invariants": "invariants-a",
        "gates": "gates-a",
        "multiple_testing": "multiple-testing-a",
        "inspection_inventory_identity": "inventory-a",
        "qualification_track": "symbol_specific",
        "qualification_policy_id": QUALIFICATION_POLICY_ID,
    }
    now = datetime.now(timezone.utc)
    project = ResearchProject(
        id="project-a",
        name="Synthetic handoff",
        revision=2,
        lifecycle_state="candidate_selected",
        resume_step="candidates",
        created_at=now,
        updated_at=now,
        references=ResearchProjectReferences(search="search-a", candidate=decision_id),
    )
    store.save_project(project)
    store.save_candidate_decision(
        "project-a",
        decision_id,
        {
            "candidate": candidate_ref,
            "search_family_identity": "family-a",
            "qualification_track": "symbol_specific",
            "qualification_policy_id": QUALIFICATION_POLICY_ID,
            "evidence_identities": evidence_ids,
            "ranking_policy_identity": "ticket60-hard-gates-then-search-lexicographic/v2",
            "rationale": "Synthetic route test only.",
            "alternatives": [],
        },
    )

    gate_rows = [
        SimpleNamespace(
            id="panel-regime-coverage", label="Panel regime coverage", state="passed"
        ),
        SimpleNamespace(
            id="accounting-invariants", label="Accounting invariants", state="passed"
        ),
        SimpleNamespace(
            id="ticket16-hard-gates", label="Ticket 16 hard gates", state="passed"
        ),
    ]
    selected = SimpleNamespace(
        candidate=SimpleNamespace(model_dump=lambda mode="json": candidate_ref),
        symbol="TESTEUR",
        eligibility="eligible",
        configuration_identity="config-a",
        evidence_identities={
            key: evidence_ids[key]
            for key in (
                "configuration",
                "engine_configuration",
                "candidate_result",
                "candidate_configuration",
                "benchmark",
                "walk_forward",
                "panel_regime",
                "adverse_execution",
                "invariants",
                "gates",
                "multiple_testing",
            )
        },
        gates=gate_rows,
    )
    view = SimpleNamespace(
        candidates=[selected],
        selection=SimpleNamespace(id=decision_id),
        search_family_identity="family-a",
        qualification_track="symbol_specific",
        evidence_identities={
            key: evidence_ids[key]
            for key in (
                "search_family",
                "inspection_inventory_identity",
                "qualification_track",
                "qualification_policy_id",
                "complete_family_snapshot",
                "source_dataset",
                "source_range",
                "development_dataset",
                "development_range",
            )
        },
    )
    monkeypatch.setattr(
        "backend.app.get_research_candidate_decision_view", lambda *a, **k: view
    )
    source = {
        "source_system": "binance-spot-official",
        "source_lineage": "binance-spot-official:TESTEUR",
        "dataset_identity": "verified-test-dataset",
        "range_identity": "verified-test-range",
    }
    monkeypatch.setattr("backend.app._ticket60_holdout_source", lambda *a: source)
    lifecycle_store = SQLiteHoldoutPackageStore(holdout_path)
    decision_record = store.get_candidate_decision("project-a", decision_id)
    lifecycle = resolve_project_holdout_lifecycle(
        project=project,
        decision_record=decision_record,
        holdout_store=lifecycle_store,
        source_system=source["source_system"],
        source_lineage=source["source_lineage"],
        symbol="TESTEUR",
        start=datetime(2026, 2, 1, tzinfo=timezone.utc),
        end_exclusive=datetime(2026, 12, 1, tzinfo=timezone.utc),
        available_dataset_identity=source["dataset_identity"],
        available_range_identity=source["range_identity"],
    )
    readiness = _assess_candidate_handoff(
        selection_id=decision_id,
        selection_payload=decision_record["payload"],
        selected_candidate=selected,
        search_family_identity="family-a",
        resolved_evidence_identities={
            **view.evidence_identities,
            **selected.evidence_identities,
        },
        lifecycle=lifecycle,
        source=source,
    )
    assert readiness.preparation_eligible is True
    lifecycle_store.close()
    app.dependency_overrides[studio_run_store] = lambda: store
    app.dependency_overrides[studio_production_panel_repository] = lambda: object()

    def holdout_dependency():
        value = SQLiteHoldoutPackageStore(holdout_path)
        try:
            yield value
        finally:
            value.close()

    app.dependency_overrides[candidate_holdout_package_store] = holdout_dependency
    try:
        response = TestClient(app).post(
            "/api/studio/research/projects/project-a/candidates/handoff",
            json={"expected_revision": 2, "selection_id": decision_id},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        persisted = store.get_candidate_handoff("project-a", body["id"])
        assert persisted is not None
        assert persisted["payload"]["preparation_only"] is True
        envelope = persisted["payload"]["manifest"]
        assert envelope["schema"] == "research-candidate-handoff-manifest/v2"
        manifest_payload_value = envelope["payload"]
        assert (
            manifest_payload_value["schema"] == "research-candidate-handoff-payload/v2"
        )
        assert (
            "evaluation_bundle_sealed" not in manifest_payload_value["holdout_metadata"]
        )
        assert manifest_payload_value["authority"]["status"] == "DEVELOPMENT_ONLY"
        assert envelope["runtime_authority"] is False
        import hashlib
        import json

        digest = hashlib.sha256(
            json.dumps(
                manifest_payload_value,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()
        assert envelope["content_identity"] == f"sha256:{digest}"

        restored = TestClient(app).get(
            "/api/studio/research/projects/project-a/candidates"
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["handoff"]["eligible"] is True
        assert restored.json()["handoff"]["manifest"]["id"] == body["id"]

        retry = TestClient(app).post(
            "/api/studio/research/projects/project-a/candidates/handoff",
            json={"expected_revision": 2, "selection_id": decision_id},
        )
        assert retry.status_code == 200, retry.text
        assert retry.json() == body
    finally:
        app.dependency_overrides.clear()
        store.close()


@pytest.mark.parametrize("lifecycle_state", ["UNKNOWN", "EXPOSED", "CONSUMED"])
def test_handoff_route_fails_closed_without_unseen_lifecycle(
    tmp_path,
    monkeypatch,
    lifecycle_state,
):
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    holdout_path = tmp_path / "ticket103.sqlite3"
    holdout = SQLiteHoldoutPackageStore(holdout_path)
    if lifecycle_state == "EXPOSED":
        baseline = historical_baseline_snapshot()
        start = datetime(2026, 2, 1, tzinfo=timezone.utc)
        end = datetime(2026, 12, 1, tzinfo=timezone.utc)
        exposed = ExposureRange(
            source_system="binance-spot-official",
            source_lineage="binance-spot-official:TESTEUR",
            source_dataset_identity="exposed-test-source",
            derived_dataset_identity=None,
            symbol="TESTEUR",
            interval="1m-source",
            derivation_policy="synthetic-test",
            start=start,
            end_exclusive=end,
            exposure_kind="panel_research",
            consumer_identity="synthetic-test-consumer",
        )
        holdout.activate_exposure_snapshot(
            ExposureSnapshot.create(
                (*baseline.records, exposed),
                baseline.coverage,
                baseline.uncertainties,
            )
        )
    elif lifecycle_state == "CONSUMED":
        holdout._connection.execute(
            "INSERT INTO holdout_consumption(family_id, candidate_id, bundle_id, status) "
            "VALUES (?, ?, ?, ?)",
            ("family-b", "config-b", "intent-b", "CLAIMED"),
        )
        holdout._connection.commit()
    holdout.close()
    now = datetime.now(timezone.utc)
    project = ResearchProject(
        id="project-b",
        name="Unknown handoff",
        revision=2,
        lifecycle_state="candidate_selected",
        resume_step="candidates",
        created_at=now,
        updated_at=now,
        references=ResearchProjectReferences(search="search-b", candidate="decision-b"),
    )
    store.save_project(project)
    candidate = {"job_id": "search-b", "candidate_ordinal": 0, "result_id": "result-b"}
    ids = {
        "search_family": "family-b",
        "complete_family_snapshot": "snapshot-b",
        "inspection_inventory_identity": "inventory-b",
        "qualification_track": "symbol_specific",
        "qualification_policy_id": QUALIFICATION_POLICY_ID,
        "candidate_result": "result-b",
        "candidate_configuration": "config-b",
        "configuration": "config-b",
        "benchmark": "benchmark-b",
        "walk_forward": "wf-b",
        "panel_regime": "panel-b",
        "adverse_execution": "adverse-b",
        "invariants": "invariants-b",
        "gates": "gates-b",
        "multiple_testing": "multiple-testing-b",
    }
    store.save_candidate_decision(
        "project-b",
        "decision-b",
        {
            "candidate": candidate,
            "search_family_identity": "family-b",
            "qualification_track": "symbol_specific",
            "qualification_policy_id": QUALIFICATION_POLICY_ID,
            "evidence_identities": ids,
        },
    )
    selected = SimpleNamespace(
        candidate=SimpleNamespace(model_dump=lambda mode="json": candidate),
        symbol="TESTEUR",
        eligibility="eligible",
        configuration_identity="config-b",
        evidence_identities={
            key: ids[key]
            for key in (
                "candidate_result",
                "candidate_configuration",
                "configuration",
                "benchmark",
                "walk_forward",
                "panel_regime",
                "adverse_execution",
                "invariants",
                "gates",
                "multiple_testing",
            )
        },
        gates=[
            SimpleNamespace(
                id="panel-coverage", label="Panel coverage", state="passed"
            ),
            SimpleNamespace(
                id="invariant-accounting", label="Accounting invariants", state="passed"
            ),
        ],
    )
    view = SimpleNamespace(
        candidates=[selected],
        search_family_identity="family-b",
        evidence_identities={
            key: ids[key]
            for key in (
                "search_family",
                "inspection_inventory_identity",
                "qualification_track",
                "qualification_policy_id",
                "complete_family_snapshot",
            )
        },
    )
    monkeypatch.setattr(
        "backend.app.get_research_candidate_decision_view", lambda *a, **k: view
    )
    monkeypatch.setattr(
        "backend.app._ticket60_holdout_source",
        lambda *a: {
            "source_system": "binance-spot-official",
            "source_lineage": "binance-spot-official:TESTEUR",
            "dataset_identity": "source",
            "range_identity": "range",
        },
    )
    app.dependency_overrides[studio_run_store] = lambda: store
    app.dependency_overrides[studio_production_panel_repository] = lambda: object()

    def holdout_dependency():
        value = SQLiteHoldoutPackageStore(holdout_path)
        try:
            yield value
        finally:
            value.close()

    app.dependency_overrides[candidate_holdout_package_store] = holdout_dependency
    try:
        response = TestClient(app).post(
            "/api/studio/research/projects/project-b/candidates/handoff",
            json={"expected_revision": 2, "selection_id": "decision-b"},
        )
        assert response.status_code == 409
        assert "UNSEEN" in response.json()["detail"]
        assert store.list_candidate_handoffs("project-b") == []
    finally:
        app.dependency_overrides.clear()
        store.close()


def test_candidate_get_reports_preparation_readiness_from_resolved_backend_evidence(
    tmp_path,
    monkeypatch,
):
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite3")
    holdout = _holdout_store(tmp_path / "ticket103.sqlite3")
    now = datetime.now(timezone.utc)
    project = ResearchProject(
        id="project-get",
        name="Candidate readiness",
        revision=1,
        lifecycle_state="completed",
        resume_step="candidates",
        created_at=now,
        updated_at=now,
        references=ResearchProjectReferences(search="search-get", data="selection-get"),
    )
    store.save_project(project)
    selection = SimpleNamespace(
        selection_id="selection-get",
        project_id="project-get",
        dataset_id="archive-data-get",
        role="strict_replay",
        strict_replay_readiness="ready",
        dataset_identity="source-data",
        range_identity="source-range",
        symbol="TESTEUR",
        requested_start=datetime(2023, 4, 1, tzinfo=timezone.utc),
        requested_end=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    trial = ResearchSearchTrial(
        ordinal=0,
        status="COMPLETED",
        result_id="result-get",
        configuration_identity="config-get",
        engine_configuration_identity="engine-get",
        hard_gate_state="PASSED",
        ranking_eligible=True,
    )
    family = "family-get"
    job = SimpleNamespace(
        id="search-get",
        project_id="project-get",
        status="COMPLETED",
        identity=SimpleNamespace(
            project="project-get",
            family=family,
            dataset="source-data",
            range="source-range",
        ),
        preview=SimpleNamespace(
            project_id="project-get",
            family_identity=family,
            dataset_identity="source-data",
            range_identity="source-range",
            effective={"symbol": "TESTEUR"},
            fixed_parameters={"initial_cash": "250"},
        ),
        planned_trials=1,
        trials=[trial],
    )
    ticket16 = {
        "development_dataset_identity": "dev-dataset",
        "development_range_identity": "dev-range",
        "evidence": {"invariants": {"accounting": {"passed": True}}},
    }
    analysis_contract = {
        "schema": "ticket17-analysis-input/v1",
        "symbol": "TESTEUR",
        "calendar_identity": "calendar-get",
    }
    symbol_contract = {
        "symbol": "TESTEUR",
        "development": {
            "dataset_identity": "dev-dataset",
            "range_identity": "dev-range",
        },
        "analysis_input_contract": analysis_contract,
    }
    panel_artifact = {
        "schema": "panel-regime-adverse-evidence/v1",
        "qualification_track": "symbol_specific",
        "qualification_policy_id": QUALIFICATION_POLICY_ID,
        "identity": {
            "artifact_id": "panel-artifact",
            "execution_configuration_identity": "exec-get",
            "development_dataset_identity": "dev-dataset",
        },
        "data_window_contracts": {"TESTEUR": symbol_contract},
        "provenance": {"computed": True},
        "adverse_execution": {"fixture_backed": False},
        "invariants": {"accounting": {"passed": True}},
    }
    binding = SimpleNamespace(
        project_id="project-get",
        job_id="search-get",
        candidate_ordinal=0,
        result_id="result-get",
        candidate_configuration_identity="config-get",
        engine_configuration_identity="engine-get",
        dataset_identity="source-data",
        range_identity="source-range",
        calendar_identity="calendar-get",
        producer_identity=PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
        qualification_track="symbol_specific",
        qualification_policy_id=QUALIFICATION_POLICY_ID,
        fold_selection=SimpleNamespace(search_family_identity=family),
    )
    panel_job = SimpleNamespace(
        status="COMPLETED",
        result=panel_artifact,
        request=SimpleNamespace(
            candidate_binding=binding,
            qualification_track="symbol_specific",
            qualification_policy_id=QUALIFICATION_POLICY_ID,
            dataset_id="archive-data-get",
            start=selection.requested_start,
            end=selection.requested_end,
            analysis_interval="1d",
        ),
    )
    store.get_research_search_job = lambda _: job
    store.latest_panel_robustness_job_by_cache_key = lambda _: panel_job
    monkeypatch.setattr(
        "backend.app._bound_configuration_selection", lambda *_: selection
    )
    monkeypatch.setattr(
        "backend.app.resolve_ticket16_artifact",
        lambda **_: SimpleNamespace(
            retrieved=True,
            artifact=ticket16,
            blocker=None,
        ),
    )
    monkeypatch.setattr(
        "backend.app._resolve_candidate_panel_binding",
        lambda *a: (
            None,
            SimpleNamespace(identity=SimpleNamespace(cache_key="panel-cache")),
            None,
        ),
    )
    # Use the real exposure resolver and durable registry. The adapter only
    # supplies a bounded synthetic Search summary plus source-family tokens.
    search_inventory_rows = [
        {
            "id": "search-get",
            "project_id": "project-get",
            "status": "COMPLETED",
            "planned_trials": 1,
            "identity": {
                "project": "project-get",
                "family": family,
                "dataset": "source-data",
                "range": "source-range",
            },
            "trials": [
                {
                    "ordinal": 0,
                    "status": "COMPLETED",
                    "execution_state": "executed",
                    "configuration_identity": "config-get",
                    "result_id": "result-get",
                    "execution_identity": "execution-get",
                }
            ],
        }
    ]
    injected_search_rows = []
    monkeypatch.setattr(
        "backend.research_performance_exposure_inventory._search_metadata_source",
        lambda _store, _errors, project_id=None: [
            row
            for row in [*search_inventory_rows, *injected_search_rows]
            if project_id is None or row["project_id"] == project_id
        ],
    )
    from backend.research_performance_exposure_inventory import (
        REVIEW_SCHEMA,
        enumerate_performance_exposure_inventory,
    )

    initial_inventory = enumerate_performance_exposure_inventory(
        store,
        project_id="project-get",
        family_identity=family,
    )
    review = initial_inventory.as_json()["review_manifest_template"]
    review.update(
        {
            "reviewer_identity": "ticket60-test-reviewer",
            "reviewed_at": "2026-01-01T00:00:00+00:00",
            "no_other_performance_sources": True,
        }
    )
    assert review["schema"] == REVIEW_SCHEMA
    reviewed_inventory = enumerate_performance_exposure_inventory(
        store,
        project_id="project-get",
        family_identity=family,
        reviewed_manifest=review,
    )
    assert reviewed_inventory.complete
    reviewed_inventory.register(store._connection)
    from backend.research_performance_exposure_service import (
        resolve_candidate_family_exposure,
    )

    assert resolve_candidate_family_exposure(store, "project-get", family).complete
    monkeypatch.setattr(
        "backend.app.decide_search_candidates",
        lambda *a, **k: {
            "eligible_candidates": [
                {
                    "ordinal": 0,
                    "eligible": True,
                    "reasons": [],
                    "dsr": {
                        "status": "EVALUATED",
                        "eligible": True,
                        "dsr_probability": 0.99,
                        "threshold": 0.95,
                        "nonduplicated_trial_count": 1,
                        "family_trial_count": 1,
                        "exposure_snapshot_identity": "inventory-get",
                        "semantics": "synthetic-test",
                        "blockers": [],
                    },
                }
            ],
            "rejected_candidates": [],
        },
    )
    monkeypatch.setattr(
        "backend.app._ticket60_bound_benchmark",
        lambda *a: [
            SimpleNamespace(
                model_dump=lambda mode="json": {"artifact_id": "benchmark-get"}
            )
        ],
    )
    gate_rows = [
        {
            "id": "panel-regime-coverage",
            "label": "Panel regime coverage",
            "state": "passed",
            "reason": "complete",
        },
        {
            "id": "accounting-invariants",
            "label": "Accounting invariants",
            "state": "passed",
            "reason": "passed",
        },
        {
            "id": "ticket16-hard-gates",
            "label": "Ticket 16 hard gates",
            "state": "passed",
            "reason": "passed",
        },
    ]
    monkeypatch.setattr("backend.app.candidate_gate_view", lambda *a: gate_rows)
    source = {
        "source_system": "binance-spot-official",
        "source_lineage": "binance-spot-official:TESTEUR",
        "dataset_identity": "verified-source-dataset",
        "range_identity": "verified-source-range",
    }
    monkeypatch.setattr("backend.app._ticket60_holdout_source", lambda *a: source)

    try:
        initial = get_research_candidate_decision_view(
            "project-get",
            store=store,
            archives=SimpleNamespace(root=tmp_path),
            holdout_store=holdout,
        )
        row = initial.candidates[0]
        assert row.eligibility == "eligible"
        request = ResearchCandidateDecisionRequest(
            expected_revision=1,
            candidate=row.candidate,
            rationale="Synthetic composition check.",
        )
        original_bind = store.bind_candidate_decision_atomic
        injected_record = {
            "id": "search-added-between-review-and-bind",
            "project_id": "project-get",
            "status": "COMPLETED",
            "planned_trials": 1,
            "identity": {
                "project": "project-get",
                "family": family,
                "dataset": "source-data",
                "range": "source-range",
            },
            "trials": [
                {
                    "ordinal": 1,
                    "status": "COMPLETED",
                    "execution_state": "executed",
                    "configuration_identity": "config-added",
                    "result_id": "result-added",
                    "execution_identity": "execution-added",
                }
            ],
        }

        def inject_inventory_change_then_bind(*args, **kwargs):
            import json
            import sqlite3

            injected_search_rows.append(injected_record)
            with sqlite3.connect(tmp_path / "studio.sqlite3", timeout=1) as second:
                second.execute(
                    "INSERT INTO studio_research_search_jobs "
                    "(job_id, project_id, updated_at, status, cache_key, payload_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        injected_record["id"],
                        injected_record["project_id"],
                        "2026-12-04T00:00:00+00:00",
                        "COMPLETED",
                        "new-search-cache",
                        "{}",
                    ),
                )
                second.execute(
                    "INSERT INTO studio_research_search_job_summaries "
                    "(job_id, updated_at, summary_json) VALUES (?, ?, ?)",
                    (
                        injected_record["id"],
                        "2026-12-04T00:00:00+00:00",
                        json.dumps(
                            {
                                key: value
                                for key, value in injected_record.items()
                                if key not in {"id", "project_id"}
                            }
                        ),
                    ),
                )
            try:
                return original_bind(*args, **kwargs)
            except Exception:
                injected_search_rows.remove(injected_record)
                with sqlite3.connect(tmp_path / "studio.sqlite3", timeout=1) as second:
                    second.execute(
                        "DELETE FROM studio_research_search_job_summaries WHERE job_id = ?",
                        (injected_record["id"],),
                    )
                    second.execute(
                        "DELETE FROM studio_research_search_jobs WHERE job_id = ?",
                        (injected_record["id"],),
                    )
                raise

        store.bind_candidate_decision_atomic = inject_inventory_change_then_bind
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as stale:
            record_research_candidate_decision(
                "project-get",
                request,
                store=store,
                archives=SimpleNamespace(root=tmp_path),
            )
        assert stale.value.status_code == 409
        assert "evidence changed" in str(stale.value.detail).lower()
        assert store.list_candidate_decisions("project-get") == []
        assert store.get_project("project-get").revision == 1

        store.bind_candidate_decision_atomic = original_bind
        stored = record_research_candidate_decision(
            "project-get",
            request,
            store=store,
            archives=SimpleNamespace(root=tmp_path),
        )
        refreshed = get_research_candidate_decision_view(
            "project-get",
            store=store,
            archives=SimpleNamespace(root=tmp_path),
            holdout_store=holdout,
        )
        assert stored.id == refreshed.selection.id
        assert refreshed.handoff.eligible is True
        assert refreshed.handoff.blocking_reasons == []
        assert refreshed.handoff.manifest is None
        assert resolve_candidate_family_exposure(store, "project-get", family).complete
    finally:
        store.close()
        holdout.close()
