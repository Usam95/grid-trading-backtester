"""Lossless UTC-hour segmentation of ordered replay JSONL bytes."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import zlib
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

MAX_PART_BYTES = 64 * 1024 * 1024
SCHEMA = "hourly-replay-capture/v2"
LEGACY_SCHEMA = "hourly-replay-capture/v1"
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_PARTS = 20_000
MAX_TOTAL_BYTES = 1024 ** 4
_HOUR = re.compile(r"[0-9]{8}T[0-9]{2}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")


def _part_identity(part: dict) -> str:
    material = {key: value for key, value in part.items() if key != "part_identity"}
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


class HourlyCapture:
    """Seal whole records in order, splitting an hour only at record boundaries."""

    def __init__(
        self, directory: Path, *, clock: Callable[[], datetime] = _now,
        max_part_bytes: int = MAX_PART_BYTES,
    ) -> None:
        if type(max_part_bytes) is not int or not 1 <= max_part_bytes <= MAX_PART_BYTES:
            raise ValueError("invalid hourly capture part size")
        self.directory = directory
        self.clock = clock
        self.max_part_bytes = max_part_bytes
        self.parts: list[dict] = []
        self._position = 0
        self._total_bytes = 0
        self._part: dict | None = None
        self._gzip: gzip.GzipFile | None = None
        self._raw_hash = hashlib.sha256()

    def __enter__(self) -> HourlyCapture:
        self.directory.mkdir(exist_ok=False)
        return self

    def write(self, line: bytes, *, at: datetime | None = None) -> int:
        if self._total_bytes + len(line) > MAX_TOTAL_BYTES:
            raise ValueError("hourly capture exceeds total byte budget")
        if len(line) > self.max_part_bytes or not line.endswith(b"\n") or b"\n" in line[:-1]:
            raise ValueError("hourly capture requires one bounded JSONL record per write")
        timestamp = at if at is not None else self.clock()
        if timestamp.utcoffset() != timedelta(0):
            raise ValueError("hourly capture requires UTC timestamps")
        hour = timestamp.strftime("%Y%m%dT%H")
        if self._part is None or (
            self._part["hour"] != hour
            or self._part["raw_bytes"] + len(line) > self.max_part_bytes
        ):
            self._seal()
            if len(self.parts) >= MAX_PARTS:
                raise ValueError("hourly capture exceeds part budget")
            name = f"{hour}-{len(self.parts) + 1:06d}.jsonl.gz"
            self._part = {
                "name": name, "hour": hour, "first_position": self._position + 1,
                "first_at": timestamp.isoformat(), "raw_bytes": 0,
                "previous_part_identity": self.parts[-1]["part_identity"] if self.parts else None,
            }
            self._raw_hash = hashlib.sha256()
            self._gzip = gzip.GzipFile(
                filename=self.directory / (name + ".partial"), mode="xb", mtime=0,
            )
        assert self._gzip is not None
        self._gzip.write(line)
        self._raw_hash.update(line)
        self._position += 1
        self._total_bytes += len(line)
        self._part["raw_bytes"] += len(line)
        self._part["last_position"] = self._position
        self._part["last_at"] = timestamp.isoformat()
        return len(line)

    def flush(self) -> None:
        if self._gzip is not None:
            self._gzip.flush()

    def _seal(self) -> None:
        if self._part is None:
            return
        assert self._gzip is not None
        self._gzip.close()
        name = self._part["name"]
        temporary = self.directory / (name + ".partial")
        self._part["gzip_sha256"] = _sha256(temporary)
        self._part["gzip_bytes"] = temporary.stat().st_size
        self._part["raw_sha256"] = self._raw_hash.hexdigest()
        self._part["part_identity"] = _part_identity(self._part)
        with temporary.open("rb+") as file:
            os.fsync(file.fileno())
        temporary.rename(self.directory / name)
        self.parts.append(self._part)
        self._part = None
        self._gzip = None
        self._publish(complete=False)

    def __exit__(self, exc_type, *_exc) -> None:
        self._seal()
        self._publish(complete=exc_type is None)

    def _publish(self, *, complete: bool) -> None:
        # A terminated writer leaves the last sealed prefix explicitly incomplete.
        encoded = json.dumps({
            "schema": SCHEMA, "compression": "gzip", "parts": self.parts,
            "codec_version": "zlib-" + zlib.ZLIB_RUNTIME_VERSION,
            "positions": self._position, "complete": complete,
        }, sort_keys=True, separators=(",", ":")).encode()
        if len(encoded) > MAX_MANIFEST_BYTES:
            raise ValueError("hourly capture manifest exceeds byte budget")
        temporary = self.directory / "segments.json.partial"
        with temporary.open("xb") as file:
            file.write(encoded)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self.directory / "segments.json")


def verified_lines(directory: Path, *, require_complete: bool = True) -> Iterator[bytes]:
    """Verify bounded parts before yielding their records. Read v1 and linked v2."""
    manifest_path = directory / "segments.json"
    if directory.is_symlink() or manifest_path.is_symlink():
        raise ValueError("capture links are unsupported")
    with manifest_path.open("rb") as file:
        encoded = file.read(MAX_MANIFEST_BYTES + 1)
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise ValueError("hourly capture manifest exceeds byte budget")
    try:
        manifest = json.loads(encoded)
        if (manifest["schema"] not in (SCHEMA, LEGACY_SCHEMA) or manifest["compression"] != "gzip"
                or type(manifest["complete"]) is not bool):
            raise ValueError("unsupported hourly capture manifest")
        if require_complete and not manifest["complete"]:
            raise ValueError("hourly capture is incomplete")
        parts = manifest["parts"]
        if type(parts) is not list or len(parts) > MAX_PARTS:
            raise ValueError("invalid hourly capture part inventory")
        position = 0
        total = 0
        previous = None
        expected_names = set()
        for number, part in enumerate(parts, 1):
            hour = part["hour"]
            if type(hour) is not str or not _HOUR.fullmatch(hour):
                raise ValueError("invalid hourly capture part hour")
            name = f"{hour}-{number:06d}.jsonl.gz"
            if (name != part["name"] or type(part["first_position"]) is not int
                    or part["first_position"] != position + 1
                    or type(part["raw_bytes"]) is not int or not 1 <= part["raw_bytes"] <= MAX_PART_BYTES
                    or type(part["gzip_bytes"]) is not int or not 1 <= part["gzip_bytes"] <= MAX_PART_BYTES + 1024 * 1024
                    or type(part["raw_sha256"]) is not str or not _HASH.fullmatch(part["raw_sha256"])
                    or type(part["gzip_sha256"]) is not str or not _HASH.fullmatch(part["gzip_sha256"])):
                raise ValueError("invalid hourly capture part order, name or size")
            if manifest["schema"] == SCHEMA:
                if part["previous_part_identity"] != previous or part["part_identity"] != _part_identity(part):
                    raise ValueError("hourly capture part identity chain mismatch")
                previous = part["part_identity"]
            for field in ("first_at", "last_at"):
                timestamp = datetime.fromisoformat(part[field])
                if timestamp.utcoffset() != timedelta(0) or timestamp.strftime("%Y%m%dT%H") != hour:
                    raise ValueError("invalid hourly capture part timestamp")
            total += part["raw_bytes"]
            if total > MAX_TOTAL_BYTES:
                raise ValueError("hourly capture exceeds total byte budget")
            expected_names.add(name)
            path = directory / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("invalid hourly capture part path")
            if path.stat().st_size != part["gzip_bytes"] or _sha256(path) != part["gzip_sha256"]:
                raise ValueError("compressed capture checksum or length mismatch")
            digest = hashlib.sha256()
            size = 0
            end_position = position
            try:
                with gzip.open(path, "rb") as file:
                    while line := file.readline(part["raw_bytes"] - size + 1):
                        size += len(line)
                        if size > part["raw_bytes"] or not line.endswith(b"\n"):
                            raise ValueError("invalid uncompressed capture size or framing")
                        digest.update(line)
                        end_position += 1
            except (EOFError, OSError) as exc:
                raise ValueError("invalid or truncated gzip capture") from exc
            if (size != part["raw_bytes"] or digest.hexdigest() != part["raw_sha256"]
                    or end_position != part["last_position"]):
                raise ValueError("uncompressed capture checksum, length or position mismatch")
            position = end_position
            # The first pass verifies the complete gzip trailer and raw digest.
            with gzip.open(path, "rb") as file:
                remaining = part["raw_bytes"]
                while remaining:
                    line = file.readline(remaining + 1)
                    if not line or len(line) > remaining or not line.endswith(b"\n"):
                        raise ValueError("capture changed during verification")
                    remaining -= len(line)
                    yield line
        if (type(manifest["positions"]) is not int or position != manifest["positions"]
                or expected_names != {path.name for path in directory.glob("*.jsonl.gz")}):
            raise ValueError("hourly capture part inventory does not match manifest")
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("malformed hourly capture manifest") from exc
