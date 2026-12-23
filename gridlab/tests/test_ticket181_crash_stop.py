"""Frozen Paper STOP settles only proven unsubmitted orders, atomically."""


import pytest

from gridlab.accounting.allocation import Account, ManagedOrderState
from gridlab.runtime.isolated import CommandLifecycle, RuntimePhase, SQLiteModeIsolatedRuntime
from gridlab.runtime.paper import PaperModeAdapter
from gridlab.runtime.paper_campaign_reconciliation import compare_paper_runtime_journal
from test_ticket108_process_next_canonical_orders import (
    _boot_runtime_with_accepted_initial_buy,
)


def _before_dispatch(tmp_path, monkeypatch):
    captured = []

    class Boundary(Exception):
        pass

    def intercept(runtime, adapter, *, dispatched_at, **kwargs):
        captured.append((runtime, adapter, dispatched_at))
        raise Boundary

    with monkeypatch.context() as patch:
        patch.setattr(SQLiteModeIsolatedRuntime, "dispatch_next", intercept)
        with pytest.raises(Boundary):
            _boot_runtime_with_accepted_initial_buy(tmp_path)
    return captured[0]


def _durable_facts(runtime):
    with runtime._connect() as db:
        return tuple(
            (table, tuple(db.execute(f"SELECT * FROM {table} ORDER BY 1")))
            for table in (
                "runtime_outbox",
                "runtime_projection",
                "allocation_projection",
                "posting_batches",
                "engineering_paper_snapshots",
            )
        )


@pytest.mark.parametrize("fault", [False, True], ids=["settle", "rollback"])
def test_frozen_stop_cancels_unsubmitted_ready_orders(tmp_path, monkeypatch, fault):
    runtime, adapter, at = _before_dispatch(tmp_path, monkeypatch)
    before = runtime.allocation_projection()
    assert before.balance("EUR", Account.RESERVED) == 0
    assert not before.managed_orders
    command_count = len(runtime.command_states())
    assert all(c.lifecycle is CommandLifecycle.DISPATCH_READY for c in runtime.command_states())
    recovered = runtime.recover(recovered_at=at)
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert runtime.dispatch_next(adapter, dispatched_at=at) is None
    if fault:
        facts = _durable_facts(runtime)
        with monkeypatch.context() as patch:
            def fail_write(*args, **kwargs):
                raise OSError("injected projection failure")

            patch.setattr(runtime, "_write_projection", fail_write)
            with pytest.raises(OSError, match="injected"):
                runtime.settle_frozen_paper_stop(stopped_at=at)
        assert _durable_facts(runtime) == facts
    settled = runtime.settle_frozen_paper_stop(stopped_at=at)
    assert len(settled) == command_count
    after = runtime.allocation_projection()
    assert after.balance("EUR", Account.RESERVED) == 0
    assert all(o.state is ManagedOrderState.CANCELLED for o in after.managed_orders)
    assert all(c.lifecycle is CommandLifecycle.PROVEN_NO_EFFECT for c in runtime.command_states())
    with runtime._connect() as db:
        db.execute("BEGIN")
        comparison = compare_paper_runtime_journal(db, symbol="BTCEUR", run_id=after.run_id)
        assert comparison.reconciled, comparison
    facts = _durable_facts(runtime)
    assert runtime.settle_frozen_paper_stop(stopped_at=at) == ()
    assert _durable_facts(runtime) == facts
    assert runtime.dispatch_next(adapter, dispatched_at=at) is None


def test_crash_after_simulator_dispatch_before_ack_stays_unknown(tmp_path, monkeypatch):
    runtime, adapter, at = _before_dispatch(tmp_path, monkeypatch)
    original = PaperModeAdapter.dispatch
    sent = []

    def crash_after_send(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        sent.append(result)
        raise RuntimeError("crash after simulator dispatch")

    with monkeypatch.context() as patch:
        patch.setattr(PaperModeAdapter, "dispatch", crash_after_send)
        with pytest.raises(RuntimeError, match="crash after simulator"):
            runtime.dispatch_next(adapter, dispatched_at=at)
    assert len(sent) == 1
    assert any(c.lifecycle is CommandLifecycle.DISPATCHING for c in runtime.command_states())
    runtime.recover(recovered_at=at)
    assert any(c.lifecycle is CommandLifecycle.OUTCOME_UNKNOWN for c in runtime.command_states())
    facts = _durable_facts(runtime)
    with pytest.raises(ValueError, match="ambiguous"):
        runtime.settle_frozen_paper_stop(stopped_at=at)
    assert _durable_facts(runtime) == facts
    assert runtime.dispatch_next(adapter, dispatched_at=at) is None
