"""Reconciliation work across two disposable, correctly posted journal sizes."""

from datetime import timedelta
from time import perf_counter

import pytest

from gridlab.accounting.allocation import managed_order_state_batch
from gridlab.canonical.events import DomainTime
from gridlab.persistence import allocation_journal
from test_ticket164_testnet_runtime import _started_testnet_strategy_runtime, exact


@pytest.mark.parametrize("size", [64, 128])
def test_current_account_check_decodes_only_initial_funding_batch(tmp_path, monkeypatch, size):
    runtime, seed, context, _, _, placed, _, previewed = _started_testnet_strategy_runtime(
        tmp_path, case=f"reconciliation-cost-{size}",
    )
    journal = runtime._allocation_journal
    order = runtime.allocation_projection().managed_order(placed.managed_order_id)
    now = DomainTime(previewed.value + timedelta(seconds=1))
    for position in range(runtime.allocation_projection().processing_position + 1, size + 1):
        journal.append(managed_order_state_batch(
            run_id=seed.run_id, allocation_id=context.allocation_id,
            grid_plan_epoch_id=order.grid_plan_epoch_id, source_event_id=f"benchmark:{position}",
            event_time=now, processing_position=position, order_id=order.order_id,
            rung_id=order.rung_id, side=order.side, state=order.state,
            base_asset=order.base_asset, quote_asset=order.quote_asset,
            requested_base_quantity=exact(format(order.requested_base_quantity, "f")),
            fixed_quote_principal=exact(format(order.fixed_quote_principal, "f")),
            paired_rung_id=order.paired_rung_id, paired_price=exact(format(order.paired_price, "f")),
            venue_quantity_step=exact(format(order.venue_quantity_step, "f")),
            venue_minimum_quantity=exact(format(order.venue_minimum_quantity, "f")),
            lot_id=order.lot_id, paired_obligation_id=order.paired_obligation_id,
        ))
    decode = allocation_journal._decode_batch
    connect = runtime._connect
    decoded = []
    sql = []

    def observe_decode(payload):
        decoded.append(payload["processing_position"])
        return decode(payload)

    def observe_connect():
        connection = connect()
        connection.set_trace_callback(sql.append)
        return connection

    monkeypatch.setattr(allocation_journal, "_decode_batch", observe_decode)
    monkeypatch.setattr(runtime, "_connect", observe_connect)
    started = perf_counter()
    runtime.testnet_account_reconciliation_status(at=now)
    elapsed_ms = (perf_counter() - started) * 1000
    selects = sum(statement.lstrip().upper().startswith("SELECT") for statement in sql)
    print(f"posting_batches={size} decoded={len(decoded)} selects={selects} check_ms={elapsed_ms:.3f}")
    # Projection decoding validates the most recent batch plus its state.
    assert decoded == [size, 1]
    decoded.clear()
    journal.rebuild_projection()
    assert decoded == list(range(1, size + 1))
