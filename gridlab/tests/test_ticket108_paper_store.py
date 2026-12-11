from __future__ import annotations

import sqlite3
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.engineering_context import EngineeringPaperRunContext
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_store import EngineeringPaperSnapshotStore, PaperSnapshotStoreError
from gridlab.runtime.paper_snapshot_codec import _encode_snapshot_document, encode_snapshot


def _identity(label: str) -> str:
    return content_identity("ticket108-test/v1", label)


def _store(connection: sqlite3.Connection) -> EngineeringPaperSnapshotStore:
    policy = EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="USDT",
        base_asset="ETH",
        quote_asset="USDT",
        participation_cap=Decimal("0.1"),
        queue_ahead=Decimal("0.25"),
        max_open_orders=8,
        initial_roles=("BUY", "SELL"),
    )
    generation = _identity("generation-1")
    profile = EngineeringPaperProfile(
        strategy_configuration_identity=_identity("strategy"),
        source_identity=_identity("source"),
        build_identity=_identity("build"),
        release_identity=_identity("release"),
        simulator_identity=policy.identity,
        market_data_policy_identity=_identity("market-data-policy"),
    )
    context = EngineeringPaperRunContext(
        run_id=_identity("run"),
        profile_identity=profile.profile_identity,
        strategy_configuration_identity=profile.strategy_configuration_identity,
        symbol="ETHUSDT",
        base_asset="ETH",
        quote_asset="USDT",
        allocation_id=_identity("allocation"),
        allocation_source_identity=_identity("allocation-source"),
        base_allocation_commitment=ExactDecimal.parse("2", kind="base_quantity"),
        quote_allocation_commitment=ExactDecimal.parse("5000", kind="quote_quantity"),
        initial_base_holdings=ExactDecimal.parse("1", kind="base_quantity"),
        initial_quote_holdings=ExactDecimal.parse("2500", kind="quote_quantity"),
    )
    run_identity = profile.bind_run(
        run_id=context.run_id, market_data_generation_identity=generation
    )
    return EngineeringPaperSnapshotStore(
        connection,
        profile=profile,
        run_context=context,
        run_identity=run_identity,
        market_data_generation_identity=generation,
        execution_policy=policy,
    )


def test_snapshot_store_round_trips_bound_engine_state_and_rolls_back_failed_replacement() -> None:
    connection = sqlite3.connect(":memory:")
    store = _store(connection)
    engine = store.create_engine()
    assert engine.state.base_holdings == Decimal("1")
    assert engine.state.quote_holdings == Decimal("2500")
    assert engine.state.queue_ahead == Decimal("0.25")
    assert store.restore_engine(engine.snapshot()).max_open_orders == 8

    first = engine.snapshot()
    connection.execute("BEGIN IMMEDIATE")
    first_identity = store.save(first)
    connection.commit()
    assert store.load() == first
    assert first_identity.startswith("sha256:")

    changed = store.create_engine().snapshot()
    connection.execute(
        """CREATE TRIGGER reject_snapshot_update BEFORE UPDATE ON engineering_paper_snapshots
           BEGIN SELECT RAISE(ABORT, 'injected storage failure'); END"""
    )
    connection.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.IntegrityError, match="injected storage failure"):
        store.save(changed)
    connection.rollback()
    assert store.load() == first


def test_snapshot_save_participates_in_caller_transaction_and_never_commits_it() -> None:
    connection = sqlite3.connect(":memory:")
    store = _store(connection)
    connection.execute("CREATE TABLE caller_marker (value TEXT NOT NULL)")

    with pytest.raises(PaperSnapshotStoreError, match="active SQLite transaction"):
        store.save(store.create_engine().snapshot())

    connection.execute("BEGIN IMMEDIATE")
    connection.execute("INSERT INTO caller_marker VALUES ('same transaction')")
    store.save(store.create_engine().snapshot())
    assert connection.in_transaction
    connection.rollback()

    assert connection.execute("SELECT COUNT(*) FROM caller_marker").fetchone()[0] == 0
    assert store.load() is None


