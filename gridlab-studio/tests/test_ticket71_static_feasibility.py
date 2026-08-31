"""Ticket 71: static feasibility is backend-owned and replay-free."""

from __future__ import annotations

import copy
from pathlib import Path

import backend.research_search as search_module
import backend.research_search_service as service_module
from backend.research_search import build_search_plan
from backend.research_static_feasibility import review_static_grid_feasibility
from backend.schemas import (
    ResearchSearchDomain,
    ResearchSearchRequest,
    ResearchStaticFeasibility,
)
from backend.studio_runs import SqliteStudioRunStore

from test_ticket56_parameter_search import _inputs, _persisted_client


def _static_effective(
    *,
    initial_cash: float = 1_000,
    direction: str = "neutral",
    sizing_mode: str = "fixed_quote",
    sizing_value: float = 10,
    lower: float = 90,
    upper: float = 110,
    levels: int = 4,
    bootstrap_fraction: float = 0.5,
    maker_fee: float = 0.001,
    exchange_rules: dict[str, object] | None = None,
    constraints: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "initial_cash": initial_cash,
        "market_type": "spot",
        "grid": {
            "levels": levels,
            "lower": lower,
            "upper": upper,
            "spacing": "arithmetic",
            "direction": direction,
            "adaptation_mode": "fixed",
            "adaptive": False,
        },
        "sizing": {"mode": sizing_mode, "value": sizing_value},
        "bootstrap": {"base_fraction": bootstrap_fraction, "side": "LONG"},
        "fees": {"maker": maker_fee, "taker": 0.001},
        "slippage": {"spread_frac": 0, "impact_frac": 0},
        "exchange_rules": exchange_rules or {"enabled": False},
        "constraints": constraints or {},
    }


def test_funded_boundaries_are_admitted_for_both_directions_and_all_sizing_modes():
    cases = [
        ("neutral", "fixed_quote", 10),
        ("long", "fixed_quote", 10),
        ("neutral", "fixed_base", 0.01),
        ("long", "fixed_base", 0.01),
        ("neutral", "percent_equity", 0.005),
        ("long", "percent_equity", 0.005),
        ("neutral", "martingale", 5),
        ("long", "martingale", 5),
    ]
    for direction, sizing_mode, value in cases:
        result = review_static_grid_feasibility(
            _static_effective(
                direction=direction,
                sizing_mode=sizing_mode,
                sizing_value=value,
            )
        )
        assert result.checked and result.feasible, result.as_payload()


def test_short_spot_direction_is_rejected_as_an_unsupported_combination():
    result = review_static_grid_feasibility(_static_effective(direction="short"))
    assert not result.feasible
    assert result.category == "unsupported_execution_combination"


def test_unfunded_principal_reports_exact_base_and_quote_requirements():
    result = review_static_grid_feasibility(
        _static_effective(initial_cash=20, sizing_value=10, bootstrap_fraction=0)
    )
    assert not result.feasible
    assert result.category == "insufficient_declared_principal"
    payload = result.as_payload()
    assert payload["required_quote"] == "20.02"
    assert payload["available_quote"] == "20"
    assert payload["required_base"] == "0.18768328"
    assert payload["available_base"] == "0"
    assert any("requires quote 20.02" in reason for reason in result.reasons)


def test_venue_boundaries_and_order_capacity_use_canonical_rules():
    valid = review_static_grid_feasibility(
        _static_effective(
            sizing_mode="fixed_base",
            sizing_value=0.01,
            exchange_rules={
                "enabled": True,
                "tick_size": 0.01,
                "step_size": 0.01,
                "min_qty": 0.01,
                "min_notional": 0.5,
            },
        )
    )
    assert valid.feasible

    for rules, expected in [
        (
            {
                "enabled": True,
                "tick_size": 0.01,
                "step_size": 0.01,
                "min_qty": 0.01,
                "min_notional": 1,
            },
            "venue_invalid_plan",
        ),
    ]:
        result = review_static_grid_feasibility(
            _static_effective(
                sizing_mode="fixed_base",
                sizing_value=0.009,
                exchange_rules=rules,
            )
        )
        assert not result.feasible and result.category == expected
        assert any("zero_qty" in reason or "min_qty" in reason for reason in result.reasons)

    capacity = review_static_grid_feasibility(
        _static_effective(constraints={"max_open_orders": 3})
    )
    assert not capacity.feasible and capacity.category == "venue_invalid_plan"
    assert any("max_open_orders" in reason for reason in capacity.reasons)


