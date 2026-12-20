from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BINANCE_AGGREGATE_TRADES_REST_ENDPOINT,
    BinanceAggregateTradeObservationRecord,
    BinanceAggregateTradeRestObservation,
)
from gridlab.runtime.market_data import (
    BestBidOffer,
    MarketAggregateTrade,
    MarketDataGeneration,
    MarketTrade,
)
from gridlab.runtime.paper import (
    PaperExecutionState,
    PaperOrderRequest,
    PaperSimulationEngine,
)
from gridlab.runtime.paper_launch import _snapshot_fee_totals


def _time(second: int = 0) -> DomainTime:
    return DomainTime(datetime(2026, 12, 4, 12, 0, second, tzinfo=timezone.utc))


def _engine(*, fee_asset: str = "BTC") -> PaperSimulationEngine:
    return PaperSimulationEngine(
        participation_cap=Decimal("0.05"),
        initial_base=Decimal("1"),
        initial_quote=Decimal("1000"),
        execution_profile="ENGINEERING_PAPER",
        fee_rate=Decimal("0.01"),
        fee_asset=fee_asset,
        base_asset="BTC",
        quote_asset="EUR",
        market_data_policy_identity="sha256:" + "4" * 64,
    )


def _request(
    *,
    side: str = "BUY",
    quantity: str = "0.1",
    price: str = "101",
    submitted_at: DomainTime | None = None,
) -> PaperOrderRequest:
    return PaperOrderRequest(
        schema_version="paper-order-request/v1",
        order_id="managed-1",
        symbol="BTCEUR",
        side=side,
        quantity=Decimal(quantity),
        limit_price=Decimal(price),
        submitted_at=submitted_at or _time(),
        queue_ahead=Decimal("0"),
        strategy_intent_id="sha256:" + "a" * 64,
        epoch_id="epoch-7",
        rung_id="rung:2",
        paired_rung_id="rung:3",
    )


def _aggregate_record(
    *,
    aggregate_id: int = 1,
    price: str = "100",
    quantity: str = "10",
    generation_identity: str = "generation-1",
    policy_identity: str = "sha256:" + "4" * 64,
) -> BinanceAggregateTradeObservationRecord:
    response_time = _time(1)
    row = '{"a":1,"p":"100","q":"10"}'
    row_hash = hashlib.sha256(row.encode("utf-8")).hexdigest()
    trade = MarketAggregateTrade(
        schema_version="market-aggregate-trade/v1",
        source_event_key=f"aggregate:{aggregate_id}",
        source_sequence=aggregate_id,
        symbol="BTCEUR",
        aggregate_id=aggregate_id,
        first_trade_id=aggregate_id,
        last_trade_id=aggregate_id,
        trade_time=response_time,
        received_time=response_time,
        price=price,
        quantity=quantity,
        buyer_is_maker=False,
        is_best_match=True,
    )
    observation = BinanceAggregateTradeRestObservation(
        schema_version="binance-aggregate-trade-rest-observation/v2",
        aggregate_trade=trade,
        request_identity="sha256:" + "1" * 64,
        page_identity="sha256:" + "2" * 64,
        page_position=0,
        endpoint=BINANCE_AGGREGATE_TRADES_REST_ENDPOINT,
        requested_from_id=aggregate_id,
        limit=1,
        request_started_at=_time(),
        response_received_at=response_time,
        request_duration_seconds=0.1,
        source_row_payload=row,
        source_row_payload_sha256=row_hash,
        page_source_payload_sha256="3" * 64,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://stream.binance.com:9443/ws",
        subscriptions=("btceur@aggTrade",),
        source_identity=generation_identity,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=_time(),
        ended_at=None,
    )
    return BinanceAggregateTradeObservationRecord(
        generation=generation,
        policy_identity=policy_identity,
        observation=observation,
    )


def test_engineering_paper_requires_explicit_fee_and_asset_policy() -> None:
    with pytest.raises(ValueError, match="explicit fee, asset, and market-data policy"):
        PaperSimulationEngine(
            participation_cap=Decimal("0.05"),
            execution_profile="ENGINEERING_PAPER",
        )


def test_engineering_paper_refuses_orders_without_canonical_rung_provenance() -> None:
    engine = _engine()

    with pytest.raises(ValueError, match="requires exact strategy, epoch, and rung provenance"):
        engine.submit(replace(_request(), strategy_intent_id=None))


def test_engineering_acceptance_identity_binds_exact_terms_and_policy() -> None:
    first = _engine().submit(_request())
    second = _engine().submit(_request())

    assert first.state is PaperExecutionState.ACKNOWLEDGED
    assert first.quantity == Decimal("0.1")
    assert first.limit_price == Decimal("101")
    assert first.accepted_quantity == Decimal("0.1")
    assert first.accepted_price == Decimal("101")
    assert first.schema_version == "paper-order-record/v2"
    assert first.strategy_intent_id == "sha256:" + "a" * 64
    assert first.epoch_id == "epoch-7"
    assert first.rung_id == "rung:2"
    assert first.paired_rung_id == "rung:3"
    assert first.accepted_order_id is not None
    assert first.accepted_order_id == second.accepted_order_id
    assert first.accepted_order_id != _engine(fee_asset="EUR").submit(_request()).accepted_order_id


