import { afterEach, describe, expect, it, vi } from "vitest";

import { FastApiResearchClient } from "../../frontend-typed/src/research/api";
import type { DatasetAnalysisRequest as ClassicDatasetAnalysisRequest } from "../../frontend-typed/src/research/port";
import { FastApiResearchProjectClient } from "../src/research/client";
import type { DatasetAnalysisRequest as V2DatasetAnalysisRequest } from "../src/research/port";

describe("Ticket 61 shared descriptive analysis request", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends the same declared dataset and range request from Classic and V2", async () => {
    const fetchMock = vi.fn(async () => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const request: ClassicDatasetAnalysisRequest & V2DatasetAnalysisRequest = {
      start: "2025-01-01T00:00:00+00:00",
      end: "2025-01-01T00:30:00+00:00",
      profile: "descriptive.v1",
      max_points: 12,
    };

    await new FastApiResearchClient().analyzeDataset("dataset-61", request);
    await new FastApiResearchProjectClient().analyzeRange("dataset-61", request);

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const calls = fetchMock.mock.calls.map((call) => {
      const [input, init] = call as unknown as [RequestInfo | URL, RequestInit?];
      return {
        url: String(input),
        method: init?.method,
        headers: init?.headers,
        body: JSON.parse(String(init?.body)) as ClassicDatasetAnalysisRequest & V2DatasetAnalysisRequest,
      };
    });
    expect(calls[0]).toEqual(calls[1]);
    expect(calls[0]).toEqual({
      url: "/api/studio/datasets/dataset-61/analysis",
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: request,
    });
  });
});
