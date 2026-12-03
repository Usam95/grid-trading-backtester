"""Seed one canonical-engine Ticket 58 result for the real-backend browser contract.

The engine run is real: a deterministic synthetic 5,000-bar series drifts out of its
grid plan, so the canonical GridStrategy re-plans (recenter epochs), cancels open
managed orders, and fills.  The backend projection builds the typed trace, which the
Results route serves from the migrated immutable artifact.  The data is synthetic and
is not production evidence.
"""

from __future__ import annotations

import sys
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "gridlab" / "src"), str(ROOT / "gridlab-studio")]

from gridlab.config.config import BacktestConfig  # noqa: E402
from gridlab.config.models import FeeConfig, FillConfig, SlippageConfig  # noqa: E402
from gridlab.core.enums import FillMode  # noqa: E402
from gridlab.core.models import Candle  # noqa: E402
from gridlab.data.source import InMemoryDataSource  # noqa: E402
from gridlab.engine.engine import BacktestEngine  # noqa: E402
from gridlab.engine.projection_accounting import (  # noqa: E402
    GridProjectionAccounting,
    GridProjectionAccountingContext,
)
from gridlab.strategy.grid import GridStrategy  # noqa: E402
from gridlab.strategy.policies.range import RollingRange  # noqa: E402
from gridlab.strategy.policies.recenter import DriftRecenter  # noqa: E402
from gridlab.strategy.policies.sizing import FixedBaseSizing  # noqa: E402
from gridlab.strategy.policies.spacing import ArithmeticSpacing  # noqa: E402

from backend.gridlab_runs import grid_plan_epoch_records  # noqa: E402
from backend.research_grid_trade_evidence import (  # noqa: E402
    build_grid_trade_evidence,
    grid_trade_source_from_engine,
)
from backend.schemas import (  # noqa: E402
    ResearchProject,
    ResearchSearchIdentity,
    ResearchSearchJob,
    ResearchSearchPreview,
    ResearchSearchRequest,
    ResearchSearchTrial,
)
from backend.studio_runs import SqliteStudioRunStore  # noqa: E402
from backend.research_results import (  # noqa: E402
    build_search_trial_bar_range,
    build_search_trial_section,
)


PROJECT_ID = "ticket-58-browser-grid"
JOB_ID = "ticket-58-browser-search"
EXECUTION_IDENTITY = "execution-ticket-58-browser"
BARS = int(os.environ.get("TICKET58_BARS", "5000"))


def _candles() -> list[Candle]:
    started = datetime(2026, 1, 1, tzinfo=timezone.utc)
    pattern = [0.0, 0.0, -1.5, 1.0, 1.5, -1.0, 0.5]
    candles: list[Candle] = []
    previous = 100.0
    for index in range(BARS):
        base = 100.0 if index < BARS * 0.3 else 100.0 + (index - BARS * 0.3) * (60.0 / (BARS * 0.3))
        close = base + pattern[index % 7]
        candles.append(
            Candle(
                timestamp=started + timedelta(minutes=index),
                open=previous,
                high=max(previous, close) + 0.2,
                low=min(previous, close) - 0.2,
                close=close,
                volume=1000.0,
                index=index,
            )
        )
        previous = close
    return candles


def _canonical_result(candles: list[Candle]):
    config = BacktestConfig(
        symbol="BTCEUR",
        base_asset="BTC",
        quote_currency="EUR",
        initial_cash=1000.0,
        fees=FeeConfig(0.001, 0.001, buy_fee_asset="base"),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    accounting = GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id="run:ticket-58-browser",
            allocation_id="allocation:ticket-58-browser",
            base_asset="BTC",
            quote_asset="EUR",
            venue_quantity_step="0.00000001",
            venue_minimum_quantity="0.00000001",
        )
    )
    strategy = GridStrategy(
        range_policy=RollingRange(fallback_pct=0.1, lookback=50),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(0.5),
        levels=6,
        direction="long",
        recenter_policy=DriftRecenter(0.1),
    )
    result = BacktestEngine(config).run(
        InMemoryDataSource(symbol="BTCEUR", _candles=candles),
        strategy,
        accounting=accounting,
    )
    return result, strategy


