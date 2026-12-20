"""Ticket 59 exact candidate binding and non-compensating evidence composition."""

from __future__ import annotations

import copy
import warnings
from datetime import datetime, timezone
from pathlib import Path
from importlib import import_module
from typing import Any

import pytest
from fastapi.testclient import TestClient

import backend.app as app_module
from backend.app import app, studio_production_panel_repository
from backend.studio_runs import SqliteStudioRunStore, studio_run_store
from test_ticket57_results_workspace import _completed_trial, _project, _search_job
from backend.gridlab_runs import build_gridlab_run_job_identity, build_gridlab_studio_configuration
from backend.panel_robustness_jobs import identity_for, resolve_panel_robustness_request
from backend.research_candidate_binding import (
    CandidateBindingError,
    EngineIdentityMismatchError,
    EngineParityError,
    LosslessConversionError,
    UnmappedFieldError,
    assert_engine_parity,
    _fold_selection_contract,
    bind_candidate_panel_job,
    effective_spec_to_backtest_request,
)
from backend.research_candidate_evidence import compose_candidate_evidence, evaluate_gate_matrix
from backend.research_results import build_search_trial_result
from backend.schemas import (
    BacktestRequest,
    GridLabRunRequest,
    GridLabRunSubmissionSpec,
    PanelRobustnessCandidateBinding,
    PanelRobustnessJob,
    PanelRobustnessJobIdentity,
    PanelRobustnessJobRequest,
    ResearchBuildProvenance,
    ResearchCandidateConcentrationEvidence,
    ResearchConfigurationPreviewRequest,
    ResearchDataSelection,
    ResearchSearchDomain,
    ResearchStaticFeasibility,
)
from backend.research_configurations import build_review
from gridlab.research.panel_robustness import (
    PANEL_SYMBOLS,
    QUALIFICATION_POLICY_ID,
    REQUIRED_HARD_GATE_MANIFEST,
    REQUIRED_SECTIONS,
    required_hard_gate_manifest_for,
)
from gridlab.research.development_holdout import (
    CONTRACT_SCHEMA,
    DERIVATION_POLICY,
    HOLDOUT_MONTHS,
    ROLLING_FOLDS,
    TEST_MONTHS,
    TRAIN_MONTHS,
    add_months,
    split_records,
)
from gridlab.research.methodology import (
    fold_selection_decision_identity,
    independent_fold_local_evidence,
    _valid_rolling_folds,
    stable_identity,
)

warnings.filterwarnings("ignore", message="Field name")

panel_robustness_module = import_module("gridlab.research.panel_robustness")
walk_forward_module = import_module("gridlab.research.walk_forward")

UTC = timezone.utc
SELECTION_START = datetime(2025, 1, 1, tzinfo=UTC)
SELECTION_END = datetime(2026, 6, 1, tzinfo=UTC)


def _effective(values: dict[str, Any] | None = None) -> dict[str, Any]:
    review = build_review(
        ResearchConfigurationPreviewRequest(values=values or {}),
        project_id="project-59",
        selection=None,
    )
    assert review.valid, review.errors
    return review.effective


def _trial_request(values: dict[str, Any] | None = None) -> GridLabRunRequest:
    return GridLabRunRequest(
        dataset_identity="d" * 64,
        range_identity="r" * 64,
        spec=GridLabRunSubmissionSpec.model_validate(_effective(values)),
    )


def _selection() -> ResearchDataSelection:
    return ResearchDataSelection(
        selection_id="selection-59",
        project_id="project-59",
        project_revision=3,
        archive_id="archive-59",
        dataset_id="dataset-btceur",
        dataset_identity="d" * 64,
        symbol="BTCEUR",
        base_asset="BTC",
        quote_asset="EUR",
        interval="1m",
        role="strict_replay",
        requested_start=SELECTION_START,
        requested_end=SELECTION_END,
        range_identity="r" * 64,
        partition_identities=[],
        analysis_readiness="ready",
        strict_replay_readiness="ready",
        blocking_reasons=[],
        findings=[],
        created_at=SELECTION_START,
    )


def _archive(*, end: datetime = datetime(2030, 1, 1, tzinfo=UTC)) -> dict[str, Any]:
    ranges = [{"start": "2018-01-01T00:00:00+00:00", "end": end.isoformat()}]
    datasets = []
    for symbol in PANEL_SYMBOLS:
        datasets.append(
            {
                "dataset_id": f"dataset-{symbol.lower()}",
                "symbol": symbol,
                "base_asset": symbol[:-3],
                "quote_asset": "EUR",
                "symbol_metadata": {
                    "base_asset": symbol[:-3],
                    "quote_asset": "EUR",
                    "asset_identity_status": "admitted",
                },
                "analysis_ranges": ranges,
                "verified_ranges": ranges,
                "partitions": [
                    {
                        "active": True,
                        "coverage_start": ranges[0]["start"],
                        "coverage_end": ranges[0]["end"],
                        "partition_id": f"{symbol}-partition",
                    }
                ],
            }
        )
    return {"datasets": datasets}


def _computed_comparison_trial(ordinal: int, net_return: float):
    trial = _completed_trial(ordinal)
    result = copy.deepcopy(trial.result)
    result["schema_version"] = "gridlab-run-evidence/v59"
    result["engine"]["metrics"]["total_return"] = net_return
    result["provenance"] = {
        "computed": True,
        "required_sections": ["engine", "paired_cycles"],
        "unverified_sections": [],
        "source_revision": "revision-59",
        "source_status": "clean",
        "source_tree_identity": "tree-59",
        "dependency_lock_identity": "lock-59",
        "evidence_schema_identity": "gridlab-run-evidence/v59",
        "execution_identity": "execution-59",
        "portable_reuse": True,
    }
    return trial.model_copy(update={"result": result})


def _bind(
    *,
    values: dict[str, Any] | None = None,
    engine_identity: str | None = None,
    selection: ResearchDataSelection | None = None,
    archive: dict[str, Any] | None = None,
    ordinal: int = 0,
    project_id: str = "project-59",
    job_id: str = "search-59",
    result_id: str | None = None,
    search_job_override=None,
    selected_trial=None,
):
    configuration = build_gridlab_studio_configuration()
    trial_request = _trial_request(values)
    selection = selection or _selection()
    expected_engine = build_gridlab_run_job_identity(
        trial_request, configuration, symbol=selection.symbol,
        base_asset=selection.base_asset, quote_asset=selection.quote_asset,
    ).configuration
    search_job = search_job_override
    if search_job is None:
        broad_trials = [
            _completed_trial(index).model_copy(
                update={
                    "parameters": {"grid.levels": 12 + index},
                    "configuration_identity": f"candidate-{index}",
                    "stage": "BROAD_EXPLORATION",
                    "static_feasibility": ResearchStaticFeasibility(
                        checked=True, feasible=True
                    ),
                }
            )
            for index in range(2)
        ]
        search_job = _search_job(
            project_id,
            job_id=job_id,
            trials=broad_trials,
        )
        preview = search_job.preview.model_copy(
            update={
                "dataset_identity": selection.dataset_identity,
                "range_identity": selection.range_identity,
                "normalized_domains": [
                    ResearchSearchDomain(path="grid.levels", values=[12, 13])
                ],
                "search_parameters": {"grid.levels": [12, 13]},
                "stage_budgets": {"broad_exploration": 2},
                "generated_trial_count": 2,
                "evaluated_trial_budget": 2,
            }
        )
        identity = search_job.identity.model_copy(
            update={
                "dataset": selection.dataset_identity,
                "range": selection.range_identity,
            }
        )
        search_job = search_job.model_copy(
            update={"preview": preview, "identity": identity}
        )
    return bind_candidate_panel_job(
        project_id=project_id,
        job_id=job_id,
        candidate_ordinal=ordinal,
        result_id=result_id or f"result-{ordinal}",
        trial_configuration_identity=f"candidate-{ordinal}",
        trial_engine_configuration_identity=engine_identity or expected_engine,
        trial_request=trial_request,
        configuration_defaults=configuration,
        selection=selection,
        archive=archive or _archive(),
        search_job=search_job,
        selected_trial=selected_trial,
    )


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"grid.levels": 14, "sizing.value": 35.0},
    ],
    ids=["default-regime-aware", "edited-regime-aware"],
)
def test_real_regime_aware_configuration_converts_with_engine_parity(
    values: dict[str, Any],
) -> None:
    effective = _effective(values)
    effective["symbol"] = "BTCEUR"
    request = effective_spec_to_backtest_request(effective)
    assert_engine_parity(effective, request)


def test_fixed_mode_configuration_also_converts_with_engine_parity() -> None:
    effective = _effective()
    effective["symbol"] = "BTCEUR"
    effective["grid"] = {
        key: value for key, value in effective["grid"].items() if key != "regime"
    }
    effective["grid"]["adaptation_mode"] = "fixed"
    effective["grid"]["adaptive"] = False
    request = effective_spec_to_backtest_request(effective)
    assert_engine_parity(effective, request)


def test_asset_identity_fields_convert_with_engine_parity() -> None:
    effective = _effective()
    effective.update(symbol="BTCEUR", base_asset="BTC", quote_asset="EUR")
    request = effective_spec_to_backtest_request(effective)
    assert request.base_asset == "BTC"
    assert request.quote_asset == "EUR"
    assert_engine_parity(effective, request)


def test_unmapped_nested_field_is_rejected_rather_than_silently_ignored() -> None:
    effective = _effective()
    effective["symbol"] = "BTCEUR"
    effective["grid"]["unmapped_knob"] = 3
    with pytest.raises(UnmappedFieldError, match="grid.unmapped_knob"):
        effective_spec_to_backtest_request(effective)


