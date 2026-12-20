"""Exercise real Testnet admission and settlement tables without network access."""

import sqlite3

import pytest

from gridlab.runtime.testnet_campaign_settlement import SQLiteTestnetCampaignSettlementStore
from gridlab.runtime.testnet_epoch_journal import SQLiteEpochJournal
from test_ticket168_testnet_shared_admission import NOW, _open_store


@pytest.fixture
def account(tmp_path):
    path = tmp_path / "campaign.sqlite"
    _, store = _open_store(path)
    SQLiteTestnetCampaignSettlementStore(path)
    binding = store.account_store.load_grid_run("campaign-v1", "generation-v1", "eth-a")
    scope = dict(campaign_id="campaign-v1", grid_id="eth-a", run_id=binding.run_id)
    return path, store, scope


def begin(journal, source="a", successor="b"):
    return journal.begin(
        source, successor, buy_ids=["buy"], sell_ids=["paired"], plan={"price": "120.01"}
    )


def reconcile(journal, source="a", evidence="receipt"):
    return journal.reconcile(
        source,
        cancelled_ids=["buy"],
        preserved_sell_ids=["paired"],
        evidence_id=evidence,
        consistent=True,
    )


@pytest.mark.parametrize("phase", ["CANCELLING", "RECONCILED", "ACTIVE"])
def test_restart_requires_fresh_evidence_at_every_cut(account, phase):
    path, _, scope = account
    journal = SQLiteEpochJournal(path, **scope)
    current = begin(journal)
    assert begin(journal) == current
    if phase != "CANCELLING":
        current = reconcile(journal)
        assert current == reconcile(journal)
    if phase == "ACTIVE":
        current = journal.activate("a", evidence_id="receipt")
    restored = SQLiteEpochJournal(path, **scope)
    assert restored.latest() == current and restored.requires_reconciliation
    with pytest.raises(ValueError, match="restart"):
        restored.activate("a", evidence_id="receipt")
    with pytest.raises(ValueError):
        restored.recover("a", evidence_id="bad", consistent=False)
    assert restored.recover("a", evidence_id="fresh", consistent=True) == current
    assert not restored.requires_reconciliation
    with pytest.raises(ValueError, match="reused"):
        SQLiteEpochJournal(path, **scope).recover("a", evidence_id="fresh", consistent=True)
    reconcile(restored)
    active = restored.activate("a", evidence_id="receipt")
    assert active.phase == "ACTIVE" and restored.activate("a", evidence_id="receipt") == active
    with pytest.raises(ValueError, match="reuse"):
        begin(restored, "b", "a")
    begin(restored, "b", "c")
    reconcile(restored, "b", "second")
    assert restored.activate("b", evidence_id="second").successor_epoch_id == "c"


@pytest.mark.parametrize("grid", [None, "eth-a"])
def test_no_successor_on_stop_or_conflicting_order_evidence(account, grid):
    path, store, scope = account
    with pytest.raises(ValueError, match="mismatch"):
        SQLiteEpochJournal(path, **(scope | {"grid_id": "btc-b"}))
    journal = SQLiteEpochJournal(path, **scope)
    begin(journal)
    with pytest.raises(ValueError, match="conflicting"):
        begin(journal, successor="other")
    with pytest.raises(ValueError):
        journal.activate("a", evidence_id="receipt")
    for buys, sells in (([], ["paired"]), (["buy"], [])):
        with pytest.raises(ValueError, match="order reconciliation"):
            journal.reconcile(
                "a",
                cancelled_ids=buys,
                preserved_sell_ids=sells,
                evidence_id="receipt",
                consistent=True,
            )
    reconcile(journal)
    store.request_stop(grid_id=grid, requested_at=NOW)
    with pytest.raises(ValueError, match="STOP"):
        journal.activate("a", evidence_id="receipt")
    assert journal.latest().phase == "RECONCILED"


@pytest.mark.parametrize("after_reconciliation", [False, True])
def test_execution_during_cancellation_invalidates_plan(account, after_reconciliation):
    path, _, scope = account
    journal = SQLiteEpochJournal(path, **scope)
    current = begin(journal)
    if after_reconciliation:
        current = reconcile(journal)
    # Inject a new applied execution at the journal boundary, even if the
    # caller subsequently claims a fully confirmed cancellation.
    db = sqlite3.connect(path)
    with db:
        db.execute("""
            INSERT INTO testnet_campaign_executions
            (execution_identity,economic_facts_identity,execution_json,status,allocation_id,recorded_at)
            SELECT 'partial','facts','{}','APPLIED',allocation_id,'now'
            FROM testnet_admission_allocations WHERE grid_id='eth-a'
        """)
    db.close()
    assert journal.requires_reconciliation
    with pytest.raises(ValueError, match="execution during"):
        if after_reconciliation:
            journal.activate("a", evidence_id="receipt")
        else:
            reconcile(journal)
    assert journal.latest() == current
    with pytest.raises(ValueError, match="execution during"):
        SQLiteEpochJournal(path, **scope).recover("a", evidence_id="fresh", consistent=True)
