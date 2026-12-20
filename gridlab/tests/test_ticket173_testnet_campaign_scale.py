from __future__ import annotations

import pytest

from tools.benchmark_testnet_campaign_scale import run_campaign_smoke


@pytest.mark.parametrize(("grids", "total"), [(1, 1), (5, 5)])
def test_single_distinct_execution_per_grid(tmp_path, grids, total):
    row = run_campaign_smoke(tmp_path / "single", grid_count=grids, events_per_grid=1,
                             symbol_delay_seconds=0, distinct=True)
    assert row["correctness"]["applied_private_executions"] == total
    assert row["correctness"]["rest_duplicates"] == ["DUPLICATE"] * total
    assert row["correctness"]["independent_posting_checks"] == total
    assert row["correctness"]["sqlite_backup_projections_match"]


def test_rss_sampling_reuses_windows_pointer_type():
    import os
    from tools import benchmark_testnet_campaign_scale as probe

    if os.name != "nt":
        pytest.skip("Windows process memory API")
    types = set()
    for _ in range(100):
        assert probe._current_rss_bytes() > 0
        types.add(probe.ctypes.windll.psapi.GetProcessMemoryInfo.argtypes[1])
    assert len(types) == 1


@pytest.mark.parametrize("grid_count", [1, 2, 5])
def test_offline_campaign_scale_smoke_preserves_durable_exact_state(tmp_path, grid_count):
    report = run_campaign_smoke(
        tmp_path / f"campaign-{grid_count}", grid_count=grid_count, events_per_grid=2,
    )

    assert report["correctness"]["resolved_lost_ack"] == "ACKNOWLEDGED"
    assert report["correctness"]["applied_private_executions"] == grid_count
    assert report["correctness"]["checkpoint_ready"]
    assert report["correctness"]["sqlite_backup_projections_match"]
    assert report["correctness"]["exporter_outage_preserved_last_good"]
    assert report["correctness"]["incremental_and_empty_import_match"]
    assert report["measurement"]["queue_max_depth"] >= 1
    assert report["measurement"]["peak_process_rss_bytes"] > 0
    assert report["measurement"]["database_bytes"] > 0


@pytest.mark.parametrize("mutate", [False, True])
def test_endurance_compares_archive_contents_independent_of_directory_name(tmp_path, monkeypatch, mutate):
    from tools import benchmark_testnet_endurance as probe

    original = tmp_path / "synthetic-archive"
    original.mkdir()
    source = original / "status.json"
    source.write_text("{}", encoding="utf-8")

    def stage(helper, root, count, duration):
        if mutate and count == 2:
            source.write_text("[]", encoding="utf-8")
        return {"actual_duration_seconds": duration, "grid_count": count}

    monkeypatch.setattr(probe, "_run_stage", stage)
    monkeypatch.setattr(probe, "_bounded_overload_probe", lambda *args, **kwargs: {})
    monkeypatch.setattr(probe, "_growth_estimates", lambda *args: {})
    options = dict(stage_seconds=60, work_root=tmp_path / "work", original_root=original)
    if mutate:
        with pytest.raises(AssertionError, match="archive inventory changed"):
            probe.measure(**options)
    else:
        report = probe.measure(**options)
        assert report["original_stage_b_inventory_read_only"]["total_bytes"] == 2
        assert [row["grid_count"] for row in report["stages"]] == [1, 2, 5]


def test_distinct_burst_conserves_each_grid_and_reconciles_every_trade(tmp_path):
    profile = run_campaign_smoke(tmp_path, grid_count=2, events_per_grid=4, distinct=True)
    result = profile["correctness"]
    assert result["applied_private_executions"] == 8
    assert result["independent_posting_checks"] == 8
    history = profile["measurement"]["settlement_history"]
    assert [point["transactions"] for point in history] == [2, 4, 8]
    assert all(point["projection_load_p95_ms"] > 0 and point["query_p95_ms"] > 0 for point in history)
    assert history[-1]["last_receipt_ms"] >= history[0]["last_receipt_ms"]
    assert profile["measurement"]["producer_lateness_max_ms"] >= 0
    assert len(set(result["normalized"]["execution_ids"])) == 8
    assert result["rest_duplicates"] == ["DUPLICATE"] * 8
    assert result["sqlite_backup_projections_match"]
    assert result["checkpoint_ready"]
    assert profile["measurement"]["transaction_count"] == 8
    assert profile["measurement"]["sqlite_commit_p95_ms"] > 0
    assert profile["measurement"]["duplicate_private_events"] == 0
