"""Direct offline fault injection at durable Testnet execution boundaries."""

from __future__ import annotations

import json
import sqlite3
from contextlib import nullcontext
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from gridlab.accounting.allocation import Account
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.testnet_campaign_cancellation import SQLiteTestnetCampaignCancellation
from gridlab.runtime.testnet_campaign_dispatch import (
    DispatchAlreadyAttempted,
    DispatchState,
    SQLiteTestnetDispatchJournal,
)
from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore
from gridlab.runtime.testnet_report_liveness import (
    TestnetBackupError,
    capture_testnet_local_backup,
    verify_testnet_backup_for_restore,
)
from test_testnet_campaign_application import (
    CampaignApplication,
    FixtureVenue,
    _account,
    _account_owner,
    _manifest,
    _quote,
    run_campaign,
)
from test_ticket164_testnet_transport import order_row
from test_ticket168_testnet_shared_admission import NOW, _manifest as _ledger_manifest, _open_store
from test_ticket169_testnet_campaign_dispatch import (
    CAMPAIGN,
    GENERATION,
    _scenario,
)
from test_ticket169_testnet_campaign_settlement import (
    _admitted,
    _execution,
)
from test_ticket169_testnet_paired_admission import _setup as _paired_setup
from gridlab.runtime.testnet import decode_testnet_order_response
from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore

LEDGER_CAMPAIGN = "campaign-v1"
LEDGER_GENERATION = "generation-v1"


class SimulatedProcessLoss(BaseException):
    """Bypass application exception recovery to model abrupt process death."""


def _eth_execution(path):
    _manifest, _admission, settlement, proposals, receipts = _admitted(path)
    command = receipts["eth-a"].command
    owner = settlement.order_owner(command.command_id)
    execution = _execution(
        owner, proposals["eth-a"][1], trade_id=501, quantity=Decimal("0.001"),
        fee_asset="ETH", fee="0.00001",
    )
    return settlement, proposals, receipts, execution


def _one_buy_dispatch(path, **scenario_options):
    admission, settlement, authority, _authorization, _preview, transports, proposals = _scenario(
        path, **scenario_options,
    )
    command = proposals["eth-a"][3]
    transports["eth-a"].command_id = command.command_id
    return admission, settlement, authority, transports, command


def test_01_crash_before_settlement_reopens_without_posting_then_applies_once(tmp_path):
    path = tmp_path / "before-settlement.sqlite3"
    settlement, _proposals, _receipts, execution = _eth_execution(path)
    with pytest.raises(SimulatedProcessLoss):
        raise SimulatedProcessLoss()
    reopened = SQLiteTestnetCampaignSettlementStore(path)
    assert reopened.proven_execution(execution.execution_identity) is None
    applied = reopened.settle_execution(execution, recorded_at=NOW)
    again = SQLiteTestnetCampaignSettlementStore(path).settle_execution(execution, recorded_at=NOW)
    assert applied.status == "APPLIED" and again.status == "DUPLICATE"
    projection = SQLiteTestnetAdmissionStore(path).allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert len(projection.fills) == 1
    assert projection.balance("ETH", Account.INVENTORY) == Decimal("0.00099")


def test_02_crash_during_settlement_rolls_back_execution_and_projection(tmp_path, monkeypatch):
    path = tmp_path / "during-settlement.sqlite3"
    settlement, _proposals, _receipts, execution = _eth_execution(path)
    original = settlement._apply_owned_execution

    def apply_then_crash(connection, evidence, owner, recorded_at):
        original(connection, evidence, owner, recorded_at)
        raise SimulatedProcessLoss()

    monkeypatch.setattr(settlement, "_apply_owned_execution", apply_then_crash)
    with pytest.raises(SimulatedProcessLoss):
        settlement.settle_execution(execution, recorded_at=NOW)
    reopened = SQLiteTestnetCampaignSettlementStore(path)
    assert reopened.proven_execution(execution.execution_identity) is None
    monkeypatch.undo()
    assert reopened.settle_execution(execution, recorded_at=NOW).status == "APPLIED"
    projection = SQLiteTestnetAdmissionStore(path).allocation_projection("campaign-v1", "generation-v1", "eth-a")
    assert len(projection.fills) == 1


