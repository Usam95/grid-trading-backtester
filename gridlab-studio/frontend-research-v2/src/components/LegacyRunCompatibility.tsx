import { useEffect, useState } from "react";
import type { components } from "../api/schema";

type Family = "experiments" | "gridlab" | "panel" | "adaptive";
type Job = components["schemas"]["ExperimentsJob"] | components["schemas"]["GridLabRunJob"] |
  components["schemas"]["PanelRobustnessJob"] | components["schemas"]["ResearchJob"];

const endpoint: Record<Family, string> = {
  experiments: "/api/studio/legacy/experiments-job",
  gridlab: "/api/studio/legacy/gridlab-run",
  panel: "/api/studio/legacy/panel-robustness-job",
  adaptive: "/api/studio/legacy/research-job",
};

async function loadJob(family: Family, id: string): Promise<Job> {
  const query = new URLSearchParams({ job_id: id });
  const response = await fetch(`${endpoint[family]}?${query.toString()}`);
  if (!response.ok) throw new Error(response.status === 404 ? "This legacy record was not found." : `The record could not be loaded (HTTP ${response.status}).`);
  const record = await response.json() as Job;
  if (record.id !== id) throw new Error("The backend returned a different record ID.");
  return record;
}

function value(value: unknown): string {
  return value === null || value === undefined || value === "" ? "Unavailable in this persisted record" : String(value);
}

function familyLabel(family: Family): string {
  if (family === "experiments") return "classic_experiments_job";
  if (family === "gridlab") return "classic_gridlab_run_job";
  if (family === "panel") return "panel_robustness_job";
  return "legacy_adaptive_research_job";
}

function familyTitle(family: Family): string {
  if (family === "experiments") return "Classic Experiments job";
  if (family === "gridlab") return "Classic Grid Lab run";
  if (family === "panel") return "Classic panel robustness job";
  return "Classic adaptive research job";
}

function datasetIdentity(job: Job): unknown {
  const identity = job.identity as Record<string, unknown> | undefined;
  if (!identity) return undefined;
  if ("proposed_dataset" in identity) return identity.proposed_dataset;
  return identity.dataset;
}

export function LegacyRunCompatibility({ family, jobId }: { family: Family; jobId: string }) {
  const [job, setJob] = useState<Job>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setJob(undefined);
    setError(undefined);
    void loadJob(family, jobId).then((record) => {
      if (active) setJob(record);
    }).catch((reason: unknown) => {
      if (active) setError(reason instanceof Error ? reason.message : "The record could not be loaded.");
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, [family, jobId]);

  return (
    <main className="workspace" aria-labelledby="legacy-run-title">
      <header className="workspace-heading">
        <div>
          <p className="eyebrow">Legacy record · read only</p>
          <h1 id="legacy-run-title">{familyTitle(family)}</h1>
          <p>This persisted record is shown in its original identity. It is not attached to a V2 project or candidate.</p>
        </div>
      </header>
      {loading ? <p role="status">Loading legacy record…</p> : null}
      {error ? <section role="alert"><h2>Record unavailable</h2><p>{error}</p></section> : null}
      {job ? <section aria-label="Persisted job summary">
        <dl>
          <div><dt>Record ID</dt><dd>{job.id}</dd></div>
          <div><dt>Family</dt><dd>{familyLabel(family)}</dd></div>
          <div><dt>Status</dt><dd>{job.status}</dd></div>
          <div><dt>Created</dt><dd>{job.created_at}</dd></div>
          <div><dt>Updated</dt><dd>{job.updated_at}</dd></div>
          <div><dt>Phase</dt><dd>{value(job.phase)}</dd></div>
          <div><dt>Progress</dt><dd>{job.progress}%</dd></div>
          <div><dt>Dataset identity</dt><dd>{value(datasetIdentity(job))}</dd></div>
          <div><dt>Configuration identity</dt><dd>{value(job.identity?.configuration)}</dd></div>
        </dl>
        <h2>Persisted result</h2>
        {!job.result ? <p>This record has no persisted result.</p> : family === "experiments" ? (() => {
          const result = (job as components["schemas"]["ExperimentsJob"]).result;
          if (!result) return <p>This record has no persisted result.</p>;
          return (
          <dl>
            <div><dt>Run ID</dt><dd>{value(result.id)}</dd></div>
            <div><dt>Verdict</dt><dd>{value(result.primary_result?.verdict)}</dd></div>
            <div><dt>Net return</dt><dd>{value(result.primary_result?.net_return)}</dd></div>
            <div><dt>Final equity</dt><dd>{value(result.primary_result?.final_equity)}</dd></div>
            <div><dt>Completed trades</dt><dd>{value(result.primary_result?.completed_trades)}</dd></div>
            <div><dt>Maximum drawdown</dt><dd>{value(result.primary_result?.max_drawdown)}</dd></div>
          </dl>
          );
        })() : family === "gridlab" ? (() => {
          const result = (job as components["schemas"]["GridLabRunJob"]).result;
          if (!result) return <p>This record has no persisted result.</p>;
          return (
          <dl>
            <div><dt>Evidence schema</dt><dd>{value(result.schema_version)}</dd></div>
            <div><dt>Evidence computed</dt><dd>{value(result.provenance?.computed)}</dd></div>
            <div><dt>Bars replayed</dt><dd>{value(result.engine?.bars)}</dd></div>
            <div><dt>Final equity</dt><dd>{value(result.engine?.final_equity)}</dd></div>
            <div><dt>Epochs recorded</dt><dd>{value(result.epochs?.length)}</dd></div>
          </dl>
          );
        })() : family === "adaptive" ? (() => {
          const result = (job as components["schemas"]["ResearchJob"]).result;
          if (!result) return <p>This record has no persisted result.</p>;
          return <dl>
            <div><dt>Net return</dt><dd>{value(result.net_return)}</dd></div>
            <div><dt>Final equity</dt><dd>{value(result.final_equity)}</dd></div>
            <div><dt>Completed cycles</dt><dd>{value(result.completed_cycles)}</dd></div>
            <div><dt>Gates recorded</dt><dd>{value(result.gates?.length)}</dd></div>
          </dl>;
        })() : <p>A persisted panel result is available for this record.</p>}
        {job.error ? <p role="note">Persisted job error: {job.error}</p> : null}
      </section> : null}
    </main>
  );
}
