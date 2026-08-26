import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";

import type {
  ResearchPort,
  ResearchProject,
  ResearchProjectReferences,
} from "./port";

export const PROJECT_STEPS = ["data", "research", "results", "candidates"] as const;
export type ProjectStep = (typeof PROJECT_STEPS)[number];

const LIFECYCLE_STATES = [
  "draft",
  "ready",
  "running",
  "completed",
  "candidate_selected",
  "handed_off",
] as const;
type LifecycleState = (typeof LIFECYCLE_STATES)[number];

const LAST_PROJECT_KEY = "gridlab.studio.lastResearchProject";

const STEP_META: Record<
  ProjectStep,
  { label: string; blurb: string; legacyHref: string; legacyLabel: string; reference: keyof ResearchProjectReferences }
> = {
  data: {
    label: "Data",
    blurb: "Select the backend-verified market data this project will replay. Availability and admissibility stay backend-owned.",
    legacyHref: "#/research/data",
    legacyLabel: "Open verified market data",
    reference: "data",
  },
  research: {
    label: "Research",
    blurb: "Configure the regime-aware strategy and run durable search. The backend owns every financial calculation.",
    legacyHref: "#/research/experiments",
    legacyLabel: "Open experiments",
    reference: "configuration",
  },
  results: {
    label: "Results",
    blurb: "Review completed runs, evidence, and robustness. The Studio renders backend results; it never recomputes them.",
    legacyHref: "#/research/runs",
    legacyLabel: "Open runs",
    reference: "results",
  },
  candidates: {
    label: "Candidates",
    blurb: "Record candidate decisions and prepare handoff. No Paper, Testnet, or live authority is granted here.",
    legacyHref: "#/research/candidate-selection",
    legacyLabel: "Open candidate selection",
    reference: "candidate",
  },
};

function lifecycleLabel(state: LifecycleState | string): string {
  return String(state).replace(/_/g, " ");
}

function rememberLastProject(id: string): void {
  try {
    window.localStorage.setItem(LAST_PROJECT_KEY, id);
  } catch {
    /* storage is a non-authoritative convenience; ignore quota/privacy errors */
  }
}

export function readLastProject(): string | undefined {
  try {
    return window.localStorage.getItem(LAST_PROJECT_KEY) ?? undefined;
  } catch {
    return undefined;
  }
}

function navigate(hash: string): void {
  window.location.hash = hash;
}

/**
 * Ticket 52 — the additive Research project shell. It orchestrates one
 * durable, backend-owned project across the Data → Research → Results →
 * Candidates destinations. The browser may remember the last opened project id
 * for convenience, but the backend remains the sole authority for identity,
 * revision, lifecycle state, and references.
 */
export function ResearchProjectShell({
  research,
  projectId,
  projectStep,
}: {
  research: ResearchPort;
  projectId?: string;
  projectStep?: ProjectStep;
}) {
  if (
    !research.listResearchProjects
    || !research.createResearchProject
    || !research.getResearchProject
    || !research.updateResearchProject
  ) {
    return (
      <main className="workspace">
        <div className="page-title">
          <div>
            <p className="eyebrow">Research · Projects</p>
            <h1>Research projects unavailable</h1>
            <p>This Studio build is not connected to the backend project service.</p>
          </div>
        </div>
      </main>
    );
  }

  return projectId
    ? <ProjectDetail research={research} projectId={projectId} projectStep={projectStep} />
    : <ProjectIndex research={research} />;
}

