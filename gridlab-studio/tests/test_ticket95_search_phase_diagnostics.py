import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.research_search_service import _accumulate_staged_phase_diagnostics
from backend.research_timing import ResearchTimingRecorder, partition_wall_window


def test_wall_partition_is_exclusive_prioritised_and_sums_to_window():
    partition = partition_wall_window(
        0.0,
        12.0,
        [
            ("canonical_replay", 0.0, 10.0),
            ("evidence_construction", 2.0, 4.0),
            ("coordinator_durable_persistence", 5.0, 6.0),
            ("evidence_construction", 10.0, 11.0),
        ],
    )

    categories = partition["categories"]
    assert categories == pytest.approx(
        {
            "canonical_replay": 9.0,
            "coordinator_durable_persistence": 1.0,
            "evidence_construction": 1.0,
            "pool_startup_dispatch_idle": 1.0,
        }
    )
    assert sum(categories.values()) == pytest.approx(partition["window_seconds"])
    assert partition["attribution_only"] is True
    assert partition["causal_or_removable_cost"] is False


def test_wall_partition_clips_intervals_outside_the_window():
    partition = partition_wall_window(
        1.0, 11.0, [("canonical_replay", 0.0, 4.0), ("staging", 9.0, 20.0)]
    )

    assert partition["categories"] == pytest.approx(
        {"canonical_replay": 3.0, "staging": 2.0, "pool_startup_dispatch_idle": 5.0}
    )


def test_wall_decomposition_keeps_coordinator_costs_separate():
    from types import SimpleNamespace

    from tools.profile_ticket95 import _wall_decomposition

    job = SimpleNamespace(
        diagnostics={
            "staged_phases": {
                "BROAD_EXPLORATION": {
                    "wall_partition": [
                        {
                            "pool_started_perf": 1.0,
                            "pool_ended_perf": 11.0,
                            "categories": {
                                "canonical_replay": 2.0,
                                "coordinator_control": 4.0,
                                "coordinator_heartbeat": 3.0,
                                "coordinator_durable_persistence": 1.0,
                            },
                        }
                    ]
                }
            }
        }
    )

    decomposition = _wall_decomposition(job, started=0.0, execution_finished=12.0)

    assert decomposition["exclusive_seconds"]["sum"] == pytest.approx(12.0)
    assert decomposition["process_pool_partition_seconds"] == {
        "canonical_replay": 2.0,
        "evidence_and_gates": 0,
        "artifact_construction": 0,
        "artifact_sealing": 0,
        "cancellation_status_polling": 4.0,
        "progress_heartbeat": 3.0,
        "durable_result_persistence": 1.0,
        "worker_data_preparation": 0,
        "pool_startup_dispatch_idle": 0,
    }


def test_wall_intervals_are_recorded_only_when_requested_and_survive_merge():
    recorder = ResearchTimingRecorder(record_wall_intervals=True)
    with recorder.phase("canonical_replay"):
        pass
    diagnostics = recorder.finalize(status="COMPLETED")
    [name, started, ended] = diagnostics["wall_intervals"][0]
    assert name == "canonical_replay"
    assert started <= ended

    coordinator = ResearchTimingRecorder()
    with coordinator.phase("persistence"):
        pass
    assert coordinator.finalize(status="COMPLETED")["wall_intervals"] == []

    coordinator.merge(diagnostics)
    assert coordinator.finalize(status="COMPLETED")["wall_intervals"] == diagnostics[
        "wall_intervals"
    ]


def test_ticket95_wall_partition_collection_is_opt_in(monkeypatch):
    from backend.research_search_service import _coordinator_leaf
    from backend.research_timing import (
        WALL_INTERVALS_ENVIRONMENT_VARIABLE,
        wall_interval_recording_enabled,
    )

    monkeypatch.delenv(WALL_INTERVALS_ENVIRONMENT_VARIABLE, raising=False)
    assert wall_interval_recording_enabled() is False
    intervals = []
    with _coordinator_leaf(
        intervals, "control", enabled=wall_interval_recording_enabled()
    ):
        pass
    assert intervals == []

    monkeypatch.setenv(WALL_INTERVALS_ENVIRONMENT_VARIABLE, "1")
    assert wall_interval_recording_enabled() is True
    with _coordinator_leaf(
        intervals, "control", enabled=wall_interval_recording_enabled()
    ):
        pass
    assert len(intervals) == 1


