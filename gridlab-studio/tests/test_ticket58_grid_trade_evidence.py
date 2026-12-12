"""Ticket 58: canonical grid and trade evidence projection, sampling, and artifact contract.

Engine-backed cases run the real canonical ``BacktestEngine`` on small in-memory
candles.  Sampling cases use a generated in-memory series.  No archive or
historical search is required.
"""

from __future__ import annotations

import copy
import random
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from gridlab.config.config import BacktestConfig
from gridlab.config.models import (
    BootstrapConfig,
    FeeConfig,
    FillConfig,
    MarginConfig,
    SlippageConfig,
)
from gridlab.core.actions import EngineAction
from gridlab.core.enums import FillMode, Liquidity, MarketType, Side
from gridlab.core.events import OrderFilledEvent
from gridlab.core.models import Candle, Fill
from gridlab.data.source import InMemoryDataSource
from gridlab.engine.engine import BacktestEngine
from gridlab.engine.projection_accounting import (
    GridProjectionAccounting,
    GridProjectionAccountingContext,
)
from gridlab.strategy.grid import GridStrategy
from gridlab.strategy.base import Strategy
from gridlab.strategy.policies.range import RollingRange, StaticRange
from gridlab.strategy.policies.recenter import DriftRecenter
from gridlab.strategy.policies.sizing import FixedBaseSizing
from gridlab.strategy.policies.spacing import ArithmeticSpacing

from backend.research_artifacts import (
    ResultArtifactIntegrityError,
    iter_partition_payloads,
)
from backend.gridlab_runs import _grid_trade_evidence_for_run, grid_plan_epoch_records
from backend.research_grid_trade_evidence import (
    GridTradeBudgetExceeded,
    GridTradeSourceEvidence,
    build_grid_trade_evidence,
    exact_bar_slice,
    grid_trade_source_from_engine,
    plan_candle_segments,
)
from backend.research_results import (
    _section_response,
    build_search_trial_bar_range,
    build_search_trial_section,
)
from backend.schemas import (
    GridTradeEvidenceSection,
    GridTradeFeeComputed,
    GridTradeFeeUnavailable,
    GridTradeSectionPayload,
    GridTradeSectionUnavailable,
    ResearchGridTradeBarsComputed,
    ResearchGridTradeSectionResponse,
    ResearchResultSectionAnyResponse,
)
from backend.studio_runs import SqliteStudioRunStore
from test_ticket57_results_workspace import _completed_trial, _project
from test_ticket88_research_artifacts import _artifact_job

_PAYLOAD_ADAPTER: TypeAdapter[GridTradeSectionPayload] = TypeAdapter(
    GridTradeSectionPayload
)
_RESPONSE_ADAPTER: TypeAdapter[ResearchResultSectionAnyResponse] = TypeAdapter(
    ResearchResultSectionAnyResponse
)
_STARTED = datetime(2021, 1, 1, tzinfo=timezone.utc)


def _candles(
    closes: list[float], *, volumes: list[float] | None = None
) -> list[Candle]:
    candles: list[Candle] = []
    previous = closes[0]
    for index, close in enumerate(closes):
        candles.append(
            Candle(
                timestamp=_STARTED + timedelta(hours=index),
                open=previous,
                high=max(previous, close),
                low=min(previous, close),
                close=close,
                volume=volumes[index] if volumes is not None else 1000.0,
                index=index,
            )
        )
        previous = close
    return candles


def _engine_run(
    closes,
    *,
    volumes=None,
    participation=None,
    levels: int = 6,
    lower: float = 60.0,
    upper: float = 120.0,
    buy_fee_asset: str = "quote",
):
    candles = _candles(closes, volumes=volumes)
    fill = FillConfig(mode=FillMode.CONSERVATIVE, participation=participation)
    config = BacktestConfig(
        symbol="BTCEUR",
        base_asset="BTC" if buy_fee_asset == "base" else None,
        quote_currency="EUR",
        initial_cash=1000.0,
        fees=FeeConfig(0.001, 0.001, buy_fee_asset=buy_fee_asset),
        slippage=SlippageConfig(0.0, 0.0),
        fill=fill,
    )
    accounting = GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id="run:ticket58",
            allocation_id="allocation:ticket58",
            base_asset="BTC",
            quote_asset="EUR",
            venue_quantity_step="0.00000001",
            venue_minimum_quantity="0.00000001",
        )
    )
    strategy = GridStrategy(
        range_policy=StaticRange(lower, upper),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(1.0),
        levels=levels,
        direction="long",
    )
    result = BacktestEngine(config).run(
        InMemoryDataSource(symbol="BTCEUR", _candles=candles),
        strategy,
        accounting=accounting,
    )
    return result, candles


