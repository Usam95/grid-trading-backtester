from __future__ import annotations

from datetime import datetime, timezone

from backend.research_performance_exposure_inventory import (
    REVIEW_SCHEMA,
    current_durable_source_identities,
    enumerate_performance_exposure_inventory,
    validate_exposure_scope,
)
from backend.research_performance_exposure_service import (
    resolve_candidate_family_exposure,
)


class _InventoryStore:
    def __init__(self) -> None:
        self.search_jobs = []
        self.benchmarks = []
        self.decisions = {}
        self._connection = None

    def list_research_search_job_summaries(self, project_id=None):
        if project_id is None:
            return list(self.search_jobs)
        return [row for row in self.search_jobs if row["project_id"] == project_id]

    def list_benchmark_artifacts(self):
        return list(self.benchmarks)

    def list_benchmark_jobs(self):
        return []

    def list_experiments_job_summaries(self):
        return []

    def list_gridlab_run_job_summaries(self):
        return []

    def list_panel_robustness_jobs(self):
        return []

    def list_ticket16_candidate_evidence_jobs(self):
        return []

    def list_jobs(self):
        return []

    def list_projects(self):
        return [{"id": "project-a"}, {"id": "project-b"}]

    def list_candidate_decisions(self, project_id):
        return list(self.decisions.get(project_id, []))


def _initialize_empty_candidate_decisions_table(connection) -> None:
    """Model the candidate-history table present in an initialized Studio DB."""
    connection.execute(
        """CREATE TABLE studio_research_candidate_decisions (
            project_id TEXT NOT NULL,
            decision_id TEXT NOT NULL,
            content_digest TEXT NOT NULL,
            created_at TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            PRIMARY KEY (project_id, decision_id)
        )"""
    )


def _insert_candidate_decision_metadata(connection, decision_id, candidates) -> None:
    import json

    connection.execute(
        "INSERT INTO studio_research_candidate_decisions "
        "(project_id, decision_id, content_digest, created_at, payload_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            "project-a", decision_id, f"digest-{decision_id}", "2026-01-01T00:00:00Z",
            json.dumps({"candidates": candidates}),
        ),
    )


def _review(draft, *, manual=()):
    return {
        "schema": REVIEW_SCHEMA,
        "reviewer_identity": "operator@example.test",
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "reviewed_inventory_identity": draft.inventory_identity,
        "reviewed_discovered_inspection_ids": list(draft.discovered_inspection_ids),
        "record_mappings": [
            {
                "inspection_id": identity,
                "configuration_identity": f"reviewed-{identity}",
                "result_identity": f"result-{identity}",
                "source_identities": ["external-review:trace-1"],
            }
            for identity in draft.unresolved_inspection_ids
        ],
        "manual_inspections": list(manual),
        "reviewed_manual_inspection_ids": sorted(
            row["inspection_id"] for row in manual
        ),
        "no_other_performance_sources": True,
    }


def _panel_job(
    job_id="panel-job",
    *,
    symbols=("BTCEUR", "ETHEUR"),
    track="symbol_specific",
    policy_id="candidate-qualification-policy/v1",
    binding=True,
):
    request = {
        "qualification_track": track,
        "qualification_policy_id": policy_id,
        "candidate_binding": (
            {
                "candidate_configuration_identity": "config-a",
                "result_id": "search-result-a",
                "dataset_identity": "dataset-a",
                "range_identity": "range-a",
                "panel_execution_identity": "execution-a",
            }
            if binding
            else None
        ),
    }
    return {
        "id": job_id,
        "status": "COMPLETED",
        "request": request,
        "result_id": f"artifact-{job_id}",
        "result": {
            "identity": {"artifact_id": f"sealed-artifact-{job_id}"},
            "panel": {
                "symbol_results": [{"symbol": symbol} for symbol in symbols]
            }
        },
    }


def test_reviewed_manual_inventory_is_registerable_and_has_all_sources() -> None:
    store = _InventoryStore()
    initial = enumerate_performance_exposure_inventory(
        store, project_id="project-a", family_identity="family-a"
    )
    assert not initial.complete
    manifest = _review(
        initial,
        manual=[
            {
                "inspection_id": "manual:archive-2023",
                "configuration_identity": "cfg-reviewed",
                "result_identity": "result-reviewed",
                "source_identities": ["archive:review-log-42"],
            }
        ],
    )
    reviewed = enumerate_performance_exposure_inventory(
        store,
        project_id="project-a",
        family_identity="family-a",
        reviewed_manifest=manifest,
    )
    assert reviewed.complete
    assert {name for name, _ in reviewed.source_identities} == {
        "search_jobs",
        "benchmark_results",
        "experiment_results",
        "candidate_selections",
        "legacy_results",
        "manual_performance_selections",
    }
    assert reviewed.coverage.reviewer_identity == "operator@example.test"
    assert reviewed.records[0].inspection_id == "manual:archive-2023"


