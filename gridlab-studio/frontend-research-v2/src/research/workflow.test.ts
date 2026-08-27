import { describe, expect, it } from "vitest";

import type { ResearchProject } from "./port";
import { boundReference, workflowState } from "./workflow";

function project(overrides: Partial<ResearchProject> = {}): ResearchProject {
  return {
    id: "p1",
    name: "P1",
    revision: 1,
    lifecycle_state: "draft",
    resume_step: "data",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    references: {},
    ...overrides,
  };
}

describe("workflowState derivation", () => {
  it("reports honest prerequisites for a project with no bound references", () => {
    const states = workflowState(project());
    expect(states.data.label).toBe("Action required");
    expect(states.data.tone).toBe("action");
    expect(states.research.label).toBe("Waiting for data");
    expect(states.research.prerequisite).toBe("data");
    expect(states.results.label).toBe("No experiments");
    expect(states.results.prerequisite).toBe("research");
    expect(states.candidates.label).toBe("No candidates");
    expect(states.candidates.prerequisite).toBe("results");
  });

  it("never marks a capability as available before its feature ticket lands", () => {
    const states = workflowState(project());
    expect(Object.values(states).every((step) => step.available === false)).toBe(true);
  });

  it("advances research once a real data reference is bound", () => {
    const states = workflowState(project({ references: { data: "dataset-123" } }));
    expect(states.data.label).toBe("Dataset bound");
    expect(states.data.tone).toBe("done");
    // Research is no longer blocked on data, but still not yet buildable here.
    expect(states.research.label).toBe("Ready to configure");
    expect(states.research.prerequisite).toBeUndefined();
  });

  it("reads the exact backend reference bound to a destination", () => {
    const bound = project({
      references: { data: "d", configuration: "c", results: "r", candidate: "cand" },
    });
    expect(boundReference(bound, "data")).toBe("d");
    expect(boundReference(bound, "research")).toBe("c");
    expect(boundReference(bound, "results")).toBe("r");
    expect(boundReference(bound, "candidates")).toBe("cand");
    expect(boundReference(project(), "data")).toBeUndefined();
  });
});
