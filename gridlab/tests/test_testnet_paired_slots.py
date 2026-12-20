"""Race recorded BUY trades against a local SQLite retirement and replay the query."""

import json
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from gridlab.accounting.allocation import (
    AllocationProjection,
    apply_posting_batch,
    bind_paired_order_batch,
)
from gridlab.persistence.allocation_journal import _decode_batch, _encode_batch
from gridlab.canonical._identity import content_identity
from gridlab.runtime import testnet_campaign_cancellation as cancellations
from gridlab.runtime.testnet_paired_slots import pending_slots
from gridlab.runtime.testnet_reconciliation import (
    TestnetUnknownSubmissionResolution as Resolution,
    UnknownSubmissionState,
)
from test_testnet_epoch_coordinator import campaign as campaign, _time, _execution, _n


def _verify_resize_replay(journal, after):
    with journal._transaction() as db:
        rows = db.execute(
            "SELECT batch_json,batch_id,projection_fingerprint FROM testnet_admission_posting_batches "
            "WHERE allocation_id=? ORDER BY processing_position",
            (after.allocation_id,),
        ).fetchall()
    current = AllocationProjection.initial(after.run_id, after.allocation_id)
    resized = []
    for raw, identity, fingerprint in rows:
        batch = _decode_batch(json.loads(raw))
        assert batch.batch_id == identity
        before = current
        current = apply_posting_batch(before, batch)
        assert current.fingerprint == fingerprint
        if batch.resize_virtual_pair_on_completion:
            resized.append(identity)
            (pair,) = before.pair_obligations
            assert pair.paired_order_id != current.pair_obligations[0].paired_order_id
            legacy = replace(batch, resize_virtual_pair_on_completion=False)
            encoded = _encode_batch(legacy)
            assert "resize_virtual_pair_on_completion" not in encoded
            replayed = apply_posting_batch(before, _decode_batch(encoded))
            assert replayed.pair_obligations[0].paired_order_id == pair.paired_order_id
            assert replayed.balances == current.balances and replayed.fills == current.fills
            assert replayed.reservations == current.reservations
            bound = apply_posting_batch(
                before,
                bind_paired_order_batch(
                    run_id=before.run_id,
                    allocation_id=before.allocation_id,
                    grid_plan_epoch_id=pair.origin_epoch_id,
                    source_event_id="accepted",
                    event_time=batch.event_time,
                    processing_position=batch.processing_position,
                    obligation_id=pair.obligation_id,
                    accepted_order_id="accepted-sell",
                ),
            )
            position = batch.processing_position + 1
            with pytest.raises(ValueError, match="bound or inconsistent"):
                apply_posting_batch(
                    bound,
                    replace(
                        batch,
                        processing_position=position,
                        postings=tuple(
                            replace(p, processing_position=position) for p in batch.postings
                        ),
                    ),
                )
            assert bound.pair_obligations[0].paired_order_id == "accepted-sell"
    assert len(resized) == 1 and current == after


