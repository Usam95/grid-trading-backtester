from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import sqlite3

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.isolated import (
    RuntimeCrashBoundary,
    RuntimePhase,
    SQLiteModeIsolatedRuntime,
    make_engineering_allocation_ingress_item,
)
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_store import PaperSnapshotStoreError
from test_ticket21_online_runtime import (
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    runtime_seed,
)


AT = DomainTime(datetime(2025, 1, 2, 8, 1, tzinfo=timezone.utc))


def _policy() -> EngineeringPaperExecutionPolicy:
    return EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="EUR",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("0.1"),
        queue_ahead=Decimal("0.25"),
        max_open_orders=8,
        initial_roles=("BUY", "SELL"),
    )


def _runtime(path, *, include_policy: bool = True):
    seed = replace(runtime_seed(), environment="ENGINEERING_PAPER")
    profile = replace(
        engineering_profile(simulator_identity=_policy().identity),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    context = engineering_run_context(profile, seed.run_id)
    kwargs = {"engineering_execution_policy": _policy()} if include_policy else {}
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        market_data_generation_identity="sha256:initial-generation",
        **kwargs,
    )
    return runtime, context


def _snapshot(path):
    with sqlite3.connect(path) as connection:
        return connection.execute(
            "SELECT snapshot_identity, payload FROM engineering_paper_snapshots"
        ).fetchone()


def test_snapshot_is_created_once_with_allocation_and_reopens_frozen(tmp_path) -> None:
    path = tmp_path / "snapshot-runtime.db"
    runtime, context = _runtime(path)
    item = make_engineering_allocation_ingress_item(
        context=context, event_time=AT, received_time=AT
    )
    runtime.admit_transport_observation(item, committed_at=AT)

    with pytest.raises(RuntimeError, match="injected crash"):
        runtime.process_next(
            committed_at=AT,
            crash_after=RuntimeCrashBoundary.PROJECTION_UPDATED,
        )
    assert runtime.allocation_projection().processing_position == 0
    assert runtime.pending_ingress() == (item,)
    with sqlite3.connect(path) as connection:
        snapshot_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'engineering_paper_snapshots'"
        ).fetchone()
        if snapshot_table is not None:
            assert (
                connection.execute("SELECT COUNT(*) FROM engineering_paper_snapshots").fetchone()[0]
                == 0
            )
        assert connection.execute("SELECT COUNT(*) FROM runtime_journal").fetchone()[0] == 0
        assert (
            connection.execute(
                "SELECT processed FROM runtime_ingress WHERE ingress_sequence = 1"
            ).fetchone()[0]
            == 0
        )

    entry = runtime.process_next(committed_at=AT)
    assert entry is not None
    initial_snapshot = _snapshot(path)
    assert initial_snapshot[0].startswith("sha256:")
    runtime.process_next(committed_at=AT)
    assert _snapshot(path) == initial_snapshot

    reopened, _ = _runtime(path)
    assert reopened.recover(recovered_at=AT).runtime_phase is RuntimePhase.FROZEN_READY
    assert reopened.allocation_projection().processing_position == 1
    assert _snapshot(path) == initial_snapshot


def test_recovery_rejects_tampered_snapshot_after_allocation(tmp_path) -> None:
    path = tmp_path / "tampered-snapshot-runtime.db"
    runtime, context = _runtime(path)
    item = make_engineering_allocation_ingress_item(
        context=context, event_time=AT, received_time=AT
    )
    runtime.admit_transport_observation(item, committed_at=AT)
    runtime.process_next(committed_at=AT)

    with sqlite3.connect(path) as connection:
        connection.execute(
            "UPDATE engineering_paper_snapshots SET payload = ? WHERE run_id = ?",
            ("{}", context.run_id),
        )

    reopened, _ = _runtime(path)
    with pytest.raises(PaperSnapshotStoreError, match="snapshot row identity mismatch"):
        reopened.recover(recovered_at=AT)


def test_recovery_rejects_missing_snapshot_after_allocation(tmp_path) -> None:
    path = tmp_path / "missing-snapshot-runtime.db"
    runtime, context = _runtime(path)
    item = make_engineering_allocation_ingress_item(
        context=context, event_time=AT, received_time=AT
    )
    runtime.admit_transport_observation(item, committed_at=AT)
    runtime.process_next(committed_at=AT)

    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE engineering_paper_snapshots")

    reopened, _ = _runtime(path)
    with pytest.raises(PaperSnapshotStoreError, match="no stored snapshot"):
        reopened.recover(recovered_at=AT)


def test_allocation_without_explicit_execution_policy_does_not_create_snapshot(tmp_path) -> None:
    path = tmp_path / "no-policy-runtime.db"
    runtime, context = _runtime(path, include_policy=False)
    item = make_engineering_allocation_ingress_item(
        context=context, event_time=AT, received_time=AT
    )
    runtime.admit_transport_observation(item, committed_at=AT)
    runtime.process_next(committed_at=AT)

    with sqlite3.connect(path) as connection:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'engineering_paper_snapshots'"
        ).fetchone()
    assert table is None
