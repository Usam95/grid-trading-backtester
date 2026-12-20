from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import sqlite3

import pytest

from gridlab.accounting.allocation import (
    Account,
    ManagedOrderState,
    apply_posting_batch,
    cumulative_grid_fill_batch,
)
from gridlab.canonical.adaptation import AdaptationState
from gridlab.canonical._identity import content_identity
from gridlab.canonical.epoch_transition import EpochTransitionEvaluation, TransitionPermissions, TransitionPhase
from gridlab.canonical.events import DomainTime, EventSource
from gridlab.canonical.initial_epoch import BootstrapEvidence
from gridlab.canonical.operator_controls import InventoryBasis
from gridlab.canonical.order_decisions import (
    DecisionCause,
    DecisionKind,
    OrderDecisionInput,
    decide_fill_reaction,
)
from gridlab.canonical.safety import AllowedCommandClass
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.contracts import (
    TestnetExecution,
    testnet_managed_order_id_for_exact_intent as managed_order_id_for_exact_intent,
)
from gridlab.runtime.testnet import (
    TestnetPlanAuthorization,
    TestnetPlanConsequenceAuthorization,
    preview_plan,
)
from gridlab.runtime.testnet_account_store import SQLiteTestnetAccountStore
from gridlab.runtime.testnet_shared_admission import (
    SQLiteTestnetAdmissionStore,
    testnet_command_for_fill_reaction as command_for_fill_reaction,
    testnet_command_for_proposal as command_for_proposal,
)
from gridlab.runtime.testnet_symbol_decisions import build_testnet_grid_proposal
from test_ticket167_testnet_symbol_decisions import (
    _allocation,
    _policy,
    _rules,
    _safety,
    _window,
)
from test_ticket168_testnet_shared_admission import NOW, _manifest


GENERATION = "sha256:" + "a" * 64
CAMPAIGN = "ticket169-campaign"


def _native(value, kind: str = "native_asset_quantity") -> ExactDecimal:
    return ExactDecimal.parse(format(value, "f"), kind=kind)


