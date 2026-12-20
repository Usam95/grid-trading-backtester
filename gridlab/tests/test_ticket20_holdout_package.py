from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

import gridlab.research.holdout_package as holdout_package_module
from gridlab.research.holdout_package import (
    HoldoutBundle,
    HoldoutFreeze,
    HoldoutPathResult,
    SQLiteHoldoutPackageStore,
    _prepare_package,
    admit_package,
    evaluate_holdout,
    prepare_package,
    seal_package,
    transfer_package,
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
    fold_selection_decision_identity,
    independent_fold_local_evidence,
    stable_identity,
)
from gridlab.research.panel_robustness import (
    PANEL_SYMBOLS,
    REQUIRED_PANEL_SYMBOLS,
    TICKET17_CONCENTRATION_GATE_ID,
    TICKET17_EVIDENCE_SCHEMA,
)
from gridlab.research.holdout_exposure import (
    ExposureCoverage,
    ExposureSnapshot,
    historical_baseline_snapshot,
)


def synthetic_reviewed_exposure_snapshot() -> ExposureSnapshot:
    baseline = historical_baseline_snapshot()
    coverage = ExposureCoverage(
        source_system="binance-spot-official",
        source_lineage="binance-spot-official:BTCEUR",
        symbol="BTCEUR",
        start=datetime(2030, 1, 1, tzinfo=timezone.utc),
        end_exclusive=datetime(2032, 1, 1, tzinfo=timezone.utc),
        reviewer_identity="synthetic-test-reviewer",
        inventory_identity="synthetic-test-inventory",
        resolved_unknown_consumers=("ticket112-archive-wide-evidence-and-audit",),
    )
    return ExposureSnapshot.create(baseline.records, (coverage,), baseline.uncertainties)


@pytest.fixture(autouse=True)
def install_synthetic_exposure_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    original = SQLiteHoldoutPackageStore.__init__

    def initialize(store: SQLiteHoldoutPackageStore, path: Path) -> None:
        original(store, path)
        store.activate_exposure_snapshot(synthetic_reviewed_exposure_snapshot())

    monkeypatch.setattr(SQLiteHoldoutPackageStore, "__init__", initialize)


