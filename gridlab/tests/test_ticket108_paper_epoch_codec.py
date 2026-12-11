from __future__ import annotations

import copy
import json

import pytest

from gridlab.canonical.adaptation import decide_adaptation
from gridlab.canonical.events import DomainTime
from gridlab.canonical.plan import GridPlanEpoch, QuantizedRung
from gridlab.runtime.paper_epoch_codec import (
    decode_grid_plan_epoch,
    encode_grid_plan_epoch,
)
from test_canonical_adaptive import (
    BOUNDARY,
    DerivedGridPlan,
    GridObligation,
    AllocationAssumptions,
    VenueRuleEvidence,
    exact,
    observation,
    strategy,
)


def _epoch(schema: str = "grid-plan/v2") -> GridPlanEpoch:
    config = strategy()
    observed = observation()
    decision = decide_adaptation(config.adaptation_policy, observed, DomainTime(BOUNDARY))
    logical = tuple(
        exact(value, "price")
        for value in (
            "90.0000000000",
            "94.5000000000",
            "99.2250000000",
            "104.1862500000",
            "109.3955625000",
        )
    )
    if schema == "grid-plan/v1":
        rung_prices = ("90.00", "94.50", "99.22", "104.18", "109.39")
        rungs = tuple(
            QuantizedRung(index, exact(price, "price"), "BUY" if index < 3 else "SELL")
            for index, price in enumerate(rung_prices)
        )
    else:
        sided = (
            ("90.00", "90.01"),
            ("94.50", "94.51"),
            ("99.22", "99.23"),
            ("104.18", "104.19"),
            ("109.39", "109.40"),
        )
        rungs = tuple(
            QuantizedRung(
                index,
                exact(buy if index < 3 else sell, "price"),
                "BUY" if index < 3 else "SELL",
                exact(buy, "price"),
                exact(sell, "price"),
            )
            for index, (buy, sell) in enumerate(sided)
        )
    plan = DerivedGridPlan(
        schema_version=schema,
        lower=logical[0],
        upper=logical[-1],
        reference_price=exact("100.00", "price"),
        unquantized_rungs=logical,
        rungs=rungs,
        fixed_quote_principal=exact("20.00", "quote_quantity"),
        obligations=tuple(
            GridObligation(index, "BUY" if index < 3 else "SELL", exact("20.00", "quote_quantity"))
            for index in range(5)
        ),
        allocation_assumptions=AllocationAssumptions(
            exact("245.00", "quote_quantity"),
            exact("0.00000", "base_quantity"),
            exact("5.00", "quote_quantity"),
        ),
        derivation_semantics="codec-test-plan/v1",
    )
    rules = VenueRuleEvidence(
        schema_version="venue-rules/v1",
        source=observed.source,
        observed_at=observed.event_time,
        environment="production",
        tick_size=exact("0.01", "price_increment"),
        step_size=exact("0.00001", "quantity_increment"),
        minimum_price=exact("0.01", "price"),
        maximum_price=None,
        minimum_quantity=exact("0.00010", "base_quantity"),
        maximum_quantity=None,
        minimum_notional=exact("5.00", "quote_quantity"),
        maximum_notional=None,
    )
    return GridPlanEpoch.derive(
        configuration=config,
        observation=observed,
        decision=decision,
        predecessor_epoch_id=None,
        derivation_causation_id="codec-test-cause",
        venue_rules=rules,
        plan=plan,
        presentation={"label": "preview", "items": ["one", "two"]},
    )


@pytest.mark.parametrize("schema", ["grid-plan/v1", "grid-plan/v2"])
def test_epoch_codec_round_trips_full_identity_and_is_deterministic(schema: str) -> None:
    epoch = _epoch(schema)
    encoded = encode_grid_plan_epoch(epoch)
    assert json.dumps(encoded, sort_keys=True, separators=(",", ":")) == json.dumps(
        encode_grid_plan_epoch(epoch), sort_keys=True, separators=(",", ":")
    )
    restored = decode_grid_plan_epoch(encoded)
    assert restored == epoch
    assert restored.epoch_id == epoch.epoch_id
    assert restored.presentation == epoch.presentation
    if schema == "grid-plan/v2":
        assert tuple(r.buy_price for r in restored.plan.rungs) == tuple(
            r.buy_price for r in epoch.plan.rungs
        )
        assert tuple(r.sell_price for r in restored.plan.rungs) == tuple(
            r.sell_price for r in epoch.plan.rungs
        )


def test_decoder_rejects_malformed_and_mismatched_identity() -> None:
    payload = encode_grid_plan_epoch(_epoch())
    wrong_identity = copy.deepcopy(payload)
    wrong_identity["epoch_id"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="identity does not match"):
        decode_grid_plan_epoch(wrong_identity)

    malformed = copy.deepcopy(payload)
    epoch_payload = malformed["epoch"]
    epoch_payload["fields"]["derivation_causation_id"] = "modified"
    with pytest.raises(ValueError, match="identity does not match"):
        decode_grid_plan_epoch(malformed)

    malformed = copy.deepcopy(payload)
    malformed["epoch"]["fields"]["plan"]["fields"]["schema_version"] = "grid-plan/v1"
    with pytest.raises((ValueError, TypeError)):
        decode_grid_plan_epoch(malformed)
