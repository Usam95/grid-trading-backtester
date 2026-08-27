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
  | { kind: "project"; projectId: string; destination?: WorkflowDestination };

export function parseRoute(hash: string): Route {
  const clean = hash.replace(/^#\/?/, "").replace(/\/+$/, "");
  const segments = clean.split("/").filter(Boolean);

  if (segments[0] === "projects" && segments[1]) {
    const destination = isDestination(segments[2]) ? segments[2] : undefined;
    return { kind: "project", projectId: decodeURIComponent(segments[1]), destination };
  }
  return { kind: "projects" };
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
