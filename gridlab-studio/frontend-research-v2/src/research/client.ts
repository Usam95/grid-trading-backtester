import {
  ProjectError,
  type ResearchProject,
  type ResearchProjectCreateRequest,
  type ResearchProjectPort,
  type ResearchProjectUpdateRequest,
  type ResumeStep,
  type ResearchDataPort,
  type ResearchDataWorkspace,
  type ArchiveSyncJob,
  type DatasetAnalysisRequest,
  type DatasetAnalysisResponse,
  type ResearchDataSelectionBindRequest,
  type ResearchDataSelectionBindResponse,
  type GridLabDatasetSelectionRequest,
  type GridLabDatasetSelectionResponse,
  type ResearchConfigurationCatalogue,
  type ResearchConfigurationPreviewRequest,
  type ResearchConfigurationSaveRequest,
  type ResearchConfigurationReview,
  type ResearchConfigurationRecord,
  type ResearchConfigurationSaveResponse,
  type ResearchConfigurationPort,
  type ResearchBenchmarkPort,
  type ResearchBenchmarkCatalogue,
  type ResearchBenchmarkBindRequest,
  type ResearchBenchmarkBindResponse,
  type ResearchBenchmarkJob,
  type ResearchDurableJobSummaryResponse,
  type ResearchSearchPort,
  type ResearchSearchRequest,
  type ResearchSearchPreview,
  type ResearchSearchJob,
  type ResearchJobVisibilityPort,
  type ResearchResultsPort,
  type ResearchResultSectionResponse,
  type ResearchGridTradeBarsResponse,
  type ResearchCandidateEvidence,
  type Ticket16CandidateEvidenceJob,
  type ResearchCandidateComparison,
  type ResearchCandidateComparisonRequest,
  type ResearchCandidateDecisionView,
  type ResearchCandidatesPort,
  type CandidateSelectionRecord,
  type CandidateHandoffManifest,
  type RecordCandidateDecisionRequest,
  type PrepareCandidateHandoffRequest,
  type ResearchResultsCatalogue,
  type ResearchSelectedResult,
  type QualificationTrack,
} from "./port";

const PROJECTS_PATH = "/api/studio/research/projects";
const ARCHIVE_JOBS_PATH = "/api/studio/archives/binance/eur/synchronize/jobs";
const BENCHMARK_JOBS_PATH = "/api/studio/research/benchmarks/jobs";
const DURABLE_JOB_SUMMARY_PATH = "durable-jobs/summary";

function detailMessage(detail: unknown, fallback: string): string {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const value = detail as { message?: unknown; errors?: unknown; guidance?: unknown };
    const heading = typeof value.message === "string" ? value.message : fallback;
    const guidance = typeof value.guidance === "string" && value.guidance.trim()
      ? value.guidance.trim()
      : undefined;
    if (Array.isArray(value.errors)) {
      const errors = value.errors
        .map((item) => {
          if (!item || typeof item !== "object") return undefined;
          const issue = item as { field?: unknown; message?: unknown };
          if (typeof issue.message !== "string") return undefined;
          return `${typeof issue.field === "string" ? `${issue.field}: ` : ""}${issue.message}`;
        })
        .filter((item): item is string => Boolean(item));
      const summary = errors.length ? `${heading}: ${errors.join("; ")}` : heading;
      return guidance ? `${summary} ${guidance}` : summary;
    }
    return guidance ? `${heading} ${guidance}` : heading;
  }
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (item && typeof item === "object" && "msg" in item) {
          return String((item as { msg: unknown }).msg);
        }
        return undefined;
      })
      .filter((part): part is string => Boolean(part));
    if (parts.length > 0) return parts.join("; ");
  }
  return fallback;
}

