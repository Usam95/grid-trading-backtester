"""Run a deterministic 1,000-configuration XRPEUR production replay sweep.

This is a research helper, not a live-trading command.  It deliberately runs
the canonical Grid Lab engine against the exact one-year 1-minute archive
range used by the preceding XRPEUR comparison and emits a compact JSON report.
"""

from __future__ import annotations

import argparse
import gc
import json
import multiprocessing as mp
import random
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_ROOT = ROOT / "gridlab-studio" / ".studio" / "production-archive"
sys.path[:0] = [str(ROOT / "gridlab-studio"), str(ROOT / "gridlab" / "src")]

from backend.gridlab_runs import (  # noqa: E402
    _canonical_identity,
    _effective_grid_config,
    _load_snapshot,
    _projection_accounting_for_gridlab,
    _build_config,
    _build_strategy,
    build_gridlab_studio_configuration,
    resolve_gridlab_dataset_selection,
    resolve_gridlab_submission_selection,
)
from backend.research_search_parallel import (  # noqa: E402
    BoundedProcessPool,
    SearchWorkerTask,
    WorkerResult,
    _canonical_context,
)
from backend.schemas import GridLabRunRequest, ResearchSearchTrial  # noqa: E402
from gridlab.api.facade import BacktestSpec  # noqa: E402
from gridlab.engine.engine import BacktestEngine  # noqa: E402
from gridlab.core.models import Candle  # noqa: E402
from gridlab.config.regime import RegimeIndicatorConfig  # noqa: E402
from gridlab.data.derived_interval import (  # noqa: E402
    classify_interval_evidence,
    derived_interval_identity,
    resample_ohlcv_candles,
)
from gridlab.indicators.regime import classify_regime_snapshots  # noqa: E402
from gridlab.results.metrics import compute_metrics  # noqa: E402


START = datetime(2025, 7, 29, tzinfo=timezone.utc)
END = datetime(2026, 7, 29, tzinfo=timezone.utc)
INITIAL_CASH = 250.0
RESAMPLE_FACTOR = 1


