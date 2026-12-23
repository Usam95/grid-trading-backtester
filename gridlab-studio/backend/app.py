"""FastAPI application — REST surface + static SPA host for gridlab-studio.

Run with ``python run.py`` or ``uvicorn backend.app:app``. All compute routes
are thin wrappers around :mod:`backend.service`; engine ``ValueError`` (bad
config) is surfaced as a clean HTTP 400 so the UI can show a friendly message.
"""

from __future__ import annotations

import io
import logging
import os
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Literal, cast
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles

from backend import __version__
from backend import service
from backend import runtime_evidence
from backend.testnet_reports import router as testnet_reports_router
from backend.archive_inventory import (
    ArchiveInventoryError,
    production_archive_inventory,
)
from backend.presets import (
    ECONOMICS_METRICS,
    GUIDE,
    HEADLINE_METRICS,
    METRIC_META,
    PRESET_INDEX,
    PRESETS,
    VENUES,
)
from backend.schemas import (
    ArchiveSyncJob,
    BinanceEurResearchCatalog,
    BinanceDatasetPreview,
    BinanceDatasetRequest,
    CanonicalAdaptivePresentation,
    CanonicalAdaptiveRequest,
    DatasetManifest,
    DatasetAnalysisRequest,
    DatasetAnalysisResponse,
    DatasetBrowserResponse,
    ProductionArchiveInventoryResponse,
    ProductionArchiveRepairRequest,
    StudioDatasetBrowserEntry,
    EpochTransitionPresentation,
    ExperimentsJob,
    ExperimentsJobRequest,
    GridLabDatasetSelectionRequest,
    GridLabDatasetSelectionResponse,
    GridLabRunConfigurationEvidence,
    GridLabRunJob,
    GridLabRunRequest,
    GridLabRunSubmissionSpec,
    FrozenProductionPanel,
    GridPreviewBody,
    GridSearchBody,
    ImportDatasetBody,
    ManifestedBacktestBody,
    ProductionArchiveBacktestBody,
    MonteCarloBody,
    ProductionDatasetProvenance,
    ResearchJob,
    ResearchJobRequest,
    ResearchProject,
    ResearchProjectCreateRequest,
    ResearchProjectResumeStepRequest,
    ResearchProjectUpdateRequest,
    ResearchApiErrorCode,
    ResearchDataSelection,
    ResearchDataSelectionBindRequest,
    ResearchDataSelectionBindResponse,
    ResearchDataWorkspace,
    ResearchDataWorkspaceSymbol,
    ResearchConfigurationCatalogue,
    ResearchConfigurationPreviewRequest,
    ResearchConfigurationReview,
    ResearchConfigurationRecord,
    ResearchConfigurationSaveRequest,
    ResearchConfigurationSaveResponse,
    OperatorControlsPresentation,
    RobustnessBody,
    RunBacktestBody,
    SafetyPosturePresentation,
    StudioBacktestRun,
    StudioConfiguration,
    StudioPrimaryResult,
    WalkForwardBody,
    WalkForwardEvidenceBody,
    PanelRobustnessEvidenceBody,
    PanelRobustnessJob,
    PanelRobustnessJobRequest,
    CandidateSelectionBody,
    CandidateSelectionArtifact,
    ResearchBenchmarkArtifact,
    ResearchBenchmarkBindRequest,
    ResearchBenchmarkBindResponse,
    ResearchBenchmarkCatalogue,
    ResearchBenchmarkDefinition,
    ResearchBenchmarkJob,
    ResearchBenchmarkRequest,
    ResearchBenchmarkSelection,
    ResearchBenchmarkAllocation,
    ResearchBenchmarkExecution,
    ResearchBenchmarkHoldings,
    ResearchBenchmarkCosts,
    ResearchBenchmarkVenue,
    ResearchDurableJobSummaryResponse,
    ResearchSearchJob,
    ResearchSearchPreview,
    ResearchSearchRequest,
    ResearchSearchTrial,
    ResearchCandidateEvidence,
    ResearchCandidateDecisionView,
    ResearchCandidateDecisionCandidate,
    ResearchCandidateHandoffState,
    ResearchCandidateDecisionRequest,
    ResearchCandidateSelectionRecord,
    ResearchCandidateHandoffManifest,
    ResearchCandidateHandoffRequest,
    Ticket16CandidateEvidenceIdentity,
    Ticket16CandidateEvidenceJob,
    Ticket16CandidateEvidenceRequest,
    ResearchCandidateComparison,
    ResearchCandidateComparisonRequest,
    ResearchResultsCatalogue,
    ResearchResultSectionAnyResponse,
    ResearchGridTradeBarsResponse,
    ResearchSelectedResult,
    PanelRobustnessJobIdentity,
)
from backend import benchmark_registry
from backend.research_candidate_binding import (
    CandidateBindingError,
    CandidatePanelBinding,
    bind_candidate_panel_job,
)
from backend.research_candidate_evidence import compose_candidate_evidence
from backend.research_candidate_decision import (
    TICKET118_DEVELOPMENT_END,
    TICKET118_SOURCE_START,
    TICKET118_SOURCE_END,
    decide_search_candidates,
)
from backend.research_candidate_gate_view import candidate_gate_view
from backend.research_candidate_ranking import RANKING_POLICY_IDENTITY
from backend.research_candidate_handoff import (
    assess_candidate_handoff,
    manifest_payload,
)
from backend.research_holdout_lifecycle import (
    locked_project_holdout_lifecycle,
    resolve_project_holdout_lifecycle,
)
from backend.research_performance_exposure_service import (
    resolve_candidate_family_exposure,
)
from backend.research_ticket16_binding import (
    Ticket16ArtifactBindingError,
    resolve_ticket16_artifact,
)
from backend.research_ticket16_worker import execute_ticket16_candidate_evidence_job
from backend.benchmark_registry import (
    benchmark_identity,
    compare_artifacts,
    economic_configuration_identity,
    project_benchmark_artifact_id,
    project_benchmark_expectations,
)
from gridlab.canonical._identity import content_identity
from gridlab.research.holdout_package import SQLiteHoldoutPackageStore
from gridlab.data.binance_panel import (
    load_production_activation_observation,
    create_production_snapshot_with_candles,
)
from backend.experiments_jobs import (
    ResolvedExperimentsExecution,
    identity_for as experiments_identity_for,
    manifested_dataset_identity,
    performance_budget,
    production_dataset_identity,
    synthetic_dataset_identity,
)
from backend.panel_robustness_jobs import (
    PANEL_ROBUSTNESS_JOB_CODE_IDENTITY,
    QUALIFICATION_POLICY_ID,
    build_panel_robustness_base,
    identity_for as panel_robustness_identity_for,
    resolve_panel_robustness_request,
    request_with_admitted_assets,
)
from backend.studio_catalogs import StudioCatalogRepository, studio_catalog_repository
from backend.studio_datasets import StudioDatasetRepository, studio_dataset_repository
from backend.studio_panels import (
    DEFAULT_ARCHIVE,
    StudioProductionPanelRepository,
    studio_production_panel_repository,
)
from backend.studio_analysis import DatasetAnalysisService
from backend.studio_runs import (
    ArchiveJobOverlapError,
    HEAVY_STUDIO_JOB_FAMILIES,
    ImmutableResearchRecordConflictError,
    ProjectRevisionConflictError,
    SqliteStudioRunStore,
    studio_run_store,
)
from backend.research_jobs import build_result, identity_for
from backend.research_projects import (
    StaleProjectRevisionError,
    apply_update as apply_project_update,
    new_project,
)
from backend.research_results import (
    ResultArtifactIntegrityError,
    ResultIdentityMismatchError,
    StaleResultError,
    build_benchmark_result,
    build_results_catalogue,
    compare_search_candidates,
    build_search_trial_result,
    build_search_trial_bar_range,
    build_search_trial_section,
)
from backend.research_evidence_export import (
    EvidenceExportError,
    build_search_trial_evidence_export,
)
from backend.research_capacity import (
    MAX_SUPPORTED_SEARCH_BARS,
    MAX_SUPPORTED_SELECTED_REPLAY_BARS,
)
from backend.research_data_selection import (
    bind_data_selection,
    build_data_selection,
    replay_range_suggestions,
)
from backend.research_configurations import (
    bind_configuration,
    build_catalogue,
    build_record,
    build_review,
)
from backend.gridlab_runs import (
    build_gridlab_run_configuration_preview,
    build_gridlab_run_job_identity,
    build_gridlab_studio_configuration,
    compute_gridlab_run_evidence,
    materialize_gridlab_run_job,
    resolve_gridlab_dataset_selection,
    resolve_gridlab_submission_selection,
    run_gridlab_job,
)
from backend.research_search import (
    build_search_plan,
    materialize_public_job as materialize_research_search_job,
)
from backend.research_search_service import (
    ResearchSearchTransientServiceError,
    execute_research_search_job,
    research_search_service,
)
from backend.research_api_errors import (
    research_api_error_responses,
    research_api_http_error,
)
from backend.research_error_catalog import research_api_error_detail
from gridlab.research.panel_robustness import EvidenceCancelled

TYPED_FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend-typed-dist"
# Research Studio V2 shares this backend authority and ships as a separate build.
RESEARCH_V2_DIR = Path(__file__).resolve().parent.parent / "frontend-research-v2-dist"
logger = logging.getLogger(__name__)


def _research_api_error(
    code: ResearchApiErrorCode, exc: Exception | None = None
) -> HTTPException:
    if exc is not None:
        # Keep the original exception text in backend logs while returning only
        # the stable, safe catalogue entry to the HTTP caller.
        logger.info(
            "Research API failure %s (%s): %s",
            code,
            type(exc).__name__,
            exc,
        )
    return research_api_http_error(code)


# BE-02: this Studio is designed to run on one operator's own machine
# (docs/domain/operator-studio/CONTEXT.md's "operator workstation"). By default
# no token is configured and every request is allowed, matching the existing
# local-only usage model with no test changes required. Setting
# GRIDLAB_STUDIO_API_TOKEN opts into requiring a matching
# `Authorization: Bearer <token>` header on every API route, for anyone who
# exposes this backend beyond a fully trusted local machine.
def require_operator_token(authorization: str | None = Header(default=None)) -> None:
    expected = os.environ.get("GRIDLAB_STUDIO_API_TOKEN")
    if not expected:
        return
    provided = None
    if authorization and authorization.lower().startswith("bearer "):
        provided = authorization[len("bearer ") :].strip()
    if provided != expected:
        raise HTTPException(status_code=401, detail="Missing or invalid operator token")


def _configured_cors_origins() -> list[str]:
    configured = os.environ.get("GRIDLAB_STUDIO_CORS_ORIGINS")
    if configured:
        return [origin.strip() for origin in configured.split(",") if origin.strip()]
    # Default to the known local Studio origins (Vite dev server + same-origin
    # static host) instead of a wildcard, since the SPA and API are normally
    # served from the same trusted local machine.
    return [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    ]


app = FastAPI(
    title="gridlab studio",
    version=__version__,
    description="A beautiful, informative studio for the gridlab grid-trading backtester.",
    dependencies=[Depends(require_operator_token)],
)
app.include_router(testnet_reports_router)


@app.exception_handler(RequestValidationError)
async def _safe_research_request_validation_error(
    request: Request, exc: RequestValidationError
):
    path = request.url.path
    if request.method == "POST" and (
        path.endswith("/search/preview") or path.endswith("/search/jobs")
    ):
        logger.info("Research Search request validation failed: %s", exc)
        detail = research_api_error_detail("invalid_search_plan")
        return JSONResponse(
            status_code=422,
            content={"detail": detail.model_dump(mode="json")},
        )
    return await request_validation_exception_handler(request, exc)


app.add_middleware(
    CORSMiddleware,
    allow_origins=_configured_cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)


# BE-04: centralizes each job kind's resumable-status set in one place instead
# of repeating the literal set at every call site. archive_sync intentionally
# has no "RESUMABLE" entry: ArchiveSyncJob.status (schemas.py) is a narrower
# Literal["QUEUED", "RUNNING", "COMPLETED", "FAILED"] with no resumable state.
_JOB_RESUME_ELIGIBLE_STATUSES: dict[str, frozenset[str]] = {
    "research": frozenset({"QUEUED", "RUNNING", "RESUMABLE"}),
    "experiments": frozenset({"QUEUED", "RUNNING", "RESUMABLE"}),
    "archive_sync": frozenset({"QUEUED", "RUNNING", "CANCELLING"}),
    "panel_robustness": frozenset({"QUEUED", "RUNNING", "RESUMABLE"}),
    "gridlab_runs": frozenset({"QUEUED", "RUNNING", "RESUMABLE"}),
    "benchmarks": frozenset({"QUEUED", "RUNNING", "RESUMABLE", "CANCELLING"}),
    "research_search": frozenset({"QUEUED", "RUNNING", "RESUMABLE"}),
}

# Serializes each durable job's lookup-through-insert critical section within
# this process, so near-simultaneous equivalent or overlapping requests cannot
# both observe "no existing job" and create duplicate work.
_JOB_CREATION_LOCK = threading.Lock()

# Serializes archive-job state transitions so cancellation cannot be lost to a
# simultaneous worker start/progress/completion write.

# Serializes the read-modify-write of a research project's optimistic-revision
# mutation within this process, so a stale update cannot slip between another
# request's revision check and its write.
_PROJECT_MUTATION_LOCK = threading.Lock()


def _heavy_job_record(
    store: SqliteStudioRunStore, family: str, job_id: str
) -> Any | None:
    """Read only the family's status projection needed before dispatch."""
    readers = {
        "research": store.get_job,
        "experiments": store.get_experiments_job,
        "archive_sync": store.get_archive_job,
        "panel_robustness": store.get_panel_robustness_job,
        "gridlab_runs": store.get_gridlab_run_job,
        "benchmarks": store.get_benchmark_job,
        "research_search": store.get_research_search_job_status,
        "ticket16_candidate": store.get_ticket16_candidate_evidence_job,
    }
    reader = readers.get(family)
    if reader is None:
        raise ValueError(f"unclassified Studio job family: {family}")
    return reader(job_id)


def _finalize_queued_heavy_cancellation(
    family: str, job_id: str, database: Path
) -> None:
    """Materialize a queued cancellation without entering a heavy executor."""
    now = datetime.now(timezone.utc)
    with SqliteStudioRunStore(database) as store:
        current = _heavy_job_record(store, family, job_id)
        if current is None or current.status in {"CANCELLED", "COMPLETED", "FAILED"}:
            return
        if family == "research_search":
            store.finalize_cancelling_research_search_job(job_id, now=now)
            return
        if family == "ticket16_candidate":
            store.cancel_ticket16_candidate_evidence_job(job_id, now=now)
            return
        if family == "archive_sync":
            store.update_archive_job_atomic(
                job_id,
                updates={
                    "status": "CANCELLED",
                    "phase": "CANCELLED",
                    "updated_at": now,
                },
            )
            return
        if family == "benchmarks":
            store.save_benchmark_job(_finalize_benchmark_cancellation(current))
            return
        if family == "panel_robustness":
            store.cancel_panel_robustness_job(job_id, now=now)
            return
        store_method = cast(
            Callable[[Any], Any],
            {
                "research": store.save_job,
                "experiments": store.save_experiments_job,
                "panel_robustness": store.save_panel_robustness_job,
                "gridlab_runs": store.save_gridlab_run_job,
            }[family],
        )
        store_method(
            current.model_copy(
                update={
                    "status": "CANCELLED",
                    "updated_at": now,
                    "phase": "CANCELLED",
                    "checkpoint": "cancelled-before-admission",
                    "error": "cancelled while queued for heavy capacity",
                }
            )
        )


def _execute_admitted_heavy_job(
    family: str, job_id: str, database: Path, *, lease_token: str
) -> None:
    with SqliteStudioRunStore(database) as store:
        job = _heavy_job_record(store, family, job_id)
    if job is None:
        return
    if family == "research":
        _execute_research_job(job_id, job.request, database)
    elif family == "experiments":
        _execute_experiments_job(job_id, job.request, database)
    elif family == "archive_sync":
        _execute_archive_sync_job(job_id, database)
    elif family == "panel_robustness":
        _execute_panel_robustness_job(
            job_id, job.request, database, lease_token=lease_token
        )
    elif family == "gridlab_runs":
        repository = studio_production_panel_repository()
        root = getattr(repository, "root", DEFAULT_ARCHIVE)
        run_gridlab_job(job_id, job.request, database, root)
    elif family == "benchmarks":
        _execute_benchmark_job(job_id, job.request, database)
    elif family == "research_search":
        repository = studio_production_panel_repository()
        root = getattr(repository, "root", DEFAULT_ARCHIVE)
        _execute_research_search_job(job_id, database, root)
    elif family == "ticket16_candidate":
        execute_ticket16_candidate_evidence_job(
            job_id, database, studio_production_panel_repository()
        )
    else:
        raise ValueError(f"unclassified Studio job family: {family}")


def _run_admitted_heavy_job(family: str, job_id: str, database: Path) -> None:
    lease_token = str(uuid4())
    with SqliteStudioRunStore(database) as store:
        admission = store.claim_heavy_job(family, job_id, lease_token=lease_token)
    if admission is None or not admission.acquired:
        if admission is not None and admission.state == "CANCELLED":
            _finalize_queued_heavy_cancellation(family, job_id, database)
        elif (
            admission is not None
            and admission.state in {"QUEUED", "INTERRUPTED"}
            and admission.blocking_job_id is None
        ):
            # A contender may be the first worker to notice an expired owner.
            # Wake the deterministically requeued owner so stale recovery does
            # not leave the queue stranded behind a dead executor.
            with SqliteStudioRunStore(database) as store:
                next_job = store.next_heavy_job()
            if next_job is not None:
                _dispatch_heavy_job(next_job[0], next_job[1], database)
        return
    stop_heartbeat = threading.Event()

    def heartbeat() -> None:
        while not stop_heartbeat.wait(5.0):
            with SqliteStudioRunStore(database) as heartbeat_store:
                if not heartbeat_store.renew_heavy_job(job_id, lease_token=lease_token):
                    return

    heartbeat_thread = threading.Thread(target=heartbeat, daemon=True)
    heartbeat_thread.start()
    try:
        _execute_admitted_heavy_job(family, job_id, database, lease_token=lease_token)
    finally:
        stop_heartbeat.set()
        heartbeat_thread.join(timeout=1.0)
        with SqliteStudioRunStore(database) as store:
            released = store.release_heavy_job(
                job_id,
                lease_token=lease_token,
                reason=f"{family} executor finished",
            )
            next_job = store.next_heavy_job() if released else None
        if released and next_job is not None:
            _dispatch_heavy_job(next_job[0], next_job[1], database)


def _dispatch_heavy_job(family: str, job_id: str, database: Path) -> None:
    """Register and attempt one durable shared-capacity dispatch."""
    if family not in HEAVY_STUDIO_JOB_FAMILIES:
        raise ValueError(f"unclassified Studio job family: {family}")
    with SqliteStudioRunStore(database) as store:
        job = _heavy_job_record(store, family, job_id)
        if job is None:
            return
        store.register_heavy_job(family, job_id, created_at=job.created_at)
    threading.Thread(
        target=_run_admitted_heavy_job,
        args=(family, job_id, database),
        daemon=True,
    ).start()


@app.on_event("startup")
def resume_local_research_jobs() -> None:
    """Reconnect unfinished local jobs after a Studio service restart."""
    database = _research_store_path()
    with SqliteStudioRunStore(database) as store:
        # Ticket 74 migrates legacy embedded search evidence before startup
        # reattachment.  The migration is resumable and preserves the exact
        # legacy source; a partial checkpoint therefore remains readable by
        # the explicit compatibility adapter while the next startup retries.
        store.migrate_research_result_payloads()
    with SqliteStudioRunStore(database) as store:
        search_job_statuses = store.list_research_search_job_statuses()
        # A crash between durable Ticket 16 insertion and capacity dispatch
        # must not strand an otherwise restartable candidate job.
        for ticket16_job in store.list_ticket16_candidate_evidence_jobs():
            if ticket16_job.status in {"QUEUED", "RUNNING", "RESUMABLE"}:
                store.register_heavy_job(
                    "ticket16_candidate",
                    ticket16_job.id,
                    created_at=ticket16_job.created_at,
                )
        # Cancellation is a durable one-way transition. Startup finalises
        # persisted CANCELLING rows and repairs older CANCELLED snapshots with
        # unfinished trials before reattaching workers.
        for job_id, status in search_job_statuses:
            if status in {"CANCELLING", "CANCELLED"}:
                store.finalize_cancelling_research_search_job(job_id)
        store.fail_exhausted_resumable_panel_jobs()
        store.recover_heavy_job_admissions()
        admissions = store.list_heavy_job_admissions()
    for capacity in admissions:
        if capacity.state in {"QUEUED", "INTERRUPTED"}:
            _dispatch_heavy_job(capacity.family, capacity.job_id, database)


def _guard(fn, *args, **kwargs):
    """Run a service call, translating engine errors into HTTP 400."""
    try:
        return fn(*args, **kwargs)
    except HTTPException:
        raise
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=500, detail=f"{type(exc).__name__}: {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "service": "gridlab-studio", "version": __version__}


@app.get("/api/meta")
def meta() -> dict:
    """Everything the UI needs to render the configurator and explainers."""
    return {
        "presets": PRESETS,
        "default_spec": PRESET_INDEX["spot-neutral-range"]["spec"],
        "metric_meta": METRIC_META,
        "headline_metrics": HEADLINE_METRICS,
        "guide": GUIDE,
        "enums": {
            "market_type": ["spot"],
            "spacing": ["arithmetic", "geometric", "atr"],
            "direction": ["neutral", "long"],
            "sizing_mode": [
                "fixed_quote",
                "fixed_base",
                "percent_equity",
                "martingale",
            ],
            "fill_mode": ["conservative", "optimistic"],
            "regime": ["range", "trend", "random"],
            "filter_kind": ["none", "trend", "regime", "rsi"],
            "data_kind": ["binance", "synthetic"],
            "interval": ["1m", "5m", "15m", "1h", "4h", "1d"],
            "bootstrap_side": ["LONG"],
        },
        "venues": VENUES,
        "economics_metrics": ECONOMICS_METRICS,
        "objectives": [
            "deflated_sharpe",
            "sharpe",
            "total_return",
            "calmar",
            "profit_factor",
            "sortino",
        ],
    }


# ---------------------------------------------------------------------------
# Backtest
# ---------------------------------------------------------------------------


@app.post("/api/backtest")
def backtest(body: RunBacktestBody) -> dict:
    spec = body.spec.to_spec()
    return _guard(
        service.run_backtest,
        spec,
        with_report=body.options.with_report,
        include_trades=body.options.include_trades,
    )


@app.get("/api/studio/configuration", response_model=StudioConfiguration)
def studio_configuration() -> StudioConfiguration:
    """Return the canonical defaults for Ticket 02's migrated static Spot slice."""
    return build_gridlab_studio_configuration()


@app.post(
    "/api/studio/canonical-adaptive",
    response_model=CanonicalAdaptivePresentation,
)
def canonical_adaptive(
    body: CanonicalAdaptiveRequest,
) -> CanonicalAdaptivePresentation:
    """Present one deterministic legacy-to-canonical adaptive characterization."""
    payload = _guard(
        service.characterize_canonical_adaptive,
        body.model_dump(),
    )
    return CanonicalAdaptivePresentation.model_validate(payload)