def test_panel_inventory_projects_each_symbol_with_track_and_policy_identity() -> None:
    store = _InventoryStore()
    store.list_panel_robustness_jobs = lambda: [
        _panel_job("panel-a", symbols=("ETHEUR", "BTCEUR")),
        _panel_job(
            "panel-b",
            symbols=("BTCEUR", "ETHEUR"),
            track="cross_symbol_generalization",
        ),
    ]

    draft = enumerate_performance_exposure_inventory(
        store, project_id="project-a", family_identity="family-a"
    )
    panel_records = [row for row in draft.records if row.inspection_id.startswith("panel:")]

    assert len(panel_records) == 4
    assert {row.inspection_id.split(":")[2] for row in panel_records} == {
        "BTCEUR",
        "ETHEUR",
    }
    assert len({row.result_identity for row in panel_records}) == 4
    assert any(
        "artifact:sealed-artifact-panel-a" in row.source_identities
        for row in panel_records
    )
    assert any("qualification_track:symbol_specific" in row.source_identities for row in panel_records)
    assert any(
        "qualification_track:cross_symbol_generalization" in row.source_identities
        for row in panel_records
    )
    assert all(
        "qualification_policy_id:candidate-qualification-policy/v1"
        in row.source_identities
        for row in panel_records
    )


def test_panel_inventory_missing_track_or_binding_blocks_complete_review() -> None:
    store = _InventoryStore()
    store.list_panel_robustness_jobs = lambda: [
        _panel_job("panel-missing-track", track=None),
        _panel_job("panel-unbound", binding=False),
    ]

    draft = enumerate_performance_exposure_inventory(
        store, project_id="project-a", family_identity="family-a"
    )
    panel_records = [row for row in draft.records if row.inspection_id.startswith("panel:")]
    reviewed = enumerate_performance_exposure_inventory(
        store,
        project_id="project-a",
        family_identity="family-a",
        reviewed_manifest=_review(draft),
    )

    assert len(panel_records) == 2
    assert all(row.state == "unknown" for row in panel_records)
    assert not reviewed.complete
    assert reviewed.coverage.unresolved_source_count > 0


def test_reviewed_inventory_rejects_subset_stale_identity_and_manual_deletion() -> None:
    store = _InventoryStore()
    store.benchmarks = [
        {
            "artifact_id": "artifact-1",
            "status": "COMPLETED",
            "identity": {"configuration": "cfg-1", "dataset": "dataset-1"},
        }
    ]
    draft = enumerate_performance_exposure_inventory(
        store, project_id="project-a", family_identity="family-a"
    )
    manifest = _review(draft)
    manifest["reviewed_discovered_inspection_ids"] = []
    assert not enumerate_performance_exposure_inventory(
        store,
        project_id="project-a",
        family_identity="family-a",
        reviewed_manifest=manifest,
    ).complete
    manifest = _review(draft)
    manifest["reviewed_inventory_identity"] = "stale"
    assert not enumerate_performance_exposure_inventory(
        store,
        project_id="project-a",
        family_identity="family-a",
        reviewed_manifest=manifest,
    ).complete
    manifest = _review(draft)
    manifest["manual_inspections"] = [
        {
            "inspection_id": "manual:gone",
            "configuration_identity": "cfg",
            "result_identity": "result",
            "source_identities": ["archive:lineage"],
        }
    ]
    manifest["reviewed_manual_inspection_ids"] = ["manual:gone"]
    reviewed = enumerate_performance_exposure_inventory(
        store,
        project_id="project-a",
        family_identity="family-a",
        reviewed_manifest=manifest,
    )
    assert reviewed.complete
    deleted = dict(manifest, manual_inspections=[])
    assert not enumerate_performance_exposure_inventory(
        store,
        project_id="project-a",
        family_identity="family-a",
        reviewed_manifest=deleted,
    ).complete


def test_review_manifest_rejects_duplicate_ids_and_untrustworthy_time() -> None:
    store = _InventoryStore()
    store.benchmarks = [
        {
            "artifact_id": "artifact-1",
            "status": "COMPLETED",
            "identity": {"configuration": "cfg-1", "dataset": "dataset-1"},
        }
    ]
    draft = enumerate_performance_exposure_inventory(
        store, project_id="project-a", family_identity="family-a"
    )
    manifest = _review(draft)
    manifest["reviewed_discovered_inspection_ids"] *= 2
    assert not enumerate_performance_exposure_inventory(
        store,
        project_id="project-a",
        family_identity="family-a",
        reviewed_manifest=manifest,
    ).complete
    manifest = _review(draft)
    manifest["reviewed_at"] = "2026-01-01"
    assert not enumerate_performance_exposure_inventory(
        store,
        project_id="project-a",
        family_identity="family-a",
        reviewed_manifest=manifest,
    ).complete


