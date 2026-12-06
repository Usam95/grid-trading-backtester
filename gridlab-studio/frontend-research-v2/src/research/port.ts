import type { components } from "../api/schema";
import type { QualificationTrack, ResearchCandidatesPort } from "./candidates";

export type {
  CandidateDecisionAlternative,
  CandidateDecisionCandidate,
  CandidateDecisionGate,
  CandidateHandoffManifest,
  CandidateReference,
  CandidateSelectionRecord,
  QualificationTrack,
  PrepareCandidateHandoffRequest,
  RecordCandidateDecisionRequest,
  ResearchCandidateDecisionView,
  ResearchCandidatesPort,
} from "./candidates";

/**
 * Research Studio V2 API seam.
 *
 * These types are re-exported from the single backend-owned OpenAPI contract
 * (`../api/schema`, generated from the same `openapi.json` Studio publishes).
 * V2 keeps no hand-maintained duplicate request/response model and holds no
 * financial or admission policy: it renders what the Shared Studio backend
 * returns and forwards typed commands back to it.
 */
export type ResearchProject = components["schemas"]["ResearchProject"];
export type ResearchProjectCreateRequest =
  components["schemas"]["ResearchProjectCreateRequest"];
export type ResearchProjectUpdateRequest =
  components["schemas"]["ResearchProjectUpdateRequest"];
export type ResearchProjectReferences =
  components["schemas"]["ResearchProjectReferences"];
export type ResearchDataWorkspace = components["schemas"]["ResearchDataWorkspace"];
export type ResearchDataWorkspaceSymbol = components["schemas"]["ResearchDataWorkspaceSymbol"];
export type ResearchDataSelection = components["schemas"]["ResearchDataSelection"];
export type ResearchDataSelectionBindRequest =
  components["schemas"]["ResearchDataSelectionBindRequest"];
export type ResearchDataSelectionBindResponse =
  components["schemas"]["ResearchDataSelectionBindResponse"];
export type ArchiveSyncJob = components["schemas"]["ArchiveSyncJob"];
export type DatasetAnalysisRequest = components["schemas"]["DatasetAnalysisRequest"];
export type DatasetAnalysisResponse = components["schemas"]["DatasetAnalysisResponse"];
export type GridLabDatasetSelectionRequest = components["schemas"]["GridLabDatasetSelectionRequest"];
export type GridLabDatasetSelectionResponse = components["schemas"]["GridLabDatasetSelectionResponse"];

/** Ticket 54 backend-owned regime-aware configuration contract. */
export type ResearchConfigurationField = components["schemas"]["ResearchConfigurationField"];
export type ResearchConfigurationGroup = components["schemas"]["ResearchConfigurationGroup"];
export type ResearchConfigurationCatalogue = components["schemas"]["ResearchConfigurationCatalogue"];
export type ResearchConfigurationPreviewRequest = components["schemas"]["ResearchConfigurationPreviewRequest"];
export type ResearchConfigurationSaveRequest = components["schemas"]["ResearchConfigurationSaveRequest"];
export type ResearchConfigurationReview = components["schemas"]["ResearchConfigurationReview"];
export type ResearchConfigurationRecord = components["schemas"]["ResearchConfigurationRecord"];
export type ResearchConfigurationSaveResponse = components["schemas"]["ResearchConfigurationSaveResponse"];

/** Ticket 55 backend-owned benchmark registry and durable execution types. */
export type ResearchBenchmarkKind = components["schemas"]["ResearchBenchmarkChoice"]["kind"];
export type ResearchBenchmarkDefinition = components["schemas"]["ResearchBenchmarkDefinition"];
export type ResearchBenchmarkIdentity = components["schemas"]["ResearchBenchmarkIdentity"];
export type ResearchBenchmarkArtifact = components["schemas"]["ResearchBenchmarkArtifact"];
export type ResearchBenchmarkChoice = components["schemas"]["ResearchBenchmarkChoice"];
export type ResearchBenchmarkBindRequest = components["schemas"]["ResearchBenchmarkBindRequest"];
export type ResearchBenchmarkBindResponse = components["schemas"]["ResearchBenchmarkBindResponse"];
export type ResearchBenchmarkCatalogue = components["schemas"]["ResearchBenchmarkCatalogue"];
export type ResearchBenchmarkJob = components["schemas"]["ResearchBenchmarkJob"];
export type ResearchBenchmarkSelection = components["schemas"]["ResearchBenchmarkSelection"];
export type ResearchDurableJobSummary = components["schemas"]["ResearchDurableJobSummary"];
export type ResearchDurableJobSummaryResponse = components["schemas"]["ResearchDurableJobSummaryResponse"];

