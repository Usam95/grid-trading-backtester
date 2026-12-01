import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ResultsWorkspace } from "./ResultsWorkspace";
import type {
  ResearchCandidateEvidence,
  ResearchCandidateComparison,
  ResearchProject,
  ResearchResultsCatalogue,
  ResearchResultsPort,
  ResearchSelectedResult,
} from "../research/port";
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
      { key: "grid_and_trades", label: "Grid & trades", status: "unavailable", reason: "Available in Ticket 58." },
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
      reason: "No Ticket 17 evidence exists for this exact candidate yet.",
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
      { name: "concentration", label: "Concentration", status: "FAILED", path: "concentration.passed", reason: "share too high" },
      { name: "positive_regime_cells", label: "Positive regime cells", status: "MISSING", path: "gates.positive_regime_cells.passed", reason: "no evidence" },
    ],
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
    getCandidateEvidence: vi.fn(async () => candidateEvidence()),
    submitCandidateRobustnessJob: vi.fn(async () => candidateEvidence(completedRobustness())),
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
    expect(screen.getByText("Evidence freshness")).toBeTruthy();
    expect(screen.getByText("range_identity mismatch: expected range-57, stored range-56")).toBeTruthy();
    expect(screen.getByText("ticket17-artifact:range-56")).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Robustness gate matrix" })).toBeNull();
    expect(screen.queryByText("Historical result passed this gate.")).toBeNull();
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

  it("submits the exact durable Ticket 17 job and renders its non-compensating gate matrix", async () => {
    const port = resultsPort();
    render(<ResultsWorkspace port={port} project={PROJECT} section="robustness" selection={{
      kind: "search_candidate",
      jobId: "search-57",
      ordinal: 0,
      resultId: "research-result:57",
    }} />);

    const submit = await screen.findByRole("button", { name: "Submit durable Ticket 17 evidence" });
    fireEvent.click(submit);

    await waitFor(() => expect(port.submitCandidateRobustnessJob).toHaveBeenCalledWith(
      "project-57",
      "search-57",
      0,
      "research-result:57",
    ));
    const matrix = await screen.findByRole("list", { name: "Robustness gate matrix" });
    expect(within(matrix).getByText("Concentration").closest("li")?.getAttribute("data-gate-status")).toBe("FAILED");
    expect(within(matrix).getByText("Positive regime cells").closest("li")?.getAttribute("data-gate-status")).toBe("MISSING");
    expect(screen.getByText("FAILED")).toBeTruthy();
    expect(screen.getByText(/non-compensating/)).toBeTruthy();
    expect(screen.getByText("6 of 9")).toBeTruthy();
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

    expect(await screen.findByText(/Computed, no observations \(never classified\)/)).toBeTruthy();
    expect(screen.getByText("Populated")).toBeTruthy();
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

    expect(await screen.findByText(/Incomplete calendar coverage; cell status is unverified \(never classified\)/)).toBeTruthy();
    expect(screen.queryByText(/Computed, no observations/)).toBeNull();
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
    expect(screen.getAllByText("No state carried")).toHaveLength(2);
    expect(screen.getByText("benchmark_only")).toBeTruthy();
    expect(screen.getByText("21.5000")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Cross-symbol panel breadth" })).toBeTruthy();
    expect(screen.getByText("Failure reasons: linked_annualized_return: required 0.03, actual 0.01")).toBeTruthy();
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
    expect(screen.queryByRole("button", { name: "Submit durable Ticket 17 evidence" })).toBeNull();
  });
});
