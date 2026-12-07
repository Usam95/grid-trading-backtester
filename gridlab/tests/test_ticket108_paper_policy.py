from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.isolated import (
    OperatorCommandKind,
    OperatorCommandLifecycle,
    OperatorCommandRequest,
    SQLiteModeIsolatedRuntime,
)
from gridlab.runtime.paper import PaperModeAdapter
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from test_ticket108_paper_acceptance import _command
from test_ticket108_paper_initial_risk_baseline import (
    AT as PAPER_BASELINE_AT,
    _admit_depth,
    _commit_allocation,
    _configured_runtime,
)
from test_ticket21_online_runtime import (
    BOUNDARY,
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    runtime_seed,
)


def _policy() -> EngineeringPaperExecutionPolicy:
    return EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="EUR",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("0.5"),
        queue_ahead=Decimal("0"),
        max_open_orders=8,
        initial_roles=("BUY", "SELL"),
    )


def test_policy_is_exact_immutable_non_qualifying_and_identity_bound() -> None:
    policy = _policy()
    assert EngineeringPaperExecutionPolicy.from_payload(policy.to_payload()) == policy
    assert policy.fee_policy_id.startswith("sha256:")
    assert replace(policy, fee_rate=Decimal("0.002")).identity != policy.identity
    assert replace(policy, initial_roles=("BUY",)).identity != policy.identity
    tampered = policy.to_payload()
    tampered["evidence_authority"] = "QUALIFYING"
    with pytest.raises(ValueError, match="qualifying"):
        EngineeringPaperExecutionPolicy.from_payload(tampered)
    tampered = policy.to_payload()
    tampered["fee_rate"] = "0.002"
    with pytest.raises(ValueError, match="identity"):
        EngineeringPaperExecutionPolicy.from_payload(tampered)


def test_policy_requires_explicit_finite_fee_assets_and_roles() -> None:
    policy = _policy()
    with pytest.raises(ValueError, match="finite"):
        replace(policy, fee_rate=Decimal("NaN"))
    with pytest.raises(ValueError, match="fee asset"):
        replace(policy, fee_asset="BNB")
    with pytest.raises(ValueError, match="roles"):
        replace(policy, initial_roles=())


def test_runtime_persists_policy_and_rejects_reopen_drift(tmp_path) -> None:
    policy = _policy()
    seed = replace(runtime_seed(), environment="ENGINEERING_PAPER")
    profile = replace(
        engineering_profile(simulator_identity=policy.identity),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    context = engineering_run_context(profile, seed.run_id)
    path = tmp_path / "engineering-paper.db"

    def open_runtime(bound_policy: EngineeringPaperExecutionPolicy | None):
        return SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=ingress_policy(),
            engineering_profile=profile,
            engineering_run_context=context,
            engineering_execution_policy=bound_policy,
            market_data_generation_identity="sha256:initial-generation",
        )

    opened = open_runtime(policy)
    assert opened.projection().run_id == seed.run_id
    assert open_runtime(policy).projection() == opened.projection()
    with pytest.raises(ValueError, match="execution policy"):
        open_runtime(None)
    with pytest.raises(ValueError, match="simulator identity"):
        open_runtime(replace(policy, fee_rate=Decimal("0.002")))
    with pytest.raises(ValueError, match="isolated Paper mode"):
        SQLiteModeIsolatedRuntime(
            tmp_path / "wrong-mode.db",
            seed=runtime_seed(),
            ingress_policy=ingress_policy(),
            engineering_profile=profile,
            engineering_run_context=context,
            engineering_execution_policy=policy,
            market_data_generation_identity="sha256:initial-generation",
        )


