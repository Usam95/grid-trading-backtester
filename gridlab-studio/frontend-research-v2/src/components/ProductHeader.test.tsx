import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ProductHeader } from "./ProductHeader";
import type {
  ResearchDurableJobSummary,
  ResearchDurableJobSummaryResponse,
  ResearchJobVisibilityPort,
  ResearchProjectPort,
} from "../research/port";

const projectId = "project-91";

function job(
  id: string,
  family: ResearchDurableJobSummary["family"],
  state: ResearchDurableJobSummary["state"],
  overrides: Partial<ResearchDurableJobSummary> = {},
): ResearchDurableJobSummary {
  const lifecycleStatus = state === "INTERRUPTED" ? "RESUMABLE" : state;
  return {
    schema_version: "research-durable-job-summary/v1",
    id,
    project_id: projectId,
    family,
    state,
    lifecycle_status: lifecycleStatus,
    created_at: "2026-09-19T00:00:00Z",
    updated_at: "2026-09-19T00:01:00Z",
    started_at: null,
    completed_at: null,
    elapsed_seconds: 2,
    progress: state === "COMPLETED" ? 100 : 42,
    phase: state,
    checkpoint: "ticket91-checkpoint",
    reason: `${state.toLowerCase()} backend reason`,
    ...overrides,
  };
}

function summary(jobs: ResearchDurableJobSummary[]): ResearchDurableJobSummaryResponse {
  return {
    schema_version: "research-durable-job-summary/v1",
    project_id: projectId,
    generated_at: "2026-09-19T00:01:00Z",
    jobs,
    total: jobs.length,
    truncated: false,
  };
}

