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
