from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path

import pytest

from backend import studio_runs
from backend.research_artifacts import (
    SHARED_MARKET_BARS_STORAGE_VERSION,
    SHARED_MARKET_BARS_STORAGE_VERSION_V1,
    SHARED_MARKET_RESULT_ARTIFACT_SCHEMA,
    SHARED_MARKET_RESULT_ARTIFACT_SCHEMA_V2,
    partition_payloads,
)
from backend.research_grid_trade_evidence import build_grid_trade_evidence
from backend.research_shared_market_bars import prepare_shared_market_artifact_record
from backend.studio_runs import SqliteStudioRunStore
from test_ticket58_grid_trade_evidence import _engine_run, _source
from test_ticket57_results_workspace import _completed_trial, _project
from test_ticket73_trial_artifacts import _artifact_job


def _base_grid_evidence():
    engine_result, candles = _engine_run([100.0, 101.0, 99.0, 102.0])
    source = replace(
        _source(engine_result, candles),
        dataset_identity="dataset-57",
        range_identity="range-57",
        execution_identity="execution:ticket160",
    )
    evidence = build_grid_trade_evidence(source)
    assert evidence.status == "computed"
    assert evidence.exact_source.status == "computed"
    return evidence


def _trial_with_market_bars(ordinal: int, equity_offset: float, base_evidence):
    trial = _completed_trial(ordinal)
    result = copy.deepcopy(trial.result)
    evidence = base_evidence.model_dump(mode="json")
    for bar in evidence["exact_bars"]:
        bar["equity_at_end"] += equity_offset
    if evidence["performance"]["status"] == "computed":
        evidence["performance"]["items"][0]["final_equity"] = str(
            float(evidence["performance"]["items"][0]["final_equity"])
            + equity_offset
        )
    result["grid_trade_evidence"] = evidence
    result["provenance"]["execution_identity"] = "execution:ticket160"
    engine = result["engine"]
    engine["bars"] = len(evidence["exact_bars"])
    engine["price_curve"] = [bar["close"] for bar in evidence["exact_bars"]]
    engine["equity_curve"] = [bar["equity_at_end"] for bar in evidence["exact_bars"]]
    engine["final_equity"] = evidence["exact_bars"][-1]["equity_at_end"]
    return trial.model_copy(update={
        "result": result,
        "result_id": None,
        "execution_identity": "execution:ticket160",
    })


def _two_trial_job(project_id: str, job_id: str, trials):
    source = _artifact_job(project_id, job_id)
    return source.model_copy(
        update={
            "trials": trials,
            "preview": source.preview.model_copy(
                update={"generated_trial_count": len(trials)}
            ),
            "planned_trials": len(trials),
            "attempted_trials": len(trials),
            "completed_trials": len(trials),
            "failed_trials": 0,
            "invalid_trials": 0,
            "duplicate_trials": 0,
            "rejected_trials": 0,
        }
    )


def _read_exact_bars(store, project, job, trial):
    section = store.get_research_search_trial_artifact(
        project.id,
        job.id,
        trial.ordinal,
        "grid_and_trades",
        expected_result_id=trial.result_id,
    )
    payload = section["payload"]
    return store.get_research_search_trial_exact_bar_range(
        project.id,
        job.id,
        trial.ordinal,
        expected_result_id=trial.result_id,
        expected_artifact_id=trial.artifact_id,
        expected_artifact_digest=trial.artifact_digest,
        exact_source=payload["exact_source"],
        identity=payload["identity"],
        start_bar_index=0,
        end_bar_index=payload["exact_source"]["bar_count"] - 1,
    )


