from backend.research_candidate_ranking import missing_ranking_metrics, rank_candidate_survivors
from backend.schemas import ResearchSearchTrial


def trial(ordinal, median, drawdown, spacing="geometric"):
    return ResearchSearchTrial(
        ordinal=ordinal, configuration_identity=f"config-{ordinal}",
        status="COMPLETED", parameters={"grid.spacing": spacing},
        result_summary={"median_quarterly_return": median,
                        "max_drawdown": drawdown},
    )


def test_equivalent_returns_prefer_drawdown_but_material_difference_wins():
    a = trial(0, .021, -.07)
    b = trial(1, .0202, -.05)
    c = trial(2, .026, -.08)
    assert [t.ordinal for t in rank_candidate_survivors([a, b, c])] == [2, 1, 0]
    assert rank_candidate_survivors([c, b, a]) == rank_candidate_survivors([a, b, c])


def test_equivalence_does_not_chain_and_geometric_breaks_exact_tie():
    a = trial(0, .03, -.09)
    b = trial(1, .028, -.08)
    c = trial(2, .026, -.01)
    assert [t.ordinal for t in rank_candidate_survivors([c, b, a])] == [1, 0, 2]
    arithmetic = trial(3, .02, -.04, "arithmetic")
    geometric = trial(4, .02, -.04)
    assert rank_candidate_survivors([arithmetic, geometric])[0] == geometric


def test_missing_ranking_evidence_is_explicit_instead_of_invented():
    candidate = trial(0, .02, -.04)
    assert missing_ranking_metrics(candidate) == [
        "worst_quarterly_return", "max_concurrent_effective_orders", "turnover",
    ]