function makePort(response: ResearchDurableJobSummaryResponse): ResearchProjectPort & ResearchJobVisibilityPort {
  const port = {
    checkConnection: vi.fn(async () => true),
    listProjects: vi.fn(async () => []),
    createProject: vi.fn(),
    getProject: vi.fn(),
    updateProject: vi.fn(),
    loadDurableJobSummary: vi.fn(async () => response),
  } as unknown as ResearchProjectPort & ResearchJobVisibilityPort;
  return port;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function summaryForProject(
  id: string,
  jobs: ResearchDurableJobSummary[],
): ResearchDurableJobSummaryResponse {
  return {
    ...summary(jobs.map((item) => ({ ...item, project_id: id }))),
    project_id: id,
  };
}

describe("ProductHeader durable research visibility", () => {
  it("shows every lifecycle state and reattaches to project-owned context", async () => {
    const response = summary([
      job("queued", "search", "QUEUED"),
      job("running", "search", "RUNNING"),
      job("resumable", "search", "RESUMABLE"),
      job("cancelling", "search", "CANCELLING"),
      job("interrupted", "search", "INTERRUPTED", {
        reason: "Worker stopped at a durable checkpoint; the job can be resumed.",
      }),
      job("failed", "search", "FAILED", { reason: "Backend rejected the declared range." }),
      job("cancelled", "search", "CANCELLED"),
      job("completed-search", "search", "COMPLETED"),
      job("completed-benchmark", "benchmark", "COMPLETED", {
        benchmark_kind: "fixed_grid",
        artifact_id: "artifact-91",
      }),
    ]);
    const port = makePort(response);

    render(<ProductHeader connection="online" port={port} projectId={projectId} />);

    expect(await screen.findByText("Durable jobs · 5 active")).toBeTruthy();
    fireEvent.click(screen.getByText("Durable jobs · 5 active"));

    for (const label of ["Queued", "Running", "Resumable", "Cancelling", "Interrupted", "Failed", "Completed", "Cancelled"]) {
      expect(screen.getAllByText(label).length).toBeGreaterThan(0);
    }
    expect(screen.getByText("Backend rejected the declared range.")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Reattach in Research running" }).getAttribute("href"))
      .toBe("#/projects/project-91/research?stage=search&job=running");
    expect(screen.getByRole("link", { name: "Open Results completed-search" }).getAttribute("href"))
      .toBe("#/projects/project-91/results");
    expect(screen.getByRole("link", { name: "Open benchmark result completed-benchmark" }).getAttribute("href"))
      .toBe("#/projects/project-91/results/benchmark/completed-benchmark?artifact=artifact-91");
    expect(port.loadDurableJobSummary).toHaveBeenCalledWith(projectId);
  });

  it("keeps the last backend-owned summary visibly stale while offline", async () => {
    const port = makePort(summary([job("search-91", "search", "RUNNING")]));
    const rendered = render(<ProductHeader connection="online" port={port} projectId={projectId} />);
    await screen.findByText("Durable jobs · 1 active");

    rendered.rerender(<ProductHeader connection="offline" port={port} projectId={projectId} />);

    await waitFor(() => expect(screen.getByText(/recorded · stale/)).toBeTruthy());
    expect(screen.getByText(/Showing the last backend summary/)).toBeTruthy();
    expect(screen.getByText("Backend unavailable")).toBeTruthy();
  });

  it("labels a retained summary as reconnecting while the backend probe is pending", async () => {
    const port = makePort(summary([job("search-91", "search", "RUNNING")]));
    const rendered = render(<ProductHeader connection="online" port={port} projectId={projectId} />);
    await screen.findByText("Durable jobs · 1 active");

    rendered.rerender(<ProductHeader connection="connecting" port={port} projectId={projectId} />);

    await waitFor(() => expect(screen.getByText(/recorded · reconnecting/)).toBeTruthy());
    expect(screen.getByText(/while reconnecting/)).toBeTruthy();
  });

  it("renders an honest empty state without creating browser job state", async () => {
    const port = makePort(summary([]));
    render(<ProductHeader connection="online" port={port} projectId={projectId} />);

    expect(await screen.findByText("No durable research jobs")).toBeTruthy();
    fireEvent.click(screen.getByText("No durable research jobs"));
    expect(screen.getByText(/No durable benchmark or parameter-search jobs/)).toBeTruthy();
    expect(window.localStorage.length).toBe(0);
  });

  it("ignores a durable-job summary that resolves after switching projects", async () => {
    const oldProjectId = "project-old";
    const currentProjectId = "project-current";
    const oldResponse = deferred<ResearchDurableJobSummaryResponse>();
    const currentResponse = deferred<ResearchDurableJobSummaryResponse>();
    const port = makePort(summary([]));
    vi.mocked(port.loadDurableJobSummary).mockImplementation((id) =>
      id === oldProjectId ? oldResponse.promise : currentResponse.promise,
    );
    const rendered = render(
      <ProductHeader connection="online" port={port} projectId={oldProjectId} />,
    );
    rendered.rerender(
      <ProductHeader connection="online" port={port} projectId={currentProjectId} />,
    );

    currentResponse.resolve(summaryForProject(currentProjectId, []));
    expect(await screen.findByText("No durable research jobs")).toBeTruthy();
    oldResponse.resolve(summaryForProject(oldProjectId, [
      job("old-search", "search", "RUNNING", { project_id: oldProjectId }),
    ]));

    await waitFor(() => expect(screen.getByText("No durable research jobs")).toBeTruthy());
    expect(screen.queryByText("Durable jobs · 1 active")).toBeNull();
  });

  it("accepts a slow summary response instead of invalidating it on the next poll", async () => {
    vi.useFakeTimers();
    const firstResponse = deferred<ResearchDurableJobSummaryResponse>();
    const nextResponse = deferred<ResearchDurableJobSummaryResponse>();
    const port = makePort(summary([]));
    vi.mocked(port.loadDurableJobSummary)
      .mockImplementationOnce(() => firstResponse.promise)
      .mockImplementationOnce(() => nextResponse.promise);

    try {
      render(<ProductHeader connection="online" port={port} projectId={projectId} />);
      expect(port.loadDurableJobSummary).toHaveBeenCalledTimes(1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });

      expect(port.loadDurableJobSummary).toHaveBeenCalledTimes(1);
      await act(async () => {
        firstResponse.resolve(summaryForProject(projectId, []));
        await firstResponse.promise;
      });

      expect(screen.getByText("No durable research jobs")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });
});
