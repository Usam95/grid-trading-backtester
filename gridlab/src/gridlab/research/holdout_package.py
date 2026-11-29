"""Sealed holdout evaluation and paper-candidate package lifecycle.

The research boundary evaluates the minute and event paths as one indivisible
bundle.  Package admission is deliberately separate from any Paper runtime
authority.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Mapping

from gridlab.research.execution_policy import (
    CONSERVATIVE_FILL_MODE,
    conservative_execution_policy,
    declared_fill_mode,
    require_conservative_fill_mode,
)


REQUIRED_FREEZE_IDENTITIES = frozenset(
    {
        "adaptation_policy",
        "grid_epoch_semantics",
        "selection_procedure",
        "code",
        "schemas",
        "minute_dataset",
        "event_dataset",
        "costs",
        "venue_rules",
        "minute_execution",
        "event_execution",
        "thresholds",
        "seeds",
    }
)


def _identity(schema: str, value: object) -> str:
    raw = json.dumps(
        {"schema": schema, "value": value},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode()
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _decimal(value: object, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be a source-exact decimal") from exc
    if not result.is_finite():
        raise ValueError(f"{field} must be finite")
    return result


def _time(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 time") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class HoldoutFreeze:
    schema: str
    freeze_id: str
    family_id: str
    candidate_id: str
    identities: Mapping[str, str]
    fill_mode: str
    holdout_start: datetime
    holdout_end_exclusive: datetime

    @classmethod
    def create(
        cls,
        *,
        family_id: str,
        candidate_id: str,
        identities: Mapping[str, str],
        fill_mode: str = CONSERVATIVE_FILL_MODE,
        holdout_start: str,
        holdout_end_exclusive: str,
    ) -> HoldoutFreeze:
        if not family_id or not candidate_id:
            raise ValueError("family and candidate identities are required")
        if set(identities) != REQUIRED_FREEZE_IDENTITIES:
            missing = sorted(REQUIRED_FREEZE_IDENTITIES - set(identities))
            extra = sorted(set(identities) - REQUIRED_FREEZE_IDENTITIES)
            raise ValueError(f"freeze identities are incomplete: missing={missing}, extra={extra}")
        if any(not value for value in identities.values()):
            raise ValueError("freeze identities cannot be empty")
        fill_mode = require_conservative_fill_mode(fill_mode)
        start = _time(holdout_start, "holdout_start")
        end = _time(holdout_end_exclusive, "holdout_end_exclusive")
        if end <= start:
            raise ValueError("holdout end must follow its start")
        if (
            end.year != start.year + 1
            or end.month != start.month
            or end.day != start.day
            or end.time() != start.time()
        ):
            raise ValueError("holdout must contain exactly 12 consecutive months")
        payload = {
            "family_id": family_id,
            "candidate_id": candidate_id,
            "identities": dict(sorted(identities.items())),
            "execution_policy": conservative_execution_policy(),
            "holdout_start": start,
            "holdout_end_exclusive": end,
        }
        return cls(
            schema="holdout-freeze/v1",
            freeze_id=_identity("holdout-freeze/v1", payload),
            family_id=family_id,
            candidate_id=candidate_id,
            identities=MappingProxyType(dict(sorted(identities.items()))),
            fill_mode=fill_mode,
            holdout_start=start,
            holdout_end_exclusive=end,
        )


@dataclass(frozen=True, slots=True)
class HoldoutPathResult:
    fill_mode: str
    net_return: Decimal
    max_drawdown: Decimal
    fills: int
    cycles: int
    active_months: int
    realized_cycle_result: Decimal
    ending_inventory: Decimal
    costs: Decimal
    decisions: int
    risk_passed: bool
    accounting_passed: bool
    data_passed: bool
    replay_fingerprint: str

    @classmethod
    def create(
        cls,
        *,
        net_return: object,
        max_drawdown: object,
        fills: int,
        cycles: int,
        active_months: int,
        realized_cycle_result: object,
        ending_inventory: object,
        costs: object,
        decisions: int,
        risk_passed: bool,
        accounting_passed: bool,
        data_passed: bool,
        replay_fingerprint: str,
        fill_mode: str,
    ) -> HoldoutPathResult:
        counts = (fills, cycles, active_months, decisions)
        if any(isinstance(value, bool) or value < 0 for value in counts):
            raise ValueError("holdout counts must be non-negative integers")
        if not replay_fingerprint.startswith("sha256:"):
            raise ValueError("holdout replay fingerprint must be content identified")
        fill_mode = declared_fill_mode(fill_mode)
        return cls(
            fill_mode=fill_mode,
            net_return=_decimal(net_return, "net return"),
            max_drawdown=_decimal(max_drawdown, "maximum drawdown"),
            fills=fills,
            cycles=cycles,
            active_months=active_months,
            realized_cycle_result=_decimal(realized_cycle_result, "realized cycle result"),
            ending_inventory=_decimal(ending_inventory, "ending inventory"),
            costs=_decimal(costs, "costs"),
            decisions=decisions,
            risk_passed=bool(risk_passed),
            accounting_passed=bool(accounting_passed),
            data_passed=bool(data_passed),
            replay_fingerprint=replay_fingerprint,
        )


@dataclass(frozen=True, slots=True)
class HoldoutBundle:
    schema: str
    bundle_id: str
    freeze: HoldoutFreeze
    minute_result: HoldoutPathResult
    event_result: HoldoutPathResult
    gate_matrix: Mapping[str, bool]
    unresolved_gates: tuple[str, ...]
    status: str
    promotion_eligible: bool
    holdout_exposed: bool = False


def _path_gates(prefix: str, result: HoldoutPathResult) -> dict[str, bool]:
    return {
        f"{prefix}.minimum_net_return": result.net_return >= Decimal("0.04"),
        f"{prefix}.completed_cycle_activity": result.cycles >= 12,
        f"{prefix}.active_month_breadth": result.active_months >= 8,
        f"{prefix}.positive_cycle_result": result.realized_cycle_result > 0,
        f"{prefix}.risk": result.risk_passed,
        f"{prefix}.accounting": result.accounting_passed,
        f"{prefix}.data": result.data_passed,
    }


def evaluate_holdout(
    freeze: HoldoutFreeze,
    *,
    minute_runner: Callable[[], HoldoutPathResult],
    event_runner: Callable[[], HoldoutPathResult],
) -> HoldoutBundle:
    """Run both frozen paths and reveal no partial result if either fails."""
    try:
        minute = minute_runner()
        event = event_runner()
    except Exception as exc:
        raise RuntimeError("sealed holdout bundle was not produced") from exc
    if not isinstance(minute, HoldoutPathResult) or not isinstance(event, HoldoutPathResult):
        raise TypeError("holdout runners must return HoldoutPathResult")
    gates = _path_gates("minute", minute) | _path_gates("event", event)
    gates["minute.fill_mode_matches_freeze"] = minute.fill_mode == freeze.fill_mode
    gates["event.fill_mode_matches_freeze"] = event.fill_mode == freeze.fill_mode
    gates["fidelity.return_difference"] = abs(minute.net_return - event.net_return) <= Decimal(
        "0.01"
    )
    gates["fidelity.max_drawdown_difference"] = abs(
        minute.max_drawdown - event.max_drawdown
    ) <= Decimal("0.01")
    unresolved = tuple(name for name, passed in sorted(gates.items()) if not passed)
    payload = {
        "freeze_id": freeze.freeze_id,
        "execution_policy": conservative_execution_policy(),
        "minute_result": asdict(minute),
        "event_result": asdict(event),
        "gate_matrix": gates,
    }
    return HoldoutBundle(
        schema="sealed-holdout-bundle/v1",
        bundle_id=_identity("sealed-holdout-bundle/v1", payload),
        freeze=freeze,
        minute_result=minute,
        event_result=event,
        gate_matrix=MappingProxyType(dict(sorted(gates.items()))),
        unresolved_gates=unresolved,
        status="SEALED" if not unresolved else "BLOCKED",
        promotion_eligible=not unresolved,
    )


class HoldoutConsumptionRegistry:
    """Durable-store-shaped family consumption seam used by adapters."""

    def __init__(self) -> None:
        self._consumed: dict[str, str] = {}

    def consumed_candidate(self, family_id: str) -> str | None:
        return self._consumed.get(family_id)

    def consume(self, family_id: str, candidate_id: str) -> None:
        existing = self._consumed.get(family_id)
        if existing is not None and existing != candidate_id:
            raise ValueError(
                f"holdout family already consumed by candidate {existing}; "
                "runner-up substitution is prohibited"
            )
        self._consumed[family_id] = candidate_id


def expose_holdout(bundle: HoldoutBundle, registry: HoldoutConsumptionRegistry) -> HoldoutBundle:
    registry.consume(bundle.freeze.family_id, bundle.freeze.candidate_id)
    return replace(bundle, holdout_exposed=True)


@dataclass(frozen=True, slots=True)
class PackageAction:
    action: str
    action_id: str


@dataclass(frozen=True, slots=True)
class PaperCandidatePackage:
    schema: str
    package_id: str
    state: str
    holdout_bundle_id: str
    freeze_id: str
    artifact_hashes: Mapping[str, str]
    gate_matrix: Mapping[str, bool]
    unresolved_gates: tuple[str, ...]
    incidents: tuple[str, ...]
    warnings: tuple[str, ...]
    replay_fingerprints: tuple[str, str]
    manifest_hash: str
    history: tuple[PackageAction, ...]
    transfer_receipt_id: str | None = None
    verifier_id: str | None = None
    paper_start_authorized: bool = False


def _action(action: str, package_id: str, ordinal: int, evidence: object) -> PackageAction:
    return PackageAction(
        action=action,
        action_id=_identity(
            "paper-candidate-package-action/v1",
            {
                "action": action,
                "package_id": package_id,
                "ordinal": ordinal,
                "evidence": evidence,
            },
        ),
    )


def prepare_package(
    bundle: HoldoutBundle,
    *,
    artifacts: Mapping[str, bytes],
    incidents: tuple[str, ...] = (),
    warnings: tuple[str, ...] = (),
) -> PaperCandidatePackage:
    if not bundle.holdout_exposed:
        raise ValueError("holdout must be deliberately exposed before package preparation")
    if bundle.unresolved_gates:
        raise ValueError(f"cannot prepare package with unresolved gates: {bundle.unresolved_gates}")
    if not artifacts:
        raise ValueError("paper-candidate package requires artifacts")
    artifact_hashes = {
        name: f"sha256:{hashlib.sha256(content).hexdigest()}"
        for name, content in sorted(artifacts.items())
    }
    manifest = {
        "bundle_id": bundle.bundle_id,
        "freeze_id": bundle.freeze.freeze_id,
        "artifact_hashes": artifact_hashes,
        "gate_matrix": dict(bundle.gate_matrix),
        "unresolved_gates": bundle.unresolved_gates,
        "incidents": incidents,
        "warnings": warnings,
        "replay_fingerprints": (
            bundle.minute_result.replay_fingerprint,
            bundle.event_result.replay_fingerprint,
        ),
    }
    manifest_hash = _identity("paper-candidate-package-manifest/v1", manifest)
    package_id = _identity(
        "paper-candidate-package/v1",
        {"manifest_hash": manifest_hash, "candidate_id": bundle.freeze.candidate_id},
    )
    return PaperCandidatePackage(
        schema="paper-candidate-package/v1",
        package_id=package_id,
        state="PREPARED",
        holdout_bundle_id=bundle.bundle_id,
        freeze_id=bundle.freeze.freeze_id,
        artifact_hashes=MappingProxyType(artifact_hashes),
        gate_matrix=MappingProxyType(dict(bundle.gate_matrix)),
        unresolved_gates=(),
        incidents=incidents,
        warnings=warnings,
        replay_fingerprints=(
            bundle.minute_result.replay_fingerprint,
            bundle.event_result.replay_fingerprint,
        ),
        manifest_hash=manifest_hash,
        history=(_action("PREPARE", package_id, 1, manifest_hash),),
    )


def seal_package(package: PaperCandidatePackage) -> PaperCandidatePackage:
    if package.state != "PREPARED":
        raise ValueError("only a PREPARED package can be sealed")
    action = _action("SEAL", package.package_id, 2, package.manifest_hash)
    return replace(package, state="SEALED", history=package.history + (action,))


def transfer_package(package: PaperCandidatePackage, *, receipt_id: str) -> PaperCandidatePackage:
    if package.state != "SEALED":
        raise ValueError("package must be SEALED before transfer")
    if not receipt_id:
        raise ValueError("transfer receipt identity is required")
    action = _action("TRANSFER", package.package_id, 3, receipt_id)
    return replace(
        package,
        state="TRANSFERRED",
        transfer_receipt_id=receipt_id,
        history=package.history + (action,),
    )


def admit_package(
    package: PaperCandidatePackage,
    *,
    verifier_id: str,
    observed_artifact_hashes: Mapping[str, str] | None = None,
) -> PaperCandidatePackage:
    if package.state != "TRANSFERRED":
        raise ValueError("package must be TRANSFERRED before verification")
    if not verifier_id:
        raise ValueError("Operations verifier identity is required")
    observed = dict(observed_artifact_hashes or package.artifact_hashes)
    if observed != dict(package.artifact_hashes):
        raise ValueError("package artifact verification failed")
    if package.unresolved_gates:
        raise ValueError("package admission requires zero unresolved gates")
    action = _action("VERIFY_ADMIT", package.package_id, 4, verifier_id)
    return replace(
        package,
        state="ADMITTED",
        verifier_id=verifier_id,
        history=package.history + (action,),
        paper_start_authorized=False,
    )


def _package_payload(package: PaperCandidatePackage) -> dict[str, object]:
    return {
        "schema": package.schema,
        "package_id": package.package_id,
        "state": package.state,
        "holdout_bundle_id": package.holdout_bundle_id,
        "freeze_id": package.freeze_id,
        "artifact_hashes": dict(package.artifact_hashes),
        "gate_matrix": dict(package.gate_matrix),
        "unresolved_gates": list(package.unresolved_gates),
        "incidents": list(package.incidents),
        "warnings": list(package.warnings),
        "replay_fingerprints": list(package.replay_fingerprints),
        "manifest_hash": package.manifest_hash,
        "history": [asdict(action) for action in package.history],
        "transfer_receipt_id": package.transfer_receipt_id,
        "verifier_id": package.verifier_id,
        "paper_start_authorized": package.paper_start_authorized,
    }


def _package_from_payload(payload: Mapping[str, object]) -> PaperCandidatePackage:
    raw_fingerprints = list(payload["replay_fingerprints"])  # type: ignore[call-overload]
    return PaperCandidatePackage(
        schema=str(payload["schema"]),
        package_id=str(payload["package_id"]),
        state=str(payload["state"]),
        holdout_bundle_id=str(payload["holdout_bundle_id"]),
        freeze_id=str(payload["freeze_id"]),
        artifact_hashes=MappingProxyType(
            {str(key): str(value) for key, value in dict(payload["artifact_hashes"]).items()}  # type: ignore[call-overload]
        ),
        gate_matrix=MappingProxyType(
            {str(key): bool(value) for key, value in dict(payload["gate_matrix"]).items()}  # type: ignore[call-overload]
        ),
        unresolved_gates=tuple(str(item) for item in payload["unresolved_gates"]),  # type: ignore[attr-defined]
        incidents=tuple(str(item) for item in payload["incidents"]),  # type: ignore[attr-defined]
        warnings=tuple(str(item) for item in payload["warnings"]),  # type: ignore[attr-defined]
        replay_fingerprints=(str(raw_fingerprints[0]), str(raw_fingerprints[1])),
        manifest_hash=str(payload["manifest_hash"]),
        history=tuple(
            PackageAction(action=str(item["action"]), action_id=str(item["action_id"]))
            for item in payload["history"]  # type: ignore[attr-defined]
        ),
        transfer_receipt_id=(
            str(payload["transfer_receipt_id"])
            if payload.get("transfer_receipt_id") is not None
            else None
        ),
        verifier_id=(
            str(payload["verifier_id"]) if payload.get("verifier_id") is not None else None
        ),
        paper_start_authorized=bool(payload["paper_start_authorized"]),
    )


class SQLiteHoldoutPackageStore:
    """Persist holdout consumption and each package lifecycle projection."""

    _states = ("PREPARED", "SEALED", "TRANSFERRED", "ADMITTED")

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(path)
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS holdout_consumption (
                family_id TEXT PRIMARY KEY,
                candidate_id TEXT NOT NULL,
                bundle_id TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS paper_candidate_packages (
                package_id TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS paper_candidate_actions (
                action_id TEXT PRIMARY KEY,
                package_id TEXT NOT NULL,
                ordinal INTEGER NOT NULL,
                action TEXT NOT NULL,
                UNIQUE(package_id, ordinal)
            );
            """
        )

    def close(self) -> None:
        self._connection.close()

    def consumed_candidate(self, family_id: str) -> str | None:
        row = self._connection.execute(
            "SELECT candidate_id FROM holdout_consumption WHERE family_id = ?",
            (family_id,),
        ).fetchone()
        return str(row[0]) if row else None

    def expose(self, bundle: HoldoutBundle) -> HoldoutBundle:
        with self._connection:
            row = self._connection.execute(
                "SELECT candidate_id FROM holdout_consumption WHERE family_id = ?",
                (bundle.freeze.family_id,),
            ).fetchone()
            if row is not None and row[0] != bundle.freeze.candidate_id:
                raise ValueError(
                    f"holdout family already consumed by candidate {row[0]}; "
                    "runner-up substitution is prohibited"
                )
            self._connection.execute(
                """
                INSERT INTO holdout_consumption(family_id, candidate_id, bundle_id)
                VALUES (?, ?, ?)
                ON CONFLICT(family_id) DO NOTHING
                """,
                (
                    bundle.freeze.family_id,
                    bundle.freeze.candidate_id,
                    bundle.bundle_id,
                ),
            )
        return replace(bundle, holdout_exposed=True)

    def record(self, package: PaperCandidatePackage) -> None:
        existing = self._connection.execute(
            "SELECT state FROM paper_candidate_packages WHERE package_id = ?",
            (package.package_id,),
        ).fetchone()
        if existing is None:
            if package.state != "PREPARED":
                raise ValueError("first durable package state must be PREPARED")
        else:
            current = self._states.index(str(existing[0]))
            proposed = self._states.index(package.state)
            if proposed not in {current, current + 1}:
                raise ValueError("package lifecycle transition is not sequential")
        payload = json.dumps(
            _package_payload(package),
            sort_keys=True,
            separators=(",", ":"),
        )
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO paper_candidate_packages(package_id, state, payload)
                VALUES (?, ?, ?)
                ON CONFLICT(package_id) DO UPDATE
                SET state = excluded.state, payload = excluded.payload
                """,
                (package.package_id, package.state, payload),
            )
            for ordinal, action in enumerate(package.history, start=1):
                self._connection.execute(
                    """
                    INSERT INTO paper_candidate_actions(action_id, package_id, ordinal, action)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(action_id) DO NOTHING
                    """,
                    (action.action_id, package.package_id, ordinal, action.action),
                )

    def load(self, package_id: str) -> PaperCandidatePackage:
        row = self._connection.execute(
            "SELECT payload FROM paper_candidate_packages WHERE package_id = ?",
            (package_id,),
        ).fetchone()
        if row is None:
            raise KeyError(package_id)
        return _package_from_payload(json.loads(str(row[0])))
