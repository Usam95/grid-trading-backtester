"""Focused economic outcome export tests with local SQLite evidence."""

import json
import sqlite3
from types import SimpleNamespace

import pytest

from gridlab.runtime import replay_outcomes


def _testnet_source(path, *, terminal=True):
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE testnet_campaign_executions (
            execution_identity TEXT, economic_facts_identity TEXT, execution_json TEXT,
            status TEXT, allocation_id TEXT, posting_batch_id TEXT
        );
        CREATE TABLE testnet_campaign_execution_conflicts (conflict_id TEXT);
        CREATE TABLE testnet_campaign_settlement_quarantines (command_id TEXT);
        CREATE TABLE testnet_campaign_reconciliation_holds (cleared_at TEXT);
        CREATE TABLE testnet_admission_posting_batches (batch_id TEXT);
        INSERT INTO testnet_admission_posting_batches VALUES ('posting-1');
        CREATE TABLE testnet_admission_allocations (
            allocation_id TEXT, run_id TEXT, projection_json TEXT, fingerprint TEXT
        );
        INSERT INTO testnet_admission_allocations VALUES ('allocation-1','run-1','{}','fp-1');
        CREATE TABLE testnet_admission_order_owners (
            managed_order_id TEXT, venue_order_id TEXT, symbol TEXT, allocation_id TEXT
        );
        INSERT INTO testnet_admission_order_owners
            VALUES ('managed-order-secret-like','venue-order-1','BTCUSDT','allocation-1');
        INSERT INTO testnet_admission_order_owners
            VALUES ('managed-unfilled',NULL,'BTCUSDT','allocation-1');
        """
    )
    execution = {
        "managed_order_id": "managed-order-secret-like",
        "venue_order_id": "venue-order-1", "symbol": "BTCUSDT", "side": "BUY",
        "trade_id": "trade-1", "last_base_quantity": {"value": "0.01"},
        "last_quote_quantity": {"value": "600"}, "last_price": {"value": "60000"},
        "commission_quantity": {"value": "0.00001"}, "commission_asset": "BTC",
        "exchange_transaction_time": "2026-01-01T00:00:00Z",
        "received_time": "2026-01-01T00:00:01Z",
    }
    db.execute(
        "INSERT INTO testnet_campaign_executions VALUES (?,?,?,?,?,?)",
        ("exec-1", "sha256:facts", json.dumps(execution), "APPLIED", "allocation-1", "posting-1"),
    )
    db.commit()
    db.close()
    if terminal:
        (path.parent / "financial-terminal.json").write_text(json.dumps({
            "campaign_id": "campaign-1", "generation_id": "generation-1",
            "source_coverage_complete": True, "executions": [execution],
            "observed_account_balances": {"BTC": "0.01", "USDT": "400"},
            "unsettled_native_deltas": [], "unexplained_native_differences": [],
        }))


def _watermark():
    return {
        "schema": "capture-journal-watermark/v1", "mode": "testnet",
        "campaign_id": "campaign-1", "generation_id": "generation-1",
        "tables": {"testnet_campaign_executions": {"rows": 1}},
        "positions": {}, "complete": True, "terminal_boundary_observed": True,
        "issues": [], "identity": "sha256:test-watermark",
    }


def test_testnet_export_joins_execution_and_terminal_holdings(tmp_path, monkeypatch):
    database = tmp_path / "campaign.sqlite3"
    _testnet_source(database)
    monkeypatch.setattr(replay_outcomes, "verify_watermarks", lambda *_args, **_kwargs: True)
    orders = [
        SimpleNamespace(order_id="managed-order-secret-like", side="BUY",
                        state=SimpleNamespace(value="CANCELLED")),
        SimpleNamespace(order_id="managed-unfilled", side="SELL",
                        state=SimpleNamespace(value="ACTIVE")),
    ]
    monkeypatch.setattr(replay_outcomes, "_decode_projection", lambda _raw: SimpleNamespace(
        allocation_id="allocation-1", run_id="run-1", fingerprint="fp-1",
        managed_orders=orders,
    ))
    destination = tmp_path / "outcomes.json"

    report = replay_outcomes.export_outcomes(
        database, destination, origin="testnet", watermark=_watermark()
    )

    assert report["holdings"] == {"BTC": "0.01", "USDT": "400"}
    assert report["counts"]["fills"] == 1
    assert report["complete"] is True
    document = json.loads(destination.read_text())
    assert document["facts"]["fills"][0]["fee"] == "0.00001"
    lifecycles = {row["order_ref"]: row for row in document["facts"]["orders"]}
    assert lifecycles[document["facts"]["fills"][0]["order_ref"]]["state"] == "CANCELLED"
    assert any(row["state"] == "ACTIVE" and row["symbol"] == "BTCUSDT"
               and row["fill_refs"] == [] for row in lifecycles.values())
    assert "managed-order-secret-like" not in destination.read_text()
    assert document["facts"]["fills"][0]["order_ref"] != "managed-order-secret-like"


def test_testnet_without_terminal_balances_reports_incomplete_without_guessing(tmp_path, monkeypatch):
    database = tmp_path / "campaign.sqlite3"
    _testnet_source(database, terminal=False)
    monkeypatch.setattr(replay_outcomes, "verify_watermarks", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(replay_outcomes, "_decode_projection", lambda _raw: SimpleNamespace(
        allocation_id="allocation-1", run_id="run-1", fingerprint="fp-1",
        managed_orders=[SimpleNamespace(order_id="managed-order-secret-like", side="BUY",
                                         state=SimpleNamespace(value="FILLED"))],
    ))

    report = replay_outcomes.export_outcomes(
        database, tmp_path / "outcomes.json", origin="testnet", watermark=_watermark()
    )

    assert report["holdings"] == {}
    assert report["issues"] == ["terminal_financial_ledger_missing"]
    assert report["complete"] is False


def test_outcome_export_rejects_nonterminal_or_incomplete_watermark(tmp_path, monkeypatch):
    database = tmp_path / "campaign.sqlite3"
    _testnet_source(database)
    watermark = _watermark() | {"complete": False}
    monkeypatch.setattr(replay_outcomes, "verify_watermarks", lambda *_args, **_kwargs: True)

    with pytest.raises(ValueError, match="complete terminal watermark"):
        replay_outcomes.export_outcomes(
            database, tmp_path / "outcomes.json", origin="testnet", watermark=watermark
        )
