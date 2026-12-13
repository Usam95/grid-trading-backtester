import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ResearchExecution } from "./ResearchExecution";
import type { ResearchConfigurationCatalogue, ResearchProject, ResearchProjectPort, ResearchSearchJob, ResearchSearchPort, ResearchSearchPreview } from "../research/port";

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
  evidence_scope: "exploratory_only",
  finalist_stage_reachable: false,
  finalist_stage_reachability_reasons: ["Selected-configuration runs execute one saved configuration and are exploratory only."],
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

const activeHeartbeatJob = {
  ...runningJob,
  elapsed_seconds: 42,
  phase: "REPLAYING",
  checkpoint: "trial-0-bar-46080-of-92160",
  activity_state: "ACTIVE",
  last_activity_at: "2026-08-30T18:10:00Z",
  work_completed: 46080,
  work_total: 92160,
  work_unit: "one_minute_bars",
  work_rate_per_second: 1024,
  estimated_remaining_seconds: 45,
} as unknown as ResearchSearchJob;

const completedJob = {
  ...runningJob,
  status: "COMPLETED",
  progress: 100,
  attempted_trials: 1,
  completed_trials: 1,
} as ResearchSearchJob;

function makePort(listSearchJobs: ResearchSearchPort["listSearchJobs"], catalogue: ResearchConfigurationCatalogue = { fields: [] } as unknown as ResearchConfigurationCatalogue, preview: ResearchSearchPreview = validPreview as unknown as ResearchSearchPreview): ResearchProjectPort & ResearchSearchPort {
  return {
    listSearchJobs,
    previewSearch: vi.fn(async () => preview),
    startSearch: vi.fn(async () => runningJob),
    getSearchJob: vi.fn(async () => runningJob),
    cancelSearchJob: vi.fn(async () => runningJob),
    getProject: vi.fn(async () => project),
    loadConfigurationCatalogue: vi.fn(async () => catalogue),
  } as unknown as ResearchProjectPort & ResearchSearchPort;
}

