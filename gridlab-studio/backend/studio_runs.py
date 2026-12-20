"""Durable repository for typed Studio backtest resources."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import TracebackType
from typing import Any, Callable, Literal, cast

from backend.schemas import (
    ArchiveSyncJob,
    GridLabRunJob,
    ExperimentsJob,
    PanelRobustnessJob,
    Ticket16CandidateEvidenceJob,
    ResearchJob,
    ResearchProject,
    ResearchProjectStep,
    ResearchDataSelection,
    ResearchConfigurationRecord,
    ResearchBenchmarkArtifact,
    ResearchBenchmarkJob,
    ResearchBenchmarkSelection,
    ResearchDurableJobSummary,
    ResearchDurableJobSummaryResponse,
    ResearchSearchJob,
    ResearchSearchJobLifecycle,
    RESEARCH_SEARCH_MAX_ATTEMPTS,
    ResearchSearchFailureKind,
    ResearchSearchTrial,
    ResearchSearchTerminalSummary,
    ResearchSearchWorkerHistoryEntry,
    StudioBacktestRun,
    StudioJobCapacity,
)
from backend.research_error_catalog import research_api_error_detail
from backend.research_artifacts import (
    ARTIFACT_IDENTITY_SECTIONS,
    ARTIFACT_SECTIONS,
    LEGACY_RESULT_COMPATIBILITY_POLICY,
    LEGACY_RESULT_SCHEMA_IDENTITY,
    ResultArtifactIntegrityError,
    RESULT_ARTIFACT_SCHEMA,
    SHARED_MARKET_RESULT_ARTIFACT_SCHEMA,
    artifact_trial_fields,
    artifact_manifest_identity,
    build_artifact_record,
    canonical_json,
    compact_result_summary,
    decompress_json,
    exact_bar_manifest_identity,
    is_shared_market_artifact_schema,
    result_identity,
    shared_market_storage_version,
    verify_artifact_record,
)
from backend.research_shared_market_bars import (
    decode_shared_market_chunk,
    expand_shared_exact_bar_chunk,
    prepare_shared_market_artifact_record,
)
from backend.research_timing import ResearchTimingRecorder


_SEARCH_LIFECYCLE_TABLE = "studio_research_search_job_lifecycle"
_SEARCH_TRIAL_LEDGER_TABLE = "studio_research_search_job_trials"
_SEARCH_TRIAL_LEDGER_SCHEMA_VERSION = "research-search-trial-ledger/v1"
_SEARCH_TRIAL_LEDGER_MIGRATION_ID = "ticket-159-research-search-trial-ledger-v1"
_SEARCH_TRIAL_LEDGER_MIGRATION_CHECKSUM = (
    "sha256:"
    + hashlib.sha256(
        b"ticket-159-research-search-trial-ledger-v1:normalized-trial-rows"
    ).hexdigest()
)
_SEARCH_LIFECYCLE_SCHEMA_VERSION = "research-search-lifecycle/v1"
_SEARCH_LIFECYCLE_MIGRATION_ID = "ticket-72-research-search-lifecycle-v1"
_SEARCH_LIFECYCLE_MIGRATION_CHECKSUM = (
    "sha256:"
    + hashlib.sha256(
        b"ticket-72-research-search-lifecycle-v1:additive-lifecycle-table"
    ).hexdigest()
)
_SEARCH_PARALLEL_SCHEMA_VERSION = "research-search-process-parallel/v1"
_SEARCH_PARALLEL_MIGRATION_ID = "ticket-76-research-search-process-parallel-v1"
_SEARCH_PARALLEL_MIGRATION_CHECKSUM = (
    "sha256:"
    + hashlib.sha256(
        b"ticket-76-research-search-process-parallel-v1:bounded-spawn-pool"
    ).hexdigest()
)
_SEARCH_ARTIFACT_SCHEMA_VERSION = "research-trial-artifact/v1"
_SEARCH_ARTIFACT_MIGRATION_ID = "ticket-73-research-trial-artifacts-v1"
_SEARCH_ARTIFACT_MIGRATION_CHECKSUM = (
    "sha256:"
    + hashlib.sha256(
        b"ticket-73-research-trial-artifacts-v1:immutable-partitioned-results"
    ).hexdigest()
)
_SEARCH_ARTIFACT_IDENTITY_MIGRATION_ID = "ticket-88-research-artifact-identity-v1"
_SEARCH_ARTIFACT_IDENTITY_SCHEMA_VERSION = "research-trial-artifact-identity/v1"
_SEARCH_ARTIFACT_IDENTITY_MIGRATION_CHECKSUM = (
    "sha256:"
    + hashlib.sha256(
        b"ticket-88-research-artifact-identity-v1:manifest-identity-columns"
    ).hexdigest()
)
_SEARCH_CONTRACT_SCHEMA_VERSION = "research-search-result-contract/v1"
_SEARCH_CONTRACT_MIGRATION_ID = "ticket-74-contract-embedded-results-v1"
_SEARCH_CONTRACT_MIGRATION_CHECKSUM = (
    "sha256:"
    + hashlib.sha256(
        b"ticket-74-contract-embedded-results-v1:preserve-verify-compact"
    ).hexdigest()
)
_SCHEMA_MIGRATIONS_TABLE = "studio_schema_migrations"
_SCHEMA_MIGRATION_COLUMNS = (
    "migration_id",
    "sequence",
    "source_version",
    "target_version",
    "checksum",
    "applied_at",
)
_SEARCH_LIFECYCLE_COLUMNS: tuple[str, ...] = (
    "job_id",
    "project_id",
    "created_at",
    "updated_at",
    "status",
    "phase",
    "checkpoint",
    "worker_id",
    "claimed_at",
    "started_at",
    "completed_at",
    "last_activity_at",
    "elapsed_seconds",
    "activity_state",
    "work_completed",
    "work_total",
    "work_unit",
    "work_rate_per_second",
    "estimated_remaining_seconds",
    "progress",
    "attempted_trials",
    "completed_trials",
    "failed_trials",
    "planned_trials",
    "invalid_trials",
    "duplicate_trials",
    "rejected_trials",
    "error",
    "cancellation_requested",
    "cache_hit",
    "cached_from_job_id",
    "winner_eligible",
    "worker_history_json",
    "terminal_summary_json",
)
_SEARCH_LIFECYCLE_LEGACY_COLUMNS: tuple[str, ...] = _SEARCH_LIFECYCLE_COLUMNS
_SEARCH_LIFECYCLE_PARALLEL_COLUMNS = (
    "configured_workers",
    "active_workers",
    "queued_trials",
    "completed_throughput_per_second",
    "parallel_efficiency",
    "cpu_utilization_percent",
    "memory_high_water_bytes",
    "process_message_bytes",
)
_SEARCH_LIFECYCLE_STATUS_COLUMNS = ("metadata_json",)
_SEARCH_LIFECYCLE_COLUMNS = (
    *_SEARCH_LIFECYCLE_LEGACY_COLUMNS,
    *_SEARCH_LIFECYCLE_PARALLEL_COLUMNS,
    *_SEARCH_LIFECYCLE_STATUS_COLUMNS,
)
_SEARCH_LIFECYCLE_PRE_METADATA_COLUMNS = (
    *_SEARCH_LIFECYCLE_LEGACY_COLUMNS,
    *_SEARCH_LIFECYCLE_PARALLEL_COLUMNS,
)
_SEARCH_LIFECYCLE_COMPATIBLE_SHAPES = (
    _SEARCH_LIFECYCLE_LEGACY_COLUMNS,
    ("schema_version", *_SEARCH_LIFECYCLE_LEGACY_COLUMNS),
    _SEARCH_LIFECYCLE_PRE_METADATA_COLUMNS,
    ("schema_version", *_SEARCH_LIFECYCLE_PRE_METADATA_COLUMNS),
    _SEARCH_LIFECYCLE_COLUMNS,
    ("schema_version", *_SEARCH_LIFECYCLE_COLUMNS),
)
# Keep the operator projection below the Ticket 92 lifecycle metadata budget.
# Detailed trials remain available through the ordinal/page seam; status is a
# compact reattachment view, not a result catalogue.
SEARCH_STATUS_TRIAL_PREVIEW_LIMIT = 4
HEAVY_STUDIO_JOB_FAMILIES = (
    "research",
    "experiments",
    "archive_sync",
    "panel_robustness",
    "ticket16_candidate",
    "gridlab_runs",
    "benchmarks",
    "research_search",
)
_HEAVY_CAPACITY_TABLE = "studio_heavy_job_admissions"
_HEAVY_CAPACITY_QUEUED_STATES = ("QUEUED", "INTERRUPTED")
_HEAVY_CAPACITY_TERMINAL_STATES = ("RELEASED", "CANCELLED")
_HEAVY_FAMILY_TABLES = {
    "research": ("studio_research_jobs", "payload_json"),
    "experiments": ("studio_experiments_jobs", "payload_json"),
    "archive_sync": ("studio_archive_sync_jobs", "payload_json"),
    "panel_robustness": ("studio_panel_robustness_jobs", "payload_json"),
    "ticket16_candidate": (
        "studio_ticket16_candidate_evidence_jobs",
        "payload_json",
    ),
    "gridlab_runs": ("studio_gridlab_run_jobs", "payload_json"),
    "benchmarks": ("studio_research_benchmark_jobs", "payload_json"),
    "research_search": (
        "studio_research_search_job_lifecycle",
        "metadata_json",
    ),
}


@dataclass(frozen=True, slots=True)
class HeavyJobAdmission:
    """Durable cross-family capacity decision returned by the store."""

    job_id: str
    family: str
    state: str
    acquired: bool
    admission_sequence: int
    queue_position: int | None
    blocking_job_id: str | None
    lease_token: str | None
    lease_expires_at: datetime | None


_SEARCH_RESULT_MIGRATION_STAGES = frozenset(
    {
        "SOURCE_PRESERVED",
        "ARTIFACT_SEALED",
        "ARTIFACT_VERIFIED",
        "JOB_COMPACTED",
        "SKIPPED",
    }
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


class ImmutableResearchRecordConflictError(ValueError):
    """An immutable project record identity was reused for different content."""

    def __init__(self, record_kind: str, record_id: str) -> None:
        self.record_kind = record_kind
        self.record_id = record_id
        super().__init__(
            f"{record_kind} identity already exists with different canonical content: {record_id}"
        )


class ArchiveJobOverlapError(RuntimeError):
    """A new archive writer conflicts with already-active acquisition work."""


def _validate_ticket16_development_artifact(artifact: Any) -> None:
    """Check Ticket 16's producer envelope and internal content bindings.

    This verifies artifact integrity and development scope. Economic gates and
    qualification eligibility remain separate backend decisions.
    """
    required = {
        "artifact_kind",
        "project_id",
        "search_job_id",
        "trial_ordinal",
        "search_family_identity",
        "candidate_configuration_identity",
        "engine_configuration_identity",
        "selection_id",
        "source_dataset_identity",
        "source_range_identity",
        "development_dataset_identity",
        "development_range_identity",
        "data_role",
        "development_interval_policy",
        "execution_configuration_identity",
        "search_candidate_binding",
        "evidence",
    }
    if not isinstance(artifact, Mapping) or set(artifact) != required:
        raise ValueError("standalone Ticket 16 artifact has an invalid envelope")
    if artifact.get("artifact_kind") != "ticket16-standalone-development/v1":
        raise ValueError("only standalone Ticket 16 development artifacts are accepted")
    if artifact.get("data_role") != "development":
        raise ValueError("Ticket 16 artifact must be development scoped")
    if artifact.get("development_interval_policy") != (
        "ticket16-production-strict-snapshot/v1"
    ):
        raise ValueError("Ticket 16 development interval policy is unsupported")
    identity_fields = (
        "project_id",
        "search_job_id",
        "search_family_identity",
        "candidate_configuration_identity",
        "engine_configuration_identity",
        "selection_id",
        "source_dataset_identity",
        "source_range_identity",
        "development_dataset_identity",
        "development_range_identity",
        "development_interval_policy",
        "execution_configuration_identity",
    )
    if any(
        not isinstance(artifact.get(key), str) or not artifact[key]
        for key in identity_fields
    ):
        raise ValueError("Ticket 16 artifact identity fields are required")
    ordinal = artifact.get("trial_ordinal")
    if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 0:
        raise ValueError("Ticket 16 trial ordinal must be a non-negative integer")
    evidence = artifact.get("evidence")
    if not isinstance(evidence, Mapping) or evidence.get("schema") != (
        "walk-forward-return-activity-evidence/v1"
    ):
        raise ValueError(
            "Ticket 16 artifact must contain canonical walk-forward evidence"
        )
    from gridlab.research.methodology import stable_identity
    from gridlab.research.walk_forward import REQUIRED_SECTIONS

    evidence_identity = evidence.get("identity")
    evidence_identity = (
        evidence_identity if isinstance(evidence_identity, Mapping) else {}
    )
    evidence_payload = {
        key: value for key, value in evidence.items() if key != "identity"
    }
    if evidence_identity.get("artifact_id") != stable_identity(
        "sha256", evidence_payload
    ) or evidence_identity.get("report_id") != stable_identity(
        "sha256", {"report": evidence_payload}
    ):
        raise ValueError("Ticket 16 evidence content identity is missing or invalid")

    execution_identity = evidence_identity.get("execution_configuration_identity")
    evidence_dataset_identity = evidence_identity.get("development_dataset_identity")
    expected_search_binding = {
        "schema": "ticket60-search-candidate-binding/v1",
        "search_job_id": artifact["search_job_id"],
        "trial_ordinal": artifact["trial_ordinal"],
        "search_family_identity": artifact["search_family_identity"],
        "candidate_configuration_identity": artifact[
            "candidate_configuration_identity"
        ],
        "engine_configuration_identity": artifact["engine_configuration_identity"],
    }
    contract = evidence.get("data_window_contract")
    contract = contract if isinstance(contract, Mapping) else {}
    development = contract.get("development")
    development = development if isinstance(development, Mapping) else {}
    snapshot = evidence.get("development_snapshot")
    if not isinstance(snapshot, Mapping):
        snapshot = contract.get("development_snapshot")
    snapshot = snapshot if isinstance(snapshot, Mapping) else {}
    methodology = evidence.get("methodology")
    methodology = methodology if isinstance(methodology, Mapping) else {}
    methodology_schema = methodology.get("schema")
    methodology_identity = methodology.get("identity")
    methodology_payload = {
        key: value for key, value in methodology.items() if key != "identity"
    }
    evidence_binding = methodology.get("evidence_binding")
    evidence_binding = evidence_binding if isinstance(evidence_binding, Mapping) else {}
    if (
        not isinstance(execution_identity, str)
        or not execution_identity
        or execution_identity != artifact["execution_configuration_identity"]
        or evidence_binding.get("execution_configuration_identity")
        != execution_identity
        or not isinstance(evidence_dataset_identity, str)
        or evidence_dataset_identity != artifact["development_dataset_identity"]
        or evidence_binding.get("development_dataset_identity")
        != evidence_dataset_identity
        or development.get("dataset_identity") != evidence_dataset_identity
        or development.get("range_identity") != artifact["development_range_identity"]
        or snapshot.get("dataset_identity") != evidence_dataset_identity
        or snapshot.get("range_identity") != artifact["development_range_identity"]
        or methodology_schema
        not in {"walk-forward-methodology/v1", "walk-forward-methodology/v2"}
        or methodology_identity
        != stable_identity(str(methodology_schema), methodology_payload)
        or artifact.get("search_candidate_binding") != expected_search_binding
        or methodology.get("development_search") != expected_search_binding
    ):
        raise ValueError(
            "Ticket 16 evidence identities do not match its development snapshot"
        )

    provenance = evidence.get("provenance")
    provenance = provenance if isinstance(provenance, Mapping) else {}
    required_sections = set(REQUIRED_SECTIONS)
    computed_sections = provenance.get("computed_sections")
    declared_sections = provenance.get("required_sections")
    unverified_sections = provenance.get("unverified_sections")
    holdout = contract.get("locked_holdout")
    holdout = holdout if isinstance(holdout, Mapping) else {}
    if (
        provenance.get("computed") is not True
        or provenance.get("development_only") is not True
        or provenance.get("holdout_exposed") is not False
        or not isinstance(computed_sections, list)
        or set(computed_sections) != required_sections
        or not isinstance(declared_sections, list)
        or set(declared_sections) != required_sections
        or unverified_sections != []
        or holdout.get("status") != "NOT_EVALUATED"
        or holdout.get("values_read") is not False
        or holdout.get("values_exposed") is not False
    ):
        raise ValueError("Ticket 16 evidence is incomplete or not development only")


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
        # Focused tests may use this hook to prove that an injected failure
        # rolls the complete artifact publication back.
        self._artifact_write_hook: Any | None = None
        # Ticket 74 tests and operational drills can stop the migration after
        # any committed checkpoint.  The hook is intentionally outside the
        # transaction so an interruption leaves only a recoverable checkpoint.
        self._research_migration_hook: Callable[..., Any] | None = None
        # The store is request-scoped, but the schema is database-scoped.  A
        # CREATE/COMMIT cycle on every request makes readers contend with one
        # another (and with durable workers), especially when two local Studio
        # ports attach to the same SQLite file.  The catalogue table is the
        # newest schema marker; an older database falls through to the complete
        # idempotent bootstrap below exactly once, then takes this read-only
        # fast path thereafter.
        if self._schema_is_initialized():
            if not self._search_trial_ledger_schema_is_initialized():
                self._ensure_search_trial_ledger_schema()
                self._connection.commit()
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
        # Ticket 72 expand phase: lifecycle/lease/progress state lives in a
        # narrow row beside the immutable legacy payload.  Heartbeats update
        # this table only, so SQLite never has to traverse or rewrite trial
        # result overflow pages.
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_search_job_lifecycle (
                job_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                phase TEXT NOT NULL,
                checkpoint TEXT,
                worker_id TEXT,
                claimed_at TEXT,
                started_at TEXT,
                completed_at TEXT,
                last_activity_at TEXT,
                elapsed_seconds INTEGER NOT NULL,
                activity_state TEXT NOT NULL,
                work_completed INTEGER NOT NULL,
                work_total INTEGER NOT NULL,
                work_unit TEXT,
                work_rate_per_second REAL,
                estimated_remaining_seconds INTEGER,
                progress INTEGER NOT NULL,
                attempted_trials INTEGER NOT NULL,
                completed_trials INTEGER NOT NULL,
                failed_trials INTEGER NOT NULL,
                planned_trials INTEGER NOT NULL,
                invalid_trials INTEGER NOT NULL,
                duplicate_trials INTEGER NOT NULL,
                rejected_trials INTEGER NOT NULL,
                error TEXT,
                cancellation_requested INTEGER NOT NULL,
                cache_hit INTEGER NOT NULL,
                cached_from_job_id TEXT,
                winner_eligible INTEGER NOT NULL,
                worker_history_json TEXT NOT NULL,
                terminal_summary_json TEXT NOT NULL,
                configured_workers INTEGER NOT NULL DEFAULT 1,
                active_workers INTEGER NOT NULL DEFAULT 0,
                queued_trials INTEGER NOT NULL DEFAULT 0,
                completed_throughput_per_second REAL,
                parallel_efficiency REAL,
                cpu_utilization_percent REAL,
                memory_high_water_bytes INTEGER NOT NULL DEFAULT 0,
                process_message_bytes INTEGER NOT NULL DEFAULT 0,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_search_job_lifecycle_scope_idx
            ON studio_research_search_job_lifecycle (project_id, updated_at DESC)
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
            CREATE INDEX IF NOT EXISTS studio_research_benchmark_artifacts_project_idx
            ON studio_research_benchmark_artifacts (
                json_extract(payload_json, '$.request.project_id'), created_at DESC
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_benchmark_artifacts_cache_project_idx
            ON studio_research_benchmark_artifacts (
                cache_key,
                json_extract(payload_json, '$.request.project_id'),
                created_at DESC
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_benchmark_jobs_project_idx
            ON studio_research_benchmark_jobs (
                json_extract(payload_json, '$.request.project_id'), updated_at DESC
            )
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
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_heavy_job_admissions (
                admission_sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL UNIQUE,
                family TEXT NOT NULL,
                state TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                lease_token TEXT,
                lease_acquired_at TEXT,
                lease_heartbeat_at TEXT,
                lease_expires_at TEXT,
                reason TEXT
            )
            """
        )
        self._connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS studio_heavy_job_one_owner_idx
            ON studio_heavy_job_admissions (state)
            WHERE state = 'RUNNING'
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_heavy_job_queue_idx
            ON studio_heavy_job_admissions (state, admission_sequence)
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
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_candidate_decisions (
                project_id TEXT NOT NULL,
                decision_id TEXT NOT NULL,
                content_digest TEXT NOT NULL,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                PRIMARY KEY (project_id, decision_id)
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_candidate_decisions_scope_idx
            ON studio_research_candidate_decisions (project_id, created_at DESC)
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_candidate_handoffs (
                project_id TEXT NOT NULL,
                handoff_id TEXT NOT NULL,
                content_digest TEXT NOT NULL,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                PRIMARY KEY (project_id, handoff_id)
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_ticket16_artifacts (
                project_id TEXT NOT NULL,
                search_job_id TEXT NOT NULL,
                trial_ordinal INTEGER NOT NULL,
                search_family_identity TEXT NOT NULL,
                candidate_configuration_identity TEXT NOT NULL,
                engine_configuration_identity TEXT NOT NULL,
                selection_id TEXT NOT NULL,
                source_dataset_identity TEXT NOT NULL,
                source_range_identity TEXT NOT NULL,
                development_dataset_identity TEXT NOT NULL,
                development_range_identity TEXT NOT NULL,
                content_digest TEXT NOT NULL,
                artifact_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (project_id, search_job_id, trial_ordinal)
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_candidate_handoffs_scope_idx
            ON studio_research_candidate_handoffs (project_id, created_at DESC)
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_trial_artifacts (
                artifact_id TEXT PRIMARY KEY,
                source_job_id TEXT NOT NULL,
                source_trial_ordinal INTEGER NOT NULL,
                schema_version TEXT NOT NULL,
                result_id TEXT NOT NULL,
                result_schema_identity TEXT,
                result_digest TEXT NOT NULL,
                result_byte_length INTEGER NOT NULL,
                artifact_byte_length INTEGER NOT NULL,
                manifest_digest TEXT NOT NULL,
                manifest_byte_length INTEGER NOT NULL,
                manifest_identity_digest TEXT,
                manifest_identity_byte_length INTEGER,
                sections_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_trial_artifact_sections (
                artifact_id TEXT NOT NULL,
                section_key TEXT NOT NULL,
                digest TEXT NOT NULL,
                byte_length INTEGER NOT NULL,
                payload_blob BLOB NOT NULL,
                PRIMARY KEY (artifact_id, section_key)
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_trial_artifact_exact_chunks (
                artifact_id TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                start_bar_index INTEGER NOT NULL,
                end_bar_index INTEGER NOT NULL,
                bar_count INTEGER NOT NULL,
                content_digest TEXT NOT NULL,
                content_byte_length INTEGER NOT NULL,
                payload_digest TEXT NOT NULL,
                payload_byte_length INTEGER NOT NULL,
                payload_blob BLOB NOT NULL,
                PRIMARY KEY (artifact_id, chunk_index)
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_shared_market_bar_chunks (
                content_key TEXT PRIMARY KEY,
                storage_version TEXT NOT NULL,
                dataset_identity TEXT NOT NULL,
                range_identity TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                start_bar_index INTEGER NOT NULL,
                end_bar_index INTEGER NOT NULL,
                bar_count INTEGER NOT NULL,
                content_digest TEXT NOT NULL,
                content_byte_length INTEGER NOT NULL,
                payload_digest TEXT NOT NULL,
                payload_byte_length INTEGER NOT NULL,
                payload_blob BLOB NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_trial_artifact_shared_chunks (
                artifact_id TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                storage_version TEXT NOT NULL,
                market_content_key TEXT NOT NULL,
                start_bar_index INTEGER NOT NULL,
                end_bar_index INTEGER NOT NULL,
                bar_count INTEGER NOT NULL,
                logical_content_digest TEXT NOT NULL,
                logical_content_byte_length INTEGER NOT NULL,
                logical_payload_digest TEXT NOT NULL,
                logical_payload_byte_length INTEGER NOT NULL,
                content_digest TEXT NOT NULL,
                content_byte_length INTEGER NOT NULL,
                payload_digest TEXT NOT NULL,
                payload_byte_length INTEGER NOT NULL,
                payload_blob BLOB NOT NULL,
                PRIMARY KEY (artifact_id, chunk_index)
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS studio_research_trial_artifact_shared_chunks_key_idx "
            "ON studio_research_trial_artifact_shared_chunks (market_content_key)"
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_trial_artifact_bindings (
                job_id TEXT NOT NULL,
                trial_ordinal INTEGER NOT NULL,
                project_id TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                result_id TEXT NOT NULL,
                configuration_identity TEXT NOT NULL,
                engine_configuration_identity TEXT,
                dataset_identity TEXT NOT NULL,
                range_identity TEXT NOT NULL,
                benchmark_identity TEXT,
                engine_identity TEXT NOT NULL,
                build_identity TEXT NOT NULL,
                trial_cache_key TEXT,
                PRIMARY KEY (job_id, trial_ordinal)
            )
            """
        )
        binding_columns = {
            str(row[1])
            for row in self._connection.execute(
                "PRAGMA table_info(studio_research_trial_artifact_bindings)"
            ).fetchall()
        }
        if "trial_cache_key" not in binding_columns:
            self._connection.execute(
                "ALTER TABLE studio_research_trial_artifact_bindings "
                "ADD COLUMN trial_cache_key TEXT"
            )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_trial_artifact_bindings_scope_idx
            ON studio_research_trial_artifact_bindings (project_id, job_id)
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_trial_artifact_bindings_trial_cache_idx
            ON studio_research_trial_artifact_bindings (project_id, trial_cache_key, job_id)
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_trial_artifact_sections_artifact_idx
            ON studio_research_trial_artifact_sections (artifact_id)
            """
        )
        self._ensure_search_result_contract_schema()
        self._ensure_search_lifecycle_schema()
        self._ensure_search_artifact_schema()
        self._ensure_search_artifact_identity_schema()
        self._ensure_search_trial_ledger_schema()
        self._backfill_search_lifecycle_rows()
        self._ensure_ticket16_candidate_jobs_schema()
        self._connection.commit()

    def _ensure_ticket16_candidate_jobs_schema(self) -> None:
        """Add the Ticket 60 durable producer table to existing databases."""
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_ticket16_candidate_evidence_jobs (
                job_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                search_job_id TEXT NOT NULL,
                candidate_ordinal INTEGER NOT NULL,
                result_id TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                lease_token TEXT,
                lease_expires_at TEXT
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS studio_ticket16_candidate_jobs_scope_idx "
            "ON studio_ticket16_candidate_evidence_jobs "
            "(project_id, search_job_id, candidate_ordinal, updated_at DESC)"
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS studio_ticket16_candidate_jobs_cache_idx "
            "ON studio_ticket16_candidate_evidence_jobs (cache_key, updated_at DESC)"
        )

    def _schema_is_initialized(self) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_selected_result_projections'"
        ).fetchone()
        lifecycle = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_SEARCH_LIFECYCLE_TABLE,),
        ).fetchone()
        if row is None or lifecycle is None:
            return False
        artifacts = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_trial_artifacts'"
        ).fetchone()
        artifact_sections = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_trial_artifact_sections'"
        ).fetchone()
        artifact_exact_chunks = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_trial_artifact_exact_chunks'"
        ).fetchone()
        artifact_shared_chunks = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_trial_artifact_shared_chunks'"
        ).fetchone()
        shared_market_chunks = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_shared_market_bar_chunks'"
        ).fetchone()
        artifact_bindings = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_trial_artifact_bindings'"
        ).fetchone()
        legacy_payloads = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_legacy_job_payloads'"
        ).fetchone()
        result_migrations = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_result_migrations'"
        ).fetchone()
        trial_result_migrations = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_trial_result_migrations'"
        ).fetchone()
        candidate_decisions = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_candidate_decisions'"
        ).fetchone()
        candidate_handoffs = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_candidate_handoffs'"
        ).fetchone()
        ticket16_artifacts = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'studio_research_ticket16_artifacts'"
        ).fetchone()
        capacity = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_HEAVY_CAPACITY_TABLE,),
        ).fetchone()
        if (
            artifacts is None
            or artifact_sections is None
            or artifact_exact_chunks is None
            or artifact_shared_chunks is None
            or shared_market_chunks is None
            or artifact_bindings is None
            or legacy_payloads is None
            or result_migrations is None
            or trial_result_migrations is None
            or candidate_decisions is None
            or candidate_handoffs is None
            or ticket16_artifacts is None
            or capacity is None
        ):
            return False
        lifecycle_columns = tuple(
            str(info[1])
            for info in self._connection.execute(
                f"PRAGMA table_info({_SEARCH_LIFECYCLE_TABLE})"
            ).fetchall()
        )
        if lifecycle_columns not in _SEARCH_LIFECYCLE_COMPATIBLE_SHAPES:
            return False
        migration_table = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_SCHEMA_MIGRATIONS_TABLE,),
        ).fetchone()
        if migration_table is None:
            return False
        migration_columns = tuple(
            str(info[1])
            for info in self._connection.execute(
                f"PRAGMA table_info({_SCHEMA_MIGRATIONS_TABLE})"
            ).fetchall()
        )
        if migration_columns != _SCHEMA_MIGRATION_COLUMNS:
            return False
        migration = self._connection.execute(
            f"SELECT 1 FROM {_SCHEMA_MIGRATIONS_TABLE} "
            "WHERE migration_id = ? AND checksum = ? AND target_version = ?",
            (
                _SEARCH_LIFECYCLE_MIGRATION_ID,
                _SEARCH_LIFECYCLE_MIGRATION_CHECKSUM,
                _SEARCH_LIFECYCLE_SCHEMA_VERSION,
            ),
        ).fetchone()
        artifact_migration = self._connection.execute(
            f"SELECT 1 FROM {_SCHEMA_MIGRATIONS_TABLE} "
            "WHERE migration_id = ? AND checksum = ? AND target_version = ?",
            (
                _SEARCH_ARTIFACT_MIGRATION_ID,
                _SEARCH_ARTIFACT_MIGRATION_CHECKSUM,
                _SEARCH_ARTIFACT_SCHEMA_VERSION,
            ),
        ).fetchone()
        parallel_migration = self._connection.execute(
            f"SELECT 1 FROM {_SCHEMA_MIGRATIONS_TABLE} "
            "WHERE migration_id = ? AND checksum = ? AND target_version = ?",
            (
                _SEARCH_PARALLEL_MIGRATION_ID,
                _SEARCH_PARALLEL_MIGRATION_CHECKSUM,
                _SEARCH_PARALLEL_SCHEMA_VERSION,
            ),
        ).fetchone()
        artifact_identity_migration = self._connection.execute(
            f"SELECT 1 FROM {_SCHEMA_MIGRATIONS_TABLE} "
            "WHERE migration_id = ? AND checksum = ? AND target_version = ?",
            (
                _SEARCH_ARTIFACT_IDENTITY_MIGRATION_ID,
                _SEARCH_ARTIFACT_IDENTITY_MIGRATION_CHECKSUM,
                _SEARCH_ARTIFACT_IDENTITY_SCHEMA_VERSION,
            ),
        ).fetchone()
        ticket16_schema_objects = {
            (str(row[0]), str(row[1]))
            for row in self._connection.execute(
                "SELECT type, name FROM sqlite_master WHERE name IN (?, ?, ?)",
                (
                    "studio_ticket16_candidate_evidence_jobs",
                    "studio_ticket16_candidate_jobs_scope_idx",
                    "studio_ticket16_candidate_jobs_cache_idx",
                ),
            ).fetchall()
        }
        if ticket16_schema_objects != {
            ("table", "studio_ticket16_candidate_evidence_jobs"),
            ("index", "studio_ticket16_candidate_jobs_scope_idx"),
            ("index", "studio_ticket16_candidate_jobs_cache_idx"),
        }:
            return False
        return (
            migration is not None
            and artifact_migration is not None
            and parallel_migration is not None
            and artifact_identity_migration is not None
        )

    def _search_trial_ledger_schema_is_initialized(self) -> bool:
        table = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_SEARCH_TRIAL_LEDGER_TABLE,),
        ).fetchone()
        if table is None:
            return False
        columns = tuple(
            str(info[1])
            for info in self._connection.execute(
                f"PRAGMA table_info({_SEARCH_TRIAL_LEDGER_TABLE})"
            ).fetchall()
        )
        if columns != ("job_id", "trial_ordinal", "trial_json", "result_json"):
            raise RuntimeError(
                "research-search trial ledger schema shape is incompatible"
            )
        migration = self._connection.execute(
            f"SELECT source_version, target_version, checksum "
            f"FROM {_SCHEMA_MIGRATIONS_TABLE} WHERE migration_id = ?",
            (_SEARCH_TRIAL_LEDGER_MIGRATION_ID,),
        ).fetchone()
        if migration is None:
            return False
        expected = (
            _SEARCH_ARTIFACT_IDENTITY_SCHEMA_VERSION,
            _SEARCH_TRIAL_LEDGER_SCHEMA_VERSION,
            _SEARCH_TRIAL_LEDGER_MIGRATION_CHECKSUM,
        )
        if migration != expected:
            raise RuntimeError(
                "research-search trial ledger migration checksum mismatch"
            )
        return True

    def _ensure_search_trial_ledger_schema(self) -> None:
        """Add the per-ordinal Search ledger without rebuilding existing job rows."""
        self._connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_SEARCH_TRIAL_LEDGER_TABLE} (
                job_id TEXT NOT NULL,
                trial_ordinal INTEGER NOT NULL CHECK (trial_ordinal >= 0),
                trial_json TEXT NOT NULL,
                result_json TEXT,
                PRIMARY KEY (job_id, trial_ordinal)
            )
            """
        )
        columns = tuple(
            str(info[1])
            for info in self._connection.execute(
                f"PRAGMA table_info({_SEARCH_TRIAL_LEDGER_TABLE})"
            ).fetchall()
        )
        if columns != ("job_id", "trial_ordinal", "trial_json", "result_json"):
            raise RuntimeError(
                "research-search trial ledger schema shape is incompatible"
            )
        migration = self._connection.execute(
            f"SELECT source_version, target_version, checksum "
            f"FROM {_SCHEMA_MIGRATIONS_TABLE} WHERE migration_id = ?",
            (_SEARCH_TRIAL_LEDGER_MIGRATION_ID,),
        ).fetchone()
        expected = (
            _SEARCH_ARTIFACT_IDENTITY_SCHEMA_VERSION,
            _SEARCH_TRIAL_LEDGER_SCHEMA_VERSION,
            _SEARCH_TRIAL_LEDGER_MIGRATION_CHECKSUM,
        )
        if migration is not None and migration != expected:
            raise RuntimeError(
                "research-search trial ledger migration checksum mismatch"
            )
        if migration is None:
            self._connection.execute(
                f"""
                INSERT INTO {_SCHEMA_MIGRATIONS_TABLE}
                    (migration_id, sequence, source_version, target_version,
                     checksum, applied_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    _SEARCH_TRIAL_LEDGER_MIGRATION_ID,
                    159,
                    _SEARCH_ARTIFACT_IDENTITY_SCHEMA_VERSION,
                    _SEARCH_TRIAL_LEDGER_SCHEMA_VERSION,
                    _SEARCH_TRIAL_LEDGER_MIGRATION_CHECKSUM,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def _ensure_search_lifecycle_schema(self) -> None:
        """Record the additive lifecycle schema and migrate older expansions."""
        self._connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {_SCHEMA_MIGRATIONS_TABLE} (
                migration_id TEXT PRIMARY KEY,
                sequence INTEGER NOT NULL UNIQUE,
                source_version TEXT NOT NULL,
                target_version TEXT NOT NULL,
                checksum TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )
        lifecycle_columns = tuple(
            str(info[1])
            for info in self._connection.execute(
                f"PRAGMA table_info({_SEARCH_LIFECYCLE_TABLE})"
            ).fetchall()
        )
        if lifecycle_columns not in _SEARCH_LIFECYCLE_COMPATIBLE_SHAPES:
            raise RuntimeError("research-search lifecycle schema shape is incompatible")
        if lifecycle_columns in (
            _SEARCH_LIFECYCLE_LEGACY_COLUMNS,
            ("schema_version", *_SEARCH_LIFECYCLE_LEGACY_COLUMNS),
        ):
            for column, definition in (
                ("configured_workers", "INTEGER NOT NULL DEFAULT 1"),
                ("active_workers", "INTEGER NOT NULL DEFAULT 0"),
                ("queued_trials", "INTEGER NOT NULL DEFAULT 0"),
                ("completed_throughput_per_second", "REAL"),
                ("parallel_efficiency", "REAL"),
                ("cpu_utilization_percent", "REAL"),
                ("memory_high_water_bytes", "INTEGER NOT NULL DEFAULT 0"),
                ("process_message_bytes", "INTEGER NOT NULL DEFAULT 0"),
            ):
                self._connection.execute(
                    f"ALTER TABLE {_SEARCH_LIFECYCLE_TABLE} "
                    f"ADD COLUMN {column} {definition}"
                )
            lifecycle_columns = tuple(
                str(info[1])
                for info in self._connection.execute(
                    f"PRAGMA table_info({_SEARCH_LIFECYCLE_TABLE})"
                ).fetchall()
            )
        if lifecycle_columns in (
            _SEARCH_LIFECYCLE_PRE_METADATA_COLUMNS,
            ("schema_version", *_SEARCH_LIFECYCLE_PRE_METADATA_COLUMNS),
        ):
            self._connection.execute(
                f"ALTER TABLE {_SEARCH_LIFECYCLE_TABLE} "
                "ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}'"
            )
            lifecycle_columns = tuple(
                str(info[1])
                for info in self._connection.execute(
                    f"PRAGMA table_info({_SEARCH_LIFECYCLE_TABLE})"
                ).fetchall()
            )
        if lifecycle_columns not in (
            _SEARCH_LIFECYCLE_COLUMNS,
            ("schema_version", *_SEARCH_LIFECYCLE_COLUMNS),
        ):
            raise RuntimeError("research-search process schema shape is incompatible")
        migration_columns = tuple(
            str(info[1])
            for info in self._connection.execute(
                f"PRAGMA table_info({_SCHEMA_MIGRATIONS_TABLE})"
            ).fetchall()
        )
        if migration_columns != _SCHEMA_MIGRATION_COLUMNS:
            raise RuntimeError("schema migration ledger shape is incompatible")
        integrity = self._connection.execute("PRAGMA integrity_check").fetchone()
        if integrity != ("ok",):
            raise RuntimeError(
                "research-search lifecycle migration requires an intact database"
            )
        migration = self._connection.execute(
            f"SELECT source_version, target_version, checksum "
            f"FROM {_SCHEMA_MIGRATIONS_TABLE} WHERE migration_id = ?",
            (_SEARCH_LIFECYCLE_MIGRATION_ID,),
        ).fetchone()
        if migration is not None and migration != (
            "legacy/research-search-job",
            _SEARCH_LIFECYCLE_SCHEMA_VERSION,
            _SEARCH_LIFECYCLE_MIGRATION_CHECKSUM,
        ):
            raise RuntimeError("research-search lifecycle migration checksum mismatch")
        if migration is None:
            self._connection.execute(
                f"""
                INSERT INTO {_SCHEMA_MIGRATIONS_TABLE}
                    (migration_id, sequence, source_version, target_version,
                     checksum, applied_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    _SEARCH_LIFECYCLE_MIGRATION_ID,
                    72,
                    "legacy/research-search-job",
                    _SEARCH_LIFECYCLE_SCHEMA_VERSION,
                    _SEARCH_LIFECYCLE_MIGRATION_CHECKSUM,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        parallel_migration = self._connection.execute(
            f"SELECT source_version, target_version, checksum "
            f"FROM {_SCHEMA_MIGRATIONS_TABLE} WHERE migration_id = ?",
            (_SEARCH_PARALLEL_MIGRATION_ID,),
        ).fetchone()
        if parallel_migration is not None and parallel_migration != (
            _SEARCH_LIFECYCLE_SCHEMA_VERSION,
            _SEARCH_PARALLEL_SCHEMA_VERSION,
            _SEARCH_PARALLEL_MIGRATION_CHECKSUM,
        ):
            raise RuntimeError("research-search process migration checksum mismatch")
        if parallel_migration is None:
            self._connection.execute(
                f"""
                INSERT INTO {_SCHEMA_MIGRATIONS_TABLE}
                    (migration_id, sequence, source_version, target_version,
                     checksum, applied_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    _SEARCH_PARALLEL_MIGRATION_ID,
                    76,
                    _SEARCH_LIFECYCLE_SCHEMA_VERSION,
                    _SEARCH_PARALLEL_SCHEMA_VERSION,
                    _SEARCH_PARALLEL_MIGRATION_CHECKSUM,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def _ensure_search_artifact_schema(self) -> None:
        """Record Ticket 73's additive immutable-artifact migration."""
        integrity = self._connection.execute("PRAGMA integrity_check").fetchone()
        if integrity != ("ok",):
            raise RuntimeError(
                "research trial artifact migration requires an intact database"
            )
        migration = self._connection.execute(
            f"SELECT source_version, target_version, checksum "
            f"FROM {_SCHEMA_MIGRATIONS_TABLE} WHERE migration_id = ?",
            (_SEARCH_ARTIFACT_MIGRATION_ID,),
        ).fetchone()
        if migration is not None and migration != (
            "legacy/research-search-job",
            _SEARCH_ARTIFACT_SCHEMA_VERSION,
            _SEARCH_ARTIFACT_MIGRATION_CHECKSUM,
        ):
            raise RuntimeError("research trial artifact migration checksum mismatch")
        if migration is None:
            self._connection.execute(
                f"""
                INSERT INTO {_SCHEMA_MIGRATIONS_TABLE}
                    (migration_id, sequence, source_version, target_version,
                     checksum, applied_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    _SEARCH_ARTIFACT_MIGRATION_ID,
                    73,
                    "legacy/research-search-job",
                    _SEARCH_ARTIFACT_SCHEMA_VERSION,
                    _SEARCH_ARTIFACT_MIGRATION_CHECKSUM,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def _ensure_search_artifact_identity_schema(self) -> None:
        """Add and backfill the identity digest without rewriting artifacts."""
        columns = {
            str(row[1])
            for row in self._connection.execute(
                "PRAGMA table_info(studio_research_trial_artifacts)"
            ).fetchall()
        }
        if "manifest_identity_digest" not in columns:
            self._connection.execute(
                "ALTER TABLE studio_research_trial_artifacts "
                "ADD COLUMN manifest_identity_digest TEXT"
            )
        if "manifest_identity_byte_length" not in columns:
            self._connection.execute(
                "ALTER TABLE studio_research_trial_artifacts "
                "ADD COLUMN manifest_identity_byte_length INTEGER"
            )
        migration = self._connection.execute(
            f"SELECT source_version, target_version, checksum "
            f"FROM {_SCHEMA_MIGRATIONS_TABLE} WHERE migration_id = ?",
            (_SEARCH_ARTIFACT_IDENTITY_MIGRATION_ID,),
        ).fetchone()
        expected_migration = (
            _SEARCH_ARTIFACT_SCHEMA_VERSION,
            _SEARCH_ARTIFACT_IDENTITY_SCHEMA_VERSION,
            _SEARCH_ARTIFACT_IDENTITY_MIGRATION_CHECKSUM,
        )
        if migration is not None and migration != expected_migration:
            raise RuntimeError("research artifact identity migration checksum mismatch")
        pending = self._connection.execute(
            "SELECT a.artifact_id, a.source_job_id, a.source_trial_ordinal, "
            "a.schema_version, a.result_id, a.result_schema_identity, "
            "a.result_digest, a.result_byte_length, a.sections_json, "
            "(SELECT b.configuration_identity FROM "
            "studio_research_trial_artifact_bindings b "
            " WHERE b.artifact_id = a.artifact_id LIMIT 1), "
            "(SELECT b.engine_configuration_identity FROM "
            "studio_research_trial_artifact_bindings b "
            " WHERE b.artifact_id = a.artifact_id LIMIT 1), "
            "(SELECT b.dataset_identity FROM studio_research_trial_artifact_bindings b "
            " WHERE b.artifact_id = a.artifact_id LIMIT 1), "
            "(SELECT b.range_identity FROM studio_research_trial_artifact_bindings b "
            " WHERE b.artifact_id = a.artifact_id LIMIT 1), "
            "(SELECT b.benchmark_identity FROM studio_research_trial_artifact_bindings b "
            " WHERE b.artifact_id = a.artifact_id LIMIT 1), "
            "(SELECT b.engine_identity FROM studio_research_trial_artifact_bindings b "
            " WHERE b.artifact_id = a.artifact_id LIMIT 1), "
            "(SELECT b.build_identity FROM studio_research_trial_artifact_bindings b "
            " WHERE b.artifact_id = a.artifact_id LIMIT 1), "
            "a.manifest_identity_digest, "
            "a.manifest_identity_byte_length, "
            "(SELECT project_id FROM studio_research_trial_artifact_bindings b "
            " WHERE b.artifact_id = a.artifact_id LIMIT 1) "
            "FROM studio_research_trial_artifacts a "
            "WHERE a.manifest_identity_digest IS NULL "
            "OR a.manifest_identity_byte_length IS NULL"
        ).fetchall()
        for row in pending:
            (
                artifact_id,
                source_job_id,
                source_trial_ordinal,
                schema_version,
                result_id,
                result_schema_identity,
                result_digest,
                result_byte_length,
                sections_json,
                configuration_identity,
                engine_configuration_identity,
                dataset_identity,
                range_identity,
                benchmark_identity,
                engine_identity,
                build_identity,
                _old_digest,
                _old_length,
                project_id,
            ) = row
            try:
                sections = json.loads(sections_json)
                if not isinstance(sections, dict):
                    continue
                overview_row = self._connection.execute(
                    "SELECT payload_blob FROM studio_research_trial_artifact_sections "
                    "WHERE artifact_id = ? AND section_key = 'overview'",
                    (artifact_id,),
                ).fetchone()
                execution_identity = None
                if overview_row is not None:
                    overview = decompress_json(bytes(overview_row[0]))
                    if not isinstance(overview, dict):
                        continue
                    provenance = overview.get("provenance", {})
                    if isinstance(provenance, dict):
                        execution_identity = provenance.get("execution_identity")
                record = {
                    "schema_version": schema_version,
                    "result_id": result_id,
                    "result_schema_identity": result_schema_identity,
                    "result_digest": result_digest,
                    "result_byte_length": int(result_byte_length),
                    "project_id": project_id,
                    "source_job_id": source_job_id,
                    "source_trial_ordinal": int(source_trial_ordinal),
                    "configuration_identity": configuration_identity,
                    "engine_configuration_identity": engine_configuration_identity,
                    "dataset_identity": dataset_identity,
                    "range_identity": range_identity,
                    "benchmark_identity": benchmark_identity,
                    "engine_identity": engine_identity,
                    "build_identity": build_identity,
                    "execution_identity": execution_identity,
                    "sections": sections,
                }
                identity_digest, identity_length = artifact_manifest_identity(record)
            except (TypeError, ValueError, OSError, EOFError, json.JSONDecodeError):
                continue
            self._connection.execute(
                "UPDATE studio_research_trial_artifacts "
                "SET manifest_identity_digest = ?, "
                "manifest_identity_byte_length = ? WHERE artifact_id = ?",
                (identity_digest, identity_length, artifact_id),
            )
        if migration is None:
            self._connection.execute(
                f"""
                INSERT INTO {_SCHEMA_MIGRATIONS_TABLE}
                    (migration_id, sequence, source_version, target_version,
                     checksum, applied_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    _SEARCH_ARTIFACT_IDENTITY_MIGRATION_ID,
                    88,
                    _SEARCH_ARTIFACT_SCHEMA_VERSION,
                    _SEARCH_ARTIFACT_IDENTITY_SCHEMA_VERSION,
                    _SEARCH_ARTIFACT_IDENTITY_MIGRATION_CHECKSUM,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def _ensure_search_result_contract_schema(self) -> None:
        """Create the additive Ticket 74 preservation and checkpoint tables."""
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_legacy_job_payloads (
                job_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                source_created_at TEXT NOT NULL,
                source_updated_at TEXT NOT NULL,
                source_payload_digest TEXT NOT NULL,
                source_byte_length INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                preserved_at TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_result_migrations (
                job_id TEXT PRIMARY KEY,
                source_payload_digest TEXT NOT NULL,
                source_byte_length INTEGER NOT NULL,
                stage TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                error TEXT
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_trial_result_migrations (
                job_id TEXT NOT NULL,
                trial_ordinal INTEGER NOT NULL,
                source_result_id TEXT,
                source_result_digest TEXT,
                source_result_byte_length INTEGER,
                artifact_id TEXT,
                artifact_digest TEXT,
                artifact_byte_length INTEGER,
                stage TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                error TEXT,
                PRIMARY KEY (job_id, trial_ordinal)
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_research_trial_result_migrations_stage_idx
            ON studio_research_trial_result_migrations (job_id, stage)
            """
        )

    def _validate_search_result_contract_migration(self) -> None:
        migration = self._connection.execute(
            f"SELECT source_version, target_version, checksum "
            f"FROM {_SCHEMA_MIGRATIONS_TABLE} WHERE migration_id = ?",
            (_SEARCH_CONTRACT_MIGRATION_ID,),
        ).fetchone()
        if migration is not None and migration != (
            _SEARCH_ARTIFACT_SCHEMA_VERSION,
            _SEARCH_CONTRACT_SCHEMA_VERSION,
            _SEARCH_CONTRACT_MIGRATION_CHECKSUM,
        ):
            raise RuntimeError("research result contract migration checksum mismatch")

    def _backfill_search_lifecycle_rows(self, job_id: str | None = None) -> None:
        """Backfill compact rows from legacy JSON without loading result bodies.

        This is deliberately an additive compatibility read.  SQLite's JSON
        extractor selects only lifecycle fields from an old payload; Python
        never validates or reserializes the embedded trial evidence here.
        """
        where = (
            " WHERE source.job_id = ? AND NOT EXISTS ("
            f"SELECT 1 FROM {_SEARCH_LIFECYCLE_TABLE} AS lifecycle "
            "WHERE lifecycle.job_id = source.job_id)"
            if job_id is not None
            else " WHERE NOT EXISTS ("
            f"SELECT 1 FROM {_SEARCH_LIFECYCLE_TABLE} AS lifecycle "
            "WHERE lifecycle.job_id = source.job_id)"
        )
        parameters: tuple[str, ...] = (job_id,) if job_id is not None else ()
        self._connection.execute(
            f"""
            INSERT OR IGNORE INTO {_SEARCH_LIFECYCLE_TABLE} (
                job_id, project_id, created_at, updated_at, status, phase,
                checkpoint, worker_id, claimed_at, started_at, completed_at,
                last_activity_at, elapsed_seconds, activity_state,
                work_completed, work_total, work_unit, work_rate_per_second,
                estimated_remaining_seconds, progress, attempted_trials,
                completed_trials, failed_trials, planned_trials, invalid_trials,
                duplicate_trials, rejected_trials, error,
                cancellation_requested, cache_hit, cached_from_job_id,
                winner_eligible, worker_history_json, terminal_summary_json,
                configured_workers, active_workers, queued_trials,
                completed_throughput_per_second, parallel_efficiency,
                cpu_utilization_percent, memory_high_water_bytes,
                process_message_bytes, metadata_json
            )
            SELECT
                job_id,
                project_id,
                COALESCE(json_extract(payload_json, '$.created_at'), updated_at),
                updated_at,
                status,
                COALESCE(json_extract(payload_json, '$.phase'), status),
                json_extract(payload_json, '$.checkpoint'),
                json_extract(payload_json, '$.worker_id'),
                json_extract(payload_json, '$.claimed_at'),
                json_extract(payload_json, '$.started_at'),
                json_extract(payload_json, '$.completed_at'),
                COALESCE(json_extract(payload_json, '$.last_activity_at'), updated_at),
                CAST(COALESCE(json_extract(payload_json, '$.elapsed_seconds'), 0) AS INTEGER),
                CASE
                    WHEN status IN ('COMPLETED', 'CANCELLED', 'FAILED') THEN 'TERMINAL'
                    WHEN status = 'RESUMABLE' THEN 'RESUMABLE'
                    WHEN status = 'QUEUED' THEN 'QUEUED'
                    ELSE COALESCE(json_extract(payload_json, '$.activity_state'), 'ACTIVE')
                END,
                CAST(COALESCE(json_extract(payload_json, '$.work_completed'), 0) AS INTEGER),
                CAST(COALESCE(json_extract(payload_json, '$.work_total'), 0) AS INTEGER),
                json_extract(payload_json, '$.work_unit'),
                json_extract(payload_json, '$.work_rate_per_second'),
                CAST(json_extract(payload_json, '$.estimated_remaining_seconds') AS INTEGER),
                CAST(COALESCE(json_extract(payload_json, '$.progress'), 0) AS INTEGER),
                CAST(COALESCE(json_extract(payload_json, '$.attempted_trials'), 0) AS INTEGER),
                CAST(COALESCE(json_extract(payload_json, '$.completed_trials'), 0) AS INTEGER),
                CAST(COALESCE(json_extract(payload_json, '$.failed_trials'), 0) AS INTEGER),
                CAST(COALESCE(json_extract(payload_json, '$.planned_trials'), 0) AS INTEGER),
                CAST(COALESCE(json_extract(payload_json, '$.invalid_trials'), 0) AS INTEGER),
                CAST(COALESCE(json_extract(payload_json, '$.duplicate_trials'), 0) AS INTEGER),
                CAST(COALESCE(json_extract(payload_json, '$.rejected_trials'), 0) AS INTEGER),
                json_extract(payload_json, '$.error'),
                CASE WHEN status IN ('CANCELLING', 'CANCELLED') THEN 1 ELSE 0 END,
                CAST(COALESCE(json_extract(payload_json, '$.cache_hit'), 0) AS INTEGER),
                json_extract(payload_json, '$.cached_from_job_id'),
                CAST(COALESCE(json_extract(payload_json, '$.winner_eligible'), 0) AS INTEGER),
                COALESCE(json_extract(payload_json, '$.worker_history'), '[]'),
                CASE
                    WHEN status IN ('COMPLETED', 'CANCELLED', 'FAILED') THEN
                        json_object(
                            'status', status,
                            'phase', COALESCE(json_extract(payload_json, '$.phase'), status),
                            'checkpoint', json_extract(payload_json, '$.checkpoint'),
                            'completed_trials', CAST(COALESCE(json_extract(payload_json, '$.completed_trials'), 0) AS INTEGER),
                            'failed_trials', CAST(COALESCE(json_extract(payload_json, '$.failed_trials'), 0) AS INTEGER),
                            'winner_eligible', CAST(COALESCE(json_extract(payload_json, '$.winner_eligible'), 0) AS INTEGER)
                        )
                    ELSE '{{}}'
                END
                ,CAST(COALESCE(json_extract(payload_json, '$.configured_workers'), 1) AS INTEGER)
                ,CAST(COALESCE(json_extract(payload_json, '$.active_workers'), 0) AS INTEGER)
                ,CAST(COALESCE(json_extract(payload_json, '$.queued_trials'), 0) AS INTEGER)
                ,json_extract(payload_json, '$.completed_throughput_per_second')
                ,json_extract(payload_json, '$.parallel_efficiency')
                ,json_extract(payload_json, '$.cpu_utilization_percent')
                ,CAST(COALESCE(json_extract(payload_json, '$.memory_high_water_bytes'), 0) AS INTEGER)
                ,CAST(COALESCE(json_extract(payload_json, '$.process_message_bytes'), 0) AS INTEGER)
                ,'{{}}'
            FROM studio_research_search_jobs AS source{where}
            """,
            parameters,
        )

    def _backfill_missing_search_lifecycle_rows(self) -> None:
        """Backfill only when a legacy job lacks its compact projection."""
        missing = self._connection.execute(
            "SELECT 1 FROM studio_research_search_jobs AS jobs "
            f"LEFT JOIN {_SEARCH_LIFECYCLE_TABLE} AS lifecycle "
            "ON lifecycle.job_id = jobs.job_id "
            "WHERE lifecycle.job_id IS NULL LIMIT 1"
        ).fetchone()
        if missing is not None:
            self._backfill_search_lifecycle_rows()

    @staticmethod
    def _lifecycle_datetime(value: Any) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            return (
                value
                if value.tzinfo is not None
                else value.replace(tzinfo=timezone.utc)
            )
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (
            parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
        )

    @classmethod
    def _required_lifecycle_datetime(cls, value: Any) -> datetime:
        parsed = cls._lifecycle_datetime(value)
        if parsed is None:
            raise ValueError("required research search lifecycle timestamp is missing")
        return parsed

    @staticmethod
    def _search_status_metadata(job: ResearchSearchJob) -> dict[str, Any]:
        """Keep operator reconstruction independent from the trial ledger."""
        return {
            "stage": job.stage,
            "stage_index": job.stage_index,
            "stage_progress": job.stage_progress,
            "stage_budget": job.stage_budget,
            "stage_consumed": job.stage_consumed,
            "stage_remaining": job.stage_remaining,
            "consumed_budget": job.consumed_budget,
            "remaining_budget": job.remaining_budget,
            "eta_confidence": job.eta_confidence,
            "neighborhood_decisions": job.neighborhood_decisions[-64:],
            "finalist_ordinals": job.finalist_ordinals[-128:],
            "finalist_identities": job.finalist_identities[-128:],
            "finalist_rationale": job.finalist_rationale[-128:],
            "holdout_exposed": job.holdout_exposed,
            "request": job.request.model_dump(mode="json"),
            "preview": job.preview.model_dump(mode="json"),
            "identity": job.identity.model_dump(mode="json"),
            "result_storage": job.result_storage,
            "executed_trials": job.executed_trials,
            "reused_trials": job.reused_trials,
            "cache_diagnostics": dict(job.cache_diagnostics),
            "diagnostics": dict(job.diagnostics),
            "attempt_count": max(
                job.attempt_count,
                1 if job.status in {"RUNNING", "RESUMABLE"} else 0,
            ),
            "max_attempts": job.max_attempts,
            "failure_kind": job.failure_kind,
        }

    @staticmethod
    def _lifecycle_from_job(job: ResearchSearchJob) -> ResearchSearchJobLifecycle:
        terminal = job.status in {"COMPLETED", "CANCELLED", "FAILED"}
        terminal_summary = (
            {
                "status": job.status,
                "phase": job.phase,
                "checkpoint": job.checkpoint,
                "completed_trials": job.completed_trials,
                "failed_trials": job.failed_trials,
                "planned_trials": job.planned_trials,
                "invalid_trials": job.invalid_trials,
                "duplicate_trials": job.duplicate_trials,
                "rejected_trials": job.rejected_trials,
                "winner_eligible": job.winner_eligible,
            }
            if terminal
            else {}
        )
        return ResearchSearchJobLifecycle(
            id=job.id,
            project_id=job.project_id,
            status=job.status,
            created_at=job.created_at,
            updated_at=job.updated_at,
            started_at=job.started_at,
            completed_at=job.completed_at,
            elapsed_seconds=job.elapsed_seconds,
            last_activity_at=job.last_activity_at,
            activity_state=job.activity_state,
            work_completed=job.work_completed,
            work_total=job.work_total,
            work_unit=job.work_unit,
            work_rate_per_second=job.work_rate_per_second,
            estimated_remaining_seconds=job.estimated_remaining_seconds,
            progress=job.progress,
            phase=job.phase,
            checkpoint=job.checkpoint,
            worker_history=[
                ResearchSearchWorkerHistoryEntry.model_validate(entry)
                for entry in job.worker_history
            ],
            error=job.error,
            attempted_trials=job.attempted_trials,
            completed_trials=job.completed_trials,
            failed_trials=job.failed_trials,
            planned_trials=job.planned_trials,
            invalid_trials=job.invalid_trials,
            duplicate_trials=job.duplicate_trials,
            rejected_trials=job.rejected_trials,
            configured_workers=job.configured_workers,
            active_workers=job.active_workers,
            queued_trials=job.queued_trials,
            completed_throughput_per_second=job.completed_throughput_per_second,
            parallel_efficiency=job.parallel_efficiency,
            cpu_utilization_percent=job.cpu_utilization_percent,
            memory_high_water_bytes=job.memory_high_water_bytes,
            process_message_bytes=job.process_message_bytes,
            cancellation_requested=job.status in {"CANCELLING", "CANCELLED"},
            cache_hit=job.cache_hit,
            cached_from_job_id=job.cached_from_job_id,
            winner_eligible=job.winner_eligible,
            worker_id=job.worker_id,
            claimed_at=job.claimed_at,
            attempt_count=max(
                job.attempt_count,
                1 if job.status in {"RUNNING", "RESUMABLE"} else 0,
            ),
            max_attempts=job.max_attempts,
            failure_kind=job.failure_kind,
            terminal_summary=(
                ResearchSearchTerminalSummary.model_validate(terminal_summary)
                if terminal_summary
                else None
            ),
            metadata=SqliteStudioRunStore._search_status_metadata(job),
        )

    @classmethod
    def _lifecycle_from_row(cls, row: tuple[Any, ...]) -> ResearchSearchJobLifecycle:
        values = dict(zip(_SEARCH_LIFECYCLE_COLUMNS, row, strict=True))
        worker_history = [
            ResearchSearchWorkerHistoryEntry.model_validate(entry)
            for entry in json.loads(values["worker_history_json"] or "[]")
        ]
        terminal_payload = json.loads(values["terminal_summary_json"] or "null")
        terminal_summary = (
            None
            if not terminal_payload
            else ResearchSearchTerminalSummary.model_validate(terminal_payload)
        )
        try:
            metadata = json.loads(values.get("metadata_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}
        return ResearchSearchJobLifecycle(
            id=str(values["job_id"]),
            project_id=str(values["project_id"]),
            status=values["status"],
            created_at=cls._required_lifecycle_datetime(values["created_at"]),
            updated_at=cls._required_lifecycle_datetime(values["updated_at"]),
            started_at=cls._lifecycle_datetime(values["started_at"]),
            completed_at=cls._lifecycle_datetime(values["completed_at"]),
            elapsed_seconds=int(values["elapsed_seconds"] or 0),
            last_activity_at=cls._lifecycle_datetime(values["last_activity_at"]),
            activity_state=values["activity_state"],
            work_completed=int(values["work_completed"] or 0),
            work_total=int(values["work_total"] or 0),
            work_unit=values["work_unit"],
            work_rate_per_second=(
                float(values["work_rate_per_second"])
                if values["work_rate_per_second"] is not None
                else None
            ),
            estimated_remaining_seconds=(
                int(values["estimated_remaining_seconds"])
                if values["estimated_remaining_seconds"] is not None
                else None
            ),
            progress=int(values["progress"] or 0),
            phase=str(values["phase"]),
            checkpoint=values["checkpoint"],
            worker_history=worker_history,
            error=values["error"],
            attempted_trials=int(values["attempted_trials"] or 0),
            completed_trials=int(values["completed_trials"] or 0),
            failed_trials=int(values["failed_trials"] or 0),
            planned_trials=int(values["planned_trials"] or 0),
            invalid_trials=int(values["invalid_trials"] or 0),
            duplicate_trials=int(values["duplicate_trials"] or 0),
            rejected_trials=int(values["rejected_trials"] or 0),
            configured_workers=max(1, int(values["configured_workers"] or 1)),
            active_workers=max(0, int(values["active_workers"] or 0)),
            queued_trials=max(0, int(values["queued_trials"] or 0)),
            completed_throughput_per_second=(
                float(values["completed_throughput_per_second"])
                if values["completed_throughput_per_second"] is not None
                else None
            ),
            parallel_efficiency=(
                float(values["parallel_efficiency"])
                if values["parallel_efficiency"] is not None
                else None
            ),
            cpu_utilization_percent=(
                float(values["cpu_utilization_percent"])
                if values["cpu_utilization_percent"] is not None
                else None
            ),
            memory_high_water_bytes=max(0, int(values["memory_high_water_bytes"] or 0)),
            process_message_bytes=max(0, int(values["process_message_bytes"] or 0)),
            cancellation_requested=bool(values["cancellation_requested"]),
            cache_hit=bool(values["cache_hit"]),
            cached_from_job_id=values["cached_from_job_id"],
            winner_eligible=bool(values["winner_eligible"]),
            worker_id=values["worker_id"],
            claimed_at=cls._lifecycle_datetime(values["claimed_at"]),
            attempt_count=max(
                0,
                int(
                    metadata.get(
                        "attempt_count",
                        1 if values["status"] in {"RUNNING", "RESUMABLE"} else 0,
                    )
                ),
            ),
            max_attempts=max(
                1,
                int(metadata.get("max_attempts", RESEARCH_SEARCH_MAX_ATTEMPTS)),
            ),
            failure_kind=(
                metadata.get("failure_kind")
                if metadata.get("failure_kind") in {"permanent", "transient"}
                else None
            ),
            terminal_summary=terminal_summary,
            metadata=metadata,
        )

    def _read_search_lifecycle_in_transaction(
        self, job_id: str
    ) -> ResearchSearchJobLifecycle | None:
        row = self._connection.execute(
            f"SELECT {', '.join(_SEARCH_LIFECYCLE_COLUMNS)} "
            f"FROM {_SEARCH_LIFECYCLE_TABLE} WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            self._backfill_search_lifecycle_rows(job_id)
            row = self._connection.execute(
                f"SELECT {', '.join(_SEARCH_LIFECYCLE_COLUMNS)} "
                f"FROM {_SEARCH_LIFECYCLE_TABLE} WHERE job_id = ?",
                (job_id,),
            ).fetchone()
        return None if row is None else self._lifecycle_from_row(row)

    def _write_search_lifecycle_in_transaction(
        self, lifecycle: ResearchSearchJobLifecycle
    ) -> None:
        values = {
            "job_id": lifecycle.id,
            "project_id": lifecycle.project_id,
            "created_at": lifecycle.created_at.isoformat(),
            "updated_at": lifecycle.updated_at.isoformat(),
            "status": lifecycle.status,
            "phase": lifecycle.phase,
            "checkpoint": lifecycle.checkpoint,
            "worker_id": lifecycle.worker_id,
            "claimed_at": lifecycle.claimed_at.isoformat()
            if lifecycle.claimed_at
            else None,
            "started_at": lifecycle.started_at.isoformat()
            if lifecycle.started_at
            else None,
            "completed_at": lifecycle.completed_at.isoformat()
            if lifecycle.completed_at
            else None,
            "last_activity_at": lifecycle.last_activity_at.isoformat()
            if lifecycle.last_activity_at
            else None,
            "elapsed_seconds": lifecycle.elapsed_seconds,
            "activity_state": lifecycle.activity_state,
            "work_completed": lifecycle.work_completed,
            "work_total": lifecycle.work_total,
            "work_unit": lifecycle.work_unit,
            "work_rate_per_second": lifecycle.work_rate_per_second,
            "estimated_remaining_seconds": lifecycle.estimated_remaining_seconds,
            "progress": lifecycle.progress,
            "attempted_trials": lifecycle.attempted_trials,
            "completed_trials": lifecycle.completed_trials,
            "failed_trials": lifecycle.failed_trials,
            "planned_trials": lifecycle.planned_trials,
            "invalid_trials": lifecycle.invalid_trials,
            "duplicate_trials": lifecycle.duplicate_trials,
            "rejected_trials": lifecycle.rejected_trials,
            "configured_workers": lifecycle.configured_workers,
            "active_workers": lifecycle.active_workers,
            "queued_trials": lifecycle.queued_trials,
            "completed_throughput_per_second": lifecycle.completed_throughput_per_second,
            "parallel_efficiency": lifecycle.parallel_efficiency,
            "cpu_utilization_percent": lifecycle.cpu_utilization_percent,
            "memory_high_water_bytes": lifecycle.memory_high_water_bytes,
            "process_message_bytes": lifecycle.process_message_bytes,
            "error": lifecycle.error,
            "cancellation_requested": int(lifecycle.cancellation_requested),
            "cache_hit": int(lifecycle.cache_hit),
            "cached_from_job_id": lifecycle.cached_from_job_id,
            "winner_eligible": int(lifecycle.winner_eligible),
            "worker_history_json": json.dumps(
                [
                    entry.model_dump(mode="python")
                    for entry in lifecycle.worker_history[-64:]
                ],
                default=_exact_json_default,
                separators=(",", ":"),
            ),
            "terminal_summary_json": json.dumps(
                (
                    lifecycle.terminal_summary.model_dump(mode="python")
                    if isinstance(
                        lifecycle.terminal_summary,
                        ResearchSearchTerminalSummary,
                    )
                    else lifecycle.terminal_summary
                ),
                default=_exact_json_default,
                separators=(",", ":"),
            ),
            "metadata_json": json.dumps(
                {
                    **lifecycle.metadata,
                    "attempt_count": lifecycle.attempt_count,
                    "max_attempts": lifecycle.max_attempts,
                    "failure_kind": lifecycle.failure_kind,
                },
                default=_exact_json_default,
                separators=(",", ":"),
            ),
        }
        columns = ", ".join(_SEARCH_LIFECYCLE_COLUMNS)
        placeholders = ", ".join(f":{column}" for column in _SEARCH_LIFECYCLE_COLUMNS)
        self._connection.execute(
            f"INSERT OR REPLACE INTO {_SEARCH_LIFECYCLE_TABLE} ({columns}) "
            f"VALUES ({placeholders})",
            values,
        )

    @staticmethod
    def _merge_search_lifecycle(
        job: ResearchSearchJob, lifecycle: ResearchSearchJobLifecycle
    ) -> ResearchSearchJob:
        return job.model_copy(
            update={
                "status": lifecycle.status,
                "created_at": lifecycle.created_at,
                "updated_at": lifecycle.updated_at,
                "started_at": lifecycle.started_at,
                "completed_at": lifecycle.completed_at,
                "elapsed_seconds": lifecycle.elapsed_seconds,
                "last_activity_at": lifecycle.last_activity_at,
                "activity_state": lifecycle.activity_state,
                "work_completed": lifecycle.work_completed,
                "work_total": lifecycle.work_total,
                "work_unit": lifecycle.work_unit,
                "work_rate_per_second": lifecycle.work_rate_per_second,
                "estimated_remaining_seconds": lifecycle.estimated_remaining_seconds,
                "progress": lifecycle.progress,
                "phase": lifecycle.phase,
                "checkpoint": lifecycle.checkpoint,
                "worker_history": [
                    entry.model_dump(mode="python")
                    for entry in lifecycle.worker_history
                ],
                "error": lifecycle.error,
                "attempted_trials": lifecycle.attempted_trials,
                "completed_trials": lifecycle.completed_trials,
                "failed_trials": lifecycle.failed_trials,
                "planned_trials": lifecycle.planned_trials,
                "invalid_trials": lifecycle.invalid_trials,
                "duplicate_trials": lifecycle.duplicate_trials,
                "rejected_trials": lifecycle.rejected_trials,
                "executed_trials": lifecycle.metadata.get(
                    "executed_trials", job.executed_trials
                ),
                "reused_trials": lifecycle.metadata.get(
                    "reused_trials", job.reused_trials
                ),
                "configured_workers": lifecycle.configured_workers,
                "active_workers": lifecycle.active_workers,
                "queued_trials": lifecycle.queued_trials,
                "completed_throughput_per_second": lifecycle.completed_throughput_per_second,
                "parallel_efficiency": lifecycle.parallel_efficiency,
                "cpu_utilization_percent": lifecycle.cpu_utilization_percent,
                "memory_high_water_bytes": lifecycle.memory_high_water_bytes,
                "process_message_bytes": lifecycle.process_message_bytes,
                "diagnostics": dict(
                    lifecycle.metadata.get("diagnostics", job.diagnostics)
                ),
                "cache_hit": lifecycle.cache_hit,
                "cached_from_job_id": lifecycle.cached_from_job_id,
                "winner_eligible": lifecycle.winner_eligible,
                "worker_id": lifecycle.worker_id,
                "claimed_at": lifecycle.claimed_at,
                "attempt_count": lifecycle.attempt_count,
                "max_attempts": lifecycle.max_attempts,
                "failure_kind": lifecycle.failure_kind,
            }
        )

    @staticmethod
    def _merge_search_trial_ledger(
        job: ResearchSearchJob, summary: ResearchSearchJob
    ) -> ResearchSearchJob:
        summary_by_ordinal = {trial.ordinal: trial for trial in summary.trials}
        trials = []
        for trial in job.trials:
            compact = summary_by_ordinal.get(trial.ordinal)
            if compact is None:
                trials.append(trial)
                continue
            trials.append(
                trial.model_copy(
                    update={
                        "parameters": compact.parameters,
                        "configuration_identity": compact.configuration_identity,
                        "planned_engine_configuration_identity": compact.planned_engine_configuration_identity,
                        "engine_configuration_identity": compact.engine_configuration_identity,
                        "status": compact.status,
                        "execution_state": compact.execution_state,
                        "stage": compact.stage,
                        "evidence_level": compact.evidence_level,
                        "compact_outcome": compact.compact_outcome,
                        "neighborhood_id": compact.neighborhood_id,
                        "neighborhood_decision": compact.neighborhood_decision,
                        "hard_gate_state": compact.hard_gate_state,
                        "ranking_eligible": compact.ranking_eligible,
                        "finalist": compact.finalist,
                        "finalist_rationale": compact.finalist_rationale,
                        "evidence_stage_identity": compact.evidence_stage_identity,
                        "finalist_source_ordinal": compact.finalist_source_ordinal,
                        "trial_cache_key": compact.trial_cache_key,
                        "reused_from_job_id": compact.reused_from_job_id,
                        "reused_from_trial_ordinal": compact.reused_from_trial_ordinal,
                        "static_feasibility": compact.static_feasibility,
                        "rejection_reasons": compact.rejection_reasons,
                        "result_id": compact.result_id,
                        "artifact_id": compact.artifact_id,
                        "artifact_digest": compact.artifact_digest,
                        "artifact_byte_length": compact.artifact_byte_length,
                        "artifact_sections": compact.artifact_sections,
                        "result_summary": compact.result_summary,
                        "diagnostics": compact.diagnostics,
                        "error": compact.error,
                    }
                )
            )
        return job.model_copy(update={"trials": trials})

    def _read_search_summary_in_transaction(
        self, job_id: str
    ) -> ResearchSearchJob | None:
        row = self._connection.execute(
            "SELECT summary_json FROM studio_research_search_job_summaries "
            "WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if row is not None:
            summary = ResearchSearchJob.model_validate_json(row[0])
            return self._overlay_search_trial_rows_in_transaction(summary)
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            return None
        summary_payload = self._result_free_search_job_payload_in_transaction(job_id)
        if summary_payload is None:
            return None
        summary = ResearchSearchJob.model_validate_json(summary_payload)
        self._write_search_summary_in_transaction(summary)
        return self._overlay_search_trial_rows_in_transaction(summary)

    def _result_free_search_job_payload_in_transaction(self, job_id: str) -> str | None:
        """Remove only trial result members inside SQLite for legacy reads.

        The compatibility path must keep status/list/heartbeat reads bounded
        even when a pre-Ticket-74 row still contains a large embedded result.
        SQLite removes the known JSON members without constructing a Python
        object graph for the detailed evidence.  The explicit detail adapter
        remains the only path that loads the preserved source body.
        """
        row = self._connection.execute(
            "SELECT payload_json, json_array_length(payload_json, '$.trials') "
            "FROM studio_research_search_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            return None
        payload_json, trial_count = row
        paths = [f"$.trials[{index}].result" for index in range(int(trial_count or 0))]
        if not paths:
            return str(payload_json)
        placeholders = ", ".join("?" for _ in paths)
        result = self._connection.execute(
            f"SELECT json_remove(payload_json, {placeholders}) "
            "FROM studio_research_search_jobs WHERE job_id = ?",
            (*paths, job_id),
        ).fetchone()
        return None if result is None else str(result[0])

    def _write_search_summary_in_transaction(self, job: ResearchSearchJob) -> None:
        summary_payload = json.loads(
            _summary_json(job.model_copy(update={"trials": []}))
        )
        summary_payload["_normalized_trial_count"] = len(job.trials)
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_search_job_summaries "
            "(job_id, updated_at, summary_json) VALUES (?, ?, ?)",
            (
                job.id,
                job.updated_at.isoformat(),
                json.dumps(summary_payload, separators=(",", ":")),
            ),
        )
        self._replace_search_trial_rows_in_transaction(job)

    def _search_trial_row_values(
        self, job: ResearchSearchJob, trial: ResearchSearchTrial
    ) -> tuple[str, str | None]:
        compact = _compact_search_trial(job, trial)
        result_json = (
            json.dumps(
                trial.result,
                default=_exact_json_default,
                separators=(",", ":"),
            )
            if job.result_storage == "embedded"
            and isinstance(trial.result, dict)
            and trial.result
            else None
        )
        return compact.model_dump_json(), result_json

    def _write_search_trial_in_transaction(
        self, job: ResearchSearchJob, trial: ResearchSearchTrial
    ) -> None:
        trial_json, result_json = self._search_trial_row_values(job, trial)
        if job.result_storage == "embedded" and result_json is None:
            existing = self._connection.execute(
                f"SELECT result_json FROM {_SEARCH_TRIAL_LEDGER_TABLE} "
                "WHERE job_id = ? AND trial_ordinal = ?",
                (job.id, trial.ordinal),
            ).fetchone()
            if existing is not None:
                result_json = existing[0]
        self._connection.execute(
            f"INSERT OR REPLACE INTO {_SEARCH_TRIAL_LEDGER_TABLE} "
            "(job_id, trial_ordinal, trial_json, result_json) VALUES (?, ?, ?, ?)",
            (job.id, trial.ordinal, trial_json, result_json),
        )

    def _ensure_search_trial_rows_in_transaction(self, job: ResearchSearchJob) -> None:
        existing = {
            int(row[0])
            for row in self._connection.execute(
                f"SELECT trial_ordinal FROM {_SEARCH_TRIAL_LEDGER_TABLE} "
                "WHERE job_id = ?",
                (job.id,),
            ).fetchall()
        }
        for trial in job.trials:
            if trial.ordinal in existing:
                continue
            trial_json, result_json = self._search_trial_row_values(job, trial)
            self._connection.execute(
                f"INSERT OR IGNORE INTO {_SEARCH_TRIAL_LEDGER_TABLE} "
                "(job_id, trial_ordinal, trial_json, result_json) "
                "VALUES (?, ?, ?, ?)",
                (job.id, trial.ordinal, trial_json, result_json),
            )

    def _replace_search_trial_rows_in_transaction(self, job: ResearchSearchJob) -> None:
        trial_ordinals = {trial.ordinal for trial in job.trials}
        existing_ordinals = {
            int(row[0])
            for row in self._connection.execute(
                f"SELECT trial_ordinal FROM {_SEARCH_TRIAL_LEDGER_TABLE} "
                "WHERE job_id = ?",
                (job.id,),
            ).fetchall()
        }
        for stale_ordinal in existing_ordinals - trial_ordinals:
            self._connection.execute(
                f"DELETE FROM {_SEARCH_TRIAL_LEDGER_TABLE} "
                "WHERE job_id = ? AND trial_ordinal = ?",
                (job.id, stale_ordinal),
            )
        for trial in job.trials:
            self._write_search_trial_in_transaction(job, trial)

    def _overlay_search_trial_rows_in_transaction(
        self, job: ResearchSearchJob
    ) -> ResearchSearchJob:
        rows = self._connection.execute(
            f"SELECT trial_json FROM {_SEARCH_TRIAL_LEDGER_TABLE} "
            "WHERE job_id = ? ORDER BY trial_ordinal",
            (job.id,),
        ).fetchall()
        count_row = self._connection.execute(
            "SELECT json_extract(summary_json, '$._normalized_trial_count') "
            "FROM studio_research_search_job_summaries WHERE job_id = ?",
            (job.id,),
        ).fetchone()
        stored_trial_count = (
            None if count_row is None or count_row[0] is None else int(count_row[0])
        )
        if not rows:
            expected_count = (
                stored_trial_count
                if stored_trial_count is not None
                else max(job.planned_trials, job.preview.generated_trial_count)
            )
            if not job.trials and expected_count > 0:
                raise ResultArtifactIntegrityError(
                    f"normalized Search trial ledger is missing: {job.id}"
                )
            return job
        normalized = [ResearchSearchTrial.model_validate_json(row[0]) for row in rows]
        normalized_ordinals = {trial.ordinal for trial in normalized}
        if stored_trial_count is not None:
            expected_ordinals = set(range(max(0, stored_trial_count)))
        elif job.trials:
            expected_ordinals = {trial.ordinal for trial in job.trials}
        else:
            expected_count = max(job.planned_trials, job.preview.generated_trial_count)
            expected_ordinals = set(range(expected_count))
        if normalized_ordinals != expected_ordinals:
            raise ResultArtifactIntegrityError(
                f"normalized Search trial ledger is incomplete: "
                f"{job.id} has ordinals {sorted(normalized_ordinals)}; "
                f"expected {sorted(expected_ordinals)}"
            )
        by_ordinal = {trial.ordinal: trial for trial in normalized}
        seen: set[int] = set()
        trials = []
        for trial in job.trials:
            current = by_ordinal.get(trial.ordinal, trial)
            trials.append(current)
            seen.add(current.ordinal)
        trials.extend(trial for trial in normalized if trial.ordinal not in seen)
        return job.model_copy(update={"trials": trials})

    def _search_trial_ledger_read_state_in_transaction(
        self, job_id: str
    ) -> tuple[bool, int]:
        """Validate normalized ledger coverage without loading every trial row."""
        summary = self._connection.execute(
            "SELECT json_extract(summary_json, '$._normalized_trial_count'), "
            "json_array_length(summary_json, '$.trials'), "
            "json_extract(summary_json, '$.planned_trials'), "
            "json_extract(summary_json, '$.preview.generated_trial_count') "
            "FROM studio_research_search_job_summaries WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if summary is None:
            summary = self._connection.execute(
                "SELECT NULL, json_array_length(payload_json, '$.trials'), "
                "json_extract(payload_json, '$.planned_trials'), "
                "json_extract(payload_json, '$.preview.generated_trial_count') "
                "FROM studio_research_search_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
        stored_count = (
            None if summary is None or summary[0] is None else int(summary[0])
        )
        legacy_count = int(summary[1] or 0) if summary is not None else 0
        planned_count = int(summary[2] or 0) if summary is not None else 0
        generated_count = int(summary[3] or 0) if summary is not None else 0
        expected_count = (
            stored_count
            if stored_count is not None
            else legacy_count or max(planned_count, generated_count)
        )
        ledger = self._connection.execute(
            f"SELECT COUNT(*), MIN(trial_ordinal), MAX(trial_ordinal) "
            f"FROM {_SEARCH_TRIAL_LEDGER_TABLE} WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        normalized_count = int(ledger[0] or 0)
        if normalized_count:
            if (
                normalized_count != expected_count
                or int(ledger[1]) != 0
                or int(ledger[2]) != expected_count - 1
            ):
                raise ResultArtifactIntegrityError(
                    f"normalized Search trial ledger is incomplete: {job_id} "
                    f"has {normalized_count} of {expected_count} rows"
                )
            return True, normalized_count
        if stored_count is not None:
            if stored_count > 0:
                raise ResultArtifactIntegrityError(
                    f"normalized Search trial ledger is missing: {job_id}"
                )
            return True, 0
        if legacy_count:
            return False, legacy_count
        if expected_count > 0:
            raise ResultArtifactIntegrityError(
                f"normalized Search trial ledger is missing: {job_id}"
            )
        return False, 0

    def _overlay_search_trial_results_in_transaction(
        self, job: ResearchSearchJob
    ) -> ResearchSearchJob:
        rows = self._connection.execute(
            f"SELECT trial_ordinal, result_json FROM {_SEARCH_TRIAL_LEDGER_TABLE} "
            "WHERE job_id = ? AND result_json IS NOT NULL",
            (job.id,),
        ).fetchall()
        if not rows:
            return job
        results = {
            int(ordinal): json.loads(result_json) for ordinal, result_json in rows
        }
        return job.model_copy(
            update={
                "trials": [
                    trial.model_copy(update={"result": results[trial.ordinal]})
                    if trial.ordinal in results
                    else trial
                    for trial in job.trials
                ]
            }
        )

    def save(self, run: StudioBacktestRun) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_backtest_runs VALUES (?, ?, ?)",
            (run.id, run.created_at.isoformat(), run.model_dump_json()),
        )
        self._connection.commit()

    @staticmethod
    def _capacity_datetime(value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None

    def _capacity_job_status_in_transaction(
        self, family: str, job_id: str
    ) -> str | None:
        if family == "research_search":
            row = self._connection.execute(
                f"SELECT status FROM {_SEARCH_LIFECYCLE_TABLE} WHERE job_id = ?",
                (job_id,),
            ).fetchone()
        else:
            table, payload_column = _HEAVY_FAMILY_TABLES[family]
            if family in {"research", "archive_sync"}:
                row = self._connection.execute(
                    f"SELECT json_extract({payload_column}, '$.status') "
                    f"FROM {table} WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
            else:
                row = self._connection.execute(
                    f"SELECT status FROM {table} WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
        return None if row is None else str(row[0])

    def _capacity_model_in_transaction(self, row: tuple[Any, ...]) -> StudioJobCapacity:
        (
            sequence,
            job_id,
            family,
            state,
            _created,
            _updated,
            _token,
            _acquired,
            _heartbeat,
            expires,
            _reason,
        ) = row
        queue_position = None
        blocking_job_id = None
        if state in _HEAVY_CAPACITY_QUEUED_STATES:
            queue_position = max(
                1,
                int(
                    self._connection.execute(
                        f"SELECT COUNT(*) FROM {_HEAVY_CAPACITY_TABLE} "
                        "WHERE state IN ('QUEUED', 'INTERRUPTED') "
                        "AND admission_sequence <= ?",
                        (sequence,),
                    ).fetchone()[0]
                ),
            )
            owner = self._connection.execute(
                f"SELECT job_id FROM {_HEAVY_CAPACITY_TABLE} "
                "WHERE state = 'RUNNING' LIMIT 1"
            ).fetchone()
            blocking_job_id = None if owner is None else str(owner[0])
        return StudioJobCapacity(
            job_id=str(job_id),
            family=str(family),
            capacity_class="HEAVY",
            state=cast(
                Literal["QUEUED", "RUNNING", "INTERRUPTED", "RELEASED", "CANCELLED"],
                state,
            ),
            queue_position=queue_position,
            blocking_job_id=blocking_job_id,
            admission_sequence=int(sequence),
            lease_expires_at=self._capacity_datetime(expires),
        )

    def _capacity_row_in_transaction(self, job_id: str) -> tuple[Any, ...] | None:
        return self._connection.execute(
            f"SELECT admission_sequence, job_id, family, state, created_at, "
            f"updated_at, lease_token, lease_acquired_at, lease_heartbeat_at, "
            f"lease_expires_at, reason FROM {_HEAVY_CAPACITY_TABLE} "
            "WHERE job_id = ?",
            (job_id,),
        ).fetchone()

    def get_heavy_job_capacity(self, job_id: str) -> StudioJobCapacity | None:
        """Read queue/lease facts without opening any job result payload."""
        row = self._capacity_row_in_transaction(job_id)
        return None if row is None else self._capacity_model_in_transaction(row)

    def attach_heavy_job_capacity(self, job: Any, family: str) -> Any:
        """Attach the durable capacity projection to an API job model."""
        if family not in HEAVY_STUDIO_JOB_FAMILIES:
            raise ValueError(f"unclassified Studio job family: {family}")
        return job.model_copy(update={"capacity": self.get_heavy_job_capacity(job.id)})

    @staticmethod
    def _panel_job_retry_exhausted(
        job: PanelRobustnessJob, *, now: datetime
    ) -> PanelRobustnessJob:
        reason = (
            "panel robustness retry budget exhausted "
            f"({job.attempt_count}/{job.max_attempts})"
        )
        if job.error:
            reason = f"{reason}; last failure: {job.error}"
        return job.model_copy(
            update={
                "status": "FAILED",
                "updated_at": now,
                "completed_at": now,
                "phase": "FAILED",
                "checkpoint": "retry-exhausted",
                "error": reason,
                "worker_history": [
                    *job.worker_history,
                    {
                        "attempt": job.attempt_count,
                        "phase": "FAILED",
                        "checkpoint": "retry-exhausted",
                        "error": reason,
                    },
                ],
            }
        )

    def _panel_robustness_lease_is_current(
        self, job_id: str, *, lease_token: str, now: datetime | None = None
    ) -> bool:
        now = now or datetime.now(timezone.utc)
        capacity = self._capacity_row_in_transaction(job_id)
        if (
            capacity is None
            or capacity[2] != "panel_robustness"
            or capacity[3] != "RUNNING"
            or capacity[6] != lease_token
        ):
            return False
        expires_at = self._capacity_datetime(capacity[9])
        return expires_at is not None and expires_at > now

    def queue_panel_robustness_retry(
        self, job_id: str, *, now: datetime | None = None
    ) -> PanelRobustnessJob | None:
        """Queue one explicit retry and reset its shared admission atomically."""
        now = now or datetime.now(timezone.utc)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._connection.execute(
                "SELECT payload_json, status FROM studio_panel_robustness_jobs "
                "WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                self._connection.commit()
                return None
            current = PanelRobustnessJob.model_validate_json(row[0])
            if current.status != "RESUMABLE":
                self._connection.commit()
                return self.attach_heavy_job_capacity(current, "panel_robustness")
            if current.attempt_count >= current.max_attempts:
                failed = self._panel_job_retry_exhausted(current, now=now)
                self._connection.execute(
                    "UPDATE studio_panel_robustness_jobs SET updated_at = ?, "
                    "status = ?, payload_json = ? WHERE job_id = ? AND status = 'RESUMABLE'",
                    (
                        now.isoformat(),
                        failed.status,
                        failed.model_dump_json(),
                        job_id,
                    ),
                )
                capacity = self._capacity_row_in_transaction(job_id)
                if capacity is not None and capacity[2] == "panel_robustness":
                    self._connection.execute(
                        f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'RELEASED', "
                        "lease_token = NULL, lease_acquired_at = NULL, "
                        "lease_heartbeat_at = NULL, lease_expires_at = NULL, "
                        "updated_at = ?, reason = ? WHERE job_id = ?",
                        (now.isoformat(), "panel retry budget exhausted", job_id),
                    )
                self._connection.commit()
                return self.attach_heavy_job_capacity(failed, "panel_robustness")

            queued = current.model_copy(
                update={
                    "status": "QUEUED",
                    "updated_at": now,
                    "completed_at": None,
                    "progress": 0,
                    "phase": "QUEUED",
                    "checkpoint": "retry-requested",
                    "error": None,
                    "worker_history": [
                        *current.worker_history,
                        {
                            "attempt": current.attempt_count + 1,
                            "phase": "QUEUED",
                            "checkpoint": "retry-requested",
                        },
                    ],
                }
            )
            self._connection.execute(
                "UPDATE studio_panel_robustness_jobs SET updated_at = ?, "
                "status = ?, payload_json = ? WHERE job_id = ? AND status = 'RESUMABLE'",
                (now.isoformat(), queued.status, queued.model_dump_json(), job_id),
            )
            capacity = self._capacity_row_in_transaction(job_id)
            if capacity is None:
                self._connection.execute(
                    f"INSERT INTO {_HEAVY_CAPACITY_TABLE} "
                    "(job_id, family, state, created_at, updated_at) "
                    "VALUES (?, 'panel_robustness', 'QUEUED', ?, ?)",
                    (job_id, current.created_at.isoformat(), now.isoformat()),
                )
            elif capacity[2] != "panel_robustness":
                raise ValueError(
                    f"job {job_id} is already admitted as family {capacity[2]}"
                )
            elif capacity[3] == "CANCELLED":
                raise ValueError("a cancelled panel job cannot be retried")
            else:
                self._connection.execute(
                    f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'QUEUED', "
                    "lease_token = NULL, lease_acquired_at = NULL, "
                    "lease_heartbeat_at = NULL, lease_expires_at = NULL, "
                    "updated_at = ?, reason = ? WHERE job_id = ?",
                    (now.isoformat(), "panel retry requested", job_id),
                )
            self._connection.commit()
            return self.attach_heavy_job_capacity(queued, "panel_robustness")
        except Exception:
            self._connection.rollback()
            raise

    def fail_exhausted_resumable_panel_jobs(
        self, *, now: datetime | None = None
    ) -> int:
        """Terminalize exhausted legacy/resumable panel jobs before startup recovery."""
        now = now or datetime.now(timezone.utc)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            rows = self._connection.execute(
                "SELECT job_id, payload_json FROM studio_panel_robustness_jobs "
                "WHERE status = 'RESUMABLE'"
            ).fetchall()
            exhausted = [
                (str(job_id), PanelRobustnessJob.model_validate_json(payload))
                for job_id, payload in rows
            ]
            exhausted = [
                (job_id, job)
                for job_id, job in exhausted
                if job.attempt_count >= job.max_attempts
            ]
            for job_id, job in exhausted:
                failed = self._panel_job_retry_exhausted(job, now=now)
                self._connection.execute(
                    "UPDATE studio_panel_robustness_jobs SET updated_at = ?, "
                    "status = ?, payload_json = ? WHERE job_id = ? AND status = 'RESUMABLE'",
                    (
                        now.isoformat(),
                        failed.status,
                        failed.model_dump_json(),
                        job_id,
                    ),
                )
                capacity = self._capacity_row_in_transaction(job_id)
                if capacity is not None and capacity[2] == "panel_robustness":
                    self._connection.execute(
                        f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'RELEASED', "
                        "lease_token = NULL, lease_acquired_at = NULL, "
                        "lease_heartbeat_at = NULL, lease_expires_at = NULL, "
                        "updated_at = ?, reason = ? WHERE job_id = ?",
                        (now.isoformat(), "panel retry budget exhausted", job_id),
                    )
            self._connection.commit()
            return len(exhausted)
        except Exception:
            self._connection.rollback()
            raise

    def register_heavy_job(
        self, family: str, job_id: str, *, created_at: datetime
    ) -> StudioJobCapacity:
        """Idempotently enqueue a known heavy family in the shared store."""
        if family not in HEAVY_STUDIO_JOB_FAMILIES:
            raise ValueError(f"unclassified Studio job family: {family}")
        now = datetime.now(timezone.utc)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self._capacity_row_in_transaction(job_id)
            if existing is None:
                self._connection.execute(
                    f"INSERT INTO {_HEAVY_CAPACITY_TABLE} "
                    "(job_id, family, state, created_at, updated_at) "
                    "VALUES (?, ?, 'QUEUED', ?, ?)",
                    (job_id, family, created_at.isoformat(), now.isoformat()),
                )
            elif str(existing[2]) != family:
                raise ValueError(
                    f"job {job_id} is already admitted as family {existing[2]}"
                )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        row = self._capacity_row_in_transaction(job_id)
        if row is None:
            raise RuntimeError(f"capacity admission disappeared for {job_id}")
        return self._capacity_model_in_transaction(row)

    def _unfinished_heavy_job_rows_in_transaction(self) -> list[tuple[str, str, str]]:
        rows: list[tuple[str, str, str]] = []
        for family in HEAVY_STUDIO_JOB_FAMILIES:
            if family == "research_search":
                found = self._connection.execute(
                    f"SELECT job_id, created_at, status FROM {_SEARCH_LIFECYCLE_TABLE}"
                ).fetchall()
            else:
                table, payload_column = _HEAVY_FAMILY_TABLES[family]
                if family in {"research", "archive_sync"}:
                    found = self._connection.execute(
                        f"SELECT job_id, json_extract({payload_column}, '$.created_at'), "
                        f"json_extract({payload_column}, '$.status') FROM {table}"
                    ).fetchall()
                else:
                    found = self._connection.execute(
                        f"SELECT job_id, json_extract({payload_column}, '$.created_at'), "
                        f"status FROM {table}"
                    ).fetchall()
            for job_id, created_at, status in found:
                if str(status) in {
                    "QUEUED",
                    "RUNNING",
                    "RESUMABLE",
                    "CANCELLING",
                }:
                    rows.append((str(job_id), family, str(created_at)))
        return sorted(rows, key=lambda item: (item[2], item[0], item[1]))

    def recover_heavy_job_admissions(
        self, *, now: datetime | None = None
    ) -> list[StudioJobCapacity]:
        """Reconcile unfinished families after process exit, deterministically."""
        now = now or datetime.now(timezone.utc)
        now_text = now.isoformat()
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            existing = {
                str(row[1]): row
                for row in self._connection.execute(
                    f"SELECT admission_sequence, job_id, family, state, created_at, "
                    f"updated_at, lease_token, lease_acquired_at, lease_heartbeat_at, "
                    f"lease_expires_at, reason FROM {_HEAVY_CAPACITY_TABLE}"
                ).fetchall()
            }
            for row in existing.values():
                if row[3] == "RUNNING":
                    self._connection.execute(
                        f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'INTERRUPTED', "
                        "lease_token = NULL, lease_acquired_at = NULL, "
                        "lease_heartbeat_at = NULL, lease_expires_at = NULL, "
                        "updated_at = ?, reason = ? WHERE job_id = ?",
                        (now_text, "owner interrupted during restart", row[1]),
                    )
            for (
                job_id,
                family,
                created_at,
            ) in self._unfinished_heavy_job_rows_in_transaction():
                row = existing.get(job_id)
                if row is None:
                    self._connection.execute(
                        f"INSERT INTO {_HEAVY_CAPACITY_TABLE} "
                        "(job_id, family, state, created_at, updated_at) "
                        "VALUES (?, ?, 'QUEUED', ?, ?)",
                        (job_id, family, created_at, now_text),
                    )
                    continue
                status = self._capacity_job_status_in_transaction(family, job_id)
                if status in {"CANCELLED", "COMPLETED", "FAILED"}:
                    if row[3] in (*_HEAVY_CAPACITY_QUEUED_STATES, "RUNNING"):
                        self._connection.execute(
                            f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = ?, "
                            "updated_at = ?, reason = ? WHERE job_id = ?",
                            (
                                "CANCELLED" if status == "CANCELLED" else "RELEASED",
                                now_text,
                                f"job is {status.lower()}",
                                job_id,
                            ),
                        )
                elif row[3] == "RELEASED":
                    self._connection.execute(
                        f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'QUEUED', "
                        "updated_at = ?, reason = ? WHERE job_id = ?",
                        (now_text, "eligible job recovered after release", job_id),
                    )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        return self.list_heavy_job_admissions()

    def list_heavy_job_admissions(self) -> list[StudioJobCapacity]:
        rows = self._connection.execute(
            f"SELECT admission_sequence, job_id, family, state, created_at, "
            f"updated_at, lease_token, lease_acquired_at, lease_heartbeat_at, "
            f"lease_expires_at, reason FROM {_HEAVY_CAPACITY_TABLE} "
            "ORDER BY admission_sequence"
        ).fetchall()
        return [self._capacity_model_in_transaction(row) for row in rows]

    def claim_heavy_job(
        self,
        family: str,
        job_id: str,
        *,
        lease_token: str,
        now: datetime | None = None,
        lease_seconds: int = 60,
    ) -> HeavyJobAdmission | None:
        """Atomically claim the first queued family across the whole Studio."""
        if family not in HEAVY_STUDIO_JOB_FAMILIES:
            raise ValueError(f"unclassified Studio job family: {family}")
        now = now or datetime.now(timezone.utc)
        expires = now + timedelta(seconds=lease_seconds)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._capacity_row_in_transaction(job_id)
            if row is None or row[2] != family:
                self._connection.commit()
                return None
            owner = self._connection.execute(
                f"SELECT admission_sequence, job_id, family, state, created_at, "
                f"updated_at, lease_token, lease_acquired_at, lease_heartbeat_at, "
                f"lease_expires_at, reason FROM {_HEAVY_CAPACITY_TABLE} "
                "WHERE state = 'RUNNING' LIMIT 1"
            ).fetchone()
            if owner is not None and owner[1] != job_id:
                owner_expiry = self._capacity_datetime(owner[9])
                if owner_expiry is None or owner_expiry <= now:
                    self._connection.execute(
                        f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'INTERRUPTED', "
                        "lease_token = NULL, lease_acquired_at = NULL, "
                        "lease_heartbeat_at = NULL, lease_expires_at = NULL, "
                        "updated_at = ?, reason = ? WHERE job_id = ?",
                        (now.isoformat(), "stale owner reclaimed", owner[1]),
                    )
                else:
                    capacity = self._capacity_model_in_transaction(row)
                    self._connection.commit()
                    return HeavyJobAdmission(
                        job_id,
                        family,
                        capacity.state,
                        False,
                        capacity.admission_sequence or 0,
                        capacity.queue_position,
                        str(owner[1]),
                        None,
                        owner_expiry,
                    )
            if row[3] == "RUNNING":
                if row[6] == lease_token:
                    self._connection.commit()
                    return HeavyJobAdmission(
                        job_id,
                        family,
                        "RUNNING",
                        True,
                        int(row[0]),
                        None,
                        None,
                        lease_token,
                        self._capacity_datetime(row[9]),
                    )
                current_expiry = self._capacity_datetime(row[9])
                if current_expiry is None or current_expiry <= now:
                    self._connection.execute(
                        f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'INTERRUPTED', "
                        "lease_token = NULL, lease_acquired_at = NULL, "
                        "lease_heartbeat_at = NULL, lease_expires_at = NULL, "
                        "updated_at = ?, reason = ? WHERE job_id = ?",
                        (now.isoformat(), "stale owner reclaimed", job_id),
                    )
                    row = self._capacity_row_in_transaction(job_id)
                    if row is None:
                        self._connection.commit()
                        return None
                else:
                    self._connection.commit()
                    capacity = self._capacity_model_in_transaction(row)
                    return HeavyJobAdmission(
                        job_id,
                        family,
                        capacity.state,
                        False,
                        capacity.admission_sequence or 0,
                        capacity.queue_position,
                        capacity.blocking_job_id,
                        None,
                        capacity.lease_expires_at,
                    )
            status = self._capacity_job_status_in_transaction(family, job_id)
            if status in {"CANCELLED", "COMPLETED", "FAILED"}:
                self._connection.execute(
                    f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = ?, updated_at = ?, "
                    "reason = ? WHERE job_id = ?",
                    (
                        "CANCELLED" if status == "CANCELLED" else "RELEASED",
                        now.isoformat(),
                        "job is not executable",
                        job_id,
                    ),
                )
                self._connection.commit()
                return None
            first = self._connection.execute(
                f"SELECT admission_sequence, job_id, family FROM {_HEAVY_CAPACITY_TABLE} "
                "WHERE state IN ('QUEUED', 'INTERRUPTED') "
                "ORDER BY admission_sequence LIMIT 1"
            ).fetchone()
            if first is None or first[1] != job_id:
                capacity = self._capacity_model_in_transaction(row)
                self._connection.commit()
                return HeavyJobAdmission(
                    job_id,
                    family,
                    capacity.state,
                    False,
                    capacity.admission_sequence or 0,
                    capacity.queue_position,
                    capacity.blocking_job_id,
                    None,
                    capacity.lease_expires_at,
                )
            self._connection.execute(
                f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'RUNNING', "
                "lease_token = ?, lease_acquired_at = ?, lease_heartbeat_at = ?, "
                "lease_expires_at = ?, updated_at = ?, reason = NULL WHERE job_id = ?",
                (
                    lease_token,
                    now.isoformat(),
                    now.isoformat(),
                    expires.isoformat(),
                    now.isoformat(),
                    job_id,
                ),
            )
            self._connection.commit()
            return HeavyJobAdmission(
                job_id,
                family,
                "RUNNING",
                True,
                int(row[0]),
                None,
                None,
                lease_token,
                expires,
            )
        except Exception:
            self._connection.rollback()
            raise

    def renew_heavy_job(
        self,
        job_id: str,
        *,
        lease_token: str,
        now: datetime | None = None,
        lease_seconds: int = 60,
    ) -> bool:
        now = now or datetime.now(timezone.utc)
        updated = self._connection.execute(
            f"UPDATE {_HEAVY_CAPACITY_TABLE} SET lease_heartbeat_at = ?, "
            "lease_expires_at = ?, updated_at = ? "
            "WHERE job_id = ? AND state = 'RUNNING' AND lease_token = ?",
            (
                now.isoformat(),
                (now + timedelta(seconds=lease_seconds)).isoformat(),
                now.isoformat(),
                job_id,
                lease_token,
            ),
        ).rowcount
        self._connection.commit()
        return updated == 1

    def release_heavy_job(
        self,
        job_id: str,
        *,
        lease_token: str,
        now: datetime | None = None,
        reason: str = "executor released capacity",
    ) -> bool:
        """Release one owner exactly once; a stale/double release is a no-op."""
        now = now or datetime.now(timezone.utc)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            updated = self._connection.execute(
                f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'RELEASED', "
                "lease_token = NULL, lease_acquired_at = NULL, "
                "lease_heartbeat_at = NULL, lease_expires_at = NULL, "
                "updated_at = ?, reason = ? "
                "WHERE job_id = ? AND state = 'RUNNING' AND lease_token = ?",
                (now.isoformat(), reason, job_id, lease_token),
            ).rowcount
            self._connection.commit()
            return updated == 1
        except Exception:
            self._connection.rollback()
            raise

    def cancel_heavy_job(
        self, job_id: str, *, now: datetime | None = None
    ) -> StudioJobCapacity | None:
        """Cancel queued capacity without touching an active owner."""
        now = now or datetime.now(timezone.utc)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._capacity_row_in_transaction(job_id)
            if row is not None and row[3] in _HEAVY_CAPACITY_QUEUED_STATES:
                self._connection.execute(
                    f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'CANCELLED', "
                    "updated_at = ?, reason = ? WHERE job_id = ?",
                    (now.isoformat(), "queued cancellation", job_id),
                )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        return self.get_heavy_job_capacity(job_id)

    def next_heavy_job(self) -> tuple[str, str] | None:
        rows = self._connection.execute(
            f"SELECT job_id, family FROM {_HEAVY_CAPACITY_TABLE} "
            "WHERE state IN ('QUEUED', 'INTERRUPTED') ORDER BY admission_sequence"
        ).fetchall()
        for job_id, family in rows:
            status = self._capacity_job_status_in_transaction(str(family), str(job_id))
            if status is None or status in {
                "QUEUED",
                "RUNNING",
                "RESUMABLE",
                "CANCELLING",
            }:
                return str(family), str(job_id)
        return None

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
        job = None if row is None else ResearchJob.model_validate(json.loads(row[0]))
        return None if job is None else self.attach_heavy_job_capacity(job, "research")

    def list_jobs(self) -> list[ResearchJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_research_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [
            self.attach_heavy_job_capacity(
                ResearchJob.model_validate(json.loads(row[0])), "research"
            )
            for row in rows
        ]

    def save_project(self, project: ResearchProject) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_projects VALUES (?, ?, ?)",
            (project.id, project.updated_at.isoformat(), project.model_dump_json()),
        )
        self._connection.commit()

    def update_project_atomic(
        self,
        project: ResearchProject,
        *,
        expected_revision: int,
        preserve_resume_step: bool = False,
    ) -> ResearchProject:
        """Replace project inputs under revision CAS, optionally retaining cursor."""
        if project.revision != expected_revision + 1:
            raise ValueError("updated project revision must advance exactly once")

        try:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT payload_json FROM studio_research_projects WHERE project_id = ?",
                (project.id,),
            ).fetchone()
            if row is None:
                raise ProjectRevisionConflictError(expected_revision, 0)
            current = ResearchProject.model_validate(json.loads(row[0]))
            if current.revision != expected_revision:
                raise ProjectRevisionConflictError(expected_revision, current.revision)
            if preserve_resume_step:
                project = project.model_copy(
                    update={"resume_step": current.resume_step}
                )
            cursor = self._connection.execute(
                "UPDATE studio_research_projects "
                "SET updated_at = ?, payload_json = ? WHERE project_id = ?",
                (
                    project.updated_at.isoformat(),
                    project.model_dump_json(),
                    project.id,
                ),
            )
            if cursor.rowcount != 1:
                raise ProjectRevisionConflictError(expected_revision, 0)
            self._connection.commit()
            return project
        except Exception:
            if self._connection.in_transaction:
                self._connection.rollback()
            raise

    def update_project_resume_step(
        self, project_id: str, resume_step: ResearchProjectStep
    ) -> ResearchProject | None:
        """Persist navigation state without changing the project's revision."""
        if not project_id:
            raise ValueError("project_id is required")
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT payload_json FROM studio_research_projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            if row is None:
                self._connection.commit()
                return None
            current = ResearchProject.model_validate(json.loads(row[0]))
            updated = current.model_copy(update={"resume_step": resume_step})
            cursor = self._connection.execute(
                "UPDATE studio_research_projects SET payload_json = ? WHERE project_id = ?",
                (updated.model_dump_json(), project_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("project resume cursor update did not persist")
            self._connection.commit()
            return updated
        except Exception:
            if self._connection.in_transaction:
                self._connection.rollback()
            raise

    def get_project(self, project_id: str) -> ResearchProject | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_projects WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        return (
            None if row is None else ResearchProject.model_validate(json.loads(row[0]))
        )

    def _save_immutable_candidate_record(
        self,
        *,
        table: str,
        id_column: str,
        record_kind: str,
        project_id: str,
        record_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Insert one project-owned immutable record, or verify its exact reuse."""
        if not project_id or not record_id:
            raise ValueError("project_id and backend-assigned record_id are required")
        if not isinstance(payload, dict):
            raise TypeError("immutable candidate record payload must be a JSON object")
        payload_json = canonical_json(payload).decode("utf-8")
        identity_bytes = canonical_json(
            {"project_id": project_id, "record_id": record_id, "payload": payload}
        )
        digest = "sha256:" + hashlib.sha256(identity_bytes).hexdigest()
        created_at = datetime.now(timezone.utc).isoformat()
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            project = self._connection.execute(
                "SELECT 1 FROM studio_research_projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            if project is None:
                raise KeyError(project_id)
            existing = self._connection.execute(
                f"SELECT content_digest, created_at, payload_json FROM {table} "
                f"WHERE project_id = ? AND {id_column} = ?",
                (project_id, record_id),
            ).fetchone()
            if existing is not None:
                existing_digest, existing_created_at, existing_payload = existing
                if existing_digest != digest or existing_payload != payload_json:
                    raise ImmutableResearchRecordConflictError(record_kind, record_id)
                self._connection.commit()
                return {
                    "project_id": project_id,
                    f"{record_kind}_id": record_id,
                    "content_digest": digest,
                    "created_at": str(existing_created_at),
                    "payload": json.loads(existing_payload),
                }
            self._connection.execute(
                f"INSERT INTO {table} "
                f"(project_id, {id_column}, content_digest, created_at, payload_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (project_id, record_id, digest, created_at, payload_json),
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        return {
            "project_id": project_id,
            f"{record_kind}_id": record_id,
            "content_digest": digest,
            "created_at": created_at,
            "payload": json.loads(payload_json),
        }

    def _get_immutable_candidate_record(
        self,
        *,
        table: str,
        id_column: str,
        record_kind: str,
        project_id: str,
        record_id: str,
    ) -> dict[str, Any] | None:
        row = self._connection.execute(
            f"SELECT content_digest, created_at, payload_json FROM {table} "
            f"WHERE project_id = ? AND {id_column} = ?",
            (project_id, record_id),
        ).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(row[2])
            expected_digest = (
                "sha256:"
                + hashlib.sha256(
                    canonical_json(
                        {
                            "project_id": project_id,
                            "record_id": record_id,
                            "payload": payload,
                        }
                    )
                ).hexdigest()
            )
        except (ValueError, TypeError) as exc:
            raise ResultArtifactIntegrityError(
                "immutable candidate record is malformed"
            ) from exc
        if expected_digest != str(row[0]):
            raise ResultArtifactIntegrityError(
                "immutable candidate record content digest mismatch"
            )
        return {
            "project_id": project_id,
            f"{record_kind}_id": record_id,
            "content_digest": str(row[0]),
            "created_at": str(row[1]),
            "payload": payload,
        }

    def save_ticket16_development_artifact(
        self, artifact: dict[str, Any]
    ) -> dict[str, Any]:
        """Insert one standalone development Ticket 16 artifact, or verify reuse.

        This intentionally has its own namespace and exact identity tuple. A
        Ticket 17 panel projection or an ordinary Search trial artifact cannot
        be stored through this seam.
        """
        _validate_ticket16_development_artifact(artifact)
        identity_fields = (
            "project_id",
            "search_job_id",
            "trial_ordinal",
            "search_family_identity",
            "candidate_configuration_identity",
            "engine_configuration_identity",
            "selection_id",
            "source_dataset_identity",
            "source_range_identity",
            "development_dataset_identity",
            "development_range_identity",
        )
        payload_json = canonical_json(dict(artifact)).decode("utf-8")
        digest = "sha256:" + hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        created_at = datetime.now(timezone.utc).isoformat()
        identity = tuple(artifact[field] for field in identity_fields)
        (
            project_id,
            search_job_id,
            trial_ordinal,
            family,
            candidate,
            engine,
            selection_id,
            source_dataset,
            source_range,
            development_dataset,
            development_range,
        ) = identity
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            if (
                self._connection.execute(
                    "SELECT 1 FROM studio_research_projects WHERE project_id = ?",
                    (project_id,),
                ).fetchone()
                is None
            ):
                raise KeyError(project_id)
            existing = self._connection.execute(
                "SELECT search_family_identity, candidate_configuration_identity, "
                "engine_configuration_identity, selection_id, source_dataset_identity, "
                "source_range_identity, "
                "development_dataset_identity, development_range_identity, content_digest, "
                "artifact_json, created_at "
                "FROM studio_research_ticket16_artifacts "
                "WHERE project_id = ? AND search_job_id = ? AND trial_ordinal = ?",
                (project_id, search_job_id, trial_ordinal),
            ).fetchone()
            if existing is not None:
                existing_identity = tuple(existing[:8])
                if (
                    existing_identity
                    != (
                        family,
                        candidate,
                        engine,
                        selection_id,
                        source_dataset,
                        source_range,
                        development_dataset,
                        development_range,
                    )
                    or existing[8] != digest
                    or existing[9] != payload_json
                ):
                    raise ImmutableResearchRecordConflictError(
                        "ticket16 artifact", f"{search_job_id}:{trial_ordinal}"
                    )
                self._connection.commit()
                return {
                    **dict(artifact),
                    "content_digest": digest,
                    "created_at": str(existing[10]),
                }
            self._connection.execute(
                "INSERT INTO studio_research_ticket16_artifacts "
                "(project_id, search_job_id, trial_ordinal, search_family_identity, "
                "candidate_configuration_identity, engine_configuration_identity, "
                "selection_id, source_dataset_identity, source_range_identity, "
                "development_dataset_identity, development_range_identity, content_digest, "
                "artifact_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*identity, digest, payload_json, created_at),
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        return {**dict(artifact), "content_digest": digest, "created_at": created_at}

    def get_ticket16_development_artifact(self, lookup: Any) -> dict[str, Any] | None:
        """Retrieve only the artifact matching every supplied development identity."""

        def field(name: str) -> Any:
            return (
                lookup.get(name)
                if isinstance(lookup, Mapping)
                else getattr(lookup, name, None)
            )

        if field("artifact_kind") != "ticket16-standalone-development/v1":
            return None
        names = (
            "project_id",
            "search_job_id",
            "trial_ordinal",
            "search_family_identity",
            "candidate_configuration_identity",
            "engine_configuration_identity",
            "selection_id",
            "source_dataset_identity",
            "source_range_identity",
        )
        identity = tuple(field(name) for name in names)
        if any(value is None for value in identity):
            return None
        row = self._connection.execute(
            "SELECT content_digest, artifact_json FROM studio_research_ticket16_artifacts "
            "WHERE project_id = ? AND search_job_id = ? AND trial_ordinal = ? "
            "AND search_family_identity = ? AND candidate_configuration_identity = ? "
            "AND engine_configuration_identity = ? AND selection_id = ? "
            "AND source_dataset_identity = ? AND source_range_identity = ?",
            identity,
        ).fetchone()
        if row is None:
            return None
        digest, payload_json = str(row[0]), str(row[1])
        artifact = json.loads(payload_json)
        if not isinstance(artifact, dict):
            raise ResultArtifactIntegrityError(
                "standalone Ticket 16 artifact is not an object"
            )
        canonical_payload = canonical_json(artifact)
        actual = "sha256:" + hashlib.sha256(canonical_payload).hexdigest()
        if canonical_payload.decode("utf-8") != payload_json or actual != digest:
            raise ResultArtifactIntegrityError(
                "standalone Ticket 16 artifact digest mismatch"
            )
        artifact_identity = (
            artifact.get("project_id"),
            artifact.get("search_job_id"),
            artifact.get("trial_ordinal"),
            artifact.get("search_family_identity"),
            artifact.get("candidate_configuration_identity"),
            artifact.get("engine_configuration_identity"),
            artifact.get("selection_id"),
            artifact.get("source_dataset_identity"),
            artifact.get("source_range_identity"),
        )
        if artifact_identity != identity:
            raise ResultArtifactIntegrityError(
                "standalone Ticket 16 artifact content identity mismatch"
            )
        try:
            _validate_ticket16_development_artifact(artifact)
        except ValueError as exc:
            raise ResultArtifactIntegrityError(
                "standalone Ticket 16 artifact content is invalid"
            ) from exc
        return {**artifact, "content_digest": digest}

    def save_candidate_decision(
        self, project_id: str, decision_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Persist a project-scoped immutable decision; identity is backend-assigned."""
        return self._save_immutable_candidate_record(
            table="studio_research_candidate_decisions",
            id_column="decision_id",
            record_kind="decision",
            project_id=project_id,
            record_id=decision_id,
            payload=payload,
        )

    def bind_candidate_decision_atomic(
        self,
        project: ResearchProject,
        decision_id: str,
        payload: dict[str, Any],
        *,
        expected_revision: int,
        precommit_revalidate: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Insert a decision and bind its project state in one CAS transaction.

        The supplied project is the proposed next revision. Its identity,
        candidate reference, and lifecycle are checked here so callers cannot
        persist a decision without atomically publishing the matching project
        state. A retry is accepted only when the exact immutable record is
        already bound at the next revision.
        """
        if project.revision != expected_revision + 1:
            raise ValueError(
                "candidate decision project revision must increment by one"
            )
        if project.lifecycle_state != "candidate_selected":
            raise ValueError(
                "candidate decision must transition project to candidate_selected"
            )
        if project.references.candidate != decision_id:
            raise ValueError(
                "candidate decision project reference must match decision_id"
            )
        return self._bind_candidate_record_atomic(
            table="studio_research_candidate_decisions",
            id_column="decision_id",
            record_kind="decision",
            project=project,
            record_id=decision_id,
            payload=payload,
            expected_revision=expected_revision,
            precommit_revalidate=precommit_revalidate,
        )

    def bind_candidate_handoff_atomic(
        self,
        project: ResearchProject,
        handoff_id: str,
        payload: dict[str, Any],
        *,
        expected_revision: int,
        precommit_revalidate: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Insert a preparation-only handoff and advance project state atomically."""
        if project.revision != expected_revision + 1:
            raise ValueError("candidate handoff project revision must increment by one")
        if project.lifecycle_state != "handed_off":
            raise ValueError("candidate handoff must transition project to handed_off")
        if not project.references.candidate:
            raise ValueError("candidate handoff requires a bound candidate decision")
        if payload.get("decision_id") != project.references.candidate:
            raise ValueError(
                "candidate handoff decision_id must match project reference"
            )
        if payload.get("preparation_only") is not True:
            raise ValueError("candidate handoff must be marked preparation_only")
        return self._bind_candidate_record_atomic(
            table="studio_research_candidate_handoffs",
            id_column="handoff_id",
            record_kind="handoff",
            project=project,
            record_id=handoff_id,
            payload=payload,
            expected_revision=expected_revision,
            precommit_revalidate=precommit_revalidate,
        )

    def _bind_candidate_record_atomic(
        self,
        *,
        table: str,
        id_column: str,
        record_kind: str,
        project: ResearchProject,
        record_id: str,
        payload: dict[str, Any],
        expected_revision: int,
        precommit_revalidate: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """CAS a project update and immutable candidate record as one unit."""
        project_id = project.id
        if not record_id:
            raise ValueError("backend-assigned record_id is required")
        if not isinstance(payload, dict):
            raise TypeError("immutable candidate record payload must be a JSON object")
        payload_json = canonical_json(payload).decode("utf-8")
        digest = (
            "sha256:"
            + hashlib.sha256(
                canonical_json(
                    {
                        "project_id": project_id,
                        "record_id": record_id,
                        "payload": payload,
                    }
                )
            ).hexdigest()
        )
        created_at = datetime.now(timezone.utc).isoformat()
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            row = self._connection.execute(
                "SELECT payload_json FROM studio_research_projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            if row is None:
                raise KeyError(project_id)
            current = ResearchProject.model_validate(json.loads(row[0]))
            existing = self._connection.execute(
                f"SELECT content_digest, created_at, payload_json FROM {table} "
                f"WHERE project_id = ? AND {id_column} = ?",
                (project_id, record_id),
            ).fetchone()
            if existing is not None:
                old_digest, old_created_at, old_payload = existing
                if old_digest != digest or old_payload != payload_json:
                    raise ImmutableResearchRecordConflictError(record_kind, record_id)
                already_bound = (
                    current.revision == project.revision
                    and current.lifecycle_state == project.lifecycle_state
                    and current == project
                )
                if already_bound:
                    self._connection.commit()
                    return {
                        "project_id": project_id,
                        f"{record_kind}_id": record_id,
                        "content_digest": digest,
                        "created_at": str(old_created_at),
                        "payload": json.loads(old_payload),
                    }
            if current.revision != expected_revision:
                raise ProjectRevisionConflictError(expected_revision, current.revision)
            if project.revision != expected_revision + 1:
                raise ValueError("candidate project revision must increment by one")
            if record_kind == "decision":
                if (
                    current.lifecycle_state != "completed"
                    or current.references.candidate
                ):
                    raise ValueError(
                        "candidate decision requires an unselected completed project"
                    )
                expected_references = current.references.model_copy(
                    update={"candidate": record_id}
                )
                if project.references != expected_references:
                    raise ValueError(
                        "candidate decision cannot change unrelated project references"
                    )
                if (
                    project.resume_step != current.resume_step
                    or project.name != current.name
                ):
                    raise ValueError(
                        "candidate decision cannot change unrelated project fields"
                    )
            elif record_kind == "handoff":
                if (
                    current.lifecycle_state != "candidate_selected"
                    or current.references.candidate != project.references.candidate
                ):
                    raise ValueError(
                        "candidate handoff requires the currently selected decision"
                    )
                if project.references != current.references:
                    raise ValueError(
                        "candidate handoff cannot change project references"
                    )
                if (
                    project.resume_step != current.resume_step
                    or project.name != current.name
                ):
                    raise ValueError(
                        "candidate handoff cannot change unrelated project fields"
                    )
            if record_kind == "handoff":
                decision_id = project.references.candidate
                decision = self._connection.execute(
                    "SELECT 1 FROM studio_research_candidate_decisions "
                    "WHERE project_id = ? AND decision_id = ?",
                    (project_id, decision_id),
                ).fetchone()
                if decision is None:
                    raise ValueError("candidate handoff references an unknown decision")
            if precommit_revalidate is not None:
                precommit_revalidate()
                if not self._connection.in_transaction:
                    raise RuntimeError(
                        "candidate evidence revalidation released the Studio transaction"
                    )
            if existing is None:
                self._connection.execute(
                    f"INSERT INTO {table} "
                    f"(project_id, {id_column}, content_digest, created_at, payload_json) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (project_id, record_id, digest, created_at, payload_json),
                )
            self._connection.execute(
                "UPDATE studio_research_projects SET updated_at = ?, payload_json = ? "
                "WHERE project_id = ?",
                (project.updated_at.isoformat(), project.model_dump_json(), project_id),
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        return {
            "project_id": project_id,
            f"{record_kind}_id": record_id,
            "content_digest": digest,
            "created_at": created_at,
            "payload": json.loads(payload_json),
        }

    def get_candidate_decision(
        self, project_id: str, decision_id: str
    ) -> dict[str, Any] | None:
        """Read one immutable candidate decision within its project boundary."""
        return self._get_immutable_candidate_record(
            table="studio_research_candidate_decisions",
            id_column="decision_id",
            record_kind="decision",
            project_id=project_id,
            record_id=decision_id,
        )

    def list_candidate_decisions(self, project_id: str) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            "SELECT decision_id FROM studio_research_candidate_decisions "
            "WHERE project_id = ? ORDER BY created_at, decision_id",
            (project_id,),
        ).fetchall()
        return [
            record
            for (decision_id,) in rows
            if (record := self.get_candidate_decision(project_id, str(decision_id)))
            is not None
        ]

    def save_candidate_handoff(
        self, project_id: str, handoff_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Persist a prepared immutable handoff manifest, without runtime actions."""
        return self._save_immutable_candidate_record(
            table="studio_research_candidate_handoffs",
            id_column="handoff_id",
            record_kind="handoff",
            project_id=project_id,
            record_id=handoff_id,
            payload=payload,
        )

    def get_candidate_handoff(
        self, project_id: str, handoff_id: str
    ) -> dict[str, Any] | None:
        """Read one prepared handoff manifest within its project boundary."""
        return self._get_immutable_candidate_record(
            table="studio_research_candidate_handoffs",
            id_column="handoff_id",
            record_kind="handoff",
            project_id=project_id,
            record_id=handoff_id,
        )

    def list_candidate_handoffs(self, project_id: str) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            "SELECT handoff_id FROM studio_research_candidate_handoffs "
            "WHERE project_id = ? ORDER BY created_at, handoff_id",
            (project_id,),
        ).fetchall()
        return [
            record
            for (handoff_id,) in rows
            if (record := self.get_candidate_handoff(project_id, str(handoff_id)))
            is not None
        ]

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

    def get_configuration(
        self, configuration_id: str
    ) -> ResearchConfigurationRecord | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_configurations WHERE configuration_id = ?",
            (configuration_id,),
        ).fetchone()
        return (
            None
            if row is None
            else ResearchConfigurationRecord.model_validate(json.loads(row[0]))
        )

    def list_configurations(
        self, project_id: str | None = None
    ) -> list[ResearchConfigurationRecord]:
        if project_id is None:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_configurations ORDER BY created_at DESC"
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_configurations WHERE project_id = ? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [
            ResearchConfigurationRecord.model_validate(json.loads(row[0]))
            for row in rows
        ]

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

    def get_benchmark_artifact(
        self, artifact_id: str
    ) -> ResearchBenchmarkArtifact | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_artifacts "
            "WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchone()
        return (
            None
            if row is None
            else ResearchBenchmarkArtifact.model_validate_json(row[0])
        )

    def latest_benchmark_artifact_by_cache_key(
        self, cache_key: str, project_id: str | None = None
    ) -> ResearchBenchmarkArtifact | None:
        if project_id is None:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_benchmark_artifacts "
                "WHERE cache_key = ? ORDER BY created_at DESC",
                (cache_key,),
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_benchmark_artifacts "
                "WHERE cache_key = ? "
                "AND json_extract(payload_json, '$.request.project_id') = ? "
                "ORDER BY created_at DESC",
                (cache_key, project_id),
            ).fetchall()
        for candidate in rows:
            artifact = ResearchBenchmarkArtifact.model_validate_json(candidate[0])
            if project_id is None or (
                artifact.request is not None
                and artifact.request.project_id == project_id
            ):
                return artifact
        return None

    def list_benchmark_artifacts(
        self, project_id: str | None = None
    ) -> list[ResearchBenchmarkArtifact]:
        if project_id is None:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_benchmark_artifacts "
                "ORDER BY created_at DESC"
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_benchmark_artifacts "
                "WHERE json_extract(payload_json, '$.request.project_id') = ? "
                "ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [ResearchBenchmarkArtifact.model_validate_json(row[0]) for row in rows]

    def save_benchmark_job(self, job: ResearchBenchmarkJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_benchmark_jobs "
            "(job_id, updated_at, status, cache_key, payload_json) VALUES (?, ?, ?, ?, ?)",
            (
                job.id,
                job.updated_at.isoformat(),
                job.status,
                job.identity.cache_key,
                _exact_model_json(job),
            ),
        )
        self._connection.commit()

    def get_benchmark_job(self, job_id: str) -> ResearchBenchmarkJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        job = None if row is None else ResearchBenchmarkJob.model_validate_json(row[0])
        return (
            None if job is None else self.attach_heavy_job_capacity(job, "benchmarks")
        )

    def list_benchmark_jobs(
        self, project_id: str | None = None
    ) -> list[ResearchBenchmarkJob]:
        if project_id is None:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_benchmark_jobs "
                "ORDER BY updated_at DESC"
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_research_benchmark_jobs "
                "WHERE json_extract(payload_json, '$.request.project_id') = ? "
                "ORDER BY updated_at DESC",
                (project_id,),
            ).fetchall()
        return [
            self.attach_heavy_job_capacity(
                ResearchBenchmarkJob.model_validate_json(row[0]), "benchmarks"
            )
            for row in rows
        ]

    @staticmethod
    def _durable_job_state(status: str, phase: str | None) -> str:
        """Normalize backend lifecycle facts for compact operator visibility."""
        if status == "RESUMABLE" and (phase or "").upper() == "INTERRUPTED":
            return "INTERRUPTED"
        return status

    @staticmethod
    def _durable_job_reason(
        state: str, error: str | None, phase: str | None, checkpoint: str | None
    ) -> str:
        if error:
            return error
        if state == "INTERRUPTED":
            return "Worker stopped at a durable checkpoint; the job can be resumed."
        if state == "RESUMABLE":
            return "Work is resumable from the durable checkpoint."
        if state == "QUEUED":
            return "Queued for backend execution."
        if state == "RUNNING":
            return f"Backend is running {phase or 'the declared work plan'}."
        if state == "CANCELLING":
            return "Cancellation requested; the backend is finalizing at a checkpoint."
        if state == "COMPLETED":
            return f"Backend completed at {checkpoint or phase or 'the terminal checkpoint'}."
        if state == "CANCELLED":
            return f"Backend cancellation completed at {checkpoint or phase or 'the terminal checkpoint'}."
        return "Backend marked this durable job as failed."

    def list_project_durable_job_summaries(
        self, project_id: str, *, limit: int = 20
    ) -> ResearchDurableJobSummaryResponse:
        """Read bounded project-owned lifecycle/identity facts from this store.

        Search jobs use the Ticket 72 lifecycle table. Benchmark identity is
        extracted by SQLite from the existing job row, so this method never
        materializes a benchmark artifact or a search trial ledger.
        """
        if not project_id:
            raise ValueError("project_id is required")
        bounded_limit = max(1, min(limit, 100))
        self._backfill_missing_search_lifecycle_rows()
        search_rows = self._connection.execute(
            f"""
            SELECT
                lifecycle.job_id,
                lifecycle.project_id,
                lifecycle.status,
                lifecycle.created_at,
                lifecycle.updated_at,
                lifecycle.started_at,
                lifecycle.completed_at,
                lifecycle.elapsed_seconds,
                lifecycle.progress,
                lifecycle.phase,
                lifecycle.checkpoint,
                lifecycle.error,
                lifecycle.work_completed,
                lifecycle.work_total,
                lifecycle.work_unit,
                json_extract(lifecycle.metadata_json, '$.identity.family')
            FROM {_SEARCH_LIFECYCLE_TABLE} AS lifecycle
            WHERE lifecycle.project_id = ?
            ORDER BY lifecycle.updated_at DESC
            LIMIT ?
            """,
            (project_id, bounded_limit),
        ).fetchall()
        benchmark_rows = self._connection.execute(
            """
            SELECT
                json_extract(payload_json, '$.id'),
                json_extract(payload_json, '$.request.project_id'),
                json_extract(payload_json, '$.status'),
                json_extract(payload_json, '$.created_at'),
                json_extract(payload_json, '$.updated_at'),
                json_extract(payload_json, '$.started_at'),
                json_extract(payload_json, '$.completed_at'),
                json_extract(payload_json, '$.elapsed_seconds'),
                json_extract(payload_json, '$.progress'),
                json_extract(payload_json, '$.phase'),
                json_extract(payload_json, '$.checkpoint'),
                json_extract(payload_json, '$.error'),
                json_extract(payload_json, '$.request.kind'),
                json_extract(payload_json, '$.artifact.artifact_id')
            FROM studio_research_benchmark_jobs
            WHERE json_extract(payload_json, '$.request.project_id') = ?
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (project_id, bounded_limit),
        ).fetchall()
        total_row = self._connection.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM studio_research_search_job_lifecycle WHERE project_id = ?)
                +
                (SELECT COUNT(*) FROM studio_research_benchmark_jobs
                 WHERE json_extract(payload_json, '$.request.project_id') = ?)
            """,
            (project_id, project_id),
        ).fetchone()

        summaries: list[ResearchDurableJobSummary] = []
        for row in search_rows:
            (
                job_id,
                owner_project_id,
                lifecycle_status,
                created_at,
                updated_at,
                started_at,
                completed_at,
                elapsed_seconds,
                progress,
                phase,
                checkpoint,
                error,
                work_completed,
                work_total,
                work_unit,
                _family_identity,
            ) = row
            state = cast(
                Literal[
                    "QUEUED",
                    "RUNNING",
                    "RESUMABLE",
                    "CANCELLING",
                    "FAILED",
                    "COMPLETED",
                    "CANCELLED",
                    "INTERRUPTED",
                ],
                self._durable_job_state(str(lifecycle_status), phase),
            )
            failure = (
                research_api_error_detail(
                    "search_job_retryable_failure"
                    if lifecycle_status == "RESUMABLE"
                    else "search_execution_failed"
                )
                if error
                else None
            )
            summaries.append(
                ResearchDurableJobSummary(
                    id=str(job_id),
                    project_id=str(owner_project_id),
                    family="search",
                    state=state,
                    lifecycle_status=cast(
                        Literal[
                            "QUEUED",
                            "RUNNING",
                            "RESUMABLE",
                            "CANCELLING",
                            "COMPLETED",
                            "CANCELLED",
                            "FAILED",
                        ],
                        str(lifecycle_status),
                    ),
                    created_at=created_at,
                    updated_at=updated_at,
                    started_at=started_at,
                    completed_at=completed_at,
                    elapsed_seconds=int(elapsed_seconds or 0),
                    progress=int(progress or 0),
                    phase=str(phase),
                    checkpoint=checkpoint,
                    reason=(
                        f"{failure.message} {failure.guidance}"
                        if failure is not None
                        else self._durable_job_reason(state, None, phase, checkpoint)
                    ),
                    failure=failure,
                    work_completed=(
                        int(work_completed) if work_completed is not None else None
                    ),
                    work_total=int(work_total) if work_total is not None else None,
                    work_unit=work_unit,
                )
            )
        for row in benchmark_rows:
            (
                job_id,
                owner_project_id,
                lifecycle_status,
                created_at,
                updated_at,
                started_at,
                completed_at,
                elapsed_seconds,
                progress,
                phase,
                checkpoint,
                error,
                benchmark_kind,
                artifact_id,
            ) = row
            state = cast(
                Literal[
                    "QUEUED",
                    "RUNNING",
                    "RESUMABLE",
                    "CANCELLING",
                    "FAILED",
                    "COMPLETED",
                    "CANCELLED",
                    "INTERRUPTED",
                ],
                self._durable_job_state(str(lifecycle_status), phase),
            )
            failure = (
                research_api_error_detail(
                    "research_temporarily_unavailable"
                    if lifecycle_status == "RESUMABLE"
                    else "benchmark_execution_failed"
                )
                if error
                else None
            )
            summaries.append(
                ResearchDurableJobSummary(
                    id=str(job_id),
                    project_id=str(owner_project_id),
                    family="benchmark",
                    state=state,
                    lifecycle_status=cast(
                        Literal[
                            "QUEUED",
                            "RUNNING",
                            "RESUMABLE",
                            "CANCELLING",
                            "COMPLETED",
                            "CANCELLED",
                            "FAILED",
                        ],
                        str(lifecycle_status),
                    ),
                    created_at=created_at,
                    updated_at=updated_at,
                    started_at=started_at,
                    completed_at=completed_at,
                    elapsed_seconds=int(elapsed_seconds or 0),
                    progress=int(progress or 0),
                    phase=str(phase),
                    checkpoint=checkpoint,
                    reason=(
                        f"{failure.message} {failure.guidance}"
                        if failure is not None
                        else self._durable_job_reason(state, None, phase, checkpoint)
                    ),
                    failure=failure,
                    benchmark_kind=benchmark_kind,
                    artifact_id=artifact_id,
                )
            )
        summaries.sort(key=lambda item: item.updated_at, reverse=True)
        total = int(total_row[0] or 0) if total_row is not None else len(summaries)
        self._connection.commit()
        return ResearchDurableJobSummaryResponse(
            project_id=project_id,
            generated_at=datetime.now(timezone.utc),
            jobs=summaries[:bounded_limit],
            total=total,
            truncated=total > bounded_limit,
        )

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
                or ResearchBenchmarkJob.model_validate_json(
                    candidate[0]
                ).request.project_id
                == project_id
            ),
            None,
        )
        return None if row is None else ResearchBenchmarkJob.model_validate_json(row[0])

    def save_benchmark_selection(self, selection: ResearchBenchmarkSelection) -> None:
        self._connection.execute(
            "INSERT INTO studio_research_benchmark_selections "
            "(selection_id, project_id, created_at, payload_json) VALUES (?, ?, ?, ?)",
            (
                selection.selection_id,
                selection.project_id,
                selection.created_at.isoformat(),
                selection.model_dump_json(),
            ),
        )
        self._connection.commit()

    def get_benchmark_selection(
        self, selection_id: str
    ) -> ResearchBenchmarkSelection | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_benchmark_selections WHERE selection_id = ?",
            (selection_id,),
        ).fetchone()
        return (
            None
            if row is None
            else ResearchBenchmarkSelection.model_validate_json(row[0])
        )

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
                    (
                        artifact.artifact_id,
                        artifact.identity.cache_key,
                        artifact.created_at.isoformat(),
                        _exact_model_json(artifact),
                    ),
                )
            for job in jobs:
                self._connection.execute(
                    "INSERT OR REPLACE INTO studio_research_benchmark_jobs "
                    "(job_id, updated_at, status, cache_key, payload_json) VALUES (?, ?, ?, ?, ?)",
                    (
                        job.id,
                        job.updated_at.isoformat(),
                        job.status,
                        job.identity.cache_key,
                        _exact_model_json(job),
                    ),
                )
            self._connection.execute(
                "INSERT OR IGNORE INTO studio_research_benchmark_selections "
                "(selection_id, project_id, created_at, payload_json) VALUES (?, ?, ?, ?)",
                (
                    selection.selection_id,
                    selection.project_id,
                    selection.created_at.isoformat(),
                    selection.model_dump_json(),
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

    def save_research_search_job(
        self,
        job: ResearchSearchJob,
        *,
        allow_legacy_embedded: bool = True,
    ) -> None:
        """Persist a snapshot, allowing embedded data only for old callers.

        Production job creation and workers pass ``False`` so a new write
        cannot put detailed evidence back into the job payload.  The default
        keeps the explicit compatibility adapter available to older direct
        callers while those databases are being migrated.
        """
        if not allow_legacy_embedded and job.result_storage != "artifacts":
            raise ResultArtifactIntegrityError(
                "production research job writes require immutable result artifacts"
            )
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_lifecycle_in_transaction(job.id)
            if current is not None:
                if job.status == "CANCELLED" and current.status not in {
                    "COMPLETED",
                    "CANCELLED",
                    "FAILED",
                }:
                    # Compatibility snapshots can still request cancellation,
                    # but the durable ledger owns the terminal transition and
                    # closes its current unfinished trials.
                    self._connection.commit()
                    self.cancel_research_search_job(job.id, include_details=False)
                    self.finalize_cancelling_research_search_job(job.id)
                    return
                if current.status == "CANCELLING":
                    # A stale full snapshot must not advance stage state or
                    # reopen trial admission after cancellation was requested.
                    self._connection.commit()
                    return
                terminal_artifact_migration = False
                if current.status in {"COMPLETED", "CANCELLED", "FAILED"}:
                    existing_job = self._read_search_job_in_transaction(job.id)
                    terminal_artifact_migration = bool(
                        existing_job is not None
                        and job.status == current.status
                        and existing_job.result_storage == "embedded"
                        and job.result_storage == "artifacts"
                        and job.model_copy(update={"result_storage": "embedded"})
                        == existing_job
                    )
                    if job.status != current.status or not terminal_artifact_migration:
                        self._connection.commit()
                        return
                owner_mismatch = (
                    current.worker_id is not None and job.worker_id != current.worker_id
                )
                recovery_release = (
                    current.status == "RUNNING" and job.status == "RESUMABLE"
                )
                legacy_seed_transition = (
                    current.status == "QUEUED"
                    and current.worker_id is None
                    and job.worker_id is None
                    and job.updated_at == current.updated_at
                    and (
                        job.status == "CANCELLING"
                        or (
                            job.status in {"COMPLETED", "FAILED"}
                            # Older compatibility callers seeded terminal
                            # snapshots before adding completed_at.
                        )
                    )
                )
                if (
                    (
                        current.status != "QUEUED"
                        and not self._search_transition_allowed(
                            current.status, job.status
                        )
                    )
                    or (
                        current.status == "QUEUED"
                        and not self._search_transition_allowed(
                            current.status, job.status
                        )
                        and not legacy_seed_transition
                    )
                    or (owner_mismatch and not recovery_release)
                    or (
                        current.status != "QUEUED"
                        and job.updated_at < current.updated_at
                        and not recovery_release
                        and not terminal_artifact_migration
                    )
                ):
                    self._connection.commit()
                    return
            job = self._prepare_research_artifact_job_in_transaction(job)
            self._connection.execute(
                "INSERT OR REPLACE INTO studio_research_search_jobs "
                "(job_id, project_id, updated_at, status, cache_key, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    job.id,
                    job.project_id,
                    job.updated_at.isoformat(),
                    job.status,
                    job.identity.cache_key,
                    job.model_dump_json(),
                ),
            )
            self._write_search_summary_in_transaction(job)
            self._write_search_lifecycle_in_transaction(self._lifecycle_from_job(job))
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    @staticmethod
    def _search_counts(job: ResearchSearchJob) -> dict[str, int]:
        """Derive honest family counts from persisted trial checkpoints."""
        statuses = [trial.status for trial in job.trials]
        return {
            "planned_trials": len(statuses) or job.preview.generated_trial_count,
            "attempted_trials": sum(
                status in {"RUNNING", "COMPLETED", "FAILED", "REJECTED"}
                for status in statuses
            ),
            "completed_trials": sum(status == "COMPLETED" for status in statuses),
            "failed_trials": sum(status == "FAILED" for status in statuses),
            "invalid_trials": sum(status == "INVALID" for status in statuses),
            "duplicate_trials": sum(status == "DUPLICATE" for status in statuses),
            "rejected_trials": sum(status == "REJECTED" for status in statuses),
            "executed_trials": sum(
                trial.execution_state == "executed" for trial in job.trials
            ),
            "reused_trials": sum(
                trial.execution_state == "reused" for trial in job.trials
            ),
        }

    @staticmethod
    def _cancel_unfinished_search_trials(job: ResearchSearchJob) -> ResearchSearchJob:
        """Materialize cancellation for trials left pending by a stopped worker."""
        trials = []
        trial_timings = dict(job.diagnostics.get("trial_timings", {}))
        for trial in job.trials:
            if trial.status not in {"PENDING", "RUNNING"}:
                trials.append(trial)
                continue
            diagnostics = trial.diagnostics or ResearchTimingRecorder().finalize(
                status="CANCELLED",
                worker_elapsed_seconds=0.0,
                process_elapsed_seconds=0.0,
                end_to_end_elapsed_seconds=0.0,
            )
            cancelled = trial.model_copy(
                update={
                    "status": "CANCELLED",
                    "execution_state": "cancelled",
                    "error": trial.error or "trial cancelled before completion",
                    "result": None,
                    "diagnostics": diagnostics,
                }
            )
            trial_timings[str(trial.ordinal)] = diagnostics
            trials.append(
                cancelled.model_copy(
                    update={
                        "compact_outcome": {
                            **trial.compact_outcome,
                            "status": "CANCELLED",
                            "execution_state": "cancelled",
                            "reason": cancelled.error,
                        }
                    }
                )
            )
        diagnostics = dict(job.diagnostics)
        diagnostics["trial_timings"] = trial_timings
        return job.model_copy(update={"trials": trials, "diagnostics": diagnostics})

    @staticmethod
    def _parse_claimed_at(value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)

    @staticmethod
    def _elapsed_seconds(
        job: ResearchSearchJob | ResearchSearchJobLifecycle, now: datetime
    ) -> int:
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
            "RUNNING": {
                "RUNNING",
                "RESUMABLE",
                "CANCELLING",
                "CANCELLED",
                "COMPLETED",
                "FAILED",
            },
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
        if row is None:
            return None
        job = ResearchSearchJob.model_validate_json(row[0])
        summary = self._read_search_summary_in_transaction(job_id)
        if summary is not None:
            job = self._merge_search_trial_ledger(job, summary)
        return self._overlay_search_trial_results_in_transaction(job)

    def _read_search_job_status_in_transaction(
        self, job_id: str
    ) -> ResearchSearchJob | None:
        lifecycle = self._read_search_lifecycle_in_transaction(job_id)
        if lifecycle is None:
            return None
        summary = self._read_search_summary_in_transaction(job_id)
        if summary is None:
            return None
        return self._merge_search_lifecycle(summary, lifecycle)

    def _legacy_search_status_metadata_in_transaction(
        self, job_id: str
    ) -> dict[str, Any]:
        """Project only top-level status metadata from a pre-Ticket 81 row."""
        row = self._connection.execute(
            """
            SELECT json_extract(
                payload_json, '$.request', '$.preview', '$.identity',
                '$.stage', '$.stage_index', '$.stage_progress',
                '$.stage_budget', '$.stage_consumed', '$.stage_remaining',
                '$.consumed_budget', '$.remaining_budget', '$.eta_confidence',
                '$.neighborhood_decisions', '$.finalist_ordinals',
                '$.finalist_identities', '$.finalist_rationale',
                '$.holdout_exposed', '$.result_storage', '$.executed_trials',
                '$.reused_trials', '$.cache_diagnostics', '$.diagnostics'
            )
            FROM studio_research_search_jobs WHERE job_id = ?
            """,
            (job_id,),
        ).fetchone()
        if row is None:
            return {}
        try:
            values = json.loads(row[0])
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
        if not isinstance(values, list):
            return {}
        keys = (
            "request",
            "preview",
            "identity",
            "stage",
            "stage_index",
            "stage_progress",
            "stage_budget",
            "stage_consumed",
            "stage_remaining",
            "consumed_budget",
            "remaining_budget",
            "eta_confidence",
            "neighborhood_decisions",
            "finalist_ordinals",
            "finalist_identities",
            "finalist_rationale",
            "holdout_exposed",
            "result_storage",
            "executed_trials",
            "reused_trials",
            "cache_diagnostics",
            "diagnostics",
        )
        return {
            key: value
            for key, value in zip(keys, values, strict=True)
            if value is not None
        }

    def _read_search_trial_page_in_transaction(
        self,
        job_id: str,
        *,
        offset: int = 0,
        limit: int = SEARCH_STATUS_TRIAL_PREVIEW_LIMIT,
    ) -> tuple[list[Any], int]:
        """Read only one compact ordinal page; never validates the full ledger."""
        offset = max(0, int(offset))
        limit = max(0, min(int(limit), SEARCH_STATUS_TRIAL_PREVIEW_LIMIT))
        normalized, trial_count = self._search_trial_ledger_read_state_in_transaction(
            job_id
        )
        if normalized:
            if limit == 0:
                return [], trial_count
            rows = self._connection.execute(
                f"SELECT trial_json FROM {_SEARCH_TRIAL_LEDGER_TABLE} "
                "WHERE job_id = ? ORDER BY trial_ordinal LIMIT ? OFFSET ?",
                (job_id, limit, offset),
            ).fetchall()
            return [
                ResearchSearchTrial.model_validate_json(row[0]) for row in rows
            ], trial_count
        summary_table = self._connection.execute(
            "SELECT summary_json FROM studio_research_search_job_summaries "
            "WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if summary_table is not None:
            source_table = "studio_research_search_job_summaries"
            source_json = "summary_json"
        else:
            source_table = "studio_research_search_jobs"
            source_json = "payload_json"
        if limit == 0 or trial_count == 0:
            return [], trial_count
        rows = self._connection.execute(
            f"""
            SELECT json_remove(trial.value, '$.result')
            FROM {source_table} AS source
            JOIN json_each(source.{source_json}, '$.trials') AS trial
            WHERE source.job_id = ?
              AND CAST(json_extract(trial.value, '$.ordinal') AS INTEGER) >= ?
            ORDER BY CAST(json_extract(trial.value, '$.ordinal') AS INTEGER)
            LIMIT ?
            """,
            (job_id, offset, limit),
        ).fetchall()
        return [
            ResearchSearchTrial.model_validate_json(row[0]) for row in rows
        ], trial_count

    def _read_search_trial_in_transaction(
        self, job_id: str, ordinal: int
    ) -> Any | None:
        """Read one compact trial by ordinal for result navigation."""
        normalized_ledger, _trial_count = (
            self._search_trial_ledger_read_state_in_transaction(job_id)
        )
        if normalized_ledger:
            normalized = self._connection.execute(
                f"SELECT trial_json FROM {_SEARCH_TRIAL_LEDGER_TABLE} "
                "WHERE job_id = ? AND trial_ordinal = ?",
                (job_id, ordinal),
            ).fetchone()
            return (
                None
                if normalized is None
                else ResearchSearchTrial.model_validate_json(normalized[0])
            )
        summary_table = self._connection.execute(
            "SELECT summary_json FROM studio_research_search_job_summaries "
            "WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if summary_table is not None:
            source_table = "studio_research_search_job_summaries"
            source_json = "summary_json"
        else:
            source_table = "studio_research_search_jobs"
            source_json = "payload_json"
        row = self._connection.execute(
            f"""
            SELECT json_remove(trial.value, '$.result')
            FROM {source_table} AS source
            JOIN json_each(source.{source_json}, '$.trials') AS trial
            WHERE source.job_id = ?
              AND CAST(json_extract(trial.value, '$.ordinal') AS INTEGER) = ?
            LIMIT 1
            """,
            (job_id, ordinal),
        ).fetchone()
        if row is None:
            return None
        return ResearchSearchTrial.model_validate_json(row[0])

    def get_research_search_trial(self, job_id: str, ordinal: int) -> Any | None:
        """Public ordinal-scoped compact trial read for Results navigation."""
        trial = self._read_search_trial_in_transaction(job_id, ordinal)
        self._connection.commit()
        return trial

    def get_research_search_job_operator_status(
        self,
        job_id: str,
        *,
        trial_offset: int = 0,
        trial_limit: int = SEARCH_STATUS_TRIAL_PREVIEW_LIMIT,
    ) -> ResearchSearchJob | None:
        """Read bounded operator metadata plus a small compact trial preview."""
        lifecycle = self._read_search_lifecycle_in_transaction(job_id)
        if lifecycle is None:
            self._connection.commit()
            return None
        metadata = (
            lifecycle.metadata
            or self._legacy_search_status_metadata_in_transaction(job_id)
        )
        trials, _trial_count = self._read_search_trial_page_in_transaction(
            job_id, offset=trial_offset, limit=trial_limit
        )
        # Operator status is a lifecycle/reattachment projection.  Compact
        # result summaries and timing diagnostics remain available through
        # ordinal/artifact reads, but do not belong in every poll payload.
        trials = [
            trial.model_copy(
                update={
                    "compact_outcome": {},
                    "diagnostics": {},
                    "rejection_reasons": [],
                    "result_summary": {},
                    "static_feasibility": None,
                }
            )
            for trial in trials
        ]
        if not metadata:
            self._connection.commit()
            return None
        payload = dict(metadata)
        payload.update(
            lifecycle.model_dump(
                mode="json", exclude={"schema_version", "terminal_summary", "metadata"}
            )
        )
        payload["worker_history"] = [
            entry.model_dump(mode="json") for entry in lifecycle.worker_history
        ]
        payload["trials"] = trials
        result = ResearchSearchJob.model_validate(payload)
        self._connection.commit()
        return self.attach_heavy_job_capacity(result, "research_search")

    def list_research_search_job_operator_statuses(
        self,
        project_id: str | None = None,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[ResearchSearchJob]:
        """List priority ordered status projections for a project page."""
        active_statuses = ("QUEUED", "RUNNING", "CANCELLING")
        placeholders = ", ".join("?" for _ in active_statuses)
        scope_sql = "" if project_id is None else "project_id = ? AND "
        scope_parameters: tuple[object, ...] = (
            () if project_id is None else (project_id,)
        )
        if limit is None:
            rows = self._connection.execute(
                f"SELECT job_id FROM {_SEARCH_LIFECYCLE_TABLE} "
                f"WHERE {scope_sql}1 = 1 "
                "ORDER BY CASE WHEN status IN "
                f"({placeholders}) THEN 0 ELSE 1 END, updated_at DESC",
                (*scope_parameters, *active_statuses),
            ).fetchall()
        else:
            active_total = int(
                self._connection.execute(
                    f"SELECT COUNT(*) FROM {_SEARCH_LIFECYCLE_TABLE} "
                    f"WHERE {scope_sql}status IN ({placeholders})",
                    (*scope_parameters, *active_statuses),
                ).fetchone()[0]
            )
            active_offset = min(offset, active_total)
            active_limit = min(limit, max(0, active_total - active_offset))
            active_rows = (
                self._connection.execute(
                    f"SELECT job_id FROM {_SEARCH_LIFECYCLE_TABLE} "
                    f"WHERE {scope_sql}status IN ({placeholders}) "
                    "ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                    (
                        *scope_parameters,
                        *active_statuses,
                        active_limit,
                        active_offset,
                    ),
                ).fetchall()
                if active_limit
                else []
            )
            recent_limit = limit - len(active_rows)
            recent_offset = max(0, offset - active_total)
            recent_rows = (
                self._connection.execute(
                    f"SELECT job_id FROM {_SEARCH_LIFECYCLE_TABLE} "
                    f"WHERE {scope_sql}status NOT IN ({placeholders}) "
                    "ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                    (
                        *scope_parameters,
                        *active_statuses,
                        recent_limit,
                        recent_offset,
                    ),
                ).fetchall()
                if recent_limit
                else []
            )
            rows = [*active_rows, *recent_rows]
        return [
            self.attach_heavy_job_capacity(status, "research_search")
            for row in rows
            if (status := self.get_research_search_job_operator_status(str(row[0])))
            is not None
        ]

    def _write_search_job_in_transaction(self, job: ResearchSearchJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_search_jobs "
            "(job_id, project_id, updated_at, status, cache_key, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                job.id,
                job.project_id,
                job.updated_at.isoformat(),
                job.status,
                job.identity.cache_key,
                job.model_dump_json(),
            ),
        )
        self._write_search_summary_in_transaction(job)

    def _call_research_migration_hook(
        self, stage: str, job_id: str, ordinal: int | None = None
    ) -> None:
        if self._research_migration_hook is not None:
            self._research_migration_hook(stage, job_id, ordinal)

    def _write_result_migration_job_in_transaction(
        self,
        job_id: str,
        source_payload_digest: str,
        source_byte_length: int,
        stage: str,
        *,
        error: str | None = None,
        now: datetime | None = None,
    ) -> None:
        if stage not in _SEARCH_RESULT_MIGRATION_STAGES:
            raise ValueError(f"unknown research result migration stage: {stage}")
        self._connection.execute(
            """
            INSERT OR REPLACE INTO studio_research_result_migrations (
                job_id, source_payload_digest, source_byte_length, stage,
                updated_at, error
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                source_payload_digest,
                source_byte_length,
                stage,
                (now or datetime.now(timezone.utc)).isoformat(),
                error,
            ),
        )

    def _write_trial_result_migration_in_transaction(
        self,
        *,
        job_id: str,
        ordinal: int,
        result_id: str | None,
        result_digest: str | None,
        result_byte_length: int | None,
        artifact_id: str | None,
        artifact_digest: str | None,
        artifact_byte_length: int | None,
        stage: str,
        error: str | None = None,
        now: datetime | None = None,
    ) -> None:
        if stage not in _SEARCH_RESULT_MIGRATION_STAGES:
            raise ValueError(f"unknown research result migration stage: {stage}")
        self._connection.execute(
            """
            INSERT OR REPLACE INTO studio_research_trial_result_migrations (
                job_id, trial_ordinal, source_result_id, source_result_digest,
                source_result_byte_length, artifact_id, artifact_digest,
                artifact_byte_length, stage, updated_at, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                ordinal,
                result_id,
                result_digest,
                result_byte_length,
                artifact_id,
                artifact_digest,
                artifact_byte_length,
                stage,
                (now or datetime.now(timezone.utc)).isoformat(),
                error,
            ),
        )

    def _preserve_research_search_job_source(
        self,
        *,
        job_id: str,
        project_id: str,
        source_created_at: str,
        source_updated_at: str,
        payload_json: str,
        source_payload_digest: str,
        source_byte_length: int,
    ) -> None:
        """Commit the immutable legacy source before any contraction step."""
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            existing = self._connection.execute(
                "SELECT project_id, source_created_at, source_updated_at, "
                "source_payload_digest, source_byte_length, payload_json "
                "FROM studio_research_legacy_job_payloads WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            expected = (
                project_id,
                source_created_at,
                source_updated_at,
                source_payload_digest,
                source_byte_length,
                payload_json,
            )
            if existing is None:
                self._connection.execute(
                    """
                    INSERT INTO studio_research_legacy_job_payloads (
                        job_id, project_id, source_created_at, source_updated_at,
                        source_payload_digest, source_byte_length, payload_json,
                        preserved_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        project_id,
                        source_created_at,
                        source_updated_at,
                        source_payload_digest,
                        source_byte_length,
                        payload_json,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
            elif tuple(existing) != expected:
                raise ResultArtifactIntegrityError(
                    f"preserved legacy source changed: {job_id}"
                )
            self._write_result_migration_job_in_transaction(
                job_id,
                source_payload_digest,
                source_byte_length,
                "SOURCE_PRESERVED",
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    def _legacy_result_migration_record(
        self, job_id: str, ordinal: int
    ) -> tuple[Any, ...] | None:
        return self._connection.execute(
            """
            SELECT source_result_id, source_result_digest,
                   source_result_byte_length, artifact_id, artifact_digest,
                   artifact_byte_length, stage, error
            FROM studio_research_trial_result_migrations
            WHERE job_id = ? AND trial_ordinal = ?
            """,
            (job_id, ordinal),
        ).fetchone()

    def _verify_migrated_trial_artifact(
        self,
        job: ResearchSearchJob,
        trial: Any,
        result: dict[str, Any],
        record: dict[str, Any],
    ) -> None:
        """Verify bytes, identities, and the compact overview before contract."""
        for section in ARTIFACT_SECTIONS:
            envelope = self.get_research_search_trial_artifact(
                job.project_id,
                job.id,
                trial.ordinal,
                section,
                expected_result_id=record["result_id"],
            )
            if (
                envelope["artifact_id"] != record["artifact_id"]
                or envelope["result_digest"] != record["result_digest"]
                or envelope["result_byte_length"] != record["result_byte_length"]
                or envelope["manifest_digest"] != record["manifest_digest"]
                or envelope["artifact_byte_length"] != record["artifact_byte_length"]
            ):
                raise ResultArtifactIntegrityError(
                    f"migrated result artifact metadata failed parity: "
                    f"{job.id}:{trial.ordinal}"
                )
            identities = envelope["identities"]
            if (
                identities.get("project") != job.project_id
                or identities.get("job") != job.id
                or identities.get("candidate") != trial.ordinal
                or identities.get("configuration") != trial.configuration_identity
                or identities.get("dataset") != job.identity.dataset
                or identities.get("range") != job.identity.range
                or identities.get("benchmark") != job.identity.benchmark
                or identities.get("engine") != job.identity.engine_identity
                or identities.get("build") != job.identity.build_identity
            ):
                raise ResultArtifactIntegrityError(
                    f"migrated result artifact identities failed parity: "
                    f"{job.id}:{trial.ordinal}"
                )
        overview = self.get_research_search_trial_artifact(
            job.project_id,
            job.id,
            trial.ordinal,
            "overview",
            expected_result_id=record["result_id"],
        )
        if overview["payload"] != compact_result_summary(result):
            raise ResultArtifactIntegrityError(
                f"migrated result overview failed semantic parity: "
                f"{job.id}:{trial.ordinal}"
            )

    def _migrate_one_research_search_job(
        self,
        *,
        job: ResearchSearchJob,
        payload_json: str,
        source_payload_digest: str,
        source_byte_length: int,
    ) -> tuple[int, int]:
        """Migrate one legacy job through committed preserve/verify/compact steps."""
        source_job = job
        artifact_job = job.model_copy(update={"result_storage": "artifacts"})
        self._preserve_research_search_job_source(
            job_id=job.id,
            project_id=job.project_id,
            source_created_at=job.created_at.isoformat(),
            source_updated_at=job.updated_at.isoformat(),
            payload_json=payload_json,
            source_payload_digest=source_payload_digest,
            source_byte_length=source_byte_length,
        )
        self._call_research_migration_hook("source-preserved", job.id, None)

        compact_trials = []
        migrated_trials = 0
        for trial in source_job.trials:
            result = (
                trial.result
                if isinstance(trial.result, dict) and trial.result
                else None
            )
            if result is None:
                compact_trials.append(trial.model_copy(update={"result": None}))
                try:
                    self._connection.execute("BEGIN IMMEDIATE")
                    self._write_trial_result_migration_in_transaction(
                        job_id=job.id,
                        ordinal=trial.ordinal,
                        result_id=trial.result_id,
                        result_digest=None,
                        result_byte_length=None,
                        artifact_id=trial.artifact_id,
                        artifact_digest=trial.artifact_digest,
                        artifact_byte_length=trial.artifact_byte_length,
                        stage="SKIPPED",
                    )
                    self._connection.commit()
                except Exception:
                    self._connection.rollback()
                    raise
                continue

            # Some pre-Ticket-73 embedded projections have no evidence schema
            # at all.  Keep their exact source JSON in the preservation table,
            # while giving the immutable projection an explicit unqualified
            # schema marker so it remains auditable without becoming eligible
            # for exact-identity candidate reuse.
            artifact_result = result
            if not isinstance(result.get("schema_version"), str):
                legacy_provenance = (
                    dict(result["provenance"])
                    if isinstance(result.get("provenance"), dict)
                    else {}
                )
                expected_build_provenance = getattr(
                    artifact_job.identity, "build_provenance", None
                )
                if expected_build_provenance is not None:
                    expected_build_payload = (
                        expected_build_provenance.model_dump(mode="json")
                        if hasattr(expected_build_provenance, "model_dump")
                        else dict(expected_build_provenance)
                    )
                    legacy_provenance.update(expected_build_payload)
                legacy_provenance.update(
                    {
                        "computed": False,
                        "source": "legacy_unqualified_search_trial",
                        "schema_identity": LEGACY_RESULT_SCHEMA_IDENTITY,
                        "required_sections": [],
                        "unverified_sections": [],
                        "limitations": [
                            "Legacy embedded result had no reconstructible evidence schema."
                        ],
                        "portable_reuse": False,
                    }
                )
                artifact_result = {
                    **result,
                    "schema_version": LEGACY_RESULT_SCHEMA_IDENTITY,
                    "provenance": legacy_provenance,
                }
            record = build_artifact_record(
                artifact_job, trial, artifact_result, verify=False
            )
            migration = self._legacy_result_migration_record(job.id, trial.ordinal)
            stage = migration[6] if migration is not None else None
            if stage not in {"ARTIFACT_VERIFIED", "JOB_COMPACTED"}:
                try:
                    self._connection.execute("BEGIN IMMEDIATE")
                    self._publish_research_trial_artifact_in_transaction(
                        artifact_job,
                        trial,
                        artifact_record=record,
                        created_at=job.updated_at,
                    )
                    self._write_trial_result_migration_in_transaction(
                        job_id=job.id,
                        ordinal=trial.ordinal,
                        result_id=record["result_id"],
                        result_digest=record["result_digest"],
                        result_byte_length=record["result_byte_length"],
                        artifact_id=record["artifact_id"],
                        artifact_digest=record["manifest_digest"],
                        artifact_byte_length=record["artifact_byte_length"],
                        stage="ARTIFACT_SEALED",
                    )
                    self._connection.commit()
                except Exception:
                    self._connection.rollback()
                    raise
                self._call_research_migration_hook(
                    "artifact-sealed", job.id, trial.ordinal
                )
                self._verify_migrated_trial_artifact(
                    artifact_job, trial, artifact_result, record
                )
                try:
                    self._connection.execute("BEGIN IMMEDIATE")
                    self._write_trial_result_migration_in_transaction(
                        job_id=job.id,
                        ordinal=trial.ordinal,
                        result_id=record["result_id"],
                        result_digest=record["result_digest"],
                        result_byte_length=record["result_byte_length"],
                        artifact_id=record["artifact_id"],
                        artifact_digest=record["manifest_digest"],
                        artifact_byte_length=record["artifact_byte_length"],
                        stage="ARTIFACT_VERIFIED",
                    )
                    self._connection.commit()
                except Exception:
                    self._connection.rollback()
                    raise
                self._call_research_migration_hook(
                    "artifact-verified", job.id, trial.ordinal
                )
            else:
                if migration is None or tuple(migration[:6]) != (
                    record["result_id"],
                    record["result_digest"],
                    record["result_byte_length"],
                    record["artifact_id"],
                    record["manifest_digest"],
                    record["artifact_byte_length"],
                ):
                    raise ResultArtifactIntegrityError(
                        f"migrated trial checkpoint changed: {job.id}:{trial.ordinal}"
                    )
                self._verify_migrated_trial_artifact(
                    artifact_job, trial, artifact_result, record
                )
            compact_trials.append(
                trial.model_copy(update=artifact_trial_fields(record))
            )
            migrated_trials += 1

        try:
            self._connection.execute("BEGIN IMMEDIATE")
            self._write_result_migration_job_in_transaction(
                job.id,
                source_payload_digest,
                source_byte_length,
                "ARTIFACT_VERIFIED",
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        self._call_research_migration_hook("artifacts-verified", job.id, None)

        compacted = source_job.model_copy(
            update={"result_storage": "artifacts", "trials": compact_trials}
        )
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current_row = self._connection.execute(
                "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
                (job.id,),
            ).fetchone()
            if current_row is None:
                raise KeyError(f"research search job not found: {job.id}")
            current_payload = str(current_row[0])
            current_job = ResearchSearchJob.model_validate_json(current_payload)
            already_compacted = current_job.result_storage == "artifacts" and all(
                trial.result is None for trial in current_job.trials
            )
            if not already_compacted and current_payload != payload_json:
                raise ResultArtifactIntegrityError(
                    f"legacy research job changed during migration: {job.id}"
                )
            final_job = current_job if already_compacted else compacted
            self._write_search_job_in_transaction(final_job)
            self._write_search_lifecycle_in_transaction(
                self._lifecycle_from_job(final_job)
            )
            self._write_result_migration_job_in_transaction(
                job.id,
                source_payload_digest,
                source_byte_length,
                "JOB_COMPACTED",
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        self._call_research_migration_hook("job-compacted", job.id, None)
        return migrated_trials, len(source_job.trials)

    def migrate_research_result_payloads(
        self,
        job_id: str | None = None,
        *,
        fail_fast: bool = False,
    ) -> dict[str, Any]:
        """Safely migrate embedded search results into Ticket 73 artifacts.

        The legacy JSON is copied to a preservation table before any artifact
        or job write.  Each source copy, artifact seal, artifact verification,
        and compact job write is independently committed and checkpointed, so
        a process stop can resume without deleting or guessing at user data.
        """
        query = (
            "SELECT job_id, updated_at, payload_json "
            "FROM studio_research_search_jobs WHERE job_id = ?"
            if job_id is not None
            else "SELECT job_id, updated_at, payload_json "
            "FROM studio_research_search_jobs ORDER BY updated_at, job_id"
        )
        rows = self._connection.execute(query, (job_id,) if job_id else ()).fetchall()
        report: dict[str, Any] = {
            "migration_id": _SEARCH_CONTRACT_MIGRATION_ID,
            "schema_version": _SEARCH_CONTRACT_SCHEMA_VERSION,
            "compatibility_policy": LEGACY_RESULT_COMPATIBILITY_POLICY,
            "migrated_jobs": 0,
            "migrated_trials": 0,
            "skipped_jobs": 0,
            "failed_jobs": [],
            "checkpoints": {},
            "source_bytes": 0,
            "compact_job_bytes": 0,
            "completed": False,
        }
        self._validate_search_result_contract_migration()
        for raw_job_id, updated_at, raw_payload in rows:
            raw_payload = str(raw_payload)
            source_digest = hashlib.sha256(raw_payload.encode("utf-8")).hexdigest()
            source_length = len(raw_payload.encode("utf-8"))
            try:
                job = ResearchSearchJob.model_validate_json(raw_payload)
                has_embedded = any(
                    isinstance(trial.result, dict) and trial.result
                    for trial in job.trials
                )
                if job.result_storage == "artifacts" and not has_embedded:
                    report["skipped_jobs"] += 1
                    continue
                migrated_trials, trial_count = self._migrate_one_research_search_job(
                    job=job,
                    payload_json=raw_payload,
                    source_payload_digest=source_digest,
                    source_byte_length=source_length,
                )
                report["migrated_jobs"] += 1
                report["migrated_trials"] += migrated_trials
                report["source_bytes"] += source_length
                compact_row = self._connection.execute(
                    "SELECT length(payload_json) FROM studio_research_search_jobs "
                    "WHERE job_id = ?",
                    (raw_job_id,),
                ).fetchone()
                report["compact_job_bytes"] += (
                    int(compact_row[0] or 0) if compact_row else 0
                )
                report["checkpoints"][str(raw_job_id)] = {
                    "stage": "JOB_COMPACTED",
                    "trial_count": trial_count,
                    "migrated_trials": migrated_trials,
                }
            except Exception as exc:  # noqa: BLE001
                self._connection.rollback()
                report["failed_jobs"].append(
                    {"job_id": str(raw_job_id), "error": f"{type(exc).__name__}: {exc}"}
                )
                if fail_fast:
                    raise

        remaining = self._connection.execute(
            "SELECT COUNT(*) FROM studio_research_search_jobs "
            "WHERE json_extract(payload_json, '$.result_storage') != 'artifacts' "
            "AND EXISTS (SELECT 1 FROM json_each(payload_json, '$.trials') AS trial "
            "WHERE json_type(trial.value, '$.result') = 'object')"
        ).fetchone()[0]
        report["pending_jobs"] = int(remaining)
        if not report["failed_jobs"] and remaining == 0:
            self._connection.execute(
                f"INSERT OR IGNORE INTO {_SCHEMA_MIGRATIONS_TABLE} "
                "(migration_id, sequence, source_version, target_version, checksum, applied_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    _SEARCH_CONTRACT_MIGRATION_ID,
                    74,
                    _SEARCH_ARTIFACT_SCHEMA_VERSION,
                    _SEARCH_CONTRACT_SCHEMA_VERSION,
                    _SEARCH_CONTRACT_MIGRATION_CHECKSUM,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            self._connection.commit()
            report["completed"] = True
        return report

    def _publish_research_trial_artifact_in_transaction(
        self,
        job: ResearchSearchJob,
        trial: Any,
        result: dict[str, Any] | None = None,
        *,
        artifact_record: dict[str, Any] | None = None,
        created_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Publish one immutable artifact and its job/ordinal binding.

        The caller owns a transaction.  Metadata, every compressed section,
        and the binding are inserted before the caller can commit.  Any
        partial write therefore rolls back together with the trial checkpoint.
        """
        if (result is None) == (artifact_record is None):
            raise ValueError("publish requires exactly one artifact source")
        if result is not None:
            record = build_artifact_record(job, trial, result, verify=False)
        else:
            assert artifact_record is not None
            record = artifact_record
        verify_artifact_record(
            record,
            expected_job=job,
            expected_trial=trial,
            sections_to_verify=ARTIFACT_IDENTITY_SECTIONS,
        )
        existing_schema = self._connection.execute(
            "SELECT schema_version FROM studio_research_trial_artifacts "
            "WHERE artifact_id = ?",
            (record["artifact_id"],),
        ).fetchone()
        existing_schema_version = (
            str(existing_schema[0]) if existing_schema is not None else None
        )
        if existing_schema_version is not None and (
            existing_schema_version != RESULT_ARTIFACT_SCHEMA
            and not is_shared_market_artifact_schema(existing_schema_version)
        ):
            raise ResultArtifactIntegrityError(
                f"unsupported immutable artifact schema: {existing_schema_version}"
            )
        if existing_schema_version is not None and is_shared_market_artifact_schema(
            existing_schema_version
        ):
            target_schema = existing_schema_version
        elif is_shared_market_artifact_schema(record.get("schema_version")):
            target_schema = record["schema_version"]
        else:
            target_schema = SHARED_MARKET_RESULT_ARTIFACT_SCHEMA
        if (
            existing_schema_version is None
            or is_shared_market_artifact_schema(existing_schema_version)
            or is_shared_market_artifact_schema(record.get("schema_version"))
        ):
            storage_version = shared_market_storage_version(target_schema)
            if storage_version is None:
                raise ResultArtifactIntegrityError(
                    "unsupported shared market storage version"
                )
            record = prepare_shared_market_artifact_record(
                record,
                dataset_identity=str(job.identity.dataset or ""),
                range_identity=str(job.identity.range or ""),
                storage_version=storage_version,
                schema_version=str(target_schema),
            )
            if is_shared_market_artifact_schema(record.get("schema_version")):
                verify_artifact_record(
                    record,
                    expected_job=job,
                    expected_trial=trial,
                    sections_to_verify=("overview", "grid_and_trades", "performance"),
                )
        metadata = {
            "artifact_id": record["artifact_id"],
            "source_job_id": job.id,
            "source_trial_ordinal": trial.ordinal,
            "schema_version": record["schema_version"],
            "result_id": record["result_id"],
            "result_schema_identity": record["result_schema_identity"],
            "result_digest": record["result_digest"],
            "result_byte_length": record["result_byte_length"],
            "artifact_byte_length": record["artifact_byte_length"],
            "manifest_digest": record["manifest_digest"],
            "manifest_byte_length": record["manifest_byte_length"],
            "manifest_identity_digest": record.get("manifest_identity_digest"),
            "manifest_identity_byte_length": record.get(
                "manifest_identity_byte_length"
            ),
            "sections_json": canonical_json(record["sections"]).decode("utf-8"),
            "created_at": (created_at or datetime.now(timezone.utc)).isoformat(),
        }
        existing = self._connection.execute(
            "SELECT source_job_id, source_trial_ordinal, schema_version, result_id, "
            "result_schema_identity, result_digest, result_byte_length, "
            "artifact_byte_length, manifest_digest, manifest_byte_length, "
            "manifest_identity_digest, manifest_identity_byte_length, sections_json "
            "FROM studio_research_trial_artifacts WHERE artifact_id = ?",
            (record["artifact_id"],),
        ).fetchone()
        immutable_values = tuple(
            metadata[key]
            for key in (
                "source_job_id",
                "source_trial_ordinal",
                "schema_version",
                "result_id",
                "result_schema_identity",
                "result_digest",
                "result_byte_length",
                "artifact_byte_length",
                "manifest_digest",
                "manifest_byte_length",
                "manifest_identity_digest",
                "manifest_identity_byte_length",
                "sections_json",
            )
        )
        if existing is None:
            self._connection.execute(
                """
                INSERT INTO studio_research_trial_artifacts (
                    artifact_id, source_job_id, source_trial_ordinal, schema_version,
                    result_id, result_schema_identity, result_digest,
                    result_byte_length, artifact_byte_length, manifest_digest,
                    manifest_byte_length, manifest_identity_digest,
                    manifest_identity_byte_length, sections_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                tuple(metadata.values()),
            )
            if self._artifact_write_hook is not None:
                self._artifact_write_hook("metadata")
        elif tuple(existing) != immutable_values:
            raise ResultArtifactIntegrityError(
                f"immutable artifact metadata changed: {record['artifact_id']}"
            )

        for section, descriptor in record["sections"].items():
            data = record["section_bytes"][section]
            section_row = self._connection.execute(
                "SELECT digest, byte_length, payload_blob "
                "FROM studio_research_trial_artifact_sections "
                "WHERE artifact_id = ? AND section_key = ?",
                (record["artifact_id"], section),
            ).fetchone()
            expected_section = (descriptor["digest"], descriptor["byte_length"], data)
            if section_row is None:
                self._connection.execute(
                    """
                    INSERT INTO studio_research_trial_artifact_sections (
                        artifact_id, section_key, digest, byte_length, payload_blob
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (record["artifact_id"], section, *expected_section),
                )
                if self._artifact_write_hook is not None:
                    self._artifact_write_hook(f"section:{section}")
            elif tuple(section_row) != expected_section:
                raise ResultArtifactIntegrityError(
                    f"immutable artifact section changed: {record['artifact_id']}:{section}"
                )

        exact_chunks = record.get("exact_bar_chunks", [])
        if is_shared_market_artifact_schema(record.get("schema_version")):
            market_chunks = record.get("shared_market_chunks")
            trial_value_chunks = record.get("shared_trial_value_chunks")
            if (
                not isinstance(market_chunks, list)
                or not isinstance(trial_value_chunks, list)
                or len(trial_value_chunks) != len(exact_chunks)
            ):
                raise ResultArtifactIntegrityError(
                    "shared exact-bar chunks are incomplete for artifact"
                )
            inline_count = self._connection.execute(
                "SELECT COUNT(*) FROM studio_research_trial_artifact_exact_chunks "
                "WHERE artifact_id = ?",
                (record["artifact_id"],),
            ).fetchone()[0]
            if int(inline_count):
                raise ResultArtifactIntegrityError(
                    "shared and inline exact-bar chunks cannot coexist"
                )
            for chunk in market_chunks:
                expected_market = tuple(
                    chunk[key]
                    for key in (
                        "storage_version",
                        "dataset_identity",
                        "range_identity",
                        "chunk_index",
                        "start_bar_index",
                        "end_bar_index",
                        "bar_count",
                        "content_digest",
                        "content_byte_length",
                        "payload_digest",
                        "payload_byte_length",
                        "payload_blob",
                    )
                )
                existing_market = self._connection.execute(
                    "SELECT storage_version, dataset_identity, range_identity, "
                    "chunk_index, start_bar_index, end_bar_index, bar_count, "
                    "content_digest, content_byte_length, payload_digest, "
                    "payload_byte_length, payload_blob "
                    "FROM studio_research_shared_market_bar_chunks "
                    "WHERE content_key = ?",
                    (chunk["content_key"],),
                ).fetchone()
                if existing_market is None:
                    self._connection.execute(
                        "INSERT INTO studio_research_shared_market_bar_chunks ("
                        "content_key, storage_version, dataset_identity, range_identity, "
                        "chunk_index, start_bar_index, end_bar_index, bar_count, "
                        "content_digest, content_byte_length, payload_digest, "
                        "payload_byte_length, payload_blob) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (chunk["content_key"], *expected_market),
                    )
                    if self._artifact_write_hook is not None:
                        self._artifact_write_hook(
                            f"shared-market-chunk:{chunk['chunk_index']}"
                        )
                elif tuple(existing_market) != expected_market:
                    raise ResultArtifactIntegrityError(
                        f"immutable shared market chunk changed: {chunk['content_key']}"
                    )
            chunks_by_index = {
                int(chunk["chunk_index"]): chunk for chunk in exact_chunks
            }
            for chunk in trial_value_chunks:
                logical_chunk = chunks_by_index.get(int(chunk["chunk_index"]))
                if logical_chunk is None:
                    raise ResultArtifactIntegrityError(
                        "shared trial-value chunk has no logical exact-bar descriptor"
                    )
                expected_trial_values = tuple(
                    chunk[key]
                    for key in (
                        "storage_version",
                        "market_content_key",
                        "start_bar_index",
                        "end_bar_index",
                        "bar_count",
                        "logical_content_digest",
                        "logical_content_byte_length",
                        "logical_payload_digest",
                        "logical_payload_byte_length",
                        "content_digest",
                        "content_byte_length",
                        "payload_digest",
                        "payload_byte_length",
                        "payload_blob",
                    )
                )
                existing_trial_values = self._connection.execute(
                    "SELECT storage_version, market_content_key, start_bar_index, "
                    "end_bar_index, bar_count, logical_content_digest, "
                    "logical_content_byte_length, logical_payload_digest, "
                    "logical_payload_byte_length, content_digest, content_byte_length, "
                    "payload_digest, payload_byte_length, payload_blob "
                    "FROM studio_research_trial_artifact_shared_chunks "
                    "WHERE artifact_id = ? AND chunk_index = ?",
                    (record["artifact_id"], chunk["chunk_index"]),
                ).fetchone()
                if existing_trial_values is None:
                    self._connection.execute(
                        "INSERT INTO studio_research_trial_artifact_shared_chunks ("
                        "artifact_id, chunk_index, storage_version, market_content_key, "
                        "start_bar_index, end_bar_index, bar_count, logical_content_digest, "
                        "logical_content_byte_length, logical_payload_digest, "
                        "logical_payload_byte_length, content_digest, content_byte_length, "
                        "payload_digest, payload_byte_length, payload_blob) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            record["artifact_id"],
                            chunk["chunk_index"],
                            *expected_trial_values,
                        ),
                    )
                    if self._artifact_write_hook is not None:
                        self._artifact_write_hook(f"exact-chunk:{chunk['chunk_index']}")
                elif tuple(existing_trial_values) != expected_trial_values:
                    raise ResultArtifactIntegrityError(
                        "immutable shared trial-value chunk changed: "
                        f"{record['artifact_id']}:{chunk['chunk_index']}"
                    )
                if (
                    chunk["start_bar_index"] != logical_chunk["start_bar_index"]
                    or chunk["end_bar_index"] != logical_chunk["end_bar_index"]
                    or chunk["bar_count"] != logical_chunk["bar_count"]
                    or chunk["logical_content_digest"]
                    != logical_chunk["content_digest"]
                    or chunk["logical_payload_digest"]
                    != logical_chunk["payload_digest"]
                ):
                    raise ResultArtifactIntegrityError(
                        "shared trial-value chunk disagrees with logical descriptor"
                    )
            shared_count = self._connection.execute(
                "SELECT COUNT(*) FROM studio_research_trial_artifact_shared_chunks "
                "WHERE artifact_id = ?",
                (record["artifact_id"],),
            ).fetchone()[0]
            if int(shared_count) != len(exact_chunks):
                raise ResultArtifactIntegrityError(
                    f"immutable shared exact-bar manifest changed: {record['artifact_id']}"
                )
        else:
            shared_count = self._connection.execute(
                "SELECT COUNT(*) FROM studio_research_trial_artifact_shared_chunks "
                "WHERE artifact_id = ?",
                (record["artifact_id"],),
            ).fetchone()[0]
            if int(shared_count):
                raise ResultArtifactIntegrityError(
                    "inline and shared exact-bar chunks cannot coexist"
                )
            for chunk in exact_chunks:
                expected_chunk = (
                    chunk["start_bar_index"],
                    chunk["end_bar_index"],
                    chunk["bar_count"],
                    chunk["content_digest"],
                    chunk["content_byte_length"],
                    chunk["payload_digest"],
                    chunk["payload_byte_length"],
                    chunk["payload_blob"],
                )
                existing_chunk = self._connection.execute(
                    "SELECT start_bar_index, end_bar_index, bar_count, content_digest, "
                    "content_byte_length, payload_digest, payload_byte_length, payload_blob "
                    "FROM studio_research_trial_artifact_exact_chunks "
                    "WHERE artifact_id = ? AND chunk_index = ?",
                    (record["artifact_id"], chunk["chunk_index"]),
                ).fetchone()
                if existing_chunk is None:
                    self._connection.execute(
                        "INSERT INTO studio_research_trial_artifact_exact_chunks ("
                        "artifact_id, chunk_index, start_bar_index, end_bar_index, "
                        "bar_count, content_digest, content_byte_length, payload_digest, "
                        "payload_byte_length, payload_blob) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (record["artifact_id"], chunk["chunk_index"], *expected_chunk),
                    )
                    if self._artifact_write_hook is not None:
                        self._artifact_write_hook(f"exact-chunk:{chunk['chunk_index']}")
                elif tuple(existing_chunk) != expected_chunk:
                    raise ResultArtifactIntegrityError(
                        "immutable exact bar chunk changed: "
                        f"{record['artifact_id']}:{chunk['chunk_index']}"
                    )
            exact_chunk_count = self._connection.execute(
                "SELECT COUNT(*) FROM studio_research_trial_artifact_exact_chunks "
                "WHERE artifact_id = ?",
                (record["artifact_id"],),
            ).fetchone()[0]
            if int(exact_chunk_count) != len(exact_chunks):
                raise ResultArtifactIntegrityError(
                    f"immutable exact bar chunk manifest changed: {record['artifact_id']}"
                )

        binding = (
            job.id,
            trial.ordinal,
            job.project_id,
            record["artifact_id"],
            record["result_id"],
            trial.configuration_identity,
            trial.engine_configuration_identity,
            job.identity.dataset,
            job.identity.range,
            job.identity.benchmark,
            job.identity.engine_identity,
            job.identity.build_identity,
            trial.trial_cache_key,
        )
        existing_binding = self._connection.execute(
            "SELECT job_id, trial_ordinal, project_id, artifact_id, result_id, "
            "configuration_identity, engine_configuration_identity, dataset_identity, "
            "range_identity, benchmark_identity, engine_identity, build_identity, trial_cache_key "
            "FROM studio_research_trial_artifact_bindings "
            "WHERE job_id = ? AND trial_ordinal = ?",
            (job.id, trial.ordinal),
        ).fetchone()
        if existing_binding is None:
            self._connection.execute(
                """
                INSERT INTO studio_research_trial_artifact_bindings (
                    job_id, trial_ordinal, project_id, artifact_id, result_id,
                    configuration_identity, engine_configuration_identity,
                    dataset_identity, range_identity, benchmark_identity,
                    engine_identity, build_identity, trial_cache_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                binding,
            )
            if self._artifact_write_hook is not None:
                self._artifact_write_hook("binding")
        elif tuple(existing_binding) != binding:
            raise ResultArtifactIntegrityError(
                f"immutable artifact binding changed: {job.id}:{trial.ordinal}"
            )
        return record

    def _copy_one_research_trial_artifact_binding_in_transaction(
        self,
        job: ResearchSearchJob,
        trial: Any,
        source_job_id: str,
        source_ordinal: int,
    ) -> None:
        """Copy one verified immutable binding without copying its sections."""
        metadata = self._connection.execute(
            "SELECT project_id, artifact_id, result_id, configuration_identity, "
            "engine_configuration_identity, dataset_identity, range_identity, "
            "benchmark_identity, engine_identity, build_identity, trial_cache_key "
            "FROM studio_research_trial_artifact_bindings "
            "WHERE job_id = ? AND trial_ordinal = ?",
            (source_job_id, source_ordinal),
        ).fetchone()
        if metadata is None:
            raise ResultArtifactIntegrityError(
                f"source trial artifact binding is missing: {source_job_id}:{source_ordinal}"
            )
        if (
            metadata[0] != job.project_id
            or metadata[2] != trial.result_id
            or metadata[3] != trial.configuration_identity
            or metadata[4] != trial.engine_configuration_identity
            or metadata[5] != job.identity.dataset
            or metadata[6] != job.identity.range
            or metadata[7] != job.identity.benchmark
            or metadata[8] != job.identity.engine_identity
            or metadata[9] != job.identity.build_identity
            or metadata[10] != trial.trial_cache_key
        ):
            raise ResultArtifactIntegrityError(
                f"source trial artifact identity changed: {source_job_id}:{source_ordinal}"
            )
        source_artifact = self.get_research_search_trial_artifact(
            job.project_id,
            source_job_id,
            source_ordinal,
            "overview",
            expected_result_id=str(trial.result_id),
        )
        expected_build_provenance = getattr(job.identity, "build_provenance", None)
        if expected_build_provenance is not None:
            expected_build_payload = expected_build_provenance.model_dump(mode="json")
            if (
                source_artifact["identities"].get("build_provenance")
                != expected_build_payload
            ):
                raise ResultArtifactIntegrityError(
                    f"source trial build provenance changed: {source_job_id}:{source_ordinal}"
                )
        binding = (
            job.id,
            trial.ordinal,
            *metadata,
        )
        existing = self._connection.execute(
            "SELECT project_id, artifact_id, result_id, configuration_identity, "
            "engine_configuration_identity, dataset_identity, range_identity, "
            "benchmark_identity, engine_identity, build_identity, trial_cache_key "
            "FROM studio_research_trial_artifact_bindings "
            "WHERE job_id = ? AND trial_ordinal = ?",
            (job.id, trial.ordinal),
        ).fetchone()
        if existing is None:
            self._connection.execute(
                """
                INSERT INTO studio_research_trial_artifact_bindings (
                    job_id, trial_ordinal, project_id, artifact_id, result_id,
                    configuration_identity, engine_configuration_identity,
                    dataset_identity, range_identity, benchmark_identity,
                    engine_identity, build_identity, trial_cache_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                binding,
            )
        elif tuple(existing) != binding[2:]:
            raise ResultArtifactIntegrityError(
                f"cached artifact binding changed: {job.id}:{trial.ordinal}"
            )

    def _copy_research_trial_artifact_bindings_in_transaction(
        self, job: ResearchSearchJob
    ) -> None:
        """Attach cache-hit trials to the existing immutable section blobs."""
        for trial in job.trials:
            if not trial.artifact_id:
                continue
            source = self._connection.execute(
                "SELECT artifact_id FROM studio_research_trial_artifact_bindings "
                "WHERE job_id = ? AND trial_ordinal = ?",
                (job.cached_from_job_id, trial.ordinal),
            ).fetchone()
            if source is None or source[0] != trial.artifact_id:
                raise ResultArtifactIntegrityError(
                    f"cached trial artifact is not reachable: {job.id}:{trial.ordinal}"
                )
            metadata = self._connection.execute(
                "SELECT project_id, result_id, configuration_identity, "
                "engine_configuration_identity, dataset_identity, range_identity, "
                "benchmark_identity, engine_identity, build_identity, trial_cache_key "
                "FROM studio_research_trial_artifact_bindings "
                "WHERE job_id = ? AND trial_ordinal = ?",
                (job.cached_from_job_id, trial.ordinal),
            ).fetchone()
            if metadata is None:
                raise ResultArtifactIntegrityError(
                    f"cached trial artifact metadata is missing: {job.id}:{trial.ordinal}"
                )
            if (
                metadata[0] != job.project_id
                or metadata[1] != trial.result_id
                or metadata[2] != trial.configuration_identity
                or metadata[3] != trial.engine_configuration_identity
                or metadata[4] != job.identity.dataset
                or metadata[5] != job.identity.range
                or metadata[6] != job.identity.benchmark
                or metadata[7] != job.identity.engine_identity
                or metadata[8] != job.identity.build_identity
                or metadata[9] != trial.trial_cache_key
            ):
                raise ResultArtifactIntegrityError(
                    f"cached trial artifact identity changed: {job.id}:{trial.ordinal}"
                )
            assert job.cached_from_job_id is not None
            source_artifact = self.get_research_search_trial_artifact(
                job.project_id,
                job.cached_from_job_id,
                trial.ordinal,
                "overview",
                expected_result_id=str(trial.result_id),
            )
            expected_build_provenance = getattr(job.identity, "build_provenance", None)
            if expected_build_provenance is not None:
                expected_build_payload = expected_build_provenance.model_dump(
                    mode="json"
                )
                if (
                    source_artifact["identities"].get("build_provenance")
                    != expected_build_payload
                ):
                    raise ResultArtifactIntegrityError(
                        f"cached trial build provenance changed: {job.cached_from_job_id}:{trial.ordinal}"
                    )
            binding = (
                job.id,
                trial.ordinal,
                job.project_id,
                trial.artifact_id,
                trial.result_id,
                trial.configuration_identity,
                trial.engine_configuration_identity,
                *metadata[4:],
            )
            existing = self._connection.execute(
                "SELECT project_id, artifact_id, result_id, "
                "configuration_identity, engine_configuration_identity, "
                "dataset_identity, range_identity, benchmark_identity, "
                "engine_identity, build_identity, trial_cache_key "
                "FROM studio_research_trial_artifact_bindings "
                "WHERE job_id = ? AND trial_ordinal = ?",
                (job.id, trial.ordinal),
            ).fetchone()
            if existing is None:
                self._connection.execute(
                    """
                    INSERT INTO studio_research_trial_artifact_bindings (
                        job_id, trial_ordinal, project_id, artifact_id, result_id,
                        configuration_identity, engine_configuration_identity,
                        dataset_identity, range_identity, benchmark_identity,
                        engine_identity, build_identity, trial_cache_key
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    binding,
                )
            elif tuple(existing) != binding[2:]:
                raise ResultArtifactIntegrityError(
                    f"cached artifact binding changed: {job.id}:{trial.ordinal}"
                )

    def _prepare_research_artifact_job_in_transaction(
        self, job: ResearchSearchJob
    ) -> ResearchSearchJob:
        if job.result_storage != "artifacts":
            return job
        if job.cache_hit and job.cached_from_job_id:
            self._copy_research_trial_artifact_bindings_in_transaction(job)
        trials = list(job.trials)
        changed = False
        for ordinal, trial in enumerate(trials):
            if not isinstance(trial.result, dict) or not trial.result:
                continue
            record = self._publish_research_trial_artifact_in_transaction(
                job, trial, trial.result
            )
            trials[ordinal] = trial.model_copy(update=artifact_trial_fields(record))
            changed = True
        return job.model_copy(update={"trials": trials}) if changed else job

    def _read_shared_market_bar_chunk(
        self,
        content_key: str,
        *,
        dataset_identity: str,
        range_identity: str,
    ) -> dict[str, Any]:
        row = self._connection.execute(
            "SELECT content_key, storage_version, dataset_identity, range_identity, "
            "chunk_index, start_bar_index, end_bar_index, bar_count, content_digest, "
            "content_byte_length, payload_digest, payload_byte_length, payload_blob "
            "FROM studio_research_shared_market_bar_chunks WHERE content_key = ?",
            (content_key,),
        ).fetchone()
        if row is None:
            raise ResultArtifactIntegrityError(
                f"shared market bar chunk is missing: {content_key}"
            )
        chunk = {
            "content_key": str(row[0]),
            "storage_version": str(row[1]),
            "dataset_identity": str(row[2]),
            "range_identity": str(row[3]),
            "chunk_index": int(row[4]),
            "start_bar_index": int(row[5]),
            "end_bar_index": int(row[6]),
            "bar_count": int(row[7]),
            "content_digest": str(row[8]),
            "content_byte_length": int(row[9]),
            "payload_digest": str(row[10]),
            "payload_byte_length": int(row[11]),
            "payload_blob": bytes(row[12]),
        }
        decode_shared_market_chunk(
            chunk,
            dataset_identity=dataset_identity,
            range_identity=range_identity,
        )
        return chunk

    def _expand_shared_market_price_curve(
        self,
        payload: dict[str, Any],
        *,
        dataset_identity: str,
        range_identity: str,
        storage_version: str,
    ) -> dict[str, Any]:
        engine = payload.get("engine")
        reference = (
            engine.get("price_curve_reference") if isinstance(engine, dict) else None
        )
        if reference is None:
            return payload
        engine = cast(dict[str, Any], engine)
        descriptor_fields = {
            "content_key",
            "chunk_index",
            "start_bar_index",
            "end_bar_index",
            "bar_count",
            "content_digest",
            "content_byte_length",
            "payload_digest",
            "payload_byte_length",
        }
        if (
            not isinstance(reference, dict)
            or set(reference)
            != {
                "storage_schema_version",
                "dataset_identity",
                "range_identity",
                "bar_count",
                "chunks",
                "manifest_identity",
            }
            or reference.get("storage_schema_version") != storage_version
            or reference.get("dataset_identity") != dataset_identity
            or reference.get("range_identity") != range_identity
            or type(reference.get("bar_count")) is not int
            or reference["bar_count"] < 0
            or not isinstance(reference.get("chunks"), list)
        ):
            raise ResultArtifactIntegrityError(
                "shared market price curve reference is invalid"
            )
        reference_payload = {
            key: value for key, value in reference.items() if key != "manifest_identity"
        }
        if (
            reference.get("manifest_identity")
            != hashlib.sha256(canonical_json(reference_payload)).hexdigest()
        ):
            raise ResultArtifactIntegrityError(
                "shared market price curve reference identity is invalid"
            )

        price_curve: list[float] = []
        expected_start = 0
        for expected_index, descriptor in enumerate(reference["chunks"]):
            if (
                not isinstance(descriptor, dict)
                or set(descriptor) != descriptor_fields
                or descriptor.get("chunk_index") != expected_index
                or descriptor.get("start_bar_index") != expected_start
                or type(descriptor.get("bar_count")) is not int
                or descriptor["bar_count"] < 1
                or descriptor.get("end_bar_index")
                != expected_start + descriptor["bar_count"] - 1
            ):
                raise ResultArtifactIntegrityError(
                    "shared market price curve chunk manifest is invalid"
                )
            chunk = self._read_shared_market_bar_chunk(
                str(descriptor["content_key"]),
                dataset_identity=dataset_identity,
                range_identity=range_identity,
            )
            if any(chunk.get(key) != descriptor.get(key) for key in descriptor_fields):
                raise ResultArtifactIntegrityError(
                    "shared market price curve chunk disagrees with its reference"
                )
            bars = decode_shared_market_chunk(
                chunk,
                dataset_identity=dataset_identity,
                range_identity=range_identity,
            )
            price_curve.extend(float(bar["close"]) for bar in bars)
            expected_start += len(bars)
        if expected_start != reference["bar_count"]:
            raise ResultArtifactIntegrityError(
                "shared market price curve chunks do not cover the declared range"
            )
        engine["price_curve"] = price_curve
        del engine["price_curve_reference"]
        return payload

    def get_research_search_trial_artifact(
        self,
        project_id: str,
        job_id: str,
        ordinal: int,
        section: str,
        *,
        expected_result_id: str | None = None,
        verify_all_sections: bool = True,
    ) -> dict[str, Any]:
        """Read one partition and verify every section by default."""
        if section not in ARTIFACT_SECTIONS:
            raise ResultArtifactIntegrityError(
                f"unknown immutable result artifact section: {section}"
            )
        row = self._connection.execute(
            """
            SELECT b.project_id, b.job_id, b.trial_ordinal, b.artifact_id,
                   b.result_id, b.configuration_identity,
                   b.engine_configuration_identity, b.dataset_identity,
                   b.range_identity, b.benchmark_identity, b.engine_identity,
                   b.build_identity, a.source_job_id, a.source_trial_ordinal,
                   a.result_id, a.schema_version, a.result_schema_identity,
                   a.result_digest, a.result_byte_length, a.artifact_byte_length,
                   (SELECT COALESCE(SUM(payload_byte_length), 0)
                    FROM studio_research_trial_artifact_exact_chunks AS c
                     WHERE c.artifact_id = a.artifact_id)
                    + (SELECT COALESCE(SUM(logical_payload_byte_length), 0)
                       FROM studio_research_trial_artifact_shared_chunks AS sc
                       WHERE sc.artifact_id = a.artifact_id),
                   a.manifest_digest,
                   a.manifest_byte_length, a.manifest_identity_digest,
                   a.manifest_identity_byte_length, a.sections_json
            FROM studio_research_trial_artifact_bindings AS b
            JOIN studio_research_trial_artifacts AS a
              ON a.artifact_id = b.artifact_id
            WHERE b.project_id = ? AND b.job_id = ? AND b.trial_ordinal = ?
            """,
            (project_id, job_id, ordinal),
        ).fetchone()
        if row is None:
            raise ResultArtifactIntegrityError(
                f"immutable result artifact binding is missing: {job_id}:{ordinal}"
            )
        (
            bound_project,
            bound_job,
            bound_ordinal,
            artifact_id,
            result_id,
            configuration_identity,
            engine_configuration_identity,
            dataset_identity,
            range_identity,
            benchmark_identity,
            engine_identity,
            build_identity,
            source_job_id,
            source_trial_ordinal,
            artifact_result_id,
            schema_version,
            result_schema_identity,
            result_digest,
            result_byte_length,
            artifact_byte_length,
            exact_bar_chunk_byte_length,
            manifest_digest,
            manifest_byte_length,
            manifest_identity_digest,
            manifest_identity_byte_length,
            sections_json,
        ) = row
        if (
            bound_project != project_id
            or bound_job != job_id
            or int(bound_ordinal) != ordinal
            or result_id != artifact_result_id
            or expected_result_id is not None
            and result_id != expected_result_id
        ):
            raise ResultArtifactIntegrityError(
                f"immutable result artifact identity mismatch: {job_id}:{ordinal}"
            )
        try:
            sections = json.loads(sections_json)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ResultArtifactIntegrityError(
                f"immutable result artifact manifest is invalid: {artifact_id}"
            ) from exc
        if not isinstance(sections, dict):
            raise ResultArtifactIntegrityError(
                f"immutable result artifact manifest is invalid: {artifact_id}"
            )
        section_metadata_rows = self._connection.execute(
            "SELECT section_key, digest, byte_length "
            "FROM studio_research_trial_artifact_sections "
            "WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchall()
        metadata_keys = {str(item[0]) for item in section_metadata_rows}
        if len(section_metadata_rows) != len(ARTIFACT_SECTIONS) or metadata_keys != set(
            ARTIFACT_SECTIONS
        ):
            missing = set(ARTIFACT_SECTIONS) - metadata_keys
            raise ResultArtifactIntegrityError(
                f"immutable result artifact section is missing: {artifact_id}:"
                f"{sorted(missing)[0] if missing else 'unknown'}"
            )
        for (
            metadata_key,
            metadata_digest,
            metadata_byte_length,
        ) in section_metadata_rows:
            descriptor = sections.get(str(metadata_key))
            try:
                metadata_length = int(metadata_byte_length)
            except (TypeError, ValueError) as exc:
                raise ResultArtifactIntegrityError(
                    "immutable result artifact section metadata is invalid: "
                    f"{artifact_id}:{metadata_key}"
                ) from exc
            if not isinstance(descriptor, dict) or (
                str(metadata_digest) != descriptor.get("digest")
                or metadata_length != descriptor.get("byte_length")
            ):
                raise ResultArtifactIntegrityError(
                    f"immutable result artifact section metadata disagrees with manifest: "
                    f"{artifact_id}:{metadata_key}"
                )
        verification_sections = (
            set(ARTIFACT_SECTIONS) if verify_all_sections else {"overview", section}
        )
        section_placeholders = ", ".join("?" for _ in verification_sections)
        section_rows = self._connection.execute(
            "SELECT section_key, digest, byte_length, payload_blob "
            "FROM studio_research_trial_artifact_sections "
            f"WHERE artifact_id = ? AND section_key IN ({section_placeholders})",
            (artifact_id, *sorted(verification_sections)),
        ).fetchall()
        section_bytes = {
            str(item[0]): bytes(item[3]) for item in section_rows if item[3] is not None
        }
        try:
            overview_payload = decompress_json(section_bytes["overview"])
        except (KeyError, OSError, EOFError, ValueError, json.JSONDecodeError) as exc:
            raise ResultArtifactIntegrityError(
                f"immutable result artifact overview cannot be decoded: {artifact_id}"
            ) from exc
        record = {
            "artifact_id": artifact_id,
            "result_id": result_id,
            "schema_version": schema_version,
            "storage_schema_version": (
                shared_market_storage_version(schema_version)
                if is_shared_market_artifact_schema(schema_version)
                else None
            ),
            "result_schema_identity": result_schema_identity,
            "result_digest": result_digest,
            "result_byte_length": int(result_byte_length),
            "artifact_byte_length": int(artifact_byte_length),
            "exact_bar_chunk_byte_length": int(exact_bar_chunk_byte_length),
            "manifest_digest": manifest_digest,
            "manifest_byte_length": int(manifest_byte_length),
            "manifest_identity_digest": manifest_identity_digest,
            "manifest_identity_byte_length": (
                None
                if manifest_identity_byte_length is None
                else int(manifest_identity_byte_length)
            ),
            "sections": sections,
            "section_bytes": section_bytes,
            "summary": overview_payload,
            "project_id": bound_project,
            "source_job_id": source_job_id,
            "source_trial_ordinal": int(source_trial_ordinal),
            "configuration_identity": configuration_identity,
            "engine_configuration_identity": engine_configuration_identity,
            "dataset_identity": dataset_identity,
            "range_identity": range_identity,
            "benchmark_identity": benchmark_identity,
            "engine_identity": engine_identity,
            "build_identity": build_identity,
        }
        expected_job = self.get_research_search_job_operator_status(
            job_id, trial_limit=0
        )
        if expected_job is None or expected_job.project_id != project_id:
            raise ResultArtifactIntegrityError(
                f"immutable result artifact job identity is missing: {job_id}"
            )
        build_provenance = getattr(expected_job.identity, "build_provenance", None)
        if build_provenance is not None:
            record["build_provenance"] = build_provenance.model_dump(mode="json")
        overview_provenance = overview_payload.get("provenance", {})
        record["execution_identity"] = (
            overview_provenance.get("execution_identity")
            if isinstance(overview_provenance, dict)
            else None
        )
        expected_trial = self.get_research_search_trial(job_id, ordinal)
        if expected_trial is None:
            raise ResultArtifactIntegrityError(
                f"immutable result artifact trial identity is missing: {job_id}:{ordinal}"
            )
        detailed_row = self._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if detailed_row is None:
            raise ResultArtifactIntegrityError(
                f"immutable result artifact source job is missing: {job_id}"
            )
        normalized_trial_row = self._connection.execute(
            f"SELECT trial_json, result_json FROM {_SEARCH_TRIAL_LEDGER_TABLE} "
            "WHERE job_id = ? AND trial_ordinal = ?",
            (job_id, ordinal),
        ).fetchone()
        try:
            if normalized_trial_row is not None:
                detailed_trial = ResearchSearchTrial.model_validate_json(
                    normalized_trial_row[0]
                )
                if normalized_trial_row[1] is not None:
                    detailed_trial = detailed_trial.model_copy(
                        update={"result": json.loads(normalized_trial_row[1])}
                    )
                else:
                    legacy_trial_row = self._connection.execute(
                        """
                        SELECT trial.value
                        FROM studio_research_search_jobs AS source
                        JOIN json_each(source.payload_json, '$.trials') AS trial
                        WHERE source.job_id = ?
                          AND CAST(json_extract(trial.value, '$.ordinal') AS INTEGER) = ?
                        LIMIT 1
                        """,
                        (job_id, ordinal),
                    ).fetchone()
                    if legacy_trial_row is not None:
                        legacy_trial = ResearchSearchTrial.model_validate_json(
                            legacy_trial_row[0]
                        )
                        if (
                            isinstance(legacy_trial.result, dict)
                            and legacy_trial.result
                        ):
                            detailed_trial = detailed_trial.model_copy(
                                update={"result": legacy_trial.result}
                            )
            else:
                detailed_trial_row = self._connection.execute(
                    """
                    SELECT trial.value
                    FROM studio_research_search_jobs AS source
                    JOIN json_each(source.payload_json, '$.trials') AS trial
                    WHERE source.job_id = ?
                      AND CAST(json_extract(trial.value, '$.ordinal') AS INTEGER) = ?
                    LIMIT 1
                    """,
                    (job_id, ordinal),
                ).fetchone()
                if detailed_trial_row is None:
                    raise ValueError("trial is missing")
                detailed_trial = ResearchSearchTrial.model_validate_json(
                    detailed_trial_row[0]
                )
        except (TypeError, ValueError) as exc:
            raise ResultArtifactIntegrityError(
                f"immutable result artifact source ledger is invalid: {job_id}:{ordinal}"
            ) from exc
        if isinstance(detailed_trial.result, dict) and detailed_trial.result:
            # During expand/migrate, the compact summary table can still
            # describe the pre-migration trial while the detailed source row
            # remains the authoritative ledger.  Validate the just-published
            # artifact against that source trial; compaction updates the
            # derived summary only after all artifact checks succeed.
            expected_trial = detailed_trial
        derived_fields = {
            "result",
            "result_id",
            "artifact_id",
            "artifact_digest",
            "artifact_byte_length",
            "artifact_sections",
            "result_summary",
        }
        detailed_compare = detailed_trial.model_dump(exclude=derived_fields)
        expected_compare = expected_trial.model_dump(exclude=derived_fields)
        if detailed_compare != expected_compare:
            raise ResultArtifactIntegrityError(
                f"immutable result artifact summary disagrees with source ledger: {job_id}:{ordinal}"
            )
        if isinstance(detailed_trial.result, dict) and detailed_trial.result:
            source_result = detailed_trial.result
            if record[
                "result_schema_identity"
            ] == LEGACY_RESULT_SCHEMA_IDENTITY and not isinstance(
                source_result.get("schema_version"), str
            ):
                # The preservation row is byte-for-byte legacy JSON.  The
                # artifact projection carries the explicit unqualified marker
                # and the requesting job's bound provenance, so compare the
                # economic/source fields through that projection without
                # rewriting the preserved source ledger.
                source_result = {
                    **source_result,
                    "schema_version": LEGACY_RESULT_SCHEMA_IDENTITY,
                    "provenance": record["summary"].get("provenance", {}),
                }
                migration = self._legacy_result_migration_record(job_id, ordinal)
                if migration is not None and tuple(migration[:6]) == (
                    record["result_id"],
                    record["result_digest"],
                    record["result_byte_length"],
                    record["artifact_id"],
                    record["manifest_digest"],
                    record["artifact_byte_length"],
                ):
                    # The verified compatibility envelope has a new identity.
                    # Preserve the embedded source and check both the sealed
                    # migration checkpoint and the source summary on this read.
                    expected_trial = detailed_trial.model_copy(
                        update=artifact_trial_fields(record)
                    )
            if record["summary"] != compact_result_summary(source_result):
                raise ResultArtifactIntegrityError(
                    f"immutable result artifact summary disagrees with source result: {job_id}:{ordinal}"
                )
        elif detailed_trial.result_summary != expected_trial.result_summary:
            raise ResultArtifactIntegrityError(
                f"immutable result artifact summary disagrees with source ledger: {job_id}:{ordinal}"
            )
        record["stage"] = expected_trial.stage
        record["evidence_level"] = expected_trial.evidence_level
        record["evidence_stage_identity"] = expected_trial.evidence_stage_identity
        record["finalist_source_ordinal"] = expected_trial.finalist_source_ordinal
        verify_artifact_record(
            record,
            expected_job=expected_job,
            expected_trial=expected_trial,
            sections_to_verify=verification_sections,
        )
        try:
            payload = (
                overview_payload
                if section == "overview"
                else decompress_json(section_bytes[section])
            )
        except (KeyError, OSError, EOFError, ValueError, json.JSONDecodeError) as exc:
            raise ResultArtifactIntegrityError(
                f"immutable result artifact section cannot be decoded: {artifact_id}:{section}"
            ) from exc
        if (
            is_shared_market_artifact_schema(schema_version)
            and section == "performance"
        ):
            payload = self._expand_shared_market_price_curve(
                payload,
                dataset_identity=str(dataset_identity),
                range_identity=str(range_identity),
                storage_version=str(shared_market_storage_version(schema_version)),
            )
        return {
            "artifact_id": artifact_id,
            "result_id": result_id,
            "schema_version": schema_version,
            "result_schema_identity": result_schema_identity,
            "result_digest": result_digest,
            "result_byte_length": int(result_byte_length),
            "artifact_byte_length": int(artifact_byte_length),
            "manifest_digest": manifest_digest,
            "section": section,
            "payload": payload,
            "identities": {
                "project": bound_project,
                "job": bound_job,
                "candidate": ordinal,
                "configuration": configuration_identity,
                "engine_configuration": engine_configuration_identity,
                "dataset": dataset_identity,
                "range": range_identity,
                "benchmark": benchmark_identity,
                "engine": engine_identity,
                "build": build_identity,
                "build_provenance": record.get("build_provenance"),
                "execution_identity": record.get("execution_identity"),
            },
        }

    def get_research_search_trial_exact_bar_range(
        self,
        project_id: str,
        job_id: str,
        ordinal: int,
        *,
        expected_result_id: str,
        expected_artifact_id: str,
        expected_artifact_digest: str,
        exact_source: dict[str, Any],
        identity: dict[str, Any],
        start_bar_index: int,
        end_bar_index: int,
    ) -> list[dict[str, Any]]:
        """Read only the verified immutable chunks intersecting an exact range."""
        from backend.research_grid_trade_evidence import MAX_EXACT_BARS_PER_REQUEST

        if (
            start_bar_index < 0
            or end_bar_index < start_bar_index
            or end_bar_index - start_bar_index + 1 > MAX_EXACT_BARS_PER_REQUEST
        ):
            raise ValueError("the exact bar range is outside its request budget")
        source_bar_count = exact_source.get("bar_count")
        chunk_size = exact_source.get("chunk_size_bars")
        descriptors = exact_source.get("chunks")
        manifest_identity = exact_source.get("manifest_identity")
        if (
            exact_source.get("status") != "computed"
            or type(source_bar_count) is not int
            or type(chunk_size) is not int
            or chunk_size < 1
            or not isinstance(descriptors, list)
            or not isinstance(manifest_identity, str)
            or start_bar_index >= source_bar_count
        ):
            raise ResultArtifactIntegrityError(
                "exact bar source manifest is incomplete or unavailable"
            )
        end_bar_index = min(end_bar_index, source_bar_count - 1)
        expected_manifest = exact_bar_manifest_identity(
            identity=identity,
            bar_count=source_bar_count,
            chunk_size_bars=chunk_size,
            chunks=descriptors,
        )
        if manifest_identity != expected_manifest:
            raise ResultArtifactIntegrityError(
                "exact bar source manifest identity does not match its evidence"
            )

        artifact_row = self._connection.execute(
            "SELECT b.artifact_id, b.result_id, a.manifest_digest, "
            "a.manifest_byte_length, a.sections_json, a.schema_version, "
            "b.dataset_identity, b.range_identity "
            "FROM studio_research_trial_artifact_bindings AS b "
            "JOIN studio_research_trial_artifacts AS a ON a.artifact_id = b.artifact_id "
            "WHERE b.project_id = ? AND b.job_id = ? AND b.trial_ordinal = ?",
            (project_id, job_id, ordinal),
        ).fetchone()
        if (
            artifact_row is None
            or artifact_row[0] != expected_artifact_id
            or artifact_row[1] != expected_result_id
            or artifact_row[2] != expected_artifact_digest
        ):
            raise ResultArtifactIntegrityError(
                "exact bars are not bound to the selected immutable artifact"
            )
        sections = json.loads(artifact_row[4])
        encoded_sections = canonical_json(sections)
        if (
            hashlib.sha256(encoded_sections).hexdigest() != artifact_row[2]
            or len(encoded_sections) != artifact_row[3]
            or not isinstance(sections.get("grid_and_trades"), dict)
        ):
            raise ResultArtifactIntegrityError(
                "exact bar parent artifact manifest failed integrity check"
            )
        expected_chunk_count = len(descriptors)
        first_chunk = start_bar_index // chunk_size
        last_chunk = end_bar_index // chunk_size
        selected_descriptors = descriptors[first_chunk : last_chunk + 1]
        if len(selected_descriptors) != last_chunk - first_chunk + 1:
            raise ResultArtifactIntegrityError(
                "exact bar source manifest does not cover the requested range"
            )

        schema_version = str(artifact_row[5])
        if is_shared_market_artifact_schema(schema_version):
            dataset_identity = str(artifact_row[6])
            range_identity = str(artifact_row[7])
            expected_storage_version = shared_market_storage_version(schema_version)
            if expected_storage_version is None:
                raise ResultArtifactIntegrityError(
                    "shared exact-bar artifact storage version is unsupported"
                )
            if (
                identity.get("dataset_identity") != dataset_identity
                or identity.get("range_identity") != range_identity
            ):
                raise ResultArtifactIntegrityError(
                    "shared exact bars are bound to a different source identity"
                )
            inline_count = self._connection.execute(
                "SELECT COUNT(*) FROM studio_research_trial_artifact_exact_chunks "
                "WHERE artifact_id = ?",
                (expected_artifact_id,),
            ).fetchone()[0]
            shared_count = self._connection.execute(
                "SELECT COUNT(*) FROM studio_research_trial_artifact_shared_chunks "
                "WHERE artifact_id = ?",
                (expected_artifact_id,),
            ).fetchone()[0]
            if int(inline_count) != 0 or int(shared_count) != expected_chunk_count:
                raise ResultArtifactIntegrityError(
                    "shared exact-bar rows do not match the immutable source manifest"
                )
            placeholders = ",".join("?" for _ in range(first_chunk, last_chunk + 1))
            rows = self._connection.execute(
                "SELECT chunk_index, storage_version, market_content_key, "
                "start_bar_index, end_bar_index, bar_count, logical_content_digest, "
                "logical_content_byte_length, logical_payload_digest, "
                "logical_payload_byte_length, content_digest, content_byte_length, "
                "payload_digest, payload_byte_length, payload_blob "
                "FROM studio_research_trial_artifact_shared_chunks "
                f"WHERE artifact_id = ? AND chunk_index IN ({placeholders}) "
                "ORDER BY chunk_index",
                (expected_artifact_id, *range(first_chunk, last_chunk + 1)),
            ).fetchall()
            if len(rows) != len(selected_descriptors):
                raise ResultArtifactIntegrityError(
                    "a shared exact-bar chunk is missing"
                )
            selected_bars: list[dict[str, Any]] = []
            for row, descriptor in zip(rows, selected_descriptors, strict=True):
                (
                    chunk_index,
                    storage_version,
                    market_content_key,
                    chunk_start,
                    chunk_end,
                    chunk_bar_count,
                    logical_content_digest,
                    logical_content_byte_length,
                    logical_payload_digest,
                    logical_payload_byte_length,
                    content_digest,
                    content_byte_length,
                    payload_digest,
                    payload_byte_length,
                    payload_blob,
                ) = row
                trial_values: dict[str, Any] = {
                    "storage_version": str(storage_version),
                    "chunk_index": int(chunk_index),
                    "market_content_key": str(market_content_key),
                    "start_bar_index": int(chunk_start),
                    "end_bar_index": int(chunk_end),
                    "bar_count": int(chunk_bar_count),
                    "logical_content_digest": str(logical_content_digest),
                    "logical_content_byte_length": int(logical_content_byte_length),
                    "logical_payload_digest": str(logical_payload_digest),
                    "logical_payload_byte_length": int(logical_payload_byte_length),
                    "content_digest": str(content_digest),
                    "content_byte_length": int(content_byte_length),
                    "payload_digest": str(payload_digest),
                    "payload_byte_length": int(payload_byte_length),
                    "payload_blob": bytes(payload_blob),
                }
                if trial_values["storage_version"] != expected_storage_version:
                    raise ResultArtifactIntegrityError(
                        "shared exact-bar encoding version disagrees with artifact"
                    )
                expected_trial_metadata = {
                    "chunk_index": descriptor["chunk_index"],
                    "start_bar_index": descriptor["start_bar_index"],
                    "end_bar_index": descriptor["end_bar_index"],
                    "bar_count": descriptor["bar_count"],
                    "logical_content_digest": descriptor["content_digest"],
                    "logical_content_byte_length": descriptor["content_byte_length"],
                    "logical_payload_digest": descriptor["payload_digest"],
                    "logical_payload_byte_length": descriptor["payload_byte_length"],
                }
                if any(
                    trial_values.get(key) != value
                    for key, value in expected_trial_metadata.items()
                ):
                    raise ResultArtifactIntegrityError(
                        "shared exact-bar chunk metadata disagrees with its manifest: "
                        f"{chunk_index}"
                    )
                market_chunk = self._read_shared_market_bar_chunk(
                    trial_values["market_content_key"],
                    dataset_identity=dataset_identity,
                    range_identity=range_identity,
                )
                selected_bars.extend(
                    expand_shared_exact_bar_chunk(
                        market_chunk,
                        trial_values,
                        descriptor,
                        dataset_identity=dataset_identity,
                        range_identity=range_identity,
                    )
                )
            local_start = start_bar_index - int(
                selected_descriptors[0]["start_bar_index"]
            )
            local_end = end_bar_index - int(selected_descriptors[0]["start_bar_index"])
            selected_bars = selected_bars[local_start : local_end + 1]
            if len(selected_bars) != end_bar_index - start_bar_index + 1 or any(
                bar.get("bar_index") != start_bar_index + offset
                for offset, bar in enumerate(selected_bars)
            ):
                raise ResultArtifactIntegrityError(
                    "shared exact bars are not contiguous at the requested range"
                )
            return selected_bars

        if schema_version != RESULT_ARTIFACT_SCHEMA:
            raise ResultArtifactIntegrityError(
                f"unsupported immutable artifact schema: {schema_version}"
            )
        actual_chunk_count = self._connection.execute(
            "SELECT COUNT(*) FROM studio_research_trial_artifact_exact_chunks "
            "WHERE artifact_id = ?",
            (expected_artifact_id,),
        ).fetchone()[0]
        shared_chunk_count = self._connection.execute(
            "SELECT COUNT(*) FROM studio_research_trial_artifact_shared_chunks "
            "WHERE artifact_id = ?",
            (expected_artifact_id,),
        ).fetchone()[0]
        if (
            int(actual_chunk_count) != expected_chunk_count
            or int(shared_chunk_count) != 0
        ):
            raise ResultArtifactIntegrityError(
                "exact bar chunk rows do not match the immutable source manifest"
            )
        placeholders = ",".join("?" for _ in range(first_chunk, last_chunk + 1))
        rows = self._connection.execute(
            "SELECT chunk_index, start_bar_index, end_bar_index, bar_count, "
            "content_digest, content_byte_length, payload_digest, payload_byte_length, "
            "payload_blob FROM studio_research_trial_artifact_exact_chunks "
            f"WHERE artifact_id = ? AND chunk_index IN ({placeholders}) "
            "ORDER BY chunk_index",
            (expected_artifact_id, *range(first_chunk, last_chunk + 1)),
        ).fetchall()
        if len(rows) != len(selected_descriptors):
            raise ResultArtifactIntegrityError("an exact bar chunk is missing")

        selected_bars = []
        for row, descriptor in zip(rows, selected_descriptors, strict=True):
            (
                chunk_index,
                chunk_start,
                chunk_end,
                chunk_bar_count,
                content_digest,
                content_byte_length,
                payload_digest,
                payload_byte_length,
                payload_blob,
            ) = row
            metadata = {
                "chunk_index": int(chunk_index),
                "start_bar_index": int(chunk_start),
                "end_bar_index": int(chunk_end),
                "bar_count": int(chunk_bar_count),
                "content_digest": str(content_digest),
                "content_byte_length": int(content_byte_length),
                "payload_digest": str(payload_digest),
                "payload_byte_length": int(payload_byte_length),
            }
            if metadata != descriptor:
                raise ResultArtifactIntegrityError(
                    f"exact bar chunk metadata disagrees with its manifest: {chunk_index}"
                )
            compressed = bytes(payload_blob)
            if len(compressed) != int(payload_byte_length) or hashlib.sha256(
                compressed
            ).hexdigest() != str(payload_digest):
                raise ResultArtifactIntegrityError(
                    f"exact bar chunk payload failed integrity check: {chunk_index}"
                )
            try:
                bars = decompress_json(compressed)
            except (OSError, EOFError, ValueError, json.JSONDecodeError) as exc:
                raise ResultArtifactIntegrityError(
                    f"exact bar chunk cannot be decoded: {chunk_index}"
                ) from exc
            raw = canonical_json(bars)
            if (
                hashlib.sha256(raw).hexdigest() != str(content_digest)
                or len(raw) != int(content_byte_length)
                or not isinstance(bars, list)
                or len(bars) != int(chunk_bar_count)
                or any(
                    not isinstance(bar, dict)
                    or bar.get("bar_index") != int(chunk_start) + offset
                    for offset, bar in enumerate(bars)
                )
            ):
                raise ResultArtifactIntegrityError(
                    f"exact bar chunk content failed integrity check: {chunk_index}"
                )
            selected_bars.extend(bars)

        local_start = start_bar_index - int(selected_descriptors[0]["start_bar_index"])
        local_end = end_bar_index - int(selected_descriptors[0]["start_bar_index"])
        selected_bars = selected_bars[local_start : local_end + 1]
        if len(selected_bars) != end_bar_index - start_bar_index + 1 or any(
            bar.get("bar_index") != start_bar_index + offset
            for offset, bar in enumerate(selected_bars)
        ):
            raise ResultArtifactIntegrityError(
                "exact bars are not contiguous at the requested range"
            )
        return selected_bars

    def find_reusable_research_trial(
        self,
        project_id: str,
        trial_cache_key: str,
    ) -> dict[str, Any] | None:
        """Find the newest verified completed artifact for an exact trial key."""
        rows = self._connection.execute(
            """
            SELECT b.job_id, b.trial_ordinal, b.artifact_id, b.result_id,
                   b.trial_cache_key, j.updated_at
            FROM studio_research_trial_artifact_bindings AS b
            JOIN studio_research_search_jobs AS j ON j.job_id = b.job_id
            WHERE b.project_id = ? AND b.trial_cache_key = ?
            ORDER BY j.updated_at DESC, b.job_id DESC
            """,
            (project_id, trial_cache_key),
        ).fetchall()
        for row in rows:
            source_job_id, source_ordinal, artifact_id, result_id, source_key, _ = row
            source_job = self.get_research_search_job_status(str(source_job_id))
            if source_job is None or source_job.project_id != project_id:
                continue
            source_trial = next(
                (
                    item
                    for item in source_job.trials
                    if item.ordinal == int(source_ordinal)
                ),
                None,
            )
            if (
                source_trial is None
                or source_trial.status != "COMPLETED"
                or source_trial.execution_state not in {"executed", "reused"}
                or source_trial.trial_cache_key != trial_cache_key
                or source_trial.result_id != result_id
                or source_trial.artifact_id != artifact_id
            ):
                continue
            try:
                artifact = self.get_research_search_trial_artifact(
                    project_id,
                    str(source_job_id),
                    int(source_ordinal),
                    "overview",
                    expected_result_id=str(result_id),
                )
            except ResultArtifactIntegrityError:
                continue
            return {
                "job_id": str(source_job_id),
                "trial_ordinal": int(source_ordinal),
                "artifact_id": str(artifact_id),
                "result_id": str(result_id),
                "artifact_digest": source_trial.artifact_digest,
                "artifact_byte_length": source_trial.artifact_byte_length,
                "artifact_sections": list(source_trial.artifact_sections),
                "result_summary": dict(source_trial.result_summary),
                "verified_section": artifact["section"],
            }
        return None

    def get_research_search_trial_artifact_reachability(
        self, job_id: str, *, verify_payloads: bool = False
    ) -> set[int]:
        """Return identity-valid artifact-bound trial ordinals.

        Catalogue reads intentionally avoid section blobs and use the compact
        ledger/envelope identity boundary. Finalization may opt into complete
        section verification before granting a staged finalist authority.
        """
        job = self.get_research_search_job_status(job_id)
        if job is None or job.result_storage != "artifacts":
            return set()
        trials = {trial.ordinal: trial for trial in job.trials}
        rows = self._connection.execute(
            "SELECT b.trial_ordinal, b.project_id, b.job_id, b.artifact_id, "
            "b.result_id, b.configuration_identity, "
            "b.engine_configuration_identity, b.dataset_identity, "
            "b.range_identity, b.benchmark_identity, b.engine_identity, "
            "b.build_identity, b.trial_cache_key, a.result_id, "
            "a.source_job_id, a.source_trial_ordinal, a.schema_version, "
            "a.result_schema_identity, a.result_digest, "
            "a.result_byte_length, a.artifact_byte_length, a.manifest_digest, "
            "a.manifest_identity_digest, a.manifest_identity_byte_length, "
            "a.sections_json "
            "FROM studio_research_trial_artifact_bindings AS b "
            "JOIN studio_research_trial_artifacts AS a "
            "ON a.artifact_id = b.artifact_id AND a.result_id = b.result_id "
            "WHERE b.job_id = ?",
            (job_id,),
        ).fetchall()
        reachable: set[int] = set()
        for row in rows:
            (
                ordinal,
                project_id,
                bound_job_id,
                artifact_id,
                result_id,
                configuration_identity,
                engine_configuration_identity,
                dataset_identity,
                range_identity,
                benchmark_identity,
                engine_identity,
                build_identity,
                trial_cache_key,
                artifact_result_id,
                artifact_source_job_id,
                artifact_source_trial_ordinal,
                artifact_schema_version,
                artifact_result_schema_identity,
                artifact_result_digest,
                artifact_result_byte_length,
                artifact_byte_length,
                artifact_digest,
                artifact_identity_digest,
                artifact_identity_byte_length,
                sections_json,
            ) = row
            trial = trials.get(int(ordinal))
            try:
                sections = json.loads(sections_json)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(sections, dict):
                continue
            if (
                project_id != job.project_id
                or bound_job_id != job_id
                or trial is None
                or trial.artifact_id != artifact_id
                or trial.result_id != result_id
                or trial.configuration_identity != configuration_identity
                or trial.engine_configuration_identity != engine_configuration_identity
                or trial.artifact_digest != artifact_digest
                or trial.artifact_byte_length != artifact_byte_length
                or set(trial.artifact_sections) != set(sections)
                or trial.trial_cache_key != trial_cache_key
                or artifact_result_id != result_id
                or dataset_identity != job.identity.dataset
                or range_identity != job.identity.range
                or benchmark_identity != job.identity.benchmark
                or engine_identity != job.identity.engine_identity
                or build_identity != job.identity.build_identity
            ):
                continue
            try:
                identity_digest, identity_length = artifact_manifest_identity(
                    {
                        "schema_version": artifact_schema_version,
                        "storage_schema_version": shared_market_storage_version(
                            artifact_schema_version
                        ),
                        "result_id": artifact_result_id,
                        "result_schema_identity": artifact_result_schema_identity,
                        "result_digest": artifact_result_digest,
                        "result_byte_length": int(artifact_result_byte_length),
                        "project_id": project_id,
                        "source_job_id": artifact_source_job_id,
                        "source_trial_ordinal": int(artifact_source_trial_ordinal),
                        "configuration_identity": configuration_identity,
                        "engine_configuration_identity": engine_configuration_identity,
                        "dataset_identity": dataset_identity,
                        "range_identity": range_identity,
                        "benchmark_identity": benchmark_identity,
                        "engine_identity": engine_identity,
                        "build_identity": build_identity,
                        "execution_identity": (
                            trial.execution_identity or trial.planned_execution_identity
                        ),
                        "sections": sections,
                    }
                )
            except (TypeError, ValueError):
                continue
            try:
                stored_identity_length = int(artifact_identity_byte_length)
            except (TypeError, ValueError):
                continue
            if (
                artifact_identity_digest != identity_digest
                or stored_identity_length != identity_length
            ):
                continue
            if verify_payloads:
                try:
                    self.get_research_search_trial_artifact(
                        job.project_id,
                        job_id,
                        int(ordinal),
                        "overview",
                        expected_result_id=str(result_id),
                        verify_all_sections=True,
                    )
                except ResultArtifactIntegrityError:
                    continue
            reachable.add(int(ordinal))
        return reachable

    def measure_research_trial_artifact_storage(
        self, job_id: str | None = None
    ) -> dict[str, int | str | None]:
        """Measure logical bytes by storage role for Ticket 73 evidence.

        ``index_bytes`` uses SQLite's physical ``dbstat`` pages when the
        optional virtual table is available.  The bundled Python SQLite build
        does not expose that extension, so its fallback reports the logical
        indexed-key bytes plus rowid overhead instead of silently reporting
        zero.
        """
        scope = " WHERE job_id = ?" if job_id is not None else ""
        params = (job_id,) if job_id is not None else ()
        job_row = self._connection.execute(
            "SELECT COALESCE(SUM(length(payload_json)), 0) "
            "FROM studio_research_search_jobs" + scope,
            params,
        ).fetchone()[0]
        summary = self._connection.execute(
            "SELECT COALESCE(SUM(length(s.summary_json)), 0) "
            "FROM studio_research_search_job_summaries AS s"
            + (" WHERE s.job_id = ?" if job_id is not None else ""),
            params,
        ).fetchone()[0]
        trial_ledger = self._connection.execute(
            f"SELECT COALESCE(SUM(length(trial_json) "
            f"+ length(COALESCE(result_json, ''))), 0) "
            f"FROM {_SEARCH_TRIAL_LEDGER_TABLE}"
            + (" WHERE job_id = ?" if job_id is not None else ""),
            params,
        ).fetchone()[0]
        detailed = self._connection.execute(
            "SELECT COALESCE(SUM(length(payload_blob)), 0) "
            "FROM studio_research_trial_artifact_sections "
            + (
                " WHERE artifact_id IN (SELECT DISTINCT artifact_id "
                "FROM studio_research_trial_artifact_bindings WHERE job_id = ?)"
                if job_id is not None
                else ""
            ),
            params,
        ).fetchone()[0]
        inline_exact_bar_chunks = self._connection.execute(
            "SELECT COALESCE(SUM(length(payload_blob)), 0) "
            "FROM studio_research_trial_artifact_exact_chunks "
            + (
                " WHERE artifact_id IN (SELECT DISTINCT artifact_id "
                "FROM studio_research_trial_artifact_bindings WHERE job_id = ?)"
                if job_id is not None
                else ""
            ),
            params,
        ).fetchone()[0]
        shared_trial_value_chunks = self._connection.execute(
            "SELECT COALESCE(SUM(length(payload_blob)), 0) "
            "FROM studio_research_trial_artifact_shared_chunks "
            + (
                " WHERE artifact_id IN (SELECT DISTINCT artifact_id "
                "FROM studio_research_trial_artifact_bindings WHERE job_id = ?)"
                if job_id is not None
                else ""
            ),
            params,
        ).fetchone()[0]
        shared_market_bar_chunks = self._connection.execute(
            "SELECT COALESCE(SUM(length(m.payload_blob)), 0) "
            "FROM studio_research_shared_market_bar_chunks AS m "
            "WHERE m.content_key IN ("
            "SELECT DISTINCT c.market_content_key "
            "FROM studio_research_trial_artifact_shared_chunks AS c "
            "JOIN studio_research_trial_artifact_bindings AS b "
            "ON b.artifact_id = c.artifact_id"
            + (" WHERE b.job_id = ?" if job_id is not None else "")
            + ")",
            params,
        ).fetchone()[0]
        legacy_source = self._connection.execute(
            "SELECT COALESCE(SUM(length(payload_json)), 0) "
            "FROM studio_research_legacy_job_payloads"
            + (" WHERE job_id = ?" if job_id is not None else ""),
            params,
        ).fetchone()[0]
        try:
            index = self._connection.execute(
                "SELECT COALESCE(SUM(pgsize), 0) FROM dbstat "
                "WHERE (name LIKE 'studio_research%_idx' "
                "OR name LIKE 'sqlite_autoindex_studio_research%') "
                "AND pagetype IN ('internal', 'leaf')"
            ).fetchone()[0]
        except sqlite3.DatabaseError:

            def identifier(value: str) -> str:
                return '"' + value.replace('"', '""') + '"'

            index = 0
            tables = self._connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name LIKE 'studio_research%'"
            ).fetchall()
            for (table_name,) in tables:
                table_identifier = identifier(str(table_name))
                index_rows = self._connection.execute(
                    f"PRAGMA index_list({table_identifier})"
                ).fetchall()
                for index_row in index_rows:
                    index_name = str(index_row[1])
                    index_identifier = identifier(index_name)
                    columns = [
                        str(column[2])
                        for column in self._connection.execute(
                            f"PRAGMA index_info({index_identifier})"
                        ).fetchall()
                        if column[2] is not None
                    ]
                    if not columns:
                        continue
                    selected = ", ".join(identifier(column) for column in columns)
                    values = self._connection.execute(
                        f"SELECT {selected} FROM {table_identifier}"
                    ).fetchall()
                    index += sum(
                        8
                        + sum(
                            len(str(value).encode("utf-8"))
                            for value in row
                            if value is not None
                        )
                        for row in values
                    )
        exact_bar_chunk_bytes = (
            int(inline_exact_bar_chunks or 0)
            + int(shared_trial_value_chunks or 0)
            + int(shared_market_bar_chunks or 0)
        )
        return {
            "database": str(self.database),
            "job_row_bytes": int(job_row or 0),
            "summary_bytes": int(summary or 0),
            "trial_ledger_bytes": int(trial_ledger or 0),
            "detailed_artifact_bytes": int(detailed or 0) + exact_bar_chunk_bytes,
            "exact_bar_chunk_bytes": exact_bar_chunk_bytes,
            "inline_exact_bar_chunk_bytes": int(inline_exact_bar_chunks or 0),
            "shared_trial_value_chunk_bytes": int(shared_trial_value_chunks or 0),
            "shared_market_bar_chunk_bytes": int(shared_market_bar_chunks or 0),
            "preserved_legacy_source_bytes": int(legacy_source or 0),
            "index_bytes": int(index or 0),
        }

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
            current = self._read_search_lifecycle_in_transaction(job_id)
            if current is None:
                self._connection.commit()
                return None
            if current.status in {"CANCELLING", "CANCELLED", "COMPLETED", "FAILED"}:
                self._connection.commit()
                return None
            claimed_at = self._parse_claimed_at(current.claimed_at)
            same_worker = current.worker_id == worker_id
            stale = claimed_at is None or now - claimed_at >= timedelta(
                seconds=lease_seconds
            )
            if current.status == "RUNNING" and not same_worker and not stale:
                self._connection.commit()
                return None
            summary = self._read_search_summary_in_transaction(job_id)
            if summary is None:
                self._connection.commit()
                return None
            if (
                current.failure_kind == "permanent"
                or current.attempt_count >= current.max_attempts
            ):
                failure_kind: ResearchSearchFailureKind = (
                    current.failure_kind or "transient"
                )
                checkpoint = "search-attempt-limit-exhausted"
                failed = current.model_copy(
                    update={
                        "status": "FAILED",
                        "updated_at": now,
                        "completed_at": now,
                        "last_activity_at": now,
                        "activity_state": "TERMINAL",
                        "phase": "FAILED",
                        "checkpoint": checkpoint,
                        "error": current.error
                        or "Search worker attempt budget exhausted before restart",
                        "failure_kind": failure_kind,
                        "worker_id": None,
                        "claimed_at": None,
                        "winner_eligible": False,
                        "terminal_summary": ResearchSearchTerminalSummary(
                            status="FAILED",
                            phase="FAILED",
                            checkpoint=checkpoint,
                            attempted_trials=current.attempted_trials,
                            completed_trials=current.completed_trials,
                            failed_trials=current.failed_trials,
                            planned_trials=current.planned_trials,
                            invalid_trials=current.invalid_trials,
                            duplicate_trials=current.duplicate_trials,
                            rejected_trials=current.rejected_trials,
                            winner_eligible=False,
                        ),
                    }
                )
                self._write_search_lifecycle_in_transaction(failed)
                self._write_search_summary_in_transaction(
                    self._merge_search_lifecycle(summary, failed)
                )
                self._connection.commit()
                return None
            recovered_trials = [
                trial.model_copy(
                    update={
                        "status": "PENDING",
                        "execution_state": "not_attempted",
                        "error": "trial reclaimed after coordinator lease expiry",
                    }
                )
                if (
                    trial.status == "RUNNING"
                    and (stale or current.status == "RESUMABLE")
                )
                else trial
                for trial in summary.trials
            ]
            recovered_summary = summary.model_copy(update={"trials": recovered_trials})
            recovered_counts = self._search_counts(recovered_summary)
            claimed = current.model_copy(
                update={
                    **recovered_counts,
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
                    "attempt_count": current.attempt_count + 1,
                    "failure_kind": None,
                }
            )
            self._write_search_lifecycle_in_transaction(claimed)
            self._write_search_summary_in_transaction(
                self._merge_search_lifecycle(recovered_summary, claimed)
            )
            self._connection.commit()
            return self.get_research_search_job_status(job_id)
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
            lifecycle = self._read_search_lifecycle_in_transaction(job_id)
            current = self._read_search_job_status_in_transaction(job_id)
            if (
                lifecycle is None
                or current is None
                or lifecycle.status != "RUNNING"
                or lifecycle.worker_id != worker_id
                or ordinal < 0
                or ordinal >= len(current.trials)
            ):
                self._connection.commit()
                return None
            self._ensure_search_trial_rows_in_transaction(current)
            trial = current.trials[ordinal]
            if trial.status in {
                "COMPLETED",
                "RUNNING",
                "FAILED",
                "INVALID",
                "DUPLICATE",
                "REJECTED",
            }:
                self._connection.commit()
                return None
            trials = list(current.trials)
            trials[ordinal] = trial.model_copy(
                update={"status": "RUNNING", "error": None}
            )
            planned_count = max(1, current.preview.generated_trial_count or len(trials))
            claimed = current.model_copy(
                update={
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
                }
            )
            claimed = claimed.model_copy(update=self._search_counts(claimed))
            self._write_search_trial_in_transaction(claimed, claimed.trials[ordinal])
            self._write_search_lifecycle_in_transaction(
                self._lifecycle_from_job(claimed)
            )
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
        configured_workers: int | None = None,
        active_workers: int | None = None,
        queued_trials: int | None = None,
        completed_throughput_per_second: float | None = None,
        parallel_efficiency: float | None = None,
        cpu_utilization_percent: float | None = None,
        memory_high_water_bytes: int | None = None,
        process_message_bytes: int | None = None,
        diagnostics: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> ResearchSearchJobLifecycle | None:
        """Persist truthful in-flight work and renew the owning worker lease.

        This is intentionally a narrow SQL update.  It does not read the
        summary or legacy payload, serialize worker history, or rewrite any
        completed trial result.
        """
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_lifecycle_in_transaction(job_id)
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
                10 + int(80 * completed / total) if total > 0 else current.progress
            )
            activity_state = "SLOW" if eta is not None and eta >= 300 else "ACTIVE"
            self._connection.execute(
                f"""
                UPDATE {_SEARCH_LIFECYCLE_TABLE}
                SET updated_at = ?, last_activity_at = ?, activity_state = ?,
                    elapsed_seconds = ?, checkpoint = ?, phase = ?,
                    progress = ?, work_completed = ?, work_total = ?,
                    work_unit = ?, work_rate_per_second = ?,
                    estimated_remaining_seconds = ?, claimed_at = ?,
                    configured_workers = COALESCE(?, configured_workers),
                    active_workers = COALESCE(?, active_workers),
                    queued_trials = COALESCE(?, queued_trials),
                    completed_throughput_per_second = COALESCE(?, completed_throughput_per_second),
                    parallel_efficiency = COALESCE(?, parallel_efficiency),
                    cpu_utilization_percent = COALESCE(?, cpu_utilization_percent),
                    memory_high_water_bytes = COALESCE(?, memory_high_water_bytes),
                    process_message_bytes = COALESCE(?, process_message_bytes),
                    metadata_json = COALESCE(?, metadata_json)
                WHERE job_id = ? AND worker_id = ?
                  AND status IN ('RUNNING', 'CANCELLING')
                """,
                (
                    now.isoformat(),
                    now.isoformat(),
                    activity_state,
                    elapsed,
                    checkpoint,
                    phase,
                    max(current.progress, min(99, derived_progress)),
                    completed,
                    total,
                    work_unit,
                    rate,
                    eta,
                    now.isoformat(),
                    max(1, configured_workers)
                    if configured_workers is not None
                    else None,
                    max(0, active_workers) if active_workers is not None else None,
                    max(0, queued_trials) if queued_trials is not None else None,
                    max(0.0, completed_throughput_per_second)
                    if completed_throughput_per_second is not None
                    else None,
                    max(0.0, parallel_efficiency)
                    if parallel_efficiency is not None
                    else None,
                    max(0.0, cpu_utilization_percent)
                    if cpu_utilization_percent is not None
                    else None,
                    max(0, memory_high_water_bytes)
                    if memory_high_water_bytes is not None
                    else None,
                    max(0, process_message_bytes)
                    if process_message_bytes is not None
                    else None,
                    json.dumps(
                        {**current.metadata, "diagnostics": diagnostics},
                        default=_exact_json_default,
                        separators=(",", ":"),
                    )
                    if diagnostics is not None
                    else None,
                    job_id,
                    worker_id,
                ),
            )
            updated = self._read_search_lifecycle_in_transaction(job_id)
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
        allow_legacy_embedded: bool = True,
        reuse_source: tuple[str, int] | None = None,
        artifact_record: dict[str, Any] | None = None,
    ) -> ResearchSearchJob | None:
        """Seal a trial and atomically honour a concurrent cancellation."""
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            lifecycle = self._read_search_lifecycle_in_transaction(job_id)
            current = self._read_search_job_status_in_transaction(job_id)
            if (
                lifecycle is None
                or current is None
                or lifecycle.worker_id != worker_id
                or ordinal < 0
                or ordinal >= len(current.trials)
            ):
                self._connection.commit()
                return None
            if not allow_legacy_embedded and current.result_storage != "artifacts":
                raise ResultArtifactIntegrityError(
                    "production research trial writes require immutable result artifacts"
                )
            trials = list(current.trials)
            # A terminal checkpoint is immutable. A stale worker can therefore
            # never overwrite a completed trial after a restart/reattachment.
            if trials[ordinal].status in {
                "COMPLETED",
                "FAILED",
                "INVALID",
                "DUPLICATE",
                "REJECTED",
            }:
                self._connection.commit()
                return current
            self._ensure_search_trial_rows_in_transaction(current)
            persisted_trial = trial
            if current.result_storage == "artifacts":
                result = trial.result
                if artifact_record is not None:
                    published = self._publish_research_trial_artifact_in_transaction(
                        current,
                        trial,
                        artifact_record=artifact_record,
                    )
                    persisted_trial = trial.model_copy(
                        update=artifact_trial_fields(published)
                    )
                elif isinstance(result, dict) and result:
                    artifact_record = (
                        self._publish_research_trial_artifact_in_transaction(
                            current, trial, result
                        )
                    )
                    persisted_trial = trial.model_copy(
                        update=artifact_trial_fields(artifact_record)
                    )
                elif reuse_source is not None:
                    self._copy_one_research_trial_artifact_binding_in_transaction(
                        current,
                        trial,
                        reuse_source[0],
                        reuse_source[1],
                    )
                    persisted_trial = trial.model_copy(update={"result": None})
                else:
                    # A failed/rejected/cancelled outcome still has a compact
                    # terminal ledger entry, but never a null/partial result
                    # body in the job snapshot.
                    persisted_trial = trial.model_copy(update={"result": None})
            elif isinstance(trial.result, dict) and trial.result:
                # Keep the embedded compatibility body in the legacy detail
                # row, but give the returned object the same compact outcome
                # fields that the summary read model will expose.
                compact = _compact_search_trial(current, trial)
                persisted_trial = compact.model_copy(update={"result": trial.result})
            trials[ordinal] = persisted_trial
            cancelling = lifecycle.status == "CANCELLING"
            summary_base = current.model_copy(update={"trials": trials})
            if cancelling:
                summary_base = self._cancel_unfinished_search_trials(summary_base)
                trials = summary_base.trials
            counts = self._search_counts(summary_base)
            planned_count = max(1, counts["planned_trials"])
            sealed_count = sum(
                item.status
                in {"COMPLETED", "FAILED", "INVALID", "DUPLICATE", "REJECTED"}
                for item in trials
            )
            lifecycle_updated = lifecycle.model_copy(
                update={
                    **counts,
                    "updated_at": now,
                    "last_activity_at": now,
                    "activity_state": "TERMINAL" if cancelling else "ACTIVE",
                    "metadata": {
                        **lifecycle.metadata,
                        "executed_trials": counts["executed_trials"],
                        "reused_trials": counts["reused_trials"],
                    },
                    "elapsed_seconds": self._elapsed_seconds(current, now),
                    "checkpoint": f"trial-{ordinal}-sealed",
                    "phase": "CANCELLED" if cancelling else "EXECUTING",
                    "status": "CANCELLED" if cancelling else "RUNNING",
                    "progress": min(
                        current.progress,
                        99,
                    )
                    if cancelling
                    else max(
                        current.progress,
                        min(99, 10 + int(80 * sealed_count / planned_count)),
                    ),
                    "completed_at": now if cancelling else current.completed_at,
                    "estimated_remaining_seconds": None
                    if cancelling
                    else current.estimated_remaining_seconds,
                    "winner_eligible": False,
                    "worker_id": None if cancelling else worker_id,
                    "claimed_at": None if cancelling else current.claimed_at,
                    "cancellation_requested": cancelling,
                    "terminal_summary": (
                        {
                            "status": "CANCELLED",
                            "phase": "CANCELLED",
                            "checkpoint": f"trial-{ordinal}-sealed",
                            **counts,
                            "winner_eligible": False,
                        }
                        if cancelling
                        else {}
                    ),
                }
            )
            summary_updated = self._merge_search_lifecycle(
                summary_base.model_copy(update=counts),
                lifecycle_updated,
            )
            for updated_trial in summary_updated.trials:
                if updated_trial != current.trials[updated_trial.ordinal]:
                    self._write_search_trial_in_transaction(
                        summary_updated, updated_trial
                    )
            self._write_search_lifecycle_in_transaction(lifecycle_updated)
            self._connection.commit()
            return (
                summary_updated
                if current.result_storage == "artifacts"
                else self.get_research_search_job(job_id)
            )
        except Exception:
            self._connection.rollback()
            raise

    def record_research_search_trial_diagnostics(
        self,
        job_id: str,
        ordinal: int,
        diagnostics: dict[str, Any],
        *,
        worker_id: str | None = None,
        now: datetime | None = None,
    ) -> ResearchSearchJob | None:
        """Durably add out-of-band timings after artifact publication.

        The update touches only the result-free trial summary and lifecycle
        metadata.  It therefore cannot change artifact or research identity,
        but remains visible to status readers after restart/reattachment.
        """
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            lifecycle = self._read_search_lifecycle_in_transaction(job_id)
            summary = self._read_search_summary_in_transaction(job_id)
            if (
                lifecycle is None
                or summary is None
                or ordinal < 0
                or ordinal >= len(summary.trials)
                or worker_id is None
                or lifecycle.worker_id != worker_id
                or lifecycle.status
                in {"CANCELLING", "COMPLETED", "CANCELLED", "FAILED"}
            ):
                self._connection.commit()
                return None
            self._ensure_search_trial_rows_in_transaction(summary)
            trial = summary.trials[ordinal].model_copy(
                update={"diagnostics": dict(diagnostics)}
            )
            trials = list(summary.trials)
            trials[ordinal] = trial
            job_diagnostics = dict(summary.diagnostics)
            trial_timings = dict(job_diagnostics.get("trial_timings", {}))
            trial_timings[str(ordinal)] = dict(diagnostics)
            job_diagnostics["trial_timings"] = trial_timings
            summary_updated = summary.model_copy(
                update={"trials": trials, "diagnostics": job_diagnostics}
            )
            metadata = dict(lifecycle.metadata)
            metadata["diagnostics"] = job_diagnostics
            lifecycle_updated = lifecycle.model_copy(
                update={
                    "updated_at": now,
                    "last_activity_at": now,
                    "metadata": metadata,
                }
            )
            merged_summary = self._merge_search_lifecycle(
                summary_updated, lifecycle_updated
            )
            self._write_search_trial_in_transaction(merged_summary, trial)
            self._write_search_lifecycle_in_transaction(lifecycle_updated)
            self._connection.commit()
            return (
                merged_summary
                if summary.result_storage == "artifacts"
                else self.get_research_search_job(job_id)
            )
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
            current = self._read_search_lifecycle_in_transaction(job_id)
            if current is None or current.worker_id != worker_id:
                self._connection.commit()
                return self.get_research_search_job_status(job_id)
            summary = self._read_search_summary_in_transaction(job_id)
            if summary is None:
                self._connection.commit()
                return None
            summary = self._merge_search_lifecycle(summary, current)
            should_cancel = cancelled or current.status == "CANCELLING"
            if should_cancel:
                summary = self._cancel_unfinished_search_trials(summary)
            counts = self._search_counts(summary)
            status = "CANCELLED" if should_cancel else "COMPLETED"
            staged_finalist_eligible = bool(
                summary.request.execution_mode == "parameter_search"
                and summary.preview.deterministic_policy
                == "deterministic_staged_search/v1"
                and summary.preview.stage_policy
                and summary.finalist_ordinals
                and all(
                    any(
                        trial.ordinal == ordinal
                        and trial.status == "COMPLETED"
                        and trial.execution_state in {"executed", "reused"}
                        and trial.finalist
                        and trial.artifact_id
                        and trial.evidence_level == "finalist"
                        and trial.hard_gate_state == "PASSED"
                        and trial.ranking_eligible
                        and trial.evidence_stage_identity
                        and trial.finalist_source_ordinal is not None
                        and isinstance(trial.result_summary.get("staged_search"), dict)
                        and trial.result_summary["staged_search"].get(
                            "evidence_stage_identity"
                        )
                        == trial.evidence_stage_identity
                        for trial in summary.trials
                    )
                    for ordinal in summary.finalist_ordinals
                )
            )
            winner_eligible = (
                False
                if should_cancel
                else (
                    staged_finalist_eligible
                    if (
                        summary.request.execution_mode == "parameter_search"
                        and summary.preview.deterministic_policy
                        == "deterministic_staged_search/v1"
                        and summary.preview.stage_policy
                    )
                    else (
                        counts["completed_trials"] == counts["planned_trials"]
                        and counts["failed_trials"]
                        == counts["invalid_trials"]
                        == counts["duplicate_trials"]
                        == counts["rejected_trials"]
                        == 0
                    )
                )
            )
            updated = current.model_copy(
                update={
                    **counts,
                    "status": status,
                    "phase": "CANCELLED" if should_cancel else "SEALED",
                    "progress": min(current.progress, 99) if should_cancel else 100,
                    "completed_at": now,
                    "updated_at": now,
                    "last_activity_at": now,
                    "activity_state": "TERMINAL",
                    "elapsed_seconds": self._elapsed_seconds(summary, now),
                    "work_completed": current.work_completed,
                    "estimated_remaining_seconds": (
                        0
                        if not should_cancel
                        and current.work_total > 0
                        and current.work_completed >= current.work_total
                        else None
                    ),
                    "checkpoint": "cancelled"
                    if should_cancel
                    else "search-family-sealed",
                    "winner_eligible": winner_eligible,
                    "worker_id": None,
                    "claimed_at": None,
                    "cancellation_requested": should_cancel,
                    "terminal_summary": {
                        "status": status,
                        "phase": "CANCELLED" if should_cancel else "SEALED",
                        "checkpoint": "cancelled"
                        if should_cancel
                        else "search-family-sealed",
                        **counts,
                        "winner_eligible": winner_eligible,
                    },
                }
            )
            updated = updated.model_copy(
                update={
                    "metadata": {
                        **updated.metadata,
                        "diagnostics": dict(summary.diagnostics),
                        "executed_trials": counts["executed_trials"],
                        "reused_trials": counts["reused_trials"],
                    }
                }
            )
            self._write_search_lifecycle_in_transaction(updated)
            self._write_search_summary_in_transaction(
                self._merge_search_lifecycle(summary, updated)
            )
            self._connection.commit()
            return self.get_research_search_job_status(job_id)
        except Exception:
            self._connection.rollback()
            raise

    def cancel_research_search_job(
        self,
        job_id: str,
        *,
        now: datetime | None = None,
        include_details: bool = True,
    ) -> ResearchSearchJob | None:
        """Request cancellation with one idempotent durable transition."""
        now = now or datetime.now(timezone.utc)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            current = self._read_search_lifecycle_in_transaction(job_id)
            if current is None:
                self._connection.commit()
                return None
            if current.status in {"COMPLETED", "CANCELLED", "FAILED", "CANCELLING"}:
                self._connection.commit()
                # Keep the old detailed return available to direct store
                # callers, while the HTTP service uses the compact path.
                return (
                    self.get_research_search_job(job_id)
                    if include_details
                    else self.get_research_search_job_status(job_id)
                )
            immediate = current.status in {"QUEUED", "RESUMABLE"}
            updated = current.model_copy(
                update={
                    "status": "CANCELLED" if immediate else "CANCELLING",
                    "phase": "CANCELLED" if immediate else "CANCELLING",
                    "checkpoint": "cancelled"
                    if immediate
                    else "cancellation-requested",
                    "updated_at": now,
                    "last_activity_at": now,
                    "activity_state": "TERMINAL" if immediate else "ACTIVE",
                    "elapsed_seconds": self._elapsed_seconds(current, now),
                    "completed_at": now if immediate else current.completed_at,
                    "winner_eligible": False,
                    "worker_id": None if immediate else current.worker_id,
                    "claimed_at": None if immediate else current.claimed_at,
                    "cancellation_requested": True,
                    "terminal_summary": (
                        {
                            "status": "CANCELLED",
                            "phase": "CANCELLED",
                            "checkpoint": "cancelled",
                        }
                        if immediate
                        else {}
                    ),
                }
            )
            summary = self._read_search_summary_in_transaction(job_id)
            if summary is not None:
                if immediate:
                    summary = self._cancel_unfinished_search_trials(summary)
                updated = updated.model_copy(update=self._search_counts(summary))
                self._write_search_summary_in_transaction(
                    self._merge_search_lifecycle(summary, updated)
                )
            self._write_search_lifecycle_in_transaction(updated)
            self._connection.commit()
            return self.get_research_search_job_status(job_id)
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
            current = self._read_search_lifecycle_in_transaction(job_id)
            if current is None:
                self._connection.commit()
                return None
            if current.status not in {"CANCELLING", "CANCELLED"}:
                self._connection.commit()
                return self.get_research_search_job_status(job_id)
            summary = self._read_search_summary_in_transaction(job_id)
            if summary is None:
                self._connection.commit()
                return None
            if current.status == "CANCELLED" and not any(
                trial.status in {"PENDING", "RUNNING"} for trial in summary.trials
            ):
                self._connection.commit()
                return self.get_research_search_job_status(job_id)
            summary = self._cancel_unfinished_search_trials(summary)
            updated = current.model_copy(
                update={
                    **self._search_counts(summary),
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
                    "cancellation_requested": True,
                    "terminal_summary": {
                        "status": "CANCELLED",
                        "phase": "CANCELLED",
                        "checkpoint": "cancelled",
                        **self._search_counts(summary),
                        "winner_eligible": False,
                    },
                }
            )
            self._write_search_lifecycle_in_transaction(updated)
            self._write_search_summary_in_transaction(
                self._merge_search_lifecycle(summary, updated)
            )
            self._connection.commit()
            return self.get_research_search_job_status(job_id)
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
            lifecycle = self._read_search_lifecycle_in_transaction(job_id)
            current = self._read_search_job_status_in_transaction(job_id)
            if lifecycle is None or current is None:
                self._connection.commit()
                return None
            counts = self._search_counts(current)
            updated = lifecycle.model_copy(update={**counts, "updated_at": now})
            self._write_search_lifecycle_in_transaction(updated)
            self._write_search_summary_in_transaction(
                self._merge_search_lifecycle(current, updated)
            )
            self._connection.commit()
            return self.get_research_search_job_status(job_id)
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
            current = self._read_search_lifecycle_in_transaction(job_id)
            if current is None or (
                worker_id is not None and current.worker_id != worker_id
            ):
                self._connection.commit()
                return self.get_research_search_job_status(job_id)
            if not self._search_transition_allowed(current.status, status):
                self._connection.commit()
                raise ValueError(
                    f"invalid research-search transition {current.status} -> {status}"
                )
            summary = self._read_search_summary_in_transaction(job_id)
            if summary is None:
                self._connection.commit()
                return None
            lifecycle_fields = set(ResearchSearchJobLifecycle.model_fields)
            lifecycle_updates = {
                key: value
                for key, value in (updates or {}).items()
                if key in lifecycle_fields and key not in {"id", "project_id", "status"}
            }
            merged = current.model_copy(
                update={
                    **lifecycle_updates,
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
                    "cancellation_requested": status in {"CANCELLING", "CANCELLED"},
                    "terminal_summary": (
                        {
                            "status": status,
                            "phase": lifecycle_updates.get("phase", current.phase),
                            "checkpoint": lifecycle_updates.get(
                                "checkpoint", current.checkpoint
                            ),
                            "attempted_trials": current.attempted_trials,
                            "completed_trials": current.completed_trials,
                            "winner_eligible": current.winner_eligible,
                        }
                        if status in {"COMPLETED", "CANCELLED", "FAILED"}
                        else {}
                    ),
                }
            )
            merged = merged.model_copy(update=self._search_counts(summary))
            self._write_search_lifecycle_in_transaction(merged)
            self._write_search_summary_in_transaction(
                self._merge_search_lifecycle(summary, merged)
            )
            self._connection.commit()
            return self.get_research_search_job_status(job_id)
        except Exception:
            self._connection.rollback()
            raise

    def get_research_search_job_details(self, job_id: str) -> ResearchSearchJob | None:
        """Read detailed evidence through the explicit compatibility adapter.

        Production lifecycle, cache, restart, and Results overview paths must
        use :meth:`get_research_search_job_status`.  This method remains for
        direct compatibility callers and reads a preserved legacy source when
        a migrated job still has one; new artifact-only jobs stay compact.
        """
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_search_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            return None
        current = ResearchSearchJob.model_validate_json(row[0])
        detailed_payload = row[0]
        if current.result_storage == "artifacts":
            preserved = self._connection.execute(
                "SELECT payload_json FROM studio_research_legacy_job_payloads "
                "WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if preserved is not None:
                detailed_payload = preserved[0]
        detailed = ResearchSearchJob.model_validate_json(detailed_payload)
        lifecycle = self._read_search_lifecycle_in_transaction(job_id)
        summary = self._read_search_summary_in_transaction(job_id)
        if summary is not None:
            detailed = self._merge_search_trial_ledger(detailed, summary)
        detailed = self._overlay_search_trial_results_in_transaction(detailed)
        return (
            self._merge_search_lifecycle(detailed, lifecycle)
            if lifecycle is not None
            else detailed
        )

    def get_research_search_job(self, job_id: str) -> ResearchSearchJob | None:
        """Backward-compatible alias for the explicit detailed adapter."""
        return self.get_research_search_job_details(job_id)

    def get_research_search_job_status(self, job_id: str) -> ResearchSearchJob | None:
        """Read one job from compact lifecycle plus result-free summary state."""
        lifecycle = self._read_search_lifecycle_in_transaction(job_id)
        if lifecycle is None:
            self._connection.commit()
            return None
        summary = self._read_search_summary_in_transaction(job_id)
        self._connection.commit()
        result = (
            None
            if summary is None
            else self._merge_search_lifecycle(summary, lifecycle)
        )
        return (
            None
            if result is None
            else self.attach_heavy_job_capacity(result, "research_search")
        )

    def list_research_search_jobs(
        self, project_id: str | None = None
    ) -> list[ResearchSearchJob]:
        """List compact search status records, never detailed result bodies."""
        return self.list_research_search_job_summaries(project_id)

    def iter_research_search_jobs(
        self, project_id: str | None = None
    ) -> Iterator[ResearchSearchJob]:
        """Yield detailed legacy jobs for explicit compatibility callers.

        Production status/catalogue/restart paths use
        :meth:`list_research_search_job_summaries`; this iterator remains only
        for older direct callers that explicitly need the preserved result
        body.
        """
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
            detailed = ResearchSearchJob.model_validate_json(payload)
            summary = self._read_search_summary_in_transaction(detailed.id)
            if summary is not None:
                detailed = self._merge_search_trial_ledger(detailed, summary)
            detailed = self._overlay_search_trial_results_in_transaction(detailed)
            lifecycle = self._read_search_lifecycle_in_transaction(detailed.id)
            yield (
                self._merge_search_lifecycle(detailed, lifecycle)
                if lifecycle is not None
                else detailed
            )

    def list_research_search_job_summaries(
        self, project_id: str | None = None
    ) -> list[ResearchSearchJob]:
        """List search jobs without parsing embedded replay evidence.

        Normally Ticket 74 has already compacted the source row.  If a
        migration is pending or deliberately held for compatibility, the
        missing summary is built by SQLite's JSON member removal and exposes a
        stale/no-detail view until the artifact migration succeeds.
        """
        scope = " AND m.project_id = ?" if project_id is not None else ""
        params = (project_id,) if project_id is not None else ()
        missing = self._connection.execute(
            "SELECT m.job_id FROM studio_research_search_jobs AS m "
            "LEFT JOIN studio_research_search_job_summaries AS s "
            "ON m.job_id = s.job_id WHERE s.job_id IS NULL" + scope,
            params,
        ).fetchall()
        for (missing_job_id,) in missing:
            payload = self._result_free_search_job_payload_in_transaction(
                str(missing_job_id)
            )
            if payload is None:
                continue
            summary = ResearchSearchJob.model_validate_json(payload)
            self._write_search_summary_in_transaction(summary)
        if missing:
            self._connection.commit()
        if project_id is None:
            rows = self._connection.execute(
                "SELECT summary_json FROM studio_research_search_job_summaries "
                "ORDER BY updated_at DESC"
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT s.summary_json "
                "FROM studio_research_search_job_summaries AS s "
                "JOIN studio_research_search_jobs AS m ON m.job_id = s.job_id "
                "WHERE m.project_id = ? ORDER BY s.updated_at DESC",
                (project_id,),
            ).fetchall()
        summaries = [
            self._overlay_search_trial_rows_in_transaction(
                ResearchSearchJob.model_validate_json(row[0])
            )
            for row in rows
        ]
        return [
            self.attach_heavy_job_capacity(
                (
                    self._merge_search_lifecycle(summary, lifecycle)
                    if (
                        lifecycle := self._read_search_lifecycle_in_transaction(
                            summary.id
                        )
                    )
                    is not None
                    else summary
                ),
                "research_search",
            )
            for summary in summaries
        ]

    def list_research_search_job_statuses(self) -> list[tuple[str, str]]:
        """Read restart decisions from indexed lifecycle columns only."""
        self._backfill_missing_search_lifecycle_rows()
        self._connection.commit()
        rows = self._connection.execute(
            f"SELECT job_id, status FROM {_SEARCH_LIFECYCLE_TABLE} "
            "ORDER BY updated_at DESC"
        ).fetchall()
        return [(str(job_id), str(status)) for job_id, status in rows]

    def research_results_catalogue_token(self, project_id: str) -> str:
        """Return a project-scoped token for catalogue-visible state changes.

        Heartbeat fields such as ``updated_at``, progress, and last activity are
        intentionally excluded so active jobs do not rebuild the catalogue on
        every progress write.
        """
        self._backfill_missing_search_lifecycle_rows()
        search_rows = self._connection.execute(
            f"SELECT job_id, status, phase, completed_at, attempted_trials, "
            "completed_trials, failed_trials, planned_trials, invalid_trials, "
            "duplicate_trials, rejected_trials, cancellation_requested, "
            f"winner_eligible, error FROM {_SEARCH_LIFECYCLE_TABLE} "
            "WHERE project_id = ? ORDER BY job_id",
            (project_id,),
        ).fetchall()
        benchmark_rows = self._connection.execute(
            "SELECT job_id, status, "
            "json_extract(payload_json, '$.phase'), "
            "json_extract(payload_json, '$.started_at'), "
            "json_extract(payload_json, '$.completed_at'), "
            "json_extract(payload_json, '$.error'), "
            "json_extract(payload_json, '$.artifact.artifact_id') "
            "FROM studio_research_benchmark_jobs "
            "WHERE json_extract(payload_json, '$.request.project_id') = ? "
            "ORDER BY job_id",
            (project_id,),
        ).fetchall()
        return json.dumps(
            {
                "projection_version": 2,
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
        """Read the latest cache match without loading immutable evidence."""
        return self.latest_research_search_job_status_by_cache_key(
            cache_key, project_id
        )

    def latest_research_search_job_status_by_cache_key(
        self, cache_key: str, project_id: str | None = None
    ) -> ResearchSearchJob | None:
        """Read the latest cache match without loading immutable trial evidence."""
        self._backfill_missing_search_lifecycle_rows()
        scope = " AND jobs.project_id = ?" if project_id is not None else ""
        parameters = (cache_key, project_id) if project_id is not None else (cache_key,)
        row = self._connection.execute(
            "SELECT jobs.job_id FROM studio_research_search_jobs AS jobs "
            f"JOIN {_SEARCH_LIFECYCLE_TABLE} AS lifecycle "
            "ON lifecycle.job_id = jobs.job_id "
            "WHERE jobs.cache_key = ?" + scope + " "
            "ORDER BY lifecycle.updated_at DESC LIMIT 1",
            parameters,
        ).fetchone()
        return None if row is None else self.get_research_search_job_status(str(row[0]))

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
            if project.revision != expected_revision + 1:
                raise ValueError("bound project revision must advance exactly once")
            if project.references.search != job.id:
                raise ValueError("project Search reference must identify the bound job")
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
            existing_job = self._connection.execute(
                "SELECT project_id, cache_key FROM studio_research_search_jobs "
                "WHERE job_id = ?",
                (job.id,),
            ).fetchone()
            if existing_job is None:
                job = self._prepare_research_artifact_job_in_transaction(job)
                self._connection.execute(
                    "INSERT INTO studio_research_search_jobs "
                    "(job_id, project_id, updated_at, status, cache_key, payload_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        job.id,
                        job.project_id,
                        job.updated_at.isoformat(),
                        job.status,
                        job.identity.cache_key,
                        job.model_dump_json(),
                    ),
                )
                self._write_search_summary_in_transaction(job)
                self._write_search_lifecycle_in_transaction(
                    self._lifecycle_from_job(job)
                )
            elif (
                str(existing_job[0]) != project.id
                or str(existing_job[1]) != job.identity.cache_key
            ):
                raise ValueError(
                    "existing research Search job does not match the project and cache identity"
                )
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
        job = None if row is None else ExperimentsJob.model_validate(json.loads(row[0]))
        return (
            None if job is None else self.attach_heavy_job_capacity(job, "experiments")
        )

    def list_experiments_jobs(self) -> list[ExperimentsJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_experiments_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [
            self.attach_heavy_job_capacity(
                ExperimentsJob.model_validate(json.loads(row[0])), "experiments"
            )
            for row in rows
        ]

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
        join = (
            f" JOIN {table} m ON m.job_id = s.job_id" if project_id is not None else ""
        )
        scope = " WHERE m.project_id = ?" if project_id is not None else ""
        rows = self._connection.execute(
            f"SELECT s.summary_json FROM {summary_table} s{join}{scope} "
            "ORDER BY s.updated_at DESC",
            scope_params,
        ).fetchall()
        family = "experiments" if model is ExperimentsJob else "gridlab_runs"
        return [
            self.attach_heavy_job_capacity(model.model_validate_json(row[0]), family)
            for row in rows
        ]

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

    def begin_panel_robustness_attempt(
        self,
        job_id: str,
        *,
        lease_token: str,
        now: datetime | None = None,
    ) -> PanelRobustnessJob | None:
        """Spend one durable attempt only after the shared lease is acquired."""
        now = now or datetime.now(timezone.utc)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._connection.execute(
                "SELECT payload_json, status FROM studio_panel_robustness_jobs "
                "WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                self._connection.commit()
                return None
            current = PanelRobustnessJob.model_validate_json(row[0])
            if current.status not in {
                "QUEUED",
                "RUNNING",
                "RESUMABLE",
            } or not self._panel_robustness_lease_is_current(
                job_id, lease_token=lease_token, now=now
            ):
                self._connection.commit()
                return None
            if current.attempt_count >= current.max_attempts:
                failed = self._panel_job_retry_exhausted(current, now=now)
                self._connection.execute(
                    "UPDATE studio_panel_robustness_jobs SET updated_at = ?, "
                    "status = ?, payload_json = ? WHERE job_id = ? AND status = ?",
                    (
                        now.isoformat(),
                        failed.status,
                        failed.model_dump_json(),
                        job_id,
                        current.status,
                    ),
                )
                self._connection.commit()
                return None

            worker_history = list(current.worker_history)
            if current.error and not any(
                item.get("error") == current.error for item in worker_history
            ):
                worker_history.append(
                    {
                        "attempt": current.attempt_count,
                        "phase": "FAILED",
                        "checkpoint": "legacy-failure",
                        "error": current.error,
                    }
                )
            attempt_count = current.attempt_count + 1
            started_at = current.started_at or now
            job = current.model_copy(
                update={
                    "status": "RUNNING",
                    "updated_at": now,
                    "started_at": started_at,
                    "completed_at": None,
                    "elapsed_seconds": max(int((now - started_at).total_seconds()), 0),
                    "attempt_count": attempt_count,
                    "progress": 5,
                    "phase": "ADMITTING",
                    "checkpoint": "validated-request",
                    "error": None,
                    "worker_history": [
                        *worker_history,
                        {
                            "attempt": attempt_count,
                            "phase": "ADMITTING",
                            "checkpoint": "validated-request",
                        },
                    ],
                }
            )
            self._connection.execute(
                "UPDATE studio_panel_robustness_jobs SET updated_at = ?, "
                "status = 'RUNNING', payload_json = ? WHERE job_id = ? AND status = ?",
                (now.isoformat(), job.model_dump_json(), job_id, current.status),
            )
            self._connection.commit()
            return job
        except Exception:
            self._connection.rollback()
            raise

    def panel_robustness_worker_is_current(
        self, job_id: str, *, lease_token: str, attempt_count: int
    ) -> bool:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_panel_robustness_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            return False
        current = PanelRobustnessJob.model_validate_json(row[0])
        return bool(
            current.status == "RUNNING"
            and current.attempt_count == attempt_count
            and self._panel_robustness_lease_is_current(job_id, lease_token=lease_token)
        )

    def save_panel_robustness_job_if_owned(
        self, job: PanelRobustnessJob, *, lease_token: str
    ) -> bool:
        """Fence progress and terminal writes by current lease and attempt."""
        allowed_statuses = {
            "RUNNING",
            "RESUMABLE",
            "COMPLETED",
            "FAILED",
            "CANCELLED",
        }
        if job.status not in allowed_statuses:
            return False
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._connection.execute(
                "SELECT payload_json FROM studio_panel_robustness_jobs "
                "WHERE job_id = ?",
                (job.id,),
            ).fetchone()
            if row is None:
                self._connection.commit()
                return False
            current = PanelRobustnessJob.model_validate_json(row[0])
            if (
                current.status != "RUNNING"
                or current.identity != job.identity
                or current.attempt_count != job.attempt_count
                or not self._panel_robustness_lease_is_current(
                    job.id, lease_token=lease_token, now=job.updated_at
                )
            ):
                self._connection.commit()
                return False
            self._connection.execute(
                "UPDATE studio_panel_robustness_jobs SET updated_at = ?, status = ?, "
                "payload_json = ? WHERE job_id = ? AND status = 'RUNNING'",
                (
                    job.updated_at.isoformat(),
                    job.status,
                    job.model_dump_json(),
                    job.id,
                ),
            )
            self._connection.commit()
            return True
        except Exception:
            self._connection.rollback()
            raise

    def cancel_panel_robustness_job(
        self, job_id: str, *, now: datetime | None = None
    ) -> PanelRobustnessJob | None:
        """Cancel atomically so terminal completion cannot race the request."""
        now = now or datetime.now(timezone.utc)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._connection.execute(
                "SELECT payload_json FROM studio_panel_robustness_jobs "
                "WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                self._connection.commit()
                return None
            current = PanelRobustnessJob.model_validate_json(row[0])
            if current.status in {"COMPLETED", "CANCELLED", "FAILED"}:
                self._connection.commit()
                return self.attach_heavy_job_capacity(current, "panel_robustness")
            started_at = current.started_at
            cancelled = current.model_copy(
                update={
                    "status": "CANCELLED",
                    "updated_at": now,
                    "completed_at": now,
                    "elapsed_seconds": max(int((now - started_at).total_seconds()), 0)
                    if started_at is not None
                    else current.elapsed_seconds,
                    "phase": "CANCELLED",
                    "checkpoint": "cancelled",
                    "worker_history": [
                        *current.worker_history,
                        {"phase": "CANCELLED", "checkpoint": "cancelled"},
                    ],
                }
            )
            self._connection.execute(
                "UPDATE studio_panel_robustness_jobs SET updated_at = ?, "
                "status = 'CANCELLED', payload_json = ? WHERE job_id = ?",
                (now.isoformat(), cancelled.model_dump_json(), job_id),
            )
            capacity = self._capacity_row_in_transaction(job_id)
            if capacity is not None and capacity[2] == "panel_robustness":
                if capacity[3] in {"QUEUED", "INTERRUPTED", "RELEASED"}:
                    self._connection.execute(
                        f"UPDATE {_HEAVY_CAPACITY_TABLE} SET state = 'CANCELLED', "
                        "lease_token = NULL, lease_acquired_at = NULL, "
                        "lease_heartbeat_at = NULL, lease_expires_at = NULL, "
                        "updated_at = ?, reason = ? WHERE job_id = ?",
                        (now.isoformat(), "panel job cancelled", job_id),
                    )
            self._connection.commit()
            return self.attach_heavy_job_capacity(cancelled, "panel_robustness")
        except Exception:
            self._connection.rollback()
            raise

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

    def save_ticket16_candidate_evidence_job(
        self,
        job: Ticket16CandidateEvidenceJob,
        *,
        lease_token: str | None = None,
        lease_seconds: int = 60,
    ) -> bool:
        """Persist a job; worker updates must prove ownership and renew the lease."""
        now = job.updated_at
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._connection.execute(
                "SELECT payload_json, lease_token FROM "
                "studio_ticket16_candidate_evidence_jobs WHERE job_id = ?",
                (job.id,),
            ).fetchone()
            if row is None:
                if job.status != "QUEUED" or lease_token is not None:
                    self._connection.rollback()
                    return False
                self._connection.execute(
                    "INSERT INTO studio_ticket16_candidate_evidence_jobs "
                    "(job_id, project_id, search_job_id, candidate_ordinal, result_id, "
                    "updated_at, status, cache_key, payload_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        job.id,
                        job.request.project_id,
                        job.request.search_job_id,
                        job.request.candidate_ordinal,
                        job.request.result_id,
                        job.updated_at.isoformat(),
                        job.status,
                        job.identity.cache_key,
                        job.model_dump_json(),
                    ),
                )
            else:
                current = Ticket16CandidateEvidenceJob.model_validate_json(row[0])
                if current.identity != job.identity:
                    self._connection.rollback()
                    raise ValueError("Ticket 16 job identity is immutable")
                if current.cancellation_requested and job.status != "CANCELLED":
                    self._connection.rollback()
                    return False
                if lease_token is None or row[1] != lease_token:
                    self._connection.rollback()
                    return False
                terminal = job.status in {"COMPLETED", "FAILED", "CANCELLED"}
                updated = self._connection.execute(
                    "UPDATE studio_ticket16_candidate_evidence_jobs SET updated_at = ?, "
                    "status = ?, payload_json = ?, lease_token = ?, lease_expires_at = ? "
                    "WHERE job_id = ? AND lease_token = ?",
                    (
                        job.updated_at.isoformat(),
                        job.status,
                        job.model_dump_json(),
                        None if terminal else lease_token,
                        None
                        if terminal
                        else (now + timedelta(seconds=lease_seconds)).isoformat(),
                        job.id,
                        lease_token,
                    ),
                ).rowcount
                if updated != 1:
                    self._connection.rollback()
                    return False
            self._connection.commit()
            return True
        except Exception:
            self._connection.rollback()
            raise

    def claim_ticket16_candidate_evidence_job(
        self,
        job_id: str,
        *,
        lease_token: str,
        lease_seconds: int = 60,
        now: datetime | None = None,
    ) -> Ticket16CandidateEvidenceJob | None:
        """Claim queued/resumable work or reclaim an expired worker lease."""
        now = now or datetime.now(timezone.utc)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._connection.execute(
                "SELECT payload_json, status, lease_expires_at FROM "
                "studio_ticket16_candidate_evidence_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                self._connection.commit()
                return None
            status, expiry = row[1], self._capacity_datetime(row[2])
            if status not in {"QUEUED", "RESUMABLE", "RUNNING"} or (
                status == "RUNNING" and expiry is not None and expiry > now
            ):
                self._connection.commit()
                return None
            previous = Ticket16CandidateEvidenceJob.model_validate_json(row[0])
            job = previous.model_copy(
                update={
                    "status": "RUNNING",
                    "updated_at": now,
                    "started_at": previous.started_at or now,
                    "phase": previous.phase if status == "RUNNING" else "running",
                    "checkpoint": previous.checkpoint or "worker-claimed",
                }
            )
            changed = self._connection.execute(
                "UPDATE studio_ticket16_candidate_evidence_jobs SET status = 'RUNNING', "
                "updated_at = ?, payload_json = ?, lease_token = ?, lease_expires_at = ? "
                "WHERE job_id = ? AND status = ?",
                (
                    now.isoformat(),
                    job.model_dump_json(),
                    lease_token,
                    (now + timedelta(seconds=lease_seconds)).isoformat(),
                    job_id,
                    status,
                ),
            ).rowcount
            self._connection.commit()
            return job if changed == 1 else None
        except Exception:
            self._connection.rollback()
            raise

    def get_ticket16_candidate_evidence_job(
        self, job_id: str
    ) -> Ticket16CandidateEvidenceJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_ticket16_candidate_evidence_jobs "
            "WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return (
            None
            if row is None
            else Ticket16CandidateEvidenceJob.model_validate_json(row[0])
        )

    def list_ticket16_candidate_evidence_jobs(
        self, *, project_id: str | None = None
    ) -> list[Ticket16CandidateEvidenceJob]:
        if project_id is None:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_ticket16_candidate_evidence_jobs "
                "ORDER BY updated_at DESC"
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT payload_json FROM studio_ticket16_candidate_evidence_jobs "
                "WHERE project_id = ? ORDER BY updated_at DESC",
                (project_id,),
            ).fetchall()
        return [
            Ticket16CandidateEvidenceJob.model_validate_json(row[0]) for row in rows
        ]

    def latest_ticket16_candidate_evidence_job(
        self, *, cache_key: str
    ) -> Ticket16CandidateEvidenceJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_ticket16_candidate_evidence_jobs "
            "WHERE cache_key = ? ORDER BY updated_at DESC LIMIT 1",
            (cache_key,),
        ).fetchone()
        return (
            None
            if row is None
            else Ticket16CandidateEvidenceJob.model_validate_json(row[0])
        )

    def cancel_ticket16_candidate_evidence_job(
        self, job_id: str, *, now: datetime | None = None
    ) -> Ticket16CandidateEvidenceJob | None:
        now = now or datetime.now(timezone.utc)
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = self._connection.execute(
                "SELECT payload_json, status "
                "FROM studio_ticket16_candidate_evidence_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                self._connection.commit()
                return None

            job = Ticket16CandidateEvidenceJob.model_validate_json(row[0])
            status = row[1]
            if status in {"COMPLETED", "FAILED", "CANCELLED"}:
                self._connection.commit()
                return job

            if status == "QUEUED":
                job = job.model_copy(
                    update={
                        "status": "CANCELLED",
                        "updated_at": now,
                        "completed_at": now,
                        "phase": "cancelled",
                        "checkpoint": "cancelled-before-start",
                        "cancellation_requested": True,
                    }
                )
                changed = self._connection.execute(
                    "UPDATE studio_ticket16_candidate_evidence_jobs SET status = ?, "
                    "updated_at = ?, payload_json = ? "
                    "WHERE job_id = ? AND status = ?",
                    (
                        job.status,
                        now.isoformat(),
                        job.model_dump_json(),
                        job_id,
                        status,
                    ),
                ).rowcount
            elif status in {"RUNNING", "RESUMABLE"}:
                job = job.model_copy(
                    update={"updated_at": now, "cancellation_requested": True}
                )
                changed = self._connection.execute(
                    "UPDATE studio_ticket16_candidate_evidence_jobs SET updated_at = ?, "
                    "payload_json = ? WHERE job_id = ? AND status = ?",
                    (now.isoformat(), job.model_dump_json(), job_id, status),
                ).rowcount
            else:
                self._connection.commit()
                return job

            if changed != 1:
                current = self._connection.execute(
                    "SELECT payload_json FROM studio_ticket16_candidate_evidence_jobs "
                    "WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
                self._connection.commit()
                return (
                    None
                    if current is None
                    else Ticket16CandidateEvidenceJob.model_validate_json(current[0])
                )

            self._connection.commit()
            return job
        except Exception:
            self._connection.rollback()
            raise

    def get_panel_robustness_job(self, job_id: str) -> PanelRobustnessJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_panel_robustness_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        job = (
            None
            if row is None
            else PanelRobustnessJob.model_validate(json.loads(row[0]))
        )
        return (
            None
            if job is None
            else self.attach_heavy_job_capacity(job, "panel_robustness")
        )

    def list_panel_robustness_jobs(self) -> list[PanelRobustnessJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_panel_robustness_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [
            self.attach_heavy_job_capacity(
                PanelRobustnessJob.model_validate(json.loads(row[0])),
                "panel_robustness",
            )
            for row in rows
        ]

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

    def latest_panel_robustness_job_for_candidate(
        self,
        *,
        project_id: str,
        job_id: str,
        candidate_ordinal: int,
        result_id: str,
    ) -> PanelRobustnessJob | None:
        row = self._connection.execute(
            """
            SELECT payload_json
            FROM studio_panel_robustness_jobs
            WHERE json_extract(payload_json, '$.request.candidate_binding.project_id') = ?
              AND json_extract(payload_json, '$.request.candidate_binding.job_id') = ?
              AND CAST(
                    json_extract(
                        payload_json,
                        '$.request.candidate_binding.candidate_ordinal'
                    ) AS INTEGER
                  ) = ?
              AND json_extract(payload_json, '$.request.candidate_binding.result_id') = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (project_id, job_id, candidate_ordinal, result_id),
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
        job = (
            None
            if row is None
            else GridLabRunJob.model_validate(
                _migrate_gridlab_run_job_payload(json.loads(row[0]))
            )
        )
        return (
            None if job is None else self.attach_heavy_job_capacity(job, "gridlab_runs")
        )

    def list_gridlab_run_jobs(self) -> list[GridLabRunJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_gridlab_run_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [
            self.attach_heavy_job_capacity(
                GridLabRunJob.model_validate(
                    _migrate_gridlab_run_job_payload(json.loads(row[0]))
                ),
                "gridlab_runs",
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
        job = None if row is None else ArchiveSyncJob.model_validate(json.loads(row[0]))
        return (
            None if job is None else self.attach_heavy_job_capacity(job, "archive_sync")
        )

    def list_archive_jobs(self) -> list[ArchiveSyncJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_archive_sync_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [
            self.attach_heavy_job_capacity(
                ArchiveSyncJob.model_validate(json.loads(row[0])), "archive_sync"
            )
            for row in rows
        ]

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
        return job.model_copy(
            update={
                "trials": [_compact_search_trial(job, trial) for trial in job.trials]
            }
        ).model_dump_json()
    return job.model_copy(update={"result": None}).model_dump_json()


def _strip_research_search_trial_results(data: Any) -> Any:
    """Drop nested search evidence while backfilling legacy summary rows."""
    if isinstance(data, dict):
        for trial in data.get("trials", []):
            if isinstance(trial, dict):
                result = trial.get("result")
                if isinstance(result, dict) and result:
                    summary = compact_result_summary(result)
                    trial.setdefault(
                        "result_id",
                        result_identity(
                            project_id=str(data.get("project_id", "")),
                            job_id=str(data.get("id", "")),
                            family_identity=str(
                                ((data.get("identity") or {}).get("family", ""))
                            ),
                            candidate_ordinal=int(trial.get("ordinal", 0)),
                            configuration_identity=str(
                                trial.get("configuration_identity", "")
                            ),
                            engine_configuration_identity=trial.get(
                                "engine_configuration_identity"
                            ),
                            result=result,
                        ),
                    )
                    trial.setdefault("result_summary", summary)
                    trial.setdefault(
                        "artifact_sections", list(summary["available_sections"])
                    )
                trial["result"] = None
    return data


def _compact_search_trial(job: ResearchSearchJob, trial: Any) -> Any:
    """Strip one trial result while retaining a compact legacy outcome."""
    result = trial.result
    updates: dict[str, Any] = {"result": None}
    if isinstance(result, dict) and result:
        record = compact_result_summary(result)
        updates.update(
            result_id=trial.result_id
            or result_identity(
                project_id=job.project_id,
                job_id=job.id,
                family_identity=job.identity.family,
                candidate_ordinal=trial.ordinal,
                configuration_identity=trial.configuration_identity,
                engine_configuration_identity=trial.engine_configuration_identity,
                result=result,
            ),
            result_summary=record,
            artifact_sections=list(record["available_sections"]),
        )
    return trial.model_copy(update=updates)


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
