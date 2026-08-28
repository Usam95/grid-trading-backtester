import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ResearchBenchmarks } from "./ResearchBenchmarks";
import type {
  ResearchBenchmarkCatalogue,
  ResearchBenchmarkJob,
  ResearchBenchmarkPort,
  ResearchProject,
} from "../research/port";

const project: ResearchProject = {
  id: "project-1", name: "Research", revision: 4, lifecycle_state: "draft", resume_step: "research",
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
  references: { data: "data-1", configuration: "config-1" },
};

const identity = (kind: "buy_and_hold" | "fixed_grid" | "legacy_price_drift", key: string = kind) => ({
  kind, dataset: "dataset-1", range: "range-1", evaluation: "evaluation-1", configuration: "config-1", allocation: "allocation-1",
  starting_holdings: "holdings-1", costs: "costs-1", execution: "execution-1", venue: "venue-1",
  engine: "engine-1", build: "build-1", schema_identity: "schema-1", seed: null, cache_key: key,
});

const catalogue: ResearchBenchmarkCatalogue = {
  project,
  definitions: [
    { kind: "buy_and_hold", label: "Buy and hold", purpose: "Context baseline", limitations: ["Does not trade the grid."], available: true },
    { kind: "fixed_grid", label: "Fixed grid", purpose: "Fixed comparison", limitations: ["Not regime-aware."], available: true },
    { kind: "legacy_price_drift", label: "Legacy price-drift grid", purpose: "Historical comparator", limitations: ["Not eligible for promotion."], available: true },
  ],
  artifacts: [],
  historical_artifacts: [{
    artifact_id: "historical:xrpeur", benchmark_kind: "legacy_price_drift", identity: identity("legacy_price_drift", "historical:xrpeur"),
    status: "UNVERIFIED", metrics: { transition_count: 2297, net_return: -0.7 },
    provenance: { source: "historical_import", unverified_fields: ["dataset_identity"] }, created_at: "2026-01-01T00:00:00Z",
    historical: true, eligible_for_comparison: false, cache_hit: false,
  }],
  selection: null,
};

const job: ResearchBenchmarkJob = {
  id: "job-1", status: "RUNNING", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:01:00Z",
  progress: 42, phase: "REPLAYING", checkpoint: "benchmark-inputs-bound", elapsed_seconds: 12, cache_hit: false,
  request: {
    kind: "buy_and_hold", project_id: project.id, parameters: {}, data_selection_id: "data-1", dataset_identity: "dataset-1",
    range_identity: "range-1", configuration_identity: "config-1", allocation: {}, starting_holdings: {}, costs: {}, execution: {}, venue: {},
    engine_identity: "engine-1", build_identity: "build-1", schema_identity: "schema-1",
  }, identity: identity("buy_and_hold"), worker_history: [],
};

function makePort(): ResearchBenchmarkPort {
  return {
    loadBenchmarkCatalogue: vi.fn(async () => catalogue),
    bindBenchmarks: vi.fn(async () => ({ project: { ...project, revision: 5, references: { ...project.references, benchmark: "selection-1" } }, selection: { selection_id: "selection-1", project_id: project.id, project_revision: 5, artifact_ids: ["buy_and_hold"], created_at: "2026-01-01T00:00:00Z" }, jobs: [], artifacts: [] })),
    compareBenchmarks: vi.fn(async () => ({ comparable: false, mismatches: { allocation: ["allocation-1", "allocation-2"] } })),
    listBenchmarkJobs: vi.fn(async () => [job]),
    getBenchmarkJob: vi.fn(async () => job),
    cancelBenchmarkJob: vi.fn(async () => ({ ...job, status: "CANCELLED" as const, phase: "CANCELLED" })),
  };
}

describe("ResearchBenchmarks", () => {
  it("renders backend definitions and keeps the historical XRPEUR artifact unverified", async () => {
    const port = makePort();
    render(<ResearchBenchmarks port={port} project={project} onProjectChange={vi.fn()} onContinue={vi.fn()} />);

    expect(await screen.findByRole("heading", { name: "Choose comparison evidence" })).toBeTruthy();
    expect(screen.getByLabelText("Buy and hold")).toBeTruthy();
    expect(screen.getByLabelText("Fixed grid")).toBeTruthy();
    expect(screen.getByLabelText("Legacy price-drift grid")).toBeTruthy();
    expect(screen.getByRole("heading", { name: /Audited XRPEUR legacy price-drift result/ })).toBeTruthy();
    expect(screen.getAllByText(/not eligible/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/transition_count/)).toBeTruthy();
    expect(screen.getByText(/historical_import/)).toBeTruthy();
  });

  it("binds only the revision and selected browser choices", async () => {
    const port = makePort();
    render(<ResearchBenchmarks port={port} project={project} onProjectChange={vi.fn()} onContinue={vi.fn()} />);
    fireEvent.click(await screen.findByLabelText("Buy and hold"));
    fireEvent.click(screen.getByLabelText("Fixed grid"));
    fireEvent.click(screen.getByRole("button", { name: "Save benchmark choices" }));

    await waitFor(() => expect(port.bindBenchmarks).toHaveBeenCalledWith(project.id, {
      expected_revision: project.revision,
      benchmarks: [{ kind: "buy_and_hold", parameters: {} }, { kind: "fixed_grid", parameters: {} }],
    }));
  });

  it("shows backend job progress and supports refresh, reattach, and cancellation", async () => {
    const port = makePort();
    render(<ResearchBenchmarks port={port} project={project} onProjectChange={vi.fn()} onContinue={vi.fn()} />);
    const jobs = await screen.findByRole("heading", { name: "Durable benchmark jobs" });
    expect(within(jobs.closest("section")!).getByText(/42% complete/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Reattach" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel job" }));
    await waitFor(() => {
      expect(port.getBenchmarkJob).toHaveBeenCalledWith("job-1");
      expect(port.cancelBenchmarkJob).toHaveBeenCalledWith("job-1");
    });
  });
});
