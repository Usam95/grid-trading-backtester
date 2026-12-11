from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import json
import sqlite3

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime
from gridlab.runtime.paper_capital_policy import PaperCapitalSafetyPolicy
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from test_ticket21_online_runtime import (
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    runtime_seed,
)


def _exact(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def _bound_runtime(path, *, safety_policy: PaperCapitalSafetyPolicy | None = None):
    seed = replace(runtime_seed(), environment="ENGINEERING_PAPER")
    execution_policy = EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="EUR",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("0.5"),
        queue_ahead=Decimal("0"),
        max_open_orders=8,
        initial_roles=("BUY", "SELL"),
    )
    profile = replace(
        engineering_profile(simulator_identity=execution_policy.identity),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    context = engineering_run_context(profile, seed.run_id)
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        paper_capital_safety_policy=safety_policy,
        market_data_generation_identity="sha256:initial-generation",
    )
    return runtime, seed, profile, context, execution_policy


def _capital_policy(seed, profile, context, execution_policy):
    return PaperCapitalSafetyPolicy(
        run_id=seed.run_id,
        allocation_id=context.allocation_id,
        epoch_id=seed.active_epoch.epoch_id,
        base_asset=context.base_asset,
        quote_asset=context.quote_asset,
        source_commitment_identity=content_identity(
            "ticket108-paper-capital-source/v1", {"run_id": seed.run_id}
        ),
        source_commitment_value=_exact("250", "quote_quantity"),
        capital_envelope=_exact("250", "quote_quantity"),
        fee_reserve=_exact("2", "quote_quantity"),
        projected_obligation_fees=_exact("1", "quote_quantity"),
        projected_terminal_fees=_exact("1", "quote_quantity"),
        proposed_maximum_inventory=_exact("0.5", "base_quantity"),
        maximum_planned_inventory=_exact("0.6", "base_quantity"),
        simulator_policy_identity=profile.simulator_identity,
        local_simulator_max_order_count=execution_policy.max_open_orders,
    )


def test_capital_safety_policy_is_explicitly_bound_and_reopen_exact(tmp_path) -> None:
    path = tmp_path / "paper-capital-policy.db"
    _, seed, profile, context, execution_policy = _bound_runtime(tmp_path / "policy-fixture.db")
    policy = _capital_policy(seed, profile, context, execution_policy)

    opened, *_ = _bound_runtime(path, safety_policy=policy)
    assert opened.projection().run_id == seed.run_id
    with sqlite3.connect(path) as connection:
        payload_json, identity = connection.execute(
            "SELECT paper_capital_safety_policy_json, paper_capital_safety_policy_identity "
            "FROM runtime_metadata WHERE singleton = 1"
        ).fetchone()
    assert json.loads(payload_json) == policy.to_payload()
    assert identity == policy.identity

    reopened, *_ = _bound_runtime(path, safety_policy=policy)
    assert reopened.projection() == opened.projection()

    changed = replace(policy, fee_reserve=_exact("3", "quote_quantity"))
    with pytest.raises(ValueError, match="capital safety policy"):
        _bound_runtime(path, safety_policy=changed)


def test_capital_safety_policy_rejects_mismatched_epoch_before_persisting(tmp_path) -> None:
    _, seed, profile, context, execution_policy = _bound_runtime(tmp_path / "wrong-epoch.db")
    policy = replace(
        _capital_policy(seed, profile, context, execution_policy),
        epoch_id=content_identity("different-paper-epoch/v1", {}),
    )

    with pytest.raises(ValueError, match="persisted run binding"):
        _bound_runtime(tmp_path / "wrong-epoch.db", safety_policy=policy)
