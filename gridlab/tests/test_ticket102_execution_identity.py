from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone

import pytest

from gridlab.research.execution_identity import execution_configuration_identity
from gridlab.research.candidate_selection import select_candidates
from gridlab.research.development_holdout import split_records
from gridlab.research.panel_robustness import PANEL_SYMBOLS
from gridlab.research.panel_robustness import TICKET17_METHODOLOGY_SCHEMA
from gridlab.research.panel_robustness import REQUIRED_SECTIONS as TICKET17_REQUIRED_SECTIONS
from gridlab.research.panel_robustness import REQUIRED_HARD_GATE_MANIFEST as TICKET17_HARD_GATES
from gridlab.research.panel_robustness import required_hard_gate_manifest_for
from gridlab.research.qualification_policy import QUALIFICATION_POLICY_ID
from gridlab.research.walk_forward import (
    REQUIRED_HARD_GATE_MANIFEST as TICKET16_HARD_GATES,
    REQUIRED_SECTIONS as TICKET16_REQUIRED_SECTIONS,
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
)
from gridlab.research.methodology import stable_identity
from test_ticket20_holdout_package import (
    _independent_ticket16_methodology,
    _independent_ticket17_artifact,
    _walk_forward_window_contract,
)


SOURCE_START = datetime(2021, 7, 1, tzinfo=timezone.utc)
SYMBOL = PANEL_SYMBOLS[0]


def _spec() -> dict:
    return {
        "symbol": SYMBOL,
        "initial_cash": 250.0,
        "grid": {"levels": 8, "lower": 80.0, "upper": 120.0},
        "sizing": {"mode": "fixed_quote", "value": 20.0},
        "fees": {"maker": 0.001, "taker": 0.001},
        "data": {"interval": "1d", "records": [{"close": 100.0}]},
    }


def test_execution_identity_normalizes_implicit_fill_and_binds_decision_inputs() -> None:
    implicit = _spec()
    explicit = deepcopy(implicit)
    explicit["fill"] = {"mode": "conservative"}

    identity = execution_configuration_identity(
        implicit, development_dataset_identity="development:sha256:abc"
    )
    assert identity == execution_configuration_identity(
        explicit, development_dataset_identity="development:sha256:abc"
    )

    changed_cases = []
    changed_grid = deepcopy(implicit)
    changed_grid["grid"]["levels"] = 12
    changed_cases.append((changed_grid, "development:sha256:abc"))

    changed_fee = deepcopy(implicit)
    changed_fee["fees"]["maker"] = 0.002
    changed_cases.append((changed_fee, "development:sha256:abc"))

    changed_allocation = deepcopy(implicit)
    changed_allocation["initial_cash"] = 300.0
    changed_cases.append((changed_allocation, "development:sha256:abc"))

    changed_interval = deepcopy(implicit)
    changed_interval["data"]["interval"] = "4h"
    changed_cases.append((changed_interval, "development:sha256:abc"))
    changed_cases.append((implicit, "development:sha256:different"))

    assert all(
        identity
        != execution_configuration_identity(
            candidate, development_dataset_identity=dataset_identity
        )
        for candidate, dataset_identity in changed_cases
    )


