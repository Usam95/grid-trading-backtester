"""Behavioral verification for Ticket 75 exact research reuse."""

from __future__ import annotations

import copy
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import backend.gridlab_runs as gridlab_runs
import backend.research_search_service as service_module
from backend.research_cache import (
    BoundedResearchCache,
    TrialOutcomeReference,
    freeze_raw_market,
    preprocessing_identity,
    trial_cache_identity,
    RESEARCH_CACHE,
)
from backend.research_results import build_results_catalogue
from backend.research_search import build_search_identity, build_search_plan
from backend.schemas import ResearchSearchJob
from backend.studio_runs import SqliteStudioRunStore
from gridlab.api.facade import BacktestSpec, _build_config, _build_strategy
from gridlab.core.models import Candle
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from test_ticket56_parameter_search import _inputs
from test_ticket64_research_job_lifecycle import _job


def _candle_series(count: int = 180) -> list[Candle]:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return [
        Candle(
            timestamp=start + timedelta(minutes=index),
            open=100.0 + index * 0.03,
            high=100.8 + index * 0.03,
            low=99.2 + index * 0.03,
            close=100.0 + index * 0.03,
            volume=10.0 + index,
            index=index,
        )
        for index in range(count)
    ]


def test_exact_trial_and_preprocessing_identities_change_for_each_material_input():
    base = dict(
        dataset_identity="d" * 64,
        range_identity="r" * 64,
        benchmark_identity="benchmark",
        configuration_identity="configuration",
        engine_configuration_identity="engine-configuration",
        engine_identity="engine/v1",
        build_identity="build/v1",
        evidence_schema_identity="gridlab-run-evidence/v3",
    )
    baseline = trial_cache_identity(**base)
    for field in base:
        changed = dict(base)
        value = changed[field]
        changed[field] = (value + "-changed") if isinstance(value, str) else value
        assert trial_cache_identity(**changed) != baseline, field

    prep = preprocessing_identity(
        dataset_identity="d" * 64,
        range_identity="r" * 64,
        interval="1m",
        classifier_version="classifier/v1",
        indicator_inputs={"atr_period": 14, "fast_ema_period": 8},
        range_lookback_bars=100,
        repository_root="archive-a",
    )
    assert (
        preprocessing_identity(
            dataset_identity="d" * 64,
            range_identity="r" * 64,
            interval="5m",
            classifier_version="classifier/v1",
            indicator_inputs={"atr_period": 14, "fast_ema_period": 8},
            range_lookback_bars=100,
            repository_root="archive-a",
        )
        != prep
    )
    assert (
        preprocessing_identity(
            dataset_identity="d" * 64,
            range_identity="r" * 64,
            interval="1m",
            classifier_version="classifier/v2",
            indicator_inputs={"atr_period": 14, "fast_ema_period": 8},
            range_lookback_bars=100,
            repository_root="archive-a",
        )
        != prep
    )
    assert (
        preprocessing_identity(
            dataset_identity="d" * 64,
            range_identity="r" * 64,
            interval="1m",
            classifier_version="classifier/v1",
            indicator_inputs={"atr_period": 15, "fast_ema_period": 8},
            range_lookback_bars=100,
            repository_root="archive-a",
        )
        != prep
    )


def test_cache_stores_immutable_values_and_enforces_memory_bound():
    cache = BoundedResearchCache(max_entries=3, max_bytes=1_000_000)
    candles = _candle_series(3)
    for index in range(5):
        raw = freeze_raw_market(
            f"raw-{index}",
            {"dataset_identity": "d" * 64, "nested": {"index": index}},
            candles,
            symbol="SOLEUR",
        )
        cache.put_raw(raw)
    reference = TrialOutcomeReference(
        cache_key="trial",
        source_job_id="job",
        source_trial_ordinal=0,
        result_id="result",
        artifact_id="artifact",
        artifact_digest="digest",
        artifact_byte_length=1,
        artifact_sections=("overview",),
        result_summary={"nested": {"value": 1}},
        byte_size=1,
    )
    cache.put_trial(reference)
    assert (
        cache.diagnostics()["raw_entries"] + cache.diagnostics()["trial_entries"] <= 3
    )
    assert cache.diagnostics()["memory_bytes"] <= 1_000_000
    assert cache.diagnostics()["evictions"] > 0
    with pytest.raises(TypeError):
        reference.result_summary["nested"] = {}  # type: ignore[index]
    with pytest.raises(TypeError):
        cache.get_raw("raw-4").candles[0].extra["new"] = 1  # type: ignore[index]


