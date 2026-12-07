from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from gridlab.accounting.allocation import (
    Account,
    AllocationProjection,
    AssetPosting,
    ManagedOrderState,
    PostingBatch,
    PostingCause,
    ReservationState,
    allocation_funding_batch,
    apply_posting_batch,
    managed_order_state_batch,
)
from gridlab.canonical.events import DomainTime
from gridlab.canonical.order_decisions import ExactOrderIntent, _strategy_intent_id
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.paper_capital import build_paper_capital_commitment_facts


RUN_ID = f"sha256:{'1' * 64}"
ALLOCATION_ID = f"sha256:{'2' * 64}"
EPOCH_ID = f"sha256:{'3' * 64}"
AT = DomainTime(datetime(2025, 1, 2, tzinfo=timezone.utc))


def _exact(value: str, kind: str) -> ExactDecimal:
    return ExactDecimal.parse(value, kind=kind)


def _funded() -> AllocationProjection:
    initial = AllocationProjection.initial(RUN_ID, ALLOCATION_ID)
    return apply_posting_batch(
        initial,
        allocation_funding_batch(
            run_id=RUN_ID,
            allocation_id=ALLOCATION_ID,
            grid_plan_epoch_id=EPOCH_ID,
            source_event_id=f"sha256:{'4' * 64}",
            event_time=AT,
            processing_position=1,
            assets={
                "BTC": _exact("0.5", "native_asset_quantity"),
                "EUR": _exact("1000", "native_asset_quantity"),
            },
            inventory_assets={"BTC"},
        ),
    )


def _with_buy_and_reservation(*, reserved: str = "20") -> AllocationProjection:
    projection = _funded()
    order_id = "venue-order-1"
    projection = apply_posting_batch(
        projection,
        managed_order_state_batch(
            run_id=RUN_ID,
            allocation_id=ALLOCATION_ID,
            grid_plan_epoch_id=EPOCH_ID,
            source_event_id=f"sha256:{'5' * 64}",
            event_time=AT,
            processing_position=2,
            order_id=order_id,
            rung_id="rung:1",
            side="BUY",
            state=ManagedOrderState.ACTIVE,
            base_asset="BTC",
            quote_asset="EUR",
            requested_base_quantity=_exact("0.2", "native_asset_quantity"),
            fixed_quote_principal=_exact("20", "native_asset_quantity"),
            paired_rung_id="rung:2",
            paired_price=_exact("110", "native_asset_quantity"),
            venue_quantity_step=_exact("0.0001", "native_asset_quantity"),
            venue_minimum_quantity=_exact("0.0001", "native_asset_quantity"),
            lot_id="lot:buy-1",
        ),
    )
    amount = _exact(reserved, "native_asset_quantity")
    batch = PostingBatch(
        schema_version="posting-batch/v1",
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        source_event_id=f"sha256:{'6' * 64}",
        event_time=AT,
        processing_position=3,
        postings=(
            AssetPosting(
                schema_version="asset-posting/v1",
                run_id=RUN_ID,
                allocation_id=ALLOCATION_ID,
                grid_plan_epoch_id=EPOCH_ID,
                native_asset="EUR",
                account=Account.AVAILABLE,
                amount=_exact(f"-{reserved}", "native_asset_quantity"),
                cause=PostingCause.RESERVATION,
                source_event_id=f"sha256:{'6' * 64}",
                event_time=AT,
                processing_position=3,
                order_id=order_id,
                obligation_id="obligation:buy-1",
                reservation_state=ReservationState.ACTIVE,
            ),
            AssetPosting(
                schema_version="asset-posting/v1",
                run_id=RUN_ID,
                allocation_id=ALLOCATION_ID,
                grid_plan_epoch_id=EPOCH_ID,
                native_asset="EUR",
                account=Account.RESERVED,
                amount=amount,
                cause=PostingCause.RESERVATION,
                source_event_id=f"sha256:{'6' * 64}",
                event_time=AT,
                processing_position=3,
                order_id=order_id,
                obligation_id="obligation:buy-1",
                reservation_state=ReservationState.ACTIVE,
            ),
        ),
    )
    return apply_posting_batch(projection, batch)


def _with_active_buy_without_reservation() -> AllocationProjection:
    projection = _with_buy_and_reservation()
    batch = PostingBatch(
        schema_version="posting-batch/v1",
        run_id=RUN_ID,
        allocation_id=ALLOCATION_ID,
        source_event_id=f"sha256:{'7' * 64}",
        event_time=AT,
        processing_position=4,
        postings=(
            AssetPosting(
                schema_version="asset-posting/v1",
                run_id=RUN_ID,
                allocation_id=ALLOCATION_ID,
                grid_plan_epoch_id=EPOCH_ID,
                native_asset="EUR",
                account=Account.RESERVED,
                amount=_exact("-20", "native_asset_quantity"),
                cause=PostingCause.RESERVATION_RELEASE,
                source_event_id=f"sha256:{'7' * 64}",
                event_time=AT,
                processing_position=4,
                order_id="venue-order-1",
                obligation_id="obligation:buy-1",
                reservation_state=ReservationState.RECONCILED_TERMINAL,
            ),
            AssetPosting(
                schema_version="asset-posting/v1",
                run_id=RUN_ID,
                allocation_id=ALLOCATION_ID,
                grid_plan_epoch_id=EPOCH_ID,
                native_asset="EUR",
                account=Account.AVAILABLE,
                amount=_exact("20", "native_asset_quantity"),
                cause=PostingCause.RESERVATION_RELEASE,
                source_event_id=f"sha256:{'7' * 64}",
                event_time=AT,
                processing_position=4,
            ),
        ),
    )
    return apply_posting_batch(projection, batch)


