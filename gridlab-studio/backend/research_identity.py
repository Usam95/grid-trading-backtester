"""Backend-owned provenance for reusable research evidence.

The search cache is an exact-evidence cache, not a package-version cache.  A
reusable result therefore carries the source tree, dependency lock, evidence
schema, and selected canonical execution implementation that produced it.
This module keeps that calculation independent from the search planner so
workers, artifact publication, and status projections use the same identity.
"""

from __future__ import annotations

import hashlib
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from gridlab.canonical._identity import content_identity
from gridlab.engine.compiled import ExecutionProvenance


RESEARCH_BUILD_PROVENANCE_SCHEMA = "research-build-provenance/v1"
_LOCKFILES = (
    Path("uv.lock"),
    Path("gridlab-studio/frontend-typed/pnpm-lock.yaml"),
    Path("gridlab-studio/frontend-research-v2/pnpm-lock.yaml"),
)
_UNSET = object()


@dataclass(frozen=True, slots=True)
class ResearchBuildProvenanceData:
    """The immutable identity envelope admitted for one evidence build."""

    build_identity: str
    source_revision: str | None
    source_status: str
    source_tree_identity: str | None
    dependency_lock_identity: str | None
    evidence_schema_identity: str
    execution_identity: str | None
    execution: Mapping[str, Any]
    portable_reuse: bool
    limitations: tuple[str, ...]
    schema_version: str = RESEARCH_BUILD_PROVENANCE_SCHEMA

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "build_identity": self.build_identity,
            "source_revision": self.source_revision,
            "source_status": self.source_status,
            "source_tree_identity": self.source_tree_identity,
            "dependency_lock_identity": self.dependency_lock_identity,
            "evidence_schema_identity": self.evidence_schema_identity,
            "execution_identity": self.execution_identity,
            "execution": dict(self.execution),
            "portable_reuse": self.portable_reuse,
            "limitations": list(self.limitations),
        }


def _run_git(root: Path, *args: str) -> bytes | None:
    try:
        return subprocess.check_output(
            ["git", *args], cwd=root, stderr=subprocess.DEVNULL
        )
    except (OSError, subprocess.CalledProcessError):
        return None


def _source_inputs(root: Path) -> tuple[str | None, str, str | None]:
    revision_bytes = _run_git(root, "rev-parse", "HEAD")
    status_bytes = _run_git(root, "status", "--porcelain=v1", "--untracked-files=all")
    diff_bytes = _run_git(root, "diff", "--binary", "HEAD")
    if revision_bytes is None or status_bytes is None:
        return None, "unavailable", None

    revision = revision_bytes.decode(errors="replace").strip() or None
    status_text = status_bytes.decode(errors="replace")
    status = "dirty" if status_text else "clean"
    untracked = [
        line[3:]
        for line in status_text.splitlines()
        if line.startswith("?? ") and len(line) > 3
    ]
    untracked_hashes: dict[str, str] = {}
    for relative in sorted(untracked):
        path = root / relative
        try:
            if path.is_file():
                untracked_hashes[relative] = hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
        except OSError:
            untracked_hashes[relative] = "unreadable"
    tree_identity = content_identity(
        "research-source-tree/v1",
        {
            "revision": revision,
            "status": status,
            "tracked_diff": hashlib.sha256(diff_bytes or b"").hexdigest(),
            "untracked": untracked_hashes,
        },
    )
    return revision, status, tree_identity


