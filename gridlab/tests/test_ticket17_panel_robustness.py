"""Ticket 17 computed panel/regime/adverse evidence.

These tests exist because the previous implementation of this artifact was a
hardcoded fixture that no test caught. They are therefore written to fail if the
evidence ever stops being a measurement: it is not enough that fields exist and
have plausible shapes, so each test below ties a reported value to something the
engine actually did.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from importlib import import_module

import pytest

from gridlab.config.models import FillConfig, SlippageConfig
from gridlab.core.enums import OrderType, Side
from gridlab.core.models import Candle, Order
from gridlab.execution.fills import resolve_fill
from gridlab.execution.slippage import SlippageModel
from gridlab.research import adverse_execution
from gridlab.research.candidate_selection import select_candidates
from gridlab.research.execution_identity import execution_configuration_identity
from gridlab.research.panel_robustness import (
    EvidenceCancelled,
    PANEL_SYMBOLS,
    REQUIRED_MONTHS,
    label_months,
    panel_regime_adverse_evidence,
)
from gridlab.research.regime_classifiers import TrendParameters, VolatilityParameters

from ticket17_panel_fixture import candles, next_start, panel_base

pytestmark = pytest.mark.research_integrity
panel_robustness_module = import_module("gridlab.research.panel_robustness")
walk_forward_module = import_module("gridlab.research.walk_forward")


def _base(**spec: object) -> dict[str, object]:
    """The full declared panel: five symbols, each with a verified calendar.

    Deliberately *not* trimmed down. ``provenance.computed`` can only be true
    when every panel symbol is verified, so a fixture that short-changes the
    panel would make the central assertion of this file unreachable.
    """
    return panel_base(**spec)


def _concentration_cells(results: dict[str, float]) -> list[dict[str, object]]:
    return [
        {
            "cell": f"{trend}:{volatility}",
            "net_pnl": results.get(f"{trend}:{volatility}", 0.0),
            "source_execution_ids": ["test-fold-1"],
        }
        for trend in panel_robustness_module.REGIME_TRENDS
        for volatility in panel_robustness_module.REGIME_VOLATILITIES
    ]


@pytest.fixture(scope="module")
def evidence() -> dict:
    return panel_regime_adverse_evidence(_base())


@pytest.fixture(scope="module")
def tight_evidence() -> dict:
    """A band tight enough that every adverse assumption has something to bite."""
    return panel_regime_adverse_evidence(_base(grid={"levels": 12, "lower": 80.0, "upper": 130.0}))


def _strip_identities(artifact: dict) -> dict:
    """Remove every field that merely echoes the configuration back.

    A comparison that leaves these in can never fail, because the hashes differ
    whenever the input differs regardless of whether anything was *computed*
    from it. The rejected predecessor of this test did exactly that, and passed
    against an artifact that was a pure fixture underneath.
    """
    stripped = copy.deepcopy(artifact)
    stripped.pop("identity", None)
    stripped.pop("data_window_contracts", None)
    stripped["provenance"].pop("dataset_identities", None)
    stripped["provenance"].pop("execution_budget", None)
    for item in stripped["panel"]["symbol_results"]:
        for key in (
            "dataset_identity",
            "configuration_identity",
            "execution_configuration_identity",
        ):
            item.pop(key, None)
    for item in stripped["stress"]["settings"]:
        item.pop("execution_configuration_identity", None)
        item.pop("assumption", None)
    return stripped


# --- Provenance ----------------------------------------------------------


def test_ticket17_evidence_is_computed_not_fixture_backed(evidence: dict) -> None:
    provenance = evidence["provenance"]
    assert provenance["kind"] != "FIXTURE"
    assert provenance["computed"] is True, provenance["unverified_sections"]
    assert provenance["unverified_sections"] == []
    assert set(provenance["computed_sections"]) == set(provenance["required_sections"])
    assert evidence["execution_policy"]["fill_mode"] == "conservative"


def test_ticket17_reports_its_measured_execution_budget(evidence: dict) -> None:
    budget = evidence["provenance"]["execution_budget"]
    assert budget["measured_seconds"] > 0
    # The declared mode must follow the measurement, not a wish.
    expected = (
        "bounded_synchronous"
        if budget["measured_seconds"] <= budget["synchronous_budget_seconds"]
        else "durable_job_required"
    )
    assert budget["mode"] == expected
    assert budget["walk_forward_runs"] >= 1
    assert budget["fold_candidate_evaluation_runs"] == budget["walk_forward_runs"] * 4 * 2
    assert budget["fold_test_evaluation_runs"] == budget["walk_forward_runs"] * 4 * 3
    assert budget["producer_evaluation_runs"] == 1 + 4 * (
        1 + len(adverse_execution.STRESS_NAMES)
    )
    assert budget["engine_runs"] == (
        budget["fold_candidate_evaluation_runs"]
        + budget["fold_test_evaluation_runs"]
        + budget["producer_evaluation_runs"]
    )


def test_ticket133_coverage_counts_unique_classified_test_dates_not_exposure() -> None:
    executions = {
        "BTCEUR": [
            {
                "fold": 1,
                "source_execution_id": "test-execution-1",
                "test": {
                    "start": "2024-01-01T00:00:00+00:00",
                    "end_exclusive": "2024-02-02T00:00:00+00:00",
                },
                "test_records": [
                    {"timestamp": "2024-01-01T00:00:00+00:00"},
                    {"timestamp": "2024-01-01T12:00:00+00:00"},
                    {"timestamp": "2024-01-02T00:00:00+00:00"},
                    {"timestamp": "2024-02-01T00:00:00+00:00"},
                ],
            }
        ]
    }
    labels = {
        "BTCEUR": {
            (2024, 1): ("SIDEWAYS", "NORMAL"),
            (2024, 2): (None, None),
        }
    }

    observations, duplicates, unclassified = (
        panel_robustness_module._rolling_test_day_observations(executions, labels)
    )
    coverage = panel_robustness_module._rolling_regime_day_coverage(
        observations,
        proposed_symbol="BTCEUR",
        panel_symbols=("BTCEUR",),
    )
    cells = panel_robustness_module._regime_cells(
        observations,
        coverage,
        {(2024, 1): 10.0},
        {"2024-01-01": 2.0, "2024-01-02": 3.0},
        250.0,
        "BTCEUR",
    )
    sideways_normal = next(
        item for item in cells if item["cell"] == "SIDEWAYS:NORMAL"
    )
    coverage_cell = next(
        item
        for item in coverage["proposed_symbol"]["cells"]
        if item["cell"] == "SIDEWAYS:NORMAL"
    )

    assert [item["date"] for item in observations] == [
        "2024-01-01",
        "2024-01-02",
        "2024-02-01",
    ]
    assert len(duplicates) == 1
    assert unclassified == 1
    assert coverage_cell["classified_days"] == 2
    assert coverage_cell["passed"] is False
    assert sideways_normal["status"] == "INSUFFICIENT_COVERAGE"
    assert sideways_normal["realized_pnl"] == 10.0
    assert sideways_normal["net_pnl"] == 5.0
    assert sideways_normal["flow_adjusted_return"] is None
    assert sideways_normal["realized_only_flow_adjusted_return"] == pytest.approx(0.04)
    assert sideways_normal["coverage_passed"] is False


def test_ticket113_ticket17_uses_search_bound_candidates_for_fold_local_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = _base()
    symbol = str(base["symbol"])
    space = {"grid.levels": [10, 12]}
    base["panel_candidate_configurations"] = [
        {"grid.levels": 10},
        {"grid.levels": 12},
    ]
    base["panel_fold_selection_contract"] = {
        "candidate_configuration_identity": "search-selected-engine-config",
        "candidate_pool_result_independent": True,
        "search_family_identity": "search-family-59",
        "search_request_identity": "search-request-59",
        "search_dataset_identity": "search-dataset-59",
        "search_range_identity": "search-range-59",
        "search_range_start": "2018-09-01T00:00:00+00:00",
        "search_range_end_exclusive": "2018-10-01T00:00:00+00:00",
        "parameter_space_identity": "search-space-59",
        "candidate_configurations_identity": "search-candidates-59",
        "candidate_pool_source": "normalized_search_parameter_space/v1",
    }

    def deterministic_run(spec, *, include_trades=True, **_kwargs):
        level = spec.get("grid", {}).get("levels", 10)
        records = spec["data"]["records"]
        mean_close = sum(float(row["close"]) for row in records) / len(records)
        score = 1.0 if level == 12 else 0.0
        final_equity = 250.0 + level + mean_close / 100.0
        return {
            "metrics": {"deflated_sharpe": score, "max_drawdown": -0.01},
            "final_equity": final_equity,
            "trades": [],
        }

    monkeypatch.setattr(walk_forward_module, "run_backtest", deterministic_run)
    result = panel_robustness_module._panel_symbol_result(
        base,
        symbol,
        panel_robustness_module._records(base, symbol),
        space,
    )

    assert result["status"] == "VERIFIED"
    walk_forward = result["walk_forward"]
    assert walk_forward["methodology"]["schema"] == "walk-forward-methodology/v2"
    assert walk_forward["summary"]["gates"]["rolling_primary"]["positive_quarters"]["required"] == 3
    assert (
        walk_forward["summary"]["gates"]["expanding_sensitivity"]["positive_quarters"]["required"]
        == 3
    )
    assert walk_forward["methodology"]["independent_oos_evidence"]["eligible"] is True
    assert (
        walk_forward["methodology"]["selection_policy"]["candidate_source"]
        == (base["panel_fold_selection_contract"]["candidate_pool_source"])
    )
    assert (
        walk_forward["methodology"]["development_search"]["family_identity"] == "search-family-59"
    )
    assert all(
        fold["selected_params"] == {"grid.levels": 12}
        for fold in walk_forward["rolling_primary"]["folds"]
    )
    assert all(
        fold["selection"]["classification"] == "genuine_fold_local_parameter_selection"
        and fold["selection"]["candidate_count"] == 2
        and fold["selection"]["candidate_evaluations"][0]["parameters"] == {"grid.levels": 12}
        for fold in walk_forward["rolling_primary"]["folds"]
    )
    assert (
        walk_forward["methodology"]["frozen_candidate_exposure"]["direct_interval_overlap_count"]
        == 1
    )
    assert (
        walk_forward["methodology"]["frozen_candidate_exposure"][
            "retrospective_selection_exposure_count"
        ]
        == 4
    )

    # A non-proposed panel symbol must calibrate each rolling grid from that
    # fold's training records, not from discarded early development history.
    panel_symbol = next(item for item in PANEL_SYMBOLS if item != symbol)
    original = copy.deepcopy(panel_robustness_module._records(base, symbol))
    changed = copy.deepcopy(original)
    first_months = sorted({str(row["timestamp"])[:7] for row in changed})[:3]
    for row in (item for item in changed if str(item["timestamp"])[:7] in first_months):
        for field in ("open", "high", "low", "close"):
            row[field] = float(row[field]) * 2
    before = panel_robustness_module._panel_symbol_result(base, panel_symbol, original, space)
    after = panel_robustness_module._panel_symbol_result(base, panel_symbol, changed, space)
    assert before["status"] == after["status"] == "VERIFIED"
    from gridlab.research.methodology import _valid_rolling_folds

    assert (
        _valid_rolling_folds(
            before["walk_forward"]["rolling_primary"]["folds"],
            before["walk_forward"]["methodology"],
            before["walk_forward"]["data_window_contract"],
        )[0]
        is True
    )
    forged = copy.deepcopy(before["walk_forward"]["rolling_primary"]["folds"])
    forged[0]["selection"]["fold_configuration"]["grid"]["lower"] *= 0.5
    assert (
        "calibration changes undeclared assumptions"
        in _valid_rolling_folds(
            forged,
            before["walk_forward"]["methodology"],
            before["walk_forward"]["data_window_contract"],
        )[1]
    )
    default_grid = copy.deepcopy(base)
    default_grid.pop("grid", None)
    default_result = panel_robustness_module._panel_symbol_result(
        default_grid, symbol, panel_robustness_module._records(default_grid, symbol), space
    )
    assert default_result["status"] == "VERIFIED"
    assert all(
        fold["selection"]["fold_calibration"] == "training_first_close_margin_10pct/v1"
        for fold in default_result["walk_forward"]["rolling_primary"]["folds"]
    )
    for left, right in zip(
        before["walk_forward"]["rolling_primary"]["folds"][1:],
        after["walk_forward"]["rolling_primary"]["folds"][1:],
    ):
        assert left["selection"]["fold_configuration"] == right["selection"]["fold_configuration"]
        assert (
            left["selection"]["selected_configuration_identity"]
            == right["selection"]["selected_configuration_identity"]
        )
        assert left == right


def test_ticket17_supports_progress_and_cancellation() -> None:
    stages: list[tuple[str, float]] = []

    with pytest.raises(EvidenceCancelled):
        panel_regime_adverse_evidence(
            _base(),
            progress=lambda stage, fraction: stages.append((stage, fraction)),
            should_cancel=lambda: len(stages) >= 2,
        )
    assert stages, "cancellation must not prevent progress being reported"
    assert any("candidate" in stage for stage, _fraction in stages), (
        "cancellation should be checked inside fold-local candidate evaluation"
    )


# --- The defect this ticket exists to fix --------------------------------


def test_ticket17_evidence_depends_on_strategy_configuration(
    evidence: dict, tight_evidence: dict
) -> None:
    """Two materially different strategies must produce different evidence.

    This is the direct inverse of the assertion Stage 1 used to pin the fixture
    defect in place, and it compares the artifacts with every configuration
    echo removed so it cannot pass on hash differences alone.
    """
    assert _strip_identities(evidence) != _strip_identities(tight_evidence)
    assert (
        evidence["economics"]["positive_realized_paired_cycle_evidence"]["value"]
        != tight_evidence["economics"]["positive_realized_paired_cycle_evidence"]["value"]
    )
    assert (
        evidence["economics"]["positive_realized_paired_cycle_evidence"]["cycles"]
        != tight_evidence["economics"]["positive_realized_paired_cycle_evidence"]["cycles"]
    )


def test_ticket17_regime_cells_trace_to_rolling_test_evidence(evidence: dict) -> None:
    """Every cell must use the dated, independently executed test-fold scope."""
    proposed_symbol = evidence["panel"]["proposed_symbol"]
    proposed_executions = [
        item
        for item in evidence["rolling_test_attribution"]["source_executions"]
        if item["symbol"] == proposed_symbol
    ]
    proposed_execution_ids = {
        item["source_execution_id"] for item in proposed_executions
    }
    coverage_by_cell = {
        item["cell"]: item
        for item in evidence["regimes"]["coverage"]["proposed_symbol"]["cells"]
    }

    assert len(proposed_execution_ids) == 4
    assert evidence["regimes"]["scope"] == "development_rolling_primary_test_folds"
    assert evidence["concentration"]["scope"] == "development_rolling_primary_test_folds"
    assert set(evidence["concentration"]["source_execution_ids"]) == proposed_execution_ids
    for cell in evidence["regimes"]["cells"]:
        coverage = coverage_by_cell[cell["cell"]]
        assert cell["scope"] == "development_rolling_primary_test_folds"
        assert cell["calendar_days"] == coverage["classified_days"]
        assert cell["source_execution_ids"] == coverage["source_execution_ids"]
        assert set(cell["source_execution_ids"]) <= proposed_execution_ids
        assert cell["realized_only_flow_adjusted_return"] == pytest.approx(
            cell["realized_pnl"] / evidence["economics"]["proposed_symbol_rolling_result"][
                "denominator_per_fold"
            ]
        )
        if cell["status"] == "VERIFIED":
            assert cell["flow_adjusted_return"] == pytest.approx(
                cell["realized_only_flow_adjusted_return"]
            )
        else:
            assert cell["flow_adjusted_return"] is None


# --- Gates can fail ------------------------------------------------------


def test_ticket17_every_gate_can_fail() -> None:
    """A gate that cannot fail is decoration, not a gate.

    A band that never contains the market cannot trade, so every economic gate
    must report failure rather than fall through to a default pass.
    """
    starved = panel_regime_adverse_evidence(_base(grid={"levels": 4, "lower": 1.0, "upper": 2.0}))
    gates = starved["gates"]
    assert gates["positive_regime_cells"]["passed"] is False
    assert gates["sideways_aggregate"]["passed"] is False
    assert starved["panel"]["breadth_rule"]["passed"] is False
    assert starved["economics"]["positive_realized_paired_cycle_evidence"]["cycles"] == 0


def test_ticket17_concentration_gate_reports_real_symbol_and_interval_shares(
    evidence: dict,
) -> None:
    concentration = evidence["concentration"]
    diagnostics = concentration["diagnostics"]
    for key in ("max_symbol_share", "max_interval_share"):
        share = diagnostics[key]
        assert share is None or 0.0 <= share <= 1.0
    # The two shares are computed over different populations (panel symbols
    # versus calendar months), so reporting one as the other is the defect.
    if diagnostics["contributing_intervals"] > 1 and diagnostics["contributing_symbols"] > 1:
        assert diagnostics["max_symbol_share"] != diagnostics["max_interval_share"]
    assert isinstance(concentration["passed"], bool)
    assert concentration["gate_id"] == (
        panel_robustness_module.TICKET17_CONCENTRATION_GATE_ID
    )


@pytest.mark.parametrize(
    ("results", "expected_status", "expected_share"),
    [
        (
            {"DOWNTREND:LOW": 80.0, "SIDEWAYS:LOW": 10.0, "UPTREND:LOW": 10.0},
            "FAILED",
            0.8,
        ),
        (
            {"DOWNTREND:LOW": 40.0, "SIDEWAYS:LOW": 30.0, "UPTREND:LOW": 30.0},
            "PASSED",
            0.4,
        ),
        (
            {"DOWNTREND:LOW": 70.0, "SIDEWAYS:LOW": 20.0, "UPTREND:LOW": 10.0},
            "PASSED",
            0.7,
        ),
    ],
)
def test_ticket134_concentration_uses_positive_cell_net_results_and_exact_boundary(
    results: dict[str, float], expected_status: str, expected_share: float
) -> None:
    evidence = panel_robustness_module._positive_regime_cell_concentration(
        _concentration_cells(results),
        quote_asset="EUR",
        source_execution_ids=["test-fold-1"],
        diagnostics={
            "max_symbol_share": 0.99,
            "max_interval_share": 0.98,
            "contributing_symbols": 1,
            "contributing_intervals": 1,
        },
    )

    assert evidence["gate_id"] == (
        "ticket17-positive-regime-cell-net-result-share/v1"
    )
    assert evidence["scope"] == "development_rolling_primary_test_folds"
    assert evidence["units"] == {"net_result": "EUR", "share": "fraction"}
    assert evidence["denominator"] == pytest.approx(100.0)
    assert evidence["share"] == pytest.approx(expected_share)
    assert evidence["status"] == expected_status
    assert evidence["passed"] is (expected_status == "PASSED")


def test_ticket134_negative_cells_do_not_reduce_positive_denominator() -> None:
    evidence = panel_robustness_module._positive_regime_cell_concentration(
        _concentration_cells(
            {
                "DOWNTREND:LOW": 70.0,
                "SIDEWAYS:LOW": 20.0,
                "UPTREND:LOW": 10.0,
                "DOWNTREND:HIGH": -1_000.0,
            }
        ),
        quote_asset="EUR",
        source_execution_ids=["test-fold-1"],
        diagnostics={},
    )

    assert evidence["denominator"] == pytest.approx(100.0)
    assert evidence["numerator"] == pytest.approx(70.0)
    assert evidence["share"] == pytest.approx(0.7)
    assert evidence["passed"] is True


def test_ticket134_symbol_and_month_shares_are_non_gating_diagnostics() -> None:
    cells = _concentration_cells(
        {"DOWNTREND:LOW": 40.0, "SIDEWAYS:LOW": 30.0, "UPTREND:LOW": 30.0}
    )
    first = panel_robustness_module._positive_regime_cell_concentration(
        cells,
        quote_asset="EUR",
        source_execution_ids=["test-fold-1"],
        diagnostics={"max_symbol_share": 0.99, "max_interval_share": 0.98},
    )
    second = panel_robustness_module._positive_regime_cell_concentration(
        cells,
        quote_asset="EUR",
        source_execution_ids=["test-fold-1"],
        diagnostics={"max_symbol_share": 0.01, "max_interval_share": 0.02},
    )

    assert first["diagnostics"] != second["diagnostics"]
    assert (first["status"], first["share"], first["passed"]) == (
        second["status"],
        second["share"],
        second["passed"],
    )


def test_ticket134_no_positive_cell_result_is_insufficient_and_nonpassing() -> None:
    evidence = panel_robustness_module._positive_regime_cell_concentration(
        _concentration_cells({"DOWNTREND:LOW": -1.0}),
        quote_asset="EUR",
        source_execution_ids=["test-fold-1"],
        diagnostics={},
    )

    assert evidence["denominator"] == 0.0
    assert evidence["numerator"] == 0.0
    assert evidence["share"] is None
    assert evidence["status"] == "INSUFFICIENT_POSITIVE_RESULT"
    assert evidence["passed"] is False


# --- Fail-closed coverage ------------------------------------------------


def test_ticket17_incomplete_symbol_coverage_fails_closed() -> None:
    base = panel_base()
    panel_data = {
        symbol: {"kind": "dataframe", "records": candles(index + 1, bars=30)}
        for index, symbol in enumerate(PANEL_SYMBOLS)
    }
    base["panel_data"] = panel_data
    base["data"] = panel_data[base["symbol"]]  # type: ignore[index]

    artifact = panel_regime_adverse_evidence(base)

    assert artifact["provenance"]["computed"] is False
    assert "panel.symbol_results" in artifact["provenance"]["unverified_sections"]
    for item in artifact["panel"]["symbol_results"]:
        assert item["status"] == "INSUFFICIENT_COVERAGE"
        assert "development months" in item["reason"]
        assert item["flow_adjusted_return"] is None
    assert artifact["panel"]["breadth_rule"]["passed"] is False


def test_ticket17_unobserved_regime_cells_are_reported_not_filled(evidence: dict) -> None:
    cells = evidence["regimes"]["cells"]
    assert len(cells) == 9
    for cell in cells:
        if cell["status"] == "INSUFFICIENT_COVERAGE":
            assert cell["flow_adjusted_return"] is None
            assert cell["risk"]["max_drawdown"] is None
            assert cell["reason"]
    assert evidence["regimes"]["coverage_complete"] == (
        evidence["regimes"]["observed_cells"] == len(cells)
    )
    assert (
        evidence["gates"]["regime_coverage_complete"]["passed"]
        == evidence["regimes"]["coverage_complete"]
    )


def test_ticket17_resampled_calendar_gaps_fail_regime_coverage_without_downgrading_provenance() -> (
    None
):
    base = panel_base()
    proposed = str(base["symbol"])
    calendar = {
        "coverage_complete": False,
        "coverage_note": "resampled 1d calendar contains missing bucket(s): 2020-01-15T00:00:00+00:00",
    }
    base["panel_data"][proposed]["calendar"] = calendar
    base["data"]["calendar"] = dict(calendar)

    artifact = panel_regime_adverse_evidence(base)

    assert artifact["provenance"]["computed"] is True
    assert artifact["regimes"]["calendar_coverage_complete"] is False
    assert artifact["regimes"]["coverage_complete"] is False
    assert "missing bucket" in artifact["regimes"]["coverage_note"]
    assert artifact["gates"]["regime_coverage_complete"]["passed"] is False


def test_ticket17_missing_proposed_symbol_data_raises() -> None:
    base = panel_base()
    base["panel_data"] = {}
    base["data"] = {"kind": "dataframe", "records": []}
    with pytest.raises(ValueError, match="proposed symbol"):
        panel_regime_adverse_evidence(base)


def test_ticket17_missing_production_window_for_proposed_symbol_returns_incomplete_artifact() -> (
    None
):
    base = panel_base()
    proposed = str(base["symbol"])
    missing = {
        "kind": "dataframe",
        "records": [],
        "status": "INSUFFICIENT_COVERAGE",
        "reason": (
            "verified local production coverage does not contain the required "
            f"{REQUIRED_MONTHS}-month window"
        ),
        "calendar": {
            "coverage_complete": False,
            "coverage_note": "verified local production coverage does not contain the required window",
            "missing_bucket_starts": [],
            "dropped_partial_bucket_start": None,
        },
    }
    base["panel_data"][proposed] = missing
    base["data"] = copy.deepcopy(missing)

    artifact = panel_regime_adverse_evidence(base)

    assert artifact["provenance"]["computed"] is False
    assert artifact["provenance"]["kind"] == "INCOMPLETE"
    assert set(artifact["provenance"]["unverified_sections"]) == {
        "adaptation",
        "concentration",
        "economics",
        "gates",
        "invariants",
        "panel.symbol_results",
        "regimes.cells",
        "rolling_test_attribution",
        "diagnostics.whole_development_replay",
        "stress",
    }
    assert artifact["panel"]["breadth_rule"]["passed"] is False
    assert artifact["regimes"]["coverage_note"].startswith(
        "verified local production coverage does not contain"
    )
    assert artifact["stress"]["combined"]["positive"] is False


def test_ticket17_equal_base_and_quote_assets_fail_closed() -> None:
    base = panel_base()
    base["panel_contract"]["asset_metadata"]["BTCEUR"] = {
        "base_asset": "BTC",
        "quote_asset": "BTC",
    }

    artifact = panel_regime_adverse_evidence(base)

    assert artifact["provenance"]["computed"] is False
    assert "panel.symbol_results" in artifact["provenance"]["unverified_sections"]
    proposed = next(
        item for item in artifact["panel"]["symbol_results"] if item["symbol"] == "BTCEUR"
    )
    assert proposed["status"] == "UNVERIFIED_ASSET_IDENTITY"


# --- No lookahead --------------------------------------------------------


def test_ticket17_regime_labels_are_past_only() -> None:
    """Appending genuinely later candles must not move a single earlier label."""
    history = candles(3)
    before = label_months(history)

    # The appended candles must *continue* the calendar. Restarting it would
    # re-label the same months and the test would prove nothing.
    future = candles(
        99,
        bars=60,
        start=next_start(history),
        start_price=float(history[-1]["close"]) * 3.0,
    )
    after = label_months(history + future)

    assert before, "the fixture must produce labels for this test to mean anything"
    assert any(label != (None, None) for label in before.values())
    for month, label in before.items():
        assert after[month] == label, f"label for {month} changed when future candles arrived"


def test_ticket17_regime_labels_use_the_declared_classifiers(evidence: dict) -> None:
    identities = evidence["regimes"]["threshold_identities"]
    assert identities["trend"] == TrendParameters().as_identity()
    assert identities["volatility"] == VolatilityParameters().as_identity()
    assert identities["trend"]["classifier"] == "ema-slope-v1"
    assert identities["volatility"]["classifier"] == "expanding-quantile-v1"


def test_ticket17_regime_cells_stay_separate_from_adaptation_states(evidence: dict) -> None:
    cell_names = {cell["cell"] for cell in evidence["regimes"]["cells"]}
    state_names = {state["state"] for state in evidence["adaptation"]["states"]}
    assert not cell_names & state_names
    assert evidence["regimes"]["analytical_cells_separate_from_adaptation_states"] is True
    assert evidence["adaptation"]["states_are_separate_from_regime_cells"] is True


# --- Adverse execution ---------------------------------------------------


def test_ticket17_every_stress_setting_changes_the_execution_path(evidence: dict) -> None:
    settings = {item["name"]: item for item in evidence["stress"]["settings"]}
    assert set(settings) == set(adverse_execution.STRESS_NAMES)
    for name, item in settings.items():
        assert item["changed_execution_path"] is True, f"{name} never bound"
    assert evidence["stress"]["settings_without_execution_change"] == []
    assert evidence["stress"]["every_setting_changed_execution_path"] is True


def test_ticket17_stress_settings_produce_distinct_results(tight_evidence: dict) -> None:
    """Each setting must move the outcome, and no two may move it identically.

    A tight band over a gapped series is where every assumption bites, so this
    is the fixture that proves the settings are real rather than decorative.
    """
    settings = tight_evidence["stress"]["settings"]
    baseline = settings[0]["baseline_result"]
    results = {item["name"]: item["result"] for item in settings}
    for name, value in results.items():
        assert value != baseline, f"{name} left the result identical to the baseline"
    assert len(set(results.values())) == len(results)
    assert tight_evidence["stress"]["settings_without_result_change"] == []


def test_ticket17_stress_results_are_not_derived_from_the_baseline(tight_evidence: dict) -> None:
    """Stress results must come from their own runs, not a haircut on one number."""
    settings = tight_evidence["stress"]["settings"]
    baseline = settings[0]["baseline_result"]
    assert baseline
    ratios = {round(item["result"] / baseline, 6) for item in settings}
    assert len(ratios) > 1, "every stress result is the same multiple of the baseline"


def test_ticket17_stress_runs_report_their_own_ledgers(tight_evidence: dict) -> None:
    counts = {
        item["name"]: item["completed_cycles"] for item in tight_evidence["stress"]["settings"]
    }
    assert len(set(counts.values())) > 1, "no setting changed which cycles completed"


def test_ticket17_stress_assumptions_are_declared(evidence: dict) -> None:
    for item in evidence["stress"]["settings"]:
        assumption = item["assumption"]
        assert assumption["description"]
        assert item["changed_execution_configuration"] or assumption["replay_inputs_transformed"]
        if item["name"] in {"latency", "combined"}:
            assert assumption["transform_identity"].startswith("sha256:")


@pytest.mark.parametrize("name", ["latency", "combined"])
@pytest.mark.parametrize(
    ("side", "open_price"),
    [(Side.BUY, 90.0), (Side.SELL, 110.0)],
)
def test_latency_stress_cannot_gap_fill_from_an_open_outside_its_transformed_range(
    name: str, side: Side, open_price: float
) -> None:
    source = [
        {
            "timestamp": "2025-01-01T00:00:00+00:00",
            "open": open_price,
            "high": 120.0,
            "low": 80.0,
            "close": 100.0,
            "volume": 10.0,
        }
    ]
    _, transformed = adverse_execution.TRANSFORMS[name]({}, source)
    row = transformed[0]
    candle = Candle(
        datetime(2025, 1, 1, tzinfo=timezone.utc),
        row["open"],
        row["high"],
        row["low"],
        row["close"],
        row["volume"],
        index=0,
    )
    order = Order("T", side, OrderType.LIMIT, 1.0, price=100.0)
    fill_config = FillConfig()
    slippage = SlippageModel(SlippageConfig())
    fill = resolve_fill(order, candle, fill_config, slippage, market_ref_price=100.0)
    original = source[0]
    baseline = Candle(
        candle.timestamp,
        original["open"],
        original["high"],
        original["low"],
        original["close"],
        original["volume"],
        index=0,
    )
    baseline_fill = resolve_fill(order, baseline, fill_config, slippage, market_ref_price=100.0)

    assert fill.filled
    assert candle.low <= candle.open <= candle.high
    if side is Side.BUY:
        assert candle.low <= fill.price <= candle.high
        assert fill.price >= baseline_fill.price
    else:
        assert candle.low <= fill.price <= candle.high
        assert fill.price <= baseline_fill.price


def test_adverse_range_transforms_are_deterministic_and_preserve_valid_ohlc() -> None:
    from random import Random

    rows = [
        {"open": 150.0, "high": 160.0, "low": 80.0, "close": 100.0, "volume": 1.0},
        {"open": 50.0, "high": 120.0, "low": 40.0, "close": 100.0, "volume": 1.0},
        {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1.0},
        {"open": 1e250, "high": 1.1e250, "low": 0.9e250, "close": 1e250, "volume": 1.0},
    ]
    random = Random(100)
    for _ in range(64):
        close = random.uniform(1.0, 10_000.0)
        low = random.uniform(0.01, close)
        high = random.uniform(close, close * 2.0)
        rows.append(
            {
                "open": random.uniform(low, high),
                "high": high,
                "low": low,
                "close": close,
                "volume": random.uniform(0.0, 100.0),
            }
        )

    first = adverse_execution._compressed_range_records(rows)
    second = adverse_execution._compressed_range_records(rows)

    assert first == second
    assert all(row["low"] <= row["open"] <= row["high"] for row in first)
    assert all(row["low"] <= row["close"] <= row["high"] for row in first)


def test_adverse_transform_identity_binds_parameters_and_transformed_records() -> None:
    records = [{"open": 90.0, "high": 120.0, "low": 80.0, "close": 100.0, "volume": 10.0}]

    first = adverse_execution.assumption_of("latency", {}, records)
    repeated = adverse_execution.assumption_of("latency", {}, records)
    changed = adverse_execution.assumption_of("latency", {}, [{**records[0], "close": 101.0}])

    assert first["transform_identity"].startswith("sha256:")
    assert first["transform_identity"] == repeated["transform_identity"]
    assert first["transform_identity"] != changed["transform_identity"]
    assert "transformed open is clamped into the compressed high/low range" in first["description"]


def test_ticket17_rejects_optimistic_fill_mode() -> None:
    with pytest.raises(ValueError, match="conservative"):
        panel_regime_adverse_evidence({"fill": {"mode": "optimistic"}})


def test_ticket17_incomplete_artifact_still_records_effective_fill_mode() -> None:
    artifact = panel_regime_adverse_evidence(
        {
            "symbol": "TEST",
            "panel_data": {"TEST": {"kind": "dataframe", "records": []}},
        }
    )

    assert artifact["provenance"]["computed"] is False
    assert artifact["execution_policy"]["fill_mode"] == "conservative"
    assert artifact["provenance"]["required_gate_manifest"] == [
        dict(gate) for gate in panel_robustness_module.REQUIRED_HARD_GATE_MANIFEST
    ]
    assert artifact["identity"]["execution_configuration_identity"] == (
        execution_configuration_identity(
            {"symbol": "TEST", "fill": {"mode": "conservative"}},
            development_dataset_identity=None,
        )
    )


# --- Invariants ----------------------------------------------------------


def test_ticket17_invariants_state_what_they_checked(evidence: dict) -> None:
    invariants = evidence["invariants"]
    required_checks = {"accounting", "inventory", "cycles", "fees", "replay", "safety"}
    assert required_checks <= set(invariants)
    assert invariants["scope"] == "development_rolling_primary_test_folds"
    assert invariants["source_execution_ids"]
    assert len(invariants["folds"]) == 4
    assert {
        item["source_execution_id"] for item in invariants["folds"]
    } == set(invariants["source_execution_ids"])
    for name in required_checks:
        item = invariants[name]
        assert item["checked"], f"{name} does not say what it verified"
        assert isinstance(item["passed"], bool)


def test_ticket17_replay_invariant_reflects_engine_determinism(evidence: dict) -> None:
    assert evidence["invariants"]["replay"]["passed"] is True


# --- Attribution ---------------------------------------------------------


def test_ticket17_keeps_buy_and_hold_separate_from_realized_grid_economics(
    evidence: dict,
) -> None:
    economics = evidence["economics"]
    assert economics["buy_and_hold_base_appreciation"]["attribution"] == "benchmark_only"
    assert (
        economics["buy_and_hold_base_appreciation"]["value"]
        != economics["positive_realized_paired_cycle_evidence"]["value"]
    )
    assert economics["positive_realized_paired_cycle_evidence"]["separate_gate"] is True


def test_ticket17_preserves_rolling_and_expanding_fold_evidence(evidence: dict) -> None:
    symbol = next(
        item
        for item in evidence["panel"]["symbol_results"]
        if item["symbol"] == evidence["panel"]["proposed_symbol"]
    )
    walk_forward = symbol["walk_forward"]

    assert walk_forward["selection"]["primary_path"] == "rolling_primary"
    assert walk_forward["selection"]["expanding_influences_primary"] is False
    assert walk_forward["development"]["dataset_identity"] == symbol["dataset_identity"]
    assert walk_forward["development"]["start"]
    assert walk_forward["development"]["end_exclusive"]

    for path, key in (
        ("rolling_primary", "rolling_primary"),
        ("expanding_sensitivity", "expanding_sensitivity"),
    ):
        result_path = walk_forward[path]
        folds = result_path["folds"]
        assert len(folds) == symbol["total_folds"]
        assert result_path["summary"] == walk_forward["summary"][key]
        assert result_path["gates"] == walk_forward["summary"]["gates"][key]
        assert isinstance(result_path["failure_reasons"], list)
        for fold in folds:
            assert fold["path"] == path
            assert fold["training"]["start"] < fold["training"]["end_exclusive"]
            assert fold["test"]["start"] < fold["test"]["end_exclusive"]
            assert fold["reset_proof"]["cross_fold_state_carried"] is False
            assert fold["configuration_identity"]
            assert fold["allocation_denominator"]["value"] == 250
            assert fold["results"]["fees_paid"] >= 0
            assert "flow_adjusted_return" in fold["results"]
            assert "completed_cycles" in fold["results"]
            assert fold["gate_reasons"]


def test_ticket17_flow_adjusted_denominator_matches_the_allocation(evidence: dict) -> None:
    flow = evidence["economics"]["flow_adjusted_total_result"]
    assert flow["per_symbol_allocation"] == 250.0
    assert flow["denominator"] == flow["per_symbol_allocation"] * max(flow["verified_symbols"], 1)


def test_ticket17_panel_aggregation_does_not_compound_reset_fold_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = panel_base()

    monkeypatch.setattr(
        walk_forward_module, "grid_search", lambda *args, **kwargs: [{"params": {}}]
    )
    monkeypatch.setattr(
        walk_forward_module,
        "run_backtest",
        lambda *args, **kwargs: {
            "metrics": {"max_drawdown": 0.0},
            "final_equity": 750.0,
            "trades": [],
        },
    )
    monkeypatch.setattr(
        panel_robustness_module,
        "_run",
        lambda spec, **_kwargs: {
            "metrics": {"total_return": 0.1, "final_equity": 260.0, "max_drawdown": -0.1},
            "trades": [],
            "benchmarks": {"buy_and_hold": {"total_return": 0.05}},
        },
    )

    def _synthetic_stress(*args, **kwargs) -> list[dict[str, object]]:
        return [
            {
                "name": name,
                "assumption": {
                    "description": f"synthetic {name}",
                    "replay_inputs_transformed": True,
                },
                "execution_configuration_identity": f"execution/v1:{name}",
                "changed_execution_configuration": False,
                "changed_replay_inputs": True,
                "changed_execution_path": True,
                "changed_result": True,
                "baseline_result": 0.1,
                "result": 0.1 - index * 0.01,
                "drawdown": -0.1,
                "within_risk": True,
                "terminal_stop": False,
                "completed_cycles": index,
            }
            for index, name in enumerate(adverse_execution.STRESS_NAMES, start=1)
        ]

    monkeypatch.setattr(panel_robustness_module, "_stress", _synthetic_stress)

    artifact = panel_regime_adverse_evidence(base)

    verified = [
        item for item in artifact["panel"]["symbol_results"] if item["status"] == "VERIFIED"
    ]
    assert len(verified) == len(PANEL_SYMBOLS)
    assert all(item["flow_adjusted_return"] == pytest.approx(8.0) for item in verified)
    assert all(item["expanding_return"] == pytest.approx(8.0) for item in verified)
    assert artifact["economics"]["flow_adjusted_total_result"]["value"] == pytest.approx(40.0)
    assert artifact["economics"]["flow_adjusted_total_result"]["value"] < 100.0


def test_ticket133_positive_full_development_diagnostic_cannot_offset_test_fold_losses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = panel_base()
    monkeypatch.setattr(
        walk_forward_module, "grid_search", lambda *args, **kwargs: [{"params": {}}]
    )

    def losing_test_run(spec, **_kwargs):
        records = spec["data"]["records"]
        return {
            "metrics": {
                "total_return": -0.2,
                "final_equity": 200.0,
                "max_drawdown": -0.1,
                "fees_paid": 0.0,
            },
            "final_equity": 200.0,
            "fees_paid": 0.0,
            "trades": [],
            "paired_cycles": [],
            "paired_cycle_provenance": {
                "available": True,
                "source": "canonical-allocation-projection/v1",
                "identity": "synthetic-test-cycle-ledger",
                "count": 0,
            },
            "full_equity_observations": [
                {"timestamp": row["timestamp"], "equity": 200.0}
                for row in records
            ],
        }

    def positive_diagnostic_or_matching_test_replay(spec, **_kwargs):
        records = spec["data"]["records"]
        full_development = len(records) > 20
        result = 0.6 if full_development else -0.2
        equity = 400.0 if full_development else 200.0
        return {
            "metrics": {
                "total_return": result,
                "final_equity": equity,
                "max_drawdown": -0.05,
                "fees_paid": 0.0,
            },
            "final_equity": equity,
            "fees_paid": 0.0,
            "trades": [],
            "paired_cycles": [],
            "paired_cycle_provenance": {
                "available": True,
                "source": "canonical-allocation-projection/v1",
                "identity": "synthetic-diagnostic-cycle-ledger",
                "count": 0,
            },
            "benchmarks": {"buy_and_hold": {"total_return": 0.05}},
        }

    monkeypatch.setattr(walk_forward_module, "run_backtest", losing_test_run)
    monkeypatch.setattr(
        panel_robustness_module,
        "_run",
        positive_diagnostic_or_matching_test_replay,
    )

    def synthetic_stress(spec, _records, baseline, **_kwargs):
        baseline_return = float(baseline["metrics"]["total_return"])
        return [
            {
                "name": name,
                "assumption": {"description": f"synthetic {name}"},
                "execution_configuration_identity": f"stress:{spec['symbol']}:{name}",
                "changed_execution_configuration": True,
                "changed_replay_inputs": True,
                "changed_execution_path": True,
                "changed_result": True,
                "baseline_result": baseline_return,
                "result": baseline_return - 0.01,
                "drawdown": -0.1,
                "within_risk": True,
                "terminal_stop": False,
                "completed_cycles": 0,
            }
            for name in adverse_execution.STRESS_NAMES
        ]

    monkeypatch.setattr(panel_robustness_module, "_stress", synthetic_stress)

    artifact = panel_regime_adverse_evidence(base)

    assert artifact["diagnostics"]["whole_development_replay"][
        "flow_adjusted_return"
    ] == pytest.approx(0.6)
    assert artifact["diagnostics"]["whole_development_replay"][
        "eligible_for_candidate_gates"
    ] is False
    assert artifact["economics"]["proposed_symbol_rolling_result"]["value"] == pytest.approx(
        -0.8
    )
    assert artifact["economics"]["proposed_symbol_rolling_result"]["folds"] == 4
    assert artifact["regimes"]["coverage"]["proposed_symbol"]["passed"] is False
    assert any(
        cell["status"] == "INSUFFICIENT_COVERAGE"
        for cell in artifact["regimes"]["cells"]
    )
    assert artifact["evidence_scope"]["final_promotion_status"] == "NOT_EVALUATED"
    assert all(
        item["reset_proof"]["cross_fold_state_carried"] is False
        for item in artifact["rolling_test_attribution"]["source_executions"]
        if item["symbol"] == base["symbol"]
    )


def _btc_scale_mismatched_base() -> dict[str, object]:
    """A caller-declared grid calibrated for BTCEUR's own (thousands-of-EUR)
    price, exactly as ``tools/run_ticket46_fullscale_verification.py`` builds it
    for the proposed panel symbol.
    """
    return {
        "symbol": "BTCEUR",
        "initial_cash": 250.0,
        "bootstrap": {"base_fraction": 0.5, "side": "LONG"},
        "grid": {
            "levels": 12,
            "lower": 21064.5,
            "upper": 67301.14,
            "spacing": "arithmetic",
            "direction": "neutral",
            "stop_loss_frac": 0.12,
        },
        "sizing": {"mode": "fixed_quote", "value": 20.0},
        "fees": {"maker": 0.001, "taker": 0.001},
        "fill": {"mode": "conservative", "fill_on_touch": True},
    }


def test_ticket51_reusing_a_foreign_symbols_grid_bounds_reproduces_the_old_defect() -> None:
    """Reproduces the Ticket 51 defect directly through the real engine.

    Feeding a sub-1-EUR symbol the *unscaled* grid bounds calibrated for
    BTCEUR leaves ``StopTakeExit.stop_take_prices``'s static stop level
    (``plan.lower * (1 - stop_loss_frac)``) thousands of times above anything
    the symbol actually trades. Because ``fills._resolve_stop`` triggers a SELL
    stop whenever ``candle.low <= stop`` and then fills it *at that configured
    stop price*, the very first bar closes the bootstrap position at a wildly
    fictitious price — this is the exact single-fold mechanism behind the
    reported ~15,000x XRPEUR / ~23,000x ADAEUR per-fold magnitudes, not a
    shape-only assertion.
    """
    from gridlab.api.facade import run_backtest

    base = _btc_scale_mismatched_base()
    records = candles(1, start_price=0.35, step_days=1, bars=90)
    unfixed_spec = dict(base)
    unfixed_spec["symbol"] = "XRPEUR"
    unfixed_spec["data"] = {"kind": "dataframe", "records": records}

    result = run_backtest(unfixed_spec, include_trades=True)
    flow_return = (result["metrics"]["final_equity"] - base["initial_cash"]) / base["initial_cash"]

    assert len(result["trades"]) == 1
    assert result["trades"][0]["exit_reason"] == "stop"
    assert flow_return > 1_000.0


def test_ticket51_spec_for_rescales_bounds_to_each_symbols_own_price() -> None:
    """The fix: every symbol other than the one the grid was declared for gets
    its own price-scaled bounds, while non-price grid parameters (levels,
    spacing, stop/take fractions) are inherited unchanged from the declared
    grid.
    """
    from gridlab.api.facade import run_backtest

    base = _btc_scale_mismatched_base()
    records = candles(1, start_price=0.35, step_days=1, bars=90)
    closes = [row["close"] for row in records]

    spec = panel_robustness_module._spec_for(base, "XRPEUR", records)

    assert spec["grid"]["levels"] == 12
    assert spec["grid"]["spacing"] == "arithmetic"
    assert spec["grid"]["stop_loss_frac"] == 0.12
    assert min(closes) * 0.5 < spec["grid"]["lower"] < max(closes) * 1.5
    assert min(closes) * 0.5 < spec["grid"]["upper"] < max(closes) * 1.5
    # Nowhere near the BTCEUR-scale bound the caller declared.
    assert spec["grid"]["upper"] < 10.0

    # The proposed/declaring symbol's own bounds are untouched.
    btc_spec = panel_robustness_module._spec_for(base, "BTCEUR", records)
    assert btc_spec["grid"]["lower"] == 21064.5
    assert btc_spec["grid"]["upper"] == 67301.14

    result = run_backtest(spec, include_trades=True)
    flow_return = (result["metrics"]["final_equity"] - base["initial_cash"]) / base["initial_cash"]

    # Plausible for a single ~3-month grid fold (comparable in order of
    # magnitude to BTCEUR's own ~0.078 figure), never the old ~26,000x.
    assert abs(flow_return) < 10.0


def test_ticket17_realized_economics_are_attributed_to_real_months(evidence: dict) -> None:
    attributed = sum(
        cell["realized_pnl"]
        for cell in evidence["regimes"]["cells"]
        if cell["status"] == "VERIFIED"
    )
    economics = evidence["economics"]
    breakdown = economics["regime_attribution"]
    total = economics["positive_realized_paired_cycle_evidence"]["value"]

    # Every completed cycle lands in exactly one month, and every classified
    # month lands in exactly one cell. Warm-up months that could not be
    # classified must be reported separately rather than disappearing.
    assert attributed == pytest.approx(breakdown["attributed_to_cells"], rel=1e-9, abs=1e-9)
    assert attributed + breakdown["unattributed_warmup"] == pytest.approx(total, rel=1e-9, abs=1e-9)
    assert breakdown["unclassified_months"] >= 0


def test_ticket17_adaptation_claims_are_checked_against_the_ledger(evidence: dict) -> None:
    adaptation = evidence["adaptation"]
    for claim in ("downtrend_no_chase", "uncertain_evidence_freeze"):
        assert adaptation[claim]["rule"]
        assert isinstance(adaptation[claim]["passed"], bool)
    covered = [state for state in adaptation["states"] if state["covered"]]
    assert covered, "no adaptation state was observed at all"
    for state in adaptation["states"]:
        if not state["covered"]:
            assert state["realized_pnl"] is None


# --- Dataset identity ----------------------------------------------------


def test_ticket17_preserves_dataset_identities(evidence: dict) -> None:
    identities = evidence["provenance"]["dataset_identities"]
    assert identities
    for symbol, identity in identities.items():
        assert identity.startswith("sha256:")
        window_contract = evidence["data_window_contracts"][symbol]
        assert identity == window_contract["development"]["dataset_identity"]
        assert identity != window_contract["source_dataset_identity"]
        assert identity != window_contract["locked_holdout"]["dataset_identity"]
        match = next(
            item for item in evidence["panel"]["symbol_results"] if item["symbol"] == symbol
        )
        assert match["dataset_identity"] == identity
    assert len(set(identities.values())) == len(identities), "distinct data must hash distinctly"


def test_ticket17_dataset_identity_tracks_the_data_not_the_symbol_name(evidence: dict) -> None:
    altered = _base()
    proposed = str(altered["symbol"])
    records = list(altered["panel_data"][proposed]["records"])  # type: ignore[index]
    development_end = datetime.fromisoformat(
        evidence["data_window_contracts"][proposed]["development"]["end_exclusive"]
    )
    development_index = next(
        index
        for index, row in enumerate(records)
        if datetime.fromisoformat(str(row["timestamp"])) < development_end
    )
    changed_close = float(records[development_index]["close"]) * 1.05
    records[development_index] = {
        **records[development_index],
        "close": changed_close,
        "high": max(float(records[development_index]["high"]), changed_close),
    }
    altered["panel_data"][proposed] = {"kind": "dataframe", "records": records}  # type: ignore[index]
    altered["data"] = altered["panel_data"][proposed]  # type: ignore[index]

    second = panel_regime_adverse_evidence(altered)

    assert (
        evidence["provenance"]["dataset_identities"][proposed]
        != second["provenance"]["dataset_identities"][proposed]
    )


def test_ticket102_ticket16_ticket17_and_ticket18_share_execution_identity(
    evidence: dict,
) -> None:
    """Synthetic monthly fixture; this asserts identity plumbing, not economics."""
    base = _base()
    ticket16 = walk_forward_module.walk_forward_evidence(base, {"grid.levels": [10]})
    proposed = str(base["symbol"])
    selection = select_candidates(
        base,
        {},
        seed=7,
        trial_budget=1,
        ticket16=ticket16,
        ticket17=evidence,
        dataset_identities=[evidence["provenance"]["dataset_identities"][proposed]],
        fixed_assumptions={},
        evaluator=lambda _spec, _count: {},
    )

    ticket16_identity = ticket16["identity"]["execution_configuration_identity"]
    ticket17_identity = evidence["identity"]["execution_configuration_identity"]
    ticket18_identity = selection["trials"][0]["execution_configuration_identity"]
    development_identity = evidence["identity"]["development_dataset_identity"]
    assert ticket16_identity == ticket17_identity == ticket18_identity
    assert ticket16["identity"]["development_dataset_identity"] == development_identity
    assert selection["trials"][0]["development_dataset_identity"] == development_identity
    panel_dataset_gate = next(
        gate
        for gate in selection["trials"][0]["gates"]
        if gate["name"] == "ticket17_panel_development_dataset_identities"
    )
    assert panel_dataset_gate["passed"] is True


# --- Candidate selection gating -----------------------------------------


def _selection(ticket17: dict | None) -> dict:
    base = _base()
    return select_candidates(
        base,
        {},
        seed=7,
        trial_budget=1,
        ticket16={},
        ticket17=ticket17 or {},
        dataset_identities=["dataset/v1:sha256:test"],
        fixed_assumptions={},
        evaluator=lambda spec, count: {
            "metrics": {"deflated_sharpe": 0.99},
            "paired_cycles": [],
            "paired_cycle_provenance": {
                "available": True,
                "source": "canonical-allocation-projection/v1",
                "identity": "fixture-cycle-ledger",
                "count": 0,
            },
        },
    )


def _gate_of(selection: dict, name: str) -> dict:
    for trial in selection["trials"]:
        for gate in trial.get("gates", []):
            if gate["name"] == name:
                return gate
    raise AssertionError(f"gate {name} was never evaluated")


def test_ticket17_computed_provenance_gate_can_pass_without_overriding_failed_economics(
    evidence: dict,
) -> None:
    """Computed provenance is distinct from the artifact's actual gate outcome."""
    assert _gate_of(_selection(evidence), "ticket17_computed_provenance")["passed"] is True
    assert all(trial["outcome"] != "ELIGIBLE" for trial in _selection(evidence)["trials"])


