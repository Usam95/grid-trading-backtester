"""Ticket 48 Studio contract: engine-owned run evidence stays honest."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from archive_test_support import PRODUCTION_ARCHIVE

from gridlab.config.config import BacktestConfig
from gridlab.config.models import FeeConfig, FillConfig, SlippageConfig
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

from backend.gridlab_runs import (
    build_gridlab_engine_evidence,
    compute_gridlab_run_evidence,
    resolve_gridlab_dataset_selection,
)
from backend.schemas import GridLabRunRequest, GridLabRunSubmissionSpec
from backend.studio_analysis import DatasetAnalysisService
from gridlab.data.binance_panel import read_synchronized_production_archive


def make_candles(closes: list[float]) -> list[Candle]:
    """Create a deterministic engine input without importing another test suite."""
    started = datetime(2021, 1, 1, tzinfo=timezone.utc)
    previous = closes[0]
    candles: list[Candle] = []
    for index, close in enumerate(closes):
        candles.append(
            Candle(
                timestamp=started + timedelta(hours=index),
                open=previous,
                high=max(previous, close),
                low=min(previous, close),
                close=close,
                volume=1000.0,
                index=index,
            )
        )
        previous = close
    return candles


def _grid(*, base_quantity: float = 1.0) -> GridStrategy:
    return GridStrategy(
        range_policy=StaticRange(90.0, 110.0),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(base_quantity),
        levels=3,
        direction="long",
    )


def _result(*, accounting: GridProjectionAccounting | None):
    result = BacktestEngine(
        BacktestConfig(
            symbol="BTCEUR",
            quote_currency="EUR",
            initial_cash=1000.0,
            fees=FeeConfig(0.0, 0.0),
            slippage=SlippageConfig(0.0, 0.0),
            fill=FillConfig(mode=FillMode.CONSERVATIVE),
        )
    ).run(
        InMemoryDataSource(
            symbol="BTCEUR", _candles=make_candles([100.0, 90.0, 100.0, 100.0])
        ),
        _grid(),
        accounting=accounting,
    )
    return result


def _accounting() -> GridProjectionAccounting:
    return GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id="run:ticket48-studio",
            allocation_id="allocation:ticket48-studio",
            base_asset="BTC",
            quote_asset="EUR",
            venue_quantity_step="0.00000001",
            venue_minimum_quantity="0.00000001",
        )
    )


def test_engine_evidence_serializes_real_turnover_cycles_and_retained_holdings() -> (
    None
):
    evidence = build_gridlab_engine_evidence(
        _result(accounting=_accounting()), quote_asset="EUR"
    )

    assert evidence.turnover is not None
    assert evidence.turnover.executed_quote_notional > 0
    assert evidence.turnover.quote_asset == "EUR"
    assert evidence.turnover.turnover_ratio is not None

    assert evidence.paired_cycles is not None
    assert evidence.paired_cycles.available is True
    assert evidence.paired_cycles.completed_cycle_count == 1
    cycle = evidence.paired_cycles.completed_cycles[0]
    assert cycle.acquisition_quote_quantity == "90"
    assert cycle.proceeds_quote_quantity == "100"
    assert cycle.realized_quote_result == "10"

    assert evidence.terminal_disposal.terminal_disposal_status == "not_triggered"
    assert evidence.terminal_disposal.final_base_holdings_status == (
        "no_remaining_base_holdings"
    )
    assert evidence.terminal_disposal.final_base_holdings == "0"


def test_engine_evidence_distinguishes_unavailable_cycle_accounting_from_zero_cycles() -> (
    None
):
    unavailable = build_gridlab_engine_evidence(
        _result(accounting=None), quote_asset="EUR"
    )
    zero = build_gridlab_engine_evidence(
        BacktestEngine(
            BacktestConfig(
                symbol="BTCEUR",
                quote_currency="EUR",
                initial_cash=1000.0,
                fees=FeeConfig(0.0, 0.0),
                slippage=SlippageConfig(0.0, 0.0),
            )
        ).run(
            InMemoryDataSource(symbol="BTCEUR", _candles=make_candles([100.0])),
            _grid(),
            accounting=_accounting(),
        ),
        quote_asset="EUR",
    )

    assert unavailable.paired_cycles is not None
    assert unavailable.paired_cycles.available is False
    assert unavailable.paired_cycles.completed_cycle_count is None
    assert unavailable.paired_cycles.completed_cycles is None

    assert zero.paired_cycles is not None
    assert zero.paired_cycles.available is True
    assert zero.paired_cycles.completed_cycle_count == 0
    assert zero.paired_cycles.completed_cycles == []


def test_turnover_evidence_changes_for_materially_different_engine_runs() -> None:
    first = _result(accounting=_accounting())
    second = BacktestEngine(
        BacktestConfig(
            symbol="BTCEUR",
            quote_currency="EUR",
            initial_cash=2000.0,
            fees=FeeConfig(0.0, 0.0),
            slippage=SlippageConfig(0.0, 0.0),
            fill=FillConfig(mode=FillMode.CONSERVATIVE),
        )
    ).run(
        InMemoryDataSource(
            symbol="BTCEUR", _candles=make_candles([100.0, 90.0, 100.0, 100.0])
        ),
        _grid(base_quantity=2.0),
        accounting=_accounting(),
    )

    first_evidence = build_gridlab_engine_evidence(first, quote_asset="EUR")
    second_evidence = build_gridlab_engine_evidence(second, quote_asset="EUR")
    assert first_evidence.turnover is not None
    assert second_evidence.turnover is not None
    assert (
        first_evidence.turnover.executed_quote_notional
        != second_evidence.turnover.executed_quote_notional
    )


def test_gridlab_execution_serializes_ticket48_evidence_from_real_archive() -> None:
    archive = PRODUCTION_ARCHIVE
    browser = DatasetAnalysisService(archive).datasets()
    panel = read_synchronized_production_archive(archive)
    dataset = next(item for item in browser["datasets"] if item["symbol"] == "DOGEEUR")
    verified = dataset["verified_ranges"][0]
    selection = resolve_gridlab_dataset_selection(
        browser,
        panel,
        "DOGEEUR",
        datetime.fromisoformat(verified["start"]),
        datetime.fromisoformat(verified["end"]),
        strict_replay=True,
    )
    request = GridLabRunRequest(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        strict_replay=True,
        spec=GridLabRunSubmissionSpec(grid={"adaptation_mode": "fixed"}),
    )

    evidence = compute_gridlab_run_evidence(request, browser, panel, archive)

    assert evidence.schema_version == "gridlab-run-evidence/v5"
    assert evidence.turnover is not None
    assert evidence.turnover.executed_quote_notional > 0
    assert evidence.paired_cycles is not None
    assert evidence.paired_cycles.status == "computed"
    assert evidence.paired_cycles.completed_cycle_count is not None
    assert evidence.paired_cycles.completed_cycle_count == 0
    assert evidence.paired_cycles.completed_cycles == []
    assert evidence.terminal_disposal is not None
    assert evidence.terminal_disposal.terminal_disposal_status == "not_triggered"
    assert "paired_cycles" in evidence.provenance.required_sections
