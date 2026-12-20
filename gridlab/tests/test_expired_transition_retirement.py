"""Expired BUY cancellation cannot reactivate without a fresh handoff."""

from contextlib import closing
from dataclasses import replace
from datetime import datetime
import json
import sqlite3

import pytest

from gridlab.runtime.contracts import TestnetAssetBalance
from gridlab.runtime.testnet import decode_testnet_order_response
from gridlab.runtime.testnet_epoch_coordinator import EpochEvidence
from test_testnet_adaptive_application import _RepeatedVenue, _exercise, _read
from test_testnet_epoch_coordinator import _facts, _time, _working_sell, campaign as campaign
from test_ticket164_testnet_transport import order_row
from test_ticket169_testnet_campaign_settlement import _account_state, _n


def test_retirement_needs_terminal_buy_and_blocks_reusing_stale_authority(campaign):
    make, proposal, owner, evidence, cancel, *_ = campaign
    epoch = proposal.epoch
    limit = epoch.configuration.adaptation_policy.transition_expiry.total_seconds()
    ctrl = make()
    intent = ctrl.begin(epoch.epoch_id, evidence(0, active=True))
    with pytest.raises(ValueError, match="unexpired"):
        ctrl.retire_expired(epoch, evidence(limit - 1, active=True))
    with pytest.raises(ValueError, match="obsolete BUY"):
        ctrl.retire_expired(epoch, evidence(limit, active=True))
    assert ctrl.journal.latest() == intent
    cancel()
    stale = ctrl.reassess(_facts(proposal, owner, 1), evidence(1))
    marker = ctrl.retire_expired(epoch, evidence(limit))
    assert not marker.buy_ids and not marker.evidence_id
    with pytest.raises(ValueError, match="retired"):
        ctrl.reassess(_facts(proposal, owner, 2), evidence(limit + 1))
    with pytest.raises(ValueError, match="fresh assessment"):
        ctrl.activate(stale.evidence_id, evidence(limit + 1))
    with pytest.raises(ValueError, match="two new"):
        ctrl.begin(
            epoch.epoch_id, evidence(limit + 60), trigger_closes=(_time(limit), _time(limit + 60))
        )
    with pytest.raises(ValueError, match="restart"):
        make().begin(epoch.epoch_id, evidence(limit + 121))
    assert ctrl.journal.latest() == marker


def test_retirement_carries_verified_paired_sell_and_refuses_missing_venue_order(
    tmp_path, campaign
):
    make, proposal, owner, *_ = campaign
    sell, command, trade = _working_sell(tmp_path / "campaign.sqlite3", campaign)
    limit = proposal.epoch.configuration.adaptation_policy.transition_expiry.total_seconds()

    def evidence(n):
        at = _time(n)
        observation = _account_state(
            owner,
            (
                TestnetAssetBalance(
                    asset="USDT",
                    free=_n(str(150 - trade.last_quote_quantity.decimal)),
                    locked=_n("0"),
                ),
                TestnetAssetBalance(
                    asset="ETH", free=_n("0"), locked=_n(str(command.quantity.decimal))
                ),
            ),
        )
        update = decode_testnet_order_response(
            order_row(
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
            account_scope_id=owner.account_scope_id,
            generation_id=owner.generation_id,
            received_at=at,
        )
        return EpochEvidence(replace(observation, received_time=at), (update,), at, True)

    ctrl = make()
    request = ctrl.begin(proposal.epoch.epoch_id, evidence(0))
    with pytest.raises(ValueError):
        ctrl.retire_expired(proposal.epoch, replace(evidence(limit), open_orders=()))
    assert ctrl.journal.latest() == request
    retired = ctrl.retire_expired(proposal.epoch, evidence(limit))
    assert retired.sell_ids == request.sell_ids == (sell.managed_order_id,)
    assert retired.execution_count == request.execution_count


def test_reversal_retires_only_old_request_then_two_new_closes_allow_rotation(tmp_path):
    class Reversal(_RepeatedVenue):
        stop_after = 810

        def market(self, at):
            market = super().market(at)
            if self.seconds < 360 and any(op == "DELETE" for op, _ in self.writes):
                market.best_bid_offer = replace(
                    market.best_bid_offer, bid_price="1550.00", ask_price="1550.01"
                )
            return market

    _, path, venue, status = _exercise(tmp_path, Reversal, "1552")
    initial, retired, fresh, assessed, active = status["adaptation_history"]
    assert [row["phase"] for row in status["adaptation_history"]] == [
        "CANCELLING",
        "RETIRED",
        "CANCELLING",
        "RECONCILED",
        "ACTIVE",
    ]
    assert initial["buys"] and not fresh["buys"]
    assert initial["source"] == retired["source"] == fresh["source"] == active["source"]
    assert assessed["successor"] == active["successor"]
    assert (
        datetime.fromisoformat(retired["at"]) - datetime.fromisoformat(initial["at"])
    ).total_seconds() >= 300
    assert all(
        datetime.fromisoformat(bar["at"]) > datetime.fromisoformat(retired["at"])
        for bar in fresh["trigger_closes"]
    )
    assert [op for op, _ in venue.writes] == ["POST", "DELETE", "POST", "DELETE"]
    assert venue.writes[2][1] >= 780
    [budget] = tmp_path.glob("*.epochs.json")
    [reservation] = _read(budget)["reservations"]
    assert reservation["successor"] == active["successor"]
    with closing(
        sqlite3.connect((path / "campaign.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        plans = [
            json.loads(row[0])
            for row in db.execute(
                "SELECT decision FROM testnet_epoch_assessments ORDER BY sequence"
            )
        ]
        assert len(plans) == 5
        assert plans[1]["retired_at"] and plans[1]["checkpoint"] == retired["checkpoint"]
        assert plans[0]["requested_at"] != plans[2]["requested_at"]
        assert db.execute("SELECT phase FROM testnet_epoch_handoffs").fetchall() == [("ACTIVE",)]
    ledger = _read(path / "financial-terminal.json")
    assert not ledger["unexplained_native_differences"] and not ledger["unsettled_native_deltas"]