def _content_identity(prefix: str, value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return f"{prefix}:{hashlib.sha256(raw).hexdigest()}"


def _walk_forward_window_contract(
    symbol: str,
    source_start: datetime,
    development_dataset_identity: str,
    *,
    holdout_ready: bool,
) -> dict:
    base = derive_window_contract(
        source_start,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        holdout_months=HOLDOUT_MONTHS,
    )
    origin_identity = f"synthetic-source-origin:{symbol}"
    source_dataset_identity = f"synthetic-source-dataset:{symbol}"
    interval = "1mo"
    source_range_identity = content_identity(
        "development-holdout-source-range/v1",
        {
            "source_origin_identity": origin_identity,
            "start": base["source"]["start"],
            "end_exclusive": base["source"]["end_exclusive"],
            "interval": interval,
            "derivation_policy": DERIVATION_POLICY,
        },
    )
    holdout_reference = {
        "source_dataset_identity": source_dataset_identity,
        "source_range_identity": source_range_identity,
        "start": base["locked_holdout"]["start"],
        "end_exclusive": base["locked_holdout"]["end_exclusive"],
        "interval": interval,
        "derivation_policy": DERIVATION_POLICY,
    }
    return {
        **base,
        "development_only": True,
        "holdout_exposed": False,
        "symbol": symbol,
        "source_origin_identity": origin_identity,
        "source_dataset_identity": source_dataset_identity,
        "source_range_identity": source_range_identity,
        "interval": interval,
        "derivation_policy": DERIVATION_POLICY,
        "source": {
            **base["source"],
            "dataset_identity": source_dataset_identity,
            "range_identity": source_range_identity,
            "sequence_identity": None,
            "identity_kind": "BACKEND_SOURCE_DATASET",
            "records_scope": "development_only",
        },
        "development": {
            **base["development"],
            "status": "READY",
            "start": source_start.isoformat(),
            "end_exclusive": base["development"]["end_exclusive"],
            "dataset_identity": development_dataset_identity,
            "range_identity": f"synthetic-development-range:{symbol}",
        },
        "locked_holdout": {
            **base["locked_holdout"],
            "status": "READY" if holdout_ready else "NOT_EVALUATED",
            "dataset_identity": content_identity(
                "locked-holdout-range-reference/v1", holdout_reference
            ),
            "range_identity": content_identity("locked-holdout-range/v1", holdout_reference),
            "sequence_identity": None,
            "identity_kind": "SOURCE_RANGE_REFERENCE",
            "values_read": False,
            "values_exposed": False,
        },
    }


def test_ticket20_rejects_legacy_calendar_contract_version() -> None:
    contract = _walk_forward_window_contract(
        "BTCEUR",
        datetime(2023, 4, 1, tzinfo=timezone.utc),
        "development-dataset",
        holdout_ready=True,
    )
    contract["schema"] = "development-holdout-calendar/v1"
    contract["policy"] = "calendar-slice-from-walk-forward-fold-geometry/v1"

    with pytest.raises(ValueError, match="calendar schema or derivation policy is stale"):
        holdout_package_module._validate_handoff_window_contract(contract, "legacy Ticket 18")


def _independent_ticket16_methodology(
    symbol: str = "BTCEUR",
    *,
    source_start: datetime = datetime(2021, 1, 1, tzinfo=timezone.utc),
    execution_configuration_identity: str = "synthetic-execution-configuration:candidate",
    development_dataset_identity: str = "development-dataset",
) -> tuple[list[dict], dict]:
    parameter_values = {"grid.levels": [8, 12]}
    candidate_configurations = [{"grid.levels": 12}, {"grid.levels": 8}]
    parameter_space_identity = _content_identity(
        "candidate-space/v2",
        {
            "parameter_space": parameter_values,
            "candidate_configurations": candidate_configurations,
        },
    )
    selection_policy = {
        "name": "fold-local-grid-search/v1",
        "objective": "deflated_sharpe",
        "maximize": True,
        "training_boundary": "training_end_at_test_start_exclusive/v1",
        "candidate_source": "declared-parameter-space/v1",
        "tie_break": "canonical-parameter-json-ascending/v1",
        "candidate_count": 2,
    }
    selection_policy_identity = _content_identity(
        "fold-selection-policy/v1", selection_policy
    )
    candidate_configuration = {
        "symbol": symbol,
        "grid": {"levels": 12, "lower": 80.0, "upper": 120.0},
    }
    folds = []
    source_origin_identity = f"synthetic-source-origin:{symbol}"
    for index in range(ROLLING_FOLDS):
        train_start = add_months(source_start, index * TEST_MONTHS)
        train_end = add_months(train_start, TRAIN_MONTHS)
        test_end = add_months(train_end, TEST_MONTHS)
        train_id = f"{symbol}-development-train-{index + 1}"
        test_id = f"{symbol}-development-test-{index + 1}"
        train_range_id = stable_identity(
            "walk-forward-training-range/v1",
            {
                "source_origin_identity": source_origin_identity,
                "start": train_start.isoformat(),
                "end_exclusive": train_end.isoformat(),
            },
        )
        test_range_id = stable_identity(
            "walk-forward-test-range/v1",
            {
                "source_origin_identity": source_origin_identity,
                "start": train_end.isoformat(),
                "end_exclusive": test_end.isoformat(),
            },
        )
        folds.append(
            {
                "fold": index + 1,
                "path": "rolling_primary",
                "selected_params": {"grid.levels": 12},
                "training": {
                    "start": train_start.isoformat(),
                    "end_exclusive": train_end.isoformat(),
                },
                "test": {
                    "start": train_end.isoformat(),
                    "end_exclusive": test_end.isoformat(),
                },
                "data_identities": {
                    "training": {
                        "dataset_identity": train_id,
                        "range_identity": train_range_id,
                    },
                    "test": {
                        "dataset_identity": test_id,
                        "range_identity": test_range_id,
                    },
                },
                "configuration_identity": f"configuration:{symbol}:{index + 1}",
                "reset_proof": {
                    "boundary": f"fold-{index + 1}-start",
                    "reset_performed": True,
                    "reset_fields": ["open_orders", "inventory_lots"],
                    "state_empty_before_training": True,
                    "cross_fold_state_carried": False,
                    "fresh_runtime_instance": True,
                },
                    "selection": {
                    "classification": "genuine_fold_local_parameter_selection",
                    "selection_exposed": False,
                    "qualified_for_independent_oos": True,
                        "candidate_pool_result_independent": True,
                    "candidate_count": 2,
                        "parameter_space_identity": parameter_space_identity,
                        "candidate_configuration_set_identity": parameter_space_identity,
                        "selection_policy_identity": selection_policy_identity,
                    "objective": "deflated_sharpe",
                    "candidate_evaluations": [
                        {"parameters": {"grid.levels": 12}, "score": 0.8, "status": "COMPLETED"},
                        {"parameters": {"grid.levels": 8}, "score": 0.4, "status": "COMPLETED"},
                    ],
                        "decision_identity": fold_selection_decision_identity(
                            training_data_identity=train_id,
                            parameter_space_identity=parameter_space_identity,
                            selection_policy_identity=selection_policy_identity,
                            candidate_evaluations=[
                                {"parameters": {"grid.levels": 12}, "score": 0.8, "status": "COMPLETED"},
                                {"parameters": {"grid.levels": 8}, "score": 0.4, "status": "COMPLETED"},
                            ],
                            selected_params={"grid.levels": 12},
                        ),
                        "selected_configuration_identity": _content_identity(
                            "fold-selected-configuration/v1",
                            {
                                "base": candidate_configuration,
                                "params": {"grid.levels": 12},
                            },
                        ),
                    "training_data_identity": train_id,
                    "test_data_identity": test_id,
                },
            }
        )
    methodology = {
        "schema": "walk-forward-methodology/v2",
        "classifications": {
            "frozen_configuration_historical_evaluation": "COMPUTED",
            "genuine_fold_local_parameter_selection": "COMPUTED",
            "rolling_walk_forward_evaluation": "COMPUTED",
            "expanding_window_sensitivity": "COMPUTED",
            "development_search": "NOT_BOUND",
            "independent_out_of_sample_evidence": "ELIGIBLE",
            "locked_promotion_holdout": "SEALED_NOT_EVALUATED",
        },
        "candidate_configuration": {
        "identity": f"synthetic-frozen-candidate:{symbol}",
            "configuration": candidate_configuration,
        },
        "evidence_binding": {
            "execution_configuration_identity": execution_configuration_identity,
            "development_dataset_identity": development_dataset_identity,
        },
        "parameter_space": {
            "values": parameter_values,
            "identity": parameter_space_identity,
            "candidate_configurations": candidate_configurations,
        },
        "selection_policy": {
            **selection_policy,
            "identity": selection_policy_identity,
        },
        "development_search": {"status": "NOT_BOUND"},
        "independent_oos_evidence": {
            "classification": "independent_out_of_sample_evidence",
            "eligible": True,
            "evidence_path": "rolling_primary",
            "selection_exposed": False,
            "reason": "synthetic complete independent evidence",
            "fold_count": ROLLING_FOLDS,
            "candidate_count": 2,
            "candidate_space_identity": parameter_space_identity,
            "selection_policy_identity": selection_policy_identity,
        },
        "locked_promotion_holdout": {
            "classification": "locked_promotion_holdout",
            "status": "SEALED_NOT_EVALUATED",
            "values_read": False,
            "values_exposed": False,
        },
        "frozen_candidate_exposure": {
            "direct_interval_overlap_count": None,
            "retrospective_selection_exposure_count": None,
            "unverified_fold_count": ROLLING_FOLDS,
            "folds": [],
        },
        "path_identities": {
            "rolling_primary": "synthetic-rolling-path",
            "expanding_sensitivity": "synthetic-expanding-path",
            "frozen_candidate_sensitivity": "synthetic-frozen-path",
        },
    }
    methodology["identity"] = _content_identity(
        "walk-forward-methodology/v2", methodology
    )
    return folds, methodology


def _independent_ticket17_artifact(
    execution_configuration_identity: str = "synthetic-execution-configuration:candidate",
    development_dataset_identity: str = "development-dataset",
    source_start: datetime = datetime(2021, 1, 1, tzinfo=timezone.utc),
    search_request_identity: str = "synthetic-ticket17-search-request",
    proposed_symbol: str | None = None,
) -> dict:
    symbols = list(PANEL_SYMBOLS)
    if proposed_symbol is not None and proposed_symbol not in symbols:
        symbols.append(proposed_symbol)
    search_space_identity = stable_identity(
        "synthetic-search-space/v1", {"grid.levels": [8, 12]}
    )
    search_candidates_identity = stable_identity(
        "synthetic-search-candidates/v1",
        [{"grid.levels": 8}, {"grid.levels": 12}],
    )
    source_search = {
        "classification": "development_search",
        "candidate_pool_source": "normalized_search_parameter_space/v1",
        "family_identity": "synthetic-ticket17-search-family",
        "request_identity": search_request_identity,
        "dataset_identity": development_dataset_identity,
        "range_identity": "synthetic-ticket17-search-range",
        "range_start": source_start.isoformat(),
        "range_end_exclusive": add_months(source_start, 1).isoformat(),
        "parameter_space_identity": search_space_identity,
        "candidate_configurations_identity": search_candidates_identity,
    }
    source_search["identity"] = development_search_binding_identity(source_search)
    assert source_search["identity"] is not None
    rows = []
    method_rows = []
    frozen_exposure = {}
    for symbol in symbols:
        folds, nested_methodology = _independent_ticket16_methodology(
            symbol,
            source_start=source_start,
            execution_configuration_identity=execution_configuration_identity,
            development_dataset_identity=development_dataset_identity,
        )
        walk_forward_contract = _walk_forward_window_contract(
            symbol,
            source_start,
            development_dataset_identity,
            holdout_ready=False,
        )
        walk_forward = {
            "schema": "walk-forward-return-activity-evidence/v1",
            "methodology": nested_methodology,
            "data_window_contract": walk_forward_contract,
            "rolling_primary": {"folds": folds},
        }
        walk_payload = dict(walk_forward)
        walk_forward["identity"] = {
            "artifact_id": _content_identity("sha256", walk_payload),
        }
        reason = nested_methodology["independent_oos_evidence"]["reason"]
        rows.append(
            {
                "symbol": symbol,
                "status": "VERIFIED",
                "rolling_passed": True,
                "expanding_passed": True,
                "walk_forward": walk_forward,
            }
        )
        nested_independent = nested_methodology["independent_oos_evidence"]
        method_rows.append(
            {
                "symbol": symbol,
                "classification": nested_independent["classification"],
                "eligible": nested_independent["eligible"],
                "reason": reason,
                "walk_forward_artifact_identity": walk_forward["identity"]["artifact_id"],
                "candidate_space_identity": nested_independent[
                    "candidate_space_identity"
                ],
                "selection_policy_identity": nested_independent[
                    "selection_policy_identity"
                ],
            }
        )
        frozen_exposure[symbol] = nested_methodology["frozen_candidate_exposure"]

    proposed = proposed_symbol or symbols[0]
    source_executions = [
        {
            "symbol": row["symbol"],
            "fold": fold["fold"],
            "source_execution_id": f"source-execution:{row['symbol']}:{fold['fold']}",
            "test_data_identity": fold["data_identities"]["test"]["dataset_identity"],
            "test_range_identity": fold["data_identities"]["test"]["range_identity"],
            "configuration_identity": fold["configuration_identity"],
            "selected_configuration_identity": fold["selection"][
                "selected_configuration_identity"
            ],
            "execution_configuration_identity": f"execution-config:{row['symbol']}:{fold['fold']}",
            "reset_proof": fold["reset_proof"],
            "test": fold["test"],
        }
        for row in rows
        for fold in row["walk_forward"]["rolling_primary"]["folds"]
    ]
    independent = {
        "classification": "independent_out_of_sample_evidence",
        "eligible": True,
        "evidence_path": "rolling_primary",
        "selection_exposed": False,
        "required_symbol_count": REQUIRED_PANEL_SYMBOLS,
        "eligible_symbol_count": len(symbols),
        "proposed_symbol": proposed,
        "proposed_symbol_eligible": True,
        "reason": "synthetic Ticket 17 independent fold-local evidence",
    }
    methodology = {
        "schema": "ticket118-panel-methodology/v3",
        "classifications": {
            "frozen_configuration_historical_evaluation": "COMPUTED",
            "genuine_fold_local_parameter_selection": "COMPUTED",
            "rolling_walk_forward_evaluation": "COMPUTED",
            "expanding_window_sensitivity": "COMPUTED",
            "development_search": "BOUND",
            "independent_out_of_sample_evidence": "ELIGIBLE",
            "locked_promotion_holdout": "SEALED_NOT_EVALUATED",
        },
        "panel_candidate_eligibility": {
            "classification": "independent_fold_local_and_economic_panel_breadth",
            "passed": True,
            "required_symbol_count": REQUIRED_PANEL_SYMBOLS,
            "eligible_symbol_count": len(symbols),
            "eligible_symbols": symbols,
            "proposed_symbol": proposed,
            "proposed_symbol_eligible": True,
            "reason": "synthetic Ticket 17 independent/economic breadth",
        },
        "independent_oos_evidence": independent,
        "symbol_results": method_rows,
        "frozen_candidate_exposure": frozen_exposure,
        "evidence_binding": {
            "execution_configuration_identity": execution_configuration_identity,
            "development_dataset_identity": development_dataset_identity,
        },
        "development_search": source_search,
        "locked_promotion_holdout": {
            "classification": "locked_promotion_holdout",
            "status": "SEALED_NOT_EVALUATED",
            "values_read": False,
            "values_exposed": False,
        },
    }
    methodology["identity"] = stable_identity("ticket118-panel-methodology/v3", methodology)
    artifact = {
        "schema": TICKET17_EVIDENCE_SCHEMA,
        "development_search": source_search,
        "data_window_contracts": {
            symbol: _walk_forward_window_contract(
                symbol,
                source_start,
                development_dataset_identity,
                holdout_ready=True,
            )
            for symbol in symbols
        },
        "provenance": {"computed": True, "unverified_sections": []},
        "panel": {
            "symbols": symbols,
            "evaluation_symbols": symbols,
            "canonical_panel_symbols": list(PANEL_SYMBOLS),
            "proposed_symbol": proposed,
            "breadth_rule": {
                "symbols_passing": len(symbols),
                "required_symbols": REQUIRED_PANEL_SYMBOLS,
                "proposed_symbol_passing": True,
                "passed": True,
            },
            "symbol_results": rows,
        },
        "methodology": methodology,
        "evidence_scope": {
            "classification": "development_rolling_test_evidence",
            "primary_path": "rolling_primary_test_folds",
            "training_contributes_to_economic_results": False,
            "holdout_exposed": False,
            "final_promotion_status": "NOT_EVALUATED",
        },
        "rolling_test_attribution": {
            "schema": "ticket17-rolling-test-attribution/v1",
            "scope": "development_rolling_primary_test_folds",
            "primary_path": "rolling_primary",
            "fold_count": ROLLING_FOLDS,
            "holdout_exposed": False,
            "training_contributes_to_economic_results": False,
            "coverage_schema": "ticket17-regime-day-coverage/v1",
            "source_execution_count": len(source_executions),
            "source_executions": source_executions,
        },
        "concentration": {
            "schema": "ticket17-concentration-evidence/v1",
            "gate_id": TICKET17_CONCENTRATION_GATE_ID,
            "scope": "development_rolling_primary_test_folds",
            "metric": "positive_regime_cell_net_pnl_share",
            "units": {"net_result": "EUR", "share": "fraction"},
            "numerator": 50.0,
            "denominator": 100.0,
            "share": 0.5,
            "accepted_limit": 0.70,
            "positive_cell_results": [
                {
                    "cell": "SIDEWAYS:LOW",
                    "net_pnl": 50.0,
                    "source_execution_ids": [
                        item["source_execution_id"] for item in source_executions
                    ],
                },
                {
                    "cell": "UPTREND:LOW",
                    "net_pnl": 50.0,
                    "source_execution_ids": [
                        item["source_execution_id"] for item in source_executions
                    ],
                },
            ],
            "source_execution_ids": [
                item["source_execution_id"] for item in source_executions
            ],
            "status": "PASSED",
            "passed": True,
            "reason": None,
            "diagnostics": {
                "max_symbol_share": 0.99,
                "max_interval_share": 0.98,
                "contributing_symbols": 1,
                "contributing_intervals": 1,
            },
        },
        "diagnostics": {
            "whole_development_replay": {
                "status": "COMPUTED",
                "scope": "complete_development_range_in_sample",
                "eligible_for_candidate_gates": False,
                "training_contributes_to_economic_results": True,
                "holdout_exposed": False,
            }
        },
        "regimes": {
            "coverage": {
                "schema": "ticket17-regime-day-coverage/v1",
                "proposed_symbol": {"passed": True, "cells": []},
                "panel": {"passed": True, "cells": []},
            }
        },
    }
    payload = dict(artifact)
    artifact["identity"] = {
        "artifact_id": stable_identity("sha256:sha256", payload),
        "report_id": stable_identity("sha256:sha256", payload),
        "execution_configuration_identity": execution_configuration_identity,
        "development_dataset_identity": development_dataset_identity,
    }
    return artifact


def _candidate_handoff_artifacts(
    candidate: str = "candidate",
    family: str = "family",
    holdout_end: str = "2026-12-01T00:00:00Z",
    holdout_start: str = "2026-02-01T00:00:00Z",
    search_request_identity: str = "synthetic-ticket17-search-request",
) -> tuple[dict, dict, dict, dict[str, str]]:
    configuration_id = f"synthetic-execution-configuration:{candidate}"
    holdout_start_at = datetime.fromisoformat(holdout_start.replace("Z", "+00:00"))
    development_start = add_months(
        holdout_start_at,
        -(TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS),
    )
    data_window = _walk_forward_window_contract(
        "BTCEUR", development_start, "development-dataset", holdout_ready=True
    )
    requested_holdout_end = datetime.fromisoformat(
        holdout_end.replace("Z", "+00:00")
    ).astimezone(timezone.utc)
    derived_holdout_end = datetime.fromisoformat(
        data_window["locked_holdout"]["end_exclusive"]
    )
    if requested_holdout_end != derived_holdout_end:
        data_window["source"]["end_exclusive"] = holdout_end
        data_window["locked_holdout"]["end_exclusive"] = holdout_end
    ticket16 = {
        "schema": "walk-forward-return-activity-evidence/v1",
        "provenance": {"computed": True, "unverified_sections": []},
        "data_window_contract": data_window,
    }
    ticket16["folds"], ticket16["methodology"] = _independent_ticket16_methodology(
        source_start=development_start,
        execution_configuration_identity=configuration_id,
        development_dataset_identity="development-dataset",
    )
    ticket16["identity"] = {
        "execution_configuration_identity": configuration_id,
        "development_dataset_identity": "development-dataset",
    }
    ticket16["identity"]["artifact_id"] = _content_identity(
        "sha256", {key: value for key, value in ticket16.items() if key != "identity"}
    )
    ticket16["identity"]["report_id"] = _content_identity(
        "sha256",
        {"report": {key: value for key, value in ticket16.items() if key != "identity"}},
    )
    ticket17 = _independent_ticket17_artifact(
        execution_configuration_identity=configuration_id,
        development_dataset_identity="development-dataset",
        source_start=development_start,
        search_request_identity=search_request_identity,
    )
    ticket17["qualification_track"] = "symbol_specific"
    ticket17["qualification_policy_id"] = "candidate-qualification-policy/v1"
    ticket17["methodology"]["qualification_claims"] = {
        "policy_id": "candidate-qualification-policy/v1",
        "selected_track": "symbol_specific",
        "symbol_specific": {
            "proposed_symbol": "BTCEUR",
            "independent_fold_local": True,
            "rolling_and_expanding_economics": True,
            "eligible": True,
        },
        "cross_symbol_generalization": {
            "eligible": ticket17["methodology"]["panel_candidate_eligibility"][
                "passed"
            ]
        },
    }
    _reseal_ticket17(ticket17)
    ticket17_id = ticket17["identity"]["artifact_id"]
    source_search = ticket17["methodology"]["development_search"]
    source_search_identity = development_search_binding_identity(source_search)
    assert source_search_identity is not None
    finalist = {
        "outcome": "ELIGIBLE",
        "failure_reasons": [],
        "qualification_track": "symbol_specific",
        "qualification_policy_id": "candidate-qualification-policy/v1",
        "execution_configuration_identity": configuration_id,
        "methodology": {
            "independent_oos_evidence": {
                "classification": "independent_out_of_sample_evidence",
                "eligible": True,
                "evidence_path": "ticket16_and_ticket17_rolling_primary",
                "selection_exposed": False,
                "ticket16": {"artifact_id": ticket16["identity"]["artifact_id"]},
                "ticket17": {"artifact_id": ticket17_id},
                "source_search": source_search,
            }
        },
        "upstream_evidence": {
            "ticket16_artifact_id": ticket16["identity"]["artifact_id"],
            "ticket17_artifact_id": ticket17_id,
            "execution_configuration_identity": configuration_id,
            "development_dataset_identity": "development-dataset",
            "development_search_identity": source_search_identity,
        },
    }
    selection = {
        "schema": "candidate-selection-artifact/v1",
        "qualification_track": "symbol_specific",
        "qualification_policy_id": "candidate-qualification-policy/v1",
        "status": "ELIGIBLE_FOR_TICKET_20_HANDOFF",
        "ticket20_handoff_eligible": True,
        "development_only": True,
        "holdout_exposed": False,
        "promotion_allowed": False,
        "data_window_contract": data_window,
        "trial_family_identity": family,
        "selection_profile_identity": "synthetic-selection-profile",
        "trials": [finalist],
        "recommended_candidate": finalist,
        "methodology": {
            "independent_oos_evidence": {
                "classification": "independent_out_of_sample_evidence",
                "eligible": True,
                "evidence_path": "ticket16_and_ticket17_rolling_primary",
                "selection_exposed": False,
                "ticket16_artifact_id": ticket16["identity"]["artifact_id"],
                "ticket17_artifact_id": ticket17_id,
                "source_search": source_search,
            }
        },
    }
    selection["identity"] = {
        "artifact_id": _content_identity("candidate-selection/v1:sha256", selection)
    }
    execution_identities = {
        "adaptation_policy": "synthetic-adaptation-policy",
        "grid_epoch_semantics": "synthetic-grid-epoch-semantics",
        "selection_procedure": "synthetic-selection-profile",
        "code": "synthetic-code",
        "schemas": "synthetic-schemas",
        "minute_dataset": "synthetic-minute-dataset",
        "event_dataset": "synthetic-event-dataset",
        "costs": "synthetic-costs",
        "venue_rules": "synthetic-venue-rules",
        "minute_execution": "synthetic-minute-execution",
        "event_execution": "synthetic-event-execution",
        "thresholds": "synthetic-thresholds",
        "seeds": "synthetic-seeds",
    }
    return ticket16, ticket17, selection, execution_identities


def _reseal_ticket17(artifact: dict) -> None:
    methodology = artifact["methodology"]
    methodology["identity"] = stable_identity(
        "ticket118-panel-methodology/v3",
        {key: value for key, value in methodology.items() if key != "identity"},
    )
    payload = {key: value for key, value in artifact.items() if key != "identity"}
    artifact["identity"]["artifact_id"] = stable_identity("sha256:sha256", payload)
    artifact["identity"]["report_id"] = artifact["identity"]["artifact_id"]


def _rebind_selection_to_ticket17(selection: dict, ticket17_artifact_id: str) -> None:
    finalist = selection["recommended_candidate"]
    finalist["upstream_evidence"]["ticket17_artifact_id"] = ticket17_artifact_id
    finalist["methodology"]["independent_oos_evidence"]["ticket17"][
        "artifact_id"
    ] = ticket17_artifact_id
    selection["methodology"]["independent_oos_evidence"][
        "ticket17_artifact_id"
    ] = ticket17_artifact_id
    payload = {key: value for key, value in selection.items() if key != "identity"}
    selection["identity"]["artifact_id"] = _content_identity(
        "candidate-selection/v1:sha256", payload
    )


def _set_handoff_qualification_track(
    ticket17: dict, selection: dict, qualification_track: str
) -> None:
    ticket17["qualification_track"] = qualification_track
    ticket17["methodology"]["qualification_claims"][
        "selected_track"
    ] = qualification_track
    selection["qualification_track"] = qualification_track
    selection["recommended_candidate"]["qualification_track"] = qualification_track
    selection["recommended_candidate"]["qualification_policy_id"] = (
        "candidate-qualification-policy/v1"
    )
    _reseal_ticket17(ticket17)
    _rebind_selection_to_ticket17(
        selection, ticket17["identity"]["artifact_id"]
    )


def freeze(
    candidate: str = "candidate",
    family: str = "family",
    *,
    search_request_identity: str = "synthetic-ticket17-search-request",
) -> HoldoutFreeze:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts(
        candidate, family,
        holdout_start="2030-01-01T00:00:00Z",
        holdout_end="2030-11-01T00:00:00Z",
        search_request_identity=search_request_identity,
    )
    return HoldoutFreeze.from_candidate_handoff(
        ticket16_artifact=ticket16,
        ticket17_artifact=ticket17,
        candidate_selection_artifact=selection,
        execution_identities=execution_identities,
        exposure_snapshot=synthetic_reviewed_exposure_snapshot(),
    )


def historical_freeze() -> HoldoutFreeze:
    current = freeze()
    return HoldoutFreeze._create(
        family_id=current.family_id,
        candidate_id=current.candidate_id,
        identities=current.identities,
        fill_mode=current.fill_mode,
        holdout_start=current.holdout_start.isoformat(),
        holdout_end_exclusive=current.holdout_end_exclusive.isoformat(),
        candidate_handoff_id="historical-ticket20-handoff/v1",
        _handoff_verified=True,
    )


def path(
    *,
    net_return: str = "0.05",
    max_drawdown: str = "-0.02",
    cycles: int = 12,
    active_months: int = 8,
    fingerprint: str = "a",
) -> HoldoutPathResult:
    return HoldoutPathResult.create(
        net_return=net_return,
        max_drawdown=max_drawdown,
        fills=30,
        cycles=cycles,
        active_months=active_months,
        realized_cycle_result="1.25",
        ending_inventory="0.01",
        costs="2.00",
        decisions=20,
        risk_passed=True,
        accounting_passed=True,
        data_passed=True,
        replay_fingerprint="sha256:" + fingerprint * 64,
        fill_mode="conservative",
    )


def evaluate(
    store: SQLiteHoldoutPackageStore,
    frozen: HoldoutFreeze | None = None,
    *,
    minute_runner=path,
    event_runner=path,
    resume_after_restart: bool = False,
):
    return evaluate_holdout(
        frozen or freeze(),
        store=store,
        minute_runner=minute_runner,
        event_runner=event_runner,
        resume_after_restart=resume_after_restart,
    )


def test_complete_minute_and_event_bundle_is_atomic_and_gate_owned(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    calls: list[str] = []

    bundle = evaluate(
        store,
        minute_runner=lambda: calls.append("minute") or path(),
        event_runner=lambda: calls.append("event") or path(net_return="0.045", fingerprint="b"),
    )

    assert calls == ["minute", "event"]
    assert bundle.status == "SEALED"
    assert bundle.promotion_eligible is True
    assert bundle.unresolved_gates == ()
    assert bundle.minute_result.net_return == Decimal("0.05")
    assert bundle.event_result.net_return == Decimal("0.045")
    assert bundle.bundle_id.startswith("sha256:")
    assert bundle.freeze.fill_mode == "conservative"
    assert bundle.minute_result.fill_mode == bundle.event_result.fill_mode == "conservative"


def test_path_and_fidelity_gates_fail_closed(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    bundle = evaluate(
        store,
        minute_runner=lambda: path(net_return="0.03", cycles=11),
        event_runner=lambda: path(net_return="0.05", max_drawdown="-0.04", fingerprint="b"),
    )

    assert bundle.status == "BLOCKED"
    assert bundle.promotion_eligible is False
    assert "minute.minimum_net_return" in bundle.unresolved_gates
    assert "minute.completed_cycle_activity" in bundle.unresolved_gates
    assert "fidelity.return_difference" in bundle.unresolved_gates
    assert "fidelity.max_drawdown_difference" in bundle.unresolved_gates
    with pytest.raises(ValueError, match="unresolved"):
        prepare_package(bundle, store=store, artifacts={"bundle": b"bundle"})


def test_ticket20_blocks_effective_fill_mode_that_disagrees_with_freeze(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")

    def optimistic() -> HoldoutPathResult:
        return HoldoutPathResult.create(
            net_return="0.05",
            max_drawdown="-0.02",
            fills=30,
            cycles=12,
            active_months=8,
            realized_cycle_result="1.25",
            ending_inventory="0.01",
            costs="2.00",
            decisions=20,
            risk_passed=True,
            accounting_passed=True,
            data_passed=True,
            replay_fingerprint="sha256:" + "b" * 64,
            fill_mode="optimistic",
        )

    blocked = evaluate(store, minute_runner=optimistic)
    assert blocked.status == "BLOCKED"
    assert "minute.fill_mode_matches_freeze" in blocked.unresolved_gates


def test_ticket20_freeze_rejects_optimistic_mode() -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts()
    with pytest.raises(ValueError, match="conservative"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
            fill_mode="optimistic",
        )


@pytest.mark.parametrize("mutation", ["frozen", "exposed"])
def test_ticket20_rejects_non_independent_fold_evidence(mutation: str) -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts()
    fold = ticket16["folds"][0]
    if mutation == "frozen":
        fold["selection"]["classification"] = "frozen_configuration_historical_evaluation"
    else:
        fold["selection"]["selection_exposed"] = True
    ticket16_payload = {key: value for key, value in ticket16.items() if key != "identity"}
    ticket16["identity"]["artifact_id"] = _content_identity("sha256", ticket16_payload)

    with pytest.raises(ValueError, match="not independent fold-local evidence"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


def _reseal_ticket16_and_selection(ticket16: dict, selection: dict) -> None:
    ticket16_payload = {key: value for key, value in ticket16.items() if key != "identity"}
    ticket16_id = _content_identity("sha256", ticket16_payload)
    ticket16["identity"]["artifact_id"] = ticket16_id
    ticket16["identity"]["report_id"] = _content_identity(
        "sha256", {"report": ticket16_payload}
    )
    finalist = selection["recommended_candidate"]
    finalist["upstream_evidence"]["ticket16_artifact_id"] = ticket16_id
    finalist["methodology"]["independent_oos_evidence"]["ticket16"][
        "artifact_id"
    ] = ticket16_id
    selection["methodology"]["independent_oos_evidence"][
        "ticket16_artifact_id"
    ] = ticket16_id
    selection_payload = {key: value for key, value in selection.items() if key != "identity"}
    selection["identity"]["artifact_id"] = _content_identity(
        "candidate-selection/v1:sha256", selection_payload
    )


def test_ticket20_rejects_holdout_values_read_even_with_valid_artifact_identities() -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts()
    ticket16["data_window_contract"]["locked_holdout"]["values_read"] = True
    _reseal_ticket16_and_selection(ticket16, selection)

    with pytest.raises(ValueError, match="unread"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


def test_ticket20_rejects_misclassified_ticket18_finalist_methodology() -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts()
    selection["recommended_candidate"]["methodology"]["independent_oos_evidence"][
        "classification"
    ] = "frozen_configuration_historical_evaluation"
    selection_payload = {key: value for key, value in selection.items() if key != "identity"}
    selection["identity"]["artifact_id"] = _content_identity(
        "candidate-selection/v1:sha256", selection_payload
    )

    with pytest.raises(ValueError, match="finalist methodology"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("qualification_track", None),
        ("qualification_track", "unsupported"),
        ("qualification_policy_id", None),
        ("qualification_policy_id", "candidate-qualification-policy/v2"),
    ],
)
def test_ticket20_rejects_missing_or_mismatched_finalist_qualification_identity(
    field: str, value: str | None
) -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts()
    finalist = selection["recommended_candidate"]
    if value is None:
        finalist.pop(field)
    else:
        finalist[field] = value
    payload = {key: value for key, value in selection.items() if key != "identity"}
    selection["identity"]["artifact_id"] = _content_identity(
        "candidate-selection/v1:sha256", payload
    )

    with pytest.raises(ValueError, match="finalist qualification"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


@pytest.mark.parametrize("track", ["symbol_specific", "cross_symbol_generalization"])
def test_ticket20_freeze_identity_binds_selected_qualification_track(track: str) -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts(
        holdout_start="2030-01-01T00:00:00Z",
        holdout_end="2030-11-01T00:00:00Z",
    )
    _set_handoff_qualification_track(ticket17, selection, track)

    frozen = HoldoutFreeze.from_candidate_handoff(
        ticket16_artifact=ticket16,
        ticket17_artifact=ticket17,
        candidate_selection_artifact=selection,
        execution_identities=execution_identities,
        exposure_snapshot=synthetic_reviewed_exposure_snapshot(),
    )

    assert frozen.identities["qualification_track"] == track
    assert frozen.identities["qualification_policy_id"] == "candidate-qualification-policy/v1"


def test_ticket20_symbol_specific_handoff_does_not_require_optional_panel_breadth() -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts(
        holdout_start="2030-01-01T00:00:00Z",
        holdout_end="2030-11-01T00:00:00Z",
    )
    ticket17["methodology"]["panel_candidate_eligibility"]["passed"] = False
    ticket17["methodology"]["qualification_claims"][
        "cross_symbol_generalization"
    ]["eligible"] = False
    _reseal_ticket17(ticket17)
    _rebind_selection_to_ticket17(
        selection, ticket17["identity"]["artifact_id"]
    )

    frozen = HoldoutFreeze.from_candidate_handoff(
        ticket16_artifact=ticket16,
        ticket17_artifact=ticket17,
        candidate_selection_artifact=selection,
        execution_identities=execution_identities,
        exposure_snapshot=synthetic_reviewed_exposure_snapshot(),
    )

    assert frozen.identities["qualification_track"] == "symbol_specific"


def test_ticket20_cross_symbol_handoff_requires_panel_breadth() -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts(
        holdout_start="2030-01-01T00:00:00Z",
        holdout_end="2030-11-01T00:00:00Z",
    )
    ticket17["methodology"]["panel_candidate_eligibility"]["passed"] = False
    ticket17["methodology"]["qualification_claims"][
        "cross_symbol_generalization"
    ]["eligible"] = False
    _set_handoff_qualification_track(ticket17, selection, "cross_symbol_generalization")

    with pytest.raises(ValueError, match="Ticket 17 handoff evidence is not independent"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
            exposure_snapshot=synthetic_reviewed_exposure_snapshot(),
        )


def test_ticket20_rejects_a_resealed_nonadjacent_candidate_holdout_range() -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts()
    selection["data_window_contract"] = deepcopy(selection["data_window_contract"])
    selection["data_window_contract"]["locked_holdout"]["start"] = (
        "2025-02-01T00:00:00+00:00"
    )
    selection_payload = {key: value for key, value in selection.items() if key != "identity"}
    selection["identity"]["artifact_id"] = _content_identity(
        "candidate-selection/v1:sha256", selection_payload
    )

    with pytest.raises(ValueError, match="Ticket 18 locked_holdout boundaries"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


def test_ticket20_rejects_a_misclassified_ticket17_artifact() -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts()
    nested = ticket17["panel"]["symbol_results"][0]["walk_forward"]
    nested["rolling_primary"]["folds"][0]["selection"]["selection_exposed"] = True
    nested_methodology = nested["methodology"]
    nested_methodology["identity"] = stable_identity(
        "walk-forward-methodology/v2",
        {key: value for key, value in nested_methodology.items() if key != "identity"},
    )
    nested_payload = {key: value for key, value in nested.items() if key != "identity"}
    nested["identity"]["artifact_id"] = _content_identity("sha256", nested_payload)
    summary = ticket17["methodology"]["symbol_results"][0]
    summary["walk_forward_artifact_identity"] = nested["identity"]["artifact_id"]
    panel_methodology = ticket17["methodology"]
    panel_methodology["identity"] = stable_identity(
        "ticket118-panel-methodology/v3",
        {key: value for key, value in panel_methodology.items() if key != "identity"},
    )
    payload = {key: value for key, value in ticket17.items() if key != "identity"}
    ticket17["identity"] = {
        "artifact_id": stable_identity("sha256:sha256", payload),
        "report_id": stable_identity("sha256:sha256", payload),
    }

    with pytest.raises(ValueError, match="Ticket 17 handoff evidence is not independent fold-local evidence"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


def test_ticket20_requires_ticket17_configuration_to_match_the_finalist() -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts()
    ticket17["methodology"]["evidence_binding"][
        "execution_configuration_identity"
    ] = "different-execution-configuration"
    ticket17["identity"]["execution_configuration_identity"] = (
        "different-execution-configuration"
    )
    _reseal_ticket17(ticket17)
    _rebind_selection_to_ticket17(selection, ticket17["identity"]["artifact_id"])

    with pytest.raises(ValueError, match="Ticket 17 evidence is not bound to the exact Ticket 18 finalist"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


def test_ticket20_requires_ticket17_joint_methodology_and_economic_gate() -> None:
    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts()
    ticket17["methodology"]["panel_candidate_eligibility"]["passed"] = False
    _reseal_ticket17(ticket17)

    with pytest.raises(ValueError, match="does not bind independent fold-local Ticket 16 and Ticket 17 evidence"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


def test_ticket20_pre_ticket113_freeze_cannot_start_or_resume_evaluation() -> None:
    legacy = historical_freeze()
    calls: list[str] = []
    store = SQLiteHoldoutPackageStore(Path(":memory:"))

    with pytest.raises(ValueError, match="verified candidate freeze"):
        evaluate_holdout(
            legacy,
            store=store,
            minute_runner=lambda: calls.append("minute") or path(),
            event_runner=lambda: calls.append("event") or path(fingerprint="b"),
            resume_after_restart=True,
        )

    assert calls == []
    assert store.consumed_candidate(legacy.family_id) is None
    store.close()


def test_ticket20_historical_v1_freeze_cannot_prepare_a_new_package() -> None:
    legacy = historical_freeze()
    result = HoldoutPathResult.create(
        fill_mode="conservative",
        net_return=0,
        max_drawdown=0,
        fills=0,
        cycles=0,
        active_months=0,
        realized_cycle_result=0,
        ending_inventory=0,
        costs=0,
        decisions=0,
        risk_passed=True,
        accounting_passed=True,
        data_passed=True,
        replay_fingerprint="sha256:historical-test",
    )
    bundle = HoldoutBundle(
        schema="sealed-holdout-bundle/v1",
        bundle_id="historical-bundle",
        freeze=legacy,
        minute_result=result,
        event_result=result,
        gate_matrix={"historical": True},
        unresolved_gates=(),
        status="SEALED",
        promotion_eligible=True,
    )

    with pytest.raises(ValueError, match="verified candidate freeze"):
        _prepare_package(bundle, artifacts={"bundle": b"historical"})


def test_ticket20_historical_v1_package_is_readable_but_cannot_advance(
    tmp_path: Path,
) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "historical-package.sqlite3")
    bundle = evaluate(store, freeze("historical-package"))
    prepared = prepare_package(bundle, store=store, artifacts={"bundle": b"bundle"})
    old_handoff = "ticket20-candidate-handoff/v1:sha256:" + "a" * 64
    old_freeze = "holdout-freeze/v1:sha256:" + "b" * 64
    historical = replace(
        prepared,
        candidate_handoff_id=old_handoff,
        methodology_verification_version=None,
        freeze_id=old_freeze,
    )
    manifest_hash = holdout_package_module._identity(
        "paper-candidate-package-manifest/v1",
        holdout_package_module._package_manifest(historical),
    )
    package_id = holdout_package_module._identity(
        "paper-candidate-package/v1",
        {"manifest_hash": manifest_hash, "candidate_id": historical.candidate_id},
    )
    historical = replace(
        historical,
        package_id=package_id,
        manifest_hash=manifest_hash,
        history=(
            holdout_package_module._action("PREPARE", package_id, 1, manifest_hash),
        ),
    )
    store._connection.execute(
        "INSERT INTO paper_candidate_packages(package_id, state, payload) VALUES (?, ?, ?)",
        (
            historical.package_id,
            historical.state,
            holdout_package_module._json_payload(
                holdout_package_module._package_payload(historical)
            ),
        ),
    )
    store._connection.commit()

    loaded = store.load(historical.package_id)
    assert loaded == historical
    with pytest.raises(ValueError, match="historical package methodology"):
        seal_package(loaded)

    transferred = transfer_package(
        seal_package(prepared), receipt_id="ticket113-requalification-check"
    )
    historical_transfer = replace(
        transferred,
        candidate_handoff_id=old_handoff,
        methodology_verification_version=None,
        freeze_id=old_freeze,
    )
    with pytest.raises(ValueError, match="historical package methodology"):
        admit_package(
            historical_transfer,
            verifier_id="independent-reviewer",
            observed_artifact_hashes=dict(transferred.artifact_hashes),
        )
    store.close()


def test_second_candidate_is_rejected_by_durable_family_claim(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    evaluate(
        store,
        freeze("candidate-a", search_request_identity="search-request:omitted-default-seed"),
    )
    calls: list[str] = []

    with pytest.raises(ValueError, match="already consumed"):
        evaluate(
            store,
            freeze("candidate-b", search_request_identity="search-request:explicit-default-seed"),
            minute_runner=lambda: calls.append("minute") or path(),
            event_runner=lambda: calls.append("event") or path(fingerprint="b"),
        )
    assert calls == []


def test_holdout_family_is_bound_to_source_search_not_ticket18_trial_seed() -> None:
    first = freeze(
        "candidate-a",
        family="ticket18-family-a",
        search_request_identity="search-request:omitted-default-seed",
    )
    second = freeze(
        "candidate-b",
        family="ticket18-family-b",
        search_request_identity="search-request:explicit-default-seed",
    )

    assert first.family_id == second.family_id
    assert first.family_id == "synthetic-ticket17-search-family"
    assert (
        first.identities["development_search_binding"]
        != second.identities["development_search_binding"]
    )
    assert first.candidate_id != second.candidate_id


def test_ticket113_independent_methodology_can_pass_when_economic_breadth_fails() -> None:
    artifact = _independent_ticket17_artifact()
    for row in artifact["panel"]["symbol_results"]:
        row["rolling_passed"] = False
        row["expanding_passed"] = False
    artifact["panel"]["breadth_rule"].update(
        symbols_passing=0,
        proposed_symbol_passing=False,
        passed=False,
    )
    artifact["methodology"]["panel_candidate_eligibility"].update(
        passed=False,
        eligible_symbol_count=0,
        eligible_symbols=[],
        proposed_symbol_eligible=False,
        reason="synthetic economic breadth failure",
    )
    _reseal_ticket17(artifact)

    eligible, reason = independent_fold_local_evidence(artifact)

    assert eligible is True
    assert "separate" in reason


def test_prepare_seal_transfer_and_admit_are_distinct_no_paper_actions(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    bundle = evaluate(store)
    artifacts = {"candidate": b"candidate", "bundle": b"bundle"}
    prepared = prepare_package(
        bundle, store=store, artifacts=artifacts, warnings=("reviewed locally",)
    )
    store.record(prepared)
    sealed = seal_package(prepared)
    store.record(sealed)
    transferred = transfer_package(sealed, receipt_id="transfer-1")
    store.record(transferred)
    admitted = admit_package(
        transferred,
        verifier_id="operations-1",
        observed_artifact_bytes=artifacts,
    )
    store.record(admitted)

    assert [item.action for item in admitted.history] == [
        "PREPARE",
        "SEAL",
        "TRANSFER",
        "VERIFY_ADMIT",
    ]
    assert admitted.state == "ADMITTED"
    assert admitted.unresolved_gates == ()
    assert admitted.artifact_hashes["candidate"].startswith("sha256:")
    assert admitted.paper_start_authorized is False
    assert not hasattr(admitted, "start_paper")
    assert store.load(admitted.package_id) == admitted

    with pytest.raises(ValueError, match="SEALED"):
        transfer_package(prepared, receipt_id="bad")


def test_admission_rejects_incorrect_independently_observed_hashes(tmp_path: Path) -> None:
    store = SQLiteHoldoutPackageStore(tmp_path / "holdout.sqlite3")
    bundle = evaluate(store, freeze("eligible"))
    prepared = prepare_package(bundle, store=store, artifacts={"bundle": b"bundle"})
    transferred = transfer_package(seal_package(prepared), receipt_id="transfer")

    with pytest.raises(ValueError, match="independent artifact verification"):
        admit_package(
            transferred,
            verifier_id="operations",
            observed_artifact_hashes={"bundle": "sha256:" + "0" * 64},
        )


def test_freeze_requires_exactly_ten_months_and_complete_identities() -> None:
    current_freeze = freeze()
    assert current_freeze.methodology_verification_version == (
        holdout_package_module.TICKET118_HANDOFF_VERIFICATION_VERSION
    )

    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts(
        holdout_end="2026-01-01T00:00:00Z"
    )
    with pytest.raises(ValueError, match="locked holdout must begin at the development boundary"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )

    ticket16, ticket17, selection, execution_identities = _candidate_handoff_artifacts()
    execution_identities.pop("code")
    with pytest.raises(ValueError, match="incomplete"):
        HoldoutFreeze.from_candidate_handoff(
            ticket16_artifact=ticket16,
            ticket17_artifact=ticket17,
            candidate_selection_artifact=selection,
            execution_identities=execution_identities,
        )


def test_consumption_and_package_lifecycle_survive_store_restart(tmp_path: Path) -> None:
    database = tmp_path / "holdout.sqlite3"
    frozen = freeze()
    first = SQLiteHoldoutPackageStore(database)
    bundle = evaluate(first, frozen)
    prepared = prepare_package(bundle, store=first, artifacts={"bundle": b"bundle"})
    first.record(prepared)
    sealed = seal_package(prepared)
    first.record(sealed)
    first.close()

    reopened = SQLiteHoldoutPackageStore(database)
    loaded = reopened.load(sealed.package_id)
    assert reopened.consumed_candidate(frozen.family_id) == frozen.candidate_id
    assert loaded == sealed

    calls: list[str] = []
    replayed = evaluate(
        reopened,
        frozen,
        minute_runner=lambda: calls.append("minute") or path(fingerprint="b"),
        event_runner=lambda: calls.append("event") or path(fingerprint="c"),
    )
    assert calls == []
    assert replayed.bundle_id == bundle.bundle_id

    with pytest.raises(ValueError, match="already consumed"):
        evaluate(reopened, freeze("runner-up"))
