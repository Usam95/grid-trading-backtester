from __future__ import annotations

import copy
import gzip
import hashlib
import time
import tracemalloc
from pathlib import Path

import pytest

from gridlab.canonical._identity import content_identity

from backend import research_artifacts
from backend.research_artifacts import (
    ARTIFACT_IDENTITY_SECTIONS,
    ARTIFACT_SECTIONS,
    canonical_json,
    canonical_json_digest_and_length,
    compressed_json,
    partition_payloads,
    verify_artifact_record,
)
from backend.studio_runs import SqliteStudioRunStore

from test_ticket73_trial_artifacts import _artifact_job, _completed_trial, _project


def _old_result_identity(job, trial, result: dict) -> str:
    return "research-result:" + content_identity(
        "research-selected-result/v1",
        {
            "project_id": job.project_id,
            "job_id": job.id,
            "family_identity": job.identity.family,
            "candidate_ordinal": trial.ordinal,
            "configuration_identity": trial.configuration_identity,
            "engine_configuration_identity": trial.engine_configuration_identity,
            "result_schema": result.get("schema_version"),
            "result": result,
        },
    )


def _production_snapshot_series(source_count: int) -> dict:
    """Build the Ticket 87 columnar evidence shape without row expansion."""
    chunk_size = 512
    chunks = []
    for start in range(0, source_count, chunk_size):
        stop = min(source_count, start + chunk_size)
        indexes = list(range(start, stop))
        columns = {
            "bar_index": indexes,
            "timestamp": [f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}Z" for index in indexes],
            "close": [100.0 + (index % 1000) / 100.0 for index in indexes],
            "fast_ema": [100.0 + (index % 997) / 100.0 for index in indexes],
            "slow_ema": [100.0 + (index % 991) / 100.0 for index in indexes],
            "ema_slope": [(index % 101 - 50) / 100.0 for index in indexes],
            "rsi": [30.0 + (index % 700) / 10.0 for index in indexes],
            "adx": [10.0 + (index % 500) / 10.0 for index in indexes],
            "atr": [0.1 + (index % 100) / 100.0 for index in indexes],
            "atr_pct": [(index % 100) / 1000.0 for index in indexes],
            "volatility_percentile": [(index % 100) / 100.0 for index in indexes],
            "state": [
                ("RANGE_NORMAL", "TREND_UP", "TREND_DOWN", "UNCERTAIN")[index % 4]
                for index in indexes
            ],
            "reason": [f"classifier decision {index % 17}" for index in indexes],
        }
        chunks.append(
            {
                "first_bar_index": start,
                "last_bar_index": stop - 1,
                "columns": columns,
                "constant_columns": {
                    "schema_version": "gridlab-indicator-snapshot/v1",
                    "classifier_version": "regime-classifier/v1",
                    "ema_relationship": "aligned",
                    "warmup": False,
                    "missing_values": False,
                },
            }
        )
    return {
        "schema_version": "gridlab-indicator-snapshot-chunks/v1",
        "evidence_id": "sha256:synthetic-ticket-88-series",
        "source_count": source_count,
        "chunk_size": chunk_size,
        "chunks": chunks,
    }


def test_section_encoding_and_result_identity_remain_v1_compatible():
    project = _project()
    trial = _completed_trial(0)
    job = _artifact_job(project.id, "identity-compatibility-job")
    result = trial.result

    result_bytes = canonical_json(result)
    digest, byte_length = canonical_json_digest_and_length(result)
    assert digest == hashlib.sha256(result_bytes).hexdigest()
    assert byte_length == len(result_bytes)
    assert compressed_json(result) == gzip.compress(result_bytes, mtime=0)

    expected_result_id = _old_result_identity(job, trial, result)
    _digest, _length, result_id = research_artifacts.result_digest_length_and_identity(
        project_id=job.project_id,
        job_id=job.id,
        family_identity=job.identity.family,
        candidate_ordinal=trial.ordinal,
        configuration_identity=trial.configuration_identity,
        engine_configuration_identity=trial.engine_configuration_identity,
        result=result,
    )
    assert result_id == expected_result_id


def test_build_artifact_record_does_not_encode_complete_result_bytes(monkeypatch):
    project = _project()
    trial = _completed_trial(0)
    job = _artifact_job(project.id, "section-first-job")
    result = trial.result
    original_canonical_json = research_artifacts.canonical_json
    calls: list[object] = []

    def tracked_canonical_json(value):
        if value is result:
            raise AssertionError(
                "the complete result must not be encoded as one byte string"
            )
        calls.append(value)
        return original_canonical_json(value)

    monkeypatch.setattr(research_artifacts, "canonical_json", tracked_canonical_json)
    record = research_artifacts.build_artifact_record(job, trial, result, verify=False)

    assert set(record["sections"]) == set(ARTIFACT_SECTIONS)
    assert calls
    assert record["result_byte_length"] == len(original_canonical_json(result))