def test_staged_phase_diagnostics_keep_cache_counts_and_pool_facts_by_stage():
    aggregate = {}
    _accumulate_staged_phase_diagnostics(
        aggregate,
        "BROAD_EXPLORATION",
        {
            "configured_workers": 8,
            "active_workers": 8,
            "memory_high_water_bytes": 100,
            "worker_cache_diagnostics": {"hits": 3, "misses": 5},
            "diagnostics": {"mode": "normal"},
        },
        parallel_batch_wall_seconds=12.5,
    )
    _accumulate_staged_phase_diagnostics(
        aggregate,
        "BROAD_EXPLORATION",
        {
            "configured_workers": 8,
            "active_workers": 2,
            "memory_high_water_bytes": 120,
            "worker_cache_diagnostics": {"hits": 1, "misses": 2},
            "diagnostics": {"mode": "normal"},
        },
        parallel_batch_wall_seconds=3.5,
    )
    _accumulate_staged_phase_diagnostics(
        aggregate,
        "FINALIST_REPLAY",
        {
            "configured_workers": 2,
            "active_workers": 1,
            "memory_high_water_bytes": 80,
            "worker_cache_diagnostics": {"hits": 2, "misses": 0},
            "diagnostics": {"mode": "normal"},
        },
        parallel_batch_wall_seconds=4.0,
    )

    phases = aggregate["staged_phase_diagnostics"]
    broad = phases["BROAD_EXPLORATION"]
    assert broad["batch_count"] == 2
    assert broad["parallel_batch_wall_seconds"] == 16.0
    assert broad["worker_cache_diagnostics"] == {"hits": 4, "misses": 7}
    assert broad["process_diagnostics"]["mode"] == "normal"
    assert broad["process_diagnostics"]["identity_bearing"] is False
    assert "trial_timings" not in broad["process_diagnostics"]
    assert broad["pool"]["memory_high_water_bytes"] == 120
    assert broad["pool"]["active_workers"] == 2
    assert aggregate["process_summary"]["identity_bearing"] is False
    assert aggregate["process_summary"]["configured_workers_high_water"] == 8
    assert aggregate["process_summary"]["active_workers_high_water"] == 8
    assert aggregate["process_summary"]["memory"][
        "per_process_lifetime_peak_working_set_bytes"
    ] == 120
    assert aggregate["process_summary"]["timing"][
        "parallel_batch_wall_seconds"
    ] == 20.0
    finalist = phases["FINALIST_REPLAY"]
    assert finalist["worker_cache_diagnostics"] == {"hits": 2, "misses": 0}
    assert finalist["pool"]["configured_workers"] == 2


def test_profile_report_does_not_label_inclusive_pool_wall_as_phase_time():
    from tools.profile_ticket95 import _render_report

    report = _render_report(
        {
            "runs": {
                "baseline": {
                    "workload_identity": "workload",
                    "wall_time_target_status": "MISSED",
                    "wall_time_target_seconds": 900.0,
                    "wall_time_target_ratio": 12.39360175888889,
                    "phase_buckets_worker_seconds": {"canonical_replay": 80.0},
                    "normalized_worker_phase_seconds_at_configured_worker_count": {
                        "canonical_replay": 10.0
                    },
                    "normalized_worker_phase_shares_of_end_to_end": {
                        "canonical_replay": 0.1
                    },
                    "trial_fingerprints": {
                        "economic_metric_vector_sha256": "metric-vector",
                        "artifact_manifest_vector_sha256": "artifact-vector",
                    },
                    "process_tree_resources": {"measurement_status": "MEASURED"},
                    "status_projection": {},
                }
            },
            "equivalence": "not_applicable_no_optimization_selected",
        }
    )

    assert "not a phase wall measurement" in report
    assert "total process-pool interval includes pool lifecycle" in report
    assert "exclusive pool categories use coordinator perf-counter intervals" in report
    assert "attribution only and do not identify causal or removable wall cost" in report
    assert "No final comparison has been run yet" in report
    assert "12.394x" in report
    assert "metric-vector" in report


