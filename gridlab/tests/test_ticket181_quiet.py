from datetime import timedelta
import pytest
from test_ticket108_binance_public import (
    BinanceAggregateTradeReconciler, _aggregate_event, _aggregate_rest_row,
    _aggregate_rest_page, _RECEIVED, DomainTime,
)
from gridlab.runtime.paper_launch import _market_policy


@pytest.mark.parametrize("catch_up", [True, False])
def test_rest_bootstrap_in_flight_behind_first_websocket_trade(catch_up):
    reconciler = BinanceAggregateTradeReconciler(symbol="BTCUSDT", policy=_market_policy())
    reconciler.observe_websocket(
        _aggregate_event(101, received_time=_RECEIVED, generation_identity="grid"),
        now=_RECEIVED, monotonic_now=1,
    )
    def page(row, cursor, tick):
        return reconciler.apply_rest_page(
            _aggregate_rest_page([row], requested_from_id=cursor, response_received_at=_RECEIVED),
            now=_RECEIVED, monotonic_now=tick,
        )

    waiting = page(_aggregate_rest_row(100, trade_time_ms=1796165990000), None, 1.1)
    assert waiting.snapshot.state == "QUIET"
    assert not waiting.snapshot.locally_ready and not waiting.newly_reconciled
    assert waiting.snapshot.pending_aggregate_ids == (101,)
    if catch_up:
        bootstrap = page(_aggregate_rest_row(101), None, 1.2)
        assert not bootstrap.snapshot.locally_ready
        overlap = page(_aggregate_rest_row(101), 101, 1.3)
        assert overlap.snapshot.locally_ready
        assert overlap.snapshot.cursor == 101
    else:
        expired = reconciler.snapshot(
            now=DomainTime(_RECEIVED.value + timedelta(seconds=4)), monotonic_now=5,
        )
        assert expired.state == "STALE"
        assert not expired.locally_ready