/** Ticket 56 backend-owned execution/search family and durable job contracts. */
export type ResearchExecutionMode = components["schemas"]["ResearchSearchRequest"]["execution_mode"];
export type ResearchSearchDomain = components["schemas"]["ResearchSearchDomain"];
export type ResearchSearchRequest = components["schemas"]["ResearchSearchRequest"];
export type ResearchSearchPreview = components["schemas"]["ResearchSearchPreview"];
export type ResearchSearchTrial = components["schemas"]["ResearchSearchTrial"];
export type ResearchSearchJob = components["schemas"]["ResearchSearchJob"];
export type GridLabBlockedPostureInterval =
  components["schemas"]["GridLabBlockedPostureInterval"];
export type GridLabTransitionPostureEvidence =
  components["schemas"]["GridLabTransitionPostureEvidence"];

/** Ticket 57 backend-owned catalogue and immutable selected-result projection. */
export type ResearchResultsCatalogue = components["schemas"]["ResearchResultsCatalogue"];
export type ResearchResultCatalogueItem = components["schemas"]["ResearchResultCatalogueItem"];
export type ResearchResultCandidateSummary = components["schemas"]["ResearchResultCandidateSummary"];
export type ResearchResultProvenance = components["schemas"]["ResearchResultProvenance"];
export type ResearchSelectedResult = components["schemas"]["ResearchSelectedResult"];
export type ResearchResultSectionState = components["schemas"]["ResearchResultSectionState"];
export type ResearchResultSectionResponse =
  | components["schemas"]["ResearchGridTradeSectionResponse"]
  | components["schemas"]["ResearchResultSectionResponse"];
export type ResearchGridTradeSectionResponse = components["schemas"]["ResearchGridTradeSectionResponse"];
export type ResearchGridTradeSectionPayload = ResearchGridTradeSectionResponse["payload"];
export type ResearchGridTradeBarsResponse =
  | components["schemas"]["ResearchGridTradeBarsComputed"]
  | components["schemas"]["ResearchGridTradeBarsUnavailable"];
export type ResearchCandidateEvidence = components["schemas"]["ResearchCandidateEvidence"];
export type Ticket16CandidateEvidenceJob = components["schemas"]["Ticket16CandidateEvidenceJob"];
export type ResearchEvidenceAuditRecord = components["schemas"]["ResearchEvidenceAuditRecord"];
export type ResearchCandidateRobustnessEvidence = components["schemas"]["ResearchCandidateRobustnessEvidence"];
export type ResearchCandidateGate = components["schemas"]["ResearchCandidateGate"];
export type ResearchCandidateComparison = components["schemas"]["ResearchCandidateComparison"];
export type ResearchCandidateComparisonRequest =
  components["schemas"]["ResearchCandidateComparisonRequest"];

export type LifecycleState = ResearchProject["lifecycle_state"];
export type ResumeStep = ResearchProject["resume_step"];

/**
 * The four ordered primary workflow destinations. This is the V2 navigation
 * spine and matches the backend `resume_step` domain exactly.
 */
export const WORKFLOW_DESTINATIONS = [
  "data",
  "research",
  "results",
  "candidates",
] as const;
export type WorkflowDestination = (typeof WORKFLOW_DESTINATIONS)[number];

export const LIFECYCLE_STATES = [
  "draft",
  "ready",
  "running",
  "completed",
  "candidate_selected",
  "handed_off",
] as const;

/**
 * The narrow project port V2 depends on. It is a strict subset of the Shared
 * Studio backend surface — only the Ticket 52 project spine — so the V2 shell
 * never reaches for engine, dataset, job, or evidence authority it must not own
 * yet.
 */
export interface ResearchProjectPort {
  checkConnection(): Promise<boolean>;
  listProjects(): Promise<ResearchProject[]>;
  createProject(request: ResearchProjectCreateRequest): Promise<ResearchProject>;
  getProject(projectId: string): Promise<ResearchProject>;
  updateProject(
    projectId: string,
    request: ResearchProjectUpdateRequest,
  ): Promise<ResearchProject>;
  updateProjectResumeStep(projectId: string, resumeStep: ResumeStep): Promise<ResearchProject>;
}

/**
 * Project-scoped Data destination seam. These methods are deliberately kept
 * separate from the project spine so other V2 destinations cannot accidentally
 * gain archive or dataset authority.
 */