def test_03_crash_after_settlement_before_fill_reaction_dedupes_on_restart(tmp_path):
    path = tmp_path / "after-settlement.sqlite3"
    settlement, _proposals, receipts, execution = _eth_execution(path)
    assert settlement.settle_execution(execution, recorded_at=NOW).status == "APPLIED"
    with pytest.raises(SimulatedProcessLoss):
        raise SimulatedProcessLoss("after durable settlement, before fill reaction")
    reopened = SQLiteTestnetCampaignSettlementStore(path)
    assert reopened.settle_execution(execution, recorded_at=NOW).status == "DUPLICATE"
    admission = SQLiteTestnetAdmissionStore(path)
    paired = [item for item in admission.pending_commands() if item.side == "SELL"]
    assert paired == []
    projection = admission.allocation_projection(LEDGER_CAMPAIGN, LEDGER_GENERATION, "eth-a")
    assert len(projection.fills) == 1 and len(projection.pair_obligations) == 1
    assert receipts["eth-a"].command.side == "BUY"


def test_04_crash_before_reaction_evaluation_leaves_owned_obligation_for_restart(tmp_path):
    path = tmp_path / "before-evaluation.sqlite3"
    settlement, _proposals, receipts, execution = _eth_execution(path)
    settlement.settle_execution(execution, recorded_at=NOW)
    with pytest.raises(SimulatedProcessLoss):
        raise SimulatedProcessLoss("decision input not yet evaluated")
    reopened = SQLiteTestnetCampaignSettlementStore(path)
    owner = reopened.order_owner(receipts["eth-a"].command.command_id)
    projection = SQLiteTestnetAdmissionStore(path).allocation_projection(
        LEDGER_CAMPAIGN, LEDGER_GENERATION, "eth-a",
    )
    assert reopened.proven_execution(execution.execution_identity) is not None
    assert owner is not None and projection.fills[0].fill_id == execution.execution_identity
    assert not [item for item in SQLiteTestnetAdmissionStore(path).pending_commands() if item.side == "SELL"]


def test_05_crash_after_reaction_evaluation_before_admission_is_not_an_order(tmp_path):
    path = tmp_path / "paired.sqlite3"
    store, proposal, request, execution, safety, command, preview, authorization, proof, _ = _paired_setup(tmp_path)
    with pytest.raises(SimulatedProcessLoss):
        # _paired_setup calculated the reaction, exact command and proof; stop before its write.
        raise SimulatedProcessLoss("evaluated SELL not yet admitted")
    reopened = type(store)(path)
    assert reopened.admission_decision(CAMPAIGN, "paired:trade-44") is None
    assert reopened.fill_reaction_admission(command.command_id) is None
    assert not [item for item in reopened.pending_commands() if item.side == "SELL"]
    assert len(reopened.order_owners()) == 1
    assert command.side == "SELL" and proof.intent_command_id == command.command_id


def test_06_crash_during_paired_admission_rolls_back_every_side_effect(tmp_path):
    store, proposal, request, execution, safety, command, preview, authorization, proof, _ = _paired_setup(tmp_path)
    path = tmp_path / "paired.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TRIGGER crash_paired_proof BEFORE INSERT ON testnet_admission_follow_on_proofs "
            "BEGIN SELECT RAISE(ABORT, 'cut during paired admission'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="cut during paired admission"):
        store.admit_paired_sell(
            proposal, request, execution, safety, command, preview, authorization, proof,
            campaign_id=CAMPAIGN, account_generation_id=GENERATION,
            idempotency_key="paired:trade-44", admitted_at=NOW,
        )
    reopened = type(store)(path)
    assert reopened.admission_decision(CAMPAIGN, "paired:trade-44") is None
    assert reopened.fill_reaction_admission(command.command_id) is None
    assert len(reopened.pending_commands()) == 1 and len(reopened.order_owners()) == 1