def _setup(tmp_path):
    manifest = _manifest()
    path = tmp_path / "paired.sqlite3"
    account_store = SQLiteTestnetAccountStore(path)
    account_store.pin_campaign(CAMPAIGN, GENERATION, manifest)
    store = SQLiteTestnetAdmissionStore(path)
    store.initialize_campaign(CAMPAIGN, GENERATION, initialized_at=NOW)
    profiles = {}
    for profile in manifest.grids:
        binding = account_store.load_grid_run(CAMPAIGN, GENERATION, profile.grid_id)
        profiles[profile.grid_id] = (
            build_testnet_grid_proposal(
                profile=profile,
                policy=_policy(),
                candles=_window(profile.symbol, f"stream-{profile.symbol}", NOW, 100),
                venue_rules=_rules(profile.symbol, NOW),
                bootstrap_evidence=BootstrapEvidence(
                    schema_version="bootstrap-evidence/v1",
                    complete=True,
                    net_base_confirmed=ExactDecimal.parse("0", kind="base_quantity"),
                    evidence_id=f"bootstrap-{profile.grid_id}",
                ),
                allocation=replace(
                    _allocation(profile, binding.run_id),
                    allocation_id=binding.canonical_allocation_id,
                ),
                safety=_safety(AdaptationState.RANGE_NORMAL, NOW),
                run_id=binding.run_id,
                allocation_id=binding.canonical_allocation_id,
                decision_time=NOW,
            ),
            binding,
        )
    proposal, binding = profiles["eth-a"]
    buy = next(intent for intent in proposal.decision.intents if intent.side == "BUY")
    admitted = store.admit(
        proposal, buy, campaign_id=CAMPAIGN, account_generation_id=GENERATION,
        idempotency_key="buy:eth-a", admitted_at=NOW,
    )
    allocation = store.allocation_projection(CAMPAIGN, GENERATION, "eth-a")
    origin = next(order for order in allocation.managed_orders if order.order_id == admitted.command.managed_order_id)
    reservation = next(item for item in allocation.reservations if item.order_id == origin.order_id)
    execution_id = content_identity(
        "binance-testnet-trade/v1",
        {"environment": "testnet", "account_scope_id": binding.account_scope_id,
         "generation_id": GENERATION, "symbol": proposal.symbol, "trade_id": 44},
    )
    base_fee = _native(ExactDecimal.parse("0.00001", kind="native_asset_quantity").decimal)
    execution = TestnetExecution(
        schema_version="testnet-execution/v1", environment="testnet",
        account_scope_id=binding.account_scope_id, generation_id=GENERATION,
        symbol=proposal.symbol, client_order_id=admitted.client_order_id,
        venue_order_id="venue-buy-44", managed_order_id=origin.order_id,
        trade_id=44, side="BUY", last_base_quantity=_native(origin.requested_base_quantity),
        last_quote_quantity=_native(buy.price.decimal * origin.requested_base_quantity),
        last_price=buy.price, commission_quantity=base_fee,
        commission_asset=proposal.strategy_configuration.base_asset,
        exchange_transaction_time=NOW, received_time=NOW,
        source_channel="offline-fixture", source_event_identity=execution_id,
        source_payload_sha256="sha256:" + "b" * 64,
    )
    fill = cumulative_grid_fill_batch(
        run_id=binding.run_id, allocation_id=binding.canonical_allocation_id,
        grid_plan_epoch_id=proposal.epoch.epoch_id, source_event_id=execution_id,
        event_time=NOW, processing_position=allocation.processing_position + 1,
        side="BUY", base_asset=proposal.strategy_configuration.base_asset,
        quote_asset="USDT", base_quantity=_native(origin.requested_base_quantity),
        quote_quantity=_native(buy.price.decimal * origin.requested_base_quantity),
        fee_asset=proposal.strategy_configuration.base_asset, fee_quantity=base_fee,
        order_id=origin.order_id, fill_id=execution_id, lot_id=origin.lot_id,
        origin_epoch_id=proposal.epoch.epoch_id, order_state=ManagedOrderState.FILLED,
        reservation_obligation_id=reservation.obligation_id,
        reservation_quantity=_native(reservation.quantity), reservation_terminal=True,
    )
    settled = apply_posting_batch(allocation, fill)
    with store._connect() as connection:
        store._append_batch(connection, fill, settled)
    safety = replace(
        _safety(proposal.epoch.decision.state, NOW),
        allowed_command_classes=(
            AllowedCommandClass.EXPOSURE_INCREASING,
            AllowedCommandClass.INVENTORY_REDUCING,
            AllowedCommandClass.PLACEMENT,
        ),
    )
    transition = EpochTransitionEvaluation(
        schema_version="epoch-transition-evaluation/v1", decision_time=NOW,
        active_epoch_id=proposal.epoch.epoch_id, proposed_epoch_id=None,
        current_phase=TransitionPhase.ACTIVE, posture=safety.posture,
        decision=proposal.epoch.decision, gates=(), progress=(),
        permissions=TransitionPermissions(True, True, True, True, True),
        inventory_basis=InventoryBasis(
            basis_id=content_identity("ticket169-inventory-basis/v1", settled.fingerprint),
            source="canonical-testnet-allocation", base_asset=proposal.strategy_configuration.base_asset,
            quantity=ExactDecimal.parse(format(sum(
                settled.balance(proposal.strategy_configuration.base_asset, account)
                for account in (Account.AVAILABLE, Account.INVENTORY, Account.RESERVED, Account.RETAINED)
            ), "f"), kind="base_quantity"), authoritative=True, reconciled_at=NOW,
        ),
        old_orders=(), late_fill_postings=(), refusal_reason=None, crash_safe=True,
        replacement_activation=None, proposed_epoch=None, restart_boundaries=(),
    )
    request = OrderDecisionInput(
        schema_version="order-decision-input/v2", run_id=binding.run_id,
        allocation_id=binding.canonical_allocation_id, epoch=proposal.epoch,
        allocation=settled,
        cause=DecisionCause(
            schema_version="decision-cause/v1", kind=DecisionKind.FILL,
            event_id=execution.execution_identity, source_system="binance-testnet-private",
            source_stream=execution.source_channel, source_sequence=execution.trade_id,
            generation_id=GENERATION, fill_id=execution.execution_identity,
        ),
        fee_policy_id=buy.fee_policy_id, initial_roles=("BUY",),
        transition_evaluation=transition, safety_evaluation=safety,
    )
    decision = decide_fill_reaction(request)
    assert decision.refusal_reason is None and len(decision.intents) == 1
    exact = decision.intents[0]
    command = command_for_fill_reaction(
        exact,
        decision_id=decision.decision_id,
        source_execution_identity=execution.execution_identity,
    )
    risk_identity = content_identity("ticket169-grid-risk-limits/v1", binding.profile.effective_profile_id)
    initial_command = command_for_proposal(proposal, buy)
    preview = preview_plan(
        epoch_id=proposal.epoch.epoch_id, symbol=proposal.symbol, generation_id=GENERATION,
        rules=proposal.epoch.venue_rules, rungs=(initial_command,), previewed_at=NOW,
        expires_at=DomainTime(NOW.value + timedelta(minutes=5)), run_id=binding.run_id,
        allocation_id=binding.canonical_allocation_id,
        configuration_id=proposal.strategy_configuration.configuration_id,
        risk_limits_identity=risk_identity,
    )
    authorization = TestnetPlanAuthorization.authorize(
        preview, operator_id="offline-fixture-operator", confirmed_at=NOW,
        expires_at=DomainTime(NOW.value + timedelta(minutes=5)),
    )
    proof = TestnetPlanConsequenceAuthorization.issue(
        authorization, command, source_execution=execution, symbol=proposal.symbol,
        rules=proposal.epoch.venue_rules, aggressive_allowed=False, issued_at=NOW,
    )
    return store, proposal, request, execution, safety, command, preview, authorization, proof, settled


