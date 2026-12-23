"""Bounded non-authoritative observability and temporary depth retention."""

from __future__ import annotations

import hashlib
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Generic, TypeVar

from gridlab.runtime.evidence_archive import EvidenceRetentionClass, retention_deadline
from gridlab.runtime.health import DiagnosticRecord

T = TypeVar("T")


def _utc(at: datetime) -> None:
    if at.tzinfo is None or at.utcoffset() != timedelta(0):
        raise ValueError("retention clock must be UTC")


@dataclass(frozen=True, slots=True)
class MetricObservation:
    name: str
    labels: tuple[tuple[str, str], ...]
    value: float
    interval_end: datetime

    def __post_init__(self) -> None:
        _utc(self.interval_end)
        if not self.name or len(dict(self.labels)) != len(self.labels):
            raise ValueError("invalid metric observation")


class ObservabilityRetention(Generic[T]):
    """Retain observations until their clock expires; refuse overflow rather than lose history.

    This store supplies no trading state. Sealed evidence belongs to the archive.
    """

    def __init__(
        self,
        retention_class: EvidenceRetentionClass,
        *,
        max_records: int,
        held: Callable[[T], bool] = lambda _: False,
    ) -> None:
        if retention_class not in (
            EvidenceRetentionClass.METRICS_120D,
            EvidenceRetentionClass.COLLECTED_DIAGNOSTICS_30D,
        ):
            raise ValueError("unsupported observability retention class")
        if max_records <= 0:
            raise ValueError("positive record capacity required")
        self.retention_class = retention_class
        self.max_records = max_records
        self.held = held
        self._records: list[tuple[datetime, T]] = []

    def append(self, value: T, *, now: datetime) -> None:
        _utc(now)
        if self.retention_class is EvidenceRetentionClass.METRICS_120D:
            if not isinstance(value, MetricObservation):
                raise TypeError("metrics require metric observations")
            at = value.interval_end
        else:
            if not isinstance(value, DiagnosticRecord):
                raise TypeError("collected diagnostics require diagnostic records")
            at = value.recorded_at.value
        if at > now:
            raise ValueError("observation is in the future")
        self.expire(now=now)
        deadline = retention_deadline(self.retention_class, at)
        assert deadline is not None
        if deadline <= now and not self.held(value):
            return
        if len(self._records) >= self.max_records:
            raise OSError("observability retention capacity exhausted")
        self._records.append((deadline, value))

    def expire(self, *, now: datetime) -> None:
        _utc(now)
        self._records = [
            (deadline, value)
            for deadline, value in self._records
            if deadline > now or self.held(value)
        ]

    def records(self) -> tuple[T, ...]:
        return tuple(value for _, value in self._records)


@dataclass(frozen=True, slots=True)
class RawDepthFrame:
    symbol: str
    source_identity: str
    sequence: int
    first_update_id: int
    final_update_id: int
    received_at: datetime
    payload: bytes
    checksum: str

    def __post_init__(self) -> None:
        _utc(self.received_at)
        if (
            not self.symbol
            or not self.source_identity
            or self.sequence < 0
            or not 0 < self.first_update_id <= self.final_update_id
            or not self.payload
            or hashlib.sha256(self.payload).hexdigest() != self.checksum
        ):
            raise ValueError("invalid raw depth frame or checksum")


class RawDepthBuffer:
    """Five elapsed minutes of exact frames. Overflow is explicit and prevents completeness claims."""

    def __init__(self, symbol: str, *, max_bytes: int) -> None:
        if not symbol or max_bytes <= 0:
            raise ValueError("symbol and positive capacity required")
        self.symbol = symbol
        self.max_bytes = max_bytes
        self._frames: deque[RawDepthFrame] = deque()
        self._previous: tuple[str, int, int, datetime] | None = None
        self._bytes = 0
        self.incomplete = False

    def append(self, frame: RawDepthFrame) -> None:
        if not isinstance(frame, RawDepthFrame) or frame.symbol != self.symbol:
            raise ValueError("raw depth symbol mismatch")
        if self._previous and frame.received_at < self._previous[3]:
            raise ValueError("raw depth arrival clock regressed")
        self.expire(now=frame.received_at)
        if len(frame.payload) + self._bytes > self.max_bytes:
            self.incomplete = True
            raise OSError("raw depth buffer capacity exhausted")
        if self._previous:
            source, sequence, final_update_id, _ = self._previous
            if (
                frame.source_identity != source
                or frame.sequence != sequence + 1
                or not frame.first_update_id <= final_update_id + 1 <= frame.final_update_id
            ):
                self.incomplete = True
        self._frames.append(frame)
        # Keep continuity metadata across expiry without retaining raw payload.
        self._previous = (
            frame.source_identity,
            frame.sequence,
            frame.final_update_id,
            frame.received_at,
        )
        self._bytes += len(frame.payload)

    def expire(self, *, now: datetime) -> None:
        _utc(now)
        while self._frames and now - self._frames[0].received_at >= timedelta(minutes=5):
            self._bytes -= len(self._frames.popleft().payload)

    def snapshot(self, *, now: datetime) -> tuple[RawDepthFrame, ...]:
        self.expire(now=now)
        return tuple(self._frames)