def test_07_crash_after_paired_admission_commit_reopens_one_sell_and_no_duplicate(tmp_path):
    store, proposal, request, execution, safety, command, preview, authorization, proof, _ = _paired_setup(tmp_path)
    path = tmp_path / "paired.sqlite3"
    receipt = store.admit_paired_sell(
        proposal, request, execution, safety, command, preview, authorization, proof,
        campaign_id=CAMPAIGN, account_generation_id=GENERATION,
        idempotency_key="paired:trade-44", admitted_at=NOW,
    )
    with pytest.raises(SimulatedProcessLoss):
        raise SimulatedProcessLoss("commit completed; response to caller lost")
    reopened = type(store)(path)
    replay = reopened.admit_paired_sell(
        proposal, request, execution, safety, command, preview, authorization, proof,
        campaign_id=CAMPAIGN, account_generation_id=GENERATION,
        idempotency_key="paired:trade-44", admitted_at=NOW,
    )
    assert replay == receipt
    assert len(reopened.pending_commands()) == 2
    assert len(reopened.order_owners()) == 2
    assert reopened.fill_reaction_admission(command.command_id).source_execution_identity == execution.execution_identity


def test_08_crash_before_outbox_claim_reopens_pending_without_dispatch_fact(tmp_path):
    path = tmp_path / "before-claim.sqlite3"
    admission, _settlement, authority, transports, command = _one_buy_dispatch(path, transactional_error=True)
    with pytest.raises(ValueError, match="durable gate refusal"):
        authority.dispatch(command.command_id, dispatched_at=NOW)
    reopened = SQLiteTestnetAdmissionStore(path)
    journal = SQLiteTestnetDispatchJournal(path)
    assert reopened.pending_command(command.command_id) is not None
    assert journal.fact(command.command_id) is None
    assert transports["eth-a"].calls == []


@pytest.mark.parametrize("scope", [None, "eth-a", "btc-b"])
def test_stop_committed_after_claim_blocks_only_affected_transport(tmp_path, monkeypatch, scope):
    path = tmp_path / "post-claim-stop.sqlite3"
    admission, _, authority, transports, command = _one_buy_dispatch(path)
    original = authority._before_dispatch

    def stop_after_claim(*args):
        original(*args)
        if authority._journal.fact(command.command_id) is not None:
            admission.request_stop(grid_id=scope, requested_at=NOW)

    monkeypatch.setattr(authority, "_before_dispatch", stop_after_claim)
    result = authority.dispatch(command.command_id, dispatched_at=NOW)
    assert admission.stop_for_grid(scope or "eth-a") is not None
    if scope == "btc-b":
        assert len(transports["eth-a"].calls) == 1
        return
    assert transports["eth-a"].calls == []
    assert result.state is DispatchState.REJECTED
    fact = SQLiteTestnetDispatchJournal(path).fact(command.command_id)
    assert fact.state is DispatchState.REJECTED and fact.venue_order_id is None
    assert fact.reason.startswith("pre_send_guard_refused")
    assert admission.pending_command(command.command_id) is not None
    with pytest.raises(DispatchAlreadyAttempted):
        authority.dispatch(command.command_id, dispatched_at=NOW)
    assert transports["eth-a"].calls == []


def test_09_after_claim_pre_send_refusal_persists_without_transport(tmp_path):
    path = tmp_path / "after-claim.sqlite3"
    _admission, _settlement, authority, transports, command = _one_buy_dispatch(path, late_gate_error=True)
    result = authority.dispatch(command.command_id, dispatched_at=NOW)
    reopened = SQLiteTestnetDispatchJournal(path)
    fact = reopened.fact(command.command_id)
    assert result.state is DispatchState.REJECTED
    assert fact is not None and fact.state is DispatchState.REJECTED
    assert fact.reason.startswith("pre_send_guard_refused")
    assert transports["eth-a"].calls == []