def _monthly_records() -> list[dict[str, object]]:
    records = []
    for index in range(60):
        month = 2021 * 12 + 6 + index
        stamp = datetime(month // 12, month % 12 + 1, 1, tzinfo=timezone.utc)
        close = 100.0 + (index % 5)
        records.append(
            {
                "timestamp": stamp.isoformat(),
                "open": close,
                "high": close + 1.0,
                "low": close - 1.0,
                "close": close,
                "volume": 100.0,
            }
        )
    return records


def _set_path(target: dict, dotted: str, value: object) -> None:
    node = target
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def _contract_evidence(
    *, source: str, execution_identity: str, dataset_identity: str,
    qualification_track: str = "symbol_specific",
) -> dict:
    if source == "ticket16":
        artifact = {
            "identity": {
                "artifact_id": "fixture-walk-forward-A",
                "execution_configuration_identity": execution_identity,
                "development_dataset_identity": dataset_identity,
            },
            "execution_policy": {"fill_mode": "conservative"},
            "data_window_contract": {
                "development_only": True,
                "holdout_exposed": False,
                "development": {
                    "status": "READY",
                    "dataset_identity": dataset_identity,
                },
            },
            "summary": {"gates": {}},
            "folds": [],
            "provenance": {
                "computed": True,
                "kind": "COMPUTED",
                "computed_sections": list(TICKET16_REQUIRED_SECTIONS),
                "required_sections": list(TICKET16_REQUIRED_SECTIONS),
                "unverified_sections": [],
                "required_gate_manifest": [dict(item) for item in TICKET16_HARD_GATES],
            },
        }
        for gate in TICKET16_HARD_GATES:
            if gate["check"] == "passed":
                _set_path(
                    artifact,
                    gate["path"],
                    {"passed": True, "required": 1, "actual": 1},
                )
            elif gate["check"] == "fold_cycle_provenance":
                artifact["folds"] = [
                    {
                        "cycle_accounting": {
                            "completed_cycle_count": 1,
                            "provenance": {
                                "computed": True,
                                "source": "canonical-allocation-projection/v1",
                                "identity": f"fixture-cycle-ledger:{index}",
                            },
                            "completed_cumulative_paired_cycles": [
                                {
                                    "cycle_id": f"fixture-cycle:{index}",
                                    "paired_obligation_id": f"fixture-obligation:{index}",
                                    "provenance_available": True,
                                    "status": "FINALIZED",
                                }
                            ],
                        }
                    }
                    for index in range(ROLLING_FOLDS)
                ]
        folds, methodology = _independent_ticket16_methodology(
            SYMBOL,
            source_start=SOURCE_START,
            execution_configuration_identity=execution_identity,
            development_dataset_identity=dataset_identity,
        )
        cycle_folds = artifact["folds"]
        configuration = methodology["candidate_configuration"]["configuration"]
        configuration["grid"]["levels"] = 8
        for fold in folds:
            fold["selection"]["selected_configuration_identity"] = stable_identity(
                "fold-selected-configuration/v1",
                {"base": configuration, "params": fold["selected_params"]},
            )
            fold["cycle_accounting"] = cycle_folds[fold["fold"] - 1][
                "cycle_accounting"
            ]
        methodology["identity"] = stable_identity(
            "walk-forward-methodology/v2",
            {key: value for key, value in methodology.items() if key != "identity"},
        )
        contract = _walk_forward_window_contract(
            SYMBOL, SOURCE_START, dataset_identity, holdout_ready=True
        )
        artifact.update(
            schema="walk-forward-return-activity-evidence/v1",
            data_window_contract=contract,
            folds=folds,
            methodology=methodology,
        )
        payload = {key: value for key, value in artifact.items() if key != "identity"}
        artifact["identity"] = {
            "artifact_id": stable_identity("sha256", payload),
            "report_id": stable_identity("sha256", {"report": payload}),
            "execution_configuration_identity": execution_identity,
            "development_dataset_identity": dataset_identity,
        }
        return artifact

    panel_symbols = set(PANEL_SYMBOLS)
    panel_dataset_identities = {
        symbol: (
            dataset_identity
            if symbol == SYMBOL
            else f"fixture-development:{symbol}"
        )
        for symbol in panel_symbols
    }
    artifact = {
        "qualification_track": qualification_track,
        "qualification_policy_id": QUALIFICATION_POLICY_ID,
        "identity": {
            "artifact_id": "fixture-panel-A",
            "execution_configuration_identity": execution_identity,
            "development_dataset_identity": dataset_identity,
        },
        "execution_policy": {"fill_mode": "conservative"},
        "data_window_contracts": {
            symbol: {
                "development_only": True,
                "holdout_exposed": False,
                "development": {
                    "status": "READY",
                    "dataset_identity": panel_dataset_identities[symbol],
                    "calendar_complete": True,
                },
            }
            for symbol in panel_symbols
        },
        "provenance": {
            "computed": True,
            "kind": "COMPUTED",
            "computed_sections": list(TICKET17_REQUIRED_SECTIONS),
            "required_sections": list(TICKET17_REQUIRED_SECTIONS),
            "unverified_sections": [],
            "required_gate_manifest": list(required_hard_gate_manifest_for(qualification_track)),
            "dataset_identities": panel_dataset_identities,
        },
    }
    for gate in TICKET17_HARD_GATES:
        mode = gate["check"]
        if mode == "true":
            _set_path(artifact, gate["path"], True)
        elif mode == "named_values":
            _set_path(
                artifact,
                gate["path"],
                [
                    {gate["key"]: name, gate["field"]: gate["expected"]}
                    for name in gate["names"]
                ],
            )
        elif mode == "named_fields":
            _set_path(
                artifact,
                gate["path"],
                [
                    {gate["key"]: name, **gate["fields"]}
                    for name in gate["names"]
                ],
            )
        elif mode == "fields":
            _set_path(artifact, gate["path"], dict(gate["fields"]))
        elif mode == "children_passed":
            _set_path(
                artifact,
                gate["path"],
                {name: {"passed": True} for name in gate["names"]},
            )
        elif mode == "positive_paired_cycles":
            _set_path(
                artifact,
                gate["path"],
                {
                    "value": 5.0,
                    "flow_adjusted_return": 0.02,
                    "cycles": 1,
                    "cycle_provenance": {
                        "computed": True,
                        "source": "canonical-allocation-projection/v1",
                        "identity": "fixture-cycle-ledger:panel",
                        "count": 1,
                        "cycle_ids": ["fixture-cycle:panel"],
                        "paired_obligation_ids": ["fixture-obligation:panel"],
                        "cycle_realized_result": 5.0,
                        "matches_trade_ledger": True,
                    },
                },
            )
    canonical = _independent_ticket17_artifact(
        execution_configuration_identity=execution_identity,
        development_dataset_identity=dataset_identity,
        source_start=SOURCE_START,
    )
    artifact.update(
        schema=canonical["schema"],
        data_window_contracts=canonical["data_window_contracts"],
        panel=canonical["panel"],
        methodology=canonical["methodology"],
        concentration=canonical["concentration"],
        rolling_test_attribution=canonical["rolling_test_attribution"],
        evidence_scope=canonical["evidence_scope"],
    )
    artifact["regimes"]["coverage"] = canonical["regimes"]["coverage"]
    methodology = artifact["methodology"]
    methodology["qualification_claims"] = {
        "policy_id": QUALIFICATION_POLICY_ID,
        "selected_track": qualification_track,
        "symbol_specific": {
            "proposed_symbol": canonical["panel"]["proposed_symbol"],
            "independent_fold_local": True,
            "rolling_and_expanding_economics": True,
            "eligible": True,
        },
        "cross_symbol_generalization": {"eligible": True},
    }
    methodology["identity"] = stable_identity(
        TICKET17_METHODOLOGY_SCHEMA,
        {key: value for key, value in methodology.items() if key != "identity"},
    )
    artifact["development_search"] = canonical["development_search"]
    artifact["provenance"]["dataset_identities"] = {
        symbol: dataset_identity for symbol in PANEL_SYMBOLS
    }
    payload = {key: value for key, value in artifact.items() if key != "identity"}
    artifact["identity"] = {
        "artifact_id": stable_identity("sha256:sha256", payload),
        "report_id": stable_identity("sha256:sha256", payload),
        "execution_configuration_identity": execution_identity,
        "development_dataset_identity": dataset_identity,
    }
    return artifact


def _bound_selection(
    base: dict,
    *,
    ticket16: dict,
    ticket17: dict,
    search_space: dict[str, list[object]] | None = None,
    evaluator=None,
    qualification_track: str = "symbol_specific",
) -> dict:
    return select_candidates(
        base,
        search_space if search_space is not None else {"grid.levels": [8]},
        seed=17,
        trial_budget=2 if search_space and len(search_space.get("grid.levels", [])) > 1 else 1,
        ticket16=ticket16,
        ticket17=ticket17,
        dataset_identities=[],
        fixed_assumptions={},
        evaluator=evaluator or _complete_evaluation,
        qualification_track=qualification_track,
    )


def _complete_evaluation(_spec: dict, _trials: int) -> dict:
    return {
        "metrics": {
            "final_equity": 275.0,
            "max_drawdown": -0.05,
            "total_return": 0.1,
            "n_trades": 4,
            "deflated_sharpe": 0.99,
        },
        "paired_cycles": [],
        "paired_cycle_provenance": {
            "available": True,
            "source": "canonical-allocation-projection/v1",
            "identity": "fixture-cycle-ledger:candidate",
            "count": 0,
        },
    }


def test_passed_upstream_gates_for_one_config_cannot_qualify_a_different_trial() -> None:
    """Contract-only evidence fixture; the route tests cover real reduced-scale executions."""
    records = _monthly_records()
    contract = split_records(
        records,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        symbol=SYMBOL,
        interval="1mo",
    ).contract
    base = {
        **_spec(),
        "data": {"kind": "dataframe", "interval": "1mo", "records": records},
    }
    development_id = contract["development"]["dataset_identity"]
    candidate_a = deepcopy(base)
    candidate_a["grid"]["levels"] = 8
    identity_a = execution_configuration_identity(
        candidate_a, development_dataset_identity=development_id
    )

    # Both artifacts report passing facts, but they are bound to configuration A.
    ticket16 = _contract_evidence(
        source="ticket16",
        execution_identity=identity_a,
        dataset_identity=development_id,
    )
    ticket17 = _contract_evidence(
        source="ticket17",
        execution_identity=identity_a,
        dataset_identity=development_id,
    )
    artifact = select_candidates(
        base,
        {"grid.levels": [8, 24]},
        seed=1,
        trial_budget=2,
        ticket16=ticket16,
        ticket17=ticket17,
        dataset_identities=[development_id],
        fixed_assumptions={},
        evaluator=_complete_evaluation,
    )

    outcomes = {trial["parameters"]["grid.levels"]: trial["outcome"] for trial in artifact["trials"]}
    assert outcomes == {8: "ELIGIBLE", 24: "GATE_FAILED"}, {
        trial["parameters"]["grid.levels"]: trial["failure_reasons"]
        for trial in artifact["trials"]
    }


def test_identity_keyed_evidence_can_qualify_only_its_exact_configurations() -> None:
    """Contract-only evidence fixtures; no economic result is claimed by this test."""
    records = _monthly_records()
    contract = split_records(
        records,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        symbol=SYMBOL,
        interval="1mo",
    ).contract
    base = {
        **_spec(),
        "data": {"kind": "dataframe", "interval": "1mo", "records": records},
    }
    dataset_identity = contract["development"]["dataset_identity"]
    ticket16_by_identity = {}
    ticket17_by_identity = {}
    for level in (8, 24):
        candidate = deepcopy(base)
        candidate["grid"]["levels"] = level
        execution_identity = execution_configuration_identity(
            candidate, development_dataset_identity=dataset_identity
        )
        ticket16_by_identity[execution_identity] = _contract_evidence(
            source="ticket16",
            execution_identity=execution_identity,
            dataset_identity=dataset_identity,
        )
        ticket17_by_identity[execution_identity] = _contract_evidence(
            source="ticket17",
            execution_identity=execution_identity,
            dataset_identity=dataset_identity,
        )

    selection = select_candidates(
        base,
        {"grid.levels": [8, 24]},
        seed=17,
        trial_budget=2,
        ticket16={"by_execution_configuration_identity": ticket16_by_identity},
        ticket17={"by_execution_configuration_identity": ticket17_by_identity},
        dataset_identities=[dataset_identity],
        fixed_assumptions={},
        evaluator=_complete_evaluation,
    )

    assert [item["outcome"] for item in selection["trials"]] == ["ELIGIBLE", "ELIGIBLE"]
    assert len(
        {
            item["execution_configuration_identity"]
            for item in selection["trials"]
        }
    ) == 2


def _break_manifest_gate(artifact: dict, descriptor: dict) -> None:
    value = artifact
    parts = descriptor["path"].split(".")
    for part in parts[:-1]:
        value = value[part]
    leaf = parts[-1]
    mode = descriptor["check"]
    if mode == "passed":
        value[leaf]["passed"] = False
    elif mode == "true":
        value[leaf] = False
    elif mode == "named_values":
        value[leaf][0][descriptor["field"]] = False
    elif mode == "named_fields":
        field, expected = next(iter(descriptor["fields"].items()))
        value[leaf][0][field] = not expected
    elif mode == "fields":
        field, expected = next(iter(descriptor["fields"].items()))
        value[leaf][field] = not expected
    elif mode == "children_passed":
        value[leaf][descriptor["names"][0]]["passed"] = False
    elif mode == "positive_paired_cycles":
        value[leaf]["value"] = -1.0
    elif mode == "computed_provenance":
        value[leaf]["computed"] = False
    elif mode == "qualification_policy_identity":
        artifact["qualification_policy_id"] = "stale-policy"
    elif mode == "selected_qualification_claim":
        value[leaf][artifact["qualification_track"]]["eligible"] = False
    elif mode == "positive_regime_cell_concentration":
        value[leaf]["passed"] = False
    elif mode == "independent_fold_local":
        value[leaf]["eligible"] = False
        methodology = artifact["methodology"]
        methodology["qualification_claims"]["symbol_specific"][
            "independent_fold_local"
        ] = False
        methodology["identity"] = stable_identity(
            TICKET17_METHODOLOGY_SCHEMA,
            {key: item for key, item in methodology.items() if key != "identity"},
        )
        payload = {key: item for key, item in artifact.items() if key != "identity"}
        artifact["identity"]["artifact_id"] = stable_identity(
            "sha256:sha256", payload
        )
        artifact["identity"]["report_id"] = artifact["identity"]["artifact_id"]
    else:
        raise AssertionError(f"unhandled test manifest mode {mode}")


@pytest.mark.parametrize(
    "descriptor",
    TICKET17_HARD_GATES,
    ids=[item["name"] for item in TICKET17_HARD_GATES],
)
def test_every_producer_declared_ticket17_hard_gate_blocks_when_it_fails(
    descriptor: dict,
) -> None:
    """Each negative control mutates one contract fixture gate and nothing else."""
    qualification_track = descriptor.get("claim_scope", "symbol_specific")
    records = _monthly_records()
    contract = split_records(
        records,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        symbol=SYMBOL,
        interval="1mo",
    ).contract
    dataset_identity = contract["development"]["dataset_identity"]
    base = {
        **_spec(),
        "data": {"kind": "dataframe", "interval": "1mo", "records": records},
    }
    identity = execution_configuration_identity(
        base, development_dataset_identity=dataset_identity
    )
    ticket16 = _contract_evidence(
        source="ticket16",
        execution_identity=identity,
        dataset_identity=dataset_identity,
    )
    ticket17 = _contract_evidence(
        source="ticket17",
        execution_identity=identity,
        dataset_identity=dataset_identity,
        qualification_track=qualification_track,
    )
    _break_manifest_gate(ticket17, descriptor)

    selection = _bound_selection(
        base, ticket16=ticket16, ticket17=ticket17,
        qualification_track=qualification_track,
    )
    trial = selection["trials"][0]
    gate_name = f"ticket17_{descriptor['name']}"
    gate = next(item for item in trial["gates"] if item["name"] == gate_name)
    assert gate["passed"] is False
    assert trial["outcome"] == "GATE_FAILED"


def _single_bound_artifacts() -> tuple[dict, str, str, dict, dict]:
    records = _monthly_records()
    contract = split_records(
        records,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        symbol=SYMBOL,
        interval="1mo",
    ).contract
    dataset_identity = contract["development"]["dataset_identity"]
    base = {
        **_spec(),
        "data": {"kind": "dataframe", "interval": "1mo", "records": records},
    }
    execution_identity = execution_configuration_identity(
        base, development_dataset_identity=dataset_identity
    )
    return (
        base,
        dataset_identity,
        execution_identity,
        _contract_evidence(
            source="ticket16",
            execution_identity=execution_identity,
            dataset_identity=dataset_identity,
        ),
        _contract_evidence(
            source="ticket17",
            execution_identity=execution_identity,
            dataset_identity=dataset_identity,
        ),
    )


def test_missing_or_mismatched_development_identity_is_explicitly_rejected() -> None:
    base, dataset_identity, _execution_identity, ticket16, ticket17 = _single_bound_artifacts()
    ticket16["identity"]["development_dataset_identity"] = "development:stale"
    ticket17["identity"]["development_dataset_identity"] = "development:stale"
    ticket16["data_window_contract"]["development"]["dataset_identity"] = "development:stale"

    selection = _bound_selection(base, ticket16=ticket16, ticket17=ticket17)
    trial = selection["trials"][0]

    assert trial["outcome"] == "GATE_FAILED"
    assert "ticket16_development_dataset_identity" in trial["failure_reasons"]
    assert "ticket16_identity_development_dataset" in trial["failure_reasons"]
    assert "ticket17_identity_development_dataset" in trial["failure_reasons"]
    assert trial["development_dataset_identity"] == dataset_identity


def test_missing_or_mismatched_ticket17_panel_dataset_identity_fails_closed() -> None:
    base, _dataset_identity, _execution_identity, ticket16, ticket17 = _single_bound_artifacts()
    ticket17["provenance"]["dataset_identities"]["BTCEUR"] = "development:stale"

    selection = _bound_selection(base, ticket16=ticket16, ticket17=ticket17)
    trial = selection["trials"][0]

    assert trial["outcome"] == "GATE_FAILED"
    assert "ticket17_panel_development_dataset_identities" in trial["failure_reasons"]


def test_fixture_backed_and_stale_gate_manifests_fail_closed() -> None:
    base, _dataset_identity, _execution_identity, ticket16, ticket17 = _single_bound_artifacts()
    ticket17["provenance"]["kind"] = "FIXTURE"
    ticket17["provenance"]["fixture_backed"] = True
    ticket17["provenance"]["required_gate_manifest"].pop()

    selection = _bound_selection(base, ticket16=ticket16, ticket17=ticket17)
    reasons = selection["trials"][0]["failure_reasons"]

    assert "ticket17_gate_manifest" in reasons
    assert "ticket17_computed_provenance" in reasons
    assert selection["trials"][0]["outcome"] == "GATE_FAILED"


def test_null_upstream_identity_fails_closed_without_crashing_selection() -> None:
    base, _dataset_identity, _execution_identity, _ticket16, _ticket17 = _single_bound_artifacts()

    selection = _bound_selection(
        base,
        ticket16={"identity": None},
        ticket17={"identity": None},
    )

    trial = selection["trials"][0]
    assert trial["outcome"] == "GATE_FAILED"
    assert "ticket16_execution_identity" in trial["failure_reasons"]
    assert "ticket17_execution_identity" in trial["failure_reasons"]
    assert selection["upstream"] == {
        "ticket16_artifact_id": None,
        "ticket17_artifact_id": None,
    }


@pytest.mark.parametrize(
    ("missing", "gate_name"),
    [
        ("final_equity", "candidate_final_equity"),
        ("max_drawdown", "candidate_drawdown"),
        ("total_return", "candidate_total_return"),
        ("n_trades", "candidate_trade_count"),
        ("deflated_sharpe", "dsr_credibility"),
        ("paired_cycle_provenance", "candidate_cycle_provenance"),
    ],
)
def test_missing_candidate_numeric_or_cycle_evidence_fails_without_crashing(
    missing: str, gate_name: str
) -> None:
    base, _dataset_identity, _execution_identity, ticket16, ticket17 = _single_bound_artifacts()

    def incomplete(_spec: dict, _n: int) -> dict:
        result = _complete_evaluation(_spec, _n)
        if missing == "paired_cycle_provenance":
            result.pop("paired_cycle_provenance")
        else:
            result["metrics"].pop(missing)
        return result

    selection = _bound_selection(
        base,
        ticket16=ticket16,
        ticket17=ticket17,
        evaluator=incomplete,
    )
    trial = selection["trials"][0]
    assert trial["outcome"] == "GATE_FAILED"
    assert gate_name in trial["failure_reasons"]


def test_missing_ticket17_calendar_and_cycle_provenance_values_fail_closed() -> None:
    base, _dataset_identity, _execution_identity, ticket16, ticket17 = _single_bound_artifacts()
    ticket17["regimes"].pop("calendar_coverage_complete")
    ticket17["economics"]["positive_realized_paired_cycle_evidence"].pop(
        "cycle_provenance"
    )

    selection = _bound_selection(base, ticket16=ticket16, ticket17=ticket17)
    reasons = selection["trials"][0]["failure_reasons"]

    assert "ticket17_calendar_coverage_complete" in reasons
    assert "ticket17_realized_paired_cycle_evidence" in reasons
    assert selection["trials"][0]["outcome"] == "GATE_FAILED"