def _dependency_lock_identity(root: Path) -> tuple[str | None, tuple[str, ...]]:
    entries: dict[str, str] = {}
    missing: list[str] = []
    for relative in _LOCKFILES:
        path = root / relative
        try:
            entries[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            missing.append(relative.as_posix())
    if missing:
        return None, tuple(missing)
    return content_identity("research-capacity-dependencies/v1", entries), ()


def build_research_build_provenance(
    *,
    repository_root: str | Path | None = None,
    source_revision: str | None | object = _UNSET,
    source_status: str | None | object = _UNSET,
    source_tree_identity: str | None | object = _UNSET,
    dependency_lock_identity: str | None | object = _UNSET,
    evidence_schema_identity: str,
    execution_provenance: ExecutionProvenance | None,
    engine_identity: str,
    base_build_identity: str,
) -> ResearchBuildProvenanceData:
    """Build the exact reusable-evidence identity.

    Explicit identity values are accepted for deterministic tests and for
    callers that already performed admission.  Omitted values are resolved
    from the repository containing the backend package.
    """
    root = (
        Path(repository_root)
        if repository_root is not None
        else Path(__file__).resolve().parents[2]
    )
    resolved_revision, resolved_status, resolved_tree = _source_inputs(root)
    resolved_dependency, missing_locks = _dependency_lock_identity(root)
    if source_revision is _UNSET:
        source_revision = resolved_revision
    if source_status is _UNSET:
        source_status = resolved_status
    if source_tree_identity is _UNSET:
        source_tree_identity = resolved_tree
    if dependency_lock_identity is _UNSET:
        dependency_lock_identity = resolved_dependency

    # The sentinel above distinguishes omission from an explicitly supplied
    # value. Reject malformed explicit identity inputs before hashing them.
    if source_revision is not None and not isinstance(source_revision, str):
        raise TypeError("source_revision must be a string or None")
    if not isinstance(source_status, str):
        raise TypeError("source_status must be a string")
    if source_tree_identity is not None and not isinstance(source_tree_identity, str):
        raise TypeError("source_tree_identity must be a string or None")
    if dependency_lock_identity is not None and not isinstance(
        dependency_lock_identity, str
    ):
        raise TypeError("dependency_lock_identity must be a string or None")

    execution_payload: dict[str, Any] = {}
    execution_identity: str | None = None
    if execution_provenance is not None:
        execution_payload = execution_provenance.as_dict()
        execution_identity = execution_provenance.identity

    limitations: list[str] = []
    if source_status != "clean":
        limitations.append(
            "source identity is dirty or unavailable; evidence is not portable"
        )
    if source_revision is None:
        limitations.append("source revision is unavailable")
    if dependency_lock_identity is None:
        missing = ", ".join(missing_locks) if missing_locks else "declared lockfiles"
        limitations.append(f"dependency lock identity is unavailable: {missing}")
    if execution_identity is None:
        limitations.append("selected execution implementation identity is unavailable")
    if not evidence_schema_identity:
        limitations.append("evidence schema identity is unavailable")

    build_identity = content_identity(
        "research-build-identity/v1",
        {
            "engine_identity": engine_identity,
            "base_build_identity": base_build_identity,
            "source_revision": source_revision,
            "source_status": source_status,
            "source_tree_identity": source_tree_identity,
            "dependency_lock_identity": dependency_lock_identity,
            "evidence_schema_identity": evidence_schema_identity,
            "execution_identity": execution_identity,
            "execution_implementation": {
                key: execution_payload.get(key)
                for key in (
                    "schema_version",
                    "selected_path",
                    "kernel_version",
                    "feature_matrix",
                    "execution_scope",
                    "implementation_identity",
                )
                if key in execution_payload
            },
        },
    )
    portable_reuse = (
        source_status == "clean"
        and source_revision is not None
        and dependency_lock_identity is not None
        and execution_identity is not None
        and bool(evidence_schema_identity)
    )
    return ResearchBuildProvenanceData(
        build_identity=build_identity,
        source_revision=source_revision,
        source_status=source_status or "unavailable",
        source_tree_identity=source_tree_identity,
        dependency_lock_identity=dependency_lock_identity,
        evidence_schema_identity=evidence_schema_identity,
        execution_identity=execution_identity,
        execution=execution_payload,
        portable_reuse=portable_reuse,
        limitations=tuple(limitations),
    )