def test_metadata_projection_never_traverses_request_economic_payloads() -> None:
    from backend.research_performance_exposure_inventory import _source_metadata

    class GuardedRequest(dict):
        def get(self, key, default=None):
            if key in {"data", "metrics", "result", "candles"}:
                raise AssertionError(f"economic payload field traversed: {key}")
            return super().get(key, default)

    rows = [
        {
            "id": "legacy-1",
            "status": "COMPLETED",
            "updated_at": "2026-12-01T00:00:00Z",
            "request": GuardedRequest(
                {"project_id": "project-a", "data": object(), "metrics": object()}
            ),
        }
    ]
    projected = _source_metadata(rows)
    assert projected == [
        {
            "id": "legacy-1",
            "status": "COMPLETED",
            "updated_at": "2026-12-01T00:00:00Z",
            "request": {"project_id": "project-a"},
        }
    ]


def test_inventory_row_budget_preflights_before_store_metadata_readers(
    monkeypatch,
) -> None:
    import sqlite3
    import backend.research_performance_exposure_inventory as inventory

    class NoHydrationStore(_InventoryStore):
        def list_benchmark_artifacts(self):
            raise AssertionError(
                "over-budget inventory must stop before artifact hydration"
            )

    store = NoHydrationStore()
    store._connection = sqlite3.connect(":memory:")
    store._connection.execute("CREATE TABLE studio_research_jobs (job_id TEXT)")
    store._connection.executemany(
        "INSERT INTO studio_research_jobs VALUES (?)", [("a",), ("b",)]
    )
    monkeypatch.setattr(inventory, "MAX_INVENTORY_ROWS", 1)
    draft = inventory.enumerate_performance_exposure_inventory(
        store, project_id="project-a", family_identity="family-a"
    )
    assert not draft.complete
    assert "preflight budget" in draft.review_issues[0]


def test_source_tokens_change_for_other_research_project_evidence() -> None:
    store = _InventoryStore()
    before = current_durable_source_identities(store)
    store.benchmarks.append(
        {
            "artifact_id": "other-project-artifact",
            "status": "COMPLETED",
            "identity": {"configuration": "cfg-other", "dataset": "dataset-other"},
        }
    )
    after = current_durable_source_identities(store)
    assert before is not None and after is not None
    assert dict(before)["benchmark_results"] != dict(after)["benchmark_results"]


def test_cli_scope_validation_rejects_orphan_projects_and_unbound_families() -> None:
    store = _InventoryStore()
    assert validate_exposure_scope(store, "missing-project", "family-a")[0] is False
    assert validate_exposure_scope(store, "project-a", "caller-invented-family") == (
        False,
        "family identity is not declared by this project's Search history",
    )


def test_sql_search_family_validation_reads_only_bounded_metadata_projection() -> None:
    import json
    import sqlite3

    store = _InventoryStore()
    store._connection = sqlite3.connect(":memory:")
    _initialize_empty_candidate_decisions_table(store._connection)
    store._connection.executescript("""
        CREATE TABLE studio_research_projects(project_id TEXT PRIMARY KEY, updated_at TEXT, payload_json TEXT);
        CREATE TABLE studio_research_search_jobs(job_id TEXT PRIMARY KEY, project_id TEXT, updated_at TEXT,
            status TEXT, cache_key TEXT, payload_json TEXT);
        CREATE TABLE studio_research_search_job_summaries(job_id TEXT PRIMARY KEY, summary_json TEXT);
    """)
    store._connection.execute(
        "INSERT INTO studio_research_projects VALUES (?, ?, ?)",
        ("project-a", "2026-01-01", "{}"),
    )
    summary = {
        "status": "COMPLETED",
        "planned_trials": 1,
        "preview": {"family_identity": "backend-family"},
        "identity": {"dataset": "data-a", "range": "range-a"},
        "trials": [
            {
                "ordinal": 0,
                "status": "COMPLETED",
                "execution_state": "executed",
                "configuration_identity": "cfg-a",
                "result_id": "result-a",
                "result_summary": {"holdout_return": "private"},
            }
        ],
    }
    store._connection.execute(
        "INSERT INTO studio_research_search_jobs VALUES (?, ?, ?, ?, ?, ?)",
        ("search-a", "project-a", "2026-01-01", "COMPLETED", "cache-a", "{}"),
    )
    store._connection.execute(
        "INSERT INTO studio_research_search_job_summaries VALUES (?, ?)",
        ("search-a", json.dumps(summary)),
    )
    assert validate_exposure_scope(store, "project-a", "backend-family") == (True, None)
    rows = store._connection.execute(
        "SELECT count(*) FROM studio_research_search_jobs"
    ).fetchone()
    assert rows == (1,)


