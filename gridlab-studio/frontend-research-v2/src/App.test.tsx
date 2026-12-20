import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import {
  ProjectError,
  type ResearchProject,
  type ResearchProjectCreateRequest,
  type ResearchProjectPort,
  type ResearchResultsCatalogue,
  type ResearchResultsCataloguePort,
  type ResearchProjectUpdateRequest,
} from "./research/port";

const ALLOWED_TRANSITIONS: Record<string, ReadonlySet<string>> = {
  draft: new Set(["draft", "ready"]),
  ready: new Set(["ready", "draft", "running"]),
  running: new Set(["running", "ready", "completed"]),
  completed: new Set(["completed", "running", "candidate_selected"]),
  candidate_selected: new Set(["candidate_selected", "completed", "handed_off"]),
  handed_off: new Set(["handed_off"]),
};

/** In-memory fake mirroring the backend project spine (Ticket 52 semantics). */
function fakeBackend() {
  const store = new Map<string, ResearchProject>();
  let counter = 0;
  const port: ResearchProjectPort & ResearchResultsCataloguePort = {
    async checkConnection() {
      return true;
    },
    async listProjects() {
      return [...store.values()].map((project) => ({ ...project }));
    },
    async createProject(request: ResearchProjectCreateRequest) {
      counter += 1;
      const now = new Date(Date.now() + counter * 1000).toISOString();
      const project: ResearchProject = {
        id: `project-${counter}`,
        name: request.name.trim(),
        revision: 1,
        lifecycle_state: "draft",
        resume_step: "data",
        created_at: now,
        updated_at: now,
        references: {},
      };
      store.set(project.id, project);
      return { ...project };
    },
    async getProject(id: string) {
      const project = store.get(id);
      if (!project) throw new ProjectError("not_found", "Research project not found");
      return { ...project };
    },
    async updateProject(id: string, request: ResearchProjectUpdateRequest) {
      const project = store.get(id);
      if (!project) throw new ProjectError("not_found", "Research project not found");
      if (request.expected_revision !== project.revision) {
        throw new ProjectError(
          "stale",
          `stale project revision: update expected ${request.expected_revision} but current is ${project.revision}.`,
        );
      }
      const nextState = request.lifecycle_state ?? project.lifecycle_state;
      if (!ALLOWED_TRANSITIONS[project.lifecycle_state].has(nextState)) {
        throw new ProjectError(
          "conflict",
          `invalid lifecycle transition from '${project.lifecycle_state}' to '${nextState}'.`,
        );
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
    async updateProjectResumeStep(id: string, resume_step: ResearchProject["resume_step"]) {
      const project = store.get(id);
      if (!project) throw new ProjectError("not_found", "Research project not found");
      const updated = { ...project, resume_step };
      store.set(id, updated);
      return { ...updated };
    },
    async loadResultsCatalogue(id: string) {
      const project = store.get(id);
      if (!project) throw new ProjectError("not_found", "Research project not found");
      return {
        project_id: id,
        project_revision: project.revision,
        generated_at: project.updated_at,
        items: [],
      } as ResearchResultsCatalogue;
    },
  };
  return { store, port };
}

beforeEach(() => {
  window.location.hash = "#/projects";
  window.localStorage.clear();
});

describe("Research Studio V2 shell", () => {
  it("renders a Research-only header with an Operations link and no live control", async () => {
    const { port } = fakeBackend();
    render(<App port={port} />);

    const header = screen.getByRole("banner");
    expect(within(header).getByText("GridLab Research Studio")).toBeTruthy();
    const operations = within(header).getByRole("link", { name: "Operations Studio" });
    expect(operations.getAttribute("href")).toContain("/studio/");
    // No runtime/live activation control is present anywhere in the shell.
    expect(screen.queryByRole("button", { name: /go live|activate|start trading|paper|testnet/i })).toBeNull();
    await screen.findByRole("heading", { name: "Research projects" });
  });

  it("shows the backend connection state honestly", async () => {
    const { port } = fakeBackend();
    render(<App port={port} />);
    await waitFor(() => expect(screen.getByText("Backend connected")).toBeTruthy());
  });

  it("renders honest empty states with no fabricated data", async () => {
    const { port } = fakeBackend();
    render(<App port={port} />);
    expect(await screen.findByText(/Your projects will appear here after you create one/i)).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Existing projects" })).toBeNull();
  });

  it("disables the primary action until a name is entered", async () => {
    const { port } = fakeBackend();
    render(<App port={port} />);
    const button = await screen.findByRole("button", { name: "Create project" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "BTCEUR" } });
    expect((button as HTMLButtonElement).disabled).toBe(false);
  });

  it("creates a project then restores the same backend project after a refresh", async () => {
    const { store, port } = fakeBackend();
    const { unmount } = render(<App port={port} />);

    fireEvent.change(await screen.findByLabelText("Project name"), { target: { value: "BTCEUR sweep" } });
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));

    await screen.findByRole("heading", { name: "BTCEUR sweep" });
    const id = [...store.keys()][0];
    expect(window.location.hash).toBe(`#/projects/${id}`);

    // Simulate a browser refresh: new App instance, same deep-link URL.
    unmount();
    window.location.hash = `#/projects/${id}`;
    render(<App port={port} />);

    expect(await screen.findByRole("heading", { name: "BTCEUR sweep" })).toBeTruthy();
    expect(screen.getByText(id)).toBeTruthy();
    expect(screen.getByText(/revision 1/)).toBeTruthy();
  });

  it("shows the four ordered destinations", async () => {
    const { store, port } = fakeBackend();
    const created = await port.createProject({ name: "Ordered" });
    void store;
    window.location.hash = `#/projects/${created.id}`;
    render(<App port={port} />);

    const nav = await screen.findByRole("navigation", { name: "Research workflow" });
    const links = within(nav).getAllByRole("link");
    expect(links.map((link) => within(link).getByText(/^(Data|Research|Results|Candidates)$/).textContent)).toEqual([
      "Data",
      "Research",
      "Results",
      "Candidates",
    ]);
  });

  it("exposes an honest, colour-independent state for each step", async () => {
    const { port } = fakeBackend();
    const created = await port.createProject({ name: "Fresh" });
    window.location.hash = `#/projects/${created.id}`;
    render(<App port={port} />);

    const nav = await screen.findByRole("navigation", { name: "Research workflow" });
    // A brand-new project (no bound references) exposes its real prerequisites.
    expect(within(nav).getByText("Action required")).toBeTruthy();
    expect(within(nav).getByText("Waiting for data")).toBeTruthy();
    expect(within(nav).getByText("No experiments")).toBeTruthy();
    expect(within(nav).getByText("No candidates")).toBeTruthy();
  });

  it("offers a real navigation to the prerequisite from a blocked destination", async () => {
    const { port } = fakeBackend();
    const created = await port.createProject({ name: "Prereq" });
    window.location.hash = `#/projects/${created.id}/research`;
    render(<App port={port} />);

    await screen.findByRole("heading", { name: "Research" });
    // Research is blocked on data; its one primary action goes to Data.
    fireEvent.click(screen.getByRole("button", { name: "Go to Data" }));
    await waitFor(() => expect(window.location.hash).toBe(`#/projects/${created.id}/data`));
    expect(await screen.findByRole("heading", { name: "Data" })).toBeTruthy();
  });

  it("resumes at the backend-recorded step", async () => {
    const { store, port } = fakeBackend();
    const created = await port.createProject({ name: "Resume me" });
    store.set(created.id, { ...created, resume_step: "results", revision: 2 });

    window.location.hash = `#/projects/${created.id}`;
    render(<App port={port} />);

    const nav = await screen.findByRole("navigation", { name: "Research workflow" });
    await waitFor(() =>
      expect(within(nav).getByRole("link", { name: /Results/ }).getAttribute("aria-current")).toBe("page"),
    );
  });

  it("persists the last visited destination without advancing the project revision", async () => {
    const { store, port } = fakeBackend();
    const created = await port.createProject({ name: "Resume without churn" });
    const updateCoreProject = vi.spyOn(port, "updateProject");
    window.location.hash = `#/projects/${created.id}`;
    const firstView = render(<App port={port} />);

    const nav = await screen.findByRole("navigation", { name: "Research workflow" });
    fireEvent.click(within(nav).getByRole("link", { name: /Research/ }));

    await waitFor(() => {
      expect(store.get(created.id)?.resume_step).toBe("research");
      expect(store.get(created.id)?.revision).toBe(1);
    });
    expect(updateCoreProject).not.toHaveBeenCalled();
    firstView.unmount();

    window.location.hash = `#/projects/${created.id}`;
    render(<App port={port} />);
    const reopenedNav = await screen.findByRole("navigation", { name: "Research workflow" });
    await waitFor(() => expect(
      within(reopenedNav).getByRole("link", { name: /Research/ }).getAttribute("aria-current"),
    ).toBe("page"));
    expect(store.get(created.id)?.revision).toBe(1);
  });

  it("fails closed and surfaces the backend reason on an invalid transition", async () => {
    const { store, port } = fakeBackend();
    const created = await port.createProject({ name: "Bad move" });

    window.location.hash = `#/projects/${created.id}`;
    render(<App port={port} />);

    await screen.findByRole("heading", { name: "Bad move" });
    fireEvent.click(screen.getByRole("button", { name: "Manage project" }));
    const lifecycle = await screen.findByLabelText("Lifecycle state");
    expect(within(lifecycle).queryByRole("option", { name: "Candidate selected" })).toBeNull();
    expect(within(lifecycle).queryByRole("option", { name: "Handed off" })).toBeNull();
    fireEvent.change(lifecycle, { target: { value: "completed" } });
    fireEvent.click(screen.getByRole("button", { name: "Update state" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("invalid lifecycle transition");
    expect(store.get(created.id)?.lifecycle_state).toBe("draft");
    // The dialog stays open so the operator can correct the rejected change.
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("surfaces a stale-revision refusal and resyncs without overwriting", async () => {
    const { store, port } = fakeBackend();
    const created = await port.createProject({ name: "Stale test" });

    window.location.hash = `#/projects/${created.id}`;
    render(<App port={port} />);
    await screen.findByRole("heading", { name: "Stale test" });
    fireEvent.click(screen.getByRole("button", { name: "Manage project" }));

    // Another writer advances the backend revision behind this view's back.
    store.set(created.id, { ...created, name: "Renamed elsewhere", revision: 2 });

    fireEvent.change(await screen.findByLabelText("Rename project"), { target: { value: "My rename" } });
    fireEvent.click(screen.getByRole("button", { name: "Rename" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/stale project revision/i);
    // Resynced to backend truth; the local rename was not silently applied.
    await waitFor(() => expect(store.get(created.id)?.name).toBe("Renamed elsewhere"));
    expect(await screen.findByRole("heading", { name: "Renamed elsewhere" })).toBeTruthy();
  });

  it("explains a missing project distinctly from other failures", async () => {
    const { port } = fakeBackend();
    window.location.hash = "#/projects/does-not-exist";
    render(<App port={port} />);
    expect(await screen.findByRole("heading", { name: "Project not found" })).toBeTruthy();
  });

  it("keeps project administration subordinate in a Manage project dialog", async () => {
    const { port } = fakeBackend();
    const created = await port.createProject({ name: "Subordinate" });
    window.location.hash = `#/projects/${created.id}`;
    render(<App port={port} />);

    await screen.findByRole("heading", { name: "Subordinate" });
    // Administration controls are not part of the always-visible workflow.
    expect(screen.queryByLabelText("Rename project")).toBeNull();
    expect(screen.queryByLabelText("Lifecycle state")).toBeNull();

    const manageButton = screen.getByRole("button", { name: "Manage project" });
    manageButton.focus();
    fireEvent.click(manageButton);
    const dialog = await screen.findByRole("dialog");
    expect(document.activeElement).toBe(within(dialog).getByLabelText("Rename project"));
    expect(within(dialog).getByLabelText("Rename project")).toBeTruthy();
    expect(within(dialog).getByLabelText("Lifecycle state")).toBeTruthy();

    fireEvent.change(within(dialog).getByLabelText("Rename project"), { target: { value: "Subordinate updated" } });
    expect(document.activeElement).toBe(within(dialog).getByLabelText("Rename project"));

    fireEvent.click(within(dialog).getByRole("button", { name: "Close manage project" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(document.activeElement).toBe(manageButton);
  });

  it("renames a project from the dialog and closes on success", async () => {
    const { store, port } = fakeBackend();
    const created = await port.createProject({ name: "Old name" });
    window.location.hash = `#/projects/${created.id}`;
    render(<App port={port} />);

    await screen.findByRole("heading", { name: "Old name" });
    fireEvent.click(screen.getByRole("button", { name: "Manage project" }));
    fireEvent.change(await screen.findByLabelText("Rename project"), { target: { value: "New name" } });
    fireEvent.click(screen.getByRole("button", { name: "Rename" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByRole("heading", { name: "New name" })).toBeTruthy();
    expect(store.get(created.id)?.name).toBe("New name");
  });

  it("labels form controls and exposes landmark navigation", async () => {
    const { port } = fakeBackend();
    const created = await port.createProject({ name: "A11y" });
    window.location.hash = `#/projects/${created.id}`;
    render(<App port={port} />);

    await screen.findByRole("heading", { name: "A11y" });
    // Labelled controls live in the subordinate Manage project dialog.
    fireEvent.click(screen.getByRole("button", { name: "Manage project" }));
    expect(await screen.findByLabelText("Rename project")).toBeTruthy();
    expect(screen.getByLabelText("Lifecycle state")).toBeTruthy();
    // Landmarks.
    expect(screen.getByRole("banner")).toBeTruthy();
    expect(screen.getAllByRole("main")).toHaveLength(1);
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByRole("navigation", { name: "Research workflow" })).toBeTruthy();
  });

  it("reports an offline backend without inventing project success", async () => {
    const { port } = fakeBackend();
    const offline = vi.spyOn(port, "listProjects").mockRejectedValue(
      new ProjectError("offline", "Cannot reach the Research backend."),
    );
    render(<App port={port} />);
    expect(await screen.findByText(/backend is unavailable/i)).toBeTruthy();
    offline.mockRestore();
  });
});
