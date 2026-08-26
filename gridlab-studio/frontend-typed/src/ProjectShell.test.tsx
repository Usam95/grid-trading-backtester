import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import type {
  ResearchPort,
  ResearchProject,
  ResearchProjectCreateRequest,
  ResearchProjectUpdateRequest,
} from "./research/port";

const ALLOWED_TRANSITIONS: Record<string, ReadonlySet<string>> = {
  draft: new Set(["draft", "ready"]),
  ready: new Set(["ready", "draft", "running"]),
  running: new Set(["running", "ready", "completed"]),
  completed: new Set(["completed", "running", "candidate_selected"]),
  candidate_selected: new Set(["candidate_selected", "completed", "handed_off"]),
  handed_off: new Set(["handed_off"]),
};

/** In-memory fake mirroring the backend project semantics for the vertical slice. */
function fakeProjectBackend() {
  const store = new Map<string, ResearchProject>();
  let counter = 0;
  return {
    store,
    async createResearchProject(request: ResearchProjectCreateRequest): Promise<ResearchProject> {
      counter += 1;
      const now = new Date().toISOString();
      const project: ResearchProject = {
        id: `project-${counter}`,
        name: request.name.trim(),
        revision: 1,
        lifecycle_state: "draft",
        resume_step: "data",
        created_at: now,
        updated_at: now,
        references: { data: null, configuration: null, benchmark: null, search: null, results: null, candidate: null },
      };
      store.set(project.id, project);
      return { ...project };
    },
    async listResearchProjects(): Promise<ResearchProject[]> {
      return [...store.values()].map((project) => ({ ...project }));
    },
    async getResearchProject(id: string): Promise<ResearchProject> {
      const project = store.get(id);
      if (!project) throw new Error("Research service returned 404");
      return { ...project };
    },
    async updateResearchProject(id: string, request: ResearchProjectUpdateRequest): Promise<ResearchProject> {
      const project = store.get(id);
      if (!project) throw new Error("Research service returned 404");
      if (request.expected_revision !== project.revision) {
        throw new Error("stale project revision: reload the project and reapply your change.");
      }
      const nextState = request.lifecycle_state ?? project.lifecycle_state;
      if (!ALLOWED_TRANSITIONS[project.lifecycle_state].has(nextState)) {
        throw new Error(`invalid lifecycle transition from '${project.lifecycle_state}' to '${nextState}'.`);
      }
      const updated: ResearchProject = {
        ...project,
        name: request.name?.trim() ?? project.name,
        lifecycle_state: nextState,
        resume_step: request.resume_step ?? project.resume_step,
        revision: project.revision + 1,
        updated_at: new Date().toISOString(),
      };
      store.set(id, updated);
      return { ...updated };
    },
  };
}

function fakePort(overrides: Partial<ResearchPort> = {}): ResearchPort {
  const rejected = vi.fn().mockRejectedValue(new Error("not used in project tests"));
  return {
    getConfiguration: rejected,
    getEurCatalog: rejected,
    getProductionArchive: rejected,
    synchronizeProductionArchive: rejected,
    getDatasetBrowser: rejected,
    analyzeDataset: rejected,
    characterizeCanonicalAdaptive: rejected,
    getSafetyPosture: rejected,
    getOperatorControls: rejected,
    executeBacktest: rejected,
    getBacktest: rejected,
    previewProductionDataset: rejected,
    importProductionDataset: rejected,
    executeManifestedBacktest: rejected,
    executeProductionArchiveBacktest: rejected,
    runWalkForwardEvidence: rejected,
    runPanelRobustnessEvidence: rejected,
    ...overrides,
  };
}

beforeEach(() => {
  window.location.hash = "#/research/projects";
  window.localStorage.clear();
});

afterEach(() => {
  window.location.hash = "";
});

describe("Research project spine", () => {
  it("exposes an additive Projects destination keeping Research/Operations distinct", () => {
    render(<App research={fakePort(fakeProjectBackend())} />);
    const nav = screen.getByRole("navigation", { name: "Studio" });
    // Both authority groups remain visibly separate in the consolidated nav.
    expect(within(nav).getByRole("heading", { name: "Research" })).toBeTruthy();
    expect(within(nav).getByRole("heading", { name: "Operations" })).toBeTruthy();
    const projectsLink = within(nav).getByRole("link", { name: "Projects" });
    expect(projectsLink.getAttribute("aria-current")).toBe("page");
    // Legacy routes remain reachable.
    expect(within(nav).getByRole("link", { name: "Experiments" })).toBeTruthy();
  });

  it("creates a project then restores the same backend project after a refresh", async () => {
    const backend = fakeProjectBackend();
    const { unmount } = render(<App research={fakePort(backend)} />);

    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "BTCEUR sweep" } });
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));

    await screen.findByRole("heading", { name: "BTCEUR sweep" });
    const id = [...backend.store.keys()][0];
    expect(window.location.hash).toBe(`#/research/projects/${id}`);

    // Simulate a browser refresh: brand-new App instance, same URL, fresh port
    // wired to the same durable backend record.
    unmount();
    window.location.hash = `#/research/projects/${id}`;
    render(<App research={fakePort(backend)} />);

    // The reopened view is the durable backend project, not a browser draft.
    expect(await screen.findByRole("heading", { name: "BTCEUR sweep" })).toBeTruthy();
    expect(screen.getByText(id)).toBeTruthy();
    expect(screen.getByText("revision", { exact: false })).toBeTruthy();
  });

  it("resumes at the backend-recorded step", async () => {
    const backend = fakeProjectBackend();
    const created = await backend.createResearchProject({ name: "Resume me" });
    backend.store.set(created.id, { ...created, resume_step: "results", revision: 2 });

    window.location.hash = `#/research/projects/${created.id}`;
    render(<App research={fakePort(backend)} />);

    const destinations = await screen.findByRole("navigation", { name: "Project destinations" });
    await waitFor(() =>
      expect(within(destinations).getByRole("link", { name: "Results" }).getAttribute("aria-current")).toBe("page"),
    );
  });

  it("fails closed and surfaces the backend reason on an invalid transition", async () => {
    const backend = fakeProjectBackend();
    const created = await backend.createResearchProject({ name: "Bad move" });

    window.location.hash = `#/research/projects/${created.id}`;
    render(<App research={fakePort(backend)} />);

    await screen.findByRole("heading", { name: "Bad move" });
    fireEvent.change(screen.getByLabelText("Lifecycle state"), { target: { value: "handed_off" } });
    fireEvent.click(screen.getByRole("button", { name: "Update state" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("invalid lifecycle transition");
    // The stored project is unchanged by the rejected transition.
    expect(backend.store.get(created.id)?.lifecycle_state).toBe("draft");
  });
});