def test_ticket95_evidence_comparison_normalizes_build_and_fixture_metadata():
    from backend.research_artifacts import ARTIFACT_SECTIONS
    from tools.profile_ticket95 import (
        _normalized_evidence_digest,
        _same_normalized_artifact_evidence,
    )

    def payload(*, source_revision, manifest_sha256, retrieved_at, metric):
        return {
            "provenance": {
                "source_revision": source_revision,
                "build_provenance": {"build_identity": source_revision},
            },
            "dataset": {
                "identity": "same-dataset",
                "snapshot": {
                    "manifest_sha256": manifest_sha256,
                    "retrieved_at": retrieved_at,
                },
            },
            "metric": metric,
        }

    baseline_payload = payload(
        source_revision="before",
        manifest_sha256="fixture-manifest-before",
        retrieved_at="2026-01-01T00:00:00Z",
        metric=1.25,
    )
    after_payload = payload(
        source_revision="after",
        manifest_sha256="fixture-manifest-after",
        retrieved_at="2026-01-02T00:00:00Z",
        metric=1.25,
    )
    changed_economic_payload = payload(
        source_revision="after",
        manifest_sha256="fixture-manifest-after",
        retrieved_at="2026-01-02T00:00:00Z",
        metric=1.26,
    )

    baseline_trial = {
        "ordinal": 1,
        "artifact_section_digests": {name: f"same-{name}" for name in ARTIFACT_SECTIONS},
        "normalized_section_evidence_digests": {
            "overview": _normalized_evidence_digest(baseline_payload),
            "evidence_and_audit": _normalized_evidence_digest(baseline_payload),
        },
    }
    after_trial = {
        "ordinal": 1,
        "artifact_section_digests": {
            name: (
                f"different-{name}"
                if name in {"overview", "evidence_and_audit"}
                else f"same-{name}"
            )
            for name in ARTIFACT_SECTIONS
        },
        "normalized_section_evidence_digests": {
            "overview": _normalized_evidence_digest(after_payload),
            "evidence_and_audit": _normalized_evidence_digest(after_payload),
        },
    }

    assert _same_normalized_artifact_evidence([baseline_trial], [after_trial])
    after_trial["normalized_section_evidence_digests"]["evidence_and_audit"] = (
        _normalized_evidence_digest(changed_economic_payload)
    )
    assert not _same_normalized_artifact_evidence([baseline_trial], [after_trial])


def test_build_independent_search_identity_keeps_declared_inputs():
    from tools.profile_ticket95 import _build_independent_search_identity

    before = {
        "configuration": "config-id",
        "dataset": "dataset-id",
        "build_provenance": {"source_revision": "before"},
        "cache_key": "cache-before",
        "family": "family-before",
    }
    after = {
        "configuration": "config-id",
        "dataset": "dataset-id",
        "build_provenance": {"source_revision": "after"},
        "cache_key": "cache-after",
        "family": "family-after",
    }

    assert _build_independent_search_identity(before) == (
        _build_independent_search_identity(after)
    )
    after["configuration"] = "different-config-id"
    assert _build_independent_search_identity(before) != (
        _build_independent_search_identity(after)
    )


def test_cancellation_status_poll_is_bounded_and_keeps_cancel_visible(monkeypatch):
    import backend.research_search_service as service

    statuses = iter(("RUNNING", "CANCELLING"))
    reads = []
    now = [100.0]

    class FakeStore:
        def __init__(self, database):
            reads.append(database)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def get_research_search_job_status(self, job_id):
            assert job_id == "job-1"
            return SimpleNamespace(status=next(statuses))

    monkeypatch.setattr(service, "SqliteStudioRunStore", FakeStore)
    monkeypatch.setattr(service.time, "monotonic", lambda: now[0])
    poller = service._CancellationStatusPoller(Path("profile.sqlite3"), "job-1")

    assert poller.is_cancelled() is False
    now[0] = 100.249
    assert poller.is_cancelled() is False
    assert len(reads) == 1

    now[0] = 100.25
    assert poller.is_cancelled() is True
    now[0] = 100.26
    assert poller.is_cancelled() is True
    assert len(reads) == 2


@pytest.mark.skipif(
    os.environ.get("TICKET95_PROFILE_MODE") not in {"baseline", "after"},
    reason="set TICKET95_PROFILE_MODE to run the explicit production-path profile",
)
def test_ticket95_full_production_path_profile():
    from tools.profile_ticket95 import run_profile

    result = run_profile(os.environ["TICKET95_PROFILE_MODE"])
    assert result["status_projection"]["status"] == "COMPLETED"
    assert result["canonical_replays"] == 512
    assert result["status_projection"]["executed_trials"] == 512
