"""Deterministic candidate ordering after hard-gate admission."""

from decimal import Decimal

from backend.research_search import _metric_value
from backend.schemas import ResearchSearchTrial


PRACTICAL_EQUIVALENCE_BAND = Decimal("0.0025")
RANKING_POLICY_IDENTITY = "ticket60-hard-gates-then-search-lexicographic/v2"
RANKING_METRICS = (
    "median_quarterly_return",
    "max_drawdown",
    "worst_quarterly_return",
    "max_concurrent_effective_orders",
    "turnover",
)


def missing_ranking_metrics(trial: ResearchSearchTrial) -> list[str]:
    return [name for name in RANKING_METRICS if _metric_value(trial, name) is None]


def rank_candidate_survivors(
    trials: list[ResearchSearchTrial],
) -> list[ResearchSearchTrial]:
    """Flatten candidates ordered within best-return anchored bands."""
    return [trial for group in group_candidate_survivors(trials) for trial in group]


def group_candidate_survivors(
    trials: list[ResearchSearchTrial],
) -> list[list[ResearchSearchTrial]]:
    """Return the exact return-equivalence groups used by candidate ranking.

    Anchoring each band at its highest return prevents chained near-equalities
    from grouping economically distinct endpoints. Input order cannot affect it.
    """

    def metric(trial, name, default):
        value = _metric_value(trial, name)
        return value if value is not None else default

    remaining = sorted(
        trials,
        key=lambda trial: (
            -metric(trial, "median_quarterly_return", Decimal("-Infinity")),
            trial.configuration_identity,
        ),
    )
    groups = []
    while remaining:
        best = metric(remaining[0], "median_quarterly_return", Decimal("-Infinity"))
        group = [
            trial
            for trial in remaining
            if (
                metric(trial, "median_quarterly_return", Decimal("-Infinity")) == best
                or best - metric(trial, "median_quarterly_return", Decimal("-Infinity"))
                <= PRACTICAL_EQUIVALENCE_BAND
            )
        ]
        group.sort(
            key=lambda trial: (
                abs(metric(trial, "max_drawdown", Decimal("Infinity"))),
                -metric(trial, "worst_quarterly_return", Decimal("-Infinity")),
                metric(trial, "max_concurrent_effective_orders", Decimal("Infinity")),
                metric(trial, "turnover", Decimal("Infinity")),
                trial.parameters.get("grid.spacing", "geometric") != "geometric",
                trial.configuration_identity,
            )
        )
        groups.append(group)
        included = {trial.ordinal for trial in group}
        remaining = [trial for trial in remaining if trial.ordinal not in included]
    return groups