describe("ResearchExecution", () => {
  it("reviews and starts the explicitly selected manual backtest", async () => {
    const port = makePort(vi.fn(async () => []));
    vi.mocked(port.previewSearch)
      .mockResolvedValueOnce({
        ...validPreview, valid: false,
        validation_plan: { capacity_boundary: { issues: [{ code: "capacity_unqualified" }] } },
      } as unknown as ResearchSearchPreview)
      .mockResolvedValueOnce({
        ...validPreview,
        validation_plan: { capacity_boundary: { qualification_scope: "manual_single_backtest" } },
      } as unknown as ResearchSearchPreview);
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));
    fireEvent.click(await screen.findByRole("button", { name: "Review without capacity qualification" }));
    expect(port.startSearch).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole("button", { name: "Start backtest without qualification" }));
    expect(port.startSearch).toHaveBeenCalledWith(project.id, expect.objectContaining({
      allow_unqualified_backtest: true,
      reviewed_plan_identity: validPreview.family_identity,
      trial_budget: 1,
    }));
    await screen.findByText(/started and is listed below/);
  });
  it("shows separate blockers and rechecks without offering Start", async () => {
    const range = { code: "range_too_long", actual_bars: 1493280, limit_bars: 525600 };
    const capacity = { code: "capacity_unqualified" };
    const blocked = (issues: object[]) => ({
      ...validPreview,
      valid: false,
      validation_plan: { capacity_boundary: { issues } },
    } as unknown as ResearchSearchPreview);
    const port = makePort(vi.fn(async () => []));
    vi.mocked(port.previewSearch)
      .mockResolvedValueOnce(blocked([range, capacity]))
      .mockResolvedValueOnce(blocked([capacity]))
      .mockResolvedValueOnce(blocked([capacity, {
        code: "outside_development_range",
        start: "2023-04-01T00:00:00Z",
        end_exclusive: "2026-02-01T00:00:00Z",
      }]));
    const edit = vi.fn();
    const { unmount } = render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} onEditRange={edit} />);
    fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));
    expect(await screen.findByRole("heading", { name: "Run blocked" })).toBe(document.activeElement);
    expect(screen.getByRole("heading", { name: "Choose a shorter data range" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "This workstation needs a capacity check" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Edit data range" }));
    expect(edit).toHaveBeenCalledOnce();
    unmount();
    render(<ResearchExecution port={port} project={{ ...project, revision: 2 }} onProjectChange={vi.fn()} onEditRange={edit} />);
    fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));
    expect(await screen.findByRole("heading", { name: "This workstation needs a capacity check" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Choose a shorter data range" })).toBeNull();
    expect(screen.queryByRole("button", { name: "See suggested development ranges" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Start research run" })).toBeNull();
    expect(port.previewSearch).toHaveBeenLastCalledWith(project.id, expect.objectContaining({ expected_revision: 2 }));
    expect(port.startSearch).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));
    expect(await screen.findByRole("heading", { name: "Choose dates within the development period" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Use suggested development ranges" })).toBeTruthy();
  });
  it("labels selected-configuration evidence as exploratory only", async () => {
    const port = makePort(vi.fn(async () => []));
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);

    fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));

    expect(await screen.findByText("Exploratory only")).toBeTruthy();
    expect(screen.getByText(/Selected-configuration runs execute one saved configuration/)).toBeTruthy();
  });

  it("separates structural finalist reachability from economic gates", async () => {
    const preview = {
      ...validPreview,
      execution_mode: "parameter_search",
      evidence_scope: "finalist_stage_reachable",
      finalist_stage_reachable: true,
      finalist_stage_reachability_reasons: [],
    } as unknown as ResearchSearchPreview;
    const port = makePort(vi.fn(async () => []), undefined, preview);
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(screen.getByRole("radio", { name: /Run parameter search/ }));
    fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));

    expect(await screen.findByText("Finalist replay is structurally reachable")).toBeTruthy();
    expect(screen.getByText(/need to pass hard gates and the complete-neighborhood plateau checks/)).toBeTruthy();
  });

  it("shows backend-owned replay work, elapsed time, and a qualified ETA", async () => {
    const port = makePort(vi.fn(async () => [activeHeartbeatJob]));
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    expect(await screen.findByText("Replaying admitted bars")).toBeTruthy();
    expect(screen.getByText("Worker active")).toBeTruthy();
    expect(screen.getByText(/46[,.]080 \/ 92[,.]160 one-minute bars/)).toBeTruthy();
    expect(screen.getByText("ETA ~45s")).toBeTruthy();
    expect(screen.getByText("42s")).toBeTruthy();
  });

  it("renders workstation capacity and calibration warnings from the backend plan", async () => {
    const preview = {
      ...validPreview,
      capacity_calibration: {
        schema_version: "research-capacity-calibration/v1",
        workload_version: "research-capacity-workloads/v1",
        report_identity: "capacity-report",
        workstation_identity: "workstation",
        status: "QUALIFIED",
        estimated_runtime_seconds: 7,
        eta_confidence: "high",
        eta_model: {},
        limits: [],
        warnings: ["Limits are measured on the declared workstation."],
      },
    } as unknown as ResearchSearchPreview;
    const port = makePort(vi.fn(async () => []), undefined, preview);
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));
    expect(await screen.findByText(/QUALIFIED · high ETA confidence · ~7s/)).toBeTruthy();
    fireEvent.click(screen.getByText("Capacity qualification"));
    expect(screen.getByText("Limits are measured on the declared workstation.")).toBeTruthy();
  });

  it("distinguishes a stale worker from a resumable job", async () => {
    const stale = {
      ...runningJob,
      activity_state: "STALE",
      last_activity_at: "2026-08-30T17:00:00Z",
      phase: "REPLAYING",
    } as unknown as ResearchSearchJob;
    const port = makePort(vi.fn(async () => [stale]));
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    expect(await screen.findByText("No recent worker heartbeat")).toBeTruthy();
    expect(screen.getByText("No worker heartbeat recently; this run may be resumable.")).toBeTruthy();
    expect(screen.getByText("ETA unavailable until the worker resumes")).toBeTruthy();
  });

  it("labels a fresh heartbeat with a long ETA as slow but alive", async () => {
    const slow = {
      ...activeHeartbeatJob,
      activity_state: "SLOW",
      estimated_remaining_seconds: 600,
    } as unknown as ResearchSearchJob;
    const port = makePort(vi.fn(async () => [slow]));
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    expect(await screen.findByText("Worker active · replay is slow")).toBeTruthy();
    expect(screen.getByText("The worker is still sending heartbeats; this replay is expected to take several minutes.")).toBeTruthy();
  });

  it("shows staged discovery progress and finalist rationale", async () => {
    const staged = {
      ...activeHeartbeatJob,
      stage: "LOCAL_REFINEMENT",
      stage_consumed: 17,
      stage_remaining: 34,
      eta_confidence: "medium",
      finalist_ordinals: [2, 4],
      finalist_rationale: ["seed 2: qualified hard-gated training plateau"],
    } as unknown as ResearchSearchJob;
    const port = makePort(vi.fn(async () => [staged]));
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    expect(await screen.findByText(/LOCAL REFINEMENT · 17 consumed \/ 34 remaining/)).toBeTruthy();
    expect(screen.getByText(/2 finalists frozen/)).toBeTruthy();
    expect(screen.getByText("Finalist rationale")).toBeTruthy();
  });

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

  it("reports a started run separately when refreshing its project fails", async () => {
    const port = makePort(vi.fn(async () => []));
    port.getProject = vi.fn(async () => {
      throw new Error("project refresh unavailable");
    });
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);

    fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));
    await screen.findByText("Plan ready");
    fireEvent.click(screen.getByRole("button", { name: "Start research run" }));

    expect((await screen.findByText(/started and is listed below/)).textContent).toContain("Research run job-64 started");
    expect(screen.getByRole("alert").textContent).toContain("started, but project refresh failed");
    expect(screen.getByText(/RUNNING · 10%/)).toBeTruthy();
  });

  it("clears a recovered job-list polling error", async () => {
    const list = vi.fn()
      .mockRejectedValueOnce(new Error("temporary job-list failure"))
      .mockResolvedValueOnce([]);
    const port = makePort(list);
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);

    expect((await screen.findByRole("alert")).textContent).toContain("temporary job-list failure");
    fireEvent.click(screen.getByRole("button", { name: "Refresh jobs" }));
    await act(async () => { await Promise.resolve(); });

    expect(screen.queryByText("temporary job-list failure")).toBeNull();
  });

  it("submits cancellation once and disables the control while pending", async () => {
    let resolveCancellation: (job: ResearchSearchJob) => void = () => undefined;
    const cancellation = new Promise<ResearchSearchJob>((resolve) => {
      resolveCancellation = resolve;
    });
    const port = makePort(vi.fn(async () => [runningJob]));
    port.cancelSearchJob = vi.fn(async () => cancellation);
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);

    const cancelButton = await screen.findByRole("button", { name: "Cancel" });
    fireEvent.click(cancelButton);
    fireEvent.click(cancelButton);

    expect(port.cancelSearchJob).toHaveBeenCalledTimes(1);
    expect((screen.getByRole("button", { name: "Cancelling…" }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => {
      resolveCancellation({ ...runningJob, status: "CANCELLING" } as ResearchSearchJob);
      await cancellation;
    });
    expect((screen.getByRole("button", { name: "Cancelling…" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows static rejection counts and reasons before replay", async () => {
    const reason = "insufficient_declared_principal: initial grid requires quote 20.02 but available quote allocation is 20";
    const rejectedPreview = {
      ...validPreview,
      valid: false,
      execution_mode: "parameter_search",
      evaluated_trial_budget: 2,
      generated_trial_count: 2,
      rejected_trials: 1,
      rejected_trial_reasons: { [reason]: 1 },
      errors: ["all generated trials are statically infeasible; adjust the declared allocation"],
    } as unknown as ResearchSearchPreview;
    const port = makePort(vi.fn(async () => []), undefined, rejectedPreview);
    render(<ResearchExecution port={port} project={project} onProjectChange={vi.fn()} />);
    fireEvent.click(screen.getByRole("radio", { name: /Run parameter search/ }));
    fireEvent.click(screen.getByRole("button", { name: "Review execution plan" }));
    expect(await screen.findByText("Run blocked")).toBeTruthy();
    expect(screen.getByText("1 trial rejected before replay")).toBeTruthy();
    expect(screen.getByText(new RegExp("insufficient_declared_principal"))).toBeTruthy();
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