def test_preprocessing_is_loaded_and_classified_once_and_replays_with_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _project, selection, configuration, _benchmark = _inputs()
    selected = SimpleNamespace(
        dataset=None,
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        interval=selection.interval,
        symbol=selection.symbol,
    )
    source_candles = _candle_series()
    snapshot = {
        "dataset_identity": selection.dataset_identity,
        "range_identity": selection.range_identity,
    }
    loads = 0
    classifications = 0

    def load(_selection, _root):
        nonlocal loads
        loads += 1
        return snapshot, InMemoryDataSource(
            selection.symbol, copy.deepcopy(source_candles)
        )

    original_classifier = gridlab_runs.classify_regime_snapshots

    def classify(candles, indicators):
        nonlocal classifications
        classifications += 1
        return original_classifier(candles, indicators)

    monkeypatch.setattr(gridlab_runs, "_load_snapshot", load)
    monkeypatch.setattr(gridlab_runs, "classify_regime_snapshots", classify)
    RESEARCH_CACHE.clear()
    spec = BacktestSpec.from_dict(
        {**configuration.effective, "symbol": selection.symbol}
    )
    config = _build_config(spec)
    baseline = BacktestEngine(config).run(
        InMemoryDataSource(selection.symbol, copy.deepcopy(source_candles)),
        _build_strategy(spec),
    )
    first = gridlab_runs._prepared_market_data(selected, tmp_path, spec)
    second = gridlab_runs._prepared_market_data(selected, tmp_path, spec)
    cached_first = BacktestEngine(config).run(
        first.data_source(), _build_strategy(spec)
    )
    cached_second = BacktestEngine(config).run(
        second.data_source(), _build_strategy(spec)
    )

    assert loads == 1
    assert classifications == 1
    for result in (cached_first, cached_second):
        assert result.final_equity == baseline.final_equity
        assert result.fees_paid == baseline.fees_paid
        assert result.equity == baseline.equity
        assert result.close == baseline.close
        assert result.rejections == baseline.rejections
    assert first.candles is second.candles
    assert first.candles[0].extra["regime_classifier_version"]
    with pytest.raises(TypeError):
        first.candles[0].extra["regime_state"] = "TREND_UP"  # type: ignore[index]