def test_shared_market_bars_are_stored_once_and_trials_reexpand_exactly(tmp_path: Path):
    project = _project()
    base_evidence = _base_grid_evidence()
    trials = [
        _trial_with_market_bars(0, 0.0, base_evidence),
        _trial_with_market_bars(1, 25.0, base_evidence),
    ]
    job = _two_trial_job(project.id, "shared-bars-job", trials)

    with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
        store.save_project(project)
        store.save_research_search_job(job)
        shared_count = store._connection.execute(
            "SELECT COUNT(*) FROM studio_research_shared_market_bar_chunks"
        ).fetchone()[0]
        per_trial_count = store._connection.execute(
            "SELECT COUNT(*) FROM studio_research_trial_artifact_shared_chunks"
        ).fetchone()[0]
        assert shared_count == 1
        assert per_trial_count == 2
        storage_versions = store._connection.execute(
            "SELECT DISTINCT storage_version "
            "FROM studio_research_trial_artifact_shared_chunks"
        ).fetchall()
        assert storage_versions == [(SHARED_MARKET_BARS_STORAGE_VERSION,)]
        assert store.get_research_search_trial_artifact_reachability(job.id) == {0, 1}

        persisted = store.get_research_search_job(job.id)
        assert persisted is not None
        assert [trial.result_id for trial in persisted.trials] == [
            trial.result_id for trial in store.get_research_search_job_status(job.id).trials
        ]
        for expected, actual_trial in zip(trials, persisted.trials, strict=True):
            artifact = store.get_research_search_trial_artifact(
                project.id,
                job.id,
                actual_trial.ordinal,
                "grid_and_trades",
                expected_result_id=actual_trial.result_id,
            )
            assert artifact["schema_version"] == SHARED_MARKET_RESULT_ARTIFACT_SCHEMA
            expected_evidence = partition_payloads(expected.result)["grid_and_trades"]
            actual_evidence = artifact["payload"]
            for key, value in expected_evidence.items():
                if key in {"exact_bars", "exact_source"}:
                    continue
                assert actual_evidence[key] == value
            assert actual_evidence["exact_bars"] == []
            assert actual_evidence["exact_source"]["bar_count"] == len(
                expected_evidence["exact_bars"]
            )
            assert _read_exact_bars(store, project, job, actual_trial) == (
                expected_evidence["exact_bars"]
            )

            performance = store.get_research_search_trial_artifact(
                project.id,
                job.id,
                actual_trial.ordinal,
                "performance",
                expected_result_id=actual_trial.result_id,
            )
            assert performance["payload"]["engine"]["price_curve"] == (
                expected.result["engine"]["price_curve"]
            )
            assert "price_curve_reference" not in performance["payload"]["engine"]

        first_expected = partition_payloads(trials[0].result)["grid_and_trades"]
        second_expected = partition_payloads(trials[1].result)["grid_and_trades"]
        assert [bar["timestamp"] for bar in first_expected["exact_bars"]] == [
            bar["timestamp"] for bar in second_expected["exact_bars"]
        ]
        assert [bar["equity_at_end"] for bar in first_expected["exact_bars"]] != [
            bar["equity_at_end"] for bar in second_expected["exact_bars"]
        ]
        sizes = store.measure_research_trial_artifact_storage(job.id)
        assert sizes["inline_exact_bar_chunk_bytes"] == 0
        assert sizes["shared_trial_value_chunk_bytes"] > 0
        assert sizes["shared_market_bar_chunk_bytes"] > 0
        assert sizes["detailed_artifact_bytes"] == (
            store._connection.execute(
                "SELECT COALESCE(SUM(length(payload_blob)), 0) "
                "FROM studio_research_trial_artifact_sections "
                "WHERE artifact_id IN (SELECT artifact_id "
                "FROM studio_research_trial_artifact_bindings WHERE job_id = ?)",
                (job.id,),
            ).fetchone()[0]
            + sizes["shared_trial_value_chunk_bytes"]
            + sizes["shared_market_bar_chunk_bytes"]
        )


