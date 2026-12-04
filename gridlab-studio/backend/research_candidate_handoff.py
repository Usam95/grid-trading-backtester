"""Pure policy for preparation-only candidate handoffs.

This module never loads or evaluates holdout values. A caller may provide a
small projection from an authoritative lifecycle store; absent that projection,
handoff preparation fails closed. A prepared manifest remains development-only.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any


_REQUIRED_EVIDENCE_IDENTITIES = frozenset(
    {
        "search_family",
        "candidate_result",
        "candidate_configuration",
        "benchmark",
        "walk_forward",
        "panel_regime",
        "adverse_execution",
        "invariants",
        "gates",
        "multiple_testing",
    }
)


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType(
            {str(key): _freeze(item) for key, item in value.items()}
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise TypeError(
        f"handoff manifest contains unsupported value {type(value).__name__}"
    )


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    return value


def _identity(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return f"sha256:{hashlib.sha256(encoded.encode('utf-8')).hexdigest()}"


@dataclass(frozen=True)
class CandidateHandoffManifest:
    """Content-addressed, immutable record of a preparation-only handoff."""

    schema: str
    manifest_id: str
    content_identity: str
    prepared_at: str
    preparation_only: bool
    runtime_authority: bool
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class CandidateHandoffEligibility:
    preparation_eligible: bool
    preparation_blockers: tuple[str, ...]
    qualification_eligible: bool
    qualification_blockers: tuple[str, ...]
    manifest: CandidateHandoffManifest | None


def assess_candidate_handoff(
    *,
    selection: Mapping[str, Any],
    selected_candidate: Mapping[str, Any],
    evidence_identities: Mapping[str, str],
    resolved_evidence_identities: Mapping[str, str],
    panel_coverage: Mapping[str, Any],
    invariant_gates: Mapping[str, Any],
    hard_gates: Mapping[str, Any],
    holdout_state: Mapping[str, Any] | None = None,
    prepared_at: datetime | None = None,
) -> CandidateHandoffEligibility:
    """Assess preparation separately from qualification eligibility.

    ``holdout_state`` is metadata only. The policy reads only its authority,
    lifecycle, and identity fields; it deliberately does not accept or inspect
    results, metrics, artifact payloads, or holdout values.
    """
    blockers: list[str] = []
    selection_id = selection.get("id")
    candidate_ref = selection.get("candidate")
    if not isinstance(selection_id, str) or not selection_id:
        blockers.append("candidate selection identity is missing")
    if not isinstance(candidate_ref, Mapping):
        blockers.append("candidate selection reference is missing")
    elif any(
        key not in candidate_ref for key in ("job_id", "candidate_ordinal", "result_id")
    ):
        blockers.append("candidate selection reference is incomplete")
    elif any(
        candidate_ref.get(key) != selected_candidate.get(key)
        for key in ("job_id", "candidate_ordinal", "result_id")
    ):
        blockers.append(
            "selected candidate does not match the recorded selection identity"
        )
    if selected_candidate.get("eligibility") != "eligible":
        blockers.append("selected candidate is not backend-eligible")

    selection_evidence = selection.get("evidence_identities")
    if not isinstance(selection_evidence, Mapping):
        blockers.append("selection evidence identities are missing")
        selection_evidence = {}
    missing = sorted(_REQUIRED_EVIDENCE_IDENTITIES - set(evidence_identities))
    if missing:
        blockers.append(
            f"required evidence identities are missing: {', '.join(missing)}"
        )
    if dict(selection_evidence) != dict(evidence_identities):
        blockers.append(
            "selection evidence identities do not match handoff evidence identities"
        )
    if selection.get("search_family_identity") != evidence_identities.get(
        "search_family"
    ):
        blockers.append("selection search-family identity does not match the evidence")
    if selected_candidate.get("result_id") != evidence_identities.get(
        "candidate_result"
    ):
        blockers.append(
            "selected candidate result identity does not match its result evidence"
        )
    if selected_candidate.get("configuration_identity") != evidence_identities.get(
        "candidate_configuration"
    ):
        blockers.append(
            "selected candidate configuration identity does not match its configuration evidence"
        )
    if dict(evidence_identities) != dict(resolved_evidence_identities):
        blockers.append(
            "evidence is stale or its identities do not match resolved project evidence"
        )

    if panel_coverage.get("complete") is not True:
        blockers.append("required panel coverage is incomplete or unavailable")
    if not invariant_gates:
        blockers.append("required invariant gates are missing")
    else:
        failed_invariants = sorted(
            str(name) for name, result in invariant_gates.items() if result is not True
        )
        if failed_invariants:
            blockers.append(
                f"invariant gates did not pass: {', '.join(failed_invariants)}"
            )
    if not hard_gates:
        blockers.append("required hard gates are missing")
    else:
        failed_gates = sorted(
            str(name) for name, result in hard_gates.items() if result is not True
        )
        if failed_gates:
            blockers.append(f"hard gates did not pass: {', '.join(failed_gates)}")

    holdout_blockers: list[str] = []
    if holdout_state is None:
        holdout_blockers.append(
            "authoritative locked-holdout lifecycle state is unavailable"
        )
    else:
        if holdout_state.get("authoritative") is not True:
            holdout_blockers.append(
                "locked-holdout lifecycle state is not authoritative"
            )
        if holdout_state.get("source_metadata_verified") is not True:
            holdout_blockers.append(
                "locked-holdout source metadata is not checksum-verified and content-identified"
            )
        if holdout_state.get("available") is not True:
            holdout_blockers.append("locked holdout is not available")
        if holdout_state.get("consumed") is not False:
            holdout_blockers.append("locked holdout is absent or already consumed")
        if holdout_state.get("exposure_outcome") != "UNSEEN":
            holdout_blockers.append(
                "locked-holdout source interval is exposed or unknown"
            )
        expected = {
            "family_identity": selection.get("search_family_identity"),
            "candidate_identity": selected_candidate.get("configuration_identity"),
        }
        if any(
            not value or holdout_state.get(key) != value
            for key, value in expected.items()
        ):
            holdout_blockers.append(
                "locked-holdout identity does not match the selected candidate family"
            )

    preparation_blockers = tuple(dict.fromkeys([*blockers, *holdout_blockers]))
    manifest: CandidateHandoffManifest | None = None
    if not preparation_blockers:
        verified_holdout_state = holdout_state or {}
        timestamp = (prepared_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
        payload = {
            "schema": "research-candidate-handoff-payload/v2",
            "selection": dict(selection),
            "selected_candidate": dict(selected_candidate),
            "evidence_identities": dict(evidence_identities),
            "panel_coverage": dict(panel_coverage),
            "invariant_gates": dict(invariant_gates),
            "hard_gates": dict(hard_gates),
            "holdout_metadata": {
                key: verified_holdout_state[key]
                for key in (
                    "authoritative",
                    "source_metadata_verified",
                    "available",
                    "consumed",
                    "exposure_outcome",
                    "family_identity",
                    "candidate_identity",
                    "exposure_snapshot_id",
                    "source_system",
                    "source_lineage",
                    "symbol",
                    "start",
                    "end_exclusive",
                    "dataset_identity",
                    "range_identity",
                )
                if key in verified_holdout_state
            },
            "authority": {
                "status": "DEVELOPMENT_ONLY",
                "preparation_only": True,
                "runtime_authority": False,
            },
        }
        content_identity = _identity(payload)
        manifest = CandidateHandoffManifest(
            schema="research-candidate-handoff-manifest/v2",
            manifest_id=_identity({"content_identity": content_identity}),
            content_identity=content_identity,
            prepared_at=timestamp.isoformat().replace("+00:00", "Z"),
            preparation_only=True,
            runtime_authority=False,
            payload=_freeze(payload),
        )

    qualification_blockers = [
        "qualification admission is a separate workflow; handoff preparation grants no qualification authority"
    ]
    if manifest is None:
        qualification_blockers.extend(preparation_blockers)

    return CandidateHandoffEligibility(
        preparation_eligible=manifest is not None,
        preparation_blockers=preparation_blockers,
        qualification_eligible=False,
        qualification_blockers=tuple(dict.fromkeys(qualification_blockers)),
        manifest=manifest,
    )


def manifest_payload(manifest: CandidateHandoffManifest) -> dict[str, Any]:
    """Return a detached serialization-safe copy of an immutable manifest."""
    return _plain(manifest.payload)