def test_manifest_identity_binds_execution_and_source_fields():
    project = _project()
    trial = _completed_trial(0)
    job = _artifact_job(project.id, "manifest-identity-job")
    record = research_artifacts.build_artifact_record(job, trial, trial.result, verify=False)
    tampered = copy.deepcopy(record)
    tampered["build_identity"] = "different-build"

    with pytest.raises(
        research_artifacts.ResultArtifactIntegrityError,
        match="identity manifest failed integrity",
    ):
        verify_artifact_record(
            tampered, sections_to_verify=ARTIFACT_IDENTITY_SECTIONS
        )


def test_lazy_section_read_loads_only_identity_and_requested_blobs(tmp_path: Path):
    database = tmp_path / "lazy-sections.sqlite3"
    project = _project()
    job = _artifact_job(project.id, "lazy-sections-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        trace: list[str] = []
        store._connection.set_trace_callback(trace.append)
        section = store.get_research_search_trial_artifact(
            project.id, job.id, 0, "performance", verify_all_sections=False
        )
        store._connection.set_trace_callback(None)

    assert section["section"] == "performance"
    blob_queries = [statement for statement in trace if "payload_blob" in statement]
    assert blob_queries
    assert all("section_key IN" in statement for statement in blob_queries)
    assert all("regimes_and_adaptation" not in statement for statement in blob_queries)
    assert all("evidence_and_audit" not in statement for statement in blob_queries)


def test_lazy_reads_still_fail_closed_when_any_manifest_section_is_missing(
    tmp_path: Path,
):
    database = tmp_path / "missing-section.sqlite3"
    project = _project()
    job = _artifact_job(project.id, "missing-section-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        artifact_id = store.get_research_search_job_status(job.id).trials[0].artifact_id
        store._connection.execute(
            "DELETE FROM studio_research_trial_artifact_sections "
            "WHERE artifact_id = ? AND section_key = 'regimes_and_adaptation'",
            (artifact_id,),
        )
        store._connection.commit()

        try:
            store.get_research_search_trial_artifact(
                project.id, job.id, 0, "performance", verify_all_sections=False
            )
        except research_artifacts.ResultArtifactIntegrityError as exc:
            assert "section is missing" in str(exc)
        else:
            raise AssertionError("missing artifact sections must fail closed")


def test_lazy_reads_reject_tampered_unrequested_section_metadata(tmp_path: Path):
    database = tmp_path / "tampered-section-metadata.sqlite3"
    project = _project()
    job = _artifact_job(project.id, "tampered-section-metadata-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        artifact_id = store.get_research_search_job_status(job.id).trials[0].artifact_id
        store._connection.execute(
            "UPDATE studio_research_trial_artifact_sections SET digest = ? "
            "WHERE artifact_id = ? AND section_key = 'regimes_and_adaptation'",
            ("0" * 64, artifact_id),
        )
        store._connection.commit()

        with pytest.raises(
            research_artifacts.ResultArtifactIntegrityError,
            match="metadata disagrees with manifest",
        ):
            store.get_research_search_trial_artifact(
                project.id, job.id, 0, "performance", verify_all_sections=False
            )


def test_identity_migration_backfills_without_rewriting_legacy_artifact(tmp_path: Path):
    database = tmp_path / "legacy-artifact-identity.sqlite3"
    project = _project()
    job = _artifact_job(project.id, "legacy-artifact-identity-job")
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(job)
        persisted = store.get_research_search_job_status(job.id)
        artifact_id = persisted.trials[0].artifact_id
        original = store._connection.execute(
            "SELECT manifest_digest, sections_json FROM studio_research_trial_artifacts "
            "WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchone()
        store._connection.execute(
            "UPDATE studio_research_trial_artifacts SET "
            "manifest_identity_digest = NULL, manifest_identity_byte_length = NULL "
            "WHERE artifact_id = ?",
            (artifact_id,),
        )
        store._connection.execute(
            "DELETE FROM studio_schema_migrations "
            "WHERE migration_id = 'ticket-88-research-artifact-identity-v1'"
        )
        store._connection.commit()

    with SqliteStudioRunStore(database) as store:
        restored = store._connection.execute(
            "SELECT manifest_digest, sections_json, manifest_identity_digest, "
            "manifest_identity_byte_length FROM studio_research_trial_artifacts "
            "WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchone()
        assert restored[:2] == original
        assert restored[2] and restored[3] > 0
        section = store.get_research_search_trial_artifact(
            project.id, job.id, 0, "performance"
        )
        assert section["artifact_id"] == artifact_id


@pytest.mark.performance_budget
def test_section_first_93000_bar_shape_has_bounded_peak_and_shorter_finalization():
    project = _project()
    trial = _completed_trial(0)
    job = _artifact_job(project.id, "bounded-performance-job")
    result = copy.deepcopy(trial.result)
    engine = result["engine"]
    engine["bars"] = 93_000
    engine["indicator_snapshots"] = _production_snapshot_series(93_000)

    # The reference deliberately models the pre-Ticket-88 finalization: one
    # complete result encoding, section construction, and the two complete
    # verification boundaries used by the service and durable store. It is
    # test-only and never used by production code.
    def legacy_finalize() -> dict:
        result_bytes = canonical_json(result)
        result_digest = hashlib.sha256(result_bytes).hexdigest()
        result_id = _old_result_identity(job, trial, result)
        section_bytes = {
            section: compressed_json(payload)
            for section, payload in partition_payloads(result).items()
        }
        section_records = {
            section: {
                "digest": hashlib.sha256(payload).hexdigest(),
                "byte_length": len(payload),
            }
            for section, payload in section_bytes.items()
        }
        manifest = canonical_json(section_records)
        record = {
            "artifact_id": research_artifacts.artifact_identity(
                result_id, result_digest, len(result_bytes)
            ),
            "result_id": result_id,
            "schema_version": research_artifacts.RESULT_ARTIFACT_SCHEMA,
            "result_schema_identity": result.get("schema_version"),
            "result_digest": result_digest,
            "result_byte_length": len(result_bytes),
            "artifact_byte_length": sum(map(len, section_bytes.values())),
            "manifest_digest": hashlib.sha256(manifest).hexdigest(),
            "manifest_byte_length": len(manifest),
            "sections": section_records,
            "section_bytes": section_bytes,
            "summary": research_artifacts.compact_result_summary(result),
            "project_id": job.project_id,
            "source_job_id": job.id,
            "source_trial_ordinal": trial.ordinal,
            "configuration_identity": trial.configuration_identity,
            "engine_configuration_identity": trial.engine_configuration_identity,
            "dataset_identity": job.identity.dataset,
            "range_identity": job.identity.range,
            "benchmark_identity": job.identity.benchmark,
            "engine_identity": job.identity.engine_identity,
            "build_identity": job.identity.build_identity,
            "build_provenance": None,
            "execution_identity": result["provenance"].get("execution_identity"),
            "stage": trial.stage,
            "evidence_level": trial.evidence_level,
            "evidence_stage_identity": trial.evidence_stage_identity,
            "finalist_source_ordinal": trial.finalist_source_ordinal,
        }
        verify_artifact_record(record, result=result)
        verify_artifact_record(record)
        return record

    # Warm the JSON/zlib code paths, then compare one bounded run.  The
    # section-first path skips the redundant large-section verification
    # after trusted construction; persisted bytes still get full verification
    # on read/reachability. Keep the reduction threshold explicit.
    legacy_finalize()
    research_artifacts.build_artifact_record(job, trial, result, verify=False)
    started = time.perf_counter()
    tracemalloc.start()
    legacy_record = legacy_finalize()
    legacy_peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    legacy_seconds = time.perf_counter() - started

    started = time.perf_counter()
    tracemalloc.start()
    record = research_artifacts.build_artifact_record(job, trial, result, verify=False)
    verify_artifact_record(record, sections_to_verify=ARTIFACT_IDENTITY_SECTIONS)
    section_first_peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    section_first_seconds = time.perf_counter() - started

    assert record["result_id"] == legacy_record["result_id"]
    assert record["manifest_digest"] == legacy_record["manifest_digest"]
    assert section_first_peak < legacy_peak
    assert section_first_seconds <= legacy_seconds * 0.5
    print(
        "Ticket 88 bounded finalization: "
        f"legacy={legacy_seconds:.6f}s section_first={section_first_seconds:.6f}s "
        f"reduction={1 - section_first_seconds / legacy_seconds:.1%} "
        f"legacy_peak={legacy_peak} section_first_peak={section_first_peak}"
    )
