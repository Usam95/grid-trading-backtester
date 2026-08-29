import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ResearchExecution } from "./ResearchExecution";
import type { ResearchConfigurationCatalogue, ResearchProject, ResearchProjectPort, ResearchSearchJob, ResearchSearchPort } from "../research/port";

const project = {
  id: "project-64",
  name: "Ticket 64",
  revision: 1,
  references: {},
} as unknown as ResearchProject;

const validPreview = {
  valid: true,
  project_id: project.id,
  project_revision: 1,
  execution_mode: "selected_configuration",
  engine_identity: "engine",
  build_identity: "build",
  dataset_identity: "d".repeat(64),
  range_identity: "r".repeat(64),
  configuration_identity: "c".repeat(64),
  family_identity: "f".repeat(64),
  raw_combination_count: 1,
  evaluated_trial_budget: 1,
  generated_trial_count: 1,
  deterministic_policy: "lexicographic_bounded_enumeration/v1",
  effective: {},
  validation_plan: {},
} as const;

const runningJob = {
  id: "job-64",
  status: "RUNNING",
  progress: 10,
  attempted_trials: 0,
  planned_trials: 1,
  completed_trials: 0,
  failed_trials: 0,
  invalid_trials: 0,
  duplicate_trials: 0,
  preview: validPreview,
  request: { execution_mode: "selected_configuration" },
} as unknown as ResearchSearchJob;

const completedJob = {
  ...runningJob,
  status: "COMPLETED",
  progress: 100,
  attempted_trials: 1,
  completed_trials: 1,
} as ResearchSearchJob;

function makePort(listSearchJobs: ResearchSearchPort["listSearchJobs"], catalogue: ResearchConfigurationCatalogue = { fields: [] } as unknown as ResearchConfigurationCatalogue): ResearchProjectPort & ResearchSearchPort {
  return {
    listSearchJobs,
    previewSearch: vi.fn(async () => validPreview),
    startSearch: vi.fn(async () => runningJob),
    getSearchJob: vi.fn(async () => runningJob),
    cancelSearchJob: vi.fn(async () => runningJob),
    getProject: vi.fn(async () => project),
    loadConfigurationCatalogue: vi.fn(async () => catalogue),
  } as unknown as ResearchProjectPort & ResearchSearchPort;
}

describe("ResearchExecution", () => {
  it("invalidates a reviewed plan when an execution input changes", async () => {
    const port = makePort(vi.fn(async () => []));
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(screen.getByRole("radio", { name: /Run parameter search/ }));
    fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));
    await screen.findByText("Plan ready");
    expect((screen.getByRole("button", { name: "Start research run" }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.change(screen.getByLabelText("Trial budget"), { target: { value: "9" } });
    expect(screen.queryByRole("button", { name: "Start research run" })).toBeNull();
  });

  it("renders only controls declared by the selected backend field", async () => {
    const port = makePort(vi.fn(async () => []), {
      fields: [{
        path: "grid.spacing",
        canonical_path: "grid.spacing",
        name: "Grid spacing",
        canonical_name: "grid.spacing",
        group: "Core grid",
        purpose: "Spacing mode",
        unit: "enum",
        legal_range: "geometric or arithmetic",
        value_type: "enum",
        supported_units: ["enum"],
        supported_scales: ["linear"],
        supported_resolutions: ["values"],
        supported_mappings: ["identity"],
        nullable: false,
        allowed_values: ["geometric", "arithmetic"],
        default_source: "test",
        default_version: "test",
        fixed: false,
        search_eligible: true,
      }],
    } as ResearchConfigurationCatalogue);
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(screen.getByRole("radio", { name: /Run parameter search/ }));
    const parameter = await screen.findByLabelText("Search parameter 1");
    fireEvent.change(parameter, { target: { value: "grid.spacing" } });
    expect(await screen.findByText("Grid spacing")).toBeTruthy();
    expect(screen.getByLabelText("Values for search parameter 1")).toBeTruthy();
    expect(screen.queryByLabelText("Start for search parameter 1")).toBeNull();
    expect(screen.queryByLabelText("Stop for search parameter 1")).toBeNull();
    expect(screen.queryByLabelText("Unit for search parameter 1")).toBeNull();
    expect(screen.queryByLabelText("Mapping for search parameter 1")).toBeNull();
    expect(screen.queryByLabelText("Scale for search parameter 1")).toBeNull();
  });

  it("polls after initial loading and stops after the terminal refresh", async () => {
    vi.useFakeTimers();
    const list = vi.fn()
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([completedJob]);
    const port = makePort(list);
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    await act(async () => { await Promise.resolve(); });
    expect(list).toHaveBeenCalledTimes(1);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));
      await Promise.resolve();
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Start research run" }));
      await Promise.resolve();
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(list).toHaveBeenCalledTimes(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
    expect(list).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });
});
