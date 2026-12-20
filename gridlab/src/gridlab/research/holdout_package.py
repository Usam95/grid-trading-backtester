"""Sealed holdout evaluation and paper-candidate package lifecycle.

The research boundary evaluates the minute and event paths as one indivisible
bundle.  Package admission is deliberately separate from any Paper runtime
authority.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterator, Mapping, cast

from gridlab.research.execution_policy import (
    CONSERVATIVE_FILL_MODE,
    conservative_execution_policy,
    declared_fill_mode,
    require_conservative_fill_mode,
)
from gridlab.research.development_holdout import (
    DERIVATION_POLICY,
    HOLDOUT_MONTHS,
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
    add_months,
    content_identity,
    derive_window_contract,
)
from gridlab.research.methodology import (
    development_search_binding_identity,
    independent_fold_local_evidence,
)
from gridlab.research.panel_robustness import TICKET17_EVIDENCE_SCHEMA
from gridlab.research.qualification_policy import (
    QUALIFICATION_POLICY_ID,
    QUALIFICATION_TRACKS,
)
from gridlab.research.holdout_exposure import (
    ExposureSnapshot,
    assess_holdout_exposure,
    historical_baseline_snapshot,
    snapshot_from_payload,
    snapshot_payload,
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
        "candidate_configuration",
        "candidate_selection_artifact",
        "qualification_track",
        "qualification_policy_id",
        "ticket16_evidence",
        "ticket17_evidence",
        "ticket18_trial_family",
        "development_search_binding",
        "development_dataset",
        "locked_holdout_dataset",
        "finalist",
    }
)

_HANDOFF_DERIVED_IDENTITIES = frozenset(
    {
        "candidate_configuration",
        "candidate_selection_artifact",
        "qualification_track",
        "qualification_policy_id",
        "ticket16_evidence",
        "ticket17_evidence",
        "ticket18_trial_family",
        "development_search_binding",
        "development_dataset",
        "locked_holdout_dataset",
        "finalist",
    }
)
_EXECUTION_IDENTITIES = REQUIRED_FREEZE_IDENTITIES - _HANDOFF_DERIVED_IDENTITIES
TICKET113_HANDOFF_VERIFICATION_VERSION = "ticket113-independent-fold-local/v1"
TICKET118_HANDOFF_VERIFICATION_VERSION = "ticket118-independent-fold-local/v2"


def _identity(schema: str, value: object) -> str:
    raw = json.dumps(
        {"schema": schema, "value": value},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode()
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _content_identity(prefix: str, value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return f"{prefix}:{hashlib.sha256(raw).hexdigest()}"


def _as_mapping(value: object, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} must be an object")
    return value


def _verified_artifact_id(artifact: Mapping[str, object], *, schema: str, prefix: str) -> str:
    identity = _as_mapping(artifact.get("identity"), f"{schema} identity")
    payload = dict(artifact)
    payload.pop("identity", None)
    expected = _content_identity(prefix, payload)
    if artifact.get("schema") != schema or identity.get("artifact_id") != expected:
        raise ValueError(f"{schema} identity is missing or does not match its artifact bytes")
    return expected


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


def _validate_handoff_window_contract(contract: Mapping[str, object], field: str) -> None:
    source = _as_mapping(contract.get("source"), f"{field} source range")
    source_start = source.get("start")
    if not isinstance(source_start, str):
        raise ValueError(f"{field} source start is missing")
    expected = derive_window_contract(
        source_start,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        holdout_months=HOLDOUT_MONTHS,
    )
    if contract.get("schema") != expected["schema"] or contract.get("policy") != DERIVATION_POLICY:
        raise ValueError(f"{field} calendar schema or derivation policy is stale")
    for section in ("source", "development", "locked_holdout"):
        actual = _as_mapping(contract.get(section), f"{field} {section} range")
        for boundary in ("start", "end_exclusive"):
            if actual.get(boundary) != expected[section][boundary]:
                raise ValueError(
                    f"{field} {section} boundaries do not match the fixed development/holdout geometry"
                )
    if contract.get("geometry") != expected["geometry"]:
        raise ValueError(f"{field} geometry does not match the fixed development/holdout contract")

    source_origin = contract.get("source_origin_identity")
    source_dataset = contract.get("source_dataset_identity")
    source_range = contract.get("source_range_identity")
    interval = str(contract.get("interval") or "unknown")
    derivation_policy = str(contract.get("derivation_policy") or DERIVATION_POLICY)
    if not all(isinstance(value, str) and value for value in (source_origin, source_dataset)):
        raise ValueError(f"{field} source dataset identity is missing")
    expected_source_range = content_identity(
        "development-holdout-source-range/v1",
        {
            "source_origin_identity": source_origin,
            "start": expected["source"]["start"],
            "end_exclusive": expected["source"]["end_exclusive"],
            "interval": interval,
            "derivation_policy": derivation_policy,
        },
    )
    if (
        source_range != expected_source_range
        or source.get("range_identity") != expected_source_range
    ):
        raise ValueError(f"{field} source range identity does not match its boundaries")
    holdout = _as_mapping(contract.get("locked_holdout"), f"{field} locked holdout")
    holdout_reference = {
        "source_dataset_identity": source_dataset,
        "source_range_identity": expected_source_range,
        "start": expected["locked_holdout"]["start"],
        "end_exclusive": expected["locked_holdout"]["end_exclusive"],
        "interval": interval,
        "derivation_policy": derivation_policy,
    }
    if (
        holdout.get("required_months") != HOLDOUT_MONTHS
        or holdout.get("dataset_identity")
        != content_identity("locked-holdout-range-reference/v1", holdout_reference)
        or holdout.get("range_identity")
        != content_identity("locked-holdout-range/v1", holdout_reference)
        or holdout.get("identity_kind") != "SOURCE_RANGE_REFERENCE"
        or holdout.get("sequence_identity") is not None
    ):
        raise ValueError(f"{field} locked-holdout identity does not match its derived range")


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
    candidate_handoff_id: str | None = None
    _handoff_verified: bool = False
    methodology_verification_version: str | None = None
    exposure_snapshot_id: str | None = None
    exposure_outcome: str | None = None
    exposure_source_system: str | None = None
    exposure_source_lineage: str | None = None
    exposure_symbol: str | None = None
    exposure_source_origin_identity: str | None = None
    exposure_source_dataset_identity: str | None = None
    exposure_interval: str | None = None
    exposure_derivation_policy: str | None = None

    @classmethod
    def _create(
        cls,
        *,
        family_id: str,
        candidate_id: str,
        identities: Mapping[str, str],
        fill_mode: str = CONSERVATIVE_FILL_MODE,
        holdout_start: str,
        holdout_end_exclusive: str,
        candidate_handoff_id: str | None = None,
        _handoff_verified: bool = False,
        methodology_verification_version: str | None = None,
        exposure_snapshot_id: str | None = None,
        exposure_outcome: str | None = None,
        exposure_source_system: str | None = None,
        exposure_source_lineage: str | None = None,
        exposure_symbol: str | None = None,
        exposure_source_origin_identity: str | None = None,
        exposure_source_dataset_identity: str | None = None,
        exposure_interval: str | None = None,
        exposure_derivation_policy: str | None = None,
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
        if end != add_months(start, HOLDOUT_MONTHS):
            raise ValueError(f"holdout must contain exactly {HOLDOUT_MONTHS} consecutive months")
        payload = {
            "family_id": family_id,
            "candidate_id": candidate_id,
            "identities": dict(sorted(identities.items())),
            "execution_policy": conservative_execution_policy(),
            "holdout_start": start,
            "holdout_end_exclusive": end,
            "candidate_handoff_id": candidate_handoff_id,
            "handoff_verified": _handoff_verified,
        }
        exposure_fields = (
            exposure_snapshot_id,
            exposure_outcome,
            exposure_source_system,
            exposure_source_lineage,
            exposure_symbol,
            exposure_source_origin_identity,
            exposure_source_dataset_identity,
            exposure_interval,
            exposure_derivation_policy,
        )
        if any(value is not None for value in exposure_fields):
            if not all(isinstance(value, str) and value for value in exposure_fields):
                raise ValueError("freeze exposure binding is incomplete")
            if exposure_outcome != "UNSEEN":
                raise ValueError("exposed or unknown history cannot be frozen as unseen")
            payload["exposure"] = {
                "snapshot_id": exposure_snapshot_id,
                "outcome": exposure_outcome,
                "source_system": exposure_source_system,
                "source_lineage": exposure_source_lineage,
                "symbol": exposure_symbol,
                "source_origin_identity": exposure_source_origin_identity,
                "source_dataset_identity": exposure_source_dataset_identity,
                "interval": exposure_interval,
                "derivation_policy": exposure_derivation_policy,
            }
        freeze_schema = (
            "holdout-freeze/v3"
            if exposure_snapshot_id is not None
            else "holdout-freeze/v2"
            if methodology_verification_version == TICKET118_HANDOFF_VERIFICATION_VERSION
            else "holdout-freeze/v1"
        )
        if freeze_schema in {"holdout-freeze/v2", "holdout-freeze/v3"}:
            payload["methodology_verification_version"] = methodology_verification_version
        return cls(
            schema=freeze_schema,
            freeze_id=_identity(freeze_schema, payload),
            family_id=family_id,
            candidate_id=candidate_id,
            identities=MappingProxyType(dict(sorted(identities.items()))),
            fill_mode=fill_mode,
            holdout_start=start,
            holdout_end_exclusive=end,
            candidate_handoff_id=candidate_handoff_id,
            _handoff_verified=_handoff_verified,
            methodology_verification_version=methodology_verification_version,
            exposure_snapshot_id=exposure_snapshot_id,
            exposure_outcome=exposure_outcome,
            exposure_source_system=exposure_source_system,
            exposure_source_lineage=exposure_source_lineage,
            exposure_symbol=exposure_symbol,
            exposure_source_origin_identity=exposure_source_origin_identity,
            exposure_source_dataset_identity=exposure_source_dataset_identity,
            exposure_interval=exposure_interval,
            exposure_derivation_policy=exposure_derivation_policy,
        )

    @classmethod
    def from_candidate_handoff(
        cls,
        *,
        ticket16_artifact: Mapping[str, object],
        ticket17_artifact: Mapping[str, object],
        candidate_selection_artifact: Mapping[str, object],
        execution_identities: Mapping[str, str],
        fill_mode: str = CONSERVATIVE_FILL_MODE,
        exposure_snapshot: ExposureSnapshot | None = None,
    ) -> HoldoutFreeze:
        """Bind a freeze to verified Ticket 16 and Ticket 18 handoff evidence."""
        require_conservative_fill_mode(fill_mode)
        selection = candidate_selection_artifact
        trials = selection.get("trials", [])
        if (
            selection.get("schema") != "candidate-selection-artifact/v1"
            or selection.get("status") != "ELIGIBLE_FOR_TICKET_20_HANDOFF"
            or selection.get("ticket20_handoff_eligible") is not True
            or selection.get("development_only") is not True
            or selection.get("holdout_exposed") is not False
            or selection.get("promotion_allowed") is not False
        ):
            raise ValueError("candidate selection is not a verified Ticket 20 handoff")

        ticket16 = ticket16_artifact
        ticket16_id = _verified_artifact_id(
            ticket16,
            schema="walk-forward-return-activity-evidence/v1",
            prefix="sha256",
        )
        ticket17_id = _verified_artifact_id(
            ticket17_artifact,
            schema=TICKET17_EVIDENCE_SCHEMA,
            prefix="sha256:sha256",
        )
        selection_id = _verified_artifact_id(
            selection,
            schema="candidate-selection-artifact/v1",
            prefix="candidate-selection/v1:sha256",
        )
        provenance = _as_mapping(ticket16.get("provenance"), "Ticket 16 provenance")
        if provenance.get("computed") is not True or provenance.get("unverified_sections") != []:
            raise ValueError("Ticket 16 handoff evidence must be computed and verified")
        independent, methodology_reason = independent_fold_local_evidence(ticket16)
        if not independent:
            raise ValueError(
                "Ticket 16 handoff evidence is not independent fold-local evidence: "
                + methodology_reason
            )
        ticket17_track = ticket17_artifact.get("qualification_track")
        if ticket17_track not in QUALIFICATION_TRACKS:
            raise ValueError("Ticket 17 qualification track is missing or unsupported")
        ticket17_independent, ticket17_reason = independent_fold_local_evidence(
            dict(ticket17_artifact), qualification_track=str(ticket17_track)
        )
        if not ticket17_independent:
            raise ValueError(
                "Ticket 17 handoff evidence is not independent fold-local evidence: "
                + ticket17_reason
            )

        selection_methodology = _as_mapping(selection.get("methodology"), "Ticket 18 methodology")
        independent_handoff = _as_mapping(
            selection_methodology.get("independent_oos_evidence"),
            "Ticket 18 independent out-of-sample evidence",
        )
        if (
            independent_handoff.get("classification") != "independent_out_of_sample_evidence"
            or independent_handoff.get("eligible") is not True
            or independent_handoff.get("evidence_path") != "ticket16_and_ticket17_rolling_primary"
            or independent_handoff.get("selection_exposed") is not False
            or independent_handoff.get("ticket16_artifact_id") != ticket16_id
            or independent_handoff.get("ticket17_artifact_id") != ticket17_id
        ):
            raise ValueError(
                "Ticket 18 handoff does not bind independent fold-local Ticket 16 and Ticket 17 evidence"
            )
        source_search = _as_mapping(
            independent_handoff.get("source_search"),
            "Ticket 18 source Search family",
        )
        source_search_identity = development_search_binding_identity(dict(source_search))
        ticket17_methodology = _as_mapping(
            ticket17_artifact.get("methodology"), "Ticket 17 methodology"
        )
        ticket17_search = _as_mapping(
            ticket17_methodology.get("development_search"),
            "Ticket 17 development Search",
        )
        if (
            source_search_identity is None
            or source_search.get("identity") != source_search_identity
            or development_search_binding_identity(dict(ticket17_search)) != source_search_identity
        ):
            raise ValueError(
                "Ticket 18 handoff does not bind the exact Ticket 17 Search family and candidate set"
            )

        ticket16_contract = _as_mapping(
            ticket16.get("data_window_contract"), "Ticket 16 data-window contract"
        )
        selection_contract = _as_mapping(
            selection.get("data_window_contract"), "Ticket 18 data-window contract"
        )
        for contract in (ticket16_contract, selection_contract):
            if (
                contract.get("development_only") is not True
                or contract.get("holdout_exposed") is not False
            ):
                raise ValueError("candidate handoff must preserve the development-only boundary")
        _validate_handoff_window_contract(ticket16_contract, "Ticket 16")
        _validate_handoff_window_contract(selection_contract, "Ticket 18")
        ticket17_panel = _as_mapping(
            ticket17_artifact.get("panel"), "Ticket 17 proposed symbol panel"
        )
        exposure_symbol = ticket17_panel.get("proposed_symbol")
        if (
            not isinstance(exposure_symbol, str)
            or not exposure_symbol
            or ticket16_contract.get("symbol") != exposure_symbol
            or selection_contract.get("symbol") != exposure_symbol
            or ticket16_contract.get("source_origin_identity")
            != selection_contract.get("source_origin_identity")
            or ticket16_contract.get("interval") != selection_contract.get("interval")
            or ticket16_contract.get("derivation_policy")
            != selection_contract.get("derivation_policy")
        ):
            raise ValueError("candidate handoff source lineage metadata conflicts")
        ticket16_development = _as_mapping(
            ticket16_contract.get("development"), "Ticket 16 development range"
        )
        selection_development = _as_mapping(
            selection_contract.get("development"), "Ticket 18 development range"
        )
        ticket16_holdout = _as_mapping(
            ticket16_contract.get("locked_holdout"), "Ticket 16 locked holdout"
        )
        selection_holdout = _as_mapping(
            selection_contract.get("locked_holdout"), "Ticket 18 locked holdout"
        )
        if (
            ticket16_development.get("status") != "READY"
            or selection_development.get("status") != "READY"
            or ticket16_holdout.get("status") != "READY"
            or selection_holdout.get("status") != "READY"
            or ticket16_holdout.get("values_read") is not False
            or selection_holdout.get("values_read") is not False
            or ticket16_holdout.get("values_exposed") is not False
            or selection_holdout.get("values_exposed") is not False
        ):
            raise ValueError(
                "Ticket 16 holdout and Ticket 18 development evidence must be ready, unread, and unexposed"
            )
        boundary_fields = ("start", "end_exclusive", "dataset_identity")
        if any(
            ticket16_holdout.get(field) != selection_holdout.get(field) for field in boundary_fields
        ):
            raise ValueError("Ticket 18 handoff does not match the Ticket 16 holdout boundary")

        development_dataset = ticket16_development.get("dataset_identity")
        if (
            not isinstance(development_dataset, str)
            or not development_dataset
            or selection_development.get("dataset_identity") != development_dataset
        ):
            raise ValueError("Ticket 16 and Ticket 18 development dataset identities differ")
        finalist = _as_mapping(selection.get("recommended_candidate"), "recommended finalist")
        if (
            finalist.get("outcome") != "ELIGIBLE"
            or finalist.get("failure_reasons") not in ([], None)
            or not isinstance(trials, list)
            or finalist not in trials
        ):
            raise ValueError("Ticket 18 recommended candidate is not an eligible family finalist")
        qualification_track = finalist.get("qualification_track")
        qualification_policy_id = finalist.get("qualification_policy_id")
        if (
            not isinstance(qualification_track, str)
            or qualification_track not in QUALIFICATION_TRACKS
        ):
            raise ValueError("Ticket 18 finalist qualification track is missing or unsupported")
        if (
            not isinstance(qualification_policy_id, str)
            or qualification_policy_id != QUALIFICATION_POLICY_ID
        ):
            raise ValueError("Ticket 18 finalist qualification policy is missing or unsupported")
        if (
            selection.get("qualification_track") != qualification_track
            or selection.get("qualification_policy_id") != qualification_policy_id
            or ticket17_artifact.get("qualification_track") != qualification_track
            or ticket17_artifact.get("qualification_policy_id") != qualification_policy_id
        ):
            raise ValueError("Ticket 17 and Ticket 18 qualification identities do not match")
        configuration_id = finalist.get("execution_configuration_identity")
        ticket16_identity = _as_mapping(ticket16.get("identity"), "Ticket 16 identity")
        ticket16_methodology = _as_mapping(ticket16.get("methodology"), "Ticket 16 methodology")
        ticket16_binding = _as_mapping(
            ticket16_methodology.get("evidence_binding"),
            "Ticket 16 evidence binding",
        )
        upstream = _as_mapping(finalist.get("upstream_evidence"), "finalist upstream evidence")
        if (
            not isinstance(configuration_id, str)
            or not configuration_id
            or ticket16_identity.get("execution_configuration_identity") != configuration_id
            or ticket16_identity.get("development_dataset_identity") != development_dataset
            or ticket16_binding.get("execution_configuration_identity") != configuration_id
            or ticket16_binding.get("development_dataset_identity") != development_dataset
            or upstream.get("execution_configuration_identity") != configuration_id
            or upstream.get("ticket16_artifact_id") != ticket16_id
            or upstream.get("development_dataset_identity") != development_dataset
            or upstream.get("development_search_identity") != source_search_identity
        ):
            raise ValueError("Ticket 16 evidence is not bound to the exact Ticket 18 finalist")
        if upstream.get("ticket17_artifact_id") != ticket17_id:
            raise ValueError("Ticket 18 finalist does not bind the exact Ticket 17 artifact")
        ticket17_binding = _as_mapping(
            ticket17_methodology.get("evidence_binding"),
            "Ticket 17 evidence binding",
        )
        joint_candidate_gate = _as_mapping(
            ticket17_methodology.get("panel_candidate_eligibility"),
            "Ticket 17 joint candidate eligibility",
        )
        qualification_claims = _as_mapping(
            ticket17_methodology.get("qualification_claims"),
            "Ticket 17 qualification claims",
        )
        selected_claim = _as_mapping(
            qualification_claims.get(qualification_track),
            f"Ticket 17 {qualification_track} claim",
        )
        if (
            ticket17_binding.get("execution_configuration_identity") != configuration_id
            or ticket17_binding.get("development_dataset_identity") != development_dataset
        ):
            raise ValueError(
                "Ticket 17 evidence is not bound to the exact Ticket 18 finalist and development data"
            )
        if (
            qualification_claims.get("policy_id") != qualification_policy_id
            or qualification_claims.get("selected_track") != qualification_track
            or selected_claim.get("eligible") is not True
        ):
            raise ValueError("Ticket 17 selected qualification claim did not pass")
        if (
            qualification_track == "cross_symbol_generalization"
            and joint_candidate_gate.get("passed") is not True
        ):
            raise ValueError("Ticket 17 joint methodology and economic candidate gate did not pass")
        if independent_handoff.get("ticket17_artifact_id") != ticket17_id:
            raise ValueError(
                "Ticket 18 independent methodology does not match the finalist's Ticket 17 evidence identity"
            )
        finalist_methodology = _as_mapping(
            finalist.get("methodology"), "Ticket 18 finalist methodology"
        )
        finalist_independent = _as_mapping(
            finalist_methodology.get("independent_oos_evidence"),
            "Ticket 18 finalist independent evidence",
        )
        if (
            finalist_independent.get("classification") != "independent_out_of_sample_evidence"
            or finalist_independent.get("eligible") is not True
            or finalist_independent.get("evidence_path") != "ticket16_and_ticket17_rolling_primary"
            or finalist_independent.get("selection_exposed") is not False
            or _as_mapping(finalist_independent.get("ticket16"), "Ticket 16 evidence").get(
                "artifact_id"
            )
            != ticket16_id
            or _as_mapping(finalist_independent.get("ticket17"), "Ticket 17 evidence").get(
                "artifact_id"
            )
            != ticket17_id
        ):
            raise ValueError(
                "Ticket 18 finalist methodology does not bind independent Ticket 16 and Ticket 17 evidence"
            )

        if set(execution_identities) != _EXECUTION_IDENTITIES:
            missing = sorted(_EXECUTION_IDENTITIES - set(execution_identities))
            extra = sorted(set(execution_identities) - _EXECUTION_IDENTITIES)
            raise ValueError(
                f"freeze execution identities are incomplete: missing={missing}, extra={extra}"
            )
        if any(not value for value in execution_identities.values()):
            raise ValueError("freeze execution identities cannot be empty")
        selection_profile = selection.get("selection_profile_identity")
        if execution_identities.get("selection_procedure") != selection_profile:
            raise ValueError("freeze selection procedure differs from the Ticket 18 profile")

        family_id = source_search.get("family_identity")
        trial_family_identity = selection.get("trial_family_identity")
        locked_dataset = ticket16_holdout.get("dataset_identity")
        if (
            not isinstance(family_id, str)
            or not family_id
            or not isinstance(trial_family_identity, str)
            or not trial_family_identity
            or not isinstance(locked_dataset, str)
        ):
            raise ValueError(
                "Ticket 17 Search family, Ticket 18 trial family, and Ticket 16 holdout identities are required"
            )
        finalist_id = _identity("ticket20-finalist/v1", finalist)
        candidate_id = _identity(
            "ticket20-candidate/v1",
            {
                "family_id": family_id,
                "ticket18_trial_family_identity": trial_family_identity,
                "execution_configuration_identity": configuration_id,
                "finalist_identity": finalist_id,
            },
        )
        identities = dict(execution_identities)
        identities.update(
            {
                "candidate_configuration": configuration_id,
                "qualification_track": qualification_track,
                "qualification_policy_id": qualification_policy_id,
                "candidate_selection_artifact": selection_id,
                "ticket16_evidence": ticket16_id,
                "ticket17_evidence": ticket17_id,
                "ticket18_trial_family": trial_family_identity,
                "development_search_binding": source_search_identity,
                "development_dataset": development_dataset,
                "locked_holdout_dataset": locked_dataset,
                "finalist": finalist_id,
            }
        )
        raw_holdout_start = ticket16_holdout.get("start")
        raw_holdout_end = ticket16_holdout.get("end_exclusive")
        if not isinstance(raw_holdout_start, str) or not isinstance(raw_holdout_end, str):
            raise ValueError("Ticket 16 exact holdout range is missing")
        holdout_start = _time(raw_holdout_start, "holdout_start").isoformat()
        holdout_end = _time(raw_holdout_end, "holdout_end_exclusive").isoformat()
        handoff_id = _identity(
            _CANDIDATE_HANDOFF_IDENTITY_VERSION,
            {
                "candidate_id": candidate_id,
                "selection_artifact_id": selection_id,
                "ticket16_artifact_id": ticket16_id,
                "ticket17_artifact_id": ticket17_id,
                "methodology_verification_version": TICKET118_HANDOFF_VERIFICATION_VERSION,
                "holdout_start": holdout_start,
                "holdout_end_exclusive": holdout_end,
                "holdout_dataset_identity": locked_dataset,
            },
        )
        exposure_source_system = "binance-spot-official"
        exposure_source_lineage = f"{exposure_source_system}:{exposure_symbol.upper()}"
        if exposure_snapshot is None:
            raise ValueError("new candidate freeze requires an authoritative exposure snapshot")
        assessment = assess_holdout_exposure(
            exposure_snapshot,
            source_system=exposure_source_system,
            source_lineage=exposure_source_lineage,
            symbol=exposure_symbol,
            start=_time(holdout_start, "holdout_start"),
            end_exclusive=_time(holdout_end, "holdout_end_exclusive"),
        )
        if assessment.outcome != "UNSEEN":
            raise ValueError("candidate holdout cannot be frozen: " + "; ".join(assessment.reasons))
        return cls._create(
            family_id=family_id,
            candidate_id=candidate_id,
            identities=identities,
            fill_mode=fill_mode,
            holdout_start=holdout_start,
            holdout_end_exclusive=holdout_end,
            candidate_handoff_id=handoff_id,
            _handoff_verified=True,
            methodology_verification_version=TICKET118_HANDOFF_VERIFICATION_VERSION,
            exposure_snapshot_id=assessment.snapshot_id,
            exposure_outcome=assessment.outcome,
            exposure_source_system=exposure_source_system,
            exposure_source_lineage=exposure_source_lineage,
            exposure_symbol=exposure_symbol.upper(),
            exposure_source_origin_identity=str(ticket16_contract["source_origin_identity"]),
            exposure_source_dataset_identity=str(ticket16_contract["source_dataset_identity"]),
            exposure_interval=str(ticket16_contract["interval"]),
            exposure_derivation_policy=str(ticket16_contract["derivation_policy"]),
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


def _bundle_gate_matrix(
    freeze: HoldoutFreeze,
    minute: HoldoutPathResult,
    event: HoldoutPathResult,
) -> dict[str, bool]:
    gates = _path_gates("minute", minute) | _path_gates("event", event)
    gates["minute.fill_mode_matches_freeze"] = minute.fill_mode == freeze.fill_mode
    gates["event.fill_mode_matches_freeze"] = event.fill_mode == freeze.fill_mode
    gates["fidelity.return_difference"] = abs(minute.net_return - event.net_return) <= Decimal(
        "0.01"
    )
    gates["fidelity.max_drawdown_difference"] = abs(
        minute.max_drawdown - event.max_drawdown
    ) <= Decimal("0.01")
    return dict(sorted(gates.items()))


def _evaluate_holdout_bundle(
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
    gates = _bundle_gate_matrix(freeze, minute, event)
    unresolved = tuple(name for name, passed in sorted(gates.items()) if not passed)
    payload: dict[str, object] = {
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
    candidate_id: str | None = None
    family_id: str | None = None
    holdout_start: str | None = None
    holdout_end_exclusive: str | None = None
    candidate_handoff_id: str | None = None
    methodology_verification_version: str | None = None
    holdout_identities: Mapping[str, str] | None = None
    transfer_receipt_id: str | None = None
    verifier_id: str | None = None
    admission_observed_hashes: Mapping[str, str] | None = None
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


def _require_current_package_methodology(package: PaperCandidatePackage) -> None:
    if (
        package.methodology_verification_version != TICKET118_HANDOFF_VERIFICATION_VERSION
        or not isinstance(package.candidate_handoff_id, str)
        or not package.candidate_handoff_id
        or not isinstance(package.freeze_id, str)
        or not package.freeze_id
    ):
        raise ValueError(
            "historical package methodology requires Ticket 118 requalification before a new lifecycle transition"
        )


def _prepare_package(
    bundle: HoldoutBundle,
    *,
    artifacts: Mapping[str, bytes],
    incidents: tuple[str, ...] = (),
    warnings: tuple[str, ...] = (),
) -> PaperCandidatePackage:
    _validate_freeze_facts(bundle.freeze)
    if bundle.unresolved_gates or not all(bundle.gate_matrix.values()):
        raise ValueError(f"cannot prepare package with unresolved gates: {bundle.unresolved_gates}")
    if not artifacts or any(
        not name or not isinstance(data, bytes) or not data for name, data in artifacts.items()
    ):
        raise ValueError("paper-candidate package requires named, non-empty artifact bytes")
    artifact_hashes = {
        name: f"sha256:{hashlib.sha256(content).hexdigest()}"
        for name, content in sorted(artifacts.items())
    }
    replay_fingerprints = (
        bundle.minute_result.replay_fingerprint,
        bundle.event_result.replay_fingerprint,
    )
    freeze = bundle.freeze
    manifest = {
        "bundle_id": bundle.bundle_id,
        "family_id": freeze.family_id,
        "candidate_id": freeze.candidate_id,
        "candidate_handoff_id": freeze.candidate_handoff_id,
        "methodology_verification_version": freeze.methodology_verification_version,
        "freeze_id": freeze.freeze_id,
        "holdout_range": {
            "start": freeze.holdout_start.isoformat(),
            "end_exclusive": freeze.holdout_end_exclusive.isoformat(),
        },
        "holdout_identities": dict(freeze.identities),
        "artifact_hashes": artifact_hashes,
        "gate_matrix": dict(bundle.gate_matrix),
        "unresolved_gates": bundle.unresolved_gates,
        "incidents": incidents,
        "warnings": warnings,
        "replay_fingerprints": replay_fingerprints,
    }
    manifest_hash = _identity("paper-candidate-package-manifest/v1", manifest)
    package_id = _identity(
        "paper-candidate-package/v1",
        {"manifest_hash": manifest_hash, "candidate_id": freeze.candidate_id},
    )
    return PaperCandidatePackage(
        schema="paper-candidate-package/v1",
        package_id=package_id,
        state="PREPARED",
        holdout_bundle_id=bundle.bundle_id,
        freeze_id=freeze.freeze_id,
        artifact_hashes=MappingProxyType(artifact_hashes),
        gate_matrix=MappingProxyType(dict(bundle.gate_matrix)),
        unresolved_gates=(),
        incidents=incidents,
        warnings=warnings,
        replay_fingerprints=replay_fingerprints,
        manifest_hash=manifest_hash,
        history=(_action("PREPARE", package_id, 1, manifest_hash),),
        candidate_id=freeze.candidate_id,
        family_id=freeze.family_id,
        holdout_start=freeze.holdout_start.isoformat(),
        holdout_end_exclusive=freeze.holdout_end_exclusive.isoformat(),
        candidate_handoff_id=freeze.candidate_handoff_id,
        methodology_verification_version=freeze.methodology_verification_version,
        holdout_identities=MappingProxyType(dict(freeze.identities)),
    )


def seal_package(package: PaperCandidatePackage) -> PaperCandidatePackage:
    _require_current_package_methodology(package)
    if package.state != "PREPARED" or len(package.history) != 1:
        raise ValueError("only a PREPARED package can be sealed")
    action = _action("SEAL", package.package_id, len(package.history) + 1, package.manifest_hash)
    return replace(package, state="SEALED", history=package.history + (action,))


def transfer_package(package: PaperCandidatePackage, *, receipt_id: str) -> PaperCandidatePackage:
    _require_current_package_methodology(package)
    if package.state != "SEALED" or len(package.history) != 2:
        raise ValueError("package must be SEALED before transfer")
    if not receipt_id or package.transfer_receipt_id is not None:
        raise ValueError("transfer receipt identity is required")
    action = _action("TRANSFER", package.package_id, len(package.history) + 1, receipt_id)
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
    observed_artifact_bytes: Mapping[str, bytes] | None = None,
) -> PaperCandidatePackage:
    _require_current_package_methodology(package)
    if package.state != "TRANSFERRED" or len(package.history) != 3:
        raise ValueError("package must be TRANSFERRED before verification")
    if not verifier_id:
        raise ValueError("Operations verifier identity is required")
    if observed_artifact_hashes is None and observed_artifact_bytes is None:
        raise ValueError("independent artifact verification is required")
    observed = dict(observed_artifact_hashes or {})
    if observed_artifact_bytes is not None:
        if not observed_artifact_bytes or any(
            not name or not isinstance(data, bytes) or not data
            for name, data in observed_artifact_bytes.items()
        ):
            raise ValueError("independent artifact verification requires non-empty artifact bytes")
        byte_hashes = {
            name: f"sha256:{hashlib.sha256(data).hexdigest()}"
            for name, data in sorted(observed_artifact_bytes.items())
        }
        if observed and observed != byte_hashes:
            raise ValueError("independent artifact verification inputs disagree")
        observed = byte_hashes
    if (
        not observed
        or set(observed) != set(package.artifact_hashes)
        or any(not _is_sha256_digest(value) for value in observed.values())
        or observed != dict(package.artifact_hashes)
    ):
        raise ValueError("independent artifact verification failed")
    if package.unresolved_gates:
        raise ValueError("package admission requires zero unresolved gates")
    evidence = {"verifier_id": verifier_id, "observed_artifact_hashes": observed}
    action = _action("VERIFY_ADMIT", package.package_id, len(package.history) + 1, evidence)
    return replace(
        package,
        state="ADMITTED",
        verifier_id=verifier_id,
        admission_observed_hashes=MappingProxyType(observed),
        history=package.history + (action,),
        paper_start_authorized=False,
    )


def _is_sha256_digest(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("sha256:") or len(value) != 71:
        return False
    return all(character in "0123456789abcdef" for character in value[7:])


def _json_payload(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _package_payload(package: PaperCandidatePackage) -> dict[str, object]:
    payload: dict[str, object] = {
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
        "candidate_id": package.candidate_id,
        "family_id": package.family_id,
        "holdout_start": package.holdout_start,
        "holdout_end_exclusive": package.holdout_end_exclusive,
        "candidate_handoff_id": package.candidate_handoff_id,
        "holdout_identities": (
            dict(package.holdout_identities) if package.holdout_identities is not None else None
        ),
        "transfer_receipt_id": package.transfer_receipt_id,
        "verifier_id": package.verifier_id,
        "admission_observed_hashes": (
            dict(package.admission_observed_hashes)
            if package.admission_observed_hashes is not None
            else None
        ),
        "paper_start_authorized": package.paper_start_authorized,
    }
    if package.methodology_verification_version is not None:
        payload["methodology_verification_version"] = package.methodology_verification_version
    return payload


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
        candidate_id=(str(payload["candidate_id"]) if payload.get("candidate_id") else None),
        family_id=(str(payload["family_id"]) if payload.get("family_id") else None),
        holdout_start=(str(payload["holdout_start"]) if payload.get("holdout_start") else None),
        holdout_end_exclusive=(
            str(payload["holdout_end_exclusive"]) if payload.get("holdout_end_exclusive") else None
        ),
        candidate_handoff_id=(
            str(payload["candidate_handoff_id"]) if payload.get("candidate_handoff_id") else None
        ),
        methodology_verification_version=(
            str(payload["methodology_verification_version"])
            if payload.get("methodology_verification_version") is not None
            else None
        ),
        holdout_identities=(
            MappingProxyType(
                {str(key): str(value) for key, value in dict(payload["holdout_identities"]).items()}  # type: ignore[call-overload]
            )
            if isinstance(payload.get("holdout_identities"), Mapping)
            else None
        ),
        transfer_receipt_id=(
            str(payload["transfer_receipt_id"])
            if payload.get("transfer_receipt_id") is not None
            else None
        ),
        verifier_id=(
            str(payload["verifier_id"]) if payload.get("verifier_id") is not None else None
        ),
        admission_observed_hashes=(
            MappingProxyType(
                {
                    str(key): str(value)
                    for key, value in dict(payload["admission_observed_hashes"]).items()  # type: ignore[call-overload]
                }
            )
            if isinstance(payload.get("admission_observed_hashes"), Mapping)
            else None
        ),
        paper_start_authorized=bool(payload["paper_start_authorized"]),
    )


def _freeze_identity_payload(freeze: HoldoutFreeze) -> dict[str, object]:
    payload: dict[str, object] = {
        "family_id": freeze.family_id,
        "candidate_id": freeze.candidate_id,
        "identities": dict(sorted(freeze.identities.items())),
        "execution_policy": conservative_execution_policy(),
        "holdout_start": freeze.holdout_start,
        "holdout_end_exclusive": freeze.holdout_end_exclusive,
        "candidate_handoff_id": freeze.candidate_handoff_id,
        "handoff_verified": freeze._handoff_verified,
    }
    if freeze.schema in {"holdout-freeze/v2", "holdout-freeze/v3"}:
        payload["methodology_verification_version"] = freeze.methodology_verification_version
    if freeze.schema == "holdout-freeze/v3":
        payload["exposure"] = {
            "snapshot_id": freeze.exposure_snapshot_id,
            "outcome": freeze.exposure_outcome,
            "source_system": freeze.exposure_source_system,
            "source_lineage": freeze.exposure_source_lineage,
            "symbol": freeze.exposure_symbol,
            "source_origin_identity": freeze.exposure_source_origin_identity,
            "source_dataset_identity": freeze.exposure_source_dataset_identity,
            "interval": freeze.exposure_interval,
            "derivation_policy": freeze.exposure_derivation_policy,
        }
    return payload


_CANDIDATE_HANDOFF_IDENTITY_VERSION = "ticket20-candidate-handoff/v4"


def _validate_freeze_facts(freeze: HoldoutFreeze) -> None:
    if (
        freeze.schema not in {"holdout-freeze/v2", "holdout-freeze/v3"}
        or not freeze._handoff_verified
        or freeze.methodology_verification_version != TICKET118_HANDOFF_VERIFICATION_VERSION
        or not isinstance(freeze.candidate_handoff_id, str)
        or not freeze.candidate_handoff_id
        or not isinstance(freeze.family_id, str)
        or not freeze.family_id
        or not isinstance(freeze.candidate_id, str)
        or not freeze.candidate_id
        or set(freeze.identities) != REQUIRED_FREEZE_IDENTITIES
        or any(not isinstance(value, str) or not value for value in freeze.identities.values())
        or freeze.fill_mode != CONSERVATIVE_FILL_MODE
    ):
        raise ValueError("durable holdout evaluation requires a complete verified candidate freeze")
    start = freeze.holdout_start
    end = freeze.holdout_end_exclusive
    if end <= start or end != add_months(start, HOLDOUT_MONTHS):
        raise ValueError(
            f"candidate freeze must bind exactly {HOLDOUT_MONTHS} consecutive holdout months"
        )

    expected_candidate = _identity(
        "ticket20-candidate/v1",
        {
            "family_id": freeze.family_id,
            "ticket18_trial_family_identity": freeze.identities["ticket18_trial_family"],
            "execution_configuration_identity": freeze.identities["candidate_configuration"],
            "finalist_identity": freeze.identities["finalist"],
        },
    )
    if expected_candidate != freeze.candidate_id:
        raise ValueError("candidate freeze does not bind the exact Ticket 18 finalist")
    expected_handoff = _identity(
        _CANDIDATE_HANDOFF_IDENTITY_VERSION,
        {
            "candidate_id": freeze.candidate_id,
            "selection_artifact_id": freeze.identities["candidate_selection_artifact"],
            "ticket16_artifact_id": freeze.identities["ticket16_evidence"],
            "ticket17_artifact_id": freeze.identities["ticket17_evidence"],
            "methodology_verification_version": TICKET118_HANDOFF_VERIFICATION_VERSION,
            "holdout_start": start.isoformat(),
            "holdout_end_exclusive": end.isoformat(),
            "holdout_dataset_identity": freeze.identities["locked_holdout_dataset"],
        },
    )
    if expected_handoff != freeze.candidate_handoff_id:
        raise ValueError("candidate freeze does not bind the exact Ticket 16 holdout boundary")
    if freeze.schema == "holdout-freeze/v3" and (
        not all(
            (
                freeze.exposure_snapshot_id,
                freeze.exposure_source_system,
                freeze.exposure_source_lineage,
                freeze.exposure_symbol,
                freeze.exposure_source_origin_identity,
                freeze.exposure_source_dataset_identity,
                freeze.exposure_interval,
                freeze.exposure_derivation_policy,
            )
        )
        or freeze.exposure_outcome != "UNSEEN"
    ):
        raise ValueError("candidate freeze lacks an unseen exposure snapshot binding")
    if freeze.freeze_id != _identity(freeze.schema, _freeze_identity_payload(freeze)):
        raise ValueError("candidate freeze identity does not match its bound facts")


def _freeze_payload(freeze: HoldoutFreeze) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema": freeze.schema,
        "freeze_id": freeze.freeze_id,
        "family_id": freeze.family_id,
        "candidate_id": freeze.candidate_id,
        "identities": dict(freeze.identities),
        "fill_mode": freeze.fill_mode,
        "holdout_start": freeze.holdout_start.isoformat(),
        "holdout_end_exclusive": freeze.holdout_end_exclusive.isoformat(),
        "candidate_handoff_id": freeze.candidate_handoff_id,
        "handoff_verified": freeze._handoff_verified,
    }
    if freeze.schema in {"holdout-freeze/v2", "holdout-freeze/v3"}:
        payload["methodology_verification_version"] = freeze.methodology_verification_version
    if freeze.schema == "holdout-freeze/v3":
        payload["exposure"] = {
            "snapshot_id": freeze.exposure_snapshot_id,
            "outcome": freeze.exposure_outcome,
            "source_system": freeze.exposure_source_system,
            "source_lineage": freeze.exposure_source_lineage,
            "symbol": freeze.exposure_symbol,
            "source_origin_identity": freeze.exposure_source_origin_identity,
            "source_dataset_identity": freeze.exposure_source_dataset_identity,
            "interval": freeze.exposure_interval,
            "derivation_policy": freeze.exposure_derivation_policy,
        }
    return payload


def _freeze_from_payload(payload: Mapping[str, object]) -> HoldoutFreeze:
    identities = _as_mapping(payload.get("identities"), "persisted freeze identities")
    exposure = payload.get("exposure")
    exposure = exposure if isinstance(exposure, Mapping) else {}
    freeze = HoldoutFreeze(
        schema=str(payload["schema"]),
        freeze_id=str(payload["freeze_id"]),
        family_id=str(payload["family_id"]),
        candidate_id=str(payload["candidate_id"]),
        identities=MappingProxyType({str(key): str(value) for key, value in identities.items()}),
        fill_mode=str(payload["fill_mode"]),
        holdout_start=_time(str(payload["holdout_start"]), "holdout_start"),
        holdout_end_exclusive=_time(str(payload["holdout_end_exclusive"]), "holdout_end_exclusive"),
        candidate_handoff_id=(
            str(payload["candidate_handoff_id"])
            if payload.get("candidate_handoff_id") is not None
            else None
        ),
        _handoff_verified=payload.get("handoff_verified") is True,
        methodology_verification_version=(
            str(payload["methodology_verification_version"])
            if payload.get("methodology_verification_version") is not None
            else None
        ),
        exposure_snapshot_id=(
            str(exposure["snapshot_id"]) if exposure.get("snapshot_id") is not None else None
        ),
        exposure_outcome=(
            str(exposure["outcome"]) if exposure.get("outcome") is not None else None
        ),
        exposure_source_system=(
            str(exposure["source_system"]) if exposure.get("source_system") is not None else None
        ),
        exposure_source_lineage=(
            str(exposure["source_lineage"]) if exposure.get("source_lineage") is not None else None
        ),
        exposure_symbol=(str(exposure["symbol"]) if exposure.get("symbol") is not None else None),
        exposure_source_origin_identity=(
            str(exposure["source_origin_identity"])
            if exposure.get("source_origin_identity") is not None
            else None
        ),
        exposure_source_dataset_identity=(
            str(exposure["source_dataset_identity"])
            if exposure.get("source_dataset_identity") is not None
            else None
        ),
        exposure_interval=(
            str(exposure["interval"]) if exposure.get("interval") is not None else None
        ),
        exposure_derivation_policy=(
            str(exposure["derivation_policy"])
            if exposure.get("derivation_policy") is not None
            else None
        ),
    )
    if freeze.schema == "holdout-freeze/v1":
        if freeze.freeze_id != _identity("holdout-freeze/v1", _freeze_identity_payload(freeze)):
            raise ValueError("persisted historical holdout freeze identity is invalid")
    else:
        _validate_freeze_facts(freeze)
    return freeze


def _bundle_identity_payload(bundle: HoldoutBundle) -> dict[str, object]:
    return {
        "freeze_id": bundle.freeze.freeze_id,
        "execution_policy": conservative_execution_policy(),
        "minute_result": asdict(bundle.minute_result),
        "event_result": asdict(bundle.event_result),
        "gate_matrix": dict(bundle.gate_matrix),
    }


def _bundle_payload(bundle: HoldoutBundle) -> dict[str, object]:
    return {
        "schema": bundle.schema,
        "bundle_id": bundle.bundle_id,
        "freeze": _freeze_payload(bundle.freeze),
        "minute_result": asdict(bundle.minute_result),
        "event_result": asdict(bundle.event_result),
        "gate_matrix": dict(bundle.gate_matrix),
        "unresolved_gates": list(bundle.unresolved_gates),
        "status": bundle.status,
        "promotion_eligible": bundle.promotion_eligible,
        "holdout_exposed": False,
    }


def _bundle_from_payload(payload: Mapping[str, object]) -> HoldoutBundle:
    freeze = _freeze_from_payload(_as_mapping(payload.get("freeze"), "persisted freeze"))
    minute = HoldoutPathResult.create(
        **cast(
            dict[str, Any],
            _as_mapping(payload.get("minute_result"), "persisted minute result"),
        )
    )
    event = HoldoutPathResult.create(
        **cast(
            dict[str, Any],
            _as_mapping(payload.get("event_result"), "persisted event result"),
        )
    )
    gates = _as_mapping(payload.get("gate_matrix"), "persisted gate matrix")
    bundle = HoldoutBundle(
        schema=str(payload["schema"]),
        bundle_id=str(payload["bundle_id"]),
        freeze=freeze,
        minute_result=minute,
        event_result=event,
        gate_matrix=MappingProxyType({str(key): bool(value) for key, value in gates.items()}),
        unresolved_gates=tuple(str(item) for item in payload["unresolved_gates"]),  # type: ignore[attr-defined]
        status=str(payload["status"]),
        promotion_eligible=bool(payload["promotion_eligible"]),
    )
    expected_gates = _bundle_gate_matrix(freeze, minute, event)
    expected_unresolved = tuple(name for name, passed in expected_gates.items() if not passed)
    expected_status = "SEALED" if not expected_unresolved else "BLOCKED"
    if (
        bundle.schema != "sealed-holdout-bundle/v1"
        or dict(bundle.gate_matrix) != expected_gates
        or bundle.unresolved_gates != expected_unresolved
        or bundle.status != expected_status
        or bundle.promotion_eligible is not (not expected_unresolved)
    ):
        raise ValueError("persisted holdout bundle gates or status are inconsistent with its paths")
    if bundle.bundle_id != _identity("sealed-holdout-bundle/v1", _bundle_identity_payload(bundle)):
        raise ValueError("persisted holdout bundle identity is invalid")
    return bundle


def _package_manifest(package: PaperCandidatePackage) -> dict[str, object]:
    if (
        package.candidate_id is None
        or package.family_id is None
        or package.holdout_start is None
        or package.holdout_end_exclusive is None
        or package.holdout_identities is None
    ):
        raise ValueError("legacy package is readable but cannot enter a new lifecycle write")
    manifest: dict[str, object] = {
        "bundle_id": package.holdout_bundle_id,
        "family_id": package.family_id,
        "candidate_id": package.candidate_id,
        "candidate_handoff_id": package.candidate_handoff_id,
        "methodology_verification_version": package.methodology_verification_version,
        "freeze_id": package.freeze_id,
        "holdout_range": {
            "start": package.holdout_start,
            "end_exclusive": package.holdout_end_exclusive,
        },
        "holdout_identities": dict(package.holdout_identities),
        "artifact_hashes": dict(package.artifact_hashes),
        "gate_matrix": dict(package.gate_matrix),
        "unresolved_gates": package.unresolved_gates,
        "incidents": package.incidents,
        "warnings": package.warnings,
        "replay_fingerprints": package.replay_fingerprints,
    }
    if package.methodology_verification_version is None:
        manifest.pop("methodology_verification_version")
    return manifest


def _expected_package_history(package: PaperCandidatePackage) -> tuple[PackageAction, ...]:
    if package.state not in SQLiteHoldoutPackageStore._states:
        raise ValueError("unknown package lifecycle state")
    actions = [_action("PREPARE", package.package_id, 1, package.manifest_hash)]
    if package.state in {"SEALED", "TRANSFERRED", "ADMITTED"}:
        actions.append(_action("SEAL", package.package_id, 2, package.manifest_hash))
    if package.state in {"TRANSFERRED", "ADMITTED"}:
        if not package.transfer_receipt_id:
            raise ValueError("TRANSFERRED package requires a receipt identity")
        actions.append(_action("TRANSFER", package.package_id, 3, package.transfer_receipt_id))
    elif package.transfer_receipt_id is not None:
        raise ValueError("transfer receipt is only permitted in TRANSFERRED or ADMITTED state")
    if package.state == "ADMITTED":
        if not package.verifier_id or package.admission_observed_hashes is None:
            raise ValueError("ADMITTED package requires independent verification facts")
        hashes = dict(package.admission_observed_hashes)
        if (
            not hashes
            or hashes != dict(package.artifact_hashes)
            or any(not _is_sha256_digest(value) for value in hashes.values())
        ):
            raise ValueError("ADMITTED package independent hashes are invalid")
        actions.append(
            _action(
                "VERIFY_ADMIT",
                package.package_id,
                4,
                {"verifier_id": package.verifier_id, "observed_artifact_hashes": hashes},
            )
        )
    elif package.verifier_id is not None or package.admission_observed_hashes is not None:
        raise ValueError("verification facts are only permitted when admitting a package")
    return tuple(actions)


def _validate_package(
    package: PaperCandidatePackage, *, require_current_methodology: bool = True
) -> None:
    if require_current_methodology:
        _require_current_package_methodology(package)
    if package.paper_start_authorized is not False:
        raise ValueError("paper start authority is never part of package admission")
    if package.schema != "paper-candidate-package/v1" or package.unresolved_gates:
        raise ValueError("new package writes require a valid schema and zero unresolved gates")
    if not package.gate_matrix or not all(package.gate_matrix.values()):
        raise ValueError("new package writes require a fully passing gate matrix")
    if not package.artifact_hashes or any(
        not name or not _is_sha256_digest(value) for name, value in package.artifact_hashes.items()
    ):
        raise ValueError("package artifact hashes must be named, non-empty SHA-256 digests")
    if (
        package.holdout_identities is None
        or set(package.holdout_identities) != REQUIRED_FREEZE_IDENTITIES
    ):
        raise ValueError("package must preserve the complete freeze identity set")
    if any(not value for value in package.holdout_identities.values()):
        raise ValueError("package freeze identities cannot be empty")
    if not package.candidate_handoff_id:
        raise ValueError("new package writes require a bound candidate handoff")
    try:
        start = _time(package.holdout_start or "", "holdout_start")
        end = _time(package.holdout_end_exclusive or "", "holdout_end_exclusive")
    except ValueError as exc:
        raise ValueError("package holdout range is incomplete") from exc
    if end <= start:
        raise ValueError("package holdout range is invalid")
    expected_manifest = _identity("paper-candidate-package-manifest/v1", _package_manifest(package))
    expected_package = _identity(
        "paper-candidate-package/v1",
        {"manifest_hash": expected_manifest, "candidate_id": package.candidate_id},
    )
    if package.manifest_hash != expected_manifest or package.package_id != expected_package:
        raise ValueError("package manifest or package identity does not match its immutable facts")
    if package.history != _expected_package_history(package):
        raise ValueError("package action history does not match its lifecycle facts")


def _package_immutable_facts(package: PaperCandidatePackage) -> dict[str, object]:
    payload = _package_payload(package)
    for key in (
        "state",
        "history",
        "transfer_receipt_id",
        "verifier_id",
        "admission_observed_hashes",
        "paper_start_authorized",
    ):
        payload.pop(key)
    return payload


def _validate_transition(current: PaperCandidatePackage, proposed: PaperCandidatePackage) -> None:
    if proposed.state == current.state:
        raise ValueError("same-state package writes must be byte-identical")
    current_index = SQLiteHoldoutPackageStore._states.index(current.state)
    proposed_index = SQLiteHoldoutPackageStore._states.index(proposed.state)
    if proposed_index != current_index + 1:
        raise ValueError("package lifecycle transition is not sequential")
    if _package_immutable_facts(current) != _package_immutable_facts(proposed):
        raise ValueError("package transition changed immutable package facts")
    if (
        proposed.history[:-1] != current.history
        or len(proposed.history) != len(current.history) + 1
        or proposed.paper_start_authorized is not False
    ):
        raise ValueError(
            "package transition allowlist permits one action and its declared fields only"
        )
    expected = _expected_package_history(proposed)
    if proposed.history != expected:
        raise ValueError("package transition action does not match its allowlist")


@contextmanager
def _write_transaction(connection: sqlite3.Connection) -> Iterator[None]:
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()


@dataclass(frozen=True, slots=True)
class HoldoutConsumptionMetadata:
    """Metadata-only projection of one durable family consumption row."""

    family_id: str
    candidate_id: str
    status: str
    freeze_id: str | None
    holdout_start: str | None
    holdout_end_exclusive: str | None
    bundle_intent_id: str | None


@dataclass(frozen=True, slots=True)
class HoldoutLifecycleMetadata:
    """One SQLite snapshot of exposure lineage and family consumption."""

    snapshot: ExposureSnapshot
    consumption: HoldoutConsumptionMetadata | None


class SQLiteHoldoutPackageStore:
    """Durable single-use holdout and immutable package lifecycle boundary."""

    _states = ("PREPARED", "SEALED", "TRANSFERRED", "ADMITTED")

    def __init__(self, path: Path, *, check_same_thread: bool = True) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(path, timeout=30, check_same_thread=check_same_thread)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA busy_timeout=30000")
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS holdout_consumption (
                family_id TEXT PRIMARY KEY,
                candidate_id TEXT NOT NULL,
                bundle_id TEXT NOT NULL,
                freeze_id TEXT,
                holdout_start TEXT,
                holdout_end_exclusive TEXT,
                bundle_intent_id TEXT,
                status TEXT NOT NULL DEFAULT 'LEGACY',
                bundle_payload TEXT,
                failure_reason TEXT
            );
            CREATE TABLE IF NOT EXISTS holdout_exposure_snapshots (
                snapshot_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS holdout_exposure_active (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                snapshot_id TEXT NOT NULL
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
        columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(holdout_consumption)")
        }
        migrations = {
            "freeze_id": "TEXT",
            "holdout_start": "TEXT",
            "holdout_end_exclusive": "TEXT",
            "bundle_intent_id": "TEXT",
            "status": "TEXT NOT NULL DEFAULT 'LEGACY'",
            "bundle_payload": "TEXT",
            "failure_reason": "TEXT",
        }
        for column, declaration in migrations.items():
            if column not in columns:
                self._connection.execute(
                    f"ALTER TABLE holdout_consumption ADD COLUMN {column} {declaration}"
                )
        self._ensure_historical_exposure_baseline()

    def close(self) -> None:
        self._connection.close()

    def _active_exposure_snapshot(self) -> ExposureSnapshot:
        row = self._connection.execute(
            "SELECT s.payload_json FROM holdout_exposure_active AS a "
            "JOIN holdout_exposure_snapshots AS s ON s.snapshot_id = a.snapshot_id "
            "WHERE a.singleton = 1"
        ).fetchone()
        if row is None:
            raise ValueError("authoritative historical exposure snapshot is unavailable")
        return snapshot_from_payload(json.loads(str(row[0])))

    def _ensure_historical_exposure_baseline(self) -> None:
        baseline = historical_baseline_snapshot()
        with _write_transaction(self._connection):
            row = self._connection.execute(
                "SELECT snapshot_id FROM holdout_exposure_active WHERE singleton = 1"
            ).fetchone()
            if row is None:
                self._connection.execute(
                    "INSERT INTO holdout_exposure_snapshots VALUES (?, ?)",
                    (baseline.snapshot_id, _json_payload(snapshot_payload(baseline))),
                )
                self._connection.execute(
                    "INSERT INTO holdout_exposure_active VALUES (1, ?)",
                    (baseline.snapshot_id,),
                )
            else:
                active = self._active_exposure_snapshot()
                required = {
                    json.dumps(item.metadata(), sort_keys=True) for item in baseline.records
                }
                actual = {json.dumps(item.metadata(), sort_keys=True) for item in active.records}
                if not required <= actual:
                    raise ValueError("historical Tickets 49–51 exposure metadata was removed")
                required_unknown = {
                    json.dumps(item.metadata(), sort_keys=True) for item in baseline.uncertainties
                }
                actual_unknown = {
                    json.dumps(item.metadata(), sort_keys=True) for item in active.uncertainties
                }
                if not required_unknown <= actual_unknown:
                    raise ValueError("historical Ticket 112 exposure uncertainty was removed")

    def current_exposure_snapshot(self) -> ExposureSnapshot:
        return self._active_exposure_snapshot()

    def lifecycle_metadata(self, family_id: str) -> "HoldoutLifecycleMetadata":
        """Read the active exposure inventory and family consumption atomically.

        The result contains metadata only. It never includes a sealed bundle or
        any holdout-derived values, and callers must still bind the result to a
        backend-resolved project and candidate before using it.
        """
        if not family_id:
            raise ValueError("holdout family identity is required")
        if self._connection.in_transaction:
            raise RuntimeError("holdout lifecycle metadata requires an idle store connection")
        self._connection.execute("BEGIN")
        try:
            snapshot = self._active_exposure_snapshot()
            row = self._connection.execute(
                "SELECT family_id, candidate_id, status, freeze_id, holdout_start, "
                "holdout_end_exclusive, bundle_intent_id "
                "FROM holdout_consumption WHERE family_id = ?",
                (family_id,),
            ).fetchone()
            consumption = (
                HoldoutConsumptionMetadata(
                    family_id=str(row["family_id"]),
                    candidate_id=str(row["candidate_id"]),
                    status=str(row["status"]),
                    freeze_id=row["freeze_id"],
                    holdout_start=row["holdout_start"],
                    holdout_end_exclusive=row["holdout_end_exclusive"],
                    bundle_intent_id=row["bundle_intent_id"],
                )
                if row is not None
                else None
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        return HoldoutLifecycleMetadata(snapshot=snapshot, consumption=consumption)

    def activate_exposure_snapshot(self, snapshot: ExposureSnapshot) -> None:
        """Append a reviewed metadata inventory without erasing prior exposure."""
        verified = ExposureSnapshot.create(
            snapshot.records, snapshot.coverage, snapshot.uncertainties
        )
        if verified.snapshot_id != snapshot.snapshot_id:
            raise ValueError("exposure snapshot identity is invalid")
        with _write_transaction(self._connection):
            active = self._active_exposure_snapshot()
            if (
                snapshot.snapshot_id != active.snapshot_id
                and self._connection.execute(
                    "SELECT 1 FROM holdout_consumption WHERE status = 'CLAIMED' LIMIT 1"
                ).fetchone()
                is not None
            ):
                raise ValueError(
                    "exposure inventory cannot change while a holdout evaluation is claimed"
                )
            for name in ("records", "coverage", "uncertainties"):
                old = {
                    json.dumps(item.metadata(), sort_keys=True) for item in getattr(active, name)
                }
                new = {
                    json.dumps(item.metadata(), sort_keys=True) for item in getattr(snapshot, name)
                }
                if not old <= new:
                    raise ValueError("exposure snapshot cannot erase existing lineage or coverage")
            payload = _json_payload(snapshot_payload(snapshot))
            self._connection.execute(
                "INSERT OR IGNORE INTO holdout_exposure_snapshots VALUES (?, ?)",
                (snapshot.snapshot_id, payload),
            )
            row = self._connection.execute(
                "SELECT payload_json FROM holdout_exposure_snapshots WHERE snapshot_id = ?",
                (snapshot.snapshot_id,),
            ).fetchone()
            if row is None or row[0] != payload:
                raise ValueError(
                    "immutable exposure snapshot identity already has different metadata"
                )
            self._connection.execute(
                "UPDATE holdout_exposure_active SET snapshot_id = ? WHERE singleton = 1",
                (snapshot.snapshot_id,),
            )

    def consumed_candidate(self, family_id: str) -> str | None:
        row = self._connection.execute(
            "SELECT candidate_id FROM holdout_consumption WHERE family_id = ?",
            (family_id,),
        ).fetchone()
        return str(row["candidate_id"]) if row else None

    def _bundle_intent(self, freeze: HoldoutFreeze) -> str:
        return _identity(
            "sealed-holdout-bundle-intent/v1",
            {
                "family_id": freeze.family_id,
                "candidate_id": freeze.candidate_id,
                "freeze_id": freeze.freeze_id,
                "holdout_start": freeze.holdout_start,
                "holdout_end_exclusive": freeze.holdout_end_exclusive,
            },
        )

    def _validate_freeze(self, freeze: HoldoutFreeze) -> None:
        _validate_freeze_facts(freeze)
        if (
            freeze.schema != "holdout-freeze/v3"
            or freeze.methodology_verification_version != TICKET118_HANDOFF_VERIFICATION_VERSION
        ):
            raise ValueError("new holdout evaluation requires an exposure-bound Ticket 118 freeze")

    def evaluate(
        self,
        freeze: HoldoutFreeze,
        *,
        minute_runner: Callable[[], HoldoutPathResult],
        event_runner: Callable[[], HoldoutPathResult],
        resume_after_restart: bool = False,
    ) -> HoldoutBundle:
        """Commit family intent before running either deterministic holdout path.

        `resume_after_restart` is for the exact frozen intent only and may be
        used after the prior evaluator is confirmed stopped. It repeats both
        paths without exposing any earlier partial result.
        """
        self._validate_freeze(freeze)
        intent_id = self._bundle_intent(freeze)
        sealed_bundle: HoldoutBundle | None = None
        with _write_transaction(self._connection):
            snapshot = self._active_exposure_snapshot()
            if freeze.exposure_snapshot_id != snapshot.snapshot_id:
                raise ValueError("holdout exposure snapshot is stale or unavailable")
            exposure = assess_holdout_exposure(
                snapshot,
                source_system=freeze.exposure_source_system or "",
                source_lineage=freeze.exposure_source_lineage or "",
                symbol=freeze.exposure_symbol or "",
                start=freeze.holdout_start,
                end_exclusive=freeze.holdout_end_exclusive,
            )
            if exposure.outcome != "UNSEEN" or freeze.exposure_outcome != "UNSEEN":
                raise ValueError(
                    "holdout exposure gate refused evaluation: " + "; ".join(exposure.reasons)
                )
            row = self._connection.execute(
                "SELECT * FROM holdout_consumption WHERE family_id = ?",
                (freeze.family_id,),
            ).fetchone()
            if row is None:
                self._connection.execute(
                    """
                    INSERT INTO holdout_consumption(
                        family_id, candidate_id, bundle_id, freeze_id, holdout_start,
                        holdout_end_exclusive, bundle_intent_id, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'CLAIMED')
                    """,
                    (
                        freeze.family_id,
                        freeze.candidate_id,
                        intent_id,
                        freeze.freeze_id,
                        freeze.holdout_start.isoformat(),
                        freeze.holdout_end_exclusive.isoformat(),
                        intent_id,
                    ),
                )
            else:
                consumed = str(row["candidate_id"])
                if consumed != freeze.candidate_id:
                    raise ValueError(
                        f"holdout family already consumed by candidate {consumed}; "
                        "runner-up substitution is prohibited"
                    )
                if row["status"] == "LEGACY":
                    raise ValueError(
                        "legacy holdout consumption is readable but cannot authorize a new evaluation"
                    )
                if (
                    row["freeze_id"] != freeze.freeze_id
                    or row["holdout_start"] != freeze.holdout_start.isoformat()
                    or row["holdout_end_exclusive"] != freeze.holdout_end_exclusive.isoformat()
                    or row["bundle_intent_id"] != intent_id
                ):
                    raise ValueError(
                        f"holdout family already consumed by candidate {consumed} under another freeze"
                    )
                if row["status"] == "SEALED":
                    if not row["bundle_payload"]:
                        raise ValueError("sealed holdout bundle payload is missing")
                    sealed_bundle = _bundle_from_payload(json.loads(str(row["bundle_payload"])))
                elif row["status"] == "CLAIMED":
                    raise ValueError(
                        "claimed holdout intent may still have an active evaluator; "
                        "restart recovery requires a separate stopped-worker procedure"
                    )
                elif row["status"] == "FAILED":
                    if not resume_after_restart:
                        raise ValueError(
                            "exact holdout intent requires explicit restart recovery before re-evaluation"
                        )
                    self._connection.execute(
                        """
                        UPDATE holdout_consumption SET status = 'CLAIMED', failure_reason = NULL
                        WHERE family_id = ? AND candidate_id = ? AND freeze_id = ?
                        """,
                        (freeze.family_id, freeze.candidate_id, freeze.freeze_id),
                    )
                else:
                    raise ValueError("holdout family has an unsupported durable lifecycle state")

        if sealed_bundle is not None:
            return replace(sealed_bundle, holdout_exposed=True)

        try:
            bundle = _evaluate_holdout_bundle(
                freeze,
                minute_runner=minute_runner,
                event_runner=event_runner,
            )
        except Exception as exc:
            with _write_transaction(self._connection):
                self._connection.execute(
                    """
                    UPDATE holdout_consumption SET status = 'FAILED', failure_reason = ?
                    WHERE family_id = ? AND candidate_id = ? AND freeze_id = ?
                        AND bundle_intent_id = ? AND status = 'CLAIMED'
                    """,
                    (
                        f"{type(exc).__name__}: {exc}",
                        freeze.family_id,
                        freeze.candidate_id,
                        freeze.freeze_id,
                        intent_id,
                    ),
                )
            raise

        persisted = _bundle_payload(bundle)
        with _write_transaction(self._connection):
            cursor = self._connection.execute(
                """
                UPDATE holdout_consumption SET bundle_id = ?, status = 'SEALED',
                    bundle_payload = ?, failure_reason = NULL
                WHERE family_id = ? AND candidate_id = ? AND freeze_id = ?
                    AND bundle_intent_id = ? AND status = 'CLAIMED'
                """,
                (
                    bundle.bundle_id,
                    _json_payload(persisted),
                    freeze.family_id,
                    freeze.candidate_id,
                    freeze.freeze_id,
                    intent_id,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("durable holdout claim changed before atomic bundle sealing")
        return replace(bundle, holdout_exposed=True)

    def expose(self, bundle: HoldoutBundle) -> HoldoutBundle:
        row = self._connection.execute(
            "SELECT * FROM holdout_consumption WHERE family_id = ?",
            (bundle.freeze.family_id,),
        ).fetchone()
        if (
            row is None
            or row["status"] != "SEALED"
            or row["candidate_id"] != bundle.freeze.candidate_id
            or row["freeze_id"] != bundle.freeze.freeze_id
            or row["bundle_id"] != bundle.bundle_id
            or not row["bundle_payload"]
        ):
            raise ValueError("holdout exposure requires the matching durable sealed bundle")
        stored = _bundle_from_payload(json.loads(str(row["bundle_payload"])))
        if replace(bundle, holdout_exposed=False) != stored:
            raise ValueError("holdout exposure bundle differs from its durable sealed result")
        return replace(stored, holdout_exposed=True)

    def prepare_package(
        self,
        bundle: HoldoutBundle,
        *,
        artifacts: Mapping[str, bytes],
        incidents: tuple[str, ...] = (),
        warnings: tuple[str, ...] = (),
    ) -> PaperCandidatePackage:
        with _write_transaction(self._connection):
            row = self._connection.execute(
                "SELECT * FROM holdout_consumption WHERE family_id = ?",
                (bundle.freeze.family_id,),
            ).fetchone()
            if (
                row is None
                or row["status"] != "SEALED"
                or row["candidate_id"] != bundle.freeze.candidate_id
                or row["freeze_id"] != bundle.freeze.freeze_id
                or row["bundle_id"] != bundle.bundle_id
                or not row["bundle_payload"]
            ):
                raise ValueError(
                    "package preparation requires matching durable consumption and bundle"
                )
            stored_bundle = _bundle_from_payload(json.loads(str(row["bundle_payload"])))
            if replace(bundle, holdout_exposed=False) != stored_bundle:
                raise ValueError("package preparation bundle differs from durable consumption")
            package = _prepare_package(
                stored_bundle,
                artifacts=artifacts,
                incidents=incidents,
                warnings=warnings,
            )
            self._record_new_package(package)
            return package

    def _record_new_package(self, package: PaperCandidatePackage) -> None:
        _validate_package(package)
        payload = _json_payload(_package_payload(package))
        self._connection.execute(
            "INSERT INTO paper_candidate_packages(package_id, state, payload) VALUES (?, ?, ?)",
            (package.package_id, package.state, payload),
        )
        action = package.history[0]
        self._connection.execute(
            """
            INSERT INTO paper_candidate_actions(action_id, package_id, ordinal, action)
            VALUES (?, ?, ?, ?)
            """,
            (action.action_id, package.package_id, 1, action.action),
        )

    def record(self, package: PaperCandidatePackage) -> None:
        proposed_payload = _json_payload(_package_payload(package))
        with _write_transaction(self._connection):
            row = self._connection.execute(
                "SELECT state, payload FROM paper_candidate_packages WHERE package_id = ?",
                (package.package_id,),
            ).fetchone()
            if row is None:
                if package.state != "PREPARED":
                    raise ValueError("first durable package state must be PREPARED")
                _validate_package(package)
                self._record_new_package(package)
                return

            if str(row["state"]) == package.state:
                if str(row["payload"]) != proposed_payload:
                    raise ValueError("same-state package writes must be byte-identical")
                return

            current = _package_from_payload(json.loads(str(row["payload"])))
            if current.candidate_id is None:
                raise ValueError("historical packages remain readable but are immutable")
            _validate_transition(current, package)
            _validate_package(package)
            ordinal = len(current.history) + 1
            action = package.history[-1]
            self._connection.execute(
                "UPDATE paper_candidate_packages SET state = ?, payload = ? WHERE package_id = ?",
                (package.state, proposed_payload, package.package_id),
            )
            self._connection.execute(
                """
                INSERT INTO paper_candidate_actions(action_id, package_id, ordinal, action)
                VALUES (?, ?, ?, ?)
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
        package = _package_from_payload(json.loads(str(row["payload"])))
        if package.candidate_id is not None:
            _validate_package(package, require_current_methodology=False)
        return package


def evaluate_holdout(
    freeze: HoldoutFreeze,
    *,
    store: SQLiteHoldoutPackageStore,
    minute_runner: Callable[[], HoldoutPathResult],
    event_runner: Callable[[], HoldoutPathResult],
    resume_after_restart: bool = False,
) -> HoldoutBundle:
    """Evaluate through the durable family-consumption operation."""
    return store.evaluate(
        freeze,
        minute_runner=minute_runner,
        event_runner=event_runner,
        resume_after_restart=resume_after_restart,
    )


def prepare_package(
    bundle: HoldoutBundle,
    *,
    store: SQLiteHoldoutPackageStore,
    artifacts: Mapping[str, bytes],
    incidents: tuple[str, ...] = (),
    warnings: tuple[str, ...] = (),
) -> PaperCandidatePackage:
    """Prepare only from the durable bundle matching the family claim."""
    return store.prepare_package(
        bundle,
        artifacts=artifacts,
        incidents=incidents,
        warnings=warnings,
    )
