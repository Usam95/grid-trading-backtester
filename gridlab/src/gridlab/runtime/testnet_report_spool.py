"""Bounded, local-only publication and incremental reading of Testnet reports."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from gridlab.canonical.events import DomainTime


_PAYLOAD_SCHEMA = "testnet-offline-checkpoint/v1"
_MANIFEST_SCHEMA = "testnet-report-manifest/v1"
_READER_SCHEMA = "testnet-report-reader-state/v1"
_DEFAULT_MAX_PAYLOAD_BYTES = 4 * 1024 * 1024
_DEFAULT_MAX_SPOOL_BYTES = 256 * 1024 * 1024
_DEFAULT_MAX_BATCHES = 256
_DEFAULT_MAX_BATCHES_PER_SCAN = 32
_MAX_PAYLOAD_BYTES = 16 * 1024 * 1024
_MAX_SPOOL_BYTES = 1024 * 1024 * 1024
_MAX_BATCHES = 4096
_MAX_BATCHES_PER_SCAN = 256
_MAX_MANIFEST_BYTES = 64 * 1024
_MAX_SEQUENCE = 4096


@dataclass(frozen=True, slots=True)
class PublishedCheckpoint:
    sequence: int
    manifest: Mapping[str, Any]
    payload_path: Path
    manifest_path: Path


@dataclass(frozen=True, slots=True)
class ReportScanResult:
    accepted: tuple[Mapping[str, Any], ...]
    sequence: int
    status: str
    reason: str | None
    last_good_payload: Mapping[str, Any] | None
    missing_sequence_range: tuple[int, int] | None = None
    last_good_age_microseconds: int | None = None
    publication_lag_microseconds: int | None = None


def _canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("report payload must contain finite JSON values only") from exc


def _manifest_id(manifest: Mapping[str, Any]) -> str:
    unsigned = {key: value for key, value in manifest.items() if key != "manifest_id"}
    return "sha256:" + hashlib.sha256(_canonical_json(unsigned)).hexdigest()


def _payload_digest(payload_bytes: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload_bytes).hexdigest()


def _parse_aware_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _elapsed_microseconds(start: datetime | None, end: datetime | None) -> int | None:
    if start is None or end is None or end < start:
        return None
    delta = end - start
    return ((delta.days * 86_400 + delta.seconds) * 1_000_000) + delta.microseconds


def _sequence_stem(sequence: int) -> str:
    return f"{sequence:020d}"


def _payload_path(directory: Path, sequence: int) -> Path:
    return directory / f"{_sequence_stem(sequence)}.payload.json"


def _manifest_path(directory: Path, sequence: int) -> Path:
    return directory / f"{_sequence_stem(sequence)}.manifest.json"


def _validate_bounds(*, max_payload_bytes: int, max_spool_bytes: int, max_batches: int) -> None:
    if type(max_payload_bytes) is not int or not 0 < max_payload_bytes <= _MAX_PAYLOAD_BYTES:
        raise ValueError("max_payload_bytes is outside the supported bound")
    if type(max_spool_bytes) is not int or not 0 < max_spool_bytes <= _MAX_SPOOL_BYTES:
        raise ValueError("max_spool_bytes is outside the supported bound")
    if type(max_batches) is not int or not 0 < max_batches <= _MAX_BATCHES:
        raise ValueError("max_batches is outside the supported bound")


def _validate_payload(payload: Mapping[str, Any]) -> None:
    if not isinstance(payload, Mapping) or any(not isinstance(key, str) for key in payload):
        raise ValueError("checkpoint payload must be a JSON object with string keys")
    required = {
        "schema_version",
        "account_id",
        "account_scope_id",
        "source_checkpoint_id",
        "source_positions",
    }
    if not required.issubset(payload):
        raise ValueError("checkpoint payload is missing required identity or source fields")
    if payload.get("schema_version") != _PAYLOAD_SCHEMA:
        raise ValueError("unsupported checkpoint payload schema")
    for field in ("account_id", "account_scope_id", "source_checkpoint_id"):
        if not isinstance(payload.get(field), str) or not payload[field]:
            raise ValueError(f"checkpoint payload {field} is required")
    if not isinstance(payload.get("source_positions"), (Mapping, list)):
        raise ValueError("checkpoint payload source_positions must be a JSON object or array")
    _canonical_json(payload)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # A Windows reader may briefly prevent replacement of the prior checkpoint.
        for delay in (0.01, 0.02, 0.04, 0.08, 0.1, 0.1, 0.1, None):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if delay is None:
                    raise
                time.sleep(delay)
        _sync_directory(path.parent)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _sync_directory(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _read_manifest(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(_read_limited(path, _MAX_MANIFEST_BYTES).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("manifest is unavailable or invalid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("manifest must be a JSON object")
    return value


def _read_limited(path: Path, maximum: int) -> bytes:
    with path.open("rb") as stream:
        value = stream.read(maximum + 1)
    if len(value) > maximum:
        raise ValueError("report file exceeds its configured size bound")
    return value


@contextmanager
def _publication_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
            os.fsync(stream.fileno())
        stream.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("another local report publication is in progress") from exc
        try:
            yield
        finally:
            if sys.platform == "win32":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _validate_manifest_identity(manifest: Mapping[str, Any]) -> None:
    if manifest.get("schema_version") != _MANIFEST_SCHEMA:
        raise ValueError("unsupported report manifest schema")
    if type(manifest.get("sequence")) is not int or not 1 <= manifest["sequence"] <= _MAX_SEQUENCE:
        raise ValueError("manifest sequence is invalid")
    if manifest.get("manifest_id") != _manifest_id(manifest):
        raise ValueError("manifest identity checksum mismatch")


class TestnetReportSpool:
    """Append-only local checkpoint files; publication never mutates trading state."""

    __test__ = False

    def __init__(
        self,
        directory: str | Path,
        *,
        max_payload_bytes: int = _DEFAULT_MAX_PAYLOAD_BYTES,
        max_spool_bytes: int = _DEFAULT_MAX_SPOOL_BYTES,
        max_batches: int = _DEFAULT_MAX_BATCHES,
    ) -> None:
        _validate_bounds(
            max_payload_bytes=max_payload_bytes,
            max_spool_bytes=max_spool_bytes,
            max_batches=max_batches,
        )
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.max_payload_bytes = max_payload_bytes
        self.max_spool_bytes = max_spool_bytes
        self.max_batches = max_batches

    def publish(
        self,
        payload: Mapping[str, Any],
        *,
        published_at: DomainTime | None = None,
    ) -> PublishedCheckpoint:
        if published_at is not None and not isinstance(published_at, DomainTime):
            raise TypeError("published_at must be DomainTime when supplied")
        _validate_payload(payload)
        payload_bytes = _canonical_json(payload)
        if len(payload_bytes) > self.max_payload_bytes:
            raise ValueError("checkpoint payload exceeds max_payload_bytes")
        digest = _payload_digest(payload_bytes)
        source_id = payload["source_checkpoint_id"]
        account_id = payload["account_id"]
        account_scope_id = payload["account_scope_id"]

        with _publication_lock(self.directory / ".publish.lock"):
            last_sequence, predecessor, manifests, used_bytes = self._inspect_chain()
            for existing in manifests:
                if existing["payload_sha256"] == digest:
                    return self._published(existing["sequence"], existing)
                if existing["source_checkpoint_id"] == source_id:
                    raise ValueError(
                        "source checkpoint identity was already published with different content"
                    )
                if (
                    existing["account_id"] != account_id
                    or existing["account_scope_id"] != account_scope_id
                ):
                    raise ValueError("report spool is pinned to another account or scope")

            sequence = last_sequence + 1
            if sequence > self.max_batches:
                raise ValueError("report spool capacity reached")
            payload_path = _payload_path(self.directory, sequence)
            manifest_path = _manifest_path(self.directory, sequence)
            # A sealed payload without a manifest is resumable only for this exact retry.
            if payload_path.exists() or manifest_path.exists():
                if not payload_path.exists() or manifest_path.exists():
                    raise ValueError(
                        "incomplete report publication conflicts with the next sequence"
                    )
                if _read_limited(payload_path, self.max_payload_bytes) != payload_bytes:
                    raise ValueError("incomplete report payload differs from the retry")
            else:
                if used_bytes + len(payload_bytes) > self.max_spool_bytes:
                    raise ValueError("report spool byte capacity reached")
                _atomic_write(payload_path, payload_bytes)

            manifest: dict[str, Any] = {
                "schema_version": _MANIFEST_SCHEMA,
                "sequence": sequence,
                "account_id": account_id,
                "account_scope_id": account_scope_id,
                "source_checkpoint_id": source_id,
                "predecessor_manifest_id": predecessor,
                "payload_file": payload_path.name,
                "payload_size_bytes": len(payload_bytes),
                "payload_sha256": digest,
                "published_at": None if published_at is None else published_at.identity_payload(),
            }
            manifest["manifest_id"] = _manifest_id(manifest)
            manifest_bytes = _canonical_json(manifest)
            if used_bytes + len(payload_bytes) + len(manifest_bytes) > self.max_spool_bytes:
                # The sealed payload remains available for an exact retry after capacity is adjusted.
                raise ValueError("report spool byte capacity reached before manifest publication")
            _atomic_write(manifest_path, manifest_bytes)
            return self._published(sequence, manifest)

    def _inspect_chain(self) -> tuple[int, str | None, list[dict[str, Any]], int]:
        manifests: list[dict[str, Any]] = []
        predecessor: str | None = None
        used_bytes = 0
        for sequence in range(1, self.max_batches + 1):
            manifest_path = _manifest_path(self.directory, sequence)
            payload_path = _payload_path(self.directory, sequence)
            if not manifest_path.exists():
                if any(
                    _manifest_path(self.directory, later).exists()
                    for later in range(sequence + 1, self.max_batches + 1)
                ):
                    raise ValueError("report spool contains a publication sequence gap")
                return sequence - 1, predecessor, manifests, used_bytes
            manifest = _read_manifest(manifest_path)
            _validate_manifest_identity(manifest)
            if manifest["sequence"] != sequence:
                raise ValueError("report spool manifest sequence does not match its file")
            if manifest.get("predecessor_manifest_id") != predecessor:
                raise ValueError("report spool predecessor chain is invalid")
            if manifest.get("payload_file") != payload_path.name:
                raise ValueError("manifest payload path is invalid")
            try:
                payload_bytes = _read_limited(payload_path, self.max_payload_bytes)
            except (OSError, ValueError) as exc:
                raise ValueError("manifest payload is missing") from exc
            if (
                len(payload_bytes) != manifest.get("payload_size_bytes")
                or len(payload_bytes) > self.max_payload_bytes
                or _payload_digest(payload_bytes) != manifest.get("payload_sha256")
            ):
                raise ValueError("report payload checksum or size is invalid")
            try:
                payload = json.loads(payload_bytes.decode("utf-8"))
                _validate_payload(payload)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
                raise ValueError("report payload is invalid") from exc
            if (payload["account_id"], payload["account_scope_id"]) != (
                manifest.get("account_id"),
                manifest.get("account_scope_id"),
            ):
                raise ValueError("manifest account identity differs from payload")
            if payload["source_checkpoint_id"] != manifest.get("source_checkpoint_id"):
                raise ValueError("manifest checkpoint identity differs from payload")
            predecessor = manifest["manifest_id"]
            manifests.append(manifest)
            used_bytes += manifest_path.stat().st_size + payload_path.stat().st_size
        if _manifest_path(self.directory, self.max_batches + 1).exists():
            raise ValueError("report spool exceeds configured batch capacity")
        return self.max_batches, predecessor, manifests, used_bytes

    def _published(self, sequence: int, manifest: Mapping[str, Any]) -> PublishedCheckpoint:
        return PublishedCheckpoint(
            sequence,
            dict(manifest),
            _payload_path(self.directory, sequence),
            _manifest_path(self.directory, sequence),
        )


class TestnetReportReader:
    """Incrementally verify a pinned report chain into one local last-good view."""

    __test__ = False

    def __init__(
        self,
        spool_directory: str | Path,
        state_directory: str | Path,
        *,
        account_id: str,
        account_scope_id: str,
        max_payload_bytes: int = _DEFAULT_MAX_PAYLOAD_BYTES,
        max_batches_per_scan: int = _DEFAULT_MAX_BATCHES_PER_SCAN,
    ) -> None:
        if not account_id or not account_scope_id:
            raise ValueError("reader account and scope identities are required")
        if type(max_payload_bytes) is not int or not 0 < max_payload_bytes <= _MAX_PAYLOAD_BYTES:
            raise ValueError("max_payload_bytes is outside the supported bound")
        if (
            type(max_batches_per_scan) is not int
            or not 0 < max_batches_per_scan <= _MAX_BATCHES_PER_SCAN
        ):
            raise ValueError("max_batches_per_scan is outside the supported bound")
        self.spool_directory = Path(spool_directory)
        self.state_directory = Path(state_directory)
        self.state_directory.mkdir(parents=True, exist_ok=True)
        self.state_path = self.state_directory / "reader-state.json"
        self.account_id = account_id
        self.account_scope_id = account_scope_id
        self.max_payload_bytes = max_payload_bytes
        self.max_batches_per_scan = max_batches_per_scan

    def last_good_payload(self) -> Mapping[str, Any] | None:
        state = self._load_state()
        payload = state.get("last_good_payload")
        return payload if isinstance(payload, dict) else None

    def scan(self, *, observed_at: DomainTime | None = None) -> ReportScanResult:
        if observed_at is not None and not isinstance(observed_at, DomainTime):
            raise TypeError("observed_at must be DomainTime when supplied")
        state = self._load_state()
        sequence = int(state["sequence"])
        predecessor = state["manifest_id"]
        last_good = state["last_good_payload"]
        accepted: list[Mapping[str, Any]] = []
        blocked_reason: str | None = None
        missing_range: tuple[int, int] | None = None
        stopped_at_current = False
        for _ in range(self.max_batches_per_scan):
            next_sequence = sequence + 1
            payload_path = _payload_path(self.spool_directory, next_sequence)
            manifest_path = _manifest_path(self.spool_directory, next_sequence)
            if not manifest_path.exists():
                if payload_path.exists():
                    blocked_reason = "sealed payload has no published manifest"
                    break
                later_sequence = self._next_later_manifest(next_sequence)
                if later_sequence is not None:
                    blocked_reason = "report publication sequence gap"
                    missing_range = (next_sequence, later_sequence - 1)
                    break
                stopped_at_current = True
                break
            try:
                manifest = _read_manifest(manifest_path)
                _validate_manifest_identity(manifest)
                if manifest["sequence"] != next_sequence:
                    raise ValueError("manifest sequence does not match the expected sequence")
                if manifest.get("predecessor_manifest_id") != predecessor:
                    raise ValueError("report predecessor does not match the last accepted manifest")
                if (manifest.get("account_id"), manifest.get("account_scope_id")) != (
                    self.account_id,
                    self.account_scope_id,
                ):
                    raise ValueError("report account or scope does not match this reader")
                if manifest.get("payload_file") != payload_path.name:
                    raise ValueError("manifest payload path is invalid")
                payload_bytes = _read_limited(payload_path, self.max_payload_bytes)
                if len(payload_bytes) > self.max_payload_bytes:
                    raise ValueError("report payload exceeds reader size limit")
                if len(payload_bytes) != manifest.get("payload_size_bytes"):
                    raise ValueError("report payload size does not match manifest")
                if _payload_digest(payload_bytes) != manifest.get("payload_sha256"):
                    raise ValueError("report payload checksum does not match manifest")
                payload = json.loads(payload_bytes.decode("utf-8"))
                _validate_payload(payload)
                if (payload["account_id"], payload["account_scope_id"]) != (
                    self.account_id,
                    self.account_scope_id,
                ):
                    raise ValueError("payload account or scope does not match this reader")
                if payload["source_checkpoint_id"] != manifest.get("source_checkpoint_id"):
                    raise ValueError("payload checkpoint identity does not match manifest")
            except (
                OSError,
                UnicodeDecodeError,
                json.JSONDecodeError,
                ValueError,
                TypeError,
            ) as exc:
                blocked_reason = str(exc)
                break

            state = {
                "schema_version": _READER_SCHEMA,
                "account_id": self.account_id,
                "account_scope_id": self.account_scope_id,
                "sequence": next_sequence,
                "manifest_id": manifest["manifest_id"],
                "published_at": manifest.get("published_at"),
                "last_good_payload": payload,
            }
            _atomic_write(self.state_path, _canonical_json(state))
            sequence = next_sequence
            predecessor = manifest["manifest_id"]
            last_good = payload
            accepted.append(payload)

        if blocked_reason is not None:
            status = "BLOCKED"
        elif (
            len(accepted) == self.max_batches_per_scan
            and self._next_later_manifest(sequence) is not None
        ):
            status = "MORE_AVAILABLE"
        elif stopped_at_current:
            status = "CURRENT"
        else:
            status = "CURRENT"
        cutoff = _parse_aware_time(None if last_good is None else last_good.get("cutoff"))
        published = _parse_aware_time(state.get("published_at"))
        age = _elapsed_microseconds(cutoff, None if observed_at is None else observed_at.value)
        publication_lag = _elapsed_microseconds(cutoff, published)
        return ReportScanResult(
            tuple(accepted),
            sequence,
            status,
            blocked_reason,
            last_good,
            missing_range,
            age,
            publication_lag,
        )

    def _next_later_manifest(self, expected_sequence: int) -> int | None:
        for sequence in range(expected_sequence + 1, _MAX_SEQUENCE + 1):
            if _manifest_path(self.spool_directory, sequence).exists():
                return sequence
        return None

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {
                "schema_version": _READER_SCHEMA,
                "account_id": self.account_id,
                "account_scope_id": self.account_scope_id,
                "sequence": 0,
                "manifest_id": None,
                "last_good_payload": None,
            }
        try:
            state_bytes = _read_limited(
                self.state_path,
                self.max_payload_bytes + _MAX_MANIFEST_BYTES,
            )
            state = json.loads(state_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError("reader state is unavailable or invalid") from exc
        if (
            not isinstance(state, dict)
            or state.get("schema_version") != _READER_SCHEMA
            or (state.get("account_id"), state.get("account_scope_id"))
            != (self.account_id, self.account_scope_id)
            or type(state.get("sequence")) is not int
            or state["sequence"] < 0
            or (state["sequence"] == 0) != (state.get("manifest_id") is None)
            or (state["sequence"] == 0) != (state.get("last_good_payload") is None)
        ):
            raise ValueError("reader state identity or shape is invalid")
        return state
