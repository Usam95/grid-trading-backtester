"""Backend-owned composition of Ticket 17 evidence for one Search candidate.

Every gate is evaluated here from the sealed artifact against the canonical
manifest declared by ``gridlab.research.panel_robustness``. Gates never offset
one another, there is no composite score, and a missing or unsupported check is
``MISSING`` rather than a default pass. The browser only renders this result.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from backend.schemas import (
    PanelRobustnessCandidateBinding,
    PanelRobustnessCalendarReadiness,
    PanelRobustnessJob,
    ResearchCandidateEvidence,
    ResearchCandidateGate,
    ResearchCandidateRobustnessEvidence,
    ResearchEvidenceAuditRecord,
)
from gridlab.research.panel_robustness import (
    QUALIFICATION_POLICY_ID,
    QUALIFICATION_TRACKS,
    REQUIRED_SECTIONS,
    TICKET17_EVIDENCE_SCHEMA,
    required_hard_gate_manifest_for,
)
from gridlab.research.methodology import independent_fold_local_evidence

_JOB_STATUS_TO_ROBUSTNESS = {
    "QUEUED": "queued",
    "RUNNING": "running",
    "RESUMABLE": "resumable",
    "COMPLETED": "completed",
    "CANCELLED": "cancelled",
    "FAILED": "failed",
}


def _at(value: Any, path: str) -> Any:
    current = value
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _label(name: str) -> str:
    return name.replace("_", " ").capitalize()


def _evaluate_gate(
    artifact: dict[str, Any], gate: dict[str, Any]
) -> ResearchCandidateGate:
    name = str(gate["name"])
    path = str(gate["path"])
    check = str(gate["check"])
    value = _at(artifact, path)

    def result(
        status: Literal["PASSED", "FAILED", "MISSING"], reason: str
    ) -> ResearchCandidateGate:
        return ResearchCandidateGate(
            name=name,
            label=_label(name),
            status=status,
            path=path,
            reason=reason,
            gate_id=gate.get("gate_id"),
        )

    if check == "qualification_policy_identity":
        expected_track = gate.get("expected_track")
        valid = (
            artifact.get("qualification_track") in QUALIFICATION_TRACKS
            and (
                expected_track is None
                or artifact.get("qualification_track") == expected_track
            )
            and artifact.get("qualification_policy_id") == QUALIFICATION_POLICY_ID
        )
        return result(
            "PASSED" if valid else "FAILED",
            "qualification track and policy match the requested candidate claim"
            if valid
            else "qualification track or policy identity is missing or mismatched",
        )

    if check == "selected_qualification_claim":
        expected_track = gate.get("qualification_track")
        claims = value if isinstance(value, dict) else {}
        selected_claim = claims.get(expected_track)
        valid = (
            expected_track in QUALIFICATION_TRACKS
            and artifact.get("qualification_track") == expected_track
            and artifact.get("qualification_policy_id") == QUALIFICATION_POLICY_ID
            and claims.get("policy_id") == QUALIFICATION_POLICY_ID
            and claims.get("selected_track") == expected_track
            and isinstance(selected_claim, dict)
            and selected_claim.get("eligible") is True
        )
        return result(
            "PASSED" if valid else "FAILED",
            "the selected qualification claim passes"
            if valid
            else "the selected qualification claim is missing, mismatched, or ineligible",
        )

    if check == "positive_regime_cell_concentration":
        if not isinstance(value, dict):
            return result("MISSING", f"{path} is absent from the sealed artifact")
        expected_gate_id = gate.get("gate_id")
        if not expected_gate_id or value.get("gate_id") != expected_gate_id:
            return result(
                "MISSING", "concentration gate identity is missing or unsupported"
            )
        denominator = value.get("denominator")
        numerator = value.get("numerator")
        share = value.get("share")
        if (
            not isinstance(denominator, (int, float))
            or not isinstance(numerator, (int, float))
            or not isinstance(share, (int, float))
        ):
            return result(
                "MISSING",
                str(
                    value.get("reason")
                    or "positive regime-cell result is insufficient to evaluate concentration"
                ),
            )
        try:
            exact_numerator = Decimal(str(numerator))
            exact_denominator = Decimal(str(denominator))
            display_share = Decimal(str(share))
        except InvalidOperation:
            return result("MISSING", "concentration amounts or share are invalid")
        if (
            not exact_numerator.is_finite()
            or not exact_denominator.is_finite()
            or not display_share.is_finite()
            or exact_numerator <= 0
            or exact_denominator <= 0
        ):
            return result(
                "MISSING",
                str(
                    value.get("reason")
                    or "positive regime-cell result is insufficient to evaluate concentration"
                ),
            )
        if value.get("accepted_limit") != 0.70:
            return result(
                "MISSING",
                "concentration accepted limit does not match the canonical 70% threshold",
            )
        within_limit = exact_numerator * 100 <= exact_denominator * 70
        expected_status = "PASSED" if within_limit else "FAILED"
        if value.get("status") != expected_status or value.get("passed") is not within_limit:
            return result("MISSING", "concentration status conflicts with exact numerator and denominator")
        if within_limit:
            return result(
                "PASSED",
                str(
                    value.get("reason")
                    or "positive regime-cell net-result share is within the accepted limit"
                ),
            )
        if not within_limit:
            return result(
                "FAILED",
                str(
                    value.get("reason")
                    or "positive regime-cell net-result share exceeds the accepted limit"
                ),
            )
        return result("MISSING", "concentration share is invalid")

    if check == "true":
        if value is None:
            return result("MISSING", f"{path} is absent from the sealed artifact")
        proposed_coverage = _at(artifact, "regimes.coverage.proposed_symbol")
        panel_coverage = _at(artifact, "regimes.coverage.panel")
        if value is False and name in {
            "positive_regime_cells",
            "sideways_aggregate",
            "adverse_cells_within_risk",
            "regime_coverage_gate",
            "regime_coverage_complete",
        } and isinstance(proposed_coverage, dict) and proposed_coverage.get("passed") is False:
            return result(
                "FAILED",
                "insufficient classified rolling test-day coverage in one or more proposed-symbol classes or cells; this is not a negative measured performance result",
            )
        if (
            value is False
            and name == "panel_regime_day_coverage"
            and isinstance(panel_coverage, dict)
            and panel_coverage.get("passed") is False
        ):
            return result(
                "FAILED",
                "insufficient rolling test symbol-days, panel symbols, or test folds; this is not a negative measured performance result",
            )
        return (
            result("PASSED", f"{path} is true")
            if value is True
            else result("FAILED", f"{path} is {value!r}")
        )

    if check == "computed_provenance":
        if value is None:
            return result("MISSING", "provenance is absent from the sealed artifact")
        unverified = value.get("unverified_sections") or []
        required_sections = set(value.get("required_sections") or [])
        computed_sections = set(value.get("computed_sections") or [])
        expected_sections = set(REQUIRED_SECTIONS)
        if not required_sections or not computed_sections:
            return result(
                "MISSING",
                "required and computed section declarations are absent from provenance",
            )
        if (
            value.get("computed") is True
            and value.get("kind") == "COMPUTED"
            and not unverified
            and required_sections == expected_sections
            and computed_sections == expected_sections
            and value.get("fixture_backed") is not True
        ):
            return result(
                "PASSED",
                "every required section was computed from canonical executions",
            )
        missing_computed = sorted(expected_sections - computed_sections)
        unexpected_computed = sorted(computed_sections - expected_sections)
        details = []
        if unverified:
            details.append(f"unverified sections: {', '.join(unverified)}")
        if required_sections != expected_sections:
            details.append(
                "required section declaration does not match the Ticket 17 manifest"
            )
        if missing_computed:
            details.append(f"not declared computed: {', '.join(missing_computed)}")
        if unexpected_computed:
            details.append(
                f"unsupported computed sections: {', '.join(unexpected_computed)}"
            )
        if value.get("computed") is not True or value.get("kind") != "COMPUTED":
            details.append("aggregate provenance is incomplete")
        if value.get("fixture_backed") is True:
            details.append("fixture-backed provenance is not candidate evidence")
        return result(
            "FAILED",
            "; ".join(details) or "provenance does not satisfy the Ticket 17 manifest",
        )

    if check == "children_passed":
        if not isinstance(value, dict):
            return result("MISSING", f"{path} is absent from the sealed artifact")
        names = list(gate.get("names", []))
        children = {child: value.get(child) for child in names}
        missing = [
            child for child, item in children.items() if not isinstance(item, dict)
        ]
        if missing:
            return result("MISSING", f"missing invariant(s): {', '.join(missing)}")
        failed = [
            child
            for child, item in children.items()
            if isinstance(item, dict) and item.get("passed") is not True
        ]
        if failed:
            return result("FAILED", f"failed invariant(s): {', '.join(failed)}")
        return result("PASSED", "all required invariants passed on the real ledger")

    if check in {"named_fields", "named_values"}:
        if not isinstance(value, list):
            return result("MISSING", f"{path} is absent from the sealed artifact")
        key = str(gate["key"])
        by_name = {item.get(key): item for item in value if isinstance(item, dict)}
        names = list(gate.get("names", []))
        expected_fields: dict[str, Any] = (
            dict(gate["fields"])
            if check == "named_fields"
            else {str(gate["field"]): gate["expected"]}
        )
        missing = [item for item in names if item not in by_name]
        if missing:
            return result("MISSING", f"no evidence for: {', '.join(missing)}")
        failed = [
            item
            for item in names
            if any(
                by_name[item].get(field) != expected
                for field, expected in expected_fields.items()
            )
        ]
        if failed:
            return result("FAILED", f"not satisfied for: {', '.join(failed)}")
        return result("PASSED", f"satisfied for all {len(names)} declared entries")

    if check == "fields":
        if not isinstance(value, dict):
            return result("MISSING", f"{path} is absent from the sealed artifact")
        expected_fields = dict(gate.get("fields", {}))
        missing = [field for field in expected_fields if field not in value]
        if missing:
            return result("MISSING", f"missing field(s): {', '.join(missing)}")
        failed = [
            field
            for field, expected in expected_fields.items()
            if value.get(field) != expected
        ]
        if failed:
            return result("FAILED", f"field(s) not satisfied: {', '.join(failed)}")
        return result("PASSED", "every required field is satisfied")

    if check == "positive_paired_cycles":
        if not isinstance(value, dict):
            return result("MISSING", f"{path} is absent from the sealed artifact")
        provenance = value.get("cycle_provenance") or {}
        amount = value.get("value")
        cycles = value.get("cycles")
        if amount is None or cycles is None:
            return result("MISSING", "realized paired-cycle value or count is absent")
        if (
            float(amount) > 0
            and int(cycles) > 0
            and provenance.get("computed") is True
            and provenance.get("matches_trade_ledger") is True
        ):
            return result(
                "PASSED",
                "realized paired-cycle evidence is positive and ledger-reconciled",
            )
        return result(
            "FAILED",
            "realized paired-cycle evidence is not positive or not ledger-reconciled",
        )

    if check == "independent_fold_local":
        passed, reason = independent_fold_local_evidence(
            artifact,
            qualification_track=gate.get("qualification_track"),
        )
        return result(
            "PASSED" if passed else "FAILED",
            reason,
        )

    return result("MISSING", f"unsupported gate check '{check}' fails closed")


def evaluate_gate_matrix(
    artifact: dict[str, Any], *, qualification_track: str | None = None
) -> list[ResearchCandidateGate]:
    """Evaluate every canonical gate independently, in manifest order."""
    selected_track = qualification_track or artifact.get("qualification_track")
    if selected_track not in QUALIFICATION_TRACKS:
        selected_track = "symbol_specific"
    manifest = required_hard_gate_manifest_for(selected_track)
    track_manifest = tuple(
        {
            **gate,
            "qualification_track": selected_track,
            **(
                {"expected_track": selected_track}
                if gate["check"] == "qualification_policy_identity"
                else {}
            ),
        }
        for gate in manifest
    )
    return [
        _evaluate_gate(artifact, dict(gate)) for gate in track_manifest
    ]


def _gate_outcome(
    gates: list[ResearchCandidateGate],
) -> Literal["PASSED", "FAILED", "NOT_EVALUATED"]:
    if any(gate.status == "FAILED" for gate in gates):
        return "FAILED"
    if any(gate.status == "MISSING" for gate in gates):
        return "NOT_EVALUATED"
    return "PASSED"


def _regime_cells(artifact: dict[str, Any]) -> list[dict[str, Any]]:
    cells = _at(artifact, "regimes.cells")
    if not isinstance(cells, list):
        return []
    keys = (
        "cell",
        "trend",
        "volatility",
        "status",
        "reason",
        "calendar_months",
        "calendar_days",
        "required_days",
        "folds",
        "source_execution_ids",
        "realized_pnl",
        "realized_only_flow_adjusted_return",
        "net_pnl",
        "net_flow_adjusted_return",
        "net_minus_realized_pnl",
        "flow_adjusted_return",
    )
    return [
        {key: cell.get(key) for key in keys} for cell in cells if isinstance(cell, dict)
    ]


def _panel_symbols(artifact: dict[str, Any]) -> list[dict[str, Any]]:
    results = _at(artifact, "panel.symbol_results")
    if not isinstance(results, list):
        return []
    keys = (
        "symbol",
        "status",
        "calendar_months",
        "required_months",
        "calendar_coverage",
        "dataset_identity",
        "configuration_identity",
        "execution_configuration_identity",
        "rolling_positive_folds",
        "expanding_positive_folds",
        "total_folds",
        "rolling_passed",
        "expanding_passed",
        "flow_adjusted_return",
        "expanding_return",
        "max_drawdown",
        "completed_cycles",
        "reason",
    )
    return [
        {key: item.get(key) for key in keys}
        for item in results
        if isinstance(item, dict)
    ]


def _audit_records(
    artifact: dict[str, Any],
    *,
    binding: PanelRobustnessCandidateBinding,
    freshness: Literal["current", "stale", "unknown"],
    gates: list[ResearchCandidateGate],
    binding_failure_reasons: list[str] | None = None,
) -> list[ResearchEvidenceAuditRecord]:
    """Project exact summary records from the sealed artifact without recalculation."""
    identity = artifact.get("identity") or {}
    provenance = artifact.get("provenance") or {}
    artifact_identity = identity.get("artifact_id")
    upstream_ids: dict[str, str | None] = {
        "candidate_configuration": binding.candidate_configuration_identity,
        "engine_configuration": binding.engine_configuration_identity,
        "panel_execution": binding.panel_execution_identity,
        "calendar": binding.calendar_identity,
        "source_dataset": binding.dataset_identity,
        "source_range": binding.range_identity,
        "development_dataset": identity.get("development_dataset_identity"),
        "producer": binding.producer_identity,
    }
    records: list[ResearchEvidenceAuditRecord] = []
    gate_payload = [gate.model_dump(mode="json") for gate in gates]

    def add_record(
        *,
        key: str,
        label: str,
        path: str,
        section_names: tuple[str, ...],
        dimensions: dict[str, Any],
        summary: dict[str, Any],
        gate_names: tuple[str, ...] = (),
        additional_gates: list[dict[str, Any]] | None = None,
        failure_reasons: list[str] | None = None,
        upstream: dict[str, str | None] | None = None,
    ) -> None:
        unverified = [
            section
            for section in provenance.get("unverified_sections", [])
            if isinstance(section, str)
        ]
        computed_sections = [
            section
            for section in provenance.get("computed_sections", [])
            if isinstance(section, str)
        ]

        def matches_section(recorded: str, section: str) -> bool:
            return (
                recorded == section
                or recorded.startswith(f"{section}.")
                or section.startswith(f"{recorded}.")
            )

        section_unverified = any(
            matches_section(recorded, section)
            for recorded in unverified
            for section in section_names
        )
        section_computed = any(
            matches_section(recorded, section)
            for recorded in computed_sections
            for section in section_names
        )
        record_failures = [
            str(reason)
            for reason in (*(binding_failure_reasons or []), *(failure_reasons or []))
            if reason
        ]
        if section_unverified:
            record_failures.extend(
                f"{section} is unverified in the sealed artifact"
                for section in section_names
                if any(matches_section(recorded, section) for recorded in unverified)
            )
        elif not section_computed:
            record_failures.extend(
                f"{section} is not declared as computed in the sealed artifact"
                for section in section_names
            )
        applicable_gates = [gate for gate in gates if gate.name in gate_names]
        applicable_gates.extend(
            ResearchCandidateGate.model_validate(gate)
            for gate in additional_gates or []
        )
        computation_status: Literal["computed", "unverified", "failed"] = (
            "computed" if section_computed and not section_unverified else "unverified"
        )
        records.append(
            ResearchEvidenceAuditRecord(
                key=key,
                label=label,
                artifact_identity=artifact_identity,
                artifact_path=path,
                upstream_identities={**upstream_ids, **(upstream or {})},
                evidence_kind=provenance.get("kind"),
                provenance=provenance,
                dimensions=dimensions,
                summary=summary,
                freshness=freshness,
                computation_status=computation_status,
                gates=applicable_gates,
                failure_reasons=list(dict.fromkeys(record_failures)),
            )
        )

    def item_failures(item: dict[str, Any]) -> list[str]:
        failures = [str(reason) for reason in item.get("failure_reasons", []) if reason]
        reason = item.get("reason")
        if isinstance(reason, str) and reason:
            failures.append(reason)
        return failures

    symbols = _panel_symbols(artifact)
    panel_dimensions = {
        "symbols": [item.get("symbol") for item in symbols],
        "calendar_months": {
            str(item.get("symbol") or "unknown"): item.get("calendar_months")
            for item in symbols
        },
        "required_months": {
            str(item.get("symbol") or "unknown"): item.get("required_months")
            for item in symbols
        },
        "calendar_coverage": {
            str(item.get("symbol") or "unknown"): item.get("calendar_coverage")
            for item in symbols
        },
    }
    raw_window_contracts = artifact.get("data_window_contracts")
    if isinstance(raw_window_contracts, dict):
        development_fields = (
            "dataset_identity",
            "range_identity",
            "start",
            "end_exclusive",
            "status",
            "calendar_complete",
            "missing_months",
        )
        panel_dimensions["development_coverage"] = {
            symbol: {
                field: contract["development"].get(field)
                for field in development_fields
                if field in contract.get("development", {})
            }
            for symbol, contract in raw_window_contracts.items()
            if isinstance(contract, dict)
            and isinstance(contract.get("development"), dict)
        }
    resolution = _at(artifact, "method.panel_resolution")
    if isinstance(resolution, dict):
        for field in (
            "source_interval",
            "target_interval",
            "algorithm",
            "algorithm_version",
            "aggregation_boundary",
            "aggregation_timezone",
            "aggregation",
            "calendar_gap_policy",
            "final_partial_bucket_policy",
        ):
            if field in resolution:
                panel_dimensions[field] = resolution[field]
    cells = _regime_cells(artifact)
    states = _at(artifact, "adaptation.states")
    state_items = (
        [item for item in states if isinstance(item, dict)]
        if isinstance(states, list)
        else []
    )
    add_record(
        key="panel_breadth",
        label="Cross-symbol panel breadth",
        path="panel",
        section_names=("panel.symbol_results",),
        dimensions=panel_dimensions,
        summary=dict(artifact.get("panel") or {}),
        gate_names=("panel_breadth",),
    )
    rolling_attribution = artifact.get("rolling_test_attribution") or {}
    evidence_scope = artifact.get("evidence_scope") or {}
    source_executions = rolling_attribution.get("source_executions")
    source_executions = source_executions if isinstance(source_executions, list) else []
    add_record(
        key="rolling_test_attribution",
        label="Rolling test-fold evidence scope",
        path="rolling_test_attribution",
        section_names=("rolling_test_attribution",),
        dimensions={
            "scope": rolling_attribution.get("scope"),
            "fold_count": rolling_attribution.get("fold_count"),
            "source_execution_count": rolling_attribution.get("source_execution_count"),
            "source_execution_ids": [
                item.get("source_execution_id")
                for item in source_executions
                if isinstance(item, dict)
            ],
            "training_contributes_to_economic_results": rolling_attribution.get(
                "training_contributes_to_economic_results"
            ),
            "holdout_exposed": rolling_attribution.get("holdout_exposed"),
        },
        summary={**evidence_scope, **rolling_attribution},
    )
    diagnostic_replay = _at(artifact, "diagnostics.whole_development_replay")
    add_record(
        key="whole_development_diagnostic",
        label="Whole-development replay diagnostic",
        path="diagnostics.whole_development_replay",
        section_names=("diagnostics.whole_development_replay",),
        dimensions={
            field: diagnostic_replay.get(field)
            for field in (
                "scope",
                "eligible_for_candidate_gates",
                "training_contributes_to_economic_results",
                "holdout_exposed",
                "source_dataset_identity",
            )
            if isinstance(diagnostic_replay, dict) and field in diagnostic_replay
        },
        summary=diagnostic_replay if isinstance(diagnostic_replay, dict) else {},
    )
    for symbol in symbols:
        name = str(symbol.get("symbol") or "unknown")
        add_record(
            key=f"panel_symbol_{name}",
            label=f"Panel result · {name}",
            path=f"panel.symbol_results[{name}]",
            section_names=("panel.symbol_results",),
            dimensions={
                **panel_dimensions,
                **{
                    field: symbol.get(field)
                    for field in (
                        "symbol",
                        "calendar_months",
                        "required_months",
                        "calendar_coverage",
                    )
                    if field in symbol
                },
            },
            summary=symbol,
            gate_names=("panel_breadth",),
            failure_reasons=item_failures(symbol),
            upstream={
                "symbol_dataset": symbol.get("dataset_identity"),
                "symbol_configuration": symbol.get("configuration_identity"),
                "symbol_execution": symbol.get("execution_configuration_identity"),
            },
        )

    regime_coverage = artifact.get("regimes") or {}
    add_record(
        key="regime_coverage",
        label="Analytical regime coverage",
        path="regimes",
        section_names=("regimes",),
        dimensions={
            **panel_dimensions,
            "cells": len(cells),
            "coverage_complete": regime_coverage.get("coverage_complete"),
            "calendar_coverage_complete": regime_coverage.get(
                "calendar_coverage_complete"
            ),
        },
        summary=regime_coverage,
        gate_names=(
            "regime_coverage_gate",
            "regime_coverage_complete",
            "panel_regime_day_coverage",
        ),
    )
    add_record(
        key="panel_regime_day_coverage",
        label="Cross-symbol regime day coverage",
        path="regimes.coverage.panel",
        section_names=("regimes.coverage",),
        dimensions={
            "scope": "development_rolling_primary_test_folds",
            "cells": len((regime_coverage.get("coverage") or {}).get("panel", {}).get("cells", [])),
        },
        summary=(regime_coverage.get("coverage") or {}).get("panel", {}),
        gate_names=("panel_regime_day_coverage",),
    )
    regime_gates = (
        "positive_regime_cells",
        "sideways_aggregate",
        "adverse_cells_within_risk",
    )
    for cell in cells:
        name = str(cell.get("cell") or "unknown")
        add_record(
            key=f"regime_cell_{name.replace(':', '_')}",
            label=f"Regime cell · {name}",
            path=f"regimes.cells[{name}]",
            section_names=("regimes.cells",),
            dimensions={
                field: cell.get(field)
                for field in (
                    "cell",
                    "trend",
                    "volatility",
                    "calendar_months",
                    "calendar_days",
                    "required_days",
                    "folds",
                    "source_execution_ids",
                    "required_months",
                    "calendar_coverage",
                    "months",
                )
                if field in cell
            },
            summary=cell,
            gate_names=regime_gates,
            failure_reasons=item_failures(cell),
        )

    add_record(
        key="adaptation_coverage",
        label="Grid adaptation state coverage",
        path="adaptation",
        section_names=("adaptation",),
        dimensions={
            **panel_dimensions,
            "states": [item.get("state") for item in state_items],
        },
        summary=dict(artifact.get("adaptation") or {}),
        gate_names=(
            "adaptation_state_coverage",
            "downtrend_no_chase",
            "uncertain_evidence_freeze",
        ),
    )
    for state in state_items:
        name = str(state.get("state") or "unknown")
        add_record(
            key=f"adaptation_state_{name}",
            label=f"Adaptation state · {name}",
            path=f"adaptation.states[{name}]",
            section_names=("adaptation",),
            dimensions={
                **panel_dimensions,
                **{
                    field: state.get(field)
                    for field in ("state", "calendar_months", "covered", "months")
                    if field in state
                },
            },
            summary=state,
            gate_names=(
                "adaptation_state_coverage",
                "downtrend_no_chase",
                "uncertain_evidence_freeze",
            ),
            failure_reasons=item_failures(state),
        )

    for symbol_record in (artifact.get("panel") or {}).get("symbol_results", []):
        if not isinstance(symbol_record, dict):
            continue
        symbol_name = str(symbol_record.get("symbol") or "unknown")
        walk_forward = symbol_record.get("walk_forward")
        if not isinstance(walk_forward, dict):
            continue
        for path_key, path_label in (
            ("rolling_primary", "Rolling-primary"),
            ("expanding_sensitivity", "Expanding sensitivity"),
        ):
            path_record = walk_forward.get(path_key)
            if not isinstance(path_record, dict):
                continue
            path = f"panel.symbol_results[{symbol_name}].walk_forward.{path_key}"
            raw_path_summary = path_record.get("summary")
            path_summary = (
                raw_path_summary if isinstance(raw_path_summary, dict) else {}
            )
            raw_path_gates = path_record.get("gates")
            path_gate_values = (
                raw_path_gates if isinstance(raw_path_gates, dict) else {}
            )
            path_gate_results = []
            if isinstance(path_gate_values, dict):
                for gate_name, result in path_gate_values.items():
                    if not isinstance(result, dict):
                        continue
                    passed = result.get("passed")
                    status = (
                        "PASSED"
                        if passed is True
                        else "FAILED"
                        if passed is False
                        else "MISSING"
                    )
                    threshold = f"required {result.get('required')}; actual {result.get('actual')}"
                    reason = f"{path_label} {gate_name.replace('_', ' ')} {status.lower()} ({threshold})"
                    path_gate_results.append(
                        {
                            "name": f"{path_key}_{gate_name}",
                            "label": f"{path_label} · {gate_name.replace('_', ' ')}",
                            "status": status,
                            "path": f"{path}.gates.{gate_name}",
                            "reason": reason,
                        }
                    )
            add_record(
                key=f"walk_forward_{symbol_name}_{path_key}",
                label=f"{path_label} walk-forward · {symbol_name}",
                path=path,
                section_names=("panel.symbol_results",),
                dimensions={
                    "symbol": symbol_name,
                    "path": path_key,
                    "calendar_months": symbol_record.get("calendar_months"),
                    "required_months": symbol_record.get("required_months"),
                    "calendar_coverage": symbol_record.get("calendar_coverage"),
                },
                summary=dict(path_summary),
                additional_gates=path_gate_results,
                failure_reasons=item_failures(path_record),
                upstream={
                    "walk_forward_artifact": (walk_forward.get("identity") or {}).get(
                        "artifact_id"
                    )
                },
            )
            folds = path_record.get("folds")
            for fold in folds if isinstance(folds, list) else []:
                if not isinstance(fold, dict):
                    continue
                fold_number = fold.get("fold")
                add_record(
                    key=f"walk_forward_{symbol_name}_{path_key}_fold_{fold_number}",
                    label=f"{path_label} fold {fold_number} · {symbol_name}",
                    path=f"{path}.folds[{fold_number}]",
                    section_names=("panel.symbol_results",),
                    dimensions={
                        "symbol": symbol_name,
                        "path": path_key,
                        "fold": fold_number,
                        "calendar_months": symbol_record.get("calendar_months"),
                        "required_months": symbol_record.get("required_months"),
                        "calendar_coverage": symbol_record.get("calendar_coverage"),
                        "training": fold.get("training"),
                        "test": fold.get("test"),
                        "allocation_denominator": fold.get("allocation_denominator"),
                        "reset_proof": fold.get("reset_proof"),
                    },
                    summary=dict(fold.get("results") or {}),
                    gate_names=(),
                    failure_reasons=item_failures(fold),
                    upstream={
                        "walk_forward_artifact": (
                            walk_forward.get("identity") or {}
                        ).get("artifact_id"),
                        "fold_configuration": fold.get("configuration_identity"),
                    },
                )

    for name in (
        "buy_and_hold_base_appreciation",
        "positive_realized_paired_cycle_evidence",
        "regime_attribution",
    ):
        value = _at(artifact, f"economics.{name}")
        if isinstance(value, dict):
            add_record(
                key=f"economics_{name}",
                label=name.replace("_", " ").capitalize(),
                path=f"economics.{name}",
                section_names=("economics",),
                dimensions={"measure": name, **panel_dimensions},
                summary=value,
                gate_names=("realized_paired_cycle_evidence",)
                if name == "positive_realized_paired_cycle_evidence"
                else (),
                failure_reasons=item_failures(value),
            )

    concentration = artifact.get("concentration") or {}
    add_record(
        key="concentration",
        label="Result concentration",
        path="concentration",
        section_names=("concentration",),
        dimensions=panel_dimensions,
        summary=concentration,
        gate_names=("concentration",),
        failure_reasons=item_failures(concentration),
    )
    stress = artifact.get("stress") or {}
    settings = stress.get("settings") if isinstance(stress, dict) else None
    for setting in settings if isinstance(settings, list) else []:
        if not isinstance(setting, dict):
            continue
        name = str(setting.get("name") or "unknown")
        add_record(
            key=f"stress_setting_{name}",
            label=f"Adverse execution setting · {name}",
            path=f"stress.settings[{name}]",
            section_names=("stress",),
            dimensions={"setting": name, **panel_dimensions},
            summary=setting,
            gate_names=("adverse_stress_settings", "every_stress_path_changed"),
            failure_reasons=item_failures(setting),
        )
    combined = stress.get("combined") if isinstance(stress, dict) else None
    if isinstance(combined, dict):
        add_record(
            key="stress_combined",
            label="Combined adverse execution stress",
            path="stress.combined",
            section_names=("stress",),
            dimensions=panel_dimensions,
            summary=combined,
            gate_names=("combined_stress",),
            failure_reasons=item_failures(combined),
        )

    invariants = artifact.get("invariants") or {}
    add_record(
        key="invariants",
        label="Execution invariants",
        path="invariants",
        section_names=("invariants",),
        dimensions={**panel_dimensions, "invariants": list(invariants)},
        summary=invariants,
        gate_names=("invariants",),
    )
    for name, value in invariants.items():
        if not isinstance(value, dict):
            continue
        add_record(
            key=f"invariant_{name}",
            label=f"Execution invariant · {name.replace('_', ' ')}",
            path=f"invariants.{name}",
            section_names=("invariants",),
            dimensions={"invariant": name, **panel_dimensions},
            summary=value,
            gate_names=("invariants",),
            failure_reasons=item_failures(value),
        )
    for gate in gate_payload:
        name = str(gate.get("name") or "unknown")
        add_record(
            key=f"gate_{name}",
            label=f"Gate · {gate.get('label', name)}",
            path=str(gate.get("path") or "gates"),
            section_names=(str(gate.get("path") or "gates").split(".", 1)[0],),
            dimensions={"gate": name, **panel_dimensions},
            summary=gate,
            gate_names=(name,),
            failure_reasons=[str(gate.get("reason"))]
            if gate.get("status") in {"FAILED", "MISSING"}
            else [],
        )
    return records


_NOT_SEALED_REASONS = {
    "queued": "The Ticket 17 job is queued on the durable worker.",
    "running": "The Ticket 17 job is running on the durable worker.",
    "resumable": "The Ticket 17 job stopped before sealing and can be resumed.",
    "cancelled": "The Ticket 17 job was cancelled before sealing.",
    "failed": "The Ticket 17 job failed before sealing.",
}


def _robustness_from_job(
    job: PanelRobustnessJob,
    binding: PanelRobustnessCandidateBinding,
    panel_cache_key: str | None,
) -> ResearchCandidateRobustnessEvidence:
    stale_reasons: list[str] = []
    stored_binding = job.request.candidate_binding
    if stored_binding is None:
        stale_reasons.append("stored job has no candidate_binding")
    else:
        expected = binding.model_dump(mode="json")
        actual = stored_binding.model_dump(mode="json")
        stale_reasons.extend(
            f"candidate_binding.{field} differs from the current candidate"
            for field, value in expected.items()
            if actual.get(field) != value
        )
    if panel_cache_key is not None and job.identity.cache_key != panel_cache_key:
        stale_reasons.append("panel_cache_key differs from the current candidate")

    job_status = _JOB_STATUS_TO_ROBUSTNESS.get(job.status, "unavailable")
    status = "stale" if stale_reasons else job_status
    freshness: Literal["current", "stale", "unknown"] = (
        "stale" if stale_reasons else "current"
    )
    base: dict[str, Any] = {
        "status": status,
        "freshness": freshness,
        "qualification_track": job.request.qualification_track,
        "qualification_policy_id": job.request.qualification_policy_id,
        "failure_reasons": stale_reasons,
        "job_id": job.id,
        "job_status": job.status,
        "progress": job.progress,
        "phase": job.phase,
        "error": job.error,
        "submitted_at": job.created_at,
        "updated_at": job.updated_at,
        "cache_hit": job.cache_hit,
        "identities": {
            "panel_request": job.identity.request,
            "panel_configuration": job.identity.configuration,
            "panel_contract": job.identity.contract,
            "panel_cache_key": job.identity.cache_key,
            "calendar": binding.calendar_identity,
            "producer": job.identity.code,
        },
    }
    if job_status != "completed":
        return ResearchCandidateRobustnessEvidence(
            **base,
            reason=(
                "; ".join(stale_reasons)
                if stale_reasons
                else _NOT_SEALED_REASONS.get(
                    job_status, "The Ticket 17 job has no sealed artifact."
                )
            ),
        )

    artifact = job.result
    if not isinstance(artifact, dict):
        return ResearchCandidateRobustnessEvidence(
            **{
                **base,
                "status": "stale" if stale_reasons else "failed",
                "failure_reasons": [
                    *stale_reasons,
                    "completed job has no sealed panel-regime-adverse artifact",
                ],
            },
            reason=(
                "; ".join(stale_reasons)
                if stale_reasons
                else "The completed job has no sealed panel-regime-adverse artifact; it fails closed."
            ),
        )
    if artifact.get("schema") != TICKET17_EVIDENCE_SCHEMA:
        legacy = artifact.get("schema") == "panel-regime-adverse-evidence/v1"
        reason = (
            "completed job contains a legacy Ticket 17 artifact without rolling test-fold attribution"
            if legacy
            else "completed job contains an unsupported Ticket 17 artifact schema"
        )
        return ResearchCandidateRobustnessEvidence(
            **{
                **base,
                "status": "stale",
                "freshness": "stale",
                "failure_reasons": [*stale_reasons, reason],
            },
            reason=reason,
            gate_outcome="NOT_EVALUATED",
        )
    if (
        artifact.get("qualification_track") != job.request.qualification_track
        or artifact.get("qualification_policy_id")
        != job.request.qualification_policy_id
    ):
        stale_reasons.append(
            "sealed artifact qualification identity differs from its durable request"
        )
        base["failure_reasons"] = stale_reasons
        base["status"] = "stale"
        base["freshness"] = "stale"
        return ResearchCandidateRobustnessEvidence(
            **base,
            reason=stale_reasons[-1],
            gate_outcome="NOT_EVALUATED",
        )

    provenance = artifact.get("provenance") or {}
    regimes = artifact.get("regimes") or {}
    identity = artifact.get("identity") or {}
    artifact_binding = stored_binding if stale_reasons else binding
    cells = _regime_cells(artifact)
    panel = artifact.get("panel") or {}
    symbol_results = panel.get("symbol_results") or []
    proposed_symbol = panel.get("proposed_symbol")
    proposed = next(
        (
            item
            for item in symbol_results
            if isinstance(item, dict) and item.get("symbol") == proposed_symbol
        ),
        None,
    )
    walk_forward = proposed.get("walk_forward") if isinstance(proposed, dict) else None
    if isinstance(walk_forward, dict):
        walk_forward_candidate_identity = walk_forward.get("candidate_identity") or {}
        if artifact_binding is not None:
            walk_forward_candidate_identity = {
                "search_configuration": artifact_binding.candidate_configuration_identity,
                "engine_configuration": artifact_binding.engine_configuration_identity,
                "source_dataset": artifact_binding.dataset_identity,
                "source_range": artifact_binding.range_identity,
                "development_dataset": (
                    (walk_forward.get("development") or {}).get("dataset_identity")
                    if isinstance(walk_forward.get("development"), dict)
                    else None
                ),
            }
        walk_forward = {
            **walk_forward,
            "candidate_identity": walk_forward_candidate_identity,
        }
    economics = artifact.get("economics") or {}
    attribution = {
        key: economics[key]
        for key in (
            "buy_and_hold_base_appreciation",
            "positive_realized_paired_cycle_evidence",
            "regime_attribution",
        )
        if key in economics
    }
    gates = (
        []
        if stale_reasons
        else evaluate_gate_matrix(
            artifact, qualification_track=job.request.qualification_track
        )
    )
    computed = provenance.get("computed") is True
    return ResearchCandidateRobustnessEvidence(
        **{
            **base,
            "identities": {
                **base["identities"],
                "artifact": identity.get("artifact_id"),
                "configuration": identity.get("configuration_identity"),
                "execution_configuration": identity.get(
                    "execution_configuration_identity"
                ),
                "development_dataset": identity.get("development_dataset_identity"),
                "candidate_configuration": (
                    artifact_binding.candidate_configuration_identity
                    if artifact_binding is not None
                    else None
                ),
                "engine_configuration": (
                    artifact_binding.engine_configuration_identity
                    if artifact_binding is not None
                    else None
                ),
                "source_dataset": artifact_binding.dataset_identity
                if artifact_binding is not None
                else None,
                "source_range": artifact_binding.range_identity
                if artifact_binding is not None
                else None,
                "calendar": artifact_binding.calendar_identity
                if artifact_binding is not None
                else None,
                "producer": artifact_binding.producer_identity
                if artifact_binding is not None
                else None,
                "qualification_track": job.request.qualification_track,
                "qualification_policy_id": job.request.qualification_policy_id,
            },
        },
        reason=(
            "; ".join(stale_reasons)
            if stale_reasons
            else (
                "Every required section is computed from canonical executions."
                if computed
                else "Required sections are unverified; the artifact is not robustness evidence."
            )
        ),
        computed=computed,
        provenance_kind=str(provenance["kind"]) if provenance.get("kind") else None,
        required_sections=list(provenance.get("required_sections") or []),
        unverified_sections=list(provenance.get("unverified_sections") or []),
        populated_cells=sum(1 for cell in cells if cell.get("status") == "VERIFIED"),
        total_cells=len(cells),
        coverage_complete=regimes.get("coverage_complete") is True,
        calendar_coverage_complete=regimes.get("calendar_coverage_complete") is True,
        evidence_scope=dict(artifact.get("evidence_scope") or {}),
        regime_coverage=dict(regimes.get("coverage") or {}),
        diagnostic_whole_development_replay=dict(
            _at(artifact, "diagnostics.whole_development_replay")
            if isinstance(_at(artifact, "diagnostics.whole_development_replay"), dict)
            else {}
        ),
        regime_cells=cells,
        adaptation_states=list((artifact.get("adaptation") or {}).get("states") or []),
        walk_forward=walk_forward,
        methodology=dict(artifact.get("methodology") or {}),
        attribution=attribution,
        gates=gates,
        gate_outcome=(
            "NOT_EVALUATED" if stale_reasons or not computed else _gate_outcome(gates)
        ),
        concentration=(
            artifact.get("concentration")
            if isinstance(artifact.get("concentration"), dict)
            else None
        ),
        stress=dict(artifact.get("stress") or {}),
        invariants=dict(artifact.get("invariants") or {}),
        panel_symbols=_panel_symbols(artifact),
        audit_records=(
            _audit_records(
                artifact,
                binding=artifact_binding,
                freshness=freshness,
                gates=gates,
                binding_failure_reasons=stale_reasons,
            )
            if artifact_binding is not None
            else []
        ),
    )


def compose_candidate_evidence(
    *,
    result_id: str,
    project_id: str,
    job_id: str,
    candidate_ordinal: int,
    binding: PanelRobustnessCandidateBinding | None,
    calendar_readiness: PanelRobustnessCalendarReadiness | None = None,
    binding_error: str | None,
    panel_cache_key: str | None,
    job: PanelRobustnessJob | None,
) -> ResearchCandidateEvidence:
    if binding is None:
        reason = binding_error or "The candidate cannot be bound to Ticket 17 evidence."
        stored_artifact = (
            job.result if job is not None and isinstance(job.result, dict) else {}
        )
        stored_provenance = stored_artifact.get("provenance")
        stored_provenance = (
            stored_provenance if isinstance(stored_provenance, dict) else {}
        )
        stored_identity = stored_artifact.get("identity")
        stored_identity = stored_identity if isinstance(stored_identity, dict) else {}
        stored_binding = job.request.candidate_binding if job is not None else None
        robustness = ResearchCandidateRobustnessEvidence(
            status="stale" if job is not None else "unavailable",
            reason=(
                f"The stored artifact cannot be verified against a current candidate binding: {reason}"
                if job is not None
                else reason
            ),
            freshness="stale" if job is not None else "unknown",
            failure_reasons=[reason] if job is not None else [],
            job_id=job.id if job is not None else None,
            job_status=job.status if job is not None else None,
            progress=job.progress if job is not None else None,
            phase=job.phase if job is not None else None,
            error=job.error if job is not None else None,
            submitted_at=job.created_at if job is not None else None,
            updated_at=job.updated_at if job is not None else None,
            cache_hit=job.cache_hit if job is not None else False,
            computed=stored_provenance.get("computed"),
            provenance_kind=stored_provenance.get("kind"),
            required_sections=list(stored_provenance.get("required_sections") or []),
            unverified_sections=list(
                stored_provenance.get("unverified_sections") or []
            ),
            gate_outcome="NOT_EVALUATED" if job is not None else None,
            identities={
                "panel_request": job.identity.request if job is not None else None,
                "panel_configuration": (
                    job.identity.configuration if job is not None else None
                ),
                "panel_contract": job.identity.contract if job is not None else None,
                "panel_cache_key": job.identity.cache_key if job is not None else None,
                "producer": job.identity.code if job is not None else None,
                "artifact": stored_identity.get("artifact_id"),
                "candidate_configuration": (
                    stored_binding.candidate_configuration_identity
                    if stored_binding is not None
                    else None
                ),
                "engine_configuration": (
                    stored_binding.engine_configuration_identity
                    if stored_binding is not None
                    else None
                ),
                "source_dataset": (
                    stored_binding.dataset_identity
                    if stored_binding is not None
                    else None
                ),
                "source_range": (
                    stored_binding.range_identity
                    if stored_binding is not None
                    else None
                ),
            },
        )
        return ResearchCandidateEvidence(
            result_id=result_id,
            project_id=project_id,
            job_id=job_id,
            candidate_ordinal=candidate_ordinal,
            binding_status="unavailable",
            binding_reason=reason,
            calendar_readiness=calendar_readiness,
            robustness=robustness,
        )
    robustness = (
        ResearchCandidateRobustnessEvidence(
            status="not_submitted",
            reason=(
                calendar_readiness.reason
                if calendar_readiness is not None
                and calendar_readiness.status == "blocked"
                else "No Ticket 17 evidence exists for this exact candidate yet. Submit it as a durable job."
            ),
        )
        if job is None
        else _robustness_from_job(job, binding, panel_cache_key)
    )
    return ResearchCandidateEvidence(
        result_id=result_id,
        project_id=project_id,
        job_id=job_id,
        candidate_ordinal=candidate_ordinal,
        binding_status="bound",
        binding_reason="Bound to this exact Search trial, its engine identity, and its bound data range.",
        binding=binding,
        panel_cache_key=panel_cache_key,
        calendar_readiness=calendar_readiness,
        robustness=robustness,
    )
