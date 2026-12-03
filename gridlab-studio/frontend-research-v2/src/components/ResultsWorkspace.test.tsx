import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ResultsWorkspace } from "./ResultsWorkspace";
import { isResearchResultsPort } from "../research/port";
import type {
  ResearchGridTradeBarsResponse,
  ResearchProject,
  ResearchProjectPort,
  ResearchResultSectionResponse,
  ResearchResultsCatalogue,
  ResearchResultsPort,
  ResearchSelectedResult,
} from "../research/port";
import { evidenceFixture, exactBarsFor, withAggregatePoint } from "../test/gridTradeFixture";
import type { ResultSelectionRoute } from "../routing";

const PROJECT: ResearchProject = {
  id: "project-57",
  name: "Results project",
  revision: 7,
  lifecycle_state: "completed",
  resume_step: "results",
  created_at: "2026-08-30T08:00:00Z",
  updated_at: "2026-08-30T10:00:00Z",
  references: { search: "family-57", benchmark: "benchmark-selection-57" },
};

function catalogue(): ResearchResultsCatalogue {
  return {
    project_id: PROJECT.id,
    project_revision: PROJECT.revision,
    generated_at: "2026-08-30T10:00:00Z",
    supported_job_families: ["selected_configuration_run", "parameter_search_family", "benchmark"],
    unsupported_job_families: ["classic_experiments_job"],
    lifecycle_values: ["running", "completed", "failed", "cancelled", "interrupted", "partial", "stale"],
    sort_fields: ["updated_at", "created_at", "job_type", "lifecycle"],
    items: [
      {
        job_id: "search-57",
        job_type: "parameter_search_family",
        result_type: "search_candidate",
        lifecycle: "completed",
        source_status: "COMPLETED",
        created_at: "2026-08-30T09:00:00Z",
        updated_at: "2026-08-30T10:00:00Z",
        completed_at: "2026-08-30T10:00:00Z",
        progress: 100,
        phase: "COMPLETED",
        identities: {
          project: PROJECT.id,
          job: "search-57",
          family: "family-57",
          dataset: "dataset-57",
          configuration: "configuration-57",
        },
        provenance: { computed: false, source: "ticket57-test-fixture" },
        search_summary: {
          execution_mode: "parameter_search",
          fixed_assumptions: { allocation: "250 EUR" },
          benchmark_identity: "benchmark-selection-57",
          candidate_ordering: "trial_ordinal_no_ranking",
          planned_trials: 2,
          evaluated_trials: 2,
          completed_trials: 2,
          failed_trials: 0,
          executed_trials: 2,
          reused_trials: 0,
          rejected_trials: 0,
          duplicate_trials: 0,
          invalid_trials: 0,
          finalist_count: 0,
          holdout_exposed: false,
        },
        candidates: [{
          ordinal: 0,
          configuration_identity: "candidate-configuration-57",
          result_id: "research-result:57",
          lifecycle: "completed",
          eligibility_state: "NOT_EVALUATED",
          eligibility_reason: "Candidate hard gates and ranking have not been evaluated.",
          execution_state: "executed",
          stage: "BROAD_EXPLORATION",
          evidence_level: "discovery",
          hard_gate_state: "NOT_EVALUATED",
          ranking_eligible: false,
          finalist: false,
          net_return: 0.1,
          max_drawdown: -0.04,
          links: {
            project: "/projects/project-57",
            detail: "/results/search-57/0",
            result: "#/projects/project-57/results/search/search-57/trials/0?result=research-result%3A57",
          },
        }],
        links: {
          project: "/projects/project-57",
          detail: "/search/search-57",
        },
      },
      {
        job_id: "benchmark-failed",
        job_type: "benchmark",
        result_type: "none",
        lifecycle: "failed",
        source_status: "FAILED",
        created_at: "2026-08-30T08:00:00Z",
        updated_at: "2026-08-30T08:30:00Z",
        progress: 40,
        phase: "FAILED",
        failure_reason: "Dataset checksum changed.",
        identities: { project: PROJECT.id, job: "benchmark-failed" },
        provenance: { computed: false, source: "durable_benchmark_job" },
        candidates: [],
        links: { project: "/projects/project-57", detail: "/benchmarks/benchmark-failed" },
      },
      {
        job_id: "search-stale",
        job_type: "selected_configuration_run",
        result_type: "search_family",
        lifecycle: "stale",
        source_status: "COMPLETED",
        created_at: "2026-08-30T07:00:00Z",
        updated_at: "2026-08-30T07:30:00Z",
        progress: 100,
        phase: "COMPLETED",
        failure_reason: "Completed search evidence is missing from its immutable trial record.",
        identities: { project: PROJECT.id, job: "search-stale" },
        provenance: { computed: false, source: "durable_search_job" },
        candidates: [],
        links: { project: "/projects/project-57", detail: "/search/search-stale" },
      },
    ],
  };
}

