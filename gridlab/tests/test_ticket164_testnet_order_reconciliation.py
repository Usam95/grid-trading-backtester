"""Offline Testnet order reconciliation across authenticated evidence sources."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from gridlab.accounting.allocation import Account
from gridlab.canonical.events import DomainTime
from gridlab.runtime.contracts import make_testnet_ingress_item
from gridlab.runtime.testnet import managed_client_order_id
from test_ticket164_testnet_runtime import (
    _new_execution,
    _new_update,
    _started_testnet_strategy_runtime,
    digest,
    exact,
)


@pytest.mark.parametrize(("cancel_first", "later_ms"), [(False, 0), (True, 0), (False, 1)])
def test_ticket164_terminal_order_with_equal_venue_time_reconciles(tmp_path, cancel_first, later_ms):
    runtime, seed, context, _, _, placed, _, previewed = _started_testnet_strategy_runtime(
        tmp_path, case="equal-order-time",
    )
    client = managed_client_order_id(placed)
    event_time = DomainTime(previewed.value + timedelta(seconds=1))
    base = exact("0.001")
    quote = exact(format(placed.price.decimal * base.decimal, "f"))
    partial = _new_update(
        seed=seed, generation_id=context.generation_id, account_scope_id=context.account_scope_id,
        client_order_id=client, original=exact(format(placed.quantity.decimal, "f")), status="PARTIALLY_FILLED",
        cumulative_base=base, cumulative_quote=quote, event_time=event_time, source_key="same-partial",
    )
    cancel = replace(
        partial, order_status="CANCELED",
        exchange_update_time=DomainTime(event_time.value + timedelta(milliseconds=later_ms)),
        source_event_identity="same-cancel", source_payload_sha256=digest("same-cancel"),
    )
    rest_cancel = replace(
        cancel, source_channel="binance-testnet-rest-order-query",
        source_event_identity="same-rest-cancel", source_payload_sha256=digest("same-rest-cancel"),
    )
    trade = _new_execution(
        seed=seed, generation_id=context.generation_id, account_scope_id=context.account_scope_id,
        trade_id=5571, client_order_id=client, base_quantity=base, quote_quantity=quote,
        price=placed.price, commission_quantity=exact("0"), commission_asset=None,
        event_time=event_time, channel="user-data-stream",
    )
    ordered = (cancel, partial) if cancel_first else (partial, cancel)
    late_partial = replace(
        partial, exchange_update_time=DomainTime(event_time.value + timedelta(milliseconds=2)),
        source_event_identity="late-partial", source_payload_sha256=digest("late-partial"),
    )
    for i, update in enumerate((*ordered, rest_cancel, rest_cancel, late_partial), start=1):
        received = DomainTime(event_time.value + timedelta(milliseconds=20 * i))
        observed = replace(update, received_time=received)
        receipt = runtime.admit_testnet_observation(
            order_update=observed,
            execution=replace(trade, received_time=received) if update is partial else None,
            admitted_at=received,
        )
        if receipt.admitted:
            runtime.process_next(committed_at=DomainTime(received.value + timedelta(milliseconds=1)))
    projection = runtime.allocation_projection()
    assert len(projection.fills) == 1
    assert projection.balance("USDT", Account.RESERVED) == 0
    assert projection.balance("USDT", Account.AVAILABLE) == Decimal("50") - quote.decimal
    assert projection.managed_order(placed.managed_order_id).state.value == "CANCELLED"
    assert not runtime.testnet_order_reconciliation_required(client)
    assert runtime.testnet_stop_budget_snapshot().stop_reason is None


@pytest.mark.parametrize("mismatch", ["symbol", "quantity"])
@pytest.mark.parametrize("normalized_only", [False, True])
def test_ticket164_contradictory_terminal_metadata_retains_reservation(tmp_path, mismatch, normalized_only):
    runtime, seed, context, _, _, placed, _, previewed = _started_testnet_strategy_runtime(
        tmp_path, case="contradictory-terminal-update",
    )
    client = managed_client_order_id(placed)
    update = _new_update(
        seed=seed, generation_id=context.generation_id, account_scope_id=context.account_scope_id,
        client_order_id=client, original=exact(format(placed.quantity.decimal, "f")), status="CANCELED",
        cumulative_base=exact("0"), cumulative_quote=exact("0"),
        event_time=DomainTime(previewed.value + timedelta(seconds=1)), source_key="contradictory-terminal",
    )
    contradiction = replace(
        update, **({"symbol": "ETHUSDT"} if mismatch == "symbol" else {"original_base_quantity": exact("0.12345")}),
    )
    reserved = runtime.allocation_projection().balance("USDT", Account.RESERVED)
    if normalized_only:
        with runtime._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            runtime._persist_testnet_observation(
                connection, item=make_testnet_ingress_item(order_update=contradiction),
                ingress_sequence=0, committed_at=update.received_time,
            )
    else:
        receipt = runtime.admit_testnet_observation(order_update=contradiction, admitted_at=update.received_time)
        assert receipt.admitted
        runtime.process_next(committed_at=DomainTime(update.received_time.value + timedelta(milliseconds=1)))
    assert runtime.allocation_projection().balance("USDT", Account.RESERVED) == reserved
    assert runtime.allocation_projection().managed_order(placed.managed_order_id).state.value == "ACTIVE"
    assert runtime.testnet_order_reconciliation_required(client)
    for channel, held in (("user-data-stream", True), ("binance-testnet-rest-order-query", False)):
        received = DomainTime(update.received_time.value + timedelta(milliseconds=10 if held else 20))
        matching = replace(
            update, received_time=received, source_channel=channel,
            source_event_identity=channel, source_payload_sha256=digest(channel),
        )
        assert runtime.admit_testnet_observation(order_update=matching, admitted_at=received).admitted
        runtime.process_next(committed_at=DomainTime(received.value + timedelta(milliseconds=1)))
        assert runtime.allocation_projection().balance("USDT", Account.RESERVED) == (reserved if held else 0)
        assert runtime.testnet_order_reconciliation_required(client) == held
        assert runtime.testnet_stop_budget_snapshot().stop_reason == "testnet_order_metadata_requires_reconciliation"