def test_candidate_decision_reusing_covered_result_does_not_stale_family_proof() -> (
    None
):
    import sqlite3

    store = _InventoryStore()
    store._connection = sqlite3.connect(":memory:")
    _initialize_empty_candidate_decisions_table(store._connection)
    store.benchmarks = [
        {
            "artifact_id": "artifact-1",
            "status": "COMPLETED",
            "identity": {"configuration": "cfg-1", "dataset": "dataset-1"},
        }
    ]
    base = enumerate_performance_exposure_inventory(
        store, project_id="project-a", family_identity="family-a"
    )
    manifest = _review(base)
    reviewed = enumerate_performance_exposure_inventory(
        store,
        project_id="project-a",
        family_identity="family-a",
        reviewed_manifest=manifest,
    )
    assert reviewed.complete
    reviewed.register(store._connection)
    before = resolve_candidate_family_exposure(store, "project-a", "family-a")
    assert before.complete

    _insert_candidate_decision_metadata(
        store._connection,
        "decision-1",
        [{
            "configuration_identity": "cfg-1",
            "candidate": {"result_id": "artifact-1", "job_id": "job-1", "candidate_ordinal": 0},
        }],
    )
    after = resolve_candidate_family_exposure(store, "project-a", "family-a")
    assert after.complete
    _insert_candidate_decision_metadata(
        store._connection,
        "decision-2",
        [
            {
                "configuration_identity": "cfg-1",
                "candidate": {"result_id": "artifact-1", "job_id": "job-1", "candidate_ordinal": 0},
            },
            {
                "configuration_identity": "new-config",
                "candidate": {"result_id": "new-result", "job_id": "job-2", "candidate_ordinal": 1},
            },
        ],
    )
    novel = resolve_candidate_family_exposure(store, "project-a", "family-a")
    assert not novel.complete


def test_real_studio_sqlite_store_can_register_and_refresh_empty_reviewed_inventory(
    tmp_path,
) -> None:
    from backend.studio_runs import SqliteStudioRunStore

    store = SqliteStudioRunStore(tmp_path / "studio.sqlite")
    try:
        draft = enumerate_performance_exposure_inventory(
            store, project_id="project-empty", family_identity="family-empty"
        )
        manifest = _review(draft)
        reviewed = enumerate_performance_exposure_inventory(
            store,
            project_id="project-empty",
            family_identity="family-empty",
            reviewed_manifest=manifest,
        )
        assert reviewed.complete
        reviewed.register(store._connection)
        assert resolve_candidate_family_exposure(
            store, "project-empty", "family-empty"
        ).complete
    finally:
        store._connection.close()


def test_complete_search_inventory_counts_only_real_executions_not_static_rejections() -> (
    None
):
    import sqlite3

    store = _InventoryStore()
    store._connection = sqlite3.connect(":memory:")
    _initialize_empty_candidate_decisions_table(store._connection)
    store.search_jobs = [
        {
            "id": "search-job",
            "project_id": "project-a",
            "status": "COMPLETED",
            "identity": {"dataset": "dataset", "range": "range"},
            "trials": [
                {
                    "ordinal": 0,
                    "status": "COMPLETED",
                    "execution_state": "executed",
                    "configuration_identity": "cfg-a",
                    "result_id": "result-a",
                    "execution_identity": "exec-a",
                    "artifact_digest": "digest-a",
                },
                {
                    "ordinal": 1,
                    "status": "COMPLETED",
                    "execution_state": "executed",
                    "configuration_identity": "cfg-b",
                    "result_id": "result-b",
                    "execution_identity": "exec-b",
                    "artifact_digest": "digest-b",
                },
                {
                    "ordinal": 2,
                    "status": "REJECTED",
                    "execution_state": "not_executed",
                    "configuration_identity": "cfg-rejected",
                },
            ],
        }
    ]
    draft = enumerate_performance_exposure_inventory(
        store, project_id="project-a", family_identity="family-a"
    )
    reviewed = enumerate_performance_exposure_inventory(
        store,
        project_id="project-a",
        family_identity="family-a",
        reviewed_manifest=_review(draft),
    )
    assert reviewed.complete
    assert sum(row.state == "inspected" for row in reviewed.records) == 2
    rejected = next(
        row for row in reviewed.records if row.inspection_id == "search:search-job:2"
    )
    assert rejected.state == "not_inspected"