def test_overlapping_search_trials_reuse_verified_artifact_without_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    RESEARCH_CACHE.clear()
    database, seeded = _job(tmp_path, statuses=["PENDING", "PENDING"])
    project, selection, configuration, benchmark = _inputs()
    first = seeded.model_copy(
        update={"id": "ticket75-first", "result_storage": "artifacts"}
    )
    request = seeded.request.model_copy(update={"trial_budget": 3})
    preview, trials = build_search_plan(
        project, selection, configuration, benchmark, request
    )
    second = ResearchSearchJob(
        id="ticket75-second",
        status="QUEUED",
        created_at=seeded.created_at,
        updated_at=seeded.updated_at,
        progress=0,
        phase="QUEUED",
        project_id=project.id,
        request=request,
        preview=preview,
        identity=build_search_identity(preview, request),
        trials=trials,
        result_storage="artifacts",
        planned_trials=len(trials),
    )
    with SqliteStudioRunStore(database) as store:
        store.save_research_search_job(first, allow_legacy_embedded=False)
        store.save_research_search_job(second, allow_legacy_embedded=False)

    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )
    monkeypatch.setattr(
        service_module,
        "DatasetAnalysisService",
        lambda _root: SimpleNamespace(datasets=lambda: {}),
    )
    monkeypatch.setattr(
        service_module,
        "read_synchronized_production_archive",
        lambda _root: {},
    )
    calls: list[int] = []
    expected_by_level = {
        int(
            trial.parameters["grid.levels"]
        ): trial.planned_engine_configuration_identity
        for trial in trials
    }

    def executor(request, _browser, _panel, _root, _defaults):
        levels = request.spec.grid.model_dump(exclude_none=True).get("levels")
        calls.append(int(levels))
        return SimpleNamespace(
            submitted_configuration=SimpleNamespace(
                effective_identity=expected_by_level[int(levels)]
            ),
            model_dump=lambda **_kwargs: {
                "schema_version": "gridlab-run-evidence/v3",
                "provenance": {"computed": True},
                "engine": {"metrics": {"total_return": "0.1", "max_drawdown": "0.0"}},
                "economic_marker": int(levels),
            },
        )

    service_module.execute_research_search_job(
        first.id, database, tmp_path, trial_executor=executor
    )
    service_module.execute_research_search_job(
        second.id, database, tmp_path, trial_executor=executor
    )
    with SqliteStudioRunStore(database) as store:
        first_done = store.get_research_search_job_status(first.id)
        second_done = store.get_research_search_job_status(second.id)
        project_record = store.get_project(project.id)
        if project_record is None:
            store.save_project(project)
        catalogue = build_results_catalogue(project.id, store)

    assert first_done is not None and first_done.status == "COMPLETED"
    assert second_done is not None and second_done.status == "COMPLETED"
    assert len(calls) == 3
    assert [trial.execution_state for trial in second_done.trials] == [
        "reused",
        "reused",
        "executed",
    ]
    assert second_done.reused_trials == 2
    assert second_done.executed_trials == 1
    assert second_done.trials[0].reused_from_job_id == first.id
    assert second_done.trials[0].artifact_id == first_done.trials[0].artifact_id
    diagnostics = RESEARCH_CACHE.diagnostics()
    assert diagnostics["engine_executions"] == 3
    assert diagnostics["trial_hits"] == 2
    assert diagnostics["trial_misses"] == 3
    item = next(item for item in catalogue.items if item.job_id == second.id)
    assert item.search_summary is not None
    assert item.search_summary.reused_trials == 2
    assert item.candidates[0].execution_state == "reused"


def test_cache_timing_and_memory_high_water_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _project, selection, configuration, _benchmark = _inputs()
    selected = SimpleNamespace(
        dataset=None,
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        interval=selection.interval,
        symbol=selection.symbol,
    )
    candles = _candle_series(220)
    monkeypatch.setattr(
        gridlab_runs,
        "_load_snapshot",
        lambda _selection, _root: (
            {"dataset_identity": selection.dataset_identity},
            InMemoryDataSource(selection.symbol, copy.deepcopy(candles)),
        ),
    )
    RESEARCH_CACHE.clear()
    spec = BacktestSpec.from_dict(
        {**configuration.effective, "symbol": selection.symbol}
    )
    tracemalloc.start()
    cold_start = time.perf_counter()
    gridlab_runs._prepared_market_data(selected, tmp_path, spec)
    cold = time.perf_counter() - cold_start
    warm_start = time.perf_counter()
    gridlab_runs._prepared_market_data(selected, tmp_path, spec)
    warm = time.perf_counter() - warm_start
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    diagnostics = RESEARCH_CACHE.diagnostics()
    print(
        "TICKET75_TIMING "
        f"cold={cold:.6f}s warm={warm:.6f}s peak={peak} "
        f"cache_memory={diagnostics['memory_bytes']}"
    )
    assert diagnostics["memory_bytes"] <= diagnostics["max_memory_bytes"]
    assert diagnostics["archive_loads"] == 1
    assert diagnostics["normalization_passes"] == 1
    assert diagnostics["indicator_calculations"] == 1
    assert diagnostics["indicator_hits"] >= 1
