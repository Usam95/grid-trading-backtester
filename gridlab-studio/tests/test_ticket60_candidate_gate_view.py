from backend.research_candidate_gate_view import candidate_gate_view


def test_missing_evidence_and_explicit_gate_failure_are_distinct():
    missing = candidate_gate_view(None, None, ["standalone artifact is unavailable"])
    assert missing
    assert all(row["state"] == "unavailable" for row in missing)
    evidence = {"summary": {"gates": {"rolling_primary": {
        "positive_quarters": {"passed": False},
        "median_quarterly_return": {"passed": True},
    }}}}
    rows = {row["id"]: row for row in candidate_gate_view({"evidence": evidence}, None, [])}
    assert rows["ticket16.rolling_positive_quarters"]["state"] == "failed"
    assert rows["ticket16.rolling_median_quarterly_return"]["state"] == "passed"
