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
  | { kind: "legacy_run"; family: "experiments" | "gridlab" | "panel" | "adaptive"; jobId: string }
  | { kind: "legacy_invalid"; error: string }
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

  // Classic job links use these hashes. Preserve the exact durable job ID
  // when a copied hash is opened in V2, without inventing a project binding.
  if (segments[0] === "research" && (
    (segments[1] === "experiments" && segments[2] === "jobs") || segments[1] === "runs"
  )) {
    const encodedId = segments[1] === "runs" ? segments[2] : segments[3];
    const expectedLength = segments[1] === "runs" ? 3 : 4;
    if (!encodedId || segments.length !== expectedLength) return { kind: "legacy_invalid", error: "This legacy record link is incomplete." };
    try {
      return { kind: "legacy_run", family: "experiments", jobId: decodeURIComponent(encodedId) };
    } catch {
      return { kind: "legacy_invalid", error: "This legacy record link has an invalid encoded ID." };
    }
  }

  if (segments[0] === "legacy" && (segments[1] === "experiments" || segments[1] === "gridlab")) {
    if (!segments[2] || segments.length !== 3) return { kind: "legacy_invalid", error: "This legacy record link is incomplete." };
    try {
      return { kind: "legacy_run", family: segments[1], jobId: decodeURIComponent(segments[2]) };
    } catch {
      return { kind: "legacy_invalid", error: "This legacy record link has an invalid encoded ID." };
    }
  }
  if (segments[0] === "research" && segments[1] === "evidence-audit" && segments[2] === "panel-jobs") {
    if (!segments[3] || segments.length !== 4) return { kind: "legacy_invalid", error: "This legacy record link is incomplete." };
    try {
      return { kind: "legacy_run", family: "panel", jobId: decodeURIComponent(segments[3]) };
    } catch {
      return { kind: "legacy_invalid", error: "This legacy record link has an invalid encoded ID." };
    }
  }
  if (segments[0] === "legacy" && segments[1] === "adaptive") {
    if (!segments[2] || segments.length !== 3) return { kind: "legacy_invalid", error: "This legacy record link is incomplete." };
    try {
      return { kind: "legacy_run", family: "adaptive", jobId: decodeURIComponent(segments[2]) };
    } catch {
      return { kind: "legacy_invalid", error: "This legacy record link has an invalid encoded ID." };
    }
  }
  if (segments[0] === "legacy") {
    return { kind: "legacy_invalid", error: "This legacy record family is not supported by this view." };
  }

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

export function legacyRunHref(family: "experiments" | "gridlab" | "panel" | "adaptive", jobId: string): string {
  return `#/legacy/${family}/${encodeURIComponent(jobId)}`;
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
