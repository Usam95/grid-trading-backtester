"""Isolated synthetic upstream-evidence adapter for Ticket 60 browser tests.

This module is loaded only by ``playwright.ticket60.config.ts``. It keeps the
real Studio routes, candidate policy, and SQLite persistence in the request
path. Only expensive upstream Ticket 16/Ticket 17 resolvers are supplied by
explicitly synthetic fixtures. A reviewed exposure inventory is registered
through the real inventory API against the isolated Studio SQLite store.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import uuid
import tempfile

from fastapi import Depends
from fastapi.responses import JSONResponse

ROOT = Path(__file__).resolve().parents[4]
import sys

sys.path[:0] = [str(ROOT / "gridlab" / "src"), str(ROOT / "gridlab-studio")]

from backend import app as studio  # noqa: E402
from backend.benchmark_registry import (  # noqa: E402
    _side_fee_rate,
    _side_slippage,
    benchmark_identity,
    project_benchmark_expectations,
)
from backend.research_performance_exposure_inventory import (  # noqa: E402
    enumerate_performance_exposure_inventory,
)
from backend.schemas import (  # noqa: E402
    ResearchBenchmarkArtifact,
    ResearchBenchmarkMetrics,
    ResearchBenchmarkProvenance,
    ResearchBenchmarkRequest,
    ResearchBenchmarkSelection,
    ResearchDataSelection,
    ResearchConfigurationRecord,
    ResearchConfigurationReview,
    ResearchProject,
    ResearchProjectReferences,
    ResearchSearchJob,
)
from backend.studio_runs import SqliteStudioRunStore, studio_run_store  # noqa: E402
from backend.research_candidate_decision import (  # noqa: E402
    TICKET17_ANALYSIS_INPUT_CONTRACT_SCHEMA,
    TICKET17_DEVELOPMENT_DERIVATION_POLICY,
)
from gridlab.canonical._identity import content_identity  # noqa: E402
from gridlab.research.holdout_exposure import (  # noqa: E402
    ExposureCoverage,
    ExposureSnapshot,
    historical_baseline_snapshot,
)
from gridlab.research.holdout_package import SQLiteHoldoutPackageStore  # noqa: E402
from gridlab.research.panel_robustness import (  # noqa: E402
    REQUIRED_SECTIONS as TICKET17_REQUIRED_SECTIONS,
)
from gridlab.research.walk_forward import (  # noqa: E402
    REQUIRED_HARD_GATE_MANIFEST as TICKET16_GATES,
    REQUIRED_SECTIONS as TICKET16_REQUIRED_SECTIONS,
)

NOW = datetime.now(timezone.utc)
DEVELOPMENT_DATASET = "synthetic-ticket60-development-dataset"
DEVELOPMENT_RANGE = "synthetic-ticket60-development-range"
SOURCE_DATASET = "synthetic-ticket60-source-dataset"
SOURCE_RANGE = "synthetic-ticket60-source-range"
TEST_EVIDENCE_LABEL = "SYNTHETIC TEST FIXTURE — not research evidence"

_ticket20_path = ROOT / "gridlab" / "tests" / "test_ticket20_holdout_package.py"
_ticket20_spec = spec_from_file_location("ticket60_ticket20_fixture_helpers", _ticket20_path)
assert _ticket20_spec and _ticket20_spec.loader
_ticket20 = module_from_spec(_ticket20_spec)
_ticket20_spec.loader.exec_module(_ticket20)

_panel_jobs: dict[str, Any] = {}


def _panel_fixture(job: ResearchSearchJob, trial: Any, t16_identity: str) -> dict[str, Any]:
    artifact = _ticket20._independent_ticket17_artifact(
        execution_configuration_identity=t16_identity,
        development_dataset_identity=DEVELOPMENT_DATASET,
        source_start=datetime(2023, 4, 1, tzinfo=timezone.utc),
        search_request_identity="synthetic-ticket60-search-request",
        proposed_symbol=job.preview.effective["symbol"],
    )
    development_window = _ticket20._walk_forward_window_contract(
        "BTCEUR",
        datetime(2023, 4, 1, tzinfo=timezone.utc),
        DEVELOPMENT_DATASET,
        holdout_ready=False,
    )["development"]
    development_window["dataset_identity"] = DEVELOPMENT_DATASET
    development_window["range_identity"] = DEVELOPMENT_RANGE
    artifact["data_window_contract"] = {"development": development_window}
    artifact["provenance"] = {
        "computed": True,
        "kind": "COMPUTED",
        "required_sections": list(TICKET17_REQUIRED_SECTIONS),
        "computed_sections": list(TICKET17_REQUIRED_SECTIONS),
        "unverified_sections": [],
        "fixture_backed": False,
        "test_fixture_label": TEST_EVIDENCE_LABEL,
    }
    artifact["panel"]["breadth_rule"]["passed"] = True
    artifact["methodology"]["panel_candidate_eligibility"]["passed"] = True
    artifact["gates"] = {
        "positive_regime_cells": {"passed": True},
        "sideways_aggregate": {"passed": True},
        "adverse_cells_within_risk": {"passed": True},
        "regime_coverage_complete": {"passed": True},
    }
    artifact["regimes"].update({
        "coverage_complete": True,
        "calendar_coverage_complete": True,
    })
    artifact["adaptation"] = {
        "states": [
            {"state": name, "covered": True}
            for name in (
                "RANGE_NORMAL", "RANGE_HIGH_VOLATILITY", "TREND_UP",
                "TREND_DOWN", "UNCERTAIN",
            )
        ],
        "downtrend_no_chase": {"passed": True},
        "uncertain_evidence_freeze": {"passed": True},
    }
    artifact["stress"] = {
        "settings": [
            {"name": name, "changed_execution_path": True, "within_risk": True}
            for name in ("fee", "aggressive_execution_cost", "participation_queue", "latency", "combined")
        ],
        "every_setting_changed_execution_path": True,
        "combined": {"positive": True, "within_risk": True, "terminal_stop": False},
    }
    artifact["invariants"] = {
        name: {"passed": True}
        for name in ("accounting", "inventory", "cycles", "fees", "replay", "safety")
    }
    artifact["adverse_execution"] = {
        "test_fixture_label": TEST_EVIDENCE_LABEL,
        "stress_paths": ["fee", "aggressive_execution_cost", "participation_queue", "latency", "combined"],
    }
    artifact["economics"] = {
        "positive_realized_paired_cycle_evidence": {
            "value": 1,
            "cycles": 1,
            "cycle_provenance": {
                "computed": True,
                "matches_trade_ledger": True,
                "test_fixture_label": TEST_EVIDENCE_LABEL,
            },
        }
    }
    _ticket20._reseal_ticket17(artifact)
    return artifact


def _ticket16_fixture(job: ResearchSearchJob, ordinal: int) -> dict[str, Any]:
    trial = job.trials[ordinal]
    symbol = str(job.preview.effective.get("symbol", "BTCEUR"))
    execution_identity = f"synthetic-ticket60-ticket16-execution-{ordinal}"
    source_start = datetime(2023, 4, 1, tzinfo=timezone.utc)
    folds, methodology = _ticket20._independent_ticket16_methodology(
        symbol,
        source_start=source_start,
        execution_configuration_identity=execution_identity,
        development_dataset_identity=DEVELOPMENT_DATASET,
    )
    for fold in folds:
        start = datetime.fromisoformat(fold["test"]["start"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(fold["test"]["end_exclusive"].replace("Z", "+00:00"))
        days = (end.date() - start.date()).days
        # A small deterministic alternating path is deliberately synthetic.
        daily = [
            {"date": (start.date() + timedelta(days=index)).isoformat(),
             "return": 0.0006 if index % 2 else 0.0003}
            for index in range(days)
        ]
        fold["results"] = {
            "daily_flow_adjusted_returns": daily,
            "flow_adjusted_return": sum(float(row["return"]) for row in daily),
            "drawdown": -0.02 - ordinal * 0.005,
            "max_concurrent_effective_orders": 4 + ordinal,
            "gross_quote_turnover": 1000 + ordinal * 10,
        }
        fold["cycle_accounting"] = {
            "provenance": {
                "computed": True,
                "source": "canonical-allocation-projection/v1",
                "identity": f"synthetic-ticket60-cycle-ledger-{ordinal}-{fold['fold']}",
            },
            "completed_cumulative_paired_cycles": [{
                "status": "FINALIZED",
                "provenance_available": True,
                "cycle_id": f"synthetic-ticket60-cycle-{ordinal}-{fold['fold']}",
                "paired_obligation_id": f"synthetic-ticket60-obligation-{ordinal}-{fold['fold']}",
            }],
            "completed_cycle_count": 1,
        }
    window = _ticket20._walk_forward_window_contract(
        symbol, source_start, DEVELOPMENT_DATASET, holdout_ready=False
    )
    window["development"]["dataset_identity"] = DEVELOPMENT_DATASET
    window["symbol"] = symbol
    window["interval"] = "1m"
    window["development"]["range_identity"] = DEVELOPMENT_RANGE
    source_range = content_identity("development-holdout-source-range/v1", {
        "source_origin_identity": window["source_origin_identity"],
        "start": window["source"]["start"],
        "end_exclusive": window["source"]["end_exclusive"],
        "interval": window["interval"],
        "derivation_policy": window["derivation_policy"],
    })
    window["source_range_identity"] = source_range
    window["source"]["range_identity"] = source_range
    holdout = window["locked_holdout"]
    holdout_reference = {
        "source_dataset_identity": window["source_dataset_identity"],
        "source_range_identity": source_range,
        "start": holdout["start"],
        "end_exclusive": holdout["end_exclusive"],
        "interval": window["interval"],
        "derivation_policy": window["derivation_policy"],
    }
    holdout["dataset_identity"] = content_identity("locked-holdout-range-reference/v1", holdout_reference)
    holdout["range_identity"] = content_identity("locked-holdout-range/v1", holdout_reference)
    summary_gates: dict[str, Any] = {}
    for gate in TICKET16_GATES:
        if not gate["path"].startswith("summary.gates."):
            continue
        keys = gate["path"].split(".")[2:]
        current = summary_gates
        for key in keys[:-1]:
            current = current.setdefault(key, {})
        current[keys[-1]] = {"passed": True}
    evidence = {
        "schema": "walk-forward-return-activity-evidence/v1",
        "provenance": {
            "computed": True,
            "kind": "COMPUTED",
            "required_sections": list(TICKET16_REQUIRED_SECTIONS),
            "computed_sections": list(TICKET16_REQUIRED_SECTIONS),
            "unverified_sections": [],
            "fixture_backed": False,
            "development_only": True,
            "holdout_exposed": False,
            "test_fixture_label": TEST_EVIDENCE_LABEL,
        },
        "identity": {
            "execution_configuration_identity": execution_identity,
            "development_dataset_identity": DEVELOPMENT_DATASET,
        },
        "data_window_contract": window,
        "methodology": methodology,
        "folds": folds,
        "invariants": {
            name: {"passed": True}
            for name in ("accounting", "inventory", "cycles", "fees", "replay", "safety")
        },
        "summary": {"gates": summary_gates},
        "test_fixture_label": TEST_EVIDENCE_LABEL,
    }
    content = {key: value for key, value in evidence.items() if key != "identity"}
    evidence["identity"].update({
        "artifact_id": _ticket20._content_identity("sha256", content),
        "report_id": _ticket20._content_identity("sha256", {"report": content}),
    })
    return {
        "artifact_kind": "ticket16-standalone-development/v1",
        "project_id": job.project_id,
        "search_job_id": job.id,
        "trial_ordinal": ordinal,
        "search_family_identity": job.preview.family_identity,
        "candidate_configuration_identity": trial.configuration_identity,
        "engine_configuration_identity": trial.engine_configuration_identity,
        "execution_configuration_identity": execution_identity,
        "source_dataset_identity": SOURCE_DATASET,
        "source_range_identity": SOURCE_RANGE,
        "development_dataset_identity": DEVELOPMENT_DATASET,
        "development_range_identity": DEVELOPMENT_RANGE,
        "data_role": "development",
        "development_interval_policy": "ticket16-production-strict-snapshot/v1",
        "evidence": evidence,
        "test_fixture_label": TEST_EVIDENCE_LABEL,
    }


def _register_reviewed_exposure_inventory(store: SqliteStudioRunStore, project_id: str,
                                          family_identity: str) -> None:
    draft = enumerate_performance_exposure_inventory(
        store, project_id=project_id, family_identity=family_identity
    )
    manifest = draft.as_json()["review_manifest_template"]
    manifest.update({
        "reviewer_identity": "synthetic-ticket60-browser-review-fixture",
        "reviewed_at": (NOW - timedelta(minutes=1)).isoformat(),
        "reviewed_inventory_identity": draft.inventory_identity,
        "reviewed_discovered_inspection_ids": list(draft.discovered_inspection_ids),
        "record_mappings": [],
        "manual_inspections": [],
        "reviewed_manual_inspection_ids": [],
        "no_other_performance_sources": True,
    })
    reviewed = enumerate_performance_exposure_inventory(
        store,
        project_id=project_id,
        family_identity=family_identity,
        reviewed_manifest=manifest,
    )
    if not reviewed.complete:
        raise RuntimeError(
            "synthetic browser inventory fixture did not satisfy reviewed coverage: "
            + "; ".join(reviewed.review_issues)
        )
    ledger = reviewed.register(store._connection)
    if not ledger.is_usable_for_complete_dsr:
        raise RuntimeError("synthetic browser inventory fixture failed durable proof verification")


def _synthetic_benchmark(project_id: str, selection: ResearchDataSelection,
                         configuration_id: str, effective: dict[str, Any]) -> tuple[Any, Any]:
    expected = project_benchmark_expectations(effective, selection)
    request = ResearchBenchmarkRequest.model_validate({
        "kind": "buy_and_hold",
        "parameters": {},
        "data_selection_id": selection.selection_id,
        "configuration_identity": configuration_id,
        "project_id": project_id,
        **expected,
    })
    quote = request.allocation.quote
    costs = request.costs.model_dump(exclude_none=True)
    execution = request.execution.model_dump(exclude_none=True)
    acquisition_rate = _side_fee_rate(costs, "acquisition")
    disposal_rate = _side_fee_rate(costs, "disposal")
    acquisition_slippage = _side_slippage(execution, costs, "acquisition")
    disposal_slippage = _side_slippage(execution, costs, "disposal")
    acquisition_market = Decimal("10")
    disposal_market = Decimal("10")
    acquisition_price = acquisition_market * (Decimal("1") + acquisition_slippage)
    disposal_price = disposal_market * (Decimal("1") - disposal_slippage)
    acquisition_fee = quote * acquisition_rate
    base = (quote - acquisition_fee) / acquisition_price
    gross = base * disposal_price
    disposal_fee = gross * disposal_rate
    net = gross - disposal_fee
    metrics = ResearchBenchmarkMetrics.model_validate({
        "total_return": net / quote - Decimal("1"),
        "final_equity": net,
        "max_drawdown": min(Decimal("0"), net / quote - Decimal("1")),
        "fees_paid": acquisition_fee + disposal_fee,
        "acquisition_fee_quote": acquisition_fee,
        "terminal_disposal_fee_quote": disposal_fee,
        "base_holdings": base,
        "final_base_holdings": Decimal("0"),
        "final_quote_holdings": net,
        "acquisition_market_price": acquisition_market,
        "acquisition_price": acquisition_price,
        "acquisition_slippage_frac": acquisition_slippage,
        "acquisition_fee_rate": acquisition_rate,
        "terminal_disposal_market_price": disposal_market,
        "terminal_disposal_price": disposal_price,
        "terminal_disposal_slippage_frac": disposal_slippage,
        "terminal_disposal_fee_rate": disposal_rate,
        "terminal_disposal_gross_quote_proceeds": gross,
        "terminal_disposal_quote_proceeds": net,
        "quote_asset": request.allocation.quote_asset,
        "equity_curve": [quote, net],
        "terminal_disposal": {
            "status": "DISPOSED",
            "base_quantity": base,
            "market_price": disposal_market,
            "execution_price": disposal_price,
            "gross_quote_proceeds": gross,
            "fee_quote": disposal_fee,
            "net_quote_proceeds": net,
        },
    })
    artifact = ResearchBenchmarkArtifact(
        artifact_id=f"synthetic-ticket60-benchmark:{project_id}",
        benchmark_kind="buy_and_hold",
        identity=benchmark_identity(request),
        status="COMPLETED",
        metrics=metrics,
        provenance=ResearchBenchmarkProvenance(
            computed=True,
            source="synthetic-ticket60-browser-fixture",
            unverified_sections=[],
            limitations=[TEST_EVIDENCE_LABEL],
        ),
        request=request,
        created_at=NOW,
    )
    selection_record = ResearchBenchmarkSelection(
        selection_id=f"synthetic-ticket60-benchmark-selection:{project_id}",
        project_id=project_id,
        project_revision=2,
        artifact_ids=[artifact.artifact_id],
        created_at=NOW,
    )
    return artifact, selection_record


def _seed_test_holdout_store() -> None:
    """Install reviewed synthetic TESTEUR source coverage with no exposure."""
    configured = studio.os.environ.get("GRIDLAB_HOLDOUT_DATABASE")
    if not configured:
        raise RuntimeError("Ticket 60 isolated Ticket103 database is not configured")
    path = Path(configured)
    path.parent.mkdir(parents=True, exist_ok=True)
    holdout = SQLiteHoldoutPackageStore(path)
    try:
        baseline = historical_baseline_snapshot()
        coverage = ExposureCoverage(
            source_system="binance-spot-official",
            source_lineage="binance-spot-official:TESTEUR",
            symbol="TESTEUR",
            start=datetime(2026, 2, 1, tzinfo=timezone.utc),
            end_exclusive=datetime(2026, 12, 1, tzinfo=timezone.utc),
            reviewer_identity="synthetic-ticket60-test-source-review",
            inventory_identity="synthetic-ticket60-TESTEUR-source-inventory/v1",
            resolved_unknown_consumers=("ticket112-archive-wide-evidence-and-audit",),
        )
        holdout.activate_exposure_snapshot(ExposureSnapshot.create(
                baseline.records,
                (*baseline.coverage, coverage),
                baseline.uncertainties,
            ))
    finally:
        holdout.close()


def _synthetic_holdout_source(archives: Any, symbol: str) -> dict[str, str] | None:
    """Provide source metadata only for the synthetic TESTEUR browser fixture."""
    if symbol != "TESTEUR":
        return original_holdout_source(archives, symbol)
    return {
        "source_system": "binance-spot-official",
        "source_lineage": "binance-spot-official:TESTEUR",
        "dataset_identity": "synthetic-ticket60-TESTEUR-verified-source-dataset/v1",
        "range_identity": "synthetic-ticket60-TESTEUR-verified-2026-holdout-range/v1",
    }


def _install_test_adapters() -> Any:
    original_store_dependency = studio_run_store
    global original_holdout_source
    original_holdout_source = studio._ticket60_holdout_source

    def synthetic_resolve_ticket16(**kwargs: Any) -> Any:
        artifact = _ticket16_fixture(kwargs["search_job"], kwargs["trial_ordinal"])
        artifact["selection_id"] = kwargs["development_selection"].selection_id
        return SimpleNamespace(
            retrieved=True,
            artifact=artifact,
            blocker=None,
        )

    def synthetic_resolve_panel(project_id: str, job_id: str, ordinal: int,
                                result_id: str | None, store: Any, archives: Any,
                                qualification_track: str = "symbol_specific"):
        job = store.get_research_search_job(job_id)
        trial = job.trials[ordinal]
        selection = store.get_data_selection(store.get_project(project_id).references.data)
        ticket16 = _ticket16_fixture(job, ordinal)
        artifact = _panel_fixture(job, trial, ticket16["execution_configuration_identity"])
        window = ticket16["evidence"]["data_window_contract"]
        development = window["development"]
        symbol = selection.symbol
        calendar = "synthetic-ticket60-analysis-calendar"
        manifest = "synthetic-ticket60-source-manifest"
        partitions = list(selection.partition_identities)
        source_identity = content_identity("panel-source-dataset/v1", {
            "symbol": symbol,
            "dataset_id": selection.dataset_id,
            "manifest_identity": manifest,
            "partition_identities": partitions,
        })
        snapshot = {
            "start": window["source"]["start"],
            "end_exclusive": development["end_exclusive"],
            "dataset_identity": "synthetic-ticket60-daily-dataset",
            "range_identity": "synthetic-ticket60-daily-range",
            "sequence_identity": "synthetic-ticket60-daily-sequence",
        }
        source_range = content_identity("panel-source-range/v1", {
            "dataset_identity": source_identity,
            "source_interval": "1m",
            "start": datetime.fromisoformat(snapshot["start"]),
            "end": datetime.fromisoformat(snapshot["end_exclusive"]),
        })
        resampling = {
            "source_interval": "1m",
            "target_interval": "1d",
            "algorithm": "ohlcv_utc_bucket_aggregation",
            "algorithm_version": "v1",
            "aggregation_boundary": "utc_day_start",
            "aggregation_timezone": "UTC",
            "window_start": snapshot["start"],
            "window_end": snapshot["end_exclusive"],
            "source_window_end": window["source"]["end_exclusive"],
            "calendar_identity": calendar,
        }
        analysis = {
            **resampling,
            "schema": TICKET17_ANALYSIS_INPUT_CONTRACT_SCHEMA,
            "symbol": symbol,
            "source_dataset_id": selection.dataset_id,
            "source_manifest_identity": manifest,
            "source_partition_identities": partitions,
            "source_dataset_identity": source_identity,
            "source_range_identity": source_range,
            "resampled_series_dataset_identity": snapshot["dataset_identity"],
            "resampled_series_range_identity": snapshot["range_identity"],
            "resampled_series_sequence_identity": snapshot["sequence_identity"],
            "resampling_contract": resampling,
            "resampling_contract_identity": content_identity("panel-resampling-contract/v1", resampling),
        }
        artifact.update({
            "qualification_track": qualification_track,
            "qualification_policy_id": studio.QUALIFICATION_POLICY_ID,
            "data_window_contracts": {symbol: {
                "symbol": symbol,
                "source_origin_identity": selection.dataset_id,
                "interval": "1d",
                "derivation_policy": TICKET17_DEVELOPMENT_DERIVATION_POLICY,
                "source": window["source"],
                "development": development,
                "development_snapshot": snapshot,
                "source_dataset_identity": snapshot["dataset_identity"],
                "source_range_identity": snapshot["range_identity"],
                "source_sequence_identity": snapshot["sequence_identity"],
                "analysis_input_contract": analysis,
            }},
        })
        methodology = artifact["methodology"]
        methodology["candidate_configuration_identity"] = trial.configuration_identity
        methodology["development_search"].update({
            "search_family_identity": job.preview.family_identity,
            "candidate_configuration_identity": trial.configuration_identity,
        })
        methodology["qualification_claims"] = {
            "policy_id": studio.QUALIFICATION_POLICY_ID,
            "selected_track": qualification_track,
            "symbol_specific": {
                "proposed_symbol": symbol,
                "independent_fold_local": True,
                "rolling_and_expanding_economics": True,
                "eligible": True,
            },
        }
        _ticket20._reseal_ticket17(artifact)
        cache_key = f"synthetic-ticket60:{project_id}:{job_id}:{ordinal}:{qualification_track}"
        binding = SimpleNamespace(
            project_id=project_id,
            job_id=job_id,
            candidate_ordinal=ordinal,
            result_id=trial.result_id,
            qualification_track=qualification_track,
            qualification_policy_id=studio.QUALIFICATION_POLICY_ID,
            producer_identity=studio.PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
            calendar_identity=calendar,
            candidate_configuration_identity=trial.configuration_identity,
            engine_configuration_identity=trial.engine_configuration_identity,
            dataset_identity=SOURCE_DATASET,
            range_identity=SOURCE_RANGE,
            fold_selection=SimpleNamespace(search_family_identity=job.preview.family_identity),
        )
        _panel_jobs[cache_key] = SimpleNamespace(
            status="COMPLETED",
            result=artifact,
            request=SimpleNamespace(
                candidate_binding=binding,
                qualification_track=qualification_track,
                qualification_policy_id=studio.QUALIFICATION_POLICY_ID,
                dataset_id=selection.dataset_id,
                start=selection.requested_start,
                end=selection.requested_end,
                analysis_interval="1d",
            ),
        )
        selected = SimpleNamespace(result_id=trial.result_id or result_id or "")
        bound = SimpleNamespace(identity=SimpleNamespace(cache_key=cache_key))
        return selected, bound, None

    def test_store_dependency():
        configured = studio.os.environ.get("GRIDLAB_STUDIO_DATABASE")
        if not configured:
            raise RuntimeError("Ticket 60 isolated test database is not configured")
        with SqliteStudioRunStore(Path(configured)) as store:
            original_lookup = store.latest_panel_robustness_job_by_cache_key
            store.latest_panel_robustness_job_by_cache_key = lambda cache_key: (
                _panel_jobs.get(cache_key) or original_lookup(cache_key)
            )
            yield store

    studio.app.dependency_overrides[original_store_dependency] = test_store_dependency
    studio.resolve_ticket16_artifact = synthetic_resolve_ticket16
    studio._resolve_candidate_panel_binding = synthetic_resolve_panel
    studio._ticket60_holdout_source = _synthetic_holdout_source
    _seed_test_holdout_store()

    @studio.app.post("/__ticket60/reset-isolated-state")
    def reset_isolated_state():
        suffix = uuid.uuid4().hex
        temp = Path(tempfile.gettempdir())
        studio.os.environ["GRIDLAB_STUDIO_DATABASE"] = str(temp / f"ticket60-browser-{suffix}.sqlite3")
        studio.os.environ["GRIDLAB_HOLDOUT_DATABASE"] = str(temp / f"ticket60-holdout-{suffix}.sqlite3")
        _seed_test_holdout_store()
        return JSONResponse({"isolated": True, "synthetic": True})

    @studio.app.post("/__ticket60/seed-selection-project")
    def seed_selection_project(
        symbol: str = "BTCEUR",
        store: SqliteStudioRunStore = Depends(test_store_dependency),
    ):
        project_id = f"synthetic-ticket60-{uuid.uuid4().hex}"
        selection_id = f"synthetic-ticket60-selection-{uuid.uuid4().hex}"
        job_id = f"synthetic-ticket60-search-{uuid.uuid4().hex}"
        configuration_id = f"synthetic-ticket60-configuration:{project_id}"
        benchmark_selection_id = f"synthetic-ticket60-benchmark-selection:{project_id}"
        effective = {
            "symbol": symbol,
            "initial_cash": 250.0,
            "bootstrap": {},
            "fees": {"maker": 0, "taker": 0.0005},
            "fill": {},
            "slippage": {},
            "exchange_rules": {},
        }
        project = ResearchProject(
            id=project_id,
            name=f"{TEST_EVIDENCE_LABEL} candidate decision persistence",
            revision=1,
            lifecycle_state="completed",
            resume_step="candidates",
            created_at=NOW,
            updated_at=NOW,
            references=ResearchProjectReferences(
                search=job_id,
                configuration=configuration_id,
                benchmark=benchmark_selection_id,
            ),
        )
        store.save_project(project)
        selection = ResearchDataSelection(
            selection_id=selection_id,
            project_id=project_id,
            project_revision=2,
            archive_id="synthetic-ticket60-archive",
            dataset_id="synthetic-ticket60-dataset",
            dataset_identity=SOURCE_DATASET,
            symbol=symbol,
            quote_asset="EUR",
            base_asset="TEST" if symbol == "TESTEUR" else "BTC",
            interval="1mo",
            role="strict_replay",
            requested_start=datetime(2023, 4, 1, tzinfo=timezone.utc),
            requested_end=datetime(2026, 12, 1, tzinfo=timezone.utc),
            range_identity=SOURCE_RANGE,
            partition_identities=["synthetic-ticket60-partition"],
            analysis_readiness="ready",
            strict_replay_readiness="ready",
            blocking_reasons=[],
            findings=[],
            created_at=NOW,
        )
        updated = project.model_copy(update={
            "revision": 2,
            "updated_at": NOW,
            "references": ResearchProjectReferences(data=selection_id, search=job_id),
        })
        updated = updated.model_copy(update={
            "references": ResearchProjectReferences(
                data=selection_id,
                search=job_id,
                configuration=configuration_id,
                benchmark=benchmark_selection_id,
            ),
        })
        store.bind_data_selection_atomic(selection, updated, expected_revision=1)
        configuration = ResearchConfigurationRecord(
            configuration_id=configuration_id,
            project_id=project_id,
            project_revision=2,
            schema_version="synthetic-ticket60-configuration/v1",
            strategy_family="regime_aware",
            requested=effective,
            effective=effective,
            review=ResearchConfigurationReview(
                valid=True,
                requested=effective,
                effective=effective,
                dataset_interval="1mo",
                bound_dataset_identity=SOURCE_DATASET,
                bound_range_identity=SOURCE_RANGE,
                warmup_bars=0,
                active_fields=sorted(effective),
                configuration_identity=configuration_id,
            ),
            created_at=NOW,
        )
        store.save_configuration(configuration)
        benchmark_artifact, benchmark_selection = _synthetic_benchmark(
            project_id, selection, configuration_id, effective
        )
        if benchmark_selection.selection_id != benchmark_selection_id:
            raise RuntimeError("synthetic benchmark selection identity changed unexpectedly")
        store.save_benchmark_artifact(benchmark_artifact)
        store.save_benchmark_selection(benchmark_selection)
        job = _seed_search_job(project_id, job_id, symbol)
        store.save_research_search_job(job)
        _register_reviewed_exposure_inventory(
            store, project_id, job.preview.family_identity
        )
        return JSONResponse({
            "project_id": project_id,
            "search_job_id": job_id,
            "synthetic": True,
            "evidence_label": TEST_EVIDENCE_LABEL,
        }, status_code=201)

    @studio.app.get("/__ticket60/handoffs/{project_id}/{handoff_id}")
    def inspect_seeded_handoff(
        project_id: str,
        handoff_id: str,
        store: SqliteStudioRunStore = Depends(test_store_dependency),
    ):
        record = store.get_candidate_handoff(project_id, handoff_id)
        if record is None:
            return JSONResponse({"detail": "synthetic handoff not found"}, status_code=404)
        return JSONResponse(record)

    return test_store_dependency


def _seed_search_job(project_id: str, job_id: str, symbol: str = "BTCEUR") -> ResearchSearchJob:
    job = ResearchSearchJob.model_validate({
        "id": job_id,
        "status": "COMPLETED",
        "created_at": NOW,
        "updated_at": NOW,
        "started_at": NOW,
        "completed_at": NOW,
        "progress": 100,
        "phase": "complete",
        "project_id": project_id,
        "request": {"expected_revision": 2, "execution_mode": "parameter_search",
            "domains": [], "trial_budget": 3},
        "preview": {
            "valid": True, "project_revision": 2, "execution_mode": "parameter_search",
            "engine_identity": "synthetic-ticket60-engine/v1",
            "build_identity": "synthetic-ticket60-backend/v1",
            "configuration_identity": f"synthetic-ticket60-configuration:{project_id}",
            "benchmark_identity": f"synthetic-ticket60-benchmark-selection:{project_id}",
            "raw_combination_count": 3, "evaluated_trial_budget": 3,
            "generated_trial_count": 3, "project_id": project_id,
            "family_identity": f"synthetic-ticket60-family:{project_id}",
            "effective": {"symbol": symbol, "initial_cash": 250.0},
            "dataset_identity": SOURCE_DATASET, "range_identity": SOURCE_RANGE,
        },
        "identity": {
            "code": "synthetic-ticket60-code", "engine_identity": "synthetic-ticket60-engine/v1",
            "build_identity": "synthetic-ticket60-backend/v1", "project": project_id,
            "configuration": f"synthetic-ticket60-configuration:{project_id}",
            "benchmark": f"synthetic-ticket60-benchmark-selection:{project_id}",
            "dataset": SOURCE_DATASET,
            "range": SOURCE_RANGE, "family": f"synthetic-ticket60-family:{project_id}",
            "request": f"synthetic-ticket60-request:{project_id}",
            "cache_key": f"synthetic-ticket60-cache:{project_id}",
        },
        "planned_trials": 3,
        "attempted_trials": 3,
        "completed_trials": 2,
        "failed_trials": 0,
        "trials": [
            {
                "ordinal": ordinal,
                "parameters": {"grid.levels": 8 + ordinal * 2},
                "configuration_identity": f"synthetic-ticket60-candidate:{ordinal}",
                "planned_engine_configuration_identity": f"synthetic-ticket60-engine-config:{ordinal}",
                "engine_configuration_identity": f"synthetic-ticket60-engine-config:{ordinal}",
                "status": "REJECTED" if ordinal == 2 else "COMPLETED",
                "hard_gate_state": "NOT_EVALUATED" if ordinal == 2 else "PASSED",
                "ranking_eligible": ordinal != 2,
                "execution_state": "rejected" if ordinal == 2 else "executed",
                "rejection_reasons": ["Synthetic static feasibility rejected candidate 3 before execution."] if ordinal == 2 else [],
                "result_id": None if ordinal == 2 else f"synthetic-ticket60-result:{ordinal}",
                "execution_identity": None if ordinal == 2 else f"synthetic-ticket60-execution:{ordinal}",
                "artifact_digest": None if ordinal == 2 else f"synthetic-ticket60-artifact-digest:{ordinal}",
                "result_summary": {} if ordinal == 2 else {
                    "provenance": {"computed": True, "unverified_sections": []},
                    "hard_gates": {"all_passed": True},
                    "median_quarterly_return": 0.05 - ordinal * 0.005,
                    "max_drawdown": -0.05,
                    "worst_quarterly_return": 0.01,
                    "max_concurrent_effective_orders": 4,
                    "turnover": 1.0,
                },
            }
            for ordinal in range(3)
        ],
    })
    return job


test_store_dependency = _install_test_adapters()