def test_10_process_loss_after_claim_before_network_send_stays_in_flight(tmp_path, monkeypatch):
    path = tmp_path / "claim-before-send.sqlite3"
    _admission, _settlement, authority, transports, command = _one_buy_dispatch(path)
    route = authority._routes["eth-a"]

    def lose_process(*_args, **_kwargs):
        raise SimulatedProcessLoss()

    monkeypatch.setattr(route.adapter, "dispatch", lose_process)
    with pytest.raises(SimulatedProcessLoss):
        authority.dispatch(command.command_id, dispatched_at=NOW)
    reopened = SQLiteTestnetDispatchJournal(path)
    fact = reopened.fact(command.command_id)
    with sqlite3.connect(path) as connection:
        outbox = connection.execute(
            "SELECT status FROM testnet_admission_outbox WHERE command_id=?", (command.command_id,),
        ).fetchone()[0]
    assert fact.state is DispatchState.IN_FLIGHT and outbox == "DISPATCHED"
    assert transports["eth-a"].calls == []
    with pytest.raises(DispatchAlreadyAttempted):
        authority.dispatch(command.command_id, dispatched_at=NOW)


def test_11_transmit_then_response_loss_is_ambiguous_and_not_retried(tmp_path):
    path = tmp_path / "response-lost.sqlite3"
    _admission, _settlement, authority, transports, command = _one_buy_dispatch(path, ambiguous=True)
    result = authority.dispatch(command.command_id, dispatched_at=NOW)
    reopened = SQLiteTestnetDispatchJournal(path)
    fact = reopened.fact(command.command_id)
    assert result.state is DispatchState.AMBIGUOUS
    assert fact is not None and fact.state is DispatchState.AMBIGUOUS
    assert len(transports["eth-a"].calls) == 1
    with pytest.raises(DispatchAlreadyAttempted):
        authority.dispatch(command.command_id, dispatched_at=NOW)
    assert len(transports["eth-a"].calls) == 1


def test_12_crash_after_venue_ack_before_fact_persistence_keeps_claim(tmp_path, monkeypatch):
    path = tmp_path / "ack-before-persist.sqlite3"
    _admission, settlement, authority, transports, command = _one_buy_dispatch(path)

    def lose_ack_persistence(*_args, **_kwargs):
        raise SimulatedProcessLoss()

    monkeypatch.setattr(SQLiteTestnetDispatchJournal, "complete", lose_ack_persistence)
    with pytest.raises(SimulatedProcessLoss):
        authority.dispatch(command.command_id, dispatched_at=NOW)
    reopened = SQLiteTestnetDispatchJournal(path)
    fact = reopened.fact(command.command_id)
    assert fact is not None and fact.state is DispatchState.IN_FLIGHT
    assert len(transports["eth-a"].calls) == 1
    assert settlement.bindings == [(command.command_id, "8021")]
    with pytest.raises(DispatchAlreadyAttempted):
        authority.dispatch(command.command_id, dispatched_at=NOW)


def _cancel_setup(path):
    admission, _fake_settlement, _authority, _authorization, _preview, _transports, proposals = _scenario(path)
    settlement = SQLiteTestnetCampaignSettlementStore(path)
    command = proposals["eth-a"][3]
    owner = settlement.bind_venue_order(command.command_id, "123", bound_at=NOW)
    admission.request_stop(grid_id=owner.grid_id, requested_at=NOW)
    cancellation = SQLiteTestnetCampaignCancellation(path, admission, settlement)
    route = SimpleNamespace(
        grid_id=owner.grid_id, symbol=owner.symbol, run_id=owner.run_id,
        allocation_id=owner.allocation_id, effective_profile_id=owner.effective_profile_id,
        generation=SimpleNamespace(generation_id=owner.generation_id),
    )
    return admission, settlement, cancellation, owner, route


def test_13_crash_during_cancellation_after_durable_claim_keeps_reservation(tmp_path):
    path = tmp_path / "cancel-in-flight.sqlite3"
    admission, settlement, cancellation, owner, route = _cancel_setup(path)

    class LostCancelTransport:
        def dispatch(self, *_args, **_kwargs):
            raise SimulatedProcessLoss()

    route.adapter = LostCancelTransport()
    with pytest.raises(SimulatedProcessLoss):
        cancellation.dispatch_stopped_orders((route,), at=NOW)
    with sqlite3.connect(path) as connection:
        state = connection.execute(
            "SELECT state FROM testnet_campaign_cancellations WHERE placement_command_id=?",
            (owner.command_id,),
        ).fetchone()[0]
        projection = settlement._allocation_projection(connection, owner.allocation_id)
    assert state == "IN_FLIGHT"
    assert projection.balance("USDT", Account.RESERVED) > 0


