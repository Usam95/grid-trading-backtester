"""Replay the redacted single-grid Testnet BASE case without a venue."""

from decimal import Decimal
import json
from pathlib import Path

from gridlab.accounting.allocation import Account
from gridlab.persistence.allocation_journal import SQLiteAllocationJournal, _decode_batch


def test_recorded_stopped_lot_replays_and_reopens_without_duplication(tmp_path):
    evidence_path = Path(__file__).parent / "fixtures" / "ticket164_retained_lot_replay.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["schema_version"] == "ticket-164-retained-lot-replay/v1"
    journal_path = tmp_path / "retained-lot.sqlite3"
    scope = evidence["run_id"], evidence["allocation_id"]
    journal = SQLiteAllocationJournal(journal_path, *scope)
    batches = [_decode_batch(payload) for payload in evidence["posting_batches"]]
    for batch in batches:
        allocation = journal.append(batch)

    reopened = SQLiteAllocationJournal(journal_path, *scope)
    assert reopened.projection() == allocation
    recovered = SQLiteAllocationJournal(tmp_path / "recovered.sqlite3", *scope)
    for batch in reopened.replay():
        recovered.append(batch)
    assert recovered.projection() == allocation

    assert allocation.balance("USDT", Account.AVAILABLE) == Decimal("135.095282")
    assert allocation.balance("ETH", Account.INVENTORY) == Decimal("0.0103")
    assert allocation.balance("USDT", Account.RESERVED) == 0
    assert allocation.balance("ETH", Account.RESERVED) == 0
    assert len(allocation.lots) == len(allocation.fills) == len(allocation.pair_obligations) == 1
    lot, = allocation.lots
    fill, = allocation.fills
    obligation, = allocation.pair_obligations
    assert fill.lot_id == lot.lot_id == obligation.lot_id == evidence["terminal"]["lot_id"]
    assert fill.fee_quantity == 0
    assert fill.quote_quantity == obligation.acquisition_quote_quantity == Decimal("14.904718")
    assert obligation.cumulative_sold_base_quantity == 0
    assert not allocation.completed_cycles
    assert allocation.last_invariants.passed