def test_unmapped_top_level_field_is_rejected() -> None:
    effective = _effective()
    effective["symbol"] = "BTCEUR"
    effective["not_a_gridlab_block"] = {"x": 1}
    with pytest.raises(UnmappedFieldError, match="not_a_gridlab_block"):
        effective_spec_to_backtest_request(effective)


def test_value_that_would_change_on_conversion_is_rejected() -> None:
    effective = _effective()
    effective["symbol"] = "BTCEUR"
    effective["initial_cash"] = "250"
    with pytest.raises(LosslessConversionError, match="initial_cash"):
        effective_spec_to_backtest_request(effective)


def test_engine_parity_rejects_a_materially_different_specification() -> None:
    effective = _effective()
    effective["symbol"] = "BTCEUR"
    request = effective_spec_to_backtest_request(effective)
    changed = copy.deepcopy(effective)
    changed["grid"]["levels"] = int(changed["grid"]["levels"]) + 1
    with pytest.raises(EngineParityError):
        assert_engine_parity(changed, request)


def test_binding_is_exact_and_materially_different_candidates_are_not_conflated() -> None:
    first = _bind(values={"grid.levels": 12}, ordinal=0)
    repeat = _bind(values={"grid.levels": 12}, ordinal=0)
    other = _bind(values={"grid.levels": 13}, ordinal=1)

    assert first.identity.cache_key == repeat.identity.cache_key
    assert first.binding.engine_configuration_identity != other.binding.engine_configuration_identity
    assert first.identity.cache_key != other.identity.cache_key
    assert first.identity.configuration != other.identity.configuration
    assert first.binding.dataset_identity == "d" * 64
    assert first.binding.range_identity == "r" * 64
    fold_selection = first.binding.fold_selection
    assert fold_selection is not None
    assert fold_selection.search_family_identity
    assert fold_selection.search_request_identity
    assert fold_selection.search_dataset_identity == "d" * 64
    assert fold_selection.search_range_identity == "r" * 64
    assert fold_selection.parameter_space == {"grid.levels": [12, 13]}
    assert fold_selection.candidate_configurations == [
        {"grid.levels": 12},
        {"grid.levels": 13},
    ]
    assert fold_selection.candidate_pool_result_independent is True


def test_binding_changes_request_identity_only_when_present() -> None:
    bound = _bind(values={"grid.levels": 12})
    archive = _archive()
    resolved = resolve_panel_robustness_request(
        PanelRobustnessJobRequest(
            base=bound.request.base,
            dataset_id=_selection().dataset_id,
            start=SELECTION_START,
            end=SELECTION_END,
        ),
        archive,
        candidate_calendar=True,
    )
    unbound = identity_for(resolved)
    with_binding = identity_for(resolved, bound.binding)
    assert unbound.cache_key != with_binding.cache_key
    assert with_binding.cache_key == bound.identity.cache_key


def test_candidate_calendar_uses_latest_complete_archive_window_and_preserves_search_range() -> None:
    selection = _selection().model_copy(
        update={
            "requested_start": datetime(2025, 6, 1, tzinfo=UTC),
            "requested_end": datetime(2025, 7, 1, tzinfo=UTC),
        }
    )
    archive = _archive(end=datetime(2026, 7, 1, tzinfo=UTC))

    bound = _bind(selection=selection, archive=archive)
    calendar = bound.calendar_readiness

    assert calendar.status == "ready"
    assert calendar.calendar_start == datetime(2022, 11, 1, tzinfo=UTC)
    assert calendar.calendar_end_exclusive == datetime(2026, 7, 1, tzinfo=UTC)
    assert calendar.development_end_exclusive == datetime(2025, 9, 1, tzinfo=UTC)
    assert calendar.development_months == 34
    assert calendar.locked_holdout_months == 10
    assert calendar.training_months == 22
    assert calendar.rolling_test_folds == 4
    assert calendar.test_months == 3
    assert calendar.search_range_in_development is True
    assert calendar.eligible_symbols == list(PANEL_SYMBOLS)
    assert calendar.required_panel_members == 4
    assert calendar.locked_holdout_status == "NOT_EVALUATED"
    assert calendar.holdout_values_exposed is False
    assert bound.binding.calendar_identity == calendar.calendar_identity

    shifted = _bind(
        selection=selection,
        archive=_archive(end=datetime(2027, 7, 1, tzinfo=UTC)),
    )
    assert shifted.binding.calendar_identity != bound.binding.calendar_identity
    assert shifted.identity.cache_key != bound.identity.cache_key
    assert shifted.binding.range_identity == bound.binding.range_identity


def test_binding_refuses_an_engine_identity_that_does_not_match_the_trial() -> None:
    with pytest.raises(EngineIdentityMismatchError):
        _bind(values={"grid.levels": 12}, engine_identity="gridlab-effective/v1:sha256:" + "0" * 64)


def test_binding_refuses_a_trial_not_bound_to_the_current_range() -> None:
    selection = _selection().model_copy(update={"range_identity": "s" * 64})
    with pytest.raises(CandidateBindingError, match="current data selection"):
        _bind(selection=selection)


def test_candidate_readiness_reports_insufficient_coverage_without_binding_fake_data() -> None:
    short_archive = _archive(end=datetime(2021, 8, 1, tzinfo=UTC))
    bound = _bind(archive=short_archive)

    assert bound.calendar_readiness.status == "blocked"
    assert bound.calendar_readiness.eligible_symbols == []
    assert "4 are required" in bound.calendar_readiness.reason


def test_candidate_calendar_requires_four_canonical_symbols_for_external_proposal() -> None:
    archive = _archive(end=datetime(2026, 7, 1, tzinfo=UTC))
    archive["datasets"] = [
        dataset
        for dataset in archive["datasets"]
        if dataset["symbol"] in PANEL_SYMBOLS[:3]
    ]
    external = copy.deepcopy(archive["datasets"][0])
    external["dataset_id"] = "dataset-dogeeur"
    external["symbol"] = "DOGEEUR"
    external["base_asset"] = "DOGE"
    external["symbol_metadata"]["base_asset"] = "DOGE"
    external["partitions"][0]["partition_id"] = "DOGEEUR-partition"
    archive["datasets"].append(external)
    selection = _selection().model_copy(
        update={
            "dataset_id": "dataset-dogeeur",
            "symbol": "DOGEEUR",
            "base_asset": "DOGE",
            "requested_start": datetime(2025, 6, 1, tzinfo=UTC),
            "requested_end": datetime(2025, 7, 1, tzinfo=UTC),
        }
    )

    bound = _bind(selection=selection, archive=archive)

    assert bound.calendar_readiness.status == "blocked"
    assert bound.calendar_readiness.eligible_symbols == list(PANEL_SYMBOLS[:3])
    assert any(
        item.symbol == "DOGEEUR" and item.status == "covered"
        for item in bound.calendar_readiness.symbols
    )
    assert "only 3 of 5 canonical panel symbols" in bound.calendar_readiness.reason


def test_candidate_calendar_prefers_a_valid_proposal_window_over_broader_unbound_window() -> None:
    archive = _archive(end=datetime(2026, 8, 1, tzinfo=UTC))
    ada = next(dataset for dataset in archive["datasets"] if dataset["symbol"] == "ADAEUR")
    ada["analysis_ranges"] = [
        {"start": "2022-12-01T00:00:00+00:00", "end": "2026-08-01T00:00:00+00:00"}
    ]
    external = copy.deepcopy(archive["datasets"][0])
    external["dataset_id"] = "dataset-dogeeur"
    external["symbol"] = "DOGEEUR"
    external["base_asset"] = "DOGE"
    external["symbol_metadata"]["base_asset"] = "DOGE"
    external["analysis_ranges"] = [
        {"start": "2021-07-01T00:00:00+00:00", "end": "2026-07-01T00:00:00+00:00"}
    ]
    external["partitions"] = [
        {
            "active": True,
            "coverage_start": "2021-07-01T00:00:00+00:00",
            "coverage_end": "2026-07-01T00:00:00+00:00",
            "partition_id": "DOGEEUR-partition",
        }
    ]
    archive["datasets"].append(external)
    selection = _selection().model_copy(
        update={
            "dataset_id": "dataset-dogeeur",
            "symbol": "DOGEEUR",
            "base_asset": "DOGE",
            "requested_start": datetime(2025, 6, 1, tzinfo=UTC),
            "requested_end": datetime(2025, 7, 1, tzinfo=UTC),
        }
    )

    bound = _bind(selection=selection, archive=archive)

    assert bound.calendar_readiness.status == "ready"
    assert bound.calendar_readiness.calendar_start == datetime(2022, 11, 1, tzinfo=UTC)
    assert bound.calendar_readiness.calendar_end_exclusive == datetime(2026, 7, 1, tzinfo=UTC)
    assert len(bound.calendar_readiness.eligible_symbols) == 4
    assert "ADAEUR" not in bound.calendar_readiness.eligible_symbols
    assert bound.calendar_readiness.proposed_symbol == "DOGEEUR"


def test_candidate_calendar_never_substitutes_strict_ranges_for_analysis_ranges() -> None:
    archive = _archive(end=datetime(2026, 7, 1, tzinfo=UTC))
    for dataset in archive["datasets"]:
        dataset["analysis_ranges"] = []

    with pytest.raises(ValueError, match="strict replay ranges are not substituted"):
        _bind(archive=archive)


def test_blocked_candidate_calendar_stops_before_production_snapshot() -> None:
    short_archive = _archive(end=datetime(2021, 9, 1, tzinfo=UTC))
    for dataset in short_archive["datasets"]:
        dataset["analysis_ranges"] = [
            {"start": "2018-02-01T00:00:00+00:00", "end": "2021-09-01T00:00:00+00:00"}
        ]
    blocked = _bind(archive=short_archive)
    resolved = resolve_panel_robustness_request(
        blocked.request,
        short_archive,
        candidate_calendar=True,
    )

    class SnapshotMustNotRun:
        def create_analysis_snapshot(self, *_args: Any) -> dict[str, Any]:
            pytest.fail("metadata-blocked coverage attempted a production snapshot")

    from backend.panel_robustness_jobs import build_panel_robustness_base

    with pytest.raises(ValueError, match="4 are required"):
        build_panel_robustness_base(resolved, SnapshotMustNotRun())


