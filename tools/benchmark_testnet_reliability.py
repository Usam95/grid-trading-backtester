"""Repeat the Ticket 173 offline smoke profiles and record a separate CPU profile."""

from __future__ import annotations

import argparse
import cProfile
import hashlib
import json
import platform
import pstats
import sys
import tempfile
from pathlib import Path

from benchmark_testnet_campaign_scale import run_campaign_smoke

ROOT = Path(__file__).resolve().parents[1]
SOURCE_FILES = (
    "runtime/testnet_campaign_runner.py",
    "runtime/testnet_campaign_settlement.py",
    "runtime/testnet_shared_admission.py",
    "runtime/testnet_report_checkpoint.py",
    "runtime/testnet_report_spool.py",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measure(tmp_path: Path) -> dict:
    # Predeclared workload envelope: a nominal recorded-frame baseline and a
    # common burst with per-symbol scheduling delay on the same runtime build.
    workload_profiles = {
        "nominal_baseline": {"events_per_grid": 8, "symbol_delay_seconds": 0.0},
        "delayed_burst_candidate": {
            "events_per_grid": 32,
            "symbol_delay_seconds": 0.01,
        },
    }
    runs = []
    for repetition in (1, 2):
        for grid_count in (1, 2, 5):
            for profile, parameters in workload_profiles.items():
                result = run_campaign_smoke(
                    tmp_path / f"{profile}-{grid_count}-r{repetition}",
                    grid_count=grid_count,
                    **parameters,
                )
                assert result["correctness"]["checkpoint_ready"]
                assert result["correctness"]["resolved_lost_ack"] == "ACKNOWLEDGED"
                assert result["correctness"]["applied_private_executions"] == grid_count
                assert result["correctness"]["sqlite_backup_projections_match"]
                assert result["correctness"]["exporter_outage_preserved_last_good"]
                runs.append({"repetition": repetition, "profile": profile, **result})

    # Keep profiler overhead out of the workload measurements above. This
    # separate run identifies where the five-grid burst spends Python time.
    profiler = cProfile.Profile()
    profiler.enable()
    run_campaign_smoke(
        tmp_path / "profiled-five-grid-burst",
        grid_count=5,
        events_per_grid=32,
        symbol_delay_seconds=0.01,
    )
    profiler.disable()
    profile_stats = pstats.Stats(profiler)
    # pstats exposes the raw counters without the rounding of get_stats_profile().
    counters: dict[tuple[str, int, str], tuple[int, int, float, float, object]] = (
        getattr(profile_stats, "stats")
    )
    runtime_profile = [
        {
            "file": Path(filename).name,
            "line": line,
            "function": function,
            "calls": calls,
            "self_seconds": round(self_seconds, 6),
            "cumulative_seconds": round(cumulative_seconds, 6),
        }
        for (filename, line, function), (
            calls,
            _primitive,
            self_seconds,
            cumulative_seconds,
            _callers,
        ) in sorted(counters.items(), key=lambda item: item[1][3], reverse=True)
        if "gridlab" in filename.replace("\\", "/")
    ][:20]

    report = {
        "schema_version": "stage-b-offline-scale-review/v1",
        "created_by": "benchmark_testnet_reliability.py",
        "runtime_source": "integrated offline runtime",
        "runtime_source_sha256": {
            name: _sha256(ROOT / "gridlab" / "src" / "gridlab" / name)
            for name in SOURCE_FILES
        },
        "environment": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "logical_processors": __import__("os").cpu_count(),
            "python": sys.version,
        },
        "comparison": {
            "kind": "workload baseline versus stressed workload on the same candidate build",
            "code_revision_comparison": False,
            "limitation": "Separate runs and matching inputs are required for code comparisons.",
            "profiles": workload_profiles,
            "repetitions_per_count_and_profile": 2,
        },
        "provisional_targets": {
            "decision_ready_availability_percent": 99.0,
            "queue_age_p95_ms": 1000,
            "queue_age_max_ms": 5000,
            "dequeue_to_settlement_latency_p95_ms": 250,
            "peak_process_rss_bytes": 536870912,
            "database_plus_wal_bytes": 268435456,
            "recovery_and_export_restore_ms": 30000,
            "note": "Targets retain the Ticket 173 smoke limits and stage-B 99% readiness requirement; this bounded replay does not measure six-hour readiness.",
        },
        "runs": runs,
        "profiled_five_grid_burst": {
            "purpose": "cProfile hot path inventory; profiler overhead excluded from measured runs",
            "runtime_functions_by_cumulative_time": runtime_profile,
        },
        "qualification": {
            "one_two_five_grid_replay": "measured",
            "six_hour_99_percent_readiness": "not measured",
            "sustained_minute_cadence": "not measured",
            "reconnect_exhaustion_and_disputed_candle_recovery": "not exercised",
            "stop_during_delayed_io": "not exercised",
            "field_or_azure_capacity": "not qualified",
        },
    }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        result = measure(Path(temp))
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2, sort_keys=True)
        handle.write("\n")
    for run in result["runs"]:
        print(run["grid_count"], run["profile"], run["smoke_verdict"])
    sys.exit(int(any(run["smoke_verdict"] != "PASS" for run in result["runs"])))