INDICATOR_PROFILES: list[tuple[str, dict[str, Any]]] = [
    (
        "I1",
        dict(
            fast_ema_period=40,
            slow_ema_period=80,
            ema_slope_lookback=8,
            rsi_trend_up_threshold=60,
            rsi_trend_down_threshold=40,
            adx_period=14,
            adx_trend_enter_threshold=25,
            adx_trend_exit_threshold=20,
            atr_period=14,
            volatility_window=96,
            high_volatility_enter_percentile=0.80,
            high_volatility_exit_percentile=0.65,
            high_volatility_atr_pct_threshold=0.010,
        ),
    ),
    (
        "I2",
        dict(
            fast_ema_period=20,
            slow_ema_period=50,
            ema_slope_lookback=5,
            rsi_trend_up_threshold=55,
            rsi_trend_down_threshold=45,
            adx_period=14,
            adx_trend_enter_threshold=20,
            adx_trend_exit_threshold=15,
            atr_period=14,
            volatility_window=48,
            high_volatility_enter_percentile=0.75,
            high_volatility_exit_percentile=0.55,
            high_volatility_atr_pct_threshold=0.008,
        ),
    ),
    (
        "I3",
        dict(
            fast_ema_period=30,
            slow_ema_period=70,
            ema_slope_lookback=8,
            rsi_trend_up_threshold=60,
            rsi_trend_down_threshold=40,
            adx_period=14,
            adx_trend_enter_threshold=25,
            adx_trend_exit_threshold=20,
            atr_period=14,
            volatility_window=72,
            high_volatility_enter_percentile=0.80,
            high_volatility_exit_percentile=0.60,
            high_volatility_atr_pct_threshold=0.009,
        ),
    ),
    (
        "I4",
        dict(
            fast_ema_period=50,
            slow_ema_period=100,
            ema_slope_lookback=12,
            rsi_trend_up_threshold=65,
            rsi_trend_down_threshold=35,
            adx_period=20,
            adx_trend_enter_threshold=30,
            adx_trend_exit_threshold=25,
            atr_period=20,
            volatility_window=144,
            high_volatility_enter_percentile=0.85,
            high_volatility_exit_percentile=0.70,
            high_volatility_atr_pct_threshold=0.012,
        ),
    ),
    (
        "I5",
        dict(
            fast_ema_period=25,
            slow_ema_period=60,
            ema_slope_lookback=5,
            rsi_trend_up_threshold=58,
            rsi_trend_down_threshold=42,
            adx_period=10,
            adx_trend_enter_threshold=22,
            adx_trend_exit_threshold=18,
            atr_period=10,
            volatility_window=64,
            high_volatility_enter_percentile=0.80,
            high_volatility_exit_percentile=0.60,
            high_volatility_atr_pct_threshold=0.009,
        ),
    ),
    (
        "I6",
        dict(
            fast_ema_period=35,
            slow_ema_period=90,
            ema_slope_lookback=10,
            rsi_trend_up_threshold=62,
            rsi_trend_down_threshold=38,
            adx_period=16,
            adx_trend_enter_threshold=28,
            adx_trend_exit_threshold=22,
            atr_period=16,
            volatility_window=96,
            high_volatility_enter_percentile=0.82,
            high_volatility_exit_percentile=0.65,
            high_volatility_atr_pct_threshold=0.011,
        ),
    ),
    (
        "I7",
        dict(
            fast_ema_period=45,
            slow_ema_period=120,
            ema_slope_lookback=12,
            rsi_trend_up_threshold=60,
            rsi_trend_down_threshold=40,
            adx_period=20,
            adx_trend_enter_threshold=30,
            adx_trend_exit_threshold=20,
            atr_period=20,
            volatility_window=144,
            high_volatility_enter_percentile=0.85,
            high_volatility_exit_percentile=0.65,
            high_volatility_atr_pct_threshold=0.012,
        ),
    ),
    (
        "I8",
        dict(
            fast_ema_period=18,
            slow_ema_period=42,
            ema_slope_lookback=5,
            rsi_trend_up_threshold=55,
            rsi_trend_down_threshold=45,
            adx_period=14,
            adx_trend_enter_threshold=20,
            adx_trend_exit_threshold=15,
            atr_period=14,
            volatility_window=48,
            high_volatility_enter_percentile=0.75,
            high_volatility_exit_percentile=0.55,
            high_volatility_atr_pct_threshold=0.008,
        ),
    ),
    (
        "I9",
        dict(
            fast_ema_period=40,
            slow_ema_period=100,
            ema_slope_lookback=8,
            rsi_trend_up_threshold=65,
            rsi_trend_down_threshold=35,
            adx_period=14,
            adx_trend_enter_threshold=28,
            adx_trend_exit_threshold=18,
            atr_period=14,
            volatility_window=120,
            high_volatility_enter_percentile=0.80,
            high_volatility_exit_percentile=0.60,
            high_volatility_atr_pct_threshold=0.010,
        ),
    ),
    (
        "I10",
        dict(
            fast_ema_period=30,
            slow_ema_period=80,
            ema_slope_lookback=8,
            rsi_trend_up_threshold=58,
            rsi_trend_down_threshold=42,
            adx_period=18,
            adx_trend_enter_threshold=26,
            adx_trend_exit_threshold=20,
            atr_period=18,
            volatility_window=80,
            high_volatility_enter_percentile=0.78,
            high_volatility_exit_percentile=0.62,
            high_volatility_atr_pct_threshold=0.010,
        ),
    ),
]

