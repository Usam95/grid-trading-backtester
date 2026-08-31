"""Durable repository for typed Studio backtest resources."""

from __future__ import annotations

import json
import math
import os
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import TracebackType
from typing import Any

from backend.schemas import (
    ArchiveSyncJob,
    GridLabRunJob,
    ExperimentsJob,
    PanelRobustnessJob,
    ResearchJob,
    ResearchProject,
    ResearchDataSelection,
    ResearchConfigurationRecord,
    ResearchBenchmarkArtifact,
    ResearchBenchmarkJob,
    ResearchBenchmarkSelection,
    ResearchSearchJob,
    StudioBacktestRun,
)


def _exact_json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"cannot persist {type(value).__name__} as exact JSON")


def _exact_model_json(value: Any) -> str:
    """Persist Decimals as canonical strings without changing API serialization."""
    return json.dumps(
        value.model_dump(mode="python"),
        default=_exact_json_default,
        separators=(",", ":"),
    )


DEFAULT_DATABASE = Path(__file__).resolve().parent.parent / ".studio" / "studio.sqlite3"


class ProjectRevisionConflictError(RuntimeError):
    """The persisted project revision changed before an atomic mutation."""

    def __init__(self, expected_revision: int, actual_revision: int) -> None:
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        super().__init__(
            f"stale project revision: expected {expected_revision}, "
            f"current revision is {actual_revision}"
        )


class ArchiveJobOverlapError(RuntimeError):
    """A new archive writer conflicts with already-active acquisition work."""


