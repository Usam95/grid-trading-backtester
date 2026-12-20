"""Independent local SQLite protection and report-source liveness checks."""

from __future__ import annotations

import hashlib
import gzip
import json
import os
import sqlite3
import tempfile
import zlib
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.testnet_account_store import testnet_account_scope_id
from gridlab.runtime.testnet_profiles import TestnetAccountManifest


_BACKUP_SCHEMA = "testnet-local-backup/v1"


class TestnetBackupError(ValueError):
    """The local backup could not be bounded, captured or independently verified."""

    __test__ = False


@dataclass(frozen=True, slots=True)
class TestnetLocalBackup:
    schema_version: str
    backup_id: str
    artifact_path: Path
    manifest_path: Path
    byte_length: int
    checksum_sha256: str
    account_scope_id: str
    campaign_id: str
    generation_id: str
    manifest_id: str
    campaign_decision_sequence: int
    allocation_positions: tuple[tuple[str, int], ...]
    captured_at: DomainTime
    compression: str = "none"
    raw_byte_length: int | None = None
    raw_checksum_sha256: str | None = None
    restored_path: Path | None = None
    __test__ = False

    def to_payload(self) -> dict[str, Any]:
        payload = {
            "schema_version": self.schema_version,
            "backup_id": self.backup_id,
            "artifact_name": self.artifact_path.name,
            "byte_length": self.byte_length,
            "checksum_sha256": self.checksum_sha256,
            "account_scope_id": self.account_scope_id,
            "campaign_id": self.campaign_id,
            "generation_id": self.generation_id,
            "manifest_id": self.manifest_id,
            "campaign_decision_sequence": self.campaign_decision_sequence,
            "allocation_positions": [[key, value] for key, value in self.allocation_positions],
            "captured_at": self.captured_at.identity_payload(),
        }
        if self.compression == "gzip":
            payload.update(
                {
                    "compression": "gzip",
                    "raw_byte_length": self.raw_byte_length,
                    "raw_checksum_sha256": self.raw_checksum_sha256,
                }
            )
        return payload


