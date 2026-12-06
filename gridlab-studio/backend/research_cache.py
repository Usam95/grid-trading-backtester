"""Bounded, content-identified research reuse primitives.

The cache deliberately stores only immutable market/preparation values and
references to already sealed result artifacts.  Strategy instances, engines,
ledgers, orders, and worker leases never enter this module.  Cache state is a
performance diagnostic and is therefore kept outside economic evidence.
"""

from __future__ import annotations

import copy
import json
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, Iterator, Mapping, cast

from gridlab.canonical._identity import content_identity


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType(
            {str(key): _freeze(item) for key, item in value.items()}
        )
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, tuple):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return copy.deepcopy(value)


@dataclass(frozen=True, slots=True)
class ImmutableCandle:
    """Read-only candle view shared by independent engine runs."""

    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    index: int = -1
    extra: Mapping[str, Any] = MappingProxyType({})

    def typical_price(self) -> float:
        return (self.high + self.low + self.close) / 3.0


class ImmutableDataSource:
    """A repeatable data source whose candle records are never mutated."""

    def __init__(
        self,
        symbol: str,
        candles: tuple[ImmutableCandle, ...],
        prepared_data: PreparedMarketData,
    ) -> None:
        self.symbol = symbol
        self._candles = candles
        self.prepared_data = prepared_data

    def candles(self) -> Iterator[ImmutableCandle]:
        return iter(self._candles)

    def as_list(self) -> tuple[ImmutableCandle, ...]:
        # The historical name is retained for the backend seam.  Returning a
        # tuple avoids allocating a new record list for every trial.
        return self._candles

    def __len__(self) -> int:
        return len(self._candles)

    def median_interval_seconds(self) -> float:
        if len(self._candles) < 2:
            return 60.0
        intervals = [
            (right.timestamp - left.timestamp).total_seconds()
            for left, right in zip(self._candles, self._candles[1:])
        ]
        positive = [interval for interval in intervals if interval > 0]
        return float(sorted(positive)[len(positive) // 2]) if positive else 60.0


@dataclass(frozen=True, slots=True)
class RawMarketData:
    key: str
    symbol: str
    snapshot: Mapping[str, Any]
    candles: tuple[ImmutableCandle, ...]
    byte_size: int

    def snapshot_copy(self) -> dict[str, Any]:
        return _thaw(self.snapshot)


@dataclass(frozen=True, slots=True)
class PreparedMarketData:
    key: str
    symbol: str
    snapshot: Mapping[str, Any]
    candles: tuple[ImmutableCandle, ...]
    indicator_snapshots: tuple[Any, ...]
    byte_size: int

    def snapshot_copy(self) -> dict[str, Any]:
        return _thaw(self.snapshot)

    def data_source(self) -> ImmutableDataSource:
        return ImmutableDataSource(self.symbol, self.candles, self)


@dataclass(frozen=True, slots=True)
class TrialOutcomeReference:
    """Compact pointer to an immutable result artifact, never the result body."""

    cache_key: str
    source_job_id: str
    source_trial_ordinal: int
    result_id: str
    artifact_id: str
    artifact_digest: str
    artifact_byte_length: int
    artifact_sections: tuple[str, ...]
    result_summary: Mapping[str, Any]
    byte_size: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "artifact_sections", tuple(self.artifact_sections))
        object.__setattr__(self, "result_summary", _freeze(dict(self.result_summary)))


@dataclass(frozen=True, slots=True)
class CacheScope:
    counters: Mapping[str, int]


def preprocessing_identity(
    *,
    dataset_identity: str,
    range_identity: str,
    interval: str,
    classifier_version: str,
    indicator_inputs: Mapping[str, Any],
    range_lookback_bars: int | None,
    repository_root: str,
) -> str:
    """Identify all values that can affect prepared market traces."""
    return content_identity(
        "research-preprocessing/v1",
        {
            "dataset": dataset_identity,
            "range": range_identity,
            "interval": interval,
            "classifier": classifier_version,
            "indicator_inputs": dict(indicator_inputs),
            "range_lookback_bars": range_lookback_bars,
            # An injected archive boundary is a safety boundary.  Including it
            # prevents test/archive state with a reused label from mixing.
            "repository_root": repository_root,
        },
    )


def raw_market_identity(
    *,
    dataset_identity: str,
    range_identity: str,
    interval: str,
    repository_root: str,
) -> str:
    return content_identity(
        "research-market-array/v1",
        {
            "dataset": dataset_identity,
            "range": range_identity,
            "interval": interval,
            "repository_root": repository_root,
        },
    )


def trial_cache_identity(
    *,
    dataset_identity: str,
    range_identity: str,
    benchmark_identity: str | None,
    configuration_identity: str,
    engine_configuration_identity: str | None,
    engine_identity: str,
    build_identity: str,
    evidence_schema_identity: str,
    execution_identity: str | None = None,
    evidence_stage_identity: str | None = None,
) -> str:
    """Identify an exact, economically reusable completed trial.

    Execution assumptions are represented by the reviewed configuration and
    canonical engine configuration identities.  They are repeated explicitly
    here so a future identity implementation cannot accidentally omit them.
    """
    payload = {
        "dataset": dataset_identity,
        "range": range_identity,
        "benchmark": benchmark_identity,
        "configuration": configuration_identity,
        "engine_configuration": engine_configuration_identity,
        "execution_assumptions": {
            "configuration": configuration_identity,
            "engine_configuration": engine_configuration_identity,
        },
        "engine": engine_identity,
        "build": build_identity,
        "evidence_schema": evidence_schema_identity,
        "execution_identity": execution_identity,
    }
    if evidence_stage_identity is not None:
        payload["evidence_stage_identity"] = evidence_stage_identity
    return content_identity(
        "research-exact-trial/v2",
        payload,
    )


def _candle_size(candle: ImmutableCandle) -> int:
    return 64 + len(candle.extra) * 32


MARKET_CACHE_ESTIMATE_MULTIPLIER = 4


def estimate_market_cache_bytes(payload_bytes: int) -> int:
    """Estimate resident market-cache memory from the measured payload proxy.

    Ticket 156's bounded 80,000-candle fixture measured roughly four times the
    former estimate in traced Python allocations. Keep the LRU limits active;
    this multiplier intentionally favors eviction over retaining an
    under-accounted market entry.
    """
    if payload_bytes < 0:
        raise ValueError("market cache payload size must be non-negative")
    return payload_bytes * MARKET_CACHE_ESTIMATE_MULTIPLIER


def freeze_raw_market(
    key: str,
    snapshot: Mapping[str, Any],
    candles: list[Any] | tuple[Any, ...],
    *,
    symbol: str,
) -> RawMarketData:
    frozen_candles = tuple(
        ImmutableCandle(
            timestamp=candle.timestamp,
            open=float(candle.open),
            high=float(candle.high),
            low=float(candle.low),
            close=float(candle.close),
            volume=float(candle.volume),
            index=int(getattr(candle, "index", index)),
            extra=MappingProxyType(
                {
                    str(name): _freeze(value)
                    for name, value in dict(getattr(candle, "extra", {})).items()
                }
            ),
        )
        for index, candle in enumerate(candles)
    )
    payload_size = len(json.dumps(snapshot, default=str, separators=(",", ":")))
    payload_size += sum(_candle_size(candle) for candle in frozen_candles)
    byte_size = estimate_market_cache_bytes(payload_size)
    return RawMarketData(
        key=key,
        symbol=symbol,
        snapshot=_freeze(dict(snapshot)),
        candles=frozen_candles,
        byte_size=byte_size,
    )


class BoundedResearchCache:
    """Thread-safe LRU cache with separate raw, trace, and trial namespaces."""

    _COUNTERS = (
        "raw_hits",
        "raw_misses",
        "indicator_hits",
        "indicator_misses",
        "archive_loads",
        "normalization_passes",
        "indicator_calculations",
        "trial_hits",
        "trial_misses",
        "engine_executions",
        "evictions",
    )

    def __init__(
        self, *, max_entries: int = 32, max_bytes: int = 64 * 1024 * 1024
    ) -> None:
        if max_entries < 1 or max_bytes < 1:
            raise ValueError("research cache limits must be positive")
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self._raw: OrderedDict[str, RawMarketData] = OrderedDict()
        self._indicators: OrderedDict[str, PreparedMarketData] = OrderedDict()
        self._trials: OrderedDict[str, TrialOutcomeReference] = OrderedDict()
        self._order: dict[tuple[str, str], int] = {}
        self._sequence = 0
        self._lock = threading.RLock()
        self._counters = {name: 0 for name in self._COUNTERS}

    def _touch(self, namespace: str, key: str) -> None:
        self._sequence += 1
        self._order[(namespace, key)] = self._sequence

    def _memory_bytes(self) -> int:
        return (
            sum(item.byte_size for item in self._raw.values())
            + sum(item.byte_size for item in self._indicators.values())
            + sum(item.byte_size for item in self._trials.values())
        )

    def _entry_count(self) -> int:
        return len(self._raw) + len(self._indicators) + len(self._trials)

    def _evict_if_needed(self) -> None:
        while (
            self._entry_count() > self.max_entries
            or self._memory_bytes() > self.max_bytes
        ):
            candidates: list[tuple[int, str, str]] = []
            for namespace, values in (
                ("raw", self._raw),
                ("indicator", self._indicators),
                ("trial", self._trials),
            ):
                if values:
                    key = next(iter(values))
                    candidates.append(
                        (self._order.get((namespace, key), 0), namespace, key)
                    )
            if not candidates:
                break
            _, namespace, key = min(candidates)
            evicted_values = cast(
                OrderedDict[str, Any],
                {
                    "raw": self._raw,
                    "indicator": self._indicators,
                    "trial": self._trials,
                }[namespace],
            )
            evicted_values.pop(key, None)
            self._order.pop((namespace, key), None)
            self._counters["evictions"] += 1

    def _get(
        self, namespace: str, key: str, values: OrderedDict[str, Any]
    ) -> Any | None:
        item = values.get(key)
        if item is not None:
            values.move_to_end(key)
            self._touch(namespace, key)
        return item

    def get_raw(self, key: str) -> RawMarketData | None:
        with self._lock:
            item = self._get("raw", key, self._raw)
            self._counters["raw_hits" if item is not None else "raw_misses"] += 1
            return item

    def put_raw(self, item: RawMarketData) -> None:
        with self._lock:
            self._raw[item.key] = item
            self._raw.move_to_end(item.key)
            self._touch("raw", item.key)
            self._evict_if_needed()

    def get_indicators(self, key: str) -> PreparedMarketData | None:
        with self._lock:
            item = self._get("indicator", key, self._indicators)
            self._counters[
                "indicator_hits" if item is not None else "indicator_misses"
            ] += 1
            return item

    def put_indicators(self, item: PreparedMarketData) -> None:
        with self._lock:
            self._indicators[item.key] = item
            self._indicators.move_to_end(item.key)
            self._touch("indicator", item.key)
            self._evict_if_needed()

    def get_trial(self, key: str) -> TrialOutcomeReference | None:
        with self._lock:
            item = self._get("trial", key, self._trials)
            self._counters["trial_hits" if item is not None else "trial_misses"] += 1
            return item

    def put_trial(self, item: TrialOutcomeReference) -> None:
        with self._lock:
            self._trials[item.cache_key] = item
            self._trials.move_to_end(item.cache_key)
            self._touch("trial", item.cache_key)
            self._evict_if_needed()

    def record(self, counter: str, amount: int = 1) -> None:
        with self._lock:
            if counter not in self._counters:
                raise KeyError(counter)
            self._counters[counter] += amount

    def begin_scope(self) -> CacheScope:
        with self._lock:
            return CacheScope(counters=MappingProxyType(dict(self._counters)))

    def scope_diagnostics(self, scope: CacheScope) -> dict[str, int]:
        with self._lock:
            return {
                key: self._counters[key] - int(scope.counters.get(key, 0))
                for key in self._COUNTERS
            }

    def diagnostics(self) -> dict[str, int]:
        with self._lock:
            return {
                **self._counters,
                "raw_entries": len(self._raw),
                "indicator_entries": len(self._indicators),
                "trial_entries": len(self._trials),
                "memory_bytes": self._memory_bytes(),
                "max_entries": self.max_entries,
                "max_memory_bytes": self.max_bytes,
            }

    def clear(self) -> None:
        with self._lock:
            self._raw.clear()
            self._indicators.clear()
            self._trials.clear()
            self._order.clear()
            self._sequence = 0
            for key in self._counters:
                self._counters[key] = 0


RESEARCH_CACHE = BoundedResearchCache()