class SqliteStudioRunStore:
    """Small durable store owned by the local research service, not the browser."""

    def __init__(self, database: Path) -> None:
        self.database = database
        database.parent.mkdir(parents=True, exist_ok=True)
        # FastAPI may enter and exit a sync generator dependency on different
        # worker threads; this connection is still request-scoped.
        self._connection = sqlite3.connect(
            database, timeout=30.0, check_same_thread=False
        )
        self._connection.execute("PRAGMA busy_timeout = 30000")
        # The store is request-scoped, but the schema is database-scoped.  A
        # CREATE/COMMIT cycle on every request makes readers contend with one
        # another (and with durable workers), especially when two local Studio
        # ports attach to the same SQLite file.  The catalogue table is the
        # newest schema marker; an older database falls through to the complete
        # idempotent bootstrap below exactly once, then takes this read-only
        # fast path thereafter.
        if self._schema_is_initialized():
            return
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_backtest_runs (
                run_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_archive_sync_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_projects (
                project_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_data_selections (
                selection_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_configurations (
                configuration_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_benchmark_artifacts (
                artifact_id TEXT PRIMARY KEY,
                cache_key TEXT NOT NULL,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_benchmark_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_benchmark_selections (
                selection_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_search_jobs (
                job_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_search_jobs_cache_idx
            ON studio_research_search_jobs (cache_key, updated_at DESC)
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_benchmark_jobs_cache_idx
            ON studio_research_benchmark_jobs (cache_key, updated_at DESC)
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_experiments_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                run_kind TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_experiments_jobs_cache_idx
            ON studio_experiments_jobs (cache_key, updated_at DESC)
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_panel_robustness_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_gridlab_run_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_gridlab_run_jobs_cache_idx
            ON studio_gridlab_run_jobs (cache_key, updated_at DESC)
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_panel_robustness_jobs_cache_idx
            ON studio_panel_robustness_jobs (cache_key, updated_at DESC)
            """
        )
        # Lightweight summary rows (full `result` stripped) held in a *separate*
        # table so listing durable jobs never reads the multi-hundred-MB per-bar
        # evidence stored in the main tables' `payload_json` blobs. Keeping the
        # summary out of the heavy row avoids SQLite traversing a job's overflow
        # pages just to reach a trailing column.
        for table in (
            "studio_experiments_job_summaries",
            "studio_gridlab_run_job_summaries",
            "studio_research_search_job_summaries",
        ):
            self._connection.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {table} (
                    job_id TEXT PRIMARY KEY,
                    updated_at TEXT NOT NULL,
                    summary_json TEXT NOT NULL
                )
                """
            )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_results_catalogues (
                project_id TEXT PRIMARY KEY,
                source_token TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_selected_result_projections (
                projection_key TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                job_id TEXT NOT NULL,
                result_id TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_selected_result_projections_scope_idx
            ON studio_research_selected_result_projections (project_id, job_id)
            """
        )
        self._connection.commit()

    def _schema_is_initialized(self) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_selected_result_projections'"
        ).fetchone()
        return row is not None

    def save(self, run: StudioBacktestRun) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_backtest_runs VALUES (?, ?, ?)",
            (run.id, run.created_at.isoformat(), run.model_dump_json()),
        )
        self._connection.commit()

    def get(self, run_id: str) -> StudioBacktestRun | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_backtest_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        return StudioBacktestRun.model_validate(json.loads(row[0]))

    def save_job(self, job: ResearchJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_jobs VALUES (?, ?, ?)",
            (job.id, job.updated_at.isoformat(), job.model_dump_json()),
        )
        self._connection.commit()

    def get_job(self, job_id: str) -> ResearchJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        return None if row is None else ResearchJob.model_validate(json.loads(row[0]))

    def list_jobs(self) -> list[ResearchJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_research_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [ResearchJob.model_validate(json.loads(row[0])) for row in rows]

    def save_project(self, project: ResearchProject) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_projects VALUES (?, ?, ?)",
            (project.id, project.updated_at.isoformat(), project.model_dump_json()),
        )
        self._connection.commit()

    def get_project(self, project_id: str) -> ResearchProject | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_projects WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        return (
            None if row is None else ResearchProject.model_validate(json.loads(row[0]))
        )

    def list_projects(self) -> list[ResearchProject]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_research_projects ORDER BY updated_at DESC"
        ).fetchall()
        return [ResearchProject.model_validate(json.loads(row[0])) for row in rows]

    def bind_data_selection_atomic(
        self,
        selection: ResearchDataSelection,
        project: ResearchProject,
        *,
        expected_revision: int,
    ) -> None:
        """Persist an immutable selection and its project revision atomically."""
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT payload_json FROM studio_research_projects WHERE project_id = ?",
                (project.id,),
            ).fetchone()
            if row is None:
                raise KeyError(project.id)
            current = ResearchProject.model_validate(json.loads(row[0]))
            if current.revision != expected_revision:
                raise ProjectRevisionConflictError(expected_revision, current.revision)
            self._connection.execute(
                "INSERT INTO studio_research_data_selections VALUES (?, ?, ?, ?)",
                (
                    selection.selection_id,
                    selection.project_id,
                    selection.created_at.isoformat(),
                    selection.model_dump_json(),
                ),
            )
            self._connection.execute(
                "UPDATE studio_research_projects "
                "SET updated_at = ?, payload_json = ? WHERE project_id = ?",
                (
                    project.updated_at.isoformat(),
                    project.model_dump_json(),
                    project.id,
                ),
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    def get_data_selection(self, selection_id: str) -> ResearchDataSelection | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_data_selections "
            "WHERE selection_id = ?",
            (selection_id,),
        ).fetchone()
        return (
            None
            if row is None
            else ResearchDataSelection.model_validate(json.loads(row[0]))
        )

    def save_configuration(self, configuration: ResearchConfigurationRecord) -> None:
        """Insert one immutable configuration record; never overwrite history."""
        self._connection.execute(
            "INSERT INTO studio_research_configurations VALUES (?, ?, ?, ?)",
            (
                configuration.configuration_id,
                configuration.project_id,
                configuration.created_at.isoformat(),
                configuration.model_dump_json(),
            ),
        )
        self._connection.commit()

    def get_configuration(self, configuration_id: str) -> ResearchConfigurationRecord | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_configurations WHERE configuration_id = ?",
            (configuration_id,),
        ).fetchone()
        return None if row is None else ResearchConfigurationRecord.model_validate(json.loads(row[0]))

    def list_configurations(self, project_id: str | None = None) -> list[ResearchConfigurationRecord]:
        if project_id is None:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_configurations ORDER BY created_at DESC"
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_configurations WHERE project_id = ? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [ResearchConfigurationRecord.model_validate(json.loads(row[0])) for row in rows]

    def bind_configuration_atomic(
        self,
        configuration: ResearchConfigurationRecord,
        project: ResearchProject,
        *,
        expected_revision: int,
    ) -> None:
        """Insert immutable configuration and bind its project revision atomically."""
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT payload_json FROM studio_research_projects WHERE project_id = ?",
                (project.id,),
            ).fetchone()
            if row is None:
                raise KeyError(project.id)
            current = ResearchProject.model_validate(json.loads(row[0]))
            if current.revision != expected_revision:
                raise ProjectRevisionConflictError(expected_revision, current.revision)
            self._connection.execute(
                "INSERT INTO studio_research_configurations VALUES (?, ?, ?, ?)",
                (
                    configuration.configuration_id,
                    configuration.project_id,
                    configuration.created_at.isoformat(),
                    configuration.model_dump_json(),
                ),
            )
            self._connection.execute(
                "UPDATE studio_research_projects SET updated_at = ?, payload_json = ? WHERE project_id = ?",
                (project.updated_at.isoformat(), project.model_dump_json(), project.id),
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    def save_benchmark_artifact(self, artifact: ResearchBenchmarkArtifact) -> None:
        """Persist an immutable artifact; an identity can never be replaced."""
        self._connection.execute(
            "INSERT OR IGNORE INTO studio_research_benchmark_artifacts "
            "(artifact_id, cache_key, created_at, payload_json) VALUES (?, ?, ?, ?)",
            (
                artifact.artifact_id,
                artifact.identity.cache_key,
                artifact.created_at.isoformat(),
                _exact_model_json(artifact),
            ),
        )
        self._connection.commit()

    def get_benchmark_artifact(self, artifact_id: str) -> ResearchBenchmarkArtifact | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_artifacts "
            "WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchone()
        return None if row is None else ResearchBenchmarkArtifact.model_validate_json(row[0])

    def latest_benchmark_artifact_by_cache_key(
        self, cache_key: str
    ) -> ResearchBenchmarkArtifact | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_artifacts "
            "WHERE cache_key = ? ORDER BY created_at DESC LIMIT 1",
            (cache_key,),
        ).fetchone()
        return None if row is None else ResearchBenchmarkArtifact.model_validate_json(row[0])

    def list_benchmark_artifacts(self) -> list[ResearchBenchmarkArtifact]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_artifacts "
            "ORDER BY created_at DESC"
        ).fetchall()
        return [ResearchBenchmarkArtifact.model_validate_json(row[0]) for row in rows]

    def save_benchmark_job(self, job: ResearchBenchmarkJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_benchmark_jobs "
            "(job_id, updated_at, status, cache_key, payload_json) VALUES (?, ?, ?, ?, ?)",
            (job.id, job.updated_at.isoformat(), job.status,
             job.identity.cache_key, _exact_model_json(job)),
        )
        self._connection.commit()

    def get_benchmark_job(self, job_id: str) -> ResearchBenchmarkJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return None if row is None else ResearchBenchmarkJob.model_validate_json(row[0])

    def list_benchmark_jobs(self) -> list[ResearchBenchmarkJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [ResearchBenchmarkJob.model_validate_json(row[0]) for row in rows]

    def latest_benchmark_job_by_cache_key(
        self, cache_key: str, project_id: str | None = None
    ) -> ResearchBenchmarkJob | None:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_jobs "
            "WHERE cache_key = ? ORDER BY updated_at DESC",
            (cache_key,),
        ).fetchall()
        row = next(
            (
                candidate
                for candidate in rows
                if project_id is None
                or ResearchBenchmarkJob.model_validate_json(candidate[0]).request.project_id
                == project_id
            ),
            None,
        )
        return None if row is None else ResearchBenchmarkJob.model_validate_json(row[0])

    def save_benchmark_selection(self, selection: ResearchBenchmarkSelection) -> None:
        self._connection.execute(
            "INSERT INTO studio_research_benchmark_selections "
            "(selection_id, project_id, created_at, payload_json) VALUES (?, ?, ?, ?)",
            (selection.selection_id, selection.project_id, selection.created_at.isoformat(), selection.model_dump_json()),
        )
        self._connection.commit()

    def get_benchmark_selection(self, selection_id: str) -> ResearchBenchmarkSelection | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_selections WHERE selection_id = ?",
            (selection_id,),
        ).fetchone()
        return None if row is None else ResearchBenchmarkSelection.model_validate_json(row[0])

    def bind_benchmark_selection_atomic(
        self,
        selection: ResearchBenchmarkSelection,
        project: ResearchProject,
        artifacts: list[ResearchBenchmarkArtifact],
        jobs: list[ResearchBenchmarkJob],
        *,
        expected_revision: int,
    ) -> None:
        """Atomically persist benchmark records and bind their selection."""
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT payload_json FROM studio_research_projects WHERE project_id = ?",
                (project.id,),
            ).fetchone()
            if row is None:
                raise KeyError(project.id)
            current = ResearchProject.model_validate_json(row[0])
            if current.revision != expected_revision:
                raise ProjectRevisionConflictError(expected_revision, current.revision)
            if selection.project_id != project.id:
                raise ValueError("benchmark selection does not belong to project")
            if any(job.request.project_id != project.id for job in jobs):
                raise ValueError("benchmark job does not belong to project")
            for artifact in artifacts:
                self._connection.execute(
                    "INSERT OR IGNORE INTO studio_research_benchmark_artifacts "
                    "(artifact_id, cache_key, created_at, payload_json) VALUES (?, ?, ?, ?)",
                    (artifact.artifact_id, artifact.identity.cache_key,
                     artifact.created_at.isoformat(), _exact_model_json(artifact)),
                )
            for job in jobs:
                self._connection.execute(
                    "INSERT OR REPLACE INTO studio_research_benchmark_jobs "
                    "(job_id, updated_at, status, cache_key, payload_json) VALUES (?, ?, ?, ?, ?)",
                    (job.id, job.updated_at.isoformat(), job.status,
                     job.identity.cache_key, _exact_model_json(job)),
                )
            self._connection.execute(
                "INSERT OR IGNORE INTO studio_research_benchmark_selections "
                "(selection_id, project_id, created_at, payload_json) VALUES (?, ?, ?, ?)",
                (selection.selection_id, selection.project_id,
                 selection.created_at.isoformat(), selection.model_dump_json()),
            )
            self._connection.execute(
                "UPDATE studio_research_projects SET updated_at = ?, payload_json = ? WHERE project_id = ?",
                (project.updated_at.isoformat(), project.model_dump_json(), project.id),
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    def save_research_search_job(self, job: ResearchSearchJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_search_jobs "
            "(job_id, project_id, updated_at, status, cache_key, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (job.id, job.project_id, job.updated_at.isoformat(), job.status,
             job.identity.cache_key, job.model_dump_json()),
        )
        self._upsert_summary("studio_research_search_job_summaries", job)
        self._connection.commit()

    @staticmethod
    def _search_counts(job: ResearchSearchJob) -> dict[str, int]:
        """Derive honest family counts from persisted trial checkpoints."""
        statuses = [trial.status for trial in job.trials]
        return {
            "planned_trials": job.preview.generated_trial_count or len(statuses),
            "attempted_trials": sum(status in {"RUNNING", "COMPLETED", "FAILED"} for status in statuses),
            "completed_trials": sum(status == "COMPLETED" for status in statuses),
            "failed_trials": sum(status == "FAILED" for status in statuses),
            "invalid_trials": sum(status == "INVALID" for status in statuses),
            "duplicate_trials": sum(status == "DUPLICATE" for status in statuses),
            "rejected_trials": sum(status == "REJECTED" for status in statuses),
        }

    @staticmethod
    def _parse_claimed_at(value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)

    @staticmethod
    def _elapsed_seconds(job: ResearchSearchJob, now: datetime) -> int:
        if job.started_at is None:
            return job.elapsed_seconds
        end = job.completed_at if job.completed_at is not None else now
        return max(int((end - job.started_at).total_seconds()), 0)

    @staticmethod
    def _search_transition_allowed(previous: str, next_status: str) -> bool:
        if previous == next_status:
            return True
        allowed = {
            "QUEUED": {"RUNNING", "CANCELLED"},
            "RUNNING": {"RUNNING", "RESUMABLE", "CANCELLING", "CANCELLED", "COMPLETED", "FAILED"},
            "RESUMABLE": {"RUNNING", "CANCELLED", "FAILED"},
            "CANCELLING": {"CANCELLED"},
            "CANCELLED": set(),
            "COMPLETED": set(),
            "FAILED": set(),
        }
        return next_status in allowed.get(previous, set())

    def _read_search_job_in_transaction(self, job_id: str) -> ResearchSearchJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return None if row is None else ResearchSearchJob.model_validate_json(row[0])

    def _write_search_job_in_transaction(self, job: ResearchSearchJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_search_jobs "
            "(job_id, project_id, updated_at, status, cache_key, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (job.id, job.project_id, job.updated_at.isoformat(), job.status,
             job.identity.cache_key, job.model_dump_json()),
        )
        self._upsert_summary("studio_research_search_job_summaries", job)

    def claim_research_search_job(
        self,
        job_id: str,
        *,
        worker_id: str,
        now: datetime | None = None,
        lease_seconds: int = 30,
    ) -> ResearchSearchJob | None:
        """Atomically acquire one resumable search job lease.

        A live RUNNING lease is never stolen. Rows written by older builds (or
        a crashed worker whose lease expired) remain reclaimable, while
        CANCELLING and every terminal state are intentionally unclaimable.
        """
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_job_in_transaction(job_id)
            if current is None:
                self._connection.commit()
                return None
            if current.status in {"CANCELLING", "CANCELLED", "COMPLETED", "FAILED"}:
                self._connection.commit()
                return None
            claimed_at = self._parse_claimed_at(current.claimed_at)
            same_worker = current.worker_id == worker_id
            stale = claimed_at is None or now - claimed_at >= timedelta(seconds=lease_seconds)
            if current.status == "RUNNING" and not same_worker and not stale:
                self._connection.commit()
                return None
            claimed = current.model_copy(update={
                "status": "RUNNING",
                "started_at": current.started_at or now,
                "updated_at": now,
                "last_activity_at": now,
                "activity_state": "ACTIVE",
                "worker_id": worker_id,
                "claimed_at": now,
                "phase": "ADMITTING",
                "progress": max(current.progress, 5),
                "error": None,
                "checkpoint": "dependencies-verified",
            })
            claimed = claimed.model_copy(update=self._search_counts(claimed))
            self._write_search_job_in_transaction(claimed)
            self._connection.commit()
            return claimed
        except Exception:
            self._connection.rollback()
            raise

    def claim_research_search_trial(
        self,
        job_id: str,
        ordinal: int,
        *,
        worker_id: str,
        now: datetime | None = None,
    ) -> ResearchSearchJob | None:
        """Claim one pending/unsealed trial under the owning job lease."""
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_job_in_transaction(job_id)
            if (
                current is None
                or current.status != "RUNNING"
                or current.worker_id != worker_id
                or ordinal < 0
                or ordinal >= len(current.trials)
            ):
                self._connection.commit()
                return None
            trial = current.trials[ordinal]
            if trial.status in {"COMPLETED", "FAILED", "INVALID", "DUPLICATE"}:
                self._connection.commit()
                return None
            trials = list(current.trials)
            trials[ordinal] = trial.model_copy(update={"status": "RUNNING", "error": None})
            planned_count = max(1, current.preview.generated_trial_count or len(trials))
            claimed = current.model_copy(update={
                "updated_at": now,
                "last_activity_at": now,
                "activity_state": "ACTIVE",
                "checkpoint": f"trial-{ordinal}-started",
                "phase": "REPLAYING",
                "progress": max(
                    current.progress,
                    min(99, 10 + int(80 * ordinal / planned_count)),
                ),
                "trials": trials,
            })
            claimed = claimed.model_copy(update=self._search_counts(claimed))
            self._write_search_job_in_transaction(claimed)
            self._connection.commit()
            return claimed
        except Exception:
            self._connection.rollback()
            raise

    def heartbeat_research_search_job(
        self,
        job_id: str,
        *,
        worker_id: str,
        work_completed: int,
        work_total: int,
        phase: str,
        checkpoint: str,
        work_unit: str = "one_minute_bars",
        now: datetime | None = None,
    ) -> ResearchSearchJob | None:
        """Persist truthful in-flight work and renew the owning worker lease."""
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_job_in_transaction(job_id)
            if current is None or current.worker_id != worker_id:
                self._connection.commit()
                return None
            if current.status not in {"RUNNING", "CANCELLING"}:
                self._connection.commit()
                return current

            total = max(current.work_total, work_total, 0)
            completed = min(max(current.work_completed, work_completed, 0), total)
            elapsed = self._elapsed_seconds(current, now)
            rate = (
                completed / elapsed
                if completed > 0 and elapsed > 0
                else current.work_rate_per_second
            )
            remaining = total - completed
            eta = (
                math.ceil(remaining / rate)
                if rate is not None and rate > 0 and remaining > 0
                else 0
                if rate is not None and rate > 0
                else None
            )
            derived_progress = (
                10 + int(80 * completed / total)
                if total > 0
                else current.progress
            )
            activity_state = (
                "SLOW"
                if eta is not None and eta >= 300
                else "ACTIVE"
            )
            updated = current.model_copy(update={
                "updated_at": now,
                "last_activity_at": now,
                "activity_state": activity_state,
                "elapsed_seconds": elapsed,
                "checkpoint": checkpoint,
                "phase": phase,
                "progress": max(current.progress, min(99, derived_progress)),
                "work_completed": completed,
                "work_total": total,
                "work_unit": work_unit,
                "work_rate_per_second": rate,
                "estimated_remaining_seconds": eta,
                "claimed_at": now,
            })
            self._write_search_job_in_transaction(updated)
            self._connection.commit()
            return updated
        except Exception:
            self._connection.rollback()
            raise

    def seal_research_search_trial(
        self,
        job_id: str,
        ordinal: int,
        trial: Any,
        *,
        worker_id: str,
        now: datetime | None = None,
    ) -> ResearchSearchJob | None:
        """Seal a trial and atomically honour a concurrent cancellation."""
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_job_in_transaction(job_id)
            if (
                current is None
                or current.worker_id != worker_id
                or ordinal < 0
                or ordinal >= len(current.trials)
            ):
                self._connection.commit()
                return None
            trials = list(current.trials)
            # A terminal checkpoint is immutable. A stale worker can therefore
            # never overwrite a completed trial after a restart/reattachment.
            if trials[ordinal].status in {"COMPLETED", "FAILED", "INVALID", "DUPLICATE"}:
                self._connection.commit()
                return current
            trials[ordinal] = trial
            counts = self._search_counts(current.model_copy(update={"trials": trials}))
            cancelling = current.status == "CANCELLING"
            planned_count = max(1, counts["planned_trials"])
            sealed_count = sum(
                item.status in {"COMPLETED", "FAILED", "INVALID", "DUPLICATE"}
                for item in trials
            )
            updated = current.model_copy(update={
                **counts,
                "trials": trials,
                "updated_at": now,
                "last_activity_at": now,
                "activity_state": "TERMINAL" if cancelling else "ACTIVE",
                "elapsed_seconds": self._elapsed_seconds(current, now),
                "checkpoint": f"trial-{ordinal}-sealed",
                "phase": "CANCELLED" if cancelling else "EXECUTING",
                "status": "CANCELLED" if cancelling else "RUNNING",
                "progress": min(
                    current.progress,
                    99,
                ) if cancelling else max(
                    current.progress,
                    min(99, 10 + int(80 * sealed_count / planned_count)),
                ),
                "completed_at": now if cancelling else current.completed_at,
                "estimated_remaining_seconds": None if cancelling else current.estimated_remaining_seconds,
                "winner_eligible": False,
                "worker_id": None if cancelling else worker_id,
                "claimed_at": None if cancelling else current.claimed_at,
            })
            self._write_search_job_in_transaction(updated)
            self._connection.commit()
            return updated
        except Exception:
            self._connection.rollback()
            raise

    def finalize_research_search_job(
        self,
        job_id: str,
        *,
        worker_id: str,
        cancelled: bool = False,
        now: datetime | None = None,
    ) -> ResearchSearchJob | None:
        """Seal a family only if the caller still owns its durable lease."""
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_job_in_transaction(job_id)
            if current is None or current.worker_id != worker_id:
                self._connection.commit()
                return current
            counts = self._search_counts(current)
            should_cancel = cancelled or current.status == "CANCELLING"
            status = "CANCELLED" if should_cancel else "COMPLETED"
            updated = current.model_copy(update={
                **counts,
                "status": status,
                "phase": "CANCELLED" if should_cancel else "SEALED",
                "progress": min(current.progress, 99) if should_cancel else 100,
                "completed_at": now,
                "updated_at": now,
                "last_activity_at": now,
                "activity_state": "TERMINAL",
                "elapsed_seconds": self._elapsed_seconds(current, now),
                "work_completed": current.work_completed,
                "estimated_remaining_seconds": (
                    0
                    if not should_cancel
                    and current.work_total > 0
                    and current.work_completed >= current.work_total
                    else None
                ),
                "checkpoint": "cancelled" if should_cancel else "search-family-sealed",
                "winner_eligible": False if should_cancel else (
                    counts["completed_trials"] == counts["planned_trials"]
                    and counts["failed_trials"] == counts["invalid_trials"] == counts["duplicate_trials"] == counts["rejected_trials"] == 0
                ),
                "worker_id": None,
                "claimed_at": None,
            })
            self._write_search_job_in_transaction(updated)
            self._connection.commit()
            return updated
        except Exception:
            self._connection.rollback()
            raise

    def cancel_research_search_job(self, job_id: str, *, now: datetime | None = None) -> ResearchSearchJob | None:
        """Request cancellation with one idempotent durable transition."""
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_job_in_transaction(job_id)
            if current is None:
                self._connection.commit()
                return None
            if current.status in {"COMPLETED", "CANCELLED", "FAILED", "CANCELLING"}:
                self._connection.commit()
                return current
            immediate = current.status in {"QUEUED", "RESUMABLE"}
            updated = current.model_copy(update={
                "status": "CANCELLED" if immediate else "CANCELLING",
                "phase": "CANCELLED" if immediate else "CANCELLING",
                "checkpoint": "cancelled" if immediate else "cancellation-requested",
                "updated_at": now,
                "last_activity_at": now,
                "activity_state": "TERMINAL" if immediate else "ACTIVE",
                "elapsed_seconds": self._elapsed_seconds(current, now),
                "completed_at": now if immediate else current.completed_at,
                "winner_eligible": False,
                "worker_id": None if immediate else current.worker_id,
                "claimed_at": None if immediate else current.claimed_at,
            })
            updated = updated.model_copy(update=self._search_counts(updated))
            self._write_search_job_in_transaction(updated)
            self._connection.commit()
            return updated
        except Exception:
            self._connection.rollback()
            raise

    def finalize_cancelling_research_search_job(
        self, job_id: str, *, now: datetime | None = None
    ) -> ResearchSearchJob | None:
        """Finalize a persisted cancellation without acquiring execution."""
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_job_in_transaction(job_id)
            if current is None:
                self._connection.commit()
                return None
            if current.status != "CANCELLING":
                self._connection.commit()
                return current
            updated = current.model_copy(update={
                **self._search_counts(current),
                "status": "CANCELLED",
                "phase": "CANCELLED",
                "checkpoint": "cancelled",
                "completed_at": current.completed_at or now,
                "updated_at": now,
                "last_activity_at": now,
                "activity_state": "TERMINAL",
                "elapsed_seconds": self._elapsed_seconds(current, now),
                "winner_eligible": False,
                "worker_id": None,
                "claimed_at": None,
            })
            self._write_search_job_in_transaction(updated)
            self._connection.commit()
            return updated
        except Exception:
            self._connection.rollback()
            raise

    def refresh_research_search_job_counts(
        self, job_id: str, *, now: datetime | None = None
    ) -> ResearchSearchJob | None:
        """Reconcile materialized count fields with the trial ledger."""
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_job_in_transaction(job_id)
            if current is None:
                self._connection.commit()
                return None
            updated = current.model_copy(update={
                **self._search_counts(current),
                "updated_at": now,
            })
            self._write_search_job_in_transaction(updated)
            self._connection.commit()
            return updated
        except Exception:
            self._connection.rollback()
            raise

    def transition_research_search_job(
        self,
        job_id: str,
        *,
        status: str,
        updates: dict[str, Any] | None = None,
        worker_id: str | None = None,
        now: datetime | None = None,
    ) -> ResearchSearchJob | None:
        """Apply one policy-checked state transition atomically."""
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_job_in_transaction(job_id)
            if current is None or (worker_id is not None and current.worker_id != worker_id):
                self._connection.commit()
                return None
            if not self._search_transition_allowed(current.status, status):
                self._connection.commit()
                raise ValueError(f"invalid research-search transition {current.status} -> {status}")
            merged = current.model_copy(update={
                **(updates or {}),
                "status": status,
                "updated_at": now,
                "last_activity_at": now,
                "activity_state": (
                    "TERMINAL"
                    if status in {"CANCELLED", "COMPLETED", "FAILED"}
                    else "ACTIVE"
                    if status == "RUNNING"
                    else "RESUMABLE"
                    if status == "RESUMABLE"
                    else "QUEUED"
                ),
            })
            merged = merged.model_copy(update=self._search_counts(merged))
            self._write_search_job_in_transaction(merged)
            self._connection.commit()
            return merged
        except Exception:
            self._connection.rollback()
            raise

    def get_research_search_job(self, job_id: str) -> ResearchSearchJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return None if row is None else ResearchSearchJob.model_validate_json(row[0])

    def list_research_search_jobs(self, project_id: str | None = None) -> list[ResearchSearchJob]:
        if project_id is None:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_search_jobs ORDER BY updated_at DESC"
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_search_jobs "
                "WHERE project_id = ? ORDER BY updated_at DESC",
                (project_id,),
            ).fetchall()
        return [ResearchSearchJob.model_validate_json(row[0]) for row in rows]

    def iter_research_search_jobs(
        self, project_id: str | None = None
    ) -> Iterator[ResearchSearchJob]:
        """Yield full search jobs one at a time for evidence projections."""
        if project_id is None:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_search_jobs "
                "ORDER BY updated_at DESC"
            )
        else:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_search_jobs "
                "WHERE project_id = ? ORDER BY updated_at DESC",
                (project_id,),
            )
        for (payload,) in rows:
            yield ResearchSearchJob.model_validate_json(payload)

    def list_research_search_job_summaries(
        self, project_id: str | None = None
    ) -> list[ResearchSearchJob]:
        """List search jobs without embedding their immutable replay evidence."""
        return self._list_summaries(
            "studio_research_search_jobs",
            "studio_research_search_job_summaries",
            ResearchSearchJob,
            project_id=project_id,
            migrate=_strip_research_search_trial_results,
        )

    def list_research_search_job_statuses(self) -> list[tuple[str, str]]:
        """Read restart decisions from indexed lifecycle columns only."""
        rows = self._connection.execute(
            "SELECT job_id, status FROM studio_research_search_jobs "
            "ORDER BY updated_at DESC"
        ).fetchall()
        return [(str(job_id), str(status)) for job_id, status in rows]

    def research_results_catalogue_token(self, project_id: str) -> str:
        """Return a cheap token that changes whenever project results change."""
        search_rows = self._connection.execute(
            "SELECT job_id, updated_at, status FROM studio_research_search_jobs "
            "WHERE project_id = ? ORDER BY job_id",
            (project_id,),
        ).fetchall()
        benchmark_rows = self._connection.execute(
            "SELECT job_id, updated_at, status FROM studio_research_benchmark_jobs "
            "ORDER BY job_id"
        ).fetchall()
        return json.dumps(
            {
                "project": project_id,
                "search": search_rows,
                "benchmarks": benchmark_rows,
            },
            separators=(",", ":"),
        )

    def get_research_results_catalogue_cache(
        self, project_id: str, source_token: str
    ) -> str | None:
        row = self._connection.execute(
            "SELECT source_token, payload_json FROM studio_research_results_catalogues "
            "WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        if row is None or row[0] != source_token:
            return None
        return str(row[1])

    def save_research_results_catalogue_cache(
        self, project_id: str, source_token: str, payload_json: str
    ) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_results_catalogues "
            "(project_id, source_token, payload_json) VALUES (?, ?, ?)",
            (project_id, source_token, payload_json),
        )
        self._connection.commit()

    def get_research_selected_result_projection(
        self, project_id: str, projection_key: str
    ) -> str | None:
        """Read one compact immutable result projection without its source blob."""
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_selected_result_projections "
            "WHERE project_id = ? AND projection_key = ?",
            (project_id, projection_key),
        ).fetchone()
        return None if row is None else str(row[0])

    def save_research_selected_result_projection(
        self,
        project_id: str,
        job_id: str,
        result_id: str,
        projection_key: str,
        payload_json: str,
    ) -> None:
        """Persist a compact view of an already-sealed immutable result."""
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_selected_result_projections "
            "(projection_key, project_id, job_id, result_id, payload_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (projection_key, project_id, job_id, result_id, payload_json),
        )
        self._connection.commit()

    def latest_research_search_job_by_cache_key(
        self, cache_key: str, project_id: str | None = None
    ) -> ResearchSearchJob | None:
        if project_id is None:
            row = self._connection.execute(
                "SELECT payload_json FROM studio_research_search_jobs "
                "WHERE cache_key = ? ORDER BY updated_at DESC LIMIT 1",
                (cache_key,),
            ).fetchone()
        else:
            row = self._connection.execute(
                "SELECT payload_json FROM studio_research_search_jobs "
                "WHERE cache_key = ? AND project_id = ? ORDER BY updated_at DESC LIMIT 1",
                (cache_key, project_id),
            ).fetchone()
        return None if row is None else ResearchSearchJob.model_validate_json(row[0])

    def bind_research_search_job_atomic(
        self,
        job: ResearchSearchJob,
        project: ResearchProject,
        *,
        expected_revision: int,
    ) -> None:
        """Persist a search job and its project reference in one transaction."""
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT payload_json FROM studio_research_projects WHERE project_id = ?",
                (project.id,),
            ).fetchone()
            if row is None:
                raise KeyError(project.id)
            current = ResearchProject.model_validate_json(row[0])
            if current.revision != expected_revision:
                raise ProjectRevisionConflictError(expected_revision, current.revision)
            if job.project_id != project.id:
                raise ValueError("research search job does not belong to project")
            self._connection.execute(
                "INSERT OR REPLACE INTO studio_research_search_jobs "
                "(job_id, project_id, updated_at, status, cache_key, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (job.id, job.project_id, job.updated_at.isoformat(), job.status,
                 job.identity.cache_key, job.model_dump_json()),
            )
            self._upsert_summary("studio_research_search_job_summaries", job)
            self._connection.execute(
                "UPDATE studio_research_projects SET updated_at = ?, payload_json = ? "
                "WHERE project_id = ?",
                (project.updated_at.isoformat(), project.model_dump_json(), project.id),
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    def save_experiments_job(self, job: ExperimentsJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_experiments_jobs "
            "(job_id, updated_at, status, run_kind, cache_key, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                job.id,
                job.updated_at.isoformat(),
                job.status,
                job.run_kind,
                job.identity.cache_key,
                job.model_dump_json(),
            ),
        )
        self._upsert_summary("studio_experiments_job_summaries", job)
        self._connection.commit()

    def get_experiments_job(self, job_id: str) -> ExperimentsJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_experiments_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return (
            None if row is None else ExperimentsJob.model_validate(json.loads(row[0]))
        )

    def list_experiments_jobs(self) -> list[ExperimentsJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_experiments_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [ExperimentsJob.model_validate(json.loads(row[0])) for row in rows]

    def list_experiments_job_summaries(self) -> list[ExperimentsJob]:
        """List experiments jobs without their heavy ``result`` payloads.

        The list/reattach view only needs status, identity, progress and
        timing metadata. A completed experiment's ``result`` embeds the full
        per-bar adaptive evidence (hundreds of thousands of epoch/recenter
        records, ~200 MB), so returning every job's full result freezes the
        browser on load. Summaries live in a separate table (legacy jobs are
        backfilled lazily on first read) so no list call ever reads the
        oversized blob. Full evidence is fetched on demand per job via
        :meth:`get_experiments_job`.
        """
        return self._list_summaries(
            "studio_experiments_jobs",
            "studio_experiments_job_summaries",
            ExperimentsJob,
        )

    def _list_summaries(
        self,
        table: str,
        summary_table: str,
        model: Any,
        *,
        migrate: Any | None = None,
        project_id: str | None = None,
    ) -> list[Any]:
        scope = " AND m.project_id = ?" if project_id is not None else ""
        scope_params = (project_id,) if project_id is not None else ()
        missing = self._connection.execute(
            f"SELECT m.job_id FROM {table} m "
            f"LEFT JOIN {summary_table} s ON m.job_id = s.job_id "
            f"WHERE s.job_id IS NULL{scope}",
            scope_params,
        ).fetchall()
        for (job_id,) in missing:
            payload_row = self._connection.execute(
                f"SELECT payload_json FROM {table} WHERE job_id = ?", (job_id,)
            ).fetchone()
            if payload_row is None:
                continue
            summary = _load_job_summary(model, payload_row[0], migrate=migrate)
            self._connection.execute(
                f"INSERT OR REPLACE INTO {summary_table} VALUES (?, ?, ?)",
                (job_id, summary.updated_at.isoformat(), summary.model_dump_json()),
            )
        if missing:
            self._connection.commit()
        join = f" JOIN {table} m ON m.job_id = s.job_id" if project_id is not None else ""
        scope = " WHERE m.project_id = ?" if project_id is not None else ""
        rows = self._connection.execute(
            f"SELECT s.summary_json FROM {summary_table} s{join}{scope} "
            "ORDER BY s.updated_at DESC",
            scope_params,
        ).fetchall()
        return [model.model_validate_json(row[0]) for row in rows]

    def latest_experiments_job_by_cache_key(
        self, cache_key: str
    ) -> ExperimentsJob | None:
        row = self._connection.execute(
            """
            SELECT payload_json
            FROM studio_experiments_jobs
            WHERE cache_key = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (cache_key,),
        ).fetchone()
        return (
            None if row is None else ExperimentsJob.model_validate(json.loads(row[0]))
        )

    def save_panel_robustness_job(self, job: PanelRobustnessJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_panel_robustness_jobs VALUES (?, ?, ?, ?, ?)",
            (
                job.id,
                job.updated_at.isoformat(),
                job.status,
                job.identity.cache_key,
                job.model_dump_json(),
            ),
        )
        self._connection.commit()

    def get_panel_robustness_job(self, job_id: str) -> PanelRobustnessJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_panel_robustness_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return (
            None
            if row is None
            else PanelRobustnessJob.model_validate(json.loads(row[0]))
        )

    def list_panel_robustness_jobs(self) -> list[PanelRobustnessJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_panel_robustness_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [PanelRobustnessJob.model_validate(json.loads(row[0])) for row in rows]

    def latest_panel_robustness_job_by_cache_key(
        self, cache_key: str
    ) -> PanelRobustnessJob | None:
        row = self._connection.execute(
            """
            SELECT payload_json
            FROM studio_panel_robustness_jobs
            WHERE cache_key = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (cache_key,),
        ).fetchone()
        return (
            None
            if row is None
            else PanelRobustnessJob.model_validate(json.loads(row[0]))
        )

    def save_gridlab_run_job(self, job: GridLabRunJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_gridlab_run_jobs "
            "(job_id, updated_at, status, cache_key, payload_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                job.id,
                job.updated_at.isoformat(),
                job.status,
                job.identity.cache_key,
                job.model_dump_json(),
            ),
        )
        self._upsert_summary("studio_gridlab_run_job_summaries", job)
        self._connection.commit()

    def _upsert_summary(self, table: str, job: Any) -> None:
        self._connection.execute(
            f"INSERT OR REPLACE INTO {table} VALUES (?, ?, ?)",
            (job.id, job.updated_at.isoformat(), _summary_json(job)),
        )

    def get_gridlab_run_job(self, job_id: str) -> GridLabRunJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_gridlab_run_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return (
            None
            if row is None
            else GridLabRunJob.model_validate(
                _migrate_gridlab_run_job_payload(json.loads(row[0]))
            )
        )

    def list_gridlab_run_jobs(self) -> list[GridLabRunJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_gridlab_run_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [
            GridLabRunJob.model_validate(
                _migrate_gridlab_run_job_payload(json.loads(row[0]))
            )
            for row in rows
        ]

    def list_gridlab_run_job_summaries(self) -> list[GridLabRunJob]:
        """List Grid Lab run jobs without their heavy ``result`` evidence.

        A completed Grid Lab run's ``result`` embeds full per-bar adaptive
        evidence (~20 MB each), so listing every job's full result makes the
        boot response over 100 MB and freezes the browser. Summaries live in a
        separate table (legacy jobs backfilled lazily); full evidence is
        fetched on demand per job via :meth:`get_gridlab_run_job`.
        """
        return self._list_summaries(
            "studio_gridlab_run_jobs",
            "studio_gridlab_run_job_summaries",
            GridLabRunJob,
            migrate=_migrate_gridlab_run_job_payload,
        )

    def latest_gridlab_run_job_by_cache_key(
        self, cache_key: str
    ) -> GridLabRunJob | None:
        row = self._connection.execute(
            """
            SELECT payload_json
            FROM studio_gridlab_run_jobs
            WHERE cache_key = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (cache_key,),
        ).fetchone()
        return (
            None
            if row is None
            else GridLabRunJob.model_validate(
                _migrate_gridlab_run_job_payload(json.loads(row[0]))
            )
        )

    def save_archive_job(self, job: ArchiveSyncJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_archive_sync_jobs VALUES (?, ?, ?)",
            (job.id, job.updated_at.isoformat(), job.model_dump_json()),
        )
        self._connection.commit()

    def create_or_reuse_archive_job_atomic(
        self, job: ArchiveSyncJob
    ) -> tuple[ArchiveSyncJob, bool]:
        """Insert one acquisition or reuse its applicable active job atomically.

        ``BEGIN IMMEDIATE`` makes the list-and-insert decision safe across
        multiple Studio worker processes, not only threads in one process.
        The boolean reports whether ``job`` was newly inserted.
        """
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_archive_sync_jobs"
            ).fetchall()
            jobs = [ArchiveSyncJob.model_validate(json.loads(row[0])) for row in rows]
            active = [
                existing
                for existing in jobs
                if existing.status in {"QUEUED", "RUNNING", "CANCELLING"}
            ]
            reusable = next(
                (
                    existing
                    for existing in active
                    if existing.scope == "all"
                    or (job.scope == "symbol" and existing.symbol == job.symbol)
                ),
                None,
            )
            if reusable is not None:
                self._connection.commit()
                return reusable, False
            if active:
                active_target = active[0].symbol or "all symbols"
                raise ArchiveJobOverlapError(
                    f"An archive acquisition for {active_target} is already active. "
                    "Wait for or cancel that job before starting another download."
                )
            self._connection.execute(
                "INSERT INTO studio_archive_sync_jobs VALUES (?, ?, ?)",
                (job.id, job.updated_at.isoformat(), job.model_dump_json()),
            )
            self._connection.commit()
            return job, True
        except Exception:
            self._connection.rollback()
            raise

    def update_archive_job_atomic(
        self, job_id: str, *, updates: dict[str, object]
    ) -> ArchiveSyncJob | None:
        """Apply a lifecycle update without overwriting a concurrent cancel."""
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT payload_json FROM studio_archive_sync_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                self._connection.commit()
                return None
            current = ArchiveSyncJob.model_validate(json.loads(row[0]))
            requested_status = updates.get("status")
            if current.status in {"COMPLETED", "FAILED", "CANCELLED"}:
                self._connection.commit()
                return current
            effective = dict(updates)
            if current.status == "CANCELLING":
                if requested_status == "RUNNING":
                    self._connection.commit()
                    return current
                if requested_status in {"COMPLETED", "FAILED", "CANCELLED"}:
                    effective.update(status="CANCELLED", phase="CANCELLED", error=None)
            updated = current.model_copy(update=effective)
            self._connection.execute(
                "UPDATE studio_archive_sync_jobs SET updated_at = ?, payload_json = ? "
                "WHERE job_id = ?",
                (updated.updated_at.isoformat(), updated.model_dump_json(), job_id),
            )
            self._connection.commit()
            return updated
        except Exception:
            self._connection.rollback()
            raise

    def get_archive_job(self, job_id: str) -> ArchiveSyncJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_archive_sync_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return (
            None if row is None else ArchiveSyncJob.model_validate(json.loads(row[0]))
        )

    def list_archive_jobs(self) -> list[ArchiveSyncJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_archive_sync_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [ArchiveSyncJob.model_validate(json.loads(row[0])) for row in rows]

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> SqliteStudioRunStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


def studio_run_store() -> Iterator[SqliteStudioRunStore]:
    """Provide one short-lived connection to the configured local research store."""
    configured = os.environ.get("GRIDLAB_STUDIO_DATABASE")
    path = Path(configured) if configured else DEFAULT_DATABASE
    with SqliteStudioRunStore(path) as store:
        yield store


def _migrate_gridlab_run_job_payload(payload: Any) -> Any:
    if isinstance(payload, dict):
        migrated = {
            key: _migrate_gridlab_run_job_payload(value)
            for key, value in payload.items()
        }
        gates = migrated.get("gates")
        if isinstance(gates, dict):
            gate_schema_version = gates.get("schema_version")
            if gate_schema_version in {"regime-gates/v1", "regime-gates/v2"} or any(
                old_key in gates
                for old_key in (
                    "persistence_epochs",
                    "minimum_epoch_age_epochs",
                    "cooldown_epochs",
                    "material_change_frac",
                )
            ):
                gates = dict(gates)
                if "persistence_epochs" in gates:
                    gates["persistence_bars"] = gates.pop("persistence_epochs")
                if "minimum_epoch_age_epochs" in gates:
                    gates["minimum_epoch_age_bars"] = gates.pop(
                        "minimum_epoch_age_epochs"
                    )
                if "cooldown_epochs" in gates:
                    gates["cooldown_bars"] = gates.pop("cooldown_epochs")
                if "material_change_frac" in gates:
                    material_change_frac = gates.pop("material_change_frac")
                    gates.setdefault("minimum_center_shift_atr", material_change_frac)
                    gates.setdefault(
                        "minimum_range_width_change_fraction", material_change_frac
                    )
                gates.setdefault("minimum_center_shift_atr", 0.5)
                gates.setdefault("minimum_range_width_change_fraction", 0.1)
                gates["schema_version"] = "regime-gates/v3"
                migrated["gates"] = gates
        indicators = migrated.get("indicators")
        if isinstance(indicators, dict):
            indicator_schema_version = indicators.get("schema_version")
            if indicator_schema_version == "regime-indicators/v1" or any(
                old_key in indicators for old_key in ("ema_period", "ema_slope_period")
            ):
                indicators = dict(indicators)
                ema_period = indicators.pop("ema_period", None)
                ema_slope_period = indicators.pop("ema_slope_period", None)
                if "fast_ema_period" not in indicators and ema_period is not None:
                    indicators["fast_ema_period"] = ema_period
                if "slow_ema_period" not in indicators and ema_period is not None:
                    indicators["slow_ema_period"] = ema_period * 2
                if (
                    "ema_slope_lookback" not in indicators
                    and ema_slope_period is not None
                ):
                    indicators["ema_slope_lookback"] = ema_slope_period
                indicators.setdefault("rsi_trend_up_threshold", 60.0)
                indicators.setdefault("rsi_trend_down_threshold", 40.0)
                indicators.setdefault("adx_trend_enter_threshold", 25.0)
                indicators.setdefault("adx_trend_exit_threshold", 20.0)
                indicators.setdefault("high_volatility_enter_percentile", 0.8)
                indicators.setdefault("high_volatility_exit_percentile", 0.65)
                indicators.setdefault("high_volatility_atr_pct_threshold", 0.01)
                indicators["schema_version"] = "regime-indicators/v2"
                migrated["indicators"] = indicators
        regime = migrated.get("regime")
        if isinstance(regime, dict):
            regime_schema_version = regime.get("schema_version")
            if (
                regime_schema_version == "regime-adaptation-config/v1"
                or "range_lookback_bars" not in regime
            ):
                regime = dict(regime)
                regime.setdefault("range_lookback_bars", 100)
                regime["schema_version"] = "regime-adaptation-config/v2"
                migrated["regime"] = regime
        if "persistence_required" in migrated:
            migrated["persistence_bars_required"] = migrated.pop("persistence_required")
        return migrated
    if isinstance(payload, list):
        return [_migrate_gridlab_run_job_payload(item) for item in payload]
    return payload


def _summary_json(job: Any) -> str:
    """Serialize a job with its heavy ``result`` dropped, for the list view."""
    if isinstance(job, ResearchSearchJob):
        return job.model_copy(update={
            "trials": [trial.model_copy(update={"result": None}) for trial in job.trials]
        }).model_dump_json()
    return job.model_copy(update={"result": None}).model_dump_json()


def _strip_research_search_trial_results(data: Any) -> Any:
    """Drop nested search evidence while backfilling legacy summary rows."""
    if isinstance(data, dict):
        for trial in data.get("trials", []):
            if isinstance(trial, dict):
                trial["result"] = None
    return data


def _load_job_summary(model: Any, payload: str, *, migrate: Any | None = None) -> Any:
    """Validate a job payload with its heavy ``result`` dropped.

    Skips both the ~200 MB per-bar evidence in the response and the expensive
    Pydantic construction of hundreds of thousands of nested evidence models,
    which is what makes the durable job-list endpoints slow on boot. Callers
    that need full evidence use the per-job detail loaders instead.
    """
    data = json.loads(payload)
    if migrate is not None:
        data = migrate(data)
    if isinstance(data, dict):
        data["result"] = None
    return model.model_validate(data)
