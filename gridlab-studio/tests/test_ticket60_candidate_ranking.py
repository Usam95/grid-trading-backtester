from backend.research_candidate_ranking import (
    group_candidate_survivors,
    missing_ranking_metrics,
    rank_candidate_survivors,
)
from backend.schemas import ResearchSearchTrial


def trial(ordinal, median, drawdown, spacing="geometric"):
    return ResearchSearchTrial(
        ordinal=ordinal,
        configuration_identity=f"config-{ordinal}",
        status="COMPLETED",
        parameters={"grid.spacing": spacing},
        result_summary={"median_quarterly_return": median, "max_drawdown": drawdown},
    )


def test_equivalent_returns_prefer_drawdown_but_material_difference_wins():
    a = trial(0, 0.021, -0.07)
    b = trial(1, 0.0202, -0.05)
    c = trial(2, 0.026, -0.08)
    assert [t.ordinal for t in rank_candidate_survivors([a, b, c])] == [2, 1, 0]
    assert rank_candidate_survivors([c, b, a]) == rank_candidate_survivors([a, b, c])


def test_equivalence_does_not_chain_and_geometric_breaks_exact_tie():
    a = trial(0, 0.03, -0.09)
    b = trial(1, 0.028, -0.08)
    c = trial(2, 0.026, -0.01)
    assert [t.ordinal for t in rank_candidate_survivors([c, b, a])] == [1, 0, 2]
    arithmetic = trial(3, 0.02, -0.04, "arithmetic")
    geometric = trial(4, 0.02, -0.04)
    assert rank_candidate_survivors([arithmetic, geometric])[0] == geometric


def test_equivalence_groups_match_the_ranking_bands_and_separate_material_returns():
    a = trial(0, 0.03, -0.09)
    b = trial(1, 0.028, -0.08)
    c = trial(2, 0.026, -0.01)

    groups = group_candidate_survivors([c, b, a])

    assert [[item.ordinal for item in group] for group in groups] == [[1, 0], [2]]
    assert [item.ordinal for group in groups for item in group] == [
        item.ordinal for item in rank_candidate_survivors([c, b, a])
    ]


def test_missing_ranking_evidence_is_explicit_instead_of_invented():
    candidate = trial(0, 0.02, -0.04)
    assert missing_ranking_metrics(candidate) == [
        "worst_quarterly_return",
        "max_concurrent_effective_orders",
        "turnover",
    ]