def test_binding_refuses_archive_symbol_that_differs_from_the_bound_selection() -> None:
    archive = _archive()
    for dataset in archive["datasets"]:
        if dataset["symbol"] == "BTCEUR":
            dataset["symbol"] = "ETHEUR"
    with pytest.raises(CandidateBindingError):
        _bind(archive=archive)


def test_candidate_binding_uses_bound_search_domains_when_operator_status_omits_trial_rows() -> None:
    base = _search_job(
        "project-59",
        job_id="search-operator-projection",
        trials=[
            _completed_trial(0).model_copy(
                update={
                    "parameters": {"grid.levels": 12},
                    "configuration_identity": "candidate-0",
                    "static_feasibility": None,
                }
            )
        ],
    )
    selection = _selection()
    preview = base.preview.model_copy(
        update={
            "dataset_identity": selection.dataset_identity,
            "range_identity": selection.range_identity,
            "execution_mode": "parameter_search",
            "normalized_domains": [
                ResearchSearchDomain(path="grid.levels", values=[12, 13])
            ],
        }
    )
    identity = base.identity.model_copy(
        update={"dataset": selection.dataset_identity, "range": selection.range_identity}
    )
    backend_job = base.model_copy(update={"preview": preview, "identity": identity})
    operator_projection = backend_job.model_copy(update={"trials": []})
    selected_trial = backend_job.trials[0].model_copy(update={"static_feasibility": None})

    bound = _bind(
        search_job_override=operator_projection,
        selected_trial=selected_trial,
    )

    contract = bound.binding.fold_selection
    assert contract.candidate_pool_result_independent is True
    assert contract.candidate_pool_source == "normalized_search_parameter_space/v1"
    assert contract.candidate_configurations == [
        {"grid.levels": 12},
        {"grid.levels": 13},
    ]


def test_search_bound_ticket17_request_reaches_real_fold_local_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bound = _bind()
    fold_selection = bound.binding.fold_selection.model_dump(mode="json")
    assert fold_selection["candidate_pool_source"] == "normalized_search_parameter_space/v1"
    assert fold_selection["parameter_space"] == {"grid.levels": [12, 13]}

    start = datetime(2023, 4, 1, tzinfo=UTC)
    records = []
    for index in range(TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS):
        month_index = start.year * 12 + start.month - 1 + index
        timestamp = datetime(
            month_index // 12,
            month_index % 12 + 1,
            1,
            tzinfo=UTC,
        )
        price = 100.0 + index % 4
        records.append(
            {
                "timestamp": timestamp.isoformat(),
                "open": price,
                "high": price + 1.0,
                "low": price - 1.0,
                "close": price,
                "volume": 10.0,
            }
        )
    base = {
        "symbol": _selection().symbol,
        "base_asset": _selection().base_asset,
        "quote_asset": _selection().quote_asset,
        "initial_cash": 250.0,
        "grid": {
            "levels": 12,
            "lower": 85.0,
            "upper": 115.0,
            "direction": "neutral",
        },
        "sizing": {"mode": "fixed_quote", "value": 50.0},
        "data": {
            "kind": "dataframe",
            "start": start.isoformat(),
            "end_exclusive": add_months(start, TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS).isoformat(),
            "interval": "1mo",
            "dataset_identity": "synthetic-development-source:ticket113",
            "records": records,
        },
    }
    base["panel_candidate_configurations"] = fold_selection["candidate_configurations"]
    base["panel_fold_selection_contract"] = fold_selection
    development_contract = split_records(
        records,
        training_months=TRAIN_MONTHS,
        rolling_folds=ROLLING_FOLDS,
        test_months=TEST_MONTHS,
        source_start=start,
        source_end=add_months(
            start,
            TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS + HOLDOUT_MONTHS,
        ),
        source_origin_identity="synthetic-source-origin:ticket113",
        source_dataset_identity="synthetic-backend-source-dataset:ticket113",
        symbol=_selection().symbol,
        interval="1mo",
        derivation_policy="calendar-slice-from-walk-forward-fold-geometry/v2",
    ).contract
    development_contract["development_only"] = True
    development_contract["holdout_exposed"] = False
    development_contract["source"]["records_scope"] = "development_only"
    base["development_holdout_contracts"] = {
        _selection().symbol: development_contract
    }

    def deterministic_run(spec, *, include_trades=True, **_kwargs):
        level = spec.get("grid", {}).get("levels", 12)
        score = 1.0 if level == 13 else 0.0
        return {
            "metrics": {
                "deflated_sharpe": score,
                "max_drawdown": -0.01,
                "total_return": 0.01,
                "n_trades": 1,
            },
            "final_equity": 250.0 + level,
            "trades": [],
        }

    monkeypatch.setattr(walk_forward_module, "run_backtest", deterministic_run)
    result = panel_robustness_module._panel_symbol_result(
        base,
        _selection().symbol,
        records,
        fold_selection["parameter_space"],
    )

    assert "walk_forward" in result, result.get("reason") or result
    evidence = result["walk_forward"]
    methodology = evidence["methodology"]
    assert methodology["development_search"]["family_identity"] == fold_selection[
        "search_family_identity"
    ]
    assert methodology["parameter_space"]["identity"]
    assert methodology["selection_policy"]["identity"]
    assert methodology["independent_oos_evidence"]["eligible"] is True
    independently_eligible, methodology_reason = _valid_rolling_folds(
        evidence["rolling_primary"]["folds"],
        methodology,
        evidence["data_window_contract"],
    )
    assert independently_eligible is True, methodology_reason
    rolling_folds = evidence["rolling_primary"]["folds"]
    assert all(fold["selection"]["candidate_count"] == 2 for fold in rolling_folds)
    assert all(fold["selected_params"] == {"grid.levels": 13} for fold in rolling_folds)


@pytest.mark.parametrize(
    ("path", "values"),
    [
        ("bootstrap.base_fraction", [0.2, 0.3]),
        ("constraints.max_open_orders", [20, 30]),
        ("fees.taker", [0.001, 0.002]),
        ("fill.mode", ["conservative", "optimistic"]),
        ("slippage.spread_frac", [0.0, 0.001]),
    ],
)
def test_search_binding_rejects_fixed_assumption_and_ceiling_domains(
    path: str,
    values: list[Any],
) -> None:
    search_job = _search_job(
        "project-59",
        job_id=f"search-fixed-{path}",
        trials=[
            _completed_trial(0).model_copy(
                update={
                    "parameters": {path: values[0]},
                    "configuration_identity": "candidate-0",
                }
            )
        ],
    )
    preview = search_job.preview.model_copy(
        update={
            "dataset_identity": _selection().dataset_identity,
            "range_identity": _selection().range_identity,
            "execution_mode": "parameter_search",
            "normalized_domains": [ResearchSearchDomain(path=path, values=values)],
        }
    )
    identity = search_job.identity.model_copy(
        update={
            "dataset": _selection().dataset_identity,
            "range": _selection().range_identity,
        }
    )
    backend_job = search_job.model_copy(update={"preview": preview, "identity": identity})

    with pytest.raises(CandidateBindingError, match="fixed evidence assumptions or operational ceilings"):
        _fold_selection_contract(
            search_job=backend_job,
            project_id="project-59",
            candidate_ordinal=0,
            candidate_configuration_identity="candidate-0",
            selection=_selection(),
            selected_trial=backend_job.trials[0],
        )


def _artifact_value(gate: dict[str, Any]) -> Any:
    check = gate["check"]
    if check == "true":
        return True
    if check == "children_passed":
        return {name: {"passed": True} for name in gate["names"]}
    if check == "named_fields":
        return [{gate["key"]: name, **gate["fields"]} for name in gate["names"]]
    if check == "named_values":
        return [{gate["key"]: name, gate["field"]: gate["expected"]} for name in gate["names"]]
    if check == "fields":
        return dict(gate["fields"])
    if check == "positive_paired_cycles":
        return {
            "value": 12.5,
            "cycles": 4,
            "cycle_provenance": {"computed": True, "matches_trade_ledger": True},
        }
    if check == "independent_fold_local":
        return {
            "classification": "independent_out_of_sample_evidence",
            "eligible": True,
            "evidence_path": "rolling_primary",
            "selection_exposed": False,
            "reason": "synthetic complete independent evidence",
        }
    if check == "positive_regime_cell_concentration":
        return {
            "schema": "ticket17-concentration-evidence/v1",
            "gate_id": gate["gate_id"],
            "scope": "development_rolling_primary_test_folds",
            "metric": "positive_regime_cell_net_pnl_share",
            "units": {"net_result": "EUR", "share": "fraction"},
            "numerator": 60.0,
            "denominator": 100.0,
            "share": 0.60,
            "accepted_limit": 0.70,
            "status": "PASSED",
            "passed": True,
            "positive_cell_results": [
                {
                    "cell": "UPTREND:LOW",
                    "net_pnl": 60.0,
                    "source_execution_ids": ["exec-1"],
                }
            ],
            "source_execution_ids": ["exec-1"],
            "reason": "positive regime-cell result share is within the accepted limit",
            "diagnostics": {
                "max_symbol_share": 0.95,
                "max_interval_share": 0.99,
                "contributing_symbols": 3,
                "contributing_intervals": 4,
            },
        }
    raise AssertionError(f"unexpected check {check}")


