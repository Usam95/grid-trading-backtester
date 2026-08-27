import {
  ProjectError,
  type ResearchProject,
  type ResearchProjectCreateRequest,
  type ResearchProjectPort,
  type ResearchProjectUpdateRequest,
} from "./port";

const PROJECTS_PATH = "/api/studio/research/projects";

function detailMessage(detail: unknown, fallback: string): string {
  if (typeof detail === "string" && detail.trim()) return detail;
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

async function readError(response: Response): Promise<ProjectError> {
  const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
  const message = detailMessage(body?.detail, `Research backend returned ${response.status}`);
  if (response.status === 404) return new ProjectError("not_found", message);
  if (response.status === 409) return new ProjectError("stale", message);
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
  if (!response.ok) throw await readError(response);
  return (await response.json()) as T;
}

/**
 * The only backend adapter V2 ships. It speaks exclusively to Ticket 52's
 * project endpoints on the Shared Studio backend. It introduces no V2-only
 * record, store, or policy — every durable fact lives in the backend.
 */
export class FastApiResearchProjectClient implements ResearchProjectPort {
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
}
