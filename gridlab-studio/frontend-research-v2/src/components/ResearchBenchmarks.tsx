import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import type {
  ResearchBenchmarkArtifact,
  ResearchBenchmarkDefinition,
  ResearchBenchmarkJob,
  ResearchBenchmarkKind,
  ResearchBenchmarkPort,
  ResearchBenchmarkCatalogue,
  ResearchProject,
} from "../research/port";
import { ProjectError } from "../research/port";
import { isResearchBenchmarkJobActive } from "../research/jobLifecycle";

const KIND_ORDER: ResearchBenchmarkKind[] = ["buy_and_hold", "fixed_grid", "legacy_price_drift"];

type ResearchBenchmarksProps = {
  port: ResearchBenchmarkPort;
  project: ResearchProject;
  onProjectChange: (project: ResearchProject) => void;
  onContinue: () => void;
  focusJobId?: string;
};

export function ResearchBenchmarks(props: ResearchBenchmarksProps) {
  const activeProjectId = useRef(props.project.id);
  activeProjectId.current = props.project.id;
  const isProjectCurrent = useCallback(
    (projectId: string) => activeProjectId.current === projectId,
    [],
  );
  return (
    <ResearchBenchmarksWorkspace
      key={props.project.id}
      {...props}
      isProjectCurrent={isProjectCurrent}
    />
  );
}