def test_ticket17_fixture_provenance_blocks_candidate_eligibility(evidence: dict) -> None:
    artifact = copy.deepcopy(evidence)
    artifact["provenance"] = {
        "computed": False,
        "kind": "FIXTURE",
        "computed_sections": [],
        "unverified_sections": list(artifact["provenance"]["required_sections"]),
    }
    selection = _selection(artifact)
    assert _gate_of(selection, "ticket17_computed_provenance")["passed"] is False
    assert all(trial["outcome"] != "ELIGIBLE" for trial in selection["trials"])


def test_ticket17_missing_provenance_is_treated_as_unsafe(evidence: dict) -> None:
    artifact = copy.deepcopy(evidence)
    artifact.pop("provenance")
    assert _gate_of(_selection(artifact), "ticket17_computed_provenance")["passed"] is False


def test_ticket17_absent_evidence_blocks_candidate_eligibility() -> None:
    assert _gate_of(_selection(None), "ticket17_computed_provenance")["passed"] is False


def test_ticket17_partial_computation_blocks_candidate_eligibility(evidence: dict) -> None:
    artifact = copy.deepcopy(evidence)
    artifact["provenance"]["computed"] = False
    artifact["provenance"]["kind"] = "INCOMPLETE"
    artifact["provenance"]["unverified_sections"] = ["stress"]
    assert _gate_of(_selection(artifact), "ticket17_computed_provenance")["passed"] is False


def test_ticket17_missing_required_section_blocks_candidate_eligibility(evidence: dict) -> None:
    artifact = copy.deepcopy(evidence)
    artifact["provenance"]["computed_sections"] = ["economics"]
    assert _gate_of(_selection(artifact), "ticket17_computed_provenance")["passed"] is False
