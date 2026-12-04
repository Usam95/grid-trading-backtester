from decimal import Decimal

from backend.research_candidate_metrics import (
    apply_ticket16_ranking_metrics,
    project_ticket16_ranking_metrics,
)
from backend.research_candidate_ranking import missing_ranking_metrics
from backend.schemas import ResearchSearchTrial


def _artifact(*, missing_execution_metric: bool = False) -> dict:
    returns = ["0.01", "0.02", "0.03", "0.04"]
    folds = []
    for index, value in enumerate(returns):
        results = {
            "flow_adjusted_return": value,
            "drawdown": str([-0.02, -0.08, -0.03, -0.01][index]),
            "max_concurrent_effective_orders": index + 3,
            "gross_quote_turnover": str(100 + index * 10),
        }
        if missing_execution_metric and index == 2:
            results.pop("gross_quote_turnover")
        folds.append({"path": "rolling_primary", "results": results})
    return {
        "artifact_kind": "ticket16-standalone-development/v1",
        "data_role": "development",
        "evidence": {
            "schema": "walk-forward-return-activity-evidence/v1",
            "folds": folds,
        },
    }


def _trial() -> ResearchSearchTrial:
    return ResearchSearchTrial(
        ordinal=0,
        configuration_identity="candidate-a",
        status="COMPLETED",
        result_summary={"engine": {"metrics": {"max_drawdown": "-0.01"}}},
    )


def test_ticket16_projection_uses_all_four_declared_fold_metrics():
    projection = project_ticket16_ranking_metrics(_artifact())
    assert projection.unavailable == ()
    assert projection.metrics == {
        "median_quarterly_return": Decimal("0.025"),
        "max_drawdown": Decimal("0.08"),
        "worst_quarterly_return": Decimal("0.01"),
        "max_concurrent_effective_orders": Decimal("6"),
        "turnover": Decimal("460"),
    }

    trial = apply_ticket16_ranking_metrics(_trial(), _artifact())
    assert missing_ranking_metrics(trial) == []
    assert trial.result_summary["metrics"]["turnover"] == 460
    assert "engine" not in trial.result_summary


def test_missing_fold_execution_metric_stays_unavailable():
    projection = project_ticket16_ranking_metrics(_artifact(missing_execution_metric=True))
    assert projection.metrics["turnover"] is None
    assert projection.metrics["max_concurrent_effective_orders"] == 6
    assert projection.unavailable == ("turnover",)
    assert "turnover" in missing_ranking_metrics(apply_ticket16_ranking_metrics(
        _trial(), _artifact(missing_execution_metric=True)
    ))


def test_wrong_or_incomplete_ticket16_fold_set_does_not_invent_metrics():
    projection = project_ticket16_ranking_metrics({
        "artifact_kind": "ticket16-standalone-development/v1",
        "data_role": "development",
        "evidence": {"schema": "walk-forward-return-activity-evidence/v1", "folds": []},
    })
    assert all(value is None for value in projection.metrics.values())
    assert len(projection.unavailable) == 5



def test_positive_drawdown_convention_still_selects_largest_observed_magnitude():
    artifact = _artifact()
    artifact["evidence"]["folds"][0]["results"]["drawdown"] = "0.02"
    projection = project_ticket16_ranking_metrics(artifact)
    assert projection.metrics["max_drawdown"] == Decimal("0.08")


def test_negative_order_or_turnover_evidence_is_unavailable():
    artifact = _artifact()
    artifact["evidence"]["folds"][1]["results"]["max_concurrent_effective_orders"] = -1
    artifact["evidence"]["folds"][2]["results"]["gross_quote_turnover"] = "-1"
    projection = project_ticket16_ranking_metrics(artifact)
    assert projection.metrics["max_concurrent_effective_orders"] is None
    assert projection.metrics["turnover"] is None
