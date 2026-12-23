"""Bounded non-authoritative observability and temporary depth retention."""

from __future__ import annotations

import hashlib
import base64
import json
import re
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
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
        self.coverage_start: datetime | None = None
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
        if self.coverage_start is None:
            self.coverage_start = frame.received_at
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
        if self._previous and now < self._previous[3]:
            raise ValueError("raw depth snapshot precedes latest frame")
        self.expire(now=now)
        return tuple(self._frames)


def _frame_line(frame: RawDepthFrame) -> bytes:
    return (
        json.dumps(
            {
                "symbol": frame.symbol,
                "source_identity": frame.source_identity,
                "sequence": frame.sequence,
                "first_update_id": frame.first_update_id,
                "final_update_id": frame.final_update_id,
                "received_at": frame.received_at.isoformat(),
                "payload_base64": base64.b64encode(frame.payload).decode("ascii"),
                "sha256": frame.checksum,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()


def verify_depth_window(directory: Path, *, max_bytes: int) -> dict:
    """Verify the sealed file and exact payloads before admitting an incident window."""
    manifest_path = directory / "manifest.json"
    if manifest_path.stat().st_size > 1024 * 1024:
        raise ValueError("depth manifest exceeds limit")
    manifest = json.loads(manifest_path.read_bytes())
    if manifest["schema"] != "raw-depth-incident/v1":
        raise ValueError("unsupported depth manifest")
    if manifest["complete"] is not (not manifest["gaps"]):
        raise ValueError("depth coverage contradicts recorded gaps")
    start = datetime.fromisoformat(manifest["start"])
    end = datetime.fromisoformat(manifest["end"])
    _utc(start)
    _utc(end)
    if not start < end or not manifest["incidents"]:
        raise ValueError("invalid depth window boundaries")
    path = directory / "frames.jsonl"
    if path.stat().st_size > max_bytes:
        raise ValueError("depth window exceeds limit")
    digest = hashlib.sha256()
    count = 0
    previous = None
    with path.open("rb") as stream:
        while line := stream.readline(max_bytes + 1):
            if not line.endswith(b"\n"):
                raise ValueError("incomplete depth frame")
            digest.update(line)
            row = json.loads(line)
            frame = RawDepthFrame(
                row["symbol"],
                row["source_identity"],
                row["sequence"],
                row["first_update_id"],
                row["final_update_id"],
                datetime.fromisoformat(row["received_at"]),
                base64.b64decode(row["payload_base64"], validate=True),
                row["sha256"],
            )
            if frame.symbol != manifest["symbol"] or frame.received_at < start or (
                previous and frame.received_at < previous.received_at
            ):
                raise ValueError("invalid depth window order or symbol")
            if manifest["complete"] and previous and (
                frame.source_identity != previous.source_identity
                or frame.sequence != previous.sequence + 1
                or not frame.first_update_id <= previous.final_update_id + 1 <= frame.final_update_id
            ):
                raise ValueError("unreported depth discontinuity")
            previous = frame
            count += 1
    if count != manifest["frames"] or digest.hexdigest() != manifest["sha256"]:
        raise ValueError("depth window checksum or count mismatch")
    if manifest["complete"] and (previous is None or previous.received_at < end):
        raise ValueError("unproven depth window tail")
    return manifest


class DepthIncidentWindows:
    """Single-writer bounded incident capture. Sealed windows never confer trading authority.

    The caller supplies authenticated operator requests and explicitly reports capture
    failures. One overlapping window is kept open per symbol for at most 60 minutes.
    """

    WARNING_SCOPES = frozenset(
        {"market", "stream", "order", "fill", "account", "reconciliation", "liquidity", "terminal"}
    )

    def __init__(
        self,
        ring: RawDepthBuffer,
        directory: Path,
        *,
        max_bytes: int,
        max_incidents: int = 64,
        max_gaps: int = 128,
        max_windows: int = 64,
    ) -> None:
        if (
            min(max_bytes, max_incidents, max_gaps, max_windows) <= 0
            or max_incidents > 1024
            or max_gaps > 1024
        ):
            raise ValueError("invalid incident capture bounds")
        self.ring, self.directory = ring, directory
        self.max_bytes, self.max_incidents, self.max_gaps = max_bytes, max_incidents, max_gaps
        self.max_windows = max_windows
        self._window: dict | None = None
        self._hash = hashlib.sha256()
        self._size = 0

    def trigger(
        self,
        incident_id: str,
        *,
        at: datetime,
        severity: str,
        scope: str,
        authenticated_operator: bool = False,
    ) -> Path | None:
        _utc(at)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", incident_id):
            raise ValueError("invalid incident identity")
        if not (
            authenticated_operator
            or severity == "critical"
            or (severity == "warning" and scope in self.WARNING_SCOPES)
        ):
            return None
        if self._window and at >= self._window["end"]:
            self.seal(now=at)
        if self._window:
            w = self._window
            if incident_id not in w["incidents"]:
                if len(w["incidents"]) >= self.max_incidents:
                    raise OSError("incident identity capacity exhausted")
                w["incidents"].append(incident_id)
            w["end"] = min(
                max(w["end"], at + timedelta(minutes=15)), w["trigger"] + timedelta(minutes=60)
            )
            return w["path"]
        frames = self.ring.snapshot(now=at)
        self.directory.mkdir(parents=True, exist_ok=True)
        # Sealed windows require an explicit retention handoff before removal.
        if sum(1 for child in self.directory.iterdir() if child.is_dir()) >= self.max_windows:
            raise OSError("incident window capacity exhausted")
        path = self.directory / f"{at:%Y%m%dT%H%M%S%fZ}-{incident_id}"
        path.mkdir(exist_ok=False)
        (path / "frames.jsonl").touch(exist_ok=False)
        self._hash, self._size = hashlib.sha256(), 0
        self._window = {
            "path": path,
            "trigger": at,
            "start": at - timedelta(minutes=5),
            "end": at + timedelta(minutes=15),
            "incidents": [incident_id],
            "gaps": [],
            "frames": 0,
            "last": None,
        }
        if self.ring.coverage_start is None or self.ring.coverage_start > self._window["start"]:
            self.gap(
                self._window["start"], min(self.ring.coverage_start or at, at), "missing_pretrigger"
            )
        if self.ring.incomplete:
            self.gap(self._window["start"], at, "ring_continuity_unproven")
        for frame in frames:
            self._write(frame)
        return path

    def gap(self, start: datetime, end: datetime, cause: str) -> None:
        _utc(start)
        _utc(end)
        if end < start or not re.fullmatch(r"[a-z0-9_]{1,64}", cause):
            raise ValueError("invalid depth gap")
        if self._window is None:
            raise RuntimeError("no active incident window")
        if len(self._window["gaps"]) >= self.max_gaps:
            raise OSError("incident gap capacity exhausted")
        self._window["gaps"].append(
            {"start": start.isoformat(), "end": end.isoformat(), "cause": cause}
        )

    def _write(self, frame: RawDepthFrame) -> None:
        w = self._window
        assert w is not None
        last = w["last"]
        if last and frame.received_at < last.received_at:
            raise ValueError("incident frame clock regressed")
        if last and (
            frame.source_identity != last.source_identity
            or frame.sequence != last.sequence + 1
            or not frame.first_update_id <= last.final_update_id + 1 <= frame.final_update_id
        ):
            self.gap(last.received_at, frame.received_at, "depth_discontinuity")
        line = _frame_line(frame)
        if self._size + len(line) > self.max_bytes:
            self.gap(frame.received_at, frame.received_at, "incident_capacity_exhausted")
            raise OSError("incident capture capacity exhausted")
        try:
            with (w["path"] / "frames.jsonl").open("ab") as stream:
                stream.write(line)
        except OSError:
            self.gap(frame.received_at, frame.received_at, "incident_write_failure")
            raise
        self._hash.update(line)
        self._size += len(line)
        w["frames"] += 1
        w["last"] = frame

    def append(self, frame: RawDepthFrame) -> None:
        if not isinstance(frame, RawDepthFrame) or frame.symbol != self.ring.symbol:
            raise ValueError("raw depth symbol mismatch")
        w = self._window
        if w and frame.received_at >= w["end"]:
            last = w["last"]
            proven = (
                last is not None
                and frame.source_identity == last.source_identity
                and frame.sequence == last.sequence + 1
                and frame.first_update_id <= last.final_update_id + 1 <= frame.final_update_id
            )
            if proven:
                # Retain the exact boundary frame used to prove continuity.
                self._write(frame)
            self._seal(now=frame.received_at, boundary_proven=proven)
            w = None
        if w:
            self._write(frame)
        try:
            self.ring.append(frame)
        except (ValueError, OSError):
            if w:
                self.gap(frame.received_at, frame.received_at, "ring_write_failure")
            raise

    def seal(self, *, now: datetime) -> Path:
        return self._seal(now=now, boundary_proven=False)

    def _seal(self, *, now: datetime, boundary_proven: bool) -> Path:
        _utc(now)
        w = self._window
        if w is None:
            raise RuntimeError("no active incident window")
        if now < w["end"]:
            self.gap(now, w["end"], "capture_ended_early")
        elif not boundary_proven:
            last = w["last"]
            self.gap(last.received_at if last else w["start"], w["end"], "unproven_tail")
        manifest = {
            "schema": "raw-depth-incident/v1",
            "symbol": self.ring.symbol,
            "start": w["start"].isoformat(),
            "end": w["end"].isoformat(),
            "incidents": w["incidents"],
            "gaps": w["gaps"],
            "frames": w["frames"],
            "sha256": self._hash.hexdigest(),
            "complete": not w["gaps"],
        }
        with (w["path"] / "manifest.json").open("x", encoding="utf-8") as stream:
            json.dump(manifest, stream, sort_keys=True)
        path = w["path"]
        verify_depth_window(path, max_bytes=self.max_bytes)
        self._window = None
        return path