ACTION_POLICIES: dict[str, dict[str, list[str]]] = {
    "A1": {
        "range_normal_allowed_actions": ["hold", "exposure_increasing_buy"],
        "range_high_volatility_allowed_actions": ["hold"],
        "trend_up_allowed_actions": [
            "hold",
            "exposure_increasing_buy",
            "reduce_only_sell",
        ],
        "trend_down_allowed_actions": ["hold", "reduce_only_sell"],
        "uncertain_allowed_actions": ["hold"],
    },
    "A2": {
        "range_normal_allowed_actions": [
            "hold",
            "exposure_increasing_buy",
            "reduce_only_sell",
        ],
        "range_high_volatility_allowed_actions": ["hold", "reduce_only_sell"],
        "trend_up_allowed_actions": [
            "hold",
            "exposure_increasing_buy",
            "reduce_only_sell",
        ],
        "trend_down_allowed_actions": ["hold", "reduce_only_sell"],
        "uncertain_allowed_actions": ["hold"],
    },
    "A3": {
        "range_normal_allowed_actions": ["hold"],
        "range_high_volatility_allowed_actions": ["hold"],
        "trend_up_allowed_actions": ["hold", "exposure_increasing_buy"],
        "trend_down_allowed_actions": ["hold", "reduce_only_sell"],
        "uncertain_allowed_actions": ["hold"],
    },
}

GATE_PROFILES = {
    "G1": dict(
        minimum_epoch_age_bars=2,
        cooldown_bars=1,
        minimum_center_shift_atr=0.15,
        minimum_range_width_change_fraction=0.15,
    ),
    "G2": dict(
        minimum_epoch_age_bars=3,
        cooldown_bars=2,
        minimum_center_shift_atr=0.20,
        minimum_range_width_change_fraction=0.20,
    ),
    "G3": dict(
        minimum_epoch_age_bars=5,
        cooldown_bars=4,
        minimum_center_shift_atr=0.30,
        minimum_range_width_change_fraction=0.25,
    ),
    "G4": dict(
        minimum_epoch_age_bars=10,
        cooldown_bars=8,
        minimum_center_shift_atr=0.40,
        minimum_range_width_change_fraction=0.30,
    ),
}


class CompactDataSource:
    """Mutable-candle view used only to avoid retaining one prepared array per trial."""

    def __init__(
        self,
        candles: list[Candle],
        snapshots: tuple[Any, ...],
        *,
        interval_seconds: int,
    ) -> None:
        self.symbol = "XRPEUR"
        self._candles = candles
        self._interval_seconds = interval_seconds
        self.prepared_data = SimpleNamespace(indicator_snapshots=snapshots)

    def candles(self):
        return iter(self._candles)

    def as_list(self):
        return self._candles

    def __len__(self):
        return len(self._candles)

    def median_interval_seconds(self) -> float:
        return float(self._interval_seconds)


_COMPACT_CONTEXT: dict[str, Any] = {}


def _compact_context(
    request: GridLabRunRequest, root: Path, *, resample_factor: int
) -> dict[str, Any]:
    """Load the production candles once per worker and cache snapshots by profile."""
    global _COMPACT_CONTEXT
    if _COMPACT_CONTEXT:
        return _COMPACT_CONTEXT
    browser, panel = _canonical_context(str(root))
    selection = resolve_gridlab_submission_selection(request, browser, panel)
    _snapshot, loaded = _load_snapshot(selection, root)
    source_candles = loaded.as_list()
    candles = [
        Candle(
            timestamp=c.timestamp,
            open=float(c.open),
            high=float(c.high),
            low=float(c.low),
            close=float(c.close),
            volume=float(c.volume),
            index=int(getattr(c, "index", i)),
            extra={},
        )
        for i, c in enumerate(source_candles)
    ]
    if resample_factor > 1:
        candles = resample_ohlcv_candles(
            candles,
            source_interval="1m",
            target_interval=f"{resample_factor}m",
            requested_start=request.start,
            requested_end=request.end,
        )
    _COMPACT_CONTEXT = {
        "browser": browser,
        "panel": panel,
        "selection": selection,
        "candles": candles,
        "snapshots": {},
    }
    return _COMPACT_CONTEXT


