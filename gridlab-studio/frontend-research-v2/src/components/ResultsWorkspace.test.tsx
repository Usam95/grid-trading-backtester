import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ResultsWorkspace } from "./ResultsWorkspace";
import { isResearchResultsPort, ProjectError } from "../research/port";
import type {
  ResearchGridTradeBarsResponse,
  ResearchCandidateEvidence,
  ResearchCandidateComparison,
  ResearchProject,
  ResearchProjectPort,
  ResearchResultSectionResponse,
  ResearchResultsCatalogue,
  ResearchResultsPort,
  ResearchSelectedResult,
  Ticket16CandidateEvidenceJob,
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
          candidate_ordering: "staged_hard_gated_ranking/v2",
          selection_metric_identity: "median_quarterly_return/v1",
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

function activeCatalogue(projectId = PROJECT.id): ResearchResultsCatalogue {
  const result = catalogue();
  result.project_id = projectId;
  const search = result.items?.find((item) => item.job_id === "search-57");
  if (!search) throw new Error("active Search fixture is incomplete");
  search.lifecycle = "running";
  search.source_status = "RUNNING";
  search.completed_at = null;
  search.progress = 42;
  search.phase = "EXECUTING";
  return result;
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
      { key: "robustness", label: "Robustness", status: "unavailable", reason: "Review this candidate's robustness evidence in the candidate evidence panel." },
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

function candidateEvidence(
  robustness: Partial<ResearchCandidateEvidence["robustness"]> = {},
  binding: "bound" | "unavailable" = "bound",
): ResearchCandidateEvidence {
  return {
    result_id: "research-result:57",
    project_id: "project-57",
    job_id: "search-57",
    candidate_ordinal: 0,
    binding_status: binding,
    binding_reason: binding === "bound" ? "Bound to this exact Search trial." : "Data selection is unavailable.",
    binding: binding === "bound"
      ? {
          project_id: "project-57",
          job_id: "search-57",
          candidate_ordinal: 0,
          result_id: "research-result:57",
          candidate_configuration_identity: "candidate-configuration-57",
          engine_configuration_identity: "engine-configuration-57",
          panel_execution_identity: "execution-configuration-57",
          dataset_identity: "dataset-57",
          range_identity: "range-57",
          producer_identity: "gridlab/ticket-46/panel-robustness-job/v1",
        }
      : null,
    panel_cache_key: binding === "bound" ? "cache-57" : null,
    robustness: {
      status: "not_submitted",
      reason: "No robustness evidence exists for this exact candidate yet.",
      qualification_track: "symbol_specific",
      ...robustness,
    },
  } as ResearchCandidateEvidence;
}

function completedRobustness(): Partial<ResearchCandidateEvidence["robustness"]> {
  return {
    status: "completed",
    reason: "Every required section is computed from canonical executions.",
    job_id: "panel-57",
    job_status: "COMPLETED",
    computed: true,
    provenance_kind: "COMPUTED",
    unverified_sections: [],
    populated_cells: 6,
    total_cells: 9,
    coverage_complete: false,
    calendar_coverage_complete: true,
    gate_outcome: "FAILED",
    gates: [
      { name: "panel_breadth", label: "Panel breadth", status: "PASSED", path: "panel.breadth_rule.passed", reason: "ok" },
      { name: "concentration", label: "Concentration", status: "FAILED", path: "concentration", reason: "share too high" },
      { name: "positive_regime_cells", label: "Positive regime cells", status: "MISSING", path: "gates.positive_regime_cells.passed", reason: "no evidence" },
    ],
    concentration: {
      gate_id: "ticket17-positive-regime-cell-net-result-share/v1",
      scope: "development_rolling_primary_test_folds",
      metric: "positive_regime_cell_net_pnl_share",
      units: { net_result: "EUR", share: "fraction" },
      numerator: 80,
      denominator: 100,
      share: 0.8,
      accepted_limit: 0.7,
      status: "FAILED",
      passed: false,
      positive_cell_results: [{ cell: "UPTREND:LOW", net_pnl: 60, source_execution_ids: ["exec-1"] }],
      source_execution_ids: ["exec-1"],
      reason: "specific positive-cell share reason",
      diagnostics: {
        max_symbol_share: 0.95,
        max_interval_share: 0.99,
        contributing_symbols: 3,
        contributing_intervals: 4,
      },
    },
    regime_cells: [
      { cell: "UPTREND:HIGH", trend: "UPTREND", volatility: "HIGH", status: "INSUFFICIENT_COVERAGE", reason: "never classified", calendar_months: 0, flow_adjusted_return: null },
      { cell: "SIDEWAYS:LOW", trend: "SIDEWAYS", volatility: "LOW", status: "VERIFIED", reason: null, calendar_months: 4, flow_adjusted_return: 0.02 },
    ],
    adaptation_states: [{ state: "UNCERTAIN", covered: false, calendar_months: 0 }],
    walk_forward: {
      schema: "walk-forward-return-activity-evidence/v1",
      identity: { artifact_id: "walk-forward-artifact-57" },
      candidate_identity: {
        search_configuration: "candidate-configuration-57",
        engine_configuration: "engine-configuration-57",
        source_dataset: "source-dataset-57",
      },
      development: {
        dataset_identity: "development-dataset-57",
        start: "2021-07-01T00:00:00+00:00",
        end_exclusive: "2025-07-01T00:00:00+00:00",
      },
      selection: {
        primary_path: "rolling_primary",
        expanding_influences_primary: false,
      },
      rolling_primary: {
        summary: {
          quarterly_positive: 6,
          linked_return: 0.12,
          linked_annualized_return: 0.03,
          drawdown: -0.08,
          completed_cycle_breadth: { total_finalized_cycles: 24 },
        },
        gates: {
          positive_quarters: { required: 6, actual: 6, passed: true },
        },
        failure_reasons: [],
        folds: [{
          fold: 1,
          training: {
            start: "2021-07-01T00:00:00+00:00",
            end_exclusive: "2022-07-01T00:00:00+00:00",
          },
          test: {
            start: "2022-07-01T00:00:00+00:00",
            end_exclusive: "2022-10-01T00:00:00+00:00",
          },
          configuration_identity: "rolling-fold-config-57",
          allocation_denominator: { value: 250, currency: "quote" },
          reset_proof: {
            cross_fold_state_carried: false,
            reset_identity: "fold-reset-57",
          },
          results: {
            flow_adjusted_return: 0.02,
            fees_paid: 1.25,
            completed_cycles: 4,
          },
        }],
      },
      expanding_sensitivity: {
        summary: {
          quarterly_positive: 5,
          linked_return: 0.04,
          linked_annualized_return: 0.01,
          drawdown: -0.12,
          completed_cycle_breadth: { total_finalized_cycles: 20 },
        },
        gates: {
          linked_annualized_return: { required: 0.03, actual: 0.01, passed: false },
        },
        failure_reasons: ["linked_annualized_return: required 0.03, actual 0.01"],
        folds: [{
          fold: 1,
          training: { start: "2021-07-01T00:00:00+00:00", end_exclusive: "2022-07-01T00:00:00+00:00" },
          test: { start: "2022-07-01T00:00:00+00:00", end_exclusive: "2022-10-01T00:00:00+00:00" },
          configuration_identity: "expanding-fold-config-57",
          allocation_denominator: { value: 250, currency: "quote" },
          reset_proof: { cross_fold_state_carried: false, reset_identity: "expanding-reset-57" },
          results: { flow_adjusted_return: -0.01, fees_paid: 2, completed_cycles: 3 },
        }],
      },
    },
    attribution: {
      buy_and_hold_base_appreciation: {
        value: 21.5,
        attribution: "benchmark_only",
        note: "Benchmark exposure is separate from realized grid economics.",
      },
      positive_realized_paired_cycle_evidence: {
        value: 12.5,
        cycles: 4,
        cycle_provenance: { computed: true, matches_trade_ledger: true },
      },
      regime_attribution: { attributed_to_cells: 10, unattributed_warmup: 2.5 },
    },
    panel_symbols: [{
      symbol: "BTCEUR",
      status: "VERIFIED",
      calendar_months: 48,
      required_months: 48,
      rolling_passed: true,
      expanding_passed: false,
      flow_adjusted_return: 0.12,
      reason: null,
    }],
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
    getCandidateEvidence: vi.fn(async () => candidateEvidence()),
    submitCandidateRobustnessJob: vi.fn(async () => candidateEvidence(completedRobustness())),
    getTicket16CandidateEvidenceJob: vi.fn(async () => { throw new ProjectError("not_found", "No walk-forward job."); }),
    createTicket16CandidateEvidenceJob: vi.fn(async () => ticket16CandidateJob()),
    cancelTicket16CandidateEvidenceJob: vi.fn(async () => ticket16CandidateJob({ status: "CANCELLED", phase: "CANCELLED" })),
    compareSearchCandidates: vi.fn(async () => ({
      project_id: PROJECT.id,
      policy: "diagnostic_only_no_ranking" as const,
      groups: [],
      exclusions: [],
      reason: "No compatible comparison group.",
    })),
    ...overrides,
  };
}

function ticket16CandidateJob(
  overrides: Partial<Ticket16CandidateEvidenceJob> = {},
  selection: { projectId?: string; jobId?: string; ordinal?: number; resultId?: string } = {},
): Ticket16CandidateEvidenceJob {
  const projectId = selection.projectId ?? PROJECT.id;
  const jobId = selection.jobId ?? "search-57";
  const ordinal = selection.ordinal ?? 0;
  const resultId = selection.resultId ?? "research-result:57";
  const request = {
    project_id: projectId,
    search_job_id: jobId,
    candidate_ordinal: ordinal,
    result_id: resultId,
    selection_id: "selection-57",
    search_family_identity: "family-57",
    candidate_configuration_identity: "candidate-config-57",
    engine_configuration_identity: "engine-config-57",
    source_dataset_identity: "dataset-57",
    source_range_identity: "range-57",
  };
  return {
    id: "ticket16-job-57",
    status: "QUEUED",
    created_at: "2026-09-01T00:00:00Z",
    updated_at: "2026-09-01T00:00:00Z",
    started_at: null,
    completed_at: null,
    elapsed_seconds: 0,
    progress: 0,
    phase: "QUEUED",
    checkpoint: null,
    error: null,
    cancellation_requested: false,
    request,
    identity: { ...request, request_digest: "request-57", cache_key: "cache-57" },
    artifact_id: null,
    capacity: null,
    ...overrides,
  } as Ticket16CandidateEvidenceJob;
}

describe("ResultsWorkspace", () => {
  it("renders an actionable empty state", async () => {
    const empty = { ...catalogue(), items: [] };
    render(<ResultsWorkspace port={resultsPort({ loadResultsCatalogue: async () => empty })} project={PROJECT} />);

    expect(await screen.findByRole("heading", { name: "No project results yet" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Run research" }).getAttribute("href")).toBe(
      "#/projects/project-57/research",
    );
    expect(screen.queryByRole("link", { name: "Open Classic research history" })).toBeNull();
  });

  it("keeps Results polling single-flight and stops after the active job becomes terminal", async () => {
    vi.useFakeTimers();
    try {
      const active = activeCatalogue();
      const terminal = catalogue();
      let resolveRefresh!: (value: ResearchResultsCatalogue) => void;
      const refresh = new Promise<ResearchResultsCatalogue>((resolve) => { resolveRefresh = resolve; });
      const load = vi.fn()
        .mockResolvedValueOnce(active)
        .mockImplementationOnce(() => refresh);
      const port = resultsPort({ loadResultsCatalogue: load });
      render(<ResultsWorkspace port={port} project={PROJECT} />);

      await act(async () => { await Promise.resolve(); });
      expect(screen.getByText("search-57", { selector: "dd > code" })).toBeTruthy();
      expect(load).toHaveBeenCalledTimes(1);

      await act(async () => { await vi.advanceTimersByTimeAsync(4_000); });
      expect(load).toHaveBeenCalledTimes(2);
      fireEvent.click(screen.getByRole("button", { name: "Refresh Results" }));
      await act(async () => { await vi.advanceTimersByTimeAsync(40_000); });
      expect(load).toHaveBeenCalledTimes(2);

      await act(async () => { resolveRefresh(terminal); await refresh; });
      expect(screen.getAllByText("COMPLETED").length).toBeGreaterThan(0);
      await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
      expect(load).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("retains the last catalogue and backs off after a polling error", async () => {
    vi.useFakeTimers();
    try {
      const active = activeCatalogue();
      const terminal = catalogue();
      const load = vi.fn()
        .mockResolvedValueOnce(active)
        .mockRejectedValueOnce(new Error("temporary catalogue failure"))
        .mockResolvedValueOnce(terminal);
      render(<ResultsWorkspace port={resultsPort({ loadResultsCatalogue: load })} project={PROJECT} />);

      await act(async () => { await Promise.resolve(); });
      expect(screen.getByText("search-57", { selector: "dd > code" })).toBeTruthy();
      await act(async () => { await vi.advanceTimersByTimeAsync(4_000); });

      expect(load).toHaveBeenCalledTimes(2);
      expect(screen.getByText("search-57", { selector: "dd > code" })).toBeTruthy();
      expect(screen.getByText(/Showing the last loaded Results/)).toBeTruthy();
      expect(screen.queryByText("Loading project results…")).toBeNull();

      await act(async () => { await vi.advanceTimersByTimeAsync(4_000); });
      expect(load).toHaveBeenCalledTimes(2);
      await act(async () => { await vi.advanceTimersByTimeAsync(4_000); });
      expect(load).toHaveBeenCalledTimes(3);
      expect(screen.getAllByText("COMPLETED").length).toBeGreaterThan(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("pauses automatic Results polling while hidden and resumes when visible", async () => {
    vi.useFakeTimers();
    const descriptor = Object.getOwnPropertyDescriptor(document, "visibilityState");
    let visibility: DocumentVisibilityState = "hidden";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
    try {
      const load = vi.fn()
        .mockResolvedValueOnce(activeCatalogue())
        .mockResolvedValueOnce(catalogue());
      render(<ResultsWorkspace port={resultsPort({ loadResultsCatalogue: load })} project={PROJECT} />);
      await act(async () => { await Promise.resolve(); });
      await act(async () => { await vi.advanceTimersByTimeAsync(20_000); });
      expect(load).toHaveBeenCalledTimes(1);

      visibility = "visible";
      await act(async () => {
        document.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(load).toHaveBeenCalledTimes(2);
    } finally {
      if (descriptor) Object.defineProperty(document, "visibilityState", descriptor);
      else Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
      vi.useRealTimers();
    }
  });

  it("ignores a prior project's late catalogue and loads the current project's data", async () => {
    let resolveFirst!: (value: ResearchResultsCatalogue) => void;
    let resolveSecond!: (value: ResearchResultsCatalogue) => void;
    const first = new Promise<ResearchResultsCatalogue>((resolve) => { resolveFirst = resolve; });
    const second = new Promise<ResearchResultsCatalogue>((resolve) => { resolveSecond = resolve; });
    const load = vi.fn()
      .mockImplementationOnce(() => first)
      .mockImplementationOnce(() => second);
    const port = resultsPort({ loadResultsCatalogue: load });
    const otherProject = { ...PROJECT, id: "project-58", name: "Second Results project" };
    const rendered = render(<ResultsWorkspace port={port} project={PROJECT} />);

    await act(async () => { await Promise.resolve(); });
    expect(load).toHaveBeenCalledTimes(1);
    rendered.rerender(<ResultsWorkspace port={port} project={otherProject} />);
    await act(async () => { await Promise.resolve(); });
    expect(load).toHaveBeenCalledTimes(1);

    await act(async () => { resolveFirst(catalogue()); await first; });
    await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("search-57", { selector: "dd > code" })).toBeNull();
    const emptyCurrentProject = { ...catalogue(), project_id: otherProject.id, items: [] };
    await act(async () => { resolveSecond(emptyCurrentProject); await second; });

    expect(await screen.findByRole("heading", { name: "No project results yet" })).toBeTruthy();
    expect(screen.queryByText("search-57", { selector: "dd > code" })).toBeNull();
  });

  it("hides a loaded prior project's catalogue while the new project loads", async () => {
    let resolveCurrent!: (value: ResearchResultsCatalogue) => void;
    const current = new Promise<ResearchResultsCatalogue>((resolve) => { resolveCurrent = resolve; });
    const load = vi.fn()
      .mockResolvedValueOnce(activeCatalogue())
      .mockImplementationOnce(() => current);
    const port = resultsPort({ loadResultsCatalogue: load });
    const otherProject = { ...PROJECT, id: "project-59", name: "Third Results project" };
    const rendered = render(<ResultsWorkspace port={port} project={PROJECT} />);

    await act(async () => { await Promise.resolve(); });
    expect(screen.getByText("search-57", { selector: "dd > code" })).toBeTruthy();

    rendered.rerender(<ResultsWorkspace port={port} project={otherProject} />);
    expect(screen.queryByText("search-57", { selector: "dd > code" })).toBeNull();
    expect(screen.getByText("Loading project results…")).toBeTruthy();

    const emptyCurrentProject = { ...catalogue(), project_id: otherProject.id, items: [] };
    await act(async () => { resolveCurrent(emptyCurrentProject); await current; });
    expect(await screen.findByRole("heading", { name: "No project results yet" })).toBeTruthy();
  });

  it("shows the selection metric recorded in Search evidence", async () => {
    render(<ResultsWorkspace port={resultsPort()} project={PROJECT} />);

    fireEvent.click(await screen.findByText("Search family inputs"));

    expect(screen.getByText("Median quarterly return (development)")).toBeTruthy();
  });

  it("does not infer a selection metric for legacy Search evidence", async () => {
    const legacy = catalogue();
    const summary = legacy.items?.[0]?.search_summary;
    if (summary) summary.selection_metric_identity = null;
    render(<ResultsWorkspace port={resultsPort({ loadResultsCatalogue: async () => legacy })} project={PROJECT} />);

    fireEvent.click(await screen.findByText("Search family inputs"));

    expect(screen.getByText("Not recorded for this Search family")).toBeTruthy();
  });

  it("filters typed lifecycle fields and keeps failure and stale reasons actionable", async () => {
    render(<ResultsWorkspace port={resultsPort()} project={PROJECT} />);
    expect(await screen.findByText("search-57", { selector: "dd > code" })).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Lifecycle"), { target: { value: "failed" } });
    expect(screen.getByText("benchmark-failed", { selector: "dd > code" })).toBeTruthy();
    expect(screen.getByText("Dataset checksum changed.")).toBeTruthy();
    expect(screen.queryByText("search-57", { selector: "dd > code" })).toBeNull();

    fireEvent.change(screen.getByLabelText("Lifecycle"), { target: { value: "stale" } });
    expect(screen.getByText("search-stale", { selector: "dd > code" })).toBeTruthy();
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

  it("presents archive-derived calendar coverage and keeps the locked holdout sealed", async () => {
    const readiness = {
      status: "ready",
      calendar_identity: "ticket118-calendar:archive-window-2023-04-2026-12",
      calendar_start: "2023-04-01T00:00:00Z",
      calendar_end_exclusive: "2026-12-01T00:00:00Z",
      development_start: "2023-04-01T00:00:00Z",
      development_end_exclusive: "2026-02-01T00:00:00Z",
      locked_holdout_start: "2026-02-01T00:00:00Z",
      locked_holdout_end_exclusive: "2026-12-01T00:00:00Z",
      development_months: 34,
      locked_holdout_months: 10,
      training_months: 22,
      rolling_test_folds: 4,
      test_months: 3,
      required_panel_members: 4,
      canonical_panel_symbols: ["BTCEUR", "ETHEUR", "SOLEUR", "XRPEUR", "ADAEUR"],
      proposed_symbol: "BTCEUR",
      eligible_symbols: ["BTCEUR", "ETHEUR", "SOLEUR", "XRPEUR", "ADAEUR"],
      search_range_start: "2025-06-01T00:00:00Z",
      search_range_end_exclusive: "2025-07-01T00:00:00Z",
      search_range_in_development: true,
      symbols: [{
        symbol: "BTCEUR",
        dataset_id: "archive:BTCEUR",
        status: "covered",
        analysis_ranges: [{ start: "2023-04-01T00:00:00Z", end: "2026-12-01T00:00:00Z" }],
        failure_reasons: [],
      }],
      locked_holdout_status: "NOT_EVALUATED",
      holdout_values_exposed: false,
      reason: "The development calendar is derived from local archive coverage.",
    } as NonNullable<ResearchCandidateEvidence["calendar_readiness"]>;
    render(<ResultsWorkspace port={resultsPort({
      getCandidateEvidence: vi.fn(async () => ({
        ...candidateEvidence(),
        calendar_readiness: readiness,
      })),
    })} project={PROJECT} selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} section="robustness" />);

    expect(await screen.findByRole("heading", { name: "Candidate calendar readiness" })).toBeTruthy();
    expect(screen.getByText(readiness.calendar_identity)).toBeTruthy();
    expect(screen.getByText("2023-04-01T00:00:00Z – 2026-02-01T00:00:00Z")).toBeTruthy();
    expect(screen.getByText(/34 months · 22-month training · 4 × 3-month rolling tests/)).toBeTruthy();
    expect(screen.getByText("NOT_EVALUATED · 10 months · values exposed: No")).toBeTruthy();
    expect(screen.getByText("This calendar does not establish an unseen holdout. Historical exposure must be checked separately; reserved values remain unevaluated here.")).toBeTruthy();
    expect(screen.getByText(/BTCEUR, ETHEUR, SOLEUR, XRPEUR, ADAEUR/)).toBeTruthy();
  });

  it("shows stale Ticket 17 identity and failure reasons without presenting historical gates as current", async () => {
    const staleEvidence = candidateEvidence({
      status: "stale",
      reason: "Saved evidence no longer matches the selected candidate.",
      freshness: "stale",
      failure_reasons: ["range_identity mismatch: expected range-57, stored range-56"],
      computed: true,
      provenance_kind: "COMPUTED",
      gate_outcome: "NOT_EVALUATED",
      gates: [{
        name: "panel_breadth",
        label: "Panel breadth",
        status: "PASSED",
        path: "panel.breadth_rule.passed",
        reason: "Historical result passed this gate.",
      }],
      identities: { artifact: "ticket17-artifact:range-56" },
    });
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () => staleEvidence),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    expect(await screen.findByRole("heading", { name: "Robustness" })).toBeTruthy();
    expect(await screen.findByText("Evidence freshness")).toBeTruthy();
    expect(screen.getByText("range_identity mismatch: expected range-57, stored range-56")).toBeTruthy();
    expect(screen.getByText("ticket17-artifact:range-56")).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Robustness gate matrix" })).toBeNull();
    expect(screen.queryByText("Historical result passed this gate.")).toBeNull();
  });

  it("hides prior candidate evidence during a result switch and rejects a mismatched response identity", async () => {
    const firstEvidence = candidateEvidence({
      ...completedRobustness(),
      identities: { artifact: "ticket17-artifact-57" },
    });
    let resolveSecond!: (value: ResearchCandidateEvidence) => void;
    const secondResponse = new Promise<ResearchCandidateEvidence>((resolve) => {
      resolveSecond = resolve;
    });
    const getEvidence = vi.fn(async (
      _projectId: string,
      _jobId: string,
      _ordinal: number,
      resultId: string,
    ): Promise<ResearchCandidateEvidence> =>
      resultId === "research-result:57" ? firstEvidence : secondResponse,
    );
    const port = resultsPort({
      getSelectedSearchResult: vi.fn(async (
        _projectId: string,
        jobId: string,
        ordinal: number,
        resultId: string,
      ): Promise<ResearchSelectedResult> => ({
          ...selectedResult(),
          job_id: jobId,
          candidate_ordinal: ordinal,
          result_id: resultId,
        })),
      getCandidateEvidence: getEvidence,
    });
    const { rerender } = render(
      <ResultsWorkspace
        port={port}
        project={PROJECT}
        section="robustness"
        selection={{ kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57" }}
      />,
    );

    expect(await screen.findByText("ticket17-artifact-57")).toBeTruthy();
    rerender(
      <ResultsWorkspace
        port={port}
        project={PROJECT}
        section="robustness"
        selection={{ kind: "search_candidate", jobId: "search-57", ordinal: 1, resultId: "research-result:58" }}
      />,
    );
    await waitFor(() => expect(getEvidence).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("ticket17-artifact-57")).toBeNull();

    resolveSecond(firstEvidence);
    expect((await screen.findByRole("alert")).textContent).toContain(
      "Evidence response identity does not match the selected Search result.",
    );
    expect(screen.queryByText("ticket17-artifact-57")).toBeNull();
  });

  it("links each robustness summary to its exact upstream audit record without losing result context", async () => {
    const evidence = candidateEvidence(completedRobustness());
    const panelRecord = {
      key: "panel_breadth",
      label: "Cross-symbol panel breadth",
      artifact_identity: "ticket17-artifact-57",
      artifact_path: "panel",
      upstream_identities: {
        walk_forward: "walk-forward-artifact-57",
        development_dataset: "development-dataset-57",
      },
      evidence_kind: "COMPUTED",
      provenance: { computed: true, source: "canonical executions" },
      dimensions: { symbols: ["BTCEUR"], required_months: 48 },
      summary: { symbols: 5 },
      freshness: "current" as const,
      computation_status: "computed" as const,
      gates: [{ name: "panel_breadth", label: "Panel breadth", status: "PASSED" as const, path: "panel.breadth_rule.passed", reason: "ok" }],
      failure_reasons: [],
    };
    evidence.robustness.audit_records = [
      panelRecord,
      {
        ...panelRecord,
        key: "panel_symbol_BTCEUR",
        label: "Panel result · BTCEUR",
        artifact_path: "panel.symbol_results[BTCEUR]",
        dimensions: { symbol: "BTCEUR", calendar_months: 48, required_months: 48 },
      },
      {
        ...panelRecord,
        key: "regime_cell_UPTREND_HIGH",
        label: "Regime cell · UPTREND:HIGH",
        artifact_path: "regimes.cells[UPTREND:HIGH]",
        dimensions: { cell: "UPTREND:HIGH", calendar_months: 5 },
      },
      {
        ...panelRecord,
        key: "walk_forward_BTCEUR_rolling_primary",
        label: "Rolling-primary walk-forward · BTCEUR",
        artifact_path: "panel.symbol_results[BTCEUR].walk_forward.rolling_primary",
        upstream_identities: { walk_forward_artifact: "walk-forward-artifact-57" },
        dimensions: { symbol: "BTCEUR", path: "rolling_primary" },
      },
      {
        ...panelRecord,
        key: "walk_forward_BTCEUR_rolling_primary_fold_1",
        label: "Rolling-primary fold 1 · BTCEUR",
        artifact_path: "panel.symbol_results[BTCEUR].walk_forward.rolling_primary.folds[1]",
        upstream_identities: { walk_forward_artifact: "walk-forward-artifact-57" },
        dimensions: { symbol: "BTCEUR", path: "rolling_primary", fold: 1 },
      },
      { ...panelRecord, key: "concentration", label: "Result concentration", artifact_path: "concentration" },
      { ...panelRecord, key: "stress_combined", label: "Combined adverse execution stress", artifact_path: "stress.combined" },
    ];

    render(
      <ResultsWorkspace
        port={resultsPort({
          getSelectedSearchResult: vi.fn(async () => ({
            ...selectedResult(),
            links: { ...selectedResult().links, result: undefined },
          })),
          getCandidateEvidence: vi.fn(async () => evidence),
        })}
        project={PROJECT}
        selection={{ kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57" }}
        section="robustness"
      />,
    );

    const link = await screen.findByRole("link", { name: "Audit cross-symbol panel breadth" });
    expect(link.getAttribute("href")).toBe(
      "#/projects/project-57/results/search/search-57/trials/0?result=research-result%3A57&section=evidence_and_audit&audit=panel_breadth",
    );
    expect(screen.getByRole("link", { name: "Review BTCEUR panel evidence" }).getAttribute("href"))
      .toContain("audit=panel_symbol_BTCEUR");
    expect(screen.getByRole("link", { name: "Review rolling-primary summary evidence" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary");
    expect(screen.getByRole("link", { name: "Audit walk-forward evidence kind" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary");
    expect(screen.getByRole("link", { name: "Audit walk-forward computation status" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary");
    expect(screen.getByRole("link", { name: "Audit Search candidate configuration identity" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary");
    expect(screen.getByRole("link", { name: "Audit development coverage range" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary");
    expect(screen.getByRole("link", { name: "Audit source walk-forward artifact identity" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary");
    expect(screen.getByRole("link", { name: "Review fold 1 evidence" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary_fold_1");
    expect(screen.getByRole("link", { name: "Audit fold 1 windows" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary_fold_1");
    expect(screen.getByRole("link", { name: "Audit fold 1 reset proof" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary_fold_1");
    expect(screen.getByRole("link", { name: "Audit fold 1 reset identity" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary_fold_1");
    expect(screen.getByRole("link", { name: "Audit fold 1 configuration identity" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary_fold_1");
    expect(screen.getByRole("link", { name: "Audit rolling-primary positive-fold" }).getAttribute("href"))
      .toContain("audit=walk_forward_BTCEUR_rolling_primary");
    expect(screen.getByRole("link", { name: "Audit BTCEUR coverage" }).getAttribute("href"))
      .toContain("audit=panel_symbol_BTCEUR");
    fireEvent.click(screen.getByText("Concentration, adverse execution, combined stress, and invariants"));
    expect(screen.getByRole("link", { name: "Audit maximum symbol share diagnostic" }).getAttribute("href"))
      .toContain("audit=concentration");
    expect(screen.getByText("Positive regime-cell net-result concentration")).toBeTruthy();
    expect(screen.getByText("Positive-cell net result").closest("div")?.textContent).toContain("80");
    expect(screen.getByText("Total positive-cell net result").closest("div")?.textContent).toContain("100");
    expect(screen.getByText("Maximum month share")).toBeTruthy();
    expect(screen.getByText("Diagnostics (not admission gates)")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Audit combined stress result" }).getAttribute("href"))
      .toContain("audit=stress_combined");
  });

  it("labels missing concentration evidence as not evaluated", async () => {
    const evidence = candidateEvidence(completedRobustness());
    evidence.robustness.concentration = null;
    const { container } = render(
      <ResultsWorkspace
        port={resultsPort({ getCandidateEvidence: vi.fn(async () => evidence) })}
        project={PROJECT}
        selection={{ kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57" }}
        section="robustness"
      />,
    );

    fireEvent.click(await screen.findByText("Concentration, adverse execution, combined stress, and invariants"));

    expect(within(container).getByText("Gate status").closest("div")?.textContent)
      .toBe("Gate statusNot evaluated");
  });

  it("links each regime cell and adaptation state to its own audit record", async () => {
    const evidence = candidateEvidence(completedRobustness());
    const shared = {
      label: "Evidence record",
      artifact_identity: "ticket17-artifact-57",
      artifact_path: "evidence",
      upstream_identities: { development_dataset: "development-dataset-57" },
      evidence_kind: "COMPUTED",
      provenance: { computed: true, source: "canonical executions" },
      summary: {},
      freshness: "current" as const,
      computation_status: "computed" as const,
      gates: [],
      failure_reasons: [],
    };
    evidence.robustness.audit_records = [
      { ...shared, key: "regime_cell_UPTREND_HIGH", label: "Regime cell · UPTREND:HIGH", dimensions: { cell: "UPTREND:HIGH", calendar_months: 0 } },
      { ...shared, key: "adaptation_state_UNCERTAIN", label: "Adaptation state · UNCERTAIN", dimensions: { state: "UNCERTAIN", calendar_months: 0 } },
    ];
    render(
      <ResultsWorkspace
        port={resultsPort({ getCandidateEvidence: vi.fn(async () => evidence) })}
        project={PROJECT}
        selection={{ kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57" }}
        section="regimes_and_adaptation"
      />,
    );

    expect((await screen.findByRole("link", { name: "Audit UPTREND:HIGH classified test days" })).getAttribute("href"))
      .toContain("audit=regime_cell_UPTREND_HIGH");
    expect((await screen.findByRole("link", { name: "Review UPTREND:HIGH evidence" })).getAttribute("href"))
      .toContain("audit=regime_cell_UPTREND_HIGH");
    expect(screen.getByRole("link", { name: "Review UNCERTAIN adaptation evidence" }).getAttribute("href"))
      .toContain("audit=adaptation_state_UNCERTAIN");
  });

  it("opens the exact upstream audit record selected by its deep link", async () => {
    const evidence = candidateEvidence({
      ...completedRobustness(),
      qualification_track: "symbol_specific",
    });
    evidence.robustness.audit_records = [{
      key: "regime_cell_UPTREND_HIGH",
      label: "Regime cell · UPTREND:HIGH",
      artifact_identity: "artifact-regime-57",
      artifact_path: "regimes.cells[UPTREND:HIGH]",
      upstream_identities: { source_dataset: "development-dataset-57" },
      evidence_kind: "COMPUTED",
      provenance: { computed: true, source: "canonical panel execution" },
      dimensions: { cell: "UPTREND:HIGH", calendar_months: 5 },
      summary: { flow_adjusted_return: 0.02 },
      freshness: "current",
      computation_status: "computed",
      gates: [{ name: "positive_regime_cells", label: "Positive regime cells", status: "PASSED", path: "regimes.cells", reason: "ok" }],
      failure_reasons: [],
    }];
    let resolveEvidence!: (value: ResearchCandidateEvidence) => void;
    const pendingEvidence = new Promise<ResearchCandidateEvidence>((resolve) => {
      resolveEvidence = resolve;
    });
    const getCandidateEvidence = vi.fn(() => pendingEvidence);
    render(
      <ResultsWorkspace
        port={resultsPort({ getCandidateEvidence })}
        project={PROJECT}
        selection={{ kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57" }}
        section="evidence_and_audit"
        auditRecordKey="regime_cell_UPTREND_HIGH"
      />,
    );

    await waitFor(() => expect(getCandidateEvidence).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: "Regime cell · UPTREND:HIGH" })).toBeNull();
    await act(async () => {
      resolveEvidence(evidence);
      await pendingEvidence;
    });
    const record = await screen.findByRole("heading", { name: "Regime cell · UPTREND:HIGH" });
    expect(record.closest("article")?.querySelector("details")?.open).toBe(true);
    await waitFor(() => expect(document.activeElement).toBe(record.closest("article")));
    expect(screen.getByText(/artifact-regime-57/)).toBeTruthy();
    expect(screen.getByText(/development-dataset-57/)).toBeTruthy();
  });

  it("labels rolling and expanding walk-forward evidence as development-only", async () => {
    const baseWalkForward = completedRobustness().walk_forward as Record<string, unknown>;
    const evidence = candidateEvidence({
      ...completedRobustness(),
      walk_forward: {
        ...baseWalkForward,
        provenance: {
          computed: true,
          kind: "COMPUTED",
          development_only: true,
          holdout_exposed: false,
        },
      },
    });
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () => evidence),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    const walkForward = await screen.findByRole("region", {
      name: "Walk-forward: rolling-primary and expanding sensitivity",
    });
    expect(within(walkForward).getByText("Walk-forward evidence kind")).toBeTruthy();
    expect(within(walkForward).getByText("Development-only evidence")).toBeTruthy();
    expect(within(walkForward).getByText("Holdout values exposed")).toBeTruthy();
    expect(within(walkForward).getByText("COMPUTED", { exact: true })).toBeTruthy();
    expect(
      within(walkForward).getByText("Development-only evidence").parentElement?.textContent,
    ).toContain("Yes");
    expect(
      within(walkForward).getByText("Holdout values exposed").parentElement?.textContent,
    ).toContain("No");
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

  it("offers a download scoped to the exact selected Search result", async () => {
    const port = resultsPort();
    render(<ResultsWorkspace port={port} project={PROJECT} selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    const link = await screen.findByRole("link", { name: "Download result evidence" });
    expect(link.getAttribute("href")).toBe(
      `/api/studio/research/projects/${encodeURIComponent(PROJECT.id)}/results/search-jobs/search-57/trials/0/export?result_id=research-result%3A57`,
    );
    expect(link.hasAttribute("download")).toBe(true);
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

  it("submits exact candidate references and renders backend comparison groups and exclusions", async () => {
    const compareCatalogue = catalogue();
    const searchItem = (compareCatalogue.items ?? []).find((item) => item.job_id === "search-57");
    const candidateTemplate = searchItem?.candidates?.[0];
    if (!searchItem || !candidateTemplate) throw new Error("comparison fixture is incomplete");
    searchItem.candidates = [
      ...(searchItem.candidates ?? []),
      {
        ...candidateTemplate,
        ordinal: 1,
        configuration_identity: "candidate-configuration-58",
        result_id: "research-result:58",
      },
      {
        ...candidateTemplate,
        ordinal: 2,
        configuration_identity: "candidate-configuration-59",
        result_id: "research-result:59",
      },
    ];
    const dimensions = {
      dataset_identity: "dataset-57",
      range_identity: "range-57",
      execution_identity: "execution-57",
      allocation_identity: "allocation-57",
      fee_identity: "fees-57",
      benchmark_identity: "benchmark-57",
      evidence_identity: "evidence-57",
    };
    const comparison: ResearchCandidateComparison = {
      project_id: PROJECT.id,
      policy: "diagnostic_only_no_ranking",
      reason: "Exact-identity cohorts are diagnostic only; candidates were not ranked.",
      groups: [{
        dimensions,
        candidates: [
          {
            candidate: { job_id: "search-57", candidate_ordinal: 0, result_id: "research-result:57" },
            identities: selectedResult().identities,
            evidence_kind: "canonical_search_trial",
            hard_gate_state: "FAILED",
            eligibility_state: "INELIGIBLE",
            eligibility_reason: "A backend gate failed.",
            ranking_eligible: false,
            net_return: 0.1,
            max_drawdown: -0.04,
            fees_paid: 2.5,
            completed_paired_cycles: 3,
          },
          {
            candidate: { job_id: "search-57", candidate_ordinal: 1, result_id: "research-result:58" },
            identities: {
              ...selectedResult().identities,
              candidate: "candidate-configuration-58",
              result: "research-result:58",
            },
            evidence_kind: "canonical_search_trial",
            hard_gate_state: "PASSED",
            eligibility_state: "ELIGIBLE",
            eligibility_reason: "Backend gates passed.",
            ranking_eligible: true,
            net_return: 0.12,
            max_drawdown: -0.03,
            fees_paid: 2.1,
            completed_paired_cycles: 4,
          },
        ],
      }],
      exclusions: [{
        candidate: { job_id: "search-57", candidate_ordinal: 2, result_id: "research-result:59" },
        dimensions: { ...dimensions, fee_identity: "stale-fees-59" },
        reasons: ["Fee identity differs; this result is not aligned with the selected cohort."],
      }],
    };
    const compare = vi.fn(async () => comparison);
    const port = resultsPort({
      loadResultsCatalogue: vi.fn(async () => compareCatalogue),
      compareSearchCandidates: compare,
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="compare" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    expect(await screen.findByRole("heading", { name: "Search candidate comparison" })).toBeTruthy();
    fireEvent.click(await screen.findByLabelText("search-57 candidate 2 (research-result:58)"));
    fireEvent.click(screen.getByLabelText("search-57 candidate 3 (research-result:59)"));
    fireEvent.click(screen.getByRole("button", { name: "Compare selected candidates" }));

    await waitFor(() => expect(compare).toHaveBeenCalledWith(PROJECT.id, {
      candidates: [
        { job_id: "search-57", candidate_ordinal: 0, result_id: "research-result:57" },
        { job_id: "search-57", candidate_ordinal: 1, result_id: "research-result:58" },
        { job_id: "search-57", candidate_ordinal: 2, result_id: "research-result:59" },
      ],
    }));
    expect(await screen.findByRole("heading", { name: "Compatible result group 1" })).toBeTruthy();
    expect(screen.getByText("fees-57")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Excluded results" })).toBeTruthy();
    expect(screen.getByText(/Fee identity differs/)).toBeTruthy();
    expect(screen.getByText(/candidates were not ranked/i)).toBeTruthy();
    const netReturnLinks = screen.getAllByRole("link", { name: "Audit net return" });
    expect(netReturnLinks).toHaveLength(2);
    expect(netReturnLinks[0].getAttribute("href")).toBe(
      "#/projects/project-57/results/search/search-57/trials/0?result=research-result%3A57&section=evidence_and_audit",
    );
    expect(netReturnLinks[1].getAttribute("href")).toBe(
      "#/projects/project-57/results/search/search-57/trials/1?result=research-result%3A58&section=evidence_and_audit",
    );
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
    const chart = await screen.findByRole("group", { name: /Price, volume, and grid evidence chart/ });
    expect(chart).toBeTruthy();
    expect(within(chart).getByRole("button", { name: /Buy fill 1 of order o1/ })).toBeTruthy();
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
    await screen.findByRole("group", { name: /Price, volume, and grid evidence chart/ });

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
    expect(screen.queryByRole("group", { name: /Price, volume, and grid evidence chart/ })).toBeNull();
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
    expect(isResearchResultsPort({ ...incomplete, getSearchResultSection: vi.fn(), getSearchResultBars: vi.fn() } as unknown as ResearchProjectPort)).toBe(false);
    expect(isResearchResultsPort({
      ...incomplete,
      getSearchResultSection: vi.fn(),
      getSearchResultBars: vi.fn(),
      getCandidateEvidence: vi.fn(),
      submitCandidateRobustnessJob: vi.fn(),
      getTicket16CandidateEvidenceJob: vi.fn(),
      createTicket16CandidateEvidenceJob: vi.fn(),
      cancelTicket16CandidateEvidenceJob: vi.fn(),
      compareSearchCandidates: vi.fn(),
    } as unknown as ResearchProjectPort)).toBe(true);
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

  it("submits the exact durable Ticket 17 job and renders its non-compensating gate matrix", async () => {
    const port = resultsPort();
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    const submit = await screen.findByRole("button", { name: "Submit robustness job" });
    fireEvent.click(submit);

    await waitFor(() => expect(port.submitCandidateRobustnessJob).toHaveBeenCalledWith(
      "project-57",
      "search-57",
      0,
      "research-result:57",
      "symbol_specific",
    ));
    const matrix = await screen.findByRole("list", { name: "Robustness gate matrix" });
    expect(within(matrix).getByText("Concentration").closest("li")?.getAttribute("data-gate-status")).toBe("FAILED");
    expect(within(matrix).getByText("Positive regime cells").closest("li")?.getAttribute("data-gate-status")).toBe("MISSING");
    expect(screen.getByText("FAILED")).toBeTruthy();
    expect(screen.getByText(/non-compensating/)).toBeTruthy();
    expect(screen.getByText("6 of 9")).toBeTruthy();
  });

  it("resumes the exact durable Ticket 17 job from its resumable checkpoint", async () => {
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () => candidateEvidence({
        status: "resumable",
        qualification_track: "symbol_specific",
        job_id: "panel-resumable-57",
        job_status: "RESUMABLE",
        progress: 40,
        phase: "CHECKPOINTED",
      })),
      submitCandidateRobustnessJob: vi.fn(async () => candidateEvidence({
        status: "queued",
        qualification_track: "symbol_specific",
        job_id: "panel-resumable-57",
        job_status: "QUEUED",
        progress: 40,
        phase: "RESUMING",
      })),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);

    fireEvent.click(await screen.findByRole("button", { name: "Resume robustness job" }));

    await waitFor(() => expect(port.submitCandidateRobustnessJob).toHaveBeenCalledWith(
      PROJECT.id, "search-57", 0, "research-result:57", "symbol_specific",
    ));
    expect(await screen.findByText("40% · RESUMING · job panel-resumable-57")).toBeTruthy();
  });

  it("keeps identity-matched evidence visible and announces a refresh in progress", async () => {
    const previous = candidateEvidence({
      status: "running",
      qualification_track: "symbol_specific",
      job_id: "panel-running-57",
      job_status: "RUNNING",
      progress: 42,
      phase: "EXECUTING",
    });
    let resolveRefresh!: (value: ResearchCandidateEvidence) => void;
    const refresh = new Promise<ResearchCandidateEvidence>((resolve) => { resolveRefresh = resolve; });
    const getCandidateEvidence = vi.fn()
      .mockResolvedValueOnce(previous)
      .mockImplementationOnce(() => refresh);
    const port = resultsPort({ getCandidateEvidence });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);

    const previousProgress = "42% · EXECUTING · job panel-running-57";
    expect(await screen.findByText(previousProgress)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Refresh job status" }));

    await waitFor(() => expect(getCandidateEvidence).toHaveBeenCalledTimes(2));
    expect(screen.getByText(previousProgress)).toBeTruthy();
    expect(screen.getByText("Refreshing robustness evidence…")).toBeTruthy();
    expect(screen.getByRole("region", { name: "Robustness" }).getAttribute("aria-busy")).toBe("true");

    await act(async () => resolveRefresh(candidateEvidence({
      ...completedRobustness(),
      qualification_track: "symbol_specific",
    })));
    expect(await screen.findByRole("list", { name: "Robustness gate matrix" })).toBeTruthy();
    expect(screen.queryByText("Refreshing robustness evidence…")).toBeNull();
  });

  it("labels the initial Ticket 17 evidence request as loading", async () => {
    let resolveInitialLoad!: (value: ResearchCandidateEvidence) => void;
    const initialLoad = new Promise<ResearchCandidateEvidence>((resolve) => { resolveInitialLoad = resolve; });
    const port = resultsPort({
      getCandidateEvidence: vi.fn(() => initialLoad),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);

    expect(await screen.findByText("Loading robustness evidence bound to this candidate…")).toBeTruthy();
    expect(screen.queryByText("Refreshing robustness evidence…")).toBeNull();
    await waitFor(() => expect(screen.getByRole("region", { name: "Robustness" }).getAttribute("aria-busy")).toBe("true"));

    await act(async () => resolveInitialLoad(candidateEvidence()));
    expect(await screen.findByText("Not submitted")).toBeTruthy();
  });

  it("keeps the previous evidence when a refresh returns a different qualification track", async () => {
    const previous = candidateEvidence({
      status: "running",
      job_id: "panel-running-57",
      job_status: "RUNNING",
      progress: 42,
      phase: "EXECUTING",
    });
    let resolveRefresh!: (value: ResearchCandidateEvidence) => void;
    const refresh = new Promise<ResearchCandidateEvidence>((resolve) => { resolveRefresh = resolve; });
    const getCandidateEvidence = vi.fn()
      .mockResolvedValueOnce(previous)
      .mockImplementationOnce(() => refresh);
    const port = resultsPort({ getCandidateEvidence });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);

    const previousProgress = "42% · EXECUTING · job panel-running-57";
    expect(await screen.findByText(previousProgress)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Refresh job status" }));
    await waitFor(() => expect(getCandidateEvidence).toHaveBeenCalledTimes(2));

    await act(async () => resolveRefresh(candidateEvidence({
      ...completedRobustness(),
      qualification_track: "cross_symbol_generalization",
    })));
    expect((await screen.findByRole("alert")).textContent).toContain("Evidence response identity");
    expect(screen.getByText(previousProgress)).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Robustness gate matrix" })).toBeNull();
  });

  it("offers stale-evidence refresh and a Research route without showing stale gates", async () => {
    const stale = candidateEvidence({
      status: "stale",
      qualification_track: "symbol_specific",
      freshness: "stale",
      computed: false,
      job_id: "panel-stale-57",
      job_status: "COMPLETED",
      failure_reasons: ["panel_cache_key differs from the current candidate"],
    });
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () => stale),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);

    const freshness = await screen.findByText("Evidence freshness");
    expect(freshness.parentElement?.textContent).toContain("stale");
    expect(screen.getByRole("link", { name: "Return to Research for current candidate inputs" }).getAttribute("href"))
      .toBe("#/projects/project-57/research");
    fireEvent.click(screen.getByRole("button", { name: "Refresh stale robustness evidence" }));
    await waitFor(() => expect(port.getCandidateEvidence).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("list", { name: "Robustness gate matrix" })).toBeNull();
  });

  it("submits and reattaches to the exact candidate's durable Ticket 16 job", async () => {
    let submitted = false;
    const job = ticket16CandidateJob();
    const port = resultsPort({
      getTicket16CandidateEvidenceJob: vi.fn(async () => {
        if (submitted) return job;
        throw new ProjectError("not_found", "Walk-forward candidate job not found.");
      }),
      createTicket16CandidateEvidenceJob: vi.fn(async () => {
        submitted = true;
        return job;
      }),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="evidence_and_audit" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);

    fireEvent.click(await screen.findByRole("button", { name: "Run walk-forward analysis" }));
    expect(await screen.findByText("Walk-forward job status: QUEUED · QUEUED · 0%" )).toBeTruthy();
    await waitFor(() => expect(port.createTicket16CandidateEvidenceJob).toHaveBeenCalledWith(
      PROJECT.id, "search-57", 0, "research-result:57",
    ));
    await waitFor(() => expect(port.getTicket16CandidateEvidenceJob).toHaveBeenCalledWith(
      PROJECT.id, "search-57", 0, "research-result:57",
    ));
    const ticket16 = screen.getByRole("region", { name: "Walk-forward evidence" });
    expect(within(ticket16).getByText("family-57")).toBeTruthy();
    expect(within(ticket16).getByText("range-57")).toBeTruthy();
  });

  it("offers reattachment for a persisted job and cancels that exact candidate job", async () => {
    const resumable = ticket16CandidateJob({ status: "RESUMABLE", phase: "CHECKPOINTED", progress: 40 });
    const cancelled = ticket16CandidateJob({ status: "CANCELLED", phase: "CANCELLED", cancellation_requested: true });
    const port = resultsPort({
      getTicket16CandidateEvidenceJob: vi.fn(async () => resumable),
      createTicket16CandidateEvidenceJob: vi.fn(async () => ticket16CandidateJob({ status: "RUNNING", phase: "RUNNING" })),
      cancelTicket16CandidateEvidenceJob: vi.fn(async () => cancelled),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="evidence_and_audit" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);

    expect(await screen.findByText("Walk-forward job status: RESUMABLE · CHECKPOINTED · 40%" )).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Resume walk-forward job" }));
    await waitFor(() => expect(port.createTicket16CandidateEvidenceJob).toHaveBeenCalledWith(
      PROJECT.id, "search-57", 0, "research-result:57",
    ));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel walk-forward job" }));
    await waitFor(() => expect(port.cancelTicket16CandidateEvidenceJob).toHaveBeenCalledWith(
      PROJECT.id, "search-57", 0, "research-result:57", "ticket16-job-57",
    ));
    expect(await screen.findByText("Walk-forward job status: CANCELLED · CANCELLED · 0%")).toBeTruthy();
  });

  it("never exposes a persisted Ticket 16 job from a different result identity", async () => {
    const port = resultsPort({
      getTicket16CandidateEvidenceJob: vi.fn(async () => ticket16CandidateJob({}, { resultId: "research-result:stale" })),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="evidence_and_audit" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);

    expect((await screen.findByRole("alert")).textContent).toContain("belongs to a different Search result");
    expect(screen.queryByRole("button", { name: "Run walk-forward analysis" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Cancel walk-forward job" })).toBeNull();
    expect(screen.queryByText("No walk-forward job is recorded for this Search result.")).toBeNull();
  });

  it("clears the previous candidate's Ticket 16 state when the selected result changes", async () => {
    const port = resultsPort({
      getSelectedSearchResult: vi.fn(async (_projectId, jobId, ordinal, resultId) => ({
        ...selectedResult(), job_id: jobId, candidate_ordinal: ordinal, result_id: resultId,
      })),
      getTicket16CandidateEvidenceJob: vi.fn(async (_projectId, _jobId, _ordinal, resultId) => {
        if (resultId === "research-result:57") return ticket16CandidateJob();
        throw new ProjectError("not_found", "Walk-forward candidate job not found.");
      }),
    });
    const { rerender } = render(<ResultsWorkspace port={port} project={PROJECT} section="evidence_and_audit" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);
    expect(await screen.findByText("Walk-forward job status: QUEUED · QUEUED · 0%")).toBeTruthy();

    rerender(<ResultsWorkspace port={port} project={PROJECT} section="evidence_and_audit" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 1, resultId: "research-result:58",
    }} />);
    expect(await screen.findByText("No walk-forward job is recorded for this Search result.")).toBeTruthy();
    expect(screen.queryByText("ticket16-job-57")).toBeNull();
    expect(screen.getByRole("button", { name: "Run walk-forward analysis" })).toBeTruthy();
  });

  it("shows start failures beside the Ticket 16 controls", async () => {
    const port = resultsPort({
      createTicket16CandidateEvidenceJob: vi.fn(async () => { throw new Error("Project data selection changed."); }),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="evidence_and_audit" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);
    fireEvent.click(await screen.findByRole("button", { name: "Run walk-forward analysis" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Project data selection changed.");
  });

  it("retries Ticket 16 status after a status read fails", async () => {
    const job = ticket16CandidateJob({ status: "RUNNING", phase: "EXECUTING", progress: 35 });
    const getTicket16CandidateEvidenceJob = vi.fn()
      .mockRejectedValueOnce(new Error("Walk-forward status is temporarily unavailable."))
      .mockResolvedValueOnce(job);
    const port = resultsPort({ getTicket16CandidateEvidenceJob });
    render(<ResultsWorkspace port={port} project={PROJECT} section="evidence_and_audit" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);

    expect((await screen.findByRole("alert")).textContent).toContain("temporarily unavailable");
    expect(screen.queryByText("No walk-forward job is recorded for this Search result.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Retry walk-forward status" }));

    expect(await screen.findByText("Walk-forward job status: RUNNING · EXECUTING · 35%")).toBeTruthy();
    expect(getTicket16CandidateEvidenceJob).toHaveBeenCalledTimes(2);
  });

  it("keeps polling a slow Ticket 16 job while preserving each completed refresh", async () => {
    vi.useFakeTimers();
    const port = resultsPort({
      getTicket16CandidateEvidenceJob: vi.fn(async () => ticket16CandidateJob({ status: "RUNNING", phase: "EXECUTING" })),
    });
    const view = render(<ResultsWorkspace port={port} project={PROJECT} section="evidence_and_audit" selection={{
      kind: "search_candidate", jobId: "search-57", ordinal: 0, resultId: "research-result:57",
    }} />);

    try {
      await act(async () => { await Promise.resolve(); await Promise.resolve(); });
      expect(port.getTicket16CandidateEvidenceJob).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(4000); await Promise.resolve(); });
      expect(port.getTicket16CandidateEvidenceJob).toHaveBeenCalledTimes(2);
      await act(async () => { await vi.advanceTimersByTimeAsync(4000); await Promise.resolve(); });
      expect(port.getTicket16CandidateEvidenceJob).toHaveBeenCalledTimes(3);
    } finally {
      view.unmount();
      vi.useRealTimers();
    }
  });

  it("separates computed-but-empty regime cells from uncomputed evidence", async () => {
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () => candidateEvidence(completedRobustness())),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="regimes_and_adaptation" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    expect(await screen.findByText("Insufficient evidence (never classified)")).toBeTruthy();
    expect(screen.getByText("Coverage sufficient")).toBeTruthy();
  });

  it("does not call an empty regime cell computed when calendar coverage is incomplete", async () => {
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () =>
        candidateEvidence({
          ...completedRobustness(),
          calendar_coverage_complete: false,
        }),
      ),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="regimes_and_adaptation" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    expect(await screen.findByText("Incomplete source calendar; coverage status is unverified (never classified)")).toBeTruthy();
    expect(screen.queryByText("Insufficient evidence (never classified)")).toBeNull();
  });

  it("preserves numeric precision and all four coverage outcomes", async () => {
    const robustness = completedRobustness();
    robustness.regime_cells = [{
      cell: "UPTREND:LOW",
      status: "VERIFIED",
      reason: null,
      calendar_days: 4,
      required_days: 4,
      realized_only_flow_adjusted_return: 0.00004,
      net_flow_adjusted_return: "0.00004000",
    }];
    robustness.regime_coverage = {
      proposed_symbol: {
        symbol: "BTCEUR",
        passed: true,
        trend_classes: [
          { class: "UPTREND", classified_days: 4, required_days: 4, passed: true },
          { class: "SIDEWAYS", classified_days: 0, required_days: 4, passed: false },
          { class: "DOWNTREND", classified_days: 0, required_days: 4, passed: null },
          { class: "UNSPECIFIED", classified_days: 0, required_days: 4 },
        ],
        volatility_classes: [],
        cells: [
          { cell: "UPTREND:LOW", classified_days: 4, required_days: 4, passed: true, folds: ["fold-1"] },
          { cell: "SIDEWAYS:HIGH", classified_days: 0, required_days: 4, passed: false, folds: [] },
          { cell: "DOWNTREND:LOW", classified_days: 0, required_days: 4, passed: null, folds: [] },
          { cell: "UNSPECIFIED:LOW", classified_days: 0, required_days: 4, folds: [] },
        ],
      },
      panel: {
        passed: false,
        cells: [{
          cell: "UPTREND:LOW",
          symbol_days: 4,
          required_symbol_days: 4,
          symbol_count: 1,
          required_symbols: 4,
          fold_count: 1,
          required_folds: 4,
          symbols: ["BTCEUR"],
          folds: ["fold-1"],
          passed: false,
        }],
      },
    };
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () => candidateEvidence(robustness)),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="regimes_and_adaptation" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    const evidence = await screen.findByRole("region", {
      name: "Analytical regimes and adaptation states",
    });
    const classes = within(evidence).getByRole("table", {
      name: "Trend and volatility class coverage for the proposed symbol",
    });
    expect(within(classes).getByRole("row", { name: /UPTREND/ }).textContent).toContain("Passed");
    expect(within(classes).getByRole("row", { name: /SIDEWAYS/ }).textContent).toContain("Failed");
    expect(within(classes).getByRole("row", { name: /DOWNTREND/ }).textContent).toContain("Not evaluated");
    expect(within(classes).getByRole("row", { name: /UNSPECIFIED/ }).textContent).toContain("Not reported");
    expect(evidence.textContent).toContain("coverage Passed");
    expect(evidence.textContent).toContain("Panel coverage ");
    expect(evidence.textContent).toContain("Failed; breadth is separate from strategy performance.");

    const regimeCells = within(evidence).getByRole("table", {
      name: "Nine rolling-test analytical regime cells",
    });
    const financialRow = within(regimeCells).getByRole("row", { name: /UPTREND:LOW/ });
    expect(financialRow.textContent).toContain("0.00004");
    expect(financialRow.textContent).toContain("0.00004000");
    expect(evidence.textContent).not.toMatch(/Ticket 16|Ticket 17/);
  });

  it("preserves backend promotion status and distinguishes unreported coverage", async () => {
    const robustness = completedRobustness();
    robustness.evidence_scope = {
      classification: "development_rolling_test_evidence",
      final_promotion_status: "NOT_EVALUATED",
    };
    robustness.regime_coverage = {
      proposed_symbol: { symbol: "BTCEUR" },
      panel: { passed: null },
    };
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () => candidateEvidence(robustness)),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    const finalPromotion = await screen.findByText("Final promotion");
    expect(finalPromotion.parentElement?.textContent).toContain("NOT_EVALUATED");
    expect(finalPromotion.parentElement?.textContent).not.toContain("Not verified");
    expect(screen.getByText("Proposed-symbol day coverage").parentElement?.textContent)
      .toContain("Not reported");
    expect(screen.getByText("Panel day coverage").parentElement?.textContent)
      .toContain("Not evaluated");
    expect(document.body.textContent).not.toMatch(/Ticket 16|Ticket 17/);
  });

  it("renders distinct walk-forward paths, exact identities, and economic attribution", async () => {
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () => candidateEvidence(completedRobustness())),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    expect(await screen.findByRole("heading", {
      name: "Walk-forward: rolling-primary and expanding sensitivity",
    })).toBeTruthy();
    expect(screen.getByText("development-dataset-57")).toBeTruthy();
    expect(screen.getByText("rolling-fold-config-57")).toBeTruthy();
    expect(screen.getByText("expanding-fold-config-57")).toBeTruthy();
    expect(screen.getAllByRole("cell").filter((cell) => cell.textContent?.includes("No state carried")))
      .toHaveLength(2);
    expect(screen.getByText("benchmark_only")).toBeTruthy();
    expect(screen.getByText("21.5")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Cross-symbol panel breadth" })).toBeTruthy();
    expect(screen.getByText("Failure reasons: linked_annualized_return: required 0.03, actual 0.01")).toBeTruthy();
  });

  it("renders the backend methodology classification and ineligibility reason", async () => {
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () => candidateEvidence({
        ...completedRobustness(),
        methodology: {
          classifications: {
            frozen_configuration_historical_evaluation: "COMPUTED",
            genuine_fold_local_parameter_selection: "NOT_QUALIFIED",
            rolling_walk_forward_evaluation: "COMPUTED",
            expanding_window_sensitivity: "COMPUTED",
            development_search: "BOUND",
            independent_out_of_sample_evidence: "INELIGIBLE",
            locked_promotion_holdout: "SEALED_NOT_EVALUATED",
          },
          independent_oos_evidence: {
            classification: "not_independent_out_of_sample_evidence",
            eligible: false,
            proposed_symbol: "BTCEUR",
            reason: "The frozen candidate was selected using data that overlaps fold 8 and later folds.",
          },
          frozen_candidate_exposure: {
            BTCEUR: {
              direct_interval_overlap_count: 1,
              retrospective_selection_exposure_count: 8,
            },
          },
          panel_candidate_eligibility: {
            passed: false,
            proposed_symbol: "BTCEUR",
            reason: "The selected method is frozen and has retrospective exposure across all eight folds.",
          },
          development_search: {
            family_identity: "search-family-2025-06",
            range_start: "2025-06-01T00:00:00Z",
            range_end_exclusive: "2025-07-01T00:00:00Z",
          },
          locked_promotion_holdout: { values_read: false },
        },
      })),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    const methodology = await screen.findByRole("region", {
      name: "Walk-forward methodology and eligibility",
    });
    expect(within(methodology).getByText("NOT_QUALIFIED")).toBeTruthy();
    expect(within(methodology).getByText("INELIGIBLE")).toBeTruthy();
    expect(within(methodology).getByText(
      "The frozen candidate was selected using data that overlaps fold 8 and later folds.",
    )).toBeTruthy();
    expect(within(methodology).getByText(
      "The selected method is frozen and has retrospective exposure across all eight folds.",
    )).toBeTruthy();
    expect(within(methodology).getByText("1")).toBeTruthy();
    expect(within(methodology).getByText("8")).toBeTruthy();
    expect(within(methodology).getByText("search-family-2025-06")).toBeTruthy();
    expect(within(methodology).getByText("Independent evidence eligibility").parentElement?.textContent)
      .toContain("false");
    expect(within(methodology).getByText("Locked holdout values read").parentElement?.textContent)
      .toContain("false");
  });

  it("shows an unavailable binding with its exact reason and offers no submission", async () => {
    const port = resultsPort({
      getCandidateEvidence: vi.fn(async () => candidateEvidence({}, "unavailable")),
    });
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    expect(await screen.findByText(/Data selection is unavailable\./)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Submit robustness job" })).toBeNull();
  });
});