def main() -> None:
    database = Path(os.environ.get("TICKET58_DATABASE", str(ROOT / "gridlab-studio" / ".studio" / "playwright.sqlite3")))
    now = datetime(2026, 8, 30, 10, 0, tzinfo=timezone.utc)
    candles = _candles()
    engine_started = time.perf_counter()
    result, strategy = _canonical_result(candles)
    engine_seconds = time.perf_counter() - engine_started
    projection_started = time.perf_counter()
    section = build_grid_trade_evidence(
        grid_trade_source_from_engine(
            result,
            candles,
            symbol="BTCEUR",
            base_asset="BTC",
            quote_asset="EUR",
            dataset_identity="dataset-ticket-58-browser",
            range_identity="range-ticket-58-browser",
            execution_identity=EXECUTION_IDENTITY,
            epoch_records=grid_plan_epoch_records(strategy.epochs),
            transition_records=None,
            posture_evidence=None,
            adaptation_policy_present=False,
        )
    )
    if not hasattr(section, "candles"):
        raise SystemExit(f"canonical trace unavailable: {section.reason_code}")
    projection_seconds = time.perf_counter() - projection_started

    project = ResearchProject(
        id=PROJECT_ID,
        name="Ticket 58 browser grid evidence",
        revision=3,
        lifecycle_state="completed",
        resume_step="results",
        created_at=now - timedelta(days=1),
        updated_at=now,
    )
    preview = ResearchSearchPreview(
        valid=True,
        project_id=PROJECT_ID,
        project_revision=3,
        execution_mode="parameter_search",
        engine_identity="gridlab-engine/browser-58",
        build_identity="gridlab-studio-backend/browser-58",
        dataset_identity="dataset-ticket-58-browser",
        range_identity="range-ticket-58-browser",
        configuration_identity="configuration-browser-58",
        benchmark_identity="benchmark-browser-58",
        family_identity="family-browser-58",
        raw_combination_count=1,
        evaluated_trial_budget=1,
        generated_trial_count=1,
    )
    trial = ResearchSearchTrial(
        ordinal=0,
        parameters={"grid.levels": 6},
        configuration_identity="candidate-configuration-browser-58",
        planned_engine_configuration_identity="engine-configuration-browser-58",
        engine_configuration_identity="engine-configuration-browser-58",
        execution_identity=EXECUTION_IDENTITY,
        execution_state="executed",
        status="COMPLETED",
        result={
            "schema_version": "gridlab-run-evidence/browser-58",
            "provenance": {
                "computed": True,
                "execution_identity": EXECUTION_IDENTITY,
                "required_sections": ["grid_and_trades"],
                "unverified_sections": [],
            },
            "submitted_configuration": {
                "submitted_identity": "submitted-browser-58",
                "effective_identity": "engine-configuration-browser-58",
                "summary": {"Grid levels": "6"},
            },
            "dataset": {
                "selection": {
                    "dataset": {
                        "symbol": "BTCEUR",
                        "dataset_id": "dataset-ticket-58-browser",
                        "quote_asset": "EUR",
                    },
                },
                "snapshot": {
                    "dataset_id": "dataset-ticket-58-browser",
                    "symbol": "BTCEUR",
                    "base_asset": "BTC",
                    "quote_asset": "EUR",
                },
            },
            "engine": {
                "symbol": "BTCEUR",
                "bars": len(candles),
                "initial_cash": 1000.0,
                "final_equity": float(result.final_equity),
                "fees_paid": float(result.fees_paid),
                "metrics": {"total_return": float(result.final_equity) / 1000.0 - 1.0},
            },
            "paired_cycles": {
                "status": "computed",
                "available": True,
                "completed_cycle_count": len(result.allocation_projection.completed_cycles),
            },
            "terminal_disposal": {
                "terminal_disposal_status": "not_triggered",
                "final_base_holdings": str(result.final_base_holdings),
                "final_base_holdings_status": result.end_of_run_base_holdings_status,
            },
            "grid_trade_evidence": section.model_dump(mode="json"),
            "warnings": ["Synthetic canonical-engine seed; not production evidence."],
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
            expected_revision=3,
            execution_mode="parameter_search",
            domains=[],
            trial_budget=1,
        ),
        preview=preview,
        identity=ResearchSearchIdentity(
            code="code-browser-58",
            engine_identity=preview.engine_identity,
            build_identity=preview.build_identity,
            project=PROJECT_ID,
            configuration=preview.configuration_identity,
            dataset=preview.dataset_identity,
            range=preview.range_identity,
            benchmark=preview.benchmark_identity,
            family=preview.family_identity or "",
            request="request-browser-58",
            cache_key="cache-browser-58",
        ),
        trials=[trial],
        result_storage="artifacts",
        planned_trials=1,
        attempted_trials=1,
        completed_trials=1,
        executed_trials=1,
        failed_trials=0,
        winner_eligible=False,
    )
    database.parent.mkdir(parents=True, exist_ok=True)
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        artifact_started = time.perf_counter()
        store.save_research_search_job(job, allow_legacy_embedded=False)
        artifact_seconds = time.perf_counter() - artifact_started
        if BARS == 525_600:
            persisted = store.get_research_search_job_status(JOB_ID)
            if persisted is None or not persisted.trials[0].result_id:
                raise SystemExit("full-history artifact was not published")
            section_call_seconds: dict[str, float] = {}
            for method_name in (
                "get_project",
                "get_research_search_job_operator_status",
                "get_research_search_trial",
                "get_research_search_trial_artifact",
                "migrate_research_result_payloads",
            ):
                original = getattr(store, method_name)

                def timed(*args, _original=original, _name=method_name, **kwargs):
                    started = time.perf_counter()
                    try:
                        return _original(*args, **kwargs)
                    finally:
                        section_call_seconds[_name] = section_call_seconds.get(_name, 0.0) + time.perf_counter() - started

                setattr(store, method_name, timed)
            route_started = time.perf_counter()
            section_response = build_search_trial_section(
                PROJECT_ID,
                JOB_ID,
                0,
                "grid_and_trades",
                store,
                expected_result_id=persisted.trials[0].result_id,
            )
            section_seconds = time.perf_counter() - route_started
            for method_name in section_call_seconds:
                delattr(store, method_name)
            section_bytes = len(section_response.model_dump_json().encode("utf-8"))
            range_start = 1_000
            range_end = range_start + 4_095
            range_started = time.perf_counter()
            range_response = build_search_trial_bar_range(
                PROJECT_ID,
                JOB_ID,
                0,
                range_start,
                range_end,
                store,
                expected_result_id=persisted.trials[0].result_id,
            )
            range_seconds = time.perf_counter() - range_started
            range_bytes = len(range_response.model_dump_json().encode("utf-8"))
            chunk_stats = store._connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(length(payload_blob)), 0), "
                "COALESCE(MAX(content_byte_length), 0) "
                "FROM studio_research_trial_artifact_exact_chunks "
                "WHERE artifact_id = ?",
                (section_response.artifact_id,),
            ).fetchone()
            print(
                json.dumps(
                    {
                        "ticket58_full_history": {
                            "bars": BARS,
                            "engine_seconds": round(engine_seconds, 3),
                            "projection_seconds": round(projection_seconds, 3),
                            "artifact_publish_seconds": round(artifact_seconds, 3),
                            "initial_section_route_seconds": round(section_seconds, 3),
                            "initial_section_call_seconds": {
                                name: round(seconds, 3)
                                for name, seconds in section_call_seconds.items()
                            },
                            "initial_section_json_bytes": section_bytes,
                            "retained_points": section_response.payload.sampling.retained_point_count,
                            "event_references": section_response.payload.sampling.event_anchor_bar_count,
                            "exact_chunk_count": int(chunk_stats[0]),
                            "exact_chunks_compressed_bytes": int(chunk_stats[1]),
                            "largest_exact_chunk_raw_bytes": int(chunk_stats[2]),
                            "range_bars": len(range_response.bars) if range_response.status == "computed" else 0,
                            "range_route_seconds": round(range_seconds, 3),
                            "range_response_json_bytes": range_bytes,
                        }
                    },
                    sort_keys=True,
                )
            )


if __name__ == "__main__":
    main()