def _sha256(path: Path, *, max_bytes: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while chunk := source.read(64 * 1024):
            size += len(chunk)
            if size > max_bytes:
                raise TestnetBackupError("backup artifact exceeds its configured byte limit")
            digest.update(chunk)
    return digest.hexdigest(), size


def _decompress_gzip(source_path: Path, target_path: Path, *, max_bytes: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    try:
        with gzip.open(source_path, "rb") as source, target_path.open("wb") as target:
            while chunk := source.read(64 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise TestnetBackupError(
                        "decompressed backup exceeds its configured byte limit"
                    )
                digest.update(chunk)
                target.write(chunk)
    except (OSError, EOFError, zlib.error) as exc:
        raise TestnetBackupError("gzip backup is corrupt or incomplete") from exc
    return digest.hexdigest(), size


def _materialize_verified_backup(
    source_path: Path,
    target: str | Path,
    *,
    compressed: bool,
    expected_checksum: str,
    expected_size: int,
    expected_identity: tuple[str, str, str, str, int, tuple[tuple[str, int], ...]],
    max_bytes: int,
) -> Path:
    """Publish verified SQLite bytes atomically at a new path, never replacing a file."""
    target_path = Path(target).expanduser().absolute()
    if target_path.exists() or target_path.is_symlink():
        raise TestnetBackupError("restore target already exists")
    if not target_path.parent.is_dir():
        raise TestnetBackupError("restore target directory does not exist")
    fd, temporary_name = tempfile.mkstemp(
        prefix=".testnet-restore-", suffix=".partial", dir=target_path.parent
    )
    os.close(fd)
    temporary_path = Path(temporary_name)
    try:
        if compressed:
            checksum, size = _decompress_gzip(source_path, temporary_path, max_bytes=max_bytes)
        else:
            digest = hashlib.sha256()
            size = 0
            with source_path.open("rb") as source, temporary_path.open("wb") as destination:
                while chunk := source.read(64 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        raise TestnetBackupError(
                            "restore artifact exceeds its configured byte limit"
                        )
                    digest.update(chunk)
                    destination.write(chunk)
            checksum = digest.hexdigest()
        if (checksum, size) != (expected_checksum, expected_size):
            raise TestnetBackupError(
                "materialized backup checksum or length differs from verified artifact"
            )
        with closing(sqlite3.connect(temporary_path.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("PRAGMA query_only=ON")
            if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise TestnetBackupError("materialized backup failed SQLite integrity verification")
            if _snapshot_identity(connection) != expected_identity:
                raise TestnetBackupError(
                    "materialized backup identity differs from verified artifact"
                )
        try:
            if os.name == "nt":
                # Windows rename is atomic and refuses to replace an existing target.
                os.rename(temporary_path, target_path)
            else:
                # Same-directory hard-link publication is atomic and never replaces.
                os.link(temporary_path, target_path)
        except FileExistsError as exc:
            raise TestnetBackupError("restore target already exists") from exc
        return target_path
    except TestnetBackupError:
        raise
    except OSError as exc:
        raise TestnetBackupError("could not publish verified restore target") from exc
    finally:
        temporary_path.unlink(missing_ok=True)


def _strict_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise TestnetBackupError("backup manifest contains duplicate keys")
        value[key] = item
    return value


def _reject_json_constant(value: str) -> None:
    raise TestnetBackupError("backup manifest contains a non-standard JSON constant")


def _snapshot_identity(
    connection: sqlite3.Connection,
) -> tuple[str, str, str, str, int, tuple[tuple[str, int], ...]]:
    metadata = connection.execute(
        "SELECT campaign_id,generation_id,account_scope_id,manifest_id,decision_sequence "
        "FROM testnet_admission_metadata WHERE singleton=1"
    ).fetchone()
    if metadata is None:
        raise TestnetBackupError("source database has no initialized Testnet campaign")
    campaign, generation, scope, manifest_id, decision_sequence = metadata
    pinned = connection.execute(
        "SELECT generation_id,manifest_id FROM testnet_campaigns WHERE campaign_id=?", (campaign,)
    ).fetchone()
    account = connection.execute(
        "SELECT logical_account_id FROM testnet_account_metadata WHERE singleton=1"
    ).fetchone()
    snapshot = connection.execute(
        "SELECT payload_json FROM testnet_manifest_snapshots WHERE manifest_id=?", (manifest_id,)
    ).fetchone()
    if pinned != (generation, manifest_id) or account is None or snapshot is None:
        raise TestnetBackupError("source campaign registration or manifest snapshot is incomplete")
    try:
        manifest = TestnetAccountManifest.from_payload(json.loads(snapshot[0]))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise TestnetBackupError("source campaign manifest is invalid") from exc
    canonical = json.dumps(manifest.to_payload(), separators=(",", ":"), sort_keys=True)
    if (
        manifest.manifest_id != manifest_id
        or manifest.logical_account_id != account[0]
        or testnet_account_scope_id(manifest) != scope
        or snapshot[0] != canonical
    ):
        raise TestnetBackupError("source campaign manifest identity is inconsistent")
    positions = tuple(
        connection.execute(
            "SELECT allocation_id,MAX(processing_position) FROM testnet_admission_posting_batches "
            "GROUP BY allocation_id ORDER BY allocation_id"
        )
    )
    return (
        campaign,
        generation,
        scope,
        manifest_id,
        int(decision_sequence),
        tuple((str(key), int(value)) for key, value in positions),
    )


def capture_testnet_local_backup(
    source_database: str | Path,
    artifact_directory: str | Path,
    *,
    captured_at: DomainTime,
    max_bytes: int = 256 * 1024 * 1024,
    pages_per_step: int = 128,
    compression: str = "none",
) -> TestnetLocalBackup:
    """Capture and verify a bounded online SQLite backup; publish its manifest last."""
    if not isinstance(captured_at, DomainTime):
        raise TypeError("backup capture time must be DomainTime")
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("backup byte limit must be a positive integer")
    if type(pages_per_step) is not int or pages_per_step <= 0:
        raise ValueError("backup page step must be a positive integer")
    if not isinstance(compression, str) or compression not in {"none", "gzip"}:
        raise ValueError("backup compression must be 'none' or 'gzip'")
    source_path = Path(source_database).resolve()
    if not source_path.is_file():
        raise TestnetBackupError("source database does not exist")
    directory = Path(artifact_directory)
    directory.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=".testnet-backup-", suffix=".partial", dir=directory
    )
    os.close(fd)
    temporary_path = Path(temporary_name)
    compressed_temporary_path: Path | None = None
    try:
        source_uri = source_path.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(source_uri, uri=True, timeout=30)) as source:
            source.execute("PRAGMA query_only=ON")
            source.execute("BEGIN")
            identity = _snapshot_identity(source)
            with closing(sqlite3.connect(temporary_path, timeout=30)) as destination:

                def bound_progress(status: int, remaining: int, total: int) -> None:
                    page_size = int(destination.execute("PRAGMA page_size").fetchone()[0])
                    copied_pages = total - remaining
                    if copied_pages * page_size > max_bytes:
                        raise TestnetBackupError("online backup exceeds its configured byte limit")

                source.backup(destination, pages=pages_per_step, progress=bound_progress)
                destination.commit()
        raw_checksum, raw_size = _sha256(temporary_path, max_bytes=max_bytes)
        # Verify the completed artifact before any public artifact or manifest appears.
        with closing(sqlite3.connect(temporary_path.as_uri() + "?mode=ro", uri=True)) as verify:
            verify.execute("PRAGMA query_only=ON")
            if verify.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise TestnetBackupError("online backup failed SQLite integrity verification")
            if _snapshot_identity(verify) != identity:
                raise TestnetBackupError("backup artifact identity differs from captured snapshot")
        campaign, generation, scope, manifest_id, decision_sequence, positions = identity
        if compression == "gzip":
            fd, compressed_name = tempfile.mkstemp(
                prefix=".testnet-backup-gzip-", suffix=".partial", dir=directory
            )
            os.close(fd)
            compressed_temporary_path = Path(compressed_name)
            with (
                temporary_path.open("rb") as backup_file,
                compressed_temporary_path.open("wb") as compressed_file,
            ):
                with gzip.GzipFile(fileobj=compressed_file, mode="wb", mtime=0) as target:
                    while chunk := backup_file.read(64 * 1024):
                        target.write(chunk)
            checksum, size = _sha256(compressed_temporary_path, max_bytes=max_bytes)
            # Reopen the compressed stream and repeat both the byte seal and SQLite checks.
            fd, raw_verify_name = tempfile.mkstemp(
                prefix=".testnet-backup-verify-", suffix=".partial", dir=directory
            )
            os.close(fd)
            raw_verify_path = Path(raw_verify_name)
            try:
                verified_raw_checksum, verified_raw_size = _decompress_gzip(
                    compressed_temporary_path, raw_verify_path, max_bytes=max_bytes
                )
                if (verified_raw_checksum, verified_raw_size) != (raw_checksum, raw_size):
                    raise TestnetBackupError("compressed backup does not match its raw SQLite seal")
                with closing(
                    sqlite3.connect(raw_verify_path.as_uri() + "?mode=ro", uri=True)
                ) as verify:
                    verify.execute("PRAGMA query_only=ON")
                    if verify.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                        raise TestnetBackupError(
                            "compressed backup failed SQLite integrity verification"
                        )
                    if _snapshot_identity(verify) != identity:
                        raise TestnetBackupError(
                            "compressed backup identity differs from captured snapshot"
                        )
            finally:
                raw_verify_path.unlink(missing_ok=True)
            backup_id = content_identity(
                "testnet-local-backup/v2",
                {
                    "compression": "gzip",
                    "checksum_sha256": checksum,
                    "byte_length": size,
                    "raw_checksum_sha256": raw_checksum,
                    "raw_byte_length": raw_size,
                    "account_scope_id": scope,
                    "campaign_id": campaign,
                    "generation_id": generation,
                    "manifest_id": manifest_id,
                    "campaign_decision_sequence": decision_sequence,
                    "allocation_positions": [[key, value] for key, value in positions],
                    "captured_at": captured_at,
                },
            )
            artifact = directory / f"{backup_id.removeprefix('sha256:')}.sqlite3.gz"
            final_temporary_path = compressed_temporary_path
        else:
            checksum, size = raw_checksum, raw_size
            backup_id = content_identity(
                "testnet-local-backup/v1",
                {
                    "checksum_sha256": checksum,
                    "byte_length": size,
                    "account_scope_id": scope,
                    "campaign_id": campaign,
                    "generation_id": generation,
                    "manifest_id": manifest_id,
                    "campaign_decision_sequence": decision_sequence,
                    "allocation_positions": [[key, value] for key, value in positions],
                    "captured_at": captured_at,
                },
            )
            artifact = directory / f"{backup_id.removeprefix('sha256:')}.sqlite3"
            final_temporary_path = temporary_path
        manifest_path = directory / f"{backup_id.removeprefix('sha256:')}.json"
        if artifact.exists() or manifest_path.exists():
            raise TestnetBackupError(
                "backup identity already exists; refusing to overwrite an artifact"
            )
        final_temporary_path.replace(artifact)
        result = TestnetLocalBackup(
            "testnet-local-backup/v2" if compression == "gzip" else _BACKUP_SCHEMA,
            backup_id,
            artifact,
            manifest_path,
            size,
            checksum,
            scope,
            campaign,
            generation,
            manifest_id,
            decision_sequence,
            positions,
            captured_at,
            compression,
            raw_size if compression == "gzip" else None,
            raw_checksum if compression == "gzip" else None,
        )
        manifest_temp = manifest_path.with_suffix(".json.partial")
        manifest_temp.write_text(
            json.dumps(
                result.to_payload(), ensure_ascii=True, separators=(",", ":"), sort_keys=True
            ),
            encoding="utf-8",
        )
        manifest_temp.replace(manifest_path)
        temporary_path.unlink(missing_ok=True)
        return result
    except Exception:
        temporary_path.unlink(missing_ok=True)
        if compressed_temporary_path is not None:
            compressed_temporary_path.unlink(missing_ok=True)
        raise


def verify_testnet_backup_for_restore(
    manifest_path: str | Path,
    *,
    expected_account_scope_id: str,
    expected_campaign_id: str,
    expected_generation_id: str,
    expected_manifest_id: str,
    max_bytes: int = 256 * 1024 * 1024,
    restore_to: str | Path | None = None,
) -> TestnetLocalBackup:
    """Verify a backup and optionally materialize its SQLite DB at a new path."""
    manifest_file = Path(manifest_path).resolve()
    try:
        raw = json.loads(
            manifest_file.read_text(encoding="utf-8"),
            object_pairs_hook=_strict_pairs,
            parse_constant=_reject_json_constant,
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TestnetBackupError("backup manifest is unreadable") from exc
    base_required = {
        "schema_version",
        "backup_id",
        "artifact_name",
        "byte_length",
        "checksum_sha256",
        "account_scope_id",
        "campaign_id",
        "generation_id",
        "manifest_id",
        "campaign_decision_sequence",
        "allocation_positions",
        "captured_at",
    }
    schema = raw.get("schema_version") if isinstance(raw, dict) else None
    compressed = schema == "testnet-local-backup/v2"
    required = base_required | (
        {"compression", "raw_byte_length", "raw_checksum_sha256"} if compressed else set()
    )
    if (
        not isinstance(raw, dict)
        or set(raw) != required
        or schema not in {_BACKUP_SCHEMA, "testnet-local-backup/v2"}
    ):
        raise TestnetBackupError("unsupported or malformed backup manifest")
    if (
        type(raw["byte_length"]) is not int
        or raw["byte_length"] <= 0
        or type(raw["campaign_decision_sequence"]) is not int
        or raw["campaign_decision_sequence"] < 0
        or not isinstance(raw["checksum_sha256"], str)
        or len(raw["checksum_sha256"]) != 64
        or any(char not in "0123456789abcdef" for char in raw["checksum_sha256"])
        or not isinstance(raw["backup_id"], str)
        or not isinstance(raw["captured_at"], str)
        or not isinstance(raw["allocation_positions"], list)
        or any(
            not isinstance(item, list)
            or len(item) != 2
            or not isinstance(item[0], str)
            or type(item[1]) is not int
            or item[1] < 0
            for item in raw["allocation_positions"]
        )
    ):
        raise TestnetBackupError("backup manifest contains invalid identity or position fields")
    if compressed and (
        raw["compression"] != "gzip"
        or type(raw["raw_byte_length"]) is not int
        or raw["raw_byte_length"] <= 0
        or not isinstance(raw["raw_checksum_sha256"], str)
        or len(raw["raw_checksum_sha256"]) != 64
        or any(char not in "0123456789abcdef" for char in raw["raw_checksum_sha256"])
    ):
        raise TestnetBackupError("compressed backup manifest contains invalid raw artifact fields")
    try:
        captured_at = DomainTime(datetime.fromisoformat(raw["captured_at"].replace("Z", "+00:00")))
    except (TypeError, ValueError) as exc:
        raise TestnetBackupError("backup manifest capture time is invalid") from exc
    name = raw["artifact_name"]
    suffix = ".sqlite3.gz" if compressed else ".sqlite3"
    if not isinstance(name, str) or Path(name).name != name or not name.endswith(suffix):
        raise TestnetBackupError("backup manifest artifact name is invalid")
    if name != raw["backup_id"].removeprefix("sha256:") + suffix:
        raise TestnetBackupError("backup manifest artifact link differs from its identity")
    artifact = manifest_file.parent / name
    if raw["account_scope_id"] != expected_account_scope_id:
        raise TestnetBackupError("backup belongs to another account scope")
    if raw["campaign_id"] != expected_campaign_id or raw["generation_id"] != expected_generation_id:
        raise TestnetBackupError("backup campaign or generation differs from restore request")
    if raw["manifest_id"] != expected_manifest_id:
        raise TestnetBackupError("backup profile manifest differs from restore request")
    checksum, size = _sha256(artifact, max_bytes=max_bytes)
    if checksum != raw["checksum_sha256"] or size != raw["byte_length"]:
        raise TestnetBackupError("backup artifact checksum or length differs from manifest")
    raw_temporary_path: Path | None = None
    if compressed:
        fd, raw_name = tempfile.mkstemp(
            prefix=".testnet-restore-verify-", suffix=".partial", dir=manifest_file.parent
        )
        os.close(fd)
        raw_temporary_path = Path(raw_name)
        try:
            raw_checksum, raw_size = _decompress_gzip(
                artifact, raw_temporary_path, max_bytes=max_bytes
            )
            if raw_checksum != raw["raw_checksum_sha256"] or raw_size != raw["raw_byte_length"]:
                raise TestnetBackupError(
                    "decompressed backup checksum or length differs from manifest"
                )
            sqlite_path = raw_temporary_path
        except Exception:
            raw_temporary_path.unlink(missing_ok=True)
            raise
    else:
        sqlite_path = artifact
    try:
        with closing(sqlite3.connect(sqlite_path.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("PRAGMA query_only=ON")
            if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise TestnetBackupError("backup artifact failed SQLite integrity verification")
            identity = _snapshot_identity(connection)
    finally:
        if raw_temporary_path is not None:
            raw_temporary_path.unlink(missing_ok=True)
    campaign, generation, scope, manifest_id, decision_sequence, positions = identity
    if (campaign, generation, scope, manifest_id) != (
        expected_campaign_id,
        expected_generation_id,
        expected_account_scope_id,
        expected_manifest_id,
    ):
        raise TestnetBackupError("backup database identity differs from its manifest")
    identity_payload = {
        "checksum_sha256": checksum,
        "byte_length": size,
        "account_scope_id": scope,
        "campaign_id": campaign,
        "generation_id": generation,
        "manifest_id": manifest_id,
        "campaign_decision_sequence": decision_sequence,
        "allocation_positions": [[key, value] for key, value in positions],
        "captured_at": captured_at,
    }
    if compressed:
        identity_payload.update(
            {
                "compression": "gzip",
                "raw_checksum_sha256": raw["raw_checksum_sha256"],
                "raw_byte_length": raw["raw_byte_length"],
            }
        )
    backup_id = content_identity(
        "testnet-local-backup/v2" if compressed else "testnet-local-backup/v1",
        identity_payload,
    )
    if backup_id != raw["backup_id"] or decision_sequence != raw["campaign_decision_sequence"]:
        raise TestnetBackupError("backup manifest identity or source position is inconsistent")
    if raw["allocation_positions"] != [[key, value] for key, value in positions]:
        raise TestnetBackupError("backup allocation positions differ from the database")
    restored_path = None
    if restore_to is not None:
        restored_path = _materialize_verified_backup(
            artifact,
            restore_to,
            compressed=compressed,
            expected_checksum=raw["raw_checksum_sha256"] if compressed else checksum,
            expected_size=raw["raw_byte_length"] if compressed else size,
            expected_identity=identity,
            max_bytes=max_bytes,
        )
    return TestnetLocalBackup(
        "testnet-local-backup/v2" if compressed else _BACKUP_SCHEMA,
        backup_id,
        artifact,
        manifest_file,
        size,
        checksum,
        scope,
        campaign,
        generation,
        manifest_id,
        decision_sequence,
        positions,
        captured_at,
        "gzip" if compressed else "none",
        raw["raw_byte_length"] if compressed else None,
        raw["raw_checksum_sha256"] if compressed else None,
        restored_path,
    )


class TestnetReportLiveness(StrEnum):
    __test__ = False
    HEALTHY = "HEALTHY"
    QUIET_SYNCHRONIZED = "QUIET_SYNCHRONIZED"
    NO_HEARTBEAT = "NO_HEARTBEAT"
    HEARTBEAT_UNHEALTHY = "HEARTBEAT_UNHEALTHY"
    HEARTBEAT_STALE = "HEARTBEAT_STALE"
    SOURCE_UNSYNCHRONIZED = "SOURCE_UNSYNCHRONIZED"
    SOURCE_STALE = "SOURCE_STALE"


@dataclass(frozen=True, slots=True)
class TestnetReportLivenessResult:
    status: TestnetReportLiveness
    heartbeat_age: timedelta | None
    source_age: timedelta | None
    report_allowed: bool
    reason: str
    __test__ = False


def assess_testnet_report_liveness(
    *,
    now: DomainTime,
    heartbeat_at: DomainTime | None,
    heartbeat_healthy: bool,
    heartbeat_max_age: timedelta,
    source_observed_at: DomainTime | None,
    source_synchronized: bool,
    source_quiet: bool,
    source_max_age: timedelta,
) -> TestnetReportLivenessResult:
    """Keep reporter process health separate from whether a synchronized source is quiet."""
    if not isinstance(now, DomainTime):
        raise TypeError("liveness evaluation time must be DomainTime")
    if (
        type(heartbeat_healthy) is not bool
        or type(source_synchronized) is not bool
        or type(source_quiet) is not bool
    ):
        raise TypeError("liveness health and source flags must be booleans")
    for label, age in (("heartbeat", heartbeat_max_age), ("source", source_max_age)):
        if not isinstance(age, timedelta) or age <= timedelta(0):
            raise ValueError(f"{label} maximum age must be a positive duration")
    if heartbeat_at is not None and not isinstance(heartbeat_at, DomainTime):
        raise TypeError("heartbeat timestamp must be DomainTime or None")
    if source_observed_at is not None and not isinstance(source_observed_at, DomainTime):
        raise TypeError("source timestamp must be DomainTime or None")
    heartbeat_age = None if heartbeat_at is None else now.value - heartbeat_at.value
    source_age = None if source_observed_at is None else now.value - source_observed_at.value
    if heartbeat_age is not None and heartbeat_age < timedelta(0):
        raise ValueError("heartbeat timestamp is in the future")
    if source_age is not None and source_age < timedelta(0):
        raise ValueError("source observation timestamp is in the future")
    if heartbeat_age is None:
        status, reason = TestnetReportLiveness.NO_HEARTBEAT, "heartbeat_missing"
    elif not heartbeat_healthy:
        status, reason = TestnetReportLiveness.HEARTBEAT_UNHEALTHY, "heartbeat_reports_unhealthy"
    elif heartbeat_age > heartbeat_max_age:
        status, reason = TestnetReportLiveness.HEARTBEAT_STALE, "heartbeat_age_exceeded"
    elif not source_synchronized:
        status, reason = TestnetReportLiveness.SOURCE_UNSYNCHRONIZED, "source_not_synchronized"
    elif source_age is None:
        status, reason = TestnetReportLiveness.SOURCE_STALE, "source_observation_missing"
    elif source_age > source_max_age:
        status, reason = TestnetReportLiveness.SOURCE_STALE, "source_age_exceeded"
    elif source_quiet:
        status, reason = (
            TestnetReportLiveness.QUIET_SYNCHRONIZED,
            "quiet_source_is_current_and_synchronized",
        )
    else:
        status, reason = TestnetReportLiveness.HEALTHY, "heartbeat_and_source_current"
    allowed = status in (TestnetReportLiveness.HEALTHY, TestnetReportLiveness.QUIET_SYNCHRONIZED)
    return TestnetReportLivenessResult(status, heartbeat_age, source_age, allowed, reason)
