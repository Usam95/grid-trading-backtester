from __future__ import annotations

from tools.benchmark_testnet_observation_persistence import build_receipts, run_benchmark


def test_observation_workload_covers_balance_and_freshness_transitions():
    receipts = build_receipts(count=20, asset_count=550)
    assert len(receipts) == 20
    assert all(len(body["balances"]) == 550 for _, _, body, _ in receipts)
    assert all(body["balances"][-1]["asset"] == "BNB" for _, _, body, _ in receipts)
    assert len({metadata["exchange_received_at"] for _, _, _, metadata in receipts}) == 20

    bodies = [body for _, _, body, _ in receipts]
    assert bodies[0] == bodies[3]
    assert bodies[3] != bodies[4]  # free balance change
    assert bodies[4] != bodies[8]  # reversion to the original balance
    assert bodies[8] != bodies[12]  # locked-only update
    assert bodies[12] != bodies[16]  # fee asset balance update
    assert bodies[16]["balances"][1]["locked"] == "2.00000000"
    assert bodies[18]["balances"][1]["locked"] == "1.00000000"  # locked balance reversion


def test_freshness_only_change_does_not_change_balance_body():
    first, second = build_receipts(count=10, asset_count=550)[0:2]
    assert first[2] == second[2]
    assert first[3] != second[3]


def test_matched_benchmark_checks_replay_and_accounting_integrity(tmp_path):
    report = run_benchmark(tmp_path / "persistence", count=10, asset_count=550)
    assert report["integrity"]["raw_and_compact_rows_identical"]
    assert report["integrity"]["exact_retry_idempotent"]
    assert report["integrity"]["changed_receipt_rejected"]
    assert report["integrity"]["exact_decimal_nonnegative"]
    assert report["compact_store"]["stats"]["observation_count"] == 10
    assert report["compact_store"]["stats"]["distinct_balance_body_count"] < 10
