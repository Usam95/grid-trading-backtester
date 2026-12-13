import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ResearchProject, ResearchProjectPort } from "../research/port";
import { ResearchWorkspace } from "./ResearchWorkspace";

vi.mock("./ResearchConfiguration", () => ({
  ResearchConfiguration: ({ onContinue }: { onContinue: () => void }) =>
    <div>Strategy mock stage<button onClick={onContinue}>Continue to Benchmarks</button></div>,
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
  it("resumes at the first unsaved step and gives a saved strategy an explicit transition", () => {
    const project = makeProject({ configuration: "configuration-1" });
    render(<ResearchWorkspace port={port} project={project} onProjectChange={vi.fn()} />);
    expect(screen.getByText("Benchmarks mock stage")).toBeTruthy();
    expect(screen.getByText("Save benchmarks first")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /^Strategy/ }));
    fireEvent.click(screen.getByRole("button", { name: "Continue to Benchmarks" }));
    expect(screen.getByText("Benchmarks mock stage")).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /^Benchmarks/ }));
  });

  it("keeps Search deep links with one Search & run step", () => {
    render(<ResearchWorkspace port={port} project={makeProject({ configuration: "c", benchmark: "b" })}
      onProjectChange={vi.fn()} context={{ stage: "search" }} />);
    expect(screen.getByText("Search mock stage")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Search & run/ }).getAttribute("aria-current")).toBe("step");
    expect(screen.queryByRole("button", { name: /Review \/ Run/ })).toBeNull();
  });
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