def _prepare_compact_candles(
    candles: list[Candle], snapshots: tuple[Any, ...], config: dict[str, Any]
) -> None:
    """Refresh only the small runtime indicator view needed by this trial."""
    lookback = int(config["range_lookback_bars"])
    lows: deque[tuple[int, float]] = deque()
    highs: deque[tuple[int, float]] = deque()
    closes = [float(c.close) for c in candles]
    rolling = config["range_policy"] == "rolling"
    for i, (candle, snapshot) in enumerate(zip(candles, snapshots)):
        if rolling:
            low_value = closes[i]
            high_value = closes[i]
            while lows and lows[-1][1] >= low_value:
                lows.pop()
            while highs and highs[-1][1] <= high_value:
                highs.pop()
            lows.append((i, low_value))
            highs.append((i, high_value))
            while lows and lows[0][0] <= i - lookback:
                lows.popleft()
            while highs and highs[0][0] <= i - lookback:
                highs.popleft()
            roll_low = lows[0][1]
            roll_high = highs[0][1]
        else:
            roll_low = closes[i]
            roll_high = closes[i]
        candle.extra.clear()
        candle.extra.update(
            {
                "regime_state": snapshot.state,
                "regime_reason": snapshot.reason,
                "regime_warmup": snapshot.warmup,
                "regime_missing_values": snapshot.missing_values,
                "regime_classifier_version": snapshot.classifier_version,
                "atr": float(snapshot.atr or 0.0),
                "center": float(snapshot.fast_ema or candle.close),
                "trend_ema": float(snapshot.fast_ema or candle.close),
                "adx": float(snapshot.adx or 0.0),
                "rsi": float(snapshot.rsi or 0.0),
                "roll_low": float(roll_low),
                "roll_high": float(roll_high),
                "history_bars": 0,
            }
        )


def _base_space() -> list[dict[str, Any]]:
    """Create legal effective combinations, keeping inert fields normalized."""
    space: list[dict[str, Any]] = []
    choice_rng = random.Random(314159)
    for levels in (8, 10, 12, 16, 20):
        for sizing in (25, 50, 75, 100):
            for spacing in ("arithmetic", "geometric", "atr"):
                for range_policy in ("rolling", "atr"):
                    for direction in ("neutral", "long"):
                        for action_id in ACTION_POLICIES:
                            for gate_id, gate in GATE_PROFILES.items():
                                # Only active range fields vary; backend identity
                                # intentionally ignores the other field.
                                if range_policy == "rolling":
                                    range_params = {
                                        "range_lookback_bars": choice_rng.choice(
                                            (60, 80, 100, 140, 200)
                                        ),
                                        "range_atr_multiplier": 2.0,
                                    }
                                else:
                                    range_params = {
                                        "range_lookback_bars": 100,
                                        "range_atr_multiplier": choice_rng.choice(
                                            (1.25, 1.5, 2.0, 2.5)
                                        ),
                                    }
                                range_params["spacing_atr_multiplier"] = (
                                    choice_rng.choice((0.75, 1.0, 1.25, 1.5, 2.0))
                                    if spacing == "atr"
                                    else 1.0
                                )
                                space.append(
                                    {
                                        "levels": levels,
                                        "sizing_value": sizing,
                                        "spacing": spacing,
                                        "range_policy": range_policy,
                                        "direction": direction,
                                        "action_id": action_id,
                                        "gate_id": gate_id,
                                        "persistence_bars": (3, 5, 7, 10, 14)[
                                            len(space) % 5
                                        ],
                                        **range_params,
                                    }
                                )
    return space


def make_configs() -> list[dict[str, Any]]:
    """Return exactly 100 distinct configurations per indicator profile."""
    # Use a broad deterministic random sample, not a prefix of the Cartesian
    # product; the full space is intentionally much larger than 1,000.
    full = _base_space()
    configs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for profile_index, (indicator_id, indicators) in enumerate(INDICATOR_PROFILES):
        rng = random.Random(20260920 + profile_index)
        picks = rng.sample(full, 100)
        for local_index, choice in enumerate(picks):
            item = {
                "ordinal": len(configs),
                "profile": indicator_id,
                "local_index": local_index,
                "indicators": indicators,
                **choice,
            }
            key = json.dumps(item, sort_keys=True, separators=(",", ":"))
            if key in seen:
                raise AssertionError("configuration sampling produced a duplicate")
            seen.add(key)
            configs.append(item)
    assert len(configs) == 1000
    return configs


