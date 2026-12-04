import { useCallback, useEffect, useState } from "react";

import { DestinationPanel } from "./DestinationPanel";
import { CandidatesWorkspace } from "./CandidatesWorkspace";
import { DataWorkspace } from "./DataWorkspace";
import { ResearchWorkspace } from "./ResearchWorkspace";
import { ResultsWorkspace } from "./ResultsWorkspace";
import { ManageProjectDialog } from "./ManageProjectDialog";
import { WorkflowNav } from "./WorkflowNav";
import { lifecycleLabel } from "../research/destinations";
import {
  ProjectError,
  type LifecycleState,
  type ResearchProject,
  type ResearchProjectPort,
  type ResearchProjectUpdateRequest,
  type WorkflowDestination,
  isResearchDataPort,
  isResearchConfigurationPort,
  isResearchResultsPort,
  isResearchCandidatesPort,
} from "../research/port";
import { rememberLastProject } from "../research/storage";
import { workflowState } from "../research/workflow";
import {
  navigate,
  projectHref,
  projectsHref,
  type ResultSectionKey,
  type ResultSelectionRoute,
  type ResearchContextRoute,
} from "../routing";

type LoadStatus = "loading" | "ready" | "not_found" | "offline" | "error";

/**
 * The single-project workspace. It renders a backend-owned project across the
 * four ordered destinations, leading with the workflow rather than project
 * administration. Identity, revision, lifecycle, resume step, and references are
 * shown exactly as returned. Mutations always send `expected_revision`; a stale
 * rejection resyncs to backend truth and is never silently overwritten.
 */
export function ProjectWorkspace({
  port,
  projectId,
  destination,
  result,
  section,
  auditRecordKey,
  research,
}: {
  port: ResearchProjectPort;
  projectId: string;
  destination?: WorkflowDestination;
  result?: ResultSelectionRoute;
  section?: ResultSectionKey;
  auditRecordKey?: string;
  research?: ResearchContextRoute;
}) {
  const [project, setProject] = useState<ResearchProject>();
  const [status, setStatus] = useState<LoadStatus>("loading");
  const [loadError, setLoadError] = useState<string>();
  const [actionError, setActionError] = useState<string>();
  const [renameValue, setRenameValue] = useState("");
  const [pendingState, setPendingState] = useState<LifecycleState | "">("");
  const [busy, setBusy] = useState(false);
  const [manageOpen, setManageOpen] = useState(false);
  const [resultsAvailable, setResultsAvailable] = useState(false);
  const markResultsAvailable = useCallback(() => setResultsAvailable(true), []);

  const applyLoaded = useCallback((value: ResearchProject) => {
    setProject(value);
    setRenameValue(value.name);
    setStatus("ready");
    rememberLastProject(value.id);
  }, []);

  const load = useCallback(() => {
    setStatus("loading");
    setLoadError(undefined);
    setResultsAvailable(false);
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
    async (
      change: Omit<ResearchProjectUpdateRequest, "expected_revision">,
      nextDestination?: WorkflowDestination,
    ): Promise<boolean> => {
      if (!project) return false;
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
        return true;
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
        return false;
      } finally {
        setBusy(false);
      }
    },
    [project, port],
  );

  const goTo = useCallback(
    (next: WorkflowDestination) => {
      if (!project) return;
      if (next !== project.resume_step) void mutate({ resume_step: next }, next);
      else navigate(projectHref(project.id, next));
    },
    [project, mutate],
  );

  const openManage = useCallback(() => {
    setActionError(undefined);
    if (project) {
      setRenameValue(project.name);
      setPendingState("");
    }
    setManageOpen(true);
  }, [project]);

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

  const baseStates = workflowState(project);
  const states = resultsAvailable
    ? {
        ...baseStates,
        results: {
          ...baseStates.results,
          label: "Results available",
          detail: "Backend result records are available for this project.",
          tone: "done" as const,
          action: "Review results",
          prerequisite: undefined,
        },
      }
    : baseStates;
  const activeDestination: WorkflowDestination = destination ?? project.resume_step;

  return (
    <main className="workspace" aria-labelledby="project-heading">
      <div className="project-bar">
        <div className="project-bar__identity">
          <p className="eyebrow">Project</p>
          <h1 id="project-heading">{project.name}</h1>
          <p className="project-bar__ids tnum">
            <span className={`badge state-${project.lifecycle_state}`}>
              {lifecycleLabel(project.lifecycle_state)}
            </span>
            <span className="badge-id" title="Backend project identity">{project.id}</span>
            <span className="muted">revision {project.revision}</span>
          </p>
        </div>
        <div className="project-bar__actions">
          <button type="button" className="button button--ghost" onClick={openManage}>
            Manage project
          </button>
          <a className="button button--ghost" href={projectsHref()}>All projects</a>
        </div>
      </div>

      <WorkflowNav
        projectId={project.id}
        active={activeDestination}
        states={states}
        onNavigate={goTo}
      />

      <div className="project-body">
        {activeDestination === "data" && isResearchDataPort(port) ? (
          <DataWorkspace port={port} project={project} onProjectChange={applyLoaded} />
        ) : activeDestination === "research" && isResearchConfigurationPort(port) && project.references?.data ? (
          <ResearchWorkspace port={port} project={project} onProjectChange={applyLoaded} context={research} />
        ) : activeDestination === "results" && isResearchResultsPort(port) ? (
          <ResultsWorkspace
            port={port}
            project={project}
            selection={result}
            section={section}
            auditRecordKey={auditRecordKey}
            onResultsAvailable={markResultsAvailable}
          />
        ) : activeDestination === "candidates" && isResearchCandidatesPort(port) ? (
          <CandidatesWorkspace port={port} projectId={project.id} />
        ) : (
          <DestinationPanel
            destination={activeDestination}
            project={project}
            state={states[activeDestination]}
            onNavigate={goTo}
          />
        )}
      </div>

      {manageOpen && (
        <ManageProjectDialog
          project={project}
          busy={busy}
          error={actionError}
          renameValue={renameValue}
          onRenameChange={setRenameValue}
          onRename={() => {
            if (renameValue.trim() && renameValue.trim() !== project.name) {
              void mutate({ name: renameValue.trim() }).then((ok) => {
                if (ok) setManageOpen(false);
              });
            }
          }}
          pendingState={pendingState}
          onPendingStateChange={setPendingState}
          onLifecycle={() => {
            if (pendingState && pendingState !== project.lifecycle_state) {
              void mutate({ lifecycle_state: pendingState }).then((ok) => {
                if (ok) setManageOpen(false);
              });
            }
          }}
          onClose={() => setManageOpen(false)}
        />
      )}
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
