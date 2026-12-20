"""Replay each financial cutoff of the two-epoch ETH Testnet run, without authority."""

from contextlib import closing
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3

import pytest

from gridlab.accounting.allocation import AllocationProjection, apply_posting_batch
from gridlab.persistence.allocation_journal import _decode_batch
from gridlab.runtime.testnet_stopped_exit import _custody


def test_each_epoch_cutoff_excludes_outside_holdings_and_tracks_every_lot():
    source = os.environ.get("GRIDLAB_STOPPED_PAIR_SOURCE")
    if not source:
        pytest.skip("requires the local two-epoch Testnet receipts")
    root = Path(source)
    uri = (root / "campaign.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute(
            "SELECT batch_json,batch_id,projection_fingerprint FROM "
            "testnet_admission_posting_batches ORDER BY processing_position"
        ).fetchall()
        assert len(rows) == 9
        previous = {}
        for cutoff, count in zip(
            ("00300", "00600", "00900", "01200", "01500", "terminal"),
            (0, 0, 1, 2, 2, 2),
            strict=True,
        ):
            report = json.loads((root / f"financial-{cutoff}.json").read_bytes())
            assert report["campaign_id"] == "7fc0e473526049b6a893e36653f5967b"
            assert report["source_coverage_complete"]
            assert (
                not report["unsettled_native_deltas"]
                and not report["unexplained_native_differences"]
            )
            assert not report["unresolved_execution_ids"] and not report["conflict_execution_ids"]
            outside = report["expected_unallocated_balances"]
            assert len(outside) == 550 and Decimal(outside["ETH"]) == Decimal("1.1187")
            assert outside.keys() == report["observed_account_balances"].keys()
            assert outside.keys() == report["canonical_account_balances"].keys()
            (grid,) = report["grids"]
            state = AllocationProjection.initial(grid["run_id"], grid["allocation_id"])
            for index, ref in enumerate(report["posting_references"]):
                payload, identity, digest = rows[index]
                batch = _decode_batch(json.loads(payload))
                state = apply_posting_batch(state, batch)
                assert state.last_invariants.passed
                assert identity == batch.batch_id == ref["batch_id"]
                assert ref["source_event_id"] == batch.source_event_id
                assert ref["processing_position"] == state.processing_position == index + 1
                assert digest == state.fingerprint == ref["projection_fingerprint"]
            assert state.fingerprint == grid["projection_fingerprint"]
            assert state.processing_position == grid["processing_position"]
            _custody(db, report, grid, state)
            executions = {e["execution_identity"]: e for e in report["executions"]}
            assert len(executions) == len(report["executions"]) == count
            assert previous.items() <= executions.items()
            previous = executions
            assert (
                len(state.lots)
                == len(grid["inventory_lots"])
                == len(state.pair_obligations)
                == count
            )
            assert len({lot.origin_epoch_id for lot in state.lots}) == count
            assert state.balance("ETH") == Decimal("0.0071") * count
            assert state.balance("USDT") == Decimal(45) - sum(
                Decimal(e["quote_quantity"]) for e in executions.values()
            )
            assert {row["lot_id"] for row in grid["inventory_lots"]} == {
                x.lot_id for x in state.lots
            }
            for row in grid["inventory_lots"]:
                lot = state.lot(row["lot_id"])
                assert lot.origin_epoch_id == row["origin_epoch_id"]
                assert lot.inventory_quantity == Decimal(row["inventory"])
                event = executions[row["latest_buy_fill_id"]]
                assert event["side"] == "BUY" and Decimal(event["fee_quantity"]) == 0
                sell = state.managed_order(row["paired_order_id"])
                assert sell.lot_id == lot.lot_id and sell.grid_plan_epoch_id == lot.origin_epoch_id
                assert sell.state.value == row["paired_order_state"]
                reserved = sum(
                    r.quantity for r in state.reservations if r.order_id == sell.order_id
                )
                assert reserved + lot.inventory_quantity == Decimal(event["base_quantity"])
                assert reserved == (0 if cutoff == "terminal" else Decimal("0.0071"))
