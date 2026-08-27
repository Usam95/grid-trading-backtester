import { describe, expect, it } from "vitest";

import { parseRoute, projectHref, projectsHref } from "./routing";

describe("hash route parsing", () => {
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
});