async function readError(response: Response, input: string): Promise<ProjectError> {
  const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
  const message = detailMessage(body?.detail, `Research backend returned ${response.status}`);
  const path = input.split("?", 1)[0];
  const missingSearchRoute = response.status === 404 &&
    path.includes("/api/studio/research/projects/") &&
    (path.endsWith("/search/preview") || path.endsWith("/search/jobs"));
  if (missingSearchRoute) {
    return new ProjectError(
      "outdated",
      "Research Studio V2 search execution is unavailable on the connected backend. Restart the backend from the current integration branch, then refresh this page.",
    );
  }
  const missingResultsRoute = response.status === 404 && path.endsWith("/results/catalogue");
  if (missingResultsRoute) {
    return new ProjectError(
      "outdated",
      "Research Studio V2 Results is unavailable on the connected backend. Restart the backend from the Ticket 57 branch, then refresh this page.",
    );
  }
  const missingCandidatesRoute = response.status === 404 &&
    (path.endsWith("/candidates") || path.endsWith("/candidates/decision") || path.endsWith("/candidates/handoff"));
  if (missingCandidatesRoute) {
    return new ProjectError(
      "outdated",
      "Candidate review is unavailable on the connected backend. Contact the workspace owner for help.",
    );
  }
  const missingTicket16Route = response.status === 404 &&
    (path.endsWith("/ticket16-job") || path.endsWith("/cancel") && path.includes("/ticket16-job/")) &&
    message === "Not Found";
  if (missingTicket16Route) {
    return new ProjectError(
      "outdated",
      "Walk-forward jobs are unavailable on the connected backend. Contact the workspace owner for help.",
    );
  }
  if (response.status === 404) return new ProjectError("not_found", message);
  if (response.status === 409) {
    return new ProjectError(message.toLowerCase().includes("stale project revision") ? "stale" : "conflict", message);
  }
  if (response.status === 400) return new ProjectError("conflict", message);
  return new ProjectError("unknown", message);
}

async function requestJson<T>(input: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(input, init);
  } catch (reason) {
    throw new ProjectError(
      "offline",
      reason instanceof Error && reason.message
        ? `Cannot reach the Research backend: ${reason.message}`
        : "Cannot reach the Research backend.",
    );
  }
  if (!response.ok) throw await readError(response, input);
  const body = await response.text();
  if (!body.trim()) {
    throw new ProjectError(
      "unknown",
      "Research backend returned an empty JSON response. Refresh jobs to reattach to durable work.",
    );
  }
  try {
    return JSON.parse(body) as T;
  } catch {
    throw new ProjectError(
      "unknown",
      "Research backend returned invalid JSON. Refresh jobs to reattach to durable work.",
    );
  }
}

/**
 * The only backend adapter V2 ships. It speaks exclusively to Ticket 52's
 * project endpoints on the Shared Studio backend. It introduces no V2-only
 * record, store, or policy — every durable fact lives in the backend.
 */
export class FastApiResearchProjectClient implements ResearchProjectPort, ResearchDataPort, ResearchConfigurationPort, ResearchBenchmarkPort, ResearchSearchPort, ResearchJobVisibilityPort, ResearchResultsPort, ResearchCandidatesPort {
  async checkConnection(): Promise<boolean> {
    try {
      const response = await fetch("/api/health");
      return response.ok;
    } catch {
      return false;
    }
  }

  listProjects(): Promise<ResearchProject[]> {
    return requestJson<ResearchProject[]>(PROJECTS_PATH);
  }

