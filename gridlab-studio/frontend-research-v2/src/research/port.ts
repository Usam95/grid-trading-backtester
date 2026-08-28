import type { components } from "../api/schema";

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

/** Distinguishable failure kinds so the shell can explain, not just fail. */
export type ProjectErrorKind = "not_found" | "stale" | "conflict" | "offline" | "unknown";

export class ProjectError extends Error {
  readonly kind: ProjectErrorKind;

  constructor(kind: ProjectErrorKind, message: string) {
    super(message);
    this.name = "ProjectError";
    this.kind = kind;
  }
}
