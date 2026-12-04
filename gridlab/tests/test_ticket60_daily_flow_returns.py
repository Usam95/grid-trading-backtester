"""Ticket 60 daily rolling returns come from full equity, never fold resets."""

from decimal import Decimal
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.research.walk_forward import _daily_flow_adjusted_returns
from gridlab.api.facade import run_backtest


def test_daily_flow_returns_use_last_observation_and_reset_allocation() -> None:
    observations = [
        {"timestamp": "2025-01-01T00:00:00+00:00", "equity": 251},
        {"timestamp": "2025-01-01T23:59:00+00:00", "equity": 252},
        {"timestamp": "2025-01-02T00:00:00+00:00", "equity": 254},
        {"timestamp": "2025-01-02T23:59:00+00:00", "equity": 253},
    ]
    returns = _daily_flow_adjusted_returns(
        observations, initial_equity=Decimal("250"), allocation=Decimal("250")
    )
    assert returns == [
        {"date": "2025-01-01", "return": "0.008"},
        {"date": "2025-01-02", "return": "0.004"},
    ]
    assert sum(Decimal(row["return"]) for row in returns) == Decimal("0.012")


def test_daily_flow_returns_reject_duplicate_or_reordered_bars() -> None:
    observations = [
        {"timestamp": "2025-01-01T01:00:00+00:00", "equity": 251},
        {"timestamp": "2025-01-01T01:00:00+00:00", "equity": 252},
    ]
    with pytest.raises(ValueError, match="strictly ordered"):
        _daily_flow_adjusted_returns(
            observations, initial_equity=Decimal("250"), allocation=Decimal("250")
        )


def test_real_engine_exposes_unsampled_equity_only_when_requested() -> None:
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    records = [
        {
            "timestamp": (start + timedelta(days=index)).isoformat(),
            "open": 100 + index,
            "high": 102 + index,
            "low": 99 + index,
            "close": 101 + index,
            "volume": 10,
        }
        for index in range(4)
    ]
    spec = {
        "symbol": "T",
        "initial_cash": 250.0,
        "grid": {"levels": 8, "lower": 85.0, "upper": 115.0, "direction": "neutral"},
        "sizing": {"mode": "fixed_quote", "value": 50.0},
        "data": {"kind": "dataframe", "records": records},
    }
    ordinary = run_backtest(spec, include_trades=False)
    observed = run_backtest(
        spec, include_trades=False, include_full_equity_observations=True
    )
    assert "full_equity_observations" not in ordinary
    assert [row["timestamp"] for row in observed["full_equity_observations"]] == [
        row["timestamp"] for row in records
    ]
    assert len(observed["full_equity_observations"]) == observed["bars"]
