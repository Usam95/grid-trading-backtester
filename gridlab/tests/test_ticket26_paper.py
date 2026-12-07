from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from gridlab.canonical.events import DomainTime
from gridlab.runtime import PaperExecutionState, PaperOrderRequest, PaperSimulationEngine


def _dt(value: str) -> DomainTime:
    return DomainTime(datetime.fromisoformat(value).astimezone(timezone.utc))


def _engine() -> PaperSimulationEngine:
    return PaperSimulationEngine(participation_cap=Decimal("0.05"))


def test_trade_through_fills_resting_buy() -> None:
    engine = _engine()
    order = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o1",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    fills = engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t1", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    )
    assert order.state is PaperExecutionState.ACKNOWLEDGED
    assert fills and fills[0].quantity == Decimal("0.5")


def test_queue_ahead_blocks_fill_until_cleared() -> None:
    engine = _engine()
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o2",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("100"),
        )
    )
    assert engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t2", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    ) == ()


def test_cancel_does_not_unfill_late_fill() -> None:
    engine = _engine()
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o3",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t3", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    )
    cancelled = engine.cancel("o3", cancelled_at=_dt("2026-08-25T10:00:02+00:00"))
    assert cancelled.state is PaperExecutionState.CANCELLED
    assert engine.state.fills


def test_confirmed_downtrend_refuses_new_buys() -> None:
    engine = _engine()
    order = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o4",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
            can_submit_buy=False,
        )
    )
    assert order.state is PaperExecutionState.REFUSED


def test_restart_round_trip_and_determinism() -> None:
    engine = _engine()
    request = PaperOrderRequest(
        schema_version="paper-order-request/v1",
        order_id="o5",
        symbol="BTCEUR",
        side="BUY",
        quantity=Decimal("1"),
        limit_price=Decimal("100"),
        submitted_at=_dt("2026-08-25T10:00:00+00:00"),
        queue_ahead=Decimal("0"),
    )
    engine.submit(request)
    event = type("E", (), {"kind": "TRADE", "source_event_key": "t5", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    engine.process_market_event(event)
    restored = PaperSimulationEngine.restore(engine.snapshot())
    assert restored.snapshot().state == engine.snapshot().state


def test_non_reusable_liquidity_is_not_double_counted() -> None:
    engine = _engine()
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o6",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o7",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    fills = engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t6", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    )
    assert sum(fill.quantity for fill in fills) <= Decimal("1")


def test_buy_fill_applies_fee_and_updates_balances() -> None:
    """BUY: debit quote (price*qty), credit base (qty - fee_in_base), fee charged in base."""
    engine = PaperSimulationEngine(
        participation_cap=Decimal("0.05"),
        initial_base=Decimal("0"),
        initial_quote=Decimal("1000"),
    )
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o8",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    fills = engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t7", "source_sequence": 1, "price": "99", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    )
    assert len(fills) == 1
    fill = fills[0]
    # Participation cap 0.05 * 10 = 0.5
    assert fill.quantity == Decimal("0.5")
    assert fill.price == Decimal("99")
    # Fee is 0.5 * 0.001 = 0.0005
    assert fill.fee == Decimal("0.0005")
    # Quote debit: 0.5 * 99 = 49.5
    # Base credit: 0.5 - 0.0005 = 0.4995
    assert engine.state.base_holdings == Decimal("0.4995")
    assert engine.state.quote_holdings == Decimal("950.5")


def test_sell_fill_applies_fee_and_updates_balances() -> None:
    """SELL: debit base (qty), credit quote (price*qty - fee_in_quote), fee charged in quote."""
    engine = PaperSimulationEngine(
        participation_cap=Decimal("0.05"),
        initial_base=Decimal("10"),
        initial_quote=Decimal("0"),
    )
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o9",
            symbol="BTCEUR",
            side="SELL",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    fills = engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t8", "source_sequence": 1, "price": "101", "quantity": "10", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    )
    assert len(fills) == 1
    fill = fills[0]
    # Participation cap 0.05 * 10 = 0.5
    assert fill.quantity == Decimal("0.5")
    assert fill.price == Decimal("101")
    # Notional: 0.5 * 101 = 50.5
    # Fee: 50.5 * 0.001 = 0.0505
    assert fill.fee == Decimal("0.0505")
    # Base debit: 0.5
    # Quote credit: 50.5 - 0.0505 = 50.4495
    assert engine.state.base_holdings == Decimal("9.5")
    assert engine.state.quote_holdings == Decimal("50.4495")


def test_multi_fill_sequence_produces_correct_ending_balances() -> None:
    """Multiple fills across BUY and SELL with fees produce exact correct ending balances."""
    engine = PaperSimulationEngine(
        participation_cap=Decimal("1.0"),
        initial_base=Decimal("5"),
        initial_quote=Decimal("500"),
    )
    # BUY 1 @ 100
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o10",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t9", "source_sequence": 1, "price": "99", "quantity": "1", "trade_time": _dt("2026-08-25T10:00:01+00:00"), "event_time": _dt("2026-08-25T10:00:01+00:00")})()
    )
    # After BUY: base = 5 + (1 - 0.001) = 5.999, quote = 500 - 99 = 401
    assert engine.state.base_holdings == Decimal("5.999")
    assert engine.state.quote_holdings == Decimal("401")
    
    # SELL 2 @ 105
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o11",
            symbol="BTCEUR",
            side="SELL",
            quantity=Decimal("2"),
            limit_price=Decimal("105"),
            submitted_at=_dt("2026-08-25T10:00:02+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    engine.process_market_event(
        type("E", (), {"kind": "TRADE", "source_event_key": "t10", "source_sequence": 2, "price": "106", "quantity": "2", "trade_time": _dt("2026-08-25T10:00:03+00:00"), "event_time": _dt("2026-08-25T10:00:03+00:00")})()
    )
    # After SELL: notional = 2 * 106 = 212, fee = 212 * 0.001 = 0.212
    # base = 5.999 - 2 = 3.999, quote = 401 + (212 - 0.212) = 612.788
    assert engine.state.base_holdings == Decimal("3.999")
    assert engine.state.quote_holdings == Decimal("612.788")
    
    # Balance records are updated
    assert len(engine.state.balances) == 2
    assert engine.state.balances[0].asset == "BASE"
    assert engine.state.balances[0].available == Decimal("3.999")
    assert engine.state.balances[1].asset == "QUOTE"
    assert engine.state.balances[1].available == Decimal("612.788")