function selectedResult(compatible = true): ResearchSelectedResult {
  return {
    result_id: "research-result:57",
    project_id: PROJECT.id,
    job_id: "search-57",
    job_type: "parameter_search_family",
    source_status: "COMPLETED",
    lifecycle: "completed",
    candidate_ordinal: 0,
    finalist: false,
    hard_gate_state: "NOT_EVALUATED",
    eligibility_state: "NOT_EVALUATED",
    eligibility_reason: "Backend admissibility has not been evaluated.",
    ranking_eligible: false,
    identities: {
      project: PROJECT.id,
      job: "search-57",
      family: "family-57",
      candidate: "candidate-configuration-57",
      result: "research-result:57",
      configuration: "candidate-configuration-57",
      dataset: "dataset-57",
      range: "range-57",
      benchmark: "benchmark-selection-57",
      engine: "gridlab-engine/57",
      build: "gridlab-studio-backend/57",
      schema_identity: "gridlab-run-evidence/v57",
    },
    search_parameters: { "grid.levels": 12 },
    fixed_assumptions: { allocation: "250 EUR", costs: "sealed" },
    configuration_summary: { "Grid levels": "12" },
    overview: {
      net_return: 0.1,
      final_equity: 275,
      max_drawdown: -0.04,
      fees_paid: 2.5,
      completed_paired_cycles: 3,
      terminal_result: {
        status: "not_triggered",
        final_base_holdings: 1.25,
        final_base_holdings_status: "retained_base_holdings",
      },
      inventory: {
        base_asset: "SOL",
        quote_asset: "EUR",
        initial_quote_allocation: 250,
        final_base_holdings: 1.25,
        final_quote_equity: 275,
        accounting_basis: "Canonical engine evidence.",
      },
      hard_gate_state: {
        outcome: "NOT_EVALUATED",
        reason: "No backend candidate hard-gate artifact is bound to this result.",
        blocking: true,
      },
      display: {
        net_return: "10.00%",
        final_equity: "275.0 EUR",
        max_drawdown: "-4.00%",
        fees_paid: "2.5 EUR",
        completed_paired_cycles: "3",
      },
      limitations: ["Reduced-scale evidence."],
    },
    benchmark_comparison: compatible ? {
      compatible: true,
      policy: "diagnostic_only_no_ranking",
      mismatches: {},
      differences: [{
        benchmark_artifact_id: "artifact-57",
        benchmark_kind: "buy_and_hold",
        benchmark_net_return: 0.08,
        candidate_net_return: 0.1,
        net_return_difference: 0.02,
        display_difference: "+2.00 percentage points",
      }],
      reason: "Compatible benchmark differences are diagnostic only.",
    } : {
      compatible: false,
      policy: "diagnostic_only_no_ranking",
      mismatches: { dataset: ["dataset-old", "dataset-57"] },
      differences: [],
      reason: "Benchmark differences are hidden because evidence is incompatible.",
    },
    provenance: {
      computed: false,
      source: "ticket57-test-fixture",
      schema_identity: "gridlab-run-evidence/v57",
      required_sections: ["engine"],
      unverified_sections: [],
      limitations: ["Reduced-scale evidence."],
    },
    sections: [
      "overview",
      "grid_and_trades",
      "performance",
      "regimes_and_adaptation",
      "robustness",
      "evidence_and_audit",
      "compare",
    ],
    section_states: [
      { key: "overview", label: "Overview", status: "available", reason: "Backend evidence." },
      { key: "grid_and_trades", label: "Grid & trades", status: "available", reason: "Canonical grid and trade evidence is available." },
      { key: "performance", label: "Performance", status: "available", reason: "Backend evidence." },
      { key: "regimes_and_adaptation", label: "Regimes & adaptation", status: "summary_only", reason: "Summary only." },
      { key: "robustness", label: "Robustness", status: "unavailable", reason: "Available in Ticket 59." },
      { key: "evidence_and_audit", label: "Evidence & audit", status: "available", reason: "Backend evidence." },
      { key: "compare", label: "Compare", status: compatible ? "available" : "unavailable", reason: "Backend compatibility." },
    ],
    limitations: ["Reduced-scale evidence."],
    links: {
      project: "/projects/project-57",
      detail: "/results/search-57/0",
      result: "#/projects/project-57/results/search/search-57/trials/0?result=research-result%3A57",
    },
  };
}

