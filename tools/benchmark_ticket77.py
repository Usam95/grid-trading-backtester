"""Qualification benchmark for the Ticket 77 compiled/reference boundary."""

from __future__ import annotations

import argparse
import gc
import json
import sys
import tracemalloc
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT / "gridlab" / "src"))

from gridlab.config.config import BacktestConfig  # noqa: E402
from gridlab.config.models import FillConfig  # noqa: E402
from gridlab.core.actions import EngineAction  # noqa: E402
from gridlab.core.enums import FillMode, Side  # noqa: E402
from gridlab.core.models import Candle  # noqa: E402
from gridlab.data.source import InMemoryDataSource  # noqa: E402
from gridlab.engine.engine import BacktestEngine  # noqa: E402
from gridlab.strategy.base import Strategy  # noqa: E402


class _BenchmarkStrategy(Strategy):
    """Keep a bounded resting order book active without introducing fills."""

    def on_start(self, ctx):  # type: ignore[no-untyped-def]
        return [
            EngineAction.place_limit(Side.BUY, float(level), 1.0)
            for level in range(1, 13)
        ]

    def on_bar(self, ctx):  # type: ignore[no-untyped-def]
        return []


def _data(bars: int) -> InMemoryDataSource:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return InMemoryDataSource(
        symbol="BTCUSDT",
        _candles=[
            Candle(
                timestamp=start + timedelta(minutes=index),
                open=100.0,
                high=101.0,
                low=99.0,
                close=100.0,
                volume=100.0,
                index=index,
            )
            for index in range(bars)
        ],
    )


def _run(data: InMemoryDataSource, config: BacktestConfig):
    return BacktestEngine(config).run(
        data,
        _BenchmarkStrategy(),
        execution="compiled",
    )


def benchmark(bars: int) -> dict[str, object]:
    data = _data(bars)
    config = BacktestConfig(
        initial_cash=100_000.0,
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    gc.collect()
    started = perf_counter()
    cold = _run(data, config)
    cold_wall_seconds = perf_counter() - started
    started = perf_counter()
    warm = _run(data, config)
    warm_wall_seconds = perf_counter() - started
    gc.collect()
    tracemalloc.start()
    memory_run = _run(data, config)
    warm_current_bytes, warm_peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "bars": bars,
        "cold_wall_seconds": cold_wall_seconds,
        "warm_wall_seconds": warm_wall_seconds,
        "cold_compile_seconds": cold.execution_provenance.cold_compile_seconds,
        "warm_replay_seconds": warm.execution_provenance.warm_replay_seconds,
        "memory_replay_seconds": memory_run.execution_provenance.warm_replay_seconds,
        "warm_traced_current_bytes": warm_current_bytes,
        "warm_traced_peak_bytes": warm_peak_bytes,
        "warm_traced_peak_mib": warm_peak_bytes / (1024 * 1024),
        "cold_kernel_version": cold.execution_provenance.kernel_version,
        "economic_fingerprint_stable": (
            cold.economic_fingerprint == warm.economic_fingerprint
        ),
        "timing": asdict(warm.timing),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("bars", nargs="*", type=int, default=[93_000, 525_600])
    args = parser.parse_args()
    print(json.dumps([benchmark(bars) for bars in args.bars], indent=2))


if __name__ == "__main__":
    main()