function ResearchBenchmarksWorkspace({
  port,
  project,
  onProjectChange,
  onContinue,
  focusJobId,
  isProjectCurrent,
}: ResearchBenchmarksProps & { isProjectCurrent: (projectId: string) => boolean }) {
  const [catalogue, setCatalogue] = useState<ResearchBenchmarkCatalogue>();
  const [selectedKinds, setSelectedKinds] = useState<ResearchBenchmarkKind[]>([]);
  const [jobs, setJobs] = useState<ResearchBenchmarkJob[]>([]);
  const [comparison, setComparison] = useState<Record<string, unknown>>();
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string>();
  const [message, setMessage] = useState<string>();

  const projectJobs = useMemo(
    () => jobs.filter((job) => job.request.project_id === project.id),
    [jobs, project.id],
  );
  const activeJobs = projectJobs.filter((job) => isResearchBenchmarkJobActive(job.status));

  const load = useCallback(async () => {
    const requestedProjectId = project.id;
    setLoading(true);
    setError(undefined);
    try {
      const [nextCatalogue, nextJobs, nextComparison] = await Promise.all([
        port.loadBenchmarkCatalogue(requestedProjectId),
        port.listBenchmarkJobs(requestedProjectId),
        port.compareBenchmarks(requestedProjectId),
      ]);
      if (!isProjectCurrent(requestedProjectId)) return;
      if (
        nextCatalogue.project.id !== requestedProjectId ||
        nextJobs.some((job) => job.request.project_id !== requestedProjectId)
      ) {
        setError("The backend returned benchmark data for a different project. Refresh before continuing.");
        return;
      }
      setCatalogue(nextCatalogue);
      setJobs(nextJobs);
      setComparison(nextComparison);
      const selectedIds = new Set(nextCatalogue.selection?.artifact_ids ?? []);
      const selected = KIND_ORDER.filter((kind) =>
        (nextCatalogue.artifacts ?? []).some((artifact) =>
          selectedIds.has(artifact.artifact_id) || selectedIds.has(artifact.identity.cache_key),
        ) || nextJobs.some((job) => job.request.project_id === project.id && selectedIds.has(job.identity.cache_key) && job.identity.kind === kind),
      );
      setSelectedKinds(selected);
      if (focusJobId && nextJobs.some((job) => job.id === focusJobId)) {
        setMessage(`Reopened durable benchmark job ${focusJobId} from the persistent header.`);
      }
    } catch (reason) {
      if (isProjectCurrent(requestedProjectId)) {
        setError(reason instanceof Error ? reason.message : "Could not load backend benchmark definitions.");
      }
    } finally {
      if (isProjectCurrent(requestedProjectId)) setLoading(false);
    }
  }, [focusJobId, isProjectCurrent, port, project.id]);

  useEffect(() => { void load(); }, [load]);

  const refreshJobs = useCallback(async () => {
    const requestedProjectId = project.id;
    setRefreshing(true);
    try {
      const nextJobs = await port.listBenchmarkJobs(requestedProjectId);
      if (!isProjectCurrent(requestedProjectId)) return;
      if (nextJobs.some((job) => job.request.project_id !== requestedProjectId)) {
        setError("The backend returned benchmark jobs for a different project. Refresh before continuing.");
        return;
      }
      setJobs(nextJobs);
      setError(undefined);
    } catch (reason) {
      if (isProjectCurrent(requestedProjectId)) {
        setError(reason instanceof Error ? reason.message : "Could not refresh benchmark jobs.");
      }
    } finally {
      if (isProjectCurrent(requestedProjectId)) setRefreshing(false);
    }
  }, [isProjectCurrent, port, project.id]);

  useEffect(() => {
    if (activeJobs.length === 0) return undefined;
    const timer = window.setInterval(() => { void refreshJobs(); }, 2000);
    return () => window.clearInterval(timer);
  }, [activeJobs.length, refreshJobs]);

  useEffect(() => {
    if (!focusJobId || loading) return;
    const row = document.getElementById(`benchmark-job-${focusJobId}`);
    if (row && typeof row.scrollIntoView === "function") row.scrollIntoView({ block: "nearest" });
  }, [focusJobId, jobs, loading]);

  const toggleKind = (kind: ResearchBenchmarkKind) => {
    setSelectedKinds((current) => current.includes(kind)
      ? current.filter((item) => item !== kind)
      : [...current, kind]);
    setMessage(undefined);
  };

  const bind = async () => {
    if (selectedKinds.length === 0) return;
    const requestedProjectId = project.id;
    setBusy(true);
    setError(undefined);
    setMessage(undefined);
    try {
      // This is intentionally the complete browser payload. The backend
      // resolves data, configuration, allocation, costs and all identities.
      const response = await port.bindBenchmarks(requestedProjectId, {
        expected_revision: project.revision,
        benchmarks: KIND_ORDER
          .filter((kind) => selectedKinds.includes(kind))
          .map((kind) => ({ kind, parameters: {} })),
      });
      if (!isProjectCurrent(requestedProjectId)) return;
      if (
        response.project.id !== requestedProjectId ||
        (response.jobs ?? []).some((job) => job.request.project_id !== requestedProjectId)
      ) {
        setError("The backend returned benchmark data for a different project. Refresh before continuing.");
        return;
      }
      onProjectChange(response.project);
      setJobs((current) => mergeJobs(current, response.jobs ?? []));
      setCatalogue((current) => current ? {
        ...current,
        project: response.project,
        selection: response.selection,
        artifacts: response.artifacts ?? current.artifacts,
      } : current);
      setComparison(undefined);
      setMessage("Benchmark choices saved. Missing artifacts continue through the durable backend jobs below.");
    } catch (reason) {
      if (!isProjectCurrent(requestedProjectId)) return;
      setError(
        reason instanceof ProjectError && reason.kind === "stale"
          ? `${reason.message}. Refresh the project and reapply the benchmark choices.`
          : reason instanceof Error ? reason.message : "The backend rejected these benchmark choices.",
      );
      if (reason instanceof ProjectError && reason.kind === "stale") void load();
    } finally {
      if (isProjectCurrent(requestedProjectId)) setBusy(false);
    }
  };

  const reattach = async (jobId: string) => {
    const requestedProjectId = project.id;
    try {
      const job = await port.getBenchmarkJob(jobId, requestedProjectId);
      if (!isProjectCurrent(requestedProjectId)) return;
      if (job.request.project_id !== requestedProjectId) {
        setError("The backend returned a benchmark job for a different project.");
        return;
      }
      setJobs((current) => mergeJobs(current, [job]));
      setMessage(`Reattached to durable benchmark job ${job.id}.`);
    } catch (reason) {
      if (isProjectCurrent(requestedProjectId)) {
        setError(reason instanceof Error ? reason.message : "Could not reattach to this benchmark job.");
      }
    }
  };

  const cancel = async (jobId: string) => {
    const requestedProjectId = project.id;
    try {
      const job = await port.cancelBenchmarkJob(jobId, requestedProjectId);
      if (!isProjectCurrent(requestedProjectId)) return;
      if (job.request.project_id !== requestedProjectId) {
        setError("The backend returned a benchmark job for a different project.");
        return;
      }
      setJobs((current) => mergeJobs(current, [job]));
      setMessage(`Cancellation requested for benchmark job ${job.id}.`);
    } catch (reason) {
      if (isProjectCurrent(requestedProjectId)) {
        setError(reason instanceof Error ? reason.message : "Could not cancel this benchmark job.");
      }
    }
  };

  if (loading) {
    return <section className="card research-benchmarks" aria-busy="true"><p className="muted" role="status">Loading backend benchmark definitions…</p></section>;
  }
  if (!catalogue) {
    return (
      <section className="card research-benchmarks">
        <h3>Benchmarks</h3>
        <p className="inline-error" role="alert">{error ?? "Benchmark definitions are unavailable."}</p>
        <button type="button" className="button button--primary" onClick={() => void load()}>Refresh benchmarks</button>
      </section>
    );
  }

  const definitions = [...catalogue.definitions].sort((a, b) => KIND_ORDER.indexOf(a.kind) - KIND_ORDER.indexOf(b.kind));
  const selectedArtifactIds = new Set(catalogue.selection?.artifact_ids ?? []);

  return (
    <section className="research-benchmarks" aria-labelledby="research-benchmarks-heading">
      <div className="research-benchmarks__head">
        <div>
          <p className="eyebrow">Benchmarks · backend catalogue</p>
          <h3 id="research-benchmarks-heading">Choose comparison evidence</h3>
          <p className="research-benchmarks__lede">
            Benchmarks use the same declared data, range, allocation and cost assumptions as the primary strategy when the backend can prove comparability. They never replace or edit your regime-aware configuration.
          </p>
        </div>
        <button type="button" className="button button--ghost" onClick={() => void load()} disabled={refreshing || busy}>
          {refreshing ? "Refreshing…" : "Refresh benchmarks"}
        </button>
      </div>

      {error && <p className="inline-error" role="alert">{error}</p>}
      {message && <p className="benchmark-message" role="status">{message}</p>}

      <fieldset className="benchmark-choices" aria-describedby="benchmark-choice-note">
        <legend>Available benchmark choices</legend>
        <p id="benchmark-choice-note" className="muted">Select one or more diagnostics. The backend stores an immutable selection for this project revision.</p>
        <div className="benchmark-definition-grid">
          {definitions.map((definition) => (
            <BenchmarkDefinitionCard
              key={definition.kind}
              definition={definition}
              checked={selectedKinds.includes(definition.kind)}
              disabled={!definition.available || busy}
              onToggle={() => toggleKind(definition.kind)}
            />
          ))}
        </div>
      </fieldset>

      <div className="benchmark-actions">
        <button type="button" className="button button--primary" disabled={busy || selectedKinds.length === 0} onClick={() => void bind()}>
          {busy ? "Saving benchmark choices…" : "Save benchmark choices"}
        </button>
        {catalogue.selection && (
          <button type="button" className="button button--ghost" onClick={onContinue} disabled={activeJobs.length > 0}>
            Continue to Search
          </button>
        )}
        <span className="muted benchmark-actions__count">{selectedKinds.length} selected</span>
      </div>

      <section className="card benchmark-jobs" aria-labelledby="benchmark-jobs-heading">
        <div className="section-heading">
          <div><h4 id="benchmark-jobs-heading">Durable benchmark jobs</h4><p>Jobs survive refresh and can be reattached to by their backend id.</p></div>
          <button type="button" className="button button--ghost" onClick={() => void refreshJobs()} disabled={refreshing}>{refreshing ? "Refreshing…" : "Refresh jobs"}</button>
        </div>
        {projectJobs.length === 0 ? (
          <p className="muted">No benchmark jobs for this project. Save a choice to queue one.</p>
        ) : (
          <div className="benchmark-job-list">
            {projectJobs.map((job) => <BenchmarkJobRow key={job.id} job={job} onReattach={() => void reattach(job.id)} onCancel={() => void cancel(job.id)} />)}
          </div>
        )}
      </section>

      <section className="card benchmark-artifacts" aria-labelledby="benchmark-artifacts-heading">
        <div className="section-heading"><div><h4 id="benchmark-artifacts-heading">Immutable benchmark artifacts</h4><p>Status and provenance are returned by the backend and are shown without browser-side recalculation.</p></div></div>
        {(catalogue.artifacts ?? []).length === 0 ? <p className="muted">No completed comparable artifacts are bound yet.</p> : (
          <div className="benchmark-artifact-list">
            {(catalogue.artifacts ?? []).map((artifact) => <ArtifactCard key={artifact.artifact_id} artifact={artifact} selected={selectedArtifactIds.has(artifact.artifact_id)} />)}
          </div>
        )}
      </section>

      {(catalogue.historical_artifacts ?? []).map((artifact) => <HistoricalArtifactCard key={artifact.artifact_id} artifact={artifact} />)}

      <section className="card benchmark-comparison" aria-labelledby="benchmark-comparison-heading">
        <div className="section-heading"><div><h4 id="benchmark-comparison-heading">Comparability</h4><p>Only backend-approved artifacts can be used for quantitative comparison.</p></div></div>
        {comparison ? <ComparisonResult value={comparison} /> : <p className="muted">Refresh after an artifact is sealed to inspect exact compatibility dimensions.</p>}
      </section>
    </section>
  );
}

