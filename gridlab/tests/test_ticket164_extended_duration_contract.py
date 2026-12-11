import pytest

from gridlab.runtime.contracts import validate_testnet_active_duration_seconds


@pytest.mark.parametrize("duration", [1, 120, 300])
@pytest.mark.parametrize("purpose", ["order_lifecycle_smoke", "strategy_run"])
def test_ticket164_duration_contract_preserves_short_runs(purpose: str, duration: int) -> None:
    assert validate_testnet_active_duration_seconds(purpose, duration) == duration


@pytest.mark.parametrize("duration", [3_600, 21_600, 86_400, 259_200])
def test_ticket164_strategy_duration_contract_admits_supported_extensions(duration: int) -> None:
    assert validate_testnet_active_duration_seconds("strategy_run", duration) == duration


@pytest.mark.parametrize("duration", [301, 1_800, 3_599, 3_601, 43_200, 172_800, 259_201])
def test_ticket164_strategy_duration_contract_rejects_unsupported_extensions(duration: int) -> None:
    with pytest.raises(ValueError, match="strategy active duration"):
        validate_testnet_active_duration_seconds("strategy_run", duration)


@pytest.mark.parametrize("duration", [301, 3_600, 259_200])
def test_ticket164_smoke_duration_contract_remains_capped(duration: int) -> None:
    with pytest.raises(ValueError, match="smoke active duration"):
        validate_testnet_active_duration_seconds("order_lifecycle_smoke", duration)


@pytest.mark.parametrize("duration", [True, 300.0, "3600", 0, -1])
def test_ticket164_duration_contract_requires_positive_exact_integer(duration: object) -> None:
    with pytest.raises(ValueError):
        validate_testnet_active_duration_seconds("strategy_run", duration)