def test_snapshot_store_rejects_tampered_snapshot_identity() -> None:
    connection = sqlite3.connect(":memory:")
    store = _store(connection)
    connection.execute("BEGIN IMMEDIATE")
    store.save(store.create_engine().snapshot())
    connection.commit()
    connection.execute(
        "UPDATE engineering_paper_snapshots SET payload = ?",
        ('{"codec_version":"paper-snapshot-codec/v1"}',),
    )
    with pytest.raises(PaperSnapshotStoreError, match="row identity mismatch"):
        store.load()


def test_public_store_rejects_self_consistent_invalid_financial_state() -> None:
    connection = sqlite3.connect(":memory:")
    store = _store(connection)
    original = store.create_engine().snapshot()
    invalid = replace(original, state=replace(original.state, base_holdings=Decimal("-1")))
    connection.execute("BEGIN IMMEDIATE")
    store.save(original)
    with pytest.raises(ValueError, match="numeric or schema invariants"):
        store.save(invalid)
    assert store.load() == original
    connection.rollback()

    payload, identity = _encode_snapshot_document(invalid)
    connection.execute("BEGIN IMMEDIATE")
    store.save(original)
    connection.execute(
        "UPDATE engineering_paper_snapshots SET payload = ?, snapshot_identity = ?",
        (payload, identity),
    )
    with pytest.raises(PaperSnapshotStoreError, match="simulator validation"):
        store.load()
    connection.rollback()


def test_owned_preparation_preserves_public_bytes_and_rejects_expired_owner() -> None:
    connection = sqlite3.connect(":memory:")
    store = _store(connection)
    other_store = _store(connection)
    connection.execute("BEGIN IMMEDIATE")
    store.save(store.create_engine().snapshot())
    owner = SimpleNamespace(connection=connection, active=True)
    engine, snapshot, integrity, row, payload = store._load_owned_engine(owner)
    assert row[2] == encode_snapshot(snapshot)
    assert payload == encode_snapshot(snapshot)
    assert row[1] == integrity.snapshot_identity
    with pytest.raises(PaperSnapshotStoreError, match="another transaction or store"):
        other_store._save_owned_engine(engine)

    written_snapshot, written_integrity, written_row = store._save_owned_engine(engine)
    assert written_row == row
    assert written_snapshot == snapshot
    assert written_integrity == integrity
    connection.commit()
    owner.active = False
    connection.execute("BEGIN IMMEDIATE")
    with pytest.raises(PaperSnapshotStoreError, match="another transaction or store"):
        store._save_owned_engine(engine)
    connection.rollback()


def test_owned_save_rejects_changed_simulator_order_limit() -> None:
    connection = sqlite3.connect(":memory:")
    store = _store(connection)
    connection.execute("BEGIN IMMEDIATE")
    store.save(store.create_engine().snapshot())
    owner = SimpleNamespace(connection=connection, active=True)
    engine, _, _, _, _ = store._load_owned_engine(owner)
    engine.max_open_orders = 1
    with pytest.raises(PaperSnapshotStoreError, match="order limit"):
        store._save_owned_engine(engine)
    connection.rollback()


def test_failed_owned_save_invalidates_candidate_before_transaction_ends() -> None:
    connection = sqlite3.connect(":memory:")
    store = _store(connection)
    connection.execute("BEGIN IMMEDIATE")
    original = store.create_engine().snapshot()
    store.save(original)
    connection.commit()
    connection.execute(
        """CREATE TRIGGER reject_owned_snapshot BEFORE UPDATE ON engineering_paper_snapshots
           BEGIN SELECT RAISE(ABORT, 'injected owned save failure'); END"""
    )
    connection.execute("BEGIN IMMEDIATE")
    owner = SimpleNamespace(connection=connection, active=True)
    engine, _, _, _, _ = store._load_owned_engine(owner)
    with pytest.raises(sqlite3.IntegrityError, match="injected owned save failure"):
        store._save_owned_engine(engine)
    with pytest.raises(PaperSnapshotStoreError, match="another transaction or store"):
        store._save_owned_engine(engine)
    connection.rollback()
    assert store.load() == original