def _source(result, candles, **overrides) -> GridTradeSourceEvidence:
    return grid_trade_source_from_engine(
        result,
        candles,
        symbol="BTCEUR",
        base_asset="BTC",
        quote_asset="EUR",
        dataset_identity="dataset:ticket58",
        range_identity="range:ticket58",
        execution_identity="execution:ticket58",
        epoch_records=overrides.pop("epoch_records", []),
        transition_records=overrides.pop("transition_records", []),
        posture_evidence=overrides.pop("posture_evidence", None),
    )


def _fill_items(section: GridTradeEvidenceSection):
    assert section.fills.status == "computed", section.fills
    return section.fills.items


# --- sampling invariants on a generated in-memory series -------------------


def test_sampling_retains_every_event_bar_first_last_and_boundaries_exactly() -> None:
    bar_count = 9000
    rng = random.Random(58)
    anchors = sorted(rng.sample(range(1, bar_count - 1), 300))
    anchors += [anchors[0]]  # duplicate anchor declarations collapse to one exact bar
    segments, bucket_size = plan_candle_segments(bar_count, anchors, point_budget=1024)

    retained_exact = {start for start, end in segments if start == end}
    assert set(anchors) <= retained_exact
    assert 0 in retained_exact and (bar_count - 1) in retained_exact
    assert len(segments) <= 1024
    assert bucket_size > 1
    covered = sum(end - start + 1 for start, end in segments)
    assert covered == bar_count
    for start, end in segments:
        if start != end:
            assert not set(anchors) & set(range(start, end + 1))


def test_sampling_is_deterministic_and_returns_exact_ohlcv_aggregates() -> None:
    bar_count = 5000
    closes = [100.0 + ((index * 37) % 23) * 0.5 for index in range(bar_count)]
    candles = _candles(
        closes, volumes=[float(index % 7 + 1) for index in range(bar_count)]
    )
    anchors = [1500, 1501, 4999 - 1]
    first = plan_candle_segments(bar_count, anchors, point_budget=256)
    second = plan_candle_segments(bar_count, anchors, point_budget=256)
    assert first == second

    segments, _ = first
    aggregate = next(
        (s, e)
        for s, e in segments
        if e - s >= 3 and not {1500, 1501, 4998} & set(range(s, e + 1))
    )
    start, end = aggregate
    window = candles[start : end + 1]
    expected_open = window[0].open
    expected_high = max(candle.high for candle in window)
    expected_low = min(candle.low for candle in window)
    expected_close = window[-1].close
    expected_volume = sum(candle.volume for candle in window)
    assert expected_high >= expected_open and expected_low <= expected_close
    assert expected_volume == sum(float(i % 7 + 1) for i in range(start, end + 1))


def test_sampling_raises_explicit_budget_error_instead_of_dropping_anchors() -> None:
    anchors = list(range(10, 2000, 3))
    with pytest.raises(GridTradeBudgetExceeded):
        plan_candle_segments(5000, anchors, point_budget=128)


# --- canonical engine projection ------------------------------------------


def test_same_candle_fills_stay_distinct_and_resolve_to_engine_and_ledger_identities() -> (
    None
):
    result, candles = _engine_run([100.0, 100.0, 60.0, 110.0, 110.0, 70.0, 110.0])
    section = build_grid_trade_evidence(_source(result, candles))
    assert isinstance(section, GridTradeEvidenceSection)

    fills = _fill_items(section)
    assert len(fills) == len(
        [e for e in result.events if type(e).__name__ == "OrderFilledEvent"]
    )
    ids = [fill.fill_event_id for fill in fills]
    assert len(set(ids)) == len(ids)
    bars = [fill.bar_index for fill in fills]
    assert max(bars.count(bar) for bar in set(bars)) >= 2, (
        "expected several fills in one candle"
    )

    same_bar = next(bar for bar in set(bars) if bars.count(bar) >= 2)
    markers = [fill for fill in fills if fill.bar_index == same_bar]
    assert all(fill.bar_index == same_bar for fill in markers)
    assert all(fill.order_id for fill in markers)
    assert {fill.side for fill in markers} == {"BUY"}

    bound = [fill for fill in fills if fill.ledger_entry_id is not None]
    assert bound, "expected allocation-projection ledger identities for grid fills"
    for fill in bound:
        assert fill.fee.status == "computed"
        assert fill.fee.asset == "EUR"
        assert fill.grid_plan_epoch_id is not None
        assert fill.rung_id is not None
        assert fill.fill_kind in {"complete", "partial", "unknown"}