def test_engineering_paper_refuses_non_reconciled_trade_and_bbo_inputs() -> None:
    engine = _engine()
    engine.submit(_request())
    bbo = BestBidOffer(
        schema_version="market-bbo/v1",
        source_event_key="bbo-1",
        source_sequence=1,
        symbol="BTCEUR",
        event_time=_time(),
        received_time=_time(),
        bid_price="99",
        bid_quantity="1",
        ask_price="100",
        ask_quantity="1",
    )
    raw_trade = MarketTrade(
        schema_version="market-trade/v1",
        source_event_key="trade-1",
        source_sequence=1,
        symbol="BTCEUR",
        trade_time=_time(),
        received_time=_time(),
        price="99",
        quantity="1",
        side="BUY",
    )
    with pytest.raises(ValueError, match="reconciled REST aggregate-trade evidence"):
        engine.process_market_event(bbo)
    with pytest.raises(ValueError, match="reconciled REST aggregate-trade evidence"):
        engine.process_market_event(raw_trade)
    with pytest.raises(ValueError, match="outside the configured Paper source policy"):
        engine.process_market_event(_aggregate_record(policy_identity="sha256:" + "5" * 64))


@pytest.mark.parametrize(
    ("fee_asset", "expected_base", "expected_quote", "expected_fee", "balance_assets"),
    [
        ("BTC", Decimal("1.099"), Decimal("990"), Decimal("0.001"), ("BTC", "EUR")),
        ("EUR", Decimal("1.1"), Decimal("989.9"), Decimal("0.1"), ("BTC", "EUR")),
    ],
)
def test_engineering_paper_uses_explicit_fee_asset_and_exact_reconciled_liquidity(
    fee_asset: str,
    expected_base: Decimal,
    expected_quote: Decimal,
    expected_fee: Decimal,
    balance_assets: tuple[str, str],
) -> None:
    engine = _engine(fee_asset=fee_asset)
    order = engine.submit(_request())

    fills = engine.process_market_event(_aggregate_record())

    assert len(fills) == 1
    assert fills[0].quantity == Decimal("0.1")
    assert fills[0].price == Decimal("100")
    assert fills[0].fee == expected_fee
    assert _snapshot_fee_totals(engine.snapshot()) == {fee_asset: str(fills[0].fee)}
    assert engine.state.base_holdings == expected_base
    assert engine.state.quote_holdings == expected_quote
    assert tuple(balance.asset for balance in engine.state.balances) == balance_assets
    assert fills[0].evidence[0].details[1][1] == "generation-1"
    assert order.accepted_order_id is not None


def test_engineering_paper_does_not_fill_from_a_trade_before_order_acceptance() -> None:
    engine = _engine()
    order = engine.submit(_request(submitted_at=_time(2)))
    before = engine.state

    fills = engine.process_market_event(_aggregate_record())

    assert fills == ()
    assert engine.state.base_holdings == before.base_holdings
    assert engine.state.quote_holdings == before.quote_holdings
    assert engine.state.orders[0].order_id == order.order_id
    assert engine.state.orders[0].state is PaperExecutionState.ACKNOWLEDGED


@pytest.mark.parametrize(
    ("fee_asset", "expected_base", "expected_quote", "expected_fee"),
    [
        ("BTC", Decimal("0.899"), Decimal("1010"), Decimal("0.001")),
        ("EUR", Decimal("0.9"), Decimal("1009.9"), Decimal("0.1")),
    ],
)
def test_engineering_sell_fee_is_charged_to_the_declared_asset(
    fee_asset: str,
    expected_base: Decimal,
    expected_quote: Decimal,
    expected_fee: Decimal,
) -> None:
    engine = _engine(fee_asset=fee_asset)
    engine.submit(_request(side="SELL", price="99"))

    fills = engine.process_market_event(_aggregate_record())

    assert len(fills) == 1
    assert fills[0].fee == expected_fee
    assert engine.state.base_holdings == expected_base
    assert engine.state.quote_holdings == expected_quote


def test_engineering_paper_rejects_partial_fill_before_state_mutation() -> None:
    engine = _engine()
    engine.submit(_request(quantity="1"))
    before = engine.state

    with pytest.raises(ValueError, match="partial_grid_fills_are_not_supported"):
        engine.process_market_event(_aggregate_record(quantity="10"))

    assert engine.state == before


def test_engineering_aggregate_identity_deduplicates_across_generations_and_restore() -> None:
    engine = _engine()
    engine.submit(_request())
    first = engine.process_market_event(_aggregate_record())
    pending = replace(_request(), order_id="managed-2")
    engine.submit(pending)
    snapshot = engine.snapshot()
    assert snapshot.schema_version == "paper-simulation-snapshot/v2"
    restored = PaperSimulationEngine.restore(engine.snapshot())

    assert first
    assert (
        restored.process_market_event(_aggregate_record(generation_identity="generation-2")) == ()
    )
    assert restored.state.orders[-1].state is PaperExecutionState.ACKNOWLEDGED
