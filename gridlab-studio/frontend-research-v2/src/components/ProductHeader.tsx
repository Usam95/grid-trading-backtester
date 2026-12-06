import { useCallback, useEffect, useRef, useState } from "react";

import {
  isResearchJobVisibilityPort,
  type ResearchDurableJobSummary,
  type ResearchDurableJobSummaryResponse,
  type ResearchProjectPort,
} from "../research/port";
import { benchmarkResultHref, projectHref, researchJobHref } from "../routing";
import { isDurableResearchJobActive } from "../research/jobLifecycle";

export type ConnectionState = "connecting" | "online" | "offline";

type SummaryLoadState = "idle" | "loading" | "ready" | "stale" | "error" | "unsupported";

const STATE_LABELS: Record<ResearchDurableJobSummary["state"], string> = {
  QUEUED: "Queued",
  RUNNING: "Running",
  RESUMABLE: "Resumable",
  CANCELLING: "Cancelling",
  FAILED: "Failed",
  COMPLETED: "Completed",
  CANCELLED: "Cancelled",
  INTERRUPTED: "Interrupted",
};

/**
 * Compact, persistent product header. It identifies the Research-only
 * authority context, backend connection state, and one project-scoped view of
 * the existing durable research jobs. It grants no online-trading, Paper,
 * Testnet, or runtime authority.
 */
export function ProductHeader({
  connection,
  port,
  projectId,
}: {
  connection: ConnectionState;
  port: ResearchProjectPort;
  projectId?: string;
}) {
  const status = CONNECTION_META[connection];
  const jobPort = isResearchJobVisibilityPort(port) ? port : undefined;
  const [summary, setSummary] = useState<ResearchDurableJobSummaryResponse>();
  const [loadState, setLoadState] = useState<SummaryLoadState>("idle");
  const summaryRef = useRef<ResearchDurableJobSummaryResponse | undefined>(undefined);
  const projectGeneration = useRef(0);
  const inFlightRequest = useRef<{ projectId: string; generation: number } | undefined>(undefined);
  const currentProjectId = useRef(projectId);
  currentProjectId.current = projectId;

  const refresh = useCallback(async () => {
    if (!projectId || !jobPort) return;
    const requestedProjectId = projectId;
    const generation = projectGeneration.current;
    if (
      inFlightRequest.current?.projectId === requestedProjectId &&
      inFlightRequest.current.generation === generation
    ) return;
    const request = { projectId: requestedProjectId, generation };
    inFlightRequest.current = request;
    try {
      const next = await jobPort.loadDurableJobSummary(requestedProjectId);
      if (
        generation !== projectGeneration.current ||
        currentProjectId.current !== requestedProjectId
      ) return;
      if (
        next.project_id !== requestedProjectId ||
        next.jobs?.some((job) => job.project_id !== requestedProjectId)
      ) {
        setLoadState((current) => current === "ready" || Boolean(summaryRef.current) ? "stale" : "error");
        return;
      }
      summaryRef.current = next;
      setSummary(next);
      setLoadState("ready");
    } catch {
      if (
        generation !== projectGeneration.current ||
        currentProjectId.current !== requestedProjectId
      ) return;
      setLoadState((current) => current === "ready" || Boolean(summaryRef.current) ? "stale" : "error");
    } finally {
      if (inFlightRequest.current === request) inFlightRequest.current = undefined;
    }
  }, [jobPort, projectId]);

  useEffect(() => {
    projectGeneration.current += 1;
    inFlightRequest.current = undefined;
    summaryRef.current = undefined;
    setSummary(undefined);
    if (!projectId) {
      setLoadState("idle");
      return undefined;
    }
    if (!jobPort) {
      setLoadState("unsupported");
      return undefined;
    }
    setLoadState("loading");
    void refresh();
    const timer = window.setInterval(() => { void refresh(); }, 3000);
    return () => {
      projectGeneration.current += 1;
      inFlightRequest.current = undefined;
      window.clearInterval(timer);
    };
  }, [jobPort, projectId, refresh]);

  const effectiveState: SummaryLoadState = (connection === "offline" || connection === "connecting") && summary
    ? "stale"
    : loadState;
  const jobs = summary?.jobs ?? [];
  const activeCount = jobs.filter(isDurableResearchJobActive).length;
  const summaryLabel = !projectId
    ? "Durable jobs · select a project"
    : effectiveState === "loading" && !summary
      ? "Durable jobs · loading…"
      : effectiveState === "unsupported"
        ? "Durable jobs · unavailable"
        : effectiveState === "error" && !summary
          ? "Durable jobs · unavailable"
          : effectiveState === "stale" && summary
            ? `Durable jobs · ${activeCount || summary.total} recorded · ${connection === "connecting" ? "reconnecting" : "stale"}`
            : jobs.length === 0
              ? "No durable research jobs"
              : activeCount > 0
                ? `Durable jobs · ${activeCount} active`
                : `Durable jobs · ${summary?.total ?? jobs.length} recorded`;

  return (
    <header className="app-header" aria-label="Research Studio">
      <div className="app-header__brand">
        <span className="app-header__mark" aria-hidden="true">◆</span>
        <div>
          <p className="app-header__title">GridLab Research Studio</p>
          <p className="app-header__context">Research authority · read-only evidence workspace</p>
        </div>
      </div>
      <div className="app-header__meta">
        <details className="header-jobs-disclosure">
          <summary className="header-jobs" aria-label={summaryLabel}>
            <span className="header-jobs__glyph" aria-hidden="true">◷</span>
            <span>{summaryLabel}</span>
          </summary>
          <div className="header-jobs__panel">
            {!projectId && <p className="muted">Open a project to inspect its durable research work.</p>}
            {projectId && effectiveState === "loading" && !summary && (
              <p className="muted" role="status">Loading backend durable-job visibility…</p>
            )}
            {projectId && effectiveState === "unsupported" && (
              <p className="muted">This connected client does not expose the V2 durable-job summary.</p>
            )}
            {projectId && effectiveState === "error" && !summary && (
              <div className="header-jobs__message">
                <p className="inline-error" role="alert">Durable job visibility is unavailable.</p>
                <button type="button" className="button button--ghost" onClick={() => void refresh()}>
                  Retry durable jobs
                </button>
              </div>
            )}
            {projectId && summary && (
              <>
                {effectiveState === "stale" && (
                  <p className="header-jobs__notice" role="status">
                    {connection === "connecting"
                      ? "Showing the last backend summary while reconnecting. It will refresh when the backend responds."
                      : "Showing the last backend summary. Reconnecting will refresh this project’s jobs."}
                  </p>
                )}
                {jobs.length === 0 ? (
                  <p className="muted">No durable benchmark or parameter-search jobs are recorded for this project.</p>
                ) : (
                  <ol className="header-job-list" aria-label="Project durable research jobs">
                    {jobs.map((job) => <DurableJobRow key={`${job.family}:${job.id}`} projectId={projectId} job={job} />)}
                  </ol>
                )}
                <div className="header-jobs__footer">
                  <span className="muted">{summary.total} backend record{summary.total === 1 ? "" : "s"}{summary.truncated ? " · older records remain in Results" : ""}</span>
                  <button type="button" className="button button--ghost" onClick={() => void refresh()}>
                    Refresh durable jobs
                  </button>
                </div>
              </>
            )}
          </div>
        </details>
        <span className={`conn conn--${connection}`} role="status" aria-live="polite">
          <span className="conn__dot" aria-hidden="true" />
          <span className="conn__label">{status.label}</span>
          <span className="visually-hidden">{status.description}</span>
        </span>
        <a className="app-header__operations" href="/studio/#/operations">
          Operations Studio
        </a>
      </div>
    </header>
  );
}