def test_fee_edge_is_rejected_but_future_dependent_geometry_is_deferred():
    edge = review_static_grid_feasibility(
        _static_effective(maker_fee=0.2, bootstrap_fraction=0)
    )
    assert not edge.feasible
    assert edge.category == "economically_non_positive_adjacent_cycle"
    assert any("net quote edge" in reason for reason in edge.reasons)

    deferred = review_static_grid_feasibility(
        {
            **_static_effective(),
            "grid": {
                **_static_effective()["grid"],
                "adaptation_mode": "regime_aware",
                "adaptive": False,
            },
        }
    )
    assert deferred.checked is False and deferred.feasible is True
    assert deferred.deferred_reason is not None


def test_search_plan_preserves_rejected_points_without_changing_family_or_replay_budget(
    monkeypatch,
):
    project, selection, configuration, benchmark = _inputs()
    original = search_module._review_for_values

    def static_review(values, *, project_id, selection):
        review = original(values, project_id=project_id, selection=selection)
        effective = copy.deepcopy(review.effective)
        effective.update(_static_effective(initial_cash=20, sizing_value=9))
        effective["grid"]["levels"] = review.effective["grid"]["levels"]
        return review.model_copy(update={"effective": effective})

    monkeypatch.setattr(search_module, "_review_for_values", static_review)
    request = ResearchSearchRequest(
        expected_revision=project.revision,
        execution_mode="parameter_search",
        domains=[ResearchSearchDomain(path="grid.levels", values=[2, 4])],
        trial_budget=2,
    )
    preview, trials = build_search_plan(
        project, selection, configuration, benchmark, request
    )
    assert preview.valid
    assert preview.generated_trial_count == 2
    assert preview.rejected_trials == 1
    assert preview.validation_plan["replayable_trial_count"] == 1
    assert [trial.status for trial in trials] == ["PENDING", "REJECTED"]
    assert preview.family_identity
    assert any("insufficient_declared_principal" in reason for reason in preview.rejected_trial_reasons)


def test_rejected_trials_are_not_sent_to_the_executor(tmp_path: Path, monkeypatch):
    client, project_payload, database = _persisted_client(tmp_path)
    del client
    project_id = str(project_payload["id"])
    with SqliteStudioRunStore(database) as store:
        project, selection, configuration, benchmark = service_module._dependencies(
            project_id, store
        )
        assert project is not None
        body = ResearchSearchRequest(
            expected_revision=project.revision,
            execution_mode="selected_configuration",
        )
        preview, trials = search_module.build_search_plan(
            project, selection, configuration, benchmark, body
        )
        rejected = trials[0].model_copy(
            update={
                "status": "REJECTED",
                "rejection_reasons": [
                    "insufficient_declared_principal: initial grid requires quote 20.02 but available quote allocation is 20"
                ],
                "static_feasibility": ResearchStaticFeasibility.model_validate(
                    {
                        "checked": True,
                        "feasible": False,
                        "category": "insufficient_declared_principal",
                        "reasons": [
                            "insufficient_declared_principal: initial grid requires quote 20.02 but available quote allocation is 20"
                        ],
                        "required_quote": "20.02",
                        "available_quote": "20",
                    }
                ),
            }
        )
        stored_preview = preview.model_copy(update={"valid": True, "rejected_trials": 1})
        monkeypatch.setattr(
            service_module,
            "build_search_plan",
            lambda *args: (stored_preview, [rejected]),
        )
        job = service_module.research_search_service.create(project_id, body, store)

    calls: list[object] = []
    service_module.execute_research_search_job(
        job.id,
        database,
        trial_executor=lambda *args: calls.append(args),
    )
    with SqliteStudioRunStore(database) as store:
        finished = store.get_research_search_job(job.id)
    assert finished is not None
    assert finished.status == "COMPLETED"
    assert finished.attempted_trials == 0
    assert finished.rejected_trials == 1
    assert calls == []