def candidate_holdout_package_store() -> Iterator[SQLiteHoldoutPackageStore | None]:
    """Open only an explicitly configured, already existing Ticket103 store."""
    configured = os.environ.get("GRIDLAB_HOLDOUT_DATABASE")
    if not configured or not Path(configured).is_file():
        yield None
        return
    path = Path(configured)
    try:
        with sqlite3.connect(
            f"file:{path.resolve().as_posix()}?mode=ro", uri=True
        ) as probe:
            tables = {
                row[0]
                for row in probe.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if (
                not {
                    "holdout_consumption",
                    "holdout_exposure_active",
                    "holdout_exposure_snapshots",
                }
                <= tables
            ):
                valid_store = False
            else:
                active = probe.execute(
                    "SELECT 1 FROM holdout_exposure_active AS a "
                    "JOIN holdout_exposure_snapshots AS s ON s.snapshot_id=a.snapshot_id "
                    "WHERE a.singleton=1"
                ).fetchone()
                valid_store = active is not None
    except (OSError, sqlite3.Error):
        yield None
        return
    if not valid_store:
        yield None
        return
    try:
        holdout_store = SQLiteHoldoutPackageStore(path, check_same_thread=False)
    except (OSError, sqlite3.Error):
        yield None
        return
    try:
        yield holdout_store
    finally:
        holdout_store.close()


@app.get(
    "/api/studio/safety-posture",
    response_model=SafetyPosturePresentation,
)
def safety_posture() -> SafetyPosturePresentation:
    """Present separate deterministic Ticket 09 safety and lifecycle facts."""
    return SafetyPosturePresentation.model_validate(
        _guard(service.characterize_safety_posture)
    )


@app.get(
    "/api/studio/operator-controls",
    response_model=OperatorControlsPresentation,
)
def operator_controls() -> OperatorControlsPresentation:
    """Present deterministic Ticket 10 control previews and terminal disposal."""
    return OperatorControlsPresentation.model_validate(
        _guard(service.characterize_operator_controls)
    )


@app.get(
    "/api/studio/epoch-transition",
    response_model=EpochTransitionPresentation,
)
def epoch_transition(scenario: str = "nominal") -> EpochTransitionPresentation:
    """Present deterministic Ticket 12 guarded epoch-transition progress."""
    return EpochTransitionPresentation.model_validate(
        _guard(service.characterize_epoch_transition, scenario=scenario)
    )


@app.get(
    "/api/studio/catalogs/binance/eur",
    response_model=BinanceEurResearchCatalog,
)
def get_binance_eur_catalog(
    refresh: bool = False,
    repository: StudioCatalogRepository = Depends(studio_catalog_repository),
) -> BinanceEurResearchCatalog:
    """Return a dated public Testnet/production EUR intersection."""
    catalog = _guard(repository.get, refresh=refresh)
    return BinanceEurResearchCatalog.model_validate(asdict(catalog))


@app.get(
    "/api/studio/archives/binance/eur",
    response_model=FrozenProductionPanel,
)
def get_frozen_production_panel(
    refresh: bool = False,
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> FrozenProductionPanel:
    """Return the synchronized ten-symbol EUR production archive status."""
    return FrozenProductionPanel.model_validate(_guard(repository.get, refresh=refresh))


@app.post(
    "/api/studio/archives/binance/eur/synchronize",
    response_model=FrozenProductionPanel,
)
def synchronize_production_archive(
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> FrozenProductionPanel:
    """Download, verify, and atomically publish missing EUR production partitions."""
    return FrozenProductionPanel.model_validate(_guard(repository.synchronize))


def _save_archive_job(database: Path, job_id: str, **updates: object) -> None:
    with SqliteStudioRunStore(database) as store:
        store.update_archive_job_atomic(
            job_id,
            updates={"updated_at": datetime.now(timezone.utc), **updates},
        )


def _execute_archive_sync_job(job_id: str, database: Path) -> None:
    try:
        with SqliteStudioRunStore(database) as store:
            job = store.get_archive_job(job_id)
        if job is None:
            return
        # A cancel requested while still queued stops before any download.
        if job.status == "CANCELLING":
            _save_archive_job(database, job_id, status="CANCELLED", phase="CANCELLED")
            return
        _save_archive_job(database, job_id, status="RUNNING", phase="DOWNLOADING")
        repository = studio_production_panel_repository()

        def progress(completed: int, total: int, failed: int) -> None:
            _save_archive_job(
                database,
                job_id,
                completed_partitions=completed,
                total_partitions=total,
                failed_partitions=failed,
                progress=99 if total == 0 else min(99, round(completed * 100 / total)),
                phase="VALIDATING" if failed else "DOWNLOADING",
            )

        def should_cancel() -> bool:
            with SqliteStudioRunStore(database) as cancel_store:
                current = cancel_store.get_archive_job(job_id)
            return current is not None and current.status == "CANCELLING"

        result = repository.synchronize(
            symbols=[job.symbol] if job.scope == "symbol" and job.symbol else None,
            progress_callback=progress,
            should_cancel=should_cancel,
        )
        with SqliteStudioRunStore(database) as store:
            completed_job = store.get_archive_job(job_id)
        if result.get("cancelled"):
            _save_archive_job(database, job_id, status="CANCELLED", phase="CANCELLED")
        elif completed_job is not None and completed_job.failed_partitions:
            blocking_reasons = cast(list[str], result.get("blocking_reasons", []))
            relevant_reasons = [
                reason
                for reason in blocking_reasons
                if job.scope == "all" or not job.symbol or reason.startswith(job.symbol)
            ]
            detail = "; ".join(relevant_reasons)
            _save_archive_job(
                database,
                job_id,
                status="FAILED",
                phase="COMPLETED_WITH_ERRORS",
                error=detail
                or (
                    f"{completed_job.failed_partitions} partition(s) were quarantined "
                    "during validation"
                ),
            )
        else:
            _save_archive_job(
                database, job_id, status="COMPLETED", progress=100, phase="COMPLETED"
            )
    except Exception as exc:  # noqa: BLE001
        _save_archive_job(
            database,
            job_id,
            status="FAILED",
            phase="FAILED",
            error=f"{type(exc).__name__}: {exc}",
        )


@app.post(
    "/api/studio/archives/binance/eur/synchronize/jobs",
    response_model=ArchiveSyncJob,
    status_code=202,
)
def create_archive_sync_job(
    symbol: str | None = None,
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ArchiveSyncJob:
    normalized = symbol.upper() if symbol else None
    if normalized and not normalized.endswith("EUR"):
        raise HTTPException(
            status_code=400, detail="Archive synchronization only supports EUR symbols"
        )
    preview = _guard(repository.get)
    symbols = cast(
        list[dict[str, object]], cast(dict[str, object], preview["preview"])["symbols"]
    )
    selected = [
        item for item in symbols if normalized is None or item["symbol"] == normalized
    ]
    if normalized and not selected:
        raise HTTPException(
            status_code=404, detail=f"EUR symbol not found: {normalized}"
        )
    scope: Literal["all", "symbol"] = "symbol" if normalized else "all"
    total = sum(int(cast(int, item["pending_partitions"])) for item in selected)
    now = datetime.now(timezone.utc)
    job = ArchiveSyncJob(
        id=str(uuid4()),
        status="QUEUED",
        scope=scope,
        symbol=normalized,
        created_at=now,
        updated_at=now,
        total_partitions=total,
        completed_partitions=0,
        failed_partitions=0,
        progress=0,
        phase="QUEUED",
    )
    try:
        job, created = store.create_or_reuse_archive_job_atomic(job)
    except ArchiveJobOverlapError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not created:
        return store.attach_heavy_job_capacity(job, "archive_sync")
    _dispatch_heavy_job("archive_sync", job.id, store.database)
    return store.attach_heavy_job_capacity(job, "archive_sync")


@app.post(
    "/api/studio/archives/binance/eur/synchronize/jobs/{job_id}/cancel",
    response_model=ArchiveSyncJob,
)
def cancel_archive_sync_job(
    job_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> ArchiveSyncJob:
    """Cooperatively cancel an active acquisition at a safe partition boundary.

    Already-completed, terminal jobs are returned unchanged (idempotent). An
    active job transitions to ``CANCELLING``; the durable worker finalises it as
    ``CANCELLED`` after the next partition boundary, preserving every partition
    it already admitted.
    """
    cancelling = store.update_archive_job_atomic(
        job_id,
        updates={
            "status": "CANCELLING",
            "phase": "CANCELLING",
            "updated_at": datetime.now(timezone.utc),
        },
    )
    if cancelling is None:
        raise HTTPException(
            status_code=404, detail="Archive synchronization job not found"
        )
    store.cancel_heavy_job(job_id)
    return cancelling


@app.get(
    "/api/studio/archives/binance/eur/synchronize/jobs",
    response_model=list[ArchiveSyncJob],
)
def list_archive_sync_jobs(
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> list[ArchiveSyncJob]:
    return store.list_archive_jobs()


@app.get(
    "/api/studio/archives/binance/eur/synchronize/jobs/{job_id}",
    response_model=ArchiveSyncJob,
)
def get_archive_sync_job(
    job_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> ArchiveSyncJob:
    job = store.get_archive_job(job_id)
    if job is None:
        raise HTTPException(
            status_code=404, detail="Archive synchronization job not found"
        )
    return job


@app.post("/api/studio/datasets/binance/preview", response_model=BinanceDatasetPreview)
def preview_binance_dataset(
    body: BinanceDatasetRequest,
    repository: StudioDatasetRepository = Depends(studio_dataset_repository),
    catalogs: StudioCatalogRepository = Depends(studio_catalog_repository),
) -> BinanceDatasetPreview:
    """Resolve official source identities and sizes before archive download."""
    catalog_identity = None
    symbol_metadata = None
    symbol = body.symbol.upper()
    if body.catalog_id is not None:
        catalog, selection = _guard(
            catalogs.selection,
            body.catalog_id,
            symbol,
            body.start,
            body.end,
        )
        catalog_identity = catalog.catalog_id
        symbol_metadata = asdict(selection)
    preview = _guard(
        repository.preview,
        service.ArchiveRequest(symbol, body.interval, body.start, body.end),
        catalog_identity=catalog_identity,
        symbol_metadata=symbol_metadata,
    )
    return BinanceDatasetPreview.model_validate(asdict(preview))


@app.post(
    "/api/studio/datasets/binance/import",
    response_model=DatasetManifest,
    status_code=201,
)
def import_binance_dataset(
    body: ImportDatasetBody,
    repository: StudioDatasetRepository = Depends(studio_dataset_repository),
) -> DatasetManifest:
    """Download and admit only checksum-verified, continuous production history."""
    manifest = _guard(repository.acquire, body.preview_id)
    manifest.pop("manifest_path", None)
    return DatasetManifest.model_validate(manifest)


@app.get("/api/studio/datasets/{dataset_id}", response_model=DatasetManifest)
def get_studio_dataset(
    dataset_id: str,
    repository: StudioDatasetRepository = Depends(studio_dataset_repository),
) -> DatasetManifest:
    return DatasetManifest.model_validate(_guard(repository.manifest, dataset_id))


@app.get("/api/studio/datasets", response_model=DatasetBrowserResponse)
def list_studio_datasets(
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> DatasetBrowserResponse:
    return DatasetBrowserResponse.model_validate(
        _guard(DatasetAnalysisService(repository.root).datasets)
    )


@app.get(
    "/api/studio/production-archive/inventory",
    response_model=ProductionArchiveInventoryResponse,
)
def get_production_archive_inventory(
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> ProductionArchiveInventoryResponse:
    """Return metadata-only archive readiness without scanning partition data."""
    try:
        return ProductionArchiveInventoryResponse.model_validate(
            production_archive_inventory(repository.root)
        )
    except ArchiveInventoryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/studio/production-archive/repair")
def execute_production_archive_repair(
    body: ProductionArchiveRepairRequest,
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ArchiveSyncJob:
    """Execute explicitly selected symbols from the current inventory plan."""
    try:
        current = production_archive_inventory(repository.root)
    except ArchiveInventoryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if current["inventory_identity"] != body.inventory_identity:
        raise HTTPException(status_code=409, detail="repair plan is stale")
    requested = body.symbol.upper()
    rows = {item["symbol"]: item for item in current["datasets"]}
    row = rows.get(requested)
    if row is None:
        raise HTTPException(
            status_code=422, detail=f"unknown archive symbol: {requested}"
        )
    executable_operations = {
        "acquire_official_partition",
        "reverify_existing_partition",
    }
    if not any(
        item.get("operation") in executable_operations for item in row["repair_plan"]
    ):
        raise HTTPException(
            status_code=409,
            detail=f"no executable repair is currently planned for {requested}",
        )
    # Dispatch through the existing durable, bounded archive-sync job boundary.
    # The worker refreshes official source metadata and atomically publishes
    # verified results while preserving reusable admitted partitions.
    return create_archive_sync_job(symbol=requested, repository=repository, store=store)


@app.post(
    "/api/studio/gridlab/datasets/selection",
    response_model=GridLabDatasetSelectionResponse,
)
def select_gridlab_dataset(
    body: GridLabDatasetSelectionRequest,
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
    catalogs: StudioCatalogRepository = Depends(studio_catalog_repository),
    dataset_repository: StudioDatasetRepository = Depends(studio_dataset_repository),
) -> GridLabDatasetSelectionResponse:
    panel = _guard(repository.get)
    browser = _guard(DatasetAnalysisService(repository.root).datasets)
    symbol = body.symbol.upper()
    if body.catalog_id is not None:
        _guard(catalogs.selection, body.catalog_id, symbol, body.start, body.end)
    return _guard(
        resolve_gridlab_dataset_selection,
        browser,
        panel,
        symbol,
        body.start,
        body.end,
        strict_replay=body.strict_replay,
        dataset_identity=body.dataset_identity,
        range_identity=body.range_identity,
    )


@app.post(
    "/api/studio/datasets/{dataset_id}/analysis", response_model=DatasetAnalysisResponse
)
def analyze_studio_dataset(
    dataset_id: str,
    body: DatasetAnalysisRequest,
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> DatasetAnalysisResponse:
    result = _guard(
        DatasetAnalysisService(repository.root).analyze,
        dataset_id,
        body.start,
        body.end,
        body.profile,
        body.max_points,
        body.range_identity,
    )
    return DatasetAnalysisResponse.model_validate(result)


@app.post("/api/studio/backtests", response_model=StudioBacktestRun, status_code=201)
def create_studio_backtest(
    body: RunBacktestBody,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> StudioBacktestRun:
    """Execute and durably record the typed Studio's migrated Research slice."""
    request = ExperimentsJobRequest(run_kind="synthetic", synthetic=body)
    resolved = _resolve_experiments_request(request)
    run = _make_studio_backtest_run(
        resolved,
        run_id=str(uuid4()),
        created_at=datetime.now(timezone.utc),
    )
    store.save(run)
    return run


def _research_store_path() -> Path:
    configured = os.environ.get("GRIDLAB_STUDIO_DATABASE")
    return (
        Path(configured)
        if configured
        else Path(__file__).resolve().parent.parent / ".studio" / "studio.sqlite3"
    )


def _range_days(start: datetime, end: datetime) -> float:
    return max(
        (_coerce_datetime(end) - _coerce_datetime(start)).total_seconds() / 86_400,
        0.0,
    )


def _expected_candles(start: datetime, end: datetime) -> int:
    return max(
        int((_coerce_datetime(end) - _coerce_datetime(start)).total_seconds() // 60),
        0,
    )


def _coerce_datetime(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


def _resolve_experiments_request(
    request: ExperimentsJobRequest,
    *,
    dataset_repository: StudioDatasetRepository | None = None,
    panel_repository: StudioProductionPanelRepository | None = None,
) -> ResolvedExperimentsExecution:
    if request.run_kind == "synthetic":
        body = cast(RunBacktestBody, request.synthetic)
        specification = body.spec.to_spec()
        interval_minutes = int(specification.get("data", {}).get("interval_minutes", 1))
        expected_candles = int(specification.get("data", {}).get("n", 0))
        return ResolvedExperimentsExecution(
            run_kind="synthetic",
            specification=specification,
            options=body.options.model_dump(exclude_none=True),
            dataset_identity=synthetic_dataset_identity(body, specification),
            expected_candles=expected_candles,
            requested_range_days=(expected_candles * interval_minutes) / 1440,
        )
    if request.run_kind == "manifested":
        if dataset_repository is None:
            dataset_repository = studio_dataset_repository()
        body = cast(Any, request.manifested)
        specification = body.spec.to_spec()
        specification["data"] = {
            "kind": "manifested_parquet",
            "dataset_id": body.dataset_id,
        }
        manifest_path = _guard(dataset_repository.manifest_path, body.dataset_id)
        manifest = cast(
            dict[str, Any], _guard(dataset_repository.manifest, body.dataset_id)
        )
        return ResolvedExperimentsExecution(
            run_kind="manifested",
            specification=specification,
            options=body.options.model_dump(exclude_none=True),
            dataset_identity=manifested_dataset_identity(body, manifest),
            expected_candles=int(manifest["normalization"]["rows"]),
            requested_range_days=_range_days(
                cast(datetime, manifest["requested_range"]["start_inclusive"]),
                cast(datetime, manifest["requested_range"]["end_exclusive"]),
            ),
            manifest_path=manifest_path,
            manifest=manifest,
        )
    if panel_repository is None:
        panel_repository = studio_production_panel_repository()
    body = cast(Any, request.production_archive)
    specification = body.spec.to_spec()
    specification["data"] = {
        "kind": "manifested_parquet",
        "dataset_id": body.dataset_id,
        "start": body.start.isoformat(),
        "end": body.end.isoformat(),
    }
    snapshot = cast(
        dict[str, Any],
        _guard(panel_repository.create_snapshot, body.dataset_id, body.start, body.end),
    )
    return ResolvedExperimentsExecution(
        run_kind="production_archive",
        specification=specification,
        options=body.options.model_dump(exclude_none=True),
        dataset_identity=production_dataset_identity(body, snapshot),
        expected_candles=int(snapshot["candle_count"]),
        requested_range_days=_range_days(body.start, body.end),
        manifest_path=Path(snapshot["manifest_path"]),
        snapshot=snapshot,
    )


def _make_studio_backtest_run(
    resolved: ResolvedExperimentsExecution,
    *,
    run_id: str | None = None,
    created_at: datetime | None = None,
) -> StudioBacktestRun:
    created_at = created_at or datetime.now(timezone.utc)
    if resolved.run_kind == "synthetic":
        result = _guard(
            service.run_backtest,
            resolved.specification,
            with_report=False,
            include_trades=bool(resolved.options.get("include_trades", True)),
        )
        metrics = result["metrics"]
        return StudioBacktestRun(
            id=run_id or str(uuid4()),
            status="completed",
            created_at=created_at,
            specification=resolved.specification,
            primary_result=StudioPrimaryResult(
                net_return=metrics["total_return"],
                final_equity=result["final_equity"],
                max_drawdown=metrics["max_drawdown"],
                completed_trades=result["n_closed_trades"],
                fees_paid=result["fees_paid"],
                verdict=result["verdict"]["label"],
            ),
            result=result,
        )
    if resolved.run_kind == "manifested":
        manifest_path = cast(Path, resolved.manifest_path)
        manifest = cast(dict[str, Any], resolved.manifest)
        result = _guard(
            service.run_manifested_backtest,
            resolved.specification,
            manifest_path,
            include_trades=bool(resolved.options.get("include_trades", True)),
        )
        fingerprinted = _guard(
            service.fingerprint_manifested_backtest,
            resolved.specification,
            manifest_path,
            result,
        )
        metrics = result["metrics"]
        requested = manifest["requested_range"]
        normalization = manifest["normalization"]
        coverage = manifest["coverage"]
        return StudioBacktestRun(
            id=run_id or str(uuid4()),
            status="completed",
            created_at=created_at,
            specification=resolved.specification,
            primary_result=StudioPrimaryResult(
                net_return=metrics["total_return"],
                final_equity=result["final_equity"],
                max_drawdown=metrics["max_drawdown"],
                completed_trades=result["n_closed_trades"],
                fees_paid=result["fees_paid"],
                verdict=result["verdict"]["label"],
            ),
            result=result,
            provenance=ProductionDatasetProvenance(
                dataset_id=manifest["dataset_id"],
                manifest_identity=manifest["manifest_sha256"],
                source_provider=manifest["source_provider"],
                history_environment="production",
                testnet_history_used=False,
                symbol=manifest["symbol"],
                interval=manifest["interval"],
                requested_start=requested["start_inclusive"],
                requested_end=requested["end_exclusive"],
                retrieved_at=manifest["retrieved_at"],
                source_urls=[source["url"] for source in manifest["sources"]],
                normalized_sha256=normalization["sha256"],
                candle_sequence_sha256=normalization["candle_sequence_sha256"],
                backtest_fingerprint=fingerprinted["backtest_fingerprint"],
                candle_count=normalization["rows"],
                coverage={
                    "first_verified_open_time": coverage["first_open_time"],
                    "last_verified_open_time": coverage["last_open_time"],
                },
                partition_identities=[],
                catalog_identity=manifest.get("catalog_identity"),
                quote_asset=(manifest.get("symbol_metadata") or {}).get("quote_asset"),
            ),
        )
    snapshot = cast(dict[str, Any], resolved.snapshot)
    manifest_path = cast(Path, resolved.manifest_path)
    result = _guard(
        service.run_archive_snapshot_backtest,
        resolved.specification,
        manifest_path,
        include_trades=bool(resolved.options.get("include_trades", True)),
    )
    fingerprinted = _guard(
        service.fingerprint_archive_snapshot_backtest,
        resolved.specification,
        manifest_path,
        result,
    )
    metrics = result["metrics"]
    requested = snapshot["requested_range"]
    coverage = snapshot["coverage"]
    return StudioBacktestRun(
        id=run_id or str(uuid4()),
        status="completed",
        created_at=created_at,
        specification=resolved.specification,
        primary_result=StudioPrimaryResult(
            net_return=metrics["total_return"],
            final_equity=result["final_equity"],
            max_drawdown=metrics["max_drawdown"],
            completed_trades=result["n_closed_trades"],
            fees_paid=result["fees_paid"],
            verdict=result["verdict"]["label"],
        ),
        result=result,
        provenance=ProductionDatasetProvenance(
            dataset_id=snapshot["dataset_id"],
            manifest_identity=snapshot["manifest_sha256"],
            source_provider=snapshot["source_provider"],
            history_environment="production",
            testnet_history_used=False,
            symbol=snapshot["symbol"],
            interval=snapshot["interval"],
            requested_start=requested["start_inclusive"],
            requested_end=requested["end_exclusive"],
            retrieved_at=snapshot["retrieved_at"],
            source_urls=[
                url
                for partition in snapshot["partitions"]
                for url in partition["source_urls"]
            ],
            normalized_sha256=snapshot["normalized_sha256"],
            candle_sequence_sha256=snapshot["candle_sequence_sha256"],
            backtest_fingerprint=fingerprinted["backtest_fingerprint"],
            candle_count=snapshot["candle_count"],
            coverage=coverage,
            partition_identities=snapshot["partition_identities"],
            quote_asset=snapshot["quote_asset"],
        ),
    )


def _apply_experiments_job_updates(
    current: ExperimentsJob, **updates: object
) -> ExperimentsJob:
    now = datetime.now(timezone.utc)
    started_at = cast(datetime | None, updates.get("started_at", current.started_at))
    next_status = cast(str, updates.get("status", current.status))
    if next_status == "RUNNING" and started_at is None:
        started_at = now
    completed_at = cast(
        datetime | None, updates.get("completed_at", current.completed_at)
    )
    if next_status in {"COMPLETED", "CANCELLED", "FAILED"} and completed_at is None:
        completed_at = now
    reference_end = completed_at or now
    elapsed_seconds = (
        max(int((reference_end - started_at).total_seconds()), 0)
        if started_at is not None
        else 0
    )
    return current.model_copy(
        update={
            "updated_at": now,
            "started_at": started_at,
            "completed_at": completed_at,
            "elapsed_seconds": elapsed_seconds,
            "progress": max(
                current.progress, cast(int, updates.get("progress", current.progress))
            ),
            **updates,
        }
    )


def _materialize_experiments_job(job: ExperimentsJob) -> ExperimentsJob:
    if job.started_at is None or job.status in {"COMPLETED", "CANCELLED", "FAILED"}:
        return job
    return job.model_copy(
        update={
            "elapsed_seconds": max(
                int((datetime.now(timezone.utc) - job.started_at).total_seconds()), 0
            )
        }
    )


def _apply_panel_robustness_job_updates(
    current: PanelRobustnessJob, **updates: object
) -> PanelRobustnessJob:
    now = datetime.now(timezone.utc)
    started_at = cast(datetime | None, updates.get("started_at", current.started_at))
    next_status = cast(str, updates.get("status", current.status))
    if next_status == "RUNNING" and started_at is None:
        started_at = now
    completed_at = cast(
        datetime | None, updates.get("completed_at", current.completed_at)
    )
    if next_status in {"COMPLETED", "CANCELLED", "FAILED"} and completed_at is None:
        completed_at = now
    reference_end = completed_at or now
    elapsed_seconds = (
        max(int((reference_end - started_at).total_seconds()), 0)
        if started_at is not None
        else 0
    )
    return current.model_copy(
        update={
            "updated_at": now,
            "started_at": started_at,
            "completed_at": completed_at,
            "elapsed_seconds": elapsed_seconds,
            "progress": max(
                current.progress, cast(int, updates.get("progress", current.progress))
            ),
            **updates,
        }
    )


def _materialize_panel_robustness_job(
    job: PanelRobustnessJob,
) -> PanelRobustnessJob:
    if job.started_at is None or job.status in {"COMPLETED", "CANCELLED", "FAILED"}:
        return job
    return job.model_copy(
        update={
            "elapsed_seconds": max(
                int((datetime.now(timezone.utc) - job.started_at).total_seconds()), 0
            )
        }
    )


def _active_panel_job_is_cancelled(
    database: Path, job_id: str, *, lease_token: str, attempt_count: int
) -> bool:
    with SqliteStudioRunStore(database) as store:
        return not store.panel_robustness_worker_is_current(
            job_id, lease_token=lease_token, attempt_count=attempt_count
        )


def _update_panel_robustness_progress(
    database: Path,
    job_id: str,
    *,
    lease_token: str,
    attempt_count: int,
    phase: str,
    checkpoint: str,
    progress: int,
) -> None:
    """Checkpoint callback invoked by the panel-robustness producer between sub-runs.

    This is the only point at which a "CANCELLED" status raises
    `EvidenceCancelled` and actually stops the job. It is called between
    per-symbol/per-regime/per-stress-setting sub-runs, never mid-sub-run, so
    cancellation always finishes the in-flight sub-run before taking effect.
    """
    with SqliteStudioRunStore(database) as store:
        current = store.get_panel_robustness_job(job_id)
        if current is None or not store.panel_robustness_worker_is_current(
            job_id, lease_token=lease_token, attempt_count=attempt_count
        ):
            raise EvidenceCancelled(f"cancelled during {checkpoint}")
        updated = _apply_panel_robustness_job_updates(
            current,
            status="RUNNING",
            phase=phase,
            progress=progress,
            checkpoint=checkpoint,
            worker_history=[
                *current.worker_history,
                {
                    "attempt": attempt_count,
                    "phase": phase,
                    "checkpoint": checkpoint,
                },
            ],
        )
        if not store.save_panel_robustness_job_if_owned(
            updated, lease_token=lease_token
        ):
            raise EvidenceCancelled(f"worker lease expired during {checkpoint}")


def _execute_panel_robustness_job(
    job_id: str,
    request: PanelRobustnessJobRequest,
    database: Path | None = None,
    *,
    lease_token: str,
) -> None:
    """Run the Ticket 17 panel-robustness job outside the request lifecycle.

    Cancellation semantics: `should_cancel` (see `_active_panel_job_is_cancelled`
    and `_update_panel_robustness_progress` above) is polled between the
    producer's own internal sub-runs (per panel symbol / regime cell / stress
    setting), not inside any single sub-run. A cancel request takes effect at
    the next such checkpoint, not instantly -- the sub-run in progress when
    cancellation is requested always completes first.
    """
    database = database or _research_store_path()
    attempt: PanelRobustnessJob | None = None
    try:
        with SqliteStudioRunStore(database) as store:
            attempt = store.begin_panel_robustness_attempt(
                job_id, lease_token=lease_token
            )
            if attempt is None:
                return
        expected_identity = attempt.identity
        attempt_count = attempt.attempt_count
        repository = studio_production_panel_repository()
        archive = repository.get(refresh=False)
        resolved = resolve_panel_robustness_request(
            request,
            cast(dict[str, Any], archive),
            candidate_calendar=request.candidate_binding is not None,
        )
        resolved_identity = panel_robustness_identity_for(
            resolved, request.candidate_binding
        )
        if expected_identity != resolved_identity:
            raise ValueError(
                "the archive-derived candidate calendar or source identities changed after admission"
            )
        readiness = resolved.resampling_contract.get("calendar_readiness")
        if (
            request.candidate_binding is not None
            and isinstance(readiness, dict)
            and readiness.get("status") != "ready"
        ):
            raise ValueError(
                str(readiness.get("reason") or "candidate panel calendar is blocked")
            )
        _update_panel_robustness_progress(
            database,
            job_id,
            lease_token=lease_token,
            attempt_count=attempt_count,
            phase="RESOLVING_PANEL",
            checkpoint="panel-window-resolved",
            progress=10,
        )
        base = build_panel_robustness_base(
            resolved,
            repository,
            progress=lambda stage, fraction: _update_panel_robustness_progress(
                database,
                job_id,
                lease_token=lease_token,
                attempt_count=attempt_count,
                phase="RESAMPLING" if stage.startswith("resolve:") else "REPLAYING",
                checkpoint=stage,
                progress=min(95, max(10, int(round(10 + 80 * fraction)))),
            ),
            should_cancel=lambda: _active_panel_job_is_cancelled(
                database,
                job_id,
                lease_token=lease_token,
                attempt_count=attempt_count,
            ),
        )
        if request.candidate_binding is not None:
            fold_selection = request.candidate_binding.fold_selection
            if fold_selection is None:
                raise ValueError(
                    "candidate-bound Ticket 17 request has no Ticket 113 fold-selection contract"
                )
            base["panel_space"] = fold_selection.parameter_space
            base["panel_candidate_configurations"] = (
                fold_selection.candidate_configurations
            )
            base["panel_fold_selection_contract"] = fold_selection.model_dump(
                mode="json"
            )
        base["qualification_track"] = request.qualification_track
        base["qualification_policy_id"] = request.qualification_policy_id
        artifact = service.run_panel_robustness_evidence(
            base,
            progress=lambda stage, fraction: _update_panel_robustness_progress(
                database,
                job_id,
                lease_token=lease_token,
                attempt_count=attempt_count,
                phase="REPLAYING",
                checkpoint=stage,
                progress=min(99, max(45, int(round(45 + 50 * fraction)))),
            ),
            should_cancel=lambda: _active_panel_job_is_cancelled(
                database,
                job_id,
                lease_token=lease_token,
                attempt_count=attempt_count,
            ),
        )
        with SqliteStudioRunStore(database) as store:
            current = store.get_panel_robustness_job(job_id)
            if (
                current is None
                or current.status != "RUNNING"
                or current.attempt_count != attempt_count
            ):
                return
            completed = _apply_panel_robustness_job_updates(
                current,
                status="COMPLETED",
                phase="SEALED",
                progress=100,
                checkpoint="sealed-result",
                result=artifact,
                error=None,
                worker_history=[
                    *current.worker_history,
                    {
                        "attempt": attempt_count,
                        "phase": "SEALED",
                        "checkpoint": "sealed-result",
                    },
                ],
            )
            store.save_panel_robustness_job_if_owned(completed, lease_token=lease_token)
    except EvidenceCancelled:
        with SqliteStudioRunStore(database) as store:
            current = store.get_panel_robustness_job(job_id)
            if (
                current is not None
                and current.status == "RUNNING"
                and attempt is not None
                and current.attempt_count == attempt.attempt_count
            ):
                cancelled = _apply_panel_robustness_job_updates(
                    current,
                    status="CANCELLED",
                    phase="CANCELLED",
                    checkpoint="cancelled",
                    worker_history=[
                        *current.worker_history,
                        {
                            "attempt": attempt.attempt_count,
                            "phase": "CANCELLED",
                            "checkpoint": "cancelled",
                        },
                    ],
                )
                store.save_panel_robustness_job_if_owned(
                    cancelled, lease_token=lease_token
                )
    except Exception as exc:  # noqa: BLE001
        with SqliteStudioRunStore(database) as store:
            current = store.get_panel_robustness_job(job_id)
            if (
                current is not None
                and current.status == "RUNNING"
                and attempt is not None
                and current.attempt_count == attempt.attempt_count
            ):
                retryable = isinstance(exc, (OSError, TimeoutError, ConnectionError))
                exhausted = retryable and current.attempt_count >= current.max_attempts
                failure_text = f"{type(exc).__name__}: {exc}"
                status = "RESUMABLE" if retryable and not exhausted else "FAILED"
                checkpoint = (
                    "retry-exhausted"
                    if exhausted
                    else "retryable-failure"
                    if retryable
                    else "deterministic-failure"
                )
                visible_error = (
                    f"panel robustness retry budget exhausted "
                    f"({current.attempt_count}/{current.max_attempts}); "
                    f"last failure: {failure_text}"
                    if exhausted
                    else failure_text
                )
                failed = _apply_panel_robustness_job_updates(
                    current,
                    status=status,
                    phase="FAILED",
                    checkpoint=checkpoint,
                    error=visible_error,
                    worker_history=[
                        *current.worker_history,
                        {
                            "attempt": current.attempt_count,
                            "phase": "FAILED",
                            "checkpoint": checkpoint,
                            "retryable": retryable,
                            "error": failure_text,
                        },
                    ],
                )
                store.save_panel_robustness_job_if_owned(
                    failed, lease_token=lease_token
                )


def _resolve_benchmark_request_data(
    request: ResearchBenchmarkRequest, database: Path
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Resolve candles/configuration from the project-bound backend records."""
    with SqliteStudioRunStore(database) as store:
        project = store.get_project(request.project_id)
        if project is None:
            raise ValueError("benchmark project is unavailable")
        selection = store.get_data_selection(request.data_selection_id)
        if (
            selection is None
            or selection.project_id != project.id
            or selection.dataset_identity != request.dataset_identity
            or selection.range_identity != request.range_identity
        ):
            raise ValueError("immutable benchmark data binding is unavailable")
        configuration = store.get_configuration(request.configuration_identity)
        if configuration is None or configuration.project_id != project.id:
            raise ValueError("immutable benchmark configuration is unavailable")
    repository_root = getattr(
        studio_production_panel_repository(), "root", DEFAULT_ARCHIVE
    )
    _, candles = create_production_snapshot_with_candles(
        repository_root,
        selection.dataset_id,
        selection.requested_start,
        selection.requested_end,
        retrieved_at=datetime.now(timezone.utc),
    )
    records = [
        {
            "timestamp": candle.timestamp.isoformat(),
            "open": candle.open,
            "high": candle.high,
            "low": candle.low,
            "close": candle.close,
            "volume": candle.volume,
        }
        for candle in candles
    ]
    spec = dict(configuration.effective)
    spec["symbol"] = selection.symbol
    return records, spec


def _finalize_benchmark_cancellation(
    job: ResearchBenchmarkJob,
) -> ResearchBenchmarkJob:
    now = datetime.now(timezone.utc)
    return job.model_copy(
        update={
            "status": "CANCELLED",
            "updated_at": now,
            "completed_at": now,
            "phase": "CANCELLED",
            "checkpoint": "cancelled",
            "worker_history": [
                *job.worker_history,
                {"phase": "CANCELLED", "checkpoint": "cancelled"},
            ],
        }
    )


def _execute_benchmark_job(
    job_id: str, request: ResearchBenchmarkRequest, database: Path | None = None
) -> None:
    """Execute one benchmark through the shared durable job store."""
    database = database or _research_store_path()
    try:
        with SqliteStudioRunStore(database) as store:
            current = store.get_benchmark_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            if current.status == "CANCELLING":
                store.save_benchmark_job(_finalize_benchmark_cancellation(current))
                return
            now = datetime.now(timezone.utc)
            current = current.model_copy(
                update={
                    "status": "RUNNING",
                    "started_at": current.started_at or now,
                    "updated_at": now,
                    "progress": 10,
                    "phase": "LOADING_DATA",
                    "checkpoint": "benchmark-data-verification-started",
                    "worker_history": [
                        *current.worker_history,
                        {
                            "phase": "LOADING_DATA",
                            "checkpoint": "benchmark-data-verification-started",
                        },
                    ],
                }
            )
            store.save_benchmark_job(current)
        records, base_spec = _resolve_benchmark_request_data(request, database)
        with SqliteStudioRunStore(database) as store:
            current = store.get_benchmark_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            if current.status == "CANCELLING":
                store.save_benchmark_job(_finalize_benchmark_cancellation(current))
                return
            phase = {"phase": "REPLAYING", "checkpoint": "benchmark-data-verified"}
            store.save_benchmark_job(
                current.model_copy(
                    update={
                        **phase,
                        "updated_at": datetime.now(timezone.utc),
                        "worker_history": [*current.worker_history, phase],
                    }
                )
            )
        metrics = benchmark_registry.run_benchmark(
            request, records=records, base_spec=base_spec
        )
        with SqliteStudioRunStore(database) as store:
            current = store.get_benchmark_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            if current.status == "CANCELLING":
                store.save_benchmark_job(_finalize_benchmark_cancellation(current))
                return
            artifact = benchmark_registry.completed_artifact(
                request,
                metrics,
                provenance={"job_id": job_id},
            )
            artifact = artifact.model_copy(
                update={"artifact_id": project_benchmark_artifact_id(request)}
            )
            store.save_benchmark_artifact(artifact)
            now = datetime.now(timezone.utc)
            store.save_benchmark_job(
                current.model_copy(
                    update={
                        "status": "COMPLETED",
                        "updated_at": now,
                        "completed_at": now,
                        "elapsed_seconds": max(
                            0, int((now - (current.started_at or now)).total_seconds())
                        ),
                        "progress": 100,
                        "phase": "SEALED",
                        "checkpoint": "benchmark-artifact-sealed",
                        "error": None,
                        "artifact": artifact,
                        "worker_history": [
                            *current.worker_history,
                            {
                                "phase": "SEALED",
                                "checkpoint": "benchmark-artifact-sealed",
                            },
                        ],
                    }
                )
            )
    except Exception as exc:  # noqa: BLE001
        with SqliteStudioRunStore(database) as store:
            current = store.get_benchmark_job(job_id)
            if current is not None and current.status == "CANCELLING":
                store.save_benchmark_job(_finalize_benchmark_cancellation(current))
            elif current is not None and current.status != "CANCELLED":
                terminal = isinstance(exc, (ValueError, KeyError))
                store.save_benchmark_job(
                    current.model_copy(
                        update={
                            "status": "FAILED" if terminal else "RESUMABLE",
                            "updated_at": datetime.now(timezone.utc),
                            "phase": "FAILED",
                            "checkpoint": "benchmark-failure",
                            "error": f"{type(exc).__name__}: {exc}",
                            "worker_history": [
                                *current.worker_history,
                                {"phase": "FAILED", "checkpoint": "benchmark-failure"},
                            ],
                        }
                    )
                )


def _execute_experiments_job(
    job_id: str, request: ExperimentsJobRequest, database: Path | None = None
) -> None:
    """Run one Experiments job's phases outside the request lifecycle.

    Cancellation semantics: identical to `_execute_research_job` below --
    cancellation is only observed at phase boundaries (before/after each store
    update), not mid-computation. The synchronous backtest execution call is
    one call that cannot be interrupted once started; a cancel request during
    that call always lets it finish before the job actually stops.
    """
    database = database or _research_store_path()
    try:
        resolved = _resolve_experiments_request(request)
        budget = performance_budget(resolved)
        with SqliteStudioRunStore(database) as store:
            current = store.get_experiments_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            store.save_experiments_job(
                _apply_experiments_job_updates(
                    current,
                    status="RUNNING",
                    phase="ADMITTING",
                    progress=10,
                    checkpoint="validated-request",
                    performance_budget=budget,
                    worker_history=[
                        *current.worker_history,
                        {"phase": "ADMITTING", "checkpoint": "validated-request"},
                    ],
                )
            )
            current = store.get_experiments_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            next_phase = (
                "SNAPSHOTTING"
                if resolved.run_kind == "production_archive"
                else "REPLAYING"
            )
            store.save_experiments_job(
                _apply_experiments_job_updates(
                    current,
                    status="RUNNING",
                    phase=next_phase,
                    progress=35 if next_phase == "SNAPSHOTTING" else 70,
                    checkpoint="snapshot-bound"
                    if next_phase == "SNAPSHOTTING"
                    else "canonical-replay",
                    worker_history=[
                        *current.worker_history,
                        {
                            "phase": next_phase,
                            "checkpoint": "snapshot-bound"
                            if next_phase == "SNAPSHOTTING"
                            else "canonical-replay",
                        },
                    ],
                )
            )
            current = store.get_experiments_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            if resolved.run_kind == "production_archive":
                store.save_experiments_job(
                    _apply_experiments_job_updates(
                        current,
                        status="RUNNING",
                        phase="REPLAYING",
                        progress=70,
                        checkpoint="canonical-replay",
                        worker_history=[
                            *current.worker_history,
                            {"phase": "REPLAYING", "checkpoint": "canonical-replay"},
                        ],
                    )
                )
                current = store.get_experiments_job(job_id)
                if current is None or current.status == "CANCELLED":
                    return
            run = _make_studio_backtest_run(resolved)
            with SqliteStudioRunStore(database) as store:
                current = store.get_experiments_job(job_id)
                if current is None or current.status == "CANCELLED":
                    return
                store.save(run)
                store.save_experiments_job(
                    _apply_experiments_job_updates(
                        current,
                        status="COMPLETED",
                        phase="SEALED",
                        progress=100,
                        checkpoint="sealed-result",
                        result=run,
                        worker_history=[
                            *current.worker_history,
                            {"phase": "SEALED", "checkpoint": "sealed-result"},
                        ],
                    )
                )
    except Exception as exc:  # noqa: BLE001
        with SqliteStudioRunStore(database) as store:
            current = store.get_experiments_job(job_id)
            if current is not None:
                store.save_experiments_job(
                    _apply_experiments_job_updates(
                        current,
                        status="RESUMABLE",
                        phase="FAILED",
                        checkpoint="failure",
                        error=f"{type(exc).__name__}: {exc}",
                        worker_history=[
                            *current.worker_history,
                            {"phase": "FAILED", "checkpoint": "failure"},
                        ],
                    )
                )


def _execute_research_job(
    job_id: str, request: ResearchJobRequest, database: Path | None = None
) -> None:
    """Run outside the request/browser lifecycle and checkpoint each phase.

    Cancellation semantics: ``status == "CANCELLED"`` is only checked between
    phases (before/after each store update below). It cannot interrupt an
    in-flight synchronous engine call -- once a phase's computation has
    started, it always runs to completion before the next cancellation check
    is reached. This is bounded by the existing candle/day replay budgets, so
    worst-case wasted work is limited, but cancellation should not be presented
    to an operator as instantaneous.
    """
    database = database or _research_store_path()
    try:
        with SqliteStudioRunStore(database) as store:
            current = store.get_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            store.save_job(
                current.model_copy(
                    update={
                        "status": "RUNNING",
                        "phase": "ADMITTING",
                        "progress": 10,
                        "updated_at": datetime.now(timezone.utc),
                        "checkpoint": "admission",
                        "worker_history": [
                            *current.worker_history,
                            {"phase": "ADMITTING", "checkpoint": "admission"},
                        ],
                    }
                )
            )
            raw = service.run_backtest(
                request.spec.to_spec(), with_report=False, include_trades=True
            )
            current = store.get_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            store.save_job(
                current.model_copy(
                    update={
                        "status": "RUNNING",
                        "phase": "REPLAYING",
                        "progress": 70,
                        "updated_at": datetime.now(timezone.utc),
                        "checkpoint": "canonical-replay",
                        "worker_history": [
                            *current.worker_history,
                            {"phase": "REPLAYING", "checkpoint": "canonical-replay"},
                        ],
                    }
                )
            )
            result = build_result(request, raw)
            current = store.get_job(job_id)
            if current is None or current.status == "CANCELLED":
                return
            store.save_job(
                current.model_copy(
                    update={
                        "status": "COMPLETED",
                        "phase": "SEALED",
                        "progress": 100,
                        "updated_at": datetime.now(timezone.utc),
                        "checkpoint": "sealed-result",
                        "worker_history": [
                            *current.worker_history,
                            {"phase": "SEALED", "checkpoint": "sealed-result"},
                        ],
                        "result": result,
                    }
                )
            )
    except Exception as exc:  # noqa: BLE001
        with SqliteStudioRunStore(database) as store:
            current = store.get_job(job_id)
            if current is not None:
                store.save_job(
                    current.model_copy(
                        update={
                            "status": "RESUMABLE",
                            "phase": "FAILED",
                            "updated_at": datetime.now(timezone.utc),
                            "error": f"{type(exc).__name__}: {exc}",
                            "checkpoint": "failure",
                            "worker_history": [
                                *current.worker_history,
                                {"phase": "FAILED", "checkpoint": "failure"},
                            ],
                        }
                    )
                )


@app.post(
    "/api/studio/research/projects",
    response_model=ResearchProject,
    status_code=201,
)
def create_research_project(
    body: ResearchProjectCreateRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchProject:
    """Create one durable research project; the backend owns its identity."""
    now = datetime.now(timezone.utc)
    project = new_project(body, project_id=str(uuid4()), now=now)
    store.save_project(project)
    return project


@app.get("/api/studio/research/projects", response_model=list[ResearchProject])
def list_research_projects(
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> list[ResearchProject]:
    return store.list_projects()


@app.get(
    "/api/studio/research/projects/{project_id}",
    response_model=ResearchProject,
)
def get_research_project(
    project_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> ResearchProject:
    project = store.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Research project not found")
    return project


@app.patch(
    "/api/studio/research/projects/{project_id}",
    response_model=ResearchProject,
)
def update_research_project(
    project_id: str,
    body: ResearchProjectUpdateRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchProject:
    """Update revisioned project inputs with an atomic revision check.

    Concurrency is optimistic: a mismatched ``expected_revision`` is rejected
    with 409 rather than overwriting newer state, and an invalid lifecycle
    transition is rejected with 400. Workflow navigation uses the separate
    resume-step route so it cannot make a binding write stale.
    """
    with _PROJECT_MUTATION_LOCK:
        project = store.get_project(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="Research project not found")
        if body.references is not None and body.references.model_fields_set:
            reference_fields = body.references.model_fields_set
            if "data" in reference_fields:
                detail = (
                    "Project data references can only be changed through the "
                    "verified data-selection binding endpoint."
                )
            elif "candidate" in reference_fields:
                detail = (
                    "Project candidate references can only be changed through the "
                    "verified candidate-decision endpoint."
                )
            else:
                field = sorted(reference_fields)[0]
                detail = (
                    f"Project {field} references can only be changed through "
                    "verified binding endpoints."
                )
            raise HTTPException(
                status_code=400,
                detail=detail,
            )
        if body.lifecycle_state in {"candidate_selected", "handed_off"}:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Candidate selection and handoff states require their verified "
                    "decision endpoints."
                ),
            )
        try:
            updated = apply_project_update(
                project, body, now=datetime.now(timezone.utc)
            )
            updated = store.update_project_atomic(
                updated,
                expected_revision=body.expected_revision,
                preserve_resume_step=body.resume_step is None,
            )
        except StaleProjectRevisionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ProjectRevisionConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return updated


@app.patch(
    "/api/studio/research/projects/{project_id}/resume-step",
    response_model=ResearchProject,
)
def update_research_project_resume_step(
    project_id: str,
    body: ResearchProjectResumeStepRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchProject:
    """Persist the last visited workflow destination outside project revision."""
    with _PROJECT_MUTATION_LOCK:
        project = store.update_project_resume_step(project_id, body.resume_step)
    if project is None:
        raise HTTPException(status_code=404, detail="Research project not found")
    return project


def _project_or_404(project_id: str, store: SqliteStudioRunStore) -> ResearchProject:
    project = store.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Research project not found")
    return project


def _research_project_or_404(
    project_id: str, store: SqliteStudioRunStore
) -> ResearchProject:
    project = store.get_project(project_id)
    if project is None:
        raise research_api_http_error("project_not_found")
    return project


def _bound_configuration_selection(
    project: ResearchProject, store: SqliteStudioRunStore
) -> ResearchDataSelection | None:
    if not project.references.data:
        return None
    selection = store.get_data_selection(project.references.data)
    if selection is None or selection.project_id != project.id:
        raise HTTPException(
            status_code=409,
            detail="The project's bound data selection is unavailable; rebind a verified range.",
        )
    return selection


@app.get(
    "/api/studio/research/projects/{project_id}/configuration/catalogue",
    response_model=ResearchConfigurationCatalogue,
)
def get_research_configuration_catalogue(
    project_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchConfigurationCatalogue:
    """Return the complete backend catalogue for the regime-aware strategy."""
    project = _project_or_404(project_id, store)
    return build_catalogue(_bound_configuration_selection(project, store))


@app.post(
    "/api/studio/research/projects/{project_id}/configuration/preview",
    response_model=ResearchConfigurationReview,
)
def preview_research_configuration(
    project_id: str,
    body: ResearchConfigurationPreviewRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchConfigurationReview:
    """Validate a draft and return backend-owned effective/derived values."""
    project = _project_or_404(project_id, store)
    return build_review(
        body,
        project_id=project.id,
        selection=_bound_configuration_selection(project, store),
    )


@app.get(
    "/api/studio/research/projects/{project_id}/configuration",
    response_model=ResearchConfigurationRecord,
)
def get_research_configuration(
    project_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchConfigurationRecord:
    project = _project_or_404(project_id, store)
    if not project.references.configuration:
        raise HTTPException(
            status_code=404, detail="No configuration is bound to this project"
        )
    record = store.get_configuration(project.references.configuration)
    if record is None or record.project_id != project.id:
        raise HTTPException(
            status_code=409,
            detail="The project's configuration record is unavailable; create a new draft.",
        )
    return record


@app.get(
    "/api/studio/research/projects/{project_id}/configurations",
    response_model=list[ResearchConfigurationRecord],
)
def list_research_configurations(
    project_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> list[ResearchConfigurationRecord]:
    _project_or_404(project_id, store)
    return store.list_configurations(project_id)


@app.get(
    "/api/studio/research/configurations/{configuration_id}",
    response_model=ResearchConfigurationRecord,
)
def get_research_configuration_record(
    configuration_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchConfigurationRecord:
    """Retrieve an immutable configuration record by its identity."""
    record = store.get_configuration(configuration_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Research configuration not found")
    return record


@app.post(
    "/api/studio/research/projects/{project_id}/configuration",
    response_model=ResearchConfigurationSaveResponse,
    status_code=201,
)
def save_research_configuration(
    project_id: str,
    body: ResearchConfigurationSaveRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchConfigurationSaveResponse:
    """Create an immutable config record and bind it with optimistic revision."""
    with _PROJECT_MUTATION_LOCK:
        project = _project_or_404(project_id, store)
        if body.expected_revision != project.revision:
            raise HTTPException(
                status_code=409,
                detail=str(
                    StaleProjectRevisionError(body.expected_revision, project.revision)
                ),
            )
        selection = _bound_configuration_selection(project, store)
        review = build_review(body, project_id=project.id, selection=selection)
        if not review.valid:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "Invalid regime-aware configuration",
                    "errors": review.errors,
                },
            )
        record = build_record(project, review, now=datetime.now(timezone.utc))
        # Re-submitting an identical immutable config is safe and does not
        # manufacture a new history row. An actual edit always has a new ID.
        existing = store.get_configuration(record.configuration_id)
        if existing is not None:
            if existing.project_id != project.id:
                raise HTTPException(
                    status_code=409,
                    detail="Configuration identity is already owned by another project",
                )
            return ResearchConfigurationSaveResponse(
                project=project, configuration=existing
            )
        updated, stale = bind_configuration(
            project, record, now=datetime.now(timezone.utc)
        )
        record = record.model_copy(update={"staled_dependencies": stale})
        try:
            store.bind_configuration_atomic(
                record,
                updated,
                expected_revision=body.expected_revision,
            )
        except ProjectRevisionConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ResearchConfigurationSaveResponse(
        project=updated,
        configuration=record,
        staled_dependencies=sorted(stale),
    )


_BENCHMARK_DEFINITIONS = [
    ResearchBenchmarkDefinition(
        kind="buy_and_hold",
        label="Buy and hold",
        purpose="Contextual baseline: acquire base asset at the first admitted price and hold.",
        limitations=["Does not trade the grid or model grid inventory obligations."],
    ),
    ResearchBenchmarkDefinition(
        kind="fixed_grid",
        label="Fixed grid",
        purpose="Diagnostic comparison with one unchanged grid plan over the same range.",
        limitations=[
            "Not a regime-aware strategy and not searchable as a primary family."
        ],
    ),
    ResearchBenchmarkDefinition(
        kind="legacy_price_drift",
        label="Legacy price-drift grid",
        purpose="Historical comparator for the previously audited rolling-range drift experiment.",
        limitations=[
            "Execution is not regime-aware; imported evidence is unverified or historical until source identities are proven.",
            "Never eligible for candidate promotion or quantitative gates without proven inputs.",
        ],
    ),
]


def _project_benchmark_selection(
    project: ResearchProject, store: SqliteStudioRunStore
) -> ResearchBenchmarkSelection | None:
    reference = project.references.benchmark
    if not reference:
        return None
    selection = store.get_benchmark_selection(reference)
    if selection is None or selection.project_id != project.id:
        raise HTTPException(
            status_code=409, detail="Project benchmark selection is unavailable"
        )
    return selection


@app.get(
    "/api/studio/research/projects/{project_id}/benchmarks/catalogue",
    response_model=ResearchBenchmarkCatalogue,
)
def get_research_benchmark_catalogue(
    project_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchBenchmarkCatalogue:
    project = _project_or_404(project_id, store)
    selection = _project_benchmark_selection(project, store)
    artifact_ids = set(selection.artifact_ids) if selection else set()
    artifacts = [
        artifact
        for artifact in store.list_benchmark_artifacts(project.id)
        if (
            artifact.artifact_id in artifact_ids
            or artifact.identity.cache_key in artifact_ids
        )
    ]
    return ResearchBenchmarkCatalogue(
        project=project,
        definitions=_BENCHMARK_DEFINITIONS,
        selection=selection,
        artifacts=artifacts,
        # Historical imports are deliberately not active project evidence.
        # They remain retained in the durable registry for an explicit audit
        # surface, but an isolated project must never receive another symbol's
        # legacy result in its benchmark page.
        historical_artifacts=[],
    )


@app.post(
    "/api/studio/research/projects/{project_id}/benchmarks",
    response_model=ResearchBenchmarkBindResponse,
    status_code=202,
)
def bind_research_benchmarks(
    project_id: str,
    body: ResearchBenchmarkBindRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchBenchmarkBindResponse:
    """Select and durably materialize comparable project benchmarks."""
    with _PROJECT_MUTATION_LOCK:
        project = _project_or_404(project_id, store)
        if body.expected_revision != project.revision:
            raise HTTPException(status_code=409, detail="stale project revision")
        if len({request.kind for request in body.benchmarks}) != len(body.benchmarks):
            raise HTTPException(
                status_code=400, detail="each benchmark kind may be selected once"
            )
        if not project.references.data or not project.references.configuration:
            raise HTTPException(
                status_code=400,
                detail="bind data and save the regime-aware configuration before selecting benchmarks",
            )
        selection_record = store.get_data_selection(project.references.data)
        configuration_record = store.get_configuration(project.references.configuration)
        if selection_record is None or selection_record.project_id != project.id:
            raise HTTPException(
                status_code=409,
                detail="The bound data selection does not belong to this project",
            )
        if (
            configuration_record is None
            or configuration_record.project_id != project.id
        ):
            raise HTTPException(
                status_code=409, detail="project benchmark dependencies are unavailable"
            )
        effective = configuration_record.effective
        declared_allocation = effective.get("initial_cash")
        if (
            isinstance(declared_allocation, bool)
            or not isinstance(declared_allocation, (int, float))
            or declared_allocation <= 0
        ):
            raise HTTPException(
                status_code=409,
                detail="bound configuration has no valid declared quote allocation",
            )
        quote_allocation = float(declared_allocation)
        backend_requests = []
        for choice in body.benchmarks:
            parameters = _guard(
                benchmark_registry.normalize_parameters,
                choice.kind,
                choice.parameters,
            )
            backend_requests.append(
                ResearchBenchmarkRequest(
                    kind=choice.kind,
                    parameters=parameters,
                    data_selection_id=selection_record.selection_id,
                    dataset_identity=selection_record.dataset_identity,
                    range_identity=selection_record.range_identity,
                    configuration_identity=configuration_record.configuration_id,
                    allocation=ResearchBenchmarkAllocation(
                        quote=Decimal(str(quote_allocation)),
                        quote_asset=selection_record.quote_asset,
                    ),
                    starting_holdings=ResearchBenchmarkHoldings(
                        base=Decimal("0"),
                        quote=Decimal(str(quote_allocation)),
                        quote_asset=selection_record.quote_asset,
                        bootstrap=effective.get("bootstrap", {}),
                    ),
                    costs=ResearchBenchmarkCosts.model_validate(
                        effective.get("fees", {})
                    ),
                    execution=ResearchBenchmarkExecution.model_validate(
                        {
                            "fill": effective.get("fill", {}),
                            "slippage": effective.get("slippage", {}),
                        }
                    ),
                    venue=ResearchBenchmarkVenue.model_validate(
                        effective.get("exchange_rules", {})
                    ),
                    configuration_economic_identity=economic_configuration_identity(
                        effective
                    ),
                    engine_identity=benchmark_registry.ENGINE_IDENTITY,
                    build_identity=benchmark_registry.BUILD_IDENTITY,
                    schema_identity=benchmark_registry.SCHEMA_IDENTITY,
                    project_id=project.id,
                    project_revision=project.revision,
                )
            )
        selection = _project_benchmark_selection(project, store)
        if selection is not None and set(selection.artifact_ids) == {
            benchmark_identity(request).cache_key for request in backend_requests
        }:
            existing_jobs = [
                job
                for job in store.list_benchmark_jobs(project.id)
                if job.identity.cache_key in selection.artifact_ids
            ]
            existing_artifacts = [
                artifact
                for artifact in store.list_benchmark_artifacts(project.id)
                if (
                    artifact.artifact_id in selection.artifact_ids
                    or artifact.identity.cache_key in selection.artifact_ids
                )
            ]
            return ResearchBenchmarkBindResponse(
                project=project,
                selection=selection,
                jobs=existing_jobs,
                artifacts=existing_artifacts,
            )
        now = datetime.now(timezone.utc)
        bound_requests = backend_requests
        identities = [benchmark_identity(request) for request in bound_requests]
        jobs: list[ResearchBenchmarkJob] = []
        artifacts: list[ResearchBenchmarkArtifact] = []
        for request, identity in zip(bound_requests, identities):
            existing_artifact = store.latest_benchmark_artifact_by_cache_key(
                identity.cache_key, project_id=project.id
            )
            if (
                existing_artifact is not None
                and existing_artifact.status == "COMPLETED"
                and existing_artifact.eligible_for_comparison
                and existing_artifact.provenance.computed
                and existing_artifact.request is not None
                and existing_artifact.benchmark_kind == request.kind
                and existing_artifact.identity == identity
                and benchmark_identity(existing_artifact.request) == identity
                and not benchmark_registry._missing_required_metrics(
                    request.kind, existing_artifact.metrics
                )
                and not benchmark_registry._buy_and_hold_evidence_errors(
                    existing_artifact.request, existing_artifact.metrics
                )
            ):
                artifact = existing_artifact.model_copy(
                    update={
                        "cache_hit": True,
                        "cached_from_artifact_id": existing_artifact.artifact_id,
                    }
                )
                artifacts.append(artifact)
                jobs.append(
                    ResearchBenchmarkJob(
                        id=str(uuid4()),
                        status="COMPLETED",
                        created_at=now,
                        updated_at=now,
                        started_at=now,
                        completed_at=now,
                        progress=100,
                        phase="CACHED",
                        checkpoint="cached-artifact",
                        worker_history=[
                            {"phase": "CACHED", "checkpoint": "cached-artifact"}
                        ],
                        request=request,
                        identity=identity,
                        cache_hit=True,
                        cached_from_job_id=None,
                        artifact=artifact,
                    )
                )
                continue
            # Active jobs are owned by their project.  An equivalent active
            # job in another project is deliberately not attached here; this
            # policy creates a project-local durable job instead.
            active = store.latest_benchmark_job_by_cache_key(
                identity.cache_key, project.id
            )
            if (
                active is not None
                and active.status in _JOB_RESUME_ELIGIBLE_STATUSES["benchmarks"]
            ):
                jobs.append(active)
                continue
            jobs.append(
                ResearchBenchmarkJob(
                    id=str(uuid4()),
                    status="QUEUED",
                    created_at=now,
                    updated_at=now,
                    progress=0,
                    phase="QUEUED",
                    request=request,
                    identity=identity,
                )
            )
        selection_id = content_identity(
            "research-benchmark-selection/v1",
            {
                "project": project.id,
                "artifacts": [item.cache_key for item in identities],
            },
        )
        selection = ResearchBenchmarkSelection(
            selection_id=selection_id,
            project_id=project.id,
            project_revision=project.revision + 1,
            artifact_ids=[item.cache_key for item in identities],
            created_at=now,
        )
        updated = project.model_copy(
            update={
                "revision": project.revision + 1,
                "updated_at": now,
                "resume_step": "research",
                "references": project.references.model_copy(
                    update={"benchmark": selection_id}
                ),
            }
        )
        try:
            store.bind_benchmark_selection_atomic(
                selection,
                updated,
                artifacts,
                jobs,
                expected_revision=body.expected_revision,
            )
        except ProjectRevisionConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    for job in jobs:
        if job.status == "QUEUED":
            _dispatch_heavy_job("benchmarks", job.id, store.database)
    jobs = [store.attach_heavy_job_capacity(job, "benchmarks") for job in jobs]
    return ResearchBenchmarkBindResponse(
        project=updated, selection=selection, jobs=jobs, artifacts=artifacts
    )


@app.get(
    "/api/studio/research/projects/{project_id}/benchmarks",
    response_model=ResearchBenchmarkCatalogue,
)
def get_research_benchmarks(
    project_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchBenchmarkCatalogue:
    return get_research_benchmark_catalogue(project_id, store)


def _scoped_benchmark_job(
    job_id: str,
    store: SqliteStudioRunStore,
    project_id: str | None,
) -> ResearchBenchmarkJob:
    job = store.get_benchmark_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Research benchmark job not found")
    if project_id is not None:
        _project_or_404(project_id, store)
        if job.request.project_id != project_id:
            raise HTTPException(
                status_code=404, detail="Research benchmark job not found"
            )
    return job


@app.get(
    "/api/studio/research/benchmarks/jobs", response_model=list[ResearchBenchmarkJob]
)
def list_research_benchmark_jobs(
    store: SqliteStudioRunStore = Depends(studio_run_store),
    project_id: str | None = None,
) -> list[ResearchBenchmarkJob]:
    if project_id is None:
        # Compatibility for Classic Studio callers. Research Studio V2 always
        # supplies a project scope and receives only its own jobs.
        return store.list_benchmark_jobs()
    _project_or_404(project_id, store)
    return store.list_benchmark_jobs(project_id)


@app.get(
    "/api/studio/research/benchmarks/jobs/{job_id}", response_model=ResearchBenchmarkJob
)
def get_research_benchmark_job(
    job_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    project_id: str | None = None,
) -> ResearchBenchmarkJob:
    return _scoped_benchmark_job(job_id, store, project_id)


@app.post(
    "/api/studio/research/benchmarks/jobs/{job_id}/cancel",
    response_model=ResearchBenchmarkJob,
)
def cancel_research_benchmark_job(
    job_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    project_id: str | None = None,
) -> ResearchBenchmarkJob:
    job = _scoped_benchmark_job(job_id, store, project_id)
    if job.status in {"COMPLETED", "CANCELLED", "FAILED"}:
        return job
    running = job.status in {"RUNNING", "CANCELLING"}
    cancelled = job.model_copy(
        update={
            "status": "CANCELLING" if running else "CANCELLED",
            "phase": "CANCELLING" if running else "CANCELLED",
            "checkpoint": "cancellation-requested" if running else "cancelled",
            "updated_at": datetime.now(timezone.utc),
        }
    )
    store.save_benchmark_job(cancelled)
    if not running:
        store.cancel_heavy_job(job_id)
    return cancelled


@app.get("/api/studio/research/projects/{project_id}/benchmarks/compare")
def compare_research_benchmarks(
    project_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> dict[str, Any]:
    project = _project_or_404(project_id, store)
    catalogue = get_research_benchmark_catalogue(project_id, store)
    selection = catalogue.selection
    if selection is None:
        return compare_artifacts([], required_artifact_ids=[])
    jobs = [
        job
        for job in store.list_benchmark_jobs(project_id)
        if job.request.project_id == project_id
        and job.identity.cache_key in selection.artifact_ids
    ]
    comparison = compare_artifacts(
        catalogue.artifacts,
        required_artifact_ids=selection.artifact_ids,
        jobs=jobs,
    )
    if project.references.data and project.references.configuration:
        data_selection = store.get_data_selection(project.references.data)
        configuration = store.get_configuration(project.references.configuration)
        if (
            data_selection is not None
            and data_selection.project_id == project.id
            and configuration is not None
            and configuration.project_id == project.id
        ):
            try:
                expected = project_benchmark_expectations(
                    configuration.effective, data_selection
                )
                admission_errors = (
                    benchmark_registry.benchmark_selection_admission_errors(
                        selection,
                        artifacts=store.list_benchmark_artifacts(project.id),
                        jobs=store.list_benchmark_jobs(project.id),
                        expected=expected,
                    )
                )
            except ValueError as exc:
                admission_errors = [f"benchmark selection cannot be compared: {exc}"]
            if admission_errors:
                comparison["comparable"] = False
                comparison["mismatches"].setdefault("admission", []).extend(
                    admission_errors
                )
    return comparison


def _project_search_dependencies(
    project_id: str, store: SqliteStudioRunStore
) -> tuple[
    ResearchProject,
    ResearchDataSelection | None,
    ResearchConfigurationRecord | None,
    ResearchBenchmarkSelection | None,
]:
    project = _project_or_404(project_id, store)
    selection = _bound_configuration_selection(project, store)
    configuration = None
    if project.references.configuration:
        configuration = store.get_configuration(project.references.configuration)
        if configuration is None or configuration.project_id != project.id:
            raise HTTPException(
                status_code=409,
                detail="The project's configuration record is unavailable",
            )
    benchmark = _project_benchmark_selection(project, store)
    return project, selection, configuration, benchmark


@app.post(
    "/api/studio/research/projects/{project_id}/search/preview",
    response_model=ResearchSearchPreview,
    responses=research_api_error_responses(400, 404, 409, 422, 503),
)
def preview_research_search(
    project_id: str,
    body: ResearchSearchRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchSearchPreview:
    """Build a deterministic, bounded execution plan without starting work."""
    try:
        return research_search_service.preview(project_id, body, store)
    except ProjectRevisionConflictError as exc:
        raise _research_api_error("stale_project_revision", exc) from exc
    except KeyError as exc:
        raise _research_api_error("project_not_found", exc) from exc
    except ResearchSearchTransientServiceError as exc:
        raise _research_api_error("research_temporarily_unavailable", exc) from exc
    except ValueError as exc:
        raise _research_api_error("invalid_search_plan", exc) from exc


def _search_trial_request(
    project: ResearchProject,
    selection: ResearchDataSelection,
    configuration: ResearchConfigurationRecord,
    trial: Any,
) -> GridLabRunRequest:
    values = dict(configuration.requested)
    for path, value in trial.parameters.items():
        # Dotted paths are accepted by the same configuration request seam as
        # the browser configurator; build_review performs canonical validation.
        values[path] = value
    review = build_review(
        ResearchConfigurationPreviewRequest(values=values),
        project_id=project.id,
        selection=selection,
    )
    if (
        not review.valid
        or review.configuration_identity != trial.configuration_identity
    ):
        raise ValueError(
            "generated trial no longer matches its reviewed configuration identity"
        )
    spec = GridLabRunSubmissionSpec.model_validate(review.effective)
    return GridLabRunRequest(
        dataset_identity=selection.dataset_identity,
        range_identity=selection.range_identity,
        start=selection.requested_start,
        end=selection.requested_end,
        strict_replay=True,
        spec=spec,
    )


def _legacy_execute_research_search_job(
    job_id: str,
    database: Path | None = None,
    repository_root: Path | None = None,
) -> None:
    """Resume a project-scoped deterministic search, checkpointing each trial."""
    database = database or _research_store_path()
    repository_root = repository_root or getattr(
        studio_production_panel_repository(), "root", DEFAULT_ARCHIVE
    )
    try:
        with SqliteStudioRunStore(database) as store:
            existing = store.get_research_search_job_status(job_id)
            if existing is not None and existing.result_storage != "artifacts":
                store.migrate_research_result_payloads(job_id, fail_fast=True)
            job = store.get_research_search_job_status(job_id)
            if job is None or job.status == "CANCELLED":
                return
            project = store.get_project(job.project_id)
            if project is None:
                raise ValueError("research project no longer exists")
            selection = _bound_configuration_selection(project, store)
            configuration = store.get_configuration(
                project.references.configuration or ""
            )
            if selection is None or configuration is None:
                raise ValueError("project search dependencies are no longer available")
            current = job.model_copy(
                update={
                    "status": "RUNNING",
                    "started_at": job.started_at or datetime.now(timezone.utc),
                    "updated_at": datetime.now(timezone.utc),
                    "phase": "ADMITTING",
                    "progress": max(job.progress, 5),
                    "checkpoint": "dependencies-verified",
                    "error": None,
                    "worker_history": [
                        *job.worker_history,
                        {"phase": "ADMITTING", "checkpoint": "dependencies-verified"},
                    ],
                }
            )
            store.save_research_search_job(current, allow_legacy_embedded=False)
        # The stored plan is immutable. Rebuild only to verify that a changed
        # project/data/config cannot make an old family execute under new IDs.
        with SqliteStudioRunStore(database) as store:
            project = store.get_project(current.project_id)
            selection = (
                _bound_configuration_selection(project, store) if project else None
            )
            configuration = (
                store.get_configuration(project.references.configuration or "")
                if project and project.references.configuration
                else None
            )
            benchmark = (
                _project_benchmark_selection(project, store) if project else None
            )
        if project is None or selection is None or configuration is None:
            raise ValueError("project search dependencies are unavailable")
        verified_preview, verified_trials = build_search_plan(
            project, selection, configuration, benchmark, current.request
        )
        if (
            not verified_preview.valid
            or verified_preview.family_identity != current.identity.family
        ):
            raise ValueError(
                "search family identity is no longer compatible with the project"
            )
        repository = studio_production_panel_repository()
        browser = _guard(DatasetAnalysisService(repository.root).datasets)
        panel = _guard(repository.get)
        configuration_defaults = build_gridlab_studio_configuration()
        for index, planned in enumerate(verified_trials):
            with SqliteStudioRunStore(database) as store:
                status_job = store.get_research_search_job_status(job_id)
                if status_job is None:
                    return
                if status_job.status in {"CANCELLED", "CANCELLING"}:
                    store.finalize_cancelling_research_search_job(job_id)
                    return
                if index < len(current.trials) and current.trials[index].status in {
                    "COMPLETED",
                    "REJECTED",
                    "INVALID",
                    "DUPLICATE",
                }:
                    continue
                running = planned.model_copy(update={"status": "RUNNING"})
                trials = list(current.trials)
                if index < len(trials):
                    trials[index] = running
                else:
                    trials.append(running)
                current = current.model_copy(
                    update={
                        "status": "RUNNING",
                        "phase": "EXECUTING",
                        "progress": 10 + int(index * 80 / max(1, len(verified_trials))),
                        "updated_at": datetime.now(timezone.utc),
                        "checkpoint": f"trial-{index}-started",
                        "trials": trials,
                    }
                )
                store.save_research_search_job(current, allow_legacy_embedded=False)
            try:
                request = _search_trial_request(
                    project, selection, configuration, planned
                )
                evidence = compute_gridlab_run_evidence(
                    request, browser, panel, repository.root, configuration_defaults
                )
                completed = planned.model_copy(
                    update={
                        "status": "COMPLETED",
                        "engine_configuration_identity": evidence.submitted_configuration.effective_identity,
                        "result": evidence.model_dump(mode="json"),
                    }
                )
            except Exception as exc:  # preserve failure as part of the family
                completed = planned.model_copy(
                    update={"status": "FAILED", "error": f"{type(exc).__name__}: {exc}"}
                )
            with SqliteStudioRunStore(database) as store:
                status_job = store.get_research_search_job_status(job_id)
                if status_job is None:
                    return
                trials = list(status_job.trials)
                if index < len(trials):
                    trials[index] = completed
                else:
                    trials.append(completed)
                completed_count = sum(item.status == "COMPLETED" for item in trials)
                failed_count = sum(
                    item.status in {"FAILED", "INVALID", "DUPLICATE"} for item in trials
                )
                rejected_count = sum(item.status == "REJECTED" for item in trials)
                store.save_research_search_job(
                    current.model_copy(
                        update={
                            "status": "RUNNING",
                            "updated_at": datetime.now(timezone.utc),
                            "progress": 10
                            + int((index + 1) * 80 / max(1, len(verified_trials))),
                            "checkpoint": f"trial-{index}-sealed",
                            "trials": trials,
                            "attempted_trials": sum(
                                item.status
                                in {"RUNNING", "COMPLETED", "FAILED", "REJECTED"}
                                for item in trials
                            ),
                            "completed_trials": completed_count,
                            "failed_trials": failed_count,
                            "rejected_trials": rejected_count,
                            "worker_history": [
                                *current.worker_history,
                                {
                                    "phase": "TRIAL_SEALED",
                                    "checkpoint": f"trial-{index}-sealed",
                                },
                            ],
                        }
                    ),
                    allow_legacy_embedded=False,
                )
        with SqliteStudioRunStore(database) as store:
            status_job = store.get_research_search_job_status(job_id)
            if status_job is None:
                return
            if status_job.status in {"CANCELLED", "CANCELLING"}:
                store.finalize_cancelling_research_search_job(job_id)
                return
            completed_count = sum(
                item.status == "COMPLETED" for item in status_job.trials
            )
            failed_count = sum(
                item.status in {"FAILED", "INVALID", "DUPLICATE"}
                for item in current.trials
            )
            rejected_count = sum(item.status == "REJECTED" for item in current.trials)
            now = datetime.now(timezone.utc)
            store.save_research_search_job(
                current.model_copy(
                    update={
                        "status": "COMPLETED",
                        "phase": "SEALED",
                        "progress": 100,
                        "completed_at": now,
                        "updated_at": now,
                        "checkpoint": "search-family-sealed",
                        "attempted_trials": sum(
                            item.status
                            in {"RUNNING", "COMPLETED", "FAILED", "REJECTED"}
                            for item in current.trials
                        ),
                        "completed_trials": completed_count,
                        "failed_trials": failed_count,
                        "rejected_trials": rejected_count,
                        "winner_eligible": completed_count == len(current.trials)
                        and failed_count == 0
                        and rejected_count == 0,
                        "worker_history": [
                            *current.worker_history,
                            {"phase": "SEALED", "checkpoint": "search-family-sealed"},
                        ],
                    }
                ),
                allow_legacy_embedded=False,
            )
    except Exception as exc:  # noqa: BLE001
        with SqliteStudioRunStore(database) as store:
            status_job = store.get_research_search_job_status(job_id)
            if status_job is not None and status_job.status not in {
                "CANCELLED",
                "COMPLETED",
            }:
                store.save_research_search_job(
                    status_job.model_copy(
                        update={
                            "status": "RESUMABLE",
                            "phase": "FAILED",
                            "updated_at": datetime.now(timezone.utc),
                            "checkpoint": "search-failure",
                            "error": f"{type(exc).__name__}: {exc}",
                            "winner_eligible": False,
                            "worker_history": [
                                *current.worker_history,
                                {"phase": "FAILED", "checkpoint": "search-failure"},
                            ],
                        }
                    ),
                    allow_legacy_embedded=False,
                )


def _execute_research_search_job(
    job_id: str,
    database: Path | None = None,
    repository_root: Path | None = None,
    *,
    diagnostic_mode: bool = False,
) -> None:
    """Compatibility wrapper for the Ticket 64 application service."""
    execute_research_search_job(
        job_id,
        database,
        repository_root,
        diagnostic_mode=diagnostic_mode,
    )


@app.post(
    "/api/studio/research/projects/{project_id}/search/jobs",
    response_model=ResearchSearchJob,
    status_code=202,
    responses=research_api_error_responses(400, 404, 409, 422, 503),
)
def create_research_search_job(
    project_id: str,
    body: ResearchSearchRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchSearchJob:
    try:
        job = research_search_service.create(project_id, body, store)
    except ProjectRevisionConflictError as exc:
        raise _research_api_error("stale_project_revision", exc) from exc
    except KeyError as exc:
        raise _research_api_error("project_not_found", exc) from exc
    except ResearchSearchTransientServiceError as exc:
        raise _research_api_error("research_temporarily_unavailable", exc) from exc
    except ValueError as exc:
        raise _research_api_error("invalid_search_plan", exc) from exc
    _dispatch_heavy_job("research_search", job.id, store.database)
    return materialize_research_search_job(
        store.attach_heavy_job_capacity(job, "research_search")
    )


@app.get(
    "/api/studio/research/projects/{project_id}/search/jobs",
    response_model=list[ResearchSearchJob],
    responses=research_api_error_responses(404),
)
def list_research_search_jobs(
    project_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100000),
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> list[ResearchSearchJob]:
    _research_project_or_404(project_id, store)
    return [
        materialize_research_search_job(job)
        for job in store.list_research_search_job_operator_statuses(
            project_id, limit=limit, offset=offset
        )
    ]


@app.get(
    "/api/studio/research/projects/{project_id}/durable-jobs/summary",
    response_model=ResearchDurableJobSummaryResponse,
    responses=research_api_error_responses(404),
)
def get_research_durable_job_summary(
    project_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> ResearchDurableJobSummaryResponse:
    """Return compact project-owned lifecycle facts for the V2 shell.

    The store reads the existing search lifecycle projection and benchmark job
    identity fields. It intentionally does not load trial ledgers or result
    artifacts, and it never broadens the project scope for compatibility.
    """
    _research_project_or_404(project_id, store)
    return store.list_project_durable_job_summaries(project_id)


@app.get(
    "/api/studio/research/projects/{project_id}/search/jobs/{job_id}",
    response_model=ResearchSearchJob,
    responses=research_api_error_responses(404),
)
def get_research_search_job(
    project_id: str,
    job_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchSearchJob:
    _research_project_or_404(project_id, store)
    job = store.get_research_search_job_operator_status(job_id)
    if job is None or job.project_id != project_id:
        raise research_api_http_error("search_job_not_found")
    return materialize_research_search_job(job)


@app.post(
    "/api/studio/research/projects/{project_id}/search/jobs/{job_id}/cancel",
    response_model=ResearchSearchJob,
    responses=research_api_error_responses(404),
)
def cancel_research_search_job(
    project_id: str,
    job_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchSearchJob:
    _research_project_or_404(project_id, store)
    try:
        research_search_service.cancel(project_id, job_id, store)
        store.cancel_heavy_job(job_id)
        updated = store.get_research_search_job_operator_status(job_id)
        if updated is None or updated.project_id != project_id:
            raise KeyError("research search job not found")
        return materialize_research_search_job(updated)
    except KeyError as exc:
        raise _research_api_error("search_job_not_found", exc) from exc


@app.get(
    "/api/studio/research/projects/{project_id}/results/catalogue",
    response_model=ResearchResultsCatalogue,
    responses=research_api_error_responses(404),
)
def get_research_results_catalogue(
    project_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchResultsCatalogue:
    try:
        project = _project_or_404(project_id, store)
        source_token = store.research_results_catalogue_token(project_id)
        cached = store.get_research_results_catalogue_cache(project_id, source_token)
        if cached is not None:
            catalogue = ResearchResultsCatalogue.model_validate_json(cached)
            if catalogue.project_revision != project.revision:
                return catalogue.model_copy(
                    update={"project_revision": project.revision}
                )
            return catalogue
        catalogue = build_results_catalogue(project_id, store)
        store.save_research_results_catalogue_cache(
            project_id, source_token, catalogue.model_dump_json()
        )
        return catalogue
    except KeyError as exc:
        raise _research_api_error("project_not_found", exc) from exc


@app.get(
    "/api/studio/research/projects/{project_id}/results/"
    "search-jobs/{job_id}/trials/{ordinal}",
    response_model=ResearchSelectedResult,
    responses=research_api_error_responses(404, 409, 410, 500),
)
def get_research_selected_result(
    project_id: str,
    job_id: str,
    ordinal: int,
    result_id: str | None = None,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchSelectedResult:
    try:
        return build_search_trial_result(
            project_id,
            job_id,
            ordinal,
            store,
            expected_result_id=result_id,
        )
    except KeyError as exc:
        raise _research_api_error("result_not_found", exc) from exc
    except ResultIdentityMismatchError as exc:
        raise _research_api_error("result_identity_mismatch", exc) from exc
    except ResultArtifactIntegrityError as exc:
        raise _research_api_error("result_integrity_failure", exc) from exc
    except StaleResultError as exc:
        raise _research_api_error("stale_result", exc) from exc


@app.get(
    "/api/studio/research/projects/{project_id}/results/"
    "search-jobs/{job_id}/trials/{ordinal}/export",
    response_class=Response,
    responses={
        200: {
            "description": "Canonical, digest-checked portable evidence bundle.",
            "content": {"application/json": {"schema": {"type": "object"}}},
        },
        **research_api_error_responses(404, 409, 410, 500),
    },
)
def export_research_selected_result(
    project_id: str,
    job_id: str,
    ordinal: int,
    result_id: str = Query(min_length=1),
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> Response:
    """Download one identity-bound, bounded portable evidence bundle."""
    try:
        encoded = build_search_trial_evidence_export(
            project_id, job_id, ordinal, result_id, store
        )
    except KeyError as exc:
        raise _research_api_error("result_not_found", exc) from exc
    except ResultIdentityMismatchError as exc:
        raise _research_api_error("result_identity_mismatch", exc) from exc
    except ResultArtifactIntegrityError as exc:
        raise _research_api_error("result_integrity_failure", exc) from exc
    except StaleResultError as exc:
        raise _research_api_error("stale_result", exc) from exc
    except EvidenceExportError as exc:
        raise _research_api_error("result_integrity_failure", exc) from exc
    return Response(
        content=encoded,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="research-evidence-{ordinal}.json"',
            "Cache-Control": "no-store",
        },
    )


@app.post(
    "/api/studio/research/projects/{project_id}/results/compare",
    response_model=ResearchCandidateComparison,
    responses=research_api_error_responses(404),
)
def compare_research_candidate_results(
    project_id: str,
    body: ResearchCandidateComparisonRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchCandidateComparison:
    try:
        return compare_search_candidates(project_id, body, store)
    except KeyError as exc:
        raise _research_api_error("candidate_not_found", exc) from exc


@app.get(
    "/api/studio/research/projects/{project_id}/results/"
    "search-jobs/{job_id}/trials/{ordinal}/sections/{section}",
    response_model=ResearchResultSectionAnyResponse,
    responses=research_api_error_responses(404, 409, 410, 500),
)
def get_research_selected_result_section(
    project_id: str,
    job_id: str,
    ordinal: int,
    section: str,
    result_id: str | None = None,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchResultSectionAnyResponse:
    try:
        return build_search_trial_section(
            project_id,
            job_id,
            ordinal,
            section,
            store,
            expected_result_id=result_id,
        )
    except KeyError as exc:
        raise _research_api_error("result_not_found", exc) from exc
    except ResultIdentityMismatchError as exc:
        raise _research_api_error("result_identity_mismatch", exc) from exc
    except ResultArtifactIntegrityError as exc:
        raise _research_api_error("result_integrity_failure", exc) from exc
    except StaleResultError as exc:
        raise _research_api_error("stale_result", exc) from exc


def _resolve_candidate_panel_binding(
    project_id: str,
    job_id: str,
    ordinal: int,
    result_id: str | None,
    store: SqliteStudioRunStore,
    archives: StudioProductionPanelRepository,
    qualification_track: str = "symbol_specific",
) -> tuple[ResearchSelectedResult, CandidatePanelBinding | None, str | None]:
    """Bind one exact Search trial to its Ticket 17 request, or explain why not."""
    selected = build_search_trial_result(
        project_id, job_id, ordinal, store, expected_result_id=result_id
    )
    project = store.get_project(project_id)
    job = store.get_research_search_job_operator_status(job_id)
    trial = store.get_research_search_trial(job_id, ordinal)
    if project is None or job is None or trial is None:
        raise KeyError("research search trial not found")
    selection = _bound_configuration_selection(project, store)
    configuration = store.get_configuration(project.references.configuration or "")
    if selection is None or configuration is None:
        return (
            selected,
            None,
            "the project's data selection or configuration is unavailable",
        )
    if trial.engine_configuration_identity is None:
        return (
            selected,
            None,
            "this trial has no recorded engine identity and cannot be bound",
        )
    try:
        bound = bind_candidate_panel_job(
            project_id=project.id,
            job_id=job.id,
            candidate_ordinal=ordinal,
            result_id=selected.result_id,
            trial_configuration_identity=trial.configuration_identity,
            trial_engine_configuration_identity=trial.engine_configuration_identity,
            trial_request=_search_trial_request(
                project, selection, configuration, trial
            ),
            configuration_defaults=build_gridlab_studio_configuration(),
            selection=selection,
            archive=cast(dict[str, Any], archives.get(refresh=False)),
            search_job=job,
            selected_trial=trial,
            qualification_track=qualification_track,
            qualification_policy_id=QUALIFICATION_POLICY_ID,
        )
    except (CandidateBindingError, ValueError) as exc:
        return selected, None, str(exc)
    return selected, bound, None


def _ticket17_candidate_decision_envelope(
    *,
    panel_job: PanelRobustnessJob,
    selection: ResearchDataSelection,
    search_job: ResearchSearchJob,
    trial: ResearchSearchTrial,
) -> tuple[dict[str, Any] | None, list[str], str | None]:
    """Resolve one candidate's proposed-symbol contract without merging series IDs."""
    artifact = panel_job.result
    binding = panel_job.request.candidate_binding
    if (
        not isinstance(artifact, Mapping)
        or binding is None
        or binding.fold_selection is None
    ):
        return None, [], "sealed Ticket 17 artifact or candidate binding is missing"
    symbol = str(selection.symbol or "").upper()
    contracts = artifact.get("data_window_contracts")
    symbol_contract = contracts.get(symbol) if isinstance(contracts, Mapping) else None
    if not isinstance(symbol_contract, Mapping):
        return (
            None,
            [],
            f"Ticket 17 data-window contract for proposed symbol {symbol} is missing",
        )

    analysis_input = symbol_contract.get("analysis_input_contract")
    development = symbol_contract.get("development")
    development = development if isinstance(development, Mapping) else {}
    request = panel_job.request
    errors: list[str] = []
    if (
        request.qualification_track != binding.qualification_track
        or request.qualification_policy_id != binding.qualification_policy_id
        or artifact.get("qualification_track") != request.qualification_track
        or artifact.get("qualification_policy_id") != request.qualification_policy_id
    ):
        errors.append(
            "Ticket 17 artifact, request, and candidate binding qualification identities differ"
        )
    if (
        request.dataset_id != selection.dataset_id
        or request.start != selection.requested_start
        or request.end != selection.requested_end
    ):
        errors.append(
            "Ticket 17 request dataset or boundaries do not match the current project selection"
        )
    if (
        binding.project_id != search_job.project_id
        or binding.job_id != search_job.id
        or binding.candidate_ordinal != trial.ordinal
        or binding.result_id != trial.result_id
        or binding.candidate_configuration_identity != trial.configuration_identity
        or binding.engine_configuration_identity != trial.engine_configuration_identity
        or binding.dataset_identity != selection.dataset_identity
        or binding.range_identity != selection.range_identity
        or binding.producer_identity != PANEL_ROBUSTNESS_JOB_CODE_IDENTITY
    ):
        errors.append(
            "Ticket 17 backend binding does not match the current Search trial, project selection, or producer"
        )
    artifact_identity = artifact.get("identity")
    artifact_identity = (
        artifact_identity if isinstance(artifact_identity, Mapping) else {}
    )
    fold = binding.fold_selection
    return (
        {
            "artifact": dict(artifact),
            "data_window_contract": dict(symbol_contract),
            "job_status": panel_job.status,
            "sealed": bool(artifact_identity.get("artifact_id")),
            "binding": {
                "project_id": binding.project_id,
                "search_job_id": binding.job_id,
                "trial_ordinal": binding.candidate_ordinal,
                "search_family_identity": (
                    fold.search_family_identity if fold is not None else None
                ),
                "candidate_configuration_identity": binding.candidate_configuration_identity,
                "engine_configuration_identity": binding.engine_configuration_identity,
                "selection_id": selection.selection_id,
                "source_dataset_id": request.dataset_id,
                "source_dataset_identity": binding.dataset_identity,
                "source_range_identity": binding.range_identity,
                "symbol": symbol,
                "calendar_identity": binding.calendar_identity,
                "producer_identity": binding.producer_identity,
                "qualification_track": request.qualification_track,
                "qualification_policy_id": request.qualification_policy_id,
                "request_start": request.start.isoformat(),
                "request_end_exclusive": request.end.isoformat(),
                "analysis_interval": request.analysis_interval,
                "analysis_input_contract": analysis_input,
                "data_window_contract": dict(symbol_contract),
                "development_dataset_identity": development.get("dataset_identity"),
                "development_range_identity": development.get("range_identity"),
            },
        },
        errors,
        None,
    )


@app.get(
    "/api/studio/research/projects/{project_id}/results/"
    "search-jobs/{job_id}/trials/{ordinal}/evidence",
    response_model=ResearchCandidateEvidence,
    responses=research_api_error_responses(404, 409, 410, 500),
)
def get_research_candidate_evidence(
    project_id: str,
    job_id: str,
    ordinal: int,
    result_id: str | None = None,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    archives: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
    qualification_track: Literal[
        "symbol_specific", "cross_symbol_generalization"
    ] = "symbol_specific",
) -> ResearchCandidateEvidence:
    try:
        selected, bound, error = _resolve_candidate_panel_binding(
            project_id,
            job_id,
            ordinal,
            result_id,
            store,
            archives,
            qualification_track,
        )
    except KeyError as exc:
        raise _research_api_error("result_not_found", exc) from exc
    except ResultIdentityMismatchError as exc:
        raise _research_api_error("result_identity_mismatch", exc) from exc
    except StaleResultError as exc:
        raise _research_api_error("stale_result", exc) from exc
    except ResultArtifactIntegrityError as exc:
        raise _research_api_error("result_integrity_failure", exc) from exc
    job = None
    if bound is not None:
        existing = store.latest_panel_robustness_job_by_cache_key(
            bound.identity.cache_key
        )
    else:
        existing = None
    if existing is None:
        existing = store.latest_panel_robustness_job_for_candidate(
            project_id=project_id,
            job_id=job_id,
            candidate_ordinal=ordinal,
            result_id=selected.result_id,
        )
        if (
            existing is not None
            and existing.request.qualification_track != qualification_track
        ):
            existing = None
    job = _materialize_panel_robustness_job(existing) if existing else None
    return compose_candidate_evidence(
        result_id=selected.result_id,
        project_id=project_id,
        job_id=job_id,
        candidate_ordinal=ordinal,
        binding=bound.binding if bound else None,
        calendar_readiness=bound.calendar_readiness if bound else None,
        binding_error=error,
        panel_cache_key=bound.identity.cache_key if bound else None,
        job=job,
    )


@app.post(
    "/api/studio/research/projects/{project_id}/search/jobs/{job_id}/"
    "trials/{ordinal}/ticket16-job",
    response_model=Ticket16CandidateEvidenceJob,
    status_code=202,
)
def create_ticket16_candidate_evidence_job(
    project_id: str,
    job_id: str,
    ordinal: int,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> Ticket16CandidateEvidenceJob:
    """Queue exact standalone development evidence for a completed Search trial."""
    with _JOB_CREATION_LOCK:
        project = _project_or_404(project_id, store)
        if project.references.search != job_id or not project.references.data:
            raise HTTPException(
                status_code=409, detail="Project Search or data binding changed."
            )
        selection = store.get_data_selection(project.references.data)
        search_job = store.get_research_search_job(job_id)
        if (
            selection is None
            or selection.project_id != project_id
            or selection.role != "strict_replay"
            or selection.strict_replay_readiness != "ready"
            or search_job is None
            or search_job.project_id != project_id
            or search_job.status != "COMPLETED"
        ):
            raise HTTPException(
                status_code=409,
                detail="A completed Search job and strict development selection are required.",
            )
        trial = next((row for row in search_job.trials if row.ordinal == ordinal), None)
        if (
            trial is None
            or trial.status != "COMPLETED"
            or not trial.result_id
            or not trial.engine_configuration_identity
            or not search_job.preview.family_identity
            or search_job.identity.family != search_job.preview.family_identity
        ):
            raise HTTPException(
                status_code=409,
                detail="The exact completed Search trial and family identity are required.",
            )
        request = Ticket16CandidateEvidenceRequest(
            project_id=project_id,
            search_job_id=job_id,
            candidate_ordinal=ordinal,
            result_id=trial.result_id,
            selection_id=selection.selection_id,
            search_family_identity=search_job.identity.family,
            candidate_configuration_identity=trial.configuration_identity,
            engine_configuration_identity=trial.engine_configuration_identity,
            source_dataset_identity=selection.dataset_identity,
            source_range_identity=selection.range_identity,
        )
        request_digest = content_identity(
            "ticket16-candidate-job-request/v1", request.model_dump(mode="json")
        )
        cache_key = content_identity(
            "ticket16-candidate-job-cache/v1", {"request": request_digest}
        )
        existing = store.latest_ticket16_candidate_evidence_job(cache_key=cache_key)
        if existing is not None and existing.status not in {"FAILED", "CANCELLED"}:
            if existing.status in {"QUEUED", "RESUMABLE"}:
                _dispatch_heavy_job("ticket16_candidate", existing.id, store.database)
            return store.attach_heavy_job_capacity(existing, "ticket16_candidate")
        now = datetime.now(timezone.utc)
        job = Ticket16CandidateEvidenceJob(
            id=str(uuid4()),
            status="QUEUED",
            created_at=now,
            updated_at=now,
            request=request,
            identity=Ticket16CandidateEvidenceIdentity(
                **request.model_dump(),
                request_digest=request_digest,
                cache_key=cache_key,
            ),
        )
        if not store.save_ticket16_candidate_evidence_job(job):
            raise HTTPException(
                status_code=409, detail="Ticket 16 job could not be queued."
            )
    _dispatch_heavy_job("ticket16_candidate", job.id, store.database)
    return store.attach_heavy_job_capacity(job, "ticket16_candidate")


@app.get(
    "/api/studio/research/projects/{project_id}/search/jobs/{job_id}/"
    "trials/{ordinal}/ticket16-job",
    response_model=Ticket16CandidateEvidenceJob,
)
def get_ticket16_candidate_evidence_job(
    project_id: str,
    job_id: str,
    ordinal: int,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> Ticket16CandidateEvidenceJob:
    _project_or_404(project_id, store)
    jobs = store.list_ticket16_candidate_evidence_jobs(project_id=project_id)
    job = next(
        (
            row
            for row in jobs
            if row.request.search_job_id == job_id
            and row.request.candidate_ordinal == ordinal
        ),
        None,
    )
    if job is None:
        raise HTTPException(
            status_code=404, detail="Ticket 16 candidate job not found."
        )
    return store.attach_heavy_job_capacity(job, "ticket16_candidate")


@app.post(
    "/api/studio/research/projects/{project_id}/search/jobs/{job_id}/"
    "trials/{ordinal}/ticket16-job/cancel",
    response_model=Ticket16CandidateEvidenceJob,
)
def cancel_ticket16_candidate_evidence_job(
    project_id: str,
    job_id: str,
    ordinal: int,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    expected_job_id: str | None = None,
) -> Ticket16CandidateEvidenceJob:
    current = get_ticket16_candidate_evidence_job(project_id, job_id, ordinal, store)
    if expected_job_id is not None and current.id != expected_job_id:
        raise HTTPException(status_code=409, detail="Ticket 16 candidate job changed.")
    cancellation = store.cancel_ticket16_candidate_evidence_job(current.id)
    if cancellation is None:
        raise HTTPException(
            status_code=409, detail="Ticket 16 cancellation was not persisted."
        )
    terminal = cancellation.status in {"COMPLETED", "FAILED", "CANCELLED"}
    if not terminal and not cancellation.cancellation_requested:
        raise HTTPException(
            status_code=409, detail="Ticket 16 cancellation was not accepted."
        )
    store.cancel_heavy_job(current.id)
    updated = store.get_ticket16_candidate_evidence_job(current.id)
    if updated is None:
        raise HTTPException(
            status_code=409, detail="Ticket 16 cancellation was not persisted."
        )
    terminal = updated.status in {"COMPLETED", "FAILED", "CANCELLED"}
    if not terminal and not updated.cancellation_requested:
        raise HTTPException(
            status_code=409, detail="Ticket 16 cancellation was not accepted."
        )
    return store.attach_heavy_job_capacity(updated, "ticket16_candidate")


@app.post(
    "/api/studio/research/projects/{project_id}/search/jobs/{job_id}/"
    "trials/{ordinal}/ticket16-job/{expected_job_id}/cancel",
    response_model=Ticket16CandidateEvidenceJob,
)
def cancel_exact_ticket16_candidate_evidence_job(
    project_id: str,
    job_id: str,
    ordinal: int,
    expected_job_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> Ticket16CandidateEvidenceJob:
    """Cancel only the job selected by the caller, including on stale screens."""
    return cancel_ticket16_candidate_evidence_job(
        project_id, job_id, ordinal, store, expected_job_id=expected_job_id
    )


@app.get(
    "/api/studio/research/projects/{project_id}/candidates",
    response_model=ResearchCandidateDecisionView,
)
def get_research_candidate_decision_view(
    project_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    archives: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
    holdout_store: SQLiteHoldoutPackageStore | None = Depends(
        candidate_holdout_package_store
    ),
    qualification_track: Literal[
        "symbol_specific", "cross_symbol_generalization"
    ] = "symbol_specific",
) -> ResearchCandidateDecisionView:
    """Review the complete backend Search ledger with fail-closed evidence gates."""
    if qualification_track not in {
        "symbol_specific",
        "cross_symbol_generalization",
    }:
        raise HTTPException(
            status_code=409, detail="Qualification track is missing or unsupported."
        )
    project = _project_or_404(project_id, store)
    candidate_id = project.references.candidate
    if candidate_id is not None:
        stored_decision = _read_ticket60_immutable(
            lambda: store.get_candidate_decision(project_id, candidate_id)
        )
        stored_payload = (
            stored_decision.get("payload")
            if isinstance(stored_decision, Mapping)
            else None
        )
        if (
            isinstance(stored_payload, Mapping)
            and stored_payload.get("qualification_track")
            in {"symbol_specific", "cross_symbol_generalization"}
            and stored_payload.get("qualification_policy_id") == QUALIFICATION_POLICY_ID
        ):
            qualification_track = cast(
                Literal["symbol_specific", "cross_symbol_generalization"],
                stored_payload["qualification_track"],
            )
    job = (
        store.get_research_search_job(project.references.search)
        if project.references.search
        else None
    )
    selection = _bound_configuration_selection(project, store)
    if job is None or selection is None:
        stored_selection = None
        bound_decision_id = project.references.candidate
        if bound_decision_id is not None and hasattr(store, "get_candidate_decision"):
            decision_id = cast(str, bound_decision_id)
            stored_selection = _read_ticket60_immutable(
                lambda: store.get_candidate_decision(project_id, decision_id)
            )
        saved = next(
            (
                record
                for record in _read_ticket60_immutable(
                    lambda: store.list_candidate_handoffs(project_id)
                )
                if stored_selection is not None
                and record["payload"].get("decision_id") == project.references.candidate
            ),
            None,
        )
        manifest = None
        if saved is not None:
            raw_manifest = saved["payload"].get("manifest") or {}
            manifest = ResearchCandidateHandoffManifest(
                id=saved["handoff_id"],
                content_identity=raw_manifest["content_identity"],
                prepared_at=raw_manifest["prepared_at"],
                selection_id=str(project.references.candidate),
                immutable=True,
            )
        selection_record = (
            ResearchCandidateSelectionRecord.model_validate(
                {
                    "id": stored_selection["decision_id"],
                    "recorded_at": stored_selection["created_at"],
                    **stored_selection["payload"],
                }
            )
            if stored_selection is not None
            else None
        )
        return ResearchCandidateDecisionView(
            project_id=project_id,
            project_revision=project.revision,
            search_family_identity="",
            qualification_track=qualification_track,
            qualification_policy_id=QUALIFICATION_POLICY_ID,
            ranking_policy={
                "identity": RANKING_POLICY_IDENTITY,
                "description": "Hard gates first, then best-return anchored 0.25 percentage-point equivalence groups with deterministic risk tie breakers; groups do not chain.",
            },
            evidence_identities={},
            candidates=[],
            selection=selection_record,
            handoff=ResearchCandidateHandoffState(
                eligible=manifest is not None,
                blocking_reasons=[]
                if manifest is not None
                else [
                    "A backend-bound Search job and strict development selection are required."
                ],
                manifest=manifest,
            ),
        )
    if job.project_id != project_id or job.identity.project != project_id:
        raise HTTPException(
            status_code=409, detail="Search job belongs to another project"
        )
    per_trial: dict[int, dict[str, Any]] = {}
    exposure_ledger = None
    outcomes: list[dict[str, Any]]
    if job.status != "COMPLETED":
        blockers = [f"Search job is {job.status}; the complete family is not final."]
        outcomes = [
            {"ordinal": trial.ordinal, "eligible": False, "reasons": blockers}
            for trial in job.trials
        ]
        derived_dataset = None
        derived_range = None
    else:
        derived_dataset = None
        derived_range = None
        derived_identities: set[tuple[str, str]] = set()
        candidate_calendar_identities: set[str] = set()
        for trial in job.trials:
            if (
                trial.status != "COMPLETED"
                or not trial.result_id
                or not trial.engine_configuration_identity
            ):
                continue
            per_trial[trial.ordinal] = {"binding_errors": []}
            try:
                resolved = resolve_ticket16_artifact(
                    project=project,
                    search_job=job,
                    trial_ordinal=trial.ordinal,
                    development_selection=selection,
                    effective_configuration=job.preview.effective,
                    candidate_configuration_identity=trial.configuration_identity,
                    engine_configuration_identity=trial.engine_configuration_identity,
                    artifact_lookup=store.get_ticket16_development_artifact,
                )
            except Ticket16ArtifactBindingError as exc:
                per_trial[trial.ordinal]["binding_errors"].append(str(exc))
                continue
            if not resolved.retrieved or resolved.artifact is None:
                per_trial[trial.ordinal]["binding_errors"].append(
                    resolved.blocker or "standalone Ticket 16 artifact is unavailable"
                )
                continue
            ticket16 = dict(resolved.artifact)
            per_trial[trial.ordinal]["ticket16"] = ticket16
            derived_identities.add(
                (
                    str(ticket16.get("development_dataset_identity") or ""),
                    str(ticket16.get("development_range_identity") or ""),
                )
            )
            derived_dataset = derived_dataset or ticket16.get(
                "development_dataset_identity"
            )
            derived_range = derived_range or ticket16.get("development_range_identity")
            try:
                _, bound, error = _resolve_candidate_panel_binding(
                    project_id,
                    job.id,
                    trial.ordinal,
                    trial.result_id,
                    store,
                    archives,
                    qualification_track,
                )
            except (
                KeyError,
                ValueError,
                ResultIdentityMismatchError,
                StaleResultError,
            ) as exc:
                per_trial[trial.ordinal]["binding_errors"].append(str(exc))
                continue
            if error or bound is None:
                per_trial[trial.ordinal]["binding_errors"].append(
                    error or "sealed Ticket 17 binding is unavailable"
                )
                continue
            panel_job = store.latest_panel_robustness_job_by_cache_key(
                bound.identity.cache_key
            )
            if panel_job is None or panel_job.status != "COMPLETED":
                per_trial[trial.ordinal]["binding_errors"].append(
                    "sealed Ticket 17 job is missing or incomplete"
                )
                continue
            envelope, binding_errors, blocker = _ticket17_candidate_decision_envelope(
                panel_job=panel_job,
                selection=selection,
                search_job=job,
                trial=trial,
            )
            per_trial[trial.ordinal]["binding_errors"].extend(binding_errors)
            if blocker or envelope is None:
                per_trial[trial.ordinal]["binding_errors"].append(
                    blocker or "sealed Ticket 17 evidence envelope is unavailable"
                )
                continue
            binding_data = envelope["binding"]
            calendar_identity = binding_data.get("calendar_identity")
            if calendar_identity:
                candidate_calendar_identities.add(str(calendar_identity))
            per_trial[trial.ordinal]["ticket17"] = envelope
        if len(derived_identities) > 1:
            for entry in per_trial.values():
                entry["binding_errors"].append(
                    "Search family has conflicting derived development dataset or range identities"
                )
        if len(candidate_calendar_identities) > 1:
            for entry in per_trial.values():
                entry["binding_errors"].append(
                    "Search family has conflicting Ticket 17 candidate calendar identities"
                )
        ticket16_evidence: dict[str, Any] = next(
            (
                entry["ticket16"].get("evidence")
                for entry in per_trial.values()
                if isinstance(entry.get("ticket16"), dict)
                and isinstance(entry["ticket16"].get("evidence"), dict)
            ),
            {},
        )
        ticket16_window = ticket16_evidence.get("data_window_contract")
        ticket16_window = ticket16_window if isinstance(ticket16_window, dict) else {}
        ticket16_source = ticket16_window.get("source")
        ticket16_source = ticket16_source if isinstance(ticket16_source, dict) else {}
        ticket16_development = ticket16_window.get("development")
        ticket16_development = (
            ticket16_development if isinstance(ticket16_development, dict) else {}
        )
        request_boundaries = {
            "source_start": ticket16_source.get("start")
            or TICKET118_SOURCE_START.isoformat(),
            "development_start": ticket16_development.get("start")
            or TICKET118_SOURCE_START.isoformat(),
            "development_end_exclusive": ticket16_development.get("end_exclusive")
            or TICKET118_DEVELOPMENT_END.isoformat(),
            "source_end_exclusive": ticket16_source.get("end_exclusive")
            or TICKET118_SOURCE_END.isoformat(),
        }
        family_identity = job.preview.family_identity
        if not isinstance(family_identity, str) or not family_identity:
            raise HTTPException(
                status_code=409, detail="Search family identity is unavailable."
            )
        exposure_ledger = resolve_candidate_family_exposure(
            store, project_id, family_identity
        )
        try:
            decision = decide_search_candidates(
                job,
                per_trial,
                {
                    "project_id": project_id,
                    "role": selection.role,
                    "selection_id": getattr(selection, "selection_id", None),
                    "source_dataset_id": getattr(selection, "dataset_id", None),
                    "source_dataset_identity": selection.dataset_identity,
                    "source_range_identity": selection.range_identity,
                    "derived_dataset_identity": derived_dataset,
                    "derived_range_identity": derived_range,
                    "calendar_identity": next(
                        iter(candidate_calendar_identities), None
                    ),
                    "symbol": selection.symbol.upper(),
                    "project_request_boundaries": {
                        "start": selection.requested_start.isoformat(),
                        "end_exclusive": selection.requested_end.isoformat(),
                    },
                    "request_boundaries": request_boundaries,
                },
                exposure_ledger=exposure_ledger,
                qualification_track=qualification_track,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        outcomes = [*decision["eligible_candidates"], *decision["rejected_candidates"]]
    trial_by_ordinal = {trial.ordinal: trial for trial in job.trials}
    candidates: list[ResearchCandidateDecisionCandidate] = []
    for outcome in outcomes:
        trial = trial_by_ordinal[outcome["ordinal"]]
        reasons = list(outcome["reasons"])
        candidate_evidence_ids = _ticket60_candidate_artifact_identities(
            trial=trial,
            per_trial=per_trial.get(trial.ordinal, {}),
            benchmark=_ticket60_bound_benchmark(store, project, selection),
            outcome=outcome,
        )
        required_ids = {
            "candidate_result",
            "candidate_configuration",
            "benchmark",
            "walk_forward",
            "panel_regime",
            "adverse_execution",
            "invariants",
            "gates",
            "multiple_testing",
        }
        absent_ids = sorted(
            name for name in required_ids if not candidate_evidence_ids.get(name)
        )
        if absent_ids:
            reasons.append(
                "Exact backend artifact identities are unavailable: "
                + ", ".join(absent_ids)
            )
        gate_rows = candidate_gate_view(
            per_trial.get(trial.ordinal, {}).get("ticket16"),
            per_trial.get(trial.ordinal, {}).get("ticket17"),
            reasons,
        )
        candidates.append(
            ResearchCandidateDecisionCandidate.model_validate(
                {
                    "candidate": {
                        "job_id": job.id,
                        "candidate_ordinal": trial.ordinal,
                        "result_id": trial.result_id or "",
                    },
                    "symbol": selection.symbol,
                    "configuration_identity": trial.configuration_identity,
                    "eligibility": "eligible"
                    if outcome["eligible"] and not absent_ids
                    else "rejected",
                    "reasons": reasons,
                    "eligibility_reasons": reasons,
                    "gates": gate_rows,
                    "dsr": _ticket60_dsr_view(outcome.get("dsr")),
                    "practical_equivalence": outcome.get("practical_equivalence"),
                    "evidence_identities": {
                        "configuration": trial.configuration_identity,
                        "engine_configuration": trial.engine_configuration_identity
                        or "",
                        "multiple_testing": (
                            content_identity(
                                "ticket60-multiple-testing-evidence/v2", outcome["dsr"]
                            )
                            if isinstance(outcome.get("dsr"), dict) and outcome["dsr"]
                            else ""
                        ),
                        **candidate_evidence_ids,
                    },
                    "fixed_assumptions": [
                        {"label": key, "value": str(value)}
                        for key, value in sorted(job.preview.fixed_parameters.items())
                    ],
                }
            )
        )
    candidate_rows_payload = [row.model_dump(mode="json") for row in candidates]
    stored_selection = None
    bound_decision_id = project.references.candidate
    if bound_decision_id:
        stored_selection = _read_ticket60_immutable(
            lambda: store.get_candidate_decision(project_id, bound_decision_id)
        )
    if project.references.candidate and stored_selection is None:
        raise HTTPException(
            status_code=409,
            detail="The project's candidate decision record is missing.",
        )
    selection_record = (
        ResearchCandidateSelectionRecord.model_validate(
            {
                "id": stored_selection["decision_id"],
                "recorded_at": stored_selection["created_at"],
                **stored_selection["payload"],
            }
        )
        if stored_selection is not None
        else None
    )
    family_snapshot_identity = content_identity(
        "ticket60-complete-search-family-snapshot/v1",
        {
            "project_id": project_id,
            "search_job_id": job.id,
            "family_identity": job.identity.family,
            "inspection_inventory_identity": (
                exposure_ledger.snapshot_identity if exposure_ledger is not None else ""
            ),
            "trial_ledger": [trial.model_dump(mode="json") for trial in job.trials],
            "candidate_rows": candidate_rows_payload,
        },
    )
    stored_handoff = next(
        (
            record
            for record in _read_ticket60_immutable(
                lambda: store.list_candidate_handoffs(project_id)
            )
            if record["payload"].get("decision_id") == project.references.candidate
        ),
        None,
    )
    handoff_manifest = None
    if stored_handoff is not None:
        raw_manifest = stored_handoff["payload"].get("manifest") or {}
        handoff_manifest = ResearchCandidateHandoffManifest(
            id=stored_handoff["handoff_id"],
            content_identity=raw_manifest["content_identity"],
            prepared_at=raw_manifest["prepared_at"],
            selection_id=str(stored_handoff["payload"].get("decision_id")),
            immutable=True,
        )
    handoff_blockers: list[str] = []
    if handoff_manifest is None:
        if selection_record is None or stored_selection is None:
            handoff_blockers.append(
                "No verified candidate decision is bound to this project."
            )
        else:
            selection_ref = stored_selection["payload"].get("candidate")
            selected_for_handoff = next(
                (
                    row
                    for row in candidate_rows_payload
                    if row["candidate"] == selection_ref
                ),
                None,
            )
            if selected_for_handoff is None:
                handoff_blockers.append(
                    "The bound candidate is absent from the current Search family."
                )
            elif selected_for_handoff["eligibility"] != "eligible":
                handoff_blockers.extend(selected_for_handoff["eligibility_reasons"])
            else:
                source = _ticket60_holdout_source(
                    archives, selected_for_handoff["symbol"]
                )
                lifecycle = resolve_project_holdout_lifecycle(
                    project=project,
                    decision_record=stored_selection,
                    holdout_store=holdout_store,
                    source_system=source["source_system"] if source else None,
                    source_lineage=source["source_lineage"] if source else None,
                    symbol=selected_for_handoff["symbol"] if source else None,
                    start=TICKET118_DEVELOPMENT_END if source else None,
                    end_exclusive=TICKET118_SOURCE_END if source else None,
                    available_dataset_identity=source["dataset_identity"]
                    if source
                    else None,
                    available_range_identity=source["range_identity"]
                    if source
                    else None,
                )
                assessment = _assess_candidate_handoff(
                    selection_id=stored_selection["decision_id"],
                    selection_payload=stored_selection["payload"],
                    selected_candidate=selected_for_handoff,
                    search_family_identity=job.identity.family,
                    resolved_evidence_identities={
                        **{
                            "qualification_track": qualification_track,
                            "qualification_policy_id": QUALIFICATION_POLICY_ID,
                            "search_family": job.identity.family,
                            "inspection_inventory_identity": (
                                exposure_ledger.snapshot_identity
                                if exposure_ledger is not None
                                else ""
                            ),
                            "complete_family_snapshot": family_snapshot_identity,
                            "source_dataset": selection.dataset_identity,
                            "source_range": selection.range_identity,
                            "development_dataset": derived_dataset or "",
                            "development_range": derived_range or "",
                        },
                        **selected_for_handoff["evidence_identities"],
                    },
                    lifecycle=lifecycle,
                    source=source,
                )
                handoff_blockers.extend(assessment.preparation_blockers)
                if lifecycle.state != "UNSEEN":
                    handoff_blockers.extend(lifecycle.reasons)
    return ResearchCandidateDecisionView(
        project_id=project_id,
        project_revision=project.revision,
        search_family_identity=job.identity.family,
        qualification_track=qualification_track,
        qualification_policy_id=QUALIFICATION_POLICY_ID,
        ranking_policy={
            "identity": RANKING_POLICY_IDENTITY,
            "description": "Hard gates first, then best-return anchored 0.25 percentage-point equivalence groups with deterministic risk tie breakers; groups do not chain.",
        },
        evidence_identities={
            "qualification_track": qualification_track,
            "qualification_policy_id": QUALIFICATION_POLICY_ID,
            "search_family": job.identity.family,
            "inspection_inventory_identity": (
                exposure_ledger.snapshot_identity if exposure_ledger is not None else ""
            ),
            "complete_family_snapshot": family_snapshot_identity,
            "source_dataset": selection.dataset_identity,
            "source_range": selection.range_identity,
            "development_dataset": derived_dataset or "",
            "development_range": derived_range or "",
        },
        candidates=candidates,
        selection=selection_record,
        handoff=ResearchCandidateHandoffState(
            eligible=handoff_manifest is not None or not handoff_blockers,
            blocking_reasons=list(dict.fromkeys(handoff_blockers)),
            manifest=handoff_manifest,
        ),
    )


def _ticket60_candidate_artifact_identities(
    *,
    trial: Any,
    per_trial: dict[str, Any],
    benchmark: Any,
    outcome: dict[str, Any],
) -> dict[str, str]:
    """Content identities for exact backend-resolved selection evidence."""
    resolved: dict[str, str] = {
        "candidate_result": str(trial.result_id or ""),
        "candidate_configuration": str(trial.configuration_identity or ""),
    }
    ticket16 = per_trial.get("ticket16")
    ticket17_envelope = per_trial.get("ticket17")
    if isinstance(ticket16, dict):
        resolved["walk_forward"] = content_identity(
            "ticket60-ticket16-evidence/v1", ticket16
        )
        wf_evidence = ticket16.get("evidence")
        if isinstance(wf_evidence, dict):
            invariant_evidence = wf_evidence.get("invariants")
            if isinstance(invariant_evidence, dict) and invariant_evidence:
                resolved["invariants"] = content_identity(
                    "ticket60-invariants/v1", invariant_evidence
                )
    if isinstance(ticket17_envelope, dict):
        panel_artifact = ticket17_envelope.get("artifact")
        if isinstance(panel_artifact, dict):
            resolved["panel_regime"] = content_identity(
                "ticket60-ticket17-panel-regime/v1", panel_artifact
            )
            adverse = panel_artifact.get("adverse_execution")
            if isinstance(adverse, dict):
                resolved["adverse_execution"] = content_identity(
                    "ticket60-ticket17-adverse-execution/v1", adverse
                )
            invariant_evidence = panel_artifact.get("invariants")
            if isinstance(invariant_evidence, dict) and invariant_evidence:
                resolved["invariants"] = content_identity(
                    "ticket60-invariants/v1", invariant_evidence
                )
    gate_rows = candidate_gate_view(
        per_trial.get("ticket16"),
        per_trial.get("ticket17"),
        outcome.get("reasons", []),
    )
    if gate_rows and all(row["state"] != "unavailable" for row in gate_rows):
        resolved["gates"] = content_identity("ticket60-gate-matrix/v1", gate_rows)
    if benchmark is not None:
        resolved["benchmark"] = content_identity(
            "ticket60-benchmark-artifact/v1",
            [item.model_dump(mode="json") for item in benchmark],
        )
    dsr = outcome.get("dsr")
    if isinstance(dsr, dict) and dsr:
        resolved["multiple_testing"] = content_identity(
            "ticket60-multiple-testing-evidence/v2", dsr
        )
    return resolved


def _ticket60_dsr_view(value: Any) -> dict[str, Any]:
    """Expose the typed multiple-testing evidence without dropping its identity."""
    if not isinstance(value, dict):
        return {"status": "NOT_EVALUATED", "blockers": ["DSR evidence is unavailable"]}
    return {
        key: value.get(key)
        for key in (
            "status",
            "eligible",
            "dsr_probability",
            "threshold",
            "nonduplicated_trial_count",
            "family_trial_count",
            "exposure_snapshot_identity",
            "semantics",
            "blockers",
        )
        if key in value
    }


def _read_ticket60_immutable(read: Callable[[], Any]) -> Any:
    """Turn an immutable-record digest failure into a fail-closed API response."""
    try:
        return read()
    except ResultArtifactIntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="Stored candidate decision or handoff failed its integrity check.",
        ) from exc


def _revalidate_candidate_selection_snapshot(
    *,
    project_id: str,
    requested: dict[str, Any],
    payload: dict[str, Any],
    store: SqliteStudioRunStore,
    archives: StudioProductionPanelRepository,
) -> None:
    """Re-read all evidence inside the Studio writer transaction before selection."""
    view = get_research_candidate_decision_view(
        project_id,
        store=store,
        archives=archives,
        holdout_store=None,
        qualification_track=cast(
            Literal["symbol_specific", "cross_symbol_generalization"],
            str(payload.get("qualification_track") or ""),
        ),
    )
    selected = next(
        (
            row
            for row in view.candidates
            if row.candidate.model_dump(mode="json") == requested
        ),
        None,
    )
    resolved_ids = (
        {**view.evidence_identities, **selected.evidence_identities}
        if selected is not None
        else {}
    )
    stable = (
        selected is not None
        and selected.eligibility == "eligible"
        and resolved_ids == payload.get("evidence_identities")
        and view.ranking_policy.get("identity")
        == payload.get("ranking_policy_identity")
        and view.evidence_identities.get("complete_family_snapshot")
        == payload.get("complete_family_snapshot_identity")
        and [row.model_dump(mode="json") for row in view.candidates]
        == payload.get("complete_family_snapshot")
    )
    if not stable:
        raise HTTPException(
            status_code=409,
            detail="Search evidence changed before candidate selection could be persisted.",
        )
    if not store._connection.in_transaction:
        raise RuntimeError(
            "candidate selection revalidation must retain the Studio transaction"
        )


def _revalidate_candidate_handoff_snapshot(
    *,
    project_id: str,
    selection_id: str,
    selected_candidate: Any,
    evidence_identities: dict[str, str],
    source: dict[str, str],
    qualification_track: str,
    store: SqliteStudioRunStore,
    archives: StudioProductionPanelRepository,
    holdout_store: SQLiteHoldoutPackageStore | None,
) -> None:
    """Re-read source and evidence inside Studio CAS while Ticket103 remains locked."""
    view = get_research_candidate_decision_view(
        project_id,
        store=store,
        archives=archives,
        holdout_store=holdout_store,
        qualification_track=cast(
            Literal["symbol_specific", "cross_symbol_generalization"],
            qualification_track,
        ),
    )
    candidate_ref = selected_candidate.candidate.model_dump(mode="json")
    selected = next(
        (
            row
            for row in view.candidates
            if row.candidate.model_dump(mode="json") == candidate_ref
        ),
        None,
    )
    resolved_ids = (
        {**view.evidence_identities, **selected.evidence_identities}
        if selected is not None
        else {}
    )
    current_source = (
        _ticket60_holdout_source(archives, selected.symbol) if selected else None
    )
    if (
        selected is None
        or selected.eligibility != "eligible"
        or view.selection is None
        or view.selection.id != selection_id
        or view.qualification_track != qualification_track
        or resolved_ids != evidence_identities
        or current_source != source
        or not store._connection.in_transaction
    ):
        raise HTTPException(
            status_code=409,
            detail="Search or source metadata changed before handoff could be persisted.",
        )


def _assess_candidate_handoff(
    *,
    selection_id: str,
    selection_payload: dict[str, Any],
    selected_candidate: Any,
    search_family_identity: str,
    resolved_evidence_identities: dict[str, str],
    lifecycle: Any,
    source: dict[str, str] | None,
):
    """Share the read-only eligibility policy between candidate GET and POST."""
    gates = (
        selected_candidate.get("gates", [])
        if isinstance(selected_candidate, dict)
        else selected_candidate.gates
    )
    gate_state = {
        str(gate["id"] if isinstance(gate, dict) else gate.id): (
            gate["state"] if isinstance(gate, dict) else gate.state
        )
        == "passed"
        for gate in gates
    }
    invariant_gates = (
        {
            str(gate["id"] if isinstance(gate, dict) else gate.id): (
                gate["state"] if isinstance(gate, dict) else gate.state
            )
            == "passed"
            for gate in gates
            if any(
                term in f"{gate.get('id', '')} {gate.get('label', '')}".lower()
                for term in ("invariant", "accounting", "reconciliation")
            )
        }
        if gates and isinstance(gates[0], dict)
        else {
            gate.id: gate.state == "passed"
            for gate in gates
            if any(
                term in f"{gate.id} {gate.label}".lower()
                for term in ("invariant", "accounting", "reconciliation")
            )
        }
    )
    panel_gates = (
        {
            str(gate["id"] if isinstance(gate, dict) else gate.id): (
                gate["state"] if isinstance(gate, dict) else gate.state
            )
            == "passed"
            for gate in gates
            if any(
                term in f"{gate.get('id', '')} {gate.get('label', '')}".lower()
                for term in ("panel", "regime", "coverage")
            )
        }
        if gates and isinstance(gates[0], dict)
        else {
            gate.id: gate.state == "passed"
            for gate in gates
            if any(
                term in f"{gate.id} {gate.label}".lower()
                for term in ("panel", "regime", "coverage")
            )
        }
    )
    candidate_ref = selection_payload.get("candidate")
    selected_payload = {
        **(candidate_ref if isinstance(candidate_ref, dict) else {}),
        "configuration_identity": (
            selected_candidate.get("configuration_identity")
            if isinstance(selected_candidate, dict)
            else selected_candidate.configuration_identity
        ),
        "eligibility": (
            selected_candidate.get("eligibility")
            if isinstance(selected_candidate, dict)
            else selected_candidate.eligibility
        ),
        "result_id": candidate_ref.get("result_id")
        if isinstance(candidate_ref, dict)
        else None,
    }
    holdout_state = {
        "authoritative": bool(lifecycle.exposure_snapshot_id),
        "source_metadata_verified": source is not None,
        "available": bool(source and lifecycle.available),
        "consumed": lifecycle.state == "CONSUMED",
        "exposure_outcome": "UNSEEN"
        if lifecycle.state == "UNSEEN"
        else lifecycle.state,
        "family_identity": lifecycle.family_id,
        "candidate_identity": lifecycle.candidate_id,
        "exposure_snapshot_id": lifecycle.exposure_snapshot_id,
    }
    if source is not None:
        holdout_state.update(
            {
                **source,
                "symbol": selected_candidate.get("symbol")
                if isinstance(selected_candidate, dict)
                else selected_candidate.symbol,
                "start": TICKET118_DEVELOPMENT_END.isoformat(),
                "end_exclusive": TICKET118_SOURCE_END.isoformat(),
            }
        )
    return assess_candidate_handoff(
        selection={
            "id": selection_id,
            "candidate": candidate_ref,
            "search_family_identity": search_family_identity,
            "evidence_identities": selection_payload.get("evidence_identities"),
        },
        selected_candidate=selected_payload,
        evidence_identities=selection_payload.get("evidence_identities") or {},
        resolved_evidence_identities=resolved_evidence_identities,
        panel_coverage={"complete": bool(panel_gates) and all(panel_gates.values())},
        invariant_gates=invariant_gates,
        hard_gates=gate_state,
        holdout_state=holdout_state,
    )


def _ticket60_bound_benchmark(
    store: SqliteStudioRunStore,
    project: ResearchProject,
    selection: ResearchDataSelection,
) -> list[Any] | None:
    benchmark_selection = _project_benchmark_selection(project, store)
    if benchmark_selection is None:
        return None
    configuration = (
        store.get_configuration(project.references.configuration)
        if project.references.configuration
        else None
    )
    if configuration is None or configuration.project_id != project.id:
        return None
    try:
        expected = project_benchmark_expectations(configuration.effective, selection)
        errors = benchmark_registry.benchmark_selection_admission_errors(
            benchmark_selection,
            artifacts=store.list_benchmark_artifacts(project.id),
            jobs=store.list_benchmark_jobs(project.id),
            expected=expected,
        )
    except ValueError:
        return None
    if errors:
        return None
    artifact_refs = set(benchmark_selection.artifact_ids)
    artifacts = [
        artifact
        for artifact in store.list_benchmark_artifacts(project.id)
        if (
            artifact.artifact_id in artifact_refs
            or artifact.identity.cache_key in artifact_refs
        )
    ]
    return artifacts or None


def _require_candidate_decision_search_job(
    project: ResearchProject,
    store: SqliteStudioRunStore,
) -> ResearchSearchJob:
    """Resolve the exact completed Search job bound to a completed project.

    Project lifecycle is operator-managed workflow bookkeeping; `completed`
    does not establish that the referenced Search job finished or qualifies.
    """
    if project.lifecycle_state != "completed":
        raise HTTPException(
            status_code=409,
            detail="Candidate decisions require project lifecycle state 'completed'.",
        )
    search_job_id = project.references.search
    if not search_job_id:
        raise HTTPException(
            status_code=409,
            detail="Candidate decisions require an exact project-bound Search job ID.",
        )
    job = store.get_research_search_job(search_job_id)
    if job is None:
        raise HTTPException(
            status_code=409,
            detail="The project's bound Search job is unavailable.",
        )
    if job.id != search_job_id:
        raise HTTPException(
            status_code=409,
            detail="Resolved Search job does not match the project's bound Search job ID.",
        )
    if job.project_id != project.id or job.identity.project != project.id:
        raise HTTPException(
            status_code=409,
            detail="The project's bound Search job must belong to the same project.",
        )
    if job.status != "COMPLETED":
        raise HTTPException(
            status_code=409,
            detail="Candidate decisions require the project's bound Search job to be COMPLETED.",
        )
    return job


@app.post(
    "/api/studio/research/projects/{project_id}/candidates/decision",
    response_model=ResearchCandidateSelectionRecord,
)
def record_research_candidate_decision(
    project_id: str,
    body: ResearchCandidateDecisionRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    archives: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> ResearchCandidateSelectionRecord:
    """Record one eligible candidate from the exact completed project Search.

    The manually managed project lifecycle is not a substitute for completed,
    identity-bound Search evidence. The candidate view and atomic revalidation
    below establish that the exact requested candidate remains eligible.
    """
    with _PROJECT_MUTATION_LOCK:
        project = _project_or_404(project_id, store)
        if project.references.candidate:
            existing = store.get_candidate_decision(
                project_id, project.references.candidate
            )
            if existing is not None and body.expected_revision + 1 == project.revision:
                payload = existing["payload"]
                if (
                    payload.get("candidate") == body.candidate.model_dump(mode="json")
                    and payload.get("rationale") == body.rationale.strip()
                    and payload.get("qualification_track") == body.qualification_track
                    and payload.get("qualification_policy_id")
                    == body.qualification_policy_id
                ):
                    return ResearchCandidateSelectionRecord.model_validate(
                        {
                            "id": existing["decision_id"],
                            "recorded_at": existing["created_at"],
                            **payload,
                        }
                    )
            raise HTTPException(
                status_code=409, detail="A candidate decision is already recorded."
            )
        if body.expected_revision != project.revision:
            raise HTTPException(status_code=409, detail="Stale project revision.")
        bound_search_job = _require_candidate_decision_search_job(project, store)
        if body.candidate.job_id != bound_search_job.id:
            raise HTTPException(
                status_code=409,
                detail="The candidate must reference the project's exact bound Search job.",
            )
        view = get_research_candidate_decision_view(
            project_id,
            store=store,
            archives=archives,
            holdout_store=None,
            qualification_track=body.qualification_track,
        )
        requested = body.candidate.model_dump(mode="json")
        selected = next(
            (
                row
                for row in view.candidates
                if row.candidate.model_dump(mode="json") == requested
            ),
            None,
        )
        if selected is None or selected.eligibility != "eligible":
            raise HTTPException(
                status_code=409,
                detail="The exact candidate does not pass all backend prerequisites.",
            )
        rationale = body.rationale.strip()
        if not rationale:
            raise HTTPException(
                status_code=422, detail="A decision rationale is required."
            )
        payload = {
            "candidate": requested,
            "qualification_track": body.qualification_track,
            "qualification_policy_id": body.qualification_policy_id,
            "rationale": rationale,
            "ranking_policy_identity": view.ranking_policy["identity"],
            "evidence_identities": {
                **view.evidence_identities,
                **selected.evidence_identities,
            },
            "alternatives": [
                {
                    "candidate": row.candidate.model_dump(mode="json"),
                    "eligibility": row.eligibility,
                    "reasons": row.eligibility_reasons,
                }
                for row in view.candidates
            ],
            "complete_family_snapshot_identity": view.evidence_identities[
                "complete_family_snapshot"
            ],
            "complete_family_snapshot": [
                row.model_dump(mode="json") for row in view.candidates
            ],
        }
        decision_id = content_identity(
            "research-candidate-decision/v2", {"project_id": project_id, **payload}
        )
        try:
            updated = apply_project_update(
                project,
                ResearchProjectUpdateRequest(
                    expected_revision=body.expected_revision,
                    lifecycle_state="candidate_selected",
                    references=project.references.model_copy(
                        update={"candidate": decision_id}
                    ),
                ),
                now=datetime.now(timezone.utc),
            )
            stored = store.bind_candidate_decision_atomic(
                updated,
                decision_id,
                payload,
                expected_revision=body.expected_revision,
                precommit_revalidate=lambda: _revalidate_candidate_selection_snapshot(
                    project_id=project_id,
                    requested=requested,
                    payload=payload,
                    store=store,
                    archives=archives,
                ),
            )
        except (
            StaleProjectRevisionError,
            ProjectRevisionConflictError,
            ImmutableResearchRecordConflictError,
            ValueError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ResearchCandidateSelectionRecord.model_validate(
        {
            "id": stored["decision_id"],
            "recorded_at": stored["created_at"],
            **stored["payload"],
        }
    )


@app.post(
    "/api/studio/research/projects/{project_id}/candidates/handoff",
    response_model=ResearchCandidateHandoffManifest,
)
def prepare_research_candidate_handoff(
    project_id: str,
    body: ResearchCandidateHandoffRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    archives: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
    holdout_store: SQLiteHoldoutPackageStore | None = Depends(
        candidate_holdout_package_store
    ),
) -> ResearchCandidateHandoffManifest:
    """Persist a preparation-only handoff after fresh evidence/lifecycle checks."""
    project = _project_or_404(project_id, store)
    if (
        project.references.candidate == body.selection_id
        and project.lifecycle_state == "handed_off"
    ):
        for existing in _read_ticket60_immutable(
            lambda: store.list_candidate_handoffs(project_id)
        ):
            if existing["payload"].get("decision_id") != body.selection_id:
                continue
            if body.expected_revision + 1 != project.revision:
                raise HTTPException(status_code=409, detail="Stale project revision.")
            manifest = existing["payload"].get("manifest") or {}
            return ResearchCandidateHandoffManifest(
                id=existing["handoff_id"],
                content_identity=manifest["content_identity"],
                prepared_at=manifest["prepared_at"],
                selection_id=body.selection_id,
                immutable=True,
            )
    if body.expected_revision != project.revision:
        raise HTTPException(status_code=409, detail="Stale project revision.")
    if project.references.candidate != body.selection_id:
        raise HTTPException(
            status_code=409,
            detail="The handoff selection does not match the project's immutable candidate decision.",
        )
    decision = _read_ticket60_immutable(
        lambda: store.get_candidate_decision(project_id, body.selection_id)
    )
    if decision is None:
        raise HTTPException(
            status_code=409, detail="The bound candidate decision record is missing."
        )
    qualification_track = decision["payload"].get("qualification_track")
    if (
        qualification_track not in {"symbol_specific", "cross_symbol_generalization"}
        or decision["payload"].get("qualification_policy_id") != QUALIFICATION_POLICY_ID
    ):
        raise HTTPException(
            status_code=409,
            detail="The candidate decision has no current qualification policy identity.",
        )
    # Re-resolve the complete backend evidence immediately before preparation.
    view = get_research_candidate_decision_view(
        project_id,
        store=store,
        archives=archives,
        holdout_store=holdout_store,
        qualification_track=cast(
            Literal["symbol_specific", "cross_symbol_generalization"],
            qualification_track,
        ),
    )
    selection = decision["payload"]
    selected_ref = selection.get("candidate")
    selected = next(
        (
            row
            for row in view.candidates
            if row.candidate.model_dump(mode="json") == selected_ref
        ),
        None,
    )
    if selected is None or selected.eligibility != "eligible":
        raise HTTPException(
            status_code=409,
            detail="The selected candidate is no longer backend-eligible.",
        )
    resolved_ids = {
        **view.evidence_identities,
        **selected.evidence_identities,
    }
    frozen_ids = selection.get("evidence_identities")
    if not isinstance(frozen_ids, dict) or frozen_ids != resolved_ids:
        raise HTTPException(
            status_code=409,
            detail="Selection evidence identities are stale or incomplete.",
        )
    required = {
        "search_family",
        "candidate_result",
        "candidate_configuration",
        "benchmark",
        "walk_forward",
        "panel_regime",
        "adverse_execution",
        "invariants",
        "gates",
        "multiple_testing",
    }
    if required - set(resolved_ids) or any(
        not resolved_ids.get(key) for key in required
    ):
        raise HTTPException(
            status_code=409,
            detail="Exact required handoff artifact identities are unavailable.",
        )

    source = _ticket60_holdout_source(archives, selected.symbol)
    if source is None:
        raise HTTPException(
            status_code=409,
            detail="Exact strict verified locked-holdout source range is unavailable.",
        )
    holdout_start, holdout_end = TICKET118_DEVELOPMENT_END, TICKET118_SOURCE_END
    with locked_project_holdout_lifecycle(
        project=project,
        decision_record=decision,
        holdout_store=holdout_store,
        source_system="binance-spot-official",
        source_lineage=f"binance-spot-official:{selected.symbol}",
        symbol=selected.symbol,
        start=holdout_start,
        end_exclusive=holdout_end,
        available_dataset_identity=source["dataset_identity"],
        available_range_identity=source["range_identity"],
    ) as lifecycle:
        if lifecycle.state != "UNSEEN" or not lifecycle.available:
            raise HTTPException(
                status_code=409,
                detail="Locked holdout is not authoritatively UNSEEN and available: "
                + "; ".join(lifecycle.reasons),
            )
        holdout_state = {
            "authoritative": True,
            "source_metadata_verified": True,
            "available": lifecycle.available,
            "consumed": False,
            "exposure_outcome": lifecycle.state,
            "family_identity": lifecycle.family_id,
            "candidate_identity": lifecycle.candidate_id,
            "exposure_snapshot_id": lifecycle.exposure_snapshot_id,
            "source_system": source["source_system"],
            "source_lineage": source["source_lineage"],
            "symbol": selected.symbol,
            "start": holdout_start.isoformat(),
            "end_exclusive": holdout_end.isoformat(),
            "dataset_identity": source["dataset_identity"],
            "range_identity": source["range_identity"],
        }
        eligibility = _assess_candidate_handoff(
            selection_id=body.selection_id,
            selection_payload=selection,
            selected_candidate=selected,
            search_family_identity=view.search_family_identity,
            resolved_evidence_identities=resolved_ids,
            lifecycle=lifecycle,
            source=source,
        )
        if not eligibility.preparation_eligible or eligibility.manifest is None:
            raise HTTPException(
                status_code=409, detail="; ".join(eligibility.preparation_blockers)
            )
        manifest = eligibility.manifest
        if _ticket60_holdout_source(archives, selected.symbol) != source:
            raise HTTPException(
                status_code=409,
                detail="Verified holdout source metadata changed during preparation.",
            )
        payload = {
            "decision_id": body.selection_id,
            "preparation_only": True,
            "manifest": {
                "schema": manifest.schema,
                "manifest_id": manifest.manifest_id,
                "content_identity": manifest.content_identity,
                "prepared_at": manifest.prepared_at,
                "preparation_only": manifest.preparation_only,
                "runtime_authority": manifest.runtime_authority,
                "payload": manifest_payload(manifest),
            },
            "artifact_identities": dict(resolved_ids),
            "holdout_metadata": {
                key: value
                for key, value in holdout_state.items()
                if key not in {"available", "sealed", "consumed"}
            },
        }
        try:
            updated = apply_project_update(
                project,
                ResearchProjectUpdateRequest(
                    expected_revision=body.expected_revision,
                    lifecycle_state="handed_off",
                ),
                now=datetime.now(timezone.utc),
            )
            stored = store.bind_candidate_handoff_atomic(
                updated,
                manifest.manifest_id,
                payload,
                expected_revision=body.expected_revision,
                precommit_revalidate=lambda: _revalidate_candidate_handoff_snapshot(
                    project_id=project_id,
                    selection_id=body.selection_id,
                    selected_candidate=selected,
                    evidence_identities=resolved_ids,
                    source=source,
                    qualification_track=str(selection.get("qualification_track") or ""),
                    store=store,
                    archives=archives,
                    holdout_store=holdout_store,
                ),
            )
        except (
            StaleProjectRevisionError,
            ProjectRevisionConflictError,
            ImmutableResearchRecordConflictError,
            ValueError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ResearchCandidateHandoffManifest(
        id=stored["handoff_id"],
        content_identity=manifest.content_identity,
        prepared_at=manifest.prepared_at,
        selection_id=body.selection_id,
        immutable=True,
    )


def _ticket60_holdout_source(
    archives: StudioProductionPanelRepository,
    symbol: str,
) -> dict[str, str] | None:
    """Resolve an exact, local, checksum-verified source interval without network access."""
    if not (archives.root / "index.json").is_file():
        return None
    try:
        inventory = production_archive_inventory(
            archives.root,
            symbol=symbol,
            start=TICKET118_DEVELOPMENT_END,
            end_exclusive=TICKET118_SOURCE_END,
        )
    except (OSError, ValueError, ArchiveInventoryError):
        return None
    if inventory.get("metadata_state") != "current":
        return None
    row = next(
        (
            item
            for item in inventory.get("datasets", [])
            if item.get("symbol") == symbol
        ),
        None,
    )
    if not isinstance(row, dict) or row.get("metadata_state") != "current":
        return None
    start = TICKET118_DEVELOPMENT_END.isoformat()
    end = TICKET118_SOURCE_END.isoformat()
    start_dt = TICKET118_DEVELOPMENT_END
    end_dt = TICKET118_SOURCE_END
    matched = None
    for item in row.get("verified_ranges", []):
        try:
            range_start = datetime.fromisoformat(
                str(item["start"]).replace("Z", "+00:00")
            )
            range_end = datetime.fromisoformat(str(item["end"]).replace("Z", "+00:00"))
        except (KeyError, TypeError, ValueError):
            continue
        if range_start.tzinfo is None or range_end.tzinfo is None:
            continue
        if range_start.astimezone(
            timezone.utc
        ) <= start_dt and end_dt <= range_end.astimezone(timezone.utc):
            matched = item
            break
    if matched is None:
        return None
    inventory_identity = inventory.get("inventory_identity")
    dataset_identity = row.get("dataset_identity")
    matched_identity = matched.get("identity")
    if not all(
        isinstance(value, str) and value.strip()
        for value in (inventory_identity, dataset_identity, matched_identity)
    ):
        return None
    holdout_months = _ticket60_months(start_dt, end_dt)
    pending = {str(value) for value in row.get("pending_partitions", [])}
    if holdout_months & pending:
        return None
    for finding in row.get("quality_findings", []):
        if not isinstance(finding, str):
            return None
        prefix, separator, detail = finding.partition(":")
        if (
            len(prefix) == 7
            and prefix[:4].isdigit()
            and prefix[5:7].isdigit()
            and prefix[4] == "-"
        ):
            if prefix in holdout_months:
                return None
            continue
        marker = "source coverage: known gap "
        if finding.startswith(marker):
            try:
                gap_date = datetime.fromisoformat(finding[len(marker) :]).date()
            except ValueError:
                return None
            if start_dt.date() <= gap_date < end_dt.date():
                return None
            continue
        # An unscoped quality finding cannot be proven irrelevant to the
        # requested source interval.
        return None
    exact_range_identity = content_identity(
        "ticket60-verified-source-range/v1",
        {
            "inventory_identity": inventory_identity,
            "dataset_identity": dataset_identity,
            "enclosing_range_identity": matched_identity,
            "start": start,
            "end_exclusive": end,
        },
    )
    return {
        "source_system": "binance-spot-official",
        "source_lineage": f"binance-spot-official:{symbol}",
        "dataset_identity": dataset_identity,
        "range_identity": exact_range_identity,
    }


def _ticket60_months(start: datetime, end_exclusive: datetime) -> set[str]:
    cursor = start.date().replace(day=1)
    months: set[str] = set()
    while cursor < end_exclusive.date():
        months.add(cursor.strftime("%Y-%m"))
        cursor = cursor.replace(
            year=cursor.year + (cursor.month == 12),
            month=1 if cursor.month == 12 else cursor.month + 1,
        )
    return months


@app.post(
    "/api/studio/research/projects/{project_id}/results/"
    "search-jobs/{job_id}/trials/{ordinal}/robustness-job",
    response_model=ResearchCandidateEvidence,
    status_code=202,
)
def submit_research_candidate_robustness_job(
    project_id: str,
    job_id: str,
    ordinal: int,
    result_id: str | None = None,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    archives: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
    qualification_track: Literal[
        "symbol_specific", "cross_symbol_generalization"
    ] = "symbol_specific",
) -> ResearchCandidateEvidence:
    try:
        selected, bound, error = _resolve_candidate_panel_binding(
            project_id,
            job_id,
            ordinal,
            result_id,
            store,
            archives,
            qualification_track,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ResultIdentityMismatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except StaleResultError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    if bound is None:
        raise HTTPException(status_code=409, detail=error)
    if bound.calendar_readiness.status != "ready":
        raise HTTPException(
            status_code=409,
            detail=bound.calendar_readiness.model_dump(mode="json"),
        )
    resolved = resolve_panel_robustness_request(
        bound.request,
        cast(dict[str, Any], archives.get(refresh=False)),
        candidate_calendar=True,
    )
    normalized_request = request_with_admitted_assets(bound.request, resolved)
    job = _create_or_reuse_panel_robustness_job(
        normalized_request, bound.identity, store
    )
    return compose_candidate_evidence(
        result_id=selected.result_id,
        project_id=project_id,
        job_id=job_id,
        candidate_ordinal=ordinal,
        binding=bound.binding,
        calendar_readiness=bound.calendar_readiness,
        binding_error=None,
        panel_cache_key=bound.identity.cache_key,
        job=job,
    )


@app.get(
    "/api/studio/research/projects/{project_id}/results/"
    "search-jobs/{job_id}/trials/{ordinal}/sections/grid_and_trades/bars",
    response_model=ResearchGridTradeBarsResponse,
    responses=research_api_error_responses(404, 409, 410, 422, 500),
)
def get_research_grid_trade_bars(
    project_id: str,
    job_id: str,
    ordinal: int,
    start_bar: int = Query(ge=0),
    end_bar: int = Query(ge=0),
    result_id: str | None = None,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchGridTradeBarsResponse:
    try:
        return build_search_trial_bar_range(
            project_id,
            job_id,
            ordinal,
            start_bar,
            end_bar,
            store,
            expected_result_id=result_id,
        )
    except ValueError as exc:
        raise _research_api_error("invalid_result_range", exc) from exc
    except KeyError as exc:
        raise _research_api_error("result_not_found", exc) from exc
    except ResultIdentityMismatchError as exc:
        raise _research_api_error("result_identity_mismatch", exc) from exc
    except ResultArtifactIntegrityError as exc:
        raise _research_api_error("result_integrity_failure", exc) from exc
    except StaleResultError as exc:
        raise _research_api_error("stale_result", exc) from exc


@app.get(
    "/api/studio/research/projects/{project_id}/results/benchmark-jobs/{job_id}",
    response_model=ResearchSelectedResult,
    responses=research_api_error_responses(404, 409, 410),
)
def get_research_benchmark_result(
    project_id: str,
    job_id: str,
    artifact_id: str | None = None,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchSelectedResult:
    try:
        return build_benchmark_result(
            project_id,
            job_id,
            store,
            expected_artifact_id=artifact_id,
        )
    except KeyError as exc:
        raise _research_api_error("result_not_found", exc) from exc
    except ResultIdentityMismatchError as exc:
        raise _research_api_error("result_identity_mismatch", exc) from exc
    except StaleResultError as exc:
        raise _research_api_error("stale_result", exc) from exc


def _symbol_state(entry: dict[str, Any]) -> str:
    """Derive the single backend-owned text state for a chooser symbol."""
    if entry["readiness"] == "blocked" or entry["validation"]["status"] == "blocked":
        return "blocked"
    if (
        entry["validation"]["status"] == "not_downloaded"
        or not entry["analysis_ranges"]
    ):
        return "not_downloaded"
    if entry["pending_partition_months"] or entry["validation"]["status"] == "partial":
        return "partially_downloaded"
    return "available_locally"


@app.get(
    "/api/studio/research/projects/{project_id}/data-workspace",
    response_model=ResearchDataWorkspace,
)
def get_project_data_workspace(
    project_id: str,
    symbol: str | None = None,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> ResearchDataWorkspace:
    """Compose the project-scoped Data screen from existing backend authority."""
    project = store.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Research project not found")
    browser = _guard(DatasetAnalysisService(repository.root).datasets)
    normalized_symbol = symbol.upper() if symbol else None
    browser_datasets = [
        StudioDatasetBrowserEntry.model_validate(item) for item in browser["datasets"]
    ]
    if normalized_symbol and not any(
        item.symbol == normalized_symbol for item in browser_datasets
    ):
        raise HTTPException(
            status_code=404, detail=f"EUR symbol not found: {normalized_symbol}"
        )
    visible_datasets = [
        item
        for item in browser_datasets
        if normalized_symbol is None or item.symbol == normalized_symbol
    ]
    symbols = [
        ResearchDataWorkspaceSymbol(
            symbol=item.symbol,
            quote_asset=item.quote_asset,
            interval=item.interval,
            analysis_readiness=(
                "blocked"
                if item.validation.status == "blocked"
                else "ready"
                if item.analysis_ranges
                else "unavailable"
            ),
            strict_replay_readiness=(
                "blocked"
                if item.validation.status == "blocked"
                else "ready"
                if item.verified_ranges
                else "pending"
                if item.analysis_ranges or item.pending_partition_months
                else "unavailable"
            ),
            state=cast(
                Literal[
                    "available_locally",
                    "partially_downloaded",
                    "not_downloaded",
                    "blocked",
                ],
                _symbol_state(item.model_dump()),
            ),
            pending_partition_months=item.pending_partition_months,
        )
        for item in browser_datasets
    ]
    selection: ResearchDataSelection | None = None
    if project.references.data:
        selection = store.get_data_selection(project.references.data)
        if selection is None or selection.project_id != project.id:
            raise HTTPException(
                status_code=409,
                detail=(
                    "The project's bound data selection is unavailable or does "
                    "not belong to this project. Rebind a verified data range."
                ),
            )
    acquisitions = [
        job
        for job in store.list_archive_jobs()
        if normalized_symbol is None
        or job.scope == "all"
        or job.symbol == normalized_symbol
    ]
    selected_blockers = (
        list(visible_datasets[0].blocking_reasons)
        if normalized_symbol and visible_datasets
        else list(browser["blocking_reasons"])
    )
    archive_status = browser["status"]
    selected_symbol = next(
        (item for item in symbols if item.symbol == normalized_symbol), None
    )
    if selected_symbol is not None:
        archive_status = (
            "blocked"
            if selected_symbol.state == "blocked"
            else "ready"
            if selected_symbol.state == "available_locally"
            else "pending"
        )
    return ResearchDataWorkspace(
        project=project,
        archive_id=browser["archive_id"],
        archive_status=archive_status,
        retrieved_at=browser["retrieved_at"],
        symbols=symbols,
        datasets=visible_datasets,
        acquisitions=acquisitions,
        selection=selection,
        blocking_reasons=selected_blockers,
        replay_range_suggestions=[
            suggestion
            for dataset in visible_datasets
            for suggestion in replay_range_suggestions(dataset)
        ],
        selected_replay_bar_limit=MAX_SUPPORTED_SELECTED_REPLAY_BARS,
        parameter_search_bar_limit=MAX_SUPPORTED_SEARCH_BARS,
    )


@app.get(
    "/api/studio/research/projects/{project_id}/data-selection",
    response_model=ResearchDataSelection,
)
def get_project_data_selection(
    project_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchDataSelection:
    """Return the durable data selection currently bound to the project."""
    project = store.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Research project not found")
    if not project.references.data:
        raise HTTPException(
            status_code=404, detail="No data selection is bound to this project"
        )
    selection = store.get_data_selection(project.references.data)
    if selection is None or selection.project_id != project.id:
        raise HTTPException(
            status_code=409,
            detail=(
                "The project's bound data selection is unavailable or does not "
                "belong to this project. Rebind a verified data range."
            ),
        )
    return selection


@app.post(
    "/api/studio/research/projects/{project_id}/data-selection",
    response_model=ResearchDataSelectionBindResponse,
    status_code=201,
)
def bind_project_data_selection(
    project_id: str,
    body: ResearchDataSelectionBindRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> ResearchDataSelectionBindResponse:
    """Atomically bind one backend-verified strict range to the project.

    Fails closed: a stale ``expected_revision`` (409), a descriptive-only range
    (400), an identity mismatch (400), or a range that is not strict-replay
    admitted (400) neither creates a selection record nor mutates the project.
    A rebind that changes the bound data identity creates a new revision and
    explicitly stales dependent drafts while preserving completed results.
    """
    with _PROJECT_MUTATION_LOCK:
        project = store.get_project(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="Research project not found")
        if body.expected_revision != project.revision:
            raise HTTPException(
                status_code=409,
                detail=str(
                    StaleProjectRevisionError(body.expected_revision, project.revision)
                ),
            )
        if body.role == "descriptive":
            raise HTTPException(
                status_code=400,
                detail=(
                    "This range is descriptive-only and cannot be admitted for "
                    "strict replay. Choose a verified range or repair the "
                    "missing data."
                ),
            )
        panel = _guard(repository.get)
        browser = _guard(DatasetAnalysisService(repository.root).datasets)
        symbol = body.symbol.upper()
        entry = next(
            (item for item in browser["datasets"] if item["symbol"] == symbol),
            None,
        )
        resolved = _guard(
            resolve_gridlab_dataset_selection,
            browser,
            panel,
            symbol,
            body.start,
            body.end,
            strict_replay=True,
            dataset_identity=body.dataset_identity,
            range_identity=body.range_identity,
        )
        if entry is None:
            raise HTTPException(
                status_code=400,
                detail=f"{symbol} is not available in the synchronized archive",
            )
        now = datetime.now(timezone.utc)
        if resolved.dataset is None or resolved.selected_range is None:
            raise HTTPException(
                status_code=400,
                detail="the selected range has no verified activation observation",
            )
        activation_timestamp, activation_price = _guard(
            load_production_activation_observation,
            repository.root,
            resolved.dataset.dataset_id,
            resolved.selected_range.start,
            resolved.selected_range.end,
        )
        typed_entry = StudioDatasetBrowserEntry.model_validate(entry)
        selection = build_data_selection(
            project,
            resolved,
            typed_entry,
            role=body.role,
            project_revision=project.revision + 1,
            now=now,
            activation_price=activation_price,
            activation_timestamp=activation_timestamp,
        )
        updated_project, staled = bind_data_selection(project, selection, now=now)
        selection = selection.model_copy(update={"staled_dependencies": staled})
        try:
            store.bind_data_selection_atomic(
                selection,
                updated_project,
                expected_revision=body.expected_revision,
            )
        except ProjectRevisionConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ResearchDataSelectionBindResponse(
        project=updated_project,
        selection=selection,
        staled_dependencies=list(staled),
    )


@app.post("/api/studio/research/jobs", response_model=ResearchJob, status_code=202)
def create_research_job(
    body: ResearchJobRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> ResearchJob:
    """Create a durable job; execution belongs to the local research service."""
    now = datetime.now(timezone.utc)
    identity = identity_for(body)
    job = ResearchJob(
        id=str(uuid4()),
        status="QUEUED",
        created_at=now,
        updated_at=now,
        progress=0,
        phase="QUEUED",
        request=body,
        identity=identity,
    )
    store.save_job(job)
    _dispatch_heavy_job("research", job.id, store.database)
    return store.attach_heavy_job_capacity(job, "research")


@app.get("/api/studio/research/jobs", response_model=list[ResearchJob])
def list_research_jobs(
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> list[ResearchJob]:
    return store.list_jobs()


@app.get("/api/studio/research/jobs/{job_id}", response_model=ResearchJob)
def get_research_job(
    job_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> ResearchJob:
    job = store.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Research job not found")
    return job


@app.post("/api/studio/research/jobs/{job_id}/cancel", response_model=ResearchJob)
def cancel_research_job(
    job_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> ResearchJob:
    job = store.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Research job not found")
    if job.status in {"COMPLETED", "CANCELLED"}:
        return job
    cancelled = job.model_copy(
        update={
            "status": "CANCELLED",
            "phase": "CANCELLED",
            "updated_at": datetime.now(timezone.utc),
            "checkpoint": "cancelled",
        }
    )
    store.save_job(cancelled)
    store.cancel_heavy_job(job_id)
    return cancelled


@app.post(
    "/api/studio/panel-robustness/jobs",
    response_model=PanelRobustnessJob,
    status_code=202,
)
def create_panel_robustness_job(
    body: PanelRobustnessJobRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    archives: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> PanelRobustnessJob:
    if body.candidate_binding is not None:
        raise HTTPException(
            status_code=400,
            detail="candidate bindings are assigned only by the Results backend",
        )
    resolved = resolve_panel_robustness_request(
        body, cast(dict[str, Any], archives.get(refresh=False))
    )
    identity = panel_robustness_identity_for(resolved)
    normalized_body = request_with_admitted_assets(body, resolved)
    return _create_or_reuse_panel_robustness_job(normalized_body, identity, store)


def _create_or_reuse_panel_robustness_job(
    body: PanelRobustnessJobRequest,
    identity: PanelRobustnessJobIdentity,
    store: SqliteStudioRunStore,
) -> PanelRobustnessJob:
    now = datetime.now(timezone.utc)
    dispatch_job_id: str | None = None
    with _JOB_CREATION_LOCK:
        existing = store.latest_panel_robustness_job_by_cache_key(identity.cache_key)
        if (
            existing is not None
            and existing.status in _JOB_RESUME_ELIGIBLE_STATUSES["panel_robustness"]
        ):
            if existing.status != "RESUMABLE":
                return _materialize_panel_robustness_job(existing)
            queued = store.queue_panel_robustness_retry(existing.id)
            if queued is not None and queued.status == "QUEUED":
                existing = queued
                dispatch_job_id = queued.id
            elif queued is not None and queued.status != "FAILED":
                return _materialize_panel_robustness_job(queued)
        if (
            existing is not None
            and dispatch_job_id is None
            and existing.status == "COMPLETED"
            and existing.result is not None
        ):
            cached = PanelRobustnessJob(
                id=str(uuid4()),
                status="COMPLETED",
                created_at=now,
                updated_at=now,
                started_at=now,
                completed_at=now,
                elapsed_seconds=0,
                progress=100,
                phase="CACHED",
                checkpoint="cached-result",
                worker_history=[{"phase": "CACHED", "checkpoint": "cached-result"}],
                request=body,
                identity=identity,
                cache_hit=True,
                cached_from_job_id=existing.id,
                result=existing.result,
            )
            store.save_panel_robustness_job(cached)
            return cached
        if dispatch_job_id is None:
            job = PanelRobustnessJob(
                id=str(uuid4()),
                status="QUEUED",
                created_at=now,
                updated_at=now,
                progress=0,
                phase="QUEUED",
                request=body,
                identity=identity,
            )
            store.save_panel_robustness_job(job)
            dispatch_job_id = job.id
    _dispatch_heavy_job("panel_robustness", dispatch_job_id, store.database)
    dispatched = store.get_panel_robustness_job(dispatch_job_id)
    if dispatched is None:
        raise RuntimeError("panel robustness job disappeared after admission")
    return _materialize_panel_robustness_job(dispatched)


@app.get("/api/studio/panel-robustness/jobs", response_model=list[PanelRobustnessJob])
def list_panel_robustness_jobs(
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> list[PanelRobustnessJob]:
    return [
        _materialize_panel_robustness_job(job)
        for job in store.list_panel_robustness_jobs()
    ]


@app.get(
    "/api/studio/panel-robustness/jobs/{job_id}",
    response_model=PanelRobustnessJob,
)
def get_panel_robustness_job(
    job_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> PanelRobustnessJob:
    job = store.get_panel_robustness_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Panel robustness job not found")
    return _materialize_panel_robustness_job(job)


@app.post(
    "/api/studio/panel-robustness/jobs/{job_id}/cancel",
    response_model=PanelRobustnessJob,
)
def cancel_panel_robustness_job(
    job_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> PanelRobustnessJob:
    cancelled = store.cancel_panel_robustness_job(job_id)
    if cancelled is None:
        raise HTTPException(status_code=404, detail="Panel robustness job not found")
    return _materialize_panel_robustness_job(cancelled)


@app.post(
    "/api/studio/experiments/jobs", response_model=ExperimentsJob, status_code=202
)
def create_experiments_job(
    body: ExperimentsJobRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    datasets: StudioDatasetRepository = Depends(studio_dataset_repository),
    archives: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> ExperimentsJob:
    resolved = _resolve_experiments_request(
        body, dataset_repository=datasets, panel_repository=archives
    )
    identity = experiments_identity_for(resolved)
    budget = performance_budget(resolved)
    now = datetime.now(timezone.utc)
    with _JOB_CREATION_LOCK:
        existing = store.latest_experiments_job_by_cache_key(identity.cache_key)
        if (
            existing is not None
            and existing.status in _JOB_RESUME_ELIGIBLE_STATUSES["experiments"]
        ):
            return _materialize_experiments_job(existing)
        if (
            existing is not None
            and existing.status == "COMPLETED"
            and existing.result is not None
        ):
            cached = ExperimentsJob(
                id=str(uuid4()),
                status="COMPLETED",
                created_at=now,
                updated_at=now,
                started_at=now,
                completed_at=now,
                elapsed_seconds=0,
                progress=100,
                phase="CACHED",
                checkpoint="cached-result",
                worker_history=[{"phase": "CACHED", "checkpoint": "cached-result"}],
                run_kind=body.run_kind,
                request=body,
                identity=identity,
                performance_budget=budget,
                cache_hit=True,
                cached_from_job_id=existing.id,
                result=existing.result,
            )
            store.save_experiments_job(cached)
            return cached
        job = ExperimentsJob(
            id=str(uuid4()),
            status="QUEUED",
            created_at=now,
            updated_at=now,
            progress=0,
            phase="QUEUED",
            run_kind=body.run_kind,
            request=body,
            identity=identity,
            performance_budget=budget,
        )
        store.save_experiments_job(job)
    _dispatch_heavy_job("experiments", job.id, store.database)
    return store.attach_heavy_job_capacity(job, "experiments")


@app.get("/api/studio/experiments/jobs", response_model=list[ExperimentsJob])
def list_experiments_jobs(
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> list[ExperimentsJob]:
    return [
        _materialize_experiments_job(job)
        for job in store.list_experiments_job_summaries()
    ]


@app.get("/api/studio/experiments/jobs/{job_id}", response_model=ExperimentsJob)
def get_experiments_job(
    job_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> ExperimentsJob:
    job = store.get_experiments_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Experiments job not found")
    return _materialize_experiments_job(job)


@app.post("/api/studio/experiments/jobs/{job_id}/cancel", response_model=ExperimentsJob)
def cancel_experiments_job(
    job_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> ExperimentsJob:
    job = store.get_experiments_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Experiments job not found")
    if job.status in {"COMPLETED", "CANCELLED", "FAILED"}:
        return _materialize_experiments_job(job)
    cancelled = _apply_experiments_job_updates(
        job,
        status="CANCELLED",
        phase="CANCELLED",
        checkpoint="cancelled",
        worker_history=[
            *job.worker_history,
            {"phase": "CANCELLED", "checkpoint": "cancelled"},
        ],
    )
    store.save_experiments_job(cancelled)
    store.cancel_heavy_job(job_id)
    return _materialize_experiments_job(cancelled)


@app.post(
    "/api/studio/gridlab/runs/preview",
    response_model=GridLabRunConfigurationEvidence,
)
def preview_gridlab_run_configuration(
    body: GridLabRunRequest,
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> GridLabRunConfigurationEvidence:
    """Backend-owned effective-configuration review, pre-submission.

    Uses the identical default-merge helper the run route uses
    (``build_gridlab_run_configuration_preview`` -> ``_effective_grid_config``),
    so the browser never recreates the merge and preview/execution cannot
    diverge. This performs no dataset I/O and creates no job; it resolves the
    dataset symbol from the same selection path execution uses so the
    preview's ``effective_identity`` matches the identity bound to the
    submitted job and its result.
    """
    configuration = build_gridlab_studio_configuration()
    browser = _guard(DatasetAnalysisService(repository.root).datasets)
    panel = _guard(repository.get)
    selection = _guard(resolve_gridlab_submission_selection, body, browser, panel)
    symbol = selection.dataset.symbol if selection.dataset is not None else None
    dataset = selection.dataset
    return build_gridlab_run_configuration_preview(
        body,
        configuration,
        symbol=symbol,
        base_asset=(dataset.base_asset if dataset is not None else None),
        quote_asset=(dataset.quote_asset if dataset is not None else None),
    )


@app.post("/api/studio/gridlab/runs", response_model=GridLabRunJob, status_code=202)
def create_gridlab_run_job(
    body: GridLabRunRequest,
    store: SqliteStudioRunStore = Depends(studio_run_store),
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
) -> GridLabRunJob:
    configuration = build_gridlab_studio_configuration()
    browser = _guard(DatasetAnalysisService(repository.root).datasets)
    panel = _guard(repository.get)
    selection = _guard(resolve_gridlab_submission_selection, body, browser, panel)
    symbol = selection.dataset.symbol if selection.dataset is not None else None
    dataset = selection.dataset
    identity = build_gridlab_run_job_identity(
        body,
        configuration,
        symbol=symbol,
        base_asset=(dataset.base_asset if dataset is not None else None),
        quote_asset=(dataset.quote_asset if dataset is not None else None),
    )
    now = datetime.now(timezone.utc)
    with _JOB_CREATION_LOCK:
        existing = store.latest_gridlab_run_job_by_cache_key(identity.cache_key)
        if (
            existing is not None
            and existing.status in _JOB_RESUME_ELIGIBLE_STATUSES["gridlab_runs"]
        ):
            return materialize_gridlab_run_job(existing)
        if (
            existing is not None
            and existing.status == "COMPLETED"
            and existing.result is not None
        ):
            cached = GridLabRunJob(
                id=str(uuid4()),
                status="COMPLETED",
                created_at=now,
                updated_at=now,
                started_at=now,
                completed_at=now,
                elapsed_seconds=0,
                progress=100,
                phase="CACHED",
                checkpoint="cached-result",
                worker_history=[{"phase": "CACHED", "checkpoint": "cached-result"}],
                request=body,
                identity=identity,
                cache_hit=True,
                cached_from_job_id=existing.id,
                result=existing.result,
            )
            store.save_gridlab_run_job(cached)
            return cached
        job = GridLabRunJob(
            id=str(uuid4()),
            status="QUEUED",
            created_at=now,
            updated_at=now,
            progress=0,
            phase="QUEUED",
            request=body,
            identity=identity,
        )
        store.save_gridlab_run_job(job)
    _dispatch_heavy_job("gridlab_runs", job.id, store.database)
    return store.attach_heavy_job_capacity(job, "gridlab_runs")


@app.get("/api/studio/gridlab/runs", response_model=list[GridLabRunJob])
def list_gridlab_run_jobs(
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> list[GridLabRunJob]:
    return [
        materialize_gridlab_run_job(job)
        for job in store.list_gridlab_run_job_summaries()
    ]


@app.get("/api/studio/gridlab/runs/{job_id}", response_model=GridLabRunJob)
def get_gridlab_run_job(
    job_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> GridLabRunJob:
    job = store.get_gridlab_run_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Grid Lab run job not found")
    return materialize_gridlab_run_job(job)


@app.post("/api/studio/gridlab/runs/{job_id}/cancel", response_model=GridLabRunJob)
def cancel_gridlab_run_job(
    job_id: str, store: SqliteStudioRunStore = Depends(studio_run_store)
) -> GridLabRunJob:
    job = store.get_gridlab_run_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Grid Lab run job not found")
    if job.status in {"COMPLETED", "CANCELLED", "FAILED"}:
        return materialize_gridlab_run_job(job)
    cancelled = job.model_copy(
        update={
            "status": "CANCELLED",
            "phase": "CANCELLED",
            "updated_at": datetime.now(timezone.utc),
            "checkpoint": "cancelled",
            "worker_history": [
                *job.worker_history,
                {"phase": "CANCELLED", "checkpoint": "cancelled"},
            ],
        }
    )
    store.save_gridlab_run_job(cancelled)
    store.cancel_heavy_job(job_id)
    return materialize_gridlab_run_job(cancelled)


@app.post(
    "/api/studio/backtests/manifested",
    response_model=StudioBacktestRun,
    status_code=201,
)
def create_manifested_studio_backtest(
    body: ManifestedBacktestBody,
    repository: StudioDatasetRepository = Depends(studio_dataset_repository),
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> StudioBacktestRun:
    """Replay one admitted production dataset without any network dependency."""
    request = ExperimentsJobRequest(run_kind="manifested", manifested=body)
    resolved = _resolve_experiments_request(request, dataset_repository=repository)
    run = _make_studio_backtest_run(
        resolved,
        run_id=str(uuid4()),
        created_at=datetime.now(timezone.utc),
    )
    store.save(run)
    return run


@app.post(
    "/api/studio/backtests/production-archive",
    response_model=StudioBacktestRun,
    status_code=201,
)
def create_production_archive_backtest(
    body: ProductionArchiveBacktestBody,
    repository: StudioProductionPanelRepository = Depends(
        studio_production_panel_repository
    ),
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> StudioBacktestRun:
    """Replay one verified local EUR archive snapshot without any network dependency."""
    request = ExperimentsJobRequest(
        run_kind="production_archive", production_archive=body
    )
    resolved = _resolve_experiments_request(request, panel_repository=repository)
    run = _make_studio_backtest_run(
        resolved,
        run_id=str(uuid4()),
        created_at=datetime.now(timezone.utc),
    )
    store.save(run)
    return run


@app.get("/api/studio/backtests/{run_id}", response_model=StudioBacktestRun)
def get_studio_backtest(
    run_id: str,
    store: SqliteStudioRunStore = Depends(studio_run_store),
) -> StudioBacktestRun:
    run = store.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Studio backtest run not found")
    return run


@app.post("/api/grid-preview")
def grid_preview(body: GridPreviewBody) -> dict:
    spec = body.spec.to_spec()
    return _guard(service.compute_grid_levels, spec)


@app.post("/api/report")
def report(body: RunBacktestBody) -> StreamingResponse:
    spec = body.spec.to_spec()
    result = _guard(service.run_backtest, spec, with_report=True, include_trades=True)
    html = result.get("html_report", "<h1>No report</h1>")
    buf = io.BytesIO(html.encode("utf-8"))
    fname = f"gridlab-report-{body.spec.symbol}.html"
    return StreamingResponse(
        buf,
        media_type="text/html",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ---------------------------------------------------------------------------
# Research
# ---------------------------------------------------------------------------


@app.post("/api/research/grid-search")
def research_grid_search(body: GridSearchBody) -> dict:
    base = body.base.to_spec()
    return _guard(
        service.run_grid_search,
        base,
        body.space,
        objective=body.objective,
        maximize=body.maximize,
        top_k=body.top_k,
    )


@app.post("/api/research/walk-forward")
def research_walk_forward(body: WalkForwardBody) -> dict:
    base = body.base.to_spec()
    return _guard(
        service.run_walk_forward,
        base,
        body.space,
        n_splits=body.n_splits,
        objective=body.objective,
    )


@app.post("/api/research/walk-forward-evidence")
def research_walk_forward_evidence(body: WalkForwardEvidenceBody) -> dict:
    """Return strict four-fold Ticket 16 return/activity evidence."""
    return _guard(
        service.run_walk_forward_evidence,
        body.base.to_spec(),
        body.space,
        objective=body.objective,
    )


@app.post("/api/research/panel-robustness-evidence")
def research_panel_robustness_evidence(body: PanelRobustnessEvidenceBody) -> dict:
    """Return stable Ticket 17 panel/regime/adverse-execution evidence."""
    base = body.base.to_spec()
    base["qualification_track"] = body.qualification_track
    base["qualification_policy_id"] = body.qualification_policy_id
    return _guard(service.run_panel_robustness_evidence, base)


@app.post(
    "/api/research/candidate-selection", response_model=CandidateSelectionArtifact
)
def research_candidate_selection(
    body: CandidateSelectionBody,
) -> CandidateSelectionArtifact:
    """Return the backend-owned, development-only Ticket 18 artifact."""
    return _guard(
        service.run_candidate_selection,
        body.base.to_spec(),
        body.search_space,
        seed=body.seed,
        trial_budget=body.trial_budget,
        ticket16_artifact=body.ticket16_artifact,
        ticket17_artifact=body.ticket17_artifact,
        dataset_identities=body.dataset_identities,
        fixed_assumptions=body.fixed_assumptions,
        qualification_track=body.qualification_track,
        qualification_policy_id=body.qualification_policy_id,
    )


@app.post("/api/research/monte-carlo")
def research_monte_carlo(body: MonteCarloBody) -> dict:
    base = body.base.to_spec()
    return _guard(
        service.run_monte_carlo,
        base,
        method=body.method,
        n_sims=body.n_sims,
        seed=body.seed,
    )


@app.post("/api/research/robustness")
def research_robustness(body: RobustnessBody) -> dict:
    base = body.base.to_spec()
    return _guard(
        service.run_robustness,
        base,
        body.space,
        n_splits=body.n_splits,
        mc_sims=body.mc_sims,
    )


# ---------------------------------------------------------------------------
@app.get("/api/studio/runtime-evidence/recipes", response_model=list[runtime_evidence.EvidenceRecipe])
def list_runtime_evidence_recipes() -> list[dict[str, str]]:
    try:
        return runtime_evidence.list_recipes()
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=409, detail="Evidence recipes unavailable") from exc


@app.post("/api/studio/runtime-evidence/recipes/{recipe_id}/build", response_model=runtime_evidence.EvidenceBundle)
def build_runtime_evidence_recipe(recipe_id: str, sha256: str = Query(pattern=r"^[0-9a-f]{64}$")):
    try:
        return runtime_evidence.build_recipe(recipe_id, sha256)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Evidence recipe not found") from exc
    except (ValueError, OSError, TypeError, sqlite3.Error) as exc:
        raise HTTPException(status_code=409, detail="Evidence build failed") from exc


@app.get("/api/studio/runtime-evidence/bundles", response_model=list[runtime_evidence.EvidenceBundle])
def list_runtime_evidence_bundles() -> list[dict[str, str]]:
    try:
        return runtime_evidence.list_bundles()
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=409, detail="Evidence catalogue unavailable") from exc


@app.get("/api/studio/runtime-evidence/bundles/{bundle_id}/download", response_class=Response)
def download_runtime_evidence_bundle(
    bundle_id: str, sha256: str = Query(pattern=r"^[0-9a-f]{64}$")
) -> Response:
    try:
        content = runtime_evidence.verified_bundle(bundle_id, sha256)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Evidence bundle not found") from exc
    except (ValueError, OSError, TypeError) as exc:
        raise HTTPException(status_code=409, detail="Evidence bundle verification failed") from exc
    return Response(content, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{bundle_id}.zip"',
        "X-Evidence-SHA256": sha256,
        "Cache-Control": "no-store",
    })


# Static SPAs (mounted last so /api/* always wins)
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
def studio_root() -> RedirectResponse:
    """Make the typed Operator Studio the only default browser surface."""
    return RedirectResponse(url="/studio/", status_code=307)


if TYPED_FRONTEND_DIR.exists():
    app.mount(
        "/studio",
        StaticFiles(directory=str(TYPED_FRONTEND_DIR), html=True),
        name="typed-frontend",
    )

if RESEARCH_V2_DIR.exists():
    app.mount(
        "/research-v2",
        StaticFiles(directory=str(RESEARCH_V2_DIR), html=True),
        name="research-v2-frontend",
    )


def main() -> None:
    import uvicorn

    uvicorn.run("backend.app:app", host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    main()
