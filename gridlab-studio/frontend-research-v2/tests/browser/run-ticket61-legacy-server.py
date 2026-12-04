"""Serve V2 and the real Studio API with a process-isolated synthetic SQLite store."""
from __future__ import annotations

import argparse
import atexit
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
import shutil

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT / "gridlab" / "src"), str(ROOT / "gridlab-studio")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    temp_root = Path(tempfile.gettempdir()).resolve()
    data_dir = Path(tempfile.mkdtemp(prefix="ticket61-legacy-browser-", dir=temp_root)).resolve()
    if data_dir.parent != temp_root or not data_dir.name.startswith("ticket61-legacy-browser-"):
        raise RuntimeError("Unexpected temporary browser fixture directory")
    atexit.register(shutil.rmtree, data_dir, ignore_errors=True)
    os.environ["GRIDLAB_STUDIO_DATABASE"] = str(data_dir / "studio.sqlite3")
    os.environ["GRIDLAB_HOLDOUT_DATABASE"] = str(data_dir / "holdout.sqlite3")

    from backend.schemas import (
        BacktestRequest, ExperimentsJob, ExperimentsJobIdentity,
        ExperimentsJobRequest, ExperimentsPerformanceBudget, GridLabRunJob,
        GridLabRunJobIdentity, GridLabRunRequest, PanelRobustnessJob,
        PanelRobustnessJobIdentity, PanelRobustnessJobRequest, ResearchJob,
        ResearchJobIdentity, ResearchJobRequest,
    )
    from backend.studio_runs import SqliteStudioRunStore

    now = datetime.now(timezone.utc)
    job = GridLabRunJob(
        id="ticket61-synthetic-legacy-run", status="FAILED", created_at=now,
        updated_at=now, progress=0, phase="FAILED",
        error="Synthetic browser fixture; no production dataset was read.",
        request=GridLabRunRequest(dataset_identity="synthetic-ticket61", range_identity="synthetic-range"),
        identity=GridLabRunJobIdentity(
            code="synthetic-code", configuration="synthetic-config", dataset="synthetic-dataset",
            request="synthetic-request", cache_key="synthetic-cache",
        ),
    )
    experiment = ExperimentsJob(
        id="ticket61-synthetic-classic-experiment",
        status="FAILED", created_at=now, updated_at=now, progress=0,
        phase="FAILED", error="Synthetic browser fixture; no production dataset was read.",
        run_kind="synthetic",
        request=ExperimentsJobRequest.model_validate({
            "run_kind": "synthetic",
            "synthetic": {"spec": {
                "symbol": "TESTUSDT", "market_type": "spot", "initial_cash": 100,
                "grid": {"levels": 2, "lower": 90, "upper": 110, "spacing": "geometric", "direction": "neutral"},
                "sizing": {"mode": "fixed_quote", "value": 10},
                "data": {"kind": "synthetic", "n": 50, "start_price": 100, "seed": 1, "sigma": 0.01, "regime": "range"},
            }, "options": {"include_trades": False, "with_report": False}},
        }),
        identity=ExperimentsJobIdentity(
            code="synthetic-code", run_kind="synthetic", configuration="synthetic-config",
            options="synthetic-options", dataset="synthetic-dataset",
            request="synthetic-request", cache_key="synthetic-cache",
        ),
        performance_budget=ExperimentsPerformanceBudget(requested_candles=50, requested_range_days=1),
    )
    panel_job = PanelRobustnessJob(
        id="ticket61-synthetic/panel-job", status="FAILED", created_at=now,
        updated_at=now, progress=0, phase="FAILED",
        error="Synthetic browser fixture; no production dataset was read.",
        request=PanelRobustnessJobRequest(
            dataset_id="synthetic-panel-dataset", start=now - timedelta(days=1), end=now,
        ),
        identity=PanelRobustnessJobIdentity(
            code="synthetic-panel-code", configuration="synthetic-panel-config",
            contract="synthetic-panel-contract", request="synthetic-panel-request",
            proposed_dataset="synthetic-panel-dataset", cache_key="synthetic-panel-cache",
        ),
    )
    adaptive_job = ResearchJob(
        id="ticket61-synthetic/adaptive-job", status="FAILED", created_at=now,
        updated_at=now, progress=0, phase="FAILED",
        error="Synthetic browser fixture; no production dataset was read.",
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
    with SqliteStudioRunStore(Path(os.environ["GRIDLAB_STUDIO_DATABASE"])) as store:
        store.save_gridlab_run_job(job)
        store.save_experiments_job(experiment)
        store.save_experiments_job(experiment.model_copy(update={"id": "ticket61/classic-experiment"}))
        store.save_panel_robustness_job(panel_job)
        store.save_job(adaptive_job)

    import uvicorn
    from backend.app import app
    uvicorn.run(app, host="127.0.0.1", port=args.port, lifespan="off")


if __name__ == "__main__":
    main()
