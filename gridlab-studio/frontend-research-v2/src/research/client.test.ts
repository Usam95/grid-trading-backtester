import { afterEach, describe, expect, it, vi } from "vitest";

import { FastApiResearchProjectClient } from "./client";
import { ProjectError, type Ticket16CandidateEvidenceJob } from "./port";

const ticket16Job = (overrides: Partial<Ticket16CandidateEvidenceJob> = {}): Ticket16CandidateEvidenceJob => {
  const identity = {
    project_id: "project 61",
    search_job_id: "search/61",
    candidate_ordinal: 2,
    result_id: "result:61",
    selection_id: "selection-61",
    search_family_identity: "family-61",
    candidate_configuration_identity: "candidate-config-61",
    engine_configuration_identity: "engine-config-61",
    source_dataset_identity: "dataset-61",
    source_range_identity: "range-61",
    request_digest: "request-61",
    cache_key: "cache-61",
  };
  return {
    id: "ticket16-61",
    status: "QUEUED",
    created_at: "2026-10-01T00:00:00Z",
    updated_at: "2026-10-01T00:00:00Z",
    elapsed_seconds: 0,
    progress: 0,
    phase: "QUEUED",
    cancellation_requested: false,
    request: {
      project_id: identity.project_id,
      search_job_id: identity.search_job_id,
      candidate_ordinal: identity.candidate_ordinal,
      result_id: identity.result_id,
      selection_id: identity.selection_id,
      search_family_identity: identity.search_family_identity,
      candidate_configuration_identity: identity.candidate_configuration_identity,
      engine_configuration_identity: identity.engine_configuration_identity,
      source_dataset_identity: identity.source_dataset_identity,
      source_range_identity: identity.source_range_identity,
    },
    identity,
    ...overrides,
  };
};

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

  it("surfaces safe retry guidance from a typed Research API error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({
        detail: {
          code: "research_temporarily_unavailable",
          message: "Research is temporarily unavailable.",
          retryable: true,
          guidance: "Retry shortly and refresh jobs before resubmitting.",
        },
      }), { status: 503 })),
    );

    const error = await new FastApiResearchProjectClient()
      .getSearchJob("project-152", "search-152")
      .catch((reason: unknown) => reason);

    expect(error).toBeInstanceOf(ProjectError);
    expect((error as ProjectError).message).toContain("Research is temporarily unavailable.");
    expect((error as ProjectError).message).toContain("refresh jobs before resubmitting");
    expect((error as ProjectError).message).not.toContain("private database path");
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

describe("FastApiResearchProjectClient project resume cursor", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("persists the workflow cursor without sending a project revision", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({}), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await new FastApiResearchProjectClient().updateProjectResumeStep("project 148", "results");

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/studio/research/projects/project%20148/resume-step",
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ resume_step: "results" }),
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
      qualification_track: "symbol_specific" as const,
      qualification_policy_id: "candidate-qualification-policy/v1",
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
    expect((error as ProjectError).message).toContain("Candidate review is unavailable on the connected backend");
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

describe("FastApiResearchProjectClient Ticket 16 candidate jobs", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("creates, reattaches to, and cancels the exact project/search/trial job", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(ticket16Job()), { status: 202 }));
    vi.stubGlobal("fetch", fetchMock);
    const client = new FastApiResearchProjectClient();

    await client.createTicket16CandidateEvidenceJob("project 61", "search/61", 2, "result:61");
    await client.getTicket16CandidateEvidenceJob("project 61", "search/61", 2, "result:61");
    await client.cancelTicket16CandidateEvidenceJob("project 61", "search/61", 2, "result:61", "ticket16-61");

    expect(fetchMock.mock.calls).toEqual([
      ["/api/studio/research/projects/project%2061/search/jobs/search%2F61/trials/2/ticket16-job", { method: "POST" }],
      ["/api/studio/research/projects/project%2061/search/jobs/search%2F61/trials/2/ticket16-job", undefined],
      ["/api/studio/research/projects/project%2061/search/jobs/search%2F61/trials/2/ticket16-job/ticket16-61/cancel", { method: "POST" }],
    ]);
  });

  it("rejects a persisted job bound to a different result ordinal identity", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(ticket16Job({
      request: { ...ticket16Job().request, result_id: "result:stale" },
    })), { status: 200 })));

    await expect(new FastApiResearchProjectClient().getTicket16CandidateEvidenceJob(
      "project 61", "search/61", 2, "result:61",
    )).rejects.toMatchObject({ kind: "stale" });
  });

  it("rejects cancellation responses whose job ID differs from the requested job", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(ticket16Job({ id: "ticket16-other" })), { status: 200 })));

    await expect(new FastApiResearchProjectClient().cancelTicket16CandidateEvidenceJob(
      "project 61", "search/61", 2, "result:61", "ticket16-61",
    )).rejects.toMatchObject({ kind: "stale" });
  });

  it("reports missing walk-forward job controls from an older backend", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "Not Found" }), { status: 404 })));

    await expect(new FastApiResearchProjectClient().createTicket16CandidateEvidenceJob(
      "project 61", "search/61", 2, "result:61",
    )).rejects.toMatchObject({
      kind: "outdated",
      message: "Walk-forward jobs are unavailable on the connected backend. Contact the workspace owner for help.",
    });
  });
});