def test_engineering_paper_start_is_refused_without_persisted_safety_baseline(tmp_path) -> None:
    policy = _policy()
    seed = replace(runtime_seed(), environment="ENGINEERING_PAPER")
    profile = replace(
        engineering_profile(simulator_identity=policy.identity),
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
    )
    context = engineering_run_context(profile, seed.run_id)
    isolated = SQLiteModeIsolatedRuntime(
        tmp_path / "paper-start-baseline.db",
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=policy,
        market_data_generation_identity="sha256:initial-generation",
    )
    before = isolated.recover(recovered_at=DomainTime(BOUNDARY + timedelta(seconds=1)))
    assert before.runtime_phase.value == "FROZEN_READY"
    assert before.dispatch_interlock_active is True

    requested_at = DomainTime(BOUNDARY + timedelta(seconds=2))
    preview = isolated._start_preview(before, at=requested_at)
    assert preview.availability.value == "BLOCKED"
    baseline_gate = next(
        gate for gate in preview.gates if gate.name == "persisted_source_bound_safety_baseline"
    )
    assert baseline_gate.outcome.value == "FAILED"
    assert "persisted source-bound safety baseline" in baseline_gate.reason

    receipt = isolated.admit_operator_command(
        OperatorCommandRequest(
            schema_version="operator-command-request/v1",
            kind=OperatorCommandKind.START,
            operator_id="operator-alice",
            environment="ENGINEERING_PAPER",
            run_id=seed.run_id,
            idempotency_key="paper-start",
            nonce="paper-start-nonce",
            requested_at=requested_at,
            expires_at=DomainTime(requested_at.value + timedelta(minutes=1)),
        ),
        admitted_at=requested_at,
    )

    after = isolated.projection()
    assert receipt.admitted is False
    assert receipt.lifecycle is OperatorCommandLifecycle.REFUSED
    assert receipt.refusal_reason == (
        "blocked:engineering_paper_start_requires_persisted_source_bound_safety_baseline"
    )
    assert after.runtime_phase == before.runtime_phase
    assert after.dispatch_interlock_active is True


def test_engineering_paper_start_preview_is_available_with_fresh_persisted_baseline(
    tmp_path,
) -> None:
    runtime, _seed, _profile, context, _policy = _configured_runtime(
        tmp_path / "paper-start-with-baseline.db"
    )
    _commit_allocation(runtime, context)
    _admit_depth(runtime)
    runtime.process_next(committed_at=DomainTime(PAPER_BASELINE_AT.value + timedelta(seconds=2)))
    frozen = runtime.recover(
        recovered_at=DomainTime(PAPER_BASELINE_AT.value + timedelta(seconds=3))
    )

    preview = runtime._start_preview(
        frozen,
        at=DomainTime(PAPER_BASELINE_AT.value + timedelta(seconds=3)),
    )

    assert preview.availability.value == "PREVIEW_REQUIRED"
    baseline_gate = next(
        gate for gate in preview.gates if gate.name == "persisted_source_bound_safety_baseline"
    )
    assert baseline_gate.outcome.value == "PASSED"

    requested_at = DomainTime(PAPER_BASELINE_AT.value + timedelta(seconds=3))
    receipt = runtime.admit_operator_command(
        OperatorCommandRequest(
            schema_version="operator-command-request/v1",
            kind=OperatorCommandKind.START,
            operator_id="local-paper-operator",
            environment="ENGINEERING_PAPER",
            run_id=runtime._seed.run_id,
            idempotency_key="paper-start-with-baseline",
            nonce="paper-start-with-baseline-nonce",
            requested_at=requested_at,
            expires_at=DomainTime(requested_at.value + timedelta(minutes=1)),
        ),
        admitted_at=requested_at,
    )
    assert receipt.admitted
    assert receipt.lifecycle is OperatorCommandLifecycle.PREVIEW_ISSUED

    confirmed = runtime.confirm_operator_command(
        receipt.command_id,
        confirmed_at=DomainTime(requested_at.value + timedelta(milliseconds=100)),
    )

    assert confirmed.admitted
    assert confirmed.lifecycle is OperatorCommandLifecycle.APPLIED
    assert runtime.projection().runtime_phase.value == "OPERATING"
    assert runtime.projection().dispatch_interlock_active is False

    stale = runtime._start_preview(
        runtime.projection(),
        at=DomainTime(PAPER_BASELINE_AT.value + timedelta(seconds=7)),
    )
    assert stale.availability.value == "BLOCKED"
    assert "engineering_paper_start_safety_baseline_stale" in stale.reason_codes


def test_v2_dispatch_interlock_runs_before_dispatch_attempt() -> None:
    policy = _policy()
    profile = engineering_profile(simulator_identity=policy.identity)
    runtime = object.__new__(SQLiteModeIsolatedRuntime)
    runtime._engineering_profile = profile
    runtime._engineering_execution_policy = policy
    with pytest.raises(ValueError, match="bound local simulator policy"):
        runtime._require_engineering_paper_dispatch(PaperModeAdapter(), _command())
    assert (
        runtime._require_engineering_paper_dispatch(
            PaperModeAdapter(execution_policy=policy, profile=profile), _command()
        )
        is None
    )