def test_14_crash_during_terminal_reconciliation_rolls_back_then_releases_once(tmp_path, monkeypatch):
    path = tmp_path / "terminal-reconcile.sqlite3"
    admission, settlement, cancellation, owner, _route = _cancel_setup(path)
    cancel_intent = cancellation._queue_and_claim(owner, NOW)
    assert cancel_intent is not None
    with sqlite3.connect(path) as connection:
        connection.execute(
            "UPDATE testnet_campaign_cancellations SET state='ACKNOWLEDGED' WHERE placement_command_id=?",
            (owner.command_id,),
        )
    quantity = next(
        order for order in admission.allocation_projection(
            owner.campaign_id, owner.generation_id, owner.grid_id,
        ).managed_orders if order.order_id == owner.managed_order_id
    ).requested_base_quantity
    update = decode_testnet_order_response(
        order_row(
            symbol=owner.symbol, orderId=123, clientOrderId=owner.client_order_id,
            status="CANCELED", origQty=format(quantity, "f"),
            executedQty="0", cummulativeQuoteQty="0",
            updateTime=int(NOW.value.timestamp() * 1000),
        ),
        account_scope_id=owner.account_scope_id, generation_id=owner.generation_id, received_at=NOW,
    )
    append = settlement._append_batch

    def append_then_crash(connection, batch, projection):
        append(connection, batch, projection)
        raise SimulatedProcessLoss()

    monkeypatch.setattr(settlement, "_append_batch", append_then_crash)
    with pytest.raises(SimulatedProcessLoss):
        settlement.reconcile_terminal_order(
            owner.command_id, update, trade_history_complete=True, recorded_at=NOW,
        )
    reopened = SQLiteTestnetCampaignSettlementStore(path)
    projection = SQLiteTestnetAdmissionStore(path).allocation_projection(
        owner.campaign_id, owner.generation_id, owner.grid_id,
    )
    assert projection.balance("USDT", Account.RESERVED) > 0
    monkeypatch.undo()
    assert reopened.reconcile_terminal_order(
        owner.command_id, update, trade_history_complete=True, recorded_at=NOW,
    ).status == "RECONCILED"
    final = SQLiteTestnetAdmissionStore(path).allocation_projection(
        owner.campaign_id, owner.generation_id, owner.grid_id,
    )
    assert final.balance("USDT", Account.RESERVED) == 0
    assert reopened.reconcile_terminal_order(
        owner.command_id, update, trade_history_complete=True, recorded_at=NOW,
    ).status == "ALREADY_RECONCILED"


def test_mixed_base_fee_partial_fill_preserves_exact_inventory_and_restart_identity(tmp_path):
    path = tmp_path / "mixed-fee.sqlite3"
    _manifest, admission, settlement, proposals, receipts = _admitted(path)
    command = receipts["eth-a"].command
    owner = settlement.order_owner(command.command_id)
    intent = proposals["eth-a"][1]
    partial = _execution(
        owner, intent, trade_id=802, quantity=Decimal("0.001"),
        fee_asset="ETH", fee="0.00001",
    )
    quote_fee = replace(
        partial, trade_id=803, last_base_quantity=partial.last_base_quantity,
        last_quote_quantity=partial.last_quote_quantity,
        commission_asset="USDT",
        commission_quantity=ExactDecimal.parse("0.01", kind="native_asset_quantity"),
    )
    before = admission.allocation_projection(LEDGER_CAMPAIGN, LEDGER_GENERATION, "eth-a")
    initial_reserved = before.balance("USDT", Account.RESERVED)
    owned_buckets = (Account.AVAILABLE, Account.INVENTORY, Account.RESERVED, Account.RETAINED)
    initial_eth_total = sum((before.balance("ETH", account) for account in owned_buckets), Decimal(0))
    initial_usdt_total = sum((before.balance("USDT", account) for account in owned_buckets), Decimal(0))
    assert settlement.settle_execution(partial, recorded_at=NOW).status == "APPLIED"
    assert settlement.settle_execution(quote_fee, recorded_at=NOW).status == "APPLIED"
    reopened = SQLiteTestnetCampaignSettlementStore(path)
    projection = SQLiteTestnetAdmissionStore(path).allocation_projection(
        LEDGER_CAMPAIGN, LEDGER_GENERATION, "eth-a",
    )
    assert len(projection.fills) == 2
    assert projection.balance("ETH", Account.INVENTORY) == Decimal("0.00199")
    assert projection.balance("USDT", Account.RESERVED) == (
        initial_reserved - partial.last_quote_quantity.decimal - quote_fee.last_quote_quantity.decimal
    )
    assert sum((projection.balance("ETH", account) for account in owned_buckets), Decimal(0)) - initial_eth_total == Decimal("0.00199")
    assert sum((projection.balance("USDT", account) for account in owned_buckets), Decimal(0)) - initial_usdt_total == (
        -partial.last_quote_quantity.decimal - quote_fee.last_quote_quantity.decimal
        - quote_fee.commission_quantity.decimal
    )
    assert reopened.proven_execution(partial.execution_identity) is not None
    assert reopened.proven_execution(quote_fee.execution_identity) is not None


