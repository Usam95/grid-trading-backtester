"""Bounded local diagnostic interchange files. Never a source of trading authority."""

from __future__ import annotations

import gzip
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from gridlab.runtime.health import DiagnosticRecord, IncidentSeverity, redact_diagnostic_payload

UTC = timezone.utc
_SEGMENT = re.compile(r"diagnostic-(\d{8}T\d{12}Z)-([a-zA-Z0-9_]+)-(\d{8})\.jsonl(?:\.gz)?$")


class LocalDiagnosticBuffer:
    """Single-writer diagnostic directory. Holds name closed files that must survive cleanup.

    Only files matching this writer's diagnostic naming contract are managed. Failures
    propagate to the caller for logging-health reporting. The caller must supply a
    fresh process-start identity and serialize calls to this object.
    """

    def __init__(
        self,
        directory: Path,
        process_id: str,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        segment_bytes: int = 50 * 1024**2,
        total_bytes: int = 500 * 1024**2,
        held: Callable[[Path], bool] = lambda _: False,
    ) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9_]+", process_id):
            raise ValueError("invalid process identity")
        if not 0 < segment_bytes <= total_bytes:
            raise ValueError("invalid diagnostic size limits")
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory
        self.process_id = process_id
        self.clock = clock
        self.segment_bytes = segment_bytes
        self.total_bytes = total_bytes
        self.held = held
        self.active: Path | None = None
        self.opened: datetime | None = None
        self.number = 0

    def _now(self) -> datetime:
        now = self.clock()
        if now.tzinfo is None or now.utcoffset() != timedelta(0):
            raise ValueError("diagnostic clock must be UTC")
        return now

    def _open(self, now: datetime) -> None:
        self.number += 1
        if self.number > 99999999:
            raise ValueError("diagnostic segment sequence exhausted")
        path = (
            self.directory
            / f"diagnostic-{now:%Y%m%dT%H%M%S%fZ}-{self.process_id}-{self.number:08d}.jsonl"
        )
        with path.open("xb"):
            pass
        self.active, self.opened = path, now

    def append(self, record: DiagnosticRecord) -> None:
        # Serialize the typed, already field-redacted diagnostic record only.
        from dataclasses import asdict

        if not isinstance(record, DiagnosticRecord):
            raise TypeError("local diagnostic buffer accepts diagnostic records only")
        body = asdict(record)
        # Free-form messages can contain accidental credential-shaped values.
        body["message"] = redact_diagnostic_payload({"message": record.message})["message"]
        data = (
            json.dumps(
                body,
                default=lambda v: v.value if hasattr(v, "value") else str(v),
                separators=(",", ":"),
                ensure_ascii=False,
            )
            + "\n"
        ).encode("utf-8")
        if len(data) > self.segment_bytes:
            raise ValueError("diagnostic record exceeds segment limit")
        now = self._now()
        if (
            self.active is not None
            and self.opened is not None
            and (
                now - self.opened >= timedelta(hours=24)
                or self.active.stat().st_size + len(data) > self.segment_bytes
            )
        ):
            self.close()
        self.cleanup(reserve_bytes=len(data))
        if self.active is None:
            self._open(now)
        assert self.active is not None
        # A failed write can leave a partial frame. Preserve it for inspection
        # and refuse further appends instead of silently joining JSON records.
        with self.active.open("rb") as stream:
            if stream.seek(0, 2):
                stream.seek(-1, 2)
                if stream.read(1) != b"\n":
                    raise ValueError("incomplete active diagnostic frame")
        with self.active.open("ab") as stream:
            stream.write(data)
            if record.severity in (IncidentSeverity.WARNING, IncidentSeverity.CRITICAL):
                stream.flush()
        self.cleanup()

    def close(self) -> None:
        if self.active is None:
            return
        path = self.active
        with path.open("rb") as stream:
            data = stream.read(self.segment_bytes + 1)
        if len(data) > self.segment_bytes:
            raise ValueError("diagnostic segment exceeds size limit")
        if data and not data.endswith(b"\n"):
            raise ValueError("incomplete diagnostic frame")
        for line in data.splitlines():
            json.loads(line)
        target = path.with_suffix(".jsonl.gz")
        encoded = gzip.compress(data, mtime=0)
        self.cleanup(reserve_bytes=len(encoded))
        # Exclusive creation prevents overwriting an existing segment. Keep raw on failure.
        with target.open("xb") as output:
            output.write(encoded)
        with gzip.open(target, "rb") as stream:
            verified = stream.read(self.segment_bytes + 1)
        if verified != data:
            raise ValueError("diagnostic compression verification failed")
        self.active = self.opened = None
        if not self.held(path):
            path.unlink()
        self.cleanup()

    def cleanup(self, *, reserve_bytes: int = 0) -> None:
        if reserve_bytes < 0 or reserve_bytes > self.total_bytes:
            raise ValueError("invalid diagnostic reservation")
        now = self._now()
        files = []
        for path in self.directory.iterdir():
            match = _SEGMENT.fullmatch(path.name)
            if match and not path.is_symlink() and path.is_file():
                opened = datetime.strptime(match[1], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)
                files.append((opened, path, path.stat().st_size))
        total = sum(
            path.stat().st_size
            for path in self.directory.iterdir()
            if path.is_file() and not path.is_symlink()
        )
        for opened, path, size in sorted(files):
            if path == self.active or self.held(path):
                continue
            # Only verified compressed segments are eligible. Raw files may be the
            # sole copy after a failed rotation or process interruption.
            if not path.name.endswith(".gz"):
                continue
            if now - opened >= timedelta(days=7) or total + reserve_bytes > self.total_bytes:
                # An interrupted compression may have left an incomplete gzip file.
                # Never remove its raw counterpart on the strength of its name.
                # Bound both compressed input and expanded output. A matching
                # filename alone does not establish a trusted segment.
                if size > self.segment_bytes + 65536:
                    raise ValueError("compressed diagnostic segment exceeds size limit")
                with gzip.open(path, "rb") as stream:
                    payload = stream.read(self.segment_bytes + 1)
                if len(payload) > self.segment_bytes:
                    raise ValueError("expanded diagnostic segment exceeds size limit")
                if payload and not payload.endswith(b"\n"):
                    raise ValueError("incomplete compressed diagnostic frame")
                for line in payload.splitlines():
                    json.loads(line)
                raw = path.with_suffix("")
                if raw.exists():
                    continue
                path.unlink()
                total -= size
        if total + reserve_bytes > self.total_bytes:
            raise OSError("diagnostic capacity exhausted by protected or active files")
