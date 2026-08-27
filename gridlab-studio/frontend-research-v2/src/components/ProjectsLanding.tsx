import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";

import { lifecycleLabel } from "../research/destinations";
import {
  ProjectError,
  type ResearchProject,
  type ResearchProjectPort,
} from "../research/port";
import { readLastProject, rememberLastProject } from "../research/storage";
import { navigate, projectHref } from "../routing";

type CreateState = "idle" | "busy" | "success" | "error";

/**
 * Projects landing. Creating a project and browsing project history are two
 * visually distinct sections. The primary action exposes enabled, disabled,
 * busy, success, and failure states. The backend record and URL are
 * authoritative; the remembered last-project id is only a convenience shortcut.
 */
export function ProjectsLanding({ port }: { port: ResearchProjectPort }) {
  const [projects, setProjects] = useState<ResearchProject[]>();
  const [loadError, setLoadError] = useState<string>();
  const [name, setName] = useState("");
  const [createState, setCreateState] = useState<CreateState>("idle");
  const [createError, setCreateError] = useState<string>();

  const load = useCallback(() => {
    setLoadError(undefined);
    port
      .listProjects()
      .then(setProjects)
      .catch((reason: unknown) => {
        setProjects([]);
        setLoadError(
          reason instanceof ProjectError && reason.kind === "offline"
            ? "The Research backend is unavailable. Reconnect to load your projects."
            : reason instanceof Error
              ? reason.message
              : "Could not load projects.",
        );
      });
  }, [port]);

  useEffect(load, [load]);

  const create = useCallback(
    async (event: FormEvent) => {
      event.preventDefault();
      const trimmed = name.trim();
      if (!trimmed) return;
      setCreateState("busy");
      setCreateError(undefined);
      try {
        const created = await port.createProject({ name: trimmed });
        rememberLastProject(created.id);
        setCreateState("success");
        navigate(projectHref(created.id));
      } catch (reason) {
        setCreateState("error");
        setCreateError(reason instanceof Error ? reason.message : "Could not create the project.");
      }
    },
    [name, port],
  );

  const lastProjectId = useMemo(() => readLastProject(), []);
  const lastProject = projects?.find((project) => project.id === lastProjectId);
  const disabled = createState === "busy" || !name.trim();

  return (
    <main className="workspace" aria-labelledby="projects-heading">
      <div className="page-head">
        <div>
          <p className="eyebrow">Projects</p>
          <h1 id="projects-heading">Research projects</h1>
          <p className="page-head__lede">
            Create a durable project, then move through Data, Research, Results, and Candidates.
            The backend owns each record; this list only reflects it.
          </p>
        </div>
        {lastProject && (
          <a className="button button--ghost" href={projectHref(lastProject.id)}>
            Resume “{lastProject.name}”
          </a>
        )}
      </div>

      <div className="projects-grid">
        <section className="card create-project" aria-labelledby="create-heading">
          <h2 id="create-heading">Create a project</h2>
          <p className="card__lede">A project is an orchestration record. Only a name is required to begin.</p>
          <form onSubmit={create} noValidate>
            <div className="field">
              <label htmlFor="project-name">Project name</label>
              <input
                id="project-name"
                name="project-name"
                value={name}
                maxLength={200}
                autoComplete="off"
                placeholder="BTCEUR regime sweep"
                aria-describedby={createError ? "create-error" : undefined}
                onChange={(event) => {
                  setName(event.currentTarget.value);
                  if (createState !== "busy") setCreateState("idle");
                }}
              />
            </div>
            <button type="submit" className="button button--primary" disabled={disabled} data-state={createState}>
              {createState === "busy" ? "Creating…" : createState === "success" ? "Created" : "Create project"}
            </button>
            {createError && (
              <p id="create-error" className="inline-error" role="alert">
                {createError}
              </p>
            )}
          </form>
        </section>

        <section className="card project-history" aria-labelledby="history-heading">
          <h2 id="history-heading">Project history</h2>
          {loadError && (
            <p className="inline-error" role="alert">
              {loadError}
            </p>
          )}
          {projects === undefined && <p className="muted">Loading projects…</p>}
          {projects && projects.length === 0 && !loadError && (
            <p className="muted">No projects yet. Create one to begin — nothing is assumed to exist.</p>
          )}
          {projects && projects.length > 0 && (
            <ul className="project-list" aria-label="Existing projects">
              {[...projects]
                .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
                .map((project) => (
                  <li key={project.id}>
                    <a href={projectHref(project.id)}>
                      <span className="project-list__name">{project.name}</span>
                      <span className={`badge state-${project.lifecycle_state}`}>
                        {lifecycleLabel(project.lifecycle_state)}
                      </span>
                      <span className="project-list__meta tnum">
                        rev {project.revision} · {new Date(project.updated_at).toLocaleString()}
                      </span>
                    </a>
                  </li>
                ))}
            </ul>
          )}
        </section>
      </div>
    </main>
  );
}
