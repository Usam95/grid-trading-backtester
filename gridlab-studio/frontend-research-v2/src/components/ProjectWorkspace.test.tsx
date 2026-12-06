import { render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ProjectWorkspace } from "./ProjectWorkspace";
import type {
  ResearchProject,
  ResearchProjectPort,
  ResearchResultsCatalogue,
  ResearchResultsCataloguePort,
} from "../research/port";

const firstProject: ResearchProject = {
  id: "project-first",
  name: "First project",
  revision: 1,
  lifecycle_state: "draft",
  resume_step: "data",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  references: {},
};

const secondProject: ResearchProject = {
  ...firstProject,
  id: "project-second",
  name: "Second project",
};

function catalogue(projectId: string, hasResults: boolean): ResearchResultsCatalogue {
  return {
    project_id: projectId,
    project_revision: 1,
    generated_at: "2026-01-01T00:00:00Z",
    items: hasResults ? [{} as unknown as NonNullable<ResearchResultsCatalogue["items"]>[number]] : [],
    supported_job_families: ["parameter_search_family"],
    unsupported_job_families: [],
    lifecycle_values: ["completed"],
    sort_fields: ["updated_at"],
  } as unknown as ResearchResultsCatalogue;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function makePort(loadCatalogue: (projectId: string) => Promise<ResearchResultsCatalogue>) {
  const projects = new Map([
    [firstProject.id, firstProject],
    [secondProject.id, secondProject],
  ]);
  return {
    checkConnection: vi.fn(async () => true),
    listProjects: vi.fn(async () => [...projects.values()]),
    createProject: vi.fn(),
    getProject: vi.fn(async (id: string) => projects.get(id)!),
    updateProject: vi.fn(),
    updateProjectResumeStep: vi.fn(),
    loadResultsCatalogue: vi.fn(loadCatalogue),
  } as unknown as ResearchProjectPort & ResearchResultsCataloguePort;
}

describe("ProjectWorkspace Results availability", () => {
  it("derives Results availability from the backend catalogue", async () => {
    const port = makePort(async (id) => catalogue(id, true));
    render(<ProjectWorkspace port={port} projectId={firstProject.id} />);

    const nav = await screen.findByRole("navigation", { name: "Research workflow" });
    expect(await within(nav).findByText("Results available")).toBeTruthy();
    expect(port.loadResultsCatalogue).toHaveBeenCalledWith(firstProject.id);
  });

  it("ignores a previous project's Results catalogue after switching projects", async () => {
    const oldCatalogue = deferred<ResearchResultsCatalogue>();
    const currentCatalogue = deferred<ResearchResultsCatalogue>();
    const port = makePort((id) => id === firstProject.id
      ? oldCatalogue.promise
      : currentCatalogue.promise);
    const rendered = render(<ProjectWorkspace port={port} projectId={firstProject.id} />);
    await screen.findByRole("heading", { name: firstProject.name });

    rendered.rerender(<ProjectWorkspace port={port} projectId={secondProject.id} />);
    await screen.findByRole("heading", { name: secondProject.name });
    currentCatalogue.resolve(catalogue(secondProject.id, false));
    const nav = await screen.findByRole("navigation", { name: "Research workflow" });
    expect(await within(nav).findByText("No experiments")).toBeTruthy();
    oldCatalogue.resolve(catalogue(firstProject.id, true));

    await waitFor(() => expect(within(nav).getByText("No experiments")).toBeTruthy());
    expect(within(nav).queryByText("Results available")).toBeNull();
  });
});