  createProject(request: ResearchProjectCreateRequest): Promise<ResearchProject> {
    return requestJson<ResearchProject>(PROJECTS_PATH, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    });
  }

  getProject(projectId: string): Promise<ResearchProject> {
    return requestJson<ResearchProject>(`${PROJECTS_PATH}/${encodeURIComponent(projectId)}`);
  }

  updateProject(
    projectId: string,
    request: ResearchProjectUpdateRequest,
  ): Promise<ResearchProject> {
    return requestJson<ResearchProject>(`${PROJECTS_PATH}/${encodeURIComponent(projectId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    });
  }

  updateProjectResumeStep(projectId: string, resumeStep: ResumeStep): Promise<ResearchProject> {
    return requestJson<ResearchProject>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/resume-step`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ resume_step: resumeStep }),
      },
    );
  }

  loadDataWorkspace(projectId: string, symbol?: string): Promise<ResearchDataWorkspace> {
    const query = symbol ? `?symbol=${encodeURIComponent(symbol)}` : "";
    return requestJson<ResearchDataWorkspace>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/data-workspace${query}`,
    );
  }

  startOrReuseAcquisition(symbol: string): Promise<ArchiveSyncJob> {
    return requestJson<ArchiveSyncJob>(`${ARCHIVE_JOBS_PATH}?symbol=${encodeURIComponent(symbol)}`, {
      method: "POST",
    });
  }

  cancelAcquisition(jobId: string): Promise<ArchiveSyncJob> {
    return requestJson<ArchiveSyncJob>(`${ARCHIVE_JOBS_PATH}/${encodeURIComponent(jobId)}/cancel`, {
      method: "POST",
    });
  }

  analyzeRange(datasetId: string, request: DatasetAnalysisRequest): Promise<DatasetAnalysisResponse> {
    return requestJson<DatasetAnalysisResponse>(
      `/api/studio/datasets/${encodeURIComponent(datasetId)}/analysis`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) },
    );
  }

  resolveDataSelection(request: GridLabDatasetSelectionRequest): Promise<GridLabDatasetSelectionResponse> {
    return requestJson<GridLabDatasetSelectionResponse>("/api/studio/gridlab/datasets/selection", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    });
  }

  bindDataSelection(
    projectId: string,
    request: ResearchDataSelectionBindRequest,
  ): Promise<ResearchDataSelectionBindResponse> {
    return requestJson<ResearchDataSelectionBindResponse>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/data-selection`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) },
    );
  }

  loadConfigurationCatalogue(projectId: string): Promise<ResearchConfigurationCatalogue> {
    return requestJson<ResearchConfigurationCatalogue>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/configuration/catalogue`,
    );
  }

  previewConfiguration(projectId: string, request: ResearchConfigurationPreviewRequest): Promise<ResearchConfigurationReview> {
    return requestJson<ResearchConfigurationReview>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/configuration/preview`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) },
    );
  }

  getConfiguration(projectId: string): Promise<ResearchConfigurationRecord> {
    return requestJson<ResearchConfigurationRecord>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/configuration`,
    );
  }

  saveConfiguration(projectId: string, request: ResearchConfigurationSaveRequest): Promise<ResearchConfigurationSaveResponse> {
    return requestJson<ResearchConfigurationSaveResponse>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/configuration`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) },
    );
  }

  loadBenchmarkCatalogue(projectId: string): Promise<ResearchBenchmarkCatalogue> {
    return requestJson<ResearchBenchmarkCatalogue>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/benchmarks/catalogue`,
    );
  }

  bindBenchmarks(projectId: string, request: ResearchBenchmarkBindRequest): Promise<ResearchBenchmarkBindResponse> {
    return requestJson<ResearchBenchmarkBindResponse>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/benchmarks`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) },
    );
  }

  compareBenchmarks(projectId: string): Promise<Record<string, unknown>> {
    return requestJson<Record<string, unknown>>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/benchmarks/compare`,
    );
  }

  listBenchmarkJobs(projectId?: string): Promise<ResearchBenchmarkJob[]> {
    const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
    return requestJson<ResearchBenchmarkJob[]>(`${BENCHMARK_JOBS_PATH}${query}`);
  }

  getBenchmarkJob(jobId: string, projectId?: string): Promise<ResearchBenchmarkJob> {
    const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
    return requestJson<ResearchBenchmarkJob>(`${BENCHMARK_JOBS_PATH}/${encodeURIComponent(jobId)}${query}`);
  }

  cancelBenchmarkJob(jobId: string, projectId?: string): Promise<ResearchBenchmarkJob> {
    const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
    return requestJson<ResearchBenchmarkJob>(
      `${BENCHMARK_JOBS_PATH}/${encodeURIComponent(jobId)}/cancel${query}`,
      { method: "POST" },
    );
  }

  previewSearch(projectId: string, request: ResearchSearchRequest): Promise<ResearchSearchPreview> {
    return requestJson<ResearchSearchPreview>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/search/preview`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) },
    );
  }

  startSearch(projectId: string, request: ResearchSearchRequest): Promise<ResearchSearchJob> {
    return requestJson<ResearchSearchJob>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/search/jobs`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) },
    );
  }

  listSearchJobs(projectId: string): Promise<ResearchSearchJob[]> {
    return requestJson<ResearchSearchJob[]>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/search/jobs`,
    );
  }

  getSearchJob(projectId: string, jobId: string): Promise<ResearchSearchJob> {
    return requestJson<ResearchSearchJob>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/search/jobs/${encodeURIComponent(jobId)}`,
    );
  }

  cancelSearchJob(projectId: string, jobId: string): Promise<ResearchSearchJob> {
    return requestJson<ResearchSearchJob>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/search/jobs/${encodeURIComponent(jobId)}/cancel`,
      { method: "POST" },
    );
  }

  loadDurableJobSummary(projectId: string): Promise<ResearchDurableJobSummaryResponse> {
    return requestJson<ResearchDurableJobSummaryResponse>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/${DURABLE_JOB_SUMMARY_PATH}`,
    );
  }

  loadResultsCatalogue(projectId: string): Promise<ResearchResultsCatalogue> {
    return requestJson<ResearchResultsCatalogue>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/results/catalogue`,
    );
  }

  getSelectedSearchResult(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
  ): Promise<ResearchSelectedResult> {
    const query = `?result_id=${encodeURIComponent(resultId)}`;
    return requestJson<ResearchSelectedResult>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/results/search-jobs/` +
      `${encodeURIComponent(jobId)}/trials/${ordinal}${query}`,
    );
  }

  getBenchmarkResult(
    projectId: string,
    jobId: string,
    artifactId: string,
  ): Promise<ResearchSelectedResult> {
    const query = `?artifact_id=${encodeURIComponent(artifactId)}`;
    return requestJson<ResearchSelectedResult>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/results/benchmark-jobs/` +
      `${encodeURIComponent(jobId)}${query}`,
    );
  }

  getSearchResultSection(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
    section: ResearchResultSectionResponse["section"],
  ): Promise<ResearchResultSectionResponse> {
    const query = `?result_id=${encodeURIComponent(resultId)}`;
    return requestJson<ResearchResultSectionResponse>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/results/search-jobs/` +
      `${encodeURIComponent(jobId)}/trials/${ordinal}/sections/${encodeURIComponent(section)}${query}`,
    );
  }

  getSearchResultBars(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
    startBarIndex: number,
    endBarIndex: number,
  ): Promise<ResearchGridTradeBarsResponse> {
    const query = `?result_id=${encodeURIComponent(resultId)}&start_bar=${startBarIndex}&end_bar=${endBarIndex}`;
    return requestJson<ResearchGridTradeBarsResponse>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/results/search-jobs/` +
      `${encodeURIComponent(jobId)}/trials/${ordinal}/sections/grid_and_trades/bars${query}`,
    );
  }

  getCandidateEvidence(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
    qualificationTrack: QualificationTrack = "symbol_specific",
  ): Promise<ResearchCandidateEvidence> {
    const query = `?result_id=${encodeURIComponent(resultId)}` +
      (qualificationTrack === "symbol_specific"
        ? ""
        : `&qualification_track=${encodeURIComponent(qualificationTrack)}`);
    return requestJson<ResearchCandidateEvidence>(
      `${candidateEvidencePath(projectId, jobId, ordinal)}${query}`,
    );
  }

  compareSearchCandidates(
    projectId: string,
    request: ResearchCandidateComparisonRequest,
  ): Promise<ResearchCandidateComparison> {
    return requestJson<ResearchCandidateComparison>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/results/compare`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(request),
      },
    );
  }

  getCandidateDecisionView(
    projectId: string,
    qualificationTrack: QualificationTrack = "symbol_specific",
  ): Promise<ResearchCandidateDecisionView> {
    const query = qualificationTrack === "symbol_specific"
      ? ""
      : `?qualification_track=${encodeURIComponent(qualificationTrack)}`;
    return requestJson<ResearchCandidateDecisionView>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/candidates${query}`,
    );
  }

  recordCandidateDecision(
    projectId: string,
    request: RecordCandidateDecisionRequest,
  ): Promise<CandidateSelectionRecord> {
    return requestJson<CandidateSelectionRecord>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/candidates/decision`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) },
    );
  }

  prepareCandidateHandoff(
    projectId: string,
    request: PrepareCandidateHandoffRequest,
  ): Promise<CandidateHandoffManifest> {
    return requestJson<CandidateHandoffManifest>(
      `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/candidates/handoff`,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) },
    );
  }

  submitCandidateRobustnessJob(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
    qualificationTrack: QualificationTrack = "symbol_specific",
  ): Promise<ResearchCandidateEvidence> {
    const query = `?result_id=${encodeURIComponent(resultId)}` +
      (qualificationTrack === "symbol_specific"
        ? ""
        : `&qualification_track=${encodeURIComponent(qualificationTrack)}`);
    return requestJson<ResearchCandidateEvidence>(
      `${candidateRobustnessJobPath(projectId, jobId, ordinal)}${query}`,
      { method: "POST" },
    );
  }

  getTicket16CandidateEvidenceJob(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
  ): Promise<Ticket16CandidateEvidenceJob> {
    return this.requestTicket16CandidateEvidenceJob(
      ticket16CandidateJobPath(projectId, jobId, ordinal),
      undefined,
      projectId,
      jobId,
      ordinal,
      resultId,
    );
  }

  createTicket16CandidateEvidenceJob(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
  ): Promise<Ticket16CandidateEvidenceJob> {
    return this.requestTicket16CandidateEvidenceJob(
      ticket16CandidateJobPath(projectId, jobId, ordinal),
      { method: "POST" },
      projectId,
      jobId,
      ordinal,
      resultId,
    );
  }

  cancelTicket16CandidateEvidenceJob(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
    expectedJobId: string,
  ): Promise<Ticket16CandidateEvidenceJob> {
    return this.requestTicket16CandidateEvidenceJob(
      `${ticket16CandidateJobPath(projectId, jobId, ordinal)}/${encodeURIComponent(expectedJobId)}/cancel`,
      { method: "POST" },
      projectId,
      jobId,
      ordinal,
      resultId,
    ).then((value) => {
      if (value.id !== expectedJobId) {
        throw new ProjectError("stale", "Walk-forward cancellation returned a different job than the selected candidate.");
      }
      return value;
    });
  }

  private async requestTicket16CandidateEvidenceJob(
    input: string,
    init: RequestInit | undefined,
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
  ): Promise<Ticket16CandidateEvidenceJob> {
    const value = await requestJson<Ticket16CandidateEvidenceJob>(input, init);
    if (
      value.request.project_id !== projectId ||
      value.request.search_job_id !== jobId ||
      value.request.candidate_ordinal !== ordinal ||
      value.request.result_id !== resultId ||
      value.identity.project_id !== projectId ||
      value.identity.search_job_id !== jobId ||
      value.identity.candidate_ordinal !== ordinal ||
      value.identity.result_id !== resultId
    ) {
      throw new ProjectError("stale", "The walk-forward job belongs to a different Search result.");
    }
    return value;
  }
}

function candidateEvidencePath(projectId: string, jobId: string, ordinal: number): string {
  return `${candidateTrialPath(projectId, jobId, ordinal)}/evidence`;
}

function candidateRobustnessJobPath(projectId: string, jobId: string, ordinal: number): string {
  return `${candidateTrialPath(projectId, jobId, ordinal)}/robustness-job`;
}

function ticket16CandidateJobPath(projectId: string, jobId: string, ordinal: number): string {
  return `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/search/jobs/` +
    `${encodeURIComponent(jobId)}/trials/${ordinal}/ticket16-job`;
}

function candidateTrialPath(projectId: string, jobId: string, ordinal: number): string {
  return `${PROJECTS_PATH}/${encodeURIComponent(projectId)}/results/search-jobs/` +
    `${encodeURIComponent(jobId)}/trials/${ordinal}`;
}

export function searchResultEvidenceDownloadPath(
  projectId: string,
  jobId: string,
  ordinal: number,
  resultId: string,
): string {
  return `${candidateTrialPath(projectId, jobId, ordinal)}/export?result_id=${encodeURIComponent(resultId)}`;
}