def _intent(**overrides) -> ExactOrderIntent:
    values = {
        "schema_version": "exact-order-intent/v1",
        "strategy_intent_id": f"sha256:{'8' * 64}",
        "run_id": RUN_ID,
        "allocation_id": ALLOCATION_ID,
        "epoch_id": EPOCH_ID,
        "rung_id": "rung:0",
        "paired_rung_id": "rung:1",
        "role": "initial_buy",
        "side": "BUY",
        "price": _exact("90", "price"),
        "paired_price": _exact("100", "price"),
        "base_quantity": _exact("0.1", "base_quantity"),
        "fixed_quote_principal": _exact("9", "quote_quantity"),
        "fee_asset": None,
        "fee_quantity": None,
        "net_base_quantity": None,
        "venue_rules_id": "venue-rules-1",
        "fee_policy_id": "fee-policy-1",
        "cause_id": "cause-1",
    }
    values.update(overrides)
    intent = ExactOrderIntent(**values)
    return replace(intent, strategy_intent_id=_strategy_intent_id(intent))


def _build(**overrides):
    values = {
        "allocation": _with_buy_and_reservation(),
        "expected_run_id": RUN_ID,
        "expected_allocation_id": ALLOCATION_ID,
        "epoch_id": EPOCH_ID,
        "base_asset": "BTC",
        "quote_asset": "EUR",
        "capital_envelope": _exact("250", "quote_quantity"),
        "still_effective_quote_commitment": _exact("75", "quote_quantity"),
        "still_effective_quote_commitment_source_identity": f"sha256:{'9' * 64}",
        "fee_reserve": _exact("5", "quote_quantity"),
        "projected_obligation_fees": _exact("1", "quote_quantity"),
        "projected_terminal_fees": _exact("0.5", "quote_quantity"),
        "authenticated_order_limit": 100,
        "foreign_open_orders": 0,
        "transition_active": False,
        "bootstrap_active": False,
        "transition_bootstrap_inventory": _exact("0", "base_quantity"),
        "proposed_maximum_inventory": _exact("0.8", "base_quantity"),
        "maximum_planned_inventory": _exact("1", "base_quantity"),
        "pending_buy_decisions": (_intent(),),
    }
    values.update(overrides)
    return build_paper_capital_commitment_facts(**values)


def test_builds_facts_from_allocation_orders_and_explicit_policy_inputs() -> None:
    evidence = _build()
    facts = evidence.capital_facts

    assert facts.allocation_fingerprint == _with_buy_and_reservation().fingerprint
    assert facts.epoch_id == EPOCH_ID
    assert facts.capital_envelope.decimal == Decimal("250")
    assert facts.committed_principal.decimal == Decimal("75")
    assert [item.decimal for item in facts.exposure_increasing_buy_principals] == [
        Decimal("20"),
        Decimal("9"),
    ]
    assert facts.current_inventory.decimal == Decimal("0.5")
    assert facts.pending_buy_inventory.decimal == Decimal("0.3")
    assert facts.effective_managed_orders == 1
    assert facts.authenticated_order_limit == 100
    assert evidence.source_identity == f"sha256:{'9' * 64}"
    assert evidence.source_quote_commitment == facts.committed_principal
    assert evidence.identity.startswith("sha256:")


def test_rejects_reserved_quote_above_principal_and_missing_order_binding() -> None:
    with pytest.raises(ValueError, match="reserved quote exceeds"):
        _build(allocation=_with_buy_and_reservation(reserved="21"))
    with pytest.raises(ValueError, match="one-to-one reservation"):
        _build(allocation=_with_active_buy_without_reservation())


def test_rejects_quote_commitment_below_active_and_pending_buy_principals() -> None:
    with pytest.raises(ValueError, match="below active and pending"):
        _build(still_effective_quote_commitment=_exact("28", "quote_quantity"))


@pytest.mark.parametrize(
    ("projection", "message"),
    [
        ("partial", "partially filled"),
        ("unknown", "outcome-unknown"),
        ("old_epoch", "different grid plan epoch"),
    ],
)
def test_rejects_unsupported_or_cross_epoch_managed_orders(projection: str, message: str) -> None:
    valid = _with_buy_and_reservation()
    order = valid.managed_orders[0]
    if projection == "partial":
        changed = replace(
            order,
            state=ManagedOrderState.PARTIALLY_FILLED,
            cumulative_base_quantity=Decimal("0.1"),
        )
    elif projection == "unknown":
        changed = replace(order, state=ManagedOrderState.OUTCOME_UNKNOWN)
    else:
        changed = replace(order, grid_plan_epoch_id=f"sha256:{'9' * 64}")
    allocation = replace(valid, managed_orders=(changed,))

    with pytest.raises(ValueError, match=message):
        _build(allocation=allocation)


def test_rejects_cross_run_pending_intent_and_transition_or_bootstrap() -> None:
    with pytest.raises(ValueError, match="run and epoch binding"):
        _build(pending_buy_decisions=(_intent(run_id=f"sha256:{'8' * 64}"),))
    with pytest.raises(ValueError, match="transition or bootstrap"):
        _build(transition_active=True)
    with pytest.raises(ValueError, match="transition or bootstrap"):
        _build(transition_bootstrap_inventory=_exact("0.01", "base_quantity"))


def test_rejects_pending_buy_on_an_occupied_or_duplicate_epoch_rung() -> None:
    with pytest.raises(ValueError, match="duplicates an effective or pending"):
        _build(pending_buy_decisions=(_intent(rung_id="rung:1"),))
    with pytest.raises(ValueError, match="duplicates an effective or pending"):
        _build(
            pending_buy_decisions=(
                _intent(),
                _intent(cause_id="cause-2"),
            )
        )