function resultsPort(overrides: Partial<ResearchResultsPort> = {}): ResearchResultsPort {
  return {
    loadResultsCatalogue: vi.fn(async () => catalogue()),
    getSelectedSearchResult: vi.fn(async () => selectedResult()),
    getBenchmarkResult: vi.fn(async () => selectedResult()),
    getSearchResultSection: vi.fn(async (_project, _job, ordinal, resultId, section) => ({
      result_id: resultId,
      project_id: "project-57",
      job_id: "search-57",
      candidate_ordinal: ordinal,
      section,
      payload: {},
    })),
    getSearchResultBars: vi.fn(async () => ({ status: "unavailable", bars: [] } as unknown as ResearchGridTradeBarsResponse)),
    ...overrides,
  };
}

describe("ResultsWorkspace", () => {
  it("renders an actionable empty state", async () => {
    const empty = { ...catalogue(), items: [] };
    render(<ResultsWorkspace port={resultsPort({ loadResultsCatalogue: async () => empty })} project={PROJECT} />);

    expect(await screen.findByRole("heading", { name: "No project results yet" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Run research" }).getAttribute("href")).toBe(
      "#/projects/project-57/research",
    );
  });

  it("filters typed lifecycle fields and keeps failure and stale reasons actionable", async () => {
    render(<ResultsWorkspace port={resultsPort()} project={PROJECT} />);
    expect(await screen.findByRole("heading", { name: "search-57" })).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Lifecycle"), { target: { value: "failed" } });
    expect(screen.getByRole("heading", { name: "benchmark-failed" })).toBeTruthy();
    expect(screen.getByText("Dataset checksum changed.")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "search-57" })).toBeNull();

    fireEvent.change(screen.getByLabelText("Lifecycle"), { target: { value: "stale" } });
    expect(screen.getByRole("heading", { name: "search-stale" })).toBeTruthy();
    expect(screen.getByText(/missing from its immutable trial record/i)).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Open search-stale/i })).toBeNull();
  });

  it("renders the backend candidate refusal reason without recomputing eligibility", async () => {
    render(<ResultsWorkspace port={resultsPort()} project={PROJECT} />);

    expect(
      await screen.findByText("Candidate hard gates and ranking have not been evaluated."),
    ).toBeTruthy();
    expect(screen.queryByText(/computed by the browser/i)).toBeNull();
  });

  it("loads the exact deep-linked candidate and renders backend display values", async () => {
    const port = resultsPort();
    const selection: ResultSelectionRoute = {
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    };
    render(<ResultsWorkspace port={port} project={PROJECT} selection={selection} />);

    expect(await screen.findByRole("heading", { name: "Selected result" })).toBeTruthy();
    expect(port.getSelectedSearchResult).toHaveBeenCalledWith(
      PROJECT.id,
      "search-57",
      0,
      "research-result:57",
    );
    expect(screen.getByText("10.00%")).toBeTruthy();
    expect(screen.getByText("-4.00%")).toBeTruthy();
    expect(screen.getByText("2.5 EUR")).toBeTruthy();
    expect(screen.getAllByText("NOT EVALUATED")).toHaveLength(2);
    expect(screen.getByText("Backend admissibility has not been evaluated.")).toBeTruthy();
    expect(screen.getAllByText("+2.00 percentage points")).toHaveLength(1);

    const navigation = screen.getByRole("navigation", { name: "Result sections" });
    expect(within(navigation).getAllByRole("link").map((link) => link.textContent)).toEqual([
      "Overview",
      "Grid & trades",
      "Performance",
      "Regimes & adaptation",
      "Robustness",
      "Evidence & audit",
      "Compare",
    ]);
  });

  it("does not render return differences when backend compatibility fails", async () => {
    const port = resultsPort({ getSelectedSearchResult: async () => selectedResult(false) });
    render(<ResultsWorkspace port={port} project={PROJECT} section="compare" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    expect(await screen.findByText(/differences are hidden because evidence is incompatible/i)).toBeTruthy();
    expect(screen.queryByText("+2.00 percentage points")).toBeNull();
  });

  it("changes result sections without requesting the same immutable result again", async () => {
    const port = resultsPort();
    const selection: ResultSelectionRoute = {
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    };
    const { rerender } = render(
      <ResultsWorkspace port={port} project={PROJECT} selection={selection} section="overview" />,
    );

    await screen.findByRole("heading", { name: "Selected result" });
    rerender(<ResultsWorkspace port={port} project={PROJECT} selection={{ ...selection }} section="compare" />);

    expect(await screen.findByRole("heading", { name: "Compare" })).toBeTruthy();
    expect(port.getSelectedSearchResult).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("link", { name: "Compare" }).getAttribute("aria-current")).toBe("page");
  });

  it("loads one detail partition per section and reuses the result-scoped cache", async () => {
    const getSection = vi.fn(async (_project, _job, ordinal, resultId, section) => ({
      result_id: resultId,
      project_id: "project-57",
      job_id: "search-57",
      candidate_ordinal: ordinal,
      section,
      payload: { loaded: true },
    }));
    const port = resultsPort({ getSearchResultSection: getSection });
    const selection: ResultSelectionRoute = {
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    };
    const { rerender } = render(
      <ResultsWorkspace port={port} project={PROJECT} selection={selection} section="performance" />,
    );
    expect(await screen.findByText(/Integrity-checked partition loaded/i)).toBeTruthy();
    expect(screen.getByText(/"loaded": true/)).toBeTruthy();
    expect(getSection).toHaveBeenCalledTimes(1);
    expect(getSection).toHaveBeenCalledWith(
      PROJECT.id,
      selection.jobId,
      selection.ordinal,
      selection.resultId,
      "performance",
    );

    rerender(<ResultsWorkspace port={port} project={PROJECT} selection={{ ...selection }} section="performance" />);
    expect(getSection).toHaveBeenCalledTimes(1);
  });

  it("shows an exact-result failure and never falls back to the latest catalogue item", async () => {
    const port = resultsPort({
      getSelectedSearchResult: vi.fn(async () => {
        throw new Error("Copied result identity does not match the persisted search trial.");
      }),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:wrong",
    }} />);

    expect(await screen.findByRole("heading", { name: "Result unavailable" })).toBeTruthy();
    expect(screen.getByText(/does not match the persisted search trial/i)).toBeTruthy();
    expect(port.loadResultsCatalogue).not.toHaveBeenCalled();
    expect(screen.getByRole("link", { name: "Back to Results" })).toBeTruthy();
  });

  it("reloads the exact result when the operator retries", async () => {
    const exact = vi.fn()
      .mockRejectedValueOnce(new Error("Backend unavailable."))
      .mockResolvedValueOnce(selectedResult());
    const port = resultsPort({ getSelectedSearchResult: exact });
    render(<ResultsWorkspace port={port} project={PROJECT} selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    await screen.findByRole("heading", { name: "Result unavailable" });
    fireEvent.click(screen.getByRole("button", { name: "Retry exact result" }));
    await waitFor(() => expect(exact).toHaveBeenCalledTimes(2));
    expect(await screen.findByRole("heading", { name: "Selected result" })).toBeTruthy();
  });

  it("does not let a slower previous deep link overwrite the current result", async () => {
    let resolveFirst!: (value: ResearchSelectedResult) => void;
    let resolveSecond!: (value: ResearchSelectedResult) => void;
    const first = new Promise<ResearchSelectedResult>((resolve) => { resolveFirst = resolve; });
    const second = new Promise<ResearchSelectedResult>((resolve) => { resolveSecond = resolve; });
    const exact = vi.fn((_projectId: string, _jobId: string, _ordinal: number, resultId: string) =>
      resultId === "research-result:first" ? first : second,
    );
    const port = resultsPort({ getSelectedSearchResult: exact });
    const { container, rerender } = render(
      <ResultsWorkspace port={port} project={PROJECT} selection={{
        kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:first",
      }} />,
    );

    rerender(<ResultsWorkspace port={port} project={PROJECT} selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 1, resultId: "research-result:second",
    }} />);
    resolveSecond({
      ...selectedResult(),
      result_id: "research-result:second",
      candidate_ordinal: 1,
    });
    await waitFor(() => expect(container.querySelector(".result-detail__id")?.textContent).toBe("research-result:second"));

    resolveFirst({ ...selectedResult(), result_id: "research-result:first" });
    await Promise.resolve();
    expect(container.querySelector(".result-detail__id")?.textContent).toBe("research-result:second");
  });

  it("renders the typed Ticket 58 explorer from the backend grid section payload", async () => {
    const port = resultsPort({
      getSearchResultSection: vi.fn(async (projectId, jobId, ordinal, resultId, section) => ({
        project_id: projectId,
        job_id: jobId,
        result_id: resultId,
        candidate_ordinal: ordinal,
        section,
        payload: evidenceFixture(),
      } as ResearchResultSectionResponse)),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="grid_and_trades" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);
    expect(await screen.findByRole("img", { name: /Evidence chart/ })).toBeTruthy();
    expect(within(screen.getByRole("img", { name: /Evidence chart/ })).getByRole("button", { name: /Buy fill 1 of order o1/ })).toBeTruthy();
  });

  it("never reuses a grid section cached for another project with the same job and result identifiers", async () => {
    const otherProject: ResearchProject = { ...PROJECT, id: "project-58-other" };
    const port = resultsPort({
      getSelectedSearchResult: vi.fn(async (projectId, jobId, _ordinal, resultId) => ({
        ...selectedResult(), project_id: projectId, job_id: jobId, result_id: resultId,
      })),
      getSearchResultSection: vi.fn(async (projectId, jobId, ordinal, resultId, section) => ({
        project_id: projectId,
        job_id: jobId,
        result_id: resultId,
        candidate_ordinal: ordinal,
        section,
        payload: { ...evidenceFixture(), identity: { ...evidenceFixture().identity, dataset_identity: `dataset-of-${projectId}` } },
      } as ResearchResultSectionResponse)),
    });
    const selection = { kind: "search_candidate" as const, jobId: "search-57", ordinal: 0, resultId: "research-result:57" };
    const { rerender } = render(<ResultsWorkspace port={port} project={PROJECT} section="grid_and_trades" selection={selection} />);
    await screen.findByRole("img", { name: /Evidence chart/ });

    rerender(<ResultsWorkspace port={port} project={otherProject} section="grid_and_trades" selection={selection} />);
    await waitFor(() => expect(port.getSearchResultSection).toHaveBeenCalledTimes(2));
    expect(vi.mocked(port.getSearchResultSection).mock.calls[1][0]).toBe(otherProject.id);
  });

  it("rejects a section whose identity does not match the requested immutable result", async () => {
    const port = resultsPort({
      getSearchResultSection: vi.fn(async (projectId, jobId, ordinal, _resultId, section) => ({
        project_id: projectId,
        job_id: jobId,
        result_id: "research-result:another-result",
        candidate_ordinal: ordinal,
        section,
        payload: evidenceFixture(),
      } as ResearchResultSectionResponse)),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="grid_and_trades" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);
    expect((await screen.findByRole("alert")).textContent).toContain("different immutable result");
    expect(screen.queryByRole("img", { name: /Evidence chart/ })).toBeNull();
  });

  it("rejects a Results port that cannot load detail sections before the workspace mounts", () => {
    const incomplete = {
      loadResultsCatalogue: vi.fn(),
      getSelectedSearchResult: vi.fn(),
      getBenchmarkResult: vi.fn(),
    } as unknown as ResearchProjectPort;
    expect(isResearchResultsPort(incomplete)).toBe(false);
    expect(isResearchResultsPort(incomplete)).toBe(false);
    expect(isResearchResultsPort({ ...incomplete, getSearchResultSection: vi.fn() } as unknown as ResearchProjectPort)).toBe(false);
    expect(isResearchResultsPort({ ...incomplete, getSearchResultSection: vi.fn(), getSearchResultBars: vi.fn() } as unknown as ResearchProjectPort)).toBe(true);
  });

  it("expands one aggregate point to exact bars only when the bars belong to the same immutable result", async () => {
    const base = evidenceFixture();
    const bars = vi.fn(async (projectId: string, jobId: string, ordinal: number, resultId: string, start: number, end: number) => ({
      section: "grid_and_trades",
      project_id: projectId,
      job_id: jobId,
      candidate_ordinal: ordinal,
      result_id: resultId,
      artifact_id: "artifact-58",
      artifact_digest: "digest-58",
      dataset_identity: "dataset-58",
      range_identity: "range-58",
      execution_identity: "execution-58",
      source_trace_identity: "trace-58",
      status: "computed",
      requested_start_bar_index: start,
      requested_end_bar_index: end,
      start_bar_index: start,
      end_bar_index: end,
      max_bars_per_request: 4096,
      bars: exactBarsFor(base, start, end),
    } as unknown as ResearchGridTradeBarsResponse));
    const port = resultsPort({
      getSearchResultSection: vi.fn(async (projectId, jobId, ordinal, resultId, section) => ({
        project_id: projectId,
        job_id: jobId,
        result_id: resultId,
        candidate_ordinal: ordinal,
        section,
        artifact_id: "artifact-58",
        payload: withAggregatePoint(base),
      } as ResearchResultSectionResponse)),
      getSearchResultBars: bars,
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="grid_and_trades" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);
    fireEvent.click(await screen.findByRole("button", { name: /Aggregate of 2 source bars, bars 0 to 1/ }));
    expect(await screen.findByText(/Exact source bars 0 to 1 are shown/)).toBeTruthy();
    expect(bars).toHaveBeenCalledWith(PROJECT.id, "search-57", 0, "research-result:57", 0, 1);
  });

  it("refuses exact bars that belong to a different immutable result", async () => {
    const base = evidenceFixture();
    const port = resultsPort({
      getSearchResultSection: vi.fn(async (projectId, jobId, ordinal, resultId, section) => ({
        project_id: projectId,
        job_id: jobId,
        result_id: resultId,
        candidate_ordinal: ordinal,
        section,
        artifact_id: "artifact-58",
        payload: withAggregatePoint(base),
      } as ResearchResultSectionResponse)),
      getSearchResultBars: vi.fn(async () => ({
        section: "grid_and_trades",
        project_id: PROJECT.id,
        job_id: "search-57",
        candidate_ordinal: 0,
        result_id: "research-result:another",
        artifact_id: "artifact-58",
        source_trace_identity: "trace-58",
        status: "computed",
        bars: exactBarsFor(base, 0, 1),
      } as unknown as ResearchGridTradeBarsResponse)),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="grid_and_trades" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);
    fireEvent.click(await screen.findByRole("button", { name: /Aggregate of 2 source bars, bars 0 to 1/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("different immutable result");
    expect(screen.queryByText(/Exact source bars 0 to 1 are shown/)).toBeNull();
  });
});