def test_shared_market_bar_corruption_fails_closed_through_reader(tmp_path: Path):
    project = _project()
    base_evidence = _base_grid_evidence()
    trial = _trial_with_market_bars(0, 0.0, base_evidence)
    job = _two_trial_job(project.id, "shared-bars-corrupt", [trial])
    with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
        store.save_project(project)
        store.save_research_search_job(job)
        persisted = store.get_research_search_job(job.id)
        assert persisted is not None
        actual_trial = persisted.trials[0]
        store._connection.execute(
            "UPDATE studio_research_shared_market_bar_chunks SET payload_blob = ?",
            (b"corrupt",),
        )
        with pytest.raises(ValueError):
            store.get_research_search_trial_artifact(
                project.id,
                job.id,
                actual_trial.ordinal,
                "performance",
                expected_result_id=actual_trial.result_id,
            )
        with pytest.raises(ValueError):
            _read_exact_bars(store, project, job, actual_trial)


def test_previous_shared_v2_artifacts_remain_readable(tmp_path: Path, monkeypatch):
    project = _project()
    base_evidence = _base_grid_evidence()
    trial = _trial_with_market_bars(0, 0.0, base_evidence)
    job = _two_trial_job(project.id, "legacy-shared-bars-v2", [trial])

    def prepare_legacy_shared(record, **kwargs):
        return prepare_shared_market_artifact_record(
            record,
            dataset_identity=kwargs["dataset_identity"],
            range_identity=kwargs["range_identity"],
            storage_version=SHARED_MARKET_BARS_STORAGE_VERSION_V1,
            schema_version=SHARED_MARKET_RESULT_ARTIFACT_SCHEMA_V2,
        )

    monkeypatch.setattr(
        studio_runs,
        "prepare_shared_market_artifact_record",
        prepare_legacy_shared,
    )
    with SqliteStudioRunStore(tmp_path / "legacy-shared-v2.sqlite3") as store:
        store.save_project(project)
        store.save_research_search_job(job)
        persisted = store.get_research_search_job(job.id)
        assert persisted is not None
        actual_trial = persisted.trials[0]
        artifact = store.get_research_search_trial_artifact(
            project.id,
            job.id,
            0,
            "grid_and_trades",
            expected_result_id=actual_trial.result_id,
        )
        assert artifact["schema_version"] == SHARED_MARKET_RESULT_ARTIFACT_SCHEMA_V2
        expected = partition_payloads(trial.result)["grid_and_trades"]["exact_bars"]
        assert _read_exact_bars(store, project, job, actual_trial) == expected
        performance = store.get_research_search_trial_artifact(
            project.id,
            job.id,
            0,
            "performance",
            expected_result_id=actual_trial.result_id,
        )
        assert performance["payload"]["engine"]["price_curve"] == trial.result[
            "engine"
        ]["price_curve"]


def test_legacy_inline_v1_exact_bars_remain_readable(tmp_path: Path, monkeypatch):
    project = _project()
    base_evidence = _base_grid_evidence()
    trial = _trial_with_market_bars(0, 0.0, base_evidence)
    job = _two_trial_job(project.id, "legacy-inline-bars", [trial])
    monkeypatch.setattr(
        studio_runs,
        "prepare_shared_market_artifact_record",
        lambda record, **_kwargs: record,
    )
    with SqliteStudioRunStore(tmp_path / "studio.sqlite3") as store:
        store.save_project(project)
        store.save_research_search_job(job)
        persisted = store.get_research_search_job(job.id)
        assert persisted is not None
        actual_trial = persisted.trials[0]
        artifact = store.get_research_search_trial_artifact(
            project.id,
            job.id,
            0,
            "grid_and_trades",
            expected_result_id=actual_trial.result_id,
        )
        assert artifact["schema_version"] != SHARED_MARKET_RESULT_ARTIFACT_SCHEMA
        expected = partition_payloads(trial.result)["grid_and_trades"]["exact_bars"]
        assert _read_exact_bars(store, project, job, actual_trial) == expected
