"""Seed one immutable completed result for the real-backend browser contract."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "gridlab" / "src"), str(ROOT / "gridlab-studio")]

from backend.schemas import (  # noqa: E402
    ResearchProject,
    ResearchSearchIdentity,
    ResearchSearchJob,
    ResearchSearchPreview,
    ResearchSearchRequest,
    ResearchSearchTrial,
)
from backend.studio_runs import SqliteStudioRunStore  # noqa: E402


PROJECT_ID = "ticket-57-browser-results"
JOB_ID = "ticket-57-browser-search"


def main() -> None:
    database = ROOT / "gridlab-studio" / ".studio" / "playwright.sqlite3"
    now = datetime(2026, 8, 30, 10, 0, tzinfo=timezone.utc)
    project = ResearchProject(
        id=PROJECT_ID,
        name="Ticket 57 browser results",
        revision=7,
        lifecycle_state="completed",
        resume_step="results",
        created_at=now - timedelta(days=1),
        updated_at=now,
    )
    preview = ResearchSearchPreview(
        valid=True,
        project_id=PROJECT_ID,
        project_revision=7,
        execution_mode="parameter_search",
        engine_identity="gridlab-engine/browser-57",
        build_identity="gridlab-studio-backend/browser-57",
        dataset_identity="dataset-browser-57",
        range_identity="range-browser-57",
        configuration_identity="configuration-browser-57",
        benchmark_identity="benchmark-browser-57",
        family_identity="family-browser-57",
        raw_combination_count=1,
        evaluated_trial_budget=1,
        generated_trial_count=1,
    )
    trial = ResearchSearchTrial(
        ordinal=0,
        parameters={"grid.levels": 12},
        configuration_identity="candidate-configuration-browser-57",
        planned_engine_configuration_identity="engine-configuration-browser-57",
        engine_configuration_identity="engine-configuration-browser-57",
        status="COMPLETED",
        result={
            "schema_version": "gridlab-run-evidence/browser-57",
            "provenance": {
                "computed": False,
                "required_sections": [],
                "unverified_sections": ["engine", "paired_cycles", "terminal_disposal"],
            },
            "submitted_configuration": {
                "submitted_identity": "submitted-browser-57",
                "effective_identity": "engine-configuration-browser-57",
                "summary": {"Grid levels": "12"},
            },
            "dataset": {
                "selection": {
                    "dataset": {
                        "symbol": "SOLEUR",
                        "dataset_id": "dataset-browser-57",
                        "quote_asset": "EUR",
                    },
                },
                "snapshot": {
                    "dataset_id": "dataset-browser-57",
                    "symbol": "SOLEUR",
                    "base_asset": "SOL",
                    "quote_asset": "EUR",
                },
            },
            "engine": {
                "symbol": "SOLEUR",
                "initial_cash": 250.0,
                "final_equity": 275.0,
                "fees_paid": 2.5,
                "metrics": {"total_return": 0.1, "max_drawdown": -0.04},
            },
            "paired_cycles": {
                "status": "computed",
                "available": True,
                "completed_cycle_count": 3,
            },
            "terminal_disposal": {
                "terminal_disposal_status": "not_triggered",
                "final_base_holdings": "1.25",
                "final_base_holdings_status": "retained_base_holdings",
            },
            "warnings": ["Test-only hand-authored values; not production evidence."],
        },
    )
    job = ResearchSearchJob(
        id=JOB_ID,
        status="COMPLETED",
        created_at=now - timedelta(minutes=10),
        updated_at=now,
        started_at=now - timedelta(minutes=9),
        completed_at=now,
        progress=100,
        phase="COMPLETED",
        project_id=PROJECT_ID,
        request=ResearchSearchRequest(
            expected_revision=7,
            execution_mode="parameter_search",
            domains=[],
            trial_budget=1,
        ),
        preview=preview,
        identity=ResearchSearchIdentity(
            code="code-browser-57",
            engine_identity=preview.engine_identity,
            build_identity=preview.build_identity,
            project=PROJECT_ID,
            configuration=preview.configuration_identity,
            dataset=preview.dataset_identity,
            range=preview.range_identity,
            benchmark=preview.benchmark_identity,
            family=preview.family_identity or "",
            request="request-browser-57",
            cache_key="cache-browser-57",
        ),
        trials=[trial],
        planned_trials=1,
        attempted_trials=1,
        completed_trials=1,
        failed_trials=0,
        winner_eligible=False,
    )
    database.parent.mkdir(parents=True, exist_ok=True)
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)


if __name__ == "__main__":
    main()
