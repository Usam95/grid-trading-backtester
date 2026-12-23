import os
import json
from pathlib import Path
import sqlite3

import pytest

from gridlab.persistence.allocation_journal import _decode_projection
from gridlab.runtime.paper_campaign_reconciliation import (
    compare_paper_runtime_journal,
    reconcile_frozen_paper_orders,
)
from gridlab.runtime.paper_snapshot_codec import decode_snapshot


def test_comparison_requires_consistent_read_boundary():
    with sqlite3.connect(":memory:") as connection:
        with pytest.raises(ValueError, match="consistent transaction"):
            compare_paper_runtime_journal(connection, symbol="BTCUSDT", run_id="run")


@pytest.mark.parametrize("symbol", ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"])
def test_retained_opening_journal(symbol):
    root = os.environ.get("GRIDLAB_T181_EVIDENCE")
    if not root:
        pytest.skip("retained local evidence not supplied")
    path = Path(root) / "runtime" / f"{symbol}.sqlite3"
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        connection.execute("BEGIN")
        run = connection.execute("SELECT run_id FROM runtime_metadata").fetchone()[0]
        result = compare_paper_runtime_journal(connection, symbol=symbol, run_id=run)
        assert result.reconciled, result.findings
        assert len(result.matched_order_ids) == 1
        assert not result.pending_intent_ids
        with pytest.raises(ValueError, match="binding mismatch"):
            compare_paper_runtime_journal(connection, symbol=symbol, run_id="wrong")
        allocation = _decode_projection(
            json.loads(
                connection.execute("SELECT state_json FROM allocation_projection").fetchone()[0]
            )
        )
        snapshot = decode_snapshot(
            connection.execute(
                "SELECT payload FROM engineering_paper_snapshots WHERE run_id=?", (run,)
            ).fetchone()[0]
        )
        pending = ("sha256:pending",)
        unresolved = reconcile_frozen_paper_orders(
            symbol=symbol, allocation=allocation, snapshot=snapshot, pending_intent_ids=pending
        )
        assert unresolved.matched_order_ids == result.matched_order_ids
        assert unresolved.pending_intent_ids == pending
        assert not unresolved.reconciled