def request_dict(
    config: dict[str, Any],
    dataset_identity: str,
    range_identity: str,
    *,
    source_dataset_identity: str | None = None,
    source_range_identity: str | None = None,
) -> dict[str, Any]:
    factor = max(1, RESAMPLE_FACTOR)
    indicators = dict(config["indicators"])
    # Preserve the prior sweep's indicator convention: RSI period equals ATR
    # period for each indicator profile.
    indicators["rsi_period"] = indicators["atr_period"]
    if factor > 1:
        for key in (
            "fast_ema_period",
            "slow_ema_period",
            "ema_slope_lookback",
            "rsi_period",
            "adx_period",
            "atr_period",
            "volatility_window",
        ):
            indicators[key] = max(
                2 if key != "ema_slope_lookback" else 1, round(indicators[key] / factor)
            )
    indicators["schema_version"] = "regime-indicators/v2"
    regime = {
        "schema_version": "regime-adaptation-config/v2",
        "range_policy": config["range_policy"],
        "range_lookback_bars": max(1, round(config["range_lookback_bars"] / factor)),
        "range_atr_multiplier": config["range_atr_multiplier"],
        "spacing_atr_multiplier": config["spacing_atr_multiplier"],
        "indicators": indicators,
        "gates": {
            "schema_version": "regime-gates/v3",
            "persistence_bars": max(1, round(config["persistence_bars"] / factor)),
            **{
                key: max(
                    0 if key in {"minimum_epoch_age_bars", "cooldown_bars"} else 1,
                    round(value / factor),
                )
                if key in {"minimum_epoch_age_bars", "cooldown_bars"}
                else value
                for key, value in GATE_PROFILES[config["gate_id"]].items()
            },
        },
        "action_policy": {
            "schema_version": "regime-action-policy/v1",
            **ACTION_POLICIES[config["action_id"]],
        },
    }
    request = {
        "dataset_identity": dataset_identity,
        "range_identity": range_identity,
        "start": START.isoformat(),
        "end": END.isoformat(),
        "strict_replay": True,
        "spec": {
            "initial_cash": INITIAL_CASH,
            "grid": {
                "levels": config["levels"],
                "lower": 92.0,
                "upper": 108.0,
                "spacing": config["spacing"],
                "direction": config["direction"],
                "adaptation_mode": "regime_aware",
                "regime": regime,
            },
            "sizing": {
                "mode": "fixed_quote",
                "value": config["sizing_value"],
                "martingale_factor": 1.0,
                "max_martingale_steps": 0,
            },
            "fees": {"maker": 0.001, "taker": 0.001},
            "slippage": {"spread_frac": 0.0, "impact_frac": 0.0002},
            "exchange_rules": {
                "enabled": True,
                "tick_size": 0.0001,
                "step_size": 0.0001,
                "min_qty": 0.0001,
                "min_notional": 5.0,
            },
        },
    }
    if factor > 1:
        if not source_dataset_identity or not source_range_identity:
            raise ValueError("resampled requests require their source identities")
        request["_source_dataset_identity"] = source_dataset_identity
        request["_source_range_identity"] = source_range_identity
        request["_resample_factor"] = factor
    return request