function ProjectIndex({ research }: { research: ResearchPort }) {
  const [projects, setProjects] = useState<ResearchProject[]>();
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  const load = useCallback(() => {
    research.listResearchProjects?.()
      .then(setProjects)
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "Could not load projects"));
  }, [research]);

  useEffect(load, [load]);

  const create = useCallback(async (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim() || !research.createResearchProject) return;
    setBusy(true);
    setError(undefined);
    try {
      const created = await research.createResearchProject({ name: name.trim() });
      rememberLastProject(created.id);
      navigate(`#/research/projects/${created.id}`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not create project");
    } finally {
      setBusy(false);
    }
  }, [name, research]);

  const lastProject = readLastProject();

  return (
    <main className="workspace">
      <div className="page-title">
        <div>
          <p className="eyebrow">Research · Projects</p>
          <h1>Research projects</h1>
          <p>Create a durable project, then move through Data, Research, Results, and Candidates. The backend owns the record; this list only reflects it.</p>
        </div>
        {lastProject && <a className="scope" href={`#/research/projects/${lastProject}`}>Resume last project</a>}
      </div>

      {error && <p className="error" role="alert">{error}</p>}

      <section className="focus-card" aria-labelledby="create-project-heading">
        <h2 id="create-project-heading">Create a project</h2>
        <form onSubmit={create} className="production-controls friendly">
          <label>
            Project name
            <input
              aria-label="Project name"
              value={name}
              onChange={(event) => setName(event.currentTarget.value)}
              placeholder="BTCEUR regime sweep"
              maxLength={200}
            />
          </label>
          <button type="submit" disabled={busy || !name.trim()}>{busy ? "Creating…" : "Create project"}</button>
        </form>
      </section>

      <section className="focus-card" aria-labelledby="open-project-heading">
        <h2 id="open-project-heading">Open an existing project</h2>
        {projects === undefined && <p>Loading projects…</p>}
        {projects && projects.length === 0 && <p>No projects yet. Create one above to begin.</p>}
        {projects && projects.length > 0 && (
          <ul className="project-list" aria-label="Research projects">
            {projects.map((project) => (
              <li key={project.id}>
                <a href={`#/research/projects/${project.id}`}>
                  <strong>{project.name}</strong>
                  <span className={`project-state state-${project.lifecycle_state}`}>{lifecycleLabel(project.lifecycle_state)}</span>
                  <small>revision {project.revision} · updated {new Date(project.updated_at).toLocaleString()}</small>
                </a>
              </li>
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}

function ProjectDetail({
  research,
  projectId,
  projectStep,
}: {
  research: ResearchPort;
  projectId: string;
  projectStep?: ProjectStep;
}) {
  const [project, setProject] = useState<ResearchProject>();
  const [error, setError] = useState<string>();
  const [notFound, setNotFound] = useState(false);
  const [renameValue, setRenameValue] = useState("");
  const [pendingState, setPendingState] = useState<LifecycleState | "">("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    setError(undefined);
    research.getResearchProject?.(projectId)
      .then((value) => {
        setProject(value);
        setRenameValue(value.name);
        rememberLastProject(value.id);
      })
      .catch((reason: unknown) => {
        if (reason instanceof Error && /returned 404|not found/i.test(reason.message)) {
          setNotFound(true);
        } else {
          setError(reason instanceof Error ? reason.message : "Could not open project");
        }
      });
  }, [research, projectId]);

  useEffect(load, [load]);

  const activeStep: ProjectStep = projectStep ?? project?.resume_step ?? "data";

  const mutate = useCallback(async (change: Record<string, unknown>, successStep?: ProjectStep) => {
    if (!project || !research.updateResearchProject) return;
    setBusy(true);
    setError(undefined);
    try {
      const updated = await research.updateResearchProject(project.id, {
        expected_revision: project.revision,
        ...change,
      });
      setProject(updated);
      setRenameValue(updated.name);
      setPendingState("");
      if (successStep) navigate(`#/research/projects/${updated.id}/${successStep}`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Update failed");
      // Resync to backend truth (e.g. after a stale-revision rejection) without
      // clearing the error the operator needs to see.
      research.getResearchProject?.(project.id)
        .then((fresh) => { setProject(fresh); setRenameValue(fresh.name); })
        .catch(() => { /* keep the surfaced error */ });
    } finally {
      setBusy(false);
    }
  }, [project, research]);

  if (notFound) {
    return (
      <main className="workspace">
        <div className="page-title">
          <div>
            <p className="eyebrow">Research · Projects</p>
            <h1>Project not found</h1>
            <p>This project id is not in the backend record. It may have been created in a different local Studio.</p>
          </div>
          <a className="scope" href="#/research/projects">Back to projects</a>
        </div>
      </main>
    );
  }

  if (!project) {
    return <main className="workspace"><p>{error ?? "Loading project…"}</p></main>;
  }

  const stepMeta = STEP_META[activeStep];
  const boundReference = project.references?.[stepMeta.reference];

  return (
    <main className="workspace">
      <div className="page-title">
        <div>
          <p className="eyebrow">Research · Project</p>
          <h1>{project.name}</h1>
          <p>Durable backend-owned project. Data, Research, Results, and Candidates are views of the same record — the browser never owns its identity or state.</p>
        </div>
        <div className="page-title-actions">
          <span className={`scope project-state state-${project.lifecycle_state}`}>{lifecycleLabel(project.lifecycle_state)}</span>
          <a className="scope" href="#/research/projects">All projects</a>
          <a className="scope" href={`#/research/projects/${project.id}/${project.resume_step}`}>Resume at {STEP_META[project.resume_step as ProjectStep]?.label ?? project.resume_step}</a>
        </div>
      </div>

      <dl className="summary-grid project-identity" aria-label="Project identity">
        <div><dt>Project id</dt><dd>{project.id}</dd></div>
        <div><dt>Revision</dt><dd>{project.revision}</dd></div>
        <div><dt>Created</dt><dd>{new Date(project.created_at).toLocaleString()}</dd></div>
        <div><dt>Updated</dt><dd>{new Date(project.updated_at).toLocaleString()}</dd></div>
      </dl>

      {error && <p className="error" role="alert">{error}</p>}

      <nav aria-label="Project destinations" className="project-destinations">
        {PROJECT_STEPS.map((step) => (
          <a
            key={step}
            href={`#/research/projects/${project.id}/${step}`}
            className={activeStep === step ? "active" : ""}
            aria-current={activeStep === step ? "page" : undefined}
            onClick={() => void mutate({ resume_step: step })}
          >
            {STEP_META[step].label}
          </a>
        ))}
      </nav>

      <section className="focus-card" aria-labelledby="destination-heading">
        <div className="result-heading">
          <div>
            <p className="eyebrow">Destination · {stepMeta.label}</p>
            <h2 id="destination-heading">{stepMeta.label}</h2>
            <p className="section-copy">{stepMeta.blurb}</p>
          </div>
          <a className="scope" href={stepMeta.legacyHref}>{stepMeta.legacyLabel}</a>
        </div>
        <p>{boundReference ? `Bound record: ${boundReference}` : "No record is associated with this destination yet."}</p>
      </section>

      <section className="focus-card" aria-labelledby="project-controls-heading">
        <h2 id="project-controls-heading">Project controls</h2>
        <form
          className="production-controls friendly"
          onSubmit={(event) => { event.preventDefault(); void mutate({ name: renameValue.trim() }); }}
        >
          <label>
            Rename project
            <input
              aria-label="Rename project"
              value={renameValue}
              onChange={(event) => setRenameValue(event.currentTarget.value)}
              maxLength={200}
            />
          </label>
          <button type="submit" disabled={busy || !renameValue.trim() || renameValue.trim() === project.name}>Rename</button>
        </form>

        <form
          className="production-controls friendly"
          onSubmit={(event) => { event.preventDefault(); if (pendingState) void mutate({ lifecycle_state: pendingState }); }}
        >
          <label>
            Lifecycle state
            <select
              aria-label="Lifecycle state"
              value={pendingState || project.lifecycle_state}
              onChange={(event) => setPendingState(event.currentTarget.value as LifecycleState)}
            >
              {LIFECYCLE_STATES.map((state) => (
                <option key={state} value={state}>{lifecycleLabel(state)}</option>
              ))}
            </select>
          </label>
          <button type="submit" disabled={busy || !pendingState || pendingState === project.lifecycle_state}>Update state</button>
        </form>
        <p className="section-copy">The backend validates every transition. Invalid moves are refused with an actionable reason and leave the project unchanged.</p>
      </section>
    </main>
  );
}
