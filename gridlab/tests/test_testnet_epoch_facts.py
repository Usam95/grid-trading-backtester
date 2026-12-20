"""Reconciled SQLite campaign evidence drives transition inputs."""

from dataclasses import replace
from decimal import Decimal
import pytest
from gridlab.canonical.safety import ClockEvidence, EvidenceCondition
from gridlab.runtime.market_data import BestBidOffer
from gridlab.runtime.testnet_campaign_strategy import (
    CampaignLossBaselines,
    _profile_for,
    build_campaign_decision_safety,
)
from gridlab.runtime.testnet_campaign_venue import TestnetCampaignProposalInputs as Inputs
from gridlab.runtime.testnet_epoch_facts import build_epoch_facts, _orders
from gridlab.runtime.testnet_epoch_coordinator import _check_fill_history
from test_ticket169_testnet_campaign_settlement import _execution
from test_testnet_epoch_coordinator import campaign as campaign, _time, _working_sell, NOW, exact
from test_ticket167_testnet_symbol_decisions import _window, _rules


import test_testnet_epoch_coordinator as fixture


@pytest.fixture(autouse=True)
def funded_manifest(monkeypatch):
    manifest = fixture._manifest()
    funded = replace(
        manifest,
        grids=tuple(
            replace(g, fee_reserve_quote=exact("5", "quote_quantity")) for g in manifest.grids
        ),
    )
    monkeypatch.setattr(fixture, "_manifest", lambda: funded)


def _allocation(campaign):
    owner = campaign[2]
    return campaign[-1].allocation_projection(owner.campaign_id, owner.generation_id, owner.grid_id)


def test_reconciled_campaign(campaign):
    make, proposal, owner, evidence, cancel, settlement, *_ = campaign
    coordinator = make()
    coordinator.begin(owner.epoch_id, evidence(0, active=True))
    with pytest.raises(ValueError, match="terminal BUY"):
        _orders(_allocation(campaign), proposal.epoch, frozenset())
    cancel()
    allocation = _allocation(campaign)
    at = _time(1)
    checkpoint = settlement.checkpoint(
        observation=evidence(1).observation,
        cutoff=at,
        source_coverage_complete=True,
        open_orders=(),
    )
    window = _window(owner.symbol, "fixture", at, 200)
    window = replace(
        window, candles=tuple(replace(c, high=exact("2058", "price")) for c in window.candles)
    )
    market = Inputs(
        window,
        _rules(owner.symbol, at),
        BestBidOffer("market-bbo/v1", "fixture", 1, owner.symbol, at, at, "1999", "1", "2001", "1"),
    )
    safety = build_campaign_decision_safety(
        _profile_for(proposal),
        allocation,
        market,
        checkpoint,
        epoch=proposal.epoch,
        loss_baselines=CampaignLossBaselines.open(
            replace(allocation, managed_orders=(), reservations=()), NOW
        ),
        clock=ClockEvidence(
            "clock-evidence/v1",
            EvidenceCondition.HEALTHY,
            at,
            at,
            at,
            exact("0", "duration_seconds"),
            False,
            "sha256:" + "a" * 64,
        ),
        private_stream_observed_at=at,
        control_path_observed_at=at,
        at=at,
    )
    args = dict(
        proposal=proposal,
        allocation=allocation,
        market=market,
        decision_safety=safety,
        checkpoint=checkpoint,
        request_fill_ids=frozenset(),
        at=at,
        requested_at=_time(0),
        started_at=NOW,
        last_completed_at=None,
        transitions_today=0,
        previous_epochs=(),
    )
    with pytest.raises(ValueError, match="fresh reconciled"):
        build_epoch_facts(**{**args, "checkpoint": replace(checkpoint, cutoff=_time(0))})
    facts = build_epoch_facts(**args)
    assert facts.inventory_basis.quantity.decimal == 0
    assert safety.safety.placement_allowed
    assert facts.recenter_closes == tuple(
        (c.closed_at, c.close.decimal) for c in window.candles[-2:]
    )
    with pytest.raises(ValueError, match="matching campaign safety"):
        build_epoch_facts(
            **{
                **args,
                "market": replace(
                    market, best_bid_offer=replace(market.best_bid_offer, bid_price="1998")
                ),
            }
        )
    assert coordinator.reassess(facts, evidence(1))


