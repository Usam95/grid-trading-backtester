import { expect, test } from "@playwright/test";

import { FastApiResearchClient } from "../../../frontend-typed/src/research/api";
import type { DatasetAnalysisRequest as ClassicRequest } from "../../../frontend-typed/src/research/port";
import { FastApiResearchProjectClient } from "../../src/research/client";
import type { DatasetAnalysisRequest as V2Request } from "../../src/research/port";

test("Classic and V2 analysis clients produce identical evidence from synthetic Parquet", async ({ request, baseURL }) => {
  if (!baseURL) throw new Error("Playwright baseURL is required.");
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), baseURL);
    const response = await request.fetch(url.toString(), {
      method: init?.method,
      headers: init?.headers as Record<string, string> | undefined,
      data: init?.body as string | undefined,
    });
    return new Response(await response.text(), { status: response.status(), headers: response.headers() });
  }) as typeof fetch;

  try {
    const classicRequest: ClassicRequest & V2Request = {
      start: "2025-01-01T00:00:00+00:00",
      end: "2025-01-01T00:30:00+00:00",
      profile: "descriptive.v1",
      max_points: 12,
    };
    const classicResult = await new FastApiResearchClient().analyzeDataset("ticket61-analysis-dataset-v1", classicRequest);
    const v2Result = await new FastApiResearchProjectClient().analyzeRange("ticket61-analysis-dataset-v1", classicRequest);

    expect(classicResult.status).toBe("ready");
    expect(v2Result).toEqual(classicResult);
    expect(classicResult.dataset.dataset_id).toBe("ticket61-analysis-dataset-v1");
    expect(classicResult.quality).toEqual({ rows: 30, gaps: 0, duplicates: 0, out_of_order: 0, invalid_records: 0 });
    expect(classicResult.artifact_id).toBeTruthy();
    expect(classicResult.report_id).toBeTruthy();
    expect(classicResult.range.identity).toBeTruthy();
  } finally {
    globalThis.fetch = originalFetch;
  }
});