def test_paired_sell_is_owner_bound_and_uses_existing_virtual_reservation(tmp_path):
    store, proposal, request, execution, safety, command, preview, authorization, proof, settled = _setup(tmp_path)
    obligation = next(
        entry for entry in settled.pair_obligations
        if entry.obligation_id == command.exact_order_intent.paired_obligation_id
    )
    virtual_order = next(order for order in settled.managed_orders if order.order_id == obligation.paired_order_id)
    assert virtual_order.state is ManagedOrderState.ACTIVE
    assert all(owner.managed_order_id != virtual_order.order_id for owner in store.order_owners())
    before = store.allocation_projection(CAMPAIGN, GENERATION, "eth-a")
    receipt = store.admit_paired_sell(
        proposal, request, execution, safety, command, preview, authorization, proof,
        campaign_id=CAMPAIGN, account_generation_id=GENERATION,
        idempotency_key="paired:trade-44", admitted_at=NOW,
    )

    assert receipt.admitted and receipt.command == command
    assert command.side == "SELL" and command.exact_order_intent.paired_obligation_id
    assert command.quantity.decimal == execution.last_base_quantity.decimal - execution.commission_quantity.decimal
    assert store.allocation_projection(CAMPAIGN, GENERATION, "eth-a") == before
    assert len(store.pending_commands()) == 2
    owners = store.order_owners()
    owner = next(item for item in owners if item.command_id == command.command_id)
    assert owner.managed_order_id == managed_order_id_for_exact_intent(command.exact_order_intent)
    assert owner.client_order_id == receipt.client_order_id
    assert store.fill_reaction_admission(command.command_id).source_execution_identity == execution.execution_identity
    assert store.paired_consequence_authorization(command.command_id) == proof
    assert store.paired_plan_evidence(command.command_id) == (
        receipt.fill_reaction_admission, proof, preview, authorization
    )
    assert store.admit_paired_sell(
        proposal, request, execution, safety, command, preview, authorization, proof,
        campaign_id=CAMPAIGN, account_generation_id=GENERATION,
        idempotency_key="paired:trade-44", admitted_at=NOW,
    ) == receipt
    duplicate = store.admit_paired_sell(
        proposal, request, execution, safety, command, preview, authorization, proof,
        campaign_id=CAMPAIGN, account_generation_id=GENERATION,
        idempotency_key="paired:trade-44:second-key", admitted_at=NOW,
    )
    assert duplicate.admitted is False
    assert duplicate.reason == "paired_order_already_admitted"
    assert len(store.pending_commands()) == 2
    assert len(store.order_owners()) == 2
    reopened = SQLiteTestnetAdmissionStore(tmp_path / "paired.sqlite3")
    assert reopened.admission_decision(CAMPAIGN, "paired:trade-44") == receipt
    assert reopened.paired_plan_evidence(command.command_id) == (
        receipt.fill_reaction_admission, proof, preview, authorization
    )