def test_reconciliation_case_for_paper_simulation() -> None:
    """Paper engine produces a typed ReconciliationCase using Ticket 24's pattern."""
    from gridlab.runtime.reconciliation import ReconciliationScope, ReconciliationSectionKind
    
    engine = PaperSimulationEngine(
        participation_cap=Decimal("0.05"),
        initial_base=Decimal("10"),
        initial_quote=Decimal("500"),
    )
    run_id = "sha256:test_run_12345"
    evaluated_at = _dt("2026-08-25T10:00:00+00:00")
    
    case = engine.reconcile(
        scope=ReconciliationScope.PERIODIC,
        run_id=run_id,
        evaluated_at=evaluated_at,
        processing_sequence=1,
    )
    
    # Verify ReconciliationCase structure
    assert case.schema_version == "runtime-reconciliation-case/v1"
    assert case.scope is ReconciliationScope.PERIODIC
    assert case.run_id == run_id
    assert case.environment == "PAPER_SIMULATED"
    assert case.runtime_phase == "OPERATING"
    assert case.safety_posture == "PAPER_SELF_CONSISTENT"
    assert case.clean_stop is True
    assert case.complete is True
    assert case.unresolved_item_count == 0
    assert case.material_item_count == 0
    assert case.requires_operator_choice is False
    
    # All reconciliation sections present
    assert len(case.sections) == len(ReconciliationSectionKind)
    section_kinds = {section.kind for section in case.sections}
    assert section_kinds == set(ReconciliationSectionKind)
    
    # Each section has reconciled items (paper is self-consistent)
    for section in case.sections:
        assert len(section.items) >= 1
        for item in section.items:
            assert item.state.value == "RECONCILED"
            assert item.source == "PAPER_SIMULATED"


