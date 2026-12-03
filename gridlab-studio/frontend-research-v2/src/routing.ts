import { WORKFLOW_DESTINATIONS, type WorkflowDestination } from "./research/port";

/**
 * Hash-based routing for Research Studio V2.
 *
 * The backend record and the URL are authoritative. A copied deep link or a
 * browser refresh sends only `/research-v2/` to the server (the hash never
 * leaves the browser), so the static mount needs no per-path fallback while the
 * V2 app still restores the exact project and destination from the hash.
 */
export type Route =
  | { kind: "projects" }
  | {
      kind: "project";
      projectId: string;
      destination?: WorkflowDestination;
      research?: ResearchContextRoute;
      result?: ResultSelectionRoute;
      section?: ResultSectionKey;
      auditRecordKey?: string;
    };

export type ResearchContextRoute = {
  stage?: "benchmarks" | "search";
  jobId?: string;
};

export type ResultSelectionRoute =
  | { kind: "search_candidate"; jobId: string; ordinal: number; resultId: string }
  | { kind: "benchmark"; jobId: string; artifactId: string };

export type ResultSectionKey =
  | "overview"
  | "grid_and_trades"
  | "performance"
  | "regimes_and_adaptation"
  | "robustness"
  | "evidence_and_audit"
  | "compare";

export function isResultSection(value: string | null): value is ResultSectionKey {
  return (
    value === "overview" ||
    value === "grid_and_trades" ||
    value === "performance" ||
    value === "regimes_and_adaptation" ||
    value === "robustness" ||
    value === "evidence_and_audit" ||
    value === "compare"
  );
}

export function parseRoute(hash: string): Route {
  const clean = hash.replace(/^#\/?/, "");
  const [pathname, query = ""] = clean.split("?", 2);
  const segments = pathname.replace(/\/+$/, "").split("/").filter(Boolean);

  if (segments[0] === "projects" && segments[1]) {
    const destination = isDestination(segments[2]) ? segments[2] : undefined;
    const projectId = decodeURIComponent(segments[1]);
    const params = new URLSearchParams(query);
    const rawSection = params.get("section");
    const section = isResultSection(rawSection)
      ? rawSection
      : undefined;
    const auditRecordKey = section === "evidence_and_audit"
      ? params.get("audit") ?? undefined
      : undefined;
    const researchStage = params.get("stage");
    const researchJobId = params.get("job");
    const researchStageValue: ResearchContextRoute["stage"] = researchStage === "benchmarks" || researchStage === "search"
      ? researchStage
      : undefined;
    const research = destination === "research" &&
      researchStageValue
      ? {
          stage: researchStageValue,
          ...(researchJobId ? { jobId: researchJobId } : {}),
        }
      : undefined;
    if (
      destination === "results" &&
      segments[3] === "search" &&
      segments[4] &&
      segments[5] === "trials" &&
      segments[6] !== undefined
    ) {
      const ordinal = Number(segments[6]);
      const resultId = params.get("result");
      if (Number.isInteger(ordinal) && ordinal >= 0 && resultId) {
        return {
          kind: "project",
          projectId,
          destination,
          ...(research ? { research } : {}),
          ...(section ? { section } : {}),
          ...(auditRecordKey ? { auditRecordKey } : {}),
          result: {
            kind: "search_candidate",
            jobId: decodeURIComponent(segments[4]),
            ordinal,
            resultId,
          },
        };
      }
    }
    if (destination === "results" && segments[3] === "benchmark" && segments[4]) {
      const artifactId = params.get("artifact");
      if (artifactId) {
        return {
          kind: "project",
          projectId,
          destination,
          ...(section ? { section } : {}),
          ...(auditRecordKey ? { auditRecordKey } : {}),
          result: {
            kind: "benchmark",
            jobId: decodeURIComponent(segments[4]),
            artifactId,
          },
        };
      }
    }
    return {
      kind: "project",
      projectId,
      destination,
      ...(research ? { research } : {}),
      ...(section ? { section } : {}),
    };
  }
  return { kind: "projects" };
}

export function searchResultHref(
  projectId: string,
  jobId: string,
  ordinal: number,
  resultId: string,
): string {
  return `${projectHref(projectId, "results")}/search/${encodeURIComponent(jobId)}` +
    `/trials/${ordinal}?result=${encodeURIComponent(resultId)}`;
}

export function benchmarkResultHref(
  projectId: string,
  jobId: string,
  artifactId: string,
): string {
  return `${projectHref(projectId, "results")}/benchmark/${encodeURIComponent(jobId)}` +
    `?artifact=${encodeURIComponent(artifactId)}`;
}

export function researchJobHref(
  projectId: string,
  family: "benchmark" | "search",
  jobId: string,
): string {
  const stage = family === "benchmark" ? "benchmarks" : "search";
  return `${projectHref(projectId, "research")}?stage=${stage}&job=${encodeURIComponent(jobId)}`;
}

export function projectsHref(): string {
  return "#/projects";
}

export function projectHref(projectId: string, destination?: WorkflowDestination): string {
  const base = `#/projects/${encodeURIComponent(projectId)}`;
  return destination ? `${base}/${destination}` : base;
}

export function isDestination(value: string | undefined): value is WorkflowDestination {
  return (WORKFLOW_DESTINATIONS as readonly string[]).includes(value ?? "");
}

export function navigate(href: string): void {
  window.location.hash = href;
}
