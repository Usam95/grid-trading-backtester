import { afterEach, describe, expect, it, vi } from "vitest";

import { FastApiResearchProjectClient } from "./client";
import { ProjectError } from "./port";

describe("FastApiResearchProjectClient search capability errors", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("turns an empty successful response into an actionable project error", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 202 })));

    const error = await new FastApiResearchProjectClient()
      .listSearchJobs("project-68")
      .catch((reason: unknown) => reason);

    expect(error).toBeInstanceOf(ProjectError);
    expect((error as ProjectError).message).toContain("empty JSON response");
    expect((error as ProjectError).message).toContain("Refresh jobs");
  });

  it("explains when an older backend is missing the Ticket 56 search routes", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "Not Found" }), { status: 404 })),
    );

    const error = await new FastApiResearchProjectClient()
      .listSearchJobs("project-56")
      .catch((reason: unknown) => reason);

    expect(error).toBeInstanceOf(ProjectError);
    expect((error as ProjectError).kind).toBe("outdated");
    expect((error as ProjectError).message).toContain("Restart the backend");
  });

  it("keeps unknown individual jobs as ordinary not-found errors", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "Research search job not found" }), { status: 404 })),
    );

    const error = await new FastApiResearchProjectClient()
      .getSearchJob("project-56", "missing-job")
      .catch((reason: unknown) => reason);

    expect(error).toBeInstanceOf(ProjectError);
    expect((error as ProjectError).kind).toBe("not_found");
  });
});

describe("FastApiResearchProjectClient results workspace", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("loads only the project-scoped catalogue", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ items: [] }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await new FastApiResearchProjectClient().loadResultsCatalogue("project 57");

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/studio/research/projects/project%2057/results/catalogue",
      undefined,
    );
  });

  it("loads an exact search result identity instead of browser memory", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({}), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await new FastApiResearchProjectClient().getSelectedSearchResult(
      "project-57",
      "search-57",
      3,
      "research-result:57",
    );

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/studio/research/projects/project-57/results/search-jobs/search-57/trials/3?result_id=research-result%3A57",
      undefined,
    );
  });

  it("loads an exact benchmark artifact identity", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({}), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await new FastApiResearchProjectClient().getBenchmarkResult(
      "project-57",
      "benchmark-57",
      "artifact:57",
    );

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/studio/research/projects/project-57/results/benchmark-jobs/benchmark-57?artifact_id=artifact%3A57",
      undefined,
    );
  });

  it("loads one exact result section by immutable identity", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({}), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await new FastApiResearchProjectClient().getSearchResultSection(
      "project-57",
      "search-57",
      3,
      "research-result:57",
      "regimes_and_adaptation",
    );

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/studio/research/projects/project-57/results/search-jobs/search-57/trials/3/sections/regimes_and_adaptation?result_id=research-result%3A57",
      undefined,
    );
  });

  it("submits candidate robustness evidence to its sibling route", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ result_id: "research-result:57" }), { status: 202 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await new FastApiResearchProjectClient().submitCandidateRobustnessJob(
      "project 57",
      "search-57",
      3,
      "research-result:57",
    );

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/studio/research/projects/project%2057/results/search-jobs/search-57/trials/3/robustness-job?result_id=research-result%3A57",
      { method: "POST" },
    );
  });

  it("submits exact candidate references to backend-owned comparison", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      project_id: "project-57",
      policy: "diagnostic_only_no_ranking",
      groups: [],
      exclusions: [],
      reason: "No compatible candidates.",
    }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const request = {
      candidates: [
        { job_id: "search-57", candidate_ordinal: 0, result_id: "result-57-0" },
        { job_id: "search-57", candidate_ordinal: 1, result_id: "result-57-1" },
      ],
    };

    await new FastApiResearchProjectClient().compareSearchCandidates(
      "project 57",
      request,
    );

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/studio/research/projects/project%2057/results/compare",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(request),
      },
    );
  });
});

describe("FastApiResearchProjectClient candidate decision workspace", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("loads the exact project candidate view and forwards selection and handoff commands", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({}), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const client = new FastApiResearchProjectClient();
    const decisionRequest = {
      expected_revision: 9,
      candidate: { job_id: "search-60", candidate_ordinal: 2, result_id: "result-2" },
      rationale: "Stable neighborhood and complete evidence.",
    };
    const handoffRequest = { expected_revision: 10, selection_id: "selection-60" };

    await client.getCandidateDecisionView("project 60");
    await client.recordCandidateDecision("project 60", decisionRequest);
    await client.prepareCandidateHandoff("project 60", handoffRequest);

    expect(fetchMock.mock.calls).toEqual([
      ["/api/studio/research/projects/project%2060/candidates", undefined],
      ["/api/studio/research/projects/project%2060/candidates/decision", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(decisionRequest),
      }],
      ["/api/studio/research/projects/project%2060/candidates/handoff", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(handoffRequest),
      }],
    ]);
  });

  it("explains when a connected backend has no Ticket 60 candidate routes", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "Not Found" }), { status: 404 })),
    );

    const error = await new FastApiResearchProjectClient()
      .getCandidateDecisionView("project-60")
      .catch((reason: unknown) => reason);

    expect(error).toBeInstanceOf(ProjectError);
    expect((error as ProjectError).kind).toBe("outdated");
    expect((error as ProjectError).message).toContain("Ticket 60 integration branch");
  });
});

describe("FastApiResearchProjectClient durable-job visibility", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("loads the project-scoped compact summary", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({
        schema_version: "research-durable-job-summary/v1",
        project_id: "project-91",
        generated_at: "2026-09-19T00:00:00Z",
        jobs: [],
        total: 0,
        truncated: false,
      }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await new FastApiResearchProjectClient().loadDurableJobSummary("project 91");

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/studio/research/projects/project%2091/durable-jobs/summary",
      undefined,
    );
  });
});
