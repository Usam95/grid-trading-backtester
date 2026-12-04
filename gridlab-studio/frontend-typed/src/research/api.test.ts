import { afterEach, describe, expect, it, vi } from "vitest";

import { FastApiResearchClient } from "./api";

describe("FastApiResearchClient errors", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders FastAPI validation details instead of object coercion", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: [{
        type: "value_error",
        loc: ["body", "production_archive"],
        msg: "Value error, adaptive production replay is invalid",
      }],
    }), {
      status: 422,
      headers: { "Content-Type": "application/json" },
    })));

    await expect(new FastApiResearchClient().getConfiguration()).rejects.toThrow(
      "production_archive: Value error, adaptive production replay is invalid",
    );
  });
});

describe("FastApiResearchClient legacy slash IDs", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("uses exact-ID query routes only for slash-containing legacy job IDs", async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response(JSON.stringify({ id: "legacy/path", status: "COMPLETED" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    })));
    vi.stubGlobal("fetch", fetchMock);
    const client = new FastApiResearchClient();

    await client.getExperimentsJob("legacy/path");
    expect(fetchMock).toHaveBeenLastCalledWith("/api/studio/legacy/experiments-job?job_id=legacy%2Fpath");
    await client.getExperimentsJob("ordinary-job");
    expect(fetchMock).toHaveBeenLastCalledWith("/api/studio/experiments/jobs/ordinary-job");

    await client.getGridLabRunJob("legacy/path");
    expect(fetchMock).toHaveBeenLastCalledWith("/api/studio/legacy/gridlab-run?job_id=legacy%2Fpath");
    await client.getGridLabRunJob("ordinary-job");
    expect(fetchMock).toHaveBeenLastCalledWith("/api/studio/gridlab/runs/ordinary-job");

    await client.getPanelRobustnessJob("legacy/path");
    expect(fetchMock).toHaveBeenLastCalledWith("/api/studio/legacy/panel-robustness-job?job_id=legacy%2Fpath");
    await client.getPanelRobustnessJob("ordinary-job");
    expect(fetchMock).toHaveBeenLastCalledWith("/api/studio/panel-robustness/jobs/ordinary-job");
  });
});
