import pytest

from combined_budget import CapacityEvidence, validate_combined_budget


def _validate(**overrides):
    values = {
        "symbols": 5,
        "paper_duration_ms": 86_400_000,
        "testnet_purpose": "strategy_run",
        "testnet_duration_seconds": 21_600,
        "requested_overlap_seconds": 21_600,
        "testnet_request_weight_per_minute": 400,
        "testnet_connections": 3,
        "capacity_evidence": CapacityEvidence(
            "fixture-capacity-1", "recorded local fixture", 10_000, 40
        ),
    }
    values.update(overrides)
    return validate_combined_budget(**values)


def test_combined_budget_uses_paper_and_recorder_limits():
    result = _validate()

    assert result["paper"] == {"request_weight_per_minute": 5853, "connections": 25}
    assert result["public_recorder"] == {"request_weight_per_minute": 1200, "connections": 5}
    assert result["combined"] == {"request_weight_per_minute": 7453, "connections": 33}
    assert result["capacity_evidence_id"] == "fixture-capacity-1"


@pytest.mark.parametrize("field,value", [
    ("testnet_request_weight_per_minute", 3000),
    ("testnet_connections", 20),
])
def test_oversize_combined_request_or_connection_budget_is_rejected(field, value):
    with pytest.raises(ValueError, match="exceeds evidenced host capacity"):
        _validate(**{field: value})


def test_missing_capacity_evidence_blocks_combined_campaign():
    with pytest.raises(ValueError, match="capacity evidence is required"):
        _validate(capacity_evidence=None)


def test_requested_overlap_cannot_outlive_either_approved_window():
    with pytest.raises(ValueError, match="exceeds a campaign's approved duration"):
        _validate(requested_overlap_seconds=21_601)


def test_unsupported_testnet_window_is_rejected():
    with pytest.raises(ValueError, match="strategy active duration"):
        _validate(testnet_duration_seconds=21_601)
