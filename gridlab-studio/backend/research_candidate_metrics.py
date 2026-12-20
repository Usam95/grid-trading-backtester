"""Project lexicographic ranking metrics from exact Ticket 16 execution evidence."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from backend.research_candidate_ranking import RANKING_METRICS
from backend.schemas import ResearchSearchTrial
from gridlab.research.walk_forward import ROLLING_FOLDS


@dataclass(frozen=True, slots=True)
class CandidateRankingMetricProjection:
    metrics: dict[str, Decimal | None]
    unavailable: tuple[str, ...]
    drawdown_policy_identity: str | None = None


def project_ticket16_ranking_metrics(
    artifact: Mapping[str, Any] | None,
) -> CandidateRankingMetricProjection:
    """Derive ranking values from the four rolling Ticket 16 execution folds.

    A missing fold metric remains unavailable. Turnover is gross quote
    notional summed from actual engine fills; order exposure is the observed
    accepted/effective open-order high-water mark. No value is defaulted to 0.
    """
    evidence = artifact.get("evidence") if isinstance(artifact, Mapping) else None
    if (
        not isinstance(artifact, Mapping)
        or artifact.get("artifact_kind") != "ticket16-standalone-development/v1"
        or artifact.get("data_role") != "development"
        or not isinstance(evidence, Mapping)
        or evidence.get("schema") != "walk-forward-return-activity-evidence/v1"
    ):
        return CandidateRankingMetricProjection(
            {name: None for name in RANKING_METRICS}, tuple(RANKING_METRICS)
        )
    folds = evidence.get("folds") if isinstance(evidence, Mapping) else None
    rolling = (
        [
            fold
            for fold in folds
            if isinstance(fold, Mapping) and fold.get("path") == "rolling_primary"
        ]
        if isinstance(folds, list)
        else []
    )
    values: dict[str, Decimal | None] = {name: None for name in RANKING_METRICS}
    missing: list[str] = []
    if len(rolling) != ROLLING_FOLDS:
        return CandidateRankingMetricProjection(values, tuple(RANKING_METRICS))

    quarterly = [_decimal_at(fold, "results.flow_adjusted_return") for fold in rolling]
    drawdowns = [_decimal_at(fold, "results.drawdown") for fold in rolling]
    drawdown_policies: set[str | None] = set()
    for fold in rolling:
        results = fold.get("results")
        policy = (
            results.get("drawdown_policy_identity")
            if isinstance(results, Mapping)
            else None
        )
        drawdown_policies.add(policy if isinstance(policy, str) and policy else None)
    orders = [
        _decimal_at(fold, "results.max_concurrent_effective_orders", integer=True)
        for fold in rolling
    ]
    turnover = [_decimal_at(fold, "results.gross_quote_turnover") for fold in rolling]

    if all(value is not None for value in quarterly):
        sorted_returns = sorted(value for value in quarterly if value is not None)
        values["median_quarterly_return"] = (sorted_returns[1] + sorted_returns[2]) / 2
        values["worst_quarterly_return"] = sorted_returns[0]
    else:
        missing.extend(("median_quarterly_return", "worst_quarterly_return"))
    if len(drawdown_policies) == 1 and all(value is not None for value in drawdowns):
        values["max_drawdown"] = max(
            abs(value) for value in drawdowns if value is not None
        )
    else:
        missing.append("max_drawdown")
    if all(value is not None and value >= 0 for value in orders):
        values["max_concurrent_effective_orders"] = max(
            value for value in orders if value is not None
        )
    else:
        missing.append("max_concurrent_effective_orders")
    if all(value is not None and value >= 0 for value in turnover):
        values["turnover"] = sum(
            (value for value in turnover if value is not None), Decimal("0")
        )
    else:
        missing.append("turnover")
    return CandidateRankingMetricProjection(
        values,
        tuple(name for name in RANKING_METRICS if name in missing),
        next(iter(drawdown_policies)) if len(drawdown_policies) == 1 else None,
    )


def apply_ticket16_ranking_metrics(
    trial: ResearchSearchTrial,
    artifact: Mapping[str, Any] | None,
) -> ResearchSearchTrial:
    """Return a trial view whose ranking fields come from its bound Ticket 16 artifact."""
    projection = project_ticket16_ranking_metrics(artifact)
    # This is an ephemeral ranking view. Keep the durable Search summary on the
    # input trial untouched and remove any stale nested metric fallbacks.
    summary: dict[str, Any] = {"metrics": dict(projection.metrics)}
    if projection.drawdown_policy_identity:
        summary["drawdown_policy_identity"] = projection.drawdown_policy_identity
    return trial.model_copy(update={"result_summary": summary})


def _decimal_at(
    value: Mapping[str, Any], path: str, *, integer: bool = False
) -> Decimal | None:
    current: Any = value
    for segment in path.split("."):
        current = current.get(segment) if isinstance(current, Mapping) else None
    if integer and type(current) is not int:
        return None
    if current is None:
        return None
    try:
        result = Decimal(str(current))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None
