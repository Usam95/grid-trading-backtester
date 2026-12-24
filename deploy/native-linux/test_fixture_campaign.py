import pytest

from combined_budget import CapacityEvidence
from fixture_campaign import RecordedBudget


def test_fixture_reserves_before_dispatch():
    capacity = CapacityEvidence("fixture", "injected", 7000, 15)
    budget = RecordedBudget(capacity)
    for _ in range(128):
        budget.admit()
    with pytest.raises(ValueError, match="exhausted"):
        budget.admit()
    assert budget.used == 128
    with pytest.raises(ValueError, match="exceeds"):
        RecordedBudget(capacity, calls=256)