function DurableJobRow({ projectId, job }: { projectId: string; job: ResearchDurableJobSummary }) {
  const link = job.state === "COMPLETED" && job.family === "benchmark" && job.artifact_id
    ? benchmarkResultHref(projectId, job.id, job.artifact_id)
    : job.state === "COMPLETED" && job.family === "search"
      ? projectHref(projectId, "results")
      : researchJobHref(projectId, job.family, job.id);
  const linkLabel = job.state === "COMPLETED" && job.family === "benchmark" && job.artifact_id
    ? "Open benchmark result"
    : job.state === "COMPLETED" && job.family === "search"
      ? "Open Results"
      : isDurableResearchJobActive(job)
        ? "Reattach in Research"
        : "Review in Research";
  const familyLabel = job.family === "benchmark"
    ? `${job.benchmark_kind?.replaceAll("_", " ") ?? "Benchmark"} benchmark`
    : "Parameter-search job";
  return (
    <li className="header-job" data-job-id={job.id}>
      <div className="header-job__body">
        <div className="header-job__heading">
          <strong>{familyLabel}</strong>
          <span className={`header-job__state header-job__state--${job.state.toLowerCase()}`}>
            {STATE_LABELS[job.state]}
          </span>
        </div>
        <p className="header-job__meta tnum">Job {job.id} · {job.progress}% · {job.phase}</p>
        <p className="header-job__reason">{job.reason}</p>
      </div>
      <a className="button button--ghost header-job__link" href={link} aria-label={`${linkLabel} ${job.id}`}>
        {linkLabel}
      </a>
    </li>
  );
}

const CONNECTION_META: Record<ConnectionState, { label: string; description: string }> = {
  connecting: { label: "Connecting…", description: "Contacting the Shared Studio backend." },
  online: { label: "Backend connected", description: "The Shared Studio backend is reachable." },
  offline: {
    label: "Backend unavailable",
    description: "The Shared Studio backend is not reachable. Shown data may be stale.",
  },
};
