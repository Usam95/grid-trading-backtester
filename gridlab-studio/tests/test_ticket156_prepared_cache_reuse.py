from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import backend.gridlab_runs as gridlab_runs
from backend.research_cache import (
    BoundedResearchCache,
    estimate_market_cache_bytes,
)
from gridlab.api.facade import BacktestSpec
from gridlab.core.models import Candle
from gridlab.data.source import InMemoryDataSource
from test_ticket56_parameter_search import _inputs


def test_market_cache_estimate_uses_ticket156_measured_overhead_factor() -> None:
    assert estimate_market_cache_bytes(1_000) == 4_000


def test_prepared_hit_survives_raw_memory_eviction_without_reloading_or_recomputing(
    tmp_path: Path, monkeypatch
) -> None:
    _project, source_selection, configuration, _benchmark = _inputs()
    selection = SimpleNamespace(
        dataset=None,
        dataset_identity=source_selection.dataset_identity,
        range_identity=source_selection.range_identity,
        interval=source_selection.interval,
        symbol=source_selection.symbol,
    )
    candles = [
        Candle(
            timestamp=datetime(2024, 1, 1, tzinfo=timezone.utc)
            + timedelta(minutes=index),
            open=100.0 + index / 100.0,
            high=100.4 + index / 100.0,
            low=99.6 + index / 100.0,
            close=100.0 + index / 100.0,
            volume=10.0 + index % 17,
            index=index,
        )
        for index in range(48_000)
    ]
    snapshot = {
        "dataset_identity": selection.dataset_identity,
        "range_identity": selection.range_identity,
        "fixture": "ticket156-lru-hit-v1",
    }
    calls = {"loads": 0, "classifications": 0}

    def load(_selection, _repository_root):
        calls["loads"] += 1
        return snapshot, InMemoryDataSource(selection.symbol, list(candles))

    original_classifier = gridlab_runs.classify_regime_snapshots

    def classify(raw_candles, indicators):
        calls["classifications"] += 1
        return original_classifier(raw_candles, indicators)

    cache = BoundedResearchCache(max_entries=32, max_bytes=64 * 1024 * 1024)
    monkeypatch.setattr(gridlab_runs, "RESEARCH_CACHE", cache)
    monkeypatch.setattr(gridlab_runs, "_load_snapshot", load)
    monkeypatch.setattr(gridlab_runs, "classify_regime_snapshots", classify)
    spec = BacktestSpec.from_dict(
        {**configuration.effective, "symbol": selection.symbol}
    )

    first = gridlab_runs._prepared_market_data(selection, tmp_path, spec)
    after_first = cache.diagnostics()
    second = gridlab_runs._prepared_market_data(selection, tmp_path, spec)
    after_second = cache.diagnostics()

    assert first is second
    assert first.key == second.key
    assert first.candles == second.candles
    assert first.indicator_snapshots == second.indicator_snapshots
    assert calls == {"loads": 1, "classifications": 1}
    assert after_first["raw_entries"] == 0
    assert after_first["indicator_entries"] == 1
    assert after_first["evictions"] == 1
    assert after_second["raw_misses"] == 1
    assert after_second["archive_loads"] == 1
    assert after_second["normalization_passes"] == 1
    assert after_second["indicator_misses"] == 1
    assert after_second["indicator_hits"] == 1
    assert after_second["indicator_calculations"] == 1
    assert after_second["evictions"] == 1
    assert after_second["memory_bytes"] <= after_second["max_memory_bytes"]
    assert after_second["max_memory_bytes"] == 64 * 1024 * 1024
