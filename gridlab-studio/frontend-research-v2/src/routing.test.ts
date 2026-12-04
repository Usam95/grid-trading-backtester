import { describe, expect, it } from "vitest";

import {
  benchmarkResultHref,
  legacyRunHref,
  parseRoute,
  projectHref,
  projectsHref,
  researchJobHref,
  searchResultHref,
} from "./routing";

describe("hash route parsing", () => {
  it("routes exact legacy job family and ID globally, without a project", () => {
    expect(parseRoute("#/research/experiments/jobs/old%2Fjob")).toEqual({
      kind: "legacy_run", family: "experiments", jobId: "old/job",
    });
    expect(parseRoute("#/research/runs/old%2Fjob")).toEqual({
      kind: "legacy_run", family: "experiments", jobId: "old/job",
    });
    expect(parseRoute("#/research/evidence-audit/panel-jobs/old%2Fpanel")).toEqual({
      kind: "legacy_run", family: "panel", jobId: "old/panel",
    });
    expect(parseRoute("#/legacy/adaptive/old%2Fresearch")).toEqual({
      kind: "legacy_run", family: "adaptive", jobId: "old/research",
    });
    expect(legacyRunHref("experiments", "old job/1")).toBe("#/legacy/experiments/old%20job%2F1");
    expect(parseRoute(legacyRunHref("experiments", "old job/1"))).toEqual({
      kind: "legacy_run", family: "experiments", jobId: "old job/1",
    });
    expect(parseRoute(legacyRunHref("gridlab", "run-7"))).toEqual({
      kind: "legacy_run", family: "gridlab", jobId: "run-7",
    });
    expect(parseRoute("#/legacy/unknown/run-7")).toEqual({
      kind: "legacy_invalid", error: "This legacy record family is not supported by this view.",
    });
    expect(parseRoute("#/legacy/gridlab/%E0%A4%A")).toEqual({
      kind: "legacy_invalid", error: "This legacy record link has an invalid encoded ID.",
    });
    expect(parseRoute("#/legacy/experiments")).toEqual({
      kind: "legacy_invalid", error: "This legacy record link is incomplete.",
    });
  });
  it("defaults to the projects landing", () => {
    expect(parseRoute("")).toEqual({ kind: "projects" });
    expect(parseRoute("#/")).toEqual({ kind: "projects" });
    expect(parseRoute("#/projects")).toEqual({ kind: "projects" });
  });

  it("restores a project id from a deep link", () => {
    expect(parseRoute("#/projects/abc-123")).toEqual({
      kind: "project",
      projectId: "abc-123",
      destination: undefined,
    });
  });

  it("restores the exact destination from a deep link", () => {
    expect(parseRoute("#/projects/abc-123/results")).toEqual({
      kind: "project",
      projectId: "abc-123",
      destination: "results",
    });
  });

  it("ignores an unknown destination segment", () => {
    expect(parseRoute("#/projects/abc-123/nope")).toEqual({
      kind: "project",
      projectId: "abc-123",
      destination: undefined,
    });
  });

  it("round-trips hrefs", () => {
    expect(projectsHref()).toBe("#/projects");
    expect(projectHref("abc-123")).toBe("#/projects/abc-123");
    expect(projectHref("abc-123", "candidates")).toBe("#/projects/abc-123/candidates");
    expect(parseRoute(projectHref("id 1", "data"))).toEqual({
      kind: "project",
      projectId: "id 1",
      destination: "data",
    });
  });

  it("restores an exact search candidate identity from a copied result link", () => {
    const href = searchResultHref("project 57", "search/57", 2, "research-result:exact 57");
    expect(parseRoute(href)).toEqual({
      kind: "project",
      projectId: "project 57",
      destination: "results",
      result: {
        kind: "search_candidate",
        jobId: "search/57",
        ordinal: 2,
        resultId: "research-result:exact 57",
      },
    });
  });

  it("restores a result section without changing the immutable selection", () => {
    const href = `${searchResultHref("project-57", "search-57", 0, "result-57")}&section=compare`;
    expect(parseRoute(href)).toEqual({
      kind: "project",
      projectId: "project-57",
      destination: "results",
      section: "compare",
      result: {
        kind: "search_candidate",
        jobId: "search-57",
        ordinal: 0,
        resultId: "result-57",
      },
    });
  });

  it("restores an exact upstream audit record on the selected candidate", () => {
    const href = `${searchResultHref("project-57", "search-57", 0, "result:57")}` +
      "&section=evidence_and_audit&audit=regime_cell_UPTREND_HIGH";
    expect(parseRoute(href)).toEqual({
      kind: "project",
      projectId: "project-57",
      destination: "results",
      section: "evidence_and_audit",
      auditRecordKey: "regime_cell_UPTREND_HIGH",
      result: {
        kind: "search_candidate",
        jobId: "search-57",
        ordinal: 0,
        resultId: "result:57",
      },
    });
  });

  it("restores an exact benchmark artifact identity", () => {
    const href = benchmarkResultHref("project-57", "benchmark-57", "artifact:57");
    expect(parseRoute(href)).toEqual({
      kind: "project",
      projectId: "project-57",
      destination: "results",
      result: {
        kind: "benchmark",
        jobId: "benchmark-57",
        artifactId: "artifact:57",
      },
    });
  });

  it("restores a durable job context from the persistent header link", () => {
    const href = researchJobHref("project 91", "search", "search/91");
    expect(href).toBe("#/projects/project%2091/research?stage=search&job=search%2F91");
    expect(parseRoute(href)).toEqual({
      kind: "project",
      projectId: "project 91",
      destination: "research",
      research: { stage: "search", jobId: "search/91" },
    });
  });
});