export interface ResearchDataPort {
  loadDataWorkspace(projectId: string, symbol?: string): Promise<ResearchDataWorkspace>;
  startOrReuseAcquisition(symbol: string): Promise<ArchiveSyncJob>;
  cancelAcquisition(jobId: string): Promise<ArchiveSyncJob>;
  analyzeRange(datasetId: string, request: DatasetAnalysisRequest): Promise<DatasetAnalysisResponse>;
  resolveDataSelection(request: GridLabDatasetSelectionRequest): Promise<GridLabDatasetSelectionResponse>;
  bindDataSelection(
    projectId: string,
    request: ResearchDataSelectionBindRequest,
  ): Promise<ResearchDataSelectionBindResponse>;
}

export interface ResearchConfigurationPort {
  loadConfigurationCatalogue(projectId: string): Promise<ResearchConfigurationCatalogue>;
  previewConfiguration(projectId: string, request: ResearchConfigurationPreviewRequest): Promise<ResearchConfigurationReview>;
  getConfiguration(projectId: string): Promise<ResearchConfigurationRecord>;
  saveConfiguration(projectId: string, request: ResearchConfigurationSaveRequest): Promise<ResearchConfigurationSaveResponse>;
}

/**
 * Project-scoped benchmark seam. The browser can choose backend-defined
 * benchmark kinds and inspect durable state, but it never constructs an
 * identity or computes a metric. The bind request intentionally contains only
 * the current project revision and browser-visible choices.
 */
export interface ResearchBenchmarkPort {
  loadBenchmarkCatalogue(projectId: string): Promise<ResearchBenchmarkCatalogue>;
  bindBenchmarks(projectId: string, request: ResearchBenchmarkBindRequest): Promise<ResearchBenchmarkBindResponse>;
  compareBenchmarks(projectId: string): Promise<Record<string, unknown>>;
  listBenchmarkJobs(projectId?: string): Promise<ResearchBenchmarkJob[]>;
  getBenchmarkJob(jobId: string, projectId?: string): Promise<ResearchBenchmarkJob>;
  cancelBenchmarkJob(jobId: string, projectId?: string): Promise<ResearchBenchmarkJob>;
}

export interface ResearchSearchPort {
  previewSearch(projectId: string, request: ResearchSearchRequest): Promise<ResearchSearchPreview>;
  startSearch(projectId: string, request: ResearchSearchRequest): Promise<ResearchSearchJob>;
  listSearchJobs(projectId: string): Promise<ResearchSearchJob[]>;
  getSearchJob(projectId: string, jobId: string): Promise<ResearchSearchJob>;
  cancelSearchJob(projectId: string, jobId: string): Promise<ResearchSearchJob>;
}

/** Read-only project-scoped visibility over the existing durable job store. */
export interface ResearchJobVisibilityPort {
  loadDurableJobSummary(projectId: string): Promise<ResearchDurableJobSummaryResponse>;
}

/** Small read seam for the backend-owned Results availability projection. */
export interface ResearchResultsCataloguePort {
  loadResultsCatalogue(projectId: string): Promise<ResearchResultsCatalogue>;
}

export interface ResearchResultsPort extends ResearchResultsCataloguePort {
  getSelectedSearchResult(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
  ): Promise<ResearchSelectedResult>;
  getBenchmarkResult(
    projectId: string,
    jobId: string,
    artifactId: string,
  ): Promise<ResearchSelectedResult>;
  getSearchResultSection(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
    section: ResearchResultSectionResponse["section"],
  ): Promise<ResearchResultSectionResponse>;
  /** Bounded exact source bars of one immutable grid trace; never the whole history. */
  getSearchResultBars(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
    startBarIndex: number,
    endBarIndex: number,
  ): Promise<ResearchGridTradeBarsResponse>;
  /** Backend-composed Ticket 17 evidence bound to one exact Search candidate. */
  getCandidateEvidence(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
    qualificationTrack?: QualificationTrack,
  ): Promise<ResearchCandidateEvidence>;
  /** Submits or reuses the exact durable Ticket 17 job; the backend derives every identity. */
  submitCandidateRobustnessJob(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
    qualificationTrack?: QualificationTrack,
  ): Promise<ResearchCandidateEvidence>;
  /** Loads Ticket 16 lifecycle state for the exact selected Search result. */
  getTicket16CandidateEvidenceJob(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
  ): Promise<Ticket16CandidateEvidenceJob>;
  /** Starts or reattaches to the backend-owned Ticket 16 job for one candidate. */
  createTicket16CandidateEvidenceJob(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
  ): Promise<Ticket16CandidateEvidenceJob>;
  /** Requests cancellation for the exact selected candidate's Ticket 16 job. */
  cancelTicket16CandidateEvidenceJob(
    projectId: string,
    jobId: string,
    ordinal: number,
    resultId: string,
    expectedJobId: string,
  ): Promise<Ticket16CandidateEvidenceJob>;
  compareSearchCandidates(
    projectId: string,
    request: ResearchCandidateComparisonRequest,
  ): Promise<ResearchCandidateComparison>;
}

