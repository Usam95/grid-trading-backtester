from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from gridlab.accounting.allocation import apply_posting_batch, restore_paired_sell_batch
from gridlab.canonical.events import DomainTime
from gridlab.persistence.allocation_journal import _decode_batch
from gridlab.runtime.testnet_exit_settlement import _settle_trades
from gridlab.runtime.testnet_stopped_exit import _projection, stopped_exit, stopped_exits


def test_two_epoch_stopped_inventory_has_no_implicit_sell_selection():
    source = os.environ.get("GRIDLAB_STOPPED_PAIR_SOURCE")
    if not source:
        pytest.skip("requires the local two-epoch Testnet receipts")
    path = Path(source)
    exits = stopped_exits(path)
    assert len({x.pair.origin_epoch_id for x in exits}) == 2
    assert len({x.pair.lot_id for x in exits}) == 2
    assert len(exits) == 2
    assert {(x.buy_venue_order_id, x.sell_venue_order_id, x.quantity, x.target) for x in exits} == {
        ("3286163", "3288402", Decimal("0.0071"), Decimal("1394.59")),
        ("3288885", "3289317", Decimal("0.0071"), Decimal("1392.06")),
    }
    with pytest.raises(ValueError, match="exactly one"):
        stopped_exit(path)


@pytest.mark.parametrize("reverse", [False, True])
def test_offline_two_epoch_exit_replay_preserves_sibling_and_fees(reverse):
    source = os.environ.get("GRIDLAB_STOPPED_PAIR_SOURCE")
    if not source:
        pytest.skip("requires the local two-epoch Testnet receipts")
    path = Path(source)
    ledger = json.loads((path / "financial-terminal.json").read_bytes())
    uri = (path / "campaign.sqlite3").as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        state = _projection(db, ledger, ledger["grids"][0])
    exits = sorted(stopped_exits(path), key=lambda x: x.target, reverse=reverse)
    assert len(exits) == 2
    expected = Decimal("25.234665")
    for index, lot in enumerate(exits):
        stamp = datetime.fromisoformat(ledger["cutoff"]) + timedelta(seconds=10 + index * 10)
        at = DomainTime(stamp)
        order_id = f"offline-{index}"
        reserve = restore_paired_sell_batch(
            allocation=state,
            cancelled_order_id=lot.pair.paired_order_id,
            order_id=order_id,
            reservation_id=f"reserve-{index}",
            source_event_id=f"offline-review-{index}",
            event_time=at,
        )
        reserved = apply_posting_batch(state, reserve)
        assert reserved.last_invariants.passed
        restored = SimpleNamespace(
            order_id=order_id,
            obligation=lot.pair.obligation_id,
            fingerprint=reserved.fingerprint,
            preview=SimpleNamespace(generation_id="sha256:" + "a" * 64, previewed_at=at),
        )
        order = dict(
            orderId=99001 + index,
            clientOrderId=order_id,
            status="FILLED",
            executedQty=str(lot.quantity),
            cummulativeQuoteQty=str(lot.target * lot.quantity),
        )
        trades = [
            dict(
                symbol=lot.symbol,
                orderId=order["orderId"],
                id=990001 + index * 2 + i,
                isBuyer=False,
                isMaker=True,
                time=int(stamp.timestamp() * 1000) + 1000 + i,
                price=str(lot.target),
                qty=str(q),
                quoteQty=str(q * lot.target),
                commissionAsset="USDT",
                commission="0.001",
            )
            for i, q in enumerate((Decimal("0.003"), Decimal("0.0041")))
        ]
        end = DomainTime(stamp + timedelta(seconds=3))
        with pytest.raises(ValueError, match="duplicate restored execution"):
            _settle_trades(lot, restored, reserved, ledger, order, [trades[0], trades[0]], end)
        with pytest.raises(ValueError, match="duplicate restored execution"):
            wrong = dict(trades[0], orderId=order["orderId"] + 1)
            _settle_trades(lot, restored, reserved, ledger, order, [wrong, trades[1]], end)
        settled, batches, _ = _settle_trades(lot, restored, reserved, ledger, order, trades, end)
        replay = apply_posting_batch(state, reserve)
        assert len(batches) == 2
        for step, batch in enumerate(batches):
            replay = apply_posting_batch(replay, _decode_batch(json.loads(json.dumps(batch))))
            assert replay.last_invariants.passed
            if step == 0:
                assert replay.balance("ETH") == state.balance("ETH") - Decimal("0.003")
                assert replay.balance("USDT") == expected + Decimal("0.003") * lot.target - Decimal(
                    "0.001"
                )
        assert replay.fingerprint == settled.fingerprint
        assert settled.last_invariants.passed
        expected += lot.quantity * lot.target - Decimal("0.002")
        assert settled.balance("USDT") == expected
        assert settled.balance("ETH") == Decimal("0.0071") * (1 - index)
        assert len(settled.completed_cycles) == index + 1
        assert {x.lot_id for x in settled.lots if x.inventory_quantity} == {
            x.pair.lot_id for x in exits[index + 1 :]
        }
        state = settled
    assert state.balance("USDT") == Decimal("45.01588")
