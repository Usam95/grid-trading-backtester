from __future__ import annotations

from dataclasses import replace

import pytest

from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.paper_capital_policy import PaperCapitalSafetyPolicy


RUN_ID = f"sha256:{'1' * 64}"
ALLOCATION_ID = f"sha256:{'2' * 64}"
EPOCH_ID = f"sha256:{'3' * 64}"
COMMITMENT_ID = f"sha256:{'4' * 64}"
SIMULATOR_ID = f"sha256:{'5' * 64}"


def _exact(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def _policy(**overrides) -> PaperCapitalSafetyPolicy:
    values = {
        "run_id": RUN_ID,
        "allocation_id": ALLOCATION_ID,
        "epoch_id": EPOCH_ID,
        "base_asset": "BTC",
        "quote_asset": "EUR",
        "source_commitment_identity": COMMITMENT_ID,
        "source_commitment_value": _exact("250", "quote_quantity"),
        "capital_envelope": _exact("250", "quote_quantity"),
        "fee_reserve": _exact("5", "quote_quantity"),
        "projected_obligation_fees": _exact("1", "quote_quantity"),
        "projected_terminal_fees": _exact("0.5", "quote_quantity"),
        "proposed_maximum_inventory": _exact("1.5", "base_quantity"),
        "maximum_planned_inventory": _exact("2", "base_quantity"),
        "simulator_policy_identity": SIMULATOR_ID,
        "local_simulator_max_order_count": 10,
    }
    values.update(overrides)
    return PaperCapitalSafetyPolicy(**values)


def test_policy_is_immutable_run_scoped_and_round_trips_exact_values() -> None:
    policy = _policy()

    assert policy.evidence_authority == "NON_QUALIFYING"
    assert policy.source_commitment_value == _exact("250", "quote_quantity")
    assert PaperCapitalSafetyPolicy.from_payload(policy.to_payload()) == policy
    assert policy.identity == PaperCapitalSafetyPolicy.from_payload(policy.to_payload()).identity
    with pytest.raises((AttributeError, TypeError)):
        policy.fee_reserve = _exact("6", "quote_quantity")

    # Current effective commitments are runtime facts and cannot mutate this policy.
    assert "still_effective_quote_commitment" not in policy.to_payload()
    assert "authenticated_order_limit" not in policy.to_payload()
    assert "foreign_open_orders" not in policy.to_payload()


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("run_id", f"sha256:{'a' * 64}", "run binding"),
        ("allocation_id", f"sha256:{'b' * 64}", "run binding"),
        ("epoch_id", f"sha256:{'c' * 64}", "run binding"),
        ("base_asset", "ETH", "assets"),
        ("simulator_policy_identity", f"sha256:{'d' * 64}", "simulator identity"),
        ("local_simulator_max_order_count", 9, "order limit"),
    ],
)
def test_policy_rejects_mismatched_runtime_bindings(field, value, message) -> None:
    policy = _policy()
    actual = {
        "run_id": RUN_ID,
        "allocation_id": ALLOCATION_ID,
        "epoch_id": EPOCH_ID,
        "base_asset": "BTC",
        "quote_asset": "EUR",
        "simulator_policy_identity": SIMULATOR_ID,
        "simulator_max_open_orders": 10,
    }
    actual["simulator_max_open_orders" if field == "local_simulator_max_order_count" else field] = (
        value
    )

    with pytest.raises(ValueError, match=message):
        policy.assert_matches_run(**actual)


@pytest.mark.parametrize("limit", [0, -1, 21, True])
def test_policy_rejects_unsupported_local_simulator_order_limits(limit) -> None:
    with pytest.raises(ValueError, match="local simulator order limit"):
        _policy(local_simulator_max_order_count=limit)


def test_policy_rejects_invalid_exact_values_and_commitment_identity() -> None:
    with pytest.raises(ValueError, match="source commitment.*quote_quantity"):
        _policy(source_commitment_value=_exact("1", "base_quantity"))
    with pytest.raises(ValueError, match="commitment source identity"):
        _policy(source_commitment_identity="operator-entered")
    with pytest.raises(ValueError, match="planned inventory bound"):
        _policy(
            proposed_maximum_inventory=_exact("3", "base_quantity"),
            maximum_planned_inventory=_exact("2", "base_quantity"),
        )


def test_policy_payload_rejects_authority_changes_and_unknown_fields() -> None:
    payload = _policy().to_payload()
    payload["evidence_authority"] = "QUALIFYING"
    with pytest.raises(ValueError, match="cannot gain qualifying authority"):
        PaperCapitalSafetyPolicy.from_payload(payload)

    payload = _policy().to_payload()
    payload["authenticated_order_limit"] = 100
    with pytest.raises(ValueError, match="missing or unknown fields"):
        PaperCapitalSafetyPolicy.from_payload(payload)


def test_policy_identity_binds_source_commitment_and_each_static_bound() -> None:
    baseline = _policy()
    assert (
        replace(
            baseline,
            source_commitment_value=_exact("240", "quote_quantity"),
        ).identity
        != baseline.identity
    )
    assert (
        replace(
            baseline,
            fee_reserve=_exact("6", "quote_quantity"),
        ).identity
        != baseline.identity
    )