def test_confirmed_uptrend_refuses_new_sells() -> None:
    """Confirmed-uptrend adaptation state refuses new SELL orders."""
    engine = _engine()
    order = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o_uptrend",
            symbol="BTCEUR",
            side="SELL",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
            can_submit_sell=False,
        )
    )
    assert order.state is PaperExecutionState.REFUSED
    assert order.refusal_reason == "confirmed_uptrend_no_new_sells"


def test_ranging_neutral_accepts_both_sides() -> None:
    """Ranging/neutral adaptation state accepts both BUY and SELL orders."""
    engine = _engine()
    buy_order = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o_range_buy",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
            regime_state="RANGING",
        )
    )
    sell_order = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o_range_sell",
            symbol="BTCEUR",
            side="SELL",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
            regime_state="RANGING",
        )
    )
    assert buy_order.state is PaperExecutionState.ACKNOWLEDGED
    assert sell_order.state is PaperExecutionState.ACKNOWLEDGED


def test_insufficient_evidence_fail_closed_refuses_both_sides() -> None:
    """Insufficient-evidence/uncertain adaptation state fails closed, refusing all new orders."""
    engine = _engine()
    buy_order = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o_uncertain_buy",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
            regime_state="INSUFFICIENT_EVIDENCE",
        )
    )
    sell_order = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o_uncertain_sell",
            symbol="BTCEUR",
            side="SELL",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
            regime_state="INSUFFICIENT_EVIDENCE",
        )
    )
    assert buy_order.state is PaperExecutionState.REFUSED
    assert buy_order.refusal_reason == "insufficient_evidence_fail_closed"
    assert sell_order.state is PaperExecutionState.REFUSED
    assert sell_order.refusal_reason == "insufficient_evidence_fail_closed"


def test_recovery_transition_from_downtrend_to_normal() -> None:
    """Recovery/re-arm transition: downtrend guard rejects, then normal state accepts."""
    engine = _engine()
    # Initially in confirmed-downtrend: refuse BUY
    refused_buy = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o_down_refused",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
            can_submit_buy=False,
        )
    )
    assert refused_buy.state is PaperExecutionState.REFUSED
    
    # Transition back to normal: accept BUY
    accepted_buy = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o_normal_accepted",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:01+00:00"),
            queue_ahead=Decimal("0"),
            can_submit_buy=True,
            regime_state="NORMAL",
        )
    )
    assert accepted_buy.state is PaperExecutionState.ACKNOWLEDGED
    
    # Verify both orders are recorded in state
    assert len(engine.state.orders) == 2
    assert engine.state.orders[0].state is PaperExecutionState.REFUSED
    assert engine.state.orders[1].state is PaperExecutionState.ACKNOWLEDGED


def test_rate_limit_refuses_orders_past_threshold() -> None:
    """Rate-limit condition: engine refuses additional orders past max_open_orders threshold."""
    engine = PaperSimulationEngine(
        participation_cap=Decimal("0.05"),
        max_open_orders=2,
    )
    # Submit 2 orders (at limit)
    o1 = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o_limit_1",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    o2 = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o_limit_2",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:01+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    assert o1.state is PaperExecutionState.ACKNOWLEDGED
    assert o2.state is PaperExecutionState.ACKNOWLEDGED
    
    # Third order exceeds limit and is refused
    o3 = engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="o_limit_3",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:02+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    assert o3.state is PaperExecutionState.REFUSED
    assert o3.refusal_reason == "rate_limit_max_open_orders_exceeded"


def test_ambiguous_cancel_pattern_rejects_multiple_matches() -> None:
    """Ambiguous cancel command: engine rejects pattern matching multiple orders rather than guessing."""
    engine = _engine()
    # Submit multiple orders with similar IDs
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="order_abc_1",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:00+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    engine.submit(
        PaperOrderRequest(
            schema_version="paper-order-request/v1",
            order_id="order_abc_2",
            symbol="BTCEUR",
            side="BUY",
            quantity=Decimal("1"),
            limit_price=Decimal("100"),
            submitted_at=_dt("2026-08-25T10:00:01+00:00"),
            queue_ahead=Decimal("0"),
        )
    )
    
    # Ambiguous cancel pattern "order_abc_*" matches both orders
    try:
        engine.cancel("order_abc_*", cancelled_at=_dt("2026-08-25T10:00:02+00:00"))
        assert False, "Expected ValueError for ambiguous cancel pattern"
    except ValueError as e:
        assert "ambiguous_cancel_pattern_matches_multiple_orders" in str(e)
        assert "2 matches" in str(e)


