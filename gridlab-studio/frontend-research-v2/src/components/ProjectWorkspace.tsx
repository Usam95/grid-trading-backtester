import { useCallback, useEffect, useState, type FormEvent } from "react";

import { DestinationPanel } from "./DestinationPanel";
import { JobStatusRegion } from "./JobStatusRegion";
import { WorkflowNav } from "./WorkflowNav";
import { lifecycleLabel } from "../research/destinations";
import {
  LIFECYCLE_STATES,
  ProjectError,
  type LifecycleState,
  type ResearchProject,
  type ResearchProjectPort,
  type ResearchProjectUpdateRequest,
  type WorkflowDestination,
} from "../research/port";
import { rememberLastProject } from "../research/storage";
import { navigate, projectHref, projectsHref } from "../routing";

type LoadStatus = "loading" | "ready" | "not_found" | "offline" | "error";

/**
 * The single-project workspace. It renders a backend-owned project across the
 * four destinations. Identity, revision, lifecycle, resume step, and references
 * are shown exactly as returned. Mutations always send `expected_revision`; a
 * stale rejection is surfaced with a resync, never a silent overwrite.
 */
export function ProjectWorkspace({
  port,
  projectId,
  destination,
}: {
  port: ResearchProjectPort;
  projectId: string;
  destination?: WorkflowDestination;
}) {
  const [project, setProject] = useState<ResearchProject>();
  const [status, setStatus] = useState<LoadStatus>("loading");
  const [loadError, setLoadError] = useState<string>();
  const [actionError, setActionError] = useState<string>();
  const [renameValue, setRenameValue] = useState("");
  const [pendingState, setPendingState] = useState<LifecycleState | "">("");
  const [busy, setBusy] = useState(false);

  const applyLoaded = useCallback((value: ResearchProject) => {
    setProject(value);
    setRenameValue(value.name);
    setStatus("ready");
    rememberLastProject(value.id);
  }, []);

  const load = useCallback(() => {
    setStatus("loading");
    setLoadError(undefined);
    port
      .getProject(projectId)
      .then(applyLoaded)
      .catch((reason: unknown) => {
        if (reason instanceof ProjectError && reason.kind === "not_found") {
          setStatus("not_found");
        } else if (reason instanceof ProjectError && reason.kind === "offline") {
          setStatus("offline");
          setLoadError(reason.message);
        } else {
          setStatus("error");
          setLoadError(reason instanceof Error ? reason.message : "Could not open the project.");
        }
      });
  }, [port, projectId, applyLoaded]);

  useEffect(load, [load]);

  const mutate = useCallback(
    async (change: Omit<ResearchProjectUpdateRequest, "expected_revision">, nextDestination?: WorkflowDestination) => {
      if (!project) return;
      setBusy(true);
      setActionError(undefined);
      try {
        const updated = await port.updateProject(project.id, {
          expected_revision: project.revision,
          ...change,
        });
        setProject(updated);
        setRenameValue(updated.name);
        setPendingState("");
        if (nextDestination) navigate(projectHref(updated.id, nextDestination));
      } catch (reason) {
        const message = reason instanceof Error ? reason.message : "The update was rejected.";
        setActionError(
          reason instanceof ProjectError && reason.kind === "stale"
            ? `${message} Reloaded to the latest backend revision — reapply your change.`
            : message,
        );
        if (reason instanceof ProjectError && reason.kind === "stale") {
          // Resync to backend truth without clearing the surfaced explanation.
          port
            .getProject(project.id)
            .then((fresh) => {
              setProject(fresh);
              setRenameValue(fresh.name);
              setPendingState("");
            })
            .catch(() => {
              /* keep the surfaced error; a follow-up load can recover */
            });
        }
      } finally {
        setBusy(false);
      }
    },
    [project, port],
  );

  if (status === "loading") {
    return (
      <main className="workspace" aria-busy="true">
        <p className="muted" role="status">Loading project…</p>
      </main>
    );
  }

  if (status === "not_found") {
    return (
      <ProjectMessage
        title="Project not found"
        body="This project id is not in the backend record. It may have been created in a different local Studio, or removed."
      />
    );
  }

  if (status === "offline") {
    return (
      <ProjectMessage
        title="Backend unavailable"
        body={loadError ?? "The Research backend is not reachable right now."}
        onRetry={load}
      />
    );
  }

  if (status === "error" || !project) {
    return (
      <ProjectMessage
        title="Could not open the project"
        body={loadError ?? "An unexpected error occurred."}
        onRetry={load}
      />
    );
  }

  const activeDestination: WorkflowDestination = destination ?? project.resume_step;

  return (
    <main className="workspace" aria-labelledby="project-heading">
      <div className="project-context">
        <div className="project-context__identity">
          <p className="eyebrow">Project</p>
          <h1 id="project-heading">{project.name}</h1>
          <p className="project-context__ids tnum">
            <span className="badge-id" title="Backend project identity">{project.id}</span>
            <span className="muted">revision {project.revision}</span>
          </p>
        </div>
        <div className="project-context__state">
          <span className={`badge state-${project.lifecycle_state}`}>
            {lifecycleLabel(project.lifecycle_state)}
          </span>
          <a className="button button--ghost" href={projectsHref()}>All projects</a>
        </div>
      </div>

      <WorkflowNav
        projectId={project.id}
        active={activeDestination}
        onNavigate={(next) => {
          if (next !== project.resume_step) void mutate({ resume_step: next }, next);
          else navigate(projectHref(project.id, next));
        }}
      />

      <JobStatusRegion />

      <div className="project-body">
        <DestinationPanel destination={activeDestination} project={project} />

        <section className="card controls" aria-labelledby="controls-heading">
          <h2 id="controls-heading">Project controls</h2>
          {actionError && (
            <p className="inline-error" role="alert">{actionError}</p>
          )}

          <form
            className="control-row"
            onSubmit={(event: FormEvent) => {
              event.preventDefault();
              if (renameValue.trim() && renameValue.trim() !== project.name) {
                void mutate({ name: renameValue.trim() });
              }
            }}
          >
            <div className="field">
              <label htmlFor="rename">Rename project</label>
              <input
                id="rename"
                value={renameValue}
                maxLength={200}
                autoComplete="off"
                onChange={(event) => setRenameValue(event.currentTarget.value)}
              />
            </div>
            <button
              type="submit"
              className="button button--primary"
              disabled={busy || !renameValue.trim() || renameValue.trim() === project.name}
            >
              {busy ? "Saving…" : "Rename"}
            </button>
          </form>

          <form
            className="control-row"
            onSubmit={(event: FormEvent) => {
              event.preventDefault();
              if (pendingState && pendingState !== project.lifecycle_state) {
                void mutate({ lifecycle_state: pendingState });
              }
            }}
          >
            <div className="field">
              <label htmlFor="lifecycle">Lifecycle state</label>
              <select
                id="lifecycle"
                value={pendingState || project.lifecycle_state}
                onChange={(event) => setPendingState(event.currentTarget.value as LifecycleState)}
              >
                {LIFECYCLE_STATES.map((state) => (
                  <option key={state} value={state}>{lifecycleLabel(state)}</option>
                ))}
              </select>
            </div>
            <button
              type="submit"
              className="button button--primary"
              disabled={busy || !pendingState || pendingState === project.lifecycle_state}
            >
              {busy ? "Saving…" : "Update state"}
            </button>
          </form>
          <p className="muted controls__note">
            The backend validates every transition. Invalid moves are refused with an actionable
            reason and leave the project unchanged.
          </p>
        </section>
      </div>
    </main>
  );
}

function ProjectMessage({
  title,
  body,
  onRetry,
}: {
  title: string;
  body: string;
  onRetry?: () => void;
}) {
  return (
    <main className="workspace" aria-labelledby="message-heading">
      <section className="card message-card">
        <h1 id="message-heading">{title}</h1>
        <p>{body}</p>
        <div className="message-card__actions">
          <a className="button button--ghost" href={projectsHref()}>Back to projects</a>
          {onRetry && (
            <button type="button" className="button button--primary" onClick={onRetry}>
              Retry
            </button>
          )}
        </div>
      </section>
    </main>
  );
}