def _put(artifact: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    current = artifact
    for part in parts[:-1]:
        current = current.setdefault(part, {})
    current[parts[-1]] = value


def _synthetic_walk_forward_contract(symbol: str) -> dict[str, Any]:
    start = datetime(2023, 4, 1, tzinfo=UTC)
    development_months = TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS
    development_end = add_months(start, development_months)
    source_end = add_months(development_end, HOLDOUT_MONTHS)
    development_identity = f"{symbol}-development-data"
    range_identity = f"{symbol}-development-range"
    return {
        "schema": CONTRACT_SCHEMA,
        "policy": DERIVATION_POLICY,
        "source_origin_identity": f"synthetic-source-origin:{symbol}",
        "source_dataset_identity": development_identity,
        "source_range_identity": f"{symbol}-source-range",
        "interval": "1mo",
        "source": {
            "start": start.isoformat(),
            "end_exclusive": source_end.isoformat(),
            "records_scope": "development_only",
        },
        "development_snapshot": {
            "start": start.isoformat(),
            "end_exclusive": development_end.isoformat(),
            "dataset_identity": development_identity,
            "range_identity": range_identity,
            "sequence_identity": None,
        },
        "development": {
            "status": "READY",
            "start": start.isoformat(),
            "end_exclusive": development_end.isoformat(),
            "dataset_identity": development_identity,
            "range_identity": range_identity,
        },
        "locked_holdout": {
            "status": "NOT_EVALUATED",
            "required_months": HOLDOUT_MONTHS,
            "start": development_end.isoformat(),
            "end_exclusive": source_end.isoformat(),
            "values_read": False,
            "values_exposed": False,
        },
    }


def _valid_walk_forward(symbol: str) -> dict[str, Any]:
    parameter_values = {"grid.levels": [8, 12]}
    candidate_configurations = [{"grid.levels": 12}, {"grid.levels": 8}]
    parameter_space_identity = stable_identity(
        "candidate-space/v2",
        {"parameter_space": parameter_values, "candidate_configurations": candidate_configurations},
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
    selection_policy_identity = stable_identity("fold-selection-policy/v1", selection_policy)
    configuration = {
        "symbol": symbol,
        "grid": {"levels": 12, "lower": 80.0, "upper": 120.0},
    }
    folds = []
    window_contract = _synthetic_walk_forward_contract(symbol)
    development_start = datetime(2023, 4, 1, tzinfo=UTC)
    source_origin_identity = window_contract["source_origin_identity"]
    for fold_number in range(1, ROLLING_FOLDS + 1):
        training_start = add_months(development_start, (fold_number - 1) * TEST_MONTHS)
        training_end = add_months(training_start, TRAIN_MONTHS)
        test_end = add_months(training_end, TEST_MONTHS)
        training_identity = f"{symbol}-training-dataset-{fold_number}"
        test_identity = f"{symbol}-test-dataset-{fold_number}"
        training_range_identity = stable_identity(
            "walk-forward-training-range/v1",
            {
                "source_origin_identity": source_origin_identity,
                "start": training_start.isoformat(),
                "end_exclusive": training_end.isoformat(),
            },
        )
        test_range_identity = stable_identity(
            "walk-forward-test-range/v1",
            {
                "source_origin_identity": source_origin_identity,
                "start": training_end.isoformat(),
                "end_exclusive": test_end.isoformat(),
            },
        )
        evaluations = [
            {"parameters": {"grid.levels": 12}, "score": 0.8, "status": "COMPLETED"},
            {"parameters": {"grid.levels": 8}, "score": 0.4, "status": "COMPLETED"},
        ]
        selected_params = {"grid.levels": 12}
        folds.append(
            {
                "fold": fold_number,
                "path": "rolling_primary",
                "selected_params": selected_params,
                "training": {
                    "start": training_start.isoformat(),
                    "end_exclusive": training_end.isoformat(),
                    "months": TRAIN_MONTHS,
                },
                "test": {
                    "start": training_end.isoformat(),
                    "end_exclusive": test_end.isoformat(),
                    "months": TEST_MONTHS,
                },
                "data_identities": {
                    "training": {
                        "dataset_identity": training_identity,
                        "range_identity": training_range_identity,
                    },
                    "test": {
                        "dataset_identity": test_identity,
                        "range_identity": test_range_identity,
                    },
                },
                "configuration_identity": f"configuration:{symbol}:{fold_number}",
                "reset_proof": {
                    "boundary": f"fold-{fold_number}-start",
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
                    "objective": "deflated_sharpe",
                    "parameter_space_identity": parameter_space_identity,
                    "candidate_configuration_set_identity": parameter_space_identity,
                    "selection_policy_identity": selection_policy_identity,
                    "candidate_evaluations": evaluations,
                    "selected_configuration_identity": stable_identity(
                        "fold-selected-configuration/v1",
                        {"base": configuration, "params": selected_params},
                    ),
                    "decision_identity": fold_selection_decision_identity(
                        training_data_identity=training_identity,
                        parameter_space_identity=parameter_space_identity,
                        selection_policy_identity=selection_policy_identity,
                        candidate_evaluations=evaluations,
                        selected_params=selected_params,
                    ),
                    "training_data_identity": training_identity,
                    "test_data_identity": test_identity,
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
        "candidate_configuration": {"identity": f"frozen-{symbol}", "configuration": configuration},
        "parameter_space": {
            "values": parameter_values,
            "identity": parameter_space_identity,
            "candidate_configurations": candidate_configurations,
        },
        "selection_policy": {**selection_policy, "identity": selection_policy_identity},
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
            "unverified_fold_count": 0,
            "folds": [],
        },
        "path_identities": {
            "rolling_primary": f"rolling-{symbol}",
            "expanding_sensitivity": f"expanding-{symbol}",
            "frozen_candidate_sensitivity": f"frozen-{symbol}",
        },
    }
    methodology["identity"] = stable_identity("walk-forward-methodology/v2", methodology)
    return {
        "identity": {"artifact_id": f"walk-{symbol}"},
        "methodology": methodology,
        "data_window_contract": window_contract,
        "rolling_primary": {"folds": folds},
    }


def _passing_artifact() -> dict[str, Any]:
    qualification_track = "symbol_specific"
    qualification_manifest = required_hard_gate_manifest_for(qualification_track)
    symbols = list(PANEL_SYMBOLS)
    proposed_execution_identity = "synthetic-ticket17-execution:BTCEUR"
    proposed_development_identity = "BTCEUR-development-data"
    symbol_results = [
        {
            "symbol": symbol,
            "status": "VERIFIED",
            "rolling_passed": True,
            "expanding_passed": True,
            "walk_forward": _valid_walk_forward(symbol),
        }
        for symbol in symbols
    ]
    nested_ids = {
        item["symbol"]: item["walk_forward"]["identity"]["artifact_id"]
        for item in symbol_results
    }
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
        for row in symbol_results
        for fold in row["walk_forward"]["rolling_primary"]["folds"]
    ]
    nested_independent = {
        "classification": "independent_out_of_sample_evidence",
        "eligible": True,
        "evidence_path": "rolling_primary",
        "selection_exposed": False,
        "required_symbol_count": 4,
        "eligible_symbol_count": 5,
        "proposed_symbol": "BTCEUR",
        "proposed_symbol_eligible": True,
        "reason": "synthetic complete independent evidence",
    }
    methodology = {
        "schema": "ticket118-panel-methodology/v3",
        "panel_candidate_eligibility": {
            "classification": "independent_fold_local_and_economic_panel_breadth",
            "passed": True,
            "required_symbol_count": 4,
            "eligible_symbol_count": 5,
            "eligible_symbols": symbols,
            "proposed_symbol": "BTCEUR",
            "proposed_symbol_eligible": True,
            "reason": "synthetic joint breadth evidence",
        },
        "symbol_results": [
            {
                "symbol": symbol,
                "classification": "independent_out_of_sample_evidence",
                "eligible": True,
                "reason": "synthetic complete independent evidence",
                "walk_forward_artifact_identity": nested_ids[symbol],
                "candidate_space_identity": stable_identity(
                    "candidate-space/v2",
                    {
                        "parameter_space": {"grid.levels": [8, 12]},
                        "candidate_configurations": [
                            {"grid.levels": 12}, {"grid.levels": 8}
                        ],
                    },
                ),
                "selection_policy_identity": stable_identity(
                    "fold-selection-policy/v1",
                    {
                        key: value
                        for key, value in _valid_walk_forward(symbol)["methodology"][
                            "selection_policy"
                        ].items()
                        if key != "identity"
                    },
                ),
            }
            for symbol in symbols
        ],
        "evidence_binding": {
            "execution_configuration_identity": proposed_execution_identity,
            "development_dataset_identity": proposed_development_identity,
        },
        "independent_oos_evidence": nested_independent,
        "qualification_claims": {
            "policy_id": QUALIFICATION_POLICY_ID,
            "selected_track": qualification_track,
            "symbol_specific": {
                "proposed_symbol": "BTCEUR",
                "independent_fold_local": True,
                "rolling_and_expanding_economics": True,
                "eligible": True,
            },
            "cross_symbol_generalization": {
                "eligible": True,
                "claim_scope": "selection_procedure_not_frozen_configuration_transfer",
            },
            "reserved_dates_support_unseen_holdout_claim": False,
        },
    }
    methodology["identity"] = stable_identity("ticket118-panel-methodology/v3", methodology)
    artifact: dict[str, Any] = {
        "schema": "panel-regime-adverse-evidence/v3",
        "qualification_track": qualification_track,
        "qualification_policy_id": QUALIFICATION_POLICY_ID,
        "data_window_contracts": {
            symbol: _synthetic_walk_forward_contract(symbol) for symbol in symbols
        },
        "provenance": {
            "computed": True,
            "kind": "COMPUTED",
            "unverified_sections": [],
            "required_sections": list(REQUIRED_SECTIONS),
            "computed_sections": list(REQUIRED_SECTIONS),
            "required_gate_manifest": [dict(gate) for gate in qualification_manifest],
        },
        "identity": {},
        "panel": {
            "symbols": symbols,
            "evaluation_symbols": symbols,
            "canonical_panel_symbols": list(PANEL_SYMBOLS),
            "proposed_symbol": "BTCEUR",
            "breadth_rule": {
                "symbols_passing": 5,
                "required_symbols": 4,
                "proposed_symbol_passing": True,
                "passed": True,
            },
            "symbol_results": symbol_results,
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
            "fold_count": 4,
            "holdout_exposed": False,
            "training_contributes_to_economic_results": False,
            "coverage_schema": "ticket17-regime-day-coverage/v1",
            "source_execution_count": len(source_executions),
            "source_executions": source_executions,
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
            },
            "cells": [
                {"cell": f"{trend}:{vol}", "trend": trend, "volatility": vol,
                 "status": "VERIFIED" if index < 6 else "INSUFFICIENT_COVERAGE",
                 "reason": None if index < 6 else "never classified",
                 "calendar_months": 2, "flow_adjusted_return": 0.01}
                for index, (trend, vol) in enumerate(
                    (t, v) for t in ("DOWNTREND", "SIDEWAYS", "UPTREND") for v in ("LOW", "NORMAL", "HIGH")
                )
            ],
        },
    }
    for gate in qualification_manifest:
        if gate["check"] in {
            "qualification_policy_identity",
            "selected_qualification_claim",
        } or gate["path"] in {
            "provenance",
            "methodology.independent_oos_evidence",
            "methodology.qualification_claims",
        }:
            continue
        _put(artifact, gate["path"], _artifact_value(gate))
    concentration_gate = next(
        gate for gate in REQUIRED_HARD_GATE_MANIFEST if gate["name"] == "concentration"
    )
    artifact["concentration"] = {
        "schema": "ticket17-concentration-evidence/v1",
        "gate_id": concentration_gate["gate_id"],
        "scope": "development_rolling_primary_test_folds",
        "metric": "positive_regime_cell_net_pnl_share",
        "units": {"net_result": "EUR", "share": "fraction"},
        "numerator": 60.0,
        "denominator": 100.0,
        "share": 0.60,
        "accepted_limit": 0.70,
        "status": "PASSED",
        "passed": True,
        "positive_cell_results": [
            {
                "cell": "UPTREND:LOW",
                "net_pnl": 60.0,
                "source_execution_ids": ["exec-1"],
            }
        ],
        "source_execution_ids": ["exec-1"],
        "reason": "positive regime-cell result share is within the accepted limit",
        "diagnostics": {
            "max_symbol_share": 0.95,
            "max_interval_share": 0.99,
            "contributing_symbols": 3,
            "contributing_intervals": 4,
        },
    }
    artifact["methodology"]["independent_oos_evidence"] = nested_independent
    artifact["methodology"]["identity"] = stable_identity(
        "ticket118-panel-methodology/v3",
        {key: value for key, value in artifact["methodology"].items() if key != "identity"},
    )
    payload = {key: value for key, value in artifact.items() if key != "identity"}
    artifact["identity"] = {
        "artifact_id": stable_identity("sha256:sha256", payload),
        "report_id": stable_identity("sha256:sha256", payload),
        "execution_configuration_identity": proposed_execution_identity,
        "development_dataset_identity": proposed_development_identity,
    }
    return artifact


def _rehash_panel_artifact(artifact: dict[str, Any]) -> None:
    methodology = artifact.get("methodology")
    if isinstance(methodology, dict):
        methodology["identity"] = stable_identity(
            "ticket118-panel-methodology/v3",
            {key: value for key, value in methodology.items() if key != "identity"},
        )
    payload = {key: value for key, value in artifact.items() if key != "identity"}
    prior_identity = artifact.get("identity")
    prior_identity = prior_identity if isinstance(prior_identity, dict) else {}
    artifact["identity"] = {
        "artifact_id": stable_identity("sha256:sha256", payload),
        "report_id": stable_identity("sha256:sha256", payload),
        "execution_configuration_identity": prior_identity.get(
            "execution_configuration_identity"
        ),
        "development_dataset_identity": prior_identity.get(
            "development_dataset_identity"
        ),
    }


def test_ticket17_independent_evidence_accepts_an_external_proposed_symbol() -> None:
    artifact = _passing_artifact()
    proposed = "DOGEEUR"
    symbols = [*PANEL_SYMBOLS, proposed]
    walk_forward = _valid_walk_forward(proposed)
    artifact["panel"].update(
        {
            "symbols": symbols,
            "evaluation_symbols": symbols,
            "proposed_symbol": proposed,
            "symbol_results": [*artifact["panel"]["symbol_results"], {
                "symbol": proposed,
                "status": "VERIFIED",
                "rolling_passed": True,
                "expanding_passed": True,
                "walk_forward": walk_forward,
            }],
        }
    )
    artifact["data_window_contracts"][proposed] = _synthetic_walk_forward_contract(
        proposed
    )
    for fold in walk_forward["rolling_primary"]["folds"]:
        artifact["rolling_test_attribution"]["source_executions"].append(
            {
                "symbol": proposed,
                "fold": fold["fold"],
                "source_execution_id": f"source-execution:{proposed}:{fold['fold']}",
                "test_data_identity": fold["data_identities"]["test"]["dataset_identity"],
                "test_range_identity": fold["data_identities"]["test"]["range_identity"],
                "configuration_identity": fold["configuration_identity"],
                "selected_configuration_identity": fold["selection"][
                    "selected_configuration_identity"
                ],
                "execution_configuration_identity": f"execution-config:{proposed}:{fold['fold']}",
                "reset_proof": fold["reset_proof"],
                "test": fold["test"],
            }
        )
    artifact["rolling_test_attribution"]["source_execution_count"] = len(
        artifact["rolling_test_attribution"]["source_executions"]
    )
    artifact["data_window_contracts"][proposed] = _synthetic_walk_forward_contract(
        proposed
    )
    artifact["methodology"]["symbol_results"].append(
        {
            "symbol": proposed,
            "classification": "independent_out_of_sample_evidence",
            "eligible": True,
            "reason": "synthetic complete independent evidence",
            "walk_forward_artifact_identity": walk_forward["identity"]["artifact_id"],
            "candidate_space_identity": walk_forward["methodology"][
                "independent_oos_evidence"
            ]["candidate_space_identity"],
            "selection_policy_identity": walk_forward["methodology"][
                "independent_oos_evidence"
            ]["selection_policy_identity"],
        }
    )
    artifact["methodology"]["independent_oos_evidence"]["proposed_symbol"] = proposed
    artifact["methodology"]["panel_candidate_eligibility"]["proposed_symbol"] = proposed
    artifact["methodology"]["evidence_binding"] = {
        "execution_configuration_identity": f"synthetic-ticket17-execution:{proposed}",
        "development_dataset_identity": f"{proposed}-development-data",
    }
    artifact["identity"]["execution_configuration_identity"] = (
        f"synthetic-ticket17-execution:{proposed}"
    )
    artifact["identity"]["development_dataset_identity"] = (
        f"{proposed}-development-data"
    )
    artifact["methodology"]["evidence_binding"] = {
        "execution_configuration_identity": f"synthetic-ticket17-execution:{proposed}",
        "development_dataset_identity": f"{proposed}-development-data",
    }
    artifact["identity"]["execution_configuration_identity"] = (
        f"synthetic-ticket17-execution:{proposed}"
    )
    artifact["identity"]["development_dataset_identity"] = (
        f"{proposed}-development-data"
    )
    _rehash_panel_artifact(artifact)

    assert independent_fold_local_evidence(artifact)[0] is True


def test_ticket17_legacy_full_development_artifact_is_not_independent_evidence() -> None:
    artifact = _passing_artifact()
    artifact["schema"] = "panel-regime-adverse-evidence/v1"
    _rehash_panel_artifact(artifact)

    accepted, reason = independent_fold_local_evidence(artifact)

    assert accepted is False
    assert "unsupported evidence schema" in reason


@pytest.mark.parametrize(
    ("mutation", "expected_reason"),
    [
        ("frozen", "genuine fold-local selection"),
        ("exposed", "selection exposure"),
    ],
)
def test_methodology_gate_rejects_frozen_or_exposed_ticket17_folds(
    mutation: str, expected_reason: str
) -> None:
    artifact = _passing_artifact()
    fold = artifact["panel"]["symbol_results"][0]["walk_forward"][
        "rolling_primary"
    ]["folds"][0]
    if mutation == "frozen":
        fold["selection"]["classification"] = "frozen_configuration_historical_evaluation"
    else:
        fold["selection"]["selection_exposed"] = True
    claim = artifact["methodology"]["qualification_claims"]["symbol_specific"]
    claim["independent_fold_local"] = False
    claim["eligible"] = False
    _rehash_panel_artifact(artifact)

    method_gate = next(
        gate
        for gate in evaluate_gate_matrix(artifact)
        if gate.name == "independent_fold_local_selection"
    )
    assert method_gate.status == "FAILED"
    assert expected_reason in method_gate.reason


def _job(artifact: dict[str, Any] | None, *, status: str = "COMPLETED") -> PanelRobustnessJob:
    now = datetime(2026, 7, 1, tzinfo=UTC)
    return PanelRobustnessJob(
        id="panel-59",
        status=status,
        created_at=now,
        updated_at=now,
        progress=100 if status == "COMPLETED" else 40,
        phase="SEALED" if status == "COMPLETED" else "RUNNING",
        request=PanelRobustnessJobRequest(
            base=BacktestRequest(),
            dataset_id="dataset-btceur",
            start=SELECTION_START,
            end=SELECTION_END,
            candidate_binding=_binding(),
        ),
        identity=PanelRobustnessJobIdentity(
            code="code", configuration="c", contract="k", request="r",
            proposed_dataset="dataset-btceur", cache_key="cache",
        ),
        result=artifact,
    )


def _binding() -> PanelRobustnessCandidateBinding:
    return _bind(values={"grid.levels": 12}).binding


def _compose(job: PanelRobustnessJob | None):
    return compose_candidate_evidence(
        result_id="result-0",
        project_id="project-59",
        job_id="search-59",
        candidate_ordinal=0,
        binding=_binding(),
        binding_error=None,
        panel_cache_key="cache",
        job=job,
    )


def test_all_canonical_gates_pass_on_a_complete_artifact() -> None:
    evidence = _compose(_job(_passing_artifact())).robustness
    assert evidence.status == "completed"
    assert evidence.computed is True
    assert evidence.gate_outcome == "PASSED"
    assert all(gate.status == "PASSED" for gate in evidence.gates)
    assert len(evidence.gates) == len(
        required_hard_gate_manifest_for("symbol_specific")
    )


def test_legacy_ticket17_artifact_is_projected_as_stale() -> None:
    artifact = _passing_artifact()
    artifact["schema"] = "panel-regime-adverse-evidence/v1"
    _rehash_panel_artifact(artifact)

    evidence = _compose(_job(artifact)).robustness

    assert evidence.status == "stale"
    assert evidence.freshness == "stale"
    assert evidence.gate_outcome == "NOT_EVALUATED"
    assert any("legacy Ticket 17 artifact" in item for item in evidence.failure_reasons)


def test_ticket17_schema_v2_artifact_is_stale_and_not_evaluated() -> None:
    artifact = _passing_artifact()
    artifact["schema"] = "panel-regime-adverse-evidence/v2"
    _rehash_panel_artifact(artifact)

    evidence = _compose(_job(artifact)).robustness

    assert evidence.status == "stale"
    assert evidence.freshness == "stale"
    assert evidence.gate_outcome == "NOT_EVALUATED"


def test_a_failed_gate_is_not_offset_by_passing_gates_or_superior_return() -> None:
    artifact = _passing_artifact()
    artifact["concentration"].update(
        {"numerator": 80.0, "share": 0.80, "status": "FAILED", "passed": False}
    )
    artifact["economics"]["flow_adjusted_total_result"] = {"value": 9.9e9}
    _rehash_panel_artifact(artifact)
    evidence = _compose(_job(artifact)).robustness
    failed = [gate.name for gate in evidence.gates if gate.status == "FAILED"]
    assert failed == ["concentration"]
    assert evidence.gate_outcome == "FAILED"
    assert sum(gate.status == "PASSED" for gate in evidence.gates) == len(evidence.gates) - 1


def test_passing_concentration_does_not_override_negative_cell_survival_failure() -> None:
    artifact = _passing_artifact()
    artifact["gates"]["adverse_cells_within_risk"]["passed"] = False
    _rehash_panel_artifact(artifact)

    evidence = _compose(_job(artifact)).robustness
    gate_status = {gate.name: gate.status for gate in evidence.gates}

    assert gate_status["concentration"] == "PASSED"
    assert gate_status["adverse_cells_within_risk"] == "FAILED"
    assert evidence.gate_outcome == "FAILED"


@pytest.mark.parametrize(
    ("share", "denominator", "expected_status", "expected_outcome"),
    [
        (0.70, 100.0, "PASSED", "PASSED"),
        (0.71, 100.0, "FAILED", "FAILED"),
        (None, 0.0, "MISSING", "NOT_EVALUATED"),
    ],
)
def test_positive_regime_cell_concentration_gate_uses_only_positive_cell_share(
    share: float | None,
    denominator: float,
    expected_status: str,
    expected_outcome: str,
) -> None:
    artifact = _passing_artifact()
    concentration = artifact["concentration"]
    concentration.update(
        {
            "numerator": None if share is None else share * denominator,
            "denominator": denominator,
            "share": share,
            "status": (
                "INSUFFICIENT_POSITIVE_RESULT"
                if denominator == 0
                else expected_status
            ),
            "passed": expected_status == "PASSED",
            "reason": "specific concentration result",
        }
    )
    _rehash_panel_artifact(artifact)

    gate = next(
        item for item in evaluate_gate_matrix(artifact) if item.name == "concentration"
    )
    projected = ResearchCandidateConcentrationEvidence.model_validate(concentration)

    assert gate.status == expected_status
    assert gate.gate_id == concentration["gate_id"]
    assert (
        "NOT_EVALUATED" if gate.status == "MISSING" else gate.status
    ) == expected_outcome
    assert projected.units.model_dump() == {
        "net_result": "EUR",
        "share": "fraction",
    }
    assert projected.diagnostics.max_symbol_share == 0.95
    assert projected.diagnostics.max_interval_share == 0.99


def test_concentration_diagnostic_shares_do_not_change_gate_status() -> None:
    artifact = _passing_artifact()
    artifact["concentration"]["diagnostics"].update(
        {"max_symbol_share": 1.0, "max_interval_share": 1.0}
    )
    _rehash_panel_artifact(artifact)

    gate = next(
        item for item in evaluate_gate_matrix(artifact) if item.name == "concentration"
    )

    assert gate.status == "PASSED"


def test_concentration_gate_uses_exact_amounts_when_reported_share_rounds_to_limit() -> None:
    artifact = _passing_artifact()
    artifact["concentration"].update(
        {
            "numerator": 7004.0,
            "denominator": 10000.0,
            "share": 0.70,
            "status": "FAILED",
            "passed": False,
        }
    )

    gate = next(
        item for item in evaluate_gate_matrix(artifact) if item.name == "concentration"
    )

    assert gate.status == "FAILED"


def test_a_missing_gate_path_stays_visible_and_is_not_a_pass() -> None:
    artifact = _passing_artifact()
    artifact["gates"].pop("positive_regime_cells")
    _rehash_panel_artifact(artifact)
    gates = {gate.name: gate for gate in evaluate_gate_matrix(artifact)}
    assert gates["positive_regime_cells"].status == "MISSING"
    evidence = _compose(_job(artifact)).robustness
    assert evidence.gate_outcome == "NOT_EVALUATED"


def test_unverified_artifact_is_not_presented_as_robustness_evidence() -> None:
    artifact = _passing_artifact()
    artifact["provenance"]["computed"] = False
    artifact["provenance"]["kind"] = "INCOMPLETE"
    artifact["provenance"]["unverified_sections"] = ["stress"]
    _rehash_panel_artifact(artifact)
    evidence = _compose(_job(artifact)).robustness
    assert evidence.computed is False
    assert evidence.gate_outcome == "NOT_EVALUATED"


def test_audit_record_computation_status_is_section_specific_under_incomplete_provenance() -> None:
    artifact = _passing_artifact()
    artifact["provenance"].update(
        {
            "computed": False,
            "kind": "INCOMPLETE",
            "computed_sections": [
                "panel",
                "regimes",
                "adaptation",
                "economics",
                "concentration",
                "invariants",
            ],
            "unverified_sections": ["stress"],
        }
    )
    _rehash_panel_artifact(artifact)

    evidence = _compose(_job(artifact)).robustness
    records = {record.key: record for record in evidence.audit_records}

    assert evidence.gate_outcome == "NOT_EVALUATED"
    assert records["panel_breadth"].computation_status == "computed"
    assert records["regime_coverage"].computation_status == "computed"
    assert records["stress_combined"].computation_status == "unverified"
    assert any("stress is unverified" in reason for reason in records["stress_combined"].failure_reasons)
    assert records["gate_computed_provenance"].summary["status"] == "FAILED"
    assert evidence.unverified_sections == ["stress"]


def test_aggregate_computed_does_not_mark_undeclared_audit_sections_as_computed() -> None:
    artifact = _passing_artifact()
    artifact["provenance"]["computed_sections"].remove("stress")
    _rehash_panel_artifact(artifact)

    evidence = _compose(_job(artifact)).robustness
    records = {record.key: record for record in evidence.audit_records}
    stress_gate = next(gate for gate in evidence.gates if gate.name == "computed_provenance")

    assert records["panel_breadth"].computation_status == "computed"
    assert records["stress_combined"].computation_status == "unverified"
    assert any("stress is not declared as computed" in reason for reason in records["stress_combined"].failure_reasons)
    assert evidence.gate_outcome == "FAILED"
    assert stress_gate.status == "FAILED"
    assert "not declared computed: stress" in stress_gate.reason


def test_computed_but_empty_regime_cells_are_distinct_from_uncomputed_evidence() -> None:
    evidence = _compose(_job(_passing_artifact())).robustness
    assert evidence.computed is True
    assert evidence.total_cells == 9
    assert evidence.populated_cells == 6
    empty = [cell for cell in evidence.regime_cells if cell["status"] != "VERIFIED"]
    assert empty and all(cell["reason"] for cell in empty)


def test_candidate_evidence_projects_separate_walk_forward_paths_and_attribution() -> None:
    artifact = _passing_artifact()
    artifact["panel"] = {
        "proposed_symbol": "BTCEUR",
        "symbol_results": [
            {
                "symbol": "BTCEUR",
                "status": "VERIFIED",
                "calendar_months": TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS,
                "required_months": TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS,
                "rolling_passed": True,
                "expanding_passed": False,
                "reason": None,
                "walk_forward": {
                    "selection": {
                        "primary_path": "rolling_primary",
                        "expanding_influences_primary": False,
                    },
                    "development": {
                        "dataset_identity": "development-dataset-59",
                        "start": "2023-04-01T00:00:00+00:00",
                        "end_exclusive": "2026-02-01T00:00:00+00:00",
                    },
                    "rolling_primary": {
                        "summary": {"linked_return": 0.03},
                        "gates": {
                            "positive_quarters": {"required": 3, "actual": 3, "passed": True},
                        },
                        "folds": [{
                            "fold": 1,
                            "path": "rolling_primary",
                            "reset_proof": {"cross_fold_state_carried": False, "reset_identity": "reset-59"},
                        }],
                    },
                    "expanding_sensitivity": {
                        "summary": {"linked_return": 0.01},
                        "gates": {
                            "positive_quarters": {"required": 3, "actual": 2, "passed": False},
                        },
                        "folds": [{"fold": 1, "path": "expanding_sensitivity"}]
                    },
                },
            }
        ],
    }
    artifact["economics"] = {
        "buy_and_hold_base_appreciation": {
            "value": 21.5,
            "attribution": "benchmark_only",
        },
        "positive_realized_paired_cycle_evidence": {
            "value": 12.5,
            "cycles": 4,
            "cycle_provenance": {
                "computed": True,
                "matches_trade_ledger": True,
            },
        },
    }
    _rehash_panel_artifact(artifact)

    evidence = _compose(_job(artifact)).robustness

    assert evidence.walk_forward is not None
    assert evidence.walk_forward["selection"]["expanding_influences_primary"] is False
    assert evidence.walk_forward["development"]["dataset_identity"] == "development-dataset-59"
    assert evidence.walk_forward["rolling_primary"]["folds"][0]["path"] == "rolling_primary"
    assert evidence.walk_forward["expanding_sensitivity"]["folds"][0]["path"] == "expanding_sensitivity"
    assert evidence.walk_forward["candidate_identity"]["search_configuration"] == "candidate-0"
    assert evidence.walk_forward["candidate_identity"]["source_dataset"] == "d" * 64
    assert evidence.attribution["buy_and_hold_base_appreciation"]["attribution"] == "benchmark_only"
    assert evidence.attribution["positive_realized_paired_cycle_evidence"]["cycles"] == 4
    assert evidence.panel_symbols[0]["expanding_passed"] is False
    records = {record.key: record for record in evidence.audit_records}
    panel_record = records["panel_breadth"]
    assert panel_record.artifact_identity == artifact["identity"]["artifact_id"]
    assert panel_record.artifact_path == "panel"
    assert panel_record.upstream_identities["candidate_configuration"] == "candidate-0"
    assert panel_record.upstream_identities["development_dataset"] == (
        "BTCEUR-development-data"
    )
    assert panel_record.evidence_kind == "COMPUTED"
    assert panel_record.provenance["computed"] is True
    development_coverage = {
        symbol: {
            field: contract["development"].get(field)
            for field in (
                "dataset_identity",
                "range_identity",
                "start",
                "end_exclusive",
                "status",
                "calendar_complete",
                "missing_months",
            )
            if field in contract.get("development", {})
        }
        for symbol, contract in artifact["data_window_contracts"].items()
        if isinstance(contract, dict)
        and isinstance(contract.get("development"), dict)
    }
    assert panel_record.dimensions == {
        "symbols": ["BTCEUR"],
        "calendar_months": {"BTCEUR": TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS},
        "required_months": {"BTCEUR": TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS},
        "calendar_coverage": {"BTCEUR": None},
        "development_coverage": development_coverage,
    }
    assert panel_record.freshness == "current"
    assert panel_record.computation_status == "computed"
    assert panel_record.failure_reasons == []
    benchmark_record = records["economics_buy_and_hold_base_appreciation"]
    assert benchmark_record.gates == []
    assert benchmark_record.dimensions == {
        "measure": "buy_and_hold_base_appreciation",
        "symbols": ["BTCEUR"],
        "calendar_months": {"BTCEUR": TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS},
        "required_months": {"BTCEUR": TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS},
        "calendar_coverage": {"BTCEUR": None},
        "development_coverage": development_coverage,
    }
    cycle_record = records["economics_positive_realized_paired_cycle_evidence"]
    assert [gate.name for gate in cycle_record.gates] == [
        "realized_paired_cycle_evidence"
    ]
    rolling_gates = records["walk_forward_BTCEUR_rolling_primary"].gates
    expanding_gates = records["walk_forward_BTCEUR_expanding_sensitivity"].gates
    assert [gate.name for gate in rolling_gates] == [
        "rolling_primary_positive_quarters"
    ]
    assert rolling_gates[0].status == "PASSED"
    assert [gate.name for gate in expanding_gates] == [
        "expanding_sensitivity_positive_quarters"
    ]
    assert expanding_gates[0].status == "FAILED"
    assert records["walk_forward_BTCEUR_rolling_primary_fold_1"].gates == []
    assert records["walk_forward_BTCEUR_rolling_primary_fold_1"].dimensions["reset_proof"] == {
        "cross_fold_state_carried": False,
        "reset_identity": "reset-59",
    }


def test_candidate_evidence_classifies_an_old_binding_as_stale() -> None:
    current_binding = _binding()
    old_binding = current_binding.model_copy(
        update={"range_identity": "old-range-identity"}
    )
    artifact = _passing_artifact()
    artifact["panel"] = {
        "proposed_symbol": "BTCEUR",
        "symbol_results": [{
            "symbol": "BTCEUR",
            "walk_forward": {
                "identity": {"artifact_id": "walk-forward-artifact-old"},
                "development": {"dataset_identity": "development-dataset-old"},
                "rolling_primary": {"summary": {}, "gates": {}, "folds": []},
            },
        }],
    }
    job = _job(artifact)
    job.request = job.request.model_copy(update={"candidate_binding": old_binding})
    job.identity = job.identity.model_copy(update={"cache_key": "old-cache-key"})

    evidence = compose_candidate_evidence(
        result_id="result-0",
        project_id="project-59",
        job_id="search-59",
        candidate_ordinal=0,
        binding=current_binding,
        binding_error=None,
        panel_cache_key="current-cache-key",
        job=job,
    ).robustness

    assert evidence.status == "stale"
    assert evidence.freshness == "stale"
    assert evidence.gate_outcome == "NOT_EVALUATED"
    assert any("range_identity" in reason for reason in evidence.failure_reasons)
    assert evidence.identities["source_range"] == "old-range-identity"
    assert evidence.walk_forward["candidate_identity"]["source_range"] == "old-range-identity"
    audit_record = next(record for record in evidence.audit_records if record.key == "panel_breadth")
    assert audit_record.freshness == "stale"
    assert audit_record.upstream_identities["source_range"] == "old-range-identity"
    assert any("range_identity differs" in reason for reason in audit_record.failure_reasons)


def test_store_finds_prior_robustness_evidence_by_exact_candidate_reference(
    tmp_path: Path,
) -> None:
    binding = _binding()
    old_binding = binding.model_copy(
        update={"range_identity": "old-range-identity"}
    )
    job = _job(_passing_artifact())
    job.request = job.request.model_copy(update={"candidate_binding": old_binding})
    database = tmp_path / "studio.sqlite3"

    with SqliteStudioRunStore(database) as store:
        store.save_panel_robustness_job(job)
        previous = store.latest_panel_robustness_job_for_candidate(
            project_id=binding.project_id,
            job_id=binding.job_id,
            candidate_ordinal=binding.candidate_ordinal,
            result_id=binding.result_id,
        )
        different_candidate = store.latest_panel_robustness_job_for_candidate(
            project_id=binding.project_id,
            job_id=binding.job_id,
            candidate_ordinal=binding.candidate_ordinal + 1,
            result_id=binding.result_id,
        )

    assert previous is not None
    assert previous.id == job.id
    assert different_candidate is None


def test_prior_evidence_is_stale_when_current_candidate_binding_is_unavailable() -> None:
    artifact = _passing_artifact()
    artifact["identity"] = {"artifact_id": "artifact-59-old"}
    evidence = compose_candidate_evidence(
        result_id="result-0",
        project_id="project-59",
        job_id="search-59",
        candidate_ordinal=0,
        binding=None,
        binding_error="the current dataset no longer satisfies panel coverage",
        panel_cache_key=None,
        job=_job(artifact),
    )

    assert evidence.binding_status == "unavailable"
    assert evidence.robustness.status == "stale"
    assert evidence.robustness.freshness == "stale"
    assert evidence.robustness.gate_outcome == "NOT_EVALUATED"
    assert evidence.robustness.identities["artifact"] == "artifact-59-old"
    assert evidence.robustness.audit_records == []


def test_missing_job_is_not_submitted_and_unbound_candidate_is_unavailable() -> None:
    not_submitted = _compose(None).robustness
    assert not_submitted.status == "not_submitted"
    assert not_submitted.qualification_track == "symbol_specific"
    assert not_submitted.qualification_policy_id == QUALIFICATION_POLICY_ID

    unavailable = compose_candidate_evidence(
        result_id="result-0",
        project_id="project-59",
        job_id="search-59",
        candidate_ordinal=0,
        binding=None,
        binding_error="this trial has no recorded engine identity and cannot be bound",
        panel_cache_key=None,
        job=None,
    )
    assert unavailable.binding_status == "unavailable"
    assert unavailable.robustness.status == "unavailable"
    assert "no recorded engine identity" in unavailable.binding_reason


def test_http_candidate_evidence_fails_closed_for_unbindable_fixture_trial(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-http")
    search = _search_job(project.id, job_id="search-59-http", trials=[_completed_trial()])
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    def override_archives():
        return _StubArchives()

    app.dependency_overrides[studio_run_store] = override_store
    app.dependency_overrides[studio_production_panel_repository] = override_archives
    try:
        client = TestClient(app)
        path = f"/api/studio/research/projects/{project.id}/results/search-jobs/{search.id}/trials/0"
        evidence = client.get(f"{path}/evidence")
        assert evidence.status_code == 200, evidence.text
        body = evidence.json()
        assert body["binding_status"] == "unavailable"
        assert body["binding"] is None
        assert body["robustness"]["status"] == "unavailable"
        assert "data selection or configuration is unavailable" in body["binding_reason"]

        submitted = client.post(f"{path}/robustness-job")
        assert submitted.status_code == 409
        assert "data selection or configuration is unavailable" in submitted.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_http_candidate_readiness_exposes_archive_coverage_and_blocks_job_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-calendar-readiness")
    search = _search_job(
        project.id,
        job_id="search-59-calendar-readiness",
        trials=[_completed_trial()],
    )
    selection = _selection().model_copy(
        update={"project_id": project.id, "selection_id": "selection-calendar-readiness"}
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        selected = build_search_trial_result(project.id, search.id, 0, store)
    bound = _bind(
        selection=selection,
        archive=_archive(end=datetime(2021, 9, 1, tzinfo=UTC)),
        project_id=project.id,
        job_id=search.id,
        result_id=selected.result_id,
    )

    monkeypatch.setattr(
        app_module,
        "_resolve_candidate_panel_binding",
        lambda *_args, **_kwargs: (selected, bound, None),
    )

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        client = TestClient(app)
        path = (
            f"/api/studio/research/projects/{project.id}/results/"
            f"search-jobs/{search.id}/trials/0"
        )
        readiness = client.get(f"{path}/evidence")
        assert readiness.status_code == 200, readiness.text
        body = readiness.json()
        assert body["calendar_readiness"]["status"] == "blocked"
        assert body["calendar_readiness"]["eligible_symbols"] == []
        assert body["calendar_readiness"]["required_panel_members"] == 4
        assert body["calendar_readiness"]["locked_holdout_status"] == "NOT_EVALUATED"
        assert body["calendar_readiness"]["holdout_values_exposed"] is False

        submitted = client.post(f"{path}/robustness-job")
        assert submitted.status_code == 409
        assert submitted.json()["detail"]["calendar_identity"] == body["calendar_readiness"]["calendar_identity"]
    finally:
        app.dependency_overrides.clear()

    with SqliteStudioRunStore(database) as store:
        assert store.list_panel_robustness_jobs() == []


def test_http_candidate_evidence_retrieves_prior_artifact_as_stale(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-stale")
    search = _search_job(
        project.id,
        job_id="search-59-stale",
        trials=[_completed_trial()],
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        selected = build_search_trial_result(
            project.id, search.id, 0, store
        )
        current_candidate_ref = PanelRobustnessCandidateBinding(
            project_id=project.id,
            job_id=search.id,
            candidate_ordinal=0,
            result_id=selected.result_id,
            candidate_configuration_identity="old-candidate-config",
            engine_configuration_identity="old-engine-config",
            panel_execution_identity="old-panel-execution",
            calendar_identity="old-calendar-identity",
            dataset_identity="old-dataset",
            range_identity="old-range",
            producer_identity="old-producer",
        )
        old_job = _job(_passing_artifact())
        old_job.request = old_job.request.model_copy(
            update={"candidate_binding": current_candidate_ref}
        )
        store.save_panel_robustness_job(old_job)

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    app.dependency_overrides[studio_production_panel_repository] = lambda: _StubArchives()
    try:
        client = TestClient(app)
        path = (
            f"/api/studio/research/projects/{project.id}/results/"
            f"search-jobs/{search.id}/trials/0/evidence"
        )
        response = client.get(path, params={"result_id": selected.result_id})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["binding_status"] == "unavailable"
    assert body["robustness"]["status"] == "stale"
    assert body["robustness"]["freshness"] == "stale"
    assert body["robustness"]["gate_outcome"] == "NOT_EVALUATED"
    assert body["robustness"]["identities"]["artifact"] == _passing_artifact()["identity"]["artifact_id"]


def test_http_candidate_comparison_excludes_uncomputed_results_with_reasons(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-compare")
    search = _search_job(
        project.id,
        job_id="search-59-compare",
        trials=[_completed_trial(0), _completed_trial(1)],
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        candidates = [
            {
                "job_id": search.id,
                "candidate_ordinal": ordinal,
                "result_id": build_search_trial_result(
                    project.id, search.id, ordinal, store
                ).result_id,
            }
            for ordinal in (0, 1)
        ]

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        response = TestClient(app).post(
            f"/api/studio/research/projects/{project.id}/results/compare",
            json={"candidates": candidates},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    comparison = response.json()
    assert comparison["groups"] == []
    assert len(comparison["exclusions"]) == 2
    assert all(
        any("provenance" in reason for reason in item["reasons"])
        for item in comparison["exclusions"]
    )


def test_http_candidate_comparison_aligns_only_exact_identity_peers(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-compatible-compare")
    search = _search_job(
        project.id,
        job_id="search-59-compatible-compare",
        trials=[
            _computed_comparison_trial(0, 0.1),
            _computed_comparison_trial(1, 0.2),
        ],
    )
    build = ResearchBuildProvenance(
        build_identity="build-59",
        source_revision="revision-59",
        source_status="clean",
        source_tree_identity="tree-59",
        dependency_lock_identity="lock-59",
        evidence_schema_identity="gridlab-run-evidence/v59",
        execution_identity="execution-59",
        execution={"selected_path": "canonical"},
        portable_reuse=True,
    )
    search.preview = search.preview.model_copy(
        update={
            "benchmark_identity": None,
            "build_provenance": build,
            "fixed_parameters": {
                "fees.maker": 0.001,
                "fees.taker": 0.001,
                "initial_cash": 250.0,
            },
        }
    )
    search.identity = search.identity.model_copy(update={"benchmark": None})
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(search)
        candidates = [
            {
                "job_id": search.id,
                "candidate_ordinal": ordinal,
                "result_id": build_search_trial_result(
                    project.id, search.id, ordinal, store
                ).result_id,
            }
            for ordinal in (0, 1)
        ]

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        response = TestClient(app).post(
            f"/api/studio/research/projects/{project.id}/results/compare",
            json={"candidates": candidates},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    comparison = response.json()
    assert comparison["exclusions"] == []
    assert len(comparison["groups"]) == 1
    group = comparison["groups"][0]
    assert [row["identities"]["candidate"] for row in group["candidates"]] == [
        "candidate-configuration-0",
        "candidate-configuration-1",
    ]
    assert [row["net_return"] for row in group["candidates"]] == [0.1, 0.2]
    assert '"fees.maker":0.001' in group["dimensions"]["fee_identity"]


def test_http_candidate_comparison_excludes_fee_identity_mismatches(
    tmp_path: Path,
) -> None:
    database = tmp_path / "studio.sqlite3"
    project = _project("project-59-fee-mismatch")
    build = ResearchBuildProvenance(
        build_identity="build-59",
        source_revision="revision-59",
        source_status="clean",
        source_tree_identity="tree-59",
        dependency_lock_identity="lock-59",
        evidence_schema_identity="gridlab-run-evidence/v59",
        execution_identity="execution-59",
        execution={"selected_path": "canonical"},
        portable_reuse=True,
    )
    searches = [
        _search_job(
            project.id,
            job_id=f"search-59-fees-{index}",
            trials=[_computed_comparison_trial(0, 0.1 + index / 100)],
        )
        for index in range(2)
    ]
    for search, maker_fee in zip(searches, (0.001, 0.002), strict=True):
        search.preview = search.preview.model_copy(
            update={
                "benchmark_identity": None,
                "build_provenance": build,
                "fixed_parameters": {
                    "fees.maker": maker_fee,
                    "fees.taker": 0.001,
                    "initial_cash": 250.0,
                },
            }
        )
        search.identity = search.identity.model_copy(update={"benchmark": None})

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        candidates = []
        for search in searches:
            store.save_research_search_job(search)
            result = build_search_trial_result(project.id, search.id, 0, store)
            candidates.append({
                "job_id": search.id,
                "candidate_ordinal": 0,
                "result_id": result.result_id,
            })

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    try:
        response = TestClient(app).post(
            f"/api/studio/research/projects/{project.id}/results/compare",
            json={"candidates": candidates},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    comparison = response.json()
    assert comparison["groups"] == []
    assert len(comparison["exclusions"]) == 2
    assert len({
        item["dimensions"]["fee_identity"]
        for item in comparison["exclusions"]
    }) == 2
    assert all(
        "no compatible peer shares this candidate's fee_identity" in item["reasons"]
        for item in comparison["exclusions"]
    )


def test_generic_panel_endpoint_refuses_a_caller_supplied_candidate_binding(tmp_path: Path) -> None:
    database = tmp_path / "studio.sqlite3"
    binding = _binding().model_dump(mode="json")
    body = {
        "base": BacktestRequest().model_dump(mode="json"),
        "dataset_id": "dataset-btceur",
        "start": SELECTION_START.isoformat(),
        "end": SELECTION_END.isoformat(),
        "candidate_binding": binding,
    }

    def override_store():
        with SqliteStudioRunStore(database) as store:
            yield store

    app.dependency_overrides[studio_run_store] = override_store
    app.dependency_overrides[studio_production_panel_repository] = lambda: _StubArchives()
    try:
        response = TestClient(app).post("/api/studio/panel-robustness/jobs", json=body)
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 400
    assert "assigned only by the Results backend" in response.json()["detail"]


class _StubArchives:
    def get(self, *, refresh: bool = False) -> dict[str, Any]:
        del refresh
        return _archive()


def test_running_job_reports_progress_without_gates() -> None:
    evidence = _compose(_job(None, status="RUNNING")).robustness
    assert evidence.status == "running"
    assert evidence.progress == 40
    assert evidence.gates == []
    assert evidence.gate_outcome is None