def test_paper_mode_adapter_integration() -> None:
    """PaperModeAdapter exposes local acknowledgements through ModeAdapter."""
    from gridlab.runtime import PaperModeAdapter
    
    adapter = PaperModeAdapter()
    
    # Verify adapter environment
    assert adapter.environment == "PAPER_SIMULATED"
    
    # Create a mock command intent
    command = type("MockCommand", (), {
        "schema_version": "runtime-command-intent/v1",
        "command_id": "sha256:test_command_123",
        "managed_order_id": "sha256:test_order_456",
        "command_kind": "PLACE_RUNG_ORDER",
    })()
    
    dispatched_at = _dt("2026-08-25T10:00:00+00:00")
    
    # Dispatch returns AdapterDispatchResult with ingress item
    result = adapter.dispatch(command, attempt_number=1, dispatched_at=dispatched_at)
    
    assert result.schema_version == "runtime-adapter-dispatch-result/v1"
    assert result.command_id == "sha256:test_command_123"
    assert result.transmitted is True
    assert result.reason == "paper_simulation_acknowledged"
    
    # Ingress item carries command observation
    assert result.ingress_item is not None
    assert result.ingress_item.kind.value == "COMMAND_ACKNOWLEDGEMENT"
    assert result.ingress_item.command_observation is not None
    assert result.ingress_item.command_observation.acknowledgement.value == "ACCEPTED"
    assert result.ingress_item.command_observation.venue_order_state.value == "OPEN"
    assert result.ingress_item.command_observation.venue_order_id.startswith("sha256:")
    
    # Verify adapter follows ModeAdapter protocol (same interface as DeterministicFakeVenueAdapter)
    from gridlab.runtime import DeterministicFakeVenueAdapter
    fake_adapter = DeterministicFakeVenueAdapter()
    # Both adapters have environment and dispatch(command, attempt_number, dispatched_at)
    assert hasattr(adapter, "environment") and hasattr(adapter, "dispatch")
    assert hasattr(fake_adapter, "environment") and hasattr(fake_adapter, "dispatch")


def test_paper_mode_adapter_retry_identity_is_stable() -> None:
    from gridlab.runtime import PaperModeAdapter

    adapter = PaperModeAdapter()
    command = type("MockCommand", (), {
        "schema_version": "runtime-command-intent/v1",
        "command_id": "sha256:test_command_123",
        "managed_order_id": "sha256:test_order_456",
        "command_kind": "PLACE_RUNG_ORDER",
    })()
    dispatched_at = _dt("2026-08-25T10:00:00+00:00")

    first = adapter.dispatch(command, attempt_number=1, dispatched_at=dispatched_at)
    repeated = adapter.dispatch(command, attempt_number=1, dispatched_at=dispatched_at)
    retry = adapter.dispatch(command, attempt_number=2, dispatched_at=dispatched_at)
    fresh = PaperModeAdapter().dispatch(
        command,
        attempt_number=1,
        dispatched_at=dispatched_at,
    )

    first_ingress = first.ingress_item
    repeated_ingress = repeated.ingress_item
    retry_ingress = retry.ingress_item
    fresh_ingress = fresh.ingress_item
    assert first_ingress is not None
    assert repeated_ingress is not None
    assert retry_ingress is not None
    assert fresh_ingress is not None
    first_observation = first_ingress.command_observation
    retry_observation = retry_ingress.command_observation
    assert first_observation is not None
    assert retry_observation is not None

    assert first_observation.venue_order_id == retry_observation.venue_order_id
    assert first_ingress.event.source_sequence == repeated_ingress.event.source_sequence == 1
    assert retry_ingress.event.source_sequence == 2
    assert first_ingress.event.source_event_key == repeated_ingress.event.source_event_key
    assert first_ingress.event == repeated_ingress.event == fresh_ingress.event
    assert first_ingress.event.source_event_key != retry_ingress.event.source_event_key