def _series_identities(selection: Any, repository_root: Path) -> tuple[str, str]:
    """Return native archive identities or content-bound derived identities."""
    if RESAMPLE_FACTOR == 1:
        return selection.dataset_identity, selection.range_identity
    _snapshot, loaded = _load_snapshot(selection, repository_root)
    source_candles = [
        Candle(
            timestamp=candle.timestamp,
            open=float(candle.open),
            high=float(candle.high),
            low=float(candle.low),
            close=float(candle.close),
            volume=float(candle.volume),
            index=int(getattr(candle, "index", index)),
            extra={},
        )
        for index, candle in enumerate(loaded.as_list())
    ]
    target_interval = f"{RESAMPLE_FACTOR}m"
    derived_candles = resample_ohlcv_candles(
        source_candles,
        source_interval="1m",
        target_interval=target_interval,
        requested_start=START,
        requested_end=END,
    )
    identity = derived_interval_identity(
        source_dataset_identity=selection.dataset_identity,
        source_range_identity=selection.range_identity,
        source_interval="1m",
        target_interval=target_interval,
        algorithm="ohlcv_utc_bucket_aggregation",
        algorithm_version="v1",
        aggregation_boundary="utc_epoch_aligned",
        aggregation_timezone="UTC",
        requested_start=START,
        requested_end=END,
        candles=derived_candles,
    )
    return identity.dataset_identity, identity.range_identity


def _max_drawdown(equity: list[float]) -> float:
    peak = float("-inf")
    worst = 0.0
    for value in equity:
        peak = max(peak, float(value))
        if peak > 0:
            worst = min(worst, float(value) / peak - 1.0)
    return worst


def direct_worker(
    task: SearchWorkerTask, cancel_event: Any, progress: Callable[[int, int], None]
) -> WorkerResult:
    """Replay one config and return metrics without serializing full evidence."""
    started = time.perf_counter()
    try:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("cancelled")
        request_payload = dict(task.request)
        source_dataset_identity = request_payload.pop(
            "_source_dataset_identity", task.dataset_identity
        )
        source_range_identity = request_payload.pop(
            "_source_range_identity", task.range_identity
        )
        resample_factor = int(request_payload.pop("_resample_factor", 1))
        request = GridLabRunRequest.model_validate(request_payload)
        source_request = request.model_copy(
            update={
                "dataset_identity": source_dataset_identity,
                "range_identity": source_range_identity,
            }
        )
        context = _compact_context(
            source_request,
            Path(task.repository_root),
            resample_factor=resample_factor,
        )
        selection = context["selection"]
        effective = _effective_grid_config(
            request, build_gridlab_studio_configuration()
        )
        run_spec = BacktestSpec.from_dict({**effective, "symbol": "XRPEUR"})
        config = _build_config(run_spec)
        strategy = _build_strategy(run_spec)
        indicator_key = json.dumps(
            run_spec.grid["regime"]["indicators"], sort_keys=True, separators=(",", ":")
        )
        snapshots = context["snapshots"].get(indicator_key)
        if snapshots is None:
            indicator_config = RegimeIndicatorConfig(
                **run_spec.grid["regime"]["indicators"]
            )
            snapshots = tuple(
                classify_regime_snapshots(context["candles"], indicator_config)
            )
            context["snapshots"][indicator_key] = snapshots
        _prepare_compact_candles(
            context["candles"],
            snapshots,
            {
                "range_policy": run_spec.grid["regime"]["range_policy"],
                "range_lookback_bars": run_spec.grid["regime"]["range_lookback_bars"],
            },
        )
        data = CompactDataSource(
            context["candles"], snapshots, interval_seconds=60 * resample_factor
        )
        dataset = (
            selection.dataset.model_dump(exclude_none=True) if selection.dataset else {}
        )
        submitted = request.model_dump(exclude_none=True)
        accounting, _ = _projection_accounting_for_gridlab(
            dataset=dataset,
            snapshot={},
            config=config,
            request_identity=_canonical_identity("gridlab-submitted/v1", submitted),
            dataset_identity=task.dataset_identity,
        )
        progress(0, len(data.as_list()))
        result = BacktestEngine(config).run(
            data, strategy, accounting=accounting, execution=run_spec.execution
        )
        metrics = compute_metrics(result)
        summary = {
            "total_return": float(metrics.get("total_return") or 0.0),
            "final_equity": float(result.final_equity),
            "max_drawdown": float(
                metrics.get("max_drawdown")
                if metrics.get("max_drawdown") is not None
                else _max_drawdown(result.equity)
            ),
            "n_trades": int(metrics.get("n_trades") or len(result.closed_trades)),
            "fees_paid": float(result.fees_paid),
            "realized_pnl": float(result.realized_pnl),
            "profit_factor": (
                float(metrics["profit_factor"])
                if metrics.get("profit_factor") is not None
                else None
            ),
            "win_rate": (
                float(metrics["win_rate"])
                if metrics.get("win_rate") is not None
                else None
            ),
            "bars": int(result.bars),
            "liquidated": bool(result.liquidated),
        }
        elapsed = time.perf_counter() - started
        progress(len(data.as_list()), len(data.as_list()))
        del data, strategy, config, run_spec, accounting
        gc.collect()
        return WorkerResult(
            job_id=task.job_id,
            ordinal=task.ordinal,
            worker_id="",
            status="COMPLETED",
            result_summary=summary,
            elapsed_seconds=elapsed,
        )
    except Exception as exc:
        return WorkerResult(
            job_id=task.job_id,
            ordinal=task.ordinal,
            worker_id="",
            status="FAILED",
            error=f"{type(exc).__name__}: {exc}",
            elapsed_seconds=time.perf_counter() - started,
        )


