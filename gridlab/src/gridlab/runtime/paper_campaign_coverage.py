"""Bounded per-grid elapsed coverage from trusted UTC observations.

Compose one accumulator per grid. Times use integer UTC milliseconds, matching
the campaign freshness gate. Observation receipt never backfills elapsed time.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from gridlab.canonical.events import DomainTime
from gridlab.runtime.paper_campaign_control import FRESHNESS_MS, MAX_DURATION_MS

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MS = timedelta(milliseconds=1)
_MAX_FUTURE_SKEW_MS = 1500


def _milliseconds(at: DomainTime) -> int:
    if not isinstance(at, DomainTime):
        raise ValueError("coverage requires a DomainTime")
    result = (at.value - _EPOCH) // _MS
    if result < 0:
        raise ValueError("coverage time precedes epoch")
    return result


class PaperGridCoverage:
    """Accumulate at most one bounded campaign window for a single grid."""

    def __init__(self, max_duration_ms: int = MAX_DURATION_MS) -> None:
        if type(max_duration_ms) is not int or not 1 <= max_duration_ms <= MAX_DURATION_MS:
            raise ValueError("invalid coverage duration")
        self._limit = max_duration_ms
        self._start: int | None = None
        self._last: int | None = None
        self._last_time: DomainTime | None = None
        self._trade: int | None = None
        self._paused = False
        self._finished = False
        self._totals = {"active_ms": 0, "paused_ms": 0, "unready_ms": 0}

    def start(self, at: DomainTime) -> None:
        if self._start is not None:
            raise ValueError("coverage already started")
        self._start = self._last = _milliseconds(at)
        self._last_time = at

    def _advance(self, time: DomainTime) -> None:
        at = _milliseconds(time)
        if self._last is None or self._start is None or self._finished:
            raise ValueError("coverage is not running")
        if self._last_time is not None and time.value < self._last_time.value:
            raise ValueError("coverage clock regressed")
        end = min(at, self._start + self._limit)
        begin = min(self._last, end)
        elapsed = end - begin
        if self._paused:
            self._totals["paused_ms"] += elapsed
        else:
            # The control gate accepts age <= FRESHNESS_MS on its ms clock.
            ready = max(0, min(end, self._trade + FRESHNESS_MS + 1) - begin) if self._trade is not None else 0
            self._totals["active_ms"] += ready
            self._totals["unready_ms"] += elapsed - ready
        self._last = at
        self._last_time = time

    def observe(self, at: DomainTime, trade_time: DomainTime) -> None:
        receipt, trade = _milliseconds(at), _milliseconds(trade_time)
        # A bounded future timestamp never extends freshness beyond receipt.
        if trade_time.value - at.value > timedelta(milliseconds=_MAX_FUTURE_SKEW_MS):
            raise ValueError("trade time exceeds permitted future skew")
        self._advance(at)
        self._trade = min(trade, receipt)
        if receipt - self._trade <= FRESHNESS_MS:
            self._paused = False
        elif self._paused:
            self._trade = None

    def pause(self, at: DomainTime) -> None:
        self._advance(at)
        self._paused = True
        self._trade = None

    def resume(self, at: DomainTime) -> None:
        if not self._paused:
            raise ValueError("coverage is not paused")
        self._advance(at)
        self._paused = False
        self._trade = None

    def summary(self, at: DomainTime) -> dict[str, int]:
        self._advance(at)
        return dict(self._totals)

    def finish(self, at: DomainTime) -> dict[str, int]:
        if not self._finished:
            self._advance(at)
            self._finished = True
        return dict(self._totals)