@pytest.mark.parametrize("outcome", ["empty", "partial", "two-partials", "full"])
def test_retirement_keeps_partial_or_filled_slots_and_forwards_new_receipts_once(
    campaign, tmp_path, monkeypatch, outcome
):
    make, _, owner, evidence, _, settlement, buy, store = campaign
    coordinator = make()
    coordinator.begin(owner.epoch_id, evidence(0, active=True))
    journal = coordinator.journal
    service = cancellations.SQLiteTestnetCampaignCancellation(
        tmp_path / "campaign.sqlite3", store, settlement
    )
    auth = SimpleNamespace(
        campaign_id=owner.campaign_id,
        account_generation_id=owner.generation_id,
        account_scope_id=owner.account_scope_id,
        authorization_id="fixture",
    )
    route = SimpleNamespace(
        grid_id=owner.grid_id,
        symbol=owner.symbol,
        run_id=owner.run_id,
        allocation_id=owner.allocation_id,
        effective_profile_id=owner.effective_profile_id,
        generation=SimpleNamespace(generation_id=owner.generation_id),
        adapter=Mock(),
    )
    route.adapter.dispatch.side_effect = TimeoutError
    (cancel,) = service.dispatch_retiring_buys(
        [route],
        journal=journal,
        session=Mock(),
        authorization=auth,
        at=_time(1),
        placement_time=lambda auth, at: at,
    )
    assert cancel.state == "AMBIGUOUS"

    def projection():
        return store.allocation_projection(owner.campaign_id, owner.generation_id, owner.grid_id)

    def slots():
        current = projection()
        with journal._transaction() as db:
            return pending_slots(db, {owner.grid_id: current})

    assert slots() == {owner.command_id: owner.grid_id}
    qty = {
        "empty": Decimal(0),
        "partial": Decimal("0.001"),
        "two-partials": Decimal("0.003"),
        "full": buy.base_quantity.decimal,
    }[outcome]
    update = replace(
        evidence(2, active=True).open_orders[0],
        order_status="FILLED" if outcome == "full" else "CANCELED",
        cumulative_base_quantity=_n(str(qty)),
        cumulative_quote_quantity=_n(str(qty * buy.price.decimal)),
    )
    trades = ()
    parts = (
        (Decimal("0.001"), Decimal("0.002"))
        if outcome == "two-partials"
        else ((qty,) if qty else ())
    )
    for trade_id, part in enumerate(parts, 10):
        trade = _execution(
            owner,
            buy,
            trade_id=trade_id,
            quantity=part,
            fee_asset="ETH",
            fee="0.000001",
            venue_order_id="123",
        )
        trades += (replace(trade, received_time=_time(2), exchange_transaction_time=_time(2)),)
    result = Resolution(
        UnknownSubmissionState.ORDER_FOUND,
        update,
        trades,
        1,
        "fixture",
        trade_history_complete=None,
    )
    monkeypatch.setattr(cancellations, "resolve_ambiguous_submission", lambda *a, **kw: result)
    applied = []
    incomplete = service.reconcile_retiring_buy(
        owner.command_id, {owner.symbol: object()}, at=_time(2), on_execution=applied.append
    )
    assert incomplete.status == "AWAITING_TRADE_DETAILS"
    assert slots() == {owner.command_id: owner.grid_id}
    result = replace(result, trade_history_complete=True)
    for n in (3, 4):
        receipt = service.reconcile_retiring_buy(
            owner.command_id, {owner.symbol: object()}, at=_time(n), on_execution=applied.append
        )
        assert receipt.status in ("RECONCILED", "ALREADY_RECONCILED")
    after = projection()
    assert [r.execution_identity for r in applied] == [t.execution_identity for t in trades]
    assert all(r.command_id == owner.command_id and r.status == "APPLIED" for r in applied)
    assert bool(after.pair_obligations) == bool(qty)
    assert after.balance("ETH") == qty - Decimal("0.000001") * len(trades)
    if outcome == "two-partials":
        _verify_resize_replay(journal, after)
        (pair,) = after.pair_obligations
        assert pair.paired_base_quantity == Decimal("0.00299")
        assert pair.residual_base_quantity == Decimal("0.000008")
        assert pair.paired_order_id == content_identity(
            "cumulative-paired-order/v2",
            {
                "obligation_id": pair.obligation_id,
                "remaining_quantity": format(pair.paired_base_quantity, "f"),
            },
        )
        (sell,) = (o for o in after.managed_orders if o.side == "SELL")
        assert (
            sell.order_id == pair.paired_order_id
            and sell.requested_base_quantity == pair.paired_base_quantity
        )
    assert slots() == ({owner.command_id: owner.grid_id} if qty else {})
    with journal._transaction() as db:
        assert db.execute(
            "SELECT source_command_id,consumed_by_command_id FROM testnet_campaign_paired_slots"
        ).fetchall() == [(owner.command_id, None)]
        if qty:
            exact = SimpleNamespace(
                role="paired_sell", side="SELL", origin_order_id=owner.managed_order_id
            )
            command = SimpleNamespace(side="SELL", exact_order_intent=exact, command_id="test-exit")

            def guard(execution):
                store.require_placement_open(
                    db,
                    owner.grid_id,
                    epoch_id=owner.epoch_id,
                    paired_command=command,
                    source_execution=execution,
                )

            guard(trades[0])
            exact.origin_order_id = "foreign"
            with pytest.raises(ValueError, match="obsolete epoch"):
                guard(trades[0])
            exact.origin_order_id = owner.managed_order_id
            with pytest.raises(ValueError, match="obsolete epoch"):
                guard(None)
            db.execute(
                "UPDATE testnet_campaign_paired_slots SET consumed_by_command_id='test-exit'"
            )
            guard(None)
            with pytest.raises(ValueError, match="obsolete epoch"):
                guard(trades[0])
            db.execute("UPDATE testnet_campaign_paired_slots SET consumed_by_command_id=NULL")
        if not qty:
            with pytest.raises(ValueError, match="complete release"):
                pending_slots(
                    db,
                    {
                        owner.grid_id: replace(
                            after,
                            reservations=(replace(after.reservations[0], quantity=Decimal(1)),),
                        )
                    },
                )