export function isResearchDataPort(port: ResearchProjectPort): port is ResearchProjectPort & ResearchDataPort {
  const candidate = port as Partial<ResearchDataPort>;
  return (
    typeof candidate.loadDataWorkspace === "function" &&
    typeof candidate.startOrReuseAcquisition === "function" &&
    typeof candidate.cancelAcquisition === "function" &&
    typeof candidate.analyzeRange === "function" &&
    typeof candidate.resolveDataSelection === "function" &&
    typeof candidate.bindDataSelection === "function"
  );
}

export function isResearchConfigurationPort(port: ResearchProjectPort): port is ResearchProjectPort & ResearchConfigurationPort {
  const candidate = port as Partial<ResearchConfigurationPort>;
  return typeof candidate.loadConfigurationCatalogue === "function" &&
    typeof candidate.previewConfiguration === "function" &&
    typeof candidate.getConfiguration === "function" &&
    typeof candidate.saveConfiguration === "function";
}

export function isResearchBenchmarkPort(port: ResearchProjectPort): port is ResearchProjectPort & ResearchBenchmarkPort {
  const candidate = port as Partial<ResearchBenchmarkPort>;
  return typeof candidate.loadBenchmarkCatalogue === "function" &&
    typeof candidate.bindBenchmarks === "function" &&
    typeof candidate.compareBenchmarks === "function" &&
    typeof candidate.listBenchmarkJobs === "function" &&
    typeof candidate.getBenchmarkJob === "function" &&
    typeof candidate.cancelBenchmarkJob === "function";
}

export function isResearchSearchPort(port: ResearchProjectPort): port is ResearchProjectPort & ResearchSearchPort {
  const candidate = port as Partial<ResearchSearchPort>;
  return typeof candidate.previewSearch === "function" &&
    typeof candidate.startSearch === "function" &&
    typeof candidate.listSearchJobs === "function" &&
    typeof candidate.getSearchJob === "function" &&
    typeof candidate.cancelSearchJob === "function";
}

export function isResearchJobVisibilityPort(port: ResearchProjectPort): port is ResearchProjectPort & ResearchJobVisibilityPort {
  const candidate = port as Partial<ResearchJobVisibilityPort>;
  return typeof candidate.loadDurableJobSummary === "function";
}

export function isResearchResultsCataloguePort(port: ResearchProjectPort): port is ResearchProjectPort & ResearchResultsCataloguePort {
  const candidate = port as Partial<ResearchResultsCataloguePort>;
  return typeof candidate.loadResultsCatalogue === "function";
}

export function isResearchResultsPort(port: ResearchProjectPort): port is ResearchProjectPort & ResearchResultsPort {
  const candidate = port as Partial<ResearchResultsPort>;
  return typeof candidate.loadResultsCatalogue === "function" &&
    typeof candidate.getSelectedSearchResult === "function" &&
    typeof candidate.getBenchmarkResult === "function" &&
    typeof candidate.getSearchResultSection === "function" &&
    typeof candidate.getSearchResultBars === "function" &&
    typeof candidate.getCandidateEvidence === "function" &&
    typeof candidate.submitCandidateRobustnessJob === "function" &&
    typeof candidate.getTicket16CandidateEvidenceJob === "function" &&
    typeof candidate.createTicket16CandidateEvidenceJob === "function" &&
    typeof candidate.cancelTicket16CandidateEvidenceJob === "function" &&
    typeof candidate.compareSearchCandidates === "function";
}

export function isResearchCandidatesPort(port: ResearchProjectPort): port is ResearchProjectPort & ResearchCandidatesPort {
  const candidate = port as Partial<ResearchCandidatesPort>;
  return typeof candidate.getCandidateDecisionView === "function" &&
    typeof candidate.recordCandidateDecision === "function" &&
    typeof candidate.prepareCandidateHandoff === "function";
}

/** Distinguishable failure kinds so the shell can explain, not just fail. */
export type ProjectErrorKind = "not_found" | "stale" | "conflict" | "offline" | "outdated" | "unknown";

export class ProjectError extends Error {
  readonly kind: ProjectErrorKind;

  constructor(kind: ProjectErrorKind, message: string) {
    super(message);
    this.name = "ProjectError";
    this.kind = kind;
  }
}
