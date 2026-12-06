import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ResearchProject, ResearchProjectPort } from "../research/port";
import { ResearchWorkspace } from "./ResearchWorkspace";

vi.mock("./ResearchConfiguration", () => ({
  ResearchConfiguration: () => <div>Strategy mock stage</div>,
}));

vi.mock("./ResearchBenchmarks", () => ({
  ResearchBenchmarks: () => <div>Benchmarks mock stage</div>,
}));

vi.mock("./ResearchExecution", () => ({
  ResearchExecution: () => <div>Search mock stage</div>,
}));

const port = {
  loadConfigurationCatalogue: vi.fn(),
  previewConfiguration: vi.fn(),
  getConfiguration: vi.fn(),
  saveConfiguration: vi.fn(),
  loadBenchmarkCatalogue: vi.fn(),
  bindBenchmarks: vi.fn(),
  compareBenchmarks: vi.fn(),
  listBenchmarkJobs: vi.fn(),
  getBenchmarkJob: vi.fn(),
  cancelBenchmarkJob: vi.fn(),
  previewSearch: vi.fn(),
  startSearch: vi.fn(),
  listSearchJobs: vi.fn(),
  getSearchJob: vi.fn(),
  cancelSearchJob: vi.fn(),
} as unknown as ResearchProjectPort;

function makeProject(references: Record<string, string>): ResearchProject {
  return {
    id: "project-stage-gates",
    name: "Stage gates",
    revision: 1,
    references,
  } as unknown as ResearchProject;
}

describe("ResearchWorkspace stage prerequisites", () => {
  it("routes a Search deep link to Benchmarks when no benchmark is bound", () => {
    render(
      <ResearchWorkspace
        port={port}
        project={makeProject({ configuration: "configuration-1" })}
        onProjectChange={vi.fn()}
        context={{ stage: "search", jobId: "search-1" }}
      />,
    );

    expect(screen.getByText("Benchmarks mock stage")).toBeTruthy();
    expect(screen.queryByText("Search mock stage")).toBeNull();
    expect((screen.getByRole("button", { name: /Search/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("routes a Search deep link to Strategy when its saved configuration is missing", () => {
    render(
      <ResearchWorkspace
        port={port}
        project={makeProject({ benchmark: "benchmark-1" })}
        onProjectChange={vi.fn()}
        context={{ stage: "search", jobId: "search-1" }}
      />,
    );

    expect(screen.getByText("Strategy mock stage")).toBeTruthy();
    expect(screen.queryByText("Search mock stage")).toBeNull();
  });
});
