import { useCallback, useEffect, useRef, useState } from "react";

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
  isResearchResultsCataloguePort,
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
type ResultsAvailabilityStatus = "checking" | "available" | "empty" | "unknown";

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
  const [resultsAvailability, setResultsAvailability] = useState<{
    projectId: string;
    status: ResultsAvailabilityStatus;
  }>();
  const currentProject = useRef(project);
  currentProject.current = project;
  const currentProjectId = useRef(projectId);
  currentProjectId.current = projectId;
  const resumeStepGeneration = useRef(0);
  const resultsCataloguePort = isResearchResultsCataloguePort(port) ? port : undefined;

  const markResultsAvailable = useCallback((projectId: string) => {
    setResultsAvailability({ projectId, status: "available" });
  }, []);

  useEffect(() => {
    let current = true;
    setResultsAvailability({
      projectId,
      status: resultsCataloguePort ? "checking" : "unknown",
    });
    if (!resultsCataloguePort) return () => { current = false; };

    void resultsCataloguePort.loadResultsCatalogue(projectId)
      .then((catalogue) => {
        if (!current) return;
        if (catalogue.project_id !== projectId) {
          setResultsAvailability({ projectId, status: "unknown" });
          return;
        }
        setResultsAvailability({
          projectId,
          status: (catalogue.items ?? []).length > 0 ? "available" : "empty",
        });
      })
      .catch(() => {
        if (current) setResultsAvailability({ projectId, status: "unknown" });
      });
    return () => { current = false; };
  }, [projectId, resultsCataloguePort]);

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
      const projectId = project.id;
      navigate(projectHref(projectId, next));
      if (next === project.resume_step) return;

      const generation = ++resumeStepGeneration.current;
      setActionError(undefined);
      void port.updateProjectResumeStep(projectId, next)
        .then((updated) => {
          if (
            generation !== resumeStepGeneration.current ||
            currentProjectId.current !== projectId ||
            currentProject.current?.id !== projectId ||
            updated.id !== projectId
          ) return;
          setProject((current) => current?.id === projectId && updated.revision >= current.revision
            ? updated
            : current);
        })
        .catch((reason: unknown) => {
          if (
            generation !== resumeStepGeneration.current ||
            currentProjectId.current !== projectId ||
            currentProject.current?.id !== projectId
          ) return;
          const message = reason instanceof Error ? reason.message : "The backend rejected the resume update.";
          setActionError(`Could not save your last visited step. ${message}`);
        });
    },
    [port, project],
  );
  const [rangeRecoveryProject, setRangeRecoveryProject] = useState<string>();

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
      <div className="workspace" aria-busy="true">
        <p className="muted" role="status">Loading project…</p>
      </div>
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
  const availabilityStatus = resultsAvailability?.projectId === project.id
    ? resultsAvailability.status
    : "checking";
  const resultsState = availabilityStatus === "available"
    ? {
        ...baseStates.results,
        label: "Results available",
        detail: "Backend result records are available for this project.",
        tone: "done" as const,
        action: "Review results",
        prerequisite: undefined,
      }
    : availabilityStatus === "empty"
      ? {
          ...baseStates.results,
          label: "No experiments",
          detail: "The backend Results catalogue contains no result records for this project.",
          tone: "waiting" as const,
          available: false,
          action: "Go to Research",
          prerequisite: "research" as const,
        }
      : {
          ...baseStates.results,
          label: availabilityStatus === "checking" ? "Checking Results" : "Results status unavailable",
          detail: availabilityStatus === "checking"
            ? "Checking the backend Results catalogue for this project."
            : "The backend Results catalogue could not be checked; availability is unknown.",
          tone: "waiting" as const,
          available: false,
          action: "Open Results",
          prerequisite: undefined,
        };
  const states = { ...baseStates, results: resultsState };
  const activeDestination: WorkflowDestination = destination ?? project.resume_step;

  return (
    <div className="workspace" aria-labelledby="project-heading">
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
          <DataWorkspace
            port={port}
            project={project}
            onProjectChange={applyLoaded}
            onContinueToResearch={isResearchConfigurationPort(port) ? () => goTo("research") : undefined}
            onReturnToReview={rangeRecoveryProject === project.id ? () => goTo("research") : undefined}
          />
        ) : activeDestination === "research" && isResearchConfigurationPort(port) && project.references?.data ? (
          <ResearchWorkspace
            port={port}
            project={project}
            onProjectChange={applyLoaded}
            context={research}
            recoveringRange={rangeRecoveryProject === project.id}
            onEditRange={isResearchDataPort(port) ? () => {
              setRangeRecoveryProject(project.id);
              goTo("data");
            } : undefined}
          />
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
    </div>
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
    <div className="workspace" aria-labelledby="message-heading">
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
    </div>
  );
}
