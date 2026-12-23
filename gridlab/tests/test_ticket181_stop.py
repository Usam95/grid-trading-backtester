from datetime import timedelta
import pytest
from gridlab.canonical.events import DomainTime
from gridlab.runtime.isolated import RuntimePhase
from test_ticket108_process_next_canonical_orders import AT, _boot_runtime_with_accepted_initial_buy


def test_frozen_stop_cancels_simulator_and_releases_exactly_once(tmp_path):
    runtime = _boot_runtime_with_accepted_initial_buy(tmp_path).runtime
    now = DomainTime(AT.value + timedelta(seconds=2))
    with pytest.raises(ValueError, match="frozen"):
        runtime.settle_frozen_paper_stop(stopped_at=now)
    runtime.recover(recovered_at=now)
    before = runtime.allocation_projection()
    assert any(c.venue_order_state.value == "OPEN" for c in runtime.command_states())
    changed = runtime.settle_frozen_paper_stop(stopped_at=now)
    assert changed
    after = runtime.allocation_projection()
    assert after.processing_position > before.processing_position
    assert after.balance("EUR") == before.balance("EUR")
    assert after.last_invariants.passed
    assert all(c.venue_order_state.value == "CANCELLED" for c in runtime.command_states())
    assert runtime.recover(recovered_at=now).runtime_phase is RuntimePhase.FROZEN_READY
    assert not runtime.settle_frozen_paper_stop(stopped_at=now)
    assert runtime.allocation_projection() == after
    from gridlab.runtime.paper_campaign_reconciliation import compare_paper_runtime_journal
    from contextlib import closing

    with closing(runtime._connect()) as db:
        db.execute("BEGIN")
        report = compare_paper_runtime_journal(db, symbol="BTCEUR", run_id=after.run_id)
        assert report.reconciled, report
