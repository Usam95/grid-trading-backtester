from __future__ import annotations

import copy
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import backend.gridlab_runs as gridlab_runs
from backend.research_cache import RESEARCH_CACHE, preprocessing_identity
from gridlab.api.facade import BacktestSpec, _build_config, _build_strategy
from gridlab.core.models import Candle
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from gridlab.config import RegimeAdaptationConfig
from gridlab.indicators.regime import REGIME_CLASSIFIER_VERSION
from test_ticket56_parameter_search import _inputs


def test_prepared_regime_extrema_match_slice_oracle_and_economic_identity(
    tmp_path: Path, monkeypatch
):
    _project, _search_selection, configuration, _benchmark = _inputs()
    selection = SimpleNamespace(
        dataset=SimpleNamespace(
            model_dump=lambda **kwargs: {
                "symbol": "BTCUSDT",
                "interval": "1m",
            }
        ),
        dataset_identity="ticket155-dataset-v1",
        range_identity="ticket155-range-v1",
        interval="1m",
        symbol="BTCUSDT",
    )
    spec = BacktestSpec.from_dict(
        {**configuration.effective, "symbol": selection.symbol}
    )
    candles = [
        Candle(
            timestamp=datetime(2024, 1, 1, tzinfo=timezone.utc)
            + timedelta(minutes=index),
            open=100.0 + ((index * 37) % 211) / 100.0,
            high=100.4 + ((index * 37) % 211) / 100.0,
            low=99.6 + ((index * 37) % 211) / 100.0,
            close=100.0 + ((index * 37) % 211) / 100.0,
            volume=10.0 + index % 17,
            index=index,
        )
        for index in range(256)
    ]
    snapshot = {"fixture": "ticket155-synthetic-v1"}

    def load_synthetic_snapshot(_selection, _repository_root):
        return snapshot, InMemoryDataSource(selection.symbol, copy.deepcopy(candles))

    monkeypatch.setattr(gridlab_runs, "_load_snapshot", load_synthetic_snapshot)
    RESEARCH_CACHE.clear()
    try:
        prepared = gridlab_runs._prepared_market_data(selection, tmp_path, spec)
        lookback = max(1, int(spec.grid["regime"]["range_lookback_bars"]))
        closes: list[float] = []
        legacy_candles = []
        for candle, raw in zip(prepared.candles, candles):
            closes.append(float(raw.close))
            window = closes[-lookback:]
            roll_low = min(window)
            roll_high = max(window)
            assert candle.extra["roll_low"] == roll_low
            assert candle.extra["roll_high"] == roll_high
            extra = dict(candle.extra)
            extra.update({"roll_low": roll_low, "roll_high": roll_high})
            legacy_candles.append(replace(candle, extra=MappingProxyType(extra)))

        legacy_prepared = replace(prepared, candles=tuple(legacy_candles))
        regime = RegimeAdaptationConfig(**spec.grid["regime"])
        config = _build_config(spec)
        expected_strategy = _build_strategy(spec)
        actual_strategy = _build_strategy(spec)
        expected = BacktestEngine(config).run(
            legacy_prepared.data_source(), expected_strategy
        )
        actual = BacktestEngine(config).run(prepared.data_source(), actual_strategy)

        assert prepared.key == legacy_prepared.key
        assert prepared.key == preprocessing_identity(
            dataset_identity=selection.dataset_identity,
            range_identity=selection.range_identity,
            interval=selection.interval,
            classifier_version=REGIME_CLASSIFIER_VERSION,
            indicator_inputs=asdict(regime.indicators),
            range_lookback_bars=regime.range_lookback_bars,
            repository_root=str(tmp_path.resolve()),
        )
        assert actual.economic_fingerprint == expected.economic_fingerprint
        assert actual_strategy.epochs == expected_strategy.epochs
        assert actual_strategy.exact_order_decision_trace == (
            expected_strategy.exact_order_decision_trace
        )
    finally:
        RESEARCH_CACHE.clear()
