from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest

from gridlab.accounting.allocation import Account
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.isolated import (
    RuntimeCrashBoundary,
    RuntimePhase,
    SQLiteModeIsolatedRuntime,
    make_engineering_allocation_ingress_item,
)
from test_ticket21_online_runtime import (
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    runtime_seed,
)


AT = DomainTime(datetime(2025, 1, 2, 8, 1, tzinfo=timezone.utc))


def _runtime(path) -> tuple[SQLiteModeIsolatedRuntime, object]:
    seed = runtime_seed()
    profile = engineering_profile()
    context = engineering_run_context(profile, seed.run_id)
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        market_data_generation_identity="sha256:initial-generation",
    )
    return runtime, context


def test_explicit_allocation_commitment_posts_atomically_and_reopens_frozen(tmp_path) -> None:
    path = tmp_path / "engineering-runtime.db"
    runtime, context = _runtime(path)
    assert runtime.allocation_projection().processing_position == 0
    item = make_engineering_allocation_ingress_item(
        context=context, event_time=AT, received_time=AT
    )
    receipt = runtime.admit_transport_observation(item, committed_at=AT)
    assert receipt.admitted

    with pytest.raises(RuntimeError, match="injected crash"):
        runtime.process_next(
            committed_at=AT,
            crash_after=RuntimeCrashBoundary.PROJECTION_UPDATED,
        )
    assert runtime.allocation_projection().processing_position == 0
    assert len(runtime.pending_ingress()) == 1

    entry = runtime.process_next(committed_at=AT)
    assert entry is not None
    assert entry.item.item_id == item.item_id
    allocation = runtime.allocation_projection()
    assert (
        allocation.balance(context.base_asset, Account.INVENTORY)
        == context.initial_base_holdings.decimal
    )
    assert (
        allocation.balance(context.quote_asset, Account.AVAILABLE)
        == context.initial_quote_holdings.decimal
    )
    assert runtime.admit_transport_observation(item, committed_at=AT).duplicate
    assert runtime.process_next(committed_at=AT) is None

    reopened, _ = _runtime(path)
    assert reopened.allocation_projection() == allocation
    assert reopened.recover(recovered_at=AT).runtime_phase is RuntimePhase.FROZEN_READY
    assert reopened.allocation_projection() == allocation


def test_allocation_commitment_refuses_inconsistent_authoritative_inventory(tmp_path) -> None:
    seed = runtime_seed()
    profile = engineering_profile()
    context = replace(
        engineering_run_context(profile, seed.run_id),
        initial_base_holdings=ExactDecimal.parse("0.50000000", kind="base_quantity"),
    )
    runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "mismatch.db",
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        market_data_generation_identity="sha256:initial-generation",
    )
    item = make_engineering_allocation_ingress_item(
        context=context, event_time=AT, received_time=AT
    )
    runtime.admit_transport_observation(item, committed_at=AT)
    with pytest.raises(ValueError, match="authoritative inventory basis"):
        runtime.process_next(committed_at=AT)
    assert runtime.allocation_projection().processing_position == 0
    assert runtime.pending_ingress() == (item,)
