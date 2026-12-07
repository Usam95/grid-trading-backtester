from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.isolated import (
    EngineeringPaperCurrentSafetyRefusal,
    SQLiteModeIsolatedRuntime,
)
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from test_ticket21_online_runtime import (
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    runtime_seed,
)


def test_current_paper_safety_refuses_without_authoritative_persisted_inputs(
    tmp_path,
) -> None:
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
        tmp_path / "paper-current-safety.db",
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        market_data_generation_identity="sha256:initial-generation",
    )

    # The seed carries a safety value, but it is not current persisted evidence.
    with runtime._connect() as connection:
        connection.execute("BEGIN")
        with pytest.raises(EngineeringPaperCurrentSafetyRefusal) as raised:
            runtime._build_current_paper_safety_in_transaction(
                connection,
                decision_time=DomainTime(seed.safety.decision_time.value),
                current_ingress_sequence=1,
                current_processing_sequence=1,
            )

    assert raised.value.reason_code == "engineering_paper_current_safety_run_policies_incomplete"
    assert raised.value.missing_facts == ("persisted_run_policies",)
    assert runtime.projection().paper_safety_runtime_state is None
