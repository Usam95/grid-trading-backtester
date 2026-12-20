from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from gridlab.runtime.contracts import TestnetAssetBalance
from gridlab.runtime.testnet_report_checkpoint import read_testnet_report_checkpoint
from test_ticket168_testnet_shared_admission import NOW
from test_ticket169_testnet_campaign_settlement import _account_state, _admitted, _execution, _n


class _Cursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def __iter__(self):
        return iter(self.fetchall())


class _SnapshotConnection:
    def __init__(self, connection, after_first_grid_read) -> None:
        self._connection = connection
        self._after_first_grid_read = after_first_grid_read
        self._triggered = False

    def execute(self, sql, parameters=()):
        cursor = self._connection.execute(sql, parameters)
        if "FROM testnet_admission_allocations ORDER BY grid_id" in sql and not self._triggered:
            self._triggered = True
            rows = cursor.fetchall()
            self._after_first_grid_read()
            return _Cursor(rows)
        return cursor

    def commit(self):
        return self._connection.commit()

    def close(self):
        return self._connection.close()


def test_readonly_report_is_one_snapshot_across_concurrent_fill_and_redacts_secrets(
    tmp_path: Path, monkeypatch,
) -> None:
    path = tmp_path / "campaign.sqlite3"
    _, admission, settlement, proposals, receipts = _admitted(path)
    with sqlite3.connect(path) as setup:
        setup.execute("PRAGMA journal_mode=WAL")
        before_positions = dict(setup.execute(
            "SELECT allocation_id,MAX(processing_position) FROM testnet_admission_posting_batches GROUP BY allocation_id"
        ))
    owner = settlement.order_owner(receipts["eth-a"].command.command_id)
    assert owner is not None
    execution = _execution(
        owner, proposals["eth-a"][1], trade_id=1701,
        quantity=proposals["eth-a"][1].base_quantity.decimal / 10,
        fee_asset="ETH", fee="0.00001",
    )
    original_connect = sqlite3.connect
    fired = False

    def connect(database, *args, **kwargs):
        nonlocal fired
        connection = original_connect(database, *args, **kwargs)
        if isinstance(database, str) and "mode=ro" in database and not fired:
            def commit_fill():
                nonlocal fired
                fired = True
                settlement.settle_execution(execution, recorded_at=NOW)
            return _SnapshotConnection(connection, commit_fill)
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)
    observation = _account_state(owner, (
        # Native totals are deliberately a reporting observation, not an asserted reconciliation.
        TestnetAssetBalance(asset="USDT", free=_n("150"), locked=_n("0")),
    ))
    first = read_testnet_report_checkpoint(
        path, observation=observation, cutoff=NOW, source_revision="local-revision-test",
        source_coverage_complete=True,
    ).to_payload()
    assert fired
    assert first["source_positions"]["execution_count"] == 0
    assert {grid["allocation_id"]: grid["processing_position"] for grid in first["grids"]} == before_positions

    monkeypatch.setattr(sqlite3, "connect", original_connect)
    later = read_testnet_report_checkpoint(
        path, observation=observation, cutoff=NOW, source_revision="local-revision-test",
        source_coverage_complete=True,
    ).to_payload()
    assert later["source_positions"]["execution_count"] == 1
    assert sum(grid["processing_position"] for grid in later["grids"]) == sum(before_positions.values()) + 1
    assert first["source_checkpoint_id"] != later["source_checkpoint_id"]
    rendered = json.dumps(later, sort_keys=True)
    for forbidden in ("api_key", "secret_key", "api_secret", "authorization", "password"):
        assert forbidden not in rendered.lower()
    assert all(isinstance(amount, str) for amount in later["canonical_account_balances"].values())