function BenchmarkDefinitionCard({ definition, checked, disabled, onToggle }: { definition: ResearchBenchmarkDefinition; checked: boolean; disabled: boolean; onToggle: () => void }) {
  return (
    <label className={`benchmark-definition${checked ? " is-selected" : ""}${disabled ? " is-disabled" : ""}`}>
      <span className="benchmark-definition__control"><input type="checkbox" aria-label={definition.label} checked={checked} disabled={disabled} onChange={onToggle} /><span>{definition.label}</span></span>
      <span className="benchmark-definition__purpose">{definition.purpose}</span>
      {(definition.limitations ?? []).length > 0 && <span className="benchmark-definition__limits"><strong>Limitations</strong><span>{definition.limitations?.join(" ")}</span></span>}
      {!definition.available && <span className="benchmark-definition__limits">Backend reports this benchmark as unavailable.</span>}
    </label>
  );
}

function BenchmarkJobRow({ job, onReattach, onCancel }: { job: ResearchBenchmarkJob; onReattach: () => void; onCancel: () => void }) {
  const label = job.request.kind.replaceAll("_", " ");
  const terminal = !isResearchBenchmarkJobActive(job.status);
  const running = job.status === "RUNNING";
  const phaseLabel = job.phase === "LOADING_DATA"
    ? "Loading and verifying your candles"
    : job.checkpoint === "benchmark-data-verified"
      ? "Calculating benchmark performance"
      : "Preparing or calculating the benchmark";
  return (
      <article id={`benchmark-job-${job.id}`} className="benchmark-job">
      <div className="benchmark-job__head"><strong>{label}</strong><span className="badge">{job.status}</span></div>
      <p className="benchmark-job__meta tnum">Last update {formatDate(job.updated_at)}</p>
      {running ? (
        <>
          <progress aria-label={`${label} progress`} />
          <p className="benchmark-job__meta">{phaseLabel}. A percentage is unavailable for this phase.</p>
        </>
      ) : job.status === "COMPLETED" && <p className="benchmark-job__meta">Benchmark complete{job.cache_hit ? " · reused saved result" : ""}.</p>}
      <details><summary>Job details</summary><p className="benchmark-job__meta tnum">Job {job.id} · {job.phase}{job.checkpoint ? ` · ${job.checkpoint}` : ""}</p></details>
      {job.error && <p className="inline-error" role="alert">{job.error}</p>}
      <div className="benchmark-job__actions">
        <button type="button" className="button button--ghost" onClick={onReattach}>Reattach</button>
        {!terminal && job.status !== "CANCELLING" && <button type="button" className="button button--ghost" onClick={onCancel}>Cancel job</button>}
      </div>
    </article>
  );
}

