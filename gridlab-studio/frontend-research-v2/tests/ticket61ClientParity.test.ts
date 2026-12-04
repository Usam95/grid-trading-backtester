import { afterEach, describe, expect, it, vi } from "vitest";

import { FastApiResearchClient } from "../../frontend-typed/src/research/api";
import { FastApiResearchProjectClient } from "../src/research/client";
import type { components as V2Components } from "../src/api/schema";
import type { components as ClassicComponents } from "../../frontend-typed/src/api/schema";

describe("Ticket 61 Classic to V2 shared-request client parity", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("forwards project creation and dataset selection through the same declared contracts", async () => {
    // Classic validates the project response; this fixture contains only the
    // required record identity fields and makes no lifecycle claim.
    const projectResponse = { id: "project-parity", revision: 1, lifecycle_state: "ready" };
    const calls: Array<{ input: RequestInfo | URL; init?: RequestInit }> = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ input, init });
      const body = String(input).includes("/projects") ? projectResponse : {};
      return new Response(JSON.stringify(body), { status: 200 });
    }));

    const classic = new FastApiResearchClient();
    const v2 = new FastApiResearchProjectClient();
    const projectRequest: ClassicComponents["schemas"]["ResearchProjectCreateRequest"] &
      V2Components["schemas"]["ResearchProjectCreateRequest"] = { name: "Parity project" };
    const selectionRequest: ClassicComponents["schemas"]["GridLabDatasetSelectionRequest"] &
      V2Components["schemas"]["GridLabDatasetSelectionRequest"] = {
        symbol: "BTCEUR",
        start: "2025-01-01T00:00:00Z",
        end: "2025-02-01T00:00:00Z",
        strict_replay: false,
      };

    await classic.createResearchProject(projectRequest);
    await v2.createProject(projectRequest);
    await classic.selectGridLabDataset(selectionRequest);
    await v2.resolveDataSelection(selectionRequest);
    expect(calls.map(({ input, init }) => [String(input), init])).toEqual([
      ["/api/studio/research/projects", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(projectRequest) }],
      ["/api/studio/research/projects", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(projectRequest) }],
      ["/api/studio/gridlab/datasets/selection", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(selectionRequest) }],
      ["/api/studio/gridlab/datasets/selection", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(selectionRequest) }],
    ]);
  });

  it("reads and updates the same project identity using matching Classic and V2 routes", async () => {
    const calls: Array<{ input: RequestInfo | URL; init?: RequestInit }> = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ input, init });
      return new Response(JSON.stringify({ id: "project parity", revision: 2, lifecycle_state: "ready" }), { status: 200 });
    }));

    const classic = new FastApiResearchClient();
    const v2 = new FastApiResearchProjectClient();
    const projectId = "project parity";
    const updateRequest: ClassicComponents["schemas"]["ResearchProjectUpdateRequest"] &
      V2Components["schemas"]["ResearchProjectUpdateRequest"] = {
        expected_revision: 1,
        name: "Renamed parity project",
      };

    await classic.getResearchProject(projectId);
    await v2.getProject(projectId);
    await classic.updateResearchProject(projectId, updateRequest);
    await v2.updateProject(projectId, updateRequest);

    expect(calls.map(({ input, init }) => [String(input), init])).toEqual([
      ["/api/studio/research/projects/project%20parity", undefined],
      ["/api/studio/research/projects/project%20parity", undefined],
      ["/api/studio/research/projects/project%20parity", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(updateRequest),
      }],
      ["/api/studio/research/projects/project%20parity", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(updateRequest),
      }],
    ]);
  });
});
