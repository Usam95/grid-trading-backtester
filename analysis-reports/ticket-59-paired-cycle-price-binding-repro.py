"""Reproduce the Ticket 59 paired-cycle price-binding mismatch.

Run from the repository root in an environment with the repository's Python
dependencies installed:
    python analysis-reports/ticket-59-paired-cycle-price-binding-repro.py

This diagnostic captures the current fail-closed behavior. It is not a permanent
regression test: Ticket 108 must convert the scenario into an engine regression
that passes after venue-valid rung prices are bound consistently.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT / "gridlab" / "src"))

from gridlab.config.config import BacktestConfig
from gridlab.config.models import (
    ExchangeRulesConfig,
    FeeConfig,
    FillConfig,
    SlippageConfig,
)
from gridlab.core.enums import FillMode
from gridlab.core.models import Candle
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from gridlab.engine.projection_accounting import (
    GridProjectionAccounting,
    GridProjectionAccountingContext,
)
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.policies.range import StaticRange
from gridlab.strategy.policies.sizing import FixedBaseSizing
from gridlab.strategy.policies.spacing import ArithmeticSpacing


def _run(*, exchange_rules_enabled: bool) -> dict[str, object]:
    start = datetime(2025, 6, 1, tzinfo=timezone.utc)
    candles = [
        Candle(start, 100.2, 100.2, 100.2, 100.2, 1000.0, index=0),
        Candle(start + timedelta(hours=1), 100.2, 100.2, 90.0, 90.0, 1000.0, index=1),
        Candle(start + timedelta(hours=2), 90.0, 100.3, 90.0, 100.0, 1000.0, index=2),
    ]
    config = BacktestConfig(
        symbol="BTCUSDT",
        quote_currency="USDT",
        initial_cash=1000.0,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
        exchange_rules=ExchangeRulesConfig(
            enabled=exchange_rules_enabled,
            tick_size=1.0,
            step_size=0.1,
            min_qty=0.1,
            min_notional=5.0,
        ),
    )
    strategy = GridStrategy(
        range_policy=StaticRange(90.13, 110.27),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(0.5),
        levels=3,
        direction="long",
    )
    accounting = GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id=f"run:ticket59:exchange-rules:{exchange_rules_enabled}",
            allocation_id=f"allocation:ticket59:exchange-rules:{exchange_rules_enabled}",
            base_asset="BTC",
            quote_asset="USDT",
            venue_quantity_step="0.1" if exchange_rules_enabled else None,
            venue_minimum_quantity="0.1" if exchange_rules_enabled else None,
        )
    )
    result = BacktestEngine(config).run(
        InMemoryDataSource(symbol="BTCUSDT", _candles=candles),
        strategy,
        accounting=accounting,
    )
    projection = result.allocation_projection
    return {
        "exchange_rules_enabled": exchange_rules_enabled,
        "available": accounting.available,
        "unavailable_reason": accounting.unavailable_reason,
        "completed_cycles": (
            len(projection.completed_cycles) if projection is not None else None
        ),
        "realized_quote_result": (
            sum(cycle.realized_quote_result for cycle in projection.completed_cycles)
            if projection is not None
            else None
        ),
    }


def main() -> None:
    without_rules = _run(exchange_rules_enabled=False)
    with_rules = _run(exchange_rules_enabled=True)
    print("Exchange rules disabled:", without_rules)
    print("Exchange rules enabled:", with_rules)

    assert without_rules["available"] is True, without_rules
    assert without_rules["completed_cycles"] == 1, without_rules
    assert float(without_rules["realized_quote_result"]) > 0.0, without_rules
    assert with_rules["available"] is False, with_rules
    assert (
        with_rules["unavailable_reason"]
        == "accepted_paired_order_contract_mismatch"
    ), with_rules
    assert with_rules["completed_cycles"] is None, with_rules


if __name__ == "__main__":
    main()
