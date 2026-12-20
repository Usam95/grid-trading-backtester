"""Pure, fail-closed policy for ordering one complete Search family.

Evidence is already resolved by backend stores. This module performs no I/O
and has no holdout loader or holdout-value access path.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from backend.panel_robustness_jobs import (
    PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
    TICKET17_ANALYSIS_INPUT_CONTRACT_SCHEMA,
    TICKET17_DEVELOPMENT_DERIVATION_POLICY,
)
from backend.research_candidate_evidence import evaluate_gate_matrix
from backend.research_candidate_dsr import evaluate_search_family_dsr
from backend.research_performance_exposure import PerformanceExposureLedger
from backend.research_candidate_ranking import (
    PRACTICAL_EQUIVALENCE_BAND,
    group_candidate_survivors,
    missing_ranking_metrics,
)
from backend.research_candidate_metrics import apply_ticket16_ranking_metrics
from backend.research_search import (
    _metric_value,
    drawdown_policy_identity,
    has_required_drawdown_policy,
)
from backend.schemas import ResearchSearchJob, ResearchSearchTrial
from gridlab.canonical._identity import content_identity
from gridlab.research.candidate_selection import _fold_cycle_provenance_is_valid
from gridlab.research.methodology import independent_fold_local_evidence
from gridlab.research.panel_robustness import (
    QUALIFICATION_POLICY_ID,
    QUALIFICATION_TRACKS,
    TICKET17_CONCENTRATION_GATE_ID,
    TICKET17_EVIDENCE_SCHEMA,
    TICKET17_ROLLING_ATTRIBUTION_SCHEMA,
)
from gridlab.research.walk_forward import (
    REQUIRED_HARD_GATE_MANIFEST as TICKET16_GATE_MANIFEST,
    REQUIRED_SECTIONS as TICKET16_REQUIRED_SECTIONS,
    ROLLING_FOLDS,
)


TICKET118_SOURCE_START = datetime(2023, 4, 1, tzinfo=timezone.utc)
TICKET118_DEVELOPMENT_END = datetime(2026, 2, 1, tzinfo=timezone.utc)
TICKET118_SOURCE_END = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _utc_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _ticket118_calendar_reasons(evidence: Mapping[str, Any]) -> list[str]:
    contract = evidence.get("data_window_contract")
    if not isinstance(contract, Mapping):
        return ["Ticket 16 Ticket 118 campaign calendar is missing"]
    source = contract.get("source")
    development = contract.get("development")
    if not isinstance(source, Mapping) or not isinstance(development, Mapping):
        return ["Ticket 16 Ticket 118 campaign calendar boundaries are missing"]

    expected = (
        (source, "start", TICKET118_SOURCE_START, "source start"),
        (source, "end_exclusive", TICKET118_SOURCE_END, "source end"),
        (development, "start", TICKET118_SOURCE_START, "development start"),
        (development, "end_exclusive", TICKET118_DEVELOPMENT_END, "development end"),
    )
    reasons = []
    for section, key, expected_value, label in expected:
        if _utc_datetime(section.get(key)) != expected_value:
            reasons.append(
                f"Ticket 16 {label} does not match the Ticket 118 campaign calendar"
            )
    return reasons


def _at(value: Any, path: str) -> Any:
    current = value
    for part in path.split("."):
        current = current.get(part) if isinstance(current, Mapping) else None
    return current


def _ticket16_gate_passes(
    evidence: Mapping[str, Any], gate: Mapping[str, Any]
) -> tuple[bool, str]:
    value = _at(evidence, str(gate["path"]))
    check = gate.get("check")
    if check == "passed":
        if not isinstance(value, Mapping) or type(value.get("passed")) is not bool:
            return False, "passed field is absent"
        return value["passed"], str(value.get("passed"))
    if check == "fold_cycle_provenance":
        if not isinstance(value, list) or len(value) != ROLLING_FOLDS:
            return False, "rolling fold cycle ledger is incomplete"
        passed = all(_fold_cycle_provenance_is_valid(fold) for fold in value)
        return passed, "passed" if passed else "fold cycle provenance did not pass"
    if check == "computed_provenance":
        provenance = value if isinstance(value, Mapping) else {}
        required = set(provenance.get("required_sections") or [])
        computed = set(provenance.get("computed_sections") or [])
        passed = (
            provenance.get("computed") is True
            and provenance.get("kind") == "COMPUTED"
            and not provenance.get("unverified_sections")
            and required == set(TICKET16_REQUIRED_SECTIONS)
            and computed == set(TICKET16_REQUIRED_SECTIONS)
            and provenance.get("fixture_backed") is not True
        )
        return (
            passed,
            "passed"
            if passed
            else "computed provenance does not satisfy the Ticket 16 manifest",
        )
    if check == "independent_fold_local":
        passed, detail = independent_fold_local_evidence(dict(evidence))
        return passed, detail
    return False, f"unsupported gate check {check!r}"


def _ticket16_reasons(
    artifact: Any,
    *,
    job: ResearchSearchJob,
    trial: ResearchSearchTrial,
    development: Mapping[str, Any],
    exposure_ledger: PerformanceExposureLedger | None = None,
    dsr_result: Mapping[str, Any] | None = None,
) -> list[str]:
    if not isinstance(artifact, Mapping):
        return ["standalone Ticket 16 development evidence is unavailable"]
    expected_identity = {
        "project_id": job.project_id,
        "search_job_id": job.id,
        "trial_ordinal": trial.ordinal,
        "search_family_identity": job.preview.family_identity,
        "candidate_configuration_identity": trial.configuration_identity,
        "engine_configuration_identity": trial.engine_configuration_identity,
        "selection_id": development.get("selection_id"),
        "development_dataset_identity": development.get("derived_dataset_identity"),
        "development_range_identity": development.get("derived_range_identity"),
        "source_dataset_identity": development.get("source_dataset_identity"),
        "source_range_identity": development.get("source_range_identity"),
    }
    reasons = [
        f"Ticket 16 {key} does not match the Search trial/development identity"
        for key, expected in expected_identity.items()
        if artifact.get(key) is None or artifact.get(key) != expected
    ]
    if artifact.get("artifact_kind") != "ticket16-standalone-development/v1":
        reasons.append("evidence is not a standalone Ticket 16 artifact")
    evidence = artifact.get("evidence")
    if (
        artifact.get("data_role") != "development"
        or not isinstance(evidence, Mapping)
        or evidence.get("schema") != "walk-forward-return-activity-evidence/v1"
    ):
        return [*reasons, "Ticket 16 artifact has no verified development evidence"]
    evidence_identity = evidence.get("identity")
    if not isinstance(evidence_identity, Mapping):
        reasons.append("Ticket 16 evidence identity is missing")
    elif evidence_identity.get("development_dataset_identity") != development.get(
        "derived_dataset_identity"
    ):
        reasons.append(
            "Ticket 16 evidence identity does not match resolved derived development data"
        )

    provenance = evidence.get("provenance")
    if not isinstance(provenance, Mapping):
        reasons.append("Ticket 16 provenance is missing")
    else:
        required = set(provenance.get("required_sections") or [])
        computed = set(provenance.get("computed_sections") or [])
        if (
            provenance.get("computed") is not True
            or provenance.get("kind") != "COMPUTED"
            or provenance.get("unverified_sections")
            or required != set(TICKET16_REQUIRED_SECTIONS)
            or computed != set(TICKET16_REQUIRED_SECTIONS)
            or provenance.get("fixture_backed") is True
        ):
            reasons.append("Ticket 16 provenance is incomplete or unverified")
        if provenance.get("development_only") is not True:
            reasons.append("Ticket 16 evidence is not declared development-only")
        if provenance.get("holdout_exposed") is not False:
            reasons.append("Ticket 16 holdout exposure is not explicitly false")
    data_window = evidence.get("data_window_contract")
    reasons.extend(_ticket118_calendar_reasons(evidence))
    if artifact.get("development_interval_policy") != (
        "ticket16-production-strict-snapshot/v1"
    ):
        reasons.append(
            "Ticket 16 strict development interval policy is stale or unsupported"
        )
    if isinstance(data_window, Mapping):
        ticket16_symbol = data_window.get("symbol")
        if (
            not isinstance(ticket16_symbol, str)
            or ticket16_symbol.upper() != str(development.get("symbol") or "").upper()
            or data_window.get("interval") != "1m"
        ):
            reasons.append(
                "Ticket 16 strict data window does not match the selected symbol and interval"
            )
    derived_window = (
        data_window.get("development") if isinstance(data_window, Mapping) else None
    )
    if not isinstance(derived_window, Mapping):
        reasons.append("Ticket 16 derived development data-window identity is missing")
    elif derived_window.get("dataset_identity") != development.get(
        "derived_dataset_identity"
    ) or derived_window.get("range_identity") != development.get(
        "derived_range_identity"
    ):
        reasons.append(
            "Ticket 16 derived development identity does not match resolved evidence"
        )

    for gate in TICKET16_GATE_MANIFEST:
        passed, detail = _ticket16_gate_passes(evidence, gate)
        if not passed:
            reasons.append(
                f"Ticket 16 gate {gate['name']} failed or is missing: {detail}"
            )

    dsr = (
        dsr_result
        if dsr_result is not None
        else evaluate_search_family_dsr(
            job,
            candidate_ordinal=trial.ordinal,
            ticket16_artifact=artifact,
            exposure_ledger=exposure_ledger,
        )
    )
    reasons.extend(dsr["blockers"])
    return reasons


def _ticket17_rolling_attribution_reasons(
    artifact: Mapping[str, Any], *, proposed_symbol: str
) -> list[str]:
    prefix = "Ticket 17 rolling-test attribution"
    attribution = artifact.get("rolling_test_attribution")
    if not isinstance(attribution, Mapping):
        return [f"{prefix} contract is missing"]
    reasons: list[str] = []
    if attribution.get("schema") != TICKET17_ROLLING_ATTRIBUTION_SCHEMA:
        reasons.append(f"{prefix} version is stale or unsupported")
    if attribution.get("scope") != "development_rolling_primary_test_folds":
        reasons.append(f"{prefix} scope is incompatible")
    if attribution.get("primary_path") != "rolling_primary":
        reasons.append(f"{prefix} primary path is incompatible")
    if attribution.get("fold_count") != ROLLING_FOLDS:
        reasons.append(f"{prefix} fold count is incompatible")
    if attribution.get("holdout_exposed") is not False:
        reasons.append(f"{prefix} declares holdout exposure")
    if attribution.get("training_contributes_to_economic_results") is not False:
        reasons.append(f"{prefix} includes training in economic results")
    if attribution.get("coverage_schema") != "ticket17-regime-day-coverage/v1":
        reasons.append(f"{prefix} coverage version is stale or unsupported")
    scope = artifact.get("evidence_scope")
    if (
        not isinstance(scope, Mapping)
        or scope.get("classification") != "development_rolling_test_evidence"
        or scope.get("training_contributes_to_economic_results") is not False
        or scope.get("holdout_exposed") is not False
        or scope.get("final_promotion_status") != "NOT_EVALUATED"
    ):
        reasons.append(
            f"{prefix} development-only scope declaration is missing or incompatible"
        )

    executions = attribution.get("source_executions")
    if not isinstance(executions, list):
        reasons.append(f"{prefix} source executions are missing")
        return reasons
    declared_count = attribution.get("source_execution_count")
    if declared_count != len(executions):
        reasons.append(f"{prefix} source execution count does not match its index")
    proposed = [
        item
        for item in executions
        if isinstance(item, Mapping)
        and str(item.get("symbol") or "").upper() == proposed_symbol
    ]
    folds = [item.get("fold") for item in proposed]
    if folds != list(range(1, ROLLING_FOLDS + 1)):
        reasons.append(
            f"{prefix} must contain one unique proposed-symbol execution for each rolling fold"
        )
    seen_source_ids: set[str] = set()
    intervals: list[tuple[datetime, datetime]] = []
    symbol_contracts = artifact.get("data_window_contracts")
    symbol_contract = (
        symbol_contracts.get(proposed_symbol)
        if isinstance(symbol_contracts, Mapping)
        else None
    )
    development_window = (
        symbol_contract.get("development")
        if isinstance(symbol_contract, Mapping)
        else None
    )
    development_start = (
        _utc_datetime(development_window.get("start"))
        if isinstance(development_window, Mapping)
        else None
    )
    development_end = (
        _utc_datetime(development_window.get("end_exclusive"))
        if isinstance(development_window, Mapping)
        else None
    )
    for item in proposed:
        source_id = item.get("source_execution_id")
        if (
            not isinstance(source_id, str)
            or not source_id
            or source_id in seen_source_ids
        ):
            reasons.append(
                f"{prefix} has a missing or duplicate source execution identity"
            )
        else:
            seen_source_ids.add(source_id)
        for field in (
            "configuration_identity",
            "test_data_identity",
            "test_range_identity",
            "selected_configuration_identity",
            "execution_configuration_identity",
        ):
            if not isinstance(item.get(field), str) or not item[field]:
                reasons.append(f"{prefix} fold {item.get('fold')} is missing {field}")
        reset = item.get("reset_proof")
        if (
            not isinstance(reset, Mapping)
            or reset.get("reset_performed") is not True
            or reset.get("state_empty_before_training") is not True
            or reset.get("cross_fold_state_carried") is not False
        ):
            reasons.append(
                f"{prefix} fold {item.get('fold')} lacks independent reset proof"
            )
        test = item.get("test")
        start = _utc_datetime(test.get("start")) if isinstance(test, Mapping) else None
        end = (
            _utc_datetime(test.get("end_exclusive"))
            if isinstance(test, Mapping)
            else None
        )
        if start is None or end is None or end <= start:
            reasons.append(
                f"{prefix} fold {item.get('fold')} has invalid test boundaries"
            )
            continue
        if (
            development_start is None
            or development_end is None
            or start < development_start
            or end > development_end
        ):
            reasons.append(
                f"{prefix} fold {item.get('fold')} falls outside the declared development window"
            )
        intervals.append((start, end))
    for previous, current in zip(intervals, intervals[1:]):
        if current[0] < previous[1]:
            reasons.append(f"{prefix} proposed-symbol test intervals overlap")
    return reasons


def _ticket17_reasons(
    evidence: Any,
    *,
    job: ResearchSearchJob,
    trial: ResearchSearchTrial,
    development: Mapping[str, Any],
    ticket16: Any,
    symbol: str | None = None,
    calendar_identity: str | None = None,
    qualification_track: str = "symbol_specific",
) -> list[str]:
    if not isinstance(evidence, Mapping):
        return ["sealed Ticket 17 evidence is unavailable"]
    artifact = evidence.get("artifact")
    binding = evidence.get("binding")
    if not isinstance(artifact, Mapping) or not isinstance(binding, Mapping):
        return ["sealed Ticket 17 artifact or backend binding envelope is unavailable"]
    artifact_schema = artifact.get("schema")
    if artifact_schema != TICKET17_EVIDENCE_SCHEMA:
        if artifact_schema == "panel-regime-adverse-evidence/v2":
            return [
                "Ticket 17 evidence v2 uses the superseded 35% symbol/month concentration policy and must be recomputed"
            ]
        return ["Ticket 17 evidence is not a sealed panel-regime-adverse artifact"]
    if qualification_track not in QUALIFICATION_TRACKS:
        return ["requested qualification track is unsupported"]
    if evidence.get("job_status") != "COMPLETED" or evidence.get("sealed") is not True:
        reasons = ["Ticket 17 job is not completed with a sealed artifact"]
    else:
        reasons = []
    if artifact.get("qualification_track") != qualification_track:
        reasons.append("Ticket 17 qualification track is missing or mismatched")
    if artifact.get("qualification_policy_id") != QUALIFICATION_POLICY_ID:
        reasons.append(
            "Ticket 17 qualification policy identity is missing or mismatched"
        )

    concentration = artifact.get("concentration")
    if (
        not isinstance(concentration, Mapping)
        or concentration.get("gate_id") != TICKET17_CONCENTRATION_GATE_ID
    ):
        reasons.append(
            "Ticket 17 concentration gate identity is missing or unsupported"
        )

    contract = evidence.get("data_window_contract")
    analysis = binding.get("analysis_input_contract")
    expected_symbol = str(symbol or development.get("symbol") or "").upper()
    if not expected_symbol:
        reasons.append("Ticket 17 proposed symbol is unavailable")
    else:
        reasons.extend(
            _ticket17_rolling_attribution_reasons(
                artifact,
                proposed_symbol=expected_symbol,
            )
        )
    if not isinstance(contract, Mapping) or not isinstance(analysis, Mapping):
        reasons.append(
            "Ticket 17 versioned per-symbol analysis-input contract is missing"
        )
    else:
        if analysis.get("schema") != TICKET17_ANALYSIS_INPUT_CONTRACT_SCHEMA:
            reasons.append(
                "Ticket 17 analysis-input contract version is stale or unsupported"
            )
        contract_symbol = contract.get("symbol")
        analysis_symbol = analysis.get("symbol")
        if (
            not isinstance(contract_symbol, str)
            or contract_symbol.upper() != expected_symbol
            or not isinstance(analysis_symbol, str)
            or analysis_symbol.upper() != expected_symbol
        ):
            reasons.append(
                "Ticket 17 data-window contract does not match the proposed symbol"
            )
        raw_contracts = artifact.get("data_window_contracts")
        raw_symbol_contract = (
            raw_contracts.get(expected_symbol)
            if isinstance(raw_contracts, Mapping)
            else None
        )
        if not isinstance(raw_symbol_contract, Mapping) or dict(
            raw_symbol_contract
        ) != dict(contract):
            reasons.append(
                "Ticket 17 selected-symbol contract does not match the sealed artifact"
            )
        if contract.get("analysis_input_contract") != dict(analysis):
            reasons.append(
                "Ticket 17 analysis-input contract does not match its selected-symbol data window"
            )
        if binding.get("data_window_contract") is not None and binding.get(
            "data_window_contract"
        ) != dict(contract):
            reasons.append(
                "Ticket 17 backend binding does not preserve the selected-symbol contract"
            )
        t17_development = contract.get("development")
        if isinstance(t17_development, Mapping) and (
            binding.get("development_dataset_identity")
            != t17_development.get("dataset_identity")
            or binding.get("development_range_identity")
            != t17_development.get("range_identity")
        ):
            reasons.append(
                "Ticket 17 backend binding does not match its own development-series identity"
            )

        for field in (
            "source_dataset_id",
            "source_manifest_identity",
            "source_dataset_identity",
            "source_range_identity",
            "resampled_series_dataset_identity",
            "resampled_series_range_identity",
            "resampled_series_sequence_identity",
        ):
            if not analysis.get(field):
                reasons.append(f"Ticket 17 analysis-input contract is missing {field}")
        partitions = analysis.get("source_partition_identities")
        if (
            not isinstance(partitions, list)
            or not partitions
            or any(not isinstance(item, str) or not item for item in partitions)
        ):
            reasons.append(
                "Ticket 17 analysis-input contract has no verified source partitions"
            )
        if (
            analysis.get("source_interval") != "1m"
            or analysis.get("target_interval") != "1d"
        ):
            reasons.append("Ticket 17 analysis-input interval derivation is invalid")
        if contract.get("derivation_policy") != TICKET17_DEVELOPMENT_DERIVATION_POLICY:
            reasons.append(
                "Ticket 17 development derivation policy is stale or unsupported"
            )
        if contract.get("interval") != "1d":
            reasons.append("Ticket 17 development interval is not daily")

        selected_calendar = calendar_identity or development.get("calendar_identity")
        if (
            not selected_calendar
            or binding.get("calendar_identity") != selected_calendar
            or analysis.get("calendar_identity") != selected_calendar
        ):
            reasons.append(
                "Ticket 17 calendar identity does not match the backend candidate calendar"
            )

        source_id = development.get("source_dataset_id")
        if (
            not source_id
            or analysis.get("source_dataset_id") != source_id
            or contract.get("source_origin_identity") != source_id
        ):
            reasons.append(
                "Ticket 17 analysis source dataset does not match the selected archive dataset"
            )

        manifest_identity = analysis.get("source_manifest_identity")
        if isinstance(partitions, list) and manifest_identity and source_id:
            expected_analysis_source_identity = content_identity(
                "panel-source-dataset/v1",
                {
                    "symbol": expected_symbol,
                    "dataset_id": source_id,
                    "manifest_identity": manifest_identity,
                    "partition_identities": partitions,
                },
            )
            if (
                analysis.get("source_dataset_identity")
                != expected_analysis_source_identity
            ):
                reasons.append(
                    "Ticket 17 analysis source dataset identity does not match its manifest and partitions"
                )

        development_snapshot = contract.get("development_snapshot")
        t16 = ticket16.get("evidence") if isinstance(ticket16, Mapping) else None
        t16_window = (
            t16.get("data_window_contract") if isinstance(t16, Mapping) else None
        )
        t16_source = (
            t16_window.get("source") if isinstance(t16_window, Mapping) else None
        )
        t16_development = (
            t16_window.get("development") if isinstance(t16_window, Mapping) else None
        )
        boundaries = development.get("request_boundaries")
        if not isinstance(development_snapshot, Mapping):
            reasons.append("Ticket 17 development snapshot identity is missing")
        elif isinstance(t16_source, Mapping) and isinstance(t16_development, Mapping):
            expected_ranges = (
                (contract.get("source"), "start", t16_source.get("start")),
                (
                    contract.get("source"),
                    "end_exclusive",
                    t16_source.get("end_exclusive"),
                ),
                (contract.get("development"), "start", t16_development.get("start")),
                (
                    contract.get("development"),
                    "end_exclusive",
                    t16_development.get("end_exclusive"),
                ),
                (development_snapshot, "start", t16_source.get("start")),
                (
                    development_snapshot,
                    "end_exclusive",
                    t16_development.get("end_exclusive"),
                ),
            )
            for section, key, expected_value in expected_ranges:
                actual = section.get(key) if isinstance(section, Mapping) else None
                if (
                    _utc_datetime(actual) is None
                    or _utc_datetime(expected_value) is None
                    or _utc_datetime(actual) != _utc_datetime(expected_value)
                ):
                    reasons.append(
                        f"Ticket 17 {key} does not match Ticket 16 development boundaries"
                    )
            if not isinstance(boundaries, Mapping) or any(
                _utc_datetime(boundaries.get(key)) != _utc_datetime(expected)
                for key, expected in (
                    ("source_start", t16_source.get("start")),
                    ("development_start", t16_development.get("start")),
                    ("development_end_exclusive", t16_development.get("end_exclusive")),
                    ("source_end_exclusive", t16_source.get("end_exclusive")),
                )
            ):
                reasons.append(
                    "Ticket 17 request boundaries do not match Ticket 16 source geometry"
                )

        if isinstance(development_snapshot, Mapping):
            series_pairs = (
                (
                    contract.get("source_dataset_identity"),
                    analysis.get("resampled_series_dataset_identity"),
                ),
                (
                    contract.get("source_range_identity"),
                    analysis.get("resampled_series_range_identity"),
                ),
                (
                    contract.get("source_sequence_identity"),
                    analysis.get("resampled_series_sequence_identity"),
                ),
                (
                    development_snapshot.get("dataset_identity"),
                    analysis.get("resampled_series_dataset_identity"),
                ),
                (
                    development_snapshot.get("range_identity"),
                    analysis.get("resampled_series_range_identity"),
                ),
                (
                    development_snapshot.get("sequence_identity"),
                    analysis.get("resampled_series_sequence_identity"),
                ),
            )
            if any(not left or left != right for left, right in series_pairs):
                reasons.append(
                    "Ticket 17 resampled series identities do not match its development snapshot"
                )
            if isinstance(development_snapshot.get("start"), str) and isinstance(
                development_snapshot.get("end_exclusive"), str
            ):
                snapshot_start = _utc_datetime(development_snapshot.get("start"))
                snapshot_end = _utc_datetime(development_snapshot.get("end_exclusive"))
                expected_analysis_range_identity = content_identity(
                    "panel-source-range/v1",
                    {
                        "dataset_identity": analysis.get("source_dataset_identity"),
                        "source_interval": analysis.get("source_interval"),
                        "start": snapshot_start,
                        "end": snapshot_end,
                    },
                )
                if (
                    analysis.get("source_range_identity")
                    != expected_analysis_range_identity
                ):
                    reasons.append(
                        "Ticket 17 analysis source range identity does not match its selected snapshot"
                    )
        resampling_contract = analysis.get("resampling_contract")
        if not isinstance(resampling_contract, Mapping):
            reasons.append("Ticket 17 resampling policy details are missing")
        else:
            if (
                resampling_contract.get("source_interval")
                != analysis.get("source_interval")
                or resampling_contract.get("target_interval")
                != analysis.get("target_interval")
                or resampling_contract.get("algorithm") != analysis.get("algorithm")
                or resampling_contract.get("algorithm_version")
                != analysis.get("algorithm_version")
                or resampling_contract.get("aggregation_boundary")
                != analysis.get("aggregation_boundary")
                or resampling_contract.get("aggregation_timezone")
                != analysis.get("aggregation_timezone")
                or resampling_contract.get("calendar_identity") != selected_calendar
                or content_identity(
                    "panel-resampling-contract/v1", dict(resampling_contract)
                )
                != analysis.get("resampling_contract_identity")
            ):
                reasons.append(
                    "Ticket 17 resampling policy identity does not match its declared inputs"
                )

    expected_binding = {
        "project_id": job.project_id,
        "search_job_id": job.id,
        "trial_ordinal": trial.ordinal,
        "search_family_identity": job.preview.family_identity,
        "candidate_configuration_identity": trial.configuration_identity,
        "engine_configuration_identity": trial.engine_configuration_identity,
        "source_dataset_identity": development.get("source_dataset_identity"),
        "source_range_identity": development.get("source_range_identity"),
        "selection_id": development.get("selection_id"),
        "source_dataset_id": development.get("source_dataset_id"),
        "symbol": expected_symbol,
        "calendar_identity": calendar_identity or development.get("calendar_identity"),
        "producer_identity": PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
        "analysis_interval": "1d",
    }
    reasons.extend(
        [
            f"Ticket 17 backend binding {key} does not match the Search trial/development identity"
            for key, expected in expected_binding.items()
            if binding.get(key) is None or binding.get(key) != expected
        ]
    )
    # Ticket 16's request_boundaries describe its full source/development
    # calendar. The Ticket 17 request is the project's selected Search range,
    # which must remain inside that development window.
    expected_request_boundaries = development.get("project_request_boundaries")
    if isinstance(expected_request_boundaries, Mapping):
        for key, expected_key in (
            ("request_start", "start"),
            ("request_end_exclusive", "end_exclusive"),
        ):
            if _utc_datetime(binding.get(key)) != _utc_datetime(
                expected_request_boundaries.get(expected_key)
            ):
                reasons.append(
                    f"Ticket 17 backend binding {key} does not match the selected source range"
                )
    identity = artifact.get("identity")
    if not isinstance(identity, Mapping):
        reasons.append("Ticket 17 artifact identity is missing")
    else:
        methodology_binding = _at(artifact, "methodology.evidence_binding")
        own_execution_identity = (
            methodology_binding.get("execution_configuration_identity")
            if isinstance(methodology_binding, Mapping)
            else None
        )
        if (
            not own_execution_identity
            or identity.get("execution_configuration_identity")
            != own_execution_identity
        ):
            reasons.append(
                "Ticket 17 execution configuration identity does not match its methodology binding"
            )
        ticket17_development_identity = (
            contract.get("development") if isinstance(contract, Mapping) else None
        )
        expected_ticket17_dataset = (
            ticket17_development_identity.get("dataset_identity")
            if isinstance(ticket17_development_identity, Mapping)
            else None
        )
        expected_ticket17_range = (
            ticket17_development_identity.get("range_identity")
            if isinstance(ticket17_development_identity, Mapping)
            else None
        )
        if identity.get("development_dataset_identity") != expected_ticket17_dataset:
            reasons.append(
                "Ticket 17 artifact development identity does not match its own per-symbol data window"
            )
        if (
            not isinstance(methodology_binding, Mapping)
            or methodology_binding.get("development_dataset_identity")
            != expected_ticket17_dataset
            or not expected_ticket17_range
        ):
            reasons.append(
                "Ticket 17 methodology does not bind its own per-symbol development identity"
            )
        methodology = artifact.get("methodology")
        if (
            not isinstance(methodology, Mapping)
            or methodology.get("candidate_configuration_identity")
            != trial.configuration_identity
        ):
            reasons.append(
                "Ticket 17 methodology candidate configuration does not match the Search trial"
            )
        search_binding = (
            methodology.get("development_search")
            if isinstance(methodology, Mapping)
            else None
        )
        if (
            not isinstance(search_binding, Mapping)
            or search_binding.get("search_family_identity")
            != job.preview.family_identity
            or search_binding.get("candidate_configuration_identity")
            != trial.configuration_identity
        ):
            reasons.append(
                "Ticket 17 methodology Search binding does not match the Search trial"
            )
    provenance = artifact.get("provenance")
    if (
        not isinstance(provenance, Mapping)
        or provenance.get("computed") is not True
        or provenance.get("unverified_sections")
    ):
        reasons.append("Ticket 17 provenance is incomplete or unverified")
    gates = evaluate_gate_matrix(
        dict(artifact), qualification_track=qualification_track
    )
    reasons.extend(
        f"Ticket 17 gate {gate.name} is {gate.status}: {gate.reason}"
        for gate in gates
        if gate.status != "PASSED"
    )
    return reasons


def decide_search_candidates(
    search_job: ResearchSearchJob,
    per_trial_evidence: Mapping[int, Mapping[str, Any]],
    development_identity: Mapping[str, Any],
    *,
    exposure_ledger: PerformanceExposureLedger | None = None,
    qualification_track: str = "symbol_specific",
) -> dict[str, Any]:
    """Apply identity and hard gates, full-family DSR, then canonical ranking.

    Evidence maps contain backend-resolved ``ticket16`` artifacts and
    ``ticket17`` envelopes (sealed artifact plus its durable-job binding).
    The complete Search ledger supplies the family count, including rejected
    or duplicate trials. Extra caller evidence never changes that count.
    """
    if search_job.status != "COMPLETED":
        raise ValueError("Search job must be complete before candidate decisions")
    if development_identity.get("project_id") != search_job.project_id:
        raise ValueError("development identity belongs to another project")
    if development_identity.get("role") != "strict_replay":
        raise ValueError(
            "candidate decision requires the project's strict-replay development selection"
        )
    identity_fields = ("source_dataset_identity", "source_range_identity")
    if any(not development_identity.get(field) for field in identity_fields):
        raise ValueError("source and derived development identities are required")
    if (
        search_job.preview.project_id != search_job.project_id
        or search_job.identity.project != search_job.project_id
        or search_job.identity.family != search_job.preview.family_identity
        or search_job.identity.dataset != search_job.preview.dataset_identity
        or search_job.identity.range != search_job.preview.range_identity
        or development_identity.get("source_dataset_identity")
        != search_job.preview.dataset_identity
        or development_identity.get("source_range_identity")
        != search_job.preview.range_identity
    ):
        raise ValueError(
            "Search family or selected source-data identity is inconsistent"
        )
    if not search_job.trials:
        raise ValueError("complete Search family has no trial ledger")
    ordinals = [trial.ordinal for trial in search_job.trials]
    if len(set(ordinals)) != len(ordinals):
        raise ValueError("Search family contains duplicate trial ordinals")
    if qualification_track not in QUALIFICATION_TRACKS:
        raise ValueError(f"unsupported qualification track: {qualification_track!r}")

    family_count = len(search_job.trials)
    unique_trial_count = evaluate_search_family_dsr(
        search_job,
        candidate_ordinal=search_job.trials[0].ordinal,
        ticket16_artifact=None,
        exposure_ledger=exposure_ledger,
    )["nonduplicated_trial_count"]
    derived_identity_available = bool(
        development_identity.get("derived_dataset_identity")
        and development_identity.get("derived_range_identity")
    )
    evaluations: list[dict[str, Any]] = []
    rankable: list[ResearchSearchTrial] = []
    for trial in search_job.trials:
        evidence = per_trial_evidence.get(trial.ordinal, {})
        dsr_result = evaluate_search_family_dsr(
            search_job,
            candidate_ordinal=trial.ordinal,
            ticket16_artifact=evidence.get("ticket16"),
            exposure_ledger=exposure_ledger,
        )
        reasons = list(trial.rejection_reasons)
        binding_errors = evidence.get("binding_errors")
        if isinstance(binding_errors, list):
            reasons.extend(str(reason) for reason in binding_errors if reason)
        if trial.status != "COMPLETED":
            reasons.append(f"Search trial status is {trial.status}")
        if trial.hard_gate_state != "PASSED" or not trial.ranking_eligible:
            reasons.append("Search trial hard gates did not pass")
        ranking_trial = apply_ticket16_ranking_metrics(trial, evidence.get("ticket16"))
        if not has_required_drawdown_policy(trial):
            reasons.append("Current Search evidence has no drawdown policy identity")
        if drawdown_policy_identity(trial) != drawdown_policy_identity(ranking_trial):
            reasons.append("Search and rolling-fold drawdown policies do not match")
        missing_metrics = missing_ranking_metrics(ranking_trial)
        if missing_metrics:
            reasons.append(
                "Candidate ranking evidence is unavailable: "
                + ", ".join(missing_metrics)
            )
        if not development_identity.get("derived_dataset_identity"):
            reasons.append("derived development dataset identity is unavailable")
        if not development_identity.get("derived_range_identity"):
            reasons.append("derived development range identity is unavailable")
        if derived_identity_available:
            reasons.extend(
                _ticket16_reasons(
                    evidence.get("ticket16"),
                    job=search_job,
                    trial=trial,
                    development=development_identity,
                    exposure_ledger=exposure_ledger,
                    dsr_result=dsr_result,
                )
            )
            reasons.extend(
                _ticket17_reasons(
                    evidence.get("ticket17"),
                    job=search_job,
                    trial=trial,
                    development=development_identity,
                    ticket16=evidence.get("ticket16"),
                    symbol=development_identity.get("symbol"),
                    calendar_identity=development_identity.get("calendar_identity"),
                    qualification_track=qualification_track,
                )
            )
        reasons = list(dict.fromkeys(reasons))
        evaluations.append(
            {
                "ordinal": trial.ordinal,
                "configuration_identity": trial.configuration_identity,
                "eligible": not reasons,
                "reasons": reasons,
                "dsr": dsr_result,
                "trial": trial,
            }
        )
        if not reasons:
            rankable.append(
                ranking_trial.model_copy(
                    update={
                        "hard_gate_state": "PASSED",
                        "ranking_eligible": True,
                    }
                )
            )

    if len({drawdown_policy_identity(trial) for trial in rankable}) > 1:
        rankable.clear()
        for item in evaluations:
            if item["eligible"]:
                item["eligible"] = False
                item["reasons"].append("Candidate comparison mixes drawdown policies")
    equivalence_groups = group_candidate_survivors(rankable)
    ranked = [trial for group in equivalence_groups for trial in group]
    rank_by_ordinal = {
        trial.ordinal: rank for rank, trial in enumerate(ranked, start=1)
    }
    equivalence_by_ordinal = {}
    visible_group_index = 0
    for group in equivalence_groups:
        if len(group) < 2:
            continue
        visible_group_index += 1
        anchor_values = [
            _metric_value(trial, "median_quarterly_return") for trial in group
        ]
        anchor = max(value for value in anchor_values if value is not None)
        band = f"{(PRACTICAL_EQUIVALENCE_BAND * 100).normalize():g} percentage points"
        summary = (
            f"Median quarterly returns are within {band} of the group's highest return "
            f"({anchor}); candidates in this group are ordered by maximum drawdown, worst quarterly return, "
            "maximum concurrent effective orders, turnover, spacing preference, "
            "then configuration identity."
        )
        for trial in group:
            equivalence_by_ordinal[trial.ordinal] = {
                "group": f"Return-equivalence group {visible_group_index}",
                "summary": summary,
            }
    for item in evaluations:
        item["rank"] = rank_by_ordinal.get(item["ordinal"])
        item["practical_equivalence"] = equivalence_by_ordinal.get(item["ordinal"])
        item.pop("trial")
    evaluations.sort(
        key=lambda item: (item["rank"] is None, item["rank"] or 0, item["ordinal"])
    )
    return {
        "qualification_track": qualification_track,
        "qualification_policy_id": QUALIFICATION_POLICY_ID,
        "search_job_id": search_job.id,
        "search_family_identity": search_job.preview.family_identity,
        "development_dataset_identity": development_identity.get(
            "derived_dataset_identity"
        ),
        "family_trial_count": family_count,
        "nonduplicated_trial_count": unique_trial_count,
        "inspection_inventory_identity": exposure_ledger.snapshot_identity
        if exposure_ledger
        else None,
        "eligible_candidates": [item for item in evaluations if item["eligible"]],
        "rejected_candidates": [item for item in evaluations if not item["eligible"]],
        "decision_status": "ELIGIBLE" if ranked else "NO_ELIGIBLE_CANDIDATE",
    }
