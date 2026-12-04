"""Durable registry that issues verified cross-research inventory coverage proofs.

The caller supplies a source-adapter coverage attestation, not just records.
All six declared source families must be enumerated and legacy/source ambiguity
must be zero before a registry snapshot can carry a complete-family proof.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Iterable

from backend.research_performance_exposure import (
    PerformanceExposureLedger,
    PerformanceInspection,
    PerformanceInventoryCoverage,
    build_performance_exposure_ledger,
    _issue_performance_coverage_proof,
    _inspection_content_identity,
)


class PerformanceExposureRegistry:
    """SQLite-backed inventory snapshots on the existing Studio connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._connection.execute(
            """CREATE TABLE IF NOT EXISTS studio_performance_exposure_scopes (
                scope_identity TEXT PRIMARY KEY,
                inventory_identity TEXT NOT NULL,
                coverage_json TEXT NOT NULL,
                expected_json TEXT NOT NULL DEFAULT '[]',
                records_json TEXT NOT NULL,
                proof_identity TEXT
            )"""
        )
        columns = {
            row[1]
            for row in self._connection.execute(
                "PRAGMA table_info(studio_performance_exposure_scopes)"
            )
        }
        if "expected_json" not in columns:
            self._connection.execute(
                "ALTER TABLE studio_performance_exposure_scopes "
                "ADD COLUMN expected_json TEXT NOT NULL DEFAULT '[]'"
            )
        self._connection.execute(
            """CREATE TABLE IF NOT EXISTS studio_performance_exposure_snapshots (
                snapshot_identity TEXT PRIMARY KEY,
                scope_identity TEXT NOT NULL,
                inventory_identity TEXT NOT NULL,
                coverage_json TEXT NOT NULL,
                expected_json TEXT NOT NULL,
                records_json TEXT NOT NULL,
                proof_identity TEXT
            )"""
        )
        self._connection.execute(
            """CREATE INDEX IF NOT EXISTS studio_performance_exposure_snapshots_scope_idx
               ON studio_performance_exposure_snapshots(scope_identity, snapshot_identity)"""
        )
        self._connection.execute(
            """CREATE TABLE IF NOT EXISTS studio_performance_exposure_active (
                scope_identity TEXT PRIMARY KEY,
                snapshot_identity TEXT NOT NULL
            )"""
        )
        snapshot_columns = {
            row[1]
            for row in self._connection.execute(
                "PRAGMA table_info(studio_performance_exposure_snapshots)"
            )
        }
        if "reasons_json" not in snapshot_columns:
            self._connection.execute(
                "ALTER TABLE studio_performance_exposure_snapshots "
                "ADD COLUMN reasons_json TEXT NOT NULL DEFAULT '[]'"
            )

    def record_inventory(
        self,
        *,
        scope_identity: str,
        coverage: PerformanceInventoryCoverage,
        expected_inspection_ids: Iterable[str],
        records: Iterable[PerformanceInspection],
    ) -> PerformanceExposureLedger:
        """Atomically persist one enumeration and return its verified snapshot.

        A complete proof is issued only when source coverage is complete and
        the record IDs exactly match the declared inventory. Unknown rows are
        retained as evidence and necessarily keep the snapshot incomplete.
        """
        if not isinstance(scope_identity, str) or not scope_identity.strip():
            raise ValueError("performance exposure scope identity is required")
        expected = tuple(sorted(expected_inspection_ids))
        rows = tuple(records)
        if len(set(expected)) != len(expected):
            raise ValueError(
                "declared performance inventory contains duplicate identities"
            )
        if len({row.inspection_id for row in rows}) != len(rows):
            raise ValueError(
                "performance exposure ledger contains duplicate inspection identities"
            )
        records_payload = json.loads(
            json.dumps(
                [
                    _record_json(row)
                    for row in sorted(rows, key=lambda x: x.inspection_id)
                ],
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        coverage_payload = {
            "policy_version": coverage.policy_version,
            "source_identities": coverage.source_identities,
            "unresolved_legacy_count": coverage.unresolved_legacy_count,
            "unresolved_source_count": coverage.unresolved_source_count,
            "reviewer_identity": coverage.reviewer_identity,
            "reviewed_at": coverage.reviewed_at,
            "reviewed_inventory_identity": coverage.reviewed_inventory_identity,
        }
        coverage_json = json.dumps(
            coverage_payload, sort_keys=True, separators=(",", ":")
        )
        proof = None
        covered = tuple(
            row.inspection_id for row in sorted(rows, key=lambda x: x.inspection_id)
        )
        if (
            coverage.is_complete
            and covered == expected
            and not any(
                row.state == "unknown" or row.lineage_state == "unknown" for row in rows
            )
        ):
            proof = _issue_performance_coverage_proof(
                scope_identity, coverage.identity, expected, covered, rows
            )
        reasons = []
        if not coverage.is_complete:
            reasons.append(
                "authoritative inventory coverage is incomplete or contains unresolved legacy history"
            )
        if covered != expected:
            reasons.append(
                "declared performance inventory is not exactly covered by durable inspection records"
            )
        if any(
            row.state == "unknown" or row.lineage_state == "unknown" for row in rows
        ):
            reasons.append("legacy or unresolved performance inspection history exists")
        self._connection.execute("SAVEPOINT performance_exposure_snapshot")
        try:
            self._promote_legacy_snapshot(scope_identity)
            snapshot = PerformanceExposureLedger(
                records=rows,
                scope_identity=scope_identity,
                coverage_proof=proof,
                unknown_reasons=tuple(reasons),
            )
            snapshot_identity = snapshot.snapshot_identity
            existing = self._snapshot_payload(snapshot_identity)
            if existing is not None:
                if existing[:6] != (
                    scope_identity,
                    coverage.identity,
                    coverage_json,
                    json.dumps(expected, separators=(",", ":")),
                    json.dumps(records_payload, sort_keys=True, separators=(",", ":")),
                    proof.identity if proof else None,
                ):
                    raise ValueError(
                        "exposure snapshot identity collides with different contents"
                    )
                # Retrying an older identical registration is idempotent and
                # never moves the active pointer backwards.
                self._connection.execute(
                    "RELEASE SAVEPOINT performance_exposure_snapshot"
                )
                return self.resolve_snapshot(snapshot_identity)
            active = self._active_snapshot_identity(scope_identity)
            if active is not None:
                previous = self._snapshot_payload(active)
                if previous is None:
                    raise ValueError(
                        "active performance exposure snapshot is malformed"
                    )
                _validate_monotonic_snapshot(previous, expected, records_payload)
            self._connection.execute(
                """INSERT INTO studio_performance_exposure_snapshots
               (snapshot_identity, scope_identity, inventory_identity, coverage_json,
                expected_json, records_json, proof_identity, reasons_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot_identity,
                    scope_identity,
                    coverage.identity,
                    coverage_json,
                    json.dumps(expected, separators=(",", ":")),
                    json.dumps(records_payload, sort_keys=True, separators=(",", ":")),
                    proof.identity if proof else None,
                    json.dumps(reasons, separators=(",", ":")),
                ),
            )
            self._connection.execute(
                "INSERT INTO studio_performance_exposure_active(scope_identity,snapshot_identity) "
                "VALUES (?, ?) ON CONFLICT(scope_identity) DO UPDATE SET snapshot_identity=excluded.snapshot_identity",
                (scope_identity, snapshot_identity),
            )
            # Keep the original table as a compatibility mirror of the first
            # snapshot; append-only history lives in the versioned table.
            self._connection.execute(
                "INSERT OR IGNORE INTO studio_performance_exposure_scopes "
                "(scope_identity, inventory_identity, coverage_json, expected_json, records_json, proof_identity) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    scope_identity,
                    coverage.identity,
                    coverage_json,
                    json.dumps(expected, separators=(",", ":")),
                    json.dumps(records_payload, sort_keys=True, separators=(",", ":")),
                    proof.identity if proof else None,
                ),
            )
            self._connection.execute("RELEASE SAVEPOINT performance_exposure_snapshot")
        except Exception:
            self._connection.execute(
                "ROLLBACK TO SAVEPOINT performance_exposure_snapshot"
            )
            self._connection.execute("RELEASE SAVEPOINT performance_exposure_snapshot")
            raise
        return self.resolve_snapshot(snapshot_identity)

    def resolve(self, scope_identity: str) -> PerformanceExposureLedger:
        active = self._active_snapshot_identity(scope_identity)
        if active is not None:
            return self.resolve_snapshot(active)
        # Backward compatibility for rows written by the earlier single-row
        # registry; a later append promotes this payload without discarding it.
        row = self._connection.execute(
            "SELECT inventory_identity, coverage_json, expected_json, records_json, proof_identity "
            "FROM studio_performance_exposure_scopes WHERE scope_identity = ?",
            (scope_identity,),
        ).fetchone()
        if row is None:
            return build_performance_exposure_ledger(
                (),
                unknown_reasons=("durable performance inventory scope is unavailable",),
            )
        (
            inventory_identity,
            coverage_json,
            expected_json,
            records_json,
            proof_identity,
        ) = row
        try:
            coverage_data = json.loads(coverage_json)
            expected = tuple(json.loads(expected_json))
            coverage = PerformanceInventoryCoverage(
                policy_version=coverage_data["policy_version"],
                source_identities=tuple(
                    tuple(value) for value in coverage_data["source_identities"]
                ),
                unresolved_legacy_count=coverage_data["unresolved_legacy_count"],
                unresolved_source_count=coverage_data["unresolved_source_count"],
                reviewer_identity=coverage_data.get("reviewer_identity"),
                reviewed_at=coverage_data.get("reviewed_at"),
                reviewed_inventory_identity=coverage_data.get(
                    "reviewed_inventory_identity"
                ),
            )
            records = tuple(
                _record_from_json(value) for value in json.loads(records_json)
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return build_performance_exposure_ledger(
                (),
                scope_identity=scope_identity,
                unknown_reasons=(
                    "durable performance inventory snapshot is malformed",
                ),
            )
        # Re-derive inventory identity from persisted source coverage. A stale
        # or edited proof never survives a mismatch with the durable records.
        if coverage.identity != inventory_identity:
            return build_performance_exposure_ledger(
                records,
                scope_identity=scope_identity,
                unknown_reasons=("durable performance inventory attestation is stale",),
            )
        covered = tuple(sorted(record.inspection_id for record in records))
        proof = None
        if proof_identity:
            proof_payload = {
                "scope": scope_identity,
                "inventory": inventory_identity,
                "expected": expected,
                "covered": covered,
                "records": _inspection_content_identity(records),
            }
            digest = hashlib.sha256(
                json.dumps(
                    proof_payload, sort_keys=True, separators=(",", ":")
                ).encode()
            ).hexdigest()
            if (
                digest == proof_identity
                and coverage.is_complete
                and expected == covered
            ):
                proof = _issue_performance_coverage_proof(
                    scope_identity, inventory_identity, expected, covered, records
                )
        reasons = (
            ()
            if proof
            else ("durable performance inventory lacks valid complete coverage proof",)
        )
        return PerformanceExposureLedger(records, scope_identity, proof, reasons)

    def resolve_snapshot(self, snapshot_identity: str) -> PerformanceExposureLedger:
        row = self._snapshot_payload(snapshot_identity)
        if row is None:
            return build_performance_exposure_ledger(
                (),
                unknown_reasons=(
                    "durable performance exposure snapshot is unavailable",
                ),
            )
        (
            scope_identity,
            inventory_identity,
            coverage_json,
            expected_json,
            records_json,
            proof_identity,
            reasons_json,
        ) = row
        return self._resolve_payload(
            scope_identity,
            inventory_identity,
            coverage_json,
            expected_json,
            records_json,
            proof_identity,
            reasons_json,
        )

    def _active_snapshot_identity(self, scope_identity: str) -> str | None:
        row = self._connection.execute(
            "SELECT snapshot_identity FROM studio_performance_exposure_active WHERE scope_identity = ?",
            (scope_identity,),
        ).fetchone()
        return str(row[0]) if row else None

    def _snapshot_payload(self, snapshot_identity: str):
        return self._connection.execute(
            "SELECT scope_identity, inventory_identity, coverage_json, expected_json, records_json, proof_identity, reasons_json "
            "FROM studio_performance_exposure_snapshots WHERE snapshot_identity = ?",
            (snapshot_identity,),
        ).fetchone()

    def _promote_legacy_snapshot(self, scope_identity: str) -> None:
        if self._active_snapshot_identity(scope_identity) is not None:
            return
        row = self._connection.execute(
            "SELECT inventory_identity, coverage_json, expected_json, records_json, proof_identity "
            "FROM studio_performance_exposure_scopes WHERE scope_identity = ?",
            (scope_identity,),
        ).fetchone()
        if row is None:
            return
        (
            inventory_identity,
            coverage_json,
            expected_json,
            records_json,
            proof_identity,
        ) = row
        try:
            records = tuple(
                _record_from_json(value) for value in json.loads(records_json)
            )
            expected = tuple(json.loads(expected_json))
            coverage_data = json.loads(coverage_json)
            coverage = PerformanceInventoryCoverage(
                policy_version=coverage_data["policy_version"],
                source_identities=tuple(
                    tuple(value) for value in coverage_data["source_identities"]
                ),
                unresolved_legacy_count=coverage_data["unresolved_legacy_count"],
                unresolved_source_count=coverage_data["unresolved_source_count"],
                reviewer_identity=coverage_data.get("reviewer_identity"),
                reviewed_at=coverage_data.get("reviewed_at"),
                reviewed_inventory_identity=coverage_data.get(
                    "reviewed_inventory_identity"
                ),
            )
            proof = None
            if (
                proof_identity
                and coverage.is_complete
                and expected == tuple(sorted(r.inspection_id for r in records))
            ):
                candidate_proof = _issue_performance_coverage_proof(
                    scope_identity, inventory_identity, expected, expected, records
                )
                if candidate_proof.identity == proof_identity:
                    proof = candidate_proof
            reasons = []
            covered = tuple(sorted(record.inspection_id for record in records))
            if not coverage.is_complete:
                reasons.append(
                    "authoritative inventory coverage is incomplete or contains unresolved legacy history"
                )
            if covered != expected:
                reasons.append(
                    "declared performance inventory is not exactly covered by durable inspection records"
                )
            if any(
                record.state == "unknown" or record.lineage_state == "unknown"
                for record in records
            ):
                reasons.append(
                    "legacy or unresolved performance inspection history exists"
                )
            ledger = PerformanceExposureLedger(
                records,
                scope_identity,
                proof,
                tuple(reasons) if not proof else (),
            )
            snapshot_identity = ledger.snapshot_identity
            self._connection.execute(
                "INSERT OR IGNORE INTO studio_performance_exposure_snapshots "
                "(snapshot_identity, scope_identity, inventory_identity, coverage_json, expected_json, records_json, proof_identity, reasons_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    snapshot_identity,
                    scope_identity,
                    inventory_identity,
                    coverage_json,
                    expected_json,
                    records_json,
                    proof.identity if proof else None,
                    json.dumps(ledger.unknown_reasons, separators=(",", ":")),
                ),
            )
            self._connection.execute(
                "INSERT INTO studio_performance_exposure_active(scope_identity,snapshot_identity) VALUES (?,?)",
                (scope_identity, snapshot_identity),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            raise ValueError("legacy performance exposure scope cannot be promoted")

    def _resolve_payload(
        self,
        scope_identity,
        inventory_identity,
        coverage_json,
        expected_json,
        records_json,
        proof_identity,
        reasons_json,
    ):
        try:
            coverage_data = json.loads(coverage_json)
            expected = tuple(json.loads(expected_json))
            coverage = PerformanceInventoryCoverage(
                policy_version=coverage_data["policy_version"],
                source_identities=tuple(
                    tuple(value) for value in coverage_data["source_identities"]
                ),
                unresolved_legacy_count=coverage_data["unresolved_legacy_count"],
                unresolved_source_count=coverage_data["unresolved_source_count"],
                reviewer_identity=coverage_data.get("reviewer_identity"),
                reviewed_at=coverage_data.get("reviewed_at"),
                reviewed_inventory_identity=coverage_data.get(
                    "reviewed_inventory_identity"
                ),
            )
            records = tuple(
                _record_from_json(value) for value in json.loads(records_json)
            )
            stored_reasons = tuple(json.loads(reasons_json))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return build_performance_exposure_ledger(
                (),
                scope_identity=scope_identity,
                unknown_reasons=(
                    "durable performance inventory snapshot is malformed",
                ),
            )
        if coverage.identity != inventory_identity:
            return build_performance_exposure_ledger(
                records,
                scope_identity=scope_identity,
                unknown_reasons=("durable performance inventory attestation is stale",),
            )
        covered = tuple(sorted(record.inspection_id for record in records))
        proof = None
        if proof_identity:
            proof_payload = {
                "scope": scope_identity,
                "inventory": inventory_identity,
                "expected": expected,
                "covered": covered,
                "records": _inspection_content_identity(records),
            }
            digest = hashlib.sha256(
                json.dumps(
                    proof_payload, sort_keys=True, separators=(",", ":")
                ).encode()
            ).hexdigest()
            if (
                digest == proof_identity
                and coverage.is_complete
                and expected == covered
            ):
                proof = _issue_performance_coverage_proof(
                    scope_identity, inventory_identity, expected, covered, records
                )
        reasons = (
            ()
            if proof
            else (
                stored_reasons
                or (
                    "durable performance inventory lacks valid complete coverage proof",
                )
            )
        )
        return PerformanceExposureLedger(records, scope_identity, proof, reasons)

    def coverage_for_scope(
        self, scope_identity: str
    ) -> PerformanceInventoryCoverage | None:
        """Return the immutable coverage metadata bound to one stored scope."""
        active = self._active_snapshot_identity(scope_identity)
        if active is not None:
            snapshot = self._snapshot_payload(active)
            return self._coverage_from_json(snapshot[2]) if snapshot else None
        row = self._connection.execute(
            "SELECT coverage_json FROM studio_performance_exposure_scopes WHERE scope_identity = ?",
            (scope_identity,),
        ).fetchone()
        if row is None:
            return None
        return self._coverage_from_json(row[0])

    def _coverage_from_json(self, payload):
        try:
            value = json.loads(payload)
            return PerformanceInventoryCoverage(
                policy_version=value["policy_version"],
                source_identities=tuple(
                    tuple(item) for item in value["source_identities"]
                ),
                unresolved_legacy_count=value["unresolved_legacy_count"],
                unresolved_source_count=value["unresolved_source_count"],
                reviewer_identity=value.get("reviewer_identity"),
                reviewed_at=value.get("reviewed_at"),
                reviewed_inventory_identity=value.get("reviewed_inventory_identity"),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None


def _record_json(row: PerformanceInspection) -> dict:
    return {
        "inspection_id": row.inspection_id,
        "configuration_identity": row.configuration_identity,
        "research_job_id": row.research_job_id,
        "result_identity": row.result_identity,
        "state": row.state,
        "lineage_state": row.lineage_state,
        "source_identities": row.source_identities,
        "unknown_reason": row.unknown_reason,
    }


def _validate_monotonic_snapshot(previous, expected, records_payload) -> None:
    previous_expected = set(json.loads(previous[3]))
    next_expected = set(expected)
    if not previous_expected.issubset(next_expected):
        raise ValueError(
            "performance inventory cannot shrink previously declared inspection identities"
        )
    previous_records = {row["inspection_id"]: row for row in json.loads(previous[4])}
    next_records = {row["inspection_id"]: row for row in records_payload}
    if not set(previous_records).issubset(next_records):
        raise ValueError(
            "performance inventory cannot delete previously recorded inspections"
        )
    for inspection_id, old in previous_records.items():
        new = next_records[inspection_id]
        if old == new:
            continue
        old_unknown = (
            old.get("state") == "unknown" or old.get("lineage_state") == "unknown"
        )
        if not old_unknown:
            raise ValueError(
                f"known performance inspection {inspection_id} is immutable"
            )
        for field in ("configuration_identity", "result_identity", "research_job_id"):
            old_value = old.get(field)
            if isinstance(old_value, str) and old_value and new.get(field) != old_value:
                raise ValueError(
                    f"review resolution for {inspection_id} cannot replace prior {field}"
                )
        if not set(old.get("source_identities") or ()).issubset(
            new.get("source_identities") or ()
        ):
            raise ValueError(
                f"review resolution for {inspection_id} must retain prior source identities"
            )
        new_resolved = (
            new.get("state") != "unknown" and new.get("lineage_state") == "known"
        )
        if not new_resolved:
            raise ValueError(
                f"unknown performance inspection {inspection_id} may only be upgraded to resolved lineage"
            )


def _record_from_json(value: dict) -> PerformanceInspection:
    return PerformanceInspection(**value)