function ArtifactCard({ artifact, selected }: { artifact: ResearchBenchmarkArtifact; selected: boolean }) {
  return (
    <article className="benchmark-artifact">
      <div className="benchmark-artifact__head"><strong>{artifact.benchmark_kind.replaceAll("_", " ")}</strong><span className="badge">{artifact.status}{selected ? " · selected" : ""}</span></div>
      <p className="benchmark-artifact__id tnum">Artifact {artifact.artifact_id}</p>
      {artifact.cache_hit && <p className="benchmark-cache-note" role="status">Cache hit: reused immutable artifact {artifact.cached_from_artifact_id ?? artifact.artifact_id}.</p>}
      <dl className="benchmark-identity-grid">{identityEntries(artifact).map(([key, value]) => <div key={key}><dt>{key}</dt><dd className="tnum">{value}</dd></div>)}</dl>
      <details><summary>Show backend provenance and metrics</summary><pre>{JSON.stringify({ provenance: artifact.provenance, metrics: artifact.metrics }, null, 2)}</pre></details>
    </article>
  );
}

function HistoricalArtifactCard({ artifact }: { artifact: ResearchBenchmarkArtifact }) {
  return (
    <section className="card benchmark-historical" aria-labelledby="benchmark-historical-heading">
      <div className="benchmark-artifact__head"><div><p className="eyebrow">Historical / unverified evidence</p><h4 id="benchmark-historical-heading">Audited XRPEUR legacy price-drift result</h4></div><span className="badge">{artifact.status} · not eligible</span></div>
      <p>The imported drift experiment is preserved for context only. It is not a regime-aware strategy and cannot enter quantitative comparison or promotion gates.</p>
      <dl className="benchmark-identity-grid">{identityEntries(artifact).map(([key, value]) => <div key={key}><dt>{key}</dt><dd className="tnum">{value}</dd></div>)}</dl>
      <details open><summary>Transition, return and provenance limitations</summary><pre>{JSON.stringify({ metrics: artifact.metrics, provenance: artifact.provenance }, null, 2)}</pre></details>
    </section>
  );
}