def main() -> int:
    global END, RESAMPLE_FACTOR, START
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "analysis-reports" / "artifacts" / "xrpeur-1000-sweep.json",
    )
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--resample-factor", type=int, default=1)
    parser.add_argument("--start-date", default=START.date().isoformat())
    parser.add_argument("--end-date", default=END.date().isoformat())
    args = parser.parse_args()

    if (
        args.limit != 1000
        or args.start < 0
        or args.count < 1
        or args.start + args.count > 1000
    ):
        raise SystemExit(
            "the sweep is fixed to one deterministic 1,000-trial catalogue; start/count must select a non-empty subset"
        )
    if args.resample_factor not in (1, 5):
        raise SystemExit(
            "resample-factor must be 1 (native) or 5 (5-minute aggregation from the native 1-minute rows)"
        )
    RESAMPLE_FACTOR = args.resample_factor
    START = datetime.fromisoformat(f"{args.start_date}T00:00:00+00:00")
    END = datetime.fromisoformat(f"{args.end_date}T00:00:00+00:00")
    if END <= START:
        raise SystemExit("end-date must be after start-date")
    archive_root = ARCHIVE_ROOT.resolve()
    browser, panel = _canonical_context(str(archive_root))
    selection = resolve_gridlab_dataset_selection(
        browser, panel, "XRPEUR", START, END, strict_replay=True
    )
    dataset_identity, range_identity = _series_identities(selection, archive_root)
    configs = make_configs()
    tasks: list[SearchWorkerTask] = []
    staging = archive_root / ".research-sweep-staging"
    selected_configs = configs[args.start : args.start + args.count]
    for config in selected_configs:
        request = request_dict(
            config,
            dataset_identity,
            range_identity,
            source_dataset_identity=selection.dataset_identity,
            source_range_identity=selection.range_identity,
        )
        trial = ResearchSearchTrial(
            ordinal=config["ordinal"],
            parameters={k: v for k, v in config.items() if k not in {"indicators"}},
            configuration_identity=f"xrpeur-sweep-{config['ordinal']:04d}",
            status="PENDING",
        )
        tasks.append(
            SearchWorkerTask(
                job_id="xrpeur-1000-sweep",
                ordinal=config["ordinal"],
                project_id="local-research",
                family_identity="xrpeur-1000-sweep",
                dataset_identity=dataset_identity,
                range_identity=range_identity,
                benchmark_identity=None,
                engine_identity="canonical-gridlab-engine",
                build_identity="local-research-build",
                request=request,
                trial=trial.model_dump(mode="json"),
                repository_root=str(archive_root),
                staging_root=str(staging),
                build_provenance=None,
            )
        )

    started = time.perf_counter()
    results: dict[int, WorkerResult] = {}
    last_report = 0.0

    def on_result(result: WorkerResult, snapshot: Any) -> None:
        nonlocal last_report
        results[result.ordinal] = result
        now = time.perf_counter()
        if now - last_report >= 5.0 or len(results) == len(tasks):
            last_report = now
            print(
                f"completed={len(results)}/1000 active={snapshot.active_workers} elapsed={now - started:.1f}s",
                flush=True,
            )

    if args.workers == 1:
        # The managed Windows desktop may deny multiprocessing queue handles;
        # this serial path remains canonical and is also useful for chunked
        # external parallelism (one independent process per chunk).
        serial_results: list[WorkerResult] = []
        for task in tasks:
            serial_result = direct_worker(task, None, lambda _done, _total: None)
            serial_results.append(serial_result)
            on_result(serial_result, type("Snapshot", (), {"active_workers": 1})())
        report_results = tuple(serial_results)
    else:
        pool = BoundedProcessPool(args.workers, worker_fn=direct_worker, max_retries=0)
        report_results = pool.run(tasks, on_result=on_result).results
    elapsed = time.perf_counter() - started
    rows: list[dict[str, Any]] = []
    for config, result in zip(selected_configs, report_results):
        row = dict(config)
        row.pop("indicators", None)
        row["status"] = result.status
        row["error"] = result.error
        row.update(result.result_summary or {})
        rows.append(row)
    completed = [row for row in rows if row["status"] == "COMPLETED"]
    ranked = sorted(
        completed,
        key=lambda row: (
            row.get("total_return", float("-inf")),
            row.get("profit_factor") or float("-inf"),
            row.get("max_drawdown", float("-inf")),
        ),
        reverse=True,
    )
    top50 = ranked[:50]
    interval_evidence = {
        "required_interval": "1m",
        "dataset_identity": dataset_identity,
        "range_identity": range_identity,
        "source_dataset_identity": selection.dataset_identity,
        "source_range_identity": selection.range_identity,
        "source_interval": "1m",
        "replay_interval": f"{RESAMPLE_FACTOR}m",
    }
    interval_admissibility = classify_interval_evidence(
        interval_evidence, required_interval="1m"
    )
    report_payload = {
        "schema": "xrpeur-production-1000-sweep/v2",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset": {
            "symbol": "XRPEUR",
            **interval_evidence,
            "interval_admissibility": {
                "classification": interval_admissibility.classification,
                "reason": interval_admissibility.reason,
                "comparison_compatible": interval_admissibility.comparison_compatible,
                "finalist_eligible": interval_admissibility.finalist_eligible,
                "candidate_eligible": interval_admissibility.candidate_eligible,
            },
            "start": START.isoformat(),
            "end": END.isoformat(),
            "resampled_from_exact_source_rows": RESAMPLE_FACTOR > 1,
            "bars_expected": int(
                (END - START).total_seconds() // 60 // RESAMPLE_FACTOR
            ),
            "bars_completed": sorted(
                {bars for row in completed if (bars := row.get("bars")) is not None}
            ),
        },
        "assumptions": {
            "initial_cash": INITIAL_CASH,
            "maker_fee": 0.001,
            "taker_fee": 0.001,
            "impact_frac": 0.0002,
            "exchange_rules": {
                "tick_size": 0.0001,
                "step_size": 0.0001,
                "min_qty": 0.0001,
                "min_notional": 5.0,
            },
            "ranking": "total_return descending; PF and drawdown used as tie-break context",
            "catalogue_size": len(configs),
            "subset_start": args.start,
            "subset_count": len(selected_configs),
            "completed_count": len(completed),
            "failed_count": len(rows) - len(completed),
            "elapsed_seconds": elapsed,
            "workers": args.workers,
        },
        "top50": top50,
        "all_results": rows,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report_payload, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "output": str(args.output.resolve()),
                "completed": len(completed),
                "elapsed_seconds": elapsed,
                "top1": top50[0] if top50 else None,
            },
            indent=2,
        ),
        flush=True,
    )
    return 0 if len(completed) == len(selected_configs) else 1


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(main())