def test_backup_identity_integrity_and_corruption_fail_closed(tmp_path):
    source = tmp_path / "backup-source.sqlite3"
    manifest, _ = _open_store(source, _ledger_manifest())
    bundle = capture_testnet_local_backup(
        source, tmp_path / "backup", captured_at=NOW, max_bytes=8 * 1024 * 1024,
        pages_per_step=1, compression="gzip",
    )
    restored = verify_testnet_backup_for_restore(
        bundle.manifest_path, expected_account_scope_id=bundle.account_scope_id,
        expected_campaign_id=bundle.campaign_id, expected_generation_id=bundle.generation_id,
        expected_manifest_id=manifest.manifest_id, restore_to=tmp_path / "restored.sqlite3",
    )
    assert restored.allocation_positions == bundle.allocation_positions
    with sqlite3.connect(tmp_path / "restored.sqlite3") as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    with pytest.raises(TestnetBackupError, match="another account scope"):
        verify_testnet_backup_for_restore(
            bundle.manifest_path, expected_account_scope_id="wrong-scope",
            expected_campaign_id=bundle.campaign_id, expected_generation_id=bundle.generation_id,
            expected_manifest_id=manifest.manifest_id,
        )
    with bundle.artifact_path.open("ab") as artifact:
        artifact.write(b"tamper")
    with pytest.raises(TestnetBackupError, match="checksum or length"):
        verify_testnet_backup_for_restore(
            bundle.manifest_path, expected_account_scope_id=bundle.account_scope_id,
            expected_campaign_id=bundle.campaign_id, expected_generation_id=bundle.generation_id,
            expected_manifest_id=manifest.manifest_id,
        )


def test_account_identity_and_control_artifacts_exclude_fixture_credentials(tmp_path):
    template = _manifest(shared_cap="40")
    manifest = replace(template, grids=tuple(
        replace(grid, level_count_including_bounds=2,
                principal_quote=_quote("15"), fee_reserve_quote=_quote("5"))
        for grid in template.grids
    ))
    directory = tmp_path / "redaction"
    venue = FixtureVenue(manifest, directory)
    assert run_campaign(
        stage="stage-a", manifest=manifest, campaign_id="redaction-check", directory=directory,
        seconds=2, source_revision="1" * 40, io=venue, power_guard=nullcontext(),
        lock_root=tmp_path / "authority",
        application_factory=lambda *args: CampaignApplication(
            *args, monotonic=lambda: venue.seconds, sleep=venue.sleep,
        ),
    )
    status_text = (directory / "status.json").read_text(encoding="utf-8")
    events_text = (directory / "events.jsonl").read_text(encoding="utf-8")
    for secret in ("fixture-key", "fixture-secret"):
        assert secret not in status_text and secret not in events_text
    status = json.loads(status_text)
    assert status["order_authority"] is False and status["state"] == "STOPPED"
    assert _account_owner(_account(uid=72)) != _account_owner(_account(uid=73))