function ComparisonResult({ value }: { value: Record<string, unknown> }) {
  const comparable = value.comparable === true;
  const mismatches = value.mismatches;
  return (
    <div className={`comparison-result ${comparable ? "is-comparable" : "is-incompatible"}`} role="status">
      <strong>{comparable ? "Artifacts are comparable" : "Artifacts are not comparable"}</strong>
      {comparable ? <p>The backend found no mismatched material identity dimensions.</p> : <><p>The backend refuses to rank these artifacts together.</p><dl>{mismatches && typeof mismatches === "object" ? Object.entries(mismatches as Record<string, unknown>).map(([key, value]) => <div key={key}><dt>{key}</dt><dd className="tnum">{formatValue(value)}</dd></div>) : <div><dt>Mismatch</dt><dd>{formatValue(mismatches ?? value)}</dd></div>}</dl></>}
    </div>
  );
}

function identityEntries(artifact: ResearchBenchmarkArtifact): Array<[string, string]> {
  const identity = artifact.identity;
  return [
    ["Dataset", identity.dataset], ["Range", identity.range], ["Evaluation window", identity.evaluation], ["Configuration", identity.configuration],
    ["Allocation", identity.allocation], ["Starting holdings", identity.starting_holdings], ["Costs", identity.costs],
    ["Execution", identity.execution], ["Venue", identity.venue], ["Engine", identity.engine],
    ["Build", identity.build], ["Schema", identity.schema_identity], ["Seed", identity.seed ?? "Not reported"],
  ];
}

function mergeJobs(current: ResearchBenchmarkJob[], updates: ResearchBenchmarkJob[]): ResearchBenchmarkJob[] {
  const map = new Map(current.map((job) => [job.id, job]));
  updates.forEach((job) => map.set(job.id, job));
  return [...map.values()].sort((a, b) => b.updated_at.localeCompare(a.updated_at));
}

function formatDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleString();
}

function formatValue(value: unknown): string {
  if (typeof value === "string") return value;
  try { return JSON.stringify(value); } catch { return String(value); }
}
