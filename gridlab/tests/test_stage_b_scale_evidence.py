"""Validate published observations, including failed rates, against fixed limits."""
import json
import math
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2] / "analysis-reports/testnet"


def _report(name):
    return json.loads((ROOT / (name + ".json")).read_text(encoding="utf-8"))


def _check_trial(trial, count, paced_ms, instrumented):
    m = trial["measurement"]
    assert m["transaction_count"] == 61 * count
    for name, value in m.items():
        if isinstance(value, (float, int)):
            assert math.isfinite(value) and value >= 0, name
    assert m["wall_elapsed_seconds"] >= 60 * paced_ms / 1000
    assert m["peak_process_rss_bytes"] > 0 and m["backup_bytes"] > 0
    assert 0 <= m["queue_age_p95_ms"] <= m["queue_age_max_ms"]
    expected = {
        "queue_age_p95": m["queue_age_p95_ms"] <= 1000,
        "queue_age_max": m["queue_age_max_ms"] <= 5000,
        "dequeue_to_settlement_p95": m["dequeue_to_settlement_latency_p95_ms"] <= 250,
        "process_peak_rss": m["peak_process_rss_bytes"] <= 512 * 1024**2,
        "database_wal": m["database_bytes"] + m["wal_bytes"] <= 256 * 1024**2,
        "recovery": m["recovery_and_export_restore_ms"] <= 30000,
        "database_restore": m["database_restore_ms"] <= 30000,
        "report_restore": m["recovery_and_export_restore_ms"] <= 30000,
    }
    assert trial["threshold_results"] == expected
    assert trial["smoke_verdict"] == ("PASS" if all(expected.values()) else "FAIL")
    if instrumented:
        history = m["settlement_history"]
        assert [row["transactions"] for row in history] == [count, count * 30, count * 61]
        assert history[-1]["last_receipt_ms"] >= 60 * paced_ms
        assert all(row["projection_load_p95_ms"] > 0 and row["wal_bytes"] > 0 for row in history)


@pytest.mark.parametrize("name", ["minute-distinct","ramp-0","ramp-250","ramp-100","ramp-50","drain-0","drain-100","drain-50","drain-1000"])
def test_distinct_trials_match_reference_and_retain_negative_results(name):
    report = _report(name)
    reference = _report("minute-distinct")
    expected = {run["grid_count"]: run["correctness"]["normalized"] for run in reference["runs"]}
    milliseconds = 1000 if name == "minute-distinct" else int(name.split("-")[-1])
    counts = [5] if milliseconds in (50, 100) else [1, 2, 5]
    assert [run["grid_count"] for run in report["runs"]] == counts
    for run in report["runs"]:
        count = run["grid_count"]
        facts = run["correctness"]
        workload = run["workload"]
        assert workload["events_per_grid"] == 61 and workload["distinct"]
        assert workload["producer_interval_ms"] == milliseconds
        assert workload["journal_mode"] == "wal" and workload["sqlite_version"] == "3.55.0"
        assert facts["applied_private_executions"] == count * 61
        assert len(set(facts["normalized"]["execution_ids"])) == count * 61
        assert facts["rest_duplicates"] == ["DUPLICATE"] * (count * 61)
        assert facts["normalized"] == expected[count]
        assert facts["checkpoint_ready"] and facts["fresh_store_replay_matches"]
        assert facts["sqlite_backup_projections_match"] and facts["incremental_and_empty_import_match"]
        if name != "minute-distinct":
            assert facts["independent_posting_checks"] == run["repeat"]["independent_posting_checks"] == count * 61
        for trial in (run, run["repeat"]):
            _check_trial(trial, count, milliseconds, name != "minute-distinct")
        assert run["both_runs_passed"] == all(t["smoke_verdict"] == "PASS" for t in (run, run["repeat"]))
