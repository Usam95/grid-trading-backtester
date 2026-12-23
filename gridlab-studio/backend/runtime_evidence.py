"""Read-only Studio access to operator-provisioned runtime evidence bundles.

The catalogue and content-addressed ZIPs are owned by the server operator.
Browser requests can select an entry and pin its digest, never supply a path.
"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sqlite3
from contextlib import closing
from tempfile import NamedTemporaryFile, TemporaryDirectory
from collections.abc import Mapping, Sequence
from pydantic import BaseModel

from gridlab.runtime.evidence_archive import (
    EvidenceBundleDependency,
    EvidenceRetentionClass,
    admit_evidence_bundle,
    build_evidence_bundle,
)

_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
_SHA = re.compile(r"[0-9a-f]{64}")
_MAX_BYTES = 64 * 1024 * 1024
_MAX_CATALOGUE = 1024 * 1024


class EvidenceRecipe(BaseModel):
    id: str
    sha256: str


class EvidenceBundle(EvidenceRecipe):
    bundle_id: str


def build_catalogue_bundle(
    *, entry_id: str, destination: Path, bundle_kind: str, source_authority: str,
    created_at: datetime, completeness: str, dependencies: Sequence[EvidenceBundleDependency],
    files: Mapping[str, bytes],
) -> dict[str, str]:
    """Provision one verified bundle from trusted server-owned evidence.

    The operator publishes the returned record in the catalogue after this
    succeeds. This function is deliberately unavailable to browser-supplied data.
    """
    if not _ID.fullmatch(entry_id):
        raise ValueError("invalid evidence identity")
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination) as directory:
        root = Path(directory)
        source = root / "bundle.zip"
        manifest = build_evidence_bundle(
            bundle_path=source, bundle_kind=bundle_kind, source_authority=source_authority,
            created_at=created_at, completeness=completeness, dependencies=dependencies, files=files,
        )
        if manifest.byte_length > _MAX_BYTES:
            raise ValueError("evidence exceeds size limit")
        entry = admit_evidence_bundle(
            bundle_path=source, cache_root=root / "cache",
            expected_checksum_sha256=manifest.checksum_sha256,
            cached_from_source="studio-runtime-catalogue", cached_at=created_at,
        )
        target = destination / (manifest.checksum_sha256 + ".zip")
        if target.exists():
            if hashlib.sha256(_read_regular(target, _MAX_BYTES)).hexdigest() != manifest.checksum_sha256:
                raise ValueError("existing evidence checksum mismatch")
        else:
            entry.bundle_path.replace(target)
    return {"id": entry_id, "sha256": manifest.checksum_sha256, "bundle_id": manifest.bundle_id}


def catalogue_path() -> Path:
    return Path(os.environ.get("GRIDLAB_EVIDENCE_CATALOGUE", ".studio/runtime-evidence/catalogue.json"))


def _recipes() -> dict[str, tuple[str, dict]]:
    """Read operator-owned recipes. Payload files are named by content digest."""
    try:
        raw = _read_regular(catalogue_path().parent / "recipes.json", _MAX_CATALOGUE)
    except FileNotFoundError:
        return {}
    rows = json.loads(raw)
    if not isinstance(rows, list):
        raise ValueError("invalid evidence recipes")
    recipes = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "id", "bundle_kind", "source_authority", "created_at", "completeness", "dependencies"
        } or not isinstance(row["id"], str) or not _ID.fullmatch(row["id"]) or row["id"] in recipes:
            raise ValueError("invalid evidence recipe")
        encoded = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        recipes[row["id"]] = (hashlib.sha256(encoded).hexdigest(), row)
    return recipes


def list_recipes() -> list[dict[str, str]]:
    return [{"id": key, "sha256": value[0]} for key, value in _recipes().items()]


def build_recipe(entry_id: str, expected_sha256: str) -> dict[str, str]:
    """Build and publish one pinned recipe while serializing catalogue writers."""
    if not _ID.fullmatch(entry_id) or not _SHA.fullmatch(expected_sha256):
        raise ValueError("invalid recipe identity")
    root = catalogue_path().parent
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "publication-lock.sqlite3", timeout=30)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        try:
            recipe = _recipes().get(entry_id)
            if recipe is None:
                raise KeyError(entry_id)
            digest, row = recipe
            if digest != expected_sha256:
                raise ValueError("recipe identity changed")
            records = _catalogue_records()
            existing = next((record for record in records if record["id"] == entry_id), None)
            if existing is not None:
                if existing.get("recipe_sha256") != digest:
                    raise ValueError("bundle id already published")
                verified_bundle(entry_id, existing["sha256"])
                return {key: existing[key] for key in ("id", "sha256", "bundle_id")}
            dependencies = []
            files = {}
            total = 0
            if not isinstance(row["dependencies"], list) or not row["dependencies"]:
                raise ValueError("invalid recipe dependencies")
            for item in row["dependencies"]:
                required = {
                    "schema_version", "content_identity", "schema_identity", "byte_length",
                    "checksum_sha256", "source_authority", "retention_class", "hold_status",
                    "causal_complete", "materialized"
                }
                if not isinstance(item, dict) or set(item) not in (required, required | {"reason_not_materialized"}):
                    raise ValueError("invalid recipe dependency")
                dep = EvidenceBundleDependency(**(item | {
                    "retention_class": EvidenceRetentionClass(item["retention_class"])
                }))
                checksum = dep.checksum_sha256
                if (not _SHA.fullmatch(checksum) or dep.content_identity != "sha256:" + checksum
                        or dep.materialized is not True or dep.causal_complete is not True):
                    raise ValueError("invalid recipe dependency identity")
                total += dep.byte_length
                if total > _MAX_BYTES:
                    raise ValueError("recipe exceeds size limit")
                data = _read_regular(root / "objects" / (checksum + ".parquet"), _MAX_BYTES)
                if len(data) != dep.byte_length or hashlib.sha256(data).hexdigest() != checksum:
                    raise ValueError("recipe object checksum mismatch")
                dependencies.append(dep)
                files[checksum + ".parquet"] = data
            created = datetime.fromisoformat(row["created_at"])
            record = build_catalogue_bundle(
                entry_id=entry_id, destination=root, bundle_kind=row["bundle_kind"],
                source_authority=row["source_authority"], created_at=created,
                completeness=row["completeness"], dependencies=dependencies, files=files,
            )
            records.append(record | {"recipe_sha256": digest})
            encoded = json.dumps(records, sort_keys=True).encode()
            if len(encoded) > _MAX_CATALOGUE:
                raise ValueError("catalogue exceeds size limit")
            staged = NamedTemporaryFile(dir=root, delete=False)
            path = Path(staged.name)
            try:
                with staged:
                    staged.write(encoded)
                    staged.flush()
                    os.fsync(staged.fileno())
                path.replace(catalogue_path())
            finally:
                path.unlink(missing_ok=True)
            return record
        finally:
            lock.rollback()


def _read_regular(path: Path, limit: int) -> bytes:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("evidence file must be regular")
    with path.open("rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("evidence file must be regular")
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("evidence exceeds size limit")
    return data


def _catalogue_records() -> list[dict[str, str]]:
    try:
        raw = _read_regular(catalogue_path(), _MAX_CATALOGUE)
    except FileNotFoundError:
        return []
    records = json.loads(raw)
    if not isinstance(records, list):
        raise ValueError("invalid evidence catalogue")
    result = []
    seen = set()
    for record in records:
        if not isinstance(record, dict) or set(record) not in (
            {"id", "sha256", "bundle_id"}, {"id", "sha256", "bundle_id", "recipe_sha256"}
        ):
            raise ValueError("invalid evidence catalogue entry")
        if not all(isinstance(value, str) for value in record.values()):
            raise ValueError("invalid evidence catalogue entry")
        if (not _ID.fullmatch(record["id"]) or not _SHA.fullmatch(record["sha256"])
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", record["bundle_id"])
                or ("recipe_sha256" in record and not _SHA.fullmatch(record["recipe_sha256"]))
                or record["id"] in seen):
            raise ValueError("invalid evidence catalogue identity")
        seen.add(record["id"])
        result.append(dict(record))
    return result


def list_bundles() -> list[dict[str, str]]:
    """Return only public catalogue metadata. An absent catalogue is empty."""
    return [{key: row[key] for key in ("id", "sha256", "bundle_id")} for row in _catalogue_records()]


def verified_bundle(bundle_id: str, expected_sha256: str) -> bytes:
    """Verify a private snapshot with the canonical archive admission boundary."""
    if not _ID.fullmatch(bundle_id) or not _SHA.fullmatch(expected_sha256):
        raise ValueError("invalid evidence identity")
    record = next((row for row in list_bundles() if row["id"] == bundle_id), None)
    if record is None:
        raise KeyError(bundle_id)
    if record["sha256"] != expected_sha256:
        raise ValueError("catalogue checksum changed")
    data = _read_regular(catalogue_path().parent / (expected_sha256 + ".zip"), _MAX_BYTES)
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError("bundle checksum mismatch")
    # Verify the exact bytes that will be returned, independent of source changes.
    with TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / "source.zip"
        source.write_bytes(data)
        entry = admit_evidence_bundle(
            bundle_path=source, cache_root=root / "cache",
            expected_checksum_sha256=expected_sha256,
            cached_from_source="studio-runtime-catalogue", cached_at=datetime.now(timezone.utc),
        )
        if entry.bundle_id != record["bundle_id"]:
            raise ValueError("bundle identity mismatch")
    return data
