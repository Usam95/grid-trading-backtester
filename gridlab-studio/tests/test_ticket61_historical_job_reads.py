from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app import app
from backend.schemas import (
    BacktestRequest,
    PanelRobustnessJob,
    PanelRobustnessJobIdentity,
    PanelRobustnessJobRequest,
    ResearchJob,
    ResearchJobIdentity,
    ResearchJobRequest,
)
from backend.studio_runs import SqliteStudioRunStore, studio_run_store


def test_historical_panel_and_adaptive_jobs_load_by_exact_query_id(
    tmp_path: Path,
) -> None:
    database = tmp_path / "isolated-historical-jobs.sqlite3"
    now = datetime.now(timezone.utc)
    panel_id = "classic/panel/61"
    adaptive_id = "classic/adaptive/61"
    panel = PanelRobustnessJob(
        id=panel_id, status="FAILED", created_at=now, updated_at=now,
        progress=0, phase="FAILED", error="Synthetic stored panel failure",
        request=PanelRobustnessJobRequest(
            dataset_id="synthetic-panel-dataset", start=now - timedelta(days=1), end=now,
        ),
        identity=PanelRobustnessJobIdentity(
            code="synthetic-panel-code", configuration="synthetic-panel-config",
            contract="synthetic-panel-contract", request="synthetic-panel-request",
            proposed_dataset="synthetic-panel-dataset", cache_key="synthetic-panel-cache",
        ),
    )
    adaptive = ResearchJob(
        id=adaptive_id, status="FAILED", created_at=now, updated_at=now,
        progress=0, phase="FAILED", error="Synthetic stored adaptive failure",
        request=ResearchJobRequest(
            spec=BacktestRequest(), dataset_identity="synthetic-adaptive-dataset",
            venue_rules_identity="synthetic-venue-rules", fee_identity="synthetic-fees",
            execution_model_identity="synthetic-execution", schema_identity="synthetic-schema", seed=61,
        ),
        identity=ResearchJobIdentity(
            code="synthetic-adaptive-code", configuration="synthetic-adaptive-config",
            dataset="synthetic-adaptive-dataset", venue_rules="synthetic-venue-rules",
            fees="synthetic-fees", execution_model="synthetic-execution",
            schema="synthetic-schema", seed="61", job="synthetic-adaptive-job-identity",
        ),
    )

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    with SqliteStudioRunStore(database) as store:
        store.save_panel_robustness_job(panel)
        store.save_job(adaptive)
    app.dependency_overrides[studio_run_store] = override_store
    try:
        client = TestClient(app)
        panel_response = client.get(
            "/api/studio/legacy/panel-robustness-job", params={"job_id": panel_id}
        )
        adaptive_response = client.get(
            "/api/studio/legacy/research-job", params={"job_id": adaptive_id}
        )
        missing_panel = client.get(
            "/api/studio/legacy/panel-robustness-job", params={"job_id": "missing"}
        )
        missing_adaptive = client.get(
            "/api/studio/legacy/research-job", params={"job_id": "missing"}
        )

        assert panel_response.status_code == 200
        panel_record = panel_response.json()
        assert panel_record["id"] == panel_id
        assert panel_record["identity"]["proposed_dataset"] == "synthetic-panel-dataset"
        assert panel_record["error"] == "Synthetic stored panel failure"
        assert panel_record["result"] is None

        assert adaptive_response.status_code == 200
        adaptive_record = adaptive_response.json()
        assert adaptive_record["id"] == adaptive_id
        assert adaptive_record["identity"]["dataset"] == "synthetic-adaptive-dataset"
        assert adaptive_record["identity"]["job"] == "synthetic-adaptive-job-identity"
        assert adaptive_record["error"] == "Synthetic stored adaptive failure"
        assert adaptive_record["result"] is None

        assert missing_panel.status_code == 404
        assert missing_panel.json()["detail"] == "Panel robustness job not found"
        assert missing_adaptive.status_code == 404
        assert missing_adaptive.json()["detail"] == "Research job not found"
    finally:
        app.dependency_overrides.clear()