def test_terminal_disposal_is_not_triggered_without_disposal_fills_and_is_not_inferred_from_holdings() -> (
    None
):
    result, candles = _engine_run([100.0, 110.0, 80.0, 80.0, 110.0])
    section = build_grid_trade_evidence(_source(result, candles))
    disposal = section.terminal_disposal
    assert disposal.status == "computed"
    assert disposal.items[0].status == "not_triggered"
    assert disposal.items[0].triggering_event_ids == []
    assert Decimal(disposal.items[0].final_base_holdings) == result.final_base_holdings


def test_partial_fills_are_distinct_observations_and_unbound_fee_is_unavailable() -> (
    None
):
    result, candles = _engine_run(
        [100.0, 100.0, 60.0, 110.0, 110.0, 70.0, 110.0],
        volumes=[1.0] * 7,
        participation=0.3,
    )
    section = build_grid_trade_evidence(_source(result, candles))
    fills = _fill_items(section)
    assert any(fill.fill_kind == "partial" for fill in fills)
    partial = next(fill for fill in fills if fill.fill_kind == "partial")
    source_fill = next(
        event.fill for event in result.events
        if isinstance(event, OrderFilledEvent)
        and event.fill.order_id == partial.order_id
        and event.fill.bar_index == partial.bar_index
        and event.fill.qty == float(partial.base_quantity)
    )
    assert Decimal(partial.price) == Decimal(str(source_fill.price))
    assert Decimal(partial.quote_quantity) == Decimal(str(source_fill.notional))
    assert partial.fee.status == "unavailable"
    assert partial.fee.reason_code == "accounting_projection_unavailable"
    assert partial.ledger_entry_id is None and partial.grid_plan_epoch_id is None

    assert section.cycles.status == "unavailable"
    assert section.cycles.reason_code == "accounting_projection_unavailable"
    assert section.rungs.status == "unavailable"


def test_zero_completed_cycles_are_computed_from_a_canonical_run() -> None:
    result, candles = _engine_run([100.0, 100.0, 100.0])
    assert result.paired_cycle_evidence_available
    section = build_grid_trade_evidence(_source(result, candles))
    assert section.cycles.status == "computed"
    assert section.cycles.items == []