@pytest.mark.parametrize("retire", [False, True])
def test_reserved(campaign, tmp_path, retire):
    sell, command, trade = _working_sell(tmp_path / "campaign.sqlite3", campaign)
    allocation = _allocation(campaign)
    orders, late, count = _orders(allocation, campaign[1].epoch, frozenset())
    assert count == 1 and any(o.order_id == sell.managed_order_id for o in orders)
    assert late[0].fill_id == trade.execution_identity
    assert not _orders(allocation, campaign[1].epoch, frozenset({trade.execution_identity}))[1]
    with pytest.raises(ValueError, match="reservation"):
        _orders(replace(allocation, reservations=()), campaign[1].epoch, frozenset())
    child = replace(campaign[1].epoch, predecessor_epoch_id=campaign[1].epoch.epoch_id)
    original = frozenset({trade.execution_identity})
    carried, _, _ = _orders(allocation, child, original)
    assert len(carried) == 1 and carried[0].epoch_id == sell.epoch_id
    coordinator = campaign[0]()

    def evidence(n, closed=False):
        at = _time(n)
        amount = Decimal(150) - trade.last_quote_quantity.decimal
        if closed:
            amount += command.quantity.decimal * command.price.decimal - Decimal("0.001")
        state = fixture._account_state(
            sell,
            (
                fixture.TestnetAssetBalance(
                    asset="USDT", free=fixture._n(str(amount)), locked=fixture._n("0")
                ),
                fixture.TestnetAssetBalance(
                    asset="ETH",
                    free=fixture._n("0"),
                    locked=fixture._n("0" if closed else str(command.quantity.decimal)),
                ),
            ),
        )
        update = fixture.decode_testnet_order_response(
            fixture.order_row(
                symbol="ETHUSDT",
                orderId=124,
                clientOrderId=sell.client_order_id,
                status="NEW",
                side="SELL",
                updateTime=int(at.value.timestamp() * 1000),
                origQty=str(command.quantity.decimal),
                executedQty="0",
                cummulativeQuoteQty="0",
            ),
            account_scope_id=sell.account_scope_id,
            generation_id=sell.generation_id,
            received_at=at,
        )
        return fixture.EpochEvidence(
            replace(state, received_time=at), () if closed else (update,), at, True
        )

    if retire:
        start = coordinator.begin(sell.epoch_id, evidence(0))
        from gridlab.runtime.testnet_epoch_retirement import retiring_checkpoint

        with coordinator.journal._transaction() as db:
            with pytest.raises(ValueError, match="unverified retiring paired SELL"):
                retiring_checkpoint(db, replace(sell, venue_order_id="999"))
    execution = _execution(
        sell,
        command.exact_order_intent,
        trade_id=10,
        quantity=command.quantity.decimal,
        fee_asset="USDT",
        fee="0.001",
        venue_order_id="124",
    )
    execution = replace(execution, received_time=_time(1), exchange_transaction_time=_time(1))
    assert campaign[5].settle_execution(execution, recorded_at=_time(1)).status == "APPLIED"
    after = _allocation(campaign)
    assert after.fee_paid("USDT") == Decimal("0.001")
    from gridlab.persistence.allocation_journal import _encode_batch, _decode_batch
    from gridlab.accounting.allocation import apply_posting_batch

    payload = _encode_batch(after.last_batch)
    assert apply_posting_batch(allocation, _decode_batch(payload)).fingerprint == after.fingerprint
    if not retire:
        assert "retiring_epoch_checkpoint" not in payload
        with pytest.raises(ValueError, match="terminal BUY"):
            _orders(after, child, original)
        return
    assert payload["retiring_epoch_checkpoint"] == start.plan["checkpoint"]
    with pytest.raises(ValueError, match="terminal paired SELL"):
        _decode_batch(dict(payload, retiring_epoch_checkpoint="bad"))
    assert [o.side for o in after.managed_orders if o.state.value == "SUPPRESSED"] == ["BUY"]
    terminal, late, count = _orders(after, child, original)
    assert count == 0 and len(terminal) == 1 and terminal[0].terminal_proven
    assert late[0].original_epoch_id == sell.epoch_id
    real_orders, _, _ = _orders(after, campaign[1].epoch, original)
    facts = replace(
        fixture._facts(campaign[1], campaign[2], 2), old_orders=real_orders, late_fill_postings=late
    )
    assert coordinator.reassess(facts, evidence(2, closed=True))
    with coordinator.journal._transaction() as db:
        _, report = coordinator._prior(db)
    from gridlab.runtime.testnet_epoch_finance import _audit

    (retired,) = (o for g in report["grids"] for o in g["orders"] if o["state"] == "SUPPRESSED")
    retired["retirement"]["checkpoint"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="retirement checkpoint differs"):
        _audit(report)


def test_refresh_accepts_new_fill_sorted_before_history_only_when_previous_is_unchanged():
    original = {"fill_id": "b", "fee_quantity": "0.001"}
    extra = {"fill_id": "a", "fee_quantity": "0.002"}
    _check_fill_history([original], [extra, original])
    for rows in ([extra], [extra, dict(original, fee_quantity="0")], [extra, original, original]):
        with pytest.raises(ValueError, match="prior fills changed"):
            _check_fill_history([original], rows)