def test_fill_reaction_records_immutable_identical_fresh_exchange_rules(tmp_path):
    store, proposal, request, execution, safety, command, preview, authorization, proof, _ = _setup(tmp_path)
    pinned = proposal.epoch.venue_rules
    refreshed = replace(
        pinned,
        source=EventSource("binance-testnet", f"campaign-exchangeInfo:{proposal.symbol}"),
    )
    receipt = store.admit_fill_reaction(
        proposal, request, execution, safety, command, preview, authorization, proof,
        campaign_id=CAMPAIGN, account_generation_id=GENERATION,
        idempotency_key="paired:refreshed-rules", admitted_at=NOW,
        refreshed_venue_rules=refreshed,
    )

    assert receipt.admitted
    assert preview.venue_rules_id == pinned.evidence_id
    assert receipt.fill_reaction_admission.preview_digest == preview.preview_digest
    with sqlite3.connect(tmp_path / "paired.sqlite3") as connection:
        row = connection.execute(
            "SELECT pinned_rules_id, refreshed_rules_id, evidence_json, recorded_at "
            "FROM testnet_admission_venue_rule_refreshes WHERE command_id = ?",
            (command.command_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == pinned.evidence_id
    assert row[1] == refreshed.evidence_id
    assert '"system":"binance-testnet"' in row[2]
    assert row[3] == NOW.identity_payload()


def test_refreshed_exchange_rules_reject_filter_changes_staleness_and_untrusted_source(tmp_path):
    store, proposal, *_ = _setup(tmp_path)
    pinned = proposal.epoch.venue_rules
    at = DomainTime(NOW.value + timedelta(minutes=16))
    valid_source = EventSource("binance-testnet", f"exchangeInfo:{proposal.symbol}")
    with pytest.raises(ValueError, match="differ from the pinned"):
        store._validate_refreshed_venue_rules(
            pinned,
            replace(pinned, source=valid_source, tick_size=ExactDecimal.parse("0.02", kind="price_increment")),
            symbol=proposal.symbol, admitted_at=at,
        )
    with pytest.raises(ValueError, match="stale at admission"):
        store._validate_refreshed_venue_rules(
            pinned,
            replace(pinned, source=valid_source), symbol=proposal.symbol, admitted_at=at,
        )
    with pytest.raises(ValueError, match="provenance"):
        store._validate_refreshed_venue_rules(
            pinned,
            replace(pinned, source=EventSource("offline-fixture", "rules")),
            symbol=proposal.symbol, admitted_at=NOW,
        )


def test_paired_sell_refuses_an_execution_without_matching_durable_buy_fill(tmp_path):
    store, proposal, request, execution, safety, command, preview, authorization, proof, _ = _setup(tmp_path)
    unrelated = replace(execution, trade_id=execution.trade_id + 1)
    unrelated_request = replace(
        request,
        cause=replace(
            request.cause,
            event_id=unrelated.execution_identity,
            fill_id=unrelated.execution_identity,
        ),
    )
    with pytest.raises(ValueError, match="settled BUY fill"):
        store.admit_paired_sell(
            proposal, unrelated_request, unrelated, safety, command, preview, authorization, proof,
            campaign_id=CAMPAIGN, account_generation_id=GENERATION,
            idempotency_key="paired:unrelated", admitted_at=NOW,
        )
    assert len(store.pending_commands()) == 1
    assert len(store.order_owners()) == 1
    assert store.admission_decision(CAMPAIGN, "paired:unrelated") is None


def test_paired_sell_requires_explicit_consequence_authorization(tmp_path):
    store, proposal, request, execution, safety, command, preview, authorization, _, _ = _setup(tmp_path)
    with pytest.raises(TypeError, match="exact operator and consequence proof"):
        store.admit_paired_sell(
            proposal, request, execution, safety, command, preview, authorization, None,
            campaign_id=CAMPAIGN, account_generation_id=GENERATION,
            idempotency_key="paired:forged", admitted_at=NOW,
        )
    assert len(store.pending_commands()) == 1


def test_paired_sell_consequence_proof_must_bind_the_source_execution(tmp_path):
    store, proposal, request, execution, safety, command, preview, authorization, _, _ = _setup(tmp_path)
    other_execution = replace(execution, trade_id=execution.trade_id + 1)
    other_proof = TestnetPlanConsequenceAuthorization.issue(
        authorization, command, source_execution=other_execution, symbol=proposal.symbol,
        rules=proposal.epoch.venue_rules, aggressive_allowed=False, issued_at=NOW,
    )
    with pytest.raises(ValueError, match="proof does not bind the settled BUY source"):
        store.admit_paired_sell(
            proposal, request, execution, safety, command, preview, authorization, other_proof,
            campaign_id=CAMPAIGN, account_generation_id=GENERATION,
            idempotency_key="paired:wrong-proof-source", admitted_at=NOW,
        )
    assert len(store.pending_commands()) == 1
    assert len(store.order_owners()) == 1


def test_paired_owner_outbox_and_proofs_rollback_together(tmp_path):
    store, proposal, request, execution, safety, command, preview, authorization, proof, _ = _setup(tmp_path)
    with sqlite3.connect(tmp_path / "paired.sqlite3") as connection:
        connection.execute(
            "CREATE TRIGGER reject_paired_proof BEFORE INSERT ON testnet_admission_follow_on_proofs "
            "BEGIN SELECT RAISE(ABORT, 'injected paired proof failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected paired proof failure"):
        store.admit_paired_sell(
            proposal, request, execution, safety, command, preview, authorization, proof,
            campaign_id=CAMPAIGN, account_generation_id=GENERATION,
            idempotency_key="paired:rollback", admitted_at=NOW,
        )
    assert store.pending_commands() == (store.admission_decision(CAMPAIGN, "buy:eth-a").command,)
    assert len(store.order_owners()) == 1
    assert store.admission_decision(CAMPAIGN, "paired:rollback") is None
    assert store.fill_reaction_admission(command.command_id) is None
