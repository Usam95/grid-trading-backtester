from __future__ import annotations

import sqlite3

import pytest

from gridlab.runtime.testnet_observation_store import SQLiteTestnetObservationStore


_BALANCES = {
    "balances": [
        {"asset": "USDT", "free": "10.00000000", "locked": "1.00000000"},
        {"asset": "ETH", "free": "0.50000000", "locked": "0.00000000"},
    ]
}


def _store(path, *, scope="scope-a", generation="generation-a"):
    return SQLiteTestnetObservationStore(
        path, account_scope_id=scope, generation_id=generation,
    )


def _append(store, receipt_id, second, *, body=_BALANCES, source="rest"):
    return store.append_balance_snapshot(
        receipt_id=receipt_id,
        received_at=f"2026-12-11T12:00:{second:02d}Z",
        balance_body=body,
        metadata={"kind": "account_snapshot", "source_channel": source},
    )


def test_repeated_bodies_are_shared_but_receipts_and_metadata_are_preserved(tmp_path):
    path = tmp_path / "runtime.sqlite3"
    store = _store(path)
    first = _append(store, "receipt-1", 1)
    second = _append(store, "receipt-2", 2, source="reconciliation-rest")

    assert first.balance_body == second.balance_body == _BALANCES
    assert first.balance_body_sha256 == second.balance_body_sha256
    assert first.received_at != second.received_at
    assert first.metadata != second.metadata
    assert [row.receipt_id for row in store.read_balance_snapshots()] == [
        "receipt-1", "receipt-2",
    ]
    stats = store.stats()
    assert stats.observation_count == 2
    assert stats.distinct_balance_body_count == 1
    assert stats.balance_body_bytes == len(first.balance_body_json.encode("utf-8"))


def test_receipt_retry_is_idempotent_and_changed_reuse_rolls_back(tmp_path):
    store = _store(tmp_path / "runtime.sqlite3")
    original = _append(store, "receipt-1", 1)
    assert _append(store, "receipt-1", 1) == original

    changed = {
        "balances": [
            {"asset": "USDT", "free": "9.00000000", "locked": "1.00000000"},
            _BALANCES["balances"][1],
        ]
    }
    with pytest.raises(ValueError, match="reused with different content"):
        _append(store, "receipt-1", 1, body=changed)

    assert store.stats().observation_count == 1
    assert store.stats().distinct_balance_body_count == 1
    assert store.read_balance_snapshots() == (original,)


def test_scope_and_generation_are_isolated_in_the_shared_database(tmp_path):
    path = tmp_path / "runtime.sqlite3"
    first = _store(path)
    other_scope = _store(path, scope="scope-b")
    other_generation = _store(path, generation="generation-b")
    _append(first, "receipt-1", 1)
    _append(other_scope, "receipt-1", 2)
    _append(other_generation, "receipt-1", 3)

    assert [row.received_at for row in first.read_balance_snapshots()] == [
        "2026-12-11T12:00:01Z",
    ]
    assert first.stats().observation_count == 1
    assert other_scope.stats().observation_count == 1
    assert other_generation.stats().observation_count == 1


def test_balance_body_and_metadata_are_validated(tmp_path):
    store = _store(tmp_path / "runtime.sqlite3")
    with pytest.raises(ValueError, match="only the balances field"):
        store.append_balance_snapshot(
            receipt_id="bad", received_at="2026-12-11T12:00:00Z",
            balance_body={"balances": [], "canTrade": False},
        )
    with pytest.raises(ValueError, match="exact decimal strings"):
        store.append_balance_snapshot(
            receipt_id="bad", received_at="2026-12-11T12:00:00Z",
            balance_body={"balances": [{"asset": "USDT", "free": 1, "locked": "0"}]},
        )
    with pytest.raises(ValueError, match="unsupported or sensitive"):
        store.append_balance_snapshot(
            receipt_id="bad", received_at="2026-12-11T12:00:00Z",
            balance_body=_BALANCES, metadata={"api_secret": "never persist"},
        )
    assert store.stats().observation_count == 0


def test_body_and_receipt_rows_reject_mutation(tmp_path):
    path = tmp_path / "runtime.sqlite3"
    store = _store(path)
    _append(store, "receipt-1", 1)

    with sqlite3.connect(path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE testnet_balance_observations SET received_at='changed'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute("DELETE FROM testnet_balance_observation_bodies")

    assert store.read_balance_snapshots()[0].balance_body == _BALANCES
