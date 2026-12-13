import { useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from "react";

import {
  ProjectError,
  type ResearchConfigurationCatalogue,
  type ResearchProject,
  type ResearchProjectPort,
  type ResearchSearchDomain,
  type ResearchSearchJob,
  type ResearchSearchPort,
  type ResearchSearchPreview,
} from "../research/port";
import { isResearchSearchJobActive } from "../research/jobLifecycle";
import { projectHref } from "../routing";

type Mode = "selected_configuration" | "parameter_search";

type DomainDraft = {
  path: string;
  values: string;
  start: string;
  stop: string;
  step: string;
  resolution: string;
  scale: "linear" | "log";
};

const emptyDomain = (path = ""): DomainDraft => ({
  path,
  values: "",
  start: "",
  stop: "",
  step: "",
  resolution: "",
  scale: "linear",
});

function parseScalar(value: string): unknown {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  try {
    return JSON.parse(trimmed);
  } catch {
    return trimmed;
  }
}

function parseValues(value: string): unknown[] {
  if (!value.trim()) return [];
  try {
    const parsed = JSON.parse(value);
    return Array.isArray(parsed) ? parsed : [parsed];
  } catch {
    return value.split(",").map((item) => parseScalar(item)).filter((item) => item !== undefined);
  }
}

function updateDraft(
  setDomains: Dispatch<SetStateAction<DomainDraft[]>>,
  index: number,
  patch: Partial<DomainDraft>,
) {
  setDomains((current) => current.map((item, itemIndex) => itemIndex === index ? { ...item, ...patch } : item));
}

function formatError(reason: unknown): string {
  if (reason instanceof ProjectError) return reason.message;
  return reason instanceof Error ? reason.message : "The research request failed.";
}

export function ResearchExecution({
  port,
  project,
  onProjectChange,
  focusJobId,
  onEditRange,
}: {
  port: ResearchProjectPort & ResearchSearchPort;
  project: ResearchProject;
  onProjectChange: (project: ResearchProject) => void;
  focusJobId?: string;
  onEditRange?: () => void;
}) {
  const [mode, setMode] = useState<Mode>("selected_configuration");
  const [catalogue, setCatalogue] = useState<ResearchConfigurationCatalogue>();
  const [domains, setDomains] = useState<DomainDraft[]>([emptyDomain()]);
  const [budget, setBudget] = useState("32");
  const [preview, setPreview] = useState<ResearchSearchPreview>();
  const [manualReview, setManualReview] = useState(false);
  const [jobs, setJobs] = useState<ResearchSearchJob[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [jobsError, setJobsError] = useState<string>();
  const [statusMessage, setStatusMessage] = useState<string>();
  const [cancellingJobs, setCancellingJobs] = useState<Set<string>>(() => new Set());
  const jobsRef = useRef<ResearchSearchJob[]>([]);
  const cancellationInFlight = useRef<Set<string>>(new Set());
  jobsRef.current = jobs;

  useEffect(() => {
    const maybeCatalogue = port as ResearchProjectPort & {
      loadConfigurationCatalogue?: (projectId: string) => Promise<ResearchConfigurationCatalogue>;
    };
    if (!maybeCatalogue.loadConfigurationCatalogue) return;
    void maybeCatalogue.loadConfigurationCatalogue(project.id).then(setCatalogue).catch((reason) => setError(formatError(reason)));
  }, [port, project.id]);

  useEffect(() => {
    if (!focusJobId) return;
    const row = document.getElementById(`research-job-${focusJobId}`);
    if (row && typeof row.scrollIntoView === "function") row.scrollIntoView({ block: "nearest" });
  }, [focusJobId, jobs]);

  const refreshJobs = useCallback(async () => {
    try {
      const next = await port.listSearchJobs(project.id);
      jobsRef.current = next;
      setJobs(next);
      setJobsError(undefined);
    } catch (reason) {
      setJobsError(formatError(reason));
    }
  }, [port, project.id]);
  useEffect(() => {
    let disposed = false;
    const poll = async () => {
      try {
        const next = await port.listSearchJobs(project.id);
        if (disposed) return;
        jobsRef.current = next;
        setJobs(next);
        setJobsError(undefined);
      } catch (reason) {
        if (!disposed) setJobsError(formatError(reason));
      }
    };
    void poll();
    const interval = window.setInterval(() => {
      if (jobsRef.current.some((job) => isResearchSearchJobActive(job.status))) void poll();
    }, 2000);
    return () => {
      disposed = true;
      window.clearInterval(interval);
    };
  }, [port, project.id]);

  useEffect(() => {
    // A project revision change means the previous review no longer describes
    // the inputs that a new job would admit.
    setPreview(undefined);
  }, [project.id, project.revision]);

  const searchableFields = useMemo(
    () => catalogue?.fields.filter((field) => field.search_eligible) ?? [],
    [catalogue],
  );

  const requestFor = (): { execution_mode: Mode; domains: ResearchSearchDomain[]; trial_budget: number } => {
    const normalizedDomains: ResearchSearchDomain[] = mode === "selected_configuration" ? [] : domains.map((domain) => ({
      path: domain.path,
      values: parseValues(domain.values),
      start: parseScalar(domain.start),
      stop: parseScalar(domain.stop),
      step: parseScalar(domain.step),
      resolution: domain.resolution.trim() ? Number(domain.resolution) : undefined,
      scale: domain.scale,
    }));
    return {
      execution_mode: mode,
      domains: normalizedDomains,
      trial_budget: Math.max(1, Number(budget) || 1),
    };
  };

  const editDomain = (index: number, patch: Partial<DomainDraft>) => {
    setPreview(undefined);
    updateDraft(setDomains, index, patch);
  };

  const review = async (manual = false) => {
    setBusy(true);
    setError(undefined);
    try {
      const next = await port.previewSearch(project.id, {
        expected_revision: project.revision,
        ...requestFor(),
        ...(manual ? { allow_unqualified_backtest: true, trial_budget: 1 } : {}),
      });
      setManualReview(manual);
      setPreview(next);
    } catch (reason) {
      setPreview(undefined);
      setError(formatError(reason));
    } finally {
      setBusy(false);
    }
  };

  const start = async () => {
    setBusy(true);
    setError(undefined);
    setStatusMessage(undefined);
    try {
      if (!preview?.valid || !preview.family_identity) return;
      const request = {
        expected_revision: project.revision,
        reviewed_plan_identity: preview.family_identity,
        ...requestFor(),
        ...(manualReview ? { allow_unqualified_backtest: true, trial_budget: 1 } : {}),
      };
      let job: ResearchSearchJob;
      try {
        job = await port.startSearch(project.id, request);
      } catch (reason) {
        setError(`Could not start the research run: ${formatError(reason)}`);
        return;
      }
      setJobs((current) => {
        const next = [job, ...current.filter((item) => item.id !== job.id)];
        jobsRef.current = next;
        return next;
      });
      setStatusMessage(`Research run ${job.id} started and is listed below.`);
      try {
        const refreshed = await port.getProject(project.id);
        onProjectChange(refreshed);
      } catch (reason) {
        setError(
          `Research run ${job.id} started, but project refresh failed: ${formatError(reason)}`,
        );
      }
    } finally {
      setBusy(false);
    }
  };

  const cancel = async (job: ResearchSearchJob) => {
    if (job.status === "CANCELLING" || cancellationInFlight.current.has(job.id)) return;
    cancellationInFlight.current.add(job.id);
    setCancellingJobs((current) => new Set(current).add(job.id));
    setError(undefined);
    try {
      const updated = await port.cancelSearchJob(project.id, job.id);
      setJobs((current) => {
        const next = current.map((item) => item.id === updated.id ? updated : item);
        jobsRef.current = next;
        return next;
      });
    } catch (reason) {
      setError(formatError(reason));
    } finally {
      cancellationInFlight.current.delete(job.id);
      setCancellingJobs((current) => {
        const next = new Set(current);
        next.delete(job.id);
        return next;
      });
    }
  };

  return (
    <section className="card research-execution" aria-labelledby="research-execution-heading">
      <div className="section-heading">
        <div>
          <p className="eyebrow">Execution · backend-owned</p>
          <h3 id="research-execution-heading">Choose how to run this configuration</h3>
          <p>Review the immutable plan first. Both paths use the same durable research job and preserve every trial.</p>
        </div>
        <button type="button" className="button button--ghost" onClick={refreshJobs}>Refresh jobs</button>
      </div>

      <div className="execution-modes" role="radiogroup" aria-label="Execution mode">
        <label className={`execution-mode${mode === "selected_configuration" ? " is-selected" : ""}`}>
          <input type="radio" name="execution-mode" checked={mode === "selected_configuration"} onChange={() => { setMode("selected_configuration"); setPreview(undefined); }} />
          <span><strong>Run selected configuration</strong><small>One trial using the saved identity exactly.</small></span>
        </label>
        <label className={`execution-mode${mode === "parameter_search" ? " is-selected" : ""}`}>
          <input type="radio" name="execution-mode" checked={mode === "parameter_search"} onChange={() => { setMode("parameter_search"); setPreview(undefined); }} />
          <span><strong>Run parameter search</strong><small>Discover broadly, refine distinct development neighborhoods, then freeze full-evidence finalists.</small></span>
        </label>
      </div>

      {mode === "parameter_search" && (
        <div className="search-domain-editor">
          <div className="section-heading section-heading--compact">
            <div><h4>Search parameters</h4><p>Fixed, safety, accounting, venue, and data assumptions stay backend-bound.</p></div>
            <button type="button" className="button button--ghost" onClick={() => { setPreview(undefined); setDomains((current) => [...current, emptyDomain(searchableFields[0]?.path)]); }}>Add parameter</button>
          </div>
          {domains.map((domain, index) => {
            const field = searchableFields.find((item) => item.path === domain.path);
            const enumField = Boolean(field?.allowed_values?.length);
            const discreteField = field?.value_type === "boolean" || field?.value_type === "enum" || field?.value_type === "action_set";
            const supportsValues = field?.supported_resolutions?.includes("values") ?? true;
            const supportsStep = field?.supported_resolutions?.includes("step") ?? !discreteField;
            const supportsCount = field?.supported_resolutions?.includes("count") ?? !discreteField;
            const supportedScales = field?.supported_scales ?? ["linear"];
            return <div className="search-domain-row" key={`${index}-${domain.path}`}>
              <div className="search-domain-row__header">
                <select aria-label={`Search parameter ${index + 1}`} value={domain.path} onChange={(event) => {
                  const nextField = searchableFields.find((item) => item.path === event.target.value);
                  editDomain(index, {
                    path: event.target.value,
                    values: "",
                    start: "",
                    stop: "",
                    step: "",
                    resolution: "",
                    scale: (nextField?.supported_scales?.[0] ?? "linear") as DomainDraft["scale"],
                  });
                }}>
                <option value="">Choose a searchable field</option>
                {searchableFields.map((field) => <option key={field.path} value={field.path}>{field.path}</option>)}
                </select>
                <button type="button" className="button button--ghost" onClick={() => { setPreview(undefined); setDomains((current) => current.filter((_, itemIndex) => itemIndex !== index)); }} disabled={domains.length === 1}>Remove</button>
              </div>
              {field && <p className="search-domain-meta"><strong>{field.name}</strong> · {field.unit} · {field.legal_range}{enumField ? ` · allowed: ${field.allowed_values?.join(", ")}` : ""} · backend mapping: {field.supported_mappings?.join(", ") || "identity"}</p>}
              <div className="search-domain-fields">
                {supportsValues && <label>{enumField ? "Discrete values" : "Discrete values (optional)"}<input aria-label={`Values for search parameter ${index + 1}`} value={domain.values} placeholder='JSON or comma separated, e.g. [8, 12, 16]' onChange={(event) => editDomain(index, { values: event.target.value })} /></label>}
                {!discreteField && <>
                  <label>Start<input aria-label={`Start for search parameter ${index + 1}`} value={domain.start} placeholder="numeric start" onChange={(event) => editDomain(index, { start: event.target.value })} /></label>
                  <label>Stop<input aria-label={`Stop for search parameter ${index + 1}`} value={domain.stop} placeholder="numeric stop" onChange={(event) => editDomain(index, { stop: event.target.value })} /></label>
                  {supportsStep && <label>Step<input aria-label={`Step for search parameter ${index + 1}`} value={domain.step} placeholder="optional step" onChange={(event) => editDomain(index, { step: event.target.value })} /></label>}
                  {supportsCount && <label>Resolution<input type="number" min="2" max="256" aria-label={`Resolution for search parameter ${index + 1}`} value={domain.resolution} placeholder="optional count" onChange={(event) => editDomain(index, { resolution: event.target.value })} /></label>}
                  {supportedScales.length > 1 && <label>Scale<select aria-label={`Scale for search parameter ${index + 1}`} value={domain.scale} onChange={(event) => editDomain(index, { scale: event.target.value as DomainDraft["scale"] })}>{supportedScales.map((scale) => <option key={scale} value={scale}>{scale === "linear" ? "Linear" : "Log"}</option>)}</select></label>}
                </>}
              </div>
            </div>;
          })}
          <div className="execution-inputs">
            <label>Trial budget<input type="number" min="1" max="512" value={budget} onChange={(event) => { setPreview(undefined); setBudget(event.target.value); }} /></label>
          </div>
        </div>
      )}

      {error && <div className="inline-error" role="alert">{error}</div>}
      {jobsError && <div className="inline-error" role="alert">Could not refresh research runs: {jobsError}</div>}
      {statusMessage && <p className="benchmark-message" role="status">{statusMessage}</p>}
      <div className="execution-actions">
        <button type="button" className="button button--primary" onClick={() => void review()} disabled={busy}>{busy ? "Reviewing…" : "Review execution plan"}</button>
        {preview?.valid && <button type="button" className="button button--primary" onClick={() => void start()} disabled={busy}>{manualReview ? "Start backtest without qualification" : "Start research run"}</button>}
      </div>

      {preview && <PlanReview preview={preview} onEditRange={onEditRange}
        onReviewWithoutQualification={busy ? undefined : () => void review(true)} />}
      {jobs.some((job) => job.status === "COMPLETED" && job.completed_trials > 0) && (
        <div className="workflow-next">
          <p>At least one trial finished. Open Results to inspect its performance and evidence.</p>
          <a className="button button--primary" href={projectHref(project.id, "results")}>Continue to Results</a>
        </div>
      )}
      <JobList
        jobs={jobs}
        cancellingJobs={cancellingJobs}
        onCancel={(job) => void cancel(job)}
      />
    </section>
  );
}

type CapacityIssue =
  | { code: "range_too_long"; actual_bars: number; limit_bars: number }
  | { code: "outside_development_range"; start: string; end_exclusive: string }
  | { code: "capacity_unqualified" };

function PlanReview({ preview, onEditRange, onReviewWithoutQualification }: { preview: ResearchSearchPreview; onEditRange?: () => void; onReviewWithoutQualification?: () => void }) {
  const boundary = preview.validation_plan?.capacity_boundary as
    | { issues?: CapacityIssue[]; qualification_scope?: string }
    | undefined;
  const issues = boundary?.issues ?? [];
  const additionalBlockers = preview.validation_plan?.additional_blockers as string[] | undefined;
  const range = preview.validation_plan?.selected_range as
    | { symbol: string; start: string; end_exclusive: string }
    | undefined;
  const rejectionReasons = Object.entries(preview.rejected_trial_reasons ?? {});
  const rejectedLabel = `${preview.rejected_trials} ${preview.rejected_trials === 1 ? "trial" : "trials"} rejected before replay`;
  const capacity = preview.capacity_calibration;
  const capacityLabel = capacity
    ? `${capacity.status.replaceAll("_", " ")} · ${capacity.eta_confidence.replaceAll("_", " ")} ETA confidence`
    : "Not qualified on this workstation";
  const finalistReachable = preview.finalist_stage_reachable === true;
  return (
    <section className={`execution-plan${preview.valid ? " is-valid" : " is-invalid"}`} aria-labelledby="run-plan-heading">
      <div className="section-heading section-heading--compact">
        <div>
          <h4 id="run-plan-heading" tabIndex={preview.valid ? undefined : -1} ref={preview.valid ? undefined : focusBlockedPlan}>{preview.valid ? "Plan ready" : "Run blocked"}</h4>
          <p role="status">{preview.valid ? "All inputs are backend-validated before execution." : "No run started."}</p>
        </div>
        <span className="badge">{preview.execution_mode === "selected_configuration" ? "1 saved configuration" : `${preview.evaluated_trial_budget} trials`}</span>
      </div>
      {range && <p><strong>{range.symbol}</strong> · {range.start.slice(0, 16).replace("T", " ")} to {range.end_exclusive.slice(0, 16).replace("T", " ")} UTC (end excluded)</p>}
      {boundary?.qualification_scope === "manual_single_backtest" && (
        <p className="bound-note">Manual backtest · One worker, zero retries. Runtime and resource use have not been qualified for this workload.</p>
      )}
      {!preview.valid && issues.length > 0 && (
        <ul className="execution-blockers">
          {issues.map((issue) => (
            <li key={issue.code}>
              {issue.code === "range_too_long" ? (
                <>
                  <h5>Choose a shorter data range</h5>
                  <p>This range contains {issue.actual_bars.toLocaleString()} one-minute bars. This mode supports up to {issue.limit_bars.toLocaleString()}.</p>
                  <p className="muted">That cap comes from the longest measured single backtest. The Data editor can suggest verified development ranges within it.</p>
                  {onEditRange && <button className="button button--primary" type="button" onClick={onEditRange}>Edit data range</button>}
                </>
              ) : issue.code === "outside_development_range" ? (
                <>
                  <h5>Choose dates within the development period</h5>
                  <p>This workload needs a verified range within {issue.start.slice(0, 10)} to {issue.end_exclusive.slice(0, 10)} UTC (end excluded).</p>
                  {onEditRange && <button className="button button--primary" type="button" onClick={onEditRange}>Use suggested development ranges</button>}
                </>
              ) : (
                <>
                  <h5>This workstation needs a capacity check</h5>
                  <p>The current build has no matching qualification for this workload. Shortening the range alone cannot qualify it.</p>
                  <details><summary>What does the capacity check require?</summary><p>A separately approved measurement must match the development data, configuration, build, and workstation before Studio can admit this run.</p></details>
                  {preview.execution_mode === "selected_configuration" && issues.length === 1 && !additionalBlockers?.length && onReviewWithoutQualification && (
                    <button className="button button--ghost" type="button" onClick={onReviewWithoutQualification}>Review without capacity qualification</button>
                  )}
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {!preview.valid && issues.length === 0 && <ul>{preview.errors?.map((error) => <li key={error}>{error}</li>)}</ul>}
      {!preview.valid && issues.length > 0 && additionalBlockers?.length ? (
        <ul>{additionalBlockers.map((error) => <li key={error}>{error}</li>)}</ul>
      ) : null}
      <div className="execution-plan__reachability">
        <strong>{finalistReachable ? "Finalist replay is structurally reachable" : "Exploratory only"}</strong>
        <p>{finalistReachable
          ? "Development outcomes still need to pass hard gates and the complete-neighborhood plateau checks; this preview does not predict those results."
          : (preview.finalist_stage_reachability_reasons ?? []).join(" ") || "This plan does not include a complete route to finalist replay."}</p>
      </div>
      {preview.rejected_trials > 0 && <div className="execution-plan__rejections" role="status">
        <strong>{rejectedLabel}</strong>
        {rejectionReasons.length > 0 && <ul>{rejectionReasons.map(([reason, count]) => <li key={reason}>{count}× {reason}</li>)}</ul>}
        <p className="muted">Rejected points remain in the deterministic family and do not consume replay work.</p>
      </div>}
      <details>
      <summary>Reproducibility details</summary>
      {!preview.valid && issues.length > 0 && <ul>{preview.errors?.map((error) => <li key={error}>{error}</li>)}</ul>}
      <dl className="execution-facts">
        <div><dt>Execution mode</dt><dd>{preview.execution_mode === "selected_configuration" ? "Run selected configuration" : "Run parameter search"}</dd></div>
        <div><dt>Dataset / range</dt><dd className="tnum">{preview.dataset_identity.slice(0, 18)}… / {preview.range_identity.slice(0, 18)}…</dd></div>
        <div><dt>Configuration</dt><dd className="tnum">{preview.configuration_identity}</dd></div>
        <div><dt>Benchmark selection</dt><dd className="tnum">{preview.benchmark_identity ?? "None bound"}</dd></div>
        <div><dt>Search family</dt><dd className="tnum">{preview.family_identity ?? "Not assigned"}</dd></div>
        <div><dt>Broad trials / budget / policy</dt><dd>{preview.generated_trial_count} / {preview.evaluated_trial_budget} / {preview.deterministic_policy}</dd></div>
        <div><dt>Staged boundaries</dt><dd>{preview.execution_mode === "parameter_search" ? "Static admission → broad discovery → distinct refinement → finalist replay" : "Single canonical replay"}</dd></div>
        <div><dt>Holdout / future data</dt><dd>{preview.holdout_exposed ? "Exposed — blocked" : "Sealed; never opened for planning or ranking"}</dd></div>
        <div><dt>Estimated work</dt><dd>{preview.estimated_work}{preview.estimated_runtime_seconds ? ` · ~${preview.estimated_runtime_seconds}s baseline` : ""}</dd></div>
        <div><dt>Workstation capacity / ETA</dt><dd>{capacityLabel}{capacity?.estimated_runtime_seconds != null ? ` · ~${formatDuration(capacity.estimated_runtime_seconds)}` : ""}</dd></div>
        <div><dt>Storage estimate</dt><dd>{preview.storage_estimate_bytes == null ? "—" : `${preview.storage_estimate_bytes.toLocaleString()} bytes`}</dd></div>
        <div><dt>Allocation / accounting</dt><dd>{formatReviewFact(preview.effective ?? {}, ["initial_cash", "sizing"])}</dd></div>
        <div><dt>Costs</dt><dd>{formatReviewFact(preview.effective ?? {}, ["fees", "slippage"])}</dd></div>
        <div><dt>Execution / venue</dt><dd>{formatReviewFact(preview.effective ?? {}, ["fill", "bootstrap", "exchange_rules"])}</dd></div>
        <div><dt>Validation</dt><dd>{String(preview.validation_plan?.fold_design ?? "Backend plan")}</dd></div>
        <div><dt>Risk limits / constraints</dt><dd>{formatNestedFact(preview.effective ?? {}, ["constraints"])}</dd></div>
        <div><dt>Safety gates</dt><dd>{formatNestedFact(preview.effective ?? {}, ["grid", "regime", "gates"])}</dd></div>
        <div><dt>State action policy</dt><dd>{formatNestedFact(preview.effective ?? {}, ["grid", "regime", "action_policy"])}</dd></div>
        <div><dt>Engine / build</dt><dd className="tnum">{preview.engine_identity} / {preview.build_identity}</dd></div>
      </dl>
      {capacity && <details><summary>Capacity qualification</summary><p className="muted">Limits are measured on the declared workstation and do not transfer to another host.</p>{capacity.warnings?.length ? <ul>{capacity.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul> : null}</details>}
      <details><summary>Fixed assumptions and normalized domains</summary><pre>{JSON.stringify({ fixed: preview.fixed_parameters, search: preview.search_parameters, domains: preview.normalized_domains, warnings: preview.warnings }, null, 2)}</pre></details>
      </details>
    </section>
  );
}

function focusBlockedPlan(heading: HTMLHeadingElement | null) {
  heading?.focus();
}

function formatReviewFact(effective: Record<string, unknown>, keys: string[]): string {
  const facts = Object.fromEntries(keys.filter((key) => effective[key] !== undefined).map((key) => [key, effective[key]]));
  return Object.keys(facts).length ? JSON.stringify(facts) : "Backend defaults";
}

function formatNestedFact(effective: Record<string, unknown>, path: string[]): string {
  let current: unknown = effective;
  for (const key of path) {
    if (!current || typeof current !== "object") return "Not declared";
    current = (current as Record<string, unknown>)[key];
  }
  return current === undefined ? "Backend defaults" : JSON.stringify(current);
}

function formatDuration(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const remainder = total % 60;
  if (hours) return `${hours}h ${minutes}m`;
  if (minutes) return `${minutes}m ${remainder}s`;
  return `${remainder}s`;
}

function phaseLabel(phase: string): string {
  switch (phase) {
    case "ADMITTING": return "Checking immutable inputs";
    case "REPLAYING":
    case "EXECUTING": return "Replaying admitted bars";
    case "SEALED": return "Sealed";
    case "CANCELLING": return "Finishing cancellation";
    case "CANCELLED": return "Cancelled";
    case "LOCAL_REFINEMENT": return "Refining distinct neighborhoods";
    case "FINALIST_REPLAY": return "Freezing finalist evidence";
    default: return phase || "Preparing";
  }
}

type JobActivityState = "QUEUED" | "ACTIVE" | "SLOW" | "STALE" | "RESUMABLE" | "TERMINAL";

function jobActivityState(job: ResearchSearchJob): JobActivityState {
  if (job.activity_state) return job.activity_state;
  if (job.status === "RUNNING" || job.status === "CANCELLING") return "ACTIVE";
  if (job.status === "RESUMABLE") return "RESUMABLE";
  if (job.status === "COMPLETED" || job.status === "CANCELLED" || job.status === "FAILED") return "TERMINAL";
  return "QUEUED";
}

function activityLabel(job: ResearchSearchJob): string {
  const state = jobActivityState(job);
  switch (state) {
    case "ACTIVE": return "Worker active";
    case "SLOW": return "Worker active · replay is slow";
    case "STALE": return "No recent worker heartbeat";
    case "RESUMABLE": return "Worker stopped; safe to resume";
    case "TERMINAL": return "Run finished";
    default: return job.status === "QUEUED" ? "Queued" : "Waiting for worker";
  }
}

function activityMessage(job: ResearchSearchJob): string | undefined {
  const state = jobActivityState(job);
  if (state === "STALE") {
    return "No worker heartbeat recently; this run may be resumable.";
  }
  if (state === "SLOW") {
    return "The worker is still sending heartbeats; this replay is expected to take several minutes.";
  }
  if (state === "RESUMABLE" || job.status === "RESUMABLE") {
    return "The worker stopped before sealing the family. Refresh or start it again to resume.";
  }
  return undefined;
}

function formatActivityTime(value: string | null | undefined): string | undefined {
  if (!value) return undefined;
  const parsed = new Date(value);
  return Number.isNaN(parsed.valueOf()) ? undefined : parsed.toLocaleString();
}

function workUnitLabel(unit: string | null | undefined): string {
  if (unit === "one_minute_bars") return "one-minute bars";
  return unit || "work units";
}

function JobList({
  jobs,
  cancellingJobs,
  onCancel,
}: {
  jobs: ResearchSearchJob[];
  cancellingJobs: ReadonlySet<string>;
  onCancel: (job: ResearchSearchJob) => void;
}) {
  if (!jobs.length) return <p className="muted">No research runs started for this project yet.</p>;
  return (
    <div className="execution-jobs">
      <div className="section-heading section-heading--compact">
        <h4>Research runs</h4>
        <span className="muted">Jobs remain reattachable after refresh.</span>
      </div>
      {jobs.map((job) => {
        const plannedTrials = job.planned_trials || job.preview.generated_trial_count;
        const active = isResearchSearchJobActive(job.status);
        const cancelling = job.status === "CANCELLING" || cancellingJobs.has(job.id);
        const activityState = jobActivityState(job);
        const stale = activityState === "STALE";
        const executedTrials = job.executed_trials ?? job.completed_trials;
        const reusedTrials = job.reused_trials ?? 0;
        const lastActivity = formatActivityTime(job.last_activity_at ?? job.updated_at);
        const hasWork = job.work_total > 0;
        const stage = job.stage ?? "STATIC_ADMISSION";
        const finalistOrdinals = job.finalist_ordinals ?? [];
        const finalistRationale = job.finalist_rationale ?? [];
        const durationLabel = job.status === "COMPLETED"
          ? "Completed in"
          : active && job.status !== "QUEUED"
            ? "Running for"
            : "Elapsed";
        const eta = !stale && job.estimated_remaining_seconds != null
          ? `ETA ~${formatDuration(job.estimated_remaining_seconds)}`
          : stale
            ? "ETA unavailable until the worker resumes"
            : "ETA estimating";
        return (
          <article id={`research-job-${job.id}`} className={`execution-job${stale ? " is-stale" : ""}`} key={job.id}>
            <div className="execution-job__body">
              <div className="execution-job__heading">
                <strong>{job.request.execution_mode === "selected_configuration" ? "Selected configuration" : "Parameter search"}</strong>
                <span className="badge">{activityLabel(job)}</span>
              </div>
              <div className="execution-job__status muted tnum">
                {job.status} · {job.progress}% · {job.attempted_trials}/{plannedTrials} attempted · {job.completed_trials} completed ({executedTrials} executed · {reusedTrials} reused) · {job.failed_trials} failed · {job.invalid_trials} invalid · {job.duplicate_trials} duplicate · {job.rejected_trials ?? 0} rejected before replay
              </div>
              <div className="execution-job__progress" role="progressbar" aria-label={`Research progress ${job.progress}%`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={job.progress}>
                <span style={{ width: `${Math.max(0, Math.min(100, job.progress))}%` }} />
              </div>
              <dl className="execution-job__facts tnum">
                <div><dt>Phase</dt><dd>{phaseLabel(job.phase)}</dd></div>
                <div><dt>{durationLabel}</dt><dd>{formatDuration(job.elapsed_seconds)}</dd></div>
                <div><dt>Replay work</dt><dd>{hasWork ? `${job.work_completed.toLocaleString()} / ${job.work_total.toLocaleString()} ${workUnitLabel(job.work_unit)}` : "Estimating admitted work"}</dd></div>
                <div><dt>Runtime</dt><dd>{active ? eta : job.status === "COMPLETED" ? "Complete" : "Not available"}</dd></div>
                <div><dt>Stage budget</dt><dd>{stage.replaceAll("_", " ")} · {job.stage_consumed ?? 0} consumed / {job.stage_remaining ?? 0} remaining</dd></div>
                <div><dt>ETA confidence</dt><dd>{(job.eta_confidence ?? "not_available").replaceAll("_", " ")}{finalistOrdinals.length ? ` · ${finalistOrdinals.length} finalist${finalistOrdinals.length === 1 ? "" : "s"} frozen` : ""}</dd></div>
              </dl>
              {lastActivity && <p className="execution-job__heartbeat muted">Last activity: {lastActivity}</p>}
              {activityMessage(job) && <p className="execution-job__notice" role="status">{activityMessage(job)}</p>}
              {job.error && <p className="inline-error">{job.error}</p>}
              {finalistRationale.length > 0 && <details><summary>Finalist rationale</summary><ul>{finalistRationale.map((reason) => <li key={reason}>{reason}</li>)}</ul></details>}
            </div>
            {active && <button type="button" className="button button--ghost" onClick={() => onCancel(job)} disabled={cancelling}>{cancelling ? "Cancelling…" : "Cancel"}</button>}
          </article>
        );
      })}
    </div>
  );
}