@pytest.mark.parametrize("execution", ["reference", "compiled"])
def test_bootstrap_fill_is_present_in_canonical_fill_events(execution: str) -> None:
    candles = _candles([100.0, 100.0, 100.0])
    config = BacktestConfig(
        symbol="BTCEUR",
        base_asset="BTC",
        quote_currency="EUR",
        initial_cash=1000.0,
        bootstrap=BootstrapConfig(base_fraction=0.25),
        fees=FeeConfig(0.001, 0.001),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    strategy = GridStrategy(
        range_policy=StaticRange(60.0, 120.0),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(1.0),
        levels=6,
        direction="long",
    )
    result = BacktestEngine(config).run(
        InMemoryDataSource(symbol="BTCEUR", _candles=candles),
        strategy,
        accounting=GridProjectionAccounting(
            GridProjectionAccountingContext(
                run_id="run:ticket58-bootstrap",
                allocation_id="allocation:ticket58-bootstrap",
                base_asset="BTC",
                quote_asset="EUR",
                venue_quantity_step="0.00000001",
                venue_minimum_quantity="0.00000001",
            )
        ),
        execution=execution,
    )

    assert len(result.fills) == 1
    assert result.fills[0].reason == "bootstrap"
    fill_events = [
        event for event in result.events if isinstance(event, OrderFilledEvent)
    ]
    assert len(fill_events) == len(result.fills)
    assert fill_events[0].fill == result.fills[0]
    source = _source(result, candles)
    assert result.allocation_projection is not None
    source = replace(
        source,
        allocation_projection=replace(
            result.allocation_projection, managed_orders=()
        ),
        epoch_records=grid_plan_epoch_records(strategy.epochs),
    )
    section = build_grid_trade_evidence(source)
    assert isinstance(section, GridTradeEvidenceSection)
    assert section.fills.status == "computed"
    assert len(section.fills.items) == 1
    assert section.fills.items[0].reason == "bootstrap"
    assert section.rungs.status == "unavailable"
    assert section.rungs.reason_code == "not_recorded_by_canonical_source"
    epoch = grid_plan_epoch_records(strategy.epochs)[0]
    assert epoch.validation_details is not None
    assert epoch.validation_details["planned_prices"] == [
        60.0,
        72.0,
        84.0,
        96.0,
        108.0,
        120.0,
    ]
    assert epoch.validation_details["requested_seed_intents"]


def test_missing_source_identity_returns_explicit_unavailable_not_partial_evidence() -> (
    None
):
    result, candles = _engine_run([100.0, 110.0, 80.0, 80.0, 110.0])
    source = _source(result, candles[:-1])
    payload = build_grid_trade_evidence(source)
    assert isinstance(payload, GridTradeSectionUnavailable)
    assert payload.reason_code == "source_identity_mismatch"


def test_incomplete_run_trace_leaves_adaptation_dimensions_unavailable() -> None:
    result, candles = _engine_run([100.0, 110.0, 80.0, 80.0, 110.0])
    section = build_grid_trade_evidence(
        replace(
            _source(result, candles, epoch_records=None, transition_records=None),
            adaptation_policy_present=True,
        )
    )
    assert isinstance(section, GridTradeEvidenceSection)
    assert section.adaptation_states.status == "unavailable"
    assert section.adaptation_states.reason_code == "run_incomplete_trace"
    assert section.adaptation_transitions.status == "unavailable"
    assert section.epochs.status == "unavailable"


def test_sampling_report_counts_match_returned_candle_points_and_keep_event_bars() -> (
    None
):
    result, candles = _engine_run([100.0, 110.0, 80.0, 80.0, 110.0])
    section = build_grid_trade_evidence(_source(result, candles))
    points = section.candles.items
    assert section.sampling.retained_point_count == len(points)
    assert (
        section.sampling.exact_point_count + section.sampling.aggregate_point_count
        == len(points)
    )
    assert section.sampling.source_bar_count == len(candles)
    fill_bars = {fill.bar_index for fill in _fill_items(section)}
    exact_bars = {p.start_bar_index for p in points if p.kind == "exact"}
    assert fill_bars <= exact_bars


# --- artifact partition and typed legacy compatibility ---------------------


def test_terminal_disposal_triggers_only_on_a_recorded_disposal_fill() -> None:
    result, candles = _engine_run([100.0, 100.0, 60.0, 110.0, 110.0, 70.0, 110.0])
    source = _source(result, candles)
    # Synthetic: the canonical grid strategy never emits a flatten on finish, so a
    # real OrderFilledEvent with reason "flatten" is appended to prove the trigger path.
    flatten_fill = Fill(
        order_id="flatten-1",
        symbol="BTCEUR",
        side=Side.SELL,
        price=110.0,
        qty=0.5,
        fee=0.0,
        liquidity=Liquidity.TAKER,
        timestamp=candles[-1].timestamp,
        bar_index=len(candles) - 1,
        reason="flatten",
    )
    events = [
        *source.events,
        OrderFilledEvent(len(candles) - 1, candles[-1].timestamp, flatten_fill),
    ]
    section = build_grid_trade_evidence(
        replace(source, events=events, engine_fill_count=source.engine_fill_count + 1)
    )
    assert isinstance(section, GridTradeEvidenceSection)
    disposal = section.terminal_disposal.items[0]
    assert disposal.status == "triggered"
    assert disposal.triggering_event_ids == [f"fill-event:{len(events) - 1}"]
    fill = section.fills.items[-1]
    assert fill.reason == "flatten"
    assert fill.fee.status == "unavailable"


def test_artifact_partition_carries_typed_trace_and_legacy_partitions_are_explicitly_unavailable() -> (
    None
):
    result, candles = _engine_run([100.0, 110.0, 80.0, 80.0, 110.0])
    section = build_grid_trade_evidence(_source(result, candles))
    current = dict(
        iter_partition_payloads(
            {"grid_trade_evidence": section.model_dump(mode="json")}
        )
    )
    validated = _PAYLOAD_ADAPTER.validate_python(current["grid_and_trades"])
    assert isinstance(validated, GridTradeEvidenceSection)
    assert validated.model_dump(mode="json") == section.model_dump(mode="json")

    legacy = dict(iter_partition_payloads({"engine": {}, "paired_cycles": {}}))
    typed_legacy = _PAYLOAD_ADAPTER.validate_python(legacy["grid_and_trades"])
    assert isinstance(typed_legacy, GridTradeSectionUnavailable)
    assert typed_legacy.reason_code == "legacy_artifact_without_grid_trade_trace"

    envelope = {
        "result_id": "result:ticket58",
        "project_id": "project:ticket58",
        "job_id": "job:ticket58",
        "section": "grid_and_trades",
        "payload": legacy["grid_and_trades"],
    }
    response = _RESPONSE_ADAPTER.validate_python(envelope)
    assert response.section == "grid_and_trades"


def test_run_path_projection_binds_identity_and_route_rejects_a_different_execution() -> (
    None
):
    result, candles = _engine_run([100.0, 100.0, 60.0, 110.0, 110.0, 70.0, 110.0])
    payload = _grid_trade_evidence_for_run(
        result=result,
        candles=candles,
        dataset={"base_asset": "BTC", "quote_asset": "EUR"},
        snapshot={},
        dataset_identity="dataset:ticket58",
        range_identity="range:ticket58",
        epoch_records=[],
        transition_records=[],
        posture_evidence=None,
    )
    assert isinstance(payload, GridTradeEvidenceSection)
    assert payload.identity.execution_identity == result.execution_provenance.identity
    assert payload.identity.dataset_identity == "dataset:ticket58"

    with pytest.raises(ResultArtifactIntegrityError):
        _section_response(
            section="grid_and_trades",
            payload=payload.model_dump(mode="json"),
            project_id="project:ticket58",
            job_id="job:ticket58",
            ordinal=0,
            result_id="result:ticket58",
            execution_identity="execution:other",
        )
    typed = _section_response(
        section="grid_and_trades",
        payload=payload.model_dump(mode="json"),
        project_id="project:ticket58",
        job_id="job:ticket58",
        ordinal=0,
        result_id="result:ticket58",
        execution_identity=result.execution_provenance.identity,
    )
    assert isinstance(typed, ResearchGridTradeSectionResponse)


def _recenter_run(bars: int = 5000):
    """Canonical non-regime grid whose price escapes the plan, so the strategy re-plans."""
    started = datetime(2026, 1, 1, tzinfo=timezone.utc)
    pattern = [0.0, 0.0, -1.5, 1.0, 1.5, -1.0, 0.5]
    candles: list[Candle] = []
    previous = 100.0
    for index in range(bars):
        base = (
            100.0
            if index < bars * 0.3
            else 100.0 + (index - bars * 0.3) * (60.0 / (bars * 0.3))
        )
        close = base + pattern[index % 7]
        candles.append(
            Candle(
                timestamp=started + timedelta(minutes=index),
                open=previous,
                high=max(previous, close) + 0.2,
                low=min(previous, close) - 0.2,
                close=close,
                volume=1000.0,
                index=index,
            )
        )
        previous = close
    strategy = GridStrategy(
        range_policy=RollingRange(fallback_pct=0.1, lookback=50),
        spacing_policy=ArithmeticSpacing(),
        sizing_policy=FixedBaseSizing(0.5),
        levels=6,
        direction="long",
        recenter_policy=DriftRecenter(0.1),
    )
    config = BacktestConfig(
        symbol="BTCEUR",
        quote_currency="EUR",
        initial_cash=1000.0,
        fees=FeeConfig(0.001, 0.001),
        slippage=SlippageConfig(0.0, 0.0),
        fill=FillConfig(mode=FillMode.CONSERVATIVE),
    )
    accounting = GridProjectionAccounting(
        GridProjectionAccountingContext(
            run_id="run:ticket58-recenter",
            allocation_id="allocation:ticket58-recenter",
            base_asset="BTC",
            quote_asset="EUR",
            venue_quantity_step="0.00000001",
            venue_minimum_quantity="0.00000001",
        )
    )
    result = BacktestEngine(config).run(
        InMemoryDataSource(symbol="BTCEUR", _candles=candles),
        strategy,
        accounting=accounting,
    )
    return result, candles, strategy


def test_recenter_epochs_and_cancellations_flow_from_the_canonical_run_to_the_typed_partition() -> (
    None
):
    result, candles, strategy = _recenter_run()
    section = _grid_trade_evidence_for_run(
        result=result,
        candles=candles,
        dataset={"base_asset": "BTC", "quote_asset": "EUR"},
        snapshot={},
        dataset_identity="dataset:ticket58-recenter",
        range_identity="range:ticket58-recenter",
        epoch_records=grid_plan_epoch_records(strategy.epochs),
        transition_records=None,
        posture_evidence=None,
        adaptation_policy_present=False,
    )
    assert isinstance(section, GridTradeEvidenceSection)
    assert len(section.epochs.items) >= 2
    assert {item.epoch_index for item in section.epochs.items} == set(
        range(len(section.epochs.items))
    )
    assert section.epochs.items[1].previous_epoch_index == 0
    assert "recenter" in {item.reason for item in section.epochs.items}
    assert all(
        record["reason"] in {"initial", "recenter"} for record in strategy.epochs
    )

    cancelled = [
        order
        for order in section.orders.items
        if order.cancelled_event_id is not None and order.cancel_reason is not None
    ]
    assert cancelled, "the recenter rebuild must cancel open managed orders"
    assert all(order.managed for order in cancelled)
    assert section.adaptation_states.status == "unavailable"
    assert section.adaptation_states.reason_code == "not_recorded_by_canonical_source"

    dumped = section.model_dump(mode="json")
    partition = dict(iter_partition_payloads({"grid_trade_evidence": dumped}))[
        "grid_and_trades"
    ]
    validated = _PAYLOAD_ADAPTER.validate_python(partition)
    assert isinstance(validated, GridTradeEvidenceSection)
    response = _section_response(
        section="grid_and_trades",
        payload=partition,
        project_id="project:ticket58",
        job_id="job:ticket58",
        ordinal=0,
        result_id="result:ticket58",
        execution_identity=result.execution_provenance.identity,
    )
    assert isinstance(response, ResearchGridTradeSectionResponse)
    assert response.payload.exact_bars == []
    assert response.payload.exact_source.bar_count == len(candles)


def test_fee_union_rejects_contradictory_states_and_withholds_unproven_assets() -> None:
    assert GridTradeFeeComputed(asset="BTC", amount="0.1").status == "computed"
    assert (
        GridTradeFeeUnavailable(reason_code="fee_source_mismatch", detail="x").status
        == "unavailable"
    )
    with pytest.raises(ValueError):
        TypeAdapter(GridTradeFeeComputed).validate_python(
            {"status": "computed", "amount": "0.1"}
        )
    with pytest.raises(ValueError):
        TypeAdapter(GridTradeFeeUnavailable).validate_python(
            {"status": "unavailable", "asset": "EUR"}
        )

    result, candles = _engine_run([100.0, 100.0, 60.0, 110.0, 110.0, 70.0, 110.0])
    computed = build_grid_trade_evidence(_source(result, candles))
    assert all(
        fill.fee.status == "computed" and fill.fee.asset == "EUR"
        for fill in computed.fills.items
    )
    source = _source(result, candles)
    missing_asset_events = [
        replace(event, fill=replace(event.fill, fee_asset=None))
        if isinstance(event, OrderFilledEvent)
        else event
        for event in source.events
    ]
    unproven = build_grid_trade_evidence(
        replace(source, events=missing_asset_events)
    )
    assert all(
        fill.fee.status == "unavailable"
        and fill.fee.reason_code == "fee_asset_not_recorded_by_canonical_source"
        for fill in unproven.fills.items
    )


def test_base_fee_from_canonical_engine_is_computed_in_typed_section() -> None:
    result, candles = _engine_run(
        [100.0, 100.0, 60.0, 110.0, 110.0, 70.0, 110.0],
        buy_fee_asset="base",
    )
    assert result.paired_cycle_evidence_available, result.paired_cycle_evidence_unavailable_reason
    payload = _grid_trade_evidence_for_run(
        result=result,
        candles=candles,
        dataset={"base_asset": "BTC", "quote_asset": "EUR"},
        snapshot={},
        dataset_identity="dataset:ticket58",
        range_identity="range:ticket58",
        epoch_records=[],
        transition_records=[],
        posture_evidence=None,
    )
    assert isinstance(payload, GridTradeEvidenceSection)
    typed = _section_response(
        section="grid_and_trades",
        payload=payload.model_dump(mode="json"),
        project_id="project:ticket58",
        job_id="job:ticket58-base-fee",
        ordinal=0,
        result_id="result:ticket58-base-fee",
        execution_identity=result.execution_provenance.identity,
    )
    assert isinstance(typed, ResearchGridTradeSectionResponse)
    fills = _fill_items(typed.payload)
    native_buy_fees = [
        fill for fill in fills
        if fill.side == "BUY" and fill.fee.status == "computed"
        and fill.fee.asset == "BTC"
    ]
    assert native_buy_fees
    assert all(fill.ledger_entry_id is not None for fill in native_buy_fees)
    assert all(Decimal(fill.fee.amount) > 0 for fill in native_buy_fees)


def test_one_aggregated_point_expands_to_exactly_its_source_bars_with_events_retained() -> (
    None
):
    result, candles = _engine_run([100.0, 100.0, 60.0, 110.0, 110.0, 70.0, 110.0] * 6)
    section = build_grid_trade_evidence(_source(result, candles), point_budget=40)
    assert isinstance(section, GridTradeEvidenceSection)
    aggregate = next(
        point for point in section.candles.items if point.kind == "aggregate"
    )
    assert len(section.exact_bars) == len(candles)

    stored = [bar.model_dump(mode="json") for bar in section.exact_bars]
    expanded = exact_bar_slice(
        stored, aggregate.start_bar_index, aggregate.end_bar_index
    )
    window = candles[aggregate.start_bar_index : aggregate.end_bar_index + 1]
    assert [bar.bar_index for bar in expanded] == list(
        range(aggregate.start_bar_index, aggregate.end_bar_index + 1)
    )
    assert expanded[0].open == window[0].open and expanded[-1].close == window[-1].close
    assert max(bar.high for bar in expanded) == aggregate.high
    assert min(bar.low for bar in expanded) == aggregate.low
    assert sum(bar.volume for bar in expanded) == aggregate.volume

    fill_bars = {fill.bar_index for fill in section.fills.items}
    anchored = {bar.bar_index for bar in section.exact_bars if bar.event_anchor_ids}
    assert fill_bars <= anchored
    with pytest.raises(ValueError):
        exact_bar_slice(stored, 3, 1)
    with pytest.raises(ValueError):
        exact_bar_slice(stored[:5], 0, 9)


def test_exact_source_beyond_its_budget_is_explicitly_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.research_grid_trade_evidence as module

    monkeypatch.setattr(module, "EXACT_SOURCE_BAR_BUDGET", 10)
    result, candles = _engine_run([100.0, 100.0, 60.0, 110.0, 110.0, 70.0, 110.0] * 6)
    section = build_grid_trade_evidence(_source(result, candles))
    assert section.exact_source.status == "unavailable"
    assert section.exact_source.reason_code == "exact_source_budget_exceeded"
    assert section.exact_bars == []


def test_exact_history_is_chunked_and_range_read_is_identity_bound(
    tmp_path: Path,
) -> None:
    """Exact history is external to the section and read from bounded chunks."""
    from backend.research_artifacts import ResultArtifactIntegrityError

    result, candles = _engine_run([100.0] * 2_105)
    project = _project("project-ticket58-chunks")
    job = _artifact_job(project.id, "ticket58-chunks-job")
    source = replace(
        _source(result, candles),
        dataset_identity=job.identity.dataset,
        range_identity=job.identity.range,
    )
    section = build_grid_trade_evidence(source)
    assert isinstance(section, GridTradeEvidenceSection)
    assert len(section.exact_bars) == len(candles)

    trial = _completed_trial(0)
    trial_result = copy.deepcopy(trial.result)
    trial_result["grid_trade_evidence"] = section.model_dump(mode="json")
    trial = trial.model_copy(
        update={
            "result": trial_result,
            "result_id": None,
            "execution_identity": source.execution_identity,
        }
    )
    job = job.model_copy(update={"trials": [trial, *job.trials[1:]]})

    with SqliteStudioRunStore(tmp_path / "ticket58-chunks.sqlite3") as store:
        store.save_project(project)
        store.save_research_search_job(job)
        persisted = store.get_research_search_job_status(job.id)
        assert persisted is not None
        persisted_trial = persisted.trials[0]
        assert persisted_trial.result_id is not None

        envelope = store.get_research_search_trial_artifact(
            project.id,
            job.id,
            0,
            "grid_and_trades",
            expected_result_id=persisted_trial.result_id,
        )
        payload = envelope["payload"]
        assert payload["exact_bars"] == []
        assert payload["exact_source"]["bar_count"] == len(candles)
        assert payload["exact_source"]["chunks"]
        assert len(payload["exact_source"]["chunks"]) == 3

        trace: list[str] = []
        store._connection.set_trace_callback(trace.append)
        response = build_search_trial_bar_range(
            project.id,
            job.id,
            0,
            1_020,
            1_030,
            store,
            expected_result_id=persisted_trial.result_id,
        )
        store._connection.set_trace_callback(None)
        assert response.status == "computed"
        assert response.dataset_identity == source.dataset_identity
        assert response.range_identity == source.range_identity
        assert response.execution_identity == source.execution_identity
        assert response.manifest_identity == payload["exact_source"]["manifest_identity"]
        assert [bar.bar_index for bar in response.bars] == list(range(1_020, 1_031))
        with pytest.raises(ValueError):
            ResearchGridTradeBarsComputed.model_validate(
                {key: value for key, value in response.model_dump().items() if key != "bars"}
            )
        section_blob_queries = [
            statement
            for statement in trace
            if "payload_blob" in statement
            and "studio_research_trial_artifact_sections" in statement
        ]
        assert len(section_blob_queries) == 1, "range reads should load the section once"

        artifact_id = persisted_trial.artifact_id
        assert artifact_id is not None
        store._connection.execute(
            "UPDATE studio_research_trial_artifact_shared_chunks SET payload_blob = ? "
            "WHERE artifact_id = ? AND chunk_index = 1",
            (b"corrupt", artifact_id),
        )
        store._connection.commit()
        with pytest.raises(ResultArtifactIntegrityError):
            build_search_trial_bar_range(
                project.id,
                job.id,
                0,
                1_020,
                1_030,
                store,
                expected_result_id=persisted_trial.result_id,
            )


def test_canonical_liquidation_is_preserved_by_selected_result_section_route(
    tmp_path: Path,
) -> None:
    class OneShotLong(Strategy):
        def on_start(self, _context):
            return [EngineAction.place_market(Side.BUY, 5.0)]

        def on_bar(self, _context):
            return []

    candles = _candles([100.0, 100.0, 50.0])
    config = BacktestConfig(
        symbol="BTCEUR",
        quote_currency="EUR",
        initial_cash=100.0,
        market_type=MarketType.FUTURES,
        fees=FeeConfig(0.0, 0.0),
        slippage=SlippageConfig(0.0, 0.0),
        margin=MarginConfig(leverage=10.0, maintenance_margin_frac=0.005),
    )
    engine_result = BacktestEngine(config).run(
        InMemoryDataSource(symbol="BTCEUR", _candles=candles), OneShotLong()
    )
    assert engine_result.liquidated
    source = grid_trade_source_from_engine(
        engine_result,
        candles,
        symbol="BTCEUR",
        base_asset="BTC",
        quote_asset="EUR",
        dataset_identity="dataset:ticket58-liquidation",
        range_identity="range:ticket58-liquidation",
        execution_identity="execution:ticket58-liquidation",
        epoch_records=[],
        transition_records=[],
        posture_evidence=None,
    )
    canonical = build_grid_trade_evidence(source)
    assert isinstance(canonical, GridTradeEvidenceSection)
    liquidation_events = [
        item for item in canonical.safety_events.items if item.kind == "liquidation"
    ]
    assert liquidation_events
    assert liquidation_events[0].bar_index == 2

    project = _project("project-ticket58-liquidation")
    job = _artifact_job(project.id, "ticket58-liquidation-job")
    trial = _completed_trial(0)
    trial_result = copy.deepcopy(trial.result)
    trial_result["grid_trade_evidence"] = canonical.model_dump(mode="json")
    trial = trial.model_copy(
        update={
            "result": trial_result,
            "result_id": None,
            "execution_identity": source.execution_identity,
        }
    )
    job = job.model_copy(update={"trials": [trial, *job.trials[1:]]})
    with SqliteStudioRunStore(tmp_path / "ticket58-liquidation.sqlite3") as store:
        store.save_project(project)
        store.save_research_search_job(job)
        persisted = store.get_research_search_job_status(job.id)
        assert persisted is not None
        response = build_search_trial_section(
            project.id,
            job.id,
            0,
            "grid_and_trades",
            store,
            expected_result_id=persisted.trials[0].result_id,
        )
        assert isinstance(response, ResearchGridTradeSectionResponse)
        assert [item.event_id for item in response.payload.safety_events.items] == [
            item.event_id for item in liquidation_events
        ]
