"""Exercise the nominal report with values distinct from every recorded trial."""
import json
import runpy
import sys
from pathlib import Path


def test_nominal_requires_every_matching_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    inventory = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/verify_testnet_nominal.py"))[
        "_checkpoint_inventory"
    ]
    terminal = dict(started_at_utc="t0", duration_seconds=310, checkpoint_count=1,
                    checkpoint_seconds=300, checkpoints_expected=1)
    path = tmp_path / "readiness.checkpoint-00300.json"
    assert not inventory(tmp_path, terminal, 310)["complete"]
    snapshot = dict(terminal, elapsed_seconds=300, state="checkpoint")
    path.write_text(json.dumps(snapshot))
    assert inventory(tmp_path, terminal, 310)["complete"]
    assert not inventory(tmp_path, dict(terminal, checkpoint_count=0), 310)["complete"]
    path.write_text(json.dumps(dict(snapshot, started_at_utc="other")))
    assert not inventory(tmp_path, terminal, 310)["complete"]
    short = dict(terminal, duration_seconds=60, checkpoint_seconds=60)
    (tmp_path / "readiness.checkpoint-00060.json").write_text(json.dumps(
        dict(short, elapsed_seconds=60, state="checkpoint"),
    ))
    assert inventory(tmp_path, short, 60)["complete"]
    assert not inventory(tmp_path, dict(short, checkpoint_seconds=300), 60)["complete"]
    path.write_text("{")
    assert not inventory(tmp_path, terminal, 310)["complete"]


def test_nominal_summary_uses_measured_window(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    render = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools/verify_testnet_nominal.py"))[
        "render_markdown"
    ]
    path = tmp_path / "summary.md"
    render({
        "mode": "fixture", "stage": "stage-a", "grid_count": 2, "symbols": ["BTCUSDT", "ETHUSDT"],
        "requested_active_seconds": 9, "actual_wall_elapsed_seconds": 10,
        "outcome": dict(clean_deadline_closeout=True, runtime_state="STOPPED", readiness_passed=False,
                        authority_active_after_closeout=False),
        "monitor": {"sample_count": 6, "write_failures": 0},
        "readiness": {"intersection": {"refused": 0.317, "unknown_observed_seconds": 0.091}},
        "private_stream": dict(fixture_frames_delivered=8, financial_observations_created=0),
        "account_reads": {
            "authenticated_signed_request_count": 11, "account_read_batch_count": 7,
            "observed_request_latency_ms": dict(p50=1, p95=2, max=3),
            "read_scheduling": {
                "owner_loop_lateness_ms_p95": 30, "owner_loop_lateness_ms_max": 50,
                "by_operation": {op: {"completed_with_receipt": count} for op, count in
                                 (("account", 6), ("open_orders", 3), ("my_trades", 2))},
            },
        },
    }, path)
    report = path.read_text(encoding="utf-8")
    assert "0.317 seconds refused" in report and "0.091 seconds unknown" in report
    assert "6 account" in report and "3 open-order" in report and "2 trade-history" in report
    assert "59 account" not in report and "zero unknown" not in report
