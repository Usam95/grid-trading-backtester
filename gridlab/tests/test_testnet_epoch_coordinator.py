"""Exercise the coordinator using real SQLite Testnet campaign stores and fixture receipts."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from gridlab.canonical.epoch_transition import ManagedOrderState, OldEpochOrder
from gridlab.canonical.events import DomainTime
from gridlab.canonical.initial_epoch import PlanAdmissionContext
from gridlab.canonical.safety import AllowedCommandClass
from gridlab.runtime.contracts import TestnetAssetBalance
from gridlab.runtime.testnet import decode_testnet_order_response
from gridlab.runtime.testnet_campaign_dispatch import DispatchState, SQLiteTestnetDispatchJournal
from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore
from gridlab.runtime.testnet_epoch_coordinator import EpochEvidence, TestnetEpochCoordinator
from gridlab.runtime.testnet_epoch_journal import SQLiteEpochJournal
from test_epoch_transition import facts, exact
from test_ticket164_testnet_transport import order_row
from test_ticket167_testnet_symbol_decisions import _safety
from test_ticket168_testnet_shared_admission import NOW, _manifest
from test_ticket169_testnet_campaign_settlement import _account_state, _execution, _n


def _time(offset):
    return DomainTime(NOW.value + timedelta(hours=8, seconds=offset))


def _ack(path, settlement, command_id, venue="123"):
    owner = settlement.bind_venue_order(command_id, venue, bound_at=NOW)
    dispatch = SQLiteTestnetDispatchJournal(path)
    dispatch.claim(
        command_id=command_id,
        campaign_id=owner.campaign_id,
        account_generation_id=owner.generation_id,
        grid_id=owner.grid_id,
        symbol=owner.symbol,
        claimed_at=NOW,
        transactional_gate=lambda db: None,
    )
    dispatch.complete(
        command_id=command_id,
        state=DispatchState.ACKNOWLEDGED,
        completed_at=NOW,
        venue_order_id=venue,
        reason="fixture",
    )
    return owner


@pytest.fixture
def campaign(tmp_path):
    from gridlab.canonical.adaptation import AdaptationState
    from gridlab.canonical.initial_epoch import BootstrapEvidence
    from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore
    from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore
    from gridlab.runtime.testnet_symbol_decisions import build_testnet_grid_proposal
    from test_ticket167_testnet_symbol_decisions import _policy, _rules, _window

    path = tmp_path / "campaign.sqlite3"
    generation = "sha256:" + "a" * 64
    account = SQLiteTestnetAccountStore(path)
    account.pin_campaign("campaign", generation, _manifest())
    store = SQLiteTestnetAdmissionStore(path)
    store.initialize_campaign("campaign", generation, initialized_at=NOW)
    binding = account.load_grid_run("campaign", generation, "eth-a")
    proposal = build_testnet_grid_proposal(
        profile=binding.profile,
        policy=_policy(),
        candles=_window("ETHUSDT", "fixture", NOW, 100),
        venue_rules=_rules("ETHUSDT", NOW),
        bootstrap_evidence=BootstrapEvidence.incomplete(),
        allocation=store.allocation_projection("campaign", generation, "eth-a"),
        safety=_safety(AdaptationState.RANGE_NORMAL, NOW),
        run_id=binding.run_id,
        allocation_id=binding.canonical_allocation_id,
        decision_time=NOW,
    )
    buy = next(i for i in proposal.decision.intents if i.side == "BUY")
    receipt = store.admit(
        proposal,
        buy,
        campaign_id="campaign",
        account_generation_id=generation,
        idempotency_key="buy",
        admitted_at=NOW,
    )
    settlement = SQLiteTestnetCampaignSettlementStore(path)
    owner = _ack(path, settlement, receipt.command.command_id)
    scope = dict(campaign_id=owner.campaign_id, grid_id="eth-a", run_id=proposal.run_id)

    def coordinator():
        return TestnetEpochCoordinator(
            SQLiteEpochJournal(path, **scope),
            source_revision="fixture",
            maximum_age=timedelta(seconds=2),
        )

    def update(at, status="NEW"):
        return decode_testnet_order_response(
            order_row(
                symbol="ETHUSDT",
                orderId=123,
                clientOrderId=owner.client_order_id,
                status=status,
                updateTime=int(at.value.timestamp() * 1000),
                origQty=str(buy.base_quantity.decimal),
                executedQty="0",
                cummulativeQuoteQty="0",
            ),
            account_scope_id=owner.account_scope_id,
            generation_id=owner.generation_id,
            received_at=at,
        )

    def evidence(n, *, active=False):
        at = _time(n)
        locked = buy.price.decimal * buy.base_quantity.decimal if active else Decimal(0)
        state = _account_state(
            owner,
            [TestnetAssetBalance(asset="USDT", free=_n(str(150 - locked)), locked=_n(str(locked)))],
        )
        return EpochEvidence(
            replace(state, received_time=at), (update(at),) if active else (), at, True
        )

    def cancel():
        result = settlement.reconcile_terminal_order(
            owner.command_id,
            update(_time(0.5), "CANCELED"),
            trade_history_complete=True,
            recorded_at=_time(0.5),
        )
        assert result.status == "RECONCILED"

    return coordinator, proposal, owner, evidence, cancel, settlement, buy, store


def _facts(proposal, owner, n):
    at = _time(n)
    source = facts()
    epoch = proposal.epoch
    observation = replace(
        source.observation,
        event_time=at,
        window_start=DomainTime(at.value - timedelta(minutes=5)),
        window_end=at,
        trend=exact("0", "ratio"),
        reference_price=exact("2000", "price"),
        prior_decision=replace(
            source.observation.prior_decision,
            state=epoch.decision.state,
            decision_id=epoch.decision.decision_id,
            decision_time=NOW,
        ),
        confirmations=tuple(
            replace(c, decision_time=DomainTime(at.value - timedelta(minutes=2 - i)))
            for i, c in enumerate(source.observation.confirmations)
        ),
    )
    safety = _safety(epoch.decision.state, at)
    return replace(
        source,
        active_epoch=epoch,
        observation=observation,
        decision_time=at,
        active_epoch_started_at=NOW,
        last_transition_completed_at=None,
        transition_requested_at=_time(0),
        safety=replace(
            safety,
            allowed_command_classes=(
                *safety.allowed_command_classes,
                AllowedCommandClass.RECONCILIATION,
                AllowedCommandClass.REPLACEMENT,
            ),
        ),
        old_orders=(
            OldEpochOrder(
                owner.managed_order_id,
                epoch.epoch_id,
                "BUY",
                ManagedOrderState.CANCELLED,
                True,
                False,
                True,
                False,
            ),
        ),
        inventory_basis=replace(
            source.inventory_basis,
            base_asset="ETH",
            quantity=exact("0", "base_quantity"),
            reconciled_at=at,
        ),
        late_fill_postings=(),
        admission_context=PlanAdmissionContext.initial(),
        venue_rules=replace(epoch.venue_rules, observed_at=at),
    )


def test_recovery_requires_fresh_assessment_and_legacy_api_cannot_skip_it(campaign):
    make, proposal, owner, evidence, cancel, *_ = campaign
    coordinator = make()
    source = proposal.epoch.epoch_id
    start = coordinator.begin(source, evidence(0, active=True))
    assert start.buy_ids == (owner.managed_order_id,)
    with pytest.raises(ValueError, match="coordinator"):
        coordinator.journal.reconcile(
            source,
            cancelled_ids=start.buy_ids,
            preserved_sell_ids=(),
            evidence_id="forged",
            consistent=True,
        )
    cancel()
    with pytest.raises(ValueError):
        coordinator.reassess(_facts(proposal, owner, 1), evidence(0, active=True))
    first = coordinator.reassess(_facts(proposal, owner, 1), evidence(1))
    assert first.phase == "RECONCILED"
    with pytest.raises(ValueError, match="stale"):
        coordinator.activate(first.evidence_id, evidence(1))
    with pytest.raises(ValueError, match="new assessment"):
        coordinator.activate(first.evidence_id, evidence(4))
    restored = make()
    with pytest.raises(ValueError, match="restart"):
        restored.activate(first.evidence_id, evidence(2))
    with pytest.raises(ValueError):
        restored.reassess(_facts(proposal, owner, 1), evidence(2))
    blocked = _facts(proposal, owner, 2)
    with pytest.raises(ValueError, match="authorized"):
        restored.reassess(
            replace(blocked, safety=replace(blocked.safety, placement_allowed=False)), evidence(2)
        )
    next_decision = restored.reassess(_facts(proposal, owner, 2), evidence(2))
    assert next_decision.evidence_id != first.evidence_id
    with pytest.raises(ValueError):
        restored.activate(first.evidence_id, evidence(3))
    assert restored.activate(next_decision.evidence_id, evidence(3)).phase == "ACTIVE"
    admission = campaign[-1]
    with restored.journal._transaction() as db, pytest.raises(ValueError, match="epoch"):
        admission.require_placement_open(
            db, owner.grid_id, epoch_id=next_decision.successor_epoch_id
        )
    with pytest.raises(ValueError):
        admission.bind_reconciled_epoch(make().journal)
    admission.bind_reconciled_epoch(restored.journal)
    with restored.journal._transaction() as db:
        admission.require_placement_open(
            db, owner.grid_id, epoch_id=next_decision.successor_epoch_id
        )
        with pytest.raises(ValueError, match="epoch"):
            admission.require_placement_open(db, owner.grid_id, epoch_id=source)
    with pytest.raises(ValueError, match="coordinator"):
        make().journal.recover(source, evidence_id="manual", consistent=True)


def test_obsolete_buy_or_partial_without_paired_sell_cannot_advance(campaign):
    make, proposal, owner, evidence, _, settlement, buy, _ = campaign
    coordinator = make()
    start = coordinator.begin(proposal.epoch.epoch_id, evidence(0, active=True))
    with pytest.raises(ValueError, match="obsolete"):
        coordinator.reassess(_facts(proposal, owner, 1), evidence(1, active=True))
    trade = _execution(
        owner,
        buy,
        trade_id=7,
        quantity=Decimal(".001"),
        fee_asset="ETH",
        fee="0.000001",
        venue_order_id="123",
    )
    assert settlement.settle_execution(trade, recorded_at=_time(2)).status == "APPLIED"
    with pytest.raises(ValueError):
        coordinator.reassess(_facts(proposal, owner, 3), evidence(3))
    assert coordinator.journal.latest() == start


@pytest.mark.parametrize("when", ["before", "after", "restart"])
def test_virtual_sell_permits_only_partial_buy_retirement(campaign, when):
    make, proposal, owner, evidence, _, settlement, buy, _ = campaign
    coordinator = make()
    if when != "before":
        initial_request = coordinator.begin(owner.epoch_id, evidence(-2, active=True))
    trade = _execution(
        owner,
        buy,
        trade_id=7,
        quantity=Decimal(".001"),
        fee_asset="ETH",
        fee="0.000001",
        venue_order_id="123",
    )
    assert settlement.settle_execution(trade, recorded_at=_time(-1)).status == "APPLIED"
    initial = evidence(0, active=True)
    (original,) = initial.open_orders
    receipt = replace(
        original,
        order_status="PARTIALLY_FILLED",
        cumulative_base_quantity=trade.last_base_quantity,
        cumulative_quote_quantity=trade.last_quote_quantity,
    )
    (quote,) = initial.observation.balances
    remaining = quote.locked.decimal - trade.last_quote_quantity.decimal
    state = replace(
        initial.observation,
        balances=(
            replace(quote, locked=_n(str(remaining))),
            TestnetAssetBalance(asset="ETH", free=_n("0.000999"), locked=_n("0")),
        ),
    )
    snapshot = EpochEvidence(state, (receipt,), _time(0), True)
    if when == "before":
        start = coordinator.begin(owner.epoch_id, snapshot)
    else:
        assert coordinator.journal.requires_reconciliation
        original_owner = coordinator
        if when == "restart":
            coordinator = make()
        with pytest.raises(ValueError, match="stale"):
            coordinator.refresh_cancellation(replace(snapshot, cutoff=_time(5)))
        with pytest.raises(ValueError, match="missing open orders"):
            coordinator.refresh_cancellation(replace(snapshot, open_orders=()))
        assert coordinator.journal.latest() == initial_request
        start = coordinator.refresh_cancellation(snapshot)
        assert start.execution_count == 1 and start.phase == "CANCELLING"
        assert not coordinator.journal.requires_reconciliation
        assert start.plan["requested_at"] == initial_request.plan["requested_at"]
        assert start.evidence_id is None
        with pytest.raises(ValueError, match="stale"):
            original_owner.refresh_cancellation(snapshot)
    assert start.buy_ids == (owner.managed_order_id,)
    assert len(start.plan["unbound_pairs"]) == 1 and not start.sell_ids
    with pytest.raises(ValueError, match="unbound paired SELL"):
        make().reassess(_facts(proposal, owner, 1), evidence(1))
    with pytest.raises(ValueError):
        coordinator.activate("unapproved", evidence(1))
    assert coordinator.journal.latest() == start


def test_stale_missing_open_orders_and_stop(campaign):
    make, proposal, owner, evidence, cancel, _, _, store = campaign
    coordinator = make()
    source = proposal.epoch.epoch_id
    opening = evidence(0, active=True)
    for invalid in (
        replace(opening, cutoff=_time(3)),
        replace(opening, open_orders=()),
        replace(opening, source_coverage_complete=False),
    ):
        with pytest.raises(ValueError):
            coordinator.begin(source, invalid)
    coordinator.begin(source, opening)
    cancel()
    store.request_stop(grid_id=None, requested_at=_time(1))
    with pytest.raises(ValueError, match="STOP"):
        coordinator.refresh_cancellation(evidence(2))
    with pytest.raises(ValueError, match="STOP"):
        coordinator.reassess(_facts(proposal, owner, 2), evidence(2))


def _working_sell(path, campaign):
    from gridlab.canonical._identity import content_identity
    from gridlab.canonical.order_decisions import decide_fill_reaction
    from gridlab.runtime.testnet import (
        TestnetPlanAuthorization,
        TestnetPlanConsequenceAuthorization,
        preview_plan,
    )
    from gridlab.runtime.testnet_shared_admission import (
        testnet_command_for_fill_reaction,
        testnet_command_for_proposal,
    )
    from test_ticket169_testnet_campaign_runner import _fill_reaction_input

    _, proposal, owner, _, _, settlement, buy, store = campaign
    trade = _execution(
        owner,
        buy,
        trade_id=7,
        quantity=buy.base_quantity.decimal,
        fee_asset="ETH",
        fee="0",
        venue_order_id="123",
    )
    trade = replace(trade, managed_order_id=owner.managed_order_id)
    assert settlement.settle_execution(trade, recorded_at=NOW).status == "APPLIED"
    allocation = store.allocation_projection(owner.campaign_id, owner.generation_id, owner.grid_id)
    request = _fill_reaction_input(proposal, allocation, trade)
    reaction = decide_fill_reaction(request)
    command = testnet_command_for_fill_reaction(
        reaction.intents[0],
        decision_id=reaction.decision_id,
        source_execution_identity=trade.execution_identity,
    )
    rules = proposal.epoch.venue_rules
    expiry = DomainTime(NOW.value + timedelta(minutes=5))
    preview = preview_plan(
        epoch_id=owner.epoch_id,
        symbol=owner.symbol,
        generation_id=owner.generation_id,
        rules=rules,
        rungs=(testnet_command_for_proposal(proposal, buy),),
        previewed_at=NOW,
        expires_at=expiry,
        run_id=owner.run_id,
        allocation_id=owner.allocation_id,
        configuration_id=proposal.strategy_configuration.configuration_id,
        risk_limits_identity=content_identity(
            "ticket169-grid-risk-limits/v1", owner.effective_profile_id
        ),
    )
    authorization = TestnetPlanAuthorization.authorize(
        preview,
        operator_id="fixture",
        confirmed_at=NOW,
        expires_at=expiry,
    )
    proof = TestnetPlanConsequenceAuthorization.issue(
        authorization,
        command,
        source_execution=trade,
        symbol=owner.symbol,
        rules=rules,
        aggressive_allowed=False,
        issued_at=NOW,
    )
    receipt = store.admit_paired_sell(
        proposal,
        request,
        trade,
        request.safety_evaluation,
        command,
        preview,
        authorization,
        proof,
        campaign_id=owner.campaign_id,
        account_generation_id=owner.generation_id,
        idempotency_key="paired",
        admitted_at=NOW,
    )
    assert receipt.admitted, receipt.reason
    sell = _ack(path, settlement, command.command_id, "124")
    return sell, command, trade


def test_real_partial_sell_after_assessment_requires_repricing_and_fresh_receipt(
    tmp_path, campaign
):
    make, proposal, owner, _, _, settlement, _, _ = campaign
    sell, command, trade = _working_sell(tmp_path / "campaign.sqlite3", campaign)
    sold = Decimal(0)
    total = command.quantity.decimal

    def fill(qty, number, at):
        nonlocal sold
        execution = _execution(
            sell,
            command.exact_order_intent,
            trade_id=number,
            quantity=qty,
            fee_asset="USDT",
            fee="0",
            venue_order_id="124",
        )
        execution = replace(execution, received_time=at, exchange_transaction_time=at)
        assert settlement.settle_execution(execution, recorded_at=at).status == "APPLIED"
        sold += qty

    def evidence(n):
        at = _time(n)
        quote = Decimal(150) - trade.last_quote_quantity.decimal + sold * command.price.decimal
        observation = _account_state(
            owner,
            (
                TestnetAssetBalance(asset="USDT", free=_n(str(quote)), locked=_n("0")),
                TestnetAssetBalance(asset="ETH", free=_n("0"), locked=_n(str(total - sold))),
            ),
        )
        update = decode_testnet_order_response(
            order_row(
                symbol="ETHUSDT",
                orderId=124,
                clientOrderId=sell.client_order_id,
                status="PARTIALLY_FILLED",
                side="SELL",
                updateTime=int(at.value.timestamp() * 1000),
                origQty=str(total),
                executedQty=str(sold),
                cummulativeQuoteQty=str(sold * command.price.decimal),
            ),
            account_scope_id=owner.account_scope_id,
            generation_id=owner.generation_id,
            received_at=at,
        )
        return EpochEvidence(replace(observation, received_time=at), (update,), at, True)

    def decision(n):
        f = _facts(proposal, owner, n)
        qty = exact(str(total - sold), "base_quantity")
        return replace(
            f,
            observation=replace(f.observation, reference_price=exact("2200", "price")),
            inventory_basis=replace(f.inventory_basis, quantity=qty),
            admission_context=replace(
                f.admission_context,
                still_effective_inventory_commitment=qty,
                still_effective_order_count=1,
            ),
            old_orders=(
                replace(f.old_orders[0], state=ManagedOrderState.FILLED),
                OldEpochOrder(
                    sell.managed_order_id,
                    sell.epoch_id,
                    "SELL",
                    ManagedOrderState.OPEN,
                    False,
                    True,
                    False,
                    False,
                ),
            ),
        )

    fill(total - Decimal(".0002"), 8, _time(-1))
    coordinator = make()
    start = coordinator.begin(owner.epoch_id, evidence(0))
    assert start.sell_ids == (sell.managed_order_id,)
    prior = coordinator.reassess(decision(1), evidence(1))
    stale = evidence(2)
    fill(Decimal(".0001"), 9, _time(2))
    with pytest.raises(ValueError, match="execution during"):
        coordinator.activate(prior.evidence_id, evidence(3))
    assert coordinator.journal.requires_reconciliation
    with pytest.raises(ValueError):
        coordinator.reassess(decision(2), stale)
    current = coordinator.reassess(decision(3), evidence(3))
    assert current.execution_count == prior.execution_count + 1
    assert current.plan["evaluation"]["fingerprint"] != prior.plan["evaluation"]["fingerprint"]
    assert current.sell_ids == start.sell_ids
    assert coordinator.activate(current.evidence_id, evidence(4)).phase == "ACTIVE"
    successor = coordinator.successor_proposal(proposal, decision(3), campaign[-1], at=_time(4))
    assert successor.epoch.epoch_id == current.successor_epoch_id
    assert successor.epoch.predecessor_epoch_id == proposal.epoch.epoch_id
    assert {intent.side for intent in successor.decision.intents} == {"BUY"}
    assert successor.run_id == proposal.run_id
    with pytest.raises(ValueError):
        coordinator.successor_proposal(proposal, decision(2), campaign[-1], at=_time(4))
    with pytest.raises(ValueError):
        coordinator.successor_proposal(proposal, decision(3), campaign[-1], at=_time(99))

    # The carried exit may finish after activation. It still belongs to the old
    # epoch, so no new exposure may be created on its original BUY rung.
    from gridlab.runtime.testnet_epoch_finance import validate_transition
    from gridlab.runtime.testnet_report_checkpoint import read_testnet_report_checkpoint

    with coordinator.journal._transaction() as db:
        _, before = coordinator._prior(db)
    fill(total - sold, 10, _time(5))
    allocation = campaign[-1].allocation_projection(
        sell.campaign_id, sell.generation_id, sell.grid_id
    )
    assert allocation.last_batch.retiring_epoch_checkpoint == before["source_checkpoint_id"]
    assert allocation.balance("ETH") == 0
    assert len(allocation.completed_cycles) == 1
    (retired,) = [o for o in allocation.managed_orders if o.state.value == "SUPPRESSED"]
    assert retired.side == "BUY" and retired.grid_plan_epoch_id == owner.epoch_id
    after = read_testnet_report_checkpoint(
        tmp_path / "campaign.sqlite3",
        observation=evidence(6).observation,
        cutoff=_time(6),
        source_revision="fixture",
        source_coverage_complete=True,
    ).to_payload()
    validate_transition(before, after, grid_id=owner.grid_id)
